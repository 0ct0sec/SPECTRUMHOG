# SPDX-License-Identifier: GPL-3.0-or-later
"""Automatic tuner gain and receiver frequency calibration for AIO v2 streams.

The RTL2832U digitises 8-bit I/Q. Too little tuner gain leaves a weak
channel near the quantisation floor; too much clips the strongest signal
anywhere in the 2.4 MHz span and spreads its intermodulation over the
wanted channel. ``GainController`` reads each stream block's peak and
clipping share and keeps the peak a few dB under full scale, so the tuner
runs as hot as the band allows. ``FrequencyEstimate`` turns the carrier
offsets the demodulators measure into one parts-per-million estimate of
the receiver's reference error, with one vote per channel so a long listen
to one off-frequency transmitter cannot outvote the others.

Levels are measured on the signed bytes the backend delivers, so -128 and
127 are the clipped values. Nothing here identifies a transmitter or turns
relative levels into dBm.
"""
from __future__ import annotations

import collections
import math
from dataclasses import dataclass
from typing import Optional

import numpy as np

FULL_SCALE = 128.0
HEADROOM_DBFS = -12.0        # raise the gain while the peak stays below this
OVERLOAD_DBFS = -2.0         # lower it when the peak comes within 2 dB of full scale
CLIP_FRACTION = 2e-5         # or when more than this share of values clip
HEAVY_CLIP_FRACTION = 1e-3   # a larger step down for heavy clipping
EXTREME_CLIP_FRACTION = 0.1  # and a 12 dB step when a strong station swamps the ADC
RAISE_AFTER_S = 0.5          # unused headroom must last this long before a step up
HOLD_S = 0.3                 # shortest signal time between two gain changes
CEILING_S = 10.0             # a gain that clipped stays off limits for this long
STEP_UP_DB = 2.0
STEP_DOWN_DB = 3.0
HEAVY_STEP_DOWN_DB = 6.0
EXTREME_STEP_DOWN_DB = 12.0
DEFAULT_GAIN_DB = 30.0       # where automatic gain starts without a previous choice
MAX_PPM = 100.0              # larger offsets are a tuning error, not a crystal error
VOTE_SMOOTHING = 0.9         # per-channel vote: weight kept from the previous block (about 1 s)
MAX_CHANNELS = 16


@dataclass(frozen=True)
class Levels:
    """ADC level statistics of one stream block of signed I/Q bytes."""

    peak_dbfs: float
    rms_dbfs: float
    clip_fraction: float
    values: int


def _dbfs(magnitude: float) -> float:
    return 20 * math.log10(magnitude / FULL_SCALE) if magnitude > 0 else -math.inf


def levels(iq) -> Levels:
    """Measure the peak, RMS and clipped share of signed interleaved I/Q bytes.

    Each I and Q value counts once. The RMS samples every sixteenth I/Q
    pair, keeping both planes so a carrier's phase cannot hide its power.
    A 100 ms block holds 480,000 values; peak and clipping use every value.
    """
    values = np.frombuffer(iq, dtype=np.int8)
    count = len(values)
    if not count:
        return Levels(-math.inf, -math.inf, 0.0, 0)
    peak = max(int(values.max()), -int(values.min()))
    clipped = int(np.count_nonzero(values >= 127)) + int(np.count_nonzero(values <= -128))
    subset = (values[:count - count % 2].reshape(-1, 2)[::16] if count > 1 else values).astype(np.float32)
    rms = float(np.sqrt(np.mean(subset * subset)))
    return Levels(_dbfs(peak), _dbfs(rms), clipped / count, count)


def default_index(gains) -> int:
    """The table index nearest 30 dB, or the middle of a table without values."""
    if not gains:
        return 0
    target = DEFAULT_GAIN_DB * 10
    return min(range(len(gains)), key=lambda index: (abs(gains[index] - target), index))


class GainController:
    """Choose a tuner gain index from block level statistics.

    The gain rises by at least 2 dB after half a second with more than 12 dB
    of unused headroom, and falls by at least 3 dB (6 dB with more than
    0.1 % of values clipped, 12 dB above 10 %) as soon as values clip or the
    peak comes within 2 dB of full scale. A gain reached by stepping down becomes a ceiling for ten
    seconds, so speech bursts on an otherwise quiet channel do not pump the
    gain up and down between transmissions. Changes are at least 0.3 s of
    received signal apart, which covers the two blocks a change takes to
    reach the samples through the backend's prefetch.
    """

    def __init__(self, gains, index=None):
        if not gains:
            raise ValueError("automatic gain needs the tuner gain table")
        self.gains = tuple(int(gain) for gain in gains)
        if list(self.gains) != sorted(self.gains):
            raise ValueError("tuner gain table must be sorted")
        if index is None:
            index = default_index(self.gains)
        self.index = max(0, min(len(self.gains) - 1, int(index)))
        self._since_change = math.inf
        self._quiet_s = 0.0
        self._ceiling: Optional[int] = None
        self._ceiling_age = 0.0

    @property
    def gain_db(self) -> float:
        return self.gains[self.index] / 10

    def _step(self, delta_db: float) -> int:
        current = self.gains[self.index]
        if delta_db > 0:
            for index in range(self.index + 1, len(self.gains)):
                if self.gains[index] >= current + delta_db * 10:
                    return index
            return len(self.gains) - 1
        for index in range(self.index - 1, -1, -1):
            if self.gains[index] <= current + delta_db * 10:
                return index
        return 0

    def update(self, report: Levels, seconds: float) -> Optional[int]:
        """Account for one block of ``seconds``; return a new index to apply, or None."""
        seconds = max(0.0, float(seconds)) if math.isfinite(seconds) else 0.0
        self._since_change += seconds
        self._ceiling_age += seconds
        target = None
        overload = report.clip_fraction > CLIP_FRACTION or report.peak_dbfs > OVERLOAD_DBFS
        if overload:
            self._quiet_s = 0.0
            if self._since_change >= HOLD_S:
                step = (EXTREME_STEP_DOWN_DB if report.clip_fraction > EXTREME_CLIP_FRACTION
                        else HEAVY_STEP_DOWN_DB if report.clip_fraction > HEAVY_CLIP_FRACTION
                        else STEP_DOWN_DB)
                target = self._step(-step)
                self._ceiling, self._ceiling_age = target, 0.0
        elif report.peak_dbfs < HEADROOM_DBFS:
            self._quiet_s += seconds
            if self._quiet_s >= RAISE_AFTER_S and self._since_change >= HOLD_S:
                limit = len(self.gains) - 1
                if self._ceiling is not None and self._ceiling_age < CEILING_S:
                    limit = self._ceiling
                target = min(limit, self._step(STEP_UP_DB))
        else:
            self._quiet_s = 0.0
        if target is None or target == self.index:
            return None
        self.index = target
        self._since_change = 0.0
        self._quiet_s = 0.0
        return target


def ppm_from_offset(offset_hz: float, lo_mhz: float) -> float:
    """Receiver reference error, as the librtlsdr correction that would remove it.

    A carrier found ``offset_hz`` above its nominal baseband position means the
    local oscillator is low by that amount: the reference runs slow and the
    correction is negative. One ppm at ``lo_mhz`` is ``lo_mhz`` Hz.
    """
    return -float(offset_hz) / float(lo_mhz)


def offset_from_ppm(ppm: float, lo_mhz: float) -> float:
    """Where a carrier appears relative to its nominal position for that error."""
    return -float(ppm) * float(lo_mhz)


class FrequencyEstimate:
    """Median of per-channel reference-error votes from received carriers."""

    def __init__(self, channels: int = MAX_CHANNELS):
        self.limit = max(1, int(channels))
        self._votes: collections.OrderedDict = collections.OrderedDict()

    def add(self, channel_mhz: float, offset_hz: float, lo_mhz: float) -> bool:
        """Record one block's carrier offset; False when it cannot be a crystal error."""
        if not all(math.isfinite(value) for value in (channel_mhz, offset_hz, lo_mhz)) or lo_mhz <= 0:
            return False
        ppm = ppm_from_offset(offset_hz, lo_mhz)
        if abs(ppm) > MAX_PPM:
            return False
        key = round(float(channel_mhz), 6)
        previous = self._votes.pop(key, None)
        self._votes[key] = ppm if previous is None else VOTE_SMOOTHING * previous + (1 - VOTE_SMOOTHING) * ppm
        while len(self._votes) > self.limit:
            self._votes.popitem(last=False)
        return True

    @property
    def channels(self) -> int:
        return len(self._votes)

    @property
    def ppm(self) -> Optional[float]:
        if not self._votes:
            return None
        return float(np.median(list(self._votes.values())))

    def clear(self):
        self._votes.clear()
