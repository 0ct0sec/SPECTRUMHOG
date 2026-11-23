# SPDX-License-Identifier: GPL-3.0-or-later
"""Passive Bluetooth LE observations from a host controller.

A standard controller reports advertisements: who is advertising, how
strongly, and what the advertisement says. It does not report connections,
so this lists advertisers, never the two ends of a link, and nothing here
pairs, connects or sends a scan request. Addresses of phones and earbuds are
usually resolvable private addresses that change every few minutes; one
device then appears as several rows over time.

`hog/hci_helper.py` owns the privileged socket. This module finds the
controller, starts that relay with ``sudo -n``, decodes its report events and
keeps the device table the Bluetooth view draws.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import select
import shutil
import struct
import subprocess
import sys
import threading
import time
from typing import Optional

from . import oui, remoteid
from .ble import COMPANIES
from .proto import clean_text

SYS_BLUETOOTH = Path("/sys/class/bluetooth")
HELPER = Path(__file__).with_name("hci_helper.py")
EXPIRE_S = 120.0        # an advertiser unheard for this long leaves the table
QUIET_S = 20.0          # a running scan with no report for this long is shown as quiet
MAX_DEVICES = 1024
MAX_CHAIN_BYTES = 1650     # the longest advertising data a chain can carry
RECORD = struct.Struct("<BH")
PHYS = {1: "1M", 2: "2M", 3: "Coded"}
ADDRESS_KINDS = {"public": "pub", "static": "static", "private": "RPA", "nonresolvable": "NRPA",
                 "anonymous": "anon"}

SERVICES = {
    0x1800: "GAP", 0x1801: "GATT", 0x180A: "Device Info", 0x180D: "Heart Rate", 0x180F: "Battery",
    0x1812: "HID", 0x1816: "Cycling", 0x181A: "Environment", 0x181C: "User Data", 0x1826: "Fitness",
    0x1827: "Mesh Provisioning", 0x1828: "Mesh Proxy", 0x183B: "Binary Sensor",
    0x184E: "Audio Stream", 0x184F: "Broadcast Scan", 0x1850: "Audio Capabilities",
    0x1851: "Broadcast Audio", 0x1852: "Broadcast Audio", 0x1853: "Common Audio", 0x1855: "TMAP Audio",
    0x1856: "Public Broadcast", 0x1857: "Shelf Label", 0xFD5A: "SmartTag", 0xFCB2: "Tracker",
    0xFD84: "Tile", 0xFE33: "Chipolo", 0xFE65: "Chipolo", 0xFFF6: "Matter",
    0xFD6F: "Exposure Notification", 0xFDF0: "Google", 0xFE2C: "Fast Pair", 0xFE95: "Xiaomi",
    0xFE9F: "Google", 0xFEAA: "Eddystone", 0xFEED: "Tile", 0xFEEC: "Tile", 0xFE07: "Sonos",
    0xFCF1: "Find My Device", 0xFEF3: "Nearby", 0xFFFA: "Remote ID", 0xFD3D: "SwitchBot",
    0xFCD2: "BTHome", 0xFE03: "Amazon", 0xFE0F: "Philips", 0xFDCD: "Qingping", 0xFE78: "HP",
}
APPLE_TYPES = {0x02: "iBeacon", 0x03: "AirPrint", 0x05: "AirDrop", 0x06: "HomeKit", 0x07: "AirPods",
               0x08: "Hey Siri", 0x09: "AirPlay", 0x0A: "AirPlay", 0x0B: "Magic Switch", 0x0C: "Handoff",
               0x0D: "Hotspot", 0x0E: "Hotspot", 0x0F: "Nearby", 0x10: "Nearby", 0x12: "Find My",
               0x16: "Nearby"}
BROADCAST_ANNOUNCEMENT = 0x1852     # service data: the 24-bit Broadcast_ID of an LE Audio broadcast
PUBLIC_BROADCAST = 0x1856           # service data: feature bits and metadata of a public (Auracast) one
APPEARANCES = {0: "", 1: "phone", 2: "computer", 3: "watch", 4: "clock", 5: "display", 6: "remote",
               7: "glasses", 8: "tag", 9: "keyring", 10: "media player", 11: "scanner", 12: "thermometer",
               13: "heart-rate", 14: "blood pressure", 15: "HID", 16: "glucose", 17: "running",
               18: "cycling", 21: "sensor", 22: "light", 23: "fan", 33: "audio sink", 37: "headset",
               49: "pulse oximeter", 50: "scale", 81: "outdoor"}
HID_APPEARANCES = {1: "keyboard", 2: "mouse", 3: "joystick", 4: "gamepad", 5: "tablet", 8: "scanner"}


def controllers(sys_root: Optional[Path] = None) -> list:
    """(name, device path) of every HCI controller, in index order."""
    root = sys_root or SYS_BLUETOOTH
    found = []
    try:
        names = sorted((entry.name for entry in root.iterdir() if re.fullmatch(r"hci\d+", entry.name)),
                       key=lambda name: int(name[3:]))
    except OSError:
        return found
    for name in names:
        try:
            found.append((name, str((root / name / "device").resolve())))
        except OSError:
            found.append((name, ""))
    return found


def find_controller(wifi_device: str = "", preferred: str = "", sys_root: Optional[Path] = None):
    """Choose a controller: the named one, else the one sharing the Wi-Fi
    card's USB device, else none. Returns (name, description) or (None, why).

    Another adapter is never taken implicitly: the internal controller may
    carry the keyboard, and scanning on it is the operator's decision.
    """
    available = controllers(sys_root)
    if preferred:
        if any(name == preferred for name, _ in available):
            return preferred, "selected"
        return None, "%s is not a Bluetooth controller here" % clean_text(preferred, 20)
    if wifi_device:
        # /sys/.../1-1.4.4/1-1.4.4:1.3 is the Wi-Fi function; siblings share the parent.
        usb = os.path.dirname(wifi_device.rstrip("/"))
        for name, device in available:
            if usb and (device == usb or device.startswith(usb + "/")):
                return name, "AC1200 Bluetooth"
        return None, "the AC1200's Bluetooth function is not bound (btusb)"
    return None, "no Bluetooth controller selected"


def address_kind(address: str, random: bool) -> str:
    if not random:
        return "public"
    try:
        top = int(address[:2], 16) >> 6
    except ValueError:
        return "private"
    return {3: "static", 1: "private", 0: "nonresolvable"}.get(top, "private")


def _address(data: bytes) -> str:
    return ":".join("%02x" % byte for byte in data[::-1])


def parse_reports(packet: bytes) -> list:
    """Advertising reports of one HCI event packet (H4 type byte included).

    Legacy and extended LE Meta subevents are both accepted; anything
    malformed or truncated yields what was complete before it.
    """
    reports = []
    if len(packet) < 5 or packet[0] != 0x04 or packet[1] != 0x3E:
        return reports
    body = packet[3:3 + packet[2]]
    if len(body) < 2:
        return reports
    subevent, count, offset = body[0], body[1], 2
    for _ in range(count):
        if subevent == 0x02:
            if offset + 9 > len(body):
                break
            event, kind = body[offset], body[offset + 1]
            length = body[offset + 8]
            end = offset + 9 + length
            if end + 1 > len(body):
                break
            rssi = struct.unpack_from("<b", body, end)[0]
            reports.append({
                "addr": _address(body[offset + 2:offset + 8]), "random": bool(kind & 1),
                "data": bytes(body[offset + 9:end]), "rssi": None if rssi == 127 else rssi,
                "type": {0: "ADV_IND", 1: "ADV_DIRECT", 2: "ADV_SCAN", 3: "ADV_NONCONN", 4: "SCAN_RSP"}.get(
                    event, "ADV %d" % event),
                "connectable": event in (0, 1), "scannable": event in (0, 2), "scan_response": event == 4,
                "legacy": True, "phy": "1M", "tx_power": None})
            offset = end + 1
        elif subevent == 0x0D:
            if offset + 24 > len(body):
                break
            event = struct.unpack_from("<H", body, offset)[0]
            kind = body[offset + 2]
            primary, secondary = body[offset + 9], body[offset + 10]
            tx_power, rssi = struct.unpack_from("<bb", body, offset + 12)
            length = body[offset + 23]
            end = offset + 24 + length
            if end > len(body):
                break
            legacy = bool(event & 0x10)
            if legacy:
                name = {0x13: "ADV_IND", 0x15: "ADV_DIRECT", 0x12: "ADV_SCAN", 0x10: "ADV_NONCONN",
                        0x1B: "SCAN_RSP", 0x1A: "SCAN_RSP"}.get(event & 0x1F, "ADV")
            else:
                name = "SCAN_RSP" if event & 8 else "ADV_EXT"
            sid = body[offset + 11]
            periodic = struct.unpack_from("<H", body, offset + 14)[0]
            reports.append({
                "addr": _address(body[offset + 3:offset + 9]) if kind != 0xFF else "anonymous",
                "random": bool(kind & 1) and kind != 0xFF, "anonymous": kind == 0xFF,
                "data": bytes(body[offset + 24:end]), "rssi": None if rssi == 127 else rssi,
                "type": name, "connectable": bool(event & 1), "scannable": bool(event & 2),
                "scan_response": bool(event & 8), "legacy": legacy,
                "phy": PHYS.get(secondary or primary, "1M") if not legacy else "1M",
                "tx_power": None if tx_power == 127 else tx_power,
                # Where the advertisement started and where its data was
                # carried, its advertising set, and the interval of a
                # periodic train the set announces (0: none). An extended
                # report states all of these; a legacy one has none.
                "primary_phy": PHYS.get(primary, "") if not legacy else "1M",
                "secondary_phy": PHYS.get(secondary, "") if not legacy else "",
                "sid": sid if not legacy and sid <= 0x0F else None,
                "periodic_ms": periodic * 1.25 if not legacy and 6 <= periodic else None,
                "directed_to": _address(body[offset + 17:offset + 23]) if event & 4 else "",
                # Bits 6:5: 1 is a fragment with more to come (a chained
                # advertisement), 2 a chain the controller cut short. Content
                # is interpreted only once it is whole.
                "more": event >> 5 & 3 == 1, "truncated": event >> 5 & 3 >= 2})
            offset = end
        else:
            break
    return reports


def _uuid128(data: bytes) -> str:
    text = data[::-1].hex()
    return "%s-%s-%s-%s-%s" % (text[:8], text[8:12], text[12:16], text[16:20], text[20:])


def decode_advertisement(data: bytes) -> dict:
    """Advertising data structures as fields; unknown types are kept by number."""
    out = {"name": "", "name_complete": False, "flags": None, "tx_power": None, "appearance": None,
           "services": [], "service_data": {}, "manufacturer": {}, "other": [], "broadcast_name": ""}
    index = 0
    while index + 1 < len(data):
        length = data[index]
        if length == 0 or index + 1 + length > len(data):
            break
        kind, value = data[index + 1], bytes(data[index + 2:index + 1 + length])
        index += 1 + length
        if kind == 0x01 and value:
            out["flags"] = value[0]
        elif kind in (0x08, 0x09):
            name = clean_text(value.decode("utf-8", "replace"), 40)
            if name and (kind == 0x09 or not out["name_complete"]):
                out["name"], out["name_complete"] = name, kind == 0x09
        elif kind == 0x0A and value:
            out["tx_power"] = struct.unpack("<b", value[:1])[0]
        elif kind == 0x19 and len(value) >= 2:
            out["appearance"] = struct.unpack_from("<H", value)[0]
        elif kind in (0x02, 0x03, 0x14):
            out["services"] += ["%04x" % struct.unpack_from("<H", value, at)[0]
                                for at in range(0, len(value) - 1, 2)]
        elif kind in (0x04, 0x05, 0x1F):
            out["services"] += ["%08x" % struct.unpack_from("<I", value, at)[0]
                                for at in range(0, len(value) - 3, 4)]
        elif kind in (0x06, 0x07, 0x15):
            out["services"] += [_uuid128(value[at:at + 16]) for at in range(0, len(value) - 15, 16)]
        elif kind == 0x16 and len(value) >= 2:
            out["service_data"]["%04x" % struct.unpack_from("<H", value)[0]] = value[2:]
        elif kind == 0x20 and len(value) >= 4:
            out["service_data"]["%08x" % struct.unpack_from("<I", value)[0]] = value[4:]
        elif kind == 0x21 and len(value) >= 16:
            out["service_data"][_uuid128(value[:16])] = value[16:]
        elif kind == 0xFF and len(value) >= 2:
            out["manufacturer"][struct.unpack_from("<H", value)[0]] = value[2:]
        elif kind == 0x30 and value:
            out["broadcast_name"] = clean_text(value.decode("utf-8", "replace"), 40)
        else:
            out["other"].append((kind, value))
    out["services"] = list(dict.fromkeys(out["services"]))
    return out


def appearance_name(value) -> str:
    if value is None:
        return ""
    category, sub = value >> 6, value & 0x3F
    if category == 15 and sub in HID_APPEARANCES:
        return HID_APPEARANCES[sub]
    return APPEARANCES.get(category, "")


def service_name(uuid: str) -> str:
    try:
        return SERVICES.get(int(uuid, 16), "") if len(uuid) == 4 else ""
    except ValueError:
        return ""


def classify(decoded: dict) -> tuple:
    """(vendor, kind, remote ID) from what the advertisement itself says.

    The vendor is the company identifier the advertiser used, or the owner
    of a 16-bit service; the kind names a recognised payload. Both describe
    the advertisement, not proof of the hardware behind it.
    """
    vendor = kind = ""
    drone = {}
    mesh = {0x29: "Mesh Provisioning", 0x2A: "Mesh", 0x2B: "Mesh Beacon"}
    for number, _ in decoded["other"]:
        if number in mesh:
            kind = mesh[number]
            break
    for company, payload in decoded["manufacturer"].items():
        vendor = COMPANIES.get(company, "") or "mfr %04x" % company
        if company == 0x004C and payload:
            kind = APPLE_TYPES.get(payload[0], "")
            if payload[0] == 0x02 and len(payload) >= 23 and payload[1] == 0x15:
                major, minor = struct.unpack_from(">HH", payload, 18)
                kind = "iBeacon %d/%d" % (major, minor)
        elif company == 0x0006 and payload:
            kind = {0x01: "Nearby", 0x03: "Swift Pair"}.get(payload[0], "")
        elif company == 0x0075 and payload:
            kind = "Galaxy" if len(payload) > 2 else ""
        break
    for uuid, payload in decoded["service_data"].items():
        try:
            number = int(uuid, 16) if len(uuid) == 4 else None
        except ValueError:
            number = None
        if number == remoteid.BLUETOOTH_UUID:
            drone = remoteid.from_bluetooth(payload)
            kind = "Remote ID"
        elif number == 0xFEAA and payload:
            kind = {0x00: "Eddystone UID", 0x10: "Eddystone URL", 0x20: "Eddystone TLM",
                    0x30: "Eddystone EID", 0x40: "Find My Device"}.get(payload[0] & 0xF0, "Eddystone")
        elif number in (BROADCAST_ANNOUNCEMENT, PUBLIC_BROADCAST):
            kind = "Auracast" if PUBLIC_BROADCAST in _numbers(decoded["service_data"]) else "Broadcast Audio"
        elif number is not None and not kind:
            kind = SERVICES.get(number, "")
        if number is not None and not vendor:
            vendor = {0xFE2C: "Google", 0xFCF1: "Google", 0xFEAA: "Google", 0xFD5A: "Samsung",
                      0xFE95: "Xiaomi", 0xFEED: "Tile", 0xFEEC: "Tile", 0xFD6F: "", 0xFD3D: "SwitchBot",
                      0xFE07: "Sonos", 0xFE03: "Amazon"}.get(number, "")
    if not kind:
        for uuid in decoded["services"]:
            kind = service_name(uuid)
            if kind:
                break
    if not kind:
        kind = appearance_name(decoded["appearance"])
    return vendor, kind, drone


def _numbers(service_data: dict) -> set:
    found = set()
    for uuid in service_data:
        if len(uuid) == 4:
            try:
                found.add(int(uuid, 16))
            except ValueError:
                pass
    return found


def broadcast_audio(decoded: dict) -> dict:
    """What an LE Audio broadcast announces about itself, or {} when it is none.

    The Broadcast_ID comes from the Broadcast Audio Announcement; a Public
    Broadcast Announcement (what Auracast sources send) adds whether the
    audio is encrypted and which quality it offers. The audio itself rides
    on a periodic train this scan does not follow.
    """
    out = {}
    for uuid, payload in decoded["service_data"].items():
        try:
            number = int(uuid, 16) if len(uuid) == 4 else None
        except ValueError:
            number = None
        if number == BROADCAST_ANNOUNCEMENT and len(payload) >= 3:
            out["id"] = int.from_bytes(payload[:3], "little")
        elif number == PUBLIC_BROADCAST and payload:
            out["public"] = True
            out["encrypted"] = bool(payload[0] & 0x01)
            quality = [text for bit, text in ((0x02, "standard"), (0x04, "high")) if payload[0] & bit]
            if quality:
                out["quality"] = "/".join(quality)
    if out and decoded.get("broadcast_name"):
        out["name"] = decoded["broadcast_name"]
    return out


def observe(devices: dict, report: dict, now: float) -> dict:
    """Merge one report into the device table and return its entry."""
    key = (report["addr"], report["random"])
    entry = devices.get(key)
    # Reports can arrive between periodic expiry sweeps. Check before
    # refreshing last, or a returning address revives stale metadata and
    # unfinished chains from its previous observation.
    if entry is not None and now - entry.get("last", now) > EXPIRE_S:
        entry = None
    if entry is None:
        kind = "anonymous" if report.get("anonymous") else address_kind(report["addr"], report["random"])
        entry = devices[key] = {
            "addr": report["addr"], "random": report["random"], "address_kind": kind,
            "name": "", "name_complete": False, "vendor": "", "kind": "", "type": report["type"],
            "count": 0, "rssi_samples": 0,
            "rssi": float(report["rssi"]) if report["rssi"] is not None else -127.0,
            "first": now, "last": now, "chan": None, "crc_ok": 0, "phy": report["phy"],
            "connectable": report["connectable"], "services": [], "tx_power": None, "flags": None,
            "appearance": None, "company": None, "data": b"", "scan_data": b"", "remote_id": {},
            "source": "hci", "primary_phy": "", "secondary_phy": "", "sid": None, "periodic_ms": None,
            "directed_to": "", "broadcast": {}}
        if kind == "public":
            entry["vendor"] = oui.vendor(report["addr"])
    entry["count"] += 1
    entry["crc_ok"] += 1          # the controller only reports CRC-valid packets
    entry["last"] = now
    if report["rssi"] is not None:
        sample = float(report["rssi"])
        # A report with no RSSI must not seed the average at the -127 placeholder.
        entry["rssi"] = sample if not entry.get("rssi_samples") else 0.7 * entry["rssi"] + 0.3 * sample
        entry["rssi_samples"] = entry.get("rssi_samples", 0) + 1
    if not report["scan_response"]:
        entry["type"] = report["type"]
        entry["connectable"] = report["connectable"]
        entry["phy"] = report["phy"]
        entry["primary_phy"] = report.get("primary_phy") or ""
        entry["secondary_phy"] = report.get("secondary_phy") or ""
        entry["sid"] = report.get("sid")
        entry["directed_to"] = report.get("directed_to") or ""
        # One address can run several sets and only one of them announces
        # the train, so a set without one does not erase what was heard.
        if report.get("periodic_ms"):
            entry["periodic_ms"], entry["periodic_sid"] = report["periodic_ms"], report.get("sid")
    if report.get("tx_power") is not None:
        entry["tx_power"] = report["tx_power"]
    pending = "scan_fragments" if report["scan_response"] else "fragments"
    if report.get("more"):
        entry[pending] = (entry.get(pending, b"") + report["data"])[:MAX_CHAIN_BYTES]
        return entry
    data = entry.pop(pending, b"") + report["data"]
    if report.get("truncated") or not data:
        return entry
    entry["scan_data" if report["scan_response"] else "data"] = data
    decoded = decode_advertisement(data)
    if decoded["name"] and (decoded["name_complete"] or not entry["name_complete"]
                            or not entry["name"].startswith(decoded["name"])):
        entry["name"], entry["name_complete"] = decoded["name"], decoded["name_complete"]
    vendor, kind, drone = classify(decoded)
    if vendor:
        entry["vendor"] = vendor
    if kind:
        entry["kind"] = kind
    if drone:
        entry["remote_id"] = {**entry["remote_id"], **drone}
    broadcast = broadcast_audio(decoded)
    if broadcast:
        entry["broadcast"] = {**entry.get("broadcast", {}), **broadcast}
    for field in ("flags", "tx_power", "appearance"):
        if decoded[field] is not None:
            entry[field] = decoded[field]
    if decoded["manufacturer"]:
        entry["company"] = next(iter(decoded["manufacturer"]))
    for uuid in decoded["services"] + list(decoded["service_data"]):
        if uuid not in entry["services"] and len(entry["services"]) < 16:
            entry["services"].append(uuid)
    return entry


def expire(devices: dict, now: float, limit: int = MAX_DEVICES) -> None:
    for key in [key for key, entry in devices.items() if now - entry.get("last", now) > EXPIRE_S]:
        del devices[key]
    if len(devices) > limit:
        for key, _ in sorted(devices.items(), key=lambda item: item[1].get("last", 0.0))[:len(devices) - limit]:
            del devices[key]


def quiet_seconds(status: dict, now: Optional[float] = None) -> int:
    """Whole seconds a running scan has delivered nothing, or 0 while that is under `QUIET_S`.

    Nothing is sent to find out why: the scan can have stopped inside the
    controller (seen on the AC1200 31 s into a scan), and a controller in
    that state answers a command with silence, which makes Linux reset the
    card. A place with no advertisers looks the same from here.
    """
    heard = status.get("heard")
    if not status.get("running") or status.get("error") or not isinstance(heard, (int, float)):
        return 0
    quiet = (time.time() if now is None else now) - heard
    return int(quiet) if quiet >= QUIET_S else 0


def detail_lines(entry: dict, now: Optional[float] = None) -> list:
    """Rows for the device panel: what was received, decoded, in plain words."""
    now = time.time() if now is None else now
    kind = {"public": "public", "static": "random static", "private": "resolvable private (changes)",
            "nonresolvable": "non-resolvable private", "anonymous": "anonymous"}.get(
                entry.get("address_kind", ""), "public" if not entry.get("random") else "random")
    rows = [("Address", "%s  %s" % (entry["addr"], kind)),
            ("Name", entry.get("name") or "(none advertised)"),
            ("Level", "%.0f dBm, %d report%s, last %.0f s ago" % (
                entry.get("rssi", -127), entry.get("count", 0), "" if entry.get("count", 0) == 1 else "s",
                max(0.0, now - entry.get("last", now))))]
    if entry.get("vendor"):
        rows.append(("Vendor", entry["vendor"]))
    if entry.get("kind"):
        rows.append(("Advertises", entry["kind"]))
    primary, secondary = entry.get("primary_phy") or "", entry.get("secondary_phy") or ""
    where = ("%s, data on %s" % (primary, secondary) if primary and secondary and primary != secondary
             else entry.get("phy") or "1M")
    rows.append(("PDU", "%s on %s%s%s" % (entry.get("type", "?"), where,
                                         ", connectable" if entry.get("connectable") else ", not connectable",
                                         ", set %d" % entry["sid"] if entry.get("sid") is not None else "")))
    if entry.get("directed_to"):
        rows.append(("Directed to", entry["directed_to"]))
    if entry.get("periodic_ms"):
        rows.append(("Periodic", "train every %g ms%s (announced; this scan does not follow it)" % (
            entry["periodic_ms"],
            " on set %d" % entry["periodic_sid"] if entry.get("periodic_sid") is not None else "")))
    broadcast = entry.get("broadcast") or {}
    if broadcast:
        parts = ["Auracast" if broadcast.get("public") else "LE Audio broadcast"]
        if broadcast.get("name"):
            parts.append("\"%s\"" % broadcast["name"])
        if broadcast.get("id") is not None:
            parts.append("ID %06x" % broadcast["id"])
        if "encrypted" in broadcast:
            parts.append("encrypted" if broadcast["encrypted"] else "not encrypted")
        if broadcast.get("quality"):
            parts.append("%s quality" % broadcast["quality"])
        rows.append(("Broadcast", ", ".join(parts)))
    if entry.get("flags") is not None:
        flags = entry["flags"]
        names = [text for bit, text in ((1, "limited discoverable"), (2, "general discoverable"),
                                        (4, "LE only"), (8, "dual mode")) if flags & bit]
        rows.append(("Flags", ", ".join(names) or "0x%02x" % flags))
    if entry.get("tx_power") is not None:
        rows.append(("TX power", "%d dBm (as advertised)" % entry["tx_power"]))
    appearance = appearance_name(entry.get("appearance"))
    if appearance:
        rows.append(("Appearance", appearance))
    if entry.get("services"):
        names = ["%s%s" % (uuid, " " + service_name(uuid) if service_name(uuid) else "")
                 for uuid in entry["services"]]
        rows.append(("Services", ", ".join(names)))
    for label, value in remoteid.lines(entry.get("remote_id") or {}):
        rows.append(("RID " + label, value))
    for label, key in (("Data", "data"), ("Scan data", "scan_data")):
        if entry.get(key):
            rows.append((label, entry[key].hex()))
    return rows


class BluetoothWorker(threading.Thread):
    """Reads the relay's records and maintains ``state.bt_devices``.

    The worker never touches the Wi-Fi receiver. A relay that exits or cannot
    start leaves an explicit status and is retried only on request.
    """

    def __init__(self, state, lock, controller: str, description: str = "", *, command=None, popen=subprocess.Popen):
        super().__init__(name="hog-bluetooth", daemon=True)
        self.state, self.lock = state, lock
        self.controller, self.description = controller, description
        self._popen = popen
        self._command = command
        self._stop_requested = threading.Event()
        self._process = None
        with self.lock:
            self.state.bt_status = {"controller": controller, "description": description, "running": False,
                                    "error": "", "scan": "", "reports": 0}

    def command(self):
        if self._command is not None:
            return list(self._command)
        # The privileged relay uses only the standard library. Keep the
        # desktop app's venv and its site-packages out of the sudo process.
        python = getattr(sys, "_base_executable", None) or sys.executable or "/usr/bin/python3"
        base = [python, "-I", str(HELPER), self.controller]
        if os.geteuid() == 0:
            return base
        sudo = shutil.which("sudo")
        if not sudo:
            raise OSError("a passive Bluetooth scan needs root; sudo is unavailable")
        return [sudo, "-n", *base]

    def stop(self):
        self._stop_requested.set()
        process = self._process
        if process is not None and process.stdin is not None:
            try:
                process.stdin.close()      # the relay switches the scan off on EOF
            except OSError:
                pass

    def _status(self, **values):
        with self.lock:
            self.state.bt_status = {**self.state.bt_status, **values}

    def _record(self, kind, payload):
        if kind == 1:
            try:
                info = json.loads(payload.decode("utf-8", "replace"))
            except ValueError:
                return
            if isinstance(info, dict):
                phys = info.get("phys")
                now = time.time()
                # A new scan cannot finish a chain from the previous relay.
                # Keep recent complete observations, but discard partials and
                # expire old metadata before a returning address refreshes it.
                with self.lock:
                    expire(self.state.bt_devices, now)
                    for entry in self.state.bt_devices.values():
                        entry.pop("fragments", None)
                        entry.pop("scan_fragments", None)
                self._status(running=True, error="", scan=clean_text(str(info.get("scan", "")), 20),
                             address=clean_text(str(info.get("address", "")), 20),
                             phys="1M+Coded" if phys == 5 else "1M",
                             heard=now)     # quiet is counted from the scan's start
        elif kind == 3:
            self._status(error=clean_text(payload.decode("utf-8", "replace"), 200), running=False)
        elif kind == 2 and len(payload) > 8:
            reports = parse_reports(payload[8:])
            if not reports:
                return
            now = time.time()
            with self.lock:
                devices = self.state.bt_devices
                for report in reports:
                    observe(devices, report, now)
                self.state.bt_packets += len(reports)
                self.state.bt_status["reports"] = self.state.bt_status.get("reports", 0) + len(reports)
                self.state.bt_status["heard"] = now

    def run(self):
        try:
            self._process = self._popen(self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
        except OSError as exc:
            self._status(error="cannot start the Bluetooth relay: %s" % clean_text(str(exc), 160), running=False)
            return
        process = self._process
        buffer = bytearray()
        next_expiry = time.monotonic() + 5.0
        oui.preload()       # 5 MB of registry: not while the state lock is held for a report
        try:
            descriptor = process.stdout.fileno()
            while not self._stop_requested.is_set():
                readable, _, _ = select.select([descriptor], [], [], 0.25)
                if readable:
                    chunk = os.read(descriptor, 65536)
                    if not chunk:
                        break
                    buffer.extend(chunk)
                    while len(buffer) >= RECORD.size:
                        kind, length = RECORD.unpack_from(buffer)
                        if len(buffer) < RECORD.size + length:
                            break
                        payload = bytes(buffer[RECORD.size:RECORD.size + length])
                        del buffer[:RECORD.size + length]
                        self._record(kind, payload)
                if time.monotonic() >= next_expiry:
                    next_expiry = time.monotonic() + 5.0
                    with self.lock:
                        expire(self.state.bt_devices, time.time())
        except (OSError, ValueError) as exc:
            self._status(error="Bluetooth relay failed: %s" % clean_text(str(exc), 160))
        finally:
            # stop() below marks the end as requested; ask before it does.
            requested = self._stop_requested.is_set()
            self.stop()
            try:
                process.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                # Signalling a sudo-owned relay can fail with EPERM. The
                # status below still has to record that the worker stopped.
                try:
                    process.terminate()
                    process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except OSError:
                        pass
                except OSError:
                    pass
            detail = ""
            if process.returncode and (not requested or not self.state.bt_status.get("scan")):
                try:
                    detail = clean_text((process.stderr.read() or b"").decode("utf-8", "replace"), 200)
                except (OSError, ValueError):
                    detail = ""
                if "password" in detail or "sudo" in detail:
                    detail = "sudo -n was refused; run sudo -v first or grant the relay"
            for pipe in (process.stdout, process.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass
            with self.lock:
                status = dict(self.state.bt_status)
                status["running"] = False
                if detail and not status.get("error"):
                    status["error"] = detail
                elif not requested and not status.get("error"):
                    status["error"] = "the Bluetooth relay stopped%s - r starts it again" % (
                        " (exit status %d)" % process.returncode if process.returncode else "")
                self.state.bt_status = status
