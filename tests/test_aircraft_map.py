# SPDX-License-Identifier: GPL-3.0-or-later
"""Geometry, replay controls and terminal chart integration without hardware."""
import io
import unittest
from unittest.mock import patch

from hog import aircraft_map, aircraft_map_data, gps, theme
from hog.aircraft import Snapshot
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE
from hog.screen import Screen


class MapGeometryTests(unittest.TestCase):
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
        self.assertEqual([cell[0] for cell in scr.cells[1][1:6]], ["⠤"] * 5)
        self.assertTrue(all(cell[2] == theme.BG for cell in scr.cells[1][1:6]))

    def test_each_subpixel_has_a_distinct_braille_dot_in_one_terminal_cell(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((5, 4))
        for x, y, glyph in ((0, 0, "⠁"), (0, 1, "⠂"), (0, 2, "⠄"), (0, 3, "⡀"),
                            (1, 0, "⠈"), (1, 1, "⠐"), (1, 2, "⠠"), (1, 3, "⢀")):
            with self.subTest(pixel=(x, y)):
                scr.clear()
                scr.cell(3, 1, "X", theme.MAGENTA)
                pixels = aircraft_map.Pixels(2, 4)
                pixels.dot(x, y, theme.CYAN)
                pixels.draw(scr, 2, 1)
                self.assertEqual(scr.cells[1][2][:3], (glyph, theme.CYAN, theme.BG))
                self.assertEqual(scr.cells[1][3][0], "X")
                self.assertEqual(sum(cell[0] != " " for row in scr.cells for cell in row), 2)

    def test_braille_canvas_keeps_partial_cells_and_clears_previous_pixels(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((5, 4))
        pixels = aircraft_map.Pixels(3, 5)
        for y in range(4):
            for x in range(2):
                pixels.dot(x, y, theme.CYAN)
        pixels.dot(2, 4, theme.PURPLE)
        pixels.draw(scr, 1, 1)
        self.assertEqual(scr.cells[1][1][:3], ("⣿", theme.CYAN, theme.BG))
        self.assertEqual(scr.cells[2][2][:3], ("⠁", theme.PURPLE, theme.BG))
        aircraft_map.Pixels(3, 5).draw(scr, 1, 1)
        self.assertTrue(all(scr.cells[y][x][0] == " " and scr.cells[y][x][2] == theme.BG
                            for y in (1, 2) for x in (1, 2)))

    def test_shared_braille_cell_keeps_detail_and_prioritizes_important_features(self):
        # One terminal cell has a single foreground. Even one coast, trail or
        # landmark dot must retain its ink against a cell of lower-priority detail.
        colors = ((72, 62, 88), (28, 80, 112), (40, 112, 144), (56, 144, 168),
                  (60, 82, 72), theme.DIM, theme.PURPLE)
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((2, 2))
        for lower, higher in zip(colors, colors[1:]):
            with self.subTest(lower=lower, higher=higher):
                pixels = aircraft_map.Pixels(2, 4)
                pixels.dot(0, 0, higher)
                for x, y in ((1, 0), (0, 1), (1, 1), (0, 2), (1, 2), (0, 3), (1, 3)):
                    pixels.dot(x, y, lower)
                pixels.draw(scr, 0, 0)
                self.assertEqual(scr.cells[0][0][:3], ("⣿", higher, theme.BG))
                pixels.dot(0, 0, theme.BG)
                pixels.draw(scr, 0, 0)
                self.assertEqual(scr.cells[0][0][:3], ("⣾", lower, theme.BG))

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
        rows = [{"hex": "AAAAAA", "lat": .8269068797, "lon": -1.6943752, "track": 90},
                {"hex": "BBBBBB", "lat": .8269068797, "lon": 0, "track": 90}]
        with patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData()):
            targets = aircraft_map.draw(scr, 2, 2, 70, 18, receiver=(0, 0), rows=rows,
                                        selected="AAAAAA", radius_nm=50)
        self.assertIn("N ↑  50 NM", scr.dump_text().splitlines()[2])
        self.assertEqual({target[2] for target in targets}, {"BBBBBB"})
        self.assertTrue(any(y == 2 and "\u2801" <= scr.cells[y][x][0] <= "\u28ff"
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
        self.assertEqual(aircraft_map._plane((10, 10), None, 30, 20, set()), {(5, 2): 0})
        self.assertIn("TRK --", aircraft_map._telemetry_caption({"track": float("nan")}))

    def test_fine_plane_outline_is_clipped_and_reserves_whole_text_cells(self):
        for angle in (0, aircraft_map.math.pi / 4, aircraft_map.math.pi / 2):
            with self.subTest(angle=angle):
                reserved = {(1, 1), (2, 1), (3, 1)}
                cells = aircraft_map._plane((3, 5), angle, 6, 4, reserved)
                self.assertTrue(cells)
                self.assertTrue(all(0 <= x < 6 and 0 <= y < 4 for x, y in cells))
                self.assertFalse(reserved.intersection(cells))
                self.assertTrue(all(0 < mask <= 255 for mask in cells.values()))

    def test_plane_uses_subcell_detail_without_changing_its_footprint(self):
        cells = aircraft_map._plane((30, 30), 0, 40, 20, set())
        self.assertGreater(sum(mask.bit_count() for mask in cells.values()), 15)
        self.assertLessEqual(max(x for x, _ in cells) - min(x for x, _ in cells) + 1, 8)
        self.assertLessEqual(max(y for _, y in cells) - min(y for _, y in cells) + 1, 5)
        # Moving one fine pixel must affect the silhouette before its center
        # moves to another terminal cell.
        self.assertNotEqual(cells, aircraft_map._plane((31, 30), 0, 40, 20, set()))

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
            if "\u2801" <= char <= "\u28ff":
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
