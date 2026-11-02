# SPDX-License-Identifier: GPL-3.0-or-later
"""Footer choices expose useful actions without advertising inactive controls."""
import io
import unittest

from hog import widgets
from hog.screen import Screen
from hog.ui_controls import context_keys


class FeatureControlsTests(unittest.TestCase):
    def bar(self, profile, mode, width=40, **kwargs):
        out = io.StringIO()
        screen = Screen(out=out)
        screen.resize((width, 12))
        widgets.draw_menu_bar(screen, 0, context_keys(profile, mode, width=width, **kwargs))
        return screen.dump_text().splitlines()[0]

    def test_sweep_footer_omits_settings_that_only_change_live_acquisition(self):
        for profile in ("c5", "aiov2"):
            for mode in ("PANO", "WIFI"):
                with self.subTest(profile=profile, mode=mode):
                    keys = dict(context_keys(profile, mode))
                    for inactive in ("r", "n", "v", "t"):
                        self.assertNotIn(inactive, keys)
                    self.assertIn("Space", keys)
                    self.assertIn("g/G", keys)
                    self.assertIn("c", keys)

    def test_live_footer_exposes_acquisition_controls_for_each_receiver(self):
        for profile in ("c5", "aiov2"):
            with self.subTest(profile=profile):
                keys = dict(context_keys(profile, "LIVE"))
                for active in ("r", "n", "v", "t"):
                    self.assertIn(active, keys)
                self.assertEqual("b" in keys, profile == "c5")
                for c5_only in ("S", "W", "o"):
                    self.assertEqual(c5_only in keys, profile == "c5")

    def test_compact_spectrum_footer_keeps_tuning_and_pause_visible(self):
        for profile in ("c5", "aiov2"):
            for mode in ("PANO", "LIVE"):
                with self.subTest(profile=profile, mode=mode):
                    bar = self.bar(profile, mode)
                    self.assertIn("←→", bar)
                    self.assertIn("f ", bar)
                    self.assertIn("Space pause", bar)

    def test_ble_footer_uses_packet_controls_without_spectrum_actions(self):
        keys = dict(context_keys("c5", "BLE"))
        self.assertEqual(keys["t"], "hop")
        for inactive in ("f", "p", "x", "c", "V", "s", "o"):
            self.assertNotIn(inactive, keys)
        self.assertIn("Space pause", self.bar("c5", "BLE"))

    def test_compact_audio_footer_keeps_listening_controls_visible(self):
        for mode in ("FM", "NFM", "AM"):
            with self.subTest(mode=mode):
                bar = self.bar("aiov2", mode, show_spectrum=False)
                for hint in ("-/+ vol", "m mute", "j/k seek" if mode == "FM" else ",/. sql"):
                    self.assertIn(hint, bar)
                keys = dict(context_keys("aiov2", mode, show_spectrum=False))
                for inactive in ("V", "p", "x", "r", "t"):
                    self.assertNotIn(inactive, keys)
                self.assertEqual(keys["←→"], "100kHz" if mode == "FM" else "6.25kHz")

    def test_airband_keeps_lockout_and_skip_distinct_at_every_size(self):
        for width in (40, 80, 124):
            with self.subTest(width=width):
                bar = self.bar("aiov2", "ADSB", width, airband=True)
                for hint in ("s scan", "n lockout", "N next"):
                    self.assertIn(hint, bar)
                keys = dict(context_keys("aiov2", "ADSB", airband=True, width=width))
                self.assertEqual(keys["Esc"], "1090")
                self.assertEqual(keys["↑↓"], "8.33kHz")
                self.assertNotIn("c", keys)

    def test_aircraft_preserves_details_listen_and_compact_map_controls(self):
        bar = self.bar("aiov2", "ADSB")
        self.assertIn("Enter info", bar)
        self.assertIn("3 live", bar)
        self.assertIn("L listen", self.bar("aiov2", "ADSB", 124))
        map_bar = self.bar("aiov2", "ADSB", map_mode=True)
        self.assertIn("-/+ range", map_bar)
        self.assertIn("w labels", map_bar)
        self.assertEqual(dict(context_keys("aiov2", "ADSB", map_mode=True))["m"], "list")

    def test_view_toggle_labels_the_destination_and_is_absent_without_a_plot(self):
        self.assertEqual(dict(context_keys("c5", "LIVE"))["V"], "iso")
        self.assertEqual(dict(context_keys("c5", "LIVE", spectrum_style="isometric"))["V"], "flat")
        self.assertNotIn("V", dict(context_keys("c5", "LIVE", show_spectrum=False)))

    def test_video_footer_prioritizes_scan_seek_and_pause(self):
        bar = self.bar("c5", "VTX")
        for hint in ("s scan/stop", "n next", "Space pause"):
            self.assertIn(hint, bar)
        keys = dict(context_keys("c5", "VTX"))
        self.assertEqual(keys["Esc"], "close")
        for inactive in ("r", "t", "V", "c"):
            self.assertNotIn(inactive, keys)


if __name__ == "__main__":
    unittest.main()
