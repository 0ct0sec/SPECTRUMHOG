# SPDX-License-Identifier: GPL-3.0-or-later
"""The RDS bench probe decodes a station through the FM audio mode's own chain."""
import io
import itertools
import sys
import unittest
from unittest.mock import Mock

import numpy as np

from hog import fm
from hog.proto import Capture
from tools import rds_probe

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from test_rds import multiplex, station_bits  # noqa: E402


def fm_iq(mpx, offset_hz=250_000):
    """Signed 8-bit I/Q at 2.4 MS/s carrying the multiplex with 75 kHz deviation."""
    fine = np.interp(np.arange(len(mpx) * 10) / 10, np.arange(len(mpx)), mpx.astype(np.float64))
    phase = np.cumsum(2 * np.pi * 75_000 * fine / fm.SAMPLE_RATE)
    t = np.arange(len(fine)) / fm.SAMPLE_RATE
    iq = 0.6 * np.exp(1j * (phase + 2 * np.pi * offset_hz * t))
    raw = np.empty(2 * len(iq), dtype=np.int8)
    raw[0::2] = np.round(iq.real * 127)
    raw[1::2] = np.round(iq.imag * 127)
    return raw.tobytes()


class ProbeTests(unittest.TestCase):
    def test_probe_prints_progress_and_the_decoded_station(self):
        raw = fm_iq(multiplex(station_bits(pi=0x3201, ps="PROBE FM", rt="BENCH\r", repeats=2),
                              lead_s=0.0, tail_s=0.0))
        blocks = [raw[start:start + 2 * fm.BLOCK_SAMPLES]
                  for start in range(0, len(raw) - 2 * fm.BLOCK_SAMPLES + 1, 2 * fm.BLOCK_SAMPLES)]
        radio = Mock()
        tuned = [0.0]
        radio.set_freq.side_effect = lambda mhz: tuned.__setitem__(0, mhz)
        supply = itertools.cycle(blocks)
        radio.read_stream.side_effect = lambda n, rate, gain=None: Capture(n, fm.SAMPLE_RATE, tuned[0], next(supply))
        clock = itertools.count(0.0, 0.1)
        out = io.StringIO()
        gains = tuple(range(0, 500, 25))
        info = rds_probe.probe(radio, 98.0, gains, seconds=len(blocks) * 0.1, clock=lambda: next(clock), out=out)
        radio.set_freq.assert_called_once_with(97.75)
        radio.gain_manual.assert_called_once()
        radio.stop_stream.assert_called_once()
        self.assertEqual(info.pi, 0x3201)
        self.assertEqual((info.ps, info.rt), ("PROBE FM", "BENCH"))
        text = out.getvalue()
        self.assertIn("PI        : 3201", text)
        self.assertIn("name      : PROBE FM", text)
        self.assertIn("radiotext : BENCH", text)
        self.assertIn("yes", text)
        self.assertIn("decode    :", text)

    def test_arguments_are_validated_before_opening_a_receiver(self):
        self.assertIsNone(rds_probe.gain_argument("auto"))
        self.assertEqual(rds_probe.gain_argument("12"), 12)
        for bad in (["120.0"], ["98.0", "--seconds", "0"], ["98.0", "--gain", "-1"]):
            with self.subTest(args=bad), self.assertRaises(SystemExit):
                with unittest.mock.patch("sys.stderr", new=io.StringIO()):
                    rds_probe.main(bad)


if __name__ == "__main__":
    unittest.main()
