# SPDX-License-Identifier: GPL-3.0-or-later
"""Regressions from the 2026-11-17 UI audit: text that was cut, misaligned or misleading.

Every frame is rendered offline from fixed state. No receiver, worker or
terminal is involved.
"""
import re
import time
import unittest

import numpy as np

from hog import ac1200, rds, theme, widgets
from hog.aircraft import Snapshot
from hog.app import App
from hog.engine import configure_start
from hog.measure import SpectrumMeasurement
from hog.mediatek import MEDIATEK_PROFILE
from hog.radios import AC1200_MONITOR_PROFILE, AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE
from hog.screen import Screen
from hog.workspace_views import fit_clauses, fit_text, fit_variants, label_rows
import tests.test_ac1200_workspace_ui as workspace
from tools import ui_audit

LONG = ("02:aa:bb:cc:00:03", 2412, -44.0, 40, "Extremely Long Guest Network Name 5G!")


def handshake(index, bssid=workspace.AP1[0]):
    now = time.time()
    return {"bssid": bssid, "station": "0c:11:22:33:44:%02x" % index, "state": ("4-way", "M1-M3", "partial")[index % 3],
            "last": now - index, "first": now - 60, "messages": ("M1", "M2"), "replay": index, "signal": -50.0,
            "mhz": 5500, "count": 4, "heard_station": True}


class AuditCase(unittest.TestCase):
    def app(self, profile=AC1200_MONITOR_PROFILE, mode="WIFI", size=(80, 24), many=True):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = profile
        configure_start(s, profile.default_band, mode)
        s.connected, s.device = True, "AC1200 on wlan1 (mt7921u)"
        if profile.key in ("ac1200", "mediatek"):
            s.aps = [workspace.AP1, workspace.AP2, LONG] + (
                [("02:aa:bb:cc:01:%02x" % i, 5180, -60.0 - i, 80, "net-%02d" % i) for i in range(30)] if many else [])
            s.survey_time = time.time()
            s.wifi_details = ac1200.parse_scan_details(workspace.SCAN)
            if profile.monitor_hop:
                for info in s.wifi_details.values():
                    info.update(source="monitor", clients=1)
                s.wifi_clients = {"0c:11:22:33:44:%02x" % i: workspace.station(
                    "0c:11:22:33:44:%02x" % i, signal=None if i % 4 == 3 else -50.0 - i, frames=1 if i == 0 else 12)
                    for i in range(24 if many else 3)}
                s.wifi_handshakes = {(item["bssid"], item["station"]): item
                                     for item in map(handshake, range(14 if many else 2))}
                s.wifi_monitor = {"running": True, "source": "dumpcap", "frames": 900, "rate": 42.0, "error": ""}
                s.wifi_channel_mhz = 5500
                s.survey_running = True
                s.survey_scope = "2.4, 5 and 6 GHz, hopping 97 channels; 120 ms per channel"
            s.bt_devices = {("c0:ff:ee:00:00:%02x" % i, False): {
                "addr": "c0:ff:ee:00:00:%02x" % i, "random": False, "rssi": -40.0 - i, "last": time.time(),
                "count": 1 if i == 0 else 40, "name": "Galaxy Buds2 Pro (Left Earbud)"} for i in range(26)}
            s.bt_status = {"running": True, "scan": "LE", "controller": "hci1", "reports": 9,
                           "description": "MediaTek MT7921 Bluetooth", "phys": "1M+Coded"}
        return app

    def rows(self, app):
        app.draw()
        return app.scr.dump_text().splitlines()

    def footer(self, app):
        """The last row inside the frame, above its bottom border."""
        return self.rows(app)[app.scr.h - 4].strip("║ ")

    def tabs(self, app):
        """The first row inside the frame: the tables Tab cycles, then facts about the shown one."""
        return self.rows(app)[2].strip("║ ")


class TableFooterTests(AuditCase):
    SIZES = ((40, 12), (48, 14), (60, 18), (64, 20), (80, 24), (100, 30), (128, 32))
    TAB = r"(Networks|Stations|Handshakes) \d+"
    FACT = (r"\d+ frames/s|\d+ heard, \d+ only addressed|\d+ complete \(4-way\)|"
            r"(2\.4|5|6) GHz \d+(  (5|6) GHz \d+)*")
    CONTROLS = ("Enter details", "W list", "S settings", "S scope", "t hold", "t resume", "t scans ch",
                "t scan ch", "Tab stations", "Tab handshakes", "Tab networks", "r rescan")

    def test_tab_rows_keep_whole_tabs_and_whole_facts_at_every_width(self):
        for size in self.SIZES:
            for view in ("networks", "stations", "handshakes"):
                with self.subTest(size=size, view=view):
                    app = self.app(size=size)
                    app._wifi_view = view
                    row = self.tabs(app)
                    self.assertLessEqual(len(row), size[0] - 4)
                    row = re.sub(r" +\d+/\d+$", "", row)      # a short view ends this row with the position
                    tabs, *facts = row.split(" | ")
                    # Each tab and each fact is complete; none is a prefix of one.
                    self.assertRegex(tabs, r"^%s(  %s)*$" % (self.TAB, self.TAB))
                    self.assertIn(view.capitalize(), tabs)          # the shown table is always among them
                    for fact in facts:
                        self.assertRegex(fact, "^(%s)$" % self.FACT)

    def test_no_table_names_a_control_inside_the_frame(self):
        for size in self.SIZES:
            for profile, mode, view in ((AC1200_MONITOR_PROFILE, "WIFI", "networks"),
                                        (AC1200_MONITOR_PROFILE, "WIFI", "stations"),
                                        (AC1200_MONITOR_PROFILE, "WIFI", "handshakes"),
                                        (AC1200_PROFILE, "WIFI", "networks"), (MEDIATEK_PROFILE, "WIFI", "networks"),
                                        (AC1200_PROFILE, "BLE", "networks"), (AC1200_MONITOR_PROFILE, "BLE", "networks")):
                with self.subTest(size=size, profile=profile.key, monitor=profile.monitor_hop, mode=mode, view=view):
                    app = self.app(profile, mode, size=size)
                    app._wifi_view = view
                    rows = self.rows(app)
                    inside = "\n".join(rows[1:-2])
                    for control in self.CONTROLS:
                        self.assertNotIn(control, inside)
                    # The key bar is where they are, and it leads with selection and details.
                    self.assertTrue(rows[-1].strip().startswith("Up/Dn select  Enter details"), rows[-1])
                    if mode == "BLE":
                        self.assertIn(self.footer(app).split(" | ")[-1],
                                      ("advertisers only", "advertisers only; private addresses change"))

    def test_a_wide_tab_row_keeps_every_fact_and_a_narrow_one_keeps_the_shown_table(self):
        app = self.app(size=(128, 32))
        app._wifi_view = "stations"
        self.assertEqual(self.tabs(app),
                         "Networks 33  Stations 24  Handshakes 14 | 18 heard, 6 only addressed | 42 frames/s")
        rule = self.rows(app)[5].strip("║ ")
        self.assertTrue(rule.endswith("─ 1/24 ─"), rule)             # the position is on the rule
        self.assertEqual(app.scr.cells[2][2 + len(" Networks 33 ")][1:3], (theme.SELECT_FG, theme.SELECT_BG))
        self.assertEqual(app.scr.cells[2][2][1:3], (theme.CYAN, theme.BG))
        narrow = self.app(size=(40, 12))
        narrow._wifi_view = "stations"
        # Too short for the rule and too narrow beside this heading: the position ends the first row.
        self.assertRegex(self.tabs(narrow), r"^Stations 24  Handshakes 14 +1/24$")
        narrow._wifi_view = "networks"
        self.assertTrue(self.rows(narrow)[4].strip("║ ").endswith("SSID             1/33"))

    def test_catcher_tracks_channel_and_clamped_gain_without_moving_the_spectrum_cursor(self):
        app = self.app(C5_PROFILE, "BLE", (40, 12))
        s = app.state
        s.gain_range = (1, 49, 3)
        centre = s.centre_mhz
        for channel, frequency in ((37, 2402), (38, 2426), (39, 2480)):
            s.ble_channel = channel
            lines = self.rows(app)
            self.assertIn("%d MHz" % frequency, lines[0])
            self.assertIn("channel %d (%d MHz" % (channel, frequency), lines[8])
            self.assertIn("gain 49", lines[1])
            self.assertIn("Waiting for BLE packets", lines[5])
        self.assertIsNone(s.gain)
        self.assertEqual(s.centre_mhz, centre)
        s.gain, s.ble_hop = 40, False
        self.assertIn("gain 40", self.rows(app)[1])
        self.assertIn("Press t to hop", self.rows(app)[5])
        s.paused = True
        self.assertIn("PAUSED", self.rows(app)[1])
        self.assertIn("Space resumes", self.rows(app)[5])
        s.connected = s.paused = False
        self.assertIn("OFFLINE", self.rows(app)[1])
        self.assertIn("Waiting for the receiver", self.rows(app)[5])

    def test_short_tables_mark_partial_names_and_restore_whole_names_on_resize(self):
        for kind, short, full in (
                ("acm/WIFI", "Extremely Long Guest…", LONG[4]),
                ("ac/BLE", "Galaxy Buds…", "Galaxy Buds2 Pro (Left Earbud)"),
                ("aiow/LIVE", "Extremely Long Guest…", LONG[4])):
            with self.subTest(kind=kind):
                app = ui_audit.make(kind, (40, 12))
                self.addCleanup(app.scr.out.close)
                if kind == "aiow/LIVE":
                    app.open_overlay("aps")
                app.handle_key("DOWN")
                if kind != "ac/BLE":
                    app.handle_key("DOWN")
                narrow = self.rows(app)
                self.assertTrue(any(">" in line and short in line for line in narrow))
                app.scr.resize((124, 27))
                wide = self.rows(app)
                self.assertTrue(any(">" in line and full in line for line in wide))

    def test_exact_width_ssid_keeps_the_final_character(self):
        app = self.app(size=(40, 12))
        app.state.aps = [(*LONG[:4], "x" * 20 + "1"), (*workspace.AP1[:4], "x" * 20 + "12")]
        rows = self.rows(app)
        self.assertIn("x" * 20 + "1", rows[5])
        self.assertIn("x" * 20 + "…", rows[6])

    def test_catcher_pages_by_level_through_resize_and_expiry_without_retuning(self):
        app = ui_audit.make("c5/BLE", (40, 12))
        self.addCleanup(app.scr.out.close)
        self.assertIn("1-3 of 25", self.rows(app)[7])
        app.handle_key("DOWN")
        lines = self.rows(app)
        self.assertIn("4-6 of 25", lines[7])
        self.assertIn("00:03", lines[4])
        self.assertIn("…", lines[4])
        app.scr.resize((80, 24))
        self.assertIn("1-15 of 25", self.rows(app)[19])
        app.scr.resize((40, 12))
        self.assertIn("4-6 of 25", self.rows(app)[7])
        for _ in range(10):
            app.handle_key("DOWN")
        self.assertIn("25-25 of 25", self.rows(app)[7])
        self.assertIn("00:18", self.rows(app)[4])
        app.handle_key("UP")
        self.assertIn("22-24 of 25", self.rows(app)[7])
        app.state.ble_devices = {0: app.state.ble_devices[0]}
        lines = self.rows(app)
        self.assertIn("00:00", lines[4])
        self.assertNotIn("page", lines[7])
        self.assertTrue(app.engine.cmds.empty())

    def test_catcher_wheel_pages_without_locking_a_channel(self):
        app = ui_audit.make("c5/BLE", (40, 12))
        self.addCleanup(app.scr.out.close)
        self.assertIn("1-3 of 25", self.rows(app)[7])
        for button, page in ((65, "4-6"), (64, "1-3")):
            app._handle_mouse(button, 13, 6, True)
            self.assertIn(page + " of 25", self.rows(app)[7])
            self.assertTrue(app.engine.cmds.empty())
        app.handle_key("LEFT")
        self.assertEqual(app.engine.cmds.get_nowait(), ("control", ("LEFT",)))

    def test_catcher_age_and_last_channel_align_even_with_long_pdu_names(self):
        app = ui_audit.make("c5/BLE", (124, 27))
        self.addCleanup(app.scr.out.close)
        for width in (54, 80, 98, 124):
            app.scr.resize((width, 27))
            lines = self.rows(app)
            header, row = lines[2], lines[5]
            self.assertEqual(row.index("Galaxy"), header.index("NAME"))
            self.assertEqual(row.index("38"), header.index("CH"))
            self.assertEqual(row[header.index("AGE") + 2], "s")
            self.assertIn("2402 MHz", lines[0])

    def test_ble_catcher_footer_drops_whole_fields(self):
        for size, expected in (((40, 12), "channel 37 (2402 MHz, hopping)"),
                               ((80, 24), "channel 37 (2402 MHz, hopping)  packets 1234567  devices 0"),
                               ((124, 27), "channel 37 (2402 MHz, hopping)  packets 1234567  devices 0  "
                                           "gain held at 60 while catching")):
            with self.subTest(size=size):
                app = App(lambda: None, headless=True, size=size)
                self.addCleanup(app.scr.out.close)
                configure_start(app.state, "2.4", "BLE")
                app.state.connected, app.state.ble_packets = True, 1234567
                self.assertEqual(self.footer(app), expected)

    def test_fit_helpers_never_return_half_a_clause(self):
        self.assertEqual(fit_variants([["1/9", "a long clause", "another one"], ["1/9", "short", "x"]], 33),
                         "1/9 | a long clause | another one")
        self.assertEqual(fit_variants([["1/9", "a long clause", "another one"], ["1/9", "short", "x"]], 20),
                         "1/9 | short | x")
        self.assertEqual(fit_variants([["1/9", "short", "extra words"]], 14), "1/9 | short")
        self.assertEqual(fit_variants([["", "only"]], 10), "only")
        self.assertEqual(fit_clauses("MANUAL RX | Receiving | telemetry 1.6 s old", 36), "MANUAL RX | Receiving")
        self.assertEqual(fit_clauses("short | text", 40), "short | text")
        # A long diagnostic keeps as much as fits instead of vanishing.
        clipped = fit_clauses("press 7 to retry | " + "verbose diagnostic " * 5, 40)
        self.assertEqual(clipped, "press 7 to retry | verbose diagnostic ve")

    def test_fit_text_keeps_a_last_word_that_fits_whole(self):
        text = "Last scan: all bands, 64 channels; 120 ms per channel requested"
        self.assertEqual(fit_text(text, 36), "Last scan: all bands, 64 channels...")
        self.assertEqual(fit_text("alpha beta gamma delta", 18), "alpha beta...")   # a cut word still goes
        self.assertEqual(fit_text("fits", 10), "fits")


class TableLayoutTests(AuditCase):
    def test_network_heading_sits_over_its_column_at_every_layout(self):
        for width in (40, 48, 56, 60, 64, 72, 80, 100, 128):
            with self.subTest(width=width):
                rows = self.rows(self.app(size=(width, 24), many=False))
                heading = next(row for row in rows if " SSID" in row and "dBm" in row)
                first = next(row for row in rows if "hangar" in row and "║>" in row)
                self.assertEqual(heading.index(" SSID") + 1, first.index("hangar"))

    def test_stations_keep_the_exchange_in_its_own_column(self):
        app = self.app(size=(128, 32), many=False)
        app._wifi_view = "stations"
        rows = self.rows(app)
        heading = next(row for row in rows if "STATION " in row and "dBm" in row)
        self.assertIn("EAPOL", heading)
        self.assertLess(heading.index("EAPOL"), heading.index("ASKED FOR"))
        caught = next(row for row in rows if "0c:11:22:33:44:00" in row)
        self.assertEqual(caught.index("4-way"), heading.index("EAPOL"))
        self.assertEqual(caught[heading.index("ASKED FOR"):heading.index("ASKED FOR") + 5].strip(), "")
        # The narrowest wide layout still has room for the last heading.
        app = self.app(size=(102, 30), many=False)
        app._wifi_view = "stations"
        self.assertIn("ASKED FOR", "\n".join(self.rows(app)))

    def test_single_counts_are_singular(self):
        app = self.app(size=(124, 30), many=False)
        app._wifi_view = "stations"
        text = "\n".join(self.rows(app))
        self.assertIn("1 frame, 7 sent", text)
        self.assertNotIn("1 frames", text)
        app = self.app(mode="BLE", size=(124, 30))
        app.draw()                                # the first frame selects the strongest advertiser
        app.handle_key("ENTER")
        text = "\n".join(self.rows(app))
        self.assertIn("1 report, last", text)
        self.assertNotIn("1 reports", text)

    def test_detail_values_share_one_column(self):
        self.assertEqual(label_rows([("SSID", "a"), ("Handshakes", "b"), ("", "c")]),
                         ["SSID       a", "Handshakes b", "           c"])
        self.assertEqual(label_rows([("SSID", "a"), ("", "c")]), ["SSID      a", "          c"])
        app = self.app(size=(100, 30))
        app.handle_key("ENTER")
        rows = [row for row in self.rows(app) if "NETWORK" not in row]
        ssid = next(row for row in rows if " SSID " in row)
        caught = next(row for row in rows if "Handshakes" in row)
        self.assertEqual(ssid.index("hangar"), caught.index("14 EAPOL exchanges"))

    def test_bluetooth_status_gives_up_whole_parts(self):
        full = "LISTENING - passive LE scan on hci1 (MediaTek MT7921 Bluetooth), 1M+Coded PHY"
        for width, expected in ((128, full), (80, "LISTENING - passive LE scan on hci1, 1M+Coded PHY"),
                                (40, "LISTENING - passive LE scan on hci1")):
            with self.subTest(width=width):
                self.assertEqual(self.rows(self.app(mode="BLE", size=(width, 24)))[3].strip("║ "), expected)

    def test_ble_catcher_shows_complete_names_and_no_peak_badge(self):
        app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(app.scr.out.close)
        configure_start(app.state, "2.4", "BLE")
        app.state.connected = True
        app.state.ble_devices = {1: {"addr": "c0:ff:ee:00:00:01", "rssi": -40.0, "count": 3, "last": time.time(),
                                     "name": "Galaxy Buds2 Pro (Left Earbud)"}}
        rows = self.rows(app)
        self.assertIn("Galaxy Buds2 Pro (Left Earbud)", "\n".join(rows))
        self.assertIn("BLE ADVERTISING CATCHER", rows[1])
        self.assertNotIn("peak", rows[1])
        configure_start(app.state, "2.4", "LIVE")
        self.assertIn("peak", self.rows(app)[1])


class TitleTests(AuditCase):
    def test_table_title_names_its_view_and_the_badge_only_the_receivers_state(self):
        for size in ((40, 12), (60, 18), (64, 20)):
            for view, name in (("networks", "WI-FI NETWORKS"), ("stations", "WI-FI STATIONS"),
                               ("handshakes", "WI-FI HANDSHAKES")):
                with self.subTest(size=size, view=view):
                    app = self.app(size=size)
                    app._wifi_view = view
                    title = self.rows(app)[1]
                    self.assertIn(" %s " % name, title)
                    self.assertTrue(title.endswith(" HOPPING"), title)
                    self.assertNotIn("%s  HOPPING" % name, title)
        wide_app = self.app(size=(124, 27), many=False)
        wide = self.rows(wide_app)
        # However much room there is, the counts are said once, on the table's first row.
        self.assertTrue(wide[1].endswith(" HOPPING"), wide[1])
        self.assertNotIn("networks", wide[1])
        self.assertIn("Networks 3  Stations 3  Handshakes 2", wide[2])
        wide_app.state.survey_channel = 100
        self.assertTrue(self.rows(wide_app)[1].endswith(" HOLD"))
        scan = self.app(AC1200_PROFILE, size=(124, 27), many=False)
        self.assertTrue(self.rows(scan)[1].endswith(" IDLE"))
        self.assertIn("3 networks | scanned", self.rows(scan)[2])
        scan.state.survey_running = True
        self.assertTrue(self.rows(scan)[1].endswith(" SCANNING"))
        scan.state.survey_running, scan.state.connected = False, False
        self.assertTrue(self.rows(scan)[1].endswith(" OFFLINE"))

    def test_a_border_cell_separates_title_and_badge(self):
        for width in range(24, 70):
            for title, badge in (("ADS-B 1090 MHz", "auto 20.4 dB"), ("WI-FI", "HOPPING  36 networks")):
                with self.subTest(width=width, title=title):
                    scr = Screen(out=open("/dev/null", "w"))
                    self.addCleanup(scr.out.close)
                    scr.resize((width, 5))
                    scr.box(0, 0, width, 3, title=title, title_right=badge)
                    top = "".join(cell[0] for cell in scr.cells[0])
                    if badge in top and title[:3] in top:
                        before = top[:top.index(badge) - 1]
                        self.assertEqual(before[-1], theme.DOUBLE["h"], top)

    def test_listening_title_does_not_run_into_its_badge(self):
        app = App(lambda: None, headless=True, size=(60, 18))
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", "ADSB")
        app.state.connected, app.state.gain_values, app.state.rf_gain_index = True, tuple(range(0, 500, 17)), 12
        app.gps_endpoint = None
        title = self.rows(app)[1]
        self.assertRegex(title, r"ADS-B 1090 MHz  +auto 20\.4 dB$")


class StatusRowTests(AuditCase):
    def voice(self, size, mode="NFM"):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = AIOV2_PROFILE
        configure_start(s, "2m", mode)
        s.connected = True
        span = s.profile.rates[0] / 1e6
        half_bin = span / (2 * s.nfft)
        centre = round(s.centre_mhz - 0.25, 6)
        s.live_f0, s.live_f1 = centre - span / 2 - half_bin, centre + span / 2 - half_bin
        s.live = np.full(s.nfft, -60.0)
        s.live_rows = 1
        s.live_measurement = SpectrumMeasurement(
            (s.live_f0, s.live_f1, mode.lower(), s.gain, s.bandwidth, s.nfft, s.navg), time.monotonic(), -60.0, ())
        return app

    def open_squelch(self, app):
        s = app.state
        s.fm_status, s.fm_snr_db, s.voice_squelch_open = "Listening", 18.4, True
        s.rf_afc_hz, s.voice_tone_hz = -420.0, 88.5

    def closed_squelch(self, app):
        s = app.state
        s.fm_status, s.fm_snr_db, s.voice_squelch_open = "Squelch closed", None, False
        s.rf_afc_hz, s.voice_tone_hz = None, None

    def test_voice_status_keeps_whole_fields(self):
        for size in ((60, 18), (80, 24), (100, 30), (124, 27)):
            with self.subTest(size=size):
                app = self.voice(size)
                self.open_squelch(app)
                status = []
                for row in self.rows(app)[2:]:
                    if "│" in row or "┤" in row:      # the plot's level axis
                        break
                    status.append(row.strip("║ "))
                self.assertEqual(" | ".join(line for line in status if line),
                                 "SQL 8 dB OPEN | Listening | estimated SNR 18.4 dB | AFC -0.42 kHz | NR on | "
                                 "CTCSS 88.5 Hz")
                self.assertEqual(len(status), 1 if size[0] >= 124 else 2)

    def test_plot_does_not_move_when_the_wording_changes(self):
        for size in ((60, 18), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.voice(size)
                self.open_squelch(app)
                app.draw()
                opened = app._plot[:4]
                self.closed_squelch(app)
                app.draw()
                self.assertEqual(app._plot[:4], opened)

    def test_compact_audio_wraps_between_fields(self):
        app = self.voice((40, 12))
        self.open_squelch(app)
        rows = [row.strip("║ ") for row in self.rows(app)[2:6]]
        self.assertEqual(rows, ["SQL 8 dB OPEN | Listening", "estimated SNR 18.4 dB",
                                "AFC -0.42 kHz | NR on", "CTCSS 88.5 Hz"])

    def test_compact_audio_shows_tuning_and_pause_once_across_footer_breakpoints(self):
        for mode, step in (("FM", "100kHz"), ("AM", "6.25kHz"), ("NFM", "6.25kHz"),
                           ("USB", "1kHz"), ("LSB", "1kHz"), ("CW", "1kHz")):
            app = ui_audit.make("aio/" + mode, (40, 12))
            self.addCleanup(app.scr.out.close)
            for width in (40, 54, 64, 80):
                app.scr.resize((width, 12))
                for paused in (False, True):
                    with self.subTest(mode=mode, width=width, paused=paused):
                        app.state.paused = app.state.audio_record = app.state.fm_muted = paused
                        rows = self.rows(app)
                        hints = rows[-4] + rows[-1]
                        for hint in ("Space resume" if paused else "Space pause", "←→ " + step, "f MHz"):
                            self.assertEqual(hints.count(hint), 1, hints)
                        self.assertEqual((rows[-4][0], rows[-4][-1]), ("║", "║"))
                        if width == 40:
                            self.assertIn("f MHz", rows[-4])
                        if width == 80:
                            self.assertFalse(rows[-4].strip("║ "))

    def test_compact_hints_yield_to_the_editor_panel_and_restored_plot(self):
        app = self.voice((40, 12))
        self.open_squelch(app)
        self.assertIn("Space pause", self.footer(app))
        app.handle_key("f")
        self.assertIn("Enter tune", self.rows(app)[-1])
        self.assertNotIn("Space pause", self.footer(app))
        app.handle_key("ESC")
        app.open_overlay("log")
        self.assertNotIn("Space pause", "\n".join(self.rows(app)))
        app.handle_key("ESC")
        self.assertIn("Space pause", self.footer(app))
        app.scr.resize((40, 24))
        self.assertNotIn("Space pause", self.footer(app))
        self.assertIsNotNone(app._plot)

    def test_pack_clauses(self):
        self.assertEqual(widgets.pack_clauses("a | bb | ccc", 6), ["a | bb", "ccc"])
        self.assertEqual(widgets.pack_clauses("one clause that is far too long", 12),
                         ["one clause", "that is far", "too long"])
        self.assertEqual(widgets.pack_clauses("", 10), [""])

    def test_title_preserves_panorama_and_gain_ahead_of_signal_count(self):
        app = ui_audit.make("aio/PANO", (40, 12))
        self.addCleanup(app.scr.out.close)
        self.assertRegex(self.rows(app)[1], r"PANORAMA  +auto 20\.4 dB  peak$")
        app.scr.resize((80, 24))
        self.assertIn("auto 20.4 dB  peak  2 sig", self.rows(app)[1])

    def test_chirp_summary_yields_to_the_mode_and_state(self):
        app = ui_audit.make("mt/PANO", (40, 12))
        self.addCleanup(app.scr.out.close)
        app.state.lora = dict(chirps=12, channels=10, sf=7, hopping=True, last=time.time())
        for width in (40, 60, 80, 124):
            app.scr.resize((width, 12))
            title = self.rows(app)[1]
            self.assertIn("PANORAMA", title)
            self.assertIn("SNAPSHOT", title)
            self.assertEqual("LoRa" in title, width == 124)
            self.assertNotIn("..", title)

    def test_long_recording_keeps_its_timer_and_mode_while_paused(self):
        app = self.voice((40, 12))
        s = app.state
        s.fm_volume, s.audio_record, s.audio_record_seconds = 1.0, True, 36601
        for paused, state in ((False, "volume 100%"), (True, "PAUSED")):
            s.paused = paused
            title = self.rows(app)[1]
            self.assertIn("NFM", title)
            self.assertIn(state + "  REC 10:10:01", title)
            self.assertNotIn("..", title)

    def test_status_bar_drops_the_firmware_field_whole(self):
        app = App(lambda: None, headless=True, size=(40, 12))
        self.addCleanup(app.scr.out.close)
        app.state.connected, app.state.device, app.state.fw = True, "ESP32-C5 on /dev/ttyACM0", "hog 0.2.0 xiao-esp32c5"
        app.state.sweeps_per_s = 3.2
        self.assertEqual(self.rows(app)[-2].strip(), "ESP32-C5 on /dev/ttyACM0  3.2 sweeps/s")
        app.scr.resize((124, 27))
        self.assertIn("ESP32-C5 on /dev/ttyACM0 │ hog 0.2.0 xiao-esp32c5", self.rows(app)[-2])

    def test_offline_trace_keeps_peak_and_error_but_drops_stale_rates_until_reconnect(self):
        for kind in ("c5/PANO", "c5/LIVE", "c5/WIFI", "aio/LIVE", "mt/LIVE"):
            for size in ((40, 12), (80, 24), (124, 27)):
                with self.subTest(kind=kind, size=size):
                    app = ui_audit.make(kind, size)
                    self.addCleanup(app.scr.out.close)
                    before = self.rows(app)
                    app.state.connected, app.state.error = False, "USB disconnected"
                    rows = self.rows(app)
                    self.assertIn("OFFLINE  last trace", rows[1])
                    self.assertEqual(app.scr.cells[1][rows[1].index("OFFLINE")][2], theme.SELECT_BG)
                    self.assertEqual(rows[-3], before[-3])
                    self.assertIn("PEAK", rows[-3])
                    self.assertIn("USB disconnected", rows[-2])
                    for unit in ("fps", "sweeps/s", "kB/s", "°C"):
                        self.assertNotIn(unit, rows[-2])
                    app.state.connected, app.state.error = True, ""
                    after = self.rows(app)
                    self.assertNotIn("OFFLINE", after[1])
                    self.assertEqual(after[-2], before[-2])

    def test_disconnect_suppresses_receiver_readouts_across_modes(self):
        for kind in ("aio/FM", "aio/NFM", "aio/TETRA", "aio/ADSB", "c5/BLE",
                     "ac/WIFI", "acm/WIFI", "acm/WIFI/stations", "mt/WIFI"):
            for size in ((40, 12), (80, 24), (124, 27)):
                with self.subTest(kind=kind, size=size):
                    app = ui_audit.make(kind, size)
                    self.addCleanup(app.scr.out.close)
                    if kind == "aio/FM":
                        app.state.fm_rds = rds.StationInfo(ps="TEST FM", rt="Tune in")
                    before = self.rows(app)
                    ui_audit.apply_step(app, "offline")
                    rows = self.rows(app)
                    self.assertIn("OFFLINE", rows[1])
                    self.assertIn("USB disconnected", rows[-2])
                    for stale in ("kB/s", "°C", "fps", "volume ", "HOPPING", "hopping",
                                  "gain held", "frames/s", "fr/s", "LISTENING", "TEST FM", "Tune in"):
                        self.assertNotIn(stale, "\n".join(rows))
                    if kind in ("aio/FM", "aio/NFM"):
                        self.assertEqual("last trace" in rows[1], "PEAK" in before[-3])
                        self.assertEqual(rows[-3], before[-3])
                    app.state.connected, app.state.error = True, ""
                    restored = self.rows(app)
                    self.assertEqual(restored[1], before[1])
                    self.assertEqual(restored[-2], before[-2])

    def test_companion_and_idle_receivers_yield_to_the_disconnect_reason(self):
        for kind in ("aiow/LIVE", "c5w/LIVE"):
            app = ui_audit.make(kind, (40, 12))
            self.addCleanup(app.scr.out.close)
            ui_audit.apply_step(app, "offline")
            for routes in ((), (C5_PROFILE, AIOV2_PROFILE, AC1200_PROFILE)):
                with self.subTest(kind=kind, routes=len(routes)):
                    app.state.receiver_profiles = routes
                    app.state.receiver_status = "active: " + app.state.profile.key
                    app.scr.resize((40, 12))
                    bar = self.rows(app)[-2]
                    self.assertIn("USB disconnected", bar)
                    self.assertNotIn("active", bar)
                    app.scr.resize((124, 27))
                    bar = self.rows(app)[-2]
                    self.assertIn("USB disconnected", bar)
                    self.assertIn("Wi-Fi 36 APs", bar)

    def test_wifi_failure_does_not_take_a_separate_bluetooth_controller_offline(self):
        app = ui_audit.make("acm/BLE", (80, 24))
        self.addCleanup(app.scr.out.close)
        ui_audit.apply_step(app, "offline")
        rows = self.rows(app)
        self.assertNotIn("OFFLINE", rows[1])
        self.assertIn("LISTENING", rows[3])
        self.assertIn("USB disconnected", rows[-2])

    def test_offline_trace_retains_the_pause_indicator(self):
        app = ui_audit.make("c5/LIVE", (40, 12))
        self.addCleanup(app.scr.out.close)
        app.state.connected, app.state.paused = False, True
        self.assertIn("OFFLINE  PAUSED", self.rows(app)[1])

        app = ui_audit.make("c5/LIVE", (40, 12))
        self.addCleanup(app.scr.out.close)
        ui_audit.apply_step(app, "trigger:hit")
        ui_audit.apply_step(app, "offline")
        self.assertIn("OFFLINE  TRIGGERED -30 dB", self.rows(app)[1])
        app.handle_key("UP")
        self.assertIn("OFFLINE  PRE-HIT 31/32", self.rows(app)[1])

    def test_short_status_keeps_source_and_measurement_without_hiding_errors_or_handoffs(self):
        app = ui_audit.make("c5/LIVE", (40, 12))
        self.addCleanup(app.scr.out.close)
        s = app.state
        self.assertRegex(self.rows(app)[-2], r"Fixture receiver +25 fps$")
        s.device, s.fw = "DEMO on demo", "hog demo xiao-esp32c5"
        self.assertRegex(self.rows(app)[-2], r"DEMO on demo +25 fps$")
        s.connected, s.error = False, "Device unavailable, reconnecting now"
        self.assertEqual(self.rows(app)[-2].strip(), s.error)
        s.receiver_profiles = (C5_PROFILE, AIOV2_PROFILE)
        s.receiver_status = "switching to aiov2"
        self.assertIn(s.receiver_status, self.rows(app)[-2])


class AircraftRowTests(AuditCase):
    def aircraft(self, size, emergencies=1):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = AIOV2_PROFILE
        configure_start(s, "fm", "ADSB")
        s.connected, s.aircraft_status = True, "Receiving 1090 MHz - readsb"
        now = time.monotonic()
        rows = [{"hex": "ABC10%d" % i, "flight": "SAMPLE%d" % i, "seen": 0.5, "alt_baro": 3000, "messages": 9,
                 "squawk": "7700" if i < emergencies else "1200"} for i in range(6)]
        s.aircraft_snapshot = Snapshot(tuple(rows), 12345, now, now, time.time(), now - 60)
        app.gps_endpoint = None
        return app

    def test_alert_names_whole_addresses_or_none(self):
        for width in range(40, 130, 4):
            for emergencies in (1, 3):
                with self.subTest(width=width, emergencies=emergencies):
                    app = self.aircraft((width, 24), emergencies)
                    app.draw()
                    app.toast = ""     # the alert notice would cover the row being checked
                    summary = self.rows(app)[2]
                    self.assertIn("EMERGENCY", summary)
                    named = summary.split("EMERGENCY", 1)[1].strip("║ ").split()
                    # The message figures give way before the alert loses its aircraft.
                    self.assertTrue(named, summary)
                    self.assertTrue(all(address in ("ABC100", "ABC101", "ABC102") for address in named), summary)
                    self.assertLessEqual(len(named), emergencies)
                    if width >= 100:
                        self.assertEqual(len(named), emergencies)
                        self.assertIn("12345 messages", summary)

    def test_map_status_drops_whole_clauses(self):
        app = self.aircraft((40, 12))
        app.state.aircraft_receiver = (50.06, 19.94)
        app.draw()
        app.toast = ""
        self.assertEqual(self.rows(app)[3].strip("║ "), "MANUAL RX | Receiving")

    def test_frequency_entry_leaves_only_complete_status_fields(self):
        for kind, width, kept in (("aio/TETRA", 40, "Synced"),
                                  ("aio/NFM", 80, "SQL 8 dB OPEN | Squelch open - playing")):
            with self.subTest(kind=kind):
                app = ui_audit.make(kind, (width, 12))
                self.addCleanup(app.scr.out.close)
                for key in "f123.4":
                    app.handle_key(key)
                row = self.rows(app)[2]
                self.assertIn("tune 123.4_ MHz", row)
                self.assertEqual(row.partition("tune")[0].strip("║ "), kept)

    def test_notice_hides_the_cut_channel_flag_but_keeps_its_neighbour(self):
        app = ui_audit.make("c5/PANO", (40, 12))
        self.addCleanup(app.scr.out.close)
        row = self.rows(app)[2]
        self.assertIn("ble37", row)
        self.assertIn("survey: 36 networks", row)
        self.assertNotIn(" c survey", row)

    def test_notice_takes_the_clause_it_cuts_with_it(self):
        app = self.aircraft((48, 14))
        app.draw()
        app.say("EMERGENCY ABC100: squawk 7700 (emergency)", log=False)
        row = self.rows(app)[2]
        self.assertIn("EMERGENCY ABC100: squawk 7700 (emergency)", row)
        self.assertEqual(row[1:row.index("EMERGENCY")].strip(), "")      # not "3 EMERGENCY"
        app = self.aircraft((80, 24))
        app.draw()
        app.say("EMERGENCY ABC100: squawk 7700 (emergency)", log=False)
        row = self.rows(app)[2]
        # The clause the notice cuts ("-- msg/s") goes with its separator; whole ones stay.
        self.assertEqual(row[:row.index("EMERGENCY")].rstrip(), "║ 6 aircraft | 12345 messages")
        # A notice that starts between words leaves the text before it alone.
        app = self.aircraft((124, 27))
        app.draw()
        app.say("labels off", log=False)
        self.assertIn("6 aircraft | 12345 messages", self.rows(app)[2])


class DialogTests(AuditCase):
    def test_capture_hints_fit_between_the_corners_at_each_compact_width(self):
        app = ui_audit.make("mt/LIVE", (40, 12))
        self.addCleanup(app.scr.out.close)
        app.open_overlay("capture")
        for width in range(40, 82):
            app.scr.resize((width, 16))
            rows = self.rows(app)
            x, y, w, h = app.overlay._frame
            footer = rows[y + h - 1][x:x + w]
            self.assertIn("Enter capture", footer)
            self.assertIn("Esc cancel", footer)
            self.assertTrue(footer.endswith("╝"))
            self.assertIn(app.overlay.footer, footer)

    def test_help_clears_stray_plot_and_peak_text_on_both_sides(self):
        for width in (40, 61, 100, 125):
            app = ui_audit.make("aio/LIVE", (width, 12))
            self.addCleanup(app.scr.out.close)
            app.open_overlay("help")
            rows = self.rows(app)
            x, y, w, h = app.overlay._frame
            for row in rows[y:y + h]:
                self.assertFalse((row[:x] + row[x + w:]).strip(" ║"), row)

    def test_radio_diagnostics_wrap_to_their_panel(self):
        for profile, sentence in ((AC1200_PROFILE, "stations need it or --monitor."),
                                  (AC1200_MONITOR_PROFILE, "EAPOL handshakes do too, and keep the nonce"),
                                  (MEDIATEK_PROFILE, "and 5 GHz (5035-5935)")):
            for size in ((40, 12), (60, 18), (80, 24), (124, 27)):
                with self.subTest(profile=profile.key, monitor=profile.monitor_hop, size=size):
                    app = self.app(profile, "LIVE" if profile.key == "mediatek" else "WIFI", size=size)
                    app.open_overlay("radio")
                    app.draw()
                    body = app.overlay.width - 4
                    self.assertTrue(all(len(line) <= body for line in app.overlay.lines), app.overlay.lines)
                    self.assertIn(sentence, " ".join(app.overlay.lines))

    def test_video_tune_prompt_fits_the_compact_dialog(self):
        for size, expected in (((40, 12), "Tune 58_ MHz / Enter / Esc"),
                               ((80, 24), "Tune 58_ MHz / Enter OK / Esc cancel")):
            with self.subTest(size=size):
                app = App(lambda: None, demo=True, headless=True, size=size)
                self.addCleanup(app.scr.out.close)
                app.state.connected = True
                app.open_overlay("vtx")
                for key in ("f", "5", "8"):
                    app.handle_key(key)
                self.assertIn("║ %s " % expected, "\n".join(self.rows(app)))

    def test_video_panel_keeps_its_no_video_label_in_a_short_wide_terminal(self):
        # Beside the telemetry the picture is sized from the height: 5 columns at 12 rows.
        for size, beside in (((85, 12), False), ((133, 12), False), ((100, 13), True), ((124, 27), True)):
            for profile, heading in ((C5_PROFILE, "DECODER TELEMETRY"), (MEDIATEK_PROFILE, "CAPTURE EVIDENCE")):
                with self.subTest(size=size, profile=profile.key):
                    app = self.app(profile, "LIVE", size=size)
                    app.open_overlay("vtx")
                    text = "\n".join(self.rows(app))
                    self.assertIn("NO VIDEO", text)
                    self.assertEqual(heading in text, beside)

    def test_narrow_gutter_shows_no_fragment_of_the_view_underneath(self):
        app = self.app(AC1200_PROFILE, size=(80, 24))
        for key in ("DOWN", "DOWN"):
            app.handle_key(key)          # the table's own mark is on its third row
        app.state.log.extend("12:00:%02d event %d" % (index, index) for index in range(40))
        app.open_overlay("log")
        rows = self.rows(app)
        dialog = [row for row in rows if row.startswith("║") and len(row) > 2 and row[2] in "╔║╚"]
        self.assertGreater(len(dialog), 10)
        self.assertEqual({row[1] for row in dialog}, {" "})
        self.assertEqual(sum(">" in row for row in rows), 0)       # the table's mark is under the dialog
        # The frame's borders still run to the dialog.
        self.assertTrue(rows[app.scr.h - 3].startswith("╚═╚"), rows[app.scr.h - 3])

    def test_drop_shadow_stays_off_the_status_and_key_bars(self):
        for size in ((40, 12), (60, 27), (80, 24)):
            with self.subTest(size=size):
                app = self.app(AC1200_PROFILE, size=size)
                app.state.log.extend("12:00:%02d event %d" % (index, index) for index in range(40))
                app.open_overlay("log")
                app.draw()
                status = app.scr.cells[app.scr.h - 2]
                self.assertEqual({cell[2] for cell in status}, {theme.STATUS_BG})
                self.assertNotIn(theme.SHADOW, {cell[1] for cell in status})
                self.assertIn("AC1200 on wlan1 (mt7921u)", "".join(cell[0] for cell in status))
                # The view inside the frame is still shadowed beside the dialog.
                inside = [cell for row in app.scr.cells[2:app.scr.h - 3] for cell in row]
                self.assertIn(theme.SHADOW, {cell[1] for cell in inside})

    def test_wide_gutter_keeps_the_view_underneath(self):
        app = self.app(AC1200_PROFILE, size=(128, 32))
        app.open_overlay("log")
        self.assertEqual(app.panel.kind, "log")
        rows = self.rows(app)
        self.assertTrue(any(row.startswith("║>02:aa:bb:cc:00:01") for row in rows))

    def test_key_bar_names_the_scope_like_its_panel(self):
        for profile, title in ((AC1200_MONITOR_PROFILE, "WI-FI LISTEN SCOPE"), (AC1200_PROFILE, "WI-FI SCAN SCOPE")):
            with self.subTest(monitor=profile.monitor_hop):
                app = self.app(profile, size=(124, 27))
                bar = self.rows(app)[-1]
                self.assertIn("S scope", bar)
                self.assertNotIn("S settings", bar)
                app.handle_key("S")
                self.assertIn(title, "\n".join(self.rows(app)))


if __name__ == "__main__":
    unittest.main()
