# SPDX-License-Identifier: GPL-3.0-or-later
"""Native solid lines, transparent clipping, and safe terminal placement."""
import io
import unittest
from unittest.mock import patch

import numpy as np

from hog import graphics, sixel, theme
from hog.screen import Screen


class RasterTests(unittest.TestCase):
    def canvas(self, width=40, height=30):
        return graphics.Raster(width, height, graphics.shades((theme.LIME, theme.PINK)))

    def screen(self, width=20, height=10):
        screen = Screen(out=io.StringIO())
        self.addCleanup(screen.out.close)
        screen.resize((width, height))
        return screen

    def test_palette_is_deduplicated_and_keeps_full_inks(self):
        palette = graphics.shades((theme.LIME, theme.PINK, theme.LIME))
        self.assertEqual(len(palette), len(set(palette)))
        self.assertIn(theme.LIME, palette)
        self.assertIn(theme.PINK, palette)
        self.assertEqual(palette[0], tuple(round(bg + (ink - bg) / 4)
                                          for bg, ink in zip(theme.BG, theme.LIME)))
        with self.assertRaises(ValueError):
            graphics.Raster(1, 1, [(0, 0, 0)] * 256)
        with self.assertRaises(ValueError):
            graphics.Raster(1, 1, [])

    def test_half_coverage_follows_background_and_palette_across_frames(self):
        palette = [(100, 0, 0), (150, 0, 0), (200, 0, 0)]

        def half_pixel(background, colors):
            with patch.object(theme, "BG", background):
                frame = graphics.Raster(1, 1, colors)
                frame.dot(0, .5, (200, 0, 0), width=1)
                return int(frame.levels[0, 0])

        self.assertEqual(half_pixel((0, 0, 0), palette), 1)
        self.assertEqual(half_pixel((0, 0, 0), palette), 1)
        self.assertEqual(half_pixel((100, 0, 0), palette), 2)
        self.assertEqual(half_pixel((100, 0, 0), palette[1:]), 1)

    def test_clipped_lines_are_continuous_and_have_antialiased_edges(self):
        for endpoints in ((-10000.25, 3.5, 10000.25, 26.5),
                          (2.5, -10000.25, 37.5, 10000.25),
                          (-10000.5, -10000.5, 10000.5, 10000.5)):
            with self.subTest(endpoints=endpoints):
                raster = self.canvas()
                raster.line(*endpoints, theme.LIME)
                ys, xs = np.nonzero(raster.levels)
                pixels = set(zip(xs, ys))
                self.assertTrue(pixels)
                reached = {next(iter(pixels))}
                todo = list(reached)
                while todo:
                    x, y = todo.pop()
                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            neighbor = x + dx, y + dy
                            if neighbor in pixels and neighbor not in reached:
                                reached.add(neighbor)
                                todo.append(neighbor)
                self.assertEqual(reached, pixels)
                inks = {raster.palette[int(level) - 1] for level in np.unique(raster.levels) if level}
                self.assertTrue(inks <= set(graphics.shades((theme.LIME,))))
        raster = self.canvas()
        raster.line(2.5, 10.5, 30.5, 10.5, theme.LIME)
        inks = {raster.palette[int(level) - 1] for level in np.unique(raster.levels) if level}
        self.assertIn(theme.LIME, inks)
        self.assertGreater(len(inks), 1)
        raster = self.canvas()
        raster.line(-1000, -1000, -100, -100, theme.LIME)
        self.assertFalse(raster.levels.any())

    def test_joined_lines_keep_full_coverage_at_the_join(self):
        whole, joined = self.canvas(), self.canvas()
        whole.line(2.5, 10.5, 30.5, 10.5, theme.LIME)
        joined.line(2.5, 10.5, 16.5, 10.5, theme.LIME)
        joined.line(16.5, 10.5, 30.5, 10.5, theme.LIME)
        np.testing.assert_array_equal(joined.levels, whole.levels)

    def test_batched_lines_match_ordered_strokes_across_colors_and_clipping(self):
        rng = np.random.default_rng(912)
        for palette in (graphics.shades((theme.LIME, theme.PINK)),
                        ((0, 0, 0), theme.LIME)):
            for width in (.25, 1.5, 4):
                with self.subTest(palette=palette, width=width):
                    expected = graphics.Raster(40, 30, palette)
                    actual = graphics.Raster(40, 30, palette)
                    segments = []
                    point = (-4.5, 8.5)
                    for index in range(75):
                        next_point = tuple(rng.uniform((-10, -10), (50, 40)))
                        # Dots, connected caps, crossings and different colors
                        # exercise coverage preservation and painting order.
                        if index % 9 == 0:
                            next_point = point
                        color = theme.LIME if index % 3 else theme.PINK
                        segments.append((*point, *next_point, color))
                        point = next_point
                    for segment in segments:
                        expected.line(*segment, width=width)
                    actual.lines(segments, width=width)
                    np.testing.assert_array_equal(actual.levels, expected.levels)

    def test_batched_lines_bound_large_rectangles_and_skip_invalid_strokes(self):
        segments = [(0, 0, 599, 499, theme.LIME),
                    (599, 0, 0, 499, theme.PINK),
                    (10, 20, 15, 20, theme.LIME),
                    (-1e30, -1e30, -1e20, -1e20, theme.PINK)]
        for tail in ([], [(np.nan, 0, 5, 10, theme.PINK)]):
            expected, actual = self.canvas(600, 500), self.canvas(600, 500)
            for segment in segments + tail:
                expected.line(*segment)
            actual.lines(segments + tail)
            np.testing.assert_array_equal(actual.levels, expected.levels)
        before = actual.levels.copy()
        actual.lines([])
        for width in (0, -1, np.nan, np.inf):
            actual.lines(segments, width=width)
        np.testing.assert_array_equal(actual.levels, before)

    def test_single_ink_batches_match_individual_lines_at_joins_and_crossings(self):
        for palette in (graphics.shades((theme.TRACE, theme.PEAK)), (theme.TRACE, theme.PEAK)):
            with self.subTest(palette=palette):
                actual = graphics.Raster(80, 48, palette)
                expected = graphics.Raster(80, 48, palette)
                segments = [(x % 79, 10.1, x % 79 + 1, 38.6, theme.TRACE) for x in range(150)]
                for raster in (actual, expected):
                    raster.line(0, 25, 80, 21, theme.PEAK)
                for segment in segments:
                    expected.line(*segment)
                actual.lines(segments)
                np.testing.assert_array_equal(actual.levels, expected.levels)

    def test_many_strokes_at_one_pixel_keep_their_order_across_batches(self):
        actual, expected = self.canvas(), self.canvas()
        segments = [(8, 8, 9 + i % 4, 8, theme.LIME if i % 3 else theme.PINK) for i in range(305)]
        for segment in segments:
            expected.line(*segment)
        actual.lines(segments)
        np.testing.assert_array_equal(actual.levels, expected.levels)

    def test_steep_ridges_split_at_the_pixel_budget_without_changing_joins(self):
        actual, expected = self.canvas(300, 128), self.canvas(300, 128)
        segments = [(i, 1, i + 1, 126, theme.PINK if i % 2 else theme.LIME) for i in range(256)]
        for segment in segments:
            expected.line(*segment)
        with patch.object(actual, "line", side_effect=AssertionError("lost batching")):
            actual.lines(segments)
        np.testing.assert_array_equal(actual.levels, expected.levels)

    def test_dot_and_clear_clip_without_wrapping_negative_slices(self):
        raster = self.canvas()
        raster.dot(.5, .5, theme.PINK)
        self.assertEqual(raster.palette[int(raster.levels[0, 0]) - 1], theme.PINK)
        raster.levels[:] = 1
        raster.clear(-10, -10, 3, 4)
        self.assertFalse(raster.levels[:4, :3].any())
        self.assertTrue(raster.levels[4:, :].all())
        self.assertTrue(raster.levels[:, 3:].all())
        before = raster.levels.copy()
        raster.clear(-10, -10, -1, -1)
        np.testing.assert_array_equal(raster.levels, before)

    def test_draw_crops_offscreen_cells_hides_text_and_keeps_source(self):
        raster = self.canvas(24, 28)
        raster.levels[:] = 1
        before = raster.levels.copy()
        screen = self.screen(10, 8)
        captured = []
        encode = sixel.encode

        def record(levels, palette):
            captured.append(levels.copy())
            return encode(levels, palette)

        with patch("hog.graphics.sixel.encode", side_effect=record):
            self.assertTrue(raster.draw(screen, -1, -1, (4, 7), hidden={(2, 2)}))
        self.assertEqual(len(screen.images), 1)
        self.assertEqual(screen.images[0][:4], (0, 0, 5, 3))
        self.assertTrue(screen.images[0][4].startswith("\x1bP0;1;0q"))
        self.assertEqual(captured[0].shape, (24, 20))
        self.assertFalse(captured[0][7:14, 4:8].any())
        self.assertTrue(captured[0][:7].all())
        self.assertFalse(captured[0][21:].any())
        np.testing.assert_array_equal(raster.levels, before)

    def test_empty_hidden_and_offscreen_images_succeed_without_registration(self):
        screen = self.screen()
        raster = self.canvas(8, 14)
        self.assertTrue(raster.draw(screen, 0, 0, (4, 7)))
        raster.levels[:] = 1
        self.assertTrue(raster.draw(screen, 0, 0, (4, 7), hidden={(0, 0), (0, 1), (1, 0), (1, 1)}))
        self.assertTrue(raster.draw(screen, 100, 100, (4, 7)))
        self.assertEqual(screen.images, [])

    def test_trimmed_image_accounts_for_sixel_band_spill_and_refuses_scroll(self):
        screen = self.screen(10, 6)
        raster = self.canvas(4, 14)
        raster.levels[13, 1] = 1
        self.assertFalse(raster.draw(screen, 0, 3, (4, 7)))
        self.assertEqual(screen.images, [])
        self.assertTrue(raster.draw(screen, 0, 2, (4, 7)))
        self.assertEqual(screen.images[0][:4], (0, 3, 1, 1))
        self.assertIn('"1;1;4;12', screen.images[0][4])
        # Cropping to the painted cell starts a new sixel band alignment.
        self.assertNotIn('"1;1;4;18', screen.images[0][4])

    def test_popup_masks_only_covered_cells_and_closing_restores_the_chart(self):
        screen = self.screen(12, 9)
        raster = self.canvas(24, 28)
        raster.levels[:] = 1
        captured = []
        encode = sixel.encode

        def record(levels, palette):
            captured.append(levels.copy())
            return encode(levels, palette)

        with patch("hog.graphics.sixel.encode", side_effect=record):
            raster.draw(screen, 1, 1, (4, 7))
            original = screen.images[0]
            screen.flush()
            screen.out.seek(0)
            screen.out.truncate(0)
            screen.fill(3, 2, 2, 1, " ", bg=theme.OVERLAY_BG)
            screen.put(3, 2, "hi")
            screen.shadow(5, 3, 1, 1)
            screen.flush()
            self.assertEqual(len(screen._shown), 1)
            self.assertEqual(screen._shown[0][:4], original[:4])
            self.assertNotEqual(screen._shown[0][4], original[4])
            masked = captured[-1]
            self.assertFalse(masked[7:14, 8:16].any())
            self.assertFalse(masked[14:21, 16:20].any())
            self.assertTrue(masked[:7].all())
            self.assertTrue(masked[21:28].all())
            output = screen.out.getvalue()
            self.assertIn("hi", output)
            # The old footprint is repainted before the masked graphic.
            self.assertIn("\x1b[2;2H", output)
            self.assertTrue(output.endswith(screen._shown[0][4]))
            count = len(captured)
            screen.out.seek(0)
            screen.out.truncate(0)
            screen.flush()
            self.assertEqual(screen.out.getvalue(), "")
            self.assertEqual(len(captured), count)

            screen.clear()
            raster.draw(screen, 1, 1, (4, 7))
            screen.flush()
            self.assertEqual(screen._shown[0][4], original[4])
            screen.fill(1, 1, 6, 4, " ", bg=theme.OVERLAY_BG)
            screen.flush()
            self.assertEqual(screen._shown, [])
        self.assertTrue(raster.levels.all())

    def test_solid_sextants_cover_all_masks_without_braille(self):
        glyphs = [graphics.sextant(mask) for mask in range(64)]
        self.assertEqual(len(set(glyphs)), 64)
        self.assertEqual((glyphs[0], glyphs[21], glyphs[42], glyphs[63]), (" ", "▌", "▐", "█"))
        self.assertFalse(any(0x2800 <= ord(ch) <= 0x28ff for ch in glyphs))


if __name__ == "__main__":
    unittest.main()
