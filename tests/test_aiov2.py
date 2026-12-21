# SPDX-License-Identifier: GPL-3.0-or-later
"""RTL-SDR binding, spectral orientation and bounded transport without USB."""
import ctypes as ct
import math
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.aiov2 import (AIOV2Radio, RTLDeviceInfo, STREAM_BUFFER_BYTES, _RTLDevice,
                       device_count, list_devices)
from hog.proto import Capture, DeviceInfo, HogCancelled, HogError
from hog.radios import AIOV2_PROFILE


class FakeRTL:
    def __init__(self):
        self.calls = []
        self.fail = {}
        self.gains = (0, 90, 140, 280, 496)
        self.rate = 2400000
        self.manufacturer = b"HackerGadgets"
        self.product = b"AIO_V2 Ext"
        self.serial = b"25120901"
        self.identities = None
        self.opened_identity = None
        self.ppm = 0
        self.payload = bytes(range(256)) * 128
        self.short = None
        self.async_cancel = threading.Event()
        self.async_burst = False
        self.async_length = None

    def rtlsdr_get_device_count(self):
        return 1 if self.identities is None else len(self.identities)

    def rtlsdr_get_device_usb_strings(self, index, manufacturer, product, serial):
        identity = ((self.manufacturer, self.product, self.serial) if self.identities is None
                    else self.identities[index])
        if isinstance(identity, int):
            return identity
        manufacturer.value, product.value, serial.value = identity
        return 0

    def rtlsdr_open(self, pointer, index):
        ct.cast(pointer, ct.POINTER(ct.c_void_p))[0] = ct.c_void_p(123)
        self.calls.append(("open", index))
        if self.opened_identity is None:
            self.opened_identity = ((self.manufacturer, self.product, self.serial) if self.identities is None
                                    else self.identities[index])
        return 0

    def rtlsdr_get_usb_strings(self, dev, manufacturer, product, serial):
        if isinstance(self.opened_identity, int):
            return self.opened_identity
        manufacturer.value, product.value, serial.value = self.opened_identity
        return 0

    def rtlsdr_get_tuner_type(self, dev):
        return 5

    def rtlsdr_get_tuner_gains(self, dev, pointer):
        if pointer is not None:
            pointer[:] = self.gains
        return len(self.gains)

    def rtlsdr_set_sample_rate(self, dev, rate):
        self.calls.append(("set_sample_rate", rate))
        self.rate = rate
        return self.fail.get("set_sample_rate", 0)

    def rtlsdr_get_sample_rate(self, dev):
        return self.rate

    def rtlsdr_set_freq_correction(self, dev, ppm):
        self.calls.append(("set_freq_correction", ppm))
        if "set_freq_correction" in self.fail:
            return self.fail["set_freq_correction"]
        if self.ppm == ppm:
            return -2
        self.ppm = ppm
        return 0

    def rtlsdr_get_freq_correction(self, dev):
        return self.ppm

    def rtlsdr_read_sync(self, dev, buf, length, nread):
        self.calls.append(("read_sync", length))
        size = length if self.short is None else self.short
        if 0 < size <= length:
            raw = (self.payload * ((size + len(self.payload) - 1) // len(self.payload)))[:size]
            ct.memmove(buf, raw, size)
        ct.cast(nread, ct.POINTER(ct.c_int))[0] = size
        return self.fail.get("read_sync", 0)

    def rtlsdr_read_async(self, dev, callback, context, buffers, length):
        self.calls.append(("read_async", buffers, length))
        self.async_cancel.clear()
        if "read_async" in self.fail:
            return self.fail["read_async"]
        size = length if self.async_length is None else self.async_length
        raw = (self.payload * ((size + len(self.payload) - 1) // len(self.payload)))[:size]
        buffer = (ct.c_ubyte * len(raw)).from_buffer_copy(raw)
        while not self.async_cancel.wait(0 if self.async_burst else 0.001):
            callback(buffer, size, context)
        self.calls.append(("async_end",))
        return 0

    def rtlsdr_cancel_async(self, dev):
        self.calls.append(("cancel_async",))
        self.async_cancel.set()
        return 0

    def __getattr__(self, name):
        if not name.startswith("rtlsdr_"):
            raise AttributeError(name)
        name = name[7:]

        def call(dev, *args):
            self.calls.append((name, *args))
            return self.fail.get(name, 0)
        return call


class DeviceSelectionTests(unittest.TestCase):
    def test_list_devices_keeps_exact_identities_without_claiming_a_receiver(self):
        lib = FakeRTL()
        lib.identities = [(b"HackerGadgets", b"AIO_V2 Ext", b"00123"),
                          (b"RTLSDRBlog", b"Blog V4", b"serial with spaces\n")]
        with patch("hog.aiov2._library", return_value=lib):
            entries = list_devices()
        self.assertEqual(entries, [RTLDeviceInfo(0, "HackerGadgets", "AIO_V2 Ext", "00123"),
                                   RTLDeviceInfo(1, "RTLSDRBlog", "Blog V4", "serial with spaces\n")])
        self.assertEqual(lib.calls, [])

    def test_list_devices_reports_unreadable_identity_without_fabricating_serial(self):
        lib = FakeRTL()
        lib.identities = [-3, (b"HackerGadgets", b"AIO", b"readable")]
        with patch("hog.aiov2._library", return_value=lib):
            entries = list_devices()
        self.assertEqual((entries[0].manufacturer, entries[0].product, entries[0].serial), ("", "", ""))
        self.assertIn("-3", entries[0].error)
        self.assertEqual(entries[1].serial, "readable")
        self.assertEqual(lib.calls, [])

    def test_list_devices_handles_no_receivers(self):
        lib = FakeRTL()
        lib.identities = []
        with patch("hog.aiov2._library", return_value=lib):
            self.assertEqual(list_devices(), [])

    def test_serial_is_resolved_again_when_usb_indices_change(self):
        lib = FakeRTL()
        other = (b"HackerGadgets", b"AIO", b"other")
        selected = (b"RTLSDRBlog", b"Blog V4", b"00123")
        for identities, expected_index in (([other, selected], 1), ([selected, other], 0)):
            with self.subTest(expected_index=expected_index):
                lib.identities = identities
                lib.opened_identity = None
                radio = _RTLDevice(device=99, lib=lib, serial="00123")
                try:
                    info, port = radio.open()
                    self.assertEqual(radio.index, expected_index)
                    self.assertIn(("open", expected_index), lib.calls)
                    self.assertIn("00123", port)
                    self.assertNotIn("HF_DIRECT", info.caps)
                finally:
                    radio.close()
                lib.calls.clear()

    def test_serial_rechecks_open_handle_before_configuring_after_usb_reorder(self):
        lib = FakeRTL()
        lib.identities = [(b"HackerGadgets", b"AIO", b"selected")]
        lib.opened_identity = (b"RTLSDRBlog", b"Blog V4", b"unexpected")
        with self.assertRaisesRegex(HogError, "devices changed"):
            _RTLDevice(lib=lib, serial="selected", ppm=12).open()
        self.assertEqual(lib.calls, [("open", 0), ("close",)])

    def test_unreadable_open_handle_closes_before_any_configuration(self):
        lib = FakeRTL()
        lib.opened_identity = -3
        with self.assertRaisesRegex(HogError, "identity unavailable"):
            _RTLDevice(lib=lib).open()
        self.assertEqual(lib.calls, [("open", 0), ("close",)])

    def test_index_selection_uses_open_handle_identity_for_hf_path_and_label(self):
        lib = FakeRTL()
        lib.opened_identity = (b"RTLSDRBlog", b"Blog V4", b"actual-device")
        radio = _RTLDevice(lib=lib)
        try:
            info, port = radio.open()
            self.assertNotIn("HF_DIRECT", info.caps)
            self.assertIn("actual-device", port)
            self.assertNotIn("25120901", port)
            lib.calls.clear()
            radio.set_freq(7.1)
            self.assertNotIn(("set_direct_sampling", 2), lib.calls)
        finally:
            radio.close()

    def test_serial_rejects_missing_partial_and_duplicate_matches_before_open(self):
        lib = FakeRTL()
        for identities, serial, error in (([(b"M", b"P", b"00123")], "123", "no RTL-SDR"),
                                          ([(b"M", b"P", b"same")] * 2, "same", "multiple"),
                                          ([-1], "missing", "could not be read")):
            with self.subTest(serial=serial):
                lib.identities = identities
                with self.assertRaisesRegex(HogError, error):
                    _RTLDevice(lib=lib, serial=serial).open()
                self.assertEqual(lib.calls, [])

    def test_index_selection_rejects_unknown_identity_before_guessing_hf_path(self):
        lib = FakeRTL()
        lib.identities = [-3]
        with self.assertRaisesRegex(HogError, "identity unavailable"):
            _RTLDevice(lib=lib).open()
        self.assertEqual(lib.calls, [])

    def test_serial_and_ppm_validation_happens_before_loading_native_driver(self):
        for options in ({"serial": ""}, {"serial": 1}, {"serial": b"123"},
                        {"ppm": True}, {"ppm": 1.5}, {"ppm": -1001}, {"ppm": 1001}):
            with self.subTest(options=options), patch("hog.aiov2._library") as library:
                for cls in (AIOV2Radio, _RTLDevice):
                    with self.assertRaises(HogError):
                        cls(**options)
                library.assert_not_called()


class NativeBindingTests(unittest.TestCase):
    def driver(self):
        lib = FakeRTL()
        radio = _RTLDevice(lib=lib)
        radio.open()
        self.addCleanup(radio.close)
        lib.calls.clear()
        return radio, lib

    def test_device_count_does_not_open_a_radio(self):
        lib = FakeRTL()
        with patch("hog.aiov2._library", return_value=lib):
            self.assertEqual(device_count(), 1)
        self.assertEqual(lib.calls, [])

    def test_open_reports_actual_gain_table_and_receiver_identity(self):
        lib = FakeRTL()
        radio = _RTLDevice(lib=lib)
        try:
            info, port = radio.open()
            self.assertEqual(info.limits["gain_values"], lib.gains)
            self.assertEqual(info.limits["gain"], (0, 4, 1))
            self.assertIn("25120901", port)
            self.assertIn("R820T/R860", info.family)
            self.assertIn("HF_DIRECT", info.caps)
            self.assertFalse(info.caps & {"CSPEC", "GFSKPKT", "SURVEY", "DEMODFM", "LED"})
        finally:
            radio.close()

    def test_fractional_tuning_and_hf_direct_path_are_preserved(self):
        radio, lib = self.driver()
        radio.set_freq(118.125)
        self.assertIn(("set_center_freq", 118125000), lib.calls)
        self.assertEqual(radio.mhz, 118.125)
        radio.set_freq(7.1)
        radio.set_freq(98.5)
        self.assertEqual([item for item in lib.calls if item[0] == "set_direct_sampling"],
                         [("set_direct_sampling", 2), ("set_direct_sampling", 0)])

    def test_direct_sampling_follows_the_dial_when_the_lo_is_offset(self):
        radio, lib = self.driver()
        radio.set_freq(28.75, path_mhz=29.0)
        self.assertNotIn(("set_direct_sampling", 2), lib.calls)
        self.assertEqual((radio.direct, radio.mhz), (0, 28.75))
        lib.calls.clear()
        radio.set_freq(6.85, path_mhz=7.1)
        self.assertIn(("set_direct_sampling", 2), lib.calls)
        self.assertEqual(radio.direct, 2)
        self.assertNotIn(("set_direct_sampling", 1), lib.calls)
        lib.calls.clear()
        radio.set_freq(144.75, path_mhz=145.0)
        self.assertEqual([item for item in lib.calls if item[0] == "set_direct_sampling"],
                         [("set_direct_sampling", 0)])
        self.assertEqual(radio.mhz, 144.75)

    def test_blog_v4_upconverter_does_not_select_hf_direct_sampling(self):
        lib = FakeRTL()
        lib.manufacturer, lib.product = b"RTLSDRBlog", b"Blog V4"
        radio = _RTLDevice(lib=lib)
        try:
            info, _ = radio.open()
            self.assertNotIn("HF_DIRECT", info.caps)
            lib.calls.clear()
            radio.set_freq(7.1)
            self.assertNotIn(("set_direct_sampling", 2), lib.calls)
        finally:
            radio.close()

    def test_manual_gain_index_uses_irregular_native_gain(self):
        radio, lib = self.driver()
        radio.gain_manual(3)
        self.assertIn(("set_tuner_gain", 280), lib.calls)
        self.assertIn(("set_tuner_gain_mode", 1), lib.calls)
        self.assertIn(("set_agc_mode", 0), lib.calls)
        for bad in (-1, 5, 1.2, True):
            with self.subTest(bad=bad), self.assertRaises(HogError):
                radio.gain_manual(bad)

    def test_hf_gain_is_deferred_and_restored_after_tuner_reinitialization(self):
        radio, lib = self.driver()
        radio.set_freq(7.1)
        lib.calls.clear()
        radio.gain_manual(3)
        self.assertEqual(lib.calls, [("set_agc_mode", 0)])
        lib.calls.clear()
        radio.set_freq(100.1)
        self.assertEqual(lib.calls[:2], [("set_center_freq", 100100000), ("set_direct_sampling", 0)])
        self.assertIn(("set_tuner_gain_mode", 1), lib.calls)
        self.assertIn(("set_tuner_gain", 280), lib.calls)
        self.assertIn(("set_tuner_bandwidth", 0), lib.calls)

    def test_initial_open_does_not_retune_uninitialized_zero_frequency(self):
        lib = FakeRTL()
        radio = _RTLDevice(lib=lib)
        try:
            radio.open()
            self.assertNotIn(("set_direct_sampling", 0), lib.calls)
        finally:
            radio.close()

    def test_frequency_correction_applies_after_valid_tune_and_reports_effective_ppm(self):
        for ppm in (-1000, -17, 23, 1000):
            with self.subTest(ppm=ppm):
                lib = FakeRTL()
                radio = _RTLDevice(lib=lib, ppm=ppm)
                try:
                    info, _ = radio.open()
                    self.assertEqual(info.limits["ppm"], ppm)
                    self.assertEqual(lib.ppm, ppm)
                    self.assertLess(lib.calls.index(("set_center_freq", 98_000_000)),
                                    lib.calls.index(("set_freq_correction", ppm)))
                    radio.set_freq(7.1)
                    radio.set_freq(98.5)
                    self.assertEqual(lib.ppm, ppm)
                finally:
                    radio.close()

    def test_unchanged_positive_negative_and_zero_correction_skip_duplicate_set(self):
        for ppm in (-12, 0, 12):
            with self.subTest(ppm=ppm):
                lib = FakeRTL()
                lib.ppm = ppm
                radio = _RTLDevice(lib=lib, ppm=ppm)
                try:
                    info, _ = radio.open()
                    self.assertEqual(info.limits["ppm"], ppm)
                    self.assertFalse(any(call[0] == "set_freq_correction" for call in lib.calls))
                finally:
                    radio.close()

    def test_failed_correction_and_readback_mismatch_close_native_handle(self):
        for mismatch in (False, True):
            with self.subTest(mismatch=mismatch):
                lib = FakeRTL()
                if mismatch:
                    lib.rtlsdr_get_freq_correction = lambda dev: 0
                else:
                    lib.fail["set_freq_correction"] = -1
                radio = _RTLDevice(lib=lib, ppm=23)
                with self.assertRaises(OSError):
                    radio.open()
                self.assertEqual([call for call in lib.calls if call[0] == "close"], [("close",)])

    def test_capture_is_signed_interleaved_iq_and_discards_settling_samples(self):
        radio, lib = self.driver()
        radio.set_freq(100.125)
        cap = radio.capture(256, 1)
        self.assertEqual((cap.n, cap.rate_hz, cap.mhz), (256, 2048000, 100.125))
        expected = (np.frombuffer(bytes(range(256)) * 2, dtype=np.uint8).astype(np.int16) - 128).astype(np.int8)
        np.testing.assert_array_equal(np.frombuffer(cap.iq, dtype=np.int8), expected)
        self.assertEqual([c for c in lib.calls if c[0] == "read_sync"],
                         [("read_sync", 32768), ("read_sync", 512)])
        self.assertEqual(radio.bytes_in, 33280)
        lib.calls.clear()
        radio.capture(1, 1)
        self.assertEqual([c for c in lib.calls if c[0] == "read_sync"], [("read_sync", 512)])
        self.assertEqual(lib.calls[0], ("reset_buffer",))

    def test_short_reads_are_completed_but_broken_sample_pairs_are_rejected(self):
        radio, lib = self.driver()
        radio.settle = False
        lib.short = 256
        first = radio.capture(129, 0)
        self.assertIsInstance(first.iq, bytes)
        self.assertEqual([c for c in lib.calls if c[0] == "read_sync"],
                         [("read_sync", 512), ("read_sync", 512)])
        lib.short = None
        lib.payload = b"\x80"
        second = radio.capture(129, 0)
        self.assertIsInstance(second.iq, bytes)
        self.assertEqual(second.iq, bytes(258))
        self.assertEqual(first.iq, bytes((i % 256) ^ 128 for i in range(258)))
        for bad in (0, 3, 1024):
            lib.short = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(OSError, "malformed"):
                radio.capture(256, 0)

    def test_stream_retains_usb_packet_tail_and_does_not_reset_between_blocks(self):
        radio, lib = self.driver()
        first = radio.read_stream(129, 0)
        second = radio.read_stream(129, 0)
        self.assertIsInstance(first.iq, bytes)
        self.assertIsInstance(second.iq, bytes)
        expected = (np.arange(516, dtype=np.int16) % 256 - 128).astype(np.int8)
        np.testing.assert_array_equal(np.frombuffer(first.iq + second.iq, dtype=np.int8), expected)
        self.assertEqual([c for c in lib.calls if c[0] == "reset_buffer"], [("reset_buffer",)])
        self.assertEqual([c for c in lib.calls if c[0] == "read_async"], [("read_async", 12, 32768)])
        self.assertEqual([c for c in lib.calls if c[0] == "read_sync"], [])

    def test_settings_snapshot_and_sync_end_previous_stream_continuity(self):
        radio, lib = self.driver()
        for operation in (lambda: radio.set_freq(100.1), lambda: radio.gain_manual(2),
                          lambda: radio.bandwidth(0), lambda: radio.capture(256, 0), radio.sync):
            with self.subTest(operation=operation):
                radio.read_stream(129, 0)
                operation()
                lib.calls.clear()
                cap = radio.read_stream(129, 0)
                self.assertEqual(lib.calls[0], ("reset_buffer",))
                self.assertEqual(cap.iq[:4], bytes((128, 129, 130, 131)))
        lib.calls.clear()
        radio.read_stream(129, 1)
        self.assertIn(("reset_buffer",), lib.calls)
        self.assertIn(("read_async", 12, 32768), lib.calls)

    def test_async_reader_joins_before_native_mutation_and_close(self):
        operations = (("set_center_freq", lambda r: r.set_freq(100.1)),
                      ("set_agc_mode", lambda r: r.gain_manual(2)),
                      ("set_tuner_bandwidth", lambda r: r.bandwidth(0)),
                      ("set_sample_rate", lambda r: r.read_stream(129, 1)),
                      ("reset_buffer", lambda r: r.sync()),
                      ("read_sync", lambda r: r.capture(256, 0)),
                      ("close", lambda r: r.close()))
        for command, operation in operations:
            with self.subTest(command=command):
                radio, lib = self.driver()
                radio.read_stream(129, 0)
                lib.calls.clear()
                operation(radio)
                names = [call[0] for call in lib.calls]
                self.assertLess(names.index("cancel_async"), names.index("async_end"))
                self.assertLess(names.index("async_end"), names.index(command))

    def test_async_overflow_and_native_failure_are_reported_without_silent_sample_loss(self):
        radio, lib = self.driver()
        lib.async_burst = True
        radio._start_stream()
        self.assertTrue(radio._async_done.wait(1))
        with self.assertRaisesRegex(OSError, "overflowed"):
            radio._read_async(2)
        radio._stop_stream()
        lib.fail["read_async"] = -7
        radio._start_stream()
        self.assertTrue(radio._async_done.wait(1))
        with self.assertRaisesRegex(OSError, "failed.*-7"):
            radio._read_async(2)

    def test_stream_buffers_decoder_write_delay_without_losing_iq(self):
        # Model the maximum decoder write delay without wall-clock sleeps.
        # This also covers the shorter audio-write and UI scheduling stalls.
        for rate, rate_hz in AIOV2_PROFILE.rates.items():
            with self.subTest(rate=rate):
                radio, lib = self.driver()
                radio._set_rate(rate)
                radio.settle = False
                thread = Mock()
                thread.is_alive.return_value = False
                with patch("hog.aiov2.threading.Thread", return_value=thread):
                    radio._start_stream()
                buffers = math.ceil(0.75 * rate_hz * 2 / STREAM_BUFFER_BYTES)
                chunks = []
                for index in range(buffers):
                    raw = bytes((index, 255 - index)) * (STREAM_BUFFER_BYTES // 2)
                    chunks.append(raw)
                    buffer = (ct.c_ubyte * len(raw)).from_buffer_copy(raw)
                    radio._async_callback(buffer, len(raw), None)
                self.assertIsNone(radio._async_error)
                self.assertNotIn(("cancel_async",), lib.calls)
                # Vary consumer block boundaries (aircraft, audio, then tail)
                # to detect dropped, duplicated, or reordered samples.
                remaining = buffers * STREAM_BUFFER_BYTES // 2
                received = []
                for size in (131_072, 240_000):
                    count = min(size, remaining)
                    received.append(radio.read_stream(count, rate).iq)
                    remaining -= count
                while remaining:
                    count = min(129_001, remaining)
                    received.append(radio.read_stream(count, rate).iq)
                    remaining -= count
                expected = b"".join(chunks).translate(bytes(value ^ 128 for value in range(256)))
                self.assertEqual(b"".join(received), expected)
                # The reserve remains bounded: prolonged starvation must be
                # visible, never silently discard samples and join timelines.
                for _ in range(2 * buffers + 1):
                    radio._async_callback(buffer, len(raw), None)
                with self.assertRaisesRegex(OSError, "overflowed"):
                    radio.read_stream(129, rate)
                self.assertIn(("cancel_async",), lib.calls)

    def test_async_malformed_callback_is_rejected(self):
        radio, lib = self.driver()
        lib.async_length = 3
        radio._start_stream()
        self.assertTrue(radio._async_done.wait(1))
        with self.assertRaisesRegex(OSError, "malformed"):
            radio._read_async(2)

    def test_stopped_async_reader_does_not_serve_buffered_tail_as_live_samples(self):
        radio, lib = self.driver()
        radio.read_stream(129, 0)
        self.assertGreater(len(radio._read_tail), 258)
        # Model a reader returning success unexpectedly, without an explicit
        # stop_stream() that would clear the tail and restart acquisition.
        lib.async_cancel.set()
        self.assertTrue(radio._async_done.wait(1))
        with self.assertRaisesRegex(OSError, "reader stopped"):
            radio.read_stream(129, 0)

    def test_stuck_async_reader_prevents_closing_its_native_handle(self):
        radio, lib = self.driver()
        thread = Mock()
        thread.is_alive.return_value = True
        radio._async_thread = thread
        radio._async_callback = object()
        try:
            with patch("hog.aiov2.time.monotonic", side_effect=[0, 0, 1]):
                with self.assertRaisesRegex(OSError, "did not stop"):
                    radio.close()
            self.assertEqual(radio.dev.value, 123)
            self.assertNotIn(("close",), lib.calls)
            self.assertIs(radio._async_thread, thread)
            self.assertIsNotNone(radio._async_callback)
        finally:
            radio._async_thread = None

    def test_failed_open_configuration_closes_native_handle(self):
        lib = FakeRTL()
        lib.fail["set_sample_rate"] = -1
        radio = _RTLDevice(lib=lib)
        with self.assertRaises(OSError):
            radio.open()
        self.assertEqual([c for c in lib.calls if c[0] == "close"], [("close",)])
        radio.close()
        self.assertEqual([c for c in lib.calls if c[0] == "close"], [("close",)])

    def test_invalid_frequency_rate_bandwidth_and_capture_are_rejected(self):
        radio, lib = self.driver()
        for value in (float("nan"), float("inf"), 0, 1740.001):
            with self.subTest(value=value), self.assertRaises(HogError):
                radio.set_freq(value)
        for path in (float("nan"), float("inf"), 0.05, 1740.001):
            with self.subTest(path=path), self.assertRaisesRegex(HogError, "path frequency"):
                radio.set_freq(100.0, path_mhz=path)
        self.assertEqual(radio.mhz, 98.0)
        for args in ((0, 0), (262145, 0), (1, 10)):
            with self.subTest(args=args), self.assertRaises(HogError):
                radio.capture(*args)
        with self.assertRaises(HogError):
            radio.bandwidth(20)
        self.assertEqual(lib.calls, [])

    def test_if_filter_steps_are_written_and_a_repeat_does_not_stop_the_stream(self):
        radio, lib = self.driver()
        radio.bandwidth(350_000)
        self.assertIn(("set_tuner_bandwidth", 350_000), lib.calls)
        radio.read_stream(129, 0)
        lib.calls.clear()
        radio.bandwidth(350_000)
        self.assertEqual(lib.calls, [])
        radio.bandwidth(1_200_000)
        self.assertEqual([call[0] for call in lib.calls if call[0] in ("cancel_async", "set_tuner_bandwidth")],
                         ["cancel_async", "set_tuner_bandwidth"])
        self.assertIn(("set_tuner_bandwidth", 1_200_000), lib.calls)

    def test_hf_direct_sampling_defers_the_filter_and_restores_it_with_the_tuner(self):
        radio, lib = self.driver()
        radio.bandwidth(700_000)
        lib.calls.clear()
        radio.set_freq(7.1)
        self.assertNotIn("set_tuner_bandwidth", [call[0] for call in lib.calls])
        lib.calls.clear()
        radio.set_freq(100.1)
        self.assertIn(("set_tuner_bandwidth", 700_000), lib.calls)

    def test_missing_tuner_bandwidth_symbol_rejects_a_manual_filter(self):
        class HiddenBandwidth:
            def __init__(self, lib):
                self._lib = lib

            def __getattr__(self, name):
                if name == "rtlsdr_set_tuner_bandwidth":
                    raise AttributeError(name)
                return getattr(self._lib, name)

        radio = _RTLDevice(lib=HiddenBandwidth(FakeRTL()))
        try:
            radio.open()
            radio.bandwidth(0)
            with self.assertRaisesRegex(HogError, "no tuner-bandwidth control"):
                radio.bandwidth(350_000)
            self.assertEqual(radio.bw_hz, 0)
        finally:
            radio.close()


class SpectrumTests(unittest.TestCase):
    def test_positive_iq_tone_is_above_centre_at_expected_level(self):
        nfft, navg, offset = 512, 4, 37
        tone = 64 * np.exp(2j * np.pi * offset * np.arange(nfft * navg) / nfft)
        iq = np.column_stack((tone.real, tone.imag)).round().astype(np.int8).tobytes()
        radio = AIOV2Radio()
        radio.capture = Mock(return_value=Capture(nfft * navg, 2400000, 100.125, iq))
        spectrum = radio.spec(0, nfft, navg)
        db = np.array(spectrum.as_db())
        self.assertEqual(np.argmax(db), nfft // 2 + offset)
        self.assertAlmostEqual(db.max(), -6.02, delta=0.1)
        self.assertEqual((spectrum.mhz, spectrum.rate_hz), (100.125, 2400000))

    def test_fractional_sweep_centres_and_cancel_between_steps(self):
        radio = AIOV2Radio()
        radio.set_freq = Mock()
        radio.spec = Mock(return_value="spectrum")
        result = radio.sweep(88.5, 90.5, 1, 0, 512, 4)
        self.assertEqual(result, ["spectrum"] * 3)
        self.assertEqual([call.args[0] for call in radio.set_freq.call_args_list], [88.5, 89.5, 90.5])
        radio.cancelled = Mock(side_effect=(False, True))
        radio.set_freq.reset_mock()
        with self.assertRaises(HogCancelled):
            radio.sweep(88.5, 90.5, 1, 0, 512, 4)
        self.assertEqual(radio.set_freq.call_count, 1)


class WorkerTransportTests(unittest.TestCase):
    def radio(self, timeout=0.5):
        # Reply ordering uses real receive threads; leave room for scheduling
        # and collection during the full suite. Timeout tests set their budget.
        radio = AIOV2Radio(timeout=timeout)
        radio._connection = Mock()
        radio._process = Mock()
        radio._process.is_alive.return_value = True
        return radio

    def test_cancel_terminates_native_owner_without_closing_its_handle_in_parent(self):
        radio = self.radio()
        process, connection = radio._process, radio._connection
        process.is_alive.side_effect = [True, False, False]
        radio.cancelled = lambda: True
        with self.assertRaises(HogCancelled):
            radio.capture(16384, 0)
        process.terminate.assert_called_once()
        process.join.assert_called_once_with(0.25)
        connection.send.assert_not_called()
        self.assertIsNone(radio._process)
        self.assertIsNone(radio._connection)

    def test_stream_reads_use_bounded_worker_transport(self):
        radio = self.radio()
        radio._connection.poll.return_value = True
        capture = Capture(129, 2400000, 97.75, bytes(258))
        radio._connection.recv.return_value = ("ok", capture, 512)
        self.assertIs(radio.read_stream(129, 0), capture)
        self.assertEqual([call.args[0] for call in radio._connection.send.call_args_list],
                         [("read_stream", (129, 0)), ("read_stream", (129, 0))])
        self.assertEqual(radio._stream_pending, (129, 0))
        radio._connection.send.reset_mock()
        self.assertIs(radio.read_stream(129, 0), capture)
        radio._connection.send.assert_called_once_with(("read_stream", (129, 0)))

    def test_probe_read_without_prefetch_stops_at_once_and_later_reads_pipeline_again(self):
        radio = self.radio()
        connection = radio._connection
        connection.poll.return_value = True
        capture = Capture(129, 2400000, 97.75, bytes(258))
        connection.recv.side_effect = [("ok", capture, 512), ("ok", None, 512),
                                       ("ok", capture, 1024), ("ok", capture, 1536)]
        self.assertIs(radio.read_stream(129, 0, prefetch=False), capture)
        self.assertIsNone(radio._stream_pending)
        connection.send.assert_called_once_with(("read_stream", (129, 0)))
        # The stop does not wait for a block that would only be discarded.
        radio.stop_stream()
        self.assertEqual(connection.recv.call_count, 2)
        self.assertEqual(connection.send.call_args.args[0], ("stop_stream", ()))
        connection.send.reset_mock()
        self.assertIs(radio.read_stream(129, 0), capture)
        self.assertEqual([call.args[0] for call in connection.send.call_args_list],
                         [("read_stream", (129, 0)), ("read_stream", (129, 0))])
        self.assertEqual(radio._stream_pending, (129, 0))

    def test_set_freq_forwards_the_dial_when_the_lo_is_offset(self):
        radio = self.radio()
        radio._connection.poll.return_value = True
        radio._connection.recv.return_value = ("ok", None, 0)
        radio.set_freq(6.75, path_mhz=7.0)
        radio._connection.send.assert_called_once_with(("set_freq", (6.75, 7.0)))
        self.assertEqual(radio.mhz, 6.75)
        radio._connection.send.reset_mock()
        radio.set_freq(98.0)
        radio._connection.send.assert_called_once_with(("set_freq", (98.0,)))
        self.assertEqual(radio.mhz, 98.0)

    def test_set_freq_rejects_a_path_outside_the_span_before_the_worker(self):
        radio = self.radio()
        radio.mhz = 100.0
        for path in (float("nan"), float("inf"), 0.0, 1740.001):
            with self.subTest(path=path), self.assertRaisesRegex(HogError, "path frequency"):
                radio.set_freq(100.0, path_mhz=path)
        radio._connection.send.assert_not_called()
        self.assertEqual(radio.mhz, 100.0)

    def test_prefetched_audio_reply_is_drained_before_control_or_snapshot(self):
        for operation in ("set_freq", "capture", "sync", "stop_stream"):
            with self.subTest(operation=operation):
                radio = self.radio()
                connection = radio._connection
                connection.poll.return_value = True
                stream = Capture(129, 2400000, 97.75, bytes(258))
                snapshot = Capture(256, 2048000, 98.0, bytes(512))
                connection.recv.side_effect = [("ok", stream, 512), ("ok", stream, 1024),
                                               ("ok", snapshot if operation == "capture" else None, 2048)]
                radio.read_stream(129, 0)
                if operation == "capture":
                    self.assertIs(radio.capture(256, 1), snapshot)
                elif operation == "set_freq":
                    radio.set_freq(98.0)
                    self.assertEqual(radio.mhz, 98.0)
                else:
                    getattr(radio, operation)()
                self.assertEqual(connection.recv.call_count, 3)
                self.assertEqual(connection.send.call_args_list[-1].args[0][0], operation)
                self.assertIsNone(radio._stream_pending)

    def test_explicit_stream_stop_releases_native_producer_and_restart_resets(self):
        lib = FakeRTL()
        radio = _RTLDevice(lib=lib)
        radio.open()
        self.addCleanup(radio.close)
        radio.read_stream(129, 0)
        radio.stop_stream()
        self.assertIsNone(radio._async_thread)
        self.assertIsNone(radio._async_callback)
        self.assertEqual(radio._read_tail, b"")
        self.assertFalse(radio._stream_active)
        lib.calls.clear()
        radio.read_stream(129, 0)
        self.assertEqual(lib.calls[0], ("reset_buffer",))

    def test_stream_parameter_change_discards_old_prefetch_before_new_read(self):
        radio = self.radio()
        connection = radio._connection
        connection.poll.return_value = True
        old = Capture(129, 2400000, 97.75, bytes(258))
        new = Capture(256, 2048000, 97.75, bytes(512))
        connection.recv.side_effect = [("ok", old, 512), ("ok", old, 1024), ("ok", new, 2048)]
        radio.read_stream(129, 0)
        self.assertIs(radio.read_stream(256, 1), new)
        self.assertEqual(radio._stream_pending, (256, 1))

    def test_cancellation_discards_prefetch_and_closes_owner(self):
        radio = self.radio()
        radio._stream_pending = (129, 0)
        radio.cancelled = lambda: True
        radio._process.is_alive.side_effect = [True, False, False]
        with self.assertRaises(HogCancelled):
            radio.read_stream(129, 0)
        self.assertIsNone(radio._stream_pending)
        self.assertIsNone(radio._connection)

    def test_close_consumes_pending_stream_reply_before_close_reply(self):
        radio = self.radio()
        connection, process = radio._connection, radio._process
        radio._stream_pending = (129, 0)
        radio.cancelled = lambda: True
        connection.poll.return_value = True
        connection.recv.side_effect = [("ok", Capture(129, 2400000, 97.75, bytes(258)), 512),
                                       ("ok", None, 512)]
        process.is_alive.side_effect = [True, False, False, False]
        radio.close()
        self.assertEqual(connection.recv.call_count, 2)
        connection.send.assert_called_once_with(("close", ()))
        self.assertIsNone(radio._stream_pending)

    def test_each_open_passes_serial_and_correction_into_new_worker(self):
        radio = AIOV2Radio(serial="00123", ppm=-17)
        context = Mock()
        children = [Mock(), Mock()]
        context.Pipe.side_effect = [(Mock(), child) for child in children]
        context.Process.return_value.is_alive.return_value = False
        with patch("hog.aiov2.multiprocessing.get_context", return_value=context), \
                patch.object(radio, "_reply", return_value=(DeviceInfo(), "USB 1 / 00123")):
            try:
                radio.open()
                radio.open()
            finally:
                radio.close()
        self.assertEqual([call.kwargs["args"] for call in context.Process.call_args_list],
                         [(children[0], 0, "00123", -17), (children[1], 0, "00123", -17)])
        self.assertEqual(context.Process.return_value.start.call_count, 2)
        for child in children:
            child.close.assert_called_once()

    def test_deadline_aborts_worker_and_prevents_late_reply_reuse(self):
        radio = self.radio()
        process, connection = radio._process, radio._connection
        connection.poll.return_value = False
        process.is_alive.side_effect = [True, False, False]
        with patch("hog.aiov2.time.monotonic", side_effect=[0, 1]):
            with self.assertRaisesRegex(OSError, "USB timeout"):
                radio.capture(16384, 0)
        process.terminate.assert_called_once()
        connection.close.assert_called_once()
        with self.assertRaisesRegex(OSError, "not open"):
            radio.set_freq(98.5)

    def test_partial_reply_cannot_bypass_worker_timeout(self):
        radio = self.radio(timeout=0.01)
        process, connection = radio._process, radio._connection
        reading, release = threading.Event(), threading.Event()
        connection.poll.return_value = True
        process.is_alive.side_effect = [True, False, False]

        def partial_reply():
            reading.set()
            release.wait(1)
            return "ok", Capture(256, 2400000, 98.0, bytes(512)), 512

        connection.recv.side_effect = partial_reply
        try:
            with self.assertRaisesRegex(OSError, "USB timeout"):
                radio.capture(256, 0)
            self.assertTrue(reading.is_set())
            process.terminate.assert_called_once()
            self.assertIsNone(radio._connection)
        finally:
            release.set()

    def test_partial_reply_remains_cancellable(self):
        radio = self.radio()
        radio.timeout = 2
        process, connection = radio._process, radio._connection
        reading, release = threading.Event(), threading.Event()
        connection.poll.return_value = True
        process.is_alive.side_effect = [True, False, False]
        radio.cancelled = reading.is_set

        def partial_reply():
            reading.set()
            release.wait(1)
            return "ok", Capture(256, 2400000, 98.0, bytes(512)), 512

        connection.recv.side_effect = partial_reply
        try:
            with self.assertRaises(HogCancelled):
                radio.capture(256, 0)
            process.terminate.assert_called_once()
            self.assertIsNone(radio._connection)
        finally:
            release.set()

    def test_configuration_rejection_preserves_worker_but_usb_error_closes_it(self):
        radio = self.radio()
        connection, process = radio._connection, radio._process
        connection.poll.return_value = True
        connection.recv.return_value = ("hog", "unsupported", 123)
        with self.assertRaises(HogError):
            radio.bandwidth(20)
        self.assertIs(radio._connection, connection)
        self.assertEqual(radio.bytes_in, 123)
        connection.recv.return_value = ("os", "device removed", 123)
        process.is_alive.side_effect = [True, False, False]
        with self.assertRaisesRegex(OSError, "device removed"):
            radio.capture(16384, 0)
        self.assertIsNone(radio._connection)

    def test_stuck_worker_uses_kill_after_bounded_terminate_wait(self):
        radio = self.radio()
        process = radio._process
        process.is_alive.side_effect = [True, True, False]
        radio._abort()
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual([call.args for call in process.join.call_args_list], [(0.25,), (0.25,)])

    def test_surviving_worker_keeps_ownership_across_cancel_close_and_open(self):
        radio = self.radio()
        process, connection = radio._process, radio._connection
        process.is_alive.return_value = True  # Kernel wait survives SIGKILL.
        radio.cancelled = lambda: True
        with self.assertRaisesRegex(HogError, "stop unconfirmed"):
            radio.capture(256, 0)
        self.assertIs(radio._process, process)
        self.assertTrue(radio._stop_unconfirmed)
        self.assertIsNone(radio._connection)
        connection.close.assert_called_once()
        process.close.assert_not_called()
        process.kill.assert_called_once()
        self.assertEqual([call.args for call in process.join.call_args_list], [(0.25,), (0.25,)])
        radio.cancelled = lambda: False
        with self.assertRaisesRegex(HogError, "stop unconfirmed"):
            radio.set_freq(98.5)
        # Cleanup cannot turn the lost acknowledgement into an idle receiver.
        for _ in range(2):
            with self.assertRaisesRegex(HogError, "stop unconfirmed"):
                radio.close()
        with patch("hog.aiov2.multiprocessing.get_context") as context:
            with self.assertRaisesRegex(HogError, "stop unconfirmed"):
                radio.open()
            context.assert_not_called()
        self.assertIs(radio._process, process)

    def test_cleanup_can_confirm_a_previously_stuck_worker_has_exited(self):
        radio = self.radio()
        process = radio._process
        with self.assertRaises(HogError):
            radio._abort()
        process.is_alive.return_value = False
        radio.close()
        self.assertIsNone(radio._process)
        self.assertFalse(radio._stop_unconfirmed)
        process.close.assert_called_once()
        radio.close()  # Confirmed stop is idempotent.

    def test_late_worker_exit_turns_a_blocked_read_into_a_disconnect(self):
        radio = self.radio()
        process, connection = radio._process, radio._connection
        connection.poll.return_value = False
        with patch("hog.aiov2.time.monotonic", side_effect=[0, 1]):
            with self.assertRaisesRegex(HogError, "stop unconfirmed"):
                radio.capture(256, 0)
        with self.assertRaisesRegex(HogError, "stop unconfirmed"):
            radio.capture(256, 0)
        process.is_alive.return_value = False
        # The engine retries HogError in place. OSError requests a reopen.
        with self.assertRaises(OSError):
            radio.capture(256, 0)
        process.close.assert_called_once()
        connection.send.assert_called_once()

    def test_close_is_bounded_and_idempotent(self):
        radio = self.radio()
        process, connection = radio._process, radio._connection
        connection.poll.return_value = True
        connection.recv.return_value = ("ok", None, 0)
        process.is_alive.side_effect = [True, False, False, False]
        radio.close()
        radio.close()
        connection.send.assert_called_once_with(("close", ()))
        process.terminate.assert_not_called()



class LiveGainTests(unittest.TestCase):
    def driver(self):
        lib = FakeRTL()
        radio = _RTLDevice(lib=lib)
        radio.open()
        self.addCleanup(radio.close)
        lib.calls.clear()
        return radio, lib

    def test_gain_sent_with_a_stream_read_is_written_without_a_restart(self):
        radio, lib = self.driver()
        radio.read_stream(129, 0)
        lib.calls.clear()
        cap = radio.read_stream(129, 0, gain=3)
        # The stream continues where the first block ended: no settling discard.
        self.assertEqual(cap.iq[:4], bytes((0x82, 0x83, 0x84, 0x85)))
        self.assertEqual(lib.calls, [("set_agc_mode", 0), ("set_tuner_gain_mode", 1), ("set_tuner_gain", 280)])
        self.assertEqual(radio.gain, 3)
        lib.calls.clear()
        radio.read_stream(129, 0, gain=3)
        self.assertEqual(lib.calls, [])
        radio.read_stream(129, 0, gain=1)
        self.assertEqual(lib.calls, [("set_tuner_gain", 90)])
        self.assertNotIn(("cancel_async",), lib.calls)
        self.assertNotIn(("reset_buffer",), lib.calls)

    def test_live_gain_in_hf_direct_sampling_waits_for_the_tuner_path(self):
        radio, lib = self.driver()
        radio.set_freq(7.1)
        lib.calls.clear()
        radio.gain_live(3)
        self.assertEqual(lib.calls, [])
        self.assertEqual(radio.gain, 3)
        radio.set_freq(100.0)
        self.assertIn(("set_tuner_gain", 280), lib.calls)
        for bad in (-1, 5, 2.0, True):
            with self.assertRaises(HogError):
                radio.gain_live(bad)

    def test_parent_sends_the_gain_with_the_request_and_its_prefetch(self):
        radio = AIOV2Radio(timeout=0.5)
        radio._connection = Mock()
        radio._process = Mock()
        radio._process.is_alive.return_value = True
        radio._connection.poll.return_value = True
        capture = Capture(129, 2400000, 97.75, bytes(258))
        radio._connection.recv.return_value = ("ok", capture, 512)
        self.assertIs(radio.read_stream(129, 0, gain=4), capture)
        self.assertEqual([call.args[0] for call in radio._connection.send.call_args_list],
                         [("read_stream", (129, 0, 4)), ("read_stream", (129, 0, 4))])
        radio._connection.send.reset_mock()
        # With a block already prefetched, only the next request carries it.
        self.assertIs(radio.read_stream(129, 0, gain=2), capture)
        radio._connection.send.assert_called_once_with(("read_stream", (129, 0, 2)))
        self.assertEqual(radio._stream_pending, (129, 0))
        radio._connection.send.reset_mock()
        self.assertIs(radio.read_stream(129, 0), capture)
        radio._connection.send.assert_called_once_with(("read_stream", (129, 0)))

    def test_gain_is_applied_when_consuming_the_last_prefetched_block(self):
        radio = AIOV2Radio(timeout=0.5)
        connection = radio._connection = Mock()
        radio._process = Mock()
        radio._process.is_alive.return_value = True
        connection.poll.return_value = True
        first = Capture(129, 2400000, 97.75, bytes(258))
        prefetched = Capture(129, 2400000, 97.75, bytes([1]) * 258)
        connection.recv.side_effect = [("ok", first, 512), ("ok", prefetched, 1024),
                                       ("ok", None, 1024)]
        self.assertIs(radio.read_stream(129, 0, gain=4), first)
        connection.send.reset_mock()
        # The caller keeps the already acquired block, but disabling the
        # next prefetch must not silently drop the requested gain change.
        self.assertIs(radio.read_stream(129, 0, gain=2, prefetch=False), prefetched)
        connection.send.assert_called_once_with(("gain_live", (2,)))
        self.assertEqual(connection.recv.call_count, 3)
        self.assertIsNone(radio._stream_pending)


if __name__ == "__main__":
    unittest.main()
