# SPDX-License-Identifier: GPL-3.0-or-later
"""Speech-follow handover, cancellation and coverage with deterministic DSP."""
from collections import deque
from dataclasses import replace
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import airband, fm
from hog.engine import Engine, State
from hog.proto import Capture, HogError, HogTimeout
from hog.radios import AIOV2_PROFILE


class AirbandSpeechEngineTests(unittest.TestCase):
    def setUp(self):
        self.demods = []
        self.detectors = []
        self.vad_answers = deque()
        self.positive = True
        self.on_read = self.on_demod = None
        self.activity = self.patch("hog.engine.airband.activity", return_value=[(118.1, 18.0)])
        self.demod_factory = self.patch("hog.engine.voice.Demodulator", side_effect=self.make_demod)
        self.vad_factory = self.patch("hog.engine.speech.SpeechDetector", side_effect=self.make_detector)
        self.output_factory = self.patch("hog.engine.fm.AudioOutput")
        self.output = self.output_factory.return_value

    def patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def make_demod(self, *args, **kwargs):
        demod = Mock(squelch_open=True, snr_db=18.0, squelch_closed_samples=0)
        demod.audio = np.full(fm.AUDIO_RATE // 10, 0.1 + len(self.demods) / 100,
                             dtype=np.float32)

        def process(*args, **kwargs):
            if self.on_demod is not None:
                self.on_demod()
            return demod.audio

        demod.process.side_effect = process
        self.demods.append(demod)
        return demod

    def make_detector(self):
        detector = Mock(speech_open=False, has_speech=False, closed_samples=0)

        def process(audio):
            positive = self.vad_answers.popleft() if self.vad_answers else self.positive
            detector.speech_open = positive
            detector.has_speech |= positive
            detector.closed_samples = 0 if positive else detector.closed_samples + len(audio)
            return positive

        detector.process.side_effect = process
        self.detectors.append(detector)
        return detector

    def engine(self, speech_scan=True, delay=1.0):
        state = State(profile=AIOV2_PROFILE, mode="ADSB", connected=True,
                      centre_mhz=1090, aircraft_comms_mhz=118.0,
                      aircraft_scan_delay_s=delay)
        engine = Engine(lambda: None, state, threading.Lock())
        engine.radio = Mock(bytes_in=0)
        tuned = [1090.0]
        engine.radio.set_freq.side_effect = lambda mhz: tuned.__setitem__(0, mhz)

        def capture(n, rate, prefetch=True):
            cap = Capture(n, fm.SAMPLE_RATE, tuned[0], b"\x00\x00" * n)
            if self.on_read is not None:
                self.on_read()
            return cap

        engine.radio.read_stream.side_effect = capture
        engine.radio.capture.side_effect = capture
        self.addCleanup(engine._stop_streams)
        engine._apply("aircraft_listen", (True,))
        if speech_scan is not None:
            engine._apply("aircraft_speech_scan" if speech_scan else "aircraft_scan", (True,))
        return engine

    def park(self, engine):
        engine._comms_once()
        self.assertTrue(engine.state.aircraft_scan_holding)
        self.assertIsNotNone(engine._airband_pending_audio)

    def test_scan_controls_switch_modes_and_toggle_without_loading_vad_for_activity(self):
        e = self.engine(speech_scan=False)
        self.vad_factory.assert_not_called()
        self.assertTrue(e.state.aircraft_scan)
        self.assertFalse(e.state.aircraft_scan_speech)
        e._comms_once()
        self.assertTrue(e.state.aircraft_scan_hits)
        e._apply("aircraft_speech_scan", ())
        self.assertTrue(e.state.aircraft_scan_speech)
        self.assertEqual(e.state.aircraft_scan_hits, ())
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertEqual(self.vad_factory.call_count, 1)
        e._apply("aircraft_scan", ())
        self.assertTrue(e.state.aircraft_scan)
        self.assertFalse(e.state.aircraft_scan_speech)
        self.assertEqual(self.vad_factory.call_count, 1)
        e._apply("aircraft_scan", ())
        self.assertFalse(e.state.aircraft_scan)

    def test_missing_optional_backend_preserves_parked_activity_audio_and_intent(self):
        e = self.engine(speech_scan=False)
        e._comms_once()
        e._comms_once()
        key, demod, output = e._fm_key, e._fm_demod, e._fm_output
        hits = e.state.aircraft_scan_hits
        self.vad_factory.side_effect = HogError("Speech detection needs webrtcvad-wheels")
        e.radio.stop_stream.reset_mock()
        self.assertFalse(e._apply("aircraft_speech_scan", ()))
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertFalse(e.state.aircraft_scan_speech)
        self.assertEqual(e.state.aircraft_scan_hits, hits)
        self.assertEqual(e._fm_key, key)
        self.assertIs(e._fm_demod, demod)
        self.assertIs(e._fm_output, output)
        self.assertIn("webrtcvad-wheels", e.state.error)
        e.radio.stop_stream.assert_not_called()

    def test_same_kind_restart_retains_hits_but_mode_switch_clears_hits_not_lockouts(self):
        e = self.engine()
        self.park(e)
        hits = e.state.aircraft_scan_hits
        e._apply("aircraft_scan_skip", ())
        e._apply("aircraft_speech_scan", (False,))
        e._apply("aircraft_speech_scan", (True,))
        self.assertEqual(e.state.aircraft_scan_hits, hits)
        self.assertEqual(e.state.aircraft_scan_skipped, (118.1,))
        e._apply("aircraft_scan", (True,))
        self.assertEqual(e.state.aircraft_scan_hits, ())
        self.assertEqual(e.state.aircraft_scan_skipped, (118.1,))
        self.activity.return_value = [(118.2, 11.0)]
        e._comms_once()
        activity_hits = e.state.aircraft_scan_hits
        e._apply("aircraft_scan", (False,))
        e._apply("aircraft_scan", (True,))
        self.assertEqual(e.state.aircraft_scan_hits, activity_hits)
        e._apply("aircraft_speech_scan", (True,))
        self.assertEqual(e.state.aircraft_scan_hits, ())
        self.assertEqual(e.state.aircraft_scan_skipped, (118.1,))

    def test_rejected_strong_signal_does_not_hide_weaker_speech_in_same_window(self):
        e = self.engine()
        self.activity.return_value = [(118.1, 32.0), (118.2, 12.0), (118.3, 10.0)]
        self.vad_answers.extend((False, True))
        with patch("hog.engine.time.monotonic", return_value=77.0):
            self.park(e)
        self.assertEqual(e.state.aircraft_comms_mhz, 118.2)
        self.assertEqual(e.state.aircraft_scan_hits, ((118.2, 12.0, 77.0),))
        self.assertEqual(self.demod_factory.call_count, 2)
        self.assertIs(e._fm_demod, self.demods[1])
        self.assertIs(e._airband_speech, self.detectors[-1])
        self.assertIsNot(self.detectors[-2], self.detectors[-1])
        self.assertEqual(e.radio.read_stream.call_count, 1)
        self.assertEqual(e.state.aircraft_scan_position, 1)

    def test_buffered_onset_plays_before_next_read_then_continues_same_lo_and_block(self):
        e = self.engine()
        # Noise reduction would hand the output a filtered copy; this test
        # follows the captured onset itself through to playback.
        e.state.rf_denoise = False
        self.park(e)
        lo = airband.scan_windows()[0][0]
        demod, detector = e._fm_demod, e._airband_speech
        onset, timestamp = e._airband_pending_audio
        e.radio.reset_mock()
        self.output.write.assert_not_called()
        e._comms_once()
        self.assertIs(self.output.write.call_args.args[0], onset)
        self.assertEqual(e.state.aircraft_audio_at, timestamp)
        self.assertIsNone(e._airband_pending_audio)
        e.radio.read_stream.assert_not_called()
        e.radio.set_freq.assert_not_called()
        e.radio.stop_stream.assert_not_called()
        self.assertEqual(demod.process.call_count, 1)
        self.assertEqual(detector.process.call_count, 1)
        e._comms_once()
        # Playback after a hit reads on with the pipelined default.
        e.radio.read_stream.assert_called_once_with(fm.BLOCK_SAMPLES, 0)
        e.radio.set_freq.assert_not_called()
        e.radio.sync.assert_not_called()
        e.radio.stop_stream.assert_not_called()
        self.assertEqual(e._airband_follow_lo, lo)
        self.assertIs(e._fm_demod, demod)
        self.assertIs(e._airband_speech, detector)
        self.assertEqual(demod.process.call_count, 2)
        self.assertEqual(detector.process.call_count, 2)

    def test_digital_offsets_follow_actual_window_including_both_band_edges(self):
        e = self.engine()
        windows = airband.scan_windows()
        for index, mhz in ((0, airband.MIN_MHZ), (0, windows[0][1][-1]),
                           (len(windows) - 1, airband.MAX_MHZ)):
            with self.subTest(index=index, mhz=mhz):
                if e.state.aircraft_scan_holding:
                    e._apply("aircraft_scan_next", ())
                e._airband_scan_index = index
                self.activity.return_value = [(mhz, 12.0)]
                self.park(e)
                centre = windows[index][0]
                args = self.demod_factory.call_args.args
                self.assertEqual(args[:2], ("AM", fm.SAMPLE_RATE))
                self.assertAlmostEqual(args[2], (mhz - centre) * 1e6)
                self.assertEqual(e._airband_follow_lo, centre)
                self.assertEqual(e._fm_key[-1], centre)
                e._comms_once()
                e._comms_once()

    def test_queued_changes_discard_probe_after_read_or_demod_even_if_restored(self):
        actions = {
            "pause": (("paused", True),),
            "pause_resume": (("paused", True), ("paused", False)),
            "tune": (("aircraft_comms", 125.0),),
            "gain_restore": (("gain", 4), ("gain", None)),
            "restart": (("aircraft_speech_scan", False), ("aircraft_speech_scan", True)),
            "activity": (("aircraft_scan", True),),
            "close": (("aircraft_listen", False),),
        }
        for stage in ("read", "demod"):
            for name, commands in actions.items():
                with self.subTest(stage=stage, action=name):
                    e = self.engine()

                    def queue_commands():
                        for cmd, value in commands:
                            e.post(cmd, value)

                    self.on_read = queue_commands if stage == "read" else None
                    self.on_demod = queue_commands if stage == "demod" else None
                    e._comms_once()
                    self.assertFalse(e.state.aircraft_scan_holding)
                    self.assertEqual(e.state.aircraft_scan_hits, ())
                    self.assertIsNone(e._airband_pending_audio)
                    self.assertIsNone(e._fm_key)
                    self.assertIsNone(e._airband_follow_lo)
                    e.radio.stop_stream.assert_called()
                    self.output.write.assert_not_called()
                    if name == "tune":
                        self.assertEqual(e.state.aircraft_comms_mhz, 125.0)
                    self.on_read = self.on_demod = None

    def test_manual_tuning_discards_pending_onset_before_playback(self):
        e = self.engine()
        self.park(e)
        e.post("aircraft_comms", 125.0)
        e._comms_once()
        self.output.write.assert_not_called()
        self.assertEqual(e.state.aircraft_comms_mhz, 125.0)
        self.assertFalse(e.state.aircraft_scan)
        self.assertIsNone(e._airband_pending_audio)

    def test_skip_excludes_channel_next_keeps_it_eligible_and_clear_retains_stream(self):
        e = self.engine()
        self.park(e)
        e._apply("aircraft_scan_next", ())
        self.assertEqual(e.state.aircraft_scan_skipped, ())
        e._airband_scan_index = 0
        self.park(e)
        e._apply("aircraft_scan_skip", ())
        self.assertEqual(e.state.aircraft_scan_skipped, (118.1,))
        e._airband_scan_index = 0
        self.activity.return_value = [(118.1, 32.0), (118.2, 12.0)]
        before = self.demod_factory.call_count
        self.park(e)
        self.assertEqual(e.state.aircraft_comms_mhz, 118.2)
        self.assertEqual(self.demod_factory.call_count - before, 1)
        key, pending = e._fm_key, e._airband_pending_audio
        e.radio.stop_stream.reset_mock()
        e._apply("aircraft_scan_clear", ())
        self.assertEqual(e.state.aircraft_scan_skipped, ())
        self.assertEqual(e._fm_key, key)
        self.assertIs(e._airband_pending_audio, pending)
        e.radio.stop_stream.assert_not_called()

    def test_no_rf_hit_and_rejected_speech_stop_owned_probe_stream(self):
        e = self.engine()
        for hits in ([], [(120.1, 20.0)]):
            with self.subTest(hits=hits):
                self.activity.return_value = hits
                self.positive = False
                e.radio.reset_mock()
                before = self.demod_factory.call_count
                e._comms_once()
                self.assertEqual(self.demod_factory.call_count - before, len(hits))
                self.assertFalse(e.state.aircraft_scan_holding)
                self.assertIsNone(e._fm_key)
                self.assertIsNone(e._airband_pending_audio)
                # A miss stops the stream at once: the probe must not have
                # queued a second block for the stop to wait on and discard.
                e.radio.read_stream.assert_called_once_with(fm.BLOCK_SAMPLES, 0, prefetch=False)
                e.radio.stop_stream.assert_called_once()

    def test_speech_silence_resumes_even_with_open_rf_and_does_not_use_wall_clock(self):
        e = self.engine()
        self.park(e)
        e._comms_once()  # Buffered opening is heard once.
        detector, demod = e._airband_speech, e._fm_demod
        self.positive = False
        with patch("hog.engine.time.monotonic", return_value=1e9):
            for _ in range(9):
                e._comms_once()
                self.assertTrue(e.state.aircraft_scan_holding)
            self.assertEqual(detector.closed_samples, 43_200)
            self.assertTrue(demod.squelch_open)
            self.assertEqual(demod.squelch_closed_samples, 0)
            self.assertIn("Speech quiet", e.state.fm_status)
            e._comms_once()
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertTrue(e.state.aircraft_scan_speech)
        self.assertEqual(detector.closed_samples, fm.AUDIO_RATE)
        self.assertIsNone(e._fm_key)

    def test_new_speech_resets_reply_wait_even_if_rf_has_stayed_open(self):
        e = self.engine()
        self.park(e)
        e._comms_once()
        self.positive = False
        for _ in range(9):
            e._comms_once()
        detector = e._airband_speech
        self.positive = True
        e._comms_once()
        self.assertEqual(detector.closed_samples, 0)
        self.assertTrue(e.state.aircraft_scan_holding)
        self.positive = False
        for _ in range(9):
            e._comms_once()
            self.assertTrue(e.state.aircraft_scan_holding)
        e._comms_once()
        self.assertFalse(e.state.aircraft_scan_holding)

    def test_reception_gaps_reset_detector_and_quiet_interval(self):
        for gap in ("pause", "gain", "reconnect"):
            with self.subTest(gap=gap):
                self.positive = True
                e = self.engine()
                self.park(e)
                e._comms_once()
                self.positive = False
                for _ in range(9):
                    e._comms_once()
                detector = e._airband_speech
                demod = e._fm_demod
                if gap == "pause":
                    e._apply("paused", (True,))
                    e._apply("paused", (False,))
                elif gap == "gain":
                    e._apply("gain", (4,))
                else:
                    e._stop_streams()
                e._comms_once()
                self.assertTrue(e.state.aircraft_scan_holding)
                self.assertIsNot(e._airband_speech, detector)
                self.assertIsNot(e._fm_demod, demod)
                self.assertEqual(e._airband_speech.closed_samples, 4800)
                self.assertEqual(detector.closed_samples, 43_200)

    def test_audio_failure_stays_explicit_and_does_not_expire_unheard_hit(self):
        e = self.engine()
        self.park(e)
        error = "Audio output stopped; check the default ALSA sound device"
        self.output.start.side_effect = HogError(error)
        e._comms_once()
        self.assertEqual(e.state.error, error)
        self.assertEqual(e.state.fm_status, error)
        self.assertTrue(e.state.connected)
        self.assertTrue(e.state.aircraft_scan_holding)
        reads = e.radio.read_stream.call_count
        self.positive = False
        with patch("hog.engine.time.monotonic", return_value=1e9), \
                patch.object(e, "_drain_cmds"):
            e._comms_once()
        self.assertEqual(e.radio.read_stream.call_count, reads)
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.fm_status, error)
        e._apply("aircraft_scan_next", ())
        self.activity.return_value = []
        e._comms_once()
        self.assertEqual(e.radio.read_stream.call_count, reads + 1)
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.error, error)

    def test_failed_speech_follow_waits_for_operator_then_recovers_ordinary_playback(self):
        for action in ("stop", "activity", "tune", "same_channel", "monitor", "restart"):
            with self.subTest(action=action):
                e = self.engine()
                self.park(e)
                e._comms_once()
                error = "Speech detection failed: backend error"
                e._airband_speech.process.side_effect = HogError(error)
                writes = self.output.write.call_count
                e._comms_once()
                self.assertEqual(e._airband_speech_error, error)
                self.assertEqual(e._fm_audio_error, "")
                self.assertEqual(e.state.error, error)
                self.assertTrue(e.state.aircraft_scan_speech)
                self.assertIsNone(e._fm_key)
                reads = e.radio.read_stream.call_count
                with patch.object(e, "_drain_cmds"):
                    e._comms_once()
                self.assertEqual(e.radio.read_stream.call_count, reads)
                self.assertEqual(self.output.write.call_count, writes)

                if action in ("stop", "restart"):
                    e._apply("aircraft_speech_scan", (False,))
                    if action == "restart":
                        e._apply("aircraft_speech_scan", (True,))
                elif action == "activity":
                    e._apply("aircraft_scan", (True,))
                elif action in ("tune", "same_channel"):
                    mhz = 125.0 if action == "tune" else e.state.aircraft_comms_mhz
                    e._apply("aircraft_comms", (mhz,))
                else:
                    e._apply("voice_squelch", (-40,))
                if e.state.aircraft_scan:
                    e._comms_once()
                e._comms_once()
                self.assertEqual(e._airband_speech_error, "")
                self.assertEqual(e.state.error, "")
                self.assertEqual(self.output.write.call_count, writes + 1)

    def test_speech_probe_backend_failure_does_not_retry_or_advance_without_operator(self):
        for stage in ("construct", "process"):
            with self.subTest(stage=stage):
                e = self.engine()
                error = "Cannot start speech detector" if stage == "construct" else "Speech detection failed"
                if stage == "construct":
                    self.vad_factory.side_effect = HogError(error)
                else:
                    def broken_detector():
                        detector = self.make_detector()
                        detector.process.side_effect = HogError(error)
                        return detector
                    self.vad_factory.side_effect = broken_detector
                e._comms_once()
                self.assertEqual(e.state.error, error)
                self.assertEqual(e._fm_audio_error, "")
                self.assertFalse(e.state.aircraft_scan_holding)
                self.assertIsNone(e._fm_key)
                self.assertIsNone(e._airband_pending_audio)
                e.radio.stop_stream.assert_called_once()
                with patch.object(e, "_drain_cmds"):
                    e._comms_once()
                self.assertEqual(e.radio.read_stream.call_count, 1)
                self.assertEqual(e.state.aircraft_scan_position, 0)
                self.vad_factory.side_effect = self.make_detector
                e._apply("aircraft_speech_scan", (False,))
                e._apply("aircraft_speech_scan", (True,))
                self.park(e)
                e._comms_once()
                self.assertEqual(e.state.error, "")

    def test_leaving_failed_speech_preserves_real_output_and_unrelated_errors(self):
        e = self.engine()
        self.park(e)
        output_error = "Audio output stopped; check the default ALSA sound device"
        self.output.start.side_effect = HogError(output_error)
        e._comms_once()
        self.assertEqual(e._fm_audio_error, output_error)
        e._apply("aircraft_scan_next", ())
        speech_error = "Cannot start speech detector"
        self.vad_factory.side_effect = HogError(speech_error)
        e._comms_once()
        self.assertEqual(e._airband_speech_error, speech_error)
        unrelated = "cannot save capture: permission denied"
        e.state.error = unrelated
        e._apply("aircraft_speech_scan", (False,))
        self.assertEqual(e._airband_speech_error, "")
        self.assertEqual(e._fm_audio_error, output_error)
        self.assertEqual(e.state.error, unrelated)
        with patch.object(e, "_drain_cmds"):
            e._comms_once()
        self.output.write.assert_not_called()
        self.assertEqual(e.state.fm_status, output_error)
        self.assertEqual(e.state.error, unrelated)

    def test_malformed_probe_and_failed_read_are_cleaned_up_by_serve(self):
        changes = ({"rate_hz": 1}, {"mhz": float("nan")}, {"mhz": 125.0},
                   {"n": 1}, {"iq": b"short"}, {"iq": bytearray(480_000)})
        for change in (*changes, HogTimeout("speech probe read")):
            with self.subTest(change=type(change).__name__ if isinstance(change, Exception)
                              else tuple(change)):
                e = self.engine()
                original = e.radio.read_stream.side_effect

                def malformed(*args, **kwargs):
                    if isinstance(change, Exception):
                        raise change
                    return replace(original(*args, **kwargs), **change)

                e.radio.read_stream.side_effect = malformed

                def end_after_error(*args):
                    e.post("quit")
                    return False

                # Timeout recovery does not normally wait after successful
                # sync; terminate there after its error has been recorded.
                if isinstance(change, HogTimeout):
                    e.radio.sync.side_effect = end_after_error
                with patch.object(e, "_wait", side_effect=end_after_error):
                    self.assertFalse(e._serve())
                self.assertIn("speech", e.state.error.lower())
                self.assertFalse(e.state.aircraft_scan_holding)
                self.assertIsNone(e._fm_key)
                self.assertIsNone(e._airband_pending_audio)
                e.radio.stop_stream.assert_called_once()

    def test_bounded_candidate_batches_rotate_to_lower_ranked_speech(self):
        e = self.engine()
        first_window = airband.scan_windows()[0][1]
        hits = [(first_window[index], 30.0 - index) for index in range(11)]
        self.activity.side_effect = lambda iq, rate, centre, carriers, threshold: (
            hits if carriers == first_window else [])
        self.positive = False
        e._comms_once()
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertEqual(self.demod_factory.call_count, 8)
        self.assertEqual(e._airband_speech_cursor[0], 8)
        # Let the real index traverse the remaining band, then revisit the
        # crowded window. Lower-ranked speech gets tested on this visit.
        for _ in range(len(airband.scan_windows()) - 1):
            e._comms_once()
        self.assertEqual(self.demod_factory.call_count, 8)
        self.vad_answers.extend((False, False, True))
        self.park(e)
        self.assertEqual(e.state.aircraft_comms_mhz, hits[10][0])
        self.assertEqual(self.demod_factory.call_count, 11)
        self.assertEqual(e.radio.read_stream.call_count, len(airband.scan_windows()) + 1)
        e._apply("aircraft_speech_scan", (False,))
        e._apply("aircraft_speech_scan", (True,))
        self.assertEqual(e._airband_speech_cursor, {})


if __name__ == "__main__":
    unittest.main()
