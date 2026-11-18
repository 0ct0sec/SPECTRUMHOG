# SPDX-License-Identifier: GPL-3.0-or-later
"""Survey controls, stream-safe diagnostics, and launch configuration."""
import contextlib
import io
import threading
import unittest
from unittest.mock import Mock, patch

from hog.__main__ import main
from hog.app import App
from hog.engine import Engine, State
from hog.proto import CspecBlock, DeviceInfo, HogError, HogTimeout


class FeatureRadio:
    def __init__(self):
        self.info = DeviceInfo(caps={"HOG", "SURVEY", "SURVEYCHAN", "HOGSTAT", "LED"})
        self.calls = []
        self.bytes_in = 0
        self.on = False
        self.survey_error = None

    def gain_hardware(self):
        self.calls.append(("gain", None))

    def gain_manual(self, gain):
        self.calls.append(("gain", gain))

    def bandwidth(self, bandwidth):
        self.calls.append(("bandwidth", bandwidth))

    def led(self, on):
        self.calls.append(("led", on))
        self.on = on

    def hog_status(self):
        self.calls.append(("status",))
        return {"uptime_ms": 3723000, "heap": 84000, "min_heap": 76000,
                "largest": 65536, "led": int(self.on)}

    def temperature(self):
        self.calls.append(("temperature",))
        return 42.5

    def survey(self, dwell, band, *, channel=0):
        self.calls.append(("survey", dwell, band, channel))
        if self.survey_error:
            raise self.survey_error
        return {"aps": [("aa:bb:cc:dd:ee:ff", 5180, -40, 80, "test")], "channels": []}

    def sync(self):
        self.calls.append(("sync",))


def engine(radio=None):
    radio = radio or FeatureRadio()
    state = State(connected=True, radio_caps=frozenset(radio.info.caps))
    result = Engine(lambda: radio, state, threading.Lock())
    result.radio = radio
    return result


class RadioEngineTests(unittest.TestCase):
    def test_status_and_led_commands_wait_for_continuous_stream_to_stop(self):
        eng = engine()
        radio = eng.radio
        eng.state.mode = "LIVE"
        eng.state.continuous = True
        radio.set_freq = Mock()
        radio.cspec_start = Mock(return_value={"fs": 10000000, "mhz": 2437})
        radio.cspec_iter = Mock(return_value=iter([CspecBlock(1, 1, 1, 256, 1, 0, bytes([100]) * 256)]))
        radio.cspec_stop = lambda: radio.calls.append(("stop",))
        eng.post("radio_status")
        eng.post("led_toggle")
        eng._live_continuous()
        self.assertEqual(radio.calls, [("stop",)])
        eng._apply_deferred()
        self.assertEqual(radio.calls, [("stop",), ("led", True), ("status",), ("temperature",)])
        self.assertTrue(eng.state.led_on)
        self.assertEqual(eng.state.radio_status["led"], 1)
        self.assertEqual(eng.state.temperature, 42.5)
        eng._apply_deferred()
        self.assertEqual(len(radio.calls), 4)

    def test_buffered_led_toggles_preserve_the_final_state(self):
        eng = engine()
        eng.state.led_on = False
        eng._streaming = True
        eng.post("led_toggle")
        eng.post("led_toggle")
        self.assertTrue(eng._drain_cmds())
        self.assertEqual(eng.radio.calls, [])
        eng._streaming = False
        eng._apply_deferred()
        self.assertEqual(eng.radio.calls, [("led", False)])
        self.assertFalse(eng.state.led_on)

    def test_failed_led_acknowledgement_preserves_last_known_state(self):
        eng = engine()
        eng.state.led_on = False
        eng.radio.led = Mock(side_effect=HogError("LED refused"))
        eng._apply("led_toggle", ())
        eng.radio.led.assert_not_called()
        with self.assertRaisesRegex(HogError, "LED refused"):
            eng._apply_deferred()
        self.assertFalse(eng.state.led_on)
        self.assertEqual(eng.state.radio_status_error, "LED refused")

    def test_disconnected_and_legacy_radios_do_not_receive_new_commands(self):
        eng = engine()
        eng.state.connected = False
        eng._apply("radio_status", ())
        eng._apply("led_toggle", ())
        self.assertEqual(eng.radio.calls, [])
        self.assertIn("no radio", eng.state.radio_status_error)
        eng.state.connected = True
        eng.state.radio_caps = frozenset({"HOG"})
        eng._apply("radio_status", ())
        self.assertEqual(eng.radio.calls, [])
        eng._apply_deferred()
        eng._apply("led_toggle", ())
        self.assertEqual(eng.radio.calls, [("temperature",)])
        self.assertEqual(eng.state.radio_status, {})
        self.assertIn("no LED", eng.state.radio_status_error)

    def test_survey_restores_manual_and_automatic_settings_after_success_or_error(self):
        for gain, bandwidth in ((None, 0), (60, 16)):
            for failure in (None, HogError("scan refused")):
                with self.subTest(gain=gain, bandwidth=bandwidth, failure=str(failure)):
                    eng = engine()
                    eng.state.gain, eng.state.bandwidth = gain, bandwidth
                    eng.state.survey_dwell_ms = 250
                    eng.state.survey_band = 5
                    eng.state.survey_channel = 36
                    eng.radio.survey_error = failure
                    if failure:
                        with self.assertRaises(type(failure)):
                            eng._survey()
                        self.assertEqual(eng.state.survey_time, 0)
                    else:
                        eng._survey()
                        self.assertIn("channel 36", eng.state.survey_scope)
                        self.assertGreater(eng.state.survey_time, 0)
                    self.assertEqual(eng.radio.calls, [("survey", 250, 5, 36),
                                                       ("gain", gain), ("bandwidth", bandwidth)])

    def test_incomplete_scan_defers_receiver_restoration_until_transport_recovers(self):
        for failure in (HogTimeout("scan timed out"), OSError("port gone")):
            with self.subTest(failure=str(failure)):
                eng = engine()
                eng.radio.survey_error = failure
                with self.assertRaises(type(failure)):
                    eng._survey()
                self.assertEqual(eng.radio.calls, [("survey", 120, 0, 0)])
                self.assertTrue(eng._rx_dirty)
                self.assertEqual(eng.state.survey_time, 0)

    def test_rejected_gain_restoration_still_restores_bandwidth(self):
        eng = engine()
        eng.radio.gain_manual = Mock(side_effect=HogError("gain refused"))
        eng._restore_receiver(60, 16)
        eng.radio.gain_manual.assert_called_once_with(60)
        self.assertEqual(eng.radio.calls, [("bandwidth", 16)])
        self.assertTrue(any("gain not restored" in line for line in eng.state.log))

    def test_gain_restoration_timeout_waits_for_resync_before_bandwidth(self):
        for failure in (HogTimeout("gain reply missing"), OSError("port read failed")):
            with self.subTest(failure=type(failure).__name__):
                self._check_gain_restoration_recovery(failure)

    def _check_gain_restoration_recovery(self, failure):
        eng = engine()
        eng.state.mode = "LIVE"
        eng.state.gain, eng.state.bandwidth = 60, 16
        eng._apply("mode", ("WIFI",))
        eng.radio.survey_error = HogTimeout("scan reply missing")
        attempts = 0

        def gain(value):
            nonlocal attempts
            attempts += 1
            eng.radio.calls.append(("gain", value))
            if attempts == 1:
                raise failure

        def live():
            eng.radio.calls.append(("live",))
            eng.stop_flag = True

        eng.radio.gain_manual = gain
        eng._wait = Mock(return_value=True)
        eng._live_once = live
        self.assertFalse(eng._serve())
        self.assertEqual(eng.radio.calls, [("survey", 120, 0, 0), ("sync",), ("gain", 60),
                                           ("sync",), ("gain", 60), ("bandwidth", 16), ("live",)])
        self.assertFalse(eng._needs_sync)
        self.assertFalse(eng._rx_dirty)

    def test_paused_diagnostics_timeout_reaches_resync_without_taking_a_spectrum(self):
        eng = engine()
        eng.state.paused = True

        def status():
            eng.radio.calls.append(("status",))
            raise HogTimeout("status reply missing")

        eng.radio.hog_status = status
        eng._pano_once = Mock(side_effect=AssertionError("paused radio must not sweep"))
        eng._drain_cmds = Mock(side_effect=lambda *_: setattr(eng, "stop_flag", True))
        eng._apply("radio_status", ())
        self.assertEqual(eng.radio.calls, [])
        self.assertFalse(eng._serve())
        self.assertEqual(eng.radio.calls, [("status",), ("sync",)])
        self.assertFalse(eng._needs_sync)
        self.assertFalse(eng._status_pending)
        self.assertTrue(eng.state.connected)
        self.assertEqual(eng.state.radio_status_error, "status reply missing")
        eng._pano_once.assert_not_called()

    def test_failed_survey_resync_blocks_receiver_commands_until_success(self):
        eng = engine()
        eng.state.mode = "LIVE"
        eng.state.gain, eng.state.bandwidth = 60, 16
        eng._apply("mode", ("WIFI",))
        eng.radio.survey_error = HogTimeout("scan reply missing")
        attempts = 0

        def sync():
            nonlocal attempts
            attempts += 1
            eng.radio.calls.append(("sync", attempts))
            if attempts == 1:
                raise HogTimeout("late scan still draining")

        def wait(_):
            # UI commands can arrive while recovery is waiting. They must
            # update intent without being written into the old scan reply.
            eng.post("gain", 62)
            eng.post("bandwidth", 24)
            eng._drain_cmds()
            return True

        def live():
            eng.radio.calls.append(("live",))
            eng.stop_flag = True

        eng.radio.sync = sync
        eng._wait = wait
        eng._live_once = live
        self.assertFalse(eng._serve())
        self.assertEqual(eng.radio.calls, [("survey", 120, 0, 0), ("sync", 1), ("sync", 2),
                                           ("gain", 62), ("bandwidth", 24), ("live",)])
        self.assertEqual(eng.state.mode, "LIVE")
        self.assertFalse(eng._needs_sync)
        self.assertFalse(eng._rx_dirty)
        self.assertTrue(eng.state.connected)

    def test_scan_failure_returns_to_previous_mode_without_repeating(self):
        for failure in (HogError("scan refused"), HogTimeout("scan timed out")):
            with self.subTest(failure=str(failure)):
                eng = engine()
                eng.state.mode = "LIVE"
                eng._apply("mode", ("WIFI",))
                eng.radio.survey_error = failure
                eng._wait = Mock(return_value=True)
                eng._live_once = Mock(side_effect=lambda: setattr(eng, "stop_flag", True))
                self.assertFalse(eng._serve())
                self.assertEqual(eng.state.mode, "LIVE")
                self.assertEqual(sum(call[0] == "survey" for call in eng.radio.calls), 1)
                eng._live_once.assert_called_once_with()
                self.assertTrue(eng.state.connected)


class RadioPanelTests(unittest.TestCase):
    def app(self):
        result = App(lambda: None, demo=True, headless=True, size=(124, 27))
        self.addCleanup(result.scr.out.close)
        return result

    def test_buffered_settings_are_resolved_before_enter_runs_the_survey(self):
        app = self.app()
        for key in ("S", "b", "b", "RIGHT", "RIGHT", "d", "d", "ENTER"):
            app.handle_key(key)
        self.assertIsNone(app.overlay)
        self.assertEqual(app.state.survey_band, 0)  # UI only queued intent.
        app.engine._drain_cmds()
        self.assertEqual((app.state.survey_band, app.state.survey_channel, app.state.survey_dwell_ms),
                         (5, 40, 500))
        self.assertEqual(app.state.mode, "WIFI")
        self.assertEqual(app.state.band, "2.4")

    def test_band_change_resets_channel_and_custom_dwell_steps_up(self):
        app = self.app()
        app.state.survey_dwell_ms = 75
        app.state.survey_band = 5
        app.state.survey_channel = 177
        for key in ("S", "b", "RIGHT", "d"):
            app.handle_key(key)
        app.engine._drain_cmds()
        self.assertEqual((app.state.survey_band, app.state.survey_channel, app.state.survey_dwell_ms),
                         (2, 1, 120))
        app.draw()
        self.assertIn("Channel:  1", app.scr.dump_text())

    def test_diagnostics_panel_updates_from_state_without_opening_a_radio(self):
        app = self.app()
        factory = Mock(side_effect=AssertionError("drawing must not open a radio"))
        app.engine.radio_factory = factory
        app.state.connected = True
        app.state.radio_caps = frozenset({"HOGSTAT", "LED"})
        app.handle_key("i")
        self.assertEqual(app.engine.cmds.get_nowait(), ("radio_status", ()))
        app.draw()
        self.assertIn("status pending", app.scr.dump_text())
        app.state.radio_status = {"uptime_ms": 3723000, "heap": 84000,
                                  "min_heap": 76000, "largest": 65536, "led": 1}
        app.state.led_on = True
        app.state.temperature = 42.5
        app.state.radio_status_time = 1
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("1h 02m 03s", text)
        self.assertIn("84,000 bytes", text)
        self.assertIn("LED: on", text)
        self.assertIn("Temperature: 42.5 C", text)
        self.assertTrue(app.engine.cmds.empty())
        factory.assert_not_called()
        app.handle_key("r")
        app.handle_key("l")
        self.assertEqual(app.engine.cmds.get_nowait(), ("radio_status", ()))
        self.assertEqual(app.engine.cmds.get_nowait(), ("led_toggle", ()))
        # The scan scope has one way in, S from the view; the panel does not repeat it.
        app.handle_key("S")
        self.assertEqual(app.overlay_kind, "radio")
        self.assertTrue(app.engine.cmds.empty())


class SurveyLaunchTests(unittest.TestCase):
    def test_invalid_survey_options_fail_before_constructing_the_app(self):
        cases = [("--survey-dwell", "19"), ("--survey-dwell", "1501"),
                 ("--survey-dwell", "nan"), ("--survey-dwell", "20.5"),
                 ("--survey-channel", "1"), ("--survey-channel", "-1"),
                 ("--survey-band", "2.4", "--survey-channel", "36"),
                 ("--survey-band", "5", "--survey-channel", "1"),
                 ("--survey-band", "5", "--survey-channel", "37")]
        for args in cases:
            with self.subTest(args=args):
                err = io.StringIO()
                with patch("hog.app.App") as app, contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as raised:
                        main(["--demo", "--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("survey", err.getvalue())
                self.assertNotIn("Traceback", err.getvalue())
                app.assert_not_called()

    def test_startup_passes_survey_settings_and_keeps_panorama_band_independent(self):
        app = Mock(state=State())
        with patch("hog.app.App", return_value=app):
            result = main(["--demo", "--frames", "1", "--survey", "--band", "5hi",
                           "--survey-band", "2.4", "--survey-channel", "6", "--survey-dwell", "75"])
        self.assertEqual(result, 0)
        self.assertEqual((app.state.survey_dwell_ms, app.state.survey_band, app.state.survey_channel),
                         (75, 2, 6))
        self.assertEqual(app.state.band, "5hi")
        app.run.assert_called_once_with(frames=1, dump=None, fps=12.0, survey=True)


if __name__ == "__main__":
    unittest.main()
