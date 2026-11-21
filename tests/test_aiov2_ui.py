# SPDX-License-Identifier: GPL-3.0-or-later
"""AIO controls, source metadata and decimal tuning agree on the screen."""
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog.aiov2 import AIOV2Radio
from hog.app import App
from hog import actions, helptext
from tests.help_assertions import logical_text, rendered_segments
from hog.engine import configure_start
from hog.proto import Capture, Spectrum
from hog.radios import AIOV2_PROFILE, aio_programmed_bandwidth, bandwidth_text
from hog.features import feature_groups


class AIOV2UITests(unittest.TestCase):
    def setUp(self):
        self.app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "PANO")

    def press(self, *keys):
        for key in keys:
            self.app.handle_key(key)
        self.app.engine._drain_cmds()

    def test_span_occupancy_panel_names_the_fraction_and_keeps_levels_in_dbfs(self):
        app = self.app
        app.state.mode = "LIVE"
        app.state.connected = True
        app.state.centre_mhz = 145.0
        nfft = app.state.nfft
        fs = AIOV2_PROFILE.rates[app.state.rate] / 1e6
        half = fs / (2 * nfft)
        f0, f1 = 145.0 - fs / 2 - half, 145.0 + fs / 2 - half
        db = np.full(nfft, -80.0)
        db[: nfft // 10] = -40.0
        app.state.live = db
        app.state.live_f0, app.state.live_f1 = f0, f1
        app.state.live_rows = 1
        app.state.live_measurement = app.engine._measure_spectrum(
            db, f0, f1, "snap", time.monotonic())
        app.draw()
        app.handle_key("o")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("SPAN", text)
        self.assertIn("1/8s", text)
        self.assertIn("noise floor + 8 dB", text)
        self.assertIn("uncalibrated dBFS", text)
        self.assertNotIn("Wi-Fi channel", text)
        self.assertIn("%.6f MHz" % f0, text)

    def test_span_occupancy_follows_the_span_that_arrives_after_the_panel_opens(self):
        app = self.app
        app.state.mode = "LIVE"
        app.state.connected = True
        app.handle_key("o")
        app.draw()
        self.assertIn("No span is on screen", app.scr.dump_text())
        nfft = app.state.nfft
        fs = AIOV2_PROFILE.rates[app.state.rate] / 1e6
        half = fs / (2 * nfft)

        def show(centre):
            f0 = centre - fs / 2 - half
            f1 = centre + fs / 2 - half
            db = np.full(nfft, -80.0)
            db[0] = -40.0
            app.state.centre_mhz = centre
            app.state.live = db
            app.state.live_f0, app.state.live_f1 = f0, f1
            app.state.live_rows += 1
            app.state.live_measurement = app.engine._measure_spectrum(
                db, f0, f1, "snap", time.monotonic())
            app.draw()
            return f0

        first = show(145.0)
        text = app.scr.dump_text()
        self.assertIn("1/8s", text)
        self.assertIn("%.6f MHz" % first, text)
        self.assertNotIn("No span is on screen", text)
        second = show(433.0)
        text = app.scr.dump_text()
        self.assertIn("%.6f MHz" % second, text)
        self.assertNotIn("%.6f MHz" % first, text)

    def test_decimal_entry_arrow_keys_and_capture_keep_the_frequency(self):
        self.press("f", *"125.125", "ENTER", "3", "RIGHT", "RIGHT", "LEFT")
        self.assertEqual(self.app.state.centre_mhz, 125.135)
        self.app.state.rate = 1
        self.app.open_overlay("capture")
        self.assertEqual(self.app._capture_settings, (125.135, 1))
        self.assertIn("125.135 MHz, rate 2.048 MS/s", self.app.overlay.lines[0])

    def test_tuning_and_capture_prompts_keep_khz_precision_above_one_ghz(self):
        self.press("f", *"1090.125", "ENTER")
        self.assertEqual(self.app.state.centre_mhz, 1090.125)
        self.assertEqual(self.app.toast, "tune 1090.125 MHz")
        self.app.state.connected = True
        self.app.open_overlay("capture")
        self.assertIn("1090.125 MHz", self.app.overlay.lines[0])
        self.app.handle_key("ENTER")
        self.assertEqual(self.app.engine.cmds.get_nowait(), ("capture", (16384, 1090.125, 0)))

    def test_buffered_preset_changes_cycle_every_band_and_restore_fm_cursor(self):
        self.press("RIGHT", "2", "2", "2", "2")
        self.assertEqual(self.app.state.band, "ism")
        self.press("1")
        self.assertEqual(self.app.state.band, "fm")
        self.assertEqual(self.app.state.centre_mhz, 98.01)

    def test_unavailable_modes_and_panels_keep_the_current_view(self):
        self.press("3")
        for key in ("S", "W"):
            with self.subTest(key=key):
                self.press(key)
                self.assertEqual(self.app.state.mode, "LIVE")
                self.assertIsNone(self.app.overlay)
                self.assertIn("unavailable", self.app.toast)
        self.press("o")
        self.assertEqual(self.app.overlay_kind, "channels")
        self.app.handle_key("ESC")
        self.assertIsNone(self.app.overlay)
        self.press("t")
        self.assertFalse(self.app.state.continuous)
        self.assertIn("does not support", self.app.state.error)

    def test_live_spectrum_with_rtl_rate_is_visible_and_describes_its_gain(self):
        app, s = self.app, self.app.state
        s.mode, s.centre_mhz, s.rate = "LIVE", 125.125, 1
        s.connected, s.device, s.fw = True, "AIO v2 RTL-SDR", "librtlsdr"
        s.gain_values, s.gain = (0, 90, 140), 1
        db = np.full(s.nfft, -70, dtype=float)
        db[700:710] = -20
        app.engine.radio = Mock()
        app.engine.radio.spec.return_value = Spectrum(
            s.centre_mhz, s.nfft, 2_048_000, (db * 100).astype("<i2").tobytes())
        app.engine._live_once()
        app.draw()
        text = app.scr.dump_text()
        self.assertTrue(app.signals)
        self.assertIn("LIVE 125.125 MHz", text)
        self.assertIn("gain 9.0 dB", text)
        self.assertIn("2.048 MS/s", text)
        self.assertNotIn("waiting for a spectrum", text)
        # A later tune must clear the old waterfall even within 0.1 MHz.
        old_key = app.wf_mode
        s.centre_mhz += 0.01
        app.engine.radio.spec.return_value.mhz = s.centre_mhz
        app.engine._live_once()
        app.draw()
        self.assertNotEqual(app.wf_mode, old_key)

    def test_trackball_keeps_sub_megahertz_tuning(self):
        self.app._plot = (10, 4, 101, 10, 124, 126.5)
        self.app._handle_mouse(0, 56, 6, True)
        self.assertEqual(self.app._pointer_mhz, 125.125)

    def test_fft_tone_frequency_and_signal_selection_share_bin_centres(self):
        app, s = self.app, self.app.state
        s.mode, s.centre_mhz, s.nfft, s.navg = "LIVE", 100.125, 512, 4
        offset = 37
        expected_mhz = s.centre_mhz + offset * 2.4 / s.nfft
        tone = 64 * np.exp(2j * np.pi * offset * np.arange(s.nfft * s.navg) / s.nfft)
        iq = np.column_stack((tone.real, tone.imag)).round().astype(np.int8).tobytes()
        radio = AIOV2Radio()
        radio.set_freq = Mock()
        radio.capture = Mock(return_value=Capture(s.nfft * s.navg, 2_400_000, s.centre_mhz, iq))
        app.engine.radio = radio
        app.engine._live_once()
        app.draw()
        self.assertTrue(app.signals)
        self.assertAlmostEqual(app.signals[0].mhz, expected_mhz, places=8)
        app.open_overlay("signals")
        app.handle_key("ENTER")
        app.engine._drain_cmds()
        self.assertAlmostEqual(s.centre_mhz, expected_mhz, delta=0.001)

    def test_interactive_loop_applies_a_small_trackball_retune(self):
        app = self.app
        app.headless = False
        app.state.mode, app.state.centre_mhz, app.state.rate = "LIVE", 125.125, 2
        app._plot = (10, 4, 101, 10, 124.613, 125.637)
        # One column right of centre is about 10 kHz at this sample rate.
        with patch.object(app.engine, "start"), patch.object(app.engine, "join"), \
                patch.object(app.engine, "post") as post, \
                patch.object(app, "_setup_tty"), patch.object(app, "_restore_tty"), \
                patch.object(app.scr, "enter"), patch.object(app.scr, "leave"), \
                patch.object(app, "splash"), patch.object(app, "draw"), \
                patch.object(app, "_read_key", side_effect=[("mouse", 0, 62, 6, True), None]):
            app.run(frames=1)
        post.assert_any_call("centre", 125.13524)

    def test_help_and_diagnostics_describe_the_selected_radio(self):
        self.press("h")
        self.app.draw()
        text = logical_text(self.app.overlay.lines)
        self.assertIn("FM panorama", text)
        self.assertNotIn("2.4 GHz panorama", text)
        self.assertIn("10 kHz", text)
        self.press("ESC", "i")
        self.assertTrue(any("HF direct sampling" in line for line in self.app.overlay.lines))
        self.assertFalse(any("HOGSTAT" in line for line in self.app.overlay.lines))

    def test_help_and_diagnostics_remain_readable_when_scrolled_at_every_size(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            for kind in ("help", "radio"):
                with self.subTest(size=size, kind=kind):
                    self.app.scr.resize(size)
                    self.app.open_overlay(kind)
                    # Every segment in either help column must be reachable;
                    # clipped line endings cannot be recovered horizontally.
                    for index, line in enumerate(self.app.overlay.lines):
                        self.app.overlay.scroll = index
                        self.app.draw()
                        for segment in rendered_segments(line):
                            self.assertIn(segment, self.app.scr.dump_text())

    def test_open_help_reflows_after_terminal_resize(self):
        self.app.open_overlay("help")
        original = logical_text(self.app.overlay.lines)
        self.app.scr.resize((40, 12))
        self.app.draw()
        wrapped = self.app.overlay.lines
        self.assertEqual(logical_text(wrapped).split(), original.split())
        self.assertTrue(all(len(segment) <= 30 for line in wrapped for segment in rendered_segments(line)))

    def test_open_diagnostics_expand_after_terminal_resize(self):
        self.app.scr.resize((40, 12))
        self.app.open_overlay("radio")
        self.app.scr.resize((80, 24))
        self.app.draw()
        for index, line in enumerate(self.app.overlay.lines):
            self.app.overlay.scroll = index
            self.app.draw()
            self.assertIn(line, self.app.scr.dump_text())

    def test_diagnostics_show_only_connected_receiver_correction(self):
        s = self.app.state
        for correction in (-12, 0, 8):
            with self.subTest(correction=correction):
                s.connected, s.freq_correction_ppm = True, correction
                self.app.open_overlay("radio")
                self.app.draw()
                self.assertIn("Frequency correction: %+d ppm" % correction,
                              self.app.scr.dump_text())
        s.connected = False
        self.app.open_overlay("radio")
        self.assertIn("Frequency correction: -- (receiver not ready)", self.app.overlay.lines)
        s.connected, s.freq_correction_ppm = True, None
        self.app.open_overlay("radio")
        self.assertIn("Frequency correction: -- (receiver not ready)", self.app.overlay.lines)

    def test_status_shows_the_filter_the_mode_actually_uses(self):
        s = self.app.state
        s.connected, s.device, s.fw = True, "Fixture receiver", "fixture-v1"
        s.mode = "LIVE"
        self.app.draw()
        self.assertIn("bw auto", self.app.scr.dump_text())
        s.bandwidth = 350_000
        self.app.draw()
        self.assertIn("bw 350 kHz", self.app.scr.dump_text())
        s.mode = "FM"
        self.app.draw()
        self.assertIn("bw 1.2 MHz", self.app.scr.dump_text())
        self.assertEqual(bandwidth_text(AIOV2_PROFILE, aio_programmed_bandwidth("FM", 350_000)), "1.2 MHz")
        s.mode = "ADSB"
        self.app.draw()
        text = self.app.scr.dump_text()
        self.assertIn("bw auto", text)
        self.assertNotIn("bw 350 kHz", text)
        self.assertIn("1.2 MHz", " ".join(helptext.AIO_NOTES))
        self.assertIn("start at 1.2 MHz", " ".join(helptext.AIO_NOTES))
        # The FFT clause is the long field. A 60-column line keeps the filter
        # and drops that clause; HF direct sampling is not a filter width.
        self.app.scr.resize((60, 18))
        s.mode, s.bandwidth = "LIVE", 350_000
        self.app.draw()
        self.assertIn("bw 350 kHz", self.app.scr.dump_text().splitlines()[-2])
        s.centre_mhz, s.radio_caps = 7.1, frozenset({"HF_DIRECT"})
        self.app.draw()
        narrow = self.app.scr.dump_text().splitlines()[-2]
        self.assertIn("bw bypass", narrow)
        self.assertNotIn("350 kHz", narrow)
        s.mode = "USB"
        self.app.draw()
        sideband = self.app.scr.dump_text().splitlines()[-2]
        self.assertIn("bw bypass", sideband)
        self.assertNotIn("350 kHz", sideband)
        self.assertIn("HF direct", self.app.scr.dump_text())
        s.centre_mhz = 145.0
        self.app.draw()
        tuned = self.app.scr.dump_text().splitlines()[-2]
        self.assertIn("bw 1.2 MHz", tuned)
        self.assertNotIn("bw bypass", tuned)

    def test_menu_names_the_filter_and_the_live_key_bar_shows_it(self):
        s = self.app.state
        s.connected, s.device, s.fw = True, "Fixture receiver", "fixture-v1"
        s.mode, s.bandwidth = "LIVE", 350_000

        def row(mode):
            s.mode = mode
            groups = dict(feature_groups(s))
            return next(action for action in groups["Receiver"] if action.key == "b")

        live = row("LIVE")
        self.assertEqual(live.label, "IF filter: 350 kHz")
        self.assertIn("Next is 700 kHz", live.detail)
        self.assertLessEqual(len(live.label), 26)
        audio = row("FM")
        self.assertEqual(audio.label, "IF filter: 1.2 MHz")
        self.assertIn("350 kHz stays for live spectrum", audio.detail)
        self.assertIn("next is 1.7 MHz", audio.detail)
        s.centre_mhz, s.radio_caps = 7.1, frozenset({"HF_DIRECT"})
        bypassed = row("LIVE")
        self.assertEqual(bypassed.label, "IF filter: bypass")
        self.assertIn("Stored 350 kHz returns with the tuner", bypassed.detail)
        sideband = row("USB")
        self.assertEqual(sideband.label, "IF filter: bypass")
        self.assertIn("1.2 MHz returns with the tuner; 350 kHz stays for live spectrum", sideband.detail)
        groups = dict(feature_groups(s))
        gain = next(action for action in groups["Receiver"] if action.key == "a")
        self.assertIn("Tuner gain is bypassed in HF direct sampling", gain.detail)
        s.radio_caps = frozenset()
        upconverter = row("USB")
        self.assertEqual(upconverter.label, "IF filter: 1.2 MHz")
        self.assertNotIn("bypassed", upconverter.detail)
        s.centre_mhz, s.radio_caps = 98.0, frozenset()
        s.mode = "LIVE"
        self.app.scr.resize((80, 24))
        self.app.draw()
        self.assertIn("b bw", self.app.scr.dump_text().splitlines()[-1])
        self.app.open_overlay("radio")
        self.app.draw()
        self.assertIn("IF filter: 350 kHz, a nominal tuner step", " ".join(self.app.overlay.lines))
        s.centre_mhz, s.radio_caps = 7.1, frozenset({"HF_DIRECT"})
        self.app.draw()
        self.assertIn("IF filter: bypassed; 350 kHz returns with the tuner",
                      " ".join(self.app.overlay.lines))
        s.mode = "LSB"
        s.rf_gain_index = 4
        s.gain_values = tuple(range(0, 500, 10))
        s.rf_level_dbfs = -12.5
        self.app.draw()
        text = " ".join(self.app.overlay.lines)
        self.assertIn("IF filter: bypassed; 1.2 MHz returns with the tuner", text)
        self.assertIn("tuner bypassed in HF direct sampling", text)
        self.assertIn("auto 4.0 dB returns with the tuner", text)
        self.assertIn("ADC peak -12.5 dBFS", text)
        self.assertNotIn("on the LSB stream", text)

    def test_bandwidth_key_cycles_live_steps_and_skips_audio_filters_it_would_widen(self):
        self.app.state.mode = "PANO"
        self.press("b")
        self.assertEqual(self.app.state.bandwidth, 0)
        self.app.state.mode = "LIVE"
        self.press("b", "b")
        self.assertEqual(self.app.state.bandwidth, 700_000)
        self.app.state.mode = "NFM"
        self.press("b")
        # 700 kHz is widened to 1.2 MHz, so the key advances to the next real step.
        self.assertEqual(self.app.state.bandwidth, 1_700_000)


if __name__ == "__main__":
    unittest.main()
