# SPDX-License-Identifier: GPL-3.0-or-later
"""Companion Wi-Fi controls preserve AIO acquisition and painted selection."""
import time
import unittest
from unittest.mock import Mock, call, patch

from hog import actions, helptext
from hog.app import App
from hog.engine import configure_start
from hog.key_reference import markdown
from hog.radios import AIOV2_PROFILE


AP1 = ("aa:bb:cc:dd:ee:01", 2412, -30, 20, "Two GHz")
AP2 = ("aa:bb:cc:dd:ee:02", 5955, -40, 0, "Six GHz")


class DualRadioUITests(unittest.TestCase):
    def app(self, mode="LIVE", size=(80, 24)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = AIOV2_PROFILE
        configure_start(s, "fm", mode)
        s.connected = s.wifi_connected = s.wifi_enabled = True
        s.device = "AIO v2 RTL-SDR"
        s.wifi_device = "AC1200 on wlan1"
        s.wifi_caps = frozenset({"SURVEYCHAN"})
        s.wifi_status = {"interface": "wlan1", "driver": "mt7921u", "usb_id": "0e8d:7961", "bands": "2.4/5/6 GHz", "channels": 64}
        s.aps = [AP1, AP2]
        s.survey_time = time.time() - 15
        app.engine = Mock()
        app._aircraft_audio.cancel = Mock(return_value=True)
        return app

    def test_scan_key_never_requests_an_aio_mode_change_or_cancels_audio(self):
        for mode in AIOV2_PROFILE.modes:
            with self.subTest(mode=mode):
                app = self.app(mode)
                original = (app.state.mode, app.state.centre_mhz)
                app.handle_key("U")
                app.engine.post.assert_called_once_with("wifi_scan")
                app._aircraft_audio.cancel.assert_not_called()
                self.assertEqual((app.state.mode, app.state.centre_mhz), original)
                self.assertIsNone(app._mode_request)

    def test_settings_and_selected_network_scan_use_companion_commands(self):
        for mode in AIOV2_PROFILE.modes:
            with self.subTest(mode=mode):
                app = self.app(mode)
                original = (app.state.mode, app.state.centre_mhz)
                app.handle_key("W")
                app.handle_key("DOWN")
                app.handle_key("ENTER")
                app.engine.post.assert_called_once_with("wifi_select", 5955)
                self.assertEqual((app.state.mode, app.state.centre_mhz), original)
                app.engine.reset_mock()
                app.handle_key("W")
                app.handle_key("S")
                self.assertEqual(app.overlay_kind, "survey")
                app.handle_key("b")
                app.handle_key("ENTER")
                self.assertEqual(app.engine.post.call_args_list, [call("survey_control", "b"), call("wifi_scan")])
                app._aircraft_audio.cancel.assert_not_called()
                self.assertEqual((app.state.mode, app.state.centre_mhz), original)

    def test_aircraft_statistics_shortcut_is_preserved(self):
        app = self.app("ADSB")
        self.assertEqual(actions.resolve(actions.snapshot(app), "S").identity, "aircraft.stats")
        shown = [item.identity for _, items in app._feature_groups() for item in items]
        self.assertNotIn("survey.settings", shown)
        self.assertIn("survey.networks", shown)
        app.handle_key("S")
        self.assertEqual(app.overlay_kind, "aircraft_stats")

    def test_completed_scan_refreshes_only_when_painted_and_preserves_identity(self):
        app = self.app()
        app.handle_key("W")
        app.handle_key("DOWN")
        app.draw()
        self.assertEqual(app.panel.selected_item, AP2)
        app.state.aps = [AP2, AP1]
        app.state.survey_time += 1
        app.panel.refresh()  # Navigation refresh must not change unseen row identities.
        self.assertEqual(app.panel.items, (AP1, AP2))
        app.draw()
        self.assertEqual(app.panel.items, (AP2, AP1))
        self.assertEqual(app.panel.selected_item, AP2)
        app.handle_key("ENTER")
        app.engine.post.assert_called_once_with("wifi_select", 5955)

    def test_enter_before_next_paint_uses_last_visible_network(self):
        app = self.app()
        app.handle_key("W")
        app.draw()
        app.state.aps = [AP2]
        app.state.survey_time += 1
        app.handle_key("ENTER")
        app.engine.post.assert_called_once_with("wifi_select", 2412)

    def test_network_panel_rescan_and_empty_result_keep_primary_mode(self):
        app = self.app("FM")
        app.handle_key("W")
        app.handle_key("U")
        app.engine.post.assert_called_once_with("wifi_scan")
        app.state.aps = []
        app.state.survey_time += 1
        app.draw()
        self.assertFalse(app.panel.view.selectable)
        self.assertIn("No networks observed", app.scr.dump_text())
        self.assertEqual(app.state.mode, "FM")

    def test_scan_failure_age_and_status_remain_visible_at_compact_sizes(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size=size)
                app.state.survey_time = 1700000000
                app.state.wifi_error = "adapter unavailable"
                with patch("hog.app.time.time", return_value=1700000060):
                    app.draw()
                    self.assertIn("Wi-Fi error", app.scr.dump_text())
                    app.handle_key("W")
                    app.draw()
                    self.assertIn("error", app.scr.dump_text())
                    self.assertIn("60s", app.panel.view.title)
                    app.handle_key("S")
                    lines = "\n".join(app._survey_lines())
                    self.assertIn("adapter unavailable", lines)
                    self.assertIn("60s old", lines)
                self.assertEqual(app.state.error, "")

    def test_both_diagnostics_are_requested_and_rendered(self):
        app = self.app(size=(124, 27))
        app.handle_key("i")
        self.assertEqual(app.engine.post.call_args_list, [call("radio_status"), call("wifi_status")])
        text = "\n".join(app._radio_lines())
        self.assertIn("AIO v2", text)
        self.assertIn("AC1200 companion", text)
        self.assertIn("wlan1", text)
        app.engine.reset_mock()
        app.handle_key("r")
        self.assertEqual(app.engine.post.call_args_list, [call("radio_status"), call("wifi_status")])

    def test_reference_and_contexts_have_unique_bindings_and_both_radios(self):
        text = markdown("aiov2-wifi")
        self.assertIn("AIO v2 + AC1200", text)
        self.assertIn("Scan with AC1200", text)
        self.assertIn("Scan selected channel", text)
        for _, context in helptext.reference_contexts(AIOV2_PROFILE, wifi_enabled=True):
            for action in actions.eligible_actions(context):
                for key in action.keys:
                    self.assertIs(actions.resolve(context, key), action)
        main = actions.Snapshot(AIOV2_PROFILE, mode="ADSB", wifi_enabled=True)
        notes = helptext.plain(helptext.context_lines(main))
        self.assertIn("AIO v2 and AC1200 run independently", notes)
        self.assertIn("W then S", notes)

    def test_survey_startup_flag_does_not_duplicate_worker_initial_scan(self):
        app = self.app()
        with patch("hog.app.time.sleep"):
            app.run(frames=1, survey=True)
        app.engine.start.assert_called_once_with()
        app.engine.post.assert_called_once_with("quit")

    def test_no_companion_preserves_existing_aio_controls(self):
        app = self.app()
        app.state.wifi_enabled = False
        app.handle_key("U")
        app.engine.post.assert_not_called()
        app.handle_key("W")
        self.assertIsNone(app.panel)
        self.assertIn("unavailable", app.toast)


if __name__ == "__main__":
    unittest.main()
