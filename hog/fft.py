# SPDX-License-Identifier: GPL-3.0-or-later
"""Power spectra from host-side I/Q captures."""
from functools import lru_cache

import numpy as np


@lru_cache(maxsize=4)
def hann(size):
    """Fixed windows shared by the snapshot and audio paths."""
    window = np.hanning(size)
    window.flags.writeable = False
    return window


def mean_power(blocks, window):
    """Average linear FFT power over rows, with DC in the centre bin."""
    power = np.abs(np.fft.fft(blocks * window, axis=1))
    np.square(power, out=power)
    # Shift the reduced vector once instead of copying every complex FFT.
    return np.fft.fftshift(power.mean(axis=0))


def spectrum_db(iq, nfft, navg, full_scale):
    """Hann-windowed dBFS from exactly navg blocks of signed interleaved I/Q."""
    # Convert the adjacent real and imaginary values in one allocation.
    samples = iq.astype(np.float64).view(np.complex128).reshape(navg, nfft)
    samples /= full_scale
    samples -= samples.mean(axis=1, keepdims=True)
    window = hann(nfft)
    power = mean_power(samples, window) / window.sum() ** 2
    return 10 * np.log10(np.maximum(power, 1e-32))
