# SPDX-License-Identifier: GPL-3.0-or-later
"""Session bring-up and rollback order, with every system command faked."""
import contextlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import mediatek_session as session
from tools.mediatek_snapshot import FIRMWARE_NAME, PATCHED_SHA256, sha256

USB = "/sys/devices/usb1/1-2"
IDENTITY = {"interface": "wlan9", "phy": "phy7", "device": USB + "/1-2:1.3", "usb_path": USB,
            "iq_node": "/dev/mt7921_iq_phy7"}
RELOADED = {**IDENTITY, "interface": "wlan10", "phy": "phy8", "iq_node": "/dev/mt7921_iq_phy8"}
ORIGINAL = b"stock firmware bytes"


class Fixture:
    """A build directory, an effective firmware file and a recording command runner."""

    def __init__(self, root, *, fail=None):
        self.root = Path(root)
        self.build = self.root / "build"
        for name in session.MODULE_FILES:
            path = self.build / "driver" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"module")
        self.patched = self.build / FIRMWARE_NAME
        self.patched.write_bytes(b"patched")
        self.firmware = self.root / "firmware/updates/mediatek" / FIRMWARE_NAME
        self.firmware.parent.mkdir(parents=True)
        self.firmware.write_bytes(ORIGINAL)
        self.state = self.root / "state"
        self.commands = []
        self.fail = fail
        self.loaded = False            # snapshot driver
        self.type = "managed"
        self.holders = []
        self.bluetooth = ["1-2:1.0", "1-2:1.1"]   # currently bound to btusb

    def bind(self, name, bind):
        # Like btusb: the first interface claims and releases its sibling.
        self.commands.append(["bt-bind" if bind else "bt-unbind", name])
        if (name in self.bluetooth) == bind or name != "1-2:1.0":
            raise OSError(16 if bind else 19, "busy" if bind else "no such device")
        self.bluetooth = ["1-2:1.0", "1-2:1.1"] if bind else []

    def run(self, command, timeout=60):
        self.commands.append(command)
        if self.fail and self.fail(command):
            raise subprocess.CalledProcessError(1, command, stderr="simulated failure")
        if command[:2] == ["modprobe", "-r"]:
            self.loaded = False
        if command[0] == "insmod" and command[1].endswith("mt7921u.ko"):
            self.loaded = True
        if command[:3] == ["iw", "dev", "wlan9"] and command[3:] == ["link"]:
            return "Not connected."
        if command[:2] == ["nmcli", "-g"]:
            return "yes"
        return ""

    def monitor(self, interface, state_file):
        self.commands.append(["mode-monitor", interface])
        Path(state_file).write_text(json.dumps({"phase": "monitor"}))
        self.type = "monitor"

    def restore(self, state_file):
        self.commands.append(["mode-restore"])
        Path(state_file).write_text(json.dumps({"phase": "restored"}))
        self.type = "managed"

    @contextlib.contextmanager
    def patched_system(self):
        with contextlib.ExitStack() as stack:
            for target, name, value in (
                    (session, "run", self.run), (session, "is_root", lambda: True),
                    (session, "sha256", lambda data: PATCHED_SHA256 if data == b"patched" else sha256(data)),
                    (session, "snapshot_driver_loaded", lambda: self.loaded),
                    (session, "adapter_identity", lambda interface: IDENTITY),
                    (session, "installed_firmware_paths", lambda: [self.firmware]),
                    (session, "wait_for_interface",
                     lambda usb, need_node=False: RELOADED if self.loaded else IDENTITY),
                    (session, "find_interface", lambda usb: "wlan10" if self.loaded else "wlan9"),
                    (session, "iq_holders", lambda: self.holders),
                    (session, "bluetooth_interfaces", lambda usb: list(self.bluetooth)),
                    (session, "bluetooth_bind", self.bind), (session, "BLUETOOTH_SETTLE_S", 0),
                    (session.mediatek_mode, "ensure_single_interface", lambda identity: None),
                    (session.mediatek_mode, "monitor", self.monitor),
                    (session.mediatek_mode, "restore", self.restore),
                    (session.mediatek_mode, "interface_type", lambda name: self.type)):
                stack.enter_context(patch.object(target, name, value))
            yield self

    def phase(self):
        return json.loads((self.state / "state.json").read_text())["phase"]


class SessionTests(unittest.TestCase):
    def test_start_saves_firmware_before_changes_and_stop_restores_everything(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp).patched_system() as fx:
            state = session.start("wlan9", fx.build, fx.state, bluetooth=False)
            self.assertEqual(state["phase"], "active")
            self.assertFalse(state["bluetooth_in_session"])
            self.assertEqual(state["session_adapter"]["interface"], "wlan10")
            self.assertEqual(fx.firmware.read_bytes(), b"patched")
            self.assertEqual((fx.state / "firmware-original.bin").read_bytes(), ORIGINAL)
            names = [c[0] if c[0] != "nmcli" else " ".join(c[:2] + c[-2:]) for c in fx.commands]
            self.assertEqual(names[:7], ["iw", "nmcli -g show wlan9", "nmcli device managed no",
                                         "bt-unbind", "modprobe", "modprobe", "insmod"])
            self.assertEqual(fx.bluetooth, [])
            self.assertEqual([c[1].rsplit("/", 1)[-1] for c in fx.commands if c[0] == "insmod"],
                             [name.rsplit("/", 1)[-1] for name in session.MODULE_FILES])
            self.assertEqual(fx.commands[-1], ["mode-monitor", "wlan10"])
            with self.assertRaisesRegex(session.SessionError, "run stop first"):
                session.start("wlan9", fx.build, fx.state)
            fx.commands.clear()
            session.stop(fx.state)
            self.assertEqual(fx.firmware.read_bytes(), ORIGINAL)
            self.assertEqual(fx.commands, [["mode-restore"], ["modprobe", "-r", *session.UNLOAD],
                                           ["modprobe", "mt7921u"],
                                           ["bt-bind", "1-2:1.0"],
                                           ["nmcli", "device", "set", "wlan9", "managed", "yes"]])
            self.assertEqual(fx.phase(), "restored")
            self.assertEqual(fx.bluetooth, ["1-2:1.0", "1-2:1.1"])
            fx.commands.clear()
            session.stop(fx.state)             # already restored: nothing to do
            self.assertEqual(fx.commands, [])
            session.start("wlan9", fx.build, fx.state)   # a restored record can be replaced
            self.assertEqual(fx.phase(), "active")

    def test_refusals_change_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp).patched_system() as fx:
            with patch.object(session, "is_root", lambda: False):
                with self.assertRaisesRegex(session.SessionError, "root"):
                    session.start("wlan9", fx.build, fx.state)
            fx.patched.write_bytes(b"something else")
            with self.assertRaisesRegex(session.SessionError, "pinned hash"):
                session.start("wlan9", fx.build, fx.state)
            fx.patched.write_bytes(b"patched")
            (fx.build / "driver/mt76.ko").unlink()
            with self.assertRaisesRegex(session.SessionError, "incomplete"):
                session.start("wlan9", fx.build, fx.state)
            (fx.build / "driver/mt76.ko").write_bytes(b"module")
            fx.loaded = True
            with self.assertRaisesRegex(session.SessionError, "already loaded"):
                session.start("wlan9", fx.build, fx.state)
            fx.loaded = False
            with patch.object(session, "run", lambda command, timeout=60: "Connected to 00:11:22:33:44:55"):
                with self.assertRaisesRegex(session.SessionError, "associated"):
                    session.start("wlan9", fx.build, fx.state)
            compressed = fx.firmware.with_name(FIRMWARE_NAME + ".zst")
            with patch.object(session, "installed_firmware_paths", lambda: [compressed]):
                with self.assertRaisesRegex(session.SessionError, "compressed"):
                    session.start("wlan9", fx.build, fx.state)
            self.assertEqual(fx.commands, [["iw", "dev", "wlan9", "link"],
                                           ["nmcli", "-g", "GENERAL.NM-MANAGED", "device", "show", "wlan9"]])
            self.assertFalse(fx.state.exists())
            self.assertEqual(fx.firmware.read_bytes(), ORIGINAL)

    def test_an_already_patched_firmware_file_is_not_saved_as_original(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp).patched_system() as fx:
            fx.firmware.write_bytes(b"patched")
            with self.assertRaisesRegex(session.SessionError, "already the patched"):
                session.start("wlan9", fx.build, fx.state)
            self.assertFalse(fx.state.exists())
            self.assertEqual(fx.firmware.read_bytes(), b"patched")

    def test_a_busy_driver_at_start_does_not_stick_as_rollback_incomplete(self):
        fail = lambda command: command[:2] == ["modprobe", "-r"]  # noqa: E731
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp, fail=fail).patched_system() as fx:
            with self.assertRaisesRegex(session.SessionError, "rolled back"):
                session.start("wlan9", fx.build, fx.state, bluetooth=False)
            self.assertEqual(fx.phase(), "restored")
            self.assertEqual(fx.firmware.read_bytes(), ORIGINAL)
            self.assertEqual([command for command in fx.commands if command[:2] == ["modprobe", "-r"]],
                             [["modprobe", "-r", *session.UNLOAD]])
            fx.fail = None
            session.start("wlan9", fx.build, fx.state, bluetooth=False)
            self.assertEqual(fx.phase(), "active")

    def test_a_refused_run_leaves_the_recorded_session_alone(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp).patched_system() as fx:
            session.start("wlan9", fx.build, fx.state, bluetooth=False)
            fx.commands.clear()
            with self.assertRaisesRegex(session.SessionError, "run stop first"):
                session.run_command("wlan9", fx.build, fx.state, ["true"], bluetooth=False)
            self.assertEqual(fx.phase(), "active")
            self.assertEqual(fx.firmware.read_bytes(), b"patched")
            self.assertEqual(fx.commands, [])

    def test_failed_module_load_rolls_back_to_the_original_system(self):
        fail = lambda command: command[0] == "insmod" and command[1].endswith("mt792x-lib.ko")  # noqa: E731
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp, fail=fail).patched_system() as fx:
            with self.assertRaisesRegex(session.SessionError, "rolled back"):
                session.start("wlan9", fx.build, fx.state)
            self.assertEqual(fx.firmware.read_bytes(), ORIGINAL)
            self.assertEqual(fx.phase(), "restored")
            self.assertEqual(fx.commands[-4:], [["modprobe", "-r", *session.UNLOAD], ["modprobe", "mt7921u"],
                                                ["bt-bind", "1-2:1.0"],
                                                ["nmcli", "device", "set", "wlan9", "managed", "yes"]])

    def test_stop_refuses_while_the_iq_node_is_open_and_reports_incomplete_rollback(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp).patched_system() as fx:
            session.start("wlan9", fx.build, fx.state)
            fx.holders = [4242]
            fx.commands.clear()
            with self.assertRaisesRegex(session.SessionError, "PID 4242"):
                session.stop(fx.state)
            self.assertEqual(fx.commands, [])
            self.assertEqual(fx.firmware.read_bytes(), b"patched")
            self.assertEqual(fx.phase(), "active")
            fx.holders = []
            fx.fail = lambda command: command[:2] == ["modprobe", "-r"]
            with self.assertRaisesRegex(session.SessionError, "unload: simulated failure"):
                session.stop(fx.state)
            # The remaining steps still ran, and the record says the rollback is not complete.
            self.assertEqual(fx.firmware.read_bytes(), ORIGINAL)
            self.assertEqual(fx.phase(), "rollback-incomplete")
            self.assertTrue(session.status(fx.state)["needs_stop"])
            fx.fail = None
            fx.loaded = False
            session.stop(fx.state)
            self.assertEqual(fx.phase(), "restored")
            report = session.status(fx.state)
            self.assertEqual((report["firmware"], report["needs_stop"], report["interface_type"]),
                             ("original", False, "managed"))

    def test_bluetooth_returns_for_the_session_and_is_released_around_the_rollback(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp).patched_system() as fx:
            state = session.start("wlan9", fx.build, fx.state)
            self.assertTrue(state["bluetooth_in_session"])
            # Unbound for the driver reload, bound again once the monitor is up.
            order = [c[0] for c in fx.commands if c[0] in ("bt-unbind", "bt-bind", "insmod", "mode-monitor")]
            self.assertEqual(order[0], "bt-unbind")
            self.assertEqual(order[-2:], ["mode-monitor", "bt-bind"])
            self.assertEqual(fx.bluetooth, ["1-2:1.0", "1-2:1.1"])
            fx.commands.clear()
            session.stop(fx.state)
            self.assertEqual(fx.commands, [["mode-restore"], ["bt-unbind", "1-2:1.0"],
                                           ["modprobe", "-r", *session.UNLOAD], ["modprobe", "mt7921u"],
                                           ["bt-bind", "1-2:1.0"],
                                           ["nmcli", "device", "set", "wlan9", "managed", "yes"]])
            self.assertEqual(fx.phase(), "restored")
            self.assertEqual(fx.bluetooth, ["1-2:1.0", "1-2:1.1"])

    def test_a_damaged_saved_firmware_copy_is_never_installed(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp).patched_system() as fx:
            session.start("wlan9", fx.build, fx.state)
            (fx.state / "firmware-original.bin").write_bytes(b"damaged")
            with self.assertRaisesRegex(session.SessionError, "recorded hash"):
                session.stop(fx.state)
            self.assertEqual(fx.firmware.read_bytes(), b"patched")
            self.assertEqual(fx.phase(), "rollback-incomplete")

    def test_run_always_rolls_back_and_returns_the_command_status(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp).patched_system() as fx:
            code = session.run_command("wlan9", fx.build, fx.state,
                                       ["sh", "-c", 'test "$HOG_MEDIATEK_INTERFACE" = wlan10 && exit 7'])
            self.assertEqual(code, 7)
            self.assertEqual(fx.phase(), "restored")
            self.assertEqual(fx.firmware.read_bytes(), ORIGINAL)
            # Without a command the session runs hog's workspace on its adapter.
            command = session.workspace_command("wlan10")
            self.assertEqual(command[-5:], ["hog", "--radio", "mediatek", "--wifi-interface", "wlan10"])
            self.assertTrue(command[1].startswith("PYTHONPATH="))
            with self.assertRaises(FileNotFoundError):
                session.run_command("wlan9", fx.build, fx.state, ["/nonexistent/program"])
            self.assertEqual(fx.phase(), "restored")

    def test_interface_and_holder_discovery_follow_the_usb_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            usb = root / "devices/usb1/1-2"
            for name, parent, driver in (("wlan3", usb / "1-2:1.3", "mt7921u"),
                                         ("wlan0", root / "devices/mmc/1", "brcmfmac")):
                parent.mkdir(parents=True)
                drv = root / "drivers" / driver
                drv.mkdir(parents=True, exist_ok=True)
                (parent / "driver").symlink_to(drv)
                net = root / "class/net" / name
                net.mkdir(parents=True)
                (net / "device").symlink_to(parent)
            self.assertEqual(session.find_interface(str(usb.resolve()), root), "wlan3")
            self.assertIsNone(session.find_interface(str((root / "devices/usb1/1-3").resolve()), root))
            proc = root / "proc"
            for pid, target in (("100", "/dev/mt7921_iq_phy7"), ("200", "/dev/null")):
                (proc / pid / "fd").mkdir(parents=True)
                (proc / pid / "fd/3").symlink_to(target)
            (proc / "self").mkdir()
            self.assertEqual(session.iq_holders(proc), [100])
            for name, driver in (("1-2:1.0", "btusb"), ("1-2:1.1", "btusb")):
                (usb / name).mkdir()
                drv = root / "drivers" / driver
                drv.mkdir(exist_ok=True)
                (usb / name / "driver").symlink_to(drv)
            self.assertEqual(session.bluetooth_interfaces(str(usb)), ["1-2:1.0", "1-2:1.1"])


if __name__ == "__main__":
    unittest.main()
