# SPDX-License-Identifier: GPL-3.0-or-later
"""Session totals from live aircraft reports: counts, peaks and observed coverage.

Replay frames are never fed here, so the figures describe what the receiver
heard during this run. Ranges are relative to the receiver position at the
time of each observation; the farthest report in each 10-degree bearing
sector is kept, which draws the observed coverage outline on the map.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

from . import aircraft_view

SECTOR_DEGREES = 10
SECTORS = 360 // SECTOR_DEGREES
# The map's altitude bands: upper limits in ft, the last band open.
ALTITUDE_BANDS = tuple(limit for limit, _, _ in aircraft_view.ALTITUDE_PALETTE[:-1])
MAX_TRACKED = 100_000
MAX_SESSIONS = 64


@dataclass(frozen=True)
class Farthest:
    range_nm: float
    bearing_deg: float
    address: str
    altitude: object
    at: float
    lat: float | None = None
    lon: float | None = None


def band_index(altitude):
    """Altitude band: 0 for ground, then one per upper limit, else the open band."""
    if altitude == "ground":
        return 0
    if not aircraft_view.number(altitude):
        return None
    for index, limit in enumerate(ALTITUDE_BANDS, 1):
        if altitude < limit:
            return index
    return len(ALTITUDE_BANDS) + 1


def band_label(index):
    return "ground" if index == 0 else aircraft_view.ALTITUDE_PALETTE[index - 1][1]


def _clock(seconds):
    seconds = max(0, int(seconds))
    return "%02d:%02d:%02d" % (seconds // 3600, seconds // 60 % 60, seconds % 60)


class Session:
    """Bounded counters; at most MAX_TRACKED addresses keep per-aircraft maxima."""

    def __init__(self):
        self.observed_at = None
        self._reset_at = None
        self.reset()

    def reset(self):
        # A decoder already running at the reset counts its messages from
        # its current total; a decoder started later counts from zero.
        if self.observed_at is not None:
            self._reset_at = self.observed_at
        self.started_at = None
        self.observed_at = None
        self.available_s = 0.0
        self.gap_s = 0.0
        self._available = None
        self._altitudes = {}      # address -> highest reported altitude (or "ground")
        self._positioned = set()
        self.peak_concurrent = 0
        self.peak_concurrent_at = None
        self._messages = {}       # decoder start -> (baseline, latest) message counter
        self._retired_messages = 0  # totals of decoder sessions no longer tracked
        self._retired_sessions = 0
        self.peak_rate = None
        self.farthest = None
        self.sectors = [None] * SECTORS
        self.alerts = []          # (at, address, reason), most recent last

    @property
    def aircraft(self):
        return len(self._altitudes)

    @property
    def positioned(self):
        return len(self._positioned)

    @property
    def messages(self):
        return self._retired_messages + sum(max(0, latest - baseline)
                                            for baseline, latest in self._messages.values())

    @property
    def decoder_restarts(self):
        return max(0, self._retired_sessions + len(self._messages) - 1)

    def altitude_histogram(self):
        counts = [0] * (len(ALTITUDE_BANDS) + 2)
        for altitude in self._altitudes.values():
            index = band_index(altitude)
            if index is not None:
                counts[index] += 1
        return counts

    def coverage(self):
        """(bearing, range NM, lat, lon) of the farthest report per sector, in bearing order.

        Bearing and range are relative to the receiver when the report was
        heard; the position lets a receiver that has moved draw it where it was.
        """
        return tuple((record.bearing_deg, record.range_nm, record.lat, record.lon)
                     for record in self.sectors if record is not None)

    def observe(self, rows, *, now, available=True, snapshot=None, rate=None, alerts=()):
        if not aircraft_view.number(now):
            raise ValueError("Aircraft statistics time must be finite")
        if self.observed_at is not None and now < self.observed_at:
            self.reset()
        if self.started_at is None:
            if not available:
                return  # The session begins with the first live report.
            self.started_at = now
        if self.observed_at is not None:
            elapsed = now - self.observed_at
            if self._available:
                self.available_s += elapsed
            else:
                self.gap_s += elapsed
        self.observed_at = now
        self._available = bool(available)
        if not available:
            return
        for at, address, reason in alerts:
            self.alerts.append((at, address, reason))
        del self.alerts[:-32]
        if snapshot is not None and type(snapshot.messages) is int and snapshot.messages >= 0:
            session = snapshot.decoder_started_at
            baseline, latest = self._messages.get(session, (None, 0))
            if baseline is None:
                rebased = self._reset_at is not None and (
                    not aircraft_view.number(session) or session <= self._reset_at)
                baseline = snapshot.messages if rebased else 0
            self._messages[session] = (baseline, max(latest, snapshot.messages))
            if len(self._messages) > MAX_SESSIONS:
                # Keep the total; an old restart's counter cannot grow again.
                oldest = next(iter(self._messages))
                baseline, latest = self._messages.pop(oldest)
                self._retired_messages += max(0, latest - baseline)
                self._retired_sessions += 1
        if aircraft_view.number(rate) and (self.peak_rate is None or rate > self.peak_rate):
            self.peak_rate = rate
        live = 0
        for row in rows:
            address = row.get("hex")
            if not isinstance(address, str):
                continue
            live += 1
            altitude = row.get(aircraft_view.altitude_key(row))
            if address in self._altitudes or len(self._altitudes) < MAX_TRACKED:
                known = self._altitudes.get(address)
                if altitude == "ground" and known is None:
                    self._altitudes[address] = "ground"
                elif aircraft_view.number(altitude) and (not aircraft_view.number(known) or altitude > known):
                    self._altitudes[address] = altitude
                elif address not in self._altitudes:
                    self._altitudes[address] = None
            if aircraft_view.valid_position(row.get("lat"), row.get("lon")):
                if address in self._positioned or len(self._positioned) < MAX_TRACKED:
                    self._positioned.add(address)
            distance, bearing = row.get("_range_nm"), row.get("_bearing_deg")
            if aircraft_view.number(distance) and aircraft_view.number(bearing) and distance >= 0:
                sector = int(bearing // SECTOR_DEGREES) % SECTORS
                lat, lon = row.get("lat"), row.get("lon")
                if not aircraft_view.valid_position(lat, lon):
                    lat = lon = None
                record = Farthest(distance, bearing % 360, address, altitude, now, lat, lon)
                if self.sectors[sector] is None or distance > self.sectors[sector].range_nm:
                    self.sectors[sector] = record
                if self.farthest is None or distance > self.farthest.range_nm:
                    self.farthest = record
        if live > self.peak_concurrent:
            self.peak_concurrent, self.peak_concurrent_at = live, now

    def lines(self, width, *, now, heading=None, dim=None):
        """Panel text as (text, colour) pairs for a body of `width` columns."""
        width = max(20, width)
        if self.started_at is None:
            return [("No live aircraft telemetry observed yet.", dim)]
        ago = lambda at: _clock(now - at) + " ago"  # noqa: E731
        lines = [("SESSION", heading),
                 ("Observed %s | reception %s | gaps %s" % (
                     _clock(now - self.started_at), _clock(self.available_s), _clock(self.gap_s)), None),
                 ("Aircraft %d (%d with a position) | peak %d at once%s" % (
                     self.aircraft, self.positioned, self.peak_concurrent,
                     "" if self.peak_concurrent_at is None else ", " + ago(self.peak_concurrent_at)), None),
                 ("Messages %d | peak %s msg/s | decoder restarts %d" % (
                     self.messages, "--" if self.peak_rate is None else "%.1f" % self.peak_rate,
                     self.decoder_restarts), None)]
        if self.farthest is None:
            lines.append(("Farthest report: -- (needs a receiver position)", None))
        else:
            record = self.farthest
            altitude = ("ground" if record.altitude == "ground" else
                        "%.0f ft" % record.altitude if aircraft_view.number(record.altitude) else "alt --")
            lines.append(("Farthest report: %.1f NM at %03d deg true, %s, %s, %s" % (
                record.range_nm, round(record.bearing_deg) % 360, record.address, altitude, ago(record.at)), None))
        counts = self.altitude_histogram()
        lines += [("", None), ("ALTITUDE  highest reported per aircraft", heading)]
        scale = max(1, max(counts))
        bar_width = max(4, min(40, width - 16))
        for index, count in enumerate(counts):
            bar = "█" * round(count / scale * bar_width)
            lines.append(("%-7s %s %d" % (band_label(index), bar.ljust(bar_width), count), None))
        lines += [("", None), ("COVERAGE  farthest report by bearing, NM", heading)]
        records = [record for record in self.sectors if record is not None]
        if not records:
            lines.append(("No positioned reports with a receiver position yet.", dim))
        else:
            limit = max(record.range_nm for record in records)
            bar_width = max(4, min(40, width - 22))
            per_row = 30 // SECTOR_DEGREES
            for start in range(0, SECTORS, per_row):
                group = [record for record in self.sectors[start:start + per_row] if record is not None]
                best = max(group, key=lambda record: record.range_nm, default=None)
                degrees = start * SECTOR_DEGREES
                label = "%03d-%03d" % (degrees, degrees + 30 - 1)
                if best is None:
                    lines.append(("%s %s --" % (label, " " * bar_width), dim))
                    continue
                bar = "█" * max(1, round(best.range_nm / limit * bar_width)) if limit > 0 else ""
                lines.append(("%s %s %.0f %s" % (label, bar.ljust(bar_width), best.range_nm, best.address), None))
        if self.alerts:
            lines += [("", None), ("ALERTS  as broadcast, newest last", heading)]
            for at, address, reason in self.alerts[-8:]:
                lines.append(("%s %s %s" % (ago(at), address, reason), None))
        return lines
