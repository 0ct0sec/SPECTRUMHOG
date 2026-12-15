# SPDX-License-Identifier: GPL-3.0-or-later
"""Trigger editing, menu discovery and readouts on the normal LIVE screen."""
import math
import time
import unittest

from hog import actions
from hog.app import App
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE
from tools.ui_audit import make


class LiveTriggerUiTests(unittest.TestCase):
    def app(self, kind="c5/LIVE", size=(40, 12)):
        app = make(kind, size)
        self.addCleanup(app.scr.out.close)
        app.draw()
        app.toast = ""
        return app

    def send(self, app, *keys):
        for key in keys:
            app.handle_key(key)
        app.engine._drain_cmds()
        app.draw()
        return app.scr.dump_text()

    def test_edit_is_local_and_help_restores_it_without_arming(self):
        app = self.app()
        text = self.send(app, "F7", *"trigger", "ENTER")
        self.assertIn("SINGLE-SHOT TRIGGER", text)
        self.assertIn("Enter arm", text)
        self.assertIn("Esc cancel", text)
        level = math.ceil(app.state.live.max() + 3)
        self.assertEqual(app.panel.level, level)
        self.send(app, "UP", "PGDN", "h", "ESC")
        self.assertEqual(app.panel.level, level - 9)
        self.send(app, "HOME")
        self.assertEqual(app.panel.level, level)
        self.send(app, "DOWN", "PGUP", "ESC")
        self.assertIsNone(app.state.trigger_db)
        self.assertIsNone(app.panel)

    def test_live_trigger_reaches_every_iq_receiver_and_width(self):
        for profile in ("c5", "aio", "mt"):
            for size in ((40, 12), (80, 24), (124, 27)):
                with self.subTest(profile=profile, size=size):
                    app = self.app(profile + "/LIVE", size)
                    s = app.state
                    text = self.send(app, "!", "PGDN", "ENTER")
                    self.assertIn("ARMED -32 dB", text)
                    self.assertIn("-32 ▶", text)
                    self.assertIn("! trig", text)
                    self.assertFalse(s.paused)
                    db = s.live.copy()
                    db[10] = -12.34
                    with app.lock:
                        app.engine._publish_live(db, s.live_f0, s.live_f1, time.monotonic())
                    app.draw()
                    text = app.scr.dump_text()
                    self.assertIn("TRIGGERED -32 dB", text)
                    self.assertIn("-12.34 dB", text)
                    self.assertIn("Space resume", text)
                    self.assertIn("TRIGGERED -32 dB", self.send(app, "V"))
                    self.assertIn("ARMED -32 dB", self.send(app, "!", "ENTER"))
                    self.assertFalse(s.paused)
                    self.send(app, "!", "x")
                    self.assertIsNone(s.trigger_db)
                    self.assertFalse(s.paused)

    def test_no_trace_no_arm_and_mode_change_closes_editor(self):
        app = App(lambda: None, headless=True, size=(40, 12))
        self.addCleanup(app.scr.out.close)
        app.state.mode = "LIVE"
        self.assertIn("Waiting for a LIVE spectrum", self.send(app, "!", "UP", "ENTER"))
        self.assertIsNone(app.state.trigger_db)
        app.state.mode = "PANO"
        app.draw()
        self.assertIsNone(app.panel)

    def test_live_only_and_isolated_from_entry_search_and_other_panels(self):
        for profile in (AC1200_PROFILE, C5_PROFILE, AIOV2_PROFILE):
            for mode in profile.modes:
                for owner in ("main", "frequency", "feature_search", "signals"):
                    context = actions.Snapshot(profile, mode, owner)
                    self.assertEqual(actions.resolve(context, "!") is not None, mode == "LIVE" and owner == "main")


if __name__ == "__main__":
    unittest.main()
