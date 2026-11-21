# SPDX-License-Identifier: GPL-3.0-or-later
"""Voice launch options select an explicit analog channel before opening USB."""
import contextlib
import io
import unittest
from unittest import mock

from hog.__main__ import main
from hog.engine import State


class VoiceLaunchTests(unittest.TestCase):
    def test_voice_modes_keep_full_channel_precision_and_squelch(self):
        for mode in ("NFM", "AM"):
            for threshold in (None, "0", "8.5", "40"):
                with self.subTest(mode=mode, threshold=threshold):
                    app = mock.Mock(state=State())
                    args = ["--frames", "1", "--radio", "aiov2", "--mode", mode,
                            "--frequency", "145.50625"]
                    if threshold is not None:
                        args += ["--squelch", threshold]
                    with mock.patch("hog.app.App", return_value=app):
                        self.assertEqual(main(args), 0)
                    self.assertEqual(app.state.mode, mode)
                    self.assertEqual(app.state.centre_mhz, 145.50625)
                    self.assertEqual(app.state.voice_squelch_db, 8 if threshold is None else float(threshold))

    def test_voice_requires_aio_explicit_channel_and_tuner_range(self):
        cases = []
        for mode in ("NFM", "AM"):
            cases += [["--radio", "c5", "--mode", mode, "--frequency", "145.5"],
                      ["--radio", "aiov2", "--mode", mode]]
            cases += [["--radio", "aiov2", "--mode", mode, "--frequency", value]
                      for value in ("29.049999", "0.1", "1740.000001")]
        cases += [["--radio", "aiov2", "--squelch", "8"],
                  ["--radio", "aiov2", "--mode", "FM", "--squelch", "8"],
                  ["--list-devices", "--squelch", "8"]]
        for args in cases:
            with self.subTest(args=args), mock.patch("hog.app.App") as app, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                app.assert_not_called()

    def test_sideband_accepts_hf_and_rejects_the_path_gap(self):
        app = mock.Mock(state=State())
        with mock.patch("hog.app.App", return_value=app):
            self.assertEqual(main(["--frames", "1", "--radio", "aiov2", "--mode", "USB",
                                   "--frequency", "7.1"]), 0)
        self.assertEqual((app.state.mode, app.state.centre_mhz), ("USB", 7.1))
        for value in ("28.7999999", "28.8", "29.0", "29.049"):
            with self.subTest(value=value), mock.patch("hog.app.App") as started, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", "--radio", "aiov2", "--mode", "LSB",
                          "--frequency", value])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("28.8", err.getvalue())
                started.assert_not_called()

    def test_invalid_squelch_is_rejected_before_open(self):
        for value in ("-1", "40.1", "nan", "inf", "loud"):
            with self.subTest(value=value), mock.patch("hog.app.App") as app, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", "--radio", "aiov2", "--mode", "AM",
                          "--frequency", "121.5", "--squelch", value])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("--squelch", err.getvalue())
                app.assert_not_called()


if __name__ == "__main__":
    unittest.main()
