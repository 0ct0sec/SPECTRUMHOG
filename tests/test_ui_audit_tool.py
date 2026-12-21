# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep tools/ui_audit.py usable: its fixtures must still draw, and its recorder must still see cuts."""
import collections
import contextlib
import io
import os
import tempfile
import unittest

from hog import theme
from hog.screen import Screen
from tools import ui_audit


def screen(size=(20, 4)):
    scr = Screen(out=io.StringIO())
    scr.resize(size)
    return scr


class RecorderTests(unittest.TestCase):
    def events(self, draw):
        scr = screen()
        with ui_audit.Recorder() as recorder:
            scr.clear()
            with recorder.frame("frame"):
                draw(scr)
        return recorder.events["frame"]

    def test_text_cut_by_a_width_limit_or_the_edge_names_its_caller(self):
        def draw(scr):
            scr.put(2, 1, "whole")
            scr.put(2, 2, "Tab handshakes", maxw=7)
            scr.put(15, 3, "past the edge   ")

        scr = screen()
        with ui_audit.Recorder() as recorder, recorder.frame("cut"):
            draw(scr)
        events = recorder.events["cut"]
        _, report = ui_audit.report(recorder)
        self.assertIn("== clip test_ui_audit_tool.py", report)
        self.assertIn("'Tab handshakes' -> 'Tab han'", report)
        self.assertEqual([(kind, detail) for kind, _site, detail in events],
                         [("clip", ("Tab handshakes", "Tab han")), ("clip", ("past the edge   ", "past "))])
        self.assertRegex(events[0][1], r"^test_ui_audit_tool\.py:\d+ draw$")

    def test_text_over_other_text_is_reported_until_the_cells_are_cleared(self):
        def draw(scr):
            scr.put(0, 0, "30 aircraft")
            scr.put(4, 0, "EMERGENCY", bg=theme.YELLOW)
            scr.put(0, 1, "old text")
            scr.fill(0, 1, 20, 1)
            scr.put(0, 1, "new text")
            scr.put(0, 2, "[p] Saved")
            scr.put(0, 2, "[p]", bold=True)

        events = self.events(draw)

        self.assertEqual([kind for kind, _site, _detail in events], ["over"])
        self.assertEqual(events[0][2][1:], ("30 aircraft", "EMERGENCY", 4, 0))

    def test_screen_is_left_as_it_was_and_setup_draws_are_ignored(self):
        before = {name: getattr(Screen, name) for name in ui_audit.Recorder.WATCHED}
        scr = screen()
        with ui_audit.Recorder() as recorder:
            scr.clear()
            scr.put(0, 0, "cut outside a frame", maxw=3)
        self.assertEqual({name: getattr(Screen, name) for name in before}, before)
        self.assertEqual((dict(recorder.events), recorder.frames), ({}, 0))


class ScenarioTests(unittest.TestCase):
    def test_isometric_trigger_owns_its_db_label_row(self):
        reviews = [item for item in ui_audit.scenarios() if item.tag == "review-iso"]
        self.assertTrue(reviews)
        recorder = ui_audit.run(reviews, ((40, 12), (80, 24), (124, 27)))
        self.assertFalse(recorder.events)

    def test_isometric_burst_fits_above_the_live_peak_without_peak_hold(self):
        scenarios = {ui_audit.scenario_name(item): item for item in ui_audit.scenarios()}
        fixture = scenarios["aio/LIVE+iso-burst"]
        app = ui_audit.make(fixture.kind, (124, 27))
        self.addCleanup(app.scr.out.close)
        app.draw()
        for step in fixture.steps:
            ui_audit.apply_step(app, step)
        app.draw()
        self.assertFalse(app.state.peak_hold)
        self.assertGreater(app.hi_db, -3)
        self.assertLess(app.state.live.max(), -20)
        self.assertIn("history max -3 dB", app.scr.dump_text())
        caption = app.scr.dump_text().splitlines()[3]
        self.assertIn("64 rows → 10 ridges", caption)
        self.assertEqual(len(caption.split("cursor ")[1].strip(" ║")), 64)
        app.state.paused = True
        app.wf.times -= 60
        app.draw()
        self.assertIn("64→10 ridges", app.scr.dump_text())
        self.assertIn("cursor ", app.scr.dump_text())

    def test_receiver_map_keeps_the_crowded_layout_fixture(self):
        app = ui_audit.make("aio/ADSB/rx", (100, 27))
        self.addCleanup(app.scr.out.close)
        self.assertEqual(len(app.state.aircraft_snapshot.aircraft), 30)

    def test_guide_map_has_six_separate_sixel_arrows_and_captions(self):
        scenarios = {ui_audit.scenario_name(item): item for item in ui_audit.scenarios()}
        guide = scenarios["aio/ADSB/rx/spaced+map"]
        app = ui_audit.make(guide.kind, (100, 27))
        self.addCleanup(app.scr.out.close)
        app.scr.sixel, app.scr.cell_px = True, (25, 52)
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("6 in view", text)
        self.assertIn(">SAMPLE0", text)
        self.assertIn("squawk 7700", text)

        # Count captions inside the map only. The sidebar repeats the callsigns.
        basemap, *arrows = app.scr.images
        left, top, width, height = basemap[:4]
        chart = "\n".join(line[left:left + width] for line in text.splitlines()[top:top + height])
        for i in range(6):
            self.assertIn(f"SAMPLE{i}", chart)
        self.assertRegex(chart, r"!~?SAMPLE3")
        self.assertEqual(len(arrows), 6)
        occupied = set()
        for x, y, w, h, *_ in arrows:
            cells = {(i, j) for i in range(x, x + w) for j in range(y, y + h)}
            self.assertTrue(occupied.isdisjoint(cells))
            occupied.update(cells)

    def test_scenario_names_are_unique_and_cover_every_profile(self):
        for build in (ui_audit.scenarios, ui_audit.sweep_scenarios):
            names = [ui_audit.scenario_name(item) for item in build()]
            repeated = [name for name, count in collections.Counter(names).items() if count > 1]
            self.assertEqual(repeated, [], build.__name__)
            self.assertEqual({name.split("/")[0] for name in names}, set(ui_audit.PROFILES), build.__name__)

    def test_every_main_view_and_one_panel_per_profile_draw_from_the_fixtures(self):
        selected = [item for item in ui_audit.scenarios() if item.tag in ("", "radio")]
        self.assertEqual(len(selected), len(ui_audit.MAIN) + len(ui_audit.PROFILES))

        recorder = ui_audit.run(selected, ((80, 24),))

        crashes = [(name, detail) for name, events in recorder.events.items()
                   for kind, _site, detail in events if kind == "crash"]
        self.assertEqual(crashes, [])
        self.assertEqual(recorder.frames, len(selected))
        self.assertEqual(ui_audit.cut_clauses(recorder), [])

    def test_a_scenario_that_raises_is_a_crash_event_not_an_exception(self):
        with ui_audit.Recorder() as recorder:
            name = ui_audit.render(ui_audit.Scenario("c5/LIVE", "bad", ("open:no-such-panel",)), (80, 24), recorder)

        summary, text = ui_audit.report(recorder)

        self.assertEqual([event[0] for event in recorder.events[name]], ["crash"])
        self.assertIn("crash 1", summary[0])
        self.assertIn("== crash", text)


class CommandTests(unittest.TestCase):
    def run_tool(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = ui_audit.main(list(args))
        return status, out.getvalue()

    def test_run_writes_frames_and_a_report_and_restores_the_working_directory(self):
        before = os.getcwd()
        with tempfile.TemporaryDirectory() as out:
            status, printed = self.run_tool("--sizes", "64x20", "--only", "acm/WIFI*", "--only", "c5/BLE",
                                            "--contrast", "--out", out)
            frames = sorted(os.listdir(os.path.join(out, "frames")))
            with open(os.path.join(out, "report.txt")) as f:
                report = f.read()
            with open(os.path.join(out, "frames", "acm_WIFI_stations@64x20.txt")) as f:
                stations = f.read()
            left_over = sorted(set(os.listdir(out)) - {"frames", "report.txt"})

        self.assertEqual(status, 0)
        self.assertEqual(os.getcwd(), before)
        self.assertEqual(left_over, [])
        self.assertIn("c5_BLE@64x20.txt", frames)
        self.assertIn("acm_WIFI+radio@64x20.txt", frames)
        self.assertIn("WI-FI STATIONS", stations)
        self.assertIn("crash 0", printed)
        self.assertIn("clause text cut: 0", report)
        self.assertIn("clip 0,", report)
        self.assertIn("…", stations)
        self.assertIn("contrast", report)

    def test_list_and_bad_arguments_draw_nothing(self):
        status, printed = self.run_tool("--list", "--sweep", "--only", "mt/*")
        self.assertEqual(status, 0)
        self.assertIn("mt/LIVE+radio", printed)
        self.assertNotIn("c5/", printed)
        for args in (("--sizes", "80"), ("--only", "nothing/*"), ("ENTER",),
                     ("--show", "zz/LIVE"), ("--show", "LIVE"), ("--show", "c5/LIVE+no-such-tag")):
            with self.subTest(args=args), self.assertRaises(SystemExit) as raised:
                self.run_tool(*args)
            self.assertEqual(raised.exception.code, 2)

    def test_show_refuses_to_draw_into_a_pipe_and_returns_to_the_working_directory(self):
        before = os.getcwd()
        with self.assertRaises(SystemExit) as raised:
            self.run_tool("--show", "c5/LIVE+vtx", "--hold", "0")
        self.assertIn("needs a terminal", str(raised.exception.code))
        self.assertEqual(os.getcwd(), before)


if __name__ == "__main__":
    unittest.main()
