# SPDX-License-Identifier: GPL-3.0-or-later
"""The SPECTRUMHOG mark: one bitmap, drawn at startup and in the About panel.

The badge's own copy of it and its start screen are in test_badge.py.
"""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from hog import actions, badge_canvas, logo, theme, widgets
from hog.app import App, VERSION
from hog.engine import configure_start
from hog.radios import AC1200_MONITOR_PROFILE, AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE
from hog.screen import Screen
from tools import make_logo

BLOCKS = {" ": (0, 0), "▄": (0, 1), "▀": (1, 0), "█": (1, 1)}


def unblock(rows):
    """The pixels a block of half-block text shows."""
    return np.array([[BLOCKS[char][half] for char in row] for row in rows for half in (0, 1)], dtype=np.uint8)


def mark_at(scr, x, y):
    """Whether the mark's cells start at (x, y) of the screen."""
    rows = logo.half_blocks()
    return all("".join(cell[0] for cell in scr.cells[y + i][x:x + logo.WIDTH]) == row for i, row in enumerate(rows))


def find_mark(scr):
    return next(((x, y) for y in range(scr.h - len(logo.half_blocks()) + 1)
                 for x in range(scr.w - logo.WIDTH + 1) if mark_at(scr, x, y)), None)


class MarkTests(unittest.TestCase):
    def test_the_bitmap_is_two_tones_in_a_rectangle_with_a_blank_margin(self):
        self.assertEqual((logo.WIDTH, logo.HEIGHT), (32, 24))
        self.assertTrue(all(len(row) == logo.WIDTH and set(row) <= set("#.") for row in logo.ROWS))
        art = logo.pixels()
        self.assertEqual(art.shape, (24, 32))
        self.assertEqual(set(np.unique(art)), {0, 1})
        self.assertFalse(art[0].any() or art[-1].any())                    # a row to spare above and below
        self.assertTrue(art[:, 0].any() and art[:, -1].any())              # and none wasted at the sides

    def test_the_bristles_are_separate_bars_of_different_heights(self):
        art = logo.pixels()
        back = next(row for row in range(logo.HEIGHT) if art[row, 4:21].all())   # the first row of the hog's back
        columns = art[:back, :19].any(axis=0)
        starts = [x for x in range(1, 19) if columns[x] and not columns[x - 1] and x > 3]
        self.assertEqual(len(starts), 5)
        heights = [int(art[:back, x].sum()) for x in starts]
        self.assertEqual(len(set(heights)), 5)                             # a spectrum, not a comb
        for x in starts:                                                   # two pixels wide, a pixel apart
            self.assertTrue(np.array_equal(art[:back, x], art[:back, x + 1]))
            self.assertFalse(art[:back - 1, x + 2].any())

    def test_scaling_repeats_each_pixel(self):
        big = logo.pixels(3)
        self.assertEqual(big.shape, (72, 96))
        self.assertTrue(np.array_equal(big[::3, ::3], logo.pixels()))
        self.assertTrue(np.array_equal(big[1::3, 2::3], logo.pixels()))

    def test_half_blocks_show_the_same_pixels_two_to_a_cell(self):
        rows = logo.half_blocks()
        self.assertEqual(len(rows), 11)
        self.assertTrue(all(len(row) == logo.WIDTH and set(row) <= set(BLOCKS) for row in rows))
        self.assertTrue(np.array_equal(unblock(rows), logo.pixels()[1:23]))
        self.assertTrue(set(rows[0]) > {" "} and set(rows[-1]) > {" "})   # no blank row kept

    def test_the_launcher_icon_is_the_mark_on_a_dark_tile(self):
        icon = logo.icon()
        self.assertEqual(icon.shape, (52, 52))
        self.assertTrue(icon[:2].all() and icon[-2:].all() and icon[:, :2].all() and icon[:, -2:].all())
        mark = logo.pixels()[1:23]
        top, left = (52 - len(mark)) // 2, (52 - logo.WIDTH) // 2
        self.assertTrue(np.array_equal(icon[top:top + len(mark), left:left + logo.WIDTH], mark))
        inside = icon[2:-2, 2:-2].copy()
        inside[top - 2:top - 2 + len(mark), left - 2:left - 2 + logo.WIDTH] = 0
        self.assertEqual(int(inside.sum()), 4)                             # the four cut corners, nothing else

    def test_the_icon_file_is_the_one_the_tool_writes(self):
        self.assertEqual(make_logo.ICON.read_bytes(), make_logo.icon_png())
        self.assertEqual(make_logo.ICON.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(make_logo.main(["--check"]), 0)
        self.assertIn("matches the mark", said.getvalue())

    def test_the_tool_writes_the_icon_and_a_picture_and_notices_a_stale_icon(self):
        with tempfile.TemporaryDirectory() as folder:
            icon, picture = Path(folder) / "icon.png", Path(folder) / "mark.png"
            with patch.object(make_logo, "ICON", icon), contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual(make_logo.main(["--check"]), 1)           # no file yet
                self.assertFalse(icon.exists())
                self.assertEqual(make_logo.main(["--png", str(picture), "--scale", "3"]), 0)
                self.assertEqual(icon.read_bytes(), make_logo.icon_png())
                self.assertEqual(picture.read_bytes(), badge_canvas.png(logo.pixels(), 3))
                self.assertEqual(make_logo.main(["--check"]), 0)
                icon.write_bytes(icon.read_bytes()[:-1])
                self.assertEqual(make_logo.main(["--check"]), 1)
            self.assertIn("run tools/make_logo.py", said.getvalue())
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                make_logo.main(["--scale", "0"])


class MarkLinesTests(unittest.TestCase):
    TEXT = [("SPECTRUMHOG", (1, 2, 3)), "A sentence long enough to need more than one line in a narrow column of text.",
            "", "Receiver  one", "          two with a name that is rather long indeed"]

    def texts(self, lines):
        return ["".join(text for text, _ in widgets._line_segments(line)) for line in lines]

    def test_a_wide_panel_has_the_text_beside_the_mark(self):
        lines = widgets.mark_lines(self.TEXT, 90)
        mark = logo.half_blocks()
        self.assertEqual(len(lines), len(mark))                            # the mark is the taller of the two
        self.assertEqual([line[0][0] for line in lines], list(mark))
        self.assertTrue(all(line[0][1] == theme.OVERLAY_FG for line in lines))
        words = [line[1][0] for line in lines]
        self.assertTrue(all(len(text) <= 2 + 44 for text in words))
        shown = [text[2:] for text in words if text.strip()]
        self.assertEqual(shown[0], "SPECTRUMHOG")
        self.assertEqual(shown[1:3], ["A sentence long enough to need more than one",
                                      "line in a narrow column of text."])
        self.assertEqual(shown[-2:], ["          two with a name that is rather", "          long indeed"])
        self.assertEqual(next(line[1][1] for line in lines if "SPECTRUMHOG" in line[1][0]), (1, 2, 3))
        # Five lines of text against eleven of the mark: the text is centred on it.
        first = next(index for index, text in enumerate(words) if text.strip())
        last = max(index for index, text in enumerate(words) if text.strip())
        self.assertLessEqual(abs(first - (len(words) - 1 - last)), 1)

    def test_the_text_column_narrows_before_the_mark_moves_above_it(self):
        self.assertIsInstance(widgets.mark_lines(self.TEXT, logo.WIDTH + 2 + 36)[0], list)      # still beside
        stacked = widgets.mark_lines(self.TEXT, logo.WIDTH + 2 + 35)
        texts = self.texts(stacked)
        mark = logo.half_blocks()
        left = (logo.WIDTH + 2 + 35 - logo.WIDTH) // 2
        self.assertEqual(texts[:len(mark)], [" " * left + row for row in mark])                  # centred above
        self.assertEqual(texts[len(mark):len(mark) + 2], ["", "SPECTRUMHOG"])
        self.assertTrue(all(len(text) <= logo.WIDTH + 2 + 35 for text in texts))

    def test_a_panel_narrower_than_the_mark_has_the_text_alone(self):
        lines = widgets.mark_lines(self.TEXT, 30)
        texts = self.texts(lines)
        self.assertEqual(texts[0], "SPECTRUMHOG")
        self.assertTrue(all(len(text) <= 30 for text in texts))
        self.assertFalse(any(set(text) & set("▄▀█") for text in texts))

    def test_the_longer_text_sets_the_height_and_the_mark_is_centred_on_it(self):
        text = ["line %d" % index for index in range(15)]
        lines = widgets.mark_lines(text, 90)
        self.assertEqual(len(lines), 15)
        art = [line[0][0] for line in lines]
        self.assertEqual(art[2:13], list(logo.half_blocks()))
        self.assertTrue(all(row == " " * logo.WIDTH for row in art[:2] + art[13:]))


class SplashTests(unittest.TestCase):
    def app(self, size, profile=AIOV2_PROFILE):
        app = App(lambda: None, demo=True, size=size, headless=True)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, "LIVE" if "LIVE" in profile.modes else profile.modes[0])
        app.scr.flush = lambda force=False: None
        return app

    def rows_with(self, app, text):
        return [y for y, row in enumerate(app.scr.dump_text().splitlines()) if text in row]

    def test_the_mark_stands_centred_over_the_name(self):
        for size in ((128, 32), (124, 27), (100, 24), (80, 24)):
            with self.subTest(size=size):
                app = self.app(size)
                app.splash()
                x, y = find_mark(app.scr)
                self.assertEqual(x, (size[0] - logo.WIDTH) // 2)
                name_top = y + 11 + 1                                      # one row between mark and name
                name = theme.LOGO if size[0] >= len(theme.LOGO[0]) + 2 else theme.LOGO_SMALL
                dump = app.scr.dump_text().splitlines()
                self.assertIn(name[0].strip(), dump[name_top])
                self.assertEqual(dump[name_top - 1].strip(), "")
                self.assertEqual(self.rows_with(app, "spectrum hog for the uConsole"), [name_top + 7])
                self.assertEqual(self.rows_with(app, "demo radio, no hardware"), [name_top + 9])
                # The whole block is centred and inside the screen.
                self.assertLessEqual(abs(y - (size[1] - 1 - (name_top + 9))), 1)
                self.assertGreaterEqual(y, 1)
                colours = {cell[1] for row in app.scr.cells[y:y + 11] for cell in row[x:x + logo.WIDTH]
                           if cell[0] != " "}
                self.assertEqual(colours, {theme.TEXT})                    # one ink: the mark is two tones

    def test_a_screen_without_the_rows_or_columns_keeps_the_name_alone(self):
        for size in ((124, 23), (60, 20), (40, 12), (33, 30)):
            with self.subTest(size=size):
                app = self.app(size)
                app.splash()
                if size[0] >= 40:
                    self.assertIsNone(find_mark(app.scr))
                    self.assertEqual(self.rows_with(app, "demo radio, no hardware"), [size[1] // 2 + 4])
                self.assertEqual(len(app.scr.cells), size[1])
                self.assertTrue(all(len(row) == size[0] for row in app.scr.cells))

    def test_the_splash_names_each_receiver(self):
        for profile, name in ((AIOV2_PROFILE, "AIO v2 RTL-SDR"), (C5_PROFILE, "XIAO ESP32-C5 radio"),
                              (AC1200_PROFILE, "HackerGadgets AC1200 Wi-Fi")):
            with self.subTest(receiver=profile.key):
                app = self.app((124, 27), profile)
                app.splash()
                self.assertIn("%s  ·  v%s" % (name, VERSION), app.scr.dump_text())


class AboutPanelTests(unittest.TestCase):
    def app(self, size=(124, 27), profile=AIOV2_PROFILE, mode="LIVE", others=()):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, mode)
        app.state.connected = True
        app.state.receiver_profiles = (profile, *others) if others else ()
        return app

    def about(self, **options):
        app = self.app(**options)
        app.handle_key("F4")
        app.draw()
        return app

    def test_f4_opens_the_panel_with_the_mark_beside_what_the_session_is(self):
        app = self.about(others=(C5_PROFILE, AC1200_MONITOR_PROFILE))
        self.assertEqual(app.overlay_kind, "about")
        text = app.scr.dump_text()
        self.assertIn(" ABOUT ", text)
        x, y = find_mark(app.scr)
        rows = text.splitlines()
        beside = [row[x + logo.WIDTH:] for row in rows[y:y + 11]]
        self.assertTrue(any("SPECTRUMHOG %s" % VERSION in row for row in beside))
        self.assertTrue(any("A spectrum analyser and Wi-Fi survey" in row for row in beside))
        self.assertTrue(any("Receiver  AIO v2 RTL-SDR" in row for row in beside))
        self.assertTrue(any("Also      XIAO ESP32-C5 radio" in row for row in beside))
        self.assertTrue(any("          HackerGadgets AC1200 Wi-Fi" in row for row in beside))
        self.assertTrue(any("Theme     %s" % theme.label() in row for row in beside))
        self.assertTrue(any("GPL-3.0-or-later (LICENSE, NOTICE)" in row for row in beside))
        self.assertNotIn("Rows ", text)                                    # one page: nothing to scroll
        self.assertIn("Esc close", text)
        self.assertTrue(app.engine.cmds.empty())                           # looking at it changes nothing

    def test_one_receiver_has_no_others_to_list(self):
        app = self.about()
        text = app.scr.dump_text()
        self.assertIn("Receiver  AIO v2 RTL-SDR", text)
        self.assertNotIn("Also", text)

    def test_the_mark_is_drawn_in_the_overlays_own_colours(self):
        app = self.about()
        x, y = find_mark(app.scr)
        cells = [cell for row in app.scr.cells[y:y + 11] for cell in row[x:x + logo.WIDTH]]
        self.assertEqual({cell[1] for cell in cells if cell[0] != " "}, {theme.OVERLAY_FG})
        self.assertEqual({cell[2] for cell in cells}, {theme.OVERLAY_BG})

    def test_a_theme_change_repaints_the_open_panel(self):
        app = self.about()
        self.addCleanup(theme.apply, theme.current)
        before = theme.OVERLAY_FG
        app.handle_key("F9")
        app.draw()
        self.assertNotEqual(theme.OVERLAY_FG, before)
        x, y = find_mark(app.scr)
        colours = {cell[1] for row in app.scr.cells[y:y + 11] for cell in row[x:x + logo.WIDTH] if cell[0] != " "}
        self.assertEqual(colours, {theme.OVERLAY_FG})
        self.assertIn("Theme     %s" % theme.label(), app.scr.dump_text())

    def test_narrower_screens_put_the_mark_above_the_text_then_drop_it(self):
        app = self.about(size=(80, 24))
        x, y = find_mark(app.scr)
        self.assertIn("SPECTRUMHOG %s" % VERSION, app.scr.dump_text().splitlines()[y][x + logo.WIDTH:])
        app = self.about(size=(60, 20))
        x, y = find_mark(app.scr)
        self.assertEqual(app.scr.dump_text().splitlines()[y][x + logo.WIDTH:].strip("░█║ "), "")
        self.assertIn("Rows 1-", app.scr.dump_text())                      # the text follows, a page down
        app.handle_key("END")
        app.draw()
        self.assertIn("GPL-3.0-or-later (LICENSE, NOTICE)", app.scr.dump_text())
        app = self.about(size=(40, 12))
        self.assertIsNone(find_mark(app.scr))
        text = app.scr.dump_text()
        self.assertIn("SPECTRUMHOG %s" % VERSION, text)
        self.assertIn("A spectrum analyser and Wi-Fi", text)
        self.assertNotIn("survey terminal for the ClockworkPi", text.splitlines()[5])   # wrapped, not cut

    def test_it_closes_like_the_other_reading_panels_and_keeps_help_one_key_away(self):
        for key in ("ESC", "q", "ENTER"):
            with self.subTest(key=key):
                app = self.about()
                app.handle_key(key)
                self.assertIsNone(app.panel)
                self.assertFalse(app.quit)
        app = self.about()
        about = app.panel
        app.handle_key("h")
        self.assertEqual(app.overlay_kind, "help")
        app.handle_key("ESC")
        self.assertIs(app.panel, about)
        app.handle_key("F4")                                               # not a toggle, and not a second panel
        self.assertIs(app.panel, about)
        app.handle_key("F10")
        self.assertTrue(app.quit)

    def test_it_is_the_last_action_of_the_session_group_on_every_receiver(self):
        for profile, mode in ((AIOV2_PROFILE, "LIVE"), (AIOV2_PROFILE, "ADSB"), (AIOV2_PROFILE, "FM"),
                              (C5_PROFILE, "PANO"), (C5_PROFILE, "BLE"), (AC1200_PROFILE, "WIFI"),
                              (AC1200_MONITOR_PROFILE, "WIFI")):
            with self.subTest(receiver=profile.key, mode=mode):
                app = self.app(profile=profile, mode=mode)
                session = dict(app._feature_groups())["Session"]
                self.assertEqual((session[-1].key, session[-1].label), ("F4", "About SPECTRUMHOG"))
                app.handle_key("F4")
                self.assertEqual(app.overlay_kind, "about")
                app.draw()
                self.assertIn("SPECTRUMHOG %s" % VERSION, app.scr.dump_text())

    def test_the_menu_runs_it_and_the_panel_survives_a_receiver_switch(self):
        app = self.app(others=(C5_PROFILE,))
        app.handle_key("/")
        menu = app.overlay
        menu.change_group(next(index for index, (name, _) in enumerate(menu.groups) if name == "Session") - menu.group)
        app.handle_key("END")
        self.assertEqual(menu.action.key, "F4")
        app.handle_key("ENTER")
        self.assertEqual(app.overlay_kind, "about")
        app.state.profile = C5_PROFILE                                     # F3 from another head, say
        configure_start(app.state, C5_PROFILE.default_band, "LIVE")
        app.draw()
        self.assertEqual(app.overlay_kind, "about")
        self.assertIn("Receiver  XIAO ESP32-C5 radio", app.scr.dump_text())
        self.assertIn("Also      AIO v2 RTL-SDR", app.scr.dump_text())

    def test_the_keyboard_reference_lists_the_key_and_the_panel(self):
        from hog.key_reference import markdown
        for receiver in ("c5", "aiov2", "ac1200", "aiov2-wifi"):
            with self.subTest(receiver=receiver):
                rows = [row for row in markdown(receiver).splitlines() if "`F4`" in row]
                self.assertEqual(len(rows), 1)
                self.assertIn("About SPECTRUMHOG", rows[0])
                close = next(row for row in markdown(receiver).splitlines() if "`ESC` / `q` | Close panel" in row)
                self.assertIn("about", close.split("|")[1])

    def test_the_key_is_not_taken_inside_other_panels_or_frequency_entry(self):
        app = self.app()
        app.handle_key("l")
        app.handle_key("F4")
        self.assertEqual(app.overlay_kind, "log")
        app.handle_key("ESC")
        app.handle_key("f")
        app.handle_key("F4")
        self.assertIsNotNone(app.tune_entry)
        self.assertIsNone(app.panel)
        self.assertIsNone(actions.resolve(actions.snapshot(app, owner="log"), "F4"))


class DrawMarkTests(unittest.TestCase):
    def test_draw_mark_keeps_the_background_under_it_and_reports_its_height(self):
        out = io.StringIO()
        scr = Screen(out)
        scr.resize((40, 14))
        scr.fill(0, 0, 40, 14, " ", theme.TEXT, (9, 9, 9))
        self.assertEqual(widgets.draw_mark(scr, 3, 1, fg=(200, 100, 50)), 11)
        self.assertTrue(mark_at(scr, 3, 1))
        cells = [cell for row in scr.cells[1:12] for cell in row[3:3 + logo.WIDTH]]
        self.assertEqual({cell[2] for cell in cells}, {(9, 9, 9)})
        self.assertEqual({cell[1] for cell in cells}, {(200, 100, 50)})
        widgets.draw_mark(scr, 30, 10)                                     # off two edges: clipped, no error
        self.assertEqual(len(scr.cells), 14)


if __name__ == "__main__":
    unittest.main()
