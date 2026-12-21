# SPDX-License-Identifier: GPL-3.0-or-later
"""Isometric history retains acquisition ages, missing bins and plot bounds."""
import io
import re
import unittest
from unittest.mock import patch

import numpy as np

from hog import graphics, theme
from hog.screen import Screen
from hog.spectrum_view import _Pixels, _trace, age_text, cursor_history, draw_isometric
from hog.widgets import Waterfall


class SpectrumViewTests(unittest.TestCase):
    def screen(self, width=100, height=24):
        screen = Screen(out=io.StringIO())
        screen.resize((width, height))
        return screen

    def history(self):
        history = Waterfall(128)
        bins = np.arange(128)
        for step in range(20):
            history.push(-65 + 42 * np.exp(-((bins - 30 - step) / 7) ** 2),
                         timestamp=100 + step * 0.2)
        return history

    def test_live_and_history_render_with_exact_front_axis_hit_target(self):
        history = self.history()
        screen = self.screen()
        target = draw_isometric(screen, 2, 2, 90, 19, history.row_at(0), history,
                                -70, 0, 99, 101, cursor_mhz=100, now=110)
        text = screen.dump_text()
        self.assertIn("history 6.2-10.0s ago", text)
        self.assertIn("MHz", text)
        self.assertIn("▲", text)
        self.assertIn("99", text)
        self.assertIn("101", text)
        self.assertTrue(set(text) & {graphics.sextant(mask) for mask in range(1, 64)})
        self.assertFalse(any(0x2800 <= ord(ch) <= 0x28ff for ch in text))
        self.assertEqual(target, (8, 19, 63, 2, 99, 101))
        self.assertEqual(screen.cells[target[1]][target[0]][0], "┼")
        self.assertEqual(screen.cells[target[1]][target[0] + target[2] - 1][0], "┼")

    def test_drawing_does_not_append_age_or_mutate_history_or_values(self):
        history = self.history()
        rows, times = history.rows.copy(), history.times.copy()
        head, count = history.head, history.count
        values = history.row_at(0).copy()
        original = values.copy()
        peak = values + 10
        peak_original = peak.copy()
        for now in (110, 120):
            screen = self.screen()
            draw_isometric(screen, 0, 0, 100, 24, values, history, -70, 0, 99, 101,
                           peak=peak, now=now)
        self.assertIn("history 16.2-20.0s ago", screen.dump_text())
        self.assertEqual((history.head, history.count), (head, count))
        np.testing.assert_equal(history.rows, rows)
        np.testing.assert_equal(history.times, times)
        np.testing.assert_equal(values, original)
        np.testing.assert_equal(peak, peak_original)

    def test_renderer_clips_to_rectangle_even_offscreen(self):
        history = self.history()
        full = self.screen(38, 7)
        draw_isometric(full, 0, 0, 38, 7, history.row_at(0), history,
                       -70, 0, 99, 101, now=110)
        for x, y in ((-5, -2), (8, 5), (50, 50)):
            with self.subTest(x=x, y=y):
                screen = self.screen(40, 12)
                screen.fill(0, 0, 40, 12, "!", theme.WHITE)
                draw_isometric(screen, x, y, 38, 7, history.row_at(0), history,
                               -70, 0, 99, 101, now=110)
                for yy in range(screen.h):
                    for xx in range(screen.w):
                        if 0 <= xx - x < 38 and 0 <= yy - y < 7:
                            # Some labels leave untouched background cells.
                            if full.cells[yy - y][xx - x][0] != " ":
                                self.assertEqual(screen.cells[yy][xx], full.cells[yy - y][xx - x])
                        else:
                            self.assertEqual(screen.cells[yy][xx][0], "!")

    def test_missing_bins_break_lines_and_do_not_occlude_history(self):
        pixels = _Pixels(9, 10)
        pixels.dot(4, 5, theme.PINK)
        values = np.array([-20, -20, np.nan, np.inf, -np.inf, np.nan, np.nan, -20, -20])
        _trace(pixels, values, 0, 9, 9, 9, -90, 90)
        self.assertEqual(pixels.rows[5][4], theme.PINK)
        self.assertTrue(all(pixels.rows[y][3] is None for y in range(10)))
        self.assertTrue(all(pixels.rows[y][6] is None for y in range(10)))
        self.assertTrue(any(pixels.rows[y][0] is not None for y in range(10)))

    def test_empty_history_reports_waiting_and_invalid_span_is_not_tunable(self):
        screen = self.screen(38, 7)
        target = draw_isometric(screen, 0, 0, 38, 7, np.full(32, np.nan), Waterfall(32),
                                -70, 0, 100, 100, now=100)
        self.assertIsNone(target)
        self.assertIn("history: waiting", screen.dump_text())
        self.assertIsNone(draw_isometric(screen, 0, 0, 20, 3, [], Waterfall(1),
                                         -70, 0, 99, 101))

    def test_minimum_app_plot_keeps_axes_trace_and_history_caption(self):
        screen = self.screen(38, 6)
        history = self.history()
        target = draw_isometric(screen, 0, 0, 38, 6, history.row_at(0), history,
                                -70, 0, 124.613, 125.637, frequency_digits=3, now=110)
        self.assertEqual(target[1:4], (4, 25, 2))
        text = screen.dump_text()
        self.assertIn("history 6.2-10.0s ago", text)
        # Too narrow for a labelled time axis: every column stays with the traces.
        self.assertNotIn("now", text)
        self.assertIn("125 ", text)
        self.assertIn("125.5", text)
        self.assertNotIn("124.613", text)
        self.assertTrue(set(text) & {graphics.sextant(mask) for mask in range(1, 64)})
        self.assertFalse(any(0x2800 <= ord(ch) <= 0x28ff for ch in text))

    def test_sixel_history_preserves_labels_mouse_target_and_overlay_lifecycle(self):
        history = self.history()
        screen = self.screen()
        screen.sixel, screen.cell_px = True, (10, 22)
        target = draw_isometric(screen, 2, 2, 90, 19, history.row_at(0), history,
                                -70, 0, 99, 101, cursor_mhz=100, now=110)
        self.assertEqual(target, (8, 19, 63, 2, 99, 101))
        self.assertEqual(len(screen.images), 1)
        self.assertIn("history 6.2-10.0s ago", screen.dump_text())
        self.assertFalse(set(screen.dump_text()) & {graphics.sextant(mask) for mask in range(1, 64)})
        image = screen.images[0]
        self.assertLessEqual(image[0] + image[2], 92)
        self.assertLessEqual(image[1] + image[3], target[1])
        self.assertTrue(image[4].startswith("\x1bP0;1;0q"))
        screen.flush()
        self.assertEqual(screen._shown, screen.images)
        screen.clear()
        screen.put(2, 2, "flat view")
        screen.flush()
        self.assertEqual(screen._shown, [])

    def test_front_fill_preserves_gaps_and_follows_the_waterfall(self):
        for cell_px in (None, (8, 16)):
            with self.subTest(cell_px=cell_px):
                pixels = _Pixels(12, 12, cell_px)
                values = np.array([-10.] * 4 + [np.nan] * 4 + [-10.] * 4)
                _trace(pixels, values, 0, 11, 12, 11, -80, 80, color=theme.TRACE, fill=True)
                if cell_px:
                    levels = pixels.raster.levels
                    self.assertFalse(levels[:, 20:28].any())
                    self.assertEqual(pixels.raster.palette[levels[-4, 8] - 1], theme.WATERFALL[0])
                    self.assertGreater(levels[22, 8], levels[-4, 8])
                else:
                    self.assertIsNone(pixels.rows[10][6])
                    self.assertEqual(pixels.rows[11][2], theme.WATERFALL[0])
                    self.assertIn(pixels.rows[5][2], theme.WATERFALL[1:])

    def test_native_peak_and_guides_move_within_one_axis_cell(self):
        history = Waterfall(1024, depth=1)
        for guide, bins in ((None, (502, 507)), ("cursor_mhz", (499, 509)),
                            ("reference_mhz", (499, 509))):
            with self.subTest(guide=guide):
                frames = []
                for index in bins:
                    screen = self.screen()
                    screen.sixel, screen.cell_px = True, (10, 22)
                    values = np.full(1024, -50.)
                    if guide is None:
                        values[index] = -20
                    options = {guide: index / len(values)} if guide else {}
                    target = draw_isometric(screen, 0, 0, 100, 24, values, history,
                                            -70, 0, 0, 1, now=100, **options)
                    frames.append((screen.cells[target[1]], screen.images[0][4]))
                self.assertEqual(frames[0][0], frames[1][0])
                self.assertTrue(frames[0][1] != frames[1][1], "native plot did not move")

    def test_equal_peak_hold_keeps_the_live_outline(self):
        values = np.full(128, -40.)
        for native in (False, True):
            with self.subTest(native=native):
                frames = []
                for peak in (None, values.copy()):
                    screen = self.screen()
                    screen.sixel, screen.cell_px = native, (10, 22) if native else None
                    draw_isometric(screen, 0, 0, 100, 24, values, Waterfall(128),
                                   -70, 0, 99, 101, peak=peak, now=100)
                    frames.append(screen.images[0][4] if native else screen.cells[1:-2])
                self.assertTrue(frames[0] == frames[1], "held peak covered the live trace")

    def test_text_ridge_at_half_pixel_offset_stays_continuous(self):
        pixels = _Pixels(21, 9)
        _trace(pixels, np.full(20, -35.), .5, 8, 20, 8, -70, 70)
        self.assertTrue(all(ink is not None for ink in pixels.rows[4][1:-1]))

    def test_text_cursor_keeps_the_fill_beside_its_stem(self):
        screen = self.screen()
        pixels = _Pixels(2, 3)
        pixels.line(0, 0, 0, 2, theme.CURSOR, priority=True)
        pixels.line(1, 0, 1, 2, theme.WATERFALL[10])
        pixels.draw(screen, 0, 0)
        self.assertEqual(screen.cells[0][0][:3], ("▌", theme.CURSOR, theme.WATERFALL[10]))

    def test_native_ridges_keep_a_pixel_gap_and_two_close_peaks(self):
        # A 100-pixel span with two maxima six pixels apart in one cell.
        values = np.full(100, -65.)
        values[[31, 37]] = -5
        values[65] = np.inf
        for options in (dict(color=theme.TRACE, fill=True), dict(fade=.7)):
            with self.subTest(options=options):
                pixels = _Pixels(20, 12, (10, 22))
                _trace(pixels, values, 0, 11, 20, 10, -70, 70, **options)
                ink = pixels.raster.levels
                self.assertTrue(ink[:30, 31].any() and ink[:30, 37].any())
                self.assertFalse(ink[:30, 34].any())
                self.assertFalse(ink[:, 65].any())
                self.assertTrue(ink[:, 64].any() and ink[:, 66].any())

    def test_native_history_faces_follow_level_and_dim_with_depth_in_every_theme(self):
        self.addCleanup(theme.apply, theme.current)
        for name in theme.NAMES:
            with self.subTest(theme=name):
                theme.apply(name)
                faces = []
                for fade in (.95, .7, .42):
                    pixels = _Pixels(12, 12, (10, 22))
                    _trace(pixels, [0.] * 12, 0, 11, 12, 10, -70, 70, fade=fade)
                    raster = pixels.raster
                    self.assertLessEqual(len(raster.palette), 255)
                    hot, cool = (raster.palette[raster.levels[y, 20] - 1] for y in (16, 77))
                    self.assertGreater(sum(hot), sum(cool))
                    faces.append(sum(hot))
                self.assertGreater(faces[0], faces[1])
                self.assertGreater(faces[1], faces[2])

    def test_cursor_strip_shows_every_row_gaps_and_newest_tied_peak_before_clipping(self):
        history = Waterfall(1024, depth=65)
        values = np.full(1024, -70.)
        for i in range(-3, 64):
            row = values.copy()
            row[512] = {-1: 0., 1: -3., 12: np.nan, 13: np.inf, 30: -3., 31: -8.}.get(i, -70.)
            row[513] = -1.  # adjacent in the same character column
            history.push(row, timestamp=100 + i * .2)
        for native in (False, True):
            screen = self.screen(124, 27)
            screen.sixel, screen.cell_px = native, (10, 22)
            draw_isometric(screen, 1, 3, 122, 18, values, history, -70, -10, 99, 101,
                           cursor_mhz=100, now=113)
            caption = screen.dump_text().splitlines()[3]
            start = caption.index("cursor ") + len("cursor ")
            strip = screen.cells[3][start:start + 64]
            self.assertEqual("".join(cell[0] for cell in strip),
                             "▁█" + "▁" * 10 + "··" + "▁" * 16 + "██" + "▁" * 32)
            self.assertEqual([i for i, cell in enumerate(strip) if cell[1] == theme.CURSOR], [30])
            self.assertIn("64 rows → 9 ridges", caption)
        for cursor, width in ((98, 124), (100, 80)):
            screen = self.screen(width, 24)
            draw_isometric(screen, 1, 1, width - 2, 19, values, history, -70, 0, 99, 101,
                           cursor_mhz=cursor, now=113)
            self.assertNotIn("cursor", screen.dump_text())

    def test_refused_sixel_repositions_guides_at_text_resolution(self):
        history = self.history()
        values = history.row_at(0)
        frames = []
        with patch.object(graphics.Raster, "draw", return_value=False):
            for native in (False, True):
                screen = self.screen()
                screen.sixel, screen.cell_px = native, (10, 22)
                draw_isometric(screen, 0, 0, 100, 24, values, history, -70, 0, 99, 101,
                               cursor_mhz=100.012, reference_mhz=101, peak=values + 5, now=110)
                frames.append(screen.cells)
        self.assertEqual(*frames)

    def test_history_ring_follows_the_newest_maximum_in_the_cursor_bin(self):
        history = Waterfall(1024)
        for level in (-30, -40, -30, np.nan):
            row = np.full(1024, -65.)
            row[512] = level
            row[513] = -5  # A stronger neighbour shares the plotted column.
            history.push(row, timestamp=100)
        with patch.object(_Pixels, "cursor_point", autospec=True) as point:
            draw_isometric(self.screen(), 0, 0, 100, 24, row, history, -70, 0, 99, 101,
                           cursor_mhz=100, now=110)
        # The front is missing. Only the ring at the second of four ridges
        # remains, halfway along the 16-cell (32 subcolumn) depth axis.
        self.assertEqual(point.call_count, 1)
        self.assertTrue(point.call_args.kwargs["ring"])
        self.assertEqual(point.call_args.args[1][0], 42 * 2 + 16)

    def test_native_lines_connect_between_samples_without_bridging_missing_bins(self):
        pixels = _Pixels(12, 12, (10, 22))
        _trace(pixels, [-60, -50, -40, -30, np.nan, np.nan, np.nan,
                        np.nan, -40, -30, -20, -10], 0, 11, 12, 9, -70, 70)
        levels = pixels.raster.levels
        # Every native pixel column between finite samples has ink; a missing
        # run retains empty columns even with antialiased, round line ends.
        self.assertTrue(levels[:, 3:17].any(axis=0).all())
        self.assertFalse(levels[:, 20:39].any())
        self.assertTrue(levels[:, 43:57].any(axis=0).all())

    def test_native_history_batches_preserve_exact_image_and_fallback_cells(self):
        def individual_lines(raster, segments, width=1.5):
            for segment in segments:
                raster.line(*segment, width=width)

        history = self.history()
        values = history.row_at(0).copy()
        values[20:27] = np.nan
        values[70:80] = np.inf
        for rect, cell_px in (((2, 2, 90, 19), (10, 22)),
                              ((-4, 1, 38, 7), (8, 16))):
            with self.subTest(rect=rect, cell_px=cell_px):
                expected, actual = self.screen(), self.screen()
                for screen in (expected, actual):
                    screen.sixel, screen.cell_px = True, cell_px
                args = (*rect, values, history, -70, 0, 99, 101)
                with patch.object(graphics.Raster, "lines", individual_lines):
                    draw_isometric(expected, *args, peak=values + 10, now=110)
                draw_isometric(actual, *args, peak=values + 10, now=110)
                self.assertEqual(actual.cells, expected.cells)
                self.assertEqual(actual.images, expected.images)

    def test_sixel_without_cell_size_keeps_solid_fallback(self):
        screen = self.screen()
        screen.sixel = True
        history = self.history()
        draw_isometric(screen, 0, 0, 100, 24, history.row_at(0), history,
                       -70, 0, 99, 101, now=110)
        self.assertEqual(screen.images, [])
        self.assertTrue(set(screen.dump_text()) & {graphics.sextant(mask) for mask in range(1, 64)})

    def test_compact_history_keeps_transients_between_visible_ridges(self):
        history = Waterfall(32)
        for step in range(64):
            history.push(np.full(32, np.nan), timestamp=100 + step * .2)
        for native in (False, True):
            with self.subTest(native=native):
                empty = self.screen(40, 12)
                empty.sixel, empty.cell_px = native, (8, 16) if native else None
                draw_isometric(empty, 1, 1, 38, 7, np.full(32, np.nan), history,
                               -70, 0, 99, 101, now=120)
                for age in (1, 17, 31, 48, 62):
                    with self.subTest(age=age):
                        history.row_at(age)[12] = 0
                        # Invalid bins in neighbouring acquisitions must not
                        # swallow the one valid observation when rows merge.
                        history.row_at(age - 1)[12] = np.inf
                        rows, times = history.rows.copy(), history.times.copy()
                        screen = self.screen(40, 12)
                        screen.sixel, screen.cell_px = native, (8, 16) if native else None
                        draw_isometric(screen, 1, 1, 38, 7, np.full(32, np.nan), history,
                                       -70, 0, 99, 101, now=120)
                        self.assertIn("history 7.4-20.0s ago", screen.dump_text())
                        actual = screen.images if native else screen.cells
                        baseline = empty.images if native else empty.cells
                        self.assertTrue(actual != baseline, "acquired transient disappeared")
                        np.testing.assert_equal(history.rows, rows)
                        np.testing.assert_equal(history.times, times)
                        history.row_at(age)[12] = np.nan
                        history.row_at(age - 1)[12] = np.nan

    def test_sixel_refused_at_scrolling_row_preserves_fallback_and_hidden_labels(self):
        screens = []
        for cell_px in (None, (10, 22)):
            screen = self.screen(6, 4)
            screen.put(1, 1, "label")
            pixels = _Pixels(12, 9, cell_px)
            pixels.line(0, 0, 11, 8, theme.PINK)
            _trace(pixels, [-55, -65, np.nan, np.nan, -20, -50], 0, 8, 12, 7, -70, 70)
            pixels.dot(3, 7, theme.CURSOR, priority=True)
            pixels.draw(screen, 0, 1, hidden={(col, 0) for col in range(1, 6)})
            self.assertEqual(screen.images, [])
            self.assertIn("label", screen.dump_text())
            screens.append(screen)
        self.assertEqual(screens[0].cells, screens[1].cells)

    def test_single_bin_occludes_native_history_but_missing_bins_leave_it_visible(self):
        pixels = _Pixels(12, 12, (8, 16))
        pixels.raster.levels[:] = 1
        _trace(pixels, [np.nan, np.nan, -20, np.nan, np.nan, np.nan],
               0, 11, 6, 9, -70, 70)
        self.assertFalse(pixels.raster.levels[40:55, 8:12].any())
        self.assertTrue(pixels.raster.levels[40:55, 16:20].all())

    def test_fractional_auto_range_labels_do_not_overwrite_the_db_axis_or_trace(self):
        history = Waterfall(32)
        integer, fractional = self.screen(), self.screen()
        draw_isometric(integer, 0, 0, 100, 24, np.full(32, -50), history,
                       -70, -20, 99, 101, now=100)
        draw_isometric(fractional, 0, 0, 100, 24, np.full(32, -50.234567), history,
                       -70.234567, -20.234567, 99, 101, now=100)
        self.assertEqual(fractional.dump_text(), integer.dump_text())
        self.assertIn(" -20", fractional.dump_text())
        self.assertIn(" -70", fractional.dump_text())

    def test_cursor_and_candidate_labels_stay_on_the_front_axis(self):
        for frequency, symbol in ((98, "◀"), (99, "▲"), (101, "▲"), (102, "▶")):
            with self.subTest(frequency=frequency):
                screen = self.screen()
                target = draw_isometric(screen, 1, 1, 90, 20, np.full(128, -50), Waterfall(128),
                                        -70, 0, 99, 101, cursor_mhz=frequency,
                                        markers=[("LoRa/ELRS?", 100, theme.ORANGE)], now=100)
                self.assertIn(symbol, screen.dump_text().splitlines()[target[1]])
                self.assertIn("LoRa/ELRS?", screen.dump_text().splitlines()[target[1]])

    def test_time_axis_labels_each_depth_line_with_its_own_rows_age(self):
        history = self.history()
        screen = self.screen()
        target = draw_isometric(screen, 2, 2, 90, 19, history.row_at(0), history,
                                -70, 0, 99, 101, now=110)
        lines = screen.dump_text().splitlines()
        plot_end = target[0] + target[2]
        # Nine ridge groups of twenty rows end at rows 2, 4, 6, 8, 11, 13, 15,
        # 17 and 20. The three depth lines at 19 rows take the groups nearest
        # thirds of the history, so each names the oldest row of the ridge
        # drawn on it: rows 5, 12 and 19.
        positions = {}
        for text in ("now", "7.2s", "8.6s", "10s"):
            rows = [(row, line.index(text)) for row, line in enumerate(lines) if text in line]
            self.assertEqual(len(rows), 1, text)
            positions[text] = rows[0]
            self.assertGreater(rows[0][1], plot_end, text)
            # Every label has its tick: the axis line or a stub ends beside it.
            self.assertNotEqual(lines[rows[0][0]][rows[0][1] - 1], " ", text)
        self.assertEqual(positions["now"][0], target[1])
        self.assertGreater(positions["now"][0], positions["7.2s"][0])
        self.assertGreater(positions["7.2s"][0], positions["8.6s"][0])
        self.assertGreater(positions["8.6s"][0], positions["10s"][0])
        self.assertEqual(self._stubs(history, 20), 3)
        # A single row is one ridge: only the back line gets a stub and its age.
        single = Waterfall(128)
        single.push(np.full(128, -50.0), timestamp=100)
        screen = self.screen()
        draw_isometric(screen, 2, 2, 90, 19, single.row_at(0), single, -70, 0, 99, 101, now=104)
        self.assertEqual(screen.dump_text().count("4.0s"), 2)  # caption and the back line
        self.assertIn("now", screen.dump_text())
        self.assertEqual(self._stubs(single, 1), 1)
        # An invalid span has no front axis, so there is no "now" and no
        # age label counts back from it; the caption alone reports the age.
        screen = self.screen()
        draw_isometric(screen, 2, 2, 90, 19, single.row_at(0), single, -70, 0, 100, 100, now=104)
        self.assertNotIn("now", screen.dump_text())
        self.assertEqual(screen.dump_text().count("4.0s"), 1)
        # Without history the ground plane keeps its depth lines but names no age.
        screen = self.screen()
        draw_isometric(screen, 2, 2, 90, 19, np.full(128, -50.0), Waterfall(128),
                       -70, 0, 99, 101, now=104)
        self.assertIn("history: waiting", screen.dump_text())
        self.assertNotRegex(screen.dump_text(), r"\d\.\ds")

    def _stubs(self, history, count):
        """Count the tick stubs drawn past the plot edge for a 90x19 plot."""
        calls = []
        original = _Pixels.line

        def record(pixels, x0, y0, x1, y1, color, priority=False):
            calls.append((x0, y0, x1, y1))
            original(pixels, x0, y0, x1, y1, color, priority)

        with patch.object(_Pixels, "line", record):
            draw_isometric(self.screen(), 2, 2, 90, 19, history.row_at(0), history,
                           -70, 0, 99, 101, now=110)
        self.assertEqual(min(history.count, 64), count)
        # Stubs are the horizontal lines starting at the plot's right edge,
        # pixel 136 for its 63 columns, or past it along the receding edge.
        return sum(1 for x0, y0, x1, y1 in calls if y0 == y1 and x1 > x0 >= 136)

    def test_tick_stubs_run_unbroken_from_the_plot_edge_to_their_labels(self):
        # The ridge on a stub's line used to occlude the stub's first pixel
        # and a fractional start skipped pixels, so a tick could be a lone
        # dot with a blank column before its label.
        for count, w, h in ((3, 60, 12), (20, 90, 19), (1, 59, 6), (64, 140, 40)):
            with self.subTest(count=count, w=w, h=h):
                history = Waterfall(128)
                for step in range(count):
                    history.push(np.full(128, -50.0), timestamp=100 + step * 0.2)
                lines, snapshot = [], []
                original_line, original_draw = _Pixels.line, _Pixels.draw

                def line(pixels, x0, y0, x1, y1, color, priority=False):
                    lines.append((x0, y0, x1, y1))
                    original_line(pixels, x0, y0, x1, y1, color, priority)

                def draw(pixels, scr, x, y, hidden=()):
                    snapshot.append([row[:] for row in pixels.rows])
                    original_draw(pixels, scr, x, y, hidden)

                screen = self.screen(w + 2, h + 2)
                with patch.object(_Pixels, "line", line), patch.object(_Pixels, "draw", draw):
                    target = draw_isometric(screen, 1, 1, w, h, history.row_at(0), history,
                                            -70, 0, 99, 101, cursor_mhz=101, now=110)
                right = (target[0] - 1 + target[2] - 1) * 2
                stubs = [stub for stub in lines if stub[1] == stub[3] and stub[2] > stub[0] >= right]
                text = screen.dump_text()
                labels = re.findall(r"\d+\.?\d*s", text.split("\n", 2)[2])
                self.assertEqual(len(stubs), len(labels))
                self.assertTrue(stubs)
                rows = snapshot[0]
                for x0, y0, x1, _ in stubs:
                    row = round(y0)
                    for xx in range(round(x0), round(x1) + 1):
                        self.assertEqual(rows[row][xx], theme.GRID, (x0, x1, xx))
                    # The label starts in the cell after the stub's last pixel.
                    cell = screen.cells[2 + row // 3][1 + (round(x1) + 1) // 2]
                    self.assertTrue(cell[0].isdigit(), cell)

    def test_age_text_is_compact_at_every_scale(self):
        ages = (0, 4.84, 9.96, 12.4, 90, 99.4, 99.6, 100, 180, 597, 5969, 5990, 7200, 35820, 360000)
        self.assertEqual([age_text(value) for value in ages],
                         ["0.0s", "4.8s", "10s", "12s", "90s", "99s", "1.7m", "1.7m", "3.0m",
                          "10m", "99m", "1.7h", "2.0h", "10h", "100h"])
        # Four columns hold any age the time axis margin can meet.
        self.assertTrue(all(len(age_text(value)) <= 4 for value in range(0, 360000, 7)))

    def test_plot_width_never_shrinks_as_the_terminal_widens(self):
        history = self.history()
        widths = []
        for w in range(24, 140):
            screen = self.screen(w, 24)
            target = draw_isometric(screen, 0, 0, w, 24, history.row_at(0), history,
                                    -70, 0, 99, 101, now=110)
            widths.append(target[2])
            self.assertEqual("now" in screen.dump_text(), w >= 59, w)
        self.assertEqual(widths, sorted(widths))

    def test_annotation_priority_follows_the_latest_ink(self):
        pixels = _Pixels(4, 4)
        pixels.dot(1, 1, theme.CURSOR, priority=True)
        pixels.line(0, 2, 3, 2, theme.CURSOR, priority=True)
        self.assertEqual(pixels.priority, {(1, 1), (0, 2), (1, 2), (2, 2), (3, 2)})
        pixels.dot(1, 1, theme.PINK)
        pixels.clear_under(0, 1, 3, 1, 3)
        self.assertEqual(pixels.priority, set())

    @staticmethod
    def _cursor_ink(cell):
        """A drawn pixel cell in a shade of the cursor colour, not an axis glyph."""
        red, green, blue = cell[1]
        return cell[0] not in "▲◀▶" and blue == 0 and red > green > 0

    def test_cursor_drops_to_its_level_and_slices_back_through_history(self):
        # _cursor_ink recognises shades of the neon theme's pure yellow cursor.
        theme.apply("neon")
        self.addCleanup(theme.apply, theme.DEFAULT)
        # Shift 16, 72 columns: the cursor column is 42. A quiet -50 dB trace
        # sits on row 18 with three drop-line rows beneath it and its back
        # ridge on row 9; a loud -5 dB trace in white and cyan shades sits on
        # row 11 with its back ridge on row 2, where the brighter ridge ink
        # must not hide the cursor's slice in the glyph fallback.
        for level, trace_row, back_row in ((-50.0, 18, 9), (-5.0, 11, 2)):
            with self.subTest(level=level):
                history = Waterfall(128)
                for step in range(20):
                    history.push(np.full(128, level), timestamp=100 + step * 0.2)
                values = np.full(128, level)
                with_cursor, without = self.screen(), self.screen()
                draw_isometric(with_cursor, 0, 0, 100, 24, values, history, -70, 0, 99, 101,
                               cursor_mhz=100, now=110)
                draw_isometric(without, 0, 0, 100, 24, values, history, -70, 0, 99, 101, now=110)
                for row in range(trace_row + 1, 22):
                    self.assertEqual(with_cursor.cells[row][42][1], theme.CURSOR, row)
                self.assertTrue(self._cursor_ink(with_cursor.cells[back_row][58]))
                self.assertFalse(any(self._cursor_ink(cell) for row in without.cells for cell in row))
        history = Waterfall(128)
        for step in range(20):
            history.push(np.full(128, -50.0), timestamp=100 + step * 0.2)
        values = np.full(128, -50.0)
        # Missing bins break the slice instead of inventing a level.
        values[64] = np.nan
        broken = self.screen()
        draw_isometric(broken, 0, 0, 100, 24, values, history, -70, 0, 99, 101,
                       cursor_mhz=100, now=110)
        self.assertNotEqual(broken.cells[20][42][1], theme.CURSOR)
        self.assertTrue(self._cursor_ink(broken.cells[9][58]))
        # Outside the span there is nothing to slice.
        outside = self.screen()
        draw_isometric(outside, 0, 0, 100, 24, values, history, -70, 0, 99, 101,
                       cursor_mhz=98, now=110)
        self.assertFalse(any(self._cursor_ink(cell) for row in outside.cells for cell in row))
        self.assertIn("◀", outside.dump_text())
        # Native terminals get the cursor colour as an exact palette entry.
        self.assertIn(theme.CURSOR, _Pixels(12, 12, (10, 22)).raster.palette)

    def test_detected_signal_marks_keep_clear_of_the_cursor_and_labels(self):
        screen = self.screen()
        target = draw_isometric(screen, 1, 1, 90, 20, np.full(128, -50), Waterfall(128),
                                -70, 0, 99, 101, cursor_mhz=100,
                                markers=[("LoRa/ELRS?", 100.5, theme.ORANGE)],
                                marks=[100, 100.5, 99.3, 102], now=100)
        axis = screen.dump_text().splitlines()[target[1]]
        self.assertEqual(axis.count("◆"), 1)
        x, _, columns = target[:3]
        self.assertEqual(axis.index("◆"), x + round((99.3 - 99) / 2 * (columns - 1)))
        self.assertEqual(axis.index("▲"), x + round((100 - 99) / 2 * (columns - 1)))
        self.assertIn("LoRa/ELRS?", axis)
        self.assertEqual(screen.cells[target[1]][axis.index("◆")][1], theme.ORANGE)

    def test_adjacent_delta_marker_keeps_its_axis_cell_and_native_colour(self):
        self.addCleanup(theme.apply, theme.current)
        for name in theme.NAMES:
            with self.subTest(theme=name):
                theme.apply(name)
                screen = self.screen()
                screen.sixel, screen.cell_px = True, (8, 16)
                # The 90-column view has 63 front columns, one MHz apart here.
                target = draw_isometric(screen, 1, 1, 90, 20, np.full(128, -50), Waterfall(128),
                                        -70, 0, 99, 161, cursor_mhz=130, reference_mhz=131)
                axis = screen.dump_text().splitlines()[target[1]]
                self.assertEqual(axis[target[0] + 31:target[0] + 33], "▲△")
                self.assertIn(theme.REFERENCE, _Pixels(12, 12, screen.cell_px).raster.palette)

    def test_mid_db_label_appears_only_when_rows_allow(self):
        tall, short = self.screen(), self.screen(38, 6)
        draw_isometric(tall, 0, 0, 100, 24, np.full(32, -50), Waterfall(32), -70, -20, 99, 101, now=100)
        draw_isometric(short, 0, 0, 38, 6, np.full(32, -50), Waterfall(32), -70, -20, 99, 101, now=100)
        self.assertIn(" -45", tall.dump_text())
        self.assertNotIn(" -45", short.dump_text())
        rows = [row for row, line in enumerate(tall.dump_text().splitlines())
                if line.startswith(" -20") or line.startswith(" -45") or line.startswith(" -70")]
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows, sorted(rows))

    def test_cursor_history_reports_the_strongest_finite_level_and_its_age(self):
        history = Waterfall(32)
        for step, level in enumerate((-10, np.nan, np.inf, -20, -40)):
            row = np.full(32, -65.0)
            row[16] = level
            history.push(row, timestamp=100 + step)
        # Newest first: -40 now, -20 a second earlier, then invalid rows, then -10.
        self.assertEqual(cursor_history(history, 0.5, now=110), (-10.0, 10.0))
        self.assertEqual(cursor_history(history, 0.5, now=110, rows=1), (-40.0, 6.0))
        self.assertEqual(cursor_history(history, 0.5, now=110, rows=2), (-20.0, 7.0))
        self.assertEqual(cursor_history(history, 0.5, now=110, rows=4), (-20.0, 7.0))
        self.assertEqual(cursor_history(history, 0.0, now=110), (-65.0, 6.0))
        self.assertIsNone(cursor_history(Waterfall(32), 0.5, now=110))
        self.assertIsNone(cursor_history(history, 1.5, now=110))
        self.assertIsNone(cursor_history(history, np.nan, now=110))
        blank = Waterfall(32)
        blank.push(np.full(32, np.nan), timestamp=100)
        self.assertIsNone(cursor_history(blank, 0.5, now=110))


if __name__ == "__main__":
    unittest.main()
