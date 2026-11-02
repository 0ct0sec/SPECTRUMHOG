# SPDX-License-Identifier: GPL-3.0-or-later
"""Live probe accounting and failure paths, without receiver hardware."""
import contextlib
from dataclasses import replace
import io
import json
import unittest
from unittest.mock import Mock, patch

from hog.proto import Capture, DeviceInfo, HogError
from hog.tetra import BLOCK_SAMPLES, SAMPLE_RATE, SIGNALLING_COUNTERS, Snapshot
from tools import tetra_probe


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.radio = Mock(info=DeviceInfo(limits={"gain_values": [0, 144, 280, 328]}),
                          port_name="USB 0 / TEST")
        self.raw = bytes((0, 127, 128, 1)) * (BLOCK_SAMPLES // 2)
        self.capture = Capture(BLOCK_SAMPLES, SAMPLE_RATE, 392.2375, self.raw)
        self.radio.read_stream.return_value = self.capture
        self.decoder = Mock()
        self.decoder.read_audio.return_value = []
        self.decoder.snapshot.return_value = Snapshot(received_at=1, sync_bursts=0)
        self.decoder.finish.return_value = (Snapshot(received_at=2, sync_bursts=0), [])
        self.patch_decoder = patch.object(tetra_probe, "Decoder", return_value=self.decoder)
        self.factory = self.patch_decoder.start()
        self.addCleanup(self.patch_decoder.stop)

    def run_probe(self, **kwargs):
        return tetra_probe.probe(self.radio, 392.4875, 0.01, **kwargs)

    def test_counts_distinct_statuses_and_includes_late_results(self):
        searching = Snapshot(received_at=1, sync_bursts=0)
        locked = Snapshot(received_at=2, sync=True, frames=2, crc_errors=1,
                          mcc=260, mnc=10, colour_code=7, sync_bursts=4,
                          frequency_error_hz=-120,
                          slot_encryption=(None, True, False, None))
        final = replace(searching, received_at=3, sync_bursts=5, frames=2, crc_errors=3)
        self.decoder.snapshot.side_effect = [searching, locked, locked]
        self.decoder.finish.return_value = (final, [0, 1])
        self.decoder.read_audio.return_value = [0, 1]
        result = tetra_probe.probe(self.radio, 392.4875, 2.5 * BLOCK_SAMPLES / SAMPLE_RATE,
                                   gain=29, helper="/test/helper")
        self.assertEqual(result["blocks"], 3)
        self.assertEqual(result["sample_seconds"], 3 * BLOCK_SAMPLES / SAMPLE_RATE)
        self.assertEqual((result["gain_db"], result["requested_gain_db"]), (28, 29))
        self.radio.gain_manual.assert_called_once_with(2)
        self.assertEqual((result["sync_bursts"], result["voice_frames"], result["crc_errors"]), (5, 2, 3))
        self.assertEqual(result["observed_status_updates"], 3)
        self.assertEqual(result["synced_status_updates"], 1)
        self.assertEqual(result["synced_observed_update_fraction"], 1 / 3)
        self.assertEqual(result["first_sync_observed_sample_seconds"], 2 * BLOCK_SAMPLES / SAMPLE_RATE)
        self.assertEqual(result["identities"], [{"mcc": 260, "mnc": 10, "colour_code": 7}])
        self.assertEqual(result["encrypted_slots_seen"], [2])
        self.assertEqual(result["air_encryption_not_indicated_slots_seen"], [3])
        self.assertEqual(result["frequency_error_range_hz"], [-120, -120])
        self.assertEqual(result["clip_percent"], 50)
        self.assertEqual(result["audio_samples_48k"], 8)
        self.assertFalse(result["last"]["sync"])
        self.factory.assert_called_once_with(executable="/test/helper")
        self.decoder.start.assert_called_once_with(392.4875, 392.2375)
        self.assertEqual(self.decoder.feed.call_count, 3)
        self.radio.stop_stream.assert_called_once()
        self.decoder.finish.assert_called_once()
        self.decoder.close.assert_called_once()

    def test_quiet_and_old_helpers_do_not_invent_sync_counts(self):
        self.decoder.snapshot.return_value = Snapshot(received_at=1)
        self.decoder.finish.return_value = (Snapshot(received_at=2), [])
        result = self.run_probe()
        self.radio.gain_hardware.assert_called_once()
        self.assertIsNone(result["gain_db"])
        self.assertIsNone(result["sync_bursts"])
        self.assertIsNone(result["first_sync_observed_sample_seconds"])
        self.assertEqual(result["synced_observed_update_fraction"], 0)
        self.assertEqual(result["identities"], [])
        self.assertEqual(result["encrypted_slots_seen"], [])
        self.assertEqual(result["sysinfo_downlinks_hz"], [])
        for key in SIGNALLING_COUNTERS:
            self.assertIsNone(result[key])

    def test_signalling_includes_terminal_status_and_only_fresh_downlinks(self):
        locked = Snapshot(received_at=1, sync=True, signalling_blocks=12, sysinfo_pdus=2,
                          resource_pdus=4, allocation_pdus=1, sysinfo_downlink_hz=392487500)
        lost = replace(locked, received_at=2, sync=False, signalling_blocks=16,
                       sysinfo_downlink_hz=393062500)
        final = replace(locked, received_at=3, signalling_blocks=20, sysinfo_pdus=3,
                        resource_pdus=7, allocation_pdus=2, sysinfo_downlink_hz=None)
        self.decoder.snapshot.side_effect = [locked, lost]
        self.decoder.finish.return_value = (final, [])
        result = tetra_probe.probe(self.radio, 392.4875, 1.5 * BLOCK_SAMPLES / SAMPLE_RATE)
        self.assertEqual([result[key] for key in SIGNALLING_COUNTERS], [20, 3, 7, 2])
        self.assertEqual(result["sysinfo_downlinks_hz"], [392487500])

    def test_mismatched_capture_is_rejected_before_feeding_decoder(self):
        cases = (dict(mhz=392.3), dict(mhz=float("nan")), dict(rate_hz=1024000),
                 dict(n=0), dict(iq=b"x"), dict(iq=bytearray(self.raw)))
        for changes in cases:
            with self.subTest(changes=list(changes)):
                self.radio.read_stream.return_value = replace(self.capture, **changes)
                with self.assertRaisesRegex(HogError, "unexpected frequency"):
                    self.run_probe()
                self.decoder.feed.assert_not_called()
        self.assertEqual(self.decoder.close.call_count, len(cases))
        self.assertEqual(self.radio.stop_stream.call_count, len(cases))

    def test_failures_and_interruptions_close_decoder_and_receiver(self):
        for method, failure in (("start", HogError("missing helper")),
                                ("feed", OSError("broken pipe")),
                                ("finish", HogError("decoder did not finish")),
                                ("snapshot", KeyboardInterrupt())):
            with self.subTest(method=method):
                getattr(self.decoder, method).side_effect = failure
                with patch.object(tetra_probe, "AIOV2Radio", return_value=self.radio), \
                        contextlib.redirect_stdout(io.StringIO()), \
                        self.assertRaises(type(failure)) as caught:
                    tetra_probe.main(["--frequency", "392.4875", "--seconds", "0.01"])
                self.assertIs(caught.exception, failure)
                self.decoder.close.assert_called()
                self.radio.stop_stream.assert_called()
                self.radio.close.assert_called()
                getattr(self.decoder, method).side_effect = None

    def test_cleanup_failure_preserves_acquisition_error(self):
        original = HogError("acquisition failed")
        self.radio.read_stream.side_effect = original
        self.radio.stop_stream.side_effect = OSError("USB gone")
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(HogError) as caught:
            self.run_probe()
        self.assertIs(caught.exception, original)
        self.assertIn("cleanup: stream stop failed", errors.getvalue())
        self.decoder.close.assert_called_once()

    def test_wall_deadline_limits_slow_acquisition(self):
        with patch.object(tetra_probe.time, "monotonic", side_effect=(0, 0, 4)):
            with self.assertRaisesRegex(HogError, "acquisition deadline"):
                self.run_probe()
        self.radio.read_stream.assert_not_called()
        self.decoder.close.assert_called_once()

    def test_unsupported_gain_fails_before_decoding(self):
        with self.assertRaisesRegex(HogError, "outside this receiver"):
            self.run_probe(gain=40)
        self.factory.assert_not_called()
        self.radio.read_stream.assert_not_called()

    def test_main_selects_receiver_and_closes_before_returning_json(self):
        output = io.StringIO()
        with patch.object(tetra_probe, "AIOV2Radio", return_value=self.radio) as factory, \
                contextlib.redirect_stdout(output):
            result = tetra_probe.main(["--frequency", "392.4875", "392.4875", "--seconds", "0.01",
                                       "--serial", "TEST", "--ppm", "-2"])
        self.assertEqual(result, 0)
        factory.assert_called_once_with(device=0, serial="TEST", ppm=-2)
        self.radio.open.assert_called_once()
        self.radio.close.assert_called_once()
        self.assertEqual(self.decoder.close.call_count, 2)
        records = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([record["kind"] for record in records], ["receiver", "decode", "decode"])
        self.assertEqual(records[0]["gain_values_db"], [0, 14.4, 28, 32.8])
        self.assertEqual(records[0]["ppm"], -2)

    def test_failed_open_closes_receiver(self):
        self.radio.open.side_effect = OSError("USB busy")
        with patch.object(tetra_probe, "AIOV2Radio", return_value=self.radio):
            with self.assertRaisesRegex(OSError, "USB busy"):
                tetra_probe.main(["--frequency", "392.4875"])
        self.radio.close.assert_called_once()
        self.factory.assert_not_called()

    def test_bad_arguments_are_rejected_before_constructing_receiver(self):
        cases = [[], ["--frequency", "392", "--device", "0", "--serial", "TEST"]]
        for option, values in (("--frequency", ("nan", "inf", "29", "1740.01")),
                               ("--seconds", ("nan", "inf", "0", "-1", "301")),
                               ("--gain", ("nan", "inf", "-1", "101")),
                               ("--ppm", ("1.5", "1001")), ("--device", ("-1", "1.5")),
                               ("--serial", ("",)), ("--helper", ("", "\0"))):
            for value in values:
                cases.append(["--frequency", "392", option, value])
        for argv in cases:
            with self.subTest(argv=argv), patch.object(tetra_probe, "AIOV2Radio") as factory, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                tetra_probe.main(argv)
            self.assertEqual(caught.exception.code, 2)
            factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
