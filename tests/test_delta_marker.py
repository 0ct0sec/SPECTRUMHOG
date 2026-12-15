# SPDX-License-Identifier: GPL-3.0-or-later
"""The delta marker references a frequency and reports the cursor's offset from it."""
import time
import unittest

import numpy as np

from hog import spectrum_view, widgets
from hog.app import App
from hog.helptext import reference_lines as help_lines
from hog.engine import State, configure_start
from hog.measure import SpectrumMeasurement
from hog.radios import AIOV2_PROFILE


class DeltaMarkerTests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(self.app.scr.out.close)
        s = self.app.state
        s.profile = AIOV2_PROFILE
        configure_start(s, "fm", "PANO")
        s.connected = True
        s.centre_mhz = 100.0
        self.seed_panorama("fm", {100.0: -20.0, 100.6: -35.0})

    def seed_panorama(self, band, levels):
        s = self.app.state
        plan = AIOV2_PROFILE.bands[band]
        s.band, s.pano_f0, s.pano_f1 = band, float(plan["f0"]), float(plan["f1"])
        s.pano = np.full(2000, -60.0)
        for mhz, level in levels.items():
            s.pano[spectrum_view.source_bin(len(s.pano), (mhz - s.pano_f0) / (s.pano_f1 - s.pano_f0))] = level
        s.pano_rows += 1
        s.pano_measurement = SpectrumMeasurement(
            (s.pano_f0, s.pano_f1, "pano", s.gain, s.bandwidth, plan["nfft"], plan["navg"]),
            time.monotonic(), -60.0, ())

    def text(self):
        self.app.draw()
        return self.app.scr.dump_text()

    def test_fmt_delta(self):
        self.assertEqual(widgets.fmt_delta(0.3), "+300 kHz")
        self.assertEqual(widgets.fmt_delta(-0.0125), "-12.5 kHz")
        self.assertEqual(widgets.fmt_delta(25), "+25 MHz")
        self.assertEqual(widgets.fmt_delta(-1.5), "-1.5 MHz")
        self.assertEqual(widgets.fmt_delta(0), "+0 kHz")

    def test_marker_follows_d_and_the_readout_shows_offset_and_level_difference(self):
        s = self.app.state
        # Put the -20 dB reference at the ceiling regardless of plot height.
        self.app.auto_range, self.app.hi_db = False, -20.0
        self.assertNotIn("Δ", self.text())
        self.app.handle_key("d")
        self.assertEqual(self.app._reference_mhz, 100.0)
        self.assertIn("delta marker at 100 MHz", self.app.toast)
        self.app.toast = ""
        text = self.text()
        self.assertIn("100 MHz -20 dB  Δ +0 kHz +0 dB", text)
        self.assertNotIn("△", text)     # the cursor keeps a shared column
        s.centre_mhz = 100.6
        text = self.text()
        self.assertIn("100.6 MHz -35 dB  Δ +600 kHz -15 dB", text)
        self.assertIn("△", text)
        self.assertNotIn("┊", text)     # the reference stands on a full-height bar
        # d elsewhere moves the marker; d on the marker clears it.
        self.app.handle_key("d")
        self.assertEqual(self.app._reference_mhz, 100.6)
        self.assertIn("Δ +0 kHz +0 dB", self.text())
        self.app.handle_key("d")
        self.assertIsNone(self.app._reference_mhz)
        self.assertIn("cleared", self.app.toast)
        self.assertNotIn("Δ", self.text())
        self.app.handle_key("d")
        self.app.handle_key("D")
        self.assertIsNone(self.app._reference_mhz)
        # On the noise floor the reference shows as a dotted line.
        s.centre_mhz = 99.0
        self.app.handle_key("d")
        s.centre_mhz = 100.0
        text = self.text()
        self.assertIn("┊", text)
        self.assertIn("100 MHz -20 dB  Δ +1 MHz +40 dB", text)

    def test_marker_outside_the_span_is_kept_but_not_reported(self):
        s = self.app.state
        self.app.handle_key("d")
        self.seed_panorama("air", {125.0: -30.0})
        s.centre_mhz = 125.0
        text = self.text()
        self.assertNotIn("Δ", text)
        self.assertNotIn("△", text)
        self.assertEqual(self.app._reference_mhz, 100.0)

    def test_short_headings_fit_the_delta_before_the_held_peak(self):
        s = self.app.state
        s.pano_peak = np.full_like(s.pano, -10)
        self.app.handle_key("d")
        s.centre_mhz = 100.6
        for size in ((40, 12), (60, 16), (80, 24)):
            self.app.scr.resize(size)
            for style, title in (("flat", "WATERFALL"), ("isometric", "ISOMETRIC")):
                with self.subTest(size=size, style=style):
                    self.app.spectrum_style = style
                    text = self.text()
                    self.assertIn("delta marker at 100 MHz", text)
                    heading = next(line for line in text.splitlines() if title in line)
                    self.assertIn("-35 dB", heading)
                    self.assertIn("Δ +600 kHz -15 dB", heading)
                    if size[0] >= 80:
                        self.assertIn("100.6 MHz -35 dB  pk -10", heading)

    def test_outside_span_is_visible_at_minimum_width(self):
        self.app.scr.resize((40, 12))
        self.app.state.centre_mhz = 125.0
        for style in ("flat", "isometric"):
            self.app.spectrum_style = style
            text = self.text()
            self.assertIn("outside", text)
            self.assertIn("▶", text)

    def test_fractional_delta_fits_beside_a_weak_signal(self):
        self.seed_panorama("fm", {100.0: -80, 100.0125: -106})
        self.app.scr.resize((40, 12))
        self.app.handle_key("d")
        self.app.state.centre_mhz = 100.0125
        for style in ("flat", "isometric"):
            self.app.spectrum_style = style
            self.assertIn("-106dB Δ+12.5kHz -26dB", self.text())

    def test_sub_db_differences_round_consistently_in_both_headings(self):
        self.seed_panorama("fm", {100.0: -105.8, 100.1125: -106})
        self.app.handle_key("d")
        self.app.state.centre_mhz = 100.1125
        for size, reading in (((40, 12), "Δ+112.5kHz +0dB"), ((124, 27), "Δ +112.5 kHz +0 dB")):
            self.app.scr.resize(size)
            for style in ("flat", "isometric"):
                self.app.spectrum_style = style
                self.assertIn(reading, self.text())

    def test_isometric_view_and_compact_screens_draw_the_marker(self):
        s = self.app.state
        self.app.handle_key("d")
        s.centre_mhz = 100.6
        self.app.handle_key("V")
        text = self.text()
        self.assertIn("ISOMETRIC", text)
        self.assertIn("Δ +600 kHz -15 dB", text)
        self.assertIn("△", text)
        self.app.handle_key("V")
        for size in ((40, 12), (60, 16), (200, 40)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.app.draw()
        self.assertIn("d delta", self.app.scr.dump_text())

    def test_other_modes_ignore_the_marker_keys_and_help_mentions_them(self):
        self.app.state.mode = "ADSB"
        self.app.handle_key("d")
        self.assertIsNone(self.app._reference_mhz)
        self.app.state = State()
        self.app.handle_key("d")
        self.assertEqual(self.app._reference_mhz, self.app.state.centre_mhz)
        for aio in (True, False):
            text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(40, aio))
            self.assertIn("delta marker", text)


if __name__ == "__main__":
    unittest.main()
