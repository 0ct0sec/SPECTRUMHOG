# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Measurements on a spectrum the radio already produced.

Levels are the firmware's relative dB, not calibrated dBm. The noise floor is
    the 20th percentile of a span that has bins well below its strongest one,
    remembered per band so a live view filled by one signal can still be
    compared with it.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Optional, Sequence

import numpy as np

if TYPE_CHECKING:
    from .carriers import CarrierHint

SNR_DB = 8.0            # a signal has to clear the floor by this much
VALLEY_DB = 6.0         # shallower dips are one signal, not two
SKIRT_DB = 12.0         # a lone bin this far above both neighbours is a spike
SMOOTH_MHZ = 0.8        # median width; kills bin ripple, keeps a 1 MHz tone
FLOOR_PERCENTILE = 20.0
CONTRAST_DB = 8.0       # p80 - p20 at least this, or the span has no quiet bins
FLOOR_RISE = 0.05       # per sweep, toward a higher floor (gain, temperature)
OCC_WINDOW_S = 8.0
PEAK_LIMIT = 16
AXIS_MARKS = 8

# (channel, centre MHz, width MHz). 5 GHz centres are 5000 + 5 * channel.
WIFI_24 = tuple((ch, 2407 + 5 * ch, 20) for ch in range(1, 14)) + ((14, 2484, 20),)
WIFI_5 = tuple((ch, 5000 + 5 * ch, 20) for ch in (
    list(range(36, 65, 4)) + list(range(100, 145, 4)) + list(range(149, 178, 4))))


@dataclass(frozen=True)
class Peak:
    mhz: float
    level_db: float
    width_mhz: float
    snr_db: float
    floor_db: float
    near: str = ""
    hint: CarrierHint | None = None
    edge_clipped: bool = False  # Measured support touches a span edge or missing bins.


@dataclass(frozen=True)
class ChannelPower:
    number: int
    mhz: float
    width_mhz: float
    power_db: float
    peak_db: float
    floor_db: float


@dataclass(frozen=True)
class SpectrumMeasurement:
    key: tuple
    acquired_at: float
    floor_db: float
    channels: tuple


def bin_mhz(n: int, f0: float, f1: float) -> np.ndarray:
    """Centre frequency of each bin. Bin 0 starts at f0 and the last ends at f1."""
    if n <= 0 or not (f1 > f0):
        return np.zeros(max(int(n), 0))
    step = (f1 - f0) / n
    return f0 + (np.arange(n) + 0.5) * step


def noise_floor_db(db) -> float:
    finite = np.asarray(db, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return float("nan")
    return float(np.percentile(finite, FLOOR_PERCENTILE))


class NoiseFloor:
    """Remember a floor from spans that contain quiet bins.

        A live window sitting inside one transmission has no quiet bins, so its
        own percentile is the signal. The floor is taken from a span whose
        strongest bin clears the 20th percentile, and kept until a quieter
        span replaces it. A higher floor is approached slowly, so one loud
        frame does not become the new noise level; a gain change should clear
        the memory.
    """

    def __init__(self, rise: float = FLOOR_RISE, contrast_db: float = CONTRAST_DB):
        self.rise = rise
        self.contrast_db = contrast_db
        self.remembered = {}

    def clear(self):
        self.remembered.clear()

    def estimate(self, db, f0: float, f1: float, kind: str = "snap") -> float:
        finite = np.asarray(db, dtype=float)
        finite = finite[np.isfinite(finite)]
        if finite.size == 0 or not (f1 > f0):
            return float("nan")
        p20 = float(np.percentile(finite, FLOOR_PERCENTILE))
        peak = float(finite.max())
        band = "2.4" if (f0 + f1) / 2.0 < 4000 else "5"
        key = (band, kind)
        # A few loud bins do not move the 20th percentile, so contrast is the
        # gap up to the strongest bin. A span filled by one signal has none.
        if peak - p20 >= self.contrast_db:
            prev = self.remembered.get(key)
            if prev is None or p20 <= prev:
                self.remembered[key] = p20
            else:
                self.remembered[key] = prev + self.rise * (p20 - prev)
            return self.remembered[key]
        remembered = self.remembered.get(key)
        return p20 if remembered is None else remembered


def _median_smooth(work: np.ndarray, f0: float, f1: float, width_mhz: float = SMOOTH_MHZ) -> np.ndarray:
    """Median over about `width_mhz`, so FFT ripple does not become extra signals.

    The window shrinks on a narrow span so it cannot erase the whole view.
    """
    n = len(work)
    bin_w = (f1 - f0) / n
    width = min(width_mhz, (f1 - f0) / 40.0)
    k = int(round(width / bin_w))
    if k < 3:
        return work
    if k % 2 == 0:
        k += 1
    pad = k // 2
    padded = np.pad(work, pad, mode="edge")
    return np.median(np.lib.stride_tricks.sliding_window_view(padded, k), axis=-1)


def find_peaks(db, f0: float, f1: float, *, floor_db: Optional[float] = None,
               snr_db: float = SNR_DB, valley_db: float = VALLEY_DB,
               skirt_db: float = SKIRT_DB, limit: int = PEAK_LIMIT,
               smooth_mhz: float = SMOOTH_MHZ) -> list:
    """Signals above the floor, one per hump.

    Detection runs on a short median smooth, so a ripply Wi-Fi top is one
    signal. Frequency is the middle of the part within 3 dB of the plateau,
    and width is how far that plateau stays up, out to the valley that
    separates it from the next signal. The level is the raw maximum inside
    the width. A one-bin spike is dropped.
    """
    work = np.asarray(db, dtype=float).copy()
    n = len(work)
    if n < 5 or not (f1 > f0):
        return []
    bad = ~np.isfinite(work)
    if bad.all():
        return []
    if floor_db is None or not np.isfinite(floor_db):
        floor_db = noise_floor_db(work)     # before the holes are filled in
    if not np.isfinite(floor_db):
        return []
    work[bad] = -300.0
    thr = floor_db + snr_db
    smooth = _median_smooth(work, f0, f1, smooth_mhz)
    # Compare both ends of a flat run with its outside neighbours. Checking
    # only the last bin mistakes every descending flat shoulder for another
    # maximum and shifts the reported centre when the spectrum is reversed.
    starts = np.r_[0, np.flatnonzero(smooth[1:] != smooth[:-1]) + 1]
    ends = np.r_[starts[1:] - 1, n - 1]
    levels = smooth[starts]
    left = np.r_[-np.inf, smooth[starts[1:] - 1]]
    right = np.r_[smooth[ends[:-1] + 1], -np.inf]
    keep = ((levels >= thr) & (levels > left) & (levels > right)
            & ((ends > starts) | (np.maximum(left, right) >= levels - skirt_db)))
    maxima = ends[keep].tolist()
    centres = ((starts[keep] + ends[keep]) / 2.0).tolist()
    if not maxima:
        return []
    # Join humps across the highest valleys first, comparing their highest
    # maxima. This keeps noise bumps from chaining two signals together and
    # avoids assigning every ambiguous shoulder to whichever signal happens
    # to come first in frequency order.
    parents = list(range(len(maxima)))
    group_tops = maxima.copy()

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    valleys = [float(smooth[a:b + 1].min()) for a, b in zip(maxima, maxima[1:])]
    # At equal valleys prefer the taller, then closer neighbour. Plateau
    # centres keep that distance independent of which end is scanned first.
    boundaries = sorted(range(len(valleys)), key=lambda i: (
        -valleys[i], -max(smooth[maxima[i]], smooth[maxima[i + 1]]),
        centres[i + 1] - centres[i]))
    for i in boundaries:
        left, right = root(i), root(i + 1)
        lp, rp = group_tops[left], group_tops[right]
        if min(smooth[lp], smooth[rp]) - valleys[i] < valley_db:
            parents[right] = left
            if smooth[rp] > smooth[lp]:
                group_tops[left] = rp
    grouped = {}
    for i, maximum in enumerate(maxima):
        grouped.setdefault(root(i), []).append(maximum)
    groups = list(grouped.values())
    tops = [group_tops[i] for i in grouped]
    freqs = bin_mhz(n, f0, f1)
    bin_w = (f1 - f0) / n
    peaks = []
    for gi, group in enumerate(groups):
        gp = tops[gi]
        g0, g1 = group[0], group[-1]
        left_limit, right_limit = 0, n - 1
        # Split a flat valley at its middle; choosing its first bin would
        # assign the entire valley to whichever signal lies on the right.
        if gi > 0:
            prev = groups[gi - 1][-1]
            gap = smooth[prev:g0 + 1]
            bottom = np.flatnonzero(gap == gap.min())
            left_limit = prev + int((bottom[0] + bottom[-1] + 1) // 2)
        if gi + 1 < len(groups):
            nxt = groups[gi + 1][0]
            gap = smooth[g1:nxt + 1]
            bottom = np.flatnonzero(gap == gap.min())
            right_limit = g1 + int((bottom[0] + bottom[-1]) // 2)
        # The top is the maxima within a valley of the highest one; bumps on
        # the skirt that merged into the group do not set the plateau level.
        # Median, not the loudest bin: ripple on a wide top must not set the width.
        top_levels = np.array([smooth[j] for j in group if smooth[j] >= smooth[gp] - valley_db])
        plateau = float(np.median(top_levels))
        floor_line = max(thr, float(top_levels.min()) - valley_db)
        lo = hi = gp
        while lo > left_limit and smooth[lo - 1] >= floor_line:
            lo -= 1
        while hi < right_limit and smooth[hi + 1] >= floor_line:
            hi += 1
        top = np.flatnonzero(smooth[lo:hi + 1] >= plateau - 3.0)
        if top.size:
            a = lo + int(top[0])
            b = lo + int(top[-1])
        else:
            a, b = lo, hi
        level = float(work[lo:hi + 1].max())
        width = float(max(bin_w, freqs[hi] - freqs[lo] + bin_w))
        peaks.append(Peak(
            mhz=float((freqs[a] + freqs[b]) / 2.0),
            level_db=level,
            width_mhz=width,
            snr_db=level - floor_db,
            floor_db=float(floor_db),
            edge_clipped=bool(lo == 0 or hi == n - 1 or
                              bad[max(0, lo - 1):min(n, hi + 2)].any()),
        ))
    peaks.sort(key=lambda p: -p.level_db)
    return peaks[:limit]


def band_channels(f0: float, f1: float) -> Sequence:
    """20 MHz Wi-Fi channel plan for whichever band this span sits in."""
    mid = (float(f0) + float(f1)) / 2.0
    if mid < 3000:
        return WIFI_24
    if mid > 4000:
        return WIFI_5
    return ()


@lru_cache(maxsize=32)
def _channel_slices(n, f0, f1, channels):
    freqs = bin_mhz(n, f0, f1)
    bin_w = (f1 - f0) / n
    slices = []
    for number, centre, width in channels:
        a = int(np.searchsorted(freqs, centre - width / 2.0, side="left"))
        b = int(np.searchsorted(freqs, centre + width / 2.0, side="right"))
        minimum = max(3, 0.5 * width / bin_w)
        if b - a >= minimum:
            slices.append((number, centre, width, a, b, minimum))
    return tuple(slices)


def channel_powers(db, f0: float, f1: float, channels: Sequence, floor_db: Optional[float] = None) -> list:
    """Linear-mean power and peak per channel, for channels mostly inside the span."""
    work = np.asarray(db, dtype=float)
    n = len(work)
    if n < 4 or not (f1 > f0):
        return []
    if floor_db is None or not np.isfinite(floor_db):
        floor_db = noise_floor_db(work)
    slices = _channel_slices(n, float(f0), float(f1), tuple(tuple(c) for c in channels))
    if not slices:
        return []
    finite = np.isfinite(work)
    linear = 10.0 ** (np.clip(work, -300.0, 100.0) / 10.0)
    out = []
    for number, centre, width, a, b, minimum in slices:
        valid = finite[a:b]
        seg = work[a:b][valid]
        # Missing bins are not measured bandwidth. A handful of surviving
        # bins cannot stand in for a whole channel, even inside a wide span.
        if seg.size < minimum:
            continue
        lin = float(np.mean(linear[a:b][valid]))
        power = float(np.log10(lin) * 10.0) if lin > 0 else float("nan")
        out.append(ChannelPower(
            number=int(number), mhz=float(centre), width_mhz=float(width),
            power_db=power, peak_db=float(seg.max()), floor_db=float(floor_db)))
    return out


def channel_busy_counts(rows, f0: float, f1: float, channels: Sequence, floor_db: float) -> list:
    """Classify every retained spectrum, vectorized across a continuous block."""
    work = np.asarray(rows, dtype=float)
    n = work.shape[-1]
    if n < 4 or not (f1 > f0) or not np.isfinite(floor_db):
        return []
    slices = _channel_slices(n, float(f0), float(f1), tuple(tuple(c) for c in channels))
    if not slices:
        return []
    finite = np.isfinite(work)
    linear = np.where(finite, 10.0 ** (np.clip(work, -300.0, 100.0) / 10.0), 0.0)
    out = []
    for number, _, _, a, b, minimum in slices:
        counts = finite[:, a:b].sum(axis=1)
        valid = counts >= minimum
        if not valid.any():
            continue
        powers = 10.0 * np.log10(linear[:, a:b].sum(axis=1)[valid] / counts[valid])
        out.append((int(number), int((powers >= floor_db + SNR_DB).sum()), int(valid.sum())))
    return out


class Occupancy:
    """Fraction of recently acquired spectra in which a channel was busy.

    Acquisition settings scope the history. Entries may aggregate rows from
    one continuous block; their sample counts remain weighted separately.
    Dropping unexpired entries marks the result incomplete until they age out.
    """

    def __init__(self, window_s: float = OCC_WINDOW_S, max_entries: int = 8192):
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self.window_s = window_s
        self.max_entries = max_entries
        self._key = None
        self._hist = {}
        self._incomplete_until = {}
        self._busy_counts = {}
        self._sample_counts = {}

    def update(self, key, readings, now: float):
        """readings: (channel number, busy) pairs at time `now`."""
        self.update_counts(key, ((number, int(bool(busy)), 1) for number, busy in readings), now)

    def update_counts(self, key, readings, now: float):
        """Store (channel, busy count, sample count), e.g. one CSPEC block."""
        if key != self._key:
            self._hist.clear()
            self._incomplete_until.clear()
            self._busy_counts.clear()
            self._sample_counts.clear()
            self._key = key
        self._prune(now)
        for number, busy, total in readings:
            number = int(number)
            hist = self._hist.setdefault(number, collections.deque())
            if len(hist) >= self.max_entries:
                dropped_at, dropped_busy, dropped_total = hist.popleft()
                self._busy_counts[number] -= dropped_busy
                self._sample_counts[number] -= dropped_total
                self._incomplete_until[number] = dropped_at + self.window_s
            hist.append((now, busy, total))
            self._busy_counts[number] = self._busy_counts.get(number, 0) + busy
            self._sample_counts[number] = self._sample_counts.get(number, 0) + total

    def fraction(self, number: int, now: Optional[float] = None) -> Optional[float]:
        hist = self._hist.get(int(number))
        if not hist:
            return None
        if now is None:
            now = hist[-1][0]
        self._prune(now)
        hist = self._hist.get(int(number))
        if not hist or int(number) in self._incomplete_until:
            return None
        return self._busy_counts[int(number)] / self._sample_counts[int(number)]

    def count(self, now: Optional[float] = None) -> int:
        if now is not None:
            self._prune(now)
        if not self._hist:
            return 0
        return max(self._sample_counts.values())

    def snapshot(self, key, numbers, now: float):
        """Return one coherent view; a different acquisition never shares it."""
        self._prune(now)
        if key is None or key != self._key:
            return 0, {}, False
        return (self.count(), {number: self.fraction(number, now) for number in numbers},
                bool(self._incomplete_until))

    def _prune(self, now: float):
        cutoff = now - self.window_s
        for number, until in list(self._incomplete_until.items()):
            if now > until:
                del self._incomplete_until[number]
        for number, hist in list(self._hist.items()):
            while hist and hist[0][0] < cutoff:
                _, busy, total = hist.popleft()
                self._busy_counts[number] -= busy
                self._sample_counts[number] -= total
            if not hist:
                del self._hist[number]
                del self._busy_counts[number]
                del self._sample_counts[number]


def fmt_mhz_col(mhz: float) -> str:
    text = "%.0f" % mhz if abs(mhz - round(mhz)) < 0.05 else "%.1f" % mhz
    return "%8s" % text


def fmt_width(mhz: float) -> str:
    text = "%.0f" % mhz if mhz >= 10 else "%.1f" % mhz
    return "%5s" % text
