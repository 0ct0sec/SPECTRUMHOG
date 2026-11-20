# SPDX-License-Identifier: GPL-3.0-or-later
"""Receiver profiles keep tuning, spectra and captures in the correct units."""
import contextlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock

import numpy as np

from hog.engine import Engine, State, configure_start, rx_clamp, rx_tunable, rx_window
from hog.proto import Capture, DeviceInfo, Spectrum
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class ProfileRadio:
    profile = AIOV2_PROFILE
    port_name = "RTL-SDR 0"
    bytes_in = 0

    def __init__(self):
        self.info = DeviceInfo(family="RTL-SDR", fwopt="librtlsdr", caps={"SWEEP", "SPECDB", "CAPT"},
                               limits={"gain": (0, 3, 1), "gain_values": [0, 140, 280, 490]})
        self.calls = []

    def open(self):
        return self.info

    def temperature(self):
        return None

    def gain_hardware(self):
        self.calls.append(("gain", None))

    def gain_manual(self, gain):
        self.calls.append(("gain", gain))

    def bandwidth(self, bandwidth):
        self.calls.append(("bandwidth", bandwidth))

    def set_freq(self, mhz):
        self.calls.append(("frequency", mhz))

    def close(self):
        self.calls.append(("close",))


def engine(profile=AIOV2_PROFILE):
    state = State(profile=profile)
    configure_start(state, profile.default_band, "PANO")
    result = Engine(lambda: None, state, threading.Lock())
    return result


class ProfileControlsTests(unittest.TestCase):
    def test_c5_defaults_remain_the_existing_tuning_windows(self):
        state = State()
        self.assertIs(state.profile, C5_PROFILE)
        self.assertTrue(rx_tunable(2437))
        self.assertFalse(rx_tunable(98))
        self.assertEqual(rx_clamp(2731, 1), 4790)
        self.assertEqual(rx_window(4000), (4790, 5990))

    def test_aiov2_startup_and_receiver_edges(self):
        eng = engine()
        self.assertEqual((eng.state.band, eng.state.centre_mhz), ("fm", 98))
        self.assertEqual((eng.state.pano_f0, eng.state.pano_f1), (88, 108))
        for freq in (0.1, 28.8, 98.125, 1740):
            self.assertTrue(rx_tunable(freq, AIOV2_PROFILE.rx_windows))
        for freq in (0.099, 1740.001, float("nan"), float("inf")):
            self.assertFalse(rx_tunable(freq, AIOV2_PROFILE.rx_windows))
        configure_start(eng.state, "ism", "LIVE")
        self.assertEqual(eng.state.centre_mhz, 866.5)
        eng._apply("control", ("END",))
        self.assertEqual(eng.state.centre_mhz, 1740)
        eng._apply("control", ("RIGHT",))
        self.assertEqual(eng.state.centre_mhz, 1740)
        eng._apply("control", ("HOME",))
        self.assertEqual(eng.state.centre_mhz, 0.1)

    def test_fractional_tuning_and_buffered_steps_do_not_round_to_mhz(self):
        eng = engine()
        eng._apply("tune", (98.125,))
        self.assertEqual(eng.state.centre_mhz, 98.125)
        for key in ("RIGHT", "RIGHT"):
            eng.post("control", key)
        eng._drain_cmds()
        self.assertEqual(eng.state.centre_mhz, 98.145)
        eng._apply("mode", ("LIVE",))
        eng._apply("control", ("PGDN",))
        self.assertEqual(eng.state.centre_mhz, 118.145)
        eng._apply("mode", ("PANO",))
        eng._apply("tune", (433.92,))
        self.assertEqual((eng.state.band, eng.state.centre_mhz), ("70cm", 433.92))
        eng._apply("tune", (50.125,))
        self.assertEqual((eng.state.mode, eng.state.centre_mhz), ("LIVE", 50.125))
        for value in (float("nan"), float("inf"), -1, 2400):
            eng._apply("tune", (value,))
            self.assertEqual(eng.state.centre_mhz, 50.125)

    def test_band_cycles_resolve_after_preceding_commands(self):
        eng = engine()
        eng._apply("tune", (98.125,))
        eng.post("band_next")
        eng.post("band_next")
        eng._drain_cmds()
        self.assertEqual(eng.state.band, "2m")
        self.assertEqual(eng.state.centre_mhz, 146)
        eng._apply("band", ("fm",))
        self.assertEqual(eng.state.centre_mhz, 98.125)

    def test_panorama_entry_restores_cursor_from_outside_the_selected_band(self):
        for mode, frequency in (("LIVE", 50.125), ("AM", 121.5),
                                ("NFM", 149.9), ("ADSB", 1090)):
            with self.subTest(mode=mode):
                eng = engine()
                eng.state.band_mhz["fm"] = 99.4
                eng.state.mode, eng.state.centre_mhz = mode, frequency
                self.assertTrue(eng._apply("mode", ("PANO",)))
                self.assertEqual((eng.state.mode, eng.state.centre_mhz), ("PANO", 99.4))

    def test_audio_exit_to_same_band_reports_change_and_restores_cursor(self):
        eng = engine()
        eng.state.mode, eng.state.centre_mhz = "NFM", 149.9
        eng.state.band_mhz["fm"] = 99.4
        self.assertTrue(eng._apply("band", ("fm",)))
        self.assertEqual((eng.state.mode, eng.state.centre_mhz), ("PANO", 99.4))

    def test_panorama_cursor_restore_discards_the_previous_live_tuning_grid(self):
        eng = engine()
        eng.state.mode, eng.state.centre_mhz = "LIVE", 50.125
        eng.state.live = eng.state.live_peak = np.full(1024, -40.0)
        eng.state.live_measurement = object()
        eng._apply("mode", ("PANO",))
        eng._apply("mode", ("LIVE",))
        self.assertEqual(eng.state.centre_mhz, 98.0)
        self.assertIsNone(eng.state.live)
        self.assertIsNone(eng.state.live_peak)
        self.assertIsNone(eng.state.live_measurement)

    def test_audio_exit_to_another_band_preserves_frequency_inside_destination(self):
        eng = engine()
        eng.state.mode, eng.state.centre_mhz = "AM", 121.5
        eng._apply("band", ("air",))
        self.assertEqual((eng.state.mode, eng.state.band, eng.state.centre_mhz),
                         ("PANO", "air", 121.5))

    def test_rate_and_mode_cycles_use_only_supported_choices(self):
        eng = engine()
        rates = []
        modes = []
        for _ in range(3):
            eng._apply("control", ("r",))
            rates.append(eng.state.rate)
        for _ in range(2):
            eng._apply("control", ("TAB",))
            modes.append(eng.state.mode)
        self.assertEqual(rates, [1, 2, 0])
        self.assertEqual(modes, ["LIVE", "PANO"])

    def test_unavailable_actions_leave_settings_and_radio_untouched(self):
        eng = engine()
        eng.radio = Mock()
        eng.state.connected = True
        for cmd, args in (("mode", ("BLE",)), ("mode", ("WIFI",)), ("mode", ("TETRA",)), ("vtx_open", ()),
                          ("continuous", (True,)), ("bandwidth", (11,)), ("rate", (3,)),
                          ("band", ("5",)), ("survey_control", ("b",)), ("ble_channel", (38,))):
            with self.subTest(cmd=cmd, args=args):
                self.assertFalse(eng._apply(cmd, args))
                self.assertEqual(eng.state.mode, "PANO")
                self.assertEqual(eng.state.band, "fm")
                self.assertEqual(eng.state.rate, 0)
                self.assertEqual(eng.state.bandwidth, 0)
                self.assertFalse(eng.state.continuous)
                self.assertTrue(eng.state.error)
                self.assertEqual(eng.radio.mock_calls, [])

    def test_connect_adopts_profile_before_restoring_supported_settings(self):
        radio = ProfileRadio()
        state = State(mode="BLE", gain=100, rate=5, bandwidth=40, continuous=True)
        eng = Engine(lambda: radio, state, threading.Lock())
        occupancy = state.occupancy
        state.occupancy.update("old", [(1, True)], 1)
        eng._connect()
        self.assertIs(state.profile, AIOV2_PROFILE)
        self.assertEqual((state.mode, state.band, state.centre_mhz), ("PANO", "fm", 98))
        self.assertEqual((state.rate, state.bandwidth, state.continuous), (0, 0, False))
        self.assertEqual(state.gain_values, (0, 140, 280, 490))
        self.assertEqual(radio.calls, [("gain", 3), ("bandwidth", 0)])
        self.assertIs(state.occupancy, occupancy)
        self.assertEqual(occupancy.count(), 0)
        state.mode = "LIVE"
        state.centre_mhz = 99.125
        state.gain = None
        eng._connect()
        self.assertEqual(state.centre_mhz, 99.125)
        eng._apply("control", ("g",))
        self.assertEqual(state.gain, 1)  # One gain-table step below the 28 dB default.

    def test_connect_replaces_confirmed_frequency_correction(self):
        radio = ProfileRadio()
        eng = Engine(lambda: radio, State(), threading.Lock())
        for correction in (-12, 0, 8, None, True, "12"):
            with self.subTest(correction=correction):
                radio.info.limits["ppm"] = correction
                eng._connect()
                self.assertEqual(eng.state.freq_correction_ppm,
                                 correction if type(correction) is int else None)
        radio.profile = C5_PROFILE
        radio.info.limits["ppm"] = 12
        eng._connect()
        self.assertIsNone(eng.state.freq_correction_ppm)


class ProfileAcquisitionTests(unittest.TestCase):
    def test_aio_fft_and_averaging_changes_start_a_new_noise_floor(self):
        for field, value, size in (("nfft", 256, 256), ("navg", 16, 1024)):
            with self.subTest(field=field):
                eng = engine()
                db = np.full(1024, -80.0)
                db[100:120] = -30
                self.assertEqual(eng._measure_spectrum(db, 97, 99, "snap", 1).floor_db, -80)
                setattr(eng.state, field, value)
                # Without reset, the quiet, higher floor would incorrectly
                # retain the baseline from the preceding FFT configuration.
                other = eng._measure_spectrum(np.full(size, -74.0), 97, 99, "snap", 2)
                self.assertEqual(other.floor_db, -74)

    def test_tuning_aio_to_another_span_starts_a_new_noise_floor(self):
        eng = engine()
        db = np.full(1024, -80.0)
        db[100:120] = -30
        first = eng._measure_spectrum(db, 97, 99, "snap", 1)
        self.assertEqual(first.floor_db, -80)
        filled = np.full(1024, -40.0)
        same = eng._measure_spectrum(filled, 97, 99, "snap", 2)
        self.assertEqual(same.floor_db, -80)
        other = eng._measure_spectrum(filled, 432, 434, "snap", 3)
        self.assertEqual(other.floor_db, -40)

    def test_live_axes_use_received_sample_rate_and_fractional_center(self):
        eng = engine()
        eng.state.mode = "LIVE"
        eng.state.centre_mhz = 99.125
        eng.state.rate = 1
        eng.radio = Mock()
        eng.radio.spec.return_value = Spectrum(99.125, 1024, 2_048_000, np.full(1024, -6000, dtype="<i2").tobytes())
        eng._live_once()
        eng.radio.set_freq.assert_called_once_with(99.125)
        self.assertAlmostEqual(eng.state.live_f0, 98.100)
        self.assertAlmostEqual(eng.state.live_f1, 100.148)
        self.assertEqual(eng.state.live_measurement.key[:3],
                         (eng.state.live_f0, eng.state.live_f1, "snap"))

    def test_panorama_tiles_are_uniform_mhz_despite_fractional_bin_width(self):
        eng = engine()
        configure_start(eng.state, "2m", "PANO")
        eng.radio = Mock()
        offset = (np.arange(512) - 256) * 2.4 / 512
        bins = np.rint(offset * 2000).astype("<i2").tobytes()
        eng.radio.sweep.return_value = [Spectrum(mhz, 512, 2_400_000, bins)
                                       for mhz in (144.5, 145.5, 146.5, 147.5)]
        eng._pano_once()
        self.assertEqual((eng.state.pano_f0, eng.state.pano_f1), (144, 148))
        self.assertEqual(len(eng.state.pano), 4 * 213)
        for segment in eng.state.pano.reshape(4, 213):
            self.assertAlmostEqual(segment[0], (0.5 / 213 - 0.5) * 20, places=2)
            self.assertAlmostEqual(segment[-1], (212.5 / 213 - 0.5) * 20, places=2)
        eng.radio.sweep.assert_called_once_with(144.5, 147.5, 1, 0, 512, 4)

    def test_capture_keeps_fractional_frequency_sample_rate_and_iq_description(self):
        eng = engine()
        eng.state.mode = "LIVE"
        eng.state.centre_mhz = 99.125
        eng.state.rate = 1
        eng.state.device = "AIO v2 RTL-SDR"
        eng.state.freq_correction_ppm = -12
        eng.radio = Mock()
        eng.radio.capture.return_value = Capture(2, 2_048_000, 99.125, b"\x80\x00\x00\x7f")
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            eng._capture(2)
            data = Path(eng.state.last_capture)
            self.assertIn("99.125MHz_2.048MSps", data.name)
            self.assertEqual(data.read_bytes(), b"\x80\x00\x00\x7f")
            meta = json.loads(data.with_suffix(".sigmf-meta").read_text())
        eng.radio.set_freq.assert_called_once_with(99.125)
        eng.radio.capture.assert_called_once_with(2, 1)
        self.assertEqual(meta["captures"][0]["core:frequency"], 99_125_000)
        self.assertEqual(meta["global"]["core:sample_rate"], 2_048_000)
        self.assertEqual(meta["global"]["core:datatype"], "ci8")
        self.assertIn("standard orientation", meta["global"]["core:description"])
        self.assertNotIn("negate Q", meta["global"]["core:description"])
        self.assertIn("Frequency correction: -12 ppm (librtlsdr).", meta["global"]["core:description"])
        self.assertIn("Timestamp clock: host UTC.", meta["global"]["core:description"])
        self.assertIn("GPS fix: unavailable.", meta["global"]["core:description"])
        self.assertNotIn("core:geolocation", meta["global"])

    def test_capture_records_a_fresh_gps_fix_without_changing_the_utc_stamp(self):
        eng = engine()
        eng.state.device = "AIO v2 RTL-SDR"
        eng.gps_status = lambda: type("Fix", (), {"lat": 52.229676, "lon": 21.012229, "mode": 3})()
        eng.radio = Mock()
        eng.radio.capture.return_value = Capture(2, 2_400_000, 7.1, b"\x00\x01\x02\x03")
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            eng._capture(2, 7.1, 0)
            meta = json.loads(Path(eng.state.last_capture).with_suffix(".sigmf-meta").read_text())
        self.assertEqual(meta["global"]["core:geolocation"],
                         {"type": "Point", "coordinates": [21.012229, 52.229676]})
        self.assertIn("latitude 52.229676, longitude 21.012229 (3D).", meta["global"]["core:description"])
        self.assertTrue(meta["captures"][0]["core:datetime"].endswith("Z"))


if __name__ == "__main__":
    unittest.main()


class LiveSnapshotPacingTests(unittest.TestCase):
    """A USB-local receiver answers a snapshot in milliseconds; the engine must
    not spin at hundreds of spectra per second for a twelve-frame display."""

    def _live_engine(self, profile, centre):
        eng = engine(profile)
        eng.state.mode = "LIVE"
        eng.state.centre_mhz = centre
        eng.radio = Mock()
        eng.radio.spec.return_value = Spectrum(centre, 1024, profile.rates[0],
                                               np.full(1024, -6000, dtype="<i2").tobytes())
        eng._drain_cmds = Mock(wraps=eng._drain_cmds)
        return eng

    def test_aiov2_snapshots_are_paced_while_queued_commands_still_apply(self):
        eng = self._live_engine(AIOV2_PROFILE, 99.125)
        eng.post("peak_hold", False)
        started = time.monotonic()
        eng._live_once()
        elapsed = time.monotonic() - started
        self.assertEqual(eng._drain_cmds.call_count, 1)
        block = eng._drain_cmds.call_args.args[0]
        self.assertGreater(block, 0.0)
        self.assertLessEqual(block, AIOV2_PROFILE.live_period_s)
        self.assertFalse(eng.state.peak_hold)
        self.assertLess(elapsed, 1.0)
        self.assertLessEqual(eng.state.frames_per_s, 1 / AIOV2_PROFILE.live_period_s + 1e-9)
        self.assertGreater(eng.state.frames_per_s, 1 / AIOV2_PROFILE.live_period_s - 1.0)
        self.assertIsNotNone(eng.state.live)

    def test_c5_snapshots_keep_the_receiver_round_trip_as_their_rate(self):
        eng = self._live_engine(C5_PROFILE, 2437)
        eng._live_once()
        eng._drain_cmds.assert_not_called()
        self.assertEqual(C5_PROFILE.live_period_s, 0.0)
        self.assertGreater(eng.state.frames_per_s, 1 / AIOV2_PROFILE.live_period_s)
