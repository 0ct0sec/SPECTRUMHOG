# SPDX-License-Identifier: GPL-3.0-or-later
"""Decode ASTM F3411 / ASD-STAN EN 4709-002 Remote ID broadcasts.

A drone's Remote ID is sent in the clear as 25-byte messages, in Bluetooth
advertisements (service data UUID 0xFFFA, application code 0x0D) and in Wi-Fi
beacons (vendor element FA-0B-BC type 0x0D) or NAN frames. Layouts follow
opendroneid-core-c. The content is what the transmitter claims: nothing here
authenticates it, and a position is the sender's own report.
"""
from __future__ import annotations

import struct

MESSAGE_BYTES = 25
BLUETOOTH_UUID = 0xFFFA
APPLICATION_CODE = 0x0D
WIFI_OUI = bytes((0xFA, 0x0B, 0xBC))
NAN_HEADER = bytes((0x04, 0x09, 0x50, 0x6F, 0x9A, 0x13))    # public action, vendor specific, Wi-Fi Alliance NAN
NAN_SERVICE_ID = bytes.fromhex("8869199d9209")              # SHA-256("org.opendroneid.remoteid")[:6]
ID_TYPES = {0: "none", 1: "serial number", 2: "CAA registration", 3: "UTM UUID", 4: "session ID"}
UA_TYPES = {0: "undeclared", 1: "aeroplane", 2: "multirotor", 3: "gyroplane", 4: "VTOL", 5: "ornithopter",
            6: "glider", 7: "kite", 8: "free balloon", 9: "captive balloon", 10: "airship",
            11: "parachute", 12: "rocket", 13: "tethered", 14: "ground obstacle", 15: "other"}
STATUS = {0: "undeclared", 1: "on the ground", 2: "airborne", 3: "emergency", 4: "system failure"}


def _text(data: bytes) -> str:
    text = data.split(b"\0", 1)[0].decode("ascii", "replace")
    return "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in text).strip()


def _altitude(value: int):
    """0.5 m steps above -1000 m; zero is the 'unknown' encoding."""
    return None if value == 0 else value * 0.5 - 1000.0


def _position(lat: int, lon: int):
    if lat == 0 and lon == 0:
        return None
    lat, lon = lat * 1e-7, lon * 1e-7
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def parse_message(message: bytes, into: dict) -> None:
    """Merge one 25-byte message into ``into``; unknown types are ignored."""
    if len(message) < MESSAGE_BYTES:
        return
    kind = message[0] >> 4
    if kind == 0:
        id_type, ua_type = message[1] >> 4, message[1] & 15
        identifier = _text(message[2:22]) if id_type != 3 else message[2:18].hex()
        if identifier:
            into["id"] = identifier
            into["id_type"] = ID_TYPES.get(id_type, "type %d" % id_type)
        into["ua_type"] = UA_TYPES.get(ua_type, "type %d" % ua_type)
    elif kind == 1:
        flags = message[1]
        into["status"] = STATUS.get(flags >> 4, "status %d" % (flags >> 4))
        direction = message[2] + (180 if flags & 2 else 0)
        if direction <= 360:
            into["track_deg"] = direction
        speed = message[3]
        # 'Unknown' is 255 m/s, which encodes as 255 with the multiplier set;
        # 255 without it is 63.75 m/s.
        if speed != 255 or not flags & 1:
            into["speed_ms"] = speed * 0.75 + 255 * 0.25 if flags & 1 else speed * 0.25
        vertical = struct.unpack_from("<b", message, 4)[0]
        if vertical != 126:     # 63 m/s is the 'unknown' encoding
            into["climb_ms"] = vertical * 0.5
        lat, lon = struct.unpack_from("<ii", message, 5)
        position = _position(lat, lon)
        if position:
            into["position"] = position
        baro, geodetic, height = struct.unpack_from("<HHH", message, 13)
        for name, value in (("altitude_baro_m", baro), ("altitude_m", geodetic), ("height_m", height)):
            metres = _altitude(value)
            if metres is not None:
                into[name] = metres
        into["height_reference"] = "ground" if flags & 4 else "take-off"
    elif kind == 3:
        text = _text(message[2:25])
        if text:
            into["description"] = text
    elif kind == 4:
        lat, lon = struct.unpack_from("<ii", message, 2)
        position = _position(lat, lon)
        if position:
            into["operator_position"] = position
        count = struct.unpack_from("<H", message, 10)[0]
        if count > 1:
            into["area_count"] = count
        altitude = _altitude(struct.unpack_from("<H", message, 18)[0])
        if altitude is not None:
            into["operator_altitude_m"] = altitude
    elif kind == 5:
        operator = _text(message[2:22])
        if operator:
            into["operator_id"] = operator
    elif kind == 15:
        size, count = message[1], message[2]
        if size == MESSAGE_BYTES and 1 <= count <= 9:
            parse_pack(message[3:], count, into)


def parse_pack(data: bytes, count: int, into: dict) -> None:
    for index in range(count):
        part = data[index * MESSAGE_BYTES:(index + 1) * MESSAGE_BYTES]
        if len(part) == MESSAGE_BYTES and part[0] >> 4 != 15:
            parse_message(part, into)


def from_bluetooth(service_data: bytes) -> dict:
    """Service data of UUID 0xFFFA, after the UUID: code, counter, message(s)."""
    if len(service_data) < 2 + MESSAGE_BYTES or service_data[0] != APPLICATION_CODE:
        return {}
    result = {}
    body = service_data[2:]
    if body[0] >> 4 == 15 and len(body) >= 3:
        if body[1] == MESSAGE_BYTES and 1 <= body[2] <= 9:
            parse_pack(body[3:], body[2], result)
    else:
        parse_message(body, result)
    return result


def from_wifi_element(data: bytes) -> dict:
    """Vendor element body after its OUI: type 0x0D, counter, message pack."""
    if len(data) < 5 or data[0] != APPLICATION_CODE:
        return {}
    result = {}
    body = data[2:]
    if body[0] >> 4 == 15 and body[1] == MESSAGE_BYTES and 1 <= body[2] <= 9:
        parse_pack(body[3:], body[2], result)
    elif len(body) >= MESSAGE_BYTES:
        parse_message(body, result)
    return result


def from_wifi_nan(body: bytes) -> dict:
    """Body of a public action frame, category first: a NAN service discovery frame.

    The Remote ID service descriptor carries a counter and a message pack as
    its service info. The optional fields before it are skipped by the
    lengths the descriptor's control byte declares. Any other NAN service,
    and anything truncated, yields nothing.
    """
    if body[:6] != NAN_HEADER:
        return {}
    offset = 6
    while offset + 3 <= len(body):
        kind, length = body[offset], struct.unpack_from("<H", body, offset + 1)[0]
        value = body[offset + 3:offset + 3 + length]
        if len(value) < length:
            break
        offset += 3 + length
        if kind != 0x03 or len(value) < 9 or value[:6] != NAN_SERVICE_ID:
            continue
        control, at = value[8], 9
        if control & 0x40:
            at += 2                                 # binding bitmap
        for present in (0x04, 0x08):                # matching filter, service response filter
            if control & present:
                if at >= len(value):
                    return {}
                at += 1 + value[at]
        if not control & 0x10 or at >= len(value):
            continue
        info = value[at + 1:at + 1 + value[at]]
        if len(info) >= 4 and info[1] >> 4 == 15 and info[2] == MESSAGE_BYTES and 1 <= info[3] <= 9:
            result = {}
            parse_pack(info[4:], info[3], result)
            return result
    return {}


def summary(info: dict) -> str:
    """One line for a table cell: identity first, then what it reports."""
    if not info:
        return ""
    parts = [info.get("id") or info.get("operator_id") or "unidentified"]
    if info.get("ua_type") and info["ua_type"] != "undeclared":
        parts.append(info["ua_type"])
    if info.get("status") and info["status"] != "undeclared":
        parts.append(info["status"])
    if "height_m" in info:
        parts.append("%.0f m" % info["height_m"])
    elif "altitude_m" in info:
        parts.append("%.0f m alt" % info["altitude_m"])
    return " ".join(parts)


def lines(info: dict) -> list:
    """Detail rows for a panel, in a fixed order; absent fields are omitted."""
    rows = []
    for label, key, form in (
            ("UAS ID", "id", "%s"), ("ID type", "id_type", "%s"), ("Aircraft", "ua_type", "%s"),
            ("Status", "status", "%s"), ("Description", "description", "%s"),
            ("Operator ID", "operator_id", "%s"), ("Height", "height_m", "%.1f m"),
            ("Altitude", "altitude_m", "%.1f m (geodetic)"), ("Speed", "speed_ms", "%.1f m/s"),
            ("Track", "track_deg", "%d deg"), ("Climb", "climb_ms", "%+.1f m/s")):
        if key in info:
            rows.append((label, form % info[key]))
    if "height_m" in info and "height_reference" in info:
        rows.append(("Height above", info["height_reference"]))
    for label, key in (("Position", "position"), ("Operator", "operator_position")):
        if key in info:
            rows.append((label, "%.5f, %.5f" % info[key]))
    return rows
