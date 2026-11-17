# SPDX-License-Identifier: GPL-3.0-or-later
"""AC1200 identity, passive scope, freshness, parsing and process lifecycle."""
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import subprocess

from hog.ac1200 import (AC1200Radio, WiFiDevice, _CommandError, find_interface,
                       frequency_channel, list_devices, parse_channels, parse_scan,
                       parse_scan_details, validate_survey)
from hog.proto import HogCancelled, HogError, HogTimeout


PHY = """Wiphy phy3
    Supported interface modes:
         * managed
         * monitor
    Frequencies:
         * 2412 MHz [1] (20.0 dBm)
         * 2437 MHz [6] (20.0 dBm)
         * 2484 MHz [14] (disabled)
         * 5180 MHz [36] (23.0 dBm)
         * 5260 MHz [52] (20.0 dBm) (radar detection) (no IR)
         * 5955 MHz [1] (23.0 dBm)
         * 5975 MHz [5] (23.0 dBm)
         * 6435 MHz [97] (disabled)
"""


def bss(address="11:22:33:44:55:66", mhz=2412, signal="-54.50", ssid="Field AP", age=20):
    return (f"BSS {address}(on wlan1)\n\tfreq: {mhz}\n\tsignal: {signal} dBm\n"
            f"\tlast seen: {age} ms ago\n\tSSID: {ssid}\n")


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.net = self.root / "net"
        self.net.mkdir()
        self.patch = patch("hog.ac1200.SYS_NET", self.net)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def adapter(self, interface, driver="mt7921u", product="e8d/7961/100", phy="phy3"):
        target = self.root / (interface + "-usb")
        target.mkdir()
        (target / "uevent").write_text("PRODUCT=%s\nDRIVER=%s\n" % (product, driver))
        (target / "driver").symlink_to(self.root / "drivers" / driver)
        path = self.net / interface
        path.mkdir()
        (path / "device").symlink_to(target)
        (path / "phy80211").symlink_to(self.root / phy)
        (path / "flags").write_text("0x1003\n")
        return path

    def test_exact_usb_and_driver_match_excludes_onboard_wifi(self):
        self.adapter("wlan0", driver="brcmfmac", product="e8d/7961/100", phy="phy0")
        self.adapter("wlan2", product="abcd/1234/100", phy="phy4")
        self.adapter("wlan1")
        self.assertEqual(list_devices(), [WiFiDevice("wlan1", "phy3", "mt7921u", "0e8d:7961")])
        self.assertEqual(find_interface(), "wlan1")

    def test_ambiguous_adapters_require_selection(self):
        self.adapter("wlan1")
        self.adapter("wlan2", phy="phy4")
        self.assertIsNone(find_interface())
        with patch("hog.ac1200.shutil.which", return_value="/usr/sbin/iw"):
            with self.assertRaisesRegex(HogError, "multiple"):
                AC1200Radio().open()

    def test_open_records_identity_without_link_mutations(self):
        self.adapter("wlan1")
        radio = AC1200Radio()
        radio._run = Mock(side_effect=["Interface wlan1\n\ttype managed\n", PHY])
        with patch("hog.ac1200.shutil.which", return_value="/usr/sbin/iw"):
            info = radio.open()
        self.assertEqual(radio.port_name, "wlan1")
        self.assertEqual(info.mode, "WIFI")
        self.assertIn("SURVEYCHAN", info.caps)
        self.assertNotIn("SPEC", info.caps)
        self.assertEqual(radio._run.call_args_list[0].args[0], ["dev", "wlan1", "info"])
        self.assertEqual(radio._run.call_args_list[1].args[0], ["phy", "phy3", "info"])
        self.assertEqual(radio.hog_status()["bands"], "2.4/5/6 GHz")
        self.assertTrue(radio.hog_status()["monitor_supported"])
        radio.close()
        self.assertEqual(radio._run.call_count, 2)

    def test_missing_and_wrong_explicit_interface_do_not_fall_back(self):
        self.adapter("wlan1")
        with patch("hog.ac1200.shutil.which", return_value="/usr/sbin/iw"):
            for interface in ("wlan0", "wlan7"):
                with self.subTest(interface=interface), self.assertRaisesRegex(HogError, "not an AC1200"):
                    AC1200Radio(interface).open()

    def test_down_and_monitor_interfaces_are_left_unchanged(self):
        path = self.adapter("wlan1")
        for mode, flags, error in (("managed", "0x1002", "is down"), ("monitor", "0x1003", "managed mode")):
            with self.subTest(mode=mode):
                (path / "flags").write_text(flags)
                radio = AC1200Radio()
                radio._run = Mock(return_value="\ttype %s\n" % mode)
                with patch("hog.ac1200.shutil.which", return_value="/usr/sbin/iw"):
                    with self.assertRaisesRegex(HogError, error):
                        radio.open()
                self.assertEqual(radio._run.call_count, 1)
                self.assertEqual((path / "flags").read_text(), flags)

    def test_invalid_interface_rejected_before_paths_or_commands(self):
        for interface in ("", "../wlan1", "wlan1;id", "-x", "a" * 16):
            with self.subTest(interface=interface), self.assertRaises(HogError):
                AC1200Radio(interface)

    def test_replugged_phy_and_disappearance_request_transport_reconnect(self):
        path = self.adapter("wlan1")
        radio = AC1200Radio("wlan1")
        radio.device = list_devices()[0]
        radio._opened = True
        self.assertIsNone(radio.temperature())
        (path / "phy80211").unlink()
        (path / "phy80211").symlink_to(self.root / "phy4")
        for check in (radio.temperature, radio.sync, radio.hog_status,
                      lambda: radio.survey(120, 2, channel=1)):
            with self.assertRaisesRegex(OSError, "disappeared or changed"):
                check()
        (path / "device").unlink()
        with self.assertRaises(OSError):
            radio.temperature()


class ParsingTests(unittest.TestCase):
    def test_regulatory_disabled_excluded_no_ir_and_dfs_still_passively_scannable(self):
        self.assertEqual(parse_channels(PHY), ((2, 1, 2412), (2, 6, 2437), (5, 36, 5180),
                                              (5, 52, 5260), (6, 1, 5955), (6, 5, 5975)))

    def test_channel_numbers_remain_band_specific(self):
        self.assertEqual(frequency_channel(2412), (2, 1))
        self.assertEqual(frequency_channel(5955), (6, 1))
        self.assertEqual(frequency_channel(5935), (6, 2))
        self.assertEqual(frequency_channel(2484), (2, 14))
        self.assertEqual(frequency_channel(2413), (0, 0))
        for args in ((120, 6, 1), (120, 6, 2), (120, 6, 233), (120, 0, 0)):
            validate_survey(*args)
        for args in ((120, 0, 1), (120, 6, 36), (19, 2, 0), (120, 3, 0), (True, 2, 0)):
            with self.assertRaises(ValueError):
                validate_survey(*args)

    def test_hidden_escaped_ssids_and_terminal_controls(self):
        output = bss(ssid=r"Field\x20caf\xc3\xa9\x1b[0m") + bss("22:22:33:44:55:66", ssid="")
        rows = parse_scan(output)
        self.assertEqual(rows[0][4], "Field café?[0m")
        self.assertEqual(rows[1][4], "")
        self.assertEqual(rows[0][2], -54.5)

    def test_operation_width_not_capability_width(self):
        output = bss() + "\tHT capabilities:\n\t\tHT20/HT40\n\tVHT capabilities:\n\t\t160 MHz\n"
        self.assertEqual(parse_scan(output)[0][3], 0)
        output += "\tHT operation:\n\t\t * secondary channel offset: above\n"
        self.assertEqual(parse_scan(output)[0][3], 40)
        output += "\tVHT operation:\n\t\t * channel width: 1 (80 MHz)\n\t\t * center freq segment 1: 42\n\t\t * center freq segment 2: 0\n"
        self.assertEqual(parse_scan(output)[0][3], 80)

    def test_revised_vht_160_width_requires_both_center_segments(self):
        output = bss(mhz=5180) + "\tVHT operation:\n\t\t * channel width: 1 (80 MHz)\n"
        self.assertEqual(parse_scan(output)[0][3], 0)
        output += "\t\t * center freq segment 1: 42\n\t\t * center freq segment 2: 50\n"
        self.assertEqual(parse_scan(output)[0][3], 160)
        self.assertEqual(parse_scan(output.replace("segment 2: 50", "segment 2: 155"))[0][3], 0)

    def test_he_eht_operation_capitalization_and_width_format(self):
        for technology, width in (("HE", 20), ("HE", 80), ("EHT", 160), ("EHT", 320)):
            with self.subTest(technology=technology, width=width):
                output = bss(mhz=5955) + f"\t{technology} Operation:\n\t\t6 GHz Operation Information: 0x01020f0006\n\t\t\tPrimary Channel: 1\n\t\t\tChannel Width: {width} MHz\n"
                self.assertEqual(parse_scan(output)[0][3], width)

    def test_he_160_or_discontiguous_operation_uses_center_segments(self):
        output = bss(mhz=5955) + "\tHE Operation:\n\t\t\tChannel Width: 80+80 or 160 MHz\n\t\t\tCenter Frequency Segment 0: 7\n\t\t\tCenter Frequency Segment 1: 15\n"
        self.assertEqual(parse_scan(output)[0][3], 160)
        self.assertEqual(parse_scan(output.replace("Segment 1: 15", "Segment 1: 39"))[0][3], 0)

    def test_fresh_frequency_filter_never_relables_scan_cache(self):
        output = bss() + bss("22:22:33:44:55:66", mhz=5180) + bss("33:22:33:44:55:66", age=10000)
        output += bss("44:22:33:44:55:66").replace("\tlast seen: 20 ms ago\n", "")
        rows = parse_scan(output, frequencies=(2412,), max_age_ms=300)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "11:22:33:44:55:66")

    def test_same_bssid_on_multiple_bands_is_not_collapsed(self):
        output = bss(signal="-70") + bss(signal="-40") + bss(mhz=5955, signal="-60")
        self.assertEqual([(row[1], row[2]) for row in parse_scan(output)], [(2412, -40), (5955, -60)])

    def test_malformed_records_do_not_steal_previous_identity(self):
        output = bss() + bss("malformed", signal="-10") + bss("22:22:33:44:55:66", signal="nan")
        output += bss("33:22:33:44:55:66", mhz="oops") + bss("44:22:33:44:55:66", signal="300")
        self.assertEqual(len(parse_scan(output)), 1)
        self.assertEqual(parse_scan(output)[0][2], -54.5)

    def test_decimal_megahertz_from_newer_iw_still_selects_channels(self):
        decimal = PHY.replace("2412 MHz", "2412.0 MHz").replace("2437 MHz", "2437.0 MHz")
        decimal = decimal.replace("5180 MHz", "5180.0 MHz").replace("5260 MHz", "5260.0 MHz")
        decimal = decimal.replace("5955 MHz", "5955.0 MHz").replace("5975 MHz", "5975.0 MHz")
        self.assertEqual(parse_channels(decimal), parse_channels(PHY))
        output = bss().replace("\tfreq: 2412\n", "\tfreq: 2412.0\n")
        self.assertEqual(parse_scan(output)[0][1], 2412)

    def test_a_nested_ssid_does_not_replace_the_network_name(self):
        output = bss(ssid="CafeGuest") + "\tOWE Transition Mode:\n\t\tBSSID: 12:22:33:44:55:66\n\t\tSSID: owe-hidden-7f3a\n"
        self.assertEqual(parse_scan(output)[0][4], "CafeGuest")
        details = parse_scan_details(output)
        self.assertEqual(details[("11:22:33:44:55:66", 2412)]["ssid"], "CafeGuest")

    def test_ht_mcs_32_is_not_a_fourth_spatial_stream(self):
        output = bss() + "\tHT capabilities:\n\t\tHT RX MCS rate indexes supported: 0-7, 32\n"
        info = parse_scan_details(output)[("11:22:33:44:55:66", 2412)]
        self.assertEqual(info["streams"], 1)
        wider = bss() + "\tHT capabilities:\n\t\tHT RX MCS rate indexes supported: 0-15, 32\n"
        self.assertEqual(parse_scan_details(wider)[("11:22:33:44:55:66", 2412)]["streams"], 2)

    def test_unknown_mobility_domain_element_counts_as_roaming(self):
        output = (bss() + "\tRM enabled capabilities:\n\tExtended capabilities: BSS Transition\n"
                  "\tUnknown IE (54): 01 02 03\n")
        self.assertEqual(parse_scan_details(output)[("11:22:33:44:55:66", 2412)]["roaming"], "krv")


class SurveyTests(unittest.TestCase):
    def radio(self):
        radio = AC1200Radio("wlan1")
        radio.device = WiFiDevice("wlan1", "phy3", "mt7921u", "0e8d:7961")
        radio._opened = True
        radio._check_device = Mock()
        return radio

    def test_passive_scan_is_frequency_scoped_and_dwell_is_honest(self):
        radio = self.radio()
        radio._run = Mock(side_effect=[PHY, bss(mhz=5955)])
        result = radio.survey(120, 6, channel=1)
        command = radio._run.call_args_list[1].args[0]
        self.assertEqual(command, ["dev", "wlan1", "scan", "-u", "freq", "5955", "duration", "117", "flush", "passive"])
        self.assertEqual(result["frequencies"], (5955,))
        self.assertEqual(result["channels"], [])
        self.assertEqual(result["aps"][0][1], 5955)
        self.assertRegex(result["scope"], r"6 GHz, channel 1; \d+\.\d s, driver-timed dwell$")
        self.assertNotIn("120", result["scope"])        # a dwell the driver did not use is not reported
        self.assertEqual(radio.hog_status()["dwell_requested_ms"], 120)

    def test_disabled_or_unavailable_scope_never_starts_scan(self):
        radio = self.radio()
        radio._run = Mock(return_value=PHY)
        with self.assertRaisesRegex(HogError, "no enabled channels"):
            radio.survey(120, 2, channel=14)
        self.assertEqual(radio._run.call_count, 1)

    def test_permissions_retry_noninteractively_only_when_required(self):
        radio = self.radio()
        radio._run = Mock(side_effect=[PHY, _CommandError("command failed: Operation not permitted (-1)"), bss()])
        with patch("hog.ac1200.os.geteuid", return_value=1000):
            result = radio.survey(120, 2, channel=1)
        self.assertTrue(radio._sudo)
        self.assertEqual(len(result["aps"]), 1)
        self.assertEqual(radio._run.call_count, 3)

    def test_denied_sudo_reports_privilege_requirement(self):
        radio = self.radio()
        radio._run = Mock(side_effect=[PHY, _CommandError("Operation not permitted"), _CommandError("sudo: a password is required")])
        with patch("hog.ac1200.os.geteuid", return_value=1000), self.assertRaisesRegex(HogError, "CAP_NET_ADMIN"):
            radio.survey(120, 2, channel=1)

    def test_busy_can_retry_without_mode_or_link_commands(self):
        radio = self.radio()
        radio._run = Mock(side_effect=[PHY, _CommandError("Device or resource busy (-16)"), bss()])
        result = radio.survey(120, 2, channel=1)
        self.assertEqual(len(result["aps"]), 1)
        self.assertEqual(radio._run.call_args_list[1].args, radio._run.call_args_list[2].args)

    def test_busy_retry_deadline_reports_the_error(self):
        radio = self.radio()
        radio._run = Mock(side_effect=[PHY, _CommandError("Device or resource busy (-16)")])
        with patch("hog.ac1200.time.monotonic", side_effect=[0, 6, 6]):
            with self.assertRaisesRegex(HogError, "resource busy"):
                radio.survey(120, 2, channel=1)
        self.assertEqual(radio._run.call_count, 2)

    def test_error_does_not_return_previous_observations(self):
        radio = self.radio()
        radio._run = Mock(side_effect=[PHY, _CommandError("Network is down (-100)")])
        with self.assertRaisesRegex(HogError, "Network is down"):
            radio.survey(120, 2, channel=1)
        self.assertIsNone(radio.hog_status()["last_scan_s"])


class ProcessTests(unittest.TestCase):
    def test_process_timeout_is_bounded(self):
        radio = AC1200Radio()
        radio._iw = sys.executable
        started = time.monotonic()
        with self.assertRaises(HogTimeout):
            radio._run(["-c", "import time; time.sleep(5)"], timeout=0.05)
        self.assertLess(time.monotonic() - started, 1.5)

    def test_an_unsignalable_child_keeps_the_timeout(self):
        radio = AC1200Radio()
        radio._iw = "/usr/sbin/iw"
        proc = Mock()
        proc.communicate.side_effect = subprocess.TimeoutExpired("iw", 0.1)
        proc.terminate.side_effect = PermissionError(1, "Operation not permitted")
        proc.kill.side_effect = PermissionError(1, "Operation not permitted")
        proc.stdout, proc.stderr = Mock(), Mock()
        with patch("hog.ac1200.subprocess.Popen", return_value=proc), \
                patch("hog.ac1200.time.monotonic", side_effect=[0.0, 0.0, 1.0]):
            with self.assertRaises(HogTimeout):
                radio._run(["dev"], timeout=0.01)
        proc.stdout.close.assert_called_once()
        proc.stderr.close.assert_called_once()

    def test_cancellation_terminates_process_promptly(self):
        radio = AC1200Radio()
        radio._iw = sys.executable
        started = time.monotonic()
        radio.cancelled = lambda: time.monotonic() - started > 0.05
        with self.assertRaises(HogCancelled):
            radio._run(["-c", "import time; time.sleep(5)"], timeout=10)
        self.assertLess(time.monotonic() - started, 1.5)

    def test_privileged_process_uses_argument_vector_and_noninteractive_sudo(self):
        radio = AC1200Radio()
        radio._iw, radio._sudo = "/usr/sbin/iw", True
        process = Mock(returncode=0)
        process.communicate.return_value = ("", "")
        with patch("hog.ac1200.shutil.which", return_value="/usr/bin/sudo"), patch("hog.ac1200.subprocess.Popen", return_value=process) as popen:
            radio._run(["dev", "wlan1", "scan", "passive"], privileged=True)
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/sudo", "-n", "/usr/sbin/iw", "dev", "wlan1", "scan", "passive"])
        self.assertNotIn("shell", popen.call_args.kwargs)
        self.assertEqual(popen.call_args.kwargs["env"]["LC_ALL"], "C")


if __name__ == "__main__":
    unittest.main()
