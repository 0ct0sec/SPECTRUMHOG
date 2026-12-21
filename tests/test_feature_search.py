# SPDX-License-Identifier: GPL-3.0-or-later
"""Find uses visible menu actions. Text and stale results never become shortcuts."""
import unittest

from hog.app import App
from hog.engine import configure_start
from hog.mediatek import PROFILE as SNAPSHOT_PROFILE
from hog.radios import AC1200_MONITOR_PROFILE, AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE


class FeatureSearchTests(unittest.TestCase):
    def app(self, profile=C5_PROFILE, mode="LIVE", size=(40, 12)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, mode)
        return app

    def type_query(self, app, query):
        app.handle_key("CTRL-U")
        for char in query:
            app.handle_key("SPACE" if char == " " else char)

    def test_find_matches_only_current_menu_without_opening_a_receiver(self):
        for profile in (C5_PROFILE, AIOV2_PROFILE, AC1200_PROFILE, AC1200_MONITOR_PROFILE, SNAPSHOT_PROFILE):
            for mode in profile.modes:
                if mode == "VTX":
                    continue  # Video owns input.
                with self.subTest(profile=profile.key, mode=mode):
                    app = self.app(profile, mode)
                    app.handle_key("F7")
                    self.assertEqual(app.overlay_kind, "feature_search")
                    for group, items in app._feature_groups():
                        self.type_query(app, group.lower())
                        for item in items:
                            self.assertIn(item, app.overlay.actions)
                    self.type_query(app, "f6")
                    self.assertEqual(app.overlay.action.key, "F6")
                    app.draw()
                    self.assertIn("Session", app.scr.dump_text())
                    app.handle_key("ESC")
                    self.assertIsNone(app.panel)
                    self.assertTrue(app.engine.cmds.empty())

    def test_word_prefixes_do_not_match_the_middle_of_another_command(self):
        app = self.app(C5_PROFILE, "PANO")
        app.handle_key("F7")
        self.type_query(app, "freq")
        self.assertEqual(app.overlay.action.key, "f")
        self.type_query(app, "log")
        self.assertEqual(app.overlay.action.label, "Event log")
        self.assertNotIn("Analog VTX video", [a.label for a in app.overlay.actions])
        app.handle_key("ENTER")
        self.assertEqual(app.overlay_kind, "log")
        self.assertTrue(app.engine.cmds.empty())
        app = self.app(AC1200_PROFILE, "WIFI")
        app.handle_key("F7")
        self.type_query(app, "gain")
        self.assertFalse(app.overlay.actions)  # Scan again
        self.type_query(app, "wifi")
        self.assertTrue(app.overlay.actions)

    def test_radio_spellings_find_the_same_visible_actions_and_keep_their_labels(self):
        for profile, mode, label, queries in (
            (AIOV2_PROFILE, "LIVE", "Aircraft / ADS-B", ("ADS-B", "adsb", "ads b")),
            (C5_PROFILE, "LIVE", "Capture I/Q", ("I/Q", "iq", "i q")),
            (C5_PROFILE, "LIVE", "Run Wi-Fi survey", ("Wi-Fi", "wifi", "wi  fi")),
            (C5_PROFILE, "LIVE", "BLE advertising", ("BLE", "bluetooth", "Bluetooth LE")),
            (AC1200_PROFILE, "WIFI", "Bluetooth LE devices", ("Bluetooth LE", "ble")),
        ):
            app = self.app(profile, mode)
            app.handle_key("F7")
            for query in queries:
                with self.subTest(profile=profile.key, query=query):
                    self.type_query(app, query)
                    self.assertEqual(app.overlay.action.label, label)
                    app.draw()
                    self.assertIn(label, app.scr.dump_text())
                    self.assertEqual(app.overlay.query, query)
                    self.assertTrue(app.engine.cmds.empty())

    def test_radio_aliases_stay_scoped_to_the_current_receiver(self):
        app = self.app(AIOV2_PROFILE)
        app.handle_key("F7")
        for query in ("ble", "bluetooth", "wi fi"):
            self.type_query(app, query)
            self.assertFalse(app.overlay.actions, query)
        app = self.app(AC1200_PROFILE, "BLE")
        app.handle_key("F7")
        self.type_query(app, "ble scan")
        self.assertEqual(app.overlay.action.label, "Restart Bluetooth scan")
        self.assertTrue(app.engine.cmds.empty())

    def test_query_text_and_aliases_find_but_do_not_execute_shortcuts(self):
        app = self.app(AIOV2_PROFILE, "FM")
        app._keybuf = b"\x1b[18~"
        app.handle_key(app._pop_key(0))
        for query, key in (("=", "+"), ("F1", "h"), ("?", "h"), ("g", "g"), ("G", "G"),
                           ("receiver gain up", "G"), ("LoRa", "F6"), ("q", "q")):
            with self.subTest(query=query):
                self.type_query(app, query)
                self.assertEqual(app.overlay.action.key, key)
        self.type_query(app, "q/3hf ?")
        self.assertEqual(app.overlay.query, "q/3hf ?")
        self.assertFalse(app.overlay.actions)
        app.handle_key("ENTER")
        app.draw()
        self.assertIn("No matching actions", app.scr.dump_text())
        self.assertNotIn("Enter run", app.scr.dump_text())
        self.assertIsNone(app.tune_entry)
        self.assertFalse(app.quit)
        self.assertTrue(app.engine.cmds.empty())

    def test_result_columns_teach_main_keys_without_changing_search_input(self):
        for width in (40, 51, 52, 80, 124):
            with self.subTest(width=width):
                app = self.app(AIOV2_PROFILE, size=(width, 12))
                app.handle_key("F7")
                self.type_query(app, "gain")
                app.draw()
                lines = app.scr.dump_text().splitlines()
                for (x, y, span, _), (label, key) in zip(app.overlay._targets[:2],
                                                         (("Gain down", "g"), ("Gain up", "G")), strict=True):
                    row = lines[y][x:x + span]
                    self.assertIn(label, row)
                    self.assertTrue(row.rstrip().endswith(" " + key), row)
                    self.assertIn("Receiver", row if width >= 52 else lines[2])
                self.type_query(app, "q")
                app.draw()
                self.assertIn("Quit", app.scr.dump_text())
                self.assertFalse(app.quit)
                self.assertTrue(app.engine.cmds.empty())

    def test_query_row_stays_put_as_results_grow_shrink_and_clear(self):
        app = self.app(size=(124, 27))
        app.handle_key("F7")
        for size in ((124, 27), (80, 24), (40, 12)):
            app.scr.resize(size)
            positions = set()
            for query in ("", "s", "session", "log", "nosuchaction"):
                self.type_query(app, query)
                app.draw()
                lines = app.scr.dump_text().splitlines()
                positions.add(next(i for i, line in enumerate(lines) if "▏" in line))
            self.assertEqual(len(positions), 1)
            self.assertIn("Backspace", app.scr.dump_text())
            self.assertNotIn("Enter run", app.scr.dump_text())

    def test_caret_moves_without_changing_results_and_paste_inserts_at_the_caret(self):
        app = self.app(AIOV2_PROFILE)
        app.handle_key("F7")
        self.type_query(app, "gain")
        for key in ("DOWN", "LEFT", "LEFT", "F1", "ESC"):
            app.handle_key(key)
        app.draw()
        self.assertIn("ga▏in", app.scr.dump_text())
        self.assertEqual(app.overlay.action.key, "G")
        for key in ("DELETE", "BACKSPACE", ("paste", b"ai"), "RIGHT"):
            app.handle_key(key)
        app.draw()
        self.assertIn("gain▏", app.scr.dump_text())
        self.assertEqual(app.overlay.action.key, "g")
        self.assertTrue(app.engine.cmds.empty())

    def test_invalid_paste_leaves_selection_and_query_intact(self):
        app = self.app()
        app.handle_key("F7")
        app.handle_key(("paste", b"gain"))
        app.handle_key("DOWN")
        before = app.overlay.action
        for payload in (None, b"", b"q\n3", b"\xff", b"x" * 65):
            app.handle_key(("paste", payload))
            self.assertEqual(app.overlay.query, "gain")
            self.assertEqual(app.overlay.action, before)
        app.handle_key("BACKSPACE")
        self.assertEqual(app.overlay.query, "gai")
        app.handle_key("CTRL-U")
        self.assertIsNone(app.overlay.action)
        app.handle_key(("paste", b"x" * 64))
        app.draw()
        self.assertIn("…", app.scr.dump_text())
        self.assertTrue(app.engine.cmds.empty())

    def test_group_and_action_survive_search_help_resize_and_cancel(self):
        app = self.app(AIOV2_PROFILE)
        app.handle_key("/")
        app.handle_key("LEFT")
        app.handle_key("END")
        app.draw()
        menu = app.panel
        row = menu.view.action
        self.assertIn("F7 Find", app.scr.dump_text())
        app.handle_key("F7")
        search = app.panel
        self.type_query(app, "session")
        app.handle_key("PGDN")
        app.draw()
        item = app.overlay.action
        self.assertIn(item.label, app.scr.dump_text())
        app.handle_key("F1")
        self.assertEqual(app.overlay_kind, "help")
        app.handle_key("TAB")
        app.scr.resize((124, 27))
        app.draw()
        app.handle_key("ESC")
        self.assertIs(app.panel, search)
        self.assertEqual(app.overlay.action, item)
        app.draw()
        self.assertIn(item.label, app.scr.dump_text())
        app.handle_key("ESC")
        self.assertIs(app.panel, menu)
        self.assertEqual(app.overlay.action, row)
        self.assertTrue(app.engine.cmds.empty())

    def test_mouse_selects_visible_results_only_and_enter_runs_once(self):
        app = self.app()
        app.handle_key("F7")
        self.type_query(app, "gain")
        app.draw()
        x, y, _, _ = app.overlay._targets[1]
        app.handle_key("BACKSPACE")
        app._handle_mouse(0, x + 1, y + 1, True)
        self.assertEqual(app.overlay.selected, 0)
        app.draw()
        x, y, _, _ = app.overlay._targets[1]
        app._handle_mouse(0, x + 1, y + 1, True)
        self.assertEqual(app.overlay.action.key, "G")
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("ENTER")
        self.assertIsNone(app.panel)
        self.assertEqual(list(app.engine.cmds.queue), [("control", ("G",))])

    def test_search_does_not_skip_capture_review(self):
        app = self.app()
        app.handle_key("/")
        menu = app.panel
        app.handle_key("F7")
        self.type_query(app, "capture iq")
        app.handle_key("ENTER")
        self.assertTrue(menu.closed)
        self.assertEqual(app.overlay_kind, "capture")
        self.assertTrue(app.engine.cmds.empty())

    def test_stale_search_intent_is_revalidated_across_changes(self):
        app = self.app(AIOV2_PROFILE, "FM")
        app.handle_key("F7")
        self.type_query(app, "mute")
        app.state.fm_muted = True
        app.handle_key("ENTER")
        self.assertEqual(app.overlay.action.label, "Unmute audio")
        self.type_query(app, "f")
        self.assertEqual(app.overlay.action.label, "Enter frequency")
        app.state.mode = "ADSB"
        app.handle_key("ENTER")
        self.assertIsNone(app.tune_entry)
        self.assertEqual(app._aircraft_filter, "all")
        app.draw()
        self.assertEqual(app.overlay.action.label, "Filter aircraft")
        app.handle_key("F1")
        self.assertEqual(app.overlay_kind, "help")
        app.handle_key("ESC")
        app.handle_key("q")
        self.assertFalse(app.quit)
        self.assertEqual(app.overlay.query, "fq")
        self.assertTrue(app.engine.cmds.empty())


if __name__ == "__main__":
    unittest.main()
