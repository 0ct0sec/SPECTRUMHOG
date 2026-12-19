# SPDX-License-Identifier: GPL-3.0-or-later
"""Choosing and restoring a timed aircraft scan without opening a radio."""
import contextlib
import io
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from hog import actions, aircraft, aircraft_sources as sources, user_config
from hog.__main__ import main
from hog.app import App
from hog.engine import State, configure_start
from hog.radios import AIOV2_PROFILE


class ScanPickerTests(unittest.TestCase):
    def setUp(self):
        config = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=config))
        self.path = user_config.config_path("aircraft-source.json")
        self.enterContext(patch.object(sources, "executable", return_value="installed"))
        self.app = App(lambda: None, headless=True, size=(40, 12))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "ADSB")
        self.app._running = True
        self.app.gps_endpoint = None

    def press(self, *keys):
        for key in keys:
            self.app.handle_key(key)

    def launch(self, *args):
        app = Mock(state=State())
        with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), \
                patch("hog.app.App", return_value=app):
            self.assertEqual(main(["--radio", "aiov2", "--mode", "ADSB", "--no-wifi", *args]), 0)
        state = app.state
        return state.aircraft_source, state.aircraft_dwell_s, state.centre_mhz

    def test_arrow_preview_and_cancel_do_not_change_source(self):
        for size in ((40, 12), (68, 16), (124, 27)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.press("u")
                self.app.draw()
                frame = self.app.scr.dump_text()
                self.assertIn("Scan all", frame)
                self.assertIn("←→ dwell", frame)
                self.press("LEFT")
                self.assertEqual(self.app.panel.selected_item, "all")
                for seconds in (30, 60, 120, 10):
                    self.app.draw()
                    self.assertIn("%d s each" % seconds, self.app.scr.dump_text())
                    self.press("RIGHT")
                self.press("ESC")
                self.assertTrue(self.app.engine.cmds.empty())
                self.assertFalse(self.path.exists())

    def test_interactive_scan_restores_then_named_source_opts_out(self):
        self.app.headless = False
        self.press("u", "END", "LEFT", "ENTER")
        self.app.engine._drain_cmds()
        self.assertEqual(self.app.state.aircraft_dwell_s, 10)
        self.assertEqual(self.launch(), ("1090", 10, 1090))
        self.assertEqual(self.launch("--frames", "1"), ("1090", 0, 1090))
        self.assertEqual(self.launch("--aircraft-source", "uat"), ("uat", 0, 978))
        self.assertEqual(self.launch("--aircraft-source", "all"), ("1090", 30, 1090))
        self.assertEqual(sources.load_selection(), ("1090", 10))
        self.press("u")
        self.assertEqual(self.app.panel.selected_item, "all")
        self.assertEqual(self.app.panel.dwell, 10)
        self.press("RIGHT", "ESC")
        self.assertEqual(sources.load_selection(), ("1090", 10))
        self.assertTrue(self.app.engine.cmds.empty())
        self.press("u", "HOME", "DOWN", "ENTER")
        self.app.engine._drain_cmds()
        self.assertEqual(self.app.state.aircraft_dwell_s, 0)
        self.assertEqual(self.launch(), ("vdl2", 0, 136.8))

    def test_picker_marks_preferred_presets_and_keeps_the_tuned_marker(self):
        self.app.state.aircraft_dwell_s = 30
        self.app.state.aircraft_preferred = ("1090", "uat")
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.press("u")
                self.app.draw()
                frame = self.app.scr.dump_text()
                self.assertIn("last visit", frame)
                self.assertIn("+ UAT 978 MHz", frame)
                self.assertIn("+ sooner", frame)
                self.press("HOME")
                self.app.draw()
                self.assertIn("*+ ADS-B 1090 MHz", self.app.scr.dump_text())
                self.press("ESC")

    def test_edit_subset_cancel_save_reopen_and_hold(self):
        app = self.app
        app.headless = False
        self.press("u", "a", "DOWN", "SPACE", "DOWN", "SPACE", "LEFT")
        for size in ((40, 12), (68, 16), (124, 27)):
            app.scr.resize(size)
            app.draw()
            frame = app.scr.dump_text()
            self.assertIn("Scan 2/7  10 s each", frame)
            self.assertIn("Enter scan", frame)
            self.assertIn("[ ] *  ADS-B", frame)
            self.assertIn("[x]    VDL2", frame)
        self.press("ESC")
        self.assertFalse(self.path.exists())
        self.assertTrue(app.engine.cmds.empty())
        self.press("u", "a", "DOWN", "SPACE", "DOWN", "SPACE", "LEFT", "ENTER")
        app.engine._drain_cmds()
        members = ("vdl2", "acars")
        self.assertEqual(app.state.aircraft_scan_sources, members)
        self.assertEqual(sources.load_selection(with_members=True), ("vdl2", 10, members))
        self.assertEqual(self.launch(), ("vdl2", 10, 136.8))
        original = self.path.read_bytes()
        self.press("u")
        self.assertEqual(app.panel.selection, members)
        self.press("a", "RIGHT", "ESC")
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue(app.engine.cmds.empty())
        self.press("u", "HOME")
        app.draw()
        self.assertIn("Enter hold", app.scr.dump_text())
        self.press("ENTER")
        app.engine._drain_cmds()
        self.assertEqual(self.launch(), ("1090", 0, 1090))

    def test_reopening_before_decoder_ack_follows_the_last_request(self):
        self.press("u", "DOWN", "ENTER", "u")
        self.assertEqual(self.app.panel.selected_item, "vdl2")
        self.app.draw()
        self.assertIn("*  ADS-B 1090 MHz", self.app.scr.dump_text())
        self.press("ENTER", "u", "END", "LEFT", "ENTER", "u")
        self.assertEqual(self.app.panel.selected_item, "all")
        self.assertEqual(self.app.panel.dwell, 10)
        self.press("a", "HOME", "SPACE", "DOWN", "SPACE", "ENTER", "u")
        self.assertEqual(self.app.panel.selection, ("1090", "vdl2"))
        self.press("ENTER")
        self.app.engine._drain_cmds()
        self.assertEqual(self.app.state.aircraft_scan_sources, ("1090", "vdl2"))
        self.assertEqual(self.app.state.aircraft_dwell_s, 10)
        self.assertEqual(self.app.state.aircraft_source, "vdl2")
        self.assertFalse(self.path.exists())

    def test_empty_selection_cannot_start_and_one_checked_row_holds(self):
        self.press("u", "a", "ENTER")
        self.assertEqual(self.app.overlay_kind, "aircraft_source")
        self.assertTrue(self.app.engine.cmds.empty())
        self.press("DOWN", "SPACE", "DOWN", "ENTER")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("aircraft_source", ("vdl2",)))

    def test_click_source_hint_and_boxes_only_on_the_painted_screen(self):
        app = self.app
        app.draw()
        line = next(i for i, row in enumerate(app.scr.dump_text().splitlines()) if "u source" in row)
        column = app.scr.dump_text().splitlines()[line].index("u source")
        app._handle_mouse(0, column + 1, line + 1, True)
        self.assertEqual(app.overlay_kind, "aircraft_source")
        app.draw()
        x, y, _, _ = app.overlay._row_targets[1]
        app._handle_mouse(0, x + 7, y + 1, True)
        self.assertEqual(app.panel.selection, ("vdl2",))
        app._handle_mouse(0, x + 3, y + 1, True)
        self.assertEqual(app.panel.picked, set(sources.SOURCES) - {"vdl2"})
        app.scr.resize((80, 24))
        app._handle_mouse(0, x + 3, y + 1, True)
        self.assertNotIn("vdl2", app.panel.picked)
        self.press("ESC")
        app._handle_mouse(0, column + 1, line + 1, True)
        self.assertIsNone(app.panel)
        self.assertTrue(app.engine.cmds.empty())

    def test_source_search_finds_each_decoder_family(self):
        for label in sorted({source.label for source in sources.SOURCES.values()}):
            with self.subTest(label=label):
                self.press("F7", *label.lower())
                self.assertIn("aircraft.source", {item.identity for item in self.app.panel.view.actions})
                self.press("ESC")

    def test_details_show_actual_channels_and_restore_the_draft(self):
        self.press("F7", *"acars", "ENTER")
        self.assertEqual(self.app.overlay_kind, "aircraft_source")
        self.press("a", "DOWN", "SPACE", "DOWN", "SPACE", "i")
        self.app.draw()
        frame = self.app.scr.dump_text()
        for mhz in sources.SOURCES["acars"].channels:
            self.assertIn("%.3f" % mhz, frame)
        self.press("ESC", "END", "i")
        self.app.draw()
        frame = self.app.scr.dump_text()
        self.assertIn("2 selected", frame)
        self.assertIn("136.8 MHz", frame)
        self.assertIn("131.4 MHz", frame)
        self.press("ESC", "h", "ESC")
        self.assertEqual(self.app.panel.selection, ("vdl2", "acars"))
        self.assertTrue(self.app.engine.cmds.empty())

    def test_picker_reports_skip_reasons_and_rechecks_selected_helpers(self):
        app = self.app
        app.state.aircraft_failed_sources = ("vdl2",)
        with patch.object(sources, "executable", side_effect=lambda spec: spec.program != "acarsdec"):
            self.press("u", "DOWN", "DOWN", "DOWN", "DOWN")
            for size in ((40, 12), (68, 16), (74, 20), (124, 27)):
                app.scr.resize(size)
                app.draw()
                frame = app.scr.dump_text()
                for status in ("no fix", "failed", "missing"):
                    self.assertIn(status, frame)
            app.state.aircraft_receiver = (50, 20)
            app.draw()
            self.assertNotIn("no fix", app.scr.dump_text())
            self.press("a", "UP", "SPACE", "UP", "SPACE", "ENTER")
            self.assertTrue(app.engine.cmds.empty())
        self.press("ENTER")
        app.engine._drain_cmds()
        self.assertEqual(app.state.aircraft_scan_sources, ("acars", "acars-low"))
        self.assertFalse(app.state.aircraft_failed_sources)

    def test_failed_held_source_shows_retry_until_restarted(self):
        self.app.engine._aircraft_failed(RuntimeError("decoder exited"))
        self.press("u")
        self.assertEqual(self.app.panel.status["1090"], "failed")
        self.press("ESC", "7")
        self.app.engine._drain_cmds()
        self.press("u")
        self.assertEqual(self.app.panel.status["1090"], "")

    def test_airband_taking_the_receiver_keeps_replay_and_selection(self):
        self.app.headless = False
        self.app._aircraft_replay_at = 100
        self.press("u", "DOWN")
        self.app.state.aircraft_listen = True
        self.press("ENTER")
        self.assertFalse(self.path.exists())
        self.assertTrue(self.app.engine.cmds.empty())
        self.assertEqual(self.app._aircraft_replay_at, 100)
        self.assertEqual(self.app.overlay_kind, "aircraft_source")

    def test_queued_badge_view_change_prevents_saving_a_rejected_choice(self):
        app = self.app
        app.headless = False
        self.press("u", "DOWN")
        for command in (("receiver", "ac1200"), ("mode", "LIVE")):
            app.engine.post(*command)
            self.press("ENTER")
            self.assertFalse(self.path.exists())
            self.assertEqual(app.engine.cmds.qsize(), 1)
            app.engine._drain_cmds()
        self.assertEqual(app.state.mode, "LIVE")
        self.assertEqual(app.state.aircraft_source, "1090")

    def test_buffered_aircraft_entry_can_apply_a_source_before_mode_ack(self):
        self.app.state.mode = "PANO"
        self.press("7", "u", "DOWN", "ENTER")
        self.app.engine._drain_cmds()
        self.assertEqual(self.app.state.mode, "ADSB")
        self.assertEqual(self.app.state.aircraft_source, "vdl2")

    def test_badge_listen_and_close_ahead_of_picker_in_command_queue(self):
        app = self.app
        app.headless = False
        self.press("u", "DOWN")
        app.engine.post("aircraft_listen", True)
        self.press("ENTER")
        self.assertEqual(app.overlay_kind, "aircraft_source")
        self.assertFalse(self.path.exists())
        app.engine._drain_cmds()
        self.assertTrue(app.state.aircraft_listen)
        app.engine.post("aircraft_listen", False)
        self.press("ENTER")
        app.engine._drain_cmds()
        self.assertFalse(app.state.aircraft_listen)
        self.assertEqual(app.state.aircraft_source, "vdl2")
        self.assertEqual(sources.load_selection(), ("vdl2", 0))

    def test_acars_map_controls_follow_retained_addresses_and_replay(self):
        app, s = self.app, self.app.state
        app.scr.resize((124, 27))
        s.connected = True
        s.aircraft_receiver = (50, 20)
        fix = dict(hex="ABC123", seen=0, lat=50.1, lon=20.1, seen_pos=0)
        s.aircraft_snapshot = aircraft.Snapshot((fix,), 1, 100, 100, 1000, 90)

        def check_map(expected):
            app.draw()
            keys = {a.key for _, group in app._feature_groups() for a in group}
            self.assertEqual("m" in keys, expected)
            self.assertEqual("m list" in app.scr.dump_text().splitlines()[-1], expected)
            self.assertEqual(actions.resolve(actions.snapshot(app), "m") is not None, expected)

        with patch("time.monotonic", return_value=100) as clock:
            app.engine._apply("aircraft_source", ("acars",))
            s.aircraft_snapshot = aircraft.Snapshot((), 0, 100, 100, 1000, 100, "acars")
            check_map(True)
            app._aircraft_replay_at = 100
            check_map(False)
            app._aircraft_replay_at = None
            check_map(True)
            clock.return_value = 161
            check_map(False)

    def test_scan_can_skip_missing_preset_and_still_run_if_save_fails(self):
        self.app.headless = False
        with patch.object(sources, "executable", side_effect=lambda spec: spec.program == "readsb"):
            self.press("u", "DOWN", "ENTER")
        self.assertTrue(self.app.engine.cmds.empty())
        with patch.object(user_config, "write_json", side_effect=OSError):
            self.press("END", "ENTER")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("aircraft_source", ("all", 30)))
        self.assertIn("this run only", self.app.toast)

    def test_headless_scan_and_explicit_dwell_do_not_save(self):
        self.press("u", "END", "ENTER")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("aircraft_source", ("all", 30)))
        self.assertEqual(self.launch("--frames", "1", "--aircraft-source", "all",
                                     "--aircraft-dwell", "120"), ("1090", 120, 1090))
        self.assertFalse(self.path.exists())

    def test_invalid_scan_settings_use_default_without_rewriting(self):
        for seconds in (None, 0, True, 30.0, "30", 123):
            with self.subTest(seconds=seconds):
                user_config.write_json(self.path, {"source": "all", "dwell_s": seconds})
                self.assertEqual(self.launch(), ("1090", 0, 1090))
                with self.assertRaises(ValueError):
                    sources.load_selection()

    def test_invalid_scan_flags_fail_before_opening_the_receiver(self):
        for args in (["--aircraft-dwell", "30"],
                     ["--aircraft-source", "uat", "--aircraft-dwell", "30"],
                     ["--aircraft-source", "all", "--aircraft-dwell", "0"],
                     ["--aircraft-source", "all", "--frequency", "1090"]):
            with self.subTest(args=args), patch("hog.app.App") as app, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    main(["--radio", "aiov2", "--mode", "ADSB", "--frames", "1", *args])
                self.assertEqual(result.exception.code, 2)
                app.assert_not_called()
