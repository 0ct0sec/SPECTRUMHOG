# SPDX-License-Identifier: GPL-3.0-or-later
"""Direct, mutually exclusive AIO aircraft receivers. No feeds or radio-owning helpers."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import shutil
import struct
import time

from . import aircraft, aircraft_voice, user_config
from .iq_decoder import IQDecoder
from .proto import HogError, clean_text

HELPERS = Path.home() / ".local/lib/spectrumhog/aircraft"
DEFAULT_DWELL_S = 30
DWELL_SECONDS = (10, 30, 60, 120)


@dataclass(frozen=True)
class Source:
    label: str
    mhz: float
    rate: int
    program: str
    description: str
    channels: tuple = ()

    @property
    def title(self):
        return "%s %g MHz" % (self.label, self.mhz)

    @property
    def tuning(self):
        return "%g MHz" % self.mhz

    @property
    def registration_only(self):
        return self.program == "acarsdec"

    @property
    def picker_detail(self):
        if self.registration_only:
            return "%d channels, %.3f–%.3f MHz" % (len(self.channels), min(self.channels), max(self.channels))
        return self.description

    @property
    def rate_key(self):
        # Internal decoder rates are literal Hz, never entries in the LIVE cycle.
        return 0 if self.rate == aircraft.SAMPLE_RATE else self.rate


SOURCES = {
    "1090": Source("ADS-B", aircraft.FREQUENCY_MHZ, aircraft.SAMPLE_RATE, "readsb",
                   "Mode S, A/C, ADS-B, ADS-R, TIS-B"),
    "vdl2": Source("VDL2", 136.8, 1_050_000, "dumpvdl2", "Aircraft downlinks and XID fixes",
                   (136.675, 136.725, 136.775, 136.825, 136.875, 136.925, 136.975)),
    "acars": Source("ACARS", 131.4, 2_400_000, "acarsdec", "VHF registrations and flight IDs",
                    (130.825, 130.850, 131.125, 131.475, 131.525, 131.550, 131.725, 131.825, 131.850)),
    "acars-low": Source("ACARS", 129.7, 2_400_000, "acarsdec", "VHF registrations and flight IDs",
                        (129.125, 129.350, 130.025, 130.425, 130.450)),
    "glider": Source("Glider", 868.3, 1_000_000, "hog-traffic", "FLARM, OGN, ADS-L with RX fix",
                     (868.2, 868.4)),
    "p3i": Source("P3I", 869.4, 1_152_000, "hog-traffic", "PilotAware on 869.525 MHz", (869.525,)),
    "uat": Source("UAT", 978.0, 2_083_334, "dump978", "978 MHz UAT and TIS-B"),
}
DECODER_RATES = frozenset(s.rate_key for s in SOURCES.values() if s.rate_key)


class ScanRotation:
    """Prefer presets that decoded aircraft, while every preset earns another turn."""

    def __init__(self):
        self._last = {}
        self._turn = 0
        self._heard = False
        # Scan all can be selected mid-read on an already running decoder.
        self._since = time.monotonic()

    def observe(self, name, snapshot):
        # Keep even an early hit in a 120 s visit. A decoder can also span
        # successive visits, so a new document alone doesn't mean new traffic.
        if self._heard or snapshot.source != name or not aircraft.source_is_fresh(snapshot):
            return
        self._heard = any(not row.get("_retained") and snapshot.updated_at - row["seen"] >= self._since
                          for row in snapshot.aircraft)

    @property
    def preferred(self):
        return tuple(name for name, (_, heard) in self._last.items() if heard)

    def _priority(self, name):
        if name not in self._last:
            return math.inf, False
        turn, heard = self._last[name]
        # Count the upcoming turn too. Ties favour a hit, so even with only
        # two presets the busy one can earn a second dwell without a retune.
        wait = self._turn + 1 - turn
        return wait * (2 if heard else 1), heard

    def advance(self, current, *, completed):
        """Close the previous visit and rank the next one, before availability checks."""
        names = tuple(SOURCES)
        i = names.index(current)
        others = names[i + 1:] + names[:i]
        if completed:
            self._turn += 1
            self._last[current] = self._turn, self._heard
        self._heard = False
        self._since = time.monotonic()
        # Stable ties give new presets their normal first pass. An interruption
        # retries the current preset without scoring its partial dwell.
        if completed:
            return sorted((*others, current), key=self._priority, reverse=True)
        return [current, *sorted(others, key=self._priority, reverse=True)]


def registration_only(source, retained):
    """Keep the normal table and map controls while addressed traffic remains."""
    if not SOURCES[source].registration_only:
        return False
    if retained is None:
        return True
    elapsed = time.monotonic() - retained.updated_at
    lifetime = aircraft.AIRCRAFT_TTL + retained.scan_period
    return not any(not row["hex"].startswith("@") and row["seen"] + elapsed <= lifetime
                   for row in retained.aircraft)


def executable(source):
    name = source.program
    if name == "readsb":
        return shutil.which(name)
    return shutil.which(str(HELPERS / name)) or shutil.which(name)


def scan_members(names):
    """Validate a scan and keep the source picker's order, including offline presets."""
    if (not isinstance(names, (list, tuple)) or not 2 <= len(names) <= len(SOURCES)
            or any(not isinstance(name, str) or name not in SOURCES for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("Choose at least two distinct aircraft presets from " + ", ".join(SOURCES))
    return tuple(name for name in SOURCES if name in names)


def load_selection(*, with_members=False):
    """Return the starting preset, seconds per visit (zero holds it) and optionally the scan list."""
    members = tuple(SOURCES)
    try:
        with user_config.config_path("aircraft-source.json").open("rb") as stream:
            raw = stream.read(1025)
            if len(raw) > 1024:
                raise ValueError("Invalid aircraft source file")
            value = json.loads(raw)
    except FileNotFoundError:
        value = "1090"
    if isinstance(value, dict) and value.get("source") == "all":
        dwell = value.get("dwell_s")
        if type(dwell) is not int or dwell not in DWELL_SECONDS:
            raise ValueError("Unknown aircraft dwell time")
        if "sources" in value:
            members = scan_members(value["sources"])
        source = members[0]
    elif isinstance(value, str) and value in SOURCES:
        source, dwell = value, 0
    else:
        raise ValueError("Unknown aircraft source")
    return (source, dwell, members) if with_members else (source, dwell)


def load_source():
    return load_selection()[0]


def _identity(data):
    tail = data.get("tail", data.get("reg"))
    row = {}
    if isinstance(tail, str):
        tail = tail.strip().lstrip(".").upper()
        if aircraft.valid_contact("@" + tail):
            row["r"] = tail
    flight = data.get("flight")
    if isinstance(flight, str) and flight.strip():
        row["flight"] = clean_text(flight, 8).strip()
    return row


def _fields(data, *names):
    return {key: data[key] for key in names if aircraft.number(data.get(key))}


def _position(data):
    pair = _fields(data, "lat", "lon")
    if len(pair) == 2 and abs(pair["lat"]) <= 90 and abs(pair["lon"]) <= 180:
        return pair
    return {}


def _vdl2(data):
    frame = data.get("avlc", {})
    src = frame.get("src", {})
    if src.get("type") != "Aircraft" or not aircraft.valid_address(src.get("addr")):
        return None  # A ground station calling an aircraft isn't a received aircraft.
    row = {"hex": src["addr"].upper(), "type": "vdl2"}
    if src.get("status") == "On ground":
        row["alt_baro"] = "ground"
    acars = frame.get("acars", {})
    if not acars.get("err") and acars.get("crc_ok"):
        row.update(_identity(acars))
    xid = frame.get("xid", {})
    if not xid.get("err"):
        for param in xid.get("vdl_params", []):
            if param.get("name") == "ac_location":
                value = param.get("value", {})
                row.update(_position(value.get("loc", {})))
                if aircraft.number(value.get("alt")) and "alt_baro" not in row:
                    row["alt_reported"] = value["alt"]
    if aircraft.number(data.get("sig_level")):
        row["rssi"] = data["sig_level"]
    if aircraft.number(data.get("freq")):
        row["channel"] = data["freq"] / 1e6
    return row


def _uat(line):
    """FEC-checked dump978 downlinks. DO-282B state vector and mode status.

    Field layout and units follow Oliver Jowett's dump978/uat_decode.c.
    Ignore uplinks, fixed beacons, surface vehicles and reserved payloads.
    """
    raw, sep, _ = line.partition(b";")
    if not sep or not re.fullmatch(rb"-(?:[0-9A-Fa-f]{36}|[0-9A-Fa-f]{68})", raw):
        return None
    b = bytes.fromhex(raw[1:].decode("ascii"))
    kind, qualifier = divmod(b[0], 8)
    if kind > 10 or (kind == 0) != (len(b) == 18) or qualifier >= 4:
        return None
    address = b[1:4].hex().upper()
    row = {"hex": address if qualifier in (0, 2) else "~" + address,
           "type": "uat_tisb" if qualifier in (2, 3) else "uat", "nic": b[11] & 15}
    lat = int.from_bytes(b[4:7], "big") >> 1
    lon = int.from_bytes(b[6:10], "big") >> 1 & 0xFFFFFF
    if lat or lon or row["nic"]:
        scale = 360 / 2**24
        row["lat"] = (lat - (2**23 if lat > 2**22 else 0)) * scale
        row["lon"] = (lon - (2**24 if lon > 2**23 else 0)) * scale
    for index in ((10, 29) if kind in (1, 2, 5, 6) else (10,)):
        raw_alt = int.from_bytes(b[index:index+2], "big") >> 4
        if raw_alt:
            geometric = bool(b[9] & 1) != (index == 29)
            row["alt_geom" if geometric else "alt_baro"] = 25 * (raw_alt - 1) - 1000
    state = b[12] >> 6
    north = (b[12] & 31) << 6 | b[13] >> 2
    east = (b[13] & 3) << 9 | b[14] << 1 | b[15] >> 7
    if state < 2:
        if north & 1023 and east & 1023:
            n, e = [((v & 1023) - 1) * (-1 if v & 1024 else 1) for v in (north, east)]
            row["gs"] = math.hypot(n, e) * (4 if state else 1)
            if n or e:
                row["track"] = math.degrees(math.atan2(e, n)) % 360
        climb = (b[15] & 127) << 4 | b[16] >> 4
        if climb & 511:
            row["baro_rate" if climb & 1024 else "geom_rate"] = (
                ((climb & 511) - 1) * (-64 if climb & 512 else 64))
    elif state == 2:
        row["alt_baro"] = "ground"
        if north & 1023:
            row["gs"] = (north & 1023) - 1
        if east >> 9:
            row[("track", "mag_heading", "true_heading")[(east >> 9) - 1]] = (east & 511) * 360 / 512
    if kind in (1, 3):
        alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ  .."
        codes = [v // place % 40 for v in struct.unpack(">HHH", b[17:23]) for place in (1600, 40, 1)]
        ident = "".join(alphabet[c] for c in codes[1:]).strip()
        if codes[0] < 24:
            row["category"] = "ABC"[codes[0] // 8] + str(codes[0] % 8)
        if b[26] & 2 and ident:
            row["flight"] = ident
        elif re.fullmatch("[0-7]{4}", ident):
            row["squawk"] = ident
        row["spi"] = bool(b[26] & 16)
        row["emergency"] = ("none", "general", "lifeguard", "minfuel", "nordo", "unlawful",
                            "downed", "reserved")[b[23] >> 5]
    return row


def report(source, line, *, on_assignment=None):
    """Only aircraft reports create tracks. Pass voice assignments separately."""
    if source == "uat":
        return _uat(line)
    try:
        data = json.loads(line)
        if source == "vdl2":
            frame = data.get("vdl2", {})
            row = _vdl2(frame)
            if row is None and on_assignment is not None:
                assignment = aircraft_voice.assignment(frame)
                if assignment:
                    on_assignment(*assignment)
            return row
        if source in ("acars", "acars-low"):
            if not re.fullmatch("[0-9]", data.get("block_id", "")):
                return None
            row = _identity(data)
            if "r" not in row:
                return None
            row.update(hex="@" + row["r"], type="acars", block_id=data["block_id"])
            if aircraft.number(data.get("freq")):
                row["channel"] = data["freq"]
            if aircraft.number(data.get("level")):
                row["rssi"] = data["level"]
            return row
        allowed = ("p3i",) if source == "p3i" else ("flarm", "ogntp", "adsl")
        position = _position(data)
        if position and data.get("type") in allowed and aircraft.valid_address(data.get("hex")):
            return dict(position, hex=data["hex"].upper(), type=data["type"],
                        **_fields(data, "alt_geom", "gs", "track"))
    except (ValueError, AttributeError, TypeError, RecursionError):
        pass
    return None


class TrafficDecoder(IQDecoder):
    """Convert sparse downlinks to half-second snapshots with independent field ages."""

    label = "Aircraft decoder"

    def __init__(self, source, cancelled=None):
        self.source = source
        self.spec = SOURCES[source]
        super().__init__(cancelled, executable=self.spec.program)

    def command(self):
        self._tracks = {}
        self._assignments = {}
        self._messages = 0
        self._snapshot = None
        program = executable(self.spec)
        if not program:
            raise HogError("Missing %s. Run tools/build_aircraft.py" % self.executable)
        if self.source == "uat":
            return [program]
        if self.source == "vdl2":
            return [program, "--iq-file", "-", "--oversample", str(self.spec.rate // 105000),
                    "--centerfreq", str(round(self.spec.mhz * 1e6)), "--output", "decoded:json:file:path=-",
                    *(str(round(f * 1e6)) for f in self.spec.channels)]
        if self.spec.registration_only:
            return [program, "-A", "--output", "json:file:path=-", "--iqfile",
                    "file=/dev/stdin,sr=%d,format=U8" % self.spec.rate, "-c", str(self.spec.mhz),
                    *(str(f) for f in self.spec.channels)]
        return [program, self.source]

    def feed(self, iq, *, receiver=None):
        header = b""
        if self.source in ("glider", "p3i"):
            if len(iq) != aircraft.BLOCK_SAMPLES * 2:
                raise HogError("Traffic decoder needs a complete I/Q block")
            header = struct.pack("=dd", *(receiver or (91, 181)))
        super().feed(iq, header=header)

    def _assign_voice(self, address, channel):
        # A ground uplink may arrive first. Never count it or refresh a
        # contact's age, and never carry it across a stream discontinuity.
        self._assignments.pop(address, None)
        if len(self._assignments) >= 1024:
            self._assignments.pop(next(iter(self._assignments)))
        self._assignments[address] = channel, time.monotonic()
        if address in self._tracks:
            # Do not keep offering the previous channel for half a second.
            self._snapshot = None

    def consume(self, line):
        row = report(self.source, line, on_assignment=self._assign_voice)
        if row is None:
            return
        now = time.monotonic()
        address = row["hex"]
        if address not in self._tracks and len(self._tracks) >= 1024:
            self._tracks.pop(next(iter(self._tracks)))
        fields = self._tracks.get(address, {})
        # A strong ACARS burst can also decode through an adjacent channel.
        # The channel workers finish in arbitrary order. Count one block and
        # keep its strongest reception, without refreshing the contact age.
        if "block_id" in row and "rssi" in row and "channel" in row and "block_id" in fields:
            previous, at = fields["block_id"]
            if (previous == row["block_id"] and now - at <= 0.2
                    and fields.get("channel", (None, None))[1] == at
                    and fields.get("rssi", (None, None))[1] == at
                    and fields["channel"][0] != row["channel"]):
                if row["rssi"] > fields["rssi"][0]:
                    fields["channel"] = row["channel"], at
                    fields["rssi"] = row["rssi"], at
                return
        self._tracks.pop(address, None)
        if fields and now - fields["hex"][1] > aircraft.AIRCRAFT_TTL:
            fields.clear()
        if fields.get("alt_baro", (None,))[0] == "ground" and row.get("alt_baro") != "ground":
            fields.pop("alt_baro")
        if row.get("alt_baro") == "ground":
            fields.pop("alt_reported", None)
        row["messages"] = fields.get("messages", (0,))[0] + 1
        fields.update((key, (value, now)) for key, value in row.items())
        self._tracks[address] = fields
        self._messages += 1

    def snapshot(self):
        self._check_running()
        self._read_output()
        now = time.monotonic()
        if self._snapshot and now - self._snapshot.updated_at < 0.5:
            return self._snapshot
        self._assignments = {addr: item for addr, item in self._assignments.items()
                             if now - item[1] <= aircraft.AIRCRAFT_TTL}
        rows = []
        for address, fields in list(self._tracks.items()):
            age = now - fields["hex"][1]
            if age > aircraft.AIRCRAFT_TTL:
                del self._tracks[address]
                continue
            row = {k: v for k, (v, at) in fields.items() if now - at <= aircraft.AIRCRAFT_TTL}
            row["seen"] = age
            if address in self._assignments:
                row["voice_channel"], assigned_at = self._assignments[address]
                row["seen_voice"] = now - assigned_at
            if "lat" in row:
                row["seen_pos"] = now - fields["lat"][1]
            rows.append(row)
        epoch = self._clock_origin[1] + (now - self._started_at)
        self._snapshot = aircraft.Snapshot(tuple(rows), self._messages, now, now, epoch,
                                           self._started_at, self.source)
        return self._snapshot
