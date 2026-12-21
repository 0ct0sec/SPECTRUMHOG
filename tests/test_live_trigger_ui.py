# SPDX-License-Identifier: GPL-3.0-or-later
"""Trigger editing, menu discovery and readouts on the normal LIVE screen."""
import math
import time
import unittest

import numpy as np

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
                    text = self.send(app, "V")
                    self.assertIn("TRIGGERED -32 dB", text)
                    self.assertIn("-32 ▶", text)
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

    def test_wire_limits_bound_initial_level_home_edits_and_engine_commands(self):
        for continuous, peak, low, high in ((False, 327.67, -327, 327), (True, 127.5, 0, 127)):
            with self.subTest(continuous=continuous):
                app = self.app()
                s = app.state
                s.continuous = continuous
                shape = (2, 256) if continuous else (s.nfft,)
                span = 10 if continuous else 80
                with app.lock:
                    app.engine._publish_live(np.full(shape, peak), 2437 - span / 2, 2437 + span / 2, time.monotonic())
                self.send(app, "!")
                self.assertEqual(app.panel.level, high)
                self.send(app, *(["PGDN"] * 70))
                self.assertEqual(app.panel.level, low)
                self.send(app, "HOME", "PGUP", "ENTER")
                self.assertEqual(s.trigger_db, high)
                for bad in (low - 1, high + 1):
                    app.engine._apply("trigger", (bad, s.live_measurement.key))
                    self.assertIn("Trigger level must be", s.error)
                    self.assertEqual(s.trigger_db, high)

    def test_trigger_waits_for_a_finite_peak_and_home_ignores_gaps(self):
        app = self.app()
        db = app.state.live_history[-1].db
        db[:] = np.nan
        self.assertIn("Waiting for a LIVE spectrum", self.send(app, "!"))
        self.send(app, "HOME", "ENTER")
        self.assertIsNone(app.state.trigger_db)
        db[24] = -32
        self.assertIn("Peak -32.0 dB", self.send(app))
        self.assertEqual(app.panel.level, -29)
        db[24] = np.inf
        self.send(app, "HOME")
        self.assertIsNone(app.state.trigger_db)

    def test_live_only_and_isolated_from_entry_search_and_other_panels(self):
        for profile in (AC1200_PROFILE, C5_PROFILE, AIOV2_PROFILE):
            for mode in profile.modes:
                for owner in ("main", "frequency", "feature_search", "signals"):
                    context = actions.Snapshot(profile, mode, owner)
                    self.assertEqual(actions.resolve(context, "!") is not None, mode == "LIVE" and owner == "main")


if __name__ == "__main__":
    unittest.main()
