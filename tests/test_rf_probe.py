# SPDX-License-Identifier: GPL-3.0-or-later
"""The automatic-RF bench probe drives the same pieces as the engine, without USB."""
import io
import unittest
from unittest.mock import Mock

import numpy as np

from hog import fm, rfauto
from hog.proto import Capture, HogError
from tools import rf_probe

GAINS = (0, 90, 140, 280, 297, 496)


def carrier_block(peak=40, offset_hz=250_400, t0=0):
    t = (np.arange(fm.BLOCK_SAMPLES) + t0) / fm.SAMPLE_RATE
    signal = peak * (1 + 0.5 * np.cos(2 * np.pi * 1000 * t)) * np.exp(2j * np.pi * offset_hz * t)
    rng = np.random.default_rng(t0 % 7)
    signal = signal + rng.normal(0, 2, len(t)) + 1j * rng.normal(0, 2, len(t))
    return np.column_stack((signal.real, signal.imag)).round().clip(-128, 127).astype(np.int8).tobytes()


class ProbeTests(unittest.TestCase):
    def radio(self, blocks):
        radio = Mock()
        tuned = [0.0]
        radio.set_freq.side_effect = lambda mhz: tuned.__setitem__(0, mhz)
        self.gains = []

        def read(n, rate, **kwargs):
            self.gains.append(kwargs.get("gain"))
            return Capture(n, fm.SAMPLE_RATE, tuned[0], blocks.pop(0))

        radio.read_stream.side_effect = read
        return radio

    def test_automatic_gain_and_afc_run_on_the_stream_and_are_summarised(self):
        clock = iter(np.arange(0, 10, 0.1))
        quiet = np.zeros(fm.BLOCK_SAMPLES * 2, dtype=np.int8)
        quiet[0] = 16
        blocks = [quiet.tobytes()] * 7 + [carrier_block(t0=index * fm.BLOCK_SAMPLES) for index in range(6)]
        radio = self.radio(list(blocks))
        out = io.StringIO()
        rows, summary = rf_probe.probe(radio, 121.5, "AM", GAINS, seconds=1.35, clock=lambda: next(clock), out=out)
        radio.gain_manual.assert_called_once_with(rfauto.default_index(GAINS))
        radio.set_freq.assert_called_once_with(121.25)
        radio.sync.assert_called_once()
        radio.stop_stream.assert_called_once()
        self.assertEqual(len(rows), 13)
        self.assertIn(5, self.gains)
        self.assertEqual(summary["changes"], 1)
        self.assertEqual(summary["final_index"], 5)
        self.assertAlmostEqual(rows[-1]["carrier_hz"], 400, delta=30)
        self.assertGreater(rows[-1]["afc_hz"], 300)
        self.assertAlmostEqual(summary["ppm"], -400 / 121.25, delta=0.3)
        text = out.getvalue()
        self.assertIn("AM 121.500000 MHz, LO 121.250000", text)
        self.assertIn("summary   : 13 blocks, 1 gain changes, final gain 49.6 dB", text)

    def test_fixed_gain_keeps_the_tuner_and_votes_only_with_a_station(self):
        clock = iter(np.arange(0, 10, 0.1))
        noise = np.random.default_rng(3).normal(0, 20, fm.BLOCK_SAMPLES * 2).round().astype(np.int8).tobytes()
        radio = self.radio([noise] * 3)
        rows, summary = rf_probe.probe(radio, 98.0, "FM", GAINS, seconds=0.35, gain=3,
                                       clock=lambda: next(clock), out=io.StringIO())
        radio.gain_manual.assert_called_once_with(3)
        self.assertEqual(self.gains, [None, None, None])
        self.assertIsNone(summary["ppm"])
        self.assertEqual(summary["final_index"], 3)
        with self.assertRaises(HogError):
            rf_probe.probe(radio, 98.0, "SSB", GAINS, out=io.StringIO())

    def test_arguments_are_validated(self):
        self.assertIsNone(rf_probe.gain_argument("auto"))
        self.assertEqual(rf_probe.gain_argument("12"), 12)
        for bad in ("-1", "x"):
            with self.assertRaises(SystemExit):
                rf_probe.main([bad and "98.0", "--mode", "FM", "--gain", bad])
        with self.assertRaises(SystemExit):
            rf_probe.main(["20.0"])
        with self.assertRaises(SystemExit):
            rf_probe.main(["121.5", "--mode", "FM"])


if __name__ == "__main__":
    unittest.main()
