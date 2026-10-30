# SPDX-License-Identifier: GPL-3.0-or-later
"""Motion integration: visible estimates never become received telemetry."""
import copy
import io
import unittest
from unittest.mock import patch

from hog import aircraft_map, aircraft_map_data, aircraft_motion, aircraft_view
from hog.aircraft import Snapshot
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE
from hog.screen import Screen


def snapshot():
    return Snapshot(({
        "hex": "ABC123", "flight": "VIPER01", "seen": 0, "seen_pos": 2,
        "lat": .025, "lon": -.02, "gs": 900, "track": 90, "alt_baro": 12000,
    },), 1, 100, 100, 1100, 90)


def estimate_hits(screen, targets):
    return [(x, y) for x, y, _ in targets if screen.cells[y][x][0] == "~"]


def plane_cells(screen, targets):
    return {(x, y): screen.cells[y][x][0] for x, y, _ in targets
            if screen.cells[y][x][0] in aircraft_map.PIXEL_GLYPHS}


class AircraftMapMotionTests(unittest.TestCase):
    def setUp(self):
        geography = patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData())
        geography.start()
        self.addCleanup(geography.stop)

    def test_marker_advances_while_original_rows_and_ranges_stay_observed(self):
        source = snapshot()
        before = copy.deepcopy(source)
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((80, 24))
        centers = []
        observed_ranges = []
        for at in (100, 104):
            rows = aircraft_view.rows(source, at, receiver=(0, 0))
            original_rows = copy.deepcopy(rows)
            scr.clear()
            targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0),
                                        rows=rows, selected="ABC123", radius_nm=5, labels=False)
            cells = plane_cells(scr, targets)
            centers.append(((min(x for x, _ in cells) + max(x for x, _ in cells)) / 2,
                            (min(y for _, y in cells) + max(y for _, y in cells)) / 2))
            self.assertEqual(len(estimate_hits(scr, targets)), 1)
            self.assertIn("~EST", scr.dump_text())
            self.assertIn("EST %.1fs |" % (at - 98), scr.dump_text())
            self.assertEqual(rows, original_rows)
            observed_ranges.append(rows[0]["_range_nm"])
        self.assertGreater(centers[1][0], centers[0][0])
        self.assertEqual(centers[1][1], centers[0][1])
        self.assertEqual(observed_ranges[0], observed_ranges[1])
        self.assertEqual(source, before)

    def test_estimate_badge_remains_visible_without_room_for_a_caption(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((12, 6))
        rows = aircraft_view.rows(snapshot(), 100)
        targets = aircraft_map.draw(scr, 0, 0, 12, 6, receiver=(0, 0), rows=rows,
                                    selected="ABC123", radius_nm=5, labels=False)
        self.assertEqual(len(estimate_hits(scr, targets)), 1)
        self.assertNotIn("~EST", scr.dump_text())
        self.assertIn("EST 2.0s", scr.dump_text())

    def test_estimate_labels_preserve_the_entire_plane_at_every_heading(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        for size in ((80, 24), (12, 6)):
            scr.resize(size)
            for track in range(0, 360, 45):
                for labels in (True, False):
                    with self.subTest(size=size, track=track, labels=labels):
                        row = {**snapshot().aircraft[0], "track": track}
                        silhouettes = []
                        for estimated in (False, True):
                            scr.clear()
                            # Hold the location fixed to compare the same pixels.
                            pos = aircraft_motion.Position(row["lat"], row["lon"], estimated, 2)
                            with patch("hog.aircraft_map.aircraft_motion.position", return_value=pos):
                                targets = aircraft_map.draw(
                                    scr, 0, 0, *size, receiver=(0, 0), rows=[row],
                                    selected="ABC123", radius_nm=5, labels=labels)
                            silhouettes.append(plane_cells(scr, targets))
                        self.assertTrue(silhouettes[0])
                        self.assertEqual(silhouettes[0], silhouettes[1])
                        badges = estimate_hits(scr, targets)
                        self.assertEqual(len(badges), 1)
                        left = min(x for x, _ in silhouettes[1])
                        right = max(x for x, _ in silhouettes[1])
                        top = min(y for _, y in silhouettes[1])
                        bottom = max(y for _, y in silhouettes[1])
                        self.assertTrue(all(x < left or x > right or y < top or y > bottom
                                            for x, y in badges))

    def test_estimated_overlapping_planes_keep_selected_silhouette_and_hit_targets(self):
        scr = Screen(out=io.StringIO())
        self.addCleanup(scr.out.close)
        scr.resize((80, 24))
        row = snapshot().aircraft[0]
        rows = [row, {**row, "hex": "DEF456", "flight": "VIPER02"}]
        pos = aircraft_motion.Position(row["lat"], row["lon"], True, 2)
        with patch("hog.aircraft_map.aircraft_motion.position", return_value=pos):
            alone = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=[row],
                                      selected="ABC123", radius_nm=5, labels=False)
            expected = plane_cells(scr, alone)
            scr.clear()
            targets = aircraft_map.draw(scr, 0, 0, 80, 24, receiver=(0, 0), rows=rows,
                                        selected="ABC123", radius_nm=5, labels=False)
        self.assertEqual(plane_cells(scr, targets), expected)
        self.assertTrue(all(address == "ABC123" for x, y, address in targets if (x, y) in expected))
        self.assertEqual({address for x, y, address in targets if scr.cells[y][x][0] == "~"},
                         {"ABC123", "DEF456"})


class AircraftAppMotionTests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(self.app.scr.out.close)
        state = self.app.state
        state.profile = AIOV2_PROFILE
        configure_start(state, "fm", "ADSB")
        state.connected = True
        state.aircraft_receiver = (0, 0)
        state.aircraft_status = "Receiving 1090 MHz - readsb"
        state.aircraft_snapshot = snapshot()
        self.app._aircraft_range = 5
        geography = patch("hog.aircraft_map._geography", return_value=aircraft_map_data.MapData())
        geography.start()
        self.addCleanup(geography.stop)

    def draw(self, at):
        with patch("hog.app.time.monotonic", return_value=at):
            self.app.draw()
        return self.app.scr.dump_text()

    def test_live_refresh_does_not_add_estimates_to_history_or_details(self):
        original = copy.deepcopy(self.app.state.aircraft_snapshot)
        self.assertIn("~VIPER01", self.draw(100))
        history = self.app._aircraft_history
        trails = history.trails(100)
        text = self.draw(104)
        self.assertIn("EST 6.0s |", text)
        self.assertEqual(self.app.state.aircraft_snapshot, original)
        self.assertEqual(history.latest_at, 100)
        self.assertEqual(history.trails(104), trails)
        self.assertEqual((history.frame(104).rows[0]["lat"], history.frame(104).rows[0]["lon"]),
                         (.025, -.02))
        with patch("hog.app.time.monotonic", return_value=104):
            self.app.handle_key("ENTER")
        self.assertIn("Position (lat, lon): 0.025000, -0.020000", self.app.overlay.lines)

    def test_explicit_replay_suppresses_motion_even_for_fresh_historical_frame(self):
        self.assertIn("EST 2.0s |", self.draw(100))
        self.draw(104)
        self.app._aircraft_replay_at = 101
        text = self.draw(104)
        frame = self.app._aircraft_history.frame(101)
        self.assertTrue(frame.available)
        self.assertEqual(frame.rows[0]["_position_age"], 3)
        self.assertIn("REPLAY", text)
        self.assertIn("VIPER01", text)
        self.assertNotIn("~VIPER01", text)
        self.assertNotIn("EST 3.0s |", text)
        self.assertEqual(estimate_hits(self.app.scr, self.app._aircraft_targets), [])
        self.app._aircraft_replay_at = None
        self.assertIn("EST 6.0s |", self.draw(104))

    def test_pause_disconnect_decoder_failure_and_stale_source_suppress_estimates(self):
        for field, value, at, status in (("paused", True, 101, "PAUSED"),
                                         ("connected", False, 101, "Connecting to receiver"),
                                         ("aircraft_error", "Decoder stopped", 101, "Decoder stopped"),
                                         ("connected", True, 106, "STALE")):
            with self.subTest(status=status):
                self.assertIn("~VIPER01", self.draw(100))
                with patch.object(self.app.state, field, value):
                    text = self.draw(at)
                self.assertIn(status, text)
                self.assertIn("VIPER01", text)
                self.assertNotIn("~VIPER01", text)
                self.assertEqual(estimate_hits(self.app.scr, self.app._aircraft_targets), [])


if __name__ == "__main__":
    unittest.main()
