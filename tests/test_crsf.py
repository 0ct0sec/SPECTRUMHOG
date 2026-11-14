# SPDX-License-Identifier: GPL-3.0-or-later
"""Wire vectors, damaged streams, RC packing and independent telemetry age."""
import math
import random
import struct
import unittest

from hog import crsf


def frame(kind, payload):
    return crsf.Frame(crsf.ADDRESS_RADIO, kind, payload)


class WireTests(unittest.TestCase):
    def test_crc_known_check_and_published_command_vector(self):
        self.assertEqual(crsf.crc8(b"123456789"), 0xBC)
        # Published independent vector from the protocol working group:
        # github.com/crsf-wg/crsf/wiki/CRSF_FRAMETYPE_COMMAND
        model_select = bytes.fromhex("c8 08 32 ee ea 10 05 36 26 a0")
        self.assertEqual(crsf.crc8(model_select[2:-2], 0xBA), 0x26)
        self.assertEqual(crsf.crc8(model_select[2:-1]), 0xA0)
        self.assertEqual(crsf.Parser().feed(model_select),
                         [crsf.Frame(0xC8, 0x32, bytes.fromhex("ee ea 10 05 36 26"))])

    def test_bind_has_module_address_origin_and_both_crcs(self):
        self.assertEqual(crsf.bind_frame(), bytes.fromhex("ee 07 32 ee ea 10 01 14 eb"))
        wire = crsf.bind_frame()
        self.assertEqual(crsf.crc8(wire[2:-2], 0xBA), wire[-2])
        self.assertEqual(crsf.crc8(wire[2:-1]), wire[-1])

    def test_stream_all_fragment_boundaries_and_multiple_frames(self):
        one = crsf.encode_frame(crsf.TYPE_BATTERY, b"\0\x2a\0\x0c\0\0\x64\x50", 0xEA)
        two = crsf.encode_frame(crsf.TYPE_FLIGHT_MODE, b"ANGLE\0", 0xEA)
        expected = [frame(crsf.TYPE_BATTERY, one[3:-1]), frame(crsf.TYPE_FLIGHT_MODE, b"ANGLE\0")]
        stream = one + two
        for split in range(len(stream) + 1):
            with self.subTest(split=split):
                parser = crsf.Parser()
                self.assertEqual(parser.feed(stream[:split]) + parser.feed(stream[split:]), expected)
                self.assertEqual(parser.buffer, b"")

    def test_crc_failure_dropped_byte_and_bad_lengths_resynchronise(self):
        wire = crsf.encode_frame(crsf.TYPE_FLIGHT_MODE, b"ANGLE\0", 0xEA)
        corrupt = bytearray(wire)
        corrupt[-1] ^= 0xFF
        for garbage in (b"garbage\xff\xee\xff\xee\x01", bytes(corrupt), wire[:5] + wire[6:]):
            with self.subTest(garbage=garbage):
                parser = crsf.Parser()
                recovered = parser.feed(garbage + wire + b"\xff" * 64)
                self.assertIn(frame(crsf.TYPE_FLIGHT_MODE, b"ANGLE\0"), recovered)
                self.assertLess(len(parser.buffer), 64)
                self.assertGreater(parser.discarded_bytes, 0)
        parser = crsf.Parser()
        parser.feed(corrupt)
        self.assertEqual(parser.crc_errors, 1)

    def test_long_damaged_header_has_bounded_recovery(self):
        parser = crsf.Parser()
        wire = crsf.encode_frame(crsf.TYPE_FLIGHT_MODE, b"ACRO\0", 0xEA)
        parsed = parser.feed(b"\xea\x3e" + wire + b"\xff" * 64)
        self.assertIn(frame(crsf.TYPE_FLIGHT_MODE, b"ACRO\0"), parsed)
        self.assertLess(len(parser.buffer), 64)

    def test_frame_like_payload_does_not_preempt_containing_frame(self):
        nested = crsf.encode_frame(crsf.TYPE_FLIGHT_MODE, b"ANGLE\0", 0xEA)
        payload = b"\xee\xea" + nested + b"x" * 30
        outer = crsf.encode_frame(0x7B, payload, 0xEA)
        parser = crsf.Parser()
        self.assertEqual(parser.feed(outer[:-1]), [])
        self.assertEqual(parser.feed(outer[-1:]), [frame(0x7B, payload)])

    def test_noise_retains_bounded_memory_and_reset_discards_partial(self):
        parser = crsf.Parser()
        rng = random.Random(5)
        for _ in range(200):
            parser.feed(rng.randbytes(200))
            self.assertLess(len(parser.buffer), 64)
        parser.feed(b"\xea\x3e")
        parser.reset()
        self.assertEqual((parser.buffer, parser.crc_errors, parser.discarded_bytes), (b"", 0, 0))

    def test_frame_limits(self):
        wire = crsf.encode_frame(0x7B, b"x" * 60)
        self.assertEqual(len(wire), 64)
        self.assertEqual(crsf.Parser().feed(wire), [crsf.Frame(0xEE, 0x7B, b"x" * 60)])
        for args in ((0x7B, b"x" * 61), (-1, b""), (256, b""), (True, b"")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                crsf.encode_frame(*args)
        with self.assertRaises(ValueError):
            crsf.encode_frame(0x7B, address=256)

    def test_default_channels_and_independent_bit_unpacking(self):
        wire = crsf.channels_frame()
        self.assertEqual(wire[:3], bytes((0xEE, 24, 0x16)))
        bits = "".join(f"{byte:08b}"[::-1] for byte in wire[3:-1])
        channels = tuple(int(bits[i:i + 11][::-1], 2) for i in range(0, 176, 11))
        self.assertEqual(channels[:5], (992, 992, 172, 992, 172))
        self.assertEqual(channels[5:], (172,) * 11)
        self.assertEqual(crsf.unpack_channels(wire[3:-1]), channels)

    def test_channel_packing_boundaries_and_invalid_values(self):
        values = (0, 2047, 1, 1024, 2046, 172, 992, 1811) * 2
        self.assertEqual(crsf.unpack_channels(crsf.channels_frame(values)[3:-1]), values)
        for bad in ((0,) * 15, (0,) * 17, (-1,) * 16, (2048,) * 16, (1.0,) * 16, (True,) * 16):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                crsf.channels_frame(bad)
        with self.assertRaises(ValueError):
            crsf.unpack_channels(b"\0" * 21)

    def test_channel_destination_is_explicit_without_changing_module_default(self):
        module = crsf.channels_frame()
        for address in (crsf.ADDRESS_RADIO, 0xC8):
            trainer = crsf.channels_frame(address=address)
            self.assertEqual(trainer, bytes((address,)) + module[1:])
        self.assertEqual(module[0], crsf.ADDRESS_MODULE)
        for invalid in (-1, 256, True, 234.0):
            with self.subTest(address=invalid), self.assertRaises(ValueError):
                crsf.channels_frame(address=invalid)


class TelemetryTests(unittest.TestCase):
    def test_battery_units_capacity_and_signed_current(self):
        telemetry = crsf.Telemetry()
        payload = struct.pack(">hh", 42, -12) + bytes.fromhex("01 02 03") + bytes((65,))
        self.assertTrue(telemetry.update(frame(crsf.TYPE_BATTERY, payload), 0.0))
        self.assertEqual(telemetry.values, {"battery_voltage_v": 4.2, "battery_current_a": -1.2,
                                         "battery_used_mah": 66051, "battery_remaining_pct": 65})
        self.assertEqual(telemetry.last_flight_at, 0.0)
        self.assertIsNone(telemetry.last_link_at)
        self.assertEqual(telemetry.snapshot(1)["battery_voltage_v"],
                         {"value": 4.2, "age_s": 1, "stale": False, "source": "flight"})
        self.assertFalse(telemetry.update(frame(crsf.TYPE_BATTERY, payload + b"\x01"), 2))
        self.assertEqual(telemetry.last_flight_at, 0)

    def test_gps_signed_coordinates_altitude_and_attitude(self):
        telemetry = crsf.Telemetry()
        telemetry.update(frame(crsf.TYPE_GPS, struct.pack(">iiHHHB", -331234567, 1511234567, 123, 12345, 975, 12)), 1)
        self.assertAlmostEqual(telemetry.values["latitude_deg"], -33.1234567)
        self.assertAlmostEqual(telemetry.values["longitude_deg"], 151.1234567)
        self.assertEqual(telemetry.values["ground_speed_kmh"], 12.3)
        self.assertEqual(telemetry.values["heading_deg"], 123.45)
        self.assertEqual(telemetry.values["gps_altitude_m"], -25)
        self.assertEqual(telemetry.values["satellites"], 12)
        telemetry.update(frame(crsf.TYPE_ATTITUDE, struct.pack(">hhh", -10000, 5000, 31415)), 2)
        self.assertAlmostEqual(telemetry.values["pitch_deg"], math.degrees(-1))
        self.assertAlmostEqual(telemetry.values["roll_deg"], math.degrees(0.5))
        self.assertAlmostEqual(telemetry.values["yaw_deg"], math.degrees(3.1415))

    def test_link_does_not_refresh_flight_or_other_field_age(self):
        telemetry = crsf.Telemetry()
        telemetry.update(frame(crsf.TYPE_BATTERY, b"\0\x28\0\0\0\0\0\x50"), 1)
        payload = struct.pack(">BBBbBBBBBb", 70, 72, 99, -5, 1, 13, 7, 80, 90, -8)
        telemetry.update(frame(crsf.TYPE_LINK, payload + b"future"), 9)
        telemetry.update(frame(crsf.TYPE_FLIGHT_MODE, b"ANGLE\0"), 9)
        snap = telemetry.snapshot(10)
        self.assertTrue(snap["battery_voltage_v"]["stale"])
        self.assertEqual(snap["battery_voltage_v"]["age_s"], 9)
        self.assertFalse(snap["flight_mode"]["stale"])
        self.assertEqual(snap["uplink_rssi1_dbm"]["value"], -70)
        self.assertEqual(snap["uplink_snr_db"]["value"], -5)
        self.assertEqual(snap["rf_mode"]["value"], 13)
        self.assertEqual(snap["tx_power_mw"]["value"], 250)
        self.assertEqual(snap["downlink_snr_db"]["value"], -8)
        self.assertEqual(snap["uplink_lq_pct"]["source"], "link")
        telemetry.update(frame(crsf.TYPE_LINK, payload), 11)
        self.assertEqual((telemetry.last_flight_at, telemetry.last_link_at), (9, 11))

    def test_unknown_power_does_not_invent_a_value(self):
        telemetry = crsf.Telemetry()
        telemetry.update(frame(crsf.TYPE_LINK, bytes((70, 0, 98, 0, 0, 255, 255, 80, 96, 0))), 1)
        self.assertIsNone(telemetry.values["tx_power_mw"])
        self.assertEqual(telemetry.values["rf_mode"], 255)

    def test_truncated_invalid_unknown_echoes_never_refresh_telemetry(self):
        telemetry = crsf.Telemetry()
        invalid = [frame(kind, b"") for kind in (crsf.TYPE_BATTERY, crsf.TYPE_GPS, crsf.TYPE_LINK,
                                                crsf.TYPE_ATTITUDE, crsf.TYPE_FLIGHT_MODE, 0x77)]
        invalid += [frame(crsf.TYPE_FLIGHT_MODE, b"ANGLE"), frame(crsf.TYPE_FLIGHT_MODE, b"\0"),
                    frame(crsf.TYPE_BATTERY, b"\0\x28\0\0\0\0\0\xff"),
                    frame(crsf.TYPE_GPS, struct.pack(">iiHHHB", 910000000, 0, 0, 0, 1000, 1)),
                    frame(crsf.TYPE_ATTITUDE, struct.pack(">hhh", 32000, 0, 0)),
                    frame(crsf.TYPE_LINK, bytes((70, 0, 255, 0, 0, 0, 0, 80, 100, 0)))]
        invalid += crsf.Parser().feed(crsf.channels_frame() + crsf.bind_frame())
        for item in invalid:
            with self.subTest(item=item):
                self.assertFalse(telemetry.update(item, 1))
        self.assertEqual(telemetry.snapshot(1), {})
        self.assertIsNone(telemetry.last_flight_at)
        self.assertIsNone(telemetry.last_link_at)

    def test_mode_text_is_terminal_safe_without_inferring_arm_state(self):
        telemetry = crsf.Telemetry()
        telemetry.update(frame(crsf.TYPE_FLIGHT_MODE, b"\x1b[31mACRO\xff\0"), 1)
        self.assertEqual(telemetry.values["flight_mode"], "?[31mACRO?")
        self.assertNotIn("armed", telemetry.values)

    def test_timestamp_boundaries_do_not_make_old_data_fresh(self):
        telemetry = crsf.Telemetry()
        mode = frame(crsf.TYPE_FLIGHT_MODE, b"ANGLE\0")
        telemetry.update(mode, 10)
        self.assertFalse(telemetry.update(frame(crsf.TYPE_FLIGHT_MODE, b"OLD\0"), 9))
        self.assertEqual(telemetry.values["flight_mode"], "ANGLE")
        self.assertTrue(telemetry.snapshot(13)["flight_mode"]["stale"])
        self.assertTrue(telemetry.snapshot(9)["flight_mode"]["stale"])
        for bad in (math.nan, math.inf, -1):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                telemetry.update(mode, bad)
        for bad in (math.nan, math.inf, 0, -1):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                telemetry.snapshot(11, stale_after=bad)


if __name__ == "__main__":
    unittest.main()
