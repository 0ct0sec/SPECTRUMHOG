# SPDX-License-Identifier: GPL-3.0-or-later
"""WAV audio recording: file layout, silence skipping and failure reporting."""
import os
import struct
import tempfile
import time
import unittest
from unittest.mock import patch
import wave

import numpy as np

from hog import audiorec
from hog.proto import HogError


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def path(self, name="test.wav"):
        return os.path.join(self.directory.name, "nested", name)

    def test_file_name_and_duration_text(self):
        when = time.mktime((2026, 11, 4, 13, 34, 56, 0, 0, -1))
        self.assertEqual(audiorec.file_name(145.5, "NFM", when, "captures"),
                         os.path.join("captures", "hog_145.5MHz_NFM_20261104-133456.wav"))
        self.assertEqual(audiorec.file_name(121.508333, "airband", when, "x"),
                         os.path.join("x", "hog_121.508333MHz_airband_20261104-133456.wav"))
        self.assertEqual(audiorec.duration_text(5.9), "0:05")
        self.assertEqual(audiorec.duration_text(3725), "1:02:05")
        self.assertEqual(audiorec.duration_text(-3), "0:00")

    def test_writes_sixteen_bit_mono_wav_and_reports_duration(self):
        recorder = audiorec.Recorder(self.path())
        self.assertEqual(recorder.seconds, 0.0)
        recorder.write(np.empty(0, dtype=np.float32))
        self.assertFalse(os.path.exists(self.path()))
        samples = np.linspace(-1.5, 1.5, 4800).astype(np.float32)
        samples[10] = float("nan")
        recorder.write(samples)
        recorder.write(np.zeros(4800, dtype=np.float32))     # silence is kept without skipping
        self.assertAlmostEqual(recorder.seconds, 0.2)
        self.assertEqual(recorder.close(), self.path())
        self.assertIsNone(recorder.close())
        with wave.open(self.path(), "rb") as handle:
            self.assertEqual((handle.getnchannels(), handle.getsampwidth(), handle.getframerate()), (1, 2, 48_000))
            self.assertEqual(handle.getnframes(), 9600)
            data = np.frombuffer(handle.readframes(9600), dtype="<i2")
        self.assertEqual((data.min(), data.max()), (-32767, 32767))
        self.assertEqual(data[10], 0)
        self.assertTrue((data[4800:] == 0).all())

    def test_a_note_is_an_info_comment_and_the_samples_stay_readable(self):
        recorder = audiorec.Recorder(self.path())
        recorder.note = audiorec.position_text(None, clock="host local time, used in the filename")
        recorder.write(np.zeros(48, dtype=np.float32))
        self.assertEqual(recorder.close(), self.path())
        with open(self.path(), "rb") as handle:
            blob = handle.read()
        self.assertIn(b"ICMT", blob)
        self.assertIn(b"GPS fix: unavailable.", blob)
        self.assertIn(b"host local time", blob)
        with wave.open(self.path(), "rb") as handle:
            self.assertEqual(handle.getnframes(), 48)

    def test_note_size_limit_preserves_the_finished_audio(self):
        recorder = audiorec.Recorder(self.path())
        samples = np.full(4, 0.25, dtype=np.float32)
        recorder.write(samples)
        recorder._handle.flush()
        with open(self.path(), "rb") as handle:
            original = handle.read()
        recorder.note = "GPS fix: unavailable."
        full_size = len(original) - 8 + len(audiorec._info_comment(recorder.note))
        with patch("hog.audiorec._MAX_RIFF_SIZE", full_size - 1):
            with self.assertRaisesRegex(HogError, "capture note.*WAV size limit"):
                recorder.close()
        self.assertIsNone(recorder.close())
        with open(self.path(), "rb") as handle:
            self.assertEqual(handle.read(), original)
        with wave.open(self.path(), "rb") as handle:
            self.assertEqual(handle.getnframes(), 4)
            np.testing.assert_array_equal(
                np.frombuffer(handle.readframes(4), dtype="<i2"), [8191] * 4)
        # A chunk that fits exactly still updates the RIFF length correctly.
        with patch("hog.audiorec._MAX_RIFF_SIZE", full_size):
            audiorec.append_comment(self.path(), recorder.note)
        with open(self.path(), "rb") as handle:
            blob = handle.read()
        self.assertEqual(struct.unpack("<I", blob[4:8])[0], full_size)
        self.assertEqual(len(blob), full_size + 8)

    def test_voice_recorder_skips_closed_squelch_and_removes_an_empty_file(self):
        recorder = audiorec.Recorder(self.path(), skip_silence=True)
        recorder.write(np.zeros(4800, dtype=np.float32))
        self.assertEqual((recorder.frames, recorder.skipped), (0, 4800))
        self.assertFalse(os.path.exists(self.path()))
        self.assertIsNone(recorder.close())
        recorder = audiorec.Recorder(self.path(), skip_silence=True)
        recorder.write(np.zeros(4800, dtype=np.float32))
        voice = np.zeros(4800, dtype=np.float32)
        voice[-1] = 0.5
        recorder.write(voice)
        recorder.write(np.zeros(4800, dtype=np.float32))
        self.assertEqual((recorder.frames, recorder.skipped), (4800, 9600))
        self.assertEqual(recorder.close(), self.path())
        with wave.open(self.path(), "rb") as handle:
            self.assertEqual(handle.getnframes(), 4800)

    def test_a_name_already_taken_gets_a_suffix_instead_of_truncating_the_earlier_file(self):
        first = audiorec.Recorder(self.path())
        first.write(np.ones(480, dtype=np.float32))
        self.assertEqual(first.close(), self.path())
        second = audiorec.Recorder(self.path())
        second.write(np.ones(960, dtype=np.float32))
        self.assertEqual(second.path, self.path("test_1.wav"))
        self.assertEqual(second.close(), self.path("test_1.wav"))
        third = audiorec.Recorder(self.path())
        third.write(np.ones(10, dtype=np.float32))
        self.assertEqual(third.close(), self.path("test_2.wav"))
        for name, frames in (("test.wav", 480), ("test_1.wav", 960), ("test_2.wav", 10)):
            with wave.open(self.path(name), "rb") as handle:
                self.assertEqual(handle.getnframes(), frames)

    def test_unwritable_location_raises_a_hog_error_once(self):
        blocked = os.path.join(self.directory.name, "file")
        with open(blocked, "w") as handle:
            handle.write("not a directory")
        recorder = audiorec.Recorder(os.path.join(blocked, "x.wav"))
        with self.assertRaises(HogError) as caught:
            recorder.write(np.ones(10, dtype=np.float32))
        self.assertIn("cannot record audio", str(caught.exception))
        self.assertIsNone(recorder.close())

    def test_wav_size_limit_preserves_the_completed_file(self):
        # Exercise the RIFF boundary without writing a four-gigabyte fixture.
        with patch("hog.audiorec._MAX_FRAMES", 5):
            recorder = audiorec.Recorder(self.path())
            self.addCleanup(recorder.close)
            recorder.write(np.full(4, 0.25, dtype=np.float32))
            recorder.write(np.full(1, 0.5, dtype=np.float32))
            with self.assertRaisesRegex(HogError, "WAV size limit"):
                recorder.write(np.ones(1, dtype=np.float32))
            self.assertEqual(recorder.frames, 5)
            self.assertEqual(recorder.close(), self.path())
        with wave.open(self.path(), "rb") as handle:
            self.assertEqual(handle.getnframes(), 5)
            data = np.frombuffer(handle.readframes(6), dtype="<i2")
        np.testing.assert_array_equal(data, [8191, 8191, 8191, 8191, 16383])


if __name__ == "__main__":
    unittest.main()
