# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded voice history and replay handoff without a receiver or sound device."""
import threading
import unittest
from unittest.mock import Mock, patch
import weakref

import numpy as np

from hog import audio_buffer, fm
from hog.proto import HogError


class RollingBufferTests(unittest.TestCase):
    def test_five_minute_limit_evicts_exactly_the_oldest_received_samples(self):
        history = audio_buffer.RollingBuffer(rate_hz=10)
        history.append(np.full(2999, 0.25))
        history.append(np.array([0.5, -0.5, 0.75]))
        self.assertEqual((history.start, history.end, history.seconds), (2, 3002, 300))
        start, pcm = history.snapshot()
        self.assertEqual(start, 2)
        self.assertEqual(len(pcm), 3000)
        np.testing.assert_array_equal(pcm[-3:], [16383, -16383, 24575])
        self.assertTrue((pcm[:-3] == 8191).all())

    def test_partial_chunk_eviction_and_seek_preserve_chronological_order(self):
        history = audio_buffer.RollingBuffer(max_seconds=2, rate_hz=4)
        for samples in ([0.1, 0.2, 0.3], [0.4, 0.5], [0.6, 0.7, 0.8, 0.9]):
            history.append(samples)
        self.assertEqual((history.start, history.end), (1, 9))
        start, pcm = history.snapshot(4)
        self.assertEqual(start, 4)
        np.testing.assert_array_equal(pcm, (np.array([0.5, 0.6, 0.7, 0.8, 0.9],
                                                  dtype=np.float32) * 32767).astype("<i2"))
        self.assertEqual(history.snapshot(-100)[0], 1)
        self.assertEqual(history.snapshot(100)[0], 9)
        self.assertEqual(len(history.snapshot(100)[1]), 0)

    def test_oversized_append_keeps_only_the_new_tail_and_advances_absolute_positions(self):
        history = audio_buffer.RollingBuffer(max_seconds=1, rate_hz=5)
        history.append([0.1, 0.2, 0.3])
        history.append(np.arange(12, dtype=np.float32) / 12)
        self.assertEqual((history.start, history.end), (10, 15))
        np.testing.assert_array_equal(history.snapshot()[1],
                                      (np.arange(7, 12, dtype=np.float32) / 12 * 32767).astype("<i2"))
        history.append([0.0, 0.0])
        self.assertEqual((history.start, history.end), (12, 17))
        self.assertEqual(sum(len(chunk) for chunk in history._chunks), 5)

    def test_samples_are_sanitized_copied_and_snapshots_are_immutable(self):
        history = audio_buffer.RollingBuffer(max_seconds=1, rate_hz=10)
        source = np.array([float("nan"), float("inf"), float("-inf"), -4, 4, 0.5])
        history.append(source)
        source[:] = 0
        start, pcm = history.snapshot()
        np.testing.assert_array_equal(pcm, [0, 32767, -32767, -32767, 32767, 16383])
        self.assertEqual(start, 0)
        self.assertTrue(pcm.flags.c_contiguous)
        self.assertFalse(pcm.flags.writeable)
        with self.assertRaises(ValueError):
            pcm.flags.writeable = True
        history.append(np.zeros(10))
        np.testing.assert_array_equal(pcm, [0, 32767, -32767, -32767, 32767, 16383])

    def test_silence_is_retained_empty_input_is_ignored_and_clear_resets_positions(self):
        history = audio_buffer.RollingBuffer(max_seconds=1, rate_hz=10)
        history.append([])
        self.assertEqual((history.start, history.end, history.seconds), (0, 0, 0))
        history.append(np.zeros(10))
        self.assertEqual(history.seconds, 1)
        self.assertEqual(len(history.snapshot()[1]), 10)
        history.clear()
        self.assertEqual((history.start, history.end, history.seconds), (0, 0, 0))
        self.assertEqual(len(history.snapshot()[1]), 0)
        self.assertFalse(history._chunks)
        history.append([0.5])
        self.assertEqual((history.start, history.end), (0, 1))

    def test_invalid_limits_cannot_create_an_unbounded_buffer(self):
        for seconds in (0, -1, 301, float("inf"), float("nan")):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                audio_buffer.RollingBuffer(max_seconds=seconds)
        for rate in (0, -1, 1.5):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                audio_buffer.RollingBuffer(rate_hz=rate)


class ReplayPlayerTests(unittest.TestCase):
    def player(self):
        player = audio_buffer.ReplayPlayer(Mock())
        self.addCleanup(player.close)
        return player

    def test_pcm_is_converted_in_bounded_chunks_and_controls_update_between_writes(self):
        player = self.player()
        output = Mock()
        pcm = np.arange(6001, dtype=np.int16)
        player.set_volume(0.3, True)
        output.write.side_effect = lambda *unused: player.set_volume(0.7, False)
        with patch("hog.audio_buffer.fm.AudioOutput", return_value=output), \
                patch.object(player, "_wait_until", return_value=True):
            player._play(pcm, 123, 0)
        output.start.assert_called_once()
        output.close.assert_called_once()
        writes = output.write.call_args_list
        self.assertEqual([len(call.args[0]) for call in writes], [2400, 2400, 1201])
        self.assertEqual(writes[0].args[1:], (0.3, True))
        self.assertEqual(writes[-1].args[1:], (0.7, False))
        np.testing.assert_array_equal(np.concatenate([call.args[0] for call in writes]),
                                      pcm.astype(np.float32) / 32768)
        self.assertEqual(player.position, 123 + len(pcm))

    def test_play_owns_an_immutable_copy_and_marks_pending_playback_active(self):
        player = self.player()
        pcm = np.array([1, 2, 3], dtype=np.int16)
        with patch("hog.audio_buffer.threading.Thread"):
            self.assertTrue(player.play(pcm, 50))
            pcm[:] = 7
            self.assertTrue(player.active)
            self.assertEqual(player.position, 50)
            np.testing.assert_array_equal(player._pending[0], [1, 2, 3])
            self.assertFalse(player._pending[0].flags.writeable)
            self.assertTrue(player.cancel())
            self.assertFalse(player.active)
            self.assertIsNone(player.position)

    def test_empty_invalid_and_closed_requests_never_open_an_output(self):
        player = self.player()
        with patch("hog.audio_buffer.fm.AudioOutput") as output:
            self.assertFalse(player.play(np.array([], dtype=np.int16), 0))
            for pcm in (np.ones(10), np.ones((2, 2), dtype=np.int16)):
                with self.assertRaises(ValueError):
                    player.play(pcm, 0)
            with self.assertRaises(ValueError):
                player.play(np.zeros(1, dtype=np.int16), 0, float("nan"))
            self.assertIsNone(player._thread)
            player.close()
            self.assertFalse(player.play(np.ones(10, dtype=np.int16), 0))
            output.assert_not_called()

    def test_cancel_during_write_interrupts_pacing_and_releases_output(self):
        player = self.player()
        written = threading.Event()
        output = Mock()
        output.write.side_effect = lambda *unused: written.set()
        with patch("hog.audio_buffer.fm.AudioOutput", return_value=output):
            player.play(np.zeros(fm.AUDIO_RATE * 3, dtype=np.int16), 80)
            self.assertTrue(written.wait(1))
            self.assertTrue(player.cancel())
            self.assertFalse(player.active)
            self.assertIsNone(player.position)
            self.assertLess(output.write.call_count, 60)
            output.close.assert_called_once()
            player.close()
        self.assertFalse(player._thread.is_alive())

    def test_handoff_does_not_finish_until_output_close_returns(self):
        player = self.player()
        written, closing, release, handed_off = (threading.Event() for unused in range(4))
        output = Mock()
        output.write.side_effect = lambda *unused: written.set()

        def close():
            closing.set()
            release.wait(2)

        output.close.side_effect = close
        results = []

        def handoff():
            results.append(player.cancel())
            handed_off.set()

        with patch("hog.audio_buffer.fm.AudioOutput", return_value=output):
            player.play(np.zeros(fm.AUDIO_RATE, dtype=np.int16), 100)
            self.assertTrue(written.wait(1))
            transition = threading.Thread(target=handoff)
            transition.start()
            try:
                self.assertTrue(closing.wait(1))
                self.assertTrue(player.active)
                self.assertIsNotNone(player.position)
                self.assertFalse(handed_off.is_set())
                release.set()
                self.assertTrue(handed_off.wait(1))
                self.assertEqual(results, [True])
                self.assertFalse(player.active)
                self.assertIsNone(player.position)
            finally:
                release.set()
                transition.join(timeout=1)
                player.close()

    def test_handoff_timeout_preserves_busy_state(self):
        player = self.player()
        written, closing, release = (threading.Event() for unused in range(3))
        output = Mock()
        output.write.side_effect = lambda *unused: written.set()

        def close():
            closing.set()
            release.wait(3)

        output.close.side_effect = close
        with patch("hog.audio_buffer.fm.AudioOutput", return_value=output):
            try:
                player.play(np.zeros(fm.AUDIO_RATE, dtype=np.int16), 0)
                self.assertTrue(written.wait(1))
                self.assertFalse(player.cancel())
                self.assertTrue(closing.is_set())
                self.assertTrue(player.active)
            finally:
                release.set()
                player.close()
        self.assertFalse(player.active)

    def test_replacing_playback_never_opens_the_next_output_before_previous_close(self):
        player = self.player()
        written, closing, release, replacement = (threading.Event() for unused in range(4))
        first, second = Mock(), Mock()
        first.write.side_effect = lambda *unused: written.set()
        second.write.side_effect = lambda *unused: replacement.set()

        def close():
            closing.set()
            release.wait(2)

        first.close.side_effect = close
        with patch("hog.audio_buffer.fm.AudioOutput", side_effect=[first, second]) as factory:
            try:
                player.play(np.zeros(fm.AUDIO_RATE, dtype=np.int16), 0)
                self.assertTrue(written.wait(1))
                player.play(np.ones(fm.AUDIO_RATE, dtype=np.int16), 100)
                self.assertTrue(closing.wait(1))
                self.assertTrue(player.active)
                self.assertEqual(player.position, 100)
                self.assertEqual(factory.call_count, 1)
                release.set()
                self.assertTrue(replacement.wait(1))
                self.assertEqual(factory.call_count, 2)
                self.assertTrue(player.cancel())
                first.close.assert_called_once()
                second.close.assert_called_once()
            finally:
                release.set()
                player.close()

    def test_start_failure_is_logged_and_releases_output_before_retry(self):
        player = self.player()
        logged, written = threading.Event(), threading.Event()
        player._log.side_effect = lambda message: logged.set()
        failed, recovered = Mock(), Mock()
        failed.start.side_effect = HogError("no device")
        recovered.write.side_effect = lambda *unused: written.set()
        with patch("hog.audio_buffer.fm.AudioOutput", side_effect=[failed, recovered]):
            player.play(np.ones(4800, dtype=np.int16), 10)
            self.assertTrue(logged.wait(1))
            self.assertTrue(player.cancel())
            failed.close.assert_called_once()
            self.assertFalse(player.active)
            self.assertIsNone(player.position)
            self.assertIn("no device", player._log.call_args.args[0])
            player.play(np.ones(4800, dtype=np.int16), 50)
            self.assertTrue(written.wait(1))
            self.assertTrue(player.cancel())
            recovered.close.assert_called_once()

    def test_cancelled_failure_cannot_discard_a_replacement_or_log_stale_error(self):
        player = self.player()
        started, release, recovered = (threading.Event() for unused in range(3))

        def play(pcm, start_frame, generation):
            if start_frame == 0:
                started.set()
                release.wait(2)
                raise HogError("cancelled output")
            recovered.set()

        with patch.object(player, "_play", side_effect=play):
            try:
                player.play(np.ones(10, dtype=np.int16), 0)
                self.assertTrue(started.wait(1))
                player.play(np.ones(10, dtype=np.int16), 20)
                release.set()
                self.assertTrue(recovered.wait(1))
            finally:
                release.set()
                player.close()
        player._log.assert_not_called()

    def test_natural_completion_drains_then_clears_playback_state(self):
        player = self.player()
        closed = threading.Event()
        output = Mock()
        output.close.side_effect = lambda: closed.set()
        with patch("hog.audio_buffer.fm.AudioOutput", return_value=output):
            player.play(np.zeros(480, dtype=np.int16), 50)
            self.assertTrue(closed.wait(1))
            with player._condition:
                self.assertTrue(player._condition.wait_for(lambda: not player._active, timeout=1))
            self.assertFalse(player.active)
            self.assertIsNone(player.position)
            output.write.assert_called_once()
            player.close()

    def test_idle_worker_does_not_retain_finished_snapshot_storage(self):
        player = self.player()
        pcm = np.frombuffer(np.zeros(480, dtype=np.int16).tobytes(), dtype="<i2")
        reference = weakref.ref(pcm)
        closed = threading.Event()
        output = Mock()
        output.close.side_effect = lambda: closed.set()
        with patch("hog.audio_buffer.fm.AudioOutput", return_value=output):
            player.play(pcm, 0)
            del pcm
            self.assertTrue(closed.wait(1))
            with player._condition:
                self.assertTrue(player._condition.wait_for(lambda: not player._active, timeout=1))
            self.assertIsNone(reference())
            player.close()


if __name__ == "__main__":
    unittest.main()
