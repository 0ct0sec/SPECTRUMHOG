# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic air interfaces through the AIO signed I/Q boundary. No radio."""
import json
import shutil
import unittest
from unittest.mock import patch

import numpy as np

from hog import packet_radio as radio, packets
from hog.proto import HogError


def address(call, flags):
    return bytes(c << 1 for c in call.ljust(6).encode()) + bytes([flags])


APRS = (address("APRS", 0xe0) + address("N0CALL", 0x62) + address("WIDE1", 0x63)
        + b"\x03\xf0!4903.50N/07201.75W-Test station")
# Class A position report at 48 N, 3 W, 12.3 knots, heading unavailable.
AIS = (f"{1:06b}00{123456789:030b}" + "0" * 12 + f"{123:010b}1"
       + f"{(1 << 28) - 1800000:028b}{28800000:027b}{456:012b}" + "1" * 9 + "0" * 31)
AIS = int(AIS, 2).to_bytes(21, "big")


def message(kind, size, fields):
    bits = list(f"{kind:06b}00{123456789:030b}".ljust(size, "0"))
    for pos, value in fields:
        bits[pos:pos + len(value)] = value
    return int("".join(bits), 2).to_bytes(size // 8, "big")


def symbols(payload, aprs, corrupt=False):
    # Independent reflected X.25 reference, least significant bit first.
    crc = 65535
    for byte in payload:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8408 if crc & 1 else 0)
    frame = payload + (65535 ^ crc ^ int(corrupt)).to_bytes(2, "little")
    body = "".join(f"{byte:08b}"[::-1] for byte in frame).replace("11111", "111110")
    flag = "01111110"
    bits = (flag * 10 if aprs else "01" * 12 + flag) + body + flag + "01010101"
    return np.cumprod([1 if b == "1" else -1 for b in bits])


def signal(payload, offset, aprs=False, corrupt=False):
    levels = symbols(payload, aprs, corrupt)
    if aprs:
        tones = np.repeat(np.where(levels > 0, 1200, 2200), 2000)
        deviation = 2500 * np.sin(np.cumsum(tones) * (2 * np.pi / 2400000))
    else:
        # GMSK with BT=0.4. Shape at 10 samples per bit before interpolation.
        pulse = np.exp(-2 * (np.pi * 0.4 * np.arange(-20, 21) / 10) ** 2 / np.log(2))
        shaped = np.convolve(np.repeat(levels, 10), pulse / pulse.sum(), mode="same")
        deviation = 2400 * np.interp(np.arange(len(levels) * 250) / 25, np.arange(len(shaped)), shaped)
    phase = np.cumsum(250000 + offset + deviation) * (2 * np.pi / 2400000)
    return np.pad(44 * np.exp(1j * phase), (3377, 4000))


def signed(samples):
    pairs = samples.astype(np.complex64).view(np.float32)
    pairs += np.random.default_rng(42).normal(0, 5, len(pairs))
    return np.rint(pairs).clip(-128, 127).astype(np.int8).tobytes()


def decode(mhz, iq):
    decoder = radio.Decoder(mhz)
    try:
        # Cross filter phases, symbols, flag sequences and USB block boundaries.
        return [row for i in range(0, len(iq), 55142) for row in decoder.feed(iq[i:i + 55142])]
    finally:
        decoder.close()


class PacketTests(unittest.TestCase):
    def test_aprs_iq_position_path_and_frequency_error(self):
        iq = signed(signal(APRS, 1100, True))
        self.assertEqual(decode(144.8, iq), ["AX.25  N0CALL-1>APRS,WIDE1-1  49.05833N 72.02917W Test station"])
        self.assertEqual(decode(144.8, iq + iq), decode(144.8, iq) * 2)
        self.assertEqual(decode(144.8, signed(signal(APRS, 0, True, True))), [])

    def test_ais_channels_coexist_without_phase_duplicates(self):
        both = signal(AIS, -25000 + 1250) + signal(AIS, 25000 - 1250)
        suffix = "  123456789  type 1  48.00000,-3.00000  12.3 kn  COG 45.6 deg"
        self.assertCountEqual(decode(161.975, signed(both)), ["AIS A" + suffix, "AIS B" + suffix])
        self.assertEqual(decode(162.025, signed(signal(AIS, 25000, corrupt=True))), [])
        self.assertEqual(decode(162.0, signed(signal(AIS, 0))), [])

    def test_ais_reception_order_is_independent_of_read_boundaries(self):
        # All three reports fit in one 100 ms AIO read. The second A is a
        # real repeat, and must be the newest row even when B is decoded last.
        a, b = signal(AIS, -25000), signal(AIS, 25000)
        iq = signed(np.concatenate((a, b, a)))
        decoder = radio.Decoder(162)
        self.addCleanup(decoder.close)
        rows = decoder.feed(iq)
        self.assertEqual([row[:5] for row in rows], ["AIS A", "AIS B", "AIS A"])
        self.assertEqual(rows, decode(162, iq))

    def test_no_packet_can_bridge_a_stream_gap(self):
        iq = signed(signal(AIS, -25000))
        cut = len(iq) // 4 * 2
        self.assertEqual(decode(162, iq[:cut]) + decode(162, iq[cut:]), [])
        self.assertEqual(decode(162, signed(np.zeros(240000))), [])

    def test_invalid_stuffing_crc_and_unterminated_frames(self):
        for bits in (b"\1" * 60, b"\0" * 64, b"\0" * 59 + b"\1" * 5):
            self.assertIsNone(radio._frame(bits))
        hdlc = radio._HDLC(5, (0,))
        for _ in range(10):
            self.assertEqual(hdlc.process(np.zeros(5000)), [])
        self.assertLessEqual(max(map(len, hdlc.tails.values())), radio._MAX_BITS + 15)

    def test_ax25_control_address_and_untrusted_text(self):
        for invalid in (APRS[:15], APRS.replace(b"\x03\xf0", b"\x03\xcf"),
                        bytes([APRS[0] | 1]) + APRS[1:], address("TEST", 0x61) + b"\x03\xf0Hi"):
            self.assertIsNone(packets.ax25(invalid))
        self.assertTrue(packets.ax25(APRS[:23] + b">ok\x1b[2J\r").endswith(">ok?[2J"))
        self.assertIn("!9972.50N", packets.ax25(APRS.replace(b"4903", b"9972")))

    def test_compressed_aprs_positions_and_timestamp(self):
        # Published position and motion example in APRS 1.0.1, chapter 9.
        report = APRS[:23] + b"@152355z/5L!!<*e7>7P[Test"
        self.assertEqual(decode(144.39, signed(signal(report, 0, True))),
                         ["AX.25  N0CALL-1>APRS,WIDE1-1  152355z 49.50000N 72.75000W course 88 deg 36.2 kn Test"])
        for extra, expected in ((b">   ", "72.75000W"), (b">S]1", "10005 ft"),
                                (b">{?[", "range 20.1 mi"), (b"_7P[", "wind 88 deg 36.2 kn")):
            self.assertTrue(packets.ax25(APRS[:23] + b"=/5L!!<*e7" + extra).endswith(expected))
        for data in (b"!/5L!!", b"!/5L!!<*e~>7P[", b"!/{{{{<*e7>7P[", b"@badtime/5L!!<*e7>7P["):
            self.assertTrue(packets.ax25(APRS[:23] + data).endswith(data.decode()))
        self.assertIn("152355z 49.05833N", packets.ax25(APRS.replace(b"!", b"/152355z")))

    def test_ais_station_binary_headers_acknowledgements_and_slots(self):
        fix = [(61, f"{9:05b}{42:06b}{5:06b}"), (79, f"{1200000:028b}{(1<<27)-600000:027b}")]
        station = message(4, 168, fix)
        self.assertIn("base station  -1.00000,2.00000  09:42:05 UTC", packets.ais(station))
        self.assertNotIn("24:00", packets.ais(message(11, 168, [(61, "11000")])))
        dest, app = f"{987654321:030b}", f"{200:010b}{10:06b}"
        self.assertIn("binary to 987654321  DAC/FID 200/10", packets.ais(message(6, 96, [(40, dest), (72, app)])))
        self.assertIn("binary broadcast  DAC/FID 200/10", packets.ais(message(8, 64, [(40, app)])))
        ack = message(7, 104, [(40, dest), (72, f"{123:030b}")])
        self.assertIn("ACK 987654321, 000000123", decode(162, signed(signal(ack, 25000)))[0])
        self.assertIn("ACK 987654321", packets.ais(message(13, 72, [(40, dest)])))
        slots = message(20, 104, [(40, f"{55:012b}0010"), (70, f"{101:012b}0011")])
        self.assertIn("reserved slots 2 at +55, 3 at +101", packets.ais(slots))
        for invalid in (station[:-1], ack[:-1], slots[:-1], message(6, 80, []), message(8, 48, [])):
            self.assertIsNone(packets.ais(invalid))

    def test_ais_static_text_and_unavailable_fields(self):
        def text(value):
            return "".join(f"{ord(c) & 63:06b}" for c in value)

        static = message(5, 424, [(70, text("TEST")), (112, text("BLUE PIG")), (302, text("PORT"))])
        self.assertEqual(packets.ais(static), "123456789  type 5  BLUE PIG  TEST  to PORT")
        self.assertIn("HOG", packets.ais(message(24, 160, [(40, text("HOG"))])))
        self.assertIn("PIG", packets.ais(message(24, 168, [(38, "01"), (90, text("PIG"))])))
        self.assertIn("TEST", packets.ais(message(14, 64, [(40, text("TEST"))])))
        empty = [(46, "1" * 10), (57, f"{181*600000:028b}{91*600000:027b}{3600:012b}")]
        self.assertEqual(packets.ais(message(18, 168, empty)), "123456789  type 18")
        self.assertIn("HOG", packets.ais(message(19, 312, empty + [(143, text("HOG"))])))
        for invalid in (b"", AIS[:-1], static[:-1], message(24, 168, [(38, "11")]), bytes(21)):
            self.assertIsNone(packets.ais(invalid))

    def test_weather_helper_is_optional_and_json_is_bounded(self):
        with patch("shutil.which", return_value=None):
            with self.assertRaisesRegex(HogError, "Install rtl-433"):
                radio.Decoder(433.92)
            radio.Decoder(144.8).close()
        with patch("shutil.which", return_value="rtl_433"):
            decoder = radio._Sensors(868.3, None)
        self.assertIn("cu8:-", decoder.command())
        self.assertIn("/dev/null", decoder.command())
        self.assertIn("868300000", decoder.command())
        for line in (b"", b"bad", b"{}", b"[]", b'{"model":"TEST","x":NaN}', b'{"model":"T","x":[]}'):
            decoder.consume(line)
        self.assertFalse(decoder.reports)
        decoder.consume(json.dumps(dict(model="TH\n1", temperature_C=-3.2, humidity=45, time=0)))
        self.assertEqual(decoder.reports.pop(), "TH?1  temperature_C=-3.2  humidity=45")

    @unittest.skipUnless(shutil.which("rtl_433"), "install rtl-433 for the native weather check")
    def test_nexus_temperature_and_humidity_through_real_rtl433_pipe(self):
        # Nexus TH, 36 bits. 500 us pulses, 1 or 2 ms data gaps and 4 ms sync.
        word = f"{0x5a8000f00 | (215 << 12) | 56:036b}"
        pattern = [1] + [0] * 8
        for bit in word:
            pattern.extend([1] + [0] * (4 if bit == "1" else 2))
        envelope = np.repeat([0] * 64 + pattern * 6 + [1] + [0] * 100, 1200)
        carrier = 80 * np.exp(2j * np.pi * 250000 * np.arange(len(envelope)) / 2400000)
        iq = signed(carrier * envelope)
        decoder = radio.Decoder(433.92)
        try:
            rows = []
            for offset in range(0, len(iq), 480000):
                rows.extend(decoder.feed(iq[offset:offset + 480000]))
            for _ in range(10):
                rows.extend(decoder.feed(bytes(480000)))
                if rows:
                    break
            self.assertTrue(any("Nexus" in row and "temperature_C=21.5" in row and "humidity=56" in row
                                for row in rows), rows)
        finally:
            decoder.close()
