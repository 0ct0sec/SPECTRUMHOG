# SPDX-License-Identifier: GPL-3.0-or-later
"""The SPECTRUMHOG mark: a hog whose raised bristles are the bars of a spectrum.

One bitmap, two tones. ``#`` is lit: white on the badge's dark picture, the
text colour in the terminal. The terminal draws it in half blocks, two
pixels to a cell; the badge draws it in whole pixels, scaled. The badge app
(badger/spectrumhog.py) is one file on the badge and carries its own copy of
``ROWS``; the tests keep the two alike. tools/make_logo.py draws the badge's
launcher icon from the same rows.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np

ROWS = (
    "................................",
    ".............##.................",
    ".............##.................",
    ".............##.................",
    ".......##....##.................",
    ".......##....##.##..............",
    ".......##....##.##......#.......",
    "....##.##....##.##.....##.......",
    ".#..##.##.##.##.##....###.......",
    "#.#.##.##.##.##.##....####......",
    ".#..#################.#####.....",
    ".#.#########################....",
    "..########################.##...",
    "..##############################",
    "..############################.#",
    "..##############################",
    "..##############################",
    "..#########################.....",
    "..########################......",
    "...#####################........",
    ".....##..##.....##..##..........",
    ".....##..##.....##..##..........",
    ".....##..##.....##..##..........",
    "................................",
)
WIDTH, HEIGHT = len(ROWS[0]), len(ROWS)
ICON_SIZE = 52                      # Badger OS draws a launcher icon this size


def pixels(scale: int = 1) -> np.ndarray:
    """The mark as rows by columns of 0 (dark) and 1 (lit), each pixel `scale` wide and high."""
    art = np.array([[char == "#" for char in row] for row in ROWS], dtype=np.uint8)
    return np.repeat(np.repeat(art, scale, axis=0), scale, axis=1)


@lru_cache(maxsize=1)
def half_blocks() -> tuple:
    """The mark as terminal rows of half blocks, without its blank margin rows.

    A cell holds two pixels, one above the other, so the rows are paired
    from the first lit one: an odd offset would cut every bar's top in half.
    """
    art = pixels()
    lit = np.flatnonzero(art.any(axis=1))
    art = art[lit[0]:lit[-1] + 1]
    if len(art) % 2:
        art = np.vstack([art, np.zeros((1, WIDTH), dtype=np.uint8)])
    glyphs = " ▄▀█"                 # by (upper pixel, lower pixel)
    return tuple("".join(glyphs[2 * upper + lower] for upper, lower in zip(art[row], art[row + 1]))
                 for row in range(0, len(art), 2))


def icon() -> np.ndarray:
    """The badge launcher's icon: the mark on a dark tile with cut corners, 0 black and 1 white.

    The launcher's page is white, so the tile carries the dark ground the
    mark is drawn for.
    """
    tile = np.ones((ICON_SIZE, ICON_SIZE), dtype=np.uint8)
    tile[2:-2, 2:-2] = 0
    for row, column in ((2, 2), (2, -3), (-3, 2), (-3, -3)):
        tile[row, column] = 1
    art = pixels()
    lit = np.flatnonzero(art.any(axis=1))
    art = art[lit[0]:lit[-1] + 1]
    top, left = (ICON_SIZE - len(art)) // 2, (ICON_SIZE - WIDTH) // 2
    tile[top:top + len(art), left:left + WIDTH] |= art
    return tile
