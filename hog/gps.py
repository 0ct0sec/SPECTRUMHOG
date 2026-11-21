# SPDX-License-Identifier: GPL-3.0-or-later
"""A bounded, optional gpsd watcher for the aircraft display.

No radio or serial device is claimed here. gpsd owns the GNSS receiver; this
client only subscribes to its JSON reports. Wire format: gpsd.io/gpsd_json.html.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import math
import socket
import threading
import time

FIX_TTL = 5.0
MAX_LINE = 16 * 1024
DEFAULT_ENDPOINT = ("127.0.0.1", 2947)
_WATCH = b'?WATCH={"enable":true,"json":true};\n'


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True)
class Fix:
    lat: float
    lon: float
    mode: int
    updated_at: float

    @property
    def receiver(self):
        return self.lat, self.lon


@dataclass(frozen=True)
class Status:
    fix: Fix | None = None
    connected: bool = False
    text: str = "GPS waiting for gpsd"


class Client:
    """Background watcher with bounded buffers and prompt, repeatable shutdown."""

    def __init__(self, endpoint=DEFAULT_ENDPOINT):
        self.endpoint = endpoint
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._socket = None
        self._status = Status()
        self._epoch = None
        self._epoch_at = None
        self._candidate_epoch = None
        self._candidate_at = None
        # gpsd multiplexes every receiver it owns onto one WATCH. Follow one
        # device at a time: two receivers' epochs interleave and would revoke
        # each other's fix as "time moved backwards" on every other report.
        self._device = None
        # Last complete fix, or the start of clock verification. Repeated and
        # partial reports must not extend our preference for a stale source.
        self._device_at = None

    def start(self):
        with self._lock:
            if self._thread is None and not self._stop.is_set():
                thread = threading.Thread(target=self._run, name="hog-gpsd", daemon=True)
                thread.start()
                self._thread = thread

    def close(self):
        self._stop.set()
        with self._lock:
            conn = self._socket
            self._status = Status(text="GPS stopped")
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)

    def snapshot(self, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            status = self._status
        if status.fix is not None and not 0 <= now - status.fix.updated_at <= FIX_TTL:
            return Status(connected=status.connected, text="GPS fix stale")
        return status

    def _connected(self):
        with self._lock:
            if self._stop.is_set():
                return
            self._epoch = None
            self._epoch_at = None
            self._candidate_epoch = self._candidate_at = None
            self._device = self._device_at = None
            self._status = Status(connected=True, text="GPS waiting for lock")

    def _disconnected(self):
        with self._lock:
            self._socket = None
            self._epoch = None
            self._epoch_at = None
            self._candidate_epoch = self._candidate_at = None
            self._device = self._device_at = None
            self._status = Status(text="GPS stopped" if self._stop.is_set()
                                  else "GPS unavailable - waiting for gpsd")

    def _report(self, data, *, now=None, wall_time=None):
        """Ignore ancillary reports; never let a SKY heartbeat renew a fix."""
        if not isinstance(data, dict):
            return
        kind = data.get("class")
        if kind == "ERROR":
            with self._lock:
                if not self._stop.is_set():
                    self._status = Status(connected=True, text="GPS gpsd error")
            return
        if kind != "TPV":
            return
        now = time.monotonic() if now is None else now
        wall_time = time.time() if wall_time is None else wall_time
        mode, lat, lon = data.get("mode"), data.get("lat"), data.get("lon")
        device = data.get("device")
        device = device if isinstance(device, str) else None
        with self._lock:
            # close() revokes the fix before joining. A report already read
            # by the worker must not revive it while shutdown is in progress.
            if self._stop.is_set():
                return
            located = type(mode) is int and mode in (2, 3)
            if self._device is not None and device != self._device:
                # Another receiver on the same gpsd. Stay with the followed
                # one while its fix is fresh, including a bounded opportunity
                # to verify its clock, then let another source take over.
                preferred = self._device_at is not None and 0 <= now - self._device_at <= FIX_TTL
                fix = self._status.fix
                fresh = fix is not None and 0 <= now - fix.updated_at <= FIX_TTL
                if preferred and (fresh or self._candidate_epoch is not None or not located):
                    return
                self._epoch = self._epoch_at = None
                self._candidate_epoch = self._candidate_at = None
            if self._device != device or self._device_at is None:
                self._device_at = now
            self._device = device
            if not located:
                self._epoch = None
                self._epoch_at = None
                self._candidate_epoch = self._candidate_at = None
                self._status = Status(connected=True, text="GPS no fix")
                return
            # gpsd can emit several partial TPVs per measurement. Keep an
            # earlier complete fix, without renewing it, while those arrive.
            if "lat" not in data or "lon" not in data:
                return
            if not (_number(lat) and _number(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
                self._status = Status(connected=True, text="GPS invalid position")
                return
            epoch = data.get("time")
            if "time" in data and not isinstance(epoch, str):
                self._status = Status(connected=True, text="GPS invalid time")
                return
            if isinstance(epoch, str):
                try:
                    stamp = datetime.fromisoformat(epoch.replace("Z", "+00:00"))
                    if stamp.tzinfo is None:
                        raise ValueError("GPS time needs a timezone")
                    epoch = stamp.timestamp()
                except (ValueError, OverflowError, OSError):
                    self._status = Status(connected=True, text="GPS invalid time")
                    return
                # Repeated reports of one epoch are not new measurements.
                if epoch == self._epoch or epoch == self._candidate_epoch:
                    return
                if self._epoch is not None and epoch < self._epoch:
                    # Revoke this report, then verify progression from the
                    # corrected clock instead of waiting for old UTC to return.
                    self._epoch = self._epoch_at = None
                    self._candidate_epoch, self._candidate_at = epoch, now
                    self._device_at = now
                    self._status = Status(connected=True, text="GPS time moved backwards")
                    return
                # A handheld can have a drifting/offline RTC. Accept a plausible
                # UTC stamp immediately; otherwise require the source clock to
                # advance with the monotonic clock before trusting its fix.
                if abs(wall_time - epoch) > FIX_TTL:
                    reference, received = ((self._candidate_epoch, self._candidate_at)
                                           if self._candidate_epoch is not None
                                           else (self._epoch, self._epoch_at))
                    progressing = (reference is not None and received is not None
                                   and epoch > reference and now > received
                                   and abs((epoch - reference) - (now - received)) <= 1.0)
                    if not progressing:
                        # Unconfirmed timestamps must not poison the accepted
                        # epoch if a receiver next corrects its startup clock.
                        if self._candidate_epoch is None:
                            self._device_at = now
                        self._candidate_epoch, self._candidate_at = epoch, now
                        self._status = Status(connected=True, text="GPS verifying time")
                        return
                self._epoch, self._epoch_at = epoch, now
                self._candidate_epoch = self._candidate_at = None
            else:
                self._epoch = None
                self._epoch_at = None
                self._candidate_epoch = self._candidate_at = None
            self._status = Status(Fix(float(lat), float(lon), mode, now), True,
                                  "GPS %dD lock" % mode)
            self._device_at = now

    def _listen(self, conn):
        buffer = bytearray()
        while not self._stop.is_set():
            try:
                chunk = conn.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                return
            buffer.extend(chunk)
            while b"\n" in buffer:
                line, _, tail = buffer.partition(b"\n")
                buffer = bytearray(tail)
                if len(line) > MAX_LINE:
                    raise OSError("gpsd report exceeds size limit")
                try:
                    self._report(json.loads(line))
                except (ValueError, UnicodeError, RecursionError):
                    pass  # gpsd explicitly permits truncated JSON reports.
            if len(buffer) > MAX_LINE:
                raise OSError("gpsd report exceeds size limit")

    def _run(self):
        while not self._stop.is_set():
            try:
                with socket.create_connection(self.endpoint, timeout=0.5) as conn:
                    conn.settimeout(0.5)
                    with self._lock:
                        self._socket = conn
                    if self._stop.is_set():
                        break
                    conn.sendall(_WATCH)
                    self._connected()
                    self._listen(conn)
            except OSError:
                pass
            finally:
                self._disconnected()
            self._stop.wait(2.0)
