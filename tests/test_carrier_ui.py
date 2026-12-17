# SPDX-License-Identifier: GPL-3.0-or-later
"""Carrier hints remain uncertain, selectable and tied to current spectra."""
import time
import unittest

import numpy as np

from hog import measure, theme, widgets
from hog.app import App
from hog.helptext import reference_lines as help_lines
from hog.engine import configure_start
from hog.radios import AIOV2_PROFILE, C5_PROFILE


class CarrierUITests(unittest.TestCase):
    def app(self, profile=AIOV2_PROFILE, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = profile
        configure_start(s, profile.default_band, "LIVE")
        s.connected = True
        s.centre_mhz = 868.0 if profile.key == "aiov2" else 2440.0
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
            signals = [(868.125, 0.5, -30)] if s.profile.key == "aiov2" else [(2440.4, 0.8, -30)]
        for centre, width, level in signals:
            s.live[np.abs(frequencies - centre) <= width / 2] = level
        s.live_rows += 1
        s.live_measurement = app.engine._measure_spectrum(
            s.live, s.live_f0, s.live_f1, "snap", time.monotonic())
        app.draw()

    def test_live_flags_use_native_resolution_on_both_radios(self):
        for profile, label in ((AIOV2_PROFILE, "LoRa/ELRS?"), (C5_PROFILE, "LoRa/ELRS?")):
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
        for profile, label in ((AIOV2_PROFILE, "LoRa/ELRS?"), (C5_PROFILE, "LoRa/ELRS?")):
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
        for text in ("LoRa/ELRS?", "roughly 500 kHz width", "no protocol, hopping or drone identified"):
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
                self.acquire(app, [(868.125, 0.025, -25), (868.5, 0.025, -35)])
                app.handle_key("s")
                app.handle_key("DOWN")
                original = app.overlay
                chosen = app.panel.items[1].mhz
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
        for cmd, value in (("tune", 869.0), ("gain", 25), ("rate", 1), ("nfft", 512), ("navg", 8)):
            with self.subTest(cmd=cmd):
                app = self.app()
                self.acquire(app)
                self.assertIn("LoRa/ELRS?", app.scr.dump_text())
                app.engine.post(cmd, value)
                app.engine._drain_cmds()
                app.draw()
                self.assertEqual(app.signals, [])
                self.assertNotIn("LoRa/ELRS?", app.scr.dump_text())
                self.assertIn("new settings", app.scr.dump_text())

    def test_data_uses_packet_channels_and_keeps_unsupported_selection_open(self):
        for peak, expected in ((144.797, 144.8), (161.978, 161.975), (162.022, 162.025),
                               (433.92, "measured"), (98, None)):
            with self.subTest(peak=peak):
                app = self.app()
                app.state.centre_mhz = round(peak, 1)
                self.acquire(app, [(peak, 0.008, -25)])
                app.handle_key("s")
                app.draw()
                self.assertIn("I DATA", app.scr.dump_text())
                measured = app.panel.selected_item.mhz
                app.handle_key("I")
                app.engine._drain_cmds()
                if expected is None:
                    self.assertEqual(app.overlay_kind, "signals")
                    self.assertEqual(app.state.mode, "LIVE")
                else:
                    self.assertIsNone(app.overlay)
                    self.assertEqual(app.state.mode, "DATA")
                    self.assertEqual(app.state.centre_mhz, round(measured, 6) if expected == "measured" else expected)

    def test_tetra_uses_selected_aio_signal_and_preserves_usb_shortcut(self):
        for profile in (AIOV2_PROFILE, C5_PROFILE):
            with self.subTest(profile=profile.key):
                app = self.app(profile)
                self.acquire(app)
                app.handle_key("8")
                if profile.key == "aiov2":
                    self.assertEqual(list(app.engine.cmds.queue), [("mode", ("USB",))])
                    while not app.engine.cmds.empty():
                        app.engine.cmds.get_nowait()
                else:
                    self.assertTrue(app.engine.cmds.empty())
                app.draw()
                self.assertEqual("TETRA" in str(help_lines(124, profile.key == "aiov2")), profile.key == "aiov2")
                app.handle_key("s")
                app.handle_key("8")
                self.assertEqual(app.overlay_kind, "signals")
                self.assertIsNotNone(app.overlay)
                self.assertTrue(app.engine.cmds.empty())
                selected = app.panel.selected_item.mhz
                app.handle_key("T")
                app.engine._drain_cmds()
                if profile.key == "aiov2":
                    self.assertIsNone(app.overlay)
                    self.assertEqual((app.state.mode, app.state.centre_mhz), ("TETRA", round(selected, 6)))
                    app.draw()
                    self.assertIn("TETRA", app.scr.dump_text())
                else:
                    self.assertEqual(app.overlay_kind, "signals")
                    self.assertEqual(app.state.mode, "LIVE")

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
                labels = {p.hint.label for p in app.signals if p.hint is not None}
                self.assertLessEqual(labels, {"Wi-Fi?"}, labels)
                self.assertNotIn("LoRa/ELRS?", app.scr.dump_text())
                self.assertNotIn("BT/BLE?", app.scr.dump_text())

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



class CarrierEvidenceUITests(unittest.TestCase):
    """Hints use the raw bins and the retained history of the same acquisition."""

    def app(self, band="fm", centre=98.0, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = AIOV2_PROFILE
        configure_start(s, band, "LIVE")
        s.connected = True
        s.centre_mhz = centre
        return app

    def acquire(self, app, signals, acquired_at=None, row=True):
        """Publish one spectrum and hand its waterfall row to the frame."""
        s = app.state
        span = s.profile.rates[s.rate] / 1e6
        half_bin = span / (2 * s.nfft)
        s.live_f0 = s.centre_mhz - span / 2 - half_bin
        s.live_f1 = s.centre_mhz + span / 2 - half_bin
        frequencies = measure.bin_mhz(s.nfft, s.live_f0, s.live_f1)
        s.live = np.full(s.nfft, -60.0)
        for centre, width, level in signals:
            s.live[np.abs(frequencies - centre) <= width / 2] = level
        s.live_rows += 1
        acquired_at = time.monotonic() if acquired_at is None else acquired_at
        s.live_measurement = app.engine._measure_spectrum(s.live, s.live_f0, s.live_f1, "snap", acquired_at)
        if row:
            s.wf_acc = s.live.copy()
            s.wf_acquired_at = acquired_at
        app._wf_last = 0.0
        app.draw()

    def hint(self, app, mhz):
        return next(p.hint for p in app.signals if abs(p.mhz - mhz) < 0.05)

    def test_evidence_panel_lists_the_measured_evidence(self):
        app = self.app(size=(80, 24))
        self.acquire(app, [(98.3, 0.15, -20)])
        # The first frame has no retained row, so the station's spread is unknown.
        self.assertIsNone(self.hint(app, 98.3))
        self.acquire(app, [(98.3, 0.15, -20)])
        hint = self.hint(app, 98.3)
        self.assertEqual(hint.label, "FM bcast?")
        app.handle_key("s")
        app.handle_key("i")
        self.assertEqual(app.overlay_kind, "signal_info")
        text = " ".join(app.overlay.lines)
        for expected in ("FM bcast?", "- In 87.5-108 MHz.", "- Width 150 kHz at -6 dB",
                         "- On the 100 kHz channel grid", "- Spread over 150 kHz", "History too short"):
            self.assertIn(expected, text)
        for index, line in enumerate(app.overlay.lines):
            app.overlay.scroll = index
            app.draw()
            self.assertIn(line.strip()[:40], app.scr.dump_text())

    def test_history_of_the_same_acquisition_decides_steady_presence(self):
        app = self.app()
        now = time.monotonic()
        for index in range(6):
            self.acquire(app, [(98.3, 0.15, -20)], acquired_at=now - 6.0 + 0.3 * index)
        hint = self.hint(app, 98.3)
        self.assertEqual(hint.label, "FM bcast?")
        self.assertTrue(any(line.startswith("Present in 100%") and "steady" in line
                            for line in hint.evidence), hint.evidence)
        # The station keeps dropping out of the retained rows: not broadcast.
        for index in range(12):
            self.acquire(app, [(98.3, 0.15, -20)] if index % 4 == 0 else [],
                         acquired_at=now - 4.0 + 0.3 * index)
        self.acquire(app, [(98.3, 0.15, -20)], acquired_at=now - 0.1)
        self.assertIsNone(self.hint(app, 98.3))
        # Rows older than the window no longer count.
        self.assertTrue(all(now - t <= measure.ACTIVITY_WINDOW_S
                            for t in app.wf.recent(now, measure.ACTIVITY_WINDOW_S)[1]))

    def test_retuning_restarts_the_presence_history(self):
        app = self.app()
        now = time.monotonic()
        for index in range(6):
            self.acquire(app, [(98.3, 0.15, -20)], acquired_at=now - 1.5 + 0.3 * index)
        self.assertTrue(any("steady" in line for line in self.hint(app, 98.3).evidence))
        app.engine.post("tune", 99.0)
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual(app.signals, [])
        self.acquire(app, [(99.3, 0.15, -20)], acquired_at=now - 0.3)
        self.assertIsNone(self.hint(app, 99.3), "no row of the new acquisition yet")
        self.acquire(app, [(99.3, 0.15, -20)], acquired_at=now - 0.1)
        hint = self.hint(app, 99.3)
        self.assertEqual(hint.label, "FM bcast?")
        self.assertIn("History too short to judge whether it stays on.", hint.evidence)
        self.assertEqual(app.wf.count, 2)

    def test_clearing_history_forgets_presence(self):
        app = self.app()
        now = time.monotonic()
        for index in range(6):
            self.acquire(app, [(98.3, 0.15, -20)], acquired_at=now - 1.5 + 0.3 * index)
        self.assertTrue(any("steady" in line for line in self.hint(app, 98.3).evidence))
        app.handle_key("x")
        self.acquire(app, [(98.3, 0.15, -20)], acquired_at=now - 0.3)
        self.assertIsNone(self.hint(app, 98.3))
        self.acquire(app, [(98.3, 0.15, -20)], acquired_at=now - 0.1)
        self.assertIn("History too short to judge whether it stays on.", self.hint(app, 98.3).evidence)

    def test_rippled_block_is_one_labelled_signal_on_the_rtl(self):
        app = self.app(band="fm", centre=211.6)
        s = app.state
        span = s.profile.rates[s.rate] / 1e6
        half_bin = span / (2 * s.nfft)
        s.live_f0 = s.centre_mhz - span / 2 - half_bin
        s.live_f1 = s.centre_mhz + span / 2 - half_bin
        frequencies = measure.bin_mhz(s.nfft, s.live_f0, s.live_f1)
        rng = np.random.default_rng(3)
        s.live = np.full(s.nfft, -60.0) + rng.normal(0, 0.8, s.nfft)
        block = np.abs(frequencies - 211.648) <= 0.768
        s.live[block] = -25 + rng.normal(0, 1.5, block.sum())
        s.live[np.abs(frequencies - 211.5) <= 0.004] = -36
        s.live_rows += 1
        s.live_measurement = app.engine._measure_spectrum(s.live, s.live_f0, s.live_f1, "snap", time.monotonic())
        app.draw()
        self.assertEqual(len(app.signals), 1)
        self.assertEqual(app.signals[0].hint.label, "DAB?")
        self.assertIn("DAB?", app.scr.dump_text())

    def test_narrow_carriers_keep_their_own_labels_beside_a_block(self):
        app = self.app(band="air", centre=121.0)
        self.acquire(app, [(121.5, 0.004, -20), (120.5, 0.004, -30)])
        self.assertEqual(self.hint(app, 121.5).label, "Airband?")
        self.assertEqual(self.hint(app, 120.5).label, "Airband?")
        app.handle_key("s")
        app.draw()
        self.assertEqual(sum("Airband?" in line for line in app.overlay.lines), 2)
        self.assertIn("Airband?", app.scr.dump_text())


if __name__ == "__main__":
    unittest.main()
