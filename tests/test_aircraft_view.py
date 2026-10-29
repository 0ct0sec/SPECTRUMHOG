# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft table layouts use the available terminal width."""
import time
import unittest
from unittest.mock import patch

from hog import aircraft_view
from hog.aircraft import Snapshot
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class AircraftTableTests(unittest.TestCase):
    def test_layout_changes_when_complete_columns_fit(self):
        row = {"hex": "~ABC123", "flight": "TEST1234", "alt_baro": 33000,
               "gs": 412.8, "track": 270, "baro_rate": -1234,
               "squawk": "1200", "_age": 59.9, "lat": -89.12345, "lon": -179.12345}
        for width, motion, position in ((63, False, False), (64, True, False),
                                        (86, True, False), (87, True, True)):
            with self.subTest(width=width):
                header = aircraft_view.table_header(width)
                line = aircraft_view.table_row(row, width)
                self.assertLessEqual(len(header), width)
                self.assertEqual(len(line), len(header))
                self.assertEqual("GS kt" in header, motion)
                self.assertEqual("412.8" in line, motion)
                self.assertEqual("LON deg" in header, position)
                self.assertEqual("-179.12345" in line, position)

    def test_terminal_padding_preserves_last_visible_column(self):
        for width, expected in ((70, ("GS kt", "412.8", "AGE s", "59.0")),
                                (94, ("LAT deg", "LON deg", "-89.12345", "-179.12345"))):
            with self.subTest(width=width):
                app = App(lambda: None, headless=True, size=(width, 20))
                self.addCleanup(app.scr.out.close)
                app.state.profile = AIOV2_PROFILE
                configure_start(app.state, "fm", "ADSB")
                app.state.connected = True
                now = time.monotonic()
                app.state.aircraft_snapshot = Snapshot(
                    ({"hex": "ABC123", "seen": 59, "gs": 412.8,
                      "lat": -89.12345, "lon": -179.12345, "seen_pos": 0},),
                    1, now, now, time.time())
                with patch("hog.aircraft_view.time.monotonic", return_value=now):
                    app.draw()
                screen = app.scr.dump_text()
                for value in expected:
                    self.assertIn(value, screen)


if __name__ == "__main__":
    unittest.main()
