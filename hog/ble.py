# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Minimal Bluetooth LE advertising PDU parser for the packet catcher output.

The firmware's GFSK mode 0 delivers the de-whitened PDU: 2-byte header
(type, length), the advertiser address and the advertising data (length/type/
value records). Only public information is read: address, PDU type, local
name and manufacturer identifier."""
from typing import Optional

PDU_TYPES = {0: "ADV_IND", 1: "ADV_DIRECT", 2: "ADV_NONCONN", 3: "SCAN_REQ", 4: "SCAN_RSP",
             5: "CONNECT_IND", 6: "ADV_SCAN", 7: "ADV_EXT"}
# Bluetooth SIG company identifiers seen in manufacturer data. Every entry
# was checked against the table in BlueZ 5.66 (btmon); identifiers it does
# not know are left out rather than guessed.
COMPANIES = {
    0x004C: "Apple", 0x0006: "Microsoft", 0x00E0: "Google", 0x0075: "Samsung", 0x0059: "Nordic",
    0x02E5: "Espressif", 0x0157: "Huami", 0x038F: "Xiaomi", 0x0087: "Garmin", 0x000F: "Broadcom",
    0x0001: "Nokia", 0x0046: "MediaTek", 0x012D: "Sony", 0x0171: "Amazon", 0x0131: "Cypress",
    0x067C: "Tile", 0x0822: "Adafruit", 0x05A7: "Sonos", 0x022B: "Tesla", 0x00D2: "Dialog",
    0x000D: "Texas Instruments", 0x0002: "Intel", 0x001D: "Qualcomm", 0x000A: "CSR",
    0x0499: "Ruuvi", 0x0000: "Ericsson", 0x0030: "ST", 0x0047: "Bluegiga", 0x009E: "Bose",
    0x00CD: "Microchip", 0x0101: "Fugoo", 0x01DA: "Logitech", 0x0183: "Disney", 0x03DA: "EnOcean",
    0x0057: "Harman", 0x0003: "IBM", 0x0078: "Nike", 0x00C4: "LG",
    0x027D: "Huawei", 0x0397: "LEGO", 0x0118: "Radius", 0x0600: "iRobot", 0x08AA: "DJI",
}


def parse_advertisement(pdu: bytes) -> Optional[dict]:
    if len(pdu) < 8:
        return None
    hdr, length = pdu[0], pdu[1]
    ptype = hdr & 0x0F
    tx_random = bool(hdr & 0x40)
    if len(pdu) < 2 + length or ptype not in PDU_TYPES:
        return None
    body = pdu[2:2 + length]
    data = b""
    if ptype == 7:
        # ADV_EXT_IND starts with a length/mode byte and an optional extended
        # header. Its advertiser address is optional, never the first six
        # payload bytes; host advertising data lives on the auxiliary channel.
        if not body:
            return None
        ext_len = body[0] & 0x3F
        if ext_len < 7 or 1 + ext_len > len(body):
            return None
        flags = body[1]
        fields_len = 1 + sum(size for bit, size in enumerate((6, 6, 1, 2, 3, 18, 1))
                             if flags & (1 << bit))
        if not flags & 1 or fields_len > ext_len:
            return None
        address = body[2:8]
    else:
        fixed_len = {1: 12, 3: 12, 5: 34}.get(ptype)
        if (fixed_len is not None and length != fixed_len) or (fixed_len is None and not 6 <= length <= 37):
            return None
        # For request PDUs this is the transmitting scanner/initiator, whose
        # RSSI the catcher measured. Directed targets are not advertising data.
        address = body[:6]
        if ptype in (0, 2, 4, 6):
            data = body[6:]
    addr = ":".join("%02x" % b for b in address[::-1])
    out = {"addr": addr, "type": PDU_TYPES.get(ptype, "PDU%d" % ptype), "random": tx_random,
           "name": "", "name_complete": False, "vendor": ""}
    i = 0
    while i + 1 < len(data):
        ln, t = data[i], data[i + 1]
        if ln == 0:
            break
        if i + 1 + ln > len(data):
            break
        val = data[i + 2:i + 1 + ln]
        if t in (0x08, 0x09):
            name = val.decode("utf-8", "replace").strip()
            if name and (t == 0x09 or not out["name_complete"]):
                out["name"] = name
                out["name_complete"] = t == 0x09
        elif t == 0xFF and len(val) >= 2:
            cid = val[0] | (val[1] << 8)
            out["vendor"] = COMPANIES.get(cid, "mfr %04x" % cid)
        elif t == 0x16 and len(val) >= 2:
            uuid = val[0] | (val[1] << 8)
            if uuid == 0xFD6F:
                out["vendor"] = out["vendor"] or "exposure notif"
            elif uuid == 0xFEAA:
                out["vendor"] = out["vendor"] or "Eddystone"
        i += 1 + ln
    return out
