# SPDX-License-Identifier: GPL-3.0-or-later
"""A voice assignment belongs to one aircraft and one live VDL2 stream."""
from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

from hog import aircraft
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class AssignmentUITests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("time.monotonic", return_value=100))
        self.app = app = App(lambda: None, headless=True, size=(40, 12))
        self.addCleanup(app.scr.out.close)
        app._running = True
        app._aircraft_audio = Mock()
        app.gps_endpoint = None
        self.s = s = app.state
        s.profile = AIOV2_PROFILE
        s.connected = True
        s.aircraft_source = "vdl2"
        s.aircraft_dwell_s, s.aircraft_dwell_until = 30, 116.1
        configure_start(s, "fm", "ADSB")
        first = dict(hex="ABC100", type="vdl2", seen=1, channel=136.975, voice_channel=127.835, seen_voice=2)
        second = dict(hex="ABC101", type="vdl2", seen=0, channel=136.725)
        s.aircraft_snapshot = aircraft.Snapshot((first, second), 2, 100, 100, 1000, 87, "vdl2")
        app.draw()

    def press(self, *keys):
        for key in keys:
            self.app.handle_key(key)
        self.app.engine._drain_cmds()
        self.app.draw()
        return self.app.scr.dump_text()

    def test_selected_contact_tunes_carrier_and_preserves_scan(self):
        text = self.app.scr.dump_text()
        self.assertIn("SCAN ALL 17s", text)
        self.assertIn("Voice 127.835", text)
        self.clock.return_value += 1
        text = self.press("ENTER")
        self.assertIn("CPDLC voice 127.835  3 s ago", text)
        self.assertIn("L listen 127.833333 MHz AM", text)
        self.assertIn("Data channel: 136.975 MHz", self.app.overlay.lines)
        self.assertIn("127.833333 MHz", self.press("L"))
        self.assertTrue(self.s.aircraft_listen)
        self.assertEqual(self.s.aircraft_comms_mhz, 127.833333)
        self.assertEqual(self.s.aircraft_dwell_until, 0)
        self.press("ESC")
        self.assertFalse(self.s.aircraft_listen)
        self.assertEqual((self.s.aircraft_source, self.s.centre_mhz, self.s.aircraft_dwell_s), ("vdl2", 136.8, 30))

    def test_no_assignment_does_not_tune_data_or_another_contacts_channel(self):
        self.press("ENTER", "RIGHT")
        self.assertEqual(self.app._aircraft_detail, "ABC101")
        self.assertIn("No live assignment", self.press("L"))
        self.assertEqual(self.app.overlay_kind, "aircraft")
        self.assertFalse(self.s.aircraft_listen)
        self.press("LEFT")
        self.app._aircraft_audio.cancel.return_value = False
        self.press("L")
        self.assertEqual(self.app.overlay_kind, "aircraft")
        self.assertEqual(self.s.aircraft_comms_mhz, 121.5)

    def test_main_listen_keeps_operator_frequency(self):
        self.s.aircraft_comms_mhz = 123.25
        self.press("L")
        self.assertTrue(self.s.aircraft_listen)
        self.assertEqual(self.s.aircraft_comms_mhz, 123.25)

    def test_replay_is_informational_and_stale_assignment_cannot_tune(self):
        self.app._aircraft_replay_at = 100
        self.clock.return_value = 101
        text = self.press("ENTER")
        self.assertIn("CPDLC voice", text)
        self.assertNotIn("L listen", text)
        self.press("L")
        self.assertFalse(self.s.aircraft_listen)
        self.app._aircraft_replay_at = None
        self.clock.return_value = 106
        self.press("L")
        self.assertFalse(self.s.aircraft_listen)
        self.s.aircraft_snapshot = replace(self.s.aircraft_snapshot, updated_at=106)
        for flag, unavailable in (("paused", True), ("connected", False), ("aircraft_error", "failed")):
            with self.subTest(flag=flag), patch.object(self.s, flag, unavailable):
                self.press("L")
                self.assertFalse(self.s.aircraft_listen)
        row = dict(self.s.aircraft_snapshot.aircraft[0], seen_voice=59)
        self.s.aircraft_snapshot = replace(self.s.aircraft_snapshot, aircraft=(row,))
        self.clock.return_value = 108
        self.assertNotIn("CPDLC voice", self.press("L"))
        self.assertFalse(self.s.aircraft_listen)

    def test_reassignment_between_draw_and_listen_requires_review(self):
        self.press("ENTER")
        updated = dict(self.s.aircraft_snapshot.aircraft[0], voice_channel=126.525)
        self.s.aircraft_snapshot = replace(self.s.aircraft_snapshot, aircraft=(updated,))
        text = self.press("L")
        self.assertFalse(self.s.aircraft_listen)
        self.assertEqual(self.s.aircraft_comms_mhz, 121.5)
        self.assertIn("CPDLC voice 126.525", text)
        self.assertIn("New channel", text)
        self.press("L")
        self.assertTrue(self.s.aircraft_listen)
        self.assertEqual(self.s.aircraft_comms_mhz, 126.525)

    def test_source_change_after_draw_invalidates_listen_target(self):
        self.press("ENTER")
        self.app.engine._apply("aircraft_source", ("acars",))
        self.press("L")
        self.assertFalse(self.s.aircraft_listen)
        self.assertEqual(self.s.aircraft_comms_mhz, 121.5)
