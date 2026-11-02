# SPDX-License-Identifier: GPL-3.0-or-later
"""Fresh spectra retire acquisition errors without hiding unrelated failures."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.engine import Engine, State, configure_start
from hog.proto import CspecBlock, HogError, HogProtocolError, HogTimeout, Spectrum
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class SpectrumRecoveryTests(unittest.TestCase):
    def engine(self, mode):
        state = State(profile=AIOV2_PROFILE, connected=True)
        configure_start(state, "fm", mode)
        engine = Engine(lambda: None, state, threading.Lock())
        engine.radio = Mock(bytes_in=0)
        self.addCleanup(engine._stop_streams)
        return engine

    def acquisition(self, engine):
        state = engine.state
        if state.mode == "LIVE":
            result = Spectrum(state.centre_mhz, state.nfft, 2_400_000,
                              np.full(state.nfft, -6000, dtype="<i2").tobytes())
            return engine.radio.spec, result
        result = [Spectrum(88.5 + index, 512, 2_400_000,
                           np.full(512, -6000, dtype="<i2").tobytes())
                  for index in range(20)]
        return engine.radio.sweep, result

    def serve_cycles(self, engine, count=1):
        errors = []

        def after_acquisition():
            errors.append(engine.state.error)
            if len(errors) >= count:
                engine.post("quit")

        def wait_without_delay(_seconds):
            engine._drain_cmds()
            return True

        with patch.object(engine, "_bytes_rate", side_effect=after_acquisition), \
                patch.object(engine, "_wait", side_effect=wait_without_delay):
            self.assertFalse(engine._serve())
        return errors

    def test_current_spectrum_clears_recovered_acquisition_failure(self):
        for mode in ("LIVE", "PANO"):
            for failure in (HogError("capture refused"), HogTimeout("spectrum reply"),
                            HogProtocolError("broken spectrum")):
                with self.subTest(mode=mode, failure=failure):
                    engine = self.engine(mode)
                    acquire, result = self.acquisition(engine)
                    acquire.side_effect = [failure, result]
                    self.assertEqual(self.serve_cycles(engine), [""])
                    self.assertEqual(engine.state.live_rows + engine.state.pano_rows, 1)

    def test_acquisition_after_resync_retries_clears_the_latest_failure(self):
        for mode in ("LIVE", "PANO"):
            with self.subTest(mode=mode):
                engine = self.engine(mode)
                acquire, result = self.acquisition(engine)
                acquire.side_effect = [HogTimeout("spectrum reply"), result]
                engine.radio.sync.side_effect = [HogTimeout("first sync failed"),
                                                HogTimeout("second sync failed"), None]
                self.assertEqual(self.serve_cycles(engine), [""])
                self.assertEqual(engine.radio.sync.call_count, 3)
                self.assertFalse(engine._needs_sync)

    def test_empty_panorama_does_not_claim_acquisition_recovery(self):
        engine = self.engine("PANO")
        acquire, result = self.acquisition(engine)
        acquire.side_effect = [HogError("sweep refused"), [], result]
        self.assertEqual(self.serve_cycles(engine, 2), ["sweep refused", ""])
        self.assertEqual(engine.state.pano_rows, 1)

    def test_pause_keeps_acquisition_error_until_a_fresh_spectrum(self):
        for mode in ("LIVE", "PANO"):
            with self.subTest(mode=mode):
                engine = self.engine(mode)
                acquire, result = self.acquisition(engine)
                attempts = 0
                paused_errors = []
                drain = engine._drain_cmds

                def acquire_then_pause(*_args):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        engine.state.paused = True
                        raise HogTimeout("spectrum reply")
                    return result

                def resume_after_observing_pause(timeout=0.0):
                    if engine.state.paused:
                        paused_errors.append((engine.state.error,
                                              engine.state.live_rows + engine.state.pano_rows))
                        engine.post("paused", False)
                    return drain(0)

                acquire.side_effect = acquire_then_pause
                with patch.object(engine, "_drain_cmds", side_effect=resume_after_observing_pause):
                    self.assertEqual(self.serve_cycles(engine), [""])
                self.assertEqual(paused_errors, [("timeout: spectrum reply", 0)])

    def test_new_control_error_survives_acquisition_recovery(self):
        for mode in ("LIVE", "PANO"):
            with self.subTest(mode=mode):
                engine = self.engine(mode)
                acquire, result = self.acquisition(engine)
                attempts = 0

                def acquire_then_queue_invalid_control(*_args):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        engine.post("gain", -1)
                        raise HogError("capture refused")
                    return result

                acquire.side_effect = acquire_then_queue_invalid_control
                expected = "gain must be 0 to 127 in steps of 1"
                self.assertEqual(self.serve_cycles(engine, 2), [expected, expected])

    def test_new_storage_error_survives_acquisition_recovery(self):
        for mode in ("LIVE", "PANO"):
            with self.subTest(mode=mode):
                engine = self.engine(mode)
                acquire, result = self.acquisition(engine)
                acquire.side_effect = [HogError("capture refused"), result, result]
                error = "cannot save capture: disk full"
                with patch.object(engine, "_apply_deferred", side_effect=[None, HogError(error), None, None]):
                    self.assertEqual(self.serve_cycles(engine, 2), [error, error])

    def test_unrelated_error_is_not_cleared_by_successful_spectra(self):
        for mode in ("LIVE", "PANO"):
            for error in ("gain must be 0 to 127 in steps of 1", "cannot save capture: disk full"):
                with self.subTest(mode=mode, error=error):
                    engine = self.engine(mode)
                    acquire, result = self.acquisition(engine)
                    acquire.return_value = result
                    engine.state.error = error
                    self.assertEqual(self.serve_cycles(engine, 2), [error, error])

    def test_continuous_live_spectrum_confirms_acquisition_recovery(self):
        for failure in (HogError("continuous start refused"), HogTimeout("continuous header")):
            with self.subTest(failure=failure):
                engine = self.engine("LIVE")
                engine.state.profile = C5_PROFILE
                configure_start(engine.state, "2.4", "LIVE")
                engine.state.continuous = True
                engine.radio.cspec_start.side_effect = [failure, {"mhz": 2437, "fs": 10_000_000}]
                samples = np.full((2, 256), 24, dtype=np.uint8)
                engine.radio.cspec_iter.return_value = iter([
                    CspecBlock(1, 0, 2, 256, 1, 0, samples.tobytes())])
                # Continuous mode reports byte rate for each received block,
                # as well as when its streaming loop returns to the server.
                errors = self.serve_cycles(engine)
                self.assertTrue(errors)
                self.assertEqual(set(errors), {""})
                self.assertEqual(engine.state.live_rows, 1)
                self.assertEqual(engine.state.live_measurement.key[2], "cont")
                self.assertEqual(engine.radio.cspec_stop.call_count, 2)

    def test_control_timeout_clears_after_resync_restore_and_current_spectrum(self):
        for mode in ("LIVE", "PANO"):
            with self.subTest(mode=mode):
                engine = self.engine(mode)
                acquire, result = self.acquisition(engine)
                acquire.return_value = result
                engine.radio.gain_manual.side_effect = [HogTimeout("gain reply"), None]
                engine._apply("gain", (10,))
                self.assertEqual(engine.state.error, "gain reply")
                self.assertTrue(engine._rx_dirty)
                self.assertTrue(engine._needs_sync)
                self.assertEqual(self.serve_cycles(engine), [""])
                engine.radio.sync.assert_called_once()
                self.assertEqual(engine.radio.gain_manual.call_count, 2)
                self.assertEqual(engine.state.gain, 10)
                self.assertFalse(engine._rx_dirty)
                self.assertFalse(engine._needs_sync)

    def test_deferred_receiver_restore_timeout_clears_after_acquisition(self):
        for mode in ("LIVE", "PANO"):
            with self.subTest(mode=mode):
                engine = self.engine(mode)
                acquire, result = self.acquisition(engine)
                acquire.return_value = result
                engine.state.gain = 10
                engine._rx_dirty = True
                engine.radio.gain_manual.side_effect = [HogTimeout("restore gain reply"), None]
                self.assertEqual(self.serve_cycles(engine), [""])
                engine.radio.sync.assert_called_once()
                self.assertEqual(engine.radio.gain_manual.call_count, 2)
                self.assertFalse(engine._rx_dirty)


if __name__ == "__main__":
    unittest.main()
