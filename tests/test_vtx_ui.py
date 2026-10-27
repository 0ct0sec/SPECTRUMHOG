# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Video overlay controls, sparse synthetic previews, and stale-signal display."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from hog.app import App
from hog.demo import DemoRadio
from hog.video import VideoDecoder, VideoSnapshot


class VtxUiTests(unittest.TestCase):
    def app(self, size=(124, 27)):
        app = App(lambda: None, demo=True, size=size, headless=True)
        self.addCleanup(app.scr.out.close)
        return app

    def video_app(self, size=(124, 27)):
        app = self.app(size)
        app.open_overlay("vtx")
        s = app.state
        s.mode = "VTX"
        s.connected = True
        s.vtx_frequency = 5880
        s.vtx_lo_mhz = 5878
        s.vtx_gain = 60
        s.vtx_level_db, s.vtx_snr_db = -30, 20
        s.vtx_measured_at = 99
        s.vtx_snapshot = VideoSnapshot(
            image=np.tile(np.arange(96, dtype=np.uint8), (288, 1)), locked=True,
            standard="PAL", coverage=0.75, lines_per_s=7200,
            frames_per_s=25, seq_drops=3, input_gaps=15,
            tip_khz=-900, blank_khz=200, updated_at=100, last_sync_at=100)
        return app

    def test_open_and_close_queue_receiver_lifecycle_once(self):
        for key in ("ESC", "q", "ENTER"):
            with self.subTest(key=key):
                app = self.app()
                app.handle_key("6")
                self.assertEqual(app.overlay_kind, "vtx")
                self.assertEqual(app.engine.cmds.get_nowait(), ("vtx_open", ()))
                app.handle_key(key)
                self.assertIsNone(app.overlay)
                self.assertEqual(app.engine.cmds.get_nowait(), ("vtx_close", ()))
                self.assertTrue(app.engine.cmds.empty())
                self.assertFalse(app.quit)

    def test_selected_signal_is_the_frequency_sent_to_video(self):
        app = self.app()
        app.signals = [SimpleNamespace(mhz=5880.0, level_db=-20, snr_db=30,
                                       width_mhz=16, near="")]
        app.open_overlay("signals")
        app.signals = []  # A later spectrum must not change the menu selection.
        app.handle_key("6")
        self.assertEqual(app.overlay_kind, "vtx")
        self.assertEqual(app.engine.cmds.get_nowait(), ("vtx_open", (5880.0,)))

    def test_video_controls_do_not_operate_hidden_spectrum(self):
        app = self.app()
        app.open_overlay("vtx")
        app.engine.cmds.get_nowait()
        for key in ("s", "RIGHT", "LEFT", "g", "G", "a", "SPACE", "b", "t", "3"):
            app.handle_key(key)
        commands = []
        while not app.engine.cmds.empty():
            commands.append(app.engine.cmds.get_nowait())
        self.assertEqual(commands, [("vtx_scan", ()), ("vtx_channel", (1,)),
                                    ("vtx_channel", (-1,)), ("control", ("g",)),
                                    ("control", ("G",)), ("gain", (None,)),
                                    ("control", ("SPACE",))])
        app.handle_key("CTRL-C")
        self.assertTrue(app.quit)

    def test_live_video_and_telemetry_render_together(self):
        app = self.video_app()
        with patch("hog.widgets.time.monotonic", return_value=100.2):
            app.draw()
        text = app.scr.dump_text()
        for fragment in ("DEMO / SYNTHETIC", "5880 MHz", "F8/R7", "H+V sync", "Rows received: 75%",
                         "Lines/s: 7200", "Stream gaps: 3", "Input lost samples: 15",
                         "RF before stream: -30.0 dB", "relative dB, not dBm", "Gain 60", "LO 5878 MHz"):
            self.assertIn(fragment, text)
        self.assertTrue(any(cell[0] == "▀" for row in app.scr.cells for cell in row))
        self.assertNotIn("AGC", text)

    def test_old_disconnected_and_paused_video_is_not_rendered(self):
        for mode in ("stale", "disconnected", "paused"):
            with self.subTest(mode=mode):
                app = self.video_app()
                now = 100.7 if mode == "stale" else 100.1
                if mode == "disconnected":
                    app.state.connected = False
                if mode == "paused":
                    app.state.paused = True
                with patch("hog.widgets.time.monotonic", return_value=now):
                    app.draw()
                text = app.scr.dump_text()
                self.assertFalse(any(cell[0] == "▀" for row in app.scr.cells for cell in row))
                self.assertNotIn("VIDEO DETECTED", text)
                self.assertIn({"stale": "NO RECENT VIDEO SYNC", "disconnected": "DISCONNECTED",
                               "paused": "PAUSED"}[mode], text)

    def test_small_display_preserves_preview_and_clips_all_content(self):
        app = self.video_app((40, 12))
        with patch("hog.widgets.time.monotonic", return_value=100.2):
            app.draw()
        text = app.scr.dump_text()
        self.assertIn("5880 MHz", text)
        self.assertIn("DETECTED PAL / H+V sync", text)
        self.assertIn("RF snap -30dB", text)
        self.assertTrue(any(cell[0] == "▀" for row in app.scr.cells for cell in row))
        self.assertEqual(len(app.scr.cells), 12)
        self.assertTrue(all(len(row) == 40 for row in app.scr.cells))
        app.scr.resize((25, 8))
        app.draw()
        self.assertIn("Resize to at least 40x12", app.scr.dump_text())
        self.assertIsNotNone(app.overlay)

    def test_no_sync_and_firmware_errors_are_visible_without_a_preview(self):
        app = self.video_app()
        app.state.vtx_snapshot = VideoSnapshot(updated_at=100)
        app.state.vtx_status = "firmware has no DEMODFM video decoder"
        with patch("hog.widgets.time.monotonic", return_value=100.2):
            app.draw()
        self.assertIn("firmware has no DEMODFM", app.scr.dump_text())
        self.assertIn("NO VIDEO", app.scr.dump_text())

    def test_demo_requires_its_video_carrier_and_produces_a_moving_image(self):
        radio = DemoRadio()
        self.assertIn("DEMODFM", radio.open().caps)
        radio.set_freq(2437)
        radio.vfm_start()
        with patch("hog.demo.time.sleep"):
            self.assertEqual(list(radio.vfm_iter(on_idle=lambda: True)), [])
        radio.vfm_stop()
        radio.set_freq(5878)
        radio.vfm_start()
        decoder = VideoDecoder()
        stream = radio.vfm_iter()
        with patch("hog.demo.time.sleep"):
            first = decoder.update(next(stream), now=100)
            for index in range(1, 10):
                later = decoder.update(next(stream), now=100 + index * 0.02)
        self.assertTrue(first.locked)
        self.assertEqual(first.standard, "PAL")
        self.assertEqual(first.image.shape, (288, 96))
        self.assertFalse(np.array_equal(first.image, later.image))
        self.assertEqual(radio.vfm_stop(), "END VFM demo")
        self.assertEqual(list(stream), [])


if __name__ == "__main__":
    unittest.main()
