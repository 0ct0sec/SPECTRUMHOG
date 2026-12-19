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
