# SPDX-License-Identifier: GPL-3.0-or-later
"""Launch both receivers without changing the primary acquisition mode."""
import contextlib
import io
import unittest
from unittest.mock import Mock, patch

from hog.__main__ import main
from hog.engine import State


class DualRadioLaunchTests(unittest.TestCase):
    def setUp(self):
        self.port_patch = patch("hog.proto.find_port", return_value=None)
        self.port_patch.start()
        self.addCleanup(self.port_patch.stop)

    def launch(self, arguments=(), *, rtl=1, wifi="wlan1"):
        app = Mock(state=State())
        with patch("hog.app.App", return_value=app) as make_app, \
                patch("hog.aiov2.device_count", return_value=rtl) as count, \
                patch("hog.ac1200.find_interface", return_value=wifi) as find_wifi, \
                patch("hog.proto.C5Radio"), \
                patch("hog.aiov2.AIOV2Radio") as aio, \
                patch("hog.ac1200.AC1200Radio") as ac:
            self.assertEqual(main(["--frames", "1", *arguments]), 0)
            make_app.call_args.args[0]()
            if app.engine.configure_wifi.called:
                app.engine.configure_wifi.call_args.args[0]()
        return app, aio, ac, count, find_wifi

    def test_auto_and_explicit_aio_attach_detected_wifi(self):
        for args in ([], ["--radio", "aiov2"]):
            with self.subTest(args=args):
                app, aio, ac, *_ = self.launch(args)
                self.assertEqual((app.state.profile.key, app.state.mode), ("aiov2", "PANO"))
                app.engine.configure_wifi.assert_called_once()
                aio.assert_called_once_with(device=0)
                ac.assert_called_once_with(interface=None)

    def test_no_wifi_disables_discovery_and_companion(self):
        for args in (["--no-wifi"], ["--radio", "aiov2", "--no-wifi"]):
            with self.subTest(args=args):
                app, aio, ac, _, find_wifi = self.launch(args)
                self.assertEqual(app.state.profile.key, "aiov2")
                app.engine.configure_wifi.assert_not_called()
                find_wifi.assert_not_called()
                ac.assert_not_called()
                aio.assert_called_once()

    def test_no_detected_wifi_keeps_plain_aio_without_companion(self):
        app, _, ac, *_ = self.launch(wifi=None)
        self.assertEqual(app.state.profile.key, "aiov2")
        app.engine.configure_wifi.assert_not_called()
        ac.assert_not_called()

    def test_explicit_wifi_request_enables_companion_even_when_disconnected(self):
        for args in (["--survey"], ["--wifi-interface", "wlan9"]):
            for prefix in ([], ["--radio", "aiov2"]):
                with self.subTest(args=args, prefix=prefix):
                    app, _, ac, *_ = self.launch([*prefix, *args], wifi=None)
                    self.assertEqual((app.state.profile.key, app.state.mode), ("aiov2", "PANO"))
                    app.engine.configure_wifi.assert_called_once()
                    ac.assert_called_once_with(interface="wlan9" if "--wifi-interface" in args else None)

    def test_companion_keeps_audio_and_aircraft_options_on_primary(self):
        for mode, frequency in (("FM", "98.5"), ("AM", "121.5"), ("NFM", "145.5"), ("ADSB", "1090")):
            with self.subTest(mode=mode):
                app, aio, ac, *_ = self.launch(["--radio", "aiov2", "--mode", mode,
                                               "--frequency", frequency, "--serial", "25120901",
                                               "--ppm", "-2", "--wifi-interface", "wlan1",
                                               "--survey-band", "6", "--survey-channel", "5"])
                self.assertEqual((app.state.mode, app.state.centre_mhz), (mode, float(frequency)))
                self.assertEqual((app.state.survey_band, app.state.survey_channel), (6, 5))
                aio.assert_called_once_with(device=0, serial="25120901", ppm=-2)
                ac.assert_called_once_with(interface="wlan1")

    def test_primary_band_and_wifi_scope_are_independent(self):
        app, *_ = self.launch(["--radio", "aiov2", "--band", "fm", "--survey-band", "6", "--survey-channel", "1"])
        self.assertEqual(app.state.band, "fm")
        self.assertEqual((app.state.survey_band, app.state.survey_channel), (6, 1))

    def test_absent_aio_uses_wifi_standalone_for_detected_or_requested_wifi(self):
        for args, wifi in (([], "wlan1"), (["--survey"], None), (["--wifi-interface", "wlan9"], None)):
            with self.subTest(args=args, wifi=wifi):
                app, aio, ac, *_ = self.launch(args, rtl=0, wifi=wifi)
                self.assertEqual((app.state.profile.key, app.state.mode), ("ac1200", "WIFI"))
                app.engine.configure_wifi.assert_not_called()
                aio.assert_not_called()
                ac.assert_called_once()

    def test_explicit_aio_retries_both_receivers_when_absent(self):
        app, aio, ac, *_ = self.launch(["--radio", "aiov2", "--survey"], rtl=0, wifi=None)
        self.assertEqual(app.state.profile.key, "aiov2")
        app.engine.configure_wifi.assert_called_once()
        aio.assert_called_once()
        ac.assert_called_once()

    def test_auto_keeps_explicit_missing_aio_with_wifi_companion(self):
        for selector, expected in ((["--serial", "LOST"], {"device": 0, "serial": "LOST"}),
                                   (["--device", "0"], {"device": 0})):
            for scope in ([], ["--frequency", "145.525"], ["--mode", "ADSB"]):
                with self.subTest(selector=selector, scope=scope):
                    app, aio, ac, *_ = self.launch([*selector, *scope], rtl=0)
                    self.assertEqual(app.state.profile.key, "aiov2")
                    self.assertEqual(app.state.mode, "LIVE" if "--frequency" in scope
                                     else "ADSB" if "--mode" in scope else "PANO")
                    app.engine.configure_wifi.assert_called_once()
                    self.assertEqual(app.engine.configure_wifi.call_args.kwargs, {"auto_scan": False})
                    aio.assert_called_once_with(**expected)
                    ac.assert_called_once_with(interface=None)

    def test_explicit_wifi_mode_remains_standalone(self):
        for args in (["--mode", "WIFI"], ["--radio", "ac1200"]):
            with self.subTest(args=args):
                app, aio, ac, *_ = self.launch(args)
                self.assertEqual((app.state.profile.key, app.state.mode), ("ac1200", "WIFI"))
                app.engine.configure_wifi.assert_not_called()
                aio.assert_not_called()
                ac.assert_called_once()

    def test_demo_does_not_discover_companion(self):
        for args in (["--demo"],):
            with self.subTest(args=args):
                app = Mock(state=State())
                with patch("hog.app.App", return_value=app), patch("hog.ac1200.find_interface") as find_wifi:
                    self.assertEqual(main(["--frames", "1", *args]), 0)
                self.assertEqual(app.state.profile.key, "c5")
                app.engine.configure_wifi.assert_not_called()
                find_wifi.assert_not_called()

    def test_c5_attaches_independent_wifi_companion(self):
        app, aio, ac, *_ = self.launch(["--radio", "c5", "--wifi-interface", "wlan1"])
        self.assertEqual(app.state.profile.key, "c5")
        self.assertEqual(app.engine.configure_wifi.call_args.kwargs, {"auto_scan": False})
        ac.assert_called_once_with(interface="wlan1")
        aio.assert_not_called()

    def test_conflicts_fail_before_app_or_hardware_open(self):
        cases = (["--radio", "aiov2", "--survey", "--no-wifi"],
                 ["--wifi-interface", "wlan1", "--no-wifi"],
                 ["--radio", "ac1200", "--no-wifi"],
                 ["--mode", "WIFI", "--no-wifi"],
                 ["--demo", "--wifi-interface", "wlan1"],
                 ["--radio", "aiov2", "--mode", "WIFI"],
                 ["--radio", "aiov2", "--no-wifi", "--survey-band", "6"],
                 ["--radio", "aiov2", "--survey-band", "6", "--survey-channel", "36"])
        for args in cases:
            with self.subTest(args=args), patch("hog.app.App") as app, \
                    patch("hog.ac1200.find_interface", return_value="wlan1"), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    main(["--frames", "1", *args])
                self.assertEqual(result.exception.code, 2)
                app.assert_not_called()

    def test_listing_rejects_companion_options_without_discovery(self):
        for listing in ("--list-devices", "--list-wifi"):
            for option in (["--no-wifi"], ["--wifi-interface", "wlan1"]):
                with self.subTest(listing=listing, option=option), \
                        patch("hog.ac1200.find_interface") as discovery, \
                        contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as result:
                        main([listing, *option])
                    self.assertEqual(result.exception.code, 2)
                    discovery.assert_not_called()

    def test_combined_keyboard_reference_does_not_discover_hardware(self):
        with patch("hog.ac1200.find_interface") as discovery, \
                patch("hog.app.App") as app, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--keys", "aiov2-wifi"]), 0)
        text = output.getvalue()
        self.assertIn("AIO v2 + AC1200 keyboard reference", text)
        self.assertIn("`python3 -m hog --keys aiov2-wifi`", text)
        self.assertRegex(text, r"`f` \| Filter aircraft \| .*military")
        self.assertRegex(text, r"`F` \| Find aircraft \| .*MIL")
        discovery.assert_not_called()
        app.assert_not_called()


if __name__ == "__main__":
    unittest.main()
