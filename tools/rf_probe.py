#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise hog's automatic RF on the AIO v2 outside the terminal UI.

Streams one channel for a few seconds through the pieces the audio modes
use: block level statistics feeding the automatic gain controller (a new
index travels with the next stream read, as in the engine), the FM, AM or
NFM demodulator with its carrier measurement and AFC, and the receiver
reference-error estimate. One line per 100 ms block, then a summary.

    tools/rf_probe.py --mode FM 98.0
    tools/rf_probe.py --mode AM --seconds 8 121.5
    tools/rf_probe.py --mode NFM --gain 20 145.5     # fixed gain; AFC only

Nothing is played. The SDR rail has to be powered. Levels are relative;
the carrier offset is the received transmitter's, so one channel's ppm vote
is only as good as that transmitter's own reference. The gain column is the
index sent with that block's read; it reaches the samples a block later.
"""
import argparse
import math
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog import fm, rfauto, voice  # noqa: E402
from hog.__main__ import device_serial, frequency_correction  # noqa: E402
from hog.aiov2 import AIOV2Radio  # noqa: E402
from hog.proto import HogError  # noqa: E402
from hog.radios import FM_MIN_MHZ, FM_MAX_MHZ  # noqa: E402

MODES = ("FM", "AM", "NFM")


def probe(radio, mhz, mode, gains, *, seconds=5.0, gain=None, squelch_db=8.0,
          clock=time.monotonic, out=None):
    """Stream `mhz` for `seconds`; print one row per block and return the rows.

    `gain` None runs automatic gain from its default index; an index holds
    that manual gain and leaves AFC and the estimate running. Rows are
    dicts with the printed values; the final summary is returned as well.
    """
    out = sys.stdout if out is None else out
    if mode not in MODES:
        raise HogError("mode must be FM, AM or NFM")
    lo = round(mhz + fm.LO_OFFSET_MHZ, 6)
    controller = None
    if gain is None:
        controller = rfauto.GainController(gains)
        radio.gain_manual(controller.index)
    else:
        radio.gain_manual(gain)
    radio.set_freq(lo)
    radio.sync()
    offset_hz = -fm.LO_OFFSET_MHZ * 1e6
    if mode == "FM":
        demod = fm.Demodulator(fm.SAMPLE_RATE, offset_hz)
    else:
        demod = voice.Demodulator(mode, fm.SAMPLE_RATE, offset_hz, squelch_db, afc=True,
                                  speech_squelch=(mode == "AM"))
    estimate = rfauto.FrequencyEstimate()
    print("  t    gain   peak    rms   clip%%   SNR   carrier    AFC     ppm  audio   (%s %.6f MHz, LO %.6f)"
          % (mode, mhz, lo), file=out)
    rows = []
    pending = None
    applied = gain if gain is not None else controller.index
    changes = 0
    started = clock()
    while True:
        now = clock()
        if now - started >= seconds:
            break
        if pending is None:
            cap = radio.read_stream(fm.BLOCK_SAMPLES, 0)
        else:
            cap = radio.read_stream(fm.BLOCK_SAMPLES, 0, gain=pending)
            applied, pending = pending, None
        report = rfauto.levels(cap.iq)
        if controller is not None:
            index = controller.update(report, cap.n / cap.rate_hz)
            if index is not None:
                pending = index
                changes += 1
        audio = demod.process(cap.iq)
        if mode == "FM":
            usable, snr = fm.station_quality(cap.iq, cap.rate_hz, offset_hz)
        else:
            snr, usable = demod.snr_db, True
        carrier = demod.carrier_hz
        if usable and carrier is not None:
            estimate.add(mhz, carrier, lo)
        row = {"t": now - started, "index": applied, "gain_db": gains[applied] / 10 if gains else float("nan"),
               "peak_dbfs": report.peak_dbfs, "rms_dbfs": report.rms_dbfs, "clip": report.clip_fraction,
               "snr_db": snr, "carrier_hz": carrier, "afc_hz": getattr(demod, "afc_hz", None),
               "ppm": estimate.ppm, "audio_rms": float(np.sqrt(np.mean(np.square(audio)))) if len(audio) else 0.0}
        rows.append(row)
        print("%5.1f %6.1f %6.1f %6.1f %6.3f %5.1f %9s %6s %7s %6.3f" % (
            row["t"], row["gain_db"], row["peak_dbfs"], row["rms_dbfs"], 100 * row["clip"], row["snr_db"],
            "--" if carrier is None else "%+.0f" % carrier,
            "--" if row["afc_hz"] is None else "%+.0f" % row["afc_hz"],
            "--" if row["ppm"] is None else "%+.2f" % row["ppm"], row["audio_rms"]), file=out)
    radio.stop_stream()
    clipped = sum(1 for row in rows if row["clip"] > rfauto.CLIP_FRACTION)
    summary = {"blocks": len(rows), "changes": changes, "final_index": applied,
               "clipped_blocks": clipped, "ppm": estimate.ppm,
               "afc_hz": getattr(demod, "afc_hz", None)}
    print("summary   : %d blocks, %d gain changes, final gain %s, %d clipped blocks, ppm %s, AFC %s" % (
        len(rows), changes, "%.1f dB" % (gains[applied] / 10) if gains else applied, clipped,
        "--" if estimate.ppm is None else "%+.2f" % estimate.ppm,
        "--" if summary["afc_hz"] is None else "%+.0f Hz" % summary["afc_hz"]), file=out)
    return rows, summary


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
    parser.add_argument("mhz", type=float, help="channel or station frequency in MHz")
    parser.add_argument("--mode", choices=MODES, default="AM")
    parser.add_argument("--seconds", type=float, default=5.0, help="stream time (default 5)")
    parser.add_argument("--gain", type=gain_argument, default=None, help="'auto' (default) or a tuner gain index")
    parser.add_argument("--squelch", type=float, default=8.0, help="AM/NFM squelch in dB (default 8)")
    parser.add_argument("--device", type=int, default=0, help="RTL-SDR device index (default 0)")
    parser.add_argument("--serial", type=device_serial, default=None, help="select the receiver by USB serial")
    parser.add_argument("--ppm", type=frequency_correction, default=0, help="frequency correction in ppm")
    args = parser.parse_args(argv)
    if not (math.isfinite(args.seconds) and 0 < args.seconds <= 120):
        parser.error("--seconds must be between 0 and 120")
    if not math.isfinite(args.mhz) or not 29.05 <= args.mhz <= 1740:
        parser.error("frequency must be 29.05 to 1740 MHz")
    if args.mode == "FM" and not FM_MIN_MHZ <= args.mhz <= FM_MAX_MHZ:
        parser.error("FM needs %g to %g MHz" % (FM_MIN_MHZ, FM_MAX_MHZ))
    radio = AIOV2Radio(args.device, serial=args.serial, ppm=args.ppm)
    try:
        info = radio.open()
        gains = tuple(info.limits.get("gain_values", ()))
        print("receiver  :", radio.port_name, info.family, "%d gain steps" % len(gains))
        probe(radio, args.mhz, args.mode, gains, seconds=args.seconds, gain=args.gain, squelch_db=args.squelch)
    except HogError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    finally:
        radio.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
