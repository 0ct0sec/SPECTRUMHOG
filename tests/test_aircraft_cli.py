# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft launch settings select the receiver preset."""
import contextlib
import io
import unittest
from unittest import mock

from hog.__main__ import main
from hog.engine import State
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class AircraftLaunchTests(unittest.TestCase):
    def test_launch_defaults_to_1090_even_with_another_panorama_band(self):
        for extra in ([], ["--frequency", "1090"], ["--band", "air"],
                      ["--serial", "TEST123", "--ppm", "-2"]):
            with self.subTest(extra=extra):
                app = mock.Mock(state=State())
                with mock.patch("hog.app.App", return_value=app):
                    result = main(["--frames", "1", "--radio", "aiov2",
                                   "--mode", "ADSB", *extra])
                self.assertEqual(result, 0)
                self.assertEqual(app.state.profile, AIOV2_PROFILE)
                self.assertEqual(app.state.mode, "ADSB")
                self.assertEqual(app.state.centre_mhz, 1090.0)
                app.run.assert_called_once()

    @mock.patch("sys.stdin.isatty", new=lambda: True)
    @mock.patch("sys.stdout.isatty", new=lambda: True)
    def test_explicit_and_saved_aircraft_source(self):
        for args, selected, freq in (([], "glider", 868.3), (["--frames", "1"], "1090", 1090),
                                     (["--aircraft-source", "uat"], "uat", 978)):
            with self.subTest(args=args), mock.patch("hog.aircraft_sources.load_selection", return_value=("glider", 0)), \
                    mock.patch("hog.app.App", return_value=mock.Mock(state=State())) as app:
                self.assertEqual(main(["--radio", "aiov2", "--mode", "ADSB", "--no-wifi", *args]), 0)
                self.assertEqual(app.return_value.state.centre_mhz, freq)
                self.assertEqual(app.return_value.state.aircraft_source, selected)

    @mock.patch("hog.aiov2.device_count", new=lambda: 0)
    def test_unavailable_modes_and_non_1090_frequency_fail_before_open(self):
        cases = [
            ["--radio", "c5", "--mode", "ADSB"],
            ["--demo", "--mode", "ADSB"],
            ["--radio", "c5", "--aircraft-source", "uat"],
            ["--radio", "aiov2", "--mode", "ADSB", "--aircraft-source", "uat", "--frequency", "1090"],
            ["--radio", "aiov2", "--mode", "ADSB", "--squelch", "41"],
        ]
        cases += [["--radio", "aiov2", "--mode", "ADSB", "--frequency", value]
                  for value in ("978", "1090.000001", "1089.999999", "145.5")]
        for args in cases:
            with self.subTest(args=args), mock.patch("hog.app.App") as app, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                app.assert_not_called()

    def test_only_aio_profile_advertises_aircraft_mode(self):
        self.assertIn("ADSB", AIOV2_PROFILE.modes)
        self.assertNotIn("ADSB", C5_PROFILE.modes)

    def test_receiver_location_is_optional_and_survives_non_aircraft_startup(self):
        for mode in ("ADSB", "LIVE", "PANO"):
            for location in (None, (0, 0), (-90, -180), (90, 180), (52.2297, 21.0122)):
                with self.subTest(mode=mode, location=location):
                    app = mock.Mock(state=State())
                    args = ["--frames", "1", "--radio", "aiov2", "--mode", mode]
                    if location is not None:
                        args += ["--receiver-lat", str(location[0]),
                                 "--receiver-lon", str(location[1])]
                    with mock.patch("hog.app.App", return_value=app):
                        self.assertEqual(main(args), 0)
                    self.assertEqual(app.state.aircraft_receiver, location)
                    self.assertEqual(app.state.mode, mode)

    def test_invalid_receiver_location_fails_before_open(self):
        cases = [
            (["--radio", "aiov2", "--receiver-lat", "0"], "must be supplied together"),
            (["--radio", "aiov2", "--receiver-lon", "0"], "must be supplied together"),
            (["--radio", "c5", "--receiver-lat", "0", "--receiver-lon", "0"], "requires an AIO"),
            (["--demo", "--receiver-lat", "0", "--receiver-lon", "0"], "requires an AIO"),
            (["--list-devices", "--receiver-lat", "0", "--receiver-lon", "0"], "cannot be used"),
        ]
        for option, values in (("--receiver-lat", ("-90.1", "90.1", "nan", "inf", "-inf", "bad")),
                               ("--receiver-lon", ("-180.1", "180.1", "nan", "inf", "-inf", "bad"))):
            cases += [(["--radio", "aiov2", option + "=" + value], "use a finite") for value in values]
        for args, expected in cases:
            with self.subTest(args=args), mock.patch("hog.app.App") as app, \
                    mock.patch("hog.aiov2.device_count", return_value=0), \
                    mock.patch("hog.aiov2.list_devices") as devices, \
                    contextlib.redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(expected, error.getvalue())
                app.assert_not_called()
                devices.assert_not_called()

    def test_auto_selected_aio_accepts_receiver_location(self):
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app), \
                mock.patch("hog.proto.find_port", return_value=None), \
                mock.patch("hog.aiov2.device_count", return_value=1):
            self.assertEqual(main(["--frames", "1", "--receiver-lat", "0",
                                   "--receiver-lon", "0"]), 0)
        self.assertEqual(app.state.profile, AIOV2_PROFILE)
        self.assertEqual(app.state.aircraft_receiver, (0.0, 0.0))

    def test_gps_default_custom_and_disabled_settings_survive_startup(self):
        for mode in ("ADSB", "LIVE", "PANO"):
            for args, endpoint in (([], ("127.0.0.1", 2947)),
                                   (["--gpsd", "localhost:2948"], ("localhost", 2948)),
                                   (["--gpsd", "192.0.2.1:1"], ("192.0.2.1", 1)),
                                   (["--gpsd", "[::1]:65535"], ("::1", 65535)),
                                   (["--gpsd", "[fe80::1%eth0]:2947"], ("fe80::1%eth0", 2947)),
                                   (["--no-gps"], None)):
                with self.subTest(mode=mode, args=args):
                    app = mock.Mock(state=State())
                    with mock.patch("hog.app.App", return_value=app), \
                            mock.patch("hog.gps.Client") as gps_client:
                        result = main(["--frames", "1", "--radio", "aiov2", "--mode", mode, *args])
                    self.assertEqual(result, 0)
                    self.assertEqual(app.gps_endpoint, endpoint)
                    self.assertEqual(app.state.mode, mode)
                    gps_client.assert_not_called()  # Launch config never connects itself.

    def test_gps_settings_leave_manual_receiver_coordinates_intact(self):
        for args in (["--no-gps"], ["--gpsd", "localhost:2948"]):
            app = mock.Mock(state=State())
            with self.subTest(args=args), mock.patch("hog.app.App", return_value=app):
                result = main(["--frames", "1", "--radio", "aiov2", "--mode", "ADSB",
                               "--receiver-lat", "0", "--receiver-lon", "-180", *args])
            self.assertEqual(result, 0)
            self.assertEqual(app.state.aircraft_receiver, (0.0, -180.0))

    def test_invalid_gps_endpoints_fail_before_open(self):
        for endpoint in ("host", "host:", ":2947", "host:0", "host:-1", "host:65536",
                         "host:nan", "host:inf", "host:1.5", "::1:2947", "[]:2947",
                         "a b:2947", " host:2947", "host\n:2947", "host\0:2947",
                         "host\x1b:2947", "host]:2947", "[host:2947", "[host]:2947",
                         "[127.0.0.1]:2947", "[::zzz]:2947", "a" * 64 + ".local:2947"):
            with self.subTest(endpoint=endpoint), mock.patch("hog.app.App") as app, \
                    mock.patch("hog.gps.Client") as gps_client, \
                    contextlib.redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", "--radio", "aiov2", "--gpsd", endpoint])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("use HOST:PORT", error.getvalue())
                app.assert_not_called()
                gps_client.assert_not_called()

    def test_gps_flags_are_mutually_exclusive_aio_only_and_not_device_listing(self):
        cases = [(["--radio", "aiov2", "--gpsd", "localhost:2947", "--no-gps"], "not allowed")]
        for flags in (["--gpsd", "localhost:2947"], ["--no-gps"]):
            cases += [(["--radio", "c5", *flags], "requires an AIO"),
                      (["--demo", *flags], "requires an AIO"),
                      (["--list-devices", *flags], "cannot be used")]
        for args, expected in cases:
            with self.subTest(args=args), mock.patch("hog.app.App") as app, \
                    mock.patch("hog.aiov2.device_count", return_value=0), \
                    mock.patch("hog.aiov2.list_devices") as devices, \
                    contextlib.redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(expected, error.getvalue())
                app.assert_not_called()
                devices.assert_not_called()

    def test_gps_flags_follow_auto_receiver_selection(self):
        for flag in (["--gpsd", "localhost:2948"], ["--no-gps"]):
            for port in (None, "/dev/example-c5"):
                app = mock.Mock(state=State())
                with self.subTest(flag=flag, port=port), mock.patch("hog.app.App", return_value=app), \
                        mock.patch("hog.proto.find_port", return_value=port), \
                        mock.patch("hog.aiov2.device_count", return_value=1), \
                        contextlib.redirect_stderr(io.StringIO()):
                    start = [] if port is None else ["--radio", "c5"]
                    self.assertEqual(main([*start, "--frames", "1", *flag]), 0)
                    self.assertEqual(app.state.profile, AIOV2_PROFILE if port is None else C5_PROFILE)
                    self.assertEqual(app.gps_endpoint, None if flag == ["--no-gps"] else ("localhost", 2948))


if __name__ == "__main__":
    unittest.main()


class AircraftLogLaunchTests(unittest.TestCase):
    def test_aircraft_log_opens_before_launch_and_reaches_the_app(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "log.jsonl")
            app = mock.Mock(state=State())
            with mock.patch("hog.app.App", return_value=app):
                self.assertEqual(main(["--frames", "1", "--radio", "aiov2", "--mode", "ADSB",
                                       "--aircraft-log", path]), 0)
            self.assertEqual(app.aircraft_log.path, path)
            self.assertTrue(app.aircraft_log.active)
            app.aircraft_log.close()
            self.assertTrue(os.path.exists(path))
            for args in (["--radio", "aiov2", "--aircraft-log", directory],
                         ["--radio", "c5", "--aircraft-log", path],
                         ["--demo", "--aircraft-log", path],
                         ["--list-devices", "--aircraft-log", path]):
                with self.subTest(args=args), mock.patch("hog.app.App") as unused, \
                        mock.patch("hog.aiov2.device_count", return_value=0), \
                        contextlib.redirect_stderr(io.StringIO()) as stderr:
                    with self.assertRaises(SystemExit):
                        main(["--frames", "1", *args])
                    unused.return_value.run.assert_not_called()
                self.assertIn("--aircraft-log", stderr.getvalue())
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app):
            self.assertEqual(main(["--frames", "1", "--radio", "aiov2", "--mode", "ADSB"]), 0)
        self.assertIsNone(app.aircraft_log)
