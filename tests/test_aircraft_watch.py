# SPDX-License-Identifier: GPL-3.0-or-later
"""Find and watch aircraft without touching a real config, radio or sound player."""
import gzip
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from hog import aircraft_view, theme
from hog.__main__ import main
from hog.aircraft import Snapshot
from hog.aircraft_db import Directory
from hog.aircraft_watch import Watchlist
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE
from hog.user_config import write_json


class WatchlistTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name)
        env = patch.dict(os.environ, XDG_CONFIG_HOME=str(home))
        env.start()
        self.addCleanup(env.stop)
        self.path = home / "spectrumhog" / "aircraft-watch.json"

    def test_interactive_launch_reloads_user_addresses_but_headless_runs_are_isolated(self):
        def launch(*options):
            app = App(lambda: None, headless=True, size=(80, 24))
            self.addCleanup(app.scr.out.close)
            with patch("hog.app.App", return_value=app), patch.object(app, "run"), \
                    patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True):
                main(["--radio", "aiov2", "--no-wifi", "--no-gps", *options])
            return app

        self.addCleanup(theme.apply, theme.current)
        app = launch("--mode", "ADSB")
        self.assertFalse(self.path.exists())
        for address in ("~abc123", "abc123"):
            app._toggle_aircraft_watch(address)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.path.read_text()), ["ABC123", "~ABC123"])
        fresh = launch("--mode", "LIVE")
        self.assertEqual(fresh.aircraft_watch.addresses, {"ABC123", "~ABC123"})
        fresh._toggle_aircraft_watch("ABC123")
        self.assertEqual(Watchlist.load().addresses, {"~ABC123"})
        offline = launch("--mode", "ADSB", "--frames", "1")
        self.assertFalse(offline.aircraft_watch.addresses)
        offline._toggle_aircraft_watch("123456")
        self.assertEqual(Watchlist.load().addresses, {"~ABC123"})

    def test_malformed_or_changed_files_are_not_overwritten(self):
        self.path.parent.mkdir()
        for data in ("[", '["ABC123", "INVALID"]', '{"ABC123":1}', " " * 33000, "[null]"):
            with self.subTest(data=data[:30]):
                self.path.write_text(data)
                saved = Watchlist.load()
                self.assertTrue(saved.error)
                with self.assertRaises(ValueError):
                    saved.toggle("123456")
                self.assertEqual(self.path.read_text(), data)
        self.path.write_text("[]")
        first, second = Watchlist.load(), Watchlist.load()
        first.toggle("000000")
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            second.toggle("123456")
        self.assertEqual(Watchlist.load().addresses, {"000000"})

    def test_write_failure_does_not_change_display_or_saved_file(self):
        saved = Watchlist.load()
        saved.toggle("123ABC")
        with patch("hog.user_config.os.replace", side_effect=OSError("read-only")):
            with self.assertRaises(OSError):
                saved.toggle("123ABC")
        self.assertEqual(saved.addresses, {"123ABC"})
        self.assertEqual(Watchlist.load().addresses, saved.addresses)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_overlapping_edits_cannot_both_pass_the_disk_check(self):
        first, second = Watchlist.load(), Watchlist.load()

        def publish(path, fields):
            # Another session tries to save after the first has read the
            # old list but before its replacement becomes visible.
            if fields == ["ABC123"]:
                with self.assertRaisesRegex(ValueError, "busy"):
                    second.toggle("000000")
            write_json(path, fields)

        with patch("hog.user_config.write_json", side_effect=publish):
            first.toggle("ABC123")
        self.assertFalse(second.addresses)
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            second.toggle("000000")
        self.assertEqual(Watchlist.load().addresses, {"ABC123"})


class AircraftSearchTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        clock = patch("time.monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        app = self.app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", "ADSB")
        app.state.connected = app._running = True
        app._aircraft_audio = Mock()
        app.gps_endpoint = None
        self.rows = [
            dict(hex="123ABC", flight="HOG77", squawk="0000", seen=0, alt_baro="ground"),
            dict(hex="ABC123", flight="QF712", r="SP-TEST", t="A320", squawk="3210", seen=1,
                 lat=50.1, lon=20.2, seen_pos=1, alt_baro=12000),
            dict(hex="~ABC123", seen=2),
        ]
        self.snapshot(self.rows)
        self.draw()

    def snapshot(self, rows, session=1, source="1090"):
        self.app.state.aircraft_source = source
        self.app.state.aircraft_snapshot = Snapshot(tuple(rows), 20, self.now, self.now, self.now + 1,
                                                    session, source)

    def press(self, *keys):
        for key in keys:
            self.app.handle_key(key)

    def draw(self):
        self.app.draw()
        return self.app.scr.dump_text()

    def test_find_matches_optional_fields_and_ignores_the_current_filter(self):
        self.app._aircraft_filter = "ground"
        self.press("F")
        for query in ("qf7", "sp-te", "a32", "3210", "QF a320", "abc123", "~abc", "0000"):
            self.press("CTRL-U", ("paste", query.encode()))
            expected = "~ABC123" if query == "~abc" else "123ABC" if query == "0000" else "ABC123"
            self.assertEqual(self.app.panel.selected_item["hex"], expected)
        self.press("ENTER")
        self.assertEqual(self.app._aircraft_filter, "ground")
        self.press("F", "q", "f", "7", "ENTER")
        self.assertEqual(self.app._aircraft_filter, "all")
        self.assertEqual(self.app._aircraft_selected, "ABC123")
        self.assertFalse(self.app.quit)
        self.assertTrue(self.app.engine.cmds.empty())

    def test_input_help_paste_cancel_and_exact_address_preference(self):
        self.press("END", "F", *"qMh/7?L")
        self.assertEqual(self.app.panel.query, "qMh/7?L")
        self.assertIn("No matches", self.draw())
        for invalid in (None, b"f\n7", b"\xff", b"m" * 25):
            self.press(("paste", invalid))
            self.assertEqual(self.app.panel.query, "qMh/7?L")
        self.press("CTRL-U", *"abc1234", "BACKSPACE", "F1")
        self.assertEqual(self.app.overlay_kind, "help")
        self.app.scr.resize((40, 12))
        self.press("ESC")
        self.assertIn("Find abc123_", self.draw())
        self.assertEqual(self.app.panel.selected_item["hex"], "ABC123")
        self.press("ESC")
        self.assertEqual(self.app._aircraft_selected, "~ABC123")
        self.assertFalse(self.app.quit)
        self.assertTrue(self.app.engine.cmds.empty())

    def test_selection_survives_resort_and_rechecks_address_on_enter(self):
        self.app._aircraft_sort = "recent"
        self.press("F", "DOWN")
        self.now += 1
        self.snapshot([dict(self.rows[1], seen=0), dict(self.rows[0], seen=2)])
        self.draw()
        self.assertEqual(self.app.panel.selected_item["hex"], "ABC123")
        self.assertEqual(self.app.overlay.selected, 1)
        self.snapshot(self.rows[:1])
        self.press("ENTER")
        self.assertEqual(self.app.overlay_kind, "aircraft_search")
        self.assertIn("No recent report for ABC123", self.app.toast)
        self.assertEqual(self.app._aircraft_selected, "123ABC")

    def test_no_report_can_be_watched_and_removed_without_inventing_a_row(self):
        self.snapshot([])
        self.press("F", "TAB", *"~0a1234", "*")
        self.assertIn("*~0A1234  No recent report", self.draw())
        self.assertFalse(self.app._aircraft_rows())
        self.press("ENTER")
        self.assertEqual(self.app.overlay_kind, "aircraft_search")
        self.press("*", "CTRL-U")
        self.assertIn("No saved addresses", self.draw())
        self.assertFalse(self.app.aircraft_watch.addresses)

    def test_saving_a_full_address_does_not_remove_a_prefixed_address(self):
        self.app.aircraft_watch.toggle("~ABC123")
        self.press("F", "TAB", *"abc123")
        self.assertIn("* to watch ABC123", self.draw())
        self.press("*")
        self.assertEqual(self.app.aircraft_watch.addresses, {"ABC123", "~ABC123"})

    def test_watch_toggle_keeps_the_chosen_partial_match_over_the_exact_address(self):
        self.press("F", *"abc123", "DOWN", "*")
        self.assertEqual(self.app.aircraft_watch.addresses, {"~ABC123"})
        self.draw()
        self.assertEqual(self.app.panel.selected_item["hex"], "~ABC123")
        self.press("*")
        self.assertFalse(self.app.aircraft_watch.addresses)

    def test_only_visible_results_are_formatted_on_a_busy_frame(self):
        self.snapshot([dict(hex="%06X" % i, seen=0) for i in range(500)])
        self.app.scr.resize((40, 12))
        with patch.object(aircraft_view, "search_line", wraps=aircraft_view.search_line) as line:
            self.press("F", "END")
            self.assertIn("Row 500/500", self.draw())
            self.assertEqual(line.call_count, self.app.overlay.page_rows(self.app.scr))
            self.assertEqual(line.call_args.args[0]["hex"], "0001F3")

    def test_local_registration_and_type_are_labelled_and_only_used_for_display(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "files.js").write_text('["A", "AB", "1"]')
            (path / "A.js").write_text('{"BC123": ["OLD", "WRONG"]}')
            (path / "AB.js").write_bytes(gzip.compress(
                b'{"C123":["SP-FIND","E170","00","Regional jet"]}'))
            (path / "1.js").write_bytes(b"\x1f\x8b")
            self.app.aircraft_db = Directory(path)
            self.snapshot([self.rows[0], dict(hex="ABC123", seen=0), self.rows[2]])
            self.press("F", ("paste", b"find e17"))
            self.assertEqual([r["hex"] for r in self.app.panel.items], ["ABC123"])
            self.assertIn("SP-FIND", self.draw())
            self.assertIn(" DB ", self.draw())
            self.assertNotIn("r", self.app.state.aircraft_snapshot.aircraft[1])
            self.assertNotIn("r", self.app._aircraft_rows()[1])
            (path / "AB.js").unlink()  # A redraw uses cached labels.
            self.press("ENTER", "ENTER")
            text = self.draw()
            self.assertIn("Registration (local DB): SP-FIND", text)
            self.assertIn("Aircraft type (local DB): E170", text)
            self.assertIn("Description (local DB): Regional jet", text)
            self.snapshot(self.rows)
            text = self.draw()
            self.assertIn("Registration: SP-TEST", text)
            self.assertNotIn("local DB", text)

    def test_watch_feedback_leaves_the_emergency_address_visible_on_a_small_screen(self):
        self.app.scr.resize((40, 12))
        self.snapshot([dict(self.rows[0], squawk="7700"), *self.rows[1:]])
        self.now += 1
        self.draw()
        self.press("DOWN", "*", "f", "f", "f", "f")
        text = self.draw()
        self.assertIn("EMERGENCY 123ABC", text)
        self.assertIn("Aircraft filter: watched", text)

    def test_military_flags_are_independent_of_identity_and_never_guessed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "files.js").write_text('["A"]')
            flags = ("10", "11", "1001", "01", "0010", "0001", None, True, 1, "1x", ["1"])
            entries = {"BC%03d" % i: ["LOCAL", "TYPE", flag] for i, flag in enumerate(flags)}
            (path / "A.js").write_bytes(gzip.compress(json.dumps(entries).encode()))
            directory = Directory(path)
            rows = [dict(hex="A" + suffix, flight="MIL123", category="A6") for suffix in entries]
            rows += [dict(hex="~ABC000"), dict(hex="@ABC000"), dict(hex="ABC000", dbFlags=0),
                     dict(hex="ABC000", dbFlags=2), dict(hex="ABC003", dbFlags=9)]
            directory.annotate(rows)
            matches = aircraft_view.select_rows(rows, filter_mode="military")
            self.assertEqual([r["hex"] for r in matches], ["ABC000", "ABC001", "ABC002", "ABC003"])
            self.assertEqual(aircraft_view.military_source(matches[-1]), "readsb DB")
            self.assertEqual(aircraft_view.search_rows(rows, "military", ()), matches)
            self.assertEqual(aircraft_view.search_rows(rows, "MiL mil12", ()), matches[:3])
            self.assertEqual(len(aircraft_view.search_rows(rows, "mil12", ())), len(entries))

    def test_local_military_flag_follows_lookup_filter_map_and_replay_without_changing_reports(self):
        app = self.app
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "files.js").write_text('["A", "1"]')
            (path / "A.js").write_text('{"BC123":["OLD","WRONG","10"]}')
            (path / "1.js").write_text('{"23ABC":["LOCAL","TYPE","00"]}')
            app.aircraft_db = Directory(path)
            app.scr.resize((40, 12))
            self.now += 1
            self.snapshot([dict(self.rows[0], squawk="7700"), *self.rows[1:]])
            app.aircraft_log = Mock()
            self.draw()
            observed = app.aircraft_log.observe.call_args.args[0]
            self.assertNotIn("r", observed[0])
            self.assertNotIn("_local_military", app.state.aircraft_snapshot.aircraft[1])
            (path / "A.js").unlink()
            self.press("DOWN", "*", "f", "f", "f", "f", "f")
            self.assertEqual(app._aircraft_filter, "military")
            screen = self.draw()
            self.assertIn("1/3 aircraft", screen)
            self.assertIn("EMERGENCY 123ABC", screen)
            self.assertIn("*QF712", screen)
            self.assertIn(" MIL", screen)
            self.assertEqual(app._aircraft_stats.aircraft, 3)
            self.press("F", *"mil a32")
            self.assertIn("*ABC123", self.draw())
            self.assertEqual(len(app.panel.items), 1)
            self.press("ENTER", "ENTER")
            self.assertIn("Military flag: local DB", self.draw())
            self.assertIn("Registration: SP-TEST", app.overlay.lines)
            self.assertNotIn("Aircraft type (local DB): WRONG", app.overlay.lines)
            self.press("ESC")
            app.state.aircraft_receiver = (50.0, 20.0)
            app.scr.resize((124, 27))
            screen = self.draw()
            self.assertIn("*QF712 MIL", screen)
            self.assertIn(" MIL", next(line for line in screen.splitlines() if "*ABC123" in line))
            self.now += 75
            self.snapshot(self.rows[:1])
            self.assertIn("No military database flags here.", self.draw())
            self.press("H", *"mil", "ENTER")
            self.assertEqual(app._aircraft_filter, "military")
            self.assertEqual(app._aircraft_replay_at, 101)
            self.assertEqual(app._aircraft_selected, "ABC123")
            self.assertNotIn("_local_military", app._aircraft_history.frame(101).rows[1])
            self.press("F", *"hog", "ENTER")
            self.assertEqual(app._aircraft_filter, "all")

    def test_decoder_flag_changes_are_searchable_at_the_matching_time(self):
        for flags in (3, 2):
            self.now += 5
            self.snapshot([dict(self.rows[1], dbFlags=flags)])
            self.draw()
        self.press("f", "f", "f", "f")
        self.assertEqual(self.app._aircraft_filter, "military")
        self.assertFalse(self.app._aircraft_rows())
        self.press("H", *"mil")
        self.assertEqual(len(self.app.panel.items), 1)
        self.assertIn(" MIL", self.draw())
        self.press("ENTER", "ENTER")
        self.assertEqual(self.app._aircraft_replay_at, 105)
        self.assertIn("Military flag: readsb DB", self.draw())
        self.press("ESC", "\\")
        self.snapshot([])
        self.press("f")
        self.assertEqual(self.app._aircraft_filter, "all")

    def test_conflict_fits_below_the_search_panel_and_preserves_the_watchlist(self):
        self.app.scr.resize((40, 12))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "aircraft-watch.json"
            self.app.aircraft_watch = Watchlist(path)
            Watchlist(path).toggle("111111")
            self.press("F", "*")
            self.assertIn("Watchlist changed on disk. Restart hog", self.draw())
            self.assertEqual(Watchlist(path).addresses, {"111111"})
            self.assertFalse(self.app.aircraft_watch.addresses)

    def test_search_navigation_and_click_at_all_sizes(self):
        self.snapshot([dict(hex="%06X" % i, seen=0, flight="FL%04d" % i) for i in range(40)])
        self.press("F7", *"watchlist", "ENTER")
        for size in ((40, 12), (80, 24), (124, 27)):
            self.app.scr.resize(size)
            self.press("HOME", "PGDN")
            text = self.draw()
            self.assertIn("FIND AIRCRAFT", text)
            self.assertIn("Enter go", text)
            self.assertIn("* watch", text)
            self.assertEqual(self.app.overlay.selected, 1 + self.app.overlay.page_rows(self.app.scr))
            self.press("END")
            self.draw()
            x, y, _, index = self.app.overlay._row_targets[0]
            self.app._handle_mouse(0, x + 1, y + 1, True)
            self.assertEqual(self.app.panel.selected_item["hex"], "%06X" % (index - 1))
        self.press("ENTER")
        self.assertEqual(self.app._aircraft_selected, "%06X" % (index - 1))

    def test_watch_filter_map_and_details_keep_emergency_and_statistics(self):
        self.press("DOWN", "*", "f", "f", "f", "f")
        self.assertEqual(self.app._aircraft_filter, "watched")
        self.now += 1
        self.snapshot([dict(self.rows[0], squawk="7700"), *self.rows[1:]])
        self.app.state.aircraft_receiver = (50.0, 20.0)
        self.app.scr.resize((124, 27))
        text = self.draw()
        self.assertIn("1/3 aircraft", text)
        self.assertIn("EMERGENCY 123ABC", text)
        self.assertIn("*QF712", text)
        self.assertEqual(self.app._aircraft_stats.aircraft, 3)
        self.assertEqual({addr for _, _, addr in self.app._aircraft_targets}, {"ABC123"})
        self.press("m")
        self.assertIn("*QF712", self.draw())
        self.press("ENTER")
        self.assertIn("AIRCRAFT *ABC123", self.draw())
        self.press("*", "ESC")
        self.assertEqual(self.app._aircraft_filter, "all")
        self.assertFalse(self.app.aircraft_watch.addresses)

    def test_live_watch_notices_are_once_per_arrival_even_while_muted(self):
        self.app.state.fm_muted = True
        self.app._aircraft_filter = "ground"
        self.app.aircraft_watch.toggle("CCCCCC")
        incoming = [dict(hex="CCCCCC", seen=0), *self.rows]
        self.now += 1
        self.snapshot(incoming)
        self.assertIn("LIVE WATCH CCCCCC", self.draw())
        self.draw()
        self.app.state.paused = True
        self.draw()
        self.app.state.paused = False
        self.now += 2
        self.snapshot(incoming, session=2)
        self.draw()
        self.assertEqual(sum("LIVE WATCH" in s for s in self.app.state.log), 1)
        self.now += 1
        self.snapshot([], session=2)
        self.draw()
        self.now += 1
        self.snapshot([dict(incoming[0], squawk="7700")], session=2)
        self.draw()
        self.assertEqual(sum("LIVE WATCH" in s for s in self.app.state.log), 2)
        self.assertTrue(self.app.toast.startswith("EMERGENCY CCCCCC"))

    def test_replay_finds_only_recorded_rows_and_does_not_reannounce_arrivals(self):
        self.app.aircraft_watch.toggle("ABC123")
        self.app.aircraft_watch.toggle("000000")
        self.app._aircraft_replay_at = self.now
        self.now += 10
        self.snapshot([dict(hex="000000", seen=0)])
        self.draw()
        self.press("F", "q", "f")
        text = self.draw()
        self.assertIn("FIND AIRCRAFT | REPLAY", text)
        self.assertIn("QF712", text)
        self.press("ENTER")
        self.assertEqual(self.app._aircraft_selected, "ABC123")
        self.press("\\")
        self.draw()
        self.assertEqual([s.split("LIVE WATCH ")[1] for s in self.app.state.log if "LIVE WATCH" in s], ["000000"])
        self.assertNotIn("LIVE WATCH", self.app.toast)

    def test_history_finds_a_departed_contact_and_restores_the_recorded_receiver(self):
        app = self.app
        app.state.aircraft_receiver = (50, 20)
        self.now += 2
        self.snapshot(self.rows)
        self.draw()
        self.now += 75
        app.state.aircraft_receiver = (51, 21)
        app._aircraft_filter = "ground"
        self.snapshot(self.rows[:1])
        self.draw()
        self.press("F", *"qf7 a32")
        self.assertIn("No matches", self.draw())
        self.press("RIGHT")
        text = self.draw()
        self.assertIn("AIRCRAFT HISTORY", text)
        self.assertIn("-1:15 1090", text)
        self.assertEqual(len(app.panel.items), 1)
        self.press("LEFT")
        self.assertEqual(app.panel.query, "qf7 a32")
        self.assertFalse(app.panel.items)
        self.press("RIGHT", "ENTER")
        self.assertEqual(app._aircraft_replay_at, 102)
        self.assertEqual(app._aircraft_filter, "all")
        self.assertEqual(app._aircraft_selected, "ABC123")
        self.draw()
        self.assertIn("ABC123", {addr for _, _, addr in app._aircraft_targets})
        row = next(r for r in app._aircraft_rows() if r["hex"] == "ABC123")
        self.assertEqual((row["_receiver"], row["_age"]), ((50, 20), 1))
        self.press("ENTER")
        self.assertIn("REPLAY", self.draw())
        self.press("ESC", "\\")
        self.assertEqual([r["hex"] for r in app._aircraft_rows()], ["123ABC"])
        self.assertTrue(app.engine.cmds.empty())

    def test_matching_history_uses_one_real_frame_per_source_and_preserves_selection(self):
        self.now += 10
        self.snapshot([dict(self.rows[1], flight="NEW", squawk="1234")])
        self.draw()
        self.now += 10
        self.snapshot([dict(self.rows[1], type="vdl2", flight="VHF")], session=2, source="vdl2")
        self.draw()
        self.press("H", *"abc123")
        panel = self.app.panel
        self.assertEqual([(r["_source"], r.get("flight")) for r in panel.items],
                         [("vdl2", "VHF"), ("1090", "NEW"), ("1090", None)])
        self.press("DOWN", "*", "TAB")
        self.assertEqual(panel.selected_item["_source"], "1090")
        self.assertEqual(len(panel.items), 2)
        self.now += 2
        self.snapshot([dict(self.rows[1], type="vdl2", flight="VHF2")], session=2, source="vdl2")
        self.draw()
        self.assertEqual(panel.selected_item["flight"], "NEW")
        self.press("CTRL-U", *"qf7 1234")
        self.assertFalse(panel.items)  # Old callsign and new squawk never occurred together.
        self.press("CTRL-U", *"qf7 3210", "ENTER")
        self.assertEqual(self.app._aircraft_replay_at, 100)
        self.assertEqual(self.app._aircraft_view_source(), "1090")
        self.assertEqual(self.app.state.aircraft_source, "vdl2")
        self.assertTrue(self.app.engine.cmds.empty())
        self.assertFalse(any("LIVE WATCH" in s for s in self.app.state.log))

    def test_watch_history_separates_acars_presets_and_does_not_change_live_preferences(self):
        app = self.app
        contact = dict(hex="@SP-XYZA", type="acars", r="SP-XYZA", flight="LOT12345", seen=0)
        for i, (source, channel) in enumerate((("acars", 131.725), ("acars-low", 130.025)), 2):
            self.now += 10
            self.snapshot([dict(contact, channel=channel)], session=i, source=source)
            self.draw()
        self.now += 70
        self.snapshot([], session=4)
        app._aircraft_filter = "positioned"
        app.aircraft_watch.toggle("@SP-XYZA")
        app.aircraft_watch.toggle("222222")
        self.draw()
        self.press("F", "TAB", "RIGHT")
        for size in ((40, 12), (80, 24), (124, 27)):
            app.scr.resize(size)
            text = self.draw()
            self.assertIn("WATCHED HISTORY", text)
            self.assertNotIn("222222", text)
            self.assertEqual(text.count("*@SP-XYZA"), 2)
            self.assertIn("AC-LOW" if size[0] == 40 else "ACARS-LOW", text)
            self.assertIn("LOT12345", text)
            self.assertEqual(app.panel.selected_item["_source"], "acars-low")
        self.press("ENTER")
        self.assertIn("130.025", self.draw())
        self.assertEqual(app._aircraft_filter, "positioned")
        self.assertEqual(app.state.aircraft_source, "1090")
        self.press("\\")
        self.assertIsNone(app._aircraft_replay_at)

    def test_history_rechecks_the_painted_recording_on_enter_and_escape_keeps_replay(self):
        app = self.app
        self.now += 100
        self.snapshot([dict(self.rows[1], flight="REPLACED")])
        self.draw()
        app._aircraft_replay_at = self.now
        self.press("H", *"qf7")
        self.assertIn("QF712", self.draw())
        self.now = 400.01
        self.press("ENTER")
        self.assertIn("Recording expired", app.toast)
        self.assertEqual(app.overlay_kind, "aircraft_search")
        self.assertFalse(app.panel.items)
        self.press("CTRL-U", "ESC")
        self.assertEqual(app._aircraft_replay_at, 200)

    def test_history_watch_help_and_click_leave_reception_and_live_alerts_alone(self):
        app = self.app
        app.scr.resize((40, 12))
        self.now += 70
        self.snapshot([])
        self.draw()
        self.press("F7", *"search aircraft history", "ENTER")
        self.assertIn("AIRCRAFT HISTORY", self.draw())
        self.press("H", "F1")
        self.assertEqual(app.overlay_kind, "help")
        self.press("ESC")
        self.assertIn("Find H_", self.draw())
        self.press("CTRL-U")
        self.draw()
        x, y, _, _ = app.overlay._row_targets[1]
        app._handle_mouse(0, x + 1, y + 1, True)
        self.assertEqual(app.panel.selected_item["hex"], "ABC123")
        self.press("*", "TAB", "ENTER")
        self.draw()
        self.assertEqual(app.aircraft_watch.addresses, {"ABC123"})
        self.assertFalse(any("LIVE WATCH" in s for s in app.state.log))
        self.now += 2
        self.snapshot([self.rows[1]])
        self.draw()
        self.press("H", "ENTER")
        self.draw()
        self.press("\\")
        self.draw()
        self.assertEqual(sum("LIVE WATCH ABC123" in s for s in app.state.log), 1)
        self.assertTrue(app.engine.cmds.empty())

    def test_live_emergency_stays_distinct_from_an_older_recording_at_40_columns(self):
        self.app.scr.resize((40, 12))
        self.now += 70
        self.snapshot([dict(hex="987DEF", squawk="7700", seen=0)], session=2, source="uat")
        self.draw()
        self.press("H", *"qf7")
        self.assertIn("LIVE EMERGENCY 987DEF", self.draw())
        self.press("ENTER")
        text = self.draw()
        self.assertIn("REPLAY | ADS-B 1090 MHz", text)
        self.assertIn("LIVE EMERGENCY 987DEF", text)
        self.assertIn("QF712", text)
        self.assertEqual(self.app.state.aircraft_source, "uat")

    def test_history_database_labels_are_searchable_without_altering_the_recording(self):
        app = self.app
        self.now += 80
        self.snapshot([])
        self.draw()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "files.js").write_text('["1"]')
            (path / "1.js").write_text('{"23ABC":["SP-FIND","E170"]}')
            app.aircraft_db = Directory(path)
            app.scr.resize((40, 12))
            self.press("H", *"find e17")
            text = self.draw()
            self.assertIn("SP-FIND DB", text)
            self.press("ENTER")
            self.assertEqual(app._aircraft_selected, "123ABC")
            self.assertNotIn("r", app._aircraft_history.frame(100).rows[0])

    def test_search_result_text_fits_and_never_treats_ground_as_feet(self):
        row = dict(self.rows[0], _age=2.1, t="E190", r="LONG-REG")
        self.assertIn("E190", aircraft_view.search_line(row, 32, (), "e19"))
        self.assertNotIn("ground ft", aircraft_view.search_line(row, 72, (), ""))
        for width in range(32, 77):
            self.assertLessEqual(len(aircraft_view.search_line(row, width, (), "")), width)
