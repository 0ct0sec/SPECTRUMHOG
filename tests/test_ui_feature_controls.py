# SPDX-License-Identifier: GPL-3.0-or-later
"""Footer choices expose useful actions without advertising inactive controls."""
import io
import unittest

from hog import widgets
from hog.app import App
from hog.screen import Screen
from hog.ui_controls import context_keys, mode_keys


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
                for active in ("r", "n", "v"):
                    self.assertIn(active, keys)
                self.assertIn("b", keys)
                self.assertEqual("t" in keys, profile == "c5")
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

    def test_continuous_footer_omits_fixed_fft_and_averaging(self):
        keys = dict(context_keys("c5", "LIVE", continuous=True))
        self.assertNotIn("n", keys)
        self.assertNotIn("v", keys)
        self.assertIn("r", keys)
        self.assertIn("t", keys)
        for profile, continuous in (("c5", False), ("aiov2", False), ("aiov2", True)):
            with self.subTest(profile=profile, continuous=continuous):
                keys = dict(context_keys(profile, "LIVE", continuous=continuous))
                self.assertTrue({"r", "n", "v"}.issubset(keys))

    def test_footer_tracks_continuous_acquisition_changes(self):
        app = App(lambda: None, headless=True, size=(200, 27))
        self.addCleanup(app.scr.out.close)
        app.state.mode = "LIVE"
        for continuous in (False, True, False):
            with self.subTest(continuous=continuous):
                app.state.continuous = continuous
                app.draw()
                bar = app.scr.dump_text().splitlines()[-1]
                self.assertEqual("n fft" in bar, not continuous)
                self.assertEqual("v avg" in bar, not continuous)
                self.assertIn("r rate", bar)
                self.assertIn("t cont", bar)

    def test_ble_footer_uses_packet_controls_without_spectrum_actions(self):
        keys = dict(context_keys("c5", "BLE"))
        self.assertEqual(keys["t"], "hold")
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

    def test_mode_bar_groups_match_tasks_and_keep_active_family_first(self):
        profiles = {
            "c5": ({("1/2/3", "Spectrum"), ("5", "Wi-Fi"), ("4/6", "Decoders")},
                   {"PANO": "1/2/3", "LIVE": "1/2/3", "WIFI": "5", "BLE": "4/6", "VTX": "4/6"}),
            "aiov2": ({("1/2/3", "Spectrum"), ("4/5/6/8/9/0", "Audio"), ("7", "Aircraft"), ("T/I", "Data")},
                      {"PANO": "1/2/3", "LIVE": "1/2/3", "FM": "4/5/6/8/9/0", "NFM": "4/5/6/8/9/0",
                       "AM": "4/5/6/8/9/0", "USB": "4/5/6/8/9/0", "LSB": "4/5/6/8/9/0",
                       "CW": "4/5/6/8/9/0", "ADSB": "7", "TETRA": "T/I", "DATA": "T/I"}),
        }
        for profile, (expected_groups, modes) in profiles.items():
            for mode, expected_active in modes.items():
                with self.subTest(profile=profile, mode=mode):
                    items, active = mode_keys(profile, mode)
                    self.assertEqual(items[0], ("/", "Menu"))
                    self.assertEqual(active, expected_active)
                    self.assertEqual(items[1][0], expected_active)
                    self.assertEqual(set(items[1:]), expected_groups)
                    self.assertEqual(len(items), 1 + len(expected_groups))

    def test_mode_bar_preserves_default_order_for_spectrum_work(self):
        self.assertEqual(mode_keys("c5", "LIVE")[0],
                         [("/", "Menu"), ("1/2/3", "Spectrum"), ("5", "Wi-Fi"), ("4/6", "Decoders")])
        self.assertEqual(mode_keys("aiov2", "PANO")[0],
                         [("/", "Menu"), ("1/2/3", "Spectrum"), ("4/5/6/8/9/0", "Audio"), ("7", "Aircraft"), ("T/I", "Data")])

    def test_pause_hint_names_next_action_for_every_workflow(self):
        for profile, modes in (("c5", ("PANO", "LIVE", "WIFI", "BLE", "VTX")),
                               ("aiov2", ("PANO", "LIVE", "FM", "NFM", "AM", "ADSB"))):
            for mode in modes:
                with self.subTest(profile=profile, mode=mode):
                    self.assertEqual(dict(context_keys(profile, mode, paused=True))["Space"], "resume")
                    self.assertEqual(dict(context_keys(profile, mode, paused=False))["Space"], "pause")
        for profile, mode in (("c5", "PANO"), ("aiov2", "LIVE"), ("c5", "BLE"), ("c5", "VTX")):
            self.assertIn("Space resume", self.bar(profile, mode, paused=True))

    def test_audio_mute_and_ble_hopping_hints_name_destinations(self):
        for mode in ("FM", "NFM", "AM"):
            with self.subTest(mode=mode):
                self.assertIn("m unmute", self.bar("aiov2", mode, muted=True))
                self.assertEqual(dict(context_keys("aiov2", mode, muted=False))["m"], "mute")
        self.assertIn("t hold", self.bar("c5", "BLE", ble_hop=True))
        self.assertIn("t hop", self.bar("c5", "BLE", ble_hop=False))

    def test_stateful_hints_keep_airband_and_aircraft_keys_distinct(self):
        keys = dict(context_keys("aiov2", "ADSB", airband=True, paused=True, muted=True))
        self.assertEqual(keys["Space"], "resume")
        self.assertEqual(keys["m"], "unmute")
        self.assertEqual(keys["Esc"], "1090")
        self.assertEqual(keys["n"], "lockout")
        self.assertEqual(keys["N"], "next")
        aircraft = dict(context_keys("aiov2", "ADSB", muted=True, map_mode=True))
        self.assertEqual(aircraft["m"], "list")


if __name__ == "__main__":
    unittest.main()
