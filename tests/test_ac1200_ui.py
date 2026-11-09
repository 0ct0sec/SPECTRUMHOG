# SPDX-License-Identifier: GPL-3.0-or-later
"""The scan adapter presents observations without exposing I/Q controls."""
import time
import unittest
from unittest.mock import Mock, patch

from hog import actions, helptext
from hog.app import App
from hog.engine import configure_start
from hog.key_reference import markdown
from hog.radios import AC1200_PROFILE


class AC1200UITests(unittest.TestCase):
    def app(self, size=(80, 24)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AC1200_PROFILE
        configure_start(app.state, "2.4", "WIFI")
        app.state.connected = True
        app.state.device = "HackerGadgets AC1200 on wlan1"
        app.state.fw = "mt7921u"
        app.state.radio_caps = frozenset({"WIFI_SCAN", "SURVEYCHAN", "HOGSTAT"})
        return app

    def test_frames_show_scan_age_rssi_and_frequency_without_a_spectrum(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                app.state.aps = [("aa:bb:cc:dd:ee:01", 5955, -52, 80, "Six gigahertz")]
                app.state.survey_time = time.time() - 15
                app.state.survey_scope = "6 GHz, channel 1"
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("AC1200", text)
                self.assertIn("5955", text)
                self.assertIn("-52", text)
                self.assertIn("Six gigahertz", text)
                self.assertIn("dBm", text)
                self.assertNotIn("MS/s", text)
                self.assertNotIn("AGC", text)
                self.assertNotIn("waiting for a spectrum", text)
                self.assertIsNone(app._plot)

    def test_legacy_shortcuts_cannot_queue_receiver_operations(self):
        app = self.app()
        for key in ("1", "2", "3", "4", "6", "7", "ENTER", "TAB", "f", "g", "G", "a",
                    "b", "r", "n", "v", "t", "c", "s", "o", "d", "V", "LEFT", "RIGHT", "SPACE"):
            with self.subTest(key=key):
                app.handle_key(key)
                self.assertTrue(app.engine.cmds.empty())
                self.assertIsNone(app.panel)
                self.assertIsNone(app.tune_entry)

    def test_feature_menu_and_reference_contain_only_supported_workflows(self):
        app = self.app()
        groups = actions.feature_groups(app.state)
        self.assertEqual([name for name, _ in groups], ["Wi-Fi", "Receiver", "Session"])
        context = actions.Snapshot(AC1200_PROFILE, mode="WIFI")
        self.assertFalse(context.spectrum)
        text = markdown("ac1200")
        self.assertIn("Scan selected channel", text)
        self.assertIn("`5`", text)
        self.assertNotIn("Capture I/Q", text)
        self.assertNotIn("Live spectrum", text)
        self.assertNotIn("Toggle LED", text)
        for _, context in helptext.reference_contexts(AC1200_PROFILE):
            for action in actions.eligible_actions(context):
                for key in action.keys:
                    self.assertIs(actions.resolve(context, key), action)

    def test_settings_support_six_ghz_and_describe_requested_dwell(self):
        app = self.app()
        app.state.survey_band = 6
        app.state.survey_channel = 5
        app.handle_key("S")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("6 GHz", text)
        self.assertIn("requested", text)
        app.handle_key("ENTER")
        self.assertIsNone(app.panel)
        app.engine._drain_cmds()
        self.assertEqual(app.state.mode, "WIFI")

    def test_network_selection_retains_frequency_and_never_enters_live(self):
        app = self.app()
        app.state.aps = [("aa:bb:cc:dd:ee:01", 2412, -30, 20, "Two"),
                         ("aa:bb:cc:dd:ee:02", 5955, -52, 80, "Six")]
        app.handle_key("W")
        app.handle_key("DOWN")
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("wifi_select", (5955,)))
        self.assertEqual(app.state.mode, "WIFI")
        self.assertIsNone(app.panel)

    def test_diagnostics_render_native_interface_fields(self):
        app = self.app()
        app.state.radio_status = {"interface": "wlan1", "phy": "phy3", "driver": "mt7921u",
                                  "usb_id": "0e8d:7961", "bands": "2.4/5/6 GHz", "channels": 67}
        app.state.radio_status_time = time.time()
        app.handle_key("i")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("wlan1", text)
        self.assertIn("0e8d:7961", text)
        self.assertNotIn("heap", text)
        self.assertNotIn("LED:", text)

    def test_failed_scan_keeps_prior_observations_and_explicit_error(self):
        app = self.app()
        app.state.aps = [("aa:bb:cc:dd:ee:01", 5180, -45, 80, "Saved network")]
        app.state.survey_time = time.time() - 60
        app.state.error = "adapter unavailable"
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("Scan failed:", text)
        self.assertIn("Saved network", text)
        app.state.survey_running = True
        app.draw()
        self.assertIn("SCANNING", app.scr.dump_text())

    def test_completed_empty_scan_is_distinct_from_no_scan(self):
        app = self.app()
        app.state.survey_time = time.time()
        app.handle_key("W")
        app.draw()
        self.assertIn("No networks observed", app.scr.dump_text())
        self.assertNotIn("no survey yet", app.scr.dump_text())

    def test_every_supported_panel_draws_and_closes_at_compact_sizes(self):
        for size in ((40, 12), (60, 18), (124, 27)):
            for key in ("S", "W", "i", "h", "/", "l"):
                with self.subTest(size=size, key=key):
                    app = self.app(size)
                    app.handle_key(key)
                    self.assertIsNotNone(app.panel)
                    app.draw()
                    app.handle_key("PGDN")
                    app.draw()
                    app.handle_key("ESC")
                    self.assertIsNone(app.panel)
                    app.draw()
                    self.assertEqual(app.state.mode, "WIFI")

    def test_survey_flag_does_not_queue_a_second_startup_scan(self):
        app = self.app()
        app.engine = Mock()
        with patch("hog.app.time.sleep"):
            app.run(frames=1, survey=True)
        app.engine.start.assert_called_once_with()
        app.engine.post.assert_called_once_with("quit")

    def test_saved_scan_age_remains_visible_when_scanning_or_failed(self):
        for size in ((40, 12), (124, 27)):
            for running in (False, True):
                with self.subTest(size=size, running=running):
                    app = self.app(size)
                    app.state.survey_time = 1700000000
                    app.state.error = "adapter unavailable"
                    app.state.survey_running = running
                    with patch("hog.app.time.time", return_value=1700000060):
                        app.draw()
                    self.assertIn("Saved scan 60s ago", app.scr.dump_text())

    def test_unknown_advertised_width_stays_unknown_in_network_panel(self):
        app = self.app()
        app.state.aps = [("aa:bb:cc:dd:ee:01", 2412, -30, 0, "Width unknown")]
        app.handle_key("W")
        app.draw()
        self.assertIn("  --  Width unknown", app.scr.dump_text())


if __name__ == "__main__":
    unittest.main()
