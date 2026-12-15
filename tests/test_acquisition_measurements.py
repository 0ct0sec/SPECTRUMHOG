# SPDX-License-Identifier: GPL-3.0-or-later
"""Occupancy follows received spectra and their timestamps, not UI frames."""
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.app import App
from hog.engine import BANDS
from hog.measure import Occupancy, WIFI_24, channel_busy_counts, channel_powers
from hog.proto import CspecBlock, Spectrum
from hog.radios import AIOV2_PROFILE


class AcquisitionMeasurementsTests(unittest.TestCase):
    def app(self):
        app = App(lambda: None, demo=True, headless=True, size=(100, 32))
        self.addCleanup(app.scr.out.close)
        app.state.mode = "LIVE"
        app.state.centre_mhz = 2437
        app.state.nfft = 256
        app.state.live_f0, app.state.live_f1 = 2397, 2477
        app.engine.radio = Mock()
        app.engine.radio.bytes_in = 0
        return app

    def snapshot(self, app, busy, now):
        freqs = 2437 + (np.arange(256) - 128) * 80 / 256
        db = np.full(256, -60.0)
        if busy:
            db[np.abs(freqs - 2437) <= 10] = -20
        app.engine.radio.spec.return_value = Spectrum(2437, 256, 80_000_000, (db * 100).astype("<i2").tobytes())
        with patch("hog.engine.time.monotonic", return_value=now):
            app.engine._live_once()

    def test_busy_snapshots_between_draws_are_counted_at_every_ui_cadence(self):
        for draw_every in (1, 3):
            with self.subTest(draw_every=draw_every):
                app = self.app()
                for i, busy in enumerate((False, True, False), 1):
                    self.snapshot(app, busy, 100 + i)
                    if i % draw_every == 0:
                        with patch("hog.app.time.monotonic", return_value=100 + i):
                            app.draw()
                self.assertEqual(app._occ.count(103), 3)
                self.assertAlmostEqual(app._occ.fraction(6, 103), 1 / 3)
                self.assertEqual(app.state.live_measurement.acquired_at, 103)
                with patch("hog.app.time.monotonic", return_value=103):
                    app.open_overlay("channels")
                self.assertIn("3/8s spectra", app.overlay.title)
                self.assertTrue(any("33%" in line for line in app.overlay.lines))

    def test_delayed_draw_does_not_refresh_occupancy_or_waterfall_time(self):
        app = self.app()
        app.draw()  # Establish the span before receiving its first row.
        self.snapshot(app, True, 100)
        app.state.paused = True
        with patch("hog.app.time.monotonic", return_value=110):
            app.draw()
            app.open_overlay("channels")
        self.assertIn("0/8s spectra", app.overlay.title)
        self.assertFalse(any("%" in line for line in app.overlay.lines))
        self.assertEqual(app.wf.age_at(0, 110), 10)

    def test_open_channel_panel_expires_old_samples_without_reopening(self):
        app = self.app()
        self.snapshot(app, True, 100)
        with patch("hog.app.time.monotonic", return_value=100):
            app.draw()
            app.open_overlay("channels")
        self.assertIn("1/8s spectra", app.overlay.title)
        app.state.paused = True
        with patch("hog.app.time.monotonic", return_value=109):
            app.draw()
        self.assertIn("0/8s spectra", app.overlay.title)
        self.assertFalse(any("%" in line for line in app.overlay.lines))

    def test_each_panorama_sweep_records_its_acquisition(self):
        app = self.app()
        app.state.mode = "PANO"
        plan = BANDS[app.state.band]
        c0, c1, step = plan["centres"]
        n = plan["nfft"]
        steps = [Spectrum(mhz, n, 80_000_000, np.full(n, -6000, dtype="<i2").tobytes())
                 for mhz in range(c0, c1 + 1, step)]
        app.engine.radio.sweep.return_value = steps
        for now in (100, 101):
            with patch("hog.engine.time.monotonic", return_value=now):
                app.engine._pano_once()
        self.assertEqual(app._occ.count(101), 2)
        self.assertEqual(app.state.pano_measurement.acquired_at, 101)
        self.assertEqual(app.state.wf_acquired_at, 101)

    def test_old_mode_and_settings_do_not_borrow_new_history(self):
        app = self.app()
        self.snapshot(app, True, 100)
        old = app.state.live_measurement
        # A new gain starts new history; reading the older capture cannot
        # claim these fresh samples, even though its frequency is identical.
        app.state.gain = 60
        self.snapshot(app, False, 101)
        current = app.state.live_measurement
        self.assertNotEqual(old.key, current.key)
        self.assertEqual(app._occ.snapshot(old.key, [6], 101), (0, {}, False))
        count, fractions, incomplete = app._occ.snapshot(current.key, [6], 101)
        self.assertEqual(count, 1)
        self.assertEqual(fractions[6], 0)
        self.assertFalse(incomplete)
        app.state.live_measurement = old
        app.state.paused = True
        with patch("hog.app.time.monotonic", return_value=101):
            app.draw()
            app.open_overlay("channels")
        self.assertIn("0/8s spectra", app.overlay.title)

    def test_receiver_handoff_during_panorama_draw_keeps_the_captured_profile(self):
        app = self.app()
        s = app.state
        s.mode = "PANO"
        plan = s.profile.bands[s.band]
        s.pano_f0, s.pano_f1 = plan["f0"], plan["f1"]
        s.pano = np.full(256, -60.0)
        s.pano_measurement = app.engine._measure_spectrum(s.pano, s.pano_f0, s.pano_f1, "pano", 100)
        key = s.pano_measurement.key

        def switch_receiver():
            with app.lock:
                s.profile, s.band = AIOV2_PROFILE, AIOV2_PROFILE.default_band
                s.pano = s.pano_measurement = None

        with patch.object(app, "_validate_panel", side_effect=switch_receiver):
            app.draw()
        self.assertEqual(app._visible_meas_key, key)
        self.assertIn(plan["name"] + " PANORAMA", app.scr.dump_text())

    def test_paused_setting_changes_hide_measurements_from_previous_settings(self):
        changes = (("gain", 60), ("bandwidth", 16), ("rate", 3), ("nfft", 512),
                   ("navg", 8), ("continuous", True), ("centre_mhz", 2412))
        for field, value in changes:
            with self.subTest(field=field):
                app = self.app()
                self.snapshot(app, True, 100)
                with patch("hog.app.time.monotonic", return_value=100):
                    app.draw()
                self.assertTrue(app.channels)
                app.state.paused = True
                setattr(app.state, field, value)
                with patch("hog.app.time.monotonic", return_value=101):
                    app.draw()
                    app.open_overlay("channels")
                self.assertEqual(app.channels, [])
                self.assertEqual(app.signals, [])
                self.assertIsNone(app._visible_meas_key)
                self.assertIn("settings changed", app.scr.dump_text())
                self.assertIn("0/8s spectra", app.overlay.title)
                self.assertEqual(app._occ.count(101), 1)

    def test_averaging_change_starts_a_new_peak_hold(self):
        app = self.app()
        self.snapshot(app, True, 100)
        self.assertEqual(float(app.state.live_peak.max()), -20)
        app.engine._apply("navg", (8,))
        self.assertIsNone(app.state.live_peak)
        self.snapshot(app, False, 101)
        np.testing.assert_array_equal(app.state.live_peak, np.full(256, -60.0))
        self.assertEqual(app.state.live_measurement.key[-1], 8)

    def test_averaging_change_in_panorama_drops_only_the_saved_live_peak(self):
        app = self.app()
        self.snapshot(app, True, 100)
        app.engine._apply("mode", ("PANO",))
        app.state.pano_peak = np.full(256, -30.0)
        app.engine._apply("navg", (8,))
        self.assertIsNone(app.state.live_peak)
        np.testing.assert_array_equal(app.state.pano_peak, np.full(256, -30.0))

    def test_ineffective_averaging_changes_preserve_peak_hold(self):
        app = self.app()
        self.snapshot(app, True, 100)
        held = app.state.live_peak.copy()
        app.engine._apply("navg", (app.state.navg,))
        np.testing.assert_array_equal(app.state.live_peak, held)
        app.state.continuous = True
        app.engine._apply("navg", (8,))
        np.testing.assert_array_equal(app.state.live_peak, held)

    def test_channel_panel_refreshes_levels_and_keeps_selected_channel(self):
        app = self.app()
        self.snapshot(app, True, 100)
        with patch("hog.app.time.monotonic", return_value=100):
            app.draw()
            app.open_overlay("channels")
        selected = next(i for i, c in enumerate(app.panel.items) if c.number == 6)
        app.overlay.selected = selected + 1
        self.assertGreater(app.panel.items[selected].power_db, -30)
        self.snapshot(app, False, 101)
        with patch("hog.app.time.monotonic", return_value=101):
            app.draw()
        self.assertEqual(app.panel.items[app.overlay.selected - 1].number, 6)
        self.assertAlmostEqual(app.panel.items[app.overlay.selected - 1].power_db, -60)
        self.assertIn("50%", app.overlay.lines[app.overlay.selected])
        self.assertIn("2/8s spectra", app.overlay.title)

    def test_continuous_levels_are_half_decibel_steps_at_every_fft_size(self):
        # The firmware's u8 is |X|^2 in 0.5 dB at every size; its internal
        # 12*sh term only undoes a pre-square shift. A tone at u8 171 (128
        # points) or 183 (256 points) is 85.5 or 91.5 dB, 6 dB per doubling
        # above the 79.5 dB it reads at 64 points, as the snapshot path does.
        for nfft, level, expected in ((64, 159, 79.5), (128, 171, 85.5), (256, 183, 91.5)):
            with self.subTest(nfft=nfft):
                app = self.app()
                app.state.rate, app.state.nfft, app.state.continuous = 3, nfft, True
                app.engine.radio.cspec_start.return_value = {"fs": 10_000_000, "mhz": 2437}
                rows = np.full((2, nfft), 24, dtype=np.uint8)
                rows[:, nfft // 2 + nfft // 8] = level
                app.engine.radio.cspec_iter.return_value = iter([CspecBlock(1, 0, 2, nfft, 1, 0, rows.tobytes())])
                app.engine._live_continuous()
                self.assertEqual(float(app.state.live.max()), expected)
                self.assertEqual(float(app.state.live.min()), 12.0)

    def test_continuous_block_counts_busy_and_quiet_rows_separately(self):
        app = self.app()
        app.state.rate = 3
        app.state.continuous = True
        app.engine.radio.cspec_start.return_value = {"fs": 10_000_000, "mhz": 2437}
        rows = np.full((2, 256), 24, dtype=np.uint8)  # 0 dB after FFT offset.
        rows[0, 40:210] = 104  # First row busy, second quiet.
        app.engine.radio.cspec_iter.return_value = iter([CspecBlock(1, 0, 2, 256, 1, 0, rows.tobytes())])
        with patch("hog.engine.time.monotonic", return_value=100):
            app.engine._live_continuous()
        self.assertEqual(app._occ.count(100), 2)
        self.assertEqual(app._occ.fraction(6, 100), 0.5)
        self.assertEqual(len(app._occ._hist[6]), 1)  # One bounded aggregate.
        self.assertEqual(app.state.live_measurement.acquired_at, 100)
        app.engine.radio.cspec_stop.assert_called_once()

    def test_incomplete_history_is_visible_in_channel_panel(self):
        app = self.app()
        app.state.occupancy = app._occ = Occupancy(max_entries=2)
        for now in (100, 101, 102):
            self.snapshot(app, True, now)
        with patch("hog.app.time.monotonic", return_value=102):
            app.draw()
            app.open_overlay("channels")
        self.assertIn("incomplete", app.overlay.title)
        self.assertFalse(any("%" in line for line in app.overlay.lines))


class OccupancyCapacityTests(unittest.TestCase):
    def test_overflow_hides_fraction_until_missing_samples_expire(self):
        occ = Occupancy(window_s=8, max_entries=2)
        occ.update_counts("span", [(6, 1, 2)], 100)
        occ.update_counts("span", [(6, 3, 3)], 101)
        occ.update_counts("span", [(6, 0, 4)], 102)
        self.assertEqual(len(occ._hist[6]), 2)
        self.assertEqual(occ.count(), 7)
        self.assertIsNone(occ.fraction(6, 108))
        self.assertEqual(occ.fraction(6, 109), 3 / 7)
        self.assertFalse(occ.snapshot("span", [6], 109)[2])

    def test_expired_entries_do_not_trigger_overflow_and_new_keys_clear_it(self):
        occ = Occupancy(window_s=8, max_entries=1)
        occ.update("span", [(6, True)], 100)
        occ.update("span", [(6, False)], 109)
        self.assertEqual(occ.fraction(6, 109), 0)
        occ.update("span", [(6, True)], 110)
        self.assertIsNone(occ.fraction(6, 110))
        occ.update("other", [(6, False)], 111)
        self.assertEqual(occ.fraction(6, 111), 0)

    def test_power_conversion_preserves_weak_channels_after_strong_ones(self):
        # Sharing linear conversion must not use a global cumulative sum:
        # subtracting large prefixes would erase a weak channel's power.
        db = np.full(1200, -150.0)
        db[:200] = 100
        readings = channel_powers(db, 2400, 2520, WIFI_24, floor_db=-150)
        by = {c.number: c for c in readings}
        self.assertAlmostEqual(by[14].power_db, -150)

    def test_vectorized_counts_match_individual_partly_missing_spectra(self):
        rng = np.random.default_rng(7)
        rows = rng.uniform(-65, -45, (32, 256))
        rows[::3, 40:120] = -20
        rows[0, :] = np.nan
        rows[2, :200] = np.inf
        expected = {}
        for row in rows:
            for channel in channel_powers(row, 2397, 2477, WIFI_24, floor_db=-60):
                busy, total = expected.get(channel.number, (0, 0))
                expected[channel.number] = (busy + int(channel.power_db >= -52), total + 1)
        actual = {number: (busy, total) for number, busy, total
                  in channel_busy_counts(rows, 2397, 2477, WIFI_24, -60)}
        self.assertEqual(actual, expected)

    def test_complete_block_keeps_each_channel_covering_the_same_bins(self):
        rows = np.array([[-60.0] * 256, [-51.0] * 256, [-42.0] * 256])
        rows.flags.writeable = False
        # Channels 5, 6 and 7 each cover the entire 10 MHz window.
        counts = channel_busy_counts(rows, 2432, 2442, WIFI_24, -60)
        self.assertEqual(counts, [(5, 2, 3), (6, 2, 3), (7, 2, 3)])
        self.assertEqual(channel_busy_counts(rows[:0], 2432, 2442, WIFI_24, -60), [])


if __name__ == "__main__":
    unittest.main()
