# SPDX-License-Identifier: GPL-3.0-or-later
"""Analog voice vectors, channel rejection and streaming gate behavior."""
import unittest

import numpy as np

from hog import fm, voice
from hog.proto import HogError


def iq_bytes(signal):
    return np.column_stack((signal.real, signal.imag)).round().clip(-128, 127).astype(np.int8).tobytes()


def tone_at(hz, n, offset=250_000, amplitude=40, t0=0):
    t = (np.arange(n) + t0) / fm.SAMPLE_RATE
    return amplitude * np.exp(2j * np.pi * (offset + hz) * t)


def peak_near(audio, hz):
    spectrum = np.abs(np.fft.rfft(audio))
    frequencies = np.fft.rfftfreq(len(audio), 1 / fm.AUDIO_RATE)
    return float(spectrum[np.argmin(np.abs(frequencies - hz))])


def transmission(mode, n, tone=1_000, offset=250_000, amplitude=65, modulation=0.5, t0=0):
    t = (np.arange(n) + t0) / fm.SAMPLE_RATE
    if mode == "AM":
        return amplitude * (1 + modulation * np.cos(2 * np.pi * tone * t)) * np.exp(2j * np.pi * offset * t)
    return amplitude * np.exp(1j * (2 * np.pi * offset * t + modulation * 2500 / tone * np.sin(2 * np.pi * tone * t)))


class VoiceDemodulatorTests(unittest.TestCase):
    def test_am_and_nfm_recover_voice_tone_at_48khz(self):
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                decoder = voice.Demodulator(mode)
                audio = decoder.process(iq_bytes(transmission(mode, fm.BLOCK_SAMPLES * 3)))
                self.assertEqual(audio.dtype, np.float32)
                self.assertEqual(len(audio), 14_400)
                settled = audio[4800:]
                frequency = np.fft.rfftfreq(len(settled), 1 / fm.AUDIO_RATE)[np.abs(np.fft.rfft(settled)).argmax()]
                self.assertAlmostEqual(frequency, 1000, delta=5)
                self.assertGreater(np.std(settled), 0.2)
                self.assertLess(np.std(settled), 0.45)
                self.assertTrue(decoder.squelch_open)
                self.assertGreater(decoder.snr_db, 25)

    def test_chunk_boundaries_preserve_filters_demodulation_and_squelch(self):
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                raw = iq_bytes(transmission(mode, fm.BLOCK_SAMPLES + 421, tone=1700))
                whole = voice.Demodulator(mode).process(raw)
                decoder = voice.Demodulator(mode)
                boundaries = (0, 1, 113, 29001, 40000, 240017, len(raw) // 2)
                pieces = [decoder.process(raw[2 * lo:2 * hi]) for lo, hi in zip(boundaries, boundaries[1:])]
                np.testing.assert_allclose(np.concatenate(pieces), whole, atol=2e-6)

    def test_tone_audio_contains_only_samples_produced_by_the_current_chunk(self):
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                raw = iq_bytes(transmission(mode, 2000))
                whole = voice.Demodulator(mode)
                whole.process(raw)
                decoder = voice.Demodulator(mode)
                boundaries = (0, 1, 1, 2, 10, 11, 49, 50, 51, 2000, 2000)
                tones = []
                for lo, hi in zip(boundaries, boundaries[1:]):
                    decoder.process(raw[2 * lo:2 * hi])
                    tones.append(decoder.tone_audio.copy())
                np.testing.assert_allclose(np.concatenate(tones), whole.tone_audio, atol=2e-6)

    def test_strong_neighbor_does_not_replace_wanted_voice(self):
        n = fm.BLOCK_SAMPLES * 3
        for mode in ("AM", "NFM"):
            for direction in (-1, 1):
                with self.subTest(mode=mode, direction=direction):
                    wanted = transmission(mode, n, tone=1000, amplitude=8)
                    neighbor = transmission(mode, n, tone=2000, amplitude=70, offset=250_000 + direction * 12_500)
                    audio = voice.Demodulator(mode, squelch_db=0).process(iq_bytes(wanted + neighbor))[4800:]
                    spectrum = np.abs(np.fft.rfft(audio))
                    frequencies = np.fft.rfftfreq(len(audio), 1 / fm.AUDIO_RATE)
                    wanted_level = spectrum[np.argmin(abs(frequencies - 1000))]
                    neighbor_level = spectrum[np.argmin(abs(frequencies - 2000))]
                    self.assertGreater(wanted_level, neighbor_level * 15)

    def test_noise_gate_closes_and_monitor_bypasses_it(self):
        rng = np.random.default_rng(25)
        raw = rng.normal(0, 20, fm.BLOCK_SAMPLES * 2).round().clip(-128, 127).astype(np.int8).tobytes()
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                decoder = voice.Demodulator(mode)
                for _ in range(4):
                    closed = decoder.process(raw)
                self.assertFalse(decoder.squelch_open)
                self.assertLess(decoder.snr_db, 3)
                np.testing.assert_array_equal(closed, np.zeros(len(closed)))
                monitored = decoder.process(raw, squelch_db=0)
                self.assertTrue(decoder.squelch_open)
                self.assertGreater(np.std(monitored), 0.01)

    def test_one_occupied_noise_reference_does_not_silence_wanted_voice(self):
        n = fm.BLOCK_SAMPLES * 3
        for mode in ("AM", "NFM"):
            for direction in (-1, 1):
                with self.subTest(mode=mode, direction=direction):
                    wanted = transmission(mode, n, amplitude=8)
                    neighbor = transmission(mode, n, amplitude=70, tone=2000,
                                            offset=250_000 + direction * 40_000)
                    decoder = voice.Demodulator(mode)
                    audio = decoder.process(iq_bytes(wanted + neighbor))[4800:]
                    self.assertTrue(decoder.squelch_open)
                    self.assertGreater(decoder.snr_db, 25)
                    self.assertGreater(np.std(audio), 0.2)
                    spectrum = np.abs(np.fft.rfft(audio))
                    frequency = np.fft.rfftfreq(len(audio), 1 / fm.AUDIO_RATE)[spectrum.argmax()]
                    self.assertAlmostEqual(frequency, 1000, delta=5)

    def test_noise_reference_interference_alone_does_not_open_squelch(self):
        n = fm.BLOCK_SAMPLES * 3
        rng = np.random.default_rng(34)
        noise = rng.normal(0, 2, n) + 1j * rng.normal(0, 2, n)
        for mode in ("AM", "NFM"):
            for direction in (-1, 1):
                with self.subTest(mode=mode, direction=direction):
                    neighbor = transmission(mode, n, amplitude=70, tone=2000,
                                            offset=250_000 + direction * 40_000)
                    decoder = voice.Demodulator(mode)
                    audio = decoder.process(iq_bytes(noise + neighbor))
                    self.assertFalse(decoder.squelch_open)
                    self.assertLess(decoder.snr_db, 3)
                    np.testing.assert_array_equal(audio, np.zeros(len(audio)))

    def test_reference_selection_survives_uneven_chunks_and_neighbor_changes(self):
        # Leave each side quiet long enough for its power estimate to settle
        # after the interferer moves; both estimates are high at the switch.
        n = fm.BLOCK_SAMPLES * 2
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                wanted = transmission(mode, n, amplitude=8)
                raw = b"".join(iq_bytes(wanted + transmission(
                    mode, n, amplitude=70, tone=2000, offset=250_000 + direction * 40_000))
                    for direction in (-1, 1, -1))
                whole = voice.Demodulator(mode).process(raw)
                decoder = voice.Demodulator(mode)
                boundaries = (0, 1, 29001, 240017, 490001, len(raw) // 2)
                pieces = [decoder.process(raw[2 * lo:2 * hi]) for lo, hi in zip(boundaries, boundaries[1:])]
                np.testing.assert_allclose(np.concatenate(pieces), whole, atol=2e-6)
                self.assertTrue(decoder.squelch_open)

    def test_noise_does_not_open_squelch_during_stream_startup(self):
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                raw = np.random.default_rng(3).normal(0, 20, fm.BLOCK_SAMPLES * 2)
                raw = raw.round().clip(-128, 127).astype(np.int8).tobytes()
                decoder = voice.Demodulator(mode)
                audio = decoder.process(raw)
                self.assertFalse(decoder.squelch_open)
                np.testing.assert_array_equal(audio, np.zeros(len(audio)))

                # Explicit monitoring should not wait for a signal estimate.
                monitor = voice.Demodulator(mode, squelch_db=0)
                monitored = monitor.process(raw)
                self.assertTrue(monitor.squelch_open)
                self.assertGreater(np.std(monitored[:voice.AUDIO_RATE // 50]), 0.01)

    def test_carrier_arrival_does_not_release_the_preceding_noise(self):
        n = fm.BLOCK_SAMPLES
        rng = np.random.default_rng(4)
        noise = rng.normal(0, 10, n) + 1j * rng.normal(0, 10, n)
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                decoder = voice.Demodulator(mode)
                decoder.process(iq_bytes(noise))
                self.assertFalse(decoder.squelch_open)
                carrier = transmission(mode, n, amplitude=60, modulation=0)
                audio = decoder.process(iq_bytes(carrier + noise))
                self.assertTrue(decoder.squelch_open)
                # A strong carrier with no speech should not expose a burst
                # of the normalized noise queued in the 5 ms speech FIR.
                self.assertLess(np.max(np.abs(audio[:960])), 0.12)
                self.assertLess(np.std(audio[:960]), 0.03)

                # A short first syllable directly after quiet must survive
                # the gate without clipping while AM gain settles.
                decoder = voice.Demodulator(mode)
                decoder.process(iq_bytes(noise))
                burst_samples = round(fm.SAMPLE_RATE * 0.04)
                speech = transmission(mode, burst_samples, amplitude=60, modulation=0.5)
                audio = decoder.process(iq_bytes(speech + noise[:burst_samples]))
                self.assertLess(np.max(np.abs(audio)), 0.98)
                self.assertGreater(np.std(audio[480:]), 0.2)
                spectrum = np.abs(np.fft.rfft(audio[480:]))
                frequency = np.fft.rfftfreq(len(audio[480:]), 1 / fm.AUDIO_RATE)[spectrum.argmax()]
                self.assertAlmostEqual(frequency, 1000, delta=15)

    def test_gate_delay_preserves_burst_edges_across_tiny_chunks(self):
        n = fm.BLOCK_SAMPLES
        rng = np.random.default_rng(4)
        noise = rng.normal(0, 10, n) + 1j * rng.normal(0, 10, n)
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                raw = (iq_bytes(noise)
                       + iq_bytes(transmission(mode, n, amplitude=60) + noise)
                       + iq_bytes(noise) * 3)
                whole = voice.Demodulator(mode)
                expected = whole.process(raw)
                decoder = voice.Demodulator(mode)
                # Split while the arriving carrier opens the gate, using
                # pieces shorter than both a decimator step and the delay.
                boundaries = (0, n, n + 1, n + 2, n + 113, n + 7001, n + 14003,
                              2 * n, 2 * n + 1, 2 * n + 2, 3 * n + 17, len(raw) // 2)
                pieces = []
                for lo, hi in zip(boundaries, boundaries[1:]):
                    pieces.append(decoder.process(raw[2 * lo:2 * hi]))
                    self.assertEqual(len(decoder.process(b"")), 0)
                np.testing.assert_allclose(np.concatenate(pieces), expected, atol=2e-6)
                self.assertEqual(decoder.squelch_closed_samples, whole.squelch_closed_samples)
                self.assertFalse(decoder.squelch_open)

    def test_gate_closes_after_a_transmission_ends(self):
        decoder = voice.Demodulator("NFM")
        decoder.process(iq_bytes(transmission("NFM", fm.BLOCK_SAMPLES * 2)))
        self.assertTrue(decoder.squelch_open)
        for _ in range(8):
            audio = decoder.process(bytes(fm.BLOCK_SAMPLES * 2))
        self.assertFalse(decoder.squelch_open)
        np.testing.assert_array_equal(audio, np.zeros(len(audio)))

    def test_closed_sample_count_excludes_startup_and_empty_input(self):
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                decoder = voice.Demodulator(mode)
                self.assertEqual(decoder.squelch_closed_samples, 0)
                # Two 10 ms chunks exhaust settling without confirming quiet.
                for _ in range(2):
                    decoder.process(bytes(2 * fm.SAMPLE_RATE // 100))
                    self.assertEqual(decoder.squelch_closed_samples, 0)
                decoder.process(bytes(2 * fm.SAMPLE_RATE // voice.AUDIO_RATE))
                self.assertEqual(decoder.squelch_closed_samples, 1)
                decoder.process(b"")
                self.assertEqual(decoder.squelch_closed_samples, 1)
                decoder.process(bytes(2 * fm.BLOCK_SAMPLES))
                self.assertEqual(decoder.squelch_closed_samples, 4801)
                self.assertFalse(decoder.squelch_open)

    def test_closed_sample_count_resets_for_monitor_and_waits_for_hold(self):
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                decoder = voice.Demodulator(mode)
                silence = bytes(2 * fm.BLOCK_SAMPLES)
                decoder.process(silence)
                self.assertEqual(decoder.squelch_closed_samples, 3840)
                decoder.process(silence, squelch_db=0)
                self.assertTrue(decoder.squelch_open)
                self.assertEqual(decoder.squelch_closed_samples, 0)
                decoder.process(silence, squelch_db=8)
                # The last monitored sample holds the gate open for 100 ms.
                self.assertTrue(decoder.squelch_open)
                self.assertEqual(decoder.squelch_closed_samples, 0)
                decoder.process(bytes(2 * fm.SAMPLE_RATE // voice.AUDIO_RATE))
                self.assertFalse(decoder.squelch_open)
                self.assertEqual(decoder.squelch_closed_samples, 1)
                # Count closure within the chunk, after the hold expires.
                decoder.process(silence, squelch_db=0)
                decoder.process(silence * 2, squelch_db=8)
                self.assertEqual(decoder.squelch_closed_samples, 4800)

    def test_closed_sample_count_survives_chunk_boundaries_and_transmissions(self):
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                silence = bytes(2 * fm.BLOCK_SAMPLES)
                signal = iq_bytes(transmission(mode, fm.BLOCK_SAMPLES))
                raw = silence + signal + silence * 8
                whole = voice.Demodulator(mode)
                expected = whole.process(raw)
                decoder = voice.Demodulator(mode)
                boundaries = (0, 1, 29001, 240000, 480000, 1000017, len(raw) // 2)
                pieces = []
                for lo, hi in zip(boundaries, boundaries[1:]):
                    pieces.append(decoder.process(raw[2 * lo:2 * hi]))
                    if hi == 240000:
                        self.assertEqual(decoder.squelch_closed_samples, 3840)
                    elif hi == 480000:
                        self.assertTrue(decoder.squelch_open)
                        self.assertEqual(decoder.squelch_closed_samples, 0)
                self.assertGreater(whole.squelch_closed_samples, 0)
                self.assertLess(whole.squelch_closed_samples, voice.AUDIO_RATE * 0.8)
                self.assertEqual(decoder.squelch_closed_samples, whole.squelch_closed_samples)
                np.testing.assert_allclose(np.concatenate(pieces), expected, atol=2e-6)

    def test_positive_squelch_can_close_after_monitoring_noise(self):
        rng = np.random.default_rng(25)
        raw = rng.normal(0, 20, fm.BLOCK_SAMPLES * 2).round().clip(-128, 127).astype(np.int8).tobytes()
        for mode in ("AM", "NFM"):
            for threshold in (1, 2, 3):
                with self.subTest(mode=mode, threshold=threshold):
                    decoder = voice.Demodulator(mode, squelch_db=0)
                    decoder.process(raw)
                    self.assertTrue(decoder.squelch_open)
                    for _ in range(10):
                        audio = decoder.process(raw, squelch_db=threshold)
                    self.assertLess(decoder.snr_db, threshold)
                    self.assertFalse(decoder.squelch_open)
                    np.testing.assert_array_equal(audio, np.zeros(len(audio)))

    def test_speech_filter_rejects_subaudible_tone(self):
        for mode in ("AM", "NFM"):
            with self.subTest(mode=mode):
                voice_audio = voice.Demodulator(mode, squelch_db=0).process(
                    iq_bytes(transmission(mode, fm.BLOCK_SAMPLES * 3)))[4800:]
                low_audio = voice.Demodulator(mode, squelch_db=0).process(
                    iq_bytes(transmission(mode, fm.BLOCK_SAMPLES * 3, tone=70)))[4800:]
                self.assertLess(np.std(low_audio), np.std(voice_audio) * 0.05)

    def test_empty_silence_and_invalid_input(self):
        for mode in ("AM", "NFM"):
            decoder = voice.Demodulator(mode)
            self.assertEqual(len(decoder.process(b"")), 0)
            np.testing.assert_array_equal(decoder.process(bytes(fm.BLOCK_SAMPLES * 2)), np.zeros(4800))
            with self.assertRaises(HogError):
                decoder.process(b"x")
            with self.assertRaises(HogError):
                decoder.process(b"", squelch_db=float("nan"))
        for options in ({"mode": "FM"}, {"rate_hz": 1_024_000}, {"offset_hz": float("nan")},
                        {"offset_hz": 1_190_000}, {"squelch_db": float("inf")}):
            with self.subTest(options=options), self.assertRaises(HogError):
                voice.Demodulator(**options)



class FrequencyCorrectionTests(unittest.TestCase):
    def test_afc_follows_an_offset_carrier_and_reports_its_position(self):
        n = fm.BLOCK_SAMPLES
        for mode, offset in (("AM", 700), ("AM", -1200), ("NFM", 700), ("NFM", -1200)):
            with self.subTest(mode=mode, offset=offset):
                decoder = voice.Demodulator(mode, afc=True)
                for block in range(14):
                    t = (np.arange(n) + block * n) / fm.SAMPLE_RATE
                    if mode == "AM":
                        signal = 40 * (1 + 0.5 * np.cos(2 * np.pi * 1000 * t))
                        signal = signal * np.exp(2j * np.pi * (250_000 + offset) * t)
                    else:
                        signal = 40 * np.exp(1j * (2 * np.pi * (250_000 + offset) * t
                                                   + 0.5 * 2500 / 1000 * np.sin(2 * np.pi * 1000 * t)))
                    audio = decoder.process(iq_bytes(signal))
                self.assertAlmostEqual(decoder.carrier_hz, offset, delta=25)
                self.assertAlmostEqual(decoder.afc_hz, offset, delta=abs(offset) * 0.12)
                self.assertTrue(decoder.squelch_open)
                frequency = np.fft.rfftfreq(len(audio), 1 / fm.AUDIO_RATE)[np.abs(np.fft.rfft(audio)).argmax()]
                self.assertAlmostEqual(frequency, 1000, delta=5)

    def test_measurement_without_tracking_leaves_the_mixer_alone(self):
        decoder = voice.Demodulator("AM")
        raw = iq_bytes(transmission("AM", fm.BLOCK_SAMPLES * 2, offset=250_700))
        decoder.process(raw)
        self.assertAlmostEqual(decoder.carrier_hz, 700, delta=25)
        self.assertEqual(decoder.afc_hz, 0.0)
        self.assertFalse(decoder.afc)

    def test_noise_and_out_of_channel_carriers_report_no_carrier(self):
        rng = np.random.default_rng(7)
        raw = rng.normal(0, 20, fm.BLOCK_SAMPLES * 2).round().clip(-128, 127).astype(np.int8).tobytes()
        decoder = voice.Demodulator("AM", afc=True)
        for _ in range(3):
            decoder.process(raw)
        self.assertIsNone(decoder.carrier_hz)
        self.assertEqual(decoder.afc_hz, 0.0)
        decoder = voice.Demodulator("AM", afc=True)
        for block in range(3):
            decoder.process(iq_bytes(transmission("AM", fm.BLOCK_SAMPLES, offset=250_000 + 12_500)))
        self.assertIsNone(decoder.carrier_hz)
        self.assertEqual(decoder.afc_hz, 0.0)

    def test_tracking_stays_inside_its_window_around_the_starting_offset(self):
        n = fm.BLOCK_SAMPLES
        decoder = voice.Demodulator("AM", afc=True, afc_hz=2000.0)
        for block in range(20):
            t = (np.arange(n) + block * n) / fm.SAMPLE_RATE
            signal = 40 * (1 + 0.5 * np.cos(2 * np.pi * 1000 * t)) * np.exp(2j * np.pi * (250_000 + 4600) * t)
            decoder.process(iq_bytes(signal))
        self.assertEqual(decoder.afc_hz, 2000.0 + voice.AFC_LIMIT_HZ["AM"])
        with self.assertRaises(HogError):
            voice.Demodulator("AM", afc_hz=1_000_000.0)
        with self.assertRaises(HogError):
            voice.Demodulator("NFM", afc_hz=float("nan"))

    def test_learned_offset_receives_a_carrier_the_nominal_channel_would_miss(self):
        n = fm.BLOCK_SAMPLES
        rng = np.random.default_rng(41)
        raw = b"".join(iq_bytes(transmission("AM", n, offset=250_000 + 6_000, amplitude=40, t0=block * n)
                                + rng.normal(0, 2, n) + 1j * rng.normal(0, 2, n))
                       for block in range(3))
        nominal = voice.Demodulator("AM")
        nominal.process(raw)
        self.assertFalse(nominal.squelch_open)
        learned = voice.Demodulator("AM", afc_hz=6_000.0)
        audio = learned.process(raw)[9600:]
        self.assertTrue(learned.squelch_open)
        self.assertGreater(learned.snr_db, 25)
        self.assertAlmostEqual(learned.carrier_hz, 6_000, delta=25)
        frequency = np.fft.rfftfreq(len(audio), 1 / fm.AUDIO_RATE)[np.abs(np.fft.rfft(audio)).argmax()]
        self.assertAlmostEqual(frequency, 1000, delta=5)

    def test_large_learned_offsets_keep_noise_references_inside_the_passband(self):
        rng = np.random.default_rng(5)
        raw = rng.normal(0, 20, fm.BLOCK_SAMPLES * 6).round().clip(-128, 127).astype(np.int8).tobytes()
        for mode, speech_squelch in (("NFM", False), ("AM", False), ("AM", True)):
            for offset in (-90_000, -50_000, 50_000, 90_000):
                with self.subTest(mode=mode, speech=speech_squelch, offset=offset):
                    decoder = voice.Demodulator(mode, afc_hz=offset, afc=True,
                                                speech_squelch=speech_squelch)
                    audio = decoder.process(raw)
                    self.assertFalse(decoder.squelch_open)
                    self.assertLess(abs(decoder.snr_db), 2)
                    self.assertIsNone(decoder.carrier_hz)
                    self.assertEqual(decoder.afc_hz, offset)
                    np.testing.assert_array_equal(audio, 0)

    def test_large_receiver_error_is_removed_before_channel_filter_and_tracks_residual(self):
        # 99 ppm measured at 100 MHz becomes 172 kHz at the upper tuning
        # limit, beyond the old post-decimation correction and wide filter.
        n = fm.BLOCK_SAMPLES
        for mode, baseline in (("AM", 172_235.25), ("NFM", -172_235.25)):
            with self.subTest(mode=mode, baseline=baseline):
                offset = baseline + 700
                decoder = voice.Demodulator(mode, afc_hz=baseline, afc=True)
                for block in range(12):
                    signal = transmission(mode, n, offset=250_000 + offset, amplitude=40, t0=block * n)
                    audio = decoder.process(iq_bytes(signal))
                self.assertTrue(decoder.squelch_open)
                self.assertAlmostEqual(decoder.carrier_hz, offset, delta=25)
                self.assertAlmostEqual(decoder.afc_hz, offset, delta=50)
                frequency = np.fft.rfftfreq(len(audio), 1 / fm.AUDIO_RATE)[np.abs(np.fft.rfft(audio)).argmax()]
                self.assertAlmostEqual(frequency, 1000, delta=5)
                self.assertGreater(float(np.std(audio)), 0.1)


class SidebandTuningTests(unittest.TestCase):
    def test_steps_jump_the_hf_path_gap(self):
        from hog.engine import sideband_allowed, sideband_below_switch, sideband_move
        self.assertTrue(sideband_allowed(7.1))
        self.assertTrue(sideband_allowed(29.05))
        self.assertFalse(sideband_allowed(28.9))
        self.assertEqual(sideband_move(28.799, 0.001), 29.05)
        self.assertEqual(sideband_move(29.05, -0.1), sideband_below_switch())


class SidebandDemodulatorTests(unittest.TestCase):
    def test_usb_lsb_and_cw_keep_their_passband(self):
        n = fm.BLOCK_SAMPLES * 3
        cases = (("USB", 1_000, 1_000), ("LSB", -1_000, 1_000), ("CW", 0, voice.CW_PITCH_HZ))
        for mode, rf_hz, audio_hz in cases:
            with self.subTest(mode=mode):
                audio = voice.Demodulator(mode, squelch_db=0).process(iq_bytes(tone_at(rf_hz, n)))[4800:]
                frequency = np.fft.rfftfreq(len(audio), 1 / fm.AUDIO_RATE)[np.abs(np.fft.rfft(audio)).argmax()]
                self.assertAlmostEqual(frequency, audio_hz, delta=10)
                self.assertGreater(float(np.std(audio)), 0.05)
                self.assertLess(float(np.max(np.abs(audio))), 1.01)

    def test_opposite_sideband_is_rejected(self):
        n = fm.BLOCK_SAMPLES * 3
        for mode, wanted, rejected in (("USB", 1_000, -1_000), ("LSB", -1_000, 1_000)):
            with self.subTest(mode=mode):
                kept = voice.Demodulator(mode, squelch_db=0).process(iq_bytes(tone_at(wanted, n)))[4800:]
                lost = voice.Demodulator(mode, squelch_db=0).process(iq_bytes(tone_at(rejected, n)))[4800:]
                self.assertGreater(peak_near(kept, 1000), peak_near(lost, 1000) * 20)

    def test_sideband_squelch_opens_on_its_passband_and_stays_closed_otherwise(self):
        n = fm.BLOCK_SAMPLES * 2
        rng = np.random.default_rng(11)
        noise = rng.normal(0, 12, n * 2).round().clip(-128, 127).astype(np.int8).tobytes()
        for mode, hz in (("USB", 1_000), ("LSB", -1_000), ("CW", 0)):
            with self.subTest(mode=mode):
                decoder = voice.Demodulator(mode)
                for _ in range(2):
                    closed = decoder.process(noise)
                self.assertFalse(decoder.squelch_open)
                self.assertLess(decoder.snr_db, 3)
                np.testing.assert_array_equal(closed, 0)
                decoder.process(iq_bytes(tone_at(hz, n)))
                self.assertTrue(decoder.squelch_open)
                self.assertGreater(decoder.snr_db, 8)

    def test_sideband_keeps_a_fixed_offset_and_does_not_invent_a_carrier(self):
        decoder = voice.Demodulator("USB", afc=True, afc_hz=250)
        decoder.process(iq_bytes(tone_at(1_000, fm.BLOCK_SAMPLES * 2)))
        self.assertFalse(decoder.afc)
        self.assertEqual(decoder.afc_hz, 250)
        self.assertIsNone(decoder.carrier_hz)

    def test_sideband_chunks_match_one_continuous_filter(self):
        raw = iq_bytes(tone_at(1_000, fm.BLOCK_SAMPLES + 421))
        whole = voice.Demodulator("USB", squelch_db=0).process(raw)
        decoder = voice.Demodulator("USB", squelch_db=0)
        boundaries = (0, 1, 113, 29001, 40000, 240017, len(raw) // 2)
        pieces = [decoder.process(raw[2 * lo:2 * hi]) for lo, hi in zip(boundaries, boundaries[1:])]
        np.testing.assert_allclose(np.concatenate(pieces), whole, atol=2e-5)


if __name__ == "__main__":
    unittest.main()
