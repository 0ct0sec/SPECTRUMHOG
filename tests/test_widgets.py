# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Widget clipping and frequency-axis boundaries."""
import io
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import theme
from hog.screen import Screen, rgb256
from hog.widgets import Overlay, Waterfall, draw_spectrum, draw_status_bar, resample_max


class WidgetTests(unittest.TestCase):
    def screen(self, width=100, height=20):
        scr = Screen(out=io.StringIO())
        scr.resize((width, height))
        return scr

    def test_negative_text_budget_writes_nothing(self):
        scr = self.screen()
        scr.put(5, 2, "visible", maxw=-1)
        self.assertEqual(scr.dump_text().strip(), "")

    def test_256_colour_fallback_preserves_every_fixed_palette_colour(self):
        levels = (0, 95, 135, 175, 215, 255)
        for r, red in enumerate(levels):
            for g, green in enumerate(levels):
                for b, blue in enumerate(levels):
                    self.assertEqual(rgb256((red, green, blue)), 16 + 36 * r + 6 * g + b)
        for index in range(24):
            self.assertEqual(rgb256((8 + 10 * index,) * 3), 232 + index)

    def test_256_colour_fallback_keeps_dark_gray_and_uses_actual_cube_spacing(self):
        scr = Screen(out=io.StringIO(), truecolor=False)
        scr.resize((2, 1))
        scr.put(0, 0, "AB", fg=(90, 0, 0), bg=(10, 10, 10))
        scr.flush()
        self.assertIn("38;5;52;48;5;232mAB", scr.out.getvalue())
        self.assertNotIn("38;2;", scr.out.getvalue())

    def test_resize_honours_a_terminal_smaller_than_the_app_layout(self):
        scr = self.screen()
        scr.out = Mock()
        scr.out.fileno.return_value = 7
        with patch("hog.screen.os.get_terminal_size", return_value=(25, 8)):
            scr.resize()
        self.assertEqual((scr.w, scr.h), (25, 8))
        self.assertEqual(len(scr.cells), 8)
        self.assertTrue(all(len(row) == 25 for row in scr.cells))

    def test_invalid_environment_dimensions_use_defaults(self):
        for value in ("", "not-a-number", "0", "-10"):
            with self.subTest(value=value), patch.dict("os.environ", {"COLUMNS": value, "LINES": value}):
                scr = Screen(out=io.StringIO())
                self.assertEqual((scr.w, scr.h), (100, 32))
                scr.resize((124, 27))
                self.assertEqual((scr.w, scr.h), (124, 27))

    def test_valid_environment_dimensions_remain_independent(self):
        with patch.dict("os.environ", {"COLUMNS": "invalid", "LINES": "18"}):
            scr = Screen(out=io.StringIO())
        self.assertEqual((scr.w, scr.h), (100, 18))

    def test_external_text_cannot_emit_terminal_controls_or_change_cell_width(self):
        scr = self.screen()
        payload = "radio\x1b[2J\n\t\x07界e\u0301\u202e"
        scr.put(0, 0, payload)
        self.assertEqual(scr.dump_text().splitlines()[0], "radio?[2J????e??")
        scr.flush()
        output = scr.out.getvalue()
        self.assertNotIn("\x1b[2J", output)
        self.assertNotIn("\n", output)
        self.assertNotIn("\t", output)
        self.assertNotIn("\x07", output)

    def test_single_cell_primitives_preserve_one_printable_column(self):
        scr = self.screen()
        scr.cell(0, 0, "\x1b")
        scr.fill(1, 0, 2, 1, "界")
        scr.cell(3, 0, "AB")
        scr.put(4, 0, " ─▀◆")
        self.assertEqual(scr.dump_text().splitlines()[0], "???? ─▀◆")

    def test_terminal_width_exceptions_are_replaced(self):
        scr = self.screen()
        # These pass Unicode category and East Asian width checks, but are
        # zero-column Hangul jamo or two-column compatibility symbols.
        chars = "\u1160\u1161\u11ff\ud7b0\ud7c6\ud7cb\ud7fb\u3248\u324f\u4dc0\u4dff"
        scr.put(0, 0, chars + "A")
        self.assertEqual(scr.dump_text().splitlines()[0], "?" * len(chars) + "A")

    def test_waterfall_ages_follow_elapsed_time_and_survive_ring_wrap(self):
        waterfall = Waterfall(2, depth=3)
        for timestamp in (1.0, 2.0, 10.0, 11.0):
            waterfall.push(np.array([-50.0, -40.0]), timestamp=timestamp)
        self.assertEqual(waterfall.count, 3)
        self.assertEqual([waterfall.age_at(i, 15.0) for i in range(3)], [4.0, 5.0, 13.0])
        self.assertIsNone(waterfall.age_at(3, 15.0))
        self.assertIsNone(waterfall.age_at(-1, 15.0))
        waterfall.clear()
        self.assertIsNone(waterfall.age_at(0, 15.0))
        waterfall.push(np.array([-50.0, -40.0]), timestamp=20.0)
        waterfall.resize(4)
        self.assertIsNone(waterfall.age_at(0, 21.0))

    def test_resampling_preserves_peaks_next_to_missing_bins(self):
        values = np.array([np.nan, -20, -60, np.inf, -np.inf, np.nan])
        np.testing.assert_equal(resample_max(values, 3), [-20, -60, np.nan])
        np.testing.assert_equal(resample_max(values, len(values)),
                                [np.nan, -20, -60, np.nan, np.nan, np.nan])
        self.assertTrue(np.isposinf(values[3]))
        self.assertTrue(np.isnan(resample_max(np.array([]), 4)).all())

    def test_resampling_matches_column_spans_when_shrinking_and_stretching(self):
        rng = np.random.default_rng(42)
        for size in (1, 2, 7, 31, 116, 1024):
            values = rng.normal(size=size)
            values[::5], values[::11], values[::17] = np.nan, np.inf, -np.inf
            original = values.copy()
            # Include a strided input, fractional boundaries, repeated starts,
            # and exact divisors. Missing-only spans must stay missing.
            for source in (values, values[::-2]):
                for width in (0, 1, 2, 3, 7, 58, 116, 193):
                    with self.subTest(size=len(source), width=width):
                        edges = np.linspace(0, len(source), width + 1)
                        expected = []
                        for left, right in zip(edges[:-1], edges[1:]):
                            bins = source[int(left):int(np.ceil(right))]
                            valid = bins[np.isfinite(bins)]
                            expected.append(valid.max() if valid.size else np.nan)
                        result = resample_max(source, width)
                        np.testing.assert_equal(result, expected)
                        self.assertFalse(np.shares_memory(result, source))
            np.testing.assert_equal(values, original)

    def test_resampling_keeps_peak_in_both_columns_at_fractional_boundary(self):
        np.testing.assert_equal(resample_max(np.array([-60., 0., -60.]), 2), [0, 0])
        np.testing.assert_equal(resample_max(np.array([-60., 0.]), 3), [-60, 0, 0])

    def test_waterfall_clips_without_wrapping_and_keeps_source_offsets(self):
        waterfall = Waterfall(6)
        for i in range(8):
            waterfall.push(np.arange(6, dtype=float) + i * 6)
        full = self.screen(6, 4)
        waterfall.draw(full, 0, 0, 6, 4, 0, 48)
        for x, y in ((-2, -1), (2, 2), (10, 10), (-10, -10)):
            with self.subTest(x=x, y=y):
                clipped = self.screen(4, 3)
                waterfall.draw(clipped, x, y, 6, 4, 0, 48)
                for yy in range(clipped.h):
                    for xx in range(clipped.w):
                        if 0 <= xx - x < 6 and 0 <= yy - y < 4:
                            self.assertEqual(clipped.cells[yy][xx], full.cells[yy - y][xx - x])
                        else:
                            self.assertEqual(clipped.cells[yy][xx][0], " ")

    def test_waterfall_missing_bins_never_become_full_scale_streaks(self):
        waterfall = Waterfall(3)
        waterfall.push(np.array([np.inf, -np.inf, np.nan]))
        waterfall.push(np.array([np.nan, np.inf, -np.inf]))
        scr = self.screen()
        waterfall.draw(scr, 0, 0, 3, 1, -70, 0)
        for cell in scr.cells[0][:3]:
            self.assertEqual(cell[1:3], (theme.WATERFALL[0], theme.WATERFALL[0]))

    def test_spectrum_cursor_clips_with_the_rest_of_the_plot(self):
        for x, y in ((-20, -2), (30, 15)):
            with self.subTest(x=x, y=y):
                scr = self.screen(40, 20)
                draw_spectrum(scr, x, y, 40, 8, np.full(34, -60.0),
                              -70, 0, 2400, 2520, cursor_mhz=2400)
                # A cursor above the canvas must not recolour its last rows.
                if y < 0:
                    self.assertTrue(all(cell[1] != theme.CURSOR for cell in scr.cells[-1]))

    def test_collapsed_frequency_span_does_not_crash_on_a_marker(self):
        scr = self.screen()
        draw_spectrum(scr, 0, 0, 40, 8, np.full(34, -60.0), -70, 0, 2400, 2400,
                      markers=[("signal", 2400, theme.CYAN)])

    def test_precise_cursor_label_stays_inside_a_narrow_plot(self):
        scr = self.screen()
        draw_spectrum(scr, 0, 0, 14, 8, np.full(8, -60.0), -70, 0, 1000, 1002,
                      cursor_mhz=1001.234567, frequency_digits=6)
        self.assertEqual(scr.cells[6][5][0], " ")
        self.assertEqual(scr.cells[6][6][0], "▲")

    def test_status_keeps_device_or_error_when_no_right_field_fits(self):
        for left in ("receiver unavailable", "a receiver error that exceeds the status line width"):
            with self.subTest(left=left):
                scr = self.screen(30)
                draw_status_bar(scr, 0, left, "20 sweeps/s │ bw wide │ 12 fps")
                self.assertEqual(scr.dump_text().splitlines()[0].strip(), left[:28])

    def test_segmented_overlay_text_stops_at_the_dialog_border(self):
        scr = self.screen()
        overlay = Overlay("test", [[("A" * 30, theme.TEXT), ("B" * 10, theme.TEXT)]], width=30)
        overlay.draw(scr)
        row = scr.dump_text().splitlines()[9]
        self.assertIn("A" * 26, row)
        self.assertTrue(row.endswith("║"), row)
        self.assertNotIn("B", row)

    def test_cursor_just_outside_the_span_marks_the_edge(self):
        for mhz, marker, col in ((2399, "◀", 6), (2521, "▶", 39)):
            with self.subTest(mhz=mhz):
                scr = self.screen(40)
                draw_spectrum(scr, 0, 0, 40, 8, np.full(34, -60.0),
                              -70, 0, 2400, 2520, cursor_mhz=mhz)
                self.assertEqual(scr.cells[6][col][0], marker)
                self.assertNotIn("▲", scr.dump_text())

    def test_cursor_at_either_span_edge_remains_visible(self):
        for mhz in (2400, 2520):
            with self.subTest(mhz=mhz):
                scr = self.screen(40)
                draw_spectrum(scr, 0, 0, 40, 8, np.full(34, -60.0),
                              -70, 0, 2400, 2520, cursor_mhz=mhz)
                self.assertIn("▲%d" % mhz, scr.dump_text())


if __name__ == "__main__":
    unittest.main()
