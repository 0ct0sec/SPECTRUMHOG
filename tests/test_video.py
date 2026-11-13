# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Host video assembly: sync evidence, sparse pictures and wire-clock wraps."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from hog.video import CHANNELS, MAX_WIDTH, STALE_SECONDS, VideoDecoder, channel_label, next_channel, scan_order


def line(number, value=139, flags=9, field=0, t16=None, px=16):
    return SimpleNamespace(line=number, flags=flags, field=field,
                           t16=number * 1024 if t16 is None else t16,
                           pixels=bytes([value]) * px)


def block(seq=0, lines=None, status=3, gap=0, px=16, t_us=1000):
    return SimpleNamespace(seq=seq, t_us=t_us, px=px, gap=gap,
                           tip_khz=-1000, blank_khz=1500, status=status,
                           lines=tuple(line(n) for n in range(23, 39)) if lines is None else tuple(lines))


class VideoTests(unittest.TestCase):
    def test_pal_picture_needs_measured_horizontal_and_vertical_sync(self):
        decoder = VideoDecoder()
        snap = decoder.update(block(lines=[]), 10)
        self.assertFalse(snap.locked)
        self.assertIsNone(snap.image)
        snap = decoder.update(block(1, [line(n, flags=8) for n in range(23, 39)]), 10.01)
        self.assertFalse(snap.locked, "flywheel lines cannot establish a video signal")
        snap = decoder.update(block(2, [line(n, t16=50000 + n * 1024) for n in range(23, 39)]), 10.02)
        self.assertTrue(snap.locked)
        self.assertEqual(snap.standard, "PAL")
        self.assertEqual(snap.image.shape, (288, 16))
        self.assertEqual(snap.image.dtype, np.uint8)
        self.assertAlmostEqual(snap.coverage, 16 / 288)
        self.assertEqual(snap.lines, 32)
        self.assertEqual(snap.fields, 1)
        self.assertEqual((snap.tip_khz, snap.blank_khz), (-1000, 1500))

    def test_black_white_and_clipping_map_composite_codes_to_grayscale(self):
        rows = [line(n, 64 if n == 23 else 213 if n == 24 else 0 if n == 25 else 255)
                for n in range(23, 31)]
        snap = VideoDecoder().update(block(lines=rows), 1)
        self.assertEqual(snap.image[:4, 0].tolist(), [0, 255, 0, 255])
        self.assertFalse(snap.image.flags.writeable)

    def test_all_composite_codes_preserve_grayscale_levels(self):
        rows = [line(n, px=256) for n in range(23, 31)]
        for row in rows:
            row.pixels = bytes(range(256))
        snap = VideoDecoder().update(block(lines=rows, px=256), 1)
        expected = np.array([max(0, min(255, int((value - 64) * 255 / 149)))
                             for value in range(256)], dtype=np.uint8)
        np.testing.assert_array_equal(snap.image[0], expected)

    def test_sync_progress_counts_fresh_distinct_measured_rows_before_lock(self):
        decoder = VideoDecoder()
        rows = [line(23), line(23, t16=25000), line(24, t16=26000),
                line(25, flags=8, t16=27000)]
        snap = decoder.update(block(lines=rows), 1)
        self.assertEqual(snap.sync_rows, 2)
        self.assertFalse(snap.locked)
        self.assertEqual(snap.coverage, 0)
        fresh = [line(n, t16=100000 + n * 1024) for n in range(25, 31)]
        snap = decoder.update(block(1, fresh), 1.4)
        self.assertEqual(snap.sync_rows, 8)
        self.assertTrue(snap.locked)
        self.assertAlmostEqual(snap.sync_expires_at, 1.6)
        snap = decoder.snapshot(1.7)
        self.assertEqual(snap.sync_rows, 6)
        self.assertFalse(snap.locked)
        self.assertEqual(snap.sync_expires_at, 0)
        self.assertEqual(decoder.snapshot(2.1).sync_rows, 0)

    def test_sync_deadline_uses_eighth_newest_distinct_row(self):
        decoder = VideoDecoder()
        decoder.update(block(lines=[line(n) for n in range(23, 31)]), 1)
        recent = [line(n, t16=100000 + n * 1024) for n in range(31, 39)]
        snap = decoder.update(block(1, recent), 1.4)
        self.assertEqual(snap.sync_rows, 16)
        self.assertAlmostEqual(snap.sync_expires_at, 2.0)
        snap = decoder.snapshot(1.7)
        self.assertTrue(snap.locked, "eight newer rows outlast the older sync evidence")
        self.assertEqual(snap.sync_rows, 8)
        self.assertAlmostEqual(snap.sync_expires_at, 2.0)
        self.assertFalse(decoder.snapshot(2.0).locked)

    def test_ntsc_second_field_and_pal_second_field_map_to_bob_rows(self):
        for status, first, second, height, ntsc in ((3, 23, 336, 288, 0), (7, 22, 285, 240, 32)):
            with self.subTest(status=status):
                decoder = VideoDecoder()
                decoder.update(block(lines=[line(n, 64, flags=9 | ntsc) for n in range(first, first + 8)], status=status), 1)
                snap = decoder.update(block(1, [line(n, 213, flags=11 | ntsc, field=1) for n in range(second, second + 8)], status=status), 1.04)
                self.assertEqual(snap.image.shape, (height, 16))
                self.assertTrue(np.all(snap.image[:8] == 255))
                self.assertEqual((snap.fields, snap.frames), (2, 1))

    def test_native_raster_keeps_both_field_parities_at_maximum_width(self):
        for status, first, second, height, ntsc in ((3, 23, 336, 576, 0), (7, 22, 285, 480, 32)):
            with self.subTest(standard=status):
                decoder = VideoDecoder()
                decoder.update(block(lines=[line(n, 64, flags=9 | ntsc, px=MAX_WIDTH)
                                            for n in range(first, first + 8)],
                                     status=status, px=MAX_WIDTH), 1)
                snap = decoder.update(block(1, [line(n, 213, flags=11 | ntsc, field=1, px=MAX_WIDTH)
                                                 for n in range(second, second + 8)],
                                            status=status, px=MAX_WIDTH), 1.04)
                self.assertEqual(snap.native_image.shape, (height, MAX_WIDTH))
                np.testing.assert_array_equal(snap.native_image[:16:2], 0)
                np.testing.assert_array_equal(snap.native_image[1:16:2], 255)
                self.assertTrue(snap.native_rows[:16].all())
                self.assertFalse(snap.native_rows[16:].any())
                self.assertFalse(snap.native_image[16:].any(), "missing rows must not be interpolated")
                self.assertAlmostEqual(snap.native_coverage, 16 / height)
                self.assertFalse(snap.native_image.flags.writeable)
                self.assertFalse(snap.native_rows.flags.writeable)
                self.assertFalse(snap.native_row_times.flags.writeable)
                np.testing.assert_array_equal(snap.native_row_times[:16:2], 1)
                np.testing.assert_array_equal(snap.native_row_times[1:16:2], 1.04)
                self.assertTrue(np.isneginf(snap.native_row_times[16:]).all())

    def test_native_rows_expire_independently_of_other_field(self):
        decoder = VideoDecoder()
        first = decoder.update(block(lines=[line(n, 213) for n in range(23, 31)]), 1)
        decoder.update(block(1, [line(n, 139, flags=11, field=1) for n in range(336, 344)]), 1.5)
        decoder.snapshot(1.59)  # Prime a cache immediately before field 1 expires.
        snap = decoder.snapshot(1.601)
        self.assertTrue(snap.locked, "field 2 still has eight fresh measured rows")
        self.assertFalse(snap.native_rows[::2].any())
        self.assertEqual(snap.native_rows[1::2].sum(), 8)
        self.assertFalse(snap.native_image[::2].any())
        self.assertEqual(snap.native_coverage, 8 / 576)
        self.assertTrue(first.native_rows[:16:2].all(), "earlier snapshots remain detached")
        self.assertTrue((first.native_image[:16:2] == 255).all())
        self.assertTrue((first.native_row_times[:16:2] == 1).all())
        stale = decoder.snapshot(2.2)
        self.assertIsNone(stale.native_image)
        self.assertIsNone(stale.native_rows)
        self.assertIsNone(stale.native_row_times)
        self.assertEqual(stale.native_coverage, 0)

    def test_native_picture_and_mask_share_preview_render_limit(self):
        decoder = VideoDecoder()
        first = decoder.update(block(), 1)
        rows = [line(n, 213, flags=11, field=1) for n in range(336, 344)]
        cached = decoder.update(block(1, rows), 1.001)
        self.assertIs(cached.native_image, first.native_image)
        self.assertIs(cached.native_rows, first.native_rows)
        self.assertIs(cached.native_row_times, first.native_row_times)
        self.assertEqual(cached.native_coverage, cached.native_rows.mean())
        current = decoder.snapshot(1.04)
        self.assertIsNot(current.native_image, first.native_image)
        self.assertEqual(current.native_rows.sum(), 24)
        self.assertEqual(current.native_coverage, 24 / 576)
        self.assertFalse(first.native_rows[1::2].any())

    def test_native_format_change_and_restart_discard_old_fields(self):
        for initial_seq, changed in ((0, block(1, [line(22, flags=41)], status=7)),
                                     (0, block(1, [line(23, px=256)], px=256)),
                                     (5, block(0, [line(23)]))):
            with self.subTest(block=changed):
                decoder = VideoDecoder()
                decoder.update(block(initial_seq), 1)
                snap = decoder.update(changed, 1.04)
                self.assertFalse(snap.locked)
                self.assertIsNone(snap.native_image)
                self.assertIsNone(snap.native_rows)
                self.assertEqual(snap.native_coverage, 0)

    def test_invalid_and_blanking_lines_do_not_create_picture_or_lock(self):
        rows = [line(n, flags=9 | 4) for n in range(23, 39)]
        rows += [line(n, flags=9 | 64) for n in range(39, 55)]
        rows += [line(n, flags=9 | 32) for n in range(55, 71)]
        rows += [line(n, flags=1) for n in range(71, 87)]
        rows += [line(n, flags=11) for n in range(87, 103)]  # FIELD2 requires its own line range
        rows += [line(0), line(625), line(23, px=15), line(24, field=256)]
        snap = VideoDecoder().update(block(lines=rows), 1)
        self.assertEqual(snap.lines, 0)
        self.assertFalse(snap.locked)
        self.assertIsNone(snap.image)

    def test_stale_sync_and_image_expire_even_with_flywheel_or_empty_blocks(self):
        decoder = VideoDecoder()
        first = decoder.update(block(), 1)
        self.assertTrue(first.locked)
        flywheel = [line(n, flags=8, t16=100000 + n * 1024) for n in range(23, 39)]
        snap = decoder.update(block(1, flywheel), 1.5)
        self.assertTrue(snap.locked)
        snap = decoder.update(block(2, []), 1 + STALE_SECONDS + .001)
        self.assertFalse(snap.locked)
        self.assertIsNone(snap.image)
        self.assertEqual(snap.coverage, 0)
        self.assertEqual(snap.last_sync_at, 1)
        self.assertFalse(decoder.snapshot(2).locked)
        self.assertIsNotNone(first.image, "published snapshots must remain detached")

    def test_device_unlock_discards_old_evidence_before_reacquisition(self):
        decoder = VideoDecoder()
        decoder.update(block(), 1)
        unlocked = decoder.update(block(1, [], status=1), 1.01)
        self.assertFalse(unlocked.locked)
        self.assertEqual(unlocked.standard, "")
        snap = decoder.update(block(2, [line(23)]), 1.02)
        self.assertFalse(snap.locked, "one new sync must not revive an old picture")

    def test_idle_header_does_not_classify_noise_as_pal_or_ntsc(self):
        for status in (0, 1, 4, 5):
            with self.subTest(status=status):
                snap = VideoDecoder().update(block(lines=[], status=status), 1)
                self.assertEqual(snap.standard, "")
                self.assertFalse(snap.locked)

    def test_standard_change_clears_pal_rows(self):
        decoder = VideoDecoder()
        old = decoder.update(block(), 1)
        snap = decoder.update(block(1, [line(22, flags=41)], status=7), 1.01)
        self.assertFalse(snap.locked)
        self.assertIsNone(snap.image)
        self.assertEqual(snap.standard, "NTSC")
        self.assertEqual(old.image.shape, (288, 16))

    def test_wire_timestamp_and_field_counter_wrap_keep_forward_lines(self):
        decoder = VideoDecoder()
        rows = [line(n, field=255, t16=(0xffffe000 + (n - 23) * 1024) & 0xffffffff) for n in range(23, 39)]
        decoder.update(block(lines=rows), 1)
        rows2 = [line(n, flags=11, field=0, t16=20000 + (n - 336) * 1024) for n in range(336, 344)]
        snap = decoder.update(block(1, rows2), 1.02)
        self.assertTrue(snap.locked)
        self.assertEqual((snap.lines, snap.fields, snap.frames), (24, 2, 1))

    def test_duplicate_and_backward_line_timestamps_do_not_renew_lock(self):
        decoder = VideoDecoder()
        decoder.update(block(), 1)
        snap = decoder.update(block(1), 2)
        self.assertFalse(snap.locked)
        self.assertEqual(snap.lines, 16)

    def test_block_clock_recovers_after_long_signal_gaps_and_multiple_wraps(self):
        decoder = VideoDecoder()
        for seq, seconds in enumerate((1, 151, 301, 901)):
            with self.subTest(seconds=seconds):
                rows = [line(23 + i, field=seq, t16=(seconds * 16_000_000 + i * 1024) & 0xffffffff)
                        for i in range(8)]
                snap = decoder.update(block(seq, rows, t_us=seconds * 1_000_000), seconds)
                self.assertTrue(snap.locked)
                self.assertEqual(snap.lines, (seq + 1) * 8)

    def test_stale_line_clocks_cannot_renew_sync_after_a_long_gap(self):
        for seconds in (151, 267, 301):
            with self.subTest(seconds=seconds):
                decoder = VideoDecoder()
                rows = [line(23 + i, t16=16_000_000 + i * 1024) for i in range(8)]
                decoder.update(block(lines=rows, t_us=1_000_000), 1)
                duplicate = decoder.update(block(1, rows, t_us=seconds * 1_000_000), seconds)
                self.assertFalse(duplicate.locked)
                self.assertEqual(duplicate.lines, 8)
                backward = [line(23 + i, t16=15_900_000 + i * 1024) for i in range(8)]
                snap = decoder.update(block(2, backward, t_us=seconds * 1_000_000), seconds)
                self.assertFalse(snap.locked)
                self.assertEqual(snap.lines, 8)

    def test_demo_line_clock_matches_block_clock_after_app_has_been_idle(self):
        from hog.demo import DemoRadio

        radio = DemoRadio()
        radio.t0 = 0
        radio.set_freq(5878)
        radio.vfm_start()
        decoder = VideoDecoder()
        with patch("hog.demo.time.monotonic", return_value=300), patch("hog.demo.time.sleep"):
            stream = radio.vfm_iter()
            for i in range(2):
                incoming = next(stream)
                self.assertEqual(incoming.t_us, 300_000_000 + i * 20000)
                snap = decoder.update(incoming, 300 + i * .02)
                self.assertTrue(snap.locked)
            radio.vfm_stop()
            stream.close()

    def test_packet_sequence_wrap_gaps_duplicates_and_restart(self):
        decoder = VideoDecoder()
        decoder.update(block(0xffffffff, gap=12), 1)
        decoder.update(block(0, [], gap=20), 1.1)
        snap = decoder.update(block(3, [], gap=30), 1.2)
        self.assertEqual(snap.seq_drops, 2)
        self.assertEqual(snap.input_gaps, 62)
        same = decoder.update(block(3, gap=100), 1.3)
        self.assertEqual(same.input_gaps, 62)
        snap = decoder.update(block(0, [line(23)]), 1.4)
        self.assertFalse(snap.locked)

    def test_sparse_rows_fill_nearest_without_inflating_coverage(self):
        rows = [line(n, 64) for n in range(23, 27)] + [line(n, 213) for n in range(307, 311)]
        snap = VideoDecoder().update(block(lines=rows), 1)
        self.assertEqual(snap.coverage, 8 / 288)
        self.assertEqual(snap.image[100, 0], 0)
        self.assertEqual(snap.image[200, 0], 255)

    def test_rates_decay_on_quiet_receiver(self):
        decoder = VideoDecoder()
        snap = decoder.update(block(), 1)
        self.assertGreater(snap.lines_per_s, 0)
        snap = decoder.snapshot(2.1)
        self.assertEqual((snap.lines_per_s, snap.frames_per_s), (0, 0))

    def test_preview_render_is_capped_but_metadata_is_current(self):
        decoder = VideoDecoder()
        first = decoder.update(block(), 1)
        rows = [line(n, 213, t16=100000 + n * 1024) for n in range(23, 39)]
        second = decoder.update(block(1, rows), 1.001)
        self.assertIs(first.image, second.image)
        self.assertEqual(second.lines, 32)
        third = decoder.snapshot(1.04)
        self.assertIsNot(first.image, third.image)
        self.assertEqual(third.image[0, 0], 255)
        self.assertNotEqual(first.image[0, 0], 255)

    def test_invalid_width_is_rejected_before_allocation(self):
        for width in (-1, 0, 15, 257, 1000000):
            with self.subTest(width=width), self.assertRaises(ValueError):
                VideoDecoder().update(block(px=width), 1)

    def test_channels_are_unique_and_shared_frequency_keeps_both_aliases(self):
        self.assertEqual(len(CHANNELS), 39)
        self.assertEqual(len({mhz for mhz, _ in CHANNELS}), len(CHANNELS))
        self.assertEqual(channel_label(5880), "F8/R7")
        self.assertEqual(channel_label(5881), "")
        self.assertEqual(next_channel(5880), 5885)
        self.assertEqual(next_channel(5880, -1), 5866)
        self.assertEqual(next_channel(CHANNELS[-1][0]), CHANNELS[0][0])
        self.assertEqual(next_channel(CHANNELS[0][0], -1), CHANNELS[-1][0])

    def test_scan_order_starts_above_the_frequency_and_visits_each_preset_once(self):
        frequencies = [mhz for mhz, _ in CHANNELS]
        for start, first in ((5880, 5885), (5881, 5885), (5644, 5645), (5990, 5645), (2437, 5645)):
            with self.subTest(start=start):
                order = scan_order(start)
                self.assertEqual(order[0][0], first)
                self.assertEqual(sorted(order), sorted(CHANNELS))
                self.assertEqual([mhz for mhz, _ in order],
                                 [f for f in frequencies if f > start] + [f for f in frequencies if f <= start])
        self.assertEqual(scan_order(CHANNELS[-1][0]), CHANNELS)


if __name__ == "__main__":
    unittest.main()
