# SPDX-License-Identifier: GPL-3.0-or-later
"""The carrier probe labels live spectra with the signal list's own chain."""
import io
import itertools
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.measure import bin_mhz
from hog.proto import HogError, Spectrum
from tools import carrier_probe


def fake_radio(stations):
    """A receiver whose snapshots hold the stations near the tuned centre."""
    radio = Mock()
    radio.mhz = 98.0

    def set_freq(mhz):
        radio.mhz = mhz

    def spec(rate, nfft, navg):
        fs = 2_400_000
        half_bin = fs / 1e6 / (2 * nfft)
        f0 = radio.mhz - fs / 2e6 - half_bin
        f1 = radio.mhz + fs / 2e6 - half_bin
        freqs = bin_mhz(nfft, f0, f1)
        db = np.full(nfft, -60.0)
        for centre, kind, width, level in stations:
            d = freqs - centre
            if kind == "wfm":
                inside = np.abs(d) <= width
                db[inside] = np.maximum(db[inside], level - 20 * (d[inside] / width) ** 2)
            else:
                bin_w = (f1 - f0) / nfft
                db[np.abs(d) <= width / 2] = np.maximum(db[np.abs(d) <= width / 2], level - 14)
                db[np.abs(d) <= 1.6 * bin_w] = np.maximum(db[np.abs(d) <= 1.6 * bin_w], level - 6)
                db[np.abs(d) <= 0.6 * bin_w] = level
        bins = np.clip(np.rint(db * 100), -32768, 32767).astype("<i2").tobytes()
        return Spectrum(radio.mhz, nfft, fs, bins)

    radio.set_freq.side_effect = set_freq
    radio.spec.side_effect = spec
    return radio


class ProbeTests(unittest.TestCase):
    def run_probe(self, centres, stations, seconds=1.5):
        radio = fake_radio(stations)
        clock = itertools.count(0.0, 0.05)
        out = io.StringIO()
        results = carrier_probe.probe(radio, centres, seconds=seconds, clock=lambda: next(clock),
                                      sleep=lambda s: None, out=out)
        return radio, results, out.getvalue()

    def test_labels_and_evidence_for_each_centre(self):
        radio, results, text = self.run_probe(
            [98.0, 121.0], [(98.3, "wfm", 0.12, -20), (121.5, "am", 0.016, -25)])
        self.assertEqual(radio.set_freq.call_args_list[0].args, (98.0,))
        self.assertEqual(radio.set_freq.call_args_list[1].args, (121.0,))
        self.assertEqual([centre for centre, _, _ in results], [98.0, 121.0])
        labels = [[hint.label if hint else None for _, _, _, hint in peaks] for _, _, peaks in results]
        self.assertEqual(labels, [["FM bcast?"], ["Airband?"]])
        self.assertIn("98.0000 MHz", text)
        self.assertIn("FM bcast?", text)
        self.assertIn("Airband?", text)
        self.assertIn("- Present in 100%", text)
        self.assertIn("steady", text)
        self.assertIn("- Crest", text)
        _, _, peaks = results[0]
        activity = peaks[0][2]
        self.assertGreaterEqual(activity.rows, 4)
        self.assertTrue(activity.known)

    def test_empty_span_prints_no_peaks(self):
        _, results, text = self.run_probe([150.0], [], seconds=0.5)
        self.assertEqual(results[0][2], [])
        self.assertIn("0 peaks", text)


class ArgumentTests(unittest.TestCase):
    def test_ranges_step_through_the_span(self):
        self.assertEqual(carrier_probe.parse_centres(["98.0"], 2.4), [98.0])
        centres = carrier_probe.parse_centres(["88-108"], 2.4)
        self.assertEqual(centres[0], 89.2)
        self.assertAlmostEqual(centres[1] - centres[0], 1.92)
        self.assertLess(centres[-1] - 1.2, 108.0)
        self.assertGreaterEqual(centres[-1] + 1.2, 108.0)
        for bad in ("abc", "-5", "108-88", "0", "nan"):
            with self.subTest(bad=bad), self.assertRaises(Exception):
                carrier_probe.parse_centres([bad], 2.4)

    def test_main_validates_before_opening_the_receiver(self):
        for argv in (["--seconds", "0", "98"], ["--navg", "20", "98"], ["--gain", "x", "98"], ["108-88"]):
            with self.subTest(argv=argv), patch.object(carrier_probe, "AIOV2Radio") as radio, \
                    patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    carrier_probe.main(argv)
                self.assertEqual(raised.exception.code, 2)
                radio.assert_not_called()

    def test_main_reports_receiver_errors_and_closes(self):
        radio = Mock()
        radio.open.side_effect = HogError("no receiver")
        with patch.object(carrier_probe, "AIOV2Radio", return_value=radio), \
                patch("sys.stderr", io.StringIO()) as errors:
            self.assertEqual(carrier_probe.main(["98"]), 1)
        self.assertIn("no receiver", errors.getvalue())
        radio.close.assert_called_once()

    def test_main_runs_the_probe_with_the_requested_gain(self):
        radio = fake_radio([(98.3, "wfm", 0.12, -20)])
        radio.open.return_value = Mock(family="AIO v2 RTL-SDR")
        radio.port_name = "USB 0"
        clock = itertools.count(0.0, 0.05)
        with patch.object(carrier_probe, "AIOV2Radio", return_value=radio) as factory, \
                patch.object(carrier_probe.time, "monotonic", side_effect=lambda: next(clock)), \
                patch.object(carrier_probe.time, "sleep", lambda s: None), \
                patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(carrier_probe.main(["--gain", "20", "--seconds", "1", "--serial", "25120901", "98.0"]), 0)
        factory.assert_called_once_with(0, serial="25120901", ppm=0)
        radio.gain_manual.assert_called_once_with(20)
        radio.gain_hardware.assert_not_called()
        radio.close.assert_called_once()
        self.assertIn("FM bcast?", out.getvalue())


if __name__ == "__main__":
    unittest.main()
