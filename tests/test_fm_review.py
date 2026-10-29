# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise station seek and demodulation together with a synthetic RF source."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.engine import Engine, State
from hog.proto import Capture
from hog.radios import AIOV2_PROFILE


class FMReceiveIntegrationTests(unittest.TestCase):
    def test_seek_passes_adjacent_shoulders_then_plays_the_centered_station(self):
        state = State(profile=AIOV2_PROFILE, mode="FM", band="fm", centre_mhz=98.0,
                      connected=True)
        engine = Engine(lambda: None, state, threading.Lock())
        radio = Mock(bytes_in=0)
        radio.mhz = 98.0
        radio.set_freq.side_effect = lambda mhz: setattr(radio, "mhz", mhz)
        sample_clock = 0

        def read(n, rate):
            nonlocal sample_clock
            t = (sample_clock + np.arange(n)) / fm.SAMPLE_RATE
            sample_clock += n
            offset = (98.4 - radio.mhz) * 1e6
            phase = 2 * np.pi * offset * t + 50 * np.sin(2 * np.pi * 1000 * t)
            signal = 65 * np.exp(1j * phase)
            pairs = np.column_stack((signal.real, signal.imag))
            iq = pairs.round().clip(-128, 127).astype(np.int8).tobytes()
            return Capture(n, fm.SAMPLE_RATE, radio.mhz, iq)

        radio.read_stream.side_effect = read
        engine.radio = radio
        output = Mock()
        with patch("hog.engine.fm.AudioOutput", return_value=output):
            try:
                engine._apply("fm_seek", (1,))
                for _ in range(2):
                    engine._fm_once()
                    output.write.assert_not_called()
                    self.assertTrue(state.fm_seeking)
                self.assertEqual(state.centre_mhz, 98.4)
                engine._fm_once()
                output.write.assert_not_called()
                self.assertTrue(state.fm_seeking)
                engine._fm_once()
                self.assertFalse(state.fm_seeking)
                output.write.assert_called_once()
                audio, volume, muted = output.write.call_args.args
                self.assertEqual((len(audio), volume, muted), (4800, 0.5, False))
                settled = audio[1000:]
                spectrum = np.abs(np.fft.rfft(settled))
                tone = np.fft.rfftfreq(len(settled), 1 / fm.AUDIO_RATE)[spectrum.argmax()]
                self.assertAlmostEqual(tone, 1000, delta=15)
                self.assertEqual(state.live_measurement.key[2], "fm")
                radio.capture.assert_not_called()
                radio.spec.assert_not_called()
            finally:
                engine._stop_fm()
        output.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
