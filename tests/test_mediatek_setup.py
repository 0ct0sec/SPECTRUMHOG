import importlib.util
import lzma
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("mediatek_snapshot_setup", Path(__file__).resolve().parents[1] / "tools/mediatek_snapshot.py")
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


class SetupTests(unittest.TestCase):
    def make_adapter(self, root, *, vendor="0e8d", product="7961", driver="mt7921u"):
        usb = root / "devices/usb1/1-1.4"
        device = usb / "1-1.4:1.3"
        device.mkdir(parents=True)
        drv = root / "bus/usb/drivers" / driver
        drv.mkdir(parents=True)
        (device / "driver").symlink_to(drv)
        for name, value in (("idVendor", vendor), ("idProduct", product), ("speed", "480")):
            (usb / name).write_text(value)
        net = root / "class/net/wlan9"
        net.mkdir(parents=True)
        phy = root / "class/ieee80211/phy7"
        phy.mkdir(parents=True)
        (net / "device").symlink_to(device)
        (net / "phy80211").symlink_to(phy)
        return device

    def test_adapter_uses_exact_interface_and_usb_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            device = self.make_adapter(root)
            result = setup.adapter_identity("wlan9", root)
            self.assertEqual(result["device"], str(device))
            self.assertEqual(result["iq_node"], "/dev/mt7921_iq_phy7")
            self.assertEqual(result["speed_mbps"], 480)
            with self.assertRaises(FileNotFoundError):
                setup.adapter_identity("wlan0", root)

    def test_wrong_network_adapter_is_rejected(self):
        for changes in ({"vendor": "1234"}, {"product": "0001"}, {"driver": "brcmfmac"}):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.make_adapter(root, **changes)
                with self.assertRaisesRegex(ValueError, "expected 0e8d:7961"):
                    setup.adapter_identity("wlan9", root)
        with self.assertRaises(ValueError):
            setup.adapter_identity("../../wlan0")

    def test_firmware_hash_is_of_decompressed_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stock.bin.xz"
            path.write_bytes(lzma.compress(b"exact stock bytes"))
            self.assertEqual(setup.firmware_bytes(path), b"exact stock bytes")
            self.assertNotEqual(setup.sha256(setup.firmware_bytes(path)), setup.STOCK_SHA256)

    def test_firmware_inventory_includes_precedence_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = []
            for directory in (root / "custom", root / "updates/test-kernel", root / "updates", root / "test-kernel", root):
                path = directory / "mediatek" / setup.FIRMWARE_NAME
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(str(path).encode())
                paths.append(path)
            self.assertEqual(setup.installed_firmware_paths(root, release="test-kernel", custom=str(root / "custom")), paths)

    def test_a_plain_firmware_file_beats_an_earlier_compressed_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compressed = root / "updates/mediatek" / (setup.FIRMWARE_NAME + ".zst")
            plain = root / "mediatek" / setup.FIRMWARE_NAME
            xz = root / "updates/mediatek" / (setup.FIRMWARE_NAME + ".xz")
            for path in (compressed, plain, xz):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"firmware")
            self.assertEqual(setup.installed_firmware_paths(root, release="test-kernel", custom=""),
                             [plain, xz, compressed])

    def test_source_pin_and_patch_must_both_match(self):
        with patch.object(setup, "run", side_effect=["wrong"]):
            with self.assertRaisesRegex(ValueError, "pinned"):
                setup.source_check(Path("/tmp/source"))
        with patch.object(setup, "run", side_effect=[setup.REVISION, ""]):
            with self.assertRaisesRegex(ValueError, "required snapshot patch"):
                setup.source_check(Path("/tmp/source"), patched=True)
        with patch.object(setup, "run", side_effect=[setup.REVISION, setup.PATCH.read_text().strip()]):
            setup.source_check(Path("/tmp/source"), patched=True)

    def test_compiler_major_mismatch_fails_before_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header = root / "include/generated/compile.h"
            header.parent.mkdir(parents=True)
            header.write_text('#define LINUX_COMPILER "aarch64-linux-gnu-gcc (Debian 14.2.0-19) 14.2.0, GNU ld 2.44"')
            with patch.object(setup, "run", side_effect=["12.2.0", "aarch64-linux-gnu"]):
                with self.assertRaisesRegex(ValueError, "GCC 14"):
                    setup.compiler_check("gcc", root)

    def test_preflight_does_not_treat_build_readiness_as_validation(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            firmware = Path(tmp) / "stock.bin"
            firmware.write_bytes(b"wrong firmware")
            args = SimpleNamespace(interface="wlan9", cc="gcc", kernel_build=Path(tmp), firmware_input=firmware)
            with patch.object(setup, "adapter_identity", return_value={"interface": "wlan9"}), patch.object(setup, "compiler_check", return_value={"version": "14.2.0"}):
                report = setup.preflight(args)
            self.assertFalse(report["ready_to_build"])
            self.assertFalse(report["hardware_validated"])
            self.assertIn("exact stock bytes", report["blockers"][0])


if __name__ == "__main__":
    unittest.main()
