# SPDX-License-Identifier: GPL-3.0-or-later
"""Task groups expose supported workflows without changing the receiver."""
import unittest

from hog.engine import State
from hog.features import feature_groups
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class FeatureCatalogueTests(unittest.TestCase):
    def groups(self, profile=C5_PROFILE, mode="PANO", **options):
        state = State(profile=profile, band=profile.default_band, mode=mode)
        return state, dict(feature_groups(state, **options))

    def keys(self, actions):
        return {action.key for action in actions}

    def test_wifi_workflow_is_kept_together(self):
        for mode in ("PANO", "LIVE", "WIFI", "BLE"):
            with self.subTest(mode=mode):
                _, groups = self.groups(mode=mode)
                self.assertTrue({"5", "S", "W"}.issubset(self.keys(groups["Wi-Fi"])))
                self.assertEqual("o" in self.keys(groups["Wi-Fi"]), mode != "BLE")
                self.assertTrue({"4", "6"}.issubset(self.keys(groups["Decoders"])))
                self.assertNotIn("Audio", groups)
                self.assertNotIn("Aircraft", groups)

    def test_audio_controls_follow_the_active_demodulator(self):
        for mode in ("PANO", "LIVE", "FM", "NFM", "AM", "USB", "LSB", "CW", "ADSB", "TETRA", "DATA"):
            with self.subTest(mode=mode):
                _, groups = self.groups(AIOV2_PROFILE, mode)
                keys = self.keys(groups["Audio"])
                self.assertTrue({"4", "5", "6", "8", "9", "0"}.issubset(keys))
                self.assertEqual({"-", "+", "m"}.issubset(keys), mode in ("FM", "NFM", "AM", "USB", "LSB", "CW", "TETRA"))
                self.assertEqual({"j", "k", "ESC"}.issubset(keys), mode == "FM")
                self.assertEqual({",", "."}.issubset(keys), mode in ("NFM", "AM", "USB", "LSB", "CW"))
                self.assertEqual("o" in self.keys(groups["Spectrum"]), mode not in ("ADSB", "TETRA", "DATA"))
                self.assertFalse(keys.intersection(self.keys(groups["Receiver"])))
                self.assertNotIn("Wi-Fi", groups)
                self.assertEqual(self.keys(groups["Decoders"]), {"T", "I"})

    def test_aircraft_controls_stay_with_aircraft_and_follow_map_view(self):
        _, groups = self.groups(AIOV2_PROFILE, "LIVE")
        self.assertEqual(self.keys(groups["Aircraft"]), {"7"})
        for map_mode in (False, True):
            _, groups = self.groups(AIOV2_PROFILE, "ADSB", map_mode=map_mode)
            keys = self.keys(groups["Aircraft"])
            self.assertTrue({"7", "ENTER", "L", "m", "s", "f", "[", "]", "{", "}", "\\"}.issubset(keys))
            self.assertEqual({"-", "+", "w"}.issubset(keys), map_mode)
            self.assertNotIn("Display", groups)
            self.assertNotIn("f", self.keys(groups["Receiver"]))

    def test_live_settings_respect_continuous_acquisition_support(self):
        for profile in (C5_PROFILE, AIOV2_PROFILE):
            for mode in profile.modes:
                with self.subTest(profile=profile.key, mode=mode):
                    _, groups = self.groups(profile, mode)
                    keys = self.keys(groups["Receiver"])
                    self.assertEqual({"r", "n", "v"}.issubset(keys), mode == "LIVE")
                    self.assertEqual("t" in keys, mode == "LIVE" and profile.continuous)

    def test_ble_controls_are_with_decoder_and_empty_groups_are_absent(self):
        _, groups = self.groups(mode="BLE")
        self.assertTrue({"LEFT", "RIGHT", "t"}.issubset(self.keys(groups["Decoders"])))
        self.assertNotIn("Display", groups)
        self.assertNotIn("s", self.keys(groups["Spectrum"]))
        self.assertNotIn("f", self.keys(groups["Receiver"]))
        self.assertTrue(all(groups.values()))

    def test_continuous_acquisition_hides_fixed_fft_and_averaging(self):
        state, _ = self.groups(mode="LIVE")
        for continuous in (False, True, False):
            with self.subTest(continuous=continuous):
                state.continuous = continuous
                keys = self.keys(dict(feature_groups(state))["Receiver"])
                self.assertEqual("n" in keys, not continuous)
                self.assertEqual("v" in keys, not continuous)
                self.assertIn("r", keys)
                self.assertIn("t", keys)
        state, _ = self.groups(AIOV2_PROFILE, "LIVE")
        state.continuous = True  # A receiver without this mode still uses snapshots.
        keys = self.keys(dict(feature_groups(state))["Receiver"])
        self.assertTrue({"r", "n", "v"}.issubset(keys))

    def test_mode_and_toggle_states_are_explicit_and_labels_name_destinations(self):
        state, _ = self.groups(AIOV2_PROFILE, "FM")
        state.fm_muted, state.paused, state.peak_hold = True, True, True
        groups = dict(feature_groups(state, spectrum_style="isometric", labels=False))
        actions = {action.key: action for group in groups.values() for action in group}
        self.assertTrue(actions["4"].active)
        self.assertFalse(actions["5"].active)
        self.assertEqual(actions["m"].label, "Unmute audio")
        self.assertTrue(actions["m"].active)
        self.assertEqual(actions["SPACE"].label, "Resume reception")
        self.assertEqual(actions["p"].label, "Disable peak hold")
        self.assertEqual(actions["w"].label, "Show labels")
        self.assertEqual(actions["V"].label, "Show flat spectrum")

    def test_all_supported_modes_have_unique_keys_and_compact_labels(self):
        for profile in (C5_PROFILE, AIOV2_PROFILE):
            for mode in profile.modes:
                for map_mode in (False, True):
                    with self.subTest(profile=profile.key, mode=mode, map_mode=map_mode):
                        state, groups = self.groups(profile, mode, map_mode=map_mode)
                        original = vars(state).copy()
                        actions = [action for group in groups.values() for action in group]
                        self.assertEqual(len(actions), len(self.keys(actions)))
                        self.assertTrue(all(len(action.label) <= 26 for action in actions))
                        self.assertTrue(all(action.label.isascii() and action.detail.isascii() for action in actions))
                        feature_groups(state, map_mode=map_mode)
                        self.assertEqual(vars(state), original)

    def test_capture_remains_available_for_streaming_modes(self):
        for profile, mode in ((C5_PROFILE, "BLE"), (AIOV2_PROFILE, "ADSB")):
            _, groups = self.groups(profile, mode)
            capture = next(action for action in groups["Session"] if action.key == "c")
            self.assertIn("Review", capture.detail)
            self.assertIn("stops streams", capture.detail)


if __name__ == "__main__":
    unittest.main()
