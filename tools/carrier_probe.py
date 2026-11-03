#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Label live carriers with hog's classifier, outside the terminal UI.

Tunes the AIO v2 RTL-SDR to each centre, acquires spectra for a few seconds
through the same chain as the signal list (noise floor, fine and coarse peak
picking, raw-bin shape, presence history max-held into 0.2 s rows) and prints
every peak with its label and evidence. A centre is a frequency in MHz or a
LO-HI range that is stepped through in overlapping spans.

    tools/carrier_probe.py 98.0 121.0 211.6
    tools/carrier_probe.py --seconds 4 --gain 20 88-108 380-400 925-960

The SDR rail has to be powered. Nothing is demodulated or decoded.
"""
import argparse
import math
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog import carriers, measure  # noqa: E402
from hog.__main__ import device_serial, frequency_correction  # noqa: E402
from hog.aiov2 import AIOV2Radio  # noqa: E402
from hog.proto import HogError  # noqa: E402
from hog.radios import AIOV2_PROFILE  # noqa: E402

ROW_S = 0.2       # the UI's waterfall pace; spectra in between are max-held
PACE_S = 0.04     # the UI's live snapshot pace on the AIO v2


def parse_centres(tokens, span_mhz):
    """Centre frequencies for MHz values and LO-HI ranges stepped by 80 % of the span."""
    centres = []
    for token in tokens:
        try:
            if "-" in token.strip("-"):
                low, high = (float(part) for part in token.split("-", 1))
                if not (math.isfinite(low) and math.isfinite(high)) or high <= low:
                    raise ValueError
                centre = low + span_mhz / 2.0
                while centre - span_mhz / 2.0 < high:
                    centres.append(round(centre, 6))
                    centre += span_mhz * 0.8
            else:
                centre = float(token)
                if not math.isfinite(centre) or centre <= 0:
                    raise ValueError
                centres.append(centre)
        except ValueError:
            raise argparse.ArgumentTypeError("%r is not a frequency in MHz or a LO-HI range" % token) from None
    return centres


def spectrum_db(spectrum):
    """The engine's conversion of a snapshot: dB bins and bin-edge bounds."""
    db = np.frombuffer(spectrum.bins, dtype="<i2").astype(float) / 100.0
    m = len(db) // 2
    db[m - 1:m + 2] = np.minimum(db[m - 1:m + 2], (db[m - 3] + db[m + 3]) / 2.0)
    fs = spectrum.rate_hz / 1e6
    half_bin = fs / (2 * spectrum.nfft)
    return db, spectrum.mhz - fs / 2.0 - half_bin, spectrum.mhz + fs / 2.0 - half_bin


def probe(radio, centres, *, seconds=3.0, rate=0, nfft=1024, navg=4,
          clock=time.monotonic, sleep=time.sleep, out=None):
    """Acquire each centre for `seconds` and print its labelled peaks.

    Returns [(centre, floor, [(peak, shape, activity, hint), ...]), ...].
    """
    out = sys.stdout if out is None else out
    results = []
    for centre in centres:
        radio.set_freq(centre)
        floor = measure.NoiseFloor()
        rows, times = [], []
        pending = pending_at = None
        last_row = -math.inf
        started = clock()
        spectra = 0
        while True:
            db, f0, f1 = spectrum_db(radio.spec(rate, nfft, navg))
            now = clock()
            spectra += 1
            pending = db if pending is None else np.maximum(pending, db)
            pending_at = now
            if now - last_row >= ROW_S:
                rows.append(pending)
                times.append(pending_at)
                pending, pending_at, last_row = None, None, now
            if now - started >= seconds:
                break
            sleep(PACE_S)
        if pending is not None:
            rows.append(pending)
            times.append(pending_at)
        n = len(db)
        bin_w = (f1 - f0) / n
        floor_db = floor.estimate(db, f0, f1, "snap")
        peaks = measure.merge_wide_peaks(
            measure.find_peaks(db, f0, f1, floor_db=floor_db, smooth_mhz=3 * bin_w),
            measure.find_peaks(db, f0, f1, floor_db=floor_db, smooth_mhz=measure.WIDE_SMOOTH_MHZ),
            f0, f1, db=db, threshold_db=floor_db + measure.SNR_DB)
        history = np.stack(rows[::-1]), np.array(times[::-1])
        labelled = []
        for peak in peaks:
            shape = measure.peak_shape(db, f0, f1, peak, floor_db)
            activity = measure.peak_activity(history[0], history[1], f0, f1, peak, floor_db, now)
            hint = carriers.classify_peak(peak, bin_mhz=bin_w, f0=f0, f1=f1, shape=shape, activity=activity)
            labelled.append((peak, shape, activity, hint))
        results.append((centre, floor_db, labelled))
        print("%.4f MHz (%.4f-%.4f): floor %.1f dB, %d spectra in %d rows over %.1f s, %d peaks" % (
            centre, f0, f1, floor_db, spectra, len(rows), now - started, len(peaks)), file=out)
        for peak, shape, activity, hint in labelled:
            print("  %10.4f  %+6.1f dB  snr %4.1f  -6dB %9s  occ %9s  crest %6s  on %4s  %s" % (
                peak.mhz, peak.level_db, peak.snr_db, carriers.fmt_width(peak.width_mhz),
                carriers.fmt_width(shape.occupied_mhz) if shape else "--",
                "%+.1f" % shape.crest_db if shape and not math.isnan(shape.crest_db) else "--",
                "%.0f%%" % (100 * activity.presence) if activity else "--",
                hint.label if hint else "--"), file=out)
            if hint:
                for line in hint.evidence:
                    print("              - " + line, file=out)
    return results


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
    parser.add_argument("centres", nargs="+", metavar="MHZ", help="centre frequency in MHz, or LO-HI to step a range")
    parser.add_argument("--seconds", type=float, default=3.0, help="acquisition time per centre (default 3)")
    parser.add_argument("--rate", type=int, choices=sorted(AIOV2_PROFILE.rates), default=0,
                        help="sample rate index: %s" % ", ".join(
                            "%d=%.3f MS/s" % (k, v / 1e6) for k, v in sorted(AIOV2_PROFILE.rates.items())))
    parser.add_argument("--nfft", type=int, choices=(256, 512, 1024), default=1024)
    parser.add_argument("--navg", type=int, default=4, help="spectra averaged per snapshot, 1-16 (default 4)")
    parser.add_argument("--gain", type=gain_argument, default=None, help="'auto' (default) or a tuner gain index")
    parser.add_argument("--device", type=int, default=0, help="RTL-SDR device index (default 0)")
    parser.add_argument("--serial", type=device_serial, default=None, help="select the receiver by USB serial")
    parser.add_argument("--ppm", type=frequency_correction, default=0, help="frequency correction in ppm")
    args = parser.parse_args(argv)
    if not (math.isfinite(args.seconds) and 0 < args.seconds <= 60):
        parser.error("--seconds must be between 0 and 60")
    if not 1 <= args.navg <= 16:
        parser.error("--navg must be 1 to 16")
    span = AIOV2_PROFILE.rates[args.rate] / 1e6
    try:
        centres = parse_centres(args.centres, span)
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))
    radio = AIOV2Radio(args.device, serial=args.serial, ppm=args.ppm)
    try:
        info = radio.open()
        print("receiver  :", radio.port_name, info.family if hasattr(info, "family") else "")
        if args.gain is None:
            radio.gain_hardware()
        else:
            radio.gain_manual(args.gain)
        probe(radio, centres, seconds=args.seconds, rate=args.rate, nfft=args.nfft, navg=args.navg)
    except HogError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    finally:
        radio.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
