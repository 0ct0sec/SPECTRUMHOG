# SPDX-License-Identifier: GPL-3.0-or-later
"""Empty list instructions describe actions that work in their current context."""
import unittest

from hog import actions
from hog.app import App
from hog.engine import configure_start
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE


class EmptyPanelGuidanceTests(unittest.TestCase):
    def app(self, kind="aps", size=(40, 12), profile=C5_PROFILE, companion=False):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, "WIFI" if profile == AC1200_PROFILE else "LIVE")
        app.state.wifi_enabled = companion
        app.open_overlay(kind)
        return app

    def test_empty_lists_advertise_close_and_enter_never_tunes(self):
        for kind in ("signals", "aps", "channels"):
            for size in ((40, 12), (80, 24), (124, 27)):
                with self.subTest(kind=kind, size=size):
                    app = self.app(kind, size)
                    app.draw()
                    text = app.scr.dump_text()
                    self.assertIn("Enter close", text)
                    for hint in ("Enter tune", "Enter scan", "i info", "6 video"):
                        self.assertNotIn(hint, text)
                    app.handle_key("ENTER")
                    self.assertIsNone(app.panel)
                    self.assertTrue(app.engine.cmds.empty())

    def test_standalone_network_hint_reaches_a_scan(self):
        app = self.app(profile=C5_PROFILE)
        app.draw()
        self.assertIn("No survey yet.", app.scr.dump_text())
        self.assertIn("Esc, then 5 to scan.", app.scr.dump_text())
        app.handle_key("ESC")
        app.handle_key("5")
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("WIFI",))])

    def test_the_table_receiver_has_no_list_of_itself_and_its_empty_table_names_the_scan(self):
        app = self.app(profile=AC1200_PROFILE)
        self.assertIsNone(app.panel)                # W opened nothing: the table is the list
        self.assertIn("The table is the network list", app.toast)
        app.state.connected, app.toast = True, ""
        app.draw()
        self.assertIn("r scans with the saved", app.scr.dump_text())     # 40 columns: the hint's start
        app.handle_key("r")
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("WIFI",))])

    def test_companion_scan_keeps_primary_mode_and_empty_guidance_wraps(self):
        app = self.app(profile=AIOV2_PROFILE, companion=True)
        app.state.survey_time = 1
        app.draw()
        self.assertIn("r scans with the saved scope.", app.scr.dump_text())
        self.assertIn("No networks observed in the last scan.", " ".join(app.overlay.lines))
        self.assertTrue(all(len(line) <= app.overlay.width - 4 for line in app.overlay.lines))
        app.handle_key("r")
        self.assertEqual(list(app.engine.cmds.queue), [("wifi_scan", ())])
        self.assertEqual(app.state.mode, "LIVE")
        self.assertEqual(app.overlay_kind, "aps")

    def test_help_for_empty_signals_keeps_close_meaning_and_no_selection_actions(self):
        app = self.app("signals")
        app.handle_key("h")
        context = actions.snapshot(app, owner="signals")
        self.assertFalse(context.has_selection)
        self.assertEqual(actions.resolve(context, "ENTER").present(context).label, "Close empty panel")
        self.assertIsNone(actions.resolve(context, "i"))
        self.assertIsNone(actions.resolve(context, "6"))
        app.handle_key("ESC")
        app.handle_key("i")
        app.handle_key("6")
        self.assertEqual(app.overlay_kind, "signals")
        self.assertTrue(app.engine.cmds.empty())

    def test_companion_footer_tracks_rows_only_when_new_scan_is_painted(self):
        app = self.app(size=(80, 24), profile=AIOV2_PROFILE, companion=True)
        app.draw()
        self.assertIn("Enter close", app.overlay.footer)
        app.state.aps = [("aa:bb:cc:dd:ee:ff", 2412, -30, 20, "Network")]
        app.state.survey_time = 1
        self.assertFalse(actions.snapshot(app, owner="aps").has_selection)
        app.draw()
        self.assertIn("Enter details", app.overlay.footer)
        self.assertIn("t this ch", app.overlay.footer)
        self.assertTrue(actions.snapshot(app, owner="aps").has_selection)
        app.state.aps = []
        app.state.survey_time = 2
        self.assertTrue(actions.snapshot(app, owner="aps").has_selection)
        app.draw()
        self.assertIn("Enter close", app.overlay.footer)
        app.handle_key("ENTER")
        self.assertTrue(app.engine.cmds.empty())


if __name__ == "__main__":
    unittest.main()
