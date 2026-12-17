# SPDX-License-Identifier: GPL-3.0-or-later
"""Feature discovery must preserve receiver control and compact navigation."""
import textwrap
import unittest
from unittest.mock import patch

from hog import actions, navigation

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

    def test_header_clicks_open_workflows_and_navigation_without_running_actions(self):
        app = self.app(AIOV2_PROFILE, mode="LIVE")
        for label, panel, group in (("Menu", "features", "Spectrum"), ("Audio", "features", "Audio"),
                                    ("7 Aircraft", "features", "Aircraft"), ("T/I Data", "features", "Decoders"),
                                    ("Help", "help", None), ("F7 Find", "feature_search", None),
                                    ("Quit", "", None), ("MHz", "", None)):
            with self.subTest(label=label):
                app.draw()
                bar = app.scr.dump_text().splitlines()[0]
                app._handle_mouse(0, bar.index(label) + 1, 1, True)
                self.assertEqual(app.overlay_kind, panel)
                if group:
                    self.assertEqual(app.overlay.group_name, group)
                if panel:
                    app.handle_key("ESC")
                self.assertFalse(app.quit)
                self.assertTrue(app.engine.cmds.empty())

    def test_click_through_menu_search_and_help_keeps_the_query_and_selection(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(AIOV2_PROFILE, size, "LIVE")

                def click(label):
                    app.draw()
                    for row, line in enumerate(app.scr.dump_text().splitlines(), 1):
                        if label in line:
                            app._handle_mouse(0, line.index(label) + len(label), row, True)
                            return
                    self.fail("Missing " + label)

                click("Menu")
                app.handle_key("DOWN")
                selected = app.overlay.action
                click("F7 Find")
                self.assertEqual(app.overlay_kind, "feature_search")
                for key in "log":
                    app.handle_key(key)
                click("F1 Help")
                self.assertEqual(app.overlay_kind, "help")
                click("Esc Back")
                self.assertEqual(app.overlay.query, "log")
                click("Esc Back")
                self.assertEqual(app.overlay.action, selected)
                click("h Help")
                self.assertEqual(app.overlay_kind, "help")
                click("F10 Quit")
                self.assertFalse(app.quit)
                click("Esc Back")
                click("Esc Back")
                self.assertIsNone(app.panel)
                self.assertTrue(app.engine.cmds.empty())

    def test_header_clicks_cannot_stop_video_or_close_an_unpainted_panel(self):
        app = self.app()
        app.open_overlay("vtx")
        app.draw()
        before = list(app.engine.cmds.queue)
        x = app.scr.dump_text().splitlines()[0].index("Back") + 1
        app._handle_mouse(0, x, 1, True)
        self.assertEqual(app.overlay_kind, "vtx")
        self.assertEqual(list(app.engine.cmds.queue), before)
        app.handle_key("ESC")
        app.open_overlay("features")
        app.draw()
        app.handle_key("F7")
        app._handle_mouse(0, x, 1, True)
        self.assertEqual(app.overlay_kind, "feature_search")
        app.draw()
        app.scr.resize((40, 12))
        app._handle_mouse(0, x, 1, True)
        self.assertEqual(app.overlay_kind, "feature_search")

    def test_header_only_accepts_current_painted_navigation(self):
        app = self.app(AIOV2_PROFILE, mode="LIVE")
        app.draw()
        x = app.scr.dump_text().splitlines()[0].index("Find") + 1
        app.scr.resize((40, 12))
        app.scr.resize((124, 27))
        app._handle_mouse(0, x, 1, True)
        self.assertIsNone(app.panel)
        app.draw()
        app.handle_key("h")
        app.draw()
        self.assertNotIn("F7 Find", app.scr.dump_text().splitlines()[0])
        app.handle_key("ESC")
        app._handle_mouse(0, x, 1, True)
        self.assertIsNone(app.panel)
        app.draw()
        app.handle_key("7")
        app._handle_mouse(0, x, 1, True)
        self.assertIsNone(app.panel)

    def test_browsing_and_closing_preserve_receiver_and_last_group(self):
        app = self.app()
        app.handle_key("/")
        for key in ("RIGHT", "TAB", "DOWN", "PGDN", "HOME", "END", "UP"):
            app.handle_key(key)
        app.draw()
        group = app.overlay.group_name
        app.handle_key("ESC")
        self.assertIsNone(app.overlay)
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("F2")
        self.assertEqual(app.overlay.group_name, group)

    def test_first_menu_open_starts_in_the_active_workflow(self):
        for profile, mode, band, group, key in (
            (C5_PROFILE, "PANO", "2.4", "Spectrum", "1"),
            (C5_PROFILE, "PANO", "5", "Spectrum", "2"),
            (C5_PROFILE, "LIVE", "2.4", "Spectrum", "3"),
            (C5_PROFILE, "WIFI", "2.4", "Wi-Fi", "5"),
            (C5_PROFILE, "BLE", "2.4", "Decoders", "4"),
            (AIOV2_PROFILE, "PANO", "fm", "Spectrum", "1"),
            (AIOV2_PROFILE, "LIVE", "fm", "Spectrum", "3"),
            (AIOV2_PROFILE, "FM", "fm", "Audio", "4"),
            (AIOV2_PROFILE, "NFM", "fm", "Audio", "5"),
            (AIOV2_PROFILE, "AM", "fm", "Audio", "6"),
            (AIOV2_PROFILE, "ADSB", "fm", "Aircraft", "7"),
        ):
            with self.subTest(profile=profile.key, mode=mode, band=band):
                app = self.app(profile, mode=mode)
                app.state.band = band
                app.handle_key("/")
                app.draw()
                self.assertEqual(app.overlay.group_name, group)
                self.assertEqual(app.overlay.action.key, key)
                self.assertTrue(app.engine.cmds.empty())

    def test_menu_selection_marker_is_distinct_from_active_mode(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size=size, mode="LIVE")
                app.handle_key("/")
                app.draw()
                self.assertIn(">* Live spectrum", app.scr.dump_text())
                app.handle_key("UP")
                app.draw()
                text = app.scr.dump_text()
                self.assertIn(">  5 GHz panorama", text)
                self.assertIn(" * Live spectrum", text)
                self.assertNotIn(">* Live spectrum", text)
                self.assertTrue(app.engine.cmds.empty())

    def test_first_workflow_visit_selects_active_mode_without_overriding_user_selection(self):
        app = self.app(AIOV2_PROFILE, mode="AM")
        app._feature_group = "Spectrum"
        app.handle_key("/")
        app.handle_key("RIGHT")
        self.assertEqual(app.overlay.group_name, "Audio")
        self.assertEqual(app.overlay.action.key, "6")
        app.handle_key("UP")
        self.assertEqual(app.overlay.action.key, "5")
        app.handle_key("LEFT")
        app.handle_key("RIGHT")
        self.assertEqual(app.overlay.action.key, "5")
        app.state.fm_muted = True
        app.draw()
        self.assertEqual(app.overlay.action.key, "5")
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("mode", ("NFM",)))
        self.assertTrue(app.engine.cmds.empty())

    def test_enabled_settings_do_not_change_first_selected_action(self):
        app = self.app(mode="LIVE")
        app.state.gain = None
        app.state.peak_hold = True
        for group, key in (("Receiver", "f"), ("Display", "V")):
            with self.subTest(group=group):
                app._feature_group = group
                app.handle_key("/")
                self.assertEqual(app.overlay.group_name, group)
                self.assertEqual(app.overlay.action.key, key)
                app.handle_key("ESC")
        self.assertTrue(app.engine.cmds.empty())

    def test_remembered_workflow_takes_priority_after_a_mode_change(self):
        for group, key, activation in (("Spectrum", "3", "ESC"), ("Session", "h", "ENTER")):
            with self.subTest(group=group, activation=activation):
                app = self.app(AIOV2_PROFILE, mode="FM")
                app.handle_key("/")
                self.select(app, group, key)
                controller, menu = app.panel, app.overlay
                selection = (menu.selected, menu.scroll)
                app.handle_key(activation)
                if activation == "ENTER":
                    self.assertEqual(app.overlay_kind, "help")
                    self.assertIs(app.panel.parent, controller)
                    app.handle_key("ESC")
                    self.assertIs(app.panel, controller)
                    self.assertIs(app.overlay, menu)
                    self.assertEqual((menu.selected, menu.scroll), selection)
                    self.assertEqual(menu.group_name, group)
                    self.assertEqual(menu.action.key, key)
                    app.handle_key("ESC")
                self.assertIsNone(app.overlay)
                app.state.mode = "ADSB"
                app.handle_key("F2")
                app.draw()
                self.assertEqual(app.overlay.group_name, group)
                self.assertTrue(app.engine.cmds.empty())

    def test_every_action_is_reachable_with_pinned_details_after_resize(self):
        for profile in (C5_PROFILE, AIOV2_PROFILE):
            for mode in profile.modes:
                if mode == "VTX":
                    continue  # The video panel owns input while it is open.
                app = self.app(profile, mode=mode)
                app.handle_key("/")
                for size in ((124, 27), (40, 12), (80, 24), (40, 12)):
                    with self.subTest(profile=profile.key, mode=mode, size=size):
                        app.scr.resize(size)
                        for group in range(len(app.overlay.groups)):
                            app.overlay.change_group(group - app.overlay.group)
                            for index, action in enumerate(app.overlay.actions):
                                app.overlay.selected = index
                                app.draw()
                                text = app.scr.dump_text()
                                self.assertIn(action.label, text)
                                for line in textwrap.wrap(action.detail, min(size[0] - 4, 92)):
                                    self.assertIn(line, text)
                                self.assertIn("Enter run", text)
                                self.assertIn("Esc close", text)
                                self.assertIn("←→/Tab group" if size[0] < 60 else "Left/Right or Tab: group", text)
                                self.assertIn("PgUp/PgDn page", text)
                                self.assertIn("%d/%d" % (index + 1, len(app.overlay.actions)), text)
                self.assertTrue(app.engine.cmds.empty())

    def test_compact_menu_fits_four_spectrum_rows_and_never_leaks_status_text(self):
        for profile in (AIOV2_PROFILE, C5_PROFILE):
            app = self.app(profile, (40, 12), "LIVE")
            app.state.connected = True
            app.state.device, app.state.fw = "Fixture receiver", "fixture-v1"
            app.handle_key("/")
            app.draw()
            rows = app.scr.dump_text().split("\n")
            self.assertEqual(len(app.overlay._targets), 4)
            self.assertIn("* active", rows[2])
            self.assertIn("Signals", rows[6])
            self.assertTrue(rows[-2].startswith("╚") and rows[-2].endswith("╝"))
            for group, items in app.overlay.groups:
                self.select(app, group, items[0].key)
                app.draw()
                self.assertGreaterEqual(app.overlay.page_rows(app.scr), 3)
            self.assertTrue(app.engine.cmds.empty())

    def test_wifi_workflows_keep_three_rows_and_complete_labels_at_minimum_size(self):
        from tools.ui_audit import make

        for kind in ("ac/WIFI", "acm/WIFI", "mt/WIFI", "c5w/LIVE", "aiow/LIVE"):
            with self.subTest(kind=kind):
                app = make(kind, (40, 12))
                self.addCleanup(app.scr.out.close)
                app.handle_key("/")
                menu = app.overlay
                for i, (name, items) in enumerate(menu.groups):
                    menu.change_group(i - menu.group)
                    self.assertGreaterEqual(menu.page_rows(app.scr), 3, name)
                    for index, item in enumerate(items):
                        menu.selected = index
                        menu.draw(app.scr)
                        self.assertIn(item.label, app.scr.dump_text())
                self.assertTrue(app.engine.cmds.empty())

    def test_menu_shows_enter_when_the_main_key_would_close_or_change_group(self):
        for profile, mode, group, key in (
            (AIOV2_PROFILE, "FM", "Audio", "ESC"),
            (C5_PROFILE, "BLE", "Decoders", "LEFT"),
            (C5_PROFILE, "BLE", "Decoders", "RIGHT"),
            (C5_PROFILE, "LIVE", "Session", "q"),
        ):
            with self.subTest(mode=mode, key=key):
                app = self.app(profile, (40, 12), mode)
                app.handle_key("/")
                self.select(app, group, key)
                app.draw()
                menu = app.overlay
                row = next(y for _, y, _, index in menu._targets if index == menu.selected)
                self.assertTrue(app.scr.dump_text().splitlines()[row][:-1].rstrip().endswith(" Enter"))
                self.assertTrue(app.engine.cmds.empty())

    def test_menu_navigation_hints_fit_after_resize_and_match_page_actions(self):
        app = self.app(mode="LIVE")
        app.handle_key("/")
        self.select(app, "Receiver", "f")
        menu = app.overlay
        for size in ((40, 12), (80, 24), (124, 27), (40, 12)):
            with self.subTest(size=size):
                app.scr.resize(size)
                app.handle_key("HOME")
                app.draw()
                text = app.scr.dump_text()
                self.assertIn(menu.group_hint, text)
                self.assertIn(menu.footer, text)
                self.assertIn("PgUp/PgDn page", text)
                self.assertIn("Esc close", text)
                if size[0] == 124:
                    self.assertIn("Home/End first/last", text)
                page = menu.page_rows(app.scr)
                app.handle_key("PGDN")
                self.assertEqual(menu.selected, min(page, len(menu.actions) - 1))
                app.handle_key("END")
                self.assertEqual(menu.selected, len(menu.actions) - 1)
                app.draw()
                x, y, _, index = next(target for target in menu._targets if target[3] == menu.selected)
                self.assertEqual(app.scr.cells[y][x][0], ">")
                app.handle_key("PGUP")
                self.assertEqual(menu.selected, max(0, index - page))
                self.assertTrue(app.engine.cmds.empty())

    def test_enter_runs_existing_mode_action_once(self):
        app = self.app()
        app.handle_key("/")
        self.select(app, "Decoders", "4")
        app.handle_key("ENTER")
        self.assertIsNone(app.overlay)
        self.assertEqual(app.engine.cmds.get_nowait(), ("mode", ("BLE",)))
        self.assertTrue(app.engine.cmds.empty())

    def test_catalogue_dispatch_runs_menu_navigation_and_activation(self):
        app = self.app()
        app.handle_key("/")
        menu = app.overlay
        initial = menu.group
        self.assertTrue(actions.dispatch(app, "RIGHT", owner="features"))
        self.assertEqual(menu.group, (initial + 1) % len(menu.groups))
        self.assertTrue(actions.dispatch(app, "SHIFT-TAB", owner="features"))
        self.assertEqual(menu.group, initial)
        self.assertTrue(actions.dispatch(app, "END", owner="features"))
        self.assertEqual(menu.selected, len(menu.actions) - 1)
        self.select(app, "Decoders", "4")
        self.assertTrue(actions.dispatch(app, "ENTER", owner="features"))
        self.assertIsNone(app.panel)
        self.assertEqual(app.engine.cmds.get_nowait(), ("mode", ("BLE",)))
        app.handle_key("/")
        self.assertTrue(actions.dispatch(app, "F2", owner="features"))
        self.assertIsNone(app.panel)
        self.assertTrue(app.engine.cmds.empty())

    def test_menu_shortcut_alias_uses_only_the_current_rendered_workflow(self):
        app = self.app(AIOV2_PROFILE, mode="FM")
        app.handle_key("/")
        self.select(app, "Receiver", "f")
        menu = app.overlay
        app.handle_key("=")
        self.assertIs(app.overlay, menu)
        self.assertTrue(app.engine.cmds.empty())
        self.select(app, "Audio", "+")
        app.handle_key("=")
        self.assertIsNone(app.panel)
        self.assertEqual(app.engine.cmds.get_nowait(), ("fm_volume", (0.1,)))
        self.assertTrue(app.engine.cmds.empty())

    def test_shortcut_alias_revalidates_painted_meaning_after_mode_change(self):
        app = self.app(AIOV2_PROFILE, mode="FM")
        app.handle_key("/")
        self.select(app, "Audio", "+")
        app.draw()
        app.state.mode = "ADSB"
        app._aircraft_map_mode = True
        original_range = app._aircraft_range
        app.handle_key("=")
        self.assertEqual(app._aircraft_range, original_range)
        self.assertEqual(app.overlay_kind, "features")
        self.assertNotIn("+", [action.key for action in dict(app.overlay.groups)["Audio"]])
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
        self.select(app, "Audio", "ESC")
        app.handle_key("ESC")
        self.assertIsNone(app.overlay)
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("/")
        self.select(app, "Audio", "ESC")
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
        self.select(app, "Aircraft", "f")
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


    def test_wide_menu_keeps_all_workflows_visible_and_clickable(self):
        app = self.app()
        app.handle_key("/")
        app.draw()
        menu = app.overlay
        self.assertIn("WORKFLOWS", app.scr.dump_text())
        for name, _ in menu.groups:
            self.assertIn(name, app.scr.dump_text())
        targets = list(menu._group_targets)
        self.assertEqual(len(targets), len(menu.groups))
        for x, y, _, index in targets:
            app._handle_mouse(0, x + 1, y + 1, True)
            self.assertEqual(menu.group, index)
            app.draw()
        self.assertTrue(app.engine.cmds.empty())

    def test_compact_group_arrows_visit_every_workflow_without_running_it(self):
        app = self.app(size=(40, 12))
        app.handle_key("/")
        menu = app.overlay
        names = [name for name, _ in menu.groups]
        for expected in names[1:] + names[:1]:
            app.draw()
            self.assertGreaterEqual(menu.page_rows(app.scr), 3)
            x, y, _, _ = menu._group_targets[-1]
            app._handle_mouse(0, x + 1, y + 1, True)
            self.assertEqual(menu.group_name, expected)
        app.draw()
        x, y, _, _ = menu._group_targets[0]
        app._handle_mouse(0, x + 1, y + 1, True)
        self.assertEqual(menu.group_name, names[-1])
        self.assertTrue(app.engine.cmds.empty())

    def test_each_workflow_remembers_its_selected_action(self):
        app = self.app(size=(40, 12), mode="LIVE")
        app.handle_key("/")
        self.select(app, "Display", "x")
        app.draw()
        display_scroll = app.overlay.scroll
        self.select(app, "Receiver", "i")
        app.draw()
        receiver_scroll = app.overlay.scroll
        app.handle_key("RIGHT")
        self.assertEqual(app.overlay.group_name, "Display")
        self.assertEqual(app.overlay.action.key, "x")
        self.assertEqual(app.overlay.scroll, display_scroll)
        app.handle_key("LEFT")
        self.assertEqual(app.overlay.action.key, "i")
        self.assertEqual(app.overlay.scroll, receiver_scroll)
        self.assertTrue(app.engine.cmds.empty())

    def test_group_identity_survives_removed_groups_and_reopening(self):
        app = self.app(mode="LIVE")
        app.handle_key("/")
        self.select(app, "Session", "c")
        app.state.mode = "BLE"
        app.draw()
        self.assertNotIn("Display", dict(app.overlay.groups))
        self.assertEqual(app.overlay.group_name, "Session")
        self.assertEqual(app.overlay.action.key, "c")
        app.handle_key("ESC")
        app.state.mode = "LIVE"
        app.handle_key("/")
        self.assertEqual(app.overlay.group_name, "Session")
        self.assertTrue(app.engine.cmds.empty())

    def test_removed_current_group_does_not_execute_its_replacement(self):
        app = self.app(mode="LIVE")
        app.state.peak_hold = False
        app.handle_key("/")
        self.select(app, "Display", "p")
        app.state.mode = "BLE"
        app.handle_key("ENTER")
        self.assertEqual(app.overlay_kind, "features")
        self.assertNotEqual(app.overlay.group_name, "Display")
        self.assertTrue(app.engine.cmds.empty())
        self.assertFalse(app.state.peak_hold)

    def test_changed_toggle_refreshes_before_enter_or_shortcut_can_run(self):
        for profile, mode, group, field, key, before, after, command in (
            (AIOV2_PROFILE, "FM", "Audio", "fm_muted", "m", "Mute audio", "Unmute audio", ("fm_mute", ())),
            (C5_PROFILE, "LIVE", "Session", "paused", "SPACE", "Pause reception", "Resume reception",
             ("control", ("SPACE",))),
        ):
            for activation in ("ENTER", key):
                with self.subTest(mode=mode, activation=activation):
                    app = self.app(profile, mode=mode)
                    setattr(app.state, field, False)
                    app.handle_key("/")
                    self.select(app, group, key)
                    app.draw()
                    self.assertEqual(app.overlay.action.label, before)
                    setattr(app.state, field, True)  # A queued toggle finishes after drawing.
                    app.handle_key(activation)
                    self.assertEqual(app.overlay_kind, "features")
                    self.assertEqual(app.overlay.action.label, after)
                    self.assertTrue(app.engine.cmds.empty())
                    app.draw()
                    self.assertIn(after, app.scr.dump_text())
                    app.handle_key("ENTER")
                    self.assertIsNone(app.overlay)
                    self.assertEqual(app.engine.cmds.get_nowait(), command)
                    self.assertTrue(app.engine.cmds.empty())

    def test_radio_change_cannot_reinterpret_wifi_scan_as_voice_mode(self):
        for keep_open in (False, True):
            with self.subTest(keep_open=keep_open):
                app = self.app(mode="LIVE")
                app.handle_key("/")
                self.select(app, "Wi-Fi", "5")
                app.draw()
                if not keep_open:
                    app.handle_key("ESC")
                app.state.profile = AIOV2_PROFILE
                app.state.band = AIOV2_PROFILE.default_band
                app.state.centre_mhz = 98
                app.handle_key("ENTER" if keep_open else "/")
                self.assertEqual(app.overlay_kind, "features")
                self.assertEqual(app.overlay.group_name, "Spectrum")
                self.assertNotIn("Wi-Fi", dict(app.overlay.groups))
                self.assertTrue(app.engine.cmds.empty())

    def test_stale_click_coordinates_do_not_select_a_row_in_another_group(self):
        app = self.app()
        app.handle_key("/")
        app.draw()
        x, y, _, _ = app.overlay._targets[-1]
        self.select(app, "Decoders", "4")
        app._handle_mouse(0, x + 1, y + 1, True)
        self.assertEqual(app.overlay.action.key, "4")
        self.assertTrue(app.engine.cmds.empty())

    def test_resized_menu_rejects_old_action_and_workflow_targets_until_drawn(self):
        for size, resized in (((124, 27), (40, 12)), ((40, 12), (124, 27))):
            with self.subTest(size=size, resized=resized):
                app = self.app(size=size)
                app.handle_key("/")
                app.draw()
                menu = app.overlay
                targets = (menu._targets[-1], menu._group_targets[-1])
                selected, group = menu.selected, menu.group
                app.scr.resize(resized)
                for x, y, _, _ in targets:
                    app._handle_mouse(0, x + 1, y + 1, True)
                    self.assertEqual((menu.selected, menu.group), (selected, group))
                app.draw()
                x, y, _, index = menu._targets[-1]
                app._handle_mouse(0, x + 1, y + 1, True)
                self.assertEqual(menu.selected, index)
                x, y, _, group = menu._group_targets[-1]
                app._handle_mouse(0, x + 1, y + 1, True)
                self.assertEqual(menu.group, group)
                self.assertTrue(app.engine.cmds.empty())

    def test_help_return_rejects_hidden_menu_targets_until_repainted(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size=size)
                app.handle_key("/")
                app.draw()
                menu = app.overlay
                targets = (menu._targets[-1], menu._group_targets[-1])
                selected, group = menu.selected, menu.group
                app.handle_key("h")
                app.draw()
                app.handle_key("ESC")
                self.assertIs(app.overlay, menu)
                for x, y, _, _ in targets:
                    app._handle_mouse(0, x + 1, y + 1, True)
                    self.assertEqual((menu.selected, menu.group), (selected, group))
                app.draw()
                x, y, _, index = menu._targets[-1]
                app._handle_mouse(0, x + 1, y + 1, True)
                self.assertEqual(menu.selected, index)
                x, y, _, group = menu._group_targets[-1]
                app._handle_mouse(0, x + 1, y + 1, True)
                self.assertEqual(menu.group, group)
                self.assertTrue(app.engine.cmds.empty())

    def test_menu_pointer_requires_same_cell_buffer_even_when_size_matches(self):
        for size, other in (((40, 12), (124, 27)), ((124, 27), (40, 12))):
            for sizes in ((size,), (other, size)):
                with self.subTest(size=size, sizes=sizes):
                    app = self.app(size=size)
                    app.handle_key("/")
                    app.draw()
                    menu = app.overlay
                    targets = (menu._targets[-1], menu._group_targets[-1])
                    selected, group = menu.selected, menu.group
                    for resized in sizes:
                        app.scr.resize(resized)
                    # Exercise the widget directly, including callers that
                    # omit the optional size. Equal dimensions do not make
                    # the old rows visible in a replacement cell buffer.
                    for supplied_size in (None, size):
                        for x, y, _, _ in targets:
                            menu.click(x, y, supplied_size)
                            self.assertEqual((menu.selected, menu.group), (selected, group))
                    app.draw()
                    x, y, _, index = menu._targets[-1]
                    menu.click(x, y, size)
                    self.assertEqual(menu.selected, index)
                    x, y, _, group = menu._group_targets[-1]
                    menu.click(x, y, size)
                    self.assertEqual(menu.group, group)
                    self.assertTrue(app.engine.cmds.empty())

    def test_catalogue_reuses_unchanged_state_and_updates_visible_toggle_labels(self):
        app = self.app(mode="LIVE")
        app.state.peak_hold = False
        with patch("hog.app.navigation.feature_groups", wraps=navigation.feature_groups) as catalogue:
            app.handle_key("/")
            app.draw()
            app.draw()
            app.state.centre_mhz += 1
            app.draw()
            self.assertEqual(catalogue.call_count, 1)
            self.select(app, "Display", "p")
            app.state.peak_hold = True
            app.draw()
            self.assertEqual(app.overlay.action.label, "Disable peak hold")
            self.assertTrue(app.overlay.action.active)
            app.show_labels = False
            app.draw()
            self.select(app, "Display", "w")
            self.assertEqual(app.overlay.action.label, "Show labels")
            app.state.paused = True
            app.draw()
            self.select(app, "Session", "SPACE")
            self.assertEqual(app.overlay.action.label, "Resume reception")
            self.assertEqual(catalogue.call_count, 4)
        self.assertTrue(app.engine.cmds.empty())

    def test_catalogue_updates_decoder_and_audio_state(self):
        for profile, mode, group, field, key, label in (
            (C5_PROFILE, "BLE", "Decoders", "ble_hop", "t", "Stop channel hopping"),
            (AIOV2_PROFILE, "FM", "Audio", "fm_muted", "m", "Unmute audio"),
        ):
            with self.subTest(mode=mode):
                app = self.app(profile, mode=mode)
                setattr(app.state, field, False)
                app.handle_key("/")
                self.select(app, group, key)
                app.draw()
                setattr(app.state, field, True)
                app.draw()
                self.assertEqual(app.overlay.action.label, label)
                self.assertTrue(app.overlay.action.active)
                self.assertIn(label, app.scr.dump_text())
                self.assertTrue(app.engine.cmds.empty())


if __name__ == "__main__":
    unittest.main()
