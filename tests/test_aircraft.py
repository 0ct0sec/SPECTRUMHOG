# SPDX-License-Identifier: GPL-3.0-or-later
"""Aircraft JSON hygiene, process bounds, and native decoding of synthetic RF."""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import aircraft
from hog.proto import HogCancelled, HogError


def document(*rows, now=1000.0, messages=10):
    return {"now": now, "messages": messages, "aircraft": list(rows)}


class SnapshotTests(unittest.TestCase):
    def test_retunes_match_address_namespaces_and_drop_old_voice_assignments(self):
        old = aircraft.Snapshot((
            dict(hex="ABC123", seen=1, flight="SAME", lat=50, lon=20, seen_pos=3),
            dict(hex="~ABC123", seen=2, flight="SAME"),
            dict(hex="@ABC123", seen=3, flight="SAME"),
            dict(hex="ABC124", seen=1, voice_channel=127.835, seen_voice=2),
        ), updated_at=100, source="vdl2")
        retained = aircraft.traffic_picture(None, old, 110, retiring=True)
        new = aircraft.Snapshot((
            dict(hex="abc123", seen=0, lat=51, lon=21, seen_pos=1),
            dict(hex="@ABC123", seen=2, flight="NEW"),
        ), updated_at=115)
        picture = aircraft.traffic_picture(retained, new, 117)
        self.assertEqual(len(picture.aircraft), 4)
        rows = {r["hex"].upper(): r for r in picture.aircraft}
        self.assertEqual((rows["ABC123"]["lat"], rows["ABC123"]["seen_pos"]), (51, 3))
        self.assertEqual(rows["~ABC123"]["seen"], 19)
        self.assertEqual(rows["@ABC123"]["flight"], "NEW")
        self.assertNotIn("voice_channel", rows["ABC124"])
        self.assertIn("voice_channel", old.aircraft[-1])

    def test_database_flags_require_an_icao_address_and_an_unsigned_integer(self):
        for flags in (0, 1, 2, 9, 65535, 65537, -1, True, 1.0, "1", [], None):
            with self.subTest(flags=flags):
                data = document(*[dict(hex=address, seen=0, dbFlags=flags, _local_military=True)
                                  for address in ("ABC123", "~ABC123")])
                icao, other = aircraft.normalize_snapshot(data, wall_time=1000).aircraft
                if type(flags) is int and 0 <= flags <= 65535:
                    self.assertEqual(icao["dbFlags"], flags)
                else:
                    self.assertNotIn("dbFlags", icao)
                self.assertNotIn("_local_military", icao)
                self.assertNotIn("dbFlags", other)

    def test_optional_fields_zero_values_and_units_are_preserved(self):
        row = {"hex": "aBc123", "seen": 0, "flight": "TEST123 ", "lat": 0,
               "lon": 0, "seen_pos": 0, "alt_baro": "ground", "alt_geom": 0,
               "gs": 0, "track": 0, "geom_rate": 0, "squawk": "0000",
               "messages": 2, "rssi": -30.2, "nav_modes": ["autopilot", "unknown"],
               "alert": False, "spi": 1}
        result = aircraft.normalize_snapshot(document(row), wall_time=1000.5, monotonic=20)
        self.assertEqual(result.updated_at, 19.5)
        self.assertEqual(result.received_at, 20)
        self.assertEqual(result.messages, 10)
        got = result.aircraft[0]
        self.assertEqual(got["hex"], "ABC123")
        self.assertEqual(got["flight"], "TEST123")
        self.assertEqual(got["alt_baro"], "ground")
        for key in ("alt_geom", "gs", "track", "geom_rate", "lat", "lon"):
            self.assertEqual(got[key], 0)
        self.assertEqual(got["squawk"], "0000")
        self.assertEqual(got["nav_modes"], ("autopilot",))
        self.assertNotIn("ias", got)

    def test_invalid_rows_fields_and_stale_positions_are_removed(self):
        data = document(
            {"hex": "xyz123", "seen": 0},
            {"hex": "123456", "seen": 61},
            {"hex": "234567", "seen": -1},
            {"hex": "345678", "seen": True},
            {"hex": "~aBc123", "seen": 0, "gs": float("nan"), "track": float("inf"),
             "lat": 50, "lon": 4, "seen_pos": 61, "squawk": "8888",
             "flight": "\x1b[31mBAD\n"},
            None)
        result = aircraft.normalize_snapshot(data, wall_time=1000, monotonic=20)
        self.assertEqual(len(result.aircraft), 1)
        row = result.aircraft[0]
        self.assertEqual(row["hex"], "~ABC123")
        for key in ("gs", "track", "lat", "lon", "seen_pos", "squawk"):
            self.assertNotIn(key, row)
        self.assertNotIn("\x1b", row["flight"])
        self.assertNotIn("\n", row["flight"])

    def test_position_needs_valid_pair_and_age(self):
        for extra in ({"lat": 1, "lon": 2}, {"lat": 91, "lon": 2, "seen_pos": 0},
                      {"lat": 1, "lon": 181, "seen_pos": 0}):
            result = aircraft.normalize_snapshot(document({"hex": "123456", "seen": 0, **extra}),
                                                 wall_time=1000, monotonic=20)
            self.assertNotIn("lat", result.aircraft[0])

    def test_source_delay_does_not_make_negative_position_age_valid(self):
        result = aircraft.normalize_snapshot(
            document({"hex": "123456", "seen": 0, "lat": 1, "lon": 2, "seen_pos": -1}),
            wall_time=1001, monotonic=20)
        for key in ("lat", "lon", "seen_pos"):
            self.assertNotIn(key, result.aircraft[0])

    def test_elapsed_source_and_row_ages_expire_without_refreshing(self):
        rows = ({"hex": "123456", "seen": 59},
                {"hex": "234567", "seen": 0, "lat": 1, "lon": 2, "seen_pos": 59})
        result = aircraft.normalize_snapshot(document(*rows), wall_time=1000, monotonic=20)
        fresh = aircraft.fresh_snapshot(result, now=22)
        self.assertEqual(len(fresh.aircraft), 1)
        self.assertNotIn("lat", fresh.aircraft[0])
        self.assertEqual(fresh.updated_at, 20)
        self.assertEqual(aircraft.fresh_snapshot(result, now=26).aircraft, ())
        self.assertIn("lat", result.aircraft[1])  # Retained snapshot was not mutated.

    def test_bad_documents_report_decoder_errors(self):
        for value in ({}, [], document(now=float("nan")), document(messages=-1), document(messages=10 ** 400),
                      {"now": 1, "aircraft": None}):
            with self.assertRaises(HogError):
                aircraft.normalize_snapshot(value)

    def test_freshness_preserves_decoder_session_identity(self):
        snapshot = aircraft.Snapshot((), 10, 100, 100, 1000, 90)
        self.assertEqual(aircraft.fresh_snapshot(snapshot, now=101).decoder_started_at, 90)
        self.assertEqual(aircraft.fresh_snapshot(snapshot, now=110).decoder_started_at, 90)


class MessageRateTests(unittest.TestCase):
    def snapshot(self, at, messages, source=None):
        return aircraft.Snapshot(messages=messages, updated_at=at, received_at=at,
                                 source_time=1000 + at if source is None else source)

    def test_rate_uses_source_intervals_not_display_refreshes(self):
        rate = aircraft.MessageRate()
        first, second = self.snapshot(10, 100), self.snapshot(10.5, 120)
        self.assertIsNone(rate.update(first, now=10))
        self.assertEqual(rate.update(second, now=10.5), 40)
        for now in (10.6, 10.7, 10.8, 10.9):
            self.assertEqual(rate.update(second, now=now), 40)
        self.assertEqual(rate.update(self.snapshot(11, 150), now=11), 50)

    def test_quiet_interval_is_zero_and_old_burst_leaves_window(self):
        rate = aircraft.MessageRate()
        self.assertIsNone(rate.update(self.snapshot(10, 0), now=10))
        self.assertEqual(rate.update(self.snapshot(11, 100), now=11), 100)
        for at in range(12, 18):
            result = rate.update(self.snapshot(at, 100), now=at)
        self.assertEqual(result, 0)

    def test_missing_paused_or_stale_telemetry_resets_before_resume(self):
        for snapshot, now, available in ((None, 12, True),
                                          (aircraft.Snapshot(), 12, True),
                                          (self.snapshot(11, 110), 12, False),
                                          (self.snapshot(11, 110), 16.1, True)):
            with self.subTest(snapshot=snapshot, available=available):
                rate = aircraft.MessageRate()
                rate.update(self.snapshot(10, 100), now=10)
                self.assertEqual(rate.update(self.snapshot(11, 110), now=11), 10)
                self.assertIsNone(rate.update(snapshot, now=now, available=available))
                self.assertIsNone(rate.update(self.snapshot(17, 120), now=17))
                self.assertEqual(rate.update(self.snapshot(18, 120), now=18), 0)

    def test_counter_reset_clock_regression_and_source_gap_start_new_interval(self):
        for snapshot, now in ((self.snapshot(12, 1), 12),
                              (self.snapshot(12, 120, source=1009), 12),
                              (self.snapshot(18, 120), 18),
                              (self.snapshot(10.5, 120, source=1012), 10.5)):
            with self.subTest(snapshot=snapshot, now=now):
                rate = aircraft.MessageRate()
                rate.update(self.snapshot(10, 100), now=10)
                self.assertEqual(rate.update(self.snapshot(11, 110), now=11), 10)
                self.assertIsNone(rate.update(snapshot, now=now))
                resumed = self.snapshot(now + 1, snapshot.messages + 20,
                                        source=snapshot.source_time + 1)
                self.assertEqual(rate.update(resumed, now=now + 1), 20)

    def test_same_source_document_cannot_invent_new_messages(self):
        rate = aircraft.MessageRate()
        rate.update(self.snapshot(10, 100), now=10)
        self.assertEqual(rate.update(self.snapshot(11, 120), now=11), 20)
        self.assertEqual(rate.update(self.snapshot(11, 500), now=11.1), 20)

    def test_new_decoder_session_resets_even_when_its_counter_is_higher(self):
        rate = aircraft.MessageRate()
        rate.update(self.snapshot(10, 100), now=10)
        self.assertEqual(rate.update(self.snapshot(11, 110), now=11), 10)
        restarted = aircraft.Snapshot((), 140, 12, 12, 1012, 11.5)
        self.assertIsNone(rate.update(restarted, now=12))
        resumed = aircraft.Snapshot((), 160, 13, 13, 1013, 11.5)
        self.assertEqual(rate.update(resumed, now=13), 20)

    def test_monotonic_clock_is_used_when_now_is_omitted(self):
        rate = aircraft.MessageRate()
        with patch("hog.aircraft.time.monotonic", return_value=10):
            self.assertIsNone(rate.update(self.snapshot(10, 1)))
        with patch("hog.aircraft.time.monotonic", return_value=11):
            self.assertEqual(rate.update(self.snapshot(11, 3)), 2)


class DecoderTests(unittest.TestCase):
    def test_dependency_is_optional_until_aircraft_mode_starts(self):
        decoder = aircraft.Decoder()
        with patch("hog.aircraft.shutil.which", return_value=None):
            with self.assertRaisesRegex(HogError, "needs readsb"):
                decoder.start()
        decoder.close()

    def test_cancel_and_exited_decoder_are_reported(self):
        decoder = aircraft.Decoder(cancelled=lambda: True)
        with self.assertRaises(HogCancelled):
            decoder.start()
        decoder.cancelled = lambda: False
        with self.assertRaisesRegex(HogError, "decoder stopped"):
            decoder.feed(b"\x00\x00")

    def test_feed_converts_signed_iq_and_handles_partial_writes(self):
        decoder = aircraft.Decoder()
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        decoder._process.stdin.fileno.return_value = 42
        chunks = []

        def write(fd, data):
            self.assertEqual(fd, 42)
            chunks.append(bytes(data[:2]))
            return min(2, len(data))

        with patch("hog.iq_decoder.select.select", return_value=([], [42], [])), \
                patch("hog.iq_decoder.os.write", side_effect=write):
            decoder.feed(bytes((128, 255, 0, 127)))
        self.assertEqual(b"".join(chunks), bytes((0, 127, 128, 255)))
        with self.assertRaisesRegex(HogError, "complete signed I/Q"):
            decoder.feed(b"x")

    def test_stalled_pipe_has_deadline_and_cancellation(self):
        decoder = aircraft.Decoder(write_timeout=0.1)
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        decoder._process.stdin.fileno.return_value = 42
        with patch("hog.aircraft.time.monotonic", side_effect=(1, 1.2)):
            with self.assertRaisesRegex(HogError, "stalled"):
                decoder.feed(b"\x00\x00")
        decoder.cancelled = Mock(side_effect=(False, True))
        with self.assertRaises(HogCancelled):
            decoder.feed(b"\x00\x00")

    def test_snapshot_same_source_time_does_not_refresh_age(self):
        decoder = aircraft.Decoder()
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        decoder._started_at = time.monotonic()
        with tempfile.TemporaryDirectory() as path:
            decoder._directory = Mock(name=path)
            decoder._directory.name = path
            payload = document({"hex": "123456", "seen": 0}, now=time.time())
            filename = os.path.join(path, "aircraft.json")
            with open(filename, "w") as out:
                json.dump(payload, out)
            first = decoder.snapshot()
            self.assertEqual(first.decoder_started_at, decoder._started_at)
            with open(filename, "w") as out:
                json.dump(payload, out)
                out.write(" ")
            second = decoder.snapshot()
            self.assertEqual(first.updated_at, second.updated_at)
            self.assertEqual(first.received_at, second.received_at)

    def test_older_source_document_cannot_roll_back_observations(self):
        decoder = aircraft.Decoder()
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        decoder._started_at = 10
        decoder._clock_origin = (10, 1000)
        with tempfile.TemporaryDirectory() as path:
            decoder._directory = Mock()
            decoder._directory.name = path
            filename = os.path.join(path, "aircraft.json")

            def publish(source_time, observed_at, flight, messages):
                with open(filename, "w") as out:
                    json.dump(document({"hex": "123456", "seen": 0, "flight": flight},
                                       now=source_time, messages=messages), out)
                    out.write(" " * messages)  # Distinct file size even with coarse mtimes.
                with patch("hog.aircraft.time.monotonic", return_value=observed_at):
                    return decoder.snapshot()

            first = publish(1001, 11, "CURRENT", 20)
            older = publish(1000.5, 12, "OLD", 10)
            self.assertEqual(older, first)
            self.assertEqual(older.aircraft[0]["flight"], "CURRENT")

            resumed = publish(1002, 13, "NEW", 30)
            self.assertEqual(resumed.aircraft[0]["flight"], "NEW")
            self.assertEqual(resumed.messages, 30)
            self.assertEqual(resumed.updated_at, 12)

            # Older rewrites do not keep a stopped decoder alive.
            with self.assertRaisesRegex(HogError, "stopped updating"):
                publish(1001.5, 17.1, "OLD", 25)

    def test_system_clock_corrections_do_not_change_telemetry_age(self):
        decoder = aircraft.Decoder()
        process = Mock()
        process.poll.return_value = None
        process.stderr.read.return_value = b""
        with patch("hog.aircraft.shutil.which", return_value="/test/readsb"), \
                patch("hog.iq_decoder.subprocess.Popen", return_value=process), \
                patch("hog.iq_decoder.os.set_blocking"), \
                patch("hog.aircraft.time.monotonic", return_value=10), \
                patch("hog.aircraft.time.time", return_value=1000):
            decoder.start()
        self.addCleanup(decoder.close)
        decoder._read_output = Mock()  # No raw Mode A/C pipe in this clock test.
        filename = os.path.join(decoder._directory.name, "aircraft.json")
        for source_time, observed_at, wall_time in ((1000, 10.5, 1000.5),
                                                   (1001, 11.5, 4601.5),
                                                   (1002, 12.5, 502.5)):
            with self.subTest(wall_time=wall_time):
                with open(filename, "w") as out:
                    json.dump(document({"hex": "123456", "seen": 0,
                                        "lat": 50, "lon": 20, "seen_pos": 59},
                                       now=source_time), out)
                with patch("hog.aircraft.time.monotonic", return_value=observed_at), \
                        patch("hog.aircraft.time.time", return_value=wall_time):
                    snapshot = decoder.snapshot()
                self.assertEqual(snapshot.received_at - snapshot.updated_at, 0.5)
                self.assertEqual(len(snapshot.aircraft), 1)
                self.assertIn("lat", snapshot.aircraft[0])

        # A backwards wall-clock jump must not disguise a real sample delay.
        with open(filename, "w") as out:
            json.dump(document({"hex": "123456", "seen": 0}, now=1003), out)
        with patch("hog.aircraft.time.monotonic", return_value=20), \
                patch("hog.aircraft.time.time", return_value=510):
            with self.assertRaisesRegex(HogError, "stopped updating"):
                decoder.snapshot()

    def test_missing_or_stale_json_from_live_process_reports_failure(self):
        decoder = aircraft.Decoder()
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        decoder._started_at = 10
        with tempfile.TemporaryDirectory() as path:
            decoder._directory = Mock()
            decoder._directory.name = path
            with patch("hog.aircraft.time.monotonic", return_value=12):
                self.assertEqual(decoder.snapshot().aircraft, ())
            with patch("hog.aircraft.time.monotonic", return_value=16):
                with self.assertRaisesRegex(HogError, "did not publish telemetry"):
                    decoder.snapshot()
            with open(os.path.join(path, "aircraft.json"), "w") as out:
                json.dump(document({"hex": "123456", "seen": 0}, now=990), out)
            with patch("hog.aircraft.time.monotonic", return_value=20), \
                    patch("hog.aircraft.time.time", return_value=1000):
                with self.assertRaisesRegex(HogError, "stopped updating"):
                    decoder.snapshot()

    def test_invalid_json_is_reported_as_a_decoder_error(self):
        decoder = aircraft.Decoder()
        decoder._process = Mock()
        decoder._process.poll.return_value = None
        with tempfile.TemporaryDirectory() as path:
            decoder._directory = Mock()
            decoder._directory.name = path
            for payload in (b"{", b"\xff", b"[" * 2000 + b"]" * 2000):
                with self.subTest(payload=payload[:20]):
                    with open(os.path.join(path, "aircraft.json"), "wb") as out:
                        out.write(payload)
                    with self.assertRaisesRegex(HogError, "Cannot read aircraft telemetry"):
                        decoder.snapshot()

    def test_broken_input_is_a_decoder_error_and_hung_shutdown_is_bounded(self):
        decoder = aircraft.Decoder()
        process = decoder._process = Mock()
        process.poll.return_value = None
        process.stdin.fileno.return_value = 42
        with patch("hog.iq_decoder.select.select", return_value=([], [42], [])), \
                patch("hog.iq_decoder.os.write", side_effect=BrokenPipeError("closed")):
            with self.assertRaisesRegex(HogError, "input failed"):
                decoder.feed(b"\x00\x00")
        process.wait.side_effect = (subprocess.TimeoutExpired("readsb", 0.3), None)
        decoder.close()
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        process.stdin.close.assert_called_once()
        process.stderr.close.assert_called_once()
        self.assertIsNone(decoder._process)


def rf_packet(message):
    """Sample an ideal Mode S 0.5-us pulse train at a fractional sample phase."""
    bits = np.unpackbits(np.frombuffer(bytes.fromhex(message), dtype=np.uint8))
    times = (np.arange(288) + 0.4) / 2.4  # Microseconds, 112 bits + 8-us preamble.
    pulses = np.zeros(len(times), dtype=bool)
    for start in (0, 1, 3.5, 4.5):
        pulses |= (times >= start) & (times < start + 0.5)
    for index, bit in enumerate(bits):
        start = 8 + index + (0 if bit else 0.5)
        pulses |= (times >= start) & (times < start + 0.5)
    iq = np.zeros((len(times), 2), dtype=np.int8)
    iq[pulses] = (100, 30)
    return iq


@unittest.skipUnless(shutil.which("readsb"), "native readsb is optional")
class NativeDecoderTests(unittest.TestCase):
    def test_short_visit_plots_cpr_pair_with_coarse_receiver_reference(self):
        from hog.app import App
        from hog.engine import configure_start
        from hog.radios import AIOV2_PROFILE

        # Airborne position example from https://mode-s.org/1090mhz/.
        samples = np.random.default_rng(1090).integers(-1, 2, (aircraft.SAMPLE_RATE, 2), dtype=np.int8)
        for offset, frame in ((500, "8D40621D58C382D690C8AC2863A7"), (240500, "8D40621D58C386435CC412692AD6")):
            samples[offset:offset + 288] = rf_packet(frame)
        app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = AIOV2_PROFILE
        configure_start(s, "fm", "ADSB")
        s.connected = True
        s.aircraft_receiver = (52.2134, 4.0123)
        decoder = aircraft.Decoder(receiver=s.aircraft_receiver)
        self.addCleanup(decoder.close)
        decoder.start()
        self.assertIn("--lat=52.2", decoder._process.args)
        self.assertIn("--lon=4.0", decoder._process.args)
        self.assertIn("--json-location-accuracy=0", decoder._process.args)
        for start in range(0, len(samples), aircraft.BLOCK_SAMPLES):
            block = samples[start:start + aircraft.BLOCK_SAMPLES]
            decoder.feed(block.tobytes())
            time.sleep(len(block) / aircraft.SAMPLE_RATE)
        s.aircraft_snapshot = decoder.snapshot()
        row, = s.aircraft_snapshot.aircraft
        self.assertAlmostEqual(row["lat"], 52.266, delta=0.01)
        self.assertAlmostEqual(row["lon"], 3.939, delta=0.01)
        app.draw()
        self.assertTrue(any(addr == "40621D" and app.scr.cells[y][x][0] == "✈"
                            for x, y, addr in app._aircraft_targets))

    def test_generated_rf_decodes_callsign_velocity_and_rejects_bad_crc(self):
        # Published ADS-B examples from https://mode-s.org/1090mhz/.
        callsign = "8D4840D6202CC371C32CE0576098"
        velocity = "8D485020994409940838175B284F"
        # Change ICAO bit while retaining the old CRC. --no-fix must reject it.
        corrupt = "8D4840D7202CC371C32CE0576098"
        rng = np.random.default_rng(1090)
        samples = rng.integers(-1, 2, (aircraft.SAMPLE_RATE, 2), dtype=np.int8)
        for index, offset in enumerate(range(1000, len(samples) - 288, 12000)):
            packet = rf_packet((callsign, velocity, corrupt)[index % 3])
            samples[offset:offset + len(packet)] = packet
        # Interleave anonymous 1200 replies. Their pulse spacing is 1.45 us.
        for index, offset in enumerate(range(5000, len(samples) - 80, 12000)):
            for pulse in (0, 2, 10, 14):
                t = offset + 3.48 * pulse + index % 40 / 40
                for k in range(int(t), int(t) + 3):
                    overlap = max(0, min(t + 1.08, k + 1) - max(t, k))
                    samples[k] = (round(110 * overlap**0.5), 1)
        # A valid frame straddles a feed boundary; pipe writes are arbitrary too.
        offset = aircraft.BLOCK_SAMPLES - 20
        samples[offset:offset + 288] = rf_packet(callsign)
        decoder = aircraft.Decoder()
        decoder.start()
        process, path = decoder._process, decoder._directory.name
        try:
            for start in range(0, len(samples), aircraft.BLOCK_SAMPLES):
                block = samples[start:start + aircraft.BLOCK_SAMPLES]
                decoder.feed(block.tobytes())
                time.sleep(len(block) / aircraft.SAMPLE_RATE)
            snapshot = decoder.snapshot()
            rows = {row["hex"]: row for row in snapshot.aircraft}
            self.assertGreater(snapshot.messages, 0)
            self.assertGreater(snapshot.modeac, 0)
            self.assertIn("1200", dict(snapshot.modeac_codes))
            self.assertEqual(rows["4840D6"]["flight"], "KLM1023")
            self.assertAlmostEqual(rows["485020"]["gs"], 159.2, delta=0.1)
            self.assertAlmostEqual(rows["485020"]["track"], 182.88, delta=0.01)
            self.assertEqual(rows["485020"]["geom_rate"], -832)
            self.assertNotIn("4840D7", rows)
            self.assertEqual(set(rows), {"4840D6", "485020"})
        finally:
            decoder.close()
        self.assertIsNotNone(process.poll())
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
