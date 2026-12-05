#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Run SPECTRUMHOG's host-side checks from any working directory."""

import argparse
from fnmatch import fnmatchcase
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
SUITES = {"host": "tests", "firmware": "firmware/tests"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", nargs="?", choices=[*SUITES, "demo", "all"], default="all",
                        help="run one suite, print a demo frame, or run all three (default)")
    parser.add_argument("pattern", nargs="?", help="test filename or quoted glob for host or firmware")
    args = parser.parse_args()
    if args.pattern is not None and args.check not in SUITES:
        parser.error("a test pattern requires host or firmware")

    venv_python = ROOT / ".venv/bin/python"
    python = str(venv_python) if os.access(venv_python, os.X_OK) else sys.executable
    pattern = args.pattern if args.pattern is not None else "test*.py"
    for suite, directory in SUITES.items():
        if args.check not in (suite, "all"):
            continue
        if not any(fnmatchcase(path.name, pattern) for path in (ROOT / directory).glob("test*.py")):
            parser.error(f"no test files in {directory} match {pattern!r}")
        print(f"Running {directory} ({pattern})", file=sys.stderr, flush=True)
        result = subprocess.run([python, "-m", "unittest", "discover", "-s", directory,
                                 "-p", pattern], cwd=ROOT)
        if result.returncode:
            return result.returncode

    if args.check in ("demo", "all"):
        width, height = 124, 27
        with tempfile.TemporaryDirectory() as tmp:
            frame = Path(tmp) / "frame.txt"
            result = subprocess.run([python, "-m", "hog", "--demo", "--frames", "12",
                                     "--size", f"{width}x{height}", "--dump", frame], cwd=ROOT)
            if result.returncode:
                return result.returncode
            contents = frame.read_text(encoding="utf-8")
            rows = contents.splitlines()
            if not contents.strip() or len(rows) != height or max(map(len, rows)) > width:
                print(f"Expected a populated {width}×{height} demo frame", file=sys.stderr)
                return 1
            print(contents, end="" if contents.endswith("\n") else "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
