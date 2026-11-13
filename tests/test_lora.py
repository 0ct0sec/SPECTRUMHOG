# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""ELRS/LoRa control-link evidence: measured chirps, hop-set coverage, phrasing.

Nothing here decodes a packet or identifies a drone. The tests pin the
measured quantities the chirp tracker reports and the explicitly uncertain
status phrases built from them.
"""
import unittest

import numpy as np

from hog import lora

FS = 80_003_200.0   # the MediaTek snapshot sample rate the detector runs on


class ChirpDetectionTests(unittest.TestCase):
    def test_synthesised_chirp_is_found_and_mapped_to_its_elrs_channel(self):
        iq = lora.synthesise(32768, FS, 6.0e6, 7, snr_db=15, seed=7)
        found = lora.detect(iq, FS, 2440.4)
        self.assertEqual([(c.sf, c.up) for c in found], [(7, True)])
        self.assertAlmostEqual(found[0].mhz, 2446.4, delta=0.2)
        # 2446.4 MHz is the 46th 1 MHz channel above 2400.4.
        self.assertEqual(found[0].elrs_channel, 46)

    def test_noise_and_a_plain_carrier_do_not_dechirp(self):
        rng = np.random.default_rng(3)
        noise = (rng.standard_normal(32768) + 1j * rng.standard_normal(32768)) * 30
        carrier = noise + 300 * np.exp(2j * np.pi * -12e6 / FS * np.arange(32768))
        self.assertEqual(lora.detect(noise, FS, 2442.0), [])
        self.assertEqual(lora.detect(carrier, FS, 2442.0), [])

    def test_elrs_channel_rejects_frequencies_off_the_plan_or_out_of_band(self):
        self.assertEqual(lora.Chirp(2400.4, 6, True, 0.9, 20.0, 0.8).elrs_channel, 0)
        self.assertEqual(lora.Chirp(2479.4, 6, True, 0.9, 20.0, 0.8).elrs_channel, 79)
        # Half a channel off the grid, and the sub-GHz/5 GHz bands, are not it.
        self.assertIsNone(lora.Chirp(2400.9, 6, True, 0.9, 20.0, 0.8).elrs_channel)
        self.assertIsNone(lora.Chirp(2480.4, 6, True, 0.9, 20.0, 0.8).elrs_channel)
        self.assertIsNone(lora.Chirp(868.0, 7, True, 0.9, 20.0, 0.8).elrs_channel)


class ControlLinkSummaryTests(unittest.TestCase):
    def chirp(self, channel, sf=6):
        return lora.Chirp(lora.ELRS_FIRST_MHZ + channel, sf, True, 0.9, 20.0, 0.8)

    def test_fixed_link_reports_one_channel_and_no_coverage_claim(self):
        tracker = lora.Tracker(window_s=30.0)
        for second in range(5):
            tracker.update([self.chirp(37, sf=7)], float(second))
        summary = tracker.summary(5.0)
        self.assertEqual((summary["chirps"], summary["channels"], summary["hopping"]), (5, 1, False))
        self.assertEqual((summary["span"], summary["channel_list"]), (1, (37,)))
        self.assertAlmostEqual(summary["coverage"], 1 / lora.ELRS_CHANNELS)
        self.assertEqual(lora.describe(summary), "LoRa SF7 chirps x5")

    def test_full_plan_hop_reports_complete_coverage_and_span(self):
        tracker = lora.Tracker(window_s=1000.0)
        for channel in range(lora.ELRS_CHANNELS):
            tracker.update([self.chirp(channel)], float(channel))
        summary = tracker.summary(lora.ELRS_CHANNELS)
        self.assertEqual((summary["channels"], summary["span"]), (80, 80))
        self.assertEqual(summary["coverage"], 1.0)
        self.assertTrue(summary["hopping"])
        self.assertEqual(lora.describe(summary), "ELRS? LoRa SF6 hopping 80/80 ch (250 Hz mode fits)")

    def test_narrow_hop_set_stays_partial_and_keeps_its_span(self):
        tracker = lora.Tracker(window_s=30.0)
        for second, channel in enumerate((2, 5, 9, 14)):
            tracker.update([self.chirp(channel, sf=8)], float(second))
        summary = tracker.summary(10.0)
        self.assertEqual((summary["channels"], summary["span"]), (4, 13))
        self.assertAlmostEqual(summary["coverage"], 4 / lora.ELRS_CHANNELS)
        self.assertTrue(summary["hopping"])
        self.assertEqual(lora.describe(summary), "ELRS? LoRa SF8 hopping 4/80 ch (50 Hz mode fits)")


class DescribeTests(unittest.TestCase):
    def test_empty_or_stale_summary_has_no_phrase(self):
        self.assertEqual(lora.describe({}), "")
        self.assertEqual(lora.describe({"chirps": 0}), "")

    def test_unknown_rate_mode_is_not_invented(self):
        # SF9 is not an ExpressLRS mode: no rate is claimed and no "Hz" leaks.
        phrase = lora.describe({"chirps": 4, "sf": 9, "hopping": True, "channels": 6})
        self.assertEqual(phrase, "ELRS? LoRa SF9 hopping 6/80 ch")
        self.assertNotIn("Hz", phrase)
        self.assertNotIn("mode fits", phrase)

    def test_hopping_without_a_spreading_factor_still_reports_coverage(self):
        phrase = lora.describe({"chirps": 8, "sf": None, "hopping": True, "channels": 12})
        self.assertEqual(phrase, "ELRS? LoRa hopping 12/80 ch")


if __name__ == "__main__":
    unittest.main()
