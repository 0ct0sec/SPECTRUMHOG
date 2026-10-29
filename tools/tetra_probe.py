#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure bounded TETRA reception on the AIO v2, printing JSONL summaries.

No I/Q or speech files are written, and decoded audio is discarded. Frequencies
are checked sequentially; close other SDR clients before running this tool.
Status proportions count observed updates, not time locked or bit-error rate.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hog.__main__ import device_index, device_serial, frequency_correction  # noqa: E402
from hog.aiov2 import AIOV2Radio  # noqa: E402
from hog.proto import HogError  # noqa: E402
from hog.tetra import BLOCK_SAMPLES, Decoder, LO_OFFSET_MHZ, SAMPLE_RATE, SIGNALLING_COUNTERS  # noqa: E402


def bounded_float(low, high, label, *, exclusive_low=False):
    def parse(text):
        try:
            value = float(text)
        except ValueError:
            value = float("nan")
        if (not math.isfinite(value) or value > high or value < low or
                (exclusive_low and value == low)):
            raise argparse.ArgumentTypeError(label)
        return value
    return parse


def parser():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--frequency", type=bounded_float(29.05, 1740, "use 29.05 to 1740 MHz"),
                    nargs="+", required=True, metavar="MHz", help="one or more downlinks to check")
    ap.add_argument("--seconds", type=bounded_float(0, 300, "use more than 0 and at most 300 seconds",
                                                   exclusive_low=True), default=10.0,
                    help="sample duration per carrier, rounded up to a block (default: 10)")
    ap.add_argument("--gain", type=bounded_float(0, 100, "use a finite gain from 0 to 100 dB"),
                    metavar="DB", help="nearest supported manual gain; default: automatic")
    receiver = ap.add_mutually_exclusive_group()
    receiver.add_argument("--device", type=device_index, metavar="N")
    receiver.add_argument("--serial", type=device_serial, metavar="SERIAL")
    ap.add_argument("--ppm", type=frequency_correction, default=0, metavar="N")
    ap.add_argument("--helper", default="hog-tetra-rx", help="native decoder executable or path")
    return ap


def emit(record):
    print(json.dumps(record, allow_nan=False), flush=True)


def probe(radio, frequency, seconds, gain=None, helper="hog-tetra-rx"):
    """Check one carrier on an open receiver, closing its decoder on all paths."""
    center = round(frequency + LO_OFFSET_MHZ, 6)
    gains = radio.info.limits["gain_values"]
    actual_gain = None
    if gain is not None:
        if not gains or not min(gains) <= gain * 10 <= max(gains):
            raise HogError("requested gain is outside this receiver's gain table")
        gain_index = min(range(len(gains)), key=lambda index: abs(gains[index] - gain * 10))
        actual_gain = gains[gain_index] / 10
    decoder = Decoder(executable=helper)
    samples = blocks = clipped = audio = 0
    identities, encrypted_slots, clear_slots = set(), set(), set()
    observed_updates = synced_updates = 0
    last_received_at = None
    sync_bursts = None
    signalling = dict.fromkeys(SIGNALLING_COUNTERS)
    sysinfo_downlinks = set()
    frames = crc_errors = 0
    first_sync_samples = first_sync_wall = None
    offsets = []
    last = None
    start = time.monotonic()

    def observe(snap, audio_chunk):
        nonlocal audio, observed_updates, synced_updates, last_received_at, last
        nonlocal sync_bursts, frames, crc_errors, first_sync_samples, first_sync_wall
        audio += len(audio_chunk)
        last = snap
        if not snap.received_at or snap.received_at == last_received_at:
            return
        last_received_at = snap.received_at
        observed_updates += 1
        synced_updates += int(snap.sync)
        if snap.sync_bursts is not None:
            sync_bursts = max(sync_bursts or 0, snap.sync_bursts)
        for key in SIGNALLING_COUNTERS:
            value = getattr(snap, key)
            if value is not None:
                signalling[key] = max(signalling[key] or 0, value)
        frames = max(frames, snap.frames)
        crc_errors = max(crc_errors, snap.crc_errors)
        if snap.sync:
            if snap.sysinfo_downlink_hz is not None:
                sysinfo_downlinks.add(snap.sysinfo_downlink_hz)
            if first_sync_samples is None:
                first_sync_samples = samples / SAMPLE_RATE
                first_sync_wall = time.monotonic() - start
            identity = (snap.mcc, snap.mnc, snap.colour_code)
            if all(value is not None for value in identity):
                identities.add(identity)
            encrypted_slots.update(i + 1 for i, value in enumerate(snap.slot_encryption) if value is True)
            clear_slots.update(i + 1 for i, value in enumerate(snap.slot_encryption) if value is False)
            if snap.frequency_error_hz is not None:
                offsets.append(snap.frequency_error_hz)

    stopped = False
    try:
        radio.set_freq(center)
        if gain is None:
            radio.gain_hardware()
        else:
            radio.gain_manual(gain_index)
        radio.sync()
        decoder.start(frequency, center)
        start = time.monotonic()
        deadline = start + 2 * seconds + 3
        while samples / SAMPLE_RATE < seconds:
            if time.monotonic() > deadline:
                raise HogError("TETRA probe exceeded its acquisition deadline")
            cap = radio.read_stream(BLOCK_SAMPLES, 0)
            if (cap.rate_hz != SAMPLE_RATE or not math.isfinite(cap.mhz) or
                    abs(cap.mhz - center) > 1e-6 or cap.n != BLOCK_SAMPLES or
                    not isinstance(cap.iq, bytes) or len(cap.iq) != 2 * cap.n):
                raise HogError("TETRA stream returned unexpected frequency, sample rate or sample count")
            decoder.feed(cap.iq)
            raw = np.frombuffer(cap.iq, dtype=np.int8)
            clipped += int(np.count_nonzero((raw == -128) | (raw == 127)))
            samples += cap.n
            blocks += 1
            observe(decoder.snapshot(), decoder.read_audio())
        radio.stop_stream()
        stopped = True
        acquisition_wall = time.monotonic() - start
        # EOF makes the native helper flush its partial input block and final
        # status. Waiting for wall time alone cannot flush its last interval.
        final_snapshot, final_audio = decoder.finish()
        observe(final_snapshot, final_audio)
        return dict(
            kind="decode", frequency_mhz=frequency, center_mhz=center,
            requested_gain_db=gain, gain_db=actual_gain,
            sample_seconds=samples / SAMPLE_RATE, acquisition_wall_seconds=acquisition_wall,
            wall_seconds=time.monotonic() - start, blocks=blocks,
            clip_percent=100 * clipped / (2 * samples), sync_bursts=sync_bursts,
            voice_frames=frames, crc_errors=crc_errors, audio_samples_48k=audio,
            identities=[dict(zip(("mcc", "mnc", "colour_code"), identity))
                        for identity in sorted(identities)],
            first_sync_observed_sample_seconds=first_sync_samples,
            first_sync_observed_wall_seconds=first_sync_wall,
            observed_status_updates=observed_updates, synced_status_updates=synced_updates,
            synced_observed_update_fraction=synced_updates / observed_updates if observed_updates else None,
            encrypted_slots_seen=sorted(encrypted_slots),
            air_encryption_not_indicated_slots_seen=sorted(clear_slots),
            frequency_error_range_hz=[min(offsets), max(offsets)] if offsets else None,
            sysinfo_downlinks_hz=sorted(sysinfo_downlinks), **signalling,
            last=asdict(last) if last is not None else None,
        )
    finally:
        primary_error = sys.exc_info()[1]
        try:
            if not stopped:
                try:
                    radio.stop_stream()
                except (HogError, OSError) as exc:
                    if primary_error is None:
                        raise
                    print("cleanup: stream stop failed: %s" % exc, file=sys.stderr)
        finally:
            decoder.close()


def main(argv=None):
    ap = parser()
    args = ap.parse_args(argv)
    if not args.helper:
        ap.error("--helper needs a non-empty executable name or path")
    radio = AIOV2Radio(device=args.device if args.device is not None else 0,
                      serial=args.serial, ppm=args.ppm)
    try:
        radio.open()
        emit(dict(kind="receiver", port=radio.port_name, ppm=args.ppm, rate_hz=SAMPLE_RATE,
                  gain_values_db=[value / 10 for value in radio.info.limits["gain_values"]],
                  time_utc=datetime.now(timezone.utc).isoformat(),
                  status_measure="observed updates, not lock time or bit-error rate"))
        for frequency in args.frequency:
            emit(probe(radio, frequency, args.seconds, args.gain, args.helper))
    finally:
        radio.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (HogError, OSError, ValueError) as exc:
        print("TETRA probe failed: %s" % exc, file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
