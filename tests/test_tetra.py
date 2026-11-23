# SPDX-License-Identifier: GPL-3.0-or-later
"""TETRA bridge boundaries, stream failures and audio continuity; no radio use."""
import io
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm, tetra
from hog.proto import HogCancelled, HogError


def document(**changes):
    result = dict(version=1, sync=True, frames=10, crc_errors=2, mcc=260, mnc=1,
                  colour_code=7, slot=2, encrypted=False,
                  slot_encryption=[None, False, True, None])
    result.update(changes)
    return result


def packet(kind, payload):
    return b"HGT1" + kind + struct.pack("<I", len(payload)) + payload


class Choppy(io.BytesIO):
    def read(self, size=-1):
        return super().read(min(size, 3))


class SnapshotTests(unittest.TestCase):
    def test_preserves_zero_and_unknown_but_drops_stale_identity(self):
        result = tetra.normalize_snapshot(document(mcc=0, mnc=0, colour_code=0), now=10)
        self.assertEqual((result.mcc, result.mnc, result.colour_code), (0, 0, 0))
        self.assertEqual(result.slot_encryption, (None, False, True, None))
        self.assertIn("slot 2", result.status)
        stale = tetra.normalize_snapshot(document(sync=False), now=10)
        self.assertIsNone(stale.mcc)
        self.assertIsNone(stale.slot)
        self.assertIsNone(stale.encrypted)
        self.assertEqual(stale.slot_encryption, (None,) * 4)
        self.assertIn("Waiting", stale.status)

    def test_observed_encryption_does_not_identify_a_network_or_selected_call(self):
        result = tetra.normalize_snapshot(document(slot=None))
        self.assertIsNone(result.encrypted)
        self.assertIn("encrypted slot observed", result.status)
        unknown = tetra.normalize_snapshot(document(slot=None, slot_encryption=[None] * 4))
        self.assertIn("waiting for confirmed clear", unknown.status)

    def test_rejects_malformed_decoder_fields(self):
        for fields in (dict(version=True), dict(sync=1), dict(frames=True), dict(frames=-1),
                       dict(crc_errors=2**100), dict(mcc=1024), dict(mnc=-1),
                       dict(colour_code=True), dict(slot=0), dict(encrypted=0),
                       dict(slot_encryption=[False]), dict(slot_encryption=[0] * 4)):
            with self.subTest(fields=fields), self.assertRaises(HogError):
                tetra.normalize_snapshot(document(**fields))

    def test_frequency_evidence_needs_sync_and_older_helpers_stay_unknown(self):
        result = tetra.normalize_snapshot(document(frequency_error_hz=-2480.5, sync_bursts=42))
        self.assertEqual((result.frequency_error_hz, result.sync_bursts), (-2480.5, 42))
        lost = tetra.normalize_snapshot(document(sync=False, frequency_error_hz=-2480.5, sync_bursts=42))
        self.assertIsNone(lost.frequency_error_hz)
        self.assertEqual(lost.sync_bursts, 42)
        old = tetra.normalize_snapshot(document())
        self.assertIsNone(old.frequency_error_hz)
        self.assertIsNone(old.sync_bursts)
        for offset in (True, "10", float("nan"), float("inf"), -18001, 10**1000):
            with self.subTest(offset=offset), self.assertRaisesRegex(HogError, "frequency_error_hz"):
                tetra.normalize_snapshot(document(frequency_error_hz=offset))
        for bursts in (True, -1, 1.5, 2**63):
            with self.subTest(bursts=bursts), self.assertRaisesRegex(HogError, "sync_bursts"):
                tetra.normalize_snapshot(document(sync_bursts=bursts))

    def test_signalling_counters_are_optional_cumulative_and_strictly_validated(self):
        counts = dict(zip(tetra.SIGNALLING_COUNTERS, (0, 17, 23, 2**63 - 1)))
        for sync in (False, True):
            result = tetra.normalize_snapshot(document(sync=sync, **counts))
            for key, value in counts.items():
                self.assertEqual(getattr(result, key), value)
        old = tetra.normalize_snapshot(document())
        for key in tetra.SIGNALLING_COUNTERS:
            self.assertIsNone(getattr(old, key))
            for bad in (True, -1, 1.5, "1", 2**63):
                with self.subTest(key=key, bad=bad), self.assertRaisesRegex(HogError, key):
                    tetra.normalize_snapshot(document(**{key: bad}))

    def test_sysinfo_downlink_needs_sync_and_integer_frequency(self):
        result = tetra.normalize_snapshot(document(sysinfo_downlink_hz=392487500))
        self.assertEqual(result.sysinfo_downlink_hz, 392487500)
        lost = tetra.normalize_snapshot(document(sync=False, sysinfo_downlink_hz=392487500))
        self.assertIsNone(lost.sysinfo_downlink_hz)
        self.assertIsNone(tetra.normalize_snapshot(document()).sysinfo_downlink_hz)
        for bad in (True, 0, -1, 392487500.0, "392487500", 2**32):
            with self.subTest(bad=bad), self.assertRaisesRegex(HogError, "sysinfo_downlink_hz"):
                tetra.normalize_snapshot(document(sysinfo_downlink_hz=bad))


class DecoderTests(unittest.TestCase):
    def test_optional_dependency_and_frequency_validation(self):
        decoder = tetra.Decoder(executable="missing-tetra-test")
        with patch("hog.tetra.shutil.which", return_value=None):
            with self.assertRaisesRegex(HogError, "build_tetra.py"):
                decoder.start(400)
        for frequency in (float("nan"), float("inf"), 28.8, 1741):
            with self.assertRaisesRegex(HogError, "tuner channel"):
                decoder.start(frequency)
        decoder.close()

    def test_feed_keeps_signed_iq_and_partial_writes(self):
        decoder = tetra.Decoder()
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        decoder._process.stdin.fileno.return_value = 42
        written = bytearray()

        def write(fd, payload):
            self.assertEqual(fd, 42)
            written.extend(payload[:3])
            return min(3, len(payload))

        original = bytes((0, 127, 128, 255)) * 10
        with patch("hog.tetra.select.select", return_value=([], [42], [])), \
                patch("hog.tetra.os.write", side_effect=write):
            decoder.feed(original)
        self.assertEqual(written, original)
        self.assertEqual(decoder._input_clipped_percent, 50.0)
        decoder._snapshot = tetra.normalize_snapshot(document())
        self.assertEqual(decoder.snapshot().input_clipped_percent, 50.0)
        # An empty feed must not replace the last actual ADC measurement.
        decoder.feed(b"")
        self.assertEqual(decoder.snapshot().input_clipped_percent, 50.0)
        with self.assertRaisesRegex(HogError, "complete signed I/Q"):
            decoder.feed(b"x")

    def test_input_deadline_cancellation_and_broken_pipe(self):
        decoder = tetra.Decoder(write_timeout=.1)
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        decoder._process.stdin.fileno.return_value = 42
        with patch("hog.tetra.time.monotonic", side_effect=(1, 2)):
            with self.assertRaisesRegex(HogError, "stalled"):
                decoder.feed(b"\0\0")
        with patch("hog.tetra.select.select", return_value=([], [42], [])), \
                patch("hog.tetra.os.write", side_effect=BrokenPipeError("closed")):
            with self.assertRaisesRegex(HogError, "input failed"):
                decoder.feed(b"\0\0")
        decoder.cancelled = lambda: True
        with self.assertRaises(HogCancelled):
            decoder.feed(b"\0\0")

    def test_fragmented_packets_are_reassembled_and_audio_drained_once(self):
        decoder = tetra.Decoder()
        pcm = np.arange(480, dtype="<i2").tobytes()
        wire = packet(b"J", json.dumps(document()).encode()) + packet(b"A", pcm)
        decoder._read_packets(Choppy(wire))
        self.assertEqual(decoder._failure, "")
        self.assertEqual(decoder._snapshot.mcc, 260)
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        audio = decoder.read_audio()
        self.assertEqual((len(audio), audio.dtype), (2880, np.dtype(np.float32)))
        self.assertGreater(np.max(np.abs(audio)), 0)
        self.assertEqual(len(decoder.read_audio()), 0)

    def test_bad_packets_and_audio_backpressure_report_failure(self):
        cases = [b"not a packet", packet(b"A", b"x"),
                 b"HGT1J" + struct.pack("<I", 2**30), packet(b"J", b"{")]
        for wire in cases:
            decoder = tetra.Decoder()
            decoder._read_packets(io.BytesIO(wire))
            with self.subTest(wire=wire), self.assertRaises(HogError):
                decoder._check_running()
            self.assertTrue(decoder._failure)
        decoder = tetra.Decoder()
        decoder._read_packets(io.BytesIO(packet(b"A", b"\0" * 4000) * 9))
        self.assertIn("could not keep up", decoder._failure)
        self.assertLessEqual(decoder._audio_bytes, tetra._MAX_AUDIO_BYTES)

    def test_status_heartbeat_expires_even_while_process_lives(self):
        decoder = tetra.Decoder()
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        decoder._snapshot = tetra.normalize_snapshot(document(), now=10)
        with patch("hog.tetra.time.monotonic", return_value=14):
            with self.assertRaisesRegex(HogError, "stopped publishing"):
                decoder.snapshot()

    def test_real_subprocess_protocol_and_shutdown(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "decoder"
            payload = packet(b"J", json.dumps(document()).encode())
            executable.write_text("#!/usr/bin/python3\nimport sys\n"
                                  "sys.stdout.buffer.write(%r)\nsys.stdout.buffer.flush()\n"
                                  "while sys.stdin.buffer.read(4096): pass\n" % payload)
            executable.chmod(0o700)
            decoder = tetra.Decoder(executable=str(executable))
            try:
                decoder.start(400)
                decoder.feed(b"\0\0" * 10_000)
                deadline = time.monotonic() + 2
                while not decoder.snapshot().received_at and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(decoder.snapshot().sync)
                process = decoder._process
            finally:
                started = time.monotonic()
                decoder.close()
                self.assertLess(time.monotonic() - started, 1.5)
            self.assertIsNotNone(process.poll())
            self.assertEqual(list(Path(directory).iterdir()), [executable])

    def eof_decoder(self, tail, timeout=.75):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        executable = Path(directory.name) / "decoder"
        executable.write_text("#!/usr/bin/python3\nimport sys, time\n"
                              "while sys.stdin.buffer.read(4096): pass\n" + tail)
        executable.chmod(0o700)
        decoder = tetra.Decoder(executable=str(executable), write_timeout=timeout)
        self.addCleanup(decoder.close)
        decoder.start(400)
        return decoder

    def test_finish_recovers_eof_only_status_and_trailing_audio(self):
        pcm = np.arange(480, dtype="<i2").tobytes()
        wire = packet(b"A", pcm) + packet(b"J", json.dumps(document(sync_bursts=42)).encode())
        decoder = self.eof_decoder("sys.stdout.buffer.write(%r)\nsys.stdout.buffer.flush()\n" % wire)
        decoder.feed(bytes((0, 127, 128, 255)) * 10_000)
        self.assertEqual(decoder.snapshot().received_at, 0)
        self.assertEqual(len(decoder.read_audio()), 0)
        snapshot, audio = decoder.finish()
        self.assertEqual((snapshot.sync_bursts, snapshot.mcc, snapshot.input_clipped_percent), (42, 260, 50))
        self.assertEqual(len(audio), 2880)
        np.testing.assert_array_equal(audio, tetra._AudioInterpolator().process(pcm))
        self.assertEqual(decoder._audio_bytes, 0)
        self.assertEqual(decoder._process.poll(), 0)
        self.assertTrue(all(not thread.is_alive() for thread in decoder._threads))
        for action in (decoder.snapshot, decoder.read_audio, lambda: decoder.feed(b"\0\0"), decoder.finish):
            with self.subTest(action=action), self.assertRaisesRegex(HogError, "stopped"):
                action()

    def test_finish_rejects_missing_status_malformed_tail_and_failed_exit(self):
        initial = packet(b"J", json.dumps(document()).encode())
        cases = (("", "without publishing status"),
                 ("sys.stdout.buffer.write(%r)\n" % (initial + b"HGT1"), "incomplete packet"),
                 ("sys.stdout.buffer.write(%r)\nsys.stderr.write('tail failure')\nsys.exit(7)\n" % initial,
                  "status 7.*tail failure"))
        for tail, message in cases:
            with self.subTest(message=message):
                decoder = self.eof_decoder(tail)
                decoder.feed(b"\0\0" * 100)
                with self.assertRaisesRegex(HogError, message):
                    decoder.finish()
                decoder.close()

    def test_finish_deadline_and_cancellation_leave_cleanup_to_close(self):
        decoder = self.eof_decoder("time.sleep(5)\n")
        decoder.feed(b"\0\0" * 100)
        start = time.monotonic()
        with self.assertRaisesRegex(HogError, "timed out finishing"):
            decoder.finish(timeout=.1)
        self.assertLess(time.monotonic() - start, .8)
        process = decoder._process
        decoder.close()
        self.assertIsNotNone(process.poll())

        decoder = self.eof_decoder("time.sleep(5)\n")
        decoder.feed(b"\0\0" * 100)
        cancelled_at = time.monotonic() + .05
        decoder.cancelled = lambda: time.monotonic() >= cancelled_at
        with self.assertRaises(HogCancelled):
            decoder.finish(timeout=.75)
        process = decoder._process
        decoder.close()
        self.assertIsNotNone(process.poll())

    def test_finish_timeout_validation_does_not_close_input(self):
        decoder = self.eof_decoder("")
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                decoder.finish(timeout)
            self.assertFalse(decoder._process.stdin.closed)


class AudioTests(unittest.TestCase):
    def test_tone_recovery_and_exact_chunk_continuity(self):
        t = np.arange(8000) / 8000
        original = np.round(12000 * np.sin(2 * np.pi * 1000 * t)).astype("<i2")
        whole = tetra._AudioInterpolator().process(original.tobytes())
        streaming = tetra._AudioInterpolator()
        pieces = [streaming.process(chunk.tobytes()) for chunk in np.array_split(original, 37)]
        np.testing.assert_allclose(np.concatenate(pieces), whole, atol=1e-7)
        self.assertEqual(len(whole), 48000)
        spec = np.abs(np.fft.rfft(whole[4800:]))
        self.assertAlmostEqual(np.argmax(spec) * 48000 / 43200, 1000, delta=2)
        self.assertGreater(np.max(np.abs(whole)), .3)
        self.assertLessEqual(np.max(np.abs(whole)), 1)


class PlaybackTests(unittest.TestCase):
    def test_short_call_drains_fully_and_idle_stays_clocked(self):
        playback = tetra.PlaybackBuffer()
        speech = np.full(2880, .25, dtype=np.float32)
        pieces = [playback.render(speech, tetra.BLOCK_SAMPLES)]
        pieces += [playback.render([], tetra.BLOCK_SAMPLES) for _ in range(10)]
        played = np.concatenate(pieces)
        self.assertEqual(len(played), 11 * tetra.BLOCK_SAMPLES // 50)
        start = tetra._PLAYBACK_DELAY
        np.testing.assert_array_equal(played[start:start + len(speech)], speech)
        self.assertEqual(np.count_nonzero(played), len(speech))

    def test_bursts_with_uneven_arrival_do_not_insert_speech_gaps(self):
        # Seventeen 60 ms voice bursts occupy eighteen 56 2/3 ms RF frames.
        # Some decoder replies arrive one I/Q block late, then catch up.
        arrivals = [(frame * 136000 + (tetra.BLOCK_SAMPLES if frame % 3 == 0 else 0),
                     np.full(2880, frame / 1000, dtype=np.float32))
                    for frame in range(1, 91) if frame % 18]
        playback = tetra.PlaybackBuffer()
        expected, played = [], []
        acquired = 0
        while arrivals:
            acquired += tetra.BLOCK_SAMPLES
            due = []
            while arrivals and arrivals[0][0] <= acquired:
                _, samples = arrivals.pop(0)
                due.append(samples)
                expected.append(samples)
            played.append(playback.render(np.concatenate(due) if due else [],
                                          tetra.BLOCK_SAMPLES))
        played += [playback.render([], tetra.BLOCK_SAMPLES) for _ in range(10)]
        actual = np.concatenate(played)
        nonzero = np.flatnonzero(actual)
        np.testing.assert_array_equal(actual[nonzero[0]:nonzero[-1] + 1],
                                      np.concatenate(expected))

    def test_idle_before_speech_does_not_open_audio_and_backlog_is_bounded(self):
        playback = tetra.PlaybackBuffer()
        self.assertEqual(len(playback.render([], tetra.BLOCK_SAMPLES)), 0)
        with self.assertRaisesRegex(HogError, "could not keep up"):
            playback.render(np.zeros(tetra.AUDIO_RATE), tetra.BLOCK_SAMPLES)

    @unittest.skipUnless(shutil.which("aplay"), "optional aplay not installed")
    def test_alsa_short_call_reaches_output_before_eof(self):
        # A file/null ALSA device makes the actual aplay period/start buffering
        # observable without opening a speaker or requiring audio hardware.
        with tempfile.TemporaryDirectory() as directory:
            config, raw = Path(directory) / "alsa.conf", Path(directory) / "played.raw"
            config.write_text('pcm.!default { type file slave.pcm { type null } '
                              'file "%s" format "raw" }\n' % raw)
            output = fm.AudioOutput()
            try:
                with patch.dict(os.environ, {"ALSA_CONFIG_PATH": str(config)}):
                    output.start()
                playback = tetra.PlaybackBuffer()
                speech = np.full(2880, .25, dtype=np.float32)
                for index in range(20):
                    output.write(playback.render(speech if index == 0 else [],
                                                 tetra.BLOCK_SAMPLES), volume=1)
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    played = np.frombuffer(raw.read_bytes(), dtype="<i2") if raw.exists() else []
                    if np.count_nonzero(played) == len(speech):
                        break
                    time.sleep(.01)
                self.assertEqual(np.count_nonzero(played), len(speech))
                self.assertIsNone(output._process.poll())  # EOF did not flush it.
            finally:
                output.close()


class NativeSmokeTests(unittest.TestCase):
    def test_optional_native_decoder_noise_has_no_identity_or_audio(self):
        executable = os.environ.get("HOG_TETRA_RX") or shutil.which("hog-tetra-rx")
        if not executable:
            self.skipTest("optional hog-tetra-rx not on PATH")
        decoder = tetra.Decoder(executable=executable)
        try:
            decoder.start(400)
            rng = np.random.default_rng(14)
            for _ in range(12):
                decoder.feed(rng.integers(-8, 8, tetra.BLOCK_SAMPLES * 2, dtype=np.int8).tobytes())
                result = decoder.snapshot()
                self.assertFalse(result.sync)
                self.assertIsNone(result.mcc)
                self.assertEqual(len(decoder.read_audio()), 0)
            self.assertGreater(decoder.snapshot().received_at, 0)
        finally:
            decoder.close()


if __name__ == "__main__":
    unittest.main()
