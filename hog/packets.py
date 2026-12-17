# SPDX-License-Identifier: GPL-3.0-or-later
"""Read public AX.25 UI and maritime AIS payloads after HDLC validation."""
import re

from .proto import clean_text


_POSITION = re.compile(r"(\d{2})(\d{2}\.\d{2})([NS]).(\d{3})(\d{2}\.\d{2})([EW]).", re.ASCII)
_COMPRESSED = re.compile(r"[/\\A-Za-j]([!-{]{4})([!-{]{4})([!-~])([!-{]{2}[!-\x60]| [ -~]{2})")
_MIC_E_DIGITS = str.maketrans("ABCDEFGHIJPQRSTUVWXY", "0123456789" * 2)
_MIC_E_MESSAGES = ("Off Duty", "En Route", "In Service", "Returning", "Committed",
                   "Special", "Priority", "Emergency")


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


def _position(field):
    match = _POSITION.match(field)
    if not match:
        return _compressed_position(field)
    dd, mm, ns, ddd, minutes, ew = match.groups()
    lat = int(dd) + float(mm) / 60
    lon = int(ddd) + float(minutes) / 60
    if lat > 90 or lon > 180 or max(float(mm), float(minutes)) >= 60:
        return None
    return "%.5f%s %.5f%s %s" % (lat, ns, lon, ew, field[match.end():])


def _mic_e(dest, text):
    """APRS 1.0.1 chapter 10. The destination carries latitude and flags."""
    # K, L and Z stand for missing digits. Never supply invented precision.
    if not re.fullmatch(r"[0-9A-JP-Y]{3}[0-9P-Y]{3}", dest):
        return None
    if len(text) < 9 or not re.fullmatch(r"[!-~][/\\0-9A-Z]", text[7:9]):
        return None
    digits = dest.translate(_MIC_E_DIGITS)
    minutes = int(digits[2:])
    lat = int(digits[:2]) + minutes / 6000
    if minutes >= 6000 or lat > 90:
        return None

    # Keep control bytes intact until after decoding. The two longitude
    # wraps let stations near 0 and 100 degrees send printable characters.
    degrees, mins, hundredths, tens, shared, units = (ord(c) - 28 for c in text[1:7])
    if not (10 <= degrees <= 99 and 10 <= mins <= 69
            and all(0 <= n <= 99 for n in (hundredths, tens, shared, units))):
        return None
    if dest[4] >= "P":
        degrees += 100
        if degrees >= 190:
            degrees -= 190
        elif degrees >= 180:
            degrees -= 80
    lon = degrees + ((mins % 60) * 100 + hundredths) / 6000
    speed = (tens * 10 + shared // 10) % 800
    course = shared % 10 * 100 + units
    if course >= 400:
        course -= 400
    if course > 360:
        return None

    # The first three letters carry standard (P-Y) or custom (A-J)
    # message bits. A mixture has no defined meaning.
    code = sum(4 >> i for i, c in enumerate(dest[:3]) if c.isdigit())
    status = _MIC_E_MESSAGES[code]
    if any("A" <= c <= "J" for c in dest[:3]):
        status = "unknown" if any(c >= "P" for c in dest[:3]) else "Custom-%d" % code
    result = "Mic-E %.5f%s %.5f%s %d kn" % (lat, "N" if dest[3] >= "P" else "S",
                                            lon, "W" if dest[5] >= "P" else "E", speed)
    if course:
        result += " course %d deg" % course
    return result + " " + status + " " + text[9:]


def _aprs_position(text, dest):
    """Expand only complete positions. Keep the original text on failure."""
    if not text:
        return text
    kind = text[0]
    if kind in "`'":
        return _mic_e(dest, text) or text
    prefix, start = "", 1
    if kind in ";)":
        # Objects use a fixed nine-character name. Items end at ! or _.
        pattern = r"([ -~]{9})([*_])" if kind == ";" else r"([^!_]{3,9})([!_])"
        match = re.match(pattern, text[1:])
        if not match:
            return text
        name, flag = match.groups()
        if not name.isascii() or not name.isprintable() or not name.strip():
            return text
        prefix = "%s %s %s " % ("object" if kind == ";" else "item", name.rstrip(),
                                "removed" if flag == "_" else "live")
        start += match.end()
    elif kind not in "!=/@":
        return text
    if kind in "/@;":
        stamp = text[start:start + 7]
        if not re.fullmatch(r"[0-9]{6}[zh/]", stamp):
            return text
        prefix += stamp + " "
        start += 7
    position = _position(text[start:])
    return prefix + position if position else text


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
    dest, source, *path = addresses
    # A blank course/speed field in a compressed position is significant.
    info = data[2:].decode("utf-8", "replace").rstrip("\r\n")
    text = clean_text(_aprs_position(info, dest.partition("-")[0]), 320)
    if text:
        return "%s>%s  %s" % (source, ",".join([dest, *path]), text)
    return None


def _ais_text(bits):
    """Unpack whole six-bit characters up to the first @, ignoring fill bits."""
    value = "".join(chr((int(bits[i:i + 6], 2) + 32) % 64 + 32)
                    for i in range(0, len(bits) - 5, 6))
    return value.partition("@")[0].strip()


def ais(payload):
    """ITU-R M.1371 reports, in over-the-air bit order after HDLC unpacking."""
    if not 5 <= len(payload) <= 1008 // 8:
        return None
    bits = "".join(f"{byte:08b}" for byte in payload)

    def number(pos, width, signed=False):
        value = int(bits[pos:pos + width], 2)
        return value - (1 << width) if signed and bits[pos] == "1" else value

    def position(pos, *, coarse=False):
        # Type 27 sends tenths of minutes instead of ten-thousandths.
        width, scale = (18, 600) if coarse else (28, 600000)
        lon = number(pos, width, True) / scale
        lat = number(pos + width, width - 1, True) / scale
        if abs(lat) <= 90 and abs(lon) <= 180:
            return ("%.3f,%.3f" if coarse else "%.5f,%.5f") % (lat, lon)
        return ""

    kind, mmsi = number(0, 6), number(8, 30)
    if not 0 < mmsi <= 999999999:
        return None
    if kind in (6, 10, 12):
        if len(bits) < 72:
            return None
        recipient = number(40, 30)
        if not 0 < recipient <= 999999999:
            return None
    parts = ["%09d  type %d" % (mmsi, kind)]
    if kind in (1, 2, 3, 9, 18, 19):
        if len(bits) != (312 if kind == 19 else 168):
            return None
        pos = 46 if kind in (18, 19) else 50
        speed = number(pos, 10)
        course = number(pos + 66, 12)
        if kind == 9:
            parts.append("SAR aircraft")
            altitude = number(38, 12)
            if altitude != 4095:
                parts.append("alt %d%s m" % (altitude, "+" if altitude == 4094 else ""))
        elif kind == 19:
            parts.append(_ais_text(bits[143:263]))
        parts.append(position(pos + 11))
        if speed != 1023:
            knots = str(speed) if kind == 9 else "%.1f" % (speed / 10)
            parts.append(knots + ("+ kn" if speed == 1022 else " kn"))
        if course < 3600:
            parts.append("COG %.1f deg" % (course / 10))
    elif kind in (4, 11) and len(bits) == 168:
        parts.extend(("base station" if kind == 4 else "UTC response", position(79)))
        hour, minute, second = number(61, 5), number(66, 6), number(72, 6)
        if hour < 24 and minute < 60 and second < 60:
            parts.append("%02d:%02d:%02d UTC" % (hour, minute, second))
    elif kind == 5 and len(bits) == 424:
        parts.extend((_ais_text(bits[112:232]), _ais_text(bits[70:112])))
        destination = _ais_text(bits[302:422])
        if destination:
            parts.append("to " + destination)
    elif kind in (6, 8) and len(bits) >= (88 if kind == 6 else 56):
        # Application payloads have local formats. Report only the envelope.
        if kind == 6:
            parts.append("binary to %09d" % recipient)
        else:
            parts.append("binary broadcast")
        pos = 72 if kind == 6 else 40
        parts.append("DAC/FID %d/%d" % (number(pos, 10), number(pos + 10, 6)))
    elif kind in (7, 13) and len(bits) in (72, 104, 136, 168):
        parts.append("ACK " + ", ".join("%09d" % number(i, 30) for i in range(40, len(bits), 32)))
    elif kind == 10 and len(bits) == 72:
        parts.append("UTC request to %09d" % recipient)
    elif kind == 12 and len(bits) >= 80:
        parts.extend(("safety to %09d" % recipient, _ais_text(bits[72:])))
    elif kind == 14 and len(bits) >= 48:
        parts.append(_ais_text(bits[40:]))
    elif kind == 20 and len(bits) in (72, 104, 136, 160):
        parts.append("reserved slots " + ", ".join("%d at +%d" % (number(i + 12, 4), number(i, 12))
                                                  for i in range(40, len(bits) - 29, 30)))
    elif kind == 21 and 272 <= len(bits) <= 360:
        # Join the optional extension before stripping spaces or @ padding.
        parts.extend(("virtual aid" if number(269, 1) else "navigation aid",
                      _ais_text(bits[43:163] + bits[272:356]), position(164)))
        if number(38, 5) >= 16 and number(253, 6) < 60 and number(259, 1):
            parts.append("off position")
    elif kind == 24 and number(38, 2) == 0 and len(bits) in (160, 168):
        parts.append(_ais_text(bits[40:160]))
    elif kind == 24 and number(38, 2) == 1 and len(bits) == 168:
        parts.append(_ais_text(bits[90:132]))
    elif kind == 27 and len(bits) == 96:
        fix = position(44, coarse=True)
        parts.extend(("long range", fix))
        if fix and number(94, 1):
            parts.append("fix >5 s old")
        speed, course = number(79, 6), number(85, 9)
        if speed != 63:
            parts.append("%d%s kn" % (speed, "+" if speed == 62 else ""))
        if course < 360:
            parts.append("COG %d deg" % course)
    else:
        return None
    return "  ".join(filter(None, parts))
