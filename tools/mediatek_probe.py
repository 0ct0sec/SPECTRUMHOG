#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Save bounded MT7921 snapshot evidence; never certify an RF route.

    tools/mediatek_probe.py --interface wlan1 --frequency 5500 \
        --frequency 5520 --count 10 --hz 5 --max-seconds 15 --output /tmp/mtk-check

The snapshot-only driver and capture interface must already be configured.
This tool changes neither modules nor interfaces. Each .ci16 file contains one
discontinuous snapshot, with adjacent JSON metadata. A declared known tone
records measured error for review; it does not establish coverage automatically.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog.mediatek import MediaTekRadio, PROFILE, snapshot_spectrum  # noqa: E402
from hog.proto import HogCancelled  # noqa: E402

SCHEMA = "spectrumhog.mediatek.snapshot-evidence.v1"


def _write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")
    temporary.replace(path)


def save_snapshot(snapshot, directory, index, *, requested_mhz, host_start_ns,
                  host_end_ns, previous_start_ns=None, expected_tone_mhz=None):
    """Persist CS16 and exact context, with no automatic validation certificate."""
    directory = Path(directory)
    stem = "snapshot-%04d" % index
    data_path, metadata_path = directory / (stem + ".ci16"), directory / (stem + ".json")
    if data_path.exists() or metadata_path.exists():
        raise FileExistsError("snapshot evidence already exists: " + stem)
    # This also revalidates datatype, signed sample range and exact byte count.
    nfft = 1024
    spectrum = snapshot_spectrum(snapshot, nfft, min(8, snapshot.samples // nfft))
    db = np.asarray(spectrum.as_db())
    peak_bin = int(np.argmax(db))
    peak_hz = snapshot.frequency_khz * 1000 + (peak_bin - nfft // 2) * snapshot.sample_rate_hz / nfft
    metadata = {
        "schema": SCHEMA, "index": index, "file": data_path.name,
        "sha256": hashlib.sha256(snapshot.iq).hexdigest(), "bytes": len(snapshot.iq),
        "datatype": snapshot.sample_format, "valid_bits": snapshot.valid_bits,
        "byte_order": "little", "components": ["I", "Q"], "lane": snapshot.lane,
        "generation": snapshot.generation, "capture_id": snapshot.capture_id,
        "requested_mhz": requested_mhz, "frequency_khz": snapshot.frequency_khz,
        "sample_rate_hz": snapshot.sample_rate_hz, "samples": snapshot.samples,
        "ring_bytes": snapshot.ring_bytes, "stop_word": snapshot.stop_word,
        "duration_s": snapshot.duration_s, "continuous": False,
        "mcu_submission_tick_us": snapshot.t0_us,
        "host_request_start_unix_ns": host_start_ns, "host_completion_unix_ns": host_end_ns,
        "host_request_interval_s": (None if previous_start_ns is None else
                                    (host_start_ns - previous_start_ns) / 1e9),
        "timing_note": "MCU submission tick is not an absolute RF timestamp; host intervals include transfer and scheduling. Gaps are not measured RF dead time.",
        "fft": {"size": nfft, "window": "Hann", "bin_convention": "fftshift centres",
                "level_reference": "uncalibrated 14-bit dBFS", "peak_bin": peak_bin,
                "peak_hz": peak_hz, "peak_dbfs": float(db[peak_bin])},
        "validation": {"complete_ring": True, "hardware_rf_validated": False,
                       "automatic_route_enabled": False},
    }
    if expected_tone_mhz is not None:
        expected_hz = expected_tone_mhz * 1e6
        metadata["known_tone_comparison"] = {
            "declared_frequency_hz": expected_hz, "measured_peak_hz": peak_hz,
            "error_hz": peak_hz - expected_hz, "bin_width_hz": snapshot.sample_rate_hz / nfft,
            "inside_snapshot": abs(expected_hz - snapshot.frequency_khz * 1000) < snapshot.sample_rate_hz / 2,
            "note": "Strongest FFT peak; source identity and RF orientation require review.",
        }
    temporary = data_path.with_suffix(".ci16.tmp")
    temporary.write_bytes(snapshot.iq)
    temporary.replace(data_path)
    _write_json(metadata_path, metadata)
    return metadata


def capture_evidence(radio, directory, *, frequencies, count, hz=5.0,
                     cancelled=lambda: False, emit=lambda value: None,
                     expected_tone_mhz=None, wait=time.sleep):
    """Cycle tuning through a finite capture list to preserve retuning evidence."""
    records, previous_start = [], None
    radio.cancelled = cancelled
    for index in range(count):
        if cancelled():
            raise HogCancelled()
        target = frequencies[index % len(frequencies)]
        radio.set_freq(target)
        start, monotonic_start = time.time_ns(), time.monotonic()
        radio.spec(0, 1024, 1)
        end = time.time_ns()
        if cancelled():
            raise HogCancelled()
        snapshot = radio.last_snapshot
        if snapshot is None:
            raise RuntimeError("receiver returned no validated snapshot")
        metadata = save_snapshot(snapshot, directory, index, requested_mhz=target,
                                 host_start_ns=start, host_end_ns=end,
                                 previous_start_ns=previous_start, expected_tone_mhz=expected_tone_mhz)
        previous_start = start
        records.append(metadata)
        emit({"event": "snapshot", "file": "snapshot-%04d.json" % index,
              "generation": snapshot.generation, "frequency_khz": snapshot.frequency_khz})
        if index + 1 < count:
            remaining = 1 / hz - (time.monotonic() - monotonic_start)
            while remaining > 0 and not cancelled():
                wait(min(remaining, 0.05))
                remaining = 1 / hz - (time.monotonic() - monotonic_start)
    return records


def _worker(args):
    stopping = False

    def cancel(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, cancel)
    signal.signal(signal.SIGTERM, cancel)

    def emit(value):
        print(json.dumps(value, allow_nan=False), flush=True)

    radio = MediaTekRadio(args.interface, timeout=min(3.0, args.max_seconds))
    status, error, stopped, session_opened = "complete", "", None, False
    radio.cancelled = lambda: stopping
    try:
        radio.open()
        session_opened = True
        emit({"event": "opened"})
        capture_evidence(radio, args.output, frequencies=args.frequency, count=args.count,
                         hz=args.hz, cancelled=lambda: stopping, emit=emit,
                         expected_tone_mhz=args.expected_tone_mhz)
    except HogCancelled:
        status = "cancelled"
    except Exception as exc:
        status, error = "error", str(exc)
    finally:
        try:
            radio.close()
            # A failed preflight followed by a no-op close provides no device
            # stop acknowledgement: no snapshot session was opened at all.
            stopped = True if session_opened else None
        except Exception as exc:
            status, error, stopped = "error", (error + "; " if error else "") + str(exc), False
    stale = getattr(getattr(radio, "transport", None), "stale_records", 0)
    emit({"event": "finished", "status": status, "error": error,
          "session_opened": session_opened, "stop_confirmed": stopped,
          "stale_records": stale if type(stale) is int else 0})
    return 0 if status == "complete" else 1


def supervise(command, *, output, max_seconds, interface, frequencies, count, hz):
    """Bound worker lifetime; termination is never proof of hardware stop.

    An uninterruptible kernel task may outlive the supervisor. Its PID and
    unknown stop state are retained instead of claiming the receiver is idle.
    """
    started = time.monotonic()
    deadline = started + max_seconds
    reserve = min(1.0, max_seconds / 4)
    graceful_at, force_at = deadline - reserve, deadline - min(0.2, reserve / 3)
    report = {"schema": SCHEMA, "started_utc": datetime.now(timezone.utc).isoformat(),
              "interface": interface, "frequencies_mhz": frequencies,
              "requested_count": count, "requested_hz": hz, "max_seconds": max_seconds,
              "snapshots": [], "status": "running", "stop_confirmed": None,
              "session_opened": None,
              "hardware_rf_validated": False, "automatic_route_enabled": False,
              "validation_note": "Review known-signal frequency/orientation, retunes, gaps, drops and recovery before enabling a route."}
    pending, signalled, killed, finished, process = b"", False, False, None, None
    selector = selectors.DefaultSelector()
    try:
        with (Path(output) / "worker-stderr.log").open("wb") as err:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=err, start_new_session=True)
            report["worker_pid"] = process.pid
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                now = time.monotonic()
                if now >= deadline:
                    break
                if now >= graceful_at and not signalled and process.poll() is None:
                    signalled = True
                    process.send_signal(signal.SIGINT)
                if now >= force_at and process.poll() is None and not killed:
                    killed = True
                    process.kill()
                if process.poll() is not None and not selector.get_map():
                    break
                for key, _ in selector.select(min(0.05, deadline - now)):
                    data = os.read(key.fileobj.fileno(), 65536)
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    pending += data
                    if len(pending) > 65536:
                        raise RuntimeError("oversized probe worker event")
                    while b"\n" in pending:
                        line, pending = pending.split(b"\n", 1)
                        event = json.loads(line)
                        if event.get("event") == "snapshot":
                            report["snapshots"].append(event["file"])
                        elif event.get("event") == "opened":
                            report["session_opened"] = True
                        elif event.get("event") == "finished":
                            finished = event
            if process.poll() is None:
                killed = True
                process.kill()
            if finished is not None and not killed:
                report.update(status=finished["status"], error=finished["error"],
                              session_opened=finished["session_opened"],
                              stop_confirmed=finished["stop_confirmed"],
                              stale_records=finished.get("stale_records", 0))
            else:
                report.update(status="timeout" if signalled or killed else "error", stop_confirmed=None,
                              error="Worker ended without a confirmed device stop; forced termination cannot prove RF idle")
            if signalled and report["status"] == "cancelled":
                report["status"] = "timeout"
            report["worker_exit_code"] = process.poll()
    except (KeyboardInterrupt, Exception) as exc:
        if process is not None and process.poll() is None:
            killed = True
            process.kill()
        report.update(status="cancelled" if isinstance(exc, KeyboardInterrupt) else "error",
                      stop_confirmed=None, error=str(exc) or "interrupted; device stop unconfirmed")
    finally:
        selector.close()
        if process is not None and process.stdout is not None:
            process.stdout.close()
        report["elapsed_s"], report["forced_termination"] = time.monotonic() - started, killed
        _write_json(Path(output) / "report.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--interface", required=True, help="exact MT7921 interface, for example wlan1")
    parser.add_argument("--frequency", type=float, action="append", required=True, help="RAW80 centre MHz; repeat to cycle")
    parser.add_argument("--count", type=int, default=5, help="snapshot count (default 5)")
    parser.add_argument("--hz", type=float, default=5.0, help="maximum snapshot rate (default 5 Hz)")
    parser.add_argument("--max-seconds", type=float, default=15.0, help="worker wall budget including stop reserve")
    parser.add_argument("--output", type=Path, required=True, help="new evidence directory")
    parser.add_argument("--expected-tone-mhz", type=float, help="known source to compare with the strongest FFT bin")
    parser.add_argument("--_worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not all(PROFILE.supports_frequency(value) for value in args.frequency):
        parser.error("RAW80 centres must be exact 5 MHz steps from 5035 to 5965 MHz")
    if not 1 <= args.count <= 10000:
        parser.error("count must be between 1 and 10000")
    if not math.isfinite(args.hz) or not 0 < args.hz <= 10:
        parser.error("snapshot rate must be greater than zero and at most 10 Hz")
    if not math.isfinite(args.max_seconds) or not 1 <= args.max_seconds <= 3600:
        parser.error("max-seconds must be between 1 and 3600")
    if args.expected_tone_mhz is not None and (not math.isfinite(args.expected_tone_mhz) or args.expected_tone_mhz <= 0):
        parser.error("expected tone must be finite and positive")
    if args._worker:
        return _worker(args)
    try:
        args.output.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        parser.error("cannot create new evidence directory: %s" % exc)
    command = [sys.executable, str(Path(__file__).resolve()), "--_worker", "--interface", args.interface,
               "--count", str(args.count), "--hz", str(args.hz), "--max-seconds", str(args.max_seconds),
               "--output", str(args.output.resolve())]
    for frequency in args.frequency:
        command.extend(["--frequency", str(frequency)])
    if args.expected_tone_mhz is not None:
        command.extend(["--expected-tone-mhz", str(args.expected_tone_mhz)])
    report = supervise(command, output=args.output, max_seconds=args.max_seconds, interface=args.interface,
                       frequencies=args.frequency, count=args.count, hz=args.hz)
    stop_status = ("no snapshot session opened" if report["session_opened"] is False
                   and report["stop_confirmed"] is None else
                   "device stop " + ("confirmed" if report["stop_confirmed"] else "unconfirmed"))
    print("%s: %d snapshots; %s; %s" %
          (report["status"], len(report["snapshots"]), stop_status,
           args.output / "report.json"))
    return 0 if report["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
