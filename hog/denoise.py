# SPDX-License-Identifier: GPL-3.0-or-later
"""Spectral noise reduction for demodulated voice, with NumPy only.

A short-time Fourier transform with square-root Hann analysis and synthesis
windows at 50 % overlap reconstructs an unchanged signal exactly. Each bin's
noise power is tracked as the minimum of its smoothed power over about one
second (minimum statistics), smoothed across neighbouring bins because
receiver noise is broadband while voice and tones are not, and scaled for
the bias of taking a minimum. The decision-directed Wiener gain of Ephraim and Malah then attenuates bins
whose power is mostly noise, down to a floor, which keeps residual noise
smooth rather than tonal. Frames of exact digital silence, such as a closed
squelch gate, neither update the noise estimate nor are changed, so the
estimate from one transmission carries over to the next on that channel.

The output lags the input by one hop (5.3 ms at 48 kHz) and each call returns
whole hops, so a call's output can be shorter or longer than its input; the
total is conserved. Speech recognition is not performed and nothing here
decides whether a channel carries speech.
"""
from __future__ import annotations

import collections

import numpy as np

FRAME = 512
HOP = FRAME // 2
POWER_SMOOTHING = 0.7     # weight kept from the previous frame's power
PRIOR_SMOOTHING = 0.9     # decision-directed weight of the previous estimate
NOISE_BIAS = 2.0          # a minimum of smoothed power under-reads the mean
SUBWINDOW_FRAMES = 24     # about 128 ms per minimum sub-window at 48 kHz
SUBWINDOWS = 8            # about one second of tracked minima
NOISE_SPAN = 8            # bins either side in the cross-frequency median (750 Hz at 48 kHz)
NOISE_UPDATE_FRAMES = 6   # recompute the cross-bin median every 32 ms; the estimate is slow anyway
FLOOR_DB = -12.0          # the most any bin is attenuated
SILENCE = 1e-9            # frame power below this is treated as digital silence


class NoiseReducer:
    """Streaming spectral noise reduction for mono float audio."""

    def __init__(self, rate_hz: int = 48_000, *, floor_db: float = FLOOR_DB, strength: float = 1.0):
        if rate_hz <= 0:
            raise ValueError("noise reduction needs a positive sample rate")
        self.rate_hz = int(rate_hz)
        self.floor = 10 ** (min(0.0, float(floor_db)) / 20)
        self.strength = max(0.0, float(strength))
        self._window = np.sqrt(np.hanning(FRAME + 1)[:-1]).astype(np.float32)
        self._history = np.zeros(FRAME - HOP, dtype=np.float32)
        self._overlap = np.zeros(FRAME - HOP, dtype=np.float32)
        bins = FRAME // 2 + 1
        self._power = np.zeros(bins)
        self._gain = np.ones(bins)
        self._last_clean = np.zeros(bins)
        self._minima = collections.deque(maxlen=SUBWINDOWS)
        self._current_min = None
        self._current_frames = 0
        self._noise = None
        self._noise_age = NOISE_UPDATE_FRAMES

    @property
    def noise_db(self):
        """Mean tracked noise power in dB, or None before the first voiced frame."""
        if self._noise is None:
            return None
        return float(10 * np.log10(max(float(np.mean(self._noise)), 1e-30)))

    def _track_noise(self, power):
        self._current_min = power.copy() if self._current_min is None else np.minimum(self._current_min, power)
        self._current_frames += 1
        if self._current_frames >= SUBWINDOW_FRAMES:
            self._minima.append(self._current_min)
            self._current_min = None
            self._current_frames = 0
        self._noise_age += 1
        if self._noise is not None and self._noise_age < NOISE_UPDATE_FRAMES:
            return
        self._noise_age = 0
        candidates = list(self._minima)
        if self._current_min is not None:
            candidates.append(self._current_min)
        minima = np.min(candidates, axis=0)
        # Receiver noise is broadband; a steady tone or a long vowel is not.
        # A median across neighbouring bins keeps such a bin's own minimum
        # from being mistaken for noise and attenuated to the floor.
        padded = np.pad(minima, NOISE_SPAN, mode="edge")
        windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * NOISE_SPAN + 1)
        self._noise = np.median(windows, axis=1) * NOISE_BIAS

    def process(self, audio) -> np.ndarray:
        """Reduce noise in one chunk; returns whole hops, delayed by one hop."""
        audio = np.asarray(audio, dtype=np.float32).ravel()
        buffer = np.concatenate((self._history, audio))
        frames = (len(buffer) - FRAME) // HOP + 1 if len(buffer) >= FRAME else 0
        if frames <= 0:
            self._history = buffer
            return np.empty(0, dtype=np.float32)
        windows = np.lib.stride_tricks.sliding_window_view(buffer, FRAME)[:frames * HOP:HOP]
        spectra = np.fft.rfft(windows * self._window, axis=1)
        powers = np.abs(spectra) ** 2
        gains = np.empty_like(powers)
        for index, power in enumerate(powers):
            frame_power = float(power.sum())
            if frame_power < SILENCE * FRAME:
                # A gated or empty frame carries no noise to measure and
                # nothing worth changing. Keep the state for the next one.
                gains[index] = 1.0
                continue
            self._power = power if not self._power.any() else (
                POWER_SMOOTHING * self._power + (1 - POWER_SMOOTHING) * power)
            self._track_noise(self._power)
            noise = np.maximum(self._noise, 1e-30)
            posterior = power / noise
            prior = (PRIOR_SMOOTHING * self._last_clean / noise
                     + (1 - PRIOR_SMOOTHING) * np.maximum(posterior - 1, 0))
            gain = prior / (1 + prior)
            gain = 1 - self.strength * (1 - gain)
            gain = np.maximum(gain, self.floor)
            self._gain = gain
            self._last_clean = gain * gain * power
            gains[index] = gain
        cleaned = np.fft.irfft(spectra * gains, n=FRAME, axis=1).astype(np.float32) * self._window
        total = (frames - 1) * HOP + FRAME
        output = np.zeros(total, dtype=np.float32)
        output[:FRAME - HOP] = self._overlap
        for index in range(frames):
            output[index * HOP:index * HOP + FRAME] += cleaned[index]
        complete = frames * HOP
        self._overlap = output[complete:].copy()
        self._history = buffer[complete:].copy()
        return output[:complete]
