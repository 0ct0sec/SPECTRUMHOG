# SPDX-License-Identifier: GPL-3.0-or-later
"""Controls shared by the terminal and the Badger head, without hardware."""
import threading
import unittest

from hog import badge_proto as bp, badge_views as bv
from hog.engine import Engine, State
from hog.mediatek import PROFILE as MEDIA_PROFILE
from hog.radios import AC1200_MONITOR_PROFILE, AIOV2_PROFILE, C5_PROFILE, ReceiverRoute
from tests.test_badge import find, keys, session, title
from tests.test_receiver_routing import Radio


def choose(head, label):
    if head.menu is None:
        head.key(bp.BUTTON_C)
    items = head.menu_items(head.snapshot())
    target = next(index for index, (text, _, _) in enumerate(items) if text == label)
    while head.menu != target:
        head.key(bp.BUTTON_DOWN)
    head.key(bp.BUTTON_A)


class BadgeReceiverControlsTests(unittest.TestCase):
    def test_receiver_choices_name_and_mark_the_actual_session_receiver(self):
        state, _, head = session()
        self.assertFalse(any(action[0] == "receiver" for _, action, _ in head.menu_items(head.snapshot())))
        state.receiver_profiles = (AIOV2_PROFILE,)
        self.assertFalse(any(action[0] == "receiver" for _, action, _ in head.menu_items(head.snapshot())))
        state.receiver_profiles = (AIOV2_PROFILE, C5_PROFILE, AC1200_MONITOR_PROFILE, MEDIA_PROFILE)
        rows = [row for row in head.menu_items(head.snapshot()) if row[1][0] == "receiver"]
        self.assertEqual(rows, [
            ("Receiver: AIO v2", ("receiver", "aiov2"), True),
            ("Receiver: C5", ("receiver", "c5"), False),
            ("Receiver: AC1200 Wi-Fi", ("receiver", "ac1200"), False),
            ("Receiver: AC1200 RAW80", ("receiver", "mediatek"), False),
        ])
        # A selection in the terminal is reflected when the badge opens its menu.
        state.profile = C5_PROFILE
        active = [action for _, action, on in head.menu_items(head.snapshot()) if on and action[0] == "receiver"]
        self.assertEqual(active, [("receiver", "c5")])

    def test_selection_leaves_local_pages_and_posts_the_receiver_command(self):
        state, engine, head = session()
        state.receiver_profiles = (AIOV2_PROFILE, C5_PROFILE)
        state.wifi_enabled = True
        head.page = "wifi"
        head.key(bp.BUTTON_C)
        head.overlay, head.overlay_scroll = "network", 4
        choose(head, "Receiver: C5")
        self.assertEqual(engine.take(), [("receiver", "c5")])
        self.assertIsNone(head.menu)
        self.assertIsNone(head.page)
        self.assertIsNone(head.overlay)
        self.assertEqual(head.overlay_scroll, 0)

    def test_badge_receiver_handoffs_restore_the_settings_shared_with_the_terminal(self):
        events = []
        radios = {profile.key: Radio(profile, events) for profile in (AIOV2_PROFILE, C5_PROFILE)}
        state = State(profile=AIOV2_PROFILE, mode="LIVE", band="fm", centre_mhz=98)
        lock = threading.Lock()
        engine = Engine(lambda: radios["aiov2"], state, lock)
        engine.configure_receivers(tuple(
            ReceiverRoute(radio.profile, lambda radio=radio: radio, validated=True)
            for radio in radios.values()))
        engine._connect()
        self.addCleanup(engine._close_receiver)
        head = bv.BadgeHead(engine, state, lock)
        self.addCleanup(head.close)

        # The terminal sets one channel; the badge changes receivers, then
        # returns to precisely that channel and mode through the same engine.
        engine.post("mode", "AM")
        engine.post("centre", 121.5)
        engine._drain_cmds()
        choose(head, "Receiver: C5")
        engine._drain_cmds()
        self.assertTrue(head.pending.is_set())
        self.assertEqual(state.profile, C5_PROFILE)
        engine.post("centre", 5800)
        engine._drain_cmds()
        choose(head, "Receiver: AIO v2")
        engine._drain_cmds()
        self.assertEqual((state.profile, state.mode, state.centre_mhz), (AIOV2_PROFILE, "AM", 121.5))
        choose(head, "Receiver: C5")
        engine._drain_cmds()
        self.assertEqual((state.profile, state.centre_mhz), (C5_PROFILE, 5800))
        self.assertLess(events.index(("aiov2", "close")), events.index(("c5", "open")))


class BadgeSidebandControlsTests(unittest.TestCase):
    def test_sideband_choices_use_the_capabilities_of_all_session_receivers(self):
        state, engine, head = session()
        for mode in ("USB", "LSB", "CW"):
            with self.subTest(mode=mode):
                choose(head, mode + " audio")
                self.assertEqual(engine.take(), [("mode", mode)])
                self.assertIsNone(head.menu)
        state.profile = C5_PROFILE
        self.assertFalse(any(action == ("mode", "USB") for _, action, _ in head.menu_items(head.snapshot())))
        state.receiver_profiles = (C5_PROFILE, AIOV2_PROFILE)
        choose(head, "USB audio")
        self.assertEqual(engine.take(), [("mode", "USB")])

    def test_sideband_audio_has_squelch_and_mute_without_an_nfm_tone(self):
        for mode in ("USB", "LSB", "CW"):
            with self.subTest(mode=mode):
                state, engine, head = session()
                state.mode, state.centre_mhz, state.voice_tone_last_hz = mode, 7.1, 88.5
                picture = head.frame()
                self.assertEqual(title(picture), mode + " AUDIO")
                self.assertEqual(keys(picture), ("▲▼ tune", "mute", "menu"))
                self.assertGreaterEqual(find(picture, "squelch 8 dB  denoise", 49), 0)
                self.assertEqual(find(picture, "tone 88.5 Hz", 49), -1)
                for _ in range(3):
                    head.key(bp.BUTTON_A)
                self.assertEqual(keys(head.frame())[0], "▲▼ squelch")
                head.key(bp.BUTTON_UP)
                head.key(bp.BUTTON_B)
                self.assertEqual(engine.take(), [("voice_squelch", 1.0), ("fm_mute",)])

    def test_sideband_tuning_uses_the_same_fine_and_jump_steps_as_the_terminal(self):
        for mode in ("USB", "LSB", "CW"):
            with self.subTest(mode=mode):
                state, _, old_head = session()
                state.mode, state.centre_mhz = mode, 7.1
                engine = Engine(lambda: None, state, old_head.lock)
                head = bv.BadgeHead(engine, state, old_head.lock)
                head.key(bp.BUTTON_UP)
                engine._drain_cmds()
                self.assertAlmostEqual(state.centre_mhz, 7.101)
                head.key(bp.BUTTON_A)
                head.key(bp.BUTTON_UP)
                engine._drain_cmds()
                self.assertAlmostEqual(state.centre_mhz, 7.201)
                head.key(bp.BUTTON_DOWN)
                engine._drain_cmds()
                self.assertAlmostEqual(state.centre_mhz, 7.101)


class BadgeControlStateTests(unittest.TestCase):
    def test_aircraft_scan_settings_refresh_promptly_but_automatic_hops_wait(self):
        state, _, head = session("ADSB")
        held = head.control_state()
        state.aircraft_dwell_s = 30
        scanning = head.control_state()
        self.assertNotEqual(scanning, held)
        state.aircraft_source, state.centre_mhz = "vdl2", 136.8
        self.assertEqual(head.control_state(), scanning)
        state.aircraft_scan_sources = ("1090", "vdl2")
        subset = head.control_state()
        self.assertNotEqual(subset, scanning)
        state.aircraft_scan_sources = ("vdl2", "acars")
        changed = head.control_state()
        self.assertNotEqual(changed, subset)
        state.aircraft_source, state.centre_mhz = "acars", 131.4
        self.assertEqual(head.control_state(), changed)
        state.aircraft_dwell_s = 60
        self.assertNotEqual(head.control_state(), changed)
        state.aircraft_dwell_s = 0
        self.assertNotEqual(head.control_state(), held)
        self.assertNotEqual(head.control_state(), scanning)

    def test_manual_controls_change_the_state_but_received_telemetry_does_not(self):
        state, _, head = session()
        before = head.control_state()
        hash(before)
        state.frames_per_s += 10
        state.fm_snr_db = 19
        state.rf_gain_index += 1
        state.wifi_channel_mhz = 5180
        state.ble_channel = 39
        self.assertEqual(head.control_state(), before)
        state.centre_mhz += 1
        self.assertNotEqual(head.control_state(), before)
        before = head.control_state()
        state.fm_volume += 0.1
        self.assertNotEqual(head.control_state(), before)

    def test_automatic_tuning_does_not_trigger_control_updates(self):
        state, _, head = session("FM")
        state.fm_seeking = True
        before = head.control_state()
        state.centre_mhz += 0.1
        self.assertEqual(head.control_state(), before)
        state.fm_seeking = False
        self.assertNotEqual(head.control_state(), before)
        for mode in ("BLE", "WIFI", "ADSB"):
            state.mode = mode
            before = head.control_state()
            state.centre_mhz += 1
            self.assertEqual(head.control_state(), before)
        state.aircraft_listen = state.aircraft_scan = True
        before = head.control_state()
        state.aircraft_comms_mhz += 0.025
        self.assertEqual(head.control_state(), before)
        state.aircraft_scan = False
        before = head.control_state()
        state.aircraft_comms_mhz += 0.025
        self.assertNotEqual(head.control_state(), before)

    def test_noise_reduction_and_manual_radio_channels_trigger_control_updates(self):
        state, _, head = session("NFM")
        engine = Engine(None, state, head.lock)
        before = head.control_state()
        engine.post("rf_denoise")
        engine._drain_cmds()
        self.assertNotEqual(head.control_state(), before)
        state.profile, state.mode, state.ble_hop = C5_PROFILE, "BLE", False
        before = head.control_state()
        engine.post("ble_channel", 38)
        engine._drain_cmds()
        self.assertNotEqual(head.control_state(), before)
        state.mode, state.survey_band, state.survey_channel = "WIFI", 2, 1
        before = head.control_state()
        state.survey_band = 6
        self.assertNotEqual(head.control_state(), before)


if __name__ == "__main__":
    unittest.main()
