# SPDX-License-Identifier: GPL-3.0-or-later
"""Passive Linux Wi-Fi surveys for the HackerGadgets MT7921 USB adapter.

The adapter reports decoded BSS advertisements, not raw I/Q or FFT bins. A
scan leaves the interface type, link and regulatory settings alone. Linux may
also scan on behalf of a network manager; cached and out-of-scope results are
filtered before they become a new SPECTRUMHOG observation.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from dataclasses import dataclass

from .proto import DeviceInfo, HogCancelled, HogError, HogTimeout, clean_text


USB_ID = "0e8d:7961"
DRIVER = "mt7921u"
TEMPERATURE_PERIOD_S = 10.0
SYS_NET = Path("/sys/class/net")
SURVEY_CHANNELS = {
    2: tuple(range(1, 15)),
    5: tuple(range(36, 65, 4)) + tuple(range(100, 145, 4)) + tuple(range(149, 178, 4)),
    6: (2,) + tuple(range(1, 234, 4)),
}
_INTERFACE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,14}\Z")
_SURVEY_TIME = re.compile(r"^\s*channel (active|busy) time:\s+(\d+) ms\s*$", re.MULTILINE)
BUSY_KEEP = 0.8         # weight a tuning's earlier visits keep at each new one (about five visits)
BUSY_MIN_MS = 100.0     # listening time a tuning needs before a share is shown
BUSY_STALE_S = 90.0     # a tuning the hop has left for this long is no longer described
_BSS = re.compile(r"^BSS ([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})(?:\(|\s|$)")
_FREQUENCY = re.compile(r"^\s*\* (\d+)(?:\.\d+)? MHz \[(\d+)\](.*)$")


@dataclass(frozen=True)
class WiFiDevice:
    interface: str
    phy: str
    driver: str
    usb_id: str


def _device(path: Path) -> WiFiDevice | None:
    try:
        driver = (path / "device/driver").resolve().name
        phy = (path / "phy80211").resolve().name
        values = dict(line.split("=", 1) for line in (path / "device/uevent").read_text().splitlines()
                      if "=" in line)
        product = values.get("PRODUCT", "").split("/")
        usb_id = "%04x:%04x" % (int(product[0], 16), int(product[1], 16))
    except (OSError, ValueError, IndexError):
        return None
    if driver != DRIVER or usb_id != USB_ID or not re.fullmatch(r"phy\d+", phy):
        return None
    return WiFiDevice(path.name, phy, driver, usb_id)


def chip_temperature(interface: Path) -> float | None:
    """The chip's own sensor in degrees C, or None when the driver has none.

    mt7921 registers a hwmon device under the PHY. Each read is a query to
    the chip, answered in about a millisecond; a card that is resetting
    fails the read, which is reported as no value, not as a lost device.
    """
    try:
        sensors = sorted((interface / "phy80211").glob("hwmon*/temp1_input"))
    except OSError:
        return None
    for sensor in sensors:
        try:
            value = int(sensor.read_text().strip())
        except (OSError, ValueError):
            continue
        if -40_000 <= value <= 150_000:
            return value / 1000.0
    return None


def list_devices() -> list[WiFiDevice]:
    """Read identities without opening a socket or selecting the onboard Wi-Fi."""
    try:
        paths = sorted(SYS_NET.iterdir())
    except OSError:
        return []
    return [device for path in paths if (device := _device(path)) is not None]


def find_interface() -> str | None:
    """Select only an unambiguous matching USB adapter."""
    devices = list_devices()
    return devices[0].interface if len(devices) == 1 else None


def frequency_channel(mhz: int) -> tuple[int, int]:
    """Return (band, channel); channel numbers alone do not identify a band."""
    if mhz == 2484:
        return 2, 14
    if 2412 <= mhz <= 2472 and (mhz - 2407) % 5 == 0:
        return 2, (mhz - 2407) // 5
    if 5000 < mhz < 5925 and (mhz - 5000) % 5 == 0:
        return 5, (mhz - 5000) // 5
    if mhz == 5935:
        return 6, 2
    if 5955 <= mhz <= 7115 and (mhz - 5955) % 20 == 0:
        return 6, (mhz - 5950) // 5
    return 0, 0


def listen_label(mhz: int) -> str:
    """Name the frequency the hop is on for the network table.

    A 20 MHz control channel keeps its channel number, and a 5 GHz 80 MHz
    centre is itself a channel number (42, 58, ...). A 6 GHz block centre
    is not a 20 MHz channel, so name the primaries that block covers.
    """
    if not mhz:
        return "starting"
    _band, channel = frequency_channel(int(mhz))
    if channel:
        return "ch %s (%d MHz)" % (channel, mhz)
    # A 6 GHz block centre is not a 20 MHz channel. 80 MHz centres sit 30 MHz
    # from a primary; 40 MHz centres sit 10 MHz from one. Name only that block.
    delta = (int(mhz) - 5955) % 40
    offsets = (-30, -10, 10, 30) if delta == 30 else (-10, 10) if delta == 10 else ()
    members = [number for offset in offsets
               if (number := frequency_channel(int(mhz) + offset)[1])]
    if len(members) >= 2:
        return "ch %s-%s (%d MHz block)" % (members[0], members[-1], mhz)
    return "%d MHz" % mhz


def validate_survey(dwell_ms: int, band: int, channel: int = 0) -> None:
    if type(dwell_ms) is not int or not 20 <= dwell_ms <= 1500:
        raise ValueError("survey dwell must be a whole number from 20 to 1500 ms")
    if type(band) is not int or band not in (0, 2, 5, 6):
        raise ValueError("survey band must be 0 (all), 2, 5, or 6")
    if type(channel) is not int or channel < 0:
        raise ValueError("survey channel must be a non-negative whole number")
    if not channel:
        return
    if channel not in SURVEY_CHANNELS.get(band, ()):
        raise ValueError("survey channel must belong to the selected 2.4, 5, or 6 GHz band")


def parse_channels(output: str) -> tuple[tuple[int, int, int], ...]:
    """Enabled (band, channel, MHz) entries from the current kernel plan."""
    channels = set()
    for line in output.splitlines():
        match = _FREQUENCY.match(line)
        if not match or "disabled" in match[3]:
            continue
        mhz, channel = int(match[1]), int(match[2])
        band, expected = frequency_channel(mhz)
        if band and channel == expected:
            channels.add((band, channel, mhz))
    return tuple(sorted(channels))


def parse_channel_time(output: str):
    """(active ms, busy ms) summed over an `iw survey dump`, or None when it has no times.

    In monitor mode this driver keeps one running pair whatever channel is
    tuned, and files it under a survey row that is not the tuned channel
    (5955 MHz here on 2026-11-17), so the rows are summed, not matched.
    """
    active = busy = 0
    seen = False
    for name, value in _SURVEY_TIME.findall(output):
        if name == "active":
            active += int(value)
            seen = True
        else:
            busy += int(value)
    return (active, busy) if seen else None


def credit_busy(table: dict, centre, width, active_ms, busy_ms, now: float) -> dict:
    """A copy of the busy table with one dwell credited to its tuning.

    Earlier visits fade by `BUSY_KEEP`, so a share describes about the last
    five. ``moved`` records that the counter has ever counted there: it
    stayed at zero on 2.4 GHz beside real traffic (2026-11-17), and a zero
    that means "not counted" must not be shown as an empty channel.
    """
    key = (int(round(centre)), int(width))
    entry = dict(table.get(key) or {"active_ms": 0.0, "busy_ms": 0.0, "moved": False, "visits": 0})
    entry["active_ms"] = entry["active_ms"] * BUSY_KEEP + active_ms
    entry["busy_ms"] = entry["busy_ms"] * BUSY_KEEP + busy_ms
    entry["moved"] = entry["moved"] or busy_ms > 0
    entry["visits"] += 1
    entry["last"] = now
    return {**{name: value for name, value in table.items() if now - value.get("last", now) <= BUSY_STALE_S},
            key: entry}


def covered_channels(centre, width) -> tuple:
    """The 20 MHz control channels (MHz) one tuning listens on."""
    offsets = _CONTROL_OFFSETS.get(int(width))
    return tuple(int(centre) + offset for offset in offsets) if offsets else (int(centre),)


def credit_listen(table: dict, channels, seconds: float) -> dict:
    """A copy of the listening table with one dwell added to each channel it covered.

    The table is seconds listened so far by channel MHz. With the frames
    decoded per channel it gives a rate that does not depend on how the hop
    divides its time: frames per second of listening on that channel.
    """
    if not seconds > 0:
        return table
    updated = dict(table)
    for mhz in channels:
        updated[int(mhz)] = updated.get(int(mhz), 0.0) + seconds
    return updated


def busy_share(table: dict, mhz, now: float):
    """(share 0..1, tuned centre MHz, width MHz) for the tuning covering ``mhz``, or None.

    None means not measured: no recent visit, too little listening, or a
    2.4 GHz tuning where the counter has never moved.
    """
    best = None
    for (centre, width), entry in table.items():
        if abs(mhz - centre) > width / 2 or now - entry.get("last", now) > BUSY_STALE_S:
            continue
        if entry.get("active_ms", 0.0) < BUSY_MIN_MS or not (centre >= 5000 or entry.get("moved")):
            continue
        if best is None or width < best[2]:
            best = (min(1.0, entry["busy_ms"] / entry["active_ms"]), centre, width)
    return best


def busy_text(found) -> str:
    """"7 % busy" for a `busy_share` result, with one decimal below ten percent."""
    if found is None:
        return ""
    percent = 100.0 * found[0]
    return ("%.0f %% busy" if percent >= 10 else "%.1f %% busy") % percent


def busy_summary(table: dict, now: float, limit: int = 4) -> str:
    """The busiest measured tunings for the radio panel, or "" before any is measured."""
    shares = sorted((found for (centre, _width) in table
                     if (found := busy_share(table, centre, now)) is not None),
                    key=lambda found: (-found[0], found[1]))
    if not shares:
        return ""
    listed = ", ".join("%d MHz %s" % (centre, busy_text((share, centre, width)).replace(" busy", ""))
                       for share, centre, width in shares[:limit])
    return "%s (the chip's receiver-busy counter, per tuning; it does not count on 2.4 GHz)" % listed


def _ssid(value: str) -> str:
    # iw quotes arbitrary SSID bytes with \xNN; decode UTF-8 only after those
    # escapes, then apply the same terminal-cell sanitation as the C5 client.
    data = bytearray()
    index = 0
    while index < len(value):
        if value[index:index + 2] == "\\x" and re.fullmatch(r"[0-9a-fA-F]{2}", value[index + 2:index + 4]):
            data.append(int(value[index + 2:index + 4], 16))
            index += 4
        elif value[index:index + 2] == "\\\\":
            data.append(92)
            index += 2
        else:
            data.extend(value[index].encode("utf-8", "replace"))
            index += 1
    return clean_text(data.decode("utf-8", "replace"))


def parse_scan(output: str, *, frequencies=None, max_age_ms: float | None = None) -> list[tuple]:
    """Decode iw scan output into (BSSID, MHz, dBm, width MHz, SSID) rows.

    Only advertised operation information supplies a width; a PHY capability
    does not establish what width an access point is using. Zero means unknown
    or a discontiguous width the scalar field cannot describe. No channel-power
    samples are invented.
    """
    allowed = set(frequencies) if frequencies is not None else None
    rows = {}
    current = None
    section = ""

    def finish():
        if current is None:
            return
        mhz, signal = current.get("mhz"), current.get("signal")
        if mhz is None or signal is None or not frequency_channel(mhz)[0]:
            return
        if allowed is not None and mhz not in allowed:
            return
        if max_age_ms is not None and (current.get("age") is None or current["age"] > max_age_ms):
            return
        if not math.isfinite(signal) or not -150 <= signal <= 0:
            return
        width = current["width"]
        if current.get("vht_code") == 1 and not current.get("new_width"):
            # Revised VHT signaling reuses code 1 for 160 and 80+80 MHz.
            first, second = current.get("vht_seg1"), current.get("vht_seg2")
            if first is None or second is None:
                width = 0
            elif second:
                width = 160 if abs(first - second) == 8 else 0
        if current.get("he_ambiguous"):
            first, second = current.get("he_seg0"), current.get("he_seg1")
            width = 160 if first is not None and second and abs(first - second) == 8 else 0
        row = (current["bssid"], mhz, signal, width, current.get("ssid", ""))
        key = (row[0], row[1])
        if key not in rows or row[2] > rows[key][2]:
            rows[key] = row

    for line in output.splitlines():
        match = _BSS.match(line)
        if match:
            finish()
            current = {"bssid": match[1].lower(), "width": 0}
            section = ""
            continue
        if line.startswith("BSS "):
            finish()
            current = None
        if current is None:
            continue
        text = line.strip()
        lower = text.casefold()
        # Nested lines belong to a subsection (OWE transition, for one) and
        # must not replace the network's own frequency, level or name.
        top = line.startswith("\t") and not line.startswith("\t\t")
        try:
            if top and text.startswith("freq:"):
                current["mhz"] = int(float(text.split()[1]))
            elif top and text.startswith("signal:") and text.endswith(" dBm"):
                current["signal"] = float(text.split()[1])
            elif top and text.startswith("SSID:"):
                current["ssid"] = _ssid(text[5:].lstrip())
            elif top and re.fullmatch(r"last seen: \d+ ms ago", text):
                current["age"] = int(text.split()[2])
            elif line.startswith("\t") and not line.startswith("\t\t") and text.endswith(":"):
                section = lower
            elif section == "ht operation:" and "secondary channel offset:" in lower:
                offset = lower.rsplit(":", 1)[1].strip()
                if offset in ("above", "below"):
                    current["width"] = max(current["width"], 40)
                elif offset == "no secondary":
                    current["width"] = max(current["width"], 20)
            elif section == "vht operation:":
                width = re.search(r"channel width: (\d+)", lower)
                segment = re.search(r"center freq segment ([12]): (\d+)", lower)
                if width:
                    code = int(width[1])
                    current["vht_code"] = code
                    if code:
                        current["width"] = {1: 80, 2: 160}.get(code, 0)
                elif segment:
                    current["vht_seg" + segment[1]] = int(segment[2])
            elif section in ("he operation:", "eht operation:"):
                width = re.fullmatch(r"(?:\* )?channel width: (20|40|80|160|320) mhz", lower)
                segment = re.search(r"center frequency segment ([01]): (\d+)", lower)
                if width:
                    current["width"] = int(width[1])
                    current["new_width"] = True
                    current["he_ambiguous"] = False
                elif "channel width: 80+80 or 160 mhz" in lower:
                    current["width"] = 0
                    current["new_width"] = True
                    current["he_ambiguous"] = True
                elif section == "he operation:" and segment:
                    current["he_seg" + segment[1]] = int(segment[2])
        except (ValueError, IndexError):
            continue
    finish()
    return sorted(rows.values(), key=lambda row: (-row[2], row[1], row[0]))


_AKM_NAMES = {"PSK": "PSK", "FT/PSK": "PSK", "PSK/SHA-256": "PSK", "SAE": "SAE", "FT/SAE": "SAE",
              "SAE-EXT-KEY": "SAE", "FT/SAE-EXT-KEY": "SAE", "OWE": "OWE", "IEEE 802.1X": "EAP",
              "FT/IEEE 802.1X": "EAP", "IEEE 802.1X/SHA-256": "EAP", "IEEE 802.1X/SUITE-B": "EAP192",
              "IEEE 802.1X/SUITE-B-192": "EAP192", "FT/IEEE 802.1X/SHA-384": "EAP192",
              "FILS/SHA-256": "EAP", "FILS/SHA-384": "EAP", "FT-FILS/SHA-256": "EAP", "FT-FILS/SHA-384": "EAP"}
# iw separates the suites with spaces and "IEEE 802.1X" contains one, so the
# names are matched whole, longest first.
_AKM_TOKEN = re.compile("|".join(re.escape(name) for name in sorted(_AKM_NAMES, key=len, reverse=True)))


def parse_scan_details(output: str) -> dict:
    """What each scanned network advertises, keyed by (BSSID, MHz).

    The fields match the monitor reader's: security, standards, streams,
    reported station count and airtime, country, uptime. They come from
    iw's own decoding of the beacon or probe response; nothing is inferred
    beyond the labels of `dot11.security_label` and `standard_label`.
    """
    from . import dot11, oui
    result = {}
    current = None
    section = ""

    def finish():
        if current is None or current.get("mhz") is None:
            return
        info = current["info"]
        info["security"] = dot11.security_label(info, current["privacy"])
        info["standards"] = list(dict.fromkeys(info["standards"]))
        if not info["standards"] and info["rates"]:
            info["standards"] = ["a" if current["mhz"] >= 3000 else
                                 "b" if set(info["rates"]) <= {1.0, 2.0, 5.5, 11.0} else "g"]
        info["roaming"] = "".join(sorted(set(info["roaming"])))
        result[(current["bssid"], current["mhz"])] = info

    for line in output.splitlines():
        match = _BSS.match(line)
        if match:
            finish()
            bssid = match[1].lower()
            current = {"bssid": bssid, "mhz": None, "privacy": False, "info": {
                "ssid": None, "rates": [], "basic_rates": [], "akm": [], "ciphers": [], "rsn": False,
                "wpa1": False, "mfp": "", "wps": False, "standards": [], "streams": 0, "stations": None,
                "utilisation": None, "country": "", "roaming": [], "dtim": None, "remote_id": {}, "dji": False,
                "features": [], "group": "", "caps": "", "bss_color": None, "tx_power": None,
                "wps_vendor": "", "wps_model": "", "wps_device": "", "mgmt_cipher": "",
                "ptksa_replay": None, "gtksa_replay": None,
                "vendor": oui.vendor(bssid), "source": "scan"}}
            section = ""
            continue
        if current is None:
            continue
        info = current["info"]
        text = line.strip()
        lower = text.casefold()
        top = line.startswith("\t") and not line.startswith("\t\t")
        try:
            if top and text.startswith("freq:"):
                current["mhz"] = int(float(text.split()[1]))
            elif top and text.startswith("capability:"):
                current["privacy"] = "privacy" in lower.split()
                folded = lower.replace(" ", "").replace("-", "")
                caps = [label for token, label in (
                    ("shortpreamble", "short preamble"), ("shortslottime", "short slot"),
                    ("spectrummgmt", "spectrum mgmt"), ("qos", "QoS"), ("apsd", "APSD"),
                    ("radiomeasure", "radio measurement")) if token in folded]
                info["caps"] = ", ".join(caps)
            elif top and text.startswith("SSID:"):
                info["ssid"] = _ssid(text[5:].lstrip())
            elif top and lower.startswith(("supported rates:", "extended supported rates:")):
                for token in text.split(":", 1)[1].split():
                    info["rates"].append(float(token.rstrip("*")))
                    if token.endswith("*"):
                        info["basic_rates"].append(float(token.rstrip("*")))
            elif top and text.startswith("beacon interval:"):
                info["interval_tu"] = int(text.split()[2])
            elif top and text.startswith("TSF:"):
                info["uptime_s"] = int(text.split()[1]) / 1e6
            elif top and text.startswith("TIM:"):
                period = re.search(r"DTIM Period (\d+)", text)
                if period:
                    info["dtim"] = int(period[1])
            elif top and text.startswith("Country:"):
                info["country"] = clean_text(text.split()[1], 2)
            if top:
                section = lower.split(":", 1)[0] if ":" in lower else ""
                if section == "rsn":
                    info["rsn"] = True
                elif section == "wpa":
                    info["wpa1"] = True
                elif section == "wps":
                    info["wps"] = True
                elif section == "ht capabilities":
                    info["standards"].append("n")
                elif section == "vht capabilities":
                    info["standards"].append("ac")
                elif section == "he capabilities":
                    info["standards"].append("ax")
                elif section == "eht capabilities":
                    info["standards"].append("be")
                elif section == "rm enabled capabilities":
                    info["roaming"].append("k")
                elif section in ("mobility domain", "unknown ie (54)"):
                    # iw has no printer for the mobility-domain element, so a
                    # survey pass of -u shows it as an unknown information element.
                    info["roaming"].append("r")
                elif section == "extended capabilities" and "bss transition" in lower:
                    info["roaming"].append("v")
            if section in ("rsn", "wpa"):
                if "authentication suites:" in lower:
                    for name in _AKM_TOKEN.findall(text.split(":", 1)[1].upper()):
                        akm = _AKM_NAMES[name]
                        if akm not in info["akm"]:
                            info["akm"].append(akm)
                elif "management group cipher:" in lower or "group management cipher:" in lower:
                    info["mgmt_cipher"] = clean_text(text.split(":", 1)[1].strip(), 24)
                elif "group cipher:" in lower or "pairwise ciphers:" in lower:
                    names = [name for name in text.split(":", 1)[1].split()
                             if name in ("CCMP", "TKIP", "GCMP", "GCMP-256", "CCMP-256")]
                    if "group cipher:" in lower and names:
                        info["group"] = names[0]
                    for name in names:
                        if name not in info["ciphers"]:
                            info["ciphers"].append(name)
                elif section == "rsn" and "capabilities:" in lower:
                    info["mfp"] = "required" if "mfp-required" in lower else "capable" if "mfp-capable" in lower else ""
                    ptk = re.search(r"(\d+)-ptksa-rc", lower)
                    gtk = re.search(r"(\d+)-gtksa-rc", lower)
                    if ptk:
                        info["ptksa_replay"] = int(ptk[1])
                    if gtk:
                        info["gtksa_replay"] = int(gtk[1])
            elif section == "bss load":
                if "station count:" in lower:
                    info["stations"] = int(text.rsplit(":", 1)[1])
                elif "channel utilisation:" in lower:
                    info["utilisation"] = round(int(text.rsplit(":", 1)[1].split("/")[0]) * 100 / 255)
            elif section == "ht capabilities" and "rx mcs rate indexes supported:" in lower:
                # MCS 0-31 are the four spatial streams. 32 is the single-stream
                # 40 MHz duplicate, and higher indexes are not this field.
                usable = [int(value) for value in re.findall(r"\d+", text.split(":", 1)[1]) if int(value) <= 31]
                if usable:
                    info["streams"] = max(info["streams"], min(4, max(usable) // 8 + 1))
            elif section == "vht capabilities" and re.match(r"\d streams: mcs", lower):
                info["streams"] = max(info["streams"], int(lower[0]))
            elif section == "extended capabilities" and "bss transition" in lower:
                info["roaming"].append("v")
            if section == "wps" and ":" in text:
                label = lower.split(":", 1)[0].strip(" *")
                shown = clean_text(text.split(":", 1)[1].strip(), 32)
                if label == "manufacturer" and shown:
                    info["wps_vendor"] = shown
                elif label == "model" and shown:
                    info["wps_model"] = shown
                elif label == "device name" and shown:
                    info["wps_device"] = shown
            if "bss color:" in lower:
                color = re.search(r"bss color:\s*(\d+)", lower)
                if color:
                    info["bss_color"] = int(color[1])
            if "tx power:" in lower and "dbm" in lower:
                info["tx_power"] = int(float(lower.split("tx power:", 1)[1].split()[0]))
            if "capabilities" in section:
                for phrase, feature in (("short gi for 20", "SGI20"), ("short gi for 40", "SGI40"),
                                        ("short gi (80", "SGI80"), ("short gi (160", "SGI160"),
                                        ("ldpc", "LDPC"), ("tx stbc", "STBC"), ("rx stbc", "STBC"),
                                        ("su beamformee", "SU beamformee"), ("su beamformer", "SU beamformer"),
                                        ("mu beamformee", "MU beamformee"), ("twt responder", "TWT responder"),
                                        ("twt requester", "TWT requester")):
                    if phrase in lower and feature not in info["features"]:
                        info["features"].append(feature)
        except (ValueError, IndexError):
            continue
    finish()
    return result


class _CommandError(HogError):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class AC1200Radio:
    """Synchronous passive survey client; one engine thread owns each instance."""

    def __init__(self, interface: str | None = None):
        if interface is not None and not _INTERFACE.fullmatch(interface):
            raise HogError("invalid Wi-Fi interface name")
        self.interface = interface
        self.port_name = interface or "AC1200 USB"
        self.device = None
        self.channels = ()
        self.info = DeviceInfo()
        self.bytes_in = 0
        self.cancelled = lambda: False
        self.log = lambda line: None
        self._iw = None
        self._sudo = False
        self._opened = False
        self._monitor = False
        self._dwell = None
        self._last_scan_s = None
        self._temperature = (None, None)

    @property
    def profile(self):
        from .radios import AC1200_PROFILE
        return AC1200_PROFILE

    def _check_cancelled(self):
        if self.cancelled():
            raise HogCancelled()

    def _check_device(self):
        # Replugging can retain wlan1 while assigning a new phy. Treat either
        # identity change as transport loss so the engine opens a fresh client.
        if self._opened and _device(SYS_NET / self.interface) != self.device:
            raise OSError("AC1200 interface disappeared or changed; reconnect required")

    def _run(self, arguments, *, timeout=4.0, privileged=False):
        self._check_cancelled()
        command = [self._iw, *arguments]
        if privileged and self._sudo:
            sudo = shutil.which("sudo")
            if not sudo:
                raise HogError("Wi-Fi scan needs CAP_NET_ADMIN or root; sudo is unavailable")
            command = [sudo, "-n", *command]
        env = {**os.environ, "LC_ALL": "C"}
        try:
            proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace", env=env)
        except OSError as exc:
            raise HogError("cannot run iw: %s" % exc) from None
        deadline = time.monotonic() + timeout
        try:
            while True:
                self._check_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HogTimeout("Wi-Fi scan command timed out; the driver may still be scanning")
                try:
                    stdout, stderr = proc.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            # Terminating sudo also forwards the signal to its command. Do not
            # issue scan abort: another process may now own the kernel scan.
            # An unprivileged process cannot signal that sudo child; closing
            # the pipes is then the only way to drop it. The timeout or
            # cancellation that got us here stays the error.
            try:
                proc.terminate()
                try:
                    proc.communicate(timeout=0.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate(timeout=0.5)
            except (OSError, subprocess.TimeoutExpired):
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
            raise
        if proc.returncode:
            self._check_device()
            detail = clean_text(stderr or stdout or "iw exited %d" % proc.returncode, 300)
            raise _CommandError(detail)
        self.bytes_in += len(stdout.encode("utf-8"))
        return stdout

    def open(self) -> DeviceInfo:
        self._iw = shutil.which("iw")
        if not self._iw:
            raise HogError("AC1200 surveys need iw; install it with sudo apt install iw")
        devices = list_devices()
        if self.interface is None:
            if not devices:
                raise HogError("no AC1200 MT7921 USB interface found; check USB power and mt7921u")
            if len(devices) != 1:
                raise HogError("multiple AC1200 interfaces found; select one with --wifi-interface")
            self.device = devices[0]
            self.interface = self.device.interface
        else:
            self.device = next((device for device in devices if device.interface == self.interface), None)
            if self.device is None:
                raise HogError("%s is not an AC1200 MT7921 USB interface" % self.interface)
        self.port_name = self.interface
        info = self._run(["dev", self.interface, "info"])
        mode = re.search(r"^\s*type (\S+)", info, re.MULTILINE)
        if not mode or mode[1] != "managed":
            raise HogError("%s must already be in managed mode for passive scans; interface left unchanged" % self.interface)
        try:
            flags = int((SYS_NET / self.interface / "flags").read_text().strip(), 16)
        except (OSError, ValueError):
            raise HogError("cannot read %s link state" % self.interface) from None
        if not flags & 1:
            raise HogError("%s is down; bring up the AC1200 interface before scanning" % self.interface)
        phy = self._run(["phy", self.device.phy, "info"])
        self.channels = parse_channels(phy)
        if not self.channels:
            raise HogError("AC1200 has no enabled scan channels; inspect iw phy and rfkill")
        self._monitor = bool(re.search(r"^\s*\* monitor\s*$", phy, re.MULTILINE))
        self.info = DeviceInfo(family="AC1200 MT7921", mode="WIFI", caps={"HOG", "SURVEY", "SURVEYCHAN", "HOGSTAT", "WIFI_SCAN"},
                               fwopt="Linux mt7921u", limits={})
        self._opened = True
        return self.info

    def close(self):
        self._opened = False

    def sync(self):
        self._check_cancelled()
        self._check_device()

    def present(self):
        """Raise if the interface went away or changed PHY. The chip is asked nothing.

        This is the companion's periodic device check. It must stay off the
        chip: a query during a snapshot session's capture aborts the capture.
        """
        self._check_device()

    def _sensor_readable(self):
        # A scanning client owns nothing but a managed interface. While the
        # interface is a monitor it belongs to another receiver (the snapshot
        # session), whose captures a chip query would interrupt.
        try:
            return (SYS_NET / self.interface / "type").read_text().strip() == "1"
        except OSError:
            return False

    def temperature(self):
        """Chip temperature in C from the driver's sensor; None if it has none.

        The chip is asked at most once per `TEMPERATURE_PERIOD_S`, and only
        while this client may: see `_sensor_readable`.
        """
        self._check_device()
        if not self._opened:
            return None
        read_at, value = self._temperature
        now = time.monotonic()
        if read_at is None or now - read_at >= TEMPERATURE_PERIOD_S:
            value = chip_temperature(SYS_NET / self.interface) if self._sensor_readable() else None
            self._temperature = (now, value)
        return value

    def hog_status(self):
        self._check_device()
        return {"interface": self.interface or "", "phy": self.device.phy if self.device else "",
                "temperature_c": self.temperature(),
                "driver": self.device.driver if self.device else "", "usb_id": self.device.usb_id if self.device else "",
                "scan_type": "passive", "bands": "/".join("2.4" if band == 2 else str(band)
                           for band in sorted({entry[0] for entry in self.channels})) + " GHz",
                "channels": len(self.channels), "monitor_supported": self._monitor,
                "dwell_requested_ms": self._dwell, "dwell_control": "driver (it does not use the requested dwell)",
                "last_scan_s": self._last_scan_s}

    def survey(self, dwell_ms=120, band=0, on_line=None, *, channel=0) -> dict:
        if not self._opened:
            raise HogError("AC1200 interface is not open")
        self._check_device()
        try:
            validate_survey(dwell_ms, band, channel)
        except ValueError as exc:
            raise HogError(str(exc)) from None
        # Refresh each time: a regulatory update must not leave stale enabled
        # channels in the command or the diagnostics panel.
        self.channels = parse_channels(self._run(["phy", self.device.phy, "info"]))
        frequencies = [mhz for entry_band, entry_channel, mhz in self.channels
                       if (not band or entry_band == band) and (not channel or entry_channel == channel)]
        if not frequencies:
            raise HogError("no enabled channels for this survey scope; inspect the driver regulatory plan")
        duration_tu = max(1, round(dwell_ms / 1.024))
        args = ["dev", self.interface, "scan", "-u", "freq", *map(str, frequencies),
                "duration", str(duration_tu), "flush", "passive"]
        timeout = min(180.0, 10.0 + len(frequencies) * dwell_ms / 1000.0)
        busy_until = time.monotonic() + 5.0
        while True:
            started = time.monotonic()
            try:
                output = self._run(args, timeout=timeout, privileged=True)
                break
            except _CommandError as exc:
                self._check_device()
                detail = exc.detail.lower()
                if not self._sudo and os.geteuid() != 0 and ("operation not permitted" in detail or "permission denied" in detail):
                    self._sudo = True
                    continue
                if ("resource busy" in detail or "(-16)" in detail) and time.monotonic() < busy_until:
                    wait_until = min(busy_until, time.monotonic() + 0.4)
                    while time.monotonic() < wait_until:
                        self._check_cancelled()
                        time.sleep(0.05)
                    continue
                if "password" in detail or "not allowed" in detail or "permission" in detail or "operation not permitted" in detail:
                    raise HogError("passive Wi-Fi scan needs CAP_NET_ADMIN or root; sudo -n was unavailable or denied") from None
                raise HogError("AC1200 scan failed: %s" % exc.detail) from None
        elapsed = time.monotonic() - started
        # flush discards entries from before the scan, and age filtering also
        # handles driver/kernel combinations that retain part of the old cache.
        aps = parse_scan(output, frequencies=frequencies, max_age_ms=elapsed * 1000 + 250)
        self._dwell, self._last_scan_s = dwell_ms, elapsed
        band_text = {0: "all enabled bands", 2: "2.4 GHz", 5: "5 GHz", 6: "6 GHz"}[band]
        # mt7921 sends its firmware a dwell of zero whatever is requested
        # (mt76_connac_mcu_hw_scan), and a one-channel scan took 0.19-0.21 s
        # for 30 and for 480 time units on 2026-11-17. The time the scan took
        # is what can be reported.
        scope = "%s, %s; %.1f s, driver-timed dwell" % (
            band_text, "channel %d" % channel if channel else "%d enabled channels" % len(frequencies), elapsed)
        if on_line:
            for ap in aps:
                on_line("SVA %s %d %.1f %d %s" % ap)
        listed = {(ap[0], ap[1]) for ap in aps}
        details = {key: value for key, value in parse_scan_details(output).items() if key in listed}
        return {"channels": [], "aps": aps, "elapsed_us": round(elapsed * 1e6), "scope": scope,
                "frequencies": tuple(frequencies), "dwell_requested_ms": dwell_ms, "details": details}


# 80 MHz block centres on 5 GHz (centre MHz, centre channel). Every block
# holds four 20 MHz control channels at centre -30, -10, +10 and +30 MHz.
_WIDE_BLOCKS_5 = (5210, 5290, 5530, 5610, 5690, 5775, 5855)
# 6 GHz blocks are contiguous: centres at 5985 + 80k MHz while they fit.
_WIDE_BLOCKS_6 = tuple(5985 + 80 * index for index in range(15))
# Control-frequency offset of each subchannel, index 0 at the low edge.
# `iw set freq` needs one of these, and it has to be a channel the driver
# actually has enabled; the low edge is only the default.
_CONTROL_OFFSETS = {
    20: (0,),
    40: (-10, 10),
    80: (-30, -10, 10, 30),
    160: (-70, -50, -30, -10, 10, 30, 50, 70),
}


def _channel_mhz(band: int, channel: int) -> int:
    if band == 2:
        return 2484 if channel == 14 else 2407 + 5 * channel
    if band == 5:
        return 5000 + 5 * channel
    return 5935 if channel == 2 else 5950 + 5 * channel


def _block_members(centre, width):
    return tuple(centre + offset for offset in _CONTROL_OFFSETS[width])


def _control_index(centre, mhz, width=80):
    try:
        return _CONTROL_OFFSETS[width].index(mhz - centre)
    except (KeyError, ValueError):
        return None


def _primary(centre, members, preferred=None, width=80):
    """Which subchannel `iw` should use as the control frequency.

    The held channel wins. Otherwise the lowest primary in the block, which
    is enabled whenever the block itself was accepted.
    """
    if preferred is not None:
        index = _control_index(centre, preferred, width)
        if index is not None:
            return index
    enabled = [(mhz, index) for mhz in members
               if (index := _control_index(centre, mhz, width)) is not None]
    return min(enabled)[1] if enabled else 0


def _usable_block(centre, width, known_mhz):
    """The primaries of a block, or None if any of them is disabled.

    cfg80211 rejects the whole chandef when one primary is disabled
    ("(extension) channel is disabled"), so a partial 80 MHz block must not
    be requested at all.
    """
    members = _block_members(centre, width)
    return members if all(mhz in known_mhz for mhz in members) else None


def monitor_hop_plan(band=0, channel=0, channels=()):
    """Tunings that listen on each Wi-Fi control channel, widest first choice.

    Returns [(control MHz, tuned centre MHz, width MHz, subchannel)] in the
    shape the engine's hop round already consumes. 5 and 6 GHz channels are
    visited as an 80 MHz block when all four primaries are enabled, otherwise
    as a 40 MHz pair or a 20 MHz channel. 2.4 GHz channels are 20 MHz.
    A hop reports the block centre; a hold reports the requested channel and
    selects that primary. ``channels`` is the enabled (band, channel, MHz)
    list from `iw phy`: a band missing from a non-empty list is disabled.
    With no list, the standard channel plan is used.
    """
    enabled = {}
    for entry_band, entry_channel, entry_mhz in channels:
        enabled.setdefault(entry_band, {})[entry_channel] = entry_mhz
    reported = bool(channels)

    def primaries(wanted_band):
        if reported:
            return sorted(enabled.get(wanted_band, {}).items())
        return [(number, _channel_mhz(wanted_band, number)) for number in SURVEY_CHANNELS[wanted_band]]

    def widest(target, known_mhz, centres):
        for centre in centres:
            members = _usable_block(centre, 80, known_mhz)
            if members and target in members:
                return target, centre, 80, _primary(centre, members, target, 80)
        for centre in centres:
            for half in (centre - 20, centre + 20):
                members = _usable_block(half, 40, known_mhz)
                if members and target in members:
                    return target, half, 40, _primary(half, members, target, 40)
        return target, target, 20, 0

    plan = []
    if band in (0, 2):
        for number, mhz in primaries(2):
            if not channel or number == channel:
                plan.append((mhz, mhz, 20, 0))
    for wanted_band, centres in ((5, _WIDE_BLOCKS_5), (6, _WIDE_BLOCKS_6)):
        if band not in (0, wanted_band):
            continue
        known = primaries(wanted_band)
        known_mhz = {mhz for _, mhz in known}
        if channel:
            target = next((mhz for number, mhz in known if number == channel), None)
            if target is None:
                continue
            plan.append(widest(target, known_mhz, centres))
            continue
        covered = set()
        for centre in centres:
            members = _usable_block(centre, 80, known_mhz)
            if members:
                plan.append((centre, centre, 80, _primary(centre, members, width=80)))
                covered.update(members)
        for centre in centres:
            for half in (centre - 20, centre + 20):
                members = _usable_block(half, 40, known_mhz)
                if members and not covered.intersection(members):
                    plan.append((half, half, 40, _primary(half, members, width=40)))
                    covered.update(members)
        for _, mhz in known:
            if mhz not in covered:
                plan.append((mhz, mhz, 20, 0))
    plan.sort(key=lambda entry: entry[1])
    return plan


class AC1200MonitorRadio(AC1200Radio):
    """Continuous monitor-mode listening on the stock driver; never a scan.

    Opening takes the interface over: it must start managed and
    unassociated, NetworkManager is taken off it, and it is switched to
    monitor mode. Closing restores managed mode, the original link state
    and NetworkManager's original management state, and verifies the type
    on the way back. A failure part-way through opening restores what was
    changed before the error is reported. The receiver only listens; it
    never transmits, associates or scans.
    """

    # Closing gives the interface back to managed mode, so a frame reader on
    # it has to stop first. The snapshot session's interface stays a monitor.
    restores_interface = True

    def __init__(self, interface: str | None = None, *, runner=None):
        super().__init__(interface)
        self._runner = runner
        self._restoring = False
        self._taken = False
        self._original_up = True
        self._nm_managed = None
        self._tuning = None
        self.antennas = 0
        self.mhz = 0.0

    @property
    def profile(self):
        from .radios import AC1200_MONITOR_PROFILE
        return AC1200_MONITOR_PROFILE

    # ------------------------------------------------------------- commands
    def _admin(self, command, *, timeout=10.0):
        """Run one system command, with `sudo -n` when unprivileged."""
        if not self._restoring:
            self._check_cancelled()
        if self._runner is not None:
            return self._runner(list(command))
        tool = shutil.which(command[0])
        if tool is None:
            raise HogError("AC1200 monitor mode needs %s; install iproute2/iw" % command[0])
        argv = [tool, *command[1:]]
        if os.geteuid() != 0:
            sudo = shutil.which("sudo")
            if sudo is None:
                raise HogError("AC1200 monitor mode needs root or sudo -n to change the interface mode")
            argv = [sudo, "-n", *argv]
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise HogTimeout("AC1200 monitor command timed out: %s" % " ".join(command)) from None
        except OSError as exc:
            raise HogError("cannot run %s: %s" % (command[0], exc)) from None
        if proc.returncode:
            detail = clean_text(proc.stderr or proc.stdout or "%s exited %d" % (command[0], proc.returncode), 300)
            raise _CommandError(detail)
        return proc.stdout

    def _type(self):
        info = self._admin(["iw", "dev", self.interface, "info"])
        match = re.search(r"^\s*type (\S+)", info, re.MULTILINE)
        return match[1] if match else ""

    # -------------------------------------------------------------- lifecycle
    def open(self) -> DeviceInfo:
        if not shutil.which("iw") or not shutil.which("ip"):
            raise HogError("AC1200 monitor mode needs iw and ip; install iw and iproute2")
        self._iw = shutil.which("iw")
        devices = list_devices()
        if self.interface is None:
            if not devices:
                raise HogError("no AC1200 MT7921 USB interface found; check USB power and mt7921u")
            if len(devices) != 1:
                raise HogError("multiple AC1200 interfaces found; select one with --wifi-interface")
            self.device = devices[0]
            self.interface = self.device.interface
        else:
            self.device = next((device for device in devices if device.interface == self.interface), None)
            if self.device is None:
                raise HogError("%s is not an AC1200 MT7921 USB interface" % self.interface)
        self.port_name = self.interface
        if self._type() != "managed":
            raise HogError("%s must start in managed mode for a monitor session; interface left unchanged"
                           % self.interface)
        link = self._admin(["iw", "dev", self.interface, "link"])
        if not link.startswith("Not connected."):
            raise HogError("%s is associated with a network; refusing to take it into monitor mode"
                           % self.interface)
        phy = self._admin(["iw", "phy", self.device.phy, "info"])
        self.channels = parse_channels(phy)
        if not self.channels:
            raise HogError("AC1200 has no enabled channels; inspect iw phy and rfkill")
        if not re.search(r"^\s*\* monitor\s*$", phy, re.MULTILINE):
            raise HogError("AC1200 driver does not advertise monitor mode")
        antennas = re.search(r"Available Antennas: TX 0x([0-9a-fA-F]+) RX 0x([0-9a-fA-F]+)", phy)
        self.antennas = bin(int(antennas[2], 16)).count("1") if antennas else 0
        try:
            flags = int((SYS_NET / self.interface / "flags").read_text().strip(), 16)
        except (OSError, ValueError):
            raise HogError("cannot read %s link state" % self.interface) from None
        self._original_up = bool(flags & 1)
        if shutil.which("nmcli"):
            # NetworkManager not running, or this interface unknown to it, is
            # not a reason to refuse the listen. Leave its state untouched.
            try:
                managed = self._admin(["nmcli", "-g", "GENERAL.NM-MANAGED", "device", "show",
                                       self.interface]).strip()
            except (HogError, HogTimeout):
                managed = ""
            self._nm_managed = managed if managed in ("yes", "no") else None
        self._taken = True
        try:
            if self._nm_managed is not None:
                self._admin(["nmcli", "device", "set", self.interface, "managed", "no"])
            self._admin(["ip", "link", "set", "dev", self.interface, "down"])
            try:
                self._admin(["iw", "dev", self.interface, "set", "monitor", "control", "otherbss", "fcsfail"])
            except _CommandError:
                self._admin(["iw", "dev", self.interface, "set", "type", "monitor"])
            self._admin(["ip", "link", "set", "dev", self.interface, "up"])
            if self._type() != "monitor":
                raise HogError("%s did not enter monitor mode" % self.interface)
        except BaseException as exc:
            try:
                self._restore()
            except HogError as restore_error:
                raise HogError("%s; and restoring %s failed: %s - fix it with: "
                               "sudo ip link set dev %s down; sudo iw dev %s set type managed; "
                               "sudo ip link set dev %s up"
                               % (exc, self.interface, restore_error, *(self.interface,) * 3)) from None
            raise
        self.info = DeviceInfo(family="AC1200 MT7921", mode="WIFI",
                               caps={"HOG", "MONITOR", "HOGSTAT", "WIFI_SCAN"},
                               fwopt="Linux mt7921u monitor", limits={})
        self._opened = True
        return self.info

    def _restore(self):
        # Restoring is the one command sequence cancellation must not stop:
        # quitting is exactly when the interface has to be given back.
        self._restoring = True
        try:
            return self._restore_steps()
        finally:
            self._restoring = False

    def _restore_steps(self):
        if _device(SYS_NET / self.interface) is None:
            # Unplugged, or reset by its Bluetooth half and not back yet. The
            # kernel dropped the monitor interface with the device and a card
            # that returns starts managed, so nothing is left to give back.
            # Reporting a failed restore here would read as an unconfirmed
            # stop and keep every other receiver closed for the session.
            self._taken = False
            return
        errors = []
        steps = [["ip", "link", "set", "dev", self.interface, "down"],
                 ["iw", "dev", self.interface, "set", "type", "managed"]]
        if self._original_up:
            steps.append(["ip", "link", "set", "dev", self.interface, "up"])
        if self._nm_managed is not None:
            steps.append(["nmcli", "device", "set", self.interface, "managed", self._nm_managed])
        for step in steps:
            try:
                self._admin(step)
            except HogError as exc:
                errors.append(str(exc))
        if not errors:
            try:
                if self._type() != "managed":
                    errors.append("%s did not return to managed mode" % self.interface)
            except HogError as exc:
                errors.append(str(exc))
        self._taken = False
        if errors:
            raise HogError("; ".join(errors))

    def close(self):
        self._opened = False
        self._tuning = None
        if self._taken:
            self._restore()

    def survey(self, dwell_ms=120, band=0, on_line=None, *, channel=0):
        raise HogError("AC1200 monitor receiver listens continuously; it does not run managed "
                       "scans (restart without --monitor to scan)")

    def tune_wifi(self, centre, width=80, primary=0):
        """Point the monitor receiver at a channel block; no scan is taken.

        ``centre`` is the block centre the hop plan chose. ``primary``
        selects the control frequency inside it (0 is the low edge: centre
        -30 MHz at 80 MHz, -10 at 40). A hold passes the requested
        channel's index, and a hop passes the lowest enabled one, so `iw`
        is never pointed at a channel the driver has disabled. Retuning
        takes about 15 ms on this driver (measured 2026-11-17), and a held
        channel is already tuned, so repeats of the same tuning are skipped.
        """
        if not self._opened:
            raise HogError("AC1200 monitor interface is not open")
        self._check_device()
        offsets = _CONTROL_OFFSETS.get(width)
        if offsets is None or not math.isfinite(centre):
            raise HogError("unsupported monitor tuning width %r" % (width,))
        if type(primary) is not int or not 0 <= primary < len(offsets):
            raise HogError("unsupported monitor control subchannel %r" % (primary,))
        tuning = (float(centre), width, primary)
        if tuning == self._tuning:
            return
        control = centre + offsets[primary]
        # A centre on a 20 MHz tune is a usage error (`2437 20 2437`). 40 and
        # 80 MHz need the centre so the control channel is not the low edge.
        command = ["iw", "dev", self.interface, "set", "freq",
                   str(int(round(control))), str(width)]
        if width != 20:
            command.append(str(int(round(centre))))
        self._admin(command)
        self._tuning = tuning
        self.mhz = float(centre)

    def _sensor_readable(self):
        return True     # this receiver put the interface into monitor mode and is its only user

    def channel_time(self):
        """(active ms, busy ms) the chip has counted since it started, or None.

        Only the change across a dwell means anything, and the caller owns
        that arithmetic. The busy time is the chip's own receiver-busy
        counter: on a held 80 MHz block it read 7 % idle and 58 % during a
        10 MB/s download on that block (2026-11-17). Reading needs no
        privilege and takes about 22 ms; a failed read is no value.
        """
        if not self._opened:
            raise HogError("AC1200 monitor interface is not open")
        self._check_device()
        command = ["dev", self.interface, "survey", "dump"]
        try:
            output = (self._runner(["iw", *command]) if self._runner is not None
                      else self._run(command, timeout=2.0))
        except (_CommandError, HogTimeout):
            return None     # the reading is optional: a slow or refused read must not cost the receiver
        return parse_channel_time(output or "")

    def hog_status(self):
        return {"interface": self.interface or "", "phy": self.device.phy if self.device else "",
                "driver": self.device.driver if self.device else "", "usb_id": self.device.usb_id if self.device else "",
                "scan_type": "monitor (continuous hop, passive listen only)",
                "bands": "/".join("2.4" if band == 2 else str(band)
                                  for band in sorted({entry[0] for entry in self.channels})) + " GHz",
                "channels": len(self.channels), "monitor_supported": True,
                "antennas": self.antennas, "tuned_mhz": int(self.mhz) if self.mhz else None}
