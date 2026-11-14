import importlib.util
import json
import lzma
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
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

    def make_build(self, root, release="7.9.9-test"):
        build = root / "build"
        for name in setup.MODULE_FILES:
            path = build / "driver" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\0vermagic=" + release.encode() + b" SMP preempt mod_unload\0" + name.encode())
        (build / setup.FIRMWARE_NAME).write_bytes(b"patched firmware")
        (build / "driver/mt76.o").write_bytes(b"an object file no session loads")
        return build

    def test_build_uses_native_aql_helper_only_when_target_kernel_exports_it(self):
        for symbols, native in (("0x1234\tieee80211_txq_aql_pending\tnet/mac80211/mac80211\tEXPORT_SYMBOL\n", True),
                                ("0x1234\tieee80211_txq_airtime_check\tnet/mac80211/mac80211\tEXPORT_SYMBOL\n", False),
                                ("0x1234\tieee80211_txq_aql_pending_other\tother\tEXPORT_SYMBOL\n", False)):
            with self.subTest(native=native, symbols=symbols), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(setup, "source_check"), patch.object(setup, "compiler_check"), \
                    patch.object(setup.subprocess, "run") as execute:
                root = Path(tmp)
                (root / "Module.symvers").write_text(symbols)
                setup.build(SimpleNamespace(source=root, kernel_build=root, cc="gcc", jobs=2, modpost=None))
                command = execute.call_args.args[0]
                flags = next(arg for arg in command if arg.startswith("KCFLAGS="))
                self.assertEqual("-DMT76_HAVE_IEEE80211_TXQ_AQL_PENDING" in flags, native)
                self.assertIn("compat-mt7921.h", flags)

    def test_keep_copies_only_what_a_session_loads(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(setup, "source_check") as checked, \
                patch.object(setup, "PATCHED_SHA256", setup.sha256(b"patched firmware")):
            root = Path(tmp)
            build = self.make_build(root)
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                report = setup.keep(SimpleNamespace(source=build, output=None, replace=False))
            checked.assert_called_once_with(build.resolve(), patched=True)
            # One directory per kernel release, named by the modules themselves.
            kept = root / "data/spectrumhog/mediatek-build/7.9.9-test"
            self.assertEqual(report["output"], str(kept))
            wanted = [setup.FIRMWARE_NAME, *("driver/" + name for name in setup.MODULE_FILES)]
            self.assertEqual(sorted(str(path.relative_to(kept)) for path in kept.rglob("*") if path.is_file()),
                             sorted(["manifest.json", *wanted]))
            for name in wanted:
                self.assertEqual((kept / name).read_bytes(), (build / name).read_bytes())
            manifest = json.loads((kept / "manifest.json").read_text())
            self.assertEqual((manifest["kernel"], manifest["revision"]), ("7.9.9-test", setup.REVISION))
            self.assertEqual({entry["path"]: entry["sha256"] for entry in manifest["files"]},
                             {name: setup.sha256((build / name).read_bytes()) for name in wanted})
            with self.assertRaisesRegex(ValueError, "--replace"):
                setup.keep(SimpleNamespace(source=build, output=kept, replace=False))
            (build / "driver/mt76.ko").write_bytes(b"\0vermagic=7.9.9-test SMP\0rebuilt")
            setup.keep(SimpleNamespace(source=build, output=kept, replace=True))
            self.assertTrue((kept / "driver/mt76.ko").read_bytes().endswith(b"rebuilt"))
            self.assertEqual([path.name for path in kept.parent.iterdir()], ["7.9.9-test"])

    def test_keep_refuses_a_build_it_cannot_vouch_for(self):
        def spoil_module(build):
            (build / "driver/mt7921/mt7921u.ko").unlink()

        def spoil_firmware(build):
            (build / setup.FIRMWARE_NAME).write_bytes(b"some other firmware")

        def spoil_release(build):
            (build / "driver/mt76-usb.ko").write_bytes(b"\0vermagic=6.1.0-other SMP\0")

        def spoil_vermagic(build):
            for name in setup.MODULE_FILES:
                (build / "driver" / name).write_bytes(b"not a module")

        for spoil, message in ((spoil_module, "incomplete"), (spoil_firmware, "SHA-256 mismatch"),
                               (spoil_release, "one kernel release"), (spoil_vermagic, "one kernel release")):
            with self.subTest(message=message, spoil=spoil.__name__), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(setup, "source_check"), \
                    patch.object(setup, "PATCHED_SHA256", setup.sha256(b"patched firmware")):
                root = Path(tmp)
                build = self.make_build(root)
                spoil(build)
                with self.assertRaisesRegex(ValueError, message):
                    setup.keep(SimpleNamespace(source=build, output=root / "kept", replace=False))
                self.assertFalse((root / "kept").exists())

    def test_kept_builds_live_in_the_users_data_directory(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": "/srv/data"}):
            self.assertEqual(setup.kept_build_directory("7.1.4-test"),
                             Path("/srv/data/spectrumhog/mediatek-build/7.1.4-test"))
        # A relative XDG_DATA_HOME is not valid and is ignored.
        with patch.dict(os.environ, {"XDG_DATA_HOME": "relative"}), \
                patch.object(setup.Path, "home", return_value=Path("/home/someone")):
            self.assertEqual(setup.kept_build_directory("7.1.4-test"),
                             Path("/home/someone/.local/share/spectrumhog/mediatek-build/7.1.4-test"))
        with patch.dict(os.environ, {"XDG_DATA_HOME": "/srv/data"}), \
                patch.object(setup.platform, "release", return_value="7.2.0-running"):
            self.assertEqual(setup.kept_build_directory().name, "7.2.0-running")

    def test_preflight_does_not_treat_build_readiness_as_validation(self):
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
