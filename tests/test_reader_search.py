# SPDX-License-Identifier: GPL-3.0-or-later
"""Search the text the operator saw without sending it to the receiver."""
import unittest
from unittest.mock import patch

from hog import theme
from hog.app import App
from hog.engine import configure_start
from hog.mediatek import PROFILE as SNAPSHOT_PROFILE
from hog.radios import AC1200_MONITOR_PROFILE, AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE


class ReaderSearchTests(unittest.TestCase):
    def app(self, profile=C5_PROFILE, mode="LIVE", size=(40, 12)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, mode)
        return app

    @staticmethod
    def keys(app, *keys):
        for key in keys:
            app.handle_key("SPACE" if key == " " else key)
        app.draw()
        return app.scr.dump_text()

    def selected(self, app):
        x, y, w, h = app.overlay._frame
        return ["".join(ch for ch, fg, bg, bold in row[x + 1:x + w - 1]
                        if (fg, bg, bold) == (theme.SELECT_FG, theme.SELECT_BG, True))
                for row in app.scr.cells[y + 2:y + h - 2]]

    def test_find_is_local_to_help_and_log_on_every_receiver(self):
        for profile, mode in ((C5_PROFILE, "LIVE"), (AIOV2_PROFILE, "FM"),
                              (AC1200_PROFILE, "WIFI"), (AC1200_MONITOR_PROFILE, "BLE"),
                              (SNAPSHOT_PROFILE, "WIFI")):
            for key, kind in (("l", "log"), ("h", "help")):
                with self.subTest(profile=profile.key, panel=kind):
                    app = self.app(profile, mode)
                    self.keys(app, key)
                    panel = app.panel
                    text = self.keys(app, "/", *"q/h?", "ENTER", "TAB", "SHIFT-TAB")
                    self.assertIn("No matches", text)
                    self.assertIn("q/h?▏", text)
                    self.assertNotIn("PgUp/PgDn", text.splitlines()[-4])
                    self.assertIs(app.panel, panel)
                    self.keys(app, "ESC")
                    self.assertEqual(app.overlay_kind, kind)
                    self.keys(app, "ESC")
                    self.assertIsNone(app.panel)
                    self.assertFalse(app.quit)
                    self.assertTrue(app.engine.cmds.empty())

    def test_help_hit_tracks_its_column_and_highlights_across_wrapped_words(self):
        app = self.app()
        lines = ["Item %d" % i for i in range(60)]
        lines[46] = "x: Check the dial before looking for a radio."
        with patch("hog.helptext.context_lines", return_value=lines):
            self.keys(app, "h", "/", *"before LOOKING")
            for width, height in ((40, 12), (124, 27), (80, 24), (40, 12)):
                app.scr.resize((width, height))
                text = self.keys(app)
                self.assertIn("1/1", text)
                self.assertIn("x: Check", text)
                self.assertEqual("".join(self.selected(app)).replace(" ", ""), "beforelooking")
                self.assertEqual(app.panel._reading_column, int(width == 124))
            self.assertIn("before", self.selected(app))
            self.assertIn("looking", self.selected(app))
            self.assertIn("x: Check", self.keys(app, "ESC"))
            self.assertFalse(any(self.selected(app)))

    def test_match_order_within_one_line_and_across_reflow_and_edits(self):
        app = self.app()
        with patch("hog.helptext.context_lines", return_value=["Gain, gain.", "GAIN"]):
            self.assertIn("1/3", self.keys(app, "h", "/", *"gain"))
            for key, count, hit in (("ENTER", 2, "gain"), ("DOWN", 3, "GAIN"), ("TAB", 1, "Gain"),
                                    ("SHIFT-TAB", 3, "GAIN"), ("UP", 2, "gain")):
                self.assertIn(f"{count}/3", self.keys(app, key))
                self.assertIn(hit, self.selected(app))
            app.scr.resize((124, 27))
            self.assertIn("2/3", self.keys(app, "LEFT", "CTRL-L"))
            self.assertIn("gain", self.selected(app))
            self.assertIn("No matches", self.keys(app, "DELETE", "x"))
            self.assertIn("1/3", self.keys(app, "BACKSPACE", ("paste", b"n")))
            self.assertIn("Type to find", self.keys(app, "CTRL-U"))

    def test_log_freezes_the_displayed_events_and_end_resumes_after_search(self):
        app = self.app()
        app.state.log.extend(["12:00:00 UI: retry [1]", "retry [1]", "retry [1]"])
        self.keys(app, "l")
        frozen = app.panel.events
        app.state.log.extend("New arrival %d" % i for i in range(240))
        self.assertIn("3/3", self.keys(app, "/", *"RETRY [1]"))
        self.assertIn("1/3", self.keys(app, "ENTER"))
        self.assertEqual(app.panel.events, frozen)
        self.assertEqual(self.selected(app)[0], "retry [1]")
        self.assertIn("Scroll paused", self.keys(app, "ESC"))
        self.assertIn("New arrival 239", self.keys(app, "END"))
        self.assertFalse(app.overlay.user_scrolled)

    def test_height_only_resize_keeps_the_last_match_in_view(self):
        app = self.app()
        app.state.log.extend("Event %02d" % n for n in range(50))
        self.keys(app, "l", "/", *"49")
        for size in ((40, 30), (40, 12), (100, 27), (100, 12)):
            app.scr.resize(size)
            self.keys(app)
            self.assertIn("49", self.selected(app))

    def test_paste_is_atomic_and_a_long_search_keeps_the_caret_in_view(self):
        app = self.app()
        app.state.log.append("Kraków at 101.6 MHz")
        self.keys(app, "l", "/", ("paste", "Kraków".encode()))
        for invalid in (b"\xff", None, b"\nq", b"x" * 59, b"\x1b[A"):
            self.assertIn("1/1", self.keys(app, ("paste", invalid)))
            self.assertIn("Kraków", self.selected(app))
        self.keys(app, "CTRL-U", ("paste", b"x" * 64), *(["LEFT"] * 32))
        field = next(line for line in app.scr.dump_text().splitlines() if "▏" in line)
        self.assertEqual(field.count("…"), 2)
        self.assertIn("No matches", field)
        self.assertTrue(app.engine.cmds.empty())

    def test_clicking_find_and_back_does_not_close_the_parent_or_edit_its_query(self):
        app = self.app(size=(100, 27))
        self.keys(app, "F7", *"gain", "DOWN")
        parent, selected = app.panel, app.overlay.action
        header = self.keys(app, "F1").splitlines()[0]
        x = header.index("/ Find") + 1
        app._handle_mouse(0, x, 1, True)
        app._handle_mouse(0, x, 1, True)  # Do not type a second click.
        self.assertIn("Type to find", self.keys(app))
        header = self.keys(app, *"gain").splitlines()[0]
        x = header.index("Back") + 1
        app._handle_mouse(0, x, 1, True)
        app._handle_mouse(0, x, 1, True)
        self.assertEqual(app.overlay_kind, "help")
        self.keys(app, "ESC")
        self.assertIs(app.panel, parent)
        self.assertEqual(app.overlay.query, "gain")
        self.assertEqual(app.overlay.action, selected)
        self.assertTrue(app.engine.cmds.empty())


if __name__ == "__main__":
    unittest.main()
