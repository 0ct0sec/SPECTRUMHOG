# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Drawing routines for the SPECTRUMHOG screen: spectrum bars with eighth-block
resolution, a half-block waterfall, DOS-style overlays, menu and status bars."""
from __future__ import annotations

import math
import time
from typing import Iterable, Optional, Sequence

import numpy as np

from . import theme
from .screen import Screen


def fmt_mhz(mhz: float) -> str:
    """Frequency for a readout. Whole megahertz stay whole; the axis is still MHz."""
    rounded = round(mhz)
    if abs(mhz - rounded) < 0.05:
        return "%.0f MHz" % rounded
    return "%.1f MHz" % mhz


def resample_max(values: np.ndarray, width: int) -> np.ndarray:
    """Reduce (or stretch) a 1-D array to `width` columns keeping the maximum of
    each column's span, so narrow peaks survive on a narrow screen."""
    n = len(values)
    if width <= 0 or n == 0:
        return np.zeros(max(width, 0))
    if n == width:
        # A view of the engine's spectrum must not become the waterfall's buffer.
        return np.array(values, dtype=float, copy=True)
    edges = np.linspace(0, n, width + 1)
    out = np.empty(width)
    for i in range(width):
        a, b = int(edges[i]), int(math.ceil(edges[i + 1]))
        out[i] = values[a:max(b, a + 1)].max()
    return out


def draw_spectrum(scr: Screen, x: int, y: int, w: int, h: int, values: np.ndarray,
                  lo_db: float, hi_db: float, f0: float, f1: float,
                  peak: Optional[np.ndarray] = None, cursor_mhz: Optional[float] = None,
                  markers: Iterable = (), label_fg=theme.LABEL, marks: Iterable = ()):
    """Bar spectrum inside the rectangle; values are per-column dB (len == w).

    Layout: 5-column dB axis on the left, one row of frequency labels at the
    bottom, markers (text, mhz, colour) as flags above the trace. `marks` are
    detected-signal frequencies, drawn as diamonds on the axis."""
    axis_w = 6
    plot_x, plot_w = x + axis_w, w - axis_w
    plot_h = h - 2
    if plot_w < 8 or plot_h < 3:
        return
    span = max(1e-9, hi_db - lo_db)
    # grid: horizontal lines every 10 dB where they land on whole rows
    for db in range(int(math.ceil(lo_db / 10.0)) * 10, int(hi_db) + 1, 10):
        row = y + plot_h - 1 - int((db - lo_db) / span * (plot_h - 1))
        if y <= row < y + plot_h:
            scr.put(x, row, "%4d ┤" % db, theme.DIM)
            scr.hline(plot_x, row, plot_w, "·", theme.GRID)
    scr.vline(x + axis_w - 1, y, plot_h, "│", theme.GRID)
    # peak hold first so the live bars draw over it
    if peak is not None:
        for i in range(plot_w):
            v = peak[i]
            if not np.isfinite(v):
                continue
            lvl = min(1.0, max(0.0, (v - lo_db) / span))
            eighths = int(round(lvl * plot_h * 8))
            row = y + plot_h - 1 - (eighths - 1) // 8 if eighths else y + plot_h - 1
            if y <= row < y + plot_h:
                scr.cell(plot_x + i, row, "▔", theme.PEAK)
    lut = theme.TRACE_LUT
    for i in range(plot_w):
        v = values[i]
        if not np.isfinite(v):
            continue
        lvl = min(1.0, max(0.0, (v - lo_db) / span))
        eighths = int(round(lvl * plot_h * 8))
        full, part = divmod(eighths, 8)
        color = lut[int(lvl * (len(lut) - 1))]
        for k in range(full):
            scr.cell(plot_x + i, y + plot_h - 1 - k, "█", color, theme.BG)
        if part:
            scr.cell(plot_x + i, y + plot_h - 1 - full, theme.EIGHTHS[part], color, theme.BG)
    # cursor
    cursor_label = None
    if cursor_mhz is not None and f1 > f0 and f0 <= cursor_mhz <= f1:
        cx = plot_x + int((cursor_mhz - f0) / (f1 - f0) * (plot_w - 1))
        if plot_x <= cx < plot_x + plot_w:
            for row in range(y, y + plot_h):
                ch = scr.cells[row][cx][0]
                scr.cell(cx, row, "┆" if ch in " ·" else ch, theme.CURSOR, None, True)
            cursor_label = (cx, "▲%.0f" % cursor_mhz)
    # Flags sit above the trace. A short plot keeps two rows of them; a flag
    # that would still collide is dropped rather than drawn over another one.
    nmark = 1 if plot_h < 8 else 2 if plot_h < 12 else 3
    rows_end = [-1] * nmark
    for text, mhz, color in sorted(markers, key=lambda m: m[1]):
        if not (f0 <= mhz <= f1):
            continue
        mx = plot_x + int((mhz - f0) / (f1 - f0) * (plot_w - 1))
        label = " %s " % text[:12]
        lx = max(plot_x, min(mx - len(label) // 2, plot_x + plot_w - len(label)))
        for r in range(nmark):
            if lx > rows_end[r]:
                scr.put(lx, y + r, label, theme.BLACK, color, True, maxw=plot_x + plot_w - lx)
                if y + r + 1 < y + plot_h:
                    scr.cell(mx, y + r + 1, "╿", color)
                rows_end[r] = lx + len(label)
                break
    # frequency axis
    axis_y = y + plot_h
    scr.hline(plot_x, axis_y, plot_w, "─", theme.GRID)
    nlab = max(2, plot_w // 14)
    for k in range(nlab + 1):
        fx = f0 + (f1 - f0) * k / nlab
        cx = plot_x + int(round((plot_w - 1) * k / nlab))
        scr.cell(cx, axis_y, "┼", theme.GRID)
        lbl = "%.0f" % fx if (f1 - f0) >= 20 else "%.1f" % fx
        lx = min(max(plot_x, cx - len(lbl) // 2), plot_x + plot_w - len(lbl))
        scr.put(lx, axis_y + 1, lbl, label_fg)
    scr.put(x, axis_y + 1, "MHz", theme.DIM)
    # Diamonds before the cursor label, so the cursor text keeps the axis cell.
    if f1 > f0:
        for mhz in marks:
            if f0 <= mhz <= f1:
                mx = plot_x + int((mhz - f0) / (f1 - f0) * (plot_w - 1))
                scr.cell(mx, axis_y, "◆", theme.ORANGE, None, True)
    if cursor_label:
        cx, text = cursor_label
        lx = min(max(plot_x, cx - 1), plot_x + plot_w - len(text))
        scr.put(lx, axis_y, text, theme.BLACK, theme.CURSOR, True)
    elif cursor_mhz is not None and f1 > f0 and not (f0 <= cursor_mhz <= f1):
        # Off this span: mark the edge the cursor is past. The level at that
        # edge belongs to the edge, not to the cursor.
        if cursor_mhz < f0:
            scr.cell(plot_x, axis_y, "◀", theme.CURSOR, None, True)
        else:
            scr.cell(plot_x + plot_w - 1, axis_y, "▶", theme.CURSOR, None, True)


class Waterfall:
    """Ring of rows (per-column dB). Two rows per screen line via half blocks."""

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

    def draw(self, scr: Screen, x: int, y: int, w: int, h: int, lo_db: float, hi_db: float):
        lut = theme.WATERFALL
        n = len(lut) - 1
        span = max(1e-9, hi_db - lo_db)
        floor = lut[0]
        for line in range(h):
            top = self.row_at(2 * line)
            bot = self.row_at(2 * line + 1)
            if top is None:
                scr.fill(x, y + line, w, 1, " ", floor, floor)
                continue
            ti = np.clip((top - lo_db) / span, 0, 1)
            ti = np.where(np.isfinite(ti), ti, 0)
            tidx = (ti * n).astype(int)
            if bot is None:
                bidx = None
            else:
                bi = np.clip((bot - lo_db) / span, 0, 1)
                bi = np.where(np.isfinite(bi), bi, 0)
                bidx = (bi * n).astype(int)
            row = scr.cells[y + line]
            for i in range(min(w, self.width)):
                fg = lut[tidx[i]]
                bg = floor if bidx is None else lut[bidx[i]]
                row[x + i] = ("▀", fg, bg, False)


def draw_menu_bar(scr: Screen, y: int, items: Sequence[tuple], bg=theme.MENU_BG, fg=theme.MENU_FG, hot=theme.MENU_HOT,
                  right: str = "", right_fg=None):
    """DOS-style key bar: (hotkey, label) pairs, hotkeys highlighted.

    `right` keeps a readout on the spare end of a wide bar. Items stop before
    they would run into it."""
    scr.fill(0, y, scr.w, 1, " ", fg, bg)
    reserve = len(right) + 2 if right else 0
    x = 1
    limit = scr.w - reserve
    for key, label in items:
        if x + len(key) + len(label) + 3 > limit:
            break
        scr.put(x, y, key, hot, bg, True)
        x += len(key)
        scr.put(x, y, " " + label + "  ", fg, bg)
        x += len(label) + 3
    if right and reserve < scr.w:
        scr.put(scr.w - len(right) - 1, y, right, right_fg or hot, bg, True, maxw=len(right))


def draw_status_bar(scr: Screen, y: int, left: str, right: str = "", bg=theme.STATUS_BG, fg=theme.STATUS_FG):
    """One status line. Fields of `right` are separated by ' │ '; trailing fields
    are dropped until the line fits, and the device name keeps the left side."""
    scr.fill(0, y, scr.w, 1, " ", fg, bg)
    right_fit = right
    while right_fit and len(left) + len(right_fit) + 4 > scr.w:
        cut = right_fit.rfind(" │ ")
        if cut <= 0:
            break
        right_fit = right_fit[:cut]
    room = scr.w - 2 - (len(right_fit) + 1 if right_fit else 0)
    scr.put(1, y, left, fg, bg, True, maxw=max(0, room))
    if right_fit:
        scr.put(max(1, scr.w - 1 - len(right_fit)), y, right_fit, fg, bg, False, maxw=scr.w - 2)


def _line_segments(ln):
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
                 footer: str = "Esc close", selectable: bool = False, select_min: int = 0, follow_end: bool = False):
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
        self.user_scrolled = False

    def draw(self, scr: Screen):
        inner = [_line_segments(ln) for ln in self.lines]
        texts = ["".join(t for t, _ in segs) for segs in inner]
        footer = self.footer
        w = self.width or min(scr.w - 6, max(len(self.title) + 6, max((len(t) for t in texts), default=20) + 4, len(footer) + 6))
        w = max(20, min(w, scr.w - 4))
        h = self.height or min(scr.h - 4, len(inner) + 4)
        h = max(5, min(h, scr.h - 2))
        x = (scr.w - w) // 2
        y = (scr.h - h) // 2
        scr.box(x, y, w, h, theme.OVERLAY_BORDER, theme.OVERLAY_BG, theme.DOUBLE, self.title, theme.OVERLAY_TITLE, shadow=True)
        rows = h - 4
        max_scroll = max(0, len(inner) - rows)
        if self.selectable:
            if self.selected < self.scroll:
                self.scroll = self.selected
            elif self.selected >= self.scroll + rows:
                self.scroll = self.selected - rows + 1
        elif self.follow_end and not self.user_scrolled:
            self.scroll = max_scroll
        self.scroll = max(0, min(self.scroll, max_scroll))
        if max_scroll:
            footer = self.footer + "  ↑↓"
        for i in range(rows):
            idx = self.scroll + i
            if idx >= len(inner):
                break
            text, segs = texts[idx], inner[idx]
            if self.selectable and idx == self.selected:
                scr.fill(x + 1, y + 2 + i, w - 2, 1, " ", theme.SELECT_FG, theme.SELECT_BG)
                scr.put(x + 2, y + 2 + i, text, theme.SELECT_FG, theme.SELECT_BG, True, maxw=w - 4)
            else:
                cx = x + 2
                for part, fg in segs:
                    scr.put(cx, y + 2 + i, part, fg, theme.OVERLAY_BG, maxw=x + w - 2 - cx)
                    cx += len(part)
        if max_scroll:
            pos = int((self.scroll / max_scroll) * (rows - 1))
            for i in range(rows):
                scr.cell(x + w - 1, y + 2 + i, "█" if i == pos else "░", theme.OVERLAY_BORDER, theme.OVERLAY_BG)
        foot = " %s " % footer
        fx = max(x + 1, x + w - 1 - len(foot) - 1)
        scr.put(fx, y + h - 1, foot, theme.OVERLAY_TITLE, theme.OVERLAY_BG, maxw=x + w - 1 - fx)

    def move(self, delta: int):
        if self.selectable and self.lines:
            self.selected = max(self.select_min, min(len(self.lines) - 1, self.selected + delta))

    def scroll_by(self, delta: int):
        self.user_scrolled = True
        self.scroll = max(0, self.scroll + delta)


def draw_logo(scr: Screen, y: int, color=theme.MAGENTA, small: bool = False):
    rows = theme.LOGO_SMALL if small or scr.w < len(theme.LOGO[0]) + 2 else theme.LOGO
    lut = theme.TRACE_LUT
    for i, row in enumerate(rows):
        c = lut[int((0.55 + 0.45 * i / max(1, len(rows) - 1)) * (len(lut) - 1))]
        scr.put((scr.w - len(row)) // 2, y + i, row, c, theme.BG, True)
