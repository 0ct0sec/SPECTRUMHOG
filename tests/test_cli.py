# SPDX-License-Identifier: GPL-3.0-or-later
"""Launch errors are reported before a radio or terminal is opened."""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from hog.__main__ import main


class LaunchTests(unittest.TestCase):
    def test_invalid_options_fail_before_the_app_starts(self):
        cases = [
            ("--frames", "0"), ("--frames", "-1"), ("--frames", "1.5"),
            ("--fps", "0"), ("--fps", "-1"), ("--fps", "nan"),
            ("--fps", "inf"), ("--fps", "1e-320"), ("--fps", "1e-300"), ("--fps", "fast"),
            ("--size", "80"), ("--size", "80x"), ("--size", "80x24x2"),
            ("--size", "widex24"), ("--size", "0x24"), ("--size", "80x-1"),
            ("--size", "39x12"), ("--size", "40x11"),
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


if __name__ == "__main__":
    unittest.main()
