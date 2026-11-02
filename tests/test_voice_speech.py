# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft AM squelch distinguishes modulation from RF carrier power."""
import unittest

import numpy as np

from hog import fm, voice
from hog.proto import HogError


def iq_bytes(samples):
    return np.column_stack((samples.real, samples.imag)).round().clip(-128, 127).astype(np.int8).tobytes()


def carrier(n, amplitude=40, modulation=0.5, tone=1_000, offset=250_000):
    t = np.arange(n) / fm.SAMPLE_RATE
    return amplitude * (1 + modulation * np.cos(2 * np.pi * tone * t)) * np.exp(2j * np.pi * offset * t)


class SpeechSquelchTests(unittest.TestCase):
    def test_noise_and_unmodulated_carriers_close_even_above_rf_threshold(self):
        n = 3 * fm.BLOCK_SAMPLES
        rng = np.random.default_rng(34)
        noise = rng.normal(0, 10, n) + 1j * rng.normal(0, 10, n)
        for amplitude in (0, 2, 8, 60):
            with self.subTest(amplitude=amplitude):
                decoder = voice.Demodulator("AM", speech_squelch=True)
                audio = decoder.process(iq_bytes(noise + carrier(n, amplitude, modulation=0)))
                if amplitude:
                    self.assertGreater(decoder.snr_db, 8)
                self.assertFalse(decoder.squelch_open)
                self.assertGreater(decoder.squelch_closed_samples, 0)
                np.testing.assert_array_equal(audio[-4800:], np.zeros(4800))

    def test_low_modulation_and_speech_band_edges_remain_audible(self):
        n = 3 * fm.BLOCK_SAMPLES
        rng = np.random.default_rng(8)
        noise = rng.normal(0, 2, n) + 1j * rng.normal(0, 2, n)
        for tone in (350, 1_000, 2_700):
            with self.subTest(tone=tone):
                decoder = voice.Demodulator("AM", speech_squelch=True)
                audio = decoder.process(iq_bytes(carrier(n, modulation=0.05, tone=tone) + noise))
                self.assertTrue(decoder.squelch_open)
                self.assertGreater(np.std(audio[-4800:]), 0.02)
                frequencies = np.fft.rfftfreq(4800, 1 / fm.AUDIO_RATE)
                peak = frequencies[np.abs(np.fft.rfft(audio[-4800:])).argmax()]
                self.assertAlmostEqual(peak, tone, delta=10)

    def test_weak_transmission_near_rf_threshold_opens(self):
        n = 3 * fm.BLOCK_SAMPLES
        rng = np.random.default_rng(34)
        noise = rng.normal(0, 10, n) + 1j * rng.normal(0, 10, n)
        decoder = voice.Demodulator("AM", speech_squelch=True)
        audio = decoder.process(iq_bytes(carrier(n, amplitude=2) + noise))
        self.assertGreater(decoder.snr_db, 8)
        self.assertLess(decoder.snr_db, 11)
        self.assertTrue(decoder.squelch_open)
        self.assertGreater(np.std(audio[-4800:]), 0.2)

    def test_quiet_syllables_open_on_an_already_keyed_carrier(self):
        # Starting with a keyed carrier avoids mistaking a key-up transient
        # for successful detection of the actual low-modulation syllable.
        quiet = iq_bytes(carrier(3 * fm.BLOCK_SAMPLES, modulation=0))
        for tone in (350, 1_000, 2_700):
            for depth in (0.03, 0.05):
                with self.subTest(tone=tone, depth=depth):
                    decoder = voice.Demodulator("AM", speech_squelch=True)
                    monitor = voice.Demodulator("AM", speech_squelch=True, squelch_db=0)
                    decoder.process(quiet)
                    monitor.process(quiet)
                    self.assertFalse(decoder.squelch_open)
                    raw = iq_bytes(carrier(fm.SAMPLE_RATE // 50, modulation=depth, tone=tone))
                    audio, reference = decoder.process(raw), monitor.process(raw)
                    self.assertTrue(decoder.squelch_open)
                    # Include the delayed tail of the same syllable, rather
                    # than judging only its first 10 ms already returned.
                    tail = iq_bytes(carrier(fm.SAMPLE_RATE // 50, modulation=0))
                    audio = np.concatenate((audio, decoder.process(tail)))
                    reference = np.concatenate((reference, monitor.process(tail)))
                    self.assertGreater(float(np.sum(audio ** 2)), float(np.sum(reference ** 2)) * 0.7)

    def test_modulation_outside_the_audible_band_cannot_hold_the_scan(self):
        for tone in (70, 4_000):
            with self.subTest(tone=tone):
                decoder = voice.Demodulator("AM", speech_squelch=True)
                decoder.process(iq_bytes(carrier(fm.BLOCK_SAMPLES)))
                self.assertTrue(decoder.squelch_open)
                audio = decoder.process(iq_bytes(carrier(4 * fm.BLOCK_SAMPLES, tone=tone)))
                self.assertGreater(decoder.snr_db, 30)
                self.assertFalse(decoder.squelch_open)
                self.assertGreater(decoder.squelch_closed_samples, 4800)
                np.testing.assert_array_equal(audio[-4800:], np.zeros(4800))

    def test_short_first_syllable_and_word_gap_survive(self):
        decoder = voice.Demodulator("AM", speech_squelch=True)
        rng = np.random.default_rng(4)
        n = fm.BLOCK_SAMPLES
        noise = rng.normal(0, 10, n) + 1j * rng.normal(0, 10, n)
        decoder.process(iq_bytes(noise))
        syllable = fm.SAMPLE_RATE // 50  # 20 ms, immediately after key-up
        audio = decoder.process(iq_bytes(carrier(syllable, amplitude=60) + noise[:syllable]))
        self.assertTrue(decoder.squelch_open)
        self.assertLess(np.max(np.abs(audio)), 0.98)
        self.assertGreater(np.std(audio[480:]), 0.2)
        gap = round(fm.SAMPLE_RATE * 0.08)
        decoder.process(iq_bytes(carrier(gap, amplitude=60, modulation=0) + noise[:gap]))
        self.assertTrue(decoder.squelch_open)
        self.assertEqual(decoder.squelch_closed_samples, 0)
        audio = decoder.process(iq_bytes(carrier(syllable, amplitude=60) + noise[:syllable]))
        self.assertTrue(decoder.squelch_open)
        self.assertGreater(np.std(audio[480:]), 0.2)

    def test_occupied_references_alone_do_not_count_as_speech(self):
        n = 3 * fm.BLOCK_SAMPLES
        rng = np.random.default_rng(34)
        noise = rng.normal(0, 2, n) + 1j * rng.normal(0, 2, n)
        neighbors = sum(carrier(n, amplitude=25, tone=2_000, offset=250_000 + offset)
                        for offset in (-41_666.667, 41_666.667, 70_000))
        for wanted in (False, True):
            with self.subTest(wanted=wanted):
                decoder = voice.Demodulator("AM", speech_squelch=True)
                samples = noise + neighbors
                if wanted:
                    samples += carrier(n, amplitude=8)
                audio = decoder.process(iq_bytes(samples))
                self.assertEqual(decoder.squelch_open, wanted)
                if wanted:
                    self.assertGreater(decoder.snr_db, 20)
                    self.assertGreater(np.std(audio[-4800:]), 0.2)
                else:
                    np.testing.assert_array_equal(audio, np.zeros(len(audio)))

    def test_speech_state_and_output_are_independent_of_chunk_boundaries(self):
        n = fm.BLOCK_SAMPLES
        quiet = iq_bytes(carrier(n, modulation=0))
        raw = quiet * 3 + iq_bytes(carrier(n)) + quiet * 4
        whole = voice.Demodulator("AM", speech_squelch=True)
        expected = whole.process(raw)
        decoder = voice.Demodulator("AM", speech_squelch=True)
        boundaries = (0, 1, 113, n + 17, 3 * n, 3 * n + 1, 3 * n + 113,
                      3 * n + 7001, 4 * n, 4 * n + 17, len(raw) // 2)
        pieces = []
        for lo, hi in zip(boundaries, boundaries[1:]):
            pieces.append(decoder.process(raw[2 * lo:2 * hi]))
            before = decoder.squelch_closed_samples
            self.assertEqual(len(decoder.process(b"")), 0)
            self.assertEqual(decoder.squelch_closed_samples, before)
        np.testing.assert_allclose(np.concatenate(pieces), expected, atol=2e-6)
        self.assertFalse(decoder.squelch_open)
        self.assertEqual(decoder.squelch_closed_samples, whole.squelch_closed_samples)
        self.assertAlmostEqual(decoder.snr_db, whole.snr_db, places=5)

    def test_monitor_bypasses_speech_detection_then_positive_threshold_closes(self):
        decoder = voice.Demodulator("AM", speech_squelch=True, squelch_db=0)
        raw = iq_bytes(carrier(3 * fm.BLOCK_SAMPLES, modulation=0))
        decoder.process(raw)
        self.assertTrue(decoder.squelch_open)
        self.assertEqual(decoder.squelch_closed_samples, 0)
        decoder.process(raw, squelch_db=8)
        self.assertFalse(decoder.squelch_open)
        self.assertGreater(decoder.squelch_closed_samples, 0)
        with self.assertRaises(HogError):
            voice.Demodulator("NFM", speech_squelch=True)


if __name__ == "__main__":
    unittest.main()
