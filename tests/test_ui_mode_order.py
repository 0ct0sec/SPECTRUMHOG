# SPDX-License-Identifier: GPL-3.0-or-later
"""Buffered input follows requested modes until the engine acknowledges them."""
import unittest
from unittest.mock import patch

from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class ModeInputOrderTests(unittest.TestCase):
    def app(self, mode="LIVE", frequency=None):
        app = App(lambda: None, headless=True, size=(40, 12))
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", mode)
        if frequency is not None:
            app.state.centre_mhz = frequency
        return app

    def test_buffered_aircraft_exit_then_frequency_entry_keeps_all_digits(self):
        for key, mode, frequency in (("3", "LIVE", 145.5), ("ESC", "LIVE", 145.5),
                                     ("1", "PANO", 145.5), ("2", "PANO", 145.5),
                                     ("TAB", "PANO", 145.5), ("4", "FM", 99.7),
                                     ("5", "NFM", 145.5), ("6", "AM", 145.5),
                                     ("j", "FM", 99.7), ("k", "FM", 99.7)):
            with self.subTest(key=key):
                app = self.app("ADSB")
                for value in (key, "f", *str(frequency), "ENTER"):
                    app.handle_key(value)
                app.engine._drain_cmds()
                self.assertEqual((app.state.mode, app.state.centre_mhz), (mode, frequency))
                self.assertEqual(app._aircraft_filter, "all")
                self.assertIsNone(app.tune_entry)

    def test_buffered_aircraft_entry_routes_local_controls_to_aircraft(self):
        app = self.app()
        for key in ("7", "f", "m", "+", "ENTER"):
            app.handle_key(key)
        app.engine._drain_cmds()
        self.assertEqual(app.state.mode, "ADSB")
        self.assertEqual(app._aircraft_filter, "positioned")
        self.assertTrue(app._aircraft_map_mode)
        self.assertLess(app._aircraft_range, 50)
        self.assertIsNone(app.tune_entry)
        self.assertEqual(app.state.fm_volume, 0.5)

    def test_round_trip_waits_for_the_last_receipt_even_when_modes_match(self):
        for start, first, last in (("LIVE", "7", "3"), ("ADSB", "3", "7")):
            with self.subTest(start=start):
                app = self.app(start)
                app.handle_key(first)
                app.handle_key(last)
                # The last request matches state before either command runs.
                self.assertEqual(app._input_mode(), start)
                apply = app.engine._apply
                observed = []

                def with_interleaved_input(command, args):
                    changed = apply(command, args)
                    if not observed:
                        observed.append(app.state.mode)
                        self.assertNotEqual(app.state.mode, start)
                        app.handle_key("f")
                    return changed

                with patch.object(app.engine, "_apply", side_effect=with_interleaved_input):
                    app.engine._drain_cmds()
                self.assertTrue(observed)
                self.assertEqual(app.state.mode, start)
                self.assertEqual(app.tune_entry, "" if start == "LIVE" else None)
                self.assertEqual(app._aircraft_filter, "all" if start == "LIVE" else "positioned")

    def test_rejected_voice_entry_returns_input_to_the_actual_mode(self):
        app = self.app("LIVE", 7.1)
        app.handle_key("5")
        self.assertEqual(app._input_mode(), "NFM")
        app.engine._drain_cmds()
        self.assertIn("29.05 to 1740 MHz", app.state.error)
        self.assertEqual(app._input_mode(), "LIVE")
        app.handle_key("f")
        self.assertEqual(app.tune_entry, "")

    def test_airband_entry_survives_a_draw_before_the_mode_command_runs(self):
        app = self.app()
        app.handle_key("7")
        app.handle_key("L")
        app.draw()
        self.assertEqual(app.overlay_kind, "airband")
        self.assertIsNotNone(app.overlay)
        self.assertEqual(app.state.mode, "LIVE")
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(app.state.mode, "ADSB")
        self.assertTrue(app.state.aircraft_listen)
        self.assertEqual(app.overlay_kind, "airband")
        self.assertIsNotNone(app.overlay)

    def test_mouse_wheel_after_aircraft_exit_tunes_the_requested_live_view(self):
        app = self.app("ADSB")
        app.handle_key("3")
        app._handle_mouse(64, 10, 6, True)
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 1090.01)

    def test_feature_menu_does_not_execute_an_old_label_in_the_pending_mode(self):
        app = self.app()
        app.handle_key("7")
        app.handle_key("/")
        receiver = next(index for index, (name, _) in enumerate(app.overlay.groups) if name == "Receiver")
        app.overlay.change_group(receiver - app.overlay.group)
        self.assertTrue(any(action.key == "f" for action in app.overlay.actions))
        app.handle_key("f")
        self.assertIsNotNone(app.overlay)
        self.assertIsNone(app.tune_entry)
        self.assertEqual(app._aircraft_filter, "all")
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(app._feature_context, ("aiov2", "ADSB"))

    def test_tab_round_trip_keeps_aircraft_filter_context(self):
        app = self.app("ADSB")
        for key in ("TAB", "7", "f"):
            app.handle_key(key)
        app.engine._drain_cmds()
        self.assertEqual(app.state.mode, "ADSB")
        self.assertEqual(app._aircraft_filter, "positioned")
        self.assertIsNone(app.tune_entry)

    def test_seek_from_voice_keeps_the_existing_mode_context(self):
        app = self.app("NFM", 145.5)
        app.handle_key("k")
        self.assertEqual(app._input_mode(), "NFM")
        app.engine._drain_cmds()
        self.assertEqual(app._input_mode(), "NFM")

    def test_command_receipt_finishes_only_after_processing_including_noop_and_failure(self):
        app = self.app()
        for mode in ("LIVE", "ADSB", "BLE"):
            with self.subTest(mode=mode):
                done = app.engine.post("mode", mode)
                self.assertFalse(done.is_set())
                app.engine._drain_cmds()
                self.assertTrue(done.is_set())
        self.assertEqual(app.state.mode, "ADSB")
        self.assertIn("does not support BLE", app.state.error)
        done = app.engine.post("mode", "LIVE")
        with patch.object(app.engine, "_apply", side_effect=RuntimeError("unexpected failure")):
            with self.assertRaisesRegex(RuntimeError, "unexpected failure"):
                app.engine._drain_cmds()
        self.assertTrue(done.is_set())


if __name__ == "__main__":
    unittest.main()
