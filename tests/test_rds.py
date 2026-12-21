# SPDX-License-Identifier: GPL-3.0-or-later
"""RDS block coding, group decoding and demodulation from a synthetic multiplex."""
from datetime import date
import math
import random
import unittest

import numpy as np

from hog import fm, rds
from hog.proto import HogError

RATE = rds.MPX_RATE


def encode_blocks(words, offsets):
    """Four 16-bit words under the named offsets as a 104-bit list, MSB first."""
    bits = []
    for word, offset in zip(words, offsets):
        block = (word << 10) | rds.check_word(word, offset)
        bits += [(block >> index) & 1 for index in range(25, -1, -1)]
    return bits


def block_b(gtype, version, tp, pty, low):
    return (gtype << 12) | (version << 11) | (tp << 10) | (pty << 5) | (low & 0x1F)


def group_0a(pi, segment, text, *, pty=10, tp=1, ta=0, music=1, di=0, af=(0, 0)):
    b = block_b(0, 0, tp, pty, (ta << 4) | (music << 3) | (di << 2) | segment)
    d = (ord(text[0]) << 8) | ord(text[1])
    return encode_blocks((pi, b, (af[0] << 8) | af[1], d), ("A", "B", "C", "D"))


def group_2a(pi, segment, text, *, pty=10, tp=1, ab=0):
    codes = [ord(char) for char in text] + [0x20] * (4 - len(text))
    b = block_b(2, 0, tp, pty, (ab << 4) | segment)
    return encode_blocks((pi, b, (codes[0] << 8) | codes[1], (codes[2] << 8) | codes[3]), ("A", "B", "C", "D"))


def group_2b(pi, segment, text, *, pty=10, tp=1, ab=0):
    codes = [ord(char) for char in text] + [0x20] * (2 - len(text))
    b = block_b(2, 1, tp, pty, (ab << 4) | segment)
    return encode_blocks((pi, b, pi, (codes[0] << 8) | codes[1]), ("A", "B", "C'", "D"))


def group_4a(pi, mjd, hour, minute, offset_half_hours, *, negative=0, pty=10, tp=1):
    b = block_b(4, 0, tp, pty, (mjd >> 15) & 3)
    c = ((mjd & 0x7FFF) << 1) | ((hour >> 4) & 1)
    d = ((hour & 0xF) << 12) | (minute << 6) | (negative << 5) | offset_half_hours
    return encode_blocks((pi, b, c, d), ("A", "B", "C", "D"))


def group_10a(pi, segment, text, *, pty=10, tp=1, ab=0):
    codes = [ord(char) for char in text] + [0x20] * (4 - len(text))
    b = block_b(10, 0, tp, pty, (ab << 4) | segment)
    return encode_blocks((pi, b, (codes[0] << 8) | codes[1], (codes[2] << 8) | codes[3]), ("A", "B", "C", "D"))


def station_bits(pi=0x3201, ps="RMF FM  ", rt="NOW PLAYING: TEST SIGNAL\r", repeats=2, mjd=None, **flags):
    """A plausible group cycle: PS, radiotext, clock time, PTYN and AF codes."""
    bits = []
    af = ((225 + 2, 1), (104, 204))   # two AFs: 87.6 and 97.9 MHz; 107.9 MHz
    for _ in range(repeats):
        for segment in range(4):
            bits += group_0a(pi, segment, ps[2 * segment:2 * segment + 2], di=int(segment == 3),
                             af=af[segment % 2], **flags)
        for segment in range(math.ceil(len(rt) / 4)):
            bits += group_2a(pi, segment, rt[4 * segment:4 * segment + 4], **flags)
        if mjd is not None:
            bits += group_4a(pi, mjd, 12, 34, 2, **flags)
        for segment in range(2):
            bits += group_10a(pi, segment, "POP RADI"[4 * segment:4 * segment + 4], **flags)
    return bits


def multiplex(bits, *, pilot=0.09, level=0.027, phase=0.0, offset_hz=0.0, audio=0.3, noise=0.0,
              seed=1, lead_s=0.05, tail_s=0.05):
    """Differential biphase RDS on 57 kHz with pilot, programme noise and white noise."""
    rng = np.random.default_rng(seed)
    coded, last = [], 0
    for bit in bits:
        last ^= bit
        coded.append(last)
    period = RATE / rds.BIT_RATE
    lead, tail = int(lead_s * RATE), int(tail_s * RATE)
    count = lead + int(round(len(bits) * period)) + tail
    impulses = np.zeros(count)
    for index, value in enumerate(coded):
        centre = lead + (index + 0.5) * period
        sign = 1.0 if value else -1.0
        impulses[int(round(centre - period / 4))] += sign
        impulses[int(round(centre + period / 4))] -= sign
    shaped = np.convolve(impulses, rds.matched_taps(1201, RATE), mode="same")
    shaped /= np.max(np.abs(shaped))
    t = np.arange(count) / RATE
    mpx = level * shaped * np.cos(2 * np.pi * (rds.SUBCARRIER_HZ + offset_hz) * t + phase)
    mpx += pilot * np.sin(2 * np.pi * rds.PILOT_HZ * t + phase / 3)
    if audio:
        programme = np.convolve(rng.standard_normal(count), fm._lowpass(301, 15_000, RATE), mode="same")
        programme /= max(np.max(np.abs(programme)), 1e-9)
        mpx += audio * programme
        difference = np.convolve(rng.standard_normal(count), fm._lowpass(301, 15_000, RATE), mode="same")
        difference /= max(np.max(np.abs(difference)), 1e-9)
        mpx += 0.5 * audio * difference * np.cos(2 * np.pi * 2 * rds.PILOT_HZ * t)
    if noise:
        mpx += noise * rng.standard_normal(count)
    return mpx.astype(np.float32)


def decode(mpx, decoder=None, block=RATE // 10):
    decoder = rds.Decoder() if decoder is None else decoder
    for start in range(0, len(mpx), block):
        decoder.process(mpx[start:start + block])
    return decoder


def uncorrectable(width=12):
    """An error pattern of `width` bits whose syndrome matches no short burst."""
    for pattern in range(1 << (width - 1), 1 << width):
        value = rds.syndrome(pattern << 6)
        # Neither a valid block under any offset nor a burst under C or C'.
        if pattern & 1 and all(value ^ rds.OFFSETS["C"] ^ offset not in rds.BURSTS
                               and value ^ rds.OFFSETS["C"] != offset for offset in rds.OFFSETS.values()):
            return pattern
    raise AssertionError("every pattern looked like a burst")


class CodingTests(unittest.TestCase):
    def test_check_word_syndrome_and_burst_table(self):
        rng = random.Random(3)
        for _ in range(200):
            word = rng.getrandbits(16)
            for offset in rds.OFFSETS:
                block = (word << 10) | rds.check_word(word, offset)
                self.assertEqual(rds.syndrome(block), rds.OFFSETS[offset])
        # Every burst of at most five bits has its own syndrome.
        bursts = sum(1 for start in range(26) for pattern in range(1, 32, 2) if pattern << start < 1 << 26)
        self.assertEqual(len(rds.BURSTS), bursts)
        self.assertEqual(bursts, 367)
        self.assertNotIn(0, rds.BURSTS)

    def test_characters(self):
        self.assertEqual(rds.character(ord("A")), "A")
        self.assertEqual(rds.character(0x7F), " ")
        self.assertEqual(rds.character(0x24), "¤")
        self.assertEqual(rds.character(0x80), "á")
        self.assertEqual(rds.character(0xA9), "€")
        self.assertEqual(rds.character(0xFF), " ")
        self.assertEqual(rds.character(0x0D), " ")
        self.assertEqual(rds.character(0x100 + ord("z")), "z")

    def test_modified_julian_dates_match_the_calendar(self):
        epoch = date(1858, 11, 17)
        for mjd in list(range(15079, 15079 + 400, 37)) + list(range(60000, 70000, 731)) + [45218, 51544]:
            with self.subTest(mjd=mjd):
                expected = epoch.fromordinal(epoch.toordinal() + mjd)
                self.assertEqual(rds.mjd_date(mjd), (expected.year, expected.month, expected.day))

    def test_clock_time_formats_local_time_and_rejects_nonsense(self):
        mjd = (date(2026, 11, 4) - date(1858, 11, 17)).days
        b = (mjd >> 15) & 3
        c = ((mjd & 0x7FFF) << 1) | (12 >> 4 & 1)
        d = ((12 & 0xF) << 12) | (34 << 6) | 2
        self.assertEqual(rds.clock_time(b, c, d), "2026-11-04 13:34 UTC+01:00")
        self.assertEqual(rds.clock_time(b, c | 1, ((23 & 0xF) << 12) | (59 << 6) | (1 << 5) | 7),
                         "2026-11-04 20:29 UTC-03:30")
        self.assertIsNone(rds.clock_time(b, c | 1, (15 << 12) | (34 << 6)))   # hour 31
        self.assertIsNone(rds.clock_time(b, c, (12 << 12) | (60 << 6)))       # minute 60
        self.assertIsNone(rds.clock_time(0, 0, 0))                           # MJD 0

    def test_alternative_frequency_codes(self):
        self.assertEqual(rds.alternative_mhz(1), 87.6)
        self.assertEqual(rds.alternative_mhz(204), 107.9)
        self.assertIsNone(rds.alternative_mhz(0))
        self.assertIsNone(rds.alternative_mhz(205))
        self.assertIsNone(rds.alternative_mhz(225))
        self.assertIsNone(rds.alternative_mhz(250))

    def test_station_info_summary_and_name(self):
        self.assertEqual(rds.StationInfo().summary(), "")
        self.assertEqual(rds.StationInfo(pi=0x3201).summary(), "PI 3201")
        info = rds.StationInfo(pi=0x3201, ps="RMF FM", pty=10, tp=True, ta=True)
        self.assertEqual(info.summary(), "RMF FM · Pop music · TA")
        self.assertEqual(rds.StationInfo(ps="X", pty=0, tp=True).summary(), "X · TP")
        self.assertEqual(rds.StationInfo(pty=31).pty_name, "Alarm")
        self.assertEqual(rds.StationInfo(pty=40).pty_name, "")


class GroupTests(unittest.TestCase):
    def feed(self, bits, station=None, sync=None):
        station = rds._Station() if station is None else station
        sync = rds._BlockSync() if sync is None else sync
        # Differential encoding precedes the sync; feed the encoded stream.
        coded, last = [], 0
        for bit in bits:
            last ^= bit
            coded.append(last)
        sync.feed(coded, station)
        return station, sync

    def snapshot(self, station, sync):
        return station.snapshot(synced=sync.synced, pilot_level=0.0, blocks=sync.blocks,
                                errors=sync.errors, corrected=sync.corrected)

    def test_station_fields_from_a_clean_group_cycle(self):
        mjd = (date(2026, 11, 4) - date(1858, 11, 17)).days
        bits = [1, 0, 1, 1, 0] + station_bits(mjd=mjd, repeats=1)
        station, sync = self.feed(bits)
        info = self.snapshot(station, sync)
        self.assertTrue(info.synced)
        self.assertEqual(info.pi, 0x3201)
        self.assertEqual(info.ps, "RMF FM")
        self.assertEqual(info.ps_partial, "RMF FM")
        self.assertEqual(info.rt, "NOW PLAYING: TEST SIGNAL")
        self.assertTrue(info.rt_complete)
        self.assertEqual((info.pty, info.pty_name), (10, "Pop music"))
        self.assertEqual((info.tp, info.ta, info.music, info.stereo), (True, False, True, True))
        self.assertEqual(info.ct, "2026-11-04 13:34 UTC+01:00")
        self.assertEqual(info.af, (87.6, 97.9, 107.9))
        self.assertEqual(info.ptyn, "POP RADI")
        self.assertEqual(dict(info.group_counts), {"0A": 4, "2A": 7, "4A": 1, "10A": 2})
        self.assertEqual(info.groups, 14)
        self.assertEqual((info.blocks, info.block_errors, info.corrected), (14 * 4 - 2, 0, 0))
        self.assertEqual(info.summary(), "RMF FM · Pop music · TP")

    def test_alternative_frequency_after_the_lf_mf_marker_is_not_a_vhf_station(self):
        station, sync = self.feed(group_0a(0x1234, 0, "AB", af=(250, 16)) * 2
                                  + group_0a(0x1234, 1, "CD", af=(16, 250)))
        self.assertEqual(set(station.af), {89.1})
        station, sync = self.feed(group_0a(0x1234, 0, "AB", af=(225, 16)) * 2)
        self.assertEqual(set(station.af), {89.1})

    def test_a_spurious_offset_match_between_true_blocks_does_not_delay_sync(self):
        # Find a group whose bit stream has a chance offset-word match in a
        # window that starts one to 25 bits after block A ends.
        found = None
        for data in range(1 << 16):
            bits = encode_blocks((0x1234, data, 0x5678, 0x9ABC), ("A", "B", "C", "D"))
            for shift in range(1, 26):
                window = 0
                for bit in bits[26 + shift:52 + shift]:
                    window = (window << 1) | bit
                if rds.syndrome(window) in rds.OFFSET_NAMES:
                    found = (bits, shift)
                    break
            if found:
                break
        self.assertIsNotNone(found)
        bits, shift = found
        station, sync = self.feed(bits + bits)
        self.assertTrue(sync.synced)
        # Synchronised on A then B of the first group: the six later blocks
        # were all checked and none failed.
        self.assertEqual((sync.blocks, sync.errors), (6, 0))
        self.assertEqual(station.pi, 0x1234)

    def test_sync_needs_consecutive_blocks_and_a_random_offset_match_is_not_enough(self):
        station, sync = self.feed([0] * 60)
        self.assertFalse(sync.synced)
        self.assertEqual(sync.blocks, 0)
        # A block whose syndrome happens to be an offset word is a candidate only.
        word = (0 << 10) | rds.OFFSETS["A"]
        bits = [(word >> index) & 1 for index in range(25, -1, -1)]
        station, sync = self.feed(bits + [1, 0] * 20)
        self.assertFalse(sync.synced)

    def test_bursts_are_corrected_and_counted(self):
        for burst in (0b1, 0b11111, 0b10001):
            with self.subTest(burst=burst):
                bits = group_0a(0x1234, 0, "AB") + group_0a(0x1234, 1, "CD")
                # Corrupt block D of the second group: five bits from its 7th bit.
                for offset in range(5):
                    if burst >> offset & 1:
                        index = 104 + 78 + 6 + offset
                        bits[index] ^= 1
                station, sync = self.feed(bits + group_0a(0x1234, 2, "EF"))
                self.assertEqual(station.ps[:6], [ord(c) for c in "ABCDEF"])
                self.assertEqual((sync.errors, sync.corrected), (0, 1))

    def test_bad_block_drops_only_its_words_and_long_noise_loses_sync(self):
        bits = group_0a(0x1234, 0, "AB") + group_0a(0x1234, 1, "CD")
        pattern = uncorrectable()
        for offset in range(12):                        # ruin block C of the second group
            if pattern >> offset & 1:
                bits[104 + 52 + 19 - offset] ^= 1
        station, sync = self.feed(bits + group_0a(0x1234, 2, "EF"))
        self.assertEqual(station.ps[:6], [ord(c) for c in "ABCDEF"])
        self.assertEqual(sync.errors, 1)
        self.assertTrue(sync.synced)
        rng = random.Random(5)
        self.feed([rng.getrandbits(1) for _ in range(26 * 40)], station, sync)
        self.assertFalse(sync.synced)
        self.assertGreaterEqual(sync.errors + sync.corrected, rds.SYNC_WINDOW - rds.SYNC_MIN_GOOD)
        self.feed(group_0a(0x1234, 3, "GH") * 2, station, sync)
        self.assertTrue(sync.synced)
        self.assertEqual(station.ps[6:], [ord("G"), ord("H")])

    def test_clean_and_sparsely_corrupted_streams_keep_lock(self):
        clean = [group_0a(0x1234, index, "ABCDEFGH"[2 * index:2 * index + 2])
                 for index in range(4)]
        for damaged in (False, True):
            with self.subTest(damaged=damaged):
                bits = sum(clean, []) * 2
                for index in range(16):
                    group = clean[index % 4].copy()
                    if damaged:
                        # One damaged block per group, rotating through A-D.
                        group[26 * (index % 4) + 25] ^= 1
                    bits += group
                station, sync = self.feed(bits)
                info = self.snapshot(station, sync)
                self.assertTrue(sync.synced)
                self.assertEqual((info.pi, info.ps), (0x1234, "ABCDEFGH"))
                self.assertEqual(sync.errors, 0)
                self.assertEqual(sync.corrected, 16 if damaged else 0)

    def test_corrected_blocks_alone_cannot_sustain_lock(self):
        station, sync = self.feed(group_0a(0x1234, 0, "AB") * 8)
        self.assertTrue(sync.synced)
        before = sync.blocks
        bits = group_0a(0x1234, 0, "AB") * (rds.SYNC_WINDOW // 4)
        for index in range(25, len(bits), 26):
            bits[index] ^= 1
        # Keep differential phase continuous: every subsequent block has
        # exactly one damaged check bit and a valid burst repair.
        coded, last = [], sync.last_bit
        for bit in bits:
            last ^= bit
            coded.append(last)
        sync.feed(coded, station)
        self.assertFalse(sync.synced)
        self.assertLessEqual(sync.blocks - before, rds.SYNC_WINDOW)
        self.assertEqual(sync.errors, 0)
        self.assertGreater(sync.corrected, 0)

    def test_noise_after_a_station_loses_lock_within_one_confidence_window(self):
        station, sync = self.feed(station_bits(repeats=1))
        self.assertTrue(sync.synced)
        rng = random.Random(9)
        before = sync.blocks
        # This deterministic noise previously kept lock for 194 blocks,
        # including 85 false repairs and invented station identifiers.
        sync.feed([rng.getrandbits(1) for _ in range(26 * rds.SYNC_WINDOW)], station)
        self.assertFalse(sync.synced)
        self.assertLessEqual(sync.blocks - before, rds.SYNC_WINDOW)

    def test_new_pi_resets_texts_and_radiotext_flag_clears_text(self):
        station, sync = self.feed(station_bits(pi=0x1111, ps="ONE     ", rt="FIRST\r", repeats=1))
        self.assertEqual(self.snapshot(station, sync).ps, "ONE")
        self.feed(group_2a(0x1111, 0, "SECO", ab=1), station, sync)
        info = self.snapshot(station, sync)
        self.assertEqual(info.rt, "SECO")
        self.assertFalse(info.rt_complete)
        self.feed(group_0a(0x2222, 0, "TW"), station, sync)
        info = self.snapshot(station, sync)
        self.assertEqual((info.pi, info.ps, info.rt, info.af, info.ptyn), (0x2222, "", "", (), ""))
        self.assertEqual(info.ps_partial, "TW")
        self.assertEqual(info.name, "PI 2222")

    def test_version_b_groups_use_the_pi_block_and_short_radiotext(self):
        bits = []
        for segment in range(4):
            bits += group_2b(0x5678, segment, "ABCDEFG\r"[2 * segment:2 * segment + 2])
        station, sync = self.feed(bits + group_2b(0x5678, 0, "AB"))
        info = self.snapshot(station, sync)
        self.assertEqual(info.rt, "ABCDEFG")
        self.assertTrue(info.rt_complete)
        self.assertEqual(dict(info.group_counts), {"2B": 5})
        self.assertEqual(sync.errors, 0)

    def test_version_b_recovers_pi_when_synchronization_misses_block_a(self):
        station, sync = self.feed(group_2b(0x5678, 0, "AB"))
        self.assertTrue(sync.synced)
        self.assertEqual(self.snapshot(station, sync).pi, 0x5678)

    def test_third_block_burst_correction_respects_group_version(self):
        # C and C' use different offsets whose burst syndromes overlap.
        # Trying C first used to turn even one flipped C' check bit into
        # a different, apparently corrected PI value.
        for version, offset in ((0, "C"), (1, "C'")):
            for error in rds.BURSTS.values():
                with self.subTest(version=version, error=error):
                    sync = rds._BlockSync()
                    sync.expected = 2
                    sync.group = [None, block_b(2, version, 1, 10, 0), None, None]
                    sync.reg = ((0x5678 << 10) | rds.check_word(0x5678, offset)) ^ error
                    sync._block(rds._Station())
                    self.assertEqual(sync.group[2], 0x5678)
                    self.assertEqual((sync.errors, sync.corrected), (0, 1))

    def test_ambiguous_third_block_correction_without_block_b_is_rejected(self):
        sync = rds._BlockSync()
        sync.expected = 2
        sync.reg = ((0x5678 << 10) | rds.check_word(0x5678, "C'")) ^ 1
        sync._block(rds._Station())
        self.assertIsNone(sync.group[2])
        self.assertEqual((sync.errors, sync.corrected), (1, 0))

    def test_programme_type_name_change_flag_discards_previous_segments(self):
        station, sync = self.feed(group_10a(0x1234, 0, "POP ")
                                  + group_10a(0x1234, 1, "RADI"))
        self.assertEqual(self.snapshot(station, sync).ptyn, "POP RADI")
        self.feed(group_10a(0x1234, 0, "NEWS", ab=1), station, sync)
        self.assertEqual(self.snapshot(station, sync).ptyn, "NEWS")
        self.feed(group_10a(0x1234, 1, " NOW", ab=1), station, sync)
        self.assertEqual(self.snapshot(station, sync).ptyn, "NEWS NOW")

    def test_radiotext_format_change_discards_old_layout_with_same_flag(self):
        # A receiver can miss an intervening message and both flag changes.
        # A 2A/2B format change must not reuse the old segment addresses.
        station, sync = self.feed(group_2a(0x1234, 0, "ABCD") * 2)
        self.feed(group_2b(0x1234, 0, "XY"), station, sync)
        self.assertEqual(self.snapshot(station, sync).rt, "XY")
        self.assertEqual(station.rt_length, 32)
        self.feed(group_2a(0x1234, 1, "LONG"), station, sync)
        self.assertEqual(self.snapshot(station, sync).rt, "    LONG")
        self.assertEqual(station.rt_length, 64)

    def test_radiotext_end_moves_when_the_stored_text_does(self):
        def feed(station, text, ab=0):
            body = (text + "\r").ljust((len(text) + 1 + 3) // 4 * 4)
            for segment in range(len(body) // 4):
                chunk = body[4 * segment:4 * segment + 4]
                station.group(0x3211, (2 << 12) | (ab << 4) | segment,
                              (ord(chunk[0]) << 8) | ord(chunk[1]),
                              (ord(chunk[2]) << 8) | ord(chunk[3]))

        station = rds._Station()
        feed(station, "SHORT")
        self.assertEqual(station.snapshot(synced=True, pilot_level=0.05, blocks=0, errors=0, corrected=0).rt, "SHORT")
        longer = "A MUCH LONGER SECOND RADIOTEXT MESSAGE"
        feed(station, longer)
        info = station.snapshot(synced=True, pilot_level=0.05, blocks=0, errors=0, corrected=0)
        self.assertEqual(info.rt, longer)
        self.assertTrue(info.rt_complete)

        damaged = rds._Station()
        damaged.group(0x3211, 2 << 12, 0x4E0D, 0x2050)   # 'N', a stray CR, then two more codes
        playing = "NOW PLAYING: SOME ARTIST - SOME SONG TITLE"
        feed(damaged, playing)
        info = damaged.snapshot(synced=True, pilot_level=0.05, blocks=0, errors=0, corrected=0)
        self.assertEqual(info.rt, playing)
        self.assertTrue(info.rt_complete)


class DemodulationTests(unittest.TestCase):
    def test_repeated_full_turns_keep_phase_bounded_and_preserve_polarity(self):
        symbols = np.array([-1, 1, -1, 1], dtype=np.float32)
        for direction in (-1, 1):
            with self.subTest(direction=direction):
                decoder = rds.Decoder()
                for step in range(129):
                    phase = direction * math.tau * step / 8
                    data = symbols * np.complex64(np.exp(1j * phase))
                    np.testing.assert_allclose(decoder._symbols(data), symbols, atol=1e-6)
                    self.assertLessEqual(abs(decoder._phase), math.pi)

    def test_decodes_a_station_from_the_multiplex_with_programme_and_noise(self):
        mjd = (date(2026, 11, 4) - date(1858, 11, 17)).days
        mpx = multiplex(station_bits(mjd=mjd, repeats=2), noise=0.02, phase=1.1, audio=0.4, tail_s=0.0)
        decoder = decode(mpx[:len(mpx) // (RATE // 10) * (RATE // 10)])
        info = decoder.info
        self.assertTrue(info.synced)
        self.assertTrue(info.pilot)
        self.assertGreater(info.pilot_level, 0.03)
        self.assertEqual(info.pi, 0x3201)
        self.assertEqual(info.ps, "RMF FM")
        self.assertEqual(info.rt, "NOW PLAYING: TEST SIGNAL")
        self.assertEqual(info.ct, "2026-11-04 13:34 UTC+01:00")
        self.assertEqual(info.af, (87.6, 97.9, 107.9))
        self.assertEqual(info.ptyn, "POP RADI")
        self.assertGreaterEqual(info.groups, 20)
        self.assertLessEqual(info.block_errors, 2)
        self.assertLess(abs(decoder.offset_hz), 1.0)

    def test_pilotless_station_with_a_subcarrier_offset_and_inverted_polarity(self):
        bits = station_bits(pi=0x4444, ps="NO PILOT", rt="FREE RUNNING\r", repeats=2)
        for phase, offset in ((math.pi, 5.0), (0.3, -7.5)):
            with self.subTest(phase=phase, offset=offset):
                mpx = multiplex(bits, pilot=0.0, phase=phase, offset_hz=offset, noise=0.01, tail_s=0.0)
                decoder = decode(mpx[:len(mpx) // (RATE // 10) * (RATE // 10)])
                info = decoder.info
                self.assertFalse(info.pilot)
                self.assertTrue(info.synced)
                self.assertEqual((info.pi, info.ps, info.rt), (0x4444, "NO PILOT", "FREE RUNNING"))
                self.assertLess(abs(decoder.offset_hz - offset), 1.0)
                self.assertLessEqual(info.block_errors, 2)

    def test_block_boundaries_of_any_size_keep_the_bit_stream_continuous(self):
        bits = station_bits(pi=0x2468, ps="BOUNDARY", rt="SPLIT\r", repeats=2)
        mpx = multiplex(bits, noise=0.01)
        for block in (7_000, 24_000, 41_000):
            with self.subTest(block=block):
                info = decode(mpx, block=block).info
                self.assertEqual((info.ps, info.rt), ("BOUNDARY", "SPLIT"))
                self.assertLessEqual(info.block_errors, 2)

    def test_noise_alone_does_not_invent_a_station(self):
        rng = np.random.default_rng(9)
        decoder = decode((0.05 * rng.standard_normal(RATE)).astype(np.float32))
        self.assertFalse(decoder.info.synced)
        self.assertIsNone(decoder.info.pi)
        self.assertEqual(decoder.info.groups, 0)

    def test_loss_of_symbol_clock_expires_sync_and_allows_reacquisition(self):
        mpx = multiplex(station_bits(repeats=2), tail_s=0.0)
        decoder = decode(mpx)
        self.assertTrue(decoder.info.synced)
        for _ in range(10):
            decoder.process(np.zeros(RATE // 10, dtype=np.float32))
        self.assertFalse(decoder.info.synced)
        decode(mpx, decoder)
        self.assertTrue(decoder.info.synced)
        self.assertEqual((decoder.info.pi, decoder.info.ps), (0x3201, "RMF FM"))

    def test_weak_subcarrier_still_decodes_with_corrections(self):
        bits = station_bits(pi=0x1357, ps="WEAK SIG", rt="NOISY\r", repeats=3)
        info = decode(multiplex(bits, level=0.012, noise=0.03, audio=0.5)).info
        self.assertEqual(info.ps, "WEAK SIG")
        self.assertEqual(info.pi, 0x1357)

    def test_decoder_needs_the_multiplex_rate_and_tolerates_empty_input(self):
        with self.assertRaises(HogError):
            rds.Decoder(48_000)
        decoder = rds.Decoder()
        self.assertEqual(decoder.process(np.empty(0, dtype=np.float32)), rds.StationInfo())
        self.assertEqual(decoder.process(np.zeros(100, dtype=np.float32)).groups, 0)

    def test_end_to_end_through_the_fm_demodulator(self):
        bits = station_bits(pi=0x3202, ps="END2END ", rt="VIA FM\r", repeats=2)
        mpx = multiplex(bits, noise=0.0, audio=0.3, lead_s=0.02, tail_s=0.02).astype(np.float64)
        # FM modulate at 2.4 MS/s with 75 kHz deviation, 250 kHz above the LO.
        fine = np.interp(np.arange(len(mpx) * 10) / 10, np.arange(len(mpx)), mpx)
        phase = np.cumsum(2 * np.pi * 75_000 * fine / fm.SAMPLE_RATE)
        t = np.arange(len(fine)) / fm.SAMPLE_RATE
        iq = 0.6 * np.exp(1j * (phase + 2 * np.pi * 250_000 * t))
        raw = np.empty(2 * len(iq), dtype=np.int8)
        raw[0::2] = np.round(iq.real * 127)
        raw[1::2] = np.round(iq.imag * 127)
        demod = fm.Demodulator(fm.SAMPLE_RATE, 250_000)
        decoder = rds.Decoder()
        for start in range(0, len(raw) - 2 * fm.BLOCK_SAMPLES + 1, 2 * fm.BLOCK_SAMPLES):
            demod.process(raw[start:start + 2 * fm.BLOCK_SAMPLES].tobytes())
            self.assertEqual(len(demod.multiplex), fm.BLOCK_SAMPLES // 10)
            decoder.process(demod.multiplex)
        info = decoder.info
        self.assertTrue(info.synced)
        self.assertTrue(info.pilot)
        self.assertEqual((info.pi, info.ps, info.rt), (0x3202, "END2END", "VIA FM"))


if __name__ == "__main__":
    unittest.main()
