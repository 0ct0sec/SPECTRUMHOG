# SPDX-License-Identifier: GPL-3.0-or-later
"""Feature discovery must preserve receiver control and compact navigation."""
import unittest

from hog.app import App
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class FeatureNavigationTests(unittest.TestCase):
    def app(self, profile=C5_PROFILE, size=(124, 27), mode="PANO"):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        app.state.band = profile.default_band
        app.state.mode = mode
        app.state.centre_mhz = 98 if profile.key == "aiov2" else 2437
        return app

    def select(self, app, group, key):
        menu = app.overlay
        index = next(i for i, (name, _) in enumerate(menu.groups) if name == group)
        menu.change_group(index - menu.group)
        menu.selected = next(i for i, action in enumerate(menu.actions) if action.key == key)

    def test_menu_help_quit_and_long_frequency_survive_compact_width(self):
        app = self.app(AIOV2_PROFILE, (40, 12), "LIVE")
        app.state.centre_mhz = 1739.123456
        app.draw()
        bar = app.scr.dump_text().splitlines()[0]
        for hint in ("/ Menu", "h Help", "q Quit", "1739.123456 MHz"):
            self.assertIn(hint, bar)

    def test_browsing_and_closing_preserve_receiver_and_last_group(self):
        app = self.app()
        app.handle_key("/")
        for key in ("RIGHT", "TAB", "DOWN", "PGDN", "HOME", "END", "UP"):
            app.handle_key(key)
        app.draw()
        group = app.overlay.group
        app.handle_key("ESC")
        self.assertIsNone(app.overlay)
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("F2")
        self.assertEqual(app.overlay.group, group)

    def test_every_action_is_reachable_with_pinned_details_after_resize(self):
        for profile in (C5_PROFILE, AIOV2_PROFILE):
            app = self.app(profile)
            app.handle_key("/")
            for size in ((124, 27), (40, 12), (80, 24), (40, 12)):
                app.scr.resize(size)
                for group in range(len(app.overlay.groups)):
                    app.overlay.change_group(group - app.overlay.group)
                    for index, action in enumerate(app.overlay.actions):
                        app.overlay.selected = index
                        app.draw()
                        text = app.scr.dump_text()
                        self.assertIn(action.label, text)
                        self.assertIn("Enter run", text)
                        self.assertIn("Esc", text)
                        self.assertIn("Left/Right or Tab: group", text)
                        self.assertIn("%d/%d" % (index + 1, len(app.overlay.actions)), text)
            self.assertTrue(app.engine.cmds.empty())

    def test_enter_runs_existing_mode_action_once(self):
        app = self.app()
        app.handle_key("/")
        self.select(app, "Receive", "4")
        app.handle_key("ENTER")
        self.assertIsNone(app.overlay)
        self.assertEqual(app.engine.cmds.get_nowait(), ("mode", ("BLE",)))
        self.assertTrue(app.engine.cmds.empty())

    def test_capture_still_requires_its_review_panel(self):
        app = self.app()
        app.handle_key("/")
        self.select(app, "Session", "c")
        app.handle_key("ENTER")
        self.assertEqual(app.overlay_kind, "capture")
        self.assertTrue(app.engine.cmds.empty())

    def test_close_keys_and_selected_actions_keep_distinct_meanings(self):
        app = self.app(AIOV2_PROFILE, mode="FM")
        app.handle_key("/")
        self.select(app, "Receiver", "ESC")
        app.handle_key("ESC")
        self.assertIsNone(app.overlay)
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("/")
        self.select(app, "Receiver", "ESC")
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("fm_seek_stop", ()))
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("/")
        self.select(app, "Session", "q")
        app.handle_key("q")
        self.assertFalse(app.quit)
        self.assertIsNone(app.overlay)
        app.handle_key("/")
        self.select(app, "Session", "q")
        app.handle_key("ENTER")
        self.assertTrue(app.quit)

    def test_context_conflicts_are_labeled_and_stale_actions_do_not_run(self):
        app = self.app(AIOV2_PROFILE, mode="LIVE")
        app.handle_key("/")
        self.select(app, "Receiver", "f")
        app.state.mode = "ADSB"  # A queued receiver command finishes.
        app.handle_key("ENTER")
        self.assertEqual(app.overlay_kind, "features")
        self.assertIsNone(app.tune_entry)
        self.assertEqual(app._aircraft_filter, "all")
        self.select(app, "Inspect", "f")
        app.draw()
        self.assertIn("Filter aircraft", app.scr.dump_text())
        app.handle_key("ENTER")
        self.assertEqual(app._aircraft_filter, "positioned")
        self.assertIsNone(app.tune_entry)

    def test_selected_radio_filters_unsupported_and_inactive_actions(self):
        for mode in ("PANO", "LIVE", "FM", "NFM", "AM", "ADSB"):
            app = self.app(AIOV2_PROFILE, mode=mode)
            app.handle_key("/")
            actions = [action for _, group in app.overlay.groups for action in group]
            self.assertFalse(any("Wi-Fi" in action.label or "VTX" in action.label or "BLE" in action.label
                                 for action in actions))
            self.select(app, "Receiver", "i")
            keys = {action.key for action in app.overlay.actions}
            self.assertEqual("r" in keys, mode == "LIVE")

    def test_frequency_entry_and_modal_streams_keep_ownership_of_input(self):
        app = self.app()
        app.handle_key("f")
        app.handle_key("/")
        app.handle_key("F2")
        self.assertEqual(app.tune_entry, "")
        self.assertIsNone(app.overlay)
        app.handle_key("ESC")
        app.open_overlay("vtx")
        app.engine.cmds.get_nowait()
        app.handle_key("/")
        self.assertEqual(app.overlay_kind, "vtx")
        self.assertTrue(app.engine.cmds.empty())
        app = self.app(AIOV2_PROFILE, mode="ADSB")
        app.open_overlay("airband")
        app.engine.cmds.get_nowait()
        app.handle_key("F2")
        self.assertEqual(app.overlay_kind, "airband")
        self.assertTrue(app.engine.cmds.empty())

    def test_menu_wheel_click_selection_and_global_quit(self):
        app = self.app()
        app.handle_key("/")
        app.draw()
        app._handle_mouse(65, 10, 10, True)
        self.assertEqual(app.overlay.selected, 1)
        x, y, _, index = app.overlay._targets[3]
        app._handle_mouse(0, x + 1, y + 1, True)
        self.assertEqual(app.overlay.selected, index)
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("CTRL-C")
        self.assertTrue(app.quit)


if __name__ == "__main__":
    unittest.main()
