# SPDX-License-Identifier: GPL-3.0-or-later
"""Scan controls preserve listening intent across radio acquisition gaps."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.engine import Engine, State, airband_frequency
from hog.proto import Capture
from hog.radios import AIOV2_PROFILE


class AirbandControlsTests(unittest.TestCase):
    def engine(self):
        engine = Engine(lambda: None, State(profile=AIOV2_PROFILE, mode="ADSB", connected=True,
                                          centre_mhz=1090), threading.Lock())
        engine.radio = Mock(bytes_in=0)
        tuned = [1090.0]
        engine.radio.set_freq.side_effect = lambda mhz: tuned.__setitem__(0, mhz)
        capture = lambda n, rate: Capture(n, fm.SAMPLE_RATE, tuned[0], b"\x00\x00" * n)
        engine.radio.capture.side_effect = capture
        engine.radio.read_stream.side_effect = capture
        audio_patch = patch("hog.engine.fm.AudioOutput")
        self.output = audio_patch.start().return_value
        self.addCleanup(audio_patch.stop)
        demod_patch = patch("hog.engine.voice.Demodulator")
        self.demod = demod_patch.start().return_value
        self.demod.squelch_open, self.demod.snr_db = True, 12.0
        self.demod.process.return_value = np.zeros(4800, dtype=np.float32)
        self.addCleanup(demod_patch.stop)
        activity_patch = patch("hog.engine.airband.activity", return_value=[(121.508333, 12.0)])
        self.activity = activity_patch.start()
        self.addCleanup(activity_patch.stop)
        self.addCleanup(engine._stop_streams)
        engine._apply("aircraft_listen", (True,))
        engine._apply("aircraft_scan", (True,))
        return engine

    def test_next_resumes_without_locking_out_the_channel(self):
        e = self.engine()
        self.assertFalse(e._apply("aircraft_scan_next", ()))
        e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        e._comms_once()
        self.assertTrue(e._apply("aircraft_scan_next", ()))
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.aircraft_scan_skipped, ())
        self.assertIsNone(e._fm_key)
        # The same carrier remains eligible on a future capture.
        e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.aircraft_comms_mhz, 121.508333)

    def test_clear_lockouts_does_not_interrupt_playback(self):
        e = self.engine()
        e._comms_once()
        e._apply("aircraft_scan_skip", ())
        self.assertEqual(e.state.aircraft_scan_skipped, (121.508333,))
        e._apply("aircraft_scan", (False,))
        e._comms_once()
        key, demod = e._fm_key, e._fm_demod
        e.radio.stop_stream.reset_mock()
        self.assertFalse(e._apply("aircraft_scan_clear", ()))
        self.assertEqual(e.state.aircraft_scan_skipped, ())
        self.assertEqual(e._airband_skip, set())
        self.assertEqual(e._fm_key, key)
        self.assertIs(e._fm_demod, demod)
        e.radio.stop_stream.assert_not_called()
        e._apply("aircraft_scan", (True,))
        e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)

    def test_reply_wait_cycles_without_interrupting_the_parked_channel(self):
        e = self.engine()
        e._comms_once()
        e._comms_once()
        key, demod, hold = e._fm_key, e._fm_demod, e._airband_hold
        e.radio.stop_stream.reset_mock()
        self.assertEqual(e.state.aircraft_scan_delay_s, 3.0)
        for expected in (5.0, 10.0, 1.0, 3.0):
            self.assertFalse(e._apply("aircraft_scan_delay", ()))
            self.assertEqual(e.state.aircraft_scan_delay_s, expected)
            self.assertEqual(e._airband_hold, hold)
            self.assertEqual(e._fm_key, key)
            self.assertIs(e._fm_demod, demod)
            self.assertTrue(e.state.aircraft_scan_holding)
        e.radio.stop_stream.assert_not_called()

    def test_reply_wait_keeps_queued_intent_and_survives_panel_reentry(self):
        e = self.engine()
        for _ in range(3):
            e.post("aircraft_scan_delay")
        e._drain_cmds()
        self.assertEqual(e.state.aircraft_scan_delay_s, 1.0)
        e._apply("aircraft_listen", (False,))
        e._apply("aircraft_scan_delay", ())
        self.assertEqual(e.state.aircraft_scan_delay_s, 1.0)
        e._apply("aircraft_listen", (True,))
        self.assertEqual(e.state.aircraft_scan_delay_s, 1.0)
        e._apply("mode", ("LIVE",))
        e._apply("aircraft_scan_delay", ())
        self.assertEqual(e.state.aircraft_scan_delay_s, 1.0)

    def test_reply_wait_changes_apply_to_the_current_quiet_interval(self):
        e = self.engine()
        e._comms_once()
        self.demod.squelch_open = False
        with patch("hog.engine.time.monotonic", return_value=100.0):
            e._comms_once()
        with patch("hog.engine.time.monotonic", return_value=102.0):
            e._apply("aircraft_scan_delay", ())  # 3 -> 5 seconds
            e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertIn("scan resumes in 3 s", e.state.fm_status)
        with patch("hog.engine.time.monotonic", return_value=104.0):
            e._apply("aircraft_scan_delay", ())  # 5 -> 10 seconds
            e._comms_once()
        self.assertIn("scan resumes in 6 s", e.state.fm_status)
        with patch("hog.engine.time.monotonic", return_value=104.1):
            e._apply("aircraft_scan_delay", ())  # 10 -> 1 second
            e._comms_once()
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertTrue(e.state.aircraft_scan)

    def test_recent_hits_keep_their_ages_across_scan_restarts(self):
        e = self.engine()
        e._comms_once()
        hits = e.state.aircraft_scan_hits
        e._apply("aircraft_scan", (False,))
        e._apply("aircraft_scan", (True,))
        self.assertEqual(e.state.aircraft_scan_hits, hits)
        e._apply("aircraft_listen", (False,))
        self.assertEqual(e.state.aircraft_scan_hits, ())
        self.assertFalse(e.state.aircraft_scan_holding)

    def test_successful_scan_start_clears_only_the_resolved_squelch_error(self):
        e = self.engine()
        e._apply("voice_squelch", (-8,))
        e._apply("aircraft_scan", (True,))
        self.assertFalse(e.state.aircraft_scan)
        self.assertIn("above 0 dB", e.state.error)
        e._apply("voice_squelch", (1,))
        e._apply("aircraft_scan", (True,))
        self.assertTrue(e.state.aircraft_scan)
        self.assertEqual(e.state.error, "")
        for error in ("Audio output failed", "radio failed: USB"):
            with self.subTest(error=error):
                e._apply("aircraft_scan", (False,))
                e.state.error = error
                e._apply("aircraft_scan", (True,))
                self.assertEqual(e.state.error, error)

    def test_zero_squelch_ends_a_parked_scan_without_a_playback_gap(self):
        e = self.engine()
        e._comms_once()
        e._comms_once()
        key, demod = e._fm_key, e._fm_demod
        e.radio.stop_stream.reset_mock()
        e._apply("voice_squelch", (-8,))
        self.assertFalse(e.state.aircraft_scan)
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertTrue(e.state.aircraft_listen)
        self.assertEqual(e._fm_key, key)
        self.assertIs(e._fm_demod, demod)
        e.radio.stop_stream.assert_not_called()
        e._comms_once()
        self.assertEqual(self.demod.process.call_args.kwargs, {"squelch_db": 0})
        self.assertEqual(self.output.write.call_count, 2)

    def test_pending_capture_cannot_park_a_restarted_or_reconfigured_scan(self):
        commands = (
            (("aircraft_scan", False), ("aircraft_scan", True)),
            (("voice_squelch", 10),),
            (("voice_squelch", -8),),
            (("gain", 10),),
        )
        for pending in commands:
            with self.subTest(commands=pending):
                e = self.engine()
                capture = e.radio.capture.side_effect

                def queued_capture(*args):
                    for command, value in pending:
                        e.post(command, value)
                    return capture(*args)

                e.radio.capture.side_effect = queued_capture
                e._comms_once()
                self.assertEqual(e.state.aircraft_comms_mhz, 121.5)
                self.assertEqual(e.state.aircraft_scan_hits, ())
                self.assertFalse(e.state.aircraft_scan_holding)
                self.assertEqual(e.state.aircraft_scan_position, 0)

    def test_fractional_carrier_statuses_preserve_tuning_precision(self):
        e = self.engine()
        e._comms_once()
        self.assertIn("121.508333 MHz", e.state.fm_status)
        self.assertIn("121.508333 MHz", e.state.aircraft_status)
        e._apply("aircraft_scan_skip", ())
        self.assertIn("121.508333 MHz", e.state.fm_status)
        for mhz, expected in ((121.5, "121.500"), (118.0, "118.000"),
                              (121.508333, "121.508333"), (1740, "1740.000")):
            self.assertEqual(airband_frequency(mhz), expected)


if __name__ == "__main__":
    unittest.main()
