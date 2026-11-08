# SPDX-License-Identifier: GPL-3.0-or-later
"""Automatic gain decisions and the receiver reference-error estimate."""
import math
import unittest

import numpy as np

from hog import rfauto

# The R820T/R860 table librtlsdr reports, in tenths of a dB.
GAINS = (0, 9, 14, 27, 37, 77, 87, 125, 144, 157, 166, 197, 207, 229, 254, 280, 297, 328,
         338, 364, 372, 386, 402, 421, 434, 439, 445, 480, 496)


def block(peak=16, clipped=0, values=480_000, rms=4.0):
    """Signed I/Q bytes with a known peak and number of clipped values."""
    rng = np.random.default_rng(peak)
    bulk = min(peak, 100)
    data = np.clip(rng.normal(0, rms, values).round(), -bulk, bulk)
    data[0], data[1] = peak, -peak
    data[2:2 + clipped] = 127
    return data.astype(np.int8).tobytes()


def quiet(controller, seconds, step=0.1):
    """Feed headroom blocks for that long; return every index the controller chose."""
    changes = []
    for _ in range(int(round(seconds / step))):
        index = controller.update(rfauto.levels(block(16)), step)
        if index is not None:
            changes.append(index)
    return changes


class LevelTests(unittest.TestCase):
    def test_levels_measure_peak_rms_and_clipping(self):
        report = rfauto.levels(block(64, clipped=48))
        self.assertAlmostEqual(report.peak_dbfs, 20 * math.log10(127 / 128), places=6)
        self.assertAlmostEqual(report.clip_fraction, 1e-4)
        self.assertEqual(report.values, 480_000)
        report = rfauto.levels(block(64))
        self.assertAlmostEqual(report.peak_dbfs, 20 * math.log10(64 / 128), places=6)
        self.assertEqual(report.clip_fraction, 0.0)
        self.assertLess(report.rms_dbfs, report.peak_dbfs)
        self.assertGreater(report.rms_dbfs, -40)

    def test_negative_full_scale_counts_as_clipping_and_empty_input_is_silent(self):
        data = np.zeros(1000, dtype=np.int8)
        data[5] = -128
        report = rfauto.levels(data.tobytes())
        self.assertEqual(report.peak_dbfs, 0.0)
        self.assertEqual(report.clip_fraction, 1 / 1000)
        empty = rfauto.levels(b"")
        self.assertEqual((empty.peak_dbfs, empty.rms_dbfs, empty.clip_fraction, empty.values),
                         (-math.inf, -math.inf, 0.0, 0))

    def test_default_index_is_the_table_entry_nearest_30_db(self):
        self.assertEqual(rfauto.default_index(GAINS), 16)
        self.assertEqual(GAINS[rfauto.default_index(GAINS)], 297)
        self.assertEqual(rfauto.default_index(()), 0)
        self.assertEqual(rfauto.default_index((0, 90, 140, 280, 496)), 3)

    def test_rms_samples_both_iq_planes_without_phase_aliasing(self):
        # A 300 kHz carrier at 2.4 MS/s repeats every eight I/Q pairs.
        # Sampling every sixteenth byte measures only I at one phase and
        # can report silence for a strong carrier whose phase is pi/2.
        position = np.arange(240_000)
        for phase in (0.0, np.pi / 4, np.pi / 2):
            carrier = 64 * np.exp(1j * (2 * np.pi * position / 8 + phase))
            values = np.column_stack((carrier.real, carrier.imag)).round().astype(np.int8)
            expected = 20 * np.log10(np.sqrt(np.mean(values.astype(np.float32) ** 2)) / 128)
            with self.subTest(phase=phase):
                self.assertAlmostEqual(rfauto.levels(values.tobytes()).rms_dbfs, expected, delta=0.03)


class GainControllerTests(unittest.TestCase):
    def test_gain_rises_by_at_least_2_db_after_half_a_second_of_headroom(self):
        controller = rfauto.GainController(GAINS)
        self.assertEqual(controller.index, 16)
        self.assertEqual(quiet(controller, 0.4), [])
        self.assertEqual(quiet(controller, 0.1), [17])
        self.assertEqual(GAINS[17] - GAINS[16], 31)
        # Half a second of headroom again, but at most one change per hold.
        self.assertEqual(quiet(controller, 0.4), [])
        self.assertEqual(quiet(controller, 0.1), [19])
        self.assertGreaterEqual(GAINS[19] - GAINS[17], 20)

    def test_a_signal_inside_the_target_window_holds_the_gain(self):
        controller = rfauto.GainController(GAINS)
        for _ in range(20):
            self.assertIsNone(controller.update(rfauto.levels(block(60)), 0.1))
        self.assertEqual(controller.index, 16)

    def test_clipping_steps_down_at_least_3_db_at_once_and_sets_a_ceiling(self):
        controller = rfauto.GainController(GAINS, 17)
        self.assertEqual(controller.update(rfauto.levels(block(64, clipped=48)), 0.1), 16)
        self.assertLessEqual(GAINS[16], GAINS[17] - 30)
        # The clipping level stays off limits while the channel is quiet.
        self.assertEqual(quiet(controller, 5.0), [])
        self.assertEqual(controller.index, 16)
        changes = quiet(controller, 6.0)
        self.assertEqual(changes[:1], [17])

    def test_heavy_clipping_steps_down_6_db_and_a_near_full_scale_peak_counts(self):
        controller = rfauto.GainController(GAINS, 28)
        self.assertEqual(controller.update(rfauto.levels(block(100, clipped=9600)), 0.1), 24)
        self.assertLessEqual(GAINS[24], GAINS[28] - 60)
        # A station that clips a third of the samples is 20 dB too hot.
        controller = rfauto.GainController(GAINS, 28)
        self.assertEqual(controller.update(rfauto.levels(block(100, clipped=160_000)), 0.1), 20)
        self.assertLessEqual(GAINS[20], GAINS[28] - 120)
        controller = rfauto.GainController(GAINS, 28)
        self.assertEqual(controller.update(rfauto.levels(block(110)), 0.1), 26)

    def test_changes_are_spaced_by_the_hold_time(self):
        controller = rfauto.GainController(GAINS, 28)
        overload = rfauto.levels(block(64, clipped=48))
        self.assertEqual(controller.update(overload, 0.1), 26)
        self.assertIsNone(controller.update(overload, 0.1))
        self.assertIsNone(controller.update(overload, 0.1))
        self.assertEqual(controller.update(overload, 0.1), 22)

    def test_table_limits_are_respected_and_the_table_is_validated(self):
        controller = rfauto.GainController(GAINS, 0)
        self.assertIsNone(controller.update(rfauto.levels(block(64, clipped=48)), 0.1))
        controller = rfauto.GainController(GAINS, 28)
        self.assertEqual(quiet(controller, 2.0), [])
        self.assertEqual(rfauto.GainController(GAINS, 99).index, 28)
        self.assertEqual(rfauto.GainController(GAINS, -5).index, 0)
        self.assertAlmostEqual(rfauto.GainController(GAINS).gain_db, 29.7)
        with self.assertRaises(ValueError):
            rfauto.GainController(())
        with self.assertRaises(ValueError):
            rfauto.GainController((10, 5, 20))
        controller = rfauto.GainController(GAINS)
        self.assertIsNone(controller.update(rfauto.levels(block(16)), math.nan))
        self.assertIsNone(controller.update(rfauto.levels(block(16)), -1.0))


class FrequencyEstimateTests(unittest.TestCase):
    def test_ppm_conversions_follow_the_librtlsdr_correction_sign(self):
        # A carrier 1 kHz above its nominal place at 100 MHz means the
        # reference runs 10 ppm slow: the driver correction is -10.
        self.assertAlmostEqual(rfauto.ppm_from_offset(1000, 100), -10)
        self.assertAlmostEqual(rfauto.offset_from_ppm(-10, 100), 1000)
        self.assertAlmostEqual(rfauto.offset_from_ppm(rfauto.ppm_from_offset(-345.6, 121.25), 121.25), -345.6)

    def test_estimate_is_the_median_of_one_smoothed_vote_per_channel(self):
        estimate = rfauto.FrequencyEstimate()
        self.assertIsNone(estimate.ppm)
        self.assertTrue(estimate.add(100.0, -100, 99.75))
        self.assertTrue(estimate.add(120.0, 240, 119.75))
        self.assertTrue(estimate.add(145.0, -290, 144.75))
        self.assertEqual(estimate.channels, 3)
        self.assertAlmostEqual(estimate.ppm, 100 / 99.75, places=6)
        # A repeat vote smooths into that channel's value, not a new voter.
        self.assertTrue(estimate.add(100.0, -200, 99.75))
        self.assertEqual(estimate.channels, 3)
        self.assertAlmostEqual(estimate.ppm, (0.9 * 100 + 0.1 * 200) / 99.75, places=6)

    def test_offsets_too_large_for_a_crystal_and_bad_values_are_rejected(self):
        estimate = rfauto.FrequencyEstimate()
        self.assertFalse(estimate.add(100.0, 30_000, 99.75))
        self.assertFalse(estimate.add(100.0, 10_100, 99.75))
        self.assertTrue(estimate.add(100.0, 9_900, 99.75))
        estimate.clear()
        self.assertFalse(estimate.add(100.0, math.nan, 99.75))
        self.assertFalse(estimate.add(100.0, 10.0, 0.0))
        self.assertFalse(estimate.add(math.inf, 10.0, 99.75))
        self.assertIsNone(estimate.ppm)
        self.assertEqual(estimate.channels, 0)

    def test_estimate_keeps_the_most_recent_sixteen_channels(self):
        estimate = rfauto.FrequencyEstimate()
        for index in range(17):
            estimate.add(100.0 + index, -(100.0 + index) * (index + 1), 100.0 + index)
        self.assertEqual(estimate.channels, 16)
        # The oldest channel voted +1 ppm; without it the median moves up.
        self.assertAlmostEqual(estimate.ppm, 9.5, places=6)
        estimate.clear()
        self.assertIsNone(estimate.ppm)


if __name__ == "__main__":
    unittest.main()
