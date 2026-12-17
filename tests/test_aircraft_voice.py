# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic CPDLC uplinks and the independent lifetime of a voice channel."""
import json
import unittest
from unittest.mock import Mock, patch

from hog import airband, aircraft, aircraft_sources as sources, aircraft_voice as voice


# Reduced from synthetic ASN.1 elements formatted by the pinned dumpvdl2
# (ATN) and libacars (FANS) builds. No station database or live RF needed.
def atn_uplink(address="abc123", channel=127.835, choice="uM117UnitNameFrequency"):
    frequency = {"choice": "vhf", "data": {"vhf": {"val": channel, "unit": "MHz"}}}
    unit = {"unit_name": {"facility_designation": "ZZZZ"}, "frequency": frequency}
    element = {"choice": choice, "data": {"unit_name_frequency": unit}}
    message = {"msg_data": {"msg_elements": [{"msg_element": element}]}}
    cotp = {"pdu_list": [{"err": False, "reasm_status": "skipped"}],
            "cpdlc": {"atc_uplink_message": message}}
    return {"freq": 136975000, "avlc": {"frame_type": "I", "src": {"type": "Ground station"},
            "dst": {"type": "Aircraft", "addr": address},
            "x25": {"err": False, "clnp": {"err": False, "cotp": cotp}}}}


def fans_uplink():
    frequency = {"choice": "frequencyvhf", "data": {"vhf": {"val": 126.525, "unit": "MHz"}}}
    unit = {"icao_unit_name": {"icao_facility_function": "center"}, "freq": frequency}
    element = {"choice": "uM120ICAOunitnameFrequency", "data": {"icao_unit_name_freq": unit}}
    message = {"atc_uplink_msg_element_id": element}
    arinc = {"msg_type": "fans1a_cpdlc_msg", "crc_ok": True, "air_addr": ".SP-XYZ",
             "cpdlc": {"err": False, "atc_uplink_msg": message}}
    acars = {"err": False, "crc_ok": True, "more": False, "reassembly": "skipped", "reg": ".SP-XYZ",
             "msg_text": "private", "arinc622": arinc}
    return {"freq": 136975000, "avlc": {"frame_type": "I", "src": {"type": "Ground station"},
            "dst": {"type": "Aircraft", "addr": "ABC123"}, "acars": acars}}


class AssignmentTests(unittest.TestCase):
    def test_channel_designators_match_wide_and_narrow_carrier_grid(self):
        for channel, carrier in ((118, 118), (118.005, 118), (118.010, 118.008333),
                                 (118.015, 118.016667), (126.525, 126.525), (127.835, 127.833333),
                                 (127.840, 127.841667), (136.975, 136.975)):
            self.assertEqual(voice.carrier_mhz(channel), carrier)
            self.assertIn(carrier, airband.channels())
        for invalid in (None, True, "126.525", 117.975, 118.020, 118.008333, 136.980, 127835000,
                        float("inf"), float("nan"), 10 ** 400):
            self.assertIsNone(voice.carrier_mhz(invalid))
            self.assertIsNone(voice.assignment(atn_uplink(channel=invalid)))

    def test_atn_immediate_assignments_only(self):
        for choice in ("uM117UnitNameFrequency", "uM120UnitNameFrequency", "uM117R", "uM120R"):
            self.assertEqual(voice.assignment(atn_uplink(choice=choice)), ("ABC123", 127.835))
        data = atn_uplink()
        cotp = data["avlc"]["x25"]["clnp"]["cotp"]
        cotp["x225_spdu"] = {"x227_apdu": {"cpdlc": cotp.pop("cpdlc")}}
        self.assertEqual(voice.assignment(data), ("ABC123", 127.835))
        for choice in ("uM118PositionUnitNameFrequency", "uM119R", "uM121R", "uM122R",
                       "uM294", "uM169FreeText", "dM21Frequency", "CONTACT 118.000"):
            self.assertIsNone(voice.assignment(atn_uplink(choice=choice)))

    def test_direction_address_and_unambiguous_decoding(self):
        for addr in ("", "ABC12", "~ABC123", "FFFFFF", "000000", "GHIJKL", None):
            self.assertIsNone(voice.assignment(atn_uplink(address=addr)))
        for invalid in (None, [], {}, {"avlc": None}, {"avlc": {"dst": []}}):
            self.assertIsNone(voice.assignment(invalid))
        data = atn_uplink()
        frame = data["avlc"]
        x25 = frame["x25"]
        clnp = x25["clnp"]
        cotp = clnp["cotp"]
        elements = cotp["cpdlc"]["atc_uplink_message"]["msg_data"]["msg_elements"]
        freq = elements[0]["msg_element"]["data"]["unit_name_frequency"]["frequency"]
        for layer, key, value in ((frame["src"], "type", "Aircraft"), (frame["dst"], "type", "All stations"),
                                  (x25, "err", True), (clnp, "err", True), (cotp["pdu_list"][0], "err", True),
                                  (cotp["pdu_list"][0], "reasm_status", "in progress"), (cotp, "pdu_list", []),
                                  (freq, "choice", "hf"), (freq["data"]["vhf"], "unit", "kHz"),
                                  (freq, "data", {}), (frame, "acars", {})):
            with self.subTest(key=key, value=value), patch.dict(layer, {key: value}):
                self.assertIsNone(voice.assignment(data))
        elements.append({"msg_element": {"choice": "uM161NULL"}})
        self.assertEqual(voice.assignment(data), ("ABC123", 127.835))
        elements[1] = elements[0]
        self.assertIsNone(voice.assignment(data))

    def test_fans_requires_both_checksums_and_valid_uplink(self):
        data = fans_uplink()
        self.assertEqual(voice.assignment(data), ("ABC123", 126.525))
        acars = data["avlc"]["acars"]
        arinc = acars["arinc622"]
        for layer, key, value in ((acars, "crc_ok", False), (acars, "more", True), (acars, "err", True),
                                  (acars, "reg", ".SP-ABC"), (acars, "reassembly", "in progress"),
                                  (arinc, "crc_ok", False), (arinc, "msg_type", "adsc_msg"),
                                  (arinc["cpdlc"], "err", True), (arinc["cpdlc"], "atc_uplink_msg", {})):
            with self.subTest(key=key, value=value), patch.dict(layer, {key: value}):
                self.assertIsNone(voice.assignment(data))


class DecoderAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("time.monotonic", return_value=10))
        self.enterContext(patch.object(sources, "executable", return_value="dumpvdl2"))
        self.decoder = sources.TrafficDecoder("vdl2")
        self.decoder.command()
        self.decoder._check_running = Mock()
        self.decoder._clock_origin = (10, 1000)
        self.decoder._started_at = 10

    def receive(self, data):
        self.decoder.consume(json.dumps({"vdl2": data}).encode())

    def downlink(self, address="ABC123"):
        self.receive({"freq": 136725000, "avlc": {"src": {"type": "Aircraft", "addr": address}}})

    def test_uplink_before_downlink_cannot_create_or_count_a_contact(self):
        self.receive(fans_uplink())
        snapshot = self.decoder.snapshot()
        self.assertEqual((snapshot.aircraft, snapshot.messages), ((), 0))
        self.clock.return_value = 15
        self.downlink("ABC124")
        self.downlink()
        snapshot = self.decoder.snapshot()
        self.assertEqual(snapshot.messages, 2)
        other, matched = snapshot.aircraft
        self.assertNotIn("voice_channel", other)
        self.assertEqual(matched, dict(hex="ABC123", type="vdl2", messages=1, seen=0, channel=136.725,
                                       voice_channel=126.525, seen_voice=5))
        self.assertNotIn("private", repr(snapshot))

    def test_uplink_after_downlink_does_not_refresh_contact_or_message_count(self):
        self.downlink()
        self.clock.return_value = 20
        self.receive(atn_uplink())
        row, = self.decoder.snapshot().aircraft
        self.assertEqual((row["voice_channel"], row["seen_voice"], row["seen"]), (127.835, 0, 10))
        self.clock.return_value = 10 + aircraft.AIRCRAFT_TTL + 1
        self.receive(fans_uplink())
        snapshot = self.decoder.snapshot()
        self.assertEqual((snapshot.aircraft, snapshot.messages), ((), 1))

    def test_assignment_expires_independently_and_resets_with_stream(self):
        self.receive(atn_uplink())
        self.clock.return_value = 10 + aircraft.AIRCRAFT_TTL + 1
        self.downlink()
        row, = self.decoder.snapshot().aircraft
        self.assertFalse({"voice_channel", "seen_voice"} & row.keys())
        self.receive(fans_uplink())
        self.receive(atn_uplink(channel=123.025))
        self.clock.return_value += 1
        row, = self.decoder.snapshot().aircraft
        self.assertEqual((row["voice_channel"], row["seen_voice"]), (123.025, 1))
        self.decoder.command()
        self.downlink()
        row, = self.decoder.snapshot().aircraft
        self.assertNotIn("voice_channel", row)

    def test_reassignment_invalidates_half_second_cache_for_known_aircraft(self):
        self.downlink()
        self.receive(atn_uplink())
        first = self.decoder.snapshot()
        self.clock.return_value += 0.25
        self.receive(fans_uplink())
        current = self.decoder.snapshot()
        self.assertEqual(first.aircraft[0]["voice_channel"], 127.835)
        self.assertEqual(current.aircraft[0]["voice_channel"], 126.525)
        self.assertEqual((current.messages, current.aircraft[0]["seen"]), (1, 0.25))
