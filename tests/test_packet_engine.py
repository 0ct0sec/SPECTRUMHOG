# SPDX-License-Identifier: GPL-3.0-or-later
"""DATA keyboard, acquisition ownership and interruption handling."""
from dataclasses import replace
import threading
import unittest
from unittest.mock import Mock, patch

from hog import fm, packet_radio
from hog.app import App
from hog.engine import Engine, State, configure_start
from hog.proto import Capture, HogError
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.state = State(profile=AIOV2_PROFILE, connected=True, rate=2, bandwidth=350000)
        configure_start(self.state, "fm", "DATA")
        self.engine = Engine(lambda: None, self.state, threading.Lock())
        self.engine.radio = Mock()
        self.cap = Capture(fm.BLOCK_SAMPLES, fm.SAMPLE_RATE, 144.55, bytes(fm.BLOCK_SAMPLES * 2))
        self.engine.radio.read_stream.return_value = self.cap
        self.addCleanup(self.engine._stop_streams)

    def test_complete_read_keeps_live_settings_and_uses_no_audio_device(self):
        with patch("hog.fm.AudioOutput", side_effect=AssertionError("opened audio")):
            self.engine._data_once()
            decoder = self.engine._data_decoder
            self.engine._apply("centre", (144.8,))
            self.engine._data_once()
        self.assertIs(decoder, self.engine._data_decoder)
        self.engine.radio.set_freq.assert_called_once_with(144.55)
        self.engine.radio.read_stream.assert_called_with(fm.BLOCK_SAMPLES, 0)
        self.assertTrue(self.state.data_running)
        self.assertEqual(self.state.data_count, 0)
        self.assertEqual((self.state.rate, self.state.bandwidth), (2, 350000))
        self.engine._apply("mode", ("LIVE",))
        self.engine.radio.stop_stream.assert_called_once()
        self.assertFalse(self.state.data_running)
        self.assertIsNone(self.engine._data_decoder)

    def test_stream_gap_discards_dsp_and_late_read(self):
        for command, args in (("centre", (162,)), ("mode", ("LIVE",)), ("gain", (3,)),
                              ("paused", (True,)), ("capture", (16384,))):
            with self.subTest(command=command), patch("hog.engine.packet_radio.Decoder") as factory, \
                    patch.object(self.engine, "_capture") as capture:
                self.engine._apply("mode", ("DATA",))
                self.engine._apply("paused", (False,))
                self.engine._apply("centre", (144.8,))
                factory.return_value.lo = self.cap.mhz
                self.engine.post(command, *args)
                self.engine._data_once()
                factory.return_value.feed.assert_not_called()
                factory.return_value.close.assert_called_once()
                self.assertIsNone(self.engine._data_decoder)
                if command == "capture":
                    capture.assert_called_once_with(16384, 144.8, 0)

    def test_stream_checks_rate_centre_count_and_byte_pairs(self):
        for invalid in (dict(mhz=144.8), dict(rate_hz=1024000), dict(n=1), dict(iq=b"")):
            with self.subTest(invalid=invalid):
                self.engine.radio.read_stream.return_value = replace(self.cap, **invalid)
                with self.assertRaisesRegex(HogError, "DATA stream"):
                    self.engine._data_once()
                self.engine._stop_streams()
                self.assertFalse(self.state.data_running)

    def test_history_survives_pause_but_never_moves_to_another_frequency(self):
        with patch("hog.engine.packet_radio.Decoder") as factory:
            decoder = factory.return_value
            decoder.lo = self.cap.mhz
            decoder.feed.return_value = [str(n) for n in range(70)]
            self.engine._data_once()
            self.engine._apply("paused", (True,))
            self.assertEqual(self.state.data_count, 70)
            self.assertEqual(len(self.state.data_reports), 64)
            self.assertEqual(self.state.data_reports[0][1], "69")
            self.engine._apply("centre", (162,))
            self.assertEqual((self.state.data_count, self.state.data_reports), (0, ()))

    def test_missing_or_failed_helper_stops_only_data_and_allows_retry(self):
        self.engine._apply("centre", (433.92,))
        with patch("shutil.which", return_value=None):
            self.engine._data_once()
            self.assertIn("rtl-433", self.state.data_error)
            self.engine.radio.read_stream.assert_not_called()
        self.engine._apply("mode", ("DATA",))
        self.assertFalse(self.state.error)
        with patch("hog.engine.packet_radio.Decoder") as factory:
            factory.return_value.lo = self.cap.mhz
            factory.return_value.feed.side_effect = HogError("pipe stalled")
            self.engine._data_once()
            self.assertTrue(self.state.connected)
            factory.return_value.close.assert_called_once()
            self.engine.radio.stop_stream.assert_called_once()
            self.assertEqual(self.state.data_error, "pipe stalled")
        self.engine._apply("centre", (144.8,))
        self.engine._data_once()
        self.assertTrue(self.state.data_running)
        self.assertFalse(self.state.data_error)


class DataMenuTests(unittest.TestCase):
    def app(self, size=(40, 12)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", "LIVE")
        app.state.connected = True
        return app

    def send(self, app, *keys):
        for key in keys:
            app.handle_key(key)
        app.engine._drain_cmds()
        app.draw()
        return app.scr.dump_text()

    def test_buffered_presets_and_direct_tuning(self):
        app = self.app()
        frame = self.send(app, "I", "RIGHT")
        self.assertEqual(app.state.mode, "DATA")
        self.assertIn("AIS A+B", frame)
        self.assertIn("←→ preset", frame)
        self.assertIn("Space pause", frame)
        self.assertNotIn("10kHz", frame)
        self.send(app, "RIGHT", "RIGHT")
        self.assertEqual(app.state.centre_mhz, 868.3)
        self.send(app, "f", *"98", "ENTER")
        self.assertIsNotNone(app.tune_entry)
        self.assertEqual(app.state.centre_mhz, 868.3)
        self.send(app, "ESC", "f", *"144.39", "ENTER")
        self.assertEqual((app.state.mode, app.state.centre_mhz), ("DATA", 144.39))
        self.send(app, "3", "I")
        self.assertEqual(app.state.centre_mhz, 144.39)
        self.send(app, "HOME")
        self.assertEqual(app.state.centre_mhz, 144.8)
        self.send(app, "LEFT")
        self.assertEqual(app.state.centre_mhz, packet_radio.PRESETS[-1])
        self.assertNotIn("DATA", C5_PROFILE.modes)

    def test_search_and_paused_scrolling(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                self.send(app, "F7", *"aprs", "ENTER")
                self.assertEqual(app.state.mode, "DATA")
                app.state.data_reports = tuple(("12:34:56", "report%02d" % i) for i in range(35))
                app.state.data_count = 35
                self.assertIn("report00", self.send(app, "SPACE"))
                self.assertIn("report01", self.send(app, "DOWN"))
                self.assertNotIn("report00", app.scr.dump_text())
                self.assertIn("report00", self.send(app, "BACKSPACE"))
                self.assertIn("report00", self.send(app, "DOWN", "SPACE"))
                self.assertNotIn("report00", self.send(app, "3"))

    def test_data_title_keeps_the_dial_precision_when_it_fits(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                frame = self.send(app, "I", "f", *"433.919654", "ENTER")
                header, title = frame.splitlines()[:2]
                self.assertIn("433.919654 MHz", header)
                self.assertIn("DATA Sensors", " ".join(title.split()))
                if size[0] >= 80 or "MHz" in title:
                    self.assertIn("433.919654 MHz", title)

    def test_scroll_waits_for_buffered_pause_and_keeps_newest_visible_on_resume(self):
        app = self.app()
        self.send(app, "I")
        app.state.data_reports = tuple(("12:34:56", "report%02d" % i) for i in range(12))
        app.state.data_count = 12
        frame = self.send(app, "SPACE", "DOWN", "DOWN")
        self.assertIn("Paused  12 reports", frame)
        self.assertNotIn("report01", frame)
        self.assertIn("report02", frame)
        frame = self.send(app, "SPACE", "DOWN")
        self.assertIn("report00", frame)
        self.assertIn("Pause with Space", frame)

    def test_sensor_failure_shows_retry_immediately_and_clears_on_retry(self):
        app = self.app()
        self.send(app, "I", "RIGHT", "RIGHT")
        with patch("shutil.which", return_value=None):
            app.engine._data_once()
        frame = self.send(app)
        self.assertIn("Stopped  0 reports", frame)
        self.assertIn("I to retry", frame)
        self.assertEqual(frame.count("Missing rtl_433"), 1)
        self.assertNotIn("Missing rtl_433", self.send(app, "I"))
        self.assertTrue(any("Missing rtl_433" in entry for entry in app.state.log))

    def test_wheel_reads_paused_lines_without_retuning_or_erasing_reports(self):
        app = self.app()
        self.send(app, "I", "RIGHT")
        reports = tuple(("12:34:56", "report%02d" % i) for i in range(12))
        app.state.data_reports, app.state.data_count = reports, len(reports)
        app._handle_mouse(65, 5, 6, True)
        self.assertIn("report00", self.send(app))
        self.send(app, "SPACE")
        app._handle_mouse(65, 5, 6, True)
        self.assertNotIn("report00", self.send(app))
        app._handle_mouse(64, 5, 6, True)
        self.assertIn("report00", self.send(app))
        self.assertEqual(app.state.centre_mhz, 162)
        self.assertEqual(app.state.data_reports, reports)
