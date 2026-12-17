# SPDX-License-Identifier: GPL-3.0-or-later
"""Short, explicitly estimated map positions; observations stay untouched."""
from dataclasses import dataclass
import math

from . import aircraft_view
from .aircraft import SOURCE_TTL


MAX_ESTIMATE_SECONDS = 15.0
MAX_GROUND_SPEED_KT = 2000.0


@dataclass(frozen=True)
class Position:
    lat: float
    lon: float
    estimated: bool = False
    seconds: float = 0.0


def destination(lat, lon, track, distance_nm):
    """Spherical destination for a true ground track and distance in NM."""
    angle = distance_nm / aircraft_view._EARTH_RADIUS_NM
    lat, lon, bearing = map(math.radians, (lat, lon, track))
    out_lat = math.asin(max(-1, min(1, math.sin(lat) * math.cos(angle)
                                  + math.cos(lat) * math.sin(angle) * math.cos(bearing))))
    out_lon = lon + math.atan2(math.sin(bearing) * math.sin(angle) * math.cos(lat),
                              math.cos(angle) - math.sin(lat) * math.sin(out_lat))
    return math.degrees(out_lat), (math.degrees(out_lon) + 180) % 360 - 180


def position(row, *, available=True, replay=False):
    """Return a display position, or None without valid observed coordinates.

    Extrapolate only live, available telemetry, at most 15 seconds from its
    observed position. Display rows supply elapsed monotonic `_position_age`
    and `_age`; raw decoder ages cannot substitute for those values. Messages
    must be at most SOURCE_TTL seconds old, and a reported ground state, missing
    velocity or invalid age prevents estimation. The decoder expires velocity
    fields but supplies no individual velocity timestamps, so this is a short
    constant-ground-velocity estimate, never an additional observation.

    Replay and ineligible inputs retain the observation. Past the horizon we
    return that observation rather than leaving a frozen estimate on the map.
    Range, telemetry details and history continue to use the original row.
    """
    lat, lon = row.get("lat"), row.get("lon")
    if not aircraft_view.valid_position(lat, lon):
        return None
    observed = Position(lat, lon)
    age, message_age = row.get("_position_age"), row.get("_age")
    speed, track = row.get("gs"), row.get("track")
    if (not available or replay or row.get("_retained") or row.get("_retained_position")
            or row.get("alt_baro") == "ground"
            or not aircraft_view.number(age) or not 0 < age <= MAX_ESTIMATE_SECONDS
            or not aircraft_view.number(message_age) or not 0 <= message_age <= SOURCE_TTL
            or not aircraft_view.number(speed) or not 0 < speed <= MAX_GROUND_SPEED_KT
            or not aircraft_view.number(track) or not 0 <= track <= 360):
        return observed
    lat, lon = destination(lat, lon, track, speed * age / 3600)
    return Position(lat, lon, estimated=True, seconds=age)
