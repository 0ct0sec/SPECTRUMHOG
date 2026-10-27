# SPDX-License-Identifier: GPL-3.0-or-later
"""Passive scan negotiation and firmware diagnostics without a serial board."""
import unittest
from unittest.mock import Mock, patch

from hog.demo import DemoRadio
from hog.proto import C5Radio, HogError, HogProtocolError, HogTimeout, SURVEY_CHANNELS, validate_survey


class SurveyProtocolTests(unittest.TestCase):
    def radio(self, lines=(), caps=("HOG", "SURVEY", "SURVEYCHAN")):
        radio = C5Radio(port="fake")
        radio.info.caps = set(caps)
        radio.write_line = Mock()
        radio.read_line = Mock(side_effect=lines)
        return radio

    def test_legacy_scan_keeps_two_arguments_and_callback(self):
        lines = ["SVA aa:bb:cc:dd:ee:ff 2412 -40 20 Cafe name", "END SURVEY 1 120000"]
        radio = self.radio(lines, caps=("HOG",))
        callback = Mock()
        result = radio.survey(120, 0, callback)
        radio.write_line.assert_called_once_with("SURVEY 120 0")
        self.assertEqual(result["aps"], [("aa:bb:cc:dd:ee:ff", 2412, -40, 20, "Cafe name")])
        self.assertEqual([call.args[0] for call in callback.call_args_list], lines)
        self.assertEqual(radio.mhz, -1)
        self.assertTrue(radio.tickle)

    def test_targeted_scan_negotiates_capability_and_waits_for_one_channel(self):
        radio = self.radio(["END SURVEY 0 1500000"])
        radio.survey(1500, 5, channel=36)
        radio.write_line.assert_called_once_with("SURVEY 1500 5 36")
        self.assertEqual(radio.read_line.call_args.kwargs["timeout"], 5.5)

        old = self.radio(caps=("HOG", "SURVEY"))
        with self.assertRaisesRegex(HogError, "single-channel"):
            old.survey(120, 5, channel=36)
        old.write_line.assert_not_called()

    def test_invalid_scan_settings_never_touch_the_radio(self):
        cases = [(19, 0, 0), (1501, 0, 0), (120.0, 0, 0), (True, 0, 0),
                 (120, 3, 0), (120, True, 0), (120, 0, 1), (120, 2, 36),
                 (120, 5, 1), (120, 5, 37), (120, 2, -1), (120, 2, 1.0)]
        for dwell, band, channel in cases:
            with self.subTest(settings=(dwell, band, channel)):
                radio = self.radio()
                with self.assertRaises(HogError):
                    radio.survey(dwell, band, channel=channel)
                radio.write_line.assert_not_called()
                self.assertEqual(radio.mhz, 2412)

    def test_every_listed_channel_is_valid_and_zero_means_all(self):
        for band, channels in SURVEY_CHANNELS.items():
            for channel in channels:
                validate_survey(120, band, channel)
        for band in (0, 2, 5):
            validate_survey(20, band)
            validate_survey(1500, band)

    def test_nudges_are_suppressed_before_write_and_during_reads(self):
        radio = self.radio()
        radio._quiet_since = 123

        def write(line):
            self.assertFalse(radio.tickle)
            self.assertIsNone(radio._quiet_since)

        def read(timeout=None):
            self.assertFalse(radio.tickle)
            return "END SURVEY 0 20000"

        radio.write_line.side_effect = write
        radio.read_line.side_effect = read
        radio.survey(20, 2, channel=1)
        self.assertTrue(radio.tickle)
        self.assertIsNone(radio._quiet_since)

    def test_failed_or_incomplete_survey_does_not_return_partial_results(self):
        bad_endings = ["END CSPEC 0 0", "END SURVEY", "END SURVEY 1 0",
                       "END SURVEY 0 -1", "END SURVEY x 0", "END SURVEY 0 0 extra",
                       "ERR survey_failed", HogTimeout("missing completion")]
        for ending in bad_endings:
            with self.subTest(ending=str(ending)):
                radio = self.radio([ending])
                with self.assertRaises(HogError):
                    radio.survey()
                self.assertTrue(radio.tickle)
                self.assertEqual(radio.mhz, -1)

    def test_total_deadline_requires_completion(self):
        radio = self.radio(["SVA aa:bb:cc:dd:ee:ff 2412 -40 20 Cafe"])
        with patch("hog.proto.time.monotonic", side_effect=[0.0, 0.0, 100.0]):
            with self.assertRaisesRegex(HogTimeout, "without END SURVEY"):
                radio.survey()
        self.assertEqual(radio.read_line.call_count, 1)
        self.assertTrue(radio.tickle)
        self.assertEqual(radio.mhz, -1)

    def test_write_failure_restores_transport_state(self):
        radio = self.radio()
        radio.tickle = False
        radio.write_line.side_effect = OSError("disconnected")
        with self.assertRaisesRegex(OSError, "disconnected"):
            radio.survey()
        self.assertFalse(radio.tickle)
        self.assertEqual(radio.mhz, -1)
        radio.read_line.assert_not_called()

    def test_scan_does_not_consume_a_running_stream_stop_line(self):
        radio = self.radio()
        radio._stream_kind = "CSPEC"
        with self.assertRaisesRegex(HogError, "stop CSPEC"):
            radio.survey()
        radio.write_line.assert_not_called()


class RadioDiagnosticsTests(unittest.TestCase):
    def radio(self):
        radio = C5Radio(port="fake")
        radio.info.caps = {"HOGSTAT", "LED"}
        radio.cmd = Mock()
        return radio

    def test_status_parses_integer_counters_without_truncating_uptime(self):
        radio = self.radio()
        radio.cmd.return_value = "HOGSTAT uptime_ms 4294967297 heap 84000 min_heap 76000 largest 65536 led 1"
        self.assertEqual(radio.hog_status(), {"uptime_ms": 4294967297, "heap": 84000,
                                             "min_heap": 76000, "largest": 65536, "led": 1})
        radio.cmd.assert_called_once_with("HOGSTAT?")

    def test_malformed_status_is_a_protocol_error(self):
        good = "HOGSTAT uptime_ms 1 heap 84000 min_heap 76000 largest 65536 led 0"
        replies = ["HOG 0.1.0", good + " extra", good + " heap 12", good.replace("led 0", "led 2"),
                   good.replace("heap 84000", "heap -1"), good.replace("heap 84000", "heap nan"),
                   good.replace("min_heap 76000 ", "")]
        for reply in replies:
            with self.subTest(reply=reply):
                radio = self.radio()
                radio.cmd.return_value = reply
                with self.assertRaisesRegex(HogProtocolError, "HOGSTAT reply"):
                    radio.hog_status()

    def test_led_requires_acknowledgement_and_a_boolean_state(self):
        radio = self.radio()
        radio.cmd.return_value = "OK"
        radio.led(True)
        radio.cmd.assert_called_once_with("LED 1")
        radio.cmd.reset_mock()
        for bad in (-1, 2, "on", 0.5, None):
            with self.assertRaises(HogError):
                radio.led(bad)
        radio.cmd.assert_not_called()
        radio.cmd.return_value = "HOGSTAT led 0"
        with self.assertRaisesRegex(HogProtocolError, "LED reply"):
            radio.led(False)

    def test_unavailable_features_or_active_stream_do_not_send_commands(self):
        for caps, stream in ((set(), None), ({"HOGSTAT", "LED"}, "GFSK")):
            radio = self.radio()
            radio.info.caps = caps
            radio._stream_kind = stream
            for action in (radio.hog_status, lambda: radio.led(True)):
                with self.assertRaises(HogError):
                    action()
            radio.cmd.assert_not_called()

    def test_demo_filters_primary_channel_and_preserves_identification_led(self):
        radio = DemoRadio()
        self.assertTrue({"HOGSTAT", "LED", "SURVEYCHAN"} <= radio.open().caps)
        radio.led(True)
        with patch("hog.demo.time.sleep"):
            for band, channel, mhz in ((2, 1, 2412), (2, 14, 2484), (5, 36, 5180), (5, 149, 5745)):
                callback = Mock()
                result = radio.survey(50, band, callback, channel=channel)
                self.assertTrue(all(ap[1] == mhz for ap in result["aps"]))
                if channel != 14:
                    self.assertEqual(len(result["aps"]), 1)
                self.assertTrue(callback.call_args.args[0].startswith("END SURVEY "))
                self.assertEqual(radio.hog_status()["led"], 1)
            with self.assertRaises(HogError):
                radio.survey(50, 0, channel=1)


if __name__ == "__main__":
    unittest.main()
