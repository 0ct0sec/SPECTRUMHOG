#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bench smoke test for the SPECTRUMHOG firmware on the XIAO ESP32-C5.

Prints identity, runs one snapshot spectrum and sweeps both bands, then checks
continuous spectra, BLE and a passive Wi-Fi survey when the firmware advertises
them. Reports timings and skipped checks. Usage: tools/c5_smoke.py [/dev/ttyACM0]
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog.__main__ import path_argument  # noqa: E402
from hog.proto import C5Radio, HogError  # noqa: E402


def cleanup(action, label):
    """Report cleanup failures without hiding the check that already failed."""
    primary_error = sys.exc_info()[1]
    try:
        return action()
    except (HogError, OSError) as exc:
        if primary_error is None:
            raise
        print("cleanup: %s failed: %s" % (label, exc), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", nargs="?", type=path_argument,
                        help="C5 serial port (default: auto-detect)")
    args = parser.parse_args()
    r = C5Radio(args.port)
    try:
        check(r)
    finally:
        r.close()


def check(r):
    t = time.monotonic()
    info = r.open()
    print("port      :", r.port_name)
    print("INFO      :", info.family, info.protocol, info.mode, info.max_samples)
    print("CAPS      :", " ".join(sorted(info.caps)))
    print("FWOPT     :", info.fwopt)
    print("HOG       :", info.hog or "(not a SPECTRUMHOG build)")
    print("limits    :", {k: info.limits[k] for k in ("gain", "rates", "lockMHz", "maxSamples") if k in info.limits})
    print("temp      :", r.temperature(), "C")
    print("connect   : %.0f ms" % ((time.monotonic() - t) * 1000))

    r.set_freq(2437)
    t = time.monotonic()
    s = r.spec(0, 512, 8)
    db = s.as_db()
    print("SPEC 0 512 8 @2437: %d bins, device %d us, round trip %.1f ms, min %.1f max %.1f dB" %
          (s.nfft, s.elapsed_us, (time.monotonic() - t) * 1000, min(db), max(db)))

    t = time.monotonic()
    steps = r.sweep(2400, 2500, 20, 2, 256, 8)
    dt = time.monotonic() - t
    peaks = ", ".join("%d:%.0f" % (st.mhz, max(st.as_db())) for st in steps)
    print("SWEEP 2400-2500/20 rate2 256x8: %d steps in %.0f ms (%s)" % (len(steps), dt * 1000, peaks))

    t = time.monotonic()
    steps = r.sweep(5150, 5900, 40, 0, 512, 4)
    dt = time.monotonic() - t
    print("SWEEP 5150-5900/40 rate0 512x4: %d steps in %.0f ms, max %.0f dB" %
          (len(steps), dt * 1000, max(max(st.as_db()) for st in steps)))

    if "CSPEC" in info.caps:
        r.set_freq(2437)
        try:
            hdr = r.cspec_start(3, 256, 16, 1)
            n, t = 0, time.monotonic()
            for blk in r.cspec_iter():
                n += blk.lines
                if time.monotonic() - t >= 1.0:
                    break
            elapsed = time.monotonic() - t
            if not n:
                raise HogError("CSPEC ended without spectrum data")
        finally:
            end = cleanup(r.cspec_stop, "CSPEC stop")
        print("CSPEC 3 256 16: %s -> %d lines in %.3f s (%s)" % (hdr, n, elapsed, end))
    else:
        print("SKIP: continuous spectra (firmware does not advertise CSPEC)")

    if "GFSKPKT" in info.caps:
        r.set_freq(2426)
        r.gain_manual(60)
        try:
            r.gfsk_start(4, 2, 1000, 0, 64, chan=38)
            pk, ok, t = 0, 0, time.monotonic()
            deadline = t + 2.0
            for p in r.gfsk_iter(timeout=0.2, on_idle=lambda: time.monotonic() >= deadline):
                pk += 1
                ok += 1 if p.crc_ok else 0
                if time.monotonic() >= deadline:
                    break
            elapsed = time.monotonic() - t
        finally:
            try:
                end = cleanup(r.gfsk_stop, "GFSK stop")
            finally:
                cleanup(r.gain_hardware, "hardware gain restore")
        print("GFSK BLE ch38 %.3f s: %d packets, %d CRC ok (%s)" % (elapsed, pk, ok, end))
    else:
        print("SKIP: BLE packets (firmware does not advertise GFSKPKT)")
    print("tickles so far:", r.tickles)

    if "SURVEY" in info.caps:
        t = time.monotonic()
        res = r.survey(100, 2)
        print("SURVEY 100 2: %d channels, %d APs in %.0f ms" % (len(res["channels"]), len(res["aps"]), (time.monotonic() - t) * 1000))
        for ap in sorted(res["aps"], key=lambda a: -a[2])[:10]:
            print("   %s %5d MHz %4d dBm %3d MHz %s" % ap)
    else:
        print("SKIP: Wi-Fi survey (firmware does not advertise SURVEY)")


if __name__ == "__main__":
    try:
        main()
    except (HogError, OSError) as e:
        print("ERROR:", e, file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
