# SPDX-License-Identifier: GPL-3.0-or-later
"""Local aircraft decoder pipes and readsb telemetry for the AIO receiver.

readsb owns no radio or network sockets here. It receives UC8 samples on stdin
and atomically publishes aircraft.json in a private temporary directory.
Restart the decoder whenever acquisition is interrupted: file input timestamps
are derived from the sample count, so a pause must not join two RF timelines.
JSON field names and units follow readsb's README-json.md.
"""
from __future__ import annotations

import collections
import json
import math
import os
import re
import select
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, replace

from .proto import HogCancelled, HogError, clean_text

FREQUENCY_MHZ = 1090.0
SAMPLE_RATE = 2_400_000
BLOCK_SAMPLES = 131_072
AIRCRAFT_TTL = 60.0
POSITION_TTL = 60.0
SOURCE_TTL = 5.0
_MAX_JSON = 4 * 1024 * 1024
_SIGNED_TO_UNSIGNED = bytes(n ^ 128 for n in range(256))
_ADDRESS = re.compile(r"~?[0-9a-fA-F]{6}\Z")
_NUMBER_FIELDS = {
    "alt_baro", "alt_geom", "gs", "ias", "tas", "mach", "track", "track_rate",
    "roll", "mag_heading", "true_heading", "baro_rate", "geom_rate", "nav_qnh",
    "nav_altitude_mcp", "nav_altitude_fms", "nav_heading", "lat", "lon", "nic",
    "rc", "seen_pos", "version", "nic_baro", "nac_p", "nac_v", "sil", "gva",
    "sda", "messages", "seen", "rssi", "wd", "ws", "oat", "tat",
}
_TEXT_FIELDS = {"flight", "type", "category", "emergency", "sil_type", "r", "t", "desc"}


def valid_address(value):
    return isinstance(value, str) and _ADDRESS.fullmatch(value) is not None


def database_flags(row):
    """readsb database metadata. Zero is an explicit value, distinct from missing."""
    flags = row.get("dbFlags")
    if type(flags) is int and 0 <= flags <= 0xffff:
        return flags
    return None


def valid_contact(value):
    """ACARS carries a registration, never manufacture an ICAO address for it."""
    return valid_address(value) or (
        isinstance(value, str) and re.fullmatch(r"@[A-Z0-9][A-Z0-9-]{1,6}", value) is not None)


def number(value):
    """A finite int or float reading; a bool is a flag, not a number."""
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True)
class Snapshot:
    aircraft: tuple[dict, ...] = ()
    messages: int = 0
    updated_at: float = 0.0
    received_at: float = 0.0
    source_time: float = 0.0
    decoder_started_at: float = 0.0
    source: str = "1090"
    modeac: int = 0
    modeac_codes: tuple[tuple[str, int], ...] = ()
    # Extra display time for cached reports. Decoder and replay snapshots
    # never acquire the scan window.
    scan_period: float = 0.0


class MessageRate:
    """Recent decoded messages per second, measured between source documents.

    Display refreshes do not create observations. A five-second window keeps
    the rate useful while quiet reception still reports a measured zero; lost
    telemetry and interrupted acquisition instead return an unavailable rate.
    """

    def __init__(self):
        self._samples = collections.deque(maxlen=64)
        self._observed_at = None
        self._decoder_started_at = None

    def update(self, snapshot, *, now=None, available=True):
        now = time.monotonic() if now is None else now
        if (not available or snapshot is None or not number(now)
                or not number(snapshot.source_time) or snapshot.source_time <= 0
                or not number(snapshot.updated_at)
                or not 0 <= now - snapshot.updated_at <= SOURCE_TTL
                or type(snapshot.messages) is not int or snapshot.messages < 0):
            self._samples.clear()
            self._observed_at = None
            self._decoder_started_at = None
            return None
        if (snapshot.decoder_started_at != self._decoder_started_at
                or self._observed_at is not None and now < self._observed_at):
            self._samples.clear()
        self._observed_at = now
        self._decoder_started_at = snapshot.decoder_started_at
        stamp, messages = snapshot.source_time, snapshot.messages
        if self._samples:
            previous_stamp, previous_messages = self._samples[-1]
            if (stamp < previous_stamp or messages < previous_messages
                    or stamp - previous_stamp > SOURCE_TTL):
                self._samples.clear()
        if not self._samples or stamp != self._samples[-1][0]:
            self._samples.append((stamp, messages))
        while len(self._samples) > 1 and self._samples[0][0] < stamp - 5.0:
            self._samples.popleft()
        if len(self._samples) < 2:
            return None
        first_stamp, first_messages = self._samples[0]
        last_stamp, last_messages = self._samples[-1]
        rate = (last_messages - first_messages) / (last_stamp - first_stamp)
        return rate if math.isfinite(rate) else None


def normalize_snapshot(data, *, wall_time=None, monotonic=None):
    """Validate a decoder document; missing telemetry remains missing.

    Ages are measured relative to updated_at. Consumers add elapsed monotonic
    time to each row's seen / seen_pos; zero is a valid field value.
    """
    wall_time = time.time() if wall_time is None else wall_time
    monotonic = time.monotonic() if monotonic is None else monotonic
    if not isinstance(data, dict) or not number(data.get("now")):
        raise HogError("Aircraft decoder returned an invalid timestamp")
    if not isinstance(data.get("aircraft"), list):
        raise HogError("Aircraft decoder returned an invalid aircraft list")
    messages = data.get("messages", 0)
    if type(messages) is not int or not 0 <= messages < 2 ** 63:
        # A larger count cannot be divided into a rate.
        raise HogError("Aircraft decoder returned an invalid message count")
    source_time = float(data["now"])
    delay = max(0.0, wall_time - source_time)
    rows = {}
    for raw in data["aircraft"][:10_000]:
        if not isinstance(raw, dict):
            continue
        address = raw.get("hex")
        seen = raw.get("seen")
        if not valid_address(address):
            continue
        if not number(seen) or seen < 0 or seen + delay > AIRCRAFT_TTL:
            continue
        row = {"hex": address.upper(), "seen": float(seen)}
        flags = database_flags(raw)
        if flags is not None and not address.startswith("~"):
            row["dbFlags"] = flags
        for key in _NUMBER_FIELDS:
            value = raw.get(key)
            if number(value):
                row[key] = value
        for key in _TEXT_FIELDS:
            value = raw.get(key)
            if isinstance(value, str):
                row[key] = clean_text(value, 80).strip()
        if raw.get("alt_baro") == "ground":
            row["alt_baro"] = "ground"
        squawk = raw.get("squawk")
        if isinstance(squawk, str) and re.fullmatch(r"[0-7]{4}", squawk):
            row["squawk"] = squawk
        for key in ("alert", "spi"):
            if type(raw.get(key)) is bool or type(raw.get(key)) is int and raw[key] in (0, 1):
                row[key] = bool(raw[key])
        modes = raw.get("nav_modes")
        if isinstance(modes, list):
            row["nav_modes"] = tuple(value for value in modes if value in
                                      ("autopilot", "vnav", "althold", "approach", "lnav", "tcas"))
        for key in ("mlat", "tisb"):
            if isinstance(raw.get(key), list):
                row[key] = tuple(value for value in raw[key] if isinstance(value, str)
                                 and value in _NUMBER_FIELDS)
        lat, lon, age = row.get("lat"), row.get("lon"), row.get("seen_pos")
        if (lat is None or lon is None or age is None or not -90 <= lat <= 90
                or not -180 <= lon <= 180 or age < 0 or age + delay > POSITION_TTL):
            for key in ("lat", "lon", "seen_pos"):
                row.pop(key, None)
        rows[address.upper()] = row
    return Snapshot(tuple(rows[key] for key in sorted(rows)), messages,
                    monotonic - delay, monotonic, source_time)


def traffic_picture(previous, current, now, *, retiring=False, scan_period=None):
    """Merge last observations without extending their timestamps on each retune."""
    if previous is None and not retiring:
        return current
    if scan_period is None:
        scan_period = previous.scan_period if previous is not None else 0.0
    contacts = {}
    for document in (previous, current):
        if document is None:
            continue
        elapsed = max(0.0, now - document.updated_at)
        # A longer scan may extend a visible observation, never revive one
        # that already expired. Decoder documents have no extra allowance.
        allowance = min(document.scan_period, scan_period)
        for report in document.aircraft:
            age = report["seen"] + elapsed
            if age > AIRCRAFT_TTL + (allowance if report.get("_retained") else 0):
                continue
            row = dict(report, seen=age)
            if "seen_pos" in row:
                row["seen_pos"] += elapsed
                if row["seen_pos"] > POSITION_TTL + (allowance if row.get("_retained_position") else 0):
                    for field in ("lat", "lon", "seen_pos", "_retained_position", "_fix_track"):
                        row.pop(field, None)
                elif retiring:
                    row["_retained_position"] = True
            if retiring:
                row["_retained"] = True
                row.pop("voice_channel", None)
                row.pop("seen_voice", None)
            elif "seen_voice" in row:
                row["seen_voice"] += elapsed

            # Decoders normalize ICAO, ~non-ICAO and @registration keys.
            # A newer message need not contain a newer position.
            key = row["hex"].upper()
            old = contacts.get(key)
            if old is not None:
                # Prefer the live copy on a tie. readsb rounds message
                # ages to tenths and fix ages to milliseconds.
                if old["seen"] + 0.1 < age:
                    row, old = old, row
                if old.get("seen_pos", math.inf) + 0.001 < row.get("seen_pos", math.inf):
                    for field in ("lat", "lon", "seen_pos"):
                        row[field] = old[field]
                    row["_retained_position"] = old.get("_retained_position", False)
                    # Orient the marker as observed at the fix. Never publish
                    # this borrowed track as current decoder telemetry.
                    row["_fix_track"] = old.get("_fix_track", old.get("track"))
            contacts[key] = row
    if not contacts and retiring:
        return None
    return Snapshot(tuple(contacts.values()), updated_at=now,
                    decoder_started_at=current.decoder_started_at if current else 0.0,
                    source=current.source if current else "1090", scan_period=scan_period)


def source_is_fresh(snapshot, now=None):
    now = time.monotonic() if now is None else now
    return (snapshot is not None and number(now) and number(snapshot.source_time)
            and snapshot.source_time > 0 and number(snapshot.updated_at)
            and 0 <= now - snapshot.updated_at <= SOURCE_TTL)


def fresh_snapshot(snapshot, now=None):
    """Expire a stopped source and old rows without presenting them as live."""
    now = time.monotonic() if now is None else now
    elapsed = max(0.0, now - snapshot.updated_at)
    rows = []
    if snapshot.received_at and elapsed <= SOURCE_TTL:
        for original in snapshot.aircraft:
            if original["seen"] + elapsed > AIRCRAFT_TTL:
                continue
            row = original.copy()
            if row.get("seen_pos", 0) + elapsed > POSITION_TTL:
                for key in ("lat", "lon", "seen_pos"):
                    row.pop(key, None)
            rows.append(row)
    return replace(snapshot, aircraft=tuple(rows))


class IQDecoder:
    """One private child. Drain stdout during writes to avoid a pipe deadlock."""

    def __init__(self, cancelled=None, executable="readsb", write_timeout=0.5):
        if not math.isfinite(write_timeout) or write_timeout <= 0:
            raise ValueError("Aircraft decoder write timeout must be finite and positive")
        self.cancelled = cancelled or (lambda: False)
        self.executable = executable
        self.write_timeout = write_timeout
        self._process = None
        self._directory = None
        self._stderr_thread = None
        self._stderr = collections.deque(maxlen=8)
        self._stdout = None
        self._partial = b""
        self._started_at = 0.0
        self._clock_origin = None

    def _check_cancelled(self):
        if self.cancelled():
            raise HogCancelled()

    def _error(self, message):
        detail = clean_text(b"".join(self._stderr).decode("utf-8", errors="replace"), 600).strip()
        return HogError("%s%s" % (message, ": " + detail if detail else ""))

    def command(self):
        raise NotImplementedError

    def consume(self, line):
        raise NotImplementedError

    def _read_output(self):
        if self._stdout is None:
            return
        try:
            chunk = os.read(self._stdout, 65536)
        except BlockingIOError:
            return
        except OSError as exc:
            raise HogError("Aircraft decoder output failed: %s" % exc) from exc
        if not chunk:
            raise self._error("Aircraft decoder stopped")
        lines = (self._partial + chunk).split(b"\n")
        self._partial = lines.pop()
        if len(self._partial) > 65536:
            raise HogError("Aircraft decoder output line too long")
        for line in lines:
            self.consume(line)

    def start(self):
        self._check_cancelled()
        if self._process is not None and self._process.poll() is None:
            return
        self.close()
        self._stderr.clear()
        self._partial = b""
        self._started_at = time.monotonic()
        self._clock_origin = (self._started_at, time.time())
        try:
            self._process = subprocess.Popen(
                self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, bufsize=0)
            os.set_blocking(self._process.stdin.fileno(), False)
            self._stdout = self._process.stdout.fileno()
            os.set_blocking(self._stdout, False)
            error_pipe = self._process.stderr

            def collect_errors():
                try:
                    while True:
                        chunk = error_pipe.read(512)
                        if not chunk:
                            break
                        self._stderr.append(chunk)
                except (OSError, ValueError):
                    pass

            self._stderr_thread = threading.Thread(target=collect_errors,
                                                    name="hog-aircraft-errors", daemon=True)
            self._stderr_thread.start()
        except OSError as exc:
            self.close()
            raise HogError("Cannot start aircraft decoder: %s" % exc) from exc

    def _check_running(self):
        self._check_cancelled()
        if self._process is None or self._process.poll() is not None:
            raise self._error("Aircraft decoder stopped; check %s installation" % self.executable)

    def feed(self, iq, *, header=b""):
        """Feed complete signed 8-bit I/Q pairs, preserving arbitrary boundaries."""
        self._check_running()
        if not isinstance(iq, bytes) or len(iq) % 2:
            raise HogError("Aircraft decoder needs complete signed I/Q byte pairs")
        payload = memoryview(header + iq.translate(_SIGNED_TO_UNSIGNED))
        deadline = time.monotonic() + self.write_timeout
        try:
            while payload:
                self._check_running()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._error("Aircraft decoder stalled; I/Q processing could not keep up")
                inputs = [] if self._stdout is None else [self._stdout]
                ready, writable, _ = select.select(inputs, [self._process.stdin.fileno()], [],
                                                   min(remaining, 0.05))
                if ready:
                    self._read_output()
                if not writable:
                    continue
                try:
                    written = os.write(self._process.stdin.fileno(), payload)
                except BlockingIOError:
                    continue
                if written <= 0:
                    raise self._error("Aircraft decoder stopped accepting I/Q")
                payload = payload[written:]
        except OSError as exc:
            raise self._error("Aircraft decoder input failed (%s)" % exc) from exc

    def close(self):
        process, self._process = self._process, None
        if process is not None:
            if process.stdin is not None:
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
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=0.3)
            if process.stderr is not None:
                process.stderr.close()
            if process.stdout is not None:
                process.stdout.close()
        self._stdout = None
        self._stderr_thread = None
        if self._directory is not None:
            self._directory.cleanup()
            self._directory = None


class Decoder(IQDecoder):
    """Keep anonymous 16-bit Mode A/C replies apart from addressed traffic."""

    def __init__(self, cancelled=None, executable="readsb", write_timeout=0.5, *, receiver=None):
        super().__init__(cancelled, executable, write_timeout)
        self.receiver = receiver
        self._reset()

    def _reset(self):
        self._snapshot, self._stamp = Snapshot(), None
        self._modeac = 0
        self._codes = collections.Counter()

    def command(self):
        executable = shutil.which(self.executable)
        if executable is None:
            raise HogError("Aircraft detection needs readsb on PATH; install readsb with ifile support")
        self._reset()
        self._directory = tempfile.TemporaryDirectory(prefix="hog-aircraft-")
        args = [executable, "--device-type", "ifile", "--ifile=-", "--iformat=UC8",
                "--write-json=" + self._directory.name, "--write-json-every=0.5",
                "--modeac", "--raw", "--no-fix"]
        if self.receiver is not None:
            # readsb can resolve compact position reports during short visits.
            # Only a coarse reference belongs in a subprocess command line.
            lat, lon = self.receiver
            args.extend(("--lat=%.1f" % lat, "--lon=%.1f" % lon, "--json-location-accuracy=0"))
        return args

    def consume(self, line):
        # AVR format. Ignore Mode S frames, which arrive through aircraft.json.
        if len(line) in (6, 18) and re.fullmatch(rb"(?:\*|@[\da-fA-F]{12})[0-7]{2}[\da-fA-F][0-7];", line):
            code = int(line[-5:-1], 16) & 0x7777  # discard SPI
            self._modeac += 1
            self._codes["%04x" % code] += 1

    def snapshot(self):
        self._check_running()
        self._read_output()
        path = os.path.join(self._directory.name, "aircraft.json")
        try:
            with open(path, "rb") as stream:
                stat = os.fstat(stream.fileno())
                stamp = (stat.st_mtime_ns, stat.st_ino, stat.st_size)
                if stamp != self._stamp:
                    payload = stream.read(_MAX_JSON + 1)
                    if len(payload) > _MAX_JSON:
                        raise HogError("Aircraft decoder snapshot exceeded its size limit")
                    data = json.loads(payload)
                    observed_at = time.monotonic()
                    if self._clock_origin is None:
                        # start() anchors the clocks; a decoder attached
                        # without it (tests) anchors them on its first document.
                        self._clock_origin = (observed_at, time.time())
                    monotonic_origin, wall_origin = self._clock_origin
                    # File samples keep readsb's startup epoch. System clock
                    # corrections must neither expire a healthy decoder nor
                    # conceal a growing processing delay.
                    wall_time = wall_origin + (observed_at - monotonic_origin)
                    snapshot = normalize_snapshot(data, wall_time=wall_time,
                                                  monotonic=observed_at)
                    # Rewrites of a stalled source must not refresh its age,
                    # and an older document must not roll observations back.
                    # ifile timestamps advance from samples, not later wall
                    # clock corrections. A restart resets the retained snapshot.
                    if snapshot.source_time > self._snapshot.source_time:
                        self._snapshot = replace(snapshot, decoder_started_at=self._started_at,
                                                 modeac=self._modeac,
                                                 modeac_codes=tuple(self._codes.most_common(8)))
                    self._stamp = stamp
        except FileNotFoundError:
            pass  # Normal until readsb publishes its first document.
        except (OSError, ValueError, RecursionError) as exc:
            raise HogError("Cannot read aircraft telemetry: %s" % exc) from exc
        now = time.monotonic()
        if self._snapshot.received_at:
            if now - self._snapshot.updated_at > SOURCE_TTL:
                raise self._error("Aircraft telemetry stopped updating")
        elif now - self._started_at > SOURCE_TTL:
            raise self._error("Aircraft decoder did not publish telemetry")
        return fresh_snapshot(self._snapshot, now)
