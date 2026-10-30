# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft launch settings select the fixed 1090 MHz receiver path."""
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

    def test_unavailable_modes_and_non_1090_frequency_fail_before_open(self):
        cases = [
            ["--radio", "c5", "--mode", "ADSB"],
            ["--demo", "--mode", "ADSB"],
            ["--radio", "aiov2", "--mode", "ADSB", "--squelch", "8"],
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


if __name__ == "__main__":
    unittest.main()
