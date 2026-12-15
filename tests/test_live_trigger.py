# SPDX-License-Identifier: GPL-3.0-or-later
"""LIVE single-shot capture and the unscaled traces behind the screen."""
import threading
import unittest
from unittest.mock import Mock

import numpy as np

from hog.engine import Engine, State
from hog.proto import CspecBlock, Spectrum


class LiveTriggerTests(unittest.TestCase):
    def setUp(self):
        self.state = State(mode="LIVE", connected=True, nfft=256)
        self.engine = Engine(lambda: None, self.state, threading.Lock())
        self.radio = self.engine.radio = Mock(bytes_in=0)

    def snapshot(self, level, index=40):
        bins = np.full(256, -7000, dtype="<i2")
        bins[index] = round(100 * level)
        self.radio.spec.return_value = Spectrum(2437, 256, 80_000_000, bins.tobytes())
        self.engine._live_once()

    def trigger(self, level):
        self.engine.post("trigger", level, self.state.live_measurement.key)
        self.engine._drain_cmds()

    def test_only_new_snapshots_fire_after_spur_removal_even_between_draws(self):
        s = self.state
        self.snapshot(-5)
        self.trigger(-18)
        self.snapshot(20, 128)
        self.snapshot(-18.01)
        self.assertFalse(s.paused)
        self.snapshot(-18)
        self.assertTrue(s.paused)
        self.assertEqual(s.trigger_db, -18)
        self.assertEqual(s.live_history[-1].peak(), (2397 + 40.5 * 80 / 256, -18))
        self.assertIs(s.live, s.live_history[-1].db)
        self.assertIs(s.live_measurement, s.live_history[-1].measurement)
        self.assertEqual(s.live_peak.max(), -5)
        self.assertIn("LIVE trigger -18 dB", s.log[-1])
        self.engine._apply("control", ("SPACE",))
        self.snapshot(-10)
        self.assertFalse(s.paused)
        self.assertIsNone(s.trigger_db)

    def test_arming_from_pause_rearm_and_cancel(self):
        self.snapshot(-30)
        self.engine._apply("paused", (True,))
        self.trigger(-40)
        self.assertFalse(self.state.paused)
        self.snapshot(-35)
        self.assertTrue(self.state.paused)
        self.trigger(-15)
        self.assertFalse(self.state.paused)
        self.trigger(None)
        self.snapshot(-2)
        self.assertFalse(self.state.paused)
        self.trigger(-20)
        self.engine._apply("control", ("SPACE",))
        self.assertTrue(self.state.paused)
        self.assertIsNone(self.state.trigger_db)

    def test_trigger_and_peak_hold_ignore_missing_bins(self):
        self.snapshot(-30)
        self.trigger(-18)
        s = self.state
        db = np.full(s.nfft, -70.0)
        db[40:42] = np.inf, np.nan
        self.engine._publish_live(db, s.live_f0, s.live_f1, 100)
        self.assertFalse(s.paused)
        self.assertEqual(s.live_peak[40], -30)
        db = db.copy()
        db[42] = -15
        self.engine._publish_live(db, s.live_f0, s.live_f1, 101)
        self.assertTrue(s.paused)
        self.assertEqual(s.live_history[-1].peak()[1], -15)
        self.assertIn("-15.00 dB", s.log[-1])

    def test_history_is_bounded_and_keeps_source_bins_and_timestamps(self):
        for i in range(40):
            self.snapshot(-60 + i)
        history = self.state.live_history
        self.assertEqual(len(history), 32)
        self.assertEqual(history[0].db[40], -52)
        self.assertEqual(history[-1].db[40], -21)
        self.assertLess(history[0].measurement.acquired_at, history[-1].measurement.acquired_at)
        self.engine._apply("paused", (True,))
        self.engine._apply("clear", ())
        self.assertFalse(history)
        self.assertTrue(self.state.paused)

    def test_changed_setup_clears_trigger_and_history_but_display_keys_do_not(self):
        for cmd, args in (("gain", (30,)), ("bandwidth", (16,)), ("centre", (2412,)),
                          ("rate", (3,)), ("nfft", (512,)), ("navg", (8,)),
                          ("continuous", (True,)), ("vtx_open", ()), ("mode", ("PANO",)),
                          ("band", ("5",)), ("clear", ())):
            with self.subTest(cmd=cmd):
                self.setUp()
                self.snapshot(-30)
                self.trigger(-10)
                self.engine._apply("peak_hold", (False,))
                self.assertEqual(self.state.trigger_db, -10)
                self.engine._apply(cmd, args)
                self.assertIsNone(self.state.trigger_db)
                self.assertFalse(self.state.live_history)

    def test_no_latched_pause_on_handoff_or_retune_and_no_stale_arm(self):
        self.snapshot(-20)
        key = self.state.live_measurement.key
        self.trigger(-30)
        self.snapshot(-15)
        self.engine._save_receiver_settings()
        self.assertFalse(self.engine._receiver_settings["c5"]["paused"])
        self.engine._apply("centre", (2412,))
        self.assertFalse(self.state.paused)
        self.engine._apply("trigger", (-35, key))
        self.assertIsNone(self.state.trigger_db)
        self.assertIn("settings changed", self.state.error)

    def test_continuous_stops_at_first_matching_row_inside_block(self):
        s = self.state
        s.rate, s.continuous = 3, True
        self.radio.cspec_start.return_value = {"fs": 10_000_000, "mhz": 2437}
        quiet = np.full((2, 256), 24, dtype=np.uint8)

        def block(data):
            return CspecBlock(1, 0, len(data), 256, 1, 0, data.tobytes())

        self.radio.cspec_iter.return_value = iter([block(quiet)])
        self.engine._live_continuous()
        self.trigger(60)
        rows = np.full((3, 256), 24, dtype=np.uint8)
        rows[0, 10] = 110
        rows[1, 20] = 120
        rows[2, 30] = 200
        self.radio.cspec_iter.return_value = iter([block(rows), block(quiet)])
        self.engine._live_continuous()
        self.assertTrue(s.paused)
        self.assertEqual(s.live_rows, 2)
        self.assertEqual(len(s.live_history), 2)
        np.testing.assert_array_equal(s.live, rows[1] / 2)
        np.testing.assert_array_equal(s.live_peak, rows[:2].max(axis=0) / 2)
        np.testing.assert_array_equal(s.wf_acc, s.live_peak)
        self.assertEqual(s.occupancy.count(s.live_measurement.acquired_at), 4)
        self.assertFalse(self.engine._streaming)
        self.assertEqual(self.radio.cspec_stop.call_count, 2)


if __name__ == "__main__":
    unittest.main()
