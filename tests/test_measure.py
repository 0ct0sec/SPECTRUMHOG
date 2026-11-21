# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Peak picking, channel power and the signal/channel overlays."""
import time
import unittest

import numpy as np

from hog import theme
from hog.app import App
from tests.help_assertions import logical_text, rendered_segments
from hog.measure import (
    WIDE_PEAK_MHZ, WIDE_SMOOTH_MHZ, WIFI_24, WIFI_5, NoiseFloor, Occupancy, Peak, RowHistory,
    band_channels, bin_mhz, channel_powers, fft_size, find_peaks, merge_wide_peaks, peak_activity, peak_offset, peak_shape,
    span_busy_counts, wide_peak_threshold, SpanOccupancy,
)
from hog.screen import Screen
from hog.widgets import resample_max


def tone(n, f0, f1, centre, half_width, level, floor=-60.0, rng=None):
    freqs = bin_mhz(n, f0, f1)
    db = np.full(n, floor)
    if rng is not None:
        db = db + rng.normal(0, 0.4, n)
    on = np.abs(freqs - centre) <= half_width
    db[on] = level
    if rng is not None:
        db[on] = level + rng.normal(0, 0.5, int(on.sum()))
    return db


class PeakTests(unittest.TestCase):
    def test_fft_size_rounds_both_bounds_up_to_a_power_of_two(self):
        self.assertEqual(fft_size(128, 300), 512)
        self.assertEqual(fft_size(900, 300), 1024)

    def test_interpolation_stays_on_the_bin_for_a_sloping_neighbourhood(self):
        self.assertEqual(peak_offset(0, 4, 7), 0.0)
        self.assertEqual(peak_offset(7, 4, 0), 0.0)
        self.assertAlmostEqual(peak_offset(0, 4, 3), 0.3)

    def test_bin_centres_cover_the_span(self):
        freqs = bin_mhz(4, 0.0, 4.0)
        self.assertTrue(np.allclose(freqs, [0.5, 1.5, 2.5, 3.5]))
        self.assertEqual(len(bin_mhz(0, 0, 1)), 0)

    def test_wide_and_narrow_signals_and_a_bump_below_the_floor(self):
        rng = np.random.default_rng(0)
        n, f0, f1 = 800, 2400.0, 2500.0
        db = tone(n, f0, f1, 2437, 10, -20, rng=rng)
        db = np.maximum(db, tone(n, f0, f1, 2472, 1, -30, rng=rng))
        bump = np.abs(bin_mhz(n, f0, f1) - 2410) <= 2
        db[bump] = -57
        peaks = find_peaks(db, f0, f1)
        self.assertEqual(len(peaks), 2)
        self.assertAlmostEqual(peaks[0].mhz, 2437, delta=2)
        self.assertGreater(peaks[0].width_mhz, 16)
        self.assertLess(peaks[0].width_mhz, 24)
        self.assertGreater(peaks[0].snr_db, 30)
        self.assertAlmostEqual(peaks[1].mhz, 2472, delta=1.5)

    def test_noise_bumps_in_a_valley_do_not_join_two_signals(self):
        # A floor well under the noise, as a rolled-off live window edge
        # produces, puts every noise bump above the threshold. Consecutive
        # bumps step down into the valley by less than a valley each, which
        # must not chain the two Wi-Fi channels into one 50 MHz signal.
        rng = np.random.default_rng(3)
        n, f0, f1 = 1024, 2397.0, 2477.0
        freqs = bin_mhz(n, f0, f1)
        db = -62.0 + rng.normal(0, 1.6, n)
        for centre, level in ((2412, -24.0), (2437, -16.0)):
            on = np.abs(freqs - centre) <= 9
            db[on] = level + rng.normal(0, 2.5, int(on.sum()))
        peaks = find_peaks(db, f0, f1, floor_db=-76.0)
        self.assertEqual(len(peaks), 2)
        self.assertAlmostEqual(peaks[0].mhz, 2437, delta=2)
        self.assertAlmostEqual(peaks[1].mhz, 2412, delta=2)
        self.assertLess(max(p.width_mhz for p in peaks), 24)

    def test_holes_do_not_sink_the_floor(self):
        db = np.full(400, -60.0)
        db[100:140] = -20
        db[300:360] = np.nan
        peaks = find_peaks(db, 2400, 2500)
        self.assertEqual(len(peaks), 1)
        self.assertAlmostEqual(peaks[0].floor_db, -60, delta=0.1)

    def test_one_bin_spike_is_not_a_signal(self):
        db = np.full(200, -60.0)
        db[100] = -30.0
        self.assertEqual(find_peaks(db, 2400, 2500), [])

    def test_a_one_megahertz_tone_survives_the_smooth(self):
        n, f0, f1 = 800, 2400.0, 2520.0
        db = np.full(n, -60.0)
        freqs = bin_mhz(n, f0, f1)
        db[np.abs(freqs - 2441) <= 0.5] = -30
        db[(np.abs(freqs - 2441) > 0.5) & (np.abs(freqs - 2441) <= 1.2)] = -40
        peaks = find_peaks(db, f0, f1)
        self.assertEqual(len(peaks), 1)
        self.assertAlmostEqual(peaks[0].mhz, 2441, delta=0.8)
        self.assertGreater(peaks[0].level_db, -31)

    def test_shallow_valley_is_one_signal_and_a_deep_one_is_two(self):
        n, f0, f1 = 400, 2400.0, 2480.0
        freqs = bin_mhz(n, f0, f1)
        merged = np.full(n, -60.0)
        merged[(freqs > 2430) & (freqs < 2440)] = -20
        merged[(freqs >= 2440) & (freqs < 2443)] = -23
        merged[(freqs >= 2443) & (freqs < 2453)] = -21
        self.assertEqual(len(find_peaks(merged, f0, f1)), 1)

        split = np.full(n, -60.0)
        split[np.abs(freqs - 2412) <= 4] = -20
        split[np.abs(freqs - 2462) <= 4] = -28
        peaks = find_peaks(split, f0, f1)
        self.assertEqual(len(peaks), 2)
        self.assertAlmostEqual(peaks[0].mhz, 2412, delta=1)
        self.assertAlmostEqual(peaks[1].mhz, 2462, delta=1)

    def test_flat_top_is_reported_at_its_middle(self):
        n, f0, f1 = 500, 2400.0, 2500.0
        db = tone(n, f0, f1, 2437, 10, -18)
        peaks = find_peaks(db, f0, f1)
        self.assertEqual(len(peaks), 1)
        self.assertAlmostEqual(peaks[0].mhz, 2437, delta=1)

    def test_a_flat_shoulder_does_not_move_the_peak_when_reversed(self):
        # The -25 dB shoulder belongs to the width, but it is outside the
        # top's 3 dB centre region. Its falling edge is not another maximum.
        db = np.full(100, -60.0)
        db[5:26] = -25
        db[26:83] = -20
        db[83:99] = -50
        for values, centre in ((db, 2454.5), (db[::-1], 2445.5)):
            with self.subTest(centre=centre):
                peaks = find_peaks(values, 2400, 2500, floor_db=-60)
                self.assertEqual(len(peaks), 1)
                self.assertAlmostEqual(peaks[0].mhz, centre)
                self.assertAlmostEqual(peaks[0].width_mhz, 78)

    def test_flat_signals_cut_by_either_span_edge_keep_their_centres(self):
        for start, stop, centre in ((0, 20, 2410), (80, 100, 2490)):
            with self.subTest(start=start):
                db = np.full(100, -60.0)
                db[start:stop] = -20
                peaks = find_peaks(db, 2400, 2500, floor_db=-60)
                self.assertEqual(len(peaks), 1)
                self.assertAlmostEqual(peaks[0].mhz, centre)
                self.assertAlmostEqual(peaks[0].width_mhz, 20)

    def test_a_shallow_bump_between_signals_is_independent_of_frequency_order(self):
        db = np.full(100, -60.0)
        db[1:85] = -45
        db[9:37] = -25
        db[11:15] = -20
        db[45:53] = -35
        db[61] = -40
        db[75:82] = -20
        forward = sorted(find_peaks(db, 2400, 2500, floor_db=-60), key=lambda p: p.mhz)
        reverse = sorted(find_peaks(db[::-1], 2400, 2500, floor_db=-60), key=lambda p: -p.mhz)
        self.assertEqual(len(forward), 3)
        self.assertEqual(len(reverse), 3)
        for a, b in zip(forward, reverse):
            self.assertAlmostEqual(a.mhz, 4900 - b.mhz)
            self.assertAlmostEqual(a.width_mhz, b.width_mhz)
            self.assertAlmostEqual(a.level_db, b.level_db)
        self.assertAlmostEqual(forward[1].mhz, 2449)
        self.assertAlmostEqual(forward[1].width_mhz, 8)

    def test_equal_valleys_join_the_nearer_peak_and_split_the_flat_bottom(self):
        db = np.full(100, -60.0)
        db[5:80] = -30
        db[21:23] = -20
        db[24:34] = -25
        db[60:72] = -20
        for values, expected in (
                (db, [(2427.5, 42), (2466, 12)]),
                (db[::-1], [(2434, 12), (2472.5, 42)])):
            with self.subTest(expected=expected):
                peaks = sorted(find_peaks(values, 2400, 2500, floor_db=-60), key=lambda p: p.mhz)
                self.assertEqual([(p.mhz, p.width_mhz) for p in peaks], expected)

    def test_limit_keeps_the_loudest(self):
        n, f0, f1 = 600, 2400.0, 2520.0
        db = tone(n, f0, f1, 2412, 2, -40)
        db = np.maximum(db, tone(n, f0, f1, 2450, 2, -25))
        db = np.maximum(db, tone(n, f0, f1, 2480, 2, -35))
        peaks = find_peaks(db, f0, f1, limit=1)
        self.assertEqual(len(peaks), 1)
        self.assertAlmostEqual(peaks[0].mhz, 2450, delta=1)

    def test_short_array_is_empty(self):
        self.assertEqual(find_peaks(np.zeros(4), 2400, 2410), [])


class FloorTests(unittest.TestCase):
    def test_a_filled_span_keeps_the_floor_from_a_span_that_had_quiet_bins(self):
        nf = NoiseFloor()
        wide = np.full(500, -60.0)
        wide[100:180] = -20
        floor = nf.estimate(wide, 2400, 2520)
        self.assertLess(floor, -55)
        filled = np.full(80, -22.0)
        held = nf.estimate(filled, 2432, 2442)
        self.assertAlmostEqual(held, floor, delta=0.5)
        peaks = find_peaks(filled, 2432, 2442, floor_db=held)
        self.assertEqual(len(peaks), 1)
        self.assertGreater(peaks[0].snr_db, 20)
        self.assertEqual(find_peaks(filled, 2432, 2442), [])

    def test_floor_drops_at_once_and_rises_slowly(self):
        nf = NoiseFloor(rise=0.05)
        loud = np.full(200, -60.0)
        loud[:30] = -20
        self.assertAlmostEqual(nf.estimate(loud, 2400, 2500), -60, delta=0.1)
        higher = np.full(200, -50.0)
        higher[:40] = -10
        self.assertAlmostEqual(nf.estimate(higher, 2400, 2500), -59.5, delta=0.05)
        lower = np.full(200, -70.0)
        lower[:40] = -20
        self.assertAlmostEqual(nf.estimate(lower, 2400, 2500), -70, delta=0.1)

    def test_bands_do_not_share_a_floor(self):
        nf = NoiseFloor()
        low = np.full(200, -60.0)
        low[:40] = -20
        high = np.full(200, -40.0)
        high[:40] = -10
        self.assertAlmostEqual(nf.estimate(low, 2400, 2500), -60, delta=0.1)
        self.assertAlmostEqual(nf.estimate(high, 5150, 5350), -40, delta=0.1)
        self.assertAlmostEqual(nf.estimate(np.full(50, -10.0), 2400, 2420), -60, delta=0.1)


class ChannelTests(unittest.TestCase):
    def test_channel_plan(self):
        self.assertEqual(WIFI_24[0], (1, 2412, 20))
        self.assertEqual(WIFI_24[-1], (14, 2484, 20))
        self.assertEqual(WIFI_5[0], (36, 5180, 20))
        self.assertEqual(WIFI_5[-1], (177, 5885, 20))
        self.assertEqual(len(WIFI_5), 28)
        self.assertEqual(band_channels(2400, 2520), WIFI_24)
        self.assertEqual(band_channels(5150, 5910), WIFI_5)
        self.assertEqual(band_channels(3000, 4000), ())

    def test_power_picks_out_the_busy_channel(self):
        n, f0, f1 = 800, 2400.0, 2520.0
        db = tone(n, f0, f1, 2437, 10, -20)
        chans = channel_powers(db, f0, f1, band_channels(f0, f1), floor_db=-60)
        by = {c.number: c for c in chans}
        self.assertIn(1, by)
        self.assertIn(6, by)
        self.assertGreater(by[6].power_db, by[1].power_db + 20)
        self.assertGreater(by[6].peak_db, -21)

    def test_a_channel_mostly_outside_the_span_is_left_out(self):
        db = np.full(100, -60.0)
        self.assertEqual(channel_powers(db, 2400, 2410, WIFI_24, floor_db=-60), [])
        chans = channel_powers(np.full(400, -55.0), 5150, 5250, WIFI_5, floor_db=-55)
        self.assertIn(36, [c.number for c in chans])
        self.assertNotIn(149, [c.number for c in chans])

    def test_channel_coverage_counts_only_finite_samples(self):
        for missing in (np.nan, np.inf, -np.inf):
            with self.subTest(missing=missing):
                db = np.full(20, missing)
                db[:9] = -30
                self.assertEqual(channel_powers(db, 2402, 2422, WIFI_24, floor_db=-60), [])
                db[9] = -30
                readings = channel_powers(db, 2402, 2422, WIFI_24, floor_db=-60)
                self.assertEqual([c.number for c in readings], [1])
                self.assertAlmostEqual(readings[0].power_db, -30)


class OccupancyTests(unittest.TestCase):
    def test_window_and_retune(self):
        occ = Occupancy(window_s=8)
        occ.update("low", [(1, True), (6, False)], 100)
        occ.update("low", [(1, True), (6, True)], 104)
        self.assertEqual(occ.fraction(1, 104), 1)
        self.assertEqual(occ.fraction(6, 104), 0.5)
        self.assertEqual(occ.count(104), 2)
        occ.update("low", [(1, False), (6, False)], 120)
        self.assertEqual(occ.fraction(1, 120), 0)
        self.assertEqual(occ.count(120), 1)
        occ.update("high", [(1, True)], 120)
        self.assertEqual(occ.fraction(1, 120), 1)
        self.assertIsNone(occ.fraction(6, 120))


class SpanOccupancyTests(unittest.TestCase):
    def test_bin_time_fraction_follows_one_span_for_eight_seconds(self):
        db = np.full(10, -80.0)
        db[0] = -40.0
        self.assertEqual(span_busy_counts(db, -70.0), [(1, 10)])
        self.assertEqual(span_busy_counts(np.vstack([db, db]), -70.0), [(1, 10), (1, 10)])
        self.assertEqual(span_busy_counts(db, float("nan")), [])
        span = SpanOccupancy(window_s=8)
        span.update("air", [(1, 10)], 100)
        span.update("air", [(5, 10)], 104)
        spectra, fraction, incomplete = span.snapshot("air", 104)
        self.assertEqual((spectra, incomplete), (2, False))
        self.assertAlmostEqual(fraction, 0.3)
        # A hop keeps the window that left the screen until its samples age out.
        span.update("two-metre", [(10, 10)], 104)
        spectra, fraction, incomplete = span.snapshot("air", 104)
        self.assertEqual((spectra, incomplete), (2, False))
        self.assertAlmostEqual(fraction, 0.3)
        self.assertEqual(span.snapshot("two-metre", 104), (1, 1.0, False))
        spectra, fraction, incomplete = span.snapshot("air", 112)
        self.assertEqual((spectra, incomplete), (1, False))
        self.assertAlmostEqual(fraction, 0.5)
        self.assertEqual(span.snapshot("air", 113), (0, None, False))
        self.assertEqual(span.snapshot("two-metre", 113), (0, None, False))
        # Gain, bandwidth and FFT size are part of the key, so they start a new fraction.
        span.update(("live", 0), [(1, 10)], 200)
        span.update(("live", 1), [(9, 10)], 201)
        self.assertAlmostEqual(span.snapshot(("live", 0), 201)[1], 0.1)
        self.assertAlmostEqual(span.snapshot(("live", 1), 201)[1], 0.9)
        span.update(None, (), 201)
        self.assertEqual(span.snapshot(("live", 0), 201), (0, None, False))
        self.assertEqual(span.snapshot("two-metre", 201), (0, None, False))


class OverlayTests(unittest.TestCase):
    def _app(self):
        app = App(lambda: None, demo=True, size=(100, 32), headless=True)
        n, f0, f1 = 600, 2400.0, 2520.0
        app.state.connected = True
        app.state.mode = "PANO"
        app.state.band = "2.4"
        app.state.pano = tone(n, f0, f1, 2437, 9, -18)
        app.state.pano_f0 = f0
        app.state.pano_f1 = f1
        app.state.pano_rows = 1
        app.state.pano_measurement = app.engine._measure_spectrum(
            app.state.pano, f0, f1, "pano", time.monotonic())
        app.state.centre_mhz = 2412
        app.state.aps = [("aa:bb:cc:dd:ee:ff", 2437, -40, 20, "Cafe")]
        self.addCleanup(app.scr.out.close)
        return app

    def test_diamonds_list_and_tune(self):
        app = self._app()
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("1 sig", text)
        self.assertIn("\u25c6", text)
        app.handle_key("s")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("SIGNALS", text)
        self.assertIn("2437", text)
        self.assertIn("Cafe", text)
        app.handle_key("ENTER")
        cmd, args = app.engine.cmds.get_nowait()
        self.assertEqual(cmd, "tune")
        self.assertAlmostEqual(args[0], 2437, delta=2)
        self.assertIsNone(app.overlay)

    def test_channel_occupancy_counts_sweeps_once(self):
        app = self._app()
        app.draw()
        app.handle_key("o")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("CHANNELS", text)
        self.assertIn("1/8s", text)
        self.assertIn("100%", text)
        self.assertIn("2437", text)
        app.handle_key("ESC")
        app.draw()
        app.handle_key("o")
        app.draw()
        self.assertIn("1/8s", app.scr.dump_text())
        app.handle_key("ESC")
        app.state.pano_rows = 2
        app.state.pano_measurement = app.engine._measure_spectrum(
            app.state.pano, app.state.pano_f0, app.state.pano_f1, "pano", time.monotonic())
        app.draw()
        app.handle_key("o")
        app.draw()
        self.assertIn("2/8s", app.scr.dump_text())

    def test_status_names_the_mode_and_a_zero_bandwidth_is_wide(self):
        app = self._app()
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("bw wide", text)
        self.assertNotIn("bw auto", text)
        app.state.mode = "WIFI"
        app.state.ble_packets = 50
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("survey", text)
        self.assertNotIn("pkts", text)
        app.state.mode = "BLE"
        app.state.ble_channel = 38
        app.state.ble_hop = False
        app.state.gain = 40
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("ch 38 lock", text)
        self.assertIn("gain 40", text)
        self.assertNotIn("held at 60", text)
        self.assertNotIn("fixed at 60", text)

    def test_catcher_names_stay_single_width_and_agc_says_so(self):
        app = self._app()
        app.state.mode = "BLE"
        app.state.gain = None
        app.state.ble_devices = {
            "aa": {"addr": "aa:bb:cc:dd:ee:ff", "type": "ADV_IND", "rssi": -50, "count": 3,
                   "crc_ok": 2, "vendor": "A", "name": "日本", "last": time.time()},
        }
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("??", text)
        self.assertNotIn("日", text)
        self.assertIn("held at 60", text)
        app.handle_key("s")
        app.draw()
        self.assertIn("Use spectrum mode for signals.", app.scr.dump_text())

    def test_empty_waterfall_does_not_invent_an_age(self):
        app = self._app()
        app.draw()
        self.assertNotIn("now", app.scr.dump_text())
        width = app.wf.width
        for _ in range(12):
            app.wf.push(np.full(width, -40.0))
        app.draw()
        self.assertIn("now", app.scr.dump_text())

    def test_title_yields_to_the_right_badge(self):
        scr = Screen(out=open("/dev/null", "w"))
        self.addCleanup(scr.out.close)
        scr.resize((48, 16))
        scr.clear()
        scr.box(0, 0, 48, 10, theme.BORDER, None, theme.DOUBLE,
                "SPECTRUMHOG  BLE ADVERTISING CATCHER", theme.TITLE,
                title_right="gain 60  peak  16 sig")
        row = scr.dump_text().splitlines()[0]
        self.assertIn("SPECTRUMHOG", row)
        self.assertIn("gain 60  peak  16 sig", row)
        self.assertLess(row.index("SPECTRUMHOG"), row.index("gain 60"))

    def test_resample_same_width_is_a_copy(self):
        src = np.arange(4, dtype=float)
        out = resample_max(src, 4)
        out[0] = 99
        self.assertEqual(src[0], 0)

    def test_help_mentions_the_keys(self):
        app = self._app()
        app.handle_key("h")
        app.draw()
        text = logical_text(app.overlay.lines)
        for expected in ("s: Signals", "o: Channel occupancy", "cursor is remembered for each band"):
            self.assertIn(expected, text)
        for word in ("Signals", "Channel occupancy", "remembered"):
            row = next(i for i, line in enumerate(app.overlay.lines)
                       if any(word in segment for segment in rendered_segments(line)))
            app.overlay.scroll = row
            app.draw()
            self.assertIn(word, app.scr.dump_text())



class ShapeTests(unittest.TestCase):
    def spectrum(self):
        f0, f1, n = 120.0, 122.4, 1024
        return f0, f1, n, bin_mhz(n, f0, f1), np.full(n, -60.0)

    def test_carrier_with_sidebands_has_a_large_crest_and_the_sideband_extent(self):
        f0, f1, n, freqs, db = self.spectrum()
        db[np.abs(freqs - 121.5) <= 0.0083] = -42
        db[np.abs(freqs - 121.5) <= 0.0012] = -30
        peak = find_peaks(db, f0, f1, floor_db=-60, smooth_mhz=3 * (f1 - f0) / n)[0]
        shape = peak_shape(db, f0, f1, peak, -60)
        self.assertEqual(shape.level_db, -30)
        # 121.5 MHz sits on a bin edge: two carrier bins, three sideband bins each side.
        self.assertAlmostEqual(shape.occupied_mhz, 8 * (f1 - f0) / n, places=6)
        self.assertAlmostEqual(shape.crest_db, 10 * np.log10(2e-3 / (6 * 10 ** -4.2)), places=2)
        self.assertFalse(shape.clipped)
        # One sideband bin each side leaves four bins: too few to resolve a shape.
        db[np.abs(freqs - 121.5) <= 0.0083] = -60
        db[np.abs(freqs - 121.5) <= 0.0036] = -42
        db[np.abs(freqs - 121.5) <= 0.0012] = -30
        narrow = peak_shape(db, f0, f1, peak, -60)
        self.assertAlmostEqual(narrow.occupied_mhz, 4 * (f1 - f0) / n, places=6)
        self.assertTrue(np.isnan(narrow.crest_db))
        # A lone carrier is judged against the bins outside its extent.
        db[np.abs(freqs - 121.5) <= 0.0036] = -60
        db[np.abs(freqs - 121.5) <= 0.0012] = -30
        self.assertAlmostEqual(peak_shape(db, f0, f1, peak, -60).crest_db, 30.0, places=2)

    def test_hump_and_flat_block_have_small_crests(self):
        f0, f1, n, freqs, db = self.spectrum()
        inside = np.abs(freqs - 121.0) <= 0.012
        db[inside] = -30 - 6 * ((freqs[inside] - 121.0) / 0.012) ** 2
        rng = np.random.default_rng(2)
        block = np.abs(freqs - 121.8) <= 0.1
        db[block] = -30 + rng.normal(0, 1.5, block.sum())
        peaks = {round(p.mhz, 1): p for p in find_peaks(db, f0, f1, floor_db=-60, smooth_mhz=3 * (f1 - f0) / n)}
        hump = peak_shape(db, f0, f1, peaks[121.0], -60)
        self.assertLess(hump.crest_db, 0)
        self.assertGreater(hump.crest_db, -8)
        self.assertAlmostEqual(hump.occupied_mhz, 0.024, delta=0.003)
        flat = peak_shape(db, f0, f1, peaks[121.8], -60)
        self.assertLess(flat.crest_db, -10)
        self.assertAlmostEqual(flat.occupied_mhz, 0.2, delta=0.005)
        # A five-bin hump is too short to resolve.
        db[inside] = -60
        narrow = np.abs(freqs - 121.0) <= 0.006
        db[narrow] = -30 - 6 * ((freqs[narrow] - 121.0) / 0.006) ** 2
        self.assertTrue(np.isnan(peak_shape(db, f0, f1, Peak(121.0, -30, 0.012, 30, -60), -60).crest_db))

    def test_extent_stops_at_the_threshold_and_marks_edges_and_holes(self):
        f0, f1, n, freqs, db = self.spectrum()
        db[np.abs(freqs - 121.5) <= 0.05] = -40   # 10 dB above the floor: below floor + 8 + ...
        db[np.abs(freqs - 121.5) <= 0.01] = -30
        peak = Peak(121.5, -30, 0.02, 30, -60)
        shape = peak_shape(db, f0, f1, peak, -60)
        # The 20 dB extent would reach -50; the floor + 8 dB threshold at -52
        # lets the -40 skirt in, so the occupied width is the skirt.
        self.assertAlmostEqual(shape.occupied_mhz, 0.1, delta=0.005)
        db[np.abs(freqs - 121.5) <= 0.05] = -55
        db[np.abs(freqs - 121.5) <= 0.01] = -30
        self.assertAlmostEqual(peak_shape(db, f0, f1, peak, -60).occupied_mhz, 0.02, delta=0.005)
        db[np.abs(freqs - 121.5117) <= 0.0012] = np.nan   # the bin just outside the carrier
        self.assertTrue(peak_shape(db, f0, f1, peak, -60).clipped)
        db = np.full(n, -30.0)
        self.assertTrue(peak_shape(db, f0, f1, peak, -60).clipped)
        self.assertIsNone(peak_shape(db[:3], f0, f1, peak, -60))
        self.assertIsNone(peak_shape(db, f0, f1, peak, float("nan")))
        db[:] = np.nan
        self.assertIsNone(peak_shape(db, f0, f1, peak, -60))


class ActivityTests(unittest.TestCase):
    def rows(self, pattern, f0=120.0, f1=122.4, n=1024):
        freqs = bin_mhz(n, f0, f1)
        rows, times = [], []
        for index, mhz in enumerate(pattern):
            row = np.full(n, -60.0)
            if mhz is not None:
                row[np.abs(freqs - mhz) <= 0.01] = -30
            rows.append(row)
            times.append(100.0 - 0.2 * index)
        return np.stack(rows), np.array(times)

    def test_presence_counts_rows_with_the_peak_above_the_threshold(self):
        rows, times = self.rows([121.5, None, 121.5, None, 121.5, 121.5, None, None, 121.5, None])
        peak = Peak(121.5, -30, 0.02, 30, -60)
        activity = peak_activity(rows, times, 120.0, 122.4, peak, -60, 100.0)
        self.assertEqual(activity.presence, 0.5)
        self.assertEqual(activity.rows, 10)
        self.assertAlmostEqual(activity.seconds, 1.8)
        self.assertEqual(activity.hops, 0)
        self.assertTrue(activity.known)

    def test_hops_count_other_positions_of_similar_width_while_quiet(self):
        rows, times = self.rows([121.5, 120.5, 121.5, 120.6, 121.5, 120.7, 121.5, 120.5, 121.5, 120.9])
        peak = Peak(121.5, -30, 0.02, 30, -60)
        activity = peak_activity(rows, times, 120.0, 122.4, peak, -60, 100.0)
        self.assertEqual(activity.presence, 0.5)
        self.assertEqual(activity.hops, 4)
        # A much wider burst elsewhere is not a hop of this signal.
        freqs = bin_mhz(1024, 120.0, 122.4)
        for index in (1, 7):
            rows[index] = -60.0
            rows[index][np.abs(freqs - 120.5) <= 0.1] = -30
        self.assertEqual(peak_activity(rows, times, 120.0, 122.4, peak, -60, 100.0).hops, 3)

    def test_spread_is_the_occupied_extent_of_the_max_held_rows(self):
        f0, f1, n = 97.0, 99.4, 1024
        freqs = bin_mhz(n, f0, f1)
        rows, times = [], []
        for index in range(6):
            row = np.full(n, -60.0)
            row[np.abs(freqs - (98.3 - 0.06 + 0.024 * index)) <= 0.014] = -25
            rows.append(row)
            times.append(100.0 - 0.2 * index)
        peak = Peak(98.3, -25, 0.028, 35, -60)
        activity = peak_activity(np.stack(rows), np.array(times), f0, f1, peak, -60, 100.0)
        self.assertAlmostEqual(activity.spread_mhz, 0.148, delta=0.006)
        self.assertEqual(activity.presence, 2 / 6)
        # Positions more than one width away while the peak's own bins are
        # quiet count as other channels; the carrier's wandering is three of them.
        self.assertEqual(activity.hops, 3)

    def test_prepared_history_gives_the_same_answer_as_raw_rows(self):
        rows, times = self.rows([121.5, None, 121.5, 120.5, 121.5, 121.5])
        peak = Peak(121.5, -30, 0.02, 30, -60)
        history = RowHistory(rows, times, 100.0)
        self.assertEqual(history.rows, 6)
        self.assertEqual(peak_activity(history, None, 120.0, 122.4, peak, -60, 100.0),
                         peak_activity(rows, times, 120.0, 122.4, peak, -60, 100.0))
        self.assertIsNone(RowHistory(rows[:0], times[:0], 100.0).finite)
        self.assertIsNone(RowHistory(rows, times, 50.0).finite)
        self.assertEqual(RowHistory(rows, times, 100.0, window_s=0.5).rows, 3)

    def test_one_noise_bin_in_a_wide_footprint_is_not_presence(self):
        f0, f1, n = 210.4, 212.8, 1024
        freqs = bin_mhz(n, f0, f1)
        rng = np.random.default_rng(7)
        block = np.abs(freqs - 211.648) <= 0.768
        rows, times = [], []
        for index in range(10):
            row = np.full(n, -60.0) + rng.normal(0, 1.5, n)
            if index % 2 == 0:
                row[block] = -25 + rng.normal(0, 1.5, block.sum())
            else:
                row[int(rng.integers(0, n))] = -40   # one bin well above floor + 8
            rows.append(row)
            times.append(100.0 - 0.2 * index)
        peak = Peak(211.648, -25, 1.536, 35, -60)
        activity = peak_activity(np.stack(rows), np.array(times), f0, f1, peak, -60, 100.0)
        self.assertEqual(activity.presence, 0.5)

    def test_a_steady_neighbour_is_not_a_hop(self):
        rows, times = self.rows([121.5, None, 121.5, None, 121.5, None, 121.5, None])
        freqs = bin_mhz(1024, 120.0, 122.4)
        for row in rows:
            row[np.abs(freqs - 120.5) <= 0.01] = -30   # on the air in every row
        rows[1][np.abs(freqs - 120.9) <= 0.01] = -30    # a real hop while the peak is quiet
        rows[5][np.abs(freqs - 120.9) <= 0.01] = -30
        peak = Peak(121.5, -30, 0.02, 30, -60)
        activity = peak_activity(rows, times, 120.0, 122.4, peak, -60, 100.0)
        self.assertEqual(activity.presence, 0.5)
        self.assertEqual(activity.hops, 1)

    def test_window_rows_and_time_span_decide_whether_duty_is_known(self):
        rows, times = self.rows([121.5] * 3)
        peak = Peak(121.5, -30, 0.02, 30, -60)
        self.assertFalse(peak_activity(rows, times, 120.0, 122.4, peak, -60, 100.0).known)
        rows, times = self.rows([121.5] * 6)
        activity = peak_activity(rows, times, 120.0, 122.4, peak, -60, 100.0)
        self.assertTrue(activity.known)
        # Rows outside the window, or from the future, are ignored.
        old = peak_activity(rows, times, 120.0, 122.4, peak, -60, 100.0, window_s=0.5)
        self.assertEqual(old.rows, 3)
        self.assertIsNone(peak_activity(rows, times, 120.0, 122.4, peak, -60, 90.0))
        self.assertIsNone(peak_activity(rows[:0], times[:0], 120.0, 122.4, peak, -60, 100.0))
        self.assertIsNone(peak_activity(rows, times[:2], 120.0, 122.4, peak, -60, 100.0))
        rows[:, 300:320] = np.nan
        self.assertEqual(peak_activity(rows, times, 120.0, 122.4, peak, -60, 100.0).presence, 1.0)


class WidePeakMergeTests(unittest.TestCase):
    def test_a_rippled_block_replaces_its_fragments_and_narrow_peaks_stay(self):
        f0, f1, n = 210.4, 212.8, 1024
        freqs = bin_mhz(n, f0, f1)
        rng = np.random.default_rng(5)
        db = np.full(n, -60.0) + rng.normal(0, 0.8, n)
        block = np.abs(freqs - 211.648) <= 0.768
        db[block] = -25 + rng.normal(0, 1.5, block.sum())
        # A deep dip of a few bins, as averaged OFDM noise produces now and then.
        db[np.abs(freqs - 211.5) <= 0.004] = -36
        db[np.abs(freqs - 210.6) <= 0.004] = -30
        fine = find_peaks(db, f0, f1, floor_db=-60, smooth_mhz=3 * (f1 - f0) / n)
        coarse = find_peaks(db, f0, f1, floor_db=-60, smooth_mhz=WIDE_SMOOTH_MHZ)
        self.assertGreater(len([p for p in fine if abs(p.mhz - 211.648) < 0.8]), 1)
        merged = merge_wide_peaks(fine, coarse, f0, f1)
        self.assertEqual(len(merged), 2)
        wide = [p for p in merged if p.width_mhz > 1.0]
        self.assertEqual(len(wide), 1)
        self.assertAlmostEqual(wide[0].mhz, 211.648, delta=0.01)
        self.assertAlmostEqual(wide[0].width_mhz, 1.536, delta=0.03)
        self.assertTrue(any(abs(p.mhz - 210.6) < 0.01 and p.width_mhz < 0.02 for p in merged))
        self.assertEqual(merged[0].level_db, max(p.level_db for p in merged))

    def test_broadcast_bands_merge_from_a_lower_plateau(self):
        self.assertEqual(wide_peak_threshold(97.0, 99.4), 0.05)
        self.assertEqual(wide_peak_threshold(210.4, 212.8), 0.05)
        self.assertEqual(wide_peak_threshold(107.0, 109.4), WIDE_PEAK_MHZ)
        self.assertEqual(wide_peak_threshold(944.0, 946.4), WIDE_PEAK_MHZ)
        # Two FM stations 200 kHz apart smeared into one 400 kHz hump keep their peaks.
        pair = [Peak(98.3, -20, 0.03, 40, -60), Peak(98.5, -24, 0.03, 36, -60)]
        self.assertEqual(merge_wide_peaks(pair, [Peak(98.4, -20, 0.42, 40, -60)], 97.0, 99.4), pair)
        # A DAB block is allowed any width and takes the fragments inside it.
        block = [Peak(211.648, -25, 1.5, 35, -60)]
        fragments = [Peak(211.3, -25, 0.5, 35, -60), Peak(212.0, -27, 0.4, 33, -60)]
        self.assertEqual(merge_wide_peaks(fragments, block, 210.4, 212.8), block)
        # A ragged FM station: fragments up to half the coarse median beyond
        # the block's plateau belong to it, deep gaps and all.
        fine = [Peak(98.31, -20, 0.03, 40, -60), Peak(98.25, -24, 0.01, 36, -60),
                Peak(98.36, -26, 0.01, 34, -60), Peak(98.5, -30, 0.012, 30, -60)]
        coarse = [Peak(98.3, -20, 0.08, 40, -60)]
        merged = merge_wide_peaks(fine, coarse, 97.0, 99.4)
        self.assertEqual([p.mhz for p in merged], [98.3, 98.5])
        f0, f1, n = 97.0, 99.4, 1024
        freqs = bin_mhz(n, f0, f1)
        db = np.full(n, -44.0)
        for mhz in (98.25, 98.31, 98.36):
            db[np.abs(freqs - mhz) <= 0.01] = -22
        merged = merge_wide_peaks(fine, coarse, f0, f1, db=db, threshold_db=-52)
        self.assertEqual([p.mhz for p in merged], [98.3, 98.5])
        # The same hump with the same 22 dB gaps outside a broadcast band stays apart.
        self.assertEqual(len(merge_wide_peaks(fine, coarse, 97.0, 108.4, db=db, threshold_db=-52)), 4)
        # One strong tone over a quantisation floor is not a block, even here.
        db[:] = -90.0
        db[np.abs(freqs - 98.31) <= 0.002] = -22
        self.assertEqual(len(merge_wide_peaks(fine, coarse, f0, f1, db=db, threshold_db=-82)), 4)

    def test_a_cluster_of_narrow_channels_is_not_one_block(self):
        f0, f1, n = 391.5, 393.9, 1024
        freqs = bin_mhz(n, f0, f1)
        db = np.full(n, -60.0)
        for k in range(16):
            db[np.abs(freqs - (392.1 + 0.025 * k)) <= 0.008] = -25
        fine = find_peaks(db, f0, f1, floor_db=-60, smooth_mhz=3 * (f1 - f0) / n)
        coarse = find_peaks(db, f0, f1, floor_db=-60, smooth_mhz=WIDE_SMOOTH_MHZ)
        self.assertEqual(len(fine), 16)
        self.assertTrue(any(p.width_mhz >= WIDE_PEAK_MHZ for p in coarse), [p.width_mhz for p in coarse])
        merged = merge_wide_peaks(fine, coarse, f0, f1, db=db, threshold_db=-52)
        self.assertEqual(len(merged), 16)
        # Fill the gaps to within 15 dB of the top and the same hump is a block.
        filled = np.where((freqs >= 392.09) & (freqs <= 392.49), np.maximum(db, -38.0), db)
        merged = merge_wide_peaks(fine, coarse, f0, f1, db=filled, threshold_db=-52)
        self.assertLess(len(merged), 16)
        # Without the raw spectrum the coarse block is taken on its width alone.
        self.assertLess(len(merge_wide_peaks(fine, coarse, f0, f1)), 16)

    def test_a_lopsided_block_is_judged_over_its_measured_extent(self):
        # A faded block: the top of the smoothed plateau sits in its unfaded
        # part, so its centre is off the middle of the extent; the gap check
        # must look at the extent, not at a window around the centre.
        f0, f1, n = 210.4, 212.8, 1024
        freqs = bin_mhz(n, f0, f1)
        rng = np.random.default_rng(9)
        db = np.full(n, -60.0) + rng.normal(0, 0.8, n)
        block = np.abs(freqs - 211.648) <= 0.768
        db[block] = -25 + rng.normal(0, 1.5, block.sum())
        faded = (freqs > 211.9) & block
        db[faded] -= 5.0
        coarse = find_peaks(db, f0, f1, floor_db=-60, smooth_mhz=WIDE_SMOOTH_MHZ)
        wide = max(coarse, key=lambda p: p.width_mhz)
        self.assertGreater(wide.width_mhz, 1.4)
        self.assertLess(wide.mhz, 211.6, "the top centre sits in the unfaded part")
        self.assertAlmostEqual((wide.lo_mhz + wide.hi_mhz) / 2, 211.648, delta=0.02)
        fine = find_peaks(db, f0, f1, floor_db=-60, smooth_mhz=3 * (f1 - f0) / n)
        merged = merge_wide_peaks(fine, coarse, f0, f1, db=db, threshold_db=-52)
        self.assertIn(wide, merged)
        self.assertTrue(all(abs(p.mhz - 211.648) > 0.8 for p in merged if p is not wide))

    def test_without_wide_blocks_the_fine_pass_is_returned(self):
        fine = [Peak(120.0, -30, 0.01, 30, -60), Peak(120.5, -35, 0.01, 25, -60)]
        coarse = [Peak(120.2, -30, 0.1, 30, -60)]
        self.assertEqual(merge_wide_peaks(fine, coarse, 119.0, 121.4), fine)
        self.assertEqual(merge_wide_peaks(fine, coarse, 119.0, 121.4, limit=1), fine[:1])


if __name__ == "__main__":
    unittest.main()
