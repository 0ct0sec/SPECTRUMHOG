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
        app.state.fm_status = "Listening"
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

    def test_record_button_and_readout_follow_the_recording_state(self):
        app = self.app()
        app.draw()
        self.assertIn("[C] Record", app.scr.dump_text())
        app.handle_key("C")
        self.assertEqual(app.engine.cmds.get_nowait(), ("audio_record", ()))
        app.state.audio_record, app.state.audio_record_seconds = True, 65.0
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("[C] Stop rec", text)
        self.assertIn("| REC 1:05", text)
        for size in ((40, 12), (40, 24), (60, 18)):
            with self.subTest(size=size):
                app.scr.resize(size)
                self.assert_fits(app)
                self.assertIn("REC 1:05", app.scr.dump_text())

    def test_buffer_and_replay_state_fit_without_hiding_compact_results(self):
        app = self.app()
        app.state.aircraft_buffer_seconds = 125
        for size in ((40, 12), (40, 24), (60, 18), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app.scr.resize(size)
                for lag, label in ((None, "LIVE"), (15, "REPLAY")):
                    app.state.aircraft_replay_seconds = lag
                    self.assert_fits(app)
                    text = app.scr.dump_text()
                    self.assertIn(label, text)
                    self.assertIn("2:05/5:00", text)
                    self.assertIn("ADS-B PAUSED", text)
                    self.assertTrue(app._airband_recall)
                    # The receiver's current measurements are still live;
                    # replay is not evidence about the currently tuned RF.
                    self.assertIn("121.500 MHz", text)
                    self.assertIn("SNR 12.5 dB", text)
                    if size[0] >= 80 and lag is not None:
                        self.assertIn("REPLAY -0:15", text)
                app.state.aircraft_buffer = False
                app.state.aircraft_replay_seconds = None
                self.assert_fits(app)
                self.assertIn("BUF off", app.scr.dump_text())
                app.state.aircraft_buffer = True

    def test_buffer_and_replay_keys_only_route_to_airband_audio(self):
        app = self.app()
        app.handle_key("B")
        self.assertEqual(app.engine.cmds.get_nowait(), ("aircraft_buffer", ()))
        for key in ("[", "]", "{", "}", "\\"):
            app.handle_key(key)
            self.assertEqual(app.engine.cmds.get_nowait(), ("aircraft_replay", (key,)))
            self.assertEqual(app.overlay_kind, "airband")
        self.assertIsNone(app._aircraft_replay_at)

    def test_buffer_click_preserves_painted_intent_and_replay_controls_are_clickable(self):
        app = self.app()
        app.state.aircraft_buffer_seconds = 120
        self.assert_fits(app)
        targets = {key: (x, y, width) for x, y, width, key in app.overlay.targets}
        self.assertIn("[B] Buffer off", app.scr.dump_text())
        # A state update after paint must not invert the action on the label.
        app.state.aircraft_buffer = False
        for key in ("B", "[", "]", "{", "\\"):
            self.assertIn(key, targets)
            x, y, width = targets[key]
            app._handle_mouse(0, x + width, y + 1, True)
            expected = ("aircraft_buffer", (False,)) if key == "B" else ("aircraft_replay", (key,))
            self.assertEqual(app.engine.cmds.get_nowait(), expected)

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
                seen_pages = set()
                for _ in range(500):
                    self.assert_fits(app)
                    self.assertFalse(app._airband_recall)
                    page = tuple(app.overlay.lines)
                    if page in seen_pages:
                        break
                    seen_pages.add(page)
                    help_text.extend(line for line, _ in app.overlay.lines[1:-1])
                    app.handle_key("TAB")
                else:
                    self.fail("Listening help did not return to its first page")
                text = " ".join(" ".join(help_text).split())
                for control in ("Home / End: Airband edges", "N: Next channel", "r: Clear lockouts",
                                "d: Scan reply wait", "Space:", "g: Gain down", "G: Gain up", "127.833333",
                                "B: Five-minute voice buffer", "[ / ] move -/+10 seconds", "earlier channels"):
                    self.assertIn(control, text)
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
        self.assertIn("Listening", panel)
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

    def test_gain_controls_show_the_selected_gain_and_auto_mode_at_every_size(self):
        app = self.app()
        s = app.state
        s.gain_values, s.gain_range = (0, 90, 496), (0, 2, 1)
        s.aircraft_comms_mhz = 121.508333
        for size in ((40, 12), (60, 18), (68, 12), (72, 24), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app.scr.resize(size)
                s.gain = 0
                for key, expected in (("G", "gain 9.0 dB"), ("G", "gain 49.6 dB"),
                                      ("g", "gain 9.0 dB"), ("a", "AGC")):
                    app.handle_key(key)
                    app.engine._drain_cmds()
                    self.assert_fits(app)
                    panel = "\n".join(line for line, _ in app.overlay.lines)
                    self.assertIn(expected, panel)
                    self.assertIn("121.508333 MHz", panel)
                    self.assertIn("d wait 3s", panel)
                    if key == "a":
                        self.assertNotIn("gain 9.0 dB", panel)

    def test_unknown_gain_table_shows_index_without_inventing_decibels(self):
        app = self.app((40, 12))
        app.state.gain_values, app.state.gain = (), 4
        self.assert_fits(app)
        panel = "\n".join(line for line, _ in app.overlay.lines)
        self.assertIn("gain 4", panel)
        self.assertNotIn("gain 4 dB", panel)

    def test_narrow_dashboard_reflows_complete_audio_and_scan_controls(self):
        for size in ((40, 24), (68, 24)):
            with self.subTest(size=size):
                app = self.app(size)
                app.state.aircraft_scan = True
                app.state.aircraft_scan_delay_s = 10
                app.state.paused = app.state.fm_muted = True
                self.assert_fits(app)
                targets = {key: (x, y, width) for x, y, width, key in app.overlay.targets}
                commands = {
                    "m": ("fm_mute", (False,)), "SPACE": ("paused", (False,)),
                    "-": ("fm_volume", (-0.1,)), "+": ("fm_volume", (0.1,)),
                    ",": ("voice_squelch", (-1,)), ".": ("voice_squelch", (1,)),
                    "N": ("aircraft_scan_next", ()), "n": ("aircraft_scan_skip", ()),
                    "d": ("aircraft_scan_delay", ()), "r": ("aircraft_scan_clear", ()),
                }
                if size[0] == 68:
                    commands.update({key: ("aircraft_comms_step", (key,))
                                     for key in ("LEFT", "RIGHT", "UP", "DOWN")})
                    commands["B"] = ("aircraft_buffer", (False,))
                for key, command in commands.items():
                    with self.subTest(key=key):
                        self.assertIn(key, targets)
                        x, y, width = targets[key]
                        # Click the label's last cell too: wrapped targets
                        # must cover the full visible button, on its new row.
                        app._handle_mouse(0, x + width, y + 1, True)
                        self.assertEqual(app.engine.cmds.get_nowait(), command)
                self.assertTrue(app.engine.cmds.empty())

    def test_short_dashboard_keeps_pairs_whole_and_all_hits_reachable(self):
        for size in ((40, 18), (40, 19), (40, 20), (60, 18), (68, 18), (68, 20), (80, 18)):
            with self.subTest(size=size):
                app = self.app(size)
                app.state.aircraft_scan = True
                app.state.aircraft_scan_holding = True
                app.state.aircraft_scan_position, app.state.aircraft_scan_total = 3, 10
                app.state.aircraft_scan_skipped = (121.508333,)
                app.state.aircraft_scan_delay_s = 10
                app.state.paused = app.state.fm_muted = True
                heard = set()
                for _ in range(8):
                    self.assert_fits(app)
                    targets = {key for _, _, _, key in app.overlay.targets}
                    for minus, plus in (("-", "+"), (",", "."), ("LEFT", "RIGHT"), ("DOWN", "UP")):
                        self.assertEqual(minus in targets, plus in targets)
                    self.assertTrue({"m", "SPACE", "N", "n", "d", "r", "?", "TAB"} <= targets)
                    text = app.scr.dump_text()
                    self.assertIn("3/10", text)
                    self.assertIn("1 locked out", text)
                    heard.update(app._airband_recall.values())
                    app.handle_key("TAB")
                self.assertEqual(heard, {hit[0] for hit in app.state.aircraft_scan_hits})

    def test_scan_controls_distinguish_lockout_from_next_without_a_duplicate_key_bar(self):
        app = self.app()
        app.state.aircraft_scan = True
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app.scr.resize(size)
                self.assert_fits(app)
                bar = "".join(cell[0] for cell in app.scr.cells[-1])
                if size[1] < 18:
                    self.assertIn("n lockout", bar)
                    self.assertIn("N next", bar)
                else:
                    self.assertFalse(bar.strip())
                    self.assertIn("[n] Lockout", app.scr.dump_text())
                    self.assertIn("[N] Next", app.scr.dump_text())


if __name__ == "__main__":
    unittest.main()
