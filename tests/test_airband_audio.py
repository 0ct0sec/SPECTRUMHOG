# SPDX-License-Identifier: GPL-3.0-or-later
"""Parked scan timing measures reception, including after acquisition gaps."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.engine import Engine, State
from hog.proto import Capture, HogProtocolError, HogTimeout
from hog.radios import AIOV2_PROFILE


def airband_iq(modulation=0.0, amplitude=50.0, neighbors=False):
    """One receive block with a carrier, optional speech tone and RF neighbors."""
    t = np.arange(fm.BLOCK_SAMPLES) / fm.SAMPLE_RATE
    signal = (amplitude * (1 + modulation * np.cos(2 * np.pi * 1000 * t))
              * np.exp(2j * np.pi * 250_000 * t))
    if neighbors:
        for direction in (-1, 1):
            signal += (30 * (1 + 0.3 * np.cos(2 * np.pi * 2000 * t))
                       * np.exp(2j * np.pi * (250_000 + direction * 125_000 / 3) * t))
    rng = np.random.default_rng(34)
    signal += rng.normal(0, 2, len(t)) + 1j * rng.normal(0, 2, len(t))
    return np.column_stack((signal.real, signal.imag)).round().clip(-128, 127).astype(np.int8).tobytes()


class AirbandAudioTests(unittest.TestCase):
    def engine(self, delay=1.0):
        state = State(profile=AIOV2_PROFILE, mode="ADSB", connected=True,
                      centre_mhz=1090, aircraft_scan_delay_s=delay)
        engine = Engine(lambda: None, state, threading.Lock())
        engine.radio = Mock(bytes_in=0)
        self.quiet_iq = np.random.default_rng(25).normal(0, 10, fm.BLOCK_SAMPLES * 2).round().astype(np.int8).tobytes()
        self.iq = self.quiet_iq
        tuned = [1090.0]
        engine.radio.set_freq.side_effect = lambda mhz: tuned.__setitem__(0, mhz)
        engine.radio.read_stream.side_effect = lambda n, rate: Capture(
            n, fm.SAMPLE_RATE, tuned[0], self.iq)
        audio_patch = patch("hog.engine.fm.AudioOutput")
        self.output = audio_patch.start().return_value
        self.addCleanup(audio_patch.stop)
        self.addCleanup(engine._stop_streams)
        engine._apply("aircraft_listen", (True,))
        engine._apply("aircraft_scan", (True,))
        state.aircraft_scan_holding = True
        return engine

    def test_airband_listening_records_the_parked_channel(self):
        e = self.engine()
        e.state.aircraft_scan_holding = False
        e._apply("aircraft_scan", (False,))
        e._apply("audio_record", (True,))
        with patch("hog.engine.audiorec.Recorder") as recorder_class:
            recorder_class.return_value.seconds = 0.1
            recorder_class.return_value.path = "x.wav"
            e._comms_once()
            self.assertRegex(recorder_class.call_args.args[0], r"^captures/hog_121\.5MHz_airband_")
            self.assertEqual(recorder_class.call_args.kwargs, {"skip_silence": True})
            recorder_class.return_value.write.assert_called_once()
            self.assertEqual(e.state.audio_record_path, "x.wav")
            e._apply("aircraft_listen", (False,))
            recorder_class.return_value.close.assert_called_once()
            self.assertTrue(e.state.audio_record)
            self.assertEqual(e.state.audio_record_path, "")

    def test_slow_initial_retune_still_gets_the_full_quiet_delay(self):
        e = self.engine()
        with patch("hog.engine.time.monotonic", return_value=100.0):
            e._comms_once()
            self.output.write.assert_called_once()
            # Ten 100 ms blocks include 20 ms of estimator startup. Even
            # buffered blocks consumed with no clock advance count normally.
            for _ in range(9):
                e._comms_once()
            self.assertTrue(e.state.aircraft_scan_holding)
            self.assertEqual(e._fm_demod.squelch_closed_samples, 47_040)
            self.assertIn("scan resumes in 1 s", e.state.fm_status)
            e._comms_once()
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertEqual(self.output.write.call_count, 10)

    def test_delayed_read_does_not_count_unobserved_time_as_silence(self):
        e = self.engine(delay=3.0)
        with patch("hog.engine.time.monotonic", return_value=10.0):
            e._comms_once()
        demod = e._fm_demod
        with patch("hog.engine.time.monotonic", return_value=100.0):
            e._comms_once()
        self.assertIs(e._fm_demod, demod)
        self.assertEqual(demod.squelch_closed_samples, 8640)
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertIn("scan resumes in 3 s", e.state.fm_status)
        self.assertEqual(self.output.write.call_count, 2)

    def test_pause_gain_and_stream_recovery_restart_the_quiet_delay(self):
        for gap in ("pause", "gain", "reconnect"):
            with self.subTest(gap=gap):
                e = self.engine()
                for _ in range(9):
                    e._comms_once()
                demod = e._fm_demod
                if gap == "pause":
                    e._apply("paused", (True,))
                    e._apply("paused", (False,))
                elif gap == "gain":
                    e._apply("gain", (4,))
                else:
                    # Radio recovery drops all stream/DSP state, preserving
                    # the operator's parked scan intent for the next read.
                    e._stop_streams()
                with patch("hog.engine.time.monotonic", return_value=100.0):
                    e._comms_once()
                self.assertTrue(e.state.aircraft_scan_holding)
                self.assertIsNot(e._fm_demod, demod)
                self.assertEqual(e._fm_demod.squelch_closed_samples, 3840)
                for _ in range(9):
                    e._comms_once()
                self.assertTrue(e.state.aircraft_scan_holding)
                e._comms_once()
                self.assertFalse(e.state.aircraft_scan_holding)

    def test_new_transmission_refreshes_the_selected_quiet_delay(self):
        e = self.engine()
        for _ in range(9):
            e._comms_once()
        demod = e._fm_demod
        self.assertGreater(demod.squelch_closed_samples, fm.AUDIO_RATE * 0.8)
        t = np.arange(fm.BLOCK_SAMPLES) / fm.SAMPLE_RATE
        carrier = 50 * (1 + 0.3 * np.cos(2 * np.pi * 1000 * t)) * np.exp(2j * np.pi * 250_000 * t)
        self.iq = np.column_stack((carrier.real, carrier.imag)).round().astype(np.int8).tobytes()
        e._comms_once()
        self.assertTrue(e.state.voice_squelch_open)
        self.assertEqual(demod.squelch_closed_samples, 0)
        self.iq = self.quiet_iq
        for _ in range(30):
            e._comms_once()
            if not e.state.aircraft_scan_holding:
                self.assertGreaterEqual(demod.squelch_closed_samples, fm.AUDIO_RATE)
                break
            self.assertLess(demod.squelch_closed_samples, fm.AUDIO_RATE)
        else:
            self.fail("scan did not resume after the transmission and reply wait")

    def test_strong_silent_carrier_cannot_hold_the_scan_forever(self):
        e = self.engine()
        self.iq = airband_iq()
        e._comms_once()
        demod = e._fm_demod
        self.assertGreater(demod.snr_db, 30)
        for _ in range(20):
            e._comms_once()
            if not e.state.aircraft_scan_holding:
                break
        else:
            self.fail("silent carrier kept the scan parked")
        self.assertGreaterEqual(demod.squelch_closed_samples, fm.AUDIO_RATE)
        self.assertEqual(e.state.fm_status, "Scanning airband 118-137 MHz")

    def test_speech_on_an_existing_carrier_refreshes_the_reply_wait(self):
        e = self.engine()
        self.iq = airband_iq()
        for _ in range(9):
            e._comms_once()
        demod = e._fm_demod
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertGreater(demod.squelch_closed_samples, fm.AUDIO_RATE * 0.4)
        self.iq = airband_iq(modulation=0.3)
        e._comms_once()
        self.assertTrue(e.state.voice_squelch_open)
        self.assertEqual(demod.squelch_closed_samples, 0)
        self.assertEqual(e.state.fm_status, "Scan holding")
        self.assertGreater(np.std(self.output.write.call_args.args[0]), 0.1)

        # Key-up can outlast the speech. The same carrier must become quiet
        # again and use the selected reply wait, without needing RF silence.
        self.iq = airband_iq()
        for _ in range(30):
            e._comms_once()
            if not e.state.aircraft_scan_holding:
                self.assertGreaterEqual(demod.squelch_closed_samples, fm.AUDIO_RATE)
                break
            self.assertLess(demod.squelch_closed_samples, fm.AUDIO_RATE)
        else:
            self.fail("scan did not resume when speech ended on a keyed carrier")

    def test_monitor_bypasses_speech_detection_without_restarting_audio(self):
        e = self.engine()
        self.iq = airband_iq()
        for _ in range(3):
            e._comms_once()
        demod = e._fm_demod
        self.assertFalse(e.state.voice_squelch_open)
        e._apply("voice_squelch", (-8,))
        self.iq = self.quiet_iq
        e._comms_once()
        self.assertIs(e._fm_demod, demod)
        self.assertTrue(e.state.aircraft_listen)
        self.assertFalse(e.state.aircraft_scan)
        self.assertTrue(e.state.voice_squelch_open)
        self.assertEqual(demod.squelch_closed_samples, 0)
        self.assertGreater(np.std(self.output.write.call_args.args[0]), 0.01)

    def test_speech_survives_both_nearby_reference_channels_being_occupied(self):
        e = self.engine()
        self.iq = airband_iq(modulation=0.5, amplitude=8, neighbors=True)
        for _ in range(3):
            e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertTrue(e.state.voice_squelch_open)
        self.assertGreater(e.state.fm_snr_db, 20)
        self.assertEqual(e._fm_demod.squelch_closed_samples, 0)
        audio = self.output.write.call_args.args[0]
        self.assertGreater(np.std(audio), 0.2)
        spectrum = np.abs(np.fft.rfft(audio))
        peak_hz = np.fft.rfftfreq(len(audio), 1 / fm.AUDIO_RATE)[spectrum.argmax()]
        self.assertAlmostEqual(peak_hz, 1000, delta=10)

    def test_parked_read_recovery_restarts_wait_only_after_a_valid_block(self):
        failures = (
            (HogTimeout("parked read"), "timeout: parked read"),
            (HogProtocolError("parked reply"), "protocol: parked reply"),
            (None, "Audio stream returned unexpected frequency, sample rate or sample count"),
        )
        for failure, error in failures:
            with self.subTest(error=error):
                e = self.engine()
                for _ in range(10):
                    e._comms_once()
                previous = e._fm_demod
                self.assertEqual(previous.squelch_closed_samples, 47_040)
                channel = e.state.aircraft_comms_mhz
                read = e.radio.read_stream.side_effect
                attempts = 0
                observations = []
                self.output.write.reset_mock()

                def recovering_read(n, rate):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        if failure is not None:
                            raise failure
                        cap = read(n, rate)
                        return Capture(n, 1, cap.mhz, cap.iq)
                    if attempts == 2:
                        # This valid capture is discarded when its queued
                        # pause is drained; it cannot establish recovery.
                        e.post("paused", True)
                    elif attempts > 3:
                        e.stop_flag = True
                        self.fail("parked recovery did not finish in three reads")
                    return read(n, rate)

                def after_block():
                    observations.append((e.state.error, e._fm_demod,
                                         e.state.aircraft_scan_holding,
                                         e.state.aircraft_comms_mhz))
                    if len(observations) == 1:
                        e.post("paused", False)
                    else:
                        e.post("quit")

                e.radio.read_stream.side_effect = recovering_read
                with patch.object(e, "_bytes_rate", side_effect=after_block), \
                        patch.object(e, "_wait", return_value=True):
                    self.assertFalse(e._serve())
                self.assertEqual(attempts, 3)
                self.assertEqual(observations[0], (error, None, True, channel))
                recovered_error, recovered, holding, recovered_channel = observations[1]
                self.assertEqual(recovered_error, "")
                self.assertIsNot(recovered, previous)
                self.assertEqual(recovered.squelch_closed_samples, 3840)
                self.assertTrue(holding)
                self.assertEqual(recovered_channel, channel)
                self.output.write.assert_called_once()


if __name__ == "__main__":
    unittest.main()
