# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Video overlay controls, sparse synthetic previews, and stale-signal display."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from hog.app import App
from hog.demo import DemoRadio
from hog.mediatek import PROFILE as MEDIA_TEK_PROFILE
from hog.proto import VfmBlock, VfmLine
from hog.video import VideoDecoder, VideoSnapshot
from hog.widgets import fit_hints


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
            standard="PAL", sync_rows=216, coverage=0.75, lines_per_s=7200,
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

    def test_scan_and_fine_tune_controls_queue_intent(self):
        app = self.app()
        app.open_overlay("vtx")
        app.engine.cmds.get_nowait()
        for key in ("n", "d", "UP", "UP", "DOWN"):
            app.handle_key(key)
        commands = []
        while not app.engine.cmds.empty():
            commands.append(app.engine.cmds.get_nowait())
        self.assertEqual(commands, [("vtx_seek", ()), ("vtx_dwell", ()),
                                    ("vtx_step", (1,)), ("vtx_step", (1,)),
                                    ("vtx_step", (-1,))])

    def test_frequency_entry_retunes_video_and_close_restores_original_cursor(self):
        app = self.app()
        original = (app.state.mode, app.state.centre_mhz)
        # The engine has not consumed the opening command yet: input still
        # belongs to the video overlay and must preserve command order.
        for key in ("6", "f", "5", "8", "8", "5"):
            app.handle_key(key)
        app.draw()
        self.assertIn("Tune 5885_ MHz", app.scr.dump_text())
        app.handle_key("ENTER")
        app.engine._drain_cmds()
        self.assertEqual(app.overlay_kind, "vtx")
        self.assertIsNone(app.tune_entry)
        self.assertEqual((app.state.mode, app.state.centre_mhz), ("VTX", 5885))
        app.handle_key("UP")
        app.handle_key("ESC")
        app.engine._drain_cmds()
        self.assertEqual((app.state.mode, app.state.centre_mhz), original)

    def test_invalid_video_frequency_is_visible_and_cancel_keeps_video_open(self):
        app = self.video_app((40, 12))
        app.engine.cmds.get_nowait()
        for key in ("f", "4", "3", "3", "ENTER"):
            app.handle_key(key)
        app.draw()
        self.assertIn("433 MHz is outside the receiver", app.scr.dump_text())
        self.assertTrue(app.engine.cmds.empty())
        app.handle_key("f")
        app.handle_key("5")
        app.handle_key("ESC")
        self.assertIsNone(app.tune_entry)
        self.assertEqual(app.overlay_kind, "vtx")
        self.assertTrue(app.engine.cmds.empty())

    def test_partial_sync_and_scan_settings_are_visible_before_lock(self):
        app = self.video_app()
        app.state.vtx_snapshot = VideoSnapshot(sync_rows=5, standard="PAL", updated_at=100)
        app.state.vtx_scanning = True
        app.state.vtx_scan_position, app.state.vtx_scan_total = 4, 39
        app.state.vtx_dwell_s = 3.2
        with patch("hog.widgets.time.monotonic", return_value=100.2):
            app.draw()
        text = app.scr.dump_text()
        self.assertIn("SCANNING 4/39 - waiting for H+V sync", text)
        self.assertNotIn("scanning 4/39", text)
        self.assertIn("sync rows 5/8", text)
        self.assertIn("dwell 3.2s (d)", text)
        self.assertIn("NO VIDEO", text)
        self.assertNotIn("VIDEO DETECTED", text)
        with patch("hog.widgets.time.monotonic", return_value=100.7):
            app.draw()
        self.assertIn("sync rows 0/8", app.scr.dump_text())

    def test_strongest_scan_carrier_is_reported_while_scanning(self):
        app = self.video_app()
        app.state.vtx_snapshot = VideoSnapshot(updated_at=100)      # probing, no lock
        app.state.vtx_scanning = True
        app.state.vtx_scan_position, app.state.vtx_scan_total = 6, 39
        app.state.vtx_scan_best = (5800.0, -25.0, 28.0)
        with patch("hog.widgets.time.monotonic", return_value=100.2):
            app.draw()
        text = app.scr.dump_text()
        self.assertIn("Strongest carrier: F4 5800 MHz -25 dB", text)
        # It is scan evidence only: once scanning stops the readout is gone.
        app.state.vtx_scanning = False
        with patch("hog.widgets.time.monotonic", return_value=100.2):
            app.draw()
        self.assertNotIn("Strongest carrier", app.scr.dump_text())

    def test_line_activity_is_visible_while_a_probe_is_still_syncing(self):
        app = self.video_app()
        # Blocks are arriving and lines flow, but the picture has not reached
        # the eight sync rows that lock it: a scan still shows the activity.
        app.state.vtx_snapshot = VideoSnapshot(
            sync_rows=5, standard="PAL", lines_per_s=3600, frames_per_s=12,
            seq_drops=2, input_gaps=4, updated_at=100)
        with patch("hog.widgets.time.monotonic", return_value=100.2):
            app.draw()
        text = app.scr.dump_text()
        self.assertIn("Lines/s: 3600", text)
        self.assertIn("Rows received: 0%", text)         # no locked picture yet
        self.assertIn("Preview field pairs/s: 0.0", text)
        self.assertIn("Stream gaps: 2", text)
        self.assertIn("NO VIDEO", text)
        # Once the stream goes stale, the line rate returns to zero.
        with patch("hog.widgets.time.monotonic", return_value=100.8):
            app.draw()
        self.assertIn("Lines/s: 0", app.scr.dump_text())

    def test_footer_keeps_the_essential_keys_at_every_overlay_width(self):
        hints = (("s scan/stop", 0), ("n next", 1), ("d dwell", 3), ("Esc close", 0))
        self.assertEqual(fit_hints(hints, 80), "s scan/stop  n next  d dwell  Esc close")
        self.assertEqual(fit_hints(hints, 30), "s scan/stop  n next  Esc close")
        self.assertEqual(fit_hints(hints, 22), "s scan/stop  Esc close")
        for width in (40, 50, 60, 84, 88, 96, 124):
            with self.subTest(width=width):
                app = self.video_app((width, 24))
                with patch("hog.widgets.time.monotonic", return_value=100.2):
                    app.draw()
                footer = app.scr.dump_text().splitlines()[app.scr.h - 3]
                self.assertIn("s scan", footer)
                self.assertIn("Space pause", footer)
                self.assertNotIn("Space resume", footer)
                self.assertEqual("n next" in footer, width >= 50)
                self.assertIn("Esc close ═", footer)
                app.engine.cmds.get_nowait()  # Discard the video open command.
                app.handle_key("SPACE")
                app.engine._drain_cmds()
                app.draw()
                footer = app.scr.dump_text().splitlines()[app.scr.h - 3]
                self.assertIn("Space resume", footer)
                self.assertNotIn("Space pause", footer)
                self.assertIn("s scan", footer)
                self.assertEqual("n next" in footer, width >= 50)
                self.assertIn("Esc close ═", footer)

    def test_live_video_and_telemetry_render_together(self):
        app = self.video_app()
        with patch("hog.widgets.time.monotonic", return_value=100.2):
            app.draw()
        text = app.scr.dump_text()
        for fragment in ("DEMO / SYNTHETIC", "5880 MHz", "F8/R7", "H+V sync", "Rows received: 75%",
                         "Lines/s: 7200", "Stream gaps: 3", "Input lost samples: 15",
                         "RF snapshot: -30.0 dB", "age 1.2s", "Gain 60", "LO 5878 MHz"):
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

    def test_held_picture_expires_when_distinct_sync_rows_expire(self):
        app = self.video_app()
        decoder = VideoDecoder()
        for seq, now, count in ((0, 100.0, 8), (1, 100.5, 1)):
            lines = tuple(VfmLine(23 + row, 9, seq * 2,
                                  int(now * 16_000_000) + row * 1024, bytes([139]) * 16)
                          for row in range(count))
            app.state.vtx_snapshot = decoder.update(
                VfmBlock(seq, int(now * 1_000_000), 16, 0, -1000, 0, 3, lines), now)
        held = app.state.vtx_snapshot
        self.assertTrue(held.locked)
        self.assertAlmostEqual(held.sync_expires_at, 100.6)
        with patch("hog.widgets.time.monotonic", return_value=100.59):
            app.draw()
        self.assertIn("VIDEO DETECTED", app.scr.dump_text())
        for now in (100.6, 100.7):
            with self.subTest(now=now), patch("hog.widgets.time.monotonic", return_value=now):
                app.draw()
                text = app.scr.dump_text()
                self.assertNotIn("VIDEO DETECTED", text)
                self.assertIn("NO RECENT VIDEO SYNC", text)
                self.assertIn("NO VIDEO", text)
                self.assertFalse(any(cell[0] == "▀" for row in app.scr.cells for cell in row))

    def test_snapshot_receiver_keeps_its_own_line_sync_freshness_window(self):
        app = self.video_app()
        app.state.profile = MEDIA_TEK_PROFILE
        app.open_overlay("vtx")
        self.assertEqual(app.state.vtx_snapshot.sync_expires_at, 0)
        with patch("hog.widgets.time.monotonic", return_value=101.0):
            app.draw()
        self.assertIn("PAL line sync", app.scr.dump_text())
        self.assertTrue(any(cell[0] == "▀" for row in app.scr.cells for cell in row))
        with patch("hog.widgets.time.monotonic", return_value=101.5):
            app.draw()
        self.assertIn("NO RECENT VIDEO SYNC", app.scr.dump_text())
        self.assertFalse(any(cell[0] == "▀" for row in app.scr.cells for cell in row))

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
