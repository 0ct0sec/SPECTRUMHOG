# SPDX-License-Identifier: GPL-3.0-or-later
"""Rebuild the offline aircraft basemap using only Python's standard library.

Run from any directory: python3 hog/data/build_natural_earth.py --cache /tmp/ne
Downloads are pinned by SHA-256; this is a maintainer tool, never used by hog.
The small shapefile reader handles only the fixed Point/Polyline/Polygon inputs.
"""
import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
import struct
import urllib.request
import zipfile


SOURCES = (
    ("coast", "physical", "ne_10m_coastline", "bfa04cdbcbef07ef90dfca1dabb48062eca29900a113df0f389303e255484017"),
    ("river", "physical", "ne_10m_rivers_lake_centerlines", "ded71b01870855ccfe19b51f2ec14c9bb48fae23c0e9f3c11974d426433b5c38"),
    ("lake", "physical", "ne_10m_lakes", "0803a06f9c3cb4671d89b68c48b142aad9366ba40f665245e12a913fbc61722a"),
    ("border", "cultural", "ne_10m_admin_0_boundary_lines_land", "16ead035f539c8b6c23650c5845d86ad3556553e7456bdf9b4730210f26aacbe"),
    ("city", "cultural", "ne_10m_populated_places_simple", "2963ee08f7743f13f37d5243acd77a2f7a510e26a36c7e04b920f1b381f2b251"),
    ("airport", "cultural", "ne_10m_airports", "a29e335cb67e1e4c131ded1772e0d7074cf1c677bd27d25cf2f2c440c27d7db3"),
)
TOLERANCE_DEG = .005


def records(archive, name):
    dbf = archive.read(name + ".dbf")
    count, header_size, record_size = struct.unpack_from("<IHH", dbf, 4)
    fields = []
    for offset in range(32, header_size - 1, 32):
        key = dbf[offset:offset + 11].split(b"\0")[0].decode("ascii")
        fields.append((key, dbf[offset + 16]))
    attributes = []
    for index in range(count):
        record = dbf[header_size + index * record_size:header_size + (index + 1) * record_size]
        values, offset = {}, 1
        for key, size in fields:
            values[key] = record[offset:offset + size].decode("utf8").strip(" \0")
            offset += size
        attributes.append(values)
    shp = archive.read(name + ".shp")
    offset, index = 100, 0
    while offset < len(shp):
        _, length = struct.unpack_from(">II", shp, offset)
        data = shp[offset + 8:offset + 8 + length * 2]
        shape_type, = struct.unpack_from("<I", data)
        if shape_type == 1:
            lon, lat = struct.unpack_from("<dd", data, 4)
            parts = [[(lat, lon)]]
        elif shape_type in (3, 5):
            n_parts, n_points = struct.unpack_from("<II", data, 36)
            starts = struct.unpack_from("<" + "I" * n_parts, data, 44) + (n_points,)
            coords = struct.iter_unpack("<dd", data[44 + n_parts * 4:44 + n_parts * 4 + n_points * 16])
            points = [(lat, lon) for lon, lat in coords]
            parts = [points[start:end] for start, end in zip(starts, starts[1:])]
        else:
            raise ValueError("Unexpected shape type: %d" % shape_type)
        yield attributes[index], parts
        index += 1
        offset += 8 + length * 2
    assert index == len(attributes)


def simplify(points):
    """Iterative Douglas-Peucker, with longitude scaled at the part latitude."""
    if len(points) <= 2:
        return points
    scale = max(.01, math.cos(math.radians(sum(p[0] for p in points) / len(points))))
    keep = {0, len(points) - 1}
    pending = [(0, len(points) - 1)]
    while pending:
        first, last = pending.pop()
        ax, ay = points[first][1] * scale, points[first][0]
        dx, dy = points[last][1] * scale - ax, points[last][0] - ay
        length2 = dx * dx + dy * dy
        farthest, split = TOLERANCE_DEG ** 2, None
        for index in range(first + 1, last):
            px, py = points[index][1] * scale - ax, points[index][0] - ay
            t = max(0., min(1., (px * dx + py * dy) / length2)) if length2 else 0.
            distance2 = (px - t * dx) ** 2 + (py - t * dy) ** 2
            if distance2 > farthest:
                farthest, split = distance2, index
        if split is not None:
            keep.add(split)
            pending.extend(((first, split), (split, last)))
    return [points[index] for index in sorted(keep)]


def split_dateline(points):
    part = []
    for point in points:
        if part and abs(point[1] - part[-1][1]) > 180:
            if len(part) > 1:
                yield part
            part = []
        part.append(point)
    if len(part) > 1:
        yield part


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    lines, landmarks = [], []
    for kind, category, name, digest in SOURCES:
        path = args.cache / (name + ".zip")
        if not path.exists():
            url = "https://naturalearth.s3.amazonaws.com/10m_%s/%s.zip" % (category, name)
            path.write_bytes(urllib.request.urlopen(url, timeout=60).read())
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Source digest mismatch: " + str(path))
        with zipfile.ZipFile(path) as archive:
            for attributes, parts in records(archive, name):
                label = attributes.get("name_en") or attributes.get("name") or ""
                if kind in ("city", "airport"):
                    lat, lon = parts[0][0]
                    code = attributes.get("gps_code") or attributes.get("iata_code") or ""
                    rank = int(attributes.get("scalerank") or 10)
                    landmarks.append([kind, label, round(lat, 4), round(lon, 4), rank, code])
                else:
                    for points in parts:
                        for part in split_dateline(points):
                            reduced = [(round(lat, 4), round(lon, 4)) for lat, lon in simplify(part)]
                            # Small overlapping chunks allow cheap geographic filtering.
                            for start in range(0, len(reduced) - 1, 63):
                                chunk = reduced[start:start + 64]
                                if len(set(chunk)) > 1:
                                    lines.append([kind, label, chunk])
        print(name, "processed")
    document = {"version": 1, "lines": lines, "landmarks": landmarks}
    raw = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    destination = Path(__file__).with_name("natural_earth.json.gz")
    destination.write_bytes(gzip.compress(raw, compresslevel=9, mtime=0))
    print("Wrote", destination, destination.stat().st_size, "bytes;", len(lines), "lines;", len(landmarks), "landmarks")


if __name__ == "__main__":
    main()
