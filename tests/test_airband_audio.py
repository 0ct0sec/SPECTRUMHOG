# SPDX-License-Identifier: GPL-3.0-or-later
"""Parked scan timing measures reception, including after acquisition gaps."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.engine import Engine, State
from hog.proto import Capture
from hog.radios import AIOV2_PROFILE


class AirbandAudioTests(unittest.TestCase):
    def engine(self, delay=3.0):
        state = State(profile=AIOV2_PROFILE, mode="ADSB", connected=True,
                      centre_mhz=1090, aircraft_scan_delay_s=delay)
        engine = Engine(lambda: None, state, threading.Lock())
        engine.radio = Mock(bytes_in=0)
        tuned = [1090.0]
        engine.radio.set_freq.side_effect = lambda mhz: tuned.__setitem__(0, mhz)
        engine.radio.read_stream.side_effect = lambda n, rate: Capture(
            n, fm.SAMPLE_RATE, tuned[0], b"\x00\x00" * n)
        audio_patch = patch("hog.engine.fm.AudioOutput")
        self.output = audio_patch.start().return_value
        self.addCleanup(audio_patch.stop)
        demod_patch = patch("hog.engine.voice.Demodulator")
        self.demod = demod_patch.start().return_value
        self.demod.squelch_open, self.demod.snr_db = False, 0.0
        self.demod.process.return_value = np.zeros(4800, dtype=np.float32)
        self.addCleanup(demod_patch.stop)
        self.addCleanup(engine._stop_streams)
        engine._apply("aircraft_listen", (True,))
        engine._apply("aircraft_scan", (True,))
        engine._airband_hold = 10.0
        state.aircraft_scan_holding = True
        return engine

    def test_slow_initial_retune_still_gets_the_full_quiet_delay(self):
        e = self.engine(delay=5.0)
        with patch("hog.engine.time.monotonic", return_value=100.0):
            e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertIn("scan resumes in 5 s", e.state.fm_status)
        self.output.write.assert_called_once()
        with patch("hog.engine.time.monotonic", return_value=104.9):
            e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertIn("scan resumes in 1 s", e.state.fm_status)
        with patch("hog.engine.time.monotonic", return_value=105.0):
            e._comms_once()
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertEqual(self.output.write.call_count, 2)

    def test_pause_gain_and_stream_recovery_restart_the_quiet_delay(self):
        for gap in ("pause", "gain", "reconnect"):
            with self.subTest(gap=gap):
                e = self.engine(delay=3.0)
                with patch("hog.engine.time.monotonic", return_value=10.0):
                    e._comms_once()
                if gap == "pause":
                    e._apply("paused", (True,))
                    e._apply("paused", (False,))
                elif gap == "gain":
                    e._apply("gain", (4,))
                else:
                    # Radio recovery drops all stream/DSP state, preserving
                    # the operator's parked scan intent for the next read.
                    e._stop_streams()
                with patch("hog.engine.time.monotonic", return_value=100.0):
                    e._comms_once()
                self.assertTrue(e.state.aircraft_scan_holding)
                self.assertIn("scan resumes in 3 s", e.state.fm_status)
                with patch("hog.engine.time.monotonic", return_value=103.0):
                    e._comms_once()
                self.assertFalse(e.state.aircraft_scan_holding)

    def test_new_transmission_refreshes_the_selected_quiet_delay(self):
        e = self.engine(delay=1.0)
        with patch("hog.engine.time.monotonic", return_value=10.0):
            e._comms_once()
        self.demod.squelch_open = True
        with patch("hog.engine.time.monotonic", return_value=10.9):
            e._comms_once()
        self.demod.squelch_open = False
        with patch("hog.engine.time.monotonic", return_value=11.8):
            e._comms_once()
        self.assertTrue(e.state.aircraft_scan_holding)
        with patch("hog.engine.time.monotonic", return_value=12.0):
            e._comms_once()
        self.assertFalse(e.state.aircraft_scan_holding)


if __name__ == "__main__":
    unittest.main()
