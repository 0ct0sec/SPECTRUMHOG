# SPDX-License-Identifier: GPL-3.0-or-later
"""Snapshot video channel isolation; synthetic signals are not RF validation."""
import unittest

import numpy as np

from hog import vtxsnap
from hog.mediatek import SAMPLE_RATE_HZ


class VideoChannelIsolationTests(unittest.TestCase):
    def test_other_carriers_do_not_alias_into_the_selected_channel(self):
        for offset in (-30e6, -25e6, -20e6, -15e6, 15e6, 20e6, 25e6, 30e6):
            with self.subTest(offset=offset):
                iq = vtxsnap.synthesise(32768, SAMPLE_RATE_HZ, offset, snr_db=30)
                evidence = vtxsnap.analyse(iq, SAMPLE_RATE_HZ, 0.0)
                self.assertFalse(evidence.timed)
                self.assertEqual(evidence.syncs, 0)

    def test_stronger_neighbour_does_not_replace_the_selected_standard(self):
        for offset in (-20e6, 15e6, 20e6, 25e6):
            with self.subTest(offset=offset):
                wanted = vtxsnap.synthesise(32768, SAMPLE_RATE_HZ, 0.0,
                                          standard="PAL", snr_db=12, seed=1)
                neighbour = vtxsnap.synthesise(32768, SAMPLE_RATE_HZ, offset,
                                             standard="NTSC", snr_db=30, seed=2)
                evidence = vtxsnap.analyse(wanted + neighbour, SAMPLE_RATE_HZ, 0.0)
                self.assertEqual(evidence.standard, "PAL")
                self.assertGreaterEqual(evidence.syncs, 5)
                self.assertGreaterEqual(len(evidence.lines), 4)

    def test_scan_does_not_duplicate_one_carrier_at_an_aliased_preset(self):
        carrier = 5780.0
        centre, presets = next(group for group in vtxsnap.scan_groups()
                               if any(mhz == carrier for mhz, _ in group[1]))
        iq = vtxsnap.synthesise(32768, SAMPLE_RATE_HZ, (carrier - centre) * 1e6, snr_db=30)
        offsets = [(mhz - centre) * 1e6 for mhz, _ in presets]
        levels, floor = vtxsnap.band_levels(iq, SAMPLE_RATE_HZ, offsets)
        candidates = []
        for (mhz, label), offset, level in zip(presets, offsets, levels):
            if level - floor < vtxsnap.POWER_MARGIN_DB:
                continue
            evidence = vtxsnap.analyse(iq, SAMPLE_RATE_HZ, offset)
            if evidence.timed:
                candidates.append((mhz, label, evidence))
        self.assertEqual([(mhz, label) for mhz, label, _ in vtxsnap.nearest_presets(candidates)],
                         [(5780, "F3")])

    def test_incomplete_decimation_block_has_no_video_evidence(self):
        for count in range(vtxsnap.DECIMATION):
            with self.subTest(samples=count):
                evidence = vtxsnap.analyse(np.ones(count, dtype=complex), SAMPLE_RATE_HZ, 0.0)
                self.assertEqual(evidence.syncs, 0)
                self.assertFalse(evidence.timed)


if __name__ == "__main__":
    unittest.main()
