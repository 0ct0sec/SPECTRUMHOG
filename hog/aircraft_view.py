# SPDX-License-Identifier: GPL-3.0-or-later
"""Formatting received aircraft telemetry without inventing absent fields."""
import math
import textwrap
import time

from . import aircraft_voice, theme
from .proto import clean_text
from .aircraft import (AIRCRAFT_TTL, POSITION_TTL, SOURCE_TTL, database_flags, number,
                       valid_address, valid_contact)


MAX_AGE_S = AIRCRAFT_TTL
SORT_MODES = ("address", "recent", "altitude", "range", "signal")
FILTER_MODES = ("all", "positioned", "airborne", "ground", "watched", "military")
ACARS_SORT_MODES = ("address", "recent", "signal")
ACARS_FILTER_MODES = ("all", "watched")
SEARCH_FIELDS = ("hex", "flight", "r", "t", "squawk", "type")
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
_FEET_PER_NM = 1852.0 / 0.3048
# Published Mode A meanings. Other codes are local ATC assignments and stay bare.
SQUAWK_MEANINGS = {
    "7500": "unlawful interference", "7600": "radio failure", "7700": "emergency",
    "7000": "VFR conspicuity (ICAO)", "1200": "VFR (US)", "2000": "no assigned code",
    "0000": "not assigned",
}
EMERGENCY_SQUAWKS = frozenset(("7500", "7600", "7700"))
# readsb's emergency, type and category vocabularies (README-json.md; DO-260B).
EMERGENCY_MEANINGS = {
    "general": "general emergency", "lifeguard": "lifeguard / medical",
    "minfuel": "minimum fuel", "nordo": "no radio", "unlawful": "unlawful interference",
    "downed": "downed aircraft", "reserved": "reserved value",
}
EMERGENCY_STATES = frozenset(("general", "lifeguard", "minfuel", "nordo", "unlawful", "downed"))
SOURCE_MEANINGS = {
    "vdl2": "VDL Mode 2 aircraft downlink", "acars": "VHF ACARS downlink",
    "uat": "978 MHz UAT", "uat_tisb": "978 MHz UAT, TIS-B",
    "flarm": "FLARM", "ogntp": "OGN tracker", "adsl": "ADS-L", "p3i": "PilotAware P3I",
    "adsb_icao": "ADS-B, ICAO address", "adsb_icao_nt": "ADS-B, non-transponder",
    "adsr_icao": "ADS-R, ICAO address", "tisb_icao": "TIS-B, ICAO address",
    "adsc": "ADS-C", "mlat": "multilateration", "other": "other source",
    "mode_s": "Mode S only", "adsb_other": "ADS-B, other address",
    "adsr_other": "ADS-R, other address", "tisb_other": "TIS-B, other address",
    "tisb_trackfile": "TIS-B track file", "unknown": "unknown source",
}
CATEGORY_MEANINGS = {
    "A0": "no category information", "A1": "light, under 15,500 lb",
    "A2": "small, 15,500 to 75,000 lb", "A3": "large, 75,000 to 300,000 lb",
    "A4": "high vortex large", "A5": "heavy, over 300,000 lb",
    "A6": "high performance, over 5 g and 400 kt", "A7": "rotorcraft",
    "B0": "no category information", "B1": "glider / sailplane", "B2": "lighter-than-air",
    "B3": "parachutist / skydiver", "B4": "ultralight / hang glider / paraglider",
    "B5": "reserved", "B6": "unmanned aerial vehicle", "B7": "space / trans-atmospheric vehicle",
    "C0": "no category information", "C1": "surface emergency vehicle",
    "C2": "surface service vehicle", "C3": "point obstacle", "C4": "cluster obstacle",
    "C5": "line obstacle", "C6": "reserved", "C7": "reserved",
}
VERSION_MEANINGS = {0: "DO-260", 1: "DO-260A", 2: "DO-260B"}
# Warm to cool with altitude; yellow stays the selection colour and red the alert.
# Each band names its theme colour, which is looked up when a frame is drawn.
ALTITUDE_PALETTE = ((5000, "<5k", "ORANGE"), (10000, "<10k", "LIME"),
                    (20000, "<20k", "CYAN"), (30000, "<30k", "BLUE"),
                    (40000, "<40k", "PURPLE"), (math.inf, "40k+", "MAGENTA"))
TREND_FPM = 128.0  # two 64 ft/min Mode S steps before an arrow claims a climb or descent
TREND_GLYPHS = {"climb": "\u2191", "descend": "\u2193"}


def describe(code, meanings):
    """'code (meaning)' for a documented code; an undocumented code stays bare."""
    meaning = meanings.get(code)
    text = clean_text(str(code), 80).strip() or "--"
    return "%s (%s)" % (text, meaning) if meaning else text


def alert(row):
    """An (kind, reason) pair for a broadcast emergency or IDENT, else None.

    Emergency squawks and the ADS-B emergency/priority status are what the
    transponder sent; neither is verified here. IDENT (SPI) is the pilot's
    identification pulse, normally requested by ATC, and only lasts seconds.
    """
    if row.get("_retained"):
        return None
    squawk, emergency = row.get("squawk"), row.get("emergency")
    if isinstance(squawk, str) and squawk in EMERGENCY_SQUAWKS:
        return "emergency", "squawk " + describe(squawk, SQUAWK_MEANINGS)
    # The reserved status value is undefined, not an emergency.
    if isinstance(emergency, str) and emergency.strip() in EMERGENCY_STATES:
        return "emergency", "status " + describe(emergency.strip(), EMERGENCY_MEANINGS)
    if row.get("spi") is True:
        return "ident", "IDENT"
    return None


def alert_known(row, kind):
    """Whether the row carries the field(s) that would show a `kind` alert.

    A rebuilt decoder list shows a contact before its surveillance replies
    arrive. Until the squawk or emergency status (the flight status for
    IDENT) is seen again, an earlier alert is neither confirmed nor cleared.
    """
    if kind == "ident":
        return isinstance(row.get("spi"), bool)
    return isinstance(row.get("squawk"), str) or isinstance(row.get("emergency"), str)


def altitude_key(row):
    """Use a non-barometric height for the traffic sources that report only that."""
    if "alt_baro" not in row:
        if "alt_reported" in row:
            return "alt_reported"
        if row.get("type") in ("flarm", "ogntp", "adsl", "p3i", "uat", "uat_tisb"):
            return "alt_geom"
    return "alt_baro"


def altitude_colour(row):
    """The band colour of a reported altitude; None when unreported."""
    altitude = row.get(altitude_key(row))
    if altitude == "ground":
        return theme.GROUND
    if not number(altitude):
        return None
    return getattr(theme, next(colour for limit, _, colour in ALTITUDE_PALETTE if altitude < limit))


def altitude_legend():
    return (("GND", theme.GROUND),) + tuple((label, getattr(theme, colour)) for _, label, colour in ALTITUDE_PALETTE)


def trend(row):
    """A climb/descent arrow from the reported vertical rate; level or unknown is empty.

    A ground report or a missing altitude gets no arrow: a rate alone is noise.
    """
    if not number(row.get(altitude_key(row))):
        return ""
    rate = row.get("baro_rate")
    if not number(rate):
        rate = row.get("geom_rate")
    if not number(rate) or abs(rate) < TREND_FPM:
        return ""
    return TREND_GLYPHS["climb" if rate > 0 else "descend"]


def look_angle(distance_nm, altitude_ft):
    """Elevation above the horizon (deg) and slant range (NM) of a reported altitude.

    A spherical Earth with the receiver at mean sea level: the curvature
    term matters at range (a 35,000 ft aircraft reaches the horizon near
    200 NM), while the receiver's own height above sea level is not known
    here and is ignored. Altitude is the reported height, not an observation.
    """
    if not number(distance_nm) or not number(altitude_ft) or distance_nm < 0:
        return None, None
    radius = _EARTH_RADIUS_NM
    angle = distance_nm / radius
    reach = radius + altitude_ft / _FEET_PER_NM
    across, up = reach * math.sin(angle), reach * math.cos(angle) - radius
    if across < 1e-9 and abs(up) < 1e-9:
        return None, None
    return math.degrees(math.atan2(up, across)), math.hypot(across, up)


def source_is_fresh(snapshot, now=None):
    now = time.monotonic() if now is None else now
    return (snapshot is not None and number(now) and number(snapshot.source_time)
            and snapshot.source_time > 0 and number(snapshot.updated_at)
            and 0 <= now - snapshot.updated_at <= SOURCE_TTL)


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


def military_source(row):
    """Only explicit database flags on ICAO addresses establish a display label."""
    address = row.get("hex")
    if not valid_address(address) or address.startswith("~"):
        return None
    flags = database_flags(row)
    if flags is not None:
        return "readsb DB" if flags & 1 else None
    return "local DB" if row.get("_local_military") else None


def rows(snapshot, now=None, *, receiver=None, sort="address", filter_mode="all", watched=(), directory=None):
    """Independent display rows; ages advance even during pause/disconnection."""
    if snapshot is None:
        return []
    elapsed = max(0.0, (time.monotonic() if now is None else now) - snapshot.updated_at)
    result = []
    for source in snapshot.aircraft:
        seen = source.get("seen")
        lifetime = MAX_AGE_S + (snapshot.scan_period if source.get("_retained") else 0)
        if not number(seen) or not 0 <= seen + elapsed <= lifetime:
            continue
        row = dict(source)
        row["_age"] = seen + elapsed
        if "voice_channel" in row:
            age = row.get("seen_voice")
            carrier = aircraft_voice.carrier_mhz(row["voice_channel"])
            if (snapshot.source == "vdl2" and carrier is not None
                    and number(age) and 0 <= age <= AIRCRAFT_TTL - elapsed):
                row["_voice_age"] = age + elapsed
                row["_voice_mhz"] = carrier
            else:
                row.pop("voice_channel")
        seen_pos = row.get("seen_pos")
        position_age = seen_pos + elapsed if number(seen_pos) and seen_pos >= 0 else None
        row["_position_age"] = position_age
        fix_lifetime = POSITION_TTL + (snapshot.scan_period if row.get("_retained_position") else 0)
        if (position_age is None or position_age > fix_lifetime
                or not valid_position(row.get("lat"), row.get("lon"))):
            row.pop("lat", None)
            row.pop("lon", None)
        # Derived display fields never come from the decoder document.
        for key in ("_receiver", "_range_nm", "_bearing_deg", "_elevation_deg", "_slant_nm",
                    "_local_db", "_local_military"):
            row.pop(key, None)
        if receiver is not None:
            row["_receiver"] = tuple(receiver)
            distance, bearing = range_bearing(receiver, row.get("lat"), row.get("lon"))
            if distance is not None:
                row["_range_nm"] = distance
            if bearing is not None:
                row["_bearing_deg"] = bearing
            altitude = row.get("alt_geom") if number(row.get("alt_geom")) else row.get(altitude_key(row))
            if altitude == "ground":
                altitude = 0.0  # A surface report at the assumed sea-level height.
            elevation, slant = look_angle(distance, altitude)
            if elevation is not None:
                row["_elevation_deg"] = elevation
                row["_slant_nm"] = slant
        result.append(row)
    if directory is not None:
        directory.annotate(result, flags_only=True)
    return select_rows(result, sort=sort, filter_mode=filter_mode, watched=watched)


def select_rows(rows, *, sort="address", filter_mode="all", watched=()):
    """Filter and order display rows without changing their contents.

    Unknown ground/air status stays unknown. A ground report sorts below
    every reported altitude, and missing numeric sort values go last in
    either direction, with address as a stable tie-breaker.
    """
    if sort not in SORT_MODES or filter_mode not in FILTER_MODES:
        raise ValueError("Unknown aircraft sort or filter")
    predicates = {
        "all": lambda row: True,
        "positioned": lambda row: valid_position(row.get("lat"), row.get("lon")),
        "airborne": lambda row: number(row.get(altitude_key(row))),
        "ground": lambda row: row.get("alt_baro") == "ground",
        "watched": lambda row: row.get("hex") in watched,
        "military": military_source,
    }
    fields = {"recent": ("_age", 1), "altitude": ("alt_baro", -1),
              "range": ("_range_nm", 1), "signal": ("rssi", -1)}

    def order(row):
        address = str(row.get("hex", "")).upper()
        if sort == "address":
            return (address,)
        field, direction = fields[sort]
        item = row.get(altitude_key(row) if sort == "altitude" else field)
        if number(item):
            return (0, item * direction, address)
        return (1 if sort == "altitude" and item == "ground" else 2, 0, address)

    return sorted((row for row in rows if predicates[filter_mode](row)), key=order)


def search_rows(rows, query, watched, *, saved_only=False, history=False):
    """Match whole reports. Only the current-frame watchlist adds absent addresses."""
    exact = query.strip().upper()
    if saved_only:
        rows = [row for row in rows if row["hex"] in watched]
        if not history:
            absent = watched.difference(row["hex"] for row in rows)
            rows.extend({"hex": address} for address in sorted(absent))
        # In this tab a full address can also be added by hand. Typing
        # ABC123 must never remove ~ABC123 or a matching callsign instead.
        if valid_contact(exact):
            rows = [row for row in rows if row["hex"] == exact]
    terms = query.upper().split()
    if "MILITARY" in terms or "MIL" in terms:
        rows = [row for row in rows if military_source(row)]
        terms = [term for term in terms if term not in ("MIL", "MILITARY")]
    if terms:
        def matches(row):
            text = " ".join(row.get(key) or "" for key in SEARCH_FIELDS).upper()
            return all(term in text for term in terms)

        rows = [row for row in rows if matches(row)]
    if history:
        latest = {}
        for row in rows:
            key = row["_source"], row["hex"]
            if key not in latest or row["_frame"].at > latest[key]["_frame"].at:
                latest[key] = row
        return sorted(latest.values(), key=lambda row: (
            row["hex"] != exact, -row["_frame"].at, row["hex"], row["_source"]))
    # A full address outranks a substring in a callsign or a non-ICAO address.
    return sorted(rows, key=lambda row: row["hex"] != exact) if terms else rows


def search_prompt(query, width, *, registration_only=False, history=False):
    prompt = "Find " + query + "_"
    if history:
        columns = "-TIME SOURCE     CONTACT  CALLSIGN REG/MHz   TYPE SQWK"
        if width >= 72:
            columns += "   AGE s"
        if len(columns) + 2 + len(prompt) <= width:
            return columns + "  " + prompt
        return prompt if query else "-TIME SOURCE  CONTACT  Find _"
    columns = (" CONTACT  FLIGHT       MHz AGE s" if registration_only else
               " CONTACT  CALLSIGN REG       TYPE SQWK")
    if len(columns) + 2 + len(prompt) <= width:
        return columns + "  " + prompt
    if registration_only and not query:
        return "Registration / flight"
    return prompt if query else "Hex / call / reg / type / squawk"


def search_line(row, width, watched, query):
    address = ("*" if row["hex"] in watched else " ") + row["hex"]
    flag = " MIL" if military_source(row) else ""
    if "_frame" in row:
        frame = row["_frame"]
        offset = max(0, int(time.monotonic() - frame.at))
        name = row["_source"].upper()
        if width < 57:
            name = "AC-LOW" if name == "ACARS-LOW" else name
            prefix = "-%d:%02d %-6s " % (*divmod(offset, 60), name)
        else:
            prefix = "-%d:%02d %-9s " % (*divmod(offset, 60), name)
        if width >= 72:
            age = row["seen"] + (frame.at - frame.snapshot.updated_at)
            line = _identity_line(row, address, 41, query)
            return prefix + "%-41s%5.1f" % (line, age) + flag
        return prefix + _identity_line(row, address, width - len(prefix) - len(flag), query) + flag
    if "_age" not in row:
        return address + "  No recent report"
    if row.get("type") == "acars":
        return "%-9s %-8s %7s %5s" % (
            address, value(row, "flight")[:8], column_value(row, "channel", 7, "%.3f"),
            column_value(row, "_age", 5, "%.1f"))
    line = _identity_line(row, address, width - len(flag), query) + flag
    extra = "  %s  %s ago" % (value(row, altitude_key(row), "%.0f", " ft"), value(row, "_age", "%.1f", " s"))
    return line + (extra if len(line) + len(extra) <= width else "")


def _identity_line(row, address, width, query):
    source = " DB" if row.get("_local_db") else ""
    width -= len(source)
    fields = [value(row, key) for key in ("flight", "r", "t", "squawk")]
    if row.get("type") == "acars":
        # The contact already includes the registration.
        fields[1] = column_value(row, "channel", 7, "%.3f")
    line = "%-9s %-8s %-9s %-4s %4s" % (address, *fields)
    if len(line) > width:
        # Keep the matched field on a compact screen, even for long registrations.
        terms = query.upper().split()
        parts = sorted((field for field in fields if field != "--"),
                       key=lambda field: not any(term in field.upper() for term in terms))
        line = address
        for field in parts:
            if len(line) + 1 + len(field) <= width:
                line += " " + field
    return line + source


def acars_line(row=None, width=36):
    if row is None:
        return "REG     FLIGHT       MHz  MSGS AGE s" + ("   dBFS" if width >= 43 else "")
    line = "%-7s %-8s %7s %5s %5s" % (
        value(row, "r")[:7], value(row, "flight")[:8], column_value(row, "channel", 7, "%.3f"),
        column_value(row, "messages", 5, "%.0f"), column_value(row, "_age", 5, "%.1f"))
    if width >= 43:
        line += " %6s" % column_value(row, "rssi", 6, "%.1f")
    return line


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

    altitude = cell(altitude_key(row), 8, "%.0f")
    header = table_header(width, receiver)
    if "V/S fpm" not in header and altitude != "--" and len(altitude) < 8:
        # Narrow layouts have no vertical-rate column; the arrow stays
        # inside the altitude column so the age column keeps its place.
        altitude += trend(row)
    base = (value(row, "hex").lstrip("@").upper()[:7], value(row, "flight")[:8], altitude)
    age = cell("_age", 5, "%.1f")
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
        vertical = cell("baro_rate" if number(row.get("baro_rate")) else "geom_rate", 9, "%+.0f")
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
    return [part for line in _details(row) for part in (textwrap.wrap(line, max(20, width)) or [""])]


def _details(row):
    if row is None:
        return ["No recent messages for this aircraft."]
    if row.get("type") == "acars":
        return [
            "Registration: " + value(row, "r"),
            "Flight: " + value(row, "flight"),
            "Channel: " + value(row, "channel", "%.3f", " MHz"),
            "Last message: " + value(row, "_age", "%.1f", " s ago"),
            "Messages: " + value(row, "messages", "%.0f"),
            "Signal: " + value(row, "rssi", "%.1f", " dBFS"),
            "Source: " + SOURCE_MEANINGS["acars"],
        ]
    position = ("%s, %s" % (value(row, "lat", "%.6f"), value(row, "lon", "%.6f"))
                if number(row.get("lat")) and number(row.get("lon")) else "--")
    pos_age = row.get("_position_age")
    position_age = value(row, "_position_age", "%.1f", " s")
    if row.get("_retained_position") and position != "--":
        position_age += " (last fix)"
    elif number(pos_age) and pos_age > POSITION_TTL:
        position_age += " (expired)"
    lines = [
        "Address: %s%s" % (value(row, "hex").upper(), " (non-ICAO)" if str(row.get("hex", "")).startswith("~") else ""),
        "Callsign: " + value(row, "flight"),
    ]
    source = military_source(row)
    if source:
        lines.append("Military flag: " + source)
    if "channel" in row:
        lines.append("Data channel: " + value(row, "channel", "%.3f", " MHz"))
    if "alt_reported" in row:
        lines.append("XID altitude: " + value(row, "alt_reported", "%.0f", " ft"))
    for key, label in (("r", "Registration"), ("t", "Aircraft type"), ("desc", "Description")):
        if value(row, key) != "--":
            if row.get("_local_db"):
                label += " (local DB)"
            lines.append(label + ": " + value(row, key))
    lines += [
        "Last message: " + value(row, "_age", "%.1f", " s ago"),
        "Source: " + (describe(row["type"], SOURCE_MEANINGS) if isinstance(row.get("type"), str) else "--"),
        "Barometric altitude: " + value(row, "alt_baro", "%.0f", " ft"),
        "Geometric altitude: " + value(row, "alt_geom", "%.0f", " ft"),
        "Ground speed: " + value(row, "gs", "%.1f", " kt"),
        "Ground track: " + value(row, "track", "%.1f", " deg"),
        "Barometric climb: " + value(row, "baro_rate", "%+.0f", " ft/min"),
        "Geometric climb: " + value(row, "geom_rate", "%+.0f", " ft/min"),
        "Position (lat, lon): " + position,
        "Position age: " + position_age,
        "Squawk: " + (describe(row["squawk"], SQUAWK_MEANINGS) if isinstance(row.get("squawk"), str) else "--"),
        "Emergency: " + (describe(row["emergency"], EMERGENCY_MEANINGS)
                         if isinstance(row.get("emergency"), str) else "--"),
        "Emitter category: " + (describe(row["category"], CATEGORY_MEANINGS)
                                if isinstance(row.get("category"), str) else "--"),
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
        elevation = row.get("_elevation_deg")
        if number(elevation):
            horizon = "above" if elevation >= 0 else "below"
            lines += ["Look direction (derived): %s deg true, %.1f deg %s horizon" % (
                          value(row, "_bearing_deg", "%.0f"), abs(elevation), horizon),
                      "Slant range (derived): " + value(row, "_slant_nm", "%.1f", " NM")
                      + "; sea-level receiver, "
                      + ("geometric altitude" if number(row.get("alt_geom")) else
                         "XID altitude" if "alt_reported" in row else
                         "ground report" if row.get("alt_baro") == "ground" else "barometric altitude")]
        else:
            lines.append("Look direction (derived): --")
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
        ("version", "ADS-B version", "%.0f", ""),  # described below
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
            text = value(row, key, fmt, unit)
            if key == "version" and number(row[key]) and row[key] in VERSION_MEANINGS:
                text += " (%s)" % VERSION_MEANINGS[row[key]]
            lines.append(label + ": " + text)
    if isinstance(row.get("nav_modes"), (list, tuple)):
        modes = ", ".join(clean_text(str(item), 32) for item in row["nav_modes"])
        lines.append("Navigation modes: " + (modes or "--"))
    return lines
