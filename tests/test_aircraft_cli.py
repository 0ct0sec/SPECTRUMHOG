# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft launch settings select the receiver preset."""
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from hog import aircraft_sources as sources, user_config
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


class AircraftScanConfigTests(unittest.TestCase):
    def setUp(self):
        config = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, XDG_CONFIG_HOME=config))
        self.path = user_config.config_path("aircraft-source.json")
        for name in ("sys.stdin.isatty", "sys.stdout.isatty"):
            self.enterContext(mock.patch(name, return_value=True))
        self.enterContext(mock.patch("hog.proto.find_port", return_value=None))

    def launch(self, *args, mode="ADSB"):
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app):
            self.assertEqual(main(["--radio", "aiov2", "--no-wifi", "--mode", mode, *args]), 0)
        return app

    def test_explicit_and_saved_aircraft_source(self):
        user_config.write_json(self.path, "glider")
        for args, selected, freq in (([], "glider", 868.3), (["--frames", "1"], "1090", 1090),
                                     (["--aircraft-source", "uat"], "uat", 978)):
            with self.subTest(args=args):
                state = self.launch(*args).state
                self.assertEqual((state.aircraft_source, state.centre_mhz), (selected, freq))
                self.assertEqual(state.aircraft_dwell_s, 0)

    def test_subset_restores_in_picker_order_even_from_the_panorama(self):
        selected = tuple(sources.SOURCES)[1:]
        user_config.write_json(self.path, {"source": "all", "dwell_s": 120, "sources": selected[::-1]})
        self.assertEqual(sources.scan_members(selected[::-1]), selected)
        self.assertEqual(sources.load_selection(), ("vdl2", 120))
        for mode in ("ADSB", "PANO"):
            state = self.launch(mode=mode).state
            self.assertEqual(state.aircraft_scan_sources, selected)
            self.assertEqual((state.aircraft_source, state.aircraft_dwell_s), ("vdl2", 120))
            self.assertEqual(state.mode, mode)
            if mode == "ADSB":
                self.assertEqual(state.centre_mhz, 136.8)

    def test_cli_and_headless_choices_leave_saved_subset_alone(self):
        user_config.write_json(self.path, {"source": "all", "dwell_s": 60, "sources": ["vdl2", "uat"]})
        original = self.path.read_bytes()
        all_names = tuple(sources.SOURCES)
        for args, source, dwell, members in (
                (["--frames", "1"], "1090", 0, all_names),
                (["--aircraft-source", "glider"], "glider", 0, all_names),
                (["--aircraft-source", "all"], "1090", 30, all_names),
                (["--aircraft-source", "uat,acars-low"], "acars-low", 30, ("acars-low", "uat")),
                (["--frames", "1", "--aircraft-source", "vdl2,1090", "--aircraft-dwell", "10"],
                 "1090", 10, ("1090", "vdl2"))):
            with self.subTest(args=args):
                state = self.launch(*args).state
                self.assertEqual((state.aircraft_source, state.aircraft_dwell_s, state.aircraft_scan_sources),
                                 (source, dwell, members))
                self.assertEqual(state.centre_mhz, sources.SOURCES[source].mhz)
                self.assertEqual(self.path.read_bytes(), original)

    def test_bad_saved_members_warn_and_fall_back_without_rewriting(self):
        for names in (None, {}, "1090,vdl2", [], ["1090"], ["uat", "uat"], ["all", "vdl2"],
                      ["1090", "unknown"], ["vdl2", ["1090"]], [1090, "uat"]):
            with self.subTest(names=names):
                user_config.write_json(self.path, {"source": "all", "dwell_s": 30, "sources": names})
                original = self.path.read_bytes()
                with self.assertRaises(ValueError):
                    sources.load_selection()
                app = self.launch()
                self.assertEqual((app.state.aircraft_source, app.state.aircraft_dwell_s), ("1090", 0))
                self.assertIn("aircraft-source.json", app.say.call_args.args[0])
                self.assertEqual(self.path.read_bytes(), original)

    def test_invalid_scan_flags_stop_before_discovery(self):
        cases = [["--aircraft-source", names] for names in (
            "", "unknown", "all,1090", "1090,", ",1090", "1090,,vdl2", "vdl2,vdl2", "vdl2,unknown")]
        cases.extend([["--aircraft-dwell", "10"], ["--aircraft-source", "1090", "--aircraft-dwell", "10"],
                      ["--aircraft-source", "1090,vdl2", "--frequency", "1090"],
                      ["--aircraft-source", "1090,vdl2", "--aircraft-dwell", "20"]])
        for args in cases:
            with self.subTest(args=args), mock.patch("hog.proto.find_port") as port, \
                    mock.patch("hog.aiov2.device_count") as rtl, mock.patch("hog.ac1200.find_interface") as wifi:
                with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as result:
                    main(["--frames", "1", "--mode", "ADSB", *args])
                self.assertEqual(result.exception.code, 2)
                self.assertIn("--aircraft-", err.getvalue())
                port.assert_not_called()
                rtl.assert_not_called()
                wifi.assert_not_called()


class AircraftLogLaunchTests(unittest.TestCase):
    def test_aircraft_log_opens_before_launch_and_reaches_the_app(self):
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


if __name__ == "__main__":
    unittest.main()
