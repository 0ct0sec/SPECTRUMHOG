# SPDX-License-Identifier: GPL-3.0-or-later
"""USB trainer wire vectors and worker failure cases, without radio hardware."""
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hog import crsf
from hog.elrs import ElrsLink, _serial_port
from hog.pocket_usb import PocketUsbLink
from test_elrs import SerialDouble


# RCSIM 4fc6a0c5c9460d0e41449eefb19dcc1ecfab1365:
# crsf_trainer.cpp accepts EA/C8, CHANNELS_ID=16; crossfire.h unpacks
# little-endian 11-bit channels. CRC covers the type and packed payload.
# This is a protocol fixture, not a captured/acknowledged hardware packet.
BENCH_FRAME = bytes.fromhex(
    "ea 18 16 e0 03 1f 2b c0 c7 0a 56 b0 82 15 ac 60 05 2b 58 c1 0a 56 b0 82 15 4b")
# Raw mirror example: 4.2 V, 1.3 A, 258 mAh, 75 percent. As above this
# fixture encodes the documented wire layout, not a physical measurement.
BATTERY_FRAME = bytes.fromhex("ea 0a 08 00 2a 00 0d 00 01 02 4b 62")


class PocketWireTests(unittest.TestCase):
    def test_golden_channels_match_radio_bit_decoder(self):
        self.assertEqual(crsf.channels_frame(address=crsf.ADDRESS_RADIO), BENCH_FRAME)
        payload = BENCH_FRAME[3:-1]
        decoded = []
        # Read each source bit independently of the production pack/unpack code.
        for channel in range(16):
            value = 0
            for bit in range(11):
                offset = channel * 11 + bit
                value |= ((payload[offset // 8] >> (offset % 8)) & 1) << bit
            decoded.append(value)
        self.assertEqual(decoded, [992, 992, 172, 992] + [172] * 12)
        self.assertEqual([int((value - 992) * 5 / 8) for value in decoded],
                         [0, 0, -512, 0] + [-512] * 12)
        self.assertEqual(crsf.crc8(BENCH_FRAME[2:-1]), 0x4B)

    def test_fragmented_or_truncated_channel_frames_cannot_be_unpacked(self):
        for split in range(1, len(BENCH_FRAME)):
            with self.subTest(split=split):
                parser = crsf.Parser()
                self.assertEqual(parser.feed(BENCH_FRAME[:split]), [])
                frames = parser.feed(BENCH_FRAME[split:])
                self.assertEqual(crsf.unpack_channels(frames[0].payload), crsf.safe_channels())
        # A frame CRC alone does not establish that 16 channels are present.
        # The pinned radio needs the documented length-check patch as well.
        for length in range(22):
            short = crsf.encode_frame(crsf.TYPE_CHANNELS, bytes(length), crsf.ADDRESS_RADIO)
            frame = crsf.Parser().feed(short)[0]
            with self.subTest(length=length), self.assertRaises(ValueError):
                crsf.unpack_channels(frame.payload)

    def test_open_has_bounded_io_exclusive_ownership_and_pins_set_before_open(self):
        class Port:
            def __init__(self, **kwargs):
                self.options = kwargs
                self.opened = False
                self.closed = False
            def open(self):
                self.before_open = (self.dtr, self.rts, self.port)
                self.opened = True
            def close(self):
                self.closed = True
        with patch.dict("sys.modules", serial=SimpleNamespace(Serial=Port)):
            stream = _serial_port("/dev/pocket", 115200)
        self.assertEqual(stream.before_open, (False, False, "/dev/pocket"))
        self.assertEqual(stream.options, {
            "port": None, "baudrate": 115200, "bytesize": 8, "parity": "N", "stopbits": 1,
            "timeout": 0, "write_timeout": 0.1, "exclusive": True,
            "xonxoff": False, "rtscts": False, "dsrdtr": False})

    def test_open_failure_closes_port(self):
        stream = SimpleNamespace(close=lambda: None)
        from unittest.mock import Mock
        stream.close = Mock()
        stream.open = Mock(side_effect=OSError("port busy"))
        with patch.dict("sys.modules", serial=SimpleNamespace(Serial=lambda **kw: stream)):
            with self.assertRaisesRegex(OSError, "port busy"):
                _serial_port("/dev/pocket", 115200)
        stream.close.assert_called_once_with()


class PocketUsbTests(unittest.TestCase):
    def wait_for(self, predicate):
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if predicate():
                return
            threading.Event().wait(0.005)
        self.fail("Pocket worker did not reach expected state")

    def link(self, **options):
        self.stream = SerialDouble()
        self.opens = []
        def factory(port, baud):
            self.opens.append((port, baud))
            self.stream.closed = False
            return self.stream
        link = PocketUsbLink("/dev/test-pocket", serial_factory=factory, **options)
        self.addCleanup(link.close)
        return link

    def connect(self, link):
        link.connect()
        self.wait_for(lambda: link.snapshot()["frames_tx"] >= 1)

    def battery(self):
        return BATTERY_FRAME

    def test_configuration_snapshot_and_bind_never_open_port(self):
        link = self.link()
        snap = link.snapshot()
        self.assertEqual(snap["status"], "disconnected")
        self.assertEqual(snap["transport"], "pocket-usb")
        self.assertEqual(snap["capabilities"], {"bind": False, "telemetry": True})
        self.assertFalse(link.bind())
        self.assertIn("handset", link.snapshot()["detail"])
        self.assertEqual(self.opens, [])
        missing = PocketUsbLink(serial_factory=lambda *a: self.fail("opened without a path"))
        missing.connect()
        self.assertEqual(missing.snapshot()["status"], "unconfigured")
        self.assertIn("Pocket data port", missing.snapshot()["detail"])
        self.assertEqual(ElrsLink().snapshot()["capabilities"]["bind"], True)

    def test_connect_emits_only_fixed_trainer_channels_no_ping_or_bind(self):
        link = self.link()
        self.connect(link)
        self.assertFalse(link.bind())
        self.wait_for(lambda: link.snapshot()["frames_tx"] >= 3)
        link.close()
        self.assertEqual(self.opens, [("/dev/test-pocket", 115200)])
        self.assertTrue(self.stream.closed)
        self.assertTrue(all(packet == BENCH_FRAME for packet in self.stream.output))
        self.assertFalse(link.snapshot()["bind_requested"])
        self.assertEqual(link.snapshot()["status"], "disconnected")
        self.assertIn("no landing command", link.snapshot()["detail"])

    def test_absent_mirror_does_not_fail_serial_or_trigger_reconnect(self):
        now = [1.0]
        link = self.link(clock=lambda: now[0])
        self.connect(link)
        now[0] = 60.0
        self.wait_for(lambda: link.snapshot()["frames_tx"] >= 2)
        snap = link.snapshot()
        self.assertEqual(snap["status"], "connected")
        self.assertEqual(snap["telemetry"], {})
        self.assertFalse(snap["flight_fresh"])
        self.assertFalse(snap["link_fresh"])
        self.assertEqual(len(self.opens), 1)
        self.assertIn("do not confirm trainer acceptance", snap["detail"])

    def test_delayed_host_sends_one_frame_without_catchup_burst(self):
        now = [1.0]
        link = self.link(clock=lambda: now[0])
        self.connect(link)
        now[0] = 100.0
        self.wait_for(lambda: link.snapshot()["frames_tx"] == 2)
        threading.Event().wait(0.06)
        self.assertEqual(link.snapshot()["frames_tx"], 2)

    def test_channel_period_is_twenty_milliseconds(self):
        now = [1.0]
        link = self.link(clock=lambda: now[0])
        self.connect(link)
        now[0] = 1.019
        threading.Event().wait(0.04)
        self.assertEqual(link.snapshot()["frames_tx"], 1)
        now[0] = 1.020001
        self.wait_for(lambda: link.snapshot()["frames_tx"] == 2)

    def test_mirror_telemetry_is_optional_independently_aged_and_reset_on_reconnect(self):
        now = [10.0]
        link = self.link(clock=lambda: now[0])
        self.connect(link)
        battery = self.battery()
        for byte in battery:
            self.stream.feed(bytes((byte,)))
        self.wait_for(lambda: link.snapshot()["flight_fresh"])
        now[0] = 14.0
        self.stream.feed(crsf.encode_frame(crsf.TYPE_LINK,
                         bytes((60, 65, 100, 5, 0, 1, 2, 66, 99, 3)), crsf.ADDRESS_RADIO))
        self.wait_for(lambda: link.snapshot()["link_fresh"])
        snap = link.snapshot()
        self.assertEqual(snap["telemetry"]["battery_voltage_v"]["value"], 4.2)
        self.assertTrue(snap["telemetry"]["battery_voltage_v"]["stale"])
        self.assertFalse(snap["telemetry"]["uplink_lq_pct"]["stale"])
        self.assertFalse(snap["flight_fresh"])
        self.assertFalse(link.bind())
        link.close()
        self.assertFalse(link.snapshot()["link_fresh"])
        self.assertTrue(all(field["stale"] for field in link.snapshot()["telemetry"].values()))
        self.stream.feed(battery)
        self.connect(link)
        self.assertEqual(link.snapshot()["telemetry"], {})
        self.assertEqual(link.snapshot()["frames_rx"], 0)

    def test_echoes_module_info_and_short_frames_never_establish_incoming_evidence(self):
        link = self.link()
        self.connect(link)
        self.stream.feed(BENCH_FRAME + crsf.bind_frame())
        self.stream.feed(crsf.encode_frame(0x29, b"\xea\xeeELRS\0" + bytes(14), crsf.ADDRESS_RADIO))
        self.stream.feed(crsf.encode_frame(crsf.TYPE_BATTERY, self.battery()[3:-1], crsf.ADDRESS_MODULE))
        for kind, size in ((crsf.TYPE_BATTERY, 7), (crsf.TYPE_LINK, 9), (crsf.TYPE_ATTITUDE, 5),
                           (crsf.TYPE_GPS, 14), (crsf.TYPE_CHANNELS, 21)):
            self.stream.feed(crsf.encode_frame(kind, bytes(size), crsf.ADDRESS_RADIO))
        self.wait_for(lambda: not self.stream.input)
        self.assertEqual(link.snapshot()["frames_rx"], 0)
        self.assertEqual(link.snapshot()["telemetry"], {})
        self.assertFalse(link.bind())

    def test_corrupt_mirror_recovers_without_unbounded_buffer(self):
        link = self.link()
        self.connect(link)
        corrupt = bytearray(self.battery())
        corrupt[-1] ^= 0xFF
        self.stream.feed(bytes(corrupt) + b"\xff" * 4096 + self.battery())
        self.wait_for(lambda: link.snapshot()["flight_fresh"])
        self.assertGreater(link.snapshot()["crc_errors"], 0)
        self.assertLess(len(link._parser.buffer), crsf.MAX_FRAME_SIZE)
        self.assertEqual(link.snapshot()["frames_rx"], 1)

    def test_serial_failure_stops_output_and_requires_explicit_reconnect(self):
        link = self.link()
        self.connect(link)
        self.stream.fail_read = True
        self.wait_for(lambda: self.stream.closed)
        count = link.snapshot()["frames_tx"]
        threading.Event().wait(0.06)
        self.assertEqual(link.snapshot()["status"], "error")
        self.assertEqual(link.snapshot()["frames_tx"], count)
        self.assertEqual(len(self.opens), 1)
        self.stream.fail_read = False
        # Closing the fake stream occurs just before the worker returns.
        # Explicit reconnect intentionally stays blocked until that return.
        self.wait_for(lambda: not link._thread.is_alive())
        self.connect(link)
        self.assertEqual(len(self.opens), 2)

    def test_short_write_stops_without_counting_a_complete_host_frame(self):
        link = self.link()
        self.stream.short_write = True
        link.connect()
        self.wait_for(lambda: self.stream.closed)
        self.assertEqual(link.snapshot()["status"], "error")
        self.assertEqual(link.snapshot()["frames_tx"], 0)

    def test_write_timeout_stops_output(self):
        link = self.link()
        def timeout(data):
            raise OSError("write timeout")
        self.stream.write = timeout
        link.connect()
        self.wait_for(lambda: self.stream.closed)
        self.assertEqual(link.snapshot()["status"], "error")
        self.assertIn("write timeout", link.snapshot()["detail"])
        self.assertEqual(len(self.opens), 1)

    def test_repeated_connect_never_opens_two_workers(self):
        link = self.link()
        self.connect(link)
        for _ in range(20):
            link.connect()
        self.assertEqual(len(self.opens), 1)

    def test_close_while_open_is_stalled_is_bounded_and_blocks_reconnect(self):
        entered, release = threading.Event(), threading.Event()
        stream = SerialDouble()
        opens = []
        def factory(port, baud):
            opens.append(port)
            entered.set()
            release.wait(3)
            return stream
        link = PocketUsbLink("/dev/test-pocket", serial_factory=factory)
        self.addCleanup(link.close)
        self.addCleanup(release.set)
        link.connect()
        self.assertTrue(entered.wait(1))
        started = time.monotonic()
        link.close()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(link.snapshot()["status"], "error")
        link.connect()
        self.assertEqual(len(opens), 1)
        release.set()
        self.wait_for(lambda: stream.closed)
        self.assertEqual(stream.output, [])

    def test_disconnect_during_input_reset_cannot_resume_output(self):
        link = self.link()
        entered, release = threading.Event(), threading.Event()
        def reset():
            entered.set()
            release.wait(3)
        self.stream.reset_input_buffer = reset
        self.addCleanup(release.set)
        link.connect()
        self.assertTrue(entered.wait(1))
        link.close()
        release.set()
        self.wait_for(lambda: self.stream.closed)
        self.assertEqual(self.stream.output, [])
        self.assertNotEqual(link.snapshot()["status"], "connected")

    def test_invalid_configuration_rejected_before_io(self):
        for options in ({"port": ""}, {"port": "\0"}, {"baudrate": 400000},
                        {"baudrate": 420000}, {"baudrate": True}, {"baudrate": 115200.0}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                PocketUsbLink(**options)


if __name__ == "__main__":
    unittest.main()
