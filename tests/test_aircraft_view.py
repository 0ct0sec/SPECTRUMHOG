# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft table layouts use the available terminal width."""
import time
import unittest
from unittest.mock import patch

from hog import aircraft_view, actions, helptext
from hog.aircraft import Snapshot, normalize_snapshot
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class AircraftTableTests(unittest.TestCase):
    def test_oversized_decoder_values_preserve_column_alignment_and_age(self):
        snapshot = normalize_snapshot({
            "now": 1000, "messages": 10, "aircraft": [{
                "hex": "ABC123", "seen": 12.3, "flight": "TEST1234",
                "alt_baro": 1e100, "gs": 1e100, "track": 1e100,
                "baro_rate": -1e100, "squawk": "1200",
                "lat": 50, "lon": 20, "seen_pos": 0,
            }],
        }, wall_time=1000, monotonic=100)
        row = aircraft_view.rows(snapshot, 100, receiver=(51, 21))[0]
        missing = {key: value for key, value in row.items()
                   if key not in ("alt_baro", "gs", "track", "baro_rate")}
        for receiver, widths in ((False, (32, 47, 64, 87)),
                                  (True, (32, 48, 64, 81, 104))):
            for width in widths:
                with self.subTest(receiver=receiver, width=width):
                    line = aircraft_view.table_row(row, width, receiver)
                    self.assertEqual(len(line), len(aircraft_view.table_header(width, receiver)))
                    self.assertEqual(line, aircraft_view.table_row(missing, width, receiver))
                    self.assertIn("12.3", line)
        # The compact display must not discard the original observation.
        self.assertEqual(row["alt_baro"], 1e100)
        self.assertIn("Barometric altitude: " + ("%.0f" % 1e100) + " ft",
                      aircraft_view.detail_lines(row, 200))

    def test_layout_changes_when_complete_columns_fit(self):
        row = {"hex": "~ABC123", "flight": "TEST1234", "alt_baro": 33000,
               "gs": 412.8, "track": 270, "baro_rate": -1234,
               "squawk": "1200", "_age": 59.9, "lat": -89.12345, "lon": -179.12345}
        for width, motion, position in ((46, False, False), (47, True, False),
                                        (63, True, False), (64, True, False),
                                        (86, True, False), (87, True, True)):
            with self.subTest(width=width):
                header = aircraft_view.table_header(width)
                line = aircraft_view.table_row(row, width)
                self.assertLessEqual(len(header), width)
                self.assertEqual(len(line), len(header))
                self.assertEqual("GS kt" in header, motion)
                self.assertEqual("412.8" in line, motion)
                self.assertEqual("SQUAWK" in header, width >= 64)
                self.assertEqual("-1234" in line, width >= 64)
                self.assertEqual("LON deg" in header, position)
                self.assertEqual("-179.12345" in line, position)

    def test_terminal_padding_preserves_last_visible_column(self):
        for width, expected in ((54, ("GS kt", "412.8", "AGE s", "59.0")),
                                (70, ("GS kt", "412.8", "AGE s", "59.0")),
                                (94, ("LAT deg", "LON deg", "-89.12345", "-179.12345"))):
            with self.subTest(width=width):
                app = App(lambda: None, headless=True, size=(width, 20))
                self.addCleanup(app.scr.out.close)
                app.state.profile = AIOV2_PROFILE
                configure_start(app.state, "fm", "ADSB")
                app.state.connected = True
                now = time.monotonic()
                app.state.aircraft_snapshot = Snapshot(
                    ({"hex": "ABC123", "seen": 59, "gs": 412.8,
                      "lat": -89.12345, "lon": -179.12345, "seen_pos": 0},),
                    1, now, now, time.time())
                with patch("hog.aircraft_view.time.monotonic", return_value=now):
                    app.draw()
                screen = app.scr.dump_text()
                for value in expected:
                    self.assertIn(value, screen)

    def test_receiver_layout_prioritizes_range_at_medium_widths(self):
        row = {"hex": "~ABC123", "flight": "TEST1234", "alt_baro": 33000,
               "gs": 412.8, "track": 270, "baro_rate": -1234,
               "squawk": "1200", "_age": 59.9, "lat": -89.12345,
               "lon": -179.12345, "_range_nm": 123.4, "_bearing_deg": 270}
        for width, has_range, motion, position in (
                (47, False, False, False), (48, True, False, False),
                (56, True, False, False), (63, True, False, False),
                (64, True, True, False), (80, True, True, False), (81, True, True, False),
                (103, True, True, False), (104, True, True, True)):
            with self.subTest(width=width):
                header = aircraft_view.table_header(width, receiver=True)
                line = aircraft_view.table_row(row, width, receiver=True)
                self.assertLessEqual(len(header), width)
                self.assertEqual(len(line), len(header))
                self.assertEqual("RNG NM" in header, has_range)
                self.assertEqual("123.4" in line, has_range)
                self.assertEqual("GS kt" in header, motion)
                self.assertEqual("412.8" in line, motion)
                self.assertEqual("SQUAWK" in header, width >= 81)
                self.assertEqual("LON deg" in header, position)
                self.assertEqual("-179.12345" in line, position)


class AircraftDetailTests(unittest.TestCase):
    def test_decoder_identity_and_field_sources_reach_telemetry(self):
        snapshot = normalize_snapshot({
            "now": 1000, "messages": 10, "aircraft": [{
                "hex": "ABC123", "seen": 0, "flight": "TEST123 ",
                "r": "SP-TEST", "t": "A320", "desc": "Airbus A320",
                "lat": 50, "lon": 20, "seen_pos": 0, "alt_baro": 12000,
                "mlat": ["lat", "lon", "invalid"], "tisb": ["alt_baro"],
            }],
        }, wall_time=1000, monotonic=100)
        row = aircraft_view.rows(snapshot, 100)[0]
        lines = aircraft_view.detail_lines(row, 80)
        for line in ("Callsign: TEST123", "Registration: SP-TEST", "Aircraft type: A320",
                     "Description: Airbus A320", "MLAT fields: lat, lon",
                     "TIS-B fields: alt_baro"):
            self.assertIn(line, lines)
        self.assertNotIn("invalid", "\n".join(lines))
        self.assertEqual(snapshot.aircraft[0]["mlat"], ("lat", "lon"))

    def test_unavailable_identity_and_expired_position_sources_are_omitted(self):
        snapshot = Snapshot(({"hex": "ABC123", "seen": 0, "seen_pos": 59,
                              "lat": 50, "lon": 20, "r": "", "t": " ",
                              "mlat": ("lat", "lon"), "tisb": (), "nav_modes": ()},),
                            10, 100, 100, 1000)
        row = aircraft_view.rows(snapshot, 102)[0]
        lines = aircraft_view.detail_lines(row, 80)
        self.assertIn("Position (lat, lon): --", lines)
        self.assertIn("Position age: 61.0 s (expired)", lines)
        self.assertIn("Navigation modes: --", lines)
        for label in ("Registration:", "Aircraft type:", "Description:", "MLAT fields:", "TIS-B fields:"):
            self.assertFalse(any(line.startswith(label) for line in lines))

    def test_fresh_source_has_a_finite_nonnegative_age(self):
        source = Snapshot((), 10, 100, 100, 1000)
        self.assertTrue(aircraft_view.source_is_fresh(source, 100))
        self.assertTrue(aircraft_view.source_is_fresh(source, 105))
        for now in (99.9, 105.1, float("nan"), float("inf"), True):
            with self.subTest(now=now):
                self.assertFalse(aircraft_view.source_is_fresh(source, now))
        for timestamp in (0, float("nan"), float("inf"), True):
            with self.subTest(timestamp=timestamp):
                self.assertFalse(aircraft_view.source_is_fresh(
                    Snapshot((), 10, 100, 100, timestamp), 100))
        for updated_at in (float("nan"), float("inf"), True):
            with self.subTest(updated_at=updated_at):
                self.assertFalse(aircraft_view.source_is_fresh(
                    Snapshot((), 10, updated_at, 100, 1000), 100))
        self.assertFalse(aircraft_view.source_is_fresh(None, 100))


class AircraftNavigationTests(unittest.TestCase):
    def snapshot(self, *rows):
        return Snapshot(tuple(rows), 123, 100, 100, 1000)

    def test_equator_zero_coordinates_and_dateline_crossing(self):
        for receiver, target, expected_bearing in (
                ((0, 0), (0, 1), 90), ((0, 1), (0, 0), 270),
                ((0, 0), (1, 0), 0), ((0, 0), (-1, 0), 180),
                ((0, 179.5), (0, -179.5), 90),
                ((0, -179.5), (0, 179.5), 270)):
            with self.subTest(receiver=receiver, target=target):
                distance, bearing = aircraft_view.range_bearing(receiver, *target)
                self.assertAlmostEqual(distance, 60.04, places=2)
                self.assertAlmostEqual(bearing, expected_bearing, places=6)

    def test_undefined_bearings_are_missing(self):
        distance, bearing = aircraft_view.range_bearing((0, 0), 0, 0)
        self.assertEqual(distance, 0)
        self.assertIsNone(bearing)
        distance, bearing = aircraft_view.range_bearing((0, 0), 0, 180)
        self.assertGreater(distance, 10000)
        self.assertIsNone(bearing)
        self.assertIsNone(aircraft_view.range_bearing((90, 0), 0, 1)[1])

    def test_invalid_coordinates_never_produce_range(self):
        for receiver, lat, lon in (((91, 0), 0, 0), ((0, 181), 0, 0),
                                   ((0, 0), None, 1), ((0, 0), 0, float("nan")),
                                   ((0, 0), True, 0), ((0, 0), 91, 0),
                                   ((0, 0), 0, 181), ((0, 0), 10**1000, 0),
                                   (None, 0, 0), ((0,), 0, 0)):
            with self.subTest(receiver=receiver, lat=lat, lon=lon):
                self.assertEqual(aircraft_view.range_bearing(receiver, lat, lon), (None, None))

    def test_positions_expire_without_mutating_decoder_rows(self):
        source = {"hex": "ABC123", "seen": 0, "seen_pos": 59, "lat": 0, "lon": 1}
        snapshot = self.snapshot(source)
        fresh = aircraft_view.rows(snapshot, 101, receiver=(0, 0))[0]
        self.assertAlmostEqual(fresh["_range_nm"], 60.04, places=2)
        self.assertEqual(fresh["_bearing_deg"], 90)
        self.assertEqual(fresh["_receiver"], (0, 0))
        expired = aircraft_view.rows(snapshot, 102, receiver=(0, 0))[0]
        self.assertNotIn("lat", expired)
        self.assertNotIn("_range_nm", expired)
        self.assertNotIn("_bearing_deg", expired)
        self.assertEqual(expired["_receiver"], (0, 0))
        self.assertNotIn("_range_nm", source)
        self.assertEqual(source["lon"], 1)
        self.assertEqual(aircraft_view.rows(snapshot, 102, receiver=(0, 0), filter_mode="positioned"), [])

    def test_details_identify_derived_values_and_keep_missing_values_missing(self):
        snapshot = self.snapshot({"hex": "ABC123", "seen": 0, "seen_pos": 0, "lat": 0, "lon": 1},
                                 {"hex": "ABC124", "seen": 0})
        rows = aircraft_view.rows(snapshot, 100, receiver=(0, 0))
        text = "\n".join(aircraft_view.detail_lines(rows[0], 120))
        self.assertIn("Receiver (lat, lon): 0.000000, 0.000000", text)
        self.assertIn("Ground range (derived): 60.0 NM", text)
        self.assertIn("Initial bearing (derived): 90.0 deg true", text)
        context = actions.Snapshot(AIOV2_PROFILE, mode="ADSB")
        self.assertIn("spherical ground distance", helptext.plain(helptext.context_lines(context)))
        text = "\n".join(aircraft_view.detail_lines(rows[1], 120))
        self.assertIn("Receiver (lat, lon): 0.000000, 0.000000", text)
        self.assertIn("Ground range (derived): --", text)
        self.assertIn("Initial bearing (derived): --", text)
        unconfigured = aircraft_view.rows(snapshot, 100)[0]
        self.assertNotIn("derived", "\n".join(aircraft_view.detail_lines(unconfigured, 120)))


class AircraftSelectionTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"hex": "CCCCCC", "_age": 0, "alt_baro": 0, "rssi": -10, "_range_nm": 10},
            {"hex": "BBBBBB", "_age": 1, "alt_baro": 33000, "rssi": -20, "_range_nm": 10},
            {"hex": "AAAAAA", "_age": 1, "alt_baro": "ground", "rssi": -10, "_range_nm": 0,
             "lat": 0, "lon": 0},
            {"hex": "DDDDDD", "_age": 2},
        ]

    def test_numeric_sorts_put_missing_last_and_break_ties_by_address(self):
        for mode, addresses in (("address", "ABCD"), ("recent", "CABD"),
                                ("altitude", "BCAD"), ("range", "ABCD"),
                                ("signal", "ACBD")):
            with self.subTest(mode=mode):
                result = aircraft_view.select_rows(self.rows, sort=mode)
                self.assertEqual("".join(row["hex"][0] for row in result), addresses)
        self.assertEqual(self.rows[0]["hex"], "CCCCCC")

    def test_altitude_sort_places_ground_below_altitudes_and_above_missing(self):
        rows = [{"hex": "1AAAAA"}, {"hex": "2GROUN", "alt_baro": "ground"},
                {"hex": "3ZERO0", "alt_baro": 0}, {"hex": "4HIGH0", "alt_baro": 33000}]
        self.assertEqual([row["hex"] for row in aircraft_view.select_rows(rows, sort="altitude")],
                         ["4HIGH0", "3ZERO0", "2GROUN", "1AAAAA"])
        # Other numeric sorts never see a ground value; missing stays last.
        self.assertEqual([row["hex"] for row in aircraft_view.select_rows(rows, sort="signal")],
                         ["1AAAAA", "2GROUN", "3ZERO0", "4HIGH0"])

    def test_filters_do_not_infer_unknown_altitude_or_position(self):
        for mode, addresses in (("all", "ABCD"), ("positioned", "A"),
                                ("airborne", "BC"), ("ground", "A")):
            with self.subTest(mode=mode):
                result = aircraft_view.select_rows(self.rows, filter_mode=mode)
                self.assertEqual("".join(row["hex"][0] for row in result), addresses)

    def test_missing_and_nonfinite_values_sort_last(self):
        rows = [{"hex": "A", "rssi": float("nan")}, {"hex": "C", "rssi": float("inf")},
                {"hex": "D", "rssi": -99}, {"hex": "B", "rssi": False}]
        self.assertEqual([row["hex"] for row in aircraft_view.select_rows(rows, sort="signal")],
                         ["D", "A", "B", "C"])


if __name__ == "__main__":
    unittest.main()
