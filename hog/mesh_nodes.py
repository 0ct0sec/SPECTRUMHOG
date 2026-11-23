# SPDX-License-Identifier: GPL-3.0-or-later
"""NodeDB records and passive observations from the connected Meshtastic radio."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
import time

from .proto import clean_text

ONLINE_SECONDS = 2 * 60 * 60
# Radios without UTC sometimes put seconds since boot into epoch fields.
MIN_EPOCH = 946684800  # 2000-01-01 UTC
LABELS = {"snr": "SNR", "rssi": "RSSI", "viaMqtt": "Via MQTT", "hwModel": "Hardware",
          "airUtilTx": "TX airtime", "uptimeSeconds": "Uptime", "batteryLevel": "Battery",
          "user": "Identity", "spO2": "SpO2", "heartBpm": "Heart rate", "iaq": "IAQ",
          "sampleTime": "Sensor time"}
UNITS = {"batteryLevel": "%", "relativeHumidity": "%", "airUtilTx": "%", "channelUtilization": "%",
         "temperature": " °C", "soilTemperature": " °C", "oneWireTemperature": " °C",
         "barometricPressure": " hPa", "soilMoisture": "%", "gasResistance": " MΩ",
         "voltage": " V", "uptimeSeconds": " s", "snr": " dB", "rssi": " dBm", "altitude": " m",
         "spO2": "%", "heartBpm": " bpm", "distance": " mm", "windDirection": "°", "weight": " kg",
         "windSpeed": " m/s", "windGust": " m/s", "windLull": " m/s", "radiation": " µR/h",
         "rainfall1h": " mm", "rainfall24h": " mm", "noiseFloor": " dBm"}


def node_id(value):
    if isinstance(value, str) and re.fullmatch(r"![0-9a-fA-F]{8}", value):
        value = int(value[1:], 16)
    if type(value) is int and 0 < value < 0xffffffff:
        return "!%08x" % value


def timestamp(value, now):
    return value if type(value) in (int, float) and MIN_EPOCH <= value <= now else 0


def age_text(seconds):
    seconds = max(0, int(seconds))
    for unit, scale in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= scale:
            return "%d%s ago" % (seconds // scale, unit)
    return "%ds ago" % seconds


def field_label(key):
    return LABELS.get(key) or re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key).capitalize()


def field_value(key, value):
    if key == "sampleTime":
        if value < MIN_EPOCH:
            return "Unsynced (%d s)" % value
        return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(value))
    if key == "batteryLevel" and value == 101:
        return "External power"
    if isinstance(value, tuple):
        value = ", ".join(str(item) for item in value)
    if isinstance(value, bool):
        return "Yes" if value else "No"
    unit = " V" if key.endswith("Voltage") else UNITS.get(key, "")
    if isinstance(value, float) and unit:
        return format(value, ".5g") + unit
    return clean_text(str(value), 512) + unit


@dataclass(frozen=True)
class MeshNode:
    address: str
    last_heard: float = 0
    # New records share unchanged groups. Published snapshots are never mutated.
    groups: dict = field(default_factory=dict)

    @property
    def name(self):
        user = self.groups.get("user", {})
        for key in ("longName", "shortName"):
            if key in user and user[key][1]:
                return user[key][1]
        return self.address

    def presence(self, now, radio):
        if radio is None:
            return "Link down"
        if self.address == radio.node:
            return "Local"
        if not self.last_heard:
            return "Unknown"
        return "Online" if now - self.last_heard < ONLINE_SECONDS else "Offline"


class NodeDirectory(dict):
    def observe(self, address, heard, sections):
        if not address:
            return
        previous = self.get(address, MeshNode(address))
        groups = previous.groups.copy()
        for group, values in sections.items():
            if not isinstance(values, dict):
                continue
            fields = groups.get(group, {}).copy()
            for key, value in values.items():
                if key == "raw" or value is None or not isinstance(value, (str, int, float, list)):
                    continue
                if group == "user" and key not in ("longName", "shortName", "hwModel", "role", "isLicensed",
                                                    "isUnmessagable", "publicKey"):
                    continue
                if key not in fields or heard >= fields[key][0]:
                    if group == "user" and key == "publicKey":
                        value = "Present" if value else "Missing"
                    elif isinstance(value, str):
                        value = clean_text(value, 512)
                    elif isinstance(value, list):
                        value = tuple(value)
                    fields[key] = (heard, value)
            if fields:
                groups[group] = fields
        self[address] = MeshNode(address, max(heard, previous.last_heard), groups)

    def node_info(self, record, now):
        link = {key: record[key] for key in ("snr", "hopsAway", "channel", "viaMqtt") if key in record}
        sections = {key: value for key, value in record.items()
                    if key in ("user", "position") or key.endswith(("Metrics", "Stats"))}
        sections["link"] = link
        self.observe(node_id(record.get("num")), timestamp(record.get("lastHeard"), now), sections)

    def packet(self, address, packet, now):
        decoded = packet.get("decoded", {})
        telemetry = decoded.get("telemetry", {})
        sections = {key: value for key, value in telemetry.items() if isinstance(value, dict)}
        # A sensor clock can disagree with the receiver by hours. Retain its
        # sample time, but order updates using the receiving radio's clock.
        if telemetry.get("time"):
            sections = {key: {**value, "sampleTime": telemetry["time"]} for key, value in sections.items()}
        sections.update({key: decoded[key] for key in ("user", "position") if key in decoded})
        link = {"channel": packet.get("channel", 0), "viaMqtt": packet.get("viaMqtt", False)}
        for key, label in (("rxSnr", "snr"), ("rxRssi", "rssi"), ("hopLimit", "hopLimit"),
                           ("hopStart", "hopStart"), ("transportMechanism", "transportMechanism")):
            if key in packet:
                link[label] = packet[key]
        if packet.get("hopStart", 0) > 0 and packet["hopStart"] >= packet.get("hopLimit", 0):
            link["hopsAway"] = packet["hopStart"] - packet.get("hopLimit", 0)
        sections["link"] = link
        heard = timestamp(packet.get("rxTime"), now) or now
        self.observe(address, heard, sections)
