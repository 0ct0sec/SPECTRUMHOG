# SPDX-License-Identifier: GPL-3.0-or-later
"""The flat trace, peak hold and guides share the same pixel geometry."""
import io
import unittest
from unittest.mock import patch

import numpy as np

from hog import graphics, sixel, theme
from hog.screen import Screen
from hog.spectrum_view import draw_scale
from hog.widgets import Waterfall, _pixel_spectrum, draw_spectrum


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
        history = Waterfall(len(values))
        history.push(values)
        row = history._pixels(96, 1, -80, 80)[0]
        for column, db in ((37, -10), (40, -75), (43, -20)):
            self.assertEqual(row[column], 1 + round((1 + db / 80) * (len(theme.WATERFALL) - 1)))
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

        history = Waterfall(len(values))
        history.push(values)
        row = history._pixels(96, 1, -80, 80)[0]
        np.testing.assert_array_equal(row[17:20], [1, 1 + round(.875 * (len(theme.WATERFALL) - 1)), 1])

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

    def test_waterfall_and_key_match_the_trace_heat_in_each_theme(self):
        self.addCleanup(theme.apply, theme.current)
        history = Waterfall(2)
        # Both endpoints clip before interpolation, as they do on the trace.
        history.push(np.array([-160., 10.]))
        for name in theme.NAMES:
            with self.subTest(theme=name):
                theme.apply(name)
                scr = self.screen()
                scr.cell_px = (9, 9)
                with patch.object(sixel, "encode", wraps=sixel.encode) as encode:
                    history.draw(scr, 2, 1, 9, 9, -80, 0)
                    draw_scale(scr, 12, 1, 9)
                (rows, palette), (key, scale) = [call.args for call in encode.call_args_list]
                self.assertEqual(palette, tuple(theme.WATERFALL))
                self.assertEqual(scale, palette)
                # The two bin centres straddle the midpoint at pixel 40.
                self.assertEqual(rows[0, 40], 1 + round(.5 * (len(palette) - 1)))
                self.assertEqual(rows[0, 0], 1)
                self.assertEqual(rows[0, -1], len(palette))
                self.assertTrue((rows[:3] == rows[0]).all())
                self.assertFalse(rows[3:].any())
                trace = self.raster([0]).levels
                np.testing.assert_array_equal(key[4:81, 0], trace[4:, 0])
                self.assertEqual(key[0, 0], len(palette))
                self.assertEqual(key[40, 0], rows[0, 40])
                self.assertIn("HI", scr.dump_text())
                self.assertIn("LO", scr.dump_text())

    def test_history_scroll_wrap_resize_and_mask_preserve_real_rows(self):
        history = Waterfall(1, depth=10)
        for i in range(13):
            history.push(np.array([float(i)]), timestamp=100 + i)
        before = history.rows.copy()
        scr = self.screen()
        with patch.object(sixel, "encode", wraps=sixel.encode) as encode:
            oldest = history.draw(scr, 1, 1, 8, 3, 0, 12)
            self.assertEqual(oldest, [5, 9])
            rows, _ = encode.call_args.args
            expected = 1 + np.rint(np.arange(12, 2, -1) / 12 * (len(theme.WATERFALL) - 1))
            np.testing.assert_array_equal(rows[:, 0], np.repeat(expected, 3))
            scr.put(2, 1, "menu")
            scr.flush()
            masked, _ = encode.call_args.args
            self.assertFalse(masked[:16, 8:40].any())
            np.testing.assert_array_equal(masked[16:], rows[16:])
            scr.clear()
            scr.cell_px = (10, 22)
            self.assertEqual(history.draw(scr, 1, 1, 8, 1, 0, 24), [7])
            resized, _ = encode.call_args.args
            self.assertEqual(resized.shape, (24, 80))
            self.assertEqual(resized[0, 0], 1 + round(.5 * (len(theme.WATERFALL) - 1)))
            self.assertFalse(resized[22:].any())
        np.testing.assert_array_equal(history.rows, before)
        self.assertEqual(history.age_at(7, 112), 7)

    def test_waterfall_keeps_half_blocks_when_pixels_are_unavailable_or_channels_mapped(self):
        history = Waterfall(3)
        for i in range(12):
            history.push(np.array([-70., -50., -i]))
        for pixels, columns in ((None, None), ((8, 16), None), ((8, 16), [2, -1, 1])):
            scr, text = self.screen(), self.screen(False)
            scr.cell_px = pixels
            with patch.object(scr, "image", return_value=False) as image:
                for screen in (scr, text):
                    self.assertEqual(history.draw(screen, 1, 1, 3, 3, -80, 0, columns), [1, 3, 5])
            self.assertEqual(image.called, bool(pixels and columns is None))
            self.assertEqual(scr.cells, text.cells)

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

    def test_cursor_readout_leaves_nearby_signals_visible_even_at_the_edges(self):
        for native in (True, False):
            for cursor, reference in ((100.5, 99.5), (84.5, 85.5), (117.5, 116.5)):
                with self.subTest(native=native, cursor=cursor):
                    scr = self.screen(native)
                    marks = (86.5, 101.5, 115.5)
                    draw_spectrum(scr, 0, 0, 40, 14, np.full(34, -60.), -80, 0, 84.5, 117.5,
                                  cursor_mhz=cursor, reference_mhz=reference, frequency_digits=1,
                                  marks=marks, outline=True)
                    axis = scr.dump_text().splitlines()[-2]
                    self.assertIn(str(cursor), axis)
                    for frequency in marks:
                        self.assertEqual(axis[6 + int(frequency - 84.5)], "◆")
                    self.assertEqual(axis[6 + int(cursor - 84.5)], "▲")
                    self.assertEqual(axis[6 + int(reference - 84.5)], "△")


if __name__ == "__main__":
    unittest.main()
