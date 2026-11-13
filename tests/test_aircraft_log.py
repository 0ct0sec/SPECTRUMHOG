# SPDX-License-Identifier: GPL-3.0-or-later
"""The sighting log records live observations as JSON lines and never stops hog."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from hog.aircraft_log import SightingLog
from hog.proto import HogError


def row(address, age=0.0, **fields):
    fields.update(hex=address, _age=age)
    return fields


class SightingLogTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, "sightings.jsonl")

    def records(self):
        with open(self.path, encoding="utf-8") as stream:
            return [json.loads(line) for line in stream.read().splitlines()]

    def test_records_a_sighting_when_it_leaves_the_live_list_and_the_rest_at_close(self):
        log = SightingLog(self.path).open()
        self.assertTrue(log.active)
        log.observe([row("ABC123", 2.0, flight="LOT1 ", alt_baro=3000, gs=200, lat=1, lon=1,
                         _range_nm=12.34, messages=5, squawk="1000"),
                     row("DEF456", alt_baro="ground")], wall=1_700_000_000)
        log.observe([row("ABC123", 0.0, flight="LOT1", alt_baro=35000, gs=450, _range_nm=60.0, messages=50,
                         squawk="7700", emergency="general", r="SP-LAA", t="B738", desc="Boeing 737"),
                     row("DEF456", alt_baro="ground", messages=2)], wall=1_700_000_030)
        log.observe([row("DEF456", alt_baro="ground")], wall=1_700_000_031)
        self.assertEqual((log.written, log.pending), (1, 1))
        self.assertEqual(log.status(), "Aircraft log %s: 1 written, 1 open" % self.path)
        log.close()
        self.assertEqual((log.written, log.pending, log.active), (2, 0, False))
        first, second = self.records()
        self.assertEqual(first["hex"], "ABC123")
        self.assertEqual(first["flight"], "LOT1")
        self.assertEqual(first["flights"], ["LOT1"])
        self.assertEqual(first["first_seen"], "2023-11-14T22:13:18Z")
        self.assertEqual(first["last_seen"], "2023-11-14T22:13:50Z")
        self.assertEqual(first["duration_s"], 32.0)
        self.assertEqual((first["max_alt_baro_ft"], first["min_alt_baro_ft"]), (35000, 3000))
        self.assertEqual((first["max_gs_kt"], first["messages"]), (450, 50))
        self.assertEqual((first["min_range_nm"], first["max_range_nm"]), (12.3, 60.0))
        self.assertEqual(first["squawks"], ["1000", "7700"])
        self.assertEqual(first["emergency"], ["general"])
        self.assertEqual((first["registration"], first["type"], first["description"]),
                         ("SP-LAA", "B738", "Boeing 737"))
        self.assertTrue(first["positioned"])
        self.assertFalse(first["ground"])
        self.assertEqual(second["hex"], "DEF456")
        self.assertTrue(second["ground"])
        self.assertFalse(second["positioned"])
        self.assertIsNone(second["flight"])
        self.assertEqual(second["max_alt_baro_ft"], None)
        self.assertEqual(second["messages"], 2)
        self.assertEqual(second["duration_s"], 31.0)

    def test_reception_gaps_neither_close_nor_extend_sightings(self):
        log = SightingLog(self.path).open()
        log.observe([row("ABC123", alt_baro=1000)], wall=1000)
        log.observe([], wall=1001, available=False)
        log.observe([row("ZZZZZZ")], wall=1002, available=False)
        self.assertEqual((log.written, log.pending), (0, 1))
        log.observe([row("ABC123", alt_baro=2000)], wall=1050)
        log.observe([], wall=1051)
        self.assertEqual(log.written, 1)
        record = self.records()[0]
        self.assertEqual(record["duration_s"], 50.0)
        self.assertEqual(record["max_alt_baro_ft"], 2000)
        log.close()
        self.assertEqual(len(self.records()), 1)

    def test_decoder_restarts_suspend_sightings_until_message_expiry(self):
        log = SightingLog(self.path).open()
        log.observe([row("ABC123", alt_baro=1000), row("DEF456")], wall=1000, session=1)
        # The restarted decoder's first documents list only part of the traffic.
        log.observe([], wall=1001, available=False)
        log.observe([row("DEF456")], wall=1002, session=2)
        log.observe([row("ABC123", alt_baro=2000), row("DEF456")], wall=1010, session=2)
        self.assertEqual((log.written, log.pending), (0, 2))
        # Silence past the message expiry closes a suspended sighting.
        log.observe([row("DEF456")], wall=1011, session=3)
        log.observe([row("DEF456")], wall=1010 + 61, session=3)
        self.assertEqual((log.written, log.pending), (1, 1))
        record = self.records()[0]
        self.assertEqual((record["hex"], record["duration_s"], record["max_alt_baro_ft"]), ("ABC123", 10.0, 2000))
        # An ordinary departure still closes at once.
        log.observe([], wall=1100, session=3)
        self.assertEqual((log.written, log.pending), (2, 0))
        log.close()

    def test_text_fields_are_cleaned_and_bounded(self):
        log = SightingLog(self.path).open()
        rows = [row("ABC123", flight="F%02d  " % n, squawk="%04d" % n) for n in range(12)]
        for n, item in enumerate(rows):
            log.observe([item], wall=1000 + n)
        log.observe([], wall=1100)
        record = self.records()[0]
        self.assertEqual(len(record["flights"]), 8)
        self.assertEqual(record["flights"][0], "F00")
        self.assertEqual(record["flight"], "F07")
        self.assertEqual(len(record["squawks"]), 8)
        log.close()

    def test_write_failure_disables_the_log_and_reports_once(self):
        log = SightingLog(self.path).open()
        log.observe([row("ABC123")], wall=1000)
        with patch.object(log._file, "write", side_effect=OSError("disk full")):
            log.observe([], wall=1001)
        self.assertFalse(log.active)
        self.assertIn("disk full", log.error)
        self.assertEqual(log.status(), log.error)
        log.observe([row("DEF456")], wall=1002)
        self.assertEqual(log.pending, 0)
        log.close()
        self.assertEqual(log.written, 0)
        self.assertEqual(self.records(), [])

    def test_a_clock_step_neither_splits_strands_nor_shortens_a_sighting(self):
        log = SightingLog(self.path).open()
        log.observe([row("ABC123", 1.0)], wall=1000, now=50, session=1)
        log.observe([], wall=1005, now=55, available=False)
        # The clock jumps an hour ahead during a listening gap: still one sighting.
        log.observe([], wall=4610, now=60, session=2)
        self.assertEqual((log.written, log.pending), (0, 1))
        log.observe([row("ABC123", 1.0)], wall=4612, now=62, session=2)
        # It then steps back: an unheard aircraft still closes after its expiry.
        log.observe([row("ABC123"), row("DEF456")], wall=1070, now=70, session=2)
        log.observe([], wall=1075, now=75, available=False)
        log.observe([row("ABC123")], wall=1080, now=80, session=3)
        self.assertEqual((log.written, log.pending), (0, 2))
        log.observe([row("ABC123")], wall=1135, now=135, session=3)
        self.assertEqual((log.written, log.pending), (1, 1))
        log.close()
        closed, open_at_exit = self.records()
        self.assertEqual((closed["hex"], closed["duration_s"]), ("DEF456", 0.0))
        # Durations follow elapsed time; dates follow the clock as last read.
        self.assertEqual(open_at_exit["duration_s"], 86.0)
        self.assertEqual((open_at_exit["first_seen"], open_at_exit["last_seen"]),
                         ("1970-01-01T00:17:29Z", "1970-01-01T00:18:55Z"))

    def test_a_line_torn_by_an_earlier_failure_does_not_swallow_the_next_record(self):
        with open(self.path, "w", encoding="utf-8") as stream:
            stream.write('{"hex":"AAAAAA"}\n{"hex":"BBB')
        log = SightingLog(self.path).open()
        log.observe([row("CCCCCC")], wall=1000)
        log.close()
        with open(self.path, encoding="utf-8") as stream:
            lines = stream.read().splitlines()
        self.assertEqual(lines[1], '{"hex":"BBB')
        self.assertEqual([json.loads(lines[index])["hex"] for index in (0, 2)], ["AAAAAA", "CCCCCC"])
        # An intact file gains nothing.
        log = SightingLog(self.path).open()
        log.close()
        with open(self.path, encoding="utf-8") as stream:
            self.assertEqual(stream.read().splitlines(), lines)

    def test_unopenable_paths_fail_early(self):
        with self.assertRaises(HogError):
            SightingLog(self.directory.name).open()
        for invalid in ("", "a\0b", None, 3):
            with self.assertRaises(HogError):
                SightingLog(invalid)
        unopened = SightingLog(self.path)
        self.assertFalse(unopened.active)
        unopened.observe([row("ABC123")], wall=1)
        unopened.close()
        self.assertFalse(os.path.exists(self.path))

    def test_close_without_sightings_keeps_an_empty_file(self):
        log = SightingLog(self.path).open()
        log.observe([], wall=1)
        log.close()
        log.close()
        self.assertEqual(self.records(), [])


if __name__ == "__main__":
    unittest.main()
