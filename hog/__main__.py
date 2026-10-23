# SPDX-License-Identifier: GPL-3.0-or-later
"""python3 -m hog [--port /dev/ttyACM0] [--demo] [--band 2.4|5|5lo|5hi] [--survey]"""
import argparse
import sys


def main():
    ap = argparse.ArgumentParser(prog="hog", description="SPECTRUMHOG: SDR spectrum display for the uConsole + XIAO ESP32-C5")
    ap.add_argument("--port", help="serial port of the C5 (default: auto-detect)")
    ap.add_argument("--demo", action="store_true", help="synthetic radio, no hardware")
    ap.add_argument("--frames", type=int, help="draw N frames, then exit")
    ap.add_argument("--dump", help="write the last frame as text")
    ap.add_argument("--size", help="terminal size WxH, for a headless run")
    ap.add_argument("--fps", type=float, default=12.0, help="UI frames per second (default: %(default)s)")
    ap.add_argument("--mode", default="PANO", choices=["PANO", "LIVE", "BLE"], help="initial mode (default: %(default)s)")
    ap.add_argument("--band", default="2.4", choices=["2.4", "5", "5lo", "5hi"],
                    help="panorama: 2.4 (2400-2520), 5 (5150-5910), 5lo (5150-5350), 5hi (5470-5910)")
    ap.add_argument("--survey", action="store_true", help="Wi-Fi survey at start, then label the panorama")
    a = ap.parse_args()

    from .app import App
    from .engine import configure_start
    if a.demo:
        from .demo import DemoRadio
        factory = DemoRadio
    else:
        from .proto import C5Radio
        factory = lambda: C5Radio(a.port)  # noqa: E731
    size = tuple(int(v) for v in a.size.lower().split("x")) if a.size else None
    headless = a.frames is not None
    app = App(factory, demo=a.demo, size=size, headless=headless)
    configure_start(app.state, a.band, a.mode)
    app.run(frames=a.frames, dump=a.dump, fps=a.fps, survey=a.survey)
    return 0


if __name__ == "__main__":
    sys.exit(main())
