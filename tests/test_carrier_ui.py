# SPDX-License-Identifier: GPL-3.0-or-later
"""Carrier hints remain uncertain, selectable and tied to current spectra."""
import time
import unittest

import numpy as np

from hog import measure, theme, widgets
from hog.app import App, help_lines
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE, C5_PROFILE
from hog.tetra import Snapshot


class CarrierUITests(unittest.TestCase):
    def app(self, profile=AIOV2_PROFILE, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = profile
        configure_start(s, profile.default_band, "LIVE")
        s.connected = True
        s.centre_mhz = 395.0 if profile.key == "aiov2" else 2440.0
        return app

    def acquire(self, app, signals=None):
        """Publish a native-bin spectrum with the engine's source metadata."""
        s = app.state
        span = s.profile.rates[s.rate] / 1e6
        half_bin = span / (2 * s.nfft) if s.profile.key == "aiov2" else 0
        s.live_f0 = s.centre_mhz - span / 2 - half_bin
        s.live_f1 = s.centre_mhz + span / 2 - half_bin
        frequencies = measure.bin_mhz(s.nfft, s.live_f0, s.live_f1)
        s.live = np.full(s.nfft, -60.0)
        if signals is None:
            signals = [(395.125, 0.025, -30)] if s.profile.key == "aiov2" else [(2440.4, 0.8, -30)]
        for centre, width, level in signals:
            s.live[np.abs(frequencies - centre) <= width / 2] = level
        s.live_rows += 1
        s.live_measurement = app.engine._measure_spectrum(
            s.live, s.live_f0, s.live_f1, "snap", time.monotonic())
        app.draw()

    def test_live_flags_use_native_resolution_on_both_radios(self):
        for profile, label in ((AIOV2_PROFILE, "TETRA?"), (C5_PROFILE, "LoRa/ELRS?")):
            with self.subTest(profile=profile.key):
                app = self.app(profile)
                self.acquire(app)
                self.assertEqual(len(app.signals), 1)
                self.assertEqual(app.signals[0].hint.label, label)
                self.assertIn(label, app.scr.dump_text())
                # Changing terminal resolution does not change RF evidence.
                app.scr.resize((80, 24))
                app.draw()
                self.assertEqual(app.signals[0].hint.label, label)
                self.assertIn(label, app.scr.dump_text())

    def test_label_toggle_preserves_classification_for_the_signal_list(self):
        app = self.app(C5_PROFILE)
        self.acquire(app)
        app.handle_key("w")
        app.draw()
        self.assertNotIn("LoRa/ELRS?", app.scr.dump_text())
        self.assertEqual(app.signals[0].hint.label, "LoRa/ELRS?")
        app.handle_key("s")
        app.draw()
        self.assertIn("LoRa/ELRS?", app.scr.dump_text())
        app.handle_key("ESC")
        app.handle_key("w")
        app.draw()
        self.assertIn("LoRa/ELRS?", app.scr.dump_text())

    def test_minimum_size_signal_list_keeps_type_and_question_mark(self):
        for profile, label in ((AIOV2_PROFILE, "TETRA?"), (C5_PROFILE, "LoRa/ELRS?")):
            with self.subTest(profile=profile.key):
                app = self.app(profile, size=(40, 12))
                self.acquire(app)
                app.handle_key("s")
                app.draw()
                text = app.scr.dump_text()
                self.assertIn(label, text)
                self.assertIn("i info", text)

    def test_signal_info_shows_evidence_and_help_explains_limits_without_clipping(self):
        app = self.app(size=(40, 12))
        self.acquire(app)
        app.handle_key("s")
        app.handle_key("i")
        self.assertEqual(app.overlay_kind, "signal_info")
        full_text = " ".join(app.overlay.lines)
        for text in ("TETRA?", "roughly 25 kHz width", "unconfirmed"):
            self.assertIn(text, full_text)
        for index, line in enumerate(app.overlay.lines):
            app.overlay.scroll = index
            app.draw()
            self.assertIn(line, app.scr.dump_text())
        help_text = " ".join(line if isinstance(line, str) else line[0]
                             for line in help_lines(40, True))
        for text in ("relative dB", "not calibrated dBm", "not decoded identities"):
            self.assertIn(text, help_text)

    def test_signal_info_returns_to_same_list_and_selection_after_resize(self):
        for key in ("ESC", "q", "ENTER"):
            with self.subTest(key=key):
                app = self.app()
                self.acquire(app, [(395.125, 0.025, -25), (395.5, 0.025, -35)])
                app.handle_key("s")
                app.handle_key("DOWN")
                original = app.overlay
                chosen = app._menu_signals[1].mhz
                app.handle_key("i")
                self.acquire(app, [])
                app.scr.resize((40, 12))
                app.draw()
                app.handle_key(key)
                app.draw()
                self.assertIs(app.overlay, original)
                self.assertEqual(app.overlay_kind, "signals")
                self.assertEqual(app.overlay.selected, 2)
                self.assertIn("%9.3f" % chosen, app.scr.dump_text())
                self.assertTrue(app.engine.cmds.empty())
                app.handle_key("ENTER")
                self.assertEqual(app.engine.cmds.get_nowait(), ("tune", (round(chosen, 6),)))

    def test_survey_refresh_preserves_hint_on_the_same_acquisition(self):
        app = self.app(C5_PROFILE)
        self.acquire(app)
        hint = app.signals[0].hint
        app.state.aps = [("aa:bb:cc:dd:ee:ff", 2437, -40, 20, "Nearby AP")]
        app.draw()
        self.assertEqual(app.signals[0].near, "Nearby AP")
        self.assertEqual(app.signals[0].hint, hint)
        self.assertIn("LoRa/ELRS?", app.scr.dump_text())

    def test_retune_and_receiver_changes_hide_old_hints_until_acquisition(self):
        for cmd, value in (("tune", 396.0), ("gain", 25), ("rate", 1), ("nfft", 512), ("navg", 8)):
            with self.subTest(cmd=cmd):
                app = self.app()
                self.acquire(app)
                self.assertIn("TETRA?", app.scr.dump_text())
                app.engine.post(cmd, value)
                app.engine._drain_cmds()
                app.draw()
                self.assertEqual(app.signals, [])
                self.assertNotIn("TETRA?", app.scr.dump_text())
                self.assertIn("new settings", app.scr.dump_text())

    def test_stale_decoder_state_cannot_identify_a_live_carrier(self):
        app = self.app()
        app.state.tetra_snapshot = Snapshot(sync=True, frames=99, slot=1,
                                           encrypted=False, received_at=time.monotonic())
        self.acquire(app, [(395.125, 0.2, -30)])
        self.assertEqual(len(app.signals), 1)
        self.assertIsNone(app.signals[0].hint)
        self.assertNotIn("TETRA?", app.scr.dump_text())
        self.acquire(app)
        self.assertEqual(app.signals[0].hint.label, "TETRA?")
        app.handle_key("s")
        app.handle_key("i")
        self.assertIn("unconfirmed", " ".join(app.overlay.lines))

    def test_tetra_check_tunes_the_selected_signal_before_changing_mode(self):
        app = self.app()
        self.acquire(app, [(395.125, 0.025, -25), (395.5, 0.025, -35)])
        self.assertEqual(len(app.signals), 2)
        app.handle_key("s")
        app.handle_key("DOWN")
        chosen = app._menu_signals[1].mhz
        app.handle_key("8")
        self.assertIsNone(app.overlay)
        self.assertEqual(app.engine.cmds.get_nowait(), ("tune", (round(chosen, 6),)))
        self.assertEqual(app.engine.cmds.get_nowait(), ("mode", ("TETRA",)))
        self.assertTrue(app.engine.cmds.empty())

    def test_tetra_check_is_not_sent_to_c5(self):
        app = self.app(C5_PROFILE)
        self.acquire(app)
        app.handle_key("s")
        app.handle_key("8")
        self.assertEqual(app.overlay_kind, "signals")
        self.assertIsNotNone(app.overlay)
        self.assertTrue(app.engine.cmds.empty())

    def test_peak_hold_does_not_keep_a_vanished_signal_label(self):
        app = self.app(C5_PROFILE)
        self.acquire(app)
        app.state.live_peak = app.state.live.copy()
        self.acquire(app, [])
        self.assertTrue(app.state.peak_hold)
        self.assertGreater(float(app.state.live_peak.max()), float(app.state.live.max()))
        self.assertEqual(app.signals, [])
        self.assertNotIn("LoRa/ELRS?", app.scr.dump_text())

    def test_wifi_ripple_is_not_split_into_elrs_candidates(self):
        for period in (1.1, 1.2):
            with self.subTest(period=period):
                app = self.app(C5_PROFILE)
                self.acquire(app, [])
                s = app.state
                frequencies = measure.bin_mhz(s.nfft, s.live_f0, s.live_f1)
                on = (frequencies >= 2427) & (frequencies <= 2447)
                s.live[on] = -25 + 6 * np.cos(2 * np.pi * (frequencies[on] - 2437) / period)
                s.live_rows += 1
                s.live_measurement = app.engine._measure_spectrum(
                    s.live, s.live_f0, s.live_f1, "snap", time.monotonic())
                app.draw()
                self.assertTrue(app.signals)
                self.assertTrue(all(p.hint is None for p in app.signals))
                self.assertNotIn("LoRa/ELRS?", app.scr.dump_text())

    def test_carrier_flag_has_priority_over_colliding_channel_marker(self):
        app = self.app(C5_PROFILE)
        app.scr.clear()
        widgets.draw_spectrum(
            app.scr, 0, 0, 80, 8, np.full(74, -40.0), -70, -10, 2400, 2480,
            markers=[("ch6", 2437, theme.BLUE)],
            priority_markers=[("LoRa/ELRS?", 2437, theme.ORANGE)])
        text = app.scr.dump_text()
        self.assertIn("LoRa/ELRS?", text)
        self.assertNotIn("ch6", text)

    def test_marker_stems_do_not_erase_other_carrier_labels(self):
        app = self.app(C5_PROFILE)
        app.scr.clear()
        widgets.draw_spectrum(
            app.scr, 0, 0, 60, 12, np.full(54, -60.0), -70, -10, 0, 53,
            markers=[("ch1", 15, theme.BLUE)],
            priority_markers=[("LoRa/ELRS?", 25, theme.ORANGE),
                              ("LoRa/ELRS?", 20, theme.ORANGE)])
        self.assertEqual(app.scr.dump_text().count("LoRa/ELRS?"), 2)


if __name__ == "__main__":
    unittest.main()
