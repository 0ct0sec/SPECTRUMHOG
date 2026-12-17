# SPDX-License-Identifier: GPL-3.0-or-later
"""FM station seek and audio lifecycle without USB or a sound device."""
import contextlib
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

from hog import fm, gps
from hog.engine import Engine, State
from hog.proto import Capture, HogError, HogTimeout
from hog.radios import AIOV2_PROFILE


class FMEngineTests(unittest.TestCase):
    def engine(self, **overrides):
        settings = dict(profile=AIOV2_PROFILE, mode="FM", band="fm", centre_mhz=98.0, connected=True)
        settings.update(overrides)
        engine = Engine(lambda: None, State(**settings), threading.Lock())
        radio = Mock(bytes_in=0)
        raw = np.random.default_rng(4).integers(-40, 40, fm.BLOCK_SAMPLES * 2, dtype=np.int8).tobytes()
        radio.read_stream.side_effect = lambda *args: Capture(
            fm.BLOCK_SAMPLES, fm.SAMPLE_RATE, engine.state.centre_mhz + fm.LO_OFFSET_MHZ, raw)
        engine.radio = radio
        self.output = Mock()
        output_class = patch("hog.engine.fm.AudioOutput", return_value=self.output)
        output_class.start()
        self.addCleanup(output_class.stop)
        demod_class = patch("hog.engine.fm.Demodulator")
        self.demod = demod_class.start().return_value
        self.demod.process.return_value = np.zeros(4800, dtype=np.float32)
        self.demod.multiplex = np.zeros(fm.BLOCK_SAMPLES // 10, dtype=np.float32)
        self.addCleanup(demod_class.stop)
        quality = patch("hog.engine.fm.station_quality", return_value=(False, 0.0))
        self.quality = quality.start()
        self.addCleanup(quality.stop)
        self.addCleanup(engine._stop_fm)
        return engine

    def test_rds_decodes_each_broadcast_block_and_resets_with_the_stream(self):
        e = self.engine()
        self.assertIsNone(e.state.fm_rds)
        e._fm_once()
        self.assertIsNotNone(e.state.fm_rds)
        self.assertFalse(e.state.fm_rds.synced)
        decoder = e._fm_rds
        e._fm_once()
        self.assertIs(e._fm_rds, decoder)
        e._apply("centre", (100.1,))
        self.assertIsNone(e._fm_rds)
        self.assertIsNone(e.state.fm_rds)
        e._fm_once()
        self.assertIsNot(e._fm_rds, decoder)
        self.assertIsNotNone(e.state.fm_rds)
        with patch("hog.engine.rds.Decoder") as decoder_class:
            e._apply("mode", ("NFM",))
            self.assertIsNone(e.state.fm_rds)
            with patch("hog.engine.voice.Demodulator") as voice_class:
                voice_class.return_value.process.return_value = np.zeros(4800, dtype=np.float32)
                voice_class.return_value.snr_db = 0.0
                voice_class.return_value.squelch_open = False
                e._fm_once()
            decoder_class.assert_not_called()
        self.assertIsNone(e.state.fm_rds)

    def test_audio_recording_follows_the_stream_and_reports_storage_failures(self):
        e = self.engine()
        e._apply("audio_record", ())
        self.assertTrue(e.state.audio_record)
        with patch("hog.engine.audiorec.Recorder") as recorder_class:
            recorder = recorder_class.return_value
            recorder.seconds = 0.1
            recorder.path = "captures/hog_98MHz_FM_x.wav"
            recorder.close.return_value = recorder.path
            e._fm_once()
            path = recorder_class.call_args.args[0]
            self.assertRegex(path, r"^captures/hog_98MHz_FM_\d{8}-\d{6}\.wav$")
            self.assertEqual(recorder_class.call_args.kwargs, {"skip_silence": False})
            recorder.write.assert_called_once_with(self.demod.process.return_value)
            self.assertEqual((e.state.audio_record_path, e.state.audio_record_seconds), (recorder.path, 0.1))
            # Recording takes the audio before volume and mute.
            e._apply("fm_mute", (True,))
            e._fm_once()
            self.assertEqual(recorder.write.call_count, 2)
            self.assertEqual(self.output.write.call_args.args[2], True)
            # A retune finishes the file and the next block opens another.
            e._apply("centre", (100.1,))
            recorder.close.assert_called_once()
            self.assertEqual(e.state.last_capture, recorder.path)
            self.assertEqual((e.state.audio_record_path, e.state.audio_record_seconds), ("", 0.0))
            self.assertTrue(e.state.audio_record)
            e._fm_once()
            self.assertEqual(recorder_class.call_count, 2)
            self.assertRegex(recorder_class.call_args.args[0], r"^captures/hog_100\.1MHz_FM_")
            # Stopping closes the file; an empty file reports no capture.
            recorder.close.reset_mock()
            recorder.close.return_value = None
            e.state.last_capture = ""
            e._apply("audio_record", ())
            self.assertFalse(e.state.audio_record)
            recorder.close.assert_called_once()
            self.assertEqual(e.state.last_capture, "")
            e._fm_once()
            self.assertEqual(recorder_class.call_count, 2)
            # Storage trouble ends the recording but not the audio; the file
            # written so far is finished and reported.
            e._apply("audio_record", (True,))
            recorder.write.side_effect = HogError("cannot record audio: disk full")
            recorder.close.reset_mock()
            recorder.close.return_value = "captures/partial.wav"
            e._fm_once()
            self.assertFalse(e.state.audio_record)
            self.assertEqual(e.state.error, "cannot record audio: disk full")
            self.assertEqual(self.output.write.call_count, 5)
            recorder.close.assert_called_once()
            self.assertIsNone(e._recorder)
            self.assertEqual(e.state.last_capture, "captures/partial.wav")
            self.assertEqual((e.state.audio_record_path, e.state.audio_record_seconds), ("", 0.0))
            self.assertIn("cannot record audio", "\n".join(e.state.log))
            self.assertFalse(e._stop_fm())
        c5 = Engine(lambda: None, State(), threading.Lock())
        c5._apply("audio_record", ())
        self.assertFalse(c5.state.audio_record)
        self.assertIn("AIO v2", c5.state.error)

    def test_entry_from_another_band_and_tune_validation(self):
        e = self.engine(mode="LIVE", band="air", centre_mhz=125.5)
        e._apply("mode", ("FM",))
        self.assertEqual(e.state.centre_mhz, 98)
        e._apply("tune", (101.7,))
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("FM", 101.7))
        e._apply("tune", (125.5,))
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("FM", 101.7))
        self.assertIn("87.5 to 108", e.state.error)

    def test_wav_note_uses_the_fix_at_close_and_gps_failure_preserves_audio(self):
        fix = gps.Fix(52.2296756, 21.0122287, 3, 100.0)
        for label, position, failure in (("fresh", fix, None), ("missing", None, None),
                                         ("failed", None, RuntimeError("gpsd disconnected"))):
            with self.subTest(position=label):
                e = self.engine(audio_record=True)
                e.gps_status = Mock(return_value=None)
                with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
                    e._fm_once()
                    e.gps_status.assert_not_called()
                    e.gps_status.return_value = position
                    e.gps_status.side_effect = failure
                    e._apply("audio_record", (False,))
                    path = Path(e.state.last_capture)
                    blob = path.read_bytes()
                    with wave.open(str(path), "rb") as recorded:
                        self.assertEqual(recorded.getnframes(), 4800)
                        self.assertEqual(recorded.readframes(4800), bytes(4800 * 2))
                    e._fm_once()
                e.gps_status.assert_called_once_with()
                self.assertIn(b"ICMT", blob)
                self.assertIn(b"Timestamp clock: host local time, used in the filename.", blob)
                if position is not None:
                    self.assertIn(b"latitude 52.229676, longitude 21.012229 (3D)", blob)
                else:
                    self.assertIn(b"GPS fix: unavailable.", blob)
                self.assertEqual(e.state.error, "")
                self.assertEqual(self.output.write.call_count, 2)
                self.assertIsNone(e._recorder)
                if failure is not None:
                    self.assertIn("GPS fix unavailable for this capture: gpsd disconnected",
                                  "\n".join(e.state.log))

    def test_c5_rejects_audio_and_seek_without_radio_commands(self):
        e = Engine(lambda: None, State(), threading.Lock())
        e._apply("mode", ("FM",))
        self.assertEqual(e.state.mode, "PANO")
        e._apply("fm_seek", (1,))
        self.assertEqual(e.state.mode, "PANO")
        self.assertIn("AIO", e.state.error)

    def test_contiguous_blocks_feed_audio_and_spectrum_without_snapshots(self):
        e = self.engine(rate=2)
        e._fm_once()
        e._fm_once()
        e.radio.set_freq.assert_called_once_with(97.75)
        e.radio.sync.assert_called_once()
        e.radio.spec.assert_not_called()
        e.radio.capture.assert_not_called()
        self.assertEqual(e.radio.read_stream.call_args.args, (fm.BLOCK_SAMPLES, 0))
        self.assertEqual(self.output.write.call_count, 2)
        e.radio.stop_stream.assert_not_called()
        self.assertEqual(e.state.live_rows, 2)
        self.assertEqual(e.state.live_measurement.key[2], "fm")
        self.assertAlmostEqual(e.state.live_f0, 97.75 - 1.2 - 2.4 / 2048)

    def test_seek_requires_two_fresh_matching_blocks_without_playing_probes(self):
        e = self.engine()
        e._apply("fm_seek", (1,))
        self.assertEqual(e.state.centre_mhz, 98.2)
        self.quality.return_value = (True, 25)
        e._fm_once()
        self.assertTrue(e.state.fm_seeking)
        self.output.start.assert_not_called()
        e._fm_once()
        self.assertFalse(e.state.fm_seeking)
        self.assertEqual(e.state.centre_mhz, 98.2)
        self.assertIn("Station found", e.state.fm_status)
        self.output.write.assert_called_once()

    def test_seek_wraps_once_and_restores_off_grid_cursor_when_empty(self):
        for direction in (-1, 1):
            with self.subTest(direction=direction):
                e = self.engine(centre_mhz=107.975)
                e._apply("fm_seek", (direction,))
                visited = []
                while e.state.fm_seeking:
                    visited.append(e.state.centre_mhz)
                    # Spectrum detection is tested independently; advance the
                    # same no-hit branch without processing 20 s of fake I/Q.
                    with e.lock:
                        e._fm_next_candidate()
                self.assertEqual(len(visited), len(set(visited)))
                self.assertEqual(len(visited), e.state.fm_scan_total)
                self.assertTrue(all(87.5 <= f <= 108 and abs(f - 107.975) >= .15 for f in visited))
                self.assertIn(87.8, visited)
                self.assertEqual(visited[0], 107.8 if direction < 0 else 87.5)
                self.assertEqual(e.state.centre_mhz, 107.975)
                self.assertIn("No station found", e.state.fm_status)
                e._fm_once()
                self.assertIn("No station found", e.state.fm_status)

    def test_manual_tune_cancels_seek_and_erases_candidate_evidence(self):
        e = self.engine()
        e._apply("fm_seek", (1,))
        self.quality.return_value = (True, 25)
        e._fm_once()
        e._apply("centre", (100.1,))
        self.assertFalse(e.state.fm_seeking)
        self.assertFalse(e._fm_candidate)
        self.assertIsNone(e.state.fm_snr_db)
        self.assertIsNone(e.state.wf_acc)

    def test_stopped_seek_frequency_survives_aircraft_round_trip(self):
        e = self.engine()
        e.state.band_mhz["fm"] = 98.0
        e._apply("fm_seek", (1,))
        self.assertEqual(e.state.centre_mhz, 98.2)
        e._apply("fm_seek_stop", ())
        self.assertFalse(e.state.fm_seeking)
        e._apply("mode", ("ADSB",))
        e._apply("mode", ("PANO",))
        self.assertEqual(e.state.centre_mhz, 98.2)

    def test_audio_stops_on_pause_tune_mode_change_and_capture(self):
        for command, args in (("paused", (True,)), ("centre", (101.1,)), ("mode", ("LIVE",)),
                              ("capture", (16384,)), ("gain", (12,))):
            with self.subTest(command=command):
                e = self.engine()
                e._capture = Mock()
                e._fm_once()
                self.output.reset_mock()
                e._apply(command, args)
                self.output.close.assert_called_once()
                e.radio.stop_stream.assert_called_once()
                self.assertIsNone(e._fm_demod)
                self.assertIsNone(e._fm_key)

    def test_failed_stream_stop_preserves_new_mode_and_requests_resync(self):
        e = self.engine()
        e._fm_once()
        e.radio.stop_stream.side_effect = OSError("USB failed during stop")
        e._apply("mode", ("LIVE",))
        self.assertEqual(e.state.mode, "LIVE")
        self.assertTrue(e._needs_sync)
        self.assertIsNone(e._fm_output)

    def test_unchanged_receiver_controls_preserve_audio_stream(self):
        for gain, command, args in ((None, "gain", (None,)),
                                    (0, "control", ("g",)),
                                    (127, "control", ("G",))):
            with self.subTest(command=command, args=args, gain=gain):
                e = self.engine(gain=gain)
                e._fm_once()
                e._apply(command, args)
                e._fm_once()
                self.output.close.assert_not_called()
                e.radio.stop_stream.assert_not_called()
                e.radio.gain_hardware.assert_not_called()
                e.radio.gain_manual.assert_not_called()
                e.radio.bandwidth.assert_not_called()
                self.assertEqual(self.output.write.call_count, 2)
                e.radio.set_freq.assert_called_once_with(97.75)

    def test_tuning_at_band_limits_preserves_audio_stream_and_peak(self):
        for mhz, key in ((87.5, "LEFT"), (87.5, "HOME"),
                         (108.0, "RIGHT"), (108.0, "END")):
            with self.subTest(mhz=mhz, key=key):
                e = self.engine(centre_mhz=mhz)
                e._fm_once()
                peak = e.state.live_peak
                self.assertFalse(e._apply("control", (key,)))
                self.assertIs(e.state.live_peak, peak)
                self.assertEqual(e.state.fm_status, "Listening")
                e._fm_once()
                self.output.close.assert_not_called()
                e.radio.stop_stream.assert_not_called()
                self.assertEqual(self.output.write.call_count, 2)
                e.radio.set_freq.assert_called_once_with(mhz + fm.LO_OFFSET_MHZ)

    def test_tuning_to_current_seek_candidate_still_stops_seek(self):
        e = self.engine()
        e._apply("fm_seek", (1,))
        self.quality.return_value = (True, 25)
        e._fm_once()
        self.assertTrue(e.state.fm_seeking)
        candidate = e.state.centre_mhz
        self.assertTrue(e._apply("tune", (candidate,)))
        self.assertFalse(e.state.fm_seeking)
        self.assertFalse(e._fm_candidate)
        e._fm_once()
        self.output.write.assert_called_once()
        self.assertEqual(e.state.centre_mhz, candidate)

    def test_failed_stream_stop_defers_gain_until_resync(self):
        e = self.engine()
        e._fm_once()
        e.radio.stop_stream.side_effect = OSError("USB failed during stop")
        e._apply("gain", (12,))
        self.assertTrue(e._needs_sync)
        self.assertTrue(e._rx_dirty)
        self.assertEqual(e.state.gain, 12)
        e.radio.gain_manual.assert_not_called()
        e._needs_sync = False
        e._apply_deferred()
        e.radio.gain_manual.assert_called_once_with(12)

    def test_failed_stream_stop_preserves_capture_until_resync(self):
        e = self.engine(rate=2)
        e._fm_once()
        e.radio.stop_stream.side_effect = OSError("USB failed during stop")
        e._capture = Mock()
        e._apply("capture", (16384,))
        e._capture.assert_not_called()
        self.assertTrue(e._needs_sync)
        self.assertEqual(list(e._capture_pending), [(16384, 98.0, 2)])
        e._needs_sync = False
        e._apply_deferred()
        e._capture.assert_called_once_with(16384, 98.0, 2)

    def test_seek_stop_failure_requires_resync_before_next_tune(self):
        e = self.engine()
        e._apply("fm_seek", (1,))
        e._fm_once()  # No station: the next block needs a new centre.
        e.radio.set_freq.reset_mock()
        e.radio.sync.reset_mock()
        e.radio.stop_stream.side_effect = OSError("USB failed during stop")
        with self.assertRaises(HogTimeout):
            e._fm_once()
        self.assertTrue(e._needs_sync)
        e.radio.set_freq.assert_not_called()
        e.radio.sync.assert_not_called()

    def test_live_exit_discards_offset_spectrum_and_peak_hold(self):
        for via_panorama in (False, True):
            with self.subTest(via_panorama=via_panorama):
                e = self.engine(rate=2)
                e._fm_once()
                self.assertIsNotNone(e.state.live_peak)
                if via_panorama:
                    e._apply("band", ("fm",))
                e._apply("mode", ("LIVE",))
                self.assertIsNone(e.state.live)
                self.assertIsNone(e.state.live_peak)
                self.assertIsNone(e.state.live_measurement)
                self.assertIsNone(e.state.wf_acc)
                self.assertEqual(e.state.rate, 2)

    def test_queued_retune_does_not_play_old_samples(self):
        e = self.engine()
        original_read = e.radio.read_stream.side_effect

        def read(*args):
            cap = original_read(*args)
            e.post("centre", 104.5)
            return cap

        e.radio.read_stream.side_effect = read
        e._fm_once()
        self.output.write.assert_not_called()
        self.assertEqual(e.state.centre_mhz, 104.5)

    def test_invalid_stream_metadata_or_payload_never_reaches_audio_or_spectrum(self):
        for mode in ("FM", "NFM", "AM"):
            e = self.engine(mode=mode)
            valid = e.radio.read_stream(fm.BLOCK_SAMPLES, 0)
            e.radio.read_stream.side_effect = None
            cases = (
                dict(mhz=float("nan")), dict(mhz=float("inf")), dict(mhz=98.0),
                dict(rate_hz=1024000), dict(n=0), dict(n=fm.BLOCK_SAMPLES - 1),
                dict(iq=b"\0\0"), dict(iq=valid.iq[:-1]), dict(iq=valid.iq[:-2]),
                dict(iq=valid.iq + b"\0\0"), dict(iq=bytearray(valid.iq)),
            )
            for changes in cases:
                with self.subTest(mode=mode, changes=list(changes)):
                    e.radio.read_stream.return_value = replace(valid, **changes)
                    with self.assertRaisesRegex(HogError, "Audio stream returned unexpected"):
                        e._fm_once()
                    self.output.write.assert_not_called()
                    self.quality.assert_not_called()
                    self.assertIsNone(e.state.live)

    def test_incomplete_audio_block_resets_dsp_without_disconnect(self):
        e = self.engine()
        e._fm_once()
        self.output.reset_mock()
        self.demod.reset_mock()
        valid = e.radio.read_stream(fm.BLOCK_SAMPLES, 0)
        e.radio.read_stream.side_effect = [replace(valid, iq=valid.iq[:-2])]
        e._wait = Mock(side_effect=lambda _: setattr(e, "stop_flag", True))

        self.assertFalse(e._serve())

        self.assertTrue(e.state.connected)
        self.assertIn("Audio stream returned unexpected", e.state.error)
        self.output.write.assert_not_called()
        self.demod.process.assert_not_called()
        self.output.close.assert_called_once()
        e.radio.stop_stream.assert_called_once()
        self.assertIsNone(e._fm_demod)
        self.assertIsNone(e._fm_key)

    def test_restarted_audio_clears_old_stream_error_after_successful_playback(self):
        for mode in ("FM", "NFM", "AM"):
            with self.subTest(mode=mode):
                e = self.engine(mode=mode)
                e._fm_once()
                e._stop_streams()
                e.state.error = "RTL-SDR stream overflow; restart reception"
                e._spectrum_acquisition_error = e.state.error
                e._fm_once()
                self.assertEqual(e.state.error, "")
                self.assertEqual(self.output.write.call_count, 2)

    def test_restarted_seek_clears_old_stream_error_without_playing_probe(self):
        e = self.engine()
        e._apply("fm_seek", (1,))
        e.state.error = "RTL-SDR stream overflow; restart reception"
        e._spectrum_acquisition_error = e.state.error
        self.quality.return_value = (True, 25)
        e._fm_once()
        self.assertEqual(e.state.error, "")
        self.assertTrue(e.state.fm_seeking)
        self.output.write.assert_not_called()

    def test_restarted_audio_preserves_errors_from_commands_during_read(self):
        e = self.engine()
        e.state.error = "RTL-SDR stream overflow; restart reception"
        e._spectrum_acquisition_error = e.state.error
        read = e.radio.read_stream.side_effect

        def invalid_tune(*args):
            cap = read(*args)
            e.post("centre", 125.5)
            return cap

        e.radio.read_stream.side_effect = invalid_tune
        e._fm_once()
        self.assertIn("FM audio tunes", e.state.error)
        self.output.write.assert_called_once()

    def test_audio_failure_does_not_retry_or_disconnect_radio(self):
        e = self.engine()
        self.output.start.side_effect = HogError("install alsa-utils for aplay")
        e._fm_once()
        e._fm_once()
        self.assertTrue(e.state.connected)
        self.assertIn("alsa-utils", e.state.error)
        self.output.start.assert_called_once()
        self.assertEqual(len(e.state.log), 1)
        e._apply("mode", ("LIVE",))
        e._apply("mode", ("FM",))
        e._fm_once()
        self.assertEqual(self.output.start.call_count, 2)

    def test_radio_failure_closes_audio_before_reconnect(self):
        e = self.engine()
        e._fm_once()
        e.radio.read_stream.side_effect = OSError("USB unplugged")
        self.assertTrue(e._serve())
        self.output.close.assert_called_once()
        self.assertFalse(e.state.connected)

    def test_if_filter_is_applied_live_and_widened_for_offset_audio(self):
        e = self.engine(mode="LIVE")
        self.assertEqual(e._resolve_control("b"), ("bandwidth", 350_000))
        self.assertFalse(e._apply("bandwidth", (350_000,)))
        e.radio.bandwidth.assert_called_once_with(350_000)
        e._apply("mode", ("FM",))
        e.radio.bandwidth.reset_mock()
        e.radio.stop_stream.reset_mock()
        e._fm_once()
        e.radio.bandwidth.assert_called_once_with(1_200_000)
        e.radio.set_freq.assert_called_with(97.75)
        # A narrower stored step programs the same audio floor and keeps the stream.
        e.radio.reset_mock()
        self.assertFalse(e._apply("bandwidth", (700_000,)))
        e._fm_once()
        e.radio.bandwidth.assert_not_called()
        e.radio.stop_stream.assert_not_called()
        self.assertEqual(e.state.bandwidth, 700_000)
        # The next audio step is a real filter change.
        self.assertEqual(e._resolve_control("b"), ("bandwidth", 1_700_000))
        e._apply("control", ("b",))
        # Panorama and aircraft force the sample-rate filter; live restores the selection.
        e.state.mode = "PANO"
        e._ensure_aio_bandwidth()
        e._aio_bandwidth_hz = 350_000
        e.state.mode = "ADSB"
        e._ensure_aio_bandwidth()
        e.state.mode = "LIVE"
        e._ensure_aio_bandwidth()
        self.assertEqual([call.args for call in e.radio.bandwidth.call_args_list],
                         [(1_700_000,), (0,), (0,), (1_700_000,)])

    def test_rejected_manual_filter_allows_acquisition_to_resume_on_auto(self):
        for deferred in (False, True):
            with self.subTest(deferred=deferred):
                e = self.engine()
                e.radio.bandwidth.side_effect = [HogError("unsupported manual filter"), None]
                e._needs_sync = deferred
                e._apply("control", ("b",))
                if deferred:
                    e._needs_sync = False
                    e._apply_deferred()
                self.assertEqual(e.state.bandwidth, 0)
                e._fm_once()
                self.assertEqual(e.radio.bandwidth.call_args_list[-1].args, (0,))
                self.output.write.assert_called_once()

    def test_seek_and_mode_commands_resolve_in_queue_order(self):
        e = self.engine(mode="PANO", centre_mhz=98)
        e.post("mode", "FM")
        e.post("fm_seek", -1)
        e.post("fm_seek_stop")
        e._drain_cmds()
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("FM", 97.8))
        self.assertFalse(e.state.fm_seeking)


if __name__ == "__main__":
    unittest.main()
