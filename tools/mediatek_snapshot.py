#!/usr/bin/env python3
"""Prepare, build and keep the pinned MT7921 snapshot driver; never install it."""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

REVISION = "358cd7fbd359f07c1db86c8ff9022c9658b46816"
STOCK_SHA256 = "b94217a951518a9c14095765f367bc5dd7698f2dc033941d6f18fc2ebd6a2ab9"
PATCHED_SHA256 = "df3c6bcc256458953e64a38858c833a4a794e042c175dcce920850f407aab1f3"
FIRMWARE_NAME = "WIFI_RAM_CODE_MT7961_1.bin"
PATCH = Path(__file__).resolve().parents[1] / "patches/mtk79icap/0001-snapshot-only.patch"
MODULES = ("mt76", "mt76_usb", "mt76_connac_lib", "mt792x_lib", "mt792x_usb", "mt7921_common", "mt7921u")
# Build outputs below a build's driver directory, in load order.
MODULE_FILES = ("mt76.ko", "mt76-usb.ko", "mt76-connac-lib.ko", "mt792x-lib.ko", "mt792x-usb.ko",
                "mt7921/mt7921-common.ko", "mt7921/mt7921u.ko")
BUILD_CONFIG = (
    "MT76_USB", "MT76_CONNAC_LIB", "MT792x_LIB", "MT792x_USB", "MT7921_COMMON", "MT7921U",
)
DISABLED_CONFIG = (
    "MT76_SDIO", "MT76x02_LIB", "MT76x02_USB", "MT76x0_COMMON", "MT76x2_COMMON",
    "MT7603E", "MT7615_COMMON", "MT7915E", "MT7996E", "MT7925_COMMON",
    "MT7921E", "MT7921S", "MT76_NPU",
)


def run(args: list[str], *, cwd: Path | None = None, timeout: int = 30) -> str:
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True,
                          timeout=timeout).stdout.strip()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def firmware_bytes(path: Path) -> bytes:
    if path.suffix == ".xz":
        return lzma.decompress(path.read_bytes())
    if path.suffix == ".zst":
        return subprocess.run(["zstd", "-dc", str(path)], check=True,
                              capture_output=True, timeout=30).stdout
    return path.read_bytes()


def installed_firmware_paths(root: Path = Path("/lib/firmware"), *,
                             release: str | None = None, custom: str | None = None) -> list[Path]:
    """Paths the kernel tries: the plain name in every directory, then .xz, then .zst."""
    release = release or platform.release()
    if custom is None:
        parameter = Path("/sys/module/firmware_class/parameters/path")
        custom = parameter.read_text().strip() if parameter.exists() else ""
    directories = ([Path(custom)] if custom else []) + [
        root / "updates" / release, root / "updates", root / release, root,
    ]
    names = (FIRMWARE_NAME, FIRMWARE_NAME + ".xz", FIRMWARE_NAME + ".zst")
    return [path for name in names for directory in directories
            if (path := directory / "mediatek" / name).is_file()]


def adapter_identity(interface: str, sys_root: Path = Path("/sys")) -> dict:
    if not re.fullmatch(r"[a-zA-Z0-9_.:-]+", interface):
        raise ValueError("invalid interface name")
    net = sys_root / "class/net" / interface
    device = (net / "device").resolve(strict=True)
    phy = (net / "phy80211").resolve(strict=True).name
    usb = next((p for p in (device, *device.parents)
                if (p / "idVendor").is_file() and (p / "idProduct").is_file()), None)
    if usb is None:
        raise ValueError(f"{interface}: no USB parent")
    vendor = (usb / "idVendor").read_text().strip().lower()
    product = (usb / "idProduct").read_text().strip().lower()
    driver = (device / "driver").resolve(strict=True).name
    if (vendor, product, driver) != ("0e8d", "7961", "mt7921u"):
        raise ValueError(f"{interface}: expected 0e8d:7961 with mt7921u; got {vendor}:{product} {driver}")
    return {"interface": interface, "phy": phy, "device": str(device),
            "usb_path": str(usb), "usb_id": f"{vendor}:{product}", "driver": driver,
            "speed_mbps": float((usb / "speed").read_text().strip()),
            "iq_node": f"/dev/mt7921_iq_{phy}"}


def source_check(source: Path, *, patched: bool = False) -> None:
    if run(["git", "rev-parse", "HEAD"], cwd=source) != REVISION:
        raise ValueError(f"source must be pinned to {REVISION}")
    changes = run(["git", "-c", "core.quotePath=false", "diff", "--no-ext-diff", "--binary", "HEAD"], cwd=source)
    expected = PATCH.read_text().strip() if patched else ""
    if changes != expected:
        raise ValueError("source tracked changes do not match the required snapshot patch" if patched
                         else "source has tracked changes; use a clean pinned checkout")


def compiler_check(cc: str, kernel_build: Path) -> dict:
    actual = run([cc, "-dumpfullversion", "-dumpversion"])
    machine = run([cc, "-dumpmachine"])
    info = kernel_build / "include/generated/compile.h"
    built_with = info.read_text() if info.exists() else ""
    match = re.search(r'gcc[^\"]*?\)\s+(\d+)\.', built_with, re.I)
    expected_major = int(match.group(1)) if match else None
    major = int(actual.split(".")[0])
    if expected_major is not None and major != expected_major:
        raise ValueError(f"kernel was built with GCC {expected_major}, selected compiler is {actual}")
    # The local kernel uses this flag; test it before the expensive module build.
    subprocess.run([cc, "-fmin-function-alignment=8", "-Werror", "-x", "c", "-c", "-o", os.devnull, "-"],
                   input="int snapshot_probe(void) { return 0; }\n", text=True,
                   check=True, capture_output=True, timeout=30)
    if platform.machine() == "aarch64" and not machine.startswith("aarch64"):
        raise ValueError(f"compiler target {machine} is not aarch64")
    return {"path": cc, "version": actual, "target": machine,
            "kernel_compiler_major": expected_major}


def preflight(args) -> dict:
    report: dict = {"revision": REVISION, "kernel": platform.release(),
                    "patch_sha256": sha256(PATCH.read_bytes()), "blockers": []}
    checks = (("adapter", lambda: adapter_identity(args.interface)),
              ("compiler", lambda: compiler_check(args.cc, args.kernel_build)))
    for name, check in checks:
        try:
            report[name] = check()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            report["blockers"].append(f"{name}: {exc}")
    if args.firmware_input:
        try:
            digest = sha256(firmware_bytes(args.firmware_input))
            report["firmware_input"] = {"path": str(args.firmware_input), "sha256": digest}
            if digest != STOCK_SHA256:
                report["blockers"].append("firmware input does not match the pinned patcher's exact stock bytes")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            report["blockers"].append(f"firmware input: {exc}")
    else:
        report["blockers"].append("provide --firmware-input with the separately verified stock firmware")
    report["installed_firmware"] = []
    for path in installed_firmware_paths():
        report["installed_firmware"].append({"path": str(path), "sha256": sha256(path.read_bytes())})
    report["firmware_precedence_note"] = "Listed in loader path order; updates/custom paths can override the ordinary firmware file. Verify the loaded version after reload."
    report["ready_to_build"] = not report["blockers"]
    report["hardware_validated"] = False
    return report


def prepare(args) -> dict:
    source = args.source.resolve(strict=True)
    source_check(source)
    if args.output.exists():
        raise ValueError("output already exists; choose a fresh build directory")
    run(["git", "clone", "--no-hardlinks", "--no-checkout", str(source), str(args.output)], timeout=120)
    output = args.output.resolve()
    run(["git", "checkout", "--detach", REVISION], cwd=output)
    run(["git", "apply", "--check", str(PATCH)], cwd=output)
    run(["git", "apply", str(PATCH)], cwd=output)
    source_check(output, patched=True)
    result = {"source": str(output), "revision": REVISION, "patch_sha256": sha256(PATCH.read_bytes())}
    if args.firmware_input:
        if sha256(firmware_bytes(args.firmware_input)) != STOCK_SHA256:
            raise ValueError("refusing firmware input with the wrong SHA-256")
        patched = output / FIRMWARE_NAME
        run([sys.executable, str(output / "firmware/mt7961-iq-fw-v65.py"),
             str(args.firmware_input.resolve()), "-o", str(patched)])
        if sha256(patched.read_bytes()) != PATCHED_SHA256:
            raise ValueError("patched firmware SHA-256 mismatch")
        result["patched_firmware"] = str(patched)
    return result


def build(args) -> dict:
    source = args.source.resolve(strict=True)
    source_check(source, patched=True)
    compiler = compiler_check(args.cc, args.kernel_build)
    cflags = f"-include linux/version.h -include {source / 'driver/compat-mt7921.h'}"
    # The pinned shim predates this helper. Use the target kernel's exports,
    # not its version: vendor kernels can backport mac80211 APIs.
    symbols = (args.kernel_build / "Module.symvers").read_text()
    if any(len(fields := line.split()) >= 2 and fields[1] == "ieee80211_txq_aql_pending"
           for line in symbols.splitlines()):
        cflags += " -DMT76_HAVE_IEEE80211_TXQ_AQL_PENDING"
    command = ["make", f"-j{args.jobs}", "-C", str(args.kernel_build),
               f"M={source / 'driver'}", f"CC={args.cc}", "modules",
               f"KCFLAGS={cflags}"]
    if args.modpost:
        command.append(f"MODPOST={args.modpost.resolve(strict=True)}")
    command.extend(f"CONFIG_{name}=m" for name in BUILD_CONFIG)
    command.extend(f"CONFIG_{name}=" for name in DISABLED_CONFIG)
    subprocess.run(command, check=True)
    return {"compiler": compiler, "source": str(source),
            "modules": sorted(str(p) for p in (source / "driver").rglob("*.ko")),
            "installed": False}


def module_release(path: Path) -> str | None:
    """The kernel release a built module was made for, from its vermagic."""
    data = Path(path).read_bytes()
    start = data.find(b"vermagic=")
    if start < 0:
        return None
    words = data[start + len(b"vermagic="):].split(b"\0", 1)[0].split()
    return words[0].decode("ascii", "replace") if words else None


def kept_build_directory(release: str | None = None) -> Path:
    """Where `keep` puts the build for one kernel release, in the user's data directory."""
    configured = os.environ.get("XDG_DATA_HOME", "")
    base = Path(configured) if os.path.isabs(configured) else Path.home() / ".local/share"
    return base / "spectrumhog/mediatek-build" / (release or platform.release())


def keep(args) -> dict:
    """Copy what a session loads out of a built tree: seven modules and the patched firmware.

    Builds are staged under /dev/shm, which a reboot empties. The copy is
    about 1.5 MB and is a valid ``--build`` for the session tool.
    """
    source = args.source.resolve(strict=True)
    source_check(source, patched=True)
    modules = [source / "driver" / name for name in MODULE_FILES]
    firmware = source / FIRMWARE_NAME
    missing = [str(path) for path in (*modules, firmware) if not path.is_file()]
    if missing:
        raise ValueError("build is incomplete: missing %s" % ", ".join(missing))
    if sha256(firmware.read_bytes()) != PATCHED_SHA256:
        raise ValueError("patched firmware SHA-256 mismatch")
    releases = sorted({module_release(path) or "unknown" for path in modules})
    if len(releases) != 1 or releases == ["unknown"]:
        raise ValueError("modules do not name one kernel release: %s" % ", ".join(releases))
    output = args.output or kept_build_directory(releases[0])
    if output.exists() and not args.replace:
        raise ValueError("%s already exists; pass --replace to put this build in its place" % output)
    staging = output.with_name(output.name + ".incoming")
    if staging.exists():
        shutil.rmtree(staging)
    files = []
    for path in (*modules, firmware):
        relative = path.relative_to(source)
        target = staging / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        digest = sha256(path.read_bytes())
        if sha256(target.read_bytes()) != digest:
            raise ValueError(f"copy verification failed: {path}")
        files.append({"path": str(relative), "sha256": digest})
    report = {"revision": REVISION, "patch_sha256": sha256(PATCH.read_bytes()), "kernel": releases[0],
              "files": files, "kept_from": str(source)}
    (staging / "manifest.json").write_text(json.dumps(report, indent=2) + "\n")
    # The complete copy appears under its final name in one step.
    if output.exists():
        shutil.rmtree(output)
    staging.rename(output)
    return {**report, "output": str(output), "installed": False}


def backup(args) -> dict:
    identity = adapter_identity(args.interface)
    if args.output.exists():
        raise ValueError("backup output already exists; refusing to overwrite it")
    sources = installed_firmware_paths()
    if not sources:
        raise ValueError("no installed firmware to preserve")
    for name in MODULES:
        path = Path(run(["modinfo", "-n", name]))
        if not path.is_file():
            raise ValueError(f"installed module file is missing: {name}: {path}")
        sources.append(path)
    args.output.mkdir(parents=True)
    files = []
    for source in sources:
        relative = Path("files") / source.relative_to("/")
        target = args.output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target, follow_symlinks=True)
        digest = sha256(source.read_bytes())
        if sha256(target.read_bytes()) != digest:
            raise ValueError(f"backup verification failed: {source}")
        files.append({"original": str(source), "resolved_original": str(source.resolve()),
                      "backup": str(relative), "sha256": digest})
    report = {"kernel": platform.release(), "adapter": identity, "files": files,
              "note": "Restore the saved firmware; remove only experimental modules installed under updates/spectrumhog; depmod and reload. See docs/operator-manual.md#snapshot-build-and-rollback."}
    (args.output / "manifest.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preflight", "prepare", "build", "keep", "backup"):
        sub = commands.add_parser(name)
        if name in ("preflight", "backup"):
            sub.add_argument("--interface", required=True, help="exact MT7921 interface; never auto-selects")
        if name in ("prepare", "build", "keep"):
            sub.add_argument("--source", type=Path, required=True)
        if name in ("prepare", "backup"):
            sub.add_argument("--output", type=Path, required=True)
        if name == "keep":
            sub.add_argument("--output", type=Path,
                             help="default: the user's data directory, one build per kernel release")
            sub.add_argument("--replace", action="store_true", help="replace a build already kept there")
        if name in ("preflight", "prepare"):
            sub.add_argument("--firmware-input", type=Path)
        if name in ("preflight", "build"):
            sub.add_argument("--cc", default="gcc")
            sub.add_argument("--kernel-build", type=Path,
                             default=Path("/lib/modules") / platform.release() / "build")
        if name == "build":
            sub.add_argument("--jobs", type=int, default=2)
            sub.add_argument("--modpost", type=Path, help="optional isolated wrapper for the kernel's modpost executable")
    args = parser.parse_args(argv)
    try:
        if getattr(args, "jobs", 1) < 1:
            raise ValueError("--jobs must be positive")
        report = globals()[args.command](args)
        print(json.dumps(report, indent=2))
        return 1 if report.get("blockers") else 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"mediatek-snapshot: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
