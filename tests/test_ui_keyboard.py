# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared keyboard navigation and display recovery keep receiver state intact."""
import io
import threading
import unittest
from unittest.mock import patch

from hog.app import App
from hog.mediatek import PROFILE as MEDIATEK_PROFILE
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE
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

    def test_global_controls_run_before_resize_receiver_wait_and_state_lock(self):
        for profile, mode in ((C5_PROFILE, "LIVE"), (AIOV2_PROFILE, "FM"),
                              (AC1200_PROFILE, "WIFI"), (MEDIATEK_PROFILE, "WIFI")):
            for key in ("CTRL-L", "F10", "CTRL-C"):
                for owner in (None, "help"):
                    with self.subTest(profile=profile.key, key=key, owner=owner):
                        app = self.app()
                        app.state.profile = profile
                        app.state.band, app.state.mode = profile.default_band, mode
                        if owner:
                            app.open_overlay(owner)
                        panel = app.panel
                        app.tune_entry = "121.5"
                        app.tune_cursor = 2
                        app.tune_error = "pending validation"
                        app.scr.resize((30, 8))
                        app.scr.put(0, 0, "cached frame")
                        app.scr.flush()
                        self.assertTrue(app.scr.prev)
                        request = threading.Event()
                        app._receiver_request = request
                        app._receiver_keys.extend(("f", "9"))
                        commands = list(app.engine.cmds.queue)
                        with patch.object(app, "_apply_resize", side_effect=AssertionError("resize ran")), \
                                patch.object(app, "_drain_receiver_keys", side_effect=AssertionError("queue drained")), \
                                patch.object(app, "lock") as state_lock:
                            state_lock.__enter__.side_effect = AssertionError("state lock acquired")
                            app.handle_key(key)
                        self.assertIs(app.panel, panel)
                        self.assertEqual((app.tune_entry, app.tune_cursor, app.tune_error),
                                         ("121.5", 2, "pending validation"))
                        self.assertEqual((app.scr.w, app.scr.h), (30, 8))
                        self.assertIs(app._receiver_request, request)
                        self.assertEqual(list(app.engine.cmds.queue), commands)
                        if key == "CTRL-L":
                            self.assertEqual(app.scr.prev, [])
                            self.assertEqual(list(app._receiver_keys), ["f", "9"])
                            self.assertFalse(app.quit)
                        else:
                            self.assertTrue(app.quit)
                            self.assertFalse(app._receiver_keys)


if __name__ == "__main__":
    unittest.main()
