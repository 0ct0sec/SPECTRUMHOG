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

from hog import airband, aircraft, fm
from hog.__main__ import main
from hog.aircraft import Snapshot
from hog.app import App, airband_text
from hog.helptext import reference_lines as help_lines
from hog.engine import Engine, State, airband_step, configure_start
from hog.proto import Capture, HogError, HogProtocolError, HogTimeout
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


def synthetic_window(centre_mhz, carriers_db=(), seed=3, dc=0.0):
    """41 ms of noise at -26 dBFS with AM carriers (MHz, dB above the floor)."""
    rng = np.random.default_rng(seed)
    n = airband.SCAN_SAMPLES
    t = np.arange(n) / fm.SAMPLE_RATE
    samples = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.05 + dc
    for mhz, level_db in carriers_db:
        offset = (mhz - centre_mhz) * 1e6
        samples += (0.05 * 10 ** (level_db / 20) * (1 + 0.3 * np.cos(2 * np.pi * 1000 * t))
                    * np.exp(2j * np.pi * offset * t))
    iq = np.empty(2 * n, dtype=np.int8)
    iq[0::2] = np.clip(np.round(samples.real * 127), -127, 127)
    iq[1::2] = np.clip(np.round(samples.imag * 127), -127, 127)
    return iq.tobytes()


class AirbandScanModuleTests(unittest.TestCase):
    def test_channel_plan_covers_the_band_with_the_tuner_between_carriers(self):
        carriers = airband.channels()
        self.assertEqual((len(carriers), carriers[0], carriers[-1]), (2278, 118.0, 136.975))
        windows = airband.scan_windows()
        self.assertEqual(len(windows), 10)
        covered = [mhz for _, group in windows for mhz in group]
        self.assertEqual(covered, list(carriers))
        for centre, group in windows:
            self.assertAlmostEqual(((centre - 118.0) * 1000) % 25, 12.5)
            self.assertLessEqual(group[-1] - group[0], 2.0)
            self.assertLess(max(abs(mhz - centre) for mhz in group), 1.01)
        self.assertEqual(windows[0][0], 118.9875)
        self.assertEqual(windows[-1], (136.4875, carriers[2160:]))
        self.assertEqual(airband.window_index(121.5), 1)
        self.assertEqual(airband.window_index(136.975), 9)
        self.assertEqual(airband.window_index(118.0), 0)
        self.assertEqual(airband.window_index(300.0), 0)

    def test_activity_finds_carriers_above_the_local_floor_only(self):
        centre, carriers = airband.scan_windows()[1]
        self.assertEqual(airband.activity(synthetic_window(centre), fm.SAMPLE_RATE, centre, carriers, 8.0), [])
        hits = airband.activity(synthetic_window(centre, ((121.525, 20), (120.1, 10))),
                                fm.SAMPLE_RATE, centre, carriers, 8.0)
        self.assertEqual([mhz for mhz, _ in hits], [121.525, 120.1])
        self.assertGreater(hits[0][1], hits[1][1] + 5)
        self.assertGreater(hits[1][1], 8)
        self.assertEqual(airband.activity(synthetic_window(centre, ((121.525, 20), (120.1, 10))),
                                          fm.SAMPLE_RATE, centre, carriers, hits[1][1] + 1), hits[:1])
        # The tuner DC residue sits between 120.975 and 121.000 and is excluded.
        self.assertEqual(airband.activity(synthetic_window(centre, dc=0.3), fm.SAMPLE_RATE, centre, carriers, 8.0), [])
        # A window edge channel still measures against its own floor.
        edge_centre, edge_group = airband.scan_windows()[0]
        edge = airband.activity(synthetic_window(edge_centre, ((119.975, 15),)), fm.SAMPLE_RATE,
                                edge_centre, edge_group, 8.0)
        self.assertEqual([mhz for mhz, _ in edge], [119.975])
        for threshold in (float("nan"), float("inf")):
            self.assertEqual(airband.activity(synthetic_window(centre, ((121.525, 20),)), fm.SAMPLE_RATE,
                                              centre, carriers, threshold), [])
        self.assertEqual(airband.activity(b"", fm.SAMPLE_RATE, centre, carriers, 8.0), [])
        # Channels outside the sampled span are ignored, not reported.
        self.assertEqual(airband.activity(synthetic_window(centre, ((121.525, 20),)), fm.SAMPLE_RATE,
                                          centre, (118.0, 136.975), 8.0), [])

    def test_scan_finds_each_833_carrier_without_duplicate_neighbours(self):
        centre, carriers = airband.scan_windows()[1]
        for mhz in (120.0, 120.008333, 120.016667, 120.983333, 120.991667,
                    121.5, 121.508333, 121.516667, 121.983333, 121.991667):
            with self.subTest(mhz=mhz):
                hits = airband.activity(synthetic_window(centre, ((mhz, 20),)),
                                        fm.SAMPLE_RATE, centre, carriers, 8.0)
                self.assertEqual([hit[0] for hit in hits], [mhz])
        hits = airband.activity(synthetic_window(centre, ((121.5, 20), (121.508333, 10))),
                                fm.SAMPLE_RATE, centre, carriers, 8.0)
        self.assertEqual([hit[0] for hit in hits], [121.5, 121.508333])

    def test_833_scan_rejects_dc_but_keeps_adjacent_carriers(self):
        centre, carriers = airband.scan_windows()[1]
        self.assertEqual(airband.activity(synthetic_window(centre, dc=0.7),
                                          fm.SAMPLE_RATE, centre, carriers, 8.0), [])
        for mhz in (120.983333, 120.991667):
            with self.subTest(mhz=mhz):
                hits = airband.activity(synthetic_window(centre, ((mhz, 15),), dc=0.3),
                                        fm.SAMPLE_RATE, centre, carriers, 8.0)
                self.assertEqual([hit[0] for hit in hits], [mhz])

    def test_833_window_edges_have_no_gaps_or_overlapping_ownership(self):
        windows = airband.scan_windows()
        for index, (_, carriers) in enumerate(windows):
            self.assertEqual(airband.window_index(carriers[0]), index)
            self.assertEqual(airband.window_index(carriers[-1]), index)
            if index:
                previous = windows[index - 1][1][-1]
                self.assertAlmostEqual(carriers[0] - previous, 1 / airband.GRID_PER_MHZ, places=6)

    def test_activity_uses_current_capture_and_sample_geometry(self):
        centre, carriers = airband.scan_windows()[1]
        iq = synthetic_window(centre, ((121.5, 20),))
        for rate, tuned, candidates, expected in (
                (fm.SAMPLE_RATE, centre, carriers, 121.5),
                (fm.SAMPLE_RATE / 2, centre, [121.24375, 121.5], 121.24375),
                (fm.SAMPLE_RATE, centre + 1, [121.5, 122.5], 122.5)):
            with self.subTest(rate=rate, tuned=tuned):
                hits = airband.activity(iq, rate, tuned, candidates, 8.0)
                self.assertEqual([hit[0] for hit in hits], [expected])
        self.assertEqual(airband.activity(synthetic_window(centre), fm.SAMPLE_RATE,
                                          centre, carriers, 8.0), [])


class AirbandEngineTests(unittest.TestCase):
    def engine(self, mode="ADSB", **overrides):
        settings = dict(profile=AIOV2_PROFILE, mode=mode, band="fm", centre_mhz=1090,
                        connected=True, rate=2)
        settings.update(overrides)
        e = Engine(lambda: None, State(**settings), threading.Lock())
        e.radio = Mock(bytes_in=0)
        tuned = {"mhz": 1090.0}
        e.radio.set_freq.side_effect = lambda mhz: tuned.__setitem__("mhz", mhz)
        e.radio.read_stream.side_effect = lambda n, rate, prefetch=True: Capture(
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
        self.demod.squelch_closed_samples = 0
        self.addCleanup(demod_patch.stop)
        e.radio.capture.side_effect = lambda n, rate: Capture(n, fm.SAMPLE_RATE, tuned["mhz"], b"\x00\x00" * n)
        activity_patch = patch("hog.engine.airband.activity")
        self.activity = activity_patch.start()
        self.activity.return_value = []
        self.addCleanup(activity_patch.stop)
        self.addCleanup(e._stop_streams)
        return e

    def scanning(self, **overrides):
        e = self.engine(**overrides)
        e._apply("aircraft_listen", (True,))
        e._comms_once()
        self.assertTrue(e._apply("aircraft_scan", (True,)))
        return e

    def test_scan_needs_listening_and_a_squelch_threshold(self):
        e = self.engine()
        self.assertFalse(e._apply("aircraft_scan", (True,)))
        self.assertFalse(e.state.aircraft_scan)
        e._apply("aircraft_listen", (True,))
        e._apply("voice_squelch", (-100,))
        e._apply("aircraft_scan", (True,))
        self.assertFalse(e.state.aircraft_scan)
        self.assertIn("above 0 dB", e.state.error)
        e._apply("voice_squelch", (8,))
        e._comms_once()
        self.assertTrue(e._apply("aircraft_scan", (True,)))
        e.radio.stop_stream.assert_called_once()
        self.assertTrue(e.state.aircraft_scan)
        self.assertEqual((e.state.aircraft_scan_position, e.state.aircraft_scan_total), (0, 10))
        self.assertEqual(e.state.fm_status, "Scanning airband 118-137 MHz")
        self.assertIn("Scanning airband AM", e.state.aircraft_status)

    def test_scan_sweeps_windows_from_the_current_channel_and_parks_on_a_hit(self):
        e = self.scanning()
        e._comms_once()
        self.assertEqual(e.radio.set_freq.call_args.args, (120.9875,))
        self.assertEqual(e.radio.capture.call_args.args, (airband.SCAN_SAMPLES, 0))
        self.assertEqual(self.activity.call_args.args[2:], (120.9875, airband.scan_windows()[1][1], 8.0))
        self.assertEqual((e.state.aircraft_scan_position, e.state.aircraft_scan_total), (2, 10))
        self.assertIn("window 2/10", e.state.fm_status)
        self.assertEqual(e.state.aircraft_comms_mhz, 121.5)
        self.activity.return_value = [(123.45, 14.2), (122.1, 9.0)]
        e._comms_once()
        self.assertEqual(e.radio.set_freq.call_args.args, (122.9875,))
        self.assertEqual(e.state.aircraft_comms_mhz, 123.45)
        self.assertEqual(e.state.fm_snr_db, 14.2)
        self.assertIn("Scan stopped at 123.450 MHz", e.state.fm_status)
        self.assertIn("Listening 123.450 MHz AM", e.state.aircraft_status)
        self.assertEqual([hit[:2] for hit in e.state.aircraft_scan_hits], [(123.45, 14.2), (122.1, 9.0)])
        self.assertTrue(e.state.aircraft_scan)
        # Parked: the usual AM stream plays the hit, and the open squelch holds it.
        self.activity.reset_mock()
        e._comms_once()
        self.activity.assert_not_called()
        self.assertEqual(e.radio.set_freq.call_args.args, (123.2,))
        self.assertEqual(self.output.write.call_count, 2)
        self.assertEqual(e.state.fm_status, "Scan holding")
        self.assertTrue(e.state.aircraft_scan_holding)
        self.assertEqual(e.state.centre_mhz, 1090)
        self.decoder.start.assert_not_called()

    def test_closed_squelch_resumes_the_sweep_after_the_hold(self):
        e = self.scanning()
        self.activity.return_value = [(123.45, 14.2)]
        e._comms_once()
        e._comms_once()
        self.demod.squelch_open = False
        self.demod.squelch_closed_samples = fm.AUDIO_RATE
        e._comms_once()
        self.assertIn("scan resumes in 2 s", e.state.fm_status)
        self.assertEqual(self.output.write.call_count, 3)
        self.demod.squelch_closed_samples = int(airband.SCAN_HOLD_S * fm.AUDIO_RATE)
        e._comms_once()
        self.assertEqual(self.output.write.call_count, 3)
        self.assertEqual(e.state.fm_status, "Scanning airband 118-137 MHz")
        self.assertIn("Scanning airband AM", e.state.aircraft_status)
        self.assertTrue(e.state.aircraft_scan)
        self.activity.return_value = []
        e._comms_once()
        # The sweep continues after the window that produced the hit.
        self.assertEqual(e.radio.set_freq.call_args.args, (122.9875,))
        self.assertEqual(e.state.aircraft_comms_mhz, 123.45)

    def test_skip_locks_out_the_parked_channel_until_the_panel_closes(self):
        e = self.scanning()
        self.assertFalse(e._apply("aircraft_scan_skip", ()))
        self.activity.return_value = [(123.45, 14.2)]
        e._comms_once()
        e._comms_once()
        self.assertTrue(e._apply("aircraft_scan_skip", ()))
        self.assertIn("Skipping 123.450 MHz", e.state.fm_status)
        self.assertEqual(e.state.aircraft_scan_skipped, (123.45,))
        self.assertEqual(e.radio.stop_stream.call_count, 2)
        e._comms_once()
        self.assertIn("window", e.state.fm_status)
        self.assertEqual(e.state.aircraft_comms_mhz, 123.45)
        self.assertEqual([hit[:2] for hit in e.state.aircraft_scan_hits], [(123.45, 14.2)])
        # Steady local spurs come back on every pass: a lock-out survives a
        # scan restart and ends only when listening ends.
        e._apply("aircraft_scan", (False,))
        e._apply("aircraft_scan", (True,))
        e._comms_once()
        self.assertIn("window", e.state.fm_status)
        self.assertEqual(e.state.aircraft_scan_skipped, (123.45,))
        self.activity.return_value = [(123.45, 14.2), (118.1, 9.0)]
        e._comms_once()
        self.assertIn("Scan stopped at 118.100 MHz", e.state.fm_status)
        e._apply("aircraft_listen", (False,))
        self.assertEqual(e.state.aircraft_scan_skipped, ())
        e._apply("aircraft_listen", (True,))
        e._apply("aircraft_scan", (True,))
        self.activity.return_value = [(123.45, 14.2)]
        e._comms_once()
        self.assertIn("Scan stopped at 123.450 MHz", e.state.fm_status)

    def test_manual_tuning_stop_key_or_leaving_ends_the_scan(self):
        e = self.scanning()
        e._apply("aircraft_comms_step", ("RIGHT",))
        self.assertFalse(e.state.aircraft_scan)
        self.assertEqual(e.state.aircraft_comms_mhz, 121.525)
        self.assertIn("Listening 121.525 MHz AM", e.state.aircraft_status)
        e._apply("aircraft_scan", (True,))
        self.assertTrue(e._apply("aircraft_comms", (121.525,)))
        self.assertFalse(e.state.aircraft_scan)
        e._apply("aircraft_scan", (True,))
        self.activity.return_value = [(123.45, 14.2)]
        e._comms_once()
        e._comms_once()
        self.assertTrue(e._apply("aircraft_scan", (False,)))
        self.assertFalse(e.state.aircraft_scan)
        # Stopping a parked scan keeps playing that channel without a gap.
        self.assertEqual(e.radio.stop_stream.call_count, 1)
        created = self.demod_class.call_count
        e._comms_once()
        self.assertEqual(self.demod_class.call_count, created)
        self.assertEqual(e.state.fm_status, "Listening")
        self.assertEqual(e.state.aircraft_comms_mhz, 123.45)
        for command, args in (("aircraft_listen", (False,)), ("mode", ("LIVE",))):
            with self.subTest(command=command):
                e._apply("aircraft_listen", (True,))
                e._apply("aircraft_scan", (True,))
                e._apply(command, args)
                self.assertFalse(e.state.aircraft_scan)
                self.assertEqual(e.state.aircraft_scan_hits, ())
                self.assertEqual(e.state.aircraft_scan_total, 0)
                e._apply("mode", ("ADSB",))

    def test_scan_sweep_discards_a_window_when_commands_change_its_meaning(self):
        for command, args in (("aircraft_scan", (False,)), ("aircraft_listen", (False,)),
                              ("aircraft_comms_step", ("RIGHT",)), ("paused", (True,))):
            with self.subTest(command=command):
                e = self.scanning()
                self.activity.return_value = [(123.45, 14.2)]
                capture = e.radio.capture.side_effect

                def queue_command(*call_args):
                    e.post(command, *args)
                    return capture(*call_args)

                e.radio.capture.side_effect = queue_command
                e._comms_once()
                self.assertNotEqual(e.state.aircraft_comms_mhz, 123.45)
                self.assertEqual(e.state.aircraft_scan_hits, ())

    def test_scan_capture_is_validated_and_zero_squelch_stops_it(self):
        e = self.scanning()
        valid = Capture(airband.SCAN_SAMPLES, fm.SAMPLE_RATE, 120.9875, b"\x00\x00" * airband.SCAN_SAMPLES)
        for changes in (dict(rate_hz=1024000), dict(mhz=121.0), dict(n=airband.SCAN_SAMPLES - 1),
                        dict(iq=valid.iq[:-2])):
            with self.subTest(changes=list(changes)):
                e.radio.capture.side_effect = None
                e.radio.capture.return_value = replace(valid, **changes)
                with self.assertRaisesRegex(HogError, "Airband scan returned unexpected"):
                    e._comms_once()
        e.state.voice_squelch_db = 0
        e._comms_once()
        self.assertFalse(e.state.aircraft_scan)
        self.assertIn("0 dB", e.state.fm_status)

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
        self.demod_class.assert_called_once_with("AM", fm.SAMPLE_RATE, 250000, 8,
                                                 speech_squelch=True, afc=True, afc_hz=0.0)
        self.assertEqual(self.demod.process.call_args.kwargs, {"squelch_db": 8})
        self.assertEqual(self.output.write.call_count, 2)
        self.assertEqual(e.state.fm_status, "Listening")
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
        self.assertEqual(e.state.fm_status, "Listening")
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

    def test_audio_restarts_preserve_unrelated_errors(self):
        e = self.engine()
        e._apply("aircraft_listen", (True,))
        e.state.error = "cannot save capture: disk full"
        e._comms_once()
        e._apply("gain", (4,))
        e._comms_once()
        self.assertEqual(e.state.error, "cannot save capture: disk full")
        self.assertEqual(e.state.fm_status, "Listening")
        self.assertEqual(self.output.write.call_count, 2)

    def test_listening_handover_preserves_unrelated_errors_in_both_directions(self):
        for error in ("cannot save capture: disk full", "Squelch change must be finite"):
            with self.subTest(error=error):
                e = self.engine()
                e._aircraft_once()
                e.state.error = error
                e._apply("aircraft_listen", (True,))
                self.assertEqual(e.state.error, error)
                e._comms_once()
                self.assertEqual(e.state.error, error)
                e._apply("aircraft_listen", (False,))
                self.assertEqual(e.state.error, error)
                e._aircraft_once()
                self.assertEqual(e.state.error, error)

    def test_listening_handover_clears_only_the_failure_being_retried(self):
        for field, error in (("aircraft_error", "readsb exited"),
                             ("_fm_audio_error", "Audio output failed"),
                             ("_aircraft_acquisition_error", "timeout: stream read")):
            for unrelated in (False, True):
                with self.subTest(field=field, unrelated=unrelated):
                    e = self.engine()
                    e._apply("aircraft_listen", (True,))
                    setattr(e.state if field == "aircraft_error" else e, field, error)
                    e.state.error = "cannot save capture: disk full" if unrelated else error
                    e._apply("aircraft_listen", (False,))
                    self.assertEqual(e.state.error, "cannot save capture: disk full" if unrelated else "")
                    self.assertEqual(getattr(e.state if field == "aircraft_error" else e, field), "")

    def test_audio_freshness_uses_acquisition_time_and_requires_successful_output(self):
        e = self.engine()
        e._apply("aircraft_listen", (True,))
        clock = [100.0]
        self.output.write.side_effect = lambda *args: clock.__setitem__(0, 110.0)
        with patch("hog.engine.time.monotonic", side_effect=lambda: clock[0]):
            e._comms_once()
        self.assertEqual(e.state.aircraft_audio_at, 100.0)
        self.output.write.side_effect = HogError("Audio output failed")
        e._comms_once()
        self.assertEqual(e.state.aircraft_audio_at, 0.0)

    def test_acquisition_gaps_invalidate_airband_audio_freshness(self):
        for command, args in (("aircraft_comms", (118.1,)), ("aircraft_listen", (False,)),
                              ("aircraft_scan", (True,)), ("gain", (4,)),
                              ("paused", (True,)), ("mode", ("LIVE",)),
                              ("capture", (16384,))):
            with self.subTest(command=command):
                e = self.engine()
                e._apply("aircraft_listen", (True,))
                e._comms_once()
                self.assertGreater(e.state.aircraft_audio_at, 0.0)
                with patch.object(e, "_capture"):
                    e._apply(command, args)
                self.assertEqual(e.state.aircraft_audio_at, 0.0)

    def test_audio_recovers_acquisition_failures_without_hiding_control_errors(self):
        for failure in (HogTimeout("audio read"), HogProtocolError("bad audio reply"),
                        HogError("capture refused")):
            for rejected_command in (False, True):
                with self.subTest(failure=failure, rejected_command=rejected_command):
                    e = self.engine()
                    e._apply("aircraft_listen", (True,))
                    read = e.radio.read_stream.side_effect
                    attempts = 0

                    def flaky_read(*args):
                        nonlocal attempts
                        attempts += 1
                        if attempts == 1:
                            raise failure
                        if rejected_command:
                            e.post("voice_squelch", float("nan"))
                        return read(*args)

                    e.radio.read_stream.side_effect = flaky_read
                    with patch.object(e, "_bytes_rate", side_effect=lambda: e.post("quit")), \
                            patch.object(e, "_wait", return_value=True):
                        self.assertFalse(e._serve())
                    self.assertEqual(e.state.error, "Squelch change must be finite" if rejected_command else "")
                    self.assertEqual(e._aircraft_acquisition_error, "")
                    self.output.write.assert_called_once()

    def test_stopping_a_failed_scan_clears_the_fault_after_audio_recovers(self):
        e = self.scanning()
        e.radio.capture.side_effect = HogTimeout("scan capture")

        def stop_scan(*args):
            e._apply("aircraft_scan", (False,))

        e.radio.sync.side_effect = stop_scan
        with patch.object(e, "_bytes_rate", side_effect=lambda: e.post("quit")), \
                patch.object(e, "_wait", return_value=True):
            self.assertFalse(e._serve())
        self.assertFalse(e.state.aircraft_scan)
        self.assertEqual(e.state.error, "")
        self.assertEqual(e._aircraft_acquisition_error, "")
        self.assertEqual(self.output.write.call_count, 2)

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
        s.fm_status = "Listening"
        s.fm_snr_db = 9.5
        s.aircraft_audio_at = time.monotonic()
        s.voice_squelch_open = True
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("AIRBAND LISTEN", "121.500 MHz  AM voice", "Listening",
                         "Squelch 8 dB OPEN | SNR 9.5 dB | volume 50%", "MANUAL / CHANNEL",
                         "ADS-B PAUSED", "decoding paused", "aircraft keep aging",
                         "25kHz", "8.33kHz", "Esc / L resume 1090 MHz"):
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
        self.assertEqual(self.app.tune_entry, "28.9")
        self.press("ESC")  # Cancel the rejected entry before operating the radio.
        self.assertEqual(self.app.overlay_kind, "airband")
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
        self.assertEqual(self.app._aircraft_selected, "ABC123")
        self.assertIn("ADS-B PAUSED", self.app.scr.dump_text())
        self.press("L")
        self.app.draw()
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
        self.assertIn("1090 MHz decoding paused; aircraft keep aging.", text)
        self.assertIn("Esc / L resume 1090 MHz", text)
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

    def test_scan_keys_and_panel_report_sweep_progress_and_hits(self):
        self.aircraft()
        s = self.app.state
        self.press("L", "s")
        self.assertTrue(s.aircraft_scan)
        now = time.monotonic()
        s.aircraft_scan_position, s.aircraft_scan_total = 3, 10
        s.fm_status = "Scanning airband 118-137 MHz - window 3/10"
        s.aircraft_scan_hits = ((121.525, 14.2, now - 3), (118.1, 9.0, now - 41))
        s.aircraft_scan_skipped = (120.0, 125.0)
        self.app.draw()
        text = self.app.scr.dump_text()
        for expected in ("SCAN 3/10  2 locked out", "window 3/10", "SCAN HITS", "1  121.525 MHz      14dB    3s",
                         "2  118.100 MHz       9dB   41s",
                         "ACTIVITY / SWEEP", "last tuned", "[s] Stop activity", "[n] Lockout", "[N] Next"):
            self.assertIn(expected, text)
        self.press("n")
        self.assertTrue(s.aircraft_scan)
        self.press("RIGHT")
        self.assertFalse(s.aircraft_scan)
        self.assertEqual(s.aircraft_comms_mhz, 121.525)
        self.press("s", "s")
        self.assertFalse(s.aircraft_scan)
        self.assertEqual(self.app.overlay_kind, "airband")
        self.press(",", ",", ",", ",", ",", ",", ",", ",", "s")
        self.assertFalse(s.aircraft_scan)
        self.assertIn("above 0 dB", s.error)
        self.press("ESC")
        self.assertFalse(s.aircraft_listen)

    def test_help_and_key_bar_document_listening(self):
        text = "\n".join(line if isinstance(line, str) else line[0] for line in help_lines(124, True))
        for expected in ("L: Listen to airband", "8.33 kHz", "decoding pauses while listening", "--airband",
                         "s: Activity scan", "Scan 118-137 MHz for channels above squelch"):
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
                    mock.patch("hog.aiov2.device_count", return_value=0), \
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
