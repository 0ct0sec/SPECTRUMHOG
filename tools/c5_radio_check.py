#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check SPECTRUMHOG 0.2 radio features on a connected C5 (receive only).

Exercises diagnostics, LED restoration, legacy and targeted passive surveys,
argument rejection and spectrum acquisition after each scan. Does not flash.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog.__main__ import path_argument  # noqa: E402
from hog.proto import C5Radio, HogError  # noqa: E402


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=path_argument, help="C5 serial port (default: auto-detect)")
    args = ap.parse_args()
    radio = C5Radio(args.port)
    original_led = None
    try:
        info = radio.open()
        require({"SURVEYCHAN", "HOGSTAT", "LED"} <= info.caps, "update to SPECTRUMHOG 0.2 firmware first")
        print(info.hog)
        before = radio.hog_status()
        original_led = bool(before["led"])
        require(before["min_heap"] <= before["heap"], "invalid minimum heap")
        require(before["largest"] <= before["heap"], "invalid largest heap block")
        print("status:", before, "temperature:", radio.temperature())
        for on in (False, True):
            radio.led(on)
            require(radio.hog_status()["led"] == int(on), "LED state did not change")
        for band, channel, mhz in ((2, 6, 2437), (5, 36, 5180), (0, 0, 2437)):
            start = time.monotonic()
            result = radio.survey(120, band, channel=channel)
            elapsed = time.monotonic() - start
            if channel:
                require(all(ap[1] == mhz for ap in result["aps"]), "targeted scan returned another channel")
            require(radio.hog_status()["led"] == 1, "survey changed the selected LED state")
            radio.gain_hardware()
            radio.bandwidth(0)
            radio.set_freq(mhz)
            spectrum = radio.spec(0, 256, 4)
            require(len(spectrum.as_db()) == 256, "spectrum did not resume after survey")
            print("survey band=%d channel=%d: %d APs in %.3f s; spectrum OK" %
                  (band, channel, len(result["aps"]), elapsed))
        for command in ("SURVEY 19 2", "SURVEY 120 0 6", "SURVEY 120 5 37",
                        "SURVEY -1 2", "SURVEY 120 2 6 extra", "LED 2"):
            try:
                radio.cmd(command)
            except HogError as exc:
                require("ERR " in str(exc), "invalid command did not return an explicit error")
            else:
                raise RuntimeError("firmware accepted " + command)
        after = radio.hog_status()
        require(after["uptime_ms"] >= before["uptime_ms"], "board restarted during checks")
        print("final status:", after)
    finally:
        primary_error = sys.exc_info()[1]
        try:
            if original_led is not None:
                radio.led(original_led)
        except (HogError, OSError) as exc:
            if primary_error is None:
                raise
            print("cleanup: LED restore failed: %s" % exc, file=sys.stderr)
        finally:
            radio.close()
    print("PASS: diagnostics, LED, passive surveys, argument checks and spectrum recovery")


if __name__ == "__main__":
    try:
        main()
    except (HogError, OSError, RuntimeError) as exc:
        print("FAIL:", exc, file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
