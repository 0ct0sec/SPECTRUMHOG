# SPDX-License-Identifier: GPL-3.0-or-later
"""Read only instrument state. No payload, identifier or path goes into a line."""
from typing import NamedTuple

from . import aircraft, packet_radio, tetra


class Reading(NamedTuple):
    caption: str
    routine: str
    mood: str
    topic: str
    value: float | None = None


def fault(s):
    """Keep automatic visits clear of the same faults manual care reports."""
    mode = s.mode
    host_ble = mode == "BLE" and s.profile.key in ("ac1200", "mediatek")
    if host_ble and s.bt_status.get("error"):
        return Reading("BLE error", "Glitch", "Sad", "ble_error")
    if not s.connected and not (host_ble and s.bt_status.get("running")):
        return Reading("OFFLINE", "Sulk", "Sad", "offline")
    if (s.error or (mode == "DATA" and s.data_error) or (mode == "ADSB" and s.aircraft_error)
            or (mode == "TETRA" and (s.tetra_error or s.tetra_audio_error))):
        return Reading("Receiver error", "Glitch", "Sad", "error")


def reaction(s, now, signals, replay, battery, saved=False):
    """Choose a topic under the receiver lock. Write the line after releasing it."""
    problem = fault(s)
    if problem:
        return problem
    mode = s.mode
    if mode == "LIVE" and s.trigger_db is not None:
        if s.paused:
            return Reading(f"Latched {s.trigger_db:+d} dB", "AlertNear", "Excited", "latched")
        return Reading(f"Armed {s.trigger_db:+d} dB", "Stare", "Working", "armed")
    if mode == "ADSB" and replay:
        return Reading("Aircraft replay", "Far", "Content", "replay")
    if s.paused:
        return Reading(mode + " paused", "Doze", "Sleepy", "paused")
    if saved:
        if s.last_capture.lower().endswith(".wav"):
            return Reading("WAV saved", "Paperwork", "Happy", "wav")
        return Reading("I/Q saved", "Paperwork", "Happy", "iq")
    if s.audio_record:
        return Reading("WAV armed", "Paperwork", "Working", "record")
    if battery.status == "Discharging" and battery.capacity is not None and battery.capacity <= 15:
        return Reading(f"Battery {battery.capacity}%", "Yawn", "Weary", "battery")
    if mode == "DATA":
        proto = packet_radio.protocol(s.centre_mhz) or "DATA"
        if not s.data_count:
            return Reading(proto, "Listen", "Working", "waiting")
        return Reading(f"{proto} x{s.data_count}", "Cheer", "Excited", proto, s.data_count)
    if mode == "TETRA":
        snap = s.tetra_snapshot
        if snap and snap.sync and snap.received_at and 0 <= now - snap.received_at <= tetra.SOURCE_TTL:
            if snap.slot and snap.encrypted is False:
                return Reading("Clear slot %d" % snap.slot, "Listen", "Happy", "clear")
            if any(flag is True for flag in snap.slot_encryption):
                return Reading("Encrypted slot", "Shake", "Working", "encrypted")
            return Reading("TETRA sync", "Alert", "Happy", "sync")
        return Reading("TETRA", "Listen", "Working", "no_sync")
    if mode == "ADSB":
        if s.aircraft_listen:
            return Reading(f"{s.aircraft_comms_mhz:g} MHz", "Listen", "Working", "airband")
        snap = s.aircraft_snapshot
        if aircraft.source_is_fresh(snap, now) and snap.received_at:
            elapsed = now - snap.updated_at
            ages = (row.get("seen") for row in snap.aircraft)
            count = sum(aircraft.number(age) and 0 <= age + elapsed <= aircraft.AIRCRAFT_TTL for age in ages)
            if count:
                return Reading(f"Contacts {count}", "Stargaze", "Excited", "traffic", count)
        if s.aircraft_dwell_s:
            return Reading(f"{s.aircraft_dwell_s} s dwell", "Look", "Working", "scan")
        return Reading("Aircraft", "Stargaze", "Working", "sky")
    if mode == "BLE":
        count = s.bt_packets if s.profile.key in ("ac1200", "mediatek") else s.ble_packets
        if count:
            return Reading(f"BLE x{count}", "AlertFaint", "Happy", "ble", count)
        return Reading("BLE", "Listen", "Working", "ble_wait")
    if mode == "WIFI":
        if s.survey_running:
            return Reading("Wi-Fi survey", "Stroll", "Working", "survey")
        if s.aps:
            return Reading(f"Wi-Fi rows {len(s.aps)}", "Paperwork", "Happy", "wifi")
        return Reading("Wi-Fi", "Sniff", "Working", "wifi_empty")
    if mode == "FM":
        if s.fm_seeking:
            return Reading("FM seek", "Stroll", "Working", "seek")
        if s.fm_muted:
            return Reading("FM muted", "Doze", "Sleepy", "mute")
        if s.fm_rds and s.fm_rds.ps:
            return Reading("RDS name", "Cheer", "Happy", "rds")
        return Reading(f"FM {s.centre_mhz:g} MHz", "Listen", "Happy", "fm", s.centre_mhz)
    if mode in ("AM", "NFM", "LSB", "USB", "CW"):
        if mode == "NFM" and s.voice_tone_hz and s.voice_squelch_open:
            return Reading(f"{s.voice_tone_hz:g} Hz", "Alert", "Happy", "tone")
        if mode == "CW":
            return Reading("CW", "Transmit", "Working", "cw")
        if mode in ("LSB", "USB"):
            return Reading(mode, "Listen", "Working", "sideband")
        if s.voice_squelch_open:
            return Reading(mode + " open", "Alert", "Excited", "open")
        return Reading(mode + " closed", "Listen", "Working", "closed")
    if s.lora.get("chirps"):
        return Reading("LoRa chirps", "AlertFaint", "Working", "chirps")
    if signals:
        peak = max(signals, key=lambda p: p.level_db)
        if peak.edge_clipped:
            return Reading("Edge of span", "Lurk", "Working", "edge")
        return Reading(f"{peak.mhz:.3f} MHz", "AlertNear", "Excited", "peak", peak.mhz)
    if mode == "PANO":
        return Reading("Panorama", "Look", "Working", "pano")
    return Reading(mode, "Sniff", "Working", "quiet")


# Only react to transitions we actually observed. A saved reading is a short
# caption and a topic in RAM, never the State or a reference to the receiver.
FOLLOW_UP = {
    ("armed", "latched"): "caught",
    ("offline", "peak"): "back",
    ("offline", "quiet"): "back",
    ("offline", "pano"): "back",
    ("seek", "fm"): "landed",
    ("fm", "rds"): "named",
    ("seek", "rds"): "named",
    ("mute", "fm"): "unmuted",
    ("mute", "rds"): "unmuted",
    ("closed", "open"): "opened",
    ("open", "closed"): "shut",
    ("tone", "closed"): "shut",
    ("no_sync", "sync"): "locked",
    ("sync", "no_sync"): "lost_sync",
    ("sky", "traffic"): "arrival",
    ("replay", "traffic"): "live_again",
    ("ble_wait", "ble"): "ad",
    ("quiet", "peak"): "found_peak",
    ("pano", "peak"): "found_peak",
    ("peak", "quiet"): "gone_peak",
    ("survey", "wifi"): "survey_done",
    ("waiting", "APRS"): "first_report",
    ("waiting", "AIS"): "first_report",
    ("waiting", "Sensors"): "first_report",
}


def follow_up(old, new):
    """Compare two snapshots, never infer a transmitter's identity or motion."""
    if old is None:
        return new.topic
    if old.topic != new.topic:
        return FOLLOW_UP.get((old.topic, new.topic), new.topic)
    if new.value is None or old.value == new.value:
        return new.topic
    if new.topic == "peak":
        # Ignore small changes in the loudest bin.
        return "new_peak" if abs(new.value - old.value) >= .5 else "peak"
    if new.topic == "fm":
        return "retuned"
    if new.value > old.value:
        return "more"
    return "fewer" if new.topic == "traffic" else new.topic
