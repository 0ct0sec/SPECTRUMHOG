# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Cell-buffer renderer with truecolor ANSI output and frame diffing.

No curses: curses cannot do 24-bit colour portably and the uConsole terminal
reports COLORTERM=truecolor. Each frame is composed into a grid of
(char, fg, bg, bold) cells; flush() writes only the cells that changed since
the previous frame, with cursor moves and SGR changes coalesced into runs.
"""
from __future__ import annotations

import os
import sys
import unicodedata
from functools import lru_cache
from typing import Optional

from . import theme

ESC = "\x1b"


@lru_cache(maxsize=1024)
def cell_glyph(ch: str) -> str:
    """Keep each cell printable and one column wide, including external errors."""
    if len(ch) == 1 and (ch == " " or (
            ch.isprintable() and unicodedata.category(ch)[0] in "LNPS"
            and unicodedata.east_asian_width(ch) not in "WF"
            # Hangul continuation jamo occupy no independent column. These
            # compatibility symbols are wide in terminal width tables even
            # when Python's Unicode table marks them neutral or ambiguous.
            and not (0x1160 <= ord(ch) <= 0x11FF
                     or 0x3248 <= ord(ch) <= 0x324F
                     or 0x4DC0 <= ord(ch) <= 0x4DFF
                     or 0xD7B0 <= ord(ch) <= 0xD7FF))):
        return ch
    return "?"


def rgb256(c):
    """Map an RGB tuple onto the xterm 256-colour cube for terminals without truecolor."""
    r, g, b = (int(round(x / 255 * 5)) for x in c)
    return 16 + 36 * r + 6 * g + b


class Screen:
    def __init__(self, out=None, truecolor: Optional[bool] = None):
        self.out = out or sys.stdout
        if truecolor is None:
            truecolor = os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit")
        self.truecolor = truecolor
        self.w, self.h = 80, 24
        self.cells = []
        self.prev = []
        self.resize()

    # ------------------------------------------------------------ setup
    def resize(self, size=None):
        if size is None:
            try:
                size = os.get_terminal_size(self.out.fileno())
            except (OSError, ValueError):
                def dimension(name, default):
                    try:
                        value = int(os.environ.get(name, default))
                    except ValueError:
                        return default
                    return value if value > 0 else default

                size = (dimension("COLUMNS", 100), dimension("LINES", 32))
        # The app handles its minimum layout size. Rendering a larger canvas
        # than the physical terminal wraps rows and scrolls the entire view.
        self.w, self.h = max(1, size[0]), max(1, size[1])
        blank = (" ", theme.TEXT, theme.BG, False)
        self.cells = [[blank] * self.w for _ in range(self.h)]
        self.prev = []   # forces a full redraw

    def enter(self):
        # 1000/1002/1006: clicks, drags, and the wheel, as SGR coordinates.
        self.out.write(ESC + "[?1049h" + ESC + "[?25l" + ESC + "[?1000h" + ESC + "[?1002h" + ESC + "[?1006h"
                       + ESC + "[H" + ESC + "[2J")
        self.out.flush()

    def leave(self):
        self.out.write(ESC + "[0m" + ESC + "[?1000l" + ESC + "[?1002l" + ESC + "[?1006l" + ESC + "[?25h" + ESC + "[?1049l")
        self.out.flush()

    def clear(self, bg=theme.BG):
        blank = (" ", theme.TEXT, bg, False)
        for row in self.cells:
            row[:] = [blank] * self.w

    # ------------------------------------------------------------ drawing
    def put(self, x: int, y: int, text: str, fg=theme.TEXT, bg=None, bold=False, maxw: Optional[int] = None):
        """Write text at (x, y), clipped to the screen. bg=None keeps the cell background."""
        if y < 0 or y >= self.h or x >= self.w:
            return
        if maxw is not None:
            text = text[:max(0, maxw)]
        row = self.cells[y]
        for i, ch in enumerate(text):
            cx = x + i
            if cx < 0:
                continue
            if cx >= self.w:
                break
            cur = row[cx]
            row[cx] = (cell_glyph(ch), fg, cur[2] if bg is None else bg, bold)

    def cell(self, x: int, y: int, ch: str, fg=None, bg=None, bold=None):
        if 0 <= x < self.w and 0 <= y < self.h:
            cur = self.cells[y][x]
            self.cells[y][x] = (cell_glyph(ch), cur[1] if fg is None else fg, cur[2] if bg is None else bg,
                                cur[3] if bold is None else bold)

    def fill(self, x: int, y: int, w: int, h: int, ch: str = " ", fg=theme.TEXT, bg=theme.BG, bold=False):
        c = (cell_glyph(ch), fg, bg, bold)
        for yy in range(max(0, y), min(self.h, y + h)):
            row = self.cells[yy]
            for xx in range(max(0, x), min(self.w, x + w)):
                row[xx] = c

    def hline(self, x: int, y: int, w: int, ch: str = "─", fg=theme.GRID, bg=None):
        for xx in range(x, x + w):
            self.cell(xx, y, ch, fg, bg)

    def vline(self, x: int, y: int, h: int, ch: str = "│", fg=theme.GRID, bg=None):
        for yy in range(y, y + h):
            self.cell(x, yy, ch, fg, bg)

    def box(self, x: int, y: int, w: int, h: int, fg=theme.BORDER, bg=None, style=theme.DOUBLE,
            title: str = "", title_fg=theme.TITLE, title_right: str = "", bold=True, shadow=False):
        """Bordered box; title centred in the top edge like a DOS dialog."""
        if w < 2 or h < 2:
            return
        if shadow:
            self.shadow(x + 2, y + 1, w, h)
        if bg is not None:
            self.fill(x, y, w, h, " ", fg, bg)
        s = style
        self.cell(x, y, s["tl"], fg, bg, bold)
        self.cell(x + w - 1, y, s["tr"], fg, bg, bold)
        self.cell(x, y + h - 1, s["bl"], fg, bg, bold)
        self.cell(x + w - 1, y + h - 1, s["br"], fg, bg, bold)
        for xx in range(x + 1, x + w - 1):
            self.cell(xx, y, s["h"], fg, bg, bold)
            self.cell(xx, y + h - 1, s["h"], fg, bg, bold)
        for yy in range(y + 1, y + h - 1):
            self.cell(x, yy, s["v"], fg, bg, bold)
            self.cell(x + w - 1, yy, s["v"], fg, bg, bold)
        right = (" %s " % title_right) if title_right else ""
        # The badge keeps the right edge. A long title moves left and clips
        # before it, instead of being drawn and then overwritten.
        limit = (x + w - 1 - len(right) - 1) if right else (x + w - 1)
        if title:
            t = " %s " % title
            tx = x + max(1, (w - len(t)) // 2)
            if tx + len(t) > limit:
                tx = x + 1
                room = max(0, limit - tx)
                if len(t) > room:
                    t = (t[:room - 2] + "..") if room >= 4 else t[:room]
            if t:
                self.put(tx, y, t, title_fg, bg, True, maxw=max(0, limit - tx))
        if right:
            rx = x + w - 1 - len(right) - 1
            if rx > x:
                self.put(rx, y, right, title_fg, bg, False, maxw=x + w - 1 - rx)

    def shadow(self, x: int, y: int, w: int, h: int):
        """DOS drop shadow: keep the glyphs underneath, darken their colours."""
        for yy in range(max(0, y), min(self.h, y + h)):
            row = self.cells[yy]
            for xx in range(max(0, x), min(self.w, x + w)):
                ch, _fg, _bg, _b = row[xx]
                row[xx] = (ch, theme.SHADOW, theme.BLACK, False)

    # ------------------------------------------------------------ output
    def _sgr(self, fg, bg, bold) -> str:
        if self.truecolor:
            return "%s[%s38;2;%d;%d;%d;48;2;%d;%d;%dm" % (ESC, "1;" if bold else "22;", fg[0], fg[1], fg[2], bg[0], bg[1], bg[2])
        return "%s[%s38;5;%d;48;5;%dm" % (ESC, "1;" if bold else "22;", rgb256(fg), rgb256(bg))

    def flush(self, force: bool = False):
        out = []
        full = force or not self.prev or len(self.prev) != self.h or len(self.prev[0]) != self.w
        last_attr = None
        for y in range(self.h):
            row = self.cells[y]
            prow = None if full else self.prev[y]
            x = 0
            while x < self.w:
                if prow is not None and row[x] == prow[x]:
                    x += 1
                    continue
                # start of a changed run
                out.append("%s[%d;%dH" % (ESC, y + 1, x + 1))
                while x < self.w and (prow is None or row[x] != prow[x]):
                    ch, fg, bg, bold = row[x]
                    attr = (fg, bg, bold)
                    if attr != last_attr:
                        out.append(self._sgr(fg, bg, bold))
                        last_attr = attr
                    out.append(ch)
                    x += 1
        if out:
            self.out.write("".join(out))
            self.out.flush()
        self.prev = [list(r) for r in self.cells]

    def dump_text(self) -> str:
        """Plain-text rendering of the current frame (for tests and screenshots)."""
        return "\n".join("".join(c[0] for c in row).rstrip() for row in self.cells)
