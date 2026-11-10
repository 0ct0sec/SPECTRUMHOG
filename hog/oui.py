# SPDX-License-Identifier: GPL-3.0-or-later
"""Vendor names for MAC address prefixes, from the system's IEEE registry.

The registry names who was assigned an address block, not who built or owns
a device. Locally administered (randomised) addresses have no vendor. The
file is read once, on first use, by whichever worker thread asks first.
"""
from __future__ import annotations

import re
import threading

REGISTRY_PATHS = ("/usr/share/ieee-data/oui.txt", "/var/lib/ieee-data/oui.txt")
# Prefixes worth naming on a system without the registry file.
BUILTIN = {
    "60601F": "DJI", "34D262": "DJI", "481CB9": "DJI", "E47A2C": "DJI",
    "A0143D": "Parrot", "9003B7": "Parrot", "00267E": "Parrot", "903AE6": "Parrot",
    "381D14": "Skydio", "2462AB": "Espressif", "DC4F22": "Espressif", "3C7195": "Espressif",
    "B827EB": "Raspberry Pi", "DCA632": "Raspberry Pi", "E45F01": "Raspberry Pi",
    "0E8D00": "MediaTek", "000CE7": "MediaTek",
}
_SUFFIXES = re.compile(
    r"[,.]?\s+(?:inc|incorporated|corp|corporation|co|company|ltd|limited|llc|gmbh|ag|sa|bv|ab|oy|"
    r"s\.?a\.?s|s\.?r\.?l|pte|plc|kg|technologies|technology|electronics|international|"
    r"communications?|systems)\.?(?=$|[,.\s])", re.IGNORECASE)
_LINE = re.compile(r"^([0-9A-F]{6})\s+\(base 16\)\s+(\S.*)$")
_lock = threading.Lock()
_table = None


def short_name(name: str, limit: int = 20) -> str:
    """A registry name without its legal suffixes, cut to a table column."""
    name = " ".join(name.split())
    previous = None
    while previous != name:
        previous = name
        name = _SUFFIXES.sub("", name).strip(" ,.")
    return name[:limit].rstrip(" ,.&") or previous[:limit]


def parse_registry(lines) -> dict:
    table = {}
    for line in lines:
        match = _LINE.match(line.strip())
        if match:
            table[match[1]] = short_name(match[2])
    return table


def _load() -> dict:
    global _table
    with _lock:
        if _table is None:
            table = dict(BUILTIN)
            for path in REGISTRY_PATHS:
                try:
                    with open(path, encoding="utf-8", errors="replace") as handle:
                        table.update(parse_registry(handle))
                    break
                except OSError:
                    continue
            _table = table
        return _table


def preload() -> None:
    """Read the registry now, in a thread that holds no shared lock."""
    _load()


def is_local(mac: str) -> bool:
    """True for locally administered addresses, which most randomised ones are."""
    try:
        return bool(int(mac[:2], 16) & 0x02)
    except ValueError:
        return False


def vendor(mac: str) -> str:
    """Registry holder of a globally unique address's prefix, else an empty string."""
    digits = mac.replace(":", "").replace("-", "").upper()
    if len(digits) < 6 or is_local(mac):
        return ""
    return _load().get(digits[:6], "")
