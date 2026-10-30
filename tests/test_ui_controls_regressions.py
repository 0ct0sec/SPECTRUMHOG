# SPDX-License-Identifier: GPL-3.0-or-later
"""Input order and hidden-view mouse controls must preserve user intent."""
import unittest
import time
from unittest.mock import patch

from hog.app import App


class UIControlsRegressionTests(unittest.TestCase):
    def app(self):
        app = App(lambda: None, demo=True, size=(100, 32), headless=True)
        self.addCleanup(app.scr.out.close)
        return app

    def run_keys(self, app, keys):
        app.headless = False
        with patch.object(app.engine, "start"), patch.object(app.engine, "join"), \
                patch.object(app, "_setup_tty"), patch.object(app, "_restore_tty"), \
                patch.object(app.scr, "enter"), patch.object(app.scr, "leave"), \
                patch.object(app, "splash"), patch.object(app, "draw"), \
                patch.object(app, "_read_key", side_effect=[*keys, None]):
            app.run(frames=1)
        app.engine.stop_flag = False
        app.engine._drain_cmds()

    def test_click_then_arrow_keeps_both_tuning_actions_in_order(self):
        app = self.app()
        app._plot = (10, 4, 101, 10, 2400, 2500)
        self.run_keys(app, [("mouse", 0, 61, 6, True), "RIGHT"])
        self.assertEqual(app.state.centre_mhz, 2451)

    def test_click_then_band_change_does_not_retune_the_new_band(self):
        app = self.app()
        app._plot = (10, 4, 101, 10, 2400, 2500)
        self.run_keys(app, [("mouse", 0, 61, 6, True), "2"])
        self.assertEqual(app.state.band, "5")
        self.assertEqual(app.state.centre_mhz, 5530)
        self.assertEqual(app.state.band_mhz["2.4"], 2450)

    def test_click_then_wheel_keeps_both_tuning_actions_in_order(self):
        app = self.app()
        app._plot = (10, 4, 101, 10, 2400, 2500)
        self.run_keys(app, [("mouse", 0, 61, 6, True), ("mouse", 64, 61, 6, True)])
        self.assertEqual(app.state.centre_mhz, 2451)

    def test_arrow_then_click_current_frequency_preserves_the_last_input(self):
        app = self.app()
        app._plot = (10, 4, 101, 10, 2400, 2500)
        self.run_keys(app, ["RIGHT", ("mouse", 0, 48, 6, True)])
        self.assertEqual(app.state.centre_mhz, 2437)

    def test_tiny_terminal_ignores_hidden_aircraft_timeline(self):
        app = self.app()
        app.state.mode = "ADSB"
        app._aircraft_timeline = (1, 6, 98, 0.0, 100.0)
        app.scr.resize((25, 8))
        app.draw()
        app._handle_mouse(0, 10, 7, True)
        self.assertIsNone(app._aircraft_replay_at)

    def test_tiny_terminal_ignores_hidden_aircraft_targets(self):
        app = self.app()
        app.state.mode = "ADSB"
        app._aircraft_selected = "abc001"
        app._aircraft_targets = [(9, 5, "abc002")]
        app.scr.resize((25, 8))
        app.draw()
        app._handle_mouse(0, 10, 6, True)
        self.assertEqual(app._aircraft_selected, "abc001")

    def test_frequency_entry_accepts_both_terminal_backspace_encodings(self):
        for backspace in (b"\x08", b"\x7f"):
            with self.subTest(backspace=backspace):
                app = self.app()
                app.handle_key("f")
                app.tune_entry = "2450"
                app._keybuf = backspace
                app.handle_key(app._pop_key(0))
                self.assertEqual(app.tune_entry, "245")

    def test_end_resumes_following_new_log_entries(self):
        app = self.app()
        app.state.log.extend("Log entry %02d" % i for i in range(40))
        app.open_overlay("log")
        app.draw()
        app.handle_key("HOME")
        app.draw()
        self.assertNotIn("Log entry 39", app.scr.dump_text())
        app.handle_key("END")
        app.draw()
        app.state.log.append("New tail entry")
        app.draw()
        self.assertIn("New tail entry", app.scr.dump_text())

    def test_ble_device_identity_and_level_fit_compact_and_wide_screens(self):
        for width in (40, 80, 124):
            with self.subTest(width=width):
                app = self.app()
                app.scr.resize((width, 24))
                app.state.mode = "BLE"
                app.state.ble_devices = {("aa:bb:cc:dd:ee:ff", "public"): {
                    "addr": "aa:bb:cc:dd:ee:ff", "type": "ADV_IND", "rssi": -40.0,
                    "count": 12345, "crc_ok": 99, "vendor": "Acme", "name": "Headphones",
                    "last": time.time(),
                }}
                app.draw()
                row = app.scr.dump_text().splitlines()[4]
                self.assertIn("aa:bb:cc:dd:ee:ff", row)
                self.assertIn("-40.0", row)
                self.assertIn("Headphones", row)
                if width >= 80:
                    self.assertIn("12345", row)
                if width == 124:
                    self.assertIn("ADV_IND", row)
                    self.assertIn("Acme", row)
                    self.assertIn("99", row)
                    self.assertIn("█", row)


if __name__ == "__main__":
    unittest.main()
