# SPDX-License-Identifier: GPL-3.0-or-later
"""Read public AX.25 UI and maritime AIS payloads after HDLC validation."""
import re

from .proto import clean_text


_POSITION = re.compile(r"(\d{2})(\d{2}\.\d{2})([NS]).(\d{3})(\d{2}\.\d{2})([EW]).", re.ASCII)
_COMPRESSED = re.compile(r"[/\\A-Za-j]([!-{]{4})([!-{]{4})([!-~])([!-{]{2}[!-\x60]| [ -~]{2})")


def _base91(field):
    value = 0
    for ch in field:
        value = value * 91 + ord(ch) - 33
    return value


def _compressed_position(field):
    """APRS 1.0.1 chapter 9. The source bits distinguish altitude from motion."""
    match = _COMPRESSED.match(field)
    if not match:
        return None
    y, x, symbol, extra = match.groups()
    lat = 90 - _base91(y) / 380926
    lon = _base91(x) / 190463 - 180
    if abs(lat) > 90 or abs(lon) > 180:
        return None
    position = "%.5f%s %.5f%s" % (abs(lat), "S" if lat < 0 else "N", abs(lon), "W" if lon < 0 else "E")
    if extra[0] != " ":
        if _base91(extra[2]) & 0x18 == 0x10:
            position += " %.0f ft" % (1.002 ** _base91(extra[:2]))
        elif extra[0] == "{":
            position += " range %.1f mi" % (2 * 1.08 ** _base91(extra[1]))
        else:
            position += " %s %d deg %.1f kn" % ("wind" if symbol == "_" else "course",
                                                _base91(extra[0]) * 4, 1.08 ** _base91(extra[1]) - 1)
    return position + " " + field[match.end():]


def _aprs_position(text):
    """Expand station positions, preserving the transmitted time and comment."""
    if not text or text[0] not in "!=/@":
        return text
    start = 8 if text[0] in "/@" else 1
    if start == 8 and not re.fullmatch(r"[0-9]{6}[zh/]", text[1:start]):
        return text
    stamp = text[1:start] + " " if start > 1 else ""
    match = _POSITION.match(text, start)
    if not match:
        position = _compressed_position(text[start:])
        return stamp + position if position else text
    dd, mm, ns, ddd, minutes, ew = match.groups()
    lat = int(dd) + float(mm) / 60
    lon = int(ddd) + float(minutes) / 60
    if lat > 90 or lon > 180 or max(float(mm), float(minutes)) >= 60:
        return text
    return stamp + "%.5f%s %.5f%s %s" % (lat, ns, lon, ew, text[match.end():])


def ax25(payload):
    """Unnumbered information, no layer 3. Preserve the path and SSIDs."""
    addresses = []
    for pos in range(0, 70, 7):
        field = payload[pos:pos + 7]
        if len(field) != 7 or any(c & 1 for c in field[:6]):
            return None
        call = bytes(c >> 1 for c in field[:6]).rstrip(b" ")
        if not call.isalnum():
            return None
        ssid = (field[6] >> 1) & 15
        used = "*" if pos >= 14 and field[6] & 128 else ""
        addresses.append(call.decode("ascii") + ("-%d" % ssid if ssid else "") + used)
        if field[6] & 1:
            break
    else:
        return None
    data = payload[pos + 7:]
    if len(addresses) < 2 or not 3 <= len(data) <= 258 or data[:2] not in (b"\x03\xf0", b"\x13\xf0"):
        return None
    # A blank course/speed field in a compressed position is significant.
    text = clean_text(_aprs_position(data[2:].decode("utf-8", "replace").rstrip("\r\n")), 320)
    if text:
        dest, source, *path = addresses
        return "%s>%s  %s" % (source, ",".join([dest, *path]), text)
    return None


def ais(payload):
    """ITU-R M.1371 position, static/voyage and broadcast text reports."""
    bits = "".join(f"{byte:08b}" for byte in payload)

    def number(pos, width, signed=False):
        value = int(bits[pos:pos + width], 2)
        return value - (1 << width) if signed and bits[pos] == "1" else value

    def text(pos, count):
        # AIS six-bit text: 0..31 maps to @ through _, 32..63 to ASCII.
        value = "".join(chr((number(i, 6) + 32) % 64 + 32)
                        for i in range(pos, pos + count * 6, 6))
        return value.partition("@")[0].strip()

    def position(pos):
        lon = number(pos, 28, True) / 600000
        lat = number(pos + 28, 27, True) / 600000
        if abs(lat) <= 90 and abs(lon) <= 180:
            return "%.5f,%.5f" % (lat, lon)
        return ""

    if len(bits) < 40:
        return None
    kind, mmsi = number(0, 6), number(8, 30)
    if not 0 < mmsi <= 999999999:
        return None
    parts = ["%09d  type %d" % (mmsi, kind)]
    if kind in (1, 2, 3, 18, 19):
        if len(bits) != (312 if kind == 19 else 168):
            return None
        pos = 50 if kind <= 3 else 46
        speed = number(pos, 10)
        course = number(pos + 66, 12)
        if kind == 19:
            parts.append(text(143, 20))
        parts.append(position(pos + 11))
        if speed != 1023:
            parts.append("%.1f%s kn" % (speed / 10, "+" if speed == 1022 else ""))
        if course < 3600:
            parts.append("COG %.1f deg" % (course / 10))
    elif kind in (4, 11) and len(bits) == 168:
        parts.extend(("base station" if kind == 4 else "UTC response", position(79)))
        hour, minute, second = number(61, 5), number(66, 6), number(72, 6)
        if hour < 24 and minute < 60 and second < 60:
            parts.append("%02d:%02d:%02d UTC" % (hour, minute, second))
    elif kind == 5 and len(bits) == 424:
        parts.extend((text(112, 20), text(70, 7)))
        destination = text(302, 20)
        if destination:
            parts.append("to " + destination)
    elif kind in (6, 8) and (88 if kind == 6 else 56) <= len(bits) <= 1008:
        # Application payloads have local formats. Report only the envelope.
        if kind == 6:
            parts.append("binary to %09d" % number(40, 30))
        else:
            parts.append("binary broadcast")
        pos = 72 if kind == 6 else 40
        parts.append("DAC/FID %d/%d" % (number(pos, 10), number(pos + 10, 6)))
    elif kind in (7, 13) and len(bits) in (72, 104, 136, 168):
        parts.append("ACK " + ", ".join("%09d" % number(i, 30) for i in range(40, len(bits), 32)))
    elif kind == 20 and len(bits) in (72, 104, 136, 160):
        parts.append("reserved slots " + ", ".join("%d at +%d" % (number(i + 12, 4), number(i, 12))
                                                  for i in range(40, len(bits) - 29, 30)))
    elif kind == 24 and number(38, 2) == 0 and len(bits) in (160, 168):
        parts.append(text(40, 20))
    elif kind == 24 and number(38, 2) == 1 and len(bits) == 168:
        parts.append(text(90, 7))
    elif kind == 14 and 48 <= len(bits) <= 1008:
        parts.append(text(40, (len(bits) - 40) // 6))
    else:
        return None
    return "  ".join(filter(None, parts))
