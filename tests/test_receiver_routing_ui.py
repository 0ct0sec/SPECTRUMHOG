# SPDX-License-Identifier: GPL-3.0-or-later
"""Receiver navigation and snapshot controls follow the validated catalogue."""
import contextlib
import io
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import actions
from hog.__main__ import main
from hog.app import App, channel_markers
from hog.engine import State, configure_start
from hog.measure import WIFI_5
from hog.mediatek import MEDIATEK_PROFILE
from hog.radios import AIOV2_PROFILE


class RoutedUITests(unittest.TestCase):
    def app(self, profile=AIOV2_PROFILE, *, routed=True, size=(80, 24)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = profile
        app.state.receiver_profiles = (AIOV2_PROFILE, MEDIATEK_PROFILE) if routed else ()
        app.state.receiver_status = "active"
        configure_start(app.state, profile.default_band, "LIVE")
        return app

    def test_frequency_entry_resolves_other_receiver_before_rejecting_frequency(self):
        for source, value in ((AIOV2_PROFILE, "5180"), (MEDIATEK_PROFILE, "121.508333")):
            with self.subTest(source=source.key):
                app = self.app(source)
                app.handle_key("f")
                for key in value:
                    app.handle_key(key)
                app.handle_key("ENTER")
                self.assertIsNone(app.tune_entry)
                self.assertEqual(list(app.engine.cmds.queue), [("tune", (float(value),))])
                self.assertIs(app.state.profile, source)

    def test_unvalidated_route_and_unsupported_gap_leave_entry_editable(self):
        for routed, value in ((False, "5180"), (True, "3000"), (True, "6000"), (True, "5182")):
            with self.subTest(routed=routed, value=value):
                app = self.app(routed=routed)
                app.handle_key("f")
                app.tune_entry = value
                app.handle_key("ENTER")
                self.assertEqual(app.tune_entry, value)
                self.assertIn("outside the receiver", app.tune_error)
                self.assertTrue(app.engine.cmds.empty())

    def test_global_band_keys_do_not_force_snapshot_only_route_to_panorama(self):
        for profile in (AIOV2_PROFILE, MEDIATEK_PROFILE):
            with self.subTest(profile=profile.key):
                app = self.app(profile)
                app.handle_key("2")
                app.handle_key("1")
                self.assertEqual(list(app.engine.cmds.queue), [("band_next", ()), ("band", ("fm",))])
                groups = actions.feature_groups(app.state)
                labels = [action.label for _, entries in groups for action in entries]
                self.assertIn("Next receiver band", labels)

    def test_snapshot_receiver_has_no_hidden_c5_controls_and_records_one_snapshot(self):
        app = self.app(MEDIATEK_PROFILE, routed=False)
        for key in ("g", "G", "a", "b", "r", "t", "o", "U"):
            with self.subTest(key=key):
                app.handle_key(key)
                self.assertTrue(app.engine.cmds.empty())
                self.assertIsNone(app.panel)
        app.handle_key("n")
        app.handle_key("v")
        self.assertEqual(list(app.engine.cmds.queue), [("control", ("n",)), ("control", ("v",))])
        app.engine.cmds.queue.clear()
        app.state.connected = True
        app.state.centre_mhz = 5530.0
        app.handle_key("c")
        self.assertEqual(app.panel.kind, "capture")
        text = "\n".join(app.panel.view.lines)
        for expected in ("5530 MHz", "80.0032 MS/s", "8192 samples", "captures/*.cs16", "not a continuous recording"):
            self.assertIn(expected, text)
        app.handle_key("ENTER")
        self.assertIsNone(app.panel)
        self.assertEqual(list(app.engine.cmds.queue), [("capture", (8192, 5530.0, 0))])
        # The workspace views are this receiver's own: Bluetooth here, Wi-Fi on 5.
        app.engine.cmds.queue.clear()
        app.handle_key("4")
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("BLE",))])

    def test_snapshot_receiver_band_keys_start_its_own_panorama(self):
        app = self.app(MEDIATEK_PROFILE, routed=False)
        for key, band in (("1", "2.4"), ("2", "5")):
            with self.subTest(key=key):
                app.engine.cmds.queue.clear()
                app.handle_key(key)
                self.assertEqual(list(app.engine.cmds.queue), [("band", (band,)), ("mode", ("PANO",))])
        app.state.mode = "PANO"
        app.state.pano_f0, app.state.pano_f1 = 5035.0, 5935.0
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("5 GHz PANORAMA", text)
        self.assertIn("snapshots; gaps", text)

    def test_snapshot_spectrum_marks_wifi_channels_in_view(self):
        from hog.measure import SpectrumMeasurement
        app = self.app(MEDIATEK_PROFILE, size=(124, 27))
        s = app.state
        s.connected = True
        s.centre_mhz = 5500.0
        span = MEDIATEK_PROFILE.rates[0] / 1e6
        half_bin = span / (2 * s.nfft)
        s.live_f0, s.live_f1 = 5500 - span / 2 - half_bin, 5500 + span / 2 - half_bin
        s.live = np.full(s.nfft, -60.0)
        s.live_rows = 1
        s.live_measurement = SpectrumMeasurement(
            (s.live_f0, s.live_f1, "snap", s.gain, s.bandwidth, s.nfft, s.navg), 1000.0, -60.0, ())
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("ch100", text)
        self.assertIn("ch104", text)
        self.assertNotIn("ble", text)
        self.assertNotIn("ch1 ", text)

    def test_compact_view_identifies_active_snapshot_receiver_and_idle_aio(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(MEDIATEK_PROFILE, size=size)
                app.state.receiver_status = "active: mediatek"
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("AC1200 active", text)
                self.assertIn("idle aiov2", text)
                self.assertIn("SNAPSHOT", text)
                self.assertNotIn("g/G gain", text)

    def test_snapshot_diagnostics_do_not_assume_c5_heap_fields(self):
        app = self.app(MEDIATEK_PROFILE)
        app.state.radio_status = {"capture_id": 5, "snapshot_us": 102.4, "interface": "wlan1"}
        lines = "\n".join(app._radio_lines())
        self.assertIn("gaps between captures", lines)
        self.assertIn("uncalibrated", lines)
        self.assertNotIn("heap", lines)

    def test_snapshot_help_states_capture_limits_and_avoids_gain_promises(self):
        from hog.helptext import context_lines
        from hog.key_reference import markdown
        lines = "\n".join(item[0] if isinstance(item, tuple) else item
                          for item in context_lines(actions.Snapshot(MEDIATEK_PROFILE, mode="LIVE")))
        self.assertIn("Gaps between snapshots", lines)
        self.assertNotIn("Manual gain selects", lines)
        reference = markdown("mediatek")
        self.assertIn("not a continuous recording", lines)
        self.assertIn("| capture | `ENTER` | Capture I/Q |", reference)
        self.assertNotIn("BLE advertising", reference)
        self.assertIn("Bluetooth LE devices", reference)
        self.assertIn("Analog VTX video", reference)
        self.assertIn("Hold / hop channel", reference)
        self.assertNotIn("Gain up", reference)
        self.assertIn("FFT size", reference)
        routed = actions.Snapshot(MEDIATEK_PROFILE, mode="LIVE", wifi_enabled=True,
                                  receiver_profiles=(AIOV2_PROFILE, MEDIATEK_PROFILE))
        lines = "\n".join(item[0] if isinstance(item, tuple) else item for item in context_lines(routed))
        self.assertIn("releases AC1200 snapshot ownership first", lines)
        self.assertNotIn("AIO v2 and AC1200 run independently", lines)

    def test_lazy_companion_is_shown_as_idle(self):
        app = self.app()
        app.state.wifi_enabled = True
        app.state.wifi_status = {"idle": True}
        self.assertEqual(app._wifi_status_text(), "idle")

    def test_snapshot_plot_pointer_snaps_to_supported_tuning_grid(self):
        app = self.app(MEDIATEK_PROFILE)
        app._plot = (1, 2, 11, 5, 5140, 5220)
        # A pixel at 5188 MHz selects the nearest supported 5190 MHz centre.
        app._handle_mouse(0, 8, 4, True)
        app._flush_pointer_tune()
        self.assertEqual(list(app.engine.cmds.queue), [("centre", (5190.0,))])


class SnapshotLaunchTests(unittest.TestCase):
    def test_explicit_snapshot_launch_requires_exact_adapter_and_live_mode(self):
        app = Mock(state=State())
        with patch("hog.app.App", return_value=app) as make_app, \
                patch("hog.mediatek.MediaTekRadio") as radio, \
                patch("hog.ac1200.find_interface") as discovery:
            self.assertEqual(main(["--frames", "1", "--radio", "mediatek", "--wifi-interface", "wlan9",
                                   "--frequency", "5180"]), 0)
            make_app.call_args.args[0]()
        self.assertEqual((app.state.profile.key, app.state.mode, app.state.centre_mhz),
                         ("mediatek", "LIVE", 5180.0))
        radio.assert_called_once_with(interface="wlan9")
        discovery.assert_not_called()
        app.engine.configure_wifi.assert_not_called()

    def test_explicit_snapshot_launch_registers_a_detected_or_named_aio_route(self):
        for detected, extra in ((1, []), (0, ["--serial", "25120901"]), (0, [])):
            with self.subTest(detected=detected, extra=extra):
                app = Mock(state=State())
                with patch("hog.app.App", return_value=app), patch("hog.mediatek.MediaTekRadio") as radio, \
                        patch("hog.aiov2.device_count", return_value=detected), \
                        patch("hog.aiov2.AIOV2Radio") as aio:
                    self.assertEqual(main(["--frames", "1", "--radio", "mediatek", "--wifi-interface", "wlan9",
                                           *extra]), 0)
                routes = app.engine.configure_receivers.call_args.args[0]
                expected = ["mediatek", "aiov2"] if detected or extra else ["mediatek"]
                self.assertEqual([route.profile.key for route in routes], expected)
                self.assertEqual(routes[0].resource, "ac1200")
                self.assertTrue(all(route.validated for route in routes))
                self.assertEqual((app.state.profile.key, app.state.mode, app.state.band), ("mediatek", "PANO", "5"))
                routes[0].factory()
                radio.assert_called_once_with(interface="wlan9")
                if extra:
                    routes[1].factory()
                    aio.assert_called_once_with(device=0, serial="25120901")
                app.engine.configure_wifi.assert_not_called()

    def test_unsafe_or_unsupported_snapshot_launch_rejected_before_open(self):
        cases = ([], ["--wifi-interface", "wlan1", "--survey"],
                 ["--wifi-interface", "wlan1", "--mode", "FM"],
                 ["--wifi-interface", "wlan1", "--frequency", "2412"],
                 ["--wifi-interface", "wlan1", "--frequency", "5182"],
                 ["--wifi-interface", "wlan1", "--band", "6"],
                 ["--wifi-interface", "wlan1", "--airband", "121.5"])
        for arguments in cases:
            with self.subTest(arguments=arguments), patch("hog.app.App") as app, \
                    patch("hog.mediatek.MediaTekRadio") as radio, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    main(["--frames", "1", "--radio", "mediatek", *arguments])
                self.assertEqual(result.exception.code, 2)
                app.assert_not_called()
                radio.assert_not_called()

    def test_default_companion_stays_idle_until_explicit_survey(self):
        for extra, scan in (([], False), (["--survey"], True)):
            with self.subTest(extra=extra), patch("hog.app.App", return_value=Mock(state=State())) as make_app, \
                    patch("hog.ac1200.find_interface", return_value="wlan1"), \
                    patch("hog.aiov2.device_count", return_value=1):
                self.assertEqual(main(["--frames", "1", *extra]), 0)
                app = make_app.return_value
                self.assertEqual(app.engine.configure_wifi.call_args.kwargs, {"auto_scan": scan})
                self.assertEqual(app.state.profile.key, "aiov2")


class ChannelMarkerTests(unittest.TestCase):
    def test_snapshot_names_each_channel_and_panorama_thins_them(self):
        live = channel_markers(5459.96, 5539.96, 118)
        self.assertEqual([marker[0] for marker in live], ["ch100", "ch104"])
        panorama = channel_markers(5035, 5935, 118)
        labels = [marker[0] for marker in panorama]
        self.assertIn("ch36", labels)
        self.assertLess(len(labels), 25)
        columns = [(marker[1] - 5035) / 900 * 118 for marker in panorama]
        self.assertTrue(all(later - earlier >= 6.9 for earlier, later in zip(columns, columns[1:])))
        self.assertTrue(all(marker[1] in (mhz for _, mhz, _ in WIFI_5) for marker in panorama))

    def test_other_spans_keep_their_existing_plans_or_none(self):
        two = [marker[0] for marker in channel_markers(2400, 2500, 100)]
        self.assertIn("ch6", two)
        self.assertIn("ble37", two)
        self.assertEqual(channel_markers(3500, 3600, 100), [])
        self.assertEqual(channel_markers(6100, 6200, 100), [])
        self.assertEqual(channel_markers(float("nan"), 5500, 100), [])
        self.assertEqual(channel_markers(5500, 5400, 100), [])


if __name__ == "__main__":
    unittest.main()
