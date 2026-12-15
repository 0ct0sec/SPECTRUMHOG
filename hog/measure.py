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
import math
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
OCCUPIED_DB = 20.0      # a peak's occupied extent stays within this of its top bin
CREST_MIN_BINS = 6      # an extent of three to five bins cannot resolve the top's shape
ACTIVITY_WINDOW_S = 8.0  # history used for a peak's presence and hopping evidence
ACTIVITY_MIN_ROWS = 4   # fewer retained rows say nothing about duty
ACTIVITY_MIN_S = 1.0    # a shorter history says nothing about duty
HOP_STEADY = 0.7        # a position seen in this share of rows is a neighbour, not a hop
WIDE_SMOOTH_MHZ = 0.1   # coarse pass that keeps rippled blocks whole on narrow spans
WIDE_PEAK_MHZ = 0.3     # coarse-pass peaks this wide replace the fragments inside them
# Bands whose users are all wide (FM broadcast, Band III DAB), with the
# coarse plateau widths a block may have there: a short capture of a
# modulated FM station is a ragged hump that the fine pass breaks into
# pieces, and no 25 kHz channel lives there, so the coarse pass may take over
# from a narrower plateau; a hump wider than one station is two stations.
WIDE_BANDS = ((87.5, 108.0, 0.05, 0.3), (174.0, 240.0, 0.05, None))
WIDE_GAP_DB = 15.0       # a run of raw bins this far under a coarse block's level splits it
WIDE_BAND_GAP_DB = 25.0  # a modulated FM station is ragged, so its block tolerates deeper gaps
WIDE_GAP_BINS = 4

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
    # Edges of the measured extent. `mhz` is the middle of the top, which
    # sits off-centre in a lopsided block; NaN when not picked by find_peaks.
    lo_mhz: float = float("nan")
    hi_mhz: float = float("nan")


@dataclass(frozen=True)
class Shape:
    """Raw-bin shape of one detected peak, for the carrier classifier.

    `occupied_mhz` is the contiguous extent around the strongest bin that
    stays within OCCUPIED_DB of it and above the detection threshold. It
    is wider than the peak picker's plateau for a carrier with sidebands
    and about the same for a flat block. `crest_db` is the power of the
    strongest bin plus its stronger neighbour (a carrier can straddle two
    bins) relative to the rest of that extent; for an extent of one or two
    bins the first bins outside stand in for the rest. A dominant carrier
    gives a positive crest (AM at full modulation is +3 dB), a flat digital
    block a clearly negative one. An extent of three to five bins cannot
    resolve the shape and leaves the crest NaN.
    """
    level_db: float
    occupied_mhz: float
    crest_db: float
    clipped: bool = False  # The extent reached a span edge or a missing bin.


@dataclass(frozen=True)
class Activity:
    """How one detected peak behaved over recently acquired spectra.

    `presence` is the fraction of retained rows in which the peak's own
    bins cleared the detection threshold. `hops` counts distinct other
    positions where a burst of similar width appeared while this one was
    quiet, which is what a frequency-hopping link looks like on a span
    that contains several of its channels. `spread_mhz` is the occupied
    extent measured on the max-hold of the rows, which shows a modulated
    carrier's whole excursion where one short capture shows a sliver.
    """
    presence: float
    seconds: float
    rows: int
    hops: int = 0
    spread_mhz: float = 0.0  # occupied extent of the max-held rows: a modulated carrier's full excursion

    @property
    def known(self) -> bool:
        return self.rows >= ACTIVITY_MIN_ROWS and self.seconds >= ACTIVITY_MIN_S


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


def fft_size(count: int, minimum: int = 8192) -> int:
    """A power-of-two transform length of at least `minimum` that holds `count` samples."""
    required = max(1, int(minimum), int(count))
    return 1 << (required - 1).bit_length()


def peak_offset(left: float, centre: float, right: float) -> float:
    """Fractional-bin offset of a peak from its three neighbouring powers.

    Parabolic interpolation; a flat or rising neighbourhood (no concave
    maximum) returns zero rather than extrapolating outside the bin.
    """
    if centre < left or centre < right:
        return 0.0
    denominator = left - 2 * centre + right
    return 0.5 * (left - right) / denominator if denominator < 0 else 0.0


def bin_mhz(n: int, f0: float, f1: float) -> np.ndarray:
    """Centre frequency of each bin. Bin 0 starts at f0 and the last ends at f1."""
    if n <= 0 or not (f1 > f0):
        return np.zeros(max(int(n), 0))
    step = (f1 - f0) / n
    return f0 + (np.arange(n) + 0.5) * step


def source_peak(db, f0: float, f1: float) -> tuple[float, float] | None:
    """Centre MHz and level of the strongest finite bin, first on ties."""
    if db is None or not len(db) or not math.isfinite(f1 - f0) or f1 <= f0:
        return None
    index = int(np.argmax(db))
    if not math.isfinite(db[index]):
        # Only allocate a masked copy when a gap won the fast reduction.
        index = int(np.argmax(np.where(np.isfinite(db), db, -np.inf)))
        if not math.isfinite(db[index]):
            return None
    step = (f1 - f0) / len(db)
    return f0 + (index + 0.5) * step, float(db[index])


def noise_floor_db(db) -> float:
    finite = np.asarray(db, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return float("nan")
    return float(np.percentile(finite, FLOOR_PERCENTILE, overwrite_input=True))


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
        # Boolean indexing above owns a private array. Partition it in
        # place without reordering any acquired spectrum or retained row.
        p20 = float(np.percentile(finite, FLOOR_PERCENTILE, overwrite_input=True))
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
            lo_mhz=float(freqs[lo] - bin_w / 2.0),
            hi_mhz=float(freqs[hi] + bin_w / 2.0),
        ))
    peaks.sort(key=lambda p: -p.level_db)
    return peaks[:limit]


def _runs(mask: np.ndarray) -> tuple:
    """(starts, ends) of the True runs in a flat boolean array; ends are exclusive."""
    padded = np.r_[False, np.asarray(mask, dtype=bool), False]
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return edges[::2], edges[1::2]


def coarse_smooth_mhz(f0: float, f1: float) -> float:
    """The median width the coarse pass really uses: _median_smooth caps it at a fortieth of the span."""
    return min(WIDE_SMOOTH_MHZ, (f1 - f0) / 40.0) if f1 > f0 else WIDE_SMOOTH_MHZ


def wide_band(f0: float, f1: float) -> Optional[tuple]:
    """The WIDE_BANDS entry the span lies inside, if any."""
    return next((band for band in WIDE_BANDS if band[0] <= f0 and f1 <= band[1]), None)


def wide_peak_threshold(f0: float, f1: float) -> float:
    """Coarse-pass plateau width from which a block replaces its fragments."""
    band = wide_band(f0, f1)
    return band[2] if band else WIDE_PEAK_MHZ


def merge_wide_peaks(narrow: list, wide: list, f0: float, f1: float, *, db=None,
                     threshold_db: Optional[float] = None, gap_db: Optional[float] = None,
                     gap_bins: int = WIDE_GAP_BINS, limit: int = PEAK_LIMIT) -> list:
    """Combine a fine-smoothed pick with a coarse one for wide, rippled blocks.

    A short median keeps narrow carriers but lets noise dips split a flat
    OFDM block into fragments. Every coarse-pass peak at least
    wide_peak_threshold(f0, f1) wide replaces the fine-pass peaks whose
    centres lie inside it or within half the coarse median of its edges;
    the other fine-pass peaks are kept as they were. Given the raw
    spectrum and its detection threshold, a block only counts when no
    `gap_bins` raw bins in a row under its plateau fall `gap_db` below its
    level (or under the threshold): averaged noise dips are shallow and
    one or two bins wide, while the gaps between adjacent channels, or
    the quantisation floor around one strong tone, are deep and wider, so
    a cluster of carriers that the coarse median smears into one hump
    keeps its individual carriers. A modulated FM station is ragged inside
    its own band, so the wide bands allow deeper gaps, and a hump wider
    than the band's widest user is two of them and is not taken.
    """
    band = wide_band(f0, f1)
    if gap_db is None:
        gap_db = WIDE_BAND_GAP_DB if band else WIDE_GAP_DB
    widest = band[3] if band else None
    blocks = [p for p in wide if p.width_mhz >= wide_peak_threshold(f0, f1)
              and (widest is None or p.width_mhz <= widest)]
    if blocks and db is not None and threshold_db is not None and f1 > f0:
        work = np.asarray(db, dtype=float)
        n = len(work)
        contiguous = []
        for block in blocks:
            a, b = _peak_bins(n, f0, f1, block)
            inside = work[a:b]
            low = ~(np.isfinite(inside) & (inside >= max(block.level_db - gap_db, threshold_db)))
            starts, ends = _runs(low)
            longest = int((ends - starts).max()) if starts.size else 0
            if longest < gap_bins:
                contiguous.append(block)
        blocks = contiguous
    if not blocks:
        return list(narrow)[:limit]
    reach = coarse_smooth_mhz(f0, f1) / 2.0
    kept = [p for p in narrow
            if not any(abs(p.mhz - block.mhz) <= block.width_mhz / 2.0 + reach for block in blocks)]
    merged = kept + blocks
    merged.sort(key=lambda p: -p.level_db)
    return merged[:limit]


def _peak_bins(n: int, f0: float, f1: float, peak) -> tuple:
    """Bin index range [a, b) of the peak's measured extent.

    find_peaks records the extent edges; a peak built by hand is taken as
    its width centred on its frequency.
    """
    freqs = bin_mhz(n, f0, f1)
    lo, hi = getattr(peak, "lo_mhz", float("nan")), getattr(peak, "hi_mhz", float("nan"))
    if not (math.isfinite(lo) and math.isfinite(hi) and hi > lo):
        lo, hi = peak.mhz - peak.width_mhz / 2.0, peak.mhz + peak.width_mhz / 2.0
    a = int(np.searchsorted(freqs, lo, side="left"))
    b = int(np.searchsorted(freqs, hi, side="right"))
    a = max(0, min(a, n - 1))
    return a, max(a + 1, min(b, n))


def peak_shape(db, f0: float, f1: float, peak, floor_db: float, *,
               snr_db: float = SNR_DB, occupied_db: float = OCCUPIED_DB) -> Optional[Shape]:
    """Occupied width and crest of one peak from the raw (unsmoothed) bins.

    The extent walks outwards from the strongest bin inside the peak's
    plateau while bins stay above max(top - occupied_db, floor + snr_db).
    Missing bins and span edges stop it and mark the shape clipped.
    """
    work = np.asarray(db, dtype=float)
    n = len(work)
    if n < 5 or not (f1 > f0) or not np.isfinite(floor_db):
        return None
    a, b = _peak_bins(n, f0, f1, peak)
    seg = work[a:b]
    if not np.isfinite(seg).any():
        return None
    top = a + int(np.nanargmax(seg))
    level = float(work[top])
    cutoff = max(level - occupied_db, floor_db + snr_db)
    lo = hi = top
    clipped = False
    # A single bin under the cutoff inside a rippled block is noise, not
    # the edge of the signal; two in a row end the extent.
    while True:
        if lo == 0:
            clipped = True
            break
        value = work[lo - 1]
        if not np.isfinite(value):
            clipped = True
            break
        if value < cutoff and not (lo >= 2 and np.isfinite(work[lo - 2]) and work[lo - 2] >= cutoff):
            break
        lo -= 1
    while True:
        if hi == n - 1:
            clipped = True
            break
        value = work[hi + 1]
        if not np.isfinite(value):
            clipped = True
            break
        if value < cutoff and not (hi + 2 < n and np.isfinite(work[hi + 2]) and work[hi + 2] >= cutoff):
            break
        hi += 1
    extent = work[lo:hi + 1]
    linear = 10.0 ** (np.clip(extent, -300.0, 100.0) / 10.0)
    at = top - lo
    neighbours = [linear[i] for i in (at - 1, at + 1) if 0 <= i < linear.size]
    top_power = linear[at] + (max(neighbours) if neighbours else 0.0)
    rest = float(linear.sum() - top_power)
    if extent.size <= 2:
        # A lone carrier: judge it against the first bins outside its extent.
        outside = [work[i] for i in (lo - 1, hi + 1) if 0 <= i < n and np.isfinite(work[i])]
        rest = float(sum(10.0 ** (np.clip(value, -300.0, 100.0) / 10.0) for value in outside))
        crest = 10.0 * math.log10(top_power / rest) if rest > 0.0 else 0.0
    elif extent.size < CREST_MIN_BINS:
        # Two bins against one or three say more about the bin width than
        # about the signal: a three-bin flat block reads +3 dB.
        crest = float("nan")
    else:
        crest = 10.0 * math.log10(top_power / rest) if rest > 0.0 else 0.0
    bin_w = (f1 - f0) / n
    return Shape(level, float(extent.size * bin_w), float(crest), clipped)


class RowHistory:
    """Retained spectra prepared once per frame for every peak's activity.

    `rows` are spectra at the current bin layout with acquisition `times`;
    rows older than `window_s` or from the future are dropped. The finite
    copy and the max-hold row are shared by all the peaks of one frame.
    """

    def __init__(self, rows, times, now: float, window_s: float = ACTIVITY_WINDOW_S):
        work = np.asarray(rows, dtype=float)
        stamps = np.asarray(times, dtype=float)
        self.finite = None
        if (work.ndim != 2 or work.shape[0] == 0 or work.shape[0] != stamps.shape[0]
                or work.shape[1] < 5):
            return
        age = now - stamps
        keep = (age >= 0) & (age <= window_s)
        if not keep.any():
            return
        self.finite = np.where(np.isfinite(work[keep]), work[keep], -np.inf)
        self.held = self.finite.max(axis=0)
        self.seconds = float(age[keep].max())
        self.rows = int(self.finite.shape[0])


def peak_activity(rows, times, f0: float, f1: float, peak, floor_db: float, now: float, *,
                  snr_db: float = SNR_DB, window_s: float = ACTIVITY_WINDOW_S) -> Optional[Activity]:
    """Presence and hopping evidence for one peak over retained spectra.

    `rows` is a RowHistory, or spectra at the current bin layout with their
    acquisition `times` (then `now` and `window_s` select them). A row
    counts as present when the median bin of the peak's extent clears the
    threshold, so one noise bin in a wide, max-held footprint does not.
    Hops are counted only when the peak spans at least three bins, so
    single noisy bins cannot pose as other channels, and a position that
    is on the air in most rows is a neighbour, not a hop.
    """
    history = rows if isinstance(rows, RowHistory) else RowHistory(rows, times, now, window_s)
    if history.finite is None or not (f1 > f0) or not np.isfinite(floor_db):
        return None
    finite = history.finite
    n = finite.shape[1]
    a, b = _peak_bins(n, f0, f1, peak)
    thr = floor_db + snr_db
    present = np.median(finite[:, a:b], axis=1) >= thr
    hops = 0
    width_bins = b - a
    held = peak_shape(history.held, f0, f1, peak, floor_db, snr_db=snr_db)
    spread = held.occupied_mhz if held is not None and not held.clipped else 0.0
    if width_bins >= 3 and not present.all():
        padded = np.zeros((finite.shape[0], n + 2), dtype=bool)
        padded[:, 1:-1] = finite >= thr
        starts, ends = _runs(padded.ravel())
        lengths = ends - starts
        stride = n + 2
        centres = (starts % stride + ends % stride) / 2.0 - 1.0
        ok = ((lengths >= max(2, 0.5 * width_bins)) & (lengths <= 1.6 * width_bins)
              & (np.abs(centres - (a + b - 1) / 2.0) > width_bins))
        if ok.any():
            pairs = np.unique(np.stack([starts[ok] // stride, np.rint(centres[ok] / width_bins)], axis=1), axis=0)
            positions, counts = np.unique(pairs[:, 1], return_counts=True)
            steady = positions[counts >= HOP_STEADY * finite.shape[0]]
            in_quiet = np.unique(pairs[~present[pairs[:, 0].astype(int)], 1])
            hops = int(np.setdiff1d(in_quiet, steady).size)
    return Activity(float(present.mean()), history.seconds, history.rows, hops, float(spread))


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
        if centre + width / 2.0 < f0 or centre - width / 2.0 > f1:
            continue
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
    complete = finite.all()
    linear = 10.0 ** (np.clip(work, -300.0, 100.0) / 10.0)
    out = []
    for number, centre, width, a, b, minimum in slices:
        seg, powers = work[a:b], linear[a:b]
        if not complete:
            valid = finite[a:b]
            seg = seg[valid]
            # Missing bins are not measured bandwidth. A handful of surviving
            # bins cannot stand in for a whole channel, even inside a wide span.
            if seg.size < minimum:
                continue
            powers = powers[valid]
        lin = float(powers.sum() / seg.size)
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
    linear = 10.0 ** (np.clip(work, -300.0, 100.0) / 10.0)
    if finite.all() and len(work):
        # Several channels can cover exactly the same 10 MHz receiver
        # window. Reduce each distinct interval once, retaining the original
        # row weights and the channel order from the plan.
        busy = {}
        for _, _, _, a, b, _ in slices:
            if (a, b) not in busy:
                powers = 10.0 * np.log10(linear[:, a:b].sum(axis=1) / (b - a))
                busy[a, b] = int(np.count_nonzero(powers >= floor_db + SNR_DB))
        return [(int(number), busy[a, b], len(work)) for number, _, _, a, b, _ in slices]
    linear[~finite] = 0.0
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


def span_busy_counts(db, floor_db: float, snr_db: float = SNR_DB) -> list:
    """(busy bins, finite bins) for one spectrum, or one pair per row.

    Busy means a finite bin at or above the noise floor plus the usual SNR
    margin. The fraction of those bins over time is occupancy of the span,
    not a channel plan and not a dBm measurement.
    """
    work = np.asarray(db, dtype=float)
    if work.ndim == 1:
        work = work[None, :]
    elif work.ndim != 2 or not np.isfinite(floor_db):
        return []
    if not np.isfinite(floor_db):
        return []
    finite = np.isfinite(work)
    threshold = floor_db + snr_db
    busy = np.count_nonzero(finite & (work >= threshold), axis=1)
    total = np.count_nonzero(finite, axis=1)
    return [(int(one), int(count)) for one, count in zip(busy, total) if count]


class SpanOccupancy:
    """Fraction of bins at or above the floor across recent spectra of one span.

    Each acquisition key keeps its own history. A panorama hop does not erase
    another window, so a sweep can still fill the span that returns to the
    screen. A new gain, bandwidth, FFT size or average starts a new key and
    therefore a new fraction. ``update(None, ...)`` drops every window, as a
    receiver change does. Dropping unexpired entries marks that key incomplete
    until they age out, as channel occupancy does.
    """

    def __init__(self, window_s: float = OCC_WINDOW_S, max_entries: int = 8192):
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self.window_s = window_s
        self.max_entries = max_entries
        self._hist = {}
        self._busy = {}
        self._total = {}
        self._incomplete_until = {}

    def update(self, key, counts, now: float):
        """counts: (busy bins, finite bins) for each spectrum at time `now`."""
        if key is None:
            self._hist.clear()
            self._busy.clear()
            self._total.clear()
            self._incomplete_until.clear()
            return
        self._prune(now)
        hist = self._hist.setdefault(key, collections.deque())
        for busy, total in counts:
            busy, total = int(busy), int(total)
            if total <= 0:
                continue
            if len(hist) >= self.max_entries:
                dropped_at, dropped_busy, dropped_total = hist.popleft()
                self._busy[key] -= dropped_busy
                self._total[key] -= dropped_total
                self._incomplete_until[key] = dropped_at + self.window_s
            hist.append((now, busy, total))
            self._busy[key] = self._busy.get(key, 0) + busy
            self._total[key] = self._total.get(key, 0) + total

    def snapshot(self, key, now: float):
        """Spectra counted, bin-time fraction, and whether history was truncated."""
        self._prune(now)
        hist = None if key is None else self._hist.get(key)
        if not hist:
            return 0, None, False
        incomplete = key in self._incomplete_until
        total = self._total.get(key, 0)
        if incomplete or total <= 0:
            return len(hist), None, incomplete
        return len(hist), self._busy[key] / total, False

    def _prune(self, now: float):
        cutoff = now - self.window_s
        for key, until in list(self._incomplete_until.items()):
            if now > until:
                del self._incomplete_until[key]
        for key, hist in list(self._hist.items()):
            while hist and hist[0][0] < cutoff:
                _, busy, total = hist.popleft()
                self._busy[key] -= busy
                self._total[key] -= total
            if not hist:
                del self._hist[key]
                self._busy.pop(key, None)
                self._total.pop(key, None)
                self._incomplete_until.pop(key, None)


def fmt_mhz_col(mhz: float) -> str:
    text = "%.0f" % mhz if abs(mhz - round(mhz)) < 0.05 else "%.1f" % mhz
    return "%8s" % text


def fmt_width(mhz: float) -> str:
    text = "%.0f" % mhz if mhz >= 10 else "%.1f" % mhz
    return "%5s" % text
