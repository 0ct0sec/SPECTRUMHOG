# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Stream boundaries and quiet BLE receivers must remain controllable."""
import binascii
import threading
import time
import unittest
from unittest.mock import Mock, patch

from hog.ble import parse_advertisement
from hog.engine import Engine, State
from hog.proto import C5Radio, GfskPacket, HogError, HogProtocolError, HogTimeout


class ProtocolStreamTests(unittest.TestCase):
    def radio(self, kind):
        radio = C5Radio(port="fake")
        header = {"GFSK": "OK GFSK 8000000 2 4000000 4 0",
                  "CSPEC": "OK CSPEC 10000000 256 16 1 4096 1"}[kind]

        def reply(timeout=None):
            self.assertFalse(radio.tickle, "startup must already suppress nudges")
            return header

        radio.write_line = Mock()
        radio.read_line = Mock(side_effect=reply)
        if kind == "GFSK":
            radio.gfsk_start()
        else:
            radio.cspec_start(3, 256, 16)
        radio.write_line = Mock()
        return radio

    def test_streams_do_not_nudge_during_start_wait_or_stop(self):
        for kind in ("GFSK", "CSPEC"):
            with self.subTest(kind=kind):
                radio = self.radio(kind)
                radio._ser = Mock(in_waiting=0)
                radio._ser.read.return_value = b""
                # Patch the module binding so other threads cannot consume
                # either of the two timestamps intended for the serial reads.
                with patch("hog.proto.time") as clock:
                    clock.monotonic.side_effect = [0.0, 1.0]
                    radio._fill(10.0)
                    radio._fill(10.0)
                radio._ser.write.assert_not_called()

                def end(timeout=None):
                    self.assertFalse(radio.tickle, "STOP must drain without nudges")
                    return "END " + kind + " done"

                radio.read_line = end
                stop = getattr(radio, kind.lower() + "_stop")
                self.assertEqual(stop(), "END " + kind + " done")
                radio.write_line.assert_called_once_with("STOP")
                self.assertTrue(radio.tickle)
                self.assertEqual(stop(), "END " + kind + " done")
                radio.write_line.assert_called_once_with("STOP")

    def test_stop_after_a_self_ended_stream_discards_the_command_rejection(self):
        radio = self.radio("CSPEC")
        end = "END CSPEC 1 1 0 0 stalled"
        radio.read_line = Mock(side_effect=[end, "ERR command", "OK"])
        self.assertEqual(radio.cspec_stop(), end)
        radio.write_line.assert_called_once_with("STOP")
        self.assertEqual(radio.read_line(), "OK")

    def test_reset_returns_once_the_banner_goes_quiet(self):
        radio = C5Radio(port="fake")
        radio._ser = Mock(in_waiting=0)
        seen = {"n": 0}

        def read(_count):
            seen["n"] += 1
            return b"boot banner\n" if seen["n"] == 1 else b""

        radio._ser.read.side_effect = read
        started = time.monotonic()
        radio.reset()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertLess(seen["n"], 8)
        self.assertEqual(radio._buf, bytearray())

    def test_natural_end_is_not_stopped_again(self):
        for kind in ("GFSK", "CSPEC"):
            with self.subTest(kind=kind):
                radio = self.radio(kind)
                end = "END " + kind + " capture_error"
                radio.read_line = Mock(return_value=end)
                self.assertEqual(list(getattr(radio, kind.lower() + "_iter")()), [])
                self.assertTrue(radio.tickle)
                self.assertEqual(getattr(radio, kind.lower() + "_stop")(), end)
                radio.write_line.assert_not_called()
                radio.read_line.assert_called_once()

    def test_rejected_start_restores_request_reply_reads(self):
        for kind in ("GFSK", "CSPEC"):
            with self.subTest(kind=kind):
                radio = C5Radio(port="fake")
                radio.write_line = Mock()
                radio.read_line = Mock(return_value="ERR busy")
                start = radio.gfsk_start if kind == "GFSK" else lambda: radio.cspec_start(3, 256, 16)
                with self.assertRaises(HogError):
                    start()
                self.assertTrue(radio.tickle)
                self.assertIsNone(radio._stream_kind)
                radio.write_line.reset_mock()
                getattr(radio, kind.lower() + "_stop")()
                radio.write_line.assert_not_called()

    def test_ambiguous_start_keeps_cleanup_available(self):
        for kind in ("GFSK", "CSPEC"):
            for reply in ("OK " + kind, "OK " + kind + " bad 1 2 3 4 5", HogTimeout("startup")):
                with self.subTest(kind=kind, reply=str(reply)):
                    radio = C5Radio(port="fake")
                    radio.write_line = Mock()
                    radio.read_line = Mock(side_effect=[reply, "END " + kind + " done"])
                    start = radio.gfsk_start if kind == "GFSK" else lambda: radio.cspec_start(3, 256, 16)
                    with self.assertRaises(HogError):
                        start()
                    self.assertFalse(radio.tickle)
                    self.assertEqual(radio._stream_kind, kind)
                    radio.write_line.reset_mock()
                    getattr(radio, kind.lower() + "_stop")()
                    radio.write_line.assert_called_once_with("STOP")
                    self.assertTrue(radio.tickle)
                    self.assertIsNone(radio._stream_kind)

    def test_failed_stop_restores_request_reply_reads(self):
        for kind in ("GFSK", "CSPEC"):
            with self.subTest(kind=kind):
                radio = self.radio(kind)
                radio.read_line = Mock(side_effect=OSError("port removed"))
                with self.assertRaises(OSError):
                    getattr(radio, kind.lower() + "_stop")()
                self.assertTrue(radio.tickle)
                self.assertIsNone(radio._stream_kind)

    def test_stop_timeout_restores_request_reply_reads(self):
        radio = self.radio("GFSK")
        with patch("hog.proto.time") as clock:
            clock.monotonic.side_effect = [0.0, 6.0]
            with self.assertRaises(HogTimeout):
                radio.gfsk_stop()
        self.assertTrue(radio.tickle)
        self.assertIsNone(radio._stream_kind)

    def test_wrong_stream_operation_preserves_the_active_stream(self):
        radio = self.radio("GFSK")
        with self.assertRaises(HogError):
            radio.cspec_stop()
        with self.assertRaises(HogError):
            radio.cspec_start(3, 256, 16)
        self.assertEqual(radio._stream_kind, "GFSK")
        self.assertFalse(radio.tickle)
        radio.write_line.assert_not_called()

    def test_unexpected_stream_lines_trigger_recovery_without_reading_forever(self):
        for kind in ("CSPEC", "GFSK"):
            for line in ("boot: restarting", "OK", "END", "END OTHER 0 0"):
                with self.subTest(kind=kind, line=line):
                    radio = self.radio(kind)
                    radio.read_line = Mock(side_effect=[line, "END " + kind + " done"])
                    with self.assertRaises(HogProtocolError):
                        next(getattr(radio, kind.lower() + "_iter")())
                    radio.read_line.assert_called_once()
                    self.assertEqual(radio._stream_kind, kind)
                    self.assertFalse(radio.tickle)

    def test_stop_requires_the_matching_end_token(self):
        for kind in ("CSPEC", "GFSK"):
            for line in ("END", "END OTHER 0 0"):
                with self.subTest(kind=kind, line=line):
                    radio = self.radio(kind)
                    radio.read_line = Mock(side_effect=[line, "END " + kind + " done"])
                    with self.assertRaises(HogProtocolError):
                        getattr(radio, kind.lower() + "_stop")()
                    radio.read_line.assert_called_once()
                    self.assertIsNone(radio._stream_end)

    def test_stop_rejects_unknown_headers_before_reading_their_payload_as_text(self):
        for kind, header in (("CSPEC", b"XPL 1 100 1 256 1 0 12345678\n"),
                             ("GFSK", b"XPK 1 100 64 1 -400 0 250000 0 12345678\n")):
            with self.subTest(kind=kind):
                radio = self.radio(kind)
                # A damaged frame tag hides the binary boundary. Payload
                # bytes that resemble END must not complete the exchange.
                payload = ("END " + kind + " done\n").encode() + b"binary tail"
                radio._buf = bytearray(header + payload)
                radio.read_line = C5Radio.read_line.__get__(radio)
                with self.assertRaises(HogProtocolError):
                    getattr(radio, kind.lower() + "_stop")()
                self.assertEqual(radio._buf, payload)
                self.assertIsNone(radio._stream_end)
                self.assertTrue(radio.tickle)

    def test_cspec_start_requires_the_requested_sample_rate_and_shape(self):
        headers = ("OK CSPEC 0 256 16 1 4096 1", "OK CSPEC 8000000 256 16 1 4096 1",
                   "OK CSPEC 10000000 64 16 1 4096 4", "OK CSPEC 10000000 256 8 1 4096 2",
                   "OK CSPEC 10000000 256 16 2 4096 1", "OK CSPEC 10000000 256 16 1 0 0",
                   "OK CSPEC 10000000 256 16 1 4096 2")
        for header in headers:
            with self.subTest(header=header):
                radio = C5Radio(port="fake")
                radio.write_line = Mock()
                radio.read_line = Mock(return_value=header)
                with self.assertRaises(HogProtocolError):
                    radio.cspec_start(3, 256, 16)
                self.assertEqual(radio._stream_kind, "CSPEC")
                self.assertFalse(radio.tickle)

    def test_cspec_frames_must_match_the_acknowledged_shape(self):
        for shape in ("1 64 1", "1 256 0", "1 256 2", "2 256 1"):
            with self.subTest(shape=shape):
                radio = self.radio("CSPEC")
                radio.read_line = Mock(return_value="SPL 1 100 %s 0 00000000" % shape)
                radio._payload = Mock(return_value=bytes(512))
                with self.assertRaises(HogProtocolError):
                    next(radio.cspec_iter())
                radio._payload.assert_not_called()

    def test_cspec_both_spectra_and_stride_keep_the_full_payload(self):
        radio = C5Radio(port="fake")
        radio.write_line = Mock()
        radio.read_line = Mock(side_effect=["OK CSPEC 8000000 256 4 2 4096 2",
                                            "SPL 1 100 2 256 2 0 12345678"])
        radio._payload = Mock(return_value=bytes(1024))
        radio.cspec_start(4, 256, 4, mode=2, stride=2)
        block = next(radio.cspec_iter())
        self.assertEqual((block.lines, block.nfft, block.mode, len(block.data)), (2, 256, 2, 1024))
        radio._payload.assert_called_once_with(1024, "12345678")

    def test_an_rssi_that_cannot_be_a_level_is_a_protocol_error(self):
        radio = self.radio("GFSK")
        radio.read_line = Mock(return_value="GPK 0 0 0 0 %s 0 0 0 00000000" % ("9" * 40))
        with self.assertRaises(HogProtocolError):
            next(radio.gfsk_iter(timeout=0.05))

    def test_an_ordinary_end_does_not_read_past_the_completion(self):
        radio = self.radio("CSPEC")
        radio.read_line = Mock(return_value="END CSPEC 1 1 0 0 stop")
        self.assertEqual(radio.cspec_stop(), "END CSPEC 1 1 0 0 stop")
        radio.read_line.assert_called_once()

    def test_a_non_error_after_a_stalled_end_stays_in_the_buffer(self):
        radio = self.radio("CSPEC")
        radio.read_line = Mock(side_effect=["END CSPEC 1 1 0 0 capture_error", "TEMP 41.5"])
        radio.cspec_stop()
        self.assertEqual(bytes(radio._buf), b"TEMP 41.5\n")

    def test_stop_consumes_queued_payload_before_end(self):
        radio = self.radio("GFSK")
        radio.read_line = Mock(side_effect=["GPK 1 100 2 1 -400 0 250000 0 12345678", "END GFSK done"])
        radio._payload = Mock(return_value=b"xx")
        self.assertEqual(radio.gfsk_stop(), "END GFSK done")
        radio._payload.assert_called_once_with(2, "12345678")

    def test_stop_payload_timeout_cannot_promote_binary_bytes_to_an_end_reply(self):
        for kind in ("CSPEC", "GFSK"):
            with self.subTest(kind=kind):
                radio = C5Radio(port="fake", timeout=0)
                radio.write_line = Mock()
                size = 256 if kind == "CSPEC" else 64
                partial = ("END " + kind + (" 1 1 0 0 stop\n" if kind == "CSPEC"
                                           else " 1 1 0 0 1 1 1 stop\n")).encode()
                complete = partial.ljust(size, b"\x00")
                crc = "%08x" % binascii.crc32(complete)
                if kind == "CSPEC":
                    header = "OK CSPEC 10000000 256 16 1 4096 1\nSPL 1 100 1 256 1 0 %s\n" % crc
                else:
                    header = "OK GFSK 8000000 2 4000000 4 0\nGPK 1 100 64 1 -400 0 250000 0 %s\n" % crc
                radio._buf.extend(header.encode() + partial)
                if kind == "CSPEC":
                    radio.cspec_start(3, 256, 16)
                else:
                    radio.gfsk_start()
                with self.assertRaisesRegex(HogTimeout, "payload bytes"):
                    getattr(radio, kind.lower() + "_stop")()
                self.assertEqual(radio._buf, partial)
                self.assertIsNone(radio._stream_end)
                self.assertIsNone(radio._stream_kind)
                self.assertTrue(radio.tickle)

    def test_quiet_receiver_can_be_polled_without_a_link_error(self):
        radio = self.radio("GFSK")
        radio.read_line = Mock(side_effect=HogTimeout("quiet"))
        idle = Mock(side_effect=[False, False, True])
        self.assertEqual(list(radio.gfsk_iter(timeout=0.1, on_idle=idle)), [])
        self.assertEqual(idle.call_count, 3)
        self.assertFalse(radio.tickle, "the caller still needs to send STOP")
        radio.read_line = Mock(return_value="END GFSK done")
        radio.gfsk_stop()
        self.assertTrue(radio.tickle)

    def test_timeout_without_idle_callback_still_raises(self):
        radio = self.radio("GFSK")
        radio.read_line = Mock(side_effect=HogTimeout("quiet"))
        with self.assertRaises(HogTimeout):
            next(radio.gfsk_iter())

    def test_partial_header_or_payload_timeout_is_not_idle(self):
        for partial_header in (True, False):
            with self.subTest(partial_header=partial_header):
                radio = self.radio("GFSK")
                if partial_header:
                    radio._buf.extend(b"GPK 1")
                    radio.read_line = Mock(side_effect=HogTimeout("partial header"))
                else:
                    radio.read_line = Mock(return_value="GPK 1 100 2 1 -400 0 250000 0 12345678")
                    radio._payload = Mock(side_effect=HogTimeout("partial payload"))
                idle = Mock(return_value=True)
                with self.assertRaises(HogTimeout):
                    next(radio.gfsk_iter(timeout=0.1, on_idle=idle))
                idle.assert_not_called()
                self.assertFalse(radio.tickle)


class QuietBleEngineTests(unittest.TestCase):
    class Radio:
        def __init__(self, clock, before_idle=None, fail_stop=False):
            self.clock = clock
            self.before_idle = before_idle
            self.fail_stop = fail_stop
            self.calls = []

        def set_freq(self, mhz):
            self.calls.append(("freq", mhz))

        def gain_manual(self, gain):
            self.calls.append(("gain", gain))

        def gain_hardware(self):
            self.calls.append(("gain", None))

        def bandwidth(self, bandwidth):
            self.calls.append(("bandwidth", bandwidth))

        def gfsk_start(self, *args, **kwargs):
            self.calls.append(("start", kwargs["chan"]))

        def gfsk_iter(self, timeout, on_idle):
            while True:
                self.clock[0] += timeout
                if self.before_idle:
                    callback, self.before_idle = self.before_idle, None
                    callback()
                if on_idle():
                    return
            yield  # keep the fake a generator without producing packets

        def gfsk_stop(self):
            self.calls.append(("stop",))
            if self.fail_stop:
                raise HogTimeout("no END")

    def engine(self, clock, before_idle=None, fail_stop=False):
        engine = Engine(lambda: None, State(connected=True, mode="BLE"), threading.Lock())
        engine.radio = self.Radio(clock, before_idle, fail_stop)
        return engine

    def test_no_packets_still_hops_after_the_dwell(self):
        clock = [0.0]
        engine = self.engine(clock)
        with patch("hog.engine.time.monotonic", side_effect=lambda: clock[0]):
            engine._ble_round()
        self.assertEqual(engine.state.ble_channel, 38)
        self.assertLess(clock[0], 1.4)
        self.assertEqual(engine.radio.calls[-3:], [("stop",), ("gain", None), ("bandwidth", 0)])
        self.assertEqual(engine.state.ble_packets, 0)

    def test_quit_pause_and_mode_change_interrupt_an_empty_channel(self):
        for command, args in (("quit", ()), ("paused", (True,)), ("mode", ("PANO",))):
            with self.subTest(command=command):
                clock = [0.0]
                engine = self.engine(clock)
                engine.radio.before_idle = lambda: engine.post(command, *args)
                with patch("hog.engine.time.monotonic", side_effect=lambda: clock[0]):
                    engine._ble_round()
                self.assertLessEqual(clock[0], 0.1)
                self.assertFalse(engine._streaming)
                self.assertIn(("stop",), engine.radio.calls)
                if command == "quit":
                    self.assertTrue(engine.stop_flag)
                else:
                    self.assertEqual(getattr(engine.state, command), args[0])

    def test_stop_failure_does_not_send_receiver_settings_into_a_stream(self):
        clock = [0.0]
        engine = self.engine(clock, fail_stop=True)
        with patch("hog.engine.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(HogTimeout):
                engine._ble_round()
        self.assertEqual(engine.radio.calls[-1], ("stop",))
        self.assertNotIn(("gain", None), engine.radio.calls)
        self.assertFalse(engine._streaming)
        self.assertTrue(engine._rx_dirty)
        engine._apply_deferred()
        self.assertEqual(engine.radio.calls[-2:], [("gain", None), ("bandwidth", 0)])
        self.assertFalse(engine._rx_dirty)

    def test_continuous_start_failure_still_attempts_stream_cleanup(self):
        clock = [0.0]
        engine = self.engine(clock)
        engine.radio.cspec_start = Mock(side_effect=HogTimeout("startup"))
        engine.radio.cspec_stop = Mock()
        with self.assertRaises(HogTimeout):
            engine._live_continuous()
        engine.radio.cspec_stop.assert_called_once()
        self.assertFalse(engine._streaming)

    def test_ble_names_keep_complete_names_but_accept_actual_renames(self):
        cases = [([("Hog Sensor", True), ("Hog", False)], "Hog Sensor", True),
                 ([("Hog", False), ("Hog Sensor", True)], "Hog Sensor", True),
                 ([("Hog Sensor", True), ("New", False)], "New", False),
                 ([("Hog Sensor", True), ("New", True)], "New", True)]
        for names, expected, complete in cases:
            with self.subTest(names=names):
                clock = [0.0]
                engine = self.engine(clock)
                packets = []
                for name, is_complete in names:
                    value = name.encode()
                    body = bytes.fromhex("112233445566") + bytes([len(value) + 1, 9 if is_complete else 8]) + value
                    data = bytes([4 if is_complete else 0, len(body)]) + body
                    packets.append(GfskPacket(1, 1, 1, -40, 0, 250000, 0, data))
                engine.radio.gfsk_iter = Mock(return_value=iter(packets))
                with patch("hog.engine.time.monotonic", side_effect=lambda: clock[0]):
                    engine._ble_round()
                device = engine.state.ble_devices[("66:55:44:33:22:11", False)]
                self.assertEqual(device["name"], expected)
                self.assertEqual(device["name_complete"], complete)

    def test_public_and_random_ble_addresses_keep_independent_devices(self):
        clock = [0.0]
        engine = self.engine(clock)
        address = bytes.fromhex("1122334455c6")
        packets = []
        for random_address, kind, name, company, rssi in (
                (False, 0, b"Public", 0x004C, -40),
                (True, 0, b"Private", 0x0006, -80),
                (False, 4, b"Public Sensor", 0x004C, -50)):
            body = address + bytes([len(name) + 1, 9]) + name + bytes([3, 0xFF, company, 0])
            data = bytes([kind | (0x40 if random_address else 0), len(body)]) + body
            packets.append(GfskPacket(1, 1, 1, rssi, 0, 250000, 0, data))
        engine.radio.gfsk_iter = Mock(return_value=iter(packets))
        with patch("hog.engine.time.monotonic", side_effect=lambda: clock[0]):
            engine._ble_round()
        self.assertEqual(engine.state.ble_packets, 3)
        self.assertEqual(len(engine.state.ble_devices), 2)
        devices = {device["random"]: device for device in engine.state.ble_devices.values()}
        public, private = devices[False], devices[True]
        self.assertEqual(public["addr"], private["addr"])
        self.assertEqual((public["name"], public["vendor"], public["count"], public["crc_ok"]),
                         ("Public Sensor", "Apple", 2, 2))
        self.assertAlmostEqual(public["rssi"], -43)
        self.assertEqual((private["name"], private["vendor"], private["count"], private["crc_ok"]),
                         ("Private", "Microsoft", 1, 1))
        self.assertEqual(private["rssi"], -80)


class BleAdvertisementTests(unittest.TestCase):
    address = bytes.fromhex("112233445566")

    def pdu(self, kind, body):
        return bytes([kind | 0x40, len(body)]) + body

    def test_directed_target_address_is_not_interpreted_as_a_name(self):
        target = b"\x05\x09Oops"
        result = parse_advertisement(self.pdu(1, self.address + target))
        self.assertEqual(result["addr"], "66:55:44:33:22:11")
        self.assertEqual(result["name"], "")

    def test_extended_address_follows_header_and_absent_address_is_not_invented(self):
        result = parse_advertisement(self.pdu(7, b"\x07\x01" + self.address))
        self.assertEqual(result["addr"], "66:55:44:33:22:11")
        self.assertEqual(result["type"], "ADV_EXT")
        self.assertTrue(result["random"])
        self.assertIsNone(parse_advertisement(self.pdu(7, b"\x07\x02" + self.address)))
        self.assertIsNone(parse_advertisement(self.pdu(7, b"\x07\x03" + self.address)))

    def test_truncated_declared_payload_and_impossible_legacy_lengths_are_rejected(self):
        malformed = [b"\x00\x00" + self.address, b"\x00\x25" + self.address,
                     self.pdu(1, self.address), self.pdu(3, self.address),
                     self.pdu(5, self.address * 2), self.pdu(15, self.address)]
        for pdu in malformed:
            with self.subTest(pdu=pdu):
                self.assertIsNone(parse_advertisement(pdu))

    def test_truncated_ad_record_does_not_publish_partial_name_or_vendor(self):
        for record in (b"\x08\x09Oops", b"\x08\xff\x4c\x00"):
            result = parse_advertisement(self.pdu(0, self.address + record))
            self.assertEqual((result["name"], result["vendor"]), ("", ""))

    def test_complete_legacy_advertisement_ignores_trailing_crc(self):
        result = parse_advertisement(self.pdu(0, self.address + b"\x05\x09Hog!\x03\xff\x4c\x00") + b"\x00\x00\x00")
        self.assertEqual((result["name"], result["vendor"]), ("Hog!", "Apple"))

    def test_complete_name_wins_over_shortened_name_in_either_record_order(self):
        short = b"\x04\x08Hog"
        complete = b"\x0b\x09Hog Sensor"
        for records in (short + complete, complete + short):
            with self.subTest(records=records):
                result = parse_advertisement(self.pdu(0, self.address + records))
                self.assertEqual(result["name"], "Hog Sensor")
                self.assertTrue(result["name_complete"])

    def test_shortened_name_is_marked_and_empty_complete_name_does_not_replace_it(self):
        result = parse_advertisement(self.pdu(0, self.address + b"\x04\x08Hog\x01\x09"))
        self.assertEqual(result["name"], "Hog")
        self.assertFalse(result["name_complete"])


if __name__ == "__main__":
    unittest.main()
