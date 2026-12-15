# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared host FFTs retain the receiver-specific reference and bin order."""
import unittest

import numpy as np

from hog.fft import hann, mean_power, spectrum_db


class PowerTests(unittest.TestCase):
    def test_signed_captures_match_per_block_reference_without_mutating_iq(self):
        rng = np.random.default_rng(42)
        for dtype, scale in ((np.int8, 128), ("<i2", 8192)):
            for nfft, navg in ((256, 1), (512, 4), (1024, 16)):
                with self.subTest(scale=scale, nfft=nfft, navg=navg):
                    iq = rng.integers(-scale, scale, size=(nfft * navg, 2), dtype=dtype)
                    before = iq.copy()
                    samples = ((iq[:, 0] + 1j * iq[:, 1]) / scale).reshape(navg, nfft)
                    samples -= samples.mean(axis=1, keepdims=True)
                    window = np.hanning(nfft)
                    spectra = np.fft.fftshift(np.fft.fft(samples * window, axis=1), axes=1)
                    power = np.mean(np.abs(spectra) ** 2, axis=0) / window.sum() ** 2
                    expected = 10 * np.log10(np.maximum(power, 1e-32))
                    actual = spectrum_db(iq, nfft, navg, scale)
                    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-12)
                    np.testing.assert_array_equal(np.rint(actual * 100), np.rint(expected * 100))
                    np.testing.assert_array_equal(iq, before)

    def test_shared_window_is_read_only_and_power_keeps_dc_until_requested(self):
        window = hann(512)
        with self.assertRaises(ValueError):
            window[0] = 1
        blocks = np.ones((4, 512), dtype=np.complex64)
        self.assertEqual(mean_power(blocks, window).argmax(), 256)
        iq = np.ones(4 * 512 * 2, dtype=np.int8)
        np.testing.assert_array_equal(spectrum_db(iq, 512, 4, 128), -320)
