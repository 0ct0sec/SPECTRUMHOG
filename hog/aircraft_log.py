# SPDX-License-Identifier: GPL-3.0-or-later
"""Append-only JSON Lines record of each aircraft sighting in this session.

A sighting opens with an aircraft's first live report and closes when it
leaves the live list (or when hog exits). Reception gaps neither close nor
extend sightings. Values are the extremes of what the decoder reported;
nothing is interpolated, and times are the system clock in UTC. Sightings are
timed on the monotonic clock and dated when written, so a clock step during
the session moves the dates but not the durations or the re-hear deadline.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import time

from . import aircraft_view
from .aircraft import AIRCRAFT_TTL
from .proto import HogError, clean_text

MAX_TEXT = 8  # callsigns and squawks kept per sighting, in order of appearance


def _timestamp(wall):
    return datetime.fromtimestamp(max(0.0, wall), timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _torn(path):
    """Whether an earlier write failure left the last record without its newline."""
    try:
        if not os.path.isfile(path):
            return False
        with open(path, "rb") as existing:
            if not existing.seek(0, os.SEEK_END):
                return False
            existing.seek(-1, os.SEEK_END)
            return existing.read(1) != b"\n"
    except OSError:
        return False


def _extreme(current, value, better):
    if not aircraft_view.number(value):
        return current
    return value if current is None or better(value, current) else current


class SightingLog:
    """One open sighting per live address; failures disable writing, not hog."""

    def __init__(self, path):
        if not isinstance(path, str) or not path or "\0" in path:
            raise HogError("Aircraft log needs a file path")
        self.path = path
        self._file = None
        self._open = {}
        self._session = None
        self._offset = 0.0  # system clock minus monotonic clock at the last observation
        self.written = 0
        self.error = ""

    def open(self):
        if self._file is None:
            try:
                self._file = open(self.path, "a", encoding="utf-8")
                if _torn(self.path):
                    # Keep this session's first record off the broken line.
                    self._file.write("\n")
                    self._file.flush()
            except OSError as exc:
                if self._file is not None:
                    self._file.close()
                    self._file = None
                raise HogError("Cannot open aircraft log %s: %s" % (self.path, clean_text(str(exc), 200))) from exc
        return self

    @property
    def active(self):
        return self._file is not None and not self.error

    @property
    def pending(self):
        return len(self._open)

    def _suspend(self):
        # A rebuilt decoder list fills in over the message expiry; a sighting
        # missing from it is not over until that expiry passes unheard.
        for record in self._open.values():
            record.setdefault("quiet_until", record["last_seen"] + AIRCRAFT_TTL)

    def observe(self, rows, *, wall=None, now=None, available=True, session=None):
        """Update open sightings from live rows; close those no longer listed.

        Unavailable telemetry and a changed decoder session suspend the open
        sightings instead of closing them. ``now`` is the monotonic clock the
        row ages were measured on and ``wall`` the system clock; one supplied
        clock serves as both.
        """
        if not self.active:
            return
        if not available:
            self._suspend()
            return
        if session != self._session:
            self._suspend()
            self._session = session
        if wall is None:
            wall = time.time()
            now = time.monotonic() if now is None else now
        elif now is None:
            now = wall
        self._offset = wall - now
        present = set()
        for row in rows:
            address = row.get("hex")
            if not isinstance(address, str):
                continue
            present.add(address)
            age = row.get("_age") if aircraft_view.number(row.get("_age")) else 0.0
            seen = now - max(0.0, age)
            record = self._open.get(address)
            if record is None:
                record = self._open[address] = {
                    "hex": address, "first_seen": seen, "last_seen": seen, "flights": [],
                    "squawks": [], "emergency": [], "messages": None, "max_alt_baro_ft": None,
                    "min_alt_baro_ft": None, "max_gs_kt": None, "min_range_nm": None,
                    "max_range_nm": None, "ground": False, "positioned": False,
                    "registration": None, "type": None, "description": None,
                }
            if isinstance(row.get("type"), str):
                sources = record.setdefault("sources", [])
                source = clean_text(row["type"], 32)
                if source and source not in sources and len(sources) < MAX_TEXT:
                    sources.append(source)
            record["last_seen"] = max(record["last_seen"], seen)
            record.pop("quiet_until", None)
            for key, field, limit in (("flight", "flights", MAX_TEXT), ("squawk", "squawks", MAX_TEXT),
                                      ("emergency", "emergency", MAX_TEXT)):
                text = row.get(key)
                if isinstance(text, str):
                    text = clean_text(text, 80).strip()
                    if text and text != "none" and text not in record[field] and len(record[field]) < limit:
                        record[field].append(text)
            for key, field in (("r", "registration"), ("t", "type"), ("desc", "description")):
                text = row.get(key)
                if isinstance(text, str) and clean_text(text, 80).strip():
                    record[field] = clean_text(text, 80).strip()
            altitude = row.get("alt_baro")
            if altitude == "ground":
                record["ground"] = True
            record["max_alt_baro_ft"] = _extreme(record["max_alt_baro_ft"], altitude, lambda a, b: a > b)
            record["min_alt_baro_ft"] = _extreme(record["min_alt_baro_ft"], altitude, lambda a, b: a < b)
            record["max_gs_kt"] = _extreme(record["max_gs_kt"], row.get("gs"), lambda a, b: a > b)
            record["messages"] = _extreme(record["messages"], row.get("messages"), lambda a, b: a > b)
            if aircraft_view.valid_position(row.get("lat"), row.get("lon")):
                record["positioned"] = True
            record["min_range_nm"] = _extreme(record["min_range_nm"], row.get("_range_nm"), lambda a, b: a < b)
            record["max_range_nm"] = _extreme(record["max_range_nm"], row.get("_range_nm"), lambda a, b: a > b)
        for address, record in list(self._open.items()):
            if address not in present and record.get("quiet_until", now) <= now:
                self._write(self._open.pop(address))

    def _write(self, record):
        if not self.active:
            return
        document = {
            "hex": record["hex"],
            "flight": record["flights"][-1] if record["flights"] else None,
            "flights": record["flights"],
            "first_seen": _timestamp(record["first_seen"] + self._offset),
            "last_seen": _timestamp(record["last_seen"] + self._offset),
            "duration_s": round(max(0.0, record["last_seen"] - record["first_seen"]), 1),
            "messages": record["messages"],
            "max_alt_baro_ft": record["max_alt_baro_ft"],
            "min_alt_baro_ft": record["min_alt_baro_ft"],
            "ground": record["ground"],
            "max_gs_kt": record["max_gs_kt"],
            "positioned": record["positioned"],
            "min_range_nm": None if record["min_range_nm"] is None else round(record["min_range_nm"], 1),
            "max_range_nm": None if record["max_range_nm"] is None else round(record["max_range_nm"], 1),
            "squawks": record["squawks"],
            "emergency": record["emergency"],
            "registration": record["registration"],
            "type": record["type"],
            "description": record["description"],
        }
        if record.get("sources"):
            document["sources"] = record["sources"]
        if record["hex"].startswith("@"):
            document["hex"] = None  # The registration is the only identifier.
        try:
            self._file.write(json.dumps(document, ensure_ascii=True, separators=(",", ":")) + "\n")
            self._file.flush()
            self.written += 1
        except (OSError, ValueError) as exc:
            self.error = "Aircraft log %s: %s" % (self.path, clean_text(str(exc), 200))

    def close(self):
        """Write every open sighting, then release the file."""
        for address in list(self._open):
            self._write(self._open.pop(address))
        if self._file is not None:
            try:
                self._file.close()
            except OSError as exc:
                if not self.error:
                    self.error = "Aircraft log %s: %s" % (self.path, clean_text(str(exc), 200))
            self._file = None

    def status(self):
        """One line for the statistics panel."""
        if self.error:
            return self.error
        return "Aircraft log %s: %d written, %d open" % (self.path, self.written, self.pending)
