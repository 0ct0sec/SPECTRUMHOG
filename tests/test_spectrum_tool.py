# SPDX-License-Identifier: GPL-3.0-or-later
"""Bound the profile checker without connecting a radio."""
import json
import struct
import sys
import unittest
from unittest.mock import Mock, patch
import zlib

from firmware.tools import check_spectrum as checker


def spectrum_frame(index, detector, snapshot=True, *, sequence=None, samples=256):
    body = struct.pack("<4sIQIHBBHBB", b"SPC1", index if sequence is None else sequence,
                       index * 256, samples,
                       1, (8 if snapshot else 0) | detector, 0, 0, 8, 2) + bytes(256)
    return body + struct.pack("<I", zlib.crc32(body))


class ProfilePort:
    def __init__(self, endless=False, partial_end=False):
        self.timeout = 5
        self.pending = bytearray()
        self.endless = endless
        self.partial_end = partial_end
        self.detector = 0
        self.frames = 0
        self.clock = 0.0
        self.writes = []
        self.profiles = [[80000000, 0, 256, 1, 1, 0]]
        self.make_frame = spectrum_frame
        self.report = "SPECEND 0 0 1 256 100000 0 0 1 0 0 1 0"
        self.release_reply = b"OK\n"

    def write(self, data):
        self.writes.append(data)
        if data == b"INFO\n":
            self.pending.extend(b"ESP32C5 6 burst 32704\n")
        elif data == b"TRANSPORT?\n":
            self.pending.extend(b"TRANSPORT USB 115200\n")
        elif data == b"CAPS\n":
            self.pending.extend(b"CAPS SPECCAPS\n")
        elif data == b"SPECINFO?\n":
            self.pending.extend(b"SPECINFO " + json.dumps({
                "profiles": self.profiles}).encode() + b"\n")
        elif data.startswith(b"SPEC "):
            self.detector = int(data.split()[4])
            self.pending.extend(b"SPEC 256 80000000 256 2412\n")
            if not self.endless:
                self.pending.extend(self.make_frame(0, self.detector))
                self.pending.extend(self.report.encode())
                if not self.partial_end:
                    self.pending.extend(b"\n")
        elif data == b"RELEASE\n":
            self.pending.extend(self.release_reply)
        else:
            self.pending.extend(b"OK\n")
        return len(data)

    def read(self, count):
        if not self.pending and self.endless:
            self.frames += 1
            if self.frames > 100:
                raise AssertionError("checker ignored its capture duration")
            self.clock += 1.0
            self.pending.extend(self.make_frame(self.frames, self.detector))
        result = bytes(self.pending[:count])
        del self.pending[:count]
        return result

    def readline(self):
        result = bytearray()
        while not result.endswith(b"\n"):
            chunk = self.read(1)
            if not chunk:
                break
            result.extend(chunk)
        return bytes(result)

    def reset_input_buffer(self):
        self.pending.clear()


class SpectrumDeadlineTests(unittest.TestCase):
    def test_complete_profile_runs_remain_valid(self):
        port = ProfilePort()
        result = checker.check(port, 100)
        self.assertEqual(len(result["runs"]), 2)
        self.assertEqual([run["frames"] for run in result["runs"]], [1, 1])
        self.assertEqual(result["after"], result["identity"])
        self.assertEqual(port.writes[-1], b"RELEASE\n")

    def test_mean_frames_do_not_pass_the_maximum_detector_check(self):
        port = ProfilePort()
        port.make_frame = lambda index, detector: spectrum_frame(index, 0)
        with self.assertRaisesRegex(RuntimeError, "detector"):
            checker.check(port, 100)
        self.assertEqual(port.detector, 1)
        self.assertTrue(port.writes[-1].startswith(b"SPEC "))

    def test_frame_sequences_cannot_repeat_or_go_backwards(self):
        for next_sequence in (1, 0):
            with self.subTest(next_sequence=next_sequence):
                port = ProfilePort()
                port.make_frame = lambda index, detector: (
                    spectrum_frame(0, detector, sequence=1)
                    + spectrum_frame(1, detector, sequence=next_sequence))
                port.report = "SPECEND 0 0 2 512 100000 0 0 2 0 0 2 0"
                with self.assertRaisesRegex(RuntimeError, "sequence"):
                    checker.check(port, 100)
                self.assertTrue(port.writes[-1].startswith(b"SPEC "))

    def test_frame_sequence_gaps_are_allowed(self):
        port = ProfilePort()
        port.make_frame = lambda index, detector: (
            spectrum_frame(1, detector, snapshot=False, sequence=1)
            + spectrum_frame(3, detector, snapshot=False, sequence=3))
        port.report = "SPECEND 0 0 4 1024 100000 0 0 4 2 0 4 0"
        result = checker.check(port, 100)
        self.assertEqual([run["frames"] for run in result["runs"]], [2, 2])

    def test_frame_sample_span_must_cover_a_transform(self):
        for samples in (0, 255):
            with self.subTest(samples=samples):
                port = ProfilePort()
                port.make_frame = lambda index, detector: spectrum_frame(index, detector, samples=samples)
                with self.assertRaisesRegex(RuntimeError, "sample span"):
                    checker.check(port, 100)
                self.assertTrue(port.writes[-1].startswith(b"SPEC "))

    def test_no_profiles_is_not_a_successful_profile_check(self):
        port = ProfilePort()
        port.profiles = []
        with self.assertRaisesRegex(RuntimeError, "profiles"):
            checker.check(port, 100)

    def test_final_release_requires_an_acknowledgement(self):
        for reply in (b"ERR lease\n", b"INFO stale\n", b"\n"):
            with self.subTest(reply=reply):
                port = ProfilePort()
                port.release_reply = reply
                with self.assertRaisesRegex(RuntimeError, "RELEASE"):
                    checker.check(port, 100)
                self.assertEqual(port.writes[-1], b"RELEASE\n")

    def test_end_report_must_cover_the_requested_run_and_received_work(self):
        # Report positions: elapsed_us, frames, drops, ffts, stopped_by_host.
        for field, value in ((4, 99999), (7, 0), (8, -1), (10, 0), (11, 1)):
            with self.subTest(field=field, value=value):
                port = ProfilePort()
                fields = port.report.split()[1:]
                fields[field] = str(value)
                port.report = "SPECEND " + " ".join(fields)
                with self.assertRaisesRegex(RuntimeError, "report|completion"):
                    checker.check(port, 100)
                self.assertTrue(port.writes[-1].startswith(b"SPEC "))

    def test_additional_processed_but_dropped_work_is_not_a_false_failure(self):
        port = ProfilePort()
        port.profiles[0][-1] = 1
        port.make_frame = lambda index, detector: spectrum_frame(index, detector, snapshot=False)
        port.report = "SPECEND 0 0 3 768 100000 0 0 3 2 0 3 0"
        result = checker.check(port, 100)
        self.assertEqual([run["ffts"] for run in result["runs"]], [1, 1])
        self.assertEqual([run["report"][10] for run in result["runs"]], [3, 3])

    def test_nonterminating_stream_has_an_overall_deadline(self):
        port = ProfilePort(endless=True)
        with patch.object(checker.time, "monotonic", side_effect=lambda: port.clock):
            with self.assertRaises(TimeoutError):
                checker.check(port, 100)
        self.assertLess(port.frames, 10)
        self.assertTrue(port.writes[-1].startswith(b"SPEC "))
        self.assertEqual(port.timeout, 5)

    def test_trickled_payload_does_not_reset_the_read_timeout(self):
        class TricklePort:
            timeout = 0.25
            clock = 0.0

            def read(self, count):
                self.clock += min(0.1, self.timeout)
                return b"x"

        port = TricklePort()
        with patch.object(checker.time, "monotonic", side_effect=lambda: port.clock):
            with self.assertRaises(TimeoutError):
                checker.exact(port, 12)
        self.assertAlmostEqual(port.clock, 0.25)
        self.assertEqual(port.timeout, 0.25)

    def test_partial_end_line_is_not_accepted_as_a_complete_report(self):
        port = ProfilePort(partial_end=True)
        with self.assertRaises(TimeoutError):
            checker.check(port, 100)
        self.assertTrue(port.writes[-1].startswith(b"SPEC "))


class SpectrumCliLifecycleTests(unittest.TestCase):
    def test_main_closes_the_port_after_protocol_and_output_failures(self):
        for stage in ("check", "output"):
            with self.subTest(stage=stage):
                port = Mock()
                failure = RuntimeError("capture failed") if stage == "check" else BrokenPipeError("output closed")
                with patch.object(sys, "argv", ["check_spectrum.py", "--port", "fake"]), \
                        patch("serial.Serial", return_value=port), \
                        patch.object(checker, "check", return_value={},
                                     side_effect=failure if stage == "check" else None), \
                        patch("builtins.print", side_effect=failure if stage == "output" else None):
                    with self.assertRaises(type(failure)):
                        checker.main()
                port.close.assert_called_once()

    def test_main_closes_the_port_after_success(self):
        port = Mock()
        with patch.object(sys, "argv", ["check_spectrum.py", "--port", "fake"]), \
                patch("serial.Serial", return_value=port), \
                patch.object(checker, "check", return_value={"runs": []}) as check, \
                patch("builtins.print") as output:
            checker.main()
        check.assert_called_once_with(port, 300, False)
        output.assert_called_once()
        port.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
