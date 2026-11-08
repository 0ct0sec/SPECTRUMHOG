# SPDX-License-Identifier: GPL-3.0-or-later
"""Panel ownership, frozen row identity and one-time lifecycle effects."""
import unittest
from dataclasses import replace
from unittest.mock import patch

from hog.app import App
from hog.measure import Peak, ChannelPower
from hog.radios import AIOV2_PROFILE


class PanelControllerTests(unittest.TestCase):
    def app(self, aio=False, mode="LIVE"):
        app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(app.scr.out.close)
        if aio:
            app.state.profile = AIOV2_PROFILE
            app.state.band = "fm"
        app.state.mode = mode
        return app

    def commands(self, app):
        result = list(app.engine.cmds.queue)
        while not app.engine.cmds.empty():
            app.engine.cmds.get_nowait()
        return result

    def test_refresh_and_repeat_open_do_not_repeat_opening_command(self):
        for kind, aio, mode, command in (
            ("radio", False, "LIVE", "radio_status"),
            ("vtx", False, "LIVE", "vtx_open"),
            ("airband", True, "ADSB", "aircraft_listen"),
        ):
            with self.subTest(kind=kind):
                app = self.app(aio, mode)
                app.open_overlay(kind)
                self.assertEqual([cmd for cmd, _ in self.commands(app)], [command])
                controller = app.panel
                controller.open()
                controller.refresh()
                app.draw()
                self.assertIs(app.panel, controller)
                self.assertEqual(self.commands(app), [])

    def test_failed_replacement_preserves_original_controller_and_rows(self):
        app = self.app(aio=True)
        app.signals = [Peak(98, -20, .15, 20, -40)]
        app.open_overlay("signals")
        original = app.panel
        for kind in ("survey", "aps", "channels", "vtx", "rds", "airband", "aircraft"):
            with self.subTest(kind=kind):
                app.open_overlay(kind)
                self.assertIs(app.panel, original)
                self.assertFalse(original.closed)
                self.assertEqual(app.panel.items[0].mhz, 98)
        self.assertEqual(self.commands(app), [])

    def test_stream_close_reasons_are_idempotent(self):
        for kind, aio, mode, close in (("vtx", False, "LIVE", "vtx_close"),
                                       ("airband", True, "ADSB", "aircraft_listen")):
            for reason in ("user", "replace", "invalid", "shutdown"):
                with self.subTest(kind=kind, reason=reason):
                    app = self.app(aio, mode)
                    app.open_overlay(kind)
                    self.commands(app)
                    original = app.panel
                    original.close(reason)
                    original.close(reason)
                    expected = [(close, (False,) if kind == "airband" else ())] if reason in ("user", "replace") else []
                    self.assertEqual(self.commands(app), expected)
                    self.assertIsNone(app.panel)

    def test_signal_details_restore_controller_and_frozen_selection(self):
        app = self.app()
        app.signals = [Peak(2412 + i * 5, -20, .2, 20, -40) for i in range(20)]
        app.open_overlay("signals")
        parent = app.panel
        app.handle_key("END")
        app.draw()
        selected, scroll, item = parent.view.selected, parent.view.scroll, parent.selected_item
        app.handle_key("i")
        self.assertIs(app.panel.parent, parent)
        app.signals = [Peak(5180, -40, .2, 10, -50)]
        app.scr.resize((40, 12))
        app.handle_key("ENTER")
        self.assertIs(app.panel, parent)
        self.assertEqual((parent.view.selected, parent.view.scroll), (selected, scroll))
        self.assertIs(parent.selected_item, item)
        app.handle_key("ENTER")
        self.assertEqual(self.commands(app), [("tune", (item.mhz,))])

    def test_details_return_to_frozen_list_after_receiver_mode_changes(self):
        app = self.app()
        app.signals = [Peak(2412, -20, .2, 20, -40)]
        app.open_overlay("signals")
        parent = app.panel
        app.handle_key("i")
        app.state.mode = "BLE"
        app.signals = []
        app.handle_key("ESC")
        self.assertIs(app.panel, parent)
        self.assertEqual(parent.selected_item.mhz, 2412)
        self.assertEqual(self.commands(app), [])

    def test_channels_keep_frozen_identities_with_live_values(self):
        app = self.app()
        initial = [ChannelPower(1, 2412, 20, -30, -20, -60), ChannelPower(6, 2437, 20, -40, -30, -60)]
        app.channels = initial
        app.open_overlay("channels")
        panel = app.panel
        app.handle_key("DOWN")
        app.channels = [replace(initial[1], power_db=-50), ChannelPower(11, 2462, 20, -20, -10, -60),
                        replace(initial[0], power_db=-60)]
        panel.refresh()
        self.assertEqual([item.number for item in panel.items], [1, 6])
        self.assertEqual(panel.selected_item.number, 6)
        self.assertEqual(panel.selected_item.power_db, -50)
        app.handle_key("ENTER")
        self.assertEqual(self.commands(app), [("tune", (2437,))])

    def test_frozen_parent_keeps_mode_independent_evidence_but_not_another_receiver(self):
        app = self.app()
        app.open_overlay("signals")
        self.assertTrue(app.panel.valid())
        app.state.mode = "BLE"
        self.assertTrue(app.panel.valid())
        app.state.mode = "LIVE"
        app.state.profile = AIOV2_PROFILE
        self.assertFalse(app.panel.valid())

    def test_vtx_waits_for_open_ack_then_invalidates_after_engine_exit(self):
        app = self.app()
        app.open_overlay("vtx")
        original = app.panel
        app.draw()
        self.assertIs(app.panel, original)
        app.engine._drain_cmds()
        app.draw()
        self.assertIs(app.panel, original)
        app.state.mode = "LIVE"
        app.draw()
        self.assertIsNone(app.panel)
        self.assertTrue(original.closed)
        self.assertEqual(self.commands(app), [])

    def test_unhandled_modal_keys_never_reach_main_view(self):
        for kind in ("help", "log", "radio", "survey", "capture", "aps", "signals", "channels"):
            with self.subTest(kind=kind):
                app = self.app()
                app.open_overlay(kind)
                self.commands(app)
                original = app.panel
                app.handle_key("4")
                self.assertIs(app.panel, original)
                self.assertEqual(self.commands(app), [])

    def test_reopened_aircraft_statistics_render_within_same_clock_second(self):
        app = self.app(aio=True, mode="ADSB")
        with patch("hog.app.time.monotonic", return_value=100):
            app.open_overlay("aircraft_stats")
            original = list(app.overlay.lines)
            self.assertTrue(original)
            app.handle_key("ESC")
            self.assertIsNone(app.overlay)
            app.open_overlay("aircraft_stats")
            self.assertEqual(app.overlay.lines, original)


if __name__ == "__main__":
    unittest.main()
