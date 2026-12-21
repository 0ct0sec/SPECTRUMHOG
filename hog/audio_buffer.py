# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded received-audio history and cancellable playback of its snapshots."""
from __future__ import annotations

from collections import deque
import math
import threading
import time

import numpy as np

from . import fm


MAX_SECONDS = 300
_CHUNK_SAMPLES = fm.AUDIO_RATE // 20
_DRAIN_SECONDS = 0.2  # AudioOutput requests a 200 ms ALSA buffer.


class RollingBuffer:
    """Keep up to five minutes of received mono PCM, including silence.

    One owner appends and takes snapshots. Positions count received samples,
    not wall time: acquisition gaps do not invent audio. Storage is allocated
    as blocks arrive, and snapshots never share writable storage with history.
    """

    def __init__(self, max_seconds=MAX_SECONDS, rate_hz=fm.AUDIO_RATE):
        max_seconds = float(max_seconds)
        if not math.isfinite(max_seconds) or not 0 < max_seconds <= MAX_SECONDS:
            raise ValueError("Audio buffer duration must be greater than 0 and at most 300 seconds")
        self.rate_hz = int(rate_hz)
        if self.rate_hz <= 0 or self.rate_hz != rate_hz:
            raise ValueError("Audio buffer sample rate must be a positive integer")
        self.capacity = max(1, int(max_seconds * self.rate_hz))
        self._chunks = deque()
        self.start = self.end = 0

    @property
    def seconds(self):
        return (self.end - self.start) / self.rate_hz

    def clear(self):
        self._chunks.clear()
        self.start = self.end = 0

    def append(self, audio):
        samples = np.asarray(audio, dtype=np.float32).ravel()
        frames = len(samples)
        if not frames:
            return
        # Trim oversized input before converting it; it cannot evict itself
        # into an allocation larger than the entire retained history.
        samples = samples[-self.capacity:]
        samples = np.nan_to_num(samples, nan=0.0, posinf=1.0, neginf=-1.0)
        pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
        pcm.flags.writeable = False
        self._chunks.append(pcm)
        self.end += frames
        retained = self.end - self.start
        # An oversized append discarded some samples before storage.
        excess = retained - self.capacity - (frames - len(pcm))
        while excess > 0:
            chunk = self._chunks.popleft()
            if len(chunk) <= excess:
                excess -= len(chunk)
            else:
                # Copy the partial tail so an evicted prefix is not retained
                # through a NumPy view of the original allocation.
                tail = chunk[excess:].copy()
                tail.flags.writeable = False
                self._chunks.appendleft(tail)
                excess = 0
        self.start = max(self.start, self.end - self.capacity)

    def snapshot(self, start=None):
        """Return (clamped frame position, immutable contiguous int16 PCM)."""
        start = self.start if start is None else min(self.end, max(self.start, int(start)))
        skip = start - self.start
        pieces = []
        for chunk in self._chunks:
            if skip >= len(chunk):
                skip -= len(chunk)
                continue
            # join accepts contiguous arrays directly. Copying each chunk
            # first would allocate another full replay on the receiver thread.
            pieces.append(chunk[skip:] if skip else chunk)
            skip = 0
        # A bytes-backed array cannot have WRITEABLE re-enabled by a caller.
        return start, np.frombuffer(b"".join(pieces), dtype="<i2")


class ReplayPlayer:
    """One lazy worker owns replay output until its close completes.

    The caller must release live audio before ``play`` and wait for ``active``
    to become false before reopening it. Replacement snapshots pass through
    the same worker, so their output devices never overlap. Capture continues
    independently, and replay holds a bounded copy unaffected by ring eviction.
    """

    def __init__(self, log):
        self._log = log
        self._condition = threading.Condition()
        self._pending = None
        self._generation = 0
        self._closed = False
        self._active = False
        self._position = None
        self._volume = 0.5
        self._muted = False
        self._thread = None

    @property
    def active(self):
        with self._condition:
            return self._active or self._pending is not None

    @property
    def position(self):
        with self._condition:
            if self._pending is not None:
                return self._pending[1]
            return self._position

    def play(self, pcm, start_frame, volume=0.5, muted=False):
        """Replace replay with a snapshot; return whether it was accepted."""
        pcm = np.asarray(pcm)
        if pcm.ndim != 1 or pcm.dtype.kind != "i" or pcm.dtype.itemsize != 2:
            raise ValueError("Audio replay needs mono int16 PCM")
        if len(pcm) > MAX_SECONDS * fm.AUDIO_RATE:
            raise ValueError("Audio replay cannot exceed 300 seconds")
        volume = self._valid_volume(volume)
        if not len(pcm):
            return False
        # Snapshots already own immutable bytes. Other inputs need a copy,
        # including read-only views of storage writable through another alias.
        samples = pcm if (pcm.dtype == np.dtype("<i2") and pcm.flags.c_contiguous
                          and isinstance(pcm.base, bytes)) else np.frombuffer(
            pcm.astype("<i2", copy=False).tobytes(), dtype="<i2")
        with self._condition:
            if self._closed:
                return False
            self._generation += 1
            self._pending = (samples, int(start_frame))
            self._volume, self._muted = volume, bool(muted)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="airband-replay", daemon=True)
                self._thread.start()
            self._condition.notify_all()
        return True

    @staticmethod
    def _valid_volume(volume):
        volume = float(volume)
        if not math.isfinite(volume):
            raise ValueError("Audio replay volume must be finite")
        return max(0.0, min(1.0, volume))

    def set_volume(self, volume, muted=False):
        volume = self._valid_volume(volume)
        with self._condition:
            self._volume, self._muted = volume, bool(muted)

    def cancel(self, *, wait=True):
        """Discard replay; optionally wait up to one second for output release."""
        with self._condition:
            self._generation += 1
            self._pending = None
            if not self._active:
                self._position = None
            self._condition.notify_all()
            if wait and self._thread is not threading.current_thread():
                return self._condition.wait_for(lambda: not self._active, timeout=1.0)
            return not self._active

    def close(self):
        with self._condition:
            self._closed = True
            self._generation += 1
            self._pending = None
            if not self._active:
                self._position = None
            thread = self._thread
            self._condition.notify_all()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _wait_until(self, deadline, generation):
        with self._condition:
            while not self._closed and generation == self._generation:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                self._condition.wait(remaining)
            return False

    def _play(self, pcm, start_frame, generation):
        if not self._wait_until(0, generation):
            return
        output = fm.AudioOutput()
        try:
            output.start()
            started = deadline = time.monotonic()
            for offset in range(0, len(pcm), _CHUNK_SAMPLES):
                if not self._wait_until(0, generation):
                    return
                chunk = pcm[offset:offset + _CHUNK_SAMPLES].astype(np.float32) / 32768
                with self._condition:
                    volume, muted = self._volume, self._muted
                output.write(chunk, volume, muted)
                deadline = started + (offset + len(chunk)) / fm.AUDIO_RATE
                if not self._wait_until(deadline, generation):
                    return
                with self._condition:
                    if generation == self._generation:
                        self._position = start_frame + offset + len(chunk)
            self._wait_until(max(deadline, time.monotonic()) + _DRAIN_SECONDS, generation)
        finally:
            output.close()

    def _run(self):
        while True:
            with self._condition:
                while self._pending is None and not self._closed:
                    self._condition.wait()
                if self._closed:
                    return
                pcm, start_frame = self._pending
                self._pending = None
                generation = self._generation
                self._active = True
                self._position = start_frame
            try:
                self._play(pcm, start_frame, generation)
            except Exception as exc:
                with self._condition:
                    report = not self._closed and generation == self._generation
                if report:
                    try:
                        self._log("Airband replay: %s" % exc)
                    except Exception:
                        pass  # Logging cannot strand ownership of the output.
            finally:
                # An idle worker otherwise keeps its last entire snapshot
                # alive through this loop's local variable.
                pcm = None
                with self._condition:
                    self._active = False
                    self._position = None
                    self._condition.notify_all()
