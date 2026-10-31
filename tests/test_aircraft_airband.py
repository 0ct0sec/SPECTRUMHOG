# SPDX-License-Identifier: GPL-3.0-or-later
"""Airband listening inside aircraft mode shares one tuner with 1090 MHz decoding."""
import contextlib
import io
import threading
import time
import unittest
from dataclasses import replace
from unittest import mock
from unittest.mock import Mock, patch

import numpy as np

from hog import aircraft, fm
from hog.__main__ import main
from hog.aircraft import Snapshot
from hog.app import App, airband_text, help_lines
from hog.engine import Engine, State, airband_step, configure_start
from hog.proto import Capture, HogError
from hog.radios import AIOV2_PROFILE


class AirbandStepTests(unittest.TestCase):
    def test_steps_follow_the_airband_grid_without_drift(self):
        self.assertEqual(airband_step(121.5, "RIGHT"), 121.525)
        self.assertEqual(airband_step(121.5, "LEFT"), 121.475)
        mhz = 121.5
        for expected in (121.508333, 121.516667, 121.525):
            mhz = airband_step(mhz, "UP")
            self.assertEqual(mhz, expected)
        self.assertEqual(airband_step(121.525, "DOWN"), 121.516667)
        self.assertEqual(airband_step(121.5, "PGUP"), 120.5)
        self.assertEqual(airband_step(121.5, "PGDN"), 122.5)
        self.assertEqual(airband_step(130.0, "HOME"), 118.0)
        self.assertEqual(airband_step(130.0, "END"), 136.975)
        self.assertEqual(airband_step(29.05, "LEFT"), 29.05)
        self.assertEqual(airband_step(1740.0, "PGDN"), 1740.0)
        self.assertEqual(airband_step(300.125, "RIGHT"), 300.15)
        self.assertEqual(airband_step(121.5, "x"), 121.5)

    def test_channel_text_keeps_khz_and_grid_precision(self):
        self.assertEqual(airband_text(121.5), "121.500 MHz")
        self.assertEqual(airband_text(118.0), "118.000 MHz")
        self.assertEqual(airband_text(121.508333), "121.508333 MHz")
        self.assertEqual(airband_text(136.975), "136.975 MHz")


class AirbandEngineTests(unittest.TestCase):
    def engine(self, mode="ADSB", **overrides):
        settings = dict(profile=AIOV2_PROFILE, mode=mode, band="fm", centre_mhz=1090,
                        connected=True, rate=2)
        settings.update(overrides)
        e = Engine(lambda: None, State(**settings), threading.Lock())
        e.radio = Mock(bytes_in=0)
        tuned = {"mhz": 1090.0}
        e.radio.set_freq.side_effect = lambda mhz: tuned.__setitem__("mhz", mhz)
        e.radio.read_stream.side_effect = lambda n, rate: Capture(
            n, fm.SAMPLE_RATE, tuned["mhz"], b"\x00\x00" * n)
        decoder_patch = patch("hog.engine.aircraft.Decoder")
        self.decoder = decoder_patch.start().return_value
        self.decoder.snapshot.return_value = aircraft.Snapshot(
            ({"hex": "ABC123", "seen": 0.0},), 5, time.monotonic(), time.monotonic(), time.time())
        self.addCleanup(decoder_patch.stop)
        output_patch = patch("hog.engine.fm.AudioOutput")
        self.output = output_patch.start().return_value
        self.addCleanup(output_patch.stop)
        demod_patch = patch("hog.engine.voice.Demodulator")
        self.demod_class = demod_patch.start()
        self.demod = self.demod_class.return_value
        self.demod.process.return_value = np.zeros(4800, dtype=np.float32)
        self.demod.snr_db = 12.5
        self.demod.squelch_open = True
        self.addCleanup(demod_patch.stop)
        self.addCleanup(e._stop_streams)
        return e

    def test_listen_closes_decoder_then_streams_airband_am_at_offset_lo(self):
        e = self.engine()
        e._aircraft_once()
        snapshot = e.state.aircraft_snapshot
        self.assertIsNotNone(snapshot)
        self.assertTrue(e._apply("aircraft_listen", (True,)))
        self.decoder.close.assert_called_once()
        e.radio.stop_stream.assert_called_once()
        self.assertTrue(e.state.aircraft_listen)
        self.assertIn("Listening 121.500 MHz AM", e.state.aircraft_status)
        self.assertIn("paused", e.state.aircraft_status)
        self.assertEqual(e.state.fm_status, "Starting airband audio")
        e._comms_once()
        e._comms_once()
        self.assertEqual(e.radio.set_freq.call_args.args, (121.25,))
        self.assertEqual(e.radio.read_stream.call_args.args, (fm.BLOCK_SAMPLES, 0))
        self.demod_class.assert_called_once_with("AM", fm.SAMPLE_RATE, 250000, 8)
        self.assertEqual(self.demod.process.call_args.kwargs, {"squelch_db": 8})
        self.assertEqual(self.output.write.call_count, 2)
        self.assertEqual(e.state.fm_status, "Listening - airband AM voice")
        self.assertEqual(e.state.fm_snr_db, 12.5)
        self.assertTrue(e.state.voice_squelch_open)
        # The aircraft frequency and the last telemetry stay for the display.
        self.assertEqual(e.state.centre_mhz, 1090)
        self.assertIs(e.state.aircraft_snapshot, snapshot)
        self.assertEqual(self.decoder.feed.call_count, 1)
        e.radio.stop_stream.assert_called_once()

    def test_serve_routes_aircraft_mode_to_audio_while_listening(self):
        e = self.engine()
        e.state.aircraft_listen = True
        calls = []
        e._comms_once = lambda: calls.append("comms") or setattr(e, "stop_flag", True)
        e._aircraft_once = lambda: calls.append("aircraft")
        e._serve()
        self.assertEqual(calls, ["comms"])

    def test_returning_to_decoding_restarts_readsb_from_a_fresh_stream(self):
        e = self.engine()
        e._aircraft_once()
        e._apply("aircraft_listen", (True,))
        e._comms_once()
        self.assertTrue(e._apply("aircraft_listen", (False,)))
        self.output.close.assert_called_once()
        self.assertEqual(e.radio.stop_stream.call_count, 2)
        self.assertFalse(e.state.aircraft_listen)
        self.assertEqual(e.state.aircraft_status, "Starting readsb")
        self.assertEqual(e.state.fm_status, "")
        e._aircraft_once()
        self.assertEqual(self.decoder.start.call_count, 2)
        self.assertEqual(e.radio.set_freq.call_args.args, (1090.0,))
        self.assertEqual(e.state.aircraft_status, "Receiving 1090 MHz - readsb")
        self.assertEqual(self.decoder.feed.call_count, 2)

    def test_channel_change_while_listening_restarts_only_the_audio_stream(self):
        e = self.engine()
        e._apply("aircraft_listen", (True,))
        e._comms_once()
        self.assertTrue(e._apply("aircraft_comms_step", ("RIGHT",)))
        e.radio.stop_stream.assert_called_once()
        self.assertEqual(e.state.aircraft_comms_mhz, 121.525)
        self.assertEqual(e.state.fm_status, "Tuning 121.525 MHz")
        self.assertIn("121.525 MHz", e.state.aircraft_status)
        e._comms_once()
        self.assertEqual(e.radio.set_freq.call_args.args, (121.275,))
        self.assertEqual(self.demod_class.call_count, 2)
        self.decoder.start.assert_not_called()
        self.assertFalse(e._apply("aircraft_comms", (121.525,)))
        e.radio.stop_stream.assert_called_once()

    def test_channel_can_be_preset_before_listening_and_is_validated(self):
        e = self.engine()
        self.assertFalse(e._apply("aircraft_comms", (118.1,)))
        self.assertEqual(e.state.aircraft_comms_mhz, 118.1)
        e.radio.stop_stream.assert_not_called()
        self.assertEqual(e.state.fm_status, "")
        for value in (28.9, 1740.5, float("nan"), float("inf")):
            with self.subTest(value=value):
                e.state.error = ""
                e._apply("aircraft_comms", (value,))
                self.assertEqual(e.state.aircraft_comms_mhz, 118.1)
                self.assertIn("29.05 to 1740", e.state.error)
        e._apply("aircraft_listen", (True,))
        e._comms_once()
        self.assertEqual(e.radio.set_freq.call_args.args, (117.85,))

    def test_listen_commands_need_aircraft_mode_on_the_aio(self):
        e = self.engine("LIVE", centre_mhz=145.5)
        for command, args in (("aircraft_listen", (True,)), ("aircraft_comms", (118.1,)),
                              ("aircraft_comms_step", ("RIGHT",))):
            self.assertFalse(e._apply(command, args))
        self.assertFalse(e.state.aircraft_listen)
        self.assertEqual(e.state.aircraft_comms_mhz, 121.5)
        self.assertEqual(e.state.error, "")
        c5 = Engine(lambda: None, State(), threading.Lock())
        c5._apply("aircraft_listen", (True,))
        self.assertFalse(c5.state.aircraft_listen)
        self.assertIn("AIO v2", c5.state.error)
        with self.assertRaisesRegex(HogError, "aircraft mode"):
            e._comms_once()

    def test_leaving_aircraft_mode_ends_listening(self):
        for command, args in (("mode", ("LIVE",)), ("band", ("fm",))):
            with self.subTest(command=command):
                e = self.engine()
                e._apply("aircraft_listen", (True,))
                e._comms_once()
                e._apply(command, args)
                self.assertFalse(e.state.aircraft_listen)
                self.assertNotEqual(e.state.mode, "ADSB")
                self.output.close.assert_called_once()
                e.radio.stop_stream.assert_called_once()
                e._apply("mode", ("ADSB",))
                self.assertFalse(e.state.aircraft_listen)
                self.assertEqual(e.state.aircraft_status, "Starting readsb")

    def test_queued_return_or_pause_discards_unplayed_audio(self):
        for command, args in (("aircraft_listen", (False,)), ("paused", (True,)),
                              ("mode", ("LIVE",))):
            with self.subTest(command=command):
                e = self.engine()
                e._apply("aircraft_listen", (True,))
                read = e.radio.read_stream.side_effect

                def queue_command(*call_args):
                    cap = read(*call_args)
                    e.post(command, *args)
                    return cap

                e.radio.read_stream.side_effect = queue_command
                e._comms_once()
                self.output.write.assert_not_called()
                self.assertIsNone(e._fm_key)
                e.radio.stop_stream.assert_called_once()

    def test_sound_device_failure_keeps_the_radio_and_retries_on_re_entry(self):
        e = self.engine()
        e._apply("aircraft_listen", (True,))
        self.output.start.side_effect = HogError("Audio needs aplay; install alsa-utils")
        e._comms_once()
        self.assertTrue(e.state.connected)
        self.assertTrue(e.state.aircraft_listen)
        self.assertIn("aplay", e.state.fm_status)
        self.assertIn("aplay", e.state.error)
        reads = e.radio.read_stream.call_count
        e._comms_once()
        self.assertEqual(e.radio.read_stream.call_count, reads)
        self.output.start.side_effect = None
        e._apply("aircraft_listen", (False,))
        e._apply("aircraft_listen", (True,))
        e._comms_once()
        self.assertEqual(e.state.fm_status, "Listening - airband AM voice")
        self.assertEqual(e.state.error, "")

    def test_gain_change_restarts_audio_without_touching_the_decoder(self):
        e = self.engine()
        e._apply("aircraft_listen", (True,))
        e._comms_once()
        e._apply("gain", (4,))
        e.radio.stop_stream.assert_called_once()
        e._comms_once()
        self.assertEqual(e.radio.set_freq.call_count, 2)
        self.decoder.start.assert_not_called()
        self.assertEqual(e.state.gain, 4)

    def test_unexpected_audio_iq_is_rejected(self):
        e = self.engine()
        e._apply("aircraft_listen", (True,))
        valid = Capture(fm.BLOCK_SAMPLES, fm.SAMPLE_RATE, 121.25, b"\x00\x00" * fm.BLOCK_SAMPLES)
        for changes in (dict(rate_hz=1024000), dict(mhz=121.5), dict(n=fm.BLOCK_SAMPLES - 1),
                        dict(iq=valid.iq[:-2])):
            with self.subTest(changes=list(changes)):
                e.radio.read_stream.side_effect = None
                e.radio.read_stream.return_value = replace(valid, **changes)
                with self.assertRaisesRegex(HogError, "Audio stream returned unexpected"):
                    e._comms_once()
                self.output.write.assert_not_called()

    def test_squelch_changes_apply_in_aircraft_mode(self):
        e = self.engine()
        e._apply("aircraft_listen", (True,))
        e._comms_once()
        e._apply("voice_squelch", (-100,))
        e._comms_once()
        self.assertEqual(self.demod.process.call_args.kwargs, {"squelch_db": 0})
        e.radio.stop_stream.assert_not_called()


class AirbandUITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "LIVE")

    def press(self, *keys):
        for key in keys:
            self.app.handle_key(key)
        self.app.engine._drain_cmds()

    def aircraft(self):
        self.press("7")
        self.app.state.connected = True
        self.app.state.aircraft_status = "Receiving 1090 MHz - readsb"
        now = time.monotonic()
        self.app.state.aircraft_snapshot = Snapshot(
            ({"hex": "ABC123", "flight": "SAMPLE1", "seen": 0.5, "alt_baro": 33000,
              "lat": 50.123, "lon": 20.42, "seen_pos": 1, "messages": 123},),
            123, now, now, time.time())

    def test_listen_key_opens_the_panel_and_pauses_decoding_on_screen(self):
        self.aircraft()
        self.press("L")
        s = self.app.state
        self.assertEqual(self.app.overlay_kind, "airband")
        self.assertTrue(s.aircraft_listen)
        self.assertEqual((s.mode, s.centre_mhz), ("ADSB", 1090))
        s.fm_status = "Listening - airband AM voice"
        s.fm_snr_db = 9.5
        s.voice_squelch_open = True
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("AIRBAND LISTEN", "121.500 MHz  AM voice", "Listening - airband AM voice",
                         "Squelch 8 dB OPEN | SNR 9.5 dB | volume 50%", "LISTEN 121.500 MHz AM",
                         "LISTENING 121.500 MHz AM", "decoding paused", "ABC123", "-- msg/s",
                         "25kHz", "8.33kHz", "48 kHz mono"):
            self.assertIn(expected, text)
        self.assertNotIn("2.4 MS/s readsb", text)
        self.assertIn("volume 50%", text)

    def test_panel_keys_tune_adjust_audio_and_resume_decoding(self):
        self.aircraft()
        s = self.app.state
        self.press("L", "RIGHT", "UP")
        self.assertEqual(s.aircraft_comms_mhz, 121.533333)
        self.press("f", *"118.1", "ENTER")
        self.assertEqual(s.aircraft_comms_mhz, 118.1)
        self.assertIn("listen 118.100 MHz", self.app.toast)
        self.assertEqual(self.app.overlay_kind, "airband")
        self.press("f", *"28.9", "ENTER")
        self.assertEqual(s.aircraft_comms_mhz, 118.1)
        self.assertIn("29.05", self.app.toast)
        self.press("-", "m", ".", "PGDN", "HOME", "END")
        self.assertEqual((s.fm_volume, s.fm_muted, s.voice_squelch_db), (0.4, True, 9))
        self.assertEqual(s.aircraft_comms_mhz, 136.975)
        self.assertTrue(s.aircraft_listen)
        self.press("ESC")
        self.assertIsNone(self.app.overlay)
        self.assertFalse(s.aircraft_listen)
        self.assertEqual((s.mode, s.aircraft_status), ("ADSB", "Starting readsb"))
        self.press("ESC")
        self.assertEqual(s.mode, "LIVE")

    def test_uppercase_l_toggles_the_panel_and_wheel_steps_channels(self):
        self.aircraft()
        self.press("L")
        self.app.draw()
        self.app._handle_mouse(64, 10, 6, True)
        self.app._handle_mouse(64, 10, 6, True)
        self.app._handle_mouse(65, 10, 6, True)
        self.app.engine._drain_cmds()
        self.assertEqual(self.app.state.aircraft_comms_mhz, 121.525)
        self.assertEqual(self.app._aircraft_selected, "ABC123")
        self.press("L")
        self.assertIsNone(self.app.overlay)
        self.assertFalse(self.app.state.aircraft_listen)

    def test_listening_is_a_reception_gap_for_history_and_rate(self):
        self.aircraft()
        self.app.draw()
        history = self.app._aircraft_history
        self.assertTrue(history.frame(history.latest_at).available)
        self.press("L")
        self.app.draw()
        self.assertFalse(history.frame(history.latest_at).available)
        self.assertIn("ABC123", self.app.scr.dump_text())

    def test_empty_list_explains_the_paused_decoder_while_listening(self):
        self.press("7")
        s = self.app.state
        s.connected = True
        now = time.monotonic()
        s.aircraft_snapshot = Snapshot((), 0, now, now, time.time())
        self.press("L")
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("1090 MHz decoding paused for airband listening.", text)
        self.assertIn("Esc or L resumes decoding.", text)
        self.assertNotIn("No aircraft heard", text)
        self.assertNotIn("Waiting for fresh decoder", text)

    def test_panel_shows_pause_connection_and_audio_errors(self):
        self.aircraft()
        s = self.app.state
        self.press("L")
        s.paused = True
        self.app.draw()
        self.assertIn("PAUSED - Space resumes audio", self.app.scr.dump_text())
        s.paused = False
        s.fm_status = "Audio needs aplay; install alsa-utils"
        self.app.draw()
        self.assertIn("Audio needs aplay", self.app.scr.dump_text())
        s.connected = False
        s.error = "radio failed: USB"
        self.app.draw()
        self.assertIn("radio failed: USB", self.app.scr.dump_text())

    def test_panel_closes_when_the_engine_leaves_aircraft_mode(self):
        self.aircraft()
        self.press("L")
        self.app.state.mode = "LIVE"
        self.app.state.aircraft_listen = False
        self.app.draw()
        self.assertIsNone(self.app.overlay)
        self.assertEqual(self.app.overlay_kind, "")

    def test_listening_is_unavailable_outside_the_aio_aircraft_view(self):
        self.press("L")
        self.assertIsNone(self.app.overlay)
        self.assertTrue(self.app.engine.cmds.empty())
        self.app.open_overlay("airband")
        self.assertIsNone(self.app.overlay)
        self.assertIn("aircraft view", self.app.toast)
        self.app.state = State()
        self.app.open_overlay("airband")
        self.assertIsNone(self.app.overlay)
        self.assertIn("AIO v2", self.app.toast)

    def test_help_and_key_bar_document_listening(self):
        text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        for expected in ("L listen airband AM", "8.33 kHz", "decoding pauses while listening", "--airband"):
            self.assertIn(expected, text)
        self.aircraft()
        self.app.draw()
        self.assertIn("L listen", self.app.scr.dump_text())


class AirbandLaunchTests(unittest.TestCase):
    def test_airband_channel_and_squelch_apply_to_aircraft_mode(self):
        for mode, extra, expected in (("ADSB", [], 121.5), ("ADSB", ["--airband", "118.1"], 118.1),
                                      ("ADSB", ["--airband", "127.833333"], 127.833333),
                                      ("LIVE", ["--airband", "300.125"], 300.125)):
            with self.subTest(mode=mode, extra=extra):
                app = mock.Mock(state=State())
                squelch = ["--squelch", "12"] if mode == "ADSB" else []
                with mock.patch("hog.app.App", return_value=app):
                    self.assertEqual(main(["--frames", "1", "--radio", "aiov2", "--mode", mode,
                                           *squelch, *extra]), 0)
                self.assertEqual(app.state.aircraft_comms_mhz, expected)
                self.assertEqual(app.state.voice_squelch_db, 12 if squelch else 8)
                self.assertEqual(app.state.mode, mode)
                self.assertFalse(app.state.aircraft_listen)
                if mode == "ADSB":
                    self.assertEqual(app.state.centre_mhz, 1090.0)

    def test_invalid_airband_settings_fail_before_open(self):
        cases = [(["--radio", "aiov2", "--airband", value], "29.05-1740")
                 for value in ("28.9", "1740.1", "0")]
        cases += [(["--radio", "aiov2", "--airband", value], "finite") for value in ("nan", "inf", "tower")]
        cases += [(["--radio", "c5", "--airband", "121.5"], "requires an AIO"),
                  (["--demo", "--airband", "121.5"], "requires an AIO"),
                  (["--list-devices", "--airband", "121.5"], "cannot be used"),
                  (["--radio", "aiov2", "--mode", "PANO", "--squelch", "8"], "--squelch requires")]
        for args, expected in cases:
            with self.subTest(args=args), mock.patch("hog.app.App") as app, \
                    mock.patch("hog.aiov2.list_devices") as devices, \
                    contextlib.redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as raised:
                    main(["--frames", "1", *args])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(expected, error.getvalue())
                app.assert_not_called()
                devices.assert_not_called()


if __name__ == "__main__":
    unittest.main()
