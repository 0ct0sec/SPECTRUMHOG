# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay remains bounded, historical and based only on received positions."""
import unittest
from dataclasses import FrozenInstanceError, replace

from hog.aircraft import Snapshot, normalize_snapshot
from hog.aircraft_history import History, SearchIndex, HISTORY_SECONDS, MAX_AIRCRAFT, MAX_FRAMES


def snapshot(at, *, lat=50, lon=20, seen_pos=0, session=1, source_time=None, seen=0):
    row = {"hex": "ABC123", "seen": seen, "seen_pos": seen_pos, "lat": lat,
           "lon": lon, "gs": 100, "track": 90, "flight": "HISTORY"}
    return Snapshot((row,), int(at), at, at, at + 1000 if source_time is None else source_time, session)


class AircraftHistoryTests(unittest.TestCase):
    def test_search_only_indexes_replayable_samples_and_expires_the_boundary_anchor(self):
        h = History()
        index = SearchIndex()
        self.assertEqual(index.candidates(h), [])
        h.observe(snapshot(100, seen=59), now=101)
        h.observe(snapshot(102, seen=60), now=103)  # Already expired on arrival.
        h.observe(None, now=104, available=False)
        result, = index.candidates(h)
        self.assertEqual(result["_frame"].at, 101)
        result["flight"] = "EDITED"
        self.assertEqual(index.candidates(h)[0]["flight"], "HISTORY")
        self.assertEqual(h.frame(101).rows[0]["flight"], "HISTORY")
        h.prune(401)
        self.assertEqual(len(index.candidates(h)), 1)
        h.prune(401.1)
        self.assertEqual(index.candidates(h), [])
        self.assertEqual(h.frame(401.1 - HISTORY_SECONDS).observed_at, 101)
        h.observe(snapshot(402), now=402)
        self.assertEqual(index.candidates(h)[0]["_frame"].at, 402)
        h.clear()
        self.assertEqual(index.candidates(h), [])

    def test_search_uses_the_same_row_limit_as_replay(self):
        h = History()
        rows = tuple(dict(hex="%06X" % i, seen=0) for i in range(MAX_AIRCRAFT + 1))
        h.observe(replace(snapshot(100), aircraft=rows), now=100)
        results = SearchIndex().candidates(h)
        self.assertEqual(len(results), MAX_AIRCRAFT)
        self.assertNotIn(rows[-1]["hex"], {row["hex"] for row in results})

    def test_repeated_draws_do_not_record_and_source_is_copied(self):
        h = History()
        source = snapshot(100)
        self.assertTrue(h.observe(source, now=100, receiver=(50, 20), receiver_label="GPS 3D"))
        self.assertFalse(h.observe(source, now=100.2, receiver=(50, 20), receiver_label="GPS 3D"))
        self.assertFalse(h.observe(snapshot(100.5), now=100.5, receiver=(50, 20), receiver_label="GPS 3D"))
        self.assertEqual(len(h._frames), 1)
        source.aircraft[0]["lat"] = -10
        self.assertEqual(h.frame(100).rows[0]["lat"], 50)
        self.assertTrue(h.observe(snapshot(101), now=101, receiver=(50, 20), receiver_label="GPS 3D"))
        self.assertEqual(len(h._frames), 2)

    def test_trail_cache_follows_every_change_to_the_frames(self):
        h = History()
        h.observe(snapshot(100, lat=50), now=100, receiver=(50, 20))
        h.observe(snapshot(101, lat=51, seen_pos=0), now=101, receiver=(50, 20))
        self.assertEqual([point.lat for segment in h.trails(101)["ABC123"] for point in segment], [50, 51])
        key = h._trail_cache_key
        h.trails(101)
        self.assertEqual(h._trail_cache_key, key)
        h.clear()
        h.observe(snapshot(100, lat=55), now=100, receiver=(50, 20))
        h.observe(snapshot(101, lat=56), now=101, receiver=(50, 20))
        self.assertEqual([point.lat for segment in h.trails(101)["ABC123"] for point in segment], [55, 56])
        self.assertNotEqual(h._trail_cache_key, key)
        # Pruning the oldest frame changes the prefix the cursor sees.
        h.observe(snapshot(100 + HISTORY_SECONDS + 1, lat=57), now=100 + HISTORY_SECONDS + 1, receiver=(50, 20))
        self.assertNotIn(55, [point.lat for segment in h.trails(100 + HISTORY_SECONDS + 1)["ABC123"]
                              for point in segment])

    def test_replay_ages_and_receiver_are_historical(self):
        h = History()
        h.observe(snapshot(100, seen_pos=59), now=100, receiver=(50, 20), receiver_label="GPS 2D")
        h.observe(snapshot(110, lat=51), now=110, receiver=(51, 21), receiver_label="GPS 3D")
        frame = h.frame(101)
        self.assertEqual(frame.receiver, (50, 20))
        self.assertEqual(frame.receiver_label, "GPS 2D")
        self.assertEqual(frame.rows[0]["_age"], 1)
        self.assertEqual(frame.rows[0]["_position_age"], 60)
        self.assertEqual(frame.rows[0]["lat"], 50)
        self.assertNotIn("lat", h.frame(102).rows[0])
        self.assertFalse(h.frame(106).available)
        self.assertEqual(h.frame(106).rows[0]["flight"], "HISTORY")
        self.assertEqual(h.frame(171).rows, [])

    def test_never_shows_a_document_before_it_was_received(self):
        h = History()
        h.observe(snapshot(100), now=102, receiver=(50, 20))
        self.assertEqual(h.frame(101).rows, [])
        self.assertIsNone(h.frame(101).receiver)
        self.assertEqual(h.trails(101), {})
        self.assertEqual(h.frame(102).rows[0]["_age"], 2)

    def test_receiver_lock_loss_and_decoder_outage_record_without_new_document(self):
        h = History()
        source = snapshot(100)
        h.observe(source, now=100, receiver=(50, 20), receiver_label="GPS 3D")
        self.assertTrue(h.observe(source, now=100.1, receiver_label="GPS NO FIX"))
        self.assertEqual(h.frame(100.05).receiver, (50, 20))
        self.assertIsNone(h.frame(100.2).receiver)
        self.assertTrue(h.observe(source, now=100.3, available=False, receiver_label="GPS NO FIX"))
        self.assertFalse(h.frame(100.4).available)
        self.assertEqual(len(h.frame(100.4).rows), 1)
        self.assertTrue(h.observe(source, now=100.5, available=True, receiver=(51, 21)))
        self.assertTrue(h.frame(100.6).available)
        self.assertEqual(h.frame(100.6).receiver, (51, 21))

    def test_reception_gap_records_once_whichever_document_arrived_last(self):
        for unsampled in (False, True):
            with self.subTest(unsampled=unsampled):
                h = History()
                source = snapshot(100)
                h.observe(source, now=100, receiver=(50, 20))
                if unsampled:
                    # Decoder documents arrive twice as often as samples are kept.
                    source = snapshot(100.5)
                    self.assertFalse(h.observe(source, now=100.5, receiver=(50, 20)))
                self.assertTrue(h.observe(source, now=100.6, available=False, receiver=(50, 20)))
                frames, version = len(h._frames), h._version
                for step in range(1, 40):
                    self.assertFalse(h.observe(source, now=100.6 + step, available=False, receiver=(50, 20)))
                self.assertEqual((len(h._frames), h._version), (frames, version))
                # Reception resumes with the document that was waiting.
                self.assertTrue(h.observe(snapshot(141), now=141, receiver=(50, 20)))
                self.assertTrue(h.frame(141).available)

    def test_same_document_new_receiver_fix_does_not_change_aircraft(self):
        h = History()
        source = snapshot(100)
        h.observe(source, now=100, receiver=(50, 20))
        h.observe(source, now=101, receiver=(50.1, 20.1))
        self.assertEqual(h.frame(101).rows[0]["_age"], 1)
        self.assertEqual(h.frame(100).receiver, (50, 20))
        self.assertEqual(h.frame(101).receiver, (50.1, 20.1))
        self.assertEqual(len(h.trails(101)["ABC123"][0]), 1)

    def test_replay_receiver_fix_expires_during_an_observer_gap(self):
        h = History()
        h.observe(snapshot(100), now=100, receiver=(50, 20), receiver_label="GPS 3D LOCK",
                  receiver_expires_at=102)
        h.observe(snapshot(120), now=120, receiver_label="GPS fix stale")
        self.assertEqual(h.frame(102).receiver, (50, 20))
        frame = h.frame(102.1)
        self.assertIsNone(frame.receiver)
        self.assertEqual(frame.receiver_label, "GPS fix stale")
        self.assertTrue(frame.available)  # GPS expiry does not revoke aircraft reception.
        self.assertNotIn("_receiver", frame.rows[0])
        self.assertNotIn("_range_nm", frame.rows[0])
        self.assertEqual(frame.rows[0]["lat"], 50)
        self.assertIsNone(h.frame(115).receiver)
        self.assertFalse(h.frame(115).available)

    def test_same_position_fix_renewal_records_its_new_expiry(self):
        h = History()
        source = snapshot(100)
        h.observe(source, now=100, receiver=(50, 20), receiver_expires_at=105)
        self.assertTrue(h.observe(source, now=101, receiver=(50, 20), receiver_expires_at=106))
        self.assertEqual(h.frame(105.5).receiver, (50, 20))
        self.assertIsNone(h.frame(106.1).receiver)
        self.assertEqual(h.frame(100).receiver_expires_at, 105)

    def test_manual_reference_does_not_expire_and_invalid_expiry_is_rejected(self):
        h = History()
        h.observe(snapshot(100), now=100, receiver=(0, 0), receiver_label="MANUAL RX")
        self.assertEqual(h.frame(150).receiver, (0, 0))
        self.assertEqual(h.frame(150).receiver_label, "MANUAL RX")
        for expiry in (float("nan"), float("inf"), True, "105"):
            with self.subTest(expiry=expiry), self.assertRaises(ValueError):
                h.observe(snapshot(101), now=101, receiver=(0, 0), receiver_expires_at=expiry)
        h.observe(snapshot(102), now=102, receiver=(50, 20), receiver_label="GPS 3D LOCK",
                  receiver_expires_at=101)
        self.assertIsNone(h.frame(102).receiver)
        self.assertEqual(h.frame(102).receiver_label, "GPS fix stale")

    def test_five_minute_window_retains_boundary_predecessor(self):
        h = History()
        for at in range(100, 501):
            h.observe(snapshot(at), now=at)
        h.prune(500.4)
        self.assertEqual(h.oldest_at, 500.4 - HISTORY_SECONDS)
        self.assertAlmostEqual(h.frame(h.oldest_at).rows[0]["_age"], .4)
        self.assertEqual(h.frame(200.3).rows, [])
        self.assertLessEqual(len(h._frames), 302)
        self.assertEqual(h.latest_at, 500)
        h.prune(900)
        self.assertIsNone(h.oldest_at)
        self.assertEqual(h.frame(900).rows, [])

    def test_expiring_all_frames_releases_trail_cache(self):
        h = History()
        h.observe(snapshot(100), now=100)
        self.assertTrue(h.trails(100))
        self.assertIsNotNone(h._trail_cache_key)
        h.prune(500)
        self.assertIsNone(h._trail_cache_key)
        self.assertEqual(h._trail_cache, {})
        h.observe(snapshot(501, lon=21), now=501)
        self.assertEqual(h.trails(501)["ABC123"][0][0].lon, 21)

    def test_memory_cap_and_invalid_clock(self):
        h = History()
        source = snapshot(100)
        many = tuple(dict(source.aircraft[0], hex="%06X" % n) for n in range(MAX_AIRCRAFT + 100))
        h.observe(replace(source, aircraft=many), now=100)
        self.assertEqual(len(h.frame(100).rows), MAX_AIRCRAFT)
        self.assertEqual(len(many), MAX_AIRCRAFT + 100)
        for n in range(MAX_FRAMES + 20):
            h.observe(source, now=100 + (n + 1) / 1000, available=bool(n % 2))
        self.assertLessEqual(len(h._frames), MAX_FRAMES)
        h.observe(snapshot(50), now=50)
        self.assertEqual(h.oldest_at, 50)
        self.assertEqual(h.frame(49).rows, [])
        for method in (h.prune, h.frame, h.trails):
            with self.assertRaises(ValueError):
                method(float("nan"))

    def test_trails_deduplicate_positions_and_split_restarts_and_gaps(self):
        h = History()
        for at, lon, age, session, available in (
                (100, 20, 0, 1, True), (101, 20, 1, 1, True),
                (102, 20.1, 0, 1, True), (103, 20.2, 0, 2, True),
                (104, 20.3, 0, 2, True), (105, 20.3, 1, 2, False),
                (106, 20.4, 0, 2, True), (115, 20.5, 0, 2, True)):
            h.observe(snapshot(at, lon=lon, seen_pos=age, session=session), now=at, available=available)
        segments = h.trails(115)["ABC123"]
        self.assertEqual([[point.lon for point in segment] for segment in segments],
                         [[20, 20.1], [20.2, 20.3], [20.4], [20.5]])
        self.assertEqual([[p.lon for p in segment] for segment in h.trails(102)["ABC123"]],
                         [[20, 20.1]])
        self.assertEqual(h.trails(115, addresses={"OTHER"}), {})

    def test_old_or_missing_position_and_backward_source_are_not_joined(self):
        h = History()
        h.observe(snapshot(100), now=100)
        h.observe(snapshot(101, lat=None), now=101)
        h.observe(snapshot(102, lon=20.2, source_time=100), now=102)
        h.observe(snapshot(103, lon=20.3, seen_pos=61), now=103)
        self.assertEqual([[p.lon for p in segment] for segment in h.trails(103)["ABC123"]],
                         [[20], [20.2]])
        self.assertEqual(h.trails(103, seconds=0), {})

    def test_fresh_stationary_reports_preserve_continuity_without_extra_points(self):
        h = History()
        for at in range(100, 121):
            h.observe(snapshot(at), now=at)
        h.observe(snapshot(121, lon=20.1), now=121)
        segments = h.trails(121)["ABC123"]
        self.assertEqual([[point.at for point in segment] for segment in segments], [[120, 121]])
        self.assertEqual([[point.lon for point in segment] for segment in segments], [[20, 20.1]])
        # Rebuilding at an earlier cursor still uses only reports received then.
        self.assertEqual(h.trails(105)["ABC123"][0][0].at, 105)

    def test_cached_stationary_position_does_not_extend_trail_continuity(self):
        h = History()
        for at in range(100, 121):
            h.observe(snapshot(at, seen_pos=at - 100), now=at)
        h.observe(snapshot(121, lon=20.1), now=121)
        self.assertEqual([[point.at for point in segment] for segment in h.trails(121)["ABC123"]],
                         [[100], [121]])

    def test_rounded_cached_position_ages_do_not_fragment_or_renew_the_trail(self):
        h = History()
        for index in range(20):
            elapsed = index * 1.0543
            source_time = round(1_730_000_000 + elapsed, 3)
            data = {"now": source_time, "messages": index,
                    "aircraft": [{"hex": "ABC123", "seen": 0,
                                  "seen_pos": round(elapsed, 3), "lat": 50, "lon": 20}]}
            source = normalize_snapshot(data, wall_time=1_730_000_000 + (elapsed + .031),
                                        monotonic=100 + elapsed + .031)
            h.observe(source, now=source.received_at)
        segments = h.trails(source.received_at)["ABC123"]
        self.assertEqual(len(segments), 1)
        self.assertEqual(len(segments[0]), 1)
        self.assertAlmostEqual(segments[0][0].at, 100, delta=.001001)
        # Timestamp rounding cannot keep a cached fix joined to new motion.
        h.observe(snapshot(122, lon=20.1), now=122)
        self.assertEqual([[point.lon for point in segment] for segment in h.trails(122)["ABC123"]],
                         [[20], [20.1]])

    def test_stationary_timestamp_regression_keeps_newest_evidence(self):
        h = History()
        h.observe(snapshot(100), now=100)
        h.observe(snapshot(101, seen_pos=1.001), now=101)
        h.observe(snapshot(102, lon=20.1), now=102)
        self.assertEqual([[point.at for point in segment] for segment in h.trails(102)["ABC123"]],
                         [[100, 102]])
        # A different position at an older timestamp remains a discontinuity.
        h.observe(snapshot(103, seen_pos=2, lon=20.2), now=103)
        self.assertEqual([[point.at for point in segment] for segment in h.trails(103)["ABC123"]],
                         [[100, 102], [101]])

    def test_stationary_timestamp_regression_beyond_precision_breaks_trail(self):
        for age in (1.002, 2, 10):
            with self.subTest(age=age):
                h = History()
                h.observe(snapshot(100), now=100)
                h.observe(snapshot(101, seen_pos=age), now=101)
                h.observe(snapshot(102, lon=20.1), now=102)
                self.assertEqual([[point.at for point in segment]
                                  for segment in h.trails(102)["ABC123"]],
                                 [[100], [101 - age, 102]])

    def test_missing_or_expired_positions_split_the_observed_trail(self):
        for changes in ({"lat": None}, {"seen_pos": 61}, {"seen": 61}):
            with self.subTest(changes=changes):
                h = History()
                h.observe(snapshot(100), now=100)
                h.observe(snapshot(101, **changes), now=101)
                h.observe(snapshot(102, lon=20.1), now=102)
                self.assertEqual([[point.at for point in segment] for segment in h.trails(102)["ABC123"]],
                                 [[100], [102]])

    def test_aircraft_absent_from_a_document_breaks_only_its_own_trail(self):
        h = History()
        source = snapshot(100)
        other = dict(source.aircraft[0], hex="DEF456")
        h.observe(replace(source, aircraft=source.aircraft + (other,)), now=100)
        missing = snapshot(101, lon=20.1)
        h.observe(replace(missing, aircraft=(dict(missing.aircraft[0], hex="DEF456"),)), now=101)
        returned = snapshot(102, lon=20.2)
        h.observe(replace(returned, aircraft=returned.aircraft +
                          (dict(returned.aircraft[0], hex="DEF456"),)), now=102)
        trails = h.trails(102)
        self.assertEqual([[point.at for point in segment] for segment in trails["ABC123"]],
                         [[100], [102]])
        self.assertEqual([[point.at for point in segment] for segment in trails["DEF456"]],
                         [[100, 101, 102]])

    def test_empty_document_splits_all_previously_observed_trails(self):
        h = History()
        h.observe(snapshot(100), now=100)
        h.observe(replace(snapshot(101), aircraft=()), now=101)
        h.observe(snapshot(102, lon=20.1), now=102)
        self.assertEqual([[point.at for point in segment] for segment in h.trails(102)["ABC123"]],
                         [[100], [102]])

    def test_uninitialised_and_stale_snapshot_do_not_start_history(self):
        h = History()
        self.assertFalse(h.observe(Snapshot(), now=100))
        self.assertFalse(h.observe(snapshot(90), now=100))
        self.assertFalse(h.observe(None, now=100))
        self.assertIsNone(h.oldest_at)

    def test_cached_trails_obey_exact_boundary_and_future_observation_cutoff(self):
        h = History()
        for at in range(100, 401):
            h.observe(snapshot(at, lon=20 + (at - 100) / 1000), now=at)
        first = h.trails(400)
        self.assertEqual(first["ABC123"][0][0].at, 100)
        later = h.trails(400.01)
        self.assertEqual(later["ABC123"][0][0].at, 101)
        self.assertEqual(len(first["ABC123"][0]), 301)
        first.pop("ABC123")  # Returned dictionaries do not expose the cache.
        self.assertEqual(len(h.trails(400)["ABC123"][0]), 301)
        with self.assertRaises(FrozenInstanceError):
            later["ABC123"][0][0].lon = 0
        replay = h.trails(399)
        h.observe(snapshot(401, lon=21), now=401)
        self.assertTrue(all(point.at <= 399 for segment in h.trails(399)["ABC123"]
                            for point in segment))
        self.assertEqual(replay["ABC123"][0][-1].at, 399)
        display = h.frame(399).rows
        display[0]["lon"] = 0
        self.assertNotEqual(h.frame(399).rows[0]["lon"], 0)


if __name__ == "__main__":
    unittest.main()
