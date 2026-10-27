# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Video controls must preserve serial ownership and receiver restoration."""
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.engine import Engine, State
from hog.proto import HogError, HogTimeout, Spectrum, VfmBlock, VfmLine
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
        e.radio.vfm_start.assert_called_once_with(rate=2, px=96)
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
        e._vtx_round()
        self.assertIn("no DEMODFM", e.state.vtx_status)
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


if __name__ == "__main__":
    unittest.main()
