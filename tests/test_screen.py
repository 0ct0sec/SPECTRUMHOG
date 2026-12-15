# SPDX-License-Identifier: GPL-3.0-or-later
"""Terminal output must agree with the cell buffer and the fixed xterm palette."""
import io
from itertools import chain, product
import unittest

from hog.screen import Screen, rgb256


class ScreenTests(unittest.TestCase):
    def test_cube_gray_and_midpoint_ties_match_exhaustive_search(self):
        palette = list(product((0, 95, 135, 175, 215, 255), repeat=3))
        palette.extend((v, v, v) for v in range(8, 239, 10))
        cube_edges = product((0, 47, 48, 115, 116, 235, 255), repeat=3)
        gray_edges = ((v,) * 3 for v in range(13, 238, 10))
        for rgb in chain(cube_edges, gray_edges):
            r, g, b = rgb
            distances = [(r - x)**2 + (g - y)**2 + (b - z)**2 for x, y, z in palette]
            self.assertEqual(rgb256(rgb), 16 + distances.index(min(distances)), rgb)

    def test_sparse_changes_after_identical_redraw_and_invalidation(self):
        out = io.StringIO()
        screen = Screen(out=out)
        screen.resize((7, 3))
        for draw in range(2):
            screen.clear()
            screen.fill(-2, -1, 5, 3, "a")
            screen.fill(5, 1, 10, 4, "b")
            screen.fill(-5, 0, 2, 1, "x")
            screen.fill(4, 1, -3, 1, "x")
            self.assertEqual(screen.dump_text(), "aaa\naaa  bb\n     bb")
            screen.flush()
            if draw == 0:
                full = out.getvalue()
                out.seek(0)
                out.truncate()
        self.assertEqual(out.getvalue(), "")
        screen.cell(1, 1, "X")
        screen.flush()
        self.assertTrue(out.getvalue().startswith("\x1b[2;2H"))
        self.assertTrue(out.getvalue().endswith("X"))
        screen.cell(1, 1, "a")
        screen.invalidate()
        out.seek(0)
        out.truncate()
        screen.flush()
        self.assertEqual(out.getvalue(), full)
