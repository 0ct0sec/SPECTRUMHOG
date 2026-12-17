# SPDX-License-Identifier: GPL-3.0-or-later
"""Sight gags for the receiver. Never quote a payload, identifier or path."""
from . import aircraft, packet_radio, tetra


def reaction(s, now, signals, replay, battery, saved=False):
    """Return a caption, opening routine, resting expression and lines to rotate."""
    mode = s.mode
    host_ble = mode == "BLE" and s.profile.key in ("ac1200", "mediatek")
    if host_ble and s.bt_status.get("error"):
        return ("BLE error", "Glitch", "Sad", "Bluetooth has asked to be left alone.")
    if not s.connected and not (host_ble and s.bt_status.get("running")):
        return ("OFFLINE", "Sulk", "Sad", "The cable marked GOOD has requested a second opinion.",
                "We have lost contact with the bit that makes contact.")
    if s.error or (mode == "DATA" and s.data_error) or (mode == "ADSB" and s.aircraft_error) or (
            mode == "TETRA" and s.tetra_error):
        return ("Receiver error", "Glitch", "Sad", "My snout points to the error. That's all I've got.",
                "We have a procedure for this. Where's the log?")
    if mode == "LIVE" and s.trigger_db is not None:
        if s.paused:
            return (f"Latched {s.trigger_db:+d} dB", "AlertNear", "Excited",
                    "Holy shit. We stopped it before it became a story.",
                    "Got the burst. Cancel the artist's impression.")
        return (f"Armed {s.trigger_db:+d} dB", "Stare", "Working", "Single shot. I've been told not to sneeze.",
                "We'll catch it the second we go for a piss.")
    if mode == "ADSB" and replay:
        return ("Aircraft replay", "Far", "Content", "Same flight. We've waved twice.",
                "They've put me in charge of the past.")
    if s.paused:
        return (mode + " paused", "Doze", "Sleepy", "Rock solid. We should pause all our measurements.",
                "Best stability we've ever had. Put that in the specs.")
    if saved:
        if s.last_capture.lower().endswith(".wav"):
            return ("WAV saved", "Paperwork", "Happy", "We can listen to it twice and disagree with ourselves.")
        return ("I/Q saved", "Paperwork", "Happy", "Got it in writing. Very complex handwriting.")
    if s.audio_record:
        return ("WAV armed", "Paperwork", "Working", "I was going to say something. It's on the record now.")
    if battery.status == "Discharging" and battery.capacity is not None and battery.capacity <= 15:
        return (f"Battery {battery.capacity}%", "Yawn", "Weary", "Who's feeding the uConsole?",
                "The cable marked GOOD gets one last audition.")
    if mode == "DATA":
        proto = packet_radio.protocol(s.centre_mhz) or "DATA"
        if not s.data_count:
            return (proto, "Listen", "Working", "Nothing decoded yet. The paper log is keeping up.",
                    "I've sharpened the pencil down to the rubber.")
        return (f"{proto} x{s.data_count}", "Cheer", "Excited", {
            "AIS": "Boats. Finally a use for the waterfall.",
            "APRS": "Packet received. The pencil modem is out of a job.",
            "Sensors": "Weather by radio. We were going to open a window."
        }.get(proto, "Better handwriting than the last decoder."),
                "We got a report. I thought I was on paperwork.")
    if mode == "TETRA":
        snap = s.tetra_snapshot
        if snap and snap.sync and snap.received_at and 0 <= now - snap.received_at <= tetra.SOURCE_TTL:
            if snap.slot and snap.encrypted is False:
                return ("Clear slot %d" % snap.slot, "Listen", "Happy", "Four slots. One ear on this side. Carry on.")
            if any(flag is True for flag in snap.slot_encryption):
                return ("Encrypted slot", "Shake", "Working", "That one's staying quiet. Even I can take a hint.")
            return ("TETRA sync", "Alert", "Happy", "We agree on the time. A first for this bench.")
        return ("TETRA", "Listen", "Working", "Waiting for sync. I can do a very convincing hiss.",
                "The clock and I are seeing other people.")
    if mode == "ADSB":
        snap = s.aircraft_snapshot
        if aircraft.source_is_fresh(snap, now) and snap.received_at:
            ages = (row.get("seen") for row in snap.aircraft)
            elapsed = now - snap.updated_at
            count = sum(aircraft.number(age) and 0 <= age + elapsed <= aircraft.AIRCRAFT_TTL for age in ages)
            if count:
                return (f"Contacts {count}", "Stargaze", "Excited", "I asked for a window seat. Got a terminal.",
                        "Traffic. Still no drinks trolley.")
        return ("Aircraft", "Stargaze", "Working", "The list isn't a window. I've checked with my nose.",
                "Nothing fresh on the board. Sky still pending.")
    if mode == "BLE":
        return ble(s.bt_packets if host_ble else s.ble_packets)
    if mode == "WIFI":
        if s.survey_running:
            return ("Wi-Fi survey", "Stroll", "Working", "One lap of the block. Seated.")
        if s.aps:
            return (f"Wi-Fi rows {len(s.aps)}", "Paperwork", "Happy",
                    "Last survey. I can stare at it harder if you like.",
                    "Every row gets a name tag. Some came with their own.")
        return ("Wi-Fi", "Sniff", "Working", "Empty list. I'll hold off declaring the band vacant.",
                "The clipboard is clear. That's all we know.")
    if mode == "FM":
        if s.fm_seeking:
            return ("FM seek", "Stroll", "Working", "Finding a station. Taste costs extra.")
        if s.fm_muted:
            return ("FM muted", "Doze", "Sleepy", "Best bit of the breakfast show so far.",
                    "We finally found the volume I like the ads at.")
        if s.fm_rds and s.fm_rds.ps:
            return ("RDS name", "Cheer", "Happy", "Eight characters for a name. SGT. WAR... oh.",
                    "Station identified. Song still bloody familiar.")
        return (f"FM {s.centre_mhz:g} MHz", "Listen", "Happy", "Stereo would be handy. I've got both ears on top.",
                "I tried the request line. This end only receives.")
    if mode in ("AM", "NFM", "LSB", "USB", "CW"):
        if mode == "NFM" and s.voice_tone_hz and s.voice_squelch_open:
            return (f"{s.voice_tone_hz:g} Hz tone", "Alert", "Happy", "I know that hum. I used to sleep on the transformer.")
        if mode == "CW":
            return ("CW", "Transmit", "Working", "I can send OINK in Morse. No key. You're welcome.",
                    "Three dahs. That's my initial. I'm listening.")
        if mode in ("LSB", "USB"):
            return (mode, "Listen", "Working", "One sideband. Who's paying for the other half?",
                    "One more tweak and we'll have human voices.")
        if s.voice_squelch_open:
            return (mode + " open", "Alert", "Excited", "Squelch opened. Nobody move the bloody chair.",
                    "There it goes. I had my ear against the knob.")
        return (mode + " closed", "Listen", "Working", "Squelch shut. My end of the circuit still works.",
                "We bought a radio and paid extra for the silence.")
    if s.lora.get("chirps"):
        return ("LoRa chirps", "AlertFaint", "Working", "Heard chirps. I'll ask the other ear.")
    if signals:
        peak = max(signals, key=lambda p: p.level_db)
        if peak.edge_clipped:
            return ("Edge of span", "Lurk", "Working", "Half a peak. We've run out of ruler.")
        return (f"{peak.mhz:.3f} MHz", "AlertNear", "Excited",
                "We can now be wrong to three decimal places.",
                "We found the loud bit. The lab coat paid for itself.",
                "Lovely peak. Give it a minute before we name it after us.",
                "I marked the spot on the glass. Don't scroll.")
    return (mode, "Sniff", "Working", "I'm on the noise floor. Has anyone seen my other hoof?",
            "Still looking. I can hear the gain knob thinking.")


def ble(count):
    if count:
        return (f"BLE x{count}", "AlertFaint", "Happy", "More adverts. We should've bought the ad-free antenna.",
                "Packet count up. Head count still a terrible idea.")
    return ("BLE", "Listen", "Working", "Waiting for ads. We cancelled TV for this.",
            "The toothbrush is keeping its own counsel.")
