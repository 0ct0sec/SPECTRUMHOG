# SPDX-License-Identifier: GPL-3.0-or-later
"""TETRA status distinguishes decoder failure, missing evidence and clear voice."""
from dataclasses import replace
import time
import unittest
from unittest.mock import patch

from hog.app import App, help_lines
from hog.engine import State, configure_start
from hog.radios import AIOV2_PROFILE
from hog.tetra import Snapshot, SOURCE_TTL


class TetraUITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "LIVE")
        self.app.state.centre_mhz = 433.00625

    def tetra(self, **fields):
        s = self.app.state
        s.mode, s.connected = "TETRA", True
        s.tetra_status, s.tetra_error = "Waiting for downlink", ""
        s.tetra_snapshot = replace(Snapshot(sync=True, frames=17, crc_errors=2,
                                            mcc=260, mnc=0, colour_code=0,
                                            received_at=time.monotonic()), **fields)
        return s

    def test_mode_key_posts_only_to_aio(self):
        self.app.handle_key("8")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("mode", ("TETRA",)))
        self.app.state = State()
        self.app.handle_key("8")
        self.assertTrue(self.app.engine.cmds.empty())
        self.assertIn("AIO v2", self.app.toast)

    def test_buffered_mode_tuning_and_volume_controls_use_tetra_spacing(self):
        for key in ("8", "RIGHT", "RIGHT", "LEFT", "+", "m", "k", "."):
            self.app.handle_key(key)
        self.app.engine._drain_cmds()
        s = self.app.state
        self.assertEqual((s.mode, s.centre_mhz), ("TETRA", 433.0125))
        self.assertEqual(s.fm_volume, 0.6)
        self.assertTrue(s.fm_muted)
        self.assertFalse(s.fm_seeking)
        self.assertEqual(s.voice_squelch_db, 8)
        for key in ("f", *"433.01875", "ENTER"):
            self.app.handle_key(key)
        self.app.engine._drain_cmds()
        self.assertEqual((s.mode, s.centre_mhz), ("TETRA", 433.01875))
        for key in ("3", "RIGHT", "r"):
            self.app.handle_key(key)
        self.app.engine._drain_cmds()
        self.assertEqual((s.mode, s.centre_mhz, s.rate), ("LIVE", 433.02875, 1))

    def test_wide_view_displays_received_fields_and_explicit_unknown_encryption(self):
        self.tetra()
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("8 TETRA", "TETRA 433.00625 MHz", "Experimental single-carrier",
                         "Sync: locked", "Voice frames 17", "CRC errors 2", "MCC 260", "MNC 0",
                         "colour 0", "Audio slot -- | encryption: unknown", "no trunk following", "6.25kHz"):
            self.assertIn(expected, text)
        self.assertIsNone(self.app._plot)
        self.assertIsNone(self.app._visible_meas_key)
        self.assertNotIn("waiting for a spectrum", text)

    def test_searching_does_not_show_previous_network_or_clear_encryption(self):
        self.tetra(sync=False, encrypted=False)
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("Sync: searching", text)
        self.assertNotIn("MCC 260", text)
        self.assertNotIn("encryption: clear", text)

    def test_reception_feedback_distinguishes_adc_clipping_from_sync(self):
        self.tetra(frequency_error_hz=-2490.5, sync_bursts=23, input_clipped_percent=1.25)
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("FLL offset: -2490 Hz", "Sync bursts 23", "ADC clip: 1.25%", "lower gain with g"):
            self.assertIn(expected, text)
        self.tetra(sync=False, frequency_error_hz=-2490.5, input_clipped_percent=0)
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertNotIn("-2490", text)
        for expected in ("FLL offset: -- (needs sync)", "ADC clip: 0.00%", "--ppm and antenna"):
            self.assertIn(expected, text)

    def test_clipping_warning_remains_visible_on_smallest_screen(self):
        s = self.tetra(input_clipped_percent=12.34, sync_bursts=23,
                       signalling_blocks=40, sysinfo_pdus=4, resource_pdus=9, allocation_pdus=3,
                       sysinfo_downlink_hz=433006250)
        s.tetra_status = s.tetra_snapshot.status
        self.app.scr.resize((40, 12))
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("ADC clip 12.34%", "g lowers gain", "Air encryption:", "Audio slot --",
                         "Sync bursts 23 | CRC 2"):
            self.assertIn(expected, text)

    def test_signalling_diagnostics_distinguish_blocks_pdus_and_fresh_downlink(self):
        self.tetra(signalling_blocks=40, sysinfo_pdus=4, resource_pdus=9, allocation_pdus=3,
                   sysinfo_downlink_hz=433006250)
        for size in ((124, 27), (40, 27)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.app.draw()
                text = self.app.scr.dump_text()
                self.assertIn("Signalling blocks 40 | SYSINFO 4 | RESOURCE 9 | Allocations 3"
                              if size[0] > 70 else "SIG 40 SYS 4 RES 9 ALLOC 3", text)
                self.assertIn("SYSINFO downlink: 433.00625 MHz", text)
                self.assertIn("Voice frames 17", text)
        self.tetra(sync=False, signalling_blocks=40, sysinfo_pdus=4, resource_pdus=9,
                   allocation_pdus=3, sysinfo_downlink_hz=433006250)
        self.app.draw()
        self.assertNotIn("SYSINFO downlink", self.app.scr.dump_text())

    def test_old_helpers_do_not_invent_signalling_counters(self):
        self.tetra()
        self.app.draw()
        text = self.app.scr.dump_text()
        for absent in ("Signalling blocks", "SYSINFO", "RESOURCE", "Allocations"):
            self.assertNotIn(absent, text)

    def test_stale_status_hides_lock_identity_encryption_and_reception_measurements(self):
        s = self.tetra(slot=2, encrypted=False, slot_encryption=(None, False, True, None),
                       frequency_error_hz=-2480, sync_bursts=23, input_clipped_percent=1.2,
                       signalling_blocks=40, sysinfo_pdus=4, resource_pdus=9, allocation_pdus=3,
                       sysinfo_downlink_hz=433006250,
                       received_at=10)
        s.tetra_status = s.tetra_snapshot.status
        with patch("hog.app.time.monotonic", return_value=10 + SOURCE_TTL):
            self.app.draw()
        self.assertIn("Sync: locked", self.app.scr.dump_text())
        with patch("hog.app.time.monotonic", return_value=10 + SOURCE_TTL + .01):
            self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("TETRA status stale", text)
        self.assertIn("waiting for decoder updates", text)
        for absent in ("Listening", "Sync: locked", "MCC 260", "encryption:", "FLL offset",
                       "Sync bursts", "ADC clip", "Voice frames", "Signalling blocks", "SYSINFO"):
            self.assertNotIn(absent, text)

    def test_stale_status_does_not_override_pause_disconnect_or_decoder_error(self):
        s = self.tetra(received_at=10)
        cases = [(False, False, "", "USB read timed out"),
                 (True, True, "", "PAUSED"),
                 (True, False, "TETRA decoder stopped", "TETRA decoder stopped")]
        for connected, paused, decoder_error, expected in cases:
            with self.subTest(expected=expected), patch("hog.app.time.monotonic", return_value=20):
                s.connected, s.paused = connected, paused
                s.tetra_error, s.error = decoder_error, "USB read timed out" if not connected else ""
                self.app.draw()
                text = self.app.scr.dump_text()
                self.assertIn(expected, text)
                self.assertNotIn("status stale", text)
                self.assertNotIn("MCC 260", text)

    def test_paused_disconnected_and_decoder_failure_hide_stale_metadata(self):
        s = self.tetra(encrypted=True)
        cases = [(False, False, "", "USB read timed out"),
                 (True, True, "", ""),
                 (True, False, "TETRA decoder stopped", "")]
        for connected, paused, decoder_error, error in cases:
            with self.subTest(connected=connected, paused=paused, decoder_error=decoder_error):
                s.connected, s.paused = connected, paused
                s.tetra_error, s.error = decoder_error, error
                self.app.draw()
                text = self.app.scr.dump_text()
                self.assertNotIn("Sync: locked", text)
                self.assertNotIn("MCC 260", text)
                self.assertNotIn("encryption:", text)
                self.assertIn(error or ("PAUSED" if paused else decoder_error), text)

    def test_compact_error_wraps_and_keeps_controls(self):
        s = self.tetra()
        s.tetra_error = "TETRA decoding needs a decoder on PATH; see the setup instructions"
        s.fm_muted = True
        self.app.scr.resize((40, 12))
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("MUTED", "decoder on", "PATH", "setup instructions", "-/+ volume", "m mute"):
            self.assertIn(expected, text)
        self.assertNotIn("SQL", text)

    def test_capture_uses_current_channel_at_stream_rate(self):
        s = self.tetra()
        s.rate = 2
        self.app.open_overlay("capture")
        self.assertEqual(self.app._capture_settings, (433.00625, 0))
        self.assertIn("433.00625 MHz, rate 2.4 MS/s", self.app.overlay.lines[0])

    def test_unavailable_crc_and_slot_encryption_are_not_network_claims(self):
        self.tetra(crc_errors=None, slot=2, encrypted=False)
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("CRC errors --", text)
        self.assertIn("Audio slot 2 | encryption: clear", text)
        self.assertNotIn("network clear", text)

    def test_encrypted_slots_are_visible_without_an_audio_slot_even_on_compact_screen(self):
        s = self.tetra(slot_encryption=(True, None, False, None), sync_bursts=23)
        s.tetra_status = s.tetra_snapshot.status
        for size in ((124, 27), (40, 12)):
            with self.subTest(size=size):
                self.app.scr.resize(size)
                self.app.draw()
                text = self.app.scr.dump_text()
                self.assertIn("Air encryption: 1:Y 2:? 3:N 4:?", text)
                self.assertIn("Audio slot -- | encryption: unknown", text)
                self.assertIn("Sync bursts 23", text)
                self.assertIn("CRC 2" if size[0] < 70 else "CRC errors 2", text)

    def test_help_documents_scope_and_retry(self):
        text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        for expected in ("8  TETRA", "single carrier", "no trunk following", "encrypted voice unavailable"):
            self.assertIn(expected, text)
        self.assertNotIn("TETRA", str(help_lines(124, False)))

    def test_default_snapshot_shows_waiting_without_invented_cell_or_encryption(self):
        s = self.tetra()
        s.tetra_snapshot = Snapshot()
        s.tetra_status = s.tetra_snapshot.status
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("Waiting for CRC-valid TETRA sync", text)
        self.assertIn("Sync: searching", text)
        self.assertNotIn("MCC", text)
        self.assertNotIn("Air encryption:", text)


if __name__ == "__main__":
    unittest.main()
