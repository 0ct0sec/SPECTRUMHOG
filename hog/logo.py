# SPDX-License-Identifier: GPL-3.0-or-later
"""The SPECTRUMHOG mark: a three-eyed hog in the lotus position.

The picture is the project's own logo and is kept as its pixels, in
hog/data/logo.png: two tones, the ground and the hog. NOTICE says where it
came from, and ``tools/make_logo.py --from`` takes another. Every place
that shows the mark draws it from those pixels at its own size:

- a terminal with sixel graphics gets them as a picture with smooth edges
  (``raster`` and ``palette``), in the theme's text colour;
- other terminals get sextant cells, six pixels to a cell (``cells``);
- the badge and its launcher icon get the two tones (``bitmap``, ``icon``).

The badge app (badger/spectrumhog.py) is one file on the badge and carries
the bitmap of its start screen as runs (``runs``). tools/make_logo.py
writes that block and the icon file; the tests keep them all alike.
"""
from __future__ import annotations

import math
import struct
import zlib
from functools import lru_cache
from pathlib import Path

import numpy as np

from .graphics import sextant

ART = Path(__file__).resolve().parent / "data" / "logo.png"
GROUND, HOG = 0, 1
FILE_COLOURS = ((14, 12, 20), (236, 230, 240))                  # the tones in a picture viewer

SHADES = 4                          # steps of coverage along an edge of the smooth picture
CONTOURS = 24                       # positions on the About panel's colour wheel
CELL_ASPECT = 2.0                   # a terminal cell's height over its width, where the terminal does not say
BADGE_BOX = (120, 100)              # the room for the mark on the badge's start screen, width by height
ICON_SIZE = 52                      # Badger OS draws a launcher icon this size
ICON_BOX = (44, 36)                 # the room for the mark on that icon

_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


def encode_png(tones, colours=FILE_COLOURS) -> bytes:
    """The tones as a PNG file with a palette: the form the picture is kept in."""
    tones = np.asarray(tones, dtype=np.uint8)
    rows, columns = tones.shape
    raw = np.hstack([np.zeros((rows, 1), dtype=np.uint8), tones]).tobytes()     # no filter on any row
    return (_SIGNATURE + _chunk(b"IHDR", struct.pack(">IIBBBBB", columns, rows, 8, 3, 0, 0, 0))
            + _chunk(b"PLTE", bytes(value for colour in colours for value in colour))
            + _chunk(b"IDAT", zlib.compress(raw, 9)) + _chunk(b"IEND", b""))


def decode_png(data: bytes) -> np.ndarray:
    """The tones of a file ``encode_png`` wrote.

    Not a PNG reader: it takes eight bits a pixel, a palette and rows
    without a filter, and refuses the rest.
    """
    if data[:8] != _SIGNATURE:
        raise ValueError("not a PNG file")
    at, header, packed = 8, None, []
    while at + 8 <= len(data):
        length, tag = struct.unpack(">I4s", data[at:at + 8])
        body = data[at + 8:at + 8 + length]
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            packed.append(body)
        at += 12 + length
    if header is None or header[2:] != (8, 3, 0, 0, 0):
        raise ValueError("not a picture that tools/make_logo.py wrote")
    columns, rows = header[:2]
    raw = np.frombuffer(zlib.decompress(b"".join(packed)), dtype=np.uint8)
    if raw.size != rows * (columns + 1) or raw.reshape(rows, columns + 1)[:, 0].any():
        raise ValueError("not a picture that tools/make_logo.py wrote")
    return raw.reshape(rows, columns + 1)[:, 1:]


def check(tones) -> str:
    """Why `tones` cannot be the mark, or "" when it can."""
    tones = np.asarray(tones)
    if tones.ndim != 2 or not set(np.unique(tones)) <= {GROUND, HOG}:
        return "the picture needs exactly two tones: ground and hog"
    if not (tones == HOG).any():
        return "the picture has no hog"
    lit = tones != GROUND
    if not (lit[0].any() and lit[-1].any() and lit[:, 0].any() and lit[:, -1].any()):
        return "the picture has an empty margin"
    return ""


@lru_cache(maxsize=1)
def art() -> np.ndarray:
    """The picture's tones, rows by columns: 0 ground, 1 hog."""
    tones = decode_png(ART.read_bytes()).copy()
    problem = check(tones)
    if problem:
        raise ValueError("%s: %s" % (ART, problem))
    tones.setflags(write=False)
    return tones


def aspect() -> float:
    """The picture's width over its height."""
    rows, columns = art().shape
    return columns / rows


def fit(width: int, height: int) -> tuple:
    """The largest size, width by height, at which the mark stands whole in a box."""
    wide = aspect()
    if width / wide <= height:
        return width, max(1, round(width / wide))
    return max(1, round(height * wide)), height


def _between(sums: np.ndarray, edges: np.ndarray, axis: int) -> np.ndarray:
    """Running sums along `axis`, read between whole pixels at `edges`."""
    whole = np.minimum(edges.astype(int), sums.shape[axis] - 2)
    low, high = np.take(sums, whole, axis=axis), np.take(sums, whole + 1, axis=axis)
    return low + (high - low) * (edges - whole).reshape([-1, 1] if axis == 0 else [1, -1])


def _covered(lit: np.ndarray, height: int, width: int) -> np.ndarray:
    """The share of each pixel of a `height` by `width` picture that `lit` covers when stretched over it.

    A box filter, done on running sums: between pixel edges the sum of a
    picture of flat pixels is a straight line, so reading it at the new
    edges and taking differences is exact, at any size, larger or smaller.
    """
    sums = np.zeros((lit.shape[0] + 1, lit.shape[1] + 1))
    sums[1:, 1:] = lit.cumsum(axis=0).cumsum(axis=1)
    sums = _between(sums, np.linspace(0.0, lit.shape[0], height + 1), 0)
    sums = _between(sums, np.linspace(0.0, lit.shape[1], width + 1), 1)
    return np.diff(np.diff(sums, axis=0), axis=1) * (height * width / lit.size)


@lru_cache(maxsize=16)
def share(height: int, width: int) -> np.ndarray:
    """How much of each pixel of a `height` by `width` picture the hog covers: 0 to 1."""
    result = _covered(art() == HOG, height, width)
    result.setflags(write=False)
    return result


@lru_cache(maxsize=16)
def tones(height: int, width: int) -> np.ndarray:
    """Keep the thin outlines when the mark is smaller than 60 pixels.

    A stroke is about 1/60 of the drawing. Below that size a stroke
    centred on a pixel boundary covers less than half of either pixel.
    """
    threshold = min(0.5, max(0.2, min(height, width) / 120))
    result = (share(height, width) >= threshold).astype(np.uint8) * HOG
    result.setflags(write=False)
    return result


# ------------------------------------------------------------ the terminal
def columns(rows: int, cell_px=None) -> int:
    """The terminal columns that a mark `rows` high takes."""
    tall = cell_px[1] / cell_px[0] if cell_px else CELL_ASPECT
    return max(1, math.ceil(rows * tall * aspect() - 1e-9))


@lru_cache(maxsize=8)
def cells(rows: int, cols: int) -> tuple:
    """The mark for a terminal without pictures: rows of sextant glyphs, six pixels to a cell."""
    blocks = tones(rows * 3, cols * 2).reshape(rows, 3, cols, 2).transpose(0, 2, 1, 3).reshape(rows, cols, 6)
    masks = ((blocks == HOG) * (1 << np.arange(6))).sum(axis=2)
    return tuple("".join(sextant(int(mask)) for mask in row) for row in masks)


def raster(height: int, width: int) -> np.ndarray:
    """The picture with smooth edges, as indices into ``palette``; 0 leaves the ground as it is.

    An edge pixel is drawn in the shade of how much of it the hog covers.
    """
    return np.rint(np.clip(share(height, width), 0.0, 1.0) * SHADES).astype(np.uint8)


def palette(ground, hog) -> list:
    """The colours ``raster`` counts from 1: the hog's, in shades up from the ground."""
    return [tuple(round(base + (channel - base) * step / SHADES) for base, channel in zip(ground, hog))
            for step in range(1, SHADES + 1)]


@lru_cache(maxsize=4)
def contours(height: int, width: int) -> np.ndarray:
    """Map the drawing to a spiral of ink indices. Zero keeps the theme's ink.

    Two turns of colour around the halo, with adjacent rings a third
    of a cycle apart. Leave the face still except for the third eye.
    The same field colours whole sextants or individual Sixel pixels.
    """
    y = (np.arange(height)[:, None] + 0.5) / height - 0.49
    x = (np.arange(width) + 0.5) / width - 0.5
    radius = np.hypot(x, y)
    phase = 4 * radius + np.arctan2(y, x) / math.pi
    inks = 1 + ((phase % 1) * CONTOURS).astype(np.uint8)
    eye = (np.abs(x) < 0.09) & (y > -0.19) & (y < -0.10)
    inks[(radius < 0.275) & ~eye] = 0
    inks.setflags(write=False)
    return inks


# ------------------------------------------------------------ the badge
def bitmap(height: int, width=None) -> np.ndarray:
    """The mark in two tones, 0 dark and 1 lit, `height` pixels high and in proportion wide."""
    return (tones(height, round(height * aspect()) if width is None else width) != GROUND).astype(np.uint8)


def badge_bitmap() -> np.ndarray:
    """The mark as the badge's start screen draws it."""
    width, height = fit(*BADGE_BOX)
    return bitmap(height, width)


def runs(picture) -> bytes:
    """A two-tone picture as the badge app keeps it.

    For each row: the count of its lit runs, then each run's first column
    and its length. Every number is one byte, so the picture is at most
    255 pixels wide.
    """
    out = bytearray()
    for row in np.asarray(picture, dtype=np.uint8):
        edges = np.flatnonzero(np.diff(np.concatenate(([0], row, [0]))))
        out.append(len(edges) // 2)
        for first, after in zip(edges[::2], edges[1::2]):
            out += bytes((int(first), int(after - first)))
    return bytes(out)


def unruns(data: bytes, width: int, height: int) -> np.ndarray:
    """The picture that ``runs`` packed."""
    picture, at = np.zeros((height, width), dtype=np.uint8), 0
    for row in range(height):
        count, at = data[at], at + 1
        for _ in range(count):
            picture[row, data[at]:data[at] + data[at + 1]] = 1
            at += 2
    if at != len(data):
        raise ValueError("the runs do not end with the picture")
    return picture


def icon() -> np.ndarray:
    """The badge launcher's icon: the mark on a dark tile with cut corners, 0 black and 1 white.

    The launcher's page is white, so the tile carries the dark ground the
    mark is drawn for.
    """
    tile = np.ones((ICON_SIZE, ICON_SIZE), dtype=np.uint8)
    tile[2:-2, 2:-2] = 0
    for row, column in ((2, 2), (2, -3), (-3, 2), (-3, -3)):
        tile[row, column] = 1
    width, height = fit(*ICON_BOX)
    mark = tones(height, width)
    top, left = (ICON_SIZE - mark.shape[0]) // 2, (ICON_SIZE - mark.shape[1]) // 2
    tile[top:top + mark.shape[0], left:left + mark.shape[1]] |= mark
    return tile
