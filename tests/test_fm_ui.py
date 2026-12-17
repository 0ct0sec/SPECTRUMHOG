# SPDX-License-Identifier: GPL-3.0-or-later
"""Broadcast listening controls and source metadata agree with the FM engine."""
import contextlib
import io
import time
import unittest
from unittest import mock

import numpy as np

from hog import rds
from hog.__main__ import main
from hog.app import App
from hog.helptext import reference_lines as help_lines
from hog.engine import State, configure_start
from hog.measure import SpectrumMeasurement
from hog.radios import AIOV2_PROFILE


class FMUITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "PANO")

    def test_audio_key_preserves_c5_ble_key(self):
        self.app.handle_key("4")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("mode", ("FM",)))
        self.app.state = State()
        self.app.handle_key("4")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("mode", ("BLE",)))

    def test_fm_controls_queue_intent_and_overlay_escape_only_closes_overlay(self):
        self.app.state.mode = "FM"
        for key in ("j", "k", "ESC", "-", "+", "m"):
            self.app.handle_key(key)
        self.assertEqual([self.app.engine.cmds.get_nowait() for _ in range(6)], [
            ("fm_seek", (-1,)), ("fm_seek", (1,)), ("fm_seek_stop", ()),
            ("fm_volume", (-0.1,)), ("fm_volume", (0.1,)), ("fm_mute", ()),
        ])
        self.app.open_overlay("help")
        self.app.handle_key("ESC")
        self.assertIsNone(self.app.overlay)
        self.assertTrue(self.app.engine.cmds.empty())

    def test_fm_tuning_rejects_other_bands_and_accepts_decimal_mhz(self):
        self.app.state.mode = "FM"
        self.assertFalse(self.app._tune_mhz(145.5))
        self.assertTrue(self.app.engine.cmds.empty())
        self.assertEqual(self.app.state.centre_mhz, 98.0)
        self.app.draw()
        self.assertIn("87.5 to 108 MHz", self.app.scr.dump_text())
        self.assertTrue(self.app._tune_mhz(99.7))
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("tune", (99.7,)))

    def test_buffered_leave_fm_then_type_another_band_uses_the_queued_mode(self):
        self.app.state.mode = "FM"
        for key in ("3", "f", *"145.5", "ENTER"):
            self.app.handle_key(key)
        self.app.engine._drain_cmds()
        self.assertEqual(self.app.state.mode, "LIVE")
        self.assertEqual(self.app.state.centre_mhz, 145.5)

    def test_buffered_listening_and_seek_keys_keep_both_commands(self):
        self.app.handle_key("4")
        self.app.handle_key("k")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("mode", ("FM",)))
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("fm_seek", (1,)))

    def test_fm_capture_panel_uses_the_audio_sample_rate(self):
        self.app.state.mode, self.app.state.rate = "FM", 2
        self.app.open_overlay("capture")
        self.assertEqual(self.app._capture_settings, (98.0, 0))
        self.assertIn("2.4 MS/s", self.app.overlay.lines[0])

    def test_fm_spectrum_matches_offset_lo_and_fixed_rate(self):
        s = self.app.state
        s.mode, s.centre_mhz, s.rate = "FM", 99.7, 2
        s.connected = True
        s.fm_status, s.fm_volume = "Playing", 0.4
        s.live = np.full(s.nfft, -65.0)
        s.live[600:630] = -20
        s.live_f0 = s.centre_mhz - 0.25 - 1.2 - 2.4 / (2 * s.nfft)
        s.live_f1 = s.live_f0 + 2.4
        s.live_rows = 1
        s.live_measurement = SpectrumMeasurement(
            (s.live_f0, s.live_f1, "fm", s.gain, s.bandwidth, s.nfft, s.navg),
            time.monotonic(), -65.0, (),
        )
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("FM AUDIO 99.7 MHz", text)
        self.assertIn("volume 40%", text)
        self.assertIn("48 kHz mono", text)
        self.assertIn("2.4 MS/s FM", text)
        self.assertNotIn("waiting for a spectrum", text)
        self.assertIsNotNone(self.app._visible_meas_key)
        s.centre_mhz = 99.8
        self.app.draw()
        self.assertIn("waiting for a spectrum", self.app.scr.dump_text())
        self.assertIsNone(self.app._visible_meas_key)

    def test_seek_progress_and_mute_are_visible_without_a_spectrum(self):
        s = self.app.state
        s.connected = True
        s.mode, s.fm_seeking, s.fm_muted = "FM", True, True
        s.fm_scan_position, s.fm_scan_total = 7, 201
        s.fm_status = "Testing 98.7 MHz"
        for size in ((124, 27), (40, 12)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.app.draw()
                text = self.app.scr.dump_text()
                self.assertIn("Seeking 7/201", text)
                self.assertIn("MUTED", text)
                self.assertIn("j/k", text)

    def test_rds_name_summary_and_radiotext_are_drawn_and_the_panel_lists_details(self):
        s = self.app.state
        s.connected, s.mode = True, "FM"
        s.centre_mhz = 102.0
        s.fm_status = "Listening"
        s.fm_rds = rds.StationInfo(pi=0x3201, ps="RMF FM", pty=10, tp=True, rt="NOW PLAYING: TEST",
                                   rt_complete=False, synced=True, pilot=True, pilot_level=0.045,
                                   groups=12, group_counts=(("0A", 8), ("2A", 4)), blocks=48,
                                   block_errors=1, corrected=2, af=(87.6, 97.9), stereo=True, music=True,
                                   ct="2026-11-04 13:34 UTC+01:00", ptyn="POP RADI")
        self.app.scr.resize((124, 27))
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("FM AUDIO 102 MHz  RMF FM", text)
        self.assertIn("RDS RMF FM · Pop music · TP", text)
        self.assertIn("RT NOW PLAYING: TEST", text)
        self.assertIn("R rds", text.replace("  ", " "))
        self.app.handle_key("R")
        self.assertEqual(self.app.overlay_kind, "rds")
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("RDS  RMF FM", "PI code:   3201", "Pop music  (POP RADI)",
                         "NOW PLAYING: TEST  (partial)", "2026-11-04 13:34 UTC+01:00",
                         "87.6, 97.9 MHz", "synchronised", "0A x8, 2A x4", "48, 1 failed, 2 corrected",
                         "carries traffic programmes", "music, stereo"):
            self.assertIn(expected, text)
        self.app.handle_key("ESC")
        self.assertIsNone(self.app.overlay)
        # A compact screen keeps the status row and drops the radiotext row.
        self.app.scr.resize((40, 12))
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("RMF FM", text)
        self.assertNotIn("RT NOW", text)
        # No decoder output yet: the status row shows nothing about RDS.
        s.fm_rds = None
        self.app.scr.resize((124, 27))
        self.app.draw()
        self.assertNotIn("RDS", self.app.scr.dump_text().replace("R rds", ""))
        s.fm_rds = rds.StationInfo(pilot=True, pilot_level=0.04)
        self.app.draw()
        self.assertIn("stereo pilot", self.app.scr.dump_text())

    def test_record_key_queues_the_toggle_and_the_title_shows_the_recording(self):
        s = self.app.state
        s.connected, s.mode, s.fm_status = True, "FM", "Listening"
        self.app.handle_key("C")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("audio_record", ()))
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("C rec", text)
        self.assertNotIn("REC ", text)
        s.audio_record, s.audio_record_seconds = True, 125.0
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("volume 50%  REC 2:05", text)
        self.assertIn("C stop rec", text)
        s.mode = "LIVE"
        self.app.handle_key("C")
        self.assertTrue(self.app.engine.cmds.empty())
        self.app.draw()
        self.assertNotIn("REC 2:05", self.app.scr.dump_text())

    def test_rds_panel_needs_broadcast_listening(self):
        self.app.state.mode = "LIVE"
        self.app.handle_key("R")
        self.assertIsNone(self.app.overlay)
        self.app.state.mode = "FM"
        self.app.handle_key("R")
        self.assertEqual(self.app.overlay_kind, "rds")
        self.app.draw()
        self.assertIn("No radio connected", self.app.scr.dump_text())
        self.app.state.connected = True
        self.app.draw()
        self.assertIn("Waiting for the 98 MHz audio stream", self.app.scr.dump_text())
        self.app.handle_key("ESC")
        self.app.state = State()
        self.app.handle_key("R")
        self.assertIsNone(self.app.overlay)

    def test_help_describes_listening_controls_and_dependency(self):
        text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        for expected in ("4: FM broadcast audio", "aplay", "j: Seek previous station", "k: Seek next station",
                         "-: Volume down", "+ / =: Volume up", "100 kHz", "Esc: Stop station seek"):
            self.assertIn(expected, text)

    def test_seek_progress_from_engine_is_shown_once(self):
        self.app.state.connected = True
        self.app.handle_key("4")
        self.app.handle_key("k")
        self.app.engine._drain_cmds()
        progress = self.app.state.fm_status
        self.assertTrue(progress.startswith("Seeking 1/"))
        for size in ((124, 27), (40, 12)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.app.draw()
                self.assertEqual(self.app.scr.dump_text().count(progress), 1)


class FMLaunchTests(unittest.TestCase):
    def test_launch_defaults_to_broadcast_centre_even_with_another_panorama_band(self):
        for frequency in (None, "87.8", "99.7"):
            with self.subTest(frequency=frequency):
                app = mock.Mock(state=State())
                args = ["--frames", "1", "--radio", "aiov2", "--mode", "FM", "--band", "air"]
                if frequency:
                    args += ["--frequency", frequency]
                with mock.patch("hog.app.App", return_value=app):
                    self.assertEqual(main(args), 0)
                self.assertEqual(app.state.mode, "FM")
                self.assertEqual(app.state.centre_mhz, float(frequency) if frequency else 98.0)

    def test_unsupported_receiver_and_out_of_band_fm_fail_before_open(self):
        for args in (["--radio", "c5", "--mode", "FM"],
                     ["--radio", "aiov2", "--mode", "FM", "--frequency", "87.499999"],
                     ["--radio", "aiov2", "--mode", "FM", "--frequency", "108.1"]):
            with self.subTest(args=args), mock.patch("hog.app.App") as app, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                app.assert_not_called()


if __name__ == "__main__":
    unittest.main()
