# SPDX-License-Identifier: GPL-3.0-or-later
"""Probe evidence and supervisor bounds, without radio hardware."""
import contextlib
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.mediatek import SAMPLE_RATE_HZ, Snapshot
from hog.proto import HogCancelled, HogError
from tools import mediatek_probe


def snapshot(generation=1, mhz=5500):
    phase = np.arange(2048) * (2 * np.pi * 137 / 1024)
    iq = np.rint(4096 * np.column_stack((np.cos(phase), np.sin(phase)))).astype("<i2")
    return Snapshot(generation, generation, round(mhz * 1000), SAMPLE_RATE_HZ,
                    4092, 16384, 0, iq.tobytes(), 987654, 10000)


class EvidenceTests(unittest.TestCase):
    def test_full_resolution_snapshot_and_honest_timing_metadata(self):
        snap = snapshot()
        known = 5500 + 137 * SAMPLE_RATE_HZ / 1024e6
        with tempfile.TemporaryDirectory() as root:
            meta = mediatek_probe.save_snapshot(snap, root, 0, requested_mhz=5500,
                        host_start_ns=1_200_000_000, host_end_ns=1_210_000_000,
                        previous_start_ns=1_000_000_000, expected_tone_mhz=known)
            self.assertEqual((Path(root) / meta["file"]).read_bytes(), snap.iq)
            self.assertEqual(meta["sha256"], hashlib.sha256(snap.iq).hexdigest())
            self.assertEqual(meta["datatype"], "ci16_le")
            self.assertEqual(meta["valid_bits"], 14)
            self.assertAlmostEqual(meta["host_request_interval_s"], 0.2)
            self.assertAlmostEqual(meta["duration_s"], 2048 / SAMPLE_RATE_HZ)
            self.assertAlmostEqual(meta["known_tone_comparison"]["error_hz"], 0, places=3)
            self.assertFalse(meta["continuous"])
            self.assertFalse(meta["validation"]["hardware_rf_validated"])
            self.assertFalse(meta["validation"]["automatic_route_enabled"])
            self.assertEqual(json.loads((Path(root) / "snapshot-0000.json").read_text()), meta)
            with self.assertRaises(FileExistsError):
                mediatek_probe.save_snapshot(snap, root, 0, requested_mhz=5500,
                                             host_start_ns=1, host_end_ns=2)

    def test_capture_cycles_retunes_and_preserves_separate_boundaries(self):
        radio = Mock()
        radio.last_snapshot = None
        target, sequence = [5500], [0]
        radio.set_freq.side_effect = lambda mhz: target.__setitem__(0, mhz)

        def acquire(*args):
            sequence[0] += 1
            radio.last_snapshot = snapshot(sequence[0], target[0])

        radio.spec.side_effect = acquire
        events = []
        with tempfile.TemporaryDirectory() as root:
            rows = mediatek_probe.capture_evidence(radio, root, frequencies=[5500, 5520],
                                                   count=3, hz=10, emit=events.append)
            self.assertEqual([row["frequency_khz"] for row in rows], [5500000, 5520000, 5500000])
            self.assertEqual([row["generation"] for row in rows], [1, 2, 3])
            self.assertEqual(len(list(Path(root).glob("*.ci16"))), 3)
            self.assertEqual(len(events), 3)
            self.assertIsNone(rows[0]["host_request_interval_s"])
            self.assertGreater(rows[1]["host_request_interval_s"], 0.095)

    def test_cancellation_and_invalid_datatype_never_write_samples(self):
        radio = Mock(last_snapshot=snapshot())
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(HogCancelled):
                mediatek_probe.capture_evidence(radio, root, frequencies=[5500], count=1,
                                               cancelled=lambda: True)
            radio.spec.assert_not_called()
            with self.assertRaises(Exception):
                mediatek_probe.save_snapshot(replace(snapshot(), sample_format="ci8"), root, 0,
                                             requested_mhz=5500, host_start_ns=0, host_end_ns=1)
            self.assertEqual(list(Path(root).iterdir()), [])


class SupervisorTests(unittest.TestCase):
    def supervise(self, code, root, seconds=1.0):
        return mediatek_probe.supervise([sys.executable, "-c", code], output=root,
                                       max_seconds=seconds, interface="wlan1",
                                       frequencies=[5500], count=1, hz=5)

    def test_completed_worker_reports_acknowledged_stop(self):
        code = ('import json; '
                'print(json.dumps({"event":"snapshot","file":"snapshot-0000.json"}), flush=True); '
                'print(json.dumps({"event":"finished","status":"complete","error":"",'
                '"session_opened":True,"stop_confirmed":True}), flush=True)')
        with tempfile.TemporaryDirectory() as root:
            report = self.supervise(code, root)
            self.assertEqual(report["status"], "complete")
            self.assertTrue(report["stop_confirmed"])
            self.assertTrue(report["session_opened"])
            self.assertFalse(report["hardware_rf_validated"])
            self.assertEqual(report["snapshots"], ["snapshot-0000.json"])
            self.assertEqual(json.loads((Path(root) / "report.json").read_text()), report)

    def test_forced_deadline_cannot_become_confirmed_device_stop(self):
        code = ('import signal,time; signal.signal(signal.SIGINT,signal.SIG_IGN); '
                'signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(30)')
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as root:
            report = self.supervise(code, root)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(report["status"], "timeout")
        self.assertTrue(report["forced_termination"])
        self.assertIsNone(report["stop_confirmed"])
        self.assertIn("worker_pid", report)

    def test_unexpected_worker_exit_is_not_success(self):
        with tempfile.TemporaryDirectory() as root:
            report = self.supervise("raise SystemExit(4)", root)
        self.assertEqual(report["status"], "error")
        self.assertIsNone(report["stop_confirmed"])
        self.assertEqual(report["worker_exit_code"], 4)

    def test_cli_requires_exact_inputs_and_new_evidence_directory(self):
        base = ["--interface", "wlan1", "--frequency", "5500"]
        with tempfile.TemporaryDirectory() as root:
            for args in ([], base + ["--output", root],
                         base + ["--output", root + "/new", "--hz", "nan"],
                         base + ["--output", root + "/new", "--frequency", "2400"],
                         base + ["--output", root + "/new", "--frequency", "5182"],
                         base + ["--output", root + "/new", "--max-seconds", "0"]):
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    mediatek_probe.main(args)

    def test_refused_open_never_reports_a_confirmed_device_stop(self):
        args = SimpleNamespace(interface="wlan1", max_seconds=5, output="unused",
                               frequency=[5180], count=1, hz=5, expected_tone_mhz=None)
        for close_error in (None, HogError("stop unconfirmed")):
            radio = Mock()
            radio.open.side_effect = HogError("snapshot-only driver unavailable")
            radio.close.side_effect = close_error
            out = io.StringIO()
            with patch.object(mediatek_probe, "MediaTekRadio", return_value=radio), \
                 patch.object(mediatek_probe.signal, "signal"), \
                 patch.object(mediatek_probe, "capture_evidence") as capture, \
                 contextlib.redirect_stdout(out):
                self.assertEqual(mediatek_probe._worker(args), 1)
            capture.assert_not_called()
            result = json.loads(out.getvalue().splitlines()[-1])
            self.assertFalse(result["session_opened"])
            if close_error is None:
                self.assertIsNone(result["stop_confirmed"])
            else:
                self.assertIs(result["stop_confirmed"], False)

    def test_cli_distinguishes_no_session_from_unconfirmed_partial_stop(self):
        with tempfile.TemporaryDirectory() as root:
            for index, stopped in enumerate((None, False)):
                out = io.StringIO()
                report = {"status": "error", "snapshots": [], "session_opened": False,
                          "stop_confirmed": stopped}
                with patch.object(mediatek_probe, "supervise", return_value=report), \
                     contextlib.redirect_stdout(out):
                    result = mediatek_probe.main(["--interface", "wlan1", "--frequency", "5180",
                                                 "--output", str(Path(root) / str(index))])
                self.assertEqual(result, 1)
                self.assertIn("no snapshot session opened" if stopped is None else
                              "device stop unconfirmed", out.getvalue())


if __name__ == "__main__":
    unittest.main()
