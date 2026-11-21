# SPDX-License-Identifier: GPL-3.0-or-later
"""Voice controls retain fractional channels and label the active audio path."""
import time
import unittest

import numpy as np

from hog.app import App
from hog.helptext import reference_lines as help_lines
from hog.engine import State, configure_start
from hog.measure import SpectrumMeasurement
from hog.radios import AIOV2_PROFILE


class VoiceUITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "LIVE")
        self.app.state.centre_mhz = 145.5

    def press(self, *keys):
        for key in keys:
            self.app.handle_key(key)
        self.app.engine._drain_cmds()

    def test_mode_keys_and_buffered_tuning_keep_voice_channel_precision(self):
        self.press("5", "RIGHT", "RIGHT", "LEFT")
        self.assertEqual((self.app.state.mode, self.app.state.centre_mhz), ("NFM", 145.50625))
        self.press("6", "f", *"121.508333", "ENTER")
        self.assertEqual((self.app.state.mode, self.app.state.centre_mhz), ("AM", 121.508333))
        self.assertIn("121.508333 MHz", self.app.toast)

    def test_voice_controls_cannot_start_broadcast_seek(self):
        self.press("5", "k", ".", ".", ",", "+", "m")
        s = self.app.state
        self.assertEqual(s.mode, "NFM")
        self.assertEqual(s.centre_mhz, 145.5)
        self.assertFalse(s.fm_seeking)
        self.assertEqual(s.voice_squelch_db, 9)
        self.assertEqual(s.fm_volume, 0.6)
        self.assertTrue(s.fm_muted)
        self.press("4", "k")
        self.assertEqual(s.mode, "FM")
        self.assertTrue(s.fm_seeking)

    def test_seek_leaves_pending_keyboard_input_in_sideband_mode(self):
        for mode in ("USB", "LSB", "CW"):
            self.app.state.mode = mode
            self.app.handle_key("j")
            self.assertEqual(self.app._input_mode(), mode)
            self.app.engine._drain_cmds()

    def test_nfm_status_shows_the_ctcss_tone_and_then_the_last_one(self):
        s = self.app.state
        s.connected, s.mode = True, "NFM"
        s.fm_status, s.voice_squelch_open = "Listening", True
        s.voice_tone_hz = s.voice_tone_last_hz = 88.5
        self.app.draw()
        self.assertIn("CTCSS 88.5 Hz", self.app.scr.dump_text())
        s.voice_tone_hz = None
        self.app.draw()
        self.assertIn("last CTCSS 88.5 Hz", self.app.scr.dump_text())
        s.voice_tone_last_hz = None
        self.app.draw()
        self.assertNotIn("CTCSS", self.app.scr.dump_text())
        text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        self.assertIn("CTCSS", text)

    def test_c5_keeps_wifi_and_video_keys(self):
        self.app.state = State()
        self.app.handle_key("5")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("mode", ("WIFI",)))
        self.app.handle_key("6")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("vtx_open", ()))
        self.assertEqual(self.app.overlay_kind, "vtx")

    def test_capture_and_mouse_keep_voice_frequency_and_fixed_rate(self):
        s = self.app.state
        s.mode, s.centre_mhz, s.rate = "NFM", 145.50625, 2
        self.app.open_overlay("capture")
        self.assertEqual(self.app._capture_settings, (145.50625, 0))
        self.assertIn("145.50625 MHz, rate 2.4 MS/s", self.app.overlay.lines[0])
        self.app.handle_key("ESC")
        self.app._plot = (10, 4, 101, 10, 145.5, 145.5125)
        self.app._handle_mouse(0, 61, 6, True)
        self.assertEqual(self.app._pointer_mhz, 145.50625)

    def test_voice_spectrum_metadata_and_controls_are_visible(self):
        s = self.app.state
        for mode in ("NFM", "AM"):
            with self.subTest(mode=mode):
                s.mode, s.centre_mhz, s.rate = mode, 145.50625, 2
                s.connected = True
                s.fm_status, s.fm_volume = "Listening", 0.4
                s.voice_squelch_db, s.voice_squelch_open = 8, True
                s.live = np.full(s.nfft, -65.0)
                s.live[600:630] = -20
                s.live_f0 = round(s.centre_mhz - 0.25, 6) - 1.2 - 2.4 / (2 * s.nfft)
                s.live_f1 = round(s.centre_mhz - 0.25, 6) + 1.2 - 2.4 / (2 * s.nfft)
                s.live_rows = 1
                s.live_measurement = SpectrumMeasurement(
                    (s.live_f0, s.live_f1, mode.lower(), s.gain, s.bandwidth, s.nfft, s.navg),
                    time.monotonic(), -65.0, (),
                )
                self.app.draw()
                text = self.app.scr.dump_text()
                for expected in (mode + " VOICE 145.50625 MHz", "volume 40%", "SQL 8 dB OPEN",
                                 "48 kHz mono", "2.4 MS/s " + mode, "6.25kHz"):
                    self.assertIn(expected, text)
                self.assertNotIn("waiting for a spectrum", text)
                self.assertIsNotNone(self.app._visible_meas_key)
                s.centre_mhz += 0.00625
                self.app.draw()
                self.assertIsNone(self.app._visible_meas_key)

    def test_compact_voice_screen_and_help_show_squelch_and_limits(self):
        s = self.app.state
        s.connected = True
        s.mode, s.fm_muted = "NFM", True
        s.voice_squelch_db, s.voice_squelch_open = 9, False
        self.app.scr.resize((40, 12))
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("SQL 9 dB closed", text)
        self.assertIn("MUTED", text)
        self.assertIn(",/.", text)
        help_text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        for expected in ("5: NFM voice", "6: AM voice", "6.25 kHz", "squelch", "encrypted"):
            self.assertIn(expected, help_text)

    def test_compact_audio_status_keeps_playback_error_and_controls_readable(self):
        self.app.scr.resize((40, 12))
        s = self.app.state
        s.connected = True
        for mode in ("FM", "NFM", "AM"):
            with self.subTest(mode=mode):
                s.mode = mode
                s.fm_status = "Audio playback needs aplay (install alsa-utils)"
                self.app.draw()
                text = self.app.scr.dump_text()
                for expected in ("aplay", "alsa-utils", "-/+ vol", "m mute"):
                    self.assertIn(expected, text)
                if mode != "FM":
                    self.assertIn("SQL 8 dB closed", text)

    def test_compact_audio_shows_receiver_failure_instead_of_stale_playback(self):
        self.app.scr.resize((40, 12))
        s = self.app.state
        for mode in ("FM", "NFM", "AM"):
            for error in ("radio failed: RTL-SDR read timed out while receiving samples", ""):
                with self.subTest(mode=mode, error=error):
                    s.mode, s.connected, s.error = mode, False, error
                    s.fm_status, s.fm_snr_db = "Playing", 25.0
                    s.fm_seeking, s.fm_scan_position, s.fm_scan_total = mode == "FM", 7, 201
                    s.voice_squelch_open = True
                    self.app.draw()
                    text = self.app.scr.dump_text()
                    for stale in ("Playing", "OPEN", "estimated SNR", "Seeking 7/201"):
                        self.assertNotIn(stale, text)
                    for expected in (("radio failed", "RTL-SDR", "timed out", "receiving samples")
                                     if error else ("connecting...",)):
                        self.assertIn(expected, text)

    def test_capture_details_survive_terminal_resize(self):
        s = self.app.state
        s.mode, s.centre_mhz, s.rate = "NFM", 145.50625, 2
        self.app.open_overlay("capture")
        self.app.scr.resize((40, 12))
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("145.50625 MHz", "rate 2.4 MS/s", "captures/*.cs8", ".sigmf-meta"):
            self.assertIn(expected, text)
        self.assertEqual(self.app._capture_settings, (145.50625, 0))
        self.app.scr.resize((124, 27))
        self.app.draw()
        self.assertIn("145.50625 MHz, rate 2.4 MS/s", self.app.scr.dump_text())


if __name__ == "__main__":
    unittest.main()
