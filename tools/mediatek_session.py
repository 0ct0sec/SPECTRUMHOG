#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bring the built MT7921 snapshot driver up for one session, and roll it back.

    sudo tools/mediatek_session.py run --interface wlan1 --build /dev/shm/mtk79-build \\
        -- python3 -m hog --radio mediatek --wifi-interface wlan1
    sudo tools/mediatek_session.py start --interface wlan1 --build /dev/shm/mtk79-build
    tools/mediatek_session.py status
    sudo tools/mediatek_session.py stop

``start`` saves the effective firmware file and the adapter's NetworkManager
state, then loads the seven built modules straight from the build directory
with the patched firmware at the effective loader path, and leaves the adapter
as the PHY's only interface in monitor mode. Nothing is written under
/lib/modules. ``stop`` restores the saved firmware bytes, the distribution
modules, managed mode and NetworkManager's state, verifying each. ``run`` does
both around one command and rolls that session back. A start it refuses,
because another session is recorded, does not stop that session. Without a
command it runs the
hog AC1200 workspace. The card's own Bluetooth function (btusb on the same
USB device) is unbound around every driver reload, because its recovery
resets the whole device. ``run`` binds it again once the snapshot driver is
up, so the workspace can list Bluetooth devices (``--no-bluetooth`` leaves it
unbound), and waits until the controller answers before it sets the receiver
up: the resets a silent controller causes then happen first.
``start`` leaves it unbound unless ``--bluetooth`` is given: nothing
scans after it returns, and the first command to a controller that has idled
for about two minutes resets the card under the session.

``--build`` is a built tree or the copy ``mediatek_snapshot.py keep`` made of
one; modules built for another kernel release are refused before any change.

The state directory must survive a reboot: a session interrupted by one leaves
the patched firmware on disk until ``stop`` restores the saved file. A
successful start validates neither RF coverage nor any automatic route.
A stock-only marker in the default state directory blocks driver replacement
on hosts where a live driver swap is unsafe. Status and rollback still work.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import pwd
import re
import signal
import subprocess
import sys
import time

try:
    from . import mediatek_mode
    from .mediatek_snapshot import (FIRMWARE_NAME, MODULE_FILES, PATCHED_SHA256, adapter_identity,
                                    installed_firmware_paths, module_release, sha256)
except ImportError:  # Direct script execution.
    sys.path.insert(1, str(Path(__file__).resolve().parents[1]))    # hog, for its HCI relay
    import mediatek_mode
    from mediatek_snapshot import (FIRMWARE_NAME, MODULE_FILES, PATCHED_SHA256, adapter_identity,
                                   installed_firmware_paths, module_release, sha256)
from hog import hci_helper

DEFAULT_STATE = Path("/var/lib/spectrumhog/mediatek-session")
STOCK_ONLY = DEFAULT_STATE / "stock-only"
# Module names in unload order; MODULE_FILES is the load order.
UNLOAD = ("mt7921u", "mt7921_common", "mt792x_usb", "mt792x_lib", "mt76_connac_lib", "mt76_usb", "mt76")
SNAPSHOT_PARAMETER = Path("/sys/module/mt7921_common/parameters/iq_snapshot_only")
SYS = Path("/sys")
PROC = Path("/proc")
INTERFACE_WAIT_S = 20.0
BTUSB = Path("/sys/bus/usb/drivers/btusb")
# From the bind to a controller that answers: 0.6 s when its setup just works,
# 13.7 s when the kernel reset the card twice on the way (wait_for_bluetooth).
BLUETOOTH_WAIT_S = 40.0


class SessionError(Exception):
    pass


def run(command, timeout=60):
    return subprocess.run(command, check=True, capture_output=True, text=True,
                          timeout=timeout).stdout.strip()


def is_root():
    return os.geteuid() == 0


def snapshot_driver_loaded():
    try:
        return SNAPSHOT_PARAMETER.read_text().strip() == "Y"
    except OSError:
        return False


def find_interface(usb_path, sys_root=None):
    """The mt7921u network interface of one USB device; names can change on reload."""
    root = sys_root or SYS
    try:
        entries = sorted((root / "class/net").iterdir())
    except OSError:
        return None
    for net in entries:
        try:
            device = (net / "device").resolve(strict=True)
            if (str(device).startswith(usb_path.rstrip("/") + "/") or str(device) == usb_path) \
                    and (device / "driver").resolve(strict=True).name == "mt7921u":
                return net.name
        except OSError:
            continue
    return None


def wait_for_interface(usb_path, *, need_node=False, deadline_s=None, sleep=time.sleep):
    deadline = time.monotonic() + (INTERFACE_WAIT_S if deadline_s is None else deadline_s)
    while True:
        name = find_interface(usb_path)
        if name is not None:
            try:
                identity = adapter_identity(name)
                if not need_node or Path(identity["iq_node"]).exists():
                    return identity
            except (OSError, ValueError):
                pass
        if time.monotonic() >= deadline:
            raise SessionError("the adapter's interface did not appear after the driver reload")
        sleep(0.25)


def bluetooth_interfaces(usb_path):
    """USB interfaces of the same adapter bound to btusb (the card's own Bluetooth half).

    Measured on the board on 2026-11-10: reloading the Wi-Fi driver resets the
    USB device, the Bluetooth half then fails its setup and, about 4.6 s after
    the reload, resets the device again. That second reset re-probes the Wi-Fi
    function under an open snapshot session: new PHY, new IQ node, interface
    back in managed mode. Unbinding btusb for the session prevents it.
    """
    found = []
    try:
        children = sorted(Path(usb_path).iterdir())
    except OSError:
        return found
    for child in children:
        try:
            if (child / "driver").resolve(strict=True).name == "btusb":
                found.append(child.name)
        except OSError:
            continue
    return found


def bluetooth_bind(name, bind):
    (BTUSB / ("bind" if bind else "unbind")).write_text(name)


def bluetooth_controller(usb_path, sys_root=None):
    """Index of the HCI controller on one USB device, or None while it is away."""
    try:
        entries = sorted(((sys_root or SYS) / "class/bluetooth").iterdir())
    except OSError:
        return None
    for entry in entries:
        if not re.fullmatch(r"hci\d+", entry.name):
            continue
        try:
            device = str((entry / "device").resolve(strict=True))
        except OSError:
            continue
        if device.startswith(usb_path.rstrip("/") + "/"):
            return int(entry.name[3:])
    return None


def bluetooth_answers(index):
    """One read-only HCI command; False while the controller is away, being set up or silent."""
    try:
        controller = hci_helper.Controller(index)
    except OSError:
        return False
    try:
        controller.command(hci_helper.OGF_INFO, hci_helper.OCF_READ_BD_ADDR)
        return True
    except OSError:     # ENETDOWN until its setup has finished; TimeoutError when silent
        return False
    finally:
        controller.sock.close()


def wait_for_bluetooth(usb_path, *, deadline_s=None, sleep=time.sleep):
    """Wait until the card's Bluetooth controller answers; its index, or None.

    Measured on the board on 2026-11-13, in two of four sessions: the
    controller stopped answering right after btusb bound it, and the kernel
    reset the whole USB device. Once that was during btusb's own setup
    (``Opcode 0x0c03 failed: -110``, reset 4.6 s after the bind), when a fixed
    3 s wait had already called the session active and its receiver was then
    re-probed. Once it was 0.5 s after a setup that had succeeded: a command
    (this wait's, by its timing) went unanswered, the card was reset, the
    next setup failed and it was reset again; the controller was up 13.7 s
    after the bind. In the other two sessions the setup took 0.12 s and
    nothing was reset. What predicts the silence is not known; the time since
    the controller's previous setup does not.

    A controller that answers a command has finished its setup, with or
    without those resets, and whatever the Wi-Fi function is by then stays.
    The command is sent here on purpose: hog's relay would send the same one
    a second later, with the receiver already open.
    """
    deadline = time.monotonic() + (BLUETOOTH_WAIT_S if deadline_s is None else deadline_s)
    while True:
        index = bluetooth_controller(usb_path)
        if index is not None and bluetooth_answers(index):
            return index
        if time.monotonic() >= deadline:
            return None
        sleep(0.5)


def iq_holders(proc_root=None):
    """PIDs with an MT7921 IQ node open; the driver cannot unload under them."""
    holders = []
    for entry in (proc_root or PROC).iterdir():
        if not entry.name.isdigit():
            continue
        try:
            for fd in (entry / "fd").iterdir():
                if os.readlink(fd).startswith("/dev/mt7921_iq_"):
                    holders.append(int(entry.name))
                    break
        except OSError:
            continue
    return sorted(holders)


def _publish(temporary, destination):
    """Persist the rename before proceeding to the next hardware change."""
    temporary.replace(destination)
    directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _save(state_dir, state):
    temporary = state_dir / "state.json.tmp"
    with temporary.open("w") as stream:
        stream.write(json.dumps(state, indent=2, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    _publish(temporary, state_dir / "state.json")


def _load(state_dir):
    try:
        state = json.loads((state_dir / "state.json").read_text())
    except FileNotFoundError:
        return None
    if state.get("version") != 1 or "firmware_path" not in state or "adapter" not in state:
        raise SessionError("unsupported session state in %s" % state_dir)
    return state


def _install(source, destination):
    """Replace one firmware file atomically with world-readable bytes."""
    temporary = destination.with_name(destination.name + ".spectrumhog-tmp")
    data = Path(source).read_bytes()
    with temporary.open("wb") as stream:
        stream.write(data)
        os.fchmod(stream.fileno(), 0o644)
        stream.flush()
        os.fsync(stream.fileno())
    _publish(temporary, destination)
    return sha256(data)


def _owner(name):
    if not name:
        return None
    try:
        entry = pwd.getpwnam(name)
    except KeyError as exc:
        raise SessionError("unknown --owner user %s" % name) from exc
    return {"name": entry.pw_name, "uid": entry.pw_uid, "gid": entry.pw_gid, "home": entry.pw_dir}


def start(interface, build, state_dir, owner=None, log=lambda message: None, *, bluetooth=True):
    """Load the snapshot driver for `interface`; roll back on any failure.

    With ``bluetooth`` the card's Bluetooth function returns to btusb after
    the driver reload and before the receiver is set up. Usually the
    controller is set up in 0.12 s without a device reset (2026-11-10, a
    passive scan then ran beside 39 snapshots); sometimes it stops answering
    and the kernel resets the card, twice in one bring-up on 2026-11-13. So
    monitor mode and the IQ node's owner are applied to the adapter that
    exists once the controller answers. ``--no-bluetooth`` avoids the bind.
    """
    if STOCK_ONLY.exists():
        raise SessionError("stock-only mode (%s) blocks driver replacement. Use --radio ac1200." % STOCK_ONLY)
    if not is_root():
        raise SessionError("start needs root (modules, firmware and interface mode)")
    build, state_dir = Path(build), Path(state_dir)
    owner = _owner(owner)
    modules = [build / "driver" / name for name in MODULE_FILES]
    patched = build / FIRMWARE_NAME
    missing = [str(path) for path in (*modules, patched) if not path.is_file()]
    if missing:
        raise SessionError("build directory is incomplete: missing %s" % ", ".join(missing))
    if sha256(patched.read_bytes()) != PATCHED_SHA256:
        raise SessionError("patched firmware in the build directory does not have the pinned hash")
    # A kept build outlives a reboot into another kernel. Its modules would
    # only be refused after the distribution driver had been unloaded.
    built_for = sorted({module_release(path) or "unknown" for path in modules} - {platform.release()})
    if built_for:
        raise SessionError("the build is for kernel %s and this is %s; build the driver for this kernel"
                           % (", ".join(built_for), platform.release()))
    if (state_dir / "state.json.tmp").exists():
        raise SessionError("unfinished session update in %s. Check status and the saved firmware before a new start"
                           % state_dir)
    previous = _load(state_dir)
    if previous is not None and previous.get("phase") != "restored":
        raise SessionError("a session is recorded as %s in %s; run stop first" % (previous.get("phase"), state_dir))
    if snapshot_driver_loaded():
        raise SessionError("a snapshot driver is already loaded without a recorded session")
    identity = adapter_identity(interface)
    mediatek_mode.ensure_single_interface(identity)
    if run(["iw", "dev", interface, "link"]) != "Not connected.":
        raise SessionError("refusing to replace the driver of an associated interface")
    managed = run(["nmcli", "-g", "GENERAL.NM-MANAGED", "device", "show", interface])
    if managed not in ("yes", "no"):
        raise SessionError("NetworkManager management state is unknown")
    effective = installed_firmware_paths()
    if not effective:
        raise SessionError("no installed MT7961 firmware file was found")
    firmware_path = effective[0]
    if firmware_path.name != FIRMWARE_NAME:
        raise SessionError("the effective firmware %s is compressed; this tool only replaces a plain file" % firmware_path)
    original = firmware_path.read_bytes()
    if sha256(original) == PATCHED_SHA256:
        raise SessionError("the installed firmware is already the patched image; refusing to save it as the original")
    state_dir.mkdir(parents=True, exist_ok=True)
    saved = state_dir / "firmware-original.bin"
    with saved.open("wb") as stream:
        stream.write(original)
        stream.flush()
        os.fsync(stream.fileno())
    (state_dir / "mode.json").unlink(missing_ok=True)
    state = {"version": 1, "adapter": identity, "firmware_path": str(firmware_path),
             "firmware_sha256": sha256(original), "nm_managed": managed, "build": str(build),
             "bluetooth_interfaces": bluetooth_interfaces(identity["usb_path"]),
             "owner": owner["name"] if owner else None, "started_unix": time.time(),
             "phase": "prepared", "errors": []}
    # The durable record and the saved firmware exist before the first change.
    _save(state_dir, state)
    try:
        run(["nmcli", "device", "set", interface, "managed", "no"])
        for name in state["bluetooth_interfaces"]:
            # btusb claims its sibling interfaces from the first one, so
            # releasing that one releases them all.
            if name in bluetooth_interfaces(identity["usb_path"]):
                bluetooth_bind(name, False)
        log("unloading the distribution driver")
        run(["modprobe", "-r", *UNLOAD])
        state["phase"] = "firmware"
        _save(state_dir, state)
        if _install(patched, firmware_path) != PATCHED_SHA256:
            raise SessionError("patched firmware changed while installing")
        run(["modprobe", "mac80211"])
        log("loading the snapshot driver from %s" % build)
        for module in modules:
            run(["insmod", str(module)])
        state["phase"] = "loaded"
        _save(state_dir, state)
        live = wait_for_interface(identity["usb_path"], need_node=True)
        if not snapshot_driver_loaded():
            raise SessionError("the loaded driver does not report snapshot-only mode")
        state["session_adapter"] = live
        state["bluetooth_in_session"] = False
        _save(state_dir, state)
        if bluetooth and state["bluetooth_interfaces"]:
            # Before the receiver is set up: a controller that stops
            # answering here makes the kernel reset the whole card, which
            # gives the Wi-Fi function a new PHY and IQ node.
            log("returning the adapter's Bluetooth to btusb for the session")
            first = state["bluetooth_interfaces"][0]
            if first not in bluetooth_interfaces(identity["usb_path"]):
                bluetooth_bind(first, True)
            if wait_for_bluetooth(identity["usb_path"]) is None:
                raise SessionError("the card's Bluetooth controller did not come up; retry with --no-bluetooth")
            live = wait_for_interface(identity["usb_path"], need_node=True)
            if not snapshot_driver_loaded():
                raise SessionError("the driver no longer reports snapshot-only mode after the Bluetooth setup")
            state["session_adapter"] = live
            state["bluetooth_in_session"] = True
            _save(state_dir, state)
        mediatek_mode.monitor(live["interface"], state_dir / "mode.json")
        if owner is not None:
            os.chown(live["iq_node"], owner["uid"], owner["gid"])
        settled = wait_for_interface(identity["usb_path"], need_node=True)
        if settled != live or mediatek_mode.interface_type(settled["interface"]) != "monitor":
            raise SessionError("the adapter was re-probed during the bring-up; start again")
        state["phase"] = "active"
        _save(state_dir, state)
        log("snapshot session active on %s (%s)" % (live["interface"], live["iq_node"]))
        return state
    except BaseException as original_error:
        log("start failed (%s); rolling back" % original_error)
        try:
            stop(state_dir, log=log)
        except SessionError as cleanup:
            raise SessionError("start failed: %s; rollback incomplete: %s" % (original_error, cleanup)) from original_error
        if isinstance(original_error, (SessionError, KeyboardInterrupt)):
            raise
        raise SessionError("start failed and was rolled back: %s" % original_error) from original_error


def stop(state_dir, log=lambda message: None):
    """Restore firmware, distribution modules, managed mode and NetworkManager state."""
    if not is_root():
        raise SessionError("stop needs root (modules, firmware and interface mode)")
    state_dir = Path(state_dir)
    state = _load(state_dir)
    if state is None:
        raise SessionError("no session is recorded in %s" % state_dir)
    if state.get("phase") == "restored":
        return state
    holders = iq_holders()
    if holders:
        # Nothing has been changed: a busy driver cannot unload, and restoring
        # only part of the system would leave it harder to reason about.
        raise SessionError("the IQ node is still open by PID %s; close that program, then stop again"
                           % ", ".join(map(str, holders)))
    errors = []

    def step(name, action):
        try:
            return action()
        except (OSError, ValueError, KeyError, RuntimeError, SessionError, subprocess.SubprocessError) as exc:
            detail = getattr(exc, "stderr", None)
            errors.append("%s: %s" % (name, (detail or str(exc)).strip()))
            return None

    usb_path = state["adapter"]["usb_path"]
    mode_file = state_dir / "mode.json"
    if mode_file.exists() and find_interface(usb_path) is not None:
        try:
            mode_phase = json.loads(mode_file.read_text()).get("phase")
        except (OSError, ValueError):
            mode_phase = None
        if mode_phase != "restored":
            step("interface mode", lambda: mediatek_mode.restore(mode_file))
    log("restoring the saved firmware and the distribution driver")

    def release_bluetooth():
        # A driver reload under a bound btusb resets the device twice.
        bound = bluetooth_interfaces(usb_path)
        for name in state.get("bluetooth_interfaces", []):
            if name in bound and name in bluetooth_interfaces(usb_path):
                bluetooth_bind(name, False)

    step("Bluetooth release", release_bluetooth)
    # prepared means the distribution driver was never unloaded. Removing it
    # now fails when those modules are busy, and the session then stays
    # rollback-incomplete even though nothing was replaced.
    if state.get("phase") != "prepared":
        step("unload", lambda: run(["modprobe", "-r", *UNLOAD]))
    firmware_path = Path(state["firmware_path"])

    def restore_firmware():
        saved = state_dir / "firmware-original.bin"
        if sha256(saved.read_bytes()) != state["firmware_sha256"]:
            raise SessionError("the saved firmware copy does not match its recorded hash")
        if _install(saved, firmware_path) != state["firmware_sha256"]:
            raise SessionError("restored firmware does not match its recorded hash")

    step("firmware", restore_firmware)
    step("load", lambda: run(["modprobe", "mt7921u"]))
    restored = step("interface", lambda: wait_for_interface(usb_path))
    wanted = state.get("bluetooth_interfaces", [])
    if any(name not in bluetooth_interfaces(usb_path) for name in wanted):
        log("returning the adapter's Bluetooth interfaces to btusb")

        def rebind():
            for name in wanted:
                # Binding the first interface claims its siblings as well.
                if name not in bluetooth_interfaces(usb_path):
                    bluetooth_bind(name, True)
            missing = [name for name in wanted if name not in bluetooth_interfaces(usb_path)]
            if missing:
                raise SessionError("%s did not return to btusb" % ", ".join(missing))

        step("Bluetooth", rebind)
        # The same setup, and the same possible reset, as at the start; the
        # interface is judged once the controller answers.
        if wait_for_bluetooth(usb_path) is None:
            log("the card's Bluetooth controller is bound again but not answering yet")
        restored = step("interface after Bluetooth", lambda: wait_for_interface(usb_path))
    if restored is not None:
        name = restored["interface"]
        step("NetworkManager", lambda: run(["nmcli", "device", "set", name, "managed", state["nm_managed"]]))

        def verify():
            if snapshot_driver_loaded():
                raise SessionError("the snapshot driver is still loaded")
            if mediatek_mode.interface_type(name) != "managed":
                raise SessionError("%s is not in managed mode" % name)
            if sha256(firmware_path.read_bytes()) != state["firmware_sha256"]:
                raise SessionError("the effective firmware is not the saved original")

        step("verification", verify)
        state["restored_adapter"] = restored
    state["errors"] = errors
    state["phase"] = "rollback-incomplete" if errors else "restored"
    state["stopped_unix"] = time.time()
    _save(state_dir, state)
    if errors:
        raise SessionError("; ".join(errors))
    log("restored: %s managed, original firmware, distribution driver" % state["restored_adapter"]["interface"])
    return state


def status(state_dir):
    """Recorded state beside what the system shows now; changes nothing."""
    state = _load(Path(state_dir))
    result = {"state_directory": str(state_dir), "recorded": state,
              "stock_only": STOCK_ONLY.exists(), "pending_update": (Path(state_dir) / "state.json.tmp").exists(),
              "snapshot_driver_loaded": snapshot_driver_loaded(), "iq_holders": []}
    try:
        result["iq_holders"] = iq_holders()
    except OSError:
        pass
    if state is not None:
        path = Path(state["firmware_path"])
        try:
            digest = sha256(path.read_bytes())
            result["firmware"] = ("original" if digest == state["firmware_sha256"] else
                                  "patched" if digest == PATCHED_SHA256 else "unknown " + digest)
        except OSError as exc:
            result["firmware"] = "unreadable: %s" % exc
        name = find_interface(state["adapter"]["usb_path"])
        result["interface"] = name
        if name is not None:
            try:
                result["interface_type"] = mediatek_mode.interface_type(name)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                result["interface_type"] = "unknown: %s" % exc
        result["needs_stop"] = state.get("phase") != "restored"
    return result


def workspace_command(interface):
    """The default command of ``run``: hog's AC1200 workspace on the session's adapter."""
    package = Path(__file__).resolve().parents[1]
    return ["/usr/bin/env", "PYTHONPATH=%s" % package, sys.executable or "/usr/bin/python3", "-m", "hog",
            "--radio", "mediatek", "--wifi-interface", interface]


def run_command(interface, build, state_dir, command, owner=None, log=lambda message: None, *, bluetooth=True):
    """start, one command (as the owner when named), stop; the command's exit code."""
    account = _owner(owner)

    def interrupted(signum, frame):
        raise KeyboardInterrupt

    previous = {number: signal.signal(number, interrupted) for number in (signal.SIGTERM, signal.SIGHUP)}
    code = 1
    started = False
    try:
        state = start(interface, build, state_dir, owner, log, bluetooth=bluetooth)
        started = True
        if not command:
            command = workspace_command(state["session_adapter"]["interface"])

        def demote():
            os.setgroups(os.getgrouplist(account["name"], account["gid"]))
            os.setgid(account["gid"])
            os.setuid(account["uid"])

        environment = dict(os.environ, HOG_MEDIATEK_INTERFACE=state["session_adapter"]["interface"])
        if account is not None:
            environment.update(HOME=account["home"], USER=account["name"], LOGNAME=account["name"])
        process = subprocess.Popen(command, env=environment, preexec_fn=demote if account else None)
        try:
            code = process.wait()
        except KeyboardInterrupt:
            # The terminal's interrupt already reached the command; give it a
            # bounded moment to close its IQ handle before the rollback. A
            # second signal during the wait must not skip that rollback.
            while True:
                try:
                    for action in (process.terminate, process.kill):
                        try:
                            code = process.wait(timeout=10)
                            break
                        except subprocess.TimeoutExpired:
                            try:
                                action()
                            except OSError:
                                pass
                    else:
                        code = process.wait()
                    break
                except KeyboardInterrupt:
                    continue
    finally:
        def ignore(signum, frame):
            return None

        for number in previous:
            signal.signal(number, ignore)
        try:
            # A start that refused before creating this session must not roll
            # back a session some other invocation recorded.
            if started:
                recorded = _load(Path(state_dir))
                if recorded is not None and recorded.get("phase") != "restored":
                    stop(state_dir, log)
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    default_owner = os.environ.get("SUDO_USER") if os.environ.get("SUDO_USER") not in (None, "", "root") else None
    for name in ("start", "run"):
        sub = commands.add_parser(name)
        sub.add_argument("--interface", required=True, help="exact MT7921 interface, for example wlan1")
        sub.add_argument("--build", type=Path, required=True,
                         help="built Mtk79ICAP directory, or the copy mediatek_snapshot.py keep made of one")
        sub.add_argument("--state", type=Path, default=DEFAULT_STATE, help="persistent state directory")
        sub.add_argument("--owner", default=default_owner,
                         help="user given the IQ node (and who runs the command); default: the sudo caller")
        sub.add_argument("--no-bluetooth", action="store_true",
                         help="leave the card's Bluetooth function unbound for the session"
                              + (" (what start does unless --bluetooth is given)" if name == "start" else ""))
        if name == "start":
            # Nothing scans after start returns, and a controller left idle
            # for about two minutes answers its next command with a reset of
            # the whole card, which takes the session's receiver with it.
            sub.add_argument("--bluetooth", action="store_true",
                             help="return the card's Bluetooth to btusb; start hog at once, because the "
                                  "first command to a controller idle for two minutes resets the card")
        if name == "run":
            sub.add_argument("argv", nargs=argparse.REMAINDER,
                             help="-- command to run during the session (default: the hog AC1200 workspace)")
    for name in ("stop", "status"):
        commands.add_parser(name).add_argument("--state", type=Path, default=DEFAULT_STATE)
    args = parser.parse_args(argv)

    def log(message):
        print("mediatek-session: " + message, file=sys.stderr, flush=True)

    try:
        if args.command == "status":
            print(json.dumps(status(args.state), indent=2, sort_keys=True))
            return 0
        if args.command == "stop":
            stop(args.state, log)
            return 0
        if args.command == "start":
            state = start(args.interface, args.build, args.state, args.owner, log,
                          bluetooth=args.bluetooth and not args.no_bluetooth)
            print(json.dumps({"interface": state["session_adapter"]["interface"],
                              "iq_node": state["session_adapter"]["iq_node"], "state": str(args.state)}, indent=2))
            return 0
        command = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
        return run_command(args.interface, args.build, args.state, command, args.owner, log,
                           bluetooth=not args.no_bluetooth)
    except KeyboardInterrupt:
        log("interrupted")
        return 130
    except (SessionError, OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", None)
        log("%s%s" % (exc, ": " + detail.strip() if detail else ""))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
