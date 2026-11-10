#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure open/close, cancellation and abandoned-capture recovery on a live snapshot session.

    tools/mediatek_lifecycle.py --interface wlan1 --frequency 5530 --cycles 20 --output /tmp/lifecycle.json

The snapshot-only driver and monitor interface must already be set up (see
tools/mediatek_session.py). Three bounded checks run in order:

  cycles     open, tune, one snapshot, close, repeated
  cancel     cancel the host's wait at several points of a capture, confirm
             the device stop, then require a clean snapshot afterwards
  abandon    trigger a capture and close without reading it, then reopen and
             require a clean snapshot

Every figure is one measurement on one board, not a worst-case bound. Run it
under a wall-clock limit: a kernel call that never returns cannot be
interrupted from inside this process.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog.mediatek import IOC_SNAPSHOT, MediaTekRadio, PROFILE  # noqa: E402
from hog.proto import HogCancelled, HogError  # noqa: E402

SCHEMA = "spectrumhog.mediatek.lifecycle.v1"
# cancelled() is asked once before the trigger and then once per read wait, so
# these indices cancel right after the trigger and during the drain.
CANCEL_POINTS = (2, 3, 4, 6)


def _timed(action):
    started = time.monotonic()
    result = action()
    return result, (time.monotonic() - started) * 1000


def _summary(values):
    values = sorted(values)
    return {"count": len(values), "min_ms": values[0], "median_ms": values[len(values) // 2],
            "max_ms": values[-1]} if values else {"count": 0}


def cycles(make_radio, mhz, count):
    """Independent sessions: each must open idle, capture once and confirm its stop."""
    rows, failures = [], []
    for index in range(count):
        radio = make_radio()
        row = {"index": index}
        try:
            _, row["open_ms"] = _timed(radio.open)
            _, row["tune_ms"] = _timed(lambda: radio.set_freq(mhz))
            _, row["snapshot_ms"] = _timed(lambda: radio.spec(0, 1024, 1))
            row["generation"] = radio.last_snapshot.generation
        except (HogError, OSError) as exc:
            row["error"] = str(exc)
        try:
            _, row["close_ms"] = _timed(radio.close)
        except (HogError, OSError) as exc:
            row["close_error"] = str(exc)
        if "error" in row or "close_error" in row:
            failures.append(index)
        rows.append(row)
    return {"requested": count, "failures": failures,
            "open": _summary([r["open_ms"] for r in rows if "open_ms" in r]),
            "snapshot": _summary([r["snapshot_ms"] for r in rows if "snapshot_ms" in r]),
            "close": _summary([r["close_ms"] for r in rows if "close_ms" in r]),
            "rows": rows}


def cancellations(make_radio, mhz, points=CANCEL_POINTS):
    """Cancel one capture per point inside a single session, then capture cleanly."""
    radio = make_radio()
    rows, failures = [], []
    radio.open()
    try:
        radio.set_freq(mhz)
        for point in points:
            calls = {"n": 0}

            def cancelled():
                calls["n"] += 1
                return calls["n"] >= point

            row = {"cancel_at_check": point}
            radio.cancelled = cancelled
            started = time.monotonic()
            try:
                radio.spec(0, 1024, 1)
                row["outcome"] = "completed before the cancel point"
            except HogCancelled:
                # Reaching here means the transport's STOP ioctl returned success.
                row["outcome"] = "cancelled; device stop confirmed"
            except (HogError, OSError) as exc:
                row["outcome"], row["error"] = "error", str(exc)
            row["elapsed_ms"] = (time.monotonic() - started) * 1000
            radio.cancelled = lambda: False
            try:
                _, row["next_snapshot_ms"] = _timed(lambda: radio.spec(0, 1024, 1))
            except (HogError, OSError) as exc:
                row["next_error"] = str(exc)
                # Retune as the engine's recovery would; record whether that suffices.
                try:
                    radio.set_freq(mhz)
                    radio.spec(0, 1024, 1)
                    row["recovered_by_retune"] = True
                except (HogError, OSError) as again:
                    row["recovered_by_retune"], row["retune_error"] = False, str(again)
            if "error" in row or "next_error" in row:
                failures.append(point)
            rows.append(row)
    finally:
        radio.cancelled = lambda: False
        radio.close()
    return {"failures": failures, "rows": rows,
            "stale_records": getattr(radio.transport, "stale_records", 0)}


def abandoned(make_radio, mhz, count):
    """Trigger and close without reading; the next session must still capture cleanly."""
    rows, failures = [], []
    for index in range(count):
        row = {"index": index}
        radio = make_radio()
        try:
            radio.open()
            radio.set_freq(mhz)
            radio.transport._ioctl(IOC_SNAPSHOT)
            _, row["close_after_trigger_ms"] = _timed(radio.close)
        except (HogError, OSError) as exc:
            row["error"] = str(exc)
            try:
                radio.close()
            except (HogError, OSError):
                pass
        radio = make_radio()
        try:
            radio.open()
            radio.set_freq(mhz)
            _, row["next_snapshot_ms"] = _timed(lambda: radio.spec(0, 1024, 1))
        except (HogError, OSError) as exc:
            row["next_error"] = str(exc)
        finally:
            try:
                radio.close()
            except (HogError, OSError) as exc:
                row["close_error"] = str(exc)
        if any(key in row for key in ("error", "next_error", "close_error")):
            failures.append(index)
        rows.append(row)
    return {"requested": count, "failures": failures, "rows": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--interface", required=True, help="exact MT7921 interface in monitor mode")
    parser.add_argument("--frequency", type=float, default=5530.0, help="RAW80 centre MHz (default 5530)")
    parser.add_argument("--cycles", type=int, default=20, help="open/close sessions (default 20)")
    parser.add_argument("--abandon", type=int, default=5, help="abandoned captures (default 5)")
    parser.add_argument("--output", type=Path, required=True, help="new JSON report")
    args = parser.parse_args(argv)
    if not PROFILE.supports_frequency(args.frequency):
        parser.error("RAW80 centres must be exact 5 MHz steps from 5035 to 5965 MHz")
    if not 1 <= args.cycles <= 1000 or not 0 <= args.abandon <= 100:
        parser.error("cycles must be 1 to 1000 and abandon 0 to 100")
    if args.output.exists():
        parser.error("report already exists: %s" % args.output)
    make_radio = lambda: MediaTekRadio(args.interface)  # noqa: E731
    report = {"schema": SCHEMA, "interface": args.interface, "frequency_mhz": args.frequency,
              "started_unix": time.time(), "hardware_rf_validated": False}
    started = time.monotonic()
    for name, check in (("cycles", lambda: cycles(make_radio, args.frequency, args.cycles)),
                        ("cancel", lambda: cancellations(make_radio, args.frequency)),
                        ("abandon", lambda: abandoned(make_radio, args.frequency, args.abandon))):
        try:
            report[name] = check()
        except (HogError, OSError) as exc:
            report[name] = {"failures": ["setup"], "error": str(exc)}
        # Keep what has been measured even if a later check never returns.
        report["elapsed_s"] = time.monotonic() - started
        args.output.write_text(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    failed = [name for name in ("cycles", "cancel", "abandon") if report[name].get("failures")]
    for name in ("cycles", "cancel", "abandon"):
        print("%s: %s" % (name, "FAILED %s" % report[name]["failures"] if name in failed else "ok"))
    if not math.isfinite(report["elapsed_s"]):
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
