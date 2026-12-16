# SPDX-License-Identifier: GPL-3.0-or-later
"""Spectrum readouts, frozen LIVE traces and isometric history."""
from __future__ import annotations

import math
import time

import numpy as np

from . import graphics, measure, theme
from .widgets import Waterfall, axis_ticks, fmt_delta, fmt_mhz, heat_scale, resample_max

_SUBCOLS, _SUBROWS = 2, 3
_HISTORY_ROWS = 64
_AGE_RESERVE = 5        # columns kept for the receding time axis labels
_AGE_LABEL_MIN_W = 59   # narrower plots keep every column for the traces
_FADE = 0.58            # how far a ridge dims at the back of the history


def draw_peak(scr, data, f0, f1, measurement, unit, width):
    """Report the strongest finite source bin, independently of hold and zoom."""
    y = scr.h - 3
    scr.fill(0, y, width, 1, bg=theme.MENU_BG)
    scr.put(1, y, "PEAK", theme.MENU_HOT, bold=True)
    peak = measure.source_peak(data, f0, f1)
    if peak is None:
        scr.put(7, y, "—", theme.MENU_FG)
        return
    mhz, level = peak
    step = (f1 - f0) / len(data)
    fields = [("%.6f MHz" % mhz, True), ("%+.2f %s" % (level, unit), True)]
    if measurement is not None and math.isfinite(measurement.floor_db):
        fields.append(("FLOOR %+.1f %s" % (measurement.floor_db, unit), False))
    fields.append(("BIN %.4g kHz" % (step * 1000), False))
    if measurement is not None and math.isfinite(measurement.floor_db):
        fields.append(("%+.1f dB ABOVE FLOOR" % (level - measurement.floor_db), False))
    x = 7
    for text, primary in fields:
        if x + len(text) >= width:
            break
        if x > 7:
            scr.cell(x - 2, y, "│", theme.BORDER)
        scr.put(x, y, text, theme.VALUE if primary else theme.MENU_FG, bold=primary)
        x += len(text) + 3


def draw_scale(scr, x, y, height, *, pixels=True):
    """Keep the text key until there is history to draw in pixels."""
    scr.put(x + 1, y, "HI", theme.LABEL)
    scr.put(x + 1, y + height - 1, "LO", theme.LABEL)
    if pixels and scr.sixel and scr.cell_px:
        cw, ch = scr.cell_px
        raster = graphics.Raster(cw, ch * height, theme.WATERFALL)
        raster.levels[:] = heat_scale(ch * height)
        if raster.draw(scr, x, y, scr.cell_px):
            return
    last = len(theme.WATERFALL) - 1
    for row in range(height):
        top, bottom = (theme.WATERFALL[round(last * (1 - i / (2 * height - 1)))]
                       for i in (row * 2, row * 2 + 1))
        scr.cell(x, y + row, "▀", top, bottom)


class TraceReview:
    """Browse unscaled traces without writing to the receiver or its waterfall."""

    def __init__(self, frames):
        self.frames = frames  # oldest to newest, frozen together under the engine lock
        self.index = len(frames) - 1
        self.history = None
        self.peaks = [frame.peak() for frame in frames]

    @property
    def selected(self):
        return self.frames[self.index]

    def select(self, index):
        index = max(0, min(len(self.frames) - 1, index))
        if self.index == index:
            return
        self.index = index
        self.history = None
        if index < len(self.frames) - 1:
            # Later signals, including the trigger itself, must not appear
            # behind an earlier trace. Going back to latest restores the
            # regular, slower max-held waterfall intact.
            self.history = Waterfall(len(self.selected.db), depth=index + 1)
            for frame in self.frames[:index + 1]:
                self.history.push(frame.db, frame.measurement.acquired_at)

    def caption(self, trigger_db):
        position = "%d/%d" % (self.index + 1, len(self.frames))
        if self.history is None:
            state = "PAUSED" if trigger_db is None else "TRIGGERED %+d dB" % trigger_db
            return "%s  %s" % (state, position)
        delta = self.frames[-1].measurement.acquired_at - self.selected.measurement.acquired_at
        elapsed = "%.0fms" % (delta * 1000) if delta < 1 else age_text(delta)
        return "%s %s  -%s" % ("PAUSED" if trigger_db is None else "PRE-HIT", position, elapsed)

    def draw(self, scr, start=0):
        """One clickable cell per trace beside the peak readout, oldest first."""
        y = scr.h - 3
        levels = [peak[1] for peak in self.peaks if peak is not None]
        high, low = max(levels, default=0), min(levels, default=0)
        width = len(self.peaks)
        label = " PEAKS " if scr.w - start >= width + 8 else " "
        left = start + (scr.w - start - width - len(label) - 1) // 2
        scr.fill(start, y, scr.w - start, 1, bg=theme.MENU_BG)
        scr.put(left, y, label, theme.MENU_FG, bold=True)
        left += len(label)
        for i, peak in enumerate(self.peaks):
            if i == self.index:
                scr.cell(left + i, y, "◆", theme.SELECT_FG, theme.SELECT_BG, True)
            elif peak is None:
                scr.cell(left + i, y, "·", theme.DIM, theme.BG)
            else:
                step = round(7 * (peak[1] - low) / max(1.0, high - low))
                scr.cell(left + i, y, "▁▂▃▄▅▆▇█"[step], theme.CYAN, theme.BG)
        return scr.cells, left, y


class _Pixels:
    def __init__(self, width, height, cell_px=None):
        self.width, self.height = width, height
        self.rows = None if cell_px else [[None] * width for _ in range(height)]
        self._fallback = []
        self.priority = set()   # annotation pixels that keep their cell's ink
        self.cell_px = cell_px
        self.raster = None
        if cell_px:
            self.sx, self.sy = cell_px[0] / _SUBCOLS, cell_px[1] / _SUBROWS
            self.stroke = max(1.5, cell_px[0] * .15)
            # 29 inks at eight coverage steps leave space for the front
            # trace's 16 fill bands in an indexed (255-colour) image.
            strokes = graphics.shades((*theme.TRACE_LUT, theme.TRACE, theme.PEAK,
                                       theme.GRID, theme.CURSOR, theme.REFERENCE), steps=8)
            palette = strokes + tuple(theme.WATERFALL[round(i * (len(theme.WATERFALL) - 1) / 15)]
                                      for i in range(16))
            self.fill_start = len(strokes) + 1
            self.raster = graphics.Raster(width // _SUBCOLS * cell_px[0],
                                          height // _SUBROWS * cell_px[1], palette)

    def _native(self, x, y):
        return (x + .5) * self.sx, (y + .5) * self.sy

    def dot(self, x, y, color, priority=False):
        if self.raster is not None:
            self.raster.dot(*self._native(x, y), color, width=self.stroke)
            self._fallback.append((_Pixels.dot, (x, y, color, priority)))
            return
        self._dot(x, y, color, priority)

    def _dot(self, x, y, color, priority=False):
        x, y = round(x), round(y)
        if 0 <= x < self.width and 0 <= y < self.height:
            self.rows[y][x] = color
            if priority:
                self.priority.add((x, y))
            elif self.priority:
                self.priority.discard((x, y))

    def line(self, x0, y0, x1, y1, color, priority=False):
        """Draw a segment; `priority` ink wins its glyph cell over brighter traces."""
        if self.raster is not None:
            self.raster.line(*self._native(x0, y0), *self._native(x1, y1), color, width=self.stroke)
            self._fallback.append((_Pixels.line, (x0, y0, x1, y1, color, priority)))
            return
        self._line(x0, y0, x1, y1, color, priority)

    def _line(self, x0, y0, x1, y1, color, priority=False):
        steps = max(1, math.ceil(max(abs(x1 - x0), abs(y1 - y0))))
        for step in range(steps + 1):
            fraction = step / steps
            self._dot(x0 + (x1 - x0) * fraction, y0 + (y1 - y0) * fraction, color, priority)

    def trace(self, points, colors, priority=False, baseline=None, fill_height=None):
        # A hole breaks the stroke. The first point after a hole paints
        # a dot, including when it is the only sample in a ridge.
        segments = []
        previous = None
        for point, color in zip(points, colors):
            if point is not None:
                segments.append((*(previous or point), *point, color))
            previous = point
        self._segments(segments, priority, baseline, fill_height)

    def _segments(self, segments, priority, baseline, fill_height):
        if not segments:
            return
        if self.raster is not None:
            self._fallback.append((_Pixels._segments, (segments, priority, baseline, fill_height)))
            native = [(*self._native(x0, y0), *self._native(x1, y1), color)
                      for x0, y0, x1, y1, color in segments]
            if baseline is not None:
                self._clear_ridge(native, baseline, fill_height)
            self.raster.lines(native, width=self.stroke)
            return
        if baseline is not None:
            fill = None
            if fill_height:
                last = len(theme.WATERFALL) - 1
                fill = [theme.WATERFALL[round(min(1, (baseline - row) / fill_height) * last)]
                        for row in range(baseline + 1)]
            for x0, y0, x1, y1, _ in segments:
                self.clear_under(x0, y0, x1, y1, baseline, fill)
        for segment in segments:
            self._line(*segment, priority)

    def _clear_ridge(self, segments, baseline, fill_height=None):
        """Occlude older rows, filling only under the front ridge."""
        levels = self.raster.levels
        ax, ay, bx, by = np.asarray([s[:4] for s in segments]).T
        # A lone sample conceals one full sample width. Connected segments
        # cover the pixel centres between their two endpoints.
        dots = ax == bx
        ax[dots] -= self.sx / 2
        bx[dots] += self.sx / 2
        left = np.maximum(0, np.ceil(ax - .5).astype(int))
        right = np.minimum(levels.shape[1], np.floor(bx - .5).astype(int) + 1)
        widths = np.maximum(0, right - left)
        owner = np.repeat(np.arange(len(widths)), widths)
        columns = np.arange(len(owner)) + np.repeat(left - (widths.cumsum() - widths), widths)
        fraction = (columns + .5 - ax[owner]) / (bx - ax)[owner]
        tops = np.floor(ay[owner] + fraction * (by - ay)[owner] - .5).astype(int) + 1
        bottom = min(len(levels), math.ceil(self._native(0, baseline)[1]) + 1)
        if bottom <= 0:
            return
        # Shared columns are cleared down from the higher of the two edges.
        edge = np.full(levels.shape[1], bottom)
        np.minimum.at(edge, columns, tops)
        rows = np.arange(bottom)[:, None]
        fill = 0
        if fill_height:
            fraction = (self._native(0, baseline)[1] - rows - .5) / (fill_height * self.sy)
            fill = self.fill_start + np.rint(np.clip(fraction, 0, 1) * 15).astype(np.uint8)
        np.copyto(levels[:bottom], fill, where=rows >= edge)

    def clear_under(self, x0, y0, x1, y1, baseline, fill=None):
        """Hide older ridges beneath this segment, preserving missing bins."""
        if self.raster is not None:
            self._fallback.append((_Pixels.clear_under, (x0, y0, x1, y1, baseline)))
            self._clear_ridge([(*self._native(x0, y0), *self._native(x1, y1))], baseline)
            return
        for xx in range(max(0, round(x0)), min(self.width, round(x1) + 1)):
            fraction = (xx - x0) / (x1 - x0) if x1 != x0 else 0
            top = round(y0 + fraction * (y1 - y0)) + 1
            for yy in range(max(0, top), min(self.height, round(baseline) + 1)):
                self.rows[yy][xx] = None if fill is None else fill[yy]
                self.priority.discard((xx, yy))

    def draw(self, scr, x, y, hidden=()):
        hidden = set(hidden)
        if self.raster is not None:
            for top in range(0, self.height, _SUBROWS):
                for left in range(0, self.width, _SUBCOLS):
                    col, row = left // _SUBCOLS, top // _SUBROWS
                    if (col, row) not in hidden:
                        scr.cell(x + col, y + row, " ", theme.BG, theme.BG, False)
            if self.raster.draw(scr, x, y, self.cell_px, hidden):
                return
            # A sixel touching the scrolling row is refused. Only then
            # spend the time to rasterise the same geometry into glyphs.
            fallback = _Pixels(self.width, self.height)
            for draw, args in self._fallback:
                draw(fallback, *args)
            return fallback.draw(scr, x, y, hidden)
        # Convert the coarse pixels to glyphs only when they will be shown.
        for top in range(0, self.height, _SUBROWS):
            for left in range(0, self.width, _SUBCOLS):
                col, row = left // _SUBCOLS, top // _SUBROWS
                if (col, row) in hidden:
                    continue
                mask, ink, annotated = 0, theme.BG, False
                for yy in range(top, min(top + _SUBROWS, self.height)):
                    for xx in range(left, min(left + _SUBCOLS, self.width)):
                        color = self.rows[yy][xx]
                        if color is not None:
                            mask |= 1 << ((yy % _SUBROWS) * _SUBCOLS + xx % _SUBCOLS)
                            # The brightest ink names the cell, except that an
                            # annotation such as the cursor stays visible.
                            first = (xx, yy) in self.priority
                            if (first, sum(color)) > (annotated, sum(ink)):
                                ink, annotated = color, first
                scr.cell(x + col, y + row, graphics.sextant(mask), ink, theme.BG, False)


def age_text(seconds):
    """Compact elapsed time for the depth axis and readouts: 4.8s, 12s, 1.7m, 21m, 2.5h.

    Each unit keeps one decimal below ten, so rounding never overstates an
    age by more than a few percent: a row 100 s old reads 1.7m, not 2m.
    """
    seconds = max(0.0, float(seconds))
    for unit, scale in (("s", 1), ("m", 60), ("h", 3600)):
        value = seconds / scale
        if value < 9.95:
            return "%.1f%s" % (value, unit)
        if value < 99.5 or unit == "h":
            return "%.0f%s" % (value, unit)


def source_bin(length, fraction):
    """Index of the source bin at a span fraction, as the cursor readout uses it."""
    return min(length - 1, int(fraction * length))


def cursor_history(history, fraction, now=None, rows=_HISTORY_ROWS):
    """Strongest finite level at a span fraction over the displayed history.

    Returns (level_db, age_s), or None without a finite observation. The
    same source bin feeds the view's cursor slice, so the readout names a
    drawn level rather than a neighbouring column maximum.
    """
    count = min(history.count, rows)
    if count <= 0 or not (math.isfinite(fraction) and 0 <= fraction <= 1):
        return None
    column, _ = history.latest(count, source_bin(history.rows.shape[1], fraction))
    finite = np.isfinite(column)
    if not finite.any():
        return None
    best = int(np.argmax(np.where(finite, column, -np.inf)))
    return float(column[best]), history.age_at(best, now)


def heading(width, mode, data, f0, f1, cursor, digits, *, peak=None, reference=None, history=None, now=None):
    """Fit whole cursor readings beside the waterfall or isometric title."""
    isometric = history is not None
    title = " ISOMETRIC | %s | V flat " % mode if isometric else " WATERFALL "
    if data is None or not len(data) or not (math.isfinite(f1 - f0) and f1 > f0):
        return title, ""

    frequency = fmt_mhz(cursor, max(1, digits))
    level = "outside"
    hold = delta = compact = past = ""
    if f0 <= cursor <= f1:
        # A screen column can include a stronger neighbour. Read both
        # markers from the source bins even when they share that column.
        fraction = (cursor - f0) / (f1 - f0)
        i = source_bin(len(data), fraction)
        level = "—"
        if math.isfinite(data[i]):
            level = "%+.0f dB" % data[i]
            if peak is not None and i < len(peak) and math.isfinite(peak[i]):
                hold = "  pk %+.0f" % peak[i]
            if reference is not None and f0 <= reference <= f1:
                j = source_bin(len(data), (reference - f0) / (f1 - f0))
                if math.isfinite(data[j]):
                    offset = fmt_delta(cursor - reference)
                    # Round once to a signed integer so a slight drop
                    # within the displayed resolution never reads "-0 dB".
                    change = round(float(data[i]) - float(data[j]))
                    delta = "  Δ %s %+d dB" % (offset, change)
                    # Preserve fractional kHz even beside three-digit levels.
                    compact = "%+.0fdB Δ%s %+ddB" % (data[i], offset.replace(" ", ""), change)
        if isometric:
            held = cursor_history(history, fraction, now)
            if held is not None:
                past = "  history max %+.0f dB %s ago" % (held[0], age_text(held[1]))

    # The frequency already appears on the main bar. Preserve the level
    # and an active delta before repeating it or showing optional maxima.
    reading = frequency + " " + level
    full = reading + hold + delta
    if isometric:
        titles = (title, " ISOMETRIC | %s " % mode, " ISOMETRIC ") if delta else (title,)
    else:
        titles = (" WATERFALL  %g-%g MHz " % (f0, f1), title)
    if past and len(title) + len(full) + len(past) + 2 <= width:
        return title, full + past
    for text in (full, reading + delta, level + delta, compact, reading, level):
        if not text:
            continue
        for label in titles:
            # Each label already ends with a space. Keep the final cell free.
            if len(label) + len(text) + 1 <= width:
                return label, text
    return title, ""


def _levels(values, lo_db, span):
    """Plot-height fractions for dB values, clipped to the range; NaN stays NaN."""
    return np.clip((np.asarray(values, dtype=float) - lo_db) / span, 0, 1)


def _fade(distance):
    """Brightness of a ridge or annotation at a fraction of the history depth."""
    return 1 - distance * _FADE


def _trace(pixels, values, left, baseline, width, lift, lo_db, span, *, fade=1.0,
           color=None, occlude=True, fill=False):
    values = resample_max(np.asarray(values, dtype=float), width)
    # The remaining work is scalar geometry; Python floats avoid dispatching
    # NumPy scalar operations for every segment and every covered pixel.
    levels = _levels(values, lo_db, span).tolist()
    points = [(left + index, baseline - level * lift) if math.isfinite(level) else None
              for index, level in enumerate(levels)]
    inks = (color,) if color else theme.TRACE_LUT
    shades = [tuple(round(channel * fade) for channel in ink) for ink in inks]
    colors = [shades[round(level * (len(shades) - 1))] if math.isfinite(level) else None
              for level in levels]
    pixels.trace(points, colors, baseline=baseline if occlude else None, fill_height=lift if fill else None)


def draw_isometric(scr, x, y, w, h, values, history, lo_db, hi_db, f0, f1, *,
                   cursor_mhz=None, peak=None, markers=(), marks=(), frequency_digits=0, now=None,
                   reference_mhz=None):
    """Draw a live front trace and recent max-held acquisition rows behind it.

    History depth is row order, not a uniform time scale: each depth line of
    the receding time axis is labelled with its own row's age, and the
    caption reports the newest and oldest. The cursor drops a line to its
    level on the front plane and slices back through the ridges at its
    source bin. Missing bins break traces. Drawing never appends, resizes or
    otherwise changes the supplied history or spectra. Return the front
    frequency-axis mouse target; historical traces are shifted in frequency
    on screen and must not use that target.
    """
    if w < 24 or h < 6:
        return None
    now = time.monotonic() if now is None else now
    if not (math.isfinite(lo_db) and math.isfinite(hi_db) and hi_db > lo_db):
        lo_db, hi_db = -70.0, 0.0
    span = hi_db - lo_db
    values = np.asarray(values, dtype=float)
    hidden = set()

    def label(left, top, text, color=theme.DIM, bold=False):
        if 0 <= top < h and left < w:
            # Clip to this rectangle as well as the terminal boundaries.
            if left < 0:
                text, left = text[-left:], 0
            scr.put(x + left, y + top, text, color, theme.BG, bold, maxw=w - left)
            hidden.update((col, top - 1) for col in range(left, min(w, left + len(text))))

    shift = min(22, max(3, w // 6))
    front = 6
    valid_span = math.isfinite(f0) and math.isfinite(f1) and f1 > f0
    # The time-axis margin grows one column at a time, so widening the
    # terminal never narrows the traces; labels appear once an age and a gap
    # fit. Like the frequency axis, the time axis needs a valid span: an age
    # label without the front edge's "now" would be an axis with no origin.
    reserve = min(_AGE_RESERVE, max(0, w - (_AGE_LABEL_MIN_W - _AGE_RESERVE)))
    labelled = reserve == _AGE_RESERVE and valid_span
    columns = w - front - shift - 1 - reserve
    axis_y = y + h - 2
    graph_height = (h - 3) * _SUBROWS
    cell_px = getattr(scr, "cell_px", None) if getattr(scr, "sixel", False) else None
    pixels = _Pixels(w * _SUBCOLS, graph_height, cell_px)
    baseline = graph_height - 1
    depth = max(3, round(graph_height * 0.45))
    lift = max(2, baseline - depth - 1)
    left, right = front * 2, (front + columns - 1) * 2
    fraction = None
    if valid_span and cursor_mhz is not None and math.isfinite(cursor_mhz) and f0 <= cursor_mhz <= f1:
        fraction = (cursor_mhz - f0) / (f1 - f0)

    # The ground plane gives the unshifted front edge and the receding time axis.
    for step in (0, 0.25, 0.5, 0.75, 1):
        gx = left + (right - left) * step
        pixels.line(gx, baseline, gx + shift * 2, baseline - depth, theme.GRID)

    count = min(history.count, _HISTORY_ROWS)
    # Keep ridge density tied to terminal rows, including on pixel terminals.
    # Max-hold contiguous acquisition groups: selecting individual rows loses
    # short bursts between ridges. Each group recedes to its oldest row's depth.
    layers = min(count, max(2, min(20, int((h - 3) * .6))))
    edges = np.linspace(0, count, layers + 1).astype(int) if layers else []
    # Depth lines lie on drawn ridges: about two terminal rows apart, each
    # nominal fraction of the history takes the ridge group nearest to it, so
    # a line's age label names the oldest row of the ridge on that line.
    # Without history the ground plane keeps unlabelled lines at the fractions.
    ticks = max(1, min(4, depth // (2 * _SUBROWS)))
    depth_lines = []
    for step in range(1, ticks + 1):
        nominal = step / ticks
        if count:
            stop = int(min(edges[1:], key=lambda edge: abs(edge / count - nominal)))
            line = (stop / count, stop - 1)
        else:
            line = (nominal, None)
        if line not in depth_lines:
            depth_lines.append(line)
    age_labels = []
    label_rows = set()
    for distance, age_row in reversed(depth_lines):
        top = 1 + round(baseline - depth * distance) // _SUBROWS
        if labelled and age_row is not None and top not in label_rows:
            label_rows.add(top)
            age_labels.append((distance, top, age_text(history.age_at(age_row, now)),
                               front + columns + 1 + round(shift * distance)))
    for distance, _ in depth_lines:
        pixels.line(left + shift * 2 * distance, baseline - depth * distance,
                    right + shift * 2 * distance, baseline - depth * distance, theme.GRID)
    slice_levels = []
    for start, stop in reversed(list(zip(edges[:-1], edges[1:]))):
        rows = [history.row_at(age) for age in range(int(start), int(stop))]
        rows = [row for row in rows if row is not None]
        if not rows:
            continue
        samples = np.asarray(rows, dtype=float)
        row = np.fmax.reduce(np.where(np.isfinite(samples), samples, np.nan), axis=0)
        distance = int(stop) / count
        _trace(pixels, row, left + shift * 2 * distance,
               baseline - depth * distance, (columns - 1) * 2 + 1, lift,
               lo_db, span, fade=_fade(distance))
        if fraction is not None and len(row):
            slice_levels.append((distance, float(row[source_bin(len(row), fraction)])))
    _trace(pixels, values, left, baseline, (columns - 1) * 2 + 1, lift, lo_db, span,
           color=theme.TRACE, fill=True)
    if peak is not None:
        _trace(pixels, peak, left, baseline, (columns - 1) * 2 + 1, lift, lo_db, span,
               color=theme.PEAK, occlude=False)
    for distance, _, _, column in age_labels:
        # Nearer ridges hide most of a depth line; a stub from the plot's
        # right edge to the label keeps a tick beside each age. It follows
        # the ridges so the ridge on its line does not occlude its start.
        line_y = baseline - depth * distance
        pixels.line(right + shift * 2 * distance, line_y, column * _SUBCOLS - 1, line_y, theme.GRID)
    reference = None
    if (valid_span and reference_mhz is not None and math.isfinite(reference_mhz)
            and f0 <= reference_mhz <= f1 and len(values)):
        # The delta reference stands on the front plane only; its level is
        # read from the live trace, like the cursor's front level.
        reference = (reference_mhz - f0) / (f1 - f0)
        reference_x = left + round(reference * (columns - 1)) * 2
        level = float(values[source_bin(len(values), reference)])
        if math.isfinite(level):
            pixels.line(reference_x, baseline, reference_x,
                        baseline - float(_levels(level, lo_db, span)) * lift, theme.REFERENCE, priority=True)
    if fraction is not None:
        # The cursor drops to its level on the front plane, then slices back
        # through the ridges at its source bin: the same bin as the readout,
        # not the column maximum the ridges display. Missing bins break it.
        cursor_x = left + round(fraction * (columns - 1)) * 2
        front_level = float(values[source_bin(len(values), fraction)]) if len(values) else math.nan
        points, colors = [], []
        for distance, level in [(0.0, front_level), *reversed(slice_levels)]:
            points.append((cursor_x + shift * 2 * distance,
                           baseline - depth * distance - float(_levels(level, lo_db, span)) * lift)
                          if math.isfinite(level) else None)
            colors.append(tuple(round(channel * _fade(distance)) for channel in theme.CURSOR))
        if points[0] is not None:
            pixels.line(cursor_x, baseline, cursor_x, points[0][1], theme.CURSOR, priority=True)
        pixels.trace(points, colors, priority=True)
    pixels.line(left - 2, baseline, left - 2, baseline - lift, theme.GRID)
    for step in (0, 0.5, 1):
        level_y = baseline - lift * step
        pixels.line(left - 3, level_y, left - 1, level_y, theme.GRID)

    def db_label(value):
        text = "%4.0f" % value
        return text if len(text) <= 4 else "  --"

    label(0, 0, "dB", theme.LABEL)
    hi_row, lo_row = 1 + (baseline - lift) // _SUBROWS, h - 3
    label(0, hi_row, db_label(hi_db))
    label(0, lo_row, db_label(lo_db))
    mid_row = 1 + round(baseline - lift * 0.5) // _SUBROWS
    if hi_row < mid_row < lo_row:
        label(0, mid_row, db_label((lo_db + hi_db) / 2))
    if count:
        newest = history.age_at(0, now)
        oldest = history.age_at(count - 1, now)
        caption = "history %.1f-%.1fs ago" % (newest, oldest)
    else:
        caption = "history: waiting"
    if w >= 70:
        caption += " / older rows recede"
    label(front, 0, caption, theme.CYAN)
    for _, top, text, column in age_labels:
        label(column, top, text, theme.DIM)

    # The two-row front axis is the sole mouse target. Frequency endpoints and
    # cursor use identical geometry, including exact endpoints on narrow plots.
    label(0, h - 1, "MHz", theme.DIM)
    scr.hline(x + front, axis_y, columns, "─", theme.GRID)
    if labelled:
        # The axis line runs on into the margin as the front edge's tick.
        scr.cell(x + front + columns, axis_y, "─", theme.GRID)
        label(front + columns + 1, h - 2, "now", theme.DIM)
    if valid_span:
        decimals, ticks = axis_ticks(f0, f1, 3 if columns >= 40 else 2)
        previous_end = -1
        for frequency in ticks:
            offset = round((frequency - f0) / (f1 - f0) * (columns - 1))
            text = fmt_mhz(frequency, decimals).removesuffix(" MHz")
            pos = max(front, min(front + offset - len(text) // 2, front + columns - len(text)))
            scr.cell(x + front + offset, axis_y, "┼", theme.GRID)
            if pos > previous_end and len(text) <= columns:
                label(pos, h - 1, text, theme.LABEL)
                previous_end = pos + len(text)

    if valid_span:
        occupied = []
        if cursor_mhz is not None and math.isfinite(cursor_mhz):
            offset = round(min(1.0, max(0.0, (cursor_mhz - f0) / (f1 - f0))) * (columns - 1))
            cursor = "▲" if f0 <= cursor_mhz <= f1 else "◀" if cursor_mhz < f0 else "▶"
            label(front + offset, h - 2, cursor, theme.CURSOR, True)
            occupied.append((front + offset, front + offset + 1))
        if reference is not None:
            pos = front + round(reference * (columns - 1))
            # Single-cell markers can sit side by side. Only a shared
            # column gives the cursor priority over the reference.
            if not occupied or pos != occupied[0][0]:
                label(pos, h - 2, "△", theme.REFERENCE, True)
                occupied.append((pos, pos + 1))
        for text, frequency, color in markers:
            if not (math.isfinite(frequency) and f0 <= frequency <= f1):
                continue
            text = str(text)[:min(12, columns)]
            if not text:
                continue
            offset = round((frequency - f0) / (f1 - f0) * (columns - 1))
            pos = max(front, min(front + offset - len(text) // 2, front + columns - len(text)))
            end = pos + len(text)
            if all(end < start or pos > stop for start, stop in occupied):
                label(pos, h - 2, text, color, True)
                occupied.append((pos, end))
        # Detected signals mark the axis where no label or cursor sits, so a
        # peak without a carrier hint remains visible from the front plane.
        for frequency in marks:
            if not (math.isfinite(frequency) and f0 <= frequency <= f1):
                continue
            pos = front + round((frequency - f0) / (f1 - f0) * (columns - 1))
            if all(pos + 1 < start or pos > stop for start, stop in occupied):
                label(pos, h - 2, "◆", theme.ORANGE, True)
                occupied.append((pos, pos + 1))
        pixels.draw(scr, x, y + 1, hidden)
        return x + front, axis_y, columns, 2, f0, f1
    pixels.draw(scr, x, y + 1, hidden)
    return None
