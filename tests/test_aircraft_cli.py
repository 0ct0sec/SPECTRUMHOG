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


if __name__ == "__main__":
    unittest.main()
