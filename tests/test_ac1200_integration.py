# SPDX-License-Identifier: GPL-3.0-or-later
"""Wi-Fi-only receiver selection and engine lifecycle without touching hardware."""
import contextlib
import io
import threading
import time
import unittest
from unittest.mock import Mock, patch

from hog.__main__ import main
from hog.engine import Engine, State
from hog.proto import DeviceInfo, HogError
from hog.radios import AC1200_PROFILE


class WiFiLaunchTests(unittest.TestCase):
    def launch(self, arguments, rtl=1, interface="wlan1"):
        app = Mock(state=State())
        with patch("hog.app.App", return_value=app) as make, \
                patch("hog.aiov2.device_count", return_value=rtl), \
                patch("hog.proto.find_port", return_value=None), \
                patch("hog.ac1200.find_interface", return_value=interface), \
                patch("hog.ac1200.AC1200Radio") as radio:
            self.assertEqual(main(["--frames", "1", *arguments]), 0)
            if app.state.profile.key == "ac1200":
                make.call_args.args[0]()
        return app, radio

    def test_standalone_and_wifi_mode_choose_scan_view_with_aio_present(self):
        for args in (["--radio", "ac1200"], ["--mode", "WIFI"],
                     ["--radio", "ac1200", "--wifi-interface", "wlan1"]):
            with self.subTest(args=args):
                app, radio = self.launch(args)
                self.assertEqual((app.state.profile.key, app.state.mode), ("ac1200", "WIFI"))
                radio.assert_called_once_with(interface="wlan1" if "--wifi-interface" in args else None)

    def test_auto_uses_wifi_when_aio_missing(self):
        app, _ = self.launch([], rtl=0)
        self.assertIs(app.state.profile, AC1200_PROFILE)

    def test_six_ghz_scope_keeps_band_and_channel_identity(self):
        for args in (["--survey-band", "6"], ["--band", "6"]):
            app, _ = self.launch(["--radio", "ac1200", *args, "--survey-channel", "5"])
            self.assertEqual((app.state.survey_band, app.state.survey_channel), (6, 5))

    def test_incompatible_controls_fail_before_receiver_construction(self):
        for args in (["--mode", "LIVE"], ["--frequency", "5975"], ["--ppm", "2"],
                     ["--demo"], ["--port", "/dev/ttyACM0"], ["--survey-band", "6", "--survey-channel", "36"],
                     ["--band", "5", "--survey-band", "6"]):
            with self.subTest(args=args), patch("hog.app.App") as app, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    main(["--radio", "ac1200", "--frames", "1", *args])
                self.assertEqual(result.exception.code, 2)
                app.assert_not_called()

    def test_device_listing_needs_no_terminal_or_radio_open(self):
        from hog.ac1200 import WiFiDevice
        with patch("hog.ac1200.list_devices", return_value=[WiFiDevice("wlan1", "phy3", "mt7921u", "0e8d:7961")]), \
                patch("hog.app.App") as app, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--list-wifi"]), 0)
        self.assertIn("wlan1 / phy3 / mt7921u / USB 0e8d:7961", output.getvalue())
        app.assert_not_called()


class ScanRadio:
    profile = AC1200_PROFILE
    bytes_in = 0
    port_name = "wlan1"
    channels = ((2, 1, 2412), (5, 36, 5180), (6, 1, 5955), (6, 5, 5975))

    def __init__(self):
        self.info = DeviceInfo(family="AC1200", fwopt="Linux mt7921u", caps={"HOG", "SURVEYCHAN"})
        self.survey = Mock(return_value={"aps": [("aa:bb:cc:dd:ee:ff", 2412, -50, 20, "test"),
                                                ("aa:bb:cc:dd:ee:ff", 5955, -60, 20, "test6")]})
        self.close = Mock()

    def open(self):
        return self.info

    def temperature(self):
        return None


class WiFiEngineTests(unittest.TestCase):
    def engine(self, state=None):
        radio = ScanRadio()
        engine = Engine(lambda: radio, state or State(profile=AC1200_PROFILE, mode="WIFI"), threading.Lock())
        return engine, radio

    def wait_until(self, predicate):
        until = time.monotonic() + 2
        while not predicate() and time.monotonic() < until:
            time.sleep(0.01)
        self.assertTrue(predicate())

    def test_connect_adopts_scan_profile_without_iq_calls(self):
        engine, radio = self.engine(State())
        engine._connect()
        self.assertEqual((engine.state.profile.key, engine.state.mode), ("ac1200", "WIFI"))
        self.assertTrue(engine.state.survey_requested)

    def test_native_diagnostics_do_not_require_firmware_led_status(self):
        engine, radio = self.engine()
        radio.info.caps.add("HOGSTAT")
        radio.hog_status = Mock(return_value={"interface": "wlan1", "driver": "mt7921u"})
        engine._connect()
        engine._apply("radio_status", ())
        engine._apply_deferred()
        self.assertEqual(engine.state.radio_status["interface"], "wlan1")
        self.assertGreater(engine.state.radio_status_time, 0)
        self.assertIsNone(engine.state.led_on)
        self.assertTrue(engine.state.connected)
        self.assertFalse(engine.state.radio_status_error)

    def test_persistent_view_scans_once_and_explicitly_rescans(self):
        engine, radio = self.engine()
        engine.start()
        try:
            self.wait_until(lambda: engine.state.survey_time > 0)
            first = engine.state.survey_time
            self.assertEqual(engine.state.mode, "WIFI")
            self.assertEqual(len(engine.state.aps), 2)  # Same BSSID, distinct bands.
            self.assertIsNone(engine.state.pano)
            time.sleep(0.2)
            self.assertEqual(radio.survey.call_count, 1)
            engine.post("mode", "WIFI")
            self.wait_until(lambda: engine.state.survey_time > first)
            self.assertEqual(radio.survey.call_count, 2)
        finally:
            engine.post("quit")
            engine.join(2)
        self.assertFalse(engine.is_alive())
        radio.close.assert_called_once()

    def test_failed_rescan_preserves_timestamp_and_does_not_retry_in_loop(self):
        engine, radio = self.engine()
        engine.start()
        try:
            self.wait_until(lambda: engine.state.survey_time > 0)
            previous = (engine.state.survey_time, engine.state.aps)
            radio.survey.side_effect = HogError("scan busy")
            engine.post("mode", "WIFI")
            self.wait_until(lambda: engine.state.error == "scan busy")
            time.sleep(0.3)
            self.assertEqual(radio.survey.call_count, 2)
            self.assertEqual((engine.state.survey_time, engine.state.aps), previous)
            self.assertFalse(engine.state.survey_running)
            self.assertEqual(engine.state.mode, "WIFI")
        finally:
            engine.post("quit")
            engine.join(2)

    def test_unsupported_commands_cannot_reach_radio_or_mutate_acquisition(self):
        engine, radio = self.engine()
        engine._connect()
        for command, args in (("capture", (128,)), ("gain", (20,)), ("control", ("TAB",)),
                              ("control", ("LEFT",)), ("centre", (5975,)), ("vtx_open", ()),
                              ("mode", ("LIVE",)), ("rate", (0,)), ("band", ("5",))):
            with self.subTest(command=command, args=args):
                self.assertFalse(engine._apply(command, args))
                self.assertEqual(engine.state.mode, "WIFI")
                self.assertIsNone(engine.state.gain)
                self.assertTrue(engine.state.error)
        radio.survey.assert_not_called()

    def test_selected_ap_and_channel_controls_use_six_ghz_and_driver_plan(self):
        engine, radio = self.engine()
        engine._connect()
        self.assertTrue(engine._apply("wifi_select", (5975,)))
        self.assertEqual((engine.state.survey_band, engine.state.survey_channel), (6, 5))
        engine._apply("survey_control", ("RIGHT",))
        self.assertEqual(engine.state.survey_channel, 0)
        engine._apply("survey_control", ("RIGHT",))
        self.assertEqual(engine.state.survey_channel, 1)
        self.assertFalse(engine._apply("wifi_select", (1090,)))
        self.assertEqual((engine.state.survey_band, engine.state.survey_channel), (6, 1))


if __name__ == "__main__":
    unittest.main()
