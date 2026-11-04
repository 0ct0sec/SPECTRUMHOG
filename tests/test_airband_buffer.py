# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft voice history keeps receiving while replay owns the sound device."""
import os
import tempfile
import threading
import unittest
import wave
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.engine import Engine, State
from hog.proto import Capture, DeviceInfo
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class ReplayStub:
    """A controllable replay clock; the real worker has its own unit tests."""

    def __init__(self):
        self.active = False
        self.position = None
        self.plays = []
        self.cancel_ok = True
        self.volume = (0.5, False)

    def play(self, pcm, start, volume, muted):
        self.plays.append((pcm, start, volume, muted))
        self.active, self.position = True, start
        self.volume = (volume, muted)
        return True

    def cancel(self, *, wait=True):
        if self.cancel_ok:
            self.finish()
        return self.cancel_ok

    def finish(self):
        self.active, self.position = False, None

    def set_volume(self, volume, muted):
        self.volume = (volume, muted)

    def close(self):
        self.finish()


class AirbandBufferTests(unittest.TestCase):
    def engine(self, *, real_replay=False):
        if not real_replay:
            replay_patch = patch("hog.engine.audio_buffer.ReplayPlayer", return_value=ReplayStub())
            replay_patch.start()
            self.addCleanup(replay_patch.stop)
        e = Engine(lambda: None, State(profile=AIOV2_PROFILE, mode="ADSB",
                                      connected=True, centre_mhz=1090), threading.Lock())
        e.radio = Mock(bytes_in=0)
        tuned = [1090.0]
        e.radio.set_freq.side_effect = lambda mhz: tuned.__setitem__(0, mhz)
        e.radio.read_stream.side_effect = lambda n, rate: Capture(
            n, fm.SAMPLE_RATE, tuned[0], b"\x00\x00" * n)
        self.outputs = []

        def output():
            value = Mock()
            self.outputs.append(value)
            return value

        output_patch = patch("hog.engine.fm.AudioOutput", side_effect=output)
        output_patch.start()
        self.addCleanup(output_patch.stop)
        self.demod = Mock(snr_db=12.0, squelch_open=True, squelch_closed_samples=0)
        self.demod.process.return_value = np.full(4800, 0.25, dtype=np.float32)
        demod_patch = patch("hog.engine.voice.Demodulator", return_value=self.demod)
        demod_patch.start()
        self.addCleanup(demod_patch.stop)
        denoise_patch = patch.object(e, "_rf_audio", side_effect=lambda audio: audio)
        self.denoise = denoise_patch.start()
        self.addCleanup(denoise_patch.stop)
        self.addCleanup(e._stop_streams)
        self.addCleanup(e._airband_replay.close)
        e._apply("aircraft_listen", (True,))
        return e

    def test_buffer_defaults_on_and_keeps_denoised_audio_and_silence_before_mute(self):
        e = self.engine()
        self.assertTrue(e.state.aircraft_buffer)
        e._apply("fm_mute", (True,))
        e._apply("fm_volume", (-1,))
        audio = np.concatenate((np.full(2400, 0.5, dtype=np.float32),
                                np.zeros(2400, dtype=np.float32)))
        self.denoise.side_effect = None
        self.denoise.return_value = audio
        with patch("hog.engine.audiorec.Recorder") as recorder:
            e._comms_once()
            recorder.assert_not_called()
        _, pcm = e._airband_buffer.snapshot()
        np.testing.assert_array_equal(pcm, (audio * 32767).astype("<i2"))
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.1)
        self.assertIsNone(e.state.aircraft_replay_seconds)
        self.assertIs(self.outputs[0].write.call_args.args[0], audio)
        self.assertEqual(self.outputs[0].write.call_args.args[1:], (0.0, True))

    def test_buffer_toggle_does_not_change_wav_recording_and_recording_skips_silence(self):
        e = self.engine()
        e._apply("audio_record", (True,))
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "voice.wav")
            with patch("hog.engine.audiorec.file_name", return_value=path):
                e._comms_once()
                e._apply("aircraft_buffer", (False,))
                self.assertEqual(e.state.aircraft_buffer_seconds, 0)
                self.assertTrue(e.state.audio_record)
                self.demod.process.return_value = np.zeros(4800, dtype=np.float32)
                e._comms_once()
                self.assertEqual(e.state.audio_record_seconds, 0.1)
                self.assertEqual(e.state.aircraft_buffer_seconds, 0)
                e._apply("aircraft_buffer", (True,))
                e._comms_once()
                self.assertEqual(e.state.aircraft_buffer_seconds, 0.1)
                self.assertEqual(e.state.audio_record_seconds, 0.1)
                e._apply("audio_record", (False,))
            with wave.open(path, "rb") as source:
                self.assertEqual(source.getnframes(), 4800)
        self.assertTrue(e.state.aircraft_buffer)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.1)

    def test_replay_handoff_preserves_dsp_recorder_and_live_capture(self):
        e = self.engine()
        e._apply("audio_record", (True,))
        with patch("hog.engine.audiorec.Recorder") as recorder_class:
            recorder = recorder_class.return_value
            recorder.path, recorder.seconds = "buffer-test.wav", 0.1
            e._comms_once()
            demod, key = e._fm_demod, e._fm_key
            e._apply("aircraft_replay", ("[",))
            self.outputs[0].close.assert_called_once()
            recorder.close.assert_not_called()
            e.radio.stop_stream.assert_not_called()
            self.assertIs(e._fm_demod, demod)
            self.assertEqual(e._fm_key, key)
            self.assertEqual(e._airband_replay.plays[-1][1], 0)
            self.assertEqual(e.state.aircraft_replay_seconds, 0.1)
            self.demod.process.return_value = np.full(4800, -0.5, dtype=np.float32)
            e._comms_once()
            self.assertEqual(e.radio.read_stream.call_count, 2)
            self.assertEqual(recorder.write.call_count, 2)
            self.assertEqual(len(self.outputs), 1)
            self.outputs[0].write.assert_called_once()
            self.assertEqual(e.state.aircraft_buffer_seconds, 0.2)
            _, pcm = e._airband_buffer.snapshot()
            self.assertTrue(np.all(pcm[-4800:] == -16383))
            # The snapshot remains the old audio while capture gets new PCM.
            self.assertTrue(np.all(e._airband_replay.plays[-1][0] == 8191))
            e._apply("aircraft_replay", ("\\",))
            e._comms_once()
            self.assertEqual(len(self.outputs), 2)
            self.outputs[1].write.assert_called_once()
            recorder.close.assert_not_called()
            self.assertIs(e._fm_demod, demod)
            self.assertIsNone(e.state.aircraft_replay_seconds)

    def test_finished_replay_returns_to_live_without_another_command(self):
        e = self.engine()
        e._comms_once()
        e._apply("aircraft_replay", ("{",))
        e._airband_replay.finish()
        e._comms_once()
        self.assertEqual(len(self.outputs), 2)
        self.outputs[1].write.assert_called_once()
        self.assertIsNone(e.state.aircraft_replay_seconds)

    def test_empty_and_disabled_buffer_do_not_interrupt_live_playback(self):
        e = self.engine()
        e._apply("aircraft_replay", ("[",))
        self.assertEqual(e._airband_replay.plays, [])
        e._comms_once()
        e._apply("aircraft_buffer", (False,))
        e._apply("aircraft_replay", ("{",))
        self.assertEqual(e._airband_replay.plays, [])
        self.outputs[0].close.assert_not_called()
        self.assertFalse(e.state.error)

    def test_seek_uses_playback_position_clamps_oldest_and_returns_live(self):
        e = self.engine()
        e._airband_buffer.append(np.zeros(fm.AUDIO_RATE * 25, dtype=np.float32))
        e._apply("aircraft_replay", ("[",))
        self.assertEqual(e._airband_replay.position, fm.AUDIO_RATE * 15)
        e._airband_replay.position += fm.AUDIO_RATE * 2
        e._apply("aircraft_replay", ("[",))
        self.assertEqual(e._airband_replay.position, fm.AUDIO_RATE * 7)
        e._apply("aircraft_replay", ("[",))
        self.assertEqual(e._airband_replay.position, 0)
        e._apply("aircraft_replay", ("]",))
        self.assertEqual(e._airband_replay.position, fm.AUDIO_RATE * 10)
        e._apply("aircraft_replay", ("]",))
        self.assertEqual(e._airband_replay.position, fm.AUDIO_RATE * 20)
        e._apply("aircraft_replay", ("]",))
        self.assertFalse(e._airband_replay.active)
        e._apply("aircraft_replay", ("{",))
        self.assertEqual(e._airband_replay.position, 0)
        e._apply("aircraft_replay", ("}",))
        self.assertIsNone(e.state.aircraft_replay_seconds)

    def test_retunes_scans_and_pause_preserve_history_until_leaving_aircraft(self):
        e = self.engine()
        e._comms_once()
        e._apply("aircraft_replay", ("{",))
        e._apply("aircraft_comms", (123.45,))
        e._comms_once()
        self.assertTrue(e._airband_replay.active)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.2)
        e._apply("aircraft_scan", (True,))
        self.assertTrue(e._airband_replay.active)
        with patch.object(e, "_airband_scan_window") as scan:
            e._comms_once()
            scan.assert_called_once()
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.2)
        e._apply("paused", (True,))
        self.assertFalse(e._airband_replay.active)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.2)
        # Explicit replay is still usable while reception is paused.
        e._apply("aircraft_replay", ("{",))
        self.assertTrue(e._airband_replay.active)
        e._apply("paused", (False,))
        self.assertFalse(e._airband_replay.active)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.2)
        e._apply("aircraft_replay", ("{",))
        e._apply("aircraft_listen", (False,))
        self.assertFalse(e._airband_replay.active)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.2)
        e._apply("aircraft_listen", (True,))
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.2)
        e._apply("aircraft_replay", ("{",))
        e._apply("mode", ("LIVE",))
        self.assertFalse(e._airband_replay.active)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0)
        self.assertFalse(e.state.aircraft_listen)
        self.assertEqual(e.state.mode, "LIVE")

    def test_scan_reply_timeout_keeps_the_last_received_quiet_block(self):
        e = self.engine()
        e._comms_once()
        e._apply("aircraft_scan", (True,))
        e.state.aircraft_scan_holding = True
        self.demod.squelch_open = False
        self.demod.squelch_closed_samples = round(e.state.aircraft_scan_delay_s * fm.AUDIO_RATE)
        self.demod.process.return_value = np.zeros(4800, dtype=np.float32)
        e._comms_once()
        self.assertFalse(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.2)
        self.assertTrue(np.all(e._airband_buffer.snapshot()[1][-4800:] == 0))

    def test_queued_pause_discards_inflight_audio_before_buffering(self):
        e = self.engine()
        e._comms_once()
        read = e.radio.read_stream.side_effect

        def pause_during_read(*args):
            capture = read(*args)
            e.post("paused", True)
            return capture

        e.radio.read_stream.side_effect = pause_during_read
        e._comms_once()
        self.assertTrue(e.state.paused)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.1)
        self.outputs[0].write.assert_called_once()

    def test_engine_shutdown_closes_replay_and_releases_buffer(self):
        e = self.engine()
        e._comms_once()
        e._apply("aircraft_replay", ("{",))
        with patch.object(e, "_connect"), patch.object(e, "_serve", return_value=False), \
                patch.object(e._airband_replay, "close", wraps=e._airband_replay.close) as close:
            e.run()
            close.assert_called_once()
        self.assertFalse(e._airband_replay.active)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0)
        self.assertIsNone(e.state.aircraft_replay_seconds)
        self.assertFalse(e.state.connected)
        e.radio.close.assert_called_once()

    def test_replacement_without_aircraft_support_releases_replay_and_history(self):
        e = self.engine()
        e._comms_once()
        e._apply("aircraft_replay", ("{",))
        old = e.radio
        replacement = Mock(profile=C5_PROFILE, bytes_in=0)
        replacement.open.return_value = DeviceInfo()
        replacement.temperature.return_value = 42
        restored = []
        replacement.gain_hardware.side_effect = lambda: restored.append(e._airband_replay.active)
        e.radio_factory = lambda: replacement
        e._connect()
        old.close.assert_called_once()
        self.assertEqual(e.state.profile, C5_PROFILE)
        self.assertEqual(e.state.mode, "PANO")
        self.assertFalse(e.state.aircraft_listen)
        self.assertFalse(e._airband_replay.active)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0)
        self.assertEqual(len(e._airband_buffer.snapshot()[1]), 0)
        self.assertIsNone(e.state.aircraft_replay_seconds)
        self.assertEqual(restored, [False])

    def test_reconnecting_aircraft_receiver_preserves_replay_and_history(self):
        e = self.engine()
        e._comms_once()
        e._apply("aircraft_replay", ("{",))
        before = e._airband_buffer.snapshot()[1].copy()
        replacement = Mock(profile=AIOV2_PROFILE, bytes_in=0)
        replacement.open.return_value = DeviceInfo()
        replacement.temperature.return_value = 42
        e.radio_factory = lambda: replacement
        e._connect()
        self.assertEqual(e.state.profile, AIOV2_PROFILE)
        self.assertEqual(e.state.mode, "ADSB")
        self.assertTrue(e.state.aircraft_listen)
        self.assertTrue(e._airband_replay.active)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.1)
        self.assertEqual(e.state.aircraft_replay_seconds, 0.1)
        np.testing.assert_array_equal(e._airband_buffer.snapshot()[1], before)

    def test_buffer_disable_cancels_replay_and_reenable_starts_empty(self):
        e = self.engine()
        e._comms_once()
        e._apply("aircraft_replay", ("{",))
        e._apply("aircraft_buffer", (False,))
        self.assertFalse(e._airband_replay.active)
        self.assertIsNone(e.state.aircraft_replay_seconds)
        self.assertEqual(e.state.aircraft_buffer_seconds, 0)
        e._apply("aircraft_buffer", (True,))
        self.assertEqual(e.state.aircraft_buffer_seconds, 0)
        e._comms_once()
        self.assertEqual(e.state.aircraft_buffer_seconds, 0.1)

    def test_volume_and_mute_apply_during_replay_without_touching_history(self):
        e = self.engine()
        e._comms_once()
        before = e._airband_buffer.snapshot()[1].copy()
        e._apply("aircraft_replay", ("{",))
        e._apply("fm_volume", (0.2,))
        e._apply("fm_mute", (True,))
        self.assertEqual(e._airband_replay.volume, (0.7, True))
        np.testing.assert_array_equal(e._airband_buffer.snapshot()[1], before)

    def test_failed_output_release_preserves_mode_listening_and_buffer(self):
        e = self.engine()
        e._comms_once()
        e._apply("aircraft_replay", ("{",))
        e._airband_replay.cancel_ok = False
        for command, args in (("aircraft_listen", (False,)), ("mode", ("FM",)),
                              ("aircraft_buffer", (False,)), ("paused", (True,))):
            with self.subTest(command=command):
                e._apply(command, args)
                self.assertEqual(e.state.mode, "ADSB")
                self.assertTrue(e.state.aircraft_listen)
                self.assertTrue(e.state.aircraft_buffer)
                self.assertFalse(e.state.paused)
                self.assertEqual(e.state.aircraft_buffer_seconds, 0.1)
                self.assertIn("releasing audio", e.state.error)

    def test_real_worker_handoff_never_overlaps_live_and_replay_outputs(self):
        e = self.engine(real_replay=True)
        e._comms_once()
        live = self.outputs[0]
        started, release = threading.Event(), threading.Event()
        replay_output = Mock()
        active = {"live"}
        overlaps = []

        def replay_start():
            if active:
                overlaps.append(tuple(active))
            active.add("replay")

        def replay_write(*args):
            started.set()
            release.wait(2)

        live.close.side_effect = lambda: active.discard("live")
        replay_output.start.side_effect = replay_start
        replay_output.write.side_effect = replay_write
        replay_output.close.side_effect = lambda: active.discard("replay")
        with patch("hog.engine.fm.AudioOutput", return_value=replay_output):
            try:
                e._apply("aircraft_replay", ("{",))
                self.assertTrue(started.wait(1))
                e._comms_once()
                live.write.assert_called_once()
                self.assertEqual(active, {"replay"})
                self.assertEqual(e.state.aircraft_buffer_seconds, 0.2)
                release.set()
                e._apply("aircraft_replay", ("\\",))
                self.assertFalse(e._airband_replay.active)
                replay_output.close.assert_called_once()
                self.assertFalse(active)
            finally:
                release.set()
                e._airband_replay.close()
        e._comms_once()
        self.assertEqual(len(self.outputs), 2)
        self.outputs[1].write.assert_called_once()
        self.assertEqual(overlaps, [])
        self.assertFalse(e.state.error)


if __name__ == "__main__":
    unittest.main()
