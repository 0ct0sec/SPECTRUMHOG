# SPDX-License-Identifier: GPL-3.0-or-later
"""Spectrum styles share acquisition history without taking over the receiver."""
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import spectrum_view
from hog.app import App
from hog.helptext import reference_lines as help_lines
from hog.engine import configure_start
from hog.proto import Spectrum
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class IsometricUITests(unittest.TestCase):
    def app(self, profile=AIOV2_PROFILE, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, "LIVE")
        app.state.connected = True
        app.engine.radio = Mock()
        return app

    def acquire(self, app, at, centre_db=-65.0):
        s = app.state
        db = np.full(s.nfft, -65.0)
        db[s.nfft // 2 + 15:s.nfft // 2 + 22] = -20
        # The engine clamps the centre bins to their neighbours against the LO spur.
        db[s.nfft // 2 - 3:s.nfft // 2 + 4] = centre_db
        app.engine.radio.spec.return_value = Spectrum(
            s.centre_mhz, s.nfft, s.profile.rates[s.rate], (db * 100).astype("<i2").tobytes())
        with patch("hog.engine.time.monotonic", return_value=at), \
                patch("hog.app.time.monotonic", return_value=at):
            app.engine._live_once()
            app.draw()

    def test_uppercase_view_key_preserves_receiver_and_lowercase_averages(self):
        for profile in (AIOV2_PROFILE, C5_PROFILE):
            with self.subTest(profile=profile.key):
                app = self.app(profile)
                before = (app.state.mode, app.state.centre_mhz, app.state.rate)
                app.handle_key("V")
                self.assertEqual(app.spectrum_style, "isometric")
                self.assertTrue(app.engine.cmds.empty())
                self.assertEqual((app.state.mode, app.state.centre_mhz, app.state.rate), before)
                navg = app.state.navg
                app.handle_key("v")
                app.engine._drain_cmds()
                self.assertNotEqual(app.state.navg, navg)
                app.handle_key("V")
                self.assertEqual(app.spectrum_style, "flat")

    def test_switching_and_paused_redraws_do_not_append_or_retimestamp_history(self):
        app = self.app()
        for at in (100, 100.3, 100.6):
            self.acquire(app, at)
        self.assertGreater(app.wf.count, 0)
        rows, times = app.wf.rows.copy(), app.wf.times.copy()
        head, count, key = app.wf.head, app.wf.count, app.wf_mode
        app.state.paused = True
        for at in (110, 120):
            app.handle_key("V")
            with patch("hog.app.time.monotonic", return_value=at):
                app.draw()
            self.assertEqual((app.wf.head, app.wf.count, app.wf_mode), (head, count, key))
            np.testing.assert_equal(app.wf.rows, rows)
            np.testing.assert_equal(app.wf.times, times)

    def test_first_verified_acquisition_survives_initial_draw_and_retune(self):
        app = self.app()
        app.handle_key("V")
        self.acquire(app, 100)
        self.assertEqual(app.wf.count, 1)
        self.assertEqual(app.wf.age_at(0, 101), 1)
        app.handle_key("RIGHT")
        app.engine._drain_cmds()
        self.acquire(app, 102)
        self.assertEqual(app.wf.count, 1)
        self.assertEqual(app.wf.age_at(0, 103), 1)

    def test_retune_hides_old_trace_and_history_until_new_acquisition(self):
        for style in ("flat", "isometric"):
            with self.subTest(style=style):
                app = self.app()
                app.spectrum_style = style
                for at in (100, 100.3):
                    self.acquire(app, at)
                app.state.paused = True
                app.state.centre_mhz += 0.01
                app.draw()
                self.assertEqual(app.wf.count, 0)
                self.assertIn("settings changed", app.scr.dump_text())
                if style == "isometric":
                    self.assertIsNone(app._plot)
                    self.assertIn("ISOMETRIC | LIVE", app.scr.dump_text())

    def test_clear_while_paused_does_not_recreate_history(self):
        app = self.app()
        for at in (100, 100.3):
            self.acquire(app, at)
        app.handle_key("V")
        app.state.paused = True
        app.handle_key("x")
        app.engine._drain_cmds()
        app.draw()
        app.draw()
        self.assertEqual(app.wf.count, 0)

    def test_auto_range_includes_only_visible_ridges_without_peak_hold(self):
        app = self.app()
        app.state.peak_hold = False
        self.acquire(app, 100)
        app.state.paused = True
        app.wf.clear()
        row = np.full(app.state.nfft, -65.)
        row[12:15] = np.nan, np.inf, -np.inf
        for i in range(65):
            # The loudest row has just fallen off the back. The next one
            # holds a single burst well away from the cursor.
            row[42] = {0: 0., 1: -3.}.get(i, -65.)
            app.wf.push(row, timestamp=100 + i * .2)
        app.handle_key("z")
        app.draw()
        self.assertEqual(app.hi_db, -12)  # flat view, live peak at -20
        app.handle_key("V")
        app.draw()
        self.assertEqual(app.hi_db, 5)
        self.assertEqual(app.lo_db, -71)
        self.assertIn("-20.00 dBFS", app.scr.dump_text())
        self.assertIn("history max -65 dB", app.scr.dump_text())

        app.handle_key("{")
        app.handle_key("{")
        app.draw()
        self.assertEqual(app.hi_db, -5)  # manual clipping is intentional
        app.handle_key("z")
        app.draw()
        self.assertEqual(app.hi_db, 5)
        app.wf.push(row, timestamp=113)
        app.draw()
        self.assertEqual(app.hi_db, -12)

    def test_front_axis_tunes_without_treating_shifted_history_as_current_frequency(self):
        app = self.app()
        self.acquire(app, 100)
        app.handle_key("V")
        app.draw()
        self.assertIsNotNone(app._plot)
        x, y, w, h, f0, f1 = app._plot
        self.assertEqual(h, 2)
        self.assertAlmostEqual(app._mhz_at(x, y), f0)
        self.assertAlmostEqual(app._mhz_at(x + w - 1, y), f1)
        self.assertIsNone(app._mhz_at(x + w // 2, y - 1))
        app._handle_mouse(0, x + w, y + 1, True)
        self.assertAlmostEqual(app._pointer_mhz, f1, places=6)

    def test_isometric_keeps_borders_and_discoverable_hotkey_after_resize(self):
        app = self.app()
        self.acquire(app, 100)
        app.handle_key("V")
        for size in ((124, 27), (80, 24), (40, 12), (160, 40)):
            with self.subTest(size=size):
                app.scr.resize(size)
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("ISOMETRIC | LIVE", text)
                self.assertIn("V flat", text)
                for row in app.scr.cells[2:-3]:
                    self.assertEqual((row[0][0], row[-1][0]), ("║", "║"))

    def test_receiver_modes_are_named_and_special_modes_are_not_replaced(self):
        app = self.app()
        app.handle_key("V")
        for mode in ("PANO", "LIVE", "FM", "NFM", "AM"):
            with self.subTest(mode=mode):
                app.state.mode = mode
                app.state.pano = app.state.live = np.full(app.state.nfft, -60.0)
                app.state.pano_f0, app.state.pano_f1 = 88, 108
                app.state.live_f0, app.state.live_f1 = 96.8, 99.2
                app.draw()
                self.assertIn("ISOMETRIC | " + mode, app.scr.dump_text())
                self.assertEqual(app.state.mode, mode)
        app.state.mode = "ADSB"
        app.handle_key("V")
        self.assertEqual(app.state.mode, "ADSB")
        self.assertTrue(app.engine.cmds.empty())

    def test_compact_waiting_message_does_not_overlap_view_header(self):
        app = self.app(size=(40, 12))
        app.spectrum_style = "isometric"
        app.state.connected = False
        app.state.error = ("Receiver disconnected while waiting for the next complete spectrum. "
                           "Check USB power and device access, then retry acquisition.")
        app.draw()
        lines = app.scr.dump_text().splitlines()
        self.assertEqual(lines[2].strip("║ "), "ISOMETRIC | LIVE | V flat")
        body = " ".join(row.strip("║ ") for row in lines[3:9])
        self.assertEqual(body.split(), app.state.error.split())

    def test_view_key_does_not_escape_overlay_or_frequency_entry(self):
        app = self.app()
        for key in ("h", "f"):
            app.handle_key(key)
            app.handle_key("V")
            self.assertEqual(app.spectrum_style, "flat")
            app.handle_key("ESC")
        for aiov2 in (False, True):
            lines = help_lines(40, aiov2)
            text = " ".join(line[0] if isinstance(line, tuple) else line for line in lines)
            self.assertIn("V", text)
            self.assertIn("isometric", text)

    def test_native_history_remains_visible_around_radio_popup(self):
        app = self.app()
        app.scr.sixel, app.scr.cell_px = True, (10, 22)
        app.handle_key("V")
        self.acquire(app, 100)
        app.scr.flush()
        self.assertEqual(len(app.scr._shown), 1)
        unobscured = app.scr._shown[0][4]
        app.handle_key("i")
        app.draw()
        app.scr.flush()
        self.assertEqual(len(app.scr._shown), 1)
        self.assertNotEqual(app.scr._shown[0][4], unobscured)
        app.handle_key("ESC")
        app.draw()
        app.scr.flush()
        self.assertEqual(len(app.scr._shown), 1)
        self.assertEqual(app.scr._shown[0][4], unobscured)

    def test_header_reports_the_strongest_history_level_at_the_cursor(self):
        app = self.app()
        app.handle_key("V")
        self.acquire(app, 100, centre_db=-30)
        self.acquire(app, 100.5)
        self.assertEqual(app.wf.count, 2)
        with patch("hog.app.time.monotonic", return_value=101):
            app.draw()
        maximum = "history max -30 dB 1.0s ago"
        header, caption = app.scr.dump_text().splitlines()[2:4]
        self.assertIn("98 MHz -65 dB", header)
        self.assertIn(maximum, header)
        self.assertNotIn("history max", caption)
        # A shorter header keeps its live readings. The maximum moves down
        # if the caption can still show both ends of the history.
        for size in ((80, 24), (60, 16), (40, 12)):
            app.scr.resize(size)
            for reference in (None, 97.8):
                with self.subTest(size=size, reference=reference):
                    app._reference_mhz = reference
                    with patch("hog.app.time.monotonic", return_value=101):
                        app.draw()
                    header, caption = app.scr.dump_text().splitlines()[2:4]
                    self.assertIn("-65 dB", header)
                    if reference is not None:
                        self.assertIn("Δ +200 kHz +0 dB", header)
                    self.assertNotIn("history max", header)
                    if size[0] >= 60:
                        self.assertIn("history 0.5-1.0s ago", caption)
                        self.assertIn("98 MHz -65 dB  pk -30", header)
                        self.assertTrue(caption.endswith(maximum + " ║"), caption)
                    else:
                        self.assertEqual(caption.strip("║ "), "dB    history 0.5-1.0s   max -30@1.0s")
        # Clearing history clears the readout; the live level remains.
        app.scr.resize((124, 27))
        app.handle_key("x")
        app.engine._drain_cmds()
        with patch("hog.app.time.monotonic", return_value=101):
            app.draw()
        self.assertNotIn("history max", app.scr.dump_text())

    def test_compact_maximum_keeps_both_ages_during_a_long_pause(self):
        app = self.app(size=(40, 12))
        app.handle_key("V")
        self.acquire(app, 100, -102)
        self.acquire(app, 112.6, -105)
        app.state.paused = True
        with patch("hog.app.time.monotonic", return_value=220):
            app.draw()
        line = app.scr.dump_text().splitlines()[3]
        self.assertIn("history 1.8m-2.0m", line)
        self.assertTrue(line.endswith("max -102@2.0m ║"), line)

    def test_detected_signals_mark_the_isometric_axis(self):
        app = self.app()
        app.handle_key("V")
        self.acquire(app, 100)
        self.assertTrue(app.signals)
        with patch("hog.app.spectrum_view.draw_isometric",
                   wraps=spectrum_view.draw_isometric) as draw:
            app.draw()
        self.assertEqual(draw.call_args.kwargs["marks"], [p.mhz for p in app.signals[:8]])
        self.assertIn("now", app.scr.dump_text().splitlines()[-5])


if __name__ == "__main__":
    unittest.main()
