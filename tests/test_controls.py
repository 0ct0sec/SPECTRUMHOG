# SPDX-License-Identifier: GPL-3.0-or-later
"""Buffered controls must preserve each adjustment before the engine runs."""
import unittest

from hog.app import App


class BufferedControlTests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, demo=True, headless=True)
        self.addCleanup(self.app.scr.out.close)

    def press(self, *keys):
        for key in keys:
            self.app.handle_key(key)
        self.app.engine._drain_cmds()

    def test_repeated_tuning_and_band_changes_keep_every_step(self):
        self.press("RIGHT", "RIGHT", "RIGHT")
        self.assertEqual(self.app.state.centre_mhz, 2440)
        self.press("PGDN", "PGDN")
        self.assertEqual(self.app.state.centre_mhz, 2480)
        self.press("2", "RIGHT")
        self.assertEqual(self.app.state.band, "5")
        self.assertEqual(self.app.state.centre_mhz, 5531)
        self.press("HOME", "LEFT")
        self.assertEqual(self.app.state.centre_mhz, 5150)

    def test_live_steps_cross_the_gap_in_sequence(self):
        self.app.state.mode = "LIVE"
        self.app.state.centre_mhz = 2730
        self.press("RIGHT", "RIGHT")
        self.assertEqual(self.app.state.centre_mhz, 4791)
        self.press("LEFT", "LEFT")
        self.assertEqual(self.app.state.centre_mhz, 2730)

    def test_gain_steps_and_agc_are_applied_in_order(self):
        self.press("g", "g")
        self.assertEqual(self.app.state.gain, 56)
        self.press("G", "G", "G")
        self.assertEqual(self.app.state.gain, 62)
        self.press("a", "g", "g")
        self.assertEqual(self.app.state.gain, 56)

    def test_cycles_and_toggles_do_not_drop_repeats(self):
        from hog.engine import snapshot_averages
        # The C5 takes 8 averages at most with 1024 points, so that cycle has
        # four entries rather than five.
        averages = len(snapshot_averages(self.app.state.nfft, self.app.state.profile))
        for key, field, count in (("r", "rate", 6), ("n", "nfft", 3),
                                  ("v", "navg", averages), ("b", "bandwidth", 6),
                                  ("TAB", "mode", 3)):
            with self.subTest(key=key):
                before = getattr(self.app.state, field)
                self.press(*([key] * count))
                self.assertEqual(getattr(self.app.state, field), before)
        for key, field in (("SPACE", "paused"), ("p", "peak_hold"), ("t", "continuous")):
            with self.subTest(key=key):
                before = getattr(self.app.state, field)
                self.press(key, key)
                self.assertEqual(getattr(self.app.state, field), before)

    def test_entering_ble_then_stepping_uses_the_catcher_controls(self):
        self.press("4", "RIGHT", "RIGHT")
        self.assertEqual(self.app.state.mode, "BLE")
        self.assertEqual(self.app.state.ble_channel, 39)
        self.assertFalse(self.app.state.ble_hop)
        self.assertEqual(self.app.state.centre_mhz, 2437)
        self.press("t", "t")
        self.assertFalse(self.app.state.ble_hop)
        self.assertFalse(self.app.state.continuous)


if __name__ == "__main__":
    unittest.main()
