# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline, approximate Natural Earth geography for the aircraft display.

Coordinates throughout this module are (latitude, longitude), in degrees.
The bundled geometry is deliberately generalized; it is a visual reference,
not an aeronautical chart. Loading and querying need no network or GIS package.
"""
from dataclasses import dataclass
from functools import cached_property, lru_cache
import gzip
import json
import math
from pathlib import Path
import zlib

from .aircraft_view import number, valid_position
from .proto import clean_text


ATTRIBUTION = "Natural Earth 1:10m (approx.)"
_DATA_PATH = Path(__file__).with_name("data") / "natural_earth.json.gz"
_EARTH_NM = 6_371_008.8 / 1852.0
_MAX_DATA_BYTES = 20 * 1024 * 1024


@dataclass(frozen=True)
class Polyline:
    kind: str
    points: tuple[tuple[float, float], ...]
    name: str = ""


@dataclass(frozen=True)
class Landmark:
    kind: str
    name: str
    lat: float
    lon: float
    rank: int = 10
    code: str = ""


@dataclass(frozen=True)
class MapData:
    polylines: tuple[Polyline, ...] = ()
    landmarks: tuple[Landmark, ...] = ()
    attribution: str = ATTRIBUTION
    error: str = ""

    @cached_property
    def _hash(self):
        # Raster cache lookups happen every frame. Geography is immutable;
        # hashing all its vertices again would scale every redraw with area.
        return hash((self.polylines, self.landmarks, self.attribution, self.error))

    def __hash__(self):
        return self._hash


def _parse(document):
    if not isinstance(document, dict) or document.get("version") != 1:
        raise ValueError("Unsupported map data")
    raw_lines, raw_landmarks = document.get("lines"), document.get("landmarks")
    if (not isinstance(raw_lines, list) or not isinstance(raw_landmarks, list)
            or len(raw_lines) > 50_000 or len(raw_landmarks) > 20_000):
        raise ValueError("Invalid map data")
    lines, landmarks = [], []
    for entry in raw_lines:
        if not isinstance(entry, list) or len(entry) != 3:
            continue
        kind, name, points = entry
        if (kind not in ("coast", "river", "lake", "border") or not isinstance(name, str)
                or not isinstance(points, list) or not 2 <= len(points) <= 64
                or any(not isinstance(point, list) or len(point) != 2
                       or not valid_position(*point) for point in points)):
            continue
        # A malformed segment must not create a line across the whole world.
        if any(abs(a[1] - b[1]) > 180 for a, b in zip(points, points[1:])):
            continue
        points = tuple(tuple(point) for point in points)
        latitudes, longitudes = zip(*points)
        bounds = (min(latitudes), max(latitudes), min(longitudes), max(longitudes))
        lines.append((bounds, Polyline(kind, points, clean_text(name, 80))))
    for entry in raw_landmarks:
        if not isinstance(entry, list) or len(entry) != 6:
            continue
        kind, name, lat, lon, rank, code = entry
        if (kind not in ("city", "airport") or not isinstance(name, str)
                or not valid_position(lat, lon) or type(rank) is not int
                or not 0 <= rank <= 20 or not isinstance(code, str)):
            continue
        landmarks.append(Landmark(kind, clean_text(name, 80), lat, lon, rank, clean_text(code, 8)))
    return tuple(lines), tuple(landmarks)


@lru_cache(maxsize=1)
def _load():
    try:
        with gzip.open(_DATA_PATH, "rb") as source:
            raw = source.read(_MAX_DATA_BYTES + 1)
        if len(raw) > _MAX_DATA_BYTES:
            raise ValueError("Oversize map data")
        lines, landmarks = _parse(json.loads(raw))
        return lines, landmarks, ""
    except (OSError, EOFError, ValueError, TypeError, OverflowError, RecursionError, zlib.error):
        # Aircraft remain useful if a package is installed without its assets.
        return (), (), "Offline map unavailable"


def preload():
    """Cache the basemap before starting continuous receiver acquisition.

    Decoding the complete JSON document holds Python's GIL long enough to
    starve the I/Q consumer. A background loading thread has the same problem;
    do this before the engine starts, including when the map opens later.
    Missing or damaged assets retain the normal unavailable-map fallback.
    """
    _load()


def _bounds(receiver, radius_nm):
    lat, lon = receiver
    angle = min(math.pi, radius_nm / _EARTH_NM)
    delta_lat = math.degrees(angle)
    south, north = max(-90., lat - delta_lat), min(90., lat + delta_lat)
    if south <= -90 or north >= 90:
        spans = ((-180., 180.),)
    else:
        delta_lon = math.degrees(math.asin(min(1., math.sin(angle) / math.cos(math.radians(lat)))))
        west, east = lon - delta_lon, lon + delta_lon
        if west < -180:
            spans = ((-180., east), (west + 360., 180.))
        elif east > 180:
            spans = ((west, 180.), (-180., east - 360.))
        else:
            spans = ((west, east),)
    return south, north, spans


def nearby(receiver, radius_nm):
    """Geography intersecting the bounds of a receiver-centered radius in NM.

    Polylines can extend beyond the radius; the renderer clips them. Landmarks
    are ordered by cartographic importance, then distance (at most 128). A
    caller caching a rounded center should query a slightly larger radius so
    rounding cannot omit features on the viewport edge.
    """
    if (not isinstance(receiver, (tuple, list)) or len(receiver) != 2
            or not valid_position(*receiver) or not number(radius_nm) or radius_nm <= 0):
        return MapData()
    south, north, spans = _bounds(receiver, radius_nm)
    lines, landmarks, error = _load()
    selected_lines = tuple(line for (lo_lat, hi_lat, lo_lon, hi_lon), line in lines
                           if lo_lat <= north and hi_lat >= south
                           and any(lo_lon <= east and hi_lon >= west for west, east in spans))
    selected_landmarks = [landmark for landmark in landmarks
                          if south <= landmark.lat <= north
                          and any(west <= landmark.lon <= east for west, east in spans)]
    latitude, longitude = receiver
    scale = math.cos(math.radians(latitude))

    def priority(landmark):
        dlon = (landmark.lon - longitude + 180) % 360 - 180
        distance = (landmark.lat - latitude) ** 2 + (dlon * scale) ** 2
        return landmark.rank, distance, landmark.name, landmark.code

    selected_landmarks.sort(key=priority)
    return MapData(selected_lines, tuple(selected_landmarks[:128]), error=error)
