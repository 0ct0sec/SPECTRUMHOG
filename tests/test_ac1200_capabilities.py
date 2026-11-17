# SPDX-License-Identifier: GPL-3.0-or-later
"""What the AC1200 gives beyond frames: its temperature, the chip's busy counter,
checksum failures, and the networks a beacon names without sending them."""
import struct
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import Mock, patch

from hog import bluetooth, dot11, remoteid
from hog.ac1200 import (AC1200MonitorRadio, AC1200Radio, BUSY_STALE_S, TEMPERATURE_PERIOD_S, _CommandError,
                       busy_share, busy_summary, busy_text, chip_temperature, credit_busy, list_devices,
                       parse_channel_time)
from hog.app import App
from hog.engine import Engine, State, configure_start
from hog.proto import DeviceInfo, HogError
from hog.radios import AC1200_MONITOR_PROFILE
from hog.wifi_monitor import bad_checksum_text

from tests.test_ac1200_monitor import CHANNELS, FakeSystem
from tests.test_ac1200_workspace import (ad, basic_id, beacon_body, element, legacy_report, location, management,
                                         radiotap)

AP = bytes.fromhex("02aabbcc0010")
BROADCAST = b"\xff" * 6

SURVEY = """Survey data from wlan1
\tfrequency:\t\t\t5500 MHz
\tchannel active time:\t\t0 ms
\tchannel busy time:\t\t0 ms
\tchannel receive time:\t\t0 ms
\tchannel transmit time:\t\t0 ms
Survey data from wlan1
\tfrequency:\t\t\t5955 MHz
\tchannel active time:\t\t%d ms
\tchannel busy time:\t\t%d ms
\tchannel receive time:\t\t1373 ms
\tchannel transmit time:\t\t452 ms
"""


class SysfsCard(unittest.TestCase):
    """A fake /sys/class/net with one AC1200 whose PHY may carry a hwmon sensor."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.net = self.root / "net"
        self.net.mkdir()
        patcher = patch("hog.ac1200.SYS_NET", self.net)
        patcher.start()
        self.addCleanup(patcher.stop)
        usb = self.root / "wlan1-usb"
        usb.mkdir()
        (usb / "uevent").write_text("PRODUCT=e8d/7961/100\nDRIVER=mt7921u\n")
        (usb / "driver").symlink_to(self.root / "drivers" / "mt7921u")
        self.phy = self.root / "phy3"
        self.phy.mkdir()
        self.path = self.net / "wlan1"
        self.path.mkdir()
        (self.path / "device").symlink_to(usb)
        (self.path / "phy80211").symlink_to(self.phy)
        (self.path / "flags").write_text("0x1003\n")
        (self.path / "type").write_text("1\n")

    def sensor(self, text):
        (self.phy / "hwmon5").mkdir(exist_ok=True)
        (self.phy / "hwmon5" / "temp1_input").write_text(text)


class TemperatureTests(SysfsCard):
    def test_the_drivers_sensor_is_read_in_degrees(self):
        self.assertIsNone(chip_temperature(self.path))              # no sensor registered
        self.sensor("58000\n")
        self.assertEqual(chip_temperature(self.path), 58.0)
        for text in ("", "warm\n", "999000\n", "-90000\n"):
            with self.subTest(text=text):
                self.sensor(text)
                self.assertIsNone(chip_temperature(self.path))

    def test_the_chip_is_asked_once_per_period_and_only_while_open(self):
        self.sensor("58000\n")
        radio = AC1200Radio("wlan1")
        radio.device = list_devices()[0]
        self.assertIsNone(radio.temperature())                      # not open: nothing is read
        radio._opened = True
        with patch("hog.ac1200.time.monotonic", return_value=100.0):
            self.assertEqual(radio.temperature(), 58.0)
        self.sensor("61000\n")
        with patch("hog.ac1200.time.monotonic", return_value=100.0 + TEMPERATURE_PERIOD_S - 0.1):
            self.assertEqual(radio.temperature(), 58.0)             # the companion's 2 s device check
        with patch("hog.ac1200.time.monotonic", return_value=100.0 + TEMPERATURE_PERIOD_S):
            self.assertEqual(radio.temperature(), 61.0)
            self.assertEqual(radio.hog_status()["temperature_c"], 61.0)

    def test_a_scanning_client_leaves_the_sensor_alone_while_the_interface_is_a_monitor(self):
        self.sensor("58000\n")
        radio = AC1200Radio("wlan1")
        radio.device = list_devices()[0]
        radio._opened = True
        (self.path / "type").write_text("803\n")        # radiotap: another receiver's monitor
        self.assertIsNone(radio.temperature())
        (self.path / "type").unlink()
        radio._temperature = (None, None)
        self.assertIsNone(radio.temperature())
        monitor = AC1200MonitorRadio("wlan1", runner=lambda command: "")
        monitor.device = radio.device
        monitor._opened = True
        self.assertEqual(monitor.temperature(), 58.0)   # the stock monitor owns the interface it switched

    def test_the_companions_device_check_never_asks_the_chip(self):
        from hog.wifi_worker import WiFiWorker
        self.sensor("58000\n")
        radio = AC1200Radio("wlan1")
        radio.device = list_devices()[0]
        radio._opened = True
        with patch("hog.ac1200.chip_temperature", side_effect=AssertionError("the chip was asked")):
            radio.present()
        (self.path / "phy80211").unlink()
        (self.path / "phy80211").symlink_to(self.root / "phy4")
        with self.assertRaisesRegex(OSError, "disappeared or changed"):
            radio.present()

    def test_the_worker_uses_the_quiet_check_and_still_notices_a_lost_card(self):
        import collections
        from types import SimpleNamespace
        from hog.wifi_worker import WiFiWorker

        class Radio:
            port_name = "wlan1"
            channels = ((2, 1, 2412),)

            def __init__(self):
                self.cancelled = lambda: False
                self.info = DeviceInfo(family="AC1200", caps={"WIFI_SCAN"})
                self.open = Mock(return_value=self.info)
                self.close = Mock()
                self.present = Mock()
                self.temperature = Mock(side_effect=AssertionError("the health check asked the chip"))
                self.hog_status = Mock(return_value={"interface": "wlan1"})
                self.survey = Mock(return_value={"aps": []})

        state = SimpleNamespace(
            wifi_enabled=True, wifi_connected=False, wifi_device="", wifi_error="", wifi_status={},
            wifi_status_time=0.0, wifi_channels=(), wifi_caps=frozenset(), aps=[], survey_time=0.0,
            survey_scope="", survey_running=False, survey_band=0, survey_channel=0, survey_dwell_ms=120,
            wifi_details={}, log=collections.deque(maxlen=50))
        radio = Radio()
        worker = WiFiWorker(lambda: radio, state, threading.Lock())     # a --survey companion stays open
        worker.retry_s, worker.health_period_s = 0.02, 0.02

        def until(condition, seconds=1.5):
            end = time.monotonic() + seconds
            while not condition() and time.monotonic() < end:
                time.sleep(0.005)
            self.assertTrue(condition())

        worker.start()
        try:
            until(lambda: radio.present.call_count >= 3)
            radio.temperature.assert_not_called()
            self.assertEqual(state.wifi_error, "")
            radio.present.side_effect = OSError("AC1200 interface disappeared or changed; reconnect required")
            until(lambda: "disappeared" in state.wifi_error or not state.wifi_connected)
        finally:
            worker.post("quit")
            worker.join(2)
        self.assertFalse(worker.is_alive())

    def test_a_card_that_went_away_is_still_a_lost_device_not_a_missing_reading(self):
        self.sensor("58000\n")
        radio = AC1200Radio("wlan1")
        radio.device = list_devices()[0]
        radio._opened = True
        (self.path / "phy80211").unlink()
        (self.path / "phy80211").symlink_to(self.root / "phy4")
        with self.assertRaisesRegex(OSError, "disappeared or changed"):
            radio.temperature()


class BusyCounterTests(unittest.TestCase):
    def test_survey_times_are_summed_whichever_row_holds_them(self):
        self.assertEqual(parse_channel_time(SURVEY % (419341, 163)), (419341, 163))
        self.assertIsNone(parse_channel_time(""))
        self.assertIsNone(parse_channel_time("Survey data from wlan1\n\tfrequency:\t\t\t5500 MHz\n"))
        self.assertEqual(parse_channel_time("\tchannel active time:\t\t12 ms\n\tnoise:\t\t\t-92 dBm\n"), (12, 0))

    def test_a_share_describes_recent_visits_to_the_tuning_that_covers_a_channel(self):
        table = credit_busy({}, 5530, 80, 140, 7, 100.0)
        self.assertEqual(busy_share(table, 5500, 100.0), (0.05, 5530, 80))
        self.assertEqual(busy_share(table, 5560, 100.0), (0.05, 5530, 80))
        self.assertIsNone(busy_share(table, 5580, 100.0))            # outside the block
        self.assertIsNone(busy_share(table, 5500, 100.0 + BUSY_STALE_S + 1))
        table = credit_busy(table, 5530, 80, 140, 70, 101.0)         # the newer visit weighs more
        share = busy_share(table, 5500, 101.0)[0]
        self.assertAlmostEqual(share, (7 * 0.8 + 70) / (140 * 0.8 + 140))
        self.assertEqual(table[(5530, 80)]["visits"], 2)

    def test_too_little_listening_and_an_unmoved_two_point_four_counter_say_nothing(self):
        self.assertIsNone(busy_share(credit_busy({}, 5210, 80, 60, 3, 1.0), 5180, 1.0))
        quiet = credit_busy({}, 2437, 20, 400, 0, 1.0)
        self.assertIsNone(busy_share(quiet, 2437, 1.0))              # zero there means not counted
        self.assertEqual(busy_share(credit_busy({}, 6145, 80, 400, 0, 1.0), 6115, 1.0), (0.0, 6145, 80))
        moved = credit_busy(quiet, 2437, 20, 400, 40, 2.0)
        self.assertAlmostEqual(busy_share(moved, 2437, 2.0)[0], 40 / 720)

    def test_tunings_the_hop_left_are_forgotten_and_the_narrowest_cover_wins(self):
        table = credit_busy({}, 5530, 80, 200, 20, 1.0)
        table = credit_busy(table, 5210, 80, 200, 2, 2.0 + BUSY_STALE_S)
        self.assertEqual(sorted(table), [(5210, 80)])
        both = credit_busy(credit_busy({}, 5190, 40, 200, 100, 1.0), 5210, 80, 200, 2, 1.0)
        self.assertEqual(busy_share(both, 5180, 1.0), (0.5, 5190, 40))

    def test_text_keeps_a_decimal_below_ten_percent(self):
        self.assertEqual(busy_text((0.0712, 5530, 80)), "7.1 % busy")
        self.assertEqual(busy_text((0.578, 5530, 80)), "58 % busy")
        self.assertEqual(busy_text((0.0, 6145, 80)), "0.0 % busy")
        self.assertEqual(busy_text(None), "")
        table = credit_busy(credit_busy({}, 5530, 80, 200, 116, 1.0), 5210, 80, 200, 3, 1.0)
        table = credit_busy(table, 2437, 20, 200, 0, 1.0)
        summary = busy_summary(table, 1.0)
        self.assertTrue(summary.startswith("5530 MHz 58 %, 5210 MHz 1.5 %"))
        self.assertNotIn("2437", summary)
        self.assertIn("does not count on 2.4 GHz", summary)
        self.assertEqual(busy_summary({}, 1.0), "")

    def monitor_radio(self, system):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for target, value in (("hog.ac1200.SYS_NET", Path(temp.name) / "net"),):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        from hog.ac1200 import WiFiDevice
        for target, value in (("hog.ac1200.list_devices",
                               lambda: [WiFiDevice("wlan1", "phy3", "mt7921u", "0e8d:7961")]),
                              ("hog.ac1200._device",
                               lambda path: WiFiDevice("wlan1", "phy3", "mt7921u", "0e8d:7961"))):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("hog.ac1200.shutil.which", return_value="/usr/sbin/tool")
        patcher.start()
        self.addCleanup(patcher.stop)
        (Path(temp.name) / "net" / "wlan1").mkdir(parents=True)
        (Path(temp.name) / "net" / "wlan1" / "flags").write_text("0x1003\n")
        return AC1200MonitorRadio("wlan1", runner=system)

    def test_the_monitor_radio_reads_the_counter_without_changing_anything(self):
        class Survey(FakeSystem):
            def __call__(self, command):
                if command[-2:] == ["survey", "dump"]:
                    self.commands.append(list(command))
                    if self.fail_at == "survey":
                        raise _CommandError("command failed: Device or resource busy (-16)")
                    return SURVEY % (1000, 70)
                return super().__call__(command)

        system = Survey()
        radio = self.monitor_radio(system)
        with self.assertRaisesRegex(HogError, "not open"):
            radio.channel_time()
        radio.open()
        before = len(system.commands)
        self.assertEqual(radio.channel_time(), (1000, 70))
        self.assertEqual(system.commands[before:], [["iw", "dev", "wlan1", "survey", "dump"]])
        system.fail_at = "survey"
        self.assertIsNone(radio.channel_time())                     # a refused read is no value
        system.fail_at = None
        radio.close()


class BusyRadio:
    profile = AC1200_MONITOR_PROFILE
    bytes_in = 0
    port_name = "wlan1"
    channels = CHANNELS

    def __init__(self, totals):
        self.info = DeviceInfo(family="AC1200 MT7921", fwopt="monitor", caps={"HOG", "MONITOR"})
        self.tune_wifi = Mock()
        self.close = Mock()
        self.totals = list(totals)
        self.reads = 0

    def open(self):
        return self.info

    def temperature(self):
        return 58.0

    def hog_status(self):
        return {"interface": "wlan1"}

    def channel_time(self):
        self.reads += 1
        value = self.totals.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class BusyEngineTests(unittest.TestCase):
    def engine(self, totals):
        radio = BusyRadio(totals)
        state = State(profile=AC1200_MONITOR_PROFILE, mode="WIFI")
        state.survey_dwell_ms = 20
        engine = Engine(lambda: radio, state, threading.Lock())
        engine._connect()
        return engine, radio, state

    def test_each_dwell_is_credited_to_the_tuning_it_listened_on(self):
        engine, radio, state = self.engine([(1000, 10), (1050, 14), (1100, 39), (1150, 39)])
        self.assertEqual(state.temperature, 58.0)
        state.survey_band = 5
        engine._wifi_hop_round()                    # the first read only sets the mark
        self.assertEqual(state.wifi_busy, {})
        engine._wifi_hop_round()
        engine._wifi_hop_round()
        tuned = [call.args[:2] for call in radio.tune_wifi.call_args_list]
        self.assertEqual(tuned, [(5210, 80), (5500, 20), (5210, 80)])
        self.assertEqual({key: (entry["active_ms"], entry["busy_ms"]) for key, entry in state.wifi_busy.items()},
                         {(5500, 20): (50, 4), (5210, 80): (50, 25)})

    def test_an_interval_that_is_not_one_dwell_is_dropped(self):
        engine, radio, state = self.engine([(1000, 10), (9000, 500), (9050, 505), (40, 1), (90, 3),
                                            HogError("busy"), (190, 9), "nonsense", (290, 9)])
        state.survey_band, state.survey_channel = 5, 100
        for _ in range(3):
            engine._wifi_hop_round()                # a long gap, then one clean dwell
        self.assertEqual(state.wifi_busy[(5500, 20)]["visits"], 1)
        self.assertEqual(state.wifi_busy[(5500, 20)]["busy_ms"], 5)
        engine._wifi_hop_round()                    # counters restarted with the card: no credit
        self.assertEqual(state.wifi_busy[(5500, 20)]["visits"], 1)
        engine._wifi_hop_round()
        self.assertEqual(state.wifi_busy[(5500, 20)]["visits"], 2)
        for _ in range(4):                          # a failed read and a wrong answer break the chain
            engine._wifi_hop_round()
        self.assertEqual(state.wifi_busy[(5500, 20)]["visits"], 2)

    def test_a_pause_or_a_new_scope_forgets_the_mark_and_leaving_clears_the_table(self):
        engine, radio, state = self.engine([(1000, 10), (1050, 14), (5000, 14), (5050, 20)])
        state.survey_band, state.survey_channel = 5, 100
        engine._wifi_hop_round()
        engine._wifi_hop_round()
        self.assertEqual(state.wifi_busy[(5500, 20)]["visits"], 1)
        state.paused = True
        engine._wifi_hop_round()                    # returns early; nothing read, mark dropped
        self.assertEqual(radio.reads, 2)
        self.assertIsNone(engine._channel_time_mark)
        state.paused = False
        engine._wifi_hop_round()                    # sets a new mark instead of crediting 4 s
        self.assertEqual(state.wifi_busy[(5500, 20)]["visits"], 1)
        engine._wifi_hop_round()
        self.assertEqual(state.wifi_busy[(5500, 20)]["visits"], 2)
        engine._release_monitor()
        self.assertEqual(state.wifi_busy, {})
        self.assertIsNone(engine._channel_time_mark)


def rnr(operating_class, channel, fields, kind=0):
    length = len(fields[0])
    return (bytes([kind | (len(fields) - 1) << 4, length, operating_class, channel]) + b"".join(fields))


class NeighbourReportTests(unittest.TestCase):
    def test_a_six_ghz_sibling_is_read_from_a_five_ghz_beacon(self):
        sibling = bytes.fromhex("02aabbcc0016")
        short = struct.pack("<I", zlib.crc32(b"hangar"))
        full = bytes([0]) + sibling + short + bytes([0x42, 10])           # same name, same device, 5 dBm/MHz
        report = element(201, rnr(131, 37, [full]) + rnr(115, 36, [bytes([0]) + bytes.fromhex("02aabbcc0017")]))
        details = dot11.parse_elements(beacon_body(extra=report)[12:], privacy=True, near_mhz=5500)
        self.assertTrue(details["rnr"])
        self.assertEqual(details["neighbors"], [
            {"mhz": 6135, "channel": 37, "bssid": "02:aa:bb:cc:00:16", "short_ssid": zlib.crc32(b"hangar"),
             "same_ssid": True, "colocated": True, "psd": 5.0},
            {"mhz": 5180, "channel": 36, "bssid": "02:aa:bb:cc:00:17", "short_ssid": None,
             "same_ssid": False, "colocated": False, "psd": None}])
        self.assertEqual(dot11.neighbor_text(details["neighbors"][0]),
                         "6 GHz ch 37 (6135 MHz), 02:aa:bb:cc:00:16, same name, same device, 5 dBm/MHz")
        self.assertEqual(dot11.six_ghz_hint(details), "points to 6 GHz ch 37")
        rows = dict(dot11.network_lines((dot11.mac(AP), 5500, -50.0, 80, "hangar"), details))
        self.assertIn("6 GHz ch 37", rows["Points to"])

    def test_every_field_length_keeps_only_what_it_carries(self):
        address = bytes.fromhex("02aabbcc0020")
        short = struct.pack("<I", 0x1A2B3C4D)
        cases = {1: bytes([0]), 2: bytes([0, 0x02]), 5: bytes([0]) + short, 6: bytes([0]) + short + bytes([0x40]),
                 7: bytes([0]) + address, 8: bytes([0]) + address + bytes([0x02]),
                 9: bytes([0]) + address + bytes([0x40, 0xF6]), 11: bytes([0]) + address + short,
                 12: bytes([0]) + address + short + bytes([0x42]),
                 13: bytes([0]) + address + short + bytes([0x00, 127]),
                 16: bytes([0]) + address + short + bytes([0x40, 0x80]) + bytes(3)}
        seen = {}
        for length, field in cases.items():
            self.assertEqual(len(field), length)
            found = []
            dot11._reduced_neighbors(rnr(134, 15, [field]), found)
            seen[length] = found[0]
            self.assertEqual(found[0]["mhz"], 6025)
        self.assertEqual([length for length, entry in seen.items() if entry["bssid"]], [7, 8, 9, 11, 12, 13, 16])
        self.assertEqual([length for length, entry in seen.items() if entry["short_ssid"] is not None],
                         [5, 6, 11, 12, 13, 16])
        self.assertEqual([length for length, entry in seen.items() if entry["same_ssid"]], [2, 8, 12])
        self.assertEqual([length for length, entry in seen.items() if entry["colocated"]], [6, 9, 12, 16])
        self.assertEqual({length: entry["psd"] for length, entry in seen.items() if entry["psd"] is not None},
                         {9: -5.0})                                  # 127 and -128 are not limits
        self.assertEqual(dot11.neighbor_text(seen[5]), "6 GHz ch 15 (6025 MHz), short SSID 1a2b3c4d")

    def test_unknown_classes_field_types_and_truncation_claim_nothing(self):
        address = bytes([0]) + bytes.fromhex("02aabbcc0021")
        for body in (rnr(180, 2, [address]),                 # 60 GHz class: not named here
                     rnr(131, 37, [address], kind=1),        # a TBTT field type this table does not define
                     rnr(131, 37, [address])[:8],            # set runs past the element
                     bytes([0, 0, 131, 37]), b"\x00\x07\x83"):
            with self.subTest(body=body.hex()):
                found = []
                dot11._reduced_neighbors(body, found)
                self.assertEqual(found, [])
        many = b"".join(rnr(131, 1 + 4 * index, [bytes([0]) + bytes([2, 0, 0, 0, 1, index])]) for index in range(40))
        found = []
        dot11._reduced_neighbors(many, found)
        self.assertEqual(len(found), dot11.MAX_NEIGHBORS)
        details = dot11.parse_elements(element(0, b"x") + element(201, b"\x00"))
        rows = dict(dot11.network_lines((dot11.mac(AP), 5500, -50.0, 80, "x"), details))
        self.assertEqual(rows["Neighbors"], "reduced neighbor report, no entry decoded")

    def test_operating_classes_name_their_band(self):
        self.assertEqual(dot11.operating_class_mhz(81, 6), 2437)
        self.assertEqual(dot11.operating_class_mhz(82, 14), 2484)
        self.assertEqual(dot11.operating_class_mhz(128, 106), 5530)
        self.assertEqual(dot11.operating_class_mhz(131, 1), 5955)
        self.assertEqual(dot11.operating_class_mhz(136, 2), 5935)
        self.assertEqual(dot11.operating_class_mhz(136, 1), 0)
        self.assertEqual(dot11.operating_class_mhz(131, 0), 0)
        self.assertEqual(dot11.operating_class_mhz(12, 6), 0)


def profile(index, ssid, *, capability=0x0011, extra=b""):
    return element(0, element(83, struct.pack("<H", capability)) + element(0, ssid) + element(85, bytes([index]))
                   + extra)


class CarriedNetworkTests(unittest.TestCase):
    RSN_SAE = element(48, b"\x01\x00" + b"\x00\x0f\xac\x04" + b"\x01\x00\x00\x0f\xac\x04"
                      + b"\x01\x00\x00\x0f\xac\x08" + b"\xc0\x00")

    def test_addresses_count_up_in_the_low_bits_only(self):
        base = bytes.fromhex("02aabbcc00fe")
        self.assertEqual(dot11.derived_bssid(base, 3, 1).hex(), "02aabbcc00ff")
        self.assertEqual(dot11.derived_bssid(base, 3, 2).hex(), "02aabbcc00f8")      # wraps inside 3 bits
        self.assertEqual(dot11.derived_bssid(base, 8, 5).hex(), "02aabbcc0003")

    def test_networks_a_beacon_speaks_for_are_listed_with_its_radio(self):
        carried = element(71, bytes([3]) + profile(1, b"guests", capability=0x0001)
                          + profile(2, b"staff", extra=self.RSN_SAE) + profile(3, b""))
        obs = dot11.Observatory()
        obs.packet(radiotap(6135, -48) + management(8, BROADCAST, AP, AP, beacon_body(b"hangar", channel=37,
                                                                                    extra=carried)), 10.0)
        rows, details, _ = obs.publish()
        by_name = {row[4]: row for row in rows}
        self.assertEqual(sorted(by_name), ["", "guests", "hangar", "staff"])
        self.assertEqual({row[0] for row in rows}, {"02:aa:bb:cc:00:10", "02:aa:bb:cc:00:11",
                                                   "02:aa:bb:cc:00:12", "02:aa:bb:cc:00:13"})
        self.assertEqual({row[1:4] for row in rows}, {(6135, -48.0, 80)})   # one radio: one channel, level, width
        guests, staff = details[by_name["guests"][:2]], details[by_name["staff"][:2]]
        hidden = details[by_name[""][:2]]
        self.assertEqual((guests["security"], staff["security"], hidden["security"]), ("Open", "WPA3", "WPA2/3"))
        self.assertTrue(hidden["hidden"])
        self.assertEqual(guests["carried_by"], "02:aa:bb:cc:00:10")
        self.assertEqual((guests["beacons"], guests["frames"], guests["country"]), (0, 1, "PL"))
        self.assertNotIn("carried_by", details[by_name["hangar"][:2]])
        text = "\n".join("%s %s" % row for row in dot11.network_lines(by_name["hangar"],
                                                                      details[by_name["hangar"][:2]]))
        self.assertIn("Also carries 02:aa:bb:cc:00:11  guests  Open", text)
        self.assertIn("02:aa:bb:cc:00:12  staff  WPA3", text)
        self.assertIn("02:aa:bb:cc:00:13  (hidden)", text)
        own = dict(dot11.network_lines(by_name["guests"], guests))
        self.assertEqual(own["Carried by"], "02:aa:bb:cc:00:10 (it sends no beacon of its own)")
        self.assertNotIn("Also carries", own)

    def test_a_station_of_a_carried_network_counts_for_it(self):
        carried = element(71, bytes([2]) + profile(1, b"guests", capability=0x0001))
        obs = dot11.Observatory()
        obs.packet(radiotap(5500, -48) + management(8, BROADCAST, AP, AP, beacon_body(extra=carried)), 10.0)
        guest_ap = bytes.fromhex("02aabbcc0011")
        station = bytes.fromhex("0c1122334455")
        frame = struct.pack("<HH", 0x0108, 0) + guest_ap + station + guest_ap + b"\0\0" + bytes(8)
        obs.packet(radiotap(5500, -60) + frame, 11.0)
        rows, details, stations = obs.publish()
        self.assertEqual(details[("02:aa:bb:cc:00:11", 5500)]["clients"], 1)
        self.assertEqual(stations["0c:11:22:33:44:55"]["bssid"], "02:aa:bb:cc:00:11")

    def test_malformed_sets_add_no_network(self):
        for body in (b"", bytes([0]) + profile(1, b"x"), bytes([9]) + profile(1, b"x"),
                     bytes([3]) + profile(0, b"x"), bytes([3]) + profile(8, b"x"),     # index outside the set
                     bytes([3]) + element(0, element(0, b"x") + element(85, b"\x01")),  # no capability first
                     bytes([3]) + element(0, element(83, b"\x11\x00") + element(85, b"\x01")),   # no name element
                     bytes([3]) + element(221, b"\x00\x11\x22\x33"),
                     bytes([3]) + profile(1, b"x")[:-2]):
            with self.subTest(body=body.hex()):
                found = []
                dot11._nontransmitted(body, found, 5500)
                self.assertEqual(found, [])
        nested = element(71, bytes([3]) + profile(1, b"a", extra=element(71, bytes([3]) + profile(2, b"b"))))
        details = dot11.parse_elements(element(0, b"x") + nested)
        self.assertEqual([item["ssid"] for item in details["mbssid"]], ["a"])
        first = element(71, bytes([8]) + b"".join(profile(index, b"") for index in range(1, 13)))
        second = element(71, bytes([8]) + b"".join(profile(index, b"") for index in range(13, 25)))
        self.assertEqual(len(dot11.parse_elements(element(0, b"x") + first)["mbssid"]), 12)
        self.assertEqual(len(dot11.parse_elements(element(0, b"x") + first + second)["mbssid"]),
                         dot11.MAX_PROFILES)             # one beacon cannot fill the table
        rows = dict(dot11.network_lines((dot11.mac(AP), 5500, -50.0, 80, "x"),
                                        dot11.parse_elements(element(0, b"x") + element(71, b"\x03"))))
        self.assertEqual(rows["Neighbors"], "multiple BSSID set, no profile decoded")


def nan_frame(service_info, *, service=remoteid.NAN_SERVICE_ID, control=0x10, before=b"", extra=b""):
    """Body of a NAN service discovery frame holding one service descriptor."""
    descriptor = service + bytes([1, 0, control]) + before + bytes([len(service_info)]) + service_info
    return remoteid.NAN_HEADER + extra + bytes([0x03]) + struct.pack("<H", len(descriptor)) + descriptor


class NanRemoteIdTests(unittest.TestCase):
    DRONE = bytes.fromhex("0c1122334466")
    CLUSTER = bytes.fromhex("506f9a0100ff")
    GROUP = bytes.fromhex("516f9a010000")
    PACK = bytes([7, 0xF2, 25, 2]) + basic_id(b"NAN-DRONE-1") + location()

    def test_a_drone_broadcasting_in_nan_frames_is_listed_with_its_claim(self):
        obs = dot11.Observatory()
        obs.packet(radiotap(2437, -58) + management(13, self.GROUP, self.DRONE, self.CLUSTER,
                                                    nan_frame(self.PACK)), 20.0)
        rows, details, stations = obs.publish()
        self.assertEqual(rows, [])                       # a broadcast, not a network
        drone = stations["0c:11:22:33:44:66"]
        self.assertEqual((drone["remote_id"]["id"], drone["remote_id"]["status"], drone["bssid"], drone["heard"]),
                         ("NAN-DRONE-1", "airborne", "", True))
        self.assertEqual(drone["signal"], -58)
        text = "\n".join("%s %s" % row for row in dot11.station_lines(drone, (), 21.0))
        self.assertIn("Remote ID broadcast in Wi-Fi NAN frames; what the sender claims", text)
        self.assertIn("RID UAS ID NAN-DRONE-1", text)
        self.assertIn("RID Position 50.06140, 19.93660", text)

    def test_optional_descriptor_fields_are_skipped_by_their_declared_lengths(self):
        other = bytes([0x00]) + struct.pack("<H", 2) + b"\x01\x02"            # an attribute before the descriptor
        for control, before in ((0x10, b""), (0x50, b"\x00\x01"), (0x14, b"\x02\xaa\xbb"),
                                (0x1C, b"\x01\xaa\x03\x01\x02\x03"), (0x5C, b"\x00\x01\x00\x00")):
            with self.subTest(control=control):
                found = remoteid.from_wifi_nan(nan_frame(self.PACK, control=control, before=before, extra=other))
                self.assertEqual(found.get("id"), "NAN-DRONE-1")

    def test_other_services_and_malformed_frames_claim_nothing(self):
        good = nan_frame(self.PACK)
        for body in (b"", good[:5], b"\x04\x09\x50\x6f\x9a\x12" + good[6:],        # not a discovery frame
                     nan_frame(self.PACK, service=bytes(6)),                         # another NAN service
                     nan_frame(self.PACK, control=0x00),                             # no service info present
                     nan_frame(self.PACK, control=0x14, before=b"\xff"),             # filter longer than the frame
                     nan_frame(self.PACK[:3]), nan_frame(bytes([7, 0x02, 25, 1]) + basic_id()),
                     nan_frame(bytes([7, 0xF2, 24, 1]) + basic_id()), good[:-30] + b"", good[:20]):
            with self.subTest(body=body.hex()[:40]):
                self.assertEqual(remoteid.from_wifi_nan(body).get("id"), None)
        obs = dot11.Observatory()
        obs.packet(radiotap(2437, -58) + management(13, self.GROUP, self.DRONE, self.CLUSTER,
                                                    nan_frame(self.PACK, service=bytes(6))), 20.0)
        self.assertEqual(obs.publish()[2], {})           # an ordinary NAN device is not listed as a drone

    def test_the_stations_view_names_the_broadcast(self):
        from hog.workspace_views import station_summary
        obs = dot11.Observatory()
        obs.packet(radiotap(2437, -58) + management(13, self.GROUP, self.DRONE, self.CLUSTER,
                                                    nan_frame(self.PACK)), 20.0)
        drone = obs.publish()[2]["0c:11:22:33:44:66"]
        head, _ = station_summary(drone, {}, 21.0)
        self.assertEqual(head[0], "Remote ID NAN-DRONE-1 multirotor airborne 42 m")
        self.assertNotIn("no network", head)
        app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = AC1200_MONITOR_PROFILE
        configure_start(s, AC1200_MONITOR_PROFILE.default_band, "WIFI")
        s.connected = True
        s.wifi_monitor = {"running": True, "source": "dumpcap", "frames": 1, "rate": 1.0, "error": ""}
        s.wifi_clients = {"0c:11:22:33:44:66": {**drone, "last": time.time()}}
        app._wifi_view = "stations"
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("Remote ID", text)
        self.assertIn("NAN-DRONE-1", text)


class ChecksumTests(unittest.TestCase):
    def test_failed_checksums_are_counted_apart_from_other_drops(self):
        obs = dot11.Observatory()
        good = management(8, BROADCAST, AP, AP, beacon_body())
        obs.packet(radiotap(5500, -50, flags=0x40) + good, 1.0)
        obs.packet(radiotap(5500, -50, flags=0x40) + good[:9], 1.0)
        obs.packet(radiotap(5500, -50) + good[:12], 1.0)                # truncated: dropped, not a bad checksum
        obs.packet(radiotap(5500, -50) + good, 1.0)
        self.assertEqual((obs.frames, obs.dropped, obs.bad_fcs), (1, 3, 2))

    def test_panel_text_gives_the_share_of_everything_delivered(self):
        self.assertEqual(bad_checksum_text({"frames": 1362, "bad_fcs": 392}), ", 392 failed their checksum (22 %)")
        self.assertEqual(bad_checksum_text({"frames": 0, "bad_fcs": 3}), ", 3 failed their checksum (100 %)")
        self.assertEqual(bad_checksum_text({"frames": 900, "bad_fcs": 0}), "")
        self.assertEqual(bad_checksum_text({"frames": 900}), "")


def set_report(address="c0:00:00:00:00:02", data=b"", *, event=0x00, phy=(1, 2), sid=2, interval=0,
               direct=None, rssi=-70):
    """An extended advertising report with its set, PHYs, periodic interval and directed address."""
    raw = bytes(int(part, 16) for part in address.split(":"))[::-1]
    target = bytes(int(part, 16) for part in direct.split(":"))[::-1] if direct else bytes(6)
    body = (bytes([0x0D, 1]) + struct.pack("<HB", event | (4 if direct else 0), 1) + raw
            + bytes([phy[0], phy[1], sid]) + struct.pack("<bb", 127, rssi) + struct.pack("<H", interval)
            + bytes([1 if direct else 0]) + target + bytes([len(data)]) + data)
    return bytes([0x04, 0x3E, len(body)]) + body


class BluetoothCapabilityTests(unittest.TestCase):
    def test_an_extended_report_keeps_its_set_phys_train_and_target(self):
        report, = bluetooth.parse_reports(set_report(phy=(3, 2), sid=5, interval=80,
                                                     direct="aa:bb:cc:dd:ee:01"))
        self.assertEqual((report["primary_phy"], report["secondary_phy"], report["sid"], report["periodic_ms"],
                          report["directed_to"], report["phy"]),
                         ("Coded", "2M", 5, 100.0, "aa:bb:cc:dd:ee:01", "2M"))
        report, = bluetooth.parse_reports(set_report(phy=(1, 0), sid=0xFF, interval=0))
        self.assertEqual((report["primary_phy"], report["secondary_phy"], report["sid"], report["periodic_ms"],
                          report["directed_to"]), ("1M", "", None, None, ""))
        report, = bluetooth.parse_reports(set_report(sid=3, interval=5))          # below the allowed range
        self.assertIsNone(report["periodic_ms"])
        legacy, = bluetooth.parse_reports(set_report(event=0x13, sid=9, interval=80))
        self.assertEqual((legacy["sid"], legacy["periodic_ms"], legacy["primary_phy"]), (None, None, "1M"))
        old, = bluetooth.parse_reports(legacy_report())
        self.assertNotIn("sid", old)                    # the legacy subevent has no such fields

    def test_the_device_panel_names_the_train_without_claiming_to_follow_it(self):
        devices = {}
        for packet in (set_report(sid=1, interval=0), set_report(sid=2, interval=80, phy=(1, 2))):
            report, = bluetooth.parse_reports(packet)
            entry = bluetooth.observe(devices, report, 10.0)
        report, = bluetooth.parse_reports(set_report(sid=1, interval=0))        # another set of the same address
        entry = bluetooth.observe(devices, report, 11.0)
        self.assertEqual((entry["periodic_ms"], entry["periodic_sid"], entry["sid"]), (100.0, 2, 1))
        rows = dict(bluetooth.detail_lines(entry, 11.0))
        self.assertEqual(rows["PDU"], "ADV_EXT on 1M, data on 2M, not connectable, set 1")
        self.assertEqual(rows["Periodic"], "train every 100 ms on set 2 (announced; this scan does not follow it)")
        plain = bluetooth.observe({}, bluetooth.parse_reports(legacy_report(data=ad(0x09, b"Thermo")))[0], 1.0)
        rows = dict(bluetooth.detail_lines(plain, 1.0))
        self.assertEqual(rows["PDU"], "ADV_IND on 1M, connectable")
        self.assertNotIn("Periodic", rows)
        self.assertNotIn("Broadcast", rows)

    def test_le_audio_broadcasts_are_named_from_their_announcements(self):
        public = (ad(0x16, b"\x52\x18" + bytes.fromhex("563412")) + ad(0x16, b"\x56\x18\x03\x00")
                  + ad(0x30, b"Gate B12"))
        decoded = bluetooth.decode_advertisement(public)
        self.assertEqual(bluetooth.classify(decoded)[1], "Auracast")
        self.assertEqual(bluetooth.broadcast_audio(decoded), {"id": 0x123456, "public": True, "encrypted": True,
                                                             "quality": "standard", "name": "Gate B12"})
        private = bluetooth.decode_advertisement(ad(0x16, b"\x52\x18" + bytes.fromhex("010000")))
        self.assertEqual(bluetooth.classify(private)[1], "Broadcast Audio")
        self.assertEqual(bluetooth.broadcast_audio(private), {"id": 1})
        report, = bluetooth.parse_reports(set_report(data=public, sid=0, interval=160))
        entry = bluetooth.observe({}, report, 5.0)
        rows = dict(bluetooth.detail_lines(entry, 5.0))
        self.assertEqual(rows["Broadcast"], 'Auracast, "Gate B12", ID 123456, encrypted, standard quality')
        self.assertEqual(rows["Advertises"], "Auracast")
        for data in (ad(0x16, b"\x52\x18\x01"), ad(0x16, b"\x56\x18"), ad(0x30, b"lonely name")):
            with self.subTest(data=data.hex()):       # truncated, or a name with no announcement
                self.assertEqual(bluetooth.broadcast_audio(bluetooth.decode_advertisement(data)), {})

    def test_trackers_mesh_and_audio_services_are_recognised(self):
        cases = ((ad(0x16, b"\xb2\xfc\x01\x00"), "Tracker"),
                 (ad(0x16, b"\xaa\xfe\x41" + bytes(20)), "Find My Device"),
                 (ad(0x16, b"\x84\xfd\x00"), "Tile"),
                 (ad(0x2B, b"\x01" + bytes(21)), "Mesh Beacon"),
                 (ad(0x2A, bytes(20)), "Mesh"),
                 (ad(0x03, b"\x53\x18"), "Common Audio"),
                 (ad(0x03, b"\x27\x18"), "Mesh Provisioning"),
                 (ad(0x16, b"\xf6\xff\x00"), "Matter"),
                 (ad(0xFF, b"\x4c\x00\x06\x31" + bytes(8)), "HomeKit"),
                 (ad(0xFF, b"\x4c\x00\x0b\x03\x00\x00\x00"), "Magic Switch"))
        for data, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(bluetooth.classify(bluetooth.decode_advertisement(data))[1], expected)


class CapabilityViewTests(unittest.TestCase):
    def app(self, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = AC1200_MONITOR_PROFILE
        configure_start(s, AC1200_MONITOR_PROFILE.default_band, "WIFI")
        s.connected = True
        s.aps = [("02:aa:bb:cc:00:01", 5500, -52.0, 80, "hangar")]
        s.survey_time = time.time()
        s.wifi_monitor = {"running": True, "source": "dumpcap", "frames": 1362, "rate": 42.0, "error": "",
                          "bad_fcs": 392}
        s.wifi_channel_mhz = 5500
        s.survey_running = True
        s.survey_scope = "2.4, 5 and 6 GHz, hopping 27 tunings; 120 ms per tuning"
        s.wifi_details = {("02:aa:bb:cc:00:01", 5500): {
            "security": "WPA2", "last": time.time(), "source": "monitor",
            "neighbors": [{"mhz": 6135, "channel": 37, "bssid": "02:aa:bb:cc:00:16", "short_ssid": None,
                           "same_ssid": True, "colocated": True, "psd": None}]}}
        s.wifi_busy = credit_busy({}, 5530, 80, 400, 28, time.time())
        return app

    def test_the_selected_network_shows_its_tunings_busy_share_and_its_six_ghz_sibling(self):
        app = self.app()
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("channel 7.0 % busy", text)
        self.assertIn("points to 6 GHz ch 37", text)
        app.handle_key("ENTER")
        app.draw()
        text = app.scr.dump_text()
        self.assertIn("7.0 % busy on the 5490-5570 MHz tuning", text)
        self.assertIn("6 GHz ch 37 (6135 MHz), 02:aa:bb:cc:00:16, same name, same device", text)

    def test_an_unmeasured_channel_shows_no_share(self):
        app = self.app()
        app.state.wifi_busy = credit_busy({}, 5210, 80, 400, 28, time.time())
        app.draw()
        self.assertNotIn("% busy", app.scr.dump_text())
        app.state.wifi_busy = credit_busy({}, 5530, 80, 400, 28, time.time() - BUSY_STALE_S - 5)
        app.draw()
        self.assertNotIn("% busy", app.scr.dump_text())

    def test_radio_panel_reports_temperature_checksum_failures_and_busy_tunings(self):
        app = self.app()
        app.state.temperature = 58.0
        app.state.radio_status = {"interface": "wlan1", "phy": "phy3", "driver": "mt7921u",
                                  "usb_id": "0e8d:7961", "bands": "2.4/5/6 GHz", "channels": 64,
                                  "scan_type": "monitor (continuous hop, passive listen only)", "antennas": 2}
        app.state.radio_status_time = time.time()
        lines = "\n".join(app._radio_lines())
        self.assertIn("Chip temperature: 58 C", lines)
        self.assertIn("1362 read via dumpcap, 42/s, 392 failed their checksum (22 %)", " ".join(lines.split()))
        self.assertIn("Channel busy: 5530 MHz 7.0 %", lines)
        app.state.temperature = None
        app.state.wifi_busy = {}
        app.state.wifi_monitor = {"running": True, "source": "dumpcap", "frames": 9, "rate": 1.0, "error": ""}
        lines = "\n".join(app._radio_lines())
        self.assertNotIn("Chip temperature", lines)
        self.assertNotIn("Channel busy", lines)
        self.assertNotIn("checksum", lines)

    def test_layouts_stay_inside_the_terminal(self):
        for size in ((124, 27), (80, 24), (60, 20), (48, 18), (40, 12)):
            with self.subTest(size=size):
                app = self.app(size)
                app.draw()
                self.assertTrue(all(len(line) <= size[0] for line in app.scr.dump_text().splitlines()))


if __name__ == "__main__":
    unittest.main()
