# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Widget clipping and frequency-axis boundaries."""
import io
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import theme
from hog.screen import Screen, rgb256
from hog.widgets import (Overlay, Waterfall, axis_ticks, draw_logo, draw_menu_bar, draw_spectrum,
                         draw_status_bar, resample_max)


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

    def test_waterfall_latest_rows_come_newest_first_across_the_ring_wrap(self):
        waterfall = Waterfall(2, depth=3)
        for step in range(5):
            waterfall.push(np.full(2, float(step)), timestamp=100 + step)
        rows, times = waterfall.latest(2)
        np.testing.assert_equal(rows[:, 0], [4, 3])
        np.testing.assert_equal(times, [104, 103])
        rows, times = waterfall.latest(10)
        np.testing.assert_equal(rows[:, 0], [4, 3, 2])
        self.assertEqual(waterfall.latest(0)[0].shape, (0, 2))
        self.assertEqual(Waterfall(2).latest(3)[0].shape, (0, 2))
        # One column comes back without copying whole rows.
        column, times = waterfall.latest(2, 1)
        np.testing.assert_equal(column, [4, 3])
        np.testing.assert_equal(times, [104, 103])
        self.assertEqual(column.shape, (2,))
        self.assertEqual(Waterfall(2).latest(3, 0)[0].shape, (0,))
        rows, times = Waterfall(2).recent(100, 5)
        self.assertEqual((rows.shape, times.shape), ((0, 2), (0,)))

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

    def test_waterfall_resamples_for_display_without_changing_history(self):
        waterfall = Waterfall(12, depth=4)
        older = np.array([-60., -60., -60., -20., np.nan, np.nan] * 2)
        newer = np.array([np.nan, np.nan, -10., -60., -60., -60.] * 2)
        waterfall.push(older, timestamp=10)
        waterfall.push(newer, timestamp=20)
        rows, times = waterfall.rows.copy(), waterfall.times.copy()
        for width in (3, 7, 24):
            with self.subTest(width=width):
                reference = Waterfall(width)
                reference.push(resample_max(older, width))
                reference.push(resample_max(newer, width))
                expected, actual = self.screen(width, 2), self.screen(width, 2)
                reference.draw(expected, 0, 0, width, 2, -70, 0)
                waterfall.draw(actual, 0, 0, width, 2, -70, 0)
                self.assertEqual(actual.cells, expected.cells)
                clipped = self.screen(width - 1, 1)
                waterfall.draw(clipped, -1, 0, width, 2, -70, 0)
                self.assertEqual(clipped.cells[0], expected.cells[0][1:])
        self.assertEqual((waterfall.width, waterfall.head, waterfall.count), (12, 2, 2))
        np.testing.assert_equal(waterfall.rows, rows)
        np.testing.assert_equal(waterfall.times, times)

    def test_compact_spectrum_grid_labels_each_row_once_and_stays_within_scale(self):
        scr = self.screen(40, 6)
        with patch.object(scr, "put", wraps=scr.put) as put:
            draw_spectrum(scr, 0, 0, 40, 6, np.full(34, np.nan), -78, -0.5, 2400, 2520)
        rows = []
        levels = []
        for call in put.call_args_list:
            _, row, text, *_ = call.args
            if text.endswith("┤"):
                rows.append(row)
                levels.append(int(text[:-1]))
        self.assertEqual(len(set(rows)), len(rows))
        self.assertEqual(max(levels), -10)

    def test_flat_spectrum_is_a_waterfall_heatmap_in_every_theme(self):
        self.addCleanup(theme.apply, theme.DEFAULT)
        for name in theme.NAMES:
            with self.subTest(theme=name):
                theme.apply(name)
                lut = theme.WATERFALL
                last = len(lut) - 1
                full = self.screen(40, 14)
                draw_spectrum(full, 0, 0, 40, 14, np.full(34, 0.0), -70, 0, 2400, 2520)
                column = [full.cells[row][6] for row in range(12)]
                expected = [lut[int((12 - row) / 12 * last)] for row in range(12)]
                self.assertTrue(all(cell[0] == "█" for cell in column))
                self.assertEqual([cell[1] for cell in column], expected)
                self.assertEqual(expected[0], lut[-1])
                self.assertNotEqual(expected[0], expected[-1])
                half = self.screen(40, 14)
                draw_spectrum(half, 0, 0, 40, 14, np.full(34, -35.0), -70, 0, 2400, 2520)
                self.assertEqual(half.cells[6][6][:2], ("█", lut[int(0.5 * last)]))
                self.assertNotEqual(half.cells[6][6][1], lut[-1])
                self.assertTrue(all(cell[0] not in theme.EIGHTHS[1:] for cell in half.cells[0]))
                floor = self.screen(40, 14)
                draw_spectrum(floor, 0, 0, 40, 14, np.full(34, -70.0), -70, 0, 2400, 2520)
                self.assertTrue(all(cell[0] not in theme.EIGHTHS[1:] for row in floor.cells[:12] for cell in row))

    def test_trace_outline_uses_native_pixels_or_a_cap_without_bridging_holes(self):
        screen = self.screen(40, 14)
        values = np.full(34, -35.)
        values[10:20] = np.nan
        screen.cell_px = (8, 16)
        args = (screen, 0, 0, 40, 14, values, -70, 0, 2400, 2520)
        draw_spectrum(*args, outline=True)
        self.assertEqual(screen.cells[6][6][:3], ("▔", theme.TRACE, theme.WATERFALL[(len(theme.WATERFALL) - 1) // 2]))
        self.assertNotEqual(screen.cells[6][21][1], theme.TRACE)
        screen.sixel = True
        draw_spectrum(*args, outline=True)
        self.assertEqual(len(screen.images), 1)
        # Mask both finite stretches. No part of the trace should remain.
        screen.fill(6, 0, 10, 12, "X")
        screen.fill(26, 0, 14, 12, "X")
        screen.flush()
        self.assertFalse(screen._shown)

    def test_spectrum_grid_and_peak_use_the_live_bar_level_geometry(self):
        for height in (6, 8, 13, 21):
            with self.subTest(height=height):
                grid = self.screen(40, height)
                draw_spectrum(grid, 0, 0, 40, height, np.full(34, np.nan), -70, 0, 2400, 2520)
                for row in range(height - 2):
                    label = "".join(cell[0] for cell in grid.cells[row][:4]).strip()
                    if not label or float(label) <= -70:
                        continue
                    level = float(label)
                    bars = self.screen(40, height)
                    draw_spectrum(bars, 0, 0, 40, height, np.full(34, level), -70, 0, 2400, 2520)
                    occupied = [i for i in range(height - 2)
                                if bars.cells[i][6][0] in theme.EIGHTHS[1:] + "█"]
                    self.assertEqual(occupied[0], row, (height, level))
                    peaks = self.screen(40, height)
                    draw_spectrum(peaks, 0, 0, 40, height, np.full(34, np.nan),
                                  -70, 0, 2400, 2520, peak=np.full(34, level))
                    self.assertEqual(peaks.cells[row][6][0], "▔")

    def test_logo_rows_keep_their_alignment_at_every_width(self):
        for width in (60, 80, 81, 100, 124):
            with self.subTest(width=width):
                scr = self.screen(width, 10)
                draw_logo(scr, 1, small=True)
                starts = [next(col for col, cell in enumerate(scr.cells[1 + i]) if cell[0] != " ")
                          for i in range(len(theme.LOGO_SMALL))]
                offsets = [len(row) - len(row.lstrip(" ")) for row in theme.LOGO_SMALL]
                self.assertEqual([start - offset for start, offset in zip(starts, offsets)],
                                 [starts[0]] * len(starts))

    def test_axis_ticks_land_on_round_frequencies(self):
        # The AIO live span is shifted by half a bin so bin centres align
        # with columns; its labels must still read as round frequencies.
        decimals, ticks = axis_ticks(98.798828125, 101.198828125, 8)
        self.assertEqual((decimals, ticks), (2, [99, 99.25, 99.5, 99.75, 100, 100.25, 100.5, 100.75, 101]))
        self.assertEqual(axis_ticks(2400, 2520, 8), (0, [2400 + 10 * k for k in range(13)]))
        self.assertEqual(axis_ticks(2397, 2477, 2), (0, [2400, 2450]))
        self.assertEqual(axis_ticks(88, 108, 8), (1, [90 + 2.5 * k for k in range(8)]))
        self.assertEqual(axis_ticks(145.123456, 145.223456, 2), (2, [145.15, 145.2]))
        self.assertEqual(axis_ticks(0.1, 0.2, 1), (1, [0.1, 0.2]))
        for f0, f1 in ((2400, 2400), (2520, 2400), (np.nan, 2400), (2400, np.inf)):
            self.assertEqual(axis_ticks(f0, f1, 8), (0, []))
        self.assertEqual(axis_ticks(2400, 2520, 0), (0, []))
        self.assertLessEqual(len(axis_ticks(0, 1e9, 10 ** 9)[1]), 65)

    def test_spectrum_frequency_labels_sit_on_round_frequencies_and_avoid_collisions(self):
        scr = self.screen(60, 12)
        draw_spectrum(scr, 2, 1, 40, 8, np.full(34, -60.), -70, 0,
                      145.123456, 145.223456, frequency_digits=6)
        labels = "".join(cell[0] for cell in scr.cells[8])
        self.assertIn("145.15", labels)
        self.assertIn("145.2 ", labels)
        self.assertNotIn("145.123456", labels)
        self.assertEqual(labels[42:], " " * 18)
        scr = self.screen(124, 12)
        draw_spectrum(scr, 0, 1, 124, 8, np.full(118, -60.), -70, 0,
                      98.798828125, 101.198828125, frequency_digits=6)
        labels = "".join(cell[0] for cell in scr.cells[8])
        self.assertEqual(labels.split(), ["MHz", "99", "99.25", "99.5", "99.75", "100",
                                          "100.25", "100.5", "100.75", "101"])
        self.assertEqual(scr.cells[7][6 + round((99 - 98.798828125) / 2.4 * 117)][0], "┼")

    def test_spectrum_compact_axis_rounds_to_fit_inside_rectangle(self):
        scr = self.screen(40, 12)
        scr.fill(0, 0, 40, 12, "!")
        draw_spectrum(scr, 2, 1, 14, 8, np.full(8, -60.), -70, 0,
                      1000000.12, 1000000.22, frequency_digits=6)
        self.assertEqual("".join(cell[0] for cell in scr.cells[8][9:16]), "1000000")
        self.assertEqual(scr.cells[8][16][0], "!")
        self.assertEqual(scr.cells[8][1][0], "!")

    def test_nonfinite_cursor_does_not_claim_to_be_outside_the_span(self):
        for cursor in (np.nan, np.inf, -np.inf):
            with self.subTest(cursor=cursor):
                scr = self.screen(40)
                draw_spectrum(scr, 0, 0, 40, 8, np.full(34, -60.),
                              -70, 0, 2400, 2520, cursor_mhz=cursor)
                self.assertFalse(set(scr.dump_text()) & set("▲◀▶"))

    def test_spectrum_cursor_flags_and_signal_marks_align_with_axis_ticks(self):
        col = 6 + round(35 / 2)
        for options, row, glyph in (({"cursor_mhz": 1.0}, 2, "┆"),
                                    ({"marks": [1.0]}, 6, "◆"),
                                    ({"markers": [("middle", 1.0, theme.CYAN)]}, 1, "╿")):
            with self.subTest(options=options):
                scr = self.screen(42, 8)
                draw_spectrum(scr, 0, 0, 42, 8, np.full(36, np.nan),
                              -70, 0, 0, 2, **options)
                self.assertEqual(scr.cells[row][col][0], glyph)

    def test_invalid_level_scales_use_the_same_safe_default_in_both_widgets(self):
        for lo, hi in ((0, 0), (10, -10), (np.nan, 0), (-70, np.inf)):
            with self.subTest(lo=lo, hi=hi):
                values = np.full(34, -40.)
                expected, actual = self.screen(40), self.screen(40)
                draw_spectrum(expected, 0, 0, 40, 8, values, -70, 0, 2400, 2520)
                draw_spectrum(actual, 0, 0, 40, 8, values, lo, hi, 2400, 2520)
                self.assertEqual(actual.cells, expected.cells)
                waterfall = Waterfall(34)
                waterfall.push(values)
                waterfall.draw(expected, 0, 10, 34, 3, -70, 0)
                waterfall.draw(actual, 0, 10, 34, 3, lo, hi)
                self.assertEqual(actual.cells, expected.cells)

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
        self.assertEqual(scr.cells[6][10][0], "▲")
        self.assertEqual("".join(cell[0] for cell in scr.cells[6][6:10]), "1001")
        self.assertEqual(scr.cells[6][14][0], " ")

    def test_status_keeps_device_or_error_when_no_right_field_fits(self):
        for left in ("receiver unavailable", "a receiver error that exceeds the status line width"):
            with self.subTest(left=left):
                scr = self.screen(30)
                draw_status_bar(scr, 0, left, "20 sweeps/s │ bw wide │ 12 fps")
                self.assertEqual(scr.dump_text().splitlines()[0].strip(), left[:28])

    def test_menu_bar_keeps_complete_shortcuts_at_the_width_boundary(self):
        scr = self.screen(19)
        draw_menu_bar(scr, 0, (("a", "first"), ("b", "second")))
        self.assertEqual(scr.dump_text().splitlines()[0], " a first  b second")
        self.assertEqual(scr.cells[0][-1][0], " ")

    def test_menu_bar_reserves_only_the_gaps_between_essential_shortcuts(self):
        scr = self.screen(24)
        draw_menu_bar(scr, 0, (("/", "Menu"),), tail_items=(("h", "Help"), ("q", "Quit")))
        self.assertEqual(scr.dump_text().splitlines()[0], " / Menu  h Help  q Quit")
        self.assertEqual(scr.cells[0][-1][0], " ")

    def test_menu_bar_readout_yields_to_menu_and_essential_shortcuts(self):
        scr = self.screen(40)
        for right in ("a long receiver readout", "R" * 50):
            with self.subTest(right=right):
                draw_menu_bar(scr, 0, (("/", "Menu"), ("1/2/3", "Spectrum")),
                              right=right, tail_items=(("h", "Help"), ("q", "Quit")))
                row = scr.dump_text().splitlines()[0]
                for hint in ("/ Menu", "h Help", "q Quit"):
                    self.assertIn(hint, row)
                self.assertNotIn(right, row)

    def test_menu_bar_readout_and_shortcuts_keep_separate_cells(self):
        scr = self.screen(24)
        draw_menu_bar(scr, 0, (("/", "Menu"),), right="2437 MHz", tail_items=(("q", "Quit"),), gap=1)
        row = "".join(cell[0] for cell in scr.cells[0])
        self.assertEqual(row, " / Menu q Quit 2437 MHz ")

    def test_segmented_overlay_text_stops_at_the_dialog_border(self):
        scr = self.screen()
        overlay = Overlay("test", [[("A" * 30, theme.TEXT), ("B" * 10, theme.TEXT)]], width=30)
        overlay.draw(scr)
        row = scr.dump_text().splitlines()[9]
        self.assertIn("A" * 26, row)
        self.assertTrue(row.endswith("║"), row)
        self.assertNotIn("B", row)

    def test_overlay_reverses_scroll_at_the_end_before_the_next_draw(self):
        scr = self.screen(40, 12)
        overlay = Overlay("log", ["event %02d" % i for i in range(20)])
        overlay.draw(scr)
        end = len(overlay.lines) - overlay.page_rows(scr)
        for overshoot in (10 ** 9, 1, 8):
            with self.subTest(overshoot=overshoot):
                overlay.scroll = end
                overlay.scroll_by(overshoot)
                overlay.scroll_by(-1)
                self.assertEqual(overlay.scroll, end - 1)
                scr.clear()
                overlay.draw(scr)
                self.assertIn("event %02d" % (end - 1), scr.dump_text())
                self.assertNotIn("event 19", scr.dump_text())

    def test_overlay_selection_marker_moves_without_consuming_text_columns(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                scr = self.screen(*size)
                text = "1234567890" * 3 + "12"
                overlay = Overlay("signals", ["Heading", text, "Second signal"],
                                  width=36, selectable=True, select_min=1)
                overlay.draw(scr)
                self.assertIn(">" + text + " ║", scr.dump_text())
                self.assertNotIn(">Heading", scr.dump_text())
                overlay.move(1)
                scr.clear()
                overlay.draw(scr)
                self.assertNotIn(">" + text, scr.dump_text())
                self.assertIn(">Second signal", scr.dump_text())
                self.assertIn(text, scr.dump_text())

    def test_overlay_scroll_uses_the_resized_capacity_before_drawing(self):
        scr = self.screen(80, 24)
        overlay = Overlay("log", ["event %02d" % i for i in range(40)])
        overlay.draw(scr)
        scr.resize((40, 12))
        page = overlay.page_rows(scr)
        overlay.scroll_by(10 ** 9, page_rows=page)
        overlay.scroll_by(-page, page_rows=page)
        self.assertEqual(overlay.scroll, len(overlay.lines) - 2 * page)
        overlay.draw(scr)
        self.assertIn("event 32", scr.dump_text())
        self.assertIn("event 35", scr.dump_text())

    def test_overlay_can_scroll_back_after_the_content_shrinks(self):
        scr = self.screen(40, 12)
        overlay = Overlay("log", list(range(40)))
        overlay.draw(scr)
        overlay.scroll_by(10 ** 9)
        overlay.lines = overlay.lines[:10]
        overlay.scroll_by(-1)
        self.assertEqual(overlay.scroll, 5)

    def test_cursor_just_outside_the_span_marks_the_edge(self):
        for mhz, marker, col in ((2399, "◀", 6), (2521, "▶", 39)):
            with self.subTest(mhz=mhz):
                scr = self.screen(40)
                draw_spectrum(scr, 0, 0, 40, 8, np.full(34, -60.0),
                              -70, 0, 2400, 2520, cursor_mhz=mhz)
                self.assertEqual(scr.cells[6][col][0], marker)
                self.assertNotIn("▲", scr.dump_text())

    def test_cursor_arrow_and_stem_align_with_axis_ticks(self):
        for mhz, col in ((2400, 6), (2450, 21), (2500, 35)):
            with self.subTest(mhz=mhz, col=col):
                grid = self.screen(42)
                draw_spectrum(grid, 0, 0, 42, 8, np.full(36, np.nan), -70, 0, 2400, 2520)
                self.assertEqual(grid.cells[6][col][0], "┼")
                scr = self.screen(42)
                draw_spectrum(scr, 0, 0, 42, 8, np.full(36, np.nan),
                              -70, 0, 2400, 2520, cursor_mhz=mhz)
                self.assertEqual(scr.cells[6][col][0], "▲")
                self.assertEqual(scr.cells[2][col][0], "┆")
                self.assertIn(str(mhz), "".join(cell[0] for cell in scr.cells[6]))

    def test_cursor_readout_keeps_precision_on_either_side_of_the_arrow(self):
        for mhz, col in ((145.123456, 6), (145.173456, 22), (145.223456, 39)):
            with self.subTest(mhz=mhz):
                scr = self.screen(40)
                draw_spectrum(scr, 0, 0, 40, 8, np.full(34, np.nan), -70, 0,
                              145.123456, 145.223456, cursor_mhz=mhz, frequency_digits=6)
                self.assertEqual(scr.cells[6][col][0], "▲")
                self.assertIn("%.6f" % mhz, "".join(cell[0] for cell in scr.cells[6]))

    def test_cursor_arrow_stays_on_the_clicked_frequency_column(self):
        for col in (6, 7, 15, 24, 40, 41):
            with self.subTest(col=col):
                scr = self.screen(42)
                # Mouse tuning interpolates the front-axis endpoints this way.
                mhz = 145 + (col - 6) / 35 * 2
                draw_spectrum(scr, 0, 0, 42, 8, np.full(36, np.nan), -70, 0,
                              145, 147, cursor_mhz=mhz, frequency_digits=6)
                self.assertEqual(scr.cells[6][col][0], "▲")

    def test_cursor_keeps_the_arrow_when_no_numeric_label_fits(self):
        scr = self.screen(30)
        draw_spectrum(scr, 0, 0, 14, 8, np.full(8, np.nan), -70, 0,
                      10000, 10002, cursor_mhz=10001, frequency_digits=6)
        self.assertEqual(scr.cells[6][10][0], "▲")
        self.assertEqual(sum(cell[2] == theme.CURSOR for cell in scr.cells[6]), 1)


if __name__ == "__main__":
    unittest.main()
