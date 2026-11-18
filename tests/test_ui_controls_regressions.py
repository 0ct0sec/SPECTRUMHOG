# SPDX-License-Identifier: GPL-3.0-or-later
"""Input order and hidden-view mouse controls must preserve user intent."""
import unittest
import time
from types import SimpleNamespace
from unittest.mock import patch

from hog import power
from hog.app import App
from hog.radios import AIOV2_PROFILE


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

    def test_f10_quits_from_panels_and_frequency_entry_without_tuning(self):
        for panel in (None, "help", "capture", "vtx", "airband"):
            for entering in (False, True):
                with self.subTest(panel=panel, entering=entering):
                    app = self.app()
                    if panel == "airband":
                        app.state.profile = AIOV2_PROFILE
                        app.state.mode = "ADSB"
                    if panel:
                        app.open_overlay(panel)
                    if entering:
                        app.tune_entry = "121.5"
                    before = list(app.engine.cmds.queue)
                    app.handle_key("F10")
                    self.assertTrue(app.quit)
                    self.assertEqual(list(app.engine.cmds.queue), before)

    def test_wheel_scrolls_help_without_tuning_the_hidden_plot(self):
        app = self.app()
        app.scr.resize((40, 12))
        app._plot = (1, 1, 38, 10, 2400, 2500)
        app.open_overlay("help")
        app.draw()
        app._handle_mouse(65, 10, 6, True)
        app.draw()
        self.assertEqual(app.overlay.scroll, 1)
        app._handle_mouse(64 | 4, 10, 6, True)
        app.draw()
        self.assertEqual(app.overlay.scroll, 0)
        self.assertTrue(app.engine.cmds.empty())
        self.assertIsNone(app._pointer_mhz)

    def test_wheel_selects_frozen_networks_and_tunes_the_selected_row(self):
        app = self.app()
        app.state.aps = [("aa:bb:cc:dd:ee:01", 2412, -30, 20, "First"),
                         ("aa:bb:cc:dd:ee:02", 5180, -40, 80, "Second")]
        app.open_overlay("aps")
        app.draw()
        app.state.aps.reverse()
        app._handle_mouse(65, 10, 6, True)
        app.draw()
        self.assertEqual(app.overlay.selected, 2)
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("tune", (5180.0,)))

    def test_wheel_does_not_change_controls_during_frequency_entry(self):
        app = self.app()
        app.open_overlay("vtx")
        app.tune_entry = "5880"
        before = list(app.engine.cmds.queue)
        app._handle_mouse(65, 10, 6, True)
        self.assertEqual(list(app.engine.cmds.queue), before)
        self.assertEqual(app.tune_entry, "5880")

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

    def test_batched_scroll_keys_match_keys_separated_by_redraws(self):
        for kind in ("help", "log"):
            for size in ((40, 12), (80, 24), (124, 27)):
                for keys in (("END", "UP"), ("END", "PGUP"),
                             ("END", "DOWN", "DOWN", "UP"),
                             ("HOME", "PGDN", "PGDN", "UP")):
                    # The header shows this machine's battery and the time of day. Two screens that
                    # must match are given one reading of each: a charger plugged in, or a minute
                    # ending, between two draws is no difference in how the keys were handled.
                    battery = SimpleNamespace(snapshot=lambda now=None: power.BatteryStatus(
                        capacity=64, watts=5.0, status="Discharging", present=True))
                    with self.subTest(kind=kind, size=size, keys=keys), \
                            patch.object(time, "strftime", return_value="12:34"):
                        apps = [self.app(), self.app()]
                        for app in apps:
                            app._battery = battery
                            app.scr.resize(size)
                            app.state.log.extend("Event %02d" % n for n in range(50))
                            app.open_overlay(kind)
                            app.draw()
                        batched, separate = apps
                        for key in keys:
                            batched.handle_key(key)
                            separate.handle_key(key)
                            separate.draw()
                        batched.draw()
                        self.assertEqual(batched.overlay.scroll, separate.overlay.scroll)
                        self.assertEqual(batched.scr.dump_text(), separate.scr.dump_text())

    def test_scroll_keys_use_resized_page_capacity_before_redraw(self):
        app = self.app()
        app.state.log.extend("Event %02d" % n for n in range(50))
        app.open_overlay("log")
        app.draw()
        for size in ((40, 12), (124, 27)):
            with self.subTest(size=size):
                app.scr.resize(size)
                page = app.overlay.page_rows(app.scr)
                app.handle_key("END")
                app.handle_key("PGUP")
                app.draw()
                self.assertEqual(app.overlay.scroll, max(0, len(app.overlay.lines) - 2 * page))

    def test_page_keys_follow_visible_rows_and_do_not_skip_compact_help(self):
        app = self.app()
        app.open_overlay("help")
        for size in ((40, 12), (80, 24), (124, 27)):
            app.scr.resize(size)
            app.handle_key("HOME")
            app.draw()
            page = app.overlay.page_rows(app.scr)
            app.handle_key("PGDN")
            app.draw()
            self.assertEqual(app.overlay.scroll, min(page, max(0, len(app.overlay.lines) - page)))
            app.handle_key("PGUP")
            app.draw()
            self.assertEqual(app.overlay.scroll, 0)

    def test_page_keys_use_the_new_size_before_a_panel_has_been_drawn(self):
        app = self.app()
        app.state.aps = [("aa:bb:cc:dd:ee:%02x" % i, 2412 + i * 5, -40, 20, "AP %d" % i)
                         for i in range(20)]
        app.open_overlay("aps")
        app.scr.resize((40, 12))
        app.handle_key("PGDN")
        self.assertEqual(app.overlay.selected, 5)
        app.draw()
        self.assertIn("AP 4", app.scr.dump_text())

    def test_scrolling_after_resize_matches_a_redraw_before_input(self):
        for kind in ("help", "radio", "survey", "log"):
            for keys in (("END",), ("END", "PGUP"), ("HOME", "PGDN")):
                for size in ((40, 12), (80, 24), (124, 27)):
                    with self.subTest(kind=kind, keys=keys, size=size):
                        apps = [self.app(), self.app()]
                        for app in apps:
                            app.state.log.extend(
                                "Receiver disconnected while waiting for a complete spectrum; reconnecting now."
                                for _ in range(20))
                            app.open_overlay(kind)
                            app.draw()
                            app.scr.resize(size)
                        batched, redrawn = apps
                        redrawn.draw()
                        for key in keys:
                            batched.handle_key(key)
                            redrawn.handle_key(key)
                        batched.draw()
                        redrawn.draw()
                        self.assertEqual(batched.overlay.scroll, redrawn.overlay.scroll)
                        self.assertEqual(batched.overlay.lines, redrawn.overlay.lines)

    def test_pending_terminal_resize_is_applied_before_scroll_input(self):
        app = self.app()
        app.open_overlay("help")
        app.draw()
        app.resized = True
        with patch("hog.screen.os.get_terminal_size", return_value=(40, 12)):
            app.handle_key("END")
        app.draw()
        self.assertEqual((app.scr.w, app.scr.h), (40, 12))
        self.assertEqual(app.overlay.scroll, len(app.overlay.lines) - app.overlay.page_rows(app.scr))

    def test_pending_resize_to_tiny_terminal_preserves_modal_input(self):
        app = self.app()
        app.open_overlay("survey")
        panel = app.overlay
        app.resized = True
        with patch("hog.screen.os.get_terminal_size", return_value=(25, 8)):
            app.handle_key("ENTER")
        self.assertIs(app.overlay, panel)
        self.assertTrue(app.engine.cmds.empty())
        app.draw()
        self.assertIn("Resize to at least 40x12", app.scr.dump_text())

    def test_pending_resize_keeps_stale_feature_actions_from_running(self):
        app = self.app()
        app.state.profile = AIOV2_PROFILE
        app.state.band, app.state.mode = "fm", "FM"
        app.open_overlay("features")
        menu = app.overlay
        menu.selected = next(i for i, action in enumerate(menu.actions) if action.key == "m")
        app.draw()
        self.assertEqual(menu.action.label, "Mute audio")
        app.state.fm_muted = True
        app.resized = True
        with patch("hog.screen.os.get_terminal_size", return_value=(80, 24)):
            app.handle_key("ENTER")
        self.assertIs(app.overlay, menu)
        self.assertEqual(menu.action.label, "Unmute audio")
        self.assertTrue(app.engine.cmds.empty())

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

    def test_ble_growing_packet_counts_do_not_shift_device_columns(self):
        for width in (80, 124):
            for count, expected in ((9999, "9999"), (99999, "99999"), (100000, "100k"),
                                    (1000000, "1M"), (10 ** 12, "1T")):
                with self.subTest(width=width, count=count):
                    app = self.app()
                    app.scr.resize((width, 24))
                    app.state.mode = "BLE"
                    app.state.ble_devices = {("aa:bb:cc:dd:ee:ff", "public"): {
                        "addr": "aa:bb:cc:dd:ee:ff", "type": "ADV_IND", "rssi": -40,
                        "count": count, "crc_ok": count, "vendor": "Acme", "name": "Headphones",
                    }}
                    app.draw()
                    header, row = (app.scr.dump_text().splitlines()[n] for n in (2, 4))
                    self.assertEqual(row.index("Headphones"), header.index("NAME"))
                    self.assertIn(expected, row)
                    if width == 124:
                        self.assertEqual(row.index("Acme"), header.index("VENDOR"))
                        crc_end = header.index("CRC") + 3
                        self.assertEqual(row[crc_end - 4:crc_end].strip(),
                                         "99k" if count == 99999 else expected)
                    self.assertEqual(app.state.ble_devices[("aa:bb:cc:dd:ee:ff", "public")]["count"], count)


if __name__ == "__main__":
    unittest.main()
