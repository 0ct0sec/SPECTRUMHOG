# SPDX-License-Identifier: GPL-3.0-or-later
"""Isometric spectrum history with solid raster lines and block fallback."""
from __future__ import annotations

import math
import time

import numpy as np

from . import graphics, theme
from .widgets import fmt_mhz, resample_max

_SUBCOLS, _SUBROWS = 2, 3
_HISTORY_ROWS = 64


class _Pixels:
    def __init__(self, width, height, cell_px=None):
        self.width, self.height = width, height
        self.rows = [[None] * width for _ in range(height)]
        self.cell_px = cell_px
        self.raster = None
        if cell_px:
            self.sx, self.sy = cell_px[0] / _SUBCOLS, cell_px[1] / _SUBROWS
            self.stroke = max(1.5, cell_px[0] * .15)
            palette = graphics.shades((*theme.TRACE_LUT, theme.PEAK, theme.GRID), steps=8)
            self.raster = graphics.Raster(width // _SUBCOLS * cell_px[0],
                                          height // _SUBROWS * cell_px[1], palette)

    def _native(self, x, y):
        return (x + .5) * self.sx, (y + .5) * self.sy

    def dot(self, x, y, color):
        if self.raster is not None:
            self.raster.dot(*self._native(x, y), color, width=self.stroke)
        self._dot(x, y, color)

    def _dot(self, x, y, color):
        x, y = round(x), round(y)
        if 0 <= x < self.width and 0 <= y < self.height:
            self.rows[y][x] = color

    def line(self, x0, y0, x1, y1, color):
        if self.raster is not None:
            self.raster.line(*self._native(x0, y0), *self._native(x1, y1), color, width=self.stroke)
        self._line(x0, y0, x1, y1, color)

    def _line(self, x0, y0, x1, y1, color):
        steps = max(1, math.ceil(max(abs(x1 - x0), abs(y1 - y0))))
        for step in range(steps + 1):
            fraction = step / steps
            self._dot(x0 + (x1 - x0) * fraction, y0 + (y1 - y0) * fraction, color)

    def trace(self, points, colors):
        segments = []
        previous = None
        for point, color in zip(points, colors):
            if point is not None:
                if previous is None:
                    self._dot(*point, color)
                else:
                    self._line(*previous, *point, color)
                if self.raster is not None:
                    segments.append((*self._native(*(previous or point)), *self._native(*point), color))
            previous = point
        if segments:
            self.raster.lines(segments, width=self.stroke)

    def clear_under(self, x0, y0, x1, y1, baseline):
        """Hide older ridges beneath this segment, preserving missing bins."""
        for xx in range(max(0, round(x0)), min(self.width, round(x1) + 1)):
            fraction = (xx - x0) / (x1 - x0) if x1 != x0 else 0
            top = round(y0 + fraction * (y1 - y0)) + 1
            for yy in range(max(0, top), min(self.height, round(baseline) + 1)):
                self.rows[yy][xx] = None
        if self.raster is not None:
            ax, ay = self._native(x0, y0)
            bx, by = self._native(x1, y1)
            if x0 == x1:
                ax -= self.sx / 2
                bx += self.sx / 2
            bottom = math.ceil(self._native(0, baseline)[1]) + 1
            for xx in range(max(0, math.ceil(ax - .5)), min(self.raster.levels.shape[1], math.floor(bx - .5) + 1)):
                fraction = (xx + .5 - ax) / (bx - ax) if bx != ax else 0
                top = max(0, math.floor(ay + fraction * (by - ay) - .5) + 1)
                self.raster.levels[top:bottom, xx] = 0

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
        # Convert the coarse pixels to glyphs only when they will be shown.
        for top in range(0, self.height, _SUBROWS):
            for left in range(0, self.width, _SUBCOLS):
                col, row = left // _SUBCOLS, top // _SUBROWS
                if (col, row) in hidden:
                    continue
                mask, ink = 0, theme.BG
                for yy in range(top, min(top + _SUBROWS, self.height)):
                    for xx in range(left, min(left + _SUBCOLS, self.width)):
                        color = self.rows[yy][xx]
                        if color is not None:
                            mask |= 1 << ((yy % _SUBROWS) * _SUBCOLS + xx % _SUBCOLS)
                            if sum(color) > sum(ink):
                                ink = color
                scr.cell(x + col, y + row, graphics.sextant(mask), ink, theme.BG, False)


def _trace(pixels, values, left, baseline, width, lift, lo_db, span, *, fade=1.0,
           color=None, occlude=True):
    values = resample_max(np.asarray(values, dtype=float), width)
    # The remaining work is scalar geometry; Python floats avoid dispatching
    # NumPy scalar operations for every segment and every covered pixel.
    levels = np.clip((values - lo_db) / span, 0, 1).tolist()
    points = [(left + index, baseline - level * lift) if math.isfinite(level) else None
              for index, level in enumerate(levels)]
    if occlude:
        previous = None
        for point in points:
            if point is not None:
                pixels.clear_under(*(previous or point), *point, baseline)
            previous = point
    colors = []
    for level in levels:
        if not math.isfinite(level):
            colors.append(None)
            continue
        ink = color or theme.TRACE_LUT[round(level * (len(theme.TRACE_LUT) - 1))]
        colors.append(tuple(round(channel * fade) for channel in ink))
    pixels.trace(points, colors)


def draw_isometric(scr, x, y, w, h, values, history, lo_db, hi_db, f0, f1, *,
                   cursor_mhz=None, peak=None, markers=(), frequency_digits=0, now=None):
    """Draw a live front trace and recent max-held acquisition rows behind it.

    History depth is row order, not a uniform time scale: its caption reports
    the actual acquisition ages. Missing bins break traces. Drawing never
    appends, resizes or otherwise changes the supplied history or spectra.
    Return the front frequency-axis mouse target; historical traces are shifted
    in frequency on screen and must not use that target.
    """
    if w < 24 or h < 6:
        return None
    now = time.monotonic() if now is None else now
    if not (math.isfinite(lo_db) and math.isfinite(hi_db) and hi_db > lo_db):
        lo_db, hi_db = -70.0, 0.0
    span = hi_db - lo_db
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
    columns = w - front - shift - 1
    axis_y = y + h - 2
    graph_height = (h - 3) * _SUBROWS
    cell_px = getattr(scr, "cell_px", None) if getattr(scr, "sixel", False) else None
    pixels = _Pixels(w * _SUBCOLS, graph_height, cell_px)
    baseline = graph_height - 1
    depth = max(3, round(graph_height * 0.45))
    lift = max(2, baseline - depth - 1)
    left, right = front * 2, (front + columns - 1) * 2

    # The ground plane gives the unshifted front edge and receding time axis.
    for fraction in (0, 0.25, 0.5, 0.75, 1):
        gx = left + (right - left) * fraction
        pixels.line(gx, baseline, gx + shift * 2, baseline - depth, theme.GRID)
    pixels.line(left + shift * 2, baseline - depth,
                right + shift * 2, baseline - depth, theme.GRID)

    count = min(history.count, _HISTORY_ROWS)
    # Keep ridge density tied to terminal rows, including on pixel terminals.
    # Max-hold contiguous acquisition groups: selecting individual rows loses
    # short bursts between ridges. Each group recedes to its oldest row's depth.
    layers = min(count, max(2, min(20, int((h - 3) * .6))))
    edges = np.linspace(0, count, layers + 1).astype(int) if layers else []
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
               lo_db, span, fade=1 - distance * 0.58)
    _trace(pixels, values, left, baseline, (columns - 1) * 2 + 1, lift, lo_db, span)
    if peak is not None:
        _trace(pixels, peak, left, baseline, (columns - 1) * 2 + 1, lift, lo_db, span,
               color=theme.PEAK, occlude=False)
    pixels.line(left - 2, baseline, left - 2, baseline - lift, theme.GRID)
    for fraction in (0, 0.5, 1):
        level_y = baseline - lift * fraction
        pixels.line(left - 3, level_y, left - 1, level_y, theme.GRID)

    def db_label(value):
        text = "%4.0f" % value
        return text if len(text) <= 4 else "  --"

    label(0, 0, "dB", theme.LABEL)
    label(0, 1 + (baseline - lift) // _SUBROWS, db_label(hi_db))
    label(0, h - 3, db_label(lo_db))
    if count:
        newest = history.age_at(0, now)
        oldest = history.age_at(count - 1, now)
        caption = "history %.1f-%.1fs ago" % (newest, oldest)
    else:
        caption = "history: waiting"
    if w >= 70:
        caption += " / older rows recede"
    label(front, 0, caption, theme.CYAN)

    # The two-row front axis is the sole mouse target. Frequency endpoints and
    # cursor use identical geometry, including exact endpoints on narrow plots.
    label(0, h - 1, "MHz", theme.DIM)
    scr.hline(x + front, axis_y, columns, "─", theme.GRID)
    if math.isfinite(f0) and math.isfinite(f1):
        ticks = 2 if columns >= 40 else 1
        digits = max(frequency_digits, 1 if abs(f1 - f0) < 20 else 0)
        previous_end = -1
        for tick in range(ticks + 1):
            frequency = f0 + (f1 - f0) * tick / ticks
            offset = round((columns - 1) * tick / ticks)
            text = fmt_mhz(frequency, digits).removesuffix(" MHz")
            pos = max(front, min(front + offset - len(text) // 2, front + columns - len(text)))
            scr.cell(x + front + offset, axis_y, "┼", theme.GRID)
            if pos > previous_end:
                label(pos, h - 1, text, theme.LABEL)
                previous_end = pos + len(text)

    if math.isfinite(f0) and math.isfinite(f1) and f1 > f0:
        occupied = []
        if cursor_mhz is not None and math.isfinite(cursor_mhz):
            offset = round(np.clip((cursor_mhz - f0) / (f1 - f0), 0, 1) * (columns - 1))
            cursor = "▲" if f0 <= cursor_mhz <= f1 else "◀" if cursor_mhz < f0 else "▶"
            label(front + offset, h - 2, cursor, theme.CURSOR, True)
            occupied.append((front + offset, front + offset + 1))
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
        pixels.draw(scr, x, y + 1, hidden)
        return x + front, axis_y, columns, 2, f0, f1
    pixels.draw(scr, x, y + 1, hidden)
    return None
