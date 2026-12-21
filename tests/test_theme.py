# SPDX-License-Identifier: GPL-3.0-or-later
"""Colour themes: complete palettes, a switch that leaves no old colour on screen, a remembered choice."""
import ast
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from hog import actions, aircraft_map, theme
from hog.__main__ import main
from hog.app import App
from hog.engine import State
from hog.mediatek import PROFILE as MEDIATEK_PROFILE
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE
from tools import ui_audit

ROOT = Path(__file__).resolve().parents[1]
READABLE = (
    ("TEXT", "BG"), ("DIM", "BG"), ("DIM", "OVERLAY_BG"), ("LABEL", "BG"), ("VALUE", "BG"), ("WARN", "BG"),
    ("ALERT", "BG"), ("TITLE", "BG"), ("MENU_FG", "MENU_BG"), ("MENU_FG", "OVERLAY_BG"), ("MENU_HOT", "MENU_BG"),
    ("CYAN", "MENU_BG"), ("STATUS_FG", "STATUS_BG"), ("SELECT_FG", "SELECT_BG"), ("OVERLAY_FG", "OVERLAY_BG"),
    ("OVERLAY_FG", "MENU_BG"), ("OVERLAY_TITLE", "OVERLAY_BG"), ("OVERLAY_TITLE", "MENU_BG"),
    ("BLACK", "YELLOW"), ("BLACK", "CURSOR"), ("BLACK", "CYAN"),
    ("BLUE", "BG"), ("PURPLE", "BG"), ("BLACK", "BLUE"), ("BLACK", "PURPLE"),
    ("DIM", "MENU_BG"), ("MENU_HOT", "OVERLAY_BG"), ("MAP_WATER_LABEL", "BG"),
)


def palette_colours(palette):
    """Every colour a frame of this theme can contain without blending."""
    return ({palette[name] for name in theme.COLOURS}
            | set(theme.gradient(palette["WATERFALL_STOPS"], steps=48))
            | set(theme.gradient(palette["TRACE_STOPS"], steps=24)))


class ThemeCase(unittest.TestCase):
    def setUp(self):
        theme.apply(theme.DEFAULT)
        self.addCleanup(theme.apply, theme.DEFAULT)

    def app(self, size=(100, 30)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        return app

    def config_home(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        environment = mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": directory.name})
        environment.start()
        self.addCleanup(environment.stop)
        return Path(directory.name)


class PaletteTests(ThemeCase):
    def test_warhog_is_the_default_and_an_import_already_has_its_colours(self):
        self.assertEqual((theme.DEFAULT, theme.NAMES), ("warhog", ("warhog", "dos-cyan", "neon", "grayscale")))
        # A fresh interpreter, so no earlier test has applied a theme.
        code = ("from hog import theme; import sys; "
                "sys.exit(0 if (theme.current, theme.CYAN, theme.BG, theme.WATERFALL[-1], theme.TRACE_LUT[0]) == "
                "('warhog', theme.WARHOG['CYAN'], theme.WARHOG['BG'], "
                "theme.WARHOG['WATERFALL_STOPS'][-1][1], theme.WARHOG['TRACE_STOPS'][0][1]) else 1)")
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parent.parent)
        self.assertEqual(result.returncode, 0)

    def test_every_theme_defines_every_slot(self):
        self.assertEqual(theme.NAMES[0], theme.DEFAULT)
        self.assertIn("dos-cyan", theme.NAMES)
        for name, (label, palette) in theme.THEMES.items():
            with self.subTest(theme=name):
                self.assertTrue(label.strip())
                self.assertEqual(set(palette), set(theme.COLOURS + theme.GRADIENTS))
                for slot in theme.COLOURS:
                    colour = palette[slot]
                    self.assertIsInstance(colour, tuple, slot)
                    self.assertEqual(len(colour), 3, slot)
                    self.assertTrue(all(type(part) is int and 0 <= part <= 255 for part in colour), slot)
                for slot in theme.GRADIENTS:
                    positions = [position for position, _ in palette[slot]]
                    self.assertEqual((positions[0], positions[-1]), (0.0, 1.0), slot)
                    self.assertEqual(positions, sorted(set(positions)), slot)

    def test_dos_cyan_is_dimmer_than_neon_and_built_on_ega_cyan(self):
        dos = theme.DOS_CYAN
        self.assertEqual(dos["CYAN"], (0, 170, 170))
        self.assertEqual((dos["BORDER"], dos["LABEL"]), (dos["CYAN"], dos["CYAN"]))
        self.assertEqual((dos["STATUS_FG"], dos["SELECT_FG"]), ((0, 0, 0), (0, 0, 0)))
        for slot in ("CYAN", "MAGENTA", "PINK", "LIME", "YELLOW", "ORANGE", "ALERT"):
            with self.subTest(slot=slot):    # each accent is less saturated and less bright
                self.assertLess(max(dos[slot]) - min(dos[slot]), max(theme.NEON[slot]) - min(theme.NEON[slot]))
                self.assertLess(max(dos[slot]), max(theme.NEON[slot]))
        for slot in ("WHITE", "TEXT", "OVERLAY_FG"):
            self.assertLess(max(dos[slot]), max(theme.NEON[slot]), slot)

    def test_grayscale_has_no_hue_and_its_ramps_brighten(self):
        palette = theme.GRAYSCALE
        self.assertEqual((theme.THEMES["grayscale"][0], theme.NAMES[-1]), ("Grayscale", "grayscale"))
        for slot in theme.COLOURS:
            red, green, blue = palette[slot]
            self.assertEqual((red, green), (green, blue), slot)
        for slot in theme.GRADIENTS:
            greys = [colour[0] for _, colour in palette[slot]]
            self.assertEqual(greys, sorted(greys), slot)
            self.assertLess(greys[0], greys[-1], slot)
            for _, colour in palette[slot]:
                self.assertEqual(colour[0], colour[1])
                self.assertEqual(colour[1], colour[2])
        theme.apply("grayscale")
        self.assertEqual(theme.WATERFALL, theme.gradient(palette["WATERFALL_STOPS"], steps=48))
        self.assertTrue(all(colour[0] == colour[1] == colour[2] for colour in theme.WATERFALL))
        self.assertNotEqual(theme.BG, theme.NEON["BG"])

    def test_text_pairs_are_readable_in_every_theme(self):
        for name, (_, palette) in theme.THEMES.items():
            for fg, bg in READABLE:
                with self.subTest(theme=name, fg=fg, bg=bg):
                    self.assertGreaterEqual(ui_audit.contrast_ratio(palette[fg], palette[bg]), 4.5)

    def test_map_inks_are_distinct_colours(self):
        # The map picks a cell's ink by colour identity, and BG means "no pixel".
        slots = ("MAP_COVERAGE", "MAP_BORDER", "MAP_RIVER", "MAP_LAKE", "MAP_COAST", "MAP_TRAIL",
                 "DIM", "PURPLE", "GRID", "BG")
        for name, (_, palette) in theme.THEMES.items():
            with self.subTest(theme=name):
                self.assertEqual(len({palette[slot] for slot in slots}), len(slots))

    def test_apply_rebinds_colours_gradients_and_notifies(self):
        calls = []
        theme.on_change(lambda: calls.append(theme.current))
        self.addCleanup(theme._listeners.pop)
        theme.apply("dos-cyan")
        self.assertEqual((theme.current, theme.label(), calls), ("dos-cyan", "DOS cyan", ["dos-cyan"]))
        for slot in theme.COLOURS + theme.GRADIENTS:
            self.assertEqual(getattr(theme, slot), theme.DOS_CYAN[slot], slot)
        self.assertEqual(theme.WATERFALL, theme.gradient(theme.DOS_CYAN["WATERFALL_STOPS"], steps=48))
        self.assertEqual(theme.TRACE_LUT, theme.gradient(theme.DOS_CYAN["TRACE_STOPS"], steps=24))
        theme.apply("neon")
        self.assertEqual((theme.CYAN, theme.WATERFALL[-1], theme.label()), ((0, 240, 255), (255, 255, 255), "Neon"))
        with self.assertRaises(KeyError):
            theme.apply("amber")
        self.assertEqual(theme.current, "neon")

    def test_following_visits_every_theme_and_wraps(self):
        seen, name = [], theme.DEFAULT
        for _ in theme.NAMES:
            name = theme.following(name)
            seen.append(name)
        self.assertEqual(sorted(seen), sorted(theme.NAMES))
        self.assertEqual(seen[-1], theme.DEFAULT)
        self.assertEqual(theme.following(), theme.NAMES[1])

    def test_nothing_keeps_a_colour_from_import_time(self):
        themed = set(theme.COLOURS + theme.GRADIENTS) | {"WATERFALL", "TRACE_LUT"}

        def colours(node):
            return sorted({"%s (line %d)" % (item.attr, item.lineno) for item in ast.walk(node)
                           if isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name)
                           and item.value.id == "theme" and item.attr in themed})

        def scan(body, path, found):
            for statement in body:
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    arguments = statement.args
                    parts = arguments.defaults + [item for item in arguments.kw_defaults if item is not None]
                    for part in parts + statement.decorator_list:
                        found += ["%s: default of %s(): %s" % (path.name, statement.name, name)
                                  for name in colours(part)]
                elif isinstance(statement, ast.ClassDef):
                    scan(statement.body, path, found)
                else:
                    found += ["%s: import-time %s" % (path.name, name) for name in colours(statement)]

        found = []
        for path in sorted((ROOT / "hog").glob("*.py")) + [ROOT / "tools" / "ui_audit.py"]:
            if path.name != "theme.py":
                scan(ast.parse(path.read_text()).body, path, found)
        self.assertEqual(found, [])


class SwitchTests(ThemeCase):
    def test_f9_is_the_theme_control_in_every_context(self):
        for profile in (C5_PROFILE, AIOV2_PROFILE, AC1200_PROFILE, MEDIATEK_PROFILE):
            for mode in profile.modes:
                for owner in ("main", "frequency", "airband", "vtx", "features", *actions.ORDINARY_PANELS):
                    with self.subTest(profile=profile.key, mode=mode, owner=owner):
                        action = actions.resolve(actions.Snapshot(profile, mode, owner), "F9")
                        self.assertEqual(action.identity, "display.theme")
        self.assertIn("display.theme", actions.GLOBAL_IDENTITIES)

    def test_help_lists_the_theme_key_and_the_feature_menu_stays_as_audited(self):
        from hog import helptext
        for profile in (C5_PROFILE, AIOV2_PROFILE, AC1200_PROFILE, MEDIATEK_PROFILE):
            for mode in profile.modes:
                with self.subTest(profile=profile.key, mode=mode):
                    context = actions.Snapshot(profile, mode)
                    listed = [item.identity for _, items in actions.feature_groups(context) for item in items]
                    self.assertNotIn("display.theme", listed)   # a global key, like redraw and quit
                    self.assertIn("WarHog, DOS cyan, Neon, Grayscale", actions.resolve(context, "F9").explain(context))
                    lines = [line for line in helptext.control_lines(context) if isinstance(line, str)]
                    self.assertEqual(sum(line.startswith("F9: Next colour theme.") for line in lines), 1)

    def test_f9_switches_without_resize_receiver_wait_state_lock_or_commands(self):
        for profile, mode in ((C5_PROFILE, "LIVE"), (AIOV2_PROFILE, "FM"),
                              (AC1200_PROFILE, "WIFI"), (MEDIATEK_PROFILE, "WIFI")):
            for owner in (None, "help", "features"):
                with self.subTest(profile=profile.key, owner=owner):
                    theme.apply("neon")
                    app = self.app((30, 8))
                    app.state.profile = profile
                    app.state.band, app.state.mode = profile.default_band, mode
                    if owner:
                        app.open_overlay(owner)
                    panel = app.panel
                    app.tune_entry, app.tune_cursor = "121.5", 2
                    app.scr.put(0, 0, "cached frame")
                    app.scr.flush()
                    request = threading.Event()
                    app._receiver_request = request
                    app._receiver_keys.extend(("f", "9"))
                    commands = list(app.engine.cmds.queue)
                    log = list(app.state.log)
                    with mock.patch.object(app, "_apply_resize", side_effect=AssertionError("resize ran")), \
                            mock.patch.object(app, "_drain_receiver_keys", side_effect=AssertionError("queue drained")), \
                            mock.patch.object(app, "lock") as state_lock, \
                            mock.patch.object(app.engine, "lock") as engine_lock:
                        state_lock.__enter__.side_effect = AssertionError("state lock acquired")
                        engine_lock.__enter__.side_effect = AssertionError("state lock acquired")
                        app.handle_key("F9")
                        self.assertEqual((theme.current, app.toast), ("grayscale", "Theme: Grayscale"))
                        self.assertEqual(app.scr.prev, [])
                        app.handle_key("F9")
                        self.assertEqual((theme.current, app.toast), ("warhog", "Theme: WarHog"))
                        app.handle_key("F9")
                        self.assertEqual((theme.current, app.toast), ("dos-cyan", "Theme: DOS cyan"))
                        app.handle_key("F9")
                    self.assertEqual((theme.current, app.toast), ("neon", "Theme: Neon"))
                    self.assertIs(app.panel, panel)
                    self.assertEqual((app.tune_entry, app.tune_cursor), ("121.5", 2))
                    self.assertIs(app._receiver_request, request)
                    self.assertEqual(list(app._receiver_keys), ["f", "9"])
                    self.assertEqual(list(app.engine.cmds.queue), commands)
                    self.assertEqual(list(app.state.log), log)
                    self.assertFalse(app.quit)

    def test_a_switch_leaves_no_colour_of_the_previous_theme_on_any_screen(self):
        # Every view and panel of the offline audit, opened in one theme and
        # switched while it is on screen: a colour kept from import time, or
        # from the moment a panel opened, would still be the old one.
        old = palette_colours(theme.NEON) - palette_colours(theme.GRAYSCALE)
        names = {theme.NEON[slot]: slot for slot in reversed(theme.COLOURS)}
        size = (124, 31)
        before = os.getcwd()
        scratch = tempfile.TemporaryDirectory(prefix="hog-theme-")
        self.addCleanup(scratch.cleanup)
        os.chdir(scratch.name)                # a key that saves must not write into ./captures
        self.addCleanup(os.chdir, before)
        stale = {}
        for scenario in ui_audit.scenarios():
            theme.apply("neon")
            app = ui_audit.make(scenario.kind, size)
            try:
                app.draw()
                for step in scenario.steps:
                    ui_audit.apply_step(app, step)
                app.draw()
                app.handle_key("F9")
                self.assertEqual(theme.current, "grayscale")
                app.draw()
                for row in app.scr.cells:
                    for glyph, fg, bg, _bold in row:
                        for colour in ((fg,) if glyph != " " else ()) + (bg,):
                            if colour in old:
                                stale.setdefault(names.get(colour, colour), ui_audit.scenario_name(scenario))
            finally:
                app.scr.out.close()
        self.assertEqual(stale, {})

    def test_map_caches_are_rebuilt_for_the_new_theme(self):
        theme.apply("neon")
        ink, cell_px = (200, 200, 200), (10, 22)

        def arrow():
            _, image = aircraft_map._overlay_plane((40, 40), 0.5, 60, 30, frozenset(), cell_px, ink)
            return image[-1]

        neon = arrow()
        aircraft_map._pixel_cell(theme.MAP_COAST, theme.BG, theme.BG, theme.BG)
        self.assertEqual(aircraft_map._ink_priority()[theme.MAP_COVERAGE], 1)
        theme.apply("dos-cyan")
        for cache in (aircraft_map._ink_priority, aircraft_map._overlay_payload, aircraft_map._pixel_cell,
                      aircraft_map._geography_raster, aircraft_map._geography_pixels):
            self.assertEqual(cache.cache_info().currsize, 0)
        self.assertNotEqual(arrow(), neon)    # the arrow's edge blends into the new background
        self.assertEqual(aircraft_map._ink_priority()[theme.DOS_CYAN["MAP_COVERAGE"]], 1)
        self.assertEqual(aircraft_map._pixel_cell(theme.MAP_COAST, theme.BG, theme.BG, theme.BG)[1],
                         theme.DOS_CYAN["MAP_COAST"])


class RememberTests(ThemeCase):
    def test_saved_path_follows_an_absolute_xdg_config_home_only(self):
        home = self.config_home()
        self.assertEqual(theme.saved_path(), home / "spectrumhog" / "theme")
        with mock.patch.dict("os.environ", {"XDG_CONFIG_HOME": "relative/config"}):
            self.assertEqual(theme.saved_path(), Path.home() / ".config" / "spectrumhog" / "theme")

    def test_saved_choice_round_trips_and_rejects_unknown_names(self):
        path = self.config_home() / "spectrumhog" / "theme"
        self.assertIsNone(theme.read_saved())
        theme.write_saved("dos-cyan")
        self.assertEqual(path.read_text(), "dos-cyan\n")
        self.assertEqual((theme.read_saved(), theme.read_saved(path)), ("dos-cyan", "dos-cyan"))
        for text in ("", "amber\n", "neon dos-cyan", "\xff\xfe", "x" * 4096):
            with self.subTest(text=text[:16]):
                path.write_text(text, encoding="latin-1")
                self.assertIsNone(theme.read_saved())
        path.write_text("  neon \n")
        self.assertEqual(theme.read_saved(), "neon")
        path.unlink()
        path.mkdir()
        self.assertIsNone(theme.read_saved())

    def test_app_writes_the_choice_only_where_the_cli_pointed_it(self):
        home = self.config_home()
        app = self.app()
        self.assertIsNone(app.theme_path)
        app.handle_key("F9")
        self.assertEqual((theme.current, list(home.iterdir())), ("dos-cyan", []))
        app.theme_path = home / "spectrumhog" / "theme"
        app.handle_key("F9")
        self.assertEqual((theme.current, app.theme_path.read_text(), app.toast),
                         ("neon", "neon\n", "Theme: Neon"))

    def test_a_failed_save_still_switches_and_says_so(self):
        home = self.config_home()
        (home / "spectrumhog").write_text("a file where the directory belongs")
        app = self.app()
        app.theme_path = home / "spectrumhog" / "theme"
        app.handle_key("F9")
        self.assertEqual(theme.current, "dos-cyan")
        self.assertRegex(app.toast, r"^Theme: DOS cyan \(not saved: .+\)$")
        self.assertEqual((home / "spectrumhog").read_text(), "a file where the directory belongs")


class LaunchTests(ThemeCase):
    def run_main(self, *arguments, tty=False):
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app) as make_app, \
                mock.patch("sys.stdin.isatty", return_value=tty), \
                mock.patch("sys.stdout.isatty", return_value=tty):
            self.assertEqual(main(["--demo", *arguments]), 0)
        make_app.assert_called_once()
        return app

    def test_theme_option_selects_the_theme_for_a_run_without_saving_it(self):
        home = self.config_home()
        self.run_main("--frames", "1", "--theme", "neon")
        self.assertEqual((theme.current, list(home.iterdir())), ("neon", []))
        theme.write_saved("dos-cyan")
        app = self.run_main("--theme", "neon", tty=True)
        self.assertEqual((theme.current, theme.read_saved()), ("neon", "dos-cyan"))
        self.assertEqual(app.theme_path, theme.saved_path())

    def test_terminal_session_starts_in_the_saved_theme(self):
        self.config_home()
        app = self.run_main(tty=True)
        self.assertEqual((theme.current, app.theme_path), ("warhog", theme.saved_path()))
        theme.write_saved("neon")
        self.run_main(tty=True)
        self.assertEqual(theme.current, "neon")
        theme.saved_path().write_text("amber\n")
        self.run_main(tty=True)
        self.assertEqual(theme.current, "warhog")     # an unknown name falls back to the default

    def test_headless_run_neither_reads_nor_writes_the_saved_theme(self):
        self.config_home()
        theme.write_saved("neon")
        app = self.run_main("--frames", "1")
        self.assertEqual(theme.current, "warhog")
        self.assertNotEqual(app.theme_path, theme.saved_path())

    def test_unknown_theme_is_a_usage_error_naming_the_choices(self):
        err = io.StringIO()
        with mock.patch("hog.app.App") as app, contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            main(["--demo", "--frames", "1", "--theme", "amber"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--theme", err.getvalue())
        self.assertIn("dos-cyan", err.getvalue())
        app.assert_not_called()


if __name__ == "__main__":
    unittest.main()
