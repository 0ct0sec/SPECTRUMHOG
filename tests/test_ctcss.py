# SPDX-License-Identifier: GPL-3.0-or-later
"""CTCSS tone measurement and detection on synthetic narrowband voice audio."""
import unittest

import numpy as np

from hog import ctcss, fm

RATE = fm.AUDIO_RATE


def speech(seconds, seed=2, *, pitch_hz=140.0, wander_hz=25.0, harmonics=8, bursts=True):
    """Band noise plus a wandering voiced pitch with harmonics, keyed in bursts."""
    rng = np.random.default_rng(seed)
    count = int(seconds * RATE)
    noise = np.convolve(rng.standard_normal(count), fm._lowpass(301, 3_000, RATE), mode="same")
    noise -= np.convolve(noise, fm._lowpass(301, 300, RATE), mode="same")
    t = np.arange(count) / RATE
    pitch = pitch_hz + wander_hz * np.sin(2 * np.pi * 0.7 * t)
    phase = 2 * np.pi * np.cumsum(pitch) / RATE
    voiced = sum(np.sin(k * phase) / k for k in range(1, harmonics + 1))
    envelope = (np.sin(2 * np.pi * 2.5 * t) > 0.2).astype(float) if bursts else 1.0
    return (0.5 * noise / np.max(np.abs(noise)) + 0.5 * voiced / np.max(np.abs(voiced)) * envelope).astype(np.float32)


def with_tone(audio, tone_hz, level=0.15):
    t = np.arange(len(audio)) / RATE
    return (audio + level * np.sin(2 * np.pi * tone_hz * t)).astype(np.float32)


def run(detector, audio, open_=True, block=RATE // 10):
    results = []
    for start in range(0, len(audio), block):
        results.append(detector.process(audio[start:start + block], open_))
    return results


class MeasureTests(unittest.TestCase):
    def test_an_unresolvable_nyquist_peak_is_ignored(self):
        samples = (-1.) ** np.arange(1000)
        self.assertIsNone(ctcss.measure(samples, rate_hz=500))

    def test_standard_tone_matching(self):
        self.assertEqual(ctcss.standard_tone(88.4), 88.5)
        self.assertEqual(ctcss.standard_tone(67.9), 67.0)
        self.assertIsNone(ctcss.standard_tone(68.2))     # between 67.0 and 69.3
        self.assertIsNone(ctcss.standard_tone(300.0))
        self.assertEqual(len(ctcss.TONES), 50)
        self.assertEqual(ctcss.TONES, tuple(sorted(ctcss.TONES)))
        self.assertGreater(min(b - a for a, b in zip(ctcss.TONES, ctcss.TONES[1:])), 2 * ctcss.MATCH_HZ)

    def test_measure_reads_a_steady_tone_precisely_and_rejects_short_input(self):
        t = np.arange(2 * ctcss.RATE) / ctcss.RATE
        line = ctcss.measure(0.2 * np.sin(2 * np.pi * 100.0 * t) + 0.01 * np.random.default_rng(1).standard_normal(len(t)))
        self.assertAlmostEqual(line.hz, 100.0, delta=0.05)
        self.assertGreater(line.excess_db, 30)
        self.assertGreater(line.separation_db, 20)
        self.assertLess(line.width_hz, 1.5)
        self.assertLess(line.harmonic_db, -30)
        self.assertTrue(line.tone_like())
        self.assertIsNone(ctcss.measure(np.zeros(4)))
        self.assertIsNone(ctcss.measure(np.zeros(2000)))
        above = ctcss.measure(0.2 * np.sin(2 * np.pi * 254.1 * t))
        self.assertLess(above.harmonic_db, -60)     # 508 Hz is still inside the 2 kHz analysis band
        self.assertEqual(ctcss.standard_tone(above.hz), 254.1)
        slow = np.arange(2_000) / 1_000
        self.assertIsNone(ctcss.measure(0.2 * np.sin(2 * np.pi * 254.1 * slow), rate_hz=1_000).harmonic_db)


class DetectorTests(unittest.TestCase):
    def test_only_new_samples_advance_tone_confirmation(self):
        audio = with_tone(np.zeros(2 * RATE), 100.)
        detector = ctcss.Detector()
        self.assertIsNone(detector.process(audio[:RATE], True))
        for _ in range(ctcss.AGREEMENTS):
            self.assertIsNone(detector.process([], True))
        self.assertEqual(detector.process(audio[RATE:], True), 100.)
        self.assertEqual(ctcss.Detector().process(audio, True), 100.)

    def test_tones_under_speech_are_found_within_two_seconds(self):
        for tone in (67.0, 88.5, 103.5, 179.9, 254.1):
            with self.subTest(tone=tone):
                detector = ctcss.Detector()
                results = run(detector, with_tone(speech(3.0), tone))
                first = next((index for index, value in enumerate(results) if value is not None), None)
                self.assertIsNotNone(first)
                self.assertLessEqual(first, 10 + ctcss.AGREEMENTS + 2)
                self.assertTrue(all(value == tone for value in results[first:]))
                self.assertEqual(detector.last_tone, tone)
                self.assertAlmostEqual(detector.line_hz, tone, delta=0.3)

    def test_voiced_speech_without_a_tone_is_not_a_tone(self):
        for name, audio in (("wandering pitch", speech(3.0)),
                            ("held note with harmonics", speech(3.0, 3, pitch_hz=123.0, wander_hz=0.0,
                                                                 harmonics=6, bursts=False)),
                            ("noise", speech(3.0, 4, harmonics=1) * 0 + 0.3 * np.random.default_rng(4).standard_normal(
                                int(3 * RATE)).astype(np.float32))):
            with self.subTest(case=name):
                detector = ctcss.Detector()
                results = run(detector, audio)
                self.assertTrue(all(value is None for value in results), name)
                self.assertIsNone(detector.last_tone)

    def test_voiced_pitch_with_harmonics_is_rejected_across_the_whole_tone_band(self):
        for pitch in (162.2, 218.1, 250.3):
            with self.subTest(pitch=pitch):
                t = np.arange(int(3 * RATE)) / RATE
                voiced = sum(np.sin(2 * np.pi * k * pitch * t) for k in range(1, 4)) / 3
                detector = ctcss.Detector()
                results = run(detector, (0.3 * voiced).astype(np.float32))
                self.assertTrue(all(value is None for value in results))
                line = ctcss.measure(detector._buffer)
                self.assertAlmostEqual(line.hz, pitch, delta=0.3)
                self.assertGreater(line.harmonic_db, ctcss.HARMONIC_DB)

    def test_closed_squelch_releases_the_transmission_but_keeps_the_last_tone(self):
        detector = ctcss.Detector()
        audio = with_tone(speech(2.0), 88.5)
        self.assertEqual(run(detector, audio)[-1], 88.5)
        silence = np.zeros(RATE // 10, dtype=np.float32)
        self.assertEqual(detector.process(silence, False), 88.5)       # 0.1 s closed: still held
        self.assertEqual(detector.process(silence, False), 88.5)
        self.assertIsNone(detector.process(silence, False))            # 0.3 s closed: released
        self.assertEqual(detector.last_tone, 88.5)
        self.assertEqual(len(detector._buffer), 0)
        # The next transmission starts afresh and needs its own second of audio.
        results = run(detector, with_tone(speech(2.0, 5), 123.0))
        self.assertIsNone(results[5])
        self.assertEqual(results[-1], 123.0)
        self.assertEqual(detector.last_tone, 123.0)

    def test_detector_needs_the_voice_rate_and_survives_empty_blocks(self):
        with self.assertRaises(ValueError):
            ctcss.Detector(8_000)
        detector = ctcss.Detector()
        self.assertIsNone(detector.process(np.empty(0, dtype=np.float32), True))
        self.assertIsNone(detector.process(np.empty(0, dtype=np.float32), False))


if __name__ == "__main__":
    unittest.main()
