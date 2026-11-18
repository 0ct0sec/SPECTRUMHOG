# SPDX-License-Identifier: GPL-3.0-or-later
"""Wi-Fi channel activity for the network tables: a bar per channel and a waterfall.

The live monitor counts the frames it decodes on each 20 MHz channel and the
time it listened there. Their ratio, frames per second of listening, does not
depend on how the hop divides its time between channels. One row a second
keeps every channel's latest measurement, so the picture reads like the
spectrum views': channels across, time downwards, the same colours.

It is decoded traffic, not channel power. A channel that was listened to and
gave no frame is drawn faintly; a channel the hop has stopped visiting is not
drawn at all. A scan-only card has no frames to count: its bars are the
networks per channel of the last scan, and it has no waterfall.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Optional

import numpy as np

from . import measure, theme, widgets

BAND_NAMES = {2: "2.4 GHz", 5: "5 GHz", 6: "6 GHz"}
# (channel number, MHz) of every 20 MHz channel a row has a column for.
PLANS = {2: tuple((channel, mhz) for channel, mhz, _ in measure.WIFI_24),
         5: tuple((channel, mhz) for channel, mhz, _ in measure.WIFI_5),
         6: tuple((channel, 5950 + 5 * channel) for channel in range(1, 234, 4))}
CHANNELS = tuple(mhz for band in (2, 5, 6) for _, mhz in PLANS[band])
INDEX = {mhz: index for index, mhz in enumerate(CHANNELS)}

GUTTER = 6                  # axis and age labels, as in the spectrum views
MAX_COLUMNS = 8             # cells one channel may take
ROW_S = 1.0                 # one waterfall row
MIN_LISTEN_S = 0.02         # a shorter credit is not a measurement
FULL_SCALE = 1000.0         # frames per second at the top of the bars
HI = math.log10(1.0 + FULL_SCALE)
LO = -0.3                   # below zero, so a listened, silent channel is not the floor colour
STALE_MIN_S = 8.0           # a channel is described at least this long after its last visit
STALE_GAPS = 2.5            # ... and for this many of its own revisit intervals
FIRST_GAP_S = 30.0          # revisit interval assumed before a second visit
RESUME_GAP_S = 5.0          # rows further apart than this are two histories, not one


def level(rate: float) -> float:
    """Position of a frame rate on the logarithmic scale the bars and rows share."""
    return math.log10(1.0 + max(0.0, rate))


def rate_text(rate: float) -> str:
    if rate >= 1000:
        return "%.1fk fr/s" % (rate / 1000.0)
    return ("%.0f fr/s" if rate >= 10 else "%.1f fr/s") % rate


def band_of(mhz) -> int:
    """The band a frequency belongs to, 0 when it is not a channel this view has."""
    if not mhz:
        return 0
    return 2 if mhz < 3000 else 5 if mhz < 5925 else 6


def channel_of(mhz) -> int:
    band = band_of(mhz)
    return next((channel for channel, centre in PLANS.get(band, ()) if centre == mhz), 0)


class History:
    """Frames per second of listening on each channel, kept as waterfall rows."""

    def __init__(self, depth: int = 300):
        self.wf = widgets.Waterfall(len(CHANNELS), depth)
        self.clear()

    def clear(self):
        count = len(CHANNELS)
        self.wf.clear()
        self.rate = np.full(count, np.nan)      # each channel's latest measurement
        self._seen = np.zeros(count)            # when it was taken
        self._gap = np.full(count, FIRST_GAP_S)  # time between its last two
        self._frames = {}                       # totals at each channel's last measurement
        self._listen = {}
        self._settled = None                    # listening totals one row ago
        self._row_at = None
        self._listening = True                  # whether the previous row was measured

    def update(self, heard: dict, listen: dict, now: Optional[float] = None, *, listening: bool = True) -> bool:
        """Take the running totals; once a second, measure and keep a row.

        Frames reach their total a moment after they were received (the
        capture tool's pipe, then the reader's publish interval), so a dwell
        is measured one row after it ended, against the frames counted by
        then. A channel whose listening did not grow keeps its frames for
        its next visit instead of losing them.

        ``listening`` is false while the hop is stopped (a pause). The idle
        receiver still decodes frames and no listening time is credited for
        them, so those rows, and the first row after them, only move the
        baselines: frames counted during the stop must not be divided into
        the first dwell that follows it. Rows that stop arriving for a
        while (another view or receiver was shown) end the history; the
        next row starts a new one.
        """
        now = time.monotonic() if now is None else now
        if self._row_at is not None and now - self._row_at < ROW_S:
            return False
        if self._row_at is not None and now - self._row_at > RESUME_GAP_S:
            self.clear()
        settled, self._settled = self._settled, dict(listen)
        self._row_at = now
        measured, self._listening = listening and self._listening, listening
        if settled is None:
            return False
        for mhz, seconds in settled.items():
            index = INDEX.get(mhz)
            if index is None:
                continue
            frames = heard.get(mhz, 0)
            before = self._listen.get(mhz)
            if not measured or before is None or seconds < before or frames < self._frames.get(mhz, 0):
                # A stopped hop, first sight of this channel, or totals that
                # started again: a baseline, paired as a measurement pairs them.
                self._listen[mhz], self._frames[mhz] = seconds, frames
                continue
            if seconds - before < MIN_LISTEN_S:
                continue
            self.rate[index] = (frames - self._frames.get(mhz, 0)) / (seconds - before)
            if self._seen[index]:
                self._gap[index] = now - self._seen[index]
            self._seen[index] = now
            self._listen[mhz], self._frames[mhz] = seconds, frames
        rates = self.rates(now)
        if not np.isfinite(rates).any() and not self.wf.count:
            return False
        self.wf.push(np.log10(1.0 + np.clip(rates, 0.0, None)), timestamp=now)
        return True

    def rates(self, now: Optional[float] = None) -> np.ndarray:
        """Frames per second by channel; NaN where there is no recent measurement."""
        now = time.monotonic() if now is None else now
        fresh = (self._seen > 0) & (now - self._seen <= np.maximum(STALE_MIN_S, STALE_GAPS * self._gap))
        return np.where(fresh, self.rate, np.nan)


@dataclass(frozen=True)
class Layout:
    band: int
    plan: tuple             # ((channel, MHz), ...) left to right
    columns: int            # cells per channel
    selected: int = 0       # highlighted channel number, 0 for none

    @property
    def bar_cells(self) -> int:
        """A channel wider than one cell leaves its last cell as a gap."""
        return self.columns if self.columns == 1 else self.columns - 1

    @property
    def width(self) -> int:
        return self.columns * len(self.plan)

    def column_map(self) -> np.ndarray:
        """The stored row column under each screen column; -1 in the gaps."""
        cells = np.full(self.width, -1, dtype=np.intp)
        for position, (_, mhz) in enumerate(self.plan):
            start = position * self.columns
            cells[start:start + self.bar_cells] = INDEX[mhz]
        return cells


def layout(band: int, width: int, selected_mhz=None) -> Optional[Layout]:
    """How one band's channels share ``width`` cells (gutter included), or None."""
    plan = PLANS.get(band)
    if not plan:
        return None
    columns = min(MAX_COLUMNS, (width - GUTTER) // len(plan))
    if columns < 1:
        return None
    selected = channel_of(selected_mhz) if selected_mhz and band_of(selected_mhz) == band else 0
    return Layout(band, plan, columns, selected)


def band_order(selected_mhz, counts: dict, scope_band: int = 0) -> tuple:
    """Every band, most wanted first: the highlighted row's, the scope's, then by what is listed."""
    totals = {band: sum(count for (found, _), count in counts.items() if found == band) for band in PLANS}
    wanted = [band_of(selected_mhz), scope_band, *sorted(PLANS, key=lambda band: (-totals[band], band))]
    return tuple(dict.fromkeys(band for band in wanted if band in PLANS))


def pick_band(selected_mhz, counts: dict, scope_band: int = 0) -> int:
    """The highlighted row's band, else the scope's, else the band with most to show."""
    return band_order(selected_mhz, counts, scope_band)[0]


def block_rows(height: int, live: bool) -> tuple:
    """(bar rows, waterfall rows) for a view ``height`` rows tall; the heading and labels add two.

    The block takes about a third of the view. A scan has no waterfall, so
    its bars stay as short as the count strip they replace.
    """
    if not live:
        return (1 if height < 24 else 2), 0
    rows = max(4, round(height * 0.34))
    bars = 1 if rows < 7 else 2 if rows < 12 else 3
    return bars, max(1, rows - 2 - bars)


def axis_labels(rows: int, top) -> list:
    """Left-axis text for each bar row, top first: the value at that row's upper edge."""
    if top is None:                                 # the logarithmic frame-rate scale
        values = [10 ** (HI * (rows - row) / rows) for row in range(rows)]
        return [_short(value) for value in values]
    return ["%d" % top] + [""] * (rows - 1)        # a linear count: its peak


def _short(value: float) -> str:
    if value >= 950:
        return "%dk" % round(value / 1000.0)
    digits = max(0, int(math.floor(math.log10(value)))) if value >= 1 else 0
    step = 10 ** digits
    return "%d" % (round(value / step) * step)


def draw_bars(scr, x: int, y: int, rows: int, lay: Layout, heights, axis) -> None:
    """One bar per channel. ``heights`` are 0..1 by plan position; NaN draws nothing.

    A measured channel at zero still gets the thinnest bar, so the channels
    being listened to can be told from the ones that are not.
    """
    scr.vline(x + GUTTER - 1, y, rows, "│", theme.GRID)
    for row, text in enumerate(axis[:rows]):
        if text:
            scr.put(x, y + row, "%4s ┤" % text, theme.DIM, maxw=GUTTER)
    lut = theme.TRACE_LUT
    left = x + GUTTER
    for position, value in enumerate(heights):
        if value is None or not math.isfinite(value):
            continue
        value = min(1.0, max(0.0, value))
        eighths = max(1, int(round(value * rows * 8)))
        full, part = divmod(eighths, 8)
        colour = lut[int(value * (len(lut) - 1))]
        for cell in range(lay.bar_cells):
            cx = left + position * lay.columns + cell
            for filled in range(full):
                scr.cell(cx, y + rows - 1 - filled, "█", colour, theme.BG)
            if part:
                scr.cell(cx, y + rows - 1 - full, theme.EIGHTHS[part], colour, theme.BG)


def draw_labels(scr, x: int, y: int, lay: Layout, listening=()) -> None:
    """Channel numbers under the bars, on a lit band where the receiver is tuned.

    The band covers the channels being listened to now, so the hop is seen
    moving under the bars and a hold is seen standing still. The highlighted
    channel is always named, in the cursor's colours. The others are named
    as often as they fit.
    """
    scr.put(x, y, "  ch", theme.DIM, maxw=GUTTER - 1)
    left = x + GUTTER
    right = left + lay.width
    widest = len(str(lay.plan[-1][0]))
    every = max(1, math.ceil((widest + 1) / lay.columns))
    spans = []
    placed = []                                     # (start, text, channel, position)
    order = sorted(range(len(lay.plan)), key=lambda position: lay.plan[position][0] != lay.selected)
    for position in order:
        channel = lay.plan[position][0]
        if channel != lay.selected and position % every:
            continue
        text = str(channel)
        start = min(left + position * lay.columns, right - len(text))
        if start < left or any(start < end + 1 and begin < start + len(text) + 1 for begin, end in spans):
            continue
        spans.append((start, start + len(text)))
        placed.append((start, text, channel, position))
    tuned = {position for position, (_, mhz) in enumerate(lay.plan) if mhz in listening}
    for position in tuned:
        # The gap after a channel joins the band only when the next one is tuned too.
        cells = lay.columns if position + 1 in tuned else lay.bar_cells
        scr.fill(left + position * lay.columns, y, cells, 1, " ", theme.WHITE, theme.MENU_BG)
    for start, text, channel, position in placed:
        if channel == lay.selected:
            scr.put(start, y, text, theme.BLACK, theme.CURSOR, True, maxw=right - start)
        else:
            scr.put(start, y, text, theme.WHITE if position in tuned else theme.DIM, None, position in tuned,
                    maxw=right - start)


def draw_waterfall(scr, x: int, y: int, rows: int, lay: Layout, history: History, now: Optional[float] = None) -> None:
    """The channel rows of one band, newest at the top, with their ages in the gutter."""
    if rows <= 0:
        return
    wf = history.wf
    wf.draw(scr, x + GUTTER, y, lay.width, rows, LO, HI, columns=lay.column_map())
    if not wf.count:
        return
    now = time.monotonic() if now is None else now
    filled = min(rows, (wf.count + 1) // 2)
    newest = wf.age_at(0, now)
    scr.put(x, y, "now" if newest < 2 * ROW_S else "%ds" % round(newest), theme.DIM, maxw=GUTTER - 1)
    if filled >= 2:
        oldest = wf.age_at(min(wf.count - 1, 2 * (filled - 1) + 1), now)
        scr.put(x, y + filled - 1, "%ds" % max(1, round(oldest)), theme.DIM, maxw=GUTTER - 1)
