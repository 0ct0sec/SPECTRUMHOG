# SPDX-License-Identifier: GPL-3.0-or-later
"""Broadcast listening controls and source metadata agree with the FM engine."""
import contextlib
import io
import time
import unittest
from unittest import mock

import numpy as np

from hog.__main__ import main
from hog.app import App, help_lines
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
        self.app._tune_mhz(145.5)
        self.app.engine._drain_cmds()
        self.assertEqual(self.app.state.centre_mhz, 98.0)
        self.assertIn("88 to 108 MHz", self.app.state.error)
        self.app._tune_mhz(99.7)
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

    def test_help_describes_listening_controls_and_dependency(self):
        text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        for expected in ("FM audio", "aplay", "j/k", "-/+", "100 kHz", "Esc stop"):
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
        for frequency in (None, "99.7"):
            with self.subTest(frequency=frequency):
                app = mock.Mock(state=State())
                args = ["--frames", "1", "--radio", "aiov2", "--mode", "FM", "--band", "air"]
                if frequency:
                    args += ["--frequency", frequency]
                with mock.patch("hog.app.App", return_value=app):
                    self.assertEqual(main(args), 0)
                self.assertEqual(app.state.mode, "FM")
                self.assertEqual(app.state.centre_mhz, 99.7 if frequency else 98.0)

    def test_unsupported_receiver_and_out_of_band_fm_fail_before_open(self):
        for args in (["--radio", "c5", "--mode", "FM"],
                     ["--radio", "aiov2", "--mode", "FM", "--frequency", "87.9"],
                     ["--radio", "aiov2", "--mode", "FM", "--frequency", "108.1"]):
            with self.subTest(args=args), mock.patch("hog.app.App") as app, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                app.assert_not_called()


if __name__ == "__main__":
    unittest.main()
