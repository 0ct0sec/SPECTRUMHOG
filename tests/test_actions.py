# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared definitions preserve hidden bindings independently of menu visibility."""
from dataclasses import FrozenInstanceError
import unittest
from unittest.mock import patch

from hog import actions
from hog.mediatek import PROFILE as MEDIATEK_PROFILE
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE


PROFILES = (C5_PROFILE, AIOV2_PROFILE, AC1200_PROFILE, MEDIATEK_PROFILE)
OWNERS = ("main", "features", "feature_search", "aircraft_search", "reader_search",
          *actions.ORDINARY_PANELS, "airband", "vtx", "frequency")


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
        for profile in PROFILES:
            for mode in profile.modes:
                for owner in OWNERS:
                    for continuous in (False, True):
                        context = actions.Snapshot(profile, mode, owner, continuous=continuous)
                        bindings = [(key, action) for action in actions.eligible_actions(context) for key in action.keys]
                        self.assertEqual(len(bindings), len(dict(bindings)), (profile.key, mode, owner))
                        for key, action in bindings:
                            self.assertIs(actions.resolve(context, key), action)

    def test_global_controls_survive_receiver_and_owner_filters(self):
        for profile in PROFILES:
            for mode in profile.modes:
                for owner in OWNERS:
                    with self.subTest(profile=profile.key, mode=mode, owner=owner):
                        context = actions.Snapshot(profile, mode, owner)
                        for key, identity in (("CTRL-L", "display.redraw"), ("F9", "display.theme"),
                                              ("F10", "quit.global"), ("CTRL-C", "quit.global")):
                            action = actions.resolve(context, key)
                            self.assertIsNotNone(action, key)
                            self.assertEqual(action.identity, identity)

    def test_every_documented_action_has_an_executable_handler(self):
        for action in actions.all_actions():
            with self.subTest(action=action.identity):
                self.assertTrue(callable(action.handler))


class ActionDispatchTests(unittest.TestCase):
    def app(self):
        from hog.app import App
        app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(app.scr.out.close)
        return app

    def test_effective_mode_and_state_are_read_under_the_same_lock(self):
        app = self.app()
        original = app._input_mode

        def mode_under_lock():
            self.assertTrue(app.lock.locked())
            return original()

        with patch.object(app, "_input_mode", side_effect=mode_under_lock):
            context = actions.snapshot(app)
        self.assertEqual(context.mode, app.state.mode)
        self.assertFalse(app.lock.locked())

    def test_dispatch_releases_state_lock_before_commands_and_mode_acknowledgements(self):
        app = self.app()
        original_post = app.engine.post

        def post_without_lock(*args):
            self.assertFalse(app.lock.locked())
            return original_post(*args)

        def cancel_without_lock(*args, **kwargs):
            self.assertFalse(app.lock.locked())
            return True

        with patch.object(app.engine, "post", side_effect=post_without_lock), \
                patch.object(app._aircraft_audio, "cancel", side_effect=cancel_without_lock):
            for key in ("n", "g", "TAB", "3"):
                self.assertTrue(actions.dispatch(app, key))

    def test_rendered_action_rejects_changed_visibility_and_semantics(self):
        context = actions.Snapshot(C5_PROFILE, mode="LIVE")
        fft = actions.resolve(context, "n").present(context)
        self.assertIsNotNone(actions.resolve_rendered(context, fft))
        from dataclasses import replace
        self.assertIsNone(actions.resolve_rendered(replace(context, continuous=True), fft))
        pause = actions.resolve(context, "SPACE").present(context)
        self.assertIsNone(actions.resolve_rendered(replace(context, paused=True), pause))
        self.assertIsNone(actions.resolve_rendered(replace(context, mode="BLE"), pause))


if __name__ == "__main__":
    unittest.main()
