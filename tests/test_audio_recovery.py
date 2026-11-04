# SPDX-License-Identifier: GPL-3.0-or-later
"""Audio receiver recovery must not erase capture and control failures."""
from dataclasses import replace
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.engine import Engine, State
from hog.proto import Capture, HogError, HogProtocolError, HogTimeout
from hog.radios import AIOV2_PROFILE


class AudioRecoveryTests(unittest.TestCase):
    def engine(self, mode="FM"):
        engine = Engine(lambda: None, State(profile=AIOV2_PROFILE, mode=mode,
                                          band="fm", centre_mhz=98,
                                          connected=True), threading.Lock())
        engine.radio = Mock(bytes_in=0)
        engine.radio.read_stream.side_effect = lambda n, rate: Capture(
            n, fm.SAMPLE_RATE, engine.state.centre_mhz + fm.LO_OFFSET_MHZ,
            b"\x00\x00" * n)
        engine.radio.capture.side_effect = lambda n, rate: Capture(
            n, fm.SAMPLE_RATE, engine.state.centre_mhz, b"\x00\x00" * n)
        self.output = Mock()
        demodulator = Mock(snr_db=0.0, squelch_open=False, tone_audio=np.zeros(4800, dtype=np.float32))
        demodulator.process.return_value = np.zeros(4800, dtype=np.float32)
        for target, value in (("fm.AudioOutput", self.output),
                              ("fm.Demodulator", demodulator),
                              ("voice.Demodulator", demodulator),
                              ("rds.Decoder", Mock()),
                              ("fm.station_quality", (False, 0.0))):
            mocked = patch("hog.engine." + target, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.addCleanup(engine._stop_streams)
        return engine

    def serve_blocks(self, engine, count=2):
        errors = []

        def after_block():
            errors.append(engine.state.error)
            if len(errors) >= count:
                engine.post("quit")

        with patch.object(engine, "_bytes_rate", side_effect=after_block), \
                patch.object(engine, "_wait", return_value=True):
            self.assertFalse(engine._serve())
        return errors

    def test_capture_save_failure_survives_restarted_audio(self):
        for mode in ("FM", "AM", "NFM"):
            with self.subTest(mode=mode):
                engine = self.engine(mode)
                engine._fm_once()
                with patch.object(engine, "_save_capture", side_effect=OSError("disk full")):
                    engine._apply("capture", (16384,))
                error = "cannot save capture: disk full"
                self.assertEqual(engine.state.error, error)
                self.assertEqual(self.serve_blocks(engine), [error] * 2)
                self.assertTrue(engine.state.connected)
                self.assertEqual(self.output.write.call_count, 3)

    def test_deferred_capture_save_failure_survives_receiver_resync(self):
        for mode in ("FM", "AM", "NFM"):
            with self.subTest(mode=mode):
                engine = self.engine(mode)
                engine._fm_once()
                engine.radio.stop_stream.side_effect = [HogTimeout("stop reply"), None]
                engine._apply("capture", (16384,))
                self.assertTrue(engine._needs_sync)
                self.assertEqual(len(engine._capture_pending), 1)
                engine.radio.capture.assert_not_called()
                with patch.object(engine, "_save_capture", side_effect=OSError("disk full")):
                    self.assertEqual(self.serve_blocks(engine), ["cannot save capture: disk full"] * 2)
                engine.radio.capture.assert_called_once_with(16384, engine.state.rate)
                self.assertFalse(engine._needs_sync)
                self.assertTrue(engine.state.connected)

    def test_rejected_control_survives_pause_and_audio_resume(self):
        for mode in ("FM", "AM", "NFM"):
            with self.subTest(mode=mode):
                engine = self.engine(mode)
                engine._fm_once()
                engine._apply("paused", (True,))
                engine._apply("voice_squelch", (float("nan"),))
                error = "Squelch change must be finite"
                self.assertEqual(engine.state.error, error)
                engine._apply("paused", (False,))
                self.assertEqual(self.serve_blocks(engine), [error] * 2)
                self.assertEqual(self.output.write.call_count, 3)

    def test_fresh_audio_blocks_clear_receiver_failures(self):
        failures = (HogTimeout("audio read"), HogProtocolError("audio reply"),
                    HogError("RTL-SDR stream overflow; restart reception"), "short block")
        for mode in ("FM", "AM", "NFM"):
            for failure in failures:
                with self.subTest(mode=mode, failure=failure):
                    engine = self.engine(mode)
                    read = engine.radio.read_stream.side_effect
                    attempts = 0

                    def read_after_failure(*args):
                        nonlocal attempts
                        attempts += 1
                        if attempts == 1:
                            if isinstance(failure, Exception):
                                raise failure
                            return replace(read(*args), iq=b"\x00\x00")
                        return read(*args)

                    engine.radio.read_stream.side_effect = read_after_failure
                    self.assertEqual(self.serve_blocks(engine), [""] * 2)
                    self.assertEqual(attempts, 3)
                    self.assertEqual(self.output.write.call_count, 2)
                    self.assertTrue(engine.state.connected)


if __name__ == "__main__":
    unittest.main()
