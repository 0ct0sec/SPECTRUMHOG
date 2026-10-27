# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the production serial parsers with a mocked UART transport."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("cc"), "Host C compiler unavailable")
class BurstSerial(unittest.TestCase):
    def test_run_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            for name in (
                "driver/uart.h", "esp_attr.h", "esp_check.h", "esp_timer.h",
                "freertos/FreeRTOS.h", "freertos/task.h", "soc/soc_caps.h", "sdkconfig.h",
            ):
                header = tmp / name
                header.parent.mkdir(parents=True, exist_ok=True)
                header.write_text("#pragma once\n")
            executable = tmp / "burst_serial"
            subprocess.run([
                "cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
                "-fsanitize=undefined", "-fno-sanitize-recover=all",
                "-I" + str(tmp), "-I" + str(ROOT / "main/common"),
                str(ROOT / "tests/burst_serial_host_test.c"), "-o", str(executable),
            ], check=True, capture_output=True, text=True)
            run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("PASS", run.stdout)
