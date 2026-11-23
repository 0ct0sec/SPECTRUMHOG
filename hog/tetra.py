# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded single-channel TETRA reception through the optional native bridge.

Hog retains the SDR. The bridge consumes signed I/Q on stdin and emits framed
status plus clear PCM on stdout. No recordings or network sockets are created.
Start a new decoder after any discontinuity (retuning, gain, pause, reconnect).
"""
from __future__ import annotations

import collections
from dataclasses import dataclass, replace
import json
import math
import os
import select
import shutil
import struct
import subprocess
import threading
import time

import numpy as np

from . import fm
from .proto import HogCancelled, HogError, clean_text

SAMPLE_RATE = 2_400_000
AUDIO_RATE = 48_000
BLOCK_SAMPLES = 131_072
LO_OFFSET_MHZ = -0.25
SOURCE_TTL = 3.0
SIGNALLING_COUNTERS = ("signalling_blocks", "sysinfo_pdus", "resource_pdus", "allocation_pdus")
_MAX_PACKET = 4096
_MAX_AUDIO_BYTES = 32_000  # Two seconds at 8 kHz; stop instead of growing latency.
_PLAYBACK_DELAY = AUDIO_RATE * 120 // 1000
_MAX_PLAYBACK_SAMPLES = AUDIO_RATE // 2


@dataclass(frozen=True)
class Snapshot:
    sync: bool = False
    frames: int = 0
    crc_errors: int = 0
    mcc: int | None = None
    mnc: int | None = None
    colour_code: int | None = None
    slot: int | None = None
    encrypted: bool | None = None
    slot_encryption: tuple[bool | None, ...] = (None, None, None, None)
    received_at: float = 0.0
    frequency_error_hz: float | None = None
    sync_bursts: int | None = None
    input_clipped_percent: float | None = None
    signalling_blocks: int | None = None
    sysinfo_pdus: int | None = None
    resource_pdus: int | None = None
    allocation_pdus: int | None = None
    sysinfo_downlink_hz: int | None = None

    @property
    def status(self):
        if not self.sync:
            return "Waiting for CRC-valid TETRA sync"
        if self.slot is not None and self.encrypted is False:
            return "Synced · clear speech on slot %d" % self.slot
        if any(value is True for value in self.slot_encryption):
            return "Synced · encrypted slot observed"
        return "Synced · waiting for clear speech"


def normalize_snapshot(data, now=None):
    """Validate bridge protocol fields without turning unknown into clear."""
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise HogError("Unsupported TETRA bridge protocol; rebuild tools/build_tetra.py")
    if type(data.get("sync")) is not bool:
        raise HogError("TETRA bridge returned invalid sync state")
    for key in ("frames", "crc_errors"):
        if type(data.get(key)) is not int or not 0 <= data[key] <= 2**63 - 1:
            raise HogError("TETRA bridge returned invalid counters")
    limits = {"mcc": (0, 1023), "mnc": (0, 16383), "colour_code": (0, 63), "slot": (1, 4)}
    values = {}
    for key, (low, high) in limits.items():
        value = data.get(key)
        if value is not None and (type(value) is not int or not low <= value <= high):
            raise HogError("TETRA bridge returned invalid %s" % key)
        values[key] = value
    encrypted = data.get("encrypted")
    slots = data.get("slot_encryption")
    if (encrypted is not None and type(encrypted) is not bool or
            not isinstance(slots, list) or len(slots) != 4 or
            any(value is not None and type(value) is not bool for value in slots)):
        raise HogError("TETRA bridge returned invalid encryption status")
    if not data["sync"]:
        values = {key: None for key in values}
        encrypted, slots = None, [None] * 4
    if values["slot"] is None:
        encrypted = None
    # Older protocol-1 helpers omit these diagnostics. Unknown is preferable
    # to displaying a zero offset or an invented successful sync count.
    offset = data.get("frequency_error_hz")
    if offset is not None and (type(offset) not in (int, float) or
                              abs(offset) > 18000 or not math.isfinite(offset)):
        raise HogError("TETRA bridge returned invalid frequency_error_hz")
    counters = {}
    for key in ("sync_bursts", *SIGNALLING_COUNTERS):
        value = data.get(key)
        if value is not None and (type(value) is not int or not 0 <= value <= 2**63 - 1):
            raise HogError("TETRA bridge returned invalid %s" % key)
        counters[key] = value
    downlink = data.get("sysinfo_downlink_hz")
    if downlink is not None and (type(downlink) is not int or not 1 <= downlink <= 2**32 - 1):
        raise HogError("TETRA bridge returned invalid sysinfo_downlink_hz")
    return Snapshot(data["sync"], data["frames"], data["crc_errors"],
                    **values, encrypted=encrypted, slot_encryption=tuple(slots),
                    received_at=time.monotonic() if now is None else now,
                    frequency_error_hz=offset if data["sync"] else None,
                    sysinfo_downlink_hz=downlink if data["sync"] else None, **counters)


def display_lines(snapshot, status, paused, connected, error):
    if not connected:
        return [error or "Connecting to AIO v2"]
    if paused:
        return ["Paused. Space resumes the decoder."]
    if snapshot is None or not snapshot.received_at:
        return [status if error and error in status else error or status or "Starting TETRA decoder"]
    if time.monotonic() - snapshot.received_at > SOURCE_TTL:
        return ["Waiting for fresh decoder status"]
    lines = [snapshot.status]
    if snapshot.sync:
        cell = (snapshot.mcc, snapshot.mnc, snapshot.colour_code)
        lines.append("MCC %s   MNC %s   Colour %s" % tuple("--" if v is None else v for v in cell))
    lines.append("CRC errors %d   Voice frames %d" % (snapshot.crc_errors, snapshot.frames))
    if snapshot.input_clipped_percent is not None:
        lines.append("ADC clipping %.2f%%%s" % (snapshot.input_clipped_percent,
                     "   g lowers gain" if snapshot.input_clipped_percent >= 1 else ""))
    if snapshot.sync and snapshot.sysinfo_downlink_hz is not None:
        lines.append("Main downlink %.5f MHz" % (snapshot.sysinfo_downlink_hz / 1e6))
    acquisition = []
    if snapshot.sync and snapshot.frequency_error_hz is not None:
        acquisition.append("Offset %+.0f Hz" % snapshot.frequency_error_hz)
    if snapshot.sync_bursts is not None:
        acquisition.append("Sync %d" % snapshot.sync_bursts)
    if acquisition:
        lines.append("  ".join(acquisition))
    counters = []
    if snapshot.sysinfo_pdus is not None:
        counters.append("SYSINFO %d" % snapshot.sysinfo_pdus)
    if snapshot.allocation_pdus is not None:
        counters.append("Alloc %d" % snapshot.allocation_pdus)
    if counters:
        lines.append("  ".join(counters))
    return lines


class _AudioInterpolator:
    """Streaming 8-to-48 kHz interpolation with speech-band image filtering."""
    def __init__(self):
        self.taps = fm._lowpass(97, 3400, AUDIO_RATE) * 6
        self.history = np.zeros(len(self.taps) - 1, dtype=np.float32)

    def process(self, pcm):
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        upsampled = np.zeros(len(samples) * 6, dtype=np.float32)
        upsampled[::6] = samples
        combined = np.concatenate((self.history, upsampled))
        result = np.convolve(combined, self.taps, mode="valid")
        self.history = combined[-len(self.history):].copy()
        return np.clip(result, -1, 1).astype(np.float32)


class PlaybackBuffer:
    """Clock bursty speech at the I/Q rate, including silence between calls.

    A speech burst represents 60 ms, while I/Q blocks arrive about every 55 ms.
    A short prefill absorbs that difference without inserting silence between
    speech frames. Once started, idle silence also drains short calls through
    the audio player's startup and period buffers.
    """
    def __init__(self):
        self._chunks = collections.deque()
        self._offset = 0
        self._queued = 0
        self._remainder = 0
        self._active = False

    def render(self, audio, iq_samples):
        if type(iq_samples) is not int or iq_samples < 0:
            raise HogError("TETRA playback needs a valid I/Q sample count")
        count, self._remainder = divmod(
            self._remainder + iq_samples * AUDIO_RATE, SAMPLE_RATE)
        samples = np.asarray(audio, dtype=np.float32)
        if samples.ndim != 1:
            raise HogError("TETRA playback needs mono audio")
        if len(samples):
            padding = _PLAYBACK_DELAY if not self._queued else 0
            if self._queued + padding + len(samples) > _MAX_PLAYBACK_SAMPLES:
                raise HogError("TETRA playback could not keep up; re-enter TETRA to retry")
            if padding:
                self._chunks.append(np.zeros(padding, dtype=np.float32))
            self._chunks.append(samples.copy())
            self._queued += padding + len(samples)
            self._active = True
        if not self._active:
            return np.empty(0, dtype=np.float32)
        result = np.zeros(count, dtype=np.float32)
        written = 0
        while self._chunks and written < count:
            chunk = self._chunks[0]
            take = min(len(chunk) - self._offset, count - written)
            result[written:written + take] = chunk[self._offset:self._offset + take]
            written += take
            self._offset += take
            self._queued -= take
            if self._offset == len(chunk):
                self._chunks.popleft()
                self._offset = 0
        return result


class Decoder:
    def __init__(self, cancelled=None, executable="hog-tetra-rx", write_timeout=0.75):
        if not math.isfinite(write_timeout) or write_timeout <= 0:
            raise ValueError("TETRA decoder timeout must be finite and positive")
        self.cancelled = cancelled or (lambda: False)
        self.executable = executable
        self.write_timeout = write_timeout
        self._process = None
        self._threads = []
        self._lock = threading.Lock()
        self._stderr = collections.deque(maxlen=8)
        self._audio = collections.deque()
        self._audio_bytes = 0
        self._snapshot = Snapshot()
        self._failure = ""
        self._started_at = 0.0
        self._interpolator = _AudioInterpolator()
        self._input_clipped_percent = None

    def _check_cancelled(self):
        if self.cancelled():
            raise HogCancelled()

    def _error(self, message):
        with self._lock:
            errors = tuple(self._stderr)
        detail = clean_text(b"".join(errors).decode("utf-8", errors="replace"), 500).strip()
        return HogError(message + (": " + detail if detail else ""))

    def start(self, frequency_mhz, center_mhz=None):
        self._check_cancelled()
        center_mhz = frequency_mhz + LO_OFFSET_MHZ if center_mhz is None else center_mhz
        if (not math.isfinite(frequency_mhz) or not math.isfinite(center_mhz) or
                not 29.05 <= frequency_mhz <= 1740 or not 28.8 <= center_mhz <= 1740 or
                abs(frequency_mhz - center_mhz) * 1e6 > SAMPLE_RATE / 2 - 30000):
            raise HogError("TETRA needs a tuner channel from 29.05 to 1740 MHz inside the sampled span")
        self.close()
        executable = shutil.which(self.executable)
        if executable is None and self.executable == "hog-tetra-rx":
            candidate = os.path.expanduser("~/.local/bin/hog-tetra-rx")
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                executable = candidate
        if executable is None:
            raise HogError("TETRA needs hog-tetra-rx; run /usr/bin/python3 tools/build_tetra.py")
        self._stderr.clear()
        self._snapshot = Snapshot()
        self._failure = ""
        self._interpolator = _AudioInterpolator()
        self._input_clipped_percent = None
        self._started_at = time.monotonic()
        try:
            self._process = subprocess.Popen(
                [executable, "--offset-hz", "%.3f" % ((frequency_mhz - center_mhz) * 1e6),
                 "--carrier-hz", str(round(frequency_mhz * 1e6))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
            os.set_blocking(self._process.stdin.fileno(), False)
            process = self._process
            self._threads = [
                threading.Thread(target=self._read_packets, args=(process.stdout,), daemon=True,
                                 name="hog-tetra-output"),
                threading.Thread(target=self._read_errors, args=(process.stderr,), daemon=True,
                                 name="hog-tetra-errors"),
            ]
            for thread in self._threads:
                thread.start()
        except OSError as exc:
            self.close()
            raise HogError("Cannot start TETRA decoder: %s" % exc) from exc

    def _read_errors(self, pipe):
        try:
            while True:
                data = pipe.read(512)
                if not data:
                    return
                with self._lock:
                    self._stderr.append(data)
        except (OSError, ValueError):
            pass

    def _read_packets(self, pipe):
        pending = bytearray()
        try:
            while True:
                data = pipe.read(4096)
                if not data:
                    if pending:
                        raise HogError("TETRA bridge returned an incomplete packet")
                    return
                pending.extend(data)
                while len(pending) >= 9:
                    if pending[:4] != b"HGT1" or pending[4] not in (ord("J"), ord("A")):
                        raise HogError("TETRA bridge returned an invalid packet")
                    size = struct.unpack_from("<I", pending, 5)[0]
                    if size > _MAX_PACKET or not size:
                        raise HogError("TETRA bridge exceeded its packet size limit")
                    if len(pending) < 9 + size:
                        break
                    kind, payload = pending[4], bytes(pending[9:9 + size])
                    del pending[:9 + size]
                    if kind == ord("J"):
                        snapshot = normalize_snapshot(json.loads(payload))
                        with self._lock:
                            self._snapshot = snapshot
                    else:
                        if size % 2:
                            raise HogError("TETRA bridge returned incomplete PCM samples")
                        with self._lock:
                            if self._audio_bytes + size > _MAX_AUDIO_BYTES:
                                raise HogError("TETRA audio could not keep up; re-enter TETRA to retry")
                            self._audio.append(payload)
                            self._audio_bytes += size
        except (OSError, ValueError, RecursionError, HogError) as exc:
            with self._lock:
                self._failure = str(exc)

    def _check_running(self):
        self._check_cancelled()
        with self._lock:
            failure = self._failure
        if failure:
            raise self._error(failure)
        if self._process is None or self._process.poll() is not None:
            raise self._error("TETRA decoder stopped; re-enter TETRA to retry")

    def feed(self, iq):
        self._check_running()
        if not isinstance(iq, bytes) or len(iq) % 2:
            raise HogError("TETRA needs complete signed I/Q byte pairs")
        payload = memoryview(iq)
        deadline = time.monotonic() + self.write_timeout
        try:
            while payload:
                self._check_running()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._error("TETRA decoder stalled; I/Q processing could not keep up")
                fd = self._process.stdin.fileno()
                _, writable, _ = select.select([], [fd], [], min(remaining, 0.05))
                if not writable:
                    continue
                try:
                    count = os.write(fd, payload)
                except BlockingIOError:
                    continue
                if count <= 0:
                    raise self._error("TETRA decoder stopped accepting I/Q")
                payload = payload[count:]
        except OSError as exc:
            raise self._error("TETRA decoder input failed (%s)" % exc) from exc
        if iq:
            samples = np.frombuffer(iq, dtype=np.int8)
            # ADC rails across the entire sampled span, not channel strength
            # or a TETRA detection. Include both signed endpoints without abs
            # overflowing on -128.
            self._input_clipped_percent = 100.0 * np.count_nonzero(
                (samples == -128) | (samples == 127)) / samples.size

    def snapshot(self):
        self._check_running()
        with self._lock:
            result = self._snapshot
        age = time.monotonic() - (result.received_at or self._started_at)
        if age > SOURCE_TTL:
            raise self._error("TETRA decoder stopped publishing status")
        return replace(result, input_clipped_percent=self._input_clipped_percent)

    def read_audio(self):
        self._check_running()
        return self._take_audio()

    def _take_audio(self):
        with self._lock:
            pcm = b"".join(self._audio)
            self._audio.clear()
            self._audio_bytes = 0
        return self._interpolator.process(pcm) if pcm else np.empty(0, dtype=np.float32)

    def finish(self, timeout=None):
        """End input and return terminal status plus remaining 48 kHz audio.

        The bridge publishes a final status at EOF, including its last partial
        reporting interval. Wait for both process exit and pipe readers within
        one deadline; callers must still close the decoder in a finally block.
        Streaming methods remain unavailable once the helper has exited.
        """
        timeout = self.write_timeout if timeout is None else timeout
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("TETRA finish timeout must be finite and positive")
        self._check_running()
        process = self._process
        deadline = time.monotonic() + timeout

        def remaining():
            self._check_cancelled()
            delay = deadline - time.monotonic()
            if delay <= 0:
                raise self._error("TETRA decoder timed out finishing I/Q")
            return min(delay, 0.05)

        try:
            process.stdin.close()
        except OSError as exc:
            raise self._error("TETRA decoder input failed (%s)" % exc) from exc
        while True:
            try:
                returncode = process.wait(timeout=remaining())
                break
            except subprocess.TimeoutExpired:
                with self._lock:
                    failure = self._failure
                if failure:
                    raise self._error(failure)
        for thread in self._threads:
            while thread.is_alive():
                thread.join(timeout=remaining())
        self._check_cancelled()
        with self._lock:
            result, failure = self._snapshot, self._failure
        if failure:
            raise self._error(failure)
        if returncode != 0:
            raise self._error("TETRA decoder exited with status %d while finishing" % returncode)
        if not result.received_at:
            raise self._error("TETRA decoder finished without publishing status")
        return replace(result, input_clipped_percent=self._input_clipped_percent), self._take_audio()

    def close(self):
        process, self._process = self._process, None
        if process is not None:
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass
            for stop in (process.terminate, process.kill):
                if process.poll() is None:
                    try:
                        stop()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=0.3)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except OSError:
                    break
            for thread in self._threads:
                thread.join(timeout=0.3)
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()
        self._threads = []
        with self._lock:
            self._audio.clear()
            self._audio_bytes = 0
