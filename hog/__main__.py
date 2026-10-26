# SPDX-License-Identifier: GPL-3.0-or-later
"""python3 -m hog [--port /dev/ttyACM0] [--demo] [--band 2.4|5|5lo|5hi] [--survey]"""
import argparse
import math
import sys
import threading


def positive_int(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a positive whole number") from None
    if value <= 0:
        raise argparse.ArgumentTypeError("use a positive whole number")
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
    ap = argparse.ArgumentParser(prog="hog", description="SPECTRUMHOG: SDR spectrum display for the uConsole + XIAO ESP32-C5")
    ap.add_argument("--port", help="serial port of the C5 (default: auto-detect)")
    ap.add_argument("--demo", action="store_true", help="synthetic radio, no hardware")
    ap.add_argument("--frames", type=positive_int, metavar="N", help="draw N frames without a terminal, then exit (N > 0)")
    ap.add_argument("--dump", help="write the last frame as text")
    ap.add_argument("--size", type=terminal_size, metavar="WxH", help="terminal size WxH, for a headless run (minimum: 40x12)")
    ap.add_argument("--fps", type=frame_rate, default=12.0, help="UI frames per second (default: %(default)s)")
    ap.add_argument("--mode", default="PANO", choices=["PANO", "LIVE", "BLE"], help="initial mode (default: %(default)s)")
    ap.add_argument("--band", default="2.4", choices=["2.4", "5", "5lo", "5hi"],
                    help="panorama: 2.4 (2400-2520), 5 (5150-5910), 5lo (5150-5350), 5hi (5470-5910)")
    ap.add_argument("--survey", action="store_true", help="Wi-Fi survey at start, then label the panorama")
    ap.add_argument("--survey-band", choices=["all", "2.4", "5"], default="all",
                    help="passive survey band (default: %(default)s)")
    ap.add_argument("--survey-dwell", type=survey_dwell, default=120, metavar="MS",
                    help="passive dwell per channel, 20–1500 ms (default: %(default)s)")
    ap.add_argument("--survey-channel", type=int, default=0, metavar="N",
                    help="one Wi-Fi channel; requires --survey-band 2.4 or 5 and SURVEYCHAN firmware (0: all)")
    a = ap.parse_args(argv)
    from .proto import validate_survey
    survey_band = {"all": 0, "2.4": 2, "5": 5}[a.survey_band]
    try:
        validate_survey(a.survey_dwell, survey_band, a.survey_channel)
    except ValueError as exc:
        ap.error("--survey-channel: %s" % exc)
    headless = a.frames is not None
    if not headless and not (sys.stdin.isatty() and sys.stdout.isatty()):
        ap.error("interactive mode needs a terminal; use --frames N for a headless run")

    from .app import App
    from .engine import configure_start
    if a.demo:
        from .demo import DemoRadio
        factory = DemoRadio
    else:
        from .proto import C5Radio
        factory = lambda: C5Radio(a.port)  # noqa: E731
    app = App(factory, demo=a.demo, size=a.size, headless=headless)
    configure_start(app.state, a.band, a.mode)
    app.state.survey_dwell_ms = a.survey_dwell
    app.state.survey_band = survey_band
    app.state.survey_channel = a.survey_channel
    try:
        app.run(frames=a.frames, dump=a.dump, fps=a.fps, survey=a.survey)
    except OSError as exc:
        print("hog: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
