# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Spectrum and waterfall in pixels or blocks, overlays, menu and status bars."""
from __future__ import annotations

import math
import textwrap
import time
from functools import lru_cache
from typing import Iterable, Optional, Sequence

import numpy as np

from . import graphics, logo, sixel, theme
from .screen import Screen


def frequency_entry(text: str, cursor: Optional[int] = None) -> str:
    """Show the insertion point without hiding a frequency digit."""
    cursor = len(text) if cursor is None else max(0, min(len(text), cursor))
    return text[:cursor] + "_" + text[cursor:]


def fmt_mhz(mhz: float, digits: int = 1) -> str:
    """Frequency for a readout. Whole megahertz stay whole; the axis is still MHz."""
    value = "%.*f" % (digits, mhz)
    return (value.rstrip("0").rstrip(".") if digits else value) + " MHz"


def fmt_delta(mhz: float) -> str:
    """A signed frequency difference: megahertz from 1 MHz, else kilohertz."""
    if abs(mhz) >= 1:
        return "%+g MHz" % round(mhz, 6)
    return "%+g kHz" % round(mhz * 1000, 3)


def axis_ticks(f0: float, f1: float, count: int):
    """Round frequencies inside [f0, f1] for an axis with about `count` labels.

    Returns (decimals, frequencies). The step is the 1-2-2.5-5 value nearest
    the span divided by count, so a 2.4 MS/s live view reads 99, 99.25, 99.5
    rather than its half-bin-shifted edges to six decimals."""
    span = f1 - f0
    if not (math.isfinite(span) and span > 0) or count < 1:
        return 0, []
    raw = span / count
    exponent = math.floor(math.log10(raw))
    base = 10.0 ** exponent
    mantissa = min((1, 2, 2.5, 5, 10), key=lambda m: abs(m * base - raw))
    if mantissa == 10:
        mantissa, exponent, base = 1, exponent + 1, base * 10
    step = mantissa * base
    decimals = max(0, -exponent) + (1 if mantissa == 2.5 else 0)
    first = math.ceil(f0 / step - 1e-9)
    last = math.floor(f1 / step + 1e-9)
    return decimals, [round(k * step, 9) for k in range(first, min(last, first + 64) + 1)]


def resample_max(values: np.ndarray, width: int) -> np.ndarray:
    """Reduce (or stretch) a 1-D array to `width` columns keeping the maximum of
    each column's span, so narrow peaks survive on a narrow screen."""
    n = len(values)
    if width <= 0 or n == 0:
        return np.full(max(width, 0), np.nan)
    # A view of the engine's spectrum must not become the waterfall's buffer.
    return _resample_rows(np.array(values, dtype=float, copy=True), width)


def _resample_rows(clean, width):
    """Max-hold the last axis of a private float buffer, sharing column edges across rows."""
    n = clean.shape[-1]
    clean[~np.isfinite(clean)] = np.nan
    if n == width:
        return clean
    edges = np.linspace(0, n, width + 1)
    starts = edges[:-1].astype(np.intp)
    # Reduce all spans at once. Repeated starts when stretching select one
    # sample, as required. A fractional boundary belongs to both adjacent
    # columns, so include that extra bin after the non-overlapping reduction.
    out = np.fmax.reduceat(clean, starts, axis=-1)
    overlap = edges[1:-1] > starts[1:]
    np.fmax(out[..., :-1], clean[..., starts[1:]], where=overlap, out=out[..., :-1])
    return out


def _pixel_runs(values, width):
    """Yield the same finite runs and bin centres for a trace and its history."""
    if not len(values):
        return
    levels = np.asarray(values, dtype=float)
    if len(levels) > width:
        # Assign bins by centre, without sharing a boundary bin between
        # two pixels. Non-finite input must never become a full-scale hit.
        starts = np.rint(np.arange(width) * len(levels) / width).astype(np.intp)
        levels = np.fmax.reduceat(np.where(np.isfinite(levels), levels, np.nan), starts)
    pitch = width / len(levels)

    # Split before grouping so a gap as narrow as one pixel stays clear.
    # Give a noisy trace three pixels per vertex. Each source bin contributes
    # to one maximum, so a peak on a group boundary does not get a flat top.
    edges = np.flatnonzero(np.diff(np.isfinite(levels), prepend=False, append=False))
    for start, stop in edges.reshape(-1, 2):
        left, right = round(start * pitch), round(stop * pitch)
        samples = levels[start:stop]
        count = min(len(samples), max(1, (right - left) // 3))
        if count < len(samples):
            starts = np.rint(np.arange(count) * len(samples) / count).astype(np.intp)
            samples = np.maximum.reduceat(samples, starts)
        xs = left + (np.arange(count) + .5) * (right - left) / count
        yield left, right, xs, samples


def _heat_inks(levels):
    """Map normalised levels to the Sixel palette. Zero is transparent."""
    return 1 + np.rint(levels * (len(theme.WATERFALL) - 1)).astype(np.uint8)


def heat_scale(height):
    """Vertical colour ramp shared by the trace fill and the waterfall key."""
    return _heat_inks(1 - np.arange(height)[:, None] / (height - 1))


def _pixel_trace(raster, values, lo_db, span, color, stroke, *, fill=False):
    """Stroke bin centres and fill up to the same interpolated edge."""
    height, width = raster.levels.shape
    if fill:
        rows = np.arange(height)[:, None]
        heat = heat_scale(height)
    segments = []
    for left, right, xs, samples in _pixel_runs(values, width):
        ys = .5 + (1 - np.clip((samples - lo_db) / span, 0, 1)) * (height - 1)
        if fill:
            edge = np.interp(np.arange(left, right) + .5, xs, ys)
            np.copyto(raster.levels[:, left:right], heat, where=rows + .5 >= edge)
        # Extend each run to the edges of its bins, including isolated samples.
        if right - left < stroke:
            # Even a rounded cap would spill into the neighbouring gap.
            raster.levels[int(ys[0]), left:right] = raster.palette.index(color) + 1
            continue
        points = [(left + stroke / 2, ys[0]), *zip(xs, ys), (right - stroke / 2, ys[-1])]
        segments.extend((*a, *b, color) for a, b in zip(points, points[1:]))
    raster.lines(segments, width=stroke)


def _pixel_spectrum(cell_px, w, h, values, peak, lo_db, span, cursor, reference, trigger_db,
                    frequency_ticks, db_ticks):
    """Compose the grid, held peaks, live trace and guides in a single image."""
    cw, ch = cell_px
    width, height = w * cw, h * ch
    palette = (*theme.WATERFALL, *graphics.shades((theme.TRACE, theme.PEAK)),
               theme.GRID, theme.YELLOW, theme.REFERENCE, theme.CURSOR)
    grid, trigger_ink, reference_ink, cursor_ink = range(len(palette) - 3, len(palette) + 1)
    raster = graphics.Raster(width, height, palette)

    def column(fraction):
        return max(0, min(int(fraction * width), width - 1))

    def row(db):
        return round((1 - (db - lo_db) / span) * (height - 1))

    if peak is not None:
        _pixel_trace(raster, peak, lo_db, span, theme.PEAK, 1.0)
    _pixel_trace(raster, values, lo_db, span, theme.TRACE, min(3, max(1.5, cw * .16)), fill=True)

    # Keep divisions at their actual frequencies and levels, even when
    # their text labels have to round to the nearest character. Leave
    # missing columns transparent and keep grid dots behind both traces.
    active = raster.levels.any(axis=0)
    dots = np.arange(width) % cw < max(1, cw // 4)
    for db in db_ticks:
        line = raster.levels[row(db)]
        line[(line == 0) & active & dots] = grid
    for fraction in frequency_ticks:
        col = column(fraction)
        if active[col]:
            line = raster.levels[ch // 4::max(1, ch // 2), col]
            line[line == 0] = grid

    # The guides use the same span as the bins, even when two frequencies
    # are less than one character apart. Paint the cursor last.
    if trigger_db is not None:
        raster.levels[row(trigger_db), np.arange(width) % cw < (cw + 1) // 2] = trigger_ink
    if reference is not None:
        raster.levels[::2, column(reference)] = reference_ink
    if cursor is not None:
        raster.levels[:, column(cursor)] = cursor_ink
    return raster


def _spectrum_bars(scr, x, y, w, h, values, peak, lo_db, span, level_row, cursor_x, reference_x, outline):
    """Cell fallback, keeping the maximum in each column just like the waterfall."""
    if peak is not None:
        for i, value in enumerate(resample_max(peak, w).tolist()):
            if math.isfinite(value):
                scr.cell(x + i, level_row(value), "▔", theme.PEAK)
    lut = theme.WATERFALL
    last = len(lut) - 1
    heat = [lut[int((k + 1) / h * last)] for k in range(h)]
    for i, value in enumerate(resample_max(values, w).tolist()):
        if not math.isfinite(value):
            continue
        level = min(1.0, max(0.0, (value - lo_db) / span))
        full, part = divmod(round(level * h * 8), 8)
        crest = lut[int(level * last)]
        for k in range(full):
            ink = heat[k] if k + 1 < full or part else crest
            scr.cell(x + i, y + h - 1 - k, "█", ink, theme.PANEL_BG)
        cap = outline and x + i not in (cursor_x, reference_x)
        if part:
            scr.cell(x + i, y + h - 1 - full, theme.EIGHTHS[part], theme.TRACE if cap else crest, theme.PANEL_BG)
        elif cap and full:
            scr.cell(x + i, y + h - full, "▔", theme.TRACE, crest)

    for column, glyph, ink in ((reference_x, "┊", theme.REFERENCE), (cursor_x, "┆", theme.CURSOR)):
        if column is not None and 0 <= column < scr.w:
            for row in range(max(0, y), min(scr.h, y + h)):
                ch, fg, bg, _ = scr.cells[row][column]
                if ch == "█":
                    ch, bg = "│", fg  # keep the heat beneath a thin cursor
                scr.cell(column, row, glyph if ch in " ·" else ch, ink, bg, True)


def draw_spectrum(scr: Screen, x: int, y: int, w: int, h: int, values: np.ndarray,
                  lo_db: float, hi_db: float, f0: float, f1: float,
                  peak: Optional[np.ndarray] = None, cursor_mhz: Optional[float] = None,
                  markers: Iterable = (), label_fg=None, marks: Iterable = (), frequency_digits: int = 0,
                  priority_markers: Iterable = (), reference_mhz: Optional[float] = None,
                  trigger_db: Optional[int] = None, *, history_height=0, outline=False):
    """Draw source bins in dB at the resolution supported by the terminal.

    Leave history_height rows for a waterfall above the two-row frequency
    axis. Markers (text, mhz, colour) sit above the trace. `marks` are
    detected-signal frequencies, drawn as diamonds on the axis. Priority
    markers reserve label space before channel-plan and survey flags. The
    delta reference, when inside the span, is a dotted line and an axis
    triangle; the cursor keeps the cell when both share a column."""
    axis_w = 6
    plot_x, plot_w = x + axis_w, w - axis_w
    plot_h = h - 2 - history_height
    if plot_w < 8 or plot_h < 3:
        return
    if label_fg is None:
        label_fg = theme.LABEL
    if not (math.isfinite(lo_db) and math.isfinite(hi_db) and hi_db > lo_db):
        lo_db, hi_db = -70.0, 0.0
    span = hi_db - lo_db
    scr.fill(plot_x, y, plot_w, plot_h, bg=theme.PANEL_BG)
    valid_span = math.isfinite(f0) and math.isfinite(f1) and f1 > f0
    decimals, ticks = axis_ticks(f0, f1, max(1, plot_w // 14))
    frequency_ticks = [(fx - f0) / (f1 - f0) for fx in ticks] if plot_h >= 6 else []
    scr.vline(x + axis_w - 1, y, plot_h, "│", theme.GRID)

    def level_row(value):
        level = min(1.0, max(0.0, (value - lo_db) / span))
        eighths = int(round(level * plot_h * 8))
        return y + plot_h - 1 - (eighths - 1) // 8 if eighths else y + plot_h - 1

    # At compact heights several 10 dB ticks can land on the same row.
    # Keep the highest in-range tick on each row.
    db_ticks = {}
    for db in range(math.floor(hi_db / 10) * 10, math.ceil(lo_db / 10) * 10 - 1, -10):
        row = level_row(db)
        if row not in db_ticks:
            db_ticks[row] = db
            scr.put(x, row, "%4d ┤" % db, theme.DIM, maxw=axis_w)
    if trigger_db is not None and lo_db <= trigger_db <= hi_db:
        row = level_row(trigger_db)
        scr.fill(x, row, axis_w, 1)
        scr.put(x, row, "%+4d ▶" % trigger_db, theme.YELLOW, bold=True)
    else:
        trigger_db = None

    def position(mhz):
        if valid_span and mhz is not None and math.isfinite(mhz) and f0 <= mhz <= f1:
            fraction = (mhz - f0) / (f1 - f0)
            return fraction, plot_x + round(fraction * (plot_w - 1))
        return None, None

    reference, reference_x = position(reference_mhz)
    cursor, cursor_x = position(cursor_mhz)

    # Reserve label space in priority order, then paint stems below the labels.
    nmark = 1 if plot_h < 8 else 2 if plot_h < 12 else 3
    occupied = [[] for _ in range(nmark)]
    flags = []
    crests = None
    for text, mhz, color in [*priority_markers, *sorted(markers, key=lambda m: m[1])]:
        if not (valid_span and math.isfinite(mhz) and f0 <= mhz <= f1):
            continue
        mx = plot_x + round((mhz - f0) / (f1 - f0) * (plot_w - 1))
        label = " %s " % text[:12]
        lx = max(plot_x, min(mx - len(label) // 2, plot_x + plot_w - len(label)))
        for r in range(nmark):
            end = lx + len(label)
            if all(end < a or lx > b for a, b in occupied[r]):
                # Keep the first row for identification. A second label
                # beneath it must not cut through a live or held peak.
                if r:
                    if crests is None:
                        crests = resample_max(values, plot_w)
                        if peak is not None:
                            crests = np.fmax(crests, resample_max(peak, plot_w))
                    if np.any(crests[lx - plot_x:end - plot_x] >= hi_db - (r + 1) * span / plot_h):
                        break
                flags.append((lx, y + r, label, color, mx))
                occupied[r].append((lx, end))
                break

    def draw_flags(raster=None):
        # Mask flags before encoding the raster, so a label crossing the
        # cursor does not force a second full image encode at flush time.
        hidden = []
        if raster is not None:
            cw, ch = scr.cell_px
            grid = raster.palette.index(theme.GRID) + 1
        for _, row, _, color, mx in flags:
            col, stem = mx - plot_x, row + 1 - y
            if raster is not None:
                pixels = raster.levels[stem * ch:(stem + 1) * ch, col * cw:(col + 1) * cw]
                if ((pixels != 0) & (pixels != grid)).any():
                    continue
                hidden.append((col, stem))
            elif 0 <= row + 1 < scr.h and 0 <= mx < scr.w and scr.cells[row + 1][mx][0] not in " ·":
                continue
            scr.cell(mx, row + 1, "╿", color)
        for lx, row, label, color, _ in flags:
            scr.put(lx, row, label, theme.BLACK, color, True, maxw=plot_x + plot_w - lx)
            if raster is not None:
                hidden.extend((lx - plot_x + i, row - y) for i in range(len(label)))
        return hidden

    native = False
    if outline and scr.sixel and scr.cell_px:
        raster = _pixel_spectrum(scr.cell_px, plot_w, plot_h, values, peak, lo_db, span,
                                 cursor, reference, trigger_db, frequency_ticks, db_ticks.values())
        hidden = draw_flags(raster)
        native = raster.draw(scr, plot_x, y, scr.cell_px, hidden)
        if not native:
            scr.fill(plot_x, y, plot_w, plot_h, bg=theme.PANEL_BG)
    if not native:
        for fraction in frequency_ticks:
            scr.vline(plot_x + round(fraction * (plot_w - 1)), y, plot_h, "·", theme.GRID)
        for row in db_ticks:
            scr.hline(plot_x, row, plot_w, "·", theme.GRID)
        if trigger_db is not None:
            scr.hline(plot_x, level_row(trigger_db), plot_w, "┄", theme.YELLOW)
        _spectrum_bars(scr, plot_x, y, plot_w, plot_h, values, peak, lo_db, span, level_row,
                       cursor_x, reference_x, outline)
        draw_flags()

    # frequency axis
    axis_y = y + h - 2
    scr.hline(plot_x, axis_y, plot_w, "─", theme.GRID)
    if valid_span:
        # Ticks sit on round frequencies and share the cursor's and markers'
        # nearest-column geometry. Compact plots drop colliding labels; the
        # exact span edges stay in the waterfall heading and cursor readout.
        occupied_labels = []
        for fx in ticks:
            cx = plot_x + round((fx - f0) / (f1 - f0) * (plot_w - 1))
            scr.cell(cx, axis_y, "┼", theme.GRID)
            digits = decimals
            lbl = fmt_mhz(fx, digits).removesuffix(" MHz")
            while len(lbl) > plot_w and digits:
                digits -= 1
                lbl = fmt_mhz(fx, digits).removesuffix(" MHz")
            if len(lbl) > plot_w:
                continue
            lx = max(plot_x, min(cx - len(lbl) // 2, plot_x + plot_w - len(lbl)))
            end = lx + len(lbl)
            if all(end < start or lx > stop for start, stop in occupied_labels):
                scr.put(lx, axis_y + 1, lbl, label_fg, maxw=plot_x + plot_w - lx)
                occupied_labels.append((lx, end))
    scr.put(x, axis_y + 1, "MHz", theme.DIM)
    # The operator's two markers take precedence over detected signals.
    signal_columns = set()
    if valid_span:
        for mhz in marks:
            if math.isfinite(mhz) and f0 <= mhz <= f1:
                mx = plot_x + round((mhz - f0) / (f1 - f0) * (plot_w - 1))
                signal_columns.add(mx)
                scr.cell(mx, axis_y, "◆", theme.ORANGE, None, True)
    if reference_x is not None:
        scr.cell(reference_x, axis_y, "△", theme.REFERENCE, None, True)
    if cursor_x is not None:
        cx = cursor_x
        # Try beside the cursor first. Near an edge the only space for
        # a full reading may be just beyond the reference triangle.
        end = plot_x + plot_w
        gaps = [(cx + 1, end), (plot_x, cx)]
        if reference_x is not None and reference_x > cx:
            gaps[0] = (cx + 1, reference_x)
            gaps.append((reference_x + 1, end))
        elif reference_x is not None and reference_x < cx:
            gaps[1] = (reference_x + 1, cx)
            gaps.append((plot_x, reference_x))
        room = max(right - left for left, right in gaps)
        digits = frequency_digits
        text = fmt_mhz(cursor_mhz, digits).removesuffix(" MHz")
        while len(text) > room and digits:
            digits -= 1
            text = fmt_mhz(cursor_mhz, digits).removesuffix(" MHz")
        # Prefer an unobstructed reading on either side. At an edge we
        # can also tuck it just beyond a nearby signal diamond.
        candidates = [left if left > cx else right - len(text)
                      for left, right in gaps if len(text) <= right - left]
        if candidates:
            if signal_columns:
                for left, right in gaps:
                    for col in sorted(signal_columns, reverse=right <= cx):
                        start = col + 1 if left > cx else col - len(text)
                        if left <= start and start + len(text) <= right:
                            candidates.append(start)
            start = min(candidates, key=lambda pos: sum(pos <= col < pos + len(text) for col in signal_columns))
            scr.put(start, axis_y, text, theme.BLACK, theme.CURSOR, True)
        scr.cell(cx, axis_y, "▲", theme.BLACK, theme.CURSOR, True)
    elif valid_span and cursor_mhz is not None and math.isfinite(cursor_mhz):
        # Off this span: mark the edge the cursor is past. The level at that
        # edge belongs to the edge, not to the cursor.
        if cursor_mhz < f0:
            scr.cell(plot_x, axis_y, "◀", theme.CURSOR, None, True)
        else:
            scr.cell(plot_x + plot_w - 1, axis_y, "▶", theme.CURSOR, None, True)


@lru_cache(maxsize=128)
def _waterfall_row(width, source):
    """Cache by projected width and immutable bin values, independent of ring wrap."""
    row = np.full(width, np.nan)
    centres = np.arange(width) + .5
    for left, right, xs, samples in _pixel_runs(np.frombuffer(source, dtype=float), width):
        if len(samples) == 1:
            row[left:right] = samples[0]
        else:
            row[left:right] = np.interp(centres[left:right], xs, samples)
            # A peak between pixel centres must still reach its full colour.
            row[xs.astype(np.intp)] = samples
    return row


class Waterfall:
    """Ring of timestamped source rows, resampled only for display."""

    def __init__(self, width: int, depth: int = 400):
        self.width = width
        self.depth = depth
        self.rows = np.full((depth, max(1, width)), np.nan)
        self.times = np.zeros(depth)
        self.head = 0
        self.count = 0

    def resize(self, width: int):
        if width != self.width:
            self.width = width
            self.rows = np.full((self.depth, max(1, width)), np.nan)
            self.head = 0
            self.count = 0

    def clear(self):
        self.rows[:] = np.nan
        self.head = 0
        self.count = 0

    def push(self, row: np.ndarray, timestamp: Optional[float] = None):
        if len(row) != self.width:
            row = resample_max(np.asarray(row, dtype=float), self.width)
        self.rows[self.head] = row
        self.times[self.head] = time.monotonic() if timestamp is None else timestamp
        self.head = (self.head + 1) % self.depth
        self.count = min(self.count + 1, self.depth)

    def row_at(self, age: int) -> Optional[np.ndarray]:
        if age < 0 or age >= self.count:
            return None
        return self.rows[(self.head - 1 - age) % self.depth]

    def age_at(self, row: int, now: Optional[float] = None) -> Optional[float]:
        """Elapsed seconds for a stored row; acquisition may pause between rows."""
        if row < 0 or row >= self.count:
            return None
        now = time.monotonic() if now is None else now
        return max(0.0, now - self.times[(self.head - 1 - row) % self.depth])

    def _newest(self, count: int) -> np.ndarray:
        """Ring indices of up to `count` stored rows, newest first."""
        return (self.head - 1 - np.arange(max(0, min(count, self.count)))) % self.depth

    def latest(self, count: int, column: Optional[int] = None) -> tuple:
        """Up to `count` newest rows, or one column of them, with their times, newest first."""
        index = self._newest(count)
        return (self.rows[index] if column is None else self.rows[index, column]), self.times[index]

    def recent(self, now: float, window_s: float) -> tuple:
        """Rows acquired within `window_s` before `now`, newest first, with their times."""
        index = self._newest(self.count)
        times = self.times[index]
        keep = (now - times >= 0) & (now - times <= window_s)
        return self.rows[index[keep]], times[keep]

    def _pixels(self, width, count, lo_db, span):
        """Interpolate along frequency only. Each stripe is a real acquisition."""
        # Clip before interpolation, just as the trace does. Advanced indexing
        # gives us a private copy and infinities must remain gaps when clipped.
        sources = self.rows[self._newest(count)]
        sources[~np.isfinite(sources)] = np.nan
        np.clip(sources, lo_db, lo_db + span, out=sources)
        rows = np.array([_waterfall_row(width, source.tobytes()) for source in sources])
        rows[np.isnan(rows)] = lo_db
        rows -= lo_db
        rows /= span
        return _heat_inks(rows)

    def draw(self, scr: Screen, x: int, y: int, w: int, h: int, lo_db: float, hi_db: float,
             columns: Optional[np.ndarray] = None):
        """Paint newest first and return the oldest sample index on each line.

        A row is resampled to the width, unless ``columns`` (length ``w``)
        names the stored column each screen column shows; -1 leaves a column
        at the floor colour. A view of channels uses it to show one band of
        the stored row and to give every channel the same whole cells.
        """
        if w <= 0 or h <= 0 or x >= scr.w or y >= scr.h or x + w <= 0 or y + h <= 0:
            return []
        lut = theme.WATERFALL
        n = len(lut) - 1
        if not (math.isfinite(lo_db) and math.isfinite(hi_db) and hi_db > lo_db):
            lo_db, hi_db = -70.0, 0.0
        span = hi_db - lo_db
        floor = lut[0]
        if columns is None and self.count and scr.sixel and scr.cell_px and scr.cell_px[1] >= 2:
            cw, ch = scr.cell_px
            # Two sweeps per Sixel band. Scrolling by two sweeps lets the
            # encoder reuse the intervening bands, even across cell edges.
            pitch = min(sixel.BAND // 2, ch // 2)
            samples = np.arange(min(h * ch, self.count * pitch)) // pitch
            inks = self._pixels(w * cw, samples[-1] + 1, lo_db, span)
            raster = graphics.Raster(w * cw, h * ch, lut)
            raster.levels[:len(samples)] = inks[samples]
            scr.fill(x, y, w, h, " ", floor, floor)
            if raster.draw(scr, x, y, scr.cell_px):
                return [int(samples[start:start + ch][-1]) for start in range(0, len(samples), ch)]

        # Half blocks keep two sweeps per line, including channel maps.
        first, stop = max(0, -y), min(h, scr.h - y)
        filled = max(first, min(stop, (self.count + 1) // 2))
        if filled < stop:
            scr.fill(x, y + filled, w, stop - filled, " ", floor, floor)
        if filled == first:
            return []

        # Advanced indexing copies only visible rows, newest first. It is
        # safe to clean and scale this batch without touching the ring.
        ages = np.arange(2 * first, min(2 * filled, self.count))
        ring = (self.head - 1 - ages) % self.depth
        if columns is None:
            rows = self.rows[ring]
        else:
            columns = np.asarray(columns, dtype=np.intp)
            shown = (columns >= 0) & (columns < self.width)
            rows = self.rows[ring[:, None], np.where(shown, columns, 0)]
            rows[:, ~shown] = np.nan
        rows = _resample_rows(rows, w)
        rows[np.isnan(rows)] = lo_db
        rows -= lo_db
        rows /= span
        np.clip(rows, 0, 1, out=rows)

        left, right = max(0, -x), min(w, scr.w - x)
        indices = (rows[:, left:right] * n).astype(int).tolist()
        if len(indices) % 2:
            indices.append([0] * (right - left))
        for line in range(filled - first):
            top, bottom = indices[line * 2:line * 2 + 2]
            row = scr.cells[y + first + line]
            row[x + left:x + right] = [("▀", lut[a], lut[b], False) for a, b in zip(top, bottom)]
        return [min(2 * line + 1, self.count - 1) for line in range(filled)]


def draw_receiver_frame(scr, title, state, activity="", highlight=False):
    """Keep mode, running activity and receiver state in separate fields."""
    scr.fill(0, 1, scr.w, 1, bg=theme.MENU_BG)
    scr.cell(0, 1, "▐", theme.MENU_HOT)
    scr.put(2, 1, title, theme.TITLE, bold=True)
    x = len(title) + 4
    right = scr.w - len(state) - 2
    if activity and x + len(activity) + 3 <= right:
        scr.cell(x, 1, "▶", theme.MENU_FG)
        scr.put(x + 2, 1, activity, theme.MENU_FG)
    if highlight:
        scr.put(right - 1, 1, " " + state + " ", theme.SELECT_FG, theme.SELECT_BG, True)
    else:
        scr.put(right, 1, state, theme.VALUE, bold=True)
    for column in (0, scr.w - 1):
        scr.vline(column, 2, scr.h - 5, "║", theme.BORDER)
    scr.hline(1, scr.h - 3, scr.w - 2, "═", theme.BORDER)
    scr.cell(0, scr.h - 3, "╚", theme.BORDER)
    scr.cell(scr.w - 1, scr.h - 3, "╝", theme.BORDER)


def draw_menu_bar(scr: Screen, y: int, items: Sequence[tuple], bg=None, fg=None, hot=None,
                  right: str = "", right_fg=None, tail_items: Sequence[tuple] = (), gap: int = 2,
                  active_key=None, right_options: Sequence = (), spare_options: Sequence = (),
                  active_keys=(), spare_items=(), targets=None):
    """Paint (hotkey, label) pairs and return the set of keys that fit.

    `right` keeps a readout on the spare end of a wide bar. Items stop before
    they would run into it. `tail_items` reserve room for essential shortcuts
    after the other items, so Help and Quit survive a compact terminal.
    `active_key` highlights the current workflow without adding columns.
    `right_options` are preferred lists of (text, colour) segments, tried in
    order before falling back to `right`. They preserve the active workflow
    whenever it fits beside the fallback readout. `spare_options` are longer
    readouts of the same kind for room that is going spare: the first one
    that leaves every item the bar shows without it where it is.
    Only then try `spare_items` before the tail. Record the painted column
    ranges in `targets` when the caller supports pointer navigation."""
    bg = theme.MENU_BG if bg is None else bg
    fg = theme.MENU_FG if fg is None else fg
    hot = theme.MENU_HOT if hot is None else hot
    scr.fill(0, y, scr.w, 1, " ", fg, bg)

    def item_width(item):
        key, label = item
        return len(key) + 1 + len(label)

    tail_width = sum(map(item_width, tail_items)) + gap * max(0, len(tail_items) - 1)
    essential_width = tail_width
    if items:
        essential_width += item_width(items[0]) + (gap if tail_items else 0)
    # A readout only uses spare room. Never hide Menu or the essential tail
    # shortcuts to reserve space for a readout that cannot fit beside them.
    if right and len(right) + essential_width + 3 > scr.w:
        right = ""
    protected_width = essential_width
    prefix_width = 0
    for index, item in enumerate(items):
        prefix_width += item_width(item) + (gap if index else 0)
        if item[0] == active_key:
            active_width = prefix_width + tail_width + (gap if tail_items else 0)
            if active_width + len(right) + 3 <= scr.w:
                protected_width = active_width
            break
    segments = [(right, right_fg or hot)] if right else []
    for option in right_options:
        if sum(len(text) for text, _ in option) + protected_width + 3 <= scr.w:
            segments = option
            break
    def placed(segments, extras=()):
        """The items that fit beside this readout, as (column, key, label)."""
        width = sum(len(text) for text, _ in segments)
        limit = scr.w - width - 2 if width else scr.w - 1
        body_limit = limit - tail_width - gap if tail_items else limit
        x, found = 1, []
        for group, end in ((items, body_limit), (extras, body_limit), (tail_items, limit)):
            for item in group:
                if x + item_width(item) > end:
                    break
                found.append((x, *item))
                x += item_width(item) + gap
        return found

    shown = placed(segments)
    for option in spare_options:
        if placed(option) == shown:
            segments = option
            break
    if spare_items:
        shown = placed(segments, spare_items)
    right_width = sum(len(text) for text, _ in segments)
    for x, key, label in shown:
        if targets is not None:
            targets[key] = range(x, x + len(key) + 1 + len(label))
        active = key == active_key or key in active_keys
        item_bg = theme.SELECT_BG if active else bg
        item_fg = theme.SELECT_FG if active else fg
        if active and gap >= 2:
            scr.cell(x - 1, y, " ", item_fg, item_bg)
            scr.cell(x + len(key) + 1 + len(label), y, " ", item_fg, item_bg)
        scr.put(x, y, key, item_fg if active else hot, item_bg, True)
        scr.put(x + len(key), y, " " + label, item_fg, item_bg, active)
    x = scr.w - right_width - 1
    for text, colour in segments:
        scr.put(x, y, text, colour, bg, True, maxw=len(text))
        x += len(text)
    return {key for _, key, _ in shown}


def draw_status_bar(scr: Screen, y: int, left: str, right: str = "", bg=None, fg=None):
    """One status line. Fields of `right` are separated by ' │ '; trailing fields
    are dropped until the line fits, and the device name keeps the left side."""
    bg = theme.STATUS_BG if bg is None else bg
    fg = theme.STATUS_FG if fg is None else fg
    scr.fill(0, y, scr.w, 1, " ", fg, bg)
    right_fit = right
    while right_fit and len(left) + len(right_fit) + 4 > scr.w:
        cut = right_fit.rfind(" │ ")
        if cut <= 0:
            right_fit = ""
            break
        right_fit = right_fit[:cut]
    room = scr.w - 2 - (len(right_fit) + 1 if right_fit else 0)
    while len(left) > room and " │ " in left:
        left = left[:left.rfind(" │ ")]   # a whole field, not half of one
    scr.put(1, y, left, fg, bg, True, maxw=max(0, room))
    if right_fit:
        scr.put(max(1, scr.w - 1 - len(right_fit)), y, right_fit, fg, bg, False, maxw=scr.w - 2)


def line_segments(ln):
    """A line is a string, a (text, colour) pair, or a list of those pairs."""
    if isinstance(ln, list):
        return [(str(t), fg) for t, fg in ln]
    if isinstance(ln, tuple):
        return [(str(ln[0]), ln[1])]
    return [(str(ln), theme.OVERLAY_FG)]


class Overlay:
    """A centred DOS dialog with a drop shadow. Content is a list of lines or
    (text, fg) tuples; an optional selectable list with a highlighted row."""

    def __init__(self, title: str, lines: Sequence, width: Optional[int] = None, height: Optional[int] = None,
                 footer: str = "Esc close", selectable: bool = False, select_min: int = 0, follow_end: bool = False,
                 shadow: bool = True):
        self.title = title
        self.lines = list(lines)
        self.width = width
        self.height = height
        self.footer = footer
        self.selectable = selectable
        self.select_min = select_min
        self.selected = select_min
        self.scroll = 0
        self.follow_end = follow_end
        self.shadow = shadow
        self.user_scrolled = False
        self._visible_rows = 1
        self._row_targets = []
        self._painted_cells = None
        self._frame = None          # where the last draw put the box: x, y, width, height

    @property
    def pinned_rows(self):
        return 1 if self.selectable and self.select_min == 1 and self.lines else 0

    def invalidate_pointer(self):
        """A hidden or resized panel must be painted before it accepts clicks."""
        self._row_targets = []
        self._painted_cells = None

    def select_at(self, col, row, scr: Screen):
        """Select the row the operator saw; never tune or recalculate its index."""
        if not self.selectable or self._painted_cells is not scr.cells:
            return
        for x, y, width, index in self._row_targets:
            if row == y and x <= col < x + width and self.select_min <= index < len(self.lines):
                self.selected = index
                return index

    def page_rows(self, scr: Screen) -> int:
        """Visible content rows at the current size, even before the next draw."""
        h = self.height or min(scr.h - 4, len(self.lines) + 4)
        return max(5, min(h, scr.h - 2)) - 4

    def draw(self, scr: Screen, *, format_item=None, navigation_hint=None):
        """Fixed-width lists need only format the items on the current page."""
        self.invalidate_pointer()

        def segments(index):
            line = self.lines[index]
            if format_item and self.selectable and index >= self.select_min:
                line = format_item(line)
            return line_segments(line)

        pinned = self.pinned_rows
        rows = self.page_rows(scr)
        total = len(self.lines) - pinned
        max_scroll = max(0, total - rows)
        w = self.width
        if not w:
            longest = max((sum(len(t) for t, _ in segments(i)) for i in range(len(self.lines))), default=20)
            w = min(scr.w - 6, max(len(self.title) + 6, longest + 4, len(self.footer) + 6,
                                   32 if max_scroll or self.selectable else 0))
            # Panel hints can use all but the frame and two cells per side.
            # Borrow from the gutters before cutting the last shortcut.
            w = max(w, len(self.footer) + 4)
        w = max(20, min(w, scr.w - 4))
        self._visible_rows = rows
        h = rows + 4
        x = (scr.w - w) // 2
        y = (scr.h - h) // 2
        self._frame = (x, y, w, h)
        scr.clear_gutters(x, y, w, h)
        scr.box(x, y, w, h, theme.OVERLAY_BORDER, theme.OVERLAY_BG, theme.DOUBLE, self.title, theme.OVERLAY_TITLE, shadow=self.shadow)
        if self.selectable:
            if self.selected - pinned < self.scroll:
                self.scroll = self.selected - pinned
            elif self.selected - pinned >= self.scroll + rows:
                self.scroll = self.selected - pinned - rows + 1
        elif self.follow_end and not self.user_scrolled:
            self.scroll = max_scroll
        self.scroll = max(0, min(self.scroll, max_scroll))
        if self.follow_end and not pinned:
            follow_hint = "Scroll paused · End to follow" if self.user_scrolled else "Following latest"
            scr.put(x + 2, y + 1, follow_hint,
                    theme.WARN if self.user_scrolled else theme.LIME,
                    theme.OVERLAY_BG, maxw=w - 4)
        visible = [(y + 1, 0)] if pinned else []
        visible += [(y + 2 + i, self.scroll + pinned + i)
                    for i in range(min(rows, total - self.scroll))]
        for line_y, idx in visible:
            segs = segments(idx)
            if self.selectable and idx == self.selected:
                text = "".join(t for t, _ in segs)
                scr.fill(x + 1, line_y, w - 2, 1, " ", theme.SELECT_FG, theme.SELECT_BG)
                scr.put(x + 1, line_y, ">", theme.SELECT_FG, theme.SELECT_BG, True)
                scr.put(x + 2, line_y, text, theme.SELECT_FG, theme.SELECT_BG, True, maxw=w - 4)
            else:
                cx = x + 2
                for part, fg in segs:
                    scr.put(cx, line_y, part, theme.OVERLAY_TITLE if pinned and idx == 0 else fg,
                            theme.OVERLAY_BG, bold=bool(pinned and idx == 0), maxw=x + w - 2 - cx)
                    cx += len(part)
            if self.selectable and idx >= self.select_min:
                self._row_targets.append((x + 1, line_y, w - 2, idx))
        if max_scroll:
            pos = int((self.scroll / max_scroll) * (rows - 1))
            for i in range(rows):
                scr.cell(x + w - 1, y + 2 + i, "█" if i == pos else "░", theme.OVERLAY_BORDER, theme.OVERLAY_BG)
        if max_scroll or self.selectable or navigation_hint:
            position = ("Row %d/%d" % (self.selected - self.select_min + 1, len(self.lines) - self.select_min)
                        if self.selectable else "Rows %d-%d/%d" % (self.scroll + 1, min(total, self.scroll + rows), total))
            hint = navigation_hint or ("↑↓ PgUp/PgDn" if max_scroll else "↑↓ / click")
            progress = position + "  " + hint
            if len(progress) > w - 4:
                progress = position.removeprefix("Rows ").removeprefix("Row ") + "  " + hint
            if len(progress) > w - 4:
                progress = position
            scr.put(x + 2, y + h - 2, progress, theme.MENU_FG, theme.OVERLAY_BG, maxw=w - 4)
        foot = " %s " % self.footer
        fx = max(x + 1, x + w - 1 - len(foot) - 1)
        scr.put(fx, y + h - 1, foot, theme.OVERLAY_TITLE, theme.OVERLAY_BG, maxw=x + w - 1 - fx)
        self._painted_cells = scr.cells

    def move(self, delta: int):
        if self.selectable and self.lines:
            self.selected = max(self.select_min, min(len(self.lines) - 1, self.selected + delta))

    def scroll_by(self, delta: int, page_rows: Optional[int] = None):
        self.user_scrolled = True
        rows = self._visible_rows if page_rows is None else max(1, page_rows)
        max_scroll = max(0, len(self.lines) - rows)
        # Clamp each input event, not just draw(): an overshoot followed by
        # Up in the same frame must still move one row away from the end.
        current = max(0, min(self.scroll, max_scroll))
        self.scroll = max(0, min(current + delta, max_scroll))


def draw_video_image(scr: Screen, x: int, y: int, w: int, h: int, pixels: np.ndarray, stretch: bool = False):
    """Fit a 4:3 grayscale picture using two square pixels per terminal cell.

    The decoder's rows are a field-height raster. Display aspect follows the
    analog picture, not its deliberately small horizontal sample count.
    ``stretch`` fills the area instead: rows that are sampled lines in
    arrival order have no picture geometry to preserve.
    """
    if w <= 0 or h <= 0 or pixels.ndim != 2 or not pixels.size:
        return
    if stretch:
        cols, rows = w, h * 2
    else:
        cols = max(1, min(w, int(h * 2 * 4 / 3)))
        rows = max(2, min(h * 2, int(cols * 3 / 4)))
        rows -= rows % 2
        x += (w - cols) // 2
        y += (h - rows // 2) // 2
    # Area means keep thin received lines visible when reducing a field to
    # terminal height, instead of selecting one arbitrary source row.
    ye = np.linspace(0, pixels.shape[0], rows + 1).astype(int)
    xe = np.linspace(0, pixels.shape[1], cols + 1).astype(int)
    vertical = np.array([pixels[a:max(a + 1, b)].mean(axis=0)
                         for a, b in zip(ye[:-1], ye[1:])])
    raster = np.array([vertical[:, a:max(a + 1, b)].mean(axis=1)
                       for a, b in zip(xe[:-1], xe[1:])]).T
    raster = np.clip(raster, 0, 255).astype(np.uint8)
    for row in range(rows // 2):
        for col in range(cols):
            top, bottom = int(raster[row * 2, col]), int(raster[row * 2 + 1, col])
            scr.cell(x + col, y + row, "▀", (top,) * 3, (bottom,) * 3)


def pack_clauses(text: str, width: int, sep: str = " | ") -> list:
    """Lines of whole clauses. Only a clause longer than a line is word-wrapped."""
    width = max(1, width)
    lines, current = [], ""
    for clause in text.split(sep):
        trial = current + sep + clause if current else clause
        if current and len(trial) > width:
            lines.append(current)
            current = clause
        else:
            current = trial
    lines.append(current)
    return [part for line in lines for part in (textwrap.wrap(line, width) or [""])]


def fit_hints(hints, width: int, gap: str = "  ") -> str:
    """Join key hints in order, dropping the least important until they fit."""
    hints = list(hints)
    while len(hints) > 1 and len(gap.join(text for text, _ in hints)) > width:
        hints.remove(max(hints, key=lambda hint: hint[1]))
    return gap.join(text for text, _ in hints)


class VideoOverlay(Overlay):
    """Live analog-video preview with receiver and decoder evidence alongside."""

    def __init__(self):
        super().__init__("ANALOG VTX", [])
        self.view = {}

    def draw(self, scr: Screen):
        from .video import MIN_SYNC_ROWS, STALE_SECONDS

        v = self.view
        now = time.monotonic()
        snap = v.get("snapshot")
        connected, paused = v.get("connected", False), v.get("paused", False)
        stale = v.get("stale_s", STALE_SECONDS)
        sync_name = v.get("sync_name", "H+V sync")
        receiving = connected and not paused and snap is not None and now - snap.updated_at < stale
        sync_rows = snap.sync_rows if receiving else 0
        # C5 lock expires when its eighth freshest measured sync row ages
        # out, even if a lone newer sync arrived before the stream went quiet.
        # Snapshot receivers use the age window without a per-row deadline.
        fresh = (snap is not None and snap.locked and now - snap.last_sync_at < stale
                 and (not snap.sync_expires_at or now < snap.sync_expires_at))
        live = connected and not paused and fresh
        picture = snap.image if live else None
        status = v.get("status") or "waiting for video sync"
        if not connected:
            status = "DISCONNECTED - waiting for radio"
        elif paused:
            status = "PAUSED - Space resumes video"
        elif live:
            status = "ANALOG VIDEO DETECTED - %s %s" % (snap.standard, sync_name)
        elif v.get("scanning"):
            progress = "%d/%d " % (v.get("scan_position", 0), v["scan_total"]) if v.get("scan_total") else ""
            status = "SCANNING %s- waiting for %s" % (progress, sync_name)
        elif snap is not None and snap.locked:
            status = "NO RECENT VIDEO SYNC"
        if connected and not paused and not live and v.get("error"):
            status = v["error"]
        w, h = min(scr.w - 4, 116), scr.h - 4
        if w < 20 or h < 8:
            return
        x, y = (scr.w - w) // 2, (scr.h - h) // 2
        if live and w < 80:
            status = "DETECTED %s / %s" % (snap.standard, sync_name)
        title = "ANALOG VTX - DEMO / SYNTHETIC" if v.get("demo") else "ANALOG VTX"
        scr.clear_gutters(x, y, w, h)
        scr.box(x, y, w, h, theme.OVERLAY_BORDER, theme.OVERLAY_BG, theme.DOUBLE,
                title, theme.OVERLAY_TITLE, shadow=True)

        def line(col, row, text, width, color=theme.OVERLAY_FG):
            scr.put(col, row, text, color, theme.OVERLAY_BG, maxw=width)

        mhz = v.get("mhz", 0.0)
        label = v.get("channel") or "custom frequency"
        line(x + 2, y + 1, "%s  %s" % (fmt_mhz(mhz), label), w - 4, theme.VALUE)
        line(x + 2, y + 2, status, w - 4, theme.LIME if live else theme.WARN)
        dwell = "dwell %.1fs (d)" % v.get("dwell_s", 0.8)
        acquisition = v.get("acquisition") or "sync rows %d/%d / %s" % (sync_rows, MIN_SYNC_ROWS, dwell)
        level, snr, measured = v.get("level"), v.get("snr"), v.get("measured_at", 0.0)
        if level is None or snr is None or not measured:
            rf = "RF snapshot: --"
        else:
            rf = "RF snapshot: %+.1f dB / est SNR %.1f dB" % (level, snr)
        age = "age %.1fs" % max(0.0, now - measured) if measured else ""
        gain = v.get("gain")
        telemetry = [
            "DECODER TELEMETRY",
            "Rows received: %.0f%%" % (100 * snap.coverage if live else 0),
            # Line delivery is real whenever blocks arrive, so it is shown
            # during a probe before the picture reaches full sync; coverage
            # and the preview stay blank until there is a locked picture.
            "Lines/s: %.0f" % (snap.lines_per_s if receiving else 0),
            "Preview field pairs/s: %.1f" % (snap.frames_per_s if live else 0),
            "Stream gaps: %d" % (snap.seq_drops if snap else 0),
            "Input lost samples: %d" % (snap.input_gaps if snap else 0),
            "Tip / blank: %s kHz" % ("%+d / %+d" % (snap.tip_khz, snap.blank_khz) if live else "-- / --"),
            "", rf, age,
            "Gain %s / BW wide / 20 MS/s" % ("--" if gain is None else gain),
            "LO %s / dump source" % fmt_mhz(v.get("lo", mhz)),
        ]
        if v.get("scanning") and v.get("scan_best"):
            telemetry += ["", v["scan_best"]]
        if v.get("telemetry"):
            telemetry = [rf if text == "{rf}" else age if text == "{age}" else text for text in v["telemetry"]]
        # Beside the telemetry the picture takes its width from the height. A
        # short terminal leaves it too narrow for "NO VIDEO"; the stacked
        # layout, whose picture spans the panel, serves that size.
        beside_w = min((w - 6) // 2, int((h - 6) * 8 / 3))
        if w >= 80 and beside_w >= len("NO VIDEO"):
            line(x + 2, y + 3, acquisition, w - 4)
            image_w = beside_w
            image_h = h - 6
            image_x, image_y = x + 2, y + 4
            text_x = image_x + image_w + 3
            text_w = x + w - 2 - text_x
            for i, text in enumerate(telemetry[:h - 5]):
                line(text_x, y + 4 + i, text, text_w,
                     theme.OVERLAY_TITLE if i == 0 else theme.OVERLAY_FG)
            footer = fit_hints(v.get("footer_hints", ()), w - 6)
        else:
            summary = v.get("compact") or "rows %.0f%% / sync %d / %.1fs (d)" % (
                100 * snap.coverage if live else 0, sync_rows, v.get("dwell_s", 0.8))
            line(x + 2, y + 3, summary, w - 4)
            image_x, image_y, image_w, image_h = x + 2, y + 4, w - 4, h - 7
            compact_rf = "RF snapshot: --" if level is None else "RF snap %+.0fdB SNR%.0f %.1fs old" % (
                level, snr or 0.0, max(0.0, now - measured))
            line(x + 2, y + h - 2, compact_rf, w - 4)
            footer = fit_hints(v.get("footer_hints", ()), w - 6, "  " if w >= 60 else " ")
        if v.get("tune_entry") is not None:
            entry = "Tune %s MHz" % frequency_entry(v["tune_entry"], v.get("tune_cursor"))
            # The entry itself always shows; its key reminders use spare room.
            prompt = next((text for text in (entry + " / Enter OK / Esc cancel", entry + " / Enter / Esc")
                           if len(text) <= w - 4), entry)
            line(x + 2, y + 3, prompt.ljust(w - 4), w - 4, theme.VALUE)
            if v.get("tune_error"):
                errors = textwrap.wrap(v["tune_error"], w - 4)[:2]
                for index, error in enumerate(errors):
                    line(x + 2, y + 3 - len(errors) + index, error.ljust(w - 4), w - 4, theme.WARN)
        elif v.get("notice"):
            line(x + 2, y + 3, v["notice"].ljust(w - 4), w - 4, theme.WARN)
        scr.fill(image_x, image_y, image_w, image_h, " ", theme.DIM, theme.BLACK)
        if picture is not None:
            draw_video_image(scr, image_x, image_y, image_w, image_h, picture, bool(v.get("stretch")))
        elif image_h > 0:
            message = "PAUSED" if paused else "NO VIDEO"
            scr.put(image_x + max(0, (image_w - len(message)) // 2), image_y + image_h // 2,
                    message, theme.DIM, theme.BLACK, maxw=image_w)
        line(x + 2, y + h - 1, " " + footer + " ", w - 4, theme.OVERLAY_TITLE)


MARK_ROWS = 11                      # the mark's height in a panel of text
SPLASH_MARK_ROWS = (8, 14)          # the least and the most rows the start screen gives it
_MARK_TEXT = (36, 44)               # the narrowest and widest text column beside the mark


def contour_inks(now: float) -> tuple:
    """A four-second loop driven by the existing display clock."""
    colours = (theme.CYAN, theme.BLUE, theme.PURPLE, theme.MAGENTA, theme.PINK,
               theme.ORANGE, theme.YELLOW, theme.LIME, theme.CYAN)
    if theme.current == "grayscale":
        colours = (theme.WHITE, theme.BLUE, theme.WHITE)
    steps = 2 * logo.CONTOURS
    wheel = theme.gradient([(i / (len(colours) - 1), colour)
                            for i, colour in enumerate(colours)], steps + 1)
    shift = int(now * steps / 4)
    return tuple(wheel[(i - shift) % steps] for i in range(0, steps, 2))


def mark_cells(rows: int, cols: int, hog, inks=()) -> list:
    """The mark in sextant cells: each row a list of (text, colour) runs."""
    glyphs = logo.cells(rows, cols)
    if not inks:
        return [[(text, hog)] for text in glyphs]
    colours = (hog, *inks)
    lines = []
    for text, indices in zip(glyphs, logo.contours(rows, cols)):
        runs = []
        for ch, index in zip(text, indices):
            colour = colours[index] if ch != " " else hog
            if runs and runs[-1][1] == colour:
                runs[-1] = (runs[-1][0] + ch, colour)
            else:
                runs.append((ch, colour))
        lines.append(runs)
    return lines


@lru_cache(maxsize=4)
def _mark_levels(rows, cols, cell_px, animated):
    """Keep the geometry and edge coverage fixed as the palette turns."""
    cw, ch = cell_px
    height = rows * ch // sixel.BAND * sixel.BAND
    width = min(cols * cw, round(height * logo.aspect()))
    levels = np.zeros((height, cols * cw), dtype=np.uint8)
    left = (cols * cw - width) // 2
    mark = logo.raster(height, width)
    if animated:
        mark += (mark != 0) * logo.contours(height, width) * logo.SHADES
    levels[:, left:left + width] = mark
    return levels


@lru_cache(maxsize=4)
def _mark_picture(rows, cols, cell_px, ground, hog, inks=()) -> str:
    """Sixel data for the mark, centred on whole sixel bands."""
    levels = _mark_levels(rows, cols, cell_px, bool(inks))
    palette = [shade for colour in (hog, *inks) for shade in logo.palette(ground, colour)]
    return sixel.encode(levels, palette)


def draw_mark(scr: Screen, x: int, y: int, rows: int, fg=None, bg=None, inks=()) -> int:
    """The mark from cell (x, y), `rows` high; returns the columns it takes.

    A terminal with sixel graphics shows the picture's own pixels, and
    any other its sextant cells. The hog takes `fg` (the text colour);
    `bg` is the ground it stands on.
    """
    cols = logo.columns(rows, scr.cell_px)
    hog = theme.TEXT if fg is None else fg
    ground = theme.BG if bg is None else bg
    if scr.sixel and scr.cell_px and rows * scr.cell_px[1] >= sixel.BAND:
        scr.fill(x, y, cols, rows, " ", hog, ground)
        if scr.image(x, y, cols, rows, _mark_picture(rows, cols, tuple(scr.cell_px), ground, hog, inks)):
            return cols
    for row, runs in enumerate(mark_cells(rows, cols, hog, inks)):
        at = x
        for text, colour in runs:
            scr.put(at, y + row, text, colour, ground)
            at += len(text)
    return cols


class MarkLines(list):
    """Overlay lines from ``mark_lines``. `mark` says where the mark stands in them:
    its first line, its first column, its rows and its columns; None without one."""
    mark = None
    inks = ()


def mark_lines(lines: Sequence, room: int, gap: int = 2, cell_px=None, page: Optional[int] = None, inks=()) -> MarkLines:
    """Overlay lines with the hog mark: beside the text where `room` columns hold both.

    The text is wrapped to its column, `gap` columns from the mark; the gap
    narrows to one column where that keeps the text its least width. A
    panel too narrow for a column of text beside the mark has the mark
    above it, and one narrower than the mark, or with a `page` of fewer
    rows than the mark is high, has the text alone. Optional contour inks
    travel with the lines. `cell_px` is the terminal's cell size, which
    sets the mark's width.
    """
    def wrapped(width):
        result = []
        for line in lines:
            text, colour = line if isinstance(line, tuple) else (line, theme.OVERLAY_FG)
            # A continuation keeps the indent of the line it belongs to.
            indent = " " * (len(text) - len(text.lstrip(" ")))
            result.extend((part, colour) for part in
                          (textwrap.wrap(text, width, subsequent_indent=indent) or [""]))
        return result

    cols = logo.columns(MARK_ROWS, cell_px)
    gap = max(1, min(gap, room - cols - _MARK_TEXT[0]))
    column = min(_MARK_TEXT[1], room - cols - gap)
    result = MarkLines()
    result.inks = inks
    if column < _MARK_TEXT[0] or (page is not None and page < MARK_ROWS):
        text = wrapped(max(1, room))
        if room < cols or (page is not None and page < MARK_ROWS):
            result.extend(text)
            return result
        left = (room - cols) // 2
        result.extend([(" " * left, theme.OVERLAY_FG), *runs] for runs in mark_cells(MARK_ROWS, cols, theme.OVERLAY_FG, inks))
        result.extend([""] + text)
        result.mark = (0, left, MARK_ROWS, cols)
        return result
    text = wrapped(column)
    mark = mark_cells(MARK_ROWS, cols, theme.OVERLAY_FG, inks)
    # Centre the shorter of the two on the taller.
    rows = max(len(mark), len(text))
    mark_top, text_top = (rows - len(mark)) // 2, (rows - len(text)) // 2
    for row in range(rows):
        art = mark[row - mark_top] if 0 <= row - mark_top < len(mark) else [(" " * cols, theme.OVERLAY_FG)]
        words, colour = text[row - text_top] if 0 <= row - text_top < len(text) else ("", theme.OVERLAY_FG)
        result.append([*art, (" " * gap + words, colour)])
    result.mark = (mark_top, 0, MARK_ROWS, cols)
    return result


class MarkOverlay(Overlay):
    """An overlay for ``mark_lines``: a terminal with sixel graphics gets the mark as a picture.

    The lines hold the mark in sextant cells. Where the whole mark is on
    the page, the picture takes their place; a mark scrolled half out of
    the page stays in cells, which can be cut at a row.
    """

    def draw(self, scr: Screen):
        super().draw(scr)
        place = getattr(self.lines, "mark", None)
        if place is None or not (scr.sixel and scr.cell_px):
            return
        first, left, rows, cols = place
        x, y, w, _ = self._frame
        top = first - self.scroll
        if 0 <= top and top + rows <= self._visible_rows and left + cols <= w - 4:
            draw_mark(scr, x + 2 + left, y + 2 + top, rows, theme.OVERLAY_FG, theme.OVERLAY_BG, self.lines.inks)


def draw_logo(scr: Screen, y: int, small: bool = False):
    rows = theme.LOGO_SMALL if small or scr.w < len(theme.LOGO[0]) + 2 else theme.LOGO
    if max(map(len, rows)) > scr.w - 2:
        # Keep the name legible below the width of the block lettering.
        name = "▁▂▅▇▃▂▁  SPECTRUMHOG  ▁▂▃▇▅▂▁"
        scr.put((scr.w - len(name)) // 2, y + 2, name, theme.TITLE, theme.BG, True)
        return
    lut = theme.TRACE_LUT
    # Centre the block, not each row: rows of unequal length would otherwise
    # shift against each other by a cell on every other terminal width.
    left = (scr.w - max(len(row) for row in rows)) // 2
    for i, row in enumerate(rows):
        c = lut[int((0.55 + 0.45 * i / max(1, len(rows) - 1)) * (len(lut) - 1))]
        scr.put(left, y + i, row, c, theme.BG, True)
