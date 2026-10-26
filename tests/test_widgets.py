# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Widget clipping and frequency-axis boundaries."""
import io
import unittest

import numpy as np

from hog import theme
from hog.screen import Screen
from hog.widgets import Overlay, Waterfall, draw_spectrum


class WidgetTests(unittest.TestCase):
    def screen(self, width=100, height=20):
        scr = Screen(out=io.StringIO())
        scr.resize((width, height))
        return scr

    def test_negative_text_budget_writes_nothing(self):
        scr = self.screen()
        scr.put(5, 2, "visible", maxw=-1)
        self.assertEqual(scr.dump_text().strip(), "")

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
