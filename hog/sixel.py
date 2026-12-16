# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Sixel encoder for small transparent overlays such as map markers.

A terminal that answers primary device attributes with feature 4 draws
sixel graphics at the cursor. Index 0 is left unpainted, so whatever the
cells underneath show stays visible around the shape.
"""
import re
from functools import lru_cache

import numpy as np

ESC = "\x1b"
BAND = 6    # pixel rows per sixel character
_SIXEL_BYTES = bytes.maketrans(bytes(range(64)), bytes(range(63, 127)))
_LONG_RUN = re.compile(rb"(.)\1{3,}")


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
    out.append("-".join(_band(levels[top:top + BAND].tobytes(), width, len(palette))
                        for top in range(0, height, BAND)))
    out.append(ESC + "\\")
    return "".join(out)


@lru_cache(maxsize=256)
def _band(data, width, colours):
    """Reuse unchanged bands as the waterfall scrolls. Inks are palette indices."""
    if not width:
        return ""
    band = np.frombuffer(data, dtype=np.uint8).reshape(-1, width)
    inks = np.flatnonzero(np.bincount(band.ravel(), minlength=256)[1:colours + 1]) + 1
    if len(inks) > len(band):
        # Pack every colour in six passes, instead of rescanning the band
        # for each ink. Column indices are unique within each source row.
        columns = np.arange(width)
        planes = np.zeros((int(band.max()) + 1, width), dtype=np.uint8)
        for dy, row in enumerate(band):
            planes[row, columns] |= 1 << dy
        return "".join("#%d%s$" % (i, _runs(planes[i])) for i in inks)
    row_bits = (1 << np.arange(len(band), dtype=np.uint8))[:, None]
    return "".join("#%d%s$" % (i, _runs(np.bitwise_or.reduce((band == i) * row_bits, axis=0)))
                   for i in inks)


def _runs(bits):
    """Run-length encode one colour of a band; trailing blanks are dropped."""
    raw = bits.tobytes().rstrip(b"\0")
    body = raw.lstrip(b"\0")
    leading = len(raw) - len(body)
    prefix = "!%d?" % leading if leading > 3 else "?" * leading
    # Translate and scan in C; only compressed runs need Python formatting.
    # Sparse traces also avoid scanning their often long blank left margin.
    packed = _LONG_RUN.sub(lambda match: b"!%d%s" % (len(match[0]), match[1]),
                           body.translate(_SIXEL_BYTES))
    return prefix + packed.decode("ascii")
