# SPDX-License-Identifier: GPL-3.0-or-later
"""TETRA startup requires an explicit channel and an AIO receiver."""
import contextlib
import io
import unittest
from unittest import mock

from hog.__main__ import main
from hog.engine import State
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class TetraLaunchTests(unittest.TestCase):
    def test_launch_preserves_explicit_frequency_and_receiver_selection(self):
        for frequency in ("29.05", "433.00625", "1740"):
            with self.subTest(frequency=frequency):
                app = mock.Mock(state=State())
                with mock.patch("hog.app.App", return_value=app):
                    result = main(["--frames", "1", "--radio", "aiov2", "--mode", "TETRA",
                                   "--frequency", frequency, "--serial", "TEST123", "--ppm", "-2"])
                self.assertEqual(result, 0)
                self.assertEqual(app.state.profile, AIOV2_PROFILE)
                self.assertEqual(app.state.mode, "TETRA")
                self.assertEqual(app.state.centre_mhz, float(frequency))
                app.run.assert_called_once()

    def test_invalid_or_implicit_channel_fails_before_opening_receiver(self):
        cases = [
            ["--radio", "aiov2", "--mode", "TETRA"],
            ["--radio", "c5", "--mode", "TETRA", "--frequency", "433"],
            ["--demo", "--mode", "TETRA", "--frequency", "433"],
            ["--radio", "aiov2", "--mode", "TETRA", "--frequency", "433", "--squelch", "0"],
        ]
        cases += [["--radio", "aiov2", "--mode", "TETRA", "--frequency", frequency]
                  for frequency in ("0.1", "29.049999", "1740.000001", "nan", "inf")]
        for args in cases:
            with self.subTest(args=args), mock.patch("hog.app.App") as app, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                app.assert_not_called()

    def test_only_aio_profile_advertises_tetra(self):
        self.assertIn("TETRA", AIOV2_PROFILE.modes)
        self.assertNotIn("TETRA", C5_PROFILE.modes)


if __name__ == "__main__":
    unittest.main()
