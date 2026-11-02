# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise bench transport failure paths without opening a device."""
import importlib.util
import io
import itertools
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import serial

from hog.proto import DeviceInfo, HogError
from tools import c5_radio_check, c5_smoke


class BenchArgumentTests(unittest.TestCase):
    def test_invalid_port_is_rejected_before_constructing_receiver(self):
        for tool, option in ((c5_smoke, []), (c5_radio_check, ["--port"])):
            for port in ("", "\0"):
                with self.subTest(tool=tool.__name__, port=port), \
                        patch.object(tool, "C5Radio") as radio, \
                        patch.object(tool.sys, "argv", [tool.__name__, *option, port]), \
                        patch("sys.stderr", io.StringIO()) as errors:
                    with self.assertRaises(SystemExit) as raised:
                        tool.main()
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("non-empty path", errors.getvalue())
                radio.assert_not_called()


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.radio = Mock()
        self.radio.open.return_value = DeviceInfo(caps={"CSPEC", "GFSKPKT"})
        spectrum = Mock(nfft=2, elapsed_us=100)
        spectrum.mhz = 2437
        spectrum.as_db.return_value = [-60.0, -20.0]
        self.radio.spec.return_value = spectrum
        self.radio.sweep.return_value = [spectrum]
        self.radio.cspec_iter.return_value = itertools.repeat(Mock(lines=1))
        self.radio.gfsk_iter.return_value = iter(())
        self.radio.tickles = 0
        self.radio.temperature.return_value = 40.0

    def run_smoke(self):
        out = io.StringIO()
        with patch.object(c5_smoke, "C5Radio", return_value=self.radio), \
                patch.object(c5_smoke.sys, "argv", ["c5_smoke.py", "fake"]), \
                patch.object(c5_smoke.time, "monotonic", side_effect=itertools.count(0, 0.25)), \
                patch("sys.stdout", out):
            c5_smoke.main()
        return out.getvalue()

    def test_quiet_ble_channel_finishes_without_a_packet(self):
        def quiet_receiver(timeout, on_idle):
            for _ in range(20):
                if on_idle():
                    return
            self.fail("the smoke check never stopped its quiet receiver")
            yield  # keep the same iterator interface as C5Radio

        self.radio.gfsk_iter.side_effect = quiet_receiver
        self.assertIn("0 packets, 0 CRC ok", self.run_smoke())
        self.radio.gfsk_stop.assert_called_once()
        self.radio.gain_hardware.assert_called_once()
        self.radio.close.assert_called_once()

    def test_failed_stream_is_stopped_and_port_is_closed(self):
        for method, stop in (("cspec_start", "cspec_stop"),
                             ("cspec_iter", "cspec_stop"),
                             ("gfsk_iter", "gfsk_stop")):
            with self.subTest(method=method):
                self.setUp()
                getattr(self.radio, method).side_effect = HogError("bad frame")
                with self.assertRaisesRegex(HogError, "bad frame"):
                    self.run_smoke()
                getattr(self.radio, stop).assert_called_once()
                self.radio.close.assert_called_once()

    def test_failed_open_still_closes_the_port(self):
        self.radio.open.side_effect = HogError("bad identity")
        with self.assertRaises(HogError):
            self.run_smoke()
        self.radio.close.assert_called_once()

    def test_ble_failure_restores_hardware_gain_before_closing(self):
        for method in ("gfsk_start", "gfsk_iter", "gfsk_stop"):
            with self.subTest(method=method):
                self.setUp()
                getattr(self.radio, method).side_effect = HogError("bad BLE stream")
                with self.assertRaisesRegex(HogError, "bad BLE stream"):
                    self.run_smoke()
                self.radio.gfsk_stop.assert_called_once()
                self.radio.gain_hardware.assert_called_once()
                self.radio.close.assert_called_once()
                calls = [call[0] for call in self.radio.mock_calls]
                self.assertLess(calls.index("gain_hardware"), calls.index("close"))

    def test_survey_is_selected_by_its_own_capability(self):
        self.radio.open.return_value.caps = {"SURVEY"}
        self.radio.survey.return_value = {"channels": [], "aps": []}
        output = self.run_smoke()
        self.radio.survey.assert_called_once_with(100, 2)
        self.assertIn("SKIP: continuous spectra", output)
        self.assertIn("SKIP: BLE packets", output)
        for method in ("cspec_start", "cspec_iter", "cspec_stop", "gfsk_start", "gfsk_iter",
                       "gfsk_stop", "gain_manual", "gain_hardware"):
            getattr(self.radio, method).assert_not_called()
        self.radio.close.assert_called_once()

    def test_optional_streams_are_checked_independently(self):
        for capability, expected, skipped in (("CSPEC", "cspec_start", "gfsk_start"),
                                              ("GFSKPKT", "gfsk_start", "cspec_start")):
            with self.subTest(capability=capability):
                self.setUp()
                self.radio.open.return_value.caps = {capability}
                output = self.run_smoke()
                getattr(self.radio, expected).assert_called_once()
                getattr(self.radio, skipped).assert_not_called()
                self.assertIn("SKIP: Wi-Fi survey", output)
                self.radio.survey.assert_not_called()

    def test_continuous_stream_without_samples_fails_the_check(self):
        self.radio.cspec_iter.return_value = iter(())
        with self.assertRaisesRegex(HogError, "CSPEC ended without spectrum data"):
            self.run_smoke()
        self.radio.cspec_stop.assert_called_once()
        self.radio.gfsk_start.assert_not_called()
        self.radio.close.assert_called_once()

    def test_cleanup_errors_preserve_the_original_failed_check(self):
        for primary in ("cspec_iter", "gfsk_iter", "gfsk_stop"):
            with self.subTest(primary=primary):
                self.setUp()
                failure = HogError("original check failure")
                if primary == "cspec_iter":
                    self.radio.cspec_stop.side_effect = HogError("missing CSPEC end")
                else:
                    self.radio.gfsk_stop.side_effect = HogError("missing GFSK end")
                    self.radio.gain_hardware.side_effect = HogError("bad gain acknowledgement")
                getattr(self.radio, primary).side_effect = failure
                errors = io.StringIO()
                with patch("sys.stderr", errors), self.assertRaises(HogError) as raised:
                    self.run_smoke()
                self.assertIs(raised.exception, failure)
                self.assertIn("cleanup:", errors.getvalue())
                if primary != "cspec_iter":
                    self.assertIn("hardware gain restore failed", errors.getvalue())
                    self.radio.gain_hardware.assert_called_once()
                self.radio.close.assert_called_once()

    def test_gain_restore_failure_alone_still_fails_the_check(self):
        self.radio.gain_hardware.side_effect = HogError("bad gain acknowledgement")
        with self.assertRaisesRegex(HogError, "bad gain acknowledgement"):
            self.run_smoke()
        self.radio.close.assert_called_once()


def load_flash_tool(*, sdk_available=True):
    # The serial timeout shim itself has no esptool dependency. Supply only
    # import names so the ordinary host test suite needs no flashing SDK.
    esptool = types.ModuleType("esptool")
    esptool.FatalError = type("FatalError", (Exception,), {})
    commands = types.ModuleType("esptool.cmds")
    for name in ("attach_flash", "flash_id", "reset_chip", "run_stub", "write_flash"):
        setattr(commands, name, Mock())
    targets = types.ModuleType("esptool.targets")
    targets.ESP32C5ROM = Mock(FLASH_SECTOR_SIZE=4096)
    path = Path(__file__).resolve().parents[1] / "tools/c5_flash.py"
    spec = importlib.util.spec_from_file_location("bench_flash_test", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict("sys.modules", {"esptool": esptool if sdk_available else None, "esptool.cmds": commands,
                                    "esptool.targets": targets}):
        spec.loader.exec_module(module)
    return module


class RadioCheckTests(unittest.TestCase):
    def setUp(self):
        self.radio = Mock()
        self.radio.open.return_value = DeviceInfo(caps={"SURVEYCHAN", "HOGSTAT", "LED"})
        self.led = False
        self.led_calls = 0
        self.restore_error = None

        def set_led(on):
            self.led_calls += 1
            if self.led_calls == 3 and self.restore_error is not None:
                raise self.restore_error
            self.led = on

        self.radio.led.side_effect = set_led
        self.radio.hog_status.side_effect = lambda: {
            "heap": 80000, "min_heap": 70000, "largest": 64000,
            "led": int(self.led), "uptime_ms": 100,
        }
        self.radio.survey.return_value = {"aps": []}
        self.radio.spec.return_value.as_db.return_value = [0] * 256
        self.radio.cmd.side_effect = HogError("command -> ERR args")

    def run_check(self, output, errors):
        with patch.object(c5_radio_check, "C5Radio", return_value=self.radio), \
                patch.object(c5_radio_check.sys, "argv", ["c5_radio_check.py", "--port", "fake"]), \
                patch("sys.stdout", output), patch("sys.stderr", errors):
            c5_radio_check.main()

    def test_success_restores_the_led_and_closes_the_port(self):
        output = io.StringIO()
        self.run_check(output, io.StringIO())
        self.assertIn("PASS:", output.getvalue())
        self.assertFalse(self.led)
        self.radio.close.assert_called_once()

    def test_failed_led_restoration_never_reports_pass(self):
        self.restore_error = HogError("LED restore failed")
        output = io.StringIO()
        with self.assertRaisesRegex(HogError, "LED restore failed"):
            self.run_check(output, io.StringIO())
        self.assertNotIn("PASS:", output.getvalue())
        self.radio.close.assert_called_once()

    def test_failed_restoration_does_not_hide_the_original_check_failure(self):
        original = HogError("spectrum failed after survey")
        self.radio.spec.side_effect = original
        self.restore_error = HogError("LED restore failed")
        output, errors = io.StringIO(), io.StringIO()
        with self.assertRaises(HogError) as raised:
            self.run_check(output, errors)
        self.assertIs(raised.exception, original)
        self.assertIn("LED restore failed", errors.getvalue())
        self.assertNotIn("PASS:", output.getvalue())
        self.radio.close.assert_called_once()


class WakeSerialTests(unittest.TestCase):
    def test_trickled_bytes_do_not_extend_the_read_deadline(self):
        flash = load_flash_tool()
        port = flash.WakeSerial(port=None, timeout=0.25)
        clock = [0.0]

        def read(size):
            clock[0] += port.timeout
            return b"x"

        with patch.object(flash.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(serial.Serial, "read", side_effect=read):
            data = port.read(20)
        self.assertEqual(len(data), 4)
        self.assertAlmostEqual(clock[0], 0.25)
        self.assertEqual(port.timeout, 0.25)

    def test_silent_read_nudges_without_overrunning_deadline(self):
        flash = load_flash_tool()
        port = flash.WakeSerial(port=None, timeout=0.25)
        clock = [0.0]

        def read(size):
            clock[0] += port.timeout
            return b""

        with patch.object(flash.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(serial.Serial, "read", side_effect=read), \
                patch.object(serial.Serial, "write", return_value=1) as write:
            self.assertEqual(port.read(20), b"")
        self.assertAlmostEqual(clock[0], 0.25)
        self.assertEqual(port.wakes, 3)
        self.assertEqual(port.stalls, 1)
        self.assertEqual(write.call_count, 3)
        self.assertEqual(port.timeout, 0.25)

    def test_read_failure_restores_configured_timeout(self):
        flash = load_flash_tool()
        port = flash.WakeSerial(port=None, timeout=0.25)
        with patch.object(serial.Serial, "read", side_effect=OSError("unplugged")):
            with self.assertRaises(OSError):
                port.read(20)
        self.assertEqual(port.timeout, 0.25)


class FlashLifecycleTests(unittest.TestCase):
    def test_help_is_available_without_the_optional_flashing_sdk(self):
        flash = load_flash_tool(sdk_available=False)
        with patch.object(flash, "WakeSerial") as serial_port, \
                patch.object(flash.sys, "argv", ["c5_flash.py", "--help"]), \
                patch("sys.stdout", io.StringIO()) as output:
            with self.assertRaises(SystemExit) as raised:
                flash.main()
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("--build", output.getvalue())
        self.assertIn("identify the chip and flash, do not write", output.getvalue())
        serial_port.assert_not_called()

    def test_missing_sdk_fails_before_opening_the_port(self):
        flash = load_flash_tool(sdk_available=False)
        with patch.object(flash, "WakeSerial") as serial_port, \
                patch.object(flash.sys, "argv", ["c5_flash.py", "--info"]), \
                patch("sys.stderr", io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as raised:
                flash.main()
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("source ~/esp/esp-idf/export.sh first", errors.getvalue())
        serial_port.assert_not_called()

    def test_overlapping_erase_sectors_are_rejected_before_opening_the_port(self):
        cases = (
            ("0x10000", 32, "0x10010", 16),  # overlapping bytes
            ("0x10000", 16, "0x10020", 16),  # separate bytes, shared erase sector
            ("0x10000", 16, "0x010000", 16),  # duplicate numeric address
            ("0x10fff", 1, "0x11000", 16),  # four-byte write padding crosses a sector
        )
        for first, first_size, second, second_size in cases:
            with self.subTest(first=first, second=second), tempfile.TemporaryDirectory() as directory:
                flash = load_flash_tool()
                build = Path(directory)
                (build / "first.bin").write_bytes(b"a" * first_size)
                (build / "second.bin").write_bytes(b"b" * second_size)
                (build / "flasher_args.json").write_text(json.dumps({
                    "flash_files": {first: "first.bin", second: "second.bin"},
                    "flash_settings": {"flash_freq": "80m", "flash_mode": "dio"},
                }))
                error = io.StringIO()
                with patch.object(flash, "WakeSerial") as serial_port, \
                        patch.object(flash, "flash", return_value=0) as write_images, \
                        patch.object(flash.sys, "argv", ["c5_flash.py", "--build", directory]), \
                        patch("sys.stderr", error):
                    with self.assertRaises(SystemExit) as raised:
                        flash.main()
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("overlap", error.getvalue())
                serial_port.assert_not_called()
                write_images.assert_not_called()
                flash.ESP32C5ROM.assert_not_called()

    def test_adjacent_flash_sectors_and_single_unaligned_image_remain_valid(self):
        with tempfile.TemporaryDirectory() as directory:
            flash = load_flash_tool()
            build = Path(directory)
            (build / "first.bin").write_bytes(b"a" * 4096)
            (build / "second.bin").write_bytes(b"b" * 16)
            settings = {"flash_freq": "80m", "flash_mode": "dio"}
            for files in ({"0x11000": "second.bin", "0x10000": "first.bin"},
                          {"0x10fff": "second.bin"}):
                (build / "flasher_args.json").write_text(json.dumps({
                    "flash_files": files, "flash_settings": settings,
                }))
                images, actual_settings = flash.load_build(directory)
                self.assertEqual(images, sorted((int(address, 16), str(build / name))
                                                for address, name in files.items()))
                self.assertEqual(actual_settings, settings)

    def test_invalid_build_is_rejected_before_opening_the_port(self):
        cases = ("missing_manifest", "invalid_json", "missing_image", "empty_image",
                 "no_images", "missing_settings", "negative_address")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                flash = load_flash_tool()
                build = Path(directory)
                manifest = {
                    "flash_files": {"0x10000": "app.bin"},
                    "flash_settings": {"flash_freq": "80m", "flash_mode": "dio"},
                }
                if case != "missing_image":
                    (build / "app.bin").write_bytes(b"" if case == "empty_image" else b"firmware")
                if case == "no_images":
                    manifest["flash_files"] = {}
                elif case == "missing_settings":
                    del manifest["flash_settings"]["flash_mode"]
                elif case == "negative_address":
                    manifest["flash_files"] = {"-0x10000": "app.bin"}
                if case != "missing_manifest":
                    (build / "flasher_args.json").write_text(
                        "{" if case == "invalid_json" else json.dumps(manifest))
                error = io.StringIO()
                with patch.object(flash, "WakeSerial") as serial_port, \
                        patch.object(flash.sys, "argv", ["c5_flash.py", "--build", directory]), \
                        patch("sys.stderr", error):
                    with self.assertRaises(SystemExit) as raised:
                        flash.main()
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("cannot load firmware build", error.getvalue())
                serial_port.assert_not_called()
                flash.ESP32C5ROM.assert_not_called()

    def test_info_and_connect_failure_both_close_the_port(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                flash = load_flash_tool()
                port = Mock(wakes=0, stalls=0)
                loader = Mock(IS_STUB=False)
                loader.read_mac.return_value = b"\x00" * 6
                if fail:
                    loader.connect.side_effect = OSError("unplugged")
                flash.ESP32C5ROM.return_value = loader
                with patch.object(flash, "WakeSerial", return_value=port), \
                        patch.object(flash.sys, "argv", ["c5_flash.py", "--info", "--no-stub"]), \
                        patch("sys.stdout", io.StringIO()):
                    if fail:
                        with self.assertRaises(OSError):
                            flash.main()
                    else:
                        self.assertEqual(flash.main(), 0)
                port.close.assert_called_once()

    def test_failed_stub_reconnects_and_flashes_with_rom_settings(self):
        flash = load_flash_tool()
        old_rom, new_rom = Mock(IS_STUB=False), Mock(IS_STUB=False)
        old_rom.read_mac.return_value = b"\x00" * 6
        flash.ESP32C5ROM.side_effect = [old_rom, new_rom]
        flash.run_stub.side_effect = RuntimeError("missing stub greeting")
        port = Mock(wakes=0, stalls=0)

        def attach(loader):
            self.assertIs(loader, new_rom)
            new_rom.connect.assert_called_once_with("usb-reset", attempts=10)

        flash.attach_flash.side_effect = attach
        with tempfile.TemporaryDirectory() as directory:
            build = Path(directory)
            (build / "app.bin").write_bytes(b"firmware")
            (build / "flasher_args.json").write_text(json.dumps({
                "flash_files": {"0x10000": "app.bin"},
                "flash_settings": {"flash_freq": "80m", "flash_mode": "dio"},
            }))
            args = types.SimpleNamespace(baud=115200, no_stub=False, info=False, build=directory)
            with patch("sys.stdout", io.StringIO()):
                self.assertEqual(flash.flash(port, args), 0)
        self.assertIs(flash.write_flash.call_args.args[0], new_rom)
        self.assertFalse(flash.write_flash.call_args.kwargs["compress"])
        flash.reset_chip.assert_called_once_with(new_rom, "hard-reset")

    def test_valid_build_is_loaded_before_opening_and_flashes_once(self):
        flash = load_flash_tool()
        port = Mock(wakes=0, stalls=0)
        loader = Mock(IS_STUB=False)
        loader.read_mac.return_value = b"\x00" * 6
        flash.ESP32C5ROM.return_value = loader
        images = ([(0x10000, __file__)], {"flash_freq": "80m", "flash_mode": "dio"})

        def open_port(*args, **kwargs):
            load.assert_called_once()
            return port

        with patch.object(flash, "load_build", return_value=images) as load, \
                patch.object(flash, "WakeSerial", side_effect=open_port), \
                patch.object(flash.sys, "argv", ["c5_flash.py", "--no-stub"]), \
                patch("sys.stdout", io.StringIO()):
            self.assertEqual(flash.main(), 0)
        load.assert_called_once()
        flash.write_flash.assert_called_once_with(loader, images[0], flash_freq="80m", flash_mode="dio",
                                                  flash_size="detect", compress=False, no_progress=True)
        port.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
