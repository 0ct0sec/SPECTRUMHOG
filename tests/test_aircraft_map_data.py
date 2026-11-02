# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline geography provenance, locality, and defensive viewport queries."""
import gzip
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hog import aircraft_map_data as maps


class AircraftMapDataTests(unittest.TestCase):
    def test_geography_hash_is_reused_without_changing_value_equality(self):
        line = maps.Polyline("river", ((0, -1), (0, 1)), "River")
        data = maps.MapData(polylines=(line,))
        original_hash = maps.Polyline.__hash__
        with patch.object(maps.Polyline, "__hash__", autospec=True,
                          side_effect=original_hash) as line_hash:
            first = hash(data)
            self.assertEqual(hash(data), first)
            line_hash.assert_called_once_with(line)
        same = replace(data)
        changed = replace(data, polylines=(replace(line, name="Other"),))
        self.assertEqual(same, data)
        self.assertEqual(hash(same), first)
        self.assertEqual({data: "cached"}[same], "cached")
        self.assertNotEqual(changed, data)
        self.assertNotIn(changed, {data: "cached"})

    def test_preload_keeps_map_cached_for_a_later_receiver_fix(self):
        maps._load.cache_clear()
        self.addCleanup(maps._load.cache_clear)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "map.gz"
            path.write_bytes(gzip.compress(
                b'{"version":1,"lines":[],"landmarks":[["city","Local",50,20,1,""]]}'))
            with patch.object(maps, "_DATA_PATH", path):
                maps.preload()
                path.unlink()
                data = maps.nearby((50, 20), 25)
        self.assertEqual(data.error, "")
        self.assertEqual([point.name for point in data.landmarks], ["Local"])

    def test_bundled_landmarks_and_river_are_real_local_features(self):
        data = maps.nearby((50.06, 19.94), 100)
        self.assertEqual(data.error, "")
        self.assertIn("Natural Earth", data.attribution)
        self.assertTrue(any(point.name == "Kraków" for point in data.landmarks))
        self.assertTrue(any(point.code == "EPKK" for point in data.landmarks))
        self.assertTrue(any(line.kind == "river" and line.name == "Vistula" for line in data.polylines))
        self.assertTrue(any(line.kind == "border" for line in data.polylines))
        self.assertFalse(any(point.name == "London" for point in data.landmarks))
        self.assertTrue(all(2 <= len(line.points) <= 64 for line in data.polylines))

    def test_country_borders_supply_context_away_from_coastlines(self):
        # The Poland/Slovakia boundary near the Tatras is inland; a coastal
        # outline cannot provide this regional reference.
        data = maps.nearby((49.25, 20.0), 20)
        self.assertTrue(any(line.kind == "border" for line in data.polylines))
        self.assertFalse(any(line.kind == "coast" for line in data.polylines))

    def test_borders_are_validated_like_other_linework(self):
        lines, landmarks = maps._parse({"version": 1, "lines": [
            ["border", "", [[49.2, 19.8], [49.3, 20.0]]],
            ["border", "bad", [[49.2, 19.8], [91, 20.0]]],
            ["border", "jump", [[0, -179], [0, 179]]]], "landmarks": []})
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0][1].kind, "border")
        self.assertEqual(landmarks, ())

    def test_global_data_contains_different_coasts_and_airports(self):
        for receiver, code in (((51.47, -.46), "EGLL"), ((33.94, -118.4), "KLAX"),
                               ((-33.94, 151.17), "YSSY")):
            with self.subTest(receiver=receiver):
                data = maps.nearby(receiver, 100)
                self.assertTrue(any(point.code == code for point in data.landmarks))
                self.assertTrue(any(line.kind == "coast" for line in data.polylines))

    def test_bad_receiver_or_radius_does_not_load_assets(self):
        with patch.object(maps, "_load") as load:
            for receiver in (None, (), (1,), (1, 2, 3), (91, 0), (0, 181),
                             (float("nan"), 0), (False, 0), ("0", "0")):
                self.assertEqual(maps.nearby(receiver, 100).polylines, ())
            for radius in (0, -1, False, "100", float("inf"), float("nan")):
                self.assertEqual(maps.nearby((0, 0), radius).landmarks, ())
            load.assert_not_called()

    def test_dateline_query_retains_both_sides_without_remote_features(self):
        points = (maps.Landmark("city", "east", 0, 179.8),
                  maps.Landmark("city", "west", 0, -179.8),
                  maps.Landmark("city", "remote", 0, 0))
        lines = (((-1, 1, -179.9, -179.7), maps.Polyline("coast", ((-1, -179.9), (1, -179.7)))),
                 ((-1, 1, 179.7, 179.9), maps.Polyline("coast", ((-1, 179.7), (1, 179.9)))),
                 ((-1, 1, 0, 1), maps.Polyline("coast", ((-1, 0), (1, 1)))))
        with patch.object(maps, "_load", return_value=(lines, points, "")):
            for lon in (-179.9, 179.9, -180, 180):
                data = maps.nearby((0, lon), 50)
                self.assertEqual({p.name for p in data.landmarks}, {"east", "west"})
                self.assertEqual(len(data.polylines), 2)

    def test_polar_query_covers_all_longitudes_and_keeps_latitude_bound(self):
        points = (maps.Landmark("city", "north1", 89.9, 10),
                  maps.Landmark("city", "north2", 89.9, -160),
                  maps.Landmark("city", "south", 80, 0))
        with patch.object(maps, "_load", return_value=((), points, "")):
            data = maps.nearby((90, 0), 25)
            self.assertEqual({point.name for point in data.landmarks}, {"north1", "north2"})

    def test_lines_crossing_view_are_retained_even_if_vertices_are_outside(self):
        line = maps.Polyline("river", ((0, -2), (0, 2)))
        with patch.object(maps, "_load", return_value=((((0, 0, -2, 2), line),), (), "")):
            self.assertEqual(maps.nearby((0, 0), 5).polylines, (line,))

    def test_malformed_geometry_is_discarded_without_joining_its_neighbors(self):
        document = {"version": 1, "lines": [
            ["river", "valid", [[0, -1], [0, 1]]],
            ["river", "bad", [[0, -1], [float("nan"), 0], [0, 1]]],
            ["river", "jump", [[0, -179], [0, 179]]],
            ["bad", "kind", [[0, 0], [0, 1]]]], "landmarks": [
                ["city", "valid", 0, 0, 2, ""],
                ["city", "latitude", 100, 0, 2, ""],
                ["airport", "rank", 0, 0, True, ""],
                ["airport", "code", 0, 0, 2, None]]}
        lines, points = maps._parse(document)
        self.assertEqual([line.name for _, line in lines], ["valid"])
        self.assertEqual([point.name for point in points], ["valid"])

    def test_missing_or_corrupt_asset_is_reported_without_breaking_aircraft(self):
        corrupt_deflate = bytearray(gzip.compress(b'{"version":1,"lines":[],"landmarks":[]}'))
        corrupt_deflate[10] = 255  # Valid gzip header, invalid compressed block type.
        excessive_nesting = gzip.compress(b"[" * 2000 + b"0" + b"]" * 2000)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.gz"
            for content in (None, b"not gzip", gzip.compress(b"{}"), corrupt_deflate, excessive_nesting):
                with self.subTest(content=content):
                    if content is not None:
                        path.write_bytes(content)
                    maps._load.cache_clear()
                    with patch.object(maps, "_DATA_PATH", path):
                        maps.preload()
                        data = maps.nearby((0, 0), 25)
                    self.assertEqual(data.polylines, ())
                    self.assertEqual(data.error, "Offline map unavailable")
        maps._load.cache_clear()


if __name__ == "__main__":
    unittest.main()
