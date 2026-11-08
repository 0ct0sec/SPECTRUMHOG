# SPDX-License-Identifier: GPL-3.0-or-later
"""Listening dashboard actions follow the controls actually drawn on screen."""
import time
import unittest
from unittest.mock import patch

from hog.app import App
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class AirbandDashboardTests(unittest.TestCase):
    def app(self, size=(80, 24), hits=True):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", "ADSB")
        app.state.connected = True
        app.handle_key("L")
        app.engine._drain_cmds()
        now = time.monotonic()
        app.state.fm_status = "Listening"
        app.state.aircraft_audio_at = now
        app.state.fm_snr_db = 12.5
        app.state.voice_squelch_open = True
        if hits:
            app.state.aircraft_scan_hits = tuple(
                (round(121.508333 + i * .025, 6), 12.0 + i, now - i * 10)
                for i in range(8))
        return app

    def target(self, app, key):
        matches = [target for target in app.overlay.targets if target[3] == key]
        self.assertTrue(matches, "No visible pointer target for %r" % key)
        return matches[0]

    def click(self, app, target):
        x, y, width, _ = target
        app._handle_mouse(0, x + width // 2 + 1, y + 1, True)

    def queued(self, app):
        commands = []
        while not app.engine.cmds.empty():
            commands.append(app.engine.cmds.get_nowait())
        return commands

    def test_empty_dashboard_exposes_tuning_and_both_scan_modes(self):
        for size in ((80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size, hits=False)
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("MANUAL", text)
                self.assertIn("ADS-B PAUSED", text)
                for key in ("f", "s", "v"):
                    self.target(app, key)
                self.assertIn("activity", text.lower())
                self.assertIn("speech", text.lower())
                self.assertFalse(app._airband_recall)

    def test_scan_dashboard_distinguishes_sweeping_and_holding(self):
        app = self.app()
        state = app.state
        state.aircraft_scan = True
        state.aircraft_scan_position, state.aircraft_scan_total = 3, 10
        for speech, mode in ((False, "ACTIVITY"), (True, "SPEECH")):
            state.aircraft_scan_speech = speech
            for holding, phase in ((False, "SWEEP"), (True, "HOLD")):
                with self.subTest(mode=mode, phase=phase):
                    state.aircraft_scan_holding = holding
                    app.draw()
                    text = app.scr.dump_text()
                    self.assertIn(mode, text)
                    self.assertIn(phase, text)
                    self.assertIn("3/10", text)

    def test_short_dashboard_keeps_scan_progress_and_lockouts_visible(self):
        for size in ((68, 18), (80, 18), (80, 12)):
            with self.subTest(size=size):
                app = self.app(size)
                app.state.aircraft_scan = True
                app.state.aircraft_scan_holding = True
                app.state.aircraft_scan_position, app.state.aircraft_scan_total = 3, 10
                app.state.aircraft_scan_skipped = (121.508333,)
                app.state.fm_status = "Scan holding"
                app.draw()
                panel = "\n".join(line for line, _ in app.overlay.lines)
                self.assertIn("3/10", panel)
                self.assertIn("1 locked out", panel)
                self.assertLessEqual(len(app.overlay.lines), app.scr.h - 6)

    def test_listening_surface_hides_cached_map_and_keeps_shortcuts_bright(self):
        app = self.app()
        app.draw()
        screen = app.scr.dump_text()
        self.assertIn("121.500 MHz", screen.splitlines()[0])
        self.assertNotIn("1090 MHz", screen.splitlines()[0])
        self.assertFalse(app.scr.images)
        # The large panel must not cast its shadow over the persistent key bar.
        from hog import theme
        self.assertTrue(all(cell[2] == theme.MENU_BG for cell in app.scr.cells[-1]))

    def test_hit_click_uses_displayed_frequency_after_results_change(self):
        app = self.app()
        app.state.aircraft_scan = True
        app.draw()
        target = self.target(app, "1")
        displayed = app._airband_recall["1"]
        app.state.aircraft_scan_hits = app.state.aircraft_scan_hits[::-1]
        self.click(app, target)
        app.engine._drain_cmds()
        self.assertEqual(app.state.aircraft_comms_mhz, displayed)
        self.assertFalse(app.state.aircraft_scan)
        self.assertTrue(app.state.aircraft_listen)

    def test_audio_and_help_buttons_preserve_the_drawn_action(self):
        app = self.app()
        for key, command in (("m", ("fm_mute", (True,))),
                             ("SPACE", ("paused", (True,)))):
            with self.subTest(key=key):
                app.draw()
                self.click(app, self.target(app, key))
                self.assertEqual(self.queued(app), [command])
                self.assertEqual(app.overlay_kind, "airband")
        app.draw()
        self.click(app, self.target(app, "?"))
        self.assertTrue(app._airband_help)
        self.assertFalse(self.queued(app))

    def test_noise_reduction_click_preserves_the_painted_toggle_intent(self):
        app = self.app()
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                app.state.rf_denoise = enabled
                app.draw()
                target = self.target(app, "e")
                self.assertIn("[e] NR " + ("off" if enabled else "on"), app.scr.dump_text())
                app.state.rf_denoise = not enabled
                self.click(app, target)
                self.assertEqual(self.queued(app), [("rf_denoise", (not enabled,))])
                self.assertEqual(app.overlay_kind, "airband")

    def test_clicks_keep_visible_toggle_intent_after_keyboard_changes(self):
        for key in ("m", "SPACE", "s", "v"):
            for enabled in (False, True):
                for drain_first in (False, True):
                    with self.subTest(key=key, enabled=enabled, drain_first=drain_first):
                        app = self.app()
                        field = {"m": "fm_muted", "SPACE": "paused",
                                 "s": "aircraft_scan", "v": "aircraft_scan"}[key]
                        setattr(app.state, field, enabled)
                        app.state.aircraft_scan_speech = key == "v"
                        app.draw()
                        target = self.target(app, key)
                        with patch("hog.engine.speech.SpeechDetector"):
                            # The old button remains visible until redraw,
                            # whether the queued key has reached the engine.
                            app.handle_key(key)
                            if drain_first:
                                app.engine._drain_cmds()
                            self.click(app, target)
                            app.engine._drain_cmds()
                            self.assertEqual(getattr(app.state, field), not enabled)
                            if key in ("s", "v") and not enabled:
                                self.assertEqual(app.state.aircraft_scan_speech, key == "v")
                            app.draw()
                            self.click(app, self.target(app, key))
                            app.engine._drain_cmds()
                            self.assertEqual(getattr(app.state, field), enabled)

    def test_frequency_entry_blocks_pointer_actions(self):
        app = self.app()
        app.draw()
        target = self.target(app, "m")
        app.handle_key("f")
        app.draw()
        self.click(app, target)
        self.assertEqual(app.tune_entry, "")
        self.assertFalse(self.queued(app))
        self.assertFalse(app.state.fm_muted)

    def test_help_hides_hit_targets_and_cannot_recall_hidden_channels(self):
        app = self.app()
        app.draw()
        previous_hit = self.target(app, "1")
        frequency = app.state.aircraft_comms_mhz
        app.handle_key("?")
        app.draw()
        self.assertFalse(app._airband_recall)
        self.assertFalse(any(key in "12345678" for _, _, _, key in app.overlay.targets))
        app.handle_key("1")
        self.click(app, previous_hit)
        self.assertFalse(any(command == "aircraft_comms" for command, _ in self.queued(app)))
        self.assertEqual(app.state.aircraft_comms_mhz, frequency)

    def test_resize_rebuilds_targets_within_visible_screen(self):
        app = self.app((124, 27))
        app.draw()
        previous = list(app.overlay.targets)
        app.scr.resize((40, 12))
        # Resize notification can precede repaint; the old frame's controls
        # must not remain live at their previous coordinates.
        for target in previous:
            self.click(app, target)
        self.assertFalse(self.queued(app))
        app.draw()
        self.assertIn("ADS-B PAUSED", app.scr.dump_text())
        self.assertNotEqual(app.overlay.targets, previous)
        for x, y, width, key in app.overlay.targets:
            with self.subTest(key=key):
                self.assertGreaterEqual(x, 0)
                self.assertGreaterEqual(y, 0)
                self.assertGreater(width, 0)
                self.assertLessEqual(x + width, app.scr.w)
                self.assertLess(y, app.scr.h)
                if key in "12345678":
                    self.assertIn(key, app._airband_recall)
        for target in previous:
            x, y, width, _ = target
            if x + width // 2 >= app.scr.w or y >= app.scr.h:
                self.click(app, target)
        self.assertFalse(self.queued(app))

    def test_pending_resize_ignores_pointer_input_until_redraw(self):
        app = self.app((124, 27))
        app.draw()
        previous_mute = self.target(app, "m")
        # The SIGWINCH handler only sets this flag. Input is drained before
        # draw() applies the new dimensions, so the old size still matches.
        app.resized = True
        self.click(app, previous_mute)
        app._handle_mouse(64, 1, 1, True)
        self.assertFalse(self.queued(app))

        resize = app.scr.resize
        with patch.object(app.scr, "resize", side_effect=lambda: resize((80, 24))):
            app.draw()
        self.assertFalse(app.resized)
        self.click(app, self.target(app, "m"))
        self.assertEqual(self.queued(app), [("fm_mute", (True,))])

    def test_compact_hit_pages_remain_visible_and_clickable(self):
        app = self.app((40, 12))
        heard = set()
        for _ in range(8):
            app.draw()
            self.assertIn("ADS-B PAUSED", app.scr.dump_text())
            self.assertLessEqual(len(app.overlay.lines), app.scr.h - 6)
            for key, frequency in app._airband_recall.items():
                target = self.target(app, key)
                self.click(app, target)
                self.assertEqual(self.queued(app), [("aircraft_comms", (frequency,))])
                heard.add(frequency)
            app.handle_key("TAB")
        self.assertEqual(heard, {hit[0] for hit in app.state.aircraft_scan_hits})

    def test_channel_lists_share_stable_audio_and_tuning_controls(self):
        for size in ((80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                app.state.aircraft_buffer_seconds = 120
                app.draw()
                keys = {"f", "m", "SPACE", "-", "+", "C", "s", "v"}
                replay_keys = {"B", "[", "]", "{", "\\"}
                if size[0] >= 124:
                    keys.update(replay_keys)
                else:
                    keys.update(replay_keys & {key for _, _, _, key in app.overlay.targets})
                original = {key: self.target(app, key) for key in keys}
                for saved in (True, False):
                    app.handle_key("p")
                    app.draw()
                    self.assertEqual(app._airband_saved, saved)
                    for key in keys:
                        with self.subTest(saved=saved, key=key):
                            self.assertEqual(self.target(app, key), original[key])
                    self.assertTrue(app._airband_recall)

    def test_saved_channels_keep_audio_status_and_hide_inactive_measurements(self):
        for size in ((80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                state = app.state
                state.fm_muted = state.audio_record = True
                state.audio_record_seconds = 65
                app.handle_key("p")
                app.draw()
                text = "\n".join(line for line, _ in app.overlay.lines)
                for expected in ("SAVED CHANNELS", "MUTED", "REC 1:05", "OPEN", "SNR 12.5 dB"):
                    self.assertIn(expected, text)
                for inactive, expected in (("paused", "PAUSED"),
                                           ("disconnected", "USB disconnected"),
                                           ("stale", "STALE")):
                    with self.subTest(inactive=inactive):
                        state.paused = inactive == "paused"
                        state.connected = inactive != "disconnected"
                        state.error = "USB disconnected" if inactive == "disconnected" else ""
                        state.aircraft_audio_at = time.monotonic() - (6 if inactive == "stale" else 0)
                        app.draw()
                        text = "\n".join(line for line, _ in app.overlay.lines)
                        for visible in (expected, "MUTED", "REC 1:05", "SNR --"):
                            self.assertIn(visible, text)
                        self.assertNotIn("OPEN", text)
                        self.assertNotIn("12.5 dB", text)


if __name__ == "__main__":
    unittest.main()
