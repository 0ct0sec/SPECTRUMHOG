# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline aircraft inputs, identities, sparse updates and native RF samples."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

from hog import actions, aircraft, aircraft_sources as sources, aircraft_view, helptext, user_config
from hog.aircraft_log import SightingLog
from hog.aircraft_watch import Watchlist
from hog.app import App
from hog.engine import configure_start
from hog.proto import HogError
from hog.radios import AIOV2_PROFILE


def vdl_frame(status="Airborne", **fields):
    src = {"type": "Aircraft", "addr": "abc123", "status": status}
    return json.dumps({"vdl2": {"freq": 136975000, "sig_level": -22,
                                "avlc": {"src": src, **fields}}}).encode()


class ReportTests(unittest.TestCase):
    def test_mode_ac_only_counts_anonymous_avr_frames(self):
        decoder = aircraft.Decoder()
        for line in (b"*1200;", b"@0123456789ab1280;", b"*8D4840D6202CC371C32CE0576098;",
                     b"1234", b"*9281;", b"*1234", b"*1234;x", b"*0008;"):
            decoder.consume(line)
        self.assertEqual(decoder._modeac, 2)
        self.assertEqual(decoder._codes, {"1200": 2})
        self.assertFalse(decoder._snapshot.aircraft)

    def test_vdl_downlink_position_and_identification_age_separately(self):
        decoder = sources.TrafficDecoder("vdl2")
        with patch.object(sources, "executable", return_value="dumpvdl2"):
            decoder.command()
        decoder._check_running = Mock()
        decoder._clock_origin = (10, 1000)
        decoder._started_at = 10
        param = {"name": "ac_location", "value": {"loc": {"lat": 50.1, "lon": 20.2}, "alt": 31000}}
        identity = {"crc_ok": True, "reg": ".SP-XYZ", "flight": "LOT123", "msg_text": "private"}
        with patch("time.monotonic", return_value=10) as clock:
            decoder.consume(vdl_frame(xid={"vdl_params": [param]}, acars=identity))
            clock.return_value = 40
            decoder.consume(vdl_frame(acars={"crc_ok": False, "flight": "BAD"}))
            row, = decoder.snapshot().aircraft
            self.assertEqual(row, dict(hex="ABC123", type="vdl2", channel=136.975, rssi=-22, lat=50.1,
                                       lon=20.2, alt_reported=31000, r="SP-XYZ", flight="LOT123",
                                       seen=0, seen_pos=30, messages=2))
            clock.return_value = 71
            decoder.consume(vdl_frame("On ground"))
            row, = decoder.snapshot().aircraft
            self.assertEqual(row["alt_baro"], "ground")
            self.assertFalse(set(row) & {"lat", "lon", "flight", "r", "seen_pos", "alt_reported"})
            clock.return_value = 72
            decoder.consume(vdl_frame())
            self.assertNotIn("alt_baro", decoder.snapshot().aircraft[0])
            clock.return_value = 133
            self.assertFalse(decoder.snapshot().aircraft)

    def test_ground_station_malformed_and_wrong_protocol_reports_are_ignored(self):
        for source, line in [
                ("vdl2", vdl_frame().replace(b"Aircraft", b"Ground station")),
                ("vdl2", b'{"vdl2":{"avlc":false}}'), ("vdl2", b'[]'),
                ("acars", b'{"tail":"SP-XYZ","block_id":"A"}'), ("acars", b'{"block_id":"3"}'),
                ("acars-low", b'{"tail":"../TEST","block_id":"0"}'), ("glider", b"{bad"),
                ("glider", b'{"type":"p3i","hex":"ABCDEF","lat":50,"lon":20}'),
                ("glider", b'{"type":"flarm","hex":"ABCDEF","lat":NaN,"lon":20}'),
                ("p3i", b'{"type":"p3i","hex":"ABCDEF","lat":50,"lon":190}'),
                ("uat", b"+123;"), ("uat", b"-123;"), ("uat", b"-" + b"ff"*34 + b";")]:
            with self.subTest(source=source, line=line):
                self.assertIsNone(sources.report(source, line))

    def test_acars_registration_is_searchable_and_log_has_no_made_up_hex_or_text(self):
        frame = b'{"block_id":"1","tail":".SP-XYZ","flight":"LOT123","freq":131.525,"text":"private"}'
        row = sources.report("acars", frame)
        self.assertEqual(row, sources.report("acars-low", frame))
        self.assertEqual(row, dict(hex="@SP-XYZ", type="acars", r="SP-XYZ", flight="LOT123",
                                   block_id="1", channel=131.525))
        self.assertEqual(aircraft_view.search_rows([row], "acars xyz", set()), [row])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sightings"
            log = SightingLog(str(path))
            log.open()
            log.observe([row], now=10, wall=1000)
            log.close()
            doc = json.loads(path.read_text())
            self.assertIsNone(doc["hex"])
            self.assertEqual(doc["registration"], "SP-XYZ")
            self.assertEqual(doc["sources"], ["acars"])
            self.assertNotIn("private", path.read_text())

    def test_acars_adjacent_channel_copies_count_once_in_either_order(self):
        decoder = sources.TrafficDecoder("acars")
        with patch.object(sources, "executable", return_value="acarsdec"):
            decoder.command()
        decoder._check_running = Mock()
        decoder._clock_origin = (10, 1000)
        decoder._started_at = 10

        def receive(channel, level, block="4"):
            decoder.consume(json.dumps(dict(tail="SP-XYZ", block_id=block, freq=channel, level=level)))

        with patch("time.monotonic", return_value=10) as clock:
            receive(131.475, -42)
            receive(131.525, -14)
            receive(131.550, -41)
            frame = decoder.snapshot()
            self.assertEqual(frame.messages, 1)
            self.assertEqual(frame.aircraft[0]["channel"], 131.525)
            self.assertEqual(frame.aircraft[0]["rssi"], -14)
            receive(131.550, -40, "5")
            clock.return_value = 11
            receive(131.475, -43, "5")
            frame = decoder.snapshot()
            self.assertEqual(frame.messages, 3)
            self.assertEqual(frame.aircraft[0]["messages"], 3)
            self.assertEqual(frame.aircraft[0]["channel"], 131.475)

    def test_glider_formats_keep_icao_separate_from_local_addresses(self):
        for name in ("flarm", "ogntp", "adsl"):
            frame = dict(type=name, hex="~ABC123", lat=50, lon=20, alt_geom=3300)
            self.assertEqual(sources.report("glider", json.dumps(frame)), frame)
            self.assertEqual(aircraft_view.altitude_key(frame), "alt_geom")

    def test_telemetry_uses_the_reported_altitude_and_vertical_rate_sources(self):
        fix = dict(hex="ABC123", type="vdl2", seen=0, lat=50.1, lon=20.1, seen_pos=0, alt_reported=9000)
        row, = aircraft_view.rows(aircraft.Snapshot((fix,), updated_at=100), 100, receiver=(50, 20))
        lines = aircraft_view.detail_lines(row, 100)
        self.assertIn("XID altitude: 9000 ft", lines)
        self.assertTrue(any("sea-level receiver, XID altitude" in line for line in lines))
        motion = dict(hex="ABC123", type="uat", geom_rate=-512, alt_geom=12500)
        self.assertIn("-512", aircraft_view.table_row(motion, 100))
        self.assertIn("+640", aircraft_view.table_row(dict(motion, baro_rate=640), 100))

    def test_uat_long_tisb_position_velocity_and_callsign(self):
        packet = bytearray(34)
        packet[:4] = bytes.fromhex("0babcdef")
        packet[4:10] = bytes.fromhex("400000c00000")
        packet[10:12] = (441 << 4).to_bytes(2, "big")
        packet[12:16] = ((101 << 18) | (1 << 7)).to_bytes(4, "big")
        alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ "
        digits = [1] + [alphabet.index(c) for c in "TEST123 "]
        for offset in range(3):
            a, b, c = digits[3*offset:3*offset+3]
            packet[17+2*offset:19+2*offset] = (1600*a + 40*b + c).to_bytes(2, "big")
        packet[26] = 2
        row = sources.report("uat", b"-" + packet.hex().encode() + b";rs=1;")
        self.assertEqual((row["type"], row["hex"], row["flight"]), ("uat_tisb", "~ABCDEF", "TEST123"))
        self.assertEqual((row["lat"], row["lon"], row["alt_baro"]), (45, 135, 10000))
        self.assertEqual((row["gs"], row["track"]), (100, 0))


class SourceSelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=tmp.name))
        self.app = App(lambda: None, headless=True, size=(80, 24))
        self.addCleanup(self.app.scr.out.close)
        self.app.state.profile = AIOV2_PROFILE
        configure_start(self.app.state, "fm", "ADSB")
        self.app._running = True
        self.app.gps_endpoint = None
        self.app._aircraft_audio = Mock()

    def test_mixed_list_keeps_registration_prefix_and_watch_marker(self):
        app, s = self.app, self.app.state
        s.connected = True
        s.aircraft_receiver = (50, 20)
        app._aircraft_map_mode = False
        app.aircraft_watch.toggle("@SP-XYZA")
        registrations = tuple(dict(hex="@" + reg, r=reg, type="acars", flight="TEST1234", seen=0)
                              for reg in ("ABC123", "SP-XYZA"))
        prior = aircraft.Snapshot(registrations, updated_at=100, source="acars")
        s.aircraft_retained = aircraft.traffic_picture(None, prior, 100, retiring=True, scan_period=840)
        s.aircraft_snapshot = aircraft.Snapshot(
            (dict(hex="ABC123", seen=0, flight="TEST1234", dbFlags=1),), 1, 999, 999, 1000)
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size), patch("time.monotonic", return_value=999):
                app.scr.resize(size)
                app.draw()
                lines = app.scr.dump_text().splitlines()
                x, y, _, addresses = app._aircraft_table
                self.assertEqual(addresses, ("@ABC123", "@SP-XYZA", "ABC123"))
                header = lines[y - 1]
                self.assertEqual(header[x:x + 2], "ID")
                age = header.index("AGE s")
                for i, address in enumerate(addresses):
                    line = lines[y + i]
                    self.assertEqual(line[x:x + 8].rstrip(), address)
                    self.assertEqual(line[x + 8], "*" if address == "@SP-XYZA" else " ")
                    self.assertEqual(line.index("TEST1234"), header.index("CALLSIGN"))
                    self.assertEqual(line[age:age + 5], "899.0" if address.startswith("@") else "  0.0")
                self.assertIn(" MIL", lines[y + 2])

    def test_retunes_keep_selection_and_age_position_separately_from_contact(self):
        app, s = self.app, self.app.state
        s.connected = True
        s.aircraft_receiver = (50, 20)
        original = dict(hex="ABC123", seen=1, lat=50.01, lon=20.01, seen_pos=5, squawk="7700")
        s.aircraft_snapshot = aircraft.Snapshot((original,), 1, 100, 100, 1000, 90)
        with patch("time.monotonic", return_value=100) as clock:
            app.draw()
            app.engine._apply("aircraft_source", ("acars",))
            app.draw()
            self.assertIsNone(s.aircraft_snapshot)
            self.assertIsNone(app._aircraft_table)
            self.assertEqual(app._aircraft_selected, "ABC123")
            self.assertIsNotNone(actions.resolve(actions.snapshot(app), "m"))
            self.assertIsNone(aircraft_view.alert(app._aircraft_rows()[0]))
            clock.return_value = 110
            registration = dict(hex="@ABC123", r="ABC123", type="acars", seen=0)
            s.aircraft_snapshot = aircraft.Snapshot((registration,), 1, 110, 110, 1010, 105, "acars")
            app.handle_key("m")
            app.draw()
            self.assertEqual(set(app._aircraft_table[-1]), {"ABC123", "@ABC123"})
            self.assertIn("@ABC123", app.scr.dump_text())
            app.engine._apply("aircraft_source", ("vdl2",))
            clock.return_value = 120
            update = dict(hex="ABC123", seen=0, type="vdl2", flight="LOT123")
            s.aircraft_snapshot = aircraft.Snapshot((update,), 1, 120, 120, 1020, 115, "vdl2")
            app.aircraft_log = Mock()
            app.draw()
            logged = app.aircraft_log.observe.call_args.args[0]
            self.assertEqual([r["hex"] for r in logged], ["ABC123"])
            self.assertNotIn("lat", logged[0])
            rows = app._aircraft_rows()
            self.assertEqual(len(rows), 2)
            row = next(r for r in rows if r["hex"] == "ABC123")
            self.assertEqual((row["flight"], row["_age"], row["_position_age"]), ("LOT123", 0, 25))
            self.assertIn("_range_nm", row)
            self.assertNotIn("squawk", row)
            self.assertNotIn("lat", update)
            self.assertEqual(original["seen_pos"], 5)
            app.engine._apply("aircraft_source", ("uat",))
            clock.return_value = 156
            self.assertTrue(all("lat" not in r for r in app._aircraft_rows()))
            clock.return_value = 171
            self.assertEqual([r["hex"] for r in app._aircraft_rows()], ["ABC123"])
            clock.return_value = 181
            self.assertEqual(app._aircraft_rows(), [])

    def test_picker_distinguishes_acars_bands_and_checks_readsb_on_path(self):
        app = self.app
        with patch.object(sources.shutil, "which", side_effect=lambda path: path if "/" in path else None):
            app.handle_key("u")
            self.assertNotIn("1090", app.panel.installed)
            for size in ((40, 12), (80, 24)):
                app.scr.resize(size)
                app.handle_key("HOME")
                app.handle_key("DOWN")
                for expected in ("9 channels, 130.825", "5 channels, 129.125"):
                    app.handle_key("DOWN")
                    app.draw()
                    self.assertIn(expected, app.scr.dump_text())

    def test_acars_and_replay_keep_position_preferences_for_the_next_map(self):
        app = self.app
        app.state.connected = True
        app.state.aircraft_receiver = (50, 20)
        app._aircraft_filter, app._aircraft_sort = "positioned", "range"
        app._aircraft_map_mode = True
        app.aircraft_watch.toggle("@SP-XYZA")
        row = dict(hex="@SP-XYZA", type="acars", r="SP-XYZA", flight="LOT123", seen=0,
                   channel=130.025, messages=1, rssi=-21.5)
        with patch("time.monotonic", return_value=100) as clock:
            app.engine._apply("aircraft_source", ("acars-low",))
            app.state.aircraft_snapshot = aircraft.Snapshot((row,), 1, 100, 100, 1000, 10, "acars-low")
            app.draw()
            self.assertIn("130.025", app.scr.dump_text())
            self.assertIn("-21.5", app.scr.dump_text())
            self.assertNotIn("positioned", app.scr.dump_text())
            self.assertEqual(app._aircraft_selected, "@SP-XYZA")
            self.assertFalse(any(action.key == "m" for _, group in app._feature_groups() for action in group))
            app.handle_key("F")
            app.scr.resize((40, 12))
            app.draw()
            result = next(line for line in app.scr.dump_text().splitlines() if "*@SP-XYZA" in line)
            self.assertEqual(result.count("SP-XYZA"), 1)
            self.assertIn("130.025", result)
            app.handle_key("ENTER")
            app.handle_key("ENTER")
            self.assertIn("Channel: 130.025 MHz", app.overlay.lines)
            self.assertFalse(any("altitude" in line for line in app.overlay.lines))
            app.handle_key("ESC")
            clock.return_value = 110
            app.engine._apply("aircraft_source", ("vdl2",))
            app.state.aircraft_snapshot = aircraft.Snapshot((), 0, 110, 110, 1010, 110, "vdl2")
            app.draw()
            self.assertEqual((app._aircraft_filter, app._aircraft_sort), ("positioned", "range"))
            self.assertIsNotNone(actions.resolve(actions.snapshot(app), "m"))
            self.assertIsNone(app._aircraft_table)
            app.handle_key("[")
            app.draw()
            self.assertIn("130.025", app.scr.dump_text())
            self.assertIsNone(actions.resolve(actions.snapshot(app), "m"))
            self.assertEqual(app._aircraft_rows()[0]["hex"], "@SP-XYZA")
            app.handle_key("s")
            self.assertEqual(app._aircraft_sort, "recent")
            app.handle_key("s")
            self.assertEqual(app._aircraft_sort, "signal")
            app.handle_key("f")
            self.assertEqual(app._aircraft_filter, "watched")
            app.handle_key("f")
            self.assertEqual(app._aircraft_filter, "all")

    def test_short_airband_footer_and_help_always_name_the_live_tuner(self):
        app = self.app
        app.scr.resize((80, 16))
        app.state.connected = True
        app.engine._apply("aircraft_source", ("vdl2",))
        app._aircraft_history.observe(aircraft.Snapshot((), 0, 100, 100, 1000, 1, "acars"), now=100)
        app._aircraft_replay_at = 100
        with patch("time.monotonic", return_value=110):
            app.handle_key("L")
            app.engine._drain_cmds()
            app.draw()
            text = app.scr.dump_text()
            self.assertIn("Esc / L resume 136.8 MHz", text)
            self.assertIn("Esc 136.8", text.splitlines()[-1])
            self.assertNotIn("1090", text)
            context = actions.snapshot(app, owner="airband")
            self.assertIn("136.8 MHz decoding pauses", helptext.plain(helptext.context_lines(context)))
            app.handle_key("ESC")
            app.engine._drain_cmds()
            self.assertEqual(app.state.centre_mhz, 136.8)

    def test_cancel_keeps_stream_and_enter_persists_only_interactive_choice(self):
        self.assertEqual(sources.load_source(), "1090")
        self.app.headless = False
        with patch.object(sources, "executable", return_value="installed"):
            for key in ("u", "DOWN", "ESC"):
                self.app.handle_key(key)
            self.assertTrue(self.app.engine.cmds.empty())
            self.assertEqual(sources.load_source(), "1090")
            for key in ("u", "DOWN", "ENTER"):
                self.app.handle_key(key)
            self.assertEqual(self.app.engine.cmds.get_nowait(), ("aircraft_source", ("vdl2",)))
            self.assertEqual(sources.load_source(), "vdl2")
            self.app.headless = True
            for key in ("u", "END", "ENTER"):
                self.app.handle_key(key)
            self.assertEqual(sources.load_source(), "vdl2")

    def test_registration_watch_and_compact_acars_table(self):
        watch = Watchlist.load()
        watch.toggle("@SP-XYZ")
        self.assertEqual(Watchlist.load().addresses, {"@SP-XYZ"})
        app = self.app
        app.scr.resize((40, 12))
        app.state.connected = True
        app.state.aircraft_source = "acars"
        app.state.centre_mhz = 131.4
        row = dict(hex="@SP-XYZ", r="SP-XYZ", type="acars", flight="LOT123", channel=131.525, seen=0)
        app.state.aircraft_snapshot = aircraft.Snapshot((row,), 1, 100, 100, 1000, 10, "acars")
        with patch("time.monotonic", return_value=100):
            app.draw()
            view = app.scr.dump_text()
            self.assertIn("SP-XYZ", view)
            self.assertIn("LOT123", view)
            self.assertIn("131.525", view)

    def test_unknown_preference_and_missing_program_never_launch_arbitrary_commands(self):
        user_config.write_json(user_config.config_path("aircraft-source.json"), "invalid")
        with self.assertRaises(ValueError):
            sources.load_source()
        with patch.object(sources, "executable", return_value=None):
            for key in ("u", "END", "ENTER"):
                self.app.handle_key(key)
            self.assertEqual(self.app.overlay_kind, "aircraft_source")
            self.assertTrue(self.app.engine.cmds.empty())
            with self.assertRaisesRegex(HogError, "dump978"):
                sources.TrafficDecoder("uat").start()


class NativeTrafficTests(unittest.TestCase):
    """Fixed test frames modulated in memory and sent only to a child pipe."""

    @staticmethod
    def bits(hex_data):
        return np.unpackbits(np.frombuffer(bytes.fromhex(hex_data), dtype=np.uint8))

    def receive(self, source, bits, samples_per_bit, carrier, deviation):
        if not sources.executable(sources.SOURCES[source]):
            self.skipTest("build optional aircraft decoders to test native reception")
        phase = np.cumsum(carrier + deviation * np.repeat(bits.astype(float)*2 - 1, samples_per_bit))
        signal = np.tile(np.pad(90*np.exp(1j*phase), (3011, 15000)), 6)
        rng = np.random.default_rng(42)
        signal += 2*rng.normal(size=len(signal)) + 2j*rng.normal(size=len(signal))
        iq = signal.astype(np.complex64).view(np.float32).round().astype(np.int8).tobytes()
        size = aircraft.BLOCK_SAMPLES * 2
        iq += bytes(4*size - len(iq))
        decoder = sources.TrafficDecoder(source)
        self.addCleanup(decoder.close)
        decoder.start()
        for pos in range(0, len(iq), size):
            decoder.feed(iq[pos:pos+size], receiver=(50, 20))
        frame = decoder.snapshot()
        self.assertEqual(frame.source, source)
        self.assertGreater(frame.messages, 0)
        row, = frame.aircraft
        return row

    def test_uat_basic_downlink(self):
        # DO-282B Table 2-104, frame 1, including its Reed-Solomon parity.
        bits = self.bits("0EACDDA4E2 007E6987D2D74238C1453855F89980C7524F 5970940ED83AD89CE7A9BEF8")[4:]
        row = self.receive("uat", bits, 2, 0, .94)
        self.assertEqual((row["hex"], row["alt_geom"]), ("7E6987", 21500))
        self.assertAlmostEqual(row["lat"], -31.75253, places=4)
        self.assertAlmostEqual(row["lon"], 39.90582, places=4)

    def test_pilotaware(self):
        bits = self.bits("aa"*10 + "b42b00000000187121e231bc14da1fc2c404fa463e4edde201a326acdf63f06a72")
        row = self.receive("p3i", bits, 30, 2*np.pi*125000/1152000, 2*np.pi*10000/1152000)
        self.assertEqual((row["hex"], row["lat"], row["lon"]), ("~123456", 50, 20))
        self.assertEqual((row["gs"], row["track"], row["alt_geom"]), (100, 90, 3281))

    def test_ogn1(self):
        # Whitened OGN1 with 48 LDPC parity bits. GPS fix at 1000 m, 10 m/s.
        data = self.bits("5634120b533569ae39ac9ec9694192e6c25091b38ad12202694a")
        bits = np.r_[self.bits("aa6655a59699965a"), np.stack((1-data, data), axis=1).ravel()]
        row = self.receive("glider", bits, 10, np.pi*.2, np.pi*.1)
        self.assertEqual((row["hex"], row["type"], row["alt_geom"]), ("~123456", "ogntp", 3281))
        self.assertEqual((row["gs"], row["track"]), (19.4, 90))
        self.assertAlmostEqual(row["lat"], 50, places=3)
        self.assertAlmostEqual(row["lon"], 20, places=3)

    def test_ads_l(self):
        data = self.bits("012e36e7f41121948740b7ebf5bf1e794c3b1415810ea210")
        bits = np.r_[self.bits("559995a69a65a96a"), np.stack((data, 1-data), axis=1).ravel()]
        row = self.receive("glider", bits, 10, np.pi*.2, np.pi*.1)
        self.assertEqual((row["hex"], row["type"], row["alt_geom"]), ("123456", "adsl", 3281))
        self.assertAlmostEqual(row["lat"], 50, places=3)
        self.assertAlmostEqual(row["lon"], 20, places=3)


class NativeVHFTests(unittest.TestCase):
    """Replay the two WAV examples in the optional builder's pinned sources."""

    def replay(self, preset, filename, offset):
        path = Path.home() / ".cache/spectrumhog/aircraft" / filename
        spec = sources.SOURCES[preset]
        if not path.is_file() or not sources.executable(spec):
            self.skipTest("build the VHF helpers with the default cache to replay their fixtures")
        with wave.open(str(path)) as wav:
            data = np.frombuffer(wav.readframes(wav.getnframes()), "<i2").reshape(-1, wav.getnchannels())
        if preset == "vdl2":
            # The example is raw 1.05 MS/s complex baseband despite its WAV header.
            samples = data[:, 0] + 1j * data[:, 1]
            samples *= 100 / np.abs(samples).max()
            stride = 1
        else:
            audio = data[:, 1].astype(float)
            samples = 55 + 40 * audio / np.abs(audio).max()
            stride = spec.rate // wav.getframerate()
        decoder = sources.TrafficDecoder(preset)
        self.addCleanup(decoder.close)
        decoder.start()
        senders = []
        consume = decoder.consume

        def capture(line):
            if preset == "vdl2":
                senders.append(json.loads(line)["vdl2"]["avlc"]["src"]["type"])
            consume(line)

        # Process in blocks to bound memory, leaving the pipe open when checking
        # results so that a decoder buffering all output until EOF fails the test.
        n = aircraft.BLOCK_SAMPLES
        with patch.object(decoder, "consume", capture):
            for start in range(0, len(samples) * stride + 5*n, n):
                t = np.arange(start, start + n)
                baseband = samples[np.minimum(t // stride, len(samples)-1)]
                baseband[t >= len(samples) * stride] = 0
                iq = baseband * np.exp(2j * np.pi * offset / spec.rate * t)
                decoder.feed(iq.astype(np.complex64).view(np.float32).round().astype(np.int8).tobytes())
            snapshot = decoder.snapshot()
        return snapshot, senders

    def test_acars_both_bands_pick_the_strongest_channel(self):
        for preset, offset in (("acars", 125000), ("acars-low", 325000)):
            with self.subTest(preset=preset):
                snapshot, _ = self.replay(preset, "acarsdec/test.wav", offset)
                self.assertEqual((snapshot.messages, len(snapshot.aircraft)), (2, 2))
                for row in snapshot.aircraft:
                    self.assertTrue(row["hex"].startswith("@"))
                    self.assertAlmostEqual(row["channel"], sources.SOURCES[preset].mhz + offset / 1e6)
                    self.assertFalse({"text", "msg_text", "lat", "lon"} & row.keys())

    def test_vdl_ground_transmissions_do_not_create_contacts(self):
        frame, senders = self.replay("vdl2", "dumpvdl2/test/vdl2_model_16b_1050kHz.wav", 175000)
        self.assertEqual(len(senders), 2)
        self.assertNotIn("Aircraft", senders)
        self.assertFalse(frame.aircraft)
