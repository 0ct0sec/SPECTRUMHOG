# SPDX-License-Identifier: GPL-3.0-or-later
"""A recovered airband sweep clears stale errors without hiding new failures."""
import threading
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from hog import fm
from hog.engine import Engine, State
from hog.proto import Capture, HogError, HogProtocolError, HogTimeout
from hog.radios import AIOV2_PROFILE


class AirbandRecoveryTests(unittest.TestCase):
    def engine(self):
        engine = Engine(lambda: None, State(profile=AIOV2_PROFILE, mode="ADSB",
                                          connected=True, centre_mhz=1090), threading.Lock())
        engine.radio = Mock(bytes_in=0)
        tuned = [1090.0]
        engine.radio.set_freq.side_effect = lambda mhz: tuned.__setitem__(0, mhz)
        engine.radio.capture.side_effect = lambda n, rate: Capture(
            n, fm.SAMPLE_RATE, tuned[0], b"\x00\x00" * n)
        activity_patch = patch("hog.engine.airband.activity", return_value=[])
        self.activity = activity_patch.start()
        self.addCleanup(activity_patch.stop)
        self.addCleanup(engine._stop_streams)
        engine._apply("aircraft_listen", (True,))
        engine._apply("aircraft_scan", (True,))
        return engine

    def serve_windows(self, engine, count=1):
        errors = []

        def after_window():
            errors.append(engine.state.error)
            if len(errors) >= count:
                engine.post("quit")

        with patch.object(engine, "_bytes_rate", side_effect=after_window), \
                patch.object(engine, "_wait", return_value=True):
            self.assertFalse(engine._serve())
        return errors

    def fail_once(self, engine, failure, commands=()):
        capture = engine.radio.capture.side_effect
        attempts = 0

        def flaky_capture(*args):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                if isinstance(failure, Exception):
                    raise failure
                return replace(capture(*args), rate_hz=1)
            if attempts == 2:
                for command, value in commands:
                    engine.post(command, value)
            return capture(*args)

        engine.radio.capture.side_effect = flaky_capture

    def test_valid_window_clears_acquisition_failures_with_or_without_hits(self):
        failures = (HogTimeout("scan capture"), HogProtocolError("bad scan reply"),
                    HogError("capture refused"), "invalid capture")
        for failure in failures:
            for hits in ([], [(121.5, 12.0)]):
                with self.subTest(failure=failure, hits=hits):
                    engine = self.engine()
                    self.activity.return_value = hits
                    self.fail_once(engine, failure)
                    self.assertEqual(self.serve_windows(engine), [""])
                    self.assertEqual(engine.state.aircraft_scan_position, 2)
                    self.assertEqual(engine.state.aircraft_scan_holding, bool(hits))
                    self.assertEqual(engine._aircraft_acquisition_error, "")

    def test_resync_retry_is_cleared_after_a_valid_window(self):
        engine = self.engine()
        self.fail_once(engine, HogTimeout("scan capture"))
        engine.radio.sync.side_effect = [HogTimeout("first sync failed"), None]
        self.assertEqual(self.serve_windows(engine), [""])
        self.assertEqual(engine.radio.sync.call_count, 2)
        self.assertFalse(engine._needs_sync)

    def test_receiver_restoration_timeout_clears_after_recovered_scan(self):
        engine = self.engine()
        engine.state.gain = 10
        engine._rx_dirty = True
        engine.radio.gain_manual.side_effect = [HogTimeout("gain reply"), None]
        self.assertEqual(self.serve_windows(engine), [""])
        self.assertEqual(engine.radio.gain_manual.call_count, 2)
        self.assertFalse(engine._rx_dirty)

    def test_temperature_timeout_clears_after_recovered_scan(self):
        engine = self.engine()
        capture = engine.radio.capture.side_effect
        clock = [0.0]

        def advance_clock(*args):
            clock[0] = 11.0
            return capture(*args)

        engine.radio.capture.side_effect = advance_clock
        engine.radio.temperature.side_effect = [HogTimeout("temperature reply"), 20]
        with patch("hog.engine.time.monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(self.serve_windows(engine), [""])
        self.assertEqual(engine.radio.capture.call_count, 2)
        engine.radio.sync.assert_called_once()

    def test_new_command_error_survives_recovery_and_later_windows(self):
        engine = self.engine()
        self.fail_once(engine, HogTimeout("scan capture"), (("voice_squelch", float("nan")),))
        self.assertEqual(self.serve_windows(engine, 2), ["Squelch change must be finite"] * 2)
        self.assertEqual(engine.state.aircraft_scan_position, 3)

    def test_unrelated_error_is_not_cleared_by_successful_scans(self):
        for error in ("Squelch change must be finite", "Audio output failed"):
            with self.subTest(error=error):
                engine = self.engine()
                engine.state.error = error
                self.assertEqual(self.serve_windows(engine, 2), [error] * 2)

    def test_deferred_storage_error_is_not_treated_as_failed_acquisition(self):
        engine = self.engine()
        error = "cannot save capture: disk full"
        with patch.object(engine, "_apply_deferred", side_effect=[HogError(error), None, None]):
            self.assertEqual(self.serve_windows(engine, 2), [error] * 2)

    def test_discarded_window_does_not_claim_recovery(self):
        for command, value in (("paused", True), ("voice_squelch", 1)):
            with self.subTest(command=command):
                engine = self.engine()
                self.fail_once(engine, HogTimeout("scan capture"), ((command, value),))
                self.assertEqual(self.serve_windows(engine), ["timeout: scan capture"])
                self.assertEqual(engine.state.aircraft_scan_position, 0)

    def test_restarted_scan_waits_for_a_current_window_to_clear_acquisition_error(self):
        engine = self.engine()
        self.fail_once(engine, HogTimeout("scan capture"),
                       (("aircraft_scan", False), ("aircraft_scan", True)))
        self.assertEqual(self.serve_windows(engine, 2), ["timeout: scan capture", ""])
        self.assertEqual(engine.state.aircraft_scan_position, 2)

    def test_acquisition_gap_waits_for_a_fresh_window_to_claim_recovery(self):
        commands = (
            (("paused", True), ("paused", False)),
            (("gain", 4), ("gain", None)),
            (("capture", 16384),),
        )
        for pending in commands:
            with self.subTest(commands=pending):
                engine = self.engine()
                self.fail_once(engine, HogTimeout("scan capture"), pending)
                with patch.object(engine, "_capture"):
                    self.assertEqual(self.serve_windows(engine, 2), ["timeout: scan capture", ""])
                self.assertEqual(engine.radio.capture.call_count, 3)
                self.assertEqual(engine.state.aircraft_scan_position, 2)
                self.assertEqual(engine.radio.set_freq.call_args_list[-2:],
                                 [engine.radio.set_freq.call_args] * 2)
                self.assertEqual(engine._aircraft_acquisition_error, "")


if __name__ == "__main__":
    unittest.main()
