# SPDX-License-Identifier: GPL-3.0-or-later
"""Speech-follow controls distinguish VAD selection from activity scanning."""
import time
import unittest

from hog.app import App, help_lines
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE


class AirbandSpeechUITests(unittest.TestCase):
    def app(self, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", "ADSB")
        app.state.connected = True
        app.handle_key("L")
        app.engine._drain_cmds()
        return app

    def panel(self, app):
        app.draw()
        self.assertLessEqual(len(app.overlay.lines), app.scr.h - 6)
        for line, _ in app.overlay.lines:
            self.assertLessEqual(len(line), app.overlay.width - 4)
        return "\n".join(line for line, _ in app.overlay.lines)

    def test_activity_and_speech_keys_route_to_distinct_commands(self):
        app = self.app()
        for key, command in (("s", "aircraft_scan"), ("v", "aircraft_speech_scan")):
            app.handle_key(key)
            self.assertEqual(app.engine.cmds.get_nowait(), (command, ()))
            self.assertEqual(app.overlay_kind, "airband")

    def test_speech_scan_badge_progress_and_hold_fit_compact_and_wide_panels(self):
        for size in ((40, 12), (60, 18), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                state = app.state
                state.aircraft_scan = state.aircraft_scan_speech = True
                state.aircraft_scan_position, state.aircraft_scan_total = 3, 10
                state.fm_status = "Scanning speech 118-137 MHz"
                self.assertIn("SPEECH 3/10", self.panel(app))
                state.aircraft_scan_holding = True
                state.voice_squelch_open = True
                state.aircraft_audio_at = time.monotonic()
                state.fm_status = "Speech scan holding"
                text = self.panel(app)
                self.assertIn("SPEECH", text)
                self.assertIn("VAD active" if size[0] < 68 else "Speech scan holding", text)
                state.voice_squelch_open = False
                state.fm_status = "Speech quiet - scan resumes in 2 s"
                self.assertIn("scan resumes in 2 s", self.panel(app))

    def test_speech_help_and_coverage_limits_remain_reachable_after_resize(self):
        app = self.app()
        app.handle_key("?")
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app.scr.resize(size)
                app._airband_page = 0
                text = []
                for _ in range(35):
                    self.panel(app)
                    text.extend(line for line, _ in app.overlay.lines[1:-1])
                    app.handle_key("TAB")
                joined = " ".join(" ".join(text).split())
                for expected in ("v: speech scan/stop", "needs WebRTC", "weak calls can be missed",
                                 "outside the current window", "1090 MHz decoding pauses"):
                    self.assertIn(expected, joined)

    def test_main_help_and_wide_footer_expose_speech_scan(self):
        text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        self.assertIn("v speech scan/stop", text)
        app = self.app()
        app.draw()
        self.assertIn("v speech", app.scr.dump_text().splitlines()[-1])


if __name__ == "__main__":
    unittest.main()
