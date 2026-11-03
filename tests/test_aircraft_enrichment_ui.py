# SPDX-License-Identifier: GPL-3.0-or-later
"""Alerts, altitude colours, session statistics and the sighting log inside the UI."""
import os
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from hog import aircraft_map, aircraft_view, theme
from hog.aircraft import Snapshot
from hog.aircraft_log import SightingLog
from hog.app import App
from hog.engine import configure_start
from hog.navigation import feature_groups
from hog.radios import AIOV2_PROFILE


class AircraftEnrichmentUITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 30))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "ADSB")
        self.app.state.connected = True
        self.app.state.aircraft_status = "Receiving 1090 MHz - readsb"
        self.app._running = True
        self.app.gps_endpoint = None
        self.app.state.aircraft_receiver = (50.0, 20.0)
        self.app._aircraft_audio = Mock()
        self.now = 100.0
        self.rows = [
            {"hex": "ABC123", "flight": "SAMPLE1", "seen": 0.5, "alt_baro": 33000, "gs": 412.8, "track": 270,
             "baro_rate": 1200, "squawk": "7700", "lat": 50.6, "lon": 20.9, "seen_pos": 1},
            {"hex": "DEF456", "flight": "LOWONE", "seen": 1.0, "alt_baro": 3000, "gs": 120, "track": 90,
             "baro_rate": -800, "lat": 50.1, "lon": 20.2, "seen_pos": 1, "spi": True},
            {"hex": "0A0A0A", "seen": 2.0, "alt_baro": "ground", "lat": 50.05, "lon": 20.0, "seen_pos": 1},
            {"hex": "B0B0B0", "flight": "HIGHFLY", "seen": 2.0, "alt_baro": 41000, "gs": 480, "track": 180,
             "lat": 49.2, "lon": 19.5, "seen_pos": 1},
        ]
        self.snapshot(self.rows)

    def snapshot(self, rows, session=1.0):
        self.app.state.aircraft_snapshot = Snapshot(
            tuple(dict(row) for row in rows), 500, self.now, self.now, 1000 + self.now, session)

    def press(self, *keys):
        with patch("hog.app.time.monotonic", return_value=self.now):
            for key in keys:
                self.app.handle_key(key)
        self.app.engine._drain_cmds()

    def draw(self):
        with patch("hog.app.time.monotonic", return_value=self.now):
            self.app.draw()
        return self.app.scr.dump_text()

    def colours(self, text):
        for y, line in enumerate(self.app.scr.dump_text().splitlines()):
            x = line.find(text)
            if x >= 0:
                return self.app.scr.cells[y][x][1]
        raise AssertionError("%r is not on screen" % text)

    def test_emergency_and_ident_are_highlighted_logged_and_announced_once(self):
        self.app._aircraft_map_mode = False
        screen = self.draw()
        self.assertIn("EMERGENCY ABC123", screen)
        self.assertEqual(self.app.toast, "EMERGENCY ABC123: squawk 7700 (emergency) | IDENT DEF456")
        self.app.toast = ""
        self.draw()
        self.assertEqual(self.colours("EMERGENCY ABC123"), theme.ALERT)
        self.assertEqual(self.colours("DEF456  LOWONE"), theme.PINK)
        self.assertEqual(self.colours("B0B0B0  HIGHFLY"), theme.TEXT)
        self.assertEqual(self.app.toast, "")
        log = list(self.app.state.log)
        self.assertTrue(any(line.endswith("aircraft ABC123 EMERGENCY: squawk 7700 (emergency)") for line in log))
        self.assertTrue(any(line.endswith("aircraft DEF456 IDENT") for line in log))
        self.app.toast = ""
        self.now += 1
        self.snapshot(self.rows)
        self.draw()
        self.assertEqual(len(self.app.state.log), len(log))
        self.assertEqual(self.app.toast, "")
        self.press("DOWN")
        self.draw()
        self.assertEqual(self.colours("ABC123  SAMPLE1"), theme.SELECT_FG)
        self.rows[0]["squawk"] = "1000"
        self.now += 1
        self.snapshot(self.rows)
        screen = self.draw()
        self.assertNotIn("EMERGENCY", screen)
        self.assertIn("IDENT DEF456", screen)
        self.assertEqual(self.colours("IDENT DEF456"), theme.PINK)
        self.app.state.paused = True
        self.now += 1
        screen = self.draw()
        self.assertNotIn("EMERGENCY", screen)
        self.assertEqual(self.colours("DEF456  LOWONE"), theme.DIM)

    def test_map_marks_emergency_captions_and_keeps_alert_colours_above_altitude_bands(self):
        self.app._aircraft_altitude_colours = True
        screen = self.draw()
        self.assertIn("!~SAMPLE1", screen)
        self.assertIn("33000ft↑ 413kt 270T", screen)
        self.assertIn("3000ft↓ 120kt 090T", screen)
        self.assertIn("ALT ▆GND ▆<5k", screen)
        self.assertEqual(self.colours("!~SAMPLE1"), theme.ALERT)
        self.assertEqual(self.colours("~LOWONE"), theme.PINK)
        self.assertEqual(self.colours("~HIGHFLY"), theme.MAGENTA)
        self.assertEqual(self.colours(" HIGHFLY  B0B0B0"), theme.MAGENTA)
        self.assertEqual(self.colours(" SAMPLE1  ABC123"), theme.ALERT)
        self.assertEqual(self.colours("▆<5k"), theme.ORANGE)
        self.press("A")
        self.assertIn("off", self.app.toast)
        screen = self.draw()
        self.assertNotIn("▆GND", screen)
        self.assertEqual(self.colours("~HIGHFLY"), theme.LIME)
        self.assertEqual(self.colours("!~SAMPLE1"), theme.ALERT)

    def test_statistics_panel_opens_refreshes_resets_and_lists_the_log(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "log.jsonl")
            self.app.aircraft_log = SightingLog(path).open()
            self.draw()
            self.press("S")
            self.assertEqual(self.app.overlay_kind, "aircraft_stats")
            screen = self.draw()
            for expected in ("AIRCRAFT SESSION", "Aircraft 4 (4 with a position)", "Messages 500",
                             "Farthest report: 51.8 NM at 202 deg true, B0B0B0, 41000 ft", "x reset"):
                self.assertIn(expected, screen)
            body = "\n".join(line if isinstance(line, str) else line[0] for line in self.app.overlay.lines)
            for expected in ("40k+", "180-209", "ALERTS", "ABC123 squawk 7700 (emergency)",
                             "SIGHTING LOG", "0 written, 4 open"):
                self.assertIn(expected, body)
            self.assertTrue(all(len(line if isinstance(line, str) else line[0]) <= self.app.overlay.width - 4
                                for line in self.app.overlay.lines))
            self.now += 5
            self.snapshot(self.rows[1:])
            self.draw()
            body = "\n".join(line if isinstance(line, str) else line[0] for line in self.app.overlay.lines)
            self.assertIn("1 written, 3 open", body)
            self.assertEqual(self.app.aircraft_log.written, 1)
            self.press("x")
            self.assertEqual(self.app.toast, "Aircraft statistics reset")
            self.now += 1
            screen = self.draw()
            self.assertIn("Aircraft 3 (3 with a position)", screen)
            body = "\n".join(line if isinstance(line, str) else line[0] for line in self.app.overlay.lines)
            self.assertNotIn("ALERTS", body)
            self.press("ESC")
            self.assertIsNone(self.app.overlay)
            self.app.aircraft_log.close()
            self.assertEqual(self.app.aircraft_log.written, 4)

    def test_statistics_panel_fits_a_small_terminal(self):
        self.app.scr.resize((40, 12))
        self.draw()
        self.press("S")
        screen = self.draw()
        self.assertIn("AIRCRAFT SESSION", screen)
        self.assertTrue(all(len(line if isinstance(line, str) else line[0]) <= self.app.overlay.width - 4
                            for line in self.app.overlay.lines))
        self.press("PGDN", "END", "ESC")
        self.assertIsNone(self.app.overlay)

    def test_replay_and_filters_do_not_feed_statistics_or_the_log(self):
        self.app._aircraft_filter = "ground"
        self.app._aircraft_sort = "altitude"
        with tempfile.TemporaryDirectory() as directory:
            self.app.aircraft_log = SightingLog(os.path.join(directory, "log.jsonl")).open()
            self.draw()
            self.assertEqual(self.app._aircraft_stats.aircraft, 4)
            self.assertEqual(self.app.aircraft_log.pending, 4)
            self.now += 2
            self.snapshot(self.rows[:1])
            self.draw()
            self.press("[")
            self.now += 1
            self.snapshot(self.rows[:1] + [{"hex": "NEW001", "seen": 0, "alt_baro": 10000}])
            screen = self.draw()
            self.assertIn("REPLAY", screen)
            self.assertEqual(self.app._aircraft_stats.aircraft, 5)
            self.assertEqual(self.app.aircraft_log.pending, 2)
            self.assertEqual(self.app.aircraft_log.written, 3)
            self.assertEqual(self.app._aircraft_stats.peak_concurrent, 4)
            self.app.aircraft_log.close()

    def test_reception_gaps_keep_statistics_and_sightings_open(self):
        with tempfile.TemporaryDirectory() as directory:
            self.app.aircraft_log = SightingLog(os.path.join(directory, "log.jsonl")).open()
            self.draw()
            self.app.state.paused = True
            self.now += 3
            self.snapshot([])
            self.draw()
            self.assertEqual(self.app.aircraft_log.written, 0)
            # The interval after the last live frame counted as reception.
            self.assertEqual((self.app._aircraft_stats.available_s, self.app._aircraft_stats.gap_s), (3.0, 0.0))
            self.app.state.paused = False
            self.now += 1
            self.snapshot(self.rows)
            self.draw()
            self.assertEqual((self.app._aircraft_stats.available_s, self.app._aircraft_stats.gap_s), (3.0, 1.0))
            self.assertEqual(self.app._aircraft_stats.aircraft, 4)
            self.assertEqual(self.app.aircraft_log.pending, 4)
            self.assertEqual(len(self.app._aircraft_alerts._active), 2)
            self.assertEqual(sum("EMERGENCY" in line for line in self.app.state.log), 1)
            self.app.aircraft_log.close()

    def test_other_modes_count_as_reception_gaps(self):
        self.draw()
        self.app.state.mode = "LIVE"
        self.draw()
        self.now += 10
        self.draw()
        self.assertEqual((self.app._aircraft_stats.available_s, self.app._aircraft_stats.gap_s), (0.0, 10.0))
        self.app.state.mode = "ADSB"
        self.now += 5
        self.snapshot(self.rows)
        self.draw()
        self.assertEqual((self.app._aircraft_stats.available_s, self.app._aircraft_stats.gap_s), (0.0, 15.0))
        self.assertEqual(sum("EMERGENCY" in line for line in self.app.state.log), 1)

    def test_decoder_restart_neither_duplicates_sightings_nor_repeats_alerts(self):
        with tempfile.TemporaryDirectory() as directory:
            self.app.aircraft_log = SightingLog(os.path.join(directory, "log.jsonl")).open()
            self.draw()
            self.app.state.aircraft_snapshot = None
            self.now += 1
            self.draw()
            self.now += 1
            self.snapshot(self.rows[:2], session=2.0)
            self.draw()
            self.now += 1
            self.snapshot(self.rows, session=2.0)
            self.draw()
            self.assertEqual((self.app.aircraft_log.written, self.app.aircraft_log.pending), (0, 4))
            self.assertEqual(sum("EMERGENCY" in line for line in self.app.state.log), 1)
            self.assertEqual(sum("IDENT" in line for line in self.app.state.log), 1)
            self.assertEqual(self.app._aircraft_stats.decoder_restarts, 1)
            self.assertEqual(self.app._aircraft_stats.aircraft, 4)
            self.app.aircraft_log.close()

    def test_message_rate_keeps_measuring_through_replay(self):
        self.app._aircraft_map_mode = False
        self.draw()
        self.now += 2
        self.app.state.aircraft_snapshot = replace(self.app.state.aircraft_snapshot, messages=560,
                                                   updated_at=self.now, received_at=self.now, source_time=1000 + self.now)
        self.assertIn("30.0 msg/s", self.draw())
        self.press("[")
        self.assertIn("-- msg/s", self.draw())
        self.now += 2
        self.app.state.aircraft_snapshot = replace(self.app.state.aircraft_snapshot, messages=620,
                                                   updated_at=self.now, received_at=self.now, source_time=1000 + self.now)
        self.draw()
        self.assertEqual(self.app._aircraft_stats.peak_rate, 30.0)
        self.press("\\")
        self.assertIn("30.0 msg/s", self.draw())

    def test_small_terminal_still_feeds_the_trackers(self):
        self.app.scr.resize((30, 8))
        self.draw()
        self.assertEqual(self.app._aircraft_stats.aircraft, 4)
        self.assertTrue(any("EMERGENCY" in line for line in self.app.state.log))

    def test_trackers_and_the_statistics_panel_follow_decoder_documents_not_frames(self):
        with patch.object(self.app._aircraft_alerts, "update", wraps=self.app._aircraft_alerts.update) as update:
            self.draw()
            self.press("S")
            lines = self.app.overlay.lines
            self.draw()
            self.draw()
            self.assertEqual(update.call_count, 1)
            self.assertIs(self.app.overlay.lines, lines)
            self.now += 0.5
            self.snapshot(self.rows)
            self.draw()
            self.assertEqual(update.call_count, 2)
            self.assertIsNot(self.app.overlay.lines, lines)
            # Unavailable telemetry reaches the trackers every frame so they suspend.
            self.app.state.paused = True
            self.draw()
            self.draw()
            self.assertEqual(update.call_count, 4)
            self.assertFalse(update.call_args.kwargs["available"])
            self.app.state.paused = False
            self.draw()
            self.assertEqual(update.call_count, 5)
        # A reset re-feeds the current document instead of waiting for the next.
        self.assertEqual(self.app._aircraft_stats.aircraft, 4)
        self.press("x")
        self.assertEqual(self.app._aircraft_stats.aircraft, 0)
        self.draw()
        self.assertEqual(self.app._aircraft_stats.aircraft, 4)

    def test_coverage_outline_follows_session_data_and_the_toggle(self):
        self.app._aircraft_map_mode = True
        with patch("hog.app.aircraft_map.draw", wraps=aircraft_map.draw) as draw:
            self.draw()
            self.assertIsNone(draw.call_args.kwargs["coverage"])
            self.press("o")
            self.assertEqual(self.app.toast, "Coverage outline on")
            self.draw()
            coverage = draw.call_args.kwargs["coverage"]
            self.assertEqual(len(coverage), 4)
            self.assertTrue(all(0 <= bearing < 360 and distance >= 0 and aircraft_view.valid_position(lat, lon)
                                for bearing, distance, lat, lon in coverage))
            self.app._aircraft_map_mode = False
            self.press("o")
            self.assertEqual(self.app.toast, "Coverage outline off; m shows the map")

    def test_feature_menu_and_key_bar_expose_the_new_controls(self):
        for map_mode in (False, True):
            self.app._aircraft_map_mode = map_mode
            self.app._aircraft_altitude_colours = map_mode
            self.app._aircraft_coverage = map_mode
            groups = dict(self.app._feature_groups())
            actions = {action.key: action for action in groups["Aircraft"]}
            self.assertEqual(actions["S"].label, "Session statistics")
            self.assertEqual(actions["A"].label, "Plain aircraft colours" if map_mode else "Colour by altitude")
            self.assertEqual(actions["A"].active, map_mode)
            self.assertEqual("o" in actions, map_mode)
            if map_mode:
                self.assertEqual(actions["o"].label, "Hide coverage outline")
                self.assertTrue(actions["o"].active)
        self.draw()
        self.assertIn("S stats", self.app.scr.dump_text())
        self.assertIn("A colours", self.app.scr.dump_text())
        self.press("/")
        self.press("S")
        self.assertEqual(self.app.overlay_kind, "aircraft_stats")
        self.press("ESC")
        self.press("/")
        self.press("A")
        self.assertFalse(self.app._aircraft_altitude_colours)
        self.assertEqual(feature_groups(self.app.state, map_mode=False, coverage=True)[2][1][-1].key, "\\")

    def test_run_closes_the_sighting_log(self):
        self.app.engine = Mock()
        self.app.draw = Mock(side_effect=RuntimeError("draw failed"))
        self.app.aircraft_log = Mock()
        with patch("hog.app.aircraft_map_data.preload"), patch("hog.app.time.sleep"):
            with self.assertRaisesRegex(RuntimeError, "draw failed"):
                self.app.run(frames=1)
        self.app.aircraft_log.close.assert_called_once_with()

    def test_telemetry_panel_shows_look_direction_for_the_selected_aircraft(self):
        self.app._aircraft_map_mode = False
        self.draw()
        self.press("DOWN", "ENTER")
        self.draw()
        text = "\n".join(self.app.overlay.lines)
        self.assertIn("Squawk: 7700 (emergency)", text)
        self.assertIn("Look direction (derived): 43 deg true", text)
        self.assertIn("above horizon", text)
        self.assertIn("Slant range (derived):", text)
        self.assertIn("AIRCRAFT ABC123 | LIVE", self.app.scr.dump_text())
        self.press("ESC")


if __name__ == "__main__":
    unittest.main()
