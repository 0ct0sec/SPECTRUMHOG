# SPDX-License-Identifier: GPL-3.0-or-later
"""Arrival/departure cues follow live contacts, not acquisition interruptions."""
from dataclasses import replace
import unittest

from hog.aircraft import Snapshot
from hog.aircraft_alerts import Membership


def snapshot(at, *addresses, seen=0, session=1, source_time=None):
    return Snapshot(
        aircraft=tuple({"hex": address, "seen": seen} for address in addresses),
        updated_at=at, received_at=at,
        source_time=at + 1000 if source_time is None else source_time,
        decoder_started_at=session,
    )


class AircraftMembershipTests(unittest.TestCase):
    def test_initial_contacts_arrive_once_and_repeated_frames_stay_quiet(self):
        tracker = Membership()
        source = snapshot(100, "AAAAAA", "BBBBBB")
        self.assertEqual(tracker.update(source, now=100), ("arrived",))
        self.assertEqual(tracker.update(source, now=100), ())
        self.assertEqual(tracker.update(source, now=100.2), ())
        self.assertEqual(tracker.update(snapshot(101, "AAAAAA", "BBBBBB"), now=101), ())

    def test_empty_start_does_not_hide_the_first_arrival(self):
        tracker = Membership()
        self.assertEqual(tracker.update(None, now=99), ())
        self.assertEqual(tracker.update(Snapshot(), now=99), ())
        self.assertEqual(tracker.update(snapshot(100), now=100), ())
        self.assertEqual(tracker.update(snapshot(101, "AAAAAA"), now=101), ("arrived",))

    def test_batch_changes_emit_one_cue_per_direction(self):
        tracker = Membership()
        tracker.update(snapshot(100, "AAAAAA", "BBBBBB", "CCCCCC"), now=100)
        self.assertEqual(tracker.update(snapshot(101, "AAAAAA", "DDDDDD", "EEEEEE"), now=101),
                         ("arrived", "left"))
        self.assertEqual(tracker.update(snapshot(102, "AAAAAA"), now=102), ("left",))
        self.assertEqual(tracker.update(snapshot(103), now=103), ("left",))
        self.assertEqual(tracker.update(snapshot(104), now=104), ())

    def test_sort_and_telemetry_changes_do_not_change_membership(self):
        tracker = Membership()
        tracker.update(snapshot(100, "AAAAAA", "BBBBBB"), now=100)
        source = snapshot(101, "BBBBBB", "AAAAAA")
        source.aircraft[0].update(flight="NEWNAME", alt_baro="ground", lat=50, lon=20, seen_pos=0)
        self.assertEqual(tracker.update(source, now=101), ())

    def test_message_expiry_advances_between_fresh_source_documents(self):
        tracker = Membership()
        source = snapshot(100, "AAAAAA", seen=59)
        self.assertEqual(tracker.update(source, now=100), ("arrived",))
        self.assertEqual(tracker.update(source, now=101), ())  # Exactly 60 s remains visible.
        self.assertEqual(tracker.update(source, now=101.01), ("left",))
        self.assertEqual(tracker.update(source, now=102), ())

    def test_invalid_or_stale_sources_never_announce_departures(self):
        for unavailable in (None, Snapshot(), snapshot(95), snapshot(106)):
            with self.subTest(source=unavailable):
                tracker = Membership()
                tracker.update(snapshot(100, "AAAAAA"), now=100)
                self.assertEqual(tracker.update(unavailable, now=101), ())
                self.assertTrue(tracker.interrupted)
                self.assertEqual(tracker.update(snapshot(102, "AAAAAA"), now=102), ())

    def test_pause_or_disconnection_does_not_turn_cached_expiry_into_departure(self):
        tracker = Membership()
        source = snapshot(100, "AAAAAA", seen=59)
        tracker.update(source, now=100)
        self.assertEqual(tracker.update(source, now=100.5, available=False), ())
        self.assertEqual(tracker.update(source, now=102, available=False), ())
        self.assertEqual(tracker.update(snapshot(103), now=103), ())

    def test_decoder_rebuild_can_be_empty_then_restore_known_contacts_incrementally(self):
        tracker = Membership()
        tracker.update(snapshot(100, "AAAAAA", "BBBBBB"), now=100)
        self.assertEqual(tracker.update(snapshot(101, session=2), now=101), ())
        self.assertTrue(tracker.interrupted)
        self.assertEqual(tracker.update(snapshot(102, "AAAAAA", session=2), now=102), ())
        self.assertEqual(tracker.update(snapshot(103, "AAAAAA", "BBBBBB", session=2), now=103), ())
        self.assertEqual(tracker.update(snapshot(104, "AAAAAA", "BBBBBB", "CCCCCC", session=2), now=104),
                         ("arrived",))

    def test_known_contact_suppression_ends_at_original_message_expiry(self):
        tracker = Membership()
        tracker.update(snapshot(100, "AAAAAA", seen=59), now=100)
        tracker.update(None, now=100.5)
        self.assertEqual(tracker.update(snapshot(101, session=2), now=101), ())
        self.assertEqual(tracker.update(snapshot(101.1, "AAAAAA", session=2), now=101.1), ("arrived",))

    def test_reacquired_contact_can_later_depart_and_arrive_again(self):
        tracker = Membership()
        tracker.update(snapshot(100, "AAAAAA"), now=100)
        tracker.update(None, now=100.5)
        self.assertEqual(tracker.update(snapshot(101, "AAAAAA", session=2), now=101), ())
        self.assertEqual(tracker.update(snapshot(102, session=2), now=102), ("left",))
        self.assertEqual(tracker.update(snapshot(103, "AAAAAA", session=2), now=103), ("arrived",))

    def test_timestamp_discontinuities_rebaseline_without_departure_or_duplicate_arrival(self):
        cases = (
            (101, 1099),  # Source time moves backward.
            (101, 1110),  # Missing source interval, even with frequent UI calls.
            (106, 1101),  # UI observation gap, even with an otherwise contiguous source.
            (99, 1101),   # Monotonic observer time moves backward.
        )
        for now, source_time in cases:
            with self.subTest(now=now, source_time=source_time):
                tracker = Membership()
                tracker.update(snapshot(100, "AAAAAA"), now=100)
                source = snapshot(now, source_time=source_time)
                self.assertEqual(tracker.update(source, now=now), ())
                self.assertTrue(tracker.interrupted)
                restored = replace(snapshot(now + 1, "AAAAAA"), source_time=source_time + 1)
                self.assertEqual(tracker.update(restored, now=now + 1), ())


if __name__ == "__main__":
    unittest.main()


class AircraftAlertTests(unittest.TestCase):
    def test_first_recovered_document_can_start_a_new_alert_episode_after_expiry(self):
        from hog.aircraft_alerts import Alerts
        for fields in ({"squawk": "7700"}, {"spi": True}):
            for gap_reported in (False, True):
                with self.subTest(fields=fields, gap_reported=gap_reported):
                    tracker = Alerts()
                    rows = [{"hex": "AAAAAA", "_age": 0, **fields}]
                    first = tracker.update(rows, now=100, session=1)
                    self.assertEqual(len(first), 1)
                    if gap_reported:
                        tracker.update([], now=101, available=False)
                    self.assertEqual(tracker.update(rows, now=161, session=2), first)
                    self.assertEqual(tracker.update(rows, now=162, session=2), ())

    def test_interrupted_alert_expires_from_its_last_message_not_the_gap(self):
        from hog.aircraft_alerts import Alerts
        tracker = Alerts()
        row = {"hex": "AAAAAA", "squawk": "7700", "_age": 59}
        first = tracker.update([row], now=100, session=1)
        tracker.update([], now=100.5, available=False)
        self.assertEqual(tracker.update([], now=101, session=2), ())
        self.assertEqual(tracker.update([dict(row, _age=0)], now=101.1, session=2), first)

    def test_each_episode_is_reported_once_and_survives_reception_gaps(self):
        from hog.aircraft_alerts import Alerts
        tracker = Alerts()
        rows = [{"hex": "AAAAAA", "squawk": "7700"}, {"hex": "BBBBBB", "spi": True}, {"hex": "CCCCCC"}]
        self.assertEqual(tracker.update(rows), (("AAAAAA", "emergency", "squawk 7700 (emergency)"),
                                                ("BBBBBB", "ident", "IDENT")))
        self.assertEqual(tracker.update(rows), ())
        self.assertEqual(tracker.update([], available=False), ())
        self.assertEqual(tracker.update(rows), ())
        rows[0]["emergency"] = "general"
        self.assertEqual(tracker.update(rows), ())  # The squawk still describes the same episode.
        rows[0]["squawk"] = "1000"
        self.assertEqual(tracker.update(rows), (("AAAAAA", "emergency", "status general (general emergency)"),))
        self.assertEqual(tracker.update(rows[1:]), ())
        self.assertEqual(tracker.update(rows), (("AAAAAA", "emergency", "status general (general emergency)"),))
        rows[1]["spi"] = False
        self.assertEqual(tracker.update(rows), ())
        rows[1]["spi"] = True
        self.assertEqual(tracker.update(rows), (("BBBBBB", "ident", "IDENT"),))
        self.assertEqual(tracker.update([{"squawk": "7700"}, {"hex": 1, "spi": True}]), ())

    def test_gaps_and_decoder_restarts_keep_episodes_until_message_expiry(self):
        from hog.aircraft import AIRCRAFT_TTL
        from hog.aircraft_alerts import Alerts
        tracker = Alerts()
        rows = [{"hex": "AAAAAA", "squawk": "7700"}, {"hex": "BBBBBB", "spi": True}]
        self.assertEqual(len(tracker.update(rows, now=100, session=1)), 2)
        # The restarted decoder lists the contacts again over several documents.
        self.assertEqual(tracker.update([], now=101, available=False), ())
        self.assertEqual(tracker.update([], now=102, session=2), ())
        self.assertEqual(tracker.update(rows[:1], now=103, session=2), ())
        self.assertEqual(tracker.update(rows, now=104, session=2), ())
        # A contact silent past its message expiry starts a new episode on return.
        self.assertEqual(tracker.update([], now=105, available=False), ())
        self.assertEqual(tracker.update([], now=105 + AIRCRAFT_TTL + 1, session=3), ())
        self.assertEqual(tracker.update(rows, now=105 + AIRCRAFT_TTL + 2, session=3),
                         (("AAAAAA", "emergency", "squawk 7700 (emergency)"), ("BBBBBB", "ident", "IDENT")))
        # A quiet contact whose code changed on return is a new episode.
        tracker.update([], now=200, available=False)
        rows[0]["squawk"] = "7600"
        self.assertEqual(tracker.update(rows, now=201, session=3),
                         (("AAAAAA", "emergency", "squawk 7600 (radio failure)"),))

    def test_listed_contact_ends_its_episode_only_once_its_codes_are_seen_cleared(self):
        from hog.aircraft_alerts import Alerts
        tracker = Alerts()
        alerting = [{"hex": "AAAAAA", "squawk": "7700"}, {"hex": "BBBBBB", "spi": True}]
        self.assertEqual(len(tracker.update(alerting, now=100, session=1)), 2)
        tracker.update([], now=101, available=False)
        # A rebuilt list shows the contacts before their surveillance replies arrive.
        self.assertEqual(tracker.update([{"hex": "AAAAAA"}, {"hex": "BBBBBB", "squawk": "1000"}],
                                        now=102, session=2), ())
        self.assertEqual(tracker.update(alerting, now=103, session=2), ())
        # Seen with its codes cleared, a fresh alert is a new episode, even after a pause.
        tracker.update([], now=104, available=False)
        cleared = [{"hex": "AAAAAA", "squawk": "1200"}, {"hex": "BBBBBB", "spi": False}]
        self.assertEqual(tracker.update(cleared, now=105, session=2), ())
        self.assertEqual(tracker.update(alerting, now=106, session=2),
                         (("AAAAAA", "emergency", "squawk 7700 (emergency)"), ("BBBBBB", "ident", "IDENT")))
        # Without a gap, an expired code field keeps the episode until the code is seen again.
        self.assertEqual(tracker.update([{"hex": "AAAAAA", "emergency": "none"}, {"hex": "BBBBBB"}],
                                        now=107, session=2), ())
        self.assertEqual(tracker.update(alerting, now=108, session=2),
                         (("AAAAAA", "emergency", "squawk 7700 (emergency)"),))
