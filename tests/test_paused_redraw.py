# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the terminal's frame deadlines with a clock and no receiver."""
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.app import App


class PausedRedrawTests(unittest.TestCase):
    def app(self, mode="LIVE"):
        app = App(lambda: None, size=(124, 27), headless=True)
        self.addCleanup(app.scr.out.close)
        app.headless = False
        app.engine = Mock()
        app._setup_tty = app._restore_tty = app.splash = Mock()
        app.state.connected = app.state.paused = True
        app.state.mode = mode
        return app

    def draws(self, app, frames=3, fps=8, events=()):
        # Leave the splash immediately. Later events can wake select early.
        pending = [] if app.headless else [(0.0, "CTRL-L"), *events]
        now = 0.0
        times = []
        draw = app.draw

        def wait(timeout):
            nonlocal now
            deadline = now + timeout
            while pending and pending[0][0] <= deadline:
                now, event = pending.pop(0)
                if not callable(event):
                    return event
                event()  # A state change does not wake the terminal input wait.
            now = deadline

        def paint():
            times.append(round(now, 4))
            draw()

        app._read_key = wait
        app.draw = paint
        with patch("hog.app.time.monotonic", side_effect=lambda: now), patch("hog.app.time.sleep", side_effect=wait):
            app.run(frames=frames, fps=fps)
        return times

    def test_idle_ages_refresh_once_a_second_without_speeding_up_slower_rates(self):
        for mode in ("LIVE", "PANO"):
            with self.subTest(mode=mode):
                self.assertEqual(self.draws(self.app(mode), fps=12), [0, 1, 2])
                self.assertEqual(self.draws(self.app(mode), fps=0.5), [0, 2, 4])

    def test_input_repaints_immediately_and_allows_queued_commands_one_more_tick(self):
        for key in ("CTRL-L", ("mouse", 0, 10, 5, True)):
            with self.subTest(key=key):
                self.assertEqual(self.draws(self.app(), frames=4, events=[(0.1875, key)]),
                                 [0, 0.1875, 0.3125, 1.3125])

    def test_resize_and_engine_resume_are_seen_at_the_normal_cadence(self):
        app = self.app()
        events = [(0.125, lambda: setattr(app, "resized", True)),
                  (0.5, lambda: setattr(app.state, "paused", False))]
        with patch("hog.screen.os.get_terminal_size", return_value=(80, 24)):
            self.assertEqual(self.draws(app, frames=5, events=events), [0, 0.125, 0.25, 0.5, 0.625])
        self.assertEqual((app.scr.w, app.scr.h), (80, 24))

    def test_animated_about_panel_keeps_the_requested_cadence(self):
        self.assertEqual(self.draws(self.app(), frames=4, events=[(0.25, "F4")]), [0, 0.25, 0.375, 0.5])

    def test_final_waterfall_row_keeps_its_deadline_and_timestamp(self):
        app = self.app()
        app.state.live = np.full(512, -60.0)
        app.state.live_f0, app.state.live_f1 = 2400.0, 2480.0
        events = [(0.125, lambda: setattr(app.state, "wf_acc", app.state.live))]
        self.assertEqual(self.draws(app, events=events), [0, 0.125, 0.25])
        self.assertEqual(app.wf.count, 1)
        self.assertEqual(app.wf.age_at(0, 0.25), 0.125)

    def test_only_bare_paused_interactive_spectra_slow_down(self):
        for owner, name, value in (
                ("app", "demo", True), ("app", "headless", True), ("app", "toast_until", 1.0),
                ("state", "paused", False), ("state", "audio_record", True),
                ("state", "survey_running", True), ("state", "mode", "BLE")):
            with self.subTest(name=name):
                app = self.app()
                setattr(app if owner == "app" else app.state, name, value)
                self.assertEqual(self.draws(app), [0, 0.125, 0.25])
