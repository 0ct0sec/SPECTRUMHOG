# SPDX-License-Identifier: GPL-3.0-or-later
"""Run real PARLIO lifecycle functions without ESP-IDF or radio hardware."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("cc"), "Host C compiler unavailable")
class ParlioLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        tmp = Path(directory.name)
        header = ROOT / "main/families/c5_c6_c61/parlio_cap.h"
        source = header.read_text()
        # Compile the production state declarations and functions verbatim.
        # Routing/GDMA, DSP and command handlers elsewhere in the large header
        # need platform headers and are outside this lifecycle regression.
        start = source.index("#define PE_RING ")
        end = source.index("/* Next block", start)
        stop = source.index("static void pe_stop(", end)
        stop_end = source.index("/* Any line", stop)
        extracted = []
        for a, b in ((start, end), (stop, stop_end)):
            line = source.count("\n", 0, a) + 1
            extracted.append(f'#line {line} "{header}"\n' + source[a:b])
        (tmp / "parlio_lifecycle.inc").write_text("\n".join(extracted))
        cls.executable = tmp / "parlio_lifecycle"
        build = subprocess.run([
            "cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
            "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I" + str(tmp),
            str(ROOT / "tests/parlio_lifecycle_host_test.c"), "-o", str(cls.executable),
        ], capture_output=True, text=True)
        if build.returncode:
            raise RuntimeError(build.stdout + build.stderr)

    def run_case(self, case):
        result = subprocess.run([str(self.executable), case], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)

    def test_allocation_failure_restores_filter_and_allows_retry(self):
        self.run_case("allocation_failure")

    def test_failed_filter_read_does_not_disable_the_existing_filter(self):
        self.run_case("filter_read_failure")

    def test_open_failure_releases_resources_and_restores_filter(self):
        self.run_case("open_failure")

    def test_receive_failure_releases_resources_and_restores_filter(self):
        self.run_case("receive_failure")

    def test_heap_and_bank1_start_stop_restore_original_state(self):
        self.run_case("success")


if __name__ == "__main__":
    unittest.main()
