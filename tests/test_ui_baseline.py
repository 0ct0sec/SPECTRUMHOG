# SPDX-License-Identifier: GPL-3.0-or-later
"""Fixed-state UI baseline; no receivers, workers or live telemetry involved.

Text fixtures make layout differences reviewable. Cell digests also guard
colours and emphasis. Intentional help changes have separate behavioral tests.
"""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from hog import theme
from hog.app import App
from hog.engine import configure_start
from hog.measure import SpectrumMeasurement
from hog.power import BatteryStatus
from hog.radios import AIOV2_PROFILE, C5_PROFILE


FIXTURES = Path(__file__).with_name("fixtures") / "ui-baseline"
SIZES = ((40, 12), (80, 24), (124, 27))
CASES = tuple((receiver, surface, size)
              for receiver in ("c5", "aiov2")
              for surface in ("live", "features") for size in SIZES) + tuple(
    ("aiov2", "airband", size)
    for size in ((40, 12), (40, 24), (60, 18), (80, 24), (124, 27)))


def fixture_name(receiver, surface, size):
    return "%s-%s-%dx%d" % (receiver, surface, *size)


def render_fixture(receiver, surface, size):
    """Construct and draw once under fixed clocks; never enter App.run().

    The cell digests were recorded in the neon theme, which was then the
    default. They stay a record of that palette's colours and emphasis.
    """
    with ExitStack() as stack:
        theme.apply("neon")
        stack.callback(theme.apply, theme.DEFAULT)
        stack.enter_context(patch("time.monotonic", return_value=1000.0))
        stack.enter_context(patch("time.time", return_value=1_700_000_000.0))
        stack.enter_context(patch("time.strftime", return_value="12:34"))
        stack.enter_context(patch("hog.power.BatteryMonitor.snapshot", return_value=
                                  BatteryStatus(73, 4.2, "Discharging", True)))
        stack.enter_context(patch("threading.Thread.start", side_effect=
                                  AssertionError("render fixture started a worker")))
        app = App(lambda: (_ for _ in ()).throw(AssertionError("receiver opened")),
                  headless=True, size=size)
        stack.callback(app.scr.out.close)
        s = app.state
        s.profile = AIOV2_PROFILE if receiver == "aiov2" else C5_PROFILE
        configure_start(s, s.profile.default_band, "LIVE")
        s.connected, s.device, s.fw = True, "Fixture receiver", "fixture-v1"
        s.frames_per_s, s.bytes_per_s, s.temperature = 25, 12345, 41.5
        span = s.profile.rates[s.rate] / 1e6
        half_bin = span / (2 * s.nfft) if receiver == "aiov2" else 0.0
        s.live_f0 = s.centre_mhz - span / 2 - half_bin
        s.live_f1 = s.centre_mhz + span / 2 - half_bin
        bins = np.arange(s.nfft)
        s.live = -65 + 42 * np.exp(-((bins - s.nfft * 0.6) / 28) ** 2)
        s.live_peak = s.live + 3
        s.live_rows = 1
        s.live_measurement = SpectrumMeasurement(
            (s.live_f0, s.live_f1, "snap", s.gain, s.bandwidth, s.nfft, s.navg),
            1000.0, -65.0, ())
        s.wf_acc, s.wf_acquired_at = s.live.copy(), 1000.0
        if surface == "features":
            app.open_overlay("features")
        elif surface == "airband":
            configure_start(s, "fm", "ADSB")
            app.open_overlay("airband")
            app.engine._drain_cmds()
            s.fm_status, s.voice_squelch_open, s.fm_snr_db = "Listening", True, 12.5
            s.aircraft_audio_at = 1000.0
            s.aircraft_buffer_seconds = 125
            s.aircraft_scan_hits = tuple((round(121.508333 + i * .025, 6), 12 + i, 970.0)
                                         for i in range(8))
        app.draw()
        cells = json.dumps(app.scr.cells, ensure_ascii=False, separators=(",", ":"))
        return app.scr.dump_text(), hashlib.sha256(cells.encode()).hexdigest()


class UiBaselineTests(unittest.TestCase):
    def test_fixed_frames_match_text_and_styling(self):
        digests = json.loads((FIXTURES / "cells.json").read_text())
        for receiver, surface, size in CASES:
            name = fixture_name(receiver, surface, size)
            with self.subTest(frame=name):
                text, digest = render_fixture(receiver, surface, size)
                self.assertEqual(text + "\n", (FIXTURES / (name + ".txt")).read_text())
                self.assertEqual(digest, digests[name])

    def test_fixed_frames_reproduce_from_fresh_apps(self):
        for receiver, surface, size in CASES:
            with self.subTest(receiver=receiver, surface=surface, size=size):
                self.assertEqual(render_fixture(receiver, surface, size),
                                 render_fixture(receiver, surface, size))

    def test_existing_command_order_and_hidden_shortcuts(self):
        cases = (
            ("c5", "LIVE", None, ("n", "v", "r", "t"),
             [("control", (key,)) for key in ("n", "v", "r", "t")]),
            ("aiov2", "ADSB", None, ("LEFT", "r", "n", "v", "t"),
             [("control", (key,)) for key in ("LEFT", "r", "n", "v", "t")]),
            ("aiov2", "LIVE", None, ("2", "2", "3"),
             [("band_next", ()), ("mode", ("PANO",)), ("band_next", ()),
              ("mode", ("PANO",)), ("mode", ("LIVE",))]),
            ("c5", "PANO", None, ("TAB", "TAB", "TAB"),
             [("control", ("TAB",))] * 3),
            ("aiov2", "ADSB", "airband", ("B", "[", "}", "\\", "m", "=", "C"),
             [("aircraft_buffer", ()), ("aircraft_replay", ("[",)),
              ("aircraft_replay", ("}",)), ("aircraft_replay", ("\\",)),
              ("fm_mute", ()), ("fm_volume", (.1,)), ("audio_record", ())]),
            ("c5", "LIVE", "vtx", ("s", "n", "d", "LEFT", "UP", "ESC"),
             [("vtx_scan", ()), ("vtx_seek", ()), ("vtx_dwell", ()),
              ("vtx_channel", (-1,)), ("vtx_step", (1,)), ("vtx_close", ())]),
            ("aiov2", "FM", None, ("-", "+", "=", "j", "k", "ESC", "C"),
             [("fm_volume", (-.1,)), ("fm_volume", (.1,)), ("fm_volume", (.1,)),
              ("fm_seek", (-1,)), ("fm_seek", (1,)), ("fm_seek_stop", ()), ("audio_record", ())]),
        )
        for receiver, mode, panel, keys, expected in cases:
            with self.subTest(receiver=receiver, mode=mode, panel=panel):
                app = App(lambda: None, headless=True, size=(80, 24))
                self.addCleanup(app.scr.out.close)
                app.state.profile = AIOV2_PROFILE if receiver == "aiov2" else C5_PROFILE
                configure_start(app.state, app.state.profile.default_band, mode)
                app.state.continuous = True  # n/v hidden in the C5 footer, still dispatchable.
                if panel:
                    app.open_overlay(panel)
                    while not app.engine.cmds.empty():
                        app.engine.cmds.get_nowait()
                for key in keys:
                    app.handle_key(key)
                self.assertEqual(list(app.engine.cmds.queue), expected)


if __name__ == "__main__":
    unittest.main()
