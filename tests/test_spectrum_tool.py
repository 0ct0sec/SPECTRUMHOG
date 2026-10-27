# SPDX-License-Identifier: GPL-3.0-or-later
"""Bound the profile checker without connecting a radio."""
import json
import struct
import unittest
from unittest.mock import patch
import zlib

from firmware.tools import check_spectrum as checker


def spectrum_frame(index, detector):
    body = struct.pack("<4sIQIHBBHBB", b"SPC1", index, index * 256, 256,
                       1, 8 | detector, 0, 0, 8, 2) + bytes(256)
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
                "profiles": [[80000000, 0, 256, 1, 1, 0]]}).encode() + b"\n")
        elif data.startswith(b"SPEC "):
            self.detector = int(data.split()[4])
            self.pending.extend(b"SPEC 256 80000000 256 2412\n")
            if not self.endless:
                self.pending.extend(spectrum_frame(0, self.detector))
                self.pending.extend(b"SPECEND 0 0 1 256 100000 0 0 1 0 0 1 0")
                if not self.partial_end:
                    self.pending.extend(b"\n")
        else:
            self.pending.extend(b"OK\n")
        return len(data)

    def read(self, count):
        if not self.pending and self.endless:
            self.frames += 1
            if self.frames > 100:
                raise AssertionError("checker ignored its capture duration")
            self.clock += 1.0
            self.pending.extend(spectrum_frame(self.frames, self.detector))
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


if __name__ == "__main__":
    unittest.main()
