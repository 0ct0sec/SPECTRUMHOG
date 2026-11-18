# SPDX-License-Identifier: GPL-3.0-or-later
"""A 296x128 black and white picture for the Badger 2040 W's e-paper.

Drawing works in tones from 0.0 (black) to 1.0 (white). Text, lines and
frames are written black or white. Plot areas (a waterfall, a meter) keep
fractional tones and are dithered when the picture is finished, so a
gradient survives on a display with two shades.

The picture is dark, like the terminal: white on black, with inverse bars.
The terminal's colour themes do not reach the badge.
"""
from __future__ import annotations

import struct
import zlib

import numpy as np

WIDTH, HEIGHT = 296, 128
CELL_W, CELL_H = 6, 8               # the 5x7 font's cell; a descender uses the eighth row
COLUMNS, ROWS = WIDTH // CELL_W, HEIGHT // CELL_H

BLACK, WHITE = 0.0, 1.0
FORMAT = "mono-y"                   # what pack() produces; the badge names the format it shows

# The customary 5x7 LCD character set, one byte per column, bit 0 at the top;
# bit 7 is the descender row. Codes 0x20 to 0x7E.
_ASCII = """
00 00 00 00 00|00 00 5F 00 00|00 07 00 07 00|14 7F 14 7F 14|24 2A 7F 2A 12|23 13 08 64 62|36 49 56 20 50|00 08 07 03 00
00 1C 22 41 00|00 41 22 1C 00|2A 1C 7F 1C 2A|08 08 3E 08 08|00 80 70 30 00|08 08 08 08 08|00 00 60 60 00|20 10 08 04 02
3E 51 49 45 3E|00 42 7F 40 00|72 49 49 49 46|21 41 49 4D 33|18 14 12 7F 10|27 45 45 45 39|3C 4A 49 49 31|41 21 11 09 07
36 49 49 49 36|46 49 49 29 1E|00 00 14 00 00|00 40 34 00 00|00 08 14 22 41|14 14 14 14 14|00 41 22 14 08|02 01 59 09 06
3E 41 5D 59 4E|7C 12 11 12 7C|7F 49 49 49 36|3E 41 41 41 22|7F 41 41 41 3E|7F 49 49 49 41|7F 09 09 09 01|3E 41 41 51 73
7F 08 08 08 7F|00 41 7F 41 00|20 40 41 3F 01|7F 08 14 22 41|7F 40 40 40 40|7F 02 1C 02 7F|7F 04 08 10 7F|3E 41 41 41 3E
7F 09 09 09 06|3E 41 51 21 5E|7F 09 19 29 46|26 49 49 49 32|03 01 7F 01 03|3F 40 40 40 3F|1F 20 40 20 1F|3F 40 38 40 3F
63 14 08 14 63|03 04 78 04 03|61 59 49 4D 43|00 7F 41 41 41|02 04 08 10 20|00 41 41 41 7F|04 02 01 02 04|40 40 40 40 40
00 03 07 08 00|20 54 54 78 40|7F 28 44 44 38|38 44 44 44 28|38 44 44 28 7F|38 54 54 54 18|00 08 7E 09 02|18 A4 A4 9C 78
7F 08 04 04 78|00 44 7D 40 00|20 40 40 3D 00|7F 10 28 44 00|00 41 7F 40 00|7C 04 78 04 78|7C 08 04 04 78|38 44 44 44 38
FC 18 24 24 18|18 24 24 18 FC|7C 08 04 04 08|48 54 54 54 24|04 04 3F 44 24|3C 40 40 20 7C|1C 20 40 20 1C|3C 40 30 40 3C
44 28 10 28 44|4C 90 90 90 7C|44 64 54 4C 44|00 08 36 41 00|00 00 77 00 00|00 41 36 08 00|02 01 02 04 02
"""
# The glyphs hog's text uses beyond ASCII.
_EXTRA = {
    "←": "08 1C 2A 08 08", "→": "08 08 2A 1C 08", "↑": "04 02 7F 02 04", "↓": "10 20 7F 20 10",
    "°": "00 07 05 07 00", "▲": "40 70 7C 70 40", "▼": "01 07 1F 07 01", "◆": "08 1C 3E 1C 08",
    "█": "7F 7F 7F 7F 7F", "▶": "7F 3E 1C 08 00", "·": "00 00 08 00 00", "♪": "30 78 3F 02 06",
    "✓": "10 20 10 08 04", "│": "00 00 FF 00 00", "─": "08 08 08 08 08", "┆": "00 00 55 00 00",
    "…": "40 00 40 00 40", "Δ": "60 58 46 58 60", "±": "44 44 5F 44 44", "•": "00 18 18 00 00",
    "×": "22 14 08 14 22", "—": "08 08 08 08 08", "–": "08 08 08 08 00", "’": "00 00 03 00 00",
}


def _glyph(columns: bytes) -> np.ndarray:
    bitmap = np.zeros((CELL_H, CELL_W), dtype=bool)
    for x, bits in enumerate(columns):
        for y in range(CELL_H):
            bitmap[y, x] = bool(bits & (1 << y))
    return bitmap


GLYPHS = {chr(0x20 + index): _glyph(bytes.fromhex(item))
          for index, item in enumerate(item for row in _ASCII.strip().splitlines() for item in row.split("|"))}
GLYPHS.update((char, _glyph(bytes.fromhex(columns))) for char, columns in _EXTRA.items())
assert len(GLYPHS) == 95 + len(_EXTRA)

# Ordered dither thresholds, 4x4 Bayer, tiled over the picture.
_BAYER = (np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], dtype=np.float32) + 0.5) / 16.0
_THRESHOLD = np.tile(_BAYER, (HEIGHT // 4 + 1, WIDTH // 4 + 1))[:HEIGHT, :WIDTH]


def text_width(text: str, scale: int = 1) -> int:
    return len(text) * CELL_W * scale


def fit(text: str, width: int, scale: int = 1) -> str:
    """The text, or as much of it as `width` pixels hold."""
    return text[:max(0, width // (CELL_W * scale))]


class Canvas:
    """Tones by pixel, and which pixels are to be dithered."""

    def __init__(self):
        self.tone = np.zeros((HEIGHT, WIDTH), dtype=np.float32)
        self.dither = np.zeros((HEIGHT, WIDTH), dtype=bool)

    # ------------------------------------------------------------ areas
    @staticmethod
    def _clip(x, y, w, h):
        x0, y0 = max(0, int(x)), max(0, int(y))
        x1, y1 = min(WIDTH, int(x) + int(w)), min(HEIGHT, int(y) + int(h))
        return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None

    def fill(self, x, y, w, h, tone, dither=False):
        box = self._clip(x, y, w, h)
        if box is not None:
            x0, y0, x1, y1 = box
            self.tone[y0:y1, x0:x1] = tone
            self.dither[y0:y1, x0:x1] = dither

    def shade(self, x, y, w, h):
        """Darken an area to a quarter of its tone: the drop shadow of an overlay."""
        box = self._clip(x, y, w, h)
        if box is not None:
            x0, y0, x1, y1 = box
            self.tone[y0:y1, x0:x1] *= 0.25
            self.dither[y0:y1, x0:x1] = True

    def invert(self, x, y, w, h):
        """Swap black and white in an area: a selected row."""
        box = self._clip(x, y, w, h)
        if box is not None:
            x0, y0, x1, y1 = box
            self.tone[y0:y1, x0:x1] = 1.0 - self.tone[y0:y1, x0:x1]

    def image(self, x, y, tones: np.ndarray):
        """Place an array of tones (rows by columns) as a dithered area."""
        rows, columns = tones.shape
        box = self._clip(x, y, columns, rows)
        if box is not None:
            x0, y0, x1, y1 = box
            self.tone[y0:y1, x0:x1] = tones[y0 - int(y):y1 - int(y), x0 - int(x):x1 - int(x)]
            self.dither[y0:y1, x0:x1] = True

    def stamp(self, x, y, mask: np.ndarray, tone=WHITE):
        """Paint the set pixels of a mask (rows by columns) in one tone; the others keep what they show."""
        rows, columns = mask.shape
        box = self._clip(x, y, columns, rows)
        if box is not None:
            x0, y0, x1, y1 = box
            part = mask[y0 - int(y):y1 - int(y), x0 - int(x):x1 - int(x)].astype(bool)
            self.tone[y0:y1, x0:x1][part] = tone
            self.dither[y0:y1, x0:x1][part] = False

    # ------------------------------------------------------------ lines
    def pixel(self, x, y, tone):
        if 0 <= x < WIDTH and 0 <= y < HEIGHT:
            self.tone[int(y), int(x)] = tone
            self.dither[int(y), int(x)] = False

    def hline(self, x, y, w, tone):
        self.fill(x, y, w, 1, tone)

    def vline(self, x, y, h, tone):
        self.fill(x, y, 1, h, tone)

    def dotted_h(self, x, y, w, tone, period=3):
        for column in range(int(x), int(x) + int(w), period):
            self.pixel(column, y, tone)

    def dotted_v(self, x, y, h, tone, period=3):
        for row in range(int(y), int(y) + int(h), period):
            self.pixel(x, row, tone)

    def line(self, x0, y0, x1, y1, tone):
        x0, y0, x1, y1 = (int(round(value)) for value in (x0, y0, x1, y1))
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        for step in range(steps + 1):
            self.pixel(x0 + round((x1 - x0) * step / steps), y0 + round((y1 - y0) * step / steps), tone)

    def rect(self, x, y, w, h, tone):
        self.hline(x, y, w, tone)
        self.hline(x, y + h - 1, w, tone)
        self.vline(x, y, h, tone)
        self.vline(x + w - 1, y, h, tone)

    def circle(self, cx, cy, radius, tone, period=1):
        """A circle outline; `period` above one leaves it dotted."""
        if radius <= 0:
            return
        steps = max(8, int(2 * np.pi * radius))
        for step in range(0, steps, period):
            angle = 2 * np.pi * step / steps
            self.pixel(int(round(cx + radius * np.cos(angle))), int(round(cy + radius * np.sin(angle))), tone)

    def frame(self, x, y, w, h, tone=WHITE):
        """A DOS double-line frame, three pixels thick."""
        self.rect(x, y, w, h, tone)
        self.rect(x + 2, y + 2, w - 4, h - 4, tone)

    def rule(self, x, y, w, tone=WHITE):
        """The double rule joining both sides of a frame at row y."""
        self.hline(x + 2, y, w - 4, tone)
        self.hline(x + 2, y + 2, w - 4, tone)
        self.pixel(x + 2, y + 1, BLACK)
        self.pixel(x + w - 3, y + 1, BLACK)

    # ------------------------------------------------------------- text
    def text(self, x, y, text, fg=WHITE, bg=None, scale=1, maxw=None):
        """Draw text in the 6x8 cell font; returns the x after it."""
        text = str(text)
        if maxw is not None:
            text = fit(text, maxw, scale)
        if not text:
            return int(x)
        mask = np.hstack([GLYPHS.get(char, GLYPHS["?"]) for char in text])
        if scale != 1:
            mask = np.repeat(np.repeat(mask, scale, axis=0), scale, axis=1)
        rows, columns = mask.shape
        box = self._clip(x, y, columns, rows)
        if box is not None:
            x0, y0, x1, y1 = box
            part = mask[y0 - int(y):y1 - int(y), x0 - int(x):x1 - int(x)]
            target = self.tone[y0:y1, x0:x1]
            flags = self.dither[y0:y1, x0:x1]
            if bg is not None:
                target[~part] = bg
                flags[~part] = False
            target[part] = fg
            flags[part] = False
        return int(x) + columns

    def text_right(self, right, y, text, fg=WHITE, bg=None, scale=1):
        """Text ending at `right`; returns where it starts."""
        start = int(right) - text_width(str(text), scale)
        self.text(start, y, text, fg, bg, scale)
        return start

    def text_centre(self, x, w, y, text, fg=WHITE, bg=None, scale=1):
        text = fit(str(text), w, scale)
        return self.text(int(x) + (int(w) - text_width(text, scale)) // 2, y, text, fg, bg, scale)

    # ----------------------------------------------------------- result
    def levels(self, invert: bool = False) -> np.ndarray:
        """The picture as 0 (black) and 1 (white), one byte per pixel."""
        levels = (self.tone >= np.where(self.dither, _THRESHOLD, 0.5)).astype(np.uint8)
        return 1 - levels if invert else levels


def pack(levels: np.ndarray) -> bytes:
    """The Badger 2040 W's own frame buffer layout ("mono-y").

    One bit per pixel, a set bit white, packed by column: the byte of pixel
    (x, y) is x * height / 8 + y / 8 and its bit is 7 - y % 8. The badge
    copies the bytes into its display buffer unchanged.
    """
    rows, columns = levels.shape
    if rows % 8:
        raise ValueError("height must be a multiple of eight")
    return np.packbits(np.ascontiguousarray(levels.T) != 0, axis=1).tobytes()


def unpack(data: bytes, width: int = WIDTH, height: int = HEIGHT) -> np.ndarray:
    if len(data) != width * height // 8:
        raise ValueError("packed picture has the wrong size")
    return np.unpackbits(np.frombuffer(data, dtype=np.uint8).reshape(width, height // 8), axis=1).T.copy()


def png(levels: np.ndarray, scale: int = 1) -> bytes:
    """The picture as a greyscale PNG file, for tests, bench notes and eyes."""
    image = (np.repeat(np.repeat(levels, scale, axis=0), scale, axis=1) * 255).astype(np.uint8)
    rows, columns = image.shape
    raw = b"".join(b"\x00" + image[row].tobytes() for row in range(rows))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", columns, rows, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
