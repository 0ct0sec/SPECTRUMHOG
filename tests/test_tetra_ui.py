# SPDX-License-Identifier: GPL-3.0-or-later
"""TETRA keyboard input and diagnostics on the desktop's smallest screen."""
import time
import unittest

from hog import tetra
from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class TetraUITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(40, 12))
        self.addCleanup(self.app.scr.out.close)
        state = self.app.state
        state.profile = AIOV2_PROFILE
        configure_start(state, "fm", "LIVE")
        state.connected = True
        state.centre_mhz = 420.0
        self.app.handle_key("T")

    def test_seek_keys_keep_buffered_frequency_entry_in_tetra(self):
        for key in ("j", "k"):
            with self.subTest(key=key):
                for stroke in (key, "f", *"420.0125", "ENTER", "RIGHT"):
                    self.app.handle_key(stroke)
                self.app.engine._drain_cmds()
                self.assertIsNone(self.app.tune_entry)
                self.assertEqual((self.app.state.mode, self.app.state.centre_mhz), ("TETRA", 420.01875))
                self.assertFalse(self.app.state.fm_seeking)

    def test_tuning_is_visible_and_searchable_without_leaving_the_decoder(self):
        app = self.app
        app.engine._drain_cmds()
        app.draw()
        frame = app.scr.dump_text()
        for hint in ("←→ 6.25kHz", "f MHz", "Space pause"):
            self.assertIn(hint, frame)
        app.handle_key("F7")
        app.handle_key("f")
        app.draw()
        self.assertEqual(app.overlay.action.identity, "frequency")
        app.handle_key("ENTER")
        self.assertIsNotNone(app.tune_entry)
        self.assertEqual(app.state.mode, "TETRA")
        self.assertTrue(app.engine.cmds.empty())

    def test_compact_frame_shows_voice_clipping_and_cell_diagnostics(self):
        self.app.engine._drain_cmds()
        self.app.state.tetra_snapshot = tetra.Snapshot(
            sync=True, mcc=260, mnc=1, colour_code=7, frequency_error_hz=-4312,
            sysinfo_downlink_hz=420062500, frames=42, crc_errors=1, sync_bursts=1234567,
            sysinfo_pdus=2345678, allocation_pdus=3456789, input_clipped_percent=4.25,
            received_at=time.monotonic(),
        )
        self.app.draw()
        frame = self.app.scr.dump_text()
        for reading in ("f MHz", "MCC 260", "MNC 1", "Colour 7", "420.06250 MHz", "-4312 Hz",
                        "Voice frames 42", "CRC errors 1", "4.25%", "g lowers gain",
                        "Sync 1234567", "SYSINFO 2345678", "Alloc 3456789"):
            self.assertIn(reading, frame)
