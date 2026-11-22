# SPDX-License-Identifier: GPL-3.0-or-later
"""The badge link, version 1: messages between hog and the Badger 2040 W app.

One TCP connection per badge. A message is

    "HG"  type  flags  length (32 bits)  payload  CRC-32 of everything before it

with little-endian integers. Control payloads are JSON objects; a frame's is
binary. badger/spectrumhog.py holds the badge's side of the same format;
the tests run the two against each other.
"""
from __future__ import annotations

import json
import struct
import zlib

VERSION = 1
PORT = 47873                        # TCP for the link, UDP for finding it
MAGIC = b"HG"
DISCOVER = b"HOG?"                  # the badge's broadcast ...
ANNOUNCE = b"HOG!"                  # ... and the answer, followed by the TCP port (16 bits)
PAIRED_DISCOVER = b"HGP?"           # followed by the paired access point's UTF-8 SSID
PAIRED_ANNOUNCE = b"HGP!"           # followed by the TCP port and the same SSID
MAX_PAYLOAD = 64 * 1024

HELLO = 0x01                        # badge -> host, JSON
WELCOME = 0x02                      # host -> badge, JSON
FRAME = 0x10                        # host -> badge
SHOWN = 0x11                        # badge -> host
KEY = 0x12                          # badge -> host
CONFIG = 0x13                       # host -> badge, JSON
PING = 0x14
PONG = 0x15                         # may carry one byte: what feeds the badge, as in SHOWN
BYE = 0x16                          # badge -> host, JSON

# FRAME.mode: how the e-paper should change to the new picture
FAST, FULL, TURBO = 0, 1, 2
# FRAME.encoding
RAW, DEFLATE, UNCHANGED = 0, 1, 255
# KEY.button
BUTTON_A, BUTTON_B, BUTTON_C, BUTTON_UP, BUTTON_DOWN = 1, 2, 3, 4, 5
BUTTON_NAMES = {BUTTON_A: "A", BUTTON_B: "B", BUTTON_C: "C", BUTTON_UP: "UP", BUTTON_DOWN: "DOWN"}
# KEY.kind
PRESS, LONG, REPEAT = 1, 2, 3
# SHOWN.status
SHOWN_OK, SHOWN_BAD = 0, 1
# SHOWN.supply, a PONG's byte and HELLO's "batt": what feeds the badge.
# Below SUPPLY_USB it is the battery's voltage in steps of 20 mV.
SUPPLY_USB, SUPPLY_UNKNOWN = 254, 255
SUPPLY_STEP_V = 0.02

_HEADER = struct.Struct("<2sBBI")
_FRAME = struct.Struct("<HBBHH")    # sequence, mode, encoding, width, height
_SHOWN = struct.Struct("<HHBbB")    # sequence, milliseconds, supply, RSSI dBm, status
_KEY = struct.Struct("<BBB")        # button, kind, count


class ProtocolError(ValueError):
    """The byte stream is not this protocol; the connection cannot be resynchronised."""


def message(kind: int, payload: bytes = b"", flags: int = 0) -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ProtocolError("payload too long")
    head = _HEADER.pack(MAGIC, kind, flags, len(payload)) + payload
    return head + struct.pack("<I", zlib.crc32(head))


def json_message(kind: int, fields: dict) -> bytes:
    return message(kind, json.dumps(fields, separators=(",", ":")).encode("utf-8"))


def json_payload(payload: bytes) -> dict:
    try:
        fields = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProtocolError("malformed JSON payload") from exc
    if not isinstance(fields, dict):
        raise ProtocolError("JSON payload is not an object")
    return fields


def frame_message(sequence: int, packed: bytes, width: int, height: int, *, mode: int = FAST,
                  compress: bool = True) -> bytes:
    """A picture in the badge's own layout (badge_canvas.pack)."""
    if compress:
        # A 1 KB window is all the badge needs to allocate to inflate it.
        deflater = zlib.compressobj(9, zlib.DEFLATED, 10)
        data = deflater.compress(packed) + deflater.flush()
    else:
        data = packed
    head = _FRAME.pack(sequence & 0xFFFF, mode, DEFLATE if compress else RAW, width, height)
    return message(FRAME, head + data)


def unchanged_message(sequence: int, width: int, height: int) -> bytes:
    """Tell a badge that woke for a frame to keep the picture it shows."""
    return message(FRAME, _FRAME.pack(sequence & 0xFFFF, FAST, UNCHANGED, width, height))


def parse_frame(payload: bytes):
    """(sequence, mode, width, height, packed picture or None when unchanged)."""
    if len(payload) < _FRAME.size:
        raise ProtocolError("short frame")
    sequence, mode, encoding, width, height = _FRAME.unpack_from(payload)
    data = payload[_FRAME.size:]
    if encoding == UNCHANGED:
        return sequence, mode, width, height, None
    if encoding == DEFLATE:
        try:
            data = zlib.decompress(data)
        except zlib.error as exc:
            raise ProtocolError("frame does not inflate") from exc
    elif encoding != RAW:
        raise ProtocolError("unknown frame encoding")
    if len(data) != width * height // 8:
        raise ProtocolError("frame has the wrong size")
    return sequence, mode, width, height, data


def shown_message(sequence: int, milliseconds: int, supply: int = SUPPLY_UNKNOWN, rssi: int = 0,
                  status: int = SHOWN_OK) -> bytes:
    return message(SHOWN, _SHOWN.pack(sequence & 0xFFFF, min(65535, max(0, int(milliseconds))),
                                      min(255, max(0, int(supply))), min(127, max(-128, int(rssi))), status))


def parse_shown(payload: bytes):
    if len(payload) != _SHOWN.size:
        raise ProtocolError("malformed SHOWN")
    return _SHOWN.unpack(payload)


def supply_volts(supply):
    """The battery's voltage a supply byte stands for; None on USB power and when it is not known."""
    if type(supply) is not int or not 0 <= supply < SUPPLY_USB:
        return None
    return supply * SUPPLY_STEP_V


def key_message(button: int, kind: int = PRESS, count: int = 1) -> bytes:
    return message(KEY, _KEY.pack(button, kind, min(255, max(1, count))))


def parse_key(payload: bytes):
    if len(payload) != _KEY.size:
        raise ProtocolError("malformed KEY")
    button, kind, count = _KEY.unpack(payload)
    if button not in BUTTON_NAMES or kind not in (PRESS, LONG, REPEAT):
        raise ProtocolError("unknown button or key kind")
    return button, kind, max(1, count)


class Reader:
    """Cut a received byte stream into (type, flags, payload) messages."""

    def __init__(self):
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list:
        self._buffer += data
        messages = []
        while len(self._buffer) >= _HEADER.size:
            magic, kind, flags, length = _HEADER.unpack_from(self._buffer)
            if magic != MAGIC or length > MAX_PAYLOAD:
                raise ProtocolError("not a badge message")
            end = _HEADER.size + length
            if len(self._buffer) < end + 4:
                break
            if zlib.crc32(bytes(self._buffer[:end])) != struct.unpack_from("<I", self._buffer, end)[0]:
                raise ProtocolError("checksum mismatch")
            messages.append((kind, flags, bytes(self._buffer[_HEADER.size:end])))
            del self._buffer[:end + 4]
        return messages
