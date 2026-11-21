# SPDX-License-Identifier: GPL-3.0-or-later
"""CTCSS sub-audible tone detection on narrowband FM voice, NumPy only.

Analog repeaters and PMR446/FRS radios key their squelch with one of the
standard continuous tone-coded squelch (CTCSS) tones between 67 and 254 Hz,
sent under the speech at about a tenth of the deviation. The detector takes
the demodulator's audio before its 300 Hz speech high-pass, decimates it to
2 kHz, keeps the last two seconds of open-squelch audio and looks for one
stable spectral line in the tone band that stands well above the rest of
the band and above any second line. Voiced speech is told apart by its
wandering pitch, which widens the line, and by its harmonics, so the
analysis rate keeps every tone's second harmonic in band. A line is
reported only after half a second of evaluations agreeing on the same
standard tone within half a hertz. Digital coded squelch (DCS) is not
decoded. The tone identifies a squelch setting, not a user or an agency.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional

import numpy as np

from . import fm
from .measure import fft_size, peak_offset

AUDIO_RATE = fm.AUDIO_RATE
RATE = 2_000                    # decimated analysis rate; keeps every tone's second harmonic in band
WINDOW_S = 2.0                  # audio kept for one evaluation
MIN_WINDOW_S = 1.0              # audio needed before the first evaluation
RELEASE_S = 0.3                 # closed squelch that ends the transmission
BAND_HZ = (60.0, 262.0)
MATCH_HZ = 1.0                  # measured line must sit this close to a standard tone
EXCESS_DB = 10.0                # line power over the band median
SEPARATION_DB = 4.0             # line power over the next distinct line
DISTINCT_HZ = 5.0               # lines closer than this are the same line
WIDTH_FACTOR = 3.0              # widest -6 dB line, in hertz-seconds; a steady tone is 1.4
HARMONIC_DB = -10.0             # a second harmonic above this marks voiced speech
STABLE_HZ = 0.5                 # consecutive measurements must agree this closely
AGREEMENTS = 5                  # consecutive evaluations (half a second) naming the same tone
TONES = (67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5,
         107.2, 110.9, 114.8, 118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7,
         159.8, 162.2, 165.5, 167.9, 171.3, 173.8, 177.3, 179.9, 183.5, 186.2, 189.9, 192.8,
         196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8, 250.3, 254.1)
_NFFT = 8192


def standard_tone(hz: float):
    """The standard tone within MATCH_HZ of a measured line, else None."""
    nearest = min(TONES, key=lambda tone: abs(tone - hz))
    return nearest if abs(nearest - hz) <= MATCH_HZ else None


@dataclass(frozen=True)
class Line:
    """The strongest line in the tone band of one analysis window."""
    hz: float
    excess_db: float        # over the band's median power
    separation_db: float    # over the strongest line more than DISTINCT_HZ away
    width_hz: float         # -6 dB width; a steady tone is about 1.4 / seconds
    harmonic_db: Optional[float]   # power at twice the line relative to it, if in band
    seconds: float

    def tone_like(self) -> bool:
        return (self.excess_db >= EXCESS_DB and self.separation_db >= SEPARATION_DB
                and self.width_hz <= WIDTH_FACTOR / self.seconds
                and (self.harmonic_db is None or self.harmonic_db <= HARMONIC_DB))


def measure(samples, rate_hz: int = RATE) -> Optional[Line]:
    """Measure the strongest line in the tone band, or None without one.

    The spectrum is Hann-windowed and zero-padded so a line's frequency can
    be interpolated to a fraction of a hertz. Voiced speech differs from a
    CTCSS tone in every column: its pitch wanders, which widens the line,
    and it carries harmonics.
    """
    samples = np.asarray(samples, dtype=np.float64)
    count = len(samples)
    if count < 8 or not math.isfinite(rate_hz) or rate_hz <= 0:
        return None
    windowed = samples * np.hanning(count)
    nfft = fft_size(count, _NFFT)
    power = np.abs(np.fft.rfft(windowed, nfft)) ** 2
    frequencies = np.fft.rfftfreq(nfft, 1 / rate_hz)
    band = np.flatnonzero((frequencies >= BAND_HZ[0]) & (frequencies <= BAND_HZ[1]))
    if len(band) < 3:
        return None
    band_power = power[band]
    median = max(float(np.median(band_power)), 1e-30)
    peak = band[int(np.argmax(band_power))]
    if peak == len(power) - 1:
        return None  # A peak at Nyquist has no upper neighbour to measure.
    left, centre, right = power[peak - 1], power[peak], power[peak + 1]
    if centre <= 0:
        return None
    line_hz = float(frequencies[peak] + peak_offset(left, centre, right) * rate_hz / nfft)
    others = band[np.abs(frequencies[band] - line_hz) > DISTINCT_HZ]
    second = max(float(power[others].max()), 1e-30) if len(others) else 1e-30
    threshold = centre / 4
    low = high = peak
    while low > 0 and power[low - 1] >= threshold:
        low -= 1
    while high < len(power) - 1 and power[high + 1] >= threshold:
        high += 1
    harmonic_db = None
    double = 2 * line_hz
    if double + DISTINCT_HZ < rate_hz / 2:
        region = (frequencies >= double - DISTINCT_HZ / 2) & (frequencies <= double + DISTINCT_HZ / 2)
        if np.any(region):
            harmonic_db = 10 * math.log10(max(float(power[region].max()), 1e-30) / float(centre))
    return Line(line_hz, 10 * math.log10(float(centre) / median), 10 * math.log10(float(centre) / second),
                (high - low + 1) * rate_hz / nfft, harmonic_db, count / rate_hz)


class Detector:
    """Streaming CTCSS detection; feed each block's audio and squelch state.

    ``tone`` is the standard tone currently detected on the open channel and
    ``last_tone`` the most recent one on this stream. ``line_hz`` is the
    measured frequency behind the current detection.
    """

    def __init__(self, rate_hz: int = AUDIO_RATE):
        if rate_hz != AUDIO_RATE:
            raise ValueError("CTCSS detection needs the 48 kHz voice audio")
        # 48 kHz to 8 kHz, then to 2 kHz with the passband flat to about
        # 600 Hz: the second harmonic of every tone stays measurable.
        self._stage1 = fm._Decimator(fm._lowpass(97, 1_000, rate_hz), 6, np.float32)
        self._stage2 = fm._Decimator(fm._lowpass(241, 700, rate_hz / 6), 4, np.float32)
        self._closed = 0
        self.last_tone = None
        self._reset()

    def _reset(self):
        self._buffer = np.empty(0, dtype=np.float32)
        self._until_measure = int(MIN_WINDOW_S * RATE)
        self._agreed = None
        self._agreements = 0
        self.tone = None
        self.line_hz = None

    def process(self, audio, open_: bool):
        audio = np.asarray(audio, dtype=np.float32).ravel()
        low = self._stage2.process(self._stage1.process(audio)) if len(audio) else audio
        if not open_:
            self._closed += len(audio)
            if self._closed >= RELEASE_S * AUDIO_RATE and len(self._buffer):
                self._reset()
            return self.tone
        self._closed = 0
        keep = int(WINDOW_S * RATE)
        while len(low):
            count = min(len(low), self._until_measure)
            self._buffer = np.concatenate((self._buffer, low[:count]))[-keep:]
            low = low[count:]
            self._until_measure -= count
            if self._until_measure == 0:
                self._evaluate()
                self._until_measure = RATE // 10
        return self.tone

    def _evaluate(self):
        line = measure(self._buffer)
        tone = standard_tone(line.hz) if line is not None and line.tone_like() else None
        if (tone is not None and self._agreed is not None and tone == self._agreed[0]
                and abs(line.hz - self._agreed[1]) <= STABLE_HZ):
            self._agreements += 1
        else:
            self._agreements = 1 if tone is not None else 0
        self._agreed = (tone, line.hz) if tone is not None else None
        if tone is not None and self._agreements >= AGREEMENTS:
            self.tone, self.line_hz = tone, line.hz
            self.last_tone = tone
        else:
            self.tone, self.line_hz = None, None
