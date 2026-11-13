# SPDX-License-Identifier: GPL-3.0-or-later
"""C5 and host Bluetooth observations keep their own units and lifetimes."""
import struct
import time
import unittest
from unittest.mock import Mock, patch

from hog import actions, bluetooth
from hog.app import App
from hog.engine import configure_start
from hog.mediatek import PROFILE as MEDIATEK_PROFILE
from hog.proto import DeviceInfo, GfskPacket
from hog.radios import C5_PROFILE, ReceiverRoute


ADDRESS = "66:55:44:33:22:11"
IDENTITY = (ADDRESS, False)
RAW_ADDRESS = bytes.fromhex("112233445566")


def host_payload(rssi=-60):
    data = b"\x05\x09Host\x03\x03\x0d\x18"
    body = b"\x02\x01\x00\x00" + RAW_ADDRESS + bytes([len(data)]) + data + struct.pack("b", rssi)
    return struct.pack("<d", 0.0) + b"\x04\x3e" + bytes([len(body)]) + body


class ReceiverBluetoothTests(unittest.TestCase):
    def app(self):
        app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(app.scr.out.close)
        configure_start(app.state, "2.4", "BLE")
        radios = {}
        for profile in (C5_PROFILE, MEDIATEK_PROFILE):
            radio = Mock(profile=profile, bytes_in=0, port_name="fixture")
            radio.open.return_value = DeviceInfo(family=profile.key)
            radio.temperature.return_value = None
            radios[profile.key] = radio
        app.engine.configure_receivers(tuple(
            ReceiverRoute(radio.profile, lambda radio=radio: radio, validated=True)
            for radio in radios.values()))
        app.engine._connect()
        return app, radios["c5"]

    def catch_c5(self, app, radio, rssi=-20):
        body = RAW_ADDRESS + b"\x03\x09C5"
        packet = GfskPacket(1, 1, 1, rssi, 0, 250000, 0, bytes([0, len(body)]) + body)
        radio.gfsk_iter.return_value = iter([packet])
        app.engine._ble_round()

    def test_same_advertiser_keeps_receiver_levels_counts_and_fields(self):
        for first in ("c5", "host"):
            with self.subTest(first=first):
                app, radio = self.app()
                s = app.state
                worker = bluetooth.BluetoothWorker(s, app.lock, "hci9")
                app.engine.bluetooth_worker = worker
                worker.start = Mock()
                worker.stop = Mock()
                with patch("hog.bluetooth.oui.vendor", return_value=""):
                    if first == "host":
                        worker._record(2, host_payload())
                    self.catch_c5(app, radio)
                    if first == "c5":
                        # UUID parsing previously raised KeyError('services')
                        # when the C5 had created this advertiser's entry.
                        worker._record(2, host_payload())
                    self.catch_c5(app, radio, -40)
                    worker._record(2, host_payload(-80))
                    worker._record(2, host_payload(-66))
                c5, host = s.ble_devices[IDENTITY], s.bt_devices[IDENTITY]
                self.assertIsNot(c5, host)
                self.assertEqual((c5["name"], host["name"]), ("C5", "Host"))
                self.assertAlmostEqual(c5["rssi"], -26)
                self.assertAlmostEqual(host["rssi"], -66)
                self.assertEqual((c5["count"], host["count"], s.ble_packets, s.bt_packets), (2, 3, 2, 3))
                self.assertEqual(host["services"], ["180d"])
                self.assertNotIn("services", c5)
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("dBFS", text)
                self.assertRegex(text, r"66:55:44:33:22:11 +ADV_IND +-26.0 +2")
                self.assertIn("packets 2", text)
                self.assertNotIn("Host", text)

                app.handle_key("F3")
                app.engine._drain_cmds()
                app.draw()
                app.engine._apply("mode", ("BLE",))
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("1 device | 3 reports", text)
                self.assertIn("dBm", text)
                self.assertIn("Heart Rate", text)
                self.assertIn("Host", text)
                self.assertEqual(app._bluetooth_rows()[0]["rssi"], -66)
                app.handle_key("ENTER")
                app.draw()
                self.assertIn("-66 dBm, 3 reports", app.scr.dump_text())
                app.handle_key("ESC")

                app.handle_key("F3")
                app.engine._drain_cmds()
                app.draw()
                self.assertEqual(s.profile, C5_PROFILE)
                self.assertIn("dBFS", app.scr.dump_text())
                self.assertNotIn("Host", app.scr.dump_text())
                worker.start.assert_not_called()
                worker.stop.assert_not_called()

    def test_c5_expiry_leaves_host_observations_and_counter_alone(self):
        app, radio = self.app()
        self.catch_c5(app, radio)
        worker = bluetooth.BluetoothWorker(app.state, app.lock, "hci9")
        with patch("hog.bluetooth.oui.vendor", return_value=""):
            worker._record(2, host_payload())
        app.state.ble_devices[IDENTITY]["last"] = time.time() - 90
        app.state.bt_devices[IDENTITY]["last"] = time.time() - 90
        radio.gfsk_iter.return_value = iter([])
        app.engine._ble_round()
        self.assertEqual(app.state.ble_devices, {})
        self.assertIn(IDENTITY, app.state.bt_devices)
        self.assertEqual((app.state.ble_packets, app.state.bt_packets), (1, 1))

    def test_snapshot_list_views_offer_and_apply_receiver_switching(self):
        for mode in ("WIFI", "BLE"):
            with self.subTest(mode=mode):
                app, _ = self.app()
                app.engine._apply("receiver", ("mediatek",))
                app.engine._apply("mode", (mode,))
                groups = actions.feature_groups(app.state)
                self.assertIn("Next receiver", [action.label for _, entries in groups for action in entries])
                app.handle_key("F3")
                self.assertIsNotNone(app._receiver_request)
                app.engine._drain_cmds()
                app.draw()
                self.assertEqual(app.state.profile, C5_PROFILE)
                self.assertIsNone(app._receiver_request)

    def test_host_expiry_leaves_c5_observations_and_counter_alone(self):
        app, radio = self.app()
        self.catch_c5(app, radio)
        process = Mock(returncode=0)
        process.stdout.fileno.return_value = 123
        worker = bluetooth.BluetoothWorker(app.state, app.lock, "hci9", command=["fixture"],
                                           popen=lambda *_args, **_kwargs: process)
        with patch("hog.bluetooth.oui.vendor", return_value=""):
            worker._record(2, host_payload())
        for devices in (app.state.ble_devices, app.state.bt_devices):
            devices[IDENTITY]["last"] = time.time() - 180
        with patch("hog.bluetooth.oui.preload"), \
                patch("hog.bluetooth.time.monotonic", side_effect=(0.0, 5.0, 5.0)), \
                patch("hog.bluetooth.select.select", return_value=([123], [], [])), \
                patch("hog.bluetooth.os.read", side_effect=(b"\x00", b"")):
            worker.run()
        self.assertEqual(app.state.bt_devices, {})
        self.assertIn(IDENTITY, app.state.ble_devices)
        self.assertEqual((app.state.ble_packets, app.state.bt_packets), (1, 1))


if __name__ == "__main__":
    unittest.main()
