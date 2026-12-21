# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic RF/audio vectors and playback failure handling without hardware."""
import subprocess
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.proto import HogError


def iq_bytes(signal):
    return np.column_stack((signal.real, signal.imag)).round().clip(-128, 127).astype(np.int8).tobytes()


def broadcast(n, tone=1000, deviation=50_000, offset=250_000):
    t = np.arange(n) / fm.SAMPLE_RATE
    phase = 2 * np.pi * offset * t + deviation / tone * np.sin(2 * np.pi * tone * t)
    return iq_bytes(65 * np.exp(1j * phase))


class SampleConversionTests(unittest.TestCase):
    def test_signed_iq_values_keep_orientation_and_input_is_unchanged(self):
        values = np.arange(-128, 128, dtype=np.int8)
        raw = np.column_stack((values, values[::-1])).tobytes()
        samples = fm._complex(raw)
        self.assertEqual(samples.dtype, np.complex64)
        np.testing.assert_array_equal(samples.real, values.astype(np.float32) / 128)
        np.testing.assert_array_equal(samples.imag, values[::-1].astype(np.float32) / 128)
        samples[:] = 0
        self.assertEqual(raw, np.column_stack((values, values[::-1])).tobytes())


class MixerTests(unittest.TestCase):
    def test_strided_blocks_and_repeated_retunes_preserve_phase(self):
        mixer = fm._Mixer(fm.SAMPLE_RATE, 250_000)
        phase = 0.0
        for i, (offset, count) in enumerate(((250_000, 13), (250_000, 484), (-600.75, 512),
                                             (32.125, 513), (0, 2048), (250_000, 1025))):
            if i >= 2:
                mixer.retune(offset)
            samples = np.ones(2 * count, dtype=np.complex64)
            mixer.process(samples[::2])
            step = -2 * np.pi * offset / fm.SAMPLE_RATE
            expected = np.exp(1j * (phase + step * np.arange(count)))
            np.testing.assert_allclose(samples[::2], expected, atol=1e-7)
            np.testing.assert_equal(samples[1::2], 1)
            phase += count * step

    def test_translation_matches_phase_rotation_across_uneven_chunks(self):
        rng = np.random.default_rng(91)
        samples = (rng.normal(size=fm.BLOCK_SAMPLES + 421)
                   + 1j * rng.normal(size=fm.BLOCK_SAMPLES + 421)).astype(np.complex64)
        # Exercise repeating tables, both signs, zero offset, and general
        # oscillators whose periods are fractional or too long to cache.
        for offset in (250_000, -250_000, 0, 249_999, 250_000.5):
            with self.subTest(offset=offset):
                phase = -2 * np.pi * offset / fm.SAMPLE_RATE * np.arange(len(samples))
                expected = samples * np.exp(1j * phase).astype(np.complex64)
                mixed = samples.copy()
                mixer = fm._Mixer(fm.SAMPLE_RATE, offset)
                boundaries = (0, 1, 48, 48, 113, 29001, 40000, 240017, len(samples))
                for lo, hi in zip(boundaries, boundaries[1:]):
                    mixer.process(mixed[lo:hi])
                np.testing.assert_allclose(mixed, expected, atol=5e-7, rtol=2e-7)


class DecimatorTests(unittest.TestCase):
    def test_single_tap_keeps_decimation_phase_without_retaining_samples(self):
        for dtype in (np.float32, np.complex64):
            with self.subTest(dtype=dtype):
                samples = np.arange(17, dtype=dtype)
                decoder = fm._Decimator(np.array([2], dtype=np.float32), 3, dtype)
                parts = []
                for chunk in np.split(samples, (4, 5, 13)):
                    parts.append(decoder.process(chunk))
                    self.assertEqual(len(decoder.history), 0)
                np.testing.assert_array_equal(np.concatenate(parts), 2 * samples[::3])

    def test_short_reads_keep_both_planes_when_the_input_buffer_is_reused(self):
        taps = np.array([3, -1, 2, 0, 7], dtype=np.float32)
        samples = (np.arange(19) * (1 - 2j)).astype(np.complex64)
        decoder = fm._Decimator(taps, 3, np.complex64)
        buffer = np.empty(22, dtype=np.complex64)[::2]
        parts = []
        for chunk in np.split(samples, (2, 3, 14, 18)):
            buffer[:len(chunk)] = chunk
            parts.append(decoder.process(buffer[:len(chunk)]))
            buffer.fill(np.nan)
        expected = np.convolve(samples, taps)[:len(samples):3]
        np.testing.assert_array_equal(np.concatenate(parts), expected)
        np.testing.assert_array_equal(decoder.history, samples[-4:])

    def test_real_and_complex_filters_match_causal_convolution_across_chunks(self):
        rng = np.random.default_rng(110)
        # Asymmetric taps catch reversal errors hidden by the audio filters'
        # symmetric kernels. Strided inputs also exercise the real-plane copy.
        taps = (rng.normal(size=481) / 481).astype(np.float32)
        values = rng.normal(size=6422) + 1j * rng.normal(size=6422)
        for dtype in (np.float32, np.float64, np.complex64, np.complex128):
            samples = (values if np.issubdtype(dtype, np.complexfloating)
                       else values.real).astype(dtype)[::2]
            original = samples.copy()
            reference_dtype = np.complex128 if np.iscomplexobj(samples) else np.float64
            reference = np.convolve(samples.astype(reference_dtype), taps, mode="full")[:len(samples)]
            for factor in (1, 5, 10):
                with self.subTest(dtype=dtype, factor=factor):
                    decoder = fm._Decimator(taps, factor, dtype)
                    boundaries = (0, 0, 1, 2, 19, 25, 113, 480, 481, 2001, len(samples))
                    chunks = [decoder.process(samples[lo:hi])
                              for lo, hi in zip(boundaries, boundaries[1:])]
                    actual = np.concatenate(chunks)
                    self.assertEqual(actual.dtype, np.result_type(dtype, taps.dtype))
                    np.testing.assert_allclose(actual, reference[::factor], atol=5e-8, rtol=2e-6)
                    np.testing.assert_array_equal(samples, original)

    def test_complex_filter_preserves_tap_precision_and_quiet_signals(self):
        rng = np.random.default_rng(111)
        samples = (rng.normal(size=1024) + 1j * rng.normal(size=1024)).astype(np.complex64)
        taps = rng.normal(size=161) / 161
        for scale in (0.0, 1e-12, 1.0):
            with self.subTest(scale=scale):
                signal = samples * scale
                expected = np.convolve(signal, taps, mode="full")[:len(signal):5]
                actual = fm._Decimator(taps, 5, np.complex64).process(signal)
                self.assertEqual(actual.dtype, np.complex128)
                np.testing.assert_allclose(actual, expected, atol=1e-15 * scale, rtol=2e-13)


class DemodulatorTests(unittest.TestCase):
    def test_offset_fm_recovers_audio_frequency_and_expected_deemphasized_level(self):
        audio = fm.Demodulator().process(broadcast(fm.BLOCK_SAMPLES * 3))
        self.assertEqual(audio.dtype, np.float32)
        self.assertEqual(len(audio), fm.AUDIO_RATE * 3 // 10)
        settled = audio[4800:]
        spectrum = np.abs(np.fft.rfft(settled))
        frequency = np.fft.rfftfreq(len(settled), 1 / fm.AUDIO_RATE)[spectrum.argmax()]
        self.assertAlmostEqual(frequency, 1000, delta=5)
        # 50 kHz / 75 kHz nominal deviation, then 50 us deemphasis at 1 kHz.
        expected_rms = (50_000 / 75_000) / np.sqrt(2 * (1 + (2 * np.pi * 1000 * 50e-6) ** 2))
        self.assertAlmostEqual(float(np.std(settled)), expected_rms, delta=0.015)

    def test_fresh_demodulator_starts_silent_instead_of_clicking(self):
        # An unmodulated, centred carrier should demodulate to silence. The
        # empty FIR histories used to flip the first channel samples' phase,
        # which produced a full-scale click on every tune, seek and resume.
        t = np.arange(fm.BLOCK_SAMPLES) / fm.SAMPLE_RATE
        carrier = iq_bytes(40 * np.exp(2j * np.pi * 250_000 * t))
        audio = fm.Demodulator().process(carrier)
        self.assertLess(float(np.abs(audio[:fm.AUDIO_RATE // 50]).max()), 0.01)
        self.assertLess(float(np.abs(audio).max()), 0.01)
        # A tuning error is a discriminator step. It must fade in, not thump.
        detuned = iq_bytes(40 * np.exp(2j * np.pi * 260_000 * t))
        audio = fm.Demodulator().process(detuned)
        self.assertLess(float(np.abs(audio).max()), 0.05)
        # The settle covers output samples, so the second block is untouched
        # and the chunking of the first block does not matter.
        whole = fm.Demodulator().process(broadcast(fm.BLOCK_SAMPLES * 2))
        decoder = fm.Demodulator()
        parts = [decoder.process(broadcast(fm.BLOCK_SAMPLES * 2)[lo:hi])
                 for lo, hi in ((0, 2 * 777), (2 * 777, 2 * 120_000), (2 * 120_000, None))]
        np.testing.assert_allclose(np.concatenate(parts), whole, atol=2e-7)
        np.testing.assert_array_equal(whole[:fm.SETTLE_MUTE_SAMPLES], 0)
        self.assertGreater(float(np.std(whole[fm.AUDIO_RATE // 10:])), 0.4)

    def test_arbitrary_chunk_boundaries_preserve_audio_and_decimator_phase(self):
        signal = broadcast(fm.BLOCK_SAMPLES + 421, tone=1700)
        whole = fm.Demodulator().process(signal)
        decoder = fm.Demodulator()
        boundaries = (0, 1, 113, 29001, 40000, 240017, len(signal) // 2)
        parts = [decoder.process(signal[2 * lo:2 * hi]) for lo, hi in zip(boundaries, boundaries[1:])]
        np.testing.assert_allclose(np.concatenate(parts), whole, atol=2e-7)
        self.assertEqual(len(decoder.process(b"")), 0)

    def test_multiplex_contains_only_samples_produced_by_the_current_chunk(self):
        signal = broadcast(2000)
        whole = fm.Demodulator()
        whole.process(signal)
        decoder = fm.Demodulator()
        boundaries = (0, 1, 1, 2, 9, 10, 11, 37, 2000, 2000)
        multiplex = []
        for lo, hi in zip(boundaries, boundaries[1:]):
            decoder.process(signal[2 * lo:2 * hi])
            multiplex.append(decoder.multiplex.copy())
        np.testing.assert_allclose(np.concatenate(multiplex), whole.multiplex, atol=2e-7)

    def test_stereo_pilot_and_subcarrier_are_rejected_from_mono_audio(self):
        low = fm.Demodulator().process(broadcast(fm.BLOCK_SAMPLES * 2, tone=1000, deviation=7500))
        pilot = fm.Demodulator().process(broadcast(fm.BLOCK_SAMPLES * 2, tone=19000, deviation=7500))
        subcarrier = fm.Demodulator().process(broadcast(fm.BLOCK_SAMPLES * 2, tone=38000, deviation=7500))
        self.assertLess(np.std(pilot[1000:]), np.std(low[1000:]) * 0.01)
        self.assertLess(np.std(subcarrier[1000:]), np.std(low[1000:]) * 0.01)

    def test_empty_and_silent_input_remain_finite_and_bad_format_is_rejected(self):
        decoder = fm.Demodulator()
        self.assertEqual(len(decoder.process(b"")), 0)
        np.testing.assert_array_equal(decoder.process(bytes(fm.BLOCK_SAMPLES * 2)), np.zeros(4800))
        with self.assertRaises(HogError):
            decoder.process(b"x")
        with self.assertRaises(HogError):
            fm.Demodulator(rate_hz=1_024_000)


class StationQualityTests(unittest.TestCase):
    def test_probe_uses_first_32_blocks_but_checks_the_whole_iq_length(self):
        probe = broadcast(32 * 4096)
        self.assertEqual(fm.station_quality(probe + bytes(8192)), fm.station_quality(probe))
        with self.assertRaises(HogError):
            fm.station_quality(probe + b"x")

    def test_modulated_station_is_found_above_noise(self):
        raw = np.frombuffer(broadcast(fm.BLOCK_SAMPLES), dtype=np.int8).astype(np.float32)
        raw += np.random.default_rng(17).normal(0, 4, len(raw))
        candidate, snr = fm.station_quality(raw.clip(-128, 127).astype(np.int8).tobytes())
        self.assertTrue(candidate)
        self.assertGreater(snr, 15)

    def test_noise_silence_and_unmodulated_carrier_are_not_stations(self):
        rng = np.random.default_rng(18)
        noise = rng.normal(0, 25, fm.BLOCK_SAMPLES * 2).clip(-128, 127).astype(np.int8).tobytes()
        for raw in (noise, bytes(fm.BLOCK_SAMPLES * 2), broadcast(fm.BLOCK_SAMPLES, deviation=0), bytes(10)):
            with self.subTest(length=len(raw)):
                self.assertFalse(fm.station_quality(raw)[0])

    def test_adjacent_station_shoulders_do_not_stop_seek(self):
        for detuning in (-100_000, 100_000, -200_000, 200_000):
            with self.subTest(detuning=detuning):
                self.assertFalse(fm.station_quality(broadcast(fm.BLOCK_SAMPLES, offset=250_000 + detuning))[0])


class AudioOutputTests(unittest.TestCase):
    def output(self):
        output = fm.AudioOutput()
        process = Mock()
        process.poll.return_value = None
        process.stdin.fileno.return_value = 23
        output._process = process
        return output, process

    def test_missing_aplay_reports_dependency_without_spawning(self):
        with patch("hog.fm.shutil.which", return_value=None), patch("hog.fm.subprocess.Popen") as popen:
            with self.assertRaisesRegex(HogError, "alsa-utils"):
                fm.AudioOutput().start()
            popen.assert_not_called()

    def test_pcm_is_little_endian_clipped_scaled_and_muted(self):
        output, _ = self.output()
        written = []
        def write(fd, payload):
            written.append(bytes(payload))
            return len(payload)
        with patch("hog.fm.select.select", return_value=([], [23], [])), patch("hog.fm.os.write", side_effect=write):
            output.write(np.array([-3, -1, 0, 1, 3], dtype=np.float32), volume=0.5)
            output.write(np.ones(5), muted=True)
        np.testing.assert_array_equal(np.frombuffer(written[0], dtype="<i2"), [-32767, -16383, 0, 16383, 32767])
        self.assertEqual(written[1], bytes(10))

    def test_backpressure_deadline_and_player_exit_are_recoverable_errors(self):
        output, process = self.output()
        with patch("hog.fm.time.monotonic", side_effect=[0, 1]):
            with self.assertRaisesRegex(HogError, "stalled"):
                output.write(np.ones(4800))
        process.poll.return_value = 1
        with self.assertRaisesRegex(HogError, "ALSA"):
            output.write(np.ones(4800))

    def test_partial_writes_keep_all_pcm_and_broken_pipe_is_reported(self):
        output, _ = self.output()
        received = bytearray()
        def write(fd, payload):
            received.extend(payload[:3])
            return min(3, len(payload))
        with patch("hog.fm.select.select", return_value=([], [23], [])), patch("hog.fm.os.write", side_effect=write):
            output.write(np.ones(5), volume=1)
        self.assertEqual(received, np.full(5, 32767, dtype="<i2").tobytes())
        with patch("hog.fm.select.select", return_value=([], [23], [])), \
                patch("hog.fm.os.write", side_effect=BrokenPipeError("closed")):
            with self.assertRaisesRegex(HogError, "output failed"):
                output.write(np.ones(5))

    def test_close_terminates_with_bounded_fallback_and_is_idempotent(self):
        output, process = self.output()
        process.wait.side_effect = [subprocess.TimeoutExpired("aplay", 0.2), 0]
        output.close()
        output.close()
        process.stdin.close.assert_called_once()
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual([call.kwargs for call in process.wait.call_args_list], [{"timeout": 0.2}, {"timeout": 0.2}])

    def test_close_tolerates_player_exit_race_and_unresponsive_player(self):
        output, process = self.output()
        process.terminate.side_effect = ProcessLookupError("already exited")
        process.stdin.close.side_effect = BrokenPipeError("closed")
        output.close()
        process.wait.assert_called_once_with(timeout=0.2)
        output, process = self.output()
        process.wait.side_effect = subprocess.TimeoutExpired("aplay", 0.2)
        output.close()
        self.assertIsNone(output._process)
        self.assertEqual(process.wait.call_count, 2)



class RetuneTests(unittest.TestCase):
    def test_retune_continues_the_phase_from_a_table_or_general_oscillator(self):
        rng = np.random.default_rng(12)
        samples = (rng.normal(size=100_000) + 1j * rng.normal(size=100_000)).astype(np.complex64)
        for first, second in ((250_000, 250_300.0), (250_000.5, 249_000.0), (0, 400.0)):
            with self.subTest(first=first, second=second):
                mixer = fm._Mixer(fm.SAMPLE_RATE, first)
                head, tail = samples[:50_000].copy(), samples[50_000:].copy()
                mixer.process(head)
                mixer.retune(second)
                mixer.process(tail)
                index = np.arange(100_000)
                phase = np.where(index < 50_000, -2 * np.pi * first / fm.SAMPLE_RATE * index,
                                 -2 * np.pi * first / fm.SAMPLE_RATE * 50_000
                                 - 2 * np.pi * second / fm.SAMPLE_RATE * (index - 50_000))
                expected = samples * np.exp(1j * phase).astype(np.complex64)
                np.testing.assert_allclose(np.concatenate((head, tail)), expected, atol=2e-6, rtol=2e-6)
        with self.assertRaises(HogError):
            fm._Mixer(fm.SAMPLE_RATE, 0).retune(2e6)

    def test_zero_offset_mixer_leaves_samples_untouched_until_retuned(self):
        samples = np.arange(10, dtype=np.complex64)
        mixer = fm._Mixer(fm.SAMPLE_RATE, 0)
        mixer.process(samples)
        np.testing.assert_array_equal(samples, np.arange(10, dtype=np.complex64))


class CarrierMeasurementTests(unittest.TestCase):
    def test_demodulator_reports_the_station_carrier_offset(self):
        for offset in (1_500, -2_200):
            with self.subTest(offset=offset):
                decoder = fm.Demodulator()
                for block in range(3):
                    t = (np.arange(fm.BLOCK_SAMPLES) + block * fm.BLOCK_SAMPLES) / fm.SAMPLE_RATE
                    phase = 2 * np.pi * (250_000 + offset) * t + 50_000 / 1000 * np.sin(2 * np.pi * 1000 * t)
                    decoder.process(iq_bytes(65 * np.exp(1j * phase)))
                self.assertAlmostEqual(decoder.carrier_hz, offset, delta=30)
        self.assertIsNone(fm.Demodulator().carrier_hz)


if __name__ == "__main__":
    unittest.main()
