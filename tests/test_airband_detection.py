# SPDX-License-Identifier: GPL-3.0-or-later
"""Airband scan rejects silent RF carriers without discarding AM audio."""
import unittest

import numpy as np

from hog import airband, fm


def capture(centre, transmissions=(), *, seed=7, noise=2, tone=1_000, burst=None):
    """Signed I/Q with (MHz, amplitude, modulation depth, mistuning Hz)."""
    n = airband.SCAN_SAMPLES
    t = np.arange(n) / fm.SAMPLE_RATE
    rng = np.random.default_rng(seed)
    samples = rng.normal(0, noise, n) + 1j * rng.normal(0, noise, n)
    audio = np.cos(2 * np.pi * tone * t)
    if burst is not None:
        start, duration = burst
        audio *= (t >= start) & (t < start + duration)
    for mhz, amplitude, depth, mistuning in transmissions:
        offset = (mhz - centre) * 1e6 + mistuning
        samples += amplitude * (1 + depth * audio) * np.exp(2j * np.pi * offset * t)
    return np.column_stack((samples.real, samples.imag)).round().clip(-128, 127).astype(np.int8).tobytes()


class AirbandDetectionTests(unittest.TestCase):
    def setUp(self):
        self.centre, self.carriers = airband.scan_windows()[1]

    def hits(self, raw, threshold=8):
        return airband.activity(raw, fm.SAMPLE_RATE, self.centre, self.carriers, threshold)

    def test_noise_and_silent_carriers_do_not_stop_the_scan(self):
        for seed in (3, 7, 29):
            with self.subTest(seed=seed):
                self.assertEqual(self.hits(capture(self.centre, seed=seed)), [])
        # Include weak carriers with appreciable envelope noise and strong
        # carriers between FFT bins or displaced from their channel centre.
        for amplitude in (1, 8, 60):
            for mistuning in (-1_200, -113, 0, 13, 1_200):
                with self.subTest(amplitude=amplitude, mistuning=mistuning):
                    raw = capture(self.centre, ((121.5, amplitude, 0, mistuning),))
                    self.assertEqual(self.hits(raw), [])

    def test_silent_spur_cannot_outrank_weaker_voice(self):
        raw = capture(self.centre, ((121.5, 60, 0, 113), (120.1, 8, 0.3, 0)))
        hits = self.hits(raw)
        self.assertEqual([mhz for mhz, _ in hits], [120.1])
        self.assertGreater(hits[0][1], 8)

    def test_low_modulation_and_mistuned_am_remain_detectable(self):
        for mistuning in (-1_200, -13, 0, 113, 1_200):
            with self.subTest(mistuning=mistuning):
                raw = capture(self.centre, ((121.5, 20, 0.03, mistuning),))
                self.assertEqual([mhz for mhz, _ in self.hits(raw)], [121.5])

    def test_brief_voice_survives_at_both_capture_edges(self):
        for tone in (350, 1_000, 2_700):
            for start in (0, 0.016, 0.033):
                with self.subTest(tone=tone, start=start):
                    raw = capture(self.centre, ((121.5, 8, 0.3, 0),),
                                  tone=tone, burst=(start, 0.008))
                    self.assertEqual([mhz for mhz, _ in self.hits(raw)], [121.5])

    def test_adjacent_833_channels_are_screened_independently(self):
        for direction in (-1, 1):
            neighbor = round(121.5 + direction / airband.GRID_PER_MHZ, 6)
            with self.subTest(direction=direction):
                raw = capture(self.centre, ((121.5, 8, 0.3, 0), (neighbor, 60, 0, 113)))
                self.assertEqual([mhz for mhz, _ in self.hits(raw)], [121.5])
                raw = capture(self.centre, ((121.5, 8, 0.3, 0), (neighbor, 40, 0.3, 0)))
                self.assertEqual([mhz for mhz, _ in self.hits(raw)], [neighbor, 121.5])

    def test_noise_riding_on_a_silent_carrier_is_not_voice(self):
        for seed in (3, 7, 29):
            with self.subTest(seed=seed):
                raw = capture(self.centre, ((121.5, 2, 0, 113),), noise=8, seed=seed)
                self.assertEqual(self.hits(raw), [])
                speech = capture(self.centre, ((121.5, 2, 0.5, 113),), noise=8, seed=seed)
                self.assertEqual([mhz for mhz, _ in self.hits(speech)], [121.5])

    def test_channel_selection_preserves_levels_near_dc_and_window_edges(self):
        selected = (self.carriers[0], self.carriers[118], self.carriers[-1])
        raw = capture(self.centre, tuple((mhz, 8, 0.3, 0) for mhz in selected))
        expected = self.hits(raw)
        self.assertEqual({mhz for mhz, _ in expected}, set(selected))
        for carriers in (self.carriers[::-1], selected[::-1],
                         (self.centre - 2, *selected, self.centre + 2)):
            with self.subTest(carriers=len(carriers)):
                hits = airband.activity(raw, fm.SAMPLE_RATE, self.centre, carriers, 8)
                self.assertEqual(hits, expected)
        # Smaller caller-supplied channel sets retain the same local noise
        # regions and level estimates, including the DC-adjacent channel.
        for mhz, level in expected:
            self.assertEqual(airband.activity(raw, fm.SAMPLE_RATE, self.centre, (mhz,), 8),
                             [(mhz, level)])
        for carriers in ((), (self.centre - 2, self.centre + 2)):
            self.assertEqual(airband.activity(raw, fm.SAMPLE_RATE, self.centre, carriers, 8), [])


if __name__ == "__main__":
    unittest.main()
