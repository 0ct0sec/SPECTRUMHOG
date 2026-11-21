# SPDX-License-Identifier: GPL-3.0-or-later
"""Automatic gain, frequency calibration and noise reduction inside the engine."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import aircraft, airband, fm, rfauto
from hog.app import gain_label
from hog.engine import Engine, State
from hog.proto import Capture
from hog.radios import AIOV2_PROFILE

GAINS = (0, 9, 14, 27, 37, 77, 87, 125, 144, 157, 166, 197, 207, 229, 254, 280, 297, 328,
         338, 364, 372, 386, 402, 421, 434, 439, 445, 480, 496)


def iq(peak, clipped=0, samples=fm.BLOCK_SAMPLES):
    rng = np.random.default_rng(peak)
    data = np.clip(rng.normal(0, 4, samples * 2).round(), -min(peak, 100), min(peak, 100))
    data[0], data[1] = peak, -peak
    data[2:2 + clipped] = 127
    return data.astype(np.int8).tobytes()


class RFEngineTests(unittest.TestCase):
    def engine(self, mode="NFM", **overrides):
        settings = dict(profile=AIOV2_PROFILE, mode=mode, band="2m", centre_mhz=145.0,
                        connected=True, gain_values=GAINS, gain_range=(0, 28, 1))
        settings.update(overrides)
        engine = Engine(lambda: None, State(**settings), threading.Lock())
        engine.radio = Mock(bytes_in=0)
        self.blocks = []
        self.reads = []
        tuned = [0.0]
        engine.radio.set_freq.side_effect = lambda mhz, **kwargs: tuned.__setitem__(0, mhz)

        def read(n, rate, **kwargs):
            self.reads.append(kwargs.get("gain"))
            data = self.blocks.pop(0) if self.blocks else iq(60, samples=n)
            return Capture(n, fm.SAMPLE_RATE, tuned[0], data)

        engine.radio.read_stream.side_effect = read
        engine.radio.capture.side_effect = lambda n, rate: Capture(n, fm.SAMPLE_RATE, tuned[0], iq(30, samples=n))
        output_patch = patch("hog.engine.fm.AudioOutput")
        self.output = output_patch.start().return_value
        self.addCleanup(output_patch.stop)
        demod_patch = patch("hog.engine.voice.Demodulator")
        self.demod_class = demod_patch.start()
        self.demod = self.demod_class.return_value
        self.demod.process.return_value = np.full(4800, 0.1, dtype=np.float32)
        self.demod.snr_db = 20.0
        self.demod.squelch_open = True
        self.demod.carrier_hz = None
        self.demod.afc_hz = 0.0
        self.addCleanup(demod_patch.stop)
        self.addCleanup(engine._stop_streams)
        return engine

    def test_stream_start_puts_the_tuner_on_the_automatic_index(self):
        e = self.engine()
        e._fm_once()
        e.radio.gain_manual.assert_called_once_with(16)
        e.radio.gain_hardware.assert_not_called()
        self.assertIsNone(e.state.gain)
        self.assertEqual(e.state.rf_gain_index, 16)
        self.assertEqual(gain_label(e.state.gain, GAINS, e.state.rf_gain_index), "auto 29.7 dB")
        self.assertAlmostEqual(e.state.rf_level_dbfs, 20 * np.log10(60 / 128), places=5)
        e._fm_once()
        e.radio.gain_manual.assert_called_once()
        e.radio.set_freq.assert_called_once()

    def test_headroom_raises_the_gain_through_a_later_read_without_a_restart(self):
        e = self.engine()
        self.blocks = [iq(16)] * 8
        for _ in range(7):
            e._fm_once()
        self.assertEqual(self.reads, [None] * 5 + [17, None])
        self.assertEqual(e.state.rf_gain_index, 17)
        self.assertEqual(e._rf_gain_applied, 17)
        e.radio.gain_manual.assert_called_once_with(16)
        e.radio.set_freq.assert_called_once()
        e.radio.sync.assert_called_once()
        self.assertEqual(self.output.write.call_count, 7)

    def test_hf_direct_audio_preserves_tuner_gain_until_the_tuner_returns(self):
        for mode in ("USB", "LSB", "CW"):
            with self.subTest(mode=mode):
                e = self.engine(mode=mode, radio_caps=frozenset({"HF_DIRECT"}))
                e._fm_once()
                controller = e._rf_gain
                original_index = controller.index
                e._apply("centre", (7.1,))
                self.blocks = [iq(16)] * 8 + [iq(127, clipped=1000)] * 4
                for _ in range(12):
                    e._fm_once()
                self.assertIs(e._rf_gain, controller)
                self.assertEqual(controller.index, original_index)
                self.assertEqual(e.state.rf_gain_index, original_index)
                self.assertIsNone(e._rf_gain_pending)
                self.assertEqual(self.reads, [None] * 13)
                self.assertAlmostEqual(e.state.rf_level_dbfs, 20 * np.log10(127 / 128))
                e.radio.gain_manual.assert_called_once_with(original_index)
                # A tuner-path stream resumes the same controller and can
                # lower its gain when that tuner's samples really clip.
                e._apply("centre", (145.0,))
                self.blocks = [iq(127, clipped=1000), iq(60)]
                e._fm_once()
                self.assertLess(e.state.rf_gain_index, original_index)
                pending = e._rf_gain_pending
                e._fm_once()
                self.assertEqual(self.reads[-1], pending)

    def test_hf_upconverter_audio_still_adjusts_tuner_gain(self):
        e = self.engine(mode="USB", centre_mhz=7.1)
        self.blocks = [iq(127, clipped=1000), iq(60)]
        e._fm_once()
        self.assertLess(e.state.rf_gain_index, 16)
        pending = e._rf_gain_pending
        e._fm_once()
        self.assertEqual(self.reads[-1], pending)

    def test_clipping_lowers_the_gain_and_manual_steps_start_from_the_automatic_index(self):
        e = self.engine()
        self.blocks = [iq(64, clipped=48)]
        e._fm_once()
        # 29.7 dB clipped: the next table entry at least 3 dB lower is 25.4 dB.
        self.assertEqual(e.state.rf_gain_index, 14)
        self.assertEqual(e._rf_gain_pending, 14)
        e._apply("control", ("G",))
        self.assertEqual(e.state.gain, 15)
        self.assertIsNone(e.state.rf_gain_index)
        self.assertIsNone(e._rf_gain_pending)
        e.radio.gain_manual.assert_called_with(15)
        self.assertIsNone(e._rf_gain_applied)
        self.assertEqual(gain_label(e.state.gain, GAINS, None), "gain 28.0 dB")
        # Manual gain keeps the controller out of the next stream.
        self.blocks = [iq(16)] * 8
        for _ in range(8):
            e._fm_once()
        self.assertEqual(set(self.reads[-8:]), {None})
        self.assertIsNone(e.state.rf_gain_index)
        # Automatic gain resumes from its last index.
        e._apply("gain", (None,))
        e._fm_once()
        self.assertEqual(e.state.rf_gain_index, 14)
        self.assertEqual(e.radio.gain_manual.call_args.args, (14,))

    def test_leaving_the_stream_restores_the_hardware_agc(self):
        e = self.engine()
        e._fm_once()
        e._apply("mode", ("LIVE",))
        e._apply_deferred()
        e.radio.gain_hardware.assert_called_once()
        self.assertIsNone(e.state.rf_gain_index)
        self.assertIsNone(e.state.rf_level_dbfs)
        self.assertIsNone(e._rf_gain_applied)
        e._apply_deferred()
        e.radio.gain_hardware.assert_called_once()

    def test_receivers_without_a_gain_table_keep_their_setting(self):
        e = self.engine(gain_values=())
        e._fm_once()
        e.radio.gain_manual.assert_not_called()
        self.assertIsNone(e.state.rf_gain_index)
        self.assertEqual(self.reads, [None])
        e = self.engine(gain=20)
        e._fm_once()
        e.radio.gain_manual.assert_not_called()
        self.assertIsNone(e.state.rf_gain_index)

    def test_voice_carriers_vote_on_the_reference_error_and_seed_new_channels(self):
        e = self.engine()
        self.demod.carrier_hz = -144.75
        self.demod.afc_hz = -120.0
        e._fm_once()
        self.assertAlmostEqual(e.state.rf_ppm_estimate, 1.0)
        self.assertEqual(e.state.rf_ppm_channels, 1)
        self.assertEqual(e.state.rf_afc_hz, -120.0)
        self.assertEqual(self.demod_class.call_args.kwargs, {"afc": True, "afc_hz": 0.0})
        e._apply("centre", (146.0,))
        self.demod.carrier_hz = -145.75
        e._fm_once()
        self.assertEqual(e.state.rf_ppm_channels, 2)
        self.assertAlmostEqual(self.demod_class.call_args.kwargs["afc_hz"],
                               rfauto.offset_from_ppm(1.0, 145.75))
        e._stop_fm()
        self.assertIsNone(e.state.rf_afc_hz)
        self.assertAlmostEqual(e.state.rf_ppm_estimate, 1.0)

    def test_broadcast_carriers_vote_only_while_a_station_is_found(self):
        e = self.engine(mode="FM", band="fm", centre_mhz=98.0)
        with patch("hog.engine.fm.Demodulator") as broadcast, \
                patch("hog.engine.fm.station_quality", return_value=(False, 0.0)) as quality:
            broadcast.return_value.process.return_value = np.zeros(4800, dtype=np.float32)
            broadcast.return_value.carrier_hz = 977.5
            e._fm_once()
            self.assertIsNone(e.state.rf_ppm_estimate)
            quality.return_value = (False, 25.0)
            e._fm_once()
            self.assertIsNone(e.state.rf_ppm_estimate)
            quality.return_value = (True, 25.0)
            e._fm_once()
            self.assertAlmostEqual(e.state.rf_ppm_estimate, -10.0)
            self.assertIsNone(e.state.rf_afc_hz)
            written = self.output.write.call_args.args[0]
            self.assertIs(written, broadcast.return_value.process.return_value)

    def test_noise_reduction_filters_voice_playback_and_toggles(self):
        e = self.engine()
        e._fm_once()
        written = self.output.write.call_args.args[0]
        self.assertIsNot(written, self.demod.process.return_value)
        self.assertEqual(len(written) % 256, 0)
        self.assertFalse(e._apply("rf_denoise", ()))
        self.assertFalse(e.state.rf_denoise)
        e._fm_once()
        self.assertIs(self.output.write.call_args.args[0], self.demod.process.return_value)
        self.assertIsNone(e._rf_denoiser)
        e._apply("rf_denoise", (True,))
        e._fm_once()
        self.assertIsNot(self.output.write.call_args.args[0], self.demod.process.return_value)

    def test_scan_windows_use_the_centre_the_receiver_actually_tuned(self):
        e = self.engine(mode="ADSB", centre_mhz=1090)
        e._rf_frequency.add(100.0, -1000, 100.0)   # +10 ppm
        e._apply("aircraft_listen", (True,))
        e._apply("aircraft_scan", (True,))
        with patch("hog.engine.airband.activity", return_value=[]) as activity:
            e._airband_scan_window()
        centre = e.radio.set_freq.call_args.args[0]
        self.assertIn(centre, [window[0] for window in airband.scan_windows()])
        self.assertEqual(activity.call_args.args[2], round(centre * (1 + 1e-5), 6))
        self.assertNotEqual(activity.call_args.args[2], centre)

    def test_aircraft_stream_runs_automatic_gain(self):
        e = self.engine(mode="ADSB", centre_mhz=1090)
        self.blocks = [iq(16, samples=aircraft.BLOCK_SAMPLES)] * 14
        with patch("hog.engine.aircraft.Decoder") as decoder_class:
            decoder_class.return_value.snapshot.return_value = aircraft.Snapshot()
            for _ in range(13):
                e._aircraft_once()
        e.radio.gain_manual.assert_called_once_with(16)
        self.assertIn(17, self.reads)
        self.assertEqual(e.state.rf_gain_index, 17)
        self.assertEqual(gain_label(None, GAINS, 17), "auto 32.8 dB")

    def test_speech_scan_handoff_starts_automatic_gain_and_keeps_it_running(self):
        e = self.engine(mode="ADSB", centre_mhz=1090)
        self.blocks = [iq(16)] * 9
        with patch("hog.engine.speech.SpeechDetector") as detector_class, \
                patch("hog.engine.airband.activity", return_value=[(121.5, 20.0)]):
            detector = detector_class.return_value
            detector.process.return_value = True
            detector.speech_open = True
            detector.closed_samples = 0
            e._apply("aircraft_listen", (True,))
            e._apply("aircraft_speech_scan", (True,))
            e._comms_once()
            self.assertTrue(e.state.aircraft_scan_holding)
            e.radio.gain_manual.assert_called_once_with(16)
            self.assertEqual(e.state.rf_gain_index, 16)
            # The captured onset and following blocks keep the probe's USB
            # stream. Gain must run even though no new audio stream starts.
            for _ in range(8):
                e._comms_once()
            self.assertIn(17, self.reads)
            self.assertEqual(e.state.rf_gain_index, 17)
            e.radio.set_freq.assert_called_once()
            e.radio.stop_stream.assert_not_called()

    def test_speech_scan_misses_adjust_gain_before_speech_is_found(self):
        for data, windows, expected in ((iq(16), 6, 17), (iq(64, clipped=48), 2, 14)):
            with self.subTest(expected=expected):
                e = self.engine(mode="ADSB", centre_mhz=1090)
                self.blocks = [data] * windows
                with patch("hog.engine.speech.SpeechDetector"), \
                        patch("hog.engine.airband.activity", return_value=[]):
                    e._apply("aircraft_listen", (True,))
                    e._apply("aircraft_speech_scan", (True,))
                    for _ in range(windows):
                        e._comms_once()
                self.assertFalse(e.state.aircraft_scan_holding)
                self.assertEqual(e.state.rf_gain_index, expected)
                self.assertIsNotNone(e.state.rf_level_dbfs)
                self.assertEqual(e._rf_gain_applied, expected)
                self.assertEqual([call.args for call in e.radio.gain_manual.call_args_list],
                                 [(16,), (expected,)])

    def test_reconnect_forgets_the_tuner_state_but_not_the_reference_error(self):
        e = self.engine()
        e._fm_once()
        e._rf_frequency.add(145.0, -144.75, 144.75)
        radio = Mock(bytes_in=0, profile=AIOV2_PROFILE)
        radio.open.return_value = Mock(family="AIO", caps=set(), hog="", fwopt="librtlsdr",
                                       limits={"gain": [0, 28, 1], "gain_values": list(GAINS), "ppm": 0})
        radio.temperature.return_value = None
        e.radio_factory = lambda: radio
        e._connect()
        self.assertIsNone(e._rf_gain_applied)
        self.assertIsNone(e.state.rf_gain_index)
        self.assertAlmostEqual(e._rf_frequency.ppm, 1.0)
        radio.gain_hardware.assert_called_once()


if __name__ == "__main__":
    unittest.main()
