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
from typing import Optional, Sequence

import numpy as np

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


@dataclass(frozen=True)
class ChannelPower:
    number: int
    mhz: float
    width_mhz: float
    power_db: float
    peak_db: float
    floor_db: float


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
               skirt_db: float = SKIRT_DB, limit: int = PEAK_LIMIT) -> list:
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
    smooth = _median_smooth(work, f0, f1)
    core = smooth[1:-1]
    left = smooth[:-2]
    right = smooth[2:]
    keep = (core >= thr) & (core >= left) & (core > right) & (np.maximum(left, right) >= core - skirt_db)
    maxima = (np.flatnonzero(keep) + 1).tolist()
    # A hump that runs off either end has no interior falling edge.
    if smooth[0] >= thr and smooth[0] > smooth[1] and smooth[1] >= smooth[0] - skirt_db:
        maxima.insert(0, 0)
    if smooth[-1] >= thr and smooth[-1] >= smooth[-2] and smooth[-2] >= smooth[-1] - skirt_db:
        if not maxima or maxima[-1] != n - 1:
            maxima.append(n - 1)
    if not maxima:
        return []
    # A maximum joins the group whose top it cannot be separated from by a
    # valley. The test is against the group's highest maximum, not its last
    # one: noise bumps on a skirt step down into a valley a fraction of a dB
    # at a time, and comparing neighbours would chain two signals together.
    groups = [[maxima[0]]]
    tops = [maxima[0]]
    for i in maxima[1:]:
        gp = tops[-1]
        valley = float(smooth[gp:i + 1].min())
        lower = min(float(smooth[gp]), float(smooth[i]))
        if lower - valley < valley_db:
            groups[-1].append(i)
            if smooth[i] > smooth[gp]:
                tops[-1] = i
        else:
            groups.append([i])
            tops.append(i)
    freqs = bin_mhz(n, f0, f1)
    bin_w = (f1 - f0) / n
    peaks = []
    for gi, group in enumerate(groups):
        gp = tops[gi]
        g0, g1 = group[0], group[-1]
        left_limit, right_limit = 0, n - 1
        if gi > 0:
            prev = groups[gi - 1][-1]
            left_limit = prev + int(np.argmin(smooth[prev:g0 + 1]))
        if gi + 1 < len(groups):
            nxt = groups[gi + 1][0]
            right_limit = g1 + int(np.argmin(smooth[g1:nxt + 1]))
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


def channel_powers(db, f0: float, f1: float, channels: Sequence, floor_db: Optional[float] = None) -> list:
    """Linear-mean power and peak per channel, for channels mostly inside the span."""
    work = np.asarray(db, dtype=float)
    n = len(work)
    if n < 4 or not (f1 > f0):
        return []
    if floor_db is None or not np.isfinite(floor_db):
        floor_db = noise_floor_db(work)
    freqs = bin_mhz(n, f0, f1)
    bin_w = (f1 - f0) / n
    out = []
    for number, centre, width in channels:
        mask = np.abs(freqs - centre) <= width / 2.0
        count = int(mask.sum())
        if count < max(3, 0.5 * width / bin_w):
            continue
        seg = work[mask]
        seg = seg[np.isfinite(seg)]
        if seg.size == 0:
            continue
        lin = float(np.mean(10.0 ** (np.clip(seg, -300.0, 100.0) / 10.0)))
        power = float(np.log10(lin) * 10.0) if lin > 0 else float("nan")
        out.append(ChannelPower(
            number=int(number), mhz=float(centre), width_mhz=float(width),
            power_db=power, peak_db=float(seg.max()), floor_db=float(floor_db)))
    return out


class Occupancy:
    """Fraction of recent sweeps in which a channel was busy. Keyed by span,
    so a retune does not keep the previous channel's history."""

    def __init__(self, window_s: float = OCC_WINDOW_S):
        self.window_s = window_s
        self._key = None
        self._hist = {}

    def update(self, key, readings, now: float):
        """readings: (channel number, busy) pairs at time `now`."""
        if key != self._key:
            self._hist.clear()
            self._key = key
        for number, busy in readings:
            hist = self._hist.setdefault(int(number), collections.deque())
            hist.append((now, 1.0 if busy else 0.0))
        self._prune(now)

    def fraction(self, number: int, now: Optional[float] = None) -> Optional[float]:
        hist = self._hist.get(int(number))
        if not hist:
            return None
        if now is None:
            now = hist[-1][0]
        self._prune(now)
        hist = self._hist.get(int(number))
        if not hist:
            return None
        return sum(flag for _, flag in hist) / len(hist)

    def count(self, now: Optional[float] = None) -> int:
        if now is not None:
            self._prune(now)
        if not self._hist:
            return 0
        return max(len(hist) for hist in self._hist.values())

    def _prune(self, now: float):
        cutoff = now - self.window_s
        for number, hist in list(self._hist.items()):
            while hist and hist[0][0] < cutoff:
                hist.popleft()
            if not hist:
                del self._hist[number]


def fmt_mhz_col(mhz: float) -> str:
    text = "%.0f" % mhz if abs(mhz - round(mhz)) < 0.05 else "%.1f" % mhz
    return "%8s" % text


def fmt_width(mhz: float) -> str:
    text = "%.0f" % mhz if mhz >= 10 else "%.1f" % mhz
    return "%5s" % text
