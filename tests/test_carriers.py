# SPDX-License-Identifier: GPL-3.0-or-later
"""Spectral hints keep limited evidence and unresolved widths explicit."""
from dataclasses import replace
import unittest

import numpy as np

from hog.carriers import classify_peak
from hog.measure import Peak, bin_mhz, find_peaks


def spectrum_hints(centre, width, *, span=2.4, n=1024, level=-30.0,
                   f0=None, smooth_mhz=None):
    """An ideal plateau tests integration with measurement, not a RF decoder."""
    f0 = centre - span / 2 if f0 is None else f0
    f1 = f0 + span
    frequencies = bin_mhz(n, f0, f1)
    db = np.where(np.abs(frequencies - centre) <= width / 2, level, -60.0)
    native_bin = span / n
    peaks = find_peaks(db, f0, f1, floor_db=-60.0,
                       smooth_mhz=3 * native_bin if smooth_mhz is None else smooth_mhz)
    return peaks, [classify_peak(p, bin_mhz=native_bin, f0=f0, f1=f1) for p in peaks]


class CarrierTests(unittest.TestCase):
    def test_tetra_sized_carrier_in_common_bands_is_only_a_candidate(self):
        for centre in (385.125, 395.125, 415.125, 425.125, 455.125, 465.125):
            with self.subTest(centre=centre):
                peaks, hints = spectrum_hints(centre, 0.025)
                self.assertEqual(len(peaks), 1)
                self.assertEqual(hints[0].label, "TETRA?")
                self.assertIn("Other narrowband signals", hints[0].reason)
                self.assertIn("unconfirmed", hints[0].reason)

    def test_elrs_compatible_widths_keep_lora_ambiguity(self):
        for centre, width in ((433.775, 0.5), (868.0, 0.5), (915.0, 0.5), (2440.4, 0.8)):
            with self.subTest(centre=centre):
                peaks, hints = spectrum_hints(centre, width)
                self.assertEqual(len(peaks), 1)
                self.assertEqual(hints[0].label, "LoRa/ELRS?")
                self.assertIn("Other links fit", hints[0].reason)
                self.assertIn("no protocol, hopping or drone identified", hints[0].reason)

    def test_c5_snapshot_resolution_can_preserve_an_800khz_candidate(self):
        _, hints = spectrum_hints(2440.4, 0.8, span=80, n=1024, smooth_mhz=0.8)
        self.assertEqual(len(hints), 1)
        self.assertEqual(hints[0].label, "LoRa/ELRS?")

    def test_width_and_band_must_both_match(self):
        for centre, width in ((145.5, 0.025), (405.0, 0.025), (435.0, 0.025),
                              (850.0, 0.025), (395.0, 0.0125), (395.0, 0.1),
                              (915.0, 0.125), (2450.0, 2.0), (2500.0, 0.8),
                              (2450.0, 18.0), (5800.0, 20.0)):
            with self.subTest(centre=centre, width=width):
                _, hints = spectrum_hints(centre, width, span=max(2.4, width * 2))
                self.assertTrue(hints)
                self.assertTrue(all(hint is None for hint in hints))

    def test_adjacent_narrow_carriers_are_not_a_wide_elrs_candidate(self):
        f0, f1, n = 2439.0, 2441.0, 1024
        frequencies = bin_mhz(n, f0, f1)
        db = np.full(n, -60.0)
        for centre in (2439.8, 2440.2):
            db[np.abs(frequencies - centre) < 0.025] = -30.0
        native_bin = (f1 - f0) / n
        peaks = find_peaks(db, f0, f1, smooth_mhz=3 * native_bin)
        self.assertEqual(len(peaks), 2)
        self.assertTrue(all(classify_peak(p, bin_mhz=native_bin, f0=f0, f1=f1) is None
                            for p in peaks))

    def test_underresolved_width_is_not_evidence(self):
        for centre, width, native_bin in ((395.0, 0.025, 0.01), (2440.4, 0.8, 0.25)):
            with self.subTest(centre=centre):
                peak = Peak(centre, -30, width, 30, -60)
                self.assertIsNone(classify_peak(peak, bin_mhz=native_bin,
                                                f0=centre - 2, f1=centre + 2))

    def test_weak_peaks_are_not_promoted_to_protocol_candidates(self):
        peaks, hints = spectrum_hints(395.125, 0.025, level=-51)
        self.assertEqual(len(peaks), 1)
        self.assertEqual(hints, [None])

    def test_either_clipped_edge_is_rejected_after_peak_measurement(self):
        for centre in (2439.9, 2440.9):
            with self.subTest(centre=centre):
                peaks, hints = spectrum_hints(centre, 0.8, f0=2440.0, span=0.8)
                self.assertEqual(len(peaks), 1)
                self.assertEqual(hints, [None])

    def test_asymmetric_clipped_carrier_cannot_hide_behind_its_top_centre(self):
        f0, f1, n = 395.0, 395.1, 1000
        native_bin = (f1 - f0) / n
        db = np.full(n, -60.0)
        # Its top shifts the reported centre away from the cropped edge;
        # centre +/- half the measured width incorrectly appears complete.
        db[:250] = np.linspace(-35.5, -30.0, 250)
        for spectrum in (db, db[::-1]):
            peaks = find_peaks(spectrum, f0, f1, floor_db=-60,
                               smooth_mhz=3 * native_bin)
            self.assertEqual(len(peaks), 1)
            peak = peaks[0]
            margin = peak.width_mhz / 2 + native_bin
            self.assertGreater(peak.mhz - margin, f0)
            self.assertLess(peak.mhz + margin, f1)
            self.assertAlmostEqual(peak.width_mhz, 0.025)
            self.assertTrue(peak.edge_clipped)
            self.assertIsNone(classify_peak(peak, bin_mhz=native_bin, f0=f0, f1=f1))

    def test_missing_bins_do_not_create_apparently_complete_narrow_carriers(self):
        f0, f1, n = 395.0, 395.1, 1000
        native_bin = (f1 - f0) / n
        for signal_stop, gap, expected_peaks in ((600, slice(350, 400), 2),
                                                 (350, slice(300, 301), 1)):
            with self.subTest(gap=gap):
                db = np.full(n, -60.0)
                db[100:signal_stop] = -30
                db[gap] = np.nan
                peaks = find_peaks(db, f0, f1, floor_db=-60,
                                   smooth_mhz=3 * native_bin)
                self.assertEqual(len(peaks), expected_peaks)
                for peak in peaks:
                    self.assertTrue(0.018 <= peak.width_mhz <= 0.030)
                    self.assertTrue(peak.edge_clipped)
                    self.assertIsNone(classify_peak(peak, bin_mhz=native_bin, f0=f0, f1=f1))

    def test_no_hint_for_nonfinite_or_invalid_measurements(self):
        peak = Peak(395.0, -30, 0.025, 30, -60)
        for name in ("mhz", "level_db", "width_mhz", "snr_db", "floor_db"):
            for value in (float("nan"), float("inf"), -float("inf")):
                with self.subTest(name=name, value=value):
                    self.assertIsNone(classify_peak(replace(peak, **{name: value}),
                                                    bin_mhz=0.001, f0=394, f1=396))
        for kwargs in ({"bin_mhz": 0}, {"bin_mhz": -1}, {"bin_mhz": float("nan")},
                       {"f0": float("nan")}, {"f1": float("inf")}, {"f1": 394},
                       {"f1": 393}):
            with self.subTest(kwargs=kwargs):
                args = dict(bin_mhz=0.001, f0=394, f1=396)
                args.update(kwargs)
                self.assertIsNone(classify_peak(peak, **args))
        for width in (0, -0.025):
            self.assertIsNone(classify_peak(replace(peak, width_mhz=width),
                                            bin_mhz=0.001, f0=394, f1=396))


if __name__ == "__main__":
    unittest.main()
