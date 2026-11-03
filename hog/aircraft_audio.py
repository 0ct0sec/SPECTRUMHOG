# SPDX-License-Identifier: GPL-3.0-or-later
"""Bundled aircraft callouts, played without blocking reception or drawing."""
from __future__ import annotations

from functools import lru_cache
import math
from pathlib import Path
import threading
import time
import wave

import numpy as np

from . import fm


_DIRECTORY = Path(__file__).with_name("data") / "aircraft-audio"
_FILES = {"arrived": "arrived.wav", "left": "left.wav"}
_CHUNK_SAMPLES = fm.AUDIO_RATE // 20
_DRAIN_SECONDS = 0.2  # AudioOutput requests a 200 ms ALSA buffer.


def _samples(event):
    return _decode(str(_DIRECTORY / _FILES[event]))


@lru_cache(maxsize=4)
def _decode(path):
    """Decode a bundled callout once; every playback shares the read-only array."""
    with wave.open(path, "rb") as source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                source.getcomptype()) != (1, 2, fm.AUDIO_RATE, "NONE"):
            raise ValueError("Aircraft callout must be mono 48 kHz 16-bit PCM")
        pcm = source.readframes(source.getnframes())
        if not pcm:
            raise ValueError("Aircraft callout is empty")
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        samples.flags.writeable = False
        return samples


class Player:
    """One lazy worker with at most one pending callout of each kind.

    ``cancel`` discards pending cues and interrupts the active cue after its
    current bounded PCM write. Playback failures latch until ``retry``; they
    never escape into the receiver. Only the worker owns its ALSA output.
    """

    def __init__(self, log):
        self._log = log
        self._condition = threading.Condition()
        self._pending = {}
        self._generation = 0
        self._failed = False
        self._closed = False
        self._active = False
        self._thread = None

    def notify(self, events, volume=0.5):
        """Queue/coalesce cues and return immediately; zero volume is silent."""
        events = tuple(events)
        if any(event not in _FILES for event in events):
            raise ValueError("Unknown aircraft callout")
        volume = float(volume)
        if not events or not math.isfinite(volume) or volume <= 0:
            return
        volume = min(1.0, volume)
        with self._condition:
            if self._closed or self._failed:
                return
            for event in events:
                self._pending[event] = volume
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="aircraft-audio", daemon=True)
                self._thread.start()
            self._condition.notify_all()

    def cancel(self, *, wait=False):
        """Discard cues; optionally wait up to one second for ALSA release.

        The blocking form is a transition barrier before starting radio
        audio. Its caller must prevent new notifications during the handoff.
        Return whether playback is idle; a timeout must not start a competing
        output on an exclusive ALSA device.
        """
        with self._condition:
            self._generation += 1
            self._pending.clear()
            self._condition.notify_all()
            if wait and self._thread is not threading.current_thread():
                return self._condition.wait_for(lambda: not self._active, timeout=1.0)
            return not self._active

    def retry(self):
        """Re-enable playback after a failure; old cues stay discarded."""
        with self._condition:
            self._generation += 1
            self._pending.clear()
            self._failed = False
            self._condition.notify_all()

    def close(self):
        with self._condition:
            self._closed = True
            self._generation += 1
            self._pending.clear()
            thread = self._thread
            self._condition.notify_all()
        if thread is not None and thread is not threading.current_thread():
            # PCM writes take at most 250 ms and ALSA cleanup at most 400 ms.
            thread.join(timeout=1.0)

    def _wait_until(self, deadline, generation):
        with self._condition:
            while not self._closed and generation == self._generation:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                self._condition.wait(remaining)
            return False

    def _play(self, event, volume, generation):
        samples = _samples(event)
        if not self._wait_until(0, generation):
            return
        output = fm.AudioOutput()
        try:
            output.start()
            started = deadline = time.monotonic()
            for offset in range(0, len(samples), _CHUNK_SAMPLES):
                if not self._wait_until(0, generation):
                    return
                chunk = samples[offset:offset + _CHUNK_SAMPLES]
                output.write(chunk, volume)
                # Keep short writes paced, even if the pipe accepts more.
                # Waiting on the condition makes every gap cancellable.
                deadline = started + (offset + len(chunk)) / fm.AUDIO_RATE
                if not self._wait_until(deadline, generation):
                    return
            self._wait_until(max(deadline, time.monotonic()) + _DRAIN_SECONDS, generation)
        finally:
            output.close()

    def _run(self):
        while True:
            with self._condition:
                while not self._pending and not self._closed:
                    self._condition.wait()
                if self._closed:
                    return
                event = next(iter(self._pending))
                volume = self._pending.pop(event)
                generation = self._generation
                self._active = True
            try:
                self._play(event, volume, generation)
            except Exception as exc:
                with self._condition:
                    if self._closed or generation != self._generation:
                        continue
                    self._failed = True
                    self._pending.clear()
                try:
                    self._log("Aircraft sounds: %s; toggle sounds off/on to retry" % exc)
                except Exception:
                    pass  # A failing logger cannot leave an audio worker stuck.
            finally:
                with self._condition:
                    self._active = False
                    self._condition.notify_all()
