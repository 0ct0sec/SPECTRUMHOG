import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import mediatek_mode as mode

IDENTITY = {"interface": "wlan9", "phy": "phy7", "device": "/sys/devices/usb1/1-2:1.3"}


class ModeTests(unittest.TestCase):
    def test_associated_adapter_refused_before_state_or_network_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "mode.json"
            with patch.object(mode, "adapter_identity", return_value=IDENTITY), patch.object(mode, "ensure_single_interface"), patch.object(mode, "interface_type", return_value="managed"), patch.object(mode, "run", return_value="Connected to 00:11:22:33:44:55") as run:
                with self.assertRaisesRegex(ValueError, "associated"):
                    mode.monitor("wlan9", state)
                self.assertFalse(state.exists())
                self.assertEqual(run.call_args_list[0].args[0], ["iw", "dev", "wlan9", "link"])
                self.assertEqual(run.call_count, 1)

    def test_shared_phy_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            phy = root / "class/ieee80211/phy7"
            phy.mkdir(parents=True)
            for name in ("wlan9", "wlan10"):
                net = root / "class/net" / name
                net.mkdir(parents=True)
                (net / "phy80211").symlink_to(phy)
            with patch.object(mode, "run") as run:
                with self.assertRaisesRegex(ValueError, "shared"):
                    mode.ensure_single_interface(IDENTITY, root)
                run.assert_not_called()

    def test_partial_setup_saves_original_state_then_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "mode.json"
            error = subprocess.CalledProcessError(1, ["iw"])
            returns = ["Not connected.", "yes", json.dumps([{"ifname": "wlan9", "flags": ["UP"]}]), "", "", error]
            with patch.object(mode, "adapter_identity", return_value=IDENTITY), patch.object(mode, "ensure_single_interface"), patch.object(mode, "interface_type", return_value="managed"), patch.object(mode, "run", side_effect=returns), patch.object(mode, "restore") as restore:
                with self.assertRaises(subprocess.CalledProcessError):
                    mode.monitor("wlan9", state)
                restore.assert_called_once_with(state)
                saved = json.loads(state.read_text())
                self.assertEqual(saved["phase"], "prepared")
                self.assertTrue(saved["original_up"])
                self.assertEqual(saved["nm_managed"], "yes")

    def test_restore_refuses_different_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "mode.json"
            state.write_text(json.dumps({"version": 1, "adapter": IDENTITY, "original_type": "managed"}))
            with patch.object(mode, "adapter_identity", return_value={**IDENTITY, "device": "/another/adapter"}), patch.object(mode, "run") as run:
                with self.assertRaisesRegex(ValueError, "different device"):
                    mode.restore(state)
                run.assert_not_called()

    def test_restore_returns_original_link_and_network_manager_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "mode.json"
            state.write_text(json.dumps({"version": 1, "adapter": IDENTITY, "original_type": "managed", "original_up": False, "nm_managed": "no"}))
            with patch.object(mode, "adapter_identity", return_value=IDENTITY), patch.object(mode, "ensure_single_interface"), patch.object(mode, "interface_type", return_value="managed"), patch.object(mode, "run") as run:
                mode.restore(state)
            self.assertEqual([c.args[0] for c in run.call_args_list], [
                ["ip", "link", "set", "dev", "wlan9", "down"],
                ["iw", "dev", "wlan9", "set", "type", "managed"],
                ["nmcli", "device", "set", "wlan9", "managed", "no"],
            ])
            self.assertEqual(json.loads(state.read_text())["phase"], "restored")


if __name__ == "__main__":
    unittest.main()
