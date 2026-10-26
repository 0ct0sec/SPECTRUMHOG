# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Terminal lifecycle, buffered input, and stable menu selections."""
import os
import signal
import tempfile
import termios
import unittest
from unittest.mock import Mock, patch

from hog.app import App


class AppTests(unittest.TestCase):
    def app(self):
        app = App(lambda: None, demo=True, size=(100, 32), headless=True)
        self.addCleanup(app.scr.out.close)
        return app

    def interactive_app(self):
        app = self.app()
        app.headless = False
        app.engine = Mock()
        app._setup_tty = Mock()
        app._restore_tty = Mock()
        app.scr.enter = Mock()
        app.scr.leave = Mock()
        app.splash = Mock()
        app.draw = Mock()
        return app

    def assert_stopped(self, app):
        app.engine.post.assert_any_call("quit")
        app.engine.join.assert_called_once_with(timeout=3.0)
        app._restore_tty.assert_called_once_with()

    def test_quit_keys_work_during_the_splash(self):
        for key in ("q", "CTRL-C", "F10"):
            with self.subTest(key=key):
                app = self.interactive_app()
                app._read_key = Mock(side_effect=[key])
                app.run(frames=1)
                self.assertTrue(app.quit)
                app.draw.assert_not_called()
                app._read_key.assert_called_once_with(0.05)
                app.scr.leave.assert_called_once_with()
                self.assert_stopped(app)

    def test_first_splash_key_opens_help(self):
        app = self.interactive_app()
        app._read_key = Mock(side_effect=["h", None])
        app.run(frames=1)
        self.assertEqual(app.overlay_kind, "help")
        self.assertIsNotNone(app.overlay)
        app.draw.assert_called_once_with()
        self.assert_stopped(app)

    def test_main_loop_quit_does_not_draw_or_drain_more_input(self):
        app = self.interactive_app()
        app._read_key = Mock(side_effect=["h", "CTRL-C"])
        app.run(frames=1)
        self.assertTrue(app.quit)
        self.assertEqual(app._read_key.call_count, 2)
        app.draw.assert_not_called()
        self.assert_stopped(app)

    def test_startup_failures_restore_the_terminal_and_stop_the_engine(self):
        for stage in ("setup", "enter", "splash"):
            with self.subTest(stage=stage):
                app = self.interactive_app()
                target = {"setup": app._setup_tty, "enter": app.scr.enter,
                          "splash": app.splash}[stage]
                target.side_effect = OSError(stage)
                with self.assertRaisesRegex(OSError, stage):
                    app.run(frames=1)
                self.assert_stopped(app)
                if stage == "setup":
                    app.scr.leave.assert_not_called()
                else:
                    app.scr.leave.assert_called_once_with()

    def test_failed_dump_still_restores_the_terminal(self):
        app = self.interactive_app()
        app._read_key = Mock(side_effect=["q"])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(OSError):
                app.run(frames=1, dump=directory)
        app.scr.leave.assert_called_once_with()
        self.assert_stopped(app)

    def test_failed_screen_cleanup_still_restores_tty_and_joins(self):
        app = self.interactive_app()
        app._read_key = Mock(side_effect=["q"])
        app.scr.leave.side_effect = OSError("output closed")
        with self.assertRaisesRegex(OSError, "output closed"):
            app.run(frames=1)
        self.assert_stopped(app)

    def test_headless_run_closes_its_owned_output(self):
        app = self.app()
        app.engine = Mock()
        with patch("hog.app.time.sleep"):
            app.run(frames=1)
        self.assertTrue(app.scr.out.closed)
        app.engine.post.assert_called_once_with("quit")
        app.engine.join.assert_called_once_with(timeout=3.0)

    def test_terminal_settings_and_existing_resize_handler_are_restored(self):
        app = self.app()
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        saved = termios.tcgetattr(slave)
        original_handler = signal.getsignal(signal.SIGWINCH)
        self.addCleanup(signal.signal, signal.SIGWINCH, original_handler)
        previous_handler = lambda *_: None
        signal.signal(signal.SIGWINCH, previous_handler)
        try:
            with patch("hog.app.sys.stdin") as stdin:
                stdin.fileno.return_value = slave
                app._setup_tty()
            self.assertNotEqual(termios.tcgetattr(slave), saved)
            self.assertIsNot(signal.getsignal(signal.SIGWINCH), previous_handler)
        finally:
            app._restore_tty()
        self.assertEqual(termios.tcgetattr(slave), saved)
        self.assertIs(signal.getsignal(signal.SIGWINCH), previous_handler)
        app._restore_tty()  # Cleanup is safe after a partial or finished setup.

    def test_wifi_selection_uses_the_network_shown_in_the_menu(self):
        app = self.app()
        first = ("aa:aa:aa:aa:aa:aa", 2412, -30, 20, "first")
        second = ("bb:bb:bb:bb:bb:bb", 5180, -40, 80, "second")
        app.state.aps = [first, second]
        app.open_overlay("aps")
        self.assertIn("first", app.overlay.lines[app.overlay.selected])
        app.state.aps = [second, first]
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("centre", (2412.0,)))
        self.assertTrue(app.engine.cmds.empty())

    def test_split_mouse_packet_keeps_the_following_key(self):
        app = self.app()
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        app.fd = read_fd
        os.write(write_fd, b"\x1b[<0;10;")
        self.assertIsNone(app._read_key(0))
        os.write(write_fd, b"5Mq")
        self.assertEqual(app._read_key(0.1), ("mouse", 0, 10, 5, True))
        self.assertEqual(app._read_key(0), "q")

    def test_incomplete_mouse_packet_does_not_swallow_quit_or_new_escape(self):
        for suffix, expected in ((b"q", "q"), (b"\x03", "CTRL-C"),
                                 (b"\x1b[A", "UP")):
            with self.subTest(suffix=suffix):
                app = self.app()
                app._keybuf = b"\x1b[<0;10;" + suffix
                self.assertEqual(app._pop_key(0), expected)
                self.assertEqual(app._keybuf, b"")

    def test_incomplete_mouse_packet_expires_after_waiting(self):
        app = self.app()
        app.fd = 42
        app._keybuf = b"\x1b[<0;10;"
        with patch("hog.app.select.select", return_value=([], [], [])):
            self.assertIsNone(app._pop_key(0.03))
        self.assertEqual(app._keybuf, b"")


if __name__ == "__main__":
    unittest.main()
