# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Engine command handling, the protocol client's recovery paths, and tuning keys."""
import os
import subprocess
import sys
import threading
import time
import unittest

from hog.app import App
from hog.engine import Engine, State, band_default_mhz, configure_start, continuous_params, rx_clamp, rx_window
from hog.proto import C5Radio, HogError, clean_text


class FakeRadio:
    def __init__(self):
        self.calls = []

    def gain_manual(self, index):
        self.calls.append(("gain", index))

    def gain_hardware(self):
        self.calls.append(("gain", None))

    def bandwidth(self, mhz):
        self.calls.append(("bw", mhz))


def engine_with(radio):
    eng = Engine(lambda: None, State(connected=radio is not None), threading.Lock())
    eng.radio = radio
    return eng


class DeferredCommandTests(unittest.TestCase):
    def test_receiver_commands_wait_for_the_stream_to_end(self):
        eng = engine_with(FakeRadio())
        eng._streaming = True
        # True: the stream loop must break so the command can go out.
        self.assertTrue(eng._apply("gain", (40,)))
        self.assertTrue(eng._apply("bandwidth", (16,)))
        self.assertEqual(eng.radio.calls, [])
        self.assertEqual(eng.state.gain, 40)
        self.assertEqual(eng.state.bandwidth, 16)
        eng._streaming = False
        eng._apply_deferred()
        self.assertEqual(eng.radio.calls, [("gain", 40), ("bw", 16)])
        eng._apply_deferred()
        self.assertEqual(len(eng.radio.calls), 2)

    def test_between_streams_the_command_goes_straight_out(self):
        eng = engine_with(FakeRadio())
        self.assertFalse(eng._apply("gain", (None,)))
        self.assertEqual(eng.radio.calls, [("gain", None)])

    def test_capture_is_queued_during_a_stream_and_refused_without_a_radio(self):
        eng = engine_with(FakeRadio())
        eng._streaming = True
        self.assertTrue(eng._apply("capture", (512,)))
        self.assertEqual(eng._capture_pending, 512)
        eng = engine_with(None)
        self.assertFalse(eng._apply("capture", (512,)))

    def test_continuous_engine_parameters(self):
        self.assertEqual(continuous_params(0, 1024), (3, 256, 16))
        self.assertEqual(continuous_params(5, 256), (5, 256, 16))

    def test_buffered_receiver_controls_still_wait_for_the_stream(self):
        eng = engine_with(FakeRadio())
        eng._streaming = True
        for key in ("g", "g", "b", "b"):
            eng.post("control", key)
        self.assertTrue(eng._drain_cmds())
        self.assertEqual((eng.state.gain, eng.state.bandwidth), (56, 16))
        self.assertEqual(eng.radio.calls, [])
        eng._streaming = False
        eng._apply_deferred()
        self.assertEqual(eng.radio.calls, [("gain", 56), ("bw", 16)])


class BandCursorTests(unittest.TestCase):
    def test_each_band_keeps_its_cursor_and_a_repeat_does_not_blank(self):
        eng = engine_with(FakeRadio())
        eng.state.mode = "PANO"
        eng.state.band = "2.4"
        eng.state.centre_mhz = 2412
        eng.state.pano = "kept"
        self.assertEqual(band_default_mhz("5"), 5530)
        self.assertEqual(band_default_mhz("5lo"), 5250)
        self.assertEqual(band_default_mhz("5hi"), 5690)
        self.assertTrue(eng._apply("band", ("5",)))
        self.assertEqual(eng.state.band, "5")
        self.assertEqual(eng.state.centre_mhz, 5530)
        self.assertEqual(eng.state.band_mhz["2.4"], 2412)
        self.assertEqual((eng.state.pano_f0, eng.state.pano_f1), (5150, 5910))
        self.assertIsNone(eng.state.pano)
        eng.state.centre_mhz = 5745
        self.assertTrue(eng._apply("band", ("2.4",)))
        self.assertEqual(eng.state.centre_mhz, 2412)
        self.assertEqual(eng.state.band_mhz["5"], 5745)
        self.assertTrue(eng._apply("band", ("5",)))
        self.assertEqual(eng.state.centre_mhz, 5745)
        eng.state.pano = "kept"
        self.assertFalse(eng._apply("band", ("5",)))
        self.assertEqual(eng.state.pano, "kept")
        # Already inside the destination: do not pull it back to the memory.
        eng.state.band = "2.4"
        eng.state.centre_mhz = 5180
        self.assertTrue(eng._apply("band", ("5",)))
        self.assertEqual(eng.state.centre_mhz, 5180)

    def test_an_in_band_tune_is_what_coming_back_restores(self):
        eng = engine_with(FakeRadio())
        eng.state.band = "2.4"
        eng._apply("centre", (2412,))
        eng._apply("centre", (2600,))
        self.assertEqual(eng.state.band_mhz["2.4"], 2412)
        eng._apply("band", ("5",))
        eng._apply("band", ("2.4",))
        self.assertEqual(eng.state.centre_mhz, 2412)

    def test_repeating_the_current_mode_does_not_reset_the_waterfall(self):
        eng = engine_with(None)
        eng.state.mode = "LIVE"
        eng.state.wf_acc = "row"
        self.assertFalse(eng._apply("mode", ("LIVE",)))
        self.assertEqual(eng.state.wf_acc, "row")
        self.assertTrue(eng._apply("mode", ("PANO",)))
        self.assertIsNone(eng.state.wf_acc)

    def test_start_flags_put_the_cursor_in_the_band(self):
        state = State()
        configure_start(state, "5", "PANO")
        self.assertEqual(state.band, "5")
        self.assertEqual(state.centre_mhz, 5530)
        self.assertEqual((state.pano_f0, state.pano_f1), (5150.0, 5910.0))
        state.centre_mhz = 5200
        configure_start(state, "5lo", "LIVE")
        self.assertEqual(state.mode, "LIVE")
        self.assertEqual(state.centre_mhz, 5200)
        self.assertEqual((state.pano_f0, state.pano_f1), (5150.0, 5350.0))


class CliHelpTests(unittest.TestCase):
    def test_help_names_the_bands_and_the_frame_rate(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = subprocess.run([sys.executable, "-m", "hog", "--help"], cwd=root,
                             capture_output=True, text=True, check=False)
        self.assertEqual(out.returncode, 0)
        self.assertIn("5lo", out.stdout)
        self.assertIn("5470-5910", out.stdout)
        self.assertIn("frames per second", out.stdout)


class PausedSurveyTests(unittest.TestCase):
    def test_a_survey_still_runs_while_the_display_is_paused(self):
        class SurveyRadio(FakeRadio):
            def __init__(self):
                super().__init__()
                self.surveys = 0
                self.info = type("Info", (), {"caps": {"HOG"}})()

            def survey(self, *args, **kwargs):
                self.surveys += 1
                return {"aps": [], "channels": []}

            def close(self):
                pass

        radio = SurveyRadio()
        eng = engine_with(radio)
        eng.state.paused = True
        eng.state.mode = "WIFI"
        eng.state.connected = True

        def stop_soon():
            time.sleep(0.3)
            eng.stop_flag = True

        threading.Thread(target=stop_soon, daemon=True).start()
        eng._serve()
        self.assertGreaterEqual(radio.surveys, 1)
        self.assertEqual(eng.state.mode, "PANO")


class ReceiverWindowTests(unittest.TestCase):
    def test_clamp_and_gap(self):
        self.assertEqual(rx_clamp(2731, 1), 4790)
        self.assertEqual(rx_clamp(4789, -1), 2730)
        self.assertEqual(rx_clamp(3000, 0), 2730)
        self.assertEqual(rx_clamp(6000, 1), 5990)
        self.assertEqual(rx_clamp(2000, -1), 2130)
        self.assertEqual(rx_window(2437), (2130, 2730))
        self.assertEqual(rx_window(5500), (4790, 5990))
        self.assertEqual(rx_window(3000), (2130, 2730))
        self.assertEqual(rx_window(4000), (4790, 5990))


def scripted(radio, lines):
    it = iter(lines)
    radio.write_line = lambda line: None
    radio.read_line = lambda timeout=None: next(it)


class ProtocolRecoveryTests(unittest.TestCase):
    def test_a_failed_sweep_turns_the_nudge_back_on(self):
        r = C5Radio(port="fake")
        scripted(r, ["ERR busy"])
        with self.assertRaises(HogError):
            r.sweep(2400, 2500, 40, 0, 512, 4)
        self.assertTrue(r.tickle)

    def test_survey_skips_a_broken_line_and_cleans_names(self):
        r = C5Radio(port="fake")
        r.info.caps = {"HOG"}
        scripted(r, [
            "SVA aa:bb:cc:dd:ee:ff 2412 -40 20 Cafe\tbad",
            "SVA 00:11:22:33:44:55 x 1 2 broken",
            "SVA short",
            "SVC 1 2412 3 -40 -90",
            "SVA 00:11:22:33:44:55 5180 -50 80 wide name",
            "END SURVEY 2 1000",
        ])
        res = r.survey(120, 0)
        self.assertEqual([a[4] for a in res["aps"]], ["Cafe?bad", "wide name"])
        self.assertEqual(res["channels"], [(1, 2412, 3, -40, -90)])
        self.assertTrue(r.tickle)
        self.assertEqual(r.mhz, -1)

    def test_clean_text(self):
        self.assertEqual(clean_text("Café 日本\x01"), "Café ???")
        self.assertEqual(clean_text("  neon  "), "neon")
        self.assertEqual(len(clean_text("x" * 40)), 32)


class TuningKeyTests(unittest.TestCase):
    def _app(self):
        app = App(lambda: None, demo=True, size=(100, 32), headless=True)
        self.addCleanup(app.scr.out.close)
        return app

    def _posted(self, app):
        cmd, args = app.engine.cmds.get_nowait()
        return cmd, args

    def test_live_arrows_cross_the_gap_and_home_end_use_the_window(self):
        app = self._app()
        app.state.mode = "LIVE"
        app.state.centre_mhz = 2730
        app.handle_key("RIGHT")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 4790)
        app.state.centre_mhz = 4790
        app.handle_key("LEFT")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 2730)
        app.state.centre_mhz = 5985
        app.handle_key("PGDN")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 5990)
        app.handle_key("HOME")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 4790)

    def test_panorama_arrows_stay_in_the_band(self):
        app = self._app()
        app.state.mode = "PANO"
        app.state.band = "2.4"
        app.state.centre_mhz = 2520
        app.handle_key("RIGHT")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 2520)
        app.handle_key("HOME")
        app.engine._drain_cmds()
        self.assertEqual(app.state.centre_mhz, 2400)

    def test_ctrl_c_quits_from_an_overlay_and_from_tune_entry(self):
        app = self._app()
        app.handle_key("h")
        self.assertIsNotNone(app.overlay)
        app.handle_key("CTRL-C")
        self.assertTrue(app.quit)
        app.quit = False
        app.overlay = None
        app.handle_key("f")
        app.handle_key("2")
        self.assertEqual(app.tune_entry, "2")
        app.handle_key("CTRL-C")
        self.assertTrue(app.quit)
        self.assertTrue(app.engine.cmds.empty())

    def test_capture_without_a_radio_is_not_claimed(self):
        app = self._app()
        app.state.connected = False
        app.open_overlay("capture")
        app.handle_key("ENTER")
        self.assertIsNone(app.overlay)
        self.assertIn("no radio", app.toast)
        self.assertTrue(app.engine.cmds.empty())
        app.state.connected = True
        app.open_overlay("capture")
        app.handle_key("ENTER")
        self.assertEqual(app.engine.cmds.get_nowait(), ("capture", (16384,)))

    def test_tune_rounds_and_refuses_the_gap(self):
        app = self._app()
        app.state.mode = "LIVE"
        app._tune_mhz(2437.4)
        self.assertEqual(self._posted(app), ("centre", (2437.0,)))
        app._tune_mhz(3000)
        self.assertTrue(app.engine.cmds.empty())
        self.assertIn("outside", app.toast)


if __name__ == "__main__":
    unittest.main()
