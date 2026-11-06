# SPDX-License-Identifier: GPL-3.0-or-later
"""Decoded code meanings, alerts, trends and look angles stay tied to received fields."""
import math
import unittest

from hog import aircraft_view, actions, helptext, theme
from hog.radios import AIOV2_PROFILE
from hog.aircraft import Snapshot, normalize_snapshot


def row_at(now=100, receiver=None, **fields):
    fields.setdefault("hex", "ABC123")
    fields.setdefault("seen", 0)
    snapshot = Snapshot((fields,), 10, now, now, 1000)
    return aircraft_view.rows(snapshot, now, receiver=receiver)[0]


class InterpretationTests(unittest.TestCase):
    def test_documented_codes_are_described_and_others_stay_bare(self):
        self.assertEqual(aircraft_view.describe("7700", aircraft_view.SQUAWK_MEANINGS), "7700 (emergency)")
        self.assertEqual(aircraft_view.describe("4321", aircraft_view.SQUAWK_MEANINGS), "4321")
        self.assertEqual(aircraft_view.describe("A3", aircraft_view.CATEGORY_MEANINGS),
                         "A3 (large, 75,000 to 300,000 lb)")
        self.assertEqual(aircraft_view.describe("adsb_icao", aircraft_view.SOURCE_MEANINGS),
                         "adsb_icao (ADS-B, ICAO address)")
        self.assertEqual(aircraft_view.describe("", aircraft_view.SOURCE_MEANINGS), "--")
        self.assertEqual(aircraft_view.describe("  x  ", aircraft_view.SOURCE_MEANINGS), "x")
        self.assertEqual(aircraft_view.describe("none", aircraft_view.EMERGENCY_MEANINGS), "none")
        self.assertEqual(aircraft_view.describe("reserved", aircraft_view.EMERGENCY_MEANINGS),
                         "reserved (reserved value)")

    def test_alert_prefers_emergency_squawk_then_status_then_ident(self):
        self.assertEqual(aircraft_view.alert({"squawk": "7500", "emergency": "none", "spi": True}),
                         ("emergency", "squawk 7500 (unlawful interference)"))
        self.assertEqual(aircraft_view.alert({"squawk": "1200", "emergency": "lifeguard"}),
                         ("emergency", "status lifeguard (lifeguard / medical)"))
        self.assertEqual(aircraft_view.alert({"squawk": "1200", "emergency": "none", "spi": True}),
                         ("ident", "IDENT"))
        for quiet in ({}, {"squawk": "1200"}, {"emergency": "none"}, {"emergency": " "},
                      {"emergency": "reserved"}, {"emergency": "custom"},
                      {"spi": False}, {"spi": 1}, {"squawk": 7700}, {"emergency": None}):
            self.assertIsNone(aircraft_view.alert(quiet), quiet)

    def test_trend_needs_a_reported_altitude_and_rate_above_the_threshold(self):
        self.assertEqual(aircraft_view.trend({"alt_baro": 1000, "baro_rate": 128}), "↑")
        self.assertEqual(aircraft_view.trend({"alt_baro": 1000, "baro_rate": -128}), "↓")
        self.assertEqual(aircraft_view.trend({"alt_baro": 1000, "baro_rate": 127}), "")
        self.assertEqual(aircraft_view.trend({"alt_baro": 1000, "baro_rate": -64, "geom_rate": -2000}), "")
        self.assertEqual(aircraft_view.trend({"alt_baro": 1000, "geom_rate": 640}), "↑")
        for missing in ({"alt_baro": 1000}, {"alt_baro": 1000, "baro_rate": float("nan")},
                        {"alt_baro": 1000, "baro_rate": "fast"}, {"alt_baro": 1000, "baro_rate": True},
                        {"baro_rate": 1000}, {"alt_baro": "ground", "baro_rate": -1000},
                        {"alt_baro": float("nan"), "baro_rate": 1000}):
            self.assertEqual(aircraft_view.trend(missing), "", missing)

    def test_look_angle_follows_a_curved_horizon(self):
        elevation, slant = aircraft_view.look_angle(0, 6076.11549)
        self.assertAlmostEqual(elevation, 90, places=6)
        self.assertAlmostEqual(slant, 1, places=6)
        elevation, slant = aircraft_view.look_angle(50, 35000)
        self.assertAlmostEqual(elevation, 6.15, delta=.05)
        self.assertAlmostEqual(slant, 50.37, delta=.05)
        # A 35,000 ft aircraft drops below a sea-level horizon near 200 NM.
        self.assertGreater(aircraft_view.look_angle(195, 35000)[0], 0)
        self.assertLess(aircraft_view.look_angle(205, 35000)[0], 0)
        self.assertAlmostEqual(aircraft_view.look_angle(60, 0)[0], -0.48, delta=.02)
        for invalid in ((None, 1000), (10, None), (-1, 1000), (float("nan"), 1), (0, 0), ("10", 1000)):
            self.assertEqual(aircraft_view.look_angle(*invalid), (None, None), invalid)

    def test_rows_derive_elevation_only_with_receiver_range_and_altitude(self):
        row = row_at(receiver=(0, 0), lat=0, lon=1, seen_pos=0, alt_baro=36000, alt_geom=37000)
        self.assertAlmostEqual(row["_range_nm"], 60, delta=.1)
        elevation, slant = aircraft_view.look_angle(row["_range_nm"], 37000)
        self.assertEqual((row["_elevation_deg"], row["_slant_nm"]), (elevation, slant))
        self.assertNotIn("_elevation_deg", row_at(receiver=(0, 0), lat=0, lon=1, seen_pos=0))
        ground = row_at(receiver=(0, 0), lat=0, lon=1, seen_pos=0, alt_baro="ground")
        self.assertEqual((ground["_elevation_deg"], ground["_slant_nm"]), aircraft_view.look_angle(ground["_range_nm"], 0))
        self.assertNotIn("_elevation_deg", row_at(lat=0, lon=1, seen_pos=0, alt_baro=36000))
        # Stale derived keys in a source document never survive.
        row = row_at(receiver=(0, 0), _elevation_deg=12, _slant_nm=5)
        self.assertNotIn("_elevation_deg", row)
        self.assertNotIn("_slant_nm", row)

    def test_detail_lines_describe_received_codes_and_look_direction(self):
        snapshot = normalize_snapshot({
            "now": 1000, "messages": 10, "aircraft": [{
                "hex": "ABC123", "seen": 0, "lat": 0, "lon": 1, "seen_pos": 0, "alt_baro": 35000,
                "squawk": "7700", "emergency": "general", "category": "A3", "type": "adsb_icao",
                "version": 2, "spi": True,
            }],
        }, wall_time=1000, monotonic=100)
        row = aircraft_view.rows(snapshot, 100, receiver=(0, 0))[0]
        text = "\n".join(aircraft_view.detail_lines(row, 120))
        for expected in ("Squawk: 7700 (emergency)", "Emergency: general (general emergency)",
                         "Emitter category: A3 (large, 75,000 to 300,000 lb)",
                         "Source: adsb_icao (ADS-B, ICAO address)", "ADS-B version: 2 (DO-260B)",
                         "Look direction (derived): 90 deg true, 5.0 deg above horizon",
                         "Slant range (derived): 60.4 NM; sea-level receiver, barometric altitude",
                         "IDENT flag: yes"):
            self.assertIn(expected, text)
        snapshot = Snapshot(({"hex": "ABC123", "seen": 0, "lat": 0, "lon": 1, "seen_pos": 0,
                              "alt_baro": 0, "alt_geom": 100, "version": 9, "type": "mystery",
                              "squawk": "4321", "category": "Z9"},), 10, 100, 100, 1000)
        row = aircraft_view.rows(snapshot, 100, receiver=(0, 0))[0]
        text = "\n".join(aircraft_view.detail_lines(row, 120))
        for expected in ("Squawk: 4321", "Emitter category: Z9", "Source: mystery", "ADS-B version: 9",
                         "0.5 deg below horizon", "geometric altitude"):
            self.assertIn(expected, text)
        self.assertNotIn("DO-260", text)
        ground = aircraft_view.rows(Snapshot(({"hex": "ABC123", "seen": 0, "lat": 0, "lon": 1,
                                               "seen_pos": 0, "alt_baro": "ground"},), 10, 100, 100, 1000),
                                    100, receiver=(0, 0))[0]
        text = "\n".join(aircraft_view.detail_lines(ground, 120))
        self.assertIn("Look direction (derived): 90 deg true, 0.5 deg below horizon", text)
        self.assertIn("Slant range (derived): 60.0 NM; sea-level receiver, ground report", text)
        unaltitude = aircraft_view.rows(Snapshot(({"hex": "ABC123", "seen": 0, "lat": 0, "lon": 1,
                                                   "seen_pos": 0},), 10, 100, 100, 1000), 100, receiver=(0, 0))[0]
        self.assertIn("Look direction (derived): --", aircraft_view.detail_lines(unaltitude, 120))
        unplaced = aircraft_view.rows(Snapshot(({"hex": "ABC123", "seen": 0, "alt_baro": 1000},),
                                               10, 100, 100, 1000), 100)[0]
        self.assertNotIn("Look direction", "\n".join(aircraft_view.detail_lines(unplaced, 120)))

    def test_table_rows_add_a_trend_arrow_only_without_the_vertical_rate_column(self):
        row = row_at(alt_baro=33000, baro_rate=1200, flight="SAMPLE1")
        for width in (32, 47):
            with self.subTest(width=width):
                line = aircraft_view.table_row(row, width)
                self.assertIn("33000↑", line)
                self.assertEqual(len(line), len(aircraft_view.table_header(width)))
                self.assertEqual(line.index("↑"), line.index("33000") + 5)
        wide = aircraft_view.table_row(row, 64)
        self.assertIn("+1200", wide)
        self.assertNotIn("↑", wide)
        self.assertEqual(len(wide), len(aircraft_view.table_header(64)))
        level = aircraft_view.table_row(row_at(alt_baro=33000, baro_rate=0), 32)
        self.assertNotIn("↑", level)
        self.assertEqual(aircraft_view.table_row(row_at(alt_baro=1e100, baro_rate=1200), 32),
                         aircraft_view.table_row(row_at(alt_baro=1e100), 32))
        descending = aircraft_view.table_row(row_at(alt_baro=12345678, baro_rate=-900), 32)
        self.assertIn("12345678", descending)
        self.assertNotIn("↓", descending)
        self.assertEqual(len(descending), len(aircraft_view.table_header(32)))
        ground = aircraft_view.table_row(row_at(alt_baro="ground", baro_rate=-900), 32)
        self.assertIn("ground", ground)
        self.assertNotIn("↓", ground)
        self.assertEqual(len(ground), len(aircraft_view.table_header(32)))

    def test_altitude_colours_cover_ground_bands_and_missing_values(self):
        self.assertEqual(aircraft_view.altitude_colour({"alt_baro": "ground"}), theme.GROUND)
        self.assertEqual(aircraft_view.altitude_colour({"alt_baro": -500}), theme.ORANGE)
        self.assertEqual(aircraft_view.altitude_colour({"alt_baro": 4999}), theme.ORANGE)
        self.assertEqual(aircraft_view.altitude_colour({"alt_baro": 5000}), theme.LIME)
        self.assertEqual(aircraft_view.altitude_colour({"alt_baro": 19999}), theme.CYAN)
        self.assertEqual(aircraft_view.altitude_colour({"alt_baro": 29999}), theme.BLUE)
        self.assertEqual(aircraft_view.altitude_colour({"alt_baro": 39999}), theme.PURPLE)
        self.assertEqual(aircraft_view.altitude_colour({"alt_baro": 1e100}), theme.MAGENTA)
        for missing in ({}, {"alt_baro": None}, {"alt_baro": float("nan")}, {"alt_baro": "high"}):
            self.assertIsNone(aircraft_view.altitude_colour(missing))
        legend = aircraft_view.altitude_legend()
        self.assertEqual([label for label, _ in legend], ["GND", "<5k", "<10k", "<20k", "<30k", "<40k", "40k+"])
        colours = [colour for _, colour in legend]
        self.assertEqual(len(colours), len(set(colours)))
        self.assertNotIn(theme.YELLOW, colours)
        self.assertNotIn(theme.ALERT, colours)
        self.assertNotIn(theme.PINK, colours)

    def test_help_documents_new_controls_and_their_limits(self):
        context = actions.Snapshot(AIOV2_PROFILE, mode="ADSB")
        lines = helptext.context_lines(context)
        text = helptext.plain(lines)
        for expected in ("A: Colour by altitude", "S: Session statistics", "o: Show coverage outline",
                         "7500/7600/7700", "IDENT", "128 ft/min", "sea-level receiver", "--aircraft-log FILE"):
            self.assertIn(expected, text)
        wrapped = helptext.wrap(lines, 40)
        self.assertTrue(all(len(line) <= 40 for line in helptext.plain(wrapped).splitlines()))
        self.assertEqual(helptext.plain(wrapped).split(), text.split())


if __name__ == "__main__":
    unittest.main()
