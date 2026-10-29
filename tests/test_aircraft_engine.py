# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft stream ownership, fixed tuning and decoder failure isolation."""
import threading
import unittest
from unittest.mock import Mock, patch

from hog import aircraft
from hog.engine import Engine, State, configure_start
from hog.proto import Capture, HogError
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
                                    (None, "bandwidth", (0,))):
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

    def test_panorama_exit_restores_saved_band_cursor(self):
        e = self.engine()
        e.state.band_mhz["fm"] = 99.4
        e._apply("band", ("fm",))
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("PANO", 99.4))

    def test_unexpected_iq_settings_never_reach_decoder(self):
        e = self.engine()
        e.radio.read_stream.return_value.rate_hz = 1024000
        with self.assertRaises(HogError):
            e._aircraft_once()
        self.decoder.feed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
