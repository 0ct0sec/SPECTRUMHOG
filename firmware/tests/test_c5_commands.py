# SPDX-License-Identifier: GPL-3.0-or-later
"""Execute C5 DSP command handlers with a mocked radio and transport."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("cc"), "Host C compiler unavailable")
class C5Commands(unittest.TestCase):
    def test_command_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "c5_commands"
            subprocess.run([
                "cc", "-std=gnu11", "-O2", "-fsanitize=undefined",
                "-fno-sanitize-recover=all",
                "-I" + str(ROOT / "main/families/c5_c6_c61"),
                "-I" + str(ROOT / "main/common"),
                str(ROOT / "tests/c5_commands_host_test.c"),
                "-o", str(executable), "-lm",
            ], check=True, capture_output=True, text=True)
            run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("PASS", run.stdout)
