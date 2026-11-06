# SPDX-License-Identifier: GPL-3.0-or-later
"""python3 -m hog [--radio auto|c5|aiov2] [--frequency MHz] [--demo]"""
import argparse
import ipaddress
import math
import sys
import threading

# Modes that can start from the command line; VTX and WIFI are entered from
# the running UI only, so a receiver's mode list is filtered by this.
MODE_CHOICES = ("PANO", "LIVE", "BLE", "FM", "NFM", "AM", "ADSB")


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


def gpsd_endpoint(text):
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
        raise argparse.ArgumentTypeError("use HOST:PORT, for example 127.0.0.1:2947 or [::1]:2947") from None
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


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(prog="hog", description="SPECTRUMHOG: uConsole spectrum display for XIAO ESP32-C5 and AIO v2 RTL-SDR")
    ap.add_argument("--keys", choices=("c5", "aiov2"),
                    help="print the receiver's keyboard reference as Markdown, then exit")
    ap.add_argument("--radio", choices=["auto", "c5", "aiov2"], default="auto",
                    help="receiver (default: auto; prefer C5, then AIO v2 RTL-SDR)")
    ap.add_argument("--port", type=path_argument, help="serial port of the C5 (default: auto-detect)")
    receiver = ap.add_mutually_exclusive_group()
    receiver.add_argument("--device", type=device_index, metavar="N", help="RTL-SDR device index, starting at 0 (AIO v2 only)")
    receiver.add_argument("--serial", type=device_serial, metavar="SERIAL",
                          help="exact RTL-SDR USB serial number; resolved again on reconnect (AIO v2 only)")
    ap.add_argument("--list-devices", action="store_true", help="list RTL-SDR USB indices and serial numbers, then exit")
    ap.add_argument("--ppm", type=frequency_correction, metavar="N",
                    help="RTL-SDR frequency correction, -1000 to 1000 ppm (AIO v2 only; default: 0)")
    ap.add_argument("--frequency", type=frequency_mhz, metavar="MHz",
                    help="initial frequency in MHz; selects LIVE unless --mode is given")
    ap.add_argument("--receiver-lat", type=receiver_latitude, metavar="DEG",
                    help="receiver latitude for aircraft range/bearing; requires --receiver-lon (AIO v2 only)")
    ap.add_argument("--receiver-lon", type=receiver_longitude, metavar="DEG",
                    help="receiver longitude for aircraft range/bearing; requires --receiver-lat (AIO v2 only)")
    gps = ap.add_mutually_exclusive_group()
    gps.add_argument("--gpsd", type=gpsd_endpoint, metavar="HOST:PORT",
                     help="aircraft GPS service (AIO v2; default: 127.0.0.1:2947; manual coordinates take precedence)")
    gps.add_argument("--no-gps", action="store_true", help="disable the aircraft gpsd watcher (AIO v2)")
    ap.add_argument("--demo", action="store_true", help="synthetic radio, no hardware")
    ap.add_argument("--frames", type=positive_int, metavar="N", help="draw N frames without a terminal, then exit (N > 0)")
    ap.add_argument("--dump", type=path_argument, help="write the last frame as text")
    ap.add_argument("--size", type=terminal_size, metavar="WxH", help="terminal size WxH, for a headless run (minimum: 40x12)")
    ap.add_argument("--fps", type=frame_rate, default=12.0, help="UI frames per second (default: %(default)s)")
    ap.add_argument("--mode", choices=list(MODE_CHOICES),
                    help="initial mode; AIO v2: FM broadcast, NFM/AM voice, ADSB aircraft (needs readsb); default: PANO, or LIVE with --frequency")
    ap.add_argument("--squelch", type=squelch_db, metavar="DB",
                    help="AM/NFM and aircraft airband squelch threshold, 0-40 dB; 0 opens audio (default: 8)")
    ap.add_argument("--airband", type=frequency_mhz, metavar="MHz",
                    help="aircraft-mode listening channel, AM voice 29.05-1740 MHz, opened with L "
                         "(AIO v2 only; default: 121.5)")
    ap.add_argument("--airband-channels", type=path_argument, metavar="FILE",
                    help="JSON list of named AM listening channels (AIO v2; default: user config or bundled Krakow list)")
    ap.add_argument("--aircraft-log", type=path_argument, metavar="FILE",
                    help="append one JSON line per aircraft sighting when it leaves the live list (AIO v2)")
    ap.add_argument("--band", choices=["2.4", "5", "5lo", "5hi", "fm", "air", "2m", "70cm", "ism"],
                    help="panorama MHz: C5 2.4 (2400-2520), 5 (5150-5910), 5lo (5150-5350), 5hi (5470-5910); "
                         "AIO v2 fm/air/2m/70cm/ism (default: 2.4 or fm)")
    ap.add_argument("--survey", action="store_true", help="Wi-Fi survey at start, then label the panorama")
    ap.add_argument("--survey-band", choices=["all", "2.4", "5"], default="all",
                    help="passive survey band (default: %(default)s)")
    ap.add_argument("--survey-dwell", type=survey_dwell, default=120, metavar="MS",
                    help="passive dwell per channel, 20–1500 ms (default: %(default)s)")
    ap.add_argument("--survey-channel", type=int, default=0, metavar="N",
                    help="one Wi-Fi channel; requires --survey-band 2.4 or 5 and SURVEYCHAN firmware (0: all)")
    a = ap.parse_args(argv)
    if a.keys:
        # Reject explicit operational options even when they equal defaults.
        # All launch options are long options; argparse has already validated
        # their spelling and values (including any unambiguous abbreviation).
        conflicts = [value.split("=", 1)[0] for value in argv
                     if value.startswith("--") and not "--keys".startswith(value.split("=", 1)[0])]
        if conflicts:
            ap.error("--keys cannot be used with %s" % conflicts[0])
        from .key_reference import markdown
        print(markdown(a.keys), end="")
        return 0
    from .proto import C5Radio, HogError, clean_text, find_port, validate_survey
    from .radios import AIOV2_PROFILE, C5_PROFILE
    if a.list_devices:
        conflicts = (("--radio c5", a.radio == "c5"), ("--port", a.port is not None),
                     ("--demo", a.demo), ("--device", a.device is not None),
                     ("--serial", a.serial is not None), ("--ppm", a.ppm is not None),
                     ("--receiver-lat", a.receiver_lat is not None),
                     ("--receiver-lon", a.receiver_lon is not None),
                     ("--gpsd", a.gpsd is not None), ("--no-gps", a.no_gps),
                     ("--frequency", a.frequency is not None), ("--frames", a.frames is not None),
                     ("--dump", a.dump is not None), ("--size", a.size is not None),
                     ("--mode", a.mode is not None), ("--band", a.band is not None),
                     ("--squelch", a.squelch is not None), ("--airband", a.airband is not None),
                     ("--airband-channels", a.airband_channels is not None),
                     ("--aircraft-log", a.aircraft_log is not None),
                     ("--survey", a.survey), ("--survey-band", a.survey_band != "all"),
                     ("--survey-dwell", a.survey_dwell != 120), ("--survey-channel", a.survey_channel != 0),
                     ("--fps", a.fps != 12.0))
        for option, supplied in conflicts:
            if supplied:
                ap.error("--list-devices cannot be used with %s" % option)
        from .aiov2 import list_devices
        try:
            devices = list_devices()
        except (HogError, OSError) as exc:
            print("hog: %s" % clean_text(str(exc), 1000), file=sys.stderr)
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
    survey_band = {"all": 0, "2.4": 2, "5": 5}[a.survey_band]
    try:
        validate_survey(a.survey_dwell, survey_band, a.survey_channel)
    except ValueError as exc:
        ap.error("--survey-channel: %s" % exc)
    headless = a.frames is not None
    if not headless and not (sys.stdin.isatty() and sys.stdout.isatty()):
        ap.error("interactive mode needs a terminal; use --frames N for a headless run")

    if a.radio == "aiov2" and a.port:
        ap.error("--port selects a C5 serial receiver; it cannot be used with --radio aiov2")
    if a.demo and a.radio == "aiov2":
        ap.error("--demo simulates the C5; it cannot be used with --radio aiov2")
    selected = a.radio
    if a.demo or a.port:
        selected = "c5"
    elif selected == "auto":
        selected = "c5"
        if not find_port(espressif_only=True):
            from .aiov2 import device_count
            try:
                if device_count() > 0:
                    selected = "aiov2"
            except (HogError, OSError):
                pass  # C5 operation does not require the RTL-SDR library.
    profile = AIOV2_PROFILE if selected == "aiov2" else C5_PROFILE
    for option, value in (("--device", a.device), ("--serial", a.serial), ("--ppm", a.ppm),
                          ("--receiver-lat", a.receiver_lat), ("--receiver-lon", a.receiver_lon),
                          ("--gpsd", a.gpsd), ("--no-gps", True if a.no_gps else None),
                          ("--airband", a.airband), ("--airband-channels", a.airband_channels),
                          ("--aircraft-log", a.aircraft_log)):
        if value is not None and selected != "aiov2":
            ap.error("%s requires an AIO v2 RTL-SDR receiver; use --radio aiov2" % option)
    band = a.band or profile.default_band
    if band not in profile.bands:
        ap.error("--band %s is unavailable on %s; choose %s" % (band, selected, ", ".join(profile.bands)))
    mode = a.mode or ("LIVE" if a.frequency is not None else "PANO")
    if mode not in profile.modes:
        ap.error("--mode %s is unavailable on %s; choose %s" % (
            mode, selected, ", ".join(name for name in profile.modes if name in MODE_CHOICES)))
    if mode == "ADSB":
        if a.frequency is not None and a.frequency != 1090.0:
            ap.error("--frequency must be 1090 MHz with --mode ADSB")
        a.frequency = 1090.0
    if mode == "FM":
        if a.frequency is not None and not 88 <= a.frequency <= 108:
            ap.error("--frequency must be 88-108 MHz with --mode FM")
        if a.frequency is None:
            a.frequency = 98.0
    if mode in ("NFM", "AM"):
        if a.frequency is None:
            ap.error("--mode %s requires --frequency for the channel to listen to" % mode)
        if not 29.05 <= a.frequency <= 1740:
            ap.error("--frequency must be 29.05-1740 MHz with --mode %s" % mode)
    if a.squelch is not None and mode not in ("NFM", "AM", "ADSB"):
        ap.error("--squelch requires --mode NFM, AM or ADSB")
    if a.airband is not None and not 29.05 <= a.airband <= 1740:
        ap.error("--airband must be 29.05-1740 MHz, the AM voice range")
    if a.survey and selected == "aiov2":
        ap.error("--survey needs the C5 Wi-Fi receiver")
    if a.frequency is not None:
        if not any(lo <= a.frequency <= hi for lo, hi in profile.rx_windows):
            ranges = ", ".join("%g-%g" % window for window in profile.rx_windows)
            ap.error("--frequency is outside the %s receiver (%s MHz)" % (selected, ranges))
        if mode == "BLE":
            ap.error("--frequency needs --mode LIVE or PANO; BLE uses advertising channels")
        a.frequency = round(a.frequency, profile.frequency_digits)
        plan = profile.bands[band]
        if mode == "PANO" and not plan["f0"] <= a.frequency <= plan["f1"]:
            ap.error("--frequency is outside --band %s; use --mode LIVE or select another band" % band)

    listening_channels = None
    if selected == "aiov2":
        from .listen_channels import load_channels
        try:
            listening_channels = load_channels(a.airband_channels)
        except ValueError as exc:
            ap.error("--airband-channels: %s" % clean_text(str(exc), 1000))

    from .app import App
    from .engine import configure_start
    if a.demo:
        from .demo import DemoRadio
        factory = DemoRadio
    elif selected == "aiov2":
        from .aiov2 import AIOV2Radio
        receiver_options = {"device": a.device if a.device is not None else 0}
        if a.serial is not None:
            receiver_options["serial"] = a.serial
        if a.ppm is not None:
            receiver_options["ppm"] = a.ppm
        factory = lambda: AIOV2Radio(**receiver_options)  # noqa: E731
    else:
        factory = lambda: C5Radio(a.port)  # noqa: E731
    app = App(factory, demo=a.demo, size=a.size, headless=headless)
    app.aircraft_log = None
    if a.aircraft_log is not None:
        from .aircraft_log import SightingLog
        try:
            app.aircraft_log = SightingLog(a.aircraft_log).open()
        except HogError as exc:
            ap.error("--aircraft-log: %s" % clean_text(str(exc), 1000))
    if listening_channels is not None:
        app.listen_channels = listening_channels
        app.listen_channels_path = listening_channels.path if a.airband_channels is not None else None
    app.state.profile = profile
    app.gps_endpoint = None if a.no_gps else a.gpsd or ("127.0.0.1", 2947)
    if a.receiver_lat is not None:
        app.state.aircraft_receiver = (a.receiver_lat, a.receiver_lon)
    configure_start(app.state, band, mode)
    if a.frequency is not None:
        app.state.centre_mhz = a.frequency
        plan = profile.bands[band]
        if plan["f0"] <= a.frequency <= plan["f1"]:
            app.state.band_mhz[band] = a.frequency
    if a.squelch is not None:
        app.state.voice_squelch_db = a.squelch
    if a.airband is not None:
        app.state.aircraft_comms_mhz = round(a.airband, profile.frequency_digits)
    app.state.survey_dwell_ms = a.survey_dwell
    app.state.survey_band = survey_band
    app.state.survey_channel = a.survey_channel
    try:
        app.run(frames=a.frames, dump=a.dump, fps=a.fps, survey=a.survey)
    except OSError as exc:
        print("hog: %s" % clean_text(str(exc), 1000), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
