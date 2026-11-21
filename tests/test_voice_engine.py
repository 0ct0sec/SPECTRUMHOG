# SPDX-License-Identifier: GPL-3.0-or-later
"""Voice mode routing and stream lifecycle without USB or a sound device."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.engine import Engine, State
from hog.proto import Capture, HogError
from hog.radios import AIOV2_PROFILE


class VoiceEngineTests(unittest.TestCase):
    def engine(self, mode="NFM", **overrides):
        settings = dict(profile=AIOV2_PROFILE, mode=mode, band="2m", centre_mhz=149.9,
                        connected=True)
        settings.update(overrides)
        engine = Engine(lambda: None, State(**settings), threading.Lock())
        engine.radio = Mock(bytes_in=0)
        raw = np.random.default_rng(4).integers(-40, 40, fm.BLOCK_SAMPLES * 2,
                                               dtype=np.int8).tobytes()
        engine.radio.read_stream.side_effect = lambda *args: Capture(
            fm.BLOCK_SAMPLES, fm.SAMPLE_RATE, engine.state.centre_mhz + fm.LO_OFFSET_MHZ, raw)
        output_patch = patch("hog.engine.fm.AudioOutput")
        self.output = output_patch.start().return_value
        self.addCleanup(output_patch.stop)
        demod_patch = patch("hog.engine.voice.Demodulator")
        self.demod_class = demod_patch.start()
        self.demod = self.demod_class.return_value
        self.demod.process.return_value = np.zeros(4800, dtype=np.float32)
        self.demod.tone_audio = np.zeros(4800, dtype=np.float32)
        self.demod.snr_db = 12.5
        self.demod.squelch_open = True
        self.addCleanup(demod_patch.stop)
        self.addCleanup(engine._stop_fm)
        return engine

    def test_voice_recording_skips_closed_squelch_and_takes_denoised_audio(self):
        for mode in ("NFM", "AM"):
            with self.subTest(mode=mode):
                e = self.engine(mode)
                e._apply("audio_record", (True,))
                with patch("hog.engine.audiorec.Recorder") as recorder_class, \
                        patch.object(e, "_rf_audio", return_value=np.ones(4800, dtype=np.float32)) as denoise:
                    recorder_class.return_value.seconds = 0.1
                    recorder_class.return_value.path = "x.wav"
                    e._fm_once()
                    self.assertRegex(recorder_class.call_args.args[0], r"^captures/hog_149\.9MHz_%s_" % mode)
                    self.assertEqual(recorder_class.call_args.kwargs, {"skip_silence": True})
                    recorded = recorder_class.return_value.write.call_args.args[0]
                    self.assertIs(recorded, denoise.return_value)
                    self.assertIs(self.output.write.call_args.args[0], denoise.return_value)

    def test_nfm_reports_the_detected_ctcss_tone_and_resets_with_the_stream(self):
        e = self.engine()
        with patch("hog.engine.ctcss.Detector") as detector_class:
            detector = detector_class.return_value
            detector.process.return_value = None
            detector.last_tone = None
            e._fm_once()
            detector.process.assert_called_once_with(self.demod.tone_audio, True)
            self.assertEqual((e.state.voice_tone_hz, e.state.voice_tone_last_hz), (None, None))
            detector.process.return_value = 88.5
            detector.last_tone = 88.5
            e._fm_once()
            self.assertEqual((e.state.voice_tone_hz, e.state.voice_tone_last_hz), (88.5, 88.5))
            detector.process.return_value = None
            e._fm_once()
            self.assertEqual((e.state.voice_tone_hz, e.state.voice_tone_last_hz), (None, 88.5))
            self.assertEqual(detector_class.call_count, 1)
            e._apply("centre", (145.6,))
            self.assertEqual((e.state.voice_tone_hz, e.state.voice_tone_last_hz), (None, None))
            e._fm_once()
            self.assertEqual(detector_class.call_count, 2)
            e._apply("mode", ("AM",))
            e._fm_once()
            self.assertEqual(detector_class.call_count, 2)
            self.assertIsNone(e.state.voice_tone_hz)

    def test_voice_does_not_run_broadcast_detector_and_keeps_contiguous_stream(self):
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode), patch("hog.engine.fm.station_quality") as quality:
                e = self.engine(mode, rate=2)
                e._fm_once()
                e._fm_once()
                quality.assert_not_called()
                e.radio.set_freq.assert_called_once_with(149.65)
                e.radio.stop_stream.assert_not_called()
                e.radio.spec.assert_not_called()
                self.demod_class.assert_called_once_with(mode, fm.SAMPLE_RATE, 250000, 8, afc=True, afc_hz=0.0)
                self.assertEqual(self.output.write.call_count, 2)
                self.assertEqual(e.state.live_measurement.key[2], mode.lower())
                self.assertEqual(e.state.fm_snr_db, 12.5)
                self.assertEqual(e.state.rate, 2)

    def test_switching_modulation_at_same_frequency_replaces_dsp_and_audio(self):
        e = self.engine()
        e._fm_once()
        e._apply("mode", ("AM",))
        self.output.close.assert_called_once()
        e.radio.stop_stream.assert_called_once()
        self.assertIsNone(e._fm_demod)
        e._fm_once()
        self.assertEqual(self.demod_class.call_args.args[0], "AM")
        self.assertEqual(e.state.centre_mhz, 149.9)
        self.assertEqual(self.demod_class.call_count, 2)

    def test_squelch_changes_apply_without_breaking_the_stream(self):
        e = self.engine()
        e._fm_once()
        e._apply("voice_squelch", (-100,))
        e._fm_once()
        self.assertEqual(e.state.voice_squelch_db, 0)
        self.assertEqual(self.demod.process.call_args.kwargs, {"squelch_db": 0})
        e.radio.stop_stream.assert_not_called()
        e._apply("voice_squelch", (100,))
        self.assertEqual(e.state.voice_squelch_db, 40)
        e._apply("voice_squelch", (float("nan"),))
        self.assertEqual(e.state.voice_squelch_db, 40)
        self.assertIn("finite", e.state.error)

    def test_closed_squelch_is_visible_and_broadcast_seek_cannot_leave_voice(self):
        e = self.engine()
        self.demod.squelch_open = False
        e._fm_once()
        self.assertIn("Squelch closed", e.state.fm_status)
        e._apply("fm_seek", (1,))
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("NFM", 149.9))
        self.assertFalse(e.state.fm_seeking)

    def test_voice_tuning_preserves_channel_spacing_and_limits(self):
        e = self.engine(centre_mhz=149.9)
        e._apply("control", ("RIGHT",))
        e._apply("control", ("RIGHT",))
        self.assertEqual(e.state.centre_mhz, 149.9125)
        e._apply("tune", (168.61875,))
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("NFM", 168.61875))
        e._apply("tune", (28.9,))
        self.assertEqual(e.state.centre_mhz, 168.61875)
        self.assertIn("29.05", e.state.error)
        e._apply("control", ("HOME",))
        self.assertEqual(e.state.centre_mhz, 29.05)
        e._apply("control", ("LEFT",))
        self.assertEqual(e.state.centre_mhz, 29.05)

    def test_queued_mode_change_discards_old_modulation_audio(self):
        e = self.engine()
        read = e.radio.read_stream.side_effect

        def change_mode(*args):
            cap = read(*args)
            e.post("mode", "AM")
            return cap

        e.radio.read_stream.side_effect = change_mode
        e._fm_once()
        self.output.write.assert_not_called()
        self.assertEqual(e.state.mode, "AM")

    def test_tuning_at_voice_limits_preserves_demodulator_and_audio(self):
        for mode in ("AM", "NFM"):
            for mhz, key in ((29.05, "LEFT"), (1740.0, "RIGHT")):
                with self.subTest(mode=mode, mhz=mhz, key=key):
                    e = self.engine(mode, centre_mhz=mhz)
                    e._fm_once()
                    self.assertFalse(e._apply("control", (key,)))
                    e._fm_once()
                    self.demod_class.assert_called_once()
                    self.output.close.assert_not_called()
                    e.radio.stop_stream.assert_not_called()
                    self.assertEqual(self.output.write.call_count, 2)
                    e.radio.set_freq.assert_called_once_with(mhz + fm.LO_OFFSET_MHZ)

    def test_sideband_skips_the_hf_gap_and_selects_the_path_from_the_dial(self):
        e = self.engine("USB", centre_mhz=7.0)
        e._fm_once()
        e.radio.set_freq.assert_called_once_with(6.75, path_mhz=7.0)
        self.demod.carrier_hz = 1_500
        e._fm_once()
        self.assertIsNone(e.state.rf_ppm_estimate)
        e._apply("tune", (28.9,))
        self.assertEqual(e.state.centre_mhz, 7.0)
        self.assertIn("28.8", e.state.error)
        # The hardware's 1 Hz rounding must not turn an accepted dial into
        # a path-gap frequency after validation.
        e._apply("tune", (28.7999999,))
        self.assertEqual(e.state.centre_mhz, 7.0)
        self.assertIn("28.8", e.state.error)
        e._apply("centre", (28.799999,))
        self.assertEqual(e.state.centre_mhz, 28.799999)
        e._apply("control", ("RIGHT",))
        self.assertEqual(e.state.centre_mhz, 29.05)
        e._apply("control", ("PGUP",))
        self.assertEqual(e.state.centre_mhz, 28.799999)
        e._apply("control", ("PGDN",))
        self.assertEqual(e.state.centre_mhz, 29.05)
        e._apply("control", ("LEFT",))
        self.assertEqual(e.state.centre_mhz, 28.799999)
        e._apply("control", ("HOME",))
        self.assertEqual(e.state.centre_mhz, 0.35)
        e._apply("control", ("END",))
        self.assertEqual(e.state.centre_mhz, 1740.0)
        live = self.engine("LIVE", centre_mhz=28.9)
        live._apply("mode", ("CW",))
        self.assertEqual(live.state.mode, "LIVE")
        self.assertIn("28.8", live.state.error)
        live._apply("centre", (7.1,))
        live._apply("mode", ("LSB",))
        self.assertEqual((live.state.mode, live.state.centre_mhz), ("LSB", 7.1))

    def test_hf_entry_and_c5_voice_modes_rejected(self):
        e = self.engine("LIVE", centre_mhz=10)
        e._apply("mode", ("AM",))
        self.assertEqual(e.state.mode, "LIVE")
        self.assertIn("29.05", e.state.error)
        c5 = Engine(lambda: None, State(), threading.Lock())
        for mode in ("AM", "NFM"):
            c5._apply("mode", (mode,))
            self.assertEqual(c5.state.mode, "PANO")
            self.assertIn("does not support", c5.state.error)

    def test_voice_audio_error_leaves_radio_connected_without_retries(self):
        e = self.engine()
        self.output.start.side_effect = HogError("no sound device")
        e._fm_once()
        e._fm_once()
        self.assertTrue(e.state.connected)
        self.assertEqual(e.state.error, "no sound device")
        self.output.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
