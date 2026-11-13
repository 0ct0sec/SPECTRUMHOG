# SPDX-License-Identifier: GPL-3.0-or-later
"""Bracketed clipboard input edits one frequency without becoming commands."""
import io
import os
import threading
import unittest
from unittest.mock import Mock, patch

from hog.app import App, PASTE_END, PASTE_LIMIT
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE, C5_PROFILE
from hog.screen import Screen


class TerminalPasteTests(unittest.TestCase):
    def app(self, owner=None):
        app = App(lambda: None, headless=True, size=(40, 12))
        self.addCleanup(app.scr.out.close)
        app.state.profile = C5_PROFILE if owner == "vtx" else AIOV2_PROFILE
        configure_start(app.state, app.state.profile.default_band,
                        "ADSB" if owner == "airband" else "LIVE")
        if owner:
            app.open_overlay(owner)
            while not app.engine.cmds.empty():
                app.engine.cmds.get_nowait()
        return app

    def paste(self, app, payload):
        app._keybuf = b"\x1b[200~" + payload + PASTE_END
        event = app._pop_key(0)
        self.assertEqual(event, ("paste", payload))
        app.handle_key(event)

    def test_terminal_lifecycle_enables_and_disables_bracketed_paste(self):
        out = io.StringIO()
        screen = Screen(out=out)
        screen.enter()
        self.assertIn("\x1b[?2004h", out.getvalue())
        out.seek(0)
        out.truncate()
        screen.leave()
        self.assertIn("\x1b[?2004l", out.getvalue())

    def test_paste_inserts_at_cursor_without_submitting_in_every_editor(self):
        for owner, value, command in ((None, "98.5", "tune"),
                                      ("vtx", "5885", "tune"),
                                      ("airband", "121.5", "aircraft_comms")):
            with self.subTest(owner=owner):
                app = self.app(owner)
                app.handle_key("f")
                app.tune_entry = value[:1] + value[2:]
                app.handle_key("HOME")
                app.handle_key("RIGHT")
                panel = app.panel
                self.paste(app, (" \t" + value[1] + "\r\n").encode("ascii"))
                self.assertEqual((app.tune_entry, app.tune_cursor), (value, 2))
                self.assertIs(app.panel, panel)
                self.assertTrue(app.engine.cmds.empty())
                app.handle_key("ENTER")
                self.assertIsNone(app.tune_entry)
                self.assertEqual(list(app.engine.cmds.queue), [(command, (float(value),))])

    def test_invalid_paste_keeps_original_entry_cursor_and_persistent_error(self):
        for owner in (None, "vtx", "airband"):
            for payload in (b"98.5\nq", b"98.5\n121.5", b"", b" \n", b".",
                            b"nan", b"1e3", b"-98", b"98MHz", b"98\x00", b"\xff",
                            b"98\x1b", b"98\x03", b"98\x1b[21~", b"98\x1b[<0;5;5M"):
                with self.subTest(owner=owner, payload=payload):
                    app = self.app(owner)
                    app.handle_key("f")
                    app.tune_entry = "12"
                    app.handle_key("HOME")
                    self.paste(app, payload)
                    self.assertEqual((app.tune_entry, app.tune_cursor), ("12", 0))
                    self.assertEqual(app.tune_error, "Paste one frequency in MHz")
                    self.assertFalse(app.quit)
                    self.assertTrue(app.engine.cmds.empty())
                    with patch("time.monotonic", return_value=app.toast_until + 10):
                        app.draw()
                    self.assertIn("Paste one frequency in MHz", app.scr.dump_text())

    def test_paste_checks_combined_decimal_and_length_without_partial_insertion(self):
        for entry, payload in (("98.5", b".5"), ("12345678", b"1234")):
            with self.subTest(entry=entry):
                app = self.app()
                app.handle_key("f")
                app.tune_entry = entry
                self.paste(app, payload)
                self.assertEqual((app.tune_entry, app.tune_cursor), (entry, len(entry)))
                self.assertTrue(app.tune_error)
                self.assertTrue(app.engine.cmds.empty())

    def test_valid_paste_clears_validation_but_still_waits_for_enter(self):
        app = self.app()
        app.handle_key("f")
        app.handle_key("ENTER")
        self.assertTrue(app.tune_error)
        self.paste(app, b"98.5\n")
        self.assertEqual(app.tune_entry, "98.5")
        self.assertFalse(app.tune_error)
        self.assertFalse(app.toast)
        self.assertTrue(app.engine.cmds.empty())

    def test_pasted_shortcuts_are_ignored_outside_entry_and_in_panels(self):
        for owner in (None, "help", "features", "vtx", "airband"):
            with self.subTest(owner=owner):
                app = self.app(owner)
                panel = app.panel
                self.paste(app, b"q\n1234\x1b[21~\x03")
                self.assertIs(app.panel, panel)
                self.assertFalse(app.quit)
                self.assertIsNone(app.tune_entry)
                self.assertTrue(app.engine.cmds.empty())
                self.assertIn("Paste ignored", app.toast)

    def test_markers_and_payload_survive_every_read_split(self):
        raw = b"\x1b[200~98.5\r\n" + PASTE_END
        for cut in range(1, len(raw)):
            with self.subTest(cut=cut):
                app = self.app()
                app.fd = 42
                app._keybuf = raw[:cut]
                self.assertIsNone(app._pop_key(0))
                app._keybuf += raw[cut:] + b"q"
                self.assertEqual(app._pop_key(0), ("paste", b"98.5\r\n"))
                self.assertEqual(app._pop_key(0), "q")
                self.assertEqual(app._keybuf, b"")

    def test_partial_paste_opener_survives_terminal_timeout(self):
        start = b"\x1b[200~"
        for cut in range(2, len(start)):
            with self.subTest(cut=cut):
                app = self.app()
                app.handle_key("f")
                app.fd = 42
                app._keybuf = start[:cut]
                with patch("hog.app.select.select", return_value=([], [], [])):
                    self.assertIsNone(app._pop_key(0.03))
                self.assertEqual(app._keybuf, start[:cut])
                app._keybuf += start[cut:] + b"98.5\nq" + PASTE_END
                app.handle_key(app._pop_key(0))
                self.assertFalse(app.quit)
                self.assertEqual(app.tune_entry, "")
                self.assertTrue(app.engine.cmds.empty())
                self.assertEqual(app.tune_error, "Paste one frequency in MHz")

    def test_oversized_paste_discards_to_closing_marker_with_bounded_memory(self):
        app = self.app()
        app.handle_key("f")
        app.tune_entry = "98.5"
        app._keybuf = b"\x1b[200~"
        self.assertIsNone(app._pop_key(0))
        for _ in range(30):
            app._keybuf += b"q\n\x1b[21~\x03" * 500
            self.assertIsNone(app._pop_key(0))
            self.assertLessEqual(len(app._paste_data), PASTE_LIMIT)
            self.assertLess(len(app._paste_tail), len(PASTE_END))
            self.assertEqual(app._keybuf, b"")
        app._keybuf = PASTE_END + b"x"
        event = app._pop_key(0)
        self.assertEqual(event, ("paste", None))
        app.handle_key(event)
        self.assertEqual(app.tune_entry, "98.5")
        self.assertIn("too long", app.tune_error)
        self.assertFalse(app.quit)
        self.assertTrue(app.engine.cmds.empty())
        self.assertEqual(app._pop_key(0), "x")

    def test_chunked_pipe_input_and_eof_during_paste(self):
        app = self.app()
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        app.fd = read_fd
        try:
            os.write(write_fd, b"\x1b[200~98.")
            self.assertIsNone(app._read_key(0))
            os.write(write_fd, b"5\x1b[20")
            self.assertIsNone(app._read_key(0))
            os.write(write_fd, b"1~")
            self.assertEqual(app._read_key(0), ("paste", b"98.5"))
            os.write(write_fd, b"\x1b[200~unfinished\x1b[20")
            self.assertIsNone(app._read_key(0))
        finally:
            os.close(write_fd)
        self.assertEqual(app._read_key(0.1), "CTRL-C")
        self.assertIsNone(app._paste_data)
        self.assertEqual((app._keybuf, app._paste_tail), (b"", b""))

    def test_paste_remains_one_event_through_receiver_handoff_queue(self):
        app = self.app()
        done = threading.Event()
        app._receiver_request = done
        for key in ("f", ("paste", b"98.5\n"), "HOME", "RIGHT"):
            app.handle_key(key)
        self.assertIsNone(app.tune_entry)
        self.assertEqual(len(app._receiver_keys), 4)
        done.set()
        app._drain_receiver_keys()
        self.assertEqual((app.tune_entry, app.tune_cursor), ("98.5", 1))
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("ENTER")
        self.assertEqual(list(app.engine.cmds.queue), [("tune", (98.5,))])

    def test_splash_and_main_loop_route_paste_events_without_mouse_unpacking(self):
        app = self.app()
        app.headless = False
        app.engine = Mock()
        for name in ("_setup_tty", "_restore_tty", "splash", "draw"):
            setattr(app, name, Mock())
        app.scr.enter = Mock()
        app.scr.leave = Mock()
        app._read_key = Mock(side_effect=[("paste", b"q"), "f", ("paste", b"98.5\n"), None])
        app.run(frames=1)
        self.assertFalse(app.quit)
        self.assertEqual(app.tune_entry, "98.5")
        app.draw.assert_called_once_with()
        app.engine.post.assert_called_once_with("quit")


if __name__ == "__main__":
    unittest.main()
