# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft callouts use bounded, cancellable playback without a sound device."""
import threading
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

from hog import aircraft_audio, fm
from hog.proto import HogError


class AircraftAudioTests(unittest.TestCase):
    def player(self):
        player = aircraft_audio.Player(Mock())
        self.addCleanup(player.close)
        return player

    def test_bundled_clips_are_distinct_finite_48khz_audio(self):
        arrived = aircraft_audio._samples("arrived")
        left = aircraft_audio._samples("left")
        for samples in (arrived, left):
            self.assertGreater(len(samples), fm.AUDIO_RATE // 2)
            self.assertLess(len(samples), fm.AUDIO_RATE * 4)
            self.assertTrue(np.isfinite(samples).all())
            self.assertGreater(float(np.max(np.abs(samples))), 0.05)
            self.assertLessEqual(float(np.max(np.abs(samples))), 1.0)
        self.assertFalse(np.array_equal(arrived, left))

    def test_clips_are_decoded_once_and_shared_read_only(self):
        first = aircraft_audio._samples("left")
        self.assertIs(aircraft_audio._samples("left"), first)
        self.assertFalse(first.flags.writeable)

    def test_silent_and_empty_notifications_do_not_start_worker(self):
        player = self.player()
        with patch("hog.aircraft_audio.fm.AudioOutput") as output:
            player.notify(())
            player.notify(("arrived",), volume=0)
            player.notify(("arrived",), volume=float("nan"))
            self.assertIsNone(player._thread)
            output.assert_not_called()

    def test_empty_wav_is_rejected_before_audio_opens(self):
        player = self.player()
        with tempfile.TemporaryDirectory() as directory:
            with wave.open(str(Path(directory) / "arrived.wav"), "wb") as source:
                source.setnchannels(1)
                source.setsampwidth(2)
                source.setframerate(fm.AUDIO_RATE)
                source.writeframes(b"")
            with patch("hog.aircraft_audio._DIRECTORY", Path(directory)), \
                    patch("hog.aircraft_audio.fm.AudioOutput") as output:
                with self.assertRaisesRegex(ValueError, "empty"):
                    player._play("arrived", 0.5, 0)
                output.assert_not_called()

    def test_pcm_is_chunked_volume_applied_and_output_released(self):
        player = self.player()
        output = Mock()
        samples = np.arange(6001, dtype=np.float32) / 10000
        with patch("hog.aircraft_audio._samples", return_value=samples), \
                patch("hog.aircraft_audio.fm.AudioOutput", return_value=output), \
                patch.object(player, "_wait_until", return_value=True):
            player._play("arrived", 0.3, 0)
        output.start.assert_called_once()
        output.close.assert_called_once()
        writes = output.write.call_args_list
        self.assertEqual(len(writes), 3)
        self.assertTrue(all(len(call.args[0]) <= fm.AUDIO_RATE // 20 for call in writes))
        self.assertTrue(all(call.args[1] == 0.3 for call in writes))
        np.testing.assert_array_equal(np.concatenate([call.args[0] for call in writes]), samples)

    def test_cancel_during_write_stops_next_chunk_and_closes_output(self):
        player = self.player()
        output = Mock()
        output.write.side_effect = lambda *args: player.cancel()
        with patch("hog.aircraft_audio._samples", return_value=np.zeros(4800)), \
                patch("hog.aircraft_audio.fm.AudioOutput", return_value=output):
            player._play("arrived", 0.5, 0)
        output.write.assert_called_once()
        output.close.assert_called_once()

    def test_cancel_before_play_never_opens_audio(self):
        player = self.player()
        player.cancel()
        with patch("hog.aircraft_audio.fm.AudioOutput") as output:
            player._play("left", 0.5, 0)
        output.assert_not_called()

    def test_start_failure_closes_output(self):
        player = self.player()
        output = Mock()
        output.start.side_effect = HogError("no device")
        with patch("hog.aircraft_audio.fm.AudioOutput", return_value=output):
            with self.assertRaisesRegex(HogError, "no device"):
                player._play("arrived", 0.5, 0)
        output.close.assert_called_once()

    def test_pending_events_coalesce_cancel_and_close_without_replay(self):
        player = self.player()
        started, release = threading.Event(), threading.Event()
        played = []

        def play(event, volume, generation):
            played.append(event)
            started.set()
            release.wait(1)

        with patch.object(player, "_play", side_effect=play):
            try:
                player.notify(("arrived",))
                self.assertTrue(started.wait(1))
                for unused in range(100):
                    player.notify(("arrived", "left"))
                with player._condition:
                    self.assertEqual(set(player._pending), {"arrived", "left"})
                player.cancel()
                with player._condition:
                    self.assertFalse(player._pending)
                release.set()
                player.close()
            finally:
                release.set()
                player.close()
        self.assertEqual(played, ["arrived"])
        self.assertFalse(player._thread.is_alive())
        player.notify(("left",))
        self.assertFalse(player._pending)

    def test_worker_failure_is_logged_once_and_retry_accepts_new_cues(self):
        player = self.player()
        logged, recovered = threading.Event(), threading.Event()
        player._log.side_effect = lambda message: logged.set()

        def play(event, volume, generation):
            if event == "arrived":
                raise HogError("missing aplay")
            recovered.set()

        with patch.object(player, "_play", side_effect=play) as playback:
            player.notify(("arrived", "left"))
            self.assertTrue(logged.wait(1))
            player.notify(("left",))
            self.assertEqual(playback.call_count, 1)
            player._log.assert_called_once()
            self.assertIn("missing aplay", player._log.call_args.args[0])
            player.retry()
            player.notify(("left",))
            self.assertTrue(recovered.wait(1))
            player.close()
        self.assertEqual(playback.call_count, 2)
        self.assertFalse(player._thread.is_alive())

    def test_close_interrupts_real_pacing_and_releases_output(self):
        player = self.player()
        written = threading.Event()
        output = Mock()
        output.write.side_effect = lambda *args: written.set()
        with patch("hog.aircraft_audio._samples", return_value=np.zeros(fm.AUDIO_RATE * 3)), \
                patch("hog.aircraft_audio.fm.AudioOutput", return_value=output):
            player.notify(("arrived", "left"))
            self.assertTrue(written.wait(1))
            player.close()
        self.assertFalse(player._thread.is_alive())
        self.assertLess(output.write.call_count, 60)
        output.close.assert_called_once()

    def test_handoff_waits_until_output_close_finishes(self):
        player = self.player()
        written, closing, release, handed_off = (threading.Event() for unused in range(4))
        output = Mock()
        output.write.side_effect = lambda *args: written.set()

        def close():
            closing.set()
            release.wait(1)

        output.close.side_effect = close
        result = []

        def handoff():
            result.append(player.cancel(wait=True))
            handed_off.set()

        with patch("hog.aircraft_audio._samples", return_value=np.zeros(fm.AUDIO_RATE)), \
                patch("hog.aircraft_audio.fm.AudioOutput", return_value=output):
            player.notify(("arrived", "left"))
            self.assertTrue(written.wait(1))
            transition = threading.Thread(target=handoff)
            transition.start()
            try:
                self.assertTrue(closing.wait(1))
                self.assertFalse(handed_off.is_set())
                release.set()
                self.assertTrue(handed_off.wait(1))
                self.assertEqual(result, [True])
                self.assertFalse(player._active)
                self.assertFalse(player._pending)
            finally:
                release.set()
                transition.join(timeout=1)
                player.close()
        output.close.assert_called_once()

    def test_handoff_timeout_reports_output_still_busy(self):
        player = self.player()
        written, closing, release = (threading.Event() for unused in range(3))
        output = Mock()
        output.write.side_effect = lambda *args: written.set()

        def close():
            closing.set()
            release.wait(3)

        output.close.side_effect = close
        with patch("hog.aircraft_audio._samples", return_value=np.zeros(fm.AUDIO_RATE)), \
                patch("hog.aircraft_audio.fm.AudioOutput", return_value=output):
            try:
                player.notify(("arrived",))
                self.assertTrue(written.wait(1))
                self.assertFalse(player.cancel(wait=True))
                self.assertTrue(closing.is_set())
                self.assertTrue(player._active)
            finally:
                release.set()
                player.close()
        self.assertFalse(player._thread.is_alive())

    def test_cancelled_failure_does_not_latch_or_discard_new_event(self):
        player = self.player()
        started, release, recovered = (threading.Event() for unused in range(3))

        def play(event, volume, generation):
            if event == "arrived":
                started.set()
                release.wait(1)
                raise HogError("cancelled output")
            recovered.set()

        with patch.object(player, "_play", side_effect=play):
            try:
                player.notify(("arrived",))
                self.assertTrue(started.wait(1))
                player.cancel()
                player.notify(("left",))
                release.set()
                self.assertTrue(recovered.wait(1))
            finally:
                release.set()
                player.close()
        player._log.assert_not_called()
        self.assertFalse(player._failed)


if __name__ == "__main__":
    unittest.main()
