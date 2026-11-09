#!/usr/bin/env python3
"""Save and restore one unassociated MT7921 interface for a snapshot probe."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

try:
    from .mediatek_snapshot import adapter_identity
except ImportError:  # Direct script execution.
    from mediatek_snapshot import adapter_identity


def run(command: list[str]) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True,
                          timeout=15).stdout.strip()


def interface_type(interface: str) -> str:
    info = run(["iw", "dev", interface, "info"])
    match = re.search(r"^\s*type (\S+)\s*$", info, re.MULTILINE)
    if not match:
        raise ValueError("iw did not report an interface type")
    return match.group(1)


def ensure_single_interface(identity: dict, sys_root: Path = Path("/sys")) -> None:
    peers = [p.name for p in (sys_root / "class/net").iterdir()
             if (p / "phy80211").exists() and
             (p / "phy80211").resolve().name == identity["phy"]]
    if peers != [identity["interface"]]:
        raise ValueError(f"PHY is shared by network interfaces: {peers}")
    # Non-netdev P2P interfaces have no entry under /sys/class/net.
    devices = run(["iw", "dev"])
    match = re.search(rf"^phy#{re.escape(identity['phy'].removeprefix('phy'))}\n(.*?)(?=^phy#|\Z)",
                      devices, re.MULTILINE | re.DOTALL)
    if not match or "Unnamed/non-netdev interface" in match.group(1):
        raise ValueError("cannot prove sole ownership of this PHY's interfaces")


def restore(state_file: Path) -> dict:
    state = json.loads(state_file.read_text())
    if state.get("version") != 1 or state.get("original_type") != "managed":
        raise ValueError("unsupported mode-state file")
    interface = state["adapter"]["interface"]
    identity = adapter_identity(interface)
    if identity["device"] != state["adapter"]["device"]:
        raise ValueError("adapter changed; refusing to restore a different device")
    ensure_single_interface(identity)
    # The controller must close the IQ handle before restoring network mode.
    # The driver independently rejects scans while that handle is still held.
    run(["ip", "link", "set", "dev", interface, "down"])
    run(["iw", "dev", interface, "set", "type", "managed"])
    if state["original_up"]:
        run(["ip", "link", "set", "dev", interface, "up"])
    run(["nmcli", "device", "set", interface, "managed", state["nm_managed"]])
    if interface_type(interface) != "managed":
        raise ValueError("interface did not return to managed mode")
    state["phase"] = "restored"
    state_file.write_text(json.dumps(state, indent=2) + "\n")
    return state


def monitor(interface: str, state_file: Path) -> dict:
    identity = adapter_identity(interface)
    ensure_single_interface(identity)
    if interface_type(interface) != "managed":
        raise ValueError("initial interface must be managed")
    if run(["iw", "dev", interface, "link"]) != "Not connected.":
        raise ValueError("refusing to change an associated interface")
    managed = run(["nmcli", "-g", "GENERAL.NM-MANAGED", "device", "show", interface])
    if managed not in ("yes", "no"):
        raise ValueError("NetworkManager management state is unknown")
    links = json.loads(run(["ip", "-j", "link", "show", "dev", interface]))
    if len(links) != 1 or links[0]["ifname"] != interface:
        raise ValueError("link identity changed")
    state = {"version": 1, "adapter": identity, "original_type": "managed",
             "original_up": "UP" in links[0]["flags"], "nm_managed": managed,
             "phase": "prepared"}
    # An exclusive durable record exists before the first network mutation.
    with state_file.open("x") as stream:
        stream.write(json.dumps(state, indent=2) + "\n")
    try:
        run(["nmcli", "device", "set", interface, "managed", "no"])
        run(["ip", "link", "set", "dev", interface, "down"])
        run(["iw", "dev", interface, "set", "type", "monitor"])
        run(["ip", "link", "set", "dev", interface, "up"])
        if interface_type(interface) != "monitor":
            raise ValueError("interface did not enter monitor mode")
        state["phase"] = "monitor"
        state_file.write_text(json.dumps(state, indent=2) + "\n")
        return state
    except (OSError, ValueError, subprocess.SubprocessError) as original:
        try:
            restore(state_file)
        except (OSError, ValueError, subprocess.SubprocessError) as cleanup:
            raise RuntimeError(f"mode change failed: {original}; restoration failed: {cleanup}; state retained at {state_file}") from original
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("monitor")
    setup.add_argument("--interface", required=True)
    setup.add_argument("--state", type=Path, required=True)
    undo = commands.add_parser("restore")
    undo.add_argument("--state", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = monitor(args.interface, args.state) if args.command == "monitor" else restore(args.state)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"mediatek-mode: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
