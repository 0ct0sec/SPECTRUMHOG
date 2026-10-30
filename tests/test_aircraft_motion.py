# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded map estimates preserve received telemetry and replay evidence."""
import copy
from dataclasses import FrozenInstanceError
import unittest

from hog import aircraft_motion, aircraft_view
from hog.aircraft import Snapshot
from hog.aircraft_history import History


class AircraftMotionTests(unittest.TestCase):
    def row(self, **changes):
        return {"hex": "ABC123", "lat": 50.0, "lon": 20.0, "gs": 450.0,
                "track": 90.0, "alt_baro": 12000, "_age": 1.0,
                "_position_age": 10.0, **changes}

    def assert_observed(self, row, **options):
        result = aircraft_motion.position(row, **options)
        self.assertEqual(result, aircraft_motion.Position(row["lat"], row["lon"]))

    def test_estimate_uses_elapsed_position_age_and_ground_velocity(self):
        row = self.row()
        result = aircraft_motion.position(row)
        self.assertTrue(result.estimated)
        self.assertEqual(result.seconds, 10)
        distance, bearing = aircraft_view.range_bearing((row["lat"], row["lon"]), result.lat, result.lon)
        self.assertAlmostEqual(distance, 1.25, places=8)
        self.assertAlmostEqual(bearing, 90, places=8)

    def test_estimate_crosses_date_line_and_preserves_track_near_poles(self):
        for lat, lon, track in ((0, 179.999, 90), (82, 30, 225), (-82, -179.999, 270)):
            with self.subTest(lat=lat, lon=lon):
                row = self.row(lat=lat, lon=lon, track=track)
                result = aircraft_motion.position(row)
                distance, bearing = aircraft_view.range_bearing((lat, lon), result.lat, result.lon)
                self.assertTrue(aircraft_view.valid_position(result.lat, result.lon))
                self.assertAlmostEqual(distance, 1.25, places=8)
                self.assertAlmostEqual(bearing, track, places=8)
        self.assertLess(aircraft_motion.position(self.row(lat=0, lon=179.999)).lon, 0)

    def test_zero_and_360_tracks_both_mean_north(self):
        north = aircraft_motion.position(self.row(track=0))
        wrapped = aircraft_motion.position(self.row(track=360))
        self.assertTrue(north.estimated)
        self.assertAlmostEqual(north.lat, wrapped.lat)
        self.assertAlmostEqual(north.lon, wrapped.lon)
        self.assertGreater(north.lat, 50)

    def test_time_horizon_returns_observation_without_freezing_prediction(self):
        boundary = aircraft_motion.position(self.row(_position_age=15, _age=5))
        self.assertTrue(boundary.estimated)
        self.assertEqual(boundary.seconds, 15)
        for changes in ({"_position_age": 15.001}, {"_position_age": 60},
                        {"_position_age": 0}, {"_age": 5.001}):
            with self.subTest(changes=changes):
                self.assert_observed(self.row(**changes))

    def test_bad_missing_or_stale_motion_never_extrapolates(self):
        for key, invalid in (("_age", (-1, None, True, float("nan"), float("inf"))),
                             ("_position_age", (-1, None, True, float("nan"), float("inf"))),
                             ("gs", (0, -1, 2001, None, True, "450", float("inf"))),
                             ("track", (-1, 361, None, True, "90", float("nan")))):
            for value in invalid:
                with self.subTest(key=key, value=value):
                    self.assert_observed(self.row(**{key: value}))
            row = self.row()
            del row[key]
            self.assert_observed(row)
        self.assert_observed(self.row(alt_baro="ground"))
        self.assertTrue(aircraft_motion.position(self.row(alt_baro=None)).estimated)

    def test_unavailable_or_replayed_telemetry_stays_observed(self):
        row = self.row()
        self.assert_observed(row, available=False)
        self.assert_observed(row, replay=True)
        before = copy.deepcopy(row)
        result = aircraft_motion.position(row)
        self.assertEqual(row, before)
        with self.assertRaises(FrozenInstanceError):
            result.lat = 0

    def test_heading_or_airspeed_never_substitutes_for_ground_velocity(self):
        self.assert_observed(self.row(track=None, true_heading=90, mag_heading=90, nav_heading=90))
        self.assert_observed(self.row(gs=None, tas=450, ias=450))

    def test_raw_decoder_ages_cannot_be_used_as_current_ages(self):
        row = self.row(seen=0, seen_pos=0)
        del row["_age"]
        del row["_position_age"]
        self.assert_observed(row)

    def test_display_refresh_advances_estimate_without_changing_history(self):
        raw = {"hex": "ABC123", "lat": 50.0, "lon": 20.0, "gs": 450,
               "track": 90, "seen": 0, "seen_pos": 3}
        snapshot = Snapshot((raw,), 1, 100, 100, 1100, 90)
        history = History()
        history.observe(snapshot, now=100)
        points = []
        for now in (100, 102):
            row = aircraft_view.rows(snapshot, now)[0]
            points.append(aircraft_motion.position(row))
        self.assertEqual([point.seconds for point in points], [3, 5])
        self.assertGreater(points[1].lon, points[0].lon)
        self.assertEqual(snapshot.aircraft[0], raw)
        historical = history.frame(102).rows[0]
        self.assert_observed(historical, replay=True)
        trail = history.trails(102)["ABC123"][0]
        self.assertEqual([(point.lat, point.lon) for point in trail], [(50, 20)])
        expired = aircraft_view.rows(snapshot, 158)[0]
        self.assertIsNone(aircraft_motion.position(expired))

    def test_invalid_positions_never_produce_estimates(self):
        for lat, lon in ((None, 20), (50, None), (91, 0), (0, -181),
                         (True, 0), (float("nan"), 0), (0, float("inf"))):
            with self.subTest(lat=lat, lon=lon):
                self.assertIsNone(aircraft_motion.position(self.row(lat=lat, lon=lon)))


if __name__ == "__main__":
    unittest.main()
