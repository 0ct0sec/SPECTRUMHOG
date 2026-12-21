# SPDX-License-Identifier: GPL-3.0-or-later
"""Solid terminal graphics: native-pixel lines with a sextant fallback alphabet."""
import math
from functools import lru_cache

import numpy as np

from . import sixel, theme

_STEPS = 4


def sextant(mask):
    """Solid glyph for a 2-by-3 mask, from top-left to bottom-right."""
    if mask == 0:
        return " "
    if mask == 63:
        return "█"
    if mask == 21:
        return "▌"
    if mask == 42:
        return "▐"
    return chr(0x1FB00 + mask - 1 - (mask > 21) - (mask > 42))


def shades(colors, steps=_STEPS):
    """Deduplicated palette of coverage shades, including each full ink."""
    if steps < 1:
        raise ValueError("Coverage steps must be positive")
    return tuple(dict.fromkeys(
        tuple(round(bg + (channel - bg) * level / steps)
              for bg, channel in zip(theme.BG, color))
        for color in colors for level in range(1, steps + 1)))


@lru_cache(maxsize=2)
def _palette_lookup(palette, background):
    """Reuse coverage ramps across frames without retaining any canvases."""
    inks = np.asarray(palette, dtype=float)

    @lru_cache(maxsize=512)
    def lookup(color):
        targets = np.asarray([
            [bg + (channel - bg) * level / _STEPS
             for bg, channel in zip(background, color)]
            for level in range(1, _STEPS + 1)])
        indices = np.argmin(((targets[:, None] - inks) ** 2).sum(axis=2), axis=1) + 1
        ramp = np.concatenate(([0], indices)).astype(np.uint8)
        # Preserve stronger coverage where two pieces of the same line
        # meet; drawing the next rounded cap must not dim the old one.
        ranks = np.zeros(256, dtype=np.uint8)
        for level, index in enumerate(ramp[1:], 1):
            ranks[index] = level
        ramp.flags.writeable = ranks.flags.writeable = False
        return ramp, ranks

    return lookup


class Raster:
    """Transparent indexed canvas; coordinates locate native pixel edges.

    Lines have rounded caps and four coverage levels. Only their clipped
    bounding rectangle is sampled, with pixel centres at half coordinates.
    """

    def __init__(self, width, height, palette):
        self.palette = tuple(tuple(color) for color in palette)
        if not 1 <= len(self.palette) <= 255:
            raise ValueError("Raster needs between 1 and 255 palette colors")
        if width < 0 or height < 0:
            raise ValueError("Raster dimensions cannot be negative")
        self.levels = np.zeros((height, width), dtype=np.uint8)
        self._lookup = _palette_lookup(self.palette, theme.BG)

    def _ramp(self, color):
        return self._lookup(tuple(color))

    def line(self, x0, y0, x1, y1, color, width=1.5):
        if width <= 0 or not all(math.isfinite(value) for value in (x0, y0, x1, y1, width)):
            return
        height, columns = self.levels.shape
        reach = width / 2 + .5
        left = max(0, math.floor(min(x0, x1) - reach))
        right = min(columns, math.ceil(max(x0, x1) + reach))
        top = max(0, math.floor(min(y0, y1) - reach))
        bottom = min(height, math.ceil(max(y0, y1) + reach))
        if left >= right or top >= bottom:
            return
        xx = np.arange(left, right, dtype=float)[None, :] + .5
        yy = np.arange(top, bottom, dtype=float)[:, None] + .5
        dx, dy = x1 - x0, y1 - y0
        length = dx * dx + dy * dy
        along = ((xx - x0) * dx + (yy - y0) * dy) / length if length else 0
        if length:
            np.maximum(along, 0, out=along)
            np.minimum(along, 1, out=along)
        distance = np.hypot(xx - (x0 + along * dx), yy - (y0 + along * dy))
        coverage = reach - distance
        np.maximum(coverage, 0, out=coverage)
        np.minimum(coverage, 1, out=coverage)
        coverage = np.rint(coverage * _STEPS).astype(np.uint8)
        target = self.levels[top:bottom, left:right]
        ramp, ranks = self._ramp(color)
        paint = (coverage > 0) & (coverage >= ranks[target])
        target[paint] = ramp[coverage[paint]]

    def dot(self, x, y, color, width=1.5):
        self.line(x, y, x, y, color, width)

    def lines(self, segments, width=1.5):
        """Paint ordered short segments with one shared stroke width.

        Each segment is (x0, y0, x1, y1, color). Sampling batches avoids
        dispatching dozens of small NumPy operations for every spectrum bin;
        compositing still follows segment order, including rounded joins.
        """
        if width <= 0 or not math.isfinite(width):
            return
        height, columns = self.levels.shape
        reach = width / 2 + .5
        # A typical 124-column isometric ridge fits in a single batch.
        batch_size = 256
        for start in range(0, len(segments), batch_size):
            batch = segments[start:start + batch_size]
            geometry = np.asarray([segment[:4] for segment in batch], dtype=float)
            x0, y0, x1, y1 = geometry.T
            if not np.isfinite(geometry).all():
                for segment in batch:
                    self.line(*segment, width=width)
                continue
            left = np.clip(np.floor(np.minimum(x0, x1) - reach), 0, columns).astype(int)
            right = np.clip(np.ceil(np.maximum(x0, x1) + reach), 0, columns).astype(int)
            top = np.clip(np.floor(np.minimum(y0, y1) - reach), 0, height).astype(int)
            bottom = np.clip(np.ceil(np.maximum(y0, y1) + reach), 0, height).astype(int)
            widths, heights = np.maximum(0, right - left), np.maximum(0, bottom - top)
            sizes = widths * heights
            total = int(sizes.sum())
            if total > 65536:
                # Steep, noisy traces can exceed the pixel budget even
                # with short segments. Keep batching their smaller runs.
                if len(batch) > 64:
                    mid = len(batch) // 2
                    self.lines(batch[:mid], width)
                    self.lines(batch[mid:], width)
                    continue
                # Long diagonals are cheaper to sample individually, without
                # allocating coordinates for many large rectangles together.
                for segment in batch:
                    self.line(*segment, width=width)
                continue
            if not total:
                continue
            ends = sizes.cumsum()
            owner = np.repeat(np.arange(len(batch)), sizes)
            offset = np.arange(total) - np.repeat(ends - sizes, sizes)
            col = left[owner] + offset % widths[owner]
            row = top[owner] + offset // widths[owner]
            xx, yy = col + .5, row + .5
            dx, dy = (x1 - x0)[owner], (y1 - y0)[owner]
            ax, ay = x0[owner], y0[owner]
            length = dx * dx + dy * dy
            along = np.zeros(total)
            np.divide((xx - ax) * dx + (yy - ay) * dy, length,
                      out=along, where=length != 0)
            np.maximum(along, 0, out=along)
            np.minimum(along, 1, out=along)
            coverage = reach - np.hypot(xx - (ax + along * dx), yy - (ay + along * dy))
            np.maximum(coverage, 0, out=coverage)
            np.minimum(coverage, 1, out=coverage)
            coverage = np.rint(coverage * _STEPS).astype(np.uint8)
            self._composite(batch, owner, row, col, coverage)

    def _composite(self, batch, owner, row, col, coverage):
        """Group strokes by pixel, preserving draw order at crossings and joins."""
        hits = np.flatnonzero(coverage)
        if not len(hits):
            return
        positions = row[hits] * self.levels.shape[1] + col[hits]
        order = positions.argsort(kind="stable")
        positions, hits = positions[order], hits[order]
        canvas = self.levels.ravel()
        same = positions[1:] == positions[:-1]
        active = np.flatnonzero(np.concatenate(([True], ~same)))
        # A spectrum outline has a single ink. Only the strongest coverage
        # at each pixel matters, including where two rounded caps meet.
        color = batch[0][4]
        if all(segment[4] is color for segment in batch):
            ramp, ranks = self._ramp(color)
            pixels = positions[active]
            level = np.maximum.reduceat(coverage[hits], active)
            old = canvas[pixels]
            canvas[pixels] = np.where(level >= ranks[old], ramp[level], old)
            return

        # Paint each pixel's first stroke together, then only pixels with
        # a second stroke, and so on. Each pass sees the previous ink.
        ramps, ranks = zip(*(self._ramp(segment[4]) for segment in batch))
        ramps, ranks = np.asarray(ramps), np.asarray(ranks)
        more = np.concatenate((same, [False]))
        while len(active):
            pixels = positions[active]
            stroke = hits[active]
            ink, level = owner[stroke], coverage[stroke]
            old = canvas[pixels]
            canvas[pixels] = np.where(level >= ranks[ink, old], ramps[ink, level], old)
            active = active[more[active]] + 1

    def clear(self, x0, y0, x1, y1):
        """Clear an integer rectangle with exclusive right and bottom edges."""
        height, width = self.levels.shape
        left, top = max(0, int(x0)), max(0, int(y0))
        right, bottom = min(width, int(x1)), min(height, int(y1))
        if left < right and top < bottom:
            self.levels[top:bottom, left:right] = 0

    def draw(self, scr, x, y, cell_px, hidden=()):
        """Register after text, with holes for relative `hidden` cells.

        Offscreen cells are cropped away. False means the visible image
        would touch the terminal's scrolling row; an empty image succeeds.
        The caller can keep solid text pixels as a fallback when refused.
        """
        cw, ch = cell_px
        height, width = self.levels.shape
        if cw < 1 or ch < 1 or width % cw or height % ch:
            raise ValueError("Raster dimensions must contain whole terminal cells")
        left, top = max(0, -x), max(0, -y)
        right, bottom = min(width // cw, scr.w - x), min(height // ch, scr.h - y)
        if left >= right or top >= bottom:
            return True
        levels = self.levels[top * ch:bottom * ch, left * cw:right * cw]
        hidden = tuple((col - left, row - top) for col, row in hidden
                       if left <= col < right and top <= row < bottom)
        if hidden:
            levels = levels.copy()
            for col, row in hidden:
                levels[row * ch:(row + 1) * ch, col * cw:(col + 1) * cw] = 0
        ys = np.flatnonzero(levels.any(axis=1))
        if not len(ys):
            return True
        xs = np.flatnonzero(levels.any(axis=0))
        c0, c1 = int(xs[0]) // cw, int(xs[-1]) // cw + 1
        r0, r1 = int(ys[0]) // ch, int(ys[-1]) // ch + 1
        painted_rows = int(ys[-1]) + 1 - r0 * ch
        bands_height = -(-painted_rows // sixel.BAND) * sixel.BAND
        crop = levels[r0 * ch:min(r0 * ch + bands_height, len(levels)), c0 * cw:c1 * cw]
        if len(crop) < bands_height:
            crop = np.pad(crop, ((0, bands_height - len(crop)), (0, 0)))
        cols, rows = c1 - c0, r1 - r0
        ix, iy = x + left + c0, y + top + r0
        spill = max(0, sixel.rows_covered(crop, ch) - rows)
        if iy + rows + spill >= scr.h:
            return False
        # Keep this frame immutable even if the caller reuses the canvas.
        # Later panels and shadows cut holes without hiding the whole chart.
        crop = crop.copy()

        @lru_cache(maxsize=1)
        def mask(cells):
            masked = crop.copy()
            for col, row in cells:
                masked[row * ch:(row + 1) * ch, col * cw:(col + 1) * cw] = 0
            return sixel.encode(masked, self.palette) if masked.any() else None

        return scr.image(ix, iy, cols, rows, sixel.encode(crop, self.palette), spill=spill, mask=mask)
