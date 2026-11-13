# SPDX-License-Identifier: GPL-3.0-or-later
"""Damaged serial replies must remain bounded and recover before reuse."""
import binascii
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.engine import Engine, State
from hog.proto import C5Radio, DeviceInfo, HogCancelled, HogError, HogProtocolError, HogTimeout


class ConnectionLifecycleTests(unittest.TestCase):
    def test_reset_retry_keeps_a_successfully_identified_connection_open(self):
        radio = C5Radio(port="fake")
        port = Mock()
        info = DeviceInfo(family="C5SDR")
        radio.sync = Mock(side_effect=(HogTimeout("first sync"), None))
        radio.reset = Mock()
        radio.identify = Mock(return_value=info)
        with patch("hog.proto.serial.Serial", return_value=port):
            self.assertIs(radio.open(), info)
        radio.reset.assert_called_once()
        self.assertEqual(radio.sync.call_count, 2)
        self.assertIs(radio._ser, port)
        port.close.assert_not_called()
        radio.close()

    def test_failed_open_releases_serial_handle_without_hiding_original_error(self):
        for stage in ("sync", "reset", "identify"):
            for failure in (HogProtocolError("bad handshake"), OSError("USB removed"),
                            HogCancelled()):
                with self.subTest(stage=stage, failure=type(failure).__name__):
                    radio = C5Radio(port="fake")
                    port = Mock()
                    radio.sync = Mock()
                    radio.reset = Mock()
                    radio.identify = Mock()
                    if stage == "reset":
                        radio.sync.side_effect = HogTimeout("first sync")
                    getattr(radio, stage).side_effect = failure
                    port.close.side_effect = OSError("close also failed")
                    with patch("hog.proto.serial.Serial", return_value=port):
                        with self.assertRaises(type(failure)) as caught:
                            radio.open()
                    self.assertIs(caught.exception, failure)
                    port.close.assert_called_once()
                    self.assertIsNone(radio._ser)

    def test_reopening_releases_previous_handle_before_opening_the_next(self):
        radio = C5Radio(port="fake")
        previous, replacement = Mock(), Mock()
        radio._ser = previous
        radio.sync = Mock()
        info = DeviceInfo(family="C5SDR")
        radio.identify = Mock(return_value=info)

        def new_port(*args, **kwargs):
            previous.close.assert_called_once()
            return replacement

        with patch("hog.proto.serial.Serial", side_effect=new_port):
            self.assertIs(radio.open(), info)
        self.assertIs(radio._ser, replacement)
        replacement.close.assert_not_called()
        radio.close()
        replacement.close.assert_called_once()

    def test_close_stops_a_stream_without_waiting_for_a_reply(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                radio = C5Radio(port="fake")
                port = Mock(write_timeout=2.0)
                radio._ser = port
                radio._stream_kind = "CSPEC"
                radio.cancelled = lambda: cancelled
                radio.close()
                radio.close()
                port.write.assert_called_once_with(b"STOP\n")
                port.read.assert_not_called()
                port.flush.assert_not_called()
                port.close.assert_called_once()
                self.assertEqual(port.write_timeout, 2.0)
                self.assertIsNone(radio._stream_kind)
                self.assertIsNone(radio._ser)

    def test_close_releases_handle_even_when_stream_stop_fails(self):
        radio = C5Radio(port="fake")
        port = Mock(write_timeout=2.0)
        radio._ser = port
        radio._stream_kind = "GFSK"
        port.write.side_effect = OSError("USB removed")
        radio.close()
        port.close.assert_called_once()
        self.assertIsNone(radio._ser)


class TransportDeadlineTests(unittest.TestCase):
    def test_incoming_bytes_do_not_extend_header_or_payload_deadline(self):
        for operation in (lambda radio: radio.read_line(0.5),
                          lambda radio: radio.read_exact(100, 0.5)):
            with self.subTest(operation=operation):
                clock = [0.0]
                radio = C5Radio(port="fake")
                radio._ser = Mock(in_waiting=1)

                def read(_):
                    clock[0] += 0.2
                    return b"x"

                radio._ser.read.side_effect = read
                with patch("hog.proto.time.monotonic", side_effect=lambda: clock[0]):
                    with self.assertRaises(HogTimeout):
                        operation(radio)
                self.assertEqual(radio._ser.read.call_count, 3)
                self.assertEqual(radio._buf, b"xxx")

    def test_sync_drain_has_a_fixed_deadline_even_with_continuous_input(self):
        clock = [0.0]
        radio = C5Radio(port="fake")
        radio.write_line = Mock()
        radio.read_line = Mock(return_value="SYNC 123")

        def fill(_):
            clock[0] += 0.05
            radio._buf += b"boot log\n"
            if clock[0] > 1.0:
                self.fail("SYNC drain extended its deadline")
            return True

        radio._fill = fill
        with patch("hog.proto.time.monotonic", side_effect=lambda: clock[0]), \
                patch("hog.proto.random.randrange", return_value=123):
            radio.sync()
        self.assertLessEqual(clock[0], 0.25)
        self.assertEqual(radio._buf, b"")


class ReplyIntegrityTests(unittest.TestCase):
    def radio(self, *lines):
        radio = C5Radio(port="fake")
        radio.write_line = Mock()
        radio.read_line = Mock(side_effect=lines)
        radio.read_exact = Mock(return_value=b"\0" * 128)
        return radio

    def test_malformed_identity_is_a_recoverable_protocol_error(self):
        for line in ("", "ESP32C5", "ESP32C5 bad burst 32704", "ESP32C5 6 burst bad",
                     "ESP32C5 6 burst 0", "ESP32C5 -1 burst 32704"):
            with self.subTest(line=line):
                radio = self.radio(line)
                with self.assertRaises(HogProtocolError):
                    radio.identify()
                radio.write_line.assert_called_once_with("INFO")

    def test_wrong_caps_reply_does_not_become_capability_names(self):
        radio = self.radio("ESP32C5 6 burst 32704", "END SWEEP 3 100")
        with self.assertRaises(HogProtocolError):
            radio.identify()

    def test_damaged_limits_stop_identification_before_more_commands_are_sent(self):
        for line in ("OK", "", "LIMITS {", "LIMITS []", "LIMITS null", "LIMITS 84",
                     "LIMITS " + "[" * 1100 + "]" * 1100):
            with self.subTest(line=line[:40]):
                radio = self.radio("C5SDR 6 burst 32704", "CAPS FWOPT HOG", line,
                                   "FWOPT 0.7.1 espsoup", "HOG 0.2.0 xiao-esp32c5")
                with self.assertRaisesRegex(HogProtocolError, "LIMITS reply"):
                    radio.identify()
                self.assertEqual([call.args[0] for call in radio.write_line.call_args_list],
                                 ["INFO", "CAPS", "LIMITS?"])

    def test_firmware_identity_requires_its_own_reply_tag_and_a_version(self):
        for cap in ("FWOPT", "HOG"):
            for reply in ("OK", "TEMP 40", "", cap):
                with self.subTest(cap=cap, reply=reply):
                    radio = self.radio("C5SDR 6 burst 32704", "CAPS " + cap,
                                       'LIMITS {"gain":[0,84,1]}', reply)
                    with self.assertRaisesRegex(HogProtocolError, cap + " reply"):
                        radio.identify()

    def test_complete_identity_preserves_advertised_ranges_and_firmware_versions(self):
        radio = self.radio("C5SDR 6 burst 32704", "CAPS FWOPT HOG",
                           'LIMITS {"gain":[0,84,1],"bandwidth":null}',
                           "FWOPT 0.7.1-dev espsoup rx-only C5",
                           "HOG 0.2.0 xiao-esp32c5 heap 80000 largest 64000")
        info = radio.identify()
        self.assertEqual(info.limits, {"gain": [0, 84, 1], "bandwidth": None})
        self.assertEqual(info.fwopt, "FWOPT 0.7.1-dev espsoup rx-only C5")
        self.assertEqual(info.hog, "HOG 0.2.0 xiao-esp32c5 heap 80000 largest 64000")
        self.assertIs(radio.info, info)

    def test_bad_temperature_is_not_an_unhandled_conversion_or_nonfinite_value(self):
        for line in ("", "TEMP", "TEMP bad", "TEMP nan", "TEMP inf", "OTHER 40"):
            with self.subTest(line=line):
                radio = self.radio(line)
                radio.info.caps = {"TEMP"}
                with self.assertRaises(HogProtocolError):
                    radio.temperature()

    def test_receiver_settings_require_an_ok_acknowledgement(self):
        commands = (("set_freq", (2437,)), ("set_freq_khz", (2437500,)),
                    ("gain_hardware", ()), ("gain_manual", (60,)),
                    ("bandwidth", (16,)))
        for method, args in commands:
            for reply in ("", "TEMP 40", "END SWEEP 3 100", "OK extra"):
                with self.subTest(method=method, reply=reply):
                    radio = self.radio(reply)
                    with self.assertRaises(HogProtocolError):
                        getattr(radio, method)(*args)

    def test_uncertain_tune_does_not_leave_the_previous_frequency_cached(self):
        for method, args in (("set_freq", (2437,)), ("set_freq_khz", (2437500,))):
            with self.subTest(method=method):
                radio = self.radio(HogTimeout("late tuning acknowledgement"), "OK")
                with self.assertRaises(HogTimeout):
                    getattr(radio, method)(*args)
                radio.set_freq(2412)
                self.assertEqual(radio.write_line.call_args.args, ("FREQ 2412",))
                self.assertEqual(radio.mhz, 2412)

    def test_request_reply_command_cannot_consume_a_running_stream(self):
        radio = self.radio("SPL 1 2 1 64 1 0 00000000")
        radio._stream_kind = "CSPEC"
        with self.assertRaisesRegex(HogError, "stop CSPEC"):
            radio.gain_manual(60)
        radio.write_line.assert_not_called()

    def test_snapshot_header_must_match_request_before_payload_read(self):
        for line in ("", "SPEC", "SPEC bad 00000000 10", "SPEC 128 00000000 10",
                     "SPEC 64 00000000 bad", "SPEC 64 00000000 10 bad"):
            with self.subTest(line=line):
                radio = self.radio(line)
                with self.assertRaises(HogProtocolError):
                    radio.spec(0, 64, 1)
                radio.read_exact.assert_not_called()

    def test_capture_rejects_wrong_shape_or_sample_count_without_consuming_payload(self):
        for timestamped in (True, False):
            token = "DATAT" if timestamped else "DATA"
            for line in ("", "SPEC 256 00000000 1 2", token + " bad 00000000 1 2",
                         token + " 512 00000000 1 2", token + " 256 00000000 bad 2"):
                with self.subTest(timestamped=timestamped, line=line):
                    radio = self.radio(line)
                    radio.info.caps = {"CAPT"} if timestamped else set()
                    with self.assertRaises(HogProtocolError):
                        radio.capture(256, 0)
                    radio.read_exact.assert_not_called()

    def test_sweep_checks_frame_order_and_completion_count(self):
        for line in ("SWP 2420", "SWP x 64 00000000 1", "SWP 2460 64 00000000 1",
                     "SWP 2420 128 00000000 1", "END", "END CSPEC 0 1",
                     "END SWEEP 1 1", "END SWEEP 0 bad"):
            with self.subTest(line=line):
                radio = self.radio(line)
                with self.assertRaises(HogProtocolError):
                    radio.sweep(2420, 2500, 40, 0, 64, 1)
                radio.read_exact.assert_not_called()

    def test_sweep_cannot_consume_or_stop_an_active_stream(self):
        for kind in ("CSPEC", "GFSK"):
            with self.subTest(kind=kind):
                radio = self.radio("END SWEEP 0 0")
                radio._stream_kind = kind
                radio.tickle = False
                radio.mhz = 2426
                callback = Mock()
                with self.assertRaisesRegex(HogError, "stop " + kind):
                    radio.sweep(2420, 2500, 40, 0, 64, 1, callback)
                radio.write_line.assert_not_called()
                radio.read_line.assert_not_called()
                callback.assert_not_called()
                self.assertEqual(radio._stream_kind, kind)
                self.assertFalse(radio.tickle)
                self.assertEqual(radio.mhz, 2426)

    def test_stream_frame_damage_is_a_protocol_error(self):
        cases = [("_cspec_frame", "SPL 1 2 1 64 1 0"),
                 ("_cspec_frame", "SPL 1 2 0 64 1 0 00000000"),
                 ("_cspec_frame", "SPL 1 2 1 64 9 0 00000000"),
                 ("_gfsk_frame", "GPK 1 2 bad 1 -400 0 250000 0 00000000"),
                 ("_gfsk_frame", "GPK 1 2 -1 1 -400 0 250000 0 00000000"),
                 ("_gfsk_frame", "GPK 1 2 256 1 -400 0 250000 0 00000000"),
                 ("_gfsk_frame", "GPK 0 0 0 0 " + "9" * 400 + " 0 0 0 00000000"),
                 ("_gfsk_frame", "GPK 1")]
        for method, header in cases:
            with self.subTest(header=header):
                radio = self.radio()
                with self.assertRaises(HogProtocolError):
                    getattr(radio, method)(header.split())
                radio.read_exact.assert_not_called()

    def test_failed_sweep_does_not_cache_last_successful_step_as_current_tuning(self):
        data = bytes(128)
        crc = "%08x" % binascii.crc32(data)
        radio = self.radio("SWP 2420 64 %s 1" % crc, "ERR capture")
        with self.assertRaises(HogError):
            radio.sweep(2420, 2500, 40, 0, 64, 1)
        self.assertEqual(radio.mhz, -1)
        radio.cmd = Mock(return_value="OK")
        radio.set_freq(2420)
        radio.cmd.assert_called_once_with("FREQ 2420")

    def test_invalid_payload_size_and_crc_are_rejected_before_read(self):
        for size, crc in ((-1, "0"), (1 << 30, "0"), (128, "bad-hex"), (128, "100000000")):
            with self.subTest(size=size, crc=crc):
                radio = self.radio()
                with self.assertRaises(HogProtocolError):
                    radio._payload(size, crc)
                radio.read_exact.assert_not_called()

    def test_valid_frames_still_use_wire_crc_and_metadata(self):
        data = b"\x01\x02" * 64
        crc = "%08x" % binascii.crc32(data)
        radio = self.radio("SPEC 64 %s 123 456" % crc)
        radio.read_exact.return_value = data
        spectrum = radio.spec(0, 64, 1)
        self.assertEqual((spectrum.bins, spectrum.elapsed_us, spectrum.t0_us), (data, 123, 456))


class EngineIntegrityTests(unittest.TestCase):
    def engine(self):
        radio = Mock()
        engine = Engine(lambda: radio, State(connected=True), threading.Lock())
        engine.radio = radio
        return engine

    def test_corrupted_sweep_resynchronizes_before_next_acquisition(self):
        engine = self.engine()
        events = []

        def sweep():
            events.append("sweep")
            if len(events) == 1:
                raise HogProtocolError("CRC mismatch")
            engine.stop_flag = True

        engine._pano_once = sweep
        engine.radio.sync.side_effect = lambda: events.append("sync")
        self.assertFalse(engine._serve())
        self.assertEqual(events, ["sweep", "sync", "sweep"])

    def test_explicit_command_rejection_does_not_resynchronize(self):
        engine = self.engine()
        engine._pano_once = Mock(side_effect=HogError("SWEEP -> ERR busy"))
        engine._wait = lambda _: setattr(engine, "stop_flag", True)
        self.assertFalse(engine._serve())
        engine.radio.sync.assert_not_called()

    def test_malformed_survey_completion_resynchronizes_before_receiver_restore(self):
        radio = C5Radio(port="fake")
        radio.info.caps = {"HOG"}
        events = []
        radio.write_line = lambda line: events.append(line)
        radio.read_line = Mock(side_effect=["END CSPEC 0 0", "OK", "OK"])
        engine = Engine(lambda: radio, State(connected=True, mode="WIFI"), threading.Lock())
        engine.radio = radio
        radio.sync = lambda: events.append("SYNC")
        engine._pano_once = lambda: setattr(engine, "stop_flag", True)
        self.assertFalse(engine._serve())
        self.assertEqual(events, ["SURVEY 120 0", "SYNC", "GAIN HARDWARE", "BANDWIDTH 0"])

    def test_corrupt_identity_follows_connection_retry_instead_of_ending_thread(self):
        radio = C5Radio(port="fake")
        radio.cmd = Mock(return_value="ESP32C5 bad burst 32704")
        radio.open = radio.identify
        engine = Engine(lambda: radio, State(), threading.Lock())
        engine._wait = Mock(return_value=False)
        engine.run()
        engine._wait.assert_called_once_with(engine.retry_s)
        self.assertFalse(engine.state.connected)
        self.assertIn("unexpected INFO", engine.state.error)

    def test_live_parameter_change_drops_accumulated_old_spectrum(self):
        changes = (("centre", 2438), ("rate", 3), ("nfft", 256), ("navg", 8),
                   ("continuous", True), ("gain", 60), ("bandwidth", 16))
        for field, value in changes:
            with self.subTest(field=field):
                engine = self.engine()
                engine.state.mode = "LIVE"
                engine.state.wf_acc = np.full(256, 50.0)
                engine._apply(field, (value,))
                engine._push_row(np.full(256, -60.0))
                np.testing.assert_array_equal(engine.state.wf_acc, np.full(256, -60.0))

    def test_panorama_cursor_only_change_preserves_accumulation(self):
        engine = self.engine()
        engine.state.wf_acc = np.full(256, 50.0)
        engine._apply("centre", (2438,))
        np.testing.assert_array_equal(engine.state.wf_acc, np.full(256, 50.0))


if __name__ == "__main__":
    unittest.main()
