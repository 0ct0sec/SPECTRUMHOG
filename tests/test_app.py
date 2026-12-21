# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Terminal lifecycle, buffered input, and stable menu selections."""
import os
import signal
import tempfile
import termios
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.app import App, CONTROL_SEQUENCE_LIMIT, KEYMAP
from tests.help_assertions import logical_text, rendered_segments
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE


class AppTests(unittest.TestCase):
    def app(self):
        app = App(lambda: None, demo=True, size=(100, 32), headless=True)
        self.addCleanup(app.scr.out.close)
        return app

    def interactive_app(self):
        app = self.app()
        app.headless = False
        app.engine = Mock()
        app._setup_tty = Mock()
        app._restore_tty = Mock()
        app.scr.enter = Mock()
        app.scr.leave = Mock()
        app.splash = Mock()
        app.draw = Mock()
        return app

    def assert_stopped(self, app):
        app.engine.post.assert_any_call("quit")
        app.engine.join.assert_called_once_with(timeout=3.0)
        app._restore_tty.assert_called_once_with()

    def test_capture_preview_refreshes_after_buffered_band_and_rate_controls(self):
        app = self.app()
        app.state.connected = True
        app.handle_key("2")
        app.handle_key("r")
        app.handle_key("c")
        self.assertIn("2437 MHz, rate 80 MS/s", app.overlay.lines[0])
        app.engine._drain_cmds()
        app.draw()
        self.assertIn("5530 MHz, rate 40 MS/s", app.overlay.lines[0])
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("capture", (16384, 5530, 1)))

    def test_capture_uses_the_settings_last_shown_even_if_the_engine_advances(self):
        app = self.app()
        app.state.connected = True
        app.state.centre_mhz = 2412.4
        app.handle_key("c")
        app.draw()
        self.assertIn("2412 MHz, rate 80 MS/s", app.overlay.lines[0])
        app.engine._apply("centre", (5180,))
        app.engine._apply("rate", (4,))
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("capture", (16384, 2412, 0)))

    def test_quit_keys_work_during_the_splash(self):
        for key in ("q", "CTRL-C", "F10"):
            with self.subTest(key=key):
                app = self.interactive_app()
                app._read_key = Mock(side_effect=[key])
                app.run(frames=1)
                self.assertTrue(app.quit)
                app.draw.assert_not_called()
                app._read_key.assert_called_once_with(0.05)
                app.scr.leave.assert_called_once_with()
                self.assert_stopped(app)

    def test_first_splash_key_opens_help(self):
        app = self.interactive_app()
        app._read_key = Mock(side_effect=["h", None])
        painted = []
        app.draw.side_effect = lambda: painted.append((app.overlay_kind, app.overlay, app.panel))
        app.run(frames=1)
        self.assertEqual(painted[0][0], "help")
        self.assertIsNotNone(painted[0][1])
        self.assertTrue(painted[0][2].closed)
        self.assertIsNone(app.panel)
        app.draw.assert_called_once_with()
        self.assert_stopped(app)

    def test_main_loop_quit_does_not_draw_or_drain_more_input(self):
        app = self.interactive_app()
        app._read_key = Mock(side_effect=["h", "CTRL-C"])
        app.run(frames=1)
        self.assertTrue(app.quit)
        self.assertEqual(app._read_key.call_count, 2)
        app.draw.assert_not_called()
        self.assert_stopped(app)

    def test_continuous_drag_repaints_and_tunes_without_losing_the_next_event(self):
        app = self.interactive_app()
        app._plot = (0, 4, 3, 1, 2412, 2462)
        drag = [("mouse", 32, x, 5, True) for x in (1, 2, 3)]
        app._read_key = Mock(side_effect=["CTRL-L", *drag, None, "CTRL-C"])
        painted = []
        app.draw.side_effect = lambda: painted.append(app.engine.post.call_args.args)
        with patch("hog.app.INPUT_BATCH_LIMIT", 2):
            app.run()
        self.assertEqual(painted, [("centre", 2437), ("centre", 2462)])
        self.assert_stopped(app)

    def test_startup_failures_restore_the_terminal_and_stop_the_engine(self):
        for stage in ("setup", "enter", "splash"):
            with self.subTest(stage=stage):
                app = self.interactive_app()
                target = {"setup": app._setup_tty, "enter": app.scr.enter,
                          "splash": app.splash}[stage]
                target.side_effect = OSError(stage)
                with self.assertRaisesRegex(OSError, stage):
                    app.run(frames=1)
                self.assert_stopped(app)
                if stage == "setup":
                    app.scr.leave.assert_not_called()
                else:
                    app.scr.leave.assert_called_once_with()

    def test_failed_dump_still_restores_the_terminal(self):
        app = self.interactive_app()
        app._read_key = Mock(side_effect=["q"])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(OSError):
                app.run(frames=1, dump=directory)
        app.scr.leave.assert_called_once_with()
        self.assert_stopped(app)

    def test_failed_screen_cleanup_still_restores_tty_and_joins(self):
        app = self.interactive_app()
        app._read_key = Mock(side_effect=["q"])
        app.scr.leave.side_effect = OSError("output closed")
        with self.assertRaisesRegex(OSError, "output closed"):
            app.run(frames=1)
        self.assert_stopped(app)

    def test_failed_panel_cleanup_still_stops_the_engine(self):
        app = self.app()
        app.engine = Mock()
        app.draw = Mock()
        app.panel = Mock()
        app.panel.close.side_effect = OSError("panel cleanup")
        with self.assertRaisesRegex(OSError, "panel cleanup"):
            app.run(frames=1)
        app.engine.post.assert_called_once_with("quit")
        app.engine.join.assert_called_once_with(timeout=3.0)

    def test_failed_gps_worker_start_releases_session_resources(self):
        app = self.app()
        app.state.profile = AIOV2_PROFILE
        app.gps_endpoint = ("localhost", 2947)
        app.engine = Mock()
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            with self.assertRaisesRegex(RuntimeError, "can't start new thread"):
                app.run(frames=1)
        self.assertFalse(app._running)
        self.assertTrue(app.scr.out.closed)
        app.engine.start.assert_not_called()

    def test_headless_run_closes_its_owned_output(self):
        app = self.app()
        app.engine = Mock()
        with patch("hog.app.time.sleep"):
            app.run(frames=1)
        self.assertTrue(app.scr.out.closed)
        app.engine.post.assert_called_once_with("quit")
        app.engine.join.assert_called_once_with(timeout=3.0)

    def test_aio_preloads_map_before_acquisition_in_every_startup_mode(self):
        # No receiver position is available yet. A first GPS fix, or a later
        # switch from audio to aircraft, must not decode the large map JSON
        # while the receiver's bounded I/Q queue is filling.
        for mode in AIOV2_PROFILE.modes:
            with self.subTest(mode=mode):
                app = self.app()
                app.state.profile = AIOV2_PROFILE
                app.state.mode = mode
                app.engine = Mock()
                app.draw = Mock()
                events = []
                app.engine.start.side_effect = lambda: events.append("acquire")
                with patch("hog.app.aircraft_map_data.preload", side_effect=lambda: events.append("map")), \
                        patch("hog.app.time.sleep"):
                    app.run(frames=1)
                self.assertEqual(events, ["map", "acquire"])

    def test_c5_starts_without_loading_the_aircraft_map(self):
        app = self.app()
        app.engine = Mock()
        app.draw = Mock()
        with patch("hog.app.aircraft_map_data.preload") as preload, patch("hog.app.time.sleep"):
            app.run(frames=1)
        preload.assert_not_called()
        app.engine.start.assert_called_once_with()

    def test_c5_with_an_aio_route_preloads_map_before_acquisition(self):
        app = self.app()
        app.state.receiver_profiles = (app.state.profile, AIOV2_PROFILE)
        app.engine = Mock()
        app.draw = Mock()
        events = []
        app.engine.start.side_effect = lambda: events.append("acquire")
        with patch("hog.app.aircraft_map_data.preload", side_effect=lambda: events.append("map")), \
                patch("hog.app.time.sleep"):
            app.run(frames=1)
        self.assertEqual(events, ["map", "acquire"])

    def test_terminal_settings_and_existing_resize_handler_are_restored(self):
        app = self.app()
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        saved = termios.tcgetattr(slave)
        original_handler = signal.getsignal(signal.SIGWINCH)
        self.addCleanup(signal.signal, signal.SIGWINCH, original_handler)
        previous_handler = lambda *_: None
        signal.signal(signal.SIGWINCH, previous_handler)
        try:
            with patch("hog.app.sys.stdin") as stdin:
                stdin.fileno.return_value = slave
                app._setup_tty()
            self.assertNotEqual(termios.tcgetattr(slave), saved)
            self.assertIsNot(signal.getsignal(signal.SIGWINCH), previous_handler)
        finally:
            app._restore_tty()
        self.assertEqual(termios.tcgetattr(slave), saved)
        self.assertIs(signal.getsignal(signal.SIGWINCH), previous_handler)
        app._restore_tty()  # Cleanup is safe after a partial or finished setup.

    def test_wifi_selection_uses_the_network_shown_in_the_menu(self):
        app = self.app()
        first = ("aa:aa:aa:aa:aa:aa", 2412, -30, 20, "first")
        second = ("bb:bb:bb:bb:bb:bb", 5180, -40, 80, "second")
        app.state.aps = [first, second]
        app.open_overlay("aps")
        self.assertIn("first", app.overlay.lines[app.overlay.selected])
        app.state.aps = [second, first]
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("tune", (2412.0,)))
        self.assertTrue(app.engine.cmds.empty())

    def test_frequency_entry_resolves_after_buffered_band_and_mode_changes(self):
        for prior in ("2", "4"):
            with self.subTest(prior=prior):
                app = self.app()
                for key in (prior, "f", "2", "4", "1", "2", "ENTER"):
                    app.handle_key(key)
                app.engine._drain_cmds()
                self.assertEqual(app.state.centre_mhz, 2412)
                self.assertEqual(app.state.band, "2.4")
                self.assertEqual(app.state.mode, "PANO" if prior == "2" else "LIVE")

    def measured_app(self):
        app = self.app()
        app.state.pano = np.full(600, -60.0)
        app.state.pano[140:230] = -20.0
        app.state.pano_rows = 1
        app.state.pano_measurement = app.engine._measure_spectrum(
            app.state.pano, app.state.pano_f0, app.state.pano_f1, "pano", time.monotonic())
        app.state.paused = True
        app.state.aps = [("aa:bb:cc:dd:ee:ff", 2437, -40, 20, "Cafe")]
        app.draw()
        self.assertEqual(len(app.signals), 1)
        return app

    def test_paused_spectrum_measurements_return_after_visiting_ble(self):
        app = self.measured_app()
        expected_signals, expected_channels = app.signals, app.channels
        count = app._occ.count()
        app.handle_key("4")
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(app.signals, [])
        self.assertEqual(app.channels, [])
        app.handle_key("1")
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(app.signals, expected_signals)
        self.assertEqual(app.channels, expected_channels)
        self.assertEqual(app._occ.count(), count)

    def test_same_sized_survey_relabels_paused_signals_without_recounting(self):
        app = self.measured_app()
        self.assertEqual(app.signals[0].near, "Cafe")
        count = app._occ.count()
        app.state.aps = [("aa:bb:cc:dd:ee:ff", 2437, -40, 20, "Renamed")]
        app.draw()
        self.assertEqual(app.signals[0].near, "Renamed")
        self.assertEqual(app._occ.count(), count)

    def test_zero_temperature_is_displayed_only_while_connected(self):
        app = self.app()
        app.scr.resize((180, 32))
        app.state.temperature = 0.0
        app.state.connected = True
        app.draw()
        self.assertIn("0.0°C", app.scr.dump_text())
        app.state.connected = False
        app.draw()
        self.assertNotIn("°C", app.scr.dump_text())

    def test_frame_does_not_copy_inactive_device_tables(self):
        for profile, mode in ((C5_PROFILE, "LIVE"), (C5_PROFILE, "WIFI"),
                              (AC1200_PROFILE, "BLE"), (AC1200_PROFILE, "WIFI")):
            with self.subTest(profile=profile.key, mode=mode):
                app = self.app()
                s = app.state
                s.profile, s.mode = profile, mode
                hidden = Mock(spec=dict)
                hidden.items.side_effect = hidden.keys.side_effect = AssertionError("copied inactive table")
                if mode != "BLE":
                    s.ble_devices = s.bt_devices = hidden
                if profile is C5_PROFILE or mode != "WIFI":
                    s.wifi_details = s.wifi_clients = s.wifi_handshakes = s.wifi_busy = hidden
                app.draw()

    def test_ble_frame_keeps_a_coherent_snapshot_during_packet_updates(self):
        app = self.app()
        app.state.mode = "BLE"
        app.state.ble_packets = 1
        key = ("aa:bb:cc:dd:ee:ff", False)
        device = {"addr": key[0], "type": "ADV_IND", "rssi": -40, "count": 1,
                  "crc_ok": 1, "name": "first", "vendor": "", "last": time.time()}
        app.state.ble_devices = {key: device}
        snapshot_taken, updated = threading.Event(), threading.Event()

        def receive_packet():
            if snapshot_taken.wait(1):
                with app.lock:
                    device.update(rssi=-80, count=2, crc_ok=2, name="second")
                    app.state.ble_packets = 2
                updated.set()

        render = app._draw_ble

        def render_after_update(*args):
            snapshot_taken.set()
            self.assertTrue(updated.wait(1), "receiver could not update between snapshot and rendering")
            render(*args)

        worker = threading.Thread(target=receive_packet)
        worker.start()
        try:
            with patch.object(app, "_draw_ble", side_effect=render_after_update) as draw_ble:
                app.draw()
            captured = draw_ble.call_args.args[4][key]
            self.assertEqual((captured["count"], captured["crc_ok"], captured["rssi"]), (1, 1, -40))
            self.assertEqual(device["count"], 2)
            self.assertIn("first", app.scr.dump_text())
            self.assertNotIn("second", app.scr.dump_text())
            self.assertIn("packets 1", app.scr.dump_text())
        finally:
            snapshot_taken.set()
            worker.join(timeout=1)

    def test_paused_waterfall_ages_instead_of_claiming_its_newest_row_is_current(self):
        app = self.measured_app()
        for timestamp in (1.0, 2.0, 10.0):
            app.wf.push(np.full(app.wf.width, -50.0), timestamp=timestamp)
        with patch("hog.app.time.monotonic", return_value=20.0):
            app.draw()
        text = app.scr.dump_text()
        self.assertIn("10s", text)
        self.assertIn("19s", text)
        self.assertNotIn("now", text)

    def test_pending_waterfall_uses_time_of_last_data_when_flush_is_delayed(self):
        app = self.measured_app()
        app._wf_last = 10.0
        app.state.wf_acc = np.full(600, -50.0)
        with patch("hog.app.time.monotonic", return_value=10.1):
            app.draw()
        self.assertEqual(app.wf.count, 0)
        with patch("hog.app.time.monotonic", return_value=20.0):
            app.draw()
        self.assertEqual(app.wf.count, 1)
        self.assertAlmostEqual(app.wf.age_at(0, 20.0), 9.9)

    def test_ble_discards_pending_spectrum_without_refreshing_old_history(self):
        app = self.measured_app()
        app.wf.push(np.full(app.wf.width, -60.0), timestamp=9.0)
        app._wf_last = 10.0
        app.state.wf_acc = np.full(600, -20.0)
        with patch("hog.app.time.monotonic", return_value=10.1):
            app.draw()
        self.assertIsNotNone(app._wf_pending)
        app.state.mode = "BLE"
        app.draw()
        self.assertIsNone(app._wf_pending)
        app.state.mode = "PANO"
        with patch("hog.app.time.monotonic", return_value=20.0):
            app.draw()
        self.assertEqual(app.wf.count, 1)
        self.assertEqual(app.wf.age_at(0, 20.0), 11.0)

    def test_acquisition_changes_drop_pending_rows_from_previous_settings(self):
        changes = (("gain", 60), ("bandwidth", 16), ("rate", 3),
                   ("nfft", 256), ("navg", 8), ("continuous", True))
        for field, value in changes:
            with self.subTest(field=field):
                app = self.app()
                app.state.mode = "LIVE"
                app.state.live = np.full(512, -60.0)
                app.state.live_f0, app.state.live_f1 = 2400.0, 2480.0
                app.draw()
                app._wf_last = 10.0
                app.state.wf_acc = np.full(512, 50.0)
                with patch("hog.app.time.monotonic", return_value=10.1):
                    app.draw()
                self.assertIsNotNone(app._wf_pending)
                setattr(app.state, field, value)
                with patch("hog.app.time.monotonic", return_value=10.15):
                    app.draw()
                self.assertIsNone(app._wf_pending)
                app.state.wf_acc = np.full(512, -60.0)
                with patch("hog.app.time.monotonic", return_value=10.3):
                    app.draw()
                np.testing.assert_array_equal(app.wf.row_at(0), np.full(app.wf.width, -60.0))

    def test_continuous_waterfall_uses_effective_receiver_settings(self):
        for field, value, keys in (("rate", 1, "r"), ("nfft", 512, "nn"), ("navg", 8, "v")):
            with self.subTest(field=field):
                app = self.app()
                s = app.state
                s.mode, s.continuous = "LIVE", True
                s.live = np.full(256, -60.0)
                s.live_f0, s.live_f1 = 2432.0, 2442.0
                s.live_measurement = app.engine._measure_spectrum(s.live, s.live_f0, s.live_f1, "cont", 100)
                with patch("hog.app.time.monotonic", return_value=100):
                    app.draw()
                app.wf.push(np.full(app.wf.width, -50.0), timestamp=99)
                app._wf_pending = np.full(app.wf.width, -40.0)
                app._wf_pending_time, app._wf_last = 100, 100
                for key in keys:
                    app.handle_key(key)
                app.engine._drain_cmds()
                self.assertEqual(getattr(s, field), value)
                with patch("hog.app.time.monotonic", return_value=100.1):
                    app.draw()
                self.assertEqual(app.wf.count, 1)
                self.assertAlmostEqual(app.wf.age_at(0, 100.1), 1.1)
                np.testing.assert_array_equal(app._wf_pending, np.full(app.wf.width, -40.0))

                # An actually different continuous sample rate still clears
                # both history and the pending row from the previous span.
                s.rate = 4
                with patch("hog.app.time.monotonic", return_value=100.15):
                    app.draw()
                self.assertEqual(app.wf.count, 0)
                self.assertIsNone(app._wf_pending)

    def test_device_errors_are_rendered_as_text(self):
        app = self.app()
        app.state.error = "ERR \x1b[2J\n\x07"
        app.draw()
        self.assertIn("ERR ?[2J??", app.scr.dump_text())
        self.assertFalse(any(ord(c[0]) < 32 for row in app.scr.cells for c in row))

    def test_small_terminal_warning_preserves_state_until_layout_fits(self):
        app = self.measured_app()
        app.open_overlay("signals")
        overlay = app.overlay
        pending = np.full(600, -50.0)
        app.state.wf_acc = pending
        app.scr.resize((25, 8))
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("Resize to at least 40x12", text)
        self.assertIn("q quit", text)
        self.assertIsNone(app._plot)
        self.assertIs(app.state.wf_acc, pending)
        self.assertIs(app.overlay, overlay)
        app.scr.resize((100, 32))
        app.draw()
        self.assertIn("SIGNALS", app.scr.dump_text())
        self.assertIsNotNone(app._plot)
        self.assertIsNone(app.state.wf_acc)

    def test_resize_warning_keeps_the_target_and_quit_key_on_short_screens(self):
        app = self.app()
        for size in ((20, 6), (15, 3), (9, 2), (6, 2), (13, 1), (7, 1), (100, 1)):
            with self.subTest(size=size):
                app.scr.resize(size)
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("40x12", text)
                self.assertIn("q", text)

    def test_tiny_terminal_splash_and_modes_remain_clipped(self):
        app = self.app()
        for size in ((1, 1), (25, 8), (100, 5)):
            with self.subTest(size=size):
                app.scr.resize(size)
                app.splash()
                for mode in ("PANO", "LIVE", "BLE", "WIFI"):
                    app.state.mode = mode
                    app.draw()
                    self.assertEqual(len(app.scr.cells), size[1])
                    self.assertTrue(all(len(row) == size[0] for row in app.scr.cells))
                app.handle_key("CTRL-C")
                self.assertTrue(app.quit)

    def test_small_terminal_quit_overrides_hidden_modal_input(self):
        for modal in ("overlay", "frequency"):
            with self.subTest(modal=modal):
                app = self.app()
                if modal == "overlay":
                    app.open_overlay("survey")
                else:
                    app.tune_entry = "2412"
                overlay, entry = app.overlay, app.tune_entry
                app.scr.resize((25, 8))
                app.draw()
                for key in ("ENTER", "G", "2", "ESC"):
                    app.handle_key(key)
                self.assertTrue(app.engine.cmds.empty())
                self.assertIs(app.overlay, overlay)
                self.assertEqual(app.tune_entry, entry)
                app.handle_key("q")
                self.assertTrue(app.quit)

    def test_resize_during_input_wait_applies_before_the_next_draw(self):
        app = self.interactive_app()
        app.draw = App.draw.__get__(app)
        keys = iter(("h", None))

        def read_key(timeout):
            key = next(keys)
            if key is None:
                app.resized = True
            return key

        app._read_key = read_key
        with patch("hog.screen.os.get_terminal_size", return_value=(25, 8)):
            app.run(frames=1)
        self.assertEqual((app.scr.w, app.scr.h), (25, 8))
        self.assertIn("Resize to at least 40x12", app.scr.dump_text())
        self.assertFalse(app.resized)

    def test_resize_during_flush_remains_pending(self):
        for size in ((25, 8), (100, 32)):
            with self.subTest(size=size):
                app = self.app()
                app.scr.resize(size)
                with patch.object(app.scr, "flush", side_effect=lambda: setattr(app, "resized", True)):
                    app.draw()
                self.assertTrue(app.resized)

    def test_channel_menu_expires_occupancy_when_acquisition_is_paused(self):
        app = self.measured_app()
        app.open_overlay("channels")
        self.assertIn("1/8s", app.overlay.title)
        with patch("hog.app.time.monotonic", return_value=time.monotonic() + 9):
            app.open_overlay("channels")
        self.assertIn("0/8s", app.overlay.title)
        self.assertFalse(any("%" in line for line in app.overlay.lines))

    def test_split_mouse_packet_keeps_the_following_key(self):
        app = self.app()
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        app.fd = read_fd
        os.write(write_fd, b"\x1b[<0;10;")
        self.assertIsNone(app._read_key(0))
        os.write(write_fd, b"5Mq")
        self.assertEqual(app._read_key(0.1), ("mouse", 0, 10, 5, True))
        self.assertEqual(app._read_key(0), "q")

    def test_busy_frames_can_finish_escape_and_split_arrows(self):
        app = self.app()
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        app.fd = read_fd
        for suffix, key in ((b"", "ESC"), (b"[A", "UP")):
            os.write(write_fd, b"\x1b")
            self.assertIsNone(app._read_key(0))
            os.write(write_fd, suffix)
            self.assertEqual(app._read_key(0), key)

    def test_input_eof_requests_quit_even_during_an_escape_sequence(self):
        for pending in (b"", b"\x1b[", b"\x1b[<0;10;"):
            with self.subTest(pending=pending):
                app = self.app()
                read_fd, write_fd = os.pipe()
                self.addCleanup(os.close, read_fd)
                app.fd = read_fd
                app._keybuf = pending
                os.close(write_fd)
                key = app._read_key(0.1)
                self.assertEqual(key, "CTRL-C")
                self.assertEqual(app._keybuf, b"")
                app.handle_key(key)
                self.assertTrue(app.quit)

    def test_linux_console_function_keys_are_recognised(self):
        app = self.app()
        for sequence, expected in ((b"\x1b[[A", "F1"), (b"\x1b[[B", "F2"), (b"\x1b[[E", "F5")):
            with self.subTest(sequence=sequence):
                app._keybuf = sequence + b"q"
                self.assertEqual(app._pop_key(0), expected)
                self.assertEqual(app._pop_key(0), "q")
        # A truncated prefix waits for its final byte instead of leaking a letter.
        app._keybuf = b"\x1b[["
        self.assertIsNone(app._pop_key(0))
        self.assertEqual(app._keybuf, b"\x1b[[")
        app._keybuf = b"\x1b[[A"
        app.handle_key(app._pop_key(0))
        self.assertEqual(app.overlay_kind, "help")

    def test_unsupported_terminal_keys_do_not_become_app_commands(self):
        sequences = (b"\x1b[1;2C", b"\x1b[1;5D", b"\x1b[32;100R", b"\x1bO1;2P")
        for sequence in sequences:
            with self.subTest(sequence=sequence):
                app = self.app()
                app._keybuf = sequence + b"q"
                key = app._pop_key(0)
                self.assertEqual(key, "q")
                app.handle_key(key)
                self.assertTrue(app.quit)
                self.assertTrue(app.engine.cmds.empty())
                self.assertTrue(app.auto_range)
                self.assertEqual(app.lo_db, -70)

    def test_known_terminal_keys_survive_every_input_split(self):
        app = self.app()
        for sequence, expected in KEYMAP.items():
            if not sequence.startswith("\x1b") or len(sequence) == 1:
                continue
            raw = sequence.encode("ascii")
            for cut in range(1, len(raw)):
                with self.subTest(sequence=sequence, cut=cut):
                    app.fd = 42
                    app._keybuf = raw[:cut]
                    self.assertIsNone(app._pop_key(0))
                    if cut >= 2:
                        # Framing has arrived, so repeated terminal timeouts
                        # cannot turn the delayed suffix into ordinary keys.
                        with patch("hog.app.select.select", return_value=([], [], [])):
                            for _ in range(2):
                                self.assertIsNone(app._pop_key(0.03))
                        self.assertEqual(app._keybuf, raw[:cut])
                    app._keybuf += raw[cut:] + b"q"
                    self.assertEqual(app._pop_key(0), expected)
                    self.assertEqual(app._pop_key(0), "q")

    def test_unknown_terminal_key_can_complete_in_the_next_read(self):
        app = self.app()
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        app.fd = read_fd
        os.write(write_fd, b"\x1b[1;5")
        self.assertIsNone(app._read_key(0))
        os.write(write_fd, b"Cq")
        self.assertEqual(app._read_key(0.1), "q")
        self.assertEqual(app._keybuf, b"")

    def test_delayed_terminal_parameters_never_become_shortcuts(self):
        for prefix, suffix in ((b"\x1b[1;", b"5C"), (b"\x1bO1;", b"2P"),
                               (b"\x1b[32;", b"100R")):
            with self.subTest(prefix=prefix):
                app = self.app()
                read_fd, write_fd = os.pipe()
                self.addCleanup(os.close, read_fd)
                self.addCleanup(os.close, write_fd)
                app.fd = read_fd
                os.write(write_fd, prefix)
                self.assertIsNone(app._read_key(0.01))
                self.assertEqual(app._keybuf, prefix)
                os.write(write_fd, suffix + b"h")
                app.handle_key(app._read_key(0.1))
                self.assertEqual(app.overlay_kind, "help")
                self.assertTrue(app.engine.cmds.empty())
                self.assertEqual(app._keybuf, b"")

    def test_truncated_terminal_sequence_preserves_interrupt_and_new_escape(self):
        for suffix, expected in ((b"\x03", "CTRL-C"), (b"\x1b[A", "UP")):
            with self.subTest(suffix=suffix):
                app = self.app()
                app._keybuf = b"\x1b[1;5" + suffix
                self.assertEqual(app._pop_key(0), expected)
                self.assertEqual(app._keybuf, b"")

    def test_incomplete_mouse_packet_does_not_swallow_quit_or_new_escape(self):
        for suffix, expected in ((b"q", "q"), (b"\x03", "CTRL-C"),
                                 (b"\x1b[A", "UP")):
            with self.subTest(suffix=suffix):
                app = self.app()
                app._keybuf = b"\x1b[<0;10;" + suffix
                self.assertEqual(app._pop_key(0), expected)
                self.assertEqual(app._keybuf, b"")

    def test_delayed_mouse_packet_retains_coordinates_and_following_key(self):
        packet = b"\x1b[<0;10;5M"
        for cut in range(2, len(packet)):
            with self.subTest(cut=cut):
                app = self.app()
                app.fd = 42
                app._keybuf = packet[:cut]
                with patch("hog.app.select.select", return_value=([], [], [])):
                    for _ in range(2):
                        self.assertIsNone(app._pop_key(0.03))
                self.assertEqual(app._keybuf, packet[:cut])
                app._keybuf += packet[cut:] + b"q"
                self.assertEqual(app._pop_key(0), ("mouse", 0, 10, 5, True))
                self.assertEqual(app._pop_key(0), "q")
                self.assertEqual(app._keybuf, b"")

    def test_oversized_terminal_packets_discard_parameters_until_the_terminator(self):
        for prefix, final in ((b"\x1b[", b"C"), (b"\x1bO", b"P"),
                              (b"\x1b[<", b"M"), (b"\x1b[<", b"m")):
            for split in (False, True):
                with self.subTest(prefix=prefix, final=final, split=split):
                    app = self.app()
                    params = b"1;" * CONTROL_SEQUENCE_LIMIT
                    app._keybuf = prefix + params
                    if split:
                        self.assertIsNone(app._pop_key(0))
                        for _ in range(3):
                            self.assertEqual(app._keybuf, b"")
                            app._keybuf += params
                            self.assertIsNone(app._pop_key(0))
                    app._keybuf += b"5" + final + b"h"
                    app.handle_key(app._pop_key(0))
                    self.assertEqual(app.overlay_kind, "help")
                    self.assertTrue(app.engine.cmds.empty())
                    self.assertEqual(app._keybuf, b"")
                    self.assertIsNone(app._discard_sequence)

    def test_oversized_terminal_packets_preserve_interrupt_new_escape_and_eof(self):
        for prefix in (b"\x1b[", b"\x1bO", b"\x1b[<"):
            for suffix, expected in ((b"\x03", "CTRL-C"), (b"\x1b[A", "UP"),
                                     (b"\x1b[200~98.5\x1b[201~", ("paste", b"98.5")),
                                     (b"", "CTRL-C")):
                with self.subTest(prefix=prefix, suffix=suffix):
                    app = self.app()
                    app._keybuf = prefix + b"1;" * CONTROL_SEQUENCE_LIMIT
                    self.assertIsNone(app._pop_key(0))
                    read_fd, write_fd = os.pipe()
                    self.addCleanup(os.close, read_fd)
                    app.fd = read_fd
                    os.write(write_fd, suffix)
                    os.close(write_fd)
                    self.assertEqual(app._read_key(0.1), expected)
                    self.assertEqual(app._keybuf, b"")
                    self.assertIsNone(app._discard_sequence)

    def test_auto_range_keeps_a_burst_and_the_peak_hold_inside_the_plot(self):
        app = self.app()
        app.state.pano = np.full(600, -60.0)
        app.state.pano_peak = np.full(600, -60.0)
        app.state.pano_rows = 1
        app.state.pano_measurement = app.engine._measure_spectrum(
            app.state.pano, app.state.pano_f0, app.state.pano_f1, "pano", time.monotonic())
        for _ in range(6):
            app.draw()
        self.assertLess(app.hi_db, -30.0)
        app.state.pano[300:320] = -5.0
        app.draw()
        self.assertGreater(app.hi_db, -5.0)
        self.assertNotIn("█", app.scr.dump_text().split("\n")[2])
        app.state.pano[300:320] = -60.0
        app.state.pano_peak[300:320] = -5.0
        app.draw()
        self.assertGreater(app.hi_db, -5.0)
        self.assertNotIn("▔", app.scr.dump_text().split("\n")[2])
        for _ in range(40):
            app.draw()
        self.assertGreater(app.hi_db, -5.0)
        app.state.pano_peak[300:320] = -60.0
        for _ in range(40):
            app.draw()
        self.assertLess(app.hi_db, -30.0)

    def test_auto_range_key_settles_at_once(self):
        app = self.measured_app()
        app.state.paused = False
        app.handle_key("{")
        app.handle_key("{")
        manual_hi = app.hi_db
        app.handle_key("z")
        app.draw()
        self.assertTrue(app.auto_range)
        self.assertNotAlmostEqual(app.hi_db, 0.85 * manual_hi + 0.15 * -12.0, places=1)
        self.assertAlmostEqual(app.hi_db, -12.0)

    def test_help_overlay_relayouts_for_the_new_width(self):
        app = self.app()
        app.scr.resize((124, 27))
        app.handle_key("h")
        app.draw()
        wide = app.overlay.lines
        self.assertTrue(all(isinstance(line, list) and len(line) == 3 for line in wide))
        original = logical_text(wide)
        for control in ("1: 2.4 GHz panorama", "2: 5 GHz panorama"):
            self.assertIn(control, original)
        for line in wide[:app.overlay.page_rows(app.scr)]:
            for segment in rendered_segments(line):
                self.assertIn(segment, app.scr.dump_text())
        app.scr.resize((80, 24))
        app.draw()
        self.assertFalse(any(isinstance(line, list) for line in app.overlay.lines))
        self.assertEqual(logical_text(app.overlay.lines), original)
        self.assertIn("1: 2.4 GHz panorama", app.scr.dump_text())
        app.scr.resize((124, 27))
        app.draw()
        self.assertEqual(app.overlay.lines, wide)

    def test_long_toast_and_entry_stay_inside_the_frame(self):
        app = self.app()
        app.say("x" * 300)
        app.draw()
        row = app.scr.dump_text().split("\n")[2]
        self.assertEqual(row[0], "║")
        self.assertEqual(row[-1], "║")
        self.assertIn("xxx", row)
        app.toast = ""
        app.handle_key("f")
        app.draw()
        row = app.scr.dump_text().split("\n")[2]
        self.assertEqual(row[0], "║")
        self.assertIn("tune _ MHz", row)

    def test_frame_deadline_discounts_drawing_time(self):
        app = self.interactive_app()
        app.state.connected = True
        clock = [100.0]
        waits = []

        def read_key(timeout):
            waits.append(round(timeout, 3))
            clock[0] += timeout
            return None

        def draw():
            clock[0] += 0.03

        app._read_key = read_key
        app.draw = draw
        with patch("hog.app.time.monotonic", side_effect=lambda: clock[0]):
            app.run(frames=4, fps=10.0)
        self.assertEqual(waits[-3:], [0.07, 0.07, 0.07])

    def test_frame_deadline_does_not_pile_up_after_a_stall(self):
        app = self.interactive_app()
        app.state.connected = True
        clock = [100.0]
        waits = []
        draws = iter((0.5, 0.01, 0.01))

        def read_key(timeout):
            waits.append(round(timeout, 3))
            clock[0] += timeout
            return None

        def draw():
            clock[0] += next(draws)

        app._read_key = read_key
        app.draw = draw
        with patch("hog.app.time.monotonic", side_effect=lambda: clock[0]):
            app.run(frames=3, fps=10.0)
        self.assertEqual(waits[-2:], [0.0, 0.09])


if __name__ == "__main__":
    unittest.main()
