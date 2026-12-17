# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft selection, received telemetry and age handling without a radio."""
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

from hog import aircraft_view, actions, helptext
from tests.help_assertions import logical_text, rendered_segments
from hog.aircraft import Snapshot
from hog.app import App
from hog.helptext import reference_lines as help_lines
from hog.engine import State, configure_start
from hog.radios import AIOV2_PROFILE


class AircraftUITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "LIVE")

    def press(self, *keys):
        for key in keys:
            self.app.handle_key(key)
        self.app.engine._drain_cmds()

    def aircraft(self, rows=None):
        self.press("7")
        self.app.state.connected = True
        self.app.state.aircraft_status = "Receiving 1090 MHz - readsb"
        self.app.state.aircraft_snapshot = Snapshot(
            tuple(rows or [{"hex": "ABC123", "flight": "SAMPLE1", "seen": 0.5,
                           "alt_baro": 33000, "alt_geom": 33500, "gs": 412.8,
                           "track": 270, "baro_rate": 0, "squawk": "1200",
                           "lat": 50.123, "lon": 20.42, "seen_pos": 1,
                           "messages": 123, "rssi": -25.1, "type": "adsb_icao"}]),
            123, time.monotonic())

    def test_entry_fixed_capture_and_exit(self):
        self.app.state.rate = 2
        self.press("7")
        self.assertEqual((self.app.state.mode, self.app.state.centre_mhz), ("ADSB", 1090))
        self.press("f", "LEFT", "RIGHT", "r", "b", "n", "v", "t")
        self.assertIsNone(self.app.tune_entry)
        self.assertEqual((self.app.state.centre_mhz, self.app.state.rate), (1090, 2))
        self.app.open_overlay("capture")
        self.assertEqual(self.app._capture_settings, (1090, 0))
        self.press("ESC", "3")
        self.assertEqual((self.app.state.mode, self.app.state.rate), ("LIVE", 2))

    def test_c5_key_seven_does_not_start_receiver_mode(self):
        self.app.state = State()
        self.app.handle_key("7")
        self.assertTrue(self.app.engine.cmds.empty())
        self.assertIn("AIO v2", self.app.toast)

    def test_buffered_live_exit_keeps_engine_owned_tuning_and_rate_controls(self):
        self.press("7")
        self.app.state.rate = 2
        self.press("3", "RIGHT", "RIGHT", "LEFT", "r")
        self.assertEqual(self.app.state.mode, "LIVE")
        self.assertEqual(self.app.state.centre_mhz, 1090.01)
        self.assertEqual(self.app.state.rate, 0)

    def test_wide_view_has_telemetry_and_no_spectrum(self):
        self.aircraft()
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("7 Aircraft", "ADS-B 1090 MHz", "ABC123", "SAMPLE1", "33000", "412.8",
                         "50.12300", "20.42000", "ALT ft", "AGE s", "2.4 MS/s readsb"):
            self.assertIn(expected, text)
        self.assertNotIn("waiting for a spectrum", text)
        self.assertIsNone(self.app._plot)
        self.assertIsNone(self.app._visible_meas_key)

    def test_selection_survives_new_rows_and_detail_refreshes_same_address(self):
        self.aircraft([{"hex": "AAAAAA", "flight": "FIRST", "seen": 0},
                       {"hex": "CCCCCC", "flight": "THIRD", "seen": 0}])
        self.app.draw()
        self.press("DOWN")
        self.assertEqual(self.app._aircraft_selected, "CCCCCC")
        snapshot = self.app.state.aircraft_snapshot
        self.app.state.aircraft_snapshot = replace(snapshot, aircraft=snapshot.aircraft + (
            {"hex": "BBBBBB", "flight": "SECOND", "seen": 0},))
        self.app.draw()
        self.assertEqual(self.app._aircraft_selected, "CCCCCC")
        self.press("ENTER")
        self.assertEqual(self.app.overlay_kind, "aircraft")
        self.assertIn("Callsign: THIRD", self.app.overlay.lines)
        self.app.state.aircraft_snapshot = replace(snapshot, aircraft=(
            {"hex": "CCCCCC", "flight": "UPDATED", "seen": 0, "alt_baro": 12000},))
        self.app.draw()
        self.assertIn("Callsign: UPDATED", self.app.overlay.lines)
        self.assertIn("Barometric altitude: 12000 ft", self.app.overlay.lines)
        self.assertEqual(self.app.state.mode, "ADSB")

    def test_compact_view_navigation_scroll_and_detail_wrapping(self):
        self.aircraft([{"hex": "%06X" % n, "seen": 0, "flight": "AC%02d" % n}
                       for n in range(10)])
        self.app.scr.resize((40, 12))
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("ADS-B 1090 MHz", "ICAO", "AGE s", "000000", "Enter info", "3 live"):
            self.assertIn(expected, text)
        self.press("END")
        self.app.draw()
        self.assertIn("000009", self.app.scr.dump_text())
        self.assertIn("10/10", self.app.scr.dump_text())
        self.press("HOME", "PGDN")
        self.assertEqual(self.app._aircraft_selected, "000003")
        self.press("ENTER")
        self.app.draw()
        self.assertTrue(all(len(line) <= 32 for line in self.app.overlay.lines))
        for hint in ("Left/Right browse", "Esc close", "↑↓"):
            self.assertIn(hint, self.app.scr.dump_text())
        self.press("PGDN")
        self.assertGreater(self.app.overlay.scroll, 0)
        self.press("ESC", "ESC")
        self.assertEqual(self.app.state.mode, "LIVE")

    def test_table_selection_marker_follows_scrolling_and_clears_with_empty_results(self):
        self.aircraft([{"hex": "%06X" % n, "seen": 0, "flight": "AC%02d" % n}
                       for n in range(20)])
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                for key in ("END", "HOME", "DOWN"):
                    self.press(key)
                    self.app.draw()
                    left, top, width, addresses = self.app._aircraft_table
                    marked = [row for row in range(top, top + len(addresses))
                              if self.app.scr.cells[row][left - 1][0] == ">"]
                    self.assertEqual(marked, [top + addresses.index(self.app._aircraft_selected)])
                    content = "".join(cell[0] for cell in self.app.scr.cells[marked[0]][left:left + width])
                    self.assertTrue(content.startswith(self.app._aircraft_selected))
        self.app.state.aircraft_snapshot = replace(self.app.state.aircraft_snapshot, aircraft=())
        self.app.draw()
        self.assertFalse(any(row[1][0] == ">" for row in self.app.scr.cells))

    def test_paused_or_stale_emergency_note_is_not_an_alert_colour(self):
        from hog import theme
        self.aircraft([{"hex": "ABC123", "flight": "SAMPLE1", "seen": 0.5, "alt_baro": 33000,
                        "squawk": "7700", "lat": 50.6, "lon": 20.9, "seen_pos": 1}])
        snapshot = self.app.state.aircraft_snapshot
        self.app.state.aircraft_snapshot = replace(snapshot, updated_at=100.0, source_time=100.0)

        def note_colour():
            self.app.draw()
            for y, line in enumerate(self.app.scr.dump_text().splitlines()):
                x = line.find("EMERGENCY ABC123")
                if x >= 0:
                    return self.app.scr.cells[y][x][1]
            self.fail("emergency note was not drawn")

        with patch("hog.app.time.monotonic", return_value=100.5):
            self.assertEqual(note_colour(), theme.ALERT)
            self.app.state.paused = True
            self.assertEqual(note_colour(), theme.DIM)
        self.app.state.paused = False
        with patch("hog.app.time.monotonic", return_value=120.0):
            self.assertEqual(note_colour(), theme.DIM)

    def test_ages_expire_position_and_aircraft_even_while_paused(self):
        self.aircraft()
        snapshot = self.app.state.aircraft_snapshot
        self.app.state.aircraft_snapshot = replace(snapshot, updated_at=100)
        with patch("hog.aircraft_view.time.monotonic", return_value=160):
            self.app.state.paused = True
            self.app.draw()
            self.assertIn("0 aircraft", self.app.scr.dump_text())
            self.assertIn("PAUSED - telemetry continues aging", self.app.scr.dump_text())
        row = {"hex": "ABC123", "seen": 0, "seen_pos": 59, "lat": 50, "lon": 20}
        snapshot = Snapshot((row,), 1, 100)
        fresh = aircraft_view.rows(snapshot, 102)
        self.assertEqual(len(fresh), 1)
        self.assertNotIn("lat", fresh[0])
        self.assertEqual(row["lat"], 50)
        text = "\n".join(aircraft_view.detail_lines(fresh[0], 80))
        self.assertIn("Position (lat, lon): --", text)
        self.assertIn("61.0 s (expired)", text)

    def test_detail_handles_zero_missing_optional_and_ground_values(self):
        row = {"hex": "ABC123", "_age": 0, "flight": "TEST", "alt_baro": "ground",
               "gs": 0, "track": 0, "_position_age": 0, "lat": 0, "lon": 0,
               "squawk": "0000", "baro_rate": 0, "rssi": 0, "alert": False,
               "spi": True, "nav_modes": ("autopilot", "lnav"), "nav_qnh": 1013.2,
               "nav_altitude_mcp": 35000, "mach": .78}
        text = "\n".join(aircraft_view.detail_lines(row, 80))
        for expected in ("Barometric altitude: ground", "Geometric altitude: --", "Ground speed: 0.0 kt",
                         "Position (lat, lon): 0.000000, 0.000000", "Squawk: 0000", "Alert flag: no",
                         "IDENT flag: yes", "Navigation modes: autopilot, lnav", "Selected QNH: 1013.2 hPa",
                         "Selected MCP altitude: 35000 ft", "Mach: 0.780"):
            self.assertIn(expected, text)

    def test_mouse_wheel_selects_aircraft_without_tuning(self):
        self.aircraft([{"hex": "AAAAAA", "seen": 0}, {"hex": "BBBBBB", "seen": 0}])
        self.app.draw()
        self.app._handle_mouse(65, 10, 6, True)
        self.assertEqual(self.app._aircraft_selected, "BBBBBB")
        self.app._handle_mouse(0, 10, 6, True)
        self.assertIsNone(self.app._pointer_mhz)
        self.assertTrue(self.app.engine.cmds.empty())

    def test_click_selects_the_displayed_row_after_scrolling(self):
        self.aircraft([{"hex": "%06X" % n, "seen": 0} for n in range(10)])
        self.app.scr.resize((40, 12))
        self.press("END")
        self.app.draw()
        left, top, width, addresses = self.app._aircraft_table
        self.assertEqual(addresses, ("000007", "000008", "000009"))
        # A decoder update must not change the meaning of the row just drawn.
        snapshot = self.app.state.aircraft_snapshot
        self.app.state.aircraft_snapshot = replace(snapshot, aircraft=snapshot.aircraft[1:])
        self.app._handle_mouse(0, left + width, top + 1, True)
        self.assertEqual(self.app._aircraft_selected, "000007")
        self.app._handle_mouse(0, left, top + 2, True)  # Outside the table.
        self.app._handle_mouse(0, left + 1, top, True)  # Header.
        self.assertEqual(self.app._aircraft_selected, "000007")
        self.assertTrue(self.app.engine.cmds.empty())
        self.press("ENTER")
        self.assertIn("Address: 000007", self.app.overlay.lines)

    def test_detail_browsing_follows_sort_and_filter_and_keeps_scroll_at_edges(self):
        self.app.scr.resize((80, 16))
        self.aircraft([{"hex": "AAAAAA", "seen": 4, "alt_baro": 1000},
                       {"hex": "BBBBBB", "seen": 0, "alt_baro": 2000},
                       {"hex": "CCCCCC", "seen": 1, "alt_baro": "ground"}])
        self.press("s", "f", "f", "HOME", "ENTER")
        self.assertEqual(self.app._aircraft_detail, "BBBBBB")
        self.press("PGDN")
        self.app.draw()
        scroll = self.app.overlay.scroll
        self.assertGreater(scroll, 0)
        self.press("LEFT")
        self.app.draw()
        self.assertEqual(self.app.overlay.scroll, scroll)
        self.assertEqual(self.app._aircraft_detail, "BBBBBB")
        self.press("RIGHT")
        self.assertEqual(self.app._aircraft_detail, "AAAAAA")
        self.assertEqual(self.app._aircraft_selected, "AAAAAA")
        self.assertEqual(self.app.overlay.scroll, 0)
        self.assertIn("Address: AAAAAA", self.app.overlay.lines)
        self.assertIn("AAAAAA", self.app.overlay.title)
        self.press("RIGHT", "ESC")
        self.assertEqual(self.app._aircraft_selected, "AAAAAA")
        self.assertEqual(self.app.state.mode, "ADSB")
        self.assertEqual(self.app.state.centre_mhz, 1090)

    def test_detail_browsing_recovers_when_pinned_aircraft_leaves_filter(self):
        self.aircraft([{"hex": "AAAAAA", "seen": 0, "alt_baro": 1000},
                       {"hex": "BBBBBB", "seen": 0, "alt_baro": 2000}])
        self.press("f", "f", "ENTER")
        snapshot = self.app.state.aircraft_snapshot
        self.app.state.aircraft_snapshot = replace(snapshot, aircraft=(
            {"hex": "AAAAAA", "seen": 0, "alt_baro": "ground"}, snapshot.aircraft[1]))
        self.app.draw()
        self.assertIn("Barometric altitude: ground", self.app.overlay.lines)
        self.press("RIGHT")
        self.assertEqual(self.app._aircraft_detail, "BBBBBB")
        self.app.state.aircraft_snapshot = replace(snapshot, aircraft=())
        self.press("LEFT", "RIGHT")
        self.app.draw()
        self.assertEqual(self.app._aircraft_detail, "BBBBBB")
        self.assertIn("No recent messages for this aircraft.", self.app.overlay.lines)

    def test_aircraft_help_is_contextual_and_reflows_after_resize(self):
        self.press("7", "?")
        self.app.draw()
        self.assertEqual(self.app.overlay.title, "AIRCRAFT HELP")
        for size in ((124, 27), (40, 12), (60, 16)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.app.draw()
                text = logical_text(self.app.overlay.lines)
                for expected in ("s: Sort aircraft", "f: Filter aircraft", "L: Listen to airband",
                                 "7: Aircraft / ADS-B", "--receiver-lat/--receiver-lon"):
                    self.assertIn(expected, text)
                self.assertIn("retries a stopped decoder", text)
                self.assertNotIn("dB floor", text)
                self.assertNotIn("Type a frequency", text)
                detail_context = replace(actions.snapshot(self.app), owner="aircraft")
                self.assertIn("Left / Right: Previous / next aircraft",
                              helptext.plain(helptext.context_lines(detail_context)))
                self.assertEqual(text.split(),
                                 helptext.plain(helptext.context_lines(actions.snapshot(self.app))).split())
                for index, line in enumerate(self.app.overlay.lines):
                    self.app.overlay.scroll = index
                    self.app.draw()
                    for segment in rendered_segments(line):
                        self.assertIn(segment, self.app.scr.dump_text())
                self.press("END")
                self.app.draw()
                self.assertIn("chart.", self.app.scr.dump_text())
                self.press("HOME")
        self.press("ESC", "3", "?")
        self.app.draw()
        self.assertIn("SPECTRUMHOG", self.app.overlay.title)
        text = logical_text(self.app.overlay.lines)
        self.assertIn("LIVE CONTROLS", text)
        self.assertIn("f: Enter frequency", text)

    def test_replayed_telemetry_is_marked_in_detail_title(self):
        self.aircraft()
        now = time.monotonic()
        self.app.state.aircraft_snapshot = replace(self.app.state.aircraft_snapshot,
                                                   updated_at=now, received_at=now, source_time=time.time())
        self.app.draw()
        self.app._aircraft_replay_at = self.app._aircraft_history.oldest_at
        self.press("ENTER")
        self.app.draw()
        self.assertIn("REPLAY", self.app.overlay.title)
        self.assertIn("Callsign: SAMPLE1", self.app.overlay.lines)
        self.press("ESC", "\\", "ENTER")
        self.assertNotIn("REPLAY", self.app.overlay.title)

    def test_detail_title_reports_current_reception_state(self):
        self.aircraft()
        s = self.app.state
        s.aircraft_snapshot = replace(s.aircraft_snapshot, updated_at=100,
                                     received_at=100, source_time=1000)
        with patch("hog.app.time.monotonic", return_value=100):
            self.press("ENTER")
            self.assertIn(" | LIVE", self.app.overlay.title)
            for field, value, label in (("paused", True, "PAUSED"),
                                         ("connected", False, "OFFLINE"),
                                         ("aircraft_listen", True, "LISTENING"),
                                         ("aircraft_error", "readsb stopped", "DECODER ERROR")):
                with self.subTest(label=label):
                    old = getattr(s, field)
                    setattr(s, field, value)
                    self.app.draw()
                    self.assertIn(" | " + label, self.app.overlay.title)
                    self.assertIn("Callsign: SAMPLE1", self.app.overlay.lines)
                    setattr(s, field, old)
        with patch("hog.app.time.monotonic", return_value=106):
            self.app.draw()
            self.assertIn(" | STALE", self.app.overlay.title)
        s.aircraft_snapshot = None
        self.app.draw()
        self.assertIn(" | WAITING", self.app.overlay.title)

    def test_detail_rewind_and_live_keep_the_pinned_aircraft_and_scroll(self):
        self.aircraft()
        s = self.app.state
        for at, flight in ((100, "EARLIER"), (110, "LATER")):
            s.aircraft_snapshot = Snapshot(
                ({"hex": "ABC123", "flight": flight, "seen": 0},),
                int(at), at, at, at + 1000, 90)
            with patch("hog.app.time.monotonic", return_value=at):
                self.app.draw()
        with patch("hog.app.time.monotonic", return_value=110):
            self.press("ENTER", "DOWN")
            panel = self.app.overlay
            scroll = panel.scroll
            self.press("[")
            self.assertEqual(self.app._aircraft_replay_at, 100)
            self.assertIs(self.app.overlay, panel)
            self.assertEqual(self.app._aircraft_detail, "ABC123")
            self.assertEqual(panel.scroll, scroll)
            self.assertIn("Callsign: EARLIER", panel.lines)
            self.assertIn("Replay -00:10 | recorded telemetry", panel.lines)
            self.assertFalse(s.paused)
            self.press("}")
            self.assertIsNone(self.app._aircraft_replay_at)
            self.assertIn("Callsign: LATER", panel.lines)
            self.press("{", "\\")
            self.assertIsNone(self.app._aircraft_replay_at)
            self.assertNotIn("REPLAY", panel.title)

    def test_detail_pause_and_replay_gap_do_not_present_cached_fields_as_reception(self):
        self.aircraft()
        s = self.app.state
        s.aircraft_snapshot = replace(s.aircraft_snapshot, updated_at=100,
                                     received_at=100, source_time=1000)
        original = s.aircraft_snapshot
        with patch("hog.app.time.monotonic", return_value=100):
            self.app.draw()
            self.press("ENTER", "SPACE")
            self.app.draw()
            self.assertTrue(s.paused)
            self.assertIn("PAUSED", self.app.overlay.title)
        with patch("hog.app.time.monotonic", return_value=102):
            self.app.draw()
            self.app._aircraft_replay_at = 101
            for size in ((124, 27), (40, 12)):
                with self.subTest(size=size):
                    self.app.scr.resize(size)
                    self.app.draw()
                    panel = self.app.overlay
                    self.assertIn("REPLAY", panel.title)
                    self.assertIn("reception gap; cached telemetry", " ".join(panel.lines))
                    self.assertIn("Callsign: SAMPLE1", panel.lines)
                    self.assertTrue(all(len(line) <= panel.width - 4 for line in panel.lines))
            self.press("SPACE", "\\")
            self.app.draw()
            self.assertFalse(s.paused)
            self.assertEqual(self.app.overlay_kind, "aircraft")
            self.assertIn("LAST HEARD", self.app.overlay.title)
            self.assertFalse(self.app._aircraft_history.frame(102).available)
            s.aircraft_snapshot = replace(original, updated_at=102, received_at=102,
                                          source_time=1002, decoder_started_at=102)
            self.app.draw()
            self.assertTrue(self.app._aircraft_history.frame(102).available)
            self.assertIn("LIVE", self.app.overlay.title)

    def test_undersized_terminal_preserves_airband_reception_gap(self):
        self.aircraft()
        s = self.app.state
        s.aircraft_snapshot = replace(s.aircraft_snapshot, updated_at=100,
                                     received_at=100, source_time=1000)
        with patch("hog.app.time.monotonic", return_value=100):
            self.app.draw()
        self.assertTrue(self.app._aircraft_history.frame(100).available)
        s.aircraft_listen = True
        with patch("hog.app.time.monotonic", return_value=101):
            self.app.draw()
        self.app.scr.resize((20, 6))
        with patch("hog.app.time.monotonic", return_value=102):
            self.app.draw()
        self.assertFalse(self.app._aircraft_history.frame(102).available)
        s.aircraft_listen = False
        s.aircraft_snapshot = replace(s.aircraft_snapshot, updated_at=103,
                                     received_at=103, source_time=1003)
        with patch("hog.app.time.monotonic", return_value=103):
            self.app.draw()
        self.assertTrue(self.app._aircraft_history.frame(103).available)

    def test_help_scopes_aircraft_to_aio_and_documents_controls(self):
        text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        for expected in ("7: Aircraft / ADS-B", "1090 MHz", "readsb", "Enter: Aircraft telemetry"):
            self.assertIn(expected, text)
        c5_reference = " ".join(line[0] if isinstance(line, tuple) else line for line in help_lines(124, False))
        self.assertNotIn("7: Aircraft / ADS-B", c5_reference)
        self.assertNotIn("Five-minute voice buffer", c5_reference)

    def test_empty_view_distinguishes_missing_failed_and_fresh_telemetry(self):
        self.press("7")
        self.app.scr.resize((40, 12))
        s = self.app.state
        now = time.monotonic()
        fresh = Snapshot((), 0, now, now, time.time())
        cases = [
            (True, "", None, "Waiting for aircraft telemetry."),
            (True, "", Snapshot(), "Waiting for aircraft telemetry."),
            (True, "readsb is not installed", None, "Aircraft telemetry unavailable."),
            (False, "", fresh, "Aircraft telemetry unavailable."),
            (True, "", replace(fresh, updated_at=now - 10), "Aircraft telemetry unavailable."),
            (True, "", fresh, "No aircraft heard in the last 60 s."),
        ]
        for connected, error, snapshot, expected in cases:
            with self.subTest(connected=connected, error=error, expected=expected):
                s.connected, s.error, s.aircraft_snapshot = connected, error, snapshot
                s.aircraft_error = error
                self.app.draw()
                text = self.app.scr.dump_text()
                self.assertIn(expected, text)
                if not expected.startswith("No aircraft"):
                    self.assertNotIn("No aircraft heard", text)

    def test_capture_error_does_not_hide_fresh_empty_aircraft_telemetry(self):
        self.press("7")
        s = self.app.state
        s.connected = True
        s.error = "cannot save capture: disk full"
        s.aircraft_status = "Receiving 1090 MHz - readsb"
        now = time.monotonic()
        s.aircraft_snapshot = Snapshot((), 12, now, now, time.time())
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("No aircraft heard in the last 60 s.", text)
        self.assertIn("cannot save capture: disk full", text)
        self.assertNotIn("Aircraft telemetry unavailable.", text)
        s.aircraft_error = "Aircraft decoder stopped"
        self.app.draw()
        self.assertIn("Aircraft telemetry unavailable.", self.app.scr.dump_text())

    def test_long_decoder_diagnostic_keeps_retry_visible_in_list_and_map(self):
        self.aircraft()
        self.app.gps_endpoint = None
        diagnostic = "Aircraft decoder stopped; readsb startup: " + "verbose diagnostic " * 30
        self.app.state.aircraft_error = diagnostic
        for width in (40, 80, 124):
            for map_mode in (False, True):
                with self.subTest(width=width, map_mode=map_mode):
                    self.app.scr.resize((width, 24))
                    self.app._aircraft_map_mode = map_mode
                    self.app.draw()
                    status = self.app.scr.dump_text().splitlines()[3]
                    self.assertIn("press 7 to retry", status)
                    self.assertIn("Aircraft decoder", status)
                    if width >= 80:
                        self.assertIn("readsb startup", status)
                    self.assertNotIn("GPS disabled", status)
                    self.assertEqual(self.app.state.aircraft_error, diagnostic)

    def test_expired_detail_wraps_at_compact_width(self):
        lines = aircraft_view.detail_lines(None, 32)
        self.assertTrue(all(len(line) <= 32 for line in lines))
        self.assertEqual(" ".join(lines),
                         "No recent messages for this aircraft.")

    def test_sort_preserves_selection_and_navigation_follows_display_order(self):
        self.aircraft([{"hex": "AAAAAA", "seen": 5}, {"hex": "BBBBBB", "seen": 0},
                       {"hex": "CCCCCC", "seen": 2}])
        self.app.draw()
        self.press("DOWN", "s")
        self.assertEqual(self.app._aircraft_sort, "recent")
        self.assertEqual(self.app._aircraft_selected, "BBBBBB")
        self.press("DOWN")
        self.assertEqual(self.app._aircraft_selected, "CCCCCC")
        self.press("s", "s")
        self.assertEqual(self.app._aircraft_sort, "signal")  # No receiver: skip range.
        self.assertEqual(self.app.state.centre_mhz, 1090)

    def test_filters_distinguish_no_matches_from_no_reception(self):
        self.aircraft([{"hex": "AAAAAA", "seen": 0, "alt_baro": 1000},
                       {"hex": "BBBBBB", "seen": 0, "alt_baro": "ground"},
                       {"hex": "CCCCCC", "seen": 0}])
        now = time.monotonic()
        self.app.state.aircraft_snapshot = replace(self.app.state.aircraft_snapshot,
                                                   received_at=now, source_time=time.time())
        self.press("f")
        self.app.draw()
        screen = self.app.scr.dump_text()
        self.assertIn("0/3 aircraft", screen)
        self.assertIn("No aircraft match this filter.", screen)
        self.assertNotIn("No aircraft heard", screen)
        self.press("f")
        self.assertEqual([row["hex"] for row in self.app._aircraft_rows()], ["AAAAAA"])
        self.press("f")
        self.assertEqual([row["hex"] for row in self.app._aircraft_rows()], ["BBBBBB"])
        self.press("f")
        self.assertEqual(len(self.app._aircraft_rows()), 3)

    def test_pinned_detail_survives_leaving_airborne_filter(self):
        self.aircraft([{"hex": "AAAAAA", "seen": 0, "alt_baro": 1000}])
        self.press("f", "f", "ENTER")
        self.app.state.aircraft_snapshot = replace(self.app.state.aircraft_snapshot, aircraft=(
            {"hex": "AAAAAA", "seen": 0, "alt_baro": "ground"},))
        self.app.draw()
        self.assertIn("Barometric altitude: ground", self.app.overlay.lines)
        self.assertNotIn("No recent messages for this aircraft.", self.app.overlay.lines)

    def test_receiver_location_enables_range_sort_and_detail_on_small_screens(self):
        self.app.state.aircraft_receiver = (0.0, 0.0)
        self.aircraft([{"hex": "AAAAAA", "seen": 0, "seen_pos": 0, "lat": 0, "lon": 2},
                       {"hex": "BBBBBB", "seen": 0, "seen_pos": 0, "lat": 0, "lon": 1}])
        self.press("s", "s", "s", "HOME")
        self.assertEqual(self.app._aircraft_sort, "range")
        self.assertEqual(self.app._aircraft_selected, "BBBBBB")
        for size in ((124, 27), (60, 16), (40, 12)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.app.draw()
                text = self.app.scr.dump_text()
                self.assertIn("BBBBBB", text)
                self.assertIn("AGE s", text)
                if size[0] >= 60:
                    self.assertIn("RNG NM", text)
                self.press("ENTER")
                self.app.draw()
                details = " ".join(self.app.overlay.lines)
                self.assertIn("60.0 NM", details)
                self.assertIn("90.0 deg", details)
                self.assertTrue(all(len(line) <= self.app.overlay.width - 4
                                    for line in self.app.overlay.lines))
                self.press("ESC")

    def test_populated_stale_snapshot_does_not_claim_current_reception(self):
        self.aircraft()
        self.app.state.aircraft_snapshot = replace(self.app.state.aircraft_snapshot,
                                                   updated_at=100, received_at=100, source_time=1000)
        with patch("hog.app.time.monotonic", return_value=110):
            self.app.draw()
        screen = self.app.scr.dump_text()
        self.assertIn("ABC123", screen)
        self.assertIn("STALE - decoder telemetry 10.0 s old", screen)
        self.assertIn("-- msg/s", screen)
        self.assertNotIn("Receiving 1090 MHz", screen)

    def test_compact_view_keeps_source_age_readable(self):
        self.aircraft()
        self.app.scr.resize((40, 12))
        self.app.state.aircraft_snapshot = replace(self.app.state.aircraft_snapshot,
                                                   updated_at=100, received_at=100, source_time=1000)
        with patch("hog.app.time.monotonic", return_value=101):
            self.app.draw()
        self.assertIn("Receiving | telemetry 1.0 s old", self.app.scr.dump_text())

    def test_message_rate_is_from_new_documents_and_hidden_while_paused(self):
        self.aircraft()
        s = self.app.state
        s.aircraft_snapshot = replace(s.aircraft_snapshot, messages=100,
                                      updated_at=100, received_at=100, source_time=1000)
        with patch("hog.app.time.monotonic", return_value=100):
            self.app.draw()
        self.assertIn("-- msg/s", self.app.scr.dump_text())
        s.aircraft_snapshot = replace(s.aircraft_snapshot, messages=130,
                                      updated_at=102, received_at=102, source_time=1002)
        with patch("hog.app.time.monotonic", return_value=102):
            self.app.draw()
            self.assertIn("15.0 msg/s", self.app.scr.dump_text())
            self.app.draw()
            self.assertIn("15.0 msg/s", self.app.scr.dump_text())
            s.paused = True
            self.app.draw()
            self.assertIn("-- msg/s", self.app.scr.dump_text())

    def test_aircraft_controls_are_documented(self):
        text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        for expected in ("s: Sort aircraft", "f: Filter aircraft", "--receiver-lat", "--receiver-lon"):
            self.assertIn(expected, text)


if __name__ == "__main__":
    unittest.main()
