# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared keyboard navigation and display recovery keep receiver state intact."""
import io
import threading
import unittest

from hog.app import App
from hog.radios import AIOV2_PROFILE
from hog.screen import Screen


class SharedKeyboardTests(unittest.TestCase):
    def app(self):
        app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(app.scr.out.close)
        return app

    def test_shift_tab_reverses_groups_and_preserves_selection(self):
        app = self.app()
        app.handle_key("/")
        menu = app.overlay
        app.handle_key("DOWN")
        initial = (menu.group, menu.selected)
        app._keybuf = b"\x1b["
        self.assertIsNone(app._pop_key(0))
        app._keybuf += b"Z\t"
        app.handle_key(app._pop_key(0))
        self.assertEqual(menu.group, (initial[0] - 1) % len(menu.groups))
        app.handle_key(app._pop_key(0))
        self.assertEqual((menu.group, menu.selected), initial)
        self.assertTrue(app.engine.cmds.empty())

    def test_shift_tab_does_not_change_main_view_or_frequency(self):
        app = self.app()
        app.handle_key("SHIFT-TAB")
        self.assertIsNone(app.overlay)
        app.handle_key("f")
        app.handle_key("2")
        app.handle_key("SHIFT-TAB")
        self.assertEqual(app.tune_entry, "2")
        self.assertTrue(app.engine.cmds.empty())

    def test_ctrl_l_preserves_panels_entries_and_pending_receiver_input(self):
        for owner in (None, "help", "features", "vtx", "airband"):
            for entering in (False, True):
                with self.subTest(owner=owner, entering=entering):
                    app = self.app()
                    if owner == "airband":
                        app.state.profile = AIOV2_PROFILE
                        app.state.band, app.state.mode = "fm", "ADSB"
                    if owner:
                        app.open_overlay(owner)
                    if entering:
                        app.tune_entry = "121.5"
                    app.draw()
                    panel, entry = app.panel, app.tune_entry
                    position = (app.overlay.selected, app.overlay.scroll) if panel else None
                    commands = list(app.engine.cmds.queue)
                    request = threading.Event()
                    app._receiver_request = request
                    app._receiver_keys.append("f")
                    app._keybuf = b"\x0c"
                    app.handle_key(app._pop_key(0))
                    self.assertEqual(app.scr.prev, [])
                    self.assertIs(app.panel, panel)
                    self.assertEqual(app.tune_entry, entry)
                    if panel:
                        self.assertEqual((app.overlay.selected, app.overlay.scroll), position)
                    self.assertIs(app._receiver_request, request)
                    self.assertEqual(list(app._receiver_keys), ["f"])
                    self.assertEqual(list(app.engine.cmds.queue), commands)
                    self.assertFalse(app.quit)

    def test_invalidation_repaints_unchanged_text_and_images(self):
        out = io.StringIO()
        scr = Screen(out=out)
        scr.resize((12, 5))
        scr.put(0, 0, "Receiver")
        scr.image(1, 1, 2, 1, "IMAGE_PAYLOAD")
        scr.flush()
        original = out.getvalue()
        out.seek(0)
        out.truncate()
        scr.flush()
        self.assertEqual(out.getvalue(), "")
        scr.invalidate()
        scr.flush()
        self.assertEqual(out.getvalue(), original)


if __name__ == "__main__":
    unittest.main()
