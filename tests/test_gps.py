# SPDX-License-Identifier: GPL-3.0-or-later
"""GPS freshness, hostile input, and background lifecycle without GNSS hardware."""
from dataclasses import FrozenInstanceError
import json
import socket
import time
import unittest
from unittest import mock

from hog import gps


def tpv(**fields):
    return {"class": "TPV", "mode": 3, "lat": 50.06, "lon": 19.94, **fields}


class GPSFixTests(unittest.TestCase):
    def setUp(self):
        self.client = gps.Client()
        self.client._connected()

    def test_zero_and_extreme_coordinates_are_valid_and_status_is_immutable(self):
        for mode in (2, 3):
            for lat, lon in ((0, 0), (-90, -180), (90, 180)):
                self.client._report(tpv(mode=mode, lat=lat, lon=lon), now=10)
                status = self.client.snapshot(10)
                self.assertEqual(status.fix.receiver, (lat, lon))
                self.assertEqual(status.text, "GPS %dD lock" % mode)
                with self.assertRaises(FrozenInstanceError):
                    status.fix.lat = 40

    def test_second_gpsd_device_does_not_revoke_the_followed_fix(self):
        # gpsd serving two receivers interleaves their TPVs; the other one's
        # slightly older epochs looked like time moving backwards, and its
        # mode 1 reports like a lost lock, on every other report.
        wall = 1793318400
        stamp = "2026-10-30T00:%02d:%06.3fZ"
        for second in range(4):
            self.client._report(tpv(device="/dev/ttyS0", time=stamp % (0, second)),
                                now=10 + second, wall_time=wall + second)
            status = self.client.snapshot(10 + second + 0.5)
            self.assertEqual((status.fix is not None, status.text), (True, "GPS 3D lock"), second)
            self.client._report(tpv(device="/dev/ttyACM0", lat=1, lon=2, time=stamp % (0, second + 0.8)),
                                now=10 + second + 0.8, wall_time=wall + second + 0.8)
            self.client._report({"class": "TPV", "device": "/dev/ttyACM0", "mode": 1},
                                now=10 + second + 0.9)
            status = self.client.snapshot(10 + second + 0.95)
            self.assertEqual((status.fix.receiver, status.text), ((50.06, 19.94), "GPS 3D lock"), second)
        # The followed receiver loses its lock: the other one's fix takes over.
        self.client._report({"class": "TPV", "device": "/dev/ttyS0", "mode": 1}, now=14)
        self.assertEqual(self.client.snapshot(14).text, "GPS no fix")
        self.client._report(tpv(device="/dev/ttyACM0", lat=1, lon=2, time=stamp % (0, 4.8)),
                            now=14.8, wall_time=wall + 4.8)
        self.assertEqual(self.client.snapshot(14.9).fix.receiver, (1, 2))
        self.client._report(tpv(device="/dev/ttyS0", time=stamp % (0, 5)), now=15, wall_time=wall + 5)
        self.assertEqual(self.client.snapshot(15).fix.receiver, (1, 2))
        # A followed receiver that falls silent is replaced after the fix TTL.
        self.client._report(tpv(device="/dev/ttyS0", time=stamp % (0, 30)), now=40, wall_time=wall + 30)
        self.assertEqual(self.client.snapshot(40).fix.receiver, (50.06, 19.94))
        # Reports without a device name belong to a single-receiver gpsd.
        self.client._connected()
        self.client._report(tpv(time=stamp % (1, 0)), now=50, wall_time=wall + 60)
        self.client._report(tpv(time=stamp % (1, 1)), now=51, wall_time=wall + 61)
        self.assertEqual(self.client.snapshot(51).text, "GPS 3D lock")

    def test_fix_expires_and_ancillary_messages_do_not_renew_it(self):
        self.client._report(tpv(), now=10)
        self.client._report({"class": "SKY", "satellites": []}, now=14)
        self.client._report({"class": "TPV", "mode": 3, "speed": 0}, now=14)
        self.assertIsNotNone(self.client.snapshot(15).fix)
        self.assertIsNone(self.client.snapshot(15.01).fix)
        self.assertIn("stale", self.client.snapshot(15.01).text)
        self.assertIsNone(self.client.snapshot(9).fix)

    def test_stale_followed_device_does_not_block_another_receivers_fresh_fix(self):
        wall = 1793318400
        first = tpv(device="/dev/ttyS0", time="2026-10-30T00:00:00Z")
        for heartbeat in (first, {"class": "TPV", "device": "/dev/ttyS0", "mode": 3, "speed": 0}):
            with self.subTest(heartbeat=heartbeat):
                self.client._connected()
                self.client._report(first, now=10, wall_time=wall)
                for second in range(1, 7):
                    self.client._report(heartbeat, now=10 + second, wall_time=wall + second)
                self.assertIsNone(self.client.snapshot(16).fix)
                self.client._report(tpv(device="/dev/ttyACM0", lat=1, lon=2,
                                        time="2026-10-30T00:00:06Z"),
                                    now=16.1, wall_time=wall + 6.1)
                self.assertEqual(self.client.snapshot(16.1).fix.receiver, (1, 2))

    def test_interleaved_receivers_can_verify_time_with_an_unsynchronized_host_clock(self):
        wall = 1793318400 + 3600
        for second in range(3):
            for device, offset in (("/dev/ttyS0", 0), ("/dev/ttyACM0", 0.5)):
                self.client._report(tpv(device=device, time="2026-10-30T00:00:0%dZ" % second),
                                    now=10 + second + offset, wall_time=wall + second + offset)
        status = self.client.snapshot(12.5)
        self.assertIsNotNone(status.fix)
        self.assertEqual(status.fix.updated_at, 12)

    def test_malformed_competing_receiver_does_not_revoke_a_healthy_fix(self):
        self.client._report(tpv(device="/dev/ttyS0"), now=10)
        original = self.client.snapshot(10)
        for fields in ({"lat": float("nan")}, {"time": "invalid"}, {"mode": 1}):
            self.client._report(tpv(device="/dev/ttyACM0", **fields), now=11)
            self.assertEqual(self.client.snapshot(11), original)

    def test_unverified_device_cannot_keep_its_preference_forever(self):
        wall = 1793318400
        # This source's clock advances too slowly to be trustworthy. Each new
        # bad candidate must not restart the grace period for choosing a GPS.
        for second in range(7):
            self.client._report(tpv(device="/dev/ttyS0",
                                    time="2026-10-30T01:00:00.%03dZ" % second),
                                now=10 + 3 * second, wall_time=wall + 3 * second)
        self.assertIsNone(self.client.snapshot(28).fix)
        self.client._report(tpv(device="/dev/ttyACM0", lat=1, lon=2,
                                time="2026-10-30T00:00:18Z"),
                            now=28.1, wall_time=wall + 18.1)
        self.assertEqual(self.client.snapshot(28.1).fix.receiver, (1, 2))

    def test_no_fix_and_disconnect_revoke_immediately(self):
        for report in ({"class": "TPV", "mode": 1}, {"class": "TPV", "mode": 0},
                       {"class": "TPV", "mode": True}, {"class": "ERROR", "message": "bad"}):
            self.client._report(tpv(), now=10)
            self.client._report(report, now=11)
            self.assertIsNone(self.client.snapshot(11).fix)
        self.client._report(tpv(), now=10)
        self.client._disconnected()
        self.assertIsNone(self.client.snapshot(10).fix)
        self.assertFalse(self.client.snapshot(10).connected)

    def test_invalid_positions_never_become_a_lock(self):
        for lat, lon in ((91, 0), (0, 181), (float("nan"), 0), (0, float("inf")),
                         (True, 0), ("50", 0), (10**400, 0)):
            with self.subTest(lat=lat, lon=lon):
                self.client._report(tpv(lat=lat, lon=lon), now=10)
                self.assertIsNone(self.client.snapshot(10).fix)

    def test_cached_epochs_and_old_timestamps_do_not_extend_lock(self):
        report = tpv(time="2026-10-30T00:00:00Z")
        wall = 1793318400
        self.client._report(report, now=10, wall_time=wall)
        self.assertIsNotNone(self.client.snapshot(10).fix)
        self.client._report(report, now=14, wall_time=wall + 4)
        self.assertIsNone(self.client.snapshot(15.01).fix)
        self.client._report(report, now=20, wall_time=wall + 10)
        self.assertIsNone(self.client.snapshot(20).fix)
        for stamp in ("broken", "2026-10-30T00:00:00", "2026-10-30T00:01:00Z"):
            self.client._report(tpv(time=stamp), now=20, wall_time=wall)
            self.assertIsNone(self.client.snapshot(20).fix)

    def test_reconnect_allows_new_fix_from_same_epoch(self):
        report = tpv(time="2026-10-30T00:00:00Z")
        self.client._report(report, now=10, wall_time=1793318400)
        self.client._disconnected()
        self.client._connected()
        self.client._report(report, now=12, wall_time=1793318402)
        self.assertEqual(self.client.snapshot(12).fix.updated_at, 12)

    def test_malformed_time_does_not_refresh_a_position(self):
        for stamp in (None, False, True, 0, 1793318400, 1.5, [], {}):
            with self.subTest(stamp=stamp):
                self.client._report(tpv(), now=10)
                self.client._report(tpv(time=stamp), now=14)
                status = self.client.snapshot(14)
                self.assertIsNone(status.fix)
                self.assertEqual(status.text, "GPS invalid time")
                # A malformed report does not prevent a later valid fix.
                self.client._report(tpv(time="2026-10-30T00:00:00Z"),
                                    now=15, wall_time=1793318400)
                self.assertEqual(self.client.snapshot(15).fix.updated_at, 15)

    def test_close_keeps_late_worker_events_from_reviving_status(self):
        self.client._report(tpv(), now=10)
        self.client.close()
        for event in (self.client._connected,
                      lambda: self.client._report(tpv(), now=11),
                      lambda: self.client._report({"class": "ERROR", "message": "late"}),
                      self.client._disconnected):
            event()
            self.assertEqual(self.client.snapshot(11), gps.Status(text="GPS stopped"))
        self.client.close()
        self.client.start()
        self.assertIsNone(self.client._thread)

    def test_advancing_fixes_work_with_host_clock_ahead_or_behind(self):
        for offset in (-3600, 3600):
            with self.subTest(offset=offset):
                self.client._connected()
                wall = 1793318400 + offset
                self.client._report(tpv(time="2026-10-30T00:00:00Z"), now=10, wall_time=wall)
                self.assertIsNone(self.client.snapshot(10).fix)
                self.client._report(tpv(time="2026-10-30T00:00:01Z"), now=11, wall_time=wall + 1)
                self.assertEqual(self.client.snapshot(11).fix.updated_at, 11)
                self.client._report(tpv(time="2026-10-30T00:00:02Z"), now=12, wall_time=wall + 2)
                self.assertEqual(self.client.snapshot(12).fix.updated_at, 12)

    def test_unsynchronized_clock_does_not_accept_repeated_or_slow_cached_epochs(self):
        wall = 1793318400 + 3600
        first = tpv(time="2026-10-30T00:00:00Z")
        self.client._report(first, now=10, wall_time=wall)
        self.client._report(first, now=11, wall_time=wall + 1)
        self.assertIsNone(self.client.snapshot(11).fix)
        # One second of source progress after a long pause cannot establish freshness.
        self.client._report(tpv(time="2026-10-30T00:00:01Z"), now=20, wall_time=wall + 10)
        self.assertIsNone(self.client.snapshot(20).fix)
        self.client._report(tpv(time="2026-10-30T00:00:02Z"), now=21, wall_time=wall + 11)
        self.assertIsNotNone(self.client.snapshot(21).fix)
        self.client._report(tpv(time="2026-10-30T00:00:02Z"), now=25, wall_time=wall + 15)
        self.assertIsNone(self.client.snapshot(26.01).fix)

    def test_reversed_epochs_are_rejected_even_with_plausible_host_time(self):
        wall = 1793318400
        self.client._report(tpv(time="2026-10-30T00:00:02Z"), now=10, wall_time=wall + 2)
        self.assertIsNotNone(self.client.snapshot(10).fix)
        self.client._report(tpv(time="2026-10-30T00:00:01Z"), now=11, wall_time=wall + 3)
        self.assertIsNone(self.client.snapshot(11).fix)
        self.client._report(tpv(time="2026-10-30T00:00:04Z"), now=12, wall_time=wall + 4)
        self.assertIsNotNone(self.client.snapshot(12).fix)

    def test_equivalent_epoch_formats_do_not_renew_the_fix(self):
        wall = 1793318400
        self.client._report(tpv(time="2026-10-30T00:00:00Z"), now=10, wall_time=wall)
        self.client._report(tpv(time="2026-10-30T00:00:00.000+00:00"), now=14, wall_time=wall + 4)
        self.assertEqual(self.client.snapshot(14).fix.updated_at, 10)
        self.assertIsNone(self.client.snapshot(15.01).fix)

    def test_unconfirmed_future_epoch_does_not_poison_corrected_source_time(self):
        wall = 1793318400
        self.client._report(tpv(time="2026-10-31T00:00:00Z"), now=10, wall_time=wall)
        self.assertIsNone(self.client.snapshot(10).fix)
        self.client._report(tpv(time="2026-10-30T00:00:01Z"), now=11, wall_time=wall + 1)
        self.assertEqual(self.client.snapshot(11).fix.updated_at, 11)

    def test_corrected_backwards_gps_clock_recovers_on_fresh_progression(self):
        wall = 1793318400 + 3600  # Host itself is unsynchronized.
        self.client._report(tpv(time="2026-10-31T00:00:00Z"), now=10, wall_time=wall)
        self.client._report(tpv(time="2026-10-31T00:00:01Z"), now=11, wall_time=wall + 1)
        self.assertIsNotNone(self.client.snapshot(11).fix)
        corrected = tpv(time="2026-10-30T00:00:02Z")
        self.client._report(corrected, now=12, wall_time=wall + 2)
        self.assertIsNone(self.client.snapshot(12).fix)
        self.client._report(corrected, now=12.5, wall_time=wall + 2.5)
        self.assertIsNone(self.client.snapshot(12.5).fix)
        self.client._report(tpv(time="2026-10-30T00:00:03Z"), now=13, wall_time=wall + 3)
        self.assertEqual(self.client.snapshot(13).fix.updated_at, 13)


class GPSWireTests(unittest.TestCase):
    def test_fragmented_lines_and_malformed_reports(self):
        client = gps.Client()
        conn = mock.Mock()
        valid = json.dumps(tpv()).encode() + b"\r\n"
        conn.recv.side_effect = [b'{"class":', b'not-json}\n', valid[:11], valid[11:], b""]
        client._listen(conn)
        self.assertEqual(client.snapshot().fix.receiver, (50.06, 19.94))

    def test_oversized_complete_and_partial_reports_are_bounded(self):
        for suffix in (b"", b"\n"):
            client = gps.Client()
            conn = mock.Mock()
            conn.recv.side_effect = [b"x" * 4096] * 4 + [b"x" + suffix]
            with self.assertRaisesRegex(OSError, "size limit"):
                client._listen(conn)
            self.assertIsNone(client.snapshot().fix)

    def test_real_socket_watch_and_close(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(2)
        self.addCleanup(server.close)
        client = gps.Client(server.getsockname())
        self.addCleanup(client.close)
        client.start()
        client.start()
        conn, _ = server.accept()
        self.addCleanup(conn.close)
        conn.settimeout(2)
        self.assertEqual(conn.recv(1024), b'?WATCH={"enable":true,"json":true};\n')
        conn.sendall(json.dumps(tpv()).encode() + b"\r\n")
        deadline = time.monotonic() + 1
        while client.snapshot().fix is None and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertIsNotNone(client.snapshot().fix)
        before = time.monotonic()
        client.close()
        self.assertLess(time.monotonic() - before, 1)
        self.assertFalse(client._thread.is_alive())
        self.assertEqual(client.snapshot(), gps.Status(text="GPS stopped"))

    def test_connect_failure_retries_without_leaking_a_lock(self):
        client = gps.Client()
        # End the retry delay immediately so this exercises two attempts.
        with mock.patch("hog.gps.socket.create_connection", side_effect=OSError("refused")) as connect, \
                mock.patch.object(client._stop, "wait", side_effect=lambda _: client._stop.set() if connect.call_count == 2 else None):
            client._run()
        self.assertEqual(connect.call_count, 2)
        self.assertIsNone(client.snapshot().fix)
        self.assertFalse(client.snapshot().connected)


class GPSAppIntegrationTests(unittest.TestCase):
    def setUp(self):
        from hog.app import App
        from hog.radios import AIOV2_PROFILE
        self.app = App(lambda: None, headless=True)
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE

    def test_watcher_starts_once_only_during_running_aircraft_mode(self):
        self.app._running = True
        with mock.patch("hog.app.gps.Client") as make_client:
            client = make_client.return_value
            client.snapshot.return_value = gps.Status(gps.Fix(50, 20, 3, 100), True, "GPS 3D lock")
            self.app.state.mode = "LIVE"
            self.assertIsNone(self.app._aircraft_receiver(100)[0])
            make_client.assert_not_called()
            self.app.state.mode = "ADSB"
            self.assertEqual(self.app._aircraft_receiver(100), ((50, 20), "GPS 3D LOCK"))
            self.assertEqual(self.app._aircraft_receiver(101)[0], (50, 20))
            make_client.assert_called_once_with(gps.DEFAULT_ENDPOINT)
            client.start.assert_called_once()
            self.assertIsNone(self.app.state.aircraft_receiver)  # Manual reference stays separate.

    def test_manual_and_disabled_receivers_do_not_start_watcher(self):
        self.app._running = True
        self.app.state.mode = "ADSB"
        with mock.patch("hog.app.gps.Client") as make_client:
            self.app.state.aircraft_receiver = (0, 0)
            self.assertEqual(self.app._aircraft_receiver(), ((0, 0), "MANUAL RX"))
            self.app.state.aircraft_receiver = None
            self.app.gps_endpoint = None
            self.assertEqual(self.app._aircraft_receiver(), (None, "GPS disabled"))
            make_client.assert_not_called()

    def test_lost_fix_does_not_reuse_current_receiver_position(self):
        self.app._gps_client = mock.Mock()
        self.app._gps_client.snapshot.side_effect = [
            gps.Status(gps.Fix(50, 20, 3, 100), True, "GPS 3D lock"),
            gps.Status(connected=True, text="GPS fix stale"),
        ]
        self.assertEqual(self.app._aircraft_receiver(100)[0], (50, 20))
        self.assertEqual(self.app._aircraft_receiver(106), (None, "GPS fix stale"))

    def test_replay_uses_recorded_receiver_instead_of_current_gps_fix(self):
        from hog.aircraft import Snapshot
        snapshot = Snapshot(({"hex": "ABC123", "seen": 0, "seen_pos": 0, "lat": 0, "lon": 1},),
                            updated_at=100, source_time=1000)
        self.app._aircraft_history.observe(snapshot, now=100, receiver=(0, 0), receiver_label="GPS 2D LOCK")
        self.app._aircraft_replay_at = 101
        self.app._gps_client = mock.Mock()
        self.app._gps_client.snapshot.return_value = gps.Status(gps.Fix(50, 20, 3, 101), True, "GPS 3D lock")
        row = self.app._aircraft_rows()[0]
        self.assertEqual(row["_receiver"], (0, 0))
        self.assertAlmostEqual(row["_range_nm"], 60.04, places=2)

    def test_run_closes_watcher_when_drawing_raises(self):
        self.app.engine = mock.Mock()
        self.app.state.mode = "ADSB"
        with mock.patch("hog.app.gps.Client") as make_client:
            client = make_client.return_value
            client.snapshot.return_value = gps.Status()

            def fail_draw():
                self.app._aircraft_receiver()
                raise RuntimeError("test drawing failure")

            with mock.patch.object(self.app, "draw", side_effect=fail_draw):
                with self.assertRaisesRegex(RuntimeError, "test drawing failure"):
                    self.app.run(frames=1)
            client.close.assert_called_once()
            self.assertFalse(self.app._running)


if __name__ == "__main__":
    unittest.main()
