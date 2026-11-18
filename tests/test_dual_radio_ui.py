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

    def test_scanning_from_the_list_never_requests_an_aio_mode_change_or_cancels_audio(self):
        for mode in AIOV2_PROFILE.modes:
            with self.subTest(mode=mode):
                app = self.app(mode)
                original = (app.state.mode, app.state.centre_mhz)
                app.handle_key("U")                 # the companion has no key of its own in the view
                app.engine.post.assert_not_called()
                app.handle_key("W")
                app.handle_key("r")
                app.engine.post.assert_called_once_with("wifi_scan")
                self.assertEqual(app.overlay_kind, "aps")       # the list stays to show the result
                app._aircraft_audio.cancel.assert_not_called()
                self.assertEqual((app.state.mode, app.state.centre_mhz), original)
                self.assertIsNone(app._mode_request)

    def test_the_view_names_one_wifi_key_and_the_list_has_every_wifi_control(self):
        for mode in AIOV2_PROFILE.modes:
            with self.subTest(mode=mode):
                app = self.app(mode, size=(160, 30))
                app.draw()
                bar = app.scr.dump_text().splitlines()[-1]
                self.assertIn("W wifi", bar)
                for stray in ("U scan", "S settings", "S scope", "W list"):
                    self.assertNotIn(stray, bar)
                context = actions.snapshot(app)
                wifi = sorted(action.identity for action in actions.eligible_actions(context)
                              if action.group == "Wi-Fi" and action.visible(context))
                self.assertEqual(wifi, ["survey.networks"])
        app = self.app()
        app.handle_key("W")
        app.draw()
        self.assertEqual(app.overlay.footer, "Enter details  t this ch  r rescan  S scope  Esc close")
        app.state.survey_channel = 1
        app.draw()
        self.assertEqual(app.overlay.footer, "Enter details  t all ch  r rescan  S scope  Esc close")

    def test_settings_and_selected_network_scan_use_companion_commands(self):
        for mode in AIOV2_PROFILE.modes:
            with self.subTest(mode=mode):
                app = self.app(mode)
                original = (app.state.mode, app.state.centre_mhz)
                app.handle_key("W")
                app.handle_key("DOWN")
                app.handle_key("t")
                app.engine.post.assert_called_once_with("wifi_select", 5955)
                self.assertIn("5955 MHz", app.toast)
                self.assertEqual(app.overlay_kind, "aps")
                self.assertEqual((app.state.mode, app.state.centre_mhz), original)
                app.engine.reset_mock()
                app.state.survey_band, app.state.survey_channel = 6, 1     # as the worker leaves it
                app.handle_key("t")
                app.engine.post.assert_called_once_with("wifi_select", 0)  # t again: the whole scope
                app.state.survey_band, app.state.survey_channel = 0, 0
                app.engine.reset_mock()
                app.handle_key("S")
                self.assertEqual(app.overlay_kind, "survey")
                self.assertEqual(app.overlay.title, "WI-FI SCAN SCOPE")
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
        app.handle_key("t")
        app.engine.post.assert_called_once_with("wifi_select", 5955)

    def test_enter_opens_the_network_details_and_esc_returns_to_the_list(self):
        app = self.app()
        app.state.wifi_details = {(AP2[0], AP2[1]): {"security": "WPA3", "standards": ("ax",), "source": "scan"}}
        app.handle_key("W")
        app.handle_key("DOWN")
        networks = app.panel
        app.handle_key("ENTER")
        self.assertEqual((app.panel.kind, app.panel.parent), ("details", networks))
        app.engine.post.assert_not_called()                 # looking at a network orders nothing
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("NETWORK", text)
        self.assertIn(AP2[0], text)
        self.assertIn("WPA3", text)
        app.handle_key("ESC")
        self.assertIs(app.panel, networks)
        self.assertFalse(networks.closed)
        self.assertEqual(networks.selected_item, AP2)       # the same row is still highlighted
        app.handle_key("ENTER")
        app.handle_key("ENTER")                             # Enter closes the details too
        self.assertIs(app.panel, networks)
        app.handle_key("ESC")
        self.assertIsNone(app.panel)

    def test_enter_before_next_paint_uses_last_visible_network(self):
        app = self.app()
        app.handle_key("W")
        app.draw()
        app.state.aps = [AP2]
        app.state.survey_time += 1
        app.handle_key("t")
        app.engine.post.assert_called_once_with("wifi_select", 2412)
        app.handle_key("ENTER")                             # and the details are that network's
        app.draw()
        self.assertIn("%s on %d MHz is no longer listed." % AP1[:2], app.scr.dump_text())

    def test_network_panel_rescan_and_empty_result_keep_primary_mode(self):
        app = self.app("FM")
        app.handle_key("W")
        app.handle_key("r")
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
        self.assertIn("| aps | `r` | Scan again | Run another AC1200 scan", text)
        self.assertIn("| aps | `t` | Scan this channel only |", text)
        self.assertIn("| aps | `ENTER` | Network details |", text)
        self.assertNotIn("`U`", text)
        for _, context in helptext.reference_contexts(AIOV2_PROFILE, wifi_enabled=True):
            for action in actions.eligible_actions(context):
                for key in action.keys:
                    self.assertIs(actions.resolve(context, key), action)
        main = actions.Snapshot(AIOV2_PROFILE, mode="ADSB", wifi_enabled=True)
        notes = helptext.plain(helptext.context_lines(main))
        self.assertIn("AIO v2 and AC1200 run independently", notes)
        self.assertIn("everything Wi-Fi is done there", notes)
        self.assertIn("S changes the scan scope", notes)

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
