# SPDX-License-Identifier: GPL-3.0-or-later
"""AC1200 workspace views: tables of decoded observations and their controls."""
import time
import unittest

from hog import ac1200, actions
from hog.app import App
from hog.engine import configure_start
from hog.key_reference import markdown
from hog.mediatek import MEDIATEK_PROFILE
from hog.radios import AC1200_PROFILE

SCAN = """BSS 02:aa:bb:cc:00:01(on wlan1)
\tTSF: 172800000000 usec (2d, 00:00:00)
\tfreq: 5500
\tbeacon interval: 100 TUs
\tcapability: ESS Privacy (0x0011)
\tsignal: -52.00 dBm
\tlast seen: 20 ms ago
\tSSID: hangar
\tSupported rates: 6.0* 9.0 12.0* 18.0
\tTIM: DTIM Count 0 DTIM Period 3 Bitmap Control 0x0 Bitmap[0] 0x0
\tCountry: PL\tEnvironment: Indoor/Outdoor
\tBSS Load:
\t\t * station count: 4
\t\t * channel utilisation: 51/255
\t\t * available admission capacity: 0 [*32us]
\tRSN:\t * Version: 1
\t\t * Group cipher: CCMP
\t\t * Pairwise ciphers: CCMP
\t\t * Authentication suites: PSK SAE
\t\t * Capabilities: 16-PTKSA-RC 1-GTKSA-RC MFP-capable (0x008c)
\tHT capabilities:
\t\tHT RX MCS rate indexes supported: 0-15
\tHT operation:
\t\t * primary channel: 100
\t\t * secondary channel offset: above
\tVHT capabilities:
\t\tVHT RX MCS set:
\t\t\t1 streams: MCS 0-9
\t\t\t2 streams: MCS 0-9
\t\t\t3 streams: not supported
\tVHT operation:
\t\t * channel width: 1 (80 MHz)
\t\t * center freq segment 1: 106
\t\t * center freq segment 2: 0
\tHE capabilities:
\t\tHE MAC Capabilities (0x000801185018):
\tWPS:\t * Version: 1.0
\tExtended capabilities:
\t\t * BSS Transition
BSS 02:aa:bb:cc:00:02(on wlan1)
\tfreq: 2437
\tcapability: ESS (0x0001)
\tsignal: -80.00 dBm
\tlast seen: 20 ms ago
\tSSID: cafe
\tSupported rates: 1.0* 2.0* 5.5* 11.0*
"""
ENTERPRISE = """BSS 02:aa:bb:cc:00:0%d(on wlan1)
\tfreq: 5180
\tcapability: ESS Privacy (0x0011)
\tsignal: -60.00 dBm
\tSSID: campus
\tSupported rates: 6.0* 9.0
\tRSN:\t * Version: 1
\t\t * Group cipher: CCMP
\t\t * Pairwise ciphers: CCMP
\t\t * Authentication suites: %s
"""

AP1 = ("02:aa:bb:cc:00:01", 5500, -52.0, 80, "hangar")
AP2 = ("02:aa:bb:cc:00:02", 2437, -80.0, 20, "cafe")


class ScanDetailTests(unittest.TestCase):
    def test_stock_scan_text_yields_the_same_details_as_frames(self):
        self.assertEqual(ac1200.parse_scan(SCAN), [AP1, ("02:aa:bb:cc:00:02", 2437, -80.0, 0, "cafe")])
        details = ac1200.parse_scan_details(SCAN)
        first = details[("02:aa:bb:cc:00:01", 5500)]
        self.assertEqual((first["security"], first["mfp"], first["ciphers"], first["wps"]),
                         ("WPA2/3", "capable", ["CCMP"], True))
        self.assertEqual((first["standards"], first["streams"]), (["n", "ac", "ax"], 2))
        self.assertEqual((first["stations"], first["utilisation"], first["country"], first["dtim"]), (4, 20, "PL", 3))
        self.assertEqual((first["interval_tu"], first["uptime_s"], first["roaming"], first["source"]),
                         (100, 172800.0, "v", "scan"))
        self.assertEqual((first["ptksa_replay"], first["gtksa_replay"], first["basic_rates"][:2]), (16, 1, [6.0, 12.0]))
        second = details[("02:aa:bb:cc:00:02", 2437)]
        self.assertEqual((second["security"], second["standards"], second["stations"]), ("Open", ["b"], None))
        self.assertEqual(ac1200.parse_scan_details("garbage\n\tfreq: x\n"), {})

    def test_authentication_suites_with_spaces_in_their_names_are_read_whole(self):
        cases = (("IEEE 802.1X", "WPA2-EAP"), ("IEEE 802.1X FT/IEEE 802.1X", "WPA2-EAP"),
                 ("IEEE 802.1X/SHA-256", "WPA2-EAP"), ("IEEE 802.1X/SUITE-B-192", "WPA3-EAP"),
                 ("PSK FT/PSK", "WPA2"), ("SAE FT/SAE", "WPA3"), ("PSK SAE", "WPA2/3"), ("OWE", "OWE"),
                 ("SAE-EXT-KEY", "WPA3"), ("FILS/SHA-256", "WPA2-EAP"),
                 ("00-0f-ac:20", "RSN"))                                 # unnamed suite: protected, never WEP
        for number, (suites, label) in enumerate(cases):
            with self.subTest(suites=suites):
                details = ac1200.parse_scan_details(ENTERPRISE % (number % 10, suites))
                self.assertEqual([info["security"] for info in details.values()], [label])


def station(mac, bssid="02:aa:bb:cc:00:01", signal=-60.0, **changes):
    now = time.time()
    entry = {"mac": mac, "bssid": bssid, "signal": signal, "first": now - 30, "last": now - 2, "frames": 12,
             "sent": 7 if signal is not None else 0, "probes": (), "mhz": 5500, "heard": signal is not None,
             "local": False, "vendor": "Acme"}
    entry.update(changes)
    return entry


class WorkspaceViewTests(unittest.TestCase):
    def app(self, profile=MEDIATEK_PROFILE, mode="WIFI", size=(124, 27), monitor=True):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = profile
        configure_start(s, profile.default_band, mode)
        s.connected = True
        s.aps = [AP1, AP2]
        s.survey_time = time.time()
        s.wifi_details = ac1200.parse_scan_details(SCAN)
        if monitor:
            for info in s.wifi_details.values():
                info.update(source="monitor", clients=0, beacons=40, frames=55)
            s.wifi_details[AP1[:2]]["clients"] = 2
            s.wifi_clients = {"0c:11:22:33:44:55": station("0c:11:22:33:44:55"),
                              "0c:11:22:33:00:02": station("0c:11:22:33:00:02", signal=None),
                              "da:00:00:00:00:03": station("da:00:00:00:00:03", bssid="", signal=-71.0, local=True,
                                                           vendor="", probes=("home-net",), mhz=2437)}
            s.wifi_monitor = {"running": True, "source": "dumpcap", "frames": 900, "rate": 42.0, "error": ""}
            s.wifi_channel_mhz = 5500
            s.survey_running = True
            s.survey_scope = "2.4 and 5 GHz, hopping 41 channels; 120 ms per channel"
        return app

    def text(self, app):
        app.draw()
        return app.scr.dump_text()

    def test_network_table_shows_what_each_network_advertises(self):
        text = self.text(self.app())
        self.assertIn("WI-FI NETWORKS", text)
        self.assertTrue(text.splitlines()[1].endswith(" HOPPING"))
        self.assertIn("Networks 2  Stations 3  Handshakes 0 | 2.4 GHz 1  5 GHz 1 | 42 frames/s", text)
        self.assertIn("LISTENING on ch 100 (5500 MHz) - 2.4 and 5 GHz, hopping 41 channels", text)
        self.assertRegex(text, r"02:aa:bb:cc:00:01  5500  100  -52   80  WPA2/3   Wi-Fi 6 +2  hangar")
        self.assertRegex(text, r"02:aa:bb:cc:00:02  2437    6  -80   20  Open     11b +0  cafe")
        # The highlighted network's own summary, without opening anything.
        self.assertIn("hangar · WPA2/3 PMF capable WPS · Wi-Fi 6 2x2", text)
        self.assertIn("reports 4 stations, 20% airtime · 2 stations seen (1 heard) · up 2d 00h · PL", text)
        # The controls are in the key bar and nowhere inside the frame.
        self.assertIn("Enter details  Space pause  t hold  Tab stations  S scope", text.splitlines()[-1])
        self.assertNotIn("Enter details", "\n".join(text.splitlines()[:-1]))
        self.assertIn("frames via dumpcap", text)

    def test_tab_lists_stations_and_enter_explains_one(self):
        app = self.app()
        app.handle_key("TAB")
        text = self.text(app)
        self.assertIn("WI-FI STATIONS", text)
        self.assertRegex(text, r"0c:11:22:33:44:55  -60  5500 +12 +2s  Acme +hangar")
        self.assertRegex(text, r"da:00:00:00:00:03  -71  2437 +12 +2s  random +-- +home-net")
        self.assertRegex(text, r"0c:11:22:33:00:02   --  5500")           # addressed, never heard
        self.assertIn("2 heard, 1 only addressed", text)
        app.handle_key("DOWN")
        app.handle_key("ENTER")
        self.assertEqual(app.panel.kind, "details")
        text = self.text(app)
        self.assertIn("STATION", text)
        self.assertIn("da:00:00:00:00:03  randomised", text)
        self.assertIn("Asked for home-net", text)
        self.assertIn("none seen (probing or between networks)", text)
        app.handle_key("ESC")
        self.assertIsNone(app.panel)
        app.handle_key("TAB")
        self.assertEqual(app._wifi_view, "handshakes")
        self.assertIn("No EAPOL frames heard yet.", self.text(app))
        app.state.wifi_handshakes = {("02:aa:bb:cc:00:01", "0c:11:22:33:44:55"): {
            "bssid": "02:aa:bb:cc:00:01", "station": "0c:11:22:33:44:55", "state": "4-way",
            "summary": "M1/M2 at 5, M3/M4 at 6", "messages": ("M1", "M2", "M3", "M4"),
            "replay": 6, "count": 4, "first": time.time() - 8, "last": time.time() - 1,
            "mhz": 5500, "signal": -60.0, "from_ap": False, "heard_station": True,
            "descriptor": "CCMP v2", "key_len": 16, "flags": ("pairwise", "mic", "secure"),
            "anonce": b"A" * 32, "snonce": b"S" * 32, "pmkids": (b"P" * 16,),
            "eap": ("response identity alice",), "phy": "", "antennas": (),
            "log": ({"name": "M2", "from_ap": False, "replay": 5, "flags": ("pairwise", "mic"),
                     "nonce": b"S" * 32, "mic": b"M" * 16, "key_data": b"KD", "pmkids": ()},)}}
        text = self.text(app)
        self.assertIn("WI-FI HANDSHAKES", text)
        self.assertIn("4-way", text)
        self.assertIn("M1/M2 at 5, M3/M4 at 6", text)
        self.assertIn("kept ANonce, SNonce, PMKID, MIC, key data", text)
        app.handle_key("ENTER")
        text = self.text(app)
        self.assertIn((b"A" * 32).hex(), text)
        self.assertIn((b"P" * 16).hex(), text)
        self.assertIn((b"M" * 16).hex(), text)
        self.assertIn("4b44", text)
        app.handle_key("ESC")
        app.handle_key("TAB")
        self.assertEqual(app._wifi_view, "networks")

    def test_enter_opens_network_details_with_its_stations_and_t_holds_the_channel(self):
        app = self.app()
        app.draw()
        app.handle_key("ENTER")
        text = self.text(app)
        for expected in ("NETWORK", "Security  WPA2/3 (CCMP), management frame protection capable, WPS",
                         "Standard  Wi-Fi 6, 2 streams", "Load      4 stations, 20% airtime",
                         "Stations  2 seen with this network", "0c:11:22:33:44:55   -60 dBm  Acme",
                         "0c:11:22:33:00:02  not heard"):
            self.assertIn(expected, text)
        app.handle_key("ESC")
        app.handle_key("t")
        self.assertEqual(list(app.engine.cmds.queue), [("wifi_select", (5500,))])
        self.assertIn("Holding 5500 MHz", app.toast)
        app.engine.cmds.queue.clear()
        app.state.survey_band, app.state.survey_channel = 5, 100
        text = self.text(app)
        self.assertIn("HOLDING ch 100 (5500 MHz) - the hop is stopped", text)
        self.assertIn("t resume", text.splitlines()[-1])
        self.assertTrue(text.splitlines()[1].endswith(" HOLD"))
        app.handle_key("t")
        self.assertEqual(list(app.engine.cmds.queue), [("wifi_select", (0,))])

    def test_enter_in_the_network_panel_shows_edge_channels_from_the_nearest_centre(self):
        # The frame receiver hears channels 1 to 13; captures centre on 2422 to 2462 MHz.
        cases = ((2412, 2422), (2417, 2422), (2467, 2462), (2472, 2462), (2484, 2462), (2437, 2437), (5500, 5500))
        for mhz, tuned in cases:
            with self.subTest(mhz=mhz):
                app = self.app(mode="LIVE")
                app.state.aps = [("02:aa:bb:cc:00:09", mhz, -50.0, 20, "edge")]
                app.open_overlay("aps")
                app.handle_key("ENTER")
                self.assertEqual(list(app.engine.cmds.queue), [("tune", (tuned,))])
                self.assertIsNone(app.panel)
                self.assertEqual("%d MHz is in view" % mhz in app.toast, mhz != tuned)
        app = self.app(mode="LIVE")
        app.state.aps = [("02:aa:bb:cc:00:09", 6115, -50.0, 80, "six")]
        app.open_overlay("aps")
        app.handle_key("ENTER")
        self.assertTrue(app.engine.cmds.empty())
        self.assertIn("outside the receiver", app.toast)
        context = actions.snapshot(app, owner="aps")
        self.assertEqual(actions.value(actions.resolve(context, "ENTER").label, context), "Tune selected row")
        self.assertEqual((MEDIATEK_PROFILE.nearest_centre(2300.0), MEDIATEK_PROFILE.nearest_centre(4000.0),
                          MEDIATEK_PROFILE.nearest_centre(6100.0), MEDIATEK_PROFILE.nearest_centre(float("nan"))),
                         (2422.0, 5035.0, 5965.0, None))

    def test_tab_leaves_the_bluetooth_table_and_video_takes_a_carrier_between_steps(self):
        app = self.app(mode="BLE")
        app.handle_key("TAB")
        self.assertEqual(list(app.engine.cmds.queue), [("control", ("TAB",))])
        self.assertEqual(app._input_mode(), "PANO")
        app = self.app(mode="VTX")
        app.state.receiver_profiles = (MEDIATEK_PROFILE,)
        app.open_overlay("vtx")
        app.engine.cmds.queue.clear()
        app.handle_key("f")
        for key in "5658":
            app.handle_key(key)
        app.handle_key("ENTER")
        self.assertIsNone(app.tune_entry)
        self.assertEqual(list(app.engine.cmds.queue), [("tune", (5658.0,))])
        app.handle_key("f")
        for key in "2437":
            app.handle_key(key)
        app.handle_key("ENTER")
        self.assertIn("outside the receiver", app.tune_error)

    def test_stock_driver_table_has_details_but_no_station_view(self):
        app = self.app(AC1200_PROFILE, monitor=False)
        text = self.text(app)
        self.assertIn("WI-FI SURVEY", text)
        self.assertRegex(text, r"5500  100  -52   80  WPA2/3   Wi-Fi 6 +4\*  hangar")   # reported, not seen
        self.assertIn("Enter details  t this ch  r rescan  S scope", text.splitlines()[-1])
        self.assertNotIn("W list", text)
        app.handle_key("TAB")
        self.assertEqual(app._wifi_view, "networks")
        self.assertIn("snapshot session", app.toast)
        app.handle_key("ENTER")
        text = self.text(app)
        self.assertIn("Load      4 stations, 20% airtime (as the network reports)", text)
        self.assertNotIn("Stations  ", text)

    def test_bluetooth_view_lists_advertisers_and_decodes_one(self):
        for profile in (MEDIATEK_PROFILE, AC1200_PROFILE):
            with self.subTest(profile=profile.key):
                app = self.app(profile, "BLE", monitor=profile is MEDIATEK_PROFILE)
                now = time.time()
                app.state.bt_devices = {
                    ("f0:11:22:33:44:55", True): {
                        "addr": "f0:11:22:33:44:55", "random": True, "address_kind": "static", "name": "",
                        "name_complete": False, "vendor": "Apple", "kind": "Find My", "type": "ADV_NONCONN",
                        "count": 9, "rssi": -58.0, "first": now - 40, "last": now - 1, "phy": "1M",
                        "connectable": False, "services": [], "tx_power": None, "flags": None, "appearance": None,
                        "data": bytes.fromhex("1eff4c001219"), "scan_data": b"", "remote_id": {}},
                    ("aa:bb:cc:00:00:01", False): {
                        "addr": "aa:bb:cc:00:00:01", "random": False, "address_kind": "public", "name": "Kestrel 5",
                        "name_complete": True, "vendor": "Acme", "kind": "Heart Rate", "type": "ADV_IND",
                        "count": 120, "rssi": -71.0, "first": now - 90, "last": now - 20, "phy": "1M",
                        "connectable": True, "services": ["180d"], "tx_power": -4, "flags": 6, "appearance": None,
                        "data": b"\x02\x01\x06", "scan_data": b"", "remote_id": {"id": "DRONE-0001",
                                                                                   "ua_type": "multirotor"}}}
                app.state.bt_packets = 129
                app.state.bt_status = {"running": True, "controller": "hci1", "description": "AC1200 Bluetooth",
                                       "scan": "extended", "phys": "1M+Coded", "error": ""}
                text = self.text(app)
                self.assertIn("BLUETOOTH LE", text)
                self.assertIn("2 devices | 129 reports | Remote ID: 1", text)
                self.assertIn("LISTENING - passive extended scan on hci1 (AC1200 Bluetooth), 1M+Coded PHY", text)
                self.assertRegex(text, r"f0:11:22:33:44:55 static  -58 +9 +1s  Apple +Find My")
                self.assertRegex(text, r"aa:bb:cc:00:00:01 pub +-71 +120 +20s  Acme +RID DRONE-0001 mu… +Kestrel 5")
                # A scan that has delivered nothing for a while says so
                # instead of LISTENING (seen live: 19 s of silence under it).
                app.state.bt_status = {**app.state.bt_status, "heard": now - 5}
                self.assertIn("LISTENING - passive extended scan on hci1", self.text(app))
                app.state.bt_status = {**app.state.bt_status, "heard": now - 42}
                text = self.text(app)
                self.assertNotIn("LISTENING", text)
                self.assertRegex(text, r"QUIET 4[23] s - no reports from the scan on hci1; if devices are near it has "
                                       r"stopped: restart to scan")
                app.state.bt_status = {**app.state.bt_status, "heard": now - 1}
                app.handle_key("DOWN")
                app.handle_key("ENTER")
                text = self.text(app)
                for expected in ("BLUETOOTH DEVICE", "aa:bb:cc:00:00:01  public", "Kestrel 5",
                                 "ADV_IND on 1M, connectable", "general discoverable, LE only",
                                 "-4 dBm (as advertised)", "180d Heart Rate", "RID UAS ID   DRONE-0001",
                                 "RID Aircraft multirotor"):          # one value column for every label
                    self.assertIn(expected, text)
                app.handle_key("ESC")
                app.handle_key("r")
                self.assertEqual(list(app.engine.cmds.queue), [("bluetooth_retry", ())])
                app.state.bt_status = {"running": False, "error": "sudo -n was refused; run sudo -v first"}
                self.assertIn("Bluetooth: sudo -n was refused", self.text(app))

    def test_compact_layouts_keep_the_essentials(self):
        for size in ((40, 12), (60, 15), (80, 24)):
            with self.subTest(size=size):
                app = self.app(size=size)
                text = self.text(app)
                self.assertIn("hangar", text)
                self.assertIn("5500", text)
                self.assertTrue(all(len(line) <= size[0] for line in text.splitlines()))
                app.handle_key("TAB")
                self.assertIn("0c:11:22:33:44:55", self.text(app))
                app.state.mode = "BLE"
                app.state.bt_devices = {("aa:bb:cc:00:00:01", False): {
                    "addr": "aa:bb:cc:00:00:01", "random": False, "name": "Kestrel", "rssi": -70.0,
                    "last": time.time(), "count": 3}}
                text = self.text(app)
                self.assertIn("aa:bb:cc:00:00:01", text)
                self.assertTrue(all(len(line) <= size[0] for line in text.splitlines()))

    def test_table_selection_markers_follow_navigation_without_hiding_data(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            for view in ("networks", "stations", "bluetooth"):
                with self.subTest(size=size, view=view):
                    app = self.app(size=size, mode="BLE" if view == "bluetooth" else "WIFI")
                    if view == "networks":
                        app.state.aps = [("02:aa:bb:cc:00:%02x" % i, 5500, -52.0, 80, "Net-%02d" % i)
                                         for i in range(20)]
                    elif view == "stations":
                        app.handle_key("TAB")
                        app.state.wifi_clients = {mac: station(mac)
                                                  for i in range(20) for mac in ("0c:11:22:33:00:%02x" % i,)}
                    else:
                        app.state.bt_devices = {(mac, False): {"addr": mac, "random": False,
                                                 "name": "Beacon", "rssi": -70.0, "last": time.time()}
                                                for i in range(20) for mac in ("aa:bb:cc:00:00:%02x" % i,)}
                    for key in ("END", "HOME", "DOWN"):
                        app.handle_key(key)
                        app.draw()
                        table = app._ble_table if view == "bluetooth" else app._wifi_table
                        selected = (app._ble_selected if view == "bluetooth" else
                                    app._station_selected if view == "stations" else app._wifi_selected)
                        left, top, width, identities = table
                        marked = [row for row in range(top, top + len(identities))
                                  if app.scr.cells[row][left - 1][0] == ">"]
                        self.assertEqual(marked, [top + identities.index(selected)])
                        content = "".join(cell[0] for cell in app.scr.cells[marked[0]][left:left + width])
                        if view == "networks":
                            self.assertIn("5500", content)
                            self.assertIn("Net-%02d" % int(selected[0][-2:], 16), content)
                        else:
                            self.assertTrue(content.startswith(selected[0] if view == "bluetooth" else selected))
                    self.assertTrue(app.engine.cmds.empty())
                    app.state.aps = []
                    app.state.wifi_clients = {}
                    app.state.bt_devices = {}
                    app.draw()
                    self.assertFalse(any(row[1][0] == ">" for row in app.scr.cells))

    def test_list_views_own_their_keys_and_the_mode_keys_still_leave(self):
        app = self.app()
        for key in ("s", "f", "c", "o", "LEFT", "RIGHT", "n", "v", "g"):
            with self.subTest(key=key):
                app.handle_key(key)
                self.assertTrue(app.engine.cmds.empty())
                self.assertIsNone(app.panel)
                self.assertIsNone(app.tune_entry)
        app.handle_key("3")
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("LIVE",))])

    def test_every_key_of_every_workspace_context_resolves_to_one_action(self):
        contexts = [actions.Snapshot(profile, mode=mode, owner=owner)
                    for profile, modes in ((MEDIATEK_PROFILE, ("PANO", "LIVE", "WIFI", "BLE", "VTX")),
                                           (AC1200_PROFILE, ("WIFI", "BLE")))
                    for mode in modes for owner in ("main", "vtx", "details", "survey", "aps", "radio")]
        for context in contexts:
            for action in actions.eligible_actions(context):
                for key in action.keys:
                    with self.subTest(profile=context.profile.key, mode=context.mode, owner=context.owner, key=key):
                        self.assertIs(actions.resolve(context, key), action)
        wifi = actions.Snapshot(MEDIATEK_PROFILE, mode="WIFI")
        self.assertEqual(actions.resolve(wifi, "ENTER").identity, "wifi.details")
        self.assertEqual(actions.resolve(wifi, "TAB").identity, "wifi.view")
        self.assertEqual(actions.resolve(actions.Snapshot(MEDIATEK_PROFILE, mode="BLE"), "ENTER").identity,
                         "ble.details")
        self.assertEqual(actions.resolve(actions.Snapshot(MEDIATEK_PROFILE, mode="LIVE"), "ENTER").identity,
                         "mode.live.enter")
        self.assertFalse(wifi.spectrum)
        self.assertTrue(actions.Snapshot(MEDIATEK_PROFILE, mode="PANO").spectrum)
        reference = markdown("mediatek")
        for expected in ("Hold / hop channel", "Networks / stations / handshakes", "Bluetooth LE devices", "Device details",
                         "2.4 GHz panorama"):
            self.assertIn(expected, reference)


if __name__ == "__main__":
    unittest.main()
