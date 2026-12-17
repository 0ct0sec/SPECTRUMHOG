#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Decode a broadcast station's RDS on the AIO v2 outside the terminal UI.

Streams one FM station for a few seconds through the same pieces the FM
audio mode uses (automatic gain, the FM demodulator's multiplex output and
hog's RDS decoder) and prints one line per second with the decoder state,
then the station data it has assembled: PI, name, type, radiotext, clock,
alternative frequencies and block statistics.

    tools/rds_probe.py 102.0
    tools/rds_probe.py --seconds 20 89.4

Nothing is played. The SDR rail has to be powered. RDS is what the station
transmits about itself; the probe does not verify it.
"""
import argparse
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog import fm, rds, rfauto  # noqa: E402
from hog.__main__ import device_serial, frequency_correction  # noqa: E402
from hog.aiov2 import AIOV2Radio  # noqa: E402
from hog.proto import HogError  # noqa: E402
from hog.radios import FM_MIN_MHZ, FM_MAX_MHZ  # noqa: E402


def probe(radio, mhz, gains, *, seconds=10.0, gain=None, clock=time.monotonic, out=None):
    """Stream `mhz` for `seconds`; print a row per second and return the final info."""
    out = sys.stdout if out is None else out
    lo = round(mhz + fm.LO_OFFSET_MHZ, 6)
    controller = None
    if gain is None:
        controller = rfauto.GainController(gains)
        radio.gain_manual(controller.index)
    else:
        radio.gain_manual(gain)
    radio.set_freq(lo)
    radio.sync()
    demod = fm.Demodulator(fm.SAMPLE_RATE, -fm.LO_OFFSET_MHZ * 1e6)
    decoder = rds.Decoder()
    print("  t   SNR   pilot  offset  sync  groups  blocks  bad  corr  name      (FM %.3f MHz, LO %.6f)"
          % (mhz, lo), file=out)
    pending = None
    started = clock()
    last_row = -1
    cost = 0.0
    blocks = 0
    while clock() - started < seconds:
        if pending is None:
            cap = radio.read_stream(fm.BLOCK_SAMPLES, 0)
        else:
            cap = radio.read_stream(fm.BLOCK_SAMPLES, 0, gain=pending)
            pending = None
        if controller is not None:
            index = controller.update(rfauto.levels(cap.iq), cap.n / cap.rate_hz)
            if index is not None:
                pending = index
        t0 = time.perf_counter()
        demod.process(cap.iq)
        info = decoder.process(demod.multiplex)
        cost += time.perf_counter() - t0
        blocks += 1
        _, snr = fm.station_quality(cap.iq, cap.rate_hz, -fm.LO_OFFSET_MHZ * 1e6)
        row = int(clock() - started)
        if row != last_row:
            last_row = row
            print("%3d  %5.1f  %5.3f  %+6.1f  %-4s  %6d  %6d  %3d  %4d  %s" % (
                row, snr, decoder.pilot_level, decoder.offset_hz, "yes" if info.synced else "no",
                info.groups, info.blocks, info.block_errors, info.corrected, info.ps or info.ps_partial), file=out)
    radio.stop_stream()
    print("decode    : %.1f ms per 100 ms block (FM demodulator + RDS)" % (1000 * cost / max(1, blocks)), file=out)
    print("PI        : %s" % ("--" if info.pi is None else "%04X" % info.pi), file=out)
    print("name      : %s" % (info.ps or (info.ps_partial + " (partial)" if info.ps_partial else "--")), file=out)
    print("type      : %s%s" % (info.pty_name or "--", "  (%s)" % info.ptyn if info.ptyn else ""), file=out)
    print("flags     : TP %s, TA %s, %s, %s" % (info.tp, info.ta, "music" if info.music else "speech",
                                               "stereo" if info.stereo else "mono"), file=out)
    print("radiotext : %s%s" % (info.rt or "--", "" if info.rt_complete else "  (partial)"), file=out)
    print("clock     : %s" % (info.ct or "--"), file=out)
    print("AF        : %s" % (", ".join("%.1f" % f for f in info.af) or "--"), file=out)
    print("groups    : %s" % (", ".join("%s x%d" % pair for pair in info.group_counts) or "--"), file=out)
    print("blocks    : %d, %d failed, %d corrected" % (info.blocks, info.block_errors, info.corrected), file=out)
    return info


def gain_argument(text):
    if text == "auto":
        return None
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("gain is 'auto' or a tuner gain index") from None
    if value < 0:
        raise argparse.ArgumentTypeError("gain index cannot be negative")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mhz", type=float, help="station frequency in MHz (%g to %g)" % (FM_MIN_MHZ, FM_MAX_MHZ))
    parser.add_argument("--seconds", type=float, default=10.0, help="stream time (default 10)")
    parser.add_argument("--gain", type=gain_argument, default=None, help="'auto' (default) or a tuner gain index")
    parser.add_argument("--device", type=int, default=0, help="RTL-SDR device index (default 0)")
    parser.add_argument("--serial", type=device_serial, default=None, help="select the receiver by USB serial")
    parser.add_argument("--ppm", type=frequency_correction, default=0, help="frequency correction in ppm")
    args = parser.parse_args(argv)
    if not (math.isfinite(args.seconds) and 0 < args.seconds <= 300):
        parser.error("--seconds must be between 0 and 300")
    if not FM_MIN_MHZ <= args.mhz <= FM_MAX_MHZ:
        parser.error("frequency must be %g to %g MHz" % (FM_MIN_MHZ, FM_MAX_MHZ))
    radio = AIOV2Radio(args.device, serial=args.serial, ppm=args.ppm)
    try:
        info = radio.open()
        gains = tuple(info.limits.get("gain_values", ()))
        print("receiver  :", radio.port_name, info.family, "%d gain steps" % len(gains))
        probe(radio, args.mhz, gains, seconds=args.seconds, gain=args.gain)
    except HogError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    finally:
        radio.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
