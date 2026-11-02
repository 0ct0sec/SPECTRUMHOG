# SPDX-License-Identifier: GPL-3.0-or-later
"""Saved listening channels tune their carriers and stay usable on small screens."""
import json
from pathlib import Path
import tempfile
import time
import unittest

from hog.app import App
from hog.engine import configure_start
from hog.listen_channels import Channel, ChannelList
from hog.radios import AIOV2_PROFILE


class ListenChannelUITests(unittest.TestCase):
    def app(self, size=(124, 27), channels=None):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", "ADSB")
        app.state.connected = True
        if channels is not None:
            app.listen_channels = ChannelList("Test airfields", tuple(channels), Path("test.json"))
        app.handle_key("L")
        app.engine._drain_cmds()
        app.state.fm_status = "Listening"
        app.state.aircraft_audio_at = time.monotonic()
        return app

    def channels(self, count):
        return tuple(Channel("Field %03d" % i, round(118 + i * .025, 6))
                     for i in range(count))

    def queued(self, app):
        commands = []
        while not app.engine.cmds.empty():
            commands.append(app.engine.cmds.get_nowait())
        return commands

    def target(self, app, key):
        matches = [target for target in app.overlay.targets if target[3] == key]
        self.assertTrue(matches, "No visible pointer target for %r" % key)
        return matches[0]

    def click(self, app, target):
        x, y, width, _ = target
        app._handle_mouse(0, x + width // 2 + 1, y + 1, True)

    def assert_fits(self, app):
        app.draw()
        self.assertLessEqual(len(app.overlay.lines), app.scr.h - 6)
        screen = app.scr.dump_text()
        for line, _ in app.overlay.lines:
            self.assertLessEqual(len(line), app.overlay.width - 4)
            self.assertIn(line, screen)
        self.assertIn("Esc / L resume 1090 MHz", screen)
        for x, y, width, _ in app.overlay.targets:
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertGreater(width, 0)
            self.assertLessEqual(x + width, app.scr.w)
            self.assertLess(y, app.scr.h)

    def test_bundled_table_opens_with_named_carrier_and_published_channel(self):
        app = self.app()
        app.draw()
        self.click(app, self.target(app, "p"))
        self.assert_fits(app)
        text = app.scr.dump_text()
        self.assertIn("SAVED CHANNELS", text)
        self.assertIn("Krakow", text)
        self.assertIn("Tower", text)
        self.assertIn("123.250", text)
        self.assertIn("123.255", text)
        self.assertEqual(app._airband_recall["1"], 123.250)

    def test_selection_tunes_carrier_and_stops_scan_without_resuming_adsb(self):
        app = self.app(channels=[Channel("Tower", 123.250, "123.255")])
        app.state.aircraft_scan = True
        app.state.aircraft_scan_holding = True
        app.handle_key("p")
        app.draw()
        app.handle_key("1")
        app.engine._drain_cmds()
        self.assertEqual(app.state.aircraft_comms_mhz, 123.250)
        self.assertFalse(app.state.aircraft_scan)
        self.assertTrue(app.state.aircraft_listen)
        self.assertEqual(app.state.mode, "ADSB")
        self.assertEqual(app.overlay_kind, "airband")

    def test_view_button_keeps_its_painted_destination_after_keyboard_toggle(self):
        app = self.app(size=(40, 12))
        for saved in (False, True):
            with self.subTest(saved=saved):
                app._set_airband_saved(saved)
                app.draw()
                button = self.target(app, "p")
                app.handle_key("p")
                self.click(app, button)
                self.assertEqual(app._airband_saved, not saved)
                self.assertFalse(self.queued(app))

    def test_all_custom_channels_remain_clickable_through_small_screen_pages(self):
        channels = self.channels(19)
        for size in ((40, 12), (60, 18), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size, channels)
                app.draw()
                self.click(app, self.target(app, "p"))
                seen = set()
                for _ in range(len(channels)):
                    self.assert_fits(app)
                    self.assertTrue(app._airband_recall)
                    self.assertLessEqual(len(app._airband_recall), 8)
                    self.assertEqual(set(app._airband_recall),
                                     {str(i + 1) for i in range(len(app._airband_recall))})
                    for key, frequency in app._airband_recall.items():
                        self.click(app, self.target(app, key))
                        self.assertEqual(self.queued(app), [("aircraft_comms", (frequency,))])
                        seen.add(frequency)
                    self.click(app, self.target(app, "TAB"))
                self.assertEqual(seen, {channel.frequency_mhz for channel in channels})

    def test_large_list_uses_page_local_keys_beyond_single_digit_indices(self):
        channels = self.channels(256)
        app = self.app(channels=channels)
        app.handle_key("p")
        seen = set()
        for _ in range(256):
            app.draw()
            seen.update(app._airband_recall.values())
            self.assertTrue(set(app._airband_recall) <= set("12345678"))
            if len(seen) == len(channels):
                break
            app.handle_key("TAB")
        self.assertEqual(seen, {channel.frequency_mhz for channel in channels})
        last = channels[-1].frequency_mhz
        key = next(key for key, mhz in app._airband_recall.items() if mhz == last)
        app.handle_key(key)
        self.assertEqual(self.queued(app), [("aircraft_comms", (last,))])

    def test_input_uses_last_painted_channel_if_list_changes_before_redraw(self):
        app = self.app(channels=self.channels(2))
        app.handle_key("p")
        app.draw()
        target = self.target(app, "1")
        frequency = app._airband_recall["1"]
        app.listen_channels = ChannelList("Replacement", (Channel("Other", 135.0),), Path("other.json"))
        self.click(app, target)
        self.assertEqual(self.queued(app), [("aircraft_comms", (frequency,))])

    def test_help_and_list_toggle_disable_old_recall_before_redraw(self):
        for key in ("?", "p"):
            with self.subTest(key=key):
                app = self.app(channels=self.channels(2))
                app.handle_key("p")
                app.draw()
                app.handle_key(key)
                app.handle_key("1")
                self.assertFalse(self.queued(app))
                app.draw()
                self.assertFalse(app._airband_recall)

    def test_arrows_keep_tuning_and_frequency_entry_does_not_select_a_preset(self):
        app = self.app(channels=self.channels(2))
        app.handle_key("p")
        app.draw()
        for key in ("LEFT", "RIGHT", "UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
            app.handle_key(key)
            self.assertEqual(self.queued(app), [("aircraft_comms_step", (key,))])
        app.handle_key("f")
        app.handle_key("1")
        self.assertEqual(app.tune_entry, "1")
        self.assertFalse(self.queued(app))
        app.handle_key("ESC")
        self.assertTrue(app.state.aircraft_listen)

    def test_reload_uses_configured_file_and_preserves_tuned_frequency(self):
        app = self.app(channels=self.channels(2))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local airfields.json"
            path.write_text(json.dumps({"name": "Changed", "channels": [
                {"name": "New approach", "frequency_mhz": 127.833333, "channel": "127.830"}
            ]}), encoding="utf-8")
            app.listen_channels_path = path
            app.handle_key("p")
            app.draw()
            before = app.state.aircraft_comms_mhz
            app.handle_key("R")
            self.assertFalse(self.queued(app))
            self.assertEqual(app.state.aircraft_comms_mhz, before)
            app.draw()
            self.assertIn("SAVED CHANNELS", app.scr.dump_text())
            self.assertIn("New approach", app.scr.dump_text())
            self.assertEqual(app._airband_recall, {"1": 127.833333})
            self.click(app, self.target(app, "1"))
            self.assertEqual(self.queued(app), [("aircraft_comms", (127.833333,))])

    def test_bad_reload_keeps_last_good_list_and_reception(self):
        app = self.app(channels=self.channels(2))
        original = app.listen_channels
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            path.write_text('{"channels":', encoding="utf-8")
            app.listen_channels_path = path
            app.handle_key("p")
            app.draw()
            app.handle_key("R")
            self.assertIs(app.listen_channels, original)
            self.assertFalse(self.queued(app))
            self.assertTrue(app.state.aircraft_listen)
            self.assertTrue(app.toast)
            self.assert_fits(app)
            self.assertIn("SAVED CHANNELS", app.scr.dump_text())
            self.assertIn("Reload failed: Expecting", app.scr.dump_text())
            self.assertEqual(set(app._airband_recall.values()),
                             {channel.frequency_mhz for channel in original.channels})

    def test_old_preset_pointer_targets_are_ignored_after_resize(self):
        app = self.app(channels=self.channels(2))
        app.handle_key("p")
        app.draw()
        old_target = self.target(app, "1")
        app.scr.resize((40, 12))
        self.click(app, old_target)
        self.assertFalse(self.queued(app))
        self.assert_fits(app)
        self.click(app, self.target(app, "1"))
        self.assertEqual(self.queued(app), [("aircraft_comms", (118.0,))])


if __name__ == "__main__":
    unittest.main()
