# SPDX-License-Identifier: GPL-3.0-or-later
"""Stock-driver AC1200 monitor mode: takeover lifecycle, hop plan, live view."""
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from hog import actions, dot11
from hog.ac1200 import (AC1200MonitorRadio, WiFiDevice, _CommandError, listen_label, monitor_hop_plan)
from hog.app import App
from hog.engine import Engine, State, configure_start
from hog.proto import DeviceInfo, HogError
from hog.radios import AC1200_MONITOR_PROFILE

PHY = """Wiphy phy3
\tAvailable Antennas: TX 0x3 RX 0x3
\tSupported interface modes:
\t\t * managed
\t\t * monitor
\tFrequencies:
\t\t * 2412 MHz [1] (20.0 dBm)
\t\t * 2437 MHz [6] (20.0 dBm)
\t\t * 5180 MHz [36] (23.0 dBm)
\t\t * 5200 MHz [40] (23.0 dBm)
\t\t * 5220 MHz [44] (23.0 dBm)
\t\t * 5240 MHz [48] (23.0 dBm)
\t\t * 5500 MHz [100] (23.0 dBm)
\t\t * 5955 MHz [1] (23.0 dBm)
\t\t * 5975 MHz [5] (23.0 dBm)
\t\t * 5995 MHz [9] (23.0 dBm)
\t\t * 6015 MHz [13] (23.0 dBm)
"""

CHANNELS = ((2, 1, 2412), (2, 6, 2437), (5, 36, 5180), (5, 40, 5200), (5, 44, 5220),
            (5, 48, 5240), (5, 100, 5500), (6, 1, 5955), (6, 5, 5975), (6, 9, 5995), (6, 13, 6015))


class FakeSystem:
    """Records privileged commands and answers as a managed, idle wlan1."""

    def __init__(self, *, associated=False, fail_at=None):
        self.commands = []
        self.mode = "managed"
        self.associated = associated
        self.fail_at = fail_at

    def __call__(self, command):
        self.commands.append(list(command))
        joined = " ".join(command)
        if self.fail_at and self.fail_at in joined:
            raise _CommandError("injected failure: " + self.fail_at)
        if command[:3] == ["iw", "dev", "wlan1"] and command[3:] == ["info"]:
            return "Interface wlan1\n\ttype %s\n" % self.mode
        if command[:3] == ["iw", "dev", "wlan1"] and command[3:] == ["link"]:
            return "Connected to aa:bb:cc:dd:ee:ff\n" if self.associated else "Not connected.\n"
        if command[:2] == ["iw", "phy"]:
            return PHY
        if command[0] == "nmcli" and "-g" in command:
            return "yes\n"
        if "monitor" in command or command[-2:] == ["type", "monitor"]:
            self.mode = "monitor"
        if command[-2:] == ["type", "managed"]:
            self.mode = "managed"
        return ""

    def mutations(self):
        return [command for command in self.commands
                if command[:2] in (["ip", "link"], ["nmcli", "device"]) or "set" in command]


class MonitorRadioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        target = root / "wlan1-usb"
        target.mkdir()
        (target / "uevent").write_text("PRODUCT=e8d/7961/100\nDRIVER=mt7921u\n")
        (root / "drivers").mkdir()
        (root / "drivers" / "mt7921u").mkdir()
        (target / "driver").symlink_to(root / "drivers" / "mt7921u")
        (root / "phy3").mkdir()
        net = root / "net" / "wlan1"
        net.mkdir(parents=True)
        (net / "device").symlink_to(target)
        (net / "phy80211").symlink_to(root / "phy3")
        (net / "flags").write_text("0x1003\n")
        self.sys_net = patch("hog.ac1200.SYS_NET", Path(self.temp.name) / "net")
        self.sys_net.start()
        self.addCleanup(self.sys_net.stop)
        self.devices = patch("hog.ac1200.list_devices",
                             return_value=[WiFiDevice("wlan1", "phy3", "mt7921u", "0e8d:7961")])
        self.devices.start()
        self.addCleanup(self.devices.stop)
        self.which = patch("hog.ac1200.shutil.which", return_value="/usr/sbin/tool")
        self.which.start()
        self.addCleanup(self.which.stop)

    def radio(self, system):
        return AC1200MonitorRadio("wlan1", runner=system)

    def test_open_takes_over_in_order_and_close_restores_exactly(self):
        system = FakeSystem()
        radio = self.radio(system)
        info = radio.open()
        self.assertIn("MONITOR", info.caps)
        self.assertEqual(radio.profile, AC1200_MONITOR_PROFILE)
        self.assertEqual(radio.hog_status()["antennas"], 2)
        sequence = [" ".join(command) for command in system.mutations()]
        self.assertLess(sequence.index("nmcli device set wlan1 managed no"),
                        sequence.index("ip link set dev wlan1 down"))
        self.assertTrue(any("set monitor control otherbss fcsfail" in step for step in sequence))
        radio.tune_wifi(5210, 80, 0)
        radio.tune_wifi(5210, 80, 0)                    # a held tuning is not retuned
        radio.tune_wifi(5985, 80, 2)                    # channel 9, not the block's low edge
        radio.tune_wifi(2437, 20, 0)                    # iw rejects a centre on 20 MHz
        radio.tune_wifi(5835, 40, 0)
        radio.tune_wifi(5835, 40, 1)
        tunes = [command for command in system.commands if "freq" in command]
        self.assertEqual(tunes, [["iw", "dev", "wlan1", "set", "freq", "5180", "80", "5210"],
                                 ["iw", "dev", "wlan1", "set", "freq", "5995", "80", "5985"],
                                 ["iw", "dev", "wlan1", "set", "freq", "2437", "20"],
                                 ["iw", "dev", "wlan1", "set", "freq", "5825", "40", "5835"],
                                 ["iw", "dev", "wlan1", "set", "freq", "5845", "40", "5835"]])
        system.commands.clear()
        radio.close()
        sequence = [" ".join(command) for command in system.mutations()]
        self.assertIn("iw dev wlan1 set type managed", sequence)
        self.assertEqual(sequence[-1], "nmcli device set wlan1 managed yes")
        radio.close()                                   # idempotent: nothing left to restore
        self.assertEqual([" ".join(command) for command in system.mutations()], sequence)

    def test_associated_interface_is_refused_untouched(self):
        system = FakeSystem(associated=True)
        with self.assertRaisesRegex(HogError, "associated"):
            self.radio(system).open()
        self.assertEqual(system.mutations(), [])

    def test_failed_takeover_restores_before_reporting(self):
        system = FakeSystem(fail_at="link set dev wlan1 up")
        radio = self.radio(system)
        with self.assertRaisesRegex(HogError, "injected failure"):
            radio.open()
        sequence = [" ".join(command) for command in system.mutations()]
        self.assertIn("iw dev wlan1 set type managed", sequence)
        self.assertEqual(system.mode, "managed")
        self.assertFalse(radio._taken)

    def test_monitor_radio_never_scans(self):
        radio = self.radio(FakeSystem())
        with self.assertRaisesRegex(HogError, "listens continuously"):
            radio.survey()

    def test_nmcli_probe_failure_leaves_networkmanager_alone(self):
        system = FakeSystem(fail_at="GENERAL.NM-MANAGED")
        radio = self.radio(system)
        radio.open()
        self.assertIsNone(radio._nm_managed)
        self.assertEqual(system.mode, "monitor")
        radio.close()
        self.assertEqual(system.mode, "managed")
        self.assertFalse(any(command[:2] == ["nmcli", "device"] and "set" in command for command in system.commands))


class HopPlanTests(unittest.TestCase):
    def test_wide_blocks_cover_all_bands_and_enabled_channels_only(self):
        plan = monitor_hop_plan(0, 0, CHANNELS)
        self.assertIn((2412, 2412, 20, 0), plan)
        self.assertIn((5210, 5210, 80, 0), plan)        # channels 36-48 in one tuning
        self.assertIn((5985, 5985, 80, 0), plan)        # 6 GHz block, channels 1-13
        self.assertIn((5500, 5500, 20, 0), plan)        # channel 100 alone: 80 MHz would include disabled neighbours

    def test_single_channel_selects_its_block(self):
        # Channel 44 is the third primary of the 5210 block, channel 9 the third of 5985.
        self.assertEqual(monitor_hop_plan(5, 44, CHANNELS), [(5220, 5210, 80, 2)])
        self.assertEqual(monitor_hop_plan(6, 9, CHANNELS), [(5995, 5985, 80, 2)])
        self.assertEqual(monitor_hop_plan(2, 6, CHANNELS), [(2437, 2437, 20, 0)])
        self.assertEqual(monitor_hop_plan(5, 149, CHANNELS), [])

    def test_a_disabled_edge_is_left_out_of_the_chandef(self):
        # cfg80211 rejects an 80 MHz chandef that includes a disabled primary,
        # so the old "tune 80 anyway, just not at the low edge" plan dropped
        # every remaining channel in the block.
        low_missing = ((5, 40, 5200), (5, 44, 5220), (5, 48, 5240))
        self.assertEqual(monitor_hop_plan(5, 0, low_missing),
                         [(5200, 5200, 20, 0), (5230, 5230, 40, 0)])
        self.assertEqual(monitor_hop_plan(5, 40, low_missing), [(5200, 5200, 20, 0)])
        self.assertEqual(monitor_hop_plan(5, 44, low_missing), [(5220, 5230, 40, 0)])
        self.assertEqual(monitor_hop_plan(5, 48, low_missing), [(5240, 5230, 40, 1)])
        # This card: channel 177 is disabled, 165/169/173 are not.
        high_missing = ((5, 165, 5825), (5, 169, 5845), (5, 173, 5865))
        self.assertEqual(monitor_hop_plan(5, 0, high_missing),
                         [(5835, 5835, 40, 0), (5865, 5865, 20, 0)])
        self.assertEqual(monitor_hop_plan(5, 165, high_missing), [(5825, 5835, 40, 0)])
        self.assertEqual(monitor_hop_plan(5, 169, high_missing), [(5845, 5835, 40, 1)])
        self.assertEqual(monitor_hop_plan(5, 173, high_missing), [(5865, 5865, 20, 0)])
        partial_6 = ((6, 1, 5955), (6, 5, 5975), (6, 9, 5995))
        self.assertEqual(monitor_hop_plan(6, 0, partial_6),
                         [(5965, 5965, 40, 0), (5995, 5995, 20, 0)])

    def test_a_reported_plan_does_not_invent_a_missing_band(self):
        five_only = tuple(entry for entry in CHANNELS if entry[0] == 5)
        plan = monitor_hop_plan(0, 0, five_only)
        self.assertTrue(plan)
        self.assertTrue(all(5000 < entry[1] < 5925 for entry in plan))
        self.assertEqual(monitor_hop_plan(2, 0, five_only), [])
        self.assertIn((2412, 2412, 20, 0), monitor_hop_plan())   # no phy list: standard plan

    def test_listen_label_names_a_six_ghz_block_by_its_primaries(self):
        self.assertEqual(listen_label(0), "starting")
        self.assertEqual(listen_label(5500), "ch 100 (5500 MHz)")
        self.assertEqual(listen_label(5210), "ch 42 (5210 MHz)")
        self.assertEqual(listen_label(5985), "ch 1-13 (5985 MHz block)")
        self.assertEqual(listen_label(5965), "ch 1-5 (5965 MHz block)")


def radiotap_two_chains(mhz=5500, signals=(-80, -81, -84)):
    """Combined level, then one level+antenna per receive chain (as mt76 emits)."""
    words = [(1 << 1) | (1 << 3) | (1 << 5) | (1 << 29) | (1 << 31),
             (1 << 5) | (1 << 11) | (1 << 29) | (1 << 31),
             (1 << 5) | (1 << 11)]
    body = struct.pack("<BB", 0, 0) + struct.pack("<HH", mhz, 0x0140) + struct.pack("<b", signals[0])
    body += struct.pack("<bB", signals[1], 0) + struct.pack("<bB", signals[2], 1)
    return struct.pack("<BBH", 0, 0, 4 + 12 + len(body)) + b"".join(
        struct.pack("<I", word) for word in words) + body


class RadiotapChainTests(unittest.TestCase):
    def test_per_chain_levels_are_reported_beside_the_combined_level(self):
        fields, length = dot11.parse_radiotap(radiotap_two_chains())
        self.assertEqual((fields["signal"], fields["antennas"]), (-80, (-81, -84)))
        obs = dot11.Observatory()
        ap = bytes.fromhex("02aabbcc0001")
        body = struct.pack("<QHH", 1, 100, 1) + bytes([0, 4]) + b"lab" + bytes([1, 1, 0x8c, 3, 1, 100])
        frame = struct.pack("<HH", 8 << 4, 0) + b"\xff" * 6 + ap + ap + b"\0\0" + body
        obs.packet(radiotap_two_chains() + frame, 1.0)
        rows, details, _ = obs.publish()
        self.assertEqual(details[rows[0][:2]]["antennas"], (-81, -84))
        text = "\n".join("%s %s" % row for row in dot11.network_lines(rows[0], details[rows[0][:2]], (), 2.0))
        self.assertIn("chains -81/-84 dBm", text)


class MonitorRadioDouble:
    profile = AC1200_MONITOR_PROFILE
    bytes_in = 0
    port_name = "wlan1"
    channels = CHANNELS

    def __init__(self):
        self.info = DeviceInfo(family="AC1200 MT7921", fwopt="monitor", caps={"HOG", "MONITOR"})
        self.tune_wifi = Mock()
        self.survey = Mock(side_effect=AssertionError("monitor receiver must not scan"))
        self.close = Mock()

    def open(self):
        return self.info

    def temperature(self):
        return None

    def hog_status(self):
        return {"interface": "wlan1", "scan_type": "monitor (continuous hop, passive listen only)"}


class MonitorEngineTests(unittest.TestCase):
    def test_hop_round_tunes_wide_blocks_and_holds_six_ghz(self):
        radio = MonitorRadioDouble()
        state = State(profile=AC1200_MONITOR_PROFILE, mode="WIFI")
        state.survey_dwell_ms = 20
        engine = Engine(lambda: radio, state, threading.Lock())
        engine._connect()
        self.assertTrue(state.connected)
        engine._wifi_hop_round()
        radio.tune_wifi.assert_called_once_with(2412, 20, 0)
        self.assertEqual(state.wifi_channel_mhz, 2412)
        self.assertIn("hopping", state.survey_scope)
        self.assertIn("tunings", state.survey_scope)
        self.assertIn("per tuning", state.survey_scope)
        self.assertFalse(state.survey_requested)
        self.assertFalse(engine._apply("mode", ("WIFI",)))   # already listening: not a scan
        self.assertFalse(state.survey_requested)
        self.assertTrue(engine._apply("wifi_select", (5995,)))
        self.assertEqual((state.survey_band, state.survey_channel), (6, 9))
        engine._wifi_hop_round()
        self.assertEqual(radio.tune_wifi.call_args_list[-1].args, (5985, 80, 2))
        self.assertEqual(state.wifi_channel_mhz, 5995)
        self.assertIn("holding", state.survey_scope)
        self.assertTrue(engine._apply("wifi_select", (0,)))
        self.assertEqual((state.survey_band, state.survey_channel), (0, 0))
        radio.survey.assert_not_called()

    def test_served_engine_listens_without_ever_scanning(self):
        radio = MonitorRadioDouble()
        state = State(profile=AC1200_MONITOR_PROFILE, mode="WIFI")
        state.survey_dwell_ms = 20
        engine = Engine(lambda: radio, state, threading.Lock())
        engine.start()
        try:
            deadline = time.monotonic() + 3
            while not radio.tune_wifi.call_count and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreater(radio.tune_wifi.call_count, 0)
            self.assertTrue(state.survey_running)
        finally:
            engine.post("quit")
            engine.join(3)
        self.assertFalse(engine.is_alive())
        radio.survey.assert_not_called()
        radio.close.assert_called_once()

    def test_quit_stops_the_reader_before_restoring_the_interface(self):
        events = []

        class Radio:
            profile = AC1200_MONITOR_PROFILE
            restores_interface = True
            bytes_in = 0
            port_name = "wlan1"
            channels = CHANNELS

            def open(self):
                events.append("open")
                return DeviceInfo(family="AC1200 MT7921", caps={"HOG", "MONITOR"})

            def close(self):
                events.append("close")

            def temperature(self):
                return None

            def tune_wifi(self, centre, width=80, primary=0):
                events.append("tune")

            def hog_status(self):
                return {}

        class Reader:
            ident = 1
            observatory = None

            def start(self):
                events.append("reader-start")

            def stop(self):
                events.append("reader-stop")

            def join(self, timeout=None):
                events.append("reader-join")

            def is_alive(self):
                return False

        state = State(profile=AC1200_MONITOR_PROFILE, mode="WIFI")
        state.survey_dwell_ms = 20
        engine = Engine(lambda: Radio(), state, threading.Lock())
        engine.configure_observers(monitor=lambda state, lock: Reader())
        engine.start()
        try:
            deadline = time.monotonic() + 3
            while "reader-start" not in events and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertIn("open", events)
            self.assertLess(events.index("open"), events.index("reader-start"))
        finally:
            engine.post("quit")
            engine.join(3)
        self.assertFalse(engine.is_alive())
        self.assertLess(events.index("reader-stop"), events.index("close"))
        self.assertLess(events.index("reader-stop"), events.index("reader-join"))


class MonitorViewTests(unittest.TestCase):
    def app(self, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = AC1200_MONITOR_PROFILE
        configure_start(s, AC1200_MONITOR_PROFILE.default_band, "WIFI")
        s.connected = True
        s.aps = [("02:aa:bb:cc:00:01", 5500, -52.0, 80, "hangar")]
        s.survey_time = time.time()
        s.wifi_monitor = {"running": True, "source": "dumpcap", "frames": 900, "rate": 42.0, "error": ""}
        s.wifi_channel_mhz = 5500
        s.survey_running = True
        s.survey_scope = "2.4, 5 and 6 GHz, hopping 20 channels; 120 ms per channel"
        return app

    def test_live_table_stations_tab_and_hold_copy(self):
        app = self.app()
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("LISTENING on ch 100 (5500 MHz)", text)
        self.assertIn("hangar", text)
        app._wifi_view = "networks"
        app._wifi_toggle_view()
        self.assertEqual(app._wifi_view, "stations")
        app.state.survey_channel = 100
        app._scan_selected_wifi()                       # t while held: resume hopping
        self.assertEqual(app.state.survey_channel, 100)  # queued, applied by the engine thread

    def test_monitor_diagnostics_show_chains_and_dwell(self):
        app = self.app()
        app.state.radio_status = {"interface": "wlan1", "phy": "phy3", "driver": "mt7921u",
                                  "usb_id": "0e8d:7961", "bands": "2.4/5/6 GHz", "channels": 67,
                                  "scan_type": "monitor (continuous hop, passive listen only)",
                                  "antennas": 2}
        app.state.radio_status_time = time.time()
        app.handle_key("i")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("Receive chains: 2", text)
        self.assertIn("Dwell: hog times each tuning itself", text)
        self.assertIn("Stations come from received frames", text)
        self.assertIn("Bluetooth: passive scan starts with this listen", text)

    def test_six_ghz_hop_names_the_block(self):
        app = self.app()
        app.state.wifi_channel_mhz = 5985
        app.draw()
        self.assertIn("LISTENING on ch 1-13 (5985 MHz block)", app.scr.dump_text())

    def test_listen_line_keeps_the_channel_and_drops_later_clauses(self):
        from hog.workspace_views import fit_listen
        full = "LISTENING on ch 1-13 (5985 MHz block) - 2.4, 5 and 6 GHz, hopping 20 channels; 120 ms per channel"
        self.assertEqual(fit_listen(full, 200), full)
        self.assertEqual(fit_listen(full, 60),
                         "LISTENING on ch 1-13 (5985 MHz block) - 2.4, 5 and 6 GHz")
        self.assertEqual(fit_listen(full, 40), "LISTENING on ch 1-13 (5985 MHz block)")
        self.assertEqual(fit_listen(full, 24), "LISTENING on ch 1-13")
        app = self.app((48, 18))
        app.state.wifi_channel_mhz = 5985
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("LISTENING on ch 1-13 (5985 MHz block)", text)
        self.assertNotIn("120 ms", text)
        self.assertNotIn("- 2.4", text)
        self.assertTrue(all(len(line) <= 48 for line in text.splitlines()))

    def test_summary_shows_chains_and_the_last_frame_on_a_24_line_terminal(self):
        app = self.app((80, 24))
        now = time.time()
        app.state.wifi_details = {("02:aa:bb:cc:00:01", 5500): {
            "security": "WPA2", "antennas": (-49, -55), "phy": "Wi-Fi 6", "last": now,
            "stations": 4, "utilisation": 20, "country": "PL", "uptime_s": 172800,
            "source": "monitor"}}
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("chains -49/-55 dBm", text)
        self.assertIn("last frame Wi-Fi 6", text)
        self.assertIn("heard 0s ago", text)
        app.state.wifi_clients = {"0c:11:22:33:44:55": {
            "mac": "0c:11:22:33:44:55", "bssid": "02:aa:bb:cc:00:01", "signal": -60.0,
            "first": now - 30, "last": now, "frames": 12, "sent": 7, "probes": ("home-net",),
            "mhz": 5500, "heard": True, "local": False, "vendor": "Acme",
            "antennas": (-58, -67), "phy": "Wi-Fi 6", "rate": 286.8, "width": 80}}
        app.handle_key("TAB")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("chains -58/-67 dBm", text)
        self.assertIn("last frame Wi-Fi 6, 80 MHz, 286.8 Mb/s", text)
        self.assertNotIn("t holds", text)               # the key bar names the control, once
        bar = text.splitlines()[-1]
        self.assertIn("t hold", bar)
        self.assertIn("Tab handshakes", bar)
        self.assertNotIn("W list", text)
        self.assertNotIn("Tab stations", bar)

    def test_key_bar_names_the_next_hold_action_and_the_status_says_what_is_happening(self):
        app = self.app()
        app.draw()
        self.assertIn("t hold", app.scr.dump_text().splitlines()[-1])
        self.assertNotIn("W list", app.scr.dump_text())
        app.state.survey_channel = 100
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("t resume", text.splitlines()[-1])
        self.assertIn("HOLDING ch 100 (5500 MHz) - the hop is stopped", text)
        self.assertNotIn("t resumes", "\n".join(text.splitlines()[:-1]))
        # Neither a scan key nor the list of the table itself exists while it listens.
        context = actions.Snapshot(AC1200_MONITOR_PROFILE, mode="WIFI")
        for key in ("r", "U", "W"):
            self.assertIsNone(actions.resolve(context, key), key)
        app.handle_key("5")                 # the mode key of the view already shown
        self.assertTrue(app.engine.cmds.empty())

    def test_scope_panel_describes_a_listen(self):
        app = self.app()
        app.handle_key("S")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("WI-FI LISTEN SCOPE", text)
        self.assertIn("Enter listen", text)
        self.assertNotIn("Enter scan", text)
        self.assertNotIn("Start survey", text)


class MonitorLaunchTests(unittest.TestCase):
    def test_monitor_selects_monitor_profile_and_radio(self):
        app = Mock(state=State())
        with patch("hog.app.App", return_value=app) as make, \
                patch("hog.aiov2.device_count", return_value=1), \
                patch("hog.proto.find_port", return_value=None), \
                patch("hog.ac1200.find_interface", return_value="wlan1"), \
                patch("hog.ac1200.AC1200MonitorRadio") as radio:
            from hog.__main__ import main
            self.assertEqual(main(["--frames", "1", "--monitor"]), 0)
            make.call_args.args[0]()                    # the app's radio factory
        self.assertIs(app.state.profile, AC1200_MONITOR_PROFILE)
        self.assertEqual(app.state.mode, "WIFI")
        radio.assert_called_once_with(interface="wlan1")

    def test_monitor_conflicts_fail_before_app_creation(self):
        import contextlib
        import io
        from hog.__main__ import main
        for args in (["--radio", "aiov2", "--monitor"], ["--radio", "mediatek", "--monitor"],
                     ["--monitor", "--survey"], ["--monitor", "--demo"], ["--monitor", "--port", "/dev/ttyACM0"]):
            with self.subTest(args=args), patch("hog.app.App") as make, \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    main(["--frames", "1", *args])
                self.assertEqual(result.exception.code, 2)
                make.assert_not_called()


if __name__ == "__main__":
    unittest.main()
