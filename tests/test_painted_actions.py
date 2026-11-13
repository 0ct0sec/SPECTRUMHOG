# SPDX-License-Identifier: GPL-3.0-or-later
"""Painted controls retain their targets while keyboard commands remain relative."""
import unittest

from hog.app import App
from hog.radios import AIOV2_PROFILE


class PaintedActionsTests(unittest.TestCase):
    def app(self):
        app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        app.state.band, app.state.mode = "fm", "ADSB"
        app.open_overlay("airband")
        app.engine.cmds.get_nowait()
        return app

    def click(self, app, key, targets=None):
        x, y, width = (targets or {key: (x, y, width) for x, y, width, key in app.overlay.targets})[key]
        app._handle_mouse(0, x + width, y + 1, True)

    def test_painted_channel_survives_local_page_change_before_redraw(self):
        app = self.app()
        app.state.aircraft_scan_hits = ((123.25, 15, 1),)
        app.draw()
        targets = {key: (x, y, width) for x, y, width, key in app.overlay.targets}
        app.handle_key("p")  # Changes the local destination and clears keyboard recall.
        self.assertEqual(app._airband_recall, {})
        app.handle_key("1")
        self.assertTrue(app.engine.cmds.empty())
        self.click(app, "1", targets)
        self.assertEqual(app.engine.cmds.get_nowait(), ("aircraft_comms", (123.25,)))

    def test_painted_toggles_and_keyboard_toggles_keep_distinct_commands(self):
        for key, field, before, after, command in (
            ("m", "fm_muted", False, True, "fm_mute"),
            ("SPACE", "paused", False, True, "paused"),
            ("C", "audio_record", False, True, "audio_record"),
            ("B", "aircraft_buffer", True, False, "aircraft_buffer"),
            ("s", "aircraft_scan", False, True, "aircraft_scan"),
        ):
            with self.subTest(key=key):
                app = self.app()
                setattr(app.state, field, before)
                app.draw()
                setattr(app.state, field, after)
                self.click(app, key)
                self.assertEqual(app.engine.cmds.get_nowait(), (command, (not before,)))
                app.handle_key(key)
                expected = ("control", ("SPACE",)) if key == "SPACE" else (command, ())
                self.assertEqual(app.engine.cmds.get_nowait(), expected)

    def test_resize_invalidates_painted_targets_until_a_new_frame(self):
        app = self.app()
        app.draw()
        targets = {key: (x, y, width) for x, y, width, key in app.overlay.targets}
        app.scr.resize((40, 12))
        self.click(app, "m", targets)
        self.assertTrue(app.engine.cmds.empty())
        app.draw()
        self.assertNotIn("m", {key for _, _, _, key in app.overlay.targets})

    def test_same_size_and_round_trip_resize_require_repainting_controls(self):
        for sizes in (((124, 27),), ((40, 12), (124, 27))):
            with self.subTest(sizes=sizes):
                app = self.app()
                app.state.fm_muted = False
                app.state.aircraft_scan_hits = ((123.25, 15, 1),)
                app.draw()
                targets = {key: (x, y, width) for x, y, width, key in app.overlay.targets}
                for size in sizes:
                    app.scr.resize(size)
                for key in ("m", "1", "ESC"):
                    self.click(app, key, targets)
                    self.assertTrue(app.engine.cmds.empty())
                    self.assertEqual(app.overlay_kind, "airband")

                app.state.fm_muted = True
                app.draw()
                self.click(app, "m")
                self.assertEqual(app.engine.cmds.get_nowait(), ("fm_mute", (False,)))
                self.click(app, "1")
                self.assertEqual(app.engine.cmds.get_nowait(), ("aircraft_comms", (123.25,)))

    def test_explicit_pointer_invalidation_requires_repainting_controls(self):
        app = self.app()
        app.draw()
        targets = {key: (x, y, width) for x, y, width, key in app.overlay.targets}
        app.overlay.invalidate_pointer()
        self.click(app, "m", targets)
        self.assertTrue(app.engine.cmds.empty())
        app.draw()
        self.click(app, "m")
        self.assertEqual(app.engine.cmds.get_nowait(), ("fm_mute", (True,)))


if __name__ == "__main__":
    unittest.main()
