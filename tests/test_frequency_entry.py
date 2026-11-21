# SPDX-License-Identifier: GPL-3.0-or-later
"""Rejected MHz stays editable and cannot dispatch main-view shortcuts."""
import unittest
from unittest.mock import patch

from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class FrequencyEntryTests(unittest.TestCase):
    def app(self, owner=None, size=(40, 12)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = C5_PROFILE if owner == "vtx" else AIOV2_PROFILE
        configure_start(app.state, app.state.profile.default_band,
                        "ADSB" if owner == "airband" else "LIVE")
        if owner:
            app.open_overlay(owner)
            while not app.engine.cmds.empty():
                app.engine.cmds.get_nowait()
        app.handle_key("f")
        return app

    def test_rejected_entry_stays_editable_and_correction_posts_once(self):
        for owner, invalid, valid, command in (
            (None, "9999", "98.5", "tune"),
            ("vtx", "433", "5885", "tune"),
            ("airband", "28.9", "121.5", "aircraft_comms"),
        ):
            with self.subTest(owner=owner):
                app = self.app(owner)
                panel = app.panel
                for key in invalid:
                    app.handle_key(key)
                app.handle_key("ENTER")
                self.assertEqual(app.tune_entry, invalid)
                self.assertTrue(app.tune_error)
                self.assertTrue(app.engine.cmds.empty())
                # Digits after rejection belong to the input, never modes or
                # saved channels. Backspace can correct the original value.
                app.handle_key("1")
                self.assertEqual(app.tune_entry, invalid + "1")
                self.assertFalse(app.tune_error)
                self.assertTrue(app.engine.cmds.empty())
                for _ in range(len(invalid) + 1):
                    app.handle_key("BACKSPACE")
                for key in valid:
                    app.handle_key(key)
                app.handle_key("ENTER")
                self.assertIsNone(app.tune_entry)
                self.assertFalse(app.tune_error)
                self.assertIs(app.panel, panel)
                self.assertEqual(list(app.engine.cmds.queue), [(command, (float(valid),))])

    def test_empty_decimal_and_nonfinite_values_remain_modal_until_cancelled(self):
        for owner in (None, "vtx", "airband"):
            for invalid in ("", ".", "nan", "inf"):
                with self.subTest(owner=owner, invalid=invalid):
                    app = self.app(owner)
                    panel = app.panel
                    # Nonfinite values also exercise the tuning helper's guard;
                    # ordinary keyboard input already excludes their letters.
                    app.tune_entry = invalid
                    app.handle_key("ENTER")
                    self.assertEqual(app.tune_entry, invalid)
                    self.assertTrue(app.tune_error)
                    self.assertTrue(app.engine.cmds.empty())
                    app.handle_key("q")
                    self.assertFalse(app.quit)
                    self.assertEqual(app.tune_entry, invalid)
                    app.handle_key("ESC")
                    self.assertIsNone(app.tune_entry)
                    self.assertFalse(app.tune_error)
                    self.assertIs(app.panel, panel)
                    app.handle_key("f")
                    self.assertEqual(app.tune_entry, "")
                    self.assertFalse(app.tune_error)

    def test_audio_limits_keep_rejected_dials_editable(self):
        for mode, invalid, valid in (
            ("FM", "145", "98.5"),
            ("AM", "7.1", "121.5"),
            ("NFM", "28.9", "145.5"),
            ("USB", "0.1", "7.1"),
            ("USB", "28.7999999", "28.799999"),
            ("LSB", "28.8", "29.05"),
            ("CW", "29.049999", "7.1"),
        ):
            with self.subTest(mode=mode, invalid=invalid):
                app = self.app()
                app.state.mode = mode
                app.tune_entry = invalid
                app.handle_key("ENTER")
                self.assertEqual(app.tune_entry, invalid)
                self.assertTrue(app.tune_error)
                self.assertTrue(app.engine.cmds.empty())
                app.handle_key("CTRL-U")
                for key in valid:
                    app.handle_key(key)
                app.handle_key("ENTER")
                self.assertIsNone(app.tune_entry)
                self.assertFalse(app.tune_error)
                self.assertEqual(list(app.engine.cmds.queue), [("tune", (float(valid),))])

    def test_audio_validation_follows_queued_mode_changes(self):
        for current, requested, value, accepted in (
            ("LIVE", "USB", "28.8", False),
            ("USB", "LIVE", "28.8", True),
        ):
            with self.subTest(current=current, requested=requested):
                app = self.app()
                app.state.mode = current
                app._post_mode(requested)
                app.tune_entry = value
                app.handle_key("ENTER")
                self.assertEqual(app.tune_entry, None if accepted else value)
                expected = [("mode", (requested,))]
                if accepted:
                    expected.append(("tune", (float(value),)))
                self.assertEqual(list(app.engine.cmds.queue), expected)

    def test_audio_validation_allows_tuning_another_receiver(self):
        app = self.app()
        app.state.mode = "USB"
        app.state.receiver_profiles = (AIOV2_PROFILE, C5_PROFILE)
        app.tune_entry = "2437"
        app.handle_key("ENTER")
        self.assertIsNone(app.tune_entry)
        self.assertFalse(app.tune_error)
        self.assertEqual(list(app.engine.cmds.queue), [("tune", (2437.0,))])

    def test_validation_and_input_remain_visible_after_toast_expires(self):
        for owner, value, error, prompt in (
            (None, "9999", "9999 MHz is outside the receiver", "9999_ MHz"),
            ("vtx", "433", "433 MHz is outside the receiver", "433_ MHz"),
            ("airband", "28.9", "airband audio tunes 29.05", "MHz 28.9_"),
        ):
            for size in ((40, 12), (80, 24), (124, 27)):
                with self.subTest(owner=owner, size=size):
                    app = self.app(owner, size)
                    app.tune_entry = value
                    app.handle_key("ENTER")
                    # The disconnected state and expired toast must not hide a
                    # correction prompt. No receiver is required for validation.
                    with patch("time.monotonic", return_value=app.toast_until + 10):
                        app.draw()
                    rendered = app.scr.dump_text()
                    self.assertIn(error, rendered)
                    self.assertIn(prompt, rendered)
                    self.assertIn("Esc Cancel", rendered)
                    self.assertIn("Enter tune", rendered)
                    self.assertTrue(app.engine.cmds.empty())

    def test_airband_inline_help_keeps_frequency_validation_visible(self):
        app = self.app("airband")
        app._airband_help = True
        app.tune_entry = "28.9"
        app.handle_key("ENTER")
        app.draw()
        self.assertIn("airband audio tunes 29.05", app.scr.dump_text())
        self.assertIn("MHz 28.9_", app.scr.dump_text())
        app.handle_key("BACKSPACE")
        self.assertEqual(app.tune_entry, "28.")
        self.assertFalse(app.tune_error)
        self.assertNotIn("airband audio tunes", app.toast)

    def test_ctrl_u_clears_rejected_entry_and_preserves_its_owner(self):
        for owner, invalid, valid, command in (
            (None, "9999", "98.5", "tune"),
            ("vtx", "433", "5885", "tune"),
            ("airband", "28.9", "121.5", "aircraft_comms"),
        ):
            with self.subTest(owner=owner):
                app = self.app(owner)
                panel = app.panel
                app.tune_entry = invalid
                app.handle_key("ENTER")
                self.assertTrue(app.tune_error)
                # Exercise the terminal byte as well as the shared editor.
                app._keybuf = b"\x15"
                app.handle_key(app._pop_key(0))
                self.assertEqual(app.tune_entry, "")
                self.assertFalse(app.tune_error)
                self.assertFalse(app.toast)
                self.assertIs(app.panel, panel)
                self.assertTrue(app.engine.cmds.empty())
                for key in valid:
                    app.handle_key(key)
                app.handle_key("ENTER")
                self.assertIsNone(app.tune_entry)
                self.assertEqual(list(app.engine.cmds.queue), [(command, (float(valid),))])

    def test_ctrl_u_is_safe_on_empty_entry_and_ignored_outside_entry(self):
        for owner in (None, "vtx", "airband"):
            with self.subTest(owner=owner):
                app = self.app(owner)
                panel = app.panel
                app.handle_key("CTRL-U")
                self.assertEqual(app.tune_entry, "")
                app.handle_key("ESC")
                app.handle_key("CTRL-U")
                self.assertIsNone(app.tune_entry)
                self.assertIs(app.panel, panel)
                self.assertTrue(app.engine.cmds.empty())

    def test_frequency_keybar_advertises_clear_at_every_size(self):
        for owner in (None, "vtx", "airband"):
            for size in ((40, 12), (80, 24), (124, 27)):
                with self.subTest(owner=owner, size=size):
                    app = self.app(owner, size=size)
                    app.draw()
                    self.assertIn("Ctrl-U clear", app.scr.dump_text())

    def test_wrapped_validation_covers_underlying_connection_message(self):
        app = self.app()
        app.tune_entry = "99999999"
        app.handle_key("ENTER")
        app.draw()
        row = "".join(cell[0] for cell in app.scr.cells[4])
        self.assertEqual(row[2:-2].strip(), "receiver")
        self.assertIn("99999999 MHz is outside the", app.scr.dump_text())

    def test_cursor_edits_in_place_and_only_enter_tunes(self):
        for owner, value, command in ((None, "98.5", "tune"),
                                      ("vtx", "5885", "tune"),
                                      ("airband", "121.5", "aircraft_comms")):
            with self.subTest(owner=owner):
                app = self.app(owner)
                panel = app.panel
                for digit in value:
                    app.handle_key(digit)
                app.handle_key("HOME")
                app.handle_key("RIGHT")
                app.handle_key("DELETE")
                self.assertEqual(app.tune_entry, value[:1] + value[2:])
                self.assertEqual(app.tune_cursor, 1)
                app.handle_key(value[1])
                app.handle_key("LEFT")
                app.handle_key("BACKSPACE")
                self.assertEqual(app.tune_entry, value[1:])
                self.assertEqual(app.tune_cursor, 0)
                app.handle_key(value[0])
                self.assertEqual(app.tune_entry, value)
                self.assertEqual(app.tune_cursor, 1)
                self.assertIs(app.panel, panel)
                self.assertTrue(app.engine.cmds.empty())
                app.handle_key("ENTER")
                self.assertIsNone(app.tune_entry)
                self.assertEqual(list(app.engine.cmds.queue), [(command, (float(value),))])

    def test_cursor_and_erase_boundaries_preserve_validation_until_edit(self):
        for owner in (None, "vtx", "airband"):
            with self.subTest(owner=owner):
                app = self.app(owner)
                app.tune_entry = "9999"
                app.handle_key("ENTER")
                error = app.tune_error
                for key in ("END", "RIGHT", "DELETE"):
                    app.handle_key(key)
                    self.assertEqual((app.tune_entry, app.tune_cursor), ("9999", 4))
                    self.assertEqual(app.tune_error, error)
                for key in ("HOME", "LEFT", "BACKSPACE"):
                    app.handle_key(key)
                    self.assertEqual((app.tune_entry, app.tune_cursor), ("9999", 0))
                    self.assertEqual(app.tune_error, error)
                app.handle_key("DELETE")
                self.assertEqual((app.tune_entry, app.tune_cursor), ("999", 0))
                self.assertFalse(app.tune_error)
                self.assertTrue(app.engine.cmds.empty())

    def test_caret_is_visible_in_each_editor_at_every_size(self):
        for owner in (None, "vtx", "airband"):
            for size in ((40, 12), (80, 24), (124, 27)):
                with self.subTest(owner=owner, size=size):
                    app = self.app(owner, size)
                    app.tune_entry = "121.5"
                    app.handle_key("HOME")
                    app.handle_key("RIGHT")
                    app.draw()
                    self.assertIn("1_21.5", app.scr.dump_text())
                    app.handle_key("END")
                    app.draw()
                    self.assertIn("121.5_", app.scr.dump_text())

    def test_clear_cancel_and_replacement_reset_cursor(self):
        app = self.app()
        app.tune_entry = "123.5"
        app.handle_key("HOME")
        app.handle_key("CTRL-U")
        self.assertEqual((app.tune_entry, app.tune_cursor), ("", 0))
        app.handle_key("8")
        self.assertEqual((app.tune_entry, app.tune_cursor), ("8", 1))
        app.handle_key("ESC")
        app.handle_key("f")
        self.assertEqual((app.tune_entry, app.tune_cursor), ("", 0))
        app.tune_entry = "98.5"
        self.assertEqual(app.tune_cursor, 4)

    def test_delete_sequence_is_atomic_and_inert_outside_entry(self):
        app = self.app()
        app.tune_entry = "98.5"
        app.handle_key("HOME")
        app._keybuf = b"\x1b[3~"
        key = app._pop_key(0)
        self.assertEqual(key, "DELETE")
        self.assertEqual(app._keybuf, b"")
        app.handle_key(key)
        self.assertEqual(app.tune_entry, "8.5")
        app.handle_key("ESC")
        app.handle_key(key)
        self.assertIsNone(app.tune_entry)
        self.assertIsNone(app.panel)
        self.assertTrue(app.engine.cmds.empty())


if __name__ == "__main__":
    unittest.main()
