# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent AC1200 scans alongside the AIO acquisition thread.

Only this thread opens or commands its Wi-Fi receiver. Results share the UI's
survey fields, while failures and diagnostics have their own Wi-Fi fields.
Nothing here changes the spectrum receiver's mode, tuning or stream state.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass, field
import math
import threading
import time

from .ac1200 import SURVEY_CHANNELS, frequency_channel, validate_survey
from .proto import HogCancelled, HogError, clean_text


DWELLS = (20, 60, 120, 250, 500, 1000, 1500)


@dataclass
class _Request:
    name: str
    args: tuple
    done: threading.Event = field(default_factory=threading.Event)


class WiFiWorker(threading.Thread):
    """One scan at startup/reconnect, then explicit, coalesced scan requests."""

    max_pending = 128

    def __init__(self, radio_factory, state, lock, *, auto_scan=True):
        super().__init__(name="hog-wifi", daemon=True)
        self.radio_factory = radio_factory
        self.state = state
        self.lock = lock
        self.radio = None
        self.retry_s = 2.0
        self.health_period_s = 2.0
        self._stop_requested = threading.Event()
        self._condition = threading.Condition()
        self._commands = collections.deque()
        self.auto_scan = auto_scan
        self._want_scan = auto_scan
        self._want_status = False
        self._suspended = threading.Event()
        self._released = threading.Event()
        self._unsafe_scan = False
        self._band_before_select = None     # the scope's band while one channel is selected
        self.activity_done = threading.Event()
        if not auto_scan:
            self.activity_done.set()
        with self.lock:
            self.state.wifi_status = {"idle": not auto_scan}
        self._next_connect = 0.0
        self._next_health = 0.0

    def suspend(self, timeout=2.0):
        """Wait for completed scanning and closed ownership; never infer a
        stopped kernel scan from cancelling an iw process. A timeout leaves
        I/Q blocked and lets the scan finish under its original owner.
        """
        with self._condition:
            self._released.clear()
            self._suspended.set()
            if self.ident is None and self.radio is None:
                self._released.set()
            self._condition.notify_all()
        return self._released.wait(timeout)

    def resume(self):
        with self._condition:
            self._released.clear()
            self._suspended.clear()
            self._condition.notify_all()

    def post(self, name, *args):
        """Acknowledge applied intent, not scan completion; quit cancels reads."""
        request = _Request(name, args)
        if name == "quit":
            self._stop_requested.set()
            request.done.set()
            with self._condition:
                self._condition.notify_all()
            return request.done
        overflow = False
        with self._condition:
            if self._stop_requested.is_set():
                request.done.set()
            elif name in ("scan", "status") and not args and self._commands and self._commands[-1].name == name:
                return self._commands[-1].done
            elif len(self._commands) >= self.max_pending:
                overflow = True
                request.done.set()
            else:
                if name in ("scan", "select", "status"):
                    self.activity_done.clear()
                self._commands.append(request)
                self._condition.notify()
        if overflow:
            self._error("Wi-Fi command queue is full; retry after pending controls apply")
        return request.done

    def _log(self, message):
        with self.lock:
            self.state.log.append("%s Wi-Fi: %s" % (time.strftime("%H:%M:%S"), clean_text(message, 300)))

    def _error(self, message):
        message = clean_text(str(message), 300)
        with self.lock:
            changed = self.state.wifi_error != message
            self.state.wifi_error = message
        if changed:
            self._log(message)

    def _close(self):
        radio, self.radio = self.radio, None
        if radio is not None:
            try:
                radio.close()
            except Exception:  # noqa: BLE001 - cleanup must not strand the other receiver
                self._unsafe_scan = True
        with self.lock:
            self.state.wifi_connected = False
            self.state.survey_running = False

    def _lost(self, error):
        self._close()
        self._error(error)
        self._next_connect = time.monotonic() + self.retry_s

    def _connect(self):
        self.radio = self.radio_factory()
        self.radio.cancelled = self._stop_requested.is_set
        info = self.radio.open()
        with self.lock:
            self.state.wifi_connected = True
            self.state.wifi_device = "%s on %s" % (info.family, self.radio.port_name)
            self.state.wifi_caps = frozenset(info.caps)
            self.state.wifi_channels = tuple(self.radio.channels)
            self.state.wifi_status = {}
            self.state.wifi_status_time = 0.0
            self.state.wifi_error = ""
        self._want_scan = self._want_scan or self.auto_scan
        self._want_status = True
        self._next_health = time.monotonic() + self.health_period_s
        self._log("connected: %s" % self.state.wifi_device)

    def _refresh_status(self):
        status = self.radio.hog_status()
        with self.lock:
            self.state.wifi_status = dict(status)
            self.state.wifi_status_time = time.time()
            self.state.wifi_channels = tuple(self.radio.channels)

    def _control(self, key):
        if key not in ("b", "d", "LEFT", "RIGHT"):
            raise HogError("unknown Wi-Fi survey control")
        with self.lock:
            s = self.state
            if key != "d":
                self._band_before_select = None     # the scope was chosen by hand
            if key == "b":
                bands = (0, 2, 5, 6)
                index = bands.index(s.survey_band) if s.survey_band in bands else -1
                s.survey_band = bands[(index + 1) % len(bands)]
                s.survey_channel = 0
            elif key == "d":
                s.survey_dwell_ms = next((ms for ms in DWELLS if ms > s.survey_dwell_ms), DWELLS[0])
            else:
                if s.survey_band == 0:
                    s.survey_band = 2
                available = tuple(self.radio.channels) if self.radio is not None else ()
                channels = (0,) + (tuple(ch for band, ch, _ in available if band == s.survey_band)
                                   if available else SURVEY_CHANNELS.get(s.survey_band, ()))
                index = channels.index(s.survey_channel) if s.survey_channel in channels else 0
                s.survey_channel = channels[(index + (-1 if key == "LEFT" else 1)) % len(channels)]

    def _apply(self, request):
        name, args = request.name, request.args
        if name == "scan" and not args:
            self._want_scan = True
        elif name == "status" and not args:
            self._want_status = True
        elif name == "control" and len(args) == 1:
            self._control(args[0])
        elif name == "select" and len(args) == 1 and type(args[0]) in (int, float) and args[0] == 0:
            # Release a selected channel: the scope it was narrowed from again.
            with self.lock:
                if self._band_before_select is not None:
                    self.state.survey_band = self._band_before_select
                self.state.survey_channel = 0
            self._band_before_select = None
            self._want_scan = True
        elif name == "select" and len(args) == 1:
            try:
                mhz = args[0]
                if type(mhz) not in (int, float) or not math.isfinite(mhz) or mhz != int(mhz):
                    raise ValueError("not a channel centre")
                band, channel = frequency_channel(int(mhz))
                if not band or not channel:
                    raise ValueError("not a Wi-Fi frequency")
                with self.lock:
                    dwell = self.state.survey_dwell_ms
                validate_survey(dwell, band, channel)
            except (TypeError, ValueError):
                raise HogError("Select a supported Wi-Fi channel frequency") from None
            with self.lock:
                if not self.state.survey_channel:
                    self._band_before_select = self.state.survey_band
                self.state.survey_band = band
                self.state.survey_channel = channel
            self._want_scan = True
        else:
            raise HogError("unsupported Wi-Fi command: %s" % clean_text(name, 60))

    def _drain(self, timeout=0.0):
        # Apply queued settings in order, then do one scan with the final scope.
        # Taking one bounded batch also prevents key-repeat from starving scans.
        with self._condition:
            if not self._commands and not self._stop_requested.is_set() and timeout:
                self._condition.wait(timeout)
            requests = tuple(self._commands)
            self._commands.clear()
        for request in requests:
            try:
                if not self._stop_requested.is_set():
                    self._apply(request)
            except (HogError, TypeError, ValueError) as exc:
                self._error(exc)
            finally:
                request.done.set()

    def _scan(self):
        with self.lock:
            s = self.state
            dwell, band, channel = s.survey_dwell_ms, s.survey_band, s.survey_channel
            s.survey_running = True
            s.wifi_error = ""
        try:
            self._unsafe_scan = True
            result = self.radio.survey(dwell, band, channel=channel)
            self._unsafe_scan = False
            best = {}
            for ap in result["aps"]:
                identity = (ap[0], ap[1])
                previous = best.get(identity)
                if previous is None or ap[2] > previous[2]:
                    best[identity] = ap
            aps = sorted(best.values(), key=lambda ap: (-ap[2], ap[1], ap[0]))
            scope = result.get("scope") or "%s, %s; %d ms/channel requested, driver-timed dwell" % (
                {0: "all enabled bands", 2: "2.4 GHz", 5: "5 GHz", 6: "6 GHz"}[band],
                "channel %d" % channel if channel else "all enabled channels", dwell)
            with self.lock:
                s.aps = aps
                s.wifi_details = dict(result.get("details") or {})
                s.survey_time = time.time()
                s.survey_scope = scope
                s.wifi_channels = tuple(self.radio.channels)
            self._log("survey: %d access points" % len(aps))
            self._refresh_status()
        finally:
            with self.lock:
                self.state.survey_running = False

    def run(self):
        try:
            while not self._stop_requested.is_set():
                self._drain()
                if self._stop_requested.is_set():
                    break
                if self._suspended.is_set():
                    self._close()
                    with self._condition:
                        if self._suspended.is_set() and not self._unsafe_scan:
                            self._released.set()
                    with self.lock:
                        self.state.wifi_status = {"idle": True}
                    self._drain(0.1)
                    continue
                if self.radio is None:
                    if not self.auto_scan and not self._want_scan and not self._want_status:
                        with self._condition:
                            if not self._commands:
                                self.activity_done.set()
                        self._drain(0.1)
                        continue
                    wait = self._next_connect - time.monotonic()
                    if wait > 0:
                        self._drain(min(wait, 0.1))
                        continue
                    try:
                        self._connect()
                    except HogCancelled:
                        break
                    except (HogError, OSError) as exc:
                        self._lost("connect failed: %s" % exc)
                        continue
                    except Exception as exc:  # noqa: BLE001 - keep failure separate from AIO
                        self._lost("internal connect error: %s: %s" % (type(exc).__name__, exc))
                        continue
                    # Settings may have arrived while USB discovery was waiting.
                    self._drain()
                    if self._suspended.is_set():
                        continue
                if self._stop_requested.is_set():
                    break
                try:
                    if self._want_status:
                        self._want_status = False
                        self._refresh_status()
                    if self._want_scan:
                        self._want_scan = False
                        self._scan()
                    now = time.monotonic()
                    if now >= self._next_health:
                        self._next_health = now + self.health_period_s
                        # The backend checks for disappearance or a changed PHY
                        # without asking the chip anything. A client that has
                        # no such check is asked for its temperature instead.
                        (getattr(self.radio, "present", None) or self.radio.temperature)()
                except HogCancelled:
                    break
                except OSError as exc:
                    self._lost("receiver failed: %s" % exc)
                    continue
                except HogError as exc:
                    self._error(exc)  # Permission, timeout and busy failures need an explicit rescan.
                except Exception as exc:  # noqa: BLE001 - a Wi-Fi bug must not stop the other radio
                    self._error("internal error: %s: %s" % (type(exc).__name__, exc))
                if not self.auto_scan and not self._want_scan and not self._want_status:
                    self._close()
                    with self.lock:
                        self.state.wifi_status["idle"] = True
                with self._condition:
                    if not self._want_scan and not self._want_status and not self._commands:
                        self.activity_done.set()
                self._drain(0.1)
        finally:
            self._stop_requested.set()
            self._close()
            self._drain()
