# SPDX-License-Identifier: GPL-3.0-or-later
"""Spectral noise reduction: reconstruction, chunking, gain and silence handling."""
import unittest

import numpy as np

from hog import denoise

RATE = 48_000


def chunked(reducer, audio, size):
    return np.concatenate([reducer.process(audio[start:start + size])
                           for start in range(0, len(audio), size)])


def tone_bursts(seconds=3.0, tone=700.0, level=0.3):
    t = np.arange(int(RATE * seconds)) / RATE
    return level * np.sin(2 * np.pi * tone * t) * (np.sin(2 * np.pi * 3 * t) > 0)


def power_db(values):
    return 10 * np.log10(max(float(np.mean(np.square(values))), 1e-30))


class NoiseReducerTests(unittest.TestCase):
    def test_strength_zero_reconstructs_the_input_one_hop_late(self):
        rng = np.random.default_rng(5)
        audio = rng.normal(0, 0.2, 20_000).astype(np.float32)
        reducer = denoise.NoiseReducer(RATE, strength=0)
        output = np.concatenate([reducer.process(audio[lo:hi]) for lo, hi in
                                 zip((0, 1, 300, 4800, 4801, 9000), (1, 300, 4800, 4801, 9000, 20_000))])
        self.assertEqual(len(output), len(audio) // denoise.HOP * denoise.HOP)
        np.testing.assert_allclose(output[denoise.HOP:], audio[:len(output) - denoise.HOP], atol=1e-6)
        np.testing.assert_allclose(output[:denoise.HOP], np.zeros(denoise.HOP), atol=1e-9)

    def test_chunk_boundaries_do_not_change_the_result(self):
        rng = np.random.default_rng(6)
        audio = (tone_bursts(1.5) + rng.normal(0, 0.05, int(RATE * 1.5))).astype(np.float32)
        whole = chunked(denoise.NoiseReducer(RATE), audio, 4800)
        pieces = chunked(denoise.NoiseReducer(RATE), audio, 1000)
        np.testing.assert_allclose(pieces, whole[:len(pieces)], atol=1e-6)

    def test_noisy_tone_bursts_gain_snr_while_a_clean_tone_passes(self):
        rng = np.random.default_rng(1)
        tone = tone_bursts()
        noise = rng.normal(0, 0.05, len(tone))
        output = chunked(denoise.NoiseReducer(RATE), (tone + noise).astype(np.float32), 4800)
        last = slice(2 * RATE, 3 * RATE - denoise.FRAME)
        aligned = output[denoise.HOP:]
        before = power_db(tone[last]) - power_db(noise[last])
        after = power_db(tone[last]) - power_db(aligned[last] - tone[last])
        self.assertGreater(after, before + 6)
        clean = (0.3 * np.sin(2 * np.pi * 700 * np.arange(len(tone)) / RATE)).astype(np.float32)
        passed = chunked(denoise.NoiseReducer(RATE), clean, 4800)[denoise.HOP:]
        self.assertLess(power_db(passed[last] - clean[last]) - power_db(clean[last]), -40)

    def test_noise_alone_is_attenuated_no_further_than_the_floor(self):
        rng = np.random.default_rng(2)
        noise = rng.normal(0, 0.05, RATE * 3).astype(np.float32)
        output = chunked(denoise.NoiseReducer(RATE, floor_db=-12), noise, 4800)[denoise.HOP:]
        last = slice(2 * RATE, 3 * RATE - denoise.FRAME)
        reduction = power_db(noise[last]) - power_db(output[last])
        self.assertGreater(reduction, 5)
        self.assertLessEqual(reduction, 12.5)

    def test_digital_silence_passes_unchanged_and_keeps_the_noise_estimate(self):
        rng = np.random.default_rng(3)
        noisy = (tone_bursts(1.0) + rng.normal(0, 0.05, RATE)).astype(np.float32)
        reducer = denoise.NoiseReducer(RATE)
        chunked(reducer, noisy, 4800)
        before = reducer.noise_db
        self.assertIsNotNone(before)
        gap = chunked(reducer, np.zeros(RATE, dtype=np.float32), 4800)
        # The last voiced frame overlaps one hop plus its delay into the gap.
        settled = denoise.FRAME + denoise.HOP
        np.testing.assert_allclose(gap[settled:], np.zeros(len(gap) - settled), atol=1e-9)
        self.assertEqual(reducer.noise_db, before)
        # The estimate carries into the next transmission on the channel.
        chunked(reducer, noisy[:RATE // 4], 4800)
        self.assertAlmostEqual(reducer.noise_db, before, delta=2.0)

    def test_parameters_are_validated(self):
        with self.assertRaises(ValueError):
            denoise.NoiseReducer(0)
        self.assertEqual(denoise.NoiseReducer(RATE, floor_db=3).floor, 1.0)
        self.assertEqual(len(denoise.NoiseReducer(RATE).process(np.zeros(10, dtype=np.float32))), 0)


if __name__ == "__main__":
    unittest.main()
