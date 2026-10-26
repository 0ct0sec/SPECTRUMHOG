# SPDX-License-Identifier: GPL-3.0-or-later
"""Compile the production HOG command header with mocked ESP-IDF drivers."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("cc"), "Host C compiler unavailable")
class HogCommands(unittest.TestCase):
    def test_survey_and_status(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            (tmp / "driver").mkdir()
            # The harness supplies only the API types and functions used by hog.h.
            (tmp / "driver/gpio.h").write_text("#pragma once\n")
            (tmp / "esp_heap_caps.h").write_text("#pragma once\n")
            executable = tmp / "hog_commands"
            subprocess.run([
                "cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
                "-I" + str(tmp), "-I" + str(ROOT / "main/hog"),
                str(ROOT / "tests/hog_host_test.c"), "-o", str(executable),
            ], check=True, capture_output=True, text=True)
            run = subprocess.run([str(executable)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("PASS", run.stdout)


if __name__ == "__main__":
    unittest.main()
