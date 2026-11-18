# SPDX-License-Identifier: GPL-3.0-or-later
"""The scan adapter presents observations without exposing I/Q controls."""
import time
import unittest
from unittest.mock import Mock, patch

from hog import actions, helptext, theme
from hog.app import App
from hog.engine import configure_start
from hog.key_reference import markdown
from hog.radios import AC1200_PROFILE


class AC1200UITests(unittest.TestCase):
    def app(self, size=(80, 24)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        app.state.profile = AC1200_PROFILE
        configure_start(app.state, "2.4", "WIFI")
        app.state.connected = True
        app.state.device = "HackerGadgets AC1200 on wlan1"
        app.state.fw = "mt7921u"
        app.state.radio_caps = frozenset({"WIFI_SCAN", "SURVEYCHAN", "HOGSTAT"})
        return app

    def test_frames_show_scan_age_rssi_and_frequency_without_a_spectrum(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size)
                app.state.aps = [("aa:bb:cc:dd:ee:01", 5955, -52, 80, "Six gigahertz")]
                app.state.survey_time = time.time() - 15
                app.state.survey_scope = "6 GHz, channel 1"
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("AC1200", text)
                self.assertIn("5955", text)
                self.assertIn("-52", text)
                self.assertIn("Six gigahertz", text)
                self.assertIn("dBm", text)
                self.assertNotIn("MS/s", text)
                self.assertNotIn("AGC", text)
                self.assertNotIn("waiting for a spectrum", text)
                self.assertIsNone(app._plot)

    def test_legacy_shortcuts_cannot_queue_receiver_operations(self):
        app = self.app()
        for key in ("1", "2", "3", "6", "7", "ENTER", "TAB", "f", "g", "G", "a",
                    "b", "n", "v", "t", "c", "s", "o", "d", "V", "LEFT", "RIGHT", "SPACE", "U", "W"):
            with self.subTest(key=key):
                app.handle_key(key)
                self.assertTrue(app.engine.cmds.empty())
                self.assertIsNone(app.panel)
                self.assertIsNone(app.tune_entry)
        # The card's own Bluetooth is a view of this receiver, not a legacy one.
        app.handle_key("4")
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("BLE",))])

    def test_the_mode_key_shows_the_table_and_r_is_the_one_scan_key(self):
        app = self.app()
        # 5 names the view. Pressed in the view it orders nothing.
        app.handle_key("5")
        self.assertTrue(app.engine.cmds.empty())
        self.assertEqual(app.toast, "")
        app.handle_key("r")
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("WIFI",))])   # the engine scans on this
        self.assertIn("survey running", app.toast)
        app.engine.cmds.queue.clear()
        # From the Bluetooth list 5 comes back; the engine scans once on the way in.
        app.state.mode = "BLE"
        app._mode_request = None
        app.handle_key("5")
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("WIFI",))])
        # The header names the mode key; the key bar does not repeat it and has one scan hint.
        app.state.mode = "WIFI"
        app._mode_request = None
        app.draw()
        lines = app.scr.dump_text().splitlines()
        self.assertIn("5 Wi-Fi", lines[0])
        self.assertEqual(lines[-1].strip(),
                         "Up/Dn select  Enter details  t this ch  r rescan  S scope  i radio  l log")
        context = actions.Snapshot(AC1200_PROFILE, mode="WIFI")
        scans = [action.identity for action in actions.eligible_actions(context)
                 if action.handler in (actions._scan, actions._open_wifi)]
        self.assertEqual(scans, ["survey.run", "wifi.rescan"])
        self.assertIsNone(actions.resolve(context, "W"))    # the table is the list; it has no panel of itself
        self.assertIsNone(actions.resolve(context, "U"))

    def test_no_wifi_control_is_named_inside_the_frame(self):
        for size in ((40, 12), (60, 18), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.surveyed(size)
                app.draw()
                inside = "\n".join(app.scr.dump_text().splitlines()[1:-2])
                for hint in ("Enter details", "W list", "S settings", "S scope", "t scans ch", "t scan ch",
                             "5 scan", "r rescan"):
                    self.assertNotIn(hint, inside)

    def test_feature_menu_and_reference_contain_only_supported_workflows(self):
        app = self.app()
        groups = actions.feature_groups(app.state)
        self.assertEqual([name for name, _ in groups], ["Wi-Fi", "Decoders", "Receiver", "Session"])
        context = actions.Snapshot(AC1200_PROFILE, mode="WIFI")
        self.assertFalse(context.spectrum)
        text = markdown("ac1200")
        self.assertIn("| WIFI | `t` | Scan this channel only |", text)
        self.assertIn("| WIFI | `r` | Scan again |", text)
        self.assertIn("| WIFI, BLE | `5` | Wi-Fi networks |", text)
        self.assertNotIn("`W`", text)
        self.assertNotIn("`U`", text)
        self.assertNotIn("aps", text)
        self.assertIn("Network, station or handshake details", text)
        self.assertIn("Bluetooth LE devices", text)
        self.assertIn("`5`", text)
        self.assertNotIn("Capture I/Q", text)
        self.assertNotIn("Live spectrum", text)
        self.assertNotIn("Toggle LED", text)
        for _, context in helptext.reference_contexts(AC1200_PROFILE):
            for action in actions.eligible_actions(context):
                for key in action.keys:
                    self.assertIs(actions.resolve(context, key), action)

    def test_settings_support_six_ghz_and_describe_requested_dwell(self):
        app = self.app()
        app.state.survey_band = 6
        app.state.survey_channel = 5
        app.handle_key("S")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("6 GHz", text)
        self.assertIn("requested", text)
        app.handle_key("ENTER")
        self.assertIsNone(app.panel)
        app.engine._drain_cmds()
        self.assertEqual(app.state.mode, "WIFI")

    def test_network_selection_retains_frequency_and_never_enters_live(self):
        app = self.app()
        app.state.aps = [("aa:bb:cc:dd:ee:01", 2412, -30, 20, "Two"),
                         ("aa:bb:cc:dd:ee:02", 5955, -52, 80, "Six")]
        app.handle_key("DOWN")
        app.handle_key("t")
        self.assertEqual(app.engine.cmds.get_nowait(), ("wifi_select", (5955,)))
        self.assertIn("5955 MHz", app.toast)
        self.assertEqual(app.state.mode, "WIFI")
        self.assertIsNone(app.panel)
        # Once the scope is one channel, t widens it again whatever row is highlighted.
        app.state.survey_band, app.state.survey_channel = 6, 1
        app.handle_key("UP")
        app.handle_key("t")
        self.assertEqual(app.engine.cmds.get_nowait(), ("wifi_select", (0,)))
        self.assertIn("all channels", app.toast)
        app.draw()
        self.assertIn("t all ch", app.scr.dump_text().splitlines()[-1])

    def test_diagnostics_render_native_interface_fields(self):
        app = self.app()
        app.state.radio_status = {"interface": "wlan1", "phy": "phy3", "driver": "mt7921u",
                                  "usb_id": "0e8d:7961", "bands": "2.4/5/6 GHz", "channels": 67}
        app.state.radio_status_time = time.time()
        app.handle_key("i")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("wlan1", text)
        self.assertIn("0e8d:7961", text)
        self.assertNotIn("heap", text)
        self.assertNotIn("LED:", text)

    def test_failed_scan_keeps_prior_observations_and_explicit_error(self):
        app = self.app()
        app.state.aps = [("aa:bb:cc:dd:ee:01", 5180, -45, 80, "Saved network")]
        app.state.survey_time = time.time() - 60
        app.state.error = "adapter unavailable"
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("Scan failed:", text)
        self.assertIn("Saved network", text)
        app.state.survey_running = True
        app.draw()
        self.assertIn("SCANNING", app.scr.dump_text())

    def test_completed_empty_scan_is_distinct_from_no_scan(self):
        app = self.app()
        app.state.survey_time = time.time()
        app.draw()
        self.assertIn("No networks observed", app.scr.dump_text())
        self.assertIn("S changes the scope; r scans again.", app.scr.dump_text())
        self.assertNotIn("no survey yet", app.scr.dump_text())

    def test_every_supported_panel_draws_and_closes_at_compact_sizes(self):
        for size in ((40, 12), (60, 18), (124, 27)):
            for key in ("S", "i", "h", "/", "l"):
                with self.subTest(size=size, key=key):
                    app = self.app(size)
                    app.handle_key(key)
                    self.assertIsNotNone(app.panel)
                    app.draw()
                    app.handle_key("PGDN")
                    app.draw()
                    app.handle_key("ESC")
                    self.assertIsNone(app.panel)
                    app.draw()
                    self.assertEqual(app.state.mode, "WIFI")

    def test_survey_flag_does_not_queue_a_second_startup_scan(self):
        app = self.app()
        app.engine = Mock()
        with patch("hog.app.time.sleep"):
            app.run(frames=1, survey=True)
        app.engine.start.assert_called_once_with()
        app.engine.post.assert_called_once_with("quit")

    def test_saved_scan_age_remains_visible_when_scanning_or_failed(self):
        for size in ((40, 12), (124, 27)):
            for running in (False, True):
                with self.subTest(size=size, running=running):
                    app = self.app(size)
                    app.state.survey_time = 1700000000
                    app.state.error = "adapter unavailable"
                    app.state.survey_running = running
                    with patch("hog.app.time.time", return_value=1700000060):
                        app.draw()
                    self.assertIn("Saved scan 60s ago", app.scr.dump_text())

    def test_unknown_advertised_width_stays_unknown_in_network_panel(self):
        app = self.app()
        app.state.aps = [("aa:bb:cc:dd:ee:01", 2412, -30, 0, "Width unknown")]
        app.draw()
        self.assertRegex(app.scr.dump_text(), r"2412    1  -30   --  --  +--  +Width unknown")

    SAMPLE = (("aa:bb:cc:dd:ee:01", 5180, -42, 80, "Lab-5G"), ("aa:bb:cc:dd:ee:02", 2437, -48, 20, "Lab-2G"),
              ("aa:bb:cc:dd:ee:03", 5500, -62, 80, "it hurts when IP"), ("aa:bb:cc:dd:ee:04", 2412, -66, 40, "UPC"),
              ("aa:bb:cc:dd:ee:05", 2462, -71, 20, ""), ("aa:bb:cc:dd:ee:06", 5745, -74, 160, "Orange_5G"),
              ("aa:bb:cc:dd:ee:07", 2437, -78, 20, "FunBox"), ("aa:bb:cc:dd:ee:08", 5580, -80, 0, "guest"),
              ("aa:bb:cc:dd:ee:09", 2472, -83, 20, "Vectra"), ("aa:bb:cc:dd:ee:0a", 5955, -85, 80, "Six"),
              ("aa:bb:cc:dd:ee:0b", 2437, -88, 20, "printer"), ("aa:bb:cc:dd:ee:0c", 5220, -89, 40, "DIRECT"),
              ("aa:bb:cc:dd:ee:0d", 2452, -90, 20, "iot"), ("aa:bb:cc:dd:ee:0e", 5300, -91, 80, "neighbour"))

    def surveyed(self, size=(80, 24)):
        app = self.app(size)
        app.state.aps = list(self.SAMPLE)
        app.state.survey_time = time.time() - 15
        app.state.survey_scope = "all enabled bands, 64 enabled channels; requested 120 ms/channel, driver timing"
        return app

    def row_of(self, app, text):
        for index, line in enumerate(app.scr.dump_text().splitlines()):
            if text in line:
                return index, line
        self.fail("%r not drawn" % text)

    def test_table_has_channel_level_and_width_columns_in_the_shared_table_style(self):
        app = self.surveyed()
        app.draw()
        text = app.scr.dump_text()
        header_row, header = self.row_of(app, "BSSID")
        for column in ("MHz", "ch", "dBm", "BW", "SSID"):
            self.assertIn(column, header)
        self.assertEqual(app.scr.cells[header_row][2][1], theme.LABEL)
        self.assertTrue(app.scr.cells[header_row][2][3])
        self.assertEqual(app.scr.cells[header_row + 1][2][0], "─")
        for column in ("SECURITY", "STA"):
            self.assertIn(column, header)
        self.assertRegex(text, r"5500  100  -62   80  --  +--  +it hurts when IP")
        self.assertRegex(text, r"5580  116  -80   --  --  +--  +guest")
        self.assertIn("14 networks | scanned 15s ago | 2.4 GHz 7  5 GHz 6  6 GHz 1", text)
        self.assertIn("Last scan: all enabled bands", text)
        row, line = self.row_of(app, "Orange_5G")
        self.assertEqual(app.scr.cells[row][line.index("160") + 2][1], theme.PINK)
        row, line = self.row_of(app, "Lab-5G")
        self.assertEqual(app.scr.cells[row][line.index(" 80 ") + 3][1], theme.SELECT_FG)
        self.assertEqual(app.scr.cells[row][line.index(" 80 ") + 3][2], theme.SELECT_BG)
        row, line = self.row_of(app, "DIRECT")
        self.assertEqual(app.scr.cells[row][line.index("DIRECT")][1], theme.DIM)
        self.assertNotIn("neighbour", text)   # the fourteenth row waits behind the strip; 1/14 paging shows it
        row, line = self.row_of(app, "Lab-2G")
        self.assertEqual(app.scr.cells[row][line.index("Lab-2G")][1], theme.WHITE)

    def test_selection_follows_keys_wheel_and_clicks_and_enter_scans_that_channel(self):
        app = self.surveyed()
        app.draw()
        self.assertEqual(app._wifi_selected, ("aa:bb:cc:dd:ee:01", 5180))
        app.handle_key("DOWN")
        app.handle_key("DOWN")
        app.draw()
        self.assertEqual(app._wifi_selected, ("aa:bb:cc:dd:ee:03", 5500))
        _, rule = self.row_of(app, "───")
        self.assertTrue(rule.rstrip(" ║").endswith("─ 3/14 ─"))      # where the selection is, on the rule
        self.assertIn("ch 100  1 network", self.row_of(app, "NETWORKS PER CHANNEL")[1])
        app.handle_key("t")
        self.assertEqual(list(app.engine.cmds.queue), [("wifi_select", (5500,))])
        self.assertIn("5500 MHz", app.toast)
        app.handle_key("ENTER")
        self.assertEqual(app.panel.kind, "details")
        app.draw()
        self.assertIn("aa:bb:cc:dd:ee:03", app.scr.dump_text())
        app.handle_key("ESC")
        self.assertIsNone(app.panel)
        app.handle_key("END")
        app.draw()
        self.assertEqual(app._wifi_selected, ("aa:bb:cc:dd:ee:0e", 5300))
        self.assertIn("14/14", app.scr.dump_text())
        app.handle_key("HOME")
        app.handle_key("PGDN")
        app.draw()
        expected = app.state.aps[min(len(app.state.aps) - 1, app._wifi_page)]
        self.assertEqual(app._wifi_selected, (expected[0], expected[1]))
        self.assertGreater(app._wifi_page, 4)
        app.handle_key("HOME")
        app.draw()
        left, top, width, identities = app._wifi_table
        app._handle_mouse(0, left + 3, top + 2 + 1, True)   # third drawn row, one-based pointer coordinates
        self.assertEqual(app._wifi_selected, identities[2])
        app._handle_mouse(64, left + 3, top + 1, True)       # wheel up moves the selection up one row
        self.assertEqual(app._wifi_selected, identities[1])
        app._handle_mouse(0, left + 3, top + 40, True)       # outside the table changes nothing
        self.assertEqual(app._wifi_selected, identities[1])

    def test_bars_count_networks_per_channel_for_the_selected_band_when_room_allows(self):
        app = self.surveyed()
        app.draw()
        heading_row, heading = self.row_of(app, "NETWORKS PER CHANNEL")
        self.assertIn("5 GHz", heading)
        self.assertIn("ch 36  1 network", heading)
        self.assertEqual((heading[0], heading[-1]), ("╠", "╣"))          # a titled rule across the frame
        self.assertEqual(app.scr.cells[heading_row][3][1], theme.TITLE)
        lines = app.scr.dump_text().splitlines()
        self.assertRegex(lines[heading_row + 2], r"ch  36 +44 +52 ")
        self.assertEqual(lines[heading_row + 3][0], "╚")                 # a scan has no waterfall under its bars
        app.handle_key("DOWN")   # 2.4 GHz network: the bars follow its band
        app.draw()
        heading_row, heading = self.row_of(app, "NETWORKS PER CHANNEL")
        self.assertIn("2.4 GHz", heading)
        self.assertIn("ch 6  3 networks", heading)
        lines = app.scr.dump_text().splitlines()
        labels = lines[heading_row + 2]
        self.assertRegex(labels, r"ch  1 +2 +3 +4 +5 +6 ")
        bars = [cell for cell in app.scr.cells[heading_row + 1] if cell[0] in theme.EIGHTHS[1:]]
        self.assertTrue(bars)
        # Channel 6 holds three observations: the tallest bar, in the trace colours' top shade.
        six = labels.index(" 6 ") + 1
        self.assertEqual(app.scr.cells[heading_row + 1][six][:2], (theme.EIGHTHS[8], theme.TRACE_LUT[-1]))
        one = labels.index(" 1 ") + 1                                   # one network of three: a third of the row
        self.assertEqual(app.scr.cells[heading_row + 1][one][0], theme.EIGHTHS[3])
        self.assertEqual(lines[heading_row + 1][1:7], "   3 ┤")         # the axis names the tallest count
        # The highlighted network's channel is named in the cursor's colours.
        self.assertEqual(app.scr.cells[heading_row + 2][six][1:], (theme.BLACK, theme.CURSOR, True))
        self.assertEqual(app.scr.cells[heading_row + 2][one][1], theme.DIM)
        for size in ((40, 12), (60, 12)):
            with self.subTest(size=size):
                compact = self.surveyed(size)
                compact.draw()
                text = compact.scr.dump_text()
                self.assertNotIn("PER CHANNEL", text)
                self.assertRegex(text, r"5180  -42  80  Lab-5G" if size[0] < 52 else r"5180   36  -42   80  --  +Lab-5G")

    def test_empty_states_and_selection_without_networks_stay_explicit(self):
        app = self.app()
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("0 networks | no completed scan", text)
        self.assertIn("Waiting for the first passive scan", text)
        self.assertIn("No networks listed yet.", text)
        self.assertIn("r scans with the saved scope.", text)
        self.assertNotIn("PER CHANNEL", text)       # nothing listed, nothing to count
        app.handle_key("ENTER")
        app.handle_key("DOWN")
        self.assertTrue(app.engine.cmds.empty())
        self.assertIn("No network selected", app.toast)
        app.state.survey_time = time.time()
        app.draw()
        self.assertIn("No networks observed in this scan.", app.scr.dump_text())
        app.state.survey_time = 0.0
        app.state.connected = False
        app.state.error = "no AC1200 MT7921 USB interface found"
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("no AC1200 MT7921 USB interface found", text)
        self.assertIn("Survey results unavailable.", text)

    def test_selection_survives_a_reordered_scan_and_resets_when_its_network_disappears(self):
        app = self.surveyed()
        app.handle_key("DOWN")
        app.draw()
        app.state.aps = [app.state.aps[1], app.state.aps[0]]
        app.draw()
        self.assertEqual(app._wifi_selected, ("aa:bb:cc:dd:ee:02", 2437))
        self.assertIn("ch 6  1 network", app.scr.dump_text())
        app.state.aps = [app.state.aps[1]]
        app.draw()
        self.assertEqual(app._wifi_selected, ("aa:bb:cc:dd:ee:01", 5180))


if __name__ == "__main__":
    unittest.main()
