# SPDX-License-Identifier: GPL-3.0-or-later
"""ELRS bench-link presentation; received evidence is never flight permission."""
from __future__ import annotations

import textwrap

from .proto import clean_text


def reading(telemetry, key, unit="", decimals=1):
    sample = telemetry.get(key)
    if sample is None:
        return "not received"
    value = sample["value"]
    text = ("unknown" if value is None else "%.*f" % (decimals, value) if isinstance(value, (int, float))
            else clean_text(str(value), 80))
    if unit and value is not None:
        text += " " + unit
    age = sample.get("age_s")
    age_text = "%.1fs" % age if age is not None else "age unknown"
    return "%s [%s%s]" % (text, "STALE " if sample["stale"] else "", age_text)


def lines(snapshot, width):
    """Wrap at the overlay's body width, including untrusted serial strings."""
    status = snapshot["status"]
    configured = bool(snapshot.get("port"))
    state = {"unconfigured": "NO TRANSMITTER CONFIGURED", "disconnected": "DISCONNECTED",
             "connecting": "CONNECTING", "connected": "SERIAL OPEN", "error": "LINK ERROR"}.get(
                 status, "UNKNOWN LINK STATE")
    result = [state, "Auto takeoff / land: unavailable on stock Air65 II."]
    detail = clean_text(snapshot.get("detail", ""), 300)
    if detail:
        result.append(detail)
    if not configured:
        result += ["Need a 2.4 GHz ELRS TX and compatible bidirectional CRSF USB bridge.",
                   "Current AIO/C5/AC1200 paths cannot transmit ELRS.",
                   "Configure: --elrs-port PATH [--elrs-baud 400000]",
                   "A module's USB socket alone may only support flashing."]
    else:
        result += ["Port: %s / %d baud" % (clean_text(snapshot["port"], 200), snapshot["baudrate"]),
                   "CRSF RX %d / TX %d / bad CRC %d" % (
                       snapshot["frames_rx"], snapshot["frames_tx"], snapshot["crc_errors"])]
    bench = ["", "BENCH OUTPUT ONLY",
             "Props OFF. Verify AETR and AUX1 ARM-high before connecting.",
             "c sends neutral sticks, minimum throttle and AUX1 low at 50 Hz.",
             "No arm or flight control. AUX1 low is a command, not measured motor state.",
             "b requests TX bind; first put your receiver in bind mode.",
             "A bind request does not confirm a paired drone.",
             "Closing this panel keeps the link. d disconnects; app exit closes it."]
    show_data_first = status == "connected" or bool(snapshot["telemetry"])
    if not show_data_first:
        result += bench
    else:
        result += ["BENCH: minimum throttle / AUX1 low. d disconnects."]
    if snapshot.get("bind_requested"):
        result += ["", "Bind requested; pairing is not confirmed."]
    result += ["", "RECEIVED TELEMETRY",
               "Link stats: %s / FC data: %s" % (
                   "fresh" if snapshot["link_fresh"] else "absent or stale",
                   "fresh" if snapshot["flight_fresh"] else "absent or stale"),
               "Fresh data does not verify drone identity or readiness to fly."]
    telemetry = snapshot["telemetry"]
    for label, key, unit, decimals in (
            ("Battery", "battery_voltage_v", "V", 2),
            ("Current", "battery_current_a", "A", 1),
            ("Used", "battery_used_mah", "mAh", 0),
            ("Remaining", "battery_remaining_pct", "%", 0),
            ("Uplink LQ", "uplink_lq_pct", "%", 0),
            ("Uplink RSSI 1", "uplink_rssi1_dbm", "dBm", 0),
            ("Uplink RSSI 2", "uplink_rssi2_dbm", "dBm", 0),
            ("Uplink SNR", "uplink_snr_db", "dB", 0),
            ("Downlink LQ", "downlink_lq_pct", "%", 0),
            ("Downlink RSSI", "downlink_rssi_dbm", "dBm", 0),
            ("Downlink SNR", "downlink_snr_db", "dB", 0),
            ("TX power", "tx_power_mw", "mW", 0),
            ("RF mode ID", "rf_mode", "", 0),
            ("Roll", "roll_deg", "deg", 1),
            ("Pitch", "pitch_deg", "deg", 1),
            ("Yaw", "yaw_deg", "deg", 1),
            ("Flight mode", "flight_mode", "", 0)):
        result.append(label + ": " + reading(telemetry, key, unit, decimals))
    gps_keys = ("latitude_deg", "longitude_deg", "gps_altitude_m", "satellites")
    if any(key in telemetry for key in gps_keys):
        result += ["", "GPS (if fitted)"]
        for label, key, unit, decimals in (
                ("Latitude", "latitude_deg", "deg", 7),
                ("Longitude", "longitude_deg", "deg", 7),
                ("GPS altitude", "gps_altitude_m", "m", 1),
                ("Ground speed", "ground_speed_kmh", "km/h", 1),
                ("Heading", "heading_deg", "deg", 1),
                ("Satellites", "satellites", "", 0)):
            result.append(label + ": " + reading(telemetry, key, unit, decimals))
    else:
        result += ["GPS: not received; absent on stock Air65 II."]
    if show_data_first:
        result += bench
    return [part for line in result for part in (textwrap.wrap(line, max(12, width)) or [""])]
