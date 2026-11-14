# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Video controls must preserve serial ownership and receiver restoration."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.engine import Engine, State
from hog.proto import Capture, HogError, HogTimeout, Spectrum, VfmBlock, VfmLine
from hog import video


class VtxEngineTests(unittest.TestCase):
    def engine(self, **state):
        settings = dict(connected=True, centre_mhz=5880, radio_caps=frozenset(("DEMODFM", "PARLIO")))
        settings.update(state)
        engine = Engine(lambda: None, State(**settings), threading.Lock())
        radio = Mock(bytes_in=0)
        db = np.full(512, -5000, dtype="<i2")
        db[260:280] = -2000
        radio.spec.return_value = Spectrum(5878, 512, 80_000_000, db.tobytes())
        radio.capture.return_value = Capture(2048, 20_000_000, 5878, bytes(4096))
        radio.vfm_iter.return_value = iter(())
        engine.radio = radio
        return engine

    def test_open_close_restores_mode_and_cursor_in_queue_order(self):
        e = self.engine(mode="BLE", centre_mhz=2437)
        e.post("vtx_open", 5880)
        e.post("vtx_channel", -1)
        e.post("vtx_close")
        e._drain_cmds()
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("BLE", 2437))
        self.assertFalse(e.state.vtx_scanning)
        self.assertIsNone(e.state.vtx_snapshot)
        e.radio.assert_not_called()
        self.assertEqual(e.radio.method_calls, [])

    def test_stream_uses_dump_offset_fixed_gain_and_restores_settings(self):
        e = self.engine(mode="VTX", bandwidth=16)
        e._vtx_round()
        e.radio.set_freq.assert_called_once_with(5878)
        e.radio.vfm_source.assert_called_once_with(0)
        e.radio.gain_manual.assert_called_once_with(60)
        e.radio.capture.assert_called_once_with(2048, 2)
        self.assertEqual(e.state.vtx_gain, 60)
        e.radio.vfm_start.assert_called_once_with(rate=2, px=256, D=1)
        e.radio.vfm_stop.assert_called_once()
        e.radio.gain_hardware.assert_called_once()
        self.assertEqual([c.args for c in e.radio.bandwidth.call_args_list], [(0,), (16,)])
        self.assertEqual(e.state.vtx_frequency, 5880)
        self.assertEqual(e.state.vtx_lo_mhz, 5878)
        self.assertEqual(e.state.vtx_level_db, -20)
        self.assertEqual(e.state.vtx_snr_db, 30)
        self.assertGreater(e.state.vtx_measured_at, 0)
        self.assertFalse(e._rx_dirty)
        self.assertFalse(e._streaming)

    def test_automatic_video_gain_backs_off_clipping_before_streaming(self):
        e = self.engine(mode="VTX")
        clipped = Capture(2048, 20_000_000, 5878, bytes((127, 128)) * 2048)
        quiet = e.radio.capture.return_value
        e.radio.capture.side_effect = [clipped, clipped, quiet]
        e._vtx_round()
        self.assertEqual([c.args for c in e.radio.gain_manual.call_args_list],
                         [(60,), (50,), (40,)])
        self.assertEqual(e.state.vtx_gain, 40)
        self.assertEqual(e.radio.capture.call_count, 3)
        self.assertEqual(e.state.vtx_level_db, -20)
        e.radio.gain_hardware.assert_called_once()
        e.radio.vfm_start.assert_called_once()

    def test_automatic_video_gain_respects_floor_and_step(self):
        e = self.engine(mode="VTX", gain_range=(7, 31, 3))
        e.radio.capture.return_value = Capture(2048, 20_000_000, 5878, bytes((127, 128)) * 2048)
        e._vtx_round()
        self.assertEqual([c.args for c in e.radio.gain_manual.call_args_list],
                         [(31,), (19,), (7,)])
        self.assertEqual(e.state.vtx_gain, 7)
        self.assertEqual(e.radio.capture.call_count, 2)
        e.radio.vfm_start.assert_called_once()

    def test_automatic_video_gain_leaves_headroom_before_hard_clipping(self):
        e = self.engine(mode="VTX")
        e.radio.capture.side_effect = [
            Capture(2048, 20_000_000, 5878, bytes((110, 146)) * 2048),
            Capture(2048, 20_000_000, 5878, bytes((80, 176)) * 2048),
        ]
        e._vtx_round()
        self.assertEqual([c.args for c in e.radio.gain_manual.call_args_list], [(60,), (50,)])
        self.assertEqual(e.state.vtx_gain, 50)

    def test_manual_video_gain_skips_automatic_measurements(self):
        e = self.engine(mode="VTX", gain=35)
        e._vtx_round()
        e.radio.capture.assert_not_called()
        self.assertEqual(e.state.vtx_gain, 35)
        self.assertEqual([c.args for c in e.radio.gain_manual.call_args_list], [(35,), (35,)])

    def test_close_during_video_gain_measurement_prevents_stream_start(self):
        e = self.engine(mode="VTX")
        quiet = e.radio.capture.return_value
        def capture(*args):
            e.post("vtx_close")
            return quiet
        e.radio.capture.side_effect = capture
        e._vtx_round()
        e.radio.vfm_start.assert_not_called()
        e.radio.vfm_stop.assert_not_called()
        e.radio.gain_hardware.assert_called_once()
        self.assertFalse(e._rx_dirty)

    def test_video_gain_capture_failure_defers_restoration_until_resync(self):
        e = self.engine(mode="VTX", bandwidth=16)
        e.radio.capture.side_effect = HogTimeout("missing capture payload")
        with self.assertRaises(HogTimeout):
            e._vtx_round()
        e.radio.vfm_start.assert_not_called()
        e.radio.vfm_stop.assert_not_called()
        self.assertTrue(e._rx_dirty)
        e._apply_deferred()
        e.radio.gain_hardware.assert_called_once()
        self.assertFalse(e._rx_dirty)

    def test_selected_width_reaches_firmware_and_native_picture_without_resampling(self):
        for width in (96, 192, 256):
            with self.subTest(width=width):
                e = self.engine(mode="VTX", vtx_width=width)
                pixels = bytes(range(width))
                lines = tuple(VfmLine(23 + i, 9, 2, 160000 + i * 1024, pixels) for i in range(24))
                e.radio.vfm_iter.return_value = iter((VfmBlock(0, 12000, width, 0, -1000, 0, 3, lines),))
                e._vtx_round()
                e.radio.vfm_start.assert_called_once_with(rate=2, px=width, D=1)
                snapshot = e.state.vtx_snapshot
                self.assertTrue(snapshot.locked)
                self.assertEqual(snapshot.native_image.shape, (576, width))
                self.assertEqual(snapshot.native_rows.sum(), 24)
                np.testing.assert_array_equal(snapshot.native_image[0], snapshot.image[0])
                self.assertFalse(snapshot.native_image[1::2].any())
                e.radio.vfm_stop.assert_called_once()

    def test_selected_width_survives_video_scan_and_reopen(self):
        e = self.engine(mode="LIVE", vtx_width=192)
        e._apply("vtx_open", (5880,))
        e._apply("vtx_scan", ())
        e._vtx_round()
        e.radio.vfm_start.assert_called_with(rate=2, px=192, D=1)
        e._apply("vtx_close", ())
        e._apply("vtx_open", (5860,))
        e._vtx_round()
        self.assertEqual(e.state.vtx_width, 192)
        self.assertEqual(e.radio.vfm_start.call_count, 2)
        e.radio.vfm_start.assert_called_with(rate=2, px=192, D=1)

    def test_stop_failure_leaves_receiver_restoration_for_resync(self):
        e = self.engine(mode="VTX", gain=42, bandwidth=16)
        e.radio.vfm_stop.side_effect = HogTimeout("missing END VFM")
        with self.assertRaises(HogTimeout):
            e._vtx_round()
        self.assertTrue(e._rx_dirty)
        self.assertFalse(e._streaming)
        self.assertEqual([c.args for c in e.radio.bandwidth.call_args_list], [(0,)])
        e._apply_deferred()
        self.assertEqual(e.radio.gain_manual.call_args.args, (42,))
        self.assertEqual(e.radio.bandwidth.call_args.args, (16,))

    def test_noise_estimate_excludes_attenuated_outer_passband(self):
        e = self.engine(mode="VTX")
        db = np.full(512, -10000, dtype="<i2")
        db[128:384] = -5000
        db[260:280] = -2000
        e.radio.spec.return_value = Spectrum(5878, 512, 80_000_000, db.tobytes())
        e._vtx_round()
        self.assertEqual(e.state.vtx_snr_db, 30)

    def test_lo_offset_stays_in_the_carriers_receiver_window(self):
        for carrier in (2130, 2131, 4790, 4791):
            with self.subTest(carrier=carrier):
                e = self.engine(mode="VTX", centre_mhz=carrier)
                e._vtx_round()
                expected = 2130 if carrier < 3000 else 4790
                e.radio.set_freq.assert_called_once_with(expected)
                self.assertEqual(e.state.vtx_lo_mhz, expected)

    def test_ambiguous_start_is_stopped_and_temporary_settings_remain_dirty(self):
        e = self.engine(mode="VTX")
        e.radio.vfm_start.side_effect = HogTimeout("startup")
        with self.assertRaises(HogTimeout):
            e._vtx_round()
        e.radio.vfm_stop.assert_called_once()
        self.assertTrue(e._rx_dirty)

    def test_unsupported_firmware_waits_for_controls_without_radio_commands(self):
        e = self.engine(mode="VTX", radio_caps=frozenset())
        e._wait = Mock()
        e._apply("vtx_scan", ())
        e._vtx_round()
        self.assertIn("no DEMODFM", e.state.vtx_status)
        self.assertFalse(e.state.vtx_scanning)
        self.assertEqual((e.state.vtx_scan_position, e.state.vtx_scan_total), (0, 0))
        self.assertEqual(e.radio.method_calls, [])
        e._wait.assert_called_once()

    def test_quiet_receiver_can_close_and_restore_without_any_video_lines(self):
        e = self.engine(mode="PANO", centre_mhz=5500)
        e._apply("vtx_open", (5880,))

        def quiet(timeout, on_idle):
            e.post("vtx_close")
            self.assertTrue(on_idle())
            return iter(())

        e.radio.vfm_iter.side_effect = quiet
        e._vtx_round()
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("PANO", 5500))
        self.assertIsNone(e.state.vtx_snapshot)
        e.radio.vfm_stop.assert_called_once()

    def test_gain_queued_during_snapshot_restarts_before_stream_start(self):
        e = self.engine(mode="VTX")
        spectrum = e.radio.spec.return_value

        def snapshot(*args):
            e.post("control", "G")
            return spectrum

        e.radio.spec.side_effect = snapshot
        e._vtx_round()
        self.assertEqual(e.state.gain, 62)
        e.radio.vfm_start.assert_not_called()
        self.assertEqual(e.radio.gain_manual.call_args.args, (62,))

    def test_scan_advances_after_quiet_dwell_and_clears_old_evidence(self):
        e = self.engine(mode="VTX")
        e._apply("vtx_scan", ())
        self.assertEqual(e.state.centre_mhz, video.CHANNELS[0][0])

        def quiet(timeout, on_idle):
            with patch("hog.engine.time.monotonic", return_value=e.state.vtx_started_at + 0.9):
                self.assertTrue(on_idle())
            return iter(())

        e.radio.vfm_iter.side_effect = quiet
        e._vtx_round()
        self.assertEqual(e.state.centre_mhz, video.CHANNELS[1][0])
        self.assertTrue(e.state.vtx_scanning)
        self.assertIsNone(e.state.vtx_snapshot)
        self.assertIsNone(e.state.vtx_level_db)

    def test_seek_wraps_once_visits_each_preset_and_preserves_completion(self):
        e = self.engine(mode="VTX", centre_mhz=5880)
        e._apply("vtx_seek", ())
        self.assertEqual(e.state.centre_mhz, 5885)

        def quiet(timeout, on_idle):
            with patch("hog.engine.time.monotonic", return_value=e.state.vtx_started_at + 0.9):
                self.assertTrue(on_idle())
            return iter(())

        e.radio.vfm_iter.side_effect = quiet
        visited = []
        for position in range(1, len(video.CHANNELS) + 1):
            self.assertTrue(e.state.vtx_scanning)
            self.assertEqual((e.state.vtx_scan_position, e.state.vtx_scan_total), (position, 39))
            visited.append(e.state.centre_mhz)
            e._vtx_round()
        frequencies = [mhz for mhz, _ in video.CHANNELS]
        self.assertEqual(visited, [f for f in frequencies if f > 5880] + [f for f in frequencies if f <= 5880])
        self.assertFalse(e.state.vtx_scanning)
        self.assertEqual(e.state.centre_mhz, 5880)
        self.assertIn("scan complete", e.state.vtx_status)
        self.assertEqual((e.state.vtx_scan_position, e.state.vtx_scan_total), (39, 39))
        e.radio.vfm_iter.side_effect = None
        e.radio.vfm_iter.return_value = iter(())
        e._vtx_round()
        self.assertEqual(e.state.centre_mhz, 5880)
        self.assertIn("scan complete", e.state.vtx_status)
        e._apply("tune", (5890,))
        e._vtx_round()
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("VTX", 5890))
        self.assertEqual((e.state.vtx_scan_position, e.state.vtx_scan_total), (0, 0))
        self.assertEqual(e.state.vtx_status, "waiting for video sync")

    def test_seek_from_last_or_custom_frequency_uses_next_distinct_preset(self):
        for frequency, expected in ((5990, 5645), (5881, 5885), (2437, 5645)):
            with self.subTest(frequency=frequency):
                e = self.engine(mode="VTX", centre_mhz=frequency)
                e._apply("vtx_seek", ())
                self.assertEqual(e.state.centre_mhz, expected)
                self.assertEqual((e.state.vtx_scan_position, e.state.vtx_scan_total), (1, 39))

    def test_full_scan_after_seek_still_starts_at_first_preset(self):
        e = self.engine(mode="VTX")
        e._apply("vtx_seek", ())
        e._apply("vtx_scan", ())
        self.assertFalse(e.state.vtx_scanning)
        e._apply("vtx_scan", ())
        self.assertTrue(e.state.vtx_scanning)
        self.assertEqual(e.state.centre_mhz, video.CHANNELS[0][0])

    def test_dwell_changes_apply_to_current_probe_without_restarting(self):
        e = self.engine(mode="VTX")
        e._apply("vtx_scan", ())

        def quiet(timeout, on_idle):
            started = e.state.vtx_started_at
            e.post("vtx_dwell")
            with patch("hog.engine.time.monotonic", return_value=started + 0.9):
                self.assertFalse(on_idle())
            self.assertEqual(e.state.vtx_dwell_s, 1.6)
            e.post("vtx_dwell")
            with patch("hog.engine.time.monotonic", return_value=started + 1.7):
                self.assertFalse(on_idle())
            self.assertEqual(e.state.vtx_dwell_s, 3.2)
            with patch("hog.engine.time.monotonic", return_value=started + 3.3):
                self.assertTrue(on_idle())
            return iter(())

        e.radio.vfm_iter.side_effect = quiet
        e._vtx_round()
        e.radio.vfm_start.assert_called_once()
        e.radio.vfm_stop.assert_called_once()
        self.assertEqual(e.state.vtx_scan_position, 2)
        self.assertFalse(e._apply("vtx_dwell", ()))
        self.assertEqual(e.state.vtx_dwell_s, 0.8)

    def test_manual_tuning_stays_in_video_and_restores_original_cursor_on_close(self):
        e = self.engine(mode="PANO", centre_mhz=5500)
        e.post("vtx_open", 5880)
        e.post("vtx_seek")
        e.post("vtx_step", 1)
        e.post("vtx_step", 1)
        e._drain_cmds()
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("VTX", 5887))
        self.assertFalse(e.state.vtx_scanning)
        self.assertEqual((e.state.vtx_scan_position, e.state.vtx_scan_total), (0, 0))
        e.post("tune", 5900)
        e.post("vtx_step", -1)
        e._drain_cmds()
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("VTX", 5899))
        e.post("vtx_close")
        e._drain_cmds()
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("PANO", 5500))
        self.assertEqual(e.radio.method_calls, [])

    def test_video_fine_tune_respects_receiver_windows(self):
        for frequency, delta, expected in ((5990, 1, 5990), (2130, -1, 2130),
                                           (2730, 1, 4790), (4790, -1, 2730)):
            with self.subTest(frequency=frequency, delta=delta):
                e = self.engine(mode="VTX", centre_mhz=frequency)
                e._apply("vtx_step", (delta,))
                self.assertEqual(e.state.centre_mhz, expected)

    def test_tune_while_streaming_clears_evidence_before_new_probe(self):
        e = self.engine(mode="VTX")
        e._apply("vtx_scan", ())

        def quiet(timeout, on_idle):
            e.state.vtx_snapshot = video.VideoSnapshot(locked=True)
            e.post("tune", 5890)
            self.assertTrue(on_idle())
            self.assertIsNone(e.state.vtx_snapshot)
            self.assertIsNone(e.state.vtx_level_db)
            return iter(())

        e.radio.vfm_iter.side_effect = quiet
        e._vtx_round()
        self.assertEqual((e.state.mode, e.state.centre_mhz), ("VTX", 5890))
        self.assertFalse(e.state.vtx_scanning)
        self.assertEqual((e.state.vtx_scan_position, e.state.vtx_scan_total), (0, 0))
        e.radio.vfm_stop.assert_called_once()
        e.radio.set_freq.assert_called_once_with(video.CHANNELS[0][0] - 2)

    def _set_carrier_db(self, e, level_db):
        db = np.full(512, -5000, dtype="<i2")
        db[260:280] = int(round(level_db * 100))
        e.radio.spec.return_value = Spectrum(5878, 512, 80_000_000, db.tobytes())

    def _probe_and_advance(self, e):
        def quiet(timeout, on_idle):
            with patch("hog.engine.time.monotonic", return_value=e.state.vtx_started_at + 0.9):
                self.assertTrue(on_idle())
            return iter(())

        e.radio.vfm_iter.side_effect = quiet
        e._vtx_round()

    def test_scan_keeps_the_strongest_carrier_and_a_new_scan_clears_it(self):
        e = self.engine(mode="VTX")
        e._apply("vtx_scan", ())
        self.assertEqual(e.state.vtx_scan_best, ())
        self._set_carrier_db(e, -35.0)                       # first preset: weak
        self._probe_and_advance(e)
        self.assertEqual(e.state.vtx_scan_best, (float(video.CHANNELS[0][0]), -35.0, 15.0))
        self._set_carrier_db(e, -22.0)                       # second preset: stronger
        self._probe_and_advance(e)
        self.assertEqual(e.state.vtx_scan_best, (float(video.CHANNELS[1][0]), -22.0, 28.0))
        self._set_carrier_db(e, -40.0)                       # third preset: weaker, ignored
        self._probe_and_advance(e)
        self.assertEqual(e.state.vtx_scan_best[:2], (float(video.CHANNELS[1][0]), -22.0))
        # Stopping and restarting the scan forgets the previous strongest.
        e._apply("vtx_scan", ())
        e._apply("vtx_scan", ())
        self.assertEqual(e.state.vtx_scan_best, ())

    def test_confirmed_sync_stops_scanning_and_keeps_the_same_stream(self):
        e = self.engine(mode="VTX")
        e._apply("vtx_scan", ())
        current = e.state.centre_mhz
        lines = tuple(VfmLine(23 + i, 9, 2, 160000 + i * 1024, bytes([140]) * 96) for i in range(24))
        block = VfmBlock(0, 12000, 96, 0, -1000, 0, 3, lines)
        e.radio.vfm_iter.return_value = iter((block,))
        e._vtx_round()
        self.assertFalse(e.state.vtx_scanning)
        self.assertEqual(e.state.centre_mhz, current)
        self.assertTrue(e.state.vtx_snapshot.locked)
        self.assertIn("detected", e.state.vtx_status)
        self.assertEqual((e.state.vtx_scan_position, e.state.vtx_scan_total), (1, 39))
        e._apply("vtx_seek", ())
        self.assertTrue(e.state.vtx_scanning)
        self.assertEqual(e.state.centre_mhz, video.next_channel(current))
        self.assertIsNone(e.state.vtx_snapshot)


if __name__ == "__main__":
    unittest.main()
