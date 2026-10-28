# SPDX-License-Identifier: GPL-3.0-or-later
"""RTL-SDR binding, spectral orientation and bounded transport without USB."""
import ctypes as ct
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.aiov2 import AIOV2Radio, _RTLDevice, device_count
from hog.proto import Capture, HogCancelled, HogError


class FakeRTL:
    def __init__(self):
        self.calls = []
        self.fail = {}
        self.gains = (0, 90, 140, 280, 496)
        self.rate = 2400000
        self.manufacturer = b"HackerGadgets"
        self.product = b"AIO_V2 Ext"
        self.payload = bytes(range(256)) * 128
        self.short = None

    def rtlsdr_get_device_count(self):
        return 1

    def rtlsdr_get_device_usb_strings(self, index, manufacturer, product, serial):
        manufacturer.value, product.value, serial.value = self.manufacturer, self.product, b"25120901"
        return 0

    def rtlsdr_open(self, pointer, index):
        ct.cast(pointer, ct.POINTER(ct.c_void_p))[0] = ct.c_void_p(123)
        self.calls.append(("open", index))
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

    def rtlsdr_read_sync(self, dev, buf, length, nread):
        self.calls.append(("read_sync", length))
        size = length if self.short is None else self.short
        if 0 < size <= length:
            raw = (self.payload * ((size + len(self.payload) - 1) // len(self.payload)))[:size]
            ct.memmove(buf, raw, size)
        ct.cast(nread, ct.POINTER(ct.c_int))[0] = size
        return self.fail.get("read_sync", 0)

    def __getattr__(self, name):
        if not name.startswith("rtlsdr_"):
            raise AttributeError(name)
        name = name[7:]

        def call(dev, *args):
            self.calls.append((name, *args))
            return self.fail.get(name, 0)
        return call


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
        self.assertEqual(len(radio.capture(256, 0).iq), 512)
        self.assertEqual([c for c in lib.calls if c[0] == "read_sync"],
                         [("read_sync", 512), ("read_sync", 512)])
        for bad in (0, 3, 1024):
            lib.short = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(OSError, "malformed"):
                radio.capture(256, 0)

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
        for args in ((0, 0), (262145, 0), (1, 10)):
            with self.subTest(args=args), self.assertRaises(HogError):
                radio.capture(*args)
        with self.assertRaises(HogError):
            radio.bandwidth(20)
        self.assertEqual(lib.calls, [])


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
    def radio(self):
        radio = AIOV2Radio(timeout=0.01)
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


if __name__ == "__main__":
    unittest.main()
