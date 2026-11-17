# SPDX-License-Identifier: GPL-3.0-or-later
"""Read 802.11 frames from a monitor interface: networks and their stations.

Everything here is decoded from frames the receiver delivered with a valid
checksum. An access point is listed from its own beacons and probe
responses; a station from frames it sent, or from frames an access point
addressed to it (then its level is unknown and it is marked as not heard).
Payloads are never inspected: only headers and management elements.

The monitor receiver hears one control channel at a time and only frames it
can demodulate, so absence proves nothing, and a station's level is the
level of its own transmissions, not of its access point's.
"""
from __future__ import annotations

import struct
from typing import Optional

from . import oui, remoteid
from .proto import clean_text

AP_EXPIRE_S = 180.0
STATION_EXPIRE_S = 300.0
MAX_STATIONS = 2048
MAX_APS = 1024
MAX_PROBES = 8
# (size, alignment) of the radiotap fields in the first presence word.
_RADIOTAP_FIELDS = ((8, 8), (1, 1), (1, 1), (4, 2), (2, 2), (1, 1), (1, 1), (2, 2), (2, 2), (2, 2),
                    (1, 1), (1, 1), (1, 1), (1, 1), (2, 2), (2, 2), (1, 1), (1, 1), (8, 4), (3, 1),
                    (8, 4), (12, 2), (12, 8), (12, 2), (12, 2), (6, 2), (1, 1), (4, 2))
_AKM = {1: "EAP", 2: "PSK", 3: "EAP", 4: "PSK", 5: "EAP", 6: "PSK", 8: "SAE", 9: "SAE", 11: "EAP192",
        12: "EAP192", 13: "EAP192", 14: "EAP", 15: "EAP", 16: "EAP", 17: "EAP", 18: "OWE", 24: "SAE", 25: "SAE"}
_CIPHERS = {1: "WEP40", 2: "TKIP", 4: "CCMP", 5: "WEP104", 8: "GCMP", 9: "GCMP-256", 10: "CCMP-256"}
_SUBTYPES = {(0, 0): "assoc-req", (0, 1): "assoc-resp", (0, 2): "reassoc-req", (0, 3): "reassoc-resp",
             (0, 4): "probe-req", (0, 5): "probe-resp", (0, 8): "beacon", (0, 10): "disassoc",
             (0, 11): "auth", (0, 12): "deauth", (0, 13): "action"}


def mac(data: bytes) -> str:
    return ":".join("%02x" % byte for byte in data)


def is_group(address: bytes) -> bool:
    return bool(address[0] & 1)


def channel_mhz(channel: int, near_mhz: int) -> int:
    """Centre of a channel number in the band the frame was received in."""
    if near_mhz < 3000:
        return 2484 if channel == 14 else 2407 + 5 * channel if 1 <= channel <= 13 else 0
    if near_mhz < 5945:
        return 5000 + 5 * channel if 1 <= channel <= 196 else 0
    return 5950 + 5 * channel if 1 <= channel <= 233 else 0


def parse_radiotap(packet: bytes):
    """(fields, header length) of a radiotap header, or (None, 0) if malformed.

    The first presence word's fields are read: receive time, flags, rate,
    channel, level and the width hints of the MCS/VHT/HE fields. Drivers
    with several receive chains (this card has two) repeat the header in
    further namespaces carrying one antenna's level each; those become
    ``antennas``, in chain order, while ``signal`` stays the combined
    level the driver reports first. ``phy`` names the frame's generation
    (Wi-Fi 4/5/6) when its MCS, VHT or HE field is present; no rate is
    invented for those frames, whose radiotap carries no legacy rate.
    """
    if len(packet) < 8 or packet[0] != 0:
        return None, 0
    length = struct.unpack_from("<H", packet, 2)[0]
    if length < 8 or length > len(packet):
        return None, 0
    words = [struct.unpack_from("<I", packet, 4)[0]]
    offset = 8
    while words[-1] & 0x80000000:
        if offset + 4 > length:
            return None, 0
        words.append(struct.unpack_from("<I", packet, offset)[0])
        offset += 4
    fields = {"flags": 0, "mhz": 0, "signal": None, "rate": None, "width": 0,
              "antennas": (), "phy": ""}
    chains = []
    for index, word in enumerate(words):
        chain = {"signal": None, "antenna": None}
        for bit, (size, align) in enumerate(_RADIOTAP_FIELDS):
            if not word & (1 << bit):
                continue
            offset = (offset + align - 1) & ~(align - 1)
            if offset + size > length:
                break
            if bit == 5:
                chain["signal"] = struct.unpack_from("<b", packet, offset)[0]
            elif bit == 11:
                chain["antenna"] = packet[offset]
            if index == 0:
                if bit == 0:
                    fields["tsft"] = struct.unpack_from("<Q", packet, offset)[0]
                elif bit == 1:
                    fields["flags"] = packet[offset]
                elif bit == 2:
                    fields["rate"] = packet[offset] * 0.5
                elif bit == 3:
                    fields["mhz"] = struct.unpack_from("<H", packet, offset)[0]
                elif bit == 5:
                    fields["signal"] = chain["signal"]
                elif bit == 19:
                    known, flags = packet[offset], packet[offset + 1]
                    if known & 1:
                        fields["width"] = 40 if flags & 3 == 1 else 20
                elif bit == 21:
                    known = struct.unpack_from("<H", packet, offset)[0]
                    if known & 0x40:
                        code = packet[offset + 3] & 0x1F
                        fields["width"] = 20 if code == 0 else 40 if code <= 3 else 80 if code <= 10 else 160
                elif bit == 23:
                    data1, _, _, _, data5 = struct.unpack_from("<HHHHH", packet, offset)
                    if data1 & 0x4000:
                        fields["width"] = {0: 20, 1: 40, 2: 80, 3: 160}.get(data5 & 0xF, 0)
            offset += size
        chains.append(chain)
    fields["antennas"] = tuple(chain["signal"] for index, chain in enumerate(chains)
                               if chain["signal"] is not None
                               and (chain["antenna"] is not None or index > 0))
    present = words[0]
    fields["phy"] = ("Wi-Fi 6" if present & (1 << 23) else "Wi-Fi 5" if present & (1 << 21)
                     else "Wi-Fi 4" if present & (1 << 19) else "")
    return fields, length


def _suites(data: bytes, offset: int):
    if offset + 2 > len(data):
        return [], len(data)
    count = struct.unpack_from("<H", data, offset)[0]
    offset += 2
    present = min(count, max(0, (len(data) - offset) // 4))
    suites = [data[offset + 4 * index:offset + 4 * index + 4] for index in range(present)]
    return suites, offset + 4 * count


def _rsn(data: bytes, into: dict, oui_prefix: bytes) -> None:
    """RSN element body (also the WPA1 vendor element after its header)."""
    if len(data) < 6:
        return
    group = data[2:6]
    pairwise, offset = _suites(data, 6)
    akms, offset = _suites(data, offset)
    for suite in akms:
        if suite[:3] == oui_prefix:
            name = _AKM.get(suite[3])
            if name and name not in into["akm"]:
                into["akm"].append(name)
    for suite in [group, *pairwise]:
        if suite[:3] == oui_prefix:
            name = _CIPHERS.get(suite[3])
            if name and name not in into["ciphers"]:
                into["ciphers"].append(name)
    if oui_prefix == b"\x00\x0f\xac" and offset + 2 <= len(data):
        capabilities = struct.unpack_from("<H", data, offset)[0]
        into["mfp"] = "required" if capabilities & 0x40 else "capable" if capabilities & 0x80 else ""


def _streams(mask: int) -> int:
    """Spatial streams in a VHT/HE MCS map (two bits each, 3 = unsupported)."""
    return sum(1 for index in range(8) if (mask >> (2 * index)) & 3 != 3)


def parse_elements(data: bytes, *, privacy: bool = False, near_mhz: int = 0) -> dict:
    """Management-frame information elements as network details.

    ``security`` is derived only from what the frame advertises. Truncated
    input yields the elements that were complete.
    """
    out = {"ssid": None, "hidden": False, "channel": 0, "country": "", "stations": None,
           "utilisation": None, "akm": [], "ciphers": [], "mfp": "", "wps": False, "wpa1": False,
           "rsn": False, "standards": [], "width": 0, "streams": 0, "remote_id": {}, "dji": False,
           "roaming": [], "dtim": None, "rates": []}
    ht_width = vht_code = 0
    vht_seg = (0, 0)
    he_width = eht_width = 0
    operation = False
    offset = 0
    while offset + 2 <= len(data):
        kind, length = data[offset], data[offset + 1]
        value = data[offset + 2:offset + 2 + length]
        if len(value) < length:
            break
        offset += 2 + length
        if kind == 0:
            out["hidden"] = not value or not any(value)
            out["ssid"] = "" if out["hidden"] else clean_text(value.decode("utf-8", "replace"), 32)
        elif kind in (1, 50):
            out["rates"] += [(byte & 0x7F) * 0.5 for byte in value if (byte & 0x7F) not in (0x7F, 0x7E, 0x7B)]
        elif kind == 3 and value:
            out["channel"] = value[0]
        elif kind == 5 and len(value) >= 2:
            out["dtim"] = value[1]
        elif kind == 7 and len(value) >= 2:
            out["country"] = clean_text(value[:2].decode("ascii", "replace"), 2)
        elif kind == 11 and len(value) >= 3:
            out["stations"] = struct.unpack_from("<H", value)[0]
            out["utilisation"] = round(value[2] * 100 / 255)
        elif kind == 45 and len(value) >= 7:
            out["standards"].append("n")
            out["streams"] = max(out["streams"], sum(1 for byte in value[3:7] if byte))
        elif kind == 48:
            out["rsn"] = True
            _rsn(value, out, b"\x00\x0f\xac")
        elif kind == 54:
            out["roaming"].append("r")
        elif kind == 61 and len(value) >= 2:
            operation = True
            out["channel"] = out["channel"] or value[0]
            ht_width = 40 if value[1] & 3 in (1, 3) and value[1] & 4 else 20
        elif kind == 70:
            out["roaming"].append("k")
        elif kind == 127 and len(value) >= 3 and value[2] & 0x08:
            out["roaming"].append("v")
        elif kind == 191 and len(value) >= 8:
            out["standards"].append("ac")
            out["streams"] = max(out["streams"], _streams(struct.unpack_from("<H", value, 4)[0]))
        elif kind == 192 and len(value) >= 3:
            operation = True
            vht_code, vht_seg = value[0], (value[1], value[2])
        elif kind == 255 and value:
            ext, body = value[0], value[1:]
            if ext == 35 and len(body) >= 21:
                out["standards"].append("ax")
                out["streams"] = max(out["streams"], _streams(struct.unpack_from("<H", body, 17)[0]))
            elif ext == 36 and len(body) >= 6:
                parameters = body[0] | body[1] << 8 | body[2] << 16
                at = 6 + (3 if parameters & 0x4000 else 0) + (1 if parameters & 0x8000 else 0)
                if parameters & 0x20000 and at + 5 <= len(body):
                    operation = True
                    out["channel"] = out["channel"] or body[at]
                    he_width = {0: 20, 1: 40, 2: 80, 3: 160}.get(body[at + 1] & 3, 0)
            elif ext == 108:
                out["standards"].append("be")
            elif ext == 106 and len(body) >= 6 and body[0] & 1:
                operation = True
                eht_width = {0: 20, 1: 40, 2: 80, 3: 160, 4: 320}.get(body[5] & 7, 0)
        elif kind == 221 and len(value) >= 4:
            prefix, vendor_type, body = value[:3], value[3], value[4:]
            if prefix == b"\x00\x50\xf2" and vendor_type == 1:
                out["wpa1"] = True
                _rsn(body, out, b"\x00\x50\xf2")
            elif prefix == b"\x00\x50\xf2" and vendor_type == 4:
                out["wps"] = True
            elif prefix == remoteid.WIFI_OUI and vendor_type == remoteid.APPLICATION_CODE:
                out["remote_id"] = remoteid.from_wifi_element(value[3:])
            elif prefix == b"\x26\x37\x12":
                out["dji"] = True
    width = eht_width or he_width
    if not width:
        if vht_code == 1:
            width = 160 if vht_seg[1] and abs(vht_seg[0] - vht_seg[1]) == 8 else 80 if not vht_seg[1] else 0
        elif vht_code in (2, 3):
            width = 160 if vht_code == 2 else 0
        else:
            width = ht_width
    # A width of 0 from an operation element is discontiguous (80+80). The
    # 20 MHz default is only for a legacy network that advertised rates and
    # no operation element.
    out["width"] = width if width or operation else (20 if out["rates"] else 0)
    if not out["standards"] and out["rates"]:
        legacy = set(out["rates"])
        out["standards"].append("a" if near_mhz >= 3000 else "b" if legacy <= {1.0, 2.0, 5.5, 11.0} else "g")
    out["standards"] = list(dict.fromkeys(out["standards"]))
    out["roaming"] = "".join(sorted(set(out["roaming"])))
    out["security"] = security_label(out, privacy)
    return out


def security_label(details: dict, privacy: bool) -> str:
    akm = details["akm"]
    if details["rsn"] and akm:
        sae, psk, owe = "SAE" in akm, "PSK" in akm, "OWE" in akm
        if "EAP192" in akm:
            return "WPA3-EAP"
        if "EAP" in akm:
            return "WPA3-EAP" if sae else "WPA2-EAP"
        if sae and psk:
            return "WPA2/3"
        if sae:
            return "WPA3"
        if owe:
            return "OWE"
        if psk:
            return "WPA/WPA2" if details["wpa1"] else "WPA2"
    if details["rsn"]:
        # Protected by a key management suite this table does not name (DPP,
        # a vendor's): the network is not open and certainly not WEP.
        return "RSN"
    if details["wpa1"]:
        return "WPA"
    if details["ssid"] is None and not details["rates"]:
        return "?"              # no elements were decoded: nothing to judge by
    return "WEP" if privacy else "Open"


def standard_label(standards) -> str:
    """The newest advertised amendment, as the Wi-Fi generation people know."""
    for letter, label in (("be", "Wi-Fi 7"), ("ax", "Wi-Fi 6"), ("ac", "Wi-Fi 5"), ("n", "Wi-Fi 4"),
                          ("g", "11g"), ("a", "11a"), ("b", "11b")):
        if letter in standards:
            return label
    return ""


def parse_frame(frame: bytes):
    """Header fields of one 802.11 frame, or None when it is too short."""
    if len(frame) < 10:
        return None
    control = struct.unpack_from("<H", frame)[0]
    if control & 3:
        return None             # not protocol version 0
    kind, subtype = (control >> 2) & 3, (control >> 4) & 15
    out = {"type": kind, "subtype": subtype, "to_ds": bool(control & 0x100), "from_ds": bool(control & 0x200),
           "protected": bool(control & 0x4000), "addr1": frame[4:10], "addr2": None, "addr3": None, "body": b""}
    if kind == 1:
        # CTS and ACK carry a receiver only; the others here name both ends.
        if subtype in (8, 9, 10, 11, 14, 15, 4, 5) and len(frame) >= 16:
            out["addr2"] = frame[10:16]
        return out
    if len(frame) < 24:
        return None
    out["addr2"], out["addr3"] = frame[10:16], frame[16:22]
    if kind == 0:
        out["body"] = frame[24 + (4 if control & 0x8000 else 0):]
    return out


class Observatory:
    """Networks and stations accumulated from frames; one thread feeds it."""

    def __init__(self):
        self.aps = {}
        self.stations = {}
        self.frames = 0
        self.dropped = 0
        self.kinds = {"beacon": 0, "probe": 0, "data": 0, "control": 0, "other": 0}

    # ---------------------------------------------------------------- feed
    def packet(self, packet: bytes, now: float) -> None:
        radio, length = parse_radiotap(packet)
        if radio is None:
            self.dropped += 1
            return
        frame = packet[length:]
        if radio["flags"] & 0x40:           # bad checksum: never trusted
            self.dropped += 1
            return
        if radio["flags"] & 0x10 and len(frame) >= 4:
            frame = frame[:-4]
        header = parse_frame(frame)
        if header is None:
            self.dropped += 1
            return
        self.frames += 1
        self.frame(radio, header, now)

    def _ap(self, bssid: bytes, radio: dict, now: float):
        key = mac(bssid)
        entry = self.aps.get(key)
        if entry is None:
            if len(self.aps) >= MAX_APS:
                # Invented networks (a beacon flood) are heard once or twice
                # each; the ones that keep beaconing stay.
                weakest = min(self.aps, key=lambda name: (self.aps[name]["frames"], self.aps[name]["last"]))
                del self.aps[weakest]
            entry = self.aps[key] = {"bssid": key, "mhz": radio["mhz"], "signal": None, "first": now,
                                     "last": now, "beacons": 0, "frames": 0, "ssid": "", "width": 0,
                                     "details": {}, "vendor": oui.vendor(key),
                                     "antennas": (), "phy": "", "rate": None}
        return entry

    def _station(self, address: bytes, now: float):
        key = mac(address)
        entry = self.stations.get(key)
        if entry is None:
            if len(self.stations) >= MAX_STATIONS:
                oldest = min(self.stations, key=lambda name: self.stations[name]["last"])
                del self.stations[oldest]
            entry = self.stations[key] = {"mac": key, "bssid": "", "signal": None, "first": now, "last": now,
                                          "frames": 0, "sent": 0, "probes": [], "mhz": 0, "heard": False,
                                          "local": oui.is_local(key), "vendor": oui.vendor(key),
                                          "antennas": (), "phy": "", "rate": None, "width": 0}
        return entry

    @staticmethod
    def _level(entry: dict, radio: dict) -> None:
        if radio["signal"] is not None and -120 <= radio["signal"] <= 0:
            previous = entry["signal"]
            entry["signal"] = radio["signal"] if previous is None else 0.7 * previous + 0.3 * radio["signal"]
        # Per-chain levels and the frame's own PHY description ride along
        # with the level they were received at; a frame without them (a
        # legacy beacon) does not erase what a later frame reported.
        if radio.get("antennas"):
            entry["antennas"] = tuple(value for value in radio["antennas"] if -120 <= value <= 0)
        if radio.get("phy"):
            entry["phy"] = radio["phy"]
        if radio.get("rate") is not None:
            entry["rate"] = radio["rate"]
        if radio.get("width"):
            entry["width"] = radio["width"]

    def _heard(self, address: bytes, radio: dict, now: float, bssid: Optional[bytes] = None):
        """A station that transmitted this frame."""
        if is_group(address):
            return None
        entry = self._station(address, now)
        entry["last"], entry["heard"] = now, True
        entry["frames"] += 1
        entry["sent"] += 1
        entry["mhz"] = radio["mhz"] or entry["mhz"]
        self._level(entry, radio)
        if bssid is not None and not is_group(bssid):
            entry["bssid"] = mac(bssid)
        return entry

    def _addressed(self, address: bytes, bssid: bytes, radio: dict, now: float, *, member: bool = True) -> None:
        """A station an access point transmitted to; its own level is unknown.

        ``member`` is False for frames any station in range can be sent (a
        probe response answers a scan): they show the station exists, not
        which network it belongs to.
        """
        if is_group(address) or is_group(bssid):
            return
        entry = self._station(address, now)
        entry["last"] = now
        entry["frames"] += 1
        if member:
            entry["bssid"] = mac(bssid)
        entry["mhz"] = radio["mhz"] or entry["mhz"]

    def _left(self, address: bytes, bssid: bytes) -> None:
        """A deauthentication or disassociation ends the station's membership."""
        entry = self.stations.get(mac(address))
        if entry is not None and entry["bssid"] == mac(bssid):
            entry["bssid"] = ""

    def frame(self, radio: dict, header: dict, now: float) -> None:
        kind, subtype = header["type"], header["subtype"]
        addr1, addr2, addr3 = header["addr1"], header["addr2"], header["addr3"]
        if kind == 0:
            name = _SUBTYPES.get((0, subtype), "")
            if name in ("beacon", "probe-resp") and len(header["body"]) >= 12:
                self.kinds["beacon"] += 1
                entry = self._ap(addr3, radio, now)
                timestamp, interval, capability = struct.unpack_from("<QHH", header["body"])
                details = parse_elements(header["body"][12:], privacy=bool(capability & 0x10),
                                         near_mhz=radio["mhz"])
                entry["last"] = now
                entry["frames"] += 1
                entry["beacons"] += name == "beacon"
                self._level(entry, radio)
                # A beacon heard on a neighbouring channel still names its own.
                advertised = channel_mhz(details["channel"], radio["mhz"]) if details["channel"] else 0
                entry["mhz"] = advertised or radio["mhz"] or entry["mhz"]
                if details["ssid"] or not entry["ssid"]:
                    entry["ssid"] = details["ssid"] or ""
                entry["width"] = details["width"] or entry["width"]
                details["interval_tu"] = interval
                details["uptime_s"] = timestamp / 1e6
                details["ibss"] = bool(capability & 2)
                # A beacon is the network's whole statement, so what it stops
                # advertising (a load of zero, WPS switched off) goes. A probe
                # response can omit what the beacon carries (TIM, load), and a
                # hidden network's beacon omits the name its response gave.
                merged = dict(entry["details"])
                merged.update({key: value for key, value in details.items()
                               if (name == "beacon" and key != "ssid") or key not in merged
                               or value not in (None, "", [], {}, 0, False)})
                # The label follows what is known of the network, not what
                # this one frame happened to carry.
                merged["security"] = security_label(merged, bool(capability & 0x10))
                entry["details"] = merged
                if name == "probe-resp":
                    self._addressed(addr1, addr3, radio, now, member=False)
            elif name == "probe-req":
                self.kinds["probe"] += 1
                station = self._heard(addr2, radio, now)
                if station is not None:
                    ssid = parse_elements(header["body"])["ssid"]
                    if ssid and ssid not in station["probes"] and len(station["probes"]) < MAX_PROBES:
                        station["probes"].append(ssid)
            elif name in ("assoc-req", "reassoc-req"):
                self.kinds["other"] += 1
                self._heard(addr2, radio, now, addr1)
            elif name:
                self.kinds["other"] += 1
                # Auth, action, deauth and the responses run in both
                # directions; the BSSID field says which end is the network.
                leaving = name in ("deauth", "disassoc")
                if addr2 == addr3:
                    self._addressed(addr1, addr3, radio, now, member=not leaving)
                    if leaving:
                        self._left(addr1, addr3)
                elif addr1 == addr3:
                    self._heard(addr2, radio, now, None if leaving else addr3)
                    if leaving:
                        self._left(addr2, addr3)
            return
        if kind == 2:
            self.kinds["data"] += 1
            if header["to_ds"] and not header["from_ds"]:
                self._heard(addr2, radio, now, addr1)
            elif header["from_ds"] and not header["to_ds"]:
                self._addressed(addr1, addr2, radio, now)
                known = self.aps.get(mac(addr2))
                if known is not None:
                    known["last"] = now
                    known["frames"] += 1
            elif not header["to_ds"] and not header["from_ds"]:
                self._heard(addr2, radio, now, addr3 if not is_group(addr3) and addr3 != addr2 else None)
            return
        if kind == 1:
            self.kinds["control"] += 1
            if addr2 is None:
                return
            sender, receiver = mac(addr2), mac(addr1)
            if subtype == 10:                   # PS-Poll: station to its access point
                self._heard(addr2, radio, now, addr1)
            elif sender in self.aps:
                self._addressed(addr1, addr2, radio, now)
            elif receiver in self.aps:
                self._heard(addr2, radio, now, addr1)
            elif sender in self.stations:
                self._heard(addr2, radio, now)

    # -------------------------------------------------------------- output
    def expire(self, now: float) -> None:
        for key in [key for key, entry in self.aps.items() if now - entry["last"] > AP_EXPIRE_S]:
            del self.aps[key]
        for key in [key for key, entry in self.stations.items() if now - entry["last"] > STATION_EXPIRE_S]:
            del self.stations[key]

    def publish(self):
        """(survey tuples, details by (bssid, MHz), stations by address)."""
        counts = {}
        for station in self.stations.values():
            if station["bssid"]:
                counts[station["bssid"]] = counts.get(station["bssid"], 0) + 1
        rows, details = [], {}
        for entry in self.aps.values():
            if entry["signal"] is None or not entry["mhz"]:
                continue
            identity = (entry["bssid"], entry["mhz"])
            rows.append((entry["bssid"], entry["mhz"], round(entry["signal"], 1), entry["width"], entry["ssid"]))
            details[identity] = {**entry["details"], "vendor": entry["vendor"], "last": entry["last"],
                                 "first": entry["first"], "beacons": entry["beacons"],
                                 "frames": entry["frames"], "clients": counts.get(entry["bssid"], 0),
                                 "antennas": entry.get("antennas", ()), "phy": entry.get("phy", ""),
                                 "source": "monitor"}
        rows.sort(key=lambda row: (-row[2], row[1], row[0]))
        stations = {}
        for key, entry in self.stations.items():
            network = self.aps.get(entry["bssid"])
            # A station works on its network's channel, whichever control
            # subchannel the receiver happened to hear its frame on.
            stations[key] = {**entry, "probes": tuple(entry["probes"]),
                             "mhz": network["mhz"] if network and network["mhz"] else entry["mhz"]}
        return rows, details, stations


def chain_text(values) -> str:
    """One receiver level per antenna chain, in chain order."""
    levels = tuple(int(value) for value in values or ())
    if not levels:
        return ""
    joined = "/".join("%d" % value for value in levels)
    return ("chain %s dBm" if len(levels) == 1 else "chains %s dBm") % joined


def network_lines(ap, details: dict, stations=(), now: float = 0.0) -> list:
    """Detail rows for one network: what its own frames advertise."""
    bssid, mhz, signal, width, ssid = ap[:5]
    rows = [("SSID", ssid or "(hidden)"), ("BSSID", bssid + ("  " + details["vendor"] if details.get("vendor") else "")),
            ("Channel", "%d MHz, %s MHz wide" % (mhz, width or "--")), ("Level", "%.0f dBm" % signal)]
    if details.get("antennas"):
        rows.append(("Antennas", chain_text(details["antennas"])))
    if details.get("security"):
        text = details["security"]
        if details.get("ciphers"):
            text += " (" + "/".join(details["ciphers"]) + ")"
        if details.get("mfp"):
            text += ", management frame protection " + details["mfp"]
        if details.get("wps"):
            text += ", WPS"
        rows.append(("Security", text))
    standard = standard_label(details.get("standards") or ())
    if standard:
        text = standard
        if details.get("streams"):
            text += ", %d stream%s" % (details["streams"], "" if details["streams"] == 1 else "s")
        rows.append(("Standard", text))
    if details.get("stations") is not None:
        rows.append(("Load", "%d stations, %d%% airtime (as the network reports)" % (
            details["stations"], details.get("utilisation") or 0)))
    if details.get("country"):
        rows.append(("Country", details["country"]))
    if details.get("uptime_s"):
        seconds = int(details["uptime_s"])
        rows.append(("Uptime", "%dd %02d:%02d (beacon clock)" % (seconds // 86400, seconds % 86400 // 3600,
                                                               seconds % 3600 // 60)))
    if details.get("interval_tu"):
        rows.append(("Beacon", "every %d TU%s" % (details["interval_tu"],
                                                  ", DTIM %d" % details["dtim"] if details.get("dtim") else "")))
    if details.get("roaming"):
        rows.append(("Roaming", "802.11" + "/".join(details["roaming"])))
    if details.get("dji"):
        rows.append(("Vendor data", "DJI drone ID element present"))
    for label, value in remoteid.lines(details.get("remote_id") or {}):
        rows.append(("RID " + label, value))
    if details.get("source") == "monitor":
        rows.append(("Heard", "%d beacons, %d frames" % (details.get("beacons", 0), details.get("frames", 0))))
    members = sorted((station for station in stations if station.get("bssid") == bssid),
                     key=lambda station: -(station["signal"] if station["signal"] is not None else -200))
    if members:
        rows.append(("Stations", "%d seen with this network" % len(members)))
        for station in members:
            rows.append(("", station_summary(station, now)))
    elif details.get("source") == "monitor":
        rows.append(("Stations", "none seen yet; t holds this channel"))
    return rows


def station_summary(station: dict, now: float = 0.0) -> str:
    level = "%4.0f dBm" % station["signal"] if station.get("signal") is not None else "not heard"
    name = station.get("vendor") or ("random" if station.get("local") else "")
    age = max(0, int(now - station["last"])) if now else 0
    return "%s  %s  %s  %d frames  %ds" % (station["mac"], level, name or "--", station["frames"], age)


def station_lines(station: dict, aps=(), now: float = 0.0) -> list:
    rows = [("Address", station["mac"] + ("  randomised" if station.get("local") else "")),
            ("Vendor", station.get("vendor") or ("none (local address)" if station.get("local") else "unknown")),
            ("Level", "%.0f dBm" % station["signal"] if station.get("signal") is not None
             else "not heard directly (addressed by its access point)")]
    if station.get("antennas"):
        rows.append(("Antennas", chain_text(station["antennas"])))
    phy = []
    if station.get("phy"):
        phy.append(station["phy"])
    if station.get("width"):
        phy.append("%d MHz" % station["width"])
    if station.get("rate") is not None:
        phy.append("%g Mb/s" % station["rate"])
    if phy:
        rows.append(("Last frame", ", ".join(phy)))
    network = next((ap for ap in aps if ap[0] == station.get("bssid")), None)
    if station.get("bssid"):
        rows.append(("Network", "%s  %s" % (station["bssid"], (network[4] or "(hidden)") if network else "")))
    else:
        rows.append(("Network", "none seen (probing or between networks)"))
    if station.get("mhz"):
        rows.append(("Channel", "%d MHz" % station["mhz"]))
    rows.append(("Frames", "%d, %d sent by it" % (station["frames"], station.get("sent", 0))))
    if station.get("probes"):
        rows.append(("Asked for", ", ".join(station["probes"])))
    if now:
        rows.append(("Seen", "first %ds ago, last %ds ago" % (max(0, int(now - station["first"])),
                                                              max(0, int(now - station["last"])))))
    return rows
