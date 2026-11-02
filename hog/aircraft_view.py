# SPDX-License-Identifier: GPL-3.0-or-later
"""Formatting received aircraft telemetry without inventing absent fields."""
import math
import textwrap
import time

from .proto import clean_text
from .aircraft import AIRCRAFT_TTL, POSITION_TTL, SOURCE_TTL


MAX_AGE_S = AIRCRAFT_TTL
SORT_MODES = ("address", "recent", "altitude", "range", "signal")
FILTER_MODES = ("all", "positioned", "airborne", "ground")
_EARTH_RADIUS_NM = 6_371_008.8 / 1852.0
_COMPACT_HEADER = "%-7s %-8s %8s %5s" % ("ICAO", "CALLSIGN", "ALT ft", "AGE s")
_MOTION_HEADER = "%-7s %-8s %8s %7s %7s %5s" % (
    "ICAO", "CALLSIGN", "ALT ft", "GS kt", "TRK deg", "AGE s")
_TELEMETRY_HEADER = "%-7s %-8s %8s %7s %7s %9s %6s %5s" % (
    "ICAO", "CALLSIGN", "ALT ft", "GS kt", "TRK deg", "V/S fpm", "SQUAWK", "AGE s")
_POSITION_HEADER = _TELEMETRY_HEADER + " %10s %11s" % ("LAT deg", "LON deg")
_RANGE_COMPACT_HEADER = "%-7s %-8s %8s %8s %7s %5s" % (
    "ICAO", "CALLSIGN", "ALT ft", "RNG NM", "BRG deg", "AGE s")
_RANGE_MOTION_HEADER = "%-7s %-8s %8s %7s %7s %8s %7s %5s" % (
    "ICAO", "CALLSIGN", "ALT ft", "GS kt", "TRK deg", "RNG NM", "BRG deg", "AGE s")
_RANGE_TELEMETRY_HEADER = _TELEMETRY_HEADER + " %8s %7s" % ("RNG NM", "BRG deg")
_RANGE_POSITION_HEADER = _RANGE_TELEMETRY_HEADER + " %10s %11s" % ("LAT deg", "LON deg")


def help_lines(width):
    """Aircraft controls, wrapped to the overlay's actual body width."""
    lines = [
        "/ or F2 opens the grouped feature menu; Left/Right or Tab changes groups.",
        "Up/Down or wheel selects; Enter opens telemetry.",
        "Click a list row, map arrow or caption to select it.",
        "PgUp/PgDn pages the list; Home/End selects its ends.",
        "Telemetry: Left/Right previous/next aircraft; Up/Down scroll; Esc close.",
        "Telemetry also accepts [ ] { } \\ for replay and Space to pause reception.",
        "s sorts: address, recent, altitude, range, signal.",
        "f filters: all, positioned, airborne, ground.",
        "M mutes/unmutes arrival/departure callouts (also in telemetry); needs aplay.",
        "Traffic, traffic: new contact. Clear of conflict: contact left the live list.",
        "Cues use the audio volume/mute; list changes only, no collision assessment.",
        "Missing values sort last; unknown flight status stays unknown.",
        "",
        "m switches map/list; -/+ zooms out/in; w toggles map labels.",
        "Map and range need GPS or --receiver-lat/--receiver-lon.",
        "~ marks a position estimate, up to 15 s; details use observations.",
        "[ / ] seeks back/forward 10 s; { / } seeks 60 s; \\ returns live.",
        "Click the map timeline to seek; rewind and selected trails keep up to five minutes in RAM.",
        "Reception continues during replay; gaps stay gaps.",
        "",
        "L opens airband AM listening; ? in that panel shows its controls.",
        "One tuner: listening pauses 1090 MHz decoding. Esc/L resumes it.",
        "Space pauses/resumes reception; g/G adjusts gain; a enables AGC.",
        "7 retries a stopped decoder; i radio status; l log; c captures I/Q.",
        "3 or Esc opens live spectrum; 1 FM panorama; q quits.",
        "F10 / Ctrl-C quits from any panel or frequency entry.",
        "",
        "1090 MHz Mode S / ADS-B via readsb; fixed 2.4 MS/s; no 978 MHz UAT.",
        "-- means unavailable. Age is time since the last message; messages and positions expire after 60 s.",
        "Other fields expire in the decoder. Signal is relative dBFS, not calibrated dBm.",
        "STALE means no fresh decoder telemetry for five seconds.",
        "Range/bearing use the receiver and last position; spherical ground distance, not slant range.",
        "The map is not a navigation chart.",
    ]
    return [part for line in lines
            for part in (textwrap.wrap(line, max(20, width), break_on_hyphens=False) or [""])]


def source_is_fresh(snapshot, now=None):
    now = time.monotonic() if now is None else now
    return (snapshot is not None and number(now) and number(snapshot.source_time)
            and snapshot.source_time > 0 and number(snapshot.updated_at)
            and 0 <= now - snapshot.updated_at <= SOURCE_TTL)


def number(value):
    try:
        return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:
        return False


def valid_position(lat, lon):
    return number(lat) and number(lon) and -90 <= lat <= 90 and -180 <= lon <= 180


def range_bearing(receiver, lat, lon):
    """Approximate surface distance (nm) and initial true bearing (degrees).

    A spherical mean Earth radius is sufficient for this receiver display.
    Coincident/antipodal positions and a receiver at a pole have no unique
    initial bearing; leave that field missing rather than claiming north.
    """
    if (not isinstance(receiver, (tuple, list)) or len(receiver) != 2
            or not valid_position(*receiver) or not valid_position(lat, lon)):
        return None, None
    lat1, lon1, lat2, lon2 = map(math.radians, (*receiver, lat, lon))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    hav = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    angle = 2 * math.asin(math.sqrt(max(0.0, min(1.0, hav))))
    y = math.sin(dlon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    bearing = None
    if math.hypot(x, y) > 1e-12 and abs(math.cos(lat1)) > 1e-12:
        bearing = math.degrees(math.atan2(y, x)) % 360
    return _EARTH_RADIUS_NM * angle, bearing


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


def column_value(row, key, columns, fmt="%g"):
    """Keep a reading inside its column without displaying truncated digits."""
    text = value(row, key, fmt)
    return text if len(text) <= columns else "--"


def rows(snapshot, now=None, *, receiver=None, sort="address", filter_mode="all"):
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
        if (position_age is None or position_age > POSITION_TTL
                or not valid_position(row.get("lat"), row.get("lon"))):
            row.pop("lat", None)
            row.pop("lon", None)
        # Derived display fields never come from the decoder document.
        for key in ("_receiver", "_range_nm", "_bearing_deg"):
            row.pop(key, None)
        if receiver is not None:
            row["_receiver"] = tuple(receiver)
            distance, bearing = range_bearing(receiver, row.get("lat"), row.get("lon"))
            if distance is not None:
                row["_range_nm"] = distance
            if bearing is not None:
                row["_bearing_deg"] = bearing
        result.append(row)
    return select_rows(result, sort=sort, filter_mode=filter_mode)


def select_rows(rows, *, sort="address", filter_mode="all"):
    """Filter and order display rows without changing their contents.

    Unknown ground/air status stays unknown. Missing numeric sort values go
    last in either direction, with address as a stable tie-breaker.
    """
    if sort not in SORT_MODES or filter_mode not in FILTER_MODES:
        raise ValueError("Unknown aircraft sort or filter")
    predicates = {
        "all": lambda row: True,
        "positioned": lambda row: valid_position(row.get("lat"), row.get("lon")),
        "airborne": lambda row: number(row.get("alt_baro")),
        "ground": lambda row: row.get("alt_baro") == "ground",
    }
    fields = {"recent": ("_age", 1), "altitude": ("alt_baro", -1),
              "range": ("_range_nm", 1), "signal": ("rssi", -1)}

    def order(row):
        address = str(row.get("hex", "")).upper()
        if sort == "address":
            return (address,)
        field, direction = fields[sort]
        item = row.get(field)
        return (not number(item), item * direction if number(item) else 0, address)

    return sorted((row for row in rows if predicates[filter_mode](row)), key=order)


def table_header(width, receiver=False):
    if receiver:
        if width >= len(_RANGE_POSITION_HEADER):
            return _RANGE_POSITION_HEADER
        if width >= len(_RANGE_TELEMETRY_HEADER):
            return _RANGE_TELEMETRY_HEADER
        if width >= len(_RANGE_MOTION_HEADER):
            return _RANGE_MOTION_HEADER
        if width >= len(_RANGE_COMPACT_HEADER):
            return _RANGE_COMPACT_HEADER
        return _COMPACT_HEADER
    if width >= len(_POSITION_HEADER):
        return _POSITION_HEADER
    if width >= len(_TELEMETRY_HEADER):
        return _TELEMETRY_HEADER
    if width >= len(_MOTION_HEADER):
        return _MOTION_HEADER
    return _COMPACT_HEADER


def table_row(row, width, receiver=False):
    def cell(key, columns, fmt="%g"):
        return column_value(row, key, columns, fmt)

    base = (value(row, "hex").upper()[:7], value(row, "flight")[:8], cell("alt_baro", 8, "%.0f"))
    age = cell("_age", 5, "%.1f")
    header = table_header(width, receiver)
    if receiver and header == _RANGE_COMPACT_HEADER:
        return "%-7s %-8s %8s %8s %7s %5s" % (
            *base, cell("_range_nm", 8, "%.1f"), cell("_bearing_deg", 7, "%.0f"), age)
    if header in (_MOTION_HEADER, _RANGE_MOTION_HEADER):
        line = "%-7s %-8s %8s %7s %7s" % (
            *base, cell("gs", 7, "%.1f"), cell("track", 7, "%.0f"))
        if header == _RANGE_MOTION_HEADER:
            line += " %8s %7s" % (cell("_range_nm", 8, "%.1f"), cell("_bearing_deg", 7, "%.0f"))
        return line + " %5s" % age
    if "GS kt" in header:
        vertical = cell("baro_rate", 9, "%+.0f")
        line = "%-7s %-8s %8s %7s %7s %9s %6s %5s" % (
            *base, cell("gs", 7, "%.1f"), cell("track", 7, "%.0f"),
            vertical, cell("squawk", 6), age)
        if receiver:
            line += " %8s %7s" % (cell("_range_nm", 8, "%.1f"), cell("_bearing_deg", 7, "%.0f"))
        if "LAT deg" in header:
            line += " %10s %11s" % (cell("lat", 10, "%.5f"), cell("lon", 11, "%.5f"))
        return line
    return "%-7s %-8s %8s %5s" % (*base, age)


def detail_lines(row, width):
    if row is None:
        lines = ["No recent messages for this aircraft."]
        return [part for line in lines for part in textwrap.wrap(line, max(20, width))]
    position = ("%s, %s" % (value(row, "lat", "%.6f"), value(row, "lon", "%.6f"))
                if number(row.get("lat")) and number(row.get("lon")) else "--")
    pos_age = row.get("_position_age")
    position_age = "%.1f s%s" % (pos_age, " (expired)" if pos_age > POSITION_TTL else "") if number(pos_age) else "--"
    lines = [
        "Address: %s%s" % (value(row, "hex").upper(), " (non-ICAO)" if str(row.get("hex", "")).startswith("~") else ""),
        "Callsign: " + value(row, "flight"),
    ]
    for key, label in (("r", "Registration"), ("t", "Aircraft type"), ("desc", "Description")):
        if value(row, key) != "--":
            lines.append(label + ": " + value(row, key))
    lines += [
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
    for key, label in (("mlat", "MLAT fields"), ("tisb", "TIS-B fields")):
        fields = row.get(key)
        if isinstance(fields, (list, tuple)):
            # Positions can expire while the aircraft remains in the list.
            # Annotate only fields which still have a displayed value.
            fields = [field for field in fields if isinstance(field, str) and field in row]
            if fields:
                lines.append(label + ": " + ", ".join(clean_text(field, 32) for field in fields))
    if "_receiver" in row:
        receiver = row["_receiver"]
        receiver_text = ("%.6f, %.6f" % tuple(receiver)
                         if isinstance(receiver, (tuple, list)) and len(receiver) == 2
                         and valid_position(*receiver) else "--")
        lines += ["Receiver (lat, lon): " + receiver_text,
                  "Ground range (derived): " + value(row, "_range_nm", "%.1f", " NM"),
                  "Initial bearing (derived): " + value(row, "_bearing_deg", "%.1f", " deg true")]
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
        modes = ", ".join(clean_text(str(item), 32) for item in row["nav_modes"])
        lines.append("Navigation modes: " + (modes or "--"))
    return [part for line in lines for part in (textwrap.wrap(line, max(20, width)) or [""])]
