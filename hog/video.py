# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Assemble sparse VFM luminance lines and require fresh video sync evidence.

The receiver sends individual lines, not complete video frames. A field-height
preview merges the two interlaced fields and fills missing rows from the nearest
fresh row. The native image keeps both fields separately and leaves unreceived
rows black, with a freshness mask. Neither image is a complete captured frame.
Coverage always describes received rows, never interpolated ones.
"""
from __future__ import annotations

import collections
import time
from dataclasses import dataclass
from typing import Optional

import numpy as np

STALE_SECONDS = 0.6
MIN_SYNC_ROWS = 8
# Firmware's maximum luminance width; a USB budget limits delivered rows, so
# this trades temporal coverage for horizontal detail.
MAX_WIDTH = 256

# Composite codes: blanking/black = 64, white = 213. The receiver can emit
# thousands of lines per second; map each byte without per-line float arrays.
_LUMA_TO_GRAY = np.clip((np.arange(256, dtype=np.int32) - 64) * 255 / 149, 0, 255).astype(np.uint8)
_LUMA_TO_GRAY.flags.writeable = False

# Receive tuning presets, not identification evidence. Common A/B/E/F/R plan:
# https://betaflight.com/docs/wiki/guides/current/VTX
_BANDS = {
    "A": (5865, 5845, 5825, 5805, 5785, 5765, 5745, 5725),
    "B": (5733, 5752, 5771, 5790, 5809, 5828, 5847, 5866),
    "E": (5705, 5685, 5665, 5645, 5885, 5905, 5925, 5945),
    "F": (5740, 5760, 5780, 5800, 5820, 5840, 5860, 5880),
    "R": (5658, 5695, 5732, 5769, 5806, 5843, 5880, 5917),
}
_LABELS = collections.defaultdict(list)
for _band, _frequencies in _BANDS.items():
    for _channel, _mhz in enumerate(_frequencies, 1):
        _LABELS[_mhz].append("%s%d" % (_band, _channel))
CHANNELS = tuple((mhz, "/".join(labels)) for mhz, labels in sorted(_LABELS.items()))


def channel_label(mhz: float) -> str:
    """Exact preset aliases; a nearby carrier is not assigned a channel."""
    return next((label for frequency, label in CHANNELS if frequency == mhz), "")


def next_channel(mhz: float, direction: int = 1) -> int:
    """Step to the next distinct preset, wrapping around the receive plan."""
    if direction >= 0:
        return next((frequency for frequency, _ in CHANNELS if frequency > mhz), CHANNELS[0][0])
    return next((frequency for frequency, _ in reversed(CHANNELS) if frequency < mhz), CHANNELS[-1][0])


def scan_order(mhz: float) -> tuple:
    """Every preset once, starting above the given frequency and wrapping."""
    start = sum(1 for frequency, _ in CHANNELS if frequency <= mhz) % len(CHANNELS)
    return CHANNELS[start:] + CHANNELS[:start]


@dataclass(frozen=True)
class VideoSnapshot:
    image: Optional[np.ndarray] = None
    locked: bool = False
    standard: str = ""
    coverage: float = 0.0
    lines: int = 0
    fields: int = 0
    frames: int = 0
    lines_per_s: float = 0.0
    frames_per_s: float = 0.0
    seq_drops: int = 0
    input_gaps: int = 0
    tip_khz: int = 0
    blank_khz: int = 0
    updated_at: float = 0.0
    last_sync_at: float = 0.0
    sync_rows: int = 0
    # Full active raster, with field 1 in even rows and field 2 in odd rows.
    # Only native_rows are received and fresh. Missing rows are zero, and
    # fresh rows may come from different field pairs within STALE_SECONDS.
    native_image: Optional[np.ndarray] = None
    native_rows: Optional[np.ndarray] = None
    native_coverage: float = 0.0
    # Host monotonic receipt time per native row (-inf when unreceived).
    # Consumers holding a snapshot can expire its rows against their clock.
    native_row_times: Optional[np.ndarray] = None
    # Lock lasts only while MIN_SYNC_ROWS distinct rows retain measured sync.
    # The newest sync receipt alone cannot keep a held snapshot locked.
    sync_expires_at: float = 0.0


class VideoDecoder:
    """One tuned VFM stream. Create a new decoder after every retune/start.

    Header lock bits alone do not establish a video signal: at least eight
    different active rows need measured horizontal sync and valid vertical
    line numbers. A flywheel line may improve a locked picture but cannot
    renew its sync evidence. Timestamps and field counters wrap on the wire.
    """

    def __init__(self):
        self._standard = ""
        self._px = 0
        self._image = np.empty((0, 0), dtype=np.uint8)
        self._row_times = np.empty(0)
        self._sync_times = np.empty(0)
        self._native_image = np.empty((0, 0), dtype=np.uint8)
        self._native_times = np.empty(0)
        self._seq = None
        self._t16 = None
        self._field = None
        self._status = 0
        self._lines = self._fields = self._seq_drops = self._input_gaps = 0
        self._tip_khz = self._blank_khz = 0
        self._updated_at = self._last_sync_at = 0.0
        self._started_at = None
        self._rates = collections.deque()
        self._rate_lines = self._rate_fields = 0
        self._rendered_at = -np.inf
        self._rendered_image = None
        self._rendered_native = self._rendered_native_rows = self._rendered_native_times = None

    def _clear_picture(self, standard: str, px: int):
        self._standard, self._px = standard, px
        height = 240 if standard == "NTSC" else 288
        self._image = np.zeros((height, px), dtype=np.uint8)
        self._row_times = np.full(height, -np.inf)
        self._sync_times = np.full(height, -np.inf)
        self._native_image = np.zeros((2 * height, px), dtype=np.uint8)
        self._native_times = np.full(2 * height, -np.inf)
        self._t16 = self._field = None
        self._last_sync_at = 0.0
        self._rendered_at = -np.inf
        self._rendered_image = None
        self._rendered_native = self._rendered_native_rows = self._rendered_native_times = None

    @staticmethod
    def _row(line, standard: str) -> Optional[int]:
        flags, number = line.flags, line.line
        if not flags & 8 or flags & (4 | 64):
            return None
        if bool(flags & 32) != (standard == "NTSC"):
            return None
        if standard == "PAL":
            start, end = (336, 623) if flags & 2 else (23, 310)
        else:
            start, end = (285, 524) if flags & 2 else (22, 261)
        return number - start if start <= number <= end else None

    def update(self, block, now: Optional[float] = None) -> VideoSnapshot:
        now = time.monotonic() if now is None else float(now)
        if self._started_at is None:
            self._started_at = now
        standard = "NTSC" if block.status & 4 else "PAL"
        if not 16 <= block.px <= MAX_WIDTH:
            raise ValueError("VFM width must be 16 to 256 pixels")
        if self._seq is not None:
            delta = (block.seq - self._seq) & 0xffffffff
            if delta == 0:
                return self.snapshot(now)
            if delta > 0x7fffffff:
                # A stream/device restart cannot inherit a previous picture.
                self._clear_picture(standard, block.px)
            elif delta > 1:
                self._seq_drops += delta - 1
        if standard != self._standard or block.px != self._px:
            self._clear_picture(standard, block.px)
        self._seq = block.seq
        self._updated_at = now
        self._input_gaps += block.gap
        self._tip_khz, self._blank_khz = block.tip_khz, block.blank_khz
        self._status = block.status
        line_count = field_count = 0
        if block.status & 3 != 3:
            # A later reacquisition starts with fresh sync evidence, even if
            # firmware emits apparently valid earlier lines in this block.
            self._clear_picture(standard, block.px)
        else:
            block_time = block.t_us * 16
            for line in block.lines:
                row = self._row(line, standard)
                if row is None or len(line.pixels) != block.px:
                    continue
                if not 0 <= line.field <= 255 or not 0 <= line.t16 <= 0xffffffff:
                    continue
                # The block carries the full capture clock; line timestamps
                # retain only its low 32 bits. Use that anchor rather than
                # treating a silence longer than half a wrap (134 s) as a
                # backward line. Dump and PARLIO capture windows are far
                # shorter than one second, including their carried tails.
                offset = ((line.t16 - block_time + 0x80000000) & 0xffffffff) - 0x80000000
                stamp = block_time + offset
                if abs(offset) > 16_000_000 or (self._t16 is not None and stamp <= self._t16):
                    continue
                self._t16 = stamp
                if self._field != line.field:
                    self._field = line.field
                    field_count += 1
                self._image[row] = _LUMA_TO_GRAY[np.frombuffer(line.pixels, dtype=np.uint8)]
                self._row_times[row] = now
                native_row = 2 * row + bool(line.flags & 2)
                self._native_image[native_row] = self._image[row]
                self._native_times[native_row] = now
                line_count += 1
                if line.flags & 1:
                    self._sync_times[row] = now
                    self._last_sync_at = now
        self._lines += line_count
        self._fields += field_count
        if line_count or field_count:
            self._rates.append((now, line_count, field_count))
            self._rate_lines += line_count
            self._rate_fields += field_count
        return self.snapshot(now)

    def snapshot(self, now: Optional[float] = None) -> VideoSnapshot:
        """Return a detached image and telemetry, expiring quiet/no-sync video."""
        now = time.monotonic() if now is None else float(now)
        while self._rates and self._rates[0][0] < now - 1.0:
            _, lines, fields = self._rates.popleft()
            self._rate_lines -= lines
            self._rate_fields -= fields
        fresh = (now - self._row_times) < STALE_SECONDS
        sync = (now - self._sync_times) < STALE_SECONDS
        sync_rows = int(sync.sum())
        locked = bool(self._status & 3 == 3 and sync_rows >= MIN_SYNC_ROWS)
        sync_expires_at = (float(np.partition(self._sync_times, -MIN_SYNC_ROWS)[-MIN_SYNC_ROWS])
                           + STALE_SECONDS if locked else 0.0)
        coverage = float(fresh.mean()) if fresh.size and locked else 0.0
        native_fresh = (now - self._native_times) < STALE_SECONDS
        native_coverage = 0.0
        image = None
        native_image = native_rows = native_row_times = None
        if locked and fresh.any():
            # A stream can deliver thousands of small blocks per second.
            # Normally build at most 30 detached images per second; expired
            # native rows invalidate the cache immediately. Metadata and the
            # no-signal decision still update with every block.
            expired_native = (self._rendered_native_rows is not None
                              and np.any(self._rendered_native_rows & ~native_fresh))
            if self._rendered_image is None or expired_native or now - self._rendered_at >= 1 / 30:
                known = np.flatnonzero(fresh)
                rows = np.arange(len(fresh))
                right = np.minimum(np.searchsorted(known, rows), len(known) - 1)
                left = np.maximum(right - 1, 0)
                nearest = np.where(abs(rows - known[left]) <= abs(rows - known[right]), known[left], known[right])
                self._rendered_image = self._image[nearest]
                self._rendered_image.flags.writeable = False
                self._rendered_native = self._native_image.copy()
                self._rendered_native[~native_fresh] = 0
                self._rendered_native.flags.writeable = False
                self._rendered_native_rows = native_fresh
                self._rendered_native_rows.flags.writeable = False
                self._rendered_native_times = self._native_times.copy()
                self._rendered_native_times.flags.writeable = False
                self._rendered_at = now
            image = self._rendered_image
            native_image, native_rows = self._rendered_native, self._rendered_native_rows
            native_row_times = self._rendered_native_times
            native_coverage = float(native_rows.mean())
        else:
            self._rendered_image = None
            self._rendered_native = self._rendered_native_rows = self._rendered_native_times = None
        duration = min(1.0, max(0.1, now - self._started_at)) if self._started_at is not None else 1.0
        return VideoSnapshot(
            image=image, locked=locked, standard=self._standard if self._status & 3 == 3 else "", coverage=coverage,
            sync_rows=sync_rows,
            lines=self._lines, fields=self._fields, frames=self._fields // 2,
            lines_per_s=self._rate_lines / duration,
            frames_per_s=self._rate_fields / (2 * duration),
            seq_drops=self._seq_drops, input_gaps=self._input_gaps,
            tip_khz=self._tip_khz, blank_khz=self._blank_khz,
            updated_at=self._updated_at, last_sync_at=self._last_sync_at,
            native_image=native_image, native_rows=native_rows, native_coverage=native_coverage,
            native_row_times=native_row_times,
            sync_expires_at=sync_expires_at,
        )
