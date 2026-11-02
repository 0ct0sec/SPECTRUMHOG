# SPDX-License-Identifier: GPL-3.0-or-later
"""Host power and local time in the terminal header, including compact views."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from hog import power, theme
from hog.app import App
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class PowerHeaderTests(unittest.TestCase):
    def app(self, width=124, battery=None):
        app = App(lambda: None, headless=True, size=(width, 27))
        self.addCleanup(app.scr.out.close)
        app.state.mode = "LIVE"
        app._battery = Mock()
        app._battery.snapshot.return_value = battery or power.BatteryStatus(
            capacity=45, watts=5.2, status="Discharging", present=True)
        return app

    def header(self, app, clock="07:42"):
        with patch("hog.app.time.strftime", return_value=clock):
            app.draw()
        return "".join(cell[0] for cell in app.scr.cells[0])

    def assert_colour(self, app, text, colour):
        row = "".join(cell[0] for cell in app.scr.cells[0])
        start = row.index(text)
        self.assertTrue(all(cell[1] == colour for cell in app.scr.cells[0][start:start + len(text)]))

    def test_wide_header_shows_battery_draw_and_local_time_in_separate_colours(self):
        for width in (80, 124):
            with self.subTest(width=width):
                app = self.app(width)
                row = self.header(app)
                for text, colour in (("2437 MHz", theme.VALUE), ("BAT 45% 5.2W", theme.LIME),
                                     ("07:42", theme.CYAN)):
                    self.assertIn(text, row)
                    self.assert_colour(app, text, colour)
                self.assertTrue(row.endswith("07:42 "))

    def test_charge_idle_full_and_low_battery_states_are_distinguishable(self):
        for capacity, status, text, colour in (
            (45, "Charging", "BAT 45% CHG 2.7W", theme.CYAN),
            (100, "Full", "BAT 100% FULL 2.7W", theme.LIME),
            (45, "Not charging", "BAT 45% IDLE 2.7W", theme.LIME),
            (20, "Discharging", "BAT 20% 2.7W", theme.WARN),
            (10, "Discharging", "BAT 10% 2.7W", theme.PINK),
            (5, "Charging", "BAT 5% CHG 2.7W", theme.CYAN),
        ):
            with self.subTest(status=status, capacity=capacity):
                app = self.app(battery=power.BatteryStatus(capacity, 2.7, status, True))
                self.assertIn(text, self.header(app))
                self.assert_colour(app, text, colour)

    def test_unavailable_readings_never_look_like_zero_measurements(self):
        for battery, text, colour in (
            (power.BatteryStatus(), "BAT --", theme.DIM),
            (power.BatteryStatus(present=True), "BAT --% ? --W", theme.DIM),
            (power.BatteryStatus(45, None, "Discharging", True), "BAT 45% --W", theme.LIME),
            (power.BatteryStatus(45, 2.7, "Unknown", True), "BAT 45% ? 2.7W", theme.DIM),
        ):
            with self.subTest(battery=battery):
                app = self.app(battery=battery)
                row = self.header(app)
                self.assertIn(text, row)
                self.assert_colour(app, text, colour)
                self.assertIn("07:42", row)
                self.assertNotIn("0.0W", row)
                self.assertNotIn("BAT 0%", row)

    def test_resizing_preserves_frequency_shortcuts_and_active_workflow(self):
        for profile, mode, centre, workflow in (
            (C5_PROFILE, "LIVE", 2437, "Spectrum"),
            (AIOV2_PROFILE, "LIVE", 98.123456, "Spectrum"),
            (AIOV2_PROFILE, "ADSB", 1090, "Aircraft"),
        ):
            app = self.app(battery=power.BatteryStatus(100, 12.3, "Charging", True))
            app.state.profile = profile
            app.state.band, app.state.mode = profile.default_band, mode
            app.state.centre_mhz = centre
            for width in (124, 80, 60, 40, 124):
                with self.subTest(profile=profile.key, mode=mode, width=width):
                    app.scr.resize((width, 27))
                    row = self.header(app)
                    self.assertEqual(len(row), width)
                    for text in ("/ Menu", "h Help", "q Quit", "%s MHz" % centre):
                        self.assertIn(text, row)
                    if width >= 60:
                        start = row.index(workflow)
                        self.assertTrue(all(cell[2] == theme.SELECT_BG
                                            for cell in app.scr.cells[0][start:start + len(workflow)]))
                    if width >= 80:
                        self.assertIn("BAT 100% CHG", row)
                        self.assertIn("07:42", row)
                    if width == 124:
                        self.assertIn("12.3W", row)
                    if width == 40:
                        self.assertNotIn("BAT", row)

    def test_header_readings_survive_panels_and_frequency_entry(self):
        app = self.app(80)
        app.open_overlay("help")
        for editing, hint in ((False, "Esc Back"), (True, "Esc Cancel")):
            with self.subTest(editing=editing):
                if editing:
                    app.tune_entry = "98.5"
                row = self.header(app)
                for text in (hint, "F10 Quit", "2437 MHz", "BAT 45% 5.2W", "07:42"):
                    self.assertIn(text, row)
                self.assertNotIn("h Help", row)
                self.assertNotIn("q Quit", row)

    def test_clock_keeps_advancing_while_paused_and_battery_refreshes_every_five_seconds(self):
        with tempfile.TemporaryDirectory() as directory:
            battery = Path(directory) / "axp20x-battery"
            battery.mkdir()
            for name, value in (("type", "Battery"), ("capacity", "10"),
                                ("status", "Discharging"), ("power_now", "5200000")):
                (battery / name).write_text(value + "\n")
            app = self.app()
            app._battery = power.BatteryMonitor(directory)
            app.state.paused, app.state.connected = True, False
            now = [100.0]
            with patch("hog.power.time.monotonic", side_effect=lambda: now[0]):
                self.assertIn("BAT 10% 5.2W", self.header(app, "07:42"))
                (battery / "capacity").write_text("22\n")
                (battery / "status").write_text("Charging\n")
                (battery / "power_now").write_text("6100000\n")
                now[0] = 101.0
                row = self.header(app, "07:43")
                self.assertIn("BAT 10% 5.2W", row)
                self.assertIn("07:43", row)
                self.assertNotIn("07:42", row)
                now[0] = 105.0
                row = self.header(app, "07:44")
                self.assertIn("BAT 22% CHG 6.1W", row)
                self.assertIn("07:44", row)
                self.assert_colour(app, "BAT 22% CHG 6.1W", theme.CYAN)


if __name__ == "__main__":
    unittest.main()
