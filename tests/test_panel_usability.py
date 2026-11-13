# SPDX-License-Identifier: GPL-3.0-or-later
"""Visible list rows, frozen click intent, and readable scroll position."""
import io
import unittest

from hog.app import App
from hog.measure import ChannelPower, Peak
from hog.screen import Screen
from hog.widgets import Overlay


class PanelUsabilityTests(unittest.TestCase):
    def app(self, size=(40, 12), count=20, kind="aps"):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.mode = "LIVE"
        app.state.aps = [("aa:bb:cc:dd:ee:%02x" % i, 2412 + i * 5, -30, 20, "Network-%02d" % i)
                         for i in range(count)]
        app.signals = [Peak(2412 + i * 5, -30, .2, 20, -50) for i in range(count)]
        app.channels = [ChannelPower(i + 1, 2412 + i * 5, 20, -30, -20, -60)
                        for i in range(count)]
        app.open_overlay(kind)
        return app

    def row_point(self, app, text):
        for row, line in enumerate(app.scr.dump_text().splitlines()):
            if text in line:
                return line.index(text) + 1, row + 1
        self.fail("Missing painted row: " + text)

    def click(self, app, text, button=0, down=True):
        col, row = self.row_point(app, text)
        app._handle_mouse(button, col, row, down)

    def test_pinned_headers_and_every_item_remain_visible_when_paging(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                seen = set()
                while True:
                    app.draw()
                    dump = app.scr.dump_text()
                    self.assertIn("SSID", dump)
                    selected = app.overlay.selected - 1
                    self.assertIn("Network-%02d" % selected, dump)
                    seen.update(i for i in range(20) if "Network-%02d" % i in dump)
                    if app.overlay.selected == 20:
                        break
                    app.handle_key("PGDN")
                self.assertEqual(seen, set(range(20)))
                self.assertIn("Row 20/20", app.scr.dump_text())
                app.handle_key("HOME")
                app.draw()
                self.assertIn("Network-00", app.scr.dump_text())
                self.assertIn("SSID", app.scr.dump_text())

    def test_click_selects_painted_network_and_enter_tunes_frozen_identity(self):
        app = self.app()
        app.draw()
        app.state.aps.reverse()
        self.click(app, "Network-02")
        self.assertEqual(app.panel.selected_item[4], "Network-02")
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("ENTER")
        self.assertEqual(list(app.engine.cmds.queue), [("tune", (2422,))])

    def test_clicks_work_for_each_shared_list_after_scroll(self):
        for kind in ("signals", "aps", "channels"):
            with self.subTest(kind=kind):
                app = self.app(kind=kind)
                app.handle_key("END")
                app.draw()
                self.click(app, "2497")
                self.assertEqual(app.overlay.selected, 18)
                self.assertTrue(app.engine.cmds.empty())
                app.handle_key("ENTER")
                self.assertEqual(list(app.engine.cmds.queue), [("tune", (2497,))])

    def test_click_before_repaint_uses_painted_rows_after_keyboard_navigation(self):
        app = self.app()
        app.draw()
        app.handle_key("END")
        self.click(app, "Network-02")
        self.assertEqual(app.panel.selected_item[4], "Network-02")

    def test_header_border_empty_space_and_nonleft_events_do_not_select(self):
        app = self.app(count=2)
        app.draw()
        self.click(app, "SSID")
        self.click(app, "WI-FI NETWORKS")
        self.click(app, "Network-01", button=2)
        self.click(app, "Network-01", down=False)
        app._handle_mouse(0, 1, 1, True)
        self.assertEqual(app.overlay.selected, 1)
        self.assertTrue(app.engine.cmds.empty())

    def test_unpainted_resized_and_returned_panels_reject_old_coordinates(self):
        app = self.app()
        app._handle_mouse(0, 5, 6, True)
        self.assertEqual(app.overlay.selected, 1)
        app.draw()
        point = self.row_point(app, "Network-02")
        for resize in ((80, 24), (40, 12)):
            app.scr.resize(resize)
            app._handle_mouse(0, *point, True)
            self.assertEqual(app.overlay.selected, 1)
        app.draw()
        app.handle_key("h")
        app.draw()
        app.handle_key("ESC")
        app._handle_mouse(0, *point, True)
        self.assertEqual(app.overlay.selected, 1)
        app.draw()
        self.click(app, "Network-02")
        self.assertEqual(app.overlay.selected, 3)

    def test_return_from_signal_details_requires_repaint_for_clicks(self):
        app = self.app(kind="signals")
        app.draw()
        point = self.row_point(app, "2422.000")
        app.handle_key("i")
        app.draw()
        app.handle_key("ESC")
        app._handle_mouse(0, *point, True)
        self.assertEqual(app.overlay.selected, 1)
        app.draw()
        self.click(app, "2422.000")
        self.assertEqual(app.overlay.selected, 3)

    def test_long_overlays_show_progress_and_page_controls_without_clipping_close(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                scr = Screen(out=io.StringIO())
                scr.resize(size)
                overlay = Overlay("HELP", ["line %03d" % i for i in range(236)])
                for target in (0, 50, 1000):
                    overlay.scroll_by(target - overlay.scroll, page_rows=overlay.page_rows(scr))
                    scr.clear()
                    overlay.draw(scr)
                    dump = scr.dump_text()
                    start = overlay.scroll + 1
                    end = min(236, overlay.scroll + overlay.page_rows(scr))
                    self.assertIn("%d-%d/236" % (start, end), dump)
                    self.assertIn("PgUp/PgDn", dump)
                    self.assertIn("Esc close", dump)

    def test_log_shows_follow_state_and_how_to_resume_without_hiding_navigation(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = App(lambda: None, headless=True, size=size)
                self.addCleanup(app.scr.out.close)
                app.state.log.extend("Event %02d" % i for i in range(40))
                app.open_overlay("log")
                app.draw()
                self.assertIn("Following latest", app.scr.dump_text())
                self.assertIn("Event 39", app.scr.dump_text())

                app.handle_key("UP")
                app.draw()
                scroll = app.overlay.scroll
                app.state.log.append("Newest event")
                app.draw()
                dump = app.scr.dump_text()
                self.assertIn("Scroll paused · End to follow", dump)
                self.assertIn("PgUp/PgDn", dump)
                self.assertIn("Esc close", dump)
                self.assertEqual(app.overlay.scroll, scroll)
                self.assertNotIn("Newest event", dump)

                app.handle_key("END")
                app.draw()
                dump = app.scr.dump_text()
                self.assertIn("Following latest", dump)
                self.assertIn("Newest event", dump)
                self.assertNotIn("Scroll paused", dump)

    def test_empty_log_still_shows_follow_state(self):
        app = App(lambda: None, headless=True, size=(40, 12))
        self.addCleanup(app.scr.out.close)
        app.open_overlay("log")
        app.draw()
        self.assertIn("Following latest", app.scr.dump_text())
        self.assertIn("(empty)", app.scr.dump_text())


if __name__ == "__main__":
    unittest.main()
