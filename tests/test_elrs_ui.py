# SPDX-License-Identifier: GPL-3.0-or-later
"""The ELRS panel reports evidence and only opens a link on explicit input."""
import unittest
from unittest.mock import Mock, patch

from hog import actions, elrs_view
from hog.app import App
from hog.elrs import ElrsLink
from hog.engine import configure_start
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE


class ElrsPanelTests(unittest.TestCase):
    def app(self, profile=C5_PROFILE, size=(80, 24)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, "WIFI" if profile.key == "ac1200" else "PANO")
        link = Mock(spec=ElrsLink)
        link.snapshot.return_value = ElrsLink().snapshot()
        link.bind.return_value = False
        app.elrs_link = link
        return app, link

    def test_all_receivers_offer_setup_without_starting_a_worker(self):
        from hog.mediatek import PROFILE
        for profile in (C5_PROFILE, AIOV2_PROFILE, AC1200_PROFILE, PROFILE):
            with self.subTest(profile=profile.key):
                app, link = self.app(profile)
                with patch("threading.Thread.start", side_effect=AssertionError("worker started")):
                    app.handle_key("F8")
                    app.draw()
                    app.panel.refresh()
                self.assertEqual(app.overlay_kind, "elrs")
                self.assertIn("NO TRANSMITTER CONFIGURED", app.scr.dump_text())
                self.assertIn("Auto takeoff / land: unavailable", app.scr.dump_text())
                link.connect.assert_not_called()
                link.bind.assert_not_called()
                self.assertTrue(app.engine.cmds.empty())

    def test_connect_bind_and_disconnect_are_panel_local_and_deliberate(self):
        app, link = self.app()
        app.handle_key("b")
        link.bind.assert_not_called()
        app.engine.cmds.queue.clear()
        app.handle_key("F8")
        for key in ("a", "t", "l", "SPACE", "ENTER"):
            app.handle_key(key)
        link.connect.assert_not_called()
        link.bind.assert_not_called()
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("c")
        link.connect.assert_called_once_with()
        app.handle_key("b")
        link.bind.assert_called_once_with()
        self.assertIn("Bind not queued", app.toast)
        link.bind.return_value = True
        app.handle_key("b")
        self.assertIn("pairing is not confirmed", app.toast)
        app.handle_key("d")
        link.close.assert_called_once_with()

    def test_help_and_panel_exit_keep_the_connection_without_rebinding(self):
        app, link = self.app()
        app.handle_key("F8")
        original = app.panel
        app.handle_key("?")
        self.assertEqual(app.overlay_kind, "help")
        for key in ("c", "b", "d"):
            app.handle_key(key)
        app.handle_key("ESC")
        self.assertIs(app.panel, original)
        app.handle_key("ESC")
        self.assertIsNone(app.panel)
        link.connect.assert_not_called()
        link.bind.assert_not_called()
        link.close.assert_not_called()

    def test_application_shutdown_closes_link_even_when_panel_is_closed(self):
        app, link = self.app()
        with patch.object(app.engine, "start"), patch.object(app.engine, "join"):
            app.run(frames=1)
        link.close.assert_called_once_with()
        link.connect.assert_not_called()

    def test_telemetry_age_is_per_field_and_never_confirms_pairing(self):
        app, link = self.app()
        snapshot = ElrsLink("/dev/test-bridge").snapshot()
        snapshot.update(status="connected", frames_rx=4, frames_tx=20,
                        link_fresh=True, flight_fresh=True, bind_requested=True,
                        telemetry={
                            "battery_voltage_v": {"value": 4.1, "age_s": 4.2, "stale": True, "source": "flight"},
                            "uplink_lq_pct": {"value": 99, "age_s": .1, "stale": False, "source": "link"},
                            "tx_power_mw": {"value": None, "age_s": .1, "stale": False, "source": "link"},
                            "flight_mode": {"value": "ANGLE\x1b[2J\n", "age_s": .2, "stale": False, "source": "flight"},
                        })
        link.snapshot.return_value = snapshot
        app.handle_key("F8")
        text = "\n".join(app.overlay.lines)
        self.assertIn("4.10 V [STALE 4.2s]", text)
        self.assertIn("99 % [0.1s]", text)
        self.assertIn("Current: not received", text)
        self.assertIn("TX power: unknown [0.1s]", text)
        self.assertIn("pairing is not confirmed", text)
        self.assertNotIn("\x1b", text)
        self.assertLess(text.index("Battery:"), text.index("BENCH OUTPUT ONLY"))

    def test_small_layout_wraps_and_scrolls_to_controls(self):
        app, _ = self.app(size=(40, 12))
        app.handle_key("F8")
        app.draw()
        self.assertTrue(all(len(line) <= 32 for line in app.overlay.lines))
        text = app.scr.dump_text()
        self.assertIn("NO TRANSMITTER CONFIGURED", text)
        self.assertIn("Auto takeoff / land: unavailable", text)
        for hint in ("c connect", "d stop", "b bind", "Esc"):
            self.assertIn(hint, app.overlay.footer)
        app.handle_key("END")
        app.draw()
        self.assertIn("GPS:", app.scr.dump_text())
        app.handle_key("HOME")
        app.draw()
        self.assertIn("NO TRANSMITTER CONFIGURED", app.scr.dump_text())

    def test_setup_is_in_session_and_has_no_flight_actions(self):
        app, _ = self.app()
        session = dict(app._feature_groups())["Session"]
        self.assertIn("F8", [item.key for item in session])
        app.handle_key("F8")
        eligible = actions.eligible_actions(actions.snapshot(app, owner="elrs"))
        controls = {item.identity for item in eligible}
        self.assertTrue({"elrs.connect", "elrs.bind", "elrs.disconnect"} <= controls)
        self.assertFalse(any("arm" in name or "takeoff" in name or "land" in name for name in controls))


if __name__ == "__main__":
    unittest.main()
