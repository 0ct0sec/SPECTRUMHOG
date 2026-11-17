# SPDX-License-Identifier: GPL-3.0-or-later
"""Workspace clicks belong to a painted table, its size and its input context."""
import threading
import time
import unittest
from unittest.mock import patch

from hog.app import App
from hog.engine import configure_start
from hog.mediatek import PROFILE as SNAPSHOT_PROFILE
from hog.radios import AC1200_PROFILE


class WorkspacePointerTests(unittest.TestCase):
    def app(self, view="networks", size=(80, 24)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AC1200_PROFILE if view != "stations" else SNAPSHOT_PROFILE
        configure_start(app.state, "2.4", "BLE" if view == "bluetooth" else "WIFI")
        app.state.aps = [("02:00:00:00:00:%02d" % i, 2412 + i * 5, -30 - i, 20, "Network %d" % i)
                         for i in range(3)]
        now = time.time()
        if view == "stations":
            app.state.wifi_monitor = {"source": "fixture", "rate": 1}
            app.state.wifi_clients = {
                address: {"mac": address, "signal": -30 - i, "mhz": 2412,
                          "frames": 1, "first": now, "last": now, "heard": True}
                for i, (address, *_) in enumerate(app.state.aps)}
            app._wifi_view = view
        elif view == "bluetooth":
            app.state.bt_devices = {
                (address, False): {"addr": address, "random": False, "rssi": -30 - i, "last": now}
                for i, (address, *_) in enumerate(app.state.aps)}
        app.draw()
        return app

    def selected(self, app):
        if app.state.mode == "BLE":
            return app._ble_selected
        return app._station_selected if app._wifi_view == "stations" else app._wifi_selected

    def target(self, app):
        left, top, _, identities = app._ble_table if app.state.mode == "BLE" else app._wifi_table
        return (left + 1, top + 3), identities[2]

    def click(self, app, point):
        app._handle_mouse(0, *point, True)

    def test_resizing_requires_repaint_even_after_return_to_original_dimensions(self):
        for view in ("networks", "stations", "bluetooth"):
            for sizes in (((124, 27),), ((80, 24),), ((40, 12), (80, 24))):
                with self.subTest(view=view, sizes=sizes):
                    app = self.app(view)
                    point, _ = self.target(app)
                    selected = self.selected(app)
                    for size in sizes:
                        app.scr.resize(size)
                        self.click(app, point)
                        self.assertEqual(self.selected(app), selected)
                    app.draw()
                    point, expected = self.target(app)
                    self.click(app, point)
                    self.assertEqual(self.selected(app), expected)
                    self.assertTrue(app.engine.cmds.empty())

    def test_resize_applied_by_keyboard_cannot_reactivate_old_coordinates(self):
        for view in ("networks", "stations", "bluetooth"):
            with self.subTest(view=view):
                app = self.app(view)
                point, _ = self.target(app)
                selected = self.selected(app)
                app.resized = True
                resize = app.scr.resize
                with patch.object(app.scr, "resize", side_effect=lambda: resize((124, 27))):
                    app.handle_key("HOME")
                self.assertFalse(app.resized)
                self.click(app, point)
                self.assertEqual(self.selected(app), selected)

    def test_help_and_details_require_table_repaint_after_return(self):
        for view in ("networks", "stations", "bluetooth"):
            for key in ("h", "ENTER"):
                with self.subTest(view=view, key=key):
                    app = self.app(view)
                    point, _ = self.target(app)
                    selected = self.selected(app)
                    app.handle_key(key)
                    self.assertIsNotNone(app.panel)
                    app.draw()
                    app.handle_key("ESC")
                    self.assertIsNone(app.panel)
                    self.click(app, point)
                    self.assertEqual(self.selected(app), selected)
                    app.draw()
                    point, expected = self.target(app)
                    self.click(app, point)
                    self.assertEqual(self.selected(app), expected)
                    self.assertTrue(app.engine.cmds.empty())

    def test_table_switch_cannot_reinterpret_network_identity_as_station(self):
        app = self.app("stations")
        app.handle_key("TAB")  # handshakes
        app.handle_key("TAB")  # networks
        app.draw()
        point, expected = self.target(app)
        station = app._station_selected
        app.handle_key("TAB")  # stations; the painted table is still the networks
        self.click(app, point)
        self.assertEqual(app._station_selected, station)
        app.handle_key("TAB")  # handshakes
        app.handle_key("TAB")  # networks again, still the old paint
        self.click(app, point)
        self.assertNotEqual(app._wifi_selected, expected)
        app.draw()
        self.click(app, point)
        self.assertEqual(app._wifi_selected, expected)

    def test_pending_mode_change_rejects_clicks_on_previous_table(self):
        app = self.app()
        point, _ = self.target(app)
        selected = app._wifi_selected
        app.handle_key("4")
        self.assertEqual(app._input_mode(), "BLE")
        self.click(app, point)
        self.assertEqual(app._wifi_selected, selected)
        self.assertIsNone(app._ble_selected)
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("BLE",))])

    def test_receiver_handoff_requires_repaint_even_if_it_keeps_current_profile(self):
        app = self.app()
        point, _ = self.target(app)
        selected = app._wifi_selected
        done = threading.Event()
        app._wait_for_receiver(done)
        done.set()
        app._drain_receiver_keys()
        self.click(app, point)
        self.assertEqual(app._wifi_selected, selected)
        app.draw()
        point, expected = self.target(app)
        self.click(app, point)
        self.assertEqual(app._wifi_selected, expected)

    def test_keyboard_navigation_does_not_replace_painted_row_identity(self):
        for view in ("networks", "stations", "bluetooth"):
            with self.subTest(view=view):
                app = self.app(view)
                point, expected = self.target(app)
                app.handle_key("DOWN")
                self.click(app, point)
                self.assertEqual(self.selected(app), expected)
                self.assertTrue(app.engine.cmds.empty())

    def test_wheel_navigation_works_while_waiting_for_repaint(self):
        app = self.app()
        app.scr.resize((124, 27))
        app._handle_mouse(65, 10, 10, True)
        self.assertEqual(app._wifi_selected, app.state.aps[1][:2])
        self.assertTrue(app.engine.cmds.empty())


if __name__ == "__main__":
    unittest.main()
