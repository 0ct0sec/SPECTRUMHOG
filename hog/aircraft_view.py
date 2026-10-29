# SPDX-License-Identifier: GPL-3.0-or-later
"""Formatting received aircraft telemetry without inventing absent fields."""
import math
import textwrap
import time

from .proto import clean_text
from .aircraft import SOURCE_TTL


MAX_AGE_S = 60.0
_COMPACT_HEADER = "%-7s %-8s %8s %5s" % ("ICAO", "CALLSIGN", "ALT ft", "AGE s")
_TELEMETRY_HEADER = "%-7s %-8s %8s %7s %7s %9s %6s %5s" % (
    "ICAO", "CALLSIGN", "ALT ft", "GS kt", "TRK deg", "V/S fpm", "SQUAWK", "AGE s")
_POSITION_HEADER = _TELEMETRY_HEADER + " %10s %11s" % ("LAT deg", "LON deg")


def source_is_fresh(snapshot, now=None):
    now = time.monotonic() if now is None else now
    return snapshot is not None and snapshot.source_time > 0 and now - snapshot.updated_at <= SOURCE_TTL


def number(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)


def value(row, key, fmt="%g", unit=""):
    item = row.get(key)
    if item is None:
        return "--"
    if isinstance(item, bool):
        return "yes" if item else "no"
    if number(item):
        return (fmt % item) + unit
    if isinstance(item, str):
        return clean_text(item, 80).strip() or "--"
    return "--"


def rows(snapshot, now=None):
    """Independent display rows; ages advance even during pause/disconnection."""
    if snapshot is None:
        return []
    elapsed = max(0.0, (time.monotonic() if now is None else now) - snapshot.updated_at)
    result = []
    for source in snapshot.aircraft:
        seen = source.get("seen")
        if not number(seen) or not 0 <= seen + elapsed <= MAX_AGE_S:
            continue
        row = dict(source)
        row["_age"] = seen + elapsed
        seen_pos = row.get("seen_pos")
        position_age = seen_pos + elapsed if number(seen_pos) and seen_pos >= 0 else None
        row["_position_age"] = position_age
        if position_age is None or position_age > MAX_AGE_S:
            row.pop("lat", None)
            row.pop("lon", None)
        result.append(row)
    return sorted(result, key=lambda row: row.get("hex", ""))


def table_header(width):
    if width >= len(_POSITION_HEADER):
        return _POSITION_HEADER
    if width >= len(_TELEMETRY_HEADER):
        return _TELEMETRY_HEADER
    return _COMPACT_HEADER


def table_row(row, width):
    base = (value(row, "hex").upper()[:7], value(row, "flight")[:8], value(row, "alt_baro", "%.0f"))
    age = value(row, "_age", "%.1f")
    if width >= len(_TELEMETRY_HEADER):
        vertical = value(row, "baro_rate", "%+.0f")
        line = "%-7s %-8s %8s %7s %7s %9s %6s %5s" % (
            *base, value(row, "gs", "%.1f"), value(row, "track", "%.0f"),
            vertical, value(row, "squawk"), age)
        if width >= len(_POSITION_HEADER):
            line += " %10s %11s" % (value(row, "lat", "%.5f"), value(row, "lon", "%.5f"))
        return line
    return "%-7s %-8s %8s %5s" % (*base, age)


def detail_lines(row, width):
    if row is None:
        lines = ["No recent messages for this aircraft.", "It leaves the list after 60 seconds."]
        return [part for line in lines for part in textwrap.wrap(line, max(20, width))]
    position = ("%s, %s" % (value(row, "lat", "%.6f"), value(row, "lon", "%.6f"))
                if number(row.get("lat")) and number(row.get("lon")) else "--")
    pos_age = row.get("_position_age")
    position_age = "%.1f s%s" % (pos_age, " (expired)" if pos_age > MAX_AGE_S else "") if number(pos_age) else "--"
    lines = [
        "Address: %s%s" % (value(row, "hex").upper(), " (non-ICAO)" if str(row.get("hex", "")).startswith("~") else ""),
        "Callsign: " + value(row, "flight"),
        "Last message: " + value(row, "_age", "%.1f", " s ago"),
        "Source: " + value(row, "type"),
        "Barometric altitude: " + value(row, "alt_baro", "%.0f", " ft"),
        "Geometric altitude: " + value(row, "alt_geom", "%.0f", " ft"),
        "Ground speed: " + value(row, "gs", "%.1f", " kt"),
        "Ground track: " + value(row, "track", "%.1f", " deg"),
        "Barometric climb: " + value(row, "baro_rate", "%+.0f", " ft/min"),
        "Geometric climb: " + value(row, "geom_rate", "%+.0f", " ft/min"),
        "Position (lat, lon): " + position,
        "Position age: " + position_age,
        "Squawk: " + value(row, "squawk"),
        "Emergency: " + value(row, "emergency"),
        "Emitter category: " + value(row, "category"),
        "Messages: " + value(row, "messages", "%.0f"),
        "Signal: " + value(row, "rssi", "%.1f", " dBFS"),
    ]
    for key, label, fmt, unit in (
        ("ias", "Indicated airspeed", "%.0f", " kt"),
        ("tas", "True airspeed", "%.0f", " kt"),
        ("mach", "Mach", "%.3f", ""),
        ("mag_heading", "Magnetic heading", "%.1f", " deg"),
        ("true_heading", "True heading", "%.1f", " deg"),
        ("roll", "Roll", "%+.1f", " deg"),
        ("track_rate", "Track rate", "%+.2f", " deg/s"),
        ("nav_qnh", "Selected QNH", "%.1f", " hPa"),
        ("nav_altitude_mcp", "Selected MCP altitude", "%.0f", " ft"),
        ("nav_altitude_fms", "Selected FMS altitude", "%.0f", " ft"),
        ("nav_heading", "Selected heading", "%.1f", " deg"),
        ("version", "ADS-B version", "%.0f", ""),
        ("nic", "NIC", "%.0f", ""),
        ("nac_p", "NACp", "%.0f", ""),
        ("nac_v", "NACv", "%.0f", ""),
        ("sil", "SIL", "%.0f", ""),
        ("sil_type", "SIL basis", "%g", ""),
        ("sda", "SDA", "%.0f", ""),
        ("gva", "GVA", "%.0f", ""),
        ("rc", "Containment radius", "%.0f", " m"),
        ("nic_baro", "Barometric NIC", "%.0f", ""),
        ("wd", "Wind direction", "%.0f", " deg"),
        ("ws", "Wind speed", "%.0f", " kt"),
        ("oat", "Outside air temperature", "%.1f", " C"),
        ("tat", "Total air temperature", "%.1f", " C"),
        ("alert", "Alert flag", "%.0f", ""),
        ("spi", "IDENT flag", "%.0f", ""),
    ):
        if key in row:
            lines.append(label + ": " + value(row, key, fmt, unit))
    if isinstance(row.get("nav_modes"), (list, tuple)):
        lines.append("Navigation modes: " + ", ".join(clean_text(str(item), 32) for item in row["nav_modes"]))
    lines += ["", "-- means unavailable; fields expire in the decoder.",
              "1090 MHz Mode S / ADS-B reception; no 978 MHz UAT.",
              "Signal is relative dBFS, not calibrated dBm."]
    return [part for line in lines for part in (textwrap.wrap(line, max(20, width)) or [""])]
