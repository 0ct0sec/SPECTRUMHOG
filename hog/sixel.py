# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Sixel encoder for small transparent overlays such as map markers.

A terminal that answers primary device attributes with feature 4 draws
sixel graphics at the cursor. Index 0 is left unpainted, so whatever the
cells underneath show stays visible around the shape.
"""
import numpy as np

ESC = "\x1b"
BAND = 6    # pixel rows per sixel character


def rows_covered(levels, cell_height):
    """Terminal rows an encoded image occupies: whole bands, rounded up."""
    bands = -(-len(levels) // BAND)
    return -(-bands * BAND // cell_height)


def encode(levels, palette):
    """DCS string painting `levels`, a (rows, columns) array of palette indices.

    `palette` holds the RGB tuples for indices 1 and up. Transparent
    background (P2 = 1) keeps the existing cell content where the index is 0.
    The data always ends on a band boundary; the terminal draws every band
    it receives regardless of the declared height.
    """
    levels = np.asarray(levels, dtype=np.uint8)
    height, width = levels.shape
    out = [ESC + 'P0;1;0q"1;1;%d;%d' % (width, height)]
    for i, (r, g, b) in enumerate(palette, 1):
        out.append("#%d;2;%d;%d;%d" % (i, round(r * 100 / 255), round(g * 100 / 255), round(b * 100 / 255)))
    for top in range(0, height, BAND):
        band = levels[top:top + BAND]
        row_bits = (1 << np.arange(len(band), dtype=np.uint8))[:, None]
        # Large plots share a palette across many traces, but each band
        # usually paints only a small part of it. Visit its actual inks.
        for i in np.unique(band):
            if i == 0 or i > len(palette):
                continue
            hits = band == i
            bits = np.bitwise_or.reduce(hits * row_bits, axis=0)
            out.append("#%d%s$" % (i, _runs(bits)))
        if top + BAND < height:
            out.append("-")
    out.append(ESC + "\\")
    return "".join(out)


def _runs(bits):
    """Run-length encode one colour of a band; trailing blanks are dropped."""
    last = np.flatnonzero(bits)
    if not len(last):
        return ""
    bits = bits[:last[-1] + 1]
    edges = np.flatnonzero(bits[1:] != bits[:-1]) + 1
    starts = np.concatenate(([0], edges))
    ends = np.concatenate((edges, [len(bits)]))
    pieces = []
    for start, end in zip(starts, ends):
        char = chr(63 + int(bits[start]))
        count = int(end - start)
        pieces.append("!%d%s" % (count, char) if count > 3 else char * count)
    return "".join(pieces)
