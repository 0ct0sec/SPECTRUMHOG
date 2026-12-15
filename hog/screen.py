# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Cell-buffer renderer with truecolor ANSI output and frame diffing.

No curses: curses cannot do 24-bit colour portably and the uConsole terminal
reports COLORTERM=truecolor. Each frame is composed into a grid of
(char, fg, bg, bold) cells; flush() writes only the cells that changed since
the previous frame, with cursor moves and SGR changes coalesced into runs.

Sixel overlays ride on top of the cells for terminals that draw them. The
terminal erases an overlay's pixels in any cell that is rewritten, so
flush() repaints an overlay after touching its cells, and clears a stale
one by rewriting the cells underneath.
"""
from __future__ import annotations

from bisect import bisect_left
import fcntl
import os
import struct
import sys
import termios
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


_CUBE_LEVELS = (0, 95, 135, 175, 215, 255)
_GRAY_LEVELS = tuple(range(8, 239, 10))
_CUBE_EDGES = tuple((a + b) / 2 for a, b in zip(_CUBE_LEVELS, _CUBE_LEVELS[1:]))
_GRAY_EDGES = tuple((a + b) / 2 for a, b in zip(_GRAY_LEVELS, _GRAY_LEVELS[1:]))


@lru_cache(maxsize=1024)
def rgb256(c):
    """Choose the nearest fixed xterm colour, including its grayscale ramp."""
    # Squared distance separates by channel on the cube. On the gray
    # ramp it is minimised at the mean. Keep the lower index on ties.
    cube = 0
    distance = 0
    for channel in c:
        index = bisect_left(_CUBE_EDGES, channel)
        cube = cube * 6 + index
        distance += (channel - _CUBE_LEVELS[index]) ** 2
    gray = bisect_left(_GRAY_EDGES, sum(c) / 3)
    if sum((channel - _GRAY_LEVELS[gray]) ** 2 for channel in c) < distance:
        return 232 + gray
    return 16 + cube


class Screen:
    def __init__(self, out=None, truecolor: Optional[bool] = None):
        self.out = out or sys.stdout
        if truecolor is None:
            truecolor = os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit")
        self.truecolor = truecolor
        self.w, self.h = 80, 24
        self.cells = []
        self.prev = []
        self.cell_px = None   # (width, height) of a cell in pixels, when the terminal reports it
        self.sixel = False    # the terminal advertised sixel graphics
        self.images = []      # overlays composed for this frame
        self.shadow_floor = None  # first row a dialog's drop shadow must not darken
        self._image_masks = {}  # optional callbacks for clipping later text
        self._shown = []      # overlays the terminal currently displays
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
        self.images = []
        self._image_masks = {}
        self._shown = []
        self.cell_px = self._cell_pixels()

    def _cell_pixels(self):
        """Pixel size of a cell from the pty window size, or None if unknown."""
        try:
            rows, cols, xpix, ypix = struct.unpack("HHHH", fcntl.ioctl(
                self.out.fileno(), termios.TIOCGWINSZ, b"\0" * 8))
        except (OSError, ValueError, AttributeError):
            return None
        if (cols, rows) == (self.w, self.h) and xpix >= cols and ypix >= rows:
            return xpix // cols, ypix // rows
        return None

    def enter(self):
        # 1000/1002/1006: clicks, drags, and the wheel, as SGR coordinates.
        self.out.write(ESC + "[?1049h" + ESC + "[?25l" + ESC + "[?1000h" + ESC + "[?1002h" + ESC + "[?1006h"
                       + ESC + "[?2004h" + ESC + "[H" + ESC + "[2J")
        self.out.flush()
        self._shown = []

    def leave(self):
        self.out.write(ESC + "[0m" + ESC + "[?1000l" + ESC + "[?1002l" + ESC + "[?1006l" + ESC + "[?2004l" + ESC + "[?25h" + ESC + "[?1049l")
        self.out.flush()
        self._shown = []

    # A colour left as None is the active theme's, read when the call draws.
    def clear(self, bg=None):
        blank = (" ", theme.TEXT, theme.BG if bg is None else bg, False)
        blanks = [blank] * self.w
        for row in self.cells:
            row[:] = blanks
        self.images = []
        self._image_masks = {}

    def invalidate(self):
        """Repaint every cell and image on the next flush, preserving UI state."""
        self.prev = []

    # ------------------------------------------------------------ drawing
    def put(self, x: int, y: int, text: str, fg=None, bg=None, bold=False, maxw: Optional[int] = None):
        """Write text at (x, y), clipped to the screen. bg=None keeps the cell background."""
        if y < 0 or y >= self.h or x >= self.w:
            return
        if fg is None:
            fg = theme.TEXT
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

    def fill(self, x: int, y: int, w: int, h: int, ch: str = " ", fg=None, bg=None, bold=False):
        left, right = max(0, x), min(self.w, x + w)
        if right <= left:
            return
        c = (cell_glyph(ch), theme.TEXT if fg is None else fg, theme.BG if bg is None else bg, bold)
        span = [c] * (right - left)
        for yy in range(max(0, y), min(self.h, y + h)):
            self.cells[yy][left:right] = span

    def hline(self, x: int, y: int, w: int, ch: str = "─", fg=None, bg=None):
        fg = theme.GRID if fg is None else fg
        for xx in range(x, x + w):
            self.cell(xx, y, ch, fg, bg)

    def vline(self, x: int, y: int, h: int, ch: str = "│", fg=None, bg=None):
        fg = theme.GRID if fg is None else fg
        for yy in range(y, y + h):
            self.cell(x, yy, ch, fg, bg)

    def box(self, x: int, y: int, w: int, h: int, fg=None, bg=None, style=theme.DOUBLE,
            title: str = "", title_fg=None, title_right: str = "", bold=True, shadow=False):
        """Bordered box; title centred in the top edge like a DOS dialog."""
        if w < 2 or h < 2:
            return
        fg = theme.BORDER if fg is None else fg
        title_fg = theme.TITLE if title_fg is None else title_fg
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
        # before it, instead of being drawn and then overwritten. One border
        # cell stays between them, or they read as a single title.
        limit = (x + w - 1 - len(right) - 2) if right else (x + w - 1)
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

    def clear_gutter(self, x: int, y: int, h: int, widest: int = 2):
        """Blank the strip between the left frame edge and a dialog at column `x`.

        A dialog nearly as wide as the screen leaves a column or two of the
        view underneath beside it. What shows there is clipped: the first
        letter of an axis label, or a table's selection mark on a row that
        the dialog's own list does not select. The right-hand strip is the
        dialog's drop shadow and stays, and so do the frame's own horizontal
        borders. Each row keeps its own background, so the status and key
        bars remain whole.
        """
        if not 1 < x <= widest + 1:
            return
        for yy in range(max(0, y), min(self.h, y + h)):
            row = self.cells[yy]
            blank = (" ", theme.TEXT, row[0][2], False)
            for xx in range(1, min(x, self.w)):
                if row[xx][0] != theme.DOUBLE["h"]:
                    row[xx] = blank

    def shadow(self, x: int, y: int, w: int, h: int):
        """DOS drop shadow: keep the glyphs underneath, darken their colours.

        Rows from `shadow_floor` down are bars that stay readable: a dialog
        as tall as the frame would otherwise dim the status line beneath it.
        """
        bottom = self.h if self.shadow_floor is None else min(self.h, self.shadow_floor)
        for yy in range(max(0, y), min(bottom, y + h)):
            row = self.cells[yy]
            for xx in range(max(0, x), min(self.w, x + w)):
                ch, _fg, _bg, _b = row[xx]
                row[xx] = (ch, theme.SHADOW, theme.BLACK, False)

    def image(self, x: int, y: int, w: int, h: int, payload: str, spill: int = 0, *, mask=None) -> bool:
        """Overlay a sixel `payload` with its top-left pixel in cell (x, y), painting w by h cells.

        Register it after the cells it floats over: anything drawn across
        those cells later in the frame hides it again. `spill` counts rows
        below the painted ones that the image data still reaches with
        transparent pixels; they need no repainting, but an image touching
        the last row would scroll the terminal, so such an overlay is refused.
        With `mask`, later cell changes hide only those cells: the callback
        receives their relative (column, row) pairs and returns a replacement
        payload with the same bounds, or None when nothing remains visible.
        """
        if w < 1 or h < 1 or x < 0 or y < 0 or x + w > self.w or y + h + max(0, spill) >= self.h:
            return False
        if mask is not None:
            self._image_masks[len(self.images)] = mask
        self.images.append((x, y, w, h, payload, self._under(x, y, w, h)))
        return True

    def _under(self, x, y, w, h):
        return tuple(tuple(self.cells[yy][x:x + w]) for yy in range(y, y + h))

    # ------------------------------------------------------------ output
    def _sgr(self, fg, bg, bold) -> str:
        if self.truecolor:
            return "%s[%s38;2;%d;%d;%d;48;2;%d;%d;%dm" % (ESC, "1;" if bold else "22;", fg[0], fg[1], fg[2], bg[0], bg[1], bg[2])
        return "%s[%s38;5;%d;48;5;%dm" % (ESC, "1;" if bold else "22;", rgb256(fg), rgb256(bg))

    def flush(self, force: bool = False):
        out = []
        full = force or not self.prev or len(self.prev) != self.h or len(self.prev[0]) != self.w
        # Small overlays drawn over later stay hidden. Larger raster layers
        # can mask changed cells so a popup leaves the surrounding plot intact.
        images = []
        for index, img in enumerate(self.images):
            under = self._under(*img[:4])
            if under == img[5]:
                images.append(img)
            elif index in self._image_masks:
                hidden = tuple((col, row) for row, (current, previous) in enumerate(zip(under, img[5]))
                               for col, (cell, old) in enumerate(zip(current, previous)) if cell != old)
                payload = self._image_masks[index](hidden)
                if payload is not None:
                    images.append((*img[:4], payload, under))
        # Identical sprites can be registered by co-located aircraft. Only
        # their last paint contributes to the stack; retaining earlier
        # copies makes an unchanged overlap appear to reverse every frame.
        last_image = {img[:5]: index for index, img in enumerate(images)}
        images = [img for index, img in enumerate(images) if last_image[img[:5]] == index]
        # Rewrite cells under overlays that went away to erase their pixels.
        keys = {img[:5] for img in images}
        erase = {}
        for img in self._shown:
            if img[:5] not in keys:
                for yy in range(img[1], img[1] + img[3]):
                    erase.setdefault(yy, set()).update(range(img[0], img[0] + img[2]))
        runs = []
        snapshot = []
        last_attr = None
        for y in range(self.h):
            row = self.cells[y]
            prow = None if full else self.prev[y]
            stale = erase.get(y, ())
            # Compare whole rows in C. Removed overlays still require an
            # explicit rewrite even when the underlying text is unchanged.
            if not stale and row == prow:
                snapshot.append(prow)
                continue
            snapshot.append(row.copy())
            x = 0
            while x < self.w:
                if prow is not None and row[x] == prow[x] and x not in stale:
                    x += 1
                    continue
                # start of a changed run
                out.append("%s[%d;%dH" % (ESC, y + 1, x + 1))
                start = x
                while x < self.w and (prow is None or row[x] != prow[x] or x in stale):
                    ch, fg, bg, bold = row[x]
                    attr = (fg, bg, bold)
                    if attr != last_attr:
                        out.append(self._sgr(fg, bg, bold))
                        last_attr = attr
                    out.append(ch)
                    x += 1
                runs.append((y, start, x))
        shown = {img[:5]: i for i, img in enumerate(self._shown)}
        repaint = [full or img[:5] not in shown
                   or any(img[1] <= ry < img[1] + img[3] and rx0 < img[0] + img[2] and rx1 > img[0]
                          for ry, rx0, rx1 in runs)
                   for img in images]
        # An unchanged image can move above another without changing cells
        # or payload. Restore those reversed overlaps in the new draw order.
        # A repaint also puts the image above every later overlapping image,
        # so propagate that repaint through the remaining stack.
        old_order = [shown.get(img[:5], -1) for img in images]
        for i, (x, y, w, h, _, _) in enumerate(images):
            for j in range(i + 1, len(images)):
                if repaint[i] or old_order[i] > old_order[j]:
                    jx, jy, jw, jh = images[j][:4]
                    if jx < x + w and jx + jw > x and jy < y + h and jy + jh > y:
                        repaint[j] = True
        for (x, y, w, h, payload, _), again in zip(images, repaint):
            if again:
                out.append("%s[%d;%dH%s" % (ESC, y + 1, x + 1, payload))
        self._shown = images
        if out:
            # A large Sixel frame can span several terminal reads. Keep
            # the previous picture visible while its cells are erased and
            # repainted on terminals supporting synchronized updates (Foot).
            if self.sixel and any(repaint):
                out.insert(0, ESC + "[?2026h")
                out.append(ESC + "[?2026l")
            self.out.write("".join(out))
            self.out.flush()
        self.prev = snapshot

    def dump_text(self) -> str:
        """Plain-text rendering of the current frame (for tests and screenshots)."""
        return "\n".join("".join(c[0] for c in row).rstrip() for row in self.cells)
