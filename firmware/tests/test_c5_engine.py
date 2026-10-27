# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the C5 snapshot engine against a simulated dump peripheral."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("cc"), "Host C compiler unavailable")
class C5Engine(unittest.TestCase):
    def test_capture_boundaries_and_sensor_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            (tmp / "driver").mkdir()
            (tmp / "driver/temperature_sensor.h").write_text("#pragma once\n")
            (tmp / "esp_heap_caps.h").write_text("#pragma once\n")
            executable = tmp / "c5_engine"
            subprocess.run([
                "cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                "-Wno-unused-function", "-O2", "-fsanitize=undefined",
                "-fno-sanitize-recover=all", "-I" + str(tmp),
                "-I" + str(ROOT / "main/families/c5_c6_c61"),
                "-I" + str(ROOT / "main/common"),
                str(ROOT / "tests/c5_engine_host_test.c"), "-o", str(executable),
            ], check=True, capture_output=True, text=True)
            run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("PASS", run.stdout)
