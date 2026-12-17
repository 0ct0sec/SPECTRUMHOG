# SPDX-License-Identifier: GPL-3.0-or-later
"""Geometry, replay controls and terminal chart integration without hardware."""
import io
import unicodedata
import unittest
from unittest.mock import patch

import numpy as np

from hog import aircraft_map, aircraft_map_data, gps, theme
from hog.aircraft import Snapshot, normalize_snapshot
from hog.aircraft_history import TrailPoint
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE
from hog.screen import Screen


class MapGeometryTests(unittest.TestCase):
    def test_sidebar_keeps_full_registration_and_three_digit_age_beside_db_flags(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((92, 18))
        rows = [dict(hex="@SP-XYZA", flight="TEST1234", _age=899),
                dict(hex="ABC123", dbFlags=1, _age=101)]
        aircraft_map.draw(scr, 0, 0, 92, 18, receiver=None, rows=rows,
                          selected="@SP-XYZA", watched={"@SP-XYZA"})
        header, acars, icao = ("".join(cell[0] for cell in line[-32:]) for line in scr.cells[1:4])
        self.assertIn(" ID ", header)
        self.assertIn("*@SP-XYZA", acars)
        self.assertEqual(acars.index("899"), header.index("AGE"))
        self.assertEqual(icao.index("101 MIL"), header.index("AGE"))

    def test_sidebar_keeps_age_aligned_when_decoder_altitude_exceeds_its_column(self):
        for width in (92, 124):
            for altitude, expected in ((33000, "33000"), ("ground", "ground"),
                                       (1000000, "--"), (-100000, "--"), (1e100, "--")):
                with self.subTest(width=width, altitude=altitude):
                    snapshot = normalize_snapshot({
                        "now": 1000, "aircraft": [{
                            "hex": "ABC123", "flight": "TEST1234", "seen": 12,
                            "alt_baro": altitude,
                        }],
                    }, wall_time=1000, monotonic=100)
                    rows = aircraft_map.aircraft_view.rows(snapshot, 100)
                    scr = Screen(out=io.StringIO())
                    scr.resize((width, 18))
                    targets = aircraft_map.draw(scr, 0, 0, width, 18, receiver=None,
                                                rows=rows, selected="ABC123")
                    sidebar = "".join(cell[0] for cell in scr.cells[2][-32:])
                    self.assertEqual(sidebar, (">TEST1234 ABC123  %6s %4s" % (expected, "12")).ljust(32))
                    self.assertEqual(rows[0]["alt_baro"], altitude)
                    self.assertEqual({(x, y) for x, y, _ in targets},
                                     {(x, 2) for x in range(width - 32, width)})

    def test_projection_cardinals_and_date_line(self):
        for point, expected in (((1, 0), (0, 60)), ((0, 1), (60, 0)),
                                ((-1, 0), (0, -60)), ((0, -1), (-60, 0))):
            east, north = aircraft_map.project((0, 0), *point)
            self.assertAlmostEqual(east, expected[0], delta=.1)
            self.assertAlmostEqual(north, expected[1], delta=.1)
        self.assertAlmostEqual(aircraft_map.project((0, 179.9), 0, -179.9)[0], 12, delta=.1)
        self.assertEqual(aircraft_map.project((0, 0), 0, 0), (0, 0))
        self.assertIsNone(aircraft_map.project(None, 0, 0))

    def test_geodesic_vector_preserves_true_track_at_high_latitudes(self):
        for origin in ((0, 179.9), (82, 30), (-65, -179.9)):
            end = aircraft_map.destination(*origin, 90, 10)
            distance, bearing = aircraft_map.aircraft_view.range_bearing(origin, *end)
            self.assertAlmostEqual(distance, 10, places=7)
            self.assertAlmostEqual(bearing, 90, places=7)

    def test_pixel_lines_clip_large_segments_and_preserve_background(self):
        pixels = aircraft_map.Pixels(10, 6)
        pixels.line(-100000, 2, 100000, 2, theme.CYAN)
        self.assertEqual(pixels.data[2], [theme.CYAN] * 10)
        pixels.line(-1000, -1000, -10, -10, theme.YELLOW)
        self.assertTrue(all(row == [theme.BG] * 10 for i, row in enumerate(pixels.data) if i != 2))

        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((8, 4))
        pixels.draw(scr, 1, 1)
        # Pixel row 2 is the top half of the second cell row: a solid bar.
        self.assertEqual([cell[0] for cell in scr.cells[2][1:6]], ["▀"] * 5)
        self.assertTrue(all(cell[0] == " " for cell in scr.cells[1][1:6]))
        self.assertTrue(all(cell[2] == theme.BG for cell in scr.cells[2][1:6]))

    def test_long_trail_preserves_brief_turns_through_the_viewport(self):
        pixels = aircraft_map.Pixels(10, 6)
        # All other reports are offscreen; the turn at index 25 is the only
        # part of this long observed trail that crosses the visible chart.
        segment = [TrailPoint(at, -10, 2) for at in range(100)]
        segment[25] = TrailPoint(25, 5, 2)
        aircraft_map._trail(pixels, (tuple(segment),), lambda lat, lon: (lat, lon))
        self.assertEqual(pixels.data[2][:6], [theme.MAP_TRAIL] * 6)
        self.assertEqual(pixels.data[2][6:], [theme.BG] * 4)

    def test_trail_does_not_bridge_invalid_projected_points_or_segments(self):
        pixels = aircraft_map.Pixels(10, 6)
        segment = (TrailPoint(0, 0, 1), TrailPoint(1, 5, 1), TrailPoint(2, 9, 1))
        aircraft_map._trail(pixels, (segment, (TrailPoint(3, 0, 4),)),
                            lambda lat, lon: None if lat == 5 else (lat, lon))
        self.assertTrue(all(color == theme.BG for row in pixels.data for color in row))

    def test_arrow_sextant_table_covers_every_pattern_with_a_solid_glyph(self):
        self.assertEqual(len(set(aircraft_map.ARROW_GLYPHS)), 64)
        self.assertEqual(aircraft_map.ARROW_GLYPHS[0], " ")
        for mask, glyph in enumerate(aircraft_map.ARROW_GLYPHS[1:], 1):
            with self.subTest(mask=mask):
                self.assertEqual(aircraft_map.aircraft_view.clean_text(glyph, 4), glyph)
                self.assertIn(glyph, aircraft_map.PIXEL_GLYPHS)
                lit = "".join(str(bit + 1) for bit in range(6) if mask >> bit & 1)
                expected = {"123456": "FULL BLOCK", "135": "LEFT HALF BLOCK",
                            "246": "RIGHT HALF BLOCK"}.get(lit, "BLOCK SEXTANT-" + lit)
                self.assertEqual(unicodedata.name(glyph), expected)

    def test_quadrant_table_covers_every_pattern_with_a_solid_glyph(self):
        self.assertEqual(len(set(aircraft_map.GLYPHS)), 16)
        self.assertEqual(aircraft_map.GLYPHS[0], " ")
        self.assertNotIn(" ", aircraft_map.PIXEL_GLYPHS)
        corners = ("UPPER LEFT", "UPPER RIGHT", "LOWER LEFT", "LOWER RIGHT")
        for mask, glyph in enumerate(aircraft_map.GLYPHS[1:], 1):
            with self.subTest(mask=mask):
                self.assertEqual(aircraft_map.aircraft_view.clean_text(glyph, 4), glyph)
                lit = [corner for bit, corner in enumerate(corners) if mask >> bit & 1]
                name = unicodedata.name(glyph)
                if name.startswith("QUADRANT"):
                    self.assertEqual(name, "QUADRANT " + " AND ".join(lit))
                else:
                    self.assertEqual(name, {3: "UPPER HALF BLOCK", 5: "LEFT HALF BLOCK",
                                            10: "RIGHT HALF BLOCK", 12: "LOWER HALF BLOCK",
                                            15: "FULL BLOCK"}[mask])

    def test_each_pixel_has_a_distinct_quadrant_in_one_terminal_cell(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((5, 4))
        for x, y, glyph in ((0, 0, "▘"), (1, 0, "▝"), (0, 1, "▖"), (1, 1, "▗")):
            with self.subTest(pixel=(x, y)):
                scr.clear()
                scr.cell(3, 1, "X", theme.MAGENTA)
                pixels = aircraft_map.Pixels(2, 2)
                pixels.dot(x, y, theme.CYAN)
                pixels.draw(scr, 2, 1)
                self.assertEqual(scr.cells[1][2][:3], (glyph, theme.CYAN, theme.BG))
                self.assertEqual(scr.cells[1][3][0], "X")
                self.assertEqual(sum(cell[0] != " " for row in scr.cells for cell in row), 2)

    def test_pixel_canvas_keeps_partial_cells_and_clears_previous_pixels(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((5, 4))
        pixels = aircraft_map.Pixels(3, 3)
        for y in range(2):
            for x in range(2):
                pixels.dot(x, y, theme.CYAN)
        pixels.dot(2, 2, theme.PURPLE)
        pixels.draw(scr, 1, 1)
        self.assertEqual(scr.cells[1][1][:3], ("█", theme.CYAN, theme.BG))
        self.assertEqual(scr.cells[2][2][:3], ("▘", theme.PURPLE, theme.BG))
        aircraft_map.Pixels(3, 3).draw(scr, 1, 1)
        self.assertTrue(all(scr.cells[y][x][0] == " " and scr.cells[y][x][2] == theme.BG
                            for y in (1, 2) for x in (1, 2)))

    def test_quadrant_cells_cover_all_masks_and_keep_foregrounds_independent(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((16, 2))
        pixels = aircraft_map.Pixels(32, 4)
        for row, color in enumerate((theme.CYAN, theme.YELLOW)):
            for mask in range(16):
                for bit in range(4):
                    if mask & (1 << bit):
                        pixels.dot(mask * 2 + bit % 2, row * 2 + bit // 2, color)
        for _ in range(2):
            pixels.draw(scr, 0, 0)
            for row, color in enumerate((theme.CYAN, theme.YELLOW)):
                self.assertEqual([cell[0] for cell in scr.cells[row]], list(aircraft_map.GLYPHS))
                self.assertEqual([cell[1] for cell in scr.cells[row]], [theme.BG] + [color] * 15)
        pixels.data[0] = [theme.BG] * pixels.w
        pixels.data[1] = [theme.BG] * pixels.w
        pixels.draw(scr, 0, 0)
        self.assertTrue(all(cell[:3] == (" ", theme.BG, theme.BG) for cell in scr.cells[0]))
        self.assertEqual([cell[0] for cell in scr.cells[1]], list(aircraft_map.GLYPHS))

    def test_shared_cell_keeps_detail_and_prioritizes_important_features(self):
        # One terminal cell has a single foreground. Even one coast, trail or
        # landmark pixel must retain its ink against a cell of lower-priority detail.
        colors = (theme.MAP_BORDER, theme.MAP_RIVER, theme.MAP_LAKE, theme.MAP_COAST,
                  theme.MAP_TRAIL, theme.DIM, theme.PURPLE)
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((2, 2))
        for lower, higher in zip(colors, colors[1:]):
            with self.subTest(lower=lower, higher=higher):
                pixels = aircraft_map.Pixels(2, 2)
                pixels.dot(0, 0, higher)
                for x, y in ((1, 0), (0, 1), (1, 1)):
                    pixels.dot(x, y, lower)
                pixels.draw(scr, 0, 0)
                self.assertEqual(scr.cells[0][0][:3], ("█", higher, theme.BG))
                pixels.dot(0, 0, theme.BG)
                pixels.draw(scr, 0, 0)
                self.assertEqual(scr.cells[0][0][:3], ("▟", lower, theme.BG))

    def test_marker_selection_missing_position_and_map_failure(self):
        scr = Screen(out=io.StringIO())
        scr.resize((80, 24))
        rows = [{"hex": "AAAAAA", "lat": 50.1, "lon": 20.1, "track": 999},
                {"hex": "BBBBBB", "lat": 50.1, "lon": 20.1, "track": 90},
                {"hex": "CCCCCC", "track": 45}]
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData(error="Offline map unavailable")):
            targets = aircraft_map.draw(scr, 2, 2, 70, 18, receiver=(50, 20), rows=rows,
                                        selected="AAAAAA", radius_nm=50)
        self.assertEqual({target[2] for target in targets}, {"AAAAAA", "BBBBBB"})
        plane = next((x, y) for x, y, address in targets
                     if address == "AAAAAA" and scr.cells[y][x][0] == "✈")
        self.assertEqual(scr.cells[plane[1]][plane[0]][1], theme.YELLOW)
        self.assertIn("Offline map unavailable", scr.dump_text())

    def test_caption_stays_readable_without_hidden_marker_targets(self):
        scr = Screen(out=io.StringIO())
        scr.resize((80, 24))
        # Both positions occupy the map's first terminal row. The western
        # target falls underneath the range caption; the eastern one does not.
        rows = [{"hex": "AAAAAA", "lat": .8083, "lon": -1.6943752, "track": 90},
                {"hex": "BBBBBB", "lat": .8083, "lon": 0, "track": 90}]
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            targets = aircraft_map.draw(scr, 2, 2, 70, 18, receiver=(0, 0), rows=rows,
                                        selected="AAAAAA", radius_nm=50)
        self.assertIn("N ↑  50 NM", scr.dump_text().splitlines()[2])
        self.assertEqual({target[2] for target in targets}, {"BBBBBB"})
        self.assertTrue(any(y == 2 and scr.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS
                            for x, y, _ in targets))
        self.assertTrue(all(x >= 2 and y >= 2 for x, y, _ in targets))
        self.assertIn("AAAAAA | Offscreen", scr.dump_text())

    def test_empty_chart_has_no_radar_grid_or_rings(self):
        scr = Screen(out=io.StringIO())
        scr.resize((80, 24))
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=[], selected=None)
        for row in scr.cells[1:-2]:
            for char, fg, bg, _ in row:
                self.assertEqual(bg, theme.BG)
                if char != " ":
                    self.assertEqual(fg, theme.MAGENTA)  # Only the receiver.

    def test_planes_rotate_and_unknown_track_does_not_invent_direction(self):
        north = aircraft_map._plane((10, 10), 0, 30, 20, set())
        east = aircraft_map._plane((10, 10), aircraft_map.math.pi / 2, 30, 20, set())
        self.assertNotEqual(north, east)
        self.assertEqual(aircraft_map._plane((10, 10), None, 30, 20, set()), {(5, 5): 0})
        self.assertIn("TRK --", aircraft_map._telemetry_caption({"track": float("nan")}))

    def test_arrow_points_along_the_exact_track_and_stays_solid(self):
        def connected(points):
            points, seen, stack = set(points), set(), [next(iter(points))]
            while stack:
                x, y = stack.pop()
                if (x, y) in seen:
                    continue
                seen.add((x, y))
                stack.extend((x + dx, y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                             if (x + dx, y + dy) in points)
            return seen == points

        for degrees in range(0, 360, 5):
            with self.subTest(degrees=degrees):
                sprite = set(aircraft_map._sprite(degrees))
                self.assertGreater(len(sprite), 12)
                self.assertTrue(connected(sprite))
                self.assertLessEqual(max(x for x, _ in sprite) - min(x for x, _ in sprite), 11)
                self.assertLessEqual(max(y for _, y in sprite) - min(y for _, y in sprite), 8)
                # Mirrored and reciprocal headings are mirrored rasters.
                self.assertEqual({(1 - x, y) for x, y in sprite}, set(aircraft_map._sprite(-degrees % 360)))
                self.assertEqual({(x, -y) for x, y in sprite}, set(aircraft_map._sprite((180 - degrees) % 360)))
        north, east = set(aircraft_map._sprite(0)), set(aircraft_map._sprite(90))
        top, right = min(y for _, y in north), max(x for x, _ in east)
        # The tip is the extreme end along the track; the base is wider.
        self.assertEqual({p for p in north if p[1] == top}, {(0, top), (1, top)})
        self.assertEqual({p for p in east if p[0] == right}, {(right, 0)})
        self.assertGreater(len({p for p in north if p[1] == max(y for _, y in north)}), 4)
        # Exact direction: headings turn the arrow rather than snapping.
        self.assertGreater(len({frozenset(aircraft_map._sprite(d)) for d in range(360)}), 90)
        self.assertNotEqual(set(aircraft_map._sprite(10)), north)
        radians = aircraft_map.math.radians
        self.assertNotEqual(aircraft_map._plane((10, 10), radians(10), 30, 20, set()),
                            aircraft_map._plane((10, 10), 0, 30, 20, set()))

    def test_plane_sprite_is_clipped_and_reserves_whole_text_cells(self):
        for angle in (0, aircraft_map.math.pi / 4, aircraft_map.math.pi / 2):
            with self.subTest(angle=angle):
                reserved = {(1, 1), (2, 1), (3, 1)}
                cells = aircraft_map._plane((3, 5), angle, 6, 4, reserved)
                self.assertTrue(cells)
                self.assertTrue(all(0 <= x < 6 and 0 <= y < 4 for x, y in cells))
                self.assertFalse(reserved.intersection(cells))
                self.assertTrue(all(0 < mask < 64 for mask in cells.values()))

    def test_plane_rows_are_centred_on_the_map_pixel(self):
        # An east-bound arrow is symmetric about its centre row; that row must
        # be the arrow row whose centre lies nearest the map pixel's centre.
        for y in range(8, 14):
            with self.subTest(y=y):
                cells = aircraft_map._plane((10, y), aircraft_map.math.pi / 2, 30, 20, set())
                rows = [line * aircraft_map.ARROW_ROWS + bit // aircraft_map.ARROW_COLS
                        for (_, line), mask in cells.items() for bit in range(6) if mask >> bit & 1]
                self.assertEqual((min(rows) + max(rows)) / 2, round((y + .5) * 1.5 - .5))

    def test_plane_uses_subcell_detail_without_changing_its_footprint(self):
        cells = aircraft_map._plane((30, 30), 0, 40, 20, set())
        self.assertGreater(sum(mask.bit_count() for mask in cells.values()), 15)
        self.assertLessEqual(max(x for x, _ in cells) - min(x for x, _ in cells) + 1, 7)
        self.assertLessEqual(max(y for _, y in cells) - min(y for _, y in cells) + 1, 4)
        # Moving one fine pixel must affect the icon before its center
        # moves to another terminal cell.
        self.assertNotEqual(cells, aircraft_map._plane((31, 30), 0, 40, 20, set()))

    def test_screen_track_follows_the_projected_course_and_keeps_proportions(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((80, 24))
        # Due east at the map edge, flying north: the chart is azimuthal
        # equidistant, so the arrow still points up with its north footprint.
        rows = [{"hex": "AAAAAA", "lat": 0, "lon": .6, "track": 0}]
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=rows,
                                        selected="AAAAAA", radius_nm=50, labels=False)
        marked = {(x, y) for x, y, _ in targets if scr.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS}
        self.assertTrue(marked)
        self.assertLessEqual(max(x for x, _ in marked) - min(x for x, _ in marked) + 1, 7)
        self.assertLessEqual(max(y for _, y in marked) - min(y for _, y in marked) + 1, 4)
        self.assertIn(scr.cells[min(y for _, y in marked)][min(marked, key=lambda c: c[1])[0]][0],
                      aircraft_map.PIXEL_GLYPHS)
        self.assertIn("├", scr.dump_text().splitlines()[0])
        self.assertIn("┤ 25 NM", scr.dump_text().splitlines()[0])

    def test_captions_are_clickable_and_selected_plane_owns_overlapping_cells(self):
        scr = Screen(out=io.StringIO())
        scr.resize((80, 24))
        rows = [{"hex": "AAAAAA", "flight": "LEADER", "lat": .1, "lon": .1,
                 "track": 90, "gs": 350, "alt_baro": 12000},
                {"hex": "BBBBBB", "flight": "SECOND", "lat": .1, "lon": .1, "track": 90}]
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=rows,
                                        selected="AAAAAA")
        text = scr.dump_text()
        self.assertIn("LEADER", text)
        self.assertIn("12000ft 350kt 090T", text)
        self.assertEqual(len({(x, y) for x, y, _ in targets}), len(targets))
        marker_count = 0
        for x, y, address in targets:
            char, _, _, _ = scr.cells[y][x]
            if char in aircraft_map.PIXEL_GLYPHS:
                marker_count += 1
                self.assertEqual(address, "AAAAAA")
                self.assertIn(theme.YELLOW, scr.cells[y][x][1:3])
        self.assertGreater(marker_count, 0)
        row = next(i for i, line in enumerate(text.splitlines()) if "LEADER" in line)
        col = text.splitlines()[row].index("LEADER")
        self.assertTrue(all((x, row, "AAAAAA") in targets for x in range(col, col + 6)))

    def test_selected_aircraft_without_map_marker_explains_why(self):
        for receiver, position, radius, expected in (
                ((0, 0), {}, 50, "No fresh position"),
                ((0, 0), {"lat": 0, "lon": 4}, 50, "Offscreen; - zoom out"),
                ((0, 0), {"lat": 0, "lon": 20}, 200, "Offscreen; m list"),
                (None, {"lat": 0, "lon": 0}, 50, "No receiver position")):
            with self.subTest(expected=expected):
                scr = Screen(out=io.StringIO())
                scr.resize((40, 12))
                row = {"hex": "ABC123", "alt_baro": 12000, **position}
                with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
                    targets = aircraft_map.draw(scr, 2, 2, 36, 8, receiver=receiver, rows=[row],
                                                selected="ABC123", radius_nm=radius)
                self.assertEqual(targets, [])
                self.assertIn("ABC123 | " + expected, scr.dump_text())

    def test_selected_trail_remains_visible_when_current_position_leaves_map(self):
        trail = ((TrailPoint(100, .2, -.5), TrailPoint(101, .2, .5)),)
        for position in ({"lat": 0, "lon": 4}, {}):
            with self.subTest(position=position):
                scr = Screen(out=io.StringIO())
                self.addCleanup(scr.out.close)
                scr.resize((80, 24))
                with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
                    targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0),
                                                rows=[{"hex": "ABC123", **position}], selected="ABC123",
                                                trails={"ABC123": trail})
                self.assertEqual(targets, [])
                self.assertTrue(any(char in aircraft_map.PIXEL_GLYPHS and ink == theme.MAP_TRAIL
                                    for row in scr.cells for char, ink, _, _ in row))
                scr.clear()
                with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
                    aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0),
                                      rows=[{"hex": "ABC123", **position}], selected=None,
                                      trails={"ABC123": trail})
                self.assertFalse(any(ink == theme.MAP_TRAIL
                                     for row in scr.cells for _, ink, _, _ in row))

    def test_selected_trail_preserves_landmark_pixels_without_labels(self):
        trail = ((TrailPoint(100, .2, -.5), TrailPoint(101, .2, .5)),)
        for kind, expected in (("airport", theme.PURPLE), ("city", theme.DIM)):
            with self.subTest(kind=kind):
                scr = Screen(out=io.StringIO())
                self.addCleanup(scr.out.close)
                scr.resize((80, 24))
                landmark = aircraft_map_data.Landmark(kind, "Crossing", .2, 0, 1)
                geography = aircraft_map_data.MapData(landmarks=(landmark,))
                with patch("hog.aircraft_map._geography", return_value=geography):
                    aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0),
                                      rows=[{"hex": "ABC123"}], selected="ABC123",
                                      trails={"ABC123": trail}, labels=False)
                self.assertTrue(any(char in aircraft_map.PIXEL_GLYPHS and ink == expected
                                    for row in scr.cells for char, ink, _, _ in row))
                self.assertTrue(any(char in aircraft_map.PIXEL_GLYPHS and ink == theme.MAP_TRAIL
                                    for row in scr.cells for char, ink, _, _ in row))


class BasemapCacheTests(unittest.TestCase):
    def setUp(self):
        aircraft_map._geography_pixels.cache_clear()
        aircraft_map._geography_raster.cache_clear()
        self.addCleanup(aircraft_map._geography_pixels.cache_clear)
        self.addCleanup(aircraft_map._geography_raster.cache_clear)
        self.geography = aircraft_map_data.MapData(polylines=(
            aircraft_map_data.Polyline("coast", ((-.7, -.7), (.7, .7))),
            aircraft_map_data.Polyline("river", ((-.3, -.6), (-.3, .6)), "River")))
        self.scr = Screen(out=io.StringIO())
        self.addCleanup(self.scr.out.close)
        self.scr.resize((80, 26))

    def draw(self, *, receiver=(0, 0), width=80, height=24, radius=50, trails=None):
        self.scr.clear()
        with patch("hog.aircraft_map._geography", return_value=self.geography):
            aircraft_map.draw(self.scr, 0, 0, width, height, receiver=receiver,
                              rows=[{"hex": "ABC123"}], selected="ABC123",
                              radius_nm=radius, trails=trails)
        return tuple(tuple(row) for row in self.scr.cells), tuple(self.scr.images)

    def test_redraws_reuse_basemap_without_retaining_trails(self):
        trail = ((TrailPoint(100, .3, -.6), TrailPoint(101, .3, .6)),)
        for native in (False, True):
            with self.subTest(native=native):
                self.scr.sixel, self.scr.cell_px = native, (8, 16)
                original = self.draw()
                with patch("hog.aircraft_map.project", wraps=aircraft_map.project) as project:
                    self.assertEqual(self.draw(), original)
                    project.assert_not_called()
                    self.assertNotEqual(self.draw(trails={"ABC123": trail}), original)
                    self.assertTrue(project.called)
                self.assertEqual(self.draw(), original)

    def test_live_fix_jitter_reuses_the_cached_basemap(self):
        # A GPS fix moves by metres between reports. The chart cannot show
        # less than a quarter pixel, so the cached base layers must be reused
        # instead of projecting every coastline point again each second.
        for native in (False, True):
            with self.subTest(native=native):
                self.scr.sixel, self.scr.cell_px = native, (8, 16)
                original = self.draw(receiver=(0, 0))
                with patch("hog.aircraft_map.project", wraps=aircraft_map.project) as project:
                    for receiver in ((0.000004, 0.000006), (-0.000003, -0.000005)):
                        self.assertEqual(self.draw(receiver=receiver), original)
                    project.assert_not_called()
                    # Moving by a whole pixel is a visible change and redraws.
                    self.assertNotEqual(self.draw(receiver=(0, 0.05)), original)
                    self.assertTrue(project.called)
        for receiver in ((89.9999999, 179.9999999), (-89.9999999, -179.9999999)):
            lat, lon = aircraft_map._basemap_origin(receiver, 8.2, 4.1)
            self.assertTrue(-90 <= lat <= 90 and -180 <= lon < 180, (receiver, lat, lon))

    def test_basemap_follows_receiver_zoom_and_chart_size(self):
        previous = self.draw()
        for parameters in ({"receiver": (.2, .2)}, {"radius": 25},
                           {"width": 70, "height": 20}):
            with self.subTest(parameters=parameters), \
                    patch("hog.aircraft_map.project", wraps=aircraft_map.project) as project:
                changed = self.draw(**parameters)
                self.assertTrue(project.called)
                self.assertNotEqual(changed, previous)
                project.reset_mock()
                self.assertEqual(self.draw(**parameters), changed)
                project.assert_not_called()
                previous = changed


class AircraftMapUITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "ADSB")
        self.app.state.connected = True
        self.app.state.aircraft_receiver = (50, 20)
        self.app.state.aircraft_status = "Receiving 1090 MHz - readsb"
        # Renderer uses the real data in its separate data-layer tests.
        mock_map = patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData())
        mock_map.start()
        self.addCleanup(mock_map.stop)

    def report(self, at, flight="EARLIER", lat=50.1):
        self.app.state.aircraft_snapshot = Snapshot(
            ({"hex": "ABC123", "flight": flight, "seen": 0, "seen_pos": 0,
              "lat": lat, "lon": 20.1, "alt_baro": 12000, "gs": 300, "track": 90},),
            int(at), at, at, at + 1000, 90)
        self.draw(at)

    def draw(self, at):
        with patch("hog.app.time.monotonic", return_value=at):
            self.app.draw()

    def press(self, key, at):
        with patch("hog.app.time.monotonic", return_value=at):
            self.app.handle_key(key)

    def test_first_distant_fix_fits_but_manual_zoom_stays_put(self):
        self.draw(99)
        self.report(100, lat=51.3)
        self.assertIn("N ↑  100 NM", self.app.scr.dump_text())
        self.assertIn("1 in view", self.app.scr.dump_text())
        self.press("+", 100)
        self.report(101, lat=51.3)
        self.assertIn("N ↑  50 NM", self.app.scr.dump_text())
        self.assertIn("Offscreen", self.app.scr.dump_text())

    def test_auto_map_toggle_zoom_and_small_layout(self):
        self.report(100)
        self.assertTrue(self.app._aircraft_map_mode)
        self.assertIn("N ↑  50 NM", self.app.scr.dump_text())
        self.press("+", 100)
        self.assertEqual(self.app._aircraft_range, 25)
        self.press("-", 100)
        self.assertEqual(self.app._aircraft_range, 50)
        self.assertTrue(self.app.engine.cmds.empty())
        self.press("m", 100)
        self.draw(100)
        self.assertIn("GS kt", self.app.scr.dump_text())
        self.assertNotIn("N ↑", self.app.scr.dump_text())
        self.press("m", 100)
        for size in ((124, 27), (80, 24), (74, 16), (73, 16), (60, 16), (40, 12)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.draw(100)
                text = self.app.scr.dump_text()
                self.assertIn("ABC123", text)
                self.assertIn("LIVE", text)
                self.assertIn("-/+ range", text)
                self.assertIn("w labels", text)
                self.assertIn("m list", text)
                self.assertTrue(all(len(line) <= size[0] for line in text.splitlines()))

    def test_rewind_detail_uses_history_while_new_reception_continues(self):
        self.report(100)
        self.report(110, "LATER", 50.2)
        self.press("[", 110)
        self.draw(110)
        self.assertIn("REPLAY -00:10", self.app.scr.dump_text())
        self.assertIn("EARLIER", self.app.scr.dump_text())
        self.assertNotIn("LATER", self.app.scr.dump_text())
        self.press("ENTER", 110)
        self.assertIn("Callsign: EARLIER", self.app.overlay.lines)
        self.report(120, "NEWEST", 50.3)
        self.assertEqual(self.app._aircraft_history.latest_at, 120)
        self.assertIn("Callsign: EARLIER", self.app.overlay.lines)
        self.assertFalse(self.app.state.paused)
        self.press("ESC", 120)
        self.press("\\", 120)
        self.draw(120)
        self.assertIn("NEWEST", self.app.scr.dump_text())
        self.assertIsNone(self.app._aircraft_replay_at)

    def test_rewind_clamps_to_retention_and_click_returns_to_live(self):
        for at in range(100, 411, 10):
            self.report(at)
        for _ in range(10):
            self.press("{", 410)
        self.draw(410)
        self.assertEqual(self.app._aircraft_replay_at, 110)
        self.assertIn("REPLAY -05:00", self.app.scr.dump_text())
        left, y, width, oldest, now = self.app._aircraft_timeline
        self.app._handle_mouse(0, left + width, y + 1, True)
        self.assertIsNone(self.app._aircraft_replay_at)
        self.assertTrue(self.app.engine.cmds.empty())

    def test_mouse_track_selection_and_unpositioned_aircraft_details(self):
        self.report(100)
        self.app.state.aircraft_snapshot = Snapshot((
            {"hex": "AAAAAA", "seen": 0},
            {"hex": "BBBBBB", "seen": 0, "seen_pos": 0, "lat": 50.1, "lon": 20.2}),
            1, 101, 101, 1101, 90)
        self.draw(101)
        point = next(p for p in self.app._aircraft_targets if p[2] == "BBBBBB")
        self.app._handle_mouse(0, point[0] + 1, point[1] + 1, True)
        self.assertEqual(self.app._aircraft_selected, "BBBBBB")
        self.press("HOME", 101)
        self.press("ENTER", 101)
        self.assertIn("Position (lat, lon): --", self.app.overlay.lines)

    def test_map_limits_trails_to_selection_and_rebuilds_for_replay(self):
        with patch("hog.aircraft_map.draw", wraps=aircraft_map.draw) as draw_map:
            for at in (100, 101):
                rows = tuple({"hex": address, "seen": 0, "seen_pos": 0,
                              "lat": 50.1, "lon": 20 + (at - 99) * .1 + index * .2}
                             for index, address in enumerate(("AAAAAA", "BBBBBB")))
                self.app.state.aircraft_snapshot = Snapshot(rows, at, at, at, at + 1000, 90)
                self.draw(at)
            trails = draw_map.call_args.kwargs["trails"]
            self.assertEqual(set(trails), {"AAAAAA"})
            self.assertEqual([point.at for point in trails["AAAAAA"][0]], [100, 101])
            self.assertEqual(len(draw_map.call_args.kwargs["rows"]), 2)

            self.press("DOWN", 101)
            self.draw(101)
            trails = draw_map.call_args.kwargs["trails"]
            self.assertEqual(set(trails), {"BBBBBB"})
            self.assertEqual([point.at for point in trails["BBBBBB"][0]], [100, 101])

            self.app._aircraft_replay_at = 100
            self.draw(102)
            trails = draw_map.call_args.kwargs["trails"]
            self.assertEqual(set(trails), {"BBBBBB"})
            self.assertEqual([point.at for point in trails["BBBBBB"][0]], [100])

    def test_map_without_receiver_skips_trails_but_preserves_history(self):
        self.report(100)
        self.app.state.aircraft_receiver = None
        self.app.gps_endpoint = None
        with patch.object(self.app._aircraft_history, "trails") as trails:
            self.report(101, lat=50.2)
            trails.assert_not_called()
        self.assertEqual(self.app._aircraft_history.latest_at, 101)
        self.app.state.aircraft_receiver = (50, 20)
        with patch("hog.aircraft_map.draw", wraps=aircraft_map.draw) as draw_map:
            self.draw(102)
        trail = draw_map.call_args.kwargs["trails"]["ABC123"][0]
        self.assertEqual([point.at for point in trail], [100, 101])

    def test_historical_empty_frame_is_independent_of_current_pause(self):
        self.app._aircraft_map_mode = False
        self.app.state.aircraft_snapshot = Snapshot((), 1, 100, 100, 1100, 90)
        self.draw(100)
        self.app._aircraft_replay_at = 100
        self.app.state.paused = True
        self.draw(110)
        self.assertIn("No aircraft at this replay time.", self.app.scr.dump_text())
        self.assertNotIn("Aircraft reception paused.", self.app.scr.dump_text())

    def test_expired_history_returns_to_live_and_never_exceeds_five_minutes(self):
        self.report(100)
        self.app._aircraft_replay_at = 100
        self.app.state.paused = True
        self.draw(110)
        self.draw(800)
        self.assertIsNone(self.app._aircraft_replay_at)
        self.assertNotIn("REPLAY", self.app.scr.dump_text())
        self.assertIn("LIVE", self.app.scr.dump_text())

    def test_historical_range_sort_survives_current_gps_loss(self):
        self.report(100)
        self.app._aircraft_replay_at = 100
        self.app.state.aircraft_receiver = None
        self.app.gps_endpoint = None
        self.app._aircraft_sort = "altitude"
        self.press("s", 110)
        self.assertEqual(self.app._aircraft_sort, "range")
        self.assertIn("_range_nm", self.app._aircraft_rows()[0])

    def test_timeline_does_not_move_during_mouse_seek(self):
        self.report(100)
        self.report(110)
        before = self.app._aircraft_timeline[:3]
        self.press("[", 110)
        self.draw(110)
        self.assertEqual(self.app._aircraft_timeline[:3], before)

    def test_history_keeps_recording_below_minimum_terminal_size(self):
        self.app.scr.resize((20, 6))
        self.report(100)
        self.assertEqual(self.app._aircraft_history.frame(100).rows[0]["flight"], "EARLIER")
        self.report(110, "LATER")
        self.assertEqual(self.app._aircraft_history.latest_at, 110)

    def test_replay_gps_fix_expires_during_display_stall(self):
        self.app.state.aircraft_receiver = None
        self.app._gps_client = gps.Client()
        self.app._gps_client._report({"class": "TPV", "mode": 3, "lat": 50, "lon": 20}, now=100)
        self.report(100)
        self.report(120, "AFTER GAP")
        self.app._aircraft_replay_at = 115
        self.draw(120)
        frame = self.app._aircraft_history.frame(115)
        self.assertIsNone(frame.receiver)
        self.assertNotIn("_range_nm", self.app._aircraft_rows()[0])
        self.assertIn("GPS fix stale", self.app.scr.dump_text())
        self.assertNotIn("GPS 3D LOCK", self.app.scr.dump_text())

    def test_clicking_any_sidebar_column_selects_row(self):
        self.report(100)
        self.app.state.aircraft_snapshot = Snapshot((
            {"hex": "AAAAAA", "seen": 0}, {"hex": "BBBBBB", "seen": 0}),
            1, 101, 101, 1101, 90)
        self.draw(101)
        points = [p for p in self.app._aircraft_targets if p[2] == "BBBBBB"]
        for point in (points[5], points[-1]):
            self.app._aircraft_selected = "AAAAAA"
            self.app._handle_mouse(0, point[0] + 1, point[1] + 1, True)
            self.assertEqual(self.app._aircraft_selected, "BBBBBB")

    def test_map_pages_match_sidebar_capacity_and_end_keeps_a_full_page(self):
        self.app.state.aircraft_snapshot = Snapshot(
            tuple({"hex": "%06X" % n, "seen": 0} for n in range(30)),
            30, 100, 100, 1100, 90)
        for size, page in (((124, 27), 12), ((96, 18), 3)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.draw(100)
                self.press("HOME", 100)
                self.draw(100)
                before = {address for _, _, address in self.app._aircraft_targets}
                self.assertEqual(before, {"%06X" % n for n in range(page)})
                self.press("PGDN", 100)
                self.assertEqual(self.app._aircraft_selected, "%06X" % page)
                self.draw(100)
                after = {address for _, _, address in self.app._aircraft_targets}
                # Consecutive pages expose every row between their selections.
                self.assertTrue({"%06X" % n for n in range(page + 1)} <= before | after)
                self.press("PGUP", 100)
                self.assertEqual(self.app._aircraft_selected, "000000")
                self.press("END", 100)
                self.draw(100)
                self.assertEqual({address for _, _, address in self.app._aircraft_targets},
                                 {"%06X" % n for n in range(30 - page, 30)})
                self.assertIn("TRACKED 30/30", self.app.scr.dump_text())
        self.press("m", 100)
        self.press("HOME", 100)
        self.press("PGDN", 100)
        self.assertEqual(self.app._aircraft_selected, "000009")  # Full list: 18 - 9 rows.

    def test_empty_map_reports_reception_and_filter_state(self):
        s = self.app.state
        for snapshot, error, paused, expected, hint in (
                (None, "", False, "Waiting for aircraft telemetry.", "The decoder has not reported yet."),
                (Snapshot((), 0, 100, 100, 1100), "", False,
                 "No aircraft heard in the last 60 s.", "Waiting for Mode S / ADS-B messages."),
                (Snapshot((), 0, 90, 90, 1090), "", False,
                 "Aircraft telemetry unavailable.", "Waiting for fresh decoder telemetry."),
                (None, "readsb stopped", False, "Aircraft telemetry unavailable.", "Check the receiver/decoder status."),
                (None, "", True, "Aircraft reception paused.", "Space resumes reception.")):
            with self.subTest(expected=expected, hint=hint):
                s.aircraft_snapshot, s.aircraft_error, s.paused = snapshot, error, paused
                self.draw(100)
                text = self.app.scr.dump_text()
                self.assertIn(expected, text)
                self.assertIn(hint, text)
                self.assertNotIn("No positioned aircraft", text)
        s.paused = False
        s.aircraft_snapshot = Snapshot(({"hex": "ABC123", "seen": 0},), 1, 100, 100, 1100)
        self.app._aircraft_filter = "positioned"
        self.draw(100)
        self.assertIn("No aircraft match this filter.", self.app.scr.dump_text())
        self.assertIn("Press f to change the aircraft filter.", self.app.scr.dump_text())

    def test_map_without_receiver_does_not_claim_to_wait_for_disabled_gps(self):
        self.app.state.aircraft_receiver = None
        self.app.gps_endpoint = None
        self.app._aircraft_map_mode = True
        self.draw(100)
        self.assertIn("GPS disabled", self.app.scr.dump_text())
        self.assertNotIn("Waiting for GPS lock", self.app.scr.dump_text())

    def test_map_keeps_current_filter_and_sort_visible_on_small_screen(self):
        self.report(100)
        self.press("s", 100)
        self.press("f", 100)
        self.press("f", 100)
        self.app.scr.resize((40, 12))
        self.draw(100)
        self.assertIn("s:recent f:airborne", self.app.scr.dump_text())


if __name__ == "__main__":
    unittest.main()


class OverlayArrowTests(unittest.TestCase):
    """Terminals with sixel graphics get one anti-aliased arrow at every heading."""

    CELL = (10, 22)

    def screen(self, size=(80, 24)):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize(size)
        scr.sixel, scr.cell_px = True, self.CELL
        return scr

    def test_bitmap_is_the_same_arrow_turned_to_every_heading(self):
        areas, boxes = {}, {}
        for degrees in range(0, 360, 15):
            for phase in ((0, 0), (1, 1), (1, 0)):
                levels, left, top = aircraft_map._overlay_bitmap(degrees, phase, self.CELL)
                self.assertEqual(len(levels) % aircraft_map.sixel.BAND, 0)
                self.assertEqual(levels.shape[1] % self.CELL[0], 0)
                self.assertLessEqual(levels.shape[1] // self.CELL[0], 8)
                self.assertLessEqual(left, 0)
                self.assertLessEqual(top, 0)
                ys, xs = np.nonzero(levels)
                areas[degrees, phase] = levels.sum() / aircraft_map._OVERLAY_STEPS
                boxes[degrees, phase] = (xs.max() - xs.min() + 1, ys.max() - ys.min() + 1)
                # Nothing is clipped: the arrow stays clear of the image edges.
                self.assertGreater(xs.min(), 0)
                self.assertGreater(ys.min(), 0)
                self.assertLess(xs.max(), levels.shape[1] - 1)
                self.assertLess(ys.max(), len(levels) - 1)
        expected = aircraft_map._OVERLAY_LENGTH * aircraft_map._OVERLAY_WIDTH * self.CELL[0] ** 2 / 2
        for key, area in areas.items():
            with self.subTest(key=key):
                self.assertAlmostEqual(area / expected, 1, delta=.03)
        length, width = aircraft_map._OVERLAY_LENGTH * self.CELL[0], aircraft_map._OVERLAY_WIDTH * self.CELL[0]
        for phase in ((0, 0), (1, 1)):
            self.assertAlmostEqual(boxes[0, phase][0], width, delta=2)
            self.assertAlmostEqual(boxes[0, phase][1], length, delta=2)
            self.assertAlmostEqual(boxes[90, phase][0], length, delta=2)
            self.assertAlmostEqual(boxes[90, phase][1], width, delta=2)
            self.assertEqual(boxes[0, phase], boxes[180, phase])
            self.assertEqual(boxes[90, phase], boxes[270, phase])
        # The tip leads: heading north the topmost pixels sit over the centre column.
        levels, left, top = aircraft_map._overlay_bitmap(0, (1, 1), self.CELL)
        cx = (1 + .5) * self.CELL[0] / aircraft_map.SUBCOLS - left * self.CELL[0]
        ys, xs = np.nonzero(levels)
        self.assertAlmostEqual(xs[ys == ys.min()].mean(), cx, delta=1.5)
        self.assertGreater(len(xs[ys == ys.max()]), 0.8 * width)

    def test_overlay_plane_reports_footprint_and_hides_text_cells(self):
        reserved = {(col, 0) for col in range(12)}
        cells, image = aircraft_map._overlay_plane((20, 10), 0, 40, 20, reserved, self.CELL, theme.LIME)
        self.assertTrue(cells)
        self.assertTrue(all(value is None for value in cells.values()))
        col, row, cols, rows, spill, payload = image
        self.assertTrue(payload.startswith("\x1bP0;1;0q"))
        self.assertTrue(all(col <= cx < col + cols and row <= cy < row + rows for cx, cy in cells))
        self.assertLessEqual(cols, 4)
        self.assertLessEqual(rows, 4)
        self.assertIn(spill, (0, 1))
        self.assertIn((10, 5), cells)
        # Against the caption row the top cells are hidden, not painted over the text.
        cells, image = aircraft_map._overlay_plane((6, 2), 0, 40, 20, reserved, self.CELL, theme.LIME)
        self.assertTrue(cells)
        self.assertFalse(reserved.intersection(cells))
        self.assertGreaterEqual(image[1], 1)
        # Hidden cells make their own payload, the open sky its own.
        clear = aircraft_map._overlay_plane((6, 12), 0, 40, 20, reserved, self.CELL, theme.LIME)[1][5]
        self.assertNotEqual(clear, image[5])
        # Off the map entirely there is nothing to draw.
        self.assertEqual(aircraft_map._overlay_plane((6, 2), 0, 40, 20, set(range(0)) | {(c, r) for c in range(40) for r in range(20)},
                                                     self.CELL, theme.LIME), ({}, None))

    def test_map_registers_overlays_and_keeps_geography_under_them(self):
        rows = [{"hex": "AAAAAA", "flight": "NORTH", "lat": .1, "lon": .1, "track": 0, "gs": 400, "alt_baro": 30000},
                {"hex": "BBBBBB", "flight": "EAST", "lat": -.1, "lon": -.1, "track": 90},
                {"hex": "CCCCCC", "flight": "NOTRK", "lat": -.2, "lon": .2}]
        line = aircraft_map_data.Polyline("coast", tuple((step / 10, step / 10) for step in range(-5, 6)))
        geography = aircraft_map_data.MapData(polylines=(line,))
        for sixel_on in (True, False):
            with self.subTest(sixel=sixel_on):
                scr = self.screen()
                scr.sixel = sixel_on
                with patch("hog.aircraft_map._geography", return_value=geography):
                    targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=rows,
                                                selected="AAAAAA", radius_nm=50)
                planes = {address for _, _, address in targets}
                self.assertEqual(planes, {"AAAAAA", "BBBBBB", "CCCCCC"})
                glyph_cells = {(x, y) for x, y, _ in targets if scr.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS
                               and scr.cells[y][x][1] in (theme.YELLOW, theme.LIME)}
                if sixel_on:
                    self.assertEqual(len(scr.images), 3)
                    # The chart is one native-pixel layer below both arrows.
                    for x, y, w, h, payload, _ in scr.images[1:]:
                        rect = {(x + i, y + j) for i in range(w) for j in range(h)}
                        self.assertTrue(rect <= {(col, line) for col in range(80) for line in range(22)})
                        # Every overlay sits on hit cells of a plane with a track.
                        owners = {a for cx, cy, a in targets if (cx, cy) in rect}
                        self.assertTrue(owners & {"AAAAAA", "BBBBBB"})
                        self.assertTrue(payload.startswith("\x1bP0;1;0q"))
                    # Neither map lines nor arrows leave coarse glyphs behind.
                    self.assertFalse(glyph_cells)
                    self.assertFalse(any(char in aircraft_map.PIXEL_GLYPHS
                                         and ink == theme.MAP_COAST
                                         for row in scr.cells for char, ink, _, _ in row))
                    text = scr.dump_text()
                    self.assertIn("NORTH", text)
                    self.assertIn("EAST", text)
                else:
                    self.assertEqual(scr.images, [])
                    self.assertTrue(glyph_cells)
                unknown = [(x, y) for x, y, a in targets if a == "CCCCCC" and scr.cells[y][x][0] == "✈"]
                self.assertEqual(len(unknown), 1)

    def test_native_trail_is_continuous_and_preserves_gaps_and_landmarks(self):
        scr = self.screen()
        trail = ((TrailPoint(100, .2, -.6), TrailPoint(101, .4, -.2)),
                 (TrailPoint(103, .2, .2), TrailPoint(104, .4, .6)))
        landmark = aircraft_map_data.Landmark("airport", "Crossing", .3, -.4, 1)
        geography = aircraft_map_data.MapData(landmarks=(landmark,))
        encoded = {}
        encode = aircraft_map.sixel.encode

        def record(levels, palette):
            payload = encode(levels, palette)
            encoded[payload] = levels.copy(), tuple(palette)
            return payload

        with patch("hog.aircraft_map._geography", return_value=geography), \
                patch("hog.aircraft_map.sixel.encode", side_effect=record):
            aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0),
                              rows=[{"hex": "ABC123"}], selected="ABC123",
                              trails={"ABC123": trail}, labels=False)
        self.assertEqual(len(scr.images), 1)
        x, y, _, _, payload, _ = scr.images[0]
        levels, palette = encoded[payload]
        ys, xs = np.nonzero(levels)
        columns = np.unique(xs + x * self.CELL[0])
        groups = np.split(columns, np.flatnonzero(np.diff(columns) > 1) + 1)
        self.assertEqual(len(groups), 2)   # no line across the observation gap
        self.assertTrue(all(len(group) > 80 for group in groups))
        # A sloping line advances through native rows between the block grid.
        self.assertGreater(len(np.unique(ys)), self.CELL[1])
        self.assertIn(palette.index(theme.PURPLE) + 1, levels)
        self.assertFalse(any(char in aircraft_map.PIXEL_GLYPHS
                             for row in scr.cells for char, *_ in row))
        scr.flush()
        self.assertEqual(scr._shown, scr.images)

    def test_native_map_hides_text_and_unknown_track_aircraft_cells(self):
        scr = self.screen()
        # Dense crossing geometry must not paint through any chart text.
        lines = tuple(aircraft_map_data.Polyline("coast", ((lat, -.8), (lat, .8)))
                      for lat in np.linspace(-.8, .8, 90))
        geography = aircraft_map_data.MapData(polylines=lines)
        encoded = {}
        encode = aircraft_map.sixel.encode

        def record(levels, palette):
            payload = encode(levels, palette)
            encoded[payload] = levels.copy()
            return payload

        with patch("hog.aircraft_map._geography", return_value=geography), \
                patch("hog.aircraft_map.sixel.encode", side_effect=record):
            targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0),
                                        rows=[{"hex": "ABC123", "flight": "UNKNOWN", "lat": .2, "lon": .2}],
                                        selected="ABC123")
        self.assertEqual(len(scr.images), 1)
        x, y, _, _, payload, _ = scr.images[0]
        ys, xs = np.nonzero(encoded[payload])
        painted = {(x + int(px) // self.CELL[0], y + int(py) // self.CELL[1])
                   for px, py in zip(xs, ys)}
        self.assertTrue(painted)
        self.assertTrue(targets)
        self.assertIn("UNKNOWN", scr.dump_text())
        self.assertTrue(all(scr.cells[py][px][0] == " " for px, py in painted))
        self.assertFalse(painted.intersection((px, py) for px, py, _ in targets))

    def test_refused_native_lines_restore_the_solid_fallback(self):
        geography = aircraft_map_data.MapData(polylines=(
            aircraft_map_data.Polyline("coast", ((-.7, -.7), (.7, .7))),))
        trail = ((TrailPoint(100, .3, -.6), TrailPoint(101, .3, .6)),)
        screens = []
        for sixel_on in (False, True):
            scr = self.screen()
            scr.sixel = sixel_on
            with patch("hog.aircraft_map._geography", return_value=geography), \
                    patch("hog.aircraft_map.graphics.Raster.draw", return_value=False):
                aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0),
                                  rows=[{"hex": "ABC123"}], selected="ABC123", trails={"ABC123": trail})
            screens.append(scr)
        self.assertEqual(screens[1].cells, screens[0].cells)
        self.assertEqual(screens[1].images, [])

    def test_cached_geography_does_not_retain_trails_or_stale_cell_geometry(self):
        scr = self.screen()
        geography = aircraft_map_data.MapData(polylines=(
            aircraft_map_data.Polyline("coast", ((-.7, -.7), (.7, .7))),))
        trail = ((TrailPoint(100, .3, -.6), TrailPoint(101, .3, .6)),)
        aircraft_map._geography_raster.cache_clear()
        payloads = []
        with patch("hog.aircraft_map._geography", return_value=geography):
            for trails in ({}, {"ABC123": trail}, {}):
                scr.clear()
                aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0),
                                  rows=[{"hex": "ABC123"}], selected="ABC123", trails=trails)
                payloads.append(scr.images[0][4])
            stats = aircraft_map._geography_raster.cache_info()
            self.assertEqual((stats.hits, stats.misses), (2, 1))
            self.assertEqual(payloads[0], payloads[2])
            self.assertNotEqual(payloads[0], payloads[1])
            scr.clear()
            scr.cell_px = (8, 16)
            aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0),
                              rows=[{"hex": "ABC123"}], selected="ABC123")
        self.assertEqual(aircraft_map._geography_raster.cache_info().misses, 2)
        self.assertNotEqual(scr.images[0][4], payloads[0])

    def test_selected_overlay_is_painted_last_and_tiny_maps_fall_back(self):
        rows = [{"hex": "AAAAAA", "lat": .1, "lon": .1, "track": 0},
                {"hex": "BBBBBB", "lat": .1, "lon": .1, "track": 90}]
        scr = self.screen()
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=rows, selected="BBBBBB", radius_nm=50)
        self.assertEqual(len(scr.images), 2)
        selected_payload = scr.images[-1][4]
        def full_ink(colour):                               # the palette entry at full coverage
            return "#4;2;%d;%d;%d" % tuple(round(part * 100 / 255) for part in colour)

        self.assertIn(full_ink(theme.YELLOW), selected_payload)
        self.assertIn(full_ink(theme.LIME), scr.images[0][4])   # the other plane
        # Without a known cell size there is no pixel geometry to draw with.
        scr = self.screen()
        scr.cell_px = None
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=rows, selected=None, radius_nm=50)
        self.assertEqual(scr.images, [])
        self.assertTrue(targets)

    def test_overlay_keeps_higher_priority_unknown_track_marker_visible(self):
        # The terminal emits graphics after text, even when the text belongs
        # to the selected aircraft. Inspect actual encoded pixels, not merely
        # the text canvas and targets that already claimed the hidden marker.
        for selected in ("AAAAAA", None):
            with self.subTest(selected=selected):
                scr = self.screen()
                rows = [{"hex": "BBBBBB", "lat": .1, "lon": .1, "track": 0},
                        {"hex": "AAAAAA", "lat": .1, "lon": .1}]
                encoded = {}
                encode = aircraft_map.sixel.encode

                def record(levels, palette):
                    payload = encode(levels, palette)
                    encoded[payload] = levels.copy()
                    return payload

                aircraft_map._overlay_payload.cache_clear()
                with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()), \
                        patch("hog.aircraft_map.sixel.encode", side_effect=record):
                    targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=rows,
                                                selected=selected, labels=False)
                marker = next((x, y) for x, y, address in targets
                              if address == "AAAAAA" and scr.cells[y][x][0] == "✈")
                self.assertEqual(len(scr.images), 1)
                for x, y, _, _, payload, _ in scr.images:
                    yy, xx = np.nonzero(encoded[payload])
                    painted = {(x + int(px) // self.CELL[0], y + int(py) // self.CELL[1])
                               for px, py in zip(xx, yy)}
                    self.assertTrue(painted)
                    self.assertNotIn(marker, painted)
                    self.assertTrue(all((px, py, "BBBBBB") in targets for px, py in painted))

    def test_arrow_covered_by_higher_priority_markers_keeps_a_glyph_arrow(self):
        # Dense traffic without a ground track can claim every cell of a
        # sixel arrow. The hole-cutting pass then has no image; the aircraft
        # must fall back to its glyph arrow instead of vanishing from the
        # chart while still counting as in view.
        scr = self.screen()
        east_scale, north_scale = 8.2, 4.1   # 80x24 chart at 5 NM: 160x44 map pixels

        def position(px, py):
            east, north = (px - 79.5) / east_scale, (21.5 - py) / north_scale
            return aircraft_map.destination(0, 0, aircraft_map.math.degrees(
                aircraft_map.math.atan2(east, north)), aircraft_map.math.hypot(east, north))

        covered, image = aircraft_map._overlay_plane((60, 20.2), 0, 80, 22, set(), scr.cell_px, theme.LIME)
        self.assertTrue(covered and image)
        rows = [dict(zip(("lat", "lon"), position(60, 20.2)), hex="AAAAAA", track=0)]
        rows += [dict(zip(("lat", "lon"), position(2 * col + .5, 2 * row + .5)), hex="B%05d" % index)
                 for index, (col, row) in enumerate(sorted(covered))]
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=rows, selected=None,
                                        radius_nm=5, labels=False)
        self.assertEqual(scr.images, [])
        arrow = [(x, y) for x, y, address in targets if address == "AAAAAA"]
        self.assertTrue(arrow)
        self.assertTrue(all(scr.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS for x, y in arrow))
        self.assertFalse(set(arrow) & set(covered))
        addresses = {address for _, _, address in targets}
        self.assertTrue(all("B%05d" % index in addresses for index in range(len(covered))))

    def test_overlay_that_would_scroll_the_terminal_falls_back_to_glyphs(self):
        # A map running off the bottom of the screen: a plane along its lowest
        # rows keeps a glyph arrow, one in the middle keeps its overlay.
        rows = [{"hex": "LOWLOW", "lat": -.8, "lon": 0, "track": 180},
                {"hex": "MIDDLE", "lat": .05, "lon": 0, "track": 180}]
        scr = self.screen((80, 26))
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            targets = aircraft_map.draw(scr, 0, 4, 80, 24, receiver=(0, 0), rows=rows, selected=None, radius_nm=50)
        self.assertEqual(len(scr.images), 1)
        glyphs = {a for x, y, a in targets if scr.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS
                  and scr.cells[y][x][1] == theme.LIME}
        self.assertEqual(glyphs, {"LOWLOW"})
        self.assertTrue(any(a == "MIDDLE" for _, _, a in targets))
        for x, y, w, h, _, _ in scr.images:
            self.assertLess(y + h, scr.h - 1)

    def test_recropped_overlay_rechecks_scroll_limit_and_preserves_selected_glyph(self):
        scr = self.screen((80, 24))
        scr.cell_px = (8, 16)

        def position(px, py):
            # In this 80x24 chart, the map has 160x44 pixels and .82/.41
            # east/north pixels per NM. Use actual geographic coordinates.
            east, north = (px - 79.5) / .82, (21.5 - py) / .41
            return aircraft_map.destination(0, 0, aircraft_map.math.degrees(
                aircraft_map.math.atan2(east, north)), aircraft_map.math.hypot(east, north))

        lat, lon = position(60, 30)
        selected_lat, selected_lon = position(60, 26)
        rows = [{"hex": "NORTH1", "lat": lat, "lon": lon, "track": 0},
                {"hex": "SELECT", "lat": selected_lat, "lon": selected_lon}]
        # Removing the top arrow cell changes its sixel band alignment: the
        # first image fits, but the recropped image would reach the last row.
        full = aircraft_map._overlay_plane((60, 30), 0, 80, 22, set(), scr.cell_px, theme.LIME)[1]
        clipped = aircraft_map._overlay_plane((60, 30), 0, 80, 22, {(30, 13)}, scr.cell_px, theme.LIME)[1]
        self.assertLess(7 + full[1] + full[3] + full[4], scr.h)
        self.assertGreaterEqual(7 + clipped[1] + clipped[3] + clipped[4], scr.h)
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            targets = aircraft_map.draw(scr, 0, 7, 80, 24, receiver=(0, 0), rows=rows,
                                        selected="SELECT", labels=False)
        self.assertEqual(scr.images, [])
        self.assertEqual(scr.cells[20][30][0], "✈")
        self.assertIn((30, 20, "SELECT"), targets)
        north = [(x, y) for x, y, address in targets if address == "NORTH1"]
        self.assertTrue(north)
        self.assertTrue(all(scr.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS for x, y in north))
