# SPDX-License-Identifier: GPL-3.0-or-later
"""Snapshot corruption, spectral coordinates and safe driver lifecycle."""
from dataclasses import replace
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

from hog.mediatek import (IQB2, IQB2_MAGIC, IOC_SNAPSHOT, IOC_STOP, IOC_TUNE,
                          LinuxSnapshotTransport, META, META_MAGIC, MediaTekRadio,
                          PROFILE, SAMPLE_RATE_HZ, Snapshot, SnapshotAssembler,
                          TUNE, snapshot_spectrum)
from hog.proto import HogCancelled, HogError, HogProtocolError, HogTimeout


def record(payload, *, fmt=4, seq=0, cursor=0, generation=7, tick=1000,
           ring=16384, **changes):
    code = int(math.log2(ring // 16384))
    fields = dict(magic=IQB2_MAGIC, version=1, size=IQB2.size, length=len(payload),
                  seq=seq, cursor=cursor, flags=(fmt << 4) | (code << 1),
                  generation=generation, tick=tick)
    fields.update(changes)
    return IQB2.pack(*fields.values()) + payload


def metadata(*, ring=16384, stop=None, frequency=5500000, generation=7, **changes):
    stop = ring // 4 - 4 if stop is None else stop
    fields = dict(fmt=15, cursor=stop, generation=generation, tick=0, ring=ring)
    fields.update(changes)
    return record(META.pack(META_MAGIC, stop, frequency, 80, ring),
                  **fields)


def words(iq):
    values = np.asarray(iq, dtype=np.int32)
    return (((values[:, 0] & 0x3FFF).astype(np.uint32) << 16)
            | (values[:, 1] & 0x3FFF).astype(np.uint32))


def ring_data(iq=None, ring=16384):
    n = ring // 8
    if iq is None:
        iq = np.column_stack((np.arange(n) % 16384 - 8192, 8191 - np.arange(n) % 16384))
    raw = np.empty(n * 2, dtype="<u4")
    raw[::2] = words(iq)
    raw[1::2] = words(-np.asarray(iq) // 2)
    return raw.tobytes()


def end_records(count=4, *, generation=7, seq=4, fmt=0, cursor=0, **changes):
    """The firmware's trailer: one empty record per ring block, flags clear."""
    return b"".join(record(b"", fmt=fmt, seq=seq, cursor=cursor, generation=generation,
                           tick=2000 + index, **changes) for index in range(count))


def records(raw=None, *, generation=7, frequency=5500000, stop=None):
    raw = ring_data() if raw is None else raw
    yield metadata(ring=len(raw), generation=generation, frequency=frequency, stop=stop)
    for seq, offset in enumerate(range(0, len(raw), 4096)):
        yield record(raw[offset:offset + 4096], seq=seq, cursor=offset,
                     generation=generation, ring=len(raw))


def assembled(raw=None, **kwargs):
    assembler = SnapshotAssembler(kwargs.get("generation", 7), kwargs.get("frequency", 5500000))
    for value in records(raw, **kwargs):
        assembler.feed(value)
    return assembler.finish()


class SnapshotAssemblyTests(unittest.TestCase):
    def test_fragmented_records_decode_signed_14_bit_samples(self):
        stream = b"".join(records())
        assembler = SnapshotAssembler(7, 5500000)
        for offset in range(0, len(stream), 137):
            assembler.feed(stream[offset:offset + 137])
        snapshot = assembler.finish()
        iq = np.frombuffer(snapshot.iq, dtype="<i2").reshape(-1, 2)
        np.testing.assert_array_equal(iq[:3], [[-8192, 8191], [-8191, 8190], [-8190, 8189]])
        self.assertEqual(snapshot.samples, 2048)
        self.assertEqual(snapshot.sample_rate_hz, SAMPLE_RATE_HZ)
        self.assertEqual(snapshot.valid_bits, 14)
        self.assertEqual(snapshot.t0_us, 1000)
        self.assertAlmostEqual(snapshot.duration_s, 2048 / SAMPLE_RATE_HZ)

    def test_ring_rotation_and_selected_lane(self):
        assembler = SnapshotAssembler(7, 5500000, lane=1)
        for value in records(stop=3):
            assembler.feed(value)
        iq = np.frombuffer(assembler.finish().iq, dtype="<i2").reshape(-1, 2)
        # Stop in first four-word record: chronological data starts at sample 2.
        np.testing.assert_array_equal(iq[0], [4095, -4095])
        np.testing.assert_array_equal(iq[-2], [4096, -4096])

    def test_both_lanes_use_the_same_wrapped_ring_and_sample_clock(self):
        pair = SnapshotAssembler(7, 5500000, lane="both")
        for value in records(stop=3):
            pair.feed(value)
        snapshot = pair.finish()
        self.assertEqual((snapshot.channels, snapshot.samples), (2, 2048))
        self.assertEqual(snapshot.duration_s, 2048 / SAMPLE_RATE_HZ)
        data = np.frombuffer(snapshot.iq, dtype="<i2").reshape(-1, 4)
        np.testing.assert_array_equal(data[0], [-8190, 8189, 4095, -4095])
        np.testing.assert_array_equal(data[-2], [-8192, 8191, 4096, -4096])
        with self.assertRaises(HogProtocolError):
            snapshot_spectrum(snapshot, 1024, 1)  # never mix lanes into one FFT

    def test_duplicate_bytes_with_new_sequence_never_complete(self):
        assembler = SnapshotAssembler(7, 5500000)
        assembler.feed(metadata())
        assembler.feed(record(bytes(4096)))
        with self.assertRaisesRegex(HogProtocolError, "overlapping"):
            assembler.feed(record(bytes(4096), seq=1))
        self.assertFalse(assembler.complete)
        with self.assertRaises(HogProtocolError):
            assembler.finish()

    def test_missing_and_reordered_sequences_fail(self):
        for sequence in (0, 2):
            with self.subTest(sequence=sequence):
                assembler = SnapshotAssembler(7, 5500000)
                assembler.feed(metadata())
                assembler.feed(record(bytes(4096)))
                with self.assertRaisesRegex(HogProtocolError, "sequence"):
                    assembler.feed(record(bytes(4096), seq=sequence, cursor=4096))

    def test_sequence_wrap_is_allowed(self):
        assembler = SnapshotAssembler(7, 5500000)
        assembler.feed(metadata())
        for index in range(4):
            assembler.feed(record(bytes(4096), seq=(0xFFFFFFFE + index) & 0xFFFFFFFF,
                                  cursor=index * 4096))
        self.assertTrue(assembler.complete)

    def test_missing_ring_coverage_fails_at_finish(self):
        assembler = SnapshotAssembler(7, 5500000)
        assembler.feed(metadata())
        assembler.feed(record(bytes(4096)))
        with self.assertRaisesRegex(HogProtocolError, "incomplete"):
            assembler.finish()

    def test_generation_frequency_and_metadata_are_strict(self):
        invalid = [metadata(generation=8), metadata(frequency=5505000),
                   metadata(stop=4096), metadata(cursor=0), metadata(tick=1)]
        for value in invalid:
            with self.subTest(value=value[:32]):
                with self.assertRaises(HogProtocolError):
                    SnapshotAssembler(7, 5500000).feed(value)

    def test_no_metadata_replacement_or_raw_before_metadata(self):
        assembler = SnapshotAssembler(7, 5500000)
        with self.assertRaises(HogProtocolError):
            assembler.feed(record(bytes(4096)))
        assembler = SnapshotAssembler(7, 5500000)
        assembler.feed(metadata())
        with self.assertRaises(HogProtocolError):
            assembler.feed(metadata())

    def test_invalid_headers_rejected_without_waiting_for_payload(self):
        for change in ({"version": 2}, {"size": 36}, {"magic": 0},
                       {"flags": 0x45}, {"flags": 0x50}, {"flags": 0x4A},
                       {"length": 0xFFFFFFFC}, {"length": 3}):
            with self.subTest(change=change), self.assertRaises(HogProtocolError):
                SnapshotAssembler(7, 5500000).feed(record(b"", **change)[:32])

    def test_data_bounds_format_generation_and_spare_bits(self):
        for change in ({"cursor": 1}, {"cursor": 16384}, {"cursor": 12288},
                       {"generation": 8}, {"ring": 65536}, {"flags": 0x41}):
            assembler = SnapshotAssembler(7, 5500000)
            assembler.feed(metadata())
            with self.subTest(change=change), self.assertRaises(HogProtocolError):
                assembler.feed(record(bytes(8192), **change))
        raw = bytearray(ring_data())
        raw[3] |= 0x80
        with self.assertRaisesRegex(HogProtocolError, "invalid bits"):
            assembled(raw)

    def test_firmware_end_records_after_the_ring_are_accepted(self):
        ring = b"".join(records())
        trailer = end_records()
        flagged = end_records(2, flags=0x8000) + end_records(2, flags=0x8000 | 0x100)
        for name, chunks in (("same read", (ring + trailer,)),
                             ("later reads", (ring, trailer[:40], trailer[40:])),
                             ("partial header", (ring + trailer[:10],)),
                             ("partial end record later", (ring, trailer, trailer[:31])),
                             ("producer-defined high bits", (ring + flagged,))):
            with self.subTest(name=name):
                assembler = SnapshotAssembler(7, 5500000)
                for chunk in chunks:
                    assembler.feed(chunk)
                self.assertTrue(assembler.complete)
                self.assertEqual(assembler.end_record_flags, 0x8100 if name == "producer-defined high bits" else 0)
                snapshot = assembler.finish()
                self.assertEqual(snapshot.samples, 2048)
                np.testing.assert_array_equal(
                    np.frombuffer(snapshot.iq, dtype="<i2").reshape(-1, 2)[:2], [[-8192, 8191], [-8191, 8190]])

    def test_unexpected_records_after_the_ring_invalidate_capture(self):
        ring = b"".join(records())
        cases = (("garbage header", b"x" * IQB2.size, "invalid IQB2 header"),
                 ("late block", record(bytes(4096), seq=4, cursor=0), "after the completed ring"),
                 ("other generation", end_records(generation=8), "after the completed ring"),
                 ("wrong sequence", end_records(seq=3), "after the completed ring"),
                 ("raw80 flags", end_records(fmt=4), "after the completed ring"),
                 ("follow flag", end_records(flags=0x8001), "after the completed ring"),
                 ("ring code", end_records(flags=0x4), "after the completed ring"),
                 ("cursor", end_records(cursor=4096), "after the completed ring"))
        for name, trailer, message in cases:
            with self.subTest(name=name):
                assembler = SnapshotAssembler(7, 5500000)
                with self.assertRaisesRegex(HogProtocolError, message):
                    assembler.feed(ring + trailer)
                self.assertFalse(assembler.complete)
                with self.assertRaises(HogProtocolError):
                    assembler.finish()
        assembler = SnapshotAssembler(7, 5500000)
        assembler.feed(ring)
        with self.assertRaisesRegex(HogProtocolError, "after the completed ring"):
            assembler.feed(record(bytes(4096), seq=4, cursor=0))
        self.assertFalse(assembler.complete)

    def test_late_end_records_of_an_earlier_generation_are_skipped_anywhere(self):
        stale = end_records(1, generation=6, seq=16, flags=0x8000)
        parts = list(records())
        for name, stream in (("before metadata", stale + b"".join(parts)),
                             ("between blocks", parts[0] + parts[1] + stale + b"".join(parts[2:])),
                             ("after the ring", b"".join(parts) + stale + end_records())):
            with self.subTest(name=name):
                assembler = SnapshotAssembler(7, 5500000)
                assembler.feed(stream)
                self.assertTrue(assembler.complete)
                self.assertEqual(assembler.stale_records, 1)
                self.assertEqual(assembler.finish().samples, 2048)
        for name, foreign in (("payload of an earlier generation", record(bytes(4096), generation=6)),
                              ("empty record of a newer generation", end_records(1, generation=8)),
                              ("earlier generation with flags", end_records(1, generation=6, fmt=4)),
                              ("earlier generation with a cursor", end_records(1, generation=6, cursor=4096))):
            with self.subTest(name=name):
                assembler = SnapshotAssembler(7, 5500000)
                with self.assertRaises(HogProtocolError):
                    assembler.feed(foreign + b"".join(parts))
                self.assertEqual(assembler.stale_records, 0)
                self.assertFalse(assembler.complete)

    def test_empty_records_before_coverage_are_still_invalid(self):
        assembler = SnapshotAssembler(7, 5500000)
        assembler.feed(metadata())
        with self.assertRaisesRegex(HogProtocolError, "unsupported format"):
            assembler.feed(end_records(1, seq=0))
        assembler = SnapshotAssembler(7, 5500000)
        assembler.feed(metadata())
        with self.assertRaisesRegex(HogProtocolError, "invalid payload length"):
            assembler.feed(end_records(1, seq=0, fmt=4, ring=16384))


class SnapshotDSPTests(unittest.TestCase):
    def test_tone_frequency_orientation_and_dBFS(self):
        nfft, navg = 1024, 8
        for bin_offset in (-137, 137):
            phase = np.arange(nfft * navg) * (2 * np.pi * bin_offset / nfft)
            iq = np.rint(4096 * np.column_stack((np.cos(phase), np.sin(phase))))
            snapshot = assembled(ring_data(iq, ring=65536))
            spectrum = snapshot_spectrum(snapshot, nfft, navg)
            db = spectrum.as_db()
            peak = np.argmax(db)
            self.assertEqual(peak, nfft // 2 + bin_offset)
            self.assertAlmostEqual(db[peak], -6.02, places=2)
            self.assertEqual(spectrum.rate_hz, SAMPLE_RATE_HZ)
            self.assertAlmostEqual((peak - nfft // 2) * spectrum.rate_hz / nfft,
                                   bin_offset * SAMPLE_RATE_HZ / nfft)

    def test_mean_removed_and_unsupported_formats_rejected(self):
        snapshot = assembled()
        for malformed in (replace(snapshot, sample_format="ci8"),
                          replace(snapshot, valid_bits=16),
                          replace(snapshot, iq=b"\x00\x40" * (len(snapshot.iq) // 2)),
                          replace(snapshot, sample_rate_hz=0)):
            with self.subTest(malformed=malformed.sample_format), self.assertRaises(HogProtocolError):
                snapshot_spectrum(malformed, 1024, 1)
        with self.assertRaises(HogError):
            snapshot_spectrum(snapshot, 1024, 4)
        with self.assertRaises(HogError):
            snapshot_spectrum(snapshot, 333, 1)

    def test_full_ring_fft_keeps_frequency_and_level_on_lane_one(self):
        n = 32768
        phase = np.arange(n) * (2 * np.pi * 1234 / n)
        raw = ring_data(np.rint(4096 * np.column_stack((np.cos(phase), np.sin(phase)))), ring=n * 8)
        assembler = SnapshotAssembler(7, 5500000, lane=1)
        for part in records(raw):
            assembler.feed(part)
        transport = Mock(abi=2)
        transport.snapshot.return_value = assembler.finish()
        radio = MediaTekRadio("wlan1", transport=transport)
        radio.open()
        radio.spectrum_lane = 1
        with self.assertRaises(HogError):
            radio.spec(0, n, 1)
        radio.long_ring = True
        spectrum = radio.spec(0, n, 1)
        transport.snapshot.assert_called_once_with(lane=1)
        self.assertEqual(np.argmax(spectrum.as_db()), n // 2 + 1234)
        self.assertAlmostEqual(max(spectrum.as_db()), -12.04, places=1)
        with self.assertRaises(HogError):
            radio.spec(0, n, 2)
        self.assertEqual(radio.spec(0, 1024, 32).nfft, 1024)

    def test_long_narrow_capture_restores_spectrum_and_checks_metadata(self):
        transport = Mock(abi=2)
        transport.configure.return_value = 5500
        radio = MediaTekRadio("wlan1", transport=transport)
        radio.open()
        snap = Snapshot(1, 2, 5500000, 40001600, 0, 262144, "both", bytes(262144), 0, bandwidth_mhz=20)
        transport.snapshot.return_value = snap
        cap = radio.capture(32768, 0, width=20, lane="both")
        self.assertEqual((cap.n, cap.channels, cap.rate_hz), (32768, 2, 40001600))
        self.assertIn("819.2 us", cap.note)
        transport.snapshot.assert_called_once_with(lane="both")
        self.assertEqual(transport.configure.call_args_list, [call(5500, 20, long_ring=True), call(5500)])
        for bad in (dict(lane=0), dict(sample_rate_hz=SAMPLE_RATE_HZ), dict(iq=bytes(131072)),
                    dict(ring_bytes=65536), dict(bandwidth_mhz=40)):
            transport.snapshot.return_value = replace(snap, **bad)
            with self.subTest(bad=list(bad)), self.assertRaises(HogProtocolError):
                radio.capture(32768, 0, width=20, lane="both")
        transport.configure.reset_mock()
        transport.snapshot.side_effect = HogError("stop unconfirmed")
        with self.assertRaisesRegex(HogError, "stop unconfirmed"):
            radio.capture(32768, 0, width=20, lane="both")
        transport.configure.assert_called_once_with(5500, 20, long_ring=True)

    def test_driver_downgrade_removes_long_and_narrow_captures(self):
        transport = Mock(abi=2)
        radio = MediaTekRadio("wlan1", transport=transport)
        self.assertEqual(radio.open().max_samples, 32768)
        radio.close()
        transport.abi = 1
        self.assertEqual(radio.open().max_samples, 8192)
        for n, width in ((32768, 80), (8192, 40), (8192, 20)):
            with self.assertRaisesRegex(HogError, "ABI 2"):
                radio.capture(n, 0, width=width)
        transport.configure.assert_not_called()
        transport.snapshot.assert_not_called()

    def test_capture_is_one_whole_cs16_snapshot_with_its_identity(self):
        transport = Mock(bytes_in=0)
        transport.configure.return_value = 5500.0
        transport.snapshot.return_value = assembled()
        radio = MediaTekRadio("wlan1", transport=transport)
        radio.open()
        radio.set_freq(5500)
        samples = assembled().samples
        profile = replace(PROFILE, capture_samples=samples)
        radio.profile = profile
        capture = radio.capture(samples, 0)
        self.assertEqual((capture.n, capture.datatype, capture.mhz, capture.rate_hz),
                         (samples, "ci16_le", 5500.0, 80_003_200))
        self.assertEqual(capture.iq, assembled().iq)
        self.assertEqual(len(capture.iq), samples * 4)
        self.assertIn("not contiguous", capture.note)
        self.assertIn("generation %d" % assembled().generation, capture.note)
        for arguments in ((samples - 1, 0), (samples, 1)):
            with self.assertRaises(HogError):
                radio.capture(*arguments)
        transport.snapshot.return_value = replace(assembled(), frequency_khz=5510000)
        with self.assertRaises(HogProtocolError):
            radio.capture(samples, 0)
        transport.snapshot.return_value = replace(assembled(), valid_bits=16)
        with self.assertRaises(HogProtocolError):
            radio.capture(samples, 0)
        self.assertEqual(PROFILE.capture_samples, 8192)

    def test_radio_exposes_only_snapshot_capabilities_and_current_tuning(self):
        transport = Mock(bytes_in=1234)
        transport.configure.return_value = 5500.0
        transport.snapshot.return_value = assembled()
        radio = MediaTekRadio("wlan1", transport=transport)
        radio.open()
        radio.set_freq(5500)
        spectrum = radio.spec(0, 1024, 2)
        self.assertEqual(spectrum.mhz, 5500)
        self.assertTrue(PROFILE.raw_capture)
        self.assertFalse(PROFILE.gain_control)
        self.assertEqual(PROFILE.modes, ("PANO", "LIVE", "BLE", "WIFI", "VTX"))
        self.assertEqual(radio.hog_status()["samples"], 2048)
        self.assertEqual(radio.hog_status()["stale_records"], 0)
        self.assertEqual(radio.hog_status()["end_record_flags"], "0x0")
        with self.assertRaises(HogError):
            radio.gain_manual(1)
        with self.assertRaises(HogError):
            radio.spec(1, 1024, 2)
        transport.snapshot.return_value = replace(assembled(), frequency_khz=5510000)
        with self.assertRaises(HogProtocolError):
            radio.spec(0, 1024, 2)
        radio.close()
        self.assertIsNone(radio.last_snapshot)


    def test_panorama_plan_tiles_sit_on_the_tuning_grid_inside_the_snapshot_passband(self):
        plan = PROFILE.bands["5"]
        c0, c1, step = plan["centres"]
        centres = [c0 + index * step for index in range(int((c1 - c0) / step) + 1)]
        self.assertEqual(len(centres), 15)
        self.assertTrue(all(PROFILE.supports_frequency(centre) for centre in centres))
        self.assertEqual((plan["f0"], plan["f1"]), (c0 - step / 2, c1 + step / 2))
        # A 60 MHz tile keeps the edges of the 80 MHz capture out of the panorama.
        self.assertLess(step, SAMPLE_RATE_HZ / 1e6)
        self.assertEqual(int(round(plan["nfft"] * step / (SAMPLE_RATE_HZ / 1e6))), 768)

    def test_sweep_takes_one_snapshot_per_grid_centre_and_stays_bounded(self):
        transport = Mock(bytes_in=0)
        transport.configure.side_effect = lambda mhz: float(mhz)
        radio = MediaTekRadio("wlan1", transport=transport)
        transport.snapshot.side_effect = lambda: replace(assembled(), frequency_khz=round(radio.mhz * 1000))
        radio.open()
        seen = []
        spectra = radio.sweep(5065, 5905, 60, 0, 1024, 2, on_step=lambda spectrum: seen.append(spectrum.mhz))
        self.assertEqual([spectrum.mhz for spectrum in spectra], [5065 + 60 * index for index in range(15)])
        self.assertEqual(seen, [spectrum.mhz for spectrum in spectra])
        self.assertEqual(transport.configure.call_args_list, [call(5065 + 60 * index) for index in range(15)])
        self.assertEqual(transport.snapshot.call_count, 15)
        for arguments, message in (((5065, 5905, 60, 1, 1024, 2), "rate"),
                                   ((5062, 5902, 60, 0, 1024, 2), "5 MHz steps"),
                                   ((5035, 5965, 5, 0, 1024, 2), "too many"),
                                   ((5905, 5065, 60, 0, 1024, 2), "invalid"),
                                   ((5065, 5125, 60, 0, 1024, 16), "FFT settings")):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(HogError, message):
                radio.sweep(*arguments)
        radio.cancelled = lambda: True
        with self.assertRaises(HogCancelled):
            radio.sweep(5065, 5125, 60, 0, 1024, 2)


class TransportLifecycleTests(unittest.TestCase):
    def transport(self):
        transport = LinuxSnapshotTransport("wlan1")
        transport.fd = 10
        transport.frequency_khz = 5500000
        transport._generation = 6
        return transport

    def test_unsafe_unpatched_driver_rejected_before_device_open(self):
        with tempfile.TemporaryDirectory() as root:
            params = Path(root) / "module/mt7921_common/parameters"
            params.mkdir(parents=True)
            (params / "iq_snapshot_only").write_text("N\n")
            (params / "iq_snapshot_abi").write_text("1\n")
            with patch("hog.mediatek.os.open") as opened, self.assertRaises(HogError):
                LinuxSnapshotTransport("wlan1", sysfs=root).open()
            opened.assert_not_called()

    def test_exact_adapter_and_device_number_are_required(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            params = root / "module/mt7921_common/parameters"
            params.mkdir(parents=True)
            (params / "iq_snapshot_only").write_text("Y\n")
            (params / "iq_snapshot_abi").write_text("1\n")
            interface = root / "class/net/wlan1"
            interface.mkdir(parents=True)
            phy = root / "class/ieee80211/phy3"
            phy.mkdir(parents=True)
            adapter = root / "devices/usb1/1-1"
            adapter.mkdir(parents=True)
            driver = root / "drivers/mt7921u"
            driver.mkdir(parents=True)
            (interface / "phy80211").symlink_to(phy)
            (interface / "device").symlink_to(adapter)
            (adapter / "driver").symlink_to(driver)
            misc = root / "class/misc/mt7921_iq_phy3"
            misc.mkdir(parents=True)
            (misc / "device").symlink_to(adapter)
            device = os.stat("/dev/null").st_rdev
            (misc / "dev").write_text("%d:%d\n" % (os.major(device), os.minor(device)))
            transport = LinuxSnapshotTransport("wlan1", "/dev/null", sysfs=root)
            path, identity, dev = transport._identity()
            self.assertEqual(path, Path("/dev/null"))
            self.assertEqual(identity, adapter)
            self.assertEqual(dev, device)
            (misc / "dev").write_text("99:99\n")
            with self.assertRaisesRegex(HogError, "device path"):
                transport._identity()
            (misc / "device").unlink()
            (misc / "device").symlink_to(driver)
            with self.assertRaisesRegex(HogError, "different adapter"):
                transport._identity()

    def test_adapter_change_during_open_closes_handle(self):
        transport = LinuxSnapshotTransport("wlan1")
        transport._identity = Mock(side_effect=[(Path("/dev/null"), Path("usb1"), 1),
                                                (Path("/dev/null"), Path("usb2"), 1)])
        with patch("hog.mediatek.os.open", return_value=10), \
             patch("hog.mediatek.os.fstat", return_value=Mock(st_rdev=1)), \
             patch("hog.mediatek.os.close") as closed, self.assertRaises(HogError):
            transport.open()
        closed.assert_called_once_with(10)
        self.assertIsNone(transport.fd)

    def test_snapshot_reads_new_generation_then_confirms_stop(self):
        transport = self.transport()
        transport._ioctl = Mock(return_value=(5500000, 7, 0, 80))
        with patch("hog.mediatek.select.select", return_value=([10], [], [])), \
             patch("hog.mediatek.os.read", return_value=b"".join(records())), \
             patch("hog.mediatek.fcntl.ioctl") as ioctl:
            snapshot = transport.snapshot()
        self.assertEqual(snapshot.generation, 7)
        self.assertGreater(snapshot.elapsed_us, 0)
        self.assertEqual(transport._ioctl.call_args.args, (IOC_SNAPSHOT,))
        ioctl.assert_called_once_with(10, IOC_STOP)

    def test_stale_trigger_rejected_and_stop_still_acknowledged(self):
        transport = self.transport()
        transport._ioctl = Mock(return_value=(5500000, 6, 0, 80))
        with patch("hog.mediatek.fcntl.ioctl") as ioctl, \
             self.assertRaisesRegex(HogProtocolError, "stale generation"):
            transport.snapshot()
        ioctl.assert_called_once_with(10, IOC_STOP)

    def test_cancel_wait_and_stop_failure_remain_distinct(self):
        transport = self.transport()
        transport._ioctl = Mock(return_value=(5500000, 7, 0, 80))
        transport.cancelled = Mock(side_effect=[False, True])
        with patch("hog.mediatek.fcntl.ioctl") as ioctl, self.assertRaises(HogCancelled):
            transport.snapshot()
        ioctl.assert_called_once_with(10, IOC_STOP)
        transport.cancelled = Mock(side_effect=[False, True])
        with patch("hog.mediatek.fcntl.ioctl", side_effect=OSError("USB timeout")), \
             self.assertRaisesRegex(HogError, "stop unconfirmed"):
            transport.snapshot()

    def test_timeout_and_unplug_stop_before_raising(self):
        for payload in (None, b""):
            transport = self.transport()
            transport._ioctl = Mock(return_value=(5500000, 7, 0, 80))
            with patch("hog.mediatek.fcntl.ioctl") as ioctl:
                if payload is None:
                    with patch("hog.mediatek.time.monotonic", side_effect=[0, 4]), \
                         self.assertRaises(HogTimeout):
                        transport.snapshot()
                else:
                    with patch("hog.mediatek.select.select", return_value=([10], [], [])), \
                         patch("hog.mediatek.os.read", return_value=payload), self.assertRaises(HogError):
                        transport.snapshot()
            ioctl.assert_called_once_with(10, IOC_STOP)

    def test_failed_tuning_invalidates_old_frequency(self):
        transport = self.transport()
        with patch("hog.mediatek.fcntl.ioctl", side_effect=[None, OSError("tune failed")]), \
             self.assertRaises(OSError):
            transport.configure(5510)
        self.assertIsNone(transport.frequency_khz)

    def test_a_vanished_adapter_is_named_instead_of_an_unconfirmed_stop(self):
        # What every ioctl on the open handle returned after Linux reset the
        # card under a running session (2026-11-13).
        gone = OSError(19, "No such device")
        transport = self.transport()
        with patch("hog.mediatek.fcntl.ioctl", side_effect=gone), \
             self.assertRaisesRegex(HogError, "receiver is gone: Linux reset or unplugged the adapter"):
            transport.snapshot()
        with patch("hog.mediatek.fcntl.ioctl", side_effect=gone), \
             self.assertRaisesRegex(HogError, "start the session again"):
            transport.configure(5500)
        with patch("hog.mediatek.fcntl.ioctl", side_effect=gone), patch("hog.mediatek.os.close") as closed, \
             self.assertRaisesRegex(HogError, "receiver is gone"):
            transport.close()
        closed.assert_called_once_with(10)
        self.assertIsNone(transport.fd)

    def test_close_releases_fd_but_surfaces_failed_stop(self):
        transport = self.transport()
        with patch("hog.mediatek.fcntl.ioctl", side_effect=OSError("failed")), \
             patch("hog.mediatek.os.close") as closed, self.assertRaises(HogError):
            transport.close()
        closed.assert_called_once_with(10)
        self.assertIsNone(transport.fd)


if __name__ == "__main__":
    unittest.main()
