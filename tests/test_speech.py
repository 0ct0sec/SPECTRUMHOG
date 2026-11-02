# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional speech classifier framing, confirmation and sample-time accounting."""
import importlib.util
import struct
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm, speech, voice
from hog.proto import HogError


class SpeechDetectorTests(unittest.TestCase):
    def detector(self, votes=()):
        backend = Mock()
        backend.Vad.return_value.is_speech.side_effect = list(votes)
        with patch("hog.speech.importlib.import_module", return_value=backend) as load:
            detector = speech.SpeechDetector()
        load.assert_called_once_with("webrtcvad")
        backend.Vad.assert_called_once_with(1)
        return detector, backend.Vad.return_value

    @staticmethod
    def frames(count=1):
        return np.random.default_rng(47).normal(0, 0.1, count * speech.FRAME_SAMPLES).astype(np.float32)

    def test_two_of_three_confirms_but_an_isolated_positive_does_not(self):
        detector, _ = self.detector((False, True, False, False, True, False, True,
                                     False, False, False))
        states = []
        found = []
        silence = []
        for _ in range(10):
            found.append(detector.process(self.frames()))
            states.append(detector.speech_open)
            silence.append(detector.closed_samples)
        self.assertEqual(states, [False] * 6 + [True, False, False, False])
        self.assertEqual(found, states)
        self.assertEqual(silence, [n * speech.FRAME_SAMPLES for n in (1, 2, 3, 4, 5, 6, 0, 1, 2, 3)])
        self.assertTrue(detector.has_speech)

    def test_result_reports_speech_even_if_last_frame_is_quiet(self):
        detector, _ = self.detector((True, True, False, False))
        self.assertTrue(detector.process(self.frames(4)))
        self.assertFalse(detector.speech_open)
        self.assertTrue(detector.has_speech)
        self.assertEqual(detector.closed_samples, speech.FRAME_SAMPLES)

    def test_partial_frames_wait_for_classification_and_empty_input_is_inert(self):
        detector, backend = self.detector((False, True, True, False, False))
        n = speech.FRAME_SAMPLES
        self.assertFalse(detector.process(self.frames()[:-1]))
        backend.is_speech.assert_not_called()
        self.assertEqual(detector.closed_samples, 0)
        self.assertFalse(detector.process(np.zeros(1)))
        self.assertEqual(detector.closed_samples, n)
        self.assertFalse(detector.process(self.frames()))
        self.assertTrue(detector.process(self.frames()))
        self.assertTrue(detector.speech_open)
        self.assertFalse(detector.process(self.frames()[:-1]))
        self.assertTrue(detector.speech_open)
        self.assertEqual(detector.closed_samples, 0)
        self.assertTrue(detector.process(np.zeros(1)))
        self.assertFalse(detector.process(self.frames()))
        self.assertEqual(detector.closed_samples, n)
        calls = backend.is_speech.call_count
        self.assertFalse(detector.process(np.zeros(0)))
        self.assertEqual(backend.is_speech.call_count, calls)
        self.assertEqual(detector.closed_samples, n)

    def test_audio_framing_and_final_state_are_chunk_invariant(self):
        n = speech.FRAME_SAMPLES
        samples = np.random.default_rng(4).normal(0, 0.1, n * 8 + 117).astype(np.float32)
        votes = (False, True, True, True, False, False, False, False)
        whole, whole_backend = self.detector(votes)
        self.assertTrue(whole.process(samples))
        chunked, chunked_backend = self.detector(votes)
        boundaries = (0, 1, 117, n - 1, n, n + 1, 3 * n + 37, 6 * n, len(samples))
        found = [chunked.process(samples[lo:hi]) for lo, hi in zip(boundaries, boundaries[1:])]
        self.assertTrue(any(found))
        self.assertEqual(chunked_backend.is_speech.call_args_list,
                         whole_backend.is_speech.call_args_list)
        self.assertEqual(chunked.speech_open, whole.speech_open)
        self.assertEqual(chunked.has_speech, whole.has_speech)
        self.assertEqual(chunked.closed_samples, whole.closed_samples)
        self.assertEqual(chunked.closed_samples, 3 * n)
        np.testing.assert_array_equal(chunked._pending, samples[-117:])

    def test_conversion_sanitizes_and_clips_without_mutating_input(self):
        detector, backend = self.detector((False,))
        samples = self.frames()
        samples[:9] = (np.nan, np.inf, -np.inf, 2, -2, 1, -1, 0.5, -0.5)
        original = samples.copy()
        detector.process(samples)
        pcm, rate = backend.is_speech.call_args.args
        self.assertEqual(rate, 48_000)
        self.assertEqual(len(pcm), 2 * speech.FRAME_SAMPLES)
        self.assertEqual(struct.unpack("<9h", pcm[:18]),
                         (0, 32767, -32767, 32767, -32767, 32767, -32767, 16384, -16384))
        np.testing.assert_array_equal(samples, original)

    def test_narrow_tones_are_vetoed_without_skipping_backend_frames(self):
        t = np.arange(5 * speech.FRAME_SAMPLES) / speech.AUDIO_RATE
        for frequency in (350, 363, 375, 1000, 1013, 1025, 2700, 2713, 2725):
            with self.subTest(frequency=frequency):
                detector, backend = self.detector([True] * 5)
                audio = (0.3 * np.cos(2 * np.pi * frequency * t)).astype(np.float32)
                self.assertFalse(detector.process(audio))
                self.assertFalse(detector.has_speech)
                self.assertEqual(detector.closed_samples, len(audio))
                self.assertEqual(backend.is_speech.call_count, 5)

    def test_tone_veto_leaves_noise_and_spread_harmonics_to_backend(self):
        t = np.arange(5 * speech.FRAME_SAMPLES) / speech.AUDIO_RATE
        rng = np.random.default_rng(46)
        # A changing fundamental and several substantial harmonics spread
        # power across the speech band. This is a shape vector, not speech.
        phase = 2 * np.pi * (145 * t + 40 * t ** 2)
        harmonics = sum(np.cos(harmonic * phase) / 8 for harmonic in range(3, 9))
        for audio in (rng.normal(0, 0.1, len(t)), harmonics):
            with self.subTest(rms=float(np.std(audio))):
                for decision in (False, True):
                    detector, _ = self.detector([decision] * 5)
                    self.assertEqual(detector.process(audio), decision)
                    self.assertEqual(detector.has_speech, decision)

    def test_silence_after_vetoed_tone_cannot_confirm_backend_hangover(self):
        n = speech.FRAME_SAMPLES
        for silence_level in (0.0, 0.1 / 32767):
            with self.subTest(silence_level=silence_level):
                detector, backend = self.detector([True] * 5)
                audio = np.full(5 * n, silence_level, dtype=np.float32)
                audio[:n] = 0.3 * np.cos(2 * np.pi * 1000 * np.arange(n) / speech.AUDIO_RATE)
                self.assertFalse(detector.process(audio))
                self.assertFalse(detector.has_speech)
                self.assertFalse(detector.speech_open)
                self.assertEqual(detector.closed_samples, len(audio))
                self.assertEqual(backend.is_speech.call_count, 5)

    def test_demodulated_am_tones_are_vetoed_on_and_between_fft_bins(self):
        t = np.arange(fm.BLOCK_SAMPLES) / fm.SAMPLE_RATE
        rng = np.random.default_rng(34)
        noise = rng.normal(0, 2, len(t)) + 1j * rng.normal(0, 2, len(t))
        for frequency in (350, 375, 1000, 1025, 2700, 2725):
            with self.subTest(frequency=frequency):
                signal = (45 * (1 + 0.3 * np.cos(2 * np.pi * frequency * t))
                          * np.exp(2j * np.pi * 250_000 * t) + noise)
                raw = np.column_stack((signal.real, signal.imag)).round().clip(-128, 127).astype(np.int8).tobytes()
                audio = voice.Demodulator("AM", speech_squelch=True).process(raw)
                detector, backend = self.detector([True] * 5)
                self.assertFalse(detector.process(audio))
                self.assertFalse(detector.has_speech)
                self.assertEqual(backend.is_speech.call_count, 5)

    def test_backend_state_belongs_to_each_detector(self):
        backend = Mock()
        backend.Vad.side_effect = (Mock(), Mock())
        with patch("hog.speech.importlib.import_module", return_value=backend):
            first, second = speech.SpeechDetector(), speech.SpeechDetector(mode=3)
        self.assertIsNot(first._vad, second._vad)
        first._vad.is_speech.return_value = True
        second._vad.is_speech.return_value = False
        first.process(self.frames(2))
        second.process(self.frames(2))
        self.assertTrue(first.has_speech)
        self.assertFalse(second.has_speech)

    def test_missing_backend_has_an_actionable_error_without_fallback(self):
        with patch("hog.speech.importlib.import_module", side_effect=ImportError("not installed")):
            with self.assertRaisesRegex(HogError, "python3 -m pip install webrtcvad-wheels"):
                speech.SpeechDetector()

    def test_backend_start_and_runtime_failures_remain_visible(self):
        backend = Mock()
        backend.Vad.side_effect = RuntimeError("broken backend")
        with patch("hog.speech.importlib.import_module", return_value=backend):
            with self.assertRaisesRegex(HogError, "Cannot start speech detector: broken backend"):
                speech.SpeechDetector()
        detector, backend = self.detector()
        backend.is_speech.side_effect = RuntimeError("invalid frame")
        with self.assertRaisesRegex(HogError, "Speech detection failed: invalid frame"):
            detector.process(self.frames())

    def test_rejects_invalid_modes_and_non_mono_audio(self):
        for mode in (-1, 4, 1.5, True, "1"):
            with self.subTest(mode=mode), patch("hog.speech.importlib.import_module") as load:
                with self.assertRaises(HogError):
                    speech.SpeechDetector(mode)
                load.assert_not_called()
        detector, _ = self.detector()
        for samples in (0.5, np.zeros((960, 2)), np.zeros(960, dtype=np.complex64)):
            with self.subTest(shape=np.shape(samples)), self.assertRaises(HogError):
                detector.process(samples)

    @unittest.skipUnless(importlib.util.find_spec("webrtcvad"), "optional webrtcvad is not installed")
    def test_real_backend_accepts_frames_and_rejects_silence(self):
        detector = speech.SpeechDetector()
        self.assertFalse(detector.process(np.zeros(10 * speech.FRAME_SAMPLES)))
        self.assertFalse(detector.has_speech)
        self.assertEqual(detector.closed_samples, 10 * speech.FRAME_SAMPLES)

    @unittest.skipUnless(importlib.util.find_spec("webrtcvad"), "optional webrtcvad is not installed")
    def test_real_backend_tone_hangover_does_not_select_silent_channel(self):
        n = speech.FRAME_SAMPLES
        for frequency in (350, 375, 1000, 1025, 2700, 2725):
            for tone_frames in (1, 2, 3):
                with self.subTest(frequency=frequency, tone_frames=tone_frames):
                    audio = np.zeros(5 * n, dtype=np.float32)
                    t = np.arange(tone_frames * n) / speech.AUDIO_RATE
                    audio[:len(t)] = 0.3 * np.cos(2 * np.pi * frequency * t)
                    detector = speech.SpeechDetector()
                    self.assertFalse(detector.process(audio))
                    self.assertFalse(detector.has_speech)
                    self.assertEqual(detector.closed_samples, len(audio))


if __name__ == "__main__":
    unittest.main()
