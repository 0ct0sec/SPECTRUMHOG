# SPDX-License-Identifier: GPL-3.0-or-later
"""Digital stream boundaries, decoder failure isolation and audio routing."""
from dataclasses import replace
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import tetra
from hog.engine import Engine, State
from hog.proto import Capture, HogCancelled, HogError, HogTimeout
from hog.radios import AIOV2_PROFILE


class TetraEngineTests(unittest.TestCase):
    def engine(self, **overrides):
        settings = dict(profile=AIOV2_PROFILE, mode="TETRA", band="fm",
                        centre_mhz=435.0, connected=True, rate=2)
        settings.update(overrides)
        e = Engine(lambda: None, State(**settings), threading.Lock())
        e.radio = Mock(bytes_in=0)
        e.radio.read_stream.side_effect = lambda *args: Capture(
            tetra.BLOCK_SAMPLES, tetra.SAMPLE_RATE,
            e.state.centre_mhz + tetra.LO_OFFSET_MHZ,
            b"\x00\x00" * tetra.BLOCK_SAMPLES)
        factory = patch("hog.engine.tetra.Decoder")
        self.decoder_class = factory.start()
        self.decoder = self.decoder_class.return_value
        self.decoder.snapshot.return_value = Mock(status="Waiting for TETRA downlink")
        self.decoder.read_audio.return_value = np.empty(0, dtype=np.float32)
        audio = patch("hog.engine.fm.AudioOutput")
        self.output_class = audio.start()
        self.output = self.output_class.return_value
        self.addCleanup(factory.stop)
        self.addCleanup(audio.stop)
        self.addCleanup(e._stop_streams)
        return e

    def test_single_contiguous_iq_source_and_saved_live_rate(self):
        e = self.engine()
        e._tetra_once()
        e._tetra_once()
        e.radio.set_freq.assert_called_once_with(435.0 + tetra.LO_OFFSET_MHZ)
        e.radio.read_stream.assert_called_with(tetra.BLOCK_SAMPLES, 0)
        e.radio.spec.assert_not_called()
        e.radio.stop_stream.assert_not_called()
        self.decoder.start.assert_called_once_with(435.0)
        self.assertEqual(self.decoder.feed.call_count, 2)
        self.assertEqual(e.state.rate, 2)
        self.output_class.assert_not_called()

    def test_clear_audio_uses_volume_and_mute_without_restarting_decoder(self):
        e = self.engine()
        samples = np.ones(2880, dtype=np.float32) * 0.1
        self.decoder.read_audio.return_value = samples
        e._tetra_once()
        self.output.start.assert_called_once()
        self.assertEqual(self.output.write.call_args.args[1:], (0.5, False))
        self.assertEqual(len(self.output.write.call_args.args[0]), tetra.BLOCK_SAMPLES // 50)
        e._apply("fm_volume", (0.1,))
        e._apply("fm_mute", ())
        e._tetra_once()
        self.assertEqual(self.output.write.call_args.args[1:], (0.6, True))
        self.decoder.start.assert_called_once()

    def test_short_call_drains_with_idle_silence_and_gap_discards_playback(self):
        e = self.engine()
        self.decoder.read_audio.return_value = np.ones(2880, dtype=np.float32) * .25
        e._tetra_once()
        self.decoder.read_audio.return_value = np.empty(0, dtype=np.float32)
        for _ in range(8):
            e._tetra_once()
        played = np.concatenate([call.args[0] for call in self.output.write.call_args_list])
        self.assertEqual(np.count_nonzero(played), 2880)
        self.assertEqual(len(played), 9 * tetra.BLOCK_SAMPLES // 50)
        self.assertIsNotNone(e._tetra_playback)
        e._apply("paused", (True,))
        self.assertIsNone(e._tetra_playback)

    def test_missing_decoder_does_not_disconnect_or_spin_and_key_retries(self):
        e = self.engine()
        self.decoder.start.side_effect = HogError("Missing hog-tetra-rx")
        e._tetra_once()
        e._tetra_once()
        self.assertTrue(e.state.connected)
        self.assertIn("Press T", e.state.tetra_status)
        self.decoder.start.assert_called_once()
        e.radio.read_stream.assert_not_called()
        self.decoder.start.side_effect = None
        e._apply("mode", ("TETRA",))
        e._tetra_once()
        self.assertEqual(self.decoder.start.call_count, 2)
        self.assertEqual(e.state.error, "")

    def test_every_gap_discards_decoder_state_and_queued_sound(self):
        for command, args in (("paused", (True,)), ("gain", (4,)),
                              ("capture", (16384,)), ("mode", ("LIVE",)),
                              ("centre", (435.00625,))):
            with self.subTest(command=command):
                e = self.engine()
                self.decoder.read_audio.return_value = np.zeros(2880, dtype=np.float32)
                e._tetra_once()
                with patch.object(e, "_capture") as capture:
                    e._apply(command, args)
                self.decoder.close.assert_called_once()
                self.output.close.assert_called_once()
                e.radio.stop_stream.assert_called_once()
                self.assertIsNone(e.state.tetra_snapshot)
                if command == "capture":
                    capture.assert_called_once_with(16384, 435.0, 0)

    def test_queued_retune_pause_or_exit_never_plays_the_old_channel(self):
        for command, args in (("paused", (True,)), ("mode", ("LIVE",)),
                              ("centre", (435.00625,))):
            with self.subTest(command=command):
                e = self.engine()
                read = e.radio.read_stream.side_effect

                def queue_change(*args_):
                    cap = read(*args_)
                    e.post(command, *args)
                    return cap

                e.radio.read_stream.side_effect = queue_change
                e._tetra_once()
                self.decoder.feed.assert_not_called()
                self.output.write.assert_not_called()

    def test_decoder_failure_remains_local_to_mode(self):
        for where in ("feed", "snapshot", "read_audio"):
            with self.subTest(where=where):
                e = self.engine()
                getattr(self.decoder, where).side_effect = HogError("Decoder stopped")
                e._tetra_once()
                e._tetra_once()
                self.assertTrue(e.state.connected)
                self.assertTrue(e.state.tetra_error)
                self.assertIsNone(e._tetra_decoder)
                e.radio.stop_stream.assert_called_once()
                self.decoder.start.assert_called_once()

    def test_audio_retry_preserves_lock_and_discards_failed_playback(self):
        e = self.engine()
        self.decoder.read_audio.return_value = np.ones(2880, dtype=np.float32)
        self.output.start.side_effect = HogError("ALSA unavailable")
        e._tetra_once()
        self.assertIn("ALSA unavailable", e.state.tetra_audio_error)
        self.output.close.assert_called_once()
        e._tetra_once()
        self.output.start.assert_called_once()
        self.assertIs(e.state.tetra_snapshot, self.decoder.snapshot.return_value)
        self.assertIsNone(e._tetra_playback)
        self.output.start.side_effect = None
        e._apply("mode", ("TETRA",))
        e._tetra_once()
        self.output.write.assert_called_once()
        self.assertEqual(e.state.tetra_audio_error, "")
        self.assertEqual(self.decoder.read_audio.call_count, 3)
        self.decoder.start.assert_called_once()
        e.radio.stop_stream.assert_not_called()

    def test_stream_stop_failure_requires_resync_without_losing_ui_intent(self):
        e = self.engine()
        e._tetra_once()
        e.radio.stop_stream.side_effect = HogTimeout("stop timed out")
        e._apply("mode", ("LIVE",))
        self.assertEqual(e.state.mode, "LIVE")
        self.assertTrue(e._needs_sync)
        self.assertIsNone(e._tetra_decoder)

    def test_controls_preserve_spacing_and_noops_do_not_break_the_stream(self):
        e = self.engine()
        e._tetra_once()
        for command, args in (("centre", (435.0,)), ("gain", (None,)),
                              ("bandwidth", (0,)), ("fm_seek", (1,)),
                              ("voice_squelch", (1,)),
                              ("rate", (0,)), ("continuous", (False,))):
            e._apply(command, args)
        self.decoder.close.assert_not_called()
        self.assertEqual((e.state.mode, e.state.rate), ("TETRA", 2))
        self.assertEqual(e.state.voice_squelch_db, 8)
        e._apply("control", ("RIGHT",))
        e._apply("control", ("RIGHT",))
        self.assertEqual(e.state.centre_mhz, 435.0125)
        e._apply("tune", (435.125,))
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("TETRA", 435.125))
        e._apply("tune", (28.9,))
        self.assertEqual(e.state.centre_mhz, 435.125)

    def test_invalid_stream_settings_do_not_reach_decoder(self):
        e = self.engine()
        valid = e.radio.read_stream(tetra.BLOCK_SAMPLES, 0)
        e.radio.read_stream.side_effect = None
        cases = (
            dict(mhz=435), dict(mhz=float("nan")), dict(mhz=float("inf")),
            dict(rate_hz=1024000), dict(n=0), dict(n=tetra.BLOCK_SAMPLES - 1),
            dict(iq=b"\0\0"), dict(iq=valid.iq[:-1]), dict(iq=valid.iq + b"\0\0"),
            dict(iq=bytearray(valid.iq)),
        )
        for changes in cases:
            with self.subTest(changes=list(changes)):
                self.decoder.feed.reset_mock()
                self.output.write.reset_mock()
                e.radio.read_stream.return_value = replace(valid, **changes)
                with self.assertRaisesRegex(HogError, "TETRA stream returned unexpected"):
                    e._tetra_once()
                self.decoder.feed.assert_not_called()
                self.output.write.assert_not_called()

    def test_incomplete_stream_discards_call_and_playback_before_restarting(self):
        e = self.engine()
        self.decoder.read_audio.return_value = np.ones(2880, dtype=np.float32) * .25
        e._tetra_once()
        previous_decoder, previous_output = self.decoder, self.output
        previous_playback = e._tetra_playback
        self.assertIsNotNone(previous_playback)
        self.assertIsNotNone(e.state.tetra_snapshot)
        previous_decoder.feed.reset_mock()
        previous_output.write.reset_mock()
        valid = e.radio.read_stream(tetra.BLOCK_SAMPLES, 0)
        e.radio.read_stream.side_effect = [replace(valid, iq=valid.iq[:-2]), HogCancelled()]
        e._wait = Mock(side_effect=lambda _: setattr(e, "stop_flag", True))

        self.assertFalse(e._serve())

        self.assertTrue(e.state.connected)
        self.assertIn("TETRA stream returned unexpected", e.state.error)
        previous_decoder.feed.assert_not_called()
        previous_output.write.assert_not_called()
        previous_decoder.close.assert_called_once()
        previous_output.close.assert_called_once()
        e.radio.stop_stream.assert_called_once()
        self.assertIsNone(e._tetra_decoder)
        self.assertIsNone(e._tetra_playback)
        self.assertIsNone(e.state.tetra_snapshot)

        fresh_decoder = Mock()
        fresh_decoder.snapshot.return_value = tetra.Snapshot()
        fresh_decoder.read_audio.return_value = np.empty(0, dtype=np.float32)
        self.decoder_class.return_value = fresh_decoder
        e.radio.read_stream.side_effect = None
        e.radio.read_stream.return_value = valid
        e.stop_flag = False
        e._tetra_once()
        fresh_decoder.start.assert_called_once_with(435.0)
        fresh_decoder.feed.assert_called_once_with(valid.iq)
        self.assertIsNot(e._tetra_playback, previous_playback)
        previous_output.write.assert_not_called()
        self.assertEqual(e.state.error, "")

    def test_restarted_decoder_preserves_command_errors_received_during_read(self):
        e = self.engine()
        e.state.error = "RTL-SDR stream overflow; restart reception"
        read = e.radio.read_stream.side_effect

        def invalid_tune(*args):
            cap = read(*args)
            e.post("centre", 20.0)
            return cap

        e.radio.read_stream.side_effect = invalid_tune
        e._tetra_once()
        self.decoder.feed.assert_called_once()
        self.assertIn("TETRA tunes", e.state.error)

    def test_c5_rejects_tetra_and_panorama_restores_cursor(self):
        c5 = Engine(lambda: None, State(), threading.Lock())
        c5._apply("mode", ("TETRA",))
        self.assertEqual(c5.state.mode, "PANO")
        self.assertIn("does not support", c5.state.error)
        e = self.engine()
        e.state.band_mhz["fm"] = 99.4
        e._apply("band", ("fm",))
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("PANO", 99.4))


if __name__ == "__main__":
    unittest.main()
