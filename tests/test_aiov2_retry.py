# SPDX-License-Identifier: GPL-3.0-or-later
"""A disconnected USB worker can report the missing SDR without loading DSP."""
from pathlib import Path
import subprocess
import sys
import unittest


class RetryTests(unittest.TestCase):
    def test_missing_receiver_needs_no_numpy(self):
        # A fresh interpreter matches the spawned worker. Other tests have
        # already imported NumPy, so checking in this process would miss it.
        script = """
import sys
sys.modules['numpy'] = None
from hog.aiov2 import _RTLDevice
from hog.proto import HogError

class EmptyBus:
    def rtlsdr_get_device_count(self):
        return 0

for options in ({'device': 1}, {'serial': 'absent'}):
    try:
        _RTLDevice(lib=EmptyBus(), **options).open()
    except HogError as exc:
        if 'no RTL-SDR' not in str(exc):
            raise
    else:
        raise AssertionError('missing receiver was accepted')
"""
        subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                       check=True, timeout=10)
