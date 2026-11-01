# SPDX-License-Identifier: GPL-3.0-or-later
"""Scan controls preserve listening intent across radio acquisition gaps."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.engine import Engine, State, airband_frequency
from hog.proto import Capture, HogError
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
        self.demod.squelch_closed_samples = 0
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
        key, demod = e._fm_key, e._fm_demod
        self.demod.squelch_closed_samples = 2 * fm.AUDIO_RATE
        e.radio.stop_stream.reset_mock()
        self.assertEqual(e.state.aircraft_scan_delay_s, 3.0)
        for expected in (5.0, 10.0, 1.0, 3.0):
            self.assertFalse(e._apply("aircraft_scan_delay", ()))
            self.assertEqual(e.state.aircraft_scan_delay_s, expected)
            self.assertEqual(self.demod.squelch_closed_samples, 2 * fm.AUDIO_RATE)
            self.assertEqual(e._fm_key, key)
            self.assertIs(e._fm_demod, demod)
            self.assertTrue(e.state.aircraft_scan_holding)
        e.radio.stop_stream.assert_not_called()

    def test_reselecting_current_channel_reports_stopped_scan_without_new_audio(self):
        for parked in (False, True):
            with self.subTest(parked=parked):
                e = self.engine()
                if parked:
                    e._comms_once()
                    e._comms_once()
                channel = e.state.aircraft_comms_mhz
                key, demod = e._fm_key, e._fm_demod
                e.radio.stop_stream.reset_mock()
                self.assertTrue(e._apply("aircraft_comms", (channel,)))
                self.assertFalse(e.state.aircraft_scan)
                self.assertEqual(e.state.fm_status, "Scan stopped at %s MHz" % airband_frequency(channel))
                self.assertEqual(e._fm_key, key)
                self.assertIs(e._fm_demod, demod)
                e.radio.stop_stream.assert_not_called()

    def test_repeated_resume_preserves_parked_audio_and_quiet_wait(self):
        e = self.engine()
        e._comms_once()
        e._comms_once()
        key, demod = e._fm_key, e._fm_demod
        self.demod.squelch_open = False
        self.demod.squelch_closed_samples = 2 * fm.AUDIO_RATE
        e.radio.stop_stream.reset_mock()
        e.post("paused", False)
        e._comms_once()
        self.assertEqual(e._fm_key, key)
        self.assertIs(e._fm_demod, demod)
        self.assertIn("scan resumes in 1 s", e.state.fm_status)
        self.assertEqual(self.output.write.call_count, 2)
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
        self.demod.squelch_closed_samples = 2 * fm.AUDIO_RATE
        e._apply("aircraft_scan_delay", ())  # 3 -> 5 seconds
        e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertIn("scan resumes in 3 s", e.state.fm_status)
        self.demod.squelch_closed_samples = 4 * fm.AUDIO_RATE
        e._apply("aircraft_scan_delay", ())  # 5 -> 10 seconds
        e._comms_once()
        self.assertIn("scan resumes in 6 s", e.state.fm_status)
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

    def test_hit_age_uses_acquisition_time_before_processing_and_controls(self):
        e = self.engine()
        clock = [100.0]

        def slow_activity(*args):
            clock[0] = 110.0
            e.post("fm_volume", 0.1)
            return [(121.508333, 12.0)]

        self.activity.side_effect = slow_activity
        with patch("hog.engine.time.monotonic", side_effect=lambda: clock[0]):
            e._comms_once()
        self.assertEqual(e.state.aircraft_scan_hits, ((121.508333, 12.0, 100.0),))
        self.assertEqual(e.state.fm_volume, 0.6)

    def test_audio_failure_keeps_scanning_available_without_expiring_a_parked_hit(self):
        e = self.engine()
        e._comms_once()
        error = "Audio output stopped; check the default ALSA sound device"
        self.output.start.side_effect = HogError(error)
        e._comms_once()
        self.assertTrue(e.state.connected)
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.fm_status, error)
        reads = e.radio.read_stream.call_count

        e._apply("aircraft_scan_next", ())
        self.activity.return_value = []
        e._comms_once()
        self.assertEqual(e.radio.capture.call_count, 2)
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertIn("Scanning", e.state.fm_status)
        self.assertEqual(e.state.error, error)

        self.activity.return_value = [(122.5, 10.0)]
        e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        with patch.object(e, "_drain_cmds"), patch("hog.engine.time.monotonic", return_value=1e9):
            e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.fm_status, error)
        self.assertEqual(e.radio.read_stream.call_count, reads)
        self.output.start.assert_called_once()

        e._apply("aircraft_scan_skip", ())
        e._comms_once()
        self.assertEqual(e.radio.capture.call_count, 4)
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.aircraft_scan_skipped, (122.5,))

    def test_scan_can_start_after_manual_listening_audio_fails(self):
        e = self.engine()
        e._apply("aircraft_scan", (False,))
        error = "Audio needs aplay; install alsa-utils"
        self.output.start.side_effect = HogError(error)
        e._comms_once()
        self.activity.return_value = []
        e._apply("aircraft_scan", (True,))
        e._comms_once()
        e.radio.capture.assert_called_once()
        self.assertTrue(e.state.aircraft_scan)
        self.assertEqual(e.state.error, error)

        e._apply("aircraft_scan", (False,))
        e._apply("aircraft_comms", (118.1,))
        with patch.object(e, "_drain_cmds"):
            e._comms_once()
        self.assertEqual(e.state.fm_status, error)
        self.output.start.assert_called_once()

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

    def test_acquisition_gap_discards_pending_window_and_retries_it(self):
        commands = (
            (("paused", True), ("paused", False)),
            (("gain", 4), ("gain", None)),
            (("capture", 16384),),
        )
        for pending in commands:
            with self.subTest(commands=pending):
                e = self.engine()
                capture = e.radio.capture.side_effect
                first = True

                def queued_capture(*args):
                    nonlocal first
                    cap = capture(*args)
                    if first:
                        first = False
                        for command, value in pending:
                            e.post(command, value)
                    return cap

                e.radio.capture.side_effect = queued_capture
                with patch.object(e, "_capture"):
                    e._comms_once()
                    self.assertEqual(e.state.aircraft_comms_mhz, 121.5)
                    self.assertEqual(e.state.aircraft_scan_hits, ())
                    self.assertFalse(e.state.aircraft_scan_holding)
                    self.assertEqual(e.state.aircraft_scan_position, 0)
                    first_tune = e.radio.set_freq.call_args
                    e._comms_once()
                self.assertEqual(e.radio.set_freq.call_count, 2)
                self.assertEqual(e.radio.set_freq.call_args, first_tune)
                self.assertTrue(e.state.aircraft_scan_holding)
                self.assertEqual(e.state.aircraft_comms_mhz, 121.508333)
                self.assertEqual(e.state.aircraft_scan_position, 2)

    def test_harmless_controls_preserve_pending_window(self):
        e = self.engine()
        capture = e.radio.capture.side_effect

        def queued_capture(*args):
            cap = capture(*args)
            e.post("aircraft_scan_delay")
            e.post("fm_volume", 0.1)
            e.post("gain", e.state.gain)
            return cap

        e.radio.capture.side_effect = queued_capture
        e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.aircraft_comms_mhz, 121.508333)
        self.assertEqual(e.state.aircraft_scan_position, 2)
        self.assertEqual(e.state.aircraft_scan_delay_s, 5.0)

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
