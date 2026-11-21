# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Engine command handling, the protocol client's recovery paths, and tuning keys."""
import os
import contextlib
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from hog.app import App
from hog.engine import Engine, State, band_default_mhz, configure_start, continuous_params, rx_clamp, rx_window
from hog.proto import C5Radio, Capture, DeviceInfo, HogCancelled, HogError, HogProtocolError, HogTimeout, clean_text


class FakeRadio:
    def __init__(self):
        self.calls = []

    def gain_manual(self, index):
        self.calls.append(("gain", index))

    def gain_hardware(self):
        self.calls.append(("gain", None))

    def bandwidth(self, mhz):
        self.calls.append(("bw", mhz))


def engine_with(radio):
    eng = Engine(lambda: None, State(connected=radio is not None), threading.Lock())
    eng.radio = radio
    return eng


class DeferredCommandTests(unittest.TestCase):
    def test_gain_controls_obey_advertised_maximum_and_reject_direct_invalid_values(self):
        eng = engine_with(FakeRadio())
        eng.state.gain_range = (0, 84, 1)
        eng.state.gain = 84
        eng.post("control", "G")
        eng._drain_cmds()
        self.assertEqual(eng.state.gain, 84)
        self.assertEqual(eng.radio.calls, [("gain", 84)])
        eng.radio.calls.clear()
        for invalid in (86, -1, 3.5, True):
            eng._apply("gain", (invalid,))
        self.assertEqual(eng.state.gain, 84)
        self.assertEqual(eng.radio.calls, [])
        self.assertIn("0 to 84", eng.state.error)

    def test_non_unit_gain_steps_remain_reachable(self):
        eng = engine_with(FakeRadio())
        eng.state.gain_range = (1, 10, 3)
        eng.state.gain = 4
        eng._apply("control", ("G",))
        self.assertEqual(eng.state.gain, 7)
        eng._apply("control", ("g",))
        self.assertEqual(eng.state.gain, 4)

    def test_connect_updates_gain_range_before_restoring_and_resets_byte_rate_baseline(self):
        for maximum in (84, 127):
            with self.subTest(maximum=maximum):
                radio = FakeRadio()
                radio.open = Mock(return_value=DeviceInfo(limits={"gain": [0, maximum, 1]}))
                radio.temperature = Mock(return_value=42)
                radio.bytes_in = 100
                eng = Engine(lambda: radio, State(gain=100), threading.Lock())
                eng._bytes_mark = (0, 99999)
                eng._connect()
                self.assertEqual(eng.state.gain_range, (0, maximum, 1))
                self.assertEqual(eng.state.gain, min(100, maximum))
                self.assertEqual(radio.calls, [("gain", min(100, maximum)), ("bw", 0)])
                self.assertEqual(eng._bytes_mark[1], 100)

    def test_receiver_commands_wait_for_the_stream_to_end(self):
        eng = engine_with(FakeRadio())
        eng._streaming = True
        # True: the stream loop must break so the command can go out.
        self.assertTrue(eng._apply("gain", (40,)))
        self.assertTrue(eng._apply("bandwidth", (16,)))
        self.assertEqual(eng.radio.calls, [])
        self.assertEqual(eng.state.gain, 40)
        self.assertEqual(eng.state.bandwidth, 16)
        eng._streaming = False
        eng._apply_deferred()
        self.assertEqual(eng.radio.calls, [("gain", 40), ("bw", 16)])
        eng._apply_deferred()
        self.assertEqual(len(eng.radio.calls), 2)

    def test_between_streams_the_command_goes_straight_out(self):
        eng = engine_with(FakeRadio())
        self.assertFalse(eng._apply("gain", (None,)))
        self.assertEqual(eng.radio.calls, [("gain", None)])

    def test_capture_is_queued_during_a_stream_and_refused_without_a_radio(self):
        eng = engine_with(FakeRadio())
        eng._streaming = True
        self.assertTrue(eng._apply("capture", (512,)))
        self.assertEqual(list(eng._capture_pending), [(512, 2437, 0)])
        eng = engine_with(None)
        self.assertFalse(eng._apply("capture", (512,)))

    def test_deferred_captures_preserve_each_requests_settings_and_order(self):
        eng = engine_with(FakeRadio())
        eng._capture = Mock()
        eng._streaming = True
        eng.post("capture", 512)
        eng.post("centre", 5180)
        eng.post("rate", 4)
        eng.post("capture", 1024)
        eng.post("capture", 2048, 2420, 2)
        eng.post("rate", 5)
        eng._drain_cmds()
        eng._capture.assert_not_called()
        eng._streaming = False
        eng._apply_deferred()
        self.assertEqual([call.args for call in eng._capture.call_args_list],
                         [(512, 2437, 0), (1024, 5180, 4), (2048, 2420, 2)])
        eng._apply_deferred()
        self.assertEqual(eng._capture.call_count, 3)

    def test_quit_does_not_execute_queued_captures(self):
        eng = engine_with(FakeRadio())
        eng._capture = Mock()
        eng._streaming = True
        eng._apply("capture", (512,))
        eng.post("quit")
        eng._streaming = False
        eng._apply_deferred()
        eng._capture.assert_not_called()

    def test_failed_deferred_capture_does_not_discard_later_requests(self):
        eng = engine_with(FakeRadio())
        eng._capture = Mock(side_effect=[HogError("refused"), None])
        eng._streaming = True
        eng._apply("capture", (512, 2412, 0))
        eng._apply("capture", (1024, 5180, 1))
        eng._streaming = False
        with self.assertRaisesRegex(HogError, "refused"):
            eng._apply_deferred()
        eng._apply_deferred()
        self.assertEqual([call.args for call in eng._capture.call_args_list],
                         [(512, 2412, 0), (1024, 5180, 1)])

    def test_continuous_engine_parameters(self):
        self.assertEqual(continuous_params(0, 1024), (3, 256, 16))
        self.assertEqual(continuous_params(5, 256), (5, 256, 16))

    def test_buffered_receiver_controls_still_wait_for_the_stream(self):
        eng = engine_with(FakeRadio())
        eng._streaming = True
        for key in ("g", "g", "b", "b"):
            eng.post("control", key)
        self.assertTrue(eng._drain_cmds())
        self.assertEqual((eng.state.gain, eng.state.bandwidth), (56, 16))
        self.assertEqual(eng.radio.calls, [])
        eng._streaming = False
        eng._apply_deferred()
        self.assertEqual(eng.radio.calls, [("gain", 56), ("bw", 16)])


class BandCursorTests(unittest.TestCase):
    def test_each_band_keeps_its_cursor_and_a_repeat_does_not_blank(self):
        eng = engine_with(FakeRadio())
        eng.state.mode = "PANO"
        eng.state.band = "2.4"
        eng.state.centre_mhz = 2412
        eng.state.pano = "kept"
        self.assertEqual(band_default_mhz("5"), 5530)
        self.assertEqual(band_default_mhz("5lo"), 5250)
        self.assertEqual(band_default_mhz("5hi"), 5690)
        self.assertTrue(eng._apply("band", ("5",)))
        self.assertEqual(eng.state.band, "5")
        self.assertEqual(eng.state.centre_mhz, 5530)
        self.assertEqual(eng.state.band_mhz["2.4"], 2412)
        self.assertEqual((eng.state.pano_f0, eng.state.pano_f1), (5150, 5910))
        self.assertIsNone(eng.state.pano)
        eng.state.centre_mhz = 5745
        self.assertTrue(eng._apply("band", ("2.4",)))
        self.assertEqual(eng.state.centre_mhz, 2412)
        self.assertEqual(eng.state.band_mhz["5"], 5745)
        self.assertTrue(eng._apply("band", ("5",)))
        self.assertEqual(eng.state.centre_mhz, 5745)
        eng.state.pano = "kept"
        self.assertFalse(eng._apply("band", ("5",)))
        self.assertEqual(eng.state.pano, "kept")
        # Already inside the destination: do not pull it back to the memory.
        eng.state.band = "2.4"
        eng.state.centre_mhz = 5180
        self.assertTrue(eng._apply("band", ("5",)))
        self.assertEqual(eng.state.centre_mhz, 5180)

    def test_an_in_band_tune_is_what_coming_back_restores(self):
        eng = engine_with(FakeRadio())
        eng.state.band = "2.4"
        eng._apply("centre", (2412,))
        eng._apply("centre", (2600,))
        self.assertEqual(eng.state.band_mhz["2.4"], 2412)
        eng._apply("band", ("5",))
        eng._apply("band", ("2.4",))
        self.assertEqual(eng.state.centre_mhz, 2412)

    def test_repeating_the_current_mode_does_not_reset_the_waterfall(self):
        eng = engine_with(None)
        eng.state.mode = "LIVE"
        eng.state.wf_acc = "row"
        self.assertFalse(eng._apply("mode", ("LIVE",)))
        self.assertEqual(eng.state.wf_acc, "row")
        self.assertTrue(eng._apply("mode", ("PANO",)))
        self.assertIsNone(eng.state.wf_acc)

    def test_start_flags_put_the_cursor_in_the_band(self):
        state = State()
        configure_start(state, "5", "PANO")
        self.assertEqual(state.band, "5")
        self.assertEqual(state.centre_mhz, 5530)
        self.assertEqual((state.pano_f0, state.pano_f1), (5150.0, 5910.0))
        state.centre_mhz = 5200
        configure_start(state, "5lo", "LIVE")
        self.assertEqual(state.mode, "LIVE")
        self.assertEqual(state.centre_mhz, 5200)
        self.assertEqual((state.pano_f0, state.pano_f1), (5150.0, 5350.0))

    def test_tune_resolves_after_the_queued_band_or_mode(self):
        eng = engine_with(None)
        eng.post("band", "5")
        eng.post("tune", 2412)
        eng._drain_cmds()
        self.assertEqual((eng.state.mode, eng.state.band, eng.state.centre_mhz), ("PANO", "2.4", 2412))
        eng.post("mode", "BLE")
        eng.post("tune", 5180)
        eng._drain_cmds()
        self.assertEqual((eng.state.mode, eng.state.centre_mhz), ("LIVE", 5180))


class RecoveryBoundaryTests(unittest.TestCase):
    def test_failed_immediate_command_blocks_later_serial_commands_until_sync(self):
        for command, args in (("gain", (44,)), ("bandwidth", (16,)), ("capture", (512,))):
            for failure in (HogTimeout("missing reply"), OSError("port gone")):
                with self.subTest(command=command, failure=type(failure).__name__):
                    eng = engine_with(FakeRadio())
                    action = {"gain": "gain_manual", "bandwidth": "bandwidth"}.get(command)
                    if action:
                        setattr(eng.radio, action, Mock(side_effect=failure))
                    else:
                        eng._capture = Mock(side_effect=failure)
                    eng._apply(command, args)
                    self.assertTrue(eng._needs_sync)
                    eng._apply("gain", (62,))
                    eng._apply("bandwidth", (24,))
                    self.assertEqual(eng.radio.calls, [])
                    self.assertTrue(eng._rx_dirty)
                    self.assertEqual((eng.state.gain, eng.state.bandwidth), (62, 24))

    def test_failed_deferred_settings_are_restored_after_resync(self):
        eng = engine_with(FakeRadio())
        eng.state.mode = "LIVE"
        eng.state.gain, eng.state.bandwidth = 44, 16
        eng._rx_dirty = True
        attempts = 0

        def gain(value):
            nonlocal attempts
            attempts += 1
            eng.radio.calls.append(("gain", value))
            if attempts == 1:
                raise HogTimeout("missing gain reply")

        eng.radio.gain_manual = gain
        eng.radio.sync = lambda: eng.radio.calls.append(("sync",))

        def live():
            eng.radio.calls.append(("live",))
            eng.stop_flag = True

        eng._live_once = live
        self.assertFalse(eng._serve())
        self.assertEqual(eng.radio.calls, [("gain", 44), ("sync",), ("gain", 44), ("bw", 16), ("live",)])
        self.assertFalse(eng._rx_dirty)

    def test_periodic_temperature_timeout_resynchronizes_before_acquisition(self):
        eng = engine_with(FakeRadio())
        clock = [0.0]
        eng.state.mode = "LIVE"

        def live():
            eng.radio.calls.append(("live",))
            if eng.radio.calls.count(("live",)) > 1:
                raise AssertionError("acquisition resumed before resync")
            clock[0] = 11.0

        def temperature():
            eng.radio.calls.append(("temperature",))
            raise HogTimeout("missing temperature reply")

        def sync():
            eng.radio.calls.append(("sync",))
            eng.stop_flag = True

        eng._live_once = live
        eng.radio.temperature = temperature
        eng.radio.sync = sync
        with patch("hog.engine.time.monotonic", side_effect=lambda: clock[0]):
            self.assertFalse(eng._serve())
        self.assertEqual(eng.radio.calls, [("live",), ("temperature",), ("sync",)])

    def test_connect_temperature_timeout_does_not_write_settings_into_late_reply(self):
        radio = FakeRadio()
        radio.open = Mock(return_value=DeviceInfo())
        radio.temperature = Mock(side_effect=HogTimeout("missing temperature reply"))
        eng = Engine(lambda: radio, State(), threading.Lock())
        with self.assertRaises(HogTimeout):
            eng._connect()
        self.assertEqual(radio.calls, [])
        self.assertFalse(eng.state.connected)


class EngineShutdownTests(unittest.TestCase):
    def quiet_serial(self, started, release):
        pending = bytearray()
        port = Mock(in_waiting=0)

        def write(data):
            if data.startswith((b"SURVEY ", b"SYNC ")):
                started.set()
            else:
                pending.extend(b"OK\n")
            return len(data)

        def read(size):
            if pending:
                data = bytes(pending[:size])
                del pending[:size]
                return data
            if release.wait(0.05):
                raise OSError("test transport closed")
            return b""

        port.write.side_effect = write
        port.read.side_effect = read
        return port

    def test_quit_cancels_a_quiet_survey_and_releases_the_port(self):
        started, release = threading.Event(), threading.Event()
        port = self.quiet_serial(started, release)
        radio = C5Radio(port="fake")
        radio._ser = port
        radio.info = DeviceInfo(caps={"HOG"})
        radio.open = Mock(return_value=radio.info)
        radio.sync = Mock()
        eng = Engine(lambda: radio, State(mode="WIFI"), threading.Lock())
        try:
            eng.start()
            self.assertTrue(started.wait(1.0), "survey never started")
            eng.post("quit")
            eng.join(timeout=1.0)
            self.assertFalse(eng.is_alive(), "quit left the survey worker running")
            port.close.assert_called_once()
            radio.sync.assert_not_called()
            self.assertEqual(eng.state.error, "")
            self.assertFalse(eng.state.connected)
            self.assertEqual([call.args[0] for call in port.write.call_args_list],
                             [b"GAIN HARDWARE\n", b"BANDWIDTH 0\n", b"SURVEY 120 0\n"])
        finally:
            eng.stop_flag = True
            release.set()
            eng.join(timeout=1.0)

    def test_quit_during_initial_sync_does_not_reset_or_retry(self):
        started, release = threading.Event(), threading.Event()
        port = self.quiet_serial(started, release)
        radio = C5Radio(port="fake")
        radio.reset = Mock()
        factory = Mock(return_value=radio)
        eng = Engine(factory, State(), threading.Lock())
        try:
            with patch("hog.proto.serial.Serial", return_value=port):
                eng.start()
                self.assertTrue(started.wait(1.0), "initial sync never started")
                eng.post("quit")
                eng.join(timeout=1.0)
                self.assertFalse(eng.is_alive(), "quit left the opening worker running")
            radio.reset.assert_not_called()
            factory.assert_called_once()
            port.close.assert_called_once()
            self.assertEqual(eng.state.error, "")
        finally:
            eng.stop_flag = True
            release.set()
            eng.join(timeout=1.0)

    def test_quit_does_not_apply_earlier_queued_receiver_commands(self):
        eng = engine_with(FakeRadio())
        eng.post("gain", 60)
        eng.post("quit")
        eng._drain_cmds()
        self.assertTrue(eng.stop_flag)
        self.assertEqual(eng.radio.calls, [])

    def test_quit_stops_active_streams_without_waiting_for_their_end_reply(self):
        for kind in ("CSPEC", "GFSK"):
            for stop_fails in (False, True):
                with self.subTest(kind=kind, stop_fails=stop_fails):
                    started, release = threading.Event(), threading.Event()
                    pending = bytearray()
                    streaming = [False]
                    port = Mock(in_waiting=0, write_timeout=2.0)

                    def write(data):
                        if data.startswith((b"CSPEC ", b"GFSK ")):
                            header = {"CSPEC": b"OK CSPEC 10000000 256 16 1 4096 1\n",
                                      "GFSK": b"OK GFSK 8000000 2 4000000 4 0\n"}[kind]
                            pending.extend(header)
                            streaming[0] = True
                        elif data == b"STOP\n":
                            self.assertEqual(port.write_timeout, 0.1)
                            if stop_fails:
                                raise OSError("port removed")
                        else:
                            pending.extend(b"OK\n")
                        return len(data)

                    def read(size):
                        if pending:
                            data = bytes(pending[:size])
                            del pending[:size]
                            return data
                        if streaming[0]:
                            started.set()
                        if release.wait(0.05):
                            raise OSError("test transport closed")
                        return b""

                    port.write.side_effect = write
                    port.read.side_effect = read
                    radio = C5Radio(port="fake")
                    radio._ser = port
                    radio.open = Mock(return_value=radio.info)
                    radio.sync = Mock()
                    state = State(mode="LIVE" if kind == "CSPEC" else "BLE", continuous=True)
                    eng = Engine(lambda: radio, state, threading.Lock())
                    try:
                        eng.start()
                        self.assertTrue(started.wait(1.0), "stream never started")
                        flushes = port.flush.call_count
                        eng.post("quit")
                        eng.join(timeout=1.0)
                        self.assertFalse(eng.is_alive())
                        self.assertEqual(port.write.call_args.args, (b"STOP\n",))
                        self.assertEqual(port.flush.call_count, flushes)
                        self.assertEqual(port.write_timeout, 2.0)
                        port.close.assert_called_once()
                        radio.sync.assert_not_called()
                        self.assertFalse(eng.state.connected)
                        self.assertEqual(eng.state.error, "")
                    finally:
                        eng.stop_flag = True
                        release.set()
                        eng.join(timeout=1.0)


class CaptureFileTests(unittest.TestCase):
    def engine(self):
        eng = engine_with(FakeRadio())
        eng.radio.set_freq = Mock()
        eng.radio.capture = Mock(side_effect=[Capture(1, 8000000, 2437, b"\x01\x02"),
                                              Capture(1, 8000000, 2437, b"\x03\x04")])
        return eng

    def test_frozen_capture_settings_restore_the_selected_receiver_frequency(self):
        for mode, centre, channel, restored in (("LIVE", 5180, 37, 5180),
                                               ("PANO", 5530, 37, 5530),
                                               ("BLE", 5530, 39, 2480)):
            with self.subTest(mode=mode):
                eng = self.engine()
                eng.state.mode = mode
                eng.state.centre_mhz = centre
                eng.state.ble_channel = channel
                eng.state.rate = 5
                eng._save_capture = Mock()
                eng._capture(1, 2412, 2)
                eng.radio.capture.assert_called_once_with(1, 2)
                self.assertEqual([call.args for call in eng.radio.set_freq.call_args_list],
                                 [(2412,), (restored,)])
                self.assertEqual((eng.state.centre_mhz, eng.state.rate), (centre, 5))
                eng._save_capture.assert_called_once()

    def test_save_failure_still_restores_selected_frequency(self):
        eng = self.engine()
        eng.state.centre_mhz = 5180
        eng._save_capture = Mock(side_effect=OSError("disk full"))
        with self.assertRaisesRegex(HogError, "cannot save capture: disk full"):
            eng._capture(1, 2412, 2)
        self.assertEqual([call.args for call in eng.radio.set_freq.call_args_list], [(2412,), (5180,)])

    def test_frequency_restore_failure_preserves_saved_capture(self):
        eng = self.engine()
        eng.state.centre_mhz = 5180
        eng.radio.set_freq.side_effect = [None, HogTimeout("restore timeout")]
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            eng._apply("capture", (1, 2412, 2))
            self.assertEqual(Path(eng.state.last_capture).read_bytes(), b"\x01\x02")
        self.assertTrue(eng._needs_sync)
        self.assertIn("restore timeout", eng.state.error)

    def test_frequency_restore_failure_preserves_primary_save_error_and_requires_sync(self):
        eng = self.engine()
        eng.state.centre_mhz = 5180
        eng._save_capture = Mock(side_effect=OSError("disk full"))
        eng.radio.set_freq.side_effect = [None, HogTimeout("restore timeout")]
        eng._apply("capture", (1, 2412, 2))
        self.assertTrue(eng._needs_sync)
        self.assertIn("cannot save capture: disk full", eng.state.error)
        self.assertTrue(any("restore timeout" in line for line in eng.state.log))

    def test_failed_capture_only_restores_after_a_complete_reply(self):
        for failure in (HogError("refused"), HogTimeout("timeout"),
                        HogProtocolError("damaged"), OSError("disconnected"), HogCancelled()):
            with self.subTest(failure=type(failure).__name__):
                eng = self.engine()
                eng.state.centre_mhz = 5180
                eng.radio.capture.side_effect = failure
                eng._save_capture = Mock()
                with self.assertRaises(type(failure)):
                    eng._capture(1, 2412, 2)
                expected = [(2412,), (5180,)] if type(failure) is HogError else [(2412,)]
                self.assertEqual([call.args for call in eng.radio.set_freq.call_args_list], expected)
                eng._save_capture.assert_not_called()

    def test_same_timestamp_captures_keep_both_datasets_and_link_valid_utc_metadata(self):
        eng = self.engine()
        when = datetime(2026, 10, 26, 12, 34, 56, 123456, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory), \
                patch("hog.engine.datetime") as clock:
            clock.now.return_value = when
            eng._capture(1)
            first = Path(eng.state.last_capture)
            eng._capture(1)
            second = Path(eng.state.last_capture)
            self.assertNotEqual(first, second)
            self.assertEqual(first.read_bytes(), b"\x01\x02")
            self.assertEqual(second.read_bytes(), b"\x03\x04")
            for path in (first, second):
                meta = json.loads(path.with_suffix(".sigmf-meta").read_text())
                self.assertEqual(meta["global"]["core:dataset"], path.name)
                self.assertEqual(meta["captures"][0]["core:datetime"], "2026-10-26T12:34:56.123456Z")

    def test_aio_capture_position_preserves_utc_and_survives_a_failed_provider(self):
        from hog.gps import Fix
        from hog.radios import AIOV2_PROFILE

        when = datetime(2026, 10, 26, 12, 34, 56, 123456, tzinfo=timezone.utc)
        fix = Fix(52.2296756, 21.0122287, 3, 100.0)
        for label, position, failure in (("fresh", fix, None), ("missing", None, None),
                                         ("failed", None, RuntimeError("gpsd disconnected"))):
            with self.subTest(position=label):
                eng = self.engine()
                eng.state.profile = AIOV2_PROFILE
                eng.state.mode = "LIVE"
                eng.state.centre_mhz = 7.1
                eng.radio.capture = Mock(return_value=Capture(2, 2_400_000, 7.1, b"\x00\x01\x02\x03"))
                eng.gps_status = Mock(return_value=position, side_effect=failure)
                with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory), \
                        patch("hog.engine.datetime") as clock:
                    clock.now.return_value = when
                    eng._capture(2, 7.1, 0)
                    path = Path(eng.state.last_capture)
                    self.assertEqual(path.read_bytes(), b"\x00\x01\x02\x03")
                    meta = json.loads(path.with_suffix(".sigmf-meta").read_text())
                clock.now.assert_called_once_with(timezone.utc)
                eng.gps_status.assert_called_once_with()
                self.assertEqual(meta["captures"][0]["core:datetime"], "2026-10-26T12:34:56.123456Z")
                description = meta["global"]["core:description"]
                self.assertIn("Timestamp clock: host UTC.", description)
                if position is not None:
                    self.assertEqual(meta["global"]["core:geolocation"],
                                     {"type": "Point", "coordinates": [21.012229, 52.229676]})
                    self.assertIn("latitude 52.229676, longitude 21.012229 (3D)", description)
                else:
                    self.assertNotIn("core:geolocation", meta["global"])
                    self.assertIn("GPS fix: unavailable.", description)
                self.assertEqual(eng.state.error, "")
                self.assertTrue(eng.state.connected)
                if failure is not None:
                    self.assertIn("GPS fix unavailable for this capture: gpsd disconnected",
                                  "\n".join(eng.state.log))

    def test_sixteen_bit_snapshot_saves_cs16_with_its_datatype_and_note(self):
        from hog.mediatek import PROFILE as MEDIATEK
        eng = self.engine()
        eng.state.profile = MEDIATEK
        eng.state.centre_mhz = 5530
        iq = bytes(range(16))
        eng.radio.capture = Mock(return_value=Capture(4, 80_003_200, 5530.0, iq, datatype="ci16_le",
                                                      note="Lane 0; snapshots are not contiguous."))
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            eng._capture(4, 5530, 0)
            path = Path(eng.state.last_capture)
            self.assertEqual(path.suffix, ".cs16")
            self.assertEqual(path.read_bytes(), iq)
            meta = json.loads(path.with_suffix(".sigmf-meta").read_text())
            self.assertEqual(meta["global"]["core:datatype"], "ci16_le")
            self.assertEqual(meta["global"]["core:sample_rate"], 80_003_200)
            self.assertEqual(meta["global"]["core:dataset"], path.name)
            self.assertIn("MT7921 RAW80", meta["global"]["core:description"])
            self.assertIn("not contiguous", meta["global"]["core:description"])
            self.assertEqual(meta["captures"][0]["core:frequency"], 5530e6)
            # A byte count that is not four per sample, or an unknown datatype, saves nothing.
            for bad in (Capture(4, 80_003_200, 5530.0, iq[:8], datatype="ci16_le"),
                        Capture(4, 80_003_200, 5530.0, iq, datatype="cf32_le")):
                eng.radio.capture = Mock(return_value=bad)
                with self.assertRaises(HogError):
                    eng._capture(4, 5530, 0)
            self.assertEqual(len(list(Path("captures").iterdir())), 2)

    def test_existing_metadata_is_not_overwritten_even_without_a_dataset(self):
        eng = self.engine()
        when = datetime(2026, 10, 26, 12, 34, 56, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory), \
                patch("hog.engine.datetime") as clock:
            clock.now.return_value = when
            Path("captures").mkdir()
            previous = Path("captures/hog_2437MHz_8MSps_20261026-123456.sigmf-meta")
            previous.write_text("previous metadata")
            eng._capture(1)
            self.assertEqual(previous.read_text(), "previous metadata")
            self.assertTrue(eng.state.last_capture.endswith("_1.cs8"))

    def test_storage_failure_reports_error_without_resynchronizing_radio(self):
        eng = self.engine()
        with patch("hog.engine.os.makedirs", side_effect=PermissionError("read-only captures")):
            eng._apply("capture", (1,))
        self.assertFalse(eng._needs_sync)
        self.assertIn("cannot save capture", eng.state.error)
        self.assertEqual(eng.state.last_capture, "")

    def test_partial_data_write_does_not_leave_a_truncated_capture(self):
        eng = self.engine()
        real_open = open

        def failing_open(path, mode, *args, **kwargs):
            stream = real_open(path, mode, *args, **kwargs)
            if mode == "xb":
                original_write = stream.write

                def fail_after_one_byte(data):
                    original_write(data[:1])
                    raise OSError("disk full")

                stream.write = fail_after_one_byte
            return stream

        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory), \
                patch("hog.engine.open", side_effect=failing_open):
            eng._apply("capture", (1,))
            self.assertEqual(list(Path("captures").iterdir()), [])
        self.assertIn("cannot save capture: disk full", eng.state.error)
        self.assertFalse(eng._needs_sync)
        self.assertEqual(eng.state.last_capture, "")

    def test_partial_metadata_write_preserves_only_the_previous_successful_capture(self):
        eng = self.engine()

        def fail_after_header(meta, stream, **kwargs):
            stream.write('{"global":')
            raise OSError("disk full")

        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            eng._capture(1)
            previous = eng.state.last_capture
            original_files = {path: path.read_bytes() for path in Path("captures").iterdir()}
            with patch("hog.engine.json.dump", side_effect=fail_after_header):
                eng._apply("capture", (1,))
            self.assertEqual({path: path.read_bytes() for path in Path("captures").iterdir()}, original_files)
            self.assertEqual(eng.state.last_capture, previous)
        self.assertIn("cannot save capture: disk full", eng.state.error)
        self.assertFalse(eng._needs_sync)

    def test_metadata_created_by_another_writer_is_not_removed_on_failure(self):
        eng = self.engine()
        real_open = open

        def competing_open(path, mode, *args, **kwargs):
            if mode == "x":
                Path(path).write_text("another capture writer")
            return real_open(path, mode, *args, **kwargs)

        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory), \
                patch("hog.engine.open", side_effect=competing_open):
            eng._apply("capture", (1,))
            files = list(Path("captures").iterdir())
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].suffix, ".sigmf-meta")
            self.assertEqual(files[0].read_text(), "another capture writer")
        self.assertFalse(eng._needs_sync)


class CliHelpTests(unittest.TestCase):
    def test_help_names_the_bands_and_the_frame_rate(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = subprocess.run([sys.executable, "-m", "hog", "--help"], cwd=root,
                             capture_output=True, text=True, check=False)
        self.assertEqual(out.returncode, 0)
        self.assertIn("5lo", out.stdout)
        self.assertIn("5470-5910", out.stdout)
        self.assertIn("frames per second", out.stdout)


class PausedSurveyTests(unittest.TestCase):
    def test_a_survey_still_runs_while_the_display_is_paused(self):
        class SurveyRadio(FakeRadio):
            def __init__(self):
                super().__init__()
                self.surveys = 0
                self.info = type("Info", (), {"caps": {"HOG"}})()

            def survey(self, *args, **kwargs):
                self.surveys += 1
                return {"aps": [], "channels": []}

            def close(self):
                pass

        radio = SurveyRadio()
        eng = engine_with(radio)
        eng.state.paused = True
        eng.state.mode = "WIFI"
        eng.state.connected = True

        def stop_soon():
            time.sleep(0.3)
            eng.stop_flag = True

        threading.Thread(target=stop_soon, daemon=True).start()
        eng._serve()
        self.assertGreaterEqual(radio.surveys, 1)
        self.assertEqual(eng.state.mode, "PANO")


class ReceiverWindowTests(unittest.TestCase):
    def test_clamp_and_gap(self):
        self.assertEqual(rx_clamp(2731, 1), 4790)
        self.assertEqual(rx_clamp(4789, -1), 2730)
        self.assertEqual(rx_clamp(3000, 0), 2730)
        self.assertEqual(rx_clamp(6000, 1), 5990)
        self.assertEqual(rx_clamp(2000, -1), 2130)
        self.assertEqual(rx_window(2437), (2130, 2730))
        self.assertEqual(rx_window(5500), (4790, 5990))
        self.assertEqual(rx_window(3000), (2130, 2730))
        self.assertEqual(rx_window(4000), (4790, 5990))


def scripted(radio, lines):
    it = iter(lines)
    radio.write_line = lambda line: None
    radio.read_line = lambda timeout=None: next(it)


class ProtocolRecoveryTests(unittest.TestCase):
    def test_sync_invalidates_assumed_boot_frequency(self):
        radio = C5Radio(port="fake")
        radio.write_line = Mock()
        radio.read_line = Mock(return_value="SYNC 123")
        radio._fill = Mock(return_value=False)
        with patch("hog.proto.random.randrange", return_value=123):
            radio.sync()
        radio.cmd = Mock(return_value="OK")
        radio.set_freq(2412)
        radio.cmd.assert_called_once_with("FREQ 2412")

    def test_whole_mhz_tune_after_fractional_tune_is_not_skipped(self):
        radio = C5Radio(port="fake")
        radio.cmd = Mock(return_value="OK")
        radio.set_freq_khz(2412500)
        self.assertEqual(radio.mhz, 2412.5)
        radio.set_freq(2412)
        self.assertEqual([call.args[0] for call in radio.cmd.call_args_list], ["FREQK 2412500", "FREQ 2412"])

    def test_a_failed_sweep_turns_the_nudge_back_on(self):
        r = C5Radio(port="fake")
        scripted(r, ["ERR busy"])
        with self.assertRaises(HogError):
            r.sweep(2400, 2500, 40, 0, 512, 4)
        self.assertTrue(r.tickle)

    def test_survey_skips_a_broken_line_and_cleans_names(self):
        r = C5Radio(port="fake")
        r.info.caps = {"HOG"}
        scripted(r, [
            "SVA aa:bb:cc:dd:ee:ff 2412 -40 20 Cafe\tbad",
            "SVA 00:11:22:33:44:55 x 1 2 broken",
            "SVA short",
            "SVC 1 2412 3 -40 -90",
            "SVA 00:11:22:33:44:55 5180 -50 80 wide name",
            "END SURVEY 2 1000",
        ])
        res = r.survey(120, 0)
        self.assertEqual([a[4] for a in res["aps"]], ["Cafe?bad", "wide name"])
        self.assertEqual(res["channels"], [(1, 2412, 3, -40, -90)])
        self.assertTrue(r.tickle)
        self.assertEqual(r.mhz, -1)

    def test_clean_text(self):
        self.assertEqual(clean_text("Café 日本\x01"), "Café ???")
        self.assertEqual(clean_text("  neon  "), "neon")
        self.assertEqual(len(clean_text("x" * 40)), 32)


class TuningKeyTests(unittest.TestCase):
    def _app(self):
        app = App(lambda: None, demo=True, size=(100, 32), headless=True)
        self.addCleanup(app.scr.out.close)
        return app

    def _posted(self, app):
        cmd, args = app.engine.cmds.get_nowait()
        return cmd, args

    def test_live_arrows_cross_the_gap_and_home_end_use_the_window(self):
        app = self._app()
        app.state.mode = "LIVE"
        app.state.centre_mhz = 2730
        app.handle_key("RIGHT")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 4790)
        app.state.centre_mhz = 4790
        app.handle_key("LEFT")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 2730)
        app.state.centre_mhz = 5985
        app.handle_key("PGDN")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 5990)
        app.handle_key("HOME")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 4790)

    def test_averaging_cycle_keeps_c5_snapshots_inside_their_capture(self):
        # SPEC takes nfft * navg <= 16380 samples; 1024 x 16 made the C5
        # answer ERR spec_args to every live poll.
        from hog.engine import snapshot_averages
        from hog.radios import AIOV2_PROFILE
        self.assertEqual(snapshot_averages(1024), (1, 2, 4, 8))
        self.assertEqual(snapshot_averages(512), (1, 2, 4, 8, 16))
        self.assertEqual(snapshot_averages(1024, AIOV2_PROFILE), (1, 2, 4, 8, 16))
        app = self._app()
        app.state.mode = "LIVE"
        app.state.nfft, app.state.navg = 1024, 8
        app.handle_key("v")
        app.engine._drain_cmds()
        self.assertEqual(app.state.navg, 1)
        app.state.nfft, app.state.navg = 512, 16
        app.handle_key("n")
        app.engine._drain_cmds()
        self.assertEqual((app.state.nfft, app.state.navg), (1024, 8))
        self.assertFalse(app.engine._apply("navg", (16,)))
        self.assertIn("at most 8 averages", app.state.error)
        self.assertEqual(app.state.navg, 8)
        app.state.profile = AIOV2_PROFILE
        app.handle_key("v")
        app.engine._drain_cmds()
        self.assertEqual(app.state.navg, 16)

    def test_panorama_arrows_stay_in_the_band(self):
        app = self._app()
        app.state.mode = "PANO"
        app.state.band = "2.4"
        app.state.centre_mhz = 2520
        app.handle_key("RIGHT")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 2520)
        app.handle_key("HOME")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 2400)

    def test_ctrl_c_quits_from_an_overlay_and_from_tune_entry(self):
        app = self._app()
        app.handle_key("h")
        self.assertIsNotNone(app.overlay)
        app.handle_key("CTRL-C")
        self.assertTrue(app.quit)
        app.quit = False
        app.panel.close("user")
        app.handle_key("f")
        app.handle_key("2")
        self.assertEqual(app.tune_entry, "2")
        app.handle_key("CTRL-C")
        self.assertTrue(app.quit)
        self.assertTrue(app.engine.cmds.empty())

    def test_capture_without_a_radio_is_not_claimed(self):
        app = self._app()
        app.state.connected = False
        app.open_overlay("capture")
        app.handle_key("ENTER")
        self.assertIsNone(app.overlay)
        self.assertIn("no radio", app.toast)
        self.assertTrue(app.engine.cmds.empty())
        app.state.connected = True
        app.open_overlay("capture")
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("capture", (16384, 2437, 0)))

    def test_tune_rounds_and_refuses_the_gap(self):
        app = self._app()
        app.state.mode = "LIVE"
        app._tune_mhz(2437.4)
        self.assertEqual(self._posted(app), ("tune", (2437.0,)))
        app._tune_mhz(3000)
        self.assertTrue(app.engine.cmds.empty())
        self.assertIn("outside", app.toast)


if __name__ == "__main__":
    unittest.main()
