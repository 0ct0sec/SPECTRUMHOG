# SPDX-License-Identifier: GPL-3.0-or-later
"""Action feedback remains readable without hiding panel controls."""
import unittest
from unittest.mock import patch

import numpy as np

from hog.app import App
from hog.aircraft import Snapshot
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class NoticeTests(unittest.TestCase):
    def app(self, size=(40, 12)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", "ADSB")
        return app

    def test_statistics_reset_feedback_survives_the_open_panel(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                app.open_overlay("aircraft_stats")
                app.handle_key("x")
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("Aircraft statistics reset", text)
                self.assertIn("Esc close", text)
                self.assertIn("x reset", text)
                self.assertEqual(app.overlay_kind, "aircraft_stats")

    @patch("time.monotonic", return_value=1000)
    def test_feedback_preserves_panel_content_and_controls(self, _clock):
        for size in ((40, 12), (80, 24), (124, 27)):
            for kind in ("features", "help", "log", "radio", "aircraft"):
                with self.subTest(size=size, kind=kind):
                    app = self.app(size)
                    if kind == "aircraft":
                        app.state.aircraft_snapshot = Snapshot(({"hex": "ABC123", "seen": 0},), 1, 1000)
                    app.open_overlay(kind)
                    self.assertEqual(app.overlay_kind, kind)
                    app.draw()
                    before = app.scr.dump_text().split("\n")
                    app.say("Receiver action complete", log=False)
                    app.draw()
                    after = app.scr.dump_text().split("\n")
                    changed = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
                    self.assertEqual(changed, [size[1] - (2 if kind == "aircraft" else 1)])
                    self.assertIn("Receiver action complete", after[changed[0]])
                    with patch("time.monotonic", return_value=app.toast_until + 1):
                        app.draw()
                    self.assertNotIn("Receiver action complete", app.scr.dump_text())

    def test_expired_and_replaced_notices_remain_complete_in_event_log(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                configure_start(app.state, "fm", "LIVE")
                message = "Receiver disconnected while waiting for a complete spectrum. " * 4
                with patch("time.strftime", return_value="12:34:56"):
                    app.say(message)
                    app.draw()
                    app.draw()
                    app.say("Another action completed")
                self.assertEqual(list(app.state.log), [
                    "12:34:56 UI: " + message, "12:34:56 UI: Another action completed"])
                with patch("time.monotonic", return_value=app.toast_until + 1):
                    app.handle_key("l")
                    app.draw()
                    self.assertEqual(app.overlay_kind, "log")
                    # Wrapping keeps the complete message, including the tail
                    # that a compact transient notice cannot display.
                    self.assertEqual(" ".join(app.overlay.lines).split(),
                                     " ".join(app.state.log).split())
                    self.assertTrue(all(len(line) <= app.overlay.width - 4 for line in app.overlay.lines))

    def test_new_notice_preserves_paused_log_until_follow_resumes(self):
        app = self.app()
        app.state.log.extend("Receiver event %03d" % i for i in range(200))
        app.open_overlay("log")
        app.draw()
        app.handle_key("HOME")
        app.draw()
        frozen = list(app.overlay.lines)
        app.say("Settings changed")
        app.draw()
        self.assertEqual(app.overlay.lines, frozen)
        self.assertEqual(len(app.state.log), 200)
        with patch("time.monotonic", return_value=app.toast_until + 1):
            app.handle_key("END")
            app.draw()
        self.assertIn("UI: Settings changed", app.scr.dump_text())
        self.assertIn("Following latest", app.scr.dump_text())

    def test_receiver_error_is_retained_without_echoing_its_latest_log_entry(self):
        message = "Receiver command timed out"
        for previous in (None, message, "error: " + message, "Aircraft decoder: " + message,
                         "FM audio: " + message, "Audio recording: " + message):
            with self.subTest(previous=previous):
                app = self.app()
                configure_start(app.state, "fm", "LIVE")
                app.state.connected = True
                app.state.error = message
                if previous:
                    app.engine.log(previous)
                app.draw()
                app.draw()
                self.assertEqual(len(app.state.log), 1)
                self.assertTrue(app.state.log[-1].endswith(message))
                self.assertEqual(app.toast, message)

    def test_long_main_feedback_wraps_and_keeps_frame_and_controls_intact(self):
        app = self.app()
        configure_start(app.state, "fm", "LIVE")
        message = "Receiver disconnected while waiting for a complete spectrum; reconnecting now."
        app.say(message)
        app.draw()
        rows = app.scr.dump_text().splitlines()
        self.assertEqual(" ".join(row[2:-2].strip() for row in rows[2:5]), message)
        self.assertTrue(all((row[0], row[-1]) == ("║", "║") for row in rows[2:5]))
        self.assertIn("h Help", rows[0])
        self.assertIn("Space pause", rows[-1])
        app.say("x" * 300)
        app.draw()
        self.assertTrue(app.scr.dump_text().splitlines()[4][2:-2].rstrip().endswith("..."))
        app.open_overlay("features")
        app.draw()
        self.assertTrue(app.scr.dump_text().splitlines()[-1].rstrip().endswith("..."))

    def test_clicking_feedback_does_not_tune_the_hidden_spectrum(self):
        app = self.app()
        configure_start(app.state, "fm", "LIVE")
        app.state.live = np.full(1024, -60.0)
        app.state.live_f0, app.state.live_f1 = 97, 99
        app.say("Receiver settings applied; waiting for the next complete spectrum")
        app.draw()
        self.assertIsNotNone(app._plot)
        for button in (0, 32, 64, 65):
            app._handle_mouse(button, 20, 3, True)
        app._flush_pointer_tune()
        self.assertTrue(app.engine.cmds.empty())
        with patch("time.monotonic", return_value=app.toast_until + 1):
            app.draw()
        app._handle_mouse(0, 20, 3, True)
        app._flush_pointer_tune()
        self.assertEqual(app.engine.cmds.get_nowait()[0], "centre")

    def test_long_notices_get_reading_time_and_explicit_longer_duration_survives(self):
        app = self.app()
        with patch("time.monotonic", return_value=100):
            app.say("Done")
            self.assertEqual(app.toast_until, 102)
            app.say("A long receiver status message. " * 5)
            self.assertEqual(app.toast_until, 106)
            app.say("Done", seconds=10)
            self.assertEqual(app.toast_until, 110)


if __name__ == "__main__":
    unittest.main()
