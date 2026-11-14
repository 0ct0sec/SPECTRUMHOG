# SPDX-License-Identifier: GPL-3.0-or-later
"""Analog-video streams preserve serial boundaries and validate line records."""
import binascii
import struct
import unittest
from unittest.mock import Mock

from hog.proto import C5Radio, HogError, HogProtocolError, HogTimeout, VfmLine


class VfmProtocolTests(unittest.TestCase):
    def radio(self, **options):
        radio = C5Radio(port="fake")
        radio.write_line = Mock()
        px = options.get("px", 96)
        std = options.get("std", 0)
        pol = {0: 0, 1: 2, 2: 1}[options.get("pol", 0)]
        sel = options.get("sel", 1)
        radio.read_line = Mock(return_value=f"OK VFM 20000000 2 {px} {std} {pol} {sel} 800000 8192")
        radio.vfm_start(**options)
        radio.write_line.reset_mock()
        return radio

    def record(self, line=23, flags=9, field=255, t16=0xFFFFFFFF, px=96):
        return struct.pack("<HBBI", line, flags, field, t16) + bytes([64, 213]) * (px // 2)

    def feed(self, radio, payload, *, n=1, px=96, status=3, crc=None):
        checksum = binascii.crc32(payload) if crc is None else crc
        radio.read_line = Mock(side_effect=[f"VFL 4294967295 1234 {n} {px} 42 {checksum:08x} -1500 700 {status}",
                                            "END VFM 1 2 42 0 1 1 0 stop"])
        radio.read_exact = Mock(return_value=payload)

    def test_start_requests_only_luminance_and_suppresses_nudges(self):
        # Preserve the generic default and verify the terminal's full-rate
        # discriminator request survives command encoding and header checks.
        for decimation, px in ((0, 96), (1, 256)):
            with self.subTest(D=decimation, px=px):
                radio = C5Radio(port="fake")
                radio.write_line = Mock()

                def reply(timeout=None):
                    self.assertFalse(radio.tickle)
                    return f"OK VFM 20000000 {decimation or 2} {px} 0 0 1 800000 8192"

                radio.read_line = reply
                header = radio.vfm_start(D=decimation, px=px)
                radio.write_line.assert_called_once_with(f"VFM 2 {decimation} {px} 0 0 1 800")
                self.assertEqual((header["D"], header["px"]), (decimation or 2, px))
                self.assertEqual(radio._stream_kind, "VFM")

    def test_decodes_header_luminance_and_wrapping_counters(self):
        radio = self.radio()
        payload = self.record()
        self.feed(radio, payload)
        blocks = list(radio.vfm_iter())
        self.assertEqual(len(blocks), 1)
        block = blocks[0]
        self.assertEqual((block.seq, block.t_us, block.px, block.gap), (0xFFFFFFFF, 1234, 96, 42))
        self.assertEqual((block.tip_khz, block.blank_khz, block.status), (-1500, 700, 3))
        self.assertEqual(block.lines, (VfmLine(23, 9, 255, 0xFFFFFFFF, payload[8:]),))
        self.assertTrue(radio.tickle)
        radio.read_exact.assert_called_once_with(104, None)

    def test_empty_blocks_still_report_lock_telemetry(self):
        radio = self.radio()
        self.feed(radio, b"", n=0, status=0)
        block = next(radio.vfm_iter())
        self.assertEqual(block.lines, ())
        self.assertEqual(block.status, 0)

    def test_unknown_line_before_vertical_lock_is_valid(self):
        radio = self.radio()
        self.feed(radio, self.record(line=0, flags=1), status=1)
        self.assertEqual(next(radio.vfm_iter()).lines[0].line, 0)

    def test_forced_ntsc_and_device_polarity(self):
        radio = self.radio(std=2, pol=1)
        self.feed(radio, self.record(line=524, flags=9 | 32 | 2), status=7)
        self.assertEqual(next(radio.vfm_iter()).lines[0].line, 524)

    def test_crc_failure_does_not_yield_pixels(self):
        radio = self.radio()
        self.feed(radio, self.record(), crc=0)
        with self.assertRaisesRegex(HogProtocolError, "CRC mismatch"):
            next(radio.vfm_iter())
        self.assertEqual(radio._stream_kind, "VFM")

    def test_bad_frame_headers_are_rejected_before_payload_read(self):
        headers = ["VFL", "boot restarted", "VFC 1 2 3 4 5 6 7", "VFL -1 0 1 96 0 0 0 0 3",
                   "VFL 4294967296 0 1 96 0 0 0 0 3", "VFL 1 -1 1 96 0 0 0 0 3",
                   "VFL 1 0 257 96 0 0 0 0 3", "VFL 1 0 -1 96 0 0 0 0 3",
                   "VFL 1 0 1 48 0 0 0 0 3", "VFL 1 0 1 96 -1 0 0 0 3",
                   "VFL 1 0 1 96 0 0 0 0 16", "VFL 1 0 1 96 0 0 2147483648 0 3"]
        for header in headers:
            with self.subTest(header=header):
                radio = self.radio()
                radio.read_line = Mock(return_value=header)
                radio.read_exact = Mock()
                with self.assertRaises(HogProtocolError):
                    next(radio.vfm_iter())
                radio.read_exact.assert_not_called()

    def test_impossible_line_numbers_and_flags_are_rejected(self):
        for line, flags in [(626, 9), (526, 9 | 32), (0, 9), (23, 1), (23, 137),
                            (0, 1 | 2), (23, 9 | 64), (23, 9 | 4)]:
            with self.subTest(line=line, flags=flags):
                radio = self.radio()
                self.feed(radio, self.record(line=line, flags=flags))
                with self.assertRaises(HogProtocolError):
                    next(radio.vfm_iter())

    def test_line_standard_must_match_forced_standard(self):
        radio = self.radio(std=2)
        self.feed(radio, self.record())
        with self.assertRaises(HogProtocolError):
            next(radio.vfm_iter())

    def test_block_status_can_follow_lines_that_lost_lock_at_block_end(self):
        radio = self.radio()
        self.feed(radio, self.record(), status=0)
        self.assertTrue(next(radio.vfm_iter()).lines[0].flags & 8)

    def test_full_line_and_vbi_are_allowed_when_requested(self):
        radio = self.radio(sel=2)
        self.feed(radio, self.record(line=1, flags=9 | 4 | 64))
        self.assertEqual(next(radio.vfm_iter()).lines[0].line, 1)

    def test_natural_end_requires_no_stop(self):
        radio = self.radio()
        radio.read_line = Mock(return_value="END VFM 0 1 0 0 0 0 0 stop")
        self.assertEqual(list(radio.vfm_iter()), [])
        self.assertTrue(radio.vfm_stop().startswith("END VFM"))
        radio.write_line.assert_not_called()

    def test_stop_drains_binary_frames_before_matching_end(self):
        radio = self.radio()
        self.feed(radio, self.record())
        self.assertTrue(radio.vfm_stop().startswith("END VFM"))
        radio.write_line.assert_called_once_with("STOP")
        self.assertTrue(radio.tickle)
        self.assertIsNone(radio._stream_kind)

    def test_stop_rejects_unknown_frames_and_other_stream_ends(self):
        for line in ("END", "END GFSK 0", "unknown", "VFC 1 2 3 4 5 6 7"):
            with self.subTest(line=line):
                radio = self.radio()
                radio.read_line = Mock(return_value=line)
                with self.assertRaises(HogProtocolError):
                    radio.vfm_stop()
                self.assertTrue(radio.tickle)
                self.assertIsNone(radio._stream_end)

    def test_empty_timeout_yields_to_controls_but_partial_header_does_not(self):
        radio = self.radio()
        radio.read_line = Mock(side_effect=HogTimeout("quiet"))
        on_idle = Mock(return_value=True)
        self.assertEqual(list(radio.vfm_iter(on_idle=on_idle)), [])
        on_idle.assert_called_once()
        radio._buf.extend(b"VFL 1")
        on_idle.reset_mock()
        with self.assertRaises(HogTimeout):
            next(radio.vfm_iter(on_idle=on_idle))
        on_idle.assert_not_called()

    def test_payload_timeout_cannot_be_treated_as_idle(self):
        radio = self.radio()
        self.feed(radio, self.record())
        radio.read_exact.side_effect = HogTimeout("partial payload")
        on_idle = Mock(return_value=True)
        with self.assertRaises(HogTimeout):
            next(radio.vfm_iter(on_idle=on_idle))
        on_idle.assert_not_called()

    def test_invalid_options_do_not_touch_radio(self):
        for options in ({"px": 15}, {"px": 257}, {"rate": 4}, {"std": 3}, {"pol": 3},
                        {"D": 3}, {"rate": 3, "D": 4}, {"sel": 4}, {"kbps": 851}, {"px": 96.0}):
            with self.subTest(options=options):
                radio = C5Radio(port="fake")
                radio.write_line = Mock()
                with self.assertRaises(HogError):
                    radio.vfm_start(**options)
                radio.write_line.assert_not_called()

    def test_bad_start_keeps_cleanup_available(self):
        for head in ("OK VFM", "OK VFM 20000000 2 48 0 0 1 800000 8192",
                     "OK VFM 10000000 1 96 0 0 1 800000 8192", HogTimeout("start")):
            with self.subTest(head=head):
                radio = C5Radio(port="fake")
                radio.write_line = Mock()
                radio.read_line = Mock(side_effect=[head, "END VFM 0 0 0 0 0 0 0 stop"])
                with self.assertRaises(HogError):
                    radio.vfm_start()
                self.assertFalse(radio.tickle)
                self.assertEqual(radio._stream_kind, "VFM")
                radio.vfm_stop()

    def test_rejected_start_restores_request_response_transport(self):
        radio = C5Radio(port="fake")
        radio.write_line = Mock()
        radio.read_line = Mock(return_value="ERR vfm_memory")
        with self.assertRaises(HogError):
            radio.vfm_start()
        self.assertTrue(radio.tickle)
        self.assertIsNone(radio._stream_kind)

    def test_source_selection_requires_capability_and_acknowledgment(self):
        radio = C5Radio(port="fake")
        radio.write_line = Mock()
        radio.read_line = Mock(return_value="OK")
        with self.assertRaises(HogError):
            radio.vfm_source(0)
        radio.info.caps.add("PARLIO")
        radio.vfm_source(0)
        radio.write_line.assert_called_once_with("VFMSRC 0")
        self.assertEqual(radio._vfm_source, 0)
        radio.read_line.return_value = "ERR bad"
        with self.assertRaises(HogError):
            radio.vfm_source(1)
        self.assertIsNone(radio._vfm_source)

    def test_dump_rate_and_parlio_scale_are_both_supported(self):
        for source, fin, decimation in ((0, 10_000_000, 1), (1, 20_000_000, 2)):
            with self.subTest(source=source):
                radio = C5Radio(port="fake")
                radio.info.caps.add("PARLIO")
                radio.write_line = Mock()
                radio.read_line = Mock(side_effect=["OK", f"OK VFM {fin} {decimation} 96 0 0 1 800000 8192"])
                radio.vfm_source(source)
                self.assertEqual(radio.vfm_start(rate=3)["fin"], fin)


if __name__ == "__main__":
    unittest.main()
