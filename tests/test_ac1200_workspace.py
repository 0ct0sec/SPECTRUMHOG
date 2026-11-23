# SPDX-License-Identifier: GPL-3.0-or-later
"""AC1200 workspace: decoders, detectors, readers and the engine modes around them.

Every address, name and identifier here is made up; no vector is a recording
of a real device.
"""
import contextlib
import json
import math
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from hog import bluetooth, dot11, hci_helper, lora, remoteid, video, vtxsnap, wifi_monitor
from hog.engine import Engine, State
from hog.mediatek import (IQB2, IQB2_MAGIC, LinuxSnapshotTransport, MEDIATEK_PROFILE, META, META_MAGIC,
                          MediaTekRadio, NARROW_SAMPLE_RATE_HZ, SAMPLE_RATE_HZ, Snapshot, SnapshotAssembler,
                          TUNE_RING256, tuning_supported, wifi_hop_plan)
from hog.proto import HogError, HogProtocolError
from hog.radios import AC1200_PROFILE, ReceiverRoute

FS = float(SAMPLE_RATE_HZ)


# ---------------------------------------------------------------- Remote ID
def basic_id(text=b"SERIAL123456", id_type=1, ua_type=2):
    return bytes([0x02, id_type << 4 | ua_type]) + text.ljust(20, b"\0") + b"\0\0\0"


def location(lat=50.0614, lon=19.9366, height=42.0, speed=5.0, direction=270, status=2):
    flags = status << 4 | (2 if direction >= 180 else 0)
    return (bytes([0x12, flags, direction - 180 if direction >= 180 else direction, int(speed / 0.25)])
            + struct.pack("<b", 2) + struct.pack("<ii", round(lat * 1e7), round(lon * 1e7))
            + struct.pack("<HHH", 0, int((300 + 1000) / 0.5), int((height + 1000) / 0.5)) + b"\0" * 6)


class RemoteIdTests(unittest.TestCase):
    def test_bluetooth_and_wifi_transports_decode_identity_and_position(self):
        single = remoteid.from_bluetooth(bytes([0x0D, 7]) + basic_id())
        self.assertEqual((single["id"], single["id_type"], single["ua_type"]),
                         ("SERIAL123456", "serial number", "multirotor"))
        pack = bytes([0xF2, 25, 2]) + basic_id() + location()
        for info in (remoteid.from_bluetooth(bytes([0x0D, 1]) + pack),
                     remoteid.from_wifi_element(bytes([0x0D, 1]) + pack)):
            self.assertEqual(info["id"], "SERIAL123456")
            self.assertAlmostEqual(info["position"][0], 50.0614, places=5)
            self.assertAlmostEqual(info["position"][1], 19.9366, places=5)
            self.assertEqual((info["status"], info["track_deg"]), ("airborne", 270))
            self.assertAlmostEqual(info["height_m"], 42.0)
            self.assertAlmostEqual(info["altitude_m"], 300.0)
            self.assertAlmostEqual(info["speed_ms"], 5.0)
            self.assertAlmostEqual(info["climb_ms"], 1.0)
        self.assertIn("SERIAL123456 multirotor airborne 42 m", remoteid.summary(info))
        self.assertIn(("UAS ID", "SERIAL123456"), remoteid.lines(info))

    def test_unknown_encodings_and_malformed_input_claim_nothing(self):
        unknown = bytearray(location(lat=0, lon=0))
        unknown[1] |= 1                                   # 255 m/s, the 'unknown' speed, needs the multiplier
        unknown[3], unknown[4] = 255, 126                 # speed and climb unknown
        unknown[13:19] = b"\0" * 6                        # altitudes unknown
        info = {}
        remoteid.parse_message(bytes(unknown), info)
        for key in ("position", "speed_ms", "climb_ms", "height_m", "altitude_m"):
            self.assertNotIn(key, info)
        # The same byte without the multiplier is the top of the fine scale.
        for flags, encoded, expected in ((0, 255, 63.75), (1, 0, 63.75), (1, 254, 254.25), (0, 0, 0.0)):
            fast = bytearray(location())
            fast[1], fast[3] = fast[1] & ~1 | flags, encoded
            info = {}
            remoteid.parse_message(bytes(fast), info)
            self.assertAlmostEqual(info["speed_ms"], expected)
        for data in (b"", b"\x0d\x01", bytes([0x0E, 1]) + basic_id(), bytes([0x0D, 1, 0xF2, 24, 1]) + basic_id()):
            self.assertEqual(remoteid.from_bluetooth(data), {})
        self.assertEqual(remoteid.from_wifi_element(b"\x0d"), {})
        self.assertEqual(remoteid.summary({}), "")


# ---------------------------------------------------------------- Bluetooth
def ad(kind, value):
    return bytes([len(value) + 1, kind]) + value


def legacy_report(address="aa:bb:cc:00:00:01", data=b"", *, event=0, random=0, rssi=-60):
    raw = bytes(int(part, 16) for part in address.split(":"))[::-1]
    body = bytes([0x02, 1, event, random]) + raw + bytes([len(data)]) + data + struct.pack("<b", rssi)
    return bytes([0x04, 0x3E, len(body)]) + body


def extended_report(address="c0:00:00:00:00:02", data=b"", *, event=0x13, kind=1, rssi=-70, phy=(1, 0), tx=127):
    raw = bytes(int(part, 16) for part in address.split(":"))[::-1]
    body = (bytes([0x0D, 1]) + struct.pack("<HB", event, kind) + raw + bytes([phy[0], phy[1], 0xFF])
            + struct.pack("<bb", tx, rssi) + b"\0\0" + b"\0" + b"\0" * 6 + bytes([len(data)]) + data)
    return bytes([0x04, 0x3E, len(body)]) + body


class BluetoothTests(unittest.TestCase):
    def test_legacy_and_extended_reports_decode_address_level_and_type(self):
        report, = bluetooth.parse_reports(legacy_report(data=ad(0x09, b"Thermo"), event=3, rssi=-71))
        self.assertEqual((report["addr"], report["random"], report["rssi"], report["type"]),
                         ("aa:bb:cc:00:00:01", False, -71, "ADV_NONCONN"))
        self.assertFalse(report["connectable"])
        report, = bluetooth.parse_reports(extended_report(data=ad(0x01, b"\x06"), event=0x13))
        self.assertEqual((report["type"], report["legacy"], report["random"]), ("ADV_IND", True, True))
        report, = bluetooth.parse_reports(extended_report(event=0x00, phy=(3, 3), tx=4, kind=0xFF))
        self.assertEqual((report["type"], report["phy"], report["tx_power"], report["addr"]),
                         ("ADV_EXT", "Coded", 4, "anonymous"))

    def test_truncated_or_foreign_packets_yield_no_report(self):
        good = legacy_report(data=ad(0x09, b"Thermo"))
        for packet in (b"", good[:6], good[:-3], b"\x04\x0e" + good[2:], b"\x04\x3e\x02\x99\x01"):
            self.assertEqual(bluetooth.parse_reports(packet), [])
        # A count larger than the data yields the complete reports only.
        two = bytearray(good)
        two[4] = 2
        self.assertEqual(len(bluetooth.parse_reports(bytes(two))), 1)

    def test_advertisement_fields_and_recognised_payloads(self):
        beacon = bytes([0x02, 0x15]) + bytes(16) + struct.pack(">HH", 7, 9) + b"\xc5"
        cases = (
            (ad(0xFF, b"\x4c\x00" + beacon), ("Apple", "iBeacon 7/9")),
            (ad(0xFF, b"\x4c\x00\x12\x19" + bytes(25)), ("Apple", "Find My")),
            (ad(0xFF, b"\x06\x00\x03\x00\x80"), ("Microsoft", "Swift Pair")),
            (ad(0x16, b"\x2c\xfe\x00\x01\x02"), ("Google", "Fast Pair")),
            (ad(0x16, b"\xaa\xfe\x10\x00"), ("Google", "Eddystone URL")),
            (ad(0x03, b"\x0d\x18"), ("", "Heart Rate")),
            (ad(0x19, b"\xc1\x03"), ("", "keyboard")),
        )
        for data, expected in cases:
            with self.subTest(expected=expected):
                vendor, kind, drone = bluetooth.classify(bluetooth.decode_advertisement(data))
                self.assertEqual((vendor, kind), expected)
                self.assertEqual(drone, {})
        decoded = bluetooth.decode_advertisement(ad(0x01, b"\x06") + ad(0x0A, b"\xf8") + ad(0x08, b"Ab")
                                                 + ad(0x07, bytes(range(16))) + b"\x05\x09xy")   # truncated tail
        self.assertEqual((decoded["flags"], decoded["tx_power"], decoded["name"], decoded["name_complete"]),
                         (6, -8, "Ab", False))
        self.assertEqual(decoded["services"], ["0f0e0d0c-0b0a-0908-0706-050403020100"])

    def test_device_table_merges_scan_responses_and_marks_remote_id(self):
        devices = {}
        first, = bluetooth.parse_reports(legacy_report(data=ad(0x01, b"\x06") + ad(0x08, b"Kes"), rssi=-60))
        entry = bluetooth.observe(devices, first, 100.0)
        self.assertEqual((entry["name"], entry["address_kind"], entry["count"]), ("Kes", "public", 1))
        response, = bluetooth.parse_reports(legacy_report(data=ad(0x09, b"Kestrel 5"), event=4, rssi=-50))
        entry = bluetooth.observe(devices, response, 101.0)
        self.assertEqual((entry["name"], entry["name_complete"], entry["count"], entry["type"]),
                         ("Kestrel 5", True, 2, "ADV_IND"))
        self.assertAlmostEqual(entry["rssi"], -57.0)
        self.assertEqual(entry["scan_data"], ad(0x09, b"Kestrel 5"))
        drone, = bluetooth.parse_reports(extended_report(
            address="f0:11:22:33:44:55", data=ad(0x16, b"\xfa\xff\x0d\x05" + basic_id(b"DRONE-0001"))))
        entry = bluetooth.observe(devices, drone, 102.0)
        self.assertEqual((entry["kind"], entry["remote_id"]["id"], entry["address_kind"]),
                         ("Remote ID", "DRONE-0001", "static"))
        self.assertIn(("RID UAS ID", "DRONE-0001"), bluetooth.detail_lines(entry, 103.0))
        for address, kind in (("40:00:00:00:00:01", "private"), ("00:00:00:00:00:01", "nonresolvable")):
            self.assertEqual(bluetooth.address_kind(address, True), kind)
        bluetooth.expire(devices, 102.0 + bluetooth.EXPIRE_S + 1)
        self.assertEqual(devices, {})

    def test_a_report_without_rssi_does_not_seed_the_average(self):
        devices = {}
        missing, = bluetooth.parse_reports(legacy_report(data=ad(0x09, b"X"), rssi=127))
        entry = bluetooth.observe(devices, missing, 10.0)
        self.assertEqual(entry["rssi_samples"], 0)
        heard, = bluetooth.parse_reports(legacy_report(data=ad(0x09, b"X"), rssi=-60))
        entry = bluetooth.observe(devices, heard, 11.0)
        self.assertEqual(entry["rssi"], -60.0)
        entry = bluetooth.observe(devices, heard, 12.0)
        self.assertAlmostEqual(entry["rssi"], -60.0)

    def test_a_chained_advertisement_is_decoded_once_it_is_whole(self):
        devices = {}
        name = ad(0x09, b"Long range beacon")
        address = "c0:00:00:00:00:07"
        first, = bluetooth.parse_reports(extended_report(address, name[:7], event=0x20))     # more to come
        self.assertTrue(first["more"])
        entry = bluetooth.observe(devices, first, 1.0)
        self.assertEqual((entry["name"], entry["data"], entry["count"]), ("", b"", 1))
        last, = bluetooth.parse_reports(extended_report(address, name[7:], event=0x00))
        entry = bluetooth.observe(devices, last, 1.1)
        self.assertEqual((entry["name"], entry["data"], entry["count"]), ("Long range beacon", name, 2))
        self.assertNotIn("fragments", entry)
        # A chain the controller cut short is listed, never interpreted.
        bluetooth.observe(devices, bluetooth.parse_reports(extended_report(address, ad(0x09, b"Wrong")[:4],
                                                                           event=0x20))[0], 2.0)
        cut, = bluetooth.parse_reports(extended_report(address, b"\x02\x01", event=0x40))
        self.assertTrue(cut["truncated"])
        entry = bluetooth.observe(devices, cut, 2.1)
        self.assertEqual((entry["name"], entry["data"]), ("Long range beacon", name))
        self.assertNotIn("fragments", entry)
        whole, = bluetooth.parse_reports(extended_report(address, ad(0x09, b"Next"), event=0x00))
        self.assertEqual(bluetooth.observe(devices, whole, 3.0)["name"], "Next")

    def test_a_missing_first_rssi_does_not_seed_the_average(self):
        devices = {}
        silent, = bluetooth.parse_reports(legacy_report(rssi=127))
        self.assertIsNone(silent["rssi"])
        entry = bluetooth.observe(devices, silent, 1.0)
        self.assertEqual(entry["rssi"], -127.0)
        heard, = bluetooth.parse_reports(legacy_report(rssi=-60))
        entry = bluetooth.observe(devices, heard, 2.0)
        self.assertEqual(entry["rssi"], -60.0)
        entry = bluetooth.observe(devices, bluetooth.parse_reports(legacy_report(rssi=-40))[0], 3.0)
        self.assertAlmostEqual(entry["rssi"], 0.7 * -60 + 0.3 * -40)

    def test_unsignalable_relay_still_records_that_it_stopped(self):
        state = type("State", (), {"bt_devices": {}})()
        process = Mock()
        process.stdout.fileno.return_value = 0
        process.wait.side_effect = subprocess.TimeoutExpired("relay", 3)
        process.terminate.side_effect = PermissionError(1, "Operation not permitted")
        process.kill.side_effect = PermissionError(1, "Operation not permitted")
        process.returncode = None
        worker = bluetooth.BluetoothWorker(state, threading.Lock(), "hci1", command=["relay"],
                                           popen=lambda *_args, **_kwargs: process)
        worker._stop_requested.set()
        state.bt_status["running"] = True
        with patch("hog.bluetooth.oui.preload"):
            worker.run()
        self.assertFalse(state.bt_status["running"])
        self.assertFalse(worker.is_alive())

    def test_controller_disconnect_is_reported_and_a_closed_stdout_is_quiet(self):
        sock = Mock()
        sock.recv.side_effect = BrokenPipeError(32, "Broken pipe")
        controller = Mock(sock=sock, pending=[])
        controller.command.return_value = (0, bytes(8))
        written = []

        def write(_fd, data):
            written.append(bytes(data))
            return len(data)

        with patch.object(hci_helper, "contact", return_value=(controller, 0, bytes(6))), \
                patch.object(hci_helper, "acquire", return_value=("extended", 5, False)), \
                patch.object(hci_helper, "release") as release, \
                patch("hog.hci_helper.select.select", return_value=([sock], [], [])), \
                patch("hog.hci_helper.os.write", write), \
                patch("hog.hci_helper.signal.signal"):
            code = hci_helper.main(["hci_helper.py", "hci1"])
        self.assertEqual(code, 1)
        self.assertTrue(any(chunk and chunk[0] == 3 for chunk in written))
        release.assert_called_once()

        with patch.object(hci_helper, "contact", return_value=(controller, 0, bytes(6))), \
                patch.object(hci_helper, "acquire", return_value=("extended", 5, False)), \
                patch.object(hci_helper, "release"), \
                patch("hog.hci_helper.os.write", side_effect=BrokenPipeError(32, "Broken pipe")), \
                patch("hog.hci_helper.signal.signal"):
            self.assertEqual(hci_helper.main(["hci_helper.py", "hci1"]), 0)

    def test_relay_takes_over_a_running_scan_and_hands_one_back(self):
        class Fake(hci_helper.Controller):
            def __init__(self, answers):
                self.answers, self.sent = dict(answers), []

            def command(self, ogf, ocf, parameters=b"", timeout=2.0):
                self.sent.append((ocf, bytes(parameters)))
                answer = self.answers.get(ocf, 0)
                return (answer.pop(0) if isinstance(answer, list) else answer), b""

        ext_params, ext_enable = hci_helper.OCF_LE_SET_EXT_SCAN_PARAMETERS, hci_helper.OCF_LE_SET_EXT_SCAN_ENABLE
        params, enable = hci_helper.OCF_LE_SET_SCAN_PARAMETERS, hci_helper.OCF_LE_SET_SCAN_ENABLE
        idle = Fake({})
        self.assertEqual(hci_helper.acquire(idle), ("extended", 5, False))
        hci_helper.release(idle, False)
        self.assertEqual([ocf for ocf, _ in idle.sent], [ext_params, ext_enable, ext_enable, enable])
        self.assertEqual(idle.sent[-2][1][0], 0)                       # the scan is switched off

        busy = Fake({ext_params: [hci_helper.DISALLOWED, 0, 0]})
        self.assertEqual(hci_helper.acquire(busy), ("extended", 5, True))
        hci_helper.release(busy, True)
        handed_back = busy.sent[-2:]
        self.assertEqual([ocf for ocf, _ in handed_back], [ext_params, ext_enable])
        # Passive, on the host's 60 ms interval and 30 ms window, duplicates filtered.
        self.assertEqual(handed_back[0][1][3:8], struct.pack("<BHH", 0, 0x60, 0x30))
        self.assertEqual(handed_back[1][1][:2], b"\x01\x01")

        legacy = Fake({ext_params: hci_helper.UNKNOWN_COMMAND, params: [hci_helper.DISALLOWED, 0, 0]})
        self.assertEqual(hci_helper.acquire(legacy), ("legacy", 1, True))
        # After the extended commands were accepted, the same answer to a
        # legacy command is a failure, not somebody else's scan.
        mixed = Fake({ext_enable: 0x12, params: hci_helper.DISALLOWED})
        with self.assertRaises(OSError):
            mixed.start()
        stubborn = Fake({ext_params: hci_helper.DISALLOWED})
        with self.assertRaises(OSError):
            hci_helper.acquire(stubborn)

    def test_relay_waits_for_a_controller_that_ignored_its_first_command(self):
        class Socket:
            closed = False

            def close(self):
                self.closed = True

        class Fake:
            def __init__(self, outcome):
                self.outcome, self.sock = outcome, Socket()

            def command(self, ogf, ocf, parameters=b"", timeout=2.0):
                if isinstance(self.outcome, Exception):
                    raise self.outcome
                return self.outcome

        def opener(sequence):
            made = []

            def make(index):
                step = sequence.pop(0)
                if isinstance(step, OSError) and step.errno == 19:
                    raise step
                made.append(Fake(step))
                return made[-1]
            return make, made

        clock = iter(range(1000))
        waits = []
        answer = (0, bytes(range(6)))
        # Silent, away for two looks (ENODEV), back but still being set up (ENETDOWN), then answering.
        make, made = opener([TimeoutError("timed out"), OSError(19, "No such device"), OSError(19, "No such device"),
                             OSError(100, "Network is down"), answer])
        controller, status, address = hci_helper.contact(1, opener=make, sleep=waits.append,
                                                         clock=lambda: next(clock))
        self.assertEqual((status, address, len(waits)), (0, bytes(range(6)), 4))
        self.assertIs(controller, made[-1])
        self.assertEqual([fake.sock.closed for fake in made], [True, True, False])
        make, made = opener([answer])
        self.assertEqual(hci_helper.contact(1, opener=make, sleep=waits.append)[1:], answer)
        self.assertEqual(len(waits), 4)                                # an answering controller is not delayed
        make, made = opener([TimeoutError("timed out"), TimeoutError("timed out")])
        with self.assertRaises(TimeoutError):                          # silent twice: reported
            hci_helper.contact(1, opener=make, sleep=waits.append, clock=lambda: next(clock))
        make, made = opener([TimeoutError("timed out")] + [OSError(19, "No such device")] * 40)
        with self.assertRaises(OSError):                               # it never came back
            hci_helper.contact(1, opener=make, sleep=waits.append, clock=lambda: next(clock))
        # hog quit during the wait: the relay leaves instead of scanning for nobody.
        make, made = opener([TimeoutError("timed out")] + [OSError(19, "No such device")] * 40)
        asked, waits = iter([False, False, True]), []
        with self.assertRaises(hci_helper.Leaving):
            hci_helper.contact(1, opener=make, sleep=waits.append, clock=lambda: next(clock),
                               leaving=lambda: next(asked))
        self.assertEqual((len(waits), [fake.sock.closed for fake in made]), (3, [True]))

    def relay(self, contact=None, **replaced):
        """Run the relay's main() on fakes; returns (exit code, record kinds written)."""
        written = []

        def write(_fd, data):
            written.append(bytes(data))
            return len(data)
        fakes = {"select": SimpleNamespace(select=lambda *_: ([], [], [])),
                 "os": SimpleNamespace(read=lambda _fd, _size: b"", write=write), **replaced}
        with contextlib.ExitStack() as stack:
            for name, fake in fakes.items():
                stack.enter_context(patch.object(hci_helper, name, fake))
            stack.enter_context(patch.object(hci_helper, "contact", contact))
            stack.enter_context(patch.object(hci_helper.signal, "signal"))
            code = hci_helper.main(["hci_helper.py", "hci1"])
        return code, [chunk[0] for chunk in written]

    def test_relay_leaves_quietly_when_hog_closed_its_input_during_the_wait(self):
        asked = []

        def contact(index, leaving):
            asked.append(leaving())
            raise hci_helper.Leaving()
        # Nothing to read: hog is still there. End of input: it has left.
        self.assertEqual(self.relay(contact), (0, []))
        closed = SimpleNamespace(select=lambda *_: ([0], [], []))
        self.assertEqual(self.relay(contact, select=closed), (0, []))
        self.assertEqual(asked, [False, True])

    def test_relay_sends_a_quiet_controller_nothing_until_it_leaves(self):
        # Seen on the board: reports stopped 31 s into a scan, and the command
        # that asked for the scan again went unanswered, so Linux reset the
        # card. A scan that has gone quiet is therefore left alone.
        ticks = [0]                                                    # one second per look at the sockets
        sock = Mock()
        controller = Mock(sock=sock, pending=[])
        controller.command.return_value = (0, bytes(8))

        def select(_read, _write, _error, _timeout):
            ticks[0] += 1
            return ([0], [], []) if ticks[0] > 300 else ([], [], [])   # five silent minutes, then hog leaves
        with patch.object(hci_helper, "acquire", return_value=("extended", 5, False)), \
                patch.object(hci_helper, "release") as release:
            code, kinds = self.relay(Mock(return_value=(controller, 0, bytes(6))),
                                     select=SimpleNamespace(select=select))
        self.assertEqual((code, kinds), (0, [1]))
        # The version read before the scan, and nothing after it.
        self.assertEqual([call.args[:2] for call in controller.command.call_args_list],
                         [(hci_helper.OGF_INFO, hci_helper.OCF_READ_LOCAL_VERSION)])
        controller.start.assert_not_called()
        release.assert_called_once_with(controller, False)

    def test_a_running_scan_without_reports_is_counted_as_quiet(self):
        status = {"running": True, "error": "", "heard": 1000.0}
        self.assertEqual(bluetooth.quiet_seconds(status, 1000.0 + bluetooth.QUIET_S - 0.1), 0)
        self.assertEqual(bluetooth.quiet_seconds(status, 1031.6), 31)
        for other in ({"running": False}, {"error": "the Bluetooth relay stopped"}, {"heard": None}):
            self.assertEqual(bluetooth.quiet_seconds({**status, **other}, 2000.0), 0)
        self.assertEqual(bluetooth.quiet_seconds({}, 2000.0), 0)
        # The worker stamps the scan's start and every batch of reports.
        state, lock = State(), threading.Lock()
        worker = bluetooth.BluetoothWorker(state, lock, "hci9", command=["relay"])
        self.assertNotIn("heard", state.bt_status)
        info = json.dumps({"controller": "hci9", "scan": "extended", "phys": 5})
        with patch("hog.bluetooth.time.time", return_value=500.0):
            worker._record(1, info.encode())
        self.assertEqual(state.bt_status["heard"], 500.0)
        with patch("hog.bluetooth.time.time", return_value=507.0):
            worker._record(2, struct.pack("<d", 1.0) + legacy_report())
        self.assertEqual((state.bt_status["heard"], state.bt_status["reports"]), (507.0, 1))
        self.assertEqual(bluetooth.quiet_seconds(state.bt_status, 540.0), 33)

    def test_controller_choice_prefers_the_cards_own_and_never_takes_another(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            usb = root / "devices/usb1/1-1.4.4"
            for name, device in (("hci0", root / "devices/serial0"), ("hci1", usb / "1-1.4.4:1.0")):
                device.mkdir(parents=True)
                (root / "bt" / name).mkdir(parents=True)
                (root / "bt" / name / "device").symlink_to(device)
            wifi = str(usb / "1-1.4.4:1.3")
            self.assertEqual(bluetooth.find_controller(wifi, sys_root=root / "bt"), ("hci1", "AC1200 Bluetooth"))
            self.assertEqual(bluetooth.find_controller(wifi, "hci0", sys_root=root / "bt"), ("hci0", "selected"))
            (root / "bt/hci1/device").unlink()
            name, reason = bluetooth.find_controller(wifi, sys_root=root / "bt")
            self.assertIsNone(name)
            self.assertIn("not bound", reason)
            self.assertIsNone(bluetooth.find_controller(wifi, "hci7", sys_root=root / "bt")[0])

    def test_venv_launch_uses_base_python_for_sudo_relay(self):
        worker = bluetooth.BluetoothWorker(State(), threading.Lock(), "hci1")
        with patch.object(bluetooth, "sys", executable="/checkout/.venv/bin/python",
                          _base_executable="/usr/bin/python3"), \
                patch.object(bluetooth.os, "geteuid", return_value=1000), \
                patch.object(bluetooth.shutil, "which", return_value="/usr/bin/sudo"):
            self.assertEqual(worker.command(), ["/usr/bin/sudo", "-n", "/usr/bin/python3",
                                               "-I", str(bluetooth.HELPER), "hci1"])

    def test_worker_reads_relay_records_and_reports_its_end(self):
        info = json.dumps({"controller": "hci9", "scan": "extended", "phys": 5, "address": "00:11:22:33:44:55"})
        packet = legacy_report(data=ad(0x09, b"Probe"))
        script = ("import sys,struct,time\n"
                  "o=sys.stdout.buffer\n"
                  "i=%r.encode()\no.write(struct.pack('<BH',1,len(i))+i)\n"
                  "p=struct.pack('<d',1.0)+%r\no.write(struct.pack('<BH',2,len(p))+p); o.flush()\n"
                  "sys.stdin.read()\n" % (info, packet))
        state, lock = State(), threading.Lock()
        worker = bluetooth.BluetoothWorker(state, lock, "hci9", "test", command=[sys.executable, "-c", script])
        worker.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not state.bt_devices:
            time.sleep(0.02)
        self.assertEqual(list(state.bt_devices), [("aa:bb:cc:00:00:01", False)])
        self.assertEqual((state.bt_status["scan"], state.bt_status["phys"], state.bt_status["running"]),
                         ("extended", "1M+Coded", True))
        self.assertEqual(state.bt_packets, 1)
        worker.stop()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(state.bt_status["running"])
        self.assertEqual(state.bt_status["error"], "")
        failing = bluetooth.BluetoothWorker(state, lock, "hci9", command=["/nonexistent/relay"])
        failing.run()
        self.assertIn("cannot start", state.bt_status["error"])
        # A relay that dies by itself after the scan was up says so.
        for ending, expected in (("sys.stderr.write('controller went away'); sys.exit(1)", "controller went away"),
                                 ("sys.exit(0)", "the Bluetooth relay stopped - r starts it again")):
            died = ("import sys,struct\no=sys.stdout.buffer\ni=%r.encode()\n"
                    "o.write(struct.pack('<BH',1,len(i))+i); o.flush()\n%s\n" % (info, ending))
            worker = bluetooth.BluetoothWorker(state, lock, "hci9", command=[sys.executable, "-c", died])
            worker.run()
            self.assertEqual((state.bt_status["running"], state.bt_status["error"]), (False, expected))


# ------------------------------------------------------------------- 802.11
AP = bytes.fromhex("02aabbcc0001")
STA = bytes.fromhex("0c1122334455")
BROADCAST = b"\xff" * 6


def radiotap(mhz=5500, signal=-55, flags=0):
    body = struct.pack("<BBHH b", flags, 12, mhz, 0x0140, signal)
    return struct.pack("<BBHI", 0, 0, 8 + len(body), 0x2E) + body


def element(kind, value):
    return bytes([kind, len(value)]) + value


def beacon_body(ssid=b"hangar", *, channel=100, privacy=True, extra=b""):
    rsn = (b"\x01\x00" + b"\x00\x0f\xac\x04" + b"\x01\x00\x00\x0f\xac\x04"
           + b"\x02\x00\x00\x0f\xac\x02\x00\x0f\xac\x08" + b"\x80\x00")
    ht_cap = b"\xef\x09\x17" + b"\xff\xff\x00\x00" + bytes(19)
    ht_op = bytes([channel, 0x05]) + bytes(20)
    vht_cap = bytes(4) + struct.pack("<H", 0xFFFA) + bytes(6)
    vht_op = bytes([1, 106, 0]) + b"\x00\x00"
    elements = (element(0, ssid) + element(1, b"\x8c\x12\x98\x24") + element(3, bytes([channel]))
                + element(5, b"\x00\x02\x00\x00") + element(7, b"PL ") + element(11, struct.pack("<HBH", 3, 51, 0))
                + element(48, rsn) + element(45, ht_cap) + element(61, ht_op) + element(191, vht_cap)
                + element(192, vht_op) + element(221, b"\x00\x50\xf2\x04\x10\x4a\x00\x01\x10") + extra)
    return struct.pack("<QHH", 86400_000_000 * 3, 100, 0x0011 if privacy else 0x0001) + elements


def management(subtype, addr1, addr2, addr3, body=b""):
    return struct.pack("<HH", subtype << 4, 0) + addr1 + addr2 + addr3 + b"\0\0" + body


def data_frame(addr1, addr2, addr3, *, to_ds=False, from_ds=False, subtype=8, payload=None, protected=False):
    control = 0x08 | subtype << 4 | (0x100 if to_ds else 0) | (0x200 if from_ds else 0)
    if protected:
        control |= 0x4000
    qos = b"\0\0" if subtype & 8 else b""
    body = bytes(8) if payload is None else payload
    return struct.pack("<HH", control, 0) + addr1 + addr2 + addr3 + b"\0\0" + qos + body


class Dot11Tests(unittest.TestCase):
    def test_beacon_elements_become_network_details(self):
        obs = dot11.Observatory()
        obs.packet(radiotap(5520, -48) + management(8, BROADCAST, AP, AP, beacon_body()), 10.0)
        rows, details, stations = obs.publish()
        # The beacon names its own channel; the control channel it was heard on does not.
        self.assertEqual(rows, [("02:aa:bb:cc:00:01", 5500, -48.0, 80, "hangar")])
        info = details[("02:aa:bb:cc:00:01", 5500)]
        self.assertEqual((info["security"], info["mfp"], info["wps"]), ("WPA2/3", "capable", True))
        self.assertEqual((info["standards"], info["streams"], dot11.standard_label(info["standards"])),
                         (["n", "ac"], 2, "Wi-Fi 5"))
        self.assertEqual((info["stations"], info["utilisation"], info["country"], info["dtim"]), (3, 20, "PL", 2))
        self.assertEqual((info["interval_tu"], round(info["uptime_s"]), info["source"]), (100, 3 * 86400, "monitor"))
        self.assertEqual(stations, {})
        text = "\n".join("%s %s" % row for row in dot11.network_lines(rows[0], info, (), 12.0))
        for expected in ("WPA2/3 (CCMP), management frame protection capable, WPS", "Wi-Fi 5, 2 streams",
                         "3 stations, 20% airtime", "Uptime 3d 00:00", "none seen yet"):
            self.assertIn(expected, text)

    def test_discontiguous_width_is_not_labelled_as_twenty_megahertz(self):
        rates = element(1, b"\x8c")
        self.assertEqual(dot11.parse_elements(rates)["width"], 20)
        self.assertEqual(dot11.parse_elements(rates + element(192, bytes([1, 42, 155])))["width"], 0)
        self.assertEqual(dot11.parse_elements(rates + element(192, bytes([3, 42, 155])))["width"], 0)
        self.assertEqual(dot11.parse_elements(rates + element(192, bytes([1, 42, 50])))["width"], 160)

    def test_a_declared_suite_count_cannot_outrun_the_element(self):
        body = b"\x01\x00" + b"\x00\x0f\xac\x04" + struct.pack("<H", 0xFFFF) + b"\x00\x0f\xac\x04"
        started = time.monotonic()
        info = dot11.parse_elements(element(48, body) * 80)
        self.assertLess(time.monotonic() - started, 0.25)
        self.assertIn("CCMP", info["ciphers"])

    def test_security_labels_follow_only_what_is_advertised(self):
        def label(elements, privacy):
            return dot11.parse_elements(elements, privacy=privacy)["security"]
        rates = element(0, b"x") + element(1, b"\x82\x84")
        wpa1 = element(221, b"\x00\x50\xf2\x01\x01\x00" + b"\x00\x50\xf2\x02" + b"\x01\x00\x00\x50\xf2\x02"
                       + b"\x01\x00\x00\x50\xf2\x02")
        def rsn(*akms):
            return element(48, b"\x01\x00\x00\x0f\xac\x04\x01\x00\x00\x0f\xac\x04"
                           + struct.pack("<H", len(akms)) + b"".join(b"\x00\x0f\xac" + bytes([a]) for a in akms)
                           + b"\xc0\x00")
        self.assertEqual(label(rates, False), "Open")
        self.assertEqual(label(rates, True), "WEP")
        self.assertEqual(label(b"", True), "?")
        self.assertEqual(label(rates + wpa1, True), "WPA")
        self.assertEqual(label(rates + wpa1 + rsn(2), True), "WPA/WPA2")
        self.assertEqual(label(rates + rsn(8), True), "WPA3")
        self.assertEqual(label(rates + rsn(18), True), "OWE")
        self.assertEqual(label(rates + rsn(1), True), "WPA2-EAP")
        self.assertEqual(label(rates + rsn(14), True), "WPA2-EAP")       # FILS
        # A suite the table does not name is still protection, never WEP.
        self.assertEqual(label(rates + rsn(99), True), "RSN")
        self.assertEqual(dot11.parse_elements(rates + rsn(8), privacy=True)["mfp"], "required")
        hidden = dot11.parse_elements(element(0, b"\0\0\0") + element(1, b"\x82"))
        self.assertTrue(hidden["hidden"])
        self.assertEqual(hidden["ssid"], "")
        # A truncated element ends parsing without inventing fields.
        self.assertEqual(dot11.parse_elements(element(0, b"ok") + b"\x30\x40\x01")["ssid"], "ok")

    def test_discontiguous_operation_is_not_reported_as_20_mhz(self):
        rates = element(0, b"wide") + element(1, b"\x8c\x12\x98\x24")
        ht = element(61, bytes([36, 0x05]) + bytes(20))

        def width(vht):
            return dot11.parse_elements(rates + ht + element(192, vht), near_mhz=5180)["width"]

        self.assertEqual(width(bytes([1, 42, 0])), 80)
        self.assertEqual(width(bytes([1, 42, 50])), 160)
        self.assertEqual(width(bytes([1, 42, 155])), 0)
        self.assertEqual(width(bytes([3, 42, 155])), 0)
        self.assertEqual(dot11.parse_elements(rates, near_mhz=2412)["width"], 20)

    def test_a_huge_declared_suite_count_does_not_walk_the_element(self):
        body = b"\x01\x00" + b"\x00\x0f\xac\x04" + b"\xff\xff" + b"\x00\x0f\xac\x02"
        started = time.monotonic()
        for _ in range(20):
            dot11.parse_elements(element(0, b"net") + element(48, body))
        self.assertLess(time.monotonic() - started, 0.1)

    def test_stations_come_from_their_frames_or_their_networks_frames(self):
        obs = dot11.Observatory()
        obs.packet(radiotap(5500, -50) + management(8, BROADCAST, AP, AP, beacon_body()), 1.0)
        obs.packet(radiotap(5500, -62) + data_frame(AP, STA, AP, to_ds=True), 2.0)            # station sends
        other = bytes.fromhex("0c1122330002")
        obs.packet(radiotap(5500, -50) + data_frame(other, AP, AP, from_ds=True), 3.0)        # network addresses
        obs.packet(radiotap(5500, -50) + data_frame(BROADCAST, AP, AP, from_ds=True), 3.5)    # group: nobody
        prober = bytes.fromhex("da0000000003")
        obs.packet(radiotap(2437, -70) + management(4, BROADCAST, prober, BROADCAST, element(0, b"home-net")), 4.0)
        rts = struct.pack("<HH", 0xB4, 0) + AP + bytes.fromhex("0c1122330004")
        obs.packet(radiotap(5500, -66) + rts, 5.0)
        rows, details, stations = obs.publish()
        self.assertEqual(details[rows[0][:2]]["clients"], 3)
        heard = stations["0c:11:22:33:44:55"]
        self.assertEqual((heard["bssid"], heard["heard"], heard["signal"], heard["mhz"]),
                         ("02:aa:bb:cc:00:01", True, -62, 5500))
        addressed = stations["0c:11:22:33:00:02"]
        self.assertEqual((addressed["heard"], addressed["signal"], addressed["bssid"]), (False, None, "02:aa:bb:cc:00:01"))
        probing = stations["da:00:00:00:00:03"]
        self.assertEqual((probing["probes"], probing["bssid"], probing["local"]), (("home-net",), "", True))
        self.assertEqual(stations["0c:11:22:33:00:04"]["bssid"], "02:aa:bb:cc:00:01")
        self.assertNotIn("ff:ff:ff:ff:ff:ff", stations)
        text = "\n".join("%s %s" % row for row in dot11.station_lines(probing, rows, 6.0))
        self.assertIn("Asked for home-net", text)
        self.assertIn("randomised", text)
        self.assertIn("not heard directly", "\n".join(v for _, v in dot11.station_lines(addressed, rows, 6.0)))
        obs.expire(5.0 + dot11.STATION_EXPIRE_S + 1)
        self.assertEqual(obs.publish(), ([], {}, {}))

    def test_a_probe_response_is_not_membership_and_a_deauthentication_ends_it(self):
        obs = dot11.Observatory()
        second = bytes.fromhex("02aabbcc0002")
        for bssid in (AP, second):
            obs.packet(radiotap(5500, -50) + management(8, BROADCAST, bssid, bssid, beacon_body()), 1.0)
        phone = bytes.fromhex("0c1122330009")
        obs.packet(radiotap(5500, -70) + management(4, BROADCAST, phone, BROADCAST, element(0, b"")), 2.0)
        for bssid in (AP, second):                                       # every network in range answers
            obs.packet(radiotap(5500, -50) + management(5, phone, bssid, bssid, beacon_body()), 2.1)
        rows, details, stations = obs.publish()
        self.assertEqual(stations["0c:11:22:33:00:09"]["bssid"], "")
        self.assertEqual([details[row[:2]]["clients"] for row in rows], [0, 0])
        obs.packet(radiotap(5500, -70) + management(0, AP, phone, AP), 3.0)                   # association request
        self.assertEqual(obs.publish()[2]["0c:11:22:33:00:09"]["bssid"], "02:aa:bb:cc:00:01")
        obs.packet(radiotap(5500, -50) + management(5, phone, second, second, beacon_body()), 3.5)
        self.assertEqual(obs.publish()[2]["0c:11:22:33:00:09"]["bssid"], "02:aa:bb:cc:00:01")
        obs.packet(radiotap(5500, -50) + management(12, phone, second, second, b"\x03\x00"), 4.0)
        self.assertEqual(obs.publish()[2]["0c:11:22:33:00:09"]["bssid"], "02:aa:bb:cc:00:01")  # not its network
        obs.packet(radiotap(5500, -50) + management(12, phone, AP, AP, b"\x03\x00"), 4.5)      # deauthenticated
        self.assertEqual(obs.publish()[2]["0c:11:22:33:00:09"]["bssid"], "")
        obs.packet(radiotap(5500, -70) + data_frame(AP, phone, AP, to_ds=True), 5.0)
        obs.packet(radiotap(5500, -70) + management(10, AP, phone, AP, b"\x08\x00"), 5.5)      # it leaves by itself
        station = obs.publish()[2]["0c:11:22:33:00:09"]
        self.assertEqual((station["bssid"], station["heard"]), ("", True))

    def test_a_beacon_replaces_what_it_said_before_and_a_probe_response_only_adds(self):
        def load(stations, airtime):
            return element(11, struct.pack("<HBH", stations, airtime, 0))
        obs = dot11.Observatory()
        key = ("02:aa:bb:cc:00:01", 5500)

        def details(subtype, body, when):
            obs.packet(radiotap(5500, -50) + management(subtype, BROADCAST, AP, AP, body), when)
            return obs.publish()[1][key]
        self.assertEqual(details(8, beacon_body(extra=load(7, 128)), 1.0)["stations"], 7)
        quiet = struct.pack("<QHH", 1, 100, 0x0011) + element(0, b"hangar") + element(1, b"\x8c") + element(
            3, bytes([100])) + load(0, 0)
        info = details(8, quiet, 2.0)
        self.assertEqual((info["stations"], info["utilisation"], info["wps"]), (0, 0, False))
        # A probe response without the load element leaves the beacon's count.
        obs.packet(radiotap(5500, -50) + management(8, BROADCAST, AP, AP, beacon_body(extra=load(4, 51))), 3.0)
        bare = struct.pack("<QHH", 1, 100, 0x0011) + element(0, b"hangar") + element(1, b"\x8c")
        info = details(5, bare, 3.5)
        self.assertEqual((info["stations"], info["wps"], info["security"]), (4, True, "WPA2/3"))
        # A hidden network keeps the name its probe response gave.
        hidden = dot11.Observatory()
        hidden.packet(radiotap(5500, -50) + management(8, BROADCAST, AP, AP, beacon_body(b"\0\0\0\0")), 1.0)
        hidden.packet(radiotap(5500, -50) + management(5, STA, AP, AP, beacon_body(b"cellar")), 2.0)
        hidden.packet(radiotap(5500, -50) + management(8, BROADCAST, AP, AP, beacon_body(b"\0\0\0\0")), 3.0)
        rows, found, _ = hidden.publish()
        self.assertEqual((rows[0][4], found[key]["ssid"], found[key]["hidden"]), ("cellar", "cellar", True))

    def test_a_beacon_flood_cannot_grow_the_table_or_push_real_networks_out(self):
        obs = dot11.Observatory()
        for when in range(20):
            obs.packet(radiotap(5500, -50) + management(8, BROADCAST, AP, AP, beacon_body()), float(when))
        for number in range(dot11.MAX_APS + 300):
            fake = b"\x02\xee" + struct.pack(">I", number)
            obs.packet(radiotap(5500, -40) + management(8, BROADCAST, fake, fake, beacon_body(b"free wifi")), 30.0)
        rows = obs.publish()[0]
        self.assertEqual(len(rows), dot11.MAX_APS)
        self.assertIn("02:aa:bb:cc:00:01", [row[0] for row in rows])

    def test_bad_checksums_truncation_and_foreign_packets_are_dropped(self):
        obs = dot11.Observatory()
        good = management(8, BROADCAST, AP, AP, beacon_body())
        obs.packet(radiotap(5500, -50, flags=0x40) + good, 1.0)          # failed FCS
        obs.packet(radiotap(5500, -50)[:6], 1.0)                         # truncated radiotap
        obs.packet(b"\x01" + radiotap(5500, -50)[1:] + good, 1.0)        # unknown radiotap version
        obs.packet(radiotap(5500, -50) + good[:12], 1.0)                 # truncated header
        self.assertEqual((obs.frames, obs.dropped, obs.publish()[0]), (0, 4, []))
        obs.packet(radiotap(5500, -50, flags=0x10) + good + b"\x12\x34\x56\x78", 2.0)   # FCS present, stripped
        self.assertEqual(len(obs.publish()[0]), 1)
        fields, length = dot11.parse_radiotap(radiotap(2437, -71))
        self.assertEqual((fields["mhz"], fields["signal"], length), (2437, -71, 15))

    def test_remote_id_in_a_beacon_is_decoded(self):
        rid = element(221, remoteid.WIFI_OUI + bytes([0x0D, 9, 0xF2, 25, 1]) + basic_id(b"WIFI-DRONE"))
        details = dot11.parse_elements(beacon_body(b"", extra=rid)[12:], privacy=True, near_mhz=2437)
        self.assertEqual(details["remote_id"]["id"], "WIFI-DRONE")
        self.assertTrue(dot11.parse_elements(element(0, b"x") + element(221, b"\x26\x37\x12\x10\x00"))["dji"])

    def test_beacon_features_rates_and_station_association_are_kept(self):
        wps = (b"\x10\x21\x00\x04" + b"Acme" + b"\x10\x23\x00\x04" + b"Barn" + b"\x10\x11\x00\x03" + b"AP1"
               + b"\x10\x12\x00\x02\x00\x04")
        he_mac = bytes([0x06]) + bytes(5)
        he_phy = bytes(11)
        he_mcs = struct.pack("<H", 0xFFFA) + bytes(4)
        elements = (element(1, b"\x8c\x12") + element(35, bytes([17, 0])) + element(42, bytes([0x03]))
                    + element(244, bytes([0x60])) + element(255, bytes([36, 0x0A]) + bytes(5))
                    + element(221, b"\x00\x50\xf2\x02\x01\x01\x80")
                    + element(221, b"\x00\x50\xf2\x04" + wps))
        info = dot11.parse_elements(beacon_body(extra=elements)[12:], privacy=True, near_mhz=5500)
        self.assertIn("SAE-H2E", info["features"])
        self.assertIn("SAE-PK", info["features"])
        self.assertIn("WMM", info["features"])
        self.assertIn("U-APSD", info["features"])
        self.assertEqual(info["bss_color"], 0x0A)
        self.assertEqual(info["tx_power"], 17)
        self.assertEqual((info["wps_vendor"], info["wps_model"], info["wps_device"]), ("Acme", "Barn", "AP1"))
        text = "\n".join("%s %s" % row for row in dot11.network_lines(
            ("02:aa:bb:cc:00:01", 5500, -40.0, 80, "hangar"), info))
        self.assertIn("6* 9 12* 18", text)
        self.assertIn("Acme Barn AP1", text)
        self.assertIn("BSS color 10", text)
        self.assertIn("17 dBm", text)
        obs = dot11.Observatory()
        obs.packet(radiotap() + management(8, BROADCAST, AP, AP, beacon_body()), 1.0)
        ht = b"\xef\x09\x17" + b"\xff\xff\x00\x00" + bytes(19)
        rsn = (b"\x01\x00" + b"\x00\x0f\xac\x04" + b"\x01\x00\x00\x0f\xac\x04"
               + b"\x01\x00\x00\x0f\xac\x08" + b"\x80\x00")
        assoc = struct.pack("<HH", 0x0411, 20) + element(0, b"hangar") + element(45, ht) + element(48, rsn)
        assoc += element(33, bytes([5, 15])) + element(36, bytes([36, 4]))
        obs.packet(radiotap(5500, -61) + management(0, AP, STA, AP, assoc), 2.0)
        obs.packet(radiotap(5500, -50) + management(1, STA, AP, AP, struct.pack("<HHH", 0x0011, 0, 5)), 2.5)
        station = obs.publish()[2]["0c:11:22:33:44:55"]
        self.assertEqual(station["client"]["security"], "WPA3")
        self.assertIn("n", station["client"]["standards"])
        self.assertEqual((station["client"]["power_min"], station["client"]["power_max"]), (5, 15))
        self.assertEqual(station["listen_tu"], 20)
        self.assertEqual((station["assoc"], station["aid"]), ("associated", 5))
        lines = "\n".join(value for _, value in dot11.station_lines(station, obs.publish()[0], 3.0))
        self.assertIn("WPA3", lines)
        self.assertIn("5 to 15 dBm", lines)
        self.assertIn("AID 5", lines)

    def test_eapol_nonce_mic_key_data_and_pmkid_are_kept(self):
        anonce, snonce, mic = b"A" * 32, b"S" * 32, b"M" * 16
        secret = b"PMKID-SECRET-DATA"
        pmkid = b"P" * 16
        kde = bytes([0xDD, 0x14, 0x00, 0x0F, 0xAC, 0x04]) + pmkid
        frames = [(True, 0x008A, 5, anonce, kde), (False, 0x010A, 5, snonce, b""),
                  (True, 0x13CA, 6, anonce, secret), (False, 0x030A, 6, snonce, b"")]
        obs = dot11.Observatory()
        obs.packet(radiotap() + management(8, BROADCAST, AP, AP, beacon_body()), 1.0)
        for index, (from_ap, info, replay, nonce, key_data) in enumerate(frames):
            body = _eapol_key(info, replay, nonce, mic, key_data)
            if from_ap:
                frame = data_frame(STA, AP, STA, from_ds=True, subtype=0, payload=body)
            else:
                frame = data_frame(AP, STA, STA, to_ds=True, subtype=0, payload=body)
            obs.packet(radiotap(5500, -58) + frame, 2.0 + index)
        # A protected frame is not read, even when its body looks like EAPOL.
        obs.packet(radiotap() + data_frame(AP, STA, STA, to_ds=True, subtype=0, protected=True,
                                           payload=_eapol_key(0x010A, 9, snonce, mic, secret)), 6.0)
        eap = bytes([2, 7, 0, 10, 1]) + b"alice"
        identity = b"\xaa\xaa\x03\x00\x00\x00\x88\x8e" + bytes([1, 0]) + struct.pack(">H", len(eap)) + eap
        obs.packet(radiotap(5500, -58) + data_frame(AP, STA, STA, to_ds=True, subtype=0, payload=identity), 7.0)
        found = obs.handshakes()
        self.assertEqual(list(found), [("02:aa:bb:cc:00:01", "0c:11:22:33:44:55")])
        entry = found[("02:aa:bb:cc:00:01", "0c:11:22:33:44:55")]
        self.assertEqual(entry["state"], "4-way")
        self.assertEqual(entry["summary"], "M1/M2 at 5, M3/M4 at 6")
        self.assertEqual(entry["messages"], ("M1", "M2", "M3", "M4"))
        self.assertEqual((entry["anonce"], entry["snonce"], entry["pmkids"]), (anonce, snonce, (pmkid,)))
        self.assertEqual([item["key_data"] for item in entry["log"]], [kde, b"", secret, b""])
        self.assertEqual([item["mic"] for item in entry["log"]], [b"", mic, mic, mic])
        self.assertEqual(entry["eap"], ("response identity alice",))
        lines = "\n".join("%s %s" % row for row in dot11.handshake_lines(entry, obs.publish()[0], obs.publish()[2].values(), 8.0))
        for expected in (anonce.hex(), snonce.hex(), pmkid.hex(), mic.hex(), secret.hex(),
                         "encrypted key data is not decrypted", "4-way (M1/M2 at 5, M3/M4 at 6)"):
            self.assertIn(expected, lines)
        partial = dot11.Observatory()
        partial.packet(radiotap() + data_frame(
            STA, AP, STA, from_ds=True, subtype=0, payload=_eapol_key(0x008A, 1, anonce, mic, b"")), 1.0)
        self.assertEqual(partial.handshakes()[("02:aa:bb:cc:00:01", "0c:11:22:33:44:55")]["state"], "partial")
        listed = (b"\x01\x00" + b"\x00\x0f\xac\x04" + b"\x01\x00\x00\x0f\xac\x04" + b"\x01\x00\x00\x0f\xac\x02"
                  + b"\x00\x00" + struct.pack("<H", 1) + pmkid)
        self.assertEqual(dot11.parse_elements(element(48, listed))["pmkids"], [pmkid])
        huge = listed[:-18] + struct.pack("<H", 0xFFFF)
        started = time.monotonic()
        self.assertEqual(dot11.parse_elements(element(48, huge))["pmkids"], [])
        self.assertLess(time.monotonic() - started, 0.05)


def _eapol_key(info, replay, nonce, mic, key_data):
    key = bytes([2]) + struct.pack(">H", info) + struct.pack(">H", 16) + replay.to_bytes(8, "big")
    key += nonce + bytes(16) + bytes(8) + bytes(8) + mic + struct.pack(">H", len(key_data)) + key_data
    return b"\xaa\xaa\x03\x00\x00\x00\x88\x8e" + bytes([1, 3]) + struct.pack(">H", len(key)) + key


def pcap(packets, linktype=127):
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, linktype)
    for packet in packets:
        out += struct.pack("<IIII", 1, 2, len(packet), len(packet)) + packet
    return out


class MonitorReaderTests(unittest.TestCase):
    def test_pcap_stream_tolerates_any_fragmentation_and_refuses_other_link_types(self):
        packets = [radiotap() + management(8, BROADCAST, AP, AP, beacon_body()), radiotap() + b"\x00" * 30]
        data = pcap(packets)
        for step in (1, 7, 4096):
            stream = wifi_monitor.PcapStream()
            got = [packet for at in range(0, len(data), step) for packet in stream.feed(data[at:at + step])]
            self.assertEqual(got, packets)
        with self.assertRaisesRegex(ValueError, "not in monitor mode"):
            list(wifi_monitor.PcapStream().feed(pcap([], linktype=1)))
        with self.assertRaisesRegex(ValueError, "not pcap"):
            list(wifi_monitor.PcapStream().feed(b"\0" * 24))

    def test_worker_publishes_networks_and_stations_from_a_capture_tool(self):
        packets = [radiotap(5500, -50) + management(8, BROADCAST, AP, AP, beacon_body()),
                   radiotap(5500, -61) + data_frame(AP, STA, AP, to_ds=True)]
        script = "import sys,time\nsys.stdout.buffer.write(%r); sys.stdout.flush(); time.sleep(30)\n" % pcap(packets)
        state, lock = State(), threading.Lock()
        worker = wifi_monitor.MonitorWorker("wlan9", state, lock,
                                            commands=[("fake", [sys.executable, "-c", script])])
        worker.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not state.wifi_clients:
            time.sleep(0.05)
        worker.stop()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(state.aps, [("02:aa:bb:cc:00:01", 5500, -50.0, 80, "hangar")])
        self.assertEqual(state.wifi_details[("02:aa:bb:cc:00:01", 5500)]["clients"], 1)
        self.assertEqual(state.wifi_clients["0c:11:22:33:44:55"]["bssid"], "02:aa:bb:cc:00:01")
        self.assertEqual((state.wifi_monitor["source"], state.wifi_monitor["frames"]), ("fake", 2))

    def test_worker_without_a_capture_tool_says_so(self):
        state, lock = State(), threading.Lock()
        worker = wifi_monitor.MonitorWorker("wlan9", state, lock, commands=[])
        worker.run()
        self.assertIn("dumpcap or tcpdump", state.wifi_monitor["error"])


# -------------------------------------------------------------------- video
class VideoEvidenceTests(unittest.TestCase):
    def test_line_period_names_the_standard_and_lines_are_read(self):
        for standard, offset, polarity in (("PAL", 12e6, 1), ("NTSC", -21e6, 1), ("PAL", 3e6, -1)):
            with self.subTest(standard=standard, polarity=polarity):
                iq = vtxsnap.synthesise(32768, FS, offset, standard=standard, snr_db=12, polarity=polarity)
                evidence = vtxsnap.analyse(iq, FS, offset)
                self.assertEqual((evidence.standard, evidence.polarity), (standard, polarity))
                self.assertAlmostEqual(evidence.period_us, vtxsnap.LINE_US[standard], delta=0.1)
                self.assertGreaterEqual(evidence.syncs, 5)
                self.assertGreaterEqual(len(evidence.lines), 4)
                self.assertLess(evidence.tip_hz * polarity, evidence.blank_hz * polarity)
                row = evidence.lines[0].astype(int)
                self.assertEqual(len(row), vtxsnap.PIXELS)
                self.assertGreater(row.max() - row.min(), 120)       # the grey ramp spans the range

    def test_one_pulse_is_not_a_standard_and_noise_carriers_and_ofdm_are_nothing(self):
        short = vtxsnap.synthesise(4800, FS, 0.0, snr_db=25, start_us=40.0)   # 60 us: one sync pulse
        evidence = vtxsnap.analyse(short, FS, 0.0)
        self.assertEqual((evidence.syncs, evidence.standard, evidence.timed), (1, "", False))
        rng = np.random.default_rng(11)
        noise = (rng.standard_normal(32768) + 1j * rng.standard_normal(32768)) * 40
        carrier = noise + 800 * np.exp(2j * np.pi * 4e6 / FS * np.arange(32768))
        symbols = rng.standard_normal((512, 64)) + 1j * rng.standard_normal((512, 64))
        ofdm = np.fft.ifft(symbols, axis=1).reshape(-1) * 4000 + noise
        for name, iq, offset in (("noise", noise, 7e6), ("carrier", carrier, 4e6), ("ofdm", ofdm, 0.0)):
            with self.subTest(signal=name):
                self.assertEqual(vtxsnap.analyse(iq, FS, offset).syncs, 0)

    def test_watch_needs_three_agreeing_captures_and_forgets_them(self):
        watch = vtxsnap.Watch()
        timed = vtxsnap.analyse(vtxsnap.synthesise(32768, FS, 0.0, snr_db=15), FS, 0.0)
        nothing = vtxsnap.LineEvidence()
        for index in range(2):
            watch.update(timed, index * 0.1)
        self.assertFalse(watch.locked)
        watch.update(timed, 0.3)
        view = watch.snapshot(0.3)
        self.assertEqual((watch.locked, view.standard, view.sync_rows), (True, "PAL", 3))
        self.assertEqual(view.image.shape[1], vtxsnap.PIXELS)
        self.assertEqual(view.image.shape[0], view.lines)
        self.assertAlmostEqual(watch.period_us, 64.0, delta=0.1)
        for index in range(8):
            watch.update(nothing, 1.0 + index * 0.1)
        self.assertFalse(watch.locked)
        self.assertIsNone(watch.snapshot(2.0).image)
        mixed = vtxsnap.Watch()
        ntsc = vtxsnap.analyse(vtxsnap.synthesise(32768, FS, 0.0, standard="NTSC", snr_db=15), FS, 0.0)
        for evidence in (timed, ntsc, timed, ntsc):
            mixed.update(evidence, 0.0)
        self.assertFalse(mixed.locked)          # two standards in turn are not one signal

    def test_scan_groups_cover_every_preset_on_the_tuning_grid(self):
        groups = vtxsnap.scan_groups()
        self.assertEqual(len(groups), 5)
        seen = []
        for centre, presets in groups:
            self.assertTrue(MEDIATEK_PROFILE.supports_frequency(centre))
            for mhz, _ in presets:
                self.assertLessEqual(abs(mhz - centre), vtxsnap.USABLE_OFFSET_MHZ)
                seen.append(mhz)
        self.assertEqual(sorted(seen), [mhz for mhz, _ in video.CHANNELS])
        self.assertEqual(vtxsnap.watch_centre(5658), 5660.0)
        iq = vtxsnap.synthesise(8192, FS, 20e6, snr_db=20)
        levels, floor = vtxsnap.band_levels(iq, FS, [20e6, -20e6])
        self.assertGreater(levels[0] - floor, 15)
        self.assertLess(levels[1] - floor, 6)


# --------------------------------------------------------------------- LoRa
class ChirpTests(unittest.TestCase):
    def test_spreading_factor_direction_and_frequency_are_measured(self):
        for samples, sf, up, offset in ((32768, 5, True, 11.4e6), (32768, 7, False, -20.6e6),
                                        (32768, 9, True, 3.4e6), (8192, 6, True, -5.6e6)):
            with self.subTest(samples=samples, sf=sf):
                iq = lora.synthesise(samples, FS, offset, sf, snr_db=15, up=up, seed=sf)
                found = lora.detect(iq, FS, 2442.0)
                self.assertEqual([(c.sf, c.up) for c in found], [(sf, up)])
                self.assertAlmostEqual(found[0].mhz, 2442.0 + offset / 1e6, delta=0.2)
                self.assertEqual(found[0].elrs_channel, round(2442.0 + offset / 1e6 - 2400.4))

    def test_bluetooth_carriers_and_noise_do_not_dechirp(self):
        rng = np.random.default_rng(4)
        n = 32768
        noise = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 30
        bits = rng.integers(0, 2, size=n // 80 + 2) * 2 - 1
        frequency = np.convolve(bits[(np.arange(n) / 80).astype(int)] * 250e3, np.ones(80) / 80, mode="same")
        gfsk = noise + 300 * np.exp(2j * np.pi * np.cumsum(frequency + 9e6) / FS)
        carrier = noise + 300 * np.exp(2j * np.pi * -14e6 / FS * np.arange(n))
        for name, iq in (("noise", noise), ("gfsk", gfsk), ("carrier", carrier)):
            with self.subTest(signal=name):
                self.assertEqual(lora.detect(iq, FS, 2442.0), [])

    def test_tracker_separates_a_fixed_link_from_hopping(self):
        tracker = lora.Tracker(window_s=30.0)
        fixed = lora.Chirp(2437.4, 7, True, 0.9, 20.0, 0.8)
        for second in range(5):
            tracker.update([fixed], float(second))
        summary = tracker.summary(5.0)
        self.assertEqual((summary["chirps"], summary["channels"], summary["hopping"]), (5, 1, False))
        self.assertEqual(lora.describe(summary), "LoRa SF7 chirps x5")
        for index in range(6):
            tracker.update([lora.Chirp(2400.4 + 7 * index, 6, True, 0.9, 20.0, 0.8)], 6.0 + index)
        summary = tracker.summary(12.0)
        self.assertTrue(summary["hopping"])
        self.assertEqual(summary["sf"], 6)
        # Channels 0,7,14,21,28,35 from this walk plus the earlier fixed link
        # on channel 37: seven distinct indices spanning 0 to 37.
        self.assertEqual((summary["channels"], summary["span"]), (7, 38))
        self.assertAlmostEqual(summary["coverage"], 7 / lora.ELRS_CHANNELS)
        self.assertIn("ELRS? LoRa SF6 hopping 7/80 ch (250 Hz mode fits)", lora.describe(summary))
        self.assertIn("50 Hz mode fits", lora.describe({"chirps": 4, "sf": 8, "hopping": True, "channels": 6}))
        self.assertNotIn("mode fits", lora.describe({"chirps": 4, "sf": 9, "hopping": True, "channels": 6}))
        sf8 = lora.describe({"chirps": 4, "sf": 8, "hopping": True, "channels": 6})
        self.assertIn("50 Hz", sf8)
        self.assertNotIn("100 Hz", sf8)
        self.assertNotIn("Hz", lora.describe({"chirps": 4, "sf": 9, "hopping": True, "channels": 6}))
        self.assertEqual(lora.describe(tracker.summary(100.0)), "")
        self.assertIsNone(lora.Chirp(2437.9, 6, True, 0.9, 20.0, 0.8).elrs_channel)   # between plan channels
        self.assertIsNone(lora.Chirp(5800.0, 6, True, 0.9, 20.0, 0.8).elrs_channel)


# ----------------------------------------------------------- driver ABI 2
def record(payload, *, fmt, seq=0, cursor=0, generation=7, tick=1000, ring=65536):
    code = int(math.log2(ring // 16384))
    return IQB2.pack(IQB2_MAGIC, 1, IQB2.size, len(payload), seq, cursor, (fmt << 4) | (code << 1),
                     generation, tick) + payload


def capture(frequency, width, fmt, ring=65536):
    stop = ring // 4 - 4
    out = record(META.pack(META_MAGIC, stop, frequency, width, ring), fmt=15, cursor=stop, tick=0, ring=ring)
    raw = bytes(ring)
    for seq, offset in enumerate(range(0, ring, 4096)):
        out += record(raw[offset:offset + 4096], fmt=fmt, seq=seq, cursor=offset, ring=ring)
    return out


class SnapshotAbi2Tests(unittest.TestCase):
    def test_tuning_plan_matches_the_driver(self):
        for khz, width, expected in (
                (5530000, 80, True), (5035000, 80, True), (5030000, 80, False), (5532000, 80, False),
                (2442000, 80, True), (2422000, 80, True), (2417000, 80, False), (2440000, 80, False),
                (2442000, 40, True), (5510000, 40, True), (2437000, 20, True), (2484000, 20, True),
                (2484000, 40, False), (5955000, 20, True), (6115000, 20, False), (5530000, 10, False)):
            with self.subTest(khz=khz, width=width):
                self.assertEqual(tuning_supported(khz, width), expected)
        self.assertTrue(MEDIATEK_PROFILE.supports_frequency(2442))      # the 2407 + 5n raster
        self.assertFalse(MEDIATEK_PROFILE.supports_frequency(2440))
        self.assertTrue(MEDIATEK_PROFILE.supports_frequency(5530))
        self.assertEqual(MEDIATEK_PROFILE.grid_snap(2443.9), 2442.0)
        self.assertEqual(MEDIATEK_PROFILE.grid_snap(5533.0), 5535.0)

    def test_narrow_channels_and_long_rings_assemble_with_their_own_rate(self):
        narrow = SnapshotAssembler(7, 2442000, bandwidth_mhz=40)
        narrow.feed(capture(2442000, 40, 0))
        snapshot = narrow.finish()
        self.assertEqual((snapshot.sample_rate_hz, snapshot.bandwidth_mhz, snapshot.samples),
                         (NARROW_SAMPLE_RATE_HZ, 40, 8192))
        wide = SnapshotAssembler(7, 2442000)
        wide.feed(capture(2442000, 80, 4, ring=262144))
        self.assertEqual((wide.finish().samples, wide.finish().sample_rate_hz), (32768, SAMPLE_RATE_HZ))
        for frequency, width, fmt in ((2442000, 80, 0), (2442000, 40, 4), (2437000, 80, 4)):
            with self.subTest(width=width, fmt=fmt), self.assertRaises(HogProtocolError):
                SnapshotAssembler(7, 2442000, bandwidth_mhz=40 if (width, fmt) == (40, 4) else 80).feed(
                    capture(frequency, width, fmt))
        with self.assertRaises(ValueError):
            SnapshotAssembler(7, 2440000)

    def test_transport_sends_flags_and_refuses_new_tunings_on_abi_1(self):
        transport = LinuxSnapshotTransport("wlan1")
        transport.fd = 10
        calls = []

        def ioctl(command, values=(0, 0, 0, 0)):
            calls.append(values)
            return (values[0], 9, values[2], values[3])

        transport.abi = 1
        with patch.object(transport, "_ioctl", side_effect=ioctl), patch.object(transport, "stop"):
            self.assertEqual(transport.configure(5530), 5530.0)
            for arguments in ((2442, 80), (5530, 40)):
                with self.assertRaisesRegex(HogError, "ABI 2"):
                    transport.configure(*arguments)
            with self.assertRaisesRegex(HogError, "ABI 2"):
                transport.configure(5530, 80, long_ring=True)
            transport.abi = 2
            self.assertEqual(transport.configure(5530, 80, primary=3, long_ring=True), 5530.0)
            self.assertEqual(calls[-1], (5530000, 0, 3 << 8 | TUNE_RING256, 80))
            self.assertEqual(transport.configure(2437, 20), 2437.0)
            for arguments, options in (((2437, 20), {"primary": 1}), ((2442, 40), {"primary": 2}),
                                       ((2442, 80), {"primary": 2}), ((2440, 80), {})):
                with self.assertRaises(HogError):
                    transport.configure(*arguments, **options)

    def test_hop_plan_tunes_each_control_channel_inside_its_block(self):
        plan = wifi_hop_plan()
        self.assertEqual(len(plan), 13 + 28)
        self.assertEqual(plan[0], (2412, 2412, 20, 0))
        self.assertEqual(wifi_hop_plan(5, 100), [(5500, 5530, 80, 0)])
        self.assertEqual(wifi_hop_plan(5, 112), [(5560, 5530, 80, 3)])
        self.assertEqual(wifi_hop_plan(5, 165), [(5825, 5855, 80, 0)])
        self.assertEqual(wifi_hop_plan(2, 14), [(2484, 2484, 20, 0)])
        self.assertEqual(wifi_hop_plan(6), [])
        for control, centre, width, primary in plan:
            self.assertTrue(tuning_supported(centre * 1000, width))
            self.assertEqual(control, centre if width == 20 else centre - 30 + 20 * primary)


# ------------------------------------------------------------ engine modes
def snapshot_of(iq, mhz, samples=None):
    data = np.empty((len(iq), 2), dtype="<i2")
    data[:, 0] = np.clip(np.real(iq), -8191, 8191)
    data[:, 1] = np.clip(np.imag(iq), -8191, 8191)
    return Snapshot(1, 1, round(mhz * 1000), SAMPLE_RATE_HZ, 0, len(iq) * 8, 0, data.tobytes(), 0)


class WorkspaceRadio:
    profile = MEDIATEK_PROFILE

    def __init__(self):
        self.tuned, self.wifi, self.source = [], [], lambda mhz: None
        self.long_ring = False
        self.last_snapshot = None
        self.mhz = 0.0
        self.bytes_in = 0
        self.transport = type("T", (), {"abi": 2})()

    def set_freq(self, mhz):
        self.mhz = mhz
        self.tuned.append((mhz, self.long_ring))

    def tune_wifi(self, mhz, width=20, primary=0):
        self.wifi.append((mhz, width, primary))

    def snapshot(self):
        return self.source(self.mhz)


class WorkspaceEngineTests(unittest.TestCase):
    def engine(self, mode):
        state = State()
        state.profile, state.mode, state.connected = MEDIATEK_PROFILE, mode, True
        engine = Engine(lambda: None, state, threading.Lock())
        engine.radio = WorkspaceRadio()
        return engine, state, engine.radio

    def test_wifi_mode_hops_the_plan_and_holds_one_channel_on_request(self):
        engine, state, radio = self.engine("WIFI")
        state.survey_dwell_ms = 20
        for _ in range(3):
            engine._wifi_hop_round()
        self.assertEqual(radio.wifi, [(2412, 20, 0), (2417, 20, 0), (2422, 20, 0)])
        self.assertEqual(state.wifi_channel_mhz, 2422)
        self.assertIn("hopping 41 channels", state.survey_scope)
        self.assertTrue(engine._apply("wifi_select", (5560,)))
        self.assertEqual((state.survey_band, state.survey_channel), (5, 112))
        for _ in range(2):
            engine._wifi_hop_round()
        self.assertEqual(radio.wifi[-2:], [(5530, 80, 3), (5530, 80, 3)])
        self.assertIn("holding 5560 MHz", state.survey_scope)
        self.assertTrue(engine._apply("wifi_select", (0,)))            # resume the scope that was hopping
        self.assertEqual((state.survey_band, state.survey_channel), (0, 0))
        self.assertFalse(engine._apply("wifi_select", (5955,)))        # 6 GHz is not tunable here
        self.assertIn("2.4 or 5 GHz", state.error)

    def test_a_round_that_keeps_failing_the_same_way_is_logged_once(self):
        # A receiver that Linux reset fails every round, five rounds a second.
        engine, state, radio = self.engine("VTX")
        self.assertTrue(engine._apply("vtx_open", ()))
        failures = iter(["receiver is gone"] * 3 + ["another fault"] + ["receiver is gone"] * 2)

        def set_freq(mhz):
            raise HogError(next(failures))
        radio.set_freq = set_freq
        rounds = []

        def wait(seconds):
            rounds.append(seconds)
            engine.stop_flag = len(rounds) == 6
            return not engine.stop_flag
        engine._wait = wait
        self.assertFalse(engine._serve())
        self.assertEqual([line.split(" ", 1)[1] for line in state.log if " error: " in line],
                         ["error: receiver is gone", "error: another fault", "error: receiver is gone"])
        self.assertEqual((len(rounds), state.error), (6, "receiver is gone"))

    def test_video_scan_finds_the_preset_and_watching_confirms_it(self):
        engine, state, radio = self.engine("VTX")
        carrier = 5800.0                                               # F4
        radio.source = lambda mhz: snapshot_of(
            vtxsnap.synthesise(32768, FS, (carrier - mhz) * 1e6, snr_db=15) if abs(carrier - mhz) < 35
            else np.random.default_rng(1).standard_normal(32768) * 40 + 0j, mhz)
        self.assertTrue(engine._apply("vtx_open", ()))
        self.assertTrue(state.vtx_scanning)
        for _ in range(5):
            if state.vtx_scanning:
                engine._vtx_snapshot_round()
        self.assertFalse(state.vtx_scanning)
        self.assertEqual(state.centre_mhz, carrier)
        self.assertEqual([(hit[0], hit[1], hit[2]) for hit in state.vtx_hits], [(5800, "F4", "PAL")])
        self.assertIn("PAL line sync found on F4", state.vtx_status)
        self.assertTrue(all(long_ring for _, long_ring in radio.tuned))
        for _ in range(3):
            engine._vtx_snapshot_round()
        self.assertTrue(state.vtx_snapshot.locked)
        self.assertEqual((state.vtx_snapshot.standard, state.vtx_status), ("PAL", "PAL line sync detected"))
        self.assertAlmostEqual(state.vtx_period_us, 64.0, delta=0.1)
        self.assertGreater(state.vtx_snr_db, 10)
        # An off-grid carrier is watched from the nearest grid centre.
        self.assertTrue(engine._apply("tune", (5658.0,)))
        engine._vtx_snapshot_round()
        self.assertEqual((radio.tuned[-1][0], state.vtx_frequency), (5660.0, 5658.0))
        self.assertFalse(state.vtx_snapshot.locked)

    def test_next_walks_upwards_through_the_carriers_and_wraps(self):
        engine, state, radio = self.engine("VTX")
        carriers = (5658.0, 5800.0)                                    # R1 and F4, in different tunings

        def source(mhz):
            iq = np.random.default_rng(1).standard_normal(32768) * 40 + 0j
            for carrier in carriers:
                if abs(carrier - mhz) < 35:
                    iq = iq + vtxsnap.synthesise(32768, FS, (carrier - mhz) * 1e6, snr_db=15)
            return snapshot_of(iq, mhz)
        radio.source = source

        def scan(command):
            self.assertTrue(engine._apply(command, ()))
            for _ in range(12):
                if state.vtx_scanning:
                    engine._vtx_snapshot_round()
            self.assertFalse(state.vtx_scanning)
            return state.centre_mhz
        self.assertEqual(scan("vtx_open"), 5658.0)
        self.assertEqual(scan("vtx_seek"), 5800.0)
        self.assertIn("line sync found on F4", state.vtx_status)
        self.assertEqual(scan("vtx_seek"), 5658.0)                     # past the top: wraps to the first
        self.assertEqual([hit[0] for hit in state.vtx_hits], [5658, 5800])
        # With one carrier on air, next looks everywhere once and comes back to it.
        carriers = (5800.0,)
        state.centre_mhz = 5800.0
        before = len(radio.tuned)
        self.assertEqual(scan("vtx_seek"), 5800.0)
        self.assertEqual({mhz for mhz, _ in radio.tuned[before:]}, {centre for centre, _ in vtxsnap.scan_groups()})
        engine._apply("vtx_seek", ())
        engine._vtx_snapshot_round()
        self.assertEqual(state.vtx_status, "looking for the next video carrier")
        self.assertTrue(engine._apply("vtx_scan", ()))                 # s stops it
        self.assertIsNone(engine._vtx_seek)

    def test_a_video_carrier_between_tuning_steps_is_accepted_with_routes_configured(self):
        engine, state, radio = self.engine("VTX")
        engine.configure_receivers((ReceiverRoute(MEDIATEK_PROFILE, lambda: radio, validated=True),))
        radio.source = lambda mhz: snapshot_of(np.random.default_rng(1).standard_normal(32768) * 40 + 0j, mhz)
        for mhz in (5658.0, 5733.0, 5917.0):
            self.assertTrue(engine._apply("tune", (mhz,)), mhz)
            self.assertEqual((state.centre_mhz, state.mode, state.error), (mhz, "VTX", ""))
        engine._vtx_snapshot_round()
        self.assertEqual((radio.tuned[-1][0], state.vtx_frequency), (5915.0, 5917.0))
        self.assertFalse(engine._apply("tune", (6100.0,)))
        self.assertTrue(MEDIATEK_PROFILE.supports_video(5658.0))
        self.assertFalse(MEDIATEK_PROFILE.supports_frequency(5658.0))
        self.assertFalse(MEDIATEK_PROFILE.supports_video(2437.0))
        # Outside the video view the same frequency is still off the grid.
        state.mode = "LIVE"
        self.assertFalse(engine._apply("tune", (5658.0,)))

    def test_escape_from_video_returns_to_the_wifi_table_it_was_opened_from(self):
        engine, state, radio = self.engine("WIFI")
        engine._prev_mode = "PANO"
        self.assertTrue(engine._apply("vtx_open", ()))
        self.assertTrue(engine._apply("vtx_close", ()))
        self.assertEqual(state.mode, "WIFI")

    def test_video_steps_follow_the_video_window_and_preserve_fractional_offset(self):
        for mhz, delta, expected in ((5040.0, -1, 5040.0), (5040.0, 1, 5041.0),
                                     (5960.0, 1, 5960.0), (5960.0, -1, 5959.0),
                                     (5658.125, 1, 5659.125), (5658.125, -1, 5657.125)):
            with self.subTest(mhz=mhz, delta=delta):
                engine, state, radio = self.engine("VTX")
                self.assertTrue(engine._apply("tune", (mhz,)))
                state.vtx_snapshot = video.VideoSnapshot(locked=True)
                self.assertTrue(engine._apply("vtx_step", (delta,)))
                self.assertEqual((state.mode, state.centre_mhz, state.vtx_frequency),
                                 ("VTX", expected, expected))
                self.assertIsNone(state.vtx_snapshot)
                self.assertFalse(state.vtx_scanning)

    def test_a_band_key_leaves_the_tables_and_the_video_view_for_the_panorama(self):
        for mode, band in (("WIFI", "5"), ("BLE", "5"), ("VTX", "5"), ("WIFI", "2.4")):
            with self.subTest(mode=mode, band=band):
                engine, state, radio = self.engine(mode)
                state.band = band
                self.assertTrue(engine._apply("band", ("2.4",)))
                self.assertEqual((state.mode, state.band), ("PANO", "2.4"))
        engine, state, radio = self.engine("LIVE")
        state.band = "5"
        engine._apply("band", ("2.4",))
        self.assertEqual((state.mode, state.band), ("LIVE", "2.4"))    # live keeps its view of the new band

    def test_a_refused_channel_moves_the_hop_on_and_is_logged_once(self):
        engine, state, radio = self.engine("WIFI")
        state.survey_dwell_ms = 20
        logged = []
        engine.log = logged.append

        def refuse(mhz, width=20, primary=0):
            radio.wifi.append((mhz, width, primary))
            raise HogError("this tuning needs the snapshot driver's ABI 2; rebuild it from the current patch")
        accept, radio.tune_wifi = radio.tune_wifi, refuse
        for _ in range(3):
            engine._wifi_hop_round()
        self.assertEqual(radio.wifi, [(2412, 20, 0), (2417, 20, 0), (2422, 20, 0)])
        self.assertEqual(len(logged), 1)
        self.assertIn("Wi-Fi channel 2422 MHz: this tuning needs", state.error)
        self.assertFalse(state.survey_running)
        radio.tune_wifi = accept
        engine._wifi_hop_round()
        self.assertEqual((state.error, state.survey_running, state.wifi_channel_mhz), ("", True, 2427))

    def test_a_scope_chosen_in_the_settings_is_what_a_later_hold_returns_to(self):
        engine, state, radio = self.engine("WIFI")
        self.assertTrue(engine._apply("wifi_select", (5560,)))
        engine._apply("survey_control", ("b",))                        # 2.4 GHz, hopping
        engine._apply("survey_control", ("RIGHT",))                    # one channel of it
        self.assertEqual((state.survey_band, state.survey_channel), (2, 1))
        self.assertTrue(engine._apply("wifi_select", (2437,)))
        self.assertTrue(engine._apply("wifi_select", (0,)))
        self.assertEqual((state.survey_band, state.survey_channel), (2, 0))

    def test_returning_to_the_stock_survey_from_bluetooth_scans_again(self):
        state = State()
        state.profile, state.mode, state.connected, state.survey_requested = AC1200_PROFILE, "BLE", True, False
        engine = Engine(lambda: None, state, threading.Lock())
        engine._apply("mode", ("WIFI",))
        self.assertEqual((state.mode, state.survey_requested), ("WIFI", True))

    def test_a_held_channel_is_tuned_once(self):
        configured = []

        class Transport:
            bytes_in = 0

            def configure(self, mhz, width=80, *, primary=0, long_ring=False):
                configured.append((mhz, width, primary))
                return float(mhz)

            def stop(self):
                pass

        radio = MediaTekRadio("wlan1", transport=Transport())
        for _ in range(3):
            radio.tune_wifi(5530, 80, 3)
        radio.tune_wifi(5530, 80, 2)
        radio.set_freq(5530)                                           # a spectrum capture in between
        radio.tune_wifi(5530, 80, 2)
        radio.sync()
        radio.tune_wifi(5530, 80, 2)
        self.assertEqual(configured, [(5530, 80, 3), (5530, 80, 2), (5530, 80, 0), (5530, 80, 2), (5530, 80, 2)])

    def test_chirps_in_two_point_four_captures_reach_the_state(self):
        engine, state, radio = self.engine("LIVE")
        radio.last_snapshot = snapshot_of(lora.synthesise(32768, FS, -4.6e6, 6, snr_db=15), 2442.0)
        engine._lora_observe()
        self.assertEqual((state.lora["chirps"], state.lora["sf"], state.lora["hopping"]), (1, 6, False))
        self.assertAlmostEqual(state.lora["last_mhz"], 2437.4, delta=0.2)
        radio.last_snapshot = snapshot_of(lora.synthesise(32768, FS, 0.0, 6, snr_db=15), 5800.0)
        engine._lora_observe()                                         # 5 GHz captures are not chirp-tested
        self.assertEqual(state.lora["chirps"], 1)

    def test_bluetooth_view_starts_one_reader_and_reports_why_there_is_none(self):
        engine, state, radio = self.engine("BLE")
        engine._ble_host_round()
        self.assertIn("no Bluetooth controller", state.bt_status["error"])
        started = []

        class Reader(threading.Thread):
            controller = "hci1"

            def run(self):
                started.append(self)

            def stop(self):
                pass

        engine._bluetooth_factory = lambda state, lock: Reader()
        engine._bluetooth_retry = True
        for _ in range(3):
            engine._ble_host_round()
        self.assertEqual(len(started), 1)
        # r pressed while a reader is alive is not kept for when it ends.
        alive = Reader()
        alive.is_alive = lambda: True
        engine.bluetooth_worker = alive
        engine._apply("bluetooth_retry", ())
        engine._ble_host_round()
        self.assertFalse(engine._bluetooth_retry)
        alive.is_alive = lambda: False
        engine._ble_host_round()
        self.assertIs(engine.bluetooth_worker, alive)
        self.assertEqual(radio.tuned, [])                              # the tuner is never touched

        # A snapshot session starts the reader with the engine: an idle
        # controller would be reset, and the receiver with it.
        eager, eager_state, _ = self.engine("PANO")
        eager.configure_observers(bluetooth=lambda state, lock: Reader(), bluetooth_at_start=True)
        eager._start_observers()
        eager.bluetooth_worker.join(timeout=5)
        self.assertEqual(len(started), 2)
        lazy, _, _ = self.engine("PANO")
        lazy.configure_observers(bluetooth=lambda state, lock: Reader())
        lazy._start_observers()
        self.assertIsNone(lazy.bluetooth_worker)
        off, _, _ = self.engine("PANO")
        off.configure_observers(bluetooth=None, bluetooth_at_start=True)
        off._start_observers()
        self.assertEqual(off.state.bt_status, {})

        def refused(state, lock):
            raise OSError("the AC1200's Bluetooth function is not bound (btusb)")

        engine.bluetooth_worker, engine._bluetooth_factory = None, refused
        engine._ble_host_round()
        self.assertIn("not bound", state.bt_status["error"])


if __name__ == "__main__":
    unittest.main()
