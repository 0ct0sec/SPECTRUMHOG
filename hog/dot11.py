# SPDX-License-Identifier: GPL-3.0-or-later
"""Read 802.11 frames from a monitor interface: networks, stations, handshakes.

Everything here is decoded from frames the receiver delivered with a valid
checksum. An access point is listed from its own beacons and probe
responses; a station from frames it sent, or from frames an access point
addressed to it (then its level is unknown and it is marked as not heard).
Management elements are read in full. Data frames contribute their header
(direction, retry, power-save, QoS) and, when the frame is unprotected and
its SNAP type is EAPOL, the EAPOL header.

An EAPOL-Key record keeps the message name, replay counter, descriptor,
flags, nonce, MIC, key data and any PMKID carried in the clear. Encrypted
key data is kept as received and is not decrypted. Nothing is transmitted
to provoke an exchange. Other encrypted data payloads are not read.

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
MAX_HANDSHAKES = 512
MAX_MESSAGES = 16
MAX_HEARD_CHANNELS = 256    # frequencies the per-channel frame counter keeps; a header can name any
BLOCK_SPAN_MHZ = 60         # farthest control channel from the tuned one inside an 80 MHz block
MAX_NEIGHBORS = 16      # entries kept from one network's reduced neighbor reports
MAX_PROFILES = 16       # networks one beacon may speak for (multiple BSSID)
_AUTH = {0: "open", 1: "shared key", 2: "FT", 3: "SAE", 4: "FILS"}
_REASONS = {1: "unspecified", 2: "previous auth invalid", 3: "leaving", 4: "inactivity",
            5: "AP full", 6: "class 2 frame", 7: "class 3 frame", 8: "leaving",
            15: "4-way timeout", 16: "group key timeout", 17: "bad element",
            23: "802.1X failed", 34: "poor channel"}
_EAP_TYPES = {1: "identity", 2: "notification", 3: "NAK", 4: "MD5", 13: "TLS", 17: "LEAP",
              18: "SIM", 21: "TTLS", 23: "AKA", 25: "PEAP", 26: "MSCHAPv2", 43: "FAST",
              47: "PSK", 50: "AKA'", 52: "PWD", 55: "TEAP"}
_DESC = {1: "WPA RC4", 2: "CCMP", 3: "CMAC", 254: "WPA"}
_ACK = ("normal", "no ack", "no explicit ack", "block ack")
_MGMT_CIPHERS = {6: "BIP-CMAC-128", 11: "BIP-GMAC-128", 12: "BIP-GMAC-256", 13: "BIP-CMAC-256"}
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
              "antennas": (), "phy": "", "mcs": None, "nss": None, "gi": "", "fec": "",
              "he": "", "bss_color": None}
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
                    known, flags, mcs = packet[offset], packet[offset + 1], packet[offset + 2]
                    if known & 1:
                        fields["width"] = 40 if flags & 3 == 1 else 20
                    if known & 0x02:
                        fields["mcs"] = mcs
                        if mcs <= 31:
                            fields["nss"] = mcs // 8 + 1
                    if known & 0x04:
                        fields["gi"] = "short" if flags & 0x04 else "long"
                    if known & 0x10:
                        fields["fec"] = "LDPC" if flags & 0x10 else "BCC"
                elif bit == 21:
                    known = struct.unpack_from("<H", packet, offset)[0]
                    if known & 0x40:
                        code = packet[offset + 3] & 0x1F
                        fields["width"] = 20 if code == 0 else 40 if code <= 3 else 80 if code <= 10 else 160
                    nss = packet[offset + 4] & 0x0F
                    if nss:
                        fields["nss"] = nss
                        mcs = packet[offset + 4] >> 4
                        if mcs != 15:
                            fields["mcs"] = mcs
                        fields["fec"] = "LDPC" if packet[offset + 8] & 1 else "BCC"
                    if known & 0x04:
                        fields["gi"] = "short" if packet[offset + 2] & 0x04 else "long"
                elif bit == 23:
                    data1, data2, data3, _, data5, data6 = struct.unpack_from("<HHHHHH", packet, offset)
                    if data1 & 0x4000:
                        fields["width"] = {0: 20, 1: 40, 2: 80, 3: 160}.get(data5 & 0xF, 0)
                    if data1 & 0x0020:
                        fields["mcs"] = (data3 >> 8) & 0xF
                    nsts = data6 & 0xF
                    if nsts:
                        fields["nss"] = nsts // 2 if data1 & 0x0200 and data3 & 0x8000 and nsts >= 2 else nsts
                    if data2 & 0x0002:
                        fields["gi"] = ("0.8 us", "1.6 us", "3.2 us", "")[(data5 >> 4) & 3]
                    if data1 & 0x0080:
                        fields["fec"] = "LDPC" if data3 & 0x2000 else "BCC"
                    if data1 & 0x0004:
                        fields["bss_color"] = data3 & 0x3F
                    fields["he"] = ("SU", "EXT", "MU", "TRIG")[data1 & 3]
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


def _feature(into: dict, name: str) -> None:
    if name and name not in into["features"]:
        into["features"].append(name)


def _cipher(suite: bytes, oui_prefix: bytes):
    if len(suite) < 4 or suite[:3] != oui_prefix:
        return ""
    return _CIPHERS.get(suite[3], "")


def _rsn(data: bytes, into: dict, oui_prefix: bytes) -> None:
    """RSN element body (also the WPA1 vendor element after its header).

    A PMKID list is retained, up to the bytes actually present.
    """
    if len(data) < 6:
        return
    group = _cipher(data[2:6], oui_prefix)
    if group:
        into["group"] = group
        if group not in into["ciphers"]:
            into["ciphers"].append(group)
    pairwise, offset = _suites(data, 6)
    akms, offset = _suites(data, offset)
    for suite in akms:
        if suite[:3] == oui_prefix:
            name = _AKM.get(suite[3])
            if name and name not in into["akm"]:
                into["akm"].append(name)
    for suite in pairwise:
        name = _cipher(suite, oui_prefix)
        if name and name not in into["ciphers"]:
            into["ciphers"].append(name)
    if oui_prefix != b"\x00\x0f\xac" or offset + 2 > len(data):
        return
    capabilities = struct.unpack_from("<H", data, offset)[0]
    into["mfp"] = "required" if capabilities & 0x40 else "capable" if capabilities & 0x80 else ""
    into["preauth"] = bool(capabilities & 0x0001)
    into["ptksa_replay"] = (1, 2, 4, 16)[(capabilities >> 2) & 3]
    into["gtksa_replay"] = (1, 2, 4, 16)[(capabilities >> 4) & 3]
    into["ext_key_id"] = bool(capabilities & 0x2000)
    into["ocv"] = bool(capabilities & 0x4000)
    offset += 2
    if offset + 2 <= len(data):
        count = struct.unpack_from("<H", data, offset)[0]
        offset += 2
        available = max(0, (len(data) - offset) // 16)
        for index in range(min(count, available, 16)):
            pmkid = data[offset + 16 * index:offset + 16 * index + 16]
            if pmkid not in into["pmkids"]:
                into["pmkids"].append(pmkid)
        offset += 16 * count
    if capabilities & 0x0080 and offset + 4 <= len(data):
        name = _MGMT_CIPHERS.get(data[offset + 3]) if data[offset:offset + 3] == oui_prefix else ""
        if name:
            into["mgmt_cipher"] = name


def _wps_names(data: bytes, into: dict) -> None:
    """Manufacturer, model and device name. Other WPS attributes are ignored."""
    offset = found = 0
    while offset + 4 <= len(data) and found < 4:
        kind, length = struct.unpack_from(">HH", data, offset)
        offset += 4
        if length > 64 or offset + length > len(data):
            return
        value = clean_text(data[offset:offset + length].decode("utf-8", "replace"), 32)
        offset += length
        key = {0x1021: "wps_vendor", 0x1023: "wps_model", 0x1024: "wps_model", 0x1011: "wps_device"}.get(kind)
        if key and value and not into.get(key):
            into[key] = value
            found += 1


def operating_class_mhz(operating_class: int, channel: int) -> int:
    """Centre of a channel in a global operating class, or 0 when unknown.

    Only the 2.4, 5 and 6 GHz classes are named: 81-84, 115-130 and 131-137.
    """
    if 81 <= operating_class <= 84:
        return 2484 if channel == 14 else 2407 + 5 * channel if 1 <= channel <= 13 else 0
    if 115 <= operating_class <= 130:
        return 5000 + 5 * channel if 1 <= channel <= 196 else 0
    if 131 <= operating_class <= 137:
        if operating_class == 136:
            return 5935 if channel == 2 else 0
        return 5950 + 5 * channel if 1 <= channel <= 233 else 0
    return 0


def _reduced_neighbors(value: bytes, into: list) -> None:
    """Reduced Neighbor Report: other access points this one points scanners at.

    This is how a 6 GHz network is found without listening on 6 GHz: its
    2.4 or 5 GHz sibling names the channel and address. Each neighbour is
    kept as the element states it. A name is only the 32-bit short SSID,
    or a flag saying it is the reporting network's own name.
    """
    offset = 0
    while offset + 4 <= len(value) and len(into) < MAX_NEIGHBORS:
        header, length = value[offset], value[offset + 1]
        mhz = operating_class_mhz(value[offset + 2], value[offset + 3])
        channel = value[offset + 3]
        offset += 4
        count = (header >> 4) + 1
        if not length or offset + count * length > len(value):
            return
        fields = [value[offset + index * length:offset + (index + 1) * length] for index in range(count)]
        offset += count * length
        if header & 3 or not mhz:
            continue                    # a field type or channel this table does not name
        for field in fields:
            entry = {"mhz": mhz, "channel": channel, "bssid": "", "short_ssid": None, "same_ssid": False,
                     "colocated": False, "psd": None}
            if length >= 7:
                entry["bssid"] = mac(field[1:7])
            if length in (5, 6):
                entry["short_ssid"] = struct.unpack_from("<I", field, 1)[0]
            elif length >= 11:
                entry["short_ssid"] = struct.unpack_from("<I", field, 7)[0]
            parameters = {2: 1, 6: 5, 8: 7, 9: 7}.get(length, 11 if length >= 12 else None)
            if parameters is not None:
                entry["same_ssid"] = bool(field[parameters] & 0x02)
                entry["colocated"] = bool(field[parameters] & 0x40)
            limit = 8 if length == 9 else 12 if length >= 13 else None
            if limit is not None:
                psd = struct.unpack_from("<b", field, limit)[0]
                if -127 <= psd <= 126:      # the ends mean "may not transmit" and "no limit"
                    entry["psd"] = psd / 2.0
            if entry not in into and len(into) < MAX_NEIGHBORS:
                into.append(entry)


def derived_bssid(transmitter: bytes, indicator: int, index: int) -> bytes:
    """Address of a nontransmitted BSSID: the low ``indicator`` bits count up from the transmitter's."""
    value = int.from_bytes(transmitter, "big")
    mask = (1 << indicator) - 1
    return ((value & ~mask) | ((value & mask) + index & mask)).to_bytes(6, "big")


def _nontransmitted(value: bytes, into: list, near_mhz: int) -> None:
    """Multiple BSSID element: the networks this beacon also speaks for.

    Those networks send no beacon of their own, so a listener that reads
    only the frame's address misses them. Each profile gives its index
    (which fixes its address), its name and whatever security it states
    for itself. A profile split across elements is read up to the split.
    """
    if not value or not 1 <= value[0] <= 8:
        return
    indicator, offset = value[0], 1
    while offset + 2 <= len(value) and len(into) < MAX_PROFILES:
        kind, length = value[offset], value[offset + 1]
        body = value[offset + 2:offset + 2 + length]
        if len(body) < length:
            return
        offset += 2 + length
        if kind != 0 or len(body) < 4 or body[0] != 83 or body[1] < 2:
            continue                    # not the start of a nontransmitted profile
        capability = struct.unpack_from("<H", body, 2)[0]
        index, at = None, 0
        while at + 2 <= len(body):
            inner, size = body[at], body[at + 1]
            if inner == 85 and size >= 1 and at + 3 <= len(body):
                index = body[at + 2]
            at += 2 + size
        if index is None or not 1 <= index < 1 << indicator:
            continue
        stated = parse_elements(body, privacy=bool(capability & 0x10), near_mhz=near_mhz, nested=True)
        if stated["ssid"] is None:
            continue
        into.append({"index": index, "indicator": indicator, "ssid": stated["ssid"], "hidden": stated["hidden"],
                     "privacy": bool(capability & 0x10), "own_security": stated["rsn"] or stated["wpa1"],
                     "security": stated["security"], "akm": stated["akm"], "ciphers": stated["ciphers"],
                     "mfp": stated["mfp"]})


def _streams(mask: int) -> int:
    """Spatial streams in a VHT/HE MCS map (two bits each, 3 = unsupported)."""
    return sum(1 for index in range(8) if (mask >> (2 * index)) & 3 != 3)


def parse_elements(data: bytes, *, privacy: bool = False, near_mhz: int = 0, nested: bool = False) -> dict:
    """Management-frame information elements as network details.

    ``security`` is derived only from what the frame advertises. Truncated
    input yields the elements that were complete. ``nested`` is set for the
    elements inside a nontransmitted BSSID profile, which cannot hold
    another set.
    """
    out = {"ssid": None, "hidden": False, "channel": 0, "country": "", "stations": None,
           "utilisation": None, "akm": [], "ciphers": [], "mfp": "", "wps": False, "wpa1": False,
           "rsn": False, "standards": [], "width": 0, "streams": 0, "remote_id": {}, "dji": False,
           "roaming": [], "dtim": None, "rates": [], "basic_rates": [], "features": [], "group": "",
           "bss_color": None, "tx_power": None, "power_constraint": None, "wmm": False, "uapsd": False,
           "wps_device": "", "wps_vendor": "", "wps_model": "", "erp": "", "max_idle_tu": None,
           "preauth": False, "ext_key_id": False, "ocv": False, "mgmt_cipher": "",
           "ptksa_replay": None, "gtksa_replay": None, "power_min": None, "power_max": None,
           "channel_list": "", "multi_bssid": False, "rnr": False, "csa": "", "pmkids": [],
           "neighbors": [], "mbssid": []}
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
            for byte in value:
                rate = byte & 0x7F
                if rate in (0x7F, 0x7E, 0x7B):
                    continue
                out["rates"].append(rate * 0.5)
                if byte & 0x80:
                    out["basic_rates"].append(rate * 0.5)
        elif kind == 3 and value:
            out["channel"] = value[0]
        elif kind == 5 and len(value) >= 2:
            out["dtim"] = value[1]
        elif kind == 7 and len(value) >= 2:
            out["country"] = clean_text(value[:2].decode("ascii", "replace"), 2)
        elif kind == 11 and len(value) >= 3:
            out["stations"] = struct.unpack_from("<H", value)[0]
            out["utilisation"] = round(value[2] * 100 / 255)
        elif kind == 32 and value:
            out["power_constraint"] = value[0]
        elif kind == 33 and len(value) >= 2:
            out["power_min"] = struct.unpack_from("<b", value)[0]
            out["power_max"] = struct.unpack_from("<b", value, 1)[0]
        elif kind == 35 and len(value) >= 1:
            out["tx_power"] = struct.unpack_from("<b", value)[0]
        elif kind == 36 and len(value) >= 2:
            ranges = []
            for index in range(0, len(value) - 1, 2):
                first, count = value[index], value[index + 1]
                if count:
                    ranges.append("%d-%d" % (first, first + count - 1) if count > 1 else "%d" % first)
                if len(ranges) >= 6:
                    break
            out["channel_list"] = ", ".join(ranges)
        elif kind == 37 and len(value) >= 3:
            out["csa"] = "channel %d in %d beacons" % (value[1], value[2])
        elif kind == 42 and value:
            bits = []
            if value[0] & 1:
                bits.append("non-ERP present")
            if value[0] & 2:
                bits.append("protection")
            if value[0] & 4:
                bits.append("barker preamble")
            out["erp"] = ", ".join(bits)
        elif kind == 45 and len(value) >= 7:
            out["standards"].append("n")
            out["streams"] = max(out["streams"], sum(1 for byte in value[3:7] if byte))
            info = struct.unpack_from("<H", value)[0]
            if info & 0x0001:
                _feature(out, "LDPC")
            if info & 0x0020:
                _feature(out, "SGI20")
            if info & 0x0040:
                _feature(out, "SGI40")
            if info & 0x0080 or info & 0x0300:
                _feature(out, "STBC")
            if info & 0x0010:
                _feature(out, "greenfield")
            if info & 0x4000:
                _feature(out, "40 intolerant")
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
        elif kind == 71:
            out["multi_bssid"] = True
            if not nested:
                _nontransmitted(value, out["mbssid"], near_mhz)
        elif kind == 90 and len(value) >= 2:
            out["max_idle_tu"] = struct.unpack_from("<H", value)[0]
        elif kind == 127 and value:
            if len(value) >= 3 and value[2] & 0x08:
                out["roaming"].append("v")
            if len(value) >= 4 and value[3] & 0x80:
                _feature(out, "interworking")
            if len(value) >= 8 and value[7] & 0x40:
                _feature(out, "op mode notify")
        elif kind == 191 and len(value) >= 8:
            out["standards"].append("ac")
            out["streams"] = max(out["streams"], _streams(struct.unpack_from("<H", value, 4)[0]))
            vht = struct.unpack_from("<I", value)[0]
            if vht & 0x10:
                _feature(out, "LDPC")
            if vht & 0x20:
                _feature(out, "SGI80")
            if vht & 0x40:
                _feature(out, "SGI160")
            if vht & 0x80:
                _feature(out, "STBC")
            if vht & 0x800:
                _feature(out, "SU beamformer")
            if vht & 0x1000:
                _feature(out, "SU beamformee")
            if vht & 0x80000:
                _feature(out, "MU beamformer")
            if vht & 0x100000:
                _feature(out, "MU beamformee")
        elif kind == 201:
            out["rnr"] = True
            _reduced_neighbors(value, out["neighbors"])
        elif kind == 244 and value:
            if value[0] & 0x20:
                _feature(out, "SAE-H2E")
            if value[0] & 0x40:
                _feature(out, "SAE-PK")
        elif kind == 192 and len(value) >= 3:
            operation = True
            vht_code, vht_seg = value[0], (value[1], value[2])
        elif kind == 255 and value:
            ext, body = value[0], value[1:]
            if ext == 35 and len(body) >= 21:
                out["standards"].append("ax")
                out["streams"] = max(out["streams"], _streams(struct.unpack_from("<H", body, 17)[0]))
                if body[0] & 0x02:
                    _feature(out, "TWT requester")
                if body[0] & 0x04:
                    _feature(out, "TWT responder")
            elif ext == 36 and len(body) >= 6:
                if not body[0] & 0x80:
                    out["bss_color"] = body[0] & 0x3F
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
            elif prefix == b"\x00\x50\xf2" and vendor_type == 2:
                out["wmm"] = True
                if len(value) >= 7 and value[4] == 1 and value[6] & 0x80:
                    out["uapsd"] = True
            elif prefix == b"\x00\x50\xf2" and vendor_type == 4:
                out["wps"] = True
                _wps_names(body, out)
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
    if out["wmm"]:
        _feature(out, "WMM")
    if out["uapsd"]:
        _feature(out, "U-APSD")
    if out["preauth"]:
        _feature(out, "preauth")
    if out["ext_key_id"]:
        _feature(out, "extended key id")
    if out["ocv"]:
        _feature(out, "OCV")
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
    """Header fields of one 802.11 frame, or None when it is too short.

    A data frame's ``body`` starts after the QoS and HT-control fields. The
    caller decides whether that body is an EAPOL header or is left unread.
    """
    if len(frame) < 10:
        return None
    control = struct.unpack_from("<H", frame)[0]
    if control & 3:
        return None             # not protocol version 0
    kind, subtype = (control >> 2) & 3, (control >> 4) & 15
    out = {"type": kind, "subtype": subtype, "to_ds": bool(control & 0x100), "from_ds": bool(control & 0x200),
           "protected": bool(control & 0x4000), "retry": bool(control & 0x0800), "pm": bool(control & 0x1000),
           "more_data": bool(control & 0x2000), "addr1": frame[4:10], "addr2": None, "addr3": None,
           "body": b"", "tid": None, "ack": "", "length": len(frame)}
    if kind == 1:
        # CTS and ACK carry a receiver only; the others here name both ends.
        if subtype in (8, 9, 10, 11, 14, 15, 4, 5) and len(frame) >= 16:
            out["addr2"] = frame[10:16]
        return out
    if len(frame) < 24:
        return None
    out["addr2"], out["addr3"] = frame[10:16], frame[16:22]
    offset = 24 + (4 if kind == 2 and out["to_ds"] and out["from_ds"] else 0)
    if kind == 2 and subtype & 8:
        if offset + 2 <= len(frame):
            qos = struct.unpack_from("<H", frame, offset)[0]
            out["tid"] = qos & 0xF
            out["ack"] = _ACK[(qos >> 5) & 3]
        offset += 2 + (4 if control & 0x8000 else 0)
    elif kind == 0 and control & 0x8000:
        offset += 4
    out["body"] = frame[offset:]
    return out


def capability_text(capability: int) -> str:
    """Capability bits that the security label does not already say."""
    flags = []
    if capability & 0x0020:
        flags.append("short preamble")
    if capability & 0x0100:
        flags.append("spectrum mgmt")
    if capability & 0x0200:
        flags.append("QoS")
    if capability & 0x0400:
        flags.append("short slot")
    if capability & 0x0800:
        flags.append("APSD")
    if capability & 0x1000:
        flags.append("radio measurement")
    if capability & 0x8000:
        flags.append("block ack")
    return ", ".join(flags)


def _reason_text(body: bytes) -> str:
    if len(body) < 2:
        return ""
    code = struct.unpack_from("<H", body)[0]
    name = _REASONS.get(code)
    return "%d (%s)" % (code, name) if name else str(code)


def _absorb_client(station: dict, parsed: dict, *, privacy: bool, listen=None, current_ap=None) -> None:
    """Keep what a station advertised. An empty later frame does not erase it."""
    client = station.setdefault("client", {})
    for key in ("standards", "streams", "width", "rates", "basic_rates", "features",
                "wps_device", "wps_vendor", "wps_model", "power_min", "power_max", "channel_list"):
        value = parsed.get(key)
        if value not in (None, "", [], {}, 0, False):
            client[key] = list(value) if isinstance(value, list) else value
    if parsed.get("rsn") or parsed.get("wpa1") or privacy:
        client["security"] = parsed.get("security") or ""
        for key in ("akm", "ciphers"):
            if parsed.get(key):
                client[key] = list(parsed[key])
        if parsed.get("mfp"):
            client["mfp"] = parsed["mfp"]
        if parsed.get("group"):
            client["group"] = parsed["group"]
    if listen:
        station["listen_tu"] = listen
    if current_ap is not None and not is_group(current_ap):
        station["reassoc_from"] = mac(current_ap)


def _key_message(info: int) -> str:
    pairwise, ack, mic, secure = (bool(info & 0x0008), bool(info & 0x0080),
                                  bool(info & 0x0100), bool(info & 0x0200))
    if not pairwise:
        if ack and mic:
            return "GTK 1/2"
        if mic and not ack:
            return "GTK 2/2"
        return "group"
    if ack and not mic:
        return "M1"
    if mic and not ack and not secure:
        return "M2"
    if ack and mic:
        return "M3"
    if mic and not ack and secure:
        return "M4"
    return "key"


def _pmkids_in(key_data: bytes):
    """PMKID KDEs (OUI 00:0f:ac, type 4) in unencrypted key data."""
    found = []
    offset = 0
    while offset + 6 <= len(key_data) and len(found) < 8 and key_data[offset] == 0xDD:
        length = key_data[offset + 1]
        if length < 4 or offset + 2 + length > len(key_data):
            break
        body = key_data[offset + 2:offset + 2 + length]
        offset += 2 + length
        if body[:4] == b"\x00\x0f\xac\x04" and len(body) >= 20:
            pmkid = body[4:20]
            if pmkid not in found:
                found.append(pmkid)
    return tuple(found)


def parse_eapol(body: bytes):
    """EAPOL header fields, or None when the frame is not EAPOL.

    An EAPOL-Key frame keeps its nonce, MIC, key data and any PMKID in the
    clear. Encrypted key data is kept verbatim and is not searched for a
    PMKID. An EAP identity string is kept; every other EAP payload is not.
    """
    if len(body) < 8 or body[:6] != b"\xaa\xaa\x03\x00\x00\x00" or body[6:8] != b"\x88\x8e":
        return None
    packet = body[8:]
    if len(packet) < 4:
        return None
    version, kind = packet[0], packet[1]
    declared = struct.unpack_from(">H", packet, 2)[0]
    data = packet[4:4 + declared] if declared and len(packet) >= 4 + declared else packet[4:]
    if kind == 1:
        return {"kind": "start", "version": version}
    if kind == 2:
        return {"kind": "logoff", "version": version}
    if kind == 0:
        return _eap(data, version)
    if kind != 3:
        return None
    if len(data) < 13:
        return None
    descriptor = data[0]
    info = struct.unpack_from(">H", data, 1)[0]
    flags = []
    if info & 0x0008:
        flags.append("pairwise")
    else:
        flags.append("group")
    for bit, name in ((0x0040, "install"), (0x0080, "ack"), (0x0100, "mic"), (0x0200, "secure"),
                      (0x0400, "error"), (0x0800, "request"), (0x1000, "encrypted")):
        if info & bit:
            flags.append(name)
    nonce = data[13:45] if len(data) >= 45 else b""
    mic = data[77:93] if len(data) >= 93 and info & 0x0100 else b""
    key_data = b""
    if len(data) >= 95:
        declared = struct.unpack_from(">H", data, 93)[0]
        key_data = data[95:95 + declared]
    return {"kind": "key", "name": _key_message(info), "version": version,
            "descriptor": "%s v%d" % (_DESC.get(descriptor, "type %d" % descriptor), info & 7),
            "key_len": struct.unpack_from(">H", data, 3)[0],
            "replay": int.from_bytes(data[5:13], "big"), "flags": tuple(flags),
            "nonce": nonce, "mic": mic, "key_data": key_data,
            "pmkids": () if info & 0x1000 else _pmkids_in(key_data)}


def _eap(data: bytes, version: int) -> dict:
    if len(data) < 4:
        return {"kind": "eap", "version": version, "code": "truncated", "method": "", "identity": ""}
    code = {1: "request", 2: "response", 3: "success", 4: "failure"}.get(data[0], "code %d" % data[0])
    method = identity = ""
    if data[0] in (1, 2) and len(data) >= 5:
        method = _EAP_TYPES.get(data[4], "type %d" % data[4])
        if data[4] == 1 and len(data) > 5:
            identity = clean_text(data[5:].decode("utf-8", "replace"), 32)
    return {"kind": "eap", "version": version, "code": code, "method": method, "identity": identity}


def _exchange_material(messages):
    """ANonce from the AP's M1/M3, SNonce from the station's M2, and PMKIDs."""
    anonce = snonce = b""
    pmkids = []
    for item in messages:
        nonce = item.get("nonce") or b""
        if nonce and any(nonce):
            if item.get("from_ap") and item.get("name") in ("M1", "M3"):
                anonce = nonce
            elif not item.get("from_ap") and item.get("name") == "M2":
                snonce = nonce
        for pmkid in item.get("pmkids") or ():
            if pmkid not in pmkids:
                pmkids.append(pmkid)
    return anonce, snonce, tuple(pmkids)


def _handshake_state(messages):
    """('4-way', 'M1/M2 at N, M3/M4 at N+1') when one replay sequence has them."""
    keyed = [item for item in messages if item.get("replay") is not None
             and item["name"] in ("M1", "M2", "M3", "M4", "GTK 1/2", "GTK 2/2", "group")]
    by = {}
    order = []
    for item in keyed:
        if item["replay"] not in by:
            order.append(item["replay"])
            by[item["replay"]] = set()
        by[item["replay"]].add(item["name"])
    state = described = ""
    for replay in order:
        got, nxt = by[replay], by.get(replay + 1, set())
        if {"M1", "M2"} <= got and {"M3", "M4"} <= nxt:
            return "4-way", "M1/M2 at %d, M3/M4 at %d" % (replay, replay + 1)
        if {"M1", "M2"} <= got and "M3" in nxt and state != "4-way":
            state, described = "M1-M3", "M1/M2 at %d, M3 at %d" % (replay, replay + 1)
        if {"GTK 1/2", "GTK 2/2"} <= got and not state:
            state, described = "group", "GTK 1/2 and GTK 2/2 at %d" % replay
    if state:
        return state, described
    have = set()
    for got in by.values():
        have |= got
    names = tuple(dict.fromkeys(item["name"] for item in messages))
    if {"M1", "M2", "M3", "M4"} <= have:
        return "mixed", "M1-M4 heard, not on one replay sequence"
    if names:
        return "partial", " ".join(names)
    return "", ""


def _eapol_ends(header: dict):
    """(bssid, station, from_ap) for an infrastructure or IBSS data frame."""
    if header["to_ds"] and not header["from_ds"]:
        return header["addr1"], header["addr2"], False
    if header["from_ds"] and not header["to_ds"]:
        return header["addr2"], header["addr1"], True
    if not header["to_ds"] and not header["from_ds"] and header["addr3"] is not None:
        return header["addr3"], header["addr2"], False
    return None


def _frame_name(header: dict) -> str:
    kind, subtype = header["type"], header["subtype"]
    if kind == 0:
        return _SUBTYPES.get((0, subtype), "mgmt")
    if kind == 1:
        return {8: "block-ack-req", 9: "block-ack", 10: "ps-poll", 11: "rts", 12: "cts",
                13: "ack", 14: "cf-end", 15: "cf-end-ack"}.get(subtype, "control")
    if kind == 2:
        if subtype in (4, 12):
            return "null"
        return "qos" if subtype & 8 else "data"
    return "frame"


class Observatory:
    """Networks and stations accumulated from frames; one thread feeds it."""

    def __init__(self):
        self.aps = {}
        self.stations = {}
        self.exchanges = {}
        self.frames = 0
        self.dropped = 0
        self.bad_fcs = 0
        self.kinds = {"beacon": 0, "probe": 0, "data": 0, "control": 0, "other": 0, "eapol": 0}
        # Frames decoded so far, by the 20 MHz channel they belong to.
        self.heard = {}
        # The channels each tuning listens on, by the frequency its frames'
        # headers name. The hop fills it in; a tuning it has not described
        # is taken to be a whole block. Replaced, never changed in place:
        # the hop writes it from another thread.
        self.coverage = {}

    # ---------------------------------------------------------------- feed
    def packet(self, packet: bytes, now: float) -> None:
        radio, length = parse_radiotap(packet)
        if radio is None:
            self.dropped += 1
            return
        frame = packet[length:]
        if radio["flags"] & 0x40:           # bad checksum: never trusted, but counted
            self.bad_fcs += 1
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
        mhz = self._frame_mhz(radio, header)
        if mhz and (mhz in self.heard or len(self.heard) < MAX_HEARD_CHANNELS):
            self.heard[mhz] = self.heard.get(mhz, 0) + 1

    def _frame_mhz(self, radio: dict, header: dict) -> int:
        """The channel a frame is counted on: its network's, else the tuned one.

        A wide 5 or 6 GHz tuning hears every control channel of its block,
        and the radiotap header names only the one that was tuned. A frame
        sent by or to a listed network, or by or to a station of one, is
        counted on that network's channel when the tuning listened there:
        one of the channels the hop named for it, or, for a tuning the hop
        has not described, a channel in a block around the tuned frequency.
        A station of a network elsewhere (probing, say) is this channel's
        traffic: counted on its network's channel it would wait there for
        listening time that channel never got for it. Any other frame is
        counted where the receiver was tuned, and so is every 2.4 GHz
        frame: those channels overlap, and a neighbour's beacon is traffic
        the tuned channel carries.
        """
        tuned = radio["mhz"]
        if tuned and tuned < 5000:
            return tuned
        covered = self.coverage.get(tuned)
        for address in (header["addr2"], header["addr1"], header["addr3"]):
            if not address or is_group(address):
                continue
            key = mac(address)
            entry = self.aps.get(key)
            if entry is None:
                station = self.stations.get(key)
                entry = self.aps.get(station["bssid"]) if station is not None and station["bssid"] else None
            if entry is None or not entry["mhz"]:
                continue
            offset = entry["mhz"] - tuned
            if not tuned or (entry["mhz"] in covered if covered is not None
                             else abs(offset) <= BLOCK_SPAN_MHZ and offset % 20 == 0):
                return entry["mhz"]
        return tuned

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
                                     "antennas": (), "phy": "", "rate": None, "mcs": None, "nss": None,
                                     "gi": "", "fec": "", "he": "", "radio_width": 0, "rx_color": None}
        return entry

    def _carried(self, transmitter: bytes, carrier: dict, profile: dict, radio: dict, now: float) -> None:
        """A network that has no beacon of its own: another network's beacon speaks for it.

        It shares the transmitter's radio, so the level, channel and width
        are the carrier's. It inherits what the carrier advertises except
        its name and, when it states one, its own security.
        """
        address = derived_bssid(transmitter, profile["indicator"], profile["index"])
        if address == transmitter:
            return
        entry = self._ap(address, radio, now)
        entry["last"] = now
        entry["frames"] += 1
        self._level(entry, radio)
        entry["mhz"], entry["width"] = carrier["mhz"], carrier["width"]
        entry["ssid"] = profile["ssid"] or ""
        inherited = carrier["details"]
        details = {**inherited, "ssid": profile["ssid"], "hidden": profile["hidden"], "mbssid": [],
                   "carried_by": carrier["bssid"], "multi_bssid": True, "pmkids": []}
        if profile["own_security"]:
            details.update(security=profile["security"], akm=profile["akm"], ciphers=profile["ciphers"],
                           mfp=profile["mfp"])
        elif not profile["privacy"]:
            details.update(security="Open", akm=[], ciphers=[], mfp="", wps=False)
        entry["details"] = details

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
                                          "antennas": (), "phy": "", "rate": None, "width": 0, "client": {},
                                          "retries": 0, "pm": False, "pm_frames": 0, "protected": 0,
                                          "nulls": 0, "qos": 0, "tid": None, "ack": "", "octets": 0,
                                          "last_kind": "", "listen_tu": None, "reassoc_from": "",
                                          "auth": "", "assoc": "", "aid": None, "left": "",
                                          "mcs": None, "nss": None, "gi": "", "fec": "", "he": "",
                                          "radio_width": 0, "rx_color": None, "remote_id": {}}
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
            entry["radio_width"] = radio["width"]
            entry["width"] = radio["width"]
        if radio.get("mcs") is not None:
            entry["mcs"] = radio["mcs"]
        if radio.get("nss"):
            entry["nss"] = radio["nss"]
        if radio.get("gi"):
            entry["gi"] = radio["gi"]
        if radio.get("fec"):
            entry["fec"] = radio["fec"]
        if radio.get("he"):
            entry["he"] = radio["he"]
        if radio.get("bss_color") is not None:
            entry["rx_color"] = radio["bss_color"]

    def _mark(self, entry: dict, header: dict) -> None:
        entry["octets"] = entry.get("octets", 0) + header.get("length", 0)
        entry["last_kind"] = _frame_name(header)
        if header.get("retry"):
            entry["retries"] = entry.get("retries", 0) + 1
        if header.get("pm"):
            entry["pm"] = True
            entry["pm_frames"] = entry.get("pm_frames", 0) + 1
        if header.get("protected"):
            entry["protected"] = entry.get("protected", 0) + 1
        if header.get("tid") is not None:
            entry["qos"] = entry.get("qos", 0) + 1
            entry["tid"] = header["tid"]
            entry["ack"] = header.get("ack") or ""
        if header["type"] == 2 and header["subtype"] in (4, 12):
            entry["nulls"] = entry.get("nulls", 0) + 1

    def _heard(self, address: bytes, radio: dict, now: float, bssid: Optional[bytes] = None, header=None):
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
        if header is not None:
            self._mark(entry, header)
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

    def _mark_left(self, address: bytes, name: str, body: bytes) -> None:
        entry = self.stations.get(mac(address))
        reason = _reason_text(body)
        if entry is not None and reason:
            entry["left"] = "%s %s" % (name, reason)
            entry["assoc"] = ""

    def _exchange(self, bssid: bytes, station: bytes, now: float):
        key = (mac(bssid), mac(station))
        entry = self.exchanges.get(key)
        if entry is None:
            if len(self.exchanges) >= MAX_HANDSHAKES:
                oldest = min(self.exchanges, key=lambda name: self.exchanges[name]["last"])
                del self.exchanges[oldest]
            entry = self.exchanges[key] = {
                "bssid": key[0], "station": key[1], "first": now, "last": now, "count": 0,
                "mhz": 0, "signal": None, "heard_station": False, "from_ap": False,
                "messages": [], "eap": [], "antennas": (), "phy": "", "rate": None, "width": 0}
        return entry

    def _note_eapol(self, radio: dict, header: dict, parsed: dict, now: float) -> None:
        ends = _eapol_ends(header)
        if ends is None:
            return
        bssid, station, from_ap = ends
        if bssid is None or station is None or is_group(bssid) or is_group(station):
            return
        self.kinds["eapol"] += 1
        entry = self._exchange(bssid, station, now)
        entry["last"] = now
        entry["count"] += 1
        entry["mhz"] = radio["mhz"] or entry["mhz"]
        entry["from_ap"] = from_ap
        if not from_ap:
            entry["heard_station"] = True
            self._level(entry, radio)
        if parsed["kind"] == "key":
            entry["messages"].append({
                "name": parsed["name"], "replay": parsed["replay"], "descriptor": parsed["descriptor"],
                "key_len": parsed["key_len"], "flags": parsed["flags"], "nonce": parsed["nonce"],
                "mic": parsed["mic"], "key_data": parsed["key_data"], "pmkids": parsed["pmkids"],
                "when": now, "from_ap": from_ap})
        elif parsed["kind"] == "eap":
            text = parsed["code"]
            if parsed.get("method"):
                text += " " + parsed["method"]
            if parsed.get("identity"):
                text += " " + parsed["identity"]
            entry["eap"].append(text)
            del entry["eap"][:-6]
            return
        else:
            entry["messages"].append({
                "name": parsed["kind"], "replay": None, "descriptor": "", "key_len": 0,
                "flags": (), "nonce": b"", "mic": b"", "key_data": b"", "pmkids": (),
                "when": now, "from_ap": from_ap})
        del entry["messages"][:-MAX_MESSAGES]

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
                details["caps"] = capability_text(capability)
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
                for profile in details["mbssid"]:
                    self._carried(addr3, entry, profile, radio, now)
                if name == "probe-resp":
                    self._addressed(addr1, addr3, radio, now, member=False)
            elif name == "probe-req":
                self.kinds["probe"] += 1
                station = self._heard(addr2, radio, now, header=header)
                if station is not None:
                    parsed = parse_elements(header["body"], near_mhz=radio["mhz"])
                    if parsed["ssid"] and parsed["ssid"] not in station["probes"] and len(station["probes"]) < MAX_PROBES:
                        station["probes"].append(parsed["ssid"])
                    _absorb_client(station, parsed, privacy=False)
            elif name in ("assoc-req", "reassoc-req"):
                self.kinds["other"] += 1
                station = self._heard(addr2, radio, now, addr1, header)
                fixed = 10 if name == "reassoc-req" else 4
                if station is not None and len(header["body"]) >= fixed:
                    capability, listen = struct.unpack_from("<HH", header["body"])
                    current = header["body"][4:10] if name == "reassoc-req" else None
                    parsed = parse_elements(header["body"][fixed:], privacy=bool(capability & 0x10),
                                            near_mhz=radio["mhz"])
                    _absorb_client(station, parsed, privacy=bool(capability & 0x10),
                                   listen=listen, current_ap=current)
                    station["left"] = ""
            elif name == "auth" and len(header["body"]) >= 6:
                self.kinds["other"] += 1
                algorithm, sequence, status = struct.unpack_from("<HHH", header["body"])
                text = "%s seq %d" % (_AUTH.get(algorithm, "alg %d" % algorithm), sequence)
                if status:
                    text += " status %d" % status
                if addr2 == addr3:
                    self._addressed(addr1, addr3, radio, now)
                    target = addr1
                else:
                    self._heard(addr2, radio, now, addr3 if addr1 == addr3 else None, header)
                    target = addr2
                noted = self.stations.get(mac(target))
                if noted is not None:
                    noted["auth"] = text
            elif name in ("assoc-resp", "reassoc-resp") and len(header["body"]) >= 6:
                self.kinds["other"] += 1
                _, status, aid = struct.unpack_from("<HHH", header["body"])
                if addr2 == addr3:
                    self._addressed(addr1, addr3, radio, now)
                    target = addr1
                else:
                    self._heard(addr2, radio, now, addr3 if addr1 == addr3 else None, header)
                    target = addr2
                noted = self.stations.get(mac(target))
                if noted is not None:
                    noted["assoc"] = "associated" if status == 0 else "status %d" % status
                    if status == 0:
                        noted["aid"] = aid & 0x3FFF
                        noted["left"] = ""
            elif name == "action" and (drone := remoteid.from_wifi_nan(header["body"])):
                # A Remote ID broadcast in a NAN discovery frame. Its receiver
                # is a group address and its BSSID a NAN cluster, so no network
                # is involved: the sender is listed with what it claims.
                self.kinds["other"] += 1
                station = self._heard(addr2, radio, now, header=header)
                if station is not None:
                    station["remote_id"] = {**station["remote_id"], **drone}
            elif name:
                self.kinds["other"] += 1
                # Deauth and the rest run in both directions; the BSSID field
                # says which end is the network.
                leaving = name in ("deauth", "disassoc")
                if addr2 == addr3:
                    self._addressed(addr1, addr3, radio, now, member=not leaving)
                    if leaving:
                        self._left(addr1, addr3)
                        self._mark_left(addr1, name, header["body"])
                elif addr1 == addr3:
                    self._heard(addr2, radio, now, None if leaving else addr3, header)
                    if leaving:
                        self._left(addr2, addr3)
                        self._mark_left(addr2, name, header["body"])
            return
        if kind == 2:
            self.kinds["data"] += 1
            if header["to_ds"] and not header["from_ds"]:
                self._heard(addr2, radio, now, addr1, header)
            elif header["from_ds"] and not header["to_ds"]:
                self._addressed(addr1, addr2, radio, now)
                known = self.aps.get(mac(addr2))
                if known is not None:
                    known["last"] = now
                    known["frames"] += 1
            elif not header["to_ds"] and not header["from_ds"]:
                self._heard(addr2, radio, now, addr3 if not is_group(addr3) and addr3 != addr2 else None, header)
            if not header["protected"]:
                parsed = parse_eapol(header["body"])
                if parsed is not None:
                    self._note_eapol(radio, header, parsed, now)
            return
        if kind == 1:
            self.kinds["control"] += 1
            if addr2 is None:
                return
            sender, receiver = mac(addr2), mac(addr1)
            if subtype == 10:                   # PS-Poll: station to its access point
                self._heard(addr2, radio, now, addr1, header)
            elif sender in self.aps:
                self._addressed(addr1, addr2, radio, now)
            elif receiver in self.aps:
                self._heard(addr2, radio, now, addr1, header)
            elif sender in self.stations:
                self._heard(addr2, radio, now, header=header)

    # -------------------------------------------------------------- output
    def expire(self, now: float) -> None:
        for key in [key for key, entry in self.aps.items() if now - entry["last"] > AP_EXPIRE_S]:
            del self.aps[key]
        for key in [key for key, entry in self.stations.items() if now - entry["last"] > STATION_EXPIRE_S]:
            del self.stations[key]
        for key in [key for key, entry in self.exchanges.items() if now - entry["last"] > STATION_EXPIRE_S]:
            del self.exchanges[key]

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
                                 "rate": entry.get("rate"), "mcs": entry.get("mcs"), "nss": entry.get("nss"),
                                 "gi": entry.get("gi") or "", "fec": entry.get("fec") or "",
                                 "he": entry.get("he") or "", "radio_width": entry.get("radio_width") or 0,
                                 "rx_color": entry.get("rx_color"), "source": "monitor"}
        rows.sort(key=lambda row: (-row[2], row[1], row[0]))
        stations = {}
        for key, entry in self.stations.items():
            network = self.aps.get(entry["bssid"])
            # A station works on its network's channel, whichever control
            # subchannel the receiver happened to hear its frame on.
            client = dict(entry.get("client") or {})
            for name in ("standards", "rates", "basic_rates", "features", "akm", "ciphers"):
                if isinstance(client.get(name), list):
                    client[name] = tuple(client[name])
            stations[key] = {**entry, "probes": tuple(entry["probes"]), "client": client,
                             "mhz": network["mhz"] if network and network["mhz"] else entry["mhz"]}
        return rows, details, stations

    def handshakes(self):
        """EAPOL exchanges by (BSSID, station), including nonce, MIC, key data and PMKID."""
        out = {}
        for key, entry in self.exchanges.items():
            state, summary = _handshake_state(entry["messages"])
            if not state and entry["eap"]:
                state, summary = "EAP", entry["eap"][-1]
            elif not state:
                state = "seen"
            last_key = next((item for item in reversed(entry["messages"]) if item.get("replay") is not None), None)
            anonce, snonce, pmkids = _exchange_material(entry["messages"])
            out[key] = {
                "bssid": entry["bssid"], "station": entry["station"], "state": state, "summary": summary,
                "messages": tuple(item["name"] for item in entry["messages"]),
                "replay": None if last_key is None else last_key["replay"],
                "count": entry["count"], "first": entry["first"], "last": entry["last"],
                "mhz": entry["mhz"], "signal": entry["signal"] if entry["heard_station"] else None,
                "from_ap": entry["from_ap"], "heard_station": entry["heard_station"],
                "descriptor": last_key["descriptor"] if last_key else "",
                "key_len": last_key["key_len"] if last_key else 0,
                "flags": tuple(last_key["flags"]) if last_key else (),
                "anonce": anonce, "snonce": snonce, "pmkids": pmkids,
                "eap": tuple(entry["eap"]),
                "log": tuple({
                    **item, "flags": tuple(item.get("flags") or ()),
                    "nonce": bytes(item.get("nonce") or b""), "mic": bytes(item.get("mic") or b""),
                    "key_data": bytes(item.get("key_data") or b""),
                    "pmkids": tuple(bytes(value) for value in item.get("pmkids") or ())} for item in entry["messages"]),
                "phy": entry.get("phy") or "", "antennas": entry.get("antennas") or ()}
        return out


def chain_text(values) -> str:
    """One receiver level per antenna chain, in chain order."""
    levels = tuple(int(value) for value in values or ())
    if not levels:
        return ""
    joined = "/".join("%d" % value for value in levels)
    return ("chain %s dBm" if len(levels) == 1 else "chains %s dBm") % joined


def rate_text(rates, basic=()) -> str:
    """Rates in Mb/s; a basic rate is marked with *."""
    marked = set(basic or ())
    shown = []
    for rate in rates or ():
        text = "%g%s" % (rate, "*" if rate in marked else "")
        if text not in shown:
            shown.append(text)
    return " ".join(shown) + " Mb/s" if shown else ""


def radio_text(entry: dict) -> str:
    """PHY of the last frame that carried one: generation, width, MCS, GI, rate."""
    parts = []
    phy = entry.get("phy") or ""
    if phy and entry.get("he"):
        phy = "%s %s" % (phy, entry["he"])
    if phy:
        parts.append(phy)
    width = entry.get("radio_width") or entry.get("width")
    if width:
        parts.append("%d MHz" % width)
    if entry.get("mcs") is not None:
        mcs = "MCS %s" % entry["mcs"]
        if entry.get("nss"):
            mcs += "x%d" % entry["nss"]
        parts.append(mcs)
    if entry.get("gi"):
        parts.append(entry["gi"] if "us" in entry["gi"] else entry["gi"] + " GI")
    if entry.get("fec"):
        parts.append(entry["fec"])
    if entry.get("rate") is not None:
        parts.append("%g Mb/s" % entry["rate"])
    # The colour in the frame's radiotap header is not shown. In monitor mode
    # mt7921 (Linux 7.3) fills it, with the TXOP and LTF fields, from the wrong
    # receive-vector words: mt7921_mac_fill_rx re-points the vector six words
    # into group 5 for the antenna levels, and the HE decoder then indexes it
    # from there. A network's colour comes from its own beacon instead.
    return ", ".join(parts)


def neighbor_text(neighbor: dict) -> str:
    """One reduced-neighbor entry: where the reporting network says another one is."""
    mhz = neighbor["mhz"]
    band = "2.4 GHz" if mhz < 3000 else "5 GHz" if mhz < 5945 else "6 GHz"
    parts = ["%s ch %d (%d MHz)" % (band, neighbor["channel"], mhz)]
    if neighbor.get("bssid"):
        parts.append(neighbor["bssid"])
    if neighbor.get("same_ssid"):
        parts.append("same name")
    elif neighbor.get("short_ssid") is not None:
        parts.append("short SSID %08x" % neighbor["short_ssid"])
    if neighbor.get("colocated"):
        parts.append("same device")
    if neighbor.get("psd") is not None:
        parts.append("%g dBm/MHz" % neighbor["psd"])
    return ", ".join(parts)


def six_ghz_hint(details: dict) -> str:
    """"points to 6 GHz ch 37" when the network reports a 6 GHz neighbour, else ""."""
    channels = sorted({neighbor["channel"] for neighbor in details.get("neighbors") or ()
                       if neighbor["mhz"] >= 5945})
    if not channels:
        return ""
    return "points to 6 GHz ch %s" % ", ".join("%d" % channel for channel in channels[:3])


def network_lines(ap, details: dict, stations=(), now: float = 0.0, handshakes=()) -> list:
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
    if details.get("group") and details.get("group") not in (details.get("ciphers") or ()):
        rows.append(("Group", details["group"]))
    if details.get("mgmt_cipher"):
        rows.append(("Mgmt cipher", details["mgmt_cipher"]))
    for pmkid in details.get("pmkids") or ():
        rows.append(("PMKID", pmkid.hex()))
    if details.get("ptksa_replay"):
        rows.append(("Replay", "PTKSA %d, GTKSA %d" % (details["ptksa_replay"], details.get("gtksa_replay") or 0)))
    standard = standard_label(details.get("standards") or ())
    if standard:
        text = standard
        if details.get("streams"):
            text += ", %d stream%s" % (details["streams"], "" if details["streams"] == 1 else "s")
        rows.append(("Standard", text))
    rates = rate_text(details.get("rates"), details.get("basic_rates"))
    if rates:
        rows.append(("Rates", rates))
    if details.get("caps"):
        rows.append(("Capability", details["caps"]))
    if details.get("features"):
        rows.append(("Features", ", ".join(details["features"])))
    if details.get("bss_color") is not None:
        rows.append(("BSS color", str(details["bss_color"])))
    if details.get("tx_power") is not None:
        power = "%d dBm" % details["tx_power"]
        if details.get("power_constraint"):
            power += ", constraint %d dB" % details["power_constraint"]
        rows.append(("TX power", power))
    elif details.get("power_constraint"):
        rows.append(("TX power", "constraint %d dB" % details["power_constraint"]))
    identity = " ".join(part for part in (details.get("wps_vendor"), details.get("wps_model"),
                                          details.get("wps_device")) if part)
    if identity:
        rows.append(("WPS name", identity))
    if details.get("erp"):
        rows.append(("ERP", details["erp"]))
    if details.get("max_idle_tu"):
        rows.append(("Max idle", "%d TU" % details["max_idle_tu"]))
    if details.get("csa"):
        rows.append(("Switch", details["csa"]))
    if details.get("carried_by"):
        rows.append(("Carried by", "%s (it sends no beacon of its own)" % details["carried_by"]))
    for index, profile in enumerate(details.get("mbssid") or ()):
        rows.append(("Also carries" if not index else "", "%s  %s  %s" % (
            mac(derived_bssid(bytes.fromhex(bssid.replace(":", "")), profile["indicator"], profile["index"])),
            "(hidden)" if profile["hidden"] else profile["ssid"],
            profile["security"] if profile["own_security"] else "Open" if not profile["privacy"] else "")))
    if details.get("multi_bssid") and not details.get("mbssid") and not details.get("carried_by"):
        rows.append(("Neighbors", "multiple BSSID set, no profile decoded"))
    for index, neighbor in enumerate(details.get("neighbors") or ()):
        rows.append(("Points to" if not index else "", neighbor_text(neighbor)))
    if details.get("rnr") and not details.get("neighbors"):
        rows.append(("Neighbors", "reduced neighbor report, no entry decoded"))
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
    heard = radio_text(details)
    if heard:
        rows.append(("Last frame", heard))
    if details.get("dji"):
        rows.append(("Vendor data", "DJI drone ID element present"))
    for label, value in remoteid.lines(details.get("remote_id") or {}):
        rows.append(("RID " + label, value))
    if details.get("source") == "monitor":
        rows.append(("Heard", "%d beacons, %d frames" % (details.get("beacons", 0), details.get("frames", 0))))
    caught = [item for item in handshakes if item.get("bssid") == bssid]
    if caught:
        rows.append(("Handshakes", "%d EAPOL exchange%s" % (len(caught), "" if len(caught) == 1 else "s")))
        for item in caught:
            rows.append(("", "%s  %s  %s" % (item.get("station", ""), item.get("state", ""),
                                             " ".join(item.get("messages") or ()))))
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


def station_lines(station: dict, aps=(), now: float = 0.0, handshake=None) -> list:
    rows = [("Address", station["mac"] + ("  randomised" if station.get("local") else "")),
            ("Vendor", station.get("vendor") or ("none (local address)" if station.get("local") else "unknown")),
            ("Level", "%.0f dBm" % station["signal"] if station.get("signal") is not None
             else "not heard directly (addressed by its access point)")]
    if station.get("antennas"):
        rows.append(("Antennas", chain_text(station["antennas"])))
    heard = radio_text(station)
    if heard:
        rows.append(("Last frame", heard))
    elif station.get("last_kind"):
        rows.append(("Last frame", station["last_kind"]))
    if station.get("remote_id"):
        rows.append(("Remote ID", "broadcast in Wi-Fi NAN frames; what the sender claims"))
        for label, value in remoteid.lines(station["remote_id"]):
            rows.append(("RID " + label, value))
    client = station.get("client") or {}
    if client.get("security"):
        text = client["security"]
        if client.get("ciphers"):
            text += " (" + "/".join(client["ciphers"]) + ")"
        if client.get("mfp"):
            text += ", management frame protection " + client["mfp"]
        rows.append(("Offers", text))
    standard = standard_label(client.get("standards") or ())
    if standard:
        text = standard
        if client.get("streams"):
            text += ", %d stream%s" % (client["streams"], "" if client["streams"] == 1 else "s")
        rows.append(("Standard", text))
    rates = rate_text(client.get("rates"), client.get("basic_rates"))
    if rates:
        rows.append(("Rates", rates))
    if client.get("features"):
        rows.append(("Features", ", ".join(client["features"])))
    if client.get("power_min") is not None and client.get("power_max") is not None:
        rows.append(("Power", "%d to %d dBm" % (client["power_min"], client["power_max"])))
    if client.get("channel_list"):
        rows.append(("Channels", client["channel_list"]))
    named = " ".join(part for part in (client.get("wps_vendor"), client.get("wps_model"),
                                       client.get("wps_device")) if part)
    if named:
        rows.append(("Name", named))
    if station.get("listen_tu"):
        rows.append(("Listen", "%d TU" % station["listen_tu"]))
    if station.get("reassoc_from"):
        rows.append(("Reassoc", "from " + station["reassoc_from"]))
    if station.get("auth"):
        rows.append(("Auth", station["auth"]))
    if station.get("assoc"):
        text = station["assoc"]
        if station.get("aid"):
            text += ", AID %d" % station["aid"]
        rows.append(("Assoc", text))
    if station.get("left"):
        rows.append(("Left", station["left"]))
    network = next((ap for ap in aps if ap[0] == station.get("bssid")), None)
    if station.get("bssid"):
        rows.append(("Network", "%s  %s" % (station["bssid"], (network[4] or "(hidden)") if network else "")))
    else:
        rows.append(("Network", "none seen (probing or between networks)"))
    if station.get("mhz"):
        rows.append(("Channel", "%d MHz" % station["mhz"]))
    traffic = "%d, %d sent by it" % (station["frames"], station.get("sent", 0))
    extra = []
    if station.get("retries"):
        extra.append("%d retried" % station["retries"])
    if station.get("protected"):
        extra.append("%d protected" % station["protected"])
    if station.get("nulls"):
        extra.append("%d null" % station["nulls"])
    if station.get("qos"):
        extra.append("QoS TID %s%s" % (station.get("tid"), " " + station["ack"] if station.get("ack") else ""))
    if station.get("pm"):
        extra.append("power save")
    if station.get("octets"):
        extra.append("%d octets" % station["octets"])
    if extra:
        traffic += " (" + ", ".join(extra) + ")"
    rows.append(("Frames", traffic))
    if station.get("probes"):
        rows.append(("Asked for", ", ".join(station["probes"])))
    if handshake:
        rows.append(("Handshake", "%s (%s)" % (handshake.get("state") or "seen",
                                               " ".join(handshake.get("messages") or ()) or handshake.get("summary") or "")))
    if now:
        rows.append(("Seen", "first %ds ago, last %ds ago" % (max(0, int(now - station["first"])),
                                                              max(0, int(now - station["last"])))))
    return rows


def handshake_lines(entry: dict, aps=(), stations=(), now: float = 0.0) -> list:
    """What was heard of one EAPOL exchange. The kept fields are named at the end."""
    state = entry.get("state") or "seen"
    summary = entry.get("summary") or ""
    rows = [("State", state if not summary or summary == state else "%s (%s)" % (state, summary))]
    station = next((item for item in stations if item.get("mac") == entry.get("station")), None)
    vendor = ""
    if station:
        vendor = station.get("vendor") or ("randomised" if station.get("local") else "")
    rows.append(("Station", entry.get("station", "") + ("  " + vendor if vendor else "")))
    network = next((ap for ap in aps if ap[0] == entry.get("bssid")), None)
    rows.append(("Network", "%s  %s" % (entry.get("bssid", ""), (network[4] or "(hidden)") if network else "")))
    rows.append(("Messages", " ".join(entry.get("messages") or ()) or "none yet"))
    if entry.get("replay") is not None:
        rows.append(("Replay", str(entry["replay"])))
    if entry.get("descriptor"):
        text = entry["descriptor"]
        if entry.get("key_len"):
            text += ", %d-byte key" % entry["key_len"]
        rows.append(("Descriptor", text))
    if entry.get("flags"):
        rows.append(("Flags", " ".join(entry["flags"])))
    if entry.get("anonce"):
        rows.append(("ANonce", entry["anonce"].hex()))
    if entry.get("snonce"):
        rows.append(("SNonce", entry["snonce"].hex()))
    for pmkid in entry.get("pmkids") or ():
        rows.append(("PMKID", pmkid.hex()))
    if entry.get("eap"):
        rows.append(("EAP", "; ".join(entry["eap"])))
    if entry.get("heard_station") and entry.get("signal") is not None:
        rows.append(("Level", "%.0f dBm from the station" % entry["signal"]))
    else:
        rows.append(("Level", "station's EAPOL not heard"))
    if entry.get("mhz"):
        rows.append(("Channel", "%d MHz" % entry["mhz"]))
    rows.append(("Frames", "%d EAPOL" % entry.get("count", 0)))
    if now and entry.get("last"):
        rows.append(("Seen", "first %ds ago, last %ds ago" % (max(0, int(now - entry["first"])),
                                                              max(0, int(now - entry["last"])))))
    for message in entry.get("log") or ():
        side = "AP" if message.get("from_ap") else "station"
        text = message.get("name") or ""
        if message.get("replay") is not None:
            text += " replay %d" % message["replay"]
        if message.get("flags"):
            text += " " + " ".join(message["flags"])
        rows.append(("", "%s  %s" % (side, text)))
        if message.get("nonce") and any(message["nonce"]):
            rows.append(("Nonce", message["nonce"].hex()))
        if message.get("mic"):
            rows.append(("MIC", message["mic"].hex()))
        if message.get("key_data"):
            rows.append(("Key data", message["key_data"].hex()))
    rows.append(("Kept", "nonce, MIC, key data and PMKID; encrypted key data is not decrypted"))
    rows.append(("Sent", "nothing; a handshake is only what this channel already carried"))
    return rows
