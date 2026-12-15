# SPDX-License-Identifier: GPL-3.0-or-later
"""Review real acquisitions without editing the live trace or its history."""
import time
import unittest

import numpy as np

from tools.ui_audit import make


class TraceReviewTests(unittest.TestCase):
    def app(self, size=(40, 12), trigger=True):
        app = make("aio/LIVE", size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.live_history.clear()
        now = time.monotonic()
        for index, level in enumerate((-48, -41, -14)):
            db = np.full(s.nfft, -72.0)
            db[30 + index * 100] = level
            if trigger and index == 2:
                app.engine._apply("trigger", (-20, s.live_measurement.key))
            with app.lock:
                app.engine._publish_live(db, s.live_f0, s.live_f1, now - (2 - index) * .125)
        if not trigger:
            app.engine._apply("paused", (True,))
        app.draw()
        return app

    def test_trace_order_time_and_levels_across_resize_and_style(self):
        app = self.app()
        s = app.state
        self.assertIn("TRIGGERED -20 dB  3/3", app.scr.dump_text())
        latest = s.live
        data = app.wf.rows.copy()
        times = app.wf.times.copy()
        for key, label, level in (("UP", "2/3  -125ms", -41), ("UP", "1/3  -250ms", -48),
                                  ("UP", "1/3  -250ms", -48), ("DOWN", "2/3  -125ms", -41)):
            app.handle_key(key)
            for size in ((40, 12), (80, 24), (124, 27)):
                app.scr.resize(size)
                app.handle_key("V")
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("PRE-HIT " + label, text)
                self.assertIn("%+.2f dB" % level, text)
                self.assertIn("Space resume", text)
                self.assertIn("◆", text.splitlines()[-3])
                self.assertEqual(app._review.history.row_at(0).max(), level)
                self.assertLessEqual(app._review.history.rows.max(), level)
        self.assertTrue(app.engine.cmds.empty())
        self.assertIs(s.live, latest)
        self.assertIs(s.live_measurement, s.live_history[-1].measurement)
        self.assertTrue(s.paused)
        app.handle_key("BACKSPACE")
        app.draw()
        self.assertIn("TRIGGERED -20 dB  3/3", app.scr.dump_text())
        self.assertIsNone(app._review.history)
        np.testing.assert_equal(app.wf.rows, data)
        np.testing.assert_equal(app.wf.times, times)

    def test_timeline_click_and_drag_never_retune_and_ignore_stale_geometry(self):
        app = self.app(trigger=False)
        _, left, y = app._review_target
        app._handle_mouse(0, left + 1, y + 1, True)
        app.draw()
        self.assertIn("PAUSED 1/3", app.scr.dump_text())
        app._handle_mouse(32, left + 2, y + 1, True)
        app.draw()
        self.assertIn("PAUSED 2/3", app.scr.dump_text())
        self.assertIsNone(app._pointer_mhz)
        app.scr.resize((80, 24))
        app._handle_mouse(0, left + 1, y + 1, True)
        self.assertEqual(app._review.index, 1)
        app.handle_key("h")
        app.draw()
        self.assertIsNone(app._review_target)
        app.handle_key("ESC")
        app.draw()
        self.assertEqual(app._review.index, 1)
        self.assertTrue(app.engine.cmds.empty())

    def test_missing_bins_keep_their_timeline_positions_and_never_report_a_false_peak(self):
        app = self.app(trigger=False)
        history = app.state.live_history
        history[0].db[:3] = np.nan, np.inf, -np.inf
        history[1].db[:] = np.nan
        app._review = None
        app.draw()
        _, left, y = app._review_target
        self.assertEqual(app.scr.cells[y][left + 1][0], "·")
        for size in ((40, 12), (124, 27)):
            app.scr.resize(size)
            app.handle_key("BACKSPACE")
            app.handle_key("UP")
            app.draw()
            self.assertIn("peak —", " ".join(app.scr.dump_text().lower().split()))
            self.assertIn("◆", app.scr.dump_text().splitlines()[-3])
            app.handle_key("UP")
            app.draw()
            self.assertIn("-48.00 dBFS", app.scr.dump_text())
            self.assertFalse(np.isfinite(history[0].db[:3]).any())

    def test_review_ends_on_resume_retune_or_clear(self):
        for key in ("SPACE", "RIGHT", "x"):
            with self.subTest(key=key):
                app = self.app()
                app.handle_key("UP")
                app.draw()
                app.handle_key(key)
                app.engine._drain_cmds()
                app.draw()
                self.assertIsNone(app._review)
                self.assertIsNone(app._review_target)
                self.assertNotIn("PRE-HIT", app.scr.dump_text())
                self.assertEqual(app.state.paused, key == "x")

    def test_old_traces_never_increment_occupancy_or_borrow_future_channel_levels(self):
        app = make("c5/LIVE", (80, 24))
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.live_history.clear()
        now = time.monotonic()
        with app.lock:
            for i, level in enumerate((-55, -15)):
                db = np.full(s.nfft, -70.0)
                db[390:630] = level
                app.engine._publish_live(db, s.live_f0, s.live_f1, now - 1 + i)
        s.paused = True
        app.draw()
        app.handle_key("UP")
        app.draw()
        self.assertEqual(app.channels, list(s.live_history[0].measurement.channels))
        self.assertNotEqual(app.channels, list(s.live_measurement.channels))
        self.assertEqual(s.occupancy.count(now), 2)
        app.handle_key("DOWN")
        app.draw()
        self.assertEqual(app.channels, list(s.live_measurement.channels))
        self.assertEqual(s.occupancy.count(now), 2)


if __name__ == "__main__":
    unittest.main()
