# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft stream ownership, fixed tuning and decoder failure isolation."""
from dataclasses import replace
import threading
import unittest
from unittest.mock import Mock, patch

from hog import aircraft
from hog.engine import Engine, State, configure_start
from hog.proto import Capture, HogError, HogProtocolError, HogTimeout
from hog.radios import AIOV2_PROFILE


class AircraftEngineTests(unittest.TestCase):
    def engine(self, mode="ADSB", **overrides):
        settings = dict(profile=AIOV2_PROFILE, mode=mode, band="fm", centre_mhz=1090,
                        connected=True, rate=2)
        settings.update(overrides)
        e = Engine(lambda: None, State(**settings), threading.Lock())
        e.radio = Mock(bytes_in=0)
        e.radio.read_stream.return_value = Capture(
            aircraft.BLOCK_SAMPLES, aircraft.SAMPLE_RATE, 1090,
            b"\x00\x00" * aircraft.BLOCK_SAMPLES)
        factory = patch("hog.engine.aircraft.Decoder")
        self.decoder_class = factory.start()
        self.decoder = self.decoder_class.return_value
        self.decoder.snapshot.return_value = aircraft.Snapshot()
        self.addCleanup(factory.stop)
        self.addCleanup(e._stop_streams)
        return e

    def test_fixed_tuning_contiguous_stream_and_original_rate_preserved(self):
        e = self.engine()
        e._aircraft_once()
        e._aircraft_once()
        e.radio.set_freq.assert_called_once_with(1090)
        e.radio.sync.assert_called_once()
        e.radio.stop_stream.assert_not_called()
        self.assertEqual(e.radio.read_stream.call_args.args, (aircraft.BLOCK_SAMPLES, 0))
        self.assertEqual(self.decoder.feed.call_count, 2)
        self.assertEqual(e.state.rate, 2)
        self.assertEqual(e.state.aircraft_snapshot, self.decoder.snapshot.return_value)

    @patch("hog.engine.aircraft_sources.TrafficDecoder")
    def test_source_change_discards_in_flight_iq_and_restores_after_listening(self, factory):
        engine = self.engine()
        factory.return_value.snapshot.return_value = aircraft.Snapshot(source="vdl2")
        engine._aircraft_once()
        engine.post("aircraft_source", "vdl2")
        engine._aircraft_once()
        self.assertEqual(self.decoder.feed.call_count, 1)
        self.decoder.close.assert_called_once()
        self.assertIsNone(engine.state.aircraft_snapshot)
        engine.radio.read_stream.return_value = Capture(
            aircraft.BLOCK_SAMPLES, 1050000, 136.8, bytes(2 * aircraft.BLOCK_SAMPLES))
        engine._aircraft_once()
        self.assertEqual(factory.call_args.args, ("vdl2",))
        self.assertEqual(engine.radio.read_stream.call_args.args, (aircraft.BLOCK_SAMPLES, 1050000))
        engine._apply("aircraft_listen", (True,))
        engine._apply("aircraft_listen", (False,))
        engine._aircraft_once()
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(engine.radio.set_freq.call_args.args, (136.8,))
        self.assertEqual(engine.state.rate, 2)

    @patch("hog.engine.aircraft_sources.TrafficDecoder")
    def test_glider_follows_fresh_gps_or_manual_reference_and_uses_its_own_rate(self, factory):
        engine = self.engine()
        factory.return_value.snapshot.return_value = aircraft.Snapshot(source="glider")
        engine._apply("aircraft_source", ("glider",))
        iq = bytes(2 * aircraft.BLOCK_SAMPLES)
        engine.radio.read_stream.return_value = Capture(aircraft.BLOCK_SAMPLES, 1000000, 868.3, iq)
        engine.gps_status = Mock(return_value=None)
        engine._aircraft_once()
        self.assertIn("needs GPS", engine.state.aircraft_status)
        decoder = factory.return_value
        decoder.feed.assert_called_with(iq, receiver=None)
        engine.gps_status.return_value = Mock(receiver=(50.1, 20.2))
        engine._aircraft_once()
        decoder.feed.assert_called_with(iq, receiver=(50.1, 20.2))
        engine.state.aircraft_receiver = (50.0, 20.0)
        engine._aircraft_once()
        decoder.feed.assert_called_with(iq, receiver=(50.0, 20.0))
        engine._capture = Mock()
        engine._apply("capture", (16384,))
        engine._capture.assert_called_once_with(16384, 868.3, 1000000)

    def test_first_gps_lock_references_1090_without_resetting_tuner_or_dwell(self):
        e = self.engine(aircraft_dwell_s=10)
        e.gps_status = Mock(return_value=None)
        self.decoder.receiver = None
        self.decoder.snapshot.return_value = aircraft.Snapshot(
            (dict(hex="ABC123", seen=0),), 1, 100, 100, 1000)
        with patch("time.monotonic", return_value=100) as clock:
            e._aircraft_once()
            self.assertIsNone(self.decoder_class.call_args.kwargs["receiver"])
            clock.return_value = 103
            fix = (50.23, 20.45)
            e.gps_status.return_value = Mock(receiver=fix)
            fresh = self.decoder_class.return_value = Mock(receiver=fix)
            fresh.snapshot.return_value = aircraft.Snapshot()
            e._aircraft_once()
            self.assertEqual(self.decoder_class.call_args.kwargs["receiver"], fix)
            e._aircraft_once()
        self.decoder.close.assert_called_once()
        self.assertEqual(self.decoder_class.call_count, 2)
        e.radio.set_freq.assert_called_once_with(1090)
        self.assertEqual(e.state.aircraft_dwell_until, 110)
        self.assertEqual(e.state.aircraft_retained.aircraft[0]["hex"], "ABC123")

    def test_slow_receiver_preparation_does_not_expire_new_telemetry(self):
        e = self.engine()
        now, started_at = 100.0, None

        def prepare_receiver(*unused):
            nonlocal now
            now += aircraft.SOURCE_TTL / 2 + 0.5

        def start_decoder():
            nonlocal started_at
            started_at = now

        def decoder_snapshot():
            # File-input telemetry starts at the decoder's process epoch;
            # tuning latency after that epoch permanently ages its samples.
            if now - started_at > aircraft.SOURCE_TTL:
                raise HogError("Aircraft telemetry stopped updating")
            return aircraft.Snapshot(messages=1, updated_at=started_at,
                                     received_at=now, source_time=started_at,
                                     decoder_started_at=started_at)

        e.radio.set_freq.side_effect = prepare_receiver
        e.radio.sync.side_effect = prepare_receiver
        self.decoder.start.side_effect = start_decoder
        self.decoder.snapshot.side_effect = decoder_snapshot

        e._aircraft_once()

        self.assertEqual(e.state.aircraft_error, "")
        self.assertIsNotNone(e.state.aircraft_snapshot)
        self.assertEqual(e.state.aircraft_snapshot.messages, 1)
        self.assertAlmostEqual(now - e.state.aircraft_snapshot.updated_at, 0)

    def test_receiver_preparation_failure_does_not_become_decoder_failure(self):
        for operation in ("set_freq", "sync"):
            with self.subTest(operation=operation):
                e = self.engine()
                getattr(e.radio, operation).side_effect = OSError("USB disconnected")
                with self.assertRaisesRegex(OSError, "USB disconnected"):
                    e._aircraft_once()
                self.decoder.start.assert_not_called()
                self.assertEqual(e.state.aircraft_error, "")

    def test_start_and_mode_entry_pin_frequency_and_c5_rejects(self):
        e = self.engine("LIVE", centre_mhz=145.5)
        e._apply("mode", ("ADSB",))
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("ADSB", 1090))
        configure_start(e.state, "fm", "ADSB")
        self.assertEqual(e.state.centre_mhz, 1090)
        c5 = Engine(lambda: None, State(), threading.Lock())
        c5._apply("mode", ("ADSB",))
        self.assertEqual(c5.state.mode, "PANO")
        self.assertIn("does not support", c5.state.error)

    def test_tuning_and_rate_controls_cannot_move_aircraft_receiver(self):
        e = self.engine()
        for key in ("LEFT", "RIGHT", "PGUP", "PGDN", "HOME", "END", "r", "n", "t"):
            e._apply("control", (key,))
        e._apply("tune", (1089,))
        self.assertEqual((e.state.mode, e.state.centre_mhz, e.state.rate), ("ADSB", 1090, 2))
        self.assertIn("1090", e.state.error)
        e._apply("mode", ("LIVE",))
        e._apply("tune", (145.5,))
        self.assertEqual(e.state.centre_mhz, 145.5)

    def test_missing_decoder_stays_connected_and_retries_only_on_request(self):
        e = self.engine()
        self.decoder.start.side_effect = HogError("readsb is not installed")
        e._aircraft_once()
        e._aircraft_once()
        self.assertTrue(e.state.connected)
        self.assertIn("readsb is not installed", e.state.aircraft_status)
        self.assertEqual(e.state.aircraft_error, "readsb is not installed")
        self.decoder.start.assert_called_once()
        e.radio.read_stream.assert_not_called()
        self.decoder.start.side_effect = None
        e._apply("mode", ("ADSB",))
        e._aircraft_once()
        self.assertEqual(self.decoder.start.call_count, 2)
        self.assertEqual(e.state.error, "")
        self.assertEqual(e.state.aircraft_error, "")

    def test_decoder_pipe_failure_stops_stream_without_usb_reconnect(self):
        e = self.engine()
        self.decoder.feed.side_effect = HogError("readsb exited")
        e._aircraft_once()
        e._aircraft_once()
        self.assertTrue(e.state.connected)
        self.assertEqual(self.decoder.start.call_count, 1)
        e.radio.stop_stream.assert_called_once()
        self.decoder.close.assert_called_once()

    def test_decoder_retry_preserves_a_later_capture_error(self):
        e = self.engine()
        self.decoder.start.side_effect = HogError("readsb is not installed")
        e._aircraft_once()
        error = "cannot save capture: disk full"
        e.state.error = error

        e._apply("mode", ("ADSB",))
        self.assertEqual(e.state.aircraft_error, "")
        self.assertEqual(e.state.error, error)
        self.decoder.start.side_effect = None
        e._aircraft_once()
        self.assertEqual(e.state.error, error)
        self.decoder.feed.assert_called_once()

    def test_pause_gain_capture_and_mode_changes_close_decoder_before_gap(self):
        for command, args in (("paused", (True,)), ("gain", (4,)),
                              ("capture", (16384,)), ("mode", ("LIVE",))):
            with self.subTest(command=command):
                e = self.engine()
                e._aircraft_once()
                with patch.object(e, "_capture") as capture:
                    e._apply(command, args)
                self.decoder.close.assert_called_once()
                e.radio.stop_stream.assert_called_once()
                if command == "capture":
                    capture.assert_called_once_with(16384, 1090, 0)
                self.assertIsNone(e._aircraft_decoder)

    def test_queued_pause_or_mode_change_discards_unprocessed_iq(self):
        for command, args in (("paused", (True,)), ("mode", ("LIVE",))):
            with self.subTest(command=command):
                e = self.engine()
                cap = e.radio.read_stream.return_value

                def change_mode(*unused):
                    e.post(command, *args)
                    return cap

                e.radio.read_stream.side_effect = change_mode
                e._aircraft_once()
                self.decoder.feed.assert_not_called()
                self.assertIsNone(e._aircraft_decoder)

    def test_unchanged_receiver_settings_preserve_aircraft_decoder(self):
        for gain, command, args in ((None, "gain", (None,)),
                                    (0, "control", ("g",)),
                                    (127, "control", ("G",)),
                                    (None, "bandwidth", (0,)),
                                    (None, "paused", (False,))):
            with self.subTest(command=command, args=args, gain=gain):
                e = self.engine(gain=gain)
                e._aircraft_once()
                e._apply(command, args)
                e._aircraft_once()
                self.decoder.start.assert_called_once()
                self.decoder.close.assert_not_called()
                e.radio.stop_stream.assert_not_called()
                e.radio.gain_hardware.assert_not_called()
                e.radio.gain_manual.assert_not_called()
                e.radio.bandwidth.assert_not_called()
                self.assertEqual(self.decoder.feed.call_count, 2)

    def test_queued_resume_while_receiving_preserves_current_block(self):
        e = self.engine()
        cap = e.radio.read_stream.return_value

        def repeated_resume(*unused):
            e.post("paused", False)
            return cap

        e.radio.read_stream.side_effect = repeated_resume
        e._aircraft_once()
        self.decoder.feed.assert_called_once_with(cap.iq)
        self.decoder.close.assert_not_called()
        e.radio.stop_stream.assert_not_called()

    def test_panorama_exit_restores_saved_band_cursor(self):
        e = self.engine()
        e.state.band_mhz["fm"] = 99.4
        e._apply("band", ("fm",))
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("PANO", 99.4))

    def test_unexpected_iq_settings_never_reach_decoder(self):
        e = self.engine()
        valid = e.radio.read_stream.return_value
        for changes in (
                dict(rate_hz=1024000), dict(mhz=1089), dict(mhz=float("nan")),
                dict(mhz=float("inf")), dict(n=0), dict(n=aircraft.BLOCK_SAMPLES - 1),
                dict(iq=b"\0\0"), dict(iq=valid.iq[:-1]), dict(iq=valid.iq + b"\0\0"),
                dict(iq=bytearray(valid.iq))):
            with self.subTest(changes=list(changes)):
                e.radio.read_stream.return_value = replace(valid, **changes)
                with self.assertRaisesRegex(HogError, "Aircraft stream returned unexpected"):
                    e._aircraft_once()
                self.decoder.feed.assert_not_called()

    def test_short_iq_block_closes_decoder_before_restarting_reception(self):
        e = self.engine()
        e._aircraft_once()
        previous_decoder = self.decoder
        previous_decoder.feed.reset_mock()
        valid = e.radio.read_stream.return_value
        e.radio.read_stream.return_value = replace(valid, iq=valid.iq[:-2])
        e._wait = Mock(side_effect=lambda _: setattr(e, "stop_flag", True))

        self.assertFalse(e._serve())

        self.assertTrue(e.state.connected)
        self.assertIn("Aircraft stream returned unexpected", e.state.error)
        previous_decoder.feed.assert_not_called()
        previous_decoder.close.assert_called_once()
        e.radio.stop_stream.assert_called_once()
        self.assertIsNone(e._aircraft_decoder)

        fresh_decoder = Mock()
        fresh_decoder.snapshot.return_value = aircraft.Snapshot()
        self.decoder_class.return_value = fresh_decoder
        e.radio.read_stream.return_value = valid
        e.stop_flag = False
        e._aircraft_once()

        fresh_decoder.start.assert_called_once()
        fresh_decoder.feed.assert_called_once_with(valid.iq)
        self.assertIs(e._aircraft_decoder, fresh_decoder)
        self.assertEqual(e.state.error, "")

    def test_successful_reception_preserves_new_control_errors(self):
        e = self.engine(error="old stream error")
        cap = e.radio.read_stream.return_value

        def invalid_tune(*unused):
            e.post("tune", 1089)
            return cap

        e.radio.read_stream.side_effect = invalid_tune
        e._aircraft_once()
        self.assertIn("1090", e.state.error)
        error = e.state.error
        e.radio.read_stream.side_effect = None
        e._aircraft_once()
        self.assertEqual(e.state.error, error)

    def test_restarts_preserve_unrelated_errors(self):
        for error in ("cannot save capture: disk full", "frequency is outside the receiver"):
            with self.subTest(error=error):
                e = self.engine(error=error)
                e._aircraft_once()
                e._apply("gain", (4,))
                e._aircraft_once()
                self.assertEqual(e.state.error, error)
                self.assertEqual(self.decoder.feed.call_count, 2)

    def test_valid_block_clears_recovered_acquisition_failures(self):
        for failure in (HogTimeout("stream read"), HogProtocolError("bad stream reply"),
                        HogError("capture refused")):
            with self.subTest(failure=failure):
                e = self.engine()
                cap = e.radio.read_stream.return_value
                e.radio.read_stream.side_effect = [failure, cap]
                errors = []

                def after_block():
                    errors.append(e.state.error)
                    e.post("quit")

                with patch.object(e, "_bytes_rate", side_effect=after_block), \
                        patch.object(e, "_wait", return_value=True):
                    self.assertFalse(e._serve())

                self.assertEqual(errors, [""])
                self.assertEqual(e._aircraft_acquisition_error, "")
                self.decoder.feed.assert_called_once_with(cap.iq)

    def test_new_control_error_survives_acquisition_recovery(self):
        e = self.engine()
        cap = e.radio.read_stream.return_value
        attempts = 0

        def read(*args):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise HogTimeout("stream read")
            e.post("tune", 1089)
            return cap

        e.radio.read_stream.side_effect = read
        with patch.object(e, "_bytes_rate", side_effect=lambda: e.post("quit")), \
                patch.object(e, "_wait", return_value=True):
            self.assertFalse(e._serve())
        self.assertIn("1090", e.state.error)
        self.assertEqual(e._aircraft_acquisition_error, "")

    def test_deferred_save_failure_survives_successful_reception(self):
        e = self.engine()
        error = "cannot save capture: disk full"
        with patch.object(e, "_apply_deferred", side_effect=[HogError(error), None]), \
                patch.object(e, "_bytes_rate", side_effect=lambda: e.post("quit")), \
                patch.object(e, "_wait", return_value=True):
            self.assertFalse(e._serve())
        self.assertEqual(e.state.error, error)
        self.decoder.feed.assert_called_once()


if __name__ == "__main__":
    unittest.main()
