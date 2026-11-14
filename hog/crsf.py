# SPDX-License-Identifier: GPL-3.0-or-later
"""CRSF wire framing and received telemetry; no serial I/O or flight logic.

Wire reference: https://github.com/tbs-fpv/tbs-crsf-spec/blob/main/crsf.md
ELRS bind handling: ExpressLRS/ExpressLRS src/lib/tx-crsf/TXModuleEndpoint.cpp.
Broadcast telemetry has no origin field. ``source`` below distinguishes link
reports from flight telemetry by type; it does not authenticate an aircraft.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import struct

ADDRESS_RADIO = 0xEA
ADDRESS_MODULE = 0xEE
TYPE_GPS = 0x02
TYPE_BATTERY = 0x08
TYPE_LINK = 0x14
TYPE_CHANNELS = 0x16
TYPE_ATTITUDE = 0x1E
TYPE_FLIGHT_MODE = 0x21
TYPE_COMMAND = 0x32
CHANNEL_MIN = 172
CHANNEL_MID = 992
CHANNEL_MAX = 1811
MAX_FRAME_SIZE = 64
# The desktop bridge receives radio/module traffic, not a generic CRSF router.
SYNC_BYTES = frozenset((0x00, 0xC8, 0xEA, 0xEC, 0xEE))
POWER_MW = (0, 10, 25, 100, 500, 1000, 2000, 250, 50)


def crc8(data: bytes, polynomial: int = 0xD5) -> int:
    """MSB-first CRC, initial value zero (DVB-S2 for normal CRSF frames)."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ (polynomial if crc & 0x80 else 0)) & 0xFF
    return crc


@dataclass(frozen=True)
class Frame:
    address: int
    type: int
    payload: bytes


def encode_frame(frame_type: int, payload: bytes = b"", address: int = ADDRESS_MODULE) -> bytes:
    """Encode one complete frame. Payload includes extended addresses if needed."""
    if type(frame_type) is not int or not 0 <= frame_type <= 255:
        raise ValueError("CRSF frame type must fit one byte")
    if type(address) is not int or not 0 <= address <= 255:
        raise ValueError("CRSF address must fit one byte")
    if not isinstance(payload, (bytes, bytearray)) or len(payload) > 60:
        raise ValueError("CRSF payload must contain at most 60 bytes")
    body = bytes((frame_type,)) + payload
    return bytes((address, len(body) + 1)) + body + bytes((crc8(body),))


class Parser:
    """Incremental CRC-checked bridge parser with at most 63 retained bytes.

    A bad length or CRC advances one byte, allowing recovery after a dropped
    byte. Partial frames wait for the next feed, even when their payload happens
    to contain bytes resembling a complete frame. Recovery from a damaged long
    length therefore needs at most 64 input bytes.
    """
    def __init__(self):
        self.buffer = bytearray()
        self.crc_errors = 0
        self.discarded_bytes = 0

    def reset(self):
        self.buffer.clear()
        self.crc_errors = 0
        self.discarded_bytes = 0

    def _discard(self, count):
        del self.buffer[:count]
        self.discarded_bytes += count

    def feed(self, data: bytes) -> list[Frame]:
        frames = []
        for byte in data:
            self.buffer.append(byte)
            while len(self.buffer) >= 2:
                size = self.buffer[1] + 2
                if self.buffer[0] not in SYNC_BYTES or not 4 <= size <= MAX_FRAME_SIZE:
                    self._discard(1)
                    continue
                if len(self.buffer) < size:
                    break
                if crc8(self.buffer[2:size - 1]) != self.buffer[size - 1]:
                    self.crc_errors += 1
                    self._discard(1)
                    continue
                frames.append(Frame(self.buffer[0], self.buffer[2], bytes(self.buffer[3:size - 1])))
                del self.buffer[:size]
        return frames


def safe_channels() -> tuple[int, ...]:
    """AETR channels: neutral axes, minimum throttle and every auxiliary low.

    This requests disarm only when the FC uses the expected AUX1-high arming
    configuration. It is not evidence of the FC's actual arm state.
    """
    return (CHANNEL_MID, CHANNEL_MID, CHANNEL_MIN, CHANNEL_MID) + (CHANNEL_MIN,) * 12


def channels_frame(channels=None, *, address=ADDRESS_MODULE) -> bytes:
    """Pack sixteen channels; callers choose a trainer destination explicitly."""
    channels = tuple(safe_channels() if channels is None else channels)
    if len(channels) != 16 or any(type(value) is not int or not 0 <= value <= 2047 for value in channels):
        raise ValueError("CRSF needs 16 integer channel values from 0 to 2047")
    packed = sum(value << (11 * index) for index, value in enumerate(channels))
    return encode_frame(TYPE_CHANNELS, packed.to_bytes(22, "little"), address=address)


def unpack_channels(payload: bytes) -> tuple[int, ...]:
    if len(payload) < 22:
        raise ValueError("CRSF channels need 22 packed bytes")
    packed = int.from_bytes(payload[:22], "little")
    return tuple((packed >> (11 * index)) & 0x7FF for index in range(16))


def bind_frame() -> bytes:
    """Request transmitter bind mode (ELRS 3.4+); not a bind acknowledgement.

    Direct command 0x10/0x01 has a second CRC with polynomial 0xBA over type,
    destination, origin and command bytes, inside the normal frame CRC.
    """
    payload = bytes((ADDRESS_MODULE, ADDRESS_RADIO, 0x10, 0x01))
    payload += bytes((crc8(bytes((TYPE_COMMAND,)) + payload, 0xBA),))
    return encode_frame(TYPE_COMMAND, payload)


def _decode(frame: Frame):
    p = frame.payload
    if frame.type == TYPE_BATTERY and len(p) >= 8:
        voltage, current = struct.unpack_from(">hh", p)
        if voltage < 0 or p[7] > 100:
            return None
        # Additional battery IDs cannot overwrite the primary flight battery.
        if len(p) >= 9 and p[8] != 0:
            return None
        return "flight", {"battery_voltage_v": voltage / 10, "battery_current_a": current / 10,
                          "battery_used_mah": int.from_bytes(p[4:7], "big"),
                          "battery_remaining_pct": p[7]}
    if frame.type == TYPE_GPS and len(p) >= 15:
        lat, lon, speed, heading, altitude, sats = struct.unpack_from(">iiHHHB", p)
        if abs(lat) > 900_000_000 or abs(lon) > 1_800_000_000 or heading > 36000:
            return None
        return "flight", {"latitude_deg": lat / 1e7, "longitude_deg": lon / 1e7,
                          "ground_speed_kmh": speed / 10, "heading_deg": heading / 100,
                          "gps_altitude_m": altitude - 1000, "satellites": sats}
    if frame.type == TYPE_ATTITUDE and len(p) >= 6:
        pitch, roll, yaw = struct.unpack_from(">hhh", p)
        if any(abs(value) > 31416 for value in (pitch, roll, yaw)):
            return None
        return "flight", {"pitch_deg": math.degrees(pitch / 10000),
                          "roll_deg": math.degrees(roll / 10000), "yaw_deg": math.degrees(yaw / 10000)}
    if frame.type == TYPE_FLIGHT_MODE and b"\0" in p:
        raw = p.split(b"\0", 1)[0]
        if not raw:
            return None
        # Only printable ASCII reaches terminal copy; mode text is never an arm ACK.
        return "flight", {"flight_mode": "".join(chr(ch) if 32 <= ch <= 126 else "?" for ch in raw)}
    if frame.type == TYPE_LINK and len(p) >= 10:
        rssi1, rssi2, lq, snr, antenna, mode, power, down_rssi, down_lq, down_snr = struct.unpack_from(">BBBbBBBBBb", p)
        if lq > 100 or down_lq > 100:
            return None
        return "link", {"uplink_rssi1_dbm": -rssi1, "uplink_rssi2_dbm": -rssi2,
                        "uplink_lq_pct": lq, "uplink_snr_db": snr, "active_antenna": antenna,
                        "rf_mode": mode, "tx_power_mw": POWER_MW[power] if power < len(POWER_MW) else None,
                        "downlink_rssi_dbm": -down_rssi, "downlink_lq_pct": down_lq,
                        "downlink_snr_db": down_snr}
    return None


class Telemetry:
    """Latest values with independent monotonic arrival times for every field.

    Feed only validated frames from Parser. Link reports can repeat without
    fresh flight-controller data, so they never refresh ``last_flight_at``.
    Fresh receipt also does not prove the sensor sampled at that instant.
    """
    def __init__(self):
        self.values = {}
        self.timestamps = {}
        self.sources = {}
        self.last_link_at = None
        self.last_flight_at = None

    def update(self, frame: Frame, now: float) -> bool:
        if not math.isfinite(now) or now < 0:
            raise ValueError("telemetry timestamp must be finite and non-negative")
        decoded = _decode(frame)
        if decoded is None:
            return False
        source, fields = decoded
        previous = self.last_link_at if source == "link" else self.last_flight_at
        if previous is not None and now < previous:
            return False
        if source == "link":
            self.last_link_at = now
        else:
            self.last_flight_at = now
        for name, value in fields.items():
            self.values[name] = value
            self.timestamps[name] = now
            self.sources[name] = source
        return True

    def snapshot(self, now: float, stale_after: float = 3.0) -> dict:
        if not math.isfinite(now) or not math.isfinite(stale_after) or stale_after <= 0:
            raise ValueError("telemetry age needs a finite time and positive timeout")
        return {name: {"value": value, "age_s": max(0.0, now - self.timestamps[name]),
                       "stale": now < self.timestamps[name] or now - self.timestamps[name] >= stale_after,
                       "source": self.sources[name]}
                for name, value in self.values.items()}
