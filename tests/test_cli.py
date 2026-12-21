# SPDX-License-Identifier: GPL-3.0-or-later
"""Launch errors are reported before a radio or terminal is opened."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from hog.__main__ import main


class LaunchTests(unittest.TestCase):
    def test_version_matches_about_without_a_terminal_or_receiver(self):
        from hog.app import VERSION

        with mock.patch("sys.stdin.isatty", side_effect=AssertionError("TTY checked")), \
                mock.patch("hog.proto.find_port", side_effect=AssertionError("USB checked")), \
                mock.patch("threading.Thread.start", side_effect=AssertionError("worker started")), \
                contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as result:
            main(["--version"])
        self.assertEqual(result.exception.code, 0)
        self.assertEqual(out.getvalue(), f"SPECTRUMHOG {VERSION}\n")

    def test_help_names_the_command_and_its_offline_guides(self):
        root = Path(__file__).resolve().parents[1]
        for entry, command, prefix in (
                (["-m", "hog"], "python3 -m hog", ""),
                (["packaging/debian"], "spectrumhog", "/usr/share/doc/spectrumhog/")):
            with self.subTest(command=command):
                result = subprocess.run([sys.executable, *entry, "--help"], cwd=root,
                                        env=dict(os.environ, PYTHONPATH=str(root), COLUMNS="80", LC_ALL="C.UTF-8"),
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"usage: {command} ", result.stdout)
                self.assertIn(f"{command} --demo --frames 12 --size 124x27 --dump /tmp/hog-frame.txt", result.stdout)
                self.assertIn(f"{command} --keys c5", result.stdout)
                for section, option in (("Receiver and tuning", "--frequency"),
                                        ("Display and headless runs", "--frames"),
                                        ("AIO v2 aircraft and GPS", "--aircraft-source"),
                                        ("Wi-Fi surveys and Bluetooth", "--survey")):
                    options = result.stdout.partition(f"\n{section}:")[2].partition("\n\n")[0]
                    self.assertIn(f"\n  {option} ", options)
                for page in ("wiki/Home.md", "docs/operator-manual.md"):
                    self.assertIn(prefix + page, result.stdout)

    def test_compact_help_keeps_all_modes_and_a_pasteable_example(self):
        from hog.__main__ import MODE_CHOICES, _parser
        import shlex

        for width in (40, 48, 60, 75, 76, 80):
            for command, root in (("python3 -m hog", ""), ("spectrumhog", "/usr/share/doc/spectrumhog")):
                with self.subTest(width=width, command=command), mock.patch.dict(os.environ, COLUMNS=str(width)):
                    parser = _parser(command, root)
                    text = parser.format_help()
                    self.assertLessEqual(max(map(len, text.splitlines())), width)
                    self.assertIn("F7 find an action", text)
                    for mode in MODE_CHOICES:
                        self.assertIn(mode, text)
                    command_line = next(line for line in text.replace("\\\n", "").splitlines() if "--frames 12" in line)
                    self.assertEqual(shlex.split(command_line), [*command.split(), "--demo", "--frames", "12",
                                                                 "--size", "124x27", "--dump", "/tmp/hog-frame.txt"])
                    self.assertEqual(parser.parse_args(["--mode", "LIVE"]).mode, "LIVE")

    def test_usage_errors_leave_room_for_the_command_on_a_small_terminal(self):
        for prog, command in (("hog", "python3 -m hog"), ("spectrumhog", "spectrumhog")):
            with self.subTest(prog=prog), mock.patch.dict(os.environ, COLUMNS="80"), \
                    contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as raised:
                main(["--frames", "0"], prog=prog)
            self.assertEqual(raised.exception.code, 2)
            usage, diagnostic = err.getvalue().splitlines()
            self.assertIn(f"usage: {command} ", usage)
            self.assertIn("--help", usage)
            self.assertLessEqual(len(usage), 80)
            self.assertIn("--frames", diagnostic)
            self.assertIn("positive whole number", diagnostic)

    def test_reference_and_listing_errors_name_all_conflicts_once(self):
        for options in (["--keys", "c5"], ["--list-devices"], ["--list-wifi"]):
            with self.subTest(options=options), contextlib.redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as raised:
                main([*options, "--frames", "1", "--frames=2", "--dump", "/tmp/unused"])
            self.assertEqual(raised.exception.code, 2)
            self.assertTrue(err.getvalue().endswith(f"{options[0]} cannot be used with --frames, --dump\n"))

    def test_listing_rejects_display_and_radio_settings_even_at_defaults(self):
        for listing in ("--list-devices", "--list-wifi"):
            with self.subTest(listing=listing), mock.patch("hog.aiov2.list_devices") as rtl, \
                    mock.patch("hog.ac1200.list_devices") as wifi, contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as raised:
                    main([listing, "--theme", "warhog", "--bluetooth=off", "--fps=12",
                          "--survey-dwell", "120", "--survey-band=all", "--survey-channel=0", "--vtx-width=256"])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(f"{listing} cannot be used with --theme, --bluetooth, --fps, "
                              "--survey-dwell, --survey-band, --survey-channel, --vtx-width", err.getvalue())
                rtl.assert_not_called()
                wifi.assert_not_called()

    def test_listing_accepts_abbreviated_options_for_the_matching_receiver(self):
        for listing, receiver, module in (("--list-d", "aiov2", "aiov2"), ("--list-w", "ac1200", "ac1200")):
            with self.subTest(listing=listing), mock.patch(f"hog.{module}.list_devices", return_value=[]) as devices, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([listing, "--rad=" + receiver]), 0)
                devices.assert_called_once_with()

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
        self.assertIn("WIFI", err.getvalue())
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
                self.assertIn("python3 -m hog --demo --frames 12 --dump", err.getvalue())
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
             mock.patch("hog.ac1200.find_interface", return_value=None), \
             mock.patch("hog.proto.C5Radio") as c5:
            result = main(["--frames", "1", *args])
            factory = make_app.call_args.args[0]
            radio = factory()
        self.assertEqual(result, 0)
        app.run.assert_called_once()
        return app, radio, aio, c5, find_port, devices

    def test_auto_prefers_aio_and_registers_attached_c5(self):
        app, radio, aio, c5, find_port, devices = self.launch([], port="/dev/ttyACM0")
        self.assertEqual(app.state.profile.key, "aiov2")
        self.assertEqual((app.state.band, app.state.mode), ("fm", "PANO"))
        self.assertIs(radio, aio.return_value)
        find_port.assert_called_once_with(espressif_only=True)
        routes = app.engine.configure_receivers.call_args.args[0]
        self.assertEqual([route.profile.key for route in routes], ["aiov2", "c5"])
        devices.assert_called_once_with()
        c5.assert_not_called()

    def test_auto_uses_c5_without_aio_and_routes_ghz_startup_intent(self):
        for args, count in (([], 0), (["--frequency", "5880"], 1),
                            (["--mode", "BLE"], 1), (["--band", "5"], 1)):
            with self.subTest(args=args, count=count):
                app, radio, aio, c5, *_ = self.launch(args, port="/dev/ttyACM0", count=count)
                self.assertEqual(app.state.profile.key, "c5")
                c5.assert_called_once_with("/dev/ttyACM0")
                aio.assert_not_called()
                if count:
                    self.assertEqual([route.profile.key for route in
                                      app.engine.configure_receivers.call_args.args[0]], ["c5", "aiov2"])
                else:
                    app.engine.configure_receivers.assert_not_called()

    def test_explicit_aio_with_port_adds_c5_without_opening_it(self):
        app, _, aio, c5, find_port, *_ = self.launch(
            ["--radio", "aiov2", "--port", "/dev/ttyACM9"])
        self.assertEqual(app.state.profile.key, "aiov2")
        find_port.assert_not_called()
        c5.assert_not_called()
        routes = app.engine.configure_receivers.call_args.args[0]
        self.assertEqual([route.profile.key for route in routes], ["aiov2", "c5"])
        routes[1].factory()
        c5.assert_called_once_with("/dev/ttyACM9")

    def test_discovered_c5_resolves_current_port_on_every_connection(self):
        from hog.engine import State
        from hog.proto import HogError
        for args, count in (([], 1), ([], 0), (["--radio", "c5"], 0),
                            (["--radio", "c5"], 1), (["--frequency", "5880"], 1),
                            (["--radio", "mediatek", "--wifi-interface", "wlan9"], 1)):
            with self.subTest(args=args, count=count):
                app = mock.Mock(state=State())
                with mock.patch("hog.app.App", return_value=app) as make_app, \
                        mock.patch("hog.proto.find_port", return_value="/dev/ttyACM0") as ports, \
                        mock.patch("hog.aiov2.device_count", return_value=count), \
                        mock.patch("hog.ac1200.find_interface", return_value=None), \
                        mock.patch("hog.proto.C5Radio") as c5:
                    self.assertEqual(main(["--frames", "1", *args]), 0)
                    c5.assert_not_called()
                    ports.assert_called_once_with(espressif_only=True)
                    if count:
                        routes = app.engine.configure_receivers.call_args.args[0]
                        factory = next(route.factory for route in routes if route.profile.key == "c5")
                    else:
                        app.engine.configure_receivers.assert_not_called()
                        factory = make_app.call_args.args[0]
                    # The route can stay idle while USB changes its tty name.
                    ports.return_value = "/dev/ttyACM1"
                    factory()
                    c5.assert_called_once_with("/dev/ttyACM1")
                    c5.reset_mock()
                    ports.return_value = None
                    with self.assertRaisesRegex(HogError, "no ESP32-C5"):
                        factory()
                    # None would trigger the legacy arbitrary-tty fallback.
                    c5.assert_not_called()
                    ports.return_value = "/dev/ttyACM2"
                    factory()
                    c5.assert_called_once_with("/dev/ttyACM2")
                    self.assertEqual(ports.call_args_list, [mock.call(espressif_only=True)] * 4)

    def test_explicit_c5_port_stays_fixed_across_connection_attempts(self):
        from hog.engine import State
        for args in ([], ["--radio", "aiov2"],
                     ["--radio", "mediatek", "--wifi-interface", "wlan9"]):
            with self.subTest(args=args):
                app = mock.Mock(state=State())
                with mock.patch("hog.app.App", return_value=app), \
                        mock.patch("hog.proto.find_port") as ports, \
                        mock.patch("hog.aiov2.device_count", return_value=1), \
                        mock.patch("hog.ac1200.find_interface", return_value=None), \
                        mock.patch("hog.proto.C5Radio") as c5:
                    self.assertEqual(main(["--frames", "1", "--port", "/dev/c5", *args]), 0)
                    routes = app.engine.configure_receivers.call_args.args[0]
                    factory = next(route.factory for route in routes if route.profile.key == "c5")
                    factory()
                    factory()
                    self.assertEqual(c5.call_args_list, [mock.call("/dev/c5")] * 2)
                    ports.assert_not_called()

    def test_video_options_reach_application_and_reject_invalid_values(self):
        for width in (96, 192, 256):
            app, *_ = self.launch(["--radio", "c5", "--video-port", "8767", "--vtx-width", str(width)])
            self.assertEqual((app.video_port, app.state.vtx_width), (8767, width))
        for args in (("--video-port", "0"), ("--video-port", "65536"),
                     ("--video-port", "127.0.0.1:8767"), ("--vtx-width", "512")):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), mock.patch("hog.app.App") as app:
                with self.assertRaises(SystemExit):
                    main(["--demo", "--frames", "1", *args])
                app.assert_not_called()

    def test_explicit_snapshot_session_registers_all_three_receivers(self):
        with mock.patch("hog.mediatek.MediaTekRadio") as mediatek:
            app, _, aio, c5, find_port, *_ = self.launch(
                ["--radio", "mediatek", "--wifi-interface", "wlan9", "--port", "/dev/ttyACM9",
                 "--mode", "WIFI", "--bluetooth", "off"])
        routes = app.engine.configure_receivers.call_args.args[0]
        self.assertEqual([route.profile.key for route in routes], ["mediatek", "aiov2", "c5"])
        self.assertEqual(routes[0].resource, "ac1200")
        mediatek.assert_called_once_with(interface="wlan9")
        aio.assert_not_called()
        c5.assert_not_called()
        find_port.assert_not_called()
        app.engine.configure_wifi.assert_not_called()

    def test_auto_selects_installed_aio_with_fm_panorama(self):
        app, radio, aio, c5, find_port, devices = self.launch([])
        self.assertEqual(app.state.profile.key, "aiov2")
        self.assertEqual((app.state.band, app.state.mode), ("fm", "PANO"))
        self.assertTrue(88 <= app.state.centre_mhz <= 108)
        self.assertIs(radio, aio.return_value)
        aio.assert_called_once_with(device=0)
        c5.assert_not_called()

    def test_missing_rtl_library_or_device_keeps_aio_retry_path(self):
        from hog.proto import HogError
        for error in (None, HogError("library absent"), OSError("loader failed")):
            with self.subTest(error=error):
                app, radio, aio, c5, find_port, devices = self.launch([], count=0, detection_error=error)
                self.assertEqual(app.state.profile.key, "aiov2")
                self.assertIs(radio, aio.return_value)
                c5.assert_not_called()
                find_port.assert_called_once_with(espressif_only=True)

    def test_auto_keeps_explicit_missing_aio_with_detected_c5(self):
        from hog.proto import HogError
        for selector, expected in ((["--serial", "LOST"], {"device": 0, "serial": "LOST"}),
                                   (["--device", "0"], {"device": 0})):
            for failure in (None, HogError("library absent"), OSError("loader failed")):
                with self.subTest(selector=selector, failure=failure):
                    app, _, aio, c5, *_ = self.launch(
                        [*selector, "--frequency", "145.525"], port="/dev/ttyACM0",
                        count=0, detection_error=failure)
                    self.assertEqual((app.state.profile.key, app.state.mode, app.state.centre_mhz),
                                     ("aiov2", "LIVE", 145.525))
                    self.assertEqual([route.profile.key for route in
                                      app.engine.configure_receivers.call_args.args[0]], ["aiov2", "c5"])
                    aio.assert_called_once_with(**expected)
                    c5.assert_not_called()

    def test_explicit_missing_aio_preserves_c5_startup_choices(self):
        for start in (["--port", "/dev/ttyACM0"], ["--frequency", "5880"],
                      ["--mode", "BLE"], ["--band", "5"]):
            with self.subTest(start=start):
                app, _, aio, c5, *_ = self.launch(
                    ["--serial", "LOST", *start], port="/dev/ttyACM0", count=0)
                self.assertEqual(app.state.profile.key, "c5")
                routes = app.engine.configure_receivers.call_args.args[0]
                self.assertEqual([route.profile.key for route in routes], ["c5", "aiov2"])
                c5.assert_called_once_with("/dev/ttyACM0")
                aio.assert_not_called()
                routes[1].factory()
                aio.assert_called_once_with(device=0, serial="LOST")

    def test_explicit_serial_port_selects_c5_and_registers_detected_aio(self):
        app, radio, aio, c5, find_port, devices = self.launch(["--port", "/dev/ttyACM9"])
        c5.assert_called_once_with("/dev/ttyACM9")
        find_port.assert_not_called()
        devices.assert_called_once_with()
        self.assertEqual([route.profile.key for route in app.engine.configure_receivers.call_args.args[0]],
                         ["c5", "aiov2"])

    def test_data_defaults_to_aprs_or_uses_the_requested_channel(self):
        for mhz in (None, 144.39, 161.975, 162, 162.025, 433.92, 868.3, 915):
            with self.subTest(mhz=mhz):
                args = ["--mode", "DATA"]
                if mhz is not None:
                    args.extend(["--frequency", str(mhz)])
                app, _, _, c5, *_ = self.launch(args, port="/dev/ttyACM0")
                self.assertEqual((app.state.profile.key, app.state.mode, app.state.centre_mhz),
                                 ("aiov2", "DATA", mhz or 144.8))
                c5.assert_not_called()

    def test_tetra_starts_on_exact_carrier_with_aio_beside_c5(self):
        app, _, _, c5, *_ = self.launch(["--mode", "TETRA", "--frequency", "420.0125"],
                                         port="/dev/ttyACM0")
        self.assertEqual((app.state.profile.key, app.state.mode, app.state.centre_mhz),
                         ("aiov2", "TETRA", 420.0125))
        c5.assert_not_called()

    def test_explicit_aio_preserves_device_and_fractional_frequency(self):
        app, radio, aio, c5, find_port, devices = self.launch(
            ["--radio", "aiov2", "--device", "2", "--frequency", "145.525"])
        aio.assert_called_once_with(device=2)
        find_port.assert_called_once_with(espressif_only=True)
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

    def test_serial_and_ppm_configure_aio_beside_an_initial_c5(self):
        _, _, aio, *_ = self.launch(["--serial", "001234", "--ppm", "12"])
        aio.assert_called_once_with(device=0, serial="001234", ppm=12)
        cases = ((["--serial", "001234", "--ppm", "-2"], 0,
                  dict(device=0, serial="001234", ppm=-2)),
                 (["--device", "2"], 0, dict(device=2)),
                 (["--ppm", "0"], 1, dict(device=0, ppm=0)))
        for options, count, expected in cases:
            with self.subTest(options=options):
                app, _, aio, _, _, devices = self.launch(["--radio", "c5", *options], count=count)
                self.assertEqual(app.state.profile.key, "c5")
                routes = app.engine.configure_receivers.call_args.args[0]
                self.assertEqual([route.profile.key for route in routes], ["c5", "aiov2"])
                aio.assert_not_called()
                routes[1].factory()
                routes[1].factory()
                self.assertEqual(aio.call_args_list, [mock.call(**expected)] * 2)
                if count == 0:  # Explicit selectors work while USB power is off.
                    devices.assert_not_called()

    def test_incompatible_options_fail_before_the_app_starts(self):
        cases = [
            (["--radio", "ac1200", "--port", "fake"], "--port"),
            (["--radio", "aiov2", "--demo"], "--demo"),
            (["--radio", "ac1200", "--device", "0"], "--device"),
            (["--demo", "--device", "0"], "--device"),
            (["--radio", "ac1200", "--serial", "123"], "--serial"),
            (["--demo", "--serial", "123"], "--serial"),
            (["--radio", "c5", "--ppm", "0"], "--ppm"),
            (["--demo", "--ppm", "12"], "--ppm"),
            (["--radio", "aiov2", "--device", "1", "--serial", "123"], "--serial"),
            (["--radio", "aiov2", "--band", "5"], "--band"),
            (["--radio", "c5", "--band", "fm"], "--band"),
            (["--radio", "aiov2", "--mode", "BLE"], "--mode"),
            (["--radio", "aiov2", "--mode", "DATA", "--frequency", "98"], "DATA takes"),
            (["--radio", "c5", "--mode", "DATA"], "--mode"),
            (["--radio", "aiov2", "--mode", "TETRA"], "--frequency"),
            (["--radio", "aiov2", "--mode", "TETRA", "--frequency", "28.9"], "--frequency"),
            (["--radio", "aiov2", "--survey", "--no-wifi"], "--survey"),
            (["--radio", "aiov2", "--frequency", "2400"], "--frequency"),
            (["--radio", "aiov2", "--frequency", "0.099"], "--frequency"),
            (["--radio", "c5", "--frequency", "4000"], "--frequency"),
            (["--radio", "aiov2", "--mode", "PANO", "--frequency", "145"], "--frequency"),
            (["--radio", "c5", "--mode", "BLE", "--frequency", "2412"], "--frequency"),
        ]
        for args, option in cases:
            with self.subTest(args=args):
                err = io.StringIO()
                with mock.patch("hog.app.App") as app, \
                        mock.patch("hog.aiov2.device_count", return_value=0), contextlib.redirect_stderr(err):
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
