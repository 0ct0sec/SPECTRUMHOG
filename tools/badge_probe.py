#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bench check of the Badger 2040 W link, outside the terminal UI.

Runs a headless session that serves the badge, and reports what the badge
does: when it connects, each picture it shows with the time its e-paper
took and the Wi-Fi level it reports, each button, each sleep. Like hog
itself it puts hog's own network on the air for the badge, on a Wi-Fi radio
that has no network; --ap names a radio or switches that off. Start the
app on the badge (its launcher, or tools/badger_install.py --run) and press
its buttons while this runs.

    tools/badge_probe.py --demo                      synthetic radio, 60 s
    tools/badge_probe.py --demo --ap wlan0           ... with hog's network on wlan0, which leaves
                                                     its own network for the length of the run
    tools/badge_probe.py --demo --ap off             ... on a network both are on already
    tools/badge_probe.py --seconds 120               AIO v2, LIVE at 98 MHz
    tools/badge_probe.py --mode ADSB --seconds 180   aircraft (readsb on PATH)
    tools/badge_probe.py --save shot.png             keep the last picture shown
    tools/badge_probe.py --demo --sleep 1 --idle 15 --seconds 300
                                                     let the badge sleep between pictures

Nothing is played unless an audio mode is chosen (--mode FM, or from the
badge's menu). The exit status is 0 when the badge showed a picture.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog import badge_canvas, badge_net, badge_proto  # noqa: E402
from hog.badge_server import BadgeServer  # noqa: E402
from hog.badge_views import BadgeHead  # noqa: E402

MODES = ("PANO", "LIVE", "FM", "NFM", "AM", "ADSB")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Serve a Badger 2040 W from a headless session and report the link.")
    parser.add_argument("--demo", action="store_true", help="synthetic radio instead of the AIO v2")
    parser.add_argument("--seconds", type=float, default=60.0, help="how long to run (default: %(default)s)")
    parser.add_argument("--mode", choices=MODES, help="starting mode (default: LIVE, or PANO with --demo)")
    parser.add_argument("--frequency", type=float, help="starting frequency in MHz (default: 98)")
    parser.add_argument("--serial", help="RTL-SDR USB serial number")
    parser.add_argument("--port", type=int, default=badge_proto.PORT, help="badge link port (default: %(default)s)")
    parser.add_argument("--ap", default="auto", metavar="auto|off|IFACE",
                        help="hog's own network for the badge: auto (default) on a Wi-Fi radio that has no "
                             "network, IFACE on that interface, which leaves its network for the run, off for none")
    parser.add_argument("--interval", type=float, help="seconds between pictures (default: the badge's setting, 2)")
    parser.add_argument("--save", metavar="PNG", help="write the last picture the badge showed to this file")
    parser.add_argument("--sleep", type=int, metavar="MIN", help="start with 'Sleep between pictures' at MIN minutes; "
                                                                "0 switches off the setting the badge kept")
    parser.add_argument("--idle", type=int, metavar="S", help="seconds after the last button before a badge "
                                                              "allowed to sleep does (default: 60)")
    args = parser.parse_args(argv)
    if not args.seconds > 0:
        parser.error("--seconds must be positive")
    try:
        badge_net.interface_argument(args.ap)
    except ValueError as exc:
        parser.error("--ap %s" % exc)

    from hog.app import App
    from hog.engine import configure_start
    if args.demo:
        from hog.demo import DemoRadio
        from hog.radios import C5_PROFILE as profile
        factory, band, mode = DemoRadio, profile.default_band, args.mode or "PANO"
    else:
        from hog.aiov2 import AIOV2Radio
        from hog.radios import AIOV2_PROFILE as profile
        options = {"serial": args.serial} if args.serial else {"device": 0}
        factory, band, mode = (lambda: AIOV2Radio(**options)), "fm", args.mode or "LIVE"
    if mode not in profile.modes:
        parser.error("--mode %s is not a mode of this receiver" % mode)
    app = App(factory, demo=args.demo, size=(124, 27), headless=True)
    app.state.profile = profile
    configure_start(app.state, band, mode)
    if not args.demo:
        app.state.centre_mhz = 1090.0 if mode == "ADSB" else args.frequency or 98.0
    app.gps_endpoint = None
    # A bench check is quiet: no arrival and departure callouts in aircraft mode.
    from hog import aircraft_audio
    aircraft_audio.Player.notify = lambda self, *arguments, **options: None

    started = time.monotonic()

    def say(text):
        print("%6.1f s  %s" % (time.monotonic() - started, text), flush=True)

    head = BadgeHead(app.engine, app.state, app.lock, receiver=lambda: app.state.aircraft_receiver)
    if args.interval:
        head.interval_s = args.interval
    if args.sleep:
        head.sleep_min = args.sleep
    if args.idle is not None:
        from hog import badge_server
        badge_server.IDLE_BEFORE_SLEEP_S = max(0, args.idle)
    try:
        server = BadgeServer(head, port=args.port, log=say)
    except OSError as exc:
        print("badge_probe: cannot listen on port %d: %s" % (args.port, exc.strerror or exc), file=sys.stderr)
        return 1
    if args.sleep == 0:
        server.sleep_is_set()               # do not take the badge's kept setting over: it is being switched off
    network = None
    try:
        paired = badge_net.load()
    except badge_net.NetworkError as exc:
        paired = None
        say("Badge network: %s" % exc)
    if paired is not None:
        server.paired_name = paired.ssid
    if args.ap != "off":
        if paired is None:
            say("Badge network not started: no badge is paired (tools/badger_install.py)")
        else:
            from hog.ac1200 import list_devices
            network = badge_net.BadgeNetwork(paired, interface=args.ap,
                                             exclude={device.interface for device in list_devices()}, log=say)
            network.start()
    times = []
    pressed = []
    key = head.key

    def reported_key(button, kind=badge_proto.PRESS, count=1):
        name = "%s%s" % (badge_proto.BUTTON_NAMES.get(button, button),
                         {badge_proto.LONG: " held", badge_proto.REPEAT: " repeating"}.get(kind, ""))
        pressed.append(name)
        key(button, kind, count)
        say("button %s -> %s" % (name, ", ".join(" ".join(map(str, (c, *a))) for c, a in posted[-3:]) or "the badge's own"))
        del posted[:]

    posted = []
    post = app.engine.post

    def reported_post(command, *arguments):
        posted.append((command, arguments))
        return post(command, *arguments)

    head._post = lambda command, *arguments: setattr(head, "pending", reported_post(command, *arguments))
    head.key = reported_key

    class Link(dict):
        """The server's notes about the badge; a new picture count is a line of the report."""

        def update(self, **fields):
            before = self.get("shown", 0)
            super().update(**fields)
            if self.get("shown", 0) != before:
                times.append(self.get("shown_ms", 0))
                supply = self.get("supply")
                volts = badge_proto.supply_volts(supply)
                say("picture %d shown in %d ms, Wi-Fi %s dBm%s%s" % (
                    self["shown"], self.get("shown_ms", 0), self.get("rssi", "?"),
                    {"own": ", hog's own network", "shared": ", a shared network"}.get(self.get("net"), ""),
                    ", on USB power" if supply == badge_proto.SUPPLY_USB else
                    ", battery %.2f V" % volts if volts is not None else ""))

    head.link = Link()
    say("serving on port %d for %.0f s; %s %s" % (server.port, args.seconds,
                                                  "demo radio" if args.demo else "AIO v2", mode))
    server.start()
    try:
        app.run(frames=max(1, int(args.seconds * 12)), fps=12.0)
    finally:
        picture = server.last_picture()
        if network is not None:
            network.close()                 # the radio goes back to what it was doing
        server.close()
    if not times:
        say("no badge showed a picture: is the app running on it, and paired with this uConsole?")
        return 1
    say("%d pictures; e-paper update %d-%d ms, median %d ms; %d button events" % (
        len(times), min(times), max(times), sorted(times)[len(times) // 2], len(pressed)))
    if args.save and picture is not None:
        with open(args.save, "wb") as file:
            file.write(badge_canvas.png(picture, 3))
        say("last picture saved to %s" % args.save)
    return 0


if __name__ == "__main__":
    sys.exit(main())
