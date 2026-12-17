# SPDX-License-Identifier: GPL-3.0-or-later
"""VHF channel assignments from structured CPDLC uplinks in dumpvdl2 JSON."""
from __future__ import annotations

from dataclasses import dataclass
import time

from . import aircraft


@dataclass(frozen=True)
class ListenTarget:
    """The channel shown in telemetry belongs to one aircraft on one stream."""
    address: str
    channel: float
    session: float

    @property
    def carrier(self):
        return carrier_mhz(self.channel)

    def live_carrier(self, state):
        snapshot = state.aircraft_snapshot
        now = time.monotonic()
        if (state.mode != "ADSB" or state.aircraft_source != "vdl2" or not state.connected
                or state.paused or state.aircraft_error or state.aircraft_listen
                or not aircraft.source_is_fresh(snapshot, now) or snapshot.source != "vdl2"
                or snapshot.decoder_started_at != self.session):
            return None
        row = next((r for r in snapshot.aircraft if r["hex"] == self.address), None)
        if row is None or row.get("_retained") or row.get("voice_channel") != self.channel:
            return None
        remaining = aircraft.AIRCRAFT_TTL - (now - snapshot.updated_at)
        if all(aircraft.number(row.get(k)) and 0 <= row[k] <= remaining for k in ("seen", "seen_voice")):
            return self.carrier
        return None


def carrier_mhz(channel_mhz):
    """ICAO channel designator to AM carrier, rounded to the AIO's 1 Hz step."""
    from . import airband  # Keep the CLI's source list independent of the DSP stack.

    if not aircraft.number(channel_mhz) or not airband.MIN_MHZ <= channel_mhz <= airband.MAX_MHZ:
        return None
    khz = round(channel_mhz * 1000)
    if khz / 1000 != channel_mhz:
        return None
    # EUROCONTROL 8.33 kHz VCS User Handbook, Annex C. In each 25 kHz
    # group the wide channel and first narrow channel share a carrier.
    group, offset = divmod(khz, 25)
    step = {0: 0, 5: 0, 10: 1, 15: 2}.get(offset)
    if step is None:
        return None
    return round(group * airband.CHANNEL_MHZ + step / airband.GRID_PER_MHZ, 6)


def _decoded(layer):
    # An unsegmented CLNP packet may have no reassembly status or "unknown".
    return layer["err"] is False and layer.get("reasm_status", "unknown") in (
        "complete", "skipped", "unknown")


def _atn_frequency(x25):
    clnp = x25["clnp"]
    transport = clnp["cotp"]
    packets = transport["pdu_list"]
    if (not _decoded(x25) or not _decoded(clnp) or not packets
            or not all(_decoded(pdu) for pdu in packets)):
        return None
    # Optional session and association wrappers. Never descend into error
    # reports, which can include a copy of the original message.
    for wrapper in ("x225_spdu", "x227_apdu"):
        if wrapper in transport:
            transport = transport[wrapper]
    cpdlc = transport["cpdlc"]
    if cpdlc.get("err", False) is not False:
        return None
    elements = cpdlc["atc_uplink_message"]["msg_data"]["msg_elements"]
    if not _single_instruction(elements[1:], "msg_element"):
        return None
    element = elements[0]["msg_element"]
    if element["choice"] not in ("uM117UnitNameFrequency", "uM120UnitNameFrequency", "uM117R", "uM120R"):
        return None
    frequency = element["data"]["unit_name_frequency"]["frequency"]
    return frequency["data"]["vhf"] if frequency["choice"] == "vhf" else None


def _fans_frequency(acars):
    arinc = acars["arinc622"]
    cpdlc = arinc["cpdlc"]
    if (acars["err"] is not False or acars["crc_ok"] is not True or acars["more"] is not False
            or acars["reassembly"] not in ("complete", "skipped")
            or arinc["msg_type"] != "fans1a_cpdlc_msg" or arinc["crc_ok"] is not True
            or cpdlc["err"] is not False):
        return None
    # The AVLC destination identifies the aircraft. If the two enclosed
    # registrations disagree, discard the instruction instead of guessing.
    if "air_addr" in arinc and "reg" in acars:
        if arinc["air_addr"].strip().lstrip(".") != acars["reg"].strip().lstrip("."):
            return None
    message = cpdlc["atc_uplink_msg"]
    if not _single_instruction(message.get("atc_uplink_msg_element_id_seq", []), "atc_uplink_msg_element_id"):
        return None
    element = message["atc_uplink_msg_element_id"]
    if element["choice"] not in ("uM117ICAOunitnameFrequency", "uM120ICAOunitnameFrequency"):
        return None
    frequency = element["data"]["icao_unit_name_freq"]["freq"]
    return frequency["data"]["vhf"] if frequency["choice"] == "frequencyvhf" else None


def _single_instruction(rest, key):
    # CONTACT / MONITOR may be followed by END SERVICE (UM161). Reject
    # compound instructions, including any qualifications in free text.
    return rest == [] or (len(rest) == 1 and rest[0][key]["choice"] == "uM161NULL")


def assignment(data):
    """Return (destination ICAO, reported channel) only for immediate UM117/120.

    Input is the inner vdl2 object. The receiver's freq and the aircraft's
    data channel have no bearing on the voice assignment.
    """
    try:
        frame = data["avlc"]
        dst = frame["dst"]
        address = dst["addr"]
        if (frame["src"]["type"] != "Ground station" or dst["type"] != "Aircraft"
                or frame["frame_type"] != "I" or not aircraft.valid_address(address)
                or len(address) != 6 or address.upper() in ("000000", "FFFFFF")):
            return None
        if "acars" in frame and "x25" in frame:
            return None
        freq = _fans_frequency(frame["acars"]) if "acars" in frame else _atn_frequency(frame["x25"])
        if freq and freq["unit"] == "MHz" and carrier_mhz(freq["val"]) is not None:
            return address.upper(), freq["val"]
    except (AttributeError, IndexError, KeyError, TypeError):
        pass  # Partial, malformed or unrelated decoder output.
    return None
