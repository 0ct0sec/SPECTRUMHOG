# SPDX-License-Identifier: GPL-3.0-or-later
"""Readable panels and intact frames across the supported terminal sizes."""
import time
import unittest
from unittest.mock import patch

import numpy as np

from hog.app import App
from hog import actions, helptext
from tests.help_assertions import logical_text, rendered_segments
from hog.aircraft import Snapshot
from hog import theme
from hog.radios import AIOV2_PROFILE, C5_PROFILE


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
                    lines = app.overlay.lines
                    if kind == "help":
                        source = helptext.context_lines(actions.snapshot(app))
                        self.assertEqual(logical_text(lines).split(), helptext.plain(source).split())
                    for index, line in enumerate(lines):
                        app.overlay.scroll = index
                        app.draw()
                        for segment in rendered_segments(line):
                            self.assertIn(segment, app.scr.dump_text())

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

    def test_open_help_follows_the_connected_receiver_profile(self):
        for width in (40, 80, 124):
            with self.subTest(width=width):
                app = self.app((width, 24))
                app.open_overlay("help")
                for profile in (AIOV2_PROFILE, C5_PROFILE):
                    app.state.profile = profile
                    app.state.band = profile.default_band
                    app.draw()
                    expected = helptext.columns(helptext.context_lines(actions.snapshot(app)), width)
                    self.assertEqual(app.overlay.lines, expected)

    def test_open_diagnostics_keep_shortcuts_current_and_complete_after_resize(self):
        app = self.app()
        app.open_overlay("radio")
        app.engine.cmds.get_nowait()
        for profile in (AIOV2_PROFILE, C5_PROFILE, AIOV2_PROFILE):
            app.state.profile = profile
            app.state.band = profile.default_band
            for width in (40, 80, 124):
                with self.subTest(profile=profile.key, width=width):
                    app.scr.resize((width, 12))
                    app.draw()
                    text = app.scr.dump_text()
                    for hint in ("r refresh", "Esc close", "↑↓"):
                        self.assertIn(hint, text)
                    self.assertEqual("l LED" in text, profile.key == "c5")
                    self.assertNotIn("S survey", text)   # the scope is opened from the view, not from here
                    app.handle_key("r")
                    self.assertEqual(app.engine.cmds.get_nowait(), ("radio_status", ()))
                    app.handle_key("l")
                    if profile.key == "c5":
                        self.assertEqual(app.engine.cmds.get_nowait(), ("led_toggle", ()))
                    self.assertTrue(app.engine.cmds.empty())

    def test_diagnostics_ignore_old_receiver_shortcuts_before_redraw(self):
        app = self.app()
        app.open_overlay("radio")
        panel = app.overlay
        app.engine.cmds.get_nowait()
        app.state.profile = AIOV2_PROFILE
        app.state.band = "fm"
        app.handle_key("l")
        app.handle_key("S")
        self.assertIs(app.overlay, panel)
        self.assertTrue(app.engine.cmds.empty())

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
        self.assertNotIn(message, " ".join(app.overlay.lines))
        app.handle_key("END")
        app.handle_key("HOME")
        app.draw()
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
        for row in app.scr.cells[2:7]:
            self.assertEqual((row[0][0], row[-1][0]), ("║", "║"))
        app.state.profile = AIOV2_PROFILE
        app.state.band = "fm"
        app.state.mode = "LIVE"
        app.state.live = np.full(1024, -60.0)
        app.state.live_f0, app.state.live_f1 = 145.123456, 147.523456
        app.draw()
        self.assertIn("WATERFALL", app.scr.dump_text().splitlines()[5])
        self.assertEqual((app.scr.cells[5][0][0], app.scr.cells[5][-1][0]), ("║", "║"))
        self.assertEqual((app.scr.cells[8][0][0], app.scr.cells[8][-1][0]), ("║", "║"))

    def test_key_bars_show_the_actual_case_sensitive_shortcuts(self):
        app = self.app((200, 27))
        app.state.mode = "LIVE"
        app.draw()
        text = app.scr.dump_text()
        for hint in ("h Help", "q Quit", "f mhz", "g/G gain", "a agc", "r rate", "c cap", "W list", "S scope"):
            self.assertIn(hint, text)
        app.state.mode = "BLE"
        app.draw()
        self.assertIn("t hold", app.scr.dump_text())

    def test_compact_key_bar_prioritizes_current_task_and_pause(self):
        for profile in (C5_PROFILE, AIOV2_PROFILE):
            app = self.app((40, 12))
            app.state.profile = profile
            app.state.band = profile.default_band
            for mode in ("PANO", "LIVE"):
                app.state.mode = mode
                app.draw()
                bar = app.scr.dump_text().splitlines()[-1]
                for hint in ("f ", "Space pause"):
                    self.assertIn(hint, bar)
            app.scr.resize((200, 27))
            app.state.mode = "PANO"
            app.draw()
            bar = app.scr.dump_text().splitlines()[-1]
            for inactive in ("r rate", "n fft", "v avg", "t cont"):
                self.assertNotIn(inactive, bar)
            app.state.mode = "LIVE"
            app.draw()
            self.assertIn("r rate", app.scr.dump_text().splitlines()[-1])

    def test_compact_mode_bar_keeps_help_quit_and_frequency_visible(self):
        for profile, band, centre in ((C5_PROFILE, "2.4", 2437),
                                      (AIOV2_PROFILE, "fm", 98.123456)):
            for width in (40, 80, 124):
                with self.subTest(profile=profile.key, width=width):
                    app = self.app((width, 24))
                    app.state.profile, app.state.band = profile, band
                    app.state.mode, app.state.centre_mhz = "LIVE", centre
                    app.draw()
                    bar = app.scr.dump_text().splitlines()[0]
                    for hint in ("h Help", "q Quit", "%s MHz" % centre):
                        self.assertIn(hint, bar)
                    app.handle_key("h")
                    self.assertEqual(app.overlay_kind, "help")
                    app.handle_key("ESC")
                    app.handle_key("q")
                    self.assertTrue(app.quit)

    def test_mode_bar_prioritizes_and_highlights_current_workflow(self):
        for profile, mode, label in ((C5_PROFILE, "LIVE", "Spectrum"),
                                     (C5_PROFILE, "WIFI", "Wi-Fi"),
                                     (C5_PROFILE, "BLE", "Decoders"),
                                     (AIOV2_PROFILE, "FM", "Audio"),
                                     (AIOV2_PROFILE, "ADSB", "Aircraft")):
            for width in (40, 60, 80, 124):
                with self.subTest(mode=mode, width=width):
                    app = self.app((width, 24))
                    app.state.profile, app.state.band = profile, profile.default_band
                    app.state.mode = mode
                    app.draw()
                    row = app.scr.dump_text().splitlines()[0]
                    frequency = "2402 MHz" if mode == "BLE" else "2437 MHz"
                    for hint in ("/ Menu", "h Help", "q Quit", frequency):
                        self.assertIn(hint, row)
                    if width >= 60:
                        self.assertIn(label, row)
                        start = row.index(label)
                        self.assertTrue(all(cell[2] == theme.SELECT_BG
                                            for cell in app.scr.cells[0][start:start + len(label)]))

    def test_modal_bars_advertise_back_and_global_quit(self):
        for kind in ("features", "help", "log", "survey", "radio", "aps", "capture", "vtx", "airband", "aircraft"):
            for size in ((40, 12), (124, 27)):
                with self.subTest(kind=kind, size=size):
                    app = self.app(size)
                    if kind in ("airband", "aircraft"):
                        app.state.profile = AIOV2_PROFILE
                        app.state.band, app.state.mode = "fm", "ADSB"
                        app.state.centre_mhz = 1090
                        app.state.aircraft_snapshot = Snapshot(
                            ({"hex": "ABC123", "seen": 0},), 1, time.monotonic())
                    app.open_overlay(kind)
                    app.draw()
                    header = app.scr.dump_text().splitlines()[0]
                    footer = "".join(cell[0] for cell in app.scr.cells[-1])
                    for hint in ("Esc Back", "F10 Quit", "MHz"):
                        self.assertIn(hint, header)
                    for inactive in ("/ Menu", "q Quit", "Spectrum"):
                        self.assertNotIn(inactive, header)
                    self.assertEqual("h Help" in header, kind not in ("help", "airband"))
                    if kind == "airband" and size[1] < 18:
                        self.assertIn("n lockout", footer)
                    elif kind == "aircraft":
                        self.assertIn("Space pause", footer)
                        app.handle_key("SPACE")
                        app.engine._drain_cmds()
                        app.draw()
                        self.assertIn("Space resume", app.scr.dump_text().splitlines()[-1])
                    else:
                        self.assertFalse(footer.strip())
                    app.handle_key("ESC")
                    self.assertIsNone(app.overlay)
                    self.assertFalse(app.quit)
                    app.open_overlay(kind)
                    app.handle_key("F10")
                    self.assertTrue(app.quit)

    def test_compact_titles_keep_the_workflow_and_operating_state(self):
        for profile, modes in ((C5_PROFILE, ("PANO", "LIVE", "BLE", "WIFI")),
                               (AIOV2_PROFILE, ("PANO", "LIVE", "FM", "NFM", "AM", "ADSB"))):
            for mode in modes:
                for paused in (False, True):
                    with self.subTest(profile=profile.key, mode=mode, paused=paused):
                        app = self.app((40, 12))
                        app.state.profile, app.state.band = profile, profile.default_band
                        app.state.mode, app.state.paused = mode, paused
                        app.state.centre_mhz = 2437 if profile.key == "c5" else 98.123456
                        app.state.fm_muted = True
                        app.state.audio_record = True
                        app.state.audio_record_seconds = 65
                        app.draw()
                        title = app.scr.dump_text().splitlines()[1]
                        label = {"PANO": "PANORAMA", "WIFI": "WI-FI SURVEY", "ADSB": "ADS-B"}.get(mode, mode)
                        self.assertIn(label, title)
                        if paused:
                            self.assertIn("PAUSED", title)
                        elif mode in ("FM", "NFM", "AM"):
                            self.assertIn("MUTED", title)
                            self.assertIn("REC 1:05", title)
                        self.assertTrue(title.startswith("▐ "), title)
                        self.assertNotIn("..", title)

    def test_panel_help_yields_to_a_long_exact_frequency_in_compact_header(self):
        app = self.app((40, 12))
        app.state.profile, app.state.band = AIOV2_PROFILE, "fm"
        app.state.mode, app.state.centre_mhz = "LIVE", 1740.123456
        app.open_overlay("log")
        app.draw()
        header = app.scr.dump_text().splitlines()[0]
        for hint in ("Esc Back", "F10 Quit", "1740.123456 MHz"):
            self.assertIn(hint, header)
        app.scr.resize((80, 24))
        app.draw()
        self.assertIn("h Help", app.scr.dump_text().splitlines()[0])
        parent = app.panel
        app.handle_key("h")
        app.draw()
        self.assertNotIn("h Help", app.scr.dump_text().splitlines()[0])
        app.handle_key("ESC")
        self.assertIs(app.panel, parent)

    def test_frequency_entry_bars_follow_input_until_cancelled(self):
        for kind in (None, "vtx", "airband"):
            with self.subTest(kind=kind):
                app = self.app((40, 12))
                app.state.profile = AIOV2_PROFILE if kind != "vtx" else C5_PROFILE
                app.state.band = app.state.profile.default_band
                app.state.mode = "ADSB" if kind == "airband" else "LIVE"
                app.state.centre_mhz = 1739.123456 if kind != "vtx" else 5880
                if kind:
                    app.open_overlay(kind)
                panel = app.overlay
                app.handle_key("f")
                app.draw()
                header, *_, footer = app.scr.dump_text().splitlines()
                for hint in ("Esc Cancel", "F10 Quit", "MHz"):
                    self.assertIn(hint, header)
                for hint in ("Enter tune", "Esc cancel"):
                    self.assertIn(hint, footer)
                self.assertNotIn("Space", footer)
                app.handle_key("ESC")
                self.assertIsNone(app.tune_entry)
                self.assertIs(app.overlay, panel)
                app.draw()
                header = app.scr.dump_text().splitlines()[0]
                self.assertIn("Esc Back" if kind else "/ Menu", header)

    def test_footer_uses_the_drawn_pause_audio_and_hopping_state(self):
        app = self.app()
        app.state.paused = True
        app.draw()
        self.assertIn("Space resume", app.scr.dump_text().splitlines()[-1])
        app.state.mode = "BLE"
        for hopping, label in ((False, "t hop"), (True, "t hold")):
            app.state.ble_hop = hopping
            app.draw()
            self.assertIn(label, app.scr.dump_text().splitlines()[-1])
        app.state.profile, app.state.band, app.state.mode = AIOV2_PROFILE, "fm", "FM"
        app.state.centre_mhz = 98
        app.scr.resize((40, 12))
        for muted, label in ((True, "m unmute"), (False, "m mute")):
            app.state.fm_muted = muted
            app.draw()
            self.assertIn(label, app.scr.dump_text().splitlines()[-1])

    def test_channel_panel_preserves_occupancy_and_selection_after_resize(self):
        app = self.app()
        app.state.pano = np.full(600, -60.0)
        app.state.pano[140:230] = -20.0
        app.state.pano_rows = 1
        app.state.pano_measurement = app.engine._measure_spectrum(
            app.state.pano, app.state.pano_f0, app.state.pano_f1, "pano", time.monotonic())
        app.draw()
        app.open_overlay("channels")
        app.overlay.selected = next(i for i, channel in enumerate(app.panel.items, 1)
                                    if channel.number == 6)
        for size in ((40, 12), (124, 27), (40, 24)):
            app.scr.resize(size)
            app.draw()
            channel = app.panel.items[app.overlay.selected - 1]
            self.assertEqual(channel.number, 6)
            line = app.overlay.lines[app.overlay.selected]
            self.assertIn("100%", line)
            self.assertIn(line, app.scr.dump_text())
            self.assertIn("Esc close", app.scr.dump_text())
        with patch.object(app._occ, "snapshot", return_value=(2, {}, True)):
            app.draw()
        self.assertIn("incomplete", app.scr.dump_text())
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("tune", (2437.0,)))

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
