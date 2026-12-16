# SPDX-License-Identifier: GPL-3.0-or-later
"""Spectrum measurements and history survive changes in display geometry."""
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import theme
from hog.app import App
from hog.engine import configure_start
from hog.proto import Capture, Spectrum
from hog.radios import AIOV2_PROFILE, C5_PROFILE
from hog.widgets import resample_max


class SpectrumAuditTests(unittest.TestCase):
    def app(self, profile=AIOV2_PROFILE, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, "LIVE")
        app.state.connected = True
        app.engine.radio = Mock()
        return app

    def acquire(self, app, at, values=None):
        s = app.state
        if values is None:
            values = np.full(s.nfft, -65.0)
            values[17] = -20
        app.engine.radio.spec.return_value = Spectrum(
            s.centre_mhz, s.nfft, s.profile.rates[s.rate],
            (values * 100).astype("<i2").tobytes())
        with patch("hog.engine.time.monotonic", return_value=at):
            app.engine._live_once()
            app.draw()

    def test_resize_and_view_switch_preserve_source_bins_and_acquisition_ages(self):
        for profile in (AIOV2_PROFILE, C5_PROFILE):
            for style in ("flat", "isometric"):
                with self.subTest(profile=profile.key, style=style):
                    app = self.app(profile)
                    app.spectrum_style = style
                    for at in (100, 100.3, 100.6):
                        self.acquire(app, at)
                    app.state.paused = True
                    rows, times = app.wf.rows.copy(), app.wf.times.copy()
                    head, count = app.wf.head, app.wf.count
                    self.assertEqual(app.wf.width, app.state.nfft)
                    self.assertEqual(np.count_nonzero(app.wf.row_at(0) == -20), 1)
                    for size in ((40, 12), (160, 40), (80, 24), (124, 27)):
                        app.scr.resize(size)
                        app.handle_key("V")
                        with patch("hog.app.time.monotonic", return_value=110):
                            app.draw()
                        self.assertEqual((app.wf.head, app.wf.count), (head, count))
                        np.testing.assert_equal(app.wf.rows, rows)
                        np.testing.assert_equal(app.wf.times, times)
                        self.assertAlmostEqual(app.wf.age_at(0, 110), 9.4)
                        self.assertIsNotNone(app._plot)

    def test_resize_retains_pending_transient_and_its_original_timestamp(self):
        app = self.app()
        self.acquire(app, 100)
        burst = np.full(app.state.nfft, -65.0)
        burst[57] = -5
        self.acquire(app, 100.1, burst)
        app.state.paused = True
        pending = app._wf_pending.copy()
        app.scr.resize((40, 12))
        with patch("hog.app.time.monotonic", return_value=100.15):
            app.draw()
        np.testing.assert_equal(app._wf_pending, pending)
        self.assertEqual(app.wf.count, 1)
        app.handle_key("V")
        app.scr.resize((160, 40))
        with patch("hog.app.time.monotonic", return_value=101):
            app.draw()
        self.assertEqual(app.wf.count, 2)
        self.assertIsNone(app._wf_pending)
        self.assertEqual(app.wf.row_at(0)[57], -5)
        self.assertAlmostEqual(app.wf.age_at(0, 101), .9)

    def test_native_plot_tracks_a_peak_moving_within_one_character(self):
        app = self.app()
        app.scr.sixel, app.scr.cell_px = True, (10, 22)
        app.show_labels = app.state.peak_hold = False
        columns, images = [], []
        for index in (20, 25):
            values = np.full(app.state.nfft, -68.)
            values[index] = -12
            self.acquire(app, 100 + index, values)
            columns.append(resample_max(values, app._plot[2]))
            images.append(app.scr.images[0][4])
        np.testing.assert_array_equal(*columns)
        self.assertNotEqual(*images)

    def test_native_age_labels_follow_the_visible_samples_and_fallback(self):
        app = self.app()
        app.scr.sixel, app.scr.cell_px = True, (10, 22)
        app.draw()
        self.assertIn("HI", app.scr.dump_text())
        self.assertFalse(app.scr.images)
        self.acquire(app, 100)
        app.state.paused = True
        app.wf.clear()
        for i in range(60):
            app.wf.push(app.state.live, timestamp=100 + i)
        for native, middle, bottom in ((True, "29s", "51s"), (False, "7s", "13s")):
            app.scr.sixel, app.scr.cell_px = native, (10, 22)
            with patch("hog.app.time.monotonic", return_value=159):
                app.draw()
            lines = app.scr.dump_text().splitlines()
            top = next(i for i, line in enumerate(lines) if "WATERFALL" in line) + 1
            self.assertIn("now", lines[top])
            self.assertIn(middle, lines[top + 3])
            self.assertIn(bottom, lines[top + 6])
            self.assertIn("MHz", lines[top + 8])
            if native:
                x, _, width, *_ = app._plot
                self.assertEqual(app.scr.images[1][:4], (x, top, width, 7))
            else:
                self.assertFalse(app.scr.images)

    def test_native_automatic_scale_ignores_subpixel_drift_only(self):
        app = self.app()
        app.scr.sixel, app.scr.cell_px = True, (10, 22)
        self.acquire(app, 100)
        app.state.paused = True
        app._range_snap = 0
        with patch.object(app, "_range", side_effect=[(-70, 0), (-70.01, .01), (-75, 0)]):
            app.draw()
            images = [img[4] for img in app.scr.images[:2]]
            app.draw()
            self.assertEqual(images, [img[4] for img in app.scr.images[:2]])
            app.draw()
            for old, new in zip(images, app.scr.images):
                self.assertNotEqual(old, new[4])

    def test_cursor_reports_source_bin_instead_of_nearby_column_peak(self):
        app = self.app()
        values = np.full(app.state.nfft, -65.0)
        values[app.state.nfft // 2 - 5] = -10
        self.acquire(app, 100, values)
        app.state.paused = True
        for style in ("flat", "isometric"):
            for size in ((80, 24), (124, 27), (200, 40)):
                with self.subTest(style=style, size=size):
                    app.spectrum_style = style
                    app.scr.resize(size)
                    app.draw()
                    self.assertIn("98 MHz -65 dB  pk -65", app.scr.dump_text())
        # Missing cursor data must not borrow a level from a nearby signal.
        app.state.live[app.state.nfft // 2] = np.nan
        for style in ("flat", "isometric"):
            app.spectrum_style = style
            app.draw()
            self.assertNotIn("98 MHz -65 dB", app.scr.dump_text())

    def test_short_headings_keep_the_cursor_level_even_with_peak_hold(self):
        app = self.app()
        self.acquire(app, 100)
        app.state.live_peak[:] = -12
        for size in ((40, 12), (48, 16), (60, 16), (80, 24), (124, 27)):
            app.scr.resize(size)
            for style, title in (("flat", "WATERFALL"), ("isometric", "ISOMETRIC")):
                with self.subTest(size=size, style=style):
                    app.spectrum_style = style
                    app.draw()
                    heading = next(line for line in app.scr.dump_text().splitlines() if title in line)
                    self.assertIn("-65 dB", heading)
                    self.assertEqual((heading[0], heading[-1]), ("║", "║"))
                    if size[0] >= 60:
                        self.assertIn("98 MHz -65 dB  pk -12", heading)
                    if style == "flat" and size[0] >= 80:
                        self.assertIn("96.7988-99.1988 MHz", heading)

    def test_auto_range_uses_source_distribution_at_every_terminal_width(self):
        values = np.full(1024, -30.0)
        values[::10] = -80
        for style in ("flat", "isometric"):
            for size in ((40, 12), (80, 24), (124, 27), (200, 40)):
                with self.subTest(style=style, size=size):
                    app = self.app(size=size)
                    app.spectrum_style = style
                    self.acquire(app, 100, values)
                    self.assertEqual(app.lo_db, -86)
                    self.assertEqual(app.hi_db, -22)

    def test_compact_audio_keeps_acquiring_history_while_the_plot_is_hidden(self):
        for mode in ("FM", "AM", "NFM"):
            for style in ("flat", "isometric"):
                with self.subTest(mode=mode, style=style):
                    app = self.app()
                    app.state.mode = mode
                    app.spectrum_style = style
                    s = app.state
                    size = s.nfft * s.navg
                    samples = np.zeros(size * 2, dtype=np.int8)
                    samples[::4] = 32
                    cap = Capture(size, 2400000, s.centre_mhz - .25, samples.tobytes())
                    for at, dimensions in ((100, (124, 27)), (100.3, (40, 12)), (100.6, (40, 12))):
                        app.scr.resize(dimensions)
                        with patch("hog.app.time.monotonic", return_value=at):
                            app.engine._fm_spectrum(cap, at, .1)
                            app.draw()
                    self.assertEqual(app.wf.count, 3)
                    self.assertIsNone(app._plot)
                    s.paused = True
                    app.scr.resize((124, 27))
                    with patch("hog.app.time.monotonic", return_value=110):
                        app.draw()
                    self.assertEqual(app.wf.count, 3)
                    self.assertAlmostEqual(app.wf.age_at(0, 110), 9.4)
                    self.assertIsNotNone(app._plot)

    def test_waiting_after_retune_has_no_invisible_mouse_target(self):
        for style in ("flat", "isometric"):
            with self.subTest(style=style):
                app = self.app()
                app.spectrum_style = style
                self.acquire(app, 100)
                x, y, w, h, *_ = app._plot
                app.state.paused = True
                app.handle_key("RIGHT")
                app.engine._drain_cmds()
                app.draw()
                self.assertIn("settings changed", app.scr.dump_text())
                self.assertEqual(app.scr.dump_text().splitlines()[-3].strip(), "PEAK  —")
                self.assertIsNone(app._plot)
                app._handle_mouse(0, x + w, y + 1, True)
                self.assertIsNone(app._pointer_mhz)

    def test_peak_strip_uses_current_source_bins_across_resizes_and_styles(self):
        for profile, unit in ((AIOV2_PROFILE, "dBFS"), (C5_PROFILE, "dB")):
            app = self.app(profile)
            self.acquire(app, 100)
            s = app.state
            s.live = np.full(s.nfft, -72.0)
            s.live[13:16] = np.nan, -19.75, np.inf
            s.live_peak = np.full(s.nfft, -3.0)
            mhz = s.live_f0 + 14.5 * (s.live_f1 - s.live_f0) / s.nfft
            for size in ((40, 12), (80, 24), (124, 27)):
                app.scr.resize(size)
                for style in ("flat", "isometric"):
                    with self.subTest(profile=profile.key, size=size, style=style):
                        app.spectrum_style = style
                        app.draw()
                        row = app.scr.dump_text().splitlines()[-3]
                        self.assertIn("PEAK  %.6f MHz │ -19.75 %s" % (mhz, unit), row)
                        self.assertEqual("BIN " in row, size[0] >= 80)
            s.live[:] = np.nan
            app.draw()
            self.assertEqual(app.scr.dump_text().splitlines()[-3].strip(), "PEAK  —")

    def test_waterfall_and_trace_share_the_axis_but_scale_is_not_tunable(self):
        app = self.app()
        self.acquire(app, 100)
        x, y, w, h, start, end = app._plot
        lines = app.scr.dump_text().splitlines()
        top = next(i for i, line in enumerate(lines) if "WATERFALL" in line) + 1
        bottom = y + h - 3
        self.assertIn("HI", lines[top])
        self.assertIn("LO", lines[bottom])
        self.assertIn("MHz", lines[bottom + 2])
        self.assertEqual(app.scr.cells[top][x + w + 1][1], theme.WATERFALL[-1])
        self.assertEqual(app.scr.cells[bottom][x + w + 1][2], theme.WATERFALL[0])
        for row in (y, top, bottom + 1, bottom + 2):
            self.assertEqual(app._mhz_at(x, row), start)
            self.assertAlmostEqual(app._mhz_at(x + w - 1, row), end)
            self.assertIsNone(app._mhz_at(x + w + 1, row))

    def test_minimum_normal_view_keeps_visible_waterfall_samples(self):
        app = self.app(size=(40, 12))
        self.acquire(app, 100)
        text = app.scr.dump_text()
        self.assertIn("WATERFALL", text)
        self.assertIn("now", text)
        self.assertIn("▀", text)
        self.assertEqual((app.scr.cells[8][0][0], app.scr.cells[8][-1][0]), ("║", "║"))


if __name__ == "__main__":
    unittest.main()
