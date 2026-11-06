# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared definitions preserve hidden bindings independently of menu visibility."""
from dataclasses import FrozenInstanceError, replace
import unittest

from hog import actions
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class ActionRegistryTests(unittest.TestCase):
    def test_definitions_and_presentations_are_immutable(self):
        context = actions.Snapshot(C5_PROFILE, mode="LIVE")
        definition = actions.resolve(context, "n")
        for target, field in ((context, "mode"), (definition, "identity"),
                              (definition.present(context), "label")):
            with self.assertRaises(FrozenInstanceError):
                setattr(target, field, "changed")

    def test_hidden_controls_remain_eligible(self):
        context = actions.Snapshot(C5_PROFILE, mode="LIVE", continuous=True)
        for key in ("n", "v"):
            definition = actions.resolve(context, key)
            self.assertIsNotNone(definition)
            self.assertFalse(definition.visible(context))
        context = actions.Snapshot(AIOV2_PROFILE, mode="ADSB", map_mode=False)
        for key in ("-", "+", "=", "w", "o"):
            definition = actions.resolve(context, key)
            self.assertIsNotNone(definition)
            self.assertFalse(definition.visible(context))

    def test_contextual_meanings_and_aliases(self):
        cases = (
            (C5_PROFILE, "LIVE", "main", "f", "frequency"),
            (AIOV2_PROFILE, "ADSB", "main", "f", "aircraft.filter"),
            (AIOV2_PROFILE, "ADSB", "airband", "f", "frequency"),
            (C5_PROFILE, "LIVE", "main", "ENTER", "mode.live.enter"),
            (AIOV2_PROFILE, "ADSB", "main", "ENTER", "aircraft.telemetry"),
            (AIOV2_PROFILE, "FM", "main", "=", "audio.volume_up"),
            (AIOV2_PROFILE, "ADSB", "main", "=", "aircraft.zoom_in"),
            (AIOV2_PROFILE, "ADSB", "airband", "B", "airband.buffer"),
            (AIOV2_PROFILE, "ADSB", "airband", "}", "airband.replay"),
            (C5_PROFILE, "BLE", "main", "t", "ble.hop"),
            (C5_PROFILE, "LIVE", "main", "t", "continuous"),
            (C5_PROFILE, "PANO", "main", "TAB", "mode.next"),
        )
        for profile, mode, owner, key, expected in cases:
            with self.subTest(profile=profile.key, mode=mode, owner=owner, key=key):
                self.assertEqual(actions.resolve(actions.Snapshot(profile, mode, owner), key).identity, expected)

    def test_frequency_entry_isolated_but_global_quit_available(self):
        context = actions.Snapshot(C5_PROFILE, owner="frequency")
        for key in ("f", "?", "h", "F1", "TAB", "q", "/"):
            self.assertIsNone(actions.resolve(context, key))
        for key in ("F10", "CTRL-C"):
            self.assertEqual(actions.resolve(context, key).identity, "quit.global")
        self.assertEqual(actions.resolve(context, "1").identity, "frequency.input")

    def test_no_colliding_bindings_across_receivers_modes_and_owners(self):
        identities = [action.identity for action in actions.all_actions()]
        self.assertEqual(len(identities), len(set(identities)))
        for profile in (C5_PROFILE, AIOV2_PROFILE):
            for mode in profile.modes:
                for owner in ("main", "airband", "vtx", "frequency"):
                    for continuous in (False, True):
                        context = actions.Snapshot(profile, mode, owner, continuous=continuous)
                        bindings = [key for action in actions.eligible_actions(context) for key in action.keys]
                        self.assertEqual(len(bindings), len(set(bindings)), (profile.key, mode, owner))
                        for key in bindings:
                            self.assertIsNotNone(actions.resolve(context, key))


if __name__ == "__main__":
    unittest.main()
