# SPDX-License-Identifier: GPL-3.0-or-later
"""Listening controls and scan results stay reachable on small terminals."""
import time
import unittest
from unittest.mock import patch

from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class AirbandPanelTests(unittest.TestCase):
    def app(self, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", "ADSB")
        app.state.connected = True
        app.handle_key("L")
        app.engine._drain_cmds()
        app.state.fm_status = "Listening - airband AM voice"
        app.state.voice_squelch_open = True
        app.state.fm_snr_db = 12.5
        now = time.monotonic()
        app.state.aircraft_audio_at = now
        app.state.aircraft_scan_hits = tuple((round(121.508333 + i * .025, 6), 12 + i, now - 30)
                                            for i in range(8))
        return app

    def assert_fits(self, app):
        app.draw()
        self.assertLessEqual(len(app.overlay.lines), app.scr.h - 6)
        self.assertEqual(app.overlay.scroll, 0)
        screen = app.scr.dump_text()
        for line, _ in app.overlay.lines:
            self.assertLessEqual(len(line), app.overlay.width - 4)
            self.assertIn(line, screen)
        self.assertIn("Esc / L resume 1090 MHz", screen)

    def test_every_hit_and_help_page_remains_reachable_after_resize(self):
        app = self.app()
        for size in ((40, 12), (60, 18), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app.scr.resize(size)
                heard = set()
                for _ in range(8):
                    self.assert_fits(app)
                    heard.update(app._airband_recall.values())
                    app.handle_key("TAB")
                self.assertEqual(heard, {hit[0] for hit in app.state.aircraft_scan_hits})
                app.handle_key("?")
                help_text = []
                for _ in range(30):
                    self.assert_fits(app)
                    self.assertFalse(app._airband_recall)
                    help_text.extend(line for line, _ in app.overlay.lines)
                    app.handle_key("TAB")
                for control in ("Home/End", "N: next", "r: clear", "d: scan reply wait", "Space:", "g/G:", "127.833333"):
                    self.assertIn(control, " ".join(help_text))
                app.handle_key("?")

    def test_recall_uses_the_displayed_channel_when_scan_results_change(self):
        app = self.app((40, 12))
        app.state.aircraft_scan = True
        app.draw()
        shown = app._airband_recall["1"]
        app.state.aircraft_scan_hits = app.state.aircraft_scan_hits[::-1]
        app.handle_key("1")
        app.engine._drain_cmds()
        self.assertEqual(app.state.aircraft_comms_mhz, shown)
        self.assertFalse(app.state.aircraft_scan)
        self.assertTrue(app.state.aircraft_listen)
        # Hidden numbers cannot tune a channel the operator has not seen.
        app.handle_key("8")
        self.assertTrue(app.engine.cmds.empty())
        app.draw()
        self.assertIn("listen 121.508333 MHz", app.scr.dump_text())

    def test_compact_frequency_entry_and_validation_remain_visible(self):
        app = self.app((40, 12))
        app.handle_key("f")
        for key in "127.833333":
            app.handle_key(key)
        app.draw()
        self.assertIn("MHz 127.833333_ Enter/Esc", app.scr.dump_text())
        app.handle_key("ENTER")
        app.engine._drain_cmds()
        self.assertEqual(app.state.aircraft_comms_mhz, 127.833333)
        app.handle_key("f")
        for key in "28.9":
            app.handle_key(key)
        app.handle_key("ENTER")
        app.draw()
        self.assertIn("airband audio tunes 29.05", app.scr.dump_text())
        self.assertEqual(app.state.aircraft_comms_mhz, 127.833333)
        app.handle_key("f")
        app.handle_key("ESC")
        self.assertIsNone(app.tune_entry)
        self.assertTrue(app.state.aircraft_listen)

    def test_inactive_reception_hides_old_signal_readings(self):
        for state, expected in (({"paused": True}, "PAUSED"),
                                ({"connected": False, "error": "USB disconnected"}, "USB disconnected"),
                                ({"error": "Audio output failed", "aircraft_audio_at": 0}, "Audio output failed")):
            with self.subTest(state=state):
                app = self.app()
                for field, value in state.items():
                    setattr(app.state, field, value)
                app.draw()
                panel = "\n".join(line for line, _ in app.overlay.lines)
                self.assertIn(expected, panel)
                self.assertIn("SNR --", panel)
                self.assertNotIn("OPEN", panel)
                self.assertNotIn("12.5 dB", panel)

    def test_capture_error_keeps_fresh_audio_measurements_visible(self):
        app = self.app()
        app.state.error = "cannot save capture: disk full"
        app.draw()
        panel = "\n".join(line for line, _ in app.overlay.lines)
        self.assertIn("cannot save capture: disk full", panel)
        self.assertIn("OPEN | SNR 12.5 dB", panel)

    def test_stalled_audio_hides_old_signal_and_recovers_on_new_samples(self):
        app = self.app()
        app.state.aircraft_audio_at = 100
        with patch("hog.app.time.monotonic", return_value=106):
            app.draw()
            panel = "\n".join(line for line, _ in app.overlay.lines)
            self.assertIn("STALE - waiting for fresh airband audio", panel)
            self.assertIn("SNR --", panel)
            self.assertNotIn("OPEN", panel)
            app.state.aircraft_audio_at = 106
            app.draw()
        panel = "\n".join(line for line, _ in app.overlay.lines)
        self.assertIn("Listening - airband AM voice", panel)
        self.assertIn("OPEN | SNR 12.5 dB", panel)
        self.assertNotIn("STALE", panel)

    def test_compact_sweep_progress_and_lockouts_are_visible(self):
        app = self.app((40, 12))
        s = app.state
        s.aircraft_scan = True
        s.aircraft_scan_position, s.aircraft_scan_total = 3, 10
        s.aircraft_scan_skipped = (s.aircraft_scan_hits[0][0],)
        app.draw()
        panel = "\n".join(line for line, _ in app.overlay.lines)
        self.assertIn("SCAN 3/10 | 1 locked out", panel)
        self.assertIn("1x 121.508333 MHz", panel)
        self.assertIn("SQL 8 -- | SNR --", panel)
        s.aircraft_scan_holding = True
        app.draw()
        self.assertIn("HOLD - channel above squelch", app.scr.dump_text())

    def test_scan_controls_are_routed_without_closing_listening(self):
        app = self.app()
        for key, command in (("N", "aircraft_scan_next"), ("n", "aircraft_scan_skip"),
                             ("r", "aircraft_scan_clear"), ("d", "aircraft_scan_delay")):
            app.handle_key(key)
            self.assertEqual(app.engine.cmds.get_nowait(), (command, ()))
            self.assertEqual(app.overlay_kind, "airband")

    def test_reply_wait_setting_is_visible_at_every_size(self):
        app = self.app()
        for size in ((40, 12), (60, 18), (68, 12), (72, 24), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app.scr.resize(size)
                for scanning in (False, True):
                    app.state.aircraft_scan = scanning
                    app.state.aircraft_scan_holding = scanning
                    app.state.aircraft_scan_position, app.state.aircraft_scan_total = 10, 10
                    app.state.aircraft_comms_mhz = 121.508333
                    app.state.aircraft_scan_skipped = (120.0,)
                    app.state.aircraft_scan_delay_s = 10.0
                    self.assert_fits(app)
                    self.assertIn("d wait 10s", app.scr.dump_text())


if __name__ == "__main__":
    unittest.main()
