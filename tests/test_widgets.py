# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Widget clipping and frequency-axis boundaries."""
import io
import unittest

import numpy as np

from hog import theme
from hog.screen import Screen
from hog.widgets import Overlay, draw_spectrum


class WidgetTests(unittest.TestCase):
    def screen(self, width=100, height=20):
        scr = Screen(out=io.StringIO())
        scr.resize((width, height))
        return scr

    def test_negative_text_budget_writes_nothing(self):
        scr = self.screen()
        scr.put(5, 2, "visible", maxw=-1)
        self.assertEqual(scr.dump_text().strip(), "")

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
