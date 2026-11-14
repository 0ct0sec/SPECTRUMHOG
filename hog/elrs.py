# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit, disarmed bench connection to an external ELRS CRSF bridge.

This is the handset side of a bridge, not an ELRS RF implementation. The
bridge owns electrical polarity and half-duplex timing. No caller can change
channels here: throttle and all auxiliary channels stay at their minimum.
"""
from __future__ import annotations

import threading
import time

from . import crsf

STALE_SECONDS = 3.0
CHANNEL_PERIOD = 0.02
BIND_INTERVAL = 2.0


def _module_reply(frame):
    """Accept complete TX device-info or radio timing responses, never echoes."""
    p = frame.payload
    if len(p) < 3 or p[0] not in (0x00, crsf.ADDRESS_RADIO) or p[1] != crsf.ADDRESS_MODULE:
        return False
    if frame.type == 0x29:
        end = p.find(b"\0", 2)
        # Device name + NUL, serial/hardware/software uint32s, field count,
        # parameter version. Empty or unterminated names are not identities.
        return end > 2 and len(p) >= end + 1 + 14
    if frame.type == 0x3A:
        # Radio timing subtype, packet interval and signed timing offset.
        return p[2] == 0x10 and len(p) >= 11
    return False


def _serial_port(port, baudrate):
    import serial

    # Do not toggle boot/reset pins on a transmitter when opening its bridge.
    stream = serial.Serial(port=None, baudrate=baudrate, bytesize=8, parity="N", stopbits=1,
                           timeout=0, write_timeout=0.1, exclusive=True,
                           xonxoff=False, rtscts=False, dsrdtr=False)
    stream.dtr = False
    stream.rts = False
    stream.port = port
    try:
        stream.open()
    except Exception:
        stream.close()
        raise
    return stream


class ElrsLink:
    """One explicitly opened port; failures never reconnect or bind by themselves."""

    transport = "module-bridge"
    supports_bind = True
    baudrates = (400000, 420000)
    _port_label = "ELRS bridge"
    _configured_detail = "Press c to open the configured CRSF bridge."
    _unconfigured_detail = "Set --elrs-port to a CRSF bridge; C5 spectrum USB is not that bridge."
    _connecting_detail = "Opening CRSF bridge; throttle and AUX1 requested low."
    _closing_detail = "CRSF bridge is still closing; reconnect is blocked."
    _stopped_detail = "CRSF output stopped; no flight or landing command was sent."
    _thread_name = "hog-elrs"

    def __init__(self, port=None, baudrate=400000, *, serial_factory=None, clock=None):
        if port is not None and (not isinstance(port, str) or not port or "\0" in port):
            raise ValueError(self._port_label + " needs a non-empty serial path")
        if type(baudrate) is not int or baudrate not in self.baudrates:
            raise ValueError(self._port_label + " baud must be " + " or ".join(map(str, self.baudrates)))
        self.port = port or ""
        self.baudrate = baudrate
        self._factory = serial_factory or _serial_port
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._closing = False
        self._status = "disconnected" if self.port else "unconfigured"
        self._detail = (self._configured_detail if self.port else
                        "No ELRS serial port selected.")
        self._reset_session()

    def _reset_session(self):
        self._parser = crsf.Parser()
        self._telemetry = crsf.Telemetry()
        self._frames_rx = 0
        self._frames_tx = 0
        self._last_rx = None
        self._bind_pending = False
        self._bind_requested = False
        self._last_bind = None

    def connect(self):
        with self._lock:
            if not self.port:
                self._detail = self._unconfigured_detail
                return
            if self._closing or (self._thread is not None and self._thread.is_alive()):
                return
            self._reset_session()
            self._stop.clear()
            self._status = "connecting"
            self._detail = self._connecting_detail
            self._thread = threading.Thread(target=self._run, name=self._thread_name, daemon=True)
            self._thread.start()

    def close(self):
        with self._lock:
            if self._closing:
                return
            self._closing = True
            self._stop.set()
            thread = self._thread
            self._bind_pending = False
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.5)
        with self._lock:
            self._closing = False
            if thread is not None and thread.is_alive():
                self._status = "error"
                self._detail = self._closing_detail
            else:
                self._status = "disconnected" if self.port else "unconfigured"
                self._detail = (self._stopped_detail if self.port else
                                "No ELRS serial port selected.")

    def bind(self):
        """Queue one TX bind command, after a recent valid inbound CRSF reply."""
        now = self._clock()
        with self._lock:
            if (self._status != "connected" or self._stop.is_set() or self._last_rx is None
                    or not 0 <= now - self._last_rx < STALE_SECONDS):
                self._detail = "Bind needs an open bridge with fresh inbound CRSF replies."
                return False
            if self._bind_pending or (self._last_bind is not None and now - self._last_bind < BIND_INTERVAL):
                return False
            self._bind_pending = True
            self._detail = "TX bind queued; the receiver must also be in binding mode."
            return True

    def snapshot(self):
        now = self._clock()
        with self._lock:
            live = self._status == "connected" and not self._stop.is_set()
            fields = self._telemetry.snapshot(now, stale_after=STALE_SECONDS)
            if not live:
                for field in fields.values():
                    field["stale"] = True
            def fresh(stamp):
                return live and stamp is not None and 0 <= now - stamp < STALE_SECONDS
            return {
                "transport": self.transport,
                "capabilities": {"bind": self.supports_bind, "telemetry": True},
                "status": self._status, "detail": self._detail,
                "port": self.port, "baudrate": self.baudrate,
                "frames_rx": self._frames_rx, "frames_tx": self._frames_tx,
                "crc_errors": self._parser.crc_errors,
                "telemetry": fields,
                "link_fresh": fresh(self._telemetry.last_link_at),
                "flight_fresh": fresh(self._telemetry.last_flight_at),
                "bind_requested": self._bind_requested,
            }

    def _write(self, stream, packet):
        if self._stop.is_set():
            return False
        written = stream.write(packet)
        if written != len(packet):
            raise OSError("Short CRSF write; connection stopped")
        with self._lock:
            self._frames_tx += 1
        return True

    def _receive(self, data, now):
        with self._lock:
            for frame in self._parser.feed(data):
                # Ignore bridge echo of handset frames. CRC-valid output is
                # neither a module reply nor evidence of a connected drone.
                if frame.address not in (0x00, 0xC8, crsf.ADDRESS_RADIO):
                    continue
                decoded = self._telemetry.update(frame, now)
                # Device info and radio timing replies allow binding before
                # there is any receiver telemetry. Check their direction too.
                if decoded or _module_reply(frame):
                    self._frames_rx += 1
                    self._last_rx = now

    def _run(self):
        stream = None
        try:
            stream = self._factory(self.port, self.baudrate)
            if self._stop.is_set():
                return
            # Drop buffered bytes from a previous bridge session. They must
            # not make the newly opened link appear fresh.
            stream.reset_input_buffer()
            with self._lock:
                if self._stop.is_set():
                    return
                self._status = "connected"
                self._detail = "Bridge open; awaiting CRSF replies. Output: throttle/AUX low."
            channels = crsf.channels_frame()
            ping = crsf.encode_frame(0x28, bytes((crsf.ADDRESS_MODULE, crsf.ADDRESS_RADIO)))
            next_channels = next_ping = self._clock()
            while not self._stop.is_set():
                now = self._clock()
                if now >= next_channels:
                    self._write(stream, channels)
                    next_channels = now + CHANNEL_PERIOD
                if now >= next_ping:
                    self._write(stream, ping)
                    next_ping = now + 1.0
                data = stream.read(4096)
                if data:
                    self._receive(data, self._clock())
                with self._lock:
                    send_bind = self._bind_pending
                    self._bind_pending = False
                    checked_at = self._clock()
                    fresh = self._last_rx is not None and 0 <= checked_at - self._last_rx < STALE_SECONDS
                    send_bind = send_bind and fresh
                    if send_bind:
                        # Reserve the interval before a potentially slow write:
                        # repeated keys must not queue another command in flight.
                        self._last_bind = checked_at
                if send_bind and self._write(stream, crsf.bind_frame()):
                    with self._lock:
                        self._bind_requested = True
                        self._detail = "TX bind sent; success and drone identity are not confirmed."
                self._stop.wait(min(CHANNEL_PERIOD, max(0, next_channels - self._clock())))
        except (OSError, ValueError, ImportError) as exc:
            with self._lock:
                self._status = "error"
                # UI sanitizes terminal text. Keep errors bounded here too.
                self._detail = "CRSF stopped: " + str(exc)[:240]
                self._bind_pending = False
        finally:
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
