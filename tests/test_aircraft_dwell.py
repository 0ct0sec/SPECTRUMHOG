# SPDX-License-Identifier: GPL-3.0-or-later
"""Single-tuner aircraft source rotation at I/Q block boundaries."""
import threading
import unittest
from unittest.mock import Mock, call, patch

from hog import aircraft, aircraft_sources as sources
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
