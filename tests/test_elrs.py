# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the real worker with a serial double; never open RF hardware."""
from collections import deque
import struct
import threading
import time
import unittest

from hog import crsf
from hog.elrs import ElrsLink


class SerialDouble:
    def __init__(self):
        self.input = deque()
        self.output = []
        self.closed = False
        self.fail_read = False
        self.short_write = False
        self.lock = threading.Lock()

    def reset_input_buffer(self):
        with self.lock:
            self.input.clear()

    def read(self, count):
        if self.fail_read:
            raise OSError("bridge unplugged")
        with self.lock:
            return self.input.popleft() if self.input else b""

    def write(self, data):
        with self.lock:
            self.output.append(data)
        return len(data) - int(self.short_write)

    def close(self):
        self.closed = True

    def feed(self, data):
        with self.lock:
            self.input.append(data)

    def frames(self):
        with self.lock:
            return crsf.Parser().feed(b"".join(self.output))


class ElrsTests(unittest.TestCase):
    def wait_for(self, predicate):
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if predicate():
                return
            threading.Event().wait(0.005)
        self.fail("worker did not reach expected state")

    def link(self, **options):
        self.stream = SerialDouble()
        self.opens = []
        def factory(port, baud):
            self.opens.append((port, baud))
            self.stream.closed = False
            return self.stream
        link = ElrsLink("/dev/test-crsf", serial_factory=factory, **options)
        self.addCleanup(link.close)
        return link

    def connect(self, link):
        link.connect()
        self.wait_for(lambda: link.snapshot()["frames_tx"] >= 2)

    def flight_packet(self):
        payload = struct.pack(">HH", 42, 13) + bytes((0, 1, 2, 75))
        return crsf.encode_frame(crsf.TYPE_BATTERY, payload, crsf.ADDRESS_RADIO)

    def test_constructor_snapshot_and_bind_do_not_open_any_port(self):
        link = self.link()
        self.assertEqual(link.snapshot()["status"], "disconnected")
        self.assertFalse(link.bind())
        self.assertEqual(self.opens, [])
        missing = ElrsLink(serial_factory=lambda *args: self.fail("opened missing port"))
        missing.connect()
        self.assertEqual(missing.snapshot()["status"], "unconfigured")
        self.assertIn("C5", missing.snapshot()["detail"])

    def test_connect_outputs_only_fixed_minimum_channels_and_ping(self):
        link = self.link()
        self.connect(link)
        self.wait_for(lambda: len(self.stream.frames()) >= 4)
        link.close()
        frames = self.stream.frames()
        self.assertEqual(self.opens, [("/dev/test-crsf", 400000)])
        self.assertTrue(self.stream.closed)
        self.assertEqual(link.snapshot()["status"], "disconnected")
        self.assertTrue(all(frame.type in (crsf.TYPE_CHANNELS, 0x28) for frame in frames))
        for frame in frames:
            if frame.type == crsf.TYPE_CHANNELS:
                values = crsf.unpack_channels(frame.payload)
                self.assertEqual(values, (992, 992, 172, 992) + (172,) * 12)

    def test_binding_requires_inbound_data_and_is_never_reported_as_success(self):
        link = self.link()
        self.connect(link)
        self.assertFalse(link.bind())
        # A bridge echo cannot unlock binding, even with a valid CRC.
        self.stream.feed(crsf.channels_frame() + crsf.bind_frame())
        self.stream.feed(crsf.encode_frame(crsf.TYPE_BATTERY,
                                         self.flight_packet()[3:-1], crsf.ADDRESS_MODULE))
        self.wait_for(lambda: not self.stream.input)
        self.assertFalse(link.bind())
        self.assertEqual(link.snapshot()["frames_rx"], 0)
        # The TX may answer a device ping before any drone is bound.
        self.stream.feed(crsf.encode_frame(0x29, b"\xea\xeeELRS\0" + bytes(14), crsf.ADDRESS_RADIO))
        self.wait_for(lambda: link.snapshot()["frames_rx"] == 1)
        self.assertTrue(link.bind())
        self.wait_for(lambda: link.snapshot()["bind_requested"])
        self.assertFalse(link.bind(), "held/repeated key must not flood bind commands")
        self.assertFalse(link.snapshot()["flight_fresh"])
        self.assertIn("not confirmed", link.snapshot()["detail"])
        frames = [f for f in self.stream.frames() if f.type == crsf.TYPE_COMMAND]
        self.assertEqual(len(frames), 1)

    def test_link_stats_do_not_refresh_flight_data_and_disconnect_expires_it(self):
        now = [10.0]
        link = self.link(clock=lambda: now[0])
        self.connect(link)
        self.stream.feed(self.flight_packet())
        self.wait_for(lambda: link.snapshot()["flight_fresh"])
        self.assertEqual(link.snapshot()["telemetry"]["battery_voltage_v"]["value"], 4.2)
        now[0] = 14.0
        self.stream.feed(crsf.encode_frame(crsf.TYPE_LINK, bytes((60, 65, 100, 5, 0, 1, 2, 66, 99, 3)), crsf.ADDRESS_RADIO))
        self.wait_for(lambda: link.snapshot()["link_fresh"])
        snap = link.snapshot()
        self.assertFalse(snap["flight_fresh"])
        self.assertTrue(snap["telemetry"]["battery_voltage_v"]["stale"])
        self.assertFalse(snap["telemetry"]["uplink_lq_pct"]["stale"])
        link.close()
        self.assertTrue(all(item["stale"] for item in link.snapshot()["telemetry"].values()))
        self.assertFalse(link.snapshot()["link_fresh"])

    def test_unplug_stops_worker_and_explicit_reconnect_clears_old_evidence(self):
        link = self.link()
        self.connect(link)
        self.stream.feed(self.flight_packet())
        self.wait_for(lambda: link.snapshot()["flight_fresh"])
        self.stream.fail_read = True
        self.wait_for(lambda: self.stream.closed)
        snap = link.snapshot()
        self.assertEqual(snap["status"], "error")
        self.assertIn("unplugged", snap["detail"])
        self.assertFalse(snap["flight_fresh"])
        self.assertEqual(len(self.opens), 1)
        self.assertFalse(link.bind())
        self.stream.fail_read = False
        # Buffered telemetry from the old session must not survive reopen.
        self.stream.feed(self.flight_packet())
        self.connect(link)
        self.assertEqual(len(self.opens), 2)
        snap = link.snapshot()
        self.assertEqual(snap["telemetry"], {})
        self.assertEqual(snap["frames_rx"], 0)
        self.assertFalse(snap["bind_requested"])

    def test_short_write_stops_and_does_not_claim_transmitted_frame(self):
        link = self.link()
        self.stream.short_write = True
        link.connect()
        self.wait_for(lambda: self.stream.closed)
        self.assertEqual(link.snapshot()["status"], "error")
        self.assertEqual(link.snapshot()["frames_tx"], 0)

    def test_repeated_connect_cannot_create_two_workers(self):
        link = self.link()
        self.connect(link)
        for _ in range(20):
            link.connect()
        self.assertEqual(len(self.opens), 1)

    def test_expired_inbound_reply_cannot_trigger_bind(self):
        now = [10.0]
        link = self.link(clock=lambda: now[0])
        self.connect(link)
        self.stream.feed(self.flight_packet())
        self.wait_for(lambda: link.snapshot()["flight_fresh"])
        now[0] = 13.0
        self.assertFalse(link.bind())
        self.assertFalse(any(frame.type == crsf.TYPE_COMMAND for frame in self.stream.frames()))

    def test_repeated_key_during_bind_write_cannot_queue_another_command(self):
        link = self.link()
        self.connect(link)
        self.stream.feed(self.flight_packet())
        self.wait_for(lambda: link.snapshot()["flight_fresh"])
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original_write = self.stream.write
        def blocked_write(data):
            if data[2] == crsf.TYPE_COMMAND:
                entered.set()
                release.wait(timeout=0.2)
            return original_write(data)
        self.stream.write = blocked_write
        self.assertTrue(link.bind())
        self.assertTrue(entered.wait(timeout=1))
        self.assertFalse(link.bind())
        release.set()
        self.wait_for(lambda: link.snapshot()["bind_requested"])
        link.close()
        self.assertEqual(len([f for f in self.stream.frames() if f.type == crsf.TYPE_COMMAND]), 1)

    def test_malformed_module_info_and_timing_do_not_unlock_bind(self):
        link = self.link()
        self.connect(link)
        for kind, payload in ((0x29, b"\xea\xeeX"), (0x29, b"\xea\xeeELRS\0"),
                              (0x29, b"\xea\xee\0" + bytes(14)),
                              (0x3A, b"\xea\xee\x10"), (0x3A, b"\xea\xee\x11" + bytes(8))):
            self.stream.feed(crsf.encode_frame(kind, payload, crsf.ADDRESS_RADIO))
        self.wait_for(lambda: not self.stream.input)
        self.assertEqual(link.snapshot()["frames_rx"], 0)
        self.assertFalse(link.bind())
        self.stream.feed(crsf.encode_frame(0x3A, b"\xea\xee\x10" + bytes(8), crsf.ADDRESS_RADIO))
        self.wait_for(lambda: link.snapshot()["frames_rx"] == 1)
        self.assertTrue(link.bind())

    def test_invalid_configuration_is_rejected_before_io(self):
        for options in ({"port": ""}, {"port": "\0"}, {"baudrate": 115200}, {"baudrate": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                ElrsLink(**options)


if __name__ == "__main__":
    unittest.main()
