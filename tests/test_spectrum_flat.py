# SPDX-License-Identifier: GPL-3.0-or-later
"""The flat trace, peak hold and guides share the same pixel geometry."""
import io
import unittest
from unittest.mock import patch

import numpy as np

from hog import graphics, sixel, theme
from hog.screen import Screen
from hog.widgets import _pixel_spectrum, draw_spectrum


class FlatSpectrumTests(unittest.TestCase):
    def raster(self, values, peak=None, *, cursor=None, reference=None, trigger=None):
        # 96 x 81 pixels, so each dB maps to exactly one pixel.
        return _pixel_spectrum((12, 9), 8, 9, values, peak, -80, 80, cursor, reference,
                               trigger, [0.25, 0.75], [-20, -40, -60])

    def test_two_peaks_and_a_valley_fit_inside_one_character(self):
        values = np.full(320, -75.)
        values[120], values[149] = -10, -20
        source = values.copy()
        raster = self.raster(values)
        pixels = raster.levels
        # Both peak centres and the dip are in column 3, pixels 36..47.
        trace = raster.palette.index(theme.TRACE) + 1
        self.assertEqual(pixels[10, 37], trace)
        self.assertEqual(pixels[20, 43], trace)
        self.assertFalse(pixels[:40, 40].any())
        self.assertTrue(pixels[70:, 37].all())
        np.testing.assert_array_equal(values, source)

    def test_fill_follows_the_interpolated_outline_in_each_theme(self):
        self.addCleanup(theme.apply, theme.current)
        for name in theme.NAMES:
            with self.subTest(theme=name):
                theme.apply(name)
                raster = self.raster([-70, -10])
                pixels = raster.levels
                # Halfway across the slope, the heat stops at -40 dB.
                self.assertEqual(pixels[35, 47], 0)
                self.assertIn(raster.palette[pixels[41, 47] - 1], graphics.shades([theme.TRACE]))
                for row in (45, 50, 65, 80):
                    index = round((1 - row / 80) * (len(theme.WATERFALL) - 1))
                    self.assertEqual(raster.palette[pixels[row, 47] - 1], theme.WATERFALL[index])

    def test_one_pixel_gap_and_isolated_sample_survive_grouping(self):
        values = np.full(96, -50.)
        values[17:20] = np.nan, -10, np.inf
        peak = np.full(96, -30.)
        peak[17:20] = np.inf, -5, -np.inf
        raster = self.raster(values, peak)
        self.assertFalse(raster.levels[:, [17, 19]].any())
        self.assertEqual(raster.levels[5, 18], raster.palette.index(theme.PEAK) + 1)
        self.assertEqual(raster.levels[10, 18], raster.palette.index(theme.TRACE) + 1)
        self.assertTrue(raster.levels[30, 21:].all())
        self.assertFalse(self.raster([np.nan, np.inf, -np.inf]).levels.any())

    def test_grid_trigger_and_subcell_guides_use_the_displayed_span(self):
        raster = self.raster([-70], cursor=1, reference=0.95, trigger=-33)
        pixels = raster.levels
        grid, trigger, reference, cursor = range(len(raster.palette) - 3, len(raster.palette) + 1)
        self.assertEqual(pixels[20, 12], grid)
        self.assertEqual(pixels[2, 24], grid)
        self.assertEqual(pixels[33, 12], trigger)
        self.assertNotEqual(pixels[33, 20], trigger)
        self.assertTrue((pixels[::2, 91] == reference).all())
        self.assertTrue((pixels[:, -1] == cursor).all())
        shared = self.raster([-70], cursor=0, reference=0)
        self.assertTrue((shared.levels[:, 0] == cursor).all())

    def screen(self, native=True):
        scr = Screen(out=io.StringIO())
        scr.resize((40, 14))
        scr.sixel = native
        scr.cell_px = (8, 16)
        return scr

    def test_labels_leave_a_held_peak_intact_and_encode_only_once(self):
        for native in (True, False):
            with self.subTest(native=native):
                scr = self.screen(native)
                peak = np.full(34, -60.)
                peak[17] = -10
                with patch.object(sixel, "encode", wraps=sixel.encode) as encode:
                    draw_spectrum(scr, 0, 0, 40, 14, np.full(34, -50.), -80, 0, 0, 33,
                                  peak, 15, [("ch", 17, theme.BLUE)], outline=True,
                                  priority_markers=[("signal", 17, theme.ORANGE)])
                    scr.flush()
                    self.assertEqual(encode.call_count, int(native))
                self.assertIn("signal", scr.dump_text())
                self.assertNotIn("ch", scr.dump_text())
                self.assertNotIn("╿", scr.dump_text())
                if not native:
                    self.assertEqual(scr.cells[1][23][:2], ("▔", theme.PEAK))

    def test_refused_image_keeps_glyphs_guides_and_source_maxima(self):
        fallback, refused = self.screen(False), self.screen()
        values = np.full(1024, -70.)
        values[151] = -12
        with patch.object(refused, "image", return_value=False) as image:
            for scr in (fallback, refused):
                draw_spectrum(scr, 0, 0, 40, 14, values, -80, 0, 0, 33, values + 3, 10,
                              [("a", 26, theme.CYAN)], reference_mhz=22, trigger_db=-47, outline=True)
        image.assert_called_once()
        self.assertEqual(refused.cells, fallback.cells)
        self.assertEqual(refused.cells[1][11][1], theme.TRACE)
        self.assertIn("┄", refused.dump_text())
        self.assertIn("△", refused.dump_text())
        self.assertIn("▲", refused.dump_text())

    def test_reference_keeps_its_axis_cell_beside_the_cursor_and_on_a_signal(self):
        for native in (True, False):
            for cursor, reference in ((100.5, 101.5), (84.5, 85.5), (117.5, 116.5)):
                with self.subTest(native=native, cursor=cursor):
                    scr = self.screen(native)
                    draw_spectrum(scr, 0, 0, 40, 14, np.full(34, -60.), -80, 0, 84.5, 117.5,
                                  cursor_mhz=cursor, reference_mhz=reference, frequency_digits=1,
                                  marks=[reference], outline=True)
                    axis = scr.dump_text().splitlines()[-2]
                    self.assertEqual(axis[6 + int(cursor - 84.5)], "▲")
                    self.assertEqual(axis[6 + int(reference - 84.5)], "△")
                    self.assertIn(str(cursor), axis)


if __name__ == "__main__":
    unittest.main()
