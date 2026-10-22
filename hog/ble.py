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
COMPANIES = {0x004C: "Apple", 0x0006: "Microsoft", 0x00E0: "Google", 0x0075: "Samsung", 0x0059: "Nordic",
             0x02E5: "Espressif", 0x0157: "Anhui Huami", 0x038F: "Xiaomi", 0x0087: "Garmin", 0x000F: "Broadcom",
             0x0001: "Nokia", 0x0046: "Sony", 0x0171: "Amazon", 0x0310: "SGL Italia", 0x0131: "Cypress",
             0x004F: "Tile", 0x0822: "adafruit", 0x05A7: "Sonos", 0x0A12: "Tesla", 0x00D2: "Dialog"}


def parse_advertisement(pdu: bytes) -> Optional[dict]:
    if len(pdu) < 8:
        return None
    hdr, length = pdu[0], pdu[1]
    ptype = hdr & 0x0F
    tx_random = bool(hdr & 0x40)
    body = pdu[2:2 + length] if length else pdu[2:]
    if len(body) < 6:
        return None
    addr = ":".join("%02x" % b for b in body[5::-1])
    out = {"addr": addr, "type": PDU_TYPES.get(ptype, "PDU%d" % ptype), "random": tx_random, "name": "", "vendor": ""}
    if ptype in (3, 5):          # scan request / connect request carry no adv data
        return out
    data = body[6:]
    i = 0
    while i + 1 < len(data):
        ln, t = data[i], data[i + 1]
        if ln == 0:
            break
        val = data[i + 2:i + 1 + ln]
        if t in (0x08, 0x09):
            out["name"] = val.decode("utf-8", "replace").strip() or out["name"]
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
