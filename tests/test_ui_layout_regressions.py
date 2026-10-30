# SPDX-License-Identifier: GPL-3.0-or-later
"""Readable panels and intact frames across the supported terminal sizes."""
import unittest
from unittest.mock import patch

import numpy as np

from hog.app import App, HELP
from hog.radios import AIOV2_PROFILE


class UiLayoutRegressions(unittest.TestCase):
    def app(self, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        return app

    def test_c5_prose_panels_keep_every_line_reachable_after_resize(self):
        for kind in ("help", "radio", "survey"):
            with self.subTest(kind=kind):
                app = self.app()
                app.open_overlay(kind)
                for size in ((40, 12), (80, 24), (124, 27)):
                    app.scr.resize(size)
                    app.draw()
                    if kind == "help" and size[0] >= 124:
                        continue  # Wide help uses two columns of segments.
                    lines = [line[0] if isinstance(line, tuple) else line
                             for line in app.overlay.lines]
                    if kind == "help":
                        source = [line[0] if isinstance(line, tuple) else line for line in HELP]
                        self.assertEqual(" ".join(lines).split(), " ".join(source).split())
                    for index, line in enumerate(lines):
                        app.overlay.scroll = index
                        app.draw()
                        self.assertIn(line, app.scr.dump_text())

    def test_compact_network_list_keeps_names_and_selection_when_resized(self):
        app = self.app()
        first = ("aa:bb:cc:dd:ee:01", 2412, -30, 20, "First network")
        second = ("aa:bb:cc:dd:ee:02", 5180, -40, 80, "Second network")
        app.state.aps = [first, second]
        app.open_overlay("aps")
        app.handle_key("DOWN")
        app.state.aps.reverse()
        app.scr.resize((40, 12))
        app.draw()
        text = app.scr.dump_text()
        for fragment in ("First network", "Second network", "5180", "-40", "SSID"):
            self.assertIn(fragment, text)
        app.scr.resize((124, 27))
        app.draw()
        self.assertIn(second[0], app.scr.dump_text())
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("tune", (5180.0,)))

    def test_log_updates_while_open_and_wraps_long_messages(self):
        app = self.app((40, 12))
        app.open_overlay("log")
        app.draw()
        app.state.log.extend("event %02d" % n for n in range(12))
        app.draw()
        self.assertIn("event 11", app.scr.dump_text())
        app.handle_key("HOME")
        app.draw()
        self.assertIn("event 00", app.scr.dump_text())
        message = "Receiver disconnected while waiting for a complete spectrum; reconnecting now."
        app.state.log.append(message)
        app.draw()
        self.assertIn("event 00", app.scr.dump_text())
        self.assertNotIn("reconnecting now.", app.scr.dump_text())
        for index, line in enumerate(app.overlay.lines):
            app.overlay.scroll = index
            app.draw()
            self.assertIn(line, app.scr.dump_text())
        self.assertIn(message, " ".join(app.overlay.lines))
        app.scr.resize((124, 27))
        app.handle_key("END")
        app.draw()
        self.assertIn(message, app.scr.dump_text())

    def test_long_waiting_messages_and_fractional_spans_preserve_frame_edges(self):
        app = self.app((40, 12))
        app.state.error = "Radio disconnected while waiting for the next complete spectrum; reconnecting."
        app.draw()
        for word in ("Radio", "disconnected", "spectrum;", "reconnecting."):
            self.assertIn(word, app.scr.dump_text())
        for row in app.scr.cells[2:8]:
            self.assertEqual((row[0][0], row[-1][0]), ("║", "║"))
        app.state.profile = AIOV2_PROFILE
        app.state.band = "fm"
        app.state.mode = "LIVE"
        app.state.live = np.full(1024, -60.0)
        app.state.live_f0, app.state.live_f1 = 145.123456, 147.523456
        app.draw()
        self.assertEqual((app.scr.cells[8][0][0], app.scr.cells[8][-1][0]), ("╠", "╣"))

    def test_key_bars_show_the_actual_case_sensitive_shortcuts(self):
        app = self.app((200, 27))
        app.draw()
        text = app.scr.dump_text()
        for hint in ("h Help", "q Quit", "f mhz", "g/G gain", "a agc", "r rate", "c cap", "W list", "S scan"):
            self.assertIn(hint, text)
        app.state.mode = "BLE"
        app.draw()
        self.assertIn("t hop", app.scr.dump_text())

    def test_waterfall_retains_peaks_when_other_frames_have_missing_bins(self):
        app = self.app()
        with patch("hog.app.time.monotonic", return_value=10):
            app.draw()
        app._wf_last = 10
        for at, row in ((10.05, [-20, np.nan, np.nan]), (10.10, [np.nan, -30, np.nan])):
            app.state.wf_acc = np.resize(row, app.wf.width)
            with patch("hog.app.time.monotonic", return_value=at):
                app.draw()
        with patch("hog.app.time.monotonic", return_value=10.30):
            app.draw()
        np.testing.assert_equal(app.wf.row_at(0)[:3], [-20, -30, np.nan])


if __name__ == "__main__":
    unittest.main()
