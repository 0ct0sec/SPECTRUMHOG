# SPDX-License-Identifier: GPL-3.0-or-later
"""Session statistics count live reports only and stay bounded."""
import unittest
from unittest.mock import patch

from hog import aircraft_stats
from hog.aircraft import Snapshot


def row(address, **fields):
    fields["hex"] = address
    return fields


class SessionStatsTests(unittest.TestCase):
    def test_counts_unique_aircraft_positions_and_peaks(self):
        session = aircraft_stats.Session()
        self.assertEqual(session.lines(60, now=0), [("No live aircraft telemetry observed yet.", None)])
        session.observe([row("AAAAAA", alt_baro=1000), row("BBBBBB", alt_baro="ground", lat=1, lon=1)], now=100,
                        rate=3.5)
        session.observe([row("AAAAAA", alt_baro=22000, lat=2, lon=2), row("CCCCCC")], now=101, rate=2.0)
        session.observe([row("AAAAAA", alt_baro=9000)], now=102)
        self.assertEqual((session.aircraft, session.positioned), (3, 2))
        self.assertEqual((session.peak_concurrent, session.peak_concurrent_at), (2, 100))
        self.assertEqual(session.peak_rate, 3.5)
        self.assertEqual(session.altitude_histogram(), [1, 0, 0, 0, 1, 0, 0])
        text = "\n".join(text for text, _ in session.lines(60, now=110))
        self.assertIn("Aircraft 3 (2 with a position) | peak 2 at once, 00:00:10 ago", text)
        self.assertIn("peak 3.5 msg/s", text)
        self.assertIn("Farthest report: -- (needs a receiver position)", text)
        self.assertIn("ground  ", text)
        self.assertIn("<30k ", text)
        # Ground reports never hide a later altitude; an unknown altitude counts nowhere.
        session.observe([row("BBBBBB", alt_baro=500), row("CCCCCC", alt_baro="ground")], now=103)
        self.assertEqual(session.altitude_histogram(), [1, 1, 0, 0, 1, 0, 0])
        self.assertEqual(session.aircraft, 3)

    def test_messages_sum_across_decoder_restarts_and_keep_the_latest_counter(self):
        session = aircraft_stats.Session()
        first = Snapshot((), 100, 1, 1, 1000, decoder_started_at=1)
        session.observe([], now=1, snapshot=first)
        session.observe([], now=2, snapshot=Snapshot((), 150, 2, 2, 1001, decoder_started_at=1))
        session.observe([], now=3, snapshot=Snapshot((), 120, 3, 3, 1002, decoder_started_at=1))
        self.assertEqual((session.messages, session.decoder_restarts), (150, 0))
        session.observe([], now=4, snapshot=Snapshot((), 10, 4, 4, 1003, decoder_started_at=4))
        self.assertEqual((session.messages, session.decoder_restarts), (160, 1))
        session.observe([], now=5, snapshot=Snapshot((), -1, 5, 5, 1004, decoder_started_at=5))
        self.assertEqual(session.messages, 160)
        for start in range(10, 80):
            session.observe([], now=start, snapshot=Snapshot((), 1, start, start, 1000 + start, decoder_started_at=start))
        self.assertEqual((session.messages, session.decoder_restarts), (160 + 70, 71))
        self.assertLessEqual(len(session._messages), aircraft_stats.MAX_SESSIONS)
        # The live counter keeps growing after older sessions were retired.
        session.observe([], now=80, snapshot=Snapshot((), 5, 80, 80, 1080, decoder_started_at=79))
        self.assertEqual((session.messages, session.decoder_restarts), (160 + 69 + 5, 71))

    def test_reset_counts_messages_from_the_reset_and_new_decoders_from_zero(self):
        session = aircraft_stats.Session()
        session.observe([], now=100, snapshot=Snapshot((), 1000, 100, 100, 1100, decoder_started_at=10))
        self.assertEqual(session.messages, 1000)
        session.reset()
        session.observe([], now=101, snapshot=Snapshot((), 1000, 101, 101, 1101, decoder_started_at=10))
        self.assertEqual(session.messages, 0)
        session.observe([], now=102, snapshot=Snapshot((), 1250, 102, 102, 1102, decoder_started_at=10))
        self.assertEqual(session.messages, 250)
        session.observe([], now=103, snapshot=Snapshot((), 7, 103, 103, 1103, decoder_started_at=102.5))
        self.assertEqual((session.messages, session.decoder_restarts), (257, 1))
        # Retiring the rebased session keeps its difference, not its total.
        with patch.object(aircraft_stats, "MAX_SESSIONS", 1):
            session.observe([], now=104, snapshot=Snapshot((), 8, 104, 104, 1104, decoder_started_at=103.5))
        self.assertEqual((session.messages, session.decoder_restarts), (265, 2))

    def test_repeated_reset_before_next_observation_keeps_message_baseline(self):
        session = aircraft_stats.Session()
        session.observe([], now=100, snapshot=Snapshot(messages=1000, decoder_started_at=10))
        session.reset()
        session.reset()
        session.observe([], now=101, snapshot=Snapshot(messages=1000, decoder_started_at=10))
        self.assertEqual(session.messages, 0)
        session.observe([], now=102, snapshot=Snapshot(messages=1050, decoder_started_at=10))
        self.assertEqual(session.messages, 50)
        session.observe([], now=103, snapshot=Snapshot(messages=7, decoder_started_at=102.5))
        self.assertEqual((session.messages, session.decoder_restarts), (57, 1))

    def test_sectors_keep_the_farthest_report_and_coverage_follows_bearing_order(self):
        session = aircraft_stats.Session()
        session.observe([row("AAAAAA", _range_nm=40, _bearing_deg=15, alt_baro=30000),
                         row("BBBBBB", _range_nm=90, _bearing_deg=359.9, alt_baro="ground"),
                         row("CCCCCC", _range_nm=10, _bearing_deg=12),
                         row("DDDDDD", _range_nm=float("nan"), _bearing_deg=100),
                         row("EEEEEE", _range_nm=-5, _bearing_deg=100),
                         row("FFFFFF", _bearing_deg=100)], now=100)
        session.observe([row("AAAAAA", _range_nm=45, _bearing_deg=18, alt_baro=31000, lat=50.5, lon=20.5)],
                        now=101)
        # The position lets the map draw a report where it was heard; a
        # synthetic row without one leaves it unknown.
        self.assertEqual(session.coverage(), ((18, 45, 50.5, 20.5), (359.9, 90, None, None)))
        self.assertEqual(session.farthest.address, "BBBBBB")
        self.assertEqual(session.farthest.at, 100)
        self.assertEqual(session.sectors[1].address, "AAAAAA")
        self.assertEqual(session.sectors[1].altitude, 31000)
        text = "\n".join(text for text, _ in session.lines(70, now=130))
        self.assertIn("Farthest report: 90.0 NM at 000 deg true, BBBBBB, ground, 00:00:30 ago", text)
        self.assertIn(" 90 BBBBBB", text)
        self.assertIn(" 45 AAAAAA", text)
        self.assertIn("060-089", text)
        self.assertNotIn("DDDDDD", text)

    def test_reception_time_splits_available_and_gap_intervals(self):
        session = aircraft_stats.Session()
        session.observe([row("AAAAAA")], now=100)
        session.observe([row("AAAAAA")], now=103)
        session.observe([], now=104, available=False)
        session.observe([], now=110, available=False)
        session.observe([row("BBBBBB")], now=111)
        self.assertEqual((session.available_s, session.gap_s), (4.0, 7.0))
        self.assertEqual(session.aircraft, 2)
        text = "\n".join(text for text, _ in session.lines(60, now=111))
        self.assertIn("Observed 00:00:11 | reception 00:00:04 | gaps 00:00:07", text)

    def test_alerts_are_kept_newest_last_and_bounded(self):
        session = aircraft_stats.Session()
        session.observe([], now=100, alerts=[(100, "AAAAAA", "squawk 7700 (emergency)")])
        session.observe([], now=101, alerts=[(101, "A%05d" % n, "IDENT") for n in range(40)])
        self.assertEqual(len(session.alerts), 32)
        self.assertEqual(session.alerts[-1], (101, "A00039", "IDENT"))
        text = "\n".join(text for text, _ in session.lines(60, now=105))
        self.assertIn("ALERTS", text)
        self.assertIn("00:00:04 ago A00039 IDENT", text)
        self.assertNotIn("AAAAAA", text)
        session.observe([], now=102, available=False, alerts=[(102, "BBBBBB", "IDENT")])
        self.assertEqual(session.alerts[-1], (101, "A00039", "IDENT"))

    def test_session_starts_with_the_first_live_report(self):
        session = aircraft_stats.Session()
        session.observe([], now=100, available=False)
        session.observe([row("AAAAAA")], now=110, available=False)
        self.assertIsNone(session.started_at)
        self.assertEqual(session.lines(60, now=120), [("No live aircraft telemetry observed yet.", None)])
        session.observe([row("AAAAAA")], now=120)
        self.assertEqual((session.started_at, session.gap_s, session.aircraft), (120, 0.0, 1))

    def test_time_moving_backwards_and_reset_clear_the_session(self):
        session = aircraft_stats.Session()
        session.observe([row("AAAAAA", alt_baro=1000)], now=100)
        session.observe([row("BBBBBB")], now=50)
        self.assertEqual((session.aircraft, session.started_at), (1, 50))
        session.reset()
        self.assertEqual((session.aircraft, session.started_at, session.peak_concurrent), (0, None, 0))
        self.assertEqual(session.coverage(), ())
        with self.assertRaises(ValueError):
            session.observe([], now=float("nan"))

    def test_tracking_is_bounded_without_losing_counts_for_known_aircraft(self):
        session = aircraft_stats.Session()
        with patch.object(aircraft_stats, "MAX_TRACKED", 2):
            session.observe([row("AAAAAA", alt_baro=1000, lat=0, lon=0), row("BBBBBB", lat=0, lon=0),
                             row("CCCCCC", alt_baro=5000, lat=0, lon=0)], now=100)
            session.observe([row("AAAAAA", alt_baro=7000, lat=0, lon=0)], now=101)
        self.assertEqual((session.aircraft, session.positioned, session.peak_concurrent), (2, 2, 3))
        self.assertEqual(session.altitude_histogram(), [0, 0, 1, 0, 0, 0, 0])

    def test_lines_fit_the_requested_width(self):
        session = aircraft_stats.Session()
        session.observe([row("A%05d" % n, alt_baro=n * 1000, _range_nm=n * 7, _bearing_deg=n * 9)
                         for n in range(40)], now=100)
        for width in (20, 36, 60, 90):
            with self.subTest(width=width):
                lines = session.lines(width, now=200)
                bars = [text for text, _ in lines if "█" in text]
                self.assertTrue(bars)
                self.assertTrue(all(len(text) <= max(width, 46) for text in bars), max(bars, key=len))

    def test_band_helpers(self):
        self.assertEqual(aircraft_stats.band_index("ground"), 0)
        self.assertEqual(aircraft_stats.band_index(4999.9), 1)
        self.assertEqual(aircraft_stats.band_index(40000), 6)
        self.assertIsNone(aircraft_stats.band_index(None))
        self.assertEqual([aircraft_stats.band_label(index) for index in range(7)],
                         ["ground", "<5k", "<10k", "<20k", "<30k", "<40k", "40k+"])
        from hog import aircraft_view
        self.assertEqual([label for label, _ in aircraft_view.altitude_legend()][1:],
                         [aircraft_stats.band_label(index) for index in range(1, 7)])


if __name__ == "__main__":
    unittest.main()
