# SPDX-License-Identifier: GPL-3.0-or-later
"""Single-tuner aircraft source rotation at I/Q block boundaries."""
import threading
import unittest
from unittest.mock import Mock, call, patch

from hog import aircraft, aircraft_map, aircraft_sources as sources, aircraft_view
from hog.app import App
from hog.engine import Engine, State
from hog.proto import Capture, HogError
from hog.radios import AIOV2_PROFILE


class AircraftDwellTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("time.monotonic", return_value=100.0))
        self.state = State(profile=AIOV2_PROFILE, mode="ADSB", band="fm", centre_mhz=1090,
                           connected=True, rate=2)
        self.engine = Engine(lambda: None, self.state, threading.Lock())
        self.radio = self.engine.radio = Mock(bytes_in=0)
        self.radio.read_stream.side_effect = self.read
        self.available = set(sources.SOURCES.values())
        self.enterContext(patch.object(sources, "executable", side_effect=self.available.__contains__))
        self.adsb = self.enterContext(patch.object(aircraft, "Decoder")).return_value
        self.adsb.snapshot.return_value = aircraft.Snapshot()
        self.traffic = self.enterContext(patch.object(sources, "TrafficDecoder"))
        self.traffic.side_effect = self.decoder
        self.addCleanup(self.engine._stop_streams)

    def decoder(self, name, **kwargs):
        decoder = Mock()
        decoder.snapshot.return_value = aircraft.Snapshot(source=name)
        return decoder

    def read(self, n, rate):
        spec = sources.SOURCES[self.state.aircraft_source]
        self.assertEqual(self.radio.set_freq.call_args, call(spec.mhz))
        self.assertEqual(self.state.centre_mhz, spec.mhz)
        self.assertEqual((n, rate), (aircraft.BLOCK_SAMPLES, spec.rate_key))
        return Capture(n, spec.rate, spec.mhz, bytes(n * 2))

    def test_scan_retains_contacts_without_putting_them_in_next_decoder(self):
        e, s = self.engine, self.state
        self.adsb.snapshot.return_value = aircraft.Snapshot(
            (dict(hex="ABC123", seen=2),), 1, 100, 100, 1000)
        e._apply("aircraft_source", ("all", 10))
        e._aircraft_once()
        self.clock.return_value = 110
        e._aircraft_once()
        self.assertEqual(s.aircraft_snapshot.source, "vdl2")
        self.assertEqual(s.aircraft_snapshot.aircraft, ())
        self.assertEqual(s.aircraft_retained.aircraft[0]["seen"], 12)
        e._apply("mode", ("LIVE",))
        self.assertIsNone(s.aircraft_retained)

    def test_marker_survives_full_scan_until_a_new_fix_or_its_own_expiry(self):
        app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(app.scr.out.close)
        e, s = self.engine, self.state
        app.state, app.engine, app.lock = s, e, e.lock
        s.aircraft_receiver = (50, 20)
        fix = dict(hex="ABC123", seen=0, lat=50.2, lon=20.1, seen_pos=1, track=90, gs=310)
        self.adsb.snapshot.return_value = aircraft.Snapshot((fix,), 1, 100, 100, 1000)
        e._apply("aircraft_source", ("all", 10))
        e._aircraft_once()

        def marker():
            app.draw()
            return {(x, y) for x, y, addr in app._aircraft_targets if addr == "ABC123"
                    and app.scr.cells[y][x][0] in aircraft_map.ARROW_GLYPHS[1:]}

        self.adsb.snapshot.return_value = aircraft.Snapshot()
        previous = None
        for source in (*tuple(sources.SOURCES)[1:], "1090"):
            self.clock.return_value += 11
            e._aircraft_once()
            self.assertEqual(s.aircraft_source, source)
            cells = marker()
            self.assertTrue(cells, source)
            if previous is not None:
                self.assertEqual(cells, previous)
            previous = cells
            self.assertIn("LAST FIX", app.scr.dump_text())
        self.assertEqual(self.clock.return_value, 177)
        self.assertIn("LAST FIX 78s ago", app.scr.dump_text())
        self.adsb.snapshot.return_value = aircraft.Snapshot(
            (dict(hex="ABC123", seen=0, flight="NEW"),), 1, 177, 177, 1077)
        e._aircraft_once()
        self.assertEqual(marker(), previous)
        row, = app._aircraft_rows()
        self.assertEqual((row["_age"], row["_position_age"]), (0, 78))
        self.assertNotIn("track", row)
        self.assertIn("Position age: 78.0 s (last fix)", aircraft_view.detail_lines(row, 80))
        self.clock.return_value = 230
        self.assertFalse(marker())
        self.assertEqual([r["hex"] for r in app._aircraft_rows()], ["ABC123"])

    def test_long_dwell_keeps_early_position_and_replaces_it_on_return(self):
        e, s = self.engine, self.state
        s.aircraft_receiver = (50, 20)
        fix = dict(hex="ABC123", seen=0, lat=50.2, lon=20.1, seen_pos=0)
        self.adsb.snapshot.return_value = aircraft.Snapshot((fix,), 1, 100, 100, 1000)
        e._apply("aircraft_source", ("all", 120))
        e._aircraft_once()
        self.clock.return_value = 161
        self.adsb.snapshot.return_value = aircraft.Snapshot((), 1, 161, 161, 1061)
        e._aircraft_once()
        for i in range(1, 8):
            self.clock.return_value = 100 + 121 * i
            e._aircraft_once()
        now = self.clock.return_value
        self.assertEqual(s.aircraft_source, "1090")

        def display():
            picture = aircraft.traffic_picture(s.aircraft_retained, s.aircraft_snapshot, now)
            return aircraft_view.rows(picture, now)

        old, = display()
        self.assertEqual(old["_position_age"], 847)
        self.adsb.snapshot.return_value = aircraft.Snapshot(
            (dict(fix, lat=50.4),), 1, now, now, 2000)
        e._aircraft_once()
        new, = display()
        self.assertEqual((new["lat"], new["_position_age"]), (50.4, 0))
        self.assertNotIn("_retained_position", new)

    def test_paused_scan_keeps_the_final_fix_when_live_telemetry_expires(self):
        e, s = self.engine, self.state
        e._apply("aircraft_source", ("all", 10))
        for at, lon in ((100, 21), (105, 22)):
            self.clock.return_value = at
            fix = dict(hex="ABC123", seen=0, lat=50, lon=lon, seen_pos=0)
            self.adsb.snapshot.return_value = aircraft.Snapshot((fix,), 1, at, at, at + 1000)
            e._aircraft_once()
        e._apply("paused", (True,))
        self.clock.return_value = 166
        picture = aircraft.traffic_picture(s.aircraft_retained, s.aircraft_snapshot, 166)
        row, = aircraft_view.rows(picture, 166)
        self.assertEqual((row["lon"], row["_position_age"]), (22, 61))

    def test_longer_dwell_cannot_revive_expired_reports_or_fixes(self):
        e, s = self.engine, self.state
        s.aircraft_snapshot = aircraft.Snapshot((
            dict(hex="ABC100", seen=59),
            dict(hex="ABC101", seen=1, lat=50, lon=20, seen_pos=59),
            dict(hex="ABC102", seen=0, lat=51, lon=21, seen_pos=1),
        ), updated_at=100)
        e._apply("aircraft_source", ("vdl2",))
        self.clock.return_value = 102
        e._apply("aircraft_source", ("all", 10))
        first, second = s.aircraft_retained.aircraft
        self.assertEqual((first["hex"], first["seen"]), ("ABC101", 3))
        self.assertNotIn("lat", first)
        self.assertEqual((second["hex"], second["seen_pos"]), ("ABC102", 3))
        self.clock.return_value = 230
        e._apply("aircraft_source", ("all", 30))
        last, = s.aircraft_retained.aircraft
        self.assertEqual((last["hex"], last["seen"]), ("ABC102", 130))
        self.assertNotIn("lat", last)

    def test_enabling_scan_caches_only_still_visible_parts_of_current_document(self):
        e, s = self.engine, self.state
        s.aircraft_snapshot = aircraft.Snapshot((
            dict(hex="ABC100", seen=59),
            dict(hex="ABC101", seen=1, lat=50, lon=20, seen_pos=59),
        ), updated_at=100)
        self.clock.return_value = 102
        e._apply("aircraft_source", ("all", 10))
        e._apply("paused", (True,))
        self.clock.return_value = 163
        e._apply("paused", (False,))
        e._aircraft_once()
        row, = s.aircraft_retained.aircraft
        self.assertEqual(row["hex"], "ABC101")
        self.assertNotIn("lat", row)

    def test_visit_every_preset_in_order_from_first_good_block_and_wrap(self):
        e, s = self.engine, self.state
        s.aircraft_receiver = (50.0, 20.0)
        e._apply("aircraft_source", ("all", 10))

        def delayed_feed(iq):
            self.clock.return_value += 4

        self.adsb.feed.side_effect = delayed_feed
        e._aircraft_once()
        self.adsb.feed.side_effect = None
        self.assertEqual(s.aircraft_dwell_until, 114)
        self.clock.return_value = 113.99
        e._aircraft_once()
        self.assertEqual(self.adsb.feed.call_count, 2)
        self.radio.stop_stream.assert_not_called()
        for i, name in enumerate(("vdl2", "acars", "acars-low", "glider", "p3i", "uat", "1090")):
            with self.subTest(name=name):
                old = e._aircraft_decoder
                self.radio.reset_mock()
                self.clock.return_value = 114 + 10 * i
                e._aircraft_once()
                old.close.assert_called_once()
                self.radio.assert_has_calls([call.stop_stream(), call.set_freq(sources.SOURCES[name].mhz)])
                self.assertEqual((s.aircraft_source, s.aircraft_snapshot.source), (name, name))
                self.assertEqual(s.aircraft_dwell_until, self.clock.return_value + 10)
                self.assertEqual(s.rate, 2)

    def test_usb_failure_does_not_arm_dwell_or_skip_working_decoder(self):
        e, s = self.engine, self.state
        e._apply("aircraft_source", ("all", 10))
        self.radio.read_stream.side_effect = OSError("USB disconnected")
        with self.assertRaisesRegex(OSError, "USB disconnected"):
            e._aircraft_once()
        self.assertEqual(s.aircraft_dwell_until, 0)
        e._stop_streams()
        self.clock.return_value += 100
        self.radio.read_stream.side_effect = self.read
        e._aircraft_once()
        self.assertEqual((s.aircraft_source, s.aircraft_dwell_until), ("1090", 210))

    def test_choosing_current_source_during_read_holds_without_interrupting_it(self):
        e, s = self.engine, self.state
        e._apply("aircraft_source", ("all",))
        e._aircraft_once()
        self.assertEqual(s.aircraft_dwell_s, sources.DEFAULT_DWELL_S)
        e.post("aircraft_source", "1090")
        e._aircraft_once()
        self.clock.return_value += 600
        e._aircraft_once()
        self.assertEqual((s.aircraft_dwell_s, s.aircraft_dwell_until), (0, 0))
        self.assertEqual(self.adsb.feed.call_count, 3)
        self.radio.stop_stream.assert_not_called()

    def test_invalid_dwell_does_not_change_live_scan(self):
        e, s = self.engine, self.state
        e._apply("aircraft_source", ("all", 60))
        e._aircraft_once()
        for value in (0, -1, 60.0, "60", True):
            with self.subTest(value=value):
                s.error = ""
                e._apply("aircraft_source", ("all", value))
                self.assertIn("dwell", s.error)
                self.assertEqual((s.aircraft_dwell_s, s.aircraft_dwell_until), (60, 160))
                self.radio.stop_stream.assert_not_called()

    def test_airband_and_pause_resume_current_source_with_a_full_dwell(self):
        e, s = self.engine, self.state
        e._apply("aircraft_source", ("all", 10))
        e._aircraft_once()
        self.clock.return_value += 10
        e._aircraft_once()
        for command in ("aircraft_listen", "paused"):
            with self.subTest(command=command):
                decoder = e._aircraft_decoder
                e._apply(command, (True,))
                decoder.close.assert_called_once()
                self.assertEqual(s.aircraft_dwell_until, 0)
                self.clock.return_value += 90
                e._apply(command, (False,))
                e._aircraft_once()
                self.assertEqual(s.aircraft_source, "vdl2")
                self.assertEqual(s.aircraft_dwell_until, self.clock.return_value + 10)
                self.assertIsNot(e._aircraft_decoder, decoder)

    def test_only_eligible_source_keeps_stream_until_glider_has_a_fix(self):
        self.available.intersection_update(sources.SOURCES[k] for k in ("1090", "glider"))
        e = self.engine
        e._apply("aircraft_source", ("all", 10))
        e._aircraft_once()
        self.clock.return_value += 10
        e._aircraft_once()
        self.radio.stop_stream.assert_not_called()
        self.assertEqual(self.adsb.feed.call_count, 2)
        e.gps_status = Mock(return_value=Mock(receiver=(50.0, 20.0)))
        self.clock.return_value += 10
        e._aircraft_once()
        self.assertEqual(self.state.aircraft_source, "glider")
        self.assertEqual(e._aircraft_decoder.feed.call_args.kwargs["receiver"], (50.0, 20.0))
        e.gps_status.return_value = None
        self.clock.return_value += 1
        e._aircraft_once()
        e._aircraft_once()
        self.assertEqual(self.state.aircraft_source, "1090")
        self.assertEqual(self.state.aircraft_dwell_until, self.clock.return_value + 10)

    def test_scan_enabled_during_glider_read_skips_unusable_source(self):
        e = self.engine
        e._apply("aircraft_source", ("glider",))
        e.post("aircraft_source", "all", 30)
        e._aircraft_once()
        e._aircraft_once()
        self.assertEqual(self.state.aircraft_source, "p3i")
        self.assertEqual(self.state.aircraft_dwell_until, 130)

    def test_no_helpers_or_no_glider_fix_waits_without_tuning(self):
        e = self.engine
        self.available.clear()
        e._apply("aircraft_source", ("all", 10))
        with patch.object(e, "_drain_cmds") as drain:
            e._aircraft_once()
            self.assertIn("Waiting", self.state.aircraft_status)
            self.available.add(sources.SOURCES["glider"])
            e._aircraft_once()
            self.assertIn("GPS", self.state.aircraft_status)
            self.assertEqual(drain.call_count, 2)
        self.radio.set_freq.assert_not_called()
        self.state.aircraft_receiver = (50.0, 20.0)
        e._aircraft_once()
        self.assertEqual(self.state.aircraft_source, "glider")

    def test_decoder_failures_skip_then_stop_until_retry(self):
        e, s = self.engine, self.state
        self.available.intersection_update(sources.SOURCES[k] for k in ("1090", "vdl2"))
        self.adsb.start.side_effect = HogError("readsb exited")
        e._apply("aircraft_source", ("all", 10))
        e._aircraft_once()
        e._aircraft_once()
        self.assertEqual(s.aircraft_source, "vdl2")
        self.clock.return_value += 10
        e._aircraft_once()
        self.adsb.start.assert_called_once()
        e._aircraft_decoder.feed.side_effect = HogError("dumpvdl2 exited")
        e._aircraft_once()
        self.assertTrue(s.connected)
        self.assertTrue(s.aircraft_error)
        self.assertIsNone(s.aircraft_snapshot)
        self.radio.stop_stream.assert_called_once()
        self.adsb.start.side_effect = None
        e._apply("mode", ("ADSB",))
        e._aircraft_once()
        self.assertFalse(s.aircraft_error)
        self.clock.return_value += 10
        e._aircraft_once()
        self.assertEqual(self.adsb.start.call_count, 2)
        self.assertEqual(s.aircraft_source, "1090")

    def test_failed_stop_defers_retune_to_resync(self):
        e = self.engine
        e._apply("aircraft_source", ("all", 10))
        e._aircraft_once()
        self.radio.stop_stream.side_effect = HogError("lost stream")
        self.clock.return_value += 10
        e._aircraft_once()
        self.assertTrue(e._needs_sync)
        self.radio.set_freq.assert_called_once_with(1090)
        self.traffic.assert_not_called()


if __name__ == "__main__":
    unittest.main()
