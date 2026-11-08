# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft cue integration without starting a receiver or sound device."""
import unittest
from dataclasses import replace
from unittest.mock import Mock, call, patch

from hog.aircraft import Snapshot
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class AircraftAlertsUITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "ADSB")
        self.app.state.connected = True
        self.app._running = True
        self.app.gps_endpoint = None
        self.player = self.app._aircraft_audio = Mock()
        self.now = 100.0
        self.snapshot("AAAAAA")

    def snapshot(self, *addresses):
        self.app.state.aircraft_snapshot = Snapshot(
            aircraft=tuple({"hex": address, "seen": 0, "alt_baro": 10000} for address in addresses),
            updated_at=self.now, received_at=self.now, source_time=self.now,
            decoder_started_at=90.0)

    def update(self):
        self.app._update_aircraft_audio(now=self.now)

    def draw(self):
        with patch("hog.app.time.monotonic", return_value=self.now):
            self.app.draw()

    def test_draw_announces_live_arrival_and_departure_once(self):
        self.app.state.fm_volume = 0.3
        self.draw()
        self.player.notify.assert_called_once_with(("arrived",), volume=0.3)
        self.draw()
        self.assertEqual(self.player.notify.call_count, 1)
        self.now += 1
        self.snapshot()
        self.draw()
        self.assertEqual(self.player.notify.call_count, 2)
        self.player.notify.assert_called_with(("left",), volume=0.3)

    def test_filter_sort_map_and_selection_do_not_change_live_membership(self):
        self.draw()
        self.player.reset_mock()
        self.app._aircraft_filter = "ground"
        self.app._aircraft_sort = "altitude"
        self.app._aircraft_map_mode = True
        self.app._aircraft_selected = "FFFFFF"
        self.draw()
        self.player.notify.assert_not_called()
        self.now += 1
        self.snapshot("AAAAAA", "BBBBBB")
        self.draw()
        self.player.notify.assert_called_once_with(("arrived",), volume=0.5)

    def test_replay_tracks_live_changes_without_playing_them_on_return(self):
        self.update()
        self.player.reset_mock()
        self.app._aircraft_replay_at = self.now - 10
        self.now += 1
        self.snapshot("BBBBBB")
        self.update()
        self.player.notify.assert_not_called()
        self.player.cancel.assert_called()
        self.app._aircraft_replay_at = None
        self.update()
        self.player.notify.assert_not_called()
        self.now += 1
        self.snapshot("BBBBBB", "CCCCCC")
        self.update()
        self.player.notify.assert_called_once_with(("arrived",), volume=0.5)

    def test_muting_and_zero_volume_drop_events_without_a_backlog(self):
        self.update()
        for field, silent, audible in (("fm_muted", True, False), ("fm_volume", 0, 0.5)):
            with self.subTest(field=field):
                self.player.reset_mock()
                setattr(self.app.state, field, silent)
                self.now += 1
                self.snapshot()
                self.update()
                self.player.notify.assert_not_called()
                self.player.cancel.assert_called()
                setattr(self.app.state, field, audible)
                self.update()
                self.player.notify.assert_not_called()
                self.now += 1
                self.snapshot("AAAAAA")
                self.update()
                self.player.notify.assert_called_once_with(("arrived",), volume=0.5)

    def test_reception_interruptions_cancel_without_false_departures(self):
        self.update()
        for field, interrupted, restored in (
                ("paused", True, False), ("connected", False, True),
                ("aircraft_listen", True, False), ("aircraft_error", "decoder stopped", ""),
                ("mode", "LIVE", "ADSB")):
            with self.subTest(field=field):
                self.player.reset_mock()
                setattr(self.app.state, field, interrupted)
                self.update()
                self.player.cancel.assert_called()
                self.player.notify.assert_not_called()
                setattr(self.app.state, field, restored)
                self.update()
                self.player.notify.assert_not_called()
        self.now += 1
        self.snapshot("AAAAAA", "BBBBBB")
        self.update()
        self.player.notify.assert_called_once_with(("arrived",), volume=0.5)

    def test_stale_or_missing_snapshot_cancels_without_announcing_empty_list(self):
        self.update()
        snapshot = self.app.state.aircraft_snapshot
        for stale in (None, replace(snapshot, aircraft=(), updated_at=self.now - 6)):
            with self.subTest(snapshot=stale):
                self.player.reset_mock()
                self.app.state.aircraft_snapshot = stale
                self.update()
                self.player.cancel.assert_called()
                self.player.notify.assert_not_called()
                self.app.state.aircraft_snapshot = snapshot
                self.update()
                self.player.notify.assert_not_called()

    def test_direct_draw_without_running_app_does_not_play_sound(self):
        self.app._running = False
        self.draw()
        self.player.notify.assert_not_called()

    def test_small_terminal_keeps_live_alerts_updating(self):
        self.app.scr.resize((30, 10))
        self.draw()
        self.player.notify.assert_called_once_with(("arrived",), volume=0.5)

    def test_uppercase_m_mutes_and_retries_from_aircraft_and_telemetry(self):
        for telemetry in (False, True):
            with self.subTest(telemetry=telemetry):
                if telemetry:
                    with patch("hog.app.time.monotonic", return_value=self.now):
                        self.app.open_overlay("aircraft")
                self.player.reset_mock()
                self.app.handle_key("M")
                self.app.engine._drain_cmds()
                self.assertTrue(self.app.state.fm_muted)
                self.player.retry.assert_called_once_with()
                self.app.handle_key("M")
                self.app.engine._drain_cmds()
                self.assertFalse(self.app.state.fm_muted)
                self.assertEqual(self.player.retry.call_count, 2)

    def test_buffered_double_m_retries_even_before_engine_applies_first_toggle(self):
        self.app.handle_key("M")
        self.app.handle_key("M")
        self.app.engine._drain_cmds()
        self.assertFalse(self.app.state.fm_muted)
        self.assertEqual(self.player.retry.call_count, 2)

    def test_leaving_aircraft_releases_cues_before_posting_audio_mode(self):
        order = Mock()
        order.attach_mock(self.player.cancel, "cancel")
        with patch.object(self.app.engine, "post", wraps=self.app.engine.post) as post:
            order.attach_mock(post, "post")
            self.app._post_mode("FM")
        self.assertEqual(order.mock_calls[:2], [call.cancel(wait=True), call.post("mode", "FM")])

    def test_opening_airband_releases_cues_before_posting_listen(self):
        order = Mock()
        order.attach_mock(self.player.cancel, "cancel")
        with patch.object(self.app.engine, "post", wraps=self.app.engine.post) as post:
            order.attach_mock(post, "post")
            self.app.open_overlay("airband")
        self.assertEqual(order.mock_calls[:2], [call.cancel(wait=True), call.post("aircraft_listen", True)])
        self.assertEqual(self.app.overlay_kind, "airband")

    def test_failed_audio_release_keeps_requested_transition_unposted(self):
        self.player.cancel.return_value = False
        for transition in (lambda: self.app._post_mode("FM"),
                           lambda: self.app.open_overlay("airband"),
                           *(lambda key=key: self.app.handle_key(key) for key in ("j", "k", "1", "2"))):
            with self.subTest(transition=transition), patch.object(self.app.engine, "post") as post:
                transition()
                post.assert_not_called()
                self.assertIsNone(self.app._mode_request)
                self.assertIsNone(self.app.overlay)
        self.assertEqual(self.app.state.mode, "ADSB")

    def test_seek_and_panorama_release_cues_before_any_receiver_command(self):
        for key, commands, mode in (
                ("j", [call.post("fm_seek", -1)], "FM"),
                ("k", [call.post("fm_seek", 1)], "FM"),
                ("1", [call.post("band", "fm"), call.post("mode", "PANO")], "PANO"),
                ("2", [call.post("band_next"), call.post("mode", "PANO")], "PANO")):
            with self.subTest(key=key):
                self.app._mode_request = None
                order = Mock()
                order.attach_mock(self.player.cancel, "cancel")
                with patch.object(self.app.engine, "post", wraps=self.app.engine.post) as post:
                    order.attach_mock(post, "post")
                    self.app.handle_key(key)
                self.assertEqual(order.mock_calls, [call.cancel(wait=True), *commands])
                self.assertEqual(self.app._input_mode(), mode)

    def test_pending_mode_transition_suppresses_new_cues_before_engine_acknowledges(self):
        self.update()
        self.app._post_mode("FM")
        self.assertEqual(self.app.state.mode, "ADSB")
        self.player.reset_mock()
        self.now += 1
        self.snapshot("AAAAAA", "BBBBBB")
        self.update()
        self.player.notify.assert_not_called()
        self.player.cancel.assert_called()

    def test_pending_airband_open_suppresses_new_cues_before_engine_acknowledges(self):
        self.update()
        self.app.open_overlay("airband")
        self.assertFalse(self.app.state.aircraft_listen)
        self.player.reset_mock()
        self.now += 1
        self.snapshot("AAAAAA", "BBBBBB")
        self.update()
        self.player.notify.assert_not_called()
        self.player.cancel.assert_called()

    def test_feature_menu_exposes_current_mute_action_and_dispatches_it(self):
        self.app.open_overlay("features")
        action = next(action for action in self.app.overlay.actions if action.key == "M")
        self.assertEqual(action.label, "Mute aircraft cues")
        self.app.handle_key("M")
        self.app.engine._drain_cmds()
        self.assertTrue(self.app.state.fm_muted)
        self.app.open_overlay("features")
        action = next(action for action in self.app.overlay.actions if action.key == "M")
        self.assertEqual(action.label, "Unmute aircraft cues")
        self.assertTrue(action.active)

    def test_run_closes_player_on_draw_failure(self):
        self.app.engine = Mock()
        self.app.draw = Mock(side_effect=RuntimeError("draw failed"))
        with patch("hog.app.aircraft_map_data.preload"), patch("hog.app.time.sleep"):
            with self.assertRaisesRegex(RuntimeError, "draw failed"):
                self.app.run(frames=1)
        self.player.close.assert_called_once_with()
        self.app.engine.post.assert_called_once_with("quit")
        self.app.engine.join.assert_called_once_with(timeout=3.0)
        self.assertFalse(self.app._running)


if __name__ == "__main__":
    unittest.main()
