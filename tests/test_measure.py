# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Peak picking, channel power and the signal/channel overlays."""
import time
import unittest

import numpy as np

from hog import theme
from hog.app import App
from hog.measure import (
    WIFI_24, WIFI_5, NoiseFloor, Occupancy, band_channels, bin_mhz, channel_powers,
    find_peaks,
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
        text = app.scr.dump_text()
        self.assertIn("signals", text)
        self.assertIn("channels", text)
        self.assertIn("remembered", text)


if __name__ == "__main__":
    unittest.main()
