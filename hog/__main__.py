# SPDX-License-Identifier: GPL-3.0-or-later
"""python3 -m hog [--radio auto|aiov2|ac1200|mediatek|c5] [--frequency MHz] [--demo]"""
import argparse
from copy import copy
from contextlib import ExitStack
import ipaddress
import math
import os
import shutil
import sys
import threading

from . import VERSION, aircraft_sources, theme
from .badge_proto import PORT as BADGE_PORT

# Modes that can start from the command line; VTX is entered from
# the running UI only, so a receiver's mode list is filtered by this.
MODE_CHOICES = ("PANO", "LIVE", "BLE", "FM", "NFM", "AM", "USB", "LSB", "CW", "ADSB", "TETRA", "DATA", "WIFI")


def positive_int(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a positive whole number") from None
    if value <= 0:
        raise argparse.ArgumentTypeError("use a positive whole number")
    return value


def device_index(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a non-negative whole-number device index") from None
    if value < 0:
        raise argparse.ArgumentTypeError("use a non-negative whole-number device index")
    return value


def tcp_port(text):
    value = positive_int(text)
    if value > 65535:
        raise argparse.ArgumentTypeError("use a TCP port from 1 to 65535")
    return value


def badge_access_point(text):
    from .badge_net import interface_argument
    try:
        return interface_argument(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use auto, off or a Wi-Fi interface such as wlan0") from None


def device_serial(text):
    if not text:
        raise argparse.ArgumentTypeError("use a non-empty USB serial number")
    return text


def path_argument(text):
    if not text or "\0" in text:
        raise argparse.ArgumentTypeError("use a non-empty path without NUL characters")
    return text


def frequency_correction(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a whole-number correction from -1000 to 1000 ppm") from None
    if not -1000 <= value <= 1000:
        raise argparse.ArgumentTypeError("use a whole-number correction from -1000 to 1000 ppm")
    return value


def frequency_mhz(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a finite frequency in MHz") from None
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("use a finite frequency in MHz")
    return value


def aircraft_source(text):
    """A single preset holds the tuner. Multiple presets specify a timed scan."""
    if text == "all":
        return tuple(aircraft_sources.SOURCES)
    if text in aircraft_sources.SOURCES:
        return (text,)
    try:
        return aircraft_sources.scan_members(text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(
            "use all, one preset or distinct comma-separated presets from " + ", ".join(aircraft_sources.SOURCES)
        ) from None


def _aircraft_selection(a):
    """Command-line choices override saved preferences for the whole session."""
    members = tuple(aircraft_sources.SOURCES)
    if a.aircraft_source:
        source = a.aircraft_source[0]
        if len(a.aircraft_source) == 1:
            return source, 0, members, ""
        return source, a.aircraft_dwell or aircraft_sources.DEFAULT_DWELL_S, a.aircraft_source, ""
    if a.frames is None:
        try:
            return (*aircraft_sources.load_selection(with_members=True), "")
        except (OSError, ValueError, RecursionError):
            return "1090", 0, members, "Cannot read aircraft-source.json. Using 1090 MHz"
    return "1090", 0, members, ""


def receiver_coordinate(text, name, limit):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a finite %s from -%d to %d degrees" %
                                         (name, limit, limit)) from None
    if not math.isfinite(value) or not -limit <= value <= limit:
        raise argparse.ArgumentTypeError("use a finite %s from -%d to %d degrees" %
                                         (name, limit, limit))
    return value


def receiver_latitude(text):
    return receiver_coordinate(text, "latitude", 90)


def receiver_longitude(text):
    return receiver_coordinate(text, "longitude", 180)


def tcp_endpoint(text):
    """A host and port, with brackets around IPv6 literals."""
    try:
        host, port = text.rsplit(":", 1)
        if not host or not host.isprintable() or any(ch.isspace() for ch in host):
            raise ValueError
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
            ipaddress.IPv6Address(host)
        else:
            if any(ch in host for ch in ":[]"):
                raise ValueError
            # Reject names that the socket layer cannot encode before the
            # background GPS watcher starts (and would fail without a status).
            host.encode("idna")
        port = int(port)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError("use HOST:PORT with brackets around an IPv6 address") from None
    return host, port


def squelch_db(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a squelch threshold from 0 to 40 dB") from None
    if not math.isfinite(value) or not 0 <= value <= 40:
        raise argparse.ArgumentTypeError("use a squelch threshold from 0 to 40 dB")
    return value


def frame_rate(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a finite, positive frame rate") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("use a finite, positive frame rate")
    if 1.0 / value > threading.TIMEOUT_MAX:
        raise argparse.ArgumentTypeError("frame rate is too small for this system")
    return value


def terminal_size(text):
    try:
        width, height = (int(v) for v in text.lower().split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError("use WIDTHxHEIGHT, for example 124x27") from None
    if width < 40 or height < 12:
        raise argparse.ArgumentTypeError("terminal size must be at least 40x12")
    return width, height


def survey_dwell(text):
    value = positive_int(text)
    if not 20 <= value <= 1500:
        raise argparse.ArgumentTypeError("survey dwell must be 20 to 1500 ms per channel")
    return value


def main(argv=None, *, prog="hog", doc_root=""):
    with ExitStack() as startup:
        return _main(argv, startup, prog, doc_root)


def _parser(command, doc_root):
    guide = os.path.join(doc_root, "wiki/Home.md")
    manual = os.path.join(doc_root, "docs/operator-manual.md")
    columns = shutil.get_terminal_size().columns
    usage = "%(prog)s [--help] [--demo] [--radio RADIO] [options]"
    intro = "SPECTRUMHOG for uConsole with AIO v2, C5 and AC1200 receivers"
    example = f"  {command} --demo --frames 12 --size 124x27 --dump /tmp/hog-frame.txt"
    guides = f"Field guide      {guide}\nOperator manual  {manual}"
    if columns < 76:
        usage = "%(prog)s [--help] ..."
        intro = "SPECTRUMHOG for uConsole\nAIO v2, C5 and AC1200 receivers"
        example = (f"  {command} --demo \\\n"
                   "    --frames 12 --size 124x27 \\\n"
                   "    --dump /tmp/hog-frame.txt")
        if doc_root:
            guides = f"Offline guides in\n  {doc_root}\n  wiki/Home.md\n  docs/operator-manual.md"

    class HelpFormatter(argparse.RawDescriptionHelpFormatter):
        def add_argument(self, action):
            # Move long choice lists into the wrapped description. Leave the
            # real parser's choices, validation and error messages alone.
            if action.choices and not action.metavar:
                options = ", ".join(map(str, action.choices))
                if len(action.option_strings[0]) + len(options) + 5 > columns:
                    action = copy(action)
                    action.metavar = "RADIO" if action.dest == "keys" else action.dest.upper()
                    action.help = f"Choose from {options}. " + action.help[0].upper() + action.help[1:]
            super().add_argument(action)

    ap = argparse.ArgumentParser(
        prog=command,
        usage=usage,
        description=f"{intro}\n\n"
                    "Try it without a receiver\n"
                    f"  {command} --demo\n"
                    f"{example}\n"
                    f"  {command} --keys c5\n\n"
                    "In the terminal (40x12 or larger)\n"
                    "  F1 help    F7 find an action\n"
                    "  / menu     l event log    F10 quit",
        formatter_class=HelpFormatter,
        epilog=guides,
    )
    ap.add_argument("--version", action="version", version=f"SPECTRUMHOG {VERSION}",
                    help="print the host version and exit")
    ap.add_argument("--keys", choices=("c5", "aiov2", "aiov2-wifi", "ac1200", "mediatek"),
                    help="print the receiver's keyboard reference as Markdown and exit")
    ap.add_argument("--list-devices", action="store_true",
                    help="list RTL-SDR USB indices and serial numbers, then exit")
    ap.add_argument("--list-wifi", action="store_true", help="list AC1200 interfaces, drivers and USB IDs, then exit")

    radio = ap.add_argument_group("Receiver and tuning")
    radio.add_argument("--demo", action="store_true", help="simulate a C5 without a receiver")
    radio.add_argument("--radio", choices=["auto", "c5", "aiov2", "ac1200", "mediatek"], default="auto",
                       help="choose the initial receiver. By default, try AIO v2, then C5, then AC1200. "
                            "F3 switches between receivers in the session. Choose mediatek explicitly "
                            "for the experimental AC1200 snapshot driver.")
    radio.add_argument("--mode", choices=list(MODE_CHOICES),
                       help="defaults to PANO, LIVE with --frequency, or WIFI on AC1200. "
                            "With --radio auto, WIFI selects AC1200. AIO v2 adds FM, NFM, AM, USB, LSB, "
                            "CW, ADSB (aircraft), TETRA (hog-tetra-rx) and DATA (APRS, AIS, rtl_433).")
    radio.add_argument("--frequency", type=frequency_mhz, metavar="MHz",
                       help="tune in MHz. Required for NFM, AM, USB, LSB, CW and TETRA.")
    radio.add_argument("--band", choices=["2.4", "5", "6", "5lo", "5hi", "fm", "air", "2m", "70cm", "ism"],
                       help="C5 panorama ranges in MHz include 2.4 (2400-2520), 5 (5150-5910), 5lo (5150-5350), "
                            "5hi (5470-5910). AIO v2 uses fm/air/2m/70cm/ism. AC1200 scans 2.4/5/6 GHz.")
    radio.add_argument("--squelch", type=squelch_db, metavar="DB",
                       help="AM/NFM, USB/LSB/CW and aircraft airband squelch, 0-40 dB (default 8). "
                            "Use 0 for open audio.")
    radio.add_argument("--port", type=path_argument, metavar="PATH",
                       help="C5 serial port. Selects C5 with --radio auto, or adds it beside aiov2/mediatek.")
    receiver = radio.add_mutually_exclusive_group()
    receiver.add_argument("--device", type=device_index, metavar="N",
                          help="AIO v2 RTL-SDR device index from --list-devices, starting at 0")
    receiver.add_argument("--serial", type=device_serial, metavar="SERIAL",
                          help="select the AIO v2 by exact USB serial number instead of --device. "
                               "The serial is resolved again on reconnect.")
    radio.add_argument("--ppm", type=frequency_correction, metavar="N",
                       help="AIO v2 frequency correction, -1000 to 1000 ppm (default 0)")

    display = ap.add_argument_group("Display and headless runs")
    display.add_argument("--theme", choices=theme.NAMES,
                         help="starting theme for this run (default last saved or %s). F9 still saves your choice."
                              % theme.DEFAULT)
    display.add_argument("--fps", type=frame_rate, default=12.0, help="UI frames per second (default %(default)s)")
    display.add_argument("--frames", type=positive_int, metavar="N",
                         help="draw N frames without a terminal, then exit (N > 0). Use --dump to save the last frame.")
    display.add_argument("--size", type=terminal_size, metavar="WxH",
                         help="headless terminal size in columns and rows (minimum 40x12)")
    display.add_argument("--dump", type=path_argument, metavar="FILE", help="write the last frame as text on exit")

    aircraft = ap.add_argument_group("AIO v2 aircraft and GPS")
    aircraft.add_argument("--aircraft-source", type=aircraft_source, metavar="PRESET[,PRESET...]",
                          help="hold one preset, scan all or scan a list such as 1090,vdl2 for this run "
                               "(7 or --mode ADSB). Scans revisit active presets sooner. First pass follows "
                               + ", ".join(aircraft_sources.SOURCES))
    aircraft.add_argument("--aircraft-dwell", type=int, choices=aircraft_sources.DWELL_SECONDS,
                          help="seconds per visit with --aircraft-source all or a list (default %d)"
                               % aircraft_sources.DEFAULT_DWELL_S)
    aircraft.add_argument("--aircraft-log", type=path_argument, metavar="FILE",
                          help="append one JSON line per aircraft sighting when it leaves the live list")
    aircraft.add_argument("--airband", type=frequency_mhz, metavar="MHz",
                          help="press L in aircraft mode to listen on this AM channel, 29.05-1740 MHz (default 121.5)")
    aircraft.add_argument("--airband-channels", type=path_argument, metavar="FILE",
                          help="JSON list of named AM channels (default user config or bundled Krakow list)")
    aircraft.add_argument("--receiver-lat", type=receiver_latitude, metavar="DEG",
                          help="latitude for aircraft range and bearing (requires --receiver-lon)")
    aircraft.add_argument("--receiver-lon", type=receiver_longitude, metavar="DEG",
                          help="longitude for aircraft range and bearing (requires --receiver-lat)")
    gps = aircraft.add_mutually_exclusive_group()
    gps.add_argument("--gpsd", type=tcp_endpoint, metavar="HOST:PORT",
                     help="GPS service for aircraft views and capture positions (default 127.0.0.1:2947). "
                          "Manual coordinates override aircraft views only.")
    gps.add_argument("--no-gps", action="store_true", help="disable gpsd for aircraft views and capture positions")

    wifi = ap.add_argument_group("Wi-Fi surveys and Bluetooth")
    wifi.add_argument("--wifi-interface", type=path_argument, metavar="IFACE",
                      help="name the AC1200 to use alone or alongside AIO v2/C5. "
                           "Required for experimental mediatek snapshots.")
    wifi.add_argument("--monitor", action="store_true",
                      help="listen continuously on a standalone AC1200. The card must be unassociated. "
                           "Monitor mode hops 2.4/5/6 GHz and lists networks and stations. "
                           "Managed mode returns on exit. On AIO v2/C5 use F3 instead.")
    wifi.add_argument("--no-wifi", action="store_true", help="leave AC1200 out of the session")
    wifi.add_argument("--bluetooth", type=path_argument, metavar="hciN|off",
                      help="use the AC1200's own controller (default), name one or use off to disable passive scanning")
    wifi.add_argument("--survey", action="store_true",
                      help="run a Wi-Fi survey at startup. AIO v2 uses the AC1200. Legacy C5 labels its panorama.")
    wifi.add_argument("--survey-band", choices=["all", "2.4", "5", "6"], default="all",
                      help="passive survey band in GHz (default %(default)s)")
    wifi.add_argument("--survey-dwell", type=survey_dwell, default=120, metavar="MS",
                      help="passive dwell per channel, 20-1500 ms (default %(default)s). On AC1200 this sets the "
                           "monitor hop interval. The driver times scans independently.")
    wifi.add_argument("--survey-channel", type=int, default=0, metavar="N",
                      help="select one channel with --survey-band (6 GHz on AC1200 only). Use 0 for all channels.")

    video = ap.add_argument_group("C5 video")
    video.add_argument("--vtx-width", type=int, choices=(96, 192, 256), default=256,
                       help="samples per line (default %(default)s). 256 preserves most detail. 96 sends more rows.")
    video.add_argument("--video-port", type=tcp_port, metavar="PORT",
                       help="serve fresh video for Fusion Console at http://127.0.0.1:PORT/video.mjpg "
                            "(requires Pillow)")

    badge = ap.add_argument_group("Badger 2040 W (F5)")
    badge.add_argument("--badge", nargs="?", const=BADGE_PORT, type=tcp_port, metavar="PORT",
                       help="start the display and button link over Wi-Fi (TCP and UDP port, default %d). "
                            "See Badge installation in the operator manual." % BADGE_PORT)
    badge.add_argument("--badge-ap", type=badge_access_point, metavar="auto|off|IFACE",
                       help="host a Wi-Fi network for the badge. Auto uses an idle radio and yields the AC1200 "
                            "to scans, listening or Bluetooth. A named interface leaves its network while the "
                            "link runs. Defaults to auto in the terminal and off with --frames. "
                            "With --frames, --badge-ap requires --badge.")

    panels = ap.add_argument_group("Meshtastic (F6) and ELRS (F8)", "Only one panel can open at startup.")
    startup_panel = panels.add_mutually_exclusive_group()
    startup_panel.add_argument("--mesh", action="store_true", help="open Meshtastic messages and LoRa settings")
    startup_panel.add_argument("--elrs", action="store_true",
                               help="open Air65 II ELRS setup and bench telemetry without connecting or transmitting")
    panels.add_argument("--mesh-endpoint", type=tcp_endpoint, metavar="HOST:PORT",
                        help="Meshtastic node TCP API (default 127.0.0.1:4403). Press c in F6 to connect.")
    panels.add_argument("--elrs-transport", choices=("module-bridge", "pocket-usb"),
                        help="ELRS connection (default module-bridge). "
                             "Pocket USB needs custom EdgeTX USB trainer firmware.")
    panels.add_argument("--elrs-port", type=path_argument, metavar="PATH",
                        help="separate CRSF bridge or Pocket USB serial port. Connect explicitly in F8.")
    panels.add_argument("--elrs-baud", type=int, choices=(115200, 400000, 420000), default=None,
                        help="module-bridge uses 400000 (default) or 420000. Pocket USB uses 115200. "
                             "Requires --elrs-port.")
    return ap


def _main(argv, startup, prog, doc_root):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = "python3 -m hog" if prog == "hog" else prog
    ap = _parser(command, doc_root)
    a = ap.parse_args(argv)
    if a.keys or a.list_devices or a.list_wifi:
        query = "--keys" if a.keys else "--list-wifi" if a.list_wifi else "--list-devices"
        allowed = [query]
        if not a.keys and a.radio in ("auto", "ac1200" if a.list_wifi else "aiov2"):
            allowed.append("--radio")
        # Inspect the explicit options so even settings equal to their defaults
        # are reported. argparse has already validated unambiguous prefixes.
        supplied = dict.fromkeys(arg.partition("=")[0] for arg in argv if arg.startswith("--"))
        conflicts = [flag for flag in supplied if not any(option.startswith(flag) for option in allowed)]
        if conflicts:
            ap.error("%s cannot be used with %s" % (query, ", ".join(conflicts)))
    if a.keys:
        from .key_reference import markdown
        print(markdown(a.keys, command=command), end="")
        return 0
    from .proto import C5Radio, HogError, clean_text, validate_survey
    from .radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE, FM_MIN_MHZ, FM_MAX_MHZ
    if a.elrs_baud is not None and a.elrs_port is None:
        ap.error("--elrs-baud requires --elrs-port")
    elrs_transport = a.elrs_transport or "module-bridge"
    elrs_bauds = (115200,) if elrs_transport == "pocket-usb" else (400000, 420000)
    if a.elrs_baud is not None and a.elrs_baud not in elrs_bauds:
        ap.error("--elrs-baud for %s must be %s" % (
            elrs_transport, " or ".join(str(value) for value in elrs_bauds)))
    if a.demo and a.mesh_endpoint:
        ap.error("--mesh-endpoint selects a real node and cannot be used with --demo")
    if a.demo and a.elrs_port:
        ap.error("--elrs-port selects real hardware; it cannot be used with --demo (use --demo --elrs for setup)")
    if a.elrs_port and a.port and os.path.realpath(a.elrs_port) == os.path.realpath(a.port):
        ap.error("--elrs-port must be separate from the C5 --port")
    if a.list_devices or a.list_wifi:
        if a.list_wifi:
            from .ac1200 import list_devices as list_wifi_devices
            try:
                devices = list_wifi_devices()
            except (HogError, OSError) as exc:
                print("%s: %s" % (prog, clean_text(str(exc), 1000)), file=sys.stderr)
                return 1
            if not devices:
                print("No AC1200 found; check USB power, mt7921u and MediaTek firmware.")
            for device in devices:
                print("%s / %s / %s / USB %s" % tuple(clean_text(value, 100) for value in
                      (device.interface, device.phy, device.driver, device.usb_id)))
            return 0
        from .aiov2 import list_devices
        try:
            devices = list_devices()
        except (HogError, OSError) as exc:
            print("%s: %s" % (prog, clean_text(str(exc), 1000)), file=sys.stderr)
            return 1
        if not devices:
            print("No RTL-SDR devices found; check USB connection and AIO v2 SDR power.")
        else:
            print("RTL-SDR devices (USB index / manufacturer / product / serial (quoted)):")
            for device in devices:
                if device.error:
                    print("%d / %s" % (device.index, clean_text(device.error, 256)))
                    continue
                print("%d / %s / %s / %s" % (device.index,
                      clean_text(device.manufacturer, 256) or "--",
                      clean_text(device.product, 256) or "--",
                      ascii(device.serial) if device.serial else "--"))
        return 0
    if (a.receiver_lat is None) != (a.receiver_lon is None):
        ap.error("--receiver-lat and --receiver-lon must be supplied together")
    if a.aircraft_dwell is not None and len(a.aircraft_source or ()) < 2:
        ap.error("--aircraft-dwell requires --aircraft-source all or a list of presets")
    # Check an explicit aircraft dial before enumerating receiver hardware.
    aircraft_start = None
    if a.mode == "ADSB" and a.frequency is not None:
        aircraft_start = _aircraft_selection(a)
        name, dwell, _, _ = aircraft_start
        if dwell:
            ap.error("--frequency needs a single --aircraft-source in ADSB mode")
        spec = aircraft_sources.SOURCES[name]
        if a.frequency != spec.mhz:
            ap.error("--frequency must be %s for --aircraft-source %s" % (spec.tuning, name))
    survey_band = {"all": 0, "2.4": 2, "5": 5, "6": 6}[a.survey_band]
    headless = a.frames is not None
    if not headless and not (sys.stdin.isatty() and sys.stdout.isatty()):
        ap.error("interactive mode needs a terminal. Use --frames N for a headless run.\n"
                 f"Try {command} --demo --frames 12 --dump /tmp/hog-frame.txt")

    if a.radio == "ac1200" and a.port:
        ap.error("--port selects a C5 serial receiver; it cannot be used with --radio %s" % a.radio)
    if a.demo and a.radio in ("aiov2", "ac1200", "mediatek"):
        ap.error("--demo simulates the C5; it cannot be used with --radio %s" % a.radio)
    if a.wifi_interface and a.demo:
        ap.error("--wifi-interface selects AC1200; it conflicts with --demo")
    if a.no_wifi and (a.wifi_interface or a.radio == "ac1200" or a.mode == "WIFI"):
        ap.error("--no-wifi conflicts with AC1200 selection or --wifi-interface")
    if a.bluetooth is not None:
        import re
        if not re.fullmatch(r"off|hci\d{1,3}", a.bluetooth):
            ap.error("--bluetooth takes a controller name such as hci1, or off")
        if a.demo or a.no_wifi:
            ap.error("--bluetooth belongs to the AC1200 views; it cannot be used with %s"
                     % ("--demo" if a.demo else "--no-wifi"))
    if a.monitor:
        if a.demo:
            ap.error("--monitor selects the real AC1200; it cannot be used with --demo")
        if a.radio in ("aiov2", "c5", "mediatek"):
            ap.error("--monitor takes the standalone AC1200 into monitor mode; use --radio ac1200 --monitor")
        if a.port:
            ap.error("--port selects a C5 serial receiver; it cannot be used with --monitor")
        if a.survey:
            ap.error("--monitor listens continuously; --survey requests a one-shot scan instead")
        if a.no_wifi:
            ap.error("--monitor is the AC1200 listening mode; it conflicts with --no-wifi")
    if a.radio == "mediatek":
        if not a.wifi_interface:
            ap.error("--radio mediatek requires --wifi-interface to identify the exact adapter")
        if a.survey:
            ap.error("--radio mediatek lists networks from monitor frames; --mode WIFI opens that view")
        if a.survey_band == "6":
            ap.error("--survey-band 6 needs --radio ac1200: the snapshot driver tunes 2.4 and 5 GHz only")
    selected = a.radio
    detected_wifi = None
    detected_c5 = a.port
    have_aio = None
    if (not a.demo and a.radio != "ac1200" and not (a.radio == "auto" and a.mode == "WIFI")
            and not detected_c5):
        from .proto import find_port
        detected_c5 = find_port(espressif_only=True)
    if a.elrs_port and detected_c5 and os.path.realpath(a.elrs_port) == os.path.realpath(detected_c5):
        ap.error("--elrs-port resolves to the detected C5 receiver; use a separate CRSF bridge")
    if a.demo or (a.port and selected == "auto"):
        selected = "c5"
    elif selected == "auto" and (a.mode == "WIFI" or a.monitor):
        selected = "ac1200"
    elif selected == "auto":
        from .aiov2 import device_count
        from .ac1200 import find_interface
        selected = "aiov2"  # Keep retrying the installed SDR when USB power is off.
        try:
            have_aio = device_count() > 0
        except (HogError, OSError):
            have_aio = False
        if not a.no_wifi:
            detected_wifi = find_interface()
        # An explicit RTL selector keeps its reconnect path when USB power
        # is off. A detected fallback must not replace that configured AIO;
        # C5-only startup settings can still select C5 below.
        explicit_aio = a.device is not None or a.serial is not None
        if not have_aio and not explicit_aio and detected_c5:
            selected = "c5"
        elif not have_aio and not explicit_aio and not a.no_wifi and (detected_wifi or a.wifi_interface or a.survey):
            selected = "ac1200"
    if selected == "aiov2" and a.radio == "auto" and detected_c5 and not a.demo:
        # An explicit GHz frequency/band or BLE mode can choose the C5 at
        # startup just as frequency entry does in the running workspace.
        def supports_start(candidate):
            return ((a.mode is None or a.mode in candidate.modes)
                    and (a.band is None or a.band in candidate.bands)
                    and (a.frequency is None or candidate.supports_frequency(a.frequency)))
        if not supports_start(AIOV2_PROFILE) and supports_start(C5_PROFILE):
            selected = "c5"
    if selected in ("aiov2", "c5") and not a.demo and not a.no_wifi and detected_wifi is None:
        from .ac1200 import find_interface
        detected_wifi = find_interface()
    companion = (selected in ("aiov2", "c5") and not a.demo and not a.no_wifi
                 and bool(detected_wifi or a.wifi_interface or (a.survey and selected == "aiov2")))
    # A connected (or named) card also joins the session as a receiver of its
    # own, like a detected C5: F3 and the band keys reach its live monitor
    # views. Monitor mode is entered only while that receiver is selected.
    wifi_route = (selected in ("aiov2", "c5") and not a.demo and not a.no_wifi
                  and bool(detected_wifi or a.wifi_interface))
    if selected == "aiov2" and a.no_wifi and a.survey:
        ap.error("--survey needs the AC1200 companion; remove --no-wifi")
    if selected == "mediatek":
        from .mediatek import PROFILE
        profile = PROFILE
    elif selected == "ac1200" and a.monitor:
        from .radios import AC1200_MONITOR_PROFILE
        profile = AC1200_MONITOR_PROFILE
    else:
        profile = {"aiov2": AIOV2_PROFILE, "ac1200": AC1200_PROFILE, "c5": C5_PROFILE}[selected]
    if a.monitor and not a.wifi_interface:
        from .ac1200 import find_interface as find_monitor_interface
        a.wifi_interface = find_monitor_interface()
        if not a.wifi_interface:
            ap.error("--monitor needs a detected AC1200 interface; check --list-wifi")
    # The card this session named or found; receivers and readers open it later.
    wifi_name = a.wifi_interface or detected_wifi
    if a.badge_ap is not None and a.badge is None and a.frames is not None:
        # In the terminal the badge panel can start the link later; a
        # headless run has no panel to start it from.
        ap.error("--badge-ap belongs to the badge link; add --badge")
    if (a.badge_ap not in (None, "auto", "off") and a.badge_ap == wifi_name
            and selected in ("ac1200", "mediatek")):
        # The session starts on this card, so an access point there would have
        # to come down before the first listen. auto pauses for a listen that
        # starts later; a session that is already that listen has no such gap.
        ap.error("--badge-ap %s: that interface is this session's Wi-Fi receiver; "
                 "add --no-wifi or name another interface" % a.badge_ap)
    if selected == "ac1200" or companion:
        from .ac1200 import validate_survey
    if selected == "ac1200":
        if a.band and a.survey_band == "all":
            survey_band = {"2.4": 2, "5": 5, "6": 6}.get(a.band, 0)
        elif a.band and a.band != a.survey_band:
            ap.error("--band and --survey-band must agree for AC1200")
        if a.frequency is not None:
            ap.error("--frequency needs an I/Q receiver; use --survey-band and --survey-channel for AC1200")
    try:
        validate_survey(a.survey_dwell, survey_band, a.survey_channel)
    except ValueError as exc:
        ap.error("--survey-channel / --survey-band: %s" % exc)
    # AIO options configure the whole session, including an idle route when
    # C5 or MediaTek starts first. An explicit device selector registers an
    # AIO even while it is disconnected; other options need a detected AIO.
    if not a.demo and selected in ("c5", "mediatek"):
        if a.device is not None or a.serial is not None:
            have_aio = True
        elif have_aio is None:
            from .aiov2 import device_count
            try:
                have_aio = device_count() > 0
            except (HogError, OSError):
                have_aio = False
    session_aio = not a.demo and (selected == "aiov2" or bool(have_aio))
    for option, value in (("--device", a.device), ("--serial", a.serial), ("--ppm", a.ppm)):
        if value is not None and not session_aio:
            ap.error("%s requires an AIO v2 RTL-SDR receiver; use --radio aiov2" % option)
    for option, value in (("--receiver-lat", a.receiver_lat), ("--receiver-lon", a.receiver_lon),
                          ("--gpsd", a.gpsd), ("--no-gps", True if a.no_gps else None),
                          ("--airband", a.airband), ("--airband-channels", a.airband_channels),
                          ("--aircraft-source", a.aircraft_source), ("--aircraft-log", a.aircraft_log)):
        if value is not None and not session_aio:
            ap.error("%s requires an AIO v2 RTL-SDR receiver; use --radio aiov2" % option)
    band = a.band or profile.default_band
    if band not in profile.bands:
        ap.error("--band %s is unavailable on %s; choose %s" % (band, selected, ", ".join(profile.bands)))
    mode = a.mode or ("WIFI" if selected == "ac1200" else "LIVE" if a.frequency is not None else "PANO")
    if mode not in profile.modes:
        ap.error("--mode %s is unavailable on %s; choose %s" % (
            mode, selected, ", ".join(name for name in profile.modes if name in MODE_CHOICES)))
    if session_aio:
        source, dwell, members, source_warning = aircraft_start or _aircraft_selection(a)
        if mode == "ADSB":
            a.frequency = aircraft_sources.SOURCES[source].mhz
    if mode == "DATA" and a.frequency is not None:
        from .packet_radio import BANDS, protocol
        if not protocol(round(a.frequency, profile.frequency_digits)):
            ap.error(BANDS)
    if mode == "FM":
        if a.frequency is not None and not FM_MIN_MHZ <= a.frequency <= FM_MAX_MHZ:
            ap.error("--frequency must be %g-%g MHz with --mode FM" % (FM_MIN_MHZ, FM_MAX_MHZ))
        if a.frequency is None:
            a.frequency = 98.0
    if mode in ("NFM", "AM", "USB", "LSB", "CW", "TETRA"):
        if a.frequency is None:
            ap.error("--mode %s requires --frequency for the channel to listen to" % mode)
        low = 0.35 if mode in ("USB", "LSB", "CW") else 29.05
        if not low <= a.frequency <= 1740:
            ap.error("--frequency must be %.2f-1740 MHz with --mode %s" % (low, mode))
        if mode in ("USB", "LSB", "CW") and 28.8 <= round(a.frequency, profile.frequency_digits) < 29.05:
            ap.error("--frequency from 28.8 up to 29.05 MHz is not used for %s; "
                     "the LO offset would change the HF path" % mode)
    if a.squelch is not None and mode not in ("NFM", "AM", "USB", "LSB", "CW", "ADSB"):
        ap.error("--squelch requires --mode NFM, AM, USB, LSB, CW or ADSB")
    if a.airband is not None and not 29.05 <= a.airband <= 1740:
        ap.error("--airband must be 29.05-1740 MHz, the AM voice range")
    if a.frequency is not None:
        if not profile.supports_frequency(a.frequency):
            ranges = ", ".join("%g-%g" % window for window in profile.rx_windows)
            grid = "; %g MHz grid" % profile.tune_grid_mhz if profile.tune_grid_mhz else ""
            ap.error("--frequency is outside the %s receiver's supported tuning (%s MHz%s)" % (selected, ranges, grid))
        if mode == "BLE":
            ap.error("--frequency needs --mode LIVE or PANO; BLE uses advertising channels")
        a.frequency = round(a.frequency, profile.frequency_digits)
        plan = profile.bands[band]
        if mode == "PANO" and not plan["f0"] <= a.frequency <= plan["f1"]:
            ap.error("--frequency is outside --band %s; use --mode LIVE or select another band" % band)

    listening_channels = None
    if session_aio:
        # The user can enter aircraft listening through an initially idle
        # AIO route. Validate its channel list before creating the app too.
        from .listen_channels import load_channels
        try:
            listening_channels = load_channels(a.airband_channels)
        except ValueError as exc:
            ap.error("--airband-channels: %s" % clean_text(str(exc), 1000))

    from .app import App
    from .engine import configure_start
    aio_factory = None
    if not a.demo and selected in ("aiov2", "mediatek", "c5"):
        from .aiov2 import AIOV2Radio
        receiver_options = {"device": a.device if a.device is not None else 0}
        if a.serial is not None:
            receiver_options["serial"] = a.serial
        if a.ppm is not None:
            receiver_options["ppm"] = a.ppm
        aio_factory = lambda: AIOV2Radio(**receiver_options)  # noqa: E731

    def c5_factory():
        # Discovery chooses a route, not a permanent tty name. USB recovery
        # can re-enumerate the board before a retry or its first selection.
        # Keep an explicit path and the legacy explicit-C5 fallback intact.
        if a.port or not detected_c5:
            candidate = C5Radio(a.port)
        else:
            from .proto import find_port
            port = find_port(espressif_only=True)
            if port is None:
                raise HogError("no ESP32-C5 found with an Espressif USB identity")
            candidate = C5Radio(port)
        # C5Radio construction only resolves a path; open() does the I/O.
        # Recheck legacy ttyACM fallback and USB rediscovery on every retry,
        # before the spectrum engine can open the configured ELRS bridge.
        if a.elrs_port and os.path.realpath(candidate.port_name) == os.path.realpath(a.elrs_port):
            raise HogError("C5 discovery selected the ELRS bridge; specify a separate C5 --port")
        return candidate

    if a.demo:
        from .demo import DemoRadio
        factory = DemoRadio
    elif selected == "aiov2":
        factory = aio_factory
    elif selected == "ac1200":
        if a.monitor:
            from .ac1200 import AC1200MonitorRadio
            factory = lambda: AC1200MonitorRadio(interface=a.wifi_interface)  # noqa: E731
        else:
            from .ac1200 import AC1200Radio
            factory = lambda: AC1200Radio(interface=a.wifi_interface)  # noqa: E731
    elif selected == "mediatek":
        from .mediatek import MediaTekRadio
        factory = lambda: MediaTekRadio(interface=a.wifi_interface)  # noqa: E731
    else:
        factory = c5_factory
    # A headless run draws no colours: it neither reads nor writes the choice.
    if a.theme or not headless:
        theme.apply(a.theme or theme.read_saved() or theme.DEFAULT)
    app = App(factory, demo=a.demo, size=a.size, headless=headless)
    if headless:
        startup.callback(app.scr.out.close)
    if not headless:
        app.theme_path = theme.saved_path()
    if a.elrs_port or a.elrs_transport is not None:
        if elrs_transport == "pocket-usb":
            from .pocket_usb import PocketUsbLink
            app.elrs_link = PocketUsbLink(a.elrs_port, baudrate=a.elrs_baud or 115200)
        else:
            from .elrs import ElrsLink
            app.elrs_link = ElrsLink(a.elrs_port, baudrate=a.elrs_baud or 400000)
    app.aircraft_log = None
    if a.aircraft_log is not None:
        from .aircraft_log import SightingLog
        try:
            app.aircraft_log = SightingLog(a.aircraft_log).open()
        except HogError as exc:
            ap.error("--aircraft-log: %s" % clean_text(str(exc), 1000))
        startup.callback(app.aircraft_log.close)
    if listening_channels is not None:
        app.listen_channels = listening_channels
        app.listen_channels_path = listening_channels.path if a.airband_channels is not None else None
        if not headless:
            from .aircraft_db import Directory
            from .aircraft_watch import Watchlist
            app.aircraft_db = Directory()
            app.aircraft_watch = Watchlist.load()
            if app.aircraft_watch.error:
                app.say("Cannot load aircraft-watch.json - " + clean_text(app.aircraft_watch.error, 240))
    app.state.profile = profile
    app.state.vtx_width = a.vtx_width
    app.video_port = a.video_port
    if not a.demo and selected in ("aiov2", "c5", "mediatek"):
        # Discovery only enumerates USB identities. Receivers are opened on
        # demand by the engine; experimental snapshots remain opt-in.
        from .radios import ReceiverRoute
        routes = [ReceiverRoute(profile, factory, validated=True,
                                resource="ac1200" if selected == "mediatek" else "")]
        if selected != "aiov2" and have_aio:
            routes.append(ReceiverRoute(AIOV2_PROFILE, aio_factory, validated=True))
        if selected != "c5" and detected_c5:
            routes.append(ReceiverRoute(C5_PROFILE, c5_factory, validated=True))
        if wifi_route:
            # Last, so a C5 keeps the 2.4 and 5 GHz band keys for its spectrum
            # and this card answers 6 GHz. The resource marks the card it
            # shares with the survey companion: a scan must have finished and
            # released the interface before monitor mode takes it.
            from .ac1200 import AC1200MonitorRadio
            from .radios import AC1200_MONITOR_PROFILE
            routes.append(ReceiverRoute(AC1200_MONITOR_PROFILE,
                                        lambda: AC1200MonitorRadio(interface=wifi_name),
                                        validated=True, resource="ac1200"))
        if len(routes) > 1 or selected == "mediatek":
            app.engine.configure_receivers(routes)
    if selected in ("ac1200", "mediatek") or wifi_route:
        # Passive observers beside the tuned receiver. Frames are read only
        # where the interface is a monitor: the snapshot session, or the
        # stock card taken into monitor mode. The Bluetooth reader starts
        # with a snapshot session or a standalone --monitor run, because an
        # idle controller's reset would take the receiver with it. A card
        # that joined an AIO or C5 session waits until that receiver opens:
        # a launch that never selects it sends the controller nothing, and
        # the open itself starts the scan. The scan-only stock driver still
        # waits for the Bluetooth view.
        def bluetooth_reader(state, lock):
            from .ac1200 import SYS_NET, find_interface
            from .bluetooth import BluetoothWorker, find_controller
            if a.bluetooth == "off":
                raise OSError("Bluetooth is switched off for this run (--bluetooth off)")
            interface = wifi_name or find_interface()
            try:
                device = str((SYS_NET / interface / "device").resolve(strict=True)) if interface else ""
            except OSError:
                device = ""
            name, description = find_controller(device, a.bluetooth or "")
            if name is None:
                raise OSError(description + "; name a controller with --bluetooth hciN")
            return BluetoothWorker(state, lock, name, description)

        monitor_reader = None
        if selected == "mediatek" or a.monitor or wifi_route:
            def monitor_reader(state, lock):
                from .wifi_monitor import MonitorWorker
                return MonitorWorker(wifi_name, state, lock)
        app.engine.configure_observers(
            monitor=monitor_reader, bluetooth=bluetooth_reader,
            bluetooth_at_start=(selected == "mediatek" or a.monitor) and a.bluetooth != "off")
    if companion:
        from .ac1200 import AC1200Radio
        app.engine.configure_wifi(lambda: AC1200Radio(interface=a.wifi_interface), auto_scan=bool(a.survey))
    app.gps_endpoint = None if a.no_gps else a.gpsd or ("127.0.0.1", 2947)
    if a.receiver_lat is not None:
        app.state.aircraft_receiver = (a.receiver_lat, a.receiver_lon)
    if session_aio:
        app.state.aircraft_source = source
        app.state.aircraft_dwell_s = dwell
        app.state.aircraft_scan_sources = members
        if source_warning:
            app.say(source_warning)
    configure_start(app.state, band, mode)
    if a.frequency is not None:
        app.state.centre_mhz = a.frequency
        plan = profile.bands[band]
        if plan["f0"] <= a.frequency <= plan["f1"]:
            app.state.band_mhz[band] = a.frequency
    if a.squelch is not None:
        app.state.voice_squelch_db = a.squelch
    if a.airband is not None:
        app.state.aircraft_comms_mhz = round(a.airband, AIOV2_PROFILE.frequency_digits)
    app.state.survey_dwell_ms = a.survey_dwell
    app.state.survey_band = survey_band
    app.state.survey_channel = a.survey_channel
    if a.mesh_endpoint:
        app.mesh.endpoint = a.mesh_endpoint
    if a.mesh:
        app.open_overlay("mesh")
    if a.elrs:
        app.open_overlay("elrs")
    # The Badger 2040 W link. --badge starts it with the session; the badge
    # panel (F5) starts and stops it later, with the same settings.
    def badge_position():
        """The receiver position the aircraft views use: manual, else the GPS fix."""
        if app.state.aircraft_receiver is not None:
            return app.state.aircraft_receiver
        client = app._gps_client
        fix = client.snapshot().fix if client is not None else None
        return fix.receiver if fix is not None else None

    def badge_exclude():
        # A card the session is listening with. An idle AC1200 is free for
        # the badge; a scan, the Wi-Fi receiver or Bluetooth names it, and
        # the network pauses until the card is free again.
        from .badge_link import radios_in_use
        return radios_in_use(app.engine, wifi_name)

    def release_badge_radio():
        network = app.badge.network
        return True if network is None else network.yield_if_excluded()

    app.badge.receiver = badge_position
    app.badge.exclude = badge_exclude
    app.engine.release_radio = release_badge_radio
    if a.badge is not None:
        app.badge.port = a.badge
    # hog's own network for the badge. A headless run is a check or a dump:
    # it puts an access point on the air only when told to.
    app.badge.access_point = a.badge_ap or ("off" if a.frames is not None else "auto")
    if not headless:
        from .badge_link import settings_path as badge_settings_path
        app.badge.settings_path = badge_settings_path()
    if a.badge is not None:
        startup.callback(app.badge.close)
        try:
            app.badge.start()
        except OSError as exc:
            ap.error("--badge: cannot listen on port %d: %s" % (a.badge, exc.strerror or exc))
    startup.pop_all()  # App.run owns these resources once startup succeeds.
    try:
        app.run(frames=a.frames, dump=a.dump, fps=a.fps, survey=a.survey)
    except OSError as exc:
        print("%s: %s" % (prog, clean_text(str(exc), 1000)), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        app.badge.close()                       # the radio goes back to what it was doing
    return 0


if __name__ == "__main__":
    sys.exit(main())
