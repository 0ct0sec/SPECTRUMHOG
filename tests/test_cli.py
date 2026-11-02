# SPDX-License-Identifier: GPL-3.0-or-later
"""Launch errors are reported before a radio or terminal is opened."""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from hog.__main__ import main


class LaunchTests(unittest.TestCase):
    def test_invalid_options_fail_before_the_app_starts(self):
        cases = [
            ("--mode", "TETRA"),
            ("--frames", "0"), ("--frames", "-1"), ("--frames", "1.5"),
            ("--fps", "0"), ("--fps", "-1"), ("--fps", "nan"),
            ("--fps", "inf"), ("--fps", "1e-320"), ("--fps", "1e-300"), ("--fps", "fast"),
            ("--size", "80"), ("--size", "80x"), ("--size", "80x24x2"),
            ("--size", "widex24"), ("--size", "0x24"), ("--size", "80x-1"),
            ("--size", "39x12"), ("--size", "40x11"),
            ("--device", "-1"), ("--device", "1.5"),
            ("--serial", ""), ("--ppm", "-1001"), ("--ppm", "1001"),
            ("--ppm", "1.5"), ("--ppm", "nan"), ("--ppm", "auto"),
            ("--frequency", "nan"), ("--frequency", "inf"), ("--frequency", "station"),
            ("--port", ""), ("--port", "\0"), ("--dump", ""), ("--dump", "\0"),
        ]
        for option, value in cases:
            with self.subTest(option=option, value=value):
                err = io.StringIO()
                with mock.patch("hog.app.App") as app, contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as raised:
                        main(["--demo", "--frames", "1", option, value])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(option, err.getvalue())
                self.assertIn("error:", err.getvalue())
                self.assertNotIn("Traceback", err.getvalue())
                app.assert_not_called()

    def test_mode_error_lists_only_modes_the_command_line_accepts(self):
        err = io.StringIO()
        with mock.patch("hog.app.App") as app, contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                main(["--demo", "--frames", "1", "--mode", "FM"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--mode FM is unavailable on c5; choose PANO, LIVE, BLE", err.getvalue())
        self.assertNotIn("VTX", err.getvalue())
        self.assertNotIn("WIFI", err.getvalue())
        app.assert_not_called()

    def test_path_arguments_preserve_spaces(self):
        from hog.engine import State
        app = mock.Mock(state=State())
        port, dump = "/dev/a serial port", "/tmp/a saved frame.txt"
        with mock.patch("hog.app.App", return_value=app) as make_app, \
                mock.patch("hog.proto.C5Radio") as radio:
            self.assertEqual(main(["--frames", "1", "--port", port, "--dump", dump]), 0)
            make_app.call_args.args[0]()
        radio.assert_called_once_with(port)
        self.assertEqual(app.run.call_args.kwargs["dump"], dump)

    def test_interactive_mode_requires_input_and_output_terminals(self):
        for input_tty, output_tty in ((False, False), (False, True), (True, False)):
            with self.subTest(input_tty=input_tty, output_tty=output_tty):
                err = io.StringIO()
                with mock.patch("sys.stdin.isatty", return_value=input_tty), \
                     mock.patch("sys.stdout.isatty", return_value=output_tty), \
                     mock.patch("hog.app.App") as app, contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as raised:
                        main(["--demo"])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("--frames N", err.getvalue())
                app.assert_not_called()

    def test_headless_demo_writes_the_requested_frame_size(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            dump = Path(directory) / "frame.txt"
            result = subprocess.run(
                [sys.executable, "-m", "hog", "--demo", "--frames", "2",
                 "--fps", "20", "--size", "124X27", "--band", "5hi", "--dump", str(dump)],
                cwd=root, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, "")
            rows = dump.read_text().splitlines()
        self.assertEqual(len(rows), 27)
        self.assertTrue(all(len(row) <= 124 for row in rows))
        self.assertIn("5 GHz high PANORAMA", "\n".join(rows))

    def test_unwritable_dump_reports_a_file_error_without_a_traceback(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-m", "hog", "--demo", "--frames", "1", "--dump", directory],
                cwd=root, capture_output=True, text=True, timeout=10,
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn("hog:", result.stderr)
        self.assertIn(directory, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_runtime_file_errors_cannot_emit_terminal_controls(self):
        from hog.engine import State
        error = OSError("cannot save \x1b[2Jframe\nnext\x07")
        with mock.patch("hog.app.App") as app, contextlib.redirect_stderr(io.StringIO()) as stderr:
            app.return_value.state = State()
            app.return_value.run.side_effect = error
            self.assertEqual(main(["--demo", "--frames", "1"]), 1)
        diagnostic = stderr.getvalue()
        self.assertIn("cannot save", diagnostic)
        self.assertNotIn("\x1b", diagnostic)
        self.assertNotIn("\x07", diagnostic)
        self.assertEqual(len(diagnostic.splitlines()), 1)


class RadioSelectionTests(unittest.TestCase):
    def launch(self, args, port=None, count=1, detection_error=None):
        from hog.engine import State
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app) as make_app, \
             mock.patch("hog.proto.find_port", return_value=port) as find_port, \
             mock.patch("hog.aiov2.device_count", return_value=count, side_effect=detection_error) as devices, \
             mock.patch("hog.aiov2.AIOV2Radio") as aio, \
             mock.patch("hog.proto.C5Radio") as c5:
            result = main(["--frames", "1", *args])
            factory = make_app.call_args.args[0]
            radio = factory()
        self.assertEqual(result, 0)
        app.run.assert_called_once()
        return app, radio, aio, c5, find_port, devices

    def test_auto_prefers_c5_without_querying_rtl_devices(self):
        app, radio, aio, c5, find_port, devices = self.launch([], port="/dev/ttyACM0")
        self.assertEqual(app.state.profile.key, "c5")
        self.assertEqual((app.state.band, app.state.mode), ("2.4", "PANO"))
        self.assertIs(radio, c5.return_value)
        c5.assert_called_once_with(None)
        find_port.assert_called_once_with(espressif_only=True)
        devices.assert_not_called()
        aio.assert_not_called()

    def test_auto_selects_installed_aio_with_fm_panorama(self):
        app, radio, aio, c5, find_port, devices = self.launch([])
        self.assertEqual(app.state.profile.key, "aiov2")
        self.assertEqual((app.state.band, app.state.mode), ("fm", "PANO"))
        self.assertTrue(88 <= app.state.centre_mhz <= 108)
        self.assertIs(radio, aio.return_value)
        aio.assert_called_once_with(device=0)
        c5.assert_not_called()

    def test_auto_checks_usb_identity_before_rtl_and_retains_c5_fallback(self):
        from hog.engine import State
        from hog.proto import C5Radio
        unrelated = SimpleNamespace(device="/dev/ttyACM0", vid=0x1234, pid=0x5678)
        c5_port = SimpleNamespace(device="/dev/ttyACM1", vid=0x303A, pid=0x1001)
        for ports, count, selected, device in (
                ([unrelated], 1, "aiov2", None),
                ([unrelated, c5_port], 1, "c5", "/dev/ttyACM1"),
                ([unrelated], 0, "c5", "/dev/ttyACM0")):
            with self.subTest(ports=ports, count=count):
                app = mock.Mock(state=State())
                with mock.patch("hog.proto.serial.tools.list_ports.comports", return_value=ports), \
                     mock.patch("hog.aiov2.device_count", return_value=count) as devices, \
                     mock.patch("hog.aiov2.AIOV2Radio") as aio, \
                     mock.patch("hog.app.App", return_value=app) as make_app:
                    self.assertEqual(main(["--frames", "1"]), 0)
                    radio = make_app.call_args.args[0]()
                self.assertEqual(app.state.profile.key, selected)
                if device:
                    self.assertIsInstance(radio, C5Radio)
                    self.assertEqual(radio.port_name, device)
                    aio.assert_not_called()
                else:
                    self.assertIs(radio, aio.return_value)
                if c5_port in ports:
                    devices.assert_not_called()
                else:
                    devices.assert_called_once_with()

    def test_missing_rtl_library_or_device_keeps_c5_retry_path(self):
        from hog.proto import HogError
        for error in (None, HogError("library absent"), OSError("loader failed")):
            with self.subTest(error=error):
                app, radio, aio, c5, find_port, devices = self.launch([], count=0, detection_error=error)
                self.assertEqual(app.state.profile.key, "c5")
                self.assertIs(radio, c5.return_value)
                aio.assert_not_called()

    def test_explicit_serial_port_selects_c5_without_rtl_probe(self):
        app, radio, aio, c5, find_port, devices = self.launch(["--port", "/dev/ttyACM9"])
        c5.assert_called_once_with("/dev/ttyACM9")
        find_port.assert_not_called()
        devices.assert_not_called()

    def test_explicit_aio_preserves_device_and_fractional_frequency(self):
        app, radio, aio, c5, find_port, devices = self.launch(
            ["--radio", "aiov2", "--device", "2", "--frequency", "145.525"])
        aio.assert_called_once_with(device=2)
        find_port.assert_not_called()
        devices.assert_not_called()
        self.assertEqual((app.state.mode, app.state.centre_mhz), ("LIVE", 145.525))

    def test_aio_band_and_explicit_panorama_frequency_are_applied(self):
        app, *_ = self.launch(["--radio", "aiov2", "--band", "air", "--mode", "PANO", "--frequency", "125.125"])
        self.assertEqual((app.state.band, app.state.mode, app.state.centre_mhz), ("air", "PANO", 125.125))
        self.assertEqual((app.state.pano_f0, app.state.pano_f1), (118.0, 138.0))

    def test_explicit_start_frequency_survives_aircraft_mode_round_trip(self):
        from hog.engine import Engine
        for mode in ("PANO", "LIVE", "AM"):
            with self.subTest(mode=mode):
                app, *_ = self.launch(["--radio", "aiov2", "--band", "air",
                                       "--mode", mode, "--frequency", "125.125"])
                engine = Engine(lambda: None, app.state, threading.Lock())
                engine._apply("mode", ("ADSB",))
                self.assertEqual(app.state.centre_mhz, 1090.0)
                engine._apply("mode", ("PANO",))
                self.assertEqual(app.state.centre_mhz, 125.125)

    def test_out_of_band_start_frequency_keeps_a_valid_panorama_cursor(self):
        from hog.engine import Engine
        for mode, frequency in (("LIVE", "149.9"), ("FM", "99.4"), ("NFM", "149.9"),
                                ("AM", "149.9"), ("ADSB", "1090")):
            with self.subTest(mode=mode):
                app, *_ = self.launch(["--radio", "aiov2", "--band", "air",
                                       "--mode", mode, "--frequency", frequency])
                engine = Engine(lambda: None, app.state, threading.Lock())
                engine._apply("mode", ("PANO",))
                self.assertEqual(app.state.centre_mhz, 128.0)

    def test_exact_serial_and_ppm_reach_every_factory_instance(self):
        from hog.engine import State
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app) as make_app, \
             mock.patch("hog.aiov2.AIOV2Radio") as aio:
            self.assertEqual(main(["--frames", "1", "--radio", "aiov2", "--serial", " 001234 ",
                                   "--ppm", "-27"]), 0)
            factory = make_app.call_args.args[0]
            factory()
            factory()
        self.assertEqual(aio.call_args_list,
                         [mock.call(device=0, serial=" 001234 ", ppm=-27)] * 2)

    def test_ppm_accepts_zero_and_both_limits(self):
        for value in (-1000, 0, 1000):
            with self.subTest(ppm=value):
                _, _, aio, *_ = self.launch(["--radio", "aiov2", "--ppm", str(value)])
                aio.assert_called_once_with(device=0, ppm=value)

    def test_serial_and_ppm_follow_auto_selection_without_overriding_c5(self):
        _, _, aio, *_ = self.launch(["--serial", "001234", "--ppm", "12"])
        aio.assert_called_once_with(device=0, serial="001234", ppm=12)
        for option, value in (("--serial", "001234"), ("--ppm", "0")):
            with self.subTest(option=option), mock.patch("hog.app.App") as app, \
                    mock.patch("hog.proto.find_port", return_value="/dev/ttyACM0"), \
                    mock.patch("hog.aiov2.device_count") as devices, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", option, value])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(option, err.getvalue())
                app.assert_not_called()
                devices.assert_not_called()

    def test_incompatible_options_fail_before_the_app_starts(self):
        cases = [
            (["--radio", "aiov2", "--port", "fake"], "--port"),
            (["--radio", "aiov2", "--demo"], "--demo"),
            (["--radio", "c5", "--device", "0"], "--device"),
            (["--demo", "--device", "0"], "--device"),
            (["--radio", "c5", "--serial", "123"], "--serial"),
            (["--demo", "--serial", "123"], "--serial"),
            (["--radio", "c5", "--ppm", "0"], "--ppm"),
            (["--demo", "--ppm", "12"], "--ppm"),
            (["--radio", "aiov2", "--device", "1", "--serial", "123"], "--serial"),
            (["--radio", "aiov2", "--band", "5"], "--band"),
            (["--radio", "c5", "--band", "fm"], "--band"),
            (["--radio", "aiov2", "--mode", "BLE"], "--mode"),
            (["--radio", "aiov2", "--survey"], "--survey"),
            (["--radio", "aiov2", "--frequency", "2400"], "--frequency"),
            (["--radio", "aiov2", "--frequency", "0.099"], "--frequency"),
            (["--radio", "c5", "--frequency", "4000"], "--frequency"),
            (["--radio", "aiov2", "--mode", "PANO", "--frequency", "145"], "--frequency"),
            (["--radio", "c5", "--mode", "BLE", "--frequency", "2412"], "--frequency"),
        ]
        for args, option in cases:
            with self.subTest(args=args):
                err = io.StringIO()
                with mock.patch("hog.app.App") as app, contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as raised:
                        main(["--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(option, err.getvalue())
                app.assert_not_called()


class DeviceListingTests(unittest.TestCase):
    def test_listing_without_tty_sanitizes_identity_and_does_not_open_a_radio(self):
        from hog.aiov2 import RTLDeviceInfo
        devices = [RTLDeviceInfo(0, "Vendor\x1b[2J", "AIO\nV2", " 001234\r\x1b\u00e9 "),
                   RTLDeviceInfo(2, "", "", "", "USB identity unavailable (code -3)")]
        with mock.patch("hog.aiov2.list_devices", return_value=devices) as listing, \
             mock.patch("hog.aiov2.AIOV2Radio") as radio, mock.patch("hog.app.App") as app, \
             mock.patch("hog.proto.find_port") as ports, \
             mock.patch("sys.stdin.isatty", return_value=False), \
             mock.patch("sys.stdout.isatty", return_value=False), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--list-devices"]), 0)
        listing.assert_called_once_with()
        radio.assert_not_called()
        app.assert_not_called()
        ports.assert_not_called()
        text = output.getvalue()
        self.assertIn("serial (quoted)", text)
        self.assertIn("0 / Vendor?[2J / AIO?V2 / ' 001234\\r\\x1b\\xe9 '", text)
        self.assertIn("2 / USB identity unavailable (code -3)", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\r", text)
        self.assertEqual(len(text.splitlines()), 3)

    def test_listing_empty_usb_bus_reports_no_devices(self):
        with mock.patch("hog.aiov2.list_devices", return_value=[]), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--radio", "aiov2", "--list-devices"]), 0)
        self.assertIn("No RTL-SDR devices", output.getvalue())

    def test_listing_errors_return_failure_without_a_traceback(self):
        from hog.proto import HogError
        for error in (HogError("librtlsdr absent"), OSError("USB access\nfailed")):
            with self.subTest(error=error), mock.patch("hog.aiov2.list_devices", side_effect=error), \
                    mock.patch("hog.app.App") as app, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main(["--list-devices"]), 1)
                self.assertIn("hog:", err.getvalue())
                self.assertNotIn("Traceback", err.getvalue())
                self.assertEqual(len(err.getvalue().splitlines()), 1)
                app.assert_not_called()

    def test_listing_rejects_receiver_and_acquisition_options_before_enumerating(self):
        cases = [["--radio", "c5"], ["--demo"], ["--port", "fake"], ["--serial", "123"],
                 ["--device", "0"], ["--ppm", "0"], ["--frequency", "100"], ["--frames", "1"],
                 ["--dump", "/tmp/frame.txt"], ["--size", "80x24"], ["--mode", "LIVE"],
                 ["--band", "fm"], ["--survey"], ["--survey-band", "5"],
                 ["--survey-dwell", "100"], ["--survey-channel", "36"], ["--fps", "20"]]
        for args in cases:
            with self.subTest(args=args), mock.patch("hog.aiov2.list_devices") as listing, \
                    mock.patch("hog.app.App") as app, contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as raised:
                    main(["--list-devices", *args])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("--list-devices cannot be used with " + args[0], err.getvalue())
                app.assert_not_called()
                listing.assert_not_called()


if __name__ == "__main__":
    unittest.main()
