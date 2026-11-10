# SPDX-License-Identifier: GPL-3.0-or-later
"""Lifecycle checks count failures honestly against a scripted receiver."""
import unittest
from unittest.mock import Mock

from tools import mediatek_lifecycle as lifecycle
from hog.mediatek import IOC_SNAPSHOT
from hog.proto import HogCancelled, HogError, HogProtocolError


class FakeRadio:
    def __init__(self, *, fail_spec=(), log=None):
        self.transport = Mock(stale_records=0)
        self.cancelled = lambda: False
        self.last_snapshot = Mock(generation=3)
        self.calls = log if log is not None else []
        self.fail_spec = list(fail_spec)

    def open(self):
        self.calls.append("open")

    def close(self):
        self.calls.append("close")

    def set_freq(self, mhz):
        self.calls.append("tune")

    def spec(self, rate, nfft, navg):
        self.calls.append("spec")
        # Mirror the transport: one check before the trigger, then one per wait.
        for _ in range(8):
            if self.cancelled():
                raise HogCancelled()
        if self.fail_spec:
            failure = self.fail_spec.pop(0)
            if failure is not None:
                raise failure


class LifecycleTests(unittest.TestCase):
    def test_cycles_open_and_close_each_session_and_list_failures(self):
        log = []
        radios = [FakeRadio(log=log), FakeRadio(log=log, fail_spec=[HogError("no ring")]), FakeRadio(log=log)]
        result = lifecycle.cycles(lambda: radios.pop(0), 5530, 3)
        self.assertEqual(log, ["open", "tune", "spec", "close"] * 3)
        self.assertEqual(result["failures"], [1])
        self.assertEqual(result["rows"][1]["error"], "no ring")
        self.assertEqual((result["open"]["count"], result["snapshot"]["count"], result["close"]["count"]), (3, 2, 3))

    def test_cancel_points_require_a_clean_following_snapshot(self):
        radio = FakeRadio()
        result = lifecycle.cancellations(lambda: radio, 5530, points=(2, 4))
        self.assertEqual(result["failures"], [])
        self.assertEqual([row["outcome"] for row in result["rows"]], ["cancelled; device stop confirmed"] * 2)
        self.assertEqual(radio.calls, ["open", "tune", "spec", "spec", "spec", "spec", "close"])
        # A snapshot that breaks after a cancel is a failure even when a retune recovers it.
        radio = FakeRadio()
        original = radio.spec
        outcomes = iter([HogProtocolError("capture generation mismatch"), None])

        def spec(rate, nfft, navg):
            original(rate, nfft, navg)
            failure = next(outcomes)
            if failure is not None:
                raise failure

        radio.spec = spec
        result = lifecycle.cancellations(lambda: radio, 5530, points=(3,))
        self.assertEqual(result["failures"], [3])
        self.assertTrue(result["rows"][0]["recovered_by_retune"])
        self.assertEqual(radio.calls[-1], "close")

    def test_abandoned_capture_closes_then_needs_a_fresh_session_to_work(self):
        log = []
        radios = [FakeRadio(log=log), FakeRadio(log=log), FakeRadio(log=log),
                  FakeRadio(log=log, fail_spec=[HogError("stale data")])]
        first = radios[0]
        result = lifecycle.abandoned(lambda: radios.pop(0), 5530, 2)
        first.transport._ioctl.assert_called_once_with(IOC_SNAPSHOT)
        self.assertEqual(log, ["open", "tune", "close", "open", "tune", "spec", "close"] * 2)
        self.assertEqual(result["failures"], [1])
        self.assertEqual(result["rows"][1]["next_error"], "stale data")


if __name__ == "__main__":
    unittest.main()
