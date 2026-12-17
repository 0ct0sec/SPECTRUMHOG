# SPDX-License-Identifier: GPL-3.0-or-later
"""Receiver navigation and snapshot controls follow the validated catalogue."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import actions
from hog.__main__ import main
from hog.app import App, RECEIVER_KEY_LIMIT, channel_markers
from hog.engine import State, configure_start
from hog.measure import WIFI_5
from hog.mediatek import MEDIATEK_PROFILE, MediaTekRadio, Snapshot
from hog.proto import DeviceInfo, HogError
from hog.radios import AIOV2_PROFILE, C5_PROFILE, ReceiverRoute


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
            for key, command in (("2", ("band_next", ())), ("1", ("band", ("fm",)))):
                with self.subTest(profile=profile.key, key=key):
                    app = self.app(profile)
                    app.handle_key(key)
                    self.assertEqual(list(app.engine.cmds.queue), [command])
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

    def test_workspace_fft_and_lane_controls_respect_the_open_driver(self):
        app = self.app(MEDIATEK_PROFILE)
        s, engine = app.state, app.engine
        transport = Mock(abi=2)
        transport.configure.return_value = 5500
        engine.radio_factory = lambda: MediaTekRadio("wlan1", transport=transport)
        engine._connect()
        s.centre_mhz = 5500
        for key in "vvv":
            app.handle_key(key)
        engine._drain_cmds()
        self.assertEqual(s.navg, 32)
        for key in "nnnnn":
            app.handle_key(key)
        engine._drain_cmds()
        self.assertEqual((s.nfft, s.navg), (32768, 1))
        s.trigger_db, s.paused = -70, True
        s.pano = s.live = s.live_peak = s.wf_acc = np.zeros(1024)
        s.live_history.append(Mock())
        app.handle_key("L")
        engine._drain_cmds()
        self.assertEqual(s.snapshot_lane, 1)
        self.assertFalse(s.live_history or s.paused)
        self.assertIsNone(s.trigger_db)
        self.assertTrue(all(x is None for x in (s.pano, s.live, s.live_peak, s.wf_acc)))
        transport.snapshot.return_value = Snapshot(7, 2, 5500000, 80003200, 0, 262144, 1, bytes(131072), 0)
        engine._live_once()
        transport.configure.assert_called_with(5500, 80, long_ring=True)
        transport.snapshot.assert_called_once_with(lane=1)
        app.draw()
        self.assertIn("L1 32768x1", app.scr.dump_text())
        self.assertIn("2.44 kHz/bin", app.scr.dump_text())
        app.handle_key("c")
        self.assertEqual(app.panel.lane, 1)
        app.handle_key("ESC")
        transport.abi = 1
        engine._connect()
        self.assertLessEqual(s.nfft * s.navg, 8192)
        for _ in range(8):
            app.handle_key("n")
            engine._drain_cmds()
            self.assertLessEqual(s.nfft * s.navg, 8192)
        app.handle_key("c")
        for key in "nb":
            app.handle_key(key)
        self.assertEqual((app.panel.samples, app.panel.width_mhz), (8192, 80))
        self.assertNotIn("width", app.panel.view.footer)

    def test_capture_follows_queued_lane_until_review_overrides_it(self):
        app = self.app(MEDIATEK_PROFILE, size=(40, 12))
        app.state.connected = True
        app.state.radio_caps = frozenset({"SNAPSHOT_ABI2"})
        app.state.centre_mhz = 5500
        for key in "Lcn":
            app.handle_key(key)
        app.engine._drain_cmds()
        app.draw()
        self.assertIn("l lane 1", app.scr.dump_text())
        self.assertEqual(app.panel.samples, 32768)
        app.handle_key("l")
        app.draw()
        self.assertIn("l lane both", app.scr.dump_text())
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("capture", (32768, 5500, 0, "both", 80)))
        self.assertEqual(app.state.snapshot_lane, 1)

    def test_capture_confirms_last_preview_even_if_lane_switch_finishes_later(self):
        app = self.app(MEDIATEK_PROFILE)
        app.state.connected = True
        app.state.centre_mhz = 5500
        app.handle_key("L")
        app.handle_key("c")
        app.draw()
        self.assertIn("l lane 0", app.scr.dump_text())
        app.engine._drain_cmds()
        self.assertEqual(app.state.snapshot_lane, 1)
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("capture", (8192, 5500, 0)))

    def test_compact_capture_controls_write_one_interleaved_dataset(self):
        app = self.app(MEDIATEK_PROFILE, size=(40, 12))
        s, engine = app.state, app.engine
        transport = Mock(abi=2)
        transport.configure.return_value = 5500
        iq = np.tile(np.array([1, -2, 3, -4], dtype="<i2"), 32768).tobytes()
        transport.snapshot.return_value = Snapshot(7, 2, 5500000, 40001600, 0, 262144, "both", iq, 0,
                                                   bandwidth_mhz=40)
        engine.radio_factory = lambda: MediaTekRadio("wlan1", transport=transport)
        engine._connect()
        s.centre_mhz = 5500
        for key in "cllnb":
            app.handle_key(key)
        app.draw()
        for value in ("lane both", "40.0016 MS/s", "40 MHz", "32768 samples/lane", "819.2 us", "Enter capture"):
            self.assertIn(value, app.scr.dump_text())
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            app.handle_key("ENTER")
            engine._drain_cmds()
            self.assertEqual(s.error, "")
            path = Path(s.last_capture)
            self.assertEqual(path.read_bytes(), iq)
            meta = json.loads(path.with_suffix(".sigmf-meta").read_text())["global"]
            self.assertEqual(meta["core:num_channels"], 2)
            self.assertEqual(meta["core:sample_rate"], 40001600)
            self.assertIn("I0 Q0 I1 Q1", meta["core:description"])
        transport.snapshot.assert_called_once_with(lane="both")
        app.handle_key("c")
        self.assertEqual((app.panel.samples, app.panel.lane, app.panel.width_mhz), (8192, 0, 80))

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


class ReceiverInputTests(unittest.TestCase):
    def app(self, mode="LIVE"):
        app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", mode)
        radios = {}
        for profile in (AIOV2_PROFILE, C5_PROFILE):
            radio = Mock(profile=profile, bytes_in=0, port_name="fixture")
            radio.open.return_value = DeviceInfo(family=profile.key)
            radio.temperature.return_value = None
            radios[profile.key] = radio
        app.engine.configure_receivers(tuple(
            ReceiverRoute(radio.profile, lambda radio=radio: radio, validated=True)
            for radio in radios.values()))
        app.engine._connect()
        return app, radios

    def test_f3_switch_then_video_key_waits_for_c5_profile(self):
        app, _ = self.app()
        for key in ("F3", "6", "s"):
            app.handle_key(key)
        self.assertEqual(list(app.engine.cmds.queue), [("receiver_next", ())])
        self.assertIsNone(app.panel)
        app.engine._drain_cmds()
        app.draw()  # Buffered keys also run without another physical keypress.
        self.assertEqual(app.state.profile, C5_PROFILE)
        self.assertEqual(app.panel.kind, "vtx")
        self.assertEqual(list(app.engine.cmds.queue), [("vtx_open", ()), ("vtx_scan", ())])
        app.engine._drain_cmds()
        self.assertEqual(app.state.mode, "VTX")
        self.assertTrue(app.state.vtx_scanning)

    def test_aircraft_switch_then_frequency_entry_does_not_filter_aircraft(self):
        app, _ = self.app("ADSB")
        for key in ("F3", "f", "5", "8", "0", "0", "ENTER"):
            app.handle_key(key)
        self.assertEqual(app._aircraft_filter, "all")
        self.assertIsNone(app.tune_entry)
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(list(app.engine.cmds.queue), [("tune", (5800.0,))])
        app.engine._drain_cmds()
        self.assertEqual((app.state.profile, app.state.centre_mhz), (C5_PROFILE, 5800.0))
        self.assertEqual(app._aircraft_filter, "all")

    def test_typed_frequency_handoff_then_video_key_uses_c5(self):
        app, _ = self.app()
        for key in ("f", "5", "8", "8", "0", "ENTER", "6"):
            app.handle_key(key)
        self.assertEqual(list(app.engine.cmds.queue), [("tune", (5880.0,))])
        self.assertIsNone(app.panel)
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual((app.state.profile, app.state.centre_mhz), (C5_PROFILE, 5880.0))
        self.assertEqual(app.panel.kind, "vtx")
        self.assertEqual(list(app.engine.cmds.queue), [("vtx_open", ())])

    def test_same_receiver_frequency_keeps_immediate_input(self):
        app, _ = self.app()
        for key in ("f", "9", "9", "ENTER", "6"):
            app.handle_key(key)
        self.assertIsNone(app._receiver_request)
        self.assertEqual(list(app.engine.cmds.queue), [("tune", (99.0,)), ("mode", ("AM",))])

    def test_band_handoff_then_video_key_uses_destination_profile(self):
        app, _ = self.app()
        app.state.band = "ism"  # Last AIO preset; next band belongs to C5.
        app.handle_key("2")
        app.handle_key("6")
        self.assertEqual(list(app.engine.cmds.queue), [("band_next", ())])
        self.assertIsNone(app.panel)
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual((app.state.profile, app.state.mode, app.state.band), (C5_PROFILE, "PANO", "2.4"))
        self.assertEqual(app.panel.kind, "vtx")
        self.assertEqual(list(app.engine.cmds.queue), [("vtx_open", ())])

    def test_stream_receipt_waits_for_final_cleanup_before_replaying_keys(self):
        app, _ = self.app()
        app.engine._streaming = True
        app.handle_key("F3")
        app.handle_key("6")
        receipt = app._receiver_request
        app.engine._drain_cmds()
        self.assertFalse(receipt.is_set())
        app.draw()
        self.assertIsNone(app.panel)
        self.assertEqual(app.state.profile, AIOV2_PROFILE)
        app.engine._streaming = False
        app.engine._apply_deferred()
        self.assertTrue(receipt.is_set())
        app.draw()
        self.assertEqual(app.panel.kind, "vtx")

    def test_repeated_switches_preserve_buffered_key_order(self):
        app, _ = self.app()
        for key in ("F3", "F3", "f", "9", "9", "ENTER"):
            app.handle_key(key)
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(app.state.profile, C5_PROFILE)
        self.assertIsNone(app.tune_entry)
        self.assertEqual(list(app.engine.cmds.queue), [("receiver_next", ())])
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(app.state.profile, AIOV2_PROFILE)
        self.assertEqual(list(app.engine.cmds.queue), [("tune", (99.0,))])

    def test_failed_handoff_uses_profile_actually_retained(self):
        app, radios = self.app()
        radios["aiov2"].close.side_effect = HogError("stop unconfirmed")
        app.handle_key("F3")
        app.handle_key("6")
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(app.state.profile, AIOV2_PROFILE)
        self.assertIsNone(app.panel)
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("AM",))])
        self.assertIn("stop unconfirmed", app.state.error)

    def test_failed_deferred_destination_open_releases_buffered_input(self):
        app, radios = self.app()
        radios["c5"].open.side_effect = HogError("C5 unplugged")
        app.engine._streaming = True
        app.handle_key("F3")
        app.handle_key("f")
        receipt = app._receiver_request
        app.engine._drain_cmds()
        self.assertFalse(receipt.is_set())
        app.engine._streaming = False
        app.engine._apply_deferred()
        app.draw()
        self.assertTrue(receipt.is_set())
        self.assertIsNone(app._receiver_request)
        self.assertFalse(app._receiver_keys)
        self.assertEqual(app.tune_entry, "")
        self.assertIn("C5 unplugged", app.state.error)

    def test_source_recovery_failure_releases_deferred_receipt_and_allows_retry(self):
        app, _ = self.app()
        app.handle_key("F3")
        app.handle_key("6")
        receipt = app._receiver_request

        def source_failed():
            app.engine._streaming = True
            app.engine._drain_cmds()
            app.engine._streaming = False
            app.state.connected = False
            app.state.error = "resync failed: receiver unplugged"
            return True  # Acquisition gave up and would normally reconnect.

        with patch.object(app.engine, "_serve", side_effect=source_failed), \
                patch.object(app.engine, "_wait", return_value=False):
            app.engine.run()
        self.assertTrue(receipt.is_set())
        self.assertIsNone(app.engine._pending_route)
        app.draw()
        self.assertIsNone(app._receiver_request)
        self.assertFalse(app._receiver_keys)
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("AM",))])
        self.assertIn("resync failed", app.state.error)
        app.handle_key("F3")
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(app.state.profile, C5_PROFILE)
        self.assertTrue(app.state.connected)
        self.assertIsNone(app._receiver_request)

    def test_handoff_keeps_quit_and_resize_responsive_and_bounds_input(self):
        for key in ("q", "F10", "CTRL-C"):
            with self.subTest(key=key):
                app, _ = self.app()
                app.handle_key("F3")
                for _ in range(RECEIVER_KEY_LIMIT + 10):
                    app.handle_key("RIGHT")
                self.assertEqual(len(app._receiver_keys), RECEIVER_KEY_LIMIT)
                app.resized = True
                with patch("hog.screen.os.get_terminal_size", return_value=(60, 18)):
                    app.handle_key("h")
                self.assertEqual((app.scr.w, app.scr.h), (60, 18))
                self.assertFalse(app.resized)
                app.handle_key(key)
                self.assertTrue(app.quit)
                self.assertFalse(app._receiver_keys)

    def test_mouse_does_not_use_previous_receivers_plot_during_handoff(self):
        app, _ = self.app()
        app._plot = (1, 2, 11, 5, 88, 108)
        app.handle_key("F3")
        app._handle_mouse(0, 8, 4, True)
        app._flush_pointer_tune()
        self.assertEqual(list(app.engine.cmds.queue), [("receiver_next", ())])

    def test_f2_keeps_feature_menu_and_f3_is_only_available_with_routes(self):
        app, _ = self.app()
        app.handle_key("F2")
        self.assertEqual(app.panel.kind, "features")
        app.handle_key("ESC")
        app.state.receiver_profiles = ()
        app.handle_key("F3")
        self.assertIsNone(app._receiver_request)
        self.assertTrue(app.engine.cmds.empty())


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
                        patch("hog.proto.find_port", return_value=None), \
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
                    patch("hog.aiov2.device_count", return_value=0), \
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
