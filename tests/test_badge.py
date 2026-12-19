# SPDX-License-Identifier: GPL-3.0-or-later
"""The Badger 2040 W head: its picture, its buttons, the link and the app on the badge.

The app (badger/spectrumhog.py) is MicroPython; its logic runs here under
CPython with a stand-in for the display, the buttons and the Wi-Fi, against
the real server over real sockets. Nothing here needs the badge.
"""
import contextlib
from dataclasses import replace
import importlib.util
import io
import math
import socket
import struct
import sys
import threading
import time
import types
import unittest
import zlib
from pathlib import Path
from unittest import mock

import numpy as np

from hog import aircraft, badge_canvas as bc, badge_proto as bp, badge_server, badge_views as bv, logo, power, rds
from hog.__main__ import main
from hog.engine import Engine, State, configure_start
from hog.radios import AC1200_MONITOR_PROFILE, AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE

_SPEC = importlib.util.spec_from_file_location("badger_app", Path(__file__).parents[1] / "badger" / "spectrumhog.py")
app = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(app)


class FakeEngine:
    def __init__(self):
        self.row_taps, self.posted = [], []

    def post(self, command, *args):
        self.posted.append((command, *args))
        done = threading.Event()
        done.set()
        return done

    def take(self):
        posted, self.posted = self.posted, []
        return posted


def spectrum(n=2048, centre=98.0, span=2.4, carrier=98.0, level=38.0):
    f = np.linspace(centre - span / 2, centre + span / 2, n)
    db = np.full(n, -62.0) + 0.5 * np.sin(np.arange(n))
    return np.maximum(db, -62 + level * np.exp(-((f - carrier) / 0.08) ** 2)), float(f[0]), float(f[-1])


def session(mode="LIVE"):
    state = State(profile=AIOV2_PROFILE)
    configure_start(state, "fm", mode)
    state.connected, state.device, state.centre_mhz = True, "AIO v2 RTL-SDR", 98.0
    state.gain_values, state.rf_gain_index, state.frames_per_s = tuple(range(0, 500, 17)), 12, 25.0
    if mode in ("LIVE", "FM", "NFM", "AM"):
        state.live, state.live_f0, state.live_f1 = spectrum()
        state.live_peak = state.live + 3
    if mode == "PANO":
        state.pano, state.pano_f0, state.pano_f1 = spectrum(4096, 98.0, 20.0)
    engine = FakeEngine()
    head = bv.BadgeHead(engine, state, threading.Lock(), receiver=lambda: state.aircraft_receiver)
    head.clock = lambda: "12:34"             # a minute passing must not change a picture under test
    head.power = power.BatteryStatus         # nor the battery of the machine the tests run on: it has none
    return state, engine, head


def planes(count=12):
    rows = []
    for i in range(count):
        rows.append({"hex": "%06x" % (0x3C6440 + i * 257), "flight": "TEST%d" % i, "alt_baro": 1000 + 1500 * i,
                     "gs": 180.0 + 9 * i, "track": (37 * i) % 360, "baro_rate": 640 if i % 2 else -640,
                     "squawk": "7700" if i == 3 else "1200", "seen": 0.5 + i, "seen_pos": 1.0,
                     "lat": 50.06 + 0.05 * i * math.cos(i), "lon": 19.94 + 0.08 * i * math.sin(i)})
    return aircraft.Snapshot(aircraft=tuple(rows), messages=4321, updated_at=time.monotonic(),
                             received_at=time.monotonic(), source_time=time.time())


class _Seen(str):
    """Text read back from a picture.

    bitmap8 draws 0 and O as one glyph. bitmap6 draws a letter and its
    capital as one glyph, and a few marks the same way. Equality follows
    the pixels, so a test still names the text that was asked for.
    """

    def __new__(cls, text, glyphs):
        self = str.__new__(cls, text)
        self._glyphs = glyphs
        return self

    def __eq__(self, other):
        if not isinstance(other, str) or len(self) != len(other):
            return NotImplemented
        for got, want in zip(self, other):
            if got == want:
                continue
            left, right = self._glyphs.get(got), self._glyphs.get(want)
            if left is None or right is None or not np.array_equal(left, right):
                return False
        return True

    def __getitem__(self, item):
        got = str.__getitem__(self, item)
        return _Seen(got, self._glyphs) if isinstance(item, slice) else got

    def split(self, sep=None, maxsplit=-1):
        return [_Seen(part, self._glyphs) for part in str.split(self, sep, maxsplit)]

    def strip(self, chars=None):
        return _Seen(str.strip(self, chars), self._glyphs)

    def rstrip(self, chars=None):
        return _Seen(str.rstrip(self, chars), self._glyphs)

    def startswith(self, prefix, start=0, end=None):
        if str.startswith(self, prefix, start, end):
            return True
        if not isinstance(prefix, str):
            return False
        portion = self[start:end]
        return len(portion) >= len(prefix) and portion[:len(prefix)] == prefix


def read(picture, x, y, count, inverse=False, font=None):
    """The text drawn in `count` font cells from (x, y)."""
    glyphs = bc.GLYPHS if font is None else font
    chars = []
    for index in range(count):
        cell = picture[y:y + bc.CELL_H, x + index * bc.CELL_W:x + (index + 1) * bc.CELL_W].astype(bool)
        cell = ~cell if inverse else cell
        chars.append(next((char for char, glyph in glyphs.items() if np.array_equal(glyph, cell)), "\x00"))
    return _Seen("".join(chars), glyphs)


def find(picture, text, y, inverse=False, font=None):
    """The column where `text` is drawn on row y, or -1."""
    for x in range(0, bc.WIDTH - len(text) * bc.CELL_W + 1):
        if read(picture, x, y, len(text), inverse, font) == text:
            return x
    return -1


def title(picture):
    return read(picture, 8 + bc.CELL_W, bv.TITLE_Y, 30).split("\x00")[0].rstrip()


def keys(picture):
    """The soft-key labels over buttons A, B and C."""
    labels = []
    for name, centre in zip("ABC", bv.KEY_CENTRES):
        label = ""
        for x in range(centre - 60, centre):     # a label is centred on its button: find where it starts
            if read(picture, x, bv.KEYS_Y + 1, 2, inverse=True, font=bc.BITMAP6) == name + " ":
                text = read(picture, x + 2 * bc.CELL_W, bv.KEYS_Y + 1, 16, inverse=True, font=bc.BITMAP6)
                label = text.split("\x00")[0].split("  ")[0].strip()
                break
        labels.append(label)
    return tuple(labels)


class CanvasTests(unittest.TestCase):
    def test_a_picture_is_packed_as_the_displays_own_buffer(self):
        levels = np.zeros((bc.HEIGHT, bc.WIDTH), dtype=np.uint8)
        levels[21, 37] = 1
        packed = bc.pack(levels)
        self.assertEqual(len(packed), 296 * 128 // 8)
        # PicoGraphics' 1-bit pen for this panel: byte y/8 + x*height/8, bit 7 - y%8, set is white.
        self.assertEqual([index for index, byte in enumerate(packed) if byte], [37 * 16 + 21 // 8])
        self.assertEqual(packed[37 * 16 + 2], 1 << (7 - 21 % 8))
        self.assertTrue(np.array_equal(bc.unpack(packed), levels))
        with self.assertRaises(ValueError):
            bc.unpack(packed[:-1])

    def test_a_mask_is_stamped_over_what_the_picture_shows(self):
        canvas = bc.Canvas()
        canvas.fill(0, 0, bc.WIDTH, bc.HEIGHT, 0.5, dither=True)
        before = canvas.levels()
        mark = logo.bitmap(48)
        canvas.stamp(20, 30, mark)
        picture = canvas.levels()
        area = picture[30:30 + mark.shape[0], 20:20 + mark.shape[1]]
        self.assertTrue(np.array_equal(area[mark == 1], np.ones(int(mark.sum()), dtype=np.uint8)))
        self.assertTrue(np.array_equal(area[mark == 0], before[30:30 + mark.shape[0], 20:20 + mark.shape[1]][mark == 0]))
        canvas.stamp(bc.WIDTH - 10, bc.HEIGHT - 10, mark)                    # runs off two sides: no error
        canvas.stamp(-200, -200, mark)                                       # wholly outside: nothing drawn
        outside = canvas.levels()
        outside[bc.HEIGHT - 10:, bc.WIDTH - 10:] = picture[bc.HEIGHT - 10:, bc.WIDTH - 10:]
        self.assertTrue(np.array_equal(outside, picture))

    def test_text_is_the_cell_font_clipped_to_the_picture(self):
        canvas = bc.Canvas()
        end = canvas.text(12, 20, "LIVE 98.000 MHz")
        self.assertEqual(end, 12 + 15 * bc.CELL_W)
        picture = canvas.levels()
        self.assertEqual(read(picture, 12, 20, 15), "LIVE 98.000 MHz")
        # News draws its header in bitmap6 and the article in bitmap8. These are those glyphs.
        columns = lambda glyph, count: [sum(int(glyph[y, x]) << y for y in range(bc.CELL_H)) for x in range(count)]
        self.assertEqual(columns(bc.GLYPHS["A"], 4), [0x7e, 0x09, 0x09, 0x7e])
        self.assertEqual(columns(bc.BITMAP6["A"], 5), [0x3c, 0x12, 0x12, 0x12, 0x3e])
        canvas.text(bc.WIDTH - 9, bc.HEIGHT - 4, "edge")                     # runs off two sides: no error
        canvas.text(4, 40, "no room", maxw=20)
        self.assertEqual(read(canvas.levels(), 4, 40, 7), "no     ")
        canvas.fill(0, 60, bc.WIDTH, 9, bc.WHITE)
        canvas.text(6, 61, "A tune", bc.BLACK)
        self.assertEqual(read(canvas.levels(), 6, 61, 6, inverse=True), "A tune")
        # An unknown character is drawn as a question mark, not skipped: columns stay aligned.
        canvas.text(4, 80, "a中b")
        self.assertEqual(read(canvas.levels(), 4, 80, 3), "a?b")

    def test_plot_areas_are_dithered_and_lines_are_not(self):
        canvas = bc.Canvas()
        canvas.image(0, 0, np.tile(np.linspace(0.0, 1.0, 256, dtype=np.float32), (32, 1)))
        canvas.hline(0, 40, 256, 0.6)                                        # a line is black or white
        picture = canvas.levels()
        thirds = [picture[:32, start:start + 64].mean() for start in (0, 96, 192)]
        self.assertLess(thirds[0], 0.2)
        self.assertTrue(0.35 < thirds[1] < 0.65)
        self.assertGreater(thirds[2], 0.8)
        self.assertTrue(picture[40, :256].all())
        self.assertTrue(np.array_equal(canvas.levels(invert=True)[40, :256], np.zeros(256, dtype=np.uint8)))

    def test_png_holds_the_picture(self):
        canvas = bc.Canvas()
        canvas.frame(0, 0, bc.WIDTH, bc.HEIGHT)
        data = bc.png(canvas.levels(), 2)
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", data[16:24]), (bc.WIDTH * 2, bc.HEIGHT * 2))


class ProtocolTests(unittest.TestCase):
    def test_messages_survive_any_split_of_the_stream(self):
        stream = (bp.json_message(bp.HELLO, {"proto": 1, "uid": "abc"}) + bp.key_message(bp.BUTTON_UP, bp.REPEAT, 3)
                  + bp.shown_message(513, 930, 255, -52) + bp.message(bp.PING))
        for size in (1, 3, 7, len(stream)):
            reader, found = bp.Reader(), []
            for start in range(0, len(stream), size):
                found += reader.feed(stream[start:start + size])
            self.assertEqual([kind for kind, _, _ in found], [bp.HELLO, bp.KEY, bp.SHOWN, bp.PING])
            self.assertEqual(bp.json_payload(found[0][2]), {"proto": 1, "uid": "abc"})
            self.assertEqual(bp.parse_key(found[1][2]), (bp.BUTTON_UP, bp.REPEAT, 3))
            self.assertEqual(bp.parse_shown(found[2][2]), (513, 930, 255, -52, bp.SHOWN_OK))

    def test_a_damaged_or_foreign_stream_is_refused(self):
        good = bp.key_message(bp.BUTTON_A)
        for bad in (b"GET / HTTP/1.1\r\n\r\n", good[:-1] + bytes([good[-1] ^ 1]),
                    b"HG" + bytes([bp.FRAME, 0]) + struct.pack("<I", bp.MAX_PAYLOAD + 1)):
            with self.assertRaises(bp.ProtocolError):
                bp.Reader().feed(bad + good)
        for payload in (b"", b"\x09\x01\x01", b"\x01\x07\x01"):
            with self.assertRaises(bp.ProtocolError):
                bp.parse_key(payload)
        with self.assertRaises(bp.ProtocolError):
            bp.json_payload(b"[1]")

    def test_a_frame_travels_raw_deflated_or_as_no_change(self):
        canvas = bc.Canvas()
        canvas.text(4, 4, "SPECTRUMHOG")
        packed = bc.pack(canvas.levels())
        for compress in (False, True):
            (_, _, payload), = bp.Reader().feed(bp.frame_message(7, packed, bc.WIDTH, bc.HEIGHT, mode=bp.TURBO,
                                                                 compress=compress))
            self.assertEqual(bp.parse_frame(payload), (7, bp.TURBO, bc.WIDTH, bc.HEIGHT, packed))
            self.assertEqual(len(payload) < 400, compress)
        (_, _, payload), = bp.Reader().feed(bp.unchanged_message(8, bc.WIDTH, bc.HEIGHT))
        self.assertEqual(bp.parse_frame(payload), (8, bp.FAST, bc.WIDTH, bc.HEIGHT, None))
        for bad in (struct.pack("<HBBHH", 1, bp.FAST, bp.RAW, bc.WIDTH, bc.HEIGHT) + bytes(10),
                    struct.pack("<HBBHH", 1, bp.FAST, bp.DEFLATE, bc.WIDTH, bc.HEIGHT) + b"not deflate",
                    struct.pack("<HBBHH", 1, bp.FAST, 7, bc.WIDTH, bc.HEIGHT) + packed, payload[:5]):
            with self.assertRaises(bp.ProtocolError):
                bp.parse_frame(bad)

    def test_the_app_on_the_badge_speaks_the_same_format(self):
        self.assertEqual((app.PROTO, app.PORT, app.FORMAT, app.WIDTH, app.HEIGHT),
                         (bp.VERSION, bp.PORT, bc.FORMAT, bc.WIDTH, bc.HEIGHT))
        for name in ("HELLO", "WELCOME", "FRAME", "SHOWN", "KEY", "CONFIG", "PING", "PONG", "BYE", "FAST", "FULL",
                     "TURBO", "RAW", "DEFLATE", "UNCHANGED", "PRESS", "LONG", "REPEAT", "BUTTON_A", "BUTTON_B",
                     "BUTTON_C", "BUTTON_UP", "BUTTON_DOWN"):
            self.assertEqual(getattr(app, name), getattr(bp, name), name)
        (kind, _, payload), = bp.Reader().feed(app.message(app.KEY, bytes((app.BUTTON_C, app.LONG, 1))))
        self.assertEqual((kind, bp.parse_key(payload)), (bp.KEY, (bp.BUTTON_C, bp.LONG, 1)))
        packed = bc.pack(bc.Canvas().levels())
        (kind, payload), = app.Reader().feed(bp.frame_message(3, packed, bc.WIDTH, bc.HEIGHT))
        self.assertEqual(kind, app.FRAME)
        self.assertEqual(app.inflate(bytes(payload[8:])), packed)
        with self.assertRaises(app.LinkError):
            app.Reader().feed(b"xx" + bp.message(bp.PING))
        # The app's bit-by-bit CRC, for a firmware without binascii.crc32, is the same CRC.
        crc, app.crc32 = app.crc32, None
        try:
            self.assertEqual(app._crc(b"spectrumhog"), zlib.crc32(b"spectrumhog"))
        finally:
            app.crc32 = crc


class ButtonTests(unittest.TestCase):
    def test_a_b_and_c_act_when_released_and_a_long_hold_is_its_own_event(self):
        buttons = app.Buttons()
        self.assertEqual(buttons.update({app.BUTTON_A}, 0), [])
        self.assertEqual(buttons.update({app.BUTTON_A}, 200), [])
        self.assertEqual(buttons.update(set(), 220), [(app.BUTTON_A, app.PRESS)])
        self.assertEqual(buttons.update({app.BUTTON_C}, 1000), [])
        self.assertEqual(buttons.update({app.BUTTON_C}, 1000 + app.LONG_MS), [(app.BUTTON_C, app.LONG)])
        self.assertEqual(buttons.update({app.BUTTON_C}, 3000), [])           # one long press, however long
        self.assertEqual(buttons.update(set(), 3100), [])                    # and no press after it

    def test_up_and_down_act_at_once_and_repeat_while_held(self):
        buttons = app.Buttons()
        self.assertEqual(buttons.update({app.BUTTON_UP}, 0), [(app.BUTTON_UP, app.PRESS)])
        self.assertEqual(buttons.update({app.BUTTON_UP}, app.REPEAT_DELAY_MS - 1), [])
        self.assertEqual(buttons.update({app.BUTTON_UP}, app.REPEAT_DELAY_MS), [(app.BUTTON_UP, app.REPEAT)])
        self.assertEqual(buttons.update({app.BUTTON_UP}, app.REPEAT_DELAY_MS + app.REPEAT_MS - 1), [])
        self.assertEqual(buttons.update({app.BUTTON_UP}, app.REPEAT_DELAY_MS + app.REPEAT_MS),
                         [(app.BUTTON_UP, app.REPEAT)])
        self.assertEqual(buttons.update(set(), 2000), [])

    def test_a_and_c_together_belong_to_the_launcher(self):
        buttons = app.Buttons()
        buttons.update({app.BUTTON_A}, 0)
        self.assertEqual(buttons.update({app.BUTTON_A, app.BUTTON_C}, 100), [])
        self.assertEqual(buttons.update(set(), 200), [])

    def test_a_and_c_held_from_the_first_look_still_do_not_act(self):
        buttons = app.Buttons()
        for now in (0, 20, app.LONG_MS):
            self.assertEqual(buttons.update({app.BUTTON_A, app.BUTTON_C}, now), [])
        self.assertEqual(buttons.update(set(), app.LONG_MS + 20), [])


class SpectrumViewTests(unittest.TestCase):
    def test_live_names_the_frequency_the_gain_and_the_soft_keys(self):
        state, engine, head = session()
        picture = head.frame()
        self.assertEqual(picture.shape, (bc.HEIGHT, bc.WIDTH))
        self.assertEqual(set(np.unique(picture)), {0, 1})
        self.assertEqual(title(picture), "LIVE 98.000 MHz")
        self.assertGreaterEqual(find(picture, "auto 20.4 dB  peak", bv.TITLE_Y), 0)
        self.assertEqual(read(picture, 3, 1, 26, inverse=True, font=bc.BITMAP6), "SPECTRUMHOG  AIO v2  25 fp")
        self.assertEqual(read(picture, bc.WIDTH - 3 - 5 * bc.CELL_W, 1, 5, inverse=True, font=bc.BITMAP6), "12:34")
        self.assertEqual(keys(picture), ("▲▼ tune", "pano", "menu"))
        self.assertGreaterEqual(find(picture, "WATERFALL  96.8-99.2 MHz", 71), 0)
        self.assertGreaterEqual(find(picture, "pk -21", 71), 0)             # the peak-hold level at the tuned bin
        # The carrier stands over the floor in the middle of the plot.
        column = bv.PLOT_X + bv.PLOT_W // 2
        self.assertTrue(picture[24:57, column].any())
        self.assertFalse(picture[21:40, bv.PLOT_X + 20].any() and picture[21:40, bv.PLOT_X + 21].any())

    def test_the_picture_says_what_is_wrong_before_there_is_a_spectrum(self):
        state, engine, head = session()
        state.live = None
        self.assertGreaterEqual(find(head.frame(), "waiting for the radio...", 61), 0)
        state.connected, state.error = False, "RTL-SDR not found"
        picture = head.frame()
        self.assertEqual(read(picture, 3, 1, 19, inverse=True, font=bc.BITMAP6), "! RTL-SDR not found")
        self.assertGreaterEqual(find(picture, "RTL-SDR not found", 61), 0)

    def test_up_and_down_change_what_a_selected(self):
        state, engine, head = session()
        head.key(bp.BUTTON_UP)
        head.key(bp.BUTTON_DOWN)
        self.assertEqual(engine.take(), [("control", "RIGHT"), ("control", "LEFT")])
        head.key(bp.BUTTON_A)
        self.assertEqual(keys(head.frame())[0], "▲▼ jump")
        head.key(bp.BUTTON_UP)
        head.key(bp.BUTTON_A)
        self.assertEqual(keys(head.frame())[0], "▲▼ gain")
        head.key(bp.BUTTON_UP)
        head.key(bp.BUTTON_DOWN)
        self.assertEqual(engine.take(), [("control", "PGDN"), ("control", "G"), ("control", "g")])
        head.key(bp.BUTTON_A)                                              # back to tuning
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("mode", "PANO")])

    def test_a_held_button_steps_faster(self):
        state, engine, head = session()
        head.key(bp.BUTTON_UP)
        counts = [len(engine.take())]
        for _ in range(11):
            head.key(bp.BUTTON_UP, bp.REPEAT)
            counts.append(len(engine.take()))
        self.assertEqual(counts, [1, 1, 1, 1, 5, 5, 5, 5, 5, 5, 25, 25])
        head.key(bp.BUTTON_UP)                                             # a new press starts again
        self.assertEqual(len(engine.take()), 1)

    def test_panorama_steps_through_the_receivers_bands(self):
        state, engine, head = session("PANO")
        picture = head.frame()
        self.assertEqual(title(picture), "PANORAMA 98.000 MHz")
        self.assertEqual(keys(picture), ("▲▼ tune", "live", "menu"))
        head.key(bp.BUTTON_A)
        self.assertEqual(keys(head.frame())[0], "▲▼ band")
        head.key(bp.BUTTON_UP)
        head.key(bp.BUTTON_DOWN)
        self.assertEqual(engine.take(), [("band", "air"), ("band", "ism")])
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("mode", "LIVE")])

    def test_the_band_selector_walks_every_receiver_that_has_a_panorama(self):
        state, engine, head = session("PANO")
        monitor = types.SimpleNamespace(modes=("WIFI", "BLE"), bands={"2.4": {}, "5": {}, "6": {}})
        state.receiver_profiles = (AIOV2_PROFILE, C5_PROFILE, monitor)
        head.key(bp.BUTTON_A)
        state.band = "ism"                                                 # the AIO v2's last band
        head.key(bp.BUTTON_UP)
        self.assertEqual(engine.take(), [("band", "2.4")])                 # the C5's first: the engine hands over
        state.band = "5hi"                                                 # the C5's last; "6" has no panorama to show
        head.key(bp.BUTTON_UP)
        head.key(bp.BUTTON_DOWN)
        self.assertEqual(engine.take(), [("band", "fm"), ("band", "5lo")])

    def test_a_and_b_held_a_little_longer_still_act(self):
        state, engine, head = session()
        head.key(bp.BUTTON_A, bp.LONG)
        self.assertEqual(keys(head.frame())[0], "▲▼ jump")
        head.key(bp.BUTTON_B, bp.LONG)
        self.assertEqual(engine.take(), [("mode", "PANO")])
        head.key(bp.BUTTON_C)
        head.key(bp.BUTTON_B, bp.LONG)                                     # "back", in the menu
        self.assertIsNone(head.menu)

    def test_the_waterfall_keeps_the_strongest_level_between_pictures(self):
        state, engine, head = session()
        now = 1000.0
        head.frame(now)                                                    # the first picture names the span
        quiet = state.live
        burst = quiet.copy()
        burst[100:140] += 30.0                                             # heard between two pictures only
        for row in (quiet, burst, quiet):
            engine.row_taps[0](row, now)
        head.frame(now + 2)
        self.assertEqual(len(head.rows), 1)
        levels = head.rows[0][0]
        self.assertEqual(len(levels), bv.PLOT_W)
        self.assertGreater(levels[100 * bv.PLOT_W // 2048 + 1], quiet.max() - 12)
        column = bv.PLOT_X + 100 * bv.PLOT_W // 2048 + 2
        picture = head.frame(now + 4)
        self.assertTrue(picture[80:80 + bv.WF_ROW_PX, column:column + 3].any())
        self.assertEqual(read(picture, bv.IN_X, 80, 3), "now")
        # Nothing new arrived: no row is invented. A pause keeps what there is.
        self.assertEqual(len(head.rows), 1)
        state.paused = True
        engine.row_taps[0](quiet, now)
        head.frame(now + 6)
        self.assertEqual(len(head.rows), 1)

    def test_another_span_starts_another_waterfall(self):
        state, engine, head = session()
        head.frame(0.0)
        engine.row_taps[0](state.live, 0.0)
        head.frame(2.0)
        self.assertEqual(len(head.rows), 1)
        state.live, state.live_f0, state.live_f1 = spectrum(centre=100.0, carrier=100.0)
        state.centre_mhz = 100.0
        engine.row_taps[0](state.live, 2.5)
        head.frame(4.0)
        self.assertEqual(len(head.rows), 0)                                # those levels may be the old span's
        engine.row_taps[0](state.live, 4.5)
        head.frame(6.0)
        self.assertEqual(len(head.rows), 1)

    def test_a_view_that_cannot_draw_says_so_and_a_button_that_fails_is_named(self):
        state, engine, head = session()
        state.live = "not a spectrum"
        picture = head.frame()
        self.assertEqual(title(picture), "BADGE VIEW FAILED")
        self.assertEqual(keys(picture), ("", "", "menu"))
        state.live = None

        def refuse(command, *args):
            raise RuntimeError("engine stopped")

        engine.post = refuse
        head.key(bp.BUTTON_UP)
        self.assertEqual(read(head.frame(), 3, 1, 28, inverse=True, font=bc.BITMAP6), "RuntimeError: engine stopped")

    def test_closing_the_head_leaves_the_engine_alone(self):
        state, engine, head = session()
        self.assertEqual(len(engine.row_taps), 1)
        head.close()
        self.assertEqual(engine.row_taps, [])

    def test_the_engine_hands_every_row_to_its_taps(self):
        state = State(profile=AIOV2_PROFILE)
        engine = Engine(lambda: None, state, threading.Lock())
        seen = []
        engine.row_taps.append(lambda row, at: seen.append((row.copy(), at)))
        with engine.lock:
            engine._push_row(np.array([-60.0, -20.0]), 12.5)
        self.assertEqual(seen[0][1], 12.5)
        self.assertEqual(list(seen[0][0]), [-60.0, -20.0])


class AudioViewTests(unittest.TestCase):
    def test_broadcast_fm_shows_the_station_and_seeks(self):
        state, engine, head = session("FM")
        state.fm_status, state.fm_snr_db = "Listening", 31.2
        state.fm_rds = rds.StationInfo(pi=0x3222, ps="RADIO 1", rt="Now playing: a song", synced=True)
        picture = head.frame()
        self.assertEqual(title(picture), "FM AUDIO")
        self.assertGreaterEqual(find(picture, "volume 50%", bv.TITLE_Y), 0)
        self.assertEqual(read(picture, 3, 1, 22, inverse=True, font=bc.BITMAP6), "SPECTRUMHOG  Listening")
        self.assertGreaterEqual(find(picture, "SNR 31 dB", 40), 0)
        self.assertGreaterEqual(find(picture, "Now playing: a song", 49), 0)
        self.assertEqual(keys(picture), ("▲▼ tune", "seek", "menu"))
        head.key(bp.BUTTON_B)
        state.fm_seeking = True
        self.assertEqual(keys(head.frame())[1], "stop")
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("fm_seek", 1), ("fm_seek_stop",)])
        # Tune, jump, volume: broadcast FM has no squelch to select.
        names = []
        for _ in range(4):
            head.key(bp.BUTTON_A)
            names.append(keys(head.frame())[0])
        self.assertEqual(names, ["▲▼ jump", "▲▼ volume", "▲▼ tune", "▲▼ jump"])
        head.key(bp.BUTTON_A)
        head.key(bp.BUTTON_UP)
        head.key(bp.BUTTON_DOWN)
        self.assertEqual(engine.take(), [("fm_volume", 0.1), ("fm_volume", -0.1)])
        state.fm_muted = True
        self.assertGreaterEqual(find(head.frame(), "MUTED", bv.TITLE_Y), 0)

    def test_a_full_radiotext_keeps_its_last_letter(self):
        state, _, head = session("FM")
        state.fm_rds = rds.StationInfo(pi=1, ps="RADIO 1", rt="x" * 47, synced=True)
        picture = head.frame()
        self.assertEqual(read(picture, bv.IN_X + 3, 49, 46), "x" * 46)
        self.assertEqual(read(picture, bv.IN_X + 3, 49 + bc.CELL_H + 1, 1), "x")

    def test_voice_shows_the_squelch_and_mutes(self):
        state, engine, head = session("NFM")
        state.centre_mhz, state.fm_status, state.voice_tone_last_hz = 145.5, "Squelch closed", 88.5
        picture = head.frame()
        self.assertEqual(title(picture), "NFM VOICE")
        self.assertGreaterEqual(find(picture, "squelch 8 dB  tone 88.5 Hz  denoise", 49), 0)
        self.assertEqual(keys(picture), ("▲▼ tune", "mute", "menu"))
        for _ in range(3):
            head.key(bp.BUTTON_A)
        self.assertEqual(keys(head.frame())[0], "▲▼ squelch")
        head.key(bp.BUTTON_UP)
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("voice_squelch", 1.0), ("fm_mute",)])


class AircraftViewTests(unittest.TestCase):
    def aircraft(self, count=12, receiver=(50.06, 19.94)):
        state, engine, head = session("ADSB")
        state.aircraft_snapshot, state.aircraft_receiver = planes(count), receiver
        state.aircraft_status = "Receiving 1090 MHz - readsb"
        return state, engine, head

    def test_badge_keeps_non_icao_digits_and_follows_registration_only_sources(self):
        state, _, head = self.aircraft()
        before = head.control_state()
        state.aircraft_source = "p3i"
        self.assertNotEqual(head.control_state(), before)
        rows = tuple(dict(hex=address, type="p3i", seen=1) for address in ("~123456", "~123457"))
        state.aircraft_snapshot = replace(state.aircraft_snapshot, aircraft=rows, source="p3i")
        picture = head.frame()
        first = bv.IN_Y + 2 + bv.LIST_PITCH
        self.assertEqual(read(picture, bv.IN_X + 1, first, 8, inverse=True), ">~123456")
        self.assertEqual(read(picture, bv.IN_X + 1, first + bv.LIST_PITCH, 8), " ~123457")
        head.key(bp.BUTTON_B)
        self.assertTrue(head.map)
        state.aircraft_source = "acars"
        row = dict(hex="@SP-XYZ", r="SP-XYZ", type="acars", seen=1, channel=131.525)
        state.aircraft_snapshot = replace(state.aircraft_snapshot, aircraft=(row,), source="acars")
        picture = head.frame()
        self.assertEqual(title(picture), "ACARS 131.4 MHz")
        self.assertGreaterEqual(find(picture, "131.525", first, inverse=True), 0)
        self.assertNotIn("map", keys(picture))

    def test_acars_dwell_keeps_previous_map_and_selected_contact(self):
        state, _, head = self.aircraft(count=1)
        head.frame()
        head.key(bp.BUTTON_B)
        selected = head.selected
        state.aircraft_retained = aircraft.traffic_picture(
            None, state.aircraft_snapshot, time.monotonic(), retiring=True)
        state.aircraft_source = "acars"
        state.aircraft_snapshot = None
        picture = head.frame()
        self.assertIn("list", keys(picture))
        self.assertEqual(head.selected, selected)
        head.key(bp.BUTTON_B)
        self.assertIn("map", keys(head.frame()))

    def test_mixed_list_prevents_registration_collisions_and_leaves_room_for_age(self):
        state, _, head = self.aircraft()
        registrations = tuple(dict(hex="@" + reg, r=reg, type="acars", seen=0)
                              for reg in ("ABC123", "SP-XYZA"))
        prior = aircraft.Snapshot(registrations, updated_at=100, source="acars")
        state.aircraft_retained = aircraft.traffic_picture(None, prior, 100, retiring=True, scan_period=840)
        state.aircraft_snapshot = aircraft.Snapshot((dict(hex="ABC123", seen=0),), 1, 999, 999, 1000)
        with mock.patch("time.monotonic", return_value=999):
            picture = head.frame()
        first = bv.IN_Y + 2 + bv.LIST_PITCH
        x = bv.IN_X + 1 + bc.CELL_W
        age = find(picture, "AGE", bv.IN_Y + 1)
        self.assertGreater(age, x)
        self.assertEqual(read(picture, x, bv.IN_Y + 1, 2), "ID")
        for i, address in enumerate(("@ABC123", "@SP-XYZA", "ABC123")):
            y = first + i * bv.LIST_PITCH
            self.assertEqual(read(picture, x, y, 8, inverse=i == 0), address.ljust(8))
            self.assertEqual(read(picture, age, y, 3, inverse=i == 0), "899" if i < 2 else "  0")

    def test_aircraft_scan_shows_the_configured_dwell_on_the_badge(self):
        state, _, head = self.aircraft()
        state.aircraft_dwell_s = 120
        picture = head.frame()
        self.assertEqual(title(picture), "ADS-B 1090 MHz  SCAN 120s")
        self.assertGreaterEqual(find(picture, "12 aircraft", bv.TITLE_Y), 0)

    def test_partial_scan_keeps_the_source_dwell_and_aircraft_count(self):
        state, _, head = self.aircraft()
        state.aircraft_scan_sources = ("1090", "glider")
        state.aircraft_dwell_s = 30
        picture = head.frame()
        self.assertEqual(title(picture), "ADS-B 1090 MHz  SCAN 2/7 30s")
        self.assertGreaterEqual(find(picture, "12 aircraft", bv.TITLE_Y), 0)

        # The longest source name and dwell leave room for a shorter count.
        state.aircraft_source, state.aircraft_dwell_s = "glider", 120
        picture = head.frame()
        label = "Glider 868.3 MHz  SCAN 2/7 120s"
        self.assertEqual(read(picture, 8 + bc.CELL_W, bv.TITLE_Y, len(label)), label)
        self.assertGreaterEqual(find(picture, "12 acft", bv.TITLE_Y), 0)
        state.aircraft_dwell_s = 0
        self.assertEqual(title(head.frame()), "Glider 868.3 MHz")

    def test_the_list_shows_range_and_alerts_and_follows_the_selection(self):
        state, engine, head = self.aircraft()
        picture = head.frame()
        self.assertEqual(title(picture), "ADS-B 1090 MHz")
        self.assertGreaterEqual(find(picture, "12 aircraft", bv.TITLE_Y), 0)
        self.assertEqual(read(picture, bv.IN_X + 1, bv.IN_Y + 1, 26), "! EMERGENCY 3C6743: squawk")
        self.assertEqual(read(picture, bv.IN_X + 1 + bc.CELL_W, bv.IN_Y + 1 + bv.LIST_PITCH, 45),
                         "ICAO   CALLSIGN  ALT ft GS kt RNG NM BRG  AGE")
        first = bv.IN_Y + 2 + 2 * bv.LIST_PITCH
        self.assertEqual(read(picture, bv.IN_X + 1, first, 24, inverse=True), ">3C6440 TEST0      1000\u2193")
        self.assertEqual(read(picture, bv.IN_X + 1, first + bv.LIST_PITCH, 24), " 3C6541 TEST1      2500↑")
        self.assertEqual(keys(picture), ("details", "map", "menu"))
        self.assertEqual(read(picture, bv.IN_X + 1, bv.IN_B - bc.CELL_H, 20), "1/12 | 4321 messages")
        for _ in range(9):
            head.key(bp.BUTTON_DOWN)
        picture = head.frame()
        self.assertEqual(head.selected, "3c6d49")
        self.assertEqual(read(picture, bv.IN_X + 1, bv.IN_B - bc.CELL_H, 5), "10/12")
        self.assertGreaterEqual(find(picture, ">3C6D49 TEST9", first + 6 * bv.LIST_PITCH, inverse=True), 0)
        # The selection is an address: it stays on its aircraft when the table changes around it.
        state.aircraft_snapshot = aircraft.Snapshot(
            aircraft=state.aircraft_snapshot.aircraft[5:], messages=1, updated_at=time.monotonic(),
            received_at=time.monotonic(), source_time=time.time())
        self.assertEqual(read(head.frame(), bv.IN_X + 1, bv.IN_B - bc.CELL_H, 3), "5/7")
        self.assertEqual(engine.take(), [])                                # selecting is the badge's own business

    def test_details_open_over_the_list(self):
        state, engine, head = self.aircraft()
        head.key(bp.BUTTON_DOWN)
        head.key(bp.BUTTON_A)
        picture = head.frame()
        self.assertGreaterEqual(find(picture, "AIRCRAFT 1-10/", 10), 0)
        self.assertEqual(read(picture, 10, 18, 15), "Address: 3C6541")
        self.assertLess(find(picture, "4321 messages", bv.IN_B - bc.CELL_H), 0)   # the list's own line stays under the page
        self.assertEqual(keys(picture), ("close", "close", "close"))
        head.key(bp.BUTTON_DOWN)
        self.assertGreaterEqual(find(head.frame(), "AIRCRAFT 5-14/", 10), 0)
        head.key(bp.BUTTON_B)
        self.assertIsNone(head.overlay)

    def test_the_map_needs_a_position_and_draws_what_is_in_range(self):
        state, engine, head = self.aircraft(receiver=None)
        head.key(bp.BUTTON_B)
        self.assertFalse(head.map)
        self.assertEqual(read(head.frame(), 3, 1, 37, inverse=True, font=bc.BITMAP6), "The map needs the receiver's position")
        state.aircraft_receiver = (50.06, 19.94)
        head.key(bp.BUTTON_B)
        picture = head.frame()
        self.assertTrue(head.map)
        self.assertEqual(read(picture, bv.IN_X + 1, bv.IN_Y + 1, 8), "N↑ 50 NM")
        self.assertEqual(keys(picture), ("details", "list", "menu"))
        self.assertGreaterEqual(find(picture, "TEST0  1000 ft  180 kt", bv.IN_B - bc.CELL_H, inverse=True), 0)
        centre = picture[(bv.IN_Y + bv.IN_B) // 2 - 8:(bv.IN_Y + bv.IN_B) // 2 + 8, 140:156]
        self.assertGreater(int(centre.sum()), 12)                          # the arrow of the aircraft overhead
        head.range_index = 0
        self.assertEqual(read(head.frame(), bv.IN_X + 1, bv.IN_Y + 1, 8), "N↑ 10 NM")

    def test_airband_listening_is_tuned_scanned_and_named(self):
        state, engine, head = self.aircraft()
        state.aircraft_listen, state.aircraft_comms_mhz = True, 121.508333
        state.fm_status = "Listening"
        picture = head.frame()
        self.assertEqual(title(picture), "AIRBAND AM")
        self.assertEqual(keys(picture), ("▲▼ 25 kHz", "scan", "menu"))
        head.key(bp.BUTTON_UP)
        head.key(bp.BUTTON_A)
        self.assertEqual(keys(head.frame())[0], "▲▼ 8.33 kHz")
        head.key(bp.BUTTON_DOWN)
        head.key(bp.BUTTON_B)
        state.aircraft_scan = state.aircraft_scan_holding = True
        self.assertEqual(keys(head.frame())[1], "next")
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("aircraft_comms_step", "RIGHT"), ("aircraft_comms_step", "DOWN"),
                                         ("aircraft_scan",), ("aircraft_scan_next",)])

    def test_a_mode_the_badge_has_no_view_for_points_at_the_menu(self):
        state, engine, head = session()
        state.profile, state.mode = C5_PROFILE, "VTX"
        picture = head.frame()
        self.assertEqual(title(picture), "ANALOG VIDEO")
        self.assertEqual(keys(picture), ("", "", "menu"))
        self.assertGreaterEqual(find(picture, "Bluetooth views: C opens the menu", 65), 0)
        head.key(bp.BUTTON_UP)
        head.key(bp.BUTTON_A)
        self.assertEqual(engine.take(), [])


def networks(count=14):
    """Networks as a scan or the frame receiver lists them: (BSSID, MHz, dBm, width, SSID)."""
    return [("02:aa:bb:cc:00:01", 5500, -52.0, 80, "hangar"), ("02:aa:bb:cc:00:02", 2437, -80.0, 20, "cafe"),
            ("02:aa:bb:cc:00:03", 2412, -44.0, 40, "Extremely Long Guest Network Name 5G!"),
            ("02:aa:bb:cc:00:04", 5955, -70.0, 0, "")] + [
                ("02:aa:bb:cc:01:%02x" % i, (2412, 5180, 6135)[i % 3], -50.0 - 2 * i, 20, "net-%02d" % i)
                for i in range(count - 4)]


def network_details(source="scan"):
    return {("02:aa:bb:cc:00:01", 5500): {"security": "WPA2/3", "standards": ["n", "ac", "ax"], "streams": 2,
                                          "stations": 7, "clients": 3, "source": source, "vendor": "Ubiquiti Inc."},
            ("02:aa:bb:cc:00:02", 2437): {"security": "Open", "stations": None, "clients": 0, "source": source}}


ROW_Y = bv.IN_Y + 1 + bv.LIST_PITCH + 1        # the first row of a table, under its heading
ROW_X = bv.IN_X + 1                            # the selection mark; the row's text starts a cell further


def row(picture, index, count=45, inverse=False):
    return read(picture, ROW_X, ROW_Y + index * bv.LIST_PITCH, count, inverse)


class WifiViewTests(unittest.TestCase):
    labels = MenuLabels = staticmethod(lambda head: [label for label, _, _ in head.menu_items(head.snapshot())])

    def choose(self, head, label):
        if head.menu is None:
            head.key(bp.BUTTON_C)
        target = self.labels(head).index(label)
        while head.menu != target:
            head.key(bp.BUTTON_DOWN)
        head.key(bp.BUTTON_A)

    def companion(self):
        """An AIO v2 session with the AC1200 scanning beside it."""
        state, engine, head = session()
        state.wifi_enabled = state.wifi_connected = True
        state.aps, state.wifi_details, state.survey_time = networks(), network_details(), time.time() - 75
        return state, engine, head

    def test_the_cards_networks_are_a_page_of_the_badge_beside_the_tuned_receiver(self):
        state, engine, head = self.companion()
        self.assertEqual(title(head.frame()), "LIVE 98.000 MHz")
        self.choose(head, "Wi-Fi networks")
        self.assertEqual(engine.take(), [])                                # the list is there: the receiver stays tuned
        self.assertEqual(state.mode, "LIVE")
        picture = head.frame()
        self.assertEqual(title(picture), "WI-FI NETWORKS")
        self.assertGreaterEqual(find(picture, " 14 networks ", bv.TITLE_Y), 0)
        self.assertEqual(keys(picture), ("details", "scan", "menu"))
        self.assertEqual(read(picture, ROW_X + bc.CELL_W, bv.IN_Y + 1, 44),
                         "SSID                  MHz  dBm SECURITY  STA")
        self.assertEqual(row(picture, 0, inverse=True), ">hangar               5500  -52 WPA2/3     7*")
        self.assertEqual(row(picture, 1), " cafe                 2437  -80 Open       --")
        self.assertEqual(row(picture, 2), " Extremely Long Guest 2412  -44            --")
        self.assertEqual(row(picture, 3)[:22], " (hidden)             ")
        self.assertGreaterEqual(find(picture, "1/14 | 2.4 GHz 6  5 GHz 4  6 GHz 4", bv.IN_B - bc.CELL_H), 0)
        self.assertGreaterEqual(find(picture, "scanned 75s ago", 1, inverse=True, font=bc.BITMAP6), 0)
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("wifi_scan",)])
        state.survey_running = True
        later = time.monotonic() + bv.NOTE_S + 1                           # the note about the button has gone
        self.assertGreaterEqual(find(head.frame(later), "scanning...", 1, inverse=True, font=bc.BITMAP6), 0)
        head.key(bp.BUTTON_B)                                              # one scan at a time
        self.assertEqual(engine.take(), [])
        # The menu marks the page and not the mode under it; another view leaves the page.
        head.key(bp.BUTTON_C)
        marked = [label for label, _, active in head.menu_items(head.snapshot()) if active]
        self.assertEqual(marked, ["Wi-Fi networks"])
        self.choose(head, "Spectrum")
        self.assertEqual(engine.take(), [("mode", "LIVE")])
        self.assertEqual(title(head.frame()), "LIVE 98.000 MHz")

    def test_a_list_without_a_scan_asks_for_one(self):
        state, engine, head = self.companion()
        state.aps, state.wifi_details, state.survey_time = [], {}, 0.0
        self.choose(head, "Wi-Fi networks")
        self.assertEqual(engine.take(), [("wifi_scan",)])
        picture = head.frame()
        self.assertGreaterEqual(find(picture, "No scan yet. B scans.", 61), 0)
        self.assertEqual(keys(picture), ("", "scan", "menu"))
        state.survey_running = True
        self.assertGreaterEqual(find(head.frame(), "A scan is running...", 61), 0)
        state.survey_running, state.survey_time = False, time.time()
        self.assertGreaterEqual(find(head.frame(), "No networks in the last scan. B scans again.", 61), 0)
        head.key(bp.BUTTON_A)                                              # nothing to open
        self.assertIsNone(head.overlay)

    def test_a_card_that_fails_is_named_in_the_top_bar(self):
        state, engine, head = self.companion()
        state.wifi_error = "wlan1 is down"
        self.choose(head, "Wi-Fi networks")
        self.assertGreaterEqual(find(head.frame(), "! wlan1 is down", 1, inverse=True, font=bc.BITMAP6), 0)

    def test_the_selection_is_a_network_and_follows_it(self):
        state, engine, head = self.companion()
        self.choose(head, "Wi-Fi networks")
        head.key(bp.BUTTON_DOWN)
        head.key(bp.BUTTON_DOWN)
        self.assertEqual(head.wifi_selected, ("02:aa:bb:cc:00:03", 2412))
        state.aps = list(reversed(state.aps))                              # another scan, another order
        picture = head.frame()
        self.assertEqual(head.wifi_selected, ("02:aa:bb:cc:00:03", 2412))
        self.assertGreaterEqual(find(picture, "12/14 | ", bv.IN_B - bc.CELL_H), 0)
        self.assertEqual(row(picture, 7, 21, inverse=True), ">Extremely Long Guest")    # scrolled into view
        for _ in range(30):
            head.key(bp.BUTTON_UP, bp.REPEAT)                              # held: it stops at the first row
        self.assertEqual(head.wifi_selected, (state.aps[0][0], state.aps[0][1]))
        state.aps = state.aps[3:]                                          # the network is gone: the first row
        head.frame()
        self.assertEqual(head.wifi_selected, (state.aps[0][0], state.aps[0][1]))

    def test_a_networks_details_open_over_the_list(self):
        state, engine, head = self.companion()
        self.choose(head, "Wi-Fi networks")
        head.key(bp.BUTTON_A)
        self.assertEqual(head.overlay, "network")
        picture = head.frame()
        self.assertGreaterEqual(find(picture, " NETWORK ", 10), 0)
        self.assertEqual(keys(picture), ("close", "close", "close"))
        self.assertEqual(read(picture, 10, 18, 16), "SSID     hangar ")
        self.assertEqual(read(picture, 10, 26, 44), "BSSID    02:aa:bb:cc:00:01 Ubiquiti Inc.    ")
        self.assertEqual(read(picture, 10, 34, 34), "Channel  5500 MHz, 80 MHz wide    ")
        self.assertEqual(read(picture, 10, 50, 17), "Security WPA2/3  ")
        head.key(bp.BUTTON_B)
        self.assertIsNone(head.overlay)
        # A network of which the scan decoded nothing more says so; one that left the list says that.
        head.key(bp.BUTTON_DOWN)
        head.key(bp.BUTTON_DOWN)
        head.key(bp.BUTTON_A)
        picture = head.frame()
        self.assertEqual(read(picture, 10, 18, 30), "SSID    Extremely Long Guest N")
        self.assertGreaterEqual(find(picture, "No further details were decoded.", 18 + 5 * bc.CELL_H), 0)
        state.aps = state.aps[:2]
        self.assertGreaterEqual(find(head.frame(), "That network is no longer listed.", 18), 0)
        head.key(bp.BUTTON_A)                                              # closed: the list has a row again
        head.frame()
        self.assertEqual(head.wifi_selected, ("02:aa:bb:cc:00:01", 5500))

    def test_a_receiver_that_hops_is_held_on_the_highlighted_networks_channel(self):
        state, engine, head = session()
        state.profile, state.mode = AC1200_MONITOR_PROFILE, "WIFI"
        state.aps, state.wifi_details = networks(), network_details("monitor")
        state.wifi_monitor = {"running": True, "rate": 87.4, "error": ""}
        picture = head.frame()
        self.assertEqual(title(picture), "WI-FI NETWORKS")
        self.assertEqual(keys(picture), ("details", "hold", "menu"))
        self.assertGreaterEqual(find(picture, "hopping  87 frames/s", 1, inverse=True, font=bc.BITMAP6), 0)
        self.assertEqual(row(picture, 0, inverse=True), ">hangar               5500  -52 WPA2/3      3")   # the stations seen
        head.key(bp.BUTTON_DOWN)
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("wifi_select", 2437)])
        state.survey_channel, state.wifi_channel_mhz = 6, 2437             # the engine holds it
        picture = head.frame(time.monotonic() + bv.NOTE_S + 1)             # the note about the button has gone
        self.assertEqual(keys(picture)[1], "hop")
        self.assertGreaterEqual(find(picture, "holding 2437 MHz", 1, inverse=True, font=bc.BITMAP6), 0)
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("wifi_select", 0)])
        state.aps, state.survey_channel = [], 0
        self.assertGreaterEqual(find(head.frame(), "No networks heard yet. Beacons arrive as the", 57), 0)
        state.wifi_monitor = {"running": False, "error": "cannot open wlan1"}
        self.assertGreaterEqual(find(head.frame(time.monotonic() + 2 * bv.NOTE_S), "! cannot open wlan1", 1,
                                     inverse=True, font=bc.BITMAP6), 0)

    def test_a_card_that_scans_is_asked_to_scan_again(self):
        state, engine, head = session()
        state.profile, state.mode = AC1200_PROFILE, "WIFI"
        state.aps, state.survey_time = networks(), time.time()
        self.assertEqual(keys(head.frame()), ("details", "scan", "menu"))
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("mode", "WIFI")])                # that receiver's own Wi-Fi key
        self.assertEqual(self.labels(head)[:2], ["Wi-Fi networks", "Bluetooth"])

    def test_the_c5_keeps_its_survey_as_a_page(self):
        state, engine, head = session()
        state.profile = C5_PROFILE
        configure_start(state, "2.4", "PANO")
        state.pano, state.pano_f0, state.pano_f1 = spectrum(4096, 2440.0, 80.0, 2437.0)
        state.aps, state.survey_time = networks(6), time.time() - 5
        self.choose(head, "Wi-Fi networks")
        self.assertEqual(engine.take(), [])
        self.assertEqual(title(head.frame()), "WI-FI NETWORKS")
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("mode", "WIFI")])                # its survey; the view comes back by itself
        state.mode = "WIFI"
        self.assertEqual(title(head.frame()), "WI-FI NETWORKS")
        state.mode = "PANO"
        self.assertEqual(title(head.frame()), "WI-FI NETWORKS")            # the page stays until another view is chosen
        self.choose(head, "Panorama")
        self.assertEqual(title(head.frame())[:8], "PANORAMA")

    def test_another_receivers_tables_are_reached_by_their_mode(self):
        state, engine, head = session()
        state.receiver_profiles = (AIOV2_PROFILE, AC1200_MONITOR_PROFILE)
        self.assertEqual(self.labels(head)[9:11], ["Wi-Fi networks", "Bluetooth"])
        self.choose(head, "Wi-Fi networks")
        self.choose(head, "Bluetooth")
        self.assertEqual(engine.take(), [("mode", "WIFI"), ("mode", "BLE")])
        self.assertIsNone(head.page)

    def test_a_page_whose_receiver_left_the_session_gives_way(self):
        state, engine, head = self.companion()
        self.choose(head, "Wi-Fi networks")
        state.wifi_enabled, state.aps = False, []
        self.assertEqual(title(head.frame()), "LIVE 98.000 MHz")
        self.assertIsNone(head.page)

    def test_the_tables_are_copied_only_for_the_view_that_shows_them(self):
        state, engine, head = self.companion()
        snap = head.snapshot()
        self.assertEqual((snap.aps, snap.wifi_details, snap.devices), ([], {}, {}))
        head.page = "wifi"
        snap = head.snapshot()
        self.assertEqual(snap.aps, state.aps)
        self.assertIsNot(snap.aps, state.aps)                              # the engine goes on changing its own


def advertisers(count=12):
    now = time.time()
    return {("c0:ff:ee:00:00:%02x" % i, bool(i % 2)): {
        "addr": "c0:ff:ee:00:00:%02x" % i, "random": bool(i % 2), "rssi": -40.0 - 3 * i, "last": now - 2 * i,
        "count": 3 + i, "name": ("", "Galaxy Buds2 Pro (Left Earbud)", "Polar H10")[i % 3],
        "vendor": ("Apple, Inc.", "", "Garmin")[i % 3], "kind": ("Apple Nearby", "Fast Pair", "")[i % 3],
        "address_kind": "public"} for i in range(count)}


class BluetoothViewTests(unittest.TestCase):
    def host(self):
        state, engine, head = session()
        state.profile, state.mode = AC1200_MONITOR_PROFILE, "BLE"
        state.bt_devices = advertisers()
        state.bt_status = {"running": True, "scan": "LE", "controller": "hci1", "heard": time.time()}
        return state, engine, head

    def test_the_controllers_advertisers_are_listed_strongest_first(self):
        state, engine, head = self.host()
        picture = head.frame()
        self.assertEqual(title(picture), "BLUETOOTH LE")
        self.assertGreaterEqual(find(picture, " 12 devices ", bv.TITLE_Y), 0)
        self.assertEqual(keys(picture), ("details", "", "menu"))
        self.assertEqual(read(picture, ROW_X + bc.CELL_W, bv.IN_Y + 1, 40), "NAME OR ADDRESS      dBm  AGE ADVERTISES")
        self.assertEqual(row(picture, 0, 43, inverse=True), ">c0:ff:ee:00:00:00    -40   0s Apple Nearby")
        self.assertEqual(row(picture, 1, 40), " Galaxy Buds2 Pro (L  -43   2s Fast Pair")
        self.assertEqual(row(picture, 2, 37), " Polar H10            -46   4s Garmin")       # no kind: the vendor
        self.assertGreaterEqual(find(picture, "1/12 | private addresses change", bv.IN_B - bc.CELL_H), 0)
        self.assertGreaterEqual(find(picture, "passive LE scan", 1, inverse=True, font=bc.BITMAP6), 0)
        head.key(bp.BUTTON_DOWN)
        self.assertEqual(head.ble_selected, ("c0:ff:ee:00:00:01", True))
        head.key(bp.BUTTON_B)                                              # the scan runs: nothing to restart
        self.assertEqual(engine.take(), [])

    def test_a_devices_details_open_over_the_list(self):
        state, engine, head = self.host()
        head.key(bp.BUTTON_DOWN)
        head.key(bp.BUTTON_A)
        self.assertEqual(head.overlay, "device")
        picture = head.frame()
        self.assertGreaterEqual(find(picture, " BLUETOOTH DEVICE ", 10), 0)
        self.assertEqual(read(picture, 10, 18, 35), "Address    c0:ff:ee:00:00:01 public")
        self.assertEqual(read(picture, 10, 26, 41), "Name       Galaxy Buds2 Pro (Left Earbud)")
        head.key(bp.BUTTON_C)
        self.assertIsNone(head.overlay)
        head.key(bp.BUTTON_A)
        state.bt_devices = {}
        self.assertGreaterEqual(find(head.frame(), "That device is no longer listed.", 18), 0)

    def test_a_scan_that_failed_is_named_and_restarted(self):
        state, engine, head = self.host()
        state.bt_devices, state.bt_status = {}, {"running": False, "error": "hci1 does not answer"}
        picture = head.frame()
        self.assertEqual(keys(picture), ("", "restart", "menu"))
        self.assertGreaterEqual(find(picture, "hci1 does not answer", 61), 0)
        self.assertGreaterEqual(find(picture, "! Bluetooth: hci1 does not", 1, inverse=True, font=bc.BITMAP6), 0)
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("bluetooth_retry",)])
        state.bt_status = {"running": True, "heard": time.time() - 90}
        self.assertGreaterEqual(find(head.frame(time.monotonic() + 2 * bv.NOTE_S), "quiet for 90 s", 1, inverse=True, font=bc.BITMAP6), 0)
        state.bt_status = {}
        picture = head.frame(time.monotonic() + 2 * bv.NOTE_S)
        self.assertGreaterEqual(find(picture, "starting the scan...", 1, inverse=True, font=bc.BITMAP6), 0)
        self.assertGreaterEqual(find(picture, "No advertisers heard yet.", 61), 0)

    def test_the_c5s_packet_catcher_lists_what_it_caught(self):
        state, engine, head = session()
        state.profile, state.mode = C5_PROFILE, "BLE"
        now = time.time()
        state.ble_devices = {("aa:bb:cc:00:00:01", False): {
            "addr": "aa:bb:cc:00:00:01", "random": False, "rssi": -31.5, "last": now, "count": 42, "crc_ok": 40,
            "name": "Tracker", "type": "ADV_IND", "chan": 38, "vendor": "Apple"}}
        state.ble_packets, state.ble_channel, state.ble_hop = 4321, 38, True
        picture = head.frame()
        self.assertEqual(title(picture), "BLUETOOTH LE")
        self.assertEqual(keys(picture), ("details", "hold", "menu"))
        self.assertEqual(read(picture, ROW_X + bc.CELL_W, bv.IN_Y + 1, 37), "NAME OR ADDRESS     dBFS  AGE PACKETS")
        self.assertEqual(row(picture, 0, 33, inverse=True), ">Tracker              -32   0s 42")
        self.assertGreaterEqual(find(picture, "1/1 | channel 38, 2426 MHz", bv.IN_B - bc.CELL_H), 0)
        self.assertGreaterEqual(find(picture, "ch 38 hopping  4321 packets", 1, inverse=True, font=bc.BITMAP6), 0)
        head.key(bp.BUTTON_B)
        self.assertEqual(engine.take(), [("control", "t")])
        state.ble_hop = False
        self.assertEqual(keys(head.frame(time.monotonic() + 2 * bv.NOTE_S))[1], "hop")
        head.key(bp.BUTTON_A)
        picture = head.frame()
        self.assertEqual(read(picture, 10, 18, 33), "Address aa:bb:cc:00:00:01 public ")
        self.assertEqual(read(picture, 10, 42, 39), "Packets 42, 40 with a good checksum    ")
        self.assertEqual(read(picture, 10, 50, 30), "PDU     ADV_IND on channel 38 ")

    def test_long_details_are_broken_between_words_under_their_own_column(self):
        lines = bv.detail_rows([("Periodic", "train every 1250 ms on set 0 (announced; this scan does not follow it)"),
                                ("A label that is far too long", "value")], 46)
        self.assertEqual(lines, ["Periodic     train every 1250 ms on set 0",
                                 "             (announced; this scan does not",
                                 "             follow it)",
                                 "A label that value"])
        self.assertTrue(all(len(line) <= 46 for line in lines))


class MenuTests(unittest.TestCase):
    def labels(self, head):
        return [label for label, _, _ in head.menu_items(head.snapshot())]

    def choose(self, head, label):
        """Open the menu, move to the row that starts with `label`, press A."""
        if head.menu is None:
            head.key(bp.BUTTON_C)
        target = next(index for index, name in enumerate(self.labels(head)) if name.startswith(label))
        while head.menu != target:
            head.key(bp.BUTTON_DOWN)
        head.key(bp.BUTTON_A)

    def test_the_menu_lists_what_the_receiver_has_and_marks_what_is_on(self):
        state, engine, head = session()
        head.key(bp.BUTTON_C)
        picture = head.frame()
        self.assertGreaterEqual(find(picture, "MENU 1/18", 10), 0)
        self.assertEqual(read(picture, 46, 18, 12, inverse=True), ">* Spectrum ")
        self.assertEqual(read(picture, 46, bv.MENU_Y + 6 + bv.LIST_PITCH, 11), "   Panorama")
        self.assertEqual(keys(picture), ("choose", "back", "close"))
        self.assertEqual(self.labels(head)[:9], ["Spectrum", "Panorama", "FM radio", "AM voice", "NFM voice",
                                                "USB audio", "LSB audio", "CW audio", "Aircraft"])
        state.profile = C5_PROFILE                                         # no audio or aircraft modes there
        self.assertEqual(self.labels(head)[:5], ["Spectrum", "Panorama", "Wi-Fi networks", "Bluetooth", "Peak hold"])
        self.assertNotIn("Mute the uConsole", self.labels(head))
        state.profile = replace(C5_PROFILE, gain_control=False)           # a spectrum with nothing to switch
        state.mode = "LIVE"
        self.assertIn("Peak hold", self.labels(head))
        self.assertNotIn("Automatic gain", self.labels(head))

    def test_choosing_a_view_posts_its_mode_and_closes_the_menu(self):
        state, engine, head = session()
        self.choose(head, "FM radio")
        self.assertEqual(engine.take(), [("mode", "FM")])
        self.assertIsNone(head.menu)
        self.choose(head, "Aircraft")
        state.mode = "ADSB"
        self.choose(head, "Airband listening")
        self.assertEqual(engine.take(), [("mode", "ADSB"), ("aircraft_listen", True)])

    def test_switches_act_and_keep_the_menu_open(self):
        state, engine, head = session()
        for label, command in (("Peak hold", ("control", "p")), ("Automatic gain", ("gain", 12)),
                               ("Mute the uConsole", ("fm_mute",)), ("Pause", ("control", "SPACE"))):
            self.choose(head, label)
            self.assertEqual(engine.take(), [command])
            self.assertIsNotNone(head.menu)
        state.gain = 12                                                    # the level automatic gain was holding
        self.choose(head, "Automatic gain")
        self.assertEqual(engine.take(), [("gain", None)])                  # the switch turns it back on
        head.key(bp.BUTTON_B)
        self.assertIsNone(head.menu)
        head.key(bp.BUTTON_C)
        head.key(bp.BUTTON_UP)                                             # wraps to the last row
        self.assertEqual(head.menu, len(self.labels(head)) - 1)
        self.assertGreaterEqual(find(head.frame(), ">  About",
                                     bv.MENU_Y + 6 + (bv.MENU_VISIBLE - 1) * bv.LIST_PITCH, inverse=True), 0)
        head.key(bp.BUTTON_C)
        self.assertIsNone(head.menu)

    def test_the_badges_own_settings(self):
        state, engine, head = session()
        seen = []
        for _ in range(len(bv.INTERVALS)):
            self.choose(head, "Picture every")
            seen.append(head.interval_s)
        self.assertEqual(seen, [5.0, 15.0, 60.0, 1.0, 2.0])
        self.assertIn("Picture every 2 s", self.labels(head))
        seen = []
        for _ in range(len(bv.SLEEPS)):
            self.choose(head, "Sleep between")
            seen.append(head.sleep_min)
        self.assertEqual(seen, [1, 5, 15, 60, 0])
        head.key(bp.BUTTON_B)
        dark = head.frame()
        self.choose(head, "White background")
        head.key(bp.BUTTON_B)
        self.assertTrue(head.full_refresh)                                 # so no ghost of the old picture stays
        self.assertTrue(np.array_equal(head.frame(), 1 - dark))
        self.choose(head, "White background")
        head.key(bp.BUTTON_B)
        head.full_refresh = False
        self.choose(head, "Refresh the display")
        self.assertTrue(head.full_refresh)
        self.assertIsNone(head.menu)
        head.full_refresh = False
        head.key(bp.BUTTON_C, bp.LONG)                                     # the same, without the menu
        self.assertTrue(head.full_refresh)
        self.assertEqual(engine.take(), [])

    def test_settings_that_outlive_the_session_are_reported_and_taken_back(self):
        state, engine, head = session()
        changes = []
        head.on_change = lambda: changes.append(head.settings())
        self.choose(head, "Picture every")
        self.choose(head, "White background")
        self.choose(head, "Sleep between")                                 # the badge keeps that one itself
        head.key(bp.BUTTON_B)
        state.mode = "ADSB"
        self.choose(head, "Map range")
        self.assertEqual(changes, [{"interval": 5.0, "white": False, "range_nm": 50},
                                   {"interval": 5.0, "white": True, "range_nm": 50},
                                   {"interval": 5.0, "white": True, "range_nm": 100}])
        later = session()[2]
        later.apply(changes[-1])
        self.assertEqual((later.interval_s, later.invert, bv.RANGES_NM[later.range_index]), (5.0, True, 100))
        # What is no setting is left out, whatever the file held.
        for kept in ({"interval": 3, "white": "yes", "range_nm": 7}, {"interval": None}, [], "nonsense", None):
            later.apply(kept)
        self.assertEqual((later.interval_s, later.invert, bv.RANGES_NM[later.range_index]), (5.0, True, 100))
        # A setting that cannot be kept still applies.
        head.on_change = lambda: 1 / 0
        self.choose(head, "Picture every")
        self.assertEqual((head.interval_s, head.note), (15.0, ""))

    def test_about_shows_the_mark_and_the_link(self):
        state, engine, head = session()
        head.link.update(app="1.0.0", fw="1.23.0", peer="192.168.50.20", rssi=-52, shown=7, shown_ms=930)
        self.choose(head, "About")
        picture = head.frame()
        self.assertGreaterEqual(find(picture, "ABOUT", 10), 0)
        # The mark, five lines high, in the box's top-left corner; five lines stand beside it.
        mark = logo.bitmap(bv.MARK_HEIGHT)
        self.assertEqual(mark.shape, (40, 38))
        self.assertTrue(np.array_equal(picture[18:18 + mark.shape[0], 10:10 + mark.shape[1]], mark))
        beside = 10 + 48                                                   # the mark's seven cells and one more
        self.assertEqual(read(picture, beside, 18, 11), "SPECTRUMHOG")
        self.assertEqual(read(picture, beside, 26, 24), "Receiver: AIO v2 RTL-SDR")
        self.assertEqual(read(picture, beside, 34, 34), "Badge app 1.0.0, firmware 1.23.0  ")
        self.assertEqual(read(picture, beside, 42, 27), "Badge address 192.168.50.20")
        self.assertEqual(read(picture, beside, 50, 20), "Wi-Fi signal -52 dBm")
        # The lines under the mark have the whole width.
        self.assertEqual(read(picture, 10, 58, 22), "Battery: not reported ")
        self.assertEqual(read(picture, 10, 66, 31), "Pictures shown 7, last in 0.9 s")
        self.assertEqual(read(picture, 10, 74, 30), "A picture every 2 s; sleep off")
        self.assertEqual(read(picture, 10, 90, 44), "C: menu; held: clean redraw. A and C: leave.")
        self.assertEqual(keys(picture), ("close", "close", "close"))
        head.key(bp.BUTTON_A)
        self.assertIsNone(head.overlay)

    def test_the_top_bar_names_both_batteries_beside_the_clock(self):
        state, engine, head = session()

        def bar(right):
            """What the bar says on the left, and whether it ends with `right`."""
            picture, start = head.frame(), bc.WIDTH - 3 - 6 * len(right)
            self.assertEqual(read(picture, start, 1, len(right), inverse=True, font=bc.BITMAP6), right)
            return read(picture, 3, 1, (start - 3) // 6, inverse=True, font=bc.BITMAP6).rstrip()

        self.assertEqual(bar("12:34"), "SPECTRUMHOG  AIO v2  25 fps")      # neither battery is known
        # The badge says what feeds it; the computer hog runs on has a battery.
        head.link["supply"] = round(3.92 / bp.SUPPLY_STEP_V)
        head.power = lambda: power.BatteryStatus(capacity=70, status="Discharging", present=True)
        self.assertEqual(bar("badge 78%  hog 70%  12:34"), "AIO v2  25 fps")       # in words, before hog's name
        state.paused = True
        self.assertEqual(bar("badge 78%  hog 70%  12:34"), "SPECTRUMHOG  PAUSED")
        state.paused = False
        head.say("The map needs the receiver's position")                  # more to say: a letter each
        self.assertEqual(bar("  B78% H70% 12:34"), "The map needs the receiver's po")   # cut, two cells clear
        head.note = ""
        # On USB power, charging, and low.
        head.link["supply"] = bp.SUPPLY_USB
        head.power = lambda: power.BatteryStatus(capacity=12, status="Charging", present=True)
        self.assertEqual(bar("badge USB  hog 12%+  12:34"), "AIO v2  25 fps")
        head.link["supply"] = round(3.5 / bp.SUPPLY_STEP_V)
        head.power = lambda: power.BatteryStatus(capacity=12, status="Discharging", present=True)
        self.assertEqual(bar("badge 12%!  hog 12%!  12:34"), "AIO v2  25 fps")
        # Two AAA cells are no lithium cell: their volts are the level. A battery that cannot be read is left out.
        head.link["supply"] = round(2.9 / bp.SUPPLY_STEP_V)
        head.power = lambda: 1 / 0
        self.assertEqual(bar("  badge 2.9V  12:34"), "SPECTRUMHOG  AIO v2  25 fps")
        head.link["supply"] = bp.SUPPLY_UNKNOWN
        self.assertEqual(bar(" " * 12 + "12:34"), "SPECTRUMHOG  AIO v2  25 fps")

    def test_a_lithium_cells_charge_is_read_from_its_volts(self):
        self.assertEqual([bv.cell_percent(volts) for volts in (4.3, 4.1, 4.0, 3.85, 3.7, 3.5, 3.3, 3.29, 2.4)],
                         [100, 100, 90, 68, 42, 12, 0, None, None])
        self.assertEqual(bv.badge_supply(bp.SUPPLY_USB), ("USB", None, False))
        self.assertEqual((bv.badge_supply(bp.SUPPLY_UNKNOWN), bv.badge_supply(None), bv.badge_supply("9")),
                         (None, None, None))
        self.assertEqual(bv.badge_supply(105)[::2], ("2.1V", True))        # two AAA cells, nearly empty
        self.assertEqual(bv.host_supply(power.BatteryStatus(capacity=100, status="Full", present=True)),
                         ("100%", "full", False))
        self.assertIsNone(bv.host_supply(power.BatteryStatus()))           # a desk computer

    def test_about_gives_both_batteries_in_full(self):
        state, engine, head = session()
        for supply, host, line in (
                (round(3.92 / bp.SUPPLY_STEP_V), power.BatteryStatus(capacity=70, status="Charging", present=True),
                 "Battery: badge 78% 3.92 V, hog 70% charging"),
                (bp.SUPPLY_USB, power.BatteryStatus(capacity=100, status="Full", present=True),
                 "Battery: badge on USB, hog 100% full"),
                (round(2.9 / bp.SUPPLY_STEP_V), power.BatteryStatus(), "Battery: badge 2.9V"),
                (None, power.BatteryStatus(capacity=41, status="Discharging", present=True), "Battery: hog 41%")):
            head.link["supply"], head.power = supply, lambda host=host: host
            self.choose(head, "About")
            self.assertEqual(read(head.frame(), 10, 58, 46).rstrip(), line)
            head.key(bp.BUTTON_A)

    def test_about_names_the_network_the_link_runs_on(self):
        state, engine, head = session()
        for net, peer, line in (("own", "10.72.79.2", "Badge 10.72.79.2, hog's own network"),
                                ("shared", "192.168.150.200", "Badge 192.168.150.200, a shared networ")):
            head.link.update(app="1.3.0", fw="1.23.0", peer=peer, net=net)
            self.choose(head, "About")
            self.assertEqual(read(head.frame(), 58, 42, 38).rstrip(), line) # 38 characters stand beside the mark
            head.key(bp.BUTTON_A)

    def test_about_keeps_long_names_inside_the_box(self):
        state, engine, head = session()
        state.device = "A receiver with a name far longer than the column beside the mark"
        head.link.update(app="1.0.0", fw="a-firmware-version-string", peer="192.168.150.200")
        self.choose(head, "About")
        picture = head.frame()
        # The box's double frame is whole: nothing was drawn across it.
        self.assertTrue(picture[12:104, 291].all() and picture[14:102, 289].all())
        self.assertFalse(picture[13:103, 290].any())
        self.assertEqual(read(picture, 58, 26, 38), "Receiver: A receiver with a name far l")
        self.assertFalse(picture[26:34, 58 + 38 * 6:289].any())            # and nothing after the 38th character


class FakeBadge:
    """The Badger 2040 W as the app sees it."""
    can_inflate = True

    class Stop(BaseException):
        """The end of a test's run, as the prompt's interrupt ends one on the badge: no fault of the app's."""

    def __init__(self, port, *, rtc=False, host="", state=None, own="", shared="testnet", on=None):
        self.port, self.rtc, self.host = port, rtc, host
        self.started = time.monotonic()
        self.shown, self.texts, self.held, self.slept = [], [], set(), []
        self.splashes, self.feet = [], []
        self.taps = set()                                                  # went down and up while the app was held up
        self._tap_queue = []
        self.supply = bp.SUPPLY_USB                                        # what feeds it, as the link carries it
        self.state, self.saves = dict(state or {}), 0
        self.own, self.shared = own, shared                                # hog's network and the shared one
        self.on = shared if on is None else on                             # the network the radio is on
        self.air = {shared}                                                # the networks on the air
        self.looks, self.joins = [], []
        self.own_address = "127.0.0.1"                                     # where hog is on its own network
        self.stop = False

    @property
    def wifi(self):
        return bool(self.on)

    @wifi.setter
    def wifi(self, connected):
        self.on = (self.shared or self.own) if connected else ""

    def now(self):
        return int((time.monotonic() - self.started) * 1000)

    def pause(self, milliseconds):
        if self.stop:
            raise self.Stop()
        time.sleep(milliseconds / 1000)

    def uid(self):
        return "e6614c311b7a6f21"

    def battery(self):
        return self.supply

    def firmware(self):
        return "1.23.0"

    def woke_by_rtc(self):
        return self.rtc

    def woke_by_button(self):
        return False

    def pressed(self):
        """Buttons held now, and one tap the app missed, oldest first.

        Two taps reported together were read as A and C held at once, which
        is the shortcut that leaves and which drops both.
        """
        if self.stop:
            raise self.Stop()
        if isinstance(self.taps, set):
            self._tap_queue.extend(sorted(self.taps))
        else:
            self._tap_queue.extend(self.taps)
        self.taps = set()
        down = set(self.held)
        if self._tap_queue:
            button = self._tap_queue[0]
            other = app.BUTTON_C if button == app.BUTTON_A else app.BUTTON_A if button == app.BUTTON_C else None
            if button not in down and (other is None or other not in down):
                down.add(self._tap_queue.pop(0))
        return down

    def down(self):
        if self.stop:
            raise self.Stop()
        return set(self.held)

    def waiting(self):
        return bool(self._tap_queue)

    def quiet(self):
        self.taps = set()
        self._tap_queue = []

    def blink(self):
        pass

    def show(self, data, mode):
        self.shown.append((bytes(data), mode))

    def splash(self, detail):
        self.splashes.append(detail)

    def text(self, title, detail, foot=""):
        self.texts.append((title, detail))
        self.feet.append(foot)

    def own_network(self):
        return self.own

    def own_host(self):
        return self.own_address, self.port

    def wifi_name(self):
        return self.shared

    def wifi_connected(self):
        return bool(self.on)

    def wifi_on(self):
        return self.on

    def wifi_heard(self, name, looks):
        self.looks.append((name, looks))
        return name in self.air

    def wifi_join(self, name, timeout_ms):
        self.joins.append(name)
        self.on = name if name in self.air else ""
        return bool(self.on)

    def wifi_problem(self):
        return "network %s not found" % (self.joins[-1] if self.joins else self.shared)

    def rssi(self):
        return -48

    def configured_host(self):
        return self.host, self.port

    def _broadcasts(self):
        return ["127.0.0.1"]

    discover = app.Hardware.discover

    def open(self, target):
        return socket.create_connection(target, 5)

    def sleep(self, minutes):
        self.slept.append(minutes)
        self.rtc = True                                                    # the next start is the alarm's

    def load_state(self):
        return dict(self.state)

    def save_state(self, state):
        self.state, self.saves = dict(state), self.saves + 1


class LinkTests(unittest.TestCase):
    """The app on the badge against the server, over the loopback interface."""

    def test_badge_recovers_from_damaged_sleep_state(self):
        badge = app.Badge(FakeBadge(0, state={"sleep": "invalid"}))
        self.assertEqual((badge.saved["sleep"], badge.policy["sleep"]), (0, 0))

    def test_badge_finishes_short_socket_writes_and_detects_a_closed_link(self):
        badge = app.Badge(FakeBadge(0))
        chunks = []

        def write(view):
            chunks.append(bytes(view[:2]))
            return len(chunks[-1])

        badge.sock = mock.Mock(write=write)
        badge.send(b"hello")
        self.assertEqual(b"".join(chunks), b"hello")
        badge.sock.write = lambda view: 0
        with self.assertRaises(app.LinkError):
            badge.send(b"hello")

    def test_server_drops_a_link_that_returns_a_zero_length_write(self):
        badge = mock.Mock()
        badge.sock.send.side_effect = [0, 5]
        with mock.patch.object(self.server, "_drop") as drop:
            self.assertFalse(self.server._send(badge, b"hello"))
        badge.sock.send.assert_called_once()
        drop.assert_called_once()

    def setUp(self):
        self.patches = [(badge_server, "KEY_SETTLE_S", 0.05), (badge_server, "IDLE_PING_S", 0.3)]
        for owner, name, value in self.patches:
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)
        self.state, self.engine, self.head = session()
        self.head.interval_s = 0.2
        self.log = []
        self.server = badge_server.BadgeServer(self.head, port=0, host="127.0.0.1", log=self.log.append)
        self.server.paired_name = "hog-1a2b"
        self.server.start()
        self.addCleanup(self.server.close)
        self.badges = []

    def badge(self, **options):
        hal = FakeBadge(self.server.port, **options)
        badge = app.Badge(hal)

        def run():
            with contextlib.suppress(FakeBadge.Stop):
                badge.run()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.badges.append((hal, thread))
        self.addCleanup(self.stop, hal, thread, badge)
        return hal, badge

    @staticmethod
    def stop(hal, thread, badge=None):
        hal.stop = True
        thread.join(timeout=3.0)
        if badge is not None:
            badge.close()

    def wait(self, condition, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.01)
        return bool(condition())

    def press(self, hal, button, seconds=0.06):
        hal.held = {button}
        time.sleep(seconds)
        hal.held = set()

    def test_the_badge_finds_hog_and_shows_its_picture(self):
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.shown))
        data, mode = hal.shown[0]
        self.assertEqual(mode, bp.FULL)                                    # the first picture clears the screen
        picture = bc.unpack(data)
        self.assertEqual(title(picture), "LIVE 98.000 MHz")
        self.assertEqual(hal.texts, [])                                    # joined and found: nothing to say
        self.assertEqual(hal.splashes, ["Looking for hog"])                # the start screen, once
        self.assertTrue(self.wait(lambda: self.head.link.get("shown")))
        self.assertEqual((self.head.link["app"], self.head.link["fw"], self.head.link["peer"], self.head.link["rssi"]),
                         (app.VERSION, "1.23.0", "127.0.0.1", -48))
        self.assertIn("Badge 127.0.0.1 connected (app %s)" % app.VERSION, self.log)
        self.assertTrue(self.server.connected)

    def test_the_terminal_is_told_how_the_link_is_doing(self):
        status = self.server.status()
        self.assertEqual((status["state"], status["wake_in"], status["late"]), ("waiting", None, False))
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: self.head.link.get("shown")))
        status = self.server.status()
        self.assertEqual((status["state"], status["app"], status["peer"], status["net"], status["rssi"],
                          status["supply"]), ("connected", app.VERSION, "127.0.0.1", "shared", -48, bp.SUPPLY_USB))
        self.assertLess(status["for_s"], 5.0)
        self.assertEqual(list(self.server.notices), ["Badge connected over a shared network"])
        self.press(hal, bp.BUTTON_UP)
        self.assertTrue(self.wait(lambda: self.server.status().get("keys") == 1))
        self.stop(hal, self.badges[-1][1], badge)                          # switched off, or out of reach
        self.assertTrue(self.wait(lambda: self.server.status()["state"] == "waiting"))
        self.assertEqual(len(self.server.notices), 2)
        self.assertTrue(self.server.notices[1].startswith("Badge link lost: "))
        self.assertEqual(self.server.status()["app"], app.VERSION)         # what it last said of itself is kept
        hal, badge = self.badge()                                          # and it is news when it is back
        self.assertTrue(self.wait(lambda: self.server.status()["state"] == "connected"))
        self.assertEqual(list(self.server.notices)[2:], ["Badge connected over a shared network"])

    def test_a_badge_asleep_is_expected_back_and_missed_when_it_stays_away(self):
        self.addCleanup(setattr, badge_server, "OVERDUE_S", badge_server.OVERDUE_S)
        badge = app.Badge(FakeBadge(self.server.port))
        self.addCleanup(badge.close)
        badge.connect()
        self.assertTrue(self.wait(lambda: self.server.status()["state"] == "connected"))
        badge.farewell(5)
        self.assertTrue(self.wait(lambda: self.server.status()["state"] == "asleep"))
        status = self.server.status()
        self.assertFalse(status["late"])
        self.assertAlmostEqual(status["wake_in"], 300.0, delta=3.0)
        # A wake for one picture lasts seconds: its goodbye is no news in the terminal.
        self.assertEqual(list(self.server.notices), ["Badge connected over a shared network"])
        badge_server.OVERDUE_S = -400.0                                    # as if its five minutes and the grace had passed
        self.assertTrue(self.wait(lambda: self.server.status()["late"]))
        self.assertTrue(self.wait(lambda: len(self.server.notices) == 2))
        self.assertEqual(self.server.notices[1], "Badge did not come back from its sleep")
        time.sleep(0.3)
        self.assertEqual(self.log.count("Badge did not come back from its sleep"), 1)      # said once
        back = app.Badge(FakeBadge(self.server.port, rtc=True))
        self.addCleanup(back.close)
        back.connect()
        self.assertTrue(self.wait(lambda: self.server.status()["state"] == "connected"))
        self.assertEqual(list(self.server.notices)[2:], ["Badge connected over a shared network"])

    def test_a_badge_that_was_in_use_says_when_it_goes_to_sleep_and_is_expected_back(self):
        self.addCleanup(setattr, badge_server, "AWAKE_S", badge_server.AWAKE_S)
        badge_server.AWAKE_S = 0.0
        badge = app.Badge(FakeBadge(self.server.port))
        self.addCleanup(badge.close)
        badge.connect()
        self.assertTrue(self.wait(lambda: self.server.status()["state"] == "connected"))
        badge.farewell(15)
        self.assertTrue(self.wait(lambda: self.server.status()["state"] == "asleep"))
        self.assertEqual(list(self.server.notices), ["Badge connected over a shared network",
                                                     "Badge asleep, back in 15 min"])
        back = app.Badge(FakeBadge(self.server.port, rtc=True))
        self.addCleanup(back.close)
        back.connect()
        self.assertTrue(self.wait(lambda: self.server.status()["state"] == "connected"))
        self.assertEqual(len(self.server.notices), 2)                      # back as announced: nothing to say
        # A goodbye that names no time is a sleep without a due time, never a late one.
        back.send(app.message(app.BYE, b'{"sleep": "soon"}'))
        self.assertTrue(self.wait(lambda: self.server.status()["state"] == "asleep"))
        self.assertEqual((self.server.status()["wake_in"], self.server.status()["late"]), (None, False))

    def test_a_picture_that_did_not_change_is_not_sent_again(self):
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.shown))
        time.sleep(1.0)                                                    # five intervals, and pings between
        self.assertEqual(len(hal.shown), 1)
        self.assertTrue(self.server.connected)
        self.state.centre_mhz = 98.1
        self.assertTrue(self.wait(lambda: len(hal.shown) == 2))
        self.assertEqual(hal.shown[1][1], bp.FAST)
        self.assertEqual(title(bc.unpack(hal.shown[1][0])), "LIVE 98.100 MHz")

    def test_ghosts_are_cleared_when_there_are_any(self):
        self.addCleanup(setattr, badge_server, "FULL_EVERY_S", badge_server.FULL_EVERY_S)
        badge_server.FULL_EVERY_S = 0.6
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.shown))
        time.sleep(1.2)                                                    # nothing changed: nothing to clear
        self.assertEqual([mode for _, mode in hal.shown], [bp.FULL])
        self.state.centre_mhz = 98.1                                       # a fast update, and its ghosts
        self.assertTrue(self.wait(lambda: len(hal.shown) >= 3))
        self.assertEqual([mode for _, mode in hal.shown[:3]], [bp.FULL, bp.FAST, bp.FULL])
        self.assertEqual(hal.shown[1][0], hal.shown[2][0])                 # the same picture, drawn cleanly
        time.sleep(1.0)
        self.assertEqual(len(hal.shown), 3)

    def test_a_button_is_applied_and_answered_at_once(self):
        self.head.interval_s = 60.0
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.shown))
        self.press(hal, app.BUTTON_UP)
        self.assertTrue(self.wait(lambda: self.engine.posted))
        self.assertEqual(self.engine.posted, [("control", "RIGHT")])
        self.press(hal, app.BUTTON_C)
        self.assertTrue(self.wait(lambda: len(hal.shown) >= 2))
        data, mode = hal.shown[1]
        self.assertEqual(mode, bp.TURBO)                                   # a button's picture is the quick kind
        self.assertGreaterEqual(find(bc.unpack(data), "MENU 1/18", 10), 0)
        # ... and when the buttons rest it is drawn again without the ghosts a quick update leaves.
        self.assertTrue(self.wait(lambda: len(hal.shown) >= 3))
        self.assertEqual(hal.shown[2], (data, bp.FAST))
        time.sleep(0.5)
        self.assertEqual(len(hal.shown), 3)                                # once
        self.press(hal, app.BUTTON_C, seconds=app.LONG_MS / 1000 + 0.2)   # held: clear the ghosting
        self.assertTrue(self.wait(lambda: hal.shown[-1][1] == bp.FULL))
        self.assertIsNone(self.head.menu)

    def test_a_badge_asleep_between_pictures_wakes_for_one(self):
        self.addCleanup(setattr, badge_server, "IDLE_BEFORE_SLEEP_S", badge_server.IDLE_BEFORE_SLEEP_S)
        badge_server.IDLE_BEFORE_SLEEP_S = 0
        self.head.sleep_min = 5
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: len(hal.slept) >= 2))
        self.assertEqual(hal.slept[:2], [5, 5])
        # The first start showed the picture; the alarm's start found it unchanged and showed nothing.
        self.assertEqual(len(hal.shown), 1)
        self.assertTrue(any(line.endswith("asleep for 5 min") for line in self.log))
        self.state.centre_mhz = 99.0
        shown = len(hal.shown)
        self.assertTrue(self.wait(lambda: len(hal.shown) > shown))
        self.assertEqual(hal.shown[-1][1], bp.FAST)                        # no flash for a badge that kept its picture
        self.assertEqual(title(bc.unpack(hal.shown[-1][0])), "LIVE 99.000 MHz")
        self.assertEqual(hal.texts, [])

    def test_a_badge_someone_woke_stays_up_from_its_first_picture(self):
        self.addCleanup(setattr, badge_server, "IDLE_BEFORE_SLEEP_S", badge_server.IDLE_BEFORE_SLEEP_S)
        badge_server.IDLE_BEFORE_SLEEP_S = 1
        self.head.sleep_min = 5
        hal = FakeBadge(self.server.port)
        badge = app.Badge(hal)
        badge.last_key -= 60_000                                           # joining and searching took a while

        def run():
            with contextlib.suppress(FakeBadge.Stop):
                badge.run(cycles=1)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(self.stop, hal, thread, badge)
        self.assertTrue(self.wait(lambda: hal.shown))
        time.sleep(0.5)
        self.assertEqual(hal.slept, [])                                    # the idle time starts at the picture
        self.assertTrue(self.wait(lambda: hal.slept == [5], timeout=4.0))

    def test_the_badge_sleeps_only_after_hog_heard_it_say_so(self):
        hal = FakeBadge(self.server.port)
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.connect()
        started = time.monotonic()
        badge.farewell(5)                                                  # returns when hog closed the connection
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertTrue(self.wait(lambda: any(line.endswith("asleep for 5 min") for line in self.log)))
        # A hog that is gone does not keep the badge awake for long, and is no error.
        other = app.Badge(FakeBadge(self.server.port))
        other.sock, other.poller = socket.socket(), app.select.poll()
        self.addCleanup(other.sock.close)
        started = time.monotonic()
        other.farewell(5)
        self.assertLess(time.monotonic() - started, 4.0)

    def test_a_badge_that_wakes_to_no_hog_says_so_once_and_sleeps_on(self):
        self.server.close()
        # It woke on its clock; the power was off, so all it knows is its note.
        hal = FakeBadge(self.server.port, rtc=True, state={"sleep": 5, "lost": False})
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.run(cycles=3)
        self.assertEqual(hal.slept, [5, 5, 5])                             # no staying up to try again
        self.assertEqual(hal.splashes, [])                                 # a wake by the clock keeps the picture
        self.assertEqual(len(hal.texts), 1)                                # and the stale picture is replaced once
        self.assertEqual(hal.texts[0][0], "No link to hog")
        self.assertNotIn("Asleep", hal.texts[0][1])                        # why, in the room the reason has ...
        self.assertEqual(hal.feet, ["Asleep; trying again every 5 min. Any button wakes it."])   # ... and what now
        self.assertEqual((hal.state, hal.saves), ({"sleep": 5, "lost": True}, 1))
        # The next wake starts from the note alone and has nothing new to say or to write.
        again = FakeBadge(self.server.port, rtc=True, state=hal.state)
        badge = app.Badge(again)
        self.addCleanup(badge.close)
        badge.run(cycles=2)
        self.assertEqual((again.slept, again.texts, again.saves), ([5, 5], [], 0))
        # hog is back: the display holds words, so the badge asks for a whole picture and forgets the loss.
        self.server = badge_server.BadgeServer(self.head, port=hal.port, host="127.0.0.1", log=self.log.append)
        self.server.start()
        self.head.sleep_min = 5
        badge.run(cycles=1)
        self.assertEqual([mode for _, mode in again.shown], [bp.FULL])
        self.assertEqual((again.state, again.slept), ({"sleep": 5, "lost": False}, [5, 5, 5]))

    def test_a_badge_left_alone_without_a_link_stops_trying_until_its_next_wake(self):
        self.addCleanup(setattr, app, "QUIET_MS", app.QUIET_MS)
        app.QUIET_MS = 0
        self.server.close()
        hal = FakeBadge(self.server.port, state={"sleep": 15})
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.wait = lambda milliseconds: None
        badge.policy["idle"] = 0
        badge.run(cycles=2)
        self.assertEqual(hal.slept, [15, 15])
        # With sleeping switched off the badge keeps trying, and only says what is wrong.
        awake = FakeBadge(self.server.port)
        badge = app.Badge(awake)
        self.addCleanup(badge.close)
        badge.wait = lambda milliseconds: None
        badge.policy["idle"] = 0
        badge.run(cycles=3)
        self.assertEqual((awake.slept, len(awake.texts), awake.saves), ([], 1, 0))

    def test_the_sleep_setting_is_remembered_across_power_off(self):
        self.head.sleep_min = 15
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.state.get("sleep") == 15))
        self.assertEqual(hal.saves, 1)
        self.head.sleep_min = 0
        self.assertTrue(self.wait(lambda: hal.state.get("sleep") == 0))
        time.sleep(0.8)                                                    # pings and pictures write nothing
        self.assertEqual(hal.saves, 2)

    def test_a_new_session_takes_over_the_sleep_setting_the_badge_kept(self):
        hal, badge = self.badge(state={"sleep": 15})
        self.assertTrue(self.wait(lambda: self.head.sleep_min == 15))
        self.assertTrue(self.wait(lambda: badge.policy.get("sleep") == 15))
        # Switched off in the menu, it stays off when the badge comes back.
        self.head.sleep_min = 0
        self.assertTrue(self.wait(lambda: hal.state.get("sleep") == 0))
        hal.state["sleep"] = 15
        badge.saved["sleep"] = 15
        badge.sock.close()
        self.assertTrue(self.wait(lambda: sum(" connected (app " in line for line in self.log) == 2, timeout=8.0))
        time.sleep(0.3)
        self.assertEqual(self.head.sleep_min, 0)

    def test_a_setting_made_in_this_session_is_not_replaced_by_the_badges(self):
        self.head.sleep_min = 5
        hal, badge = self.badge(state={"sleep": 60})
        self.assertTrue(self.wait(lambda: badge.policy.get("sleep") == 5))
        self.assertEqual(self.head.sleep_min, 5)
        self.assertTrue(self.wait(lambda: hal.state.get("sleep") == 5))

    def test_the_sleep_setting_reaches_a_connected_badge(self):
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.shown))
        self.assertEqual(badge.policy, {"sleep": 0, "idle": badge_server.IDLE_BEFORE_SLEEP_S, "proto": 1,
                                        "name": socket.gethostname()[:32]})
        self.head.sleep_min = 15
        self.assertTrue(self.wait(lambda: badge.policy["sleep"] == 15))
        self.assertEqual(hal.slept, [])                                    # a minute after the last button, not now

    def test_a_lost_link_is_retried_quietly_then_named_once(self):
        self.addCleanup(setattr, app, "QUIET_MS", app.QUIET_MS)
        app.QUIET_MS = 300
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.shown))
        self.server.close()
        self.assertTrue(self.wait(lambda: hal.texts, timeout=8.0))
        self.assertEqual(hal.texts[0][0], "No link to hog")
        time.sleep(2.5)                                                    # another attempt: the same words stay
        self.assertEqual(len(hal.texts), 1)
        self.server = badge_server.BadgeServer(self.head, port=hal.port, host="127.0.0.1", log=self.log.append)
        self.server.start()
        self.assertTrue(self.wait(lambda: len(hal.shown) >= 2, timeout=8.0))
        self.assertEqual(hal.shown[-1][1], bp.FULL)                        # over the words: a clean picture

    def test_a_short_loss_of_the_link_keeps_the_picture(self):
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.shown))
        # Until the server receives SHOWN, it must redraw the whole picture on reconnect.
        self.assertTrue(self.wait(lambda: self.head.link.get("shown") == 1))
        badge.sock.close()                                                 # the network drops the connection
        self.state.centre_mhz = 98.3
        self.assertTrue(self.wait(lambda: len(hal.shown) >= 2, timeout=8.0))
        self.assertEqual(hal.shown[1][1], bp.FAST)                         # no slow redraw: nothing was lost
        self.assertEqual(title(bc.unpack(hal.shown[1][0])), "LIVE 98.300 MHz")
        self.assertEqual(hal.texts, [])
        self.assertEqual(sum(" connected (app " in line for line in self.log), 2)

    def test_the_start_screen_names_the_network_and_is_not_redrawn_to_say_it_again(self):
        hal = FakeBadge(self.server.port, on="")
        badge = app.Badge(hal)

        def run():
            with contextlib.suppress(FakeBadge.Stop):
                badge.run()

        thread = threading.Thread(target=run, daemon=True)
        self.addCleanup(self.stop, hal, thread, badge)
        thread.start()
        self.assertTrue(self.wait(lambda: hal.shown))
        self.assertEqual(hal.splashes, ["Joining Wi-Fi testnet"])
        self.assertEqual(hal.texts, [])                                    # e-paper: one screen, then the picture
        self.assertEqual(hal.shown[0][1], bp.FULL)                         # which clears the start screen whole
        self.assertEqual((hal.joins, hal.looks), (["testnet"], []))        # one network: nothing to look for first

    def test_a_failure_replaces_the_start_screen_at_once(self):
        self.server.close()
        hal = FakeBadge(self.server.port)
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.wait = lambda milliseconds: None
        badge.run(cycles=2)
        self.assertEqual(hal.splashes, ["Looking for hog"])
        self.assertEqual(len(hal.texts), 1)                                # within QUIET_MS: words were up already
        self.assertEqual(hal.texts[0][0], "No link to hog")

    def test_a_badge_someone_woke_to_no_hog_says_again_that_it_sleeps(self):
        self.server.close()
        # The note says the display holds the words of a lost link; then a button woke the badge,
        # and its start screen replaced them.
        hal = FakeBadge(self.server.port, state={"sleep": 5, "lost": True})
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.wait = lambda milliseconds: None
        badge.policy["idle"] = 0
        badge.run(cycles=2)
        self.assertEqual(hal.splashes, ["Looking for hog"])
        self.assertEqual(hal.slept, [5, 5])
        self.assertEqual(hal.feet, ["Asleep; trying again every 5 min. Any button wakes it."])   # once, not twice
        self.assertEqual((hal.state, hal.saves), ({"sleep": 5, "lost": True}, 0))                 # nothing new to note

    def test_a_badge_that_wakes_to_find_sleeping_switched_off_stays_up(self):
        self.addCleanup(setattr, app, "QUIET_MS", app.QUIET_MS)
        app.QUIET_MS = 0
        self.server._greeted = True                                        # "off" is this session's own setting
        hal, badge = self.badge(rtc=True, state={"sleep": 5, "lost": False})
        self.assertTrue(self.wait(lambda: hal.state.get("sleep") == 0))
        self.assertTrue(self.wait(lambda: hal.shown))
        time.sleep(0.4)
        self.assertEqual(hal.slept, [])
        self.assertFalse(badge.woke_by_rtc)                                # no longer up for one picture only
        self.server.close()
        self.assertTrue(self.wait(lambda: hal.texts, timeout=8.0))         # and it says so when the link is lost
        self.assertEqual(hal.texts[0][0], "No link to hog")

    def test_a_fault_that_is_no_lost_link_is_named_and_tried_again(self):
        hal = FakeBadge(self.server.port)
        faults = [OSError(5, "EIO"), MemoryError("memory allocation failed")]
        on = hal.wifi_on

        def radio():
            if faults:
                raise faults.pop(0)                                        # the radio's driver, then the heap
            return on()

        hal.wifi_on = radio
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.wait = lambda milliseconds: None
        badge.run(cycles=2)                                                # the app is still running
        self.assertEqual(hal.texts, [("No link to hog", "OSError: [Errno 5] EIO"),
                                     ("No link to hog", "MemoryError: memory allocation failed")])
        badge.connect()
        self.assertTrue(self.wait(lambda: self.server.connected))

    def test_a_tap_made_before_the_link_was_up_is_not_sent_to_hog(self):
        hal = FakeBadge(self.server.port)
        hal.taps = {app.BUTTON_B}                                          # tapped while the badge was joining
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.connect()
        self.assertEqual(hal.taps, set())
        for _ in range(3):
            badge.keys()
        self.assertTrue(self.wait(lambda: self.server.connected))
        time.sleep(0.2)
        self.assertEqual(self.engine.posted, [])

    def test_a_tap_made_while_the_display_updated_is_sent(self):
        self.head.interval_s = 60.0
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.shown))
        hal.taps = {app.BUTTON_UP}                                         # down and up again before the app looked
        self.assertTrue(self.wait(lambda: self.engine.posted))
        self.assertEqual(self.engine.posted, [("control", "RIGHT")])
        hal.taps = {app.BUTTON_C}                                          # A, B and C act when let go: the next look
        self.assertTrue(self.wait(lambda: self.head.menu is not None))

    def test_taps_during_an_update_act_in_the_order_they_happened(self):
        self.head.interval_s = 60.0
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: hal.shown))
        hal.taps = [app.BUTTON_UP, app.BUTTON_C]                          # up, then the menu, while the glass changed
        self.assertTrue(self.wait(lambda: self.head.menu is not None))
        self.assertEqual(self.engine.posted, [("control", "RIGHT")])      # up acted before the menu took the buttons

    def test_a_picture_that_was_on_its_way_when_the_link_broke_is_followed_by_a_whole_one(self):
        self.head.interval_s = 60.0
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: self.head.link.get("shown") == 1))
        server_side = self.server._badge
        # hog sent a picture and never heard of it: the display may hold it, or still the one before.
        server_side.awaiting = (server_side.sequence, server_side.shown, time.monotonic())
        badge.sock.close()
        self.assertTrue(self.wait(lambda: len(hal.shown) >= 2, timeout=8.0))
        self.assertEqual(hal.shown[1][1], bp.FULL)

    def test_a_picture_the_badge_kept_is_not_counted_as_one_shown(self):
        self.addCleanup(setattr, badge_server, "IDLE_BEFORE_SLEEP_S", badge_server.IDLE_BEFORE_SLEEP_S)
        badge_server.IDLE_BEFORE_SLEEP_S = 0
        self.head.sleep_min = 5
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: len(hal.slept) >= 3))            # one picture, then wakes that kept it
        self.assertEqual((len(hal.shown), self.head.link["shown"]), (1, 1))

    def test_the_badge_says_what_feeds_it_and_the_picture_shows_it(self):
        self.head.power = lambda: power.BatteryStatus(capacity=70, status="Discharging", present=True)
        hal, badge = self.badge()
        hal.supply = round(3.92 / bp.SUPPLY_STEP_V)
        self.assertTrue(self.wait(lambda: self.head.link.get("supply") == 196))    # with a picture or a ping's answer
        # The greeting can deliver the supply before the first picture.
        self.assertTrue(self.wait(lambda: hal.shown and find(
            bc.unpack(hal.shown[-1][0]), "badge 78%  hog 70%  12:34", 1, True, bc.BITMAP6) >= 0))
        # The reading wanders; the level only falls while a battery feeds the badge ...
        shown = len(hal.shown)
        hal.supply = 198
        time.sleep(1.0)
        self.assertEqual((self.head.link["supply"], len(hal.shown)), (196, shown))
        hal.supply = 191
        self.assertTrue(self.wait(lambda: self.head.link["supply"] == 191))
        # ... and USB power, or a fresh battery, is believed at once.
        hal.supply = bp.SUPPLY_USB
        self.assertTrue(self.wait(lambda: self.head.link["supply"] == bp.SUPPLY_USB))
        hal.supply = 205
        self.assertTrue(self.wait(lambda: self.head.link["supply"] == 205))

    def test_a_reading_is_steadied(self):
        steady = badge_server.steady_supply
        self.assertEqual([steady(None, 190), steady(190, 192), steady(190, 189), steady(190, 195), steady(190, 254),
                          steady(254, 180), steady(190, 255), steady(None, 255), steady(190, None), steady(190, "x")],
                         [190, 190, 189, 195, 254, 180, 190, 255, 190, 190])

    def test_an_app_that_does_not_say_what_feeds_it_shows_no_level(self):
        self.head.link["supply"] = 190                                     # left by a newer app's connection
        sock = self.client()
        hello = {"proto": bp.VERSION, "app": "1.4.0", "uid": "old", "w": bc.WIDTH, "h": bc.HEIGHT, "format": bc.FORMAT}
        sock.sendall(bp.json_message(bp.HELLO, hello))
        self.assertTrue(self.wait(lambda: self.server.connected))
        self.assertIsNone(self.head.link["supply"])
        sock.sendall(bp.message(bp.PONG))                                  # its answer to a ping carries nothing
        sock.sendall(bp.shown_message(1, 900))
        time.sleep(0.3)
        self.assertTrue(self.server.connected)
        self.assertIn(self.head.link["supply"], (None, bp.SUPPLY_UNKNOWN))
        self.assertIsNone(bv.badge_supply(self.head.link["supply"]))

    def test_no_network_says_so(self):
        hal = FakeBadge(self.server.port, on="")
        hal.air = set()
        badge = app.Badge(hal)
        with self.assertRaises(app.LinkError) as raised:
            badge.connect()
        self.assertEqual(str(raised.exception), "Wi-Fi: network testnet not found")
        self.assertEqual(hal.texts, [("Joining Wi-Fi", "testnet")])

    def test_a_badge_without_a_network_says_how_to_give_it_one(self):
        hal = FakeBadge(self.server.port, shared="", on="")
        hal.wifi_join = lambda name, timeout_ms: self.fail("tried to join although no network is named")
        badge = app.Badge(hal)
        badge.wait = lambda milliseconds: None
        badge.run(cycles=2)
        self.assertEqual(hal.splashes, [""])                               # nothing to join: the mark alone
        self.assertEqual(len(hal.texts), 1)                                # said once, not redrawn every try
        self.assertEqual(hal.texts[0][0], "Not paired with hog")
        self.assertIn("tools/badger_install.py --run", hal.texts[0][1])

    # ------------------------------------------------- hog's own network
    def own(self, **options):
        """A badge paired with hog's network; nothing joined yet."""
        options.setdefault("shared", "")
        hal = FakeBadge(self.server.port, own="hog-1a2b", on="", **options)
        hal.air = {"hog-1a2b"}
        hal.discover = lambda *_: self.fail("searched for hog on hog's own network")
        return hal

    def test_hogs_own_network_is_joined_and_hog_is_not_searched_for(self):
        hal = self.own()
        badge = app.Badge(hal)

        def run():
            with contextlib.suppress(FakeBadge.Stop):
                badge.run()

        thread = threading.Thread(target=run, daemon=True)
        self.addCleanup(self.stop, hal, thread, badge)
        thread.start()
        self.assertTrue(self.wait(lambda: hal.shown))
        self.assertEqual(hal.splashes, ["Looking for hog-1a2b"])
        self.assertEqual((hal.looks, hal.joins), ([("hog-1a2b", 2)], ["hog-1a2b"]))
        self.assertEqual(hal.texts, [])
        self.assertTrue(self.wait(lambda: self.head.link.get("net")))
        self.assertEqual(self.head.link["net"], "own")

    def test_a_badge_on_a_shared_network_says_so(self):
        hal, badge = self.badge()
        self.assertTrue(self.wait(lambda: self.head.link.get("net")))
        self.assertEqual(self.head.link["net"], "shared")

    def test_hogs_own_network_comes_first_when_both_are_on_the_air(self):
        hal = self.own(shared="testnet")
        hal.air = {"hog-1a2b", "testnet"}
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.greet()
        badge.connect()
        self.assertEqual(hal.splashes, ["Looking for hog-1a2b or testnet"])
        self.assertEqual((badge.net, hal.joins), ("own", ["hog-1a2b"]))

    def test_the_shared_network_serves_while_hogs_own_is_not_on_the_air(self):
        hal = self.own(shared="testnet")
        hal.air = {"testnet"}
        hal.discover = FakeBadge.discover.__get__(hal)                     # on a shared network hog is searched for
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.connect()
        self.assertEqual((badge.net, hal.looks, hal.joins), ("shared", [("hog-1a2b", 2)], ["testnet"]))

    def test_a_badge_on_the_shared_network_moves_over_when_hogs_own_has_come_up(self):
        hal = self.own(shared="testnet")
        hal.on, hal.air = "testnet", {"testnet"}
        hal.discover = FakeBadge.discover.__get__(hal)
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.connect()
        self.assertEqual((badge.net, hal.joins, hal.on), ("shared", [], "testnet"))     # looked, and stayed
        badge.close()
        hal.air = {"testnet", "hog-1a2b"}
        hal.discover = lambda *_: self.fail("searched for hog on hog's own network")
        badge.connect()
        self.assertEqual((badge.net, hal.joins, hal.on), ("own", ["hog-1a2b"], "hog-1a2b"))
        badge.close()
        badge.connect()                                                    # on hog's network: no look, no join
        self.assertEqual((len(hal.looks), hal.joins), (2, ["hog-1a2b"]))

    def test_a_paired_badge_says_when_hogs_network_is_not_on_the_air(self):
        hal = self.own()
        hal.air = set()
        badge = app.Badge(hal)
        with self.assertRaises(app.LinkError) as raised:
            badge.connect()
        self.assertEqual(str(raised.exception), "hog's network hog-1a2b is not on the air (start hog with --badge)")
        self.assertEqual(hal.joins, [])                                    # no long wait for what is not there

    def test_a_network_that_refuses_the_badge_is_followed_by_the_other(self):
        hal = self.own(shared="testnet")
        hal.air = {"testnet"}
        hal.wifi_heard = lambda name, looks: True                          # heard, but it will not let the badge in
        hal.discover = FakeBadge.discover.__get__(hal)
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.connect()
        self.assertEqual((badge.net, hal.joins), ("shared", ["hog-1a2b", "testnet"]))

    def test_a_radio_that_cannot_look_joins_to_find_out(self):
        hal = self.own()
        hal.wifi_heard = lambda name, looks: None
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.connect()
        self.assertEqual((badge.net, hal.joins), ("own", ["hog-1a2b"]))

    def test_a_badge_that_woke_for_one_picture_looks_once(self):
        hal = self.own(rtc=True)
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.connect()
        self.assertEqual(hal.looks, [("hog-1a2b", 1)])

    def test_a_configured_address_skips_the_search(self):
        hal, badge = self.badge(host="127.0.0.1")
        hal.discover = lambda *_: self.fail("searched although an address was configured")
        self.assertTrue(self.wait(lambda: hal.shown))

    def test_a_picture_for_another_display_is_reported_not_shown(self):
        hal = FakeBadge(self.server.port)
        badge = app.Badge(hal)
        sent = []
        badge.sock = object()
        badge.send = sent.append
        badge.frame(struct.pack("<HBBHH", 9, bp.FAST, bp.RAW, 264, 176) + bytes(264 * 176 // 8))
        self.assertEqual(hal.shown, [])
        (kind, _, payload), = bp.Reader().feed(sent[0])
        self.assertEqual((kind, bp.parse_shown(payload)[0], bp.parse_shown(payload)[4]), (bp.SHOWN, 9, bp.SHOWN_BAD))

    def client(self):
        sock = socket.create_connection(("127.0.0.1", self.server.port), 5)
        self.addCleanup(sock.close)
        return sock

    def test_a_stranger_is_dropped_and_the_badge_still_served(self):
        hal, _ = self.badge()
        self.assertTrue(self.wait(lambda: self.head.link.get("shown") == 1))
        active = self.server._badge
        hello = {"proto": bp.VERSION, "app": "9", "uid": "x", "w": bc.WIDTH, "h": bc.HEIGHT, "format": bc.FORMAT}
        for first in (b"GET / HTTP/1.1\r\n\r\n", bp.key_message(bp.BUTTON_A),
                      bp.json_message(bp.HELLO, dict(hello, proto=2)),
                      bp.json_message(bp.HELLO, dict(hello, w=264, h=176)),
                      bp.json_message(bp.HELLO, dict(hello, format="grey2"))):
            sock = self.client()
            sock.sendall(first)
            sock.settimeout(3.0)
            self.assertEqual(sock.recv(64), b"", first[:12])               # closed, nothing said
            self.assertIs(self.server._badge, active)
        self.assertEqual(self.engine.posted, [])
        self.press(hal, app.BUTTON_UP)
        self.assertTrue(self.wait(lambda: ("control", "RIGHT") in self.engine.posted))
        self.assertEqual(len(self.server.notices), 1)                      # just the original connection

    def test_an_incomplete_greeting_expires_while_the_badge_receives_updates(self):
        hal, _ = self.badge()
        self.assertTrue(self.wait(lambda: self.head.link.get("shown") == 1))
        active = self.server._badge
        with mock.patch.object(badge_server, "HELLO_TIMEOUT_S", 0.3):
            pending = self.client()
            pending.sendall(b"HG")
            self.assertTrue(self.wait(lambda: self.server._pending is not None))
            self.state.centre_mhz = 98.3
            pending.settimeout(2.0)
            self.assertEqual(pending.recv(64), b"")
        self.assertTrue(self.wait(lambda: len(hal.shown) >= 2))
        self.assertEqual(title(bc.unpack(hal.shown[-1][0])), "LIVE 98.300 MHz")
        self.assertIs(self.server._badge, active)

    def test_a_completed_greeting_takes_over_and_keeps_the_acknowledged_picture(self):
        self.head.interval_s = 60
        hal = FakeBadge(self.server.port)
        original = app.Badge(hal)
        self.addCleanup(original.close)
        original.connect()
        deadline = time.monotonic() + 3
        while not hal.shown and time.monotonic() < deadline:
            for kind, payload in original.receive(100):
                original.handle(kind, payload)
        self.assertTrue(self.wait(lambda: self.head.link.get("shown") == 1))
        active = self.server._badge
        greeting = bp.json_message(bp.HELLO, dict(active.hello, keeps=1))
        replacement = self.client()
        replacement.sendall(greeting[:-1])
        self.assertTrue(self.wait(lambda: self.server._pending is not None))
        self.assertIs(self.server._badge, active)
        replacement.sendall(greeting[-1:])
        reader, messages = bp.Reader(), []
        while len(messages) < 2:
            data = replacement.recv(4096)
            self.assertTrue(data)
            messages.extend(reader.feed(data))
        self.assertEqual([kind for kind, _, _ in messages[:2]], [bp.WELCOME, bp.FRAME])
        self.assertIsNone(bp.parse_frame(messages[1][2])[-1])
        while original.sock.recv(64):                                      # drain a keep-alive sent before takeover
            pass
        self.assertNotIn(active, (self.server._badge, self.server._pending))

    def test_discovery_names_the_port(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.settimeout(2.0)
        sock.sendto(b"HELLO?", ("127.0.0.1", self.server.port))            # not the question: no answer
        sock.sendto(bp.DISCOVER, ("127.0.0.1", self.server.port))
        data, _ = sock.recvfrom(16)
        self.assertEqual(data, bp.ANNOUNCE + struct.pack("<H", self.server.port))

    def test_a_second_port_in_use_is_an_error_not_a_second_server(self):
        with self.assertRaises(OSError):
            badge_server.BadgeServer(self.head, port=self.server.port, host="127.0.0.1")


class FakeDisplay:
    """PicoGraphics as the app's own screens use it: what was drawn, and where."""

    def __init__(self):
        self.levels = np.zeros((bc.HEIGHT, bc.WIDTH), dtype=np.uint8)
        self.pen, self.font, self.speed, self.updates = None, None, None, 0
        self.texts, self.outside = [], 0

    def set_pen(self, pen):
        self.pen = pen

    def clear(self):
        self.levels[:] = 1 if self.pen else 0

    def rectangle(self, x, y, w, h):
        if x < 0 or y < 0 or x + w > bc.WIDTH or y + h > bc.HEIGHT:
            self.outside += 1
        self.levels[max(0, y):y + h, max(0, x):x + w] = 1 if self.pen else 0

    def set_font(self, name):
        self.font = name

    def text(self, text, x, y, wrap, scale):
        self.texts.append((text, x, y, wrap, scale, self.pen))

    def measure_text(self, text, scale):
        return len(text) * 5 * scale                                       # bitmap8 on average, as the badge measured

    def set_update_speed(self, speed):
        self.speed = speed

    def update(self):
        self.updates += 1


class OwnScreenTests(unittest.TestCase):
    """What the badge draws by itself, before hog sends a picture."""
    WIDEST = 7                                                             # bitmap8: six pixels and one between

    def hardware(self):
        hardware = app.Hardware.__new__(app.Hardware)                      # no badge: only the display is needed
        hardware.display = FakeDisplay()
        hardware.badger2040 = type("badger2040", (), {"UPDATE_FAST": 2, "UPDATE_NORMAL": 0})
        return hardware

    def test_the_badge_and_hog_draw_the_same_mark(self):
        self.assertEqual(app.LOGO_SIZE, logo.fit(*logo.BADGE_BOX))
        self.assertIsInstance(app.LOGO, bytes)
        self.assertEqual(app.LOGO, logo.runs(logo.badge_bitmap()))
        self.assertTrue(np.array_equal(logo.unruns(app.LOGO, *app.LOGO_SIZE), logo.badge_bitmap()))
        self.assertLess(len(app.LOGO), 2048)                                # a small part of the badge's memory

    def test_the_start_screen_draws_the_mark_whole_beside_the_name(self):
        hardware = self.hardware()
        hardware.splash("Joining Wi-Fi testnet")
        display = hardware.display
        self.assertEqual((display.updates, display.speed, display.outside), (1, 2, 0))
        mark = logo.badge_bitmap()
        self.assertEqual(mark.shape, (100, 96))
        rows, columns = np.nonzero(display.levels)
        self.assertEqual((rows.min(), columns.min()), (8, 6))             # six pixels in, centred above the last line
        top, left = rows.min() - np.nonzero(mark)[0].min(), columns.min() - np.nonzero(mark)[1].min()
        expected = np.zeros_like(display.levels)
        expected[top:top + mark.shape[0], left:left + mark.shape[1]] = mark
        self.assertTrue(np.array_equal(display.levels, expected))          # the mark, and nothing else in pixels
        right = left + mark.shape[1]
        words = {text: (x, y, wrap, scale) for text, x, y, wrap, scale, pen in display.texts}
        self.assertEqual([pen for *_, pen in display.texts], [15] * 4)     # white on the black screen
        self.assertEqual(set(words), {"SPECTRUMHOG", "badge " + app.VERSION, "Joining Wi-Fi testnet",
                                      "A and C together leave the app"})
        for text in ("SPECTRUMHOG", "badge " + app.VERSION, "Joining Wi-Fi testnet"):
            x, y, wrap, scale = words[text]
            self.assertGreater(x, right, text)                             # beside the mark, not over it
            self.assertLessEqual(x + wrap, bc.WIDTH, text)
        # The name does not wrap: it fits even if every letter were the font's widest.
        x, y, wrap, scale = words["SPECTRUMHOG"]
        self.assertLessEqual(len("SPECTRUMHOG") * self.WIDEST * scale, wrap)
        # The lines beside the mark keep clear of each other and of the bottom line.
        beside = sorted((words[text][1], 8 * words[text][3]) for text in words if words[text][0] > right)
        for (y, height), (below, _) in zip(beside, beside[1:]):
            self.assertLessEqual(y + height, below)
        self.assertGreater(words["A and C together leave the app"][1], rows.max())

    def test_the_status_screen_is_unchanged_by_the_mark(self):
        hardware = self.hardware()
        hardware.text("No link to hog", "hog went silent")
        display = hardware.display
        self.assertEqual(display.updates, 1)
        self.assertEqual([text for text, *_ in display.texts],
                         ["SPECTRUMHOG badge " + app.VERSION, "No link to hog", "hog went silent",
                          "A and C together leave the app"])
        self.assertTrue(display.levels[:18].all() and not display.levels[18:].any())   # the bar, and no mark

    def test_the_status_screen_keeps_a_long_text_above_its_last_line(self):
        def lines(detail, foot=""):
            hardware = self.hardware()
            hardware.text("No link to hog", detail, foot)
            title, *between, last = hardware.display.texts[1:]
            for text, x, y, wrap, scale, pen in between:
                self.assertLessEqual(hardware.display.measure_text(text, scale), bc.WIDTH - 12, text)
                self.assertLessEqual(y + 8 * scale, last[2], text)         # clear of the last line
            ys = [y for _, _, y, *_ in between]
            self.assertEqual(ys, sorted(set(ys)))
            self.assertTrue(all(below - above >= 9 * scale for above, below, (*_, scale, _)
                                in zip(ys, ys[1:], between)))
            return [text for text, *_ in between], between[0][4], last[0]

        # Three lines of the large letters ...
        short = "hog's network hog-1a2b is not on the air (start hog with --badge)"
        text, scale, last = lines(short)
        self.assertEqual((" ".join(text), len(text), scale), (short, 3, 2))
        self.assertEqual(last, "A and C together leave the app")
        # ... and the small ones for what needs more, whole and in order.
        long = short + " " + "and a driver's long complaint about it " * 3
        text, scale, last = lines(long.strip(), "Asleep; trying again every 15 min. Any button wakes it.")
        self.assertEqual((" ".join(text), scale), (long.strip(), 1))
        self.assertGreater(len(text), 3)
        self.assertEqual(last, "Asleep; trying again every 15 min. Any button wakes it.")
        # What has no end is cut off before the last line, not drawn over it.
        text, scale, last = lines("word " * 400)
        self.assertEqual((len(text), scale), (7, 1))

    def test_text_is_broken_between_words(self):
        measure = len
        self.assertEqual(app.wrap("one two three four", 9, measure), ["one two", "three", "four"])
        self.assertEqual(app.wrap("  spaced   out  ", 20, measure), ["spaced out"])
        self.assertEqual(app.wrap("unbreakable-and-too-long next", 10, measure),
                         ["unbreakabl", "e-and-too-", "long next"])
        self.assertEqual(app.wrap("", 10, measure), [])

    def test_a_long_start_line_stays_above_the_last_line(self):
        hardware = self.hardware()
        hardware.splash("Looking for " + "n" * 80)
        texts = hardware.display.texts
        foot = texts[-1]
        self.assertEqual(foot[0], "A and C together leave the app")
        detail = [item for item in texts if item[2] >= 70 and item is not foot]
        self.assertGreater(len(detail), 1)
        self.assertTrue(detail[0][0].startswith("Looking"))
        for text, _x, y, wrap, scale, _pen in detail:
            self.assertLessEqual(y + 8 * scale, foot[2], text)
            self.assertLessEqual(hardware.display.measure_text(text, scale), wrap, text)


class FakePin:
    """A button's pin: its level, and the interrupt MicroPython calls when it rises."""
    IRQ_RISING = 8

    def __init__(self):
        self.level, self.handler, self.trigger = 0, None, None

    def value(self):
        return self.level

    def irq(self, trigger=None, handler=None):
        self.trigger, self.handler = trigger, handler

    def down(self):
        self.level = 1
        if self.handler is not None:
            self.handler(self)

    def up(self):
        self.level = 0


class BadgeBoardTests(unittest.TestCase):
    """Hardware() itself, on stand-ins for the modules the badge's firmware has."""

    def setUp(self):
        self.now = 1000
        clock = types.SimpleNamespace(ticks_ms=lambda: self.now, ticks_diff=lambda later, earlier: later - earlier,
                                      ticks_add=lambda ticks, more: ticks + more, sleep_ms=lambda milliseconds: None,
                                      mktime=lambda fields: __import__("calendar").timegm(tuple(fields[:6]) + (0, 0, 0)),
                                      localtime=time.gmtime)
        patch = mock.patch.object(app, "time", clock)
        patch.start()
        self.addCleanup(patch.stop)
        self.resets, self.calls = [], []
        test = self

        class Clock:
            def datetime(self):
                return (2026, 11, 30, 23, 58, 47, 0)                       # year, month, day, hour, minute, second, weekday

            def __getattr__(self, name):
                return lambda *arguments: test.calls.append((name,) + arguments)

        class Display:
            display = bytearray(bc.WIDTH * bc.HEIGHT // 8)

            def led(self, brightness):
                pass

            def keepalive(self):
                pass

        self.pins = {name: FakePin() for name in ("A", "B", "C", "UP", "DOWN")}
        self.badger = types.SimpleNamespace(
            Badger2040=Display, woken_by_rtc=lambda: False, woken_by_button=lambda: False, rtc=Clock(),
            reset_pressed_to_wake=lambda: None, BUTTON_A="A", BUTTON_B="B", BUTTON_C="C", BUTTON_UP="UP",
            BUTTON_DOWN="DOWN", BUTTONS=self.pins, UPDATE_FAST=2, UPDATE_NORMAL=0, UPDATE_TURBO=3,
            sleep_for=lambda minutes: self.calls.append(("sleep_for", minutes)),
            turn_off=lambda: self.calls.append(("turn_off",)))
        self.machine = types.SimpleNamespace(Pin=FakePin, reset=lambda: self.resets.append(self.now),
                                             unique_id=lambda: b"\x01\x02")
        wlan = types.SimpleNamespace(disconnect=lambda: None, active=lambda on: None)
        self.network = types.SimpleNamespace(WLAN=lambda interface: wlan, STA_IF=0)

    def hardware(self):
        modules = {"badger2040": self.badger, "machine": self.machine, "network": self.network,
                   "WIFI_CONFIG": types.SimpleNamespace()}
        with mock.patch.dict(sys.modules, modules):
            return app.Hardware()

    def pin(self, button):
        return self.pins[{app.BUTTON_A: "A", app.BUTTON_B: "B", app.BUTTON_C: "C", app.BUTTON_UP: "UP",
                          app.BUTTON_DOWN: "DOWN"}[button]]

    def test_a_tap_while_the_display_updates_is_seen_afterwards(self):
        hardware = self.hardware()
        self.assertEqual({pin.trigger for pin in self.pins.values()}, {FakePin.IRQ_RISING})
        self.assertEqual(hardware.pressed(), set())
        # The display updates for a second; B goes down and up in the middle of it.
        self.now += 400
        self.pin(app.BUTTON_B).down()
        self.now += 80
        self.pin(app.BUTTON_B).up()
        self.now += 520
        self.assertEqual(hardware.pressed(), {app.BUTTON_B})               # no pin shows it: the interrupt noted it
        self.now += 20
        self.assertEqual(hardware.pressed(), set())                        # once
        # Through the app's own button logic that is one press, sent when "let go".
        buttons = app.Buttons()
        self.now += 1000
        self.pin(app.BUTTON_A).down()
        self.pin(app.BUTTON_A).up()
        self.pin(app.BUTTON_UP).down()
        self.pin(app.BUTTON_UP).up()
        events = buttons.update(hardware.pressed(), self.now)
        self.now += 20
        events += buttons.update(hardware.pressed(), self.now)
        self.assertEqual(sorted(events), [(app.BUTTON_A, app.PRESS), (app.BUTTON_UP, app.PRESS)])

    def test_taps_during_an_update_come_back_one_at_a_time_and_in_order(self):
        hardware = self.hardware()
        hardware.pressed()                                                # the look before the glass went busy
        buttons, events = app.Buttons(), []
        self.now += 1000
        self.pin(app.BUTTON_C).down()
        self.pin(app.BUTTON_C).up()
        self.pin(app.BUTTON_A).down()
        self.pin(app.BUTTON_A).up()
        for _ in range(4):
            self.now += 20
            events += buttons.update(hardware.pressed(), self.now)
        self.assertEqual(events, [(app.BUTTON_C, app.PRESS), (app.BUTTON_A, app.PRESS)])
        self.assertEqual(self.resets, [])                                 # they were not down together

    def test_a_press_the_app_sees_on_the_pin_is_not_counted_twice(self):
        hardware = self.hardware()
        buttons, events = app.Buttons(), []
        pin = self.pin(app.BUTTON_A)
        for step in range(12):                                             # a look every 20 ms, as the app's loop takes
            self.now += 20
            if step == 2:
                pin.down()
            if step == 6:
                pin.up()
                pin.down()                                                 # the contact bounces as it opens
                pin.up()
            events += buttons.update(hardware.pressed(), self.now)
        self.assertEqual(events, [(app.BUTTON_A, app.PRESS)])
        # Held across an update, it is still one press, with the bounce of letting go in the pause.
        pin.down()
        self.now += 20
        events = buttons.update(hardware.pressed(), self.now)
        self.now += 1000
        pin.up()
        pin.down()
        pin.up()
        events += buttons.update(hardware.pressed(), self.now)
        self.now += 20
        events += buttons.update(hardware.pressed(), self.now)
        self.assertEqual(events, [(app.BUTTON_A, app.LONG)])               # held for the length of the update

    def test_a_and_c_together_still_leave_the_app(self):
        self.hardware()                                                    # its interrupts took the launcher's place
        self.pin(app.BUTTON_A).down()
        self.pin(app.BUTTON_B).down()
        self.assertEqual(self.resets, [])
        self.pin(app.BUTTON_C).down()
        self.assertEqual(self.resets, [self.now])                          # at once, also in the middle of an update

    def test_a_firmware_without_pin_interrupts_still_reads_its_buttons(self):
        for pin in self.pins.values():
            pin.irq = None
        hardware = self.hardware()
        self.pin(app.BUTTON_DOWN).level = 1
        self.assertEqual(hardware.pressed(), {app.BUTTON_DOWN})

    def test_the_supply_is_read_on_the_wifi_chips_clock_pin_and_the_pin_given_back(self):
        test, pad, function = self, 0x4001c078, 0x400140ec
        memory = {pad: 0x77, function: 7}                                  # as the Wi-Fi driver set the pin up
        during, readings = [], [100, 28400, 28500, 28600, 28700]           # the first after the change is low

        class Converter:
            def __init__(self, channel):
                test.assertEqual(channel, 3)

            def read_u16(self):
                during.append((memory[pad], memory[function], test.irqs))
                return readings[len(during) - 1]

        class Pin(FakePin):
            IN = 0

            def __init__(self, name=None, mode=None):
                super().__init__()
                self.name = name

        self.irqs = "on"
        self.machine.Pin, self.machine.ADC, self.machine.mem32 = Pin, Converter, memory
        self.machine.disable_irq = lambda: setattr(self, "irqs", "off") or "state"
        self.machine.enable_irq = lambda state: setattr(self, "irqs", "on")
        hardware = self.hardware()
        self.assertEqual(hardware._usb.name, "WL_GPIO2")
        hardware._usb.level = 1
        self.assertEqual((hardware.battery(), during), (app.SUPPLY_USB, []))     # on USB power: nothing to measure
        hardware._usb.level = 0
        # 28550 of 65535 is 1.4376 V at the pin, a third of 4.31 V: 215 steps of 20 mV.
        self.assertEqual(hardware.battery(), 215)
        self.assertEqual(during, [(0x80, 0x1f, "off")] * 5)                # the pin was the converter's, undisturbed
        self.assertEqual((memory, self.irqs), ({pad: 0x77, function: 7}, "on"))   # and is the Wi-Fi chip's again
        self.assertAlmostEqual(bp.supply_volts(215), 4.30)
        # A reading that fails gives the pin back all the same, and is "not known".
        del readings[2:]
        self.assertEqual(hardware.battery(), app.SUPPLY_UNKNOWN)
        self.assertEqual((memory, self.irqs), ({pad: 0x77, function: 7}, "on"))
        self.assertEqual((app.SUPPLY_USB, app.SUPPLY_UNKNOWN), (bp.SUPPLY_USB, bp.SUPPLY_UNKNOWN))

    def test_a_board_that_cannot_measure_says_the_level_is_not_known(self):
        hardware = self.hardware()                                         # no such pin, no converter here
        self.assertEqual(hardware.battery(), app.SUPPLY_UNKNOWN)

    def test_the_badge_sleeps_for_the_minutes_asked_to_the_second(self):
        hardware = self.hardware()
        del self.calls[:]
        hardware.sleep(5)
        # 23:58:47 on the 30th of a month of thirty days, and five minutes: 00:03:47 on the 1st.
        self.assertEqual(self.calls, [("clear_alarm_flag",), ("set_alarm", 47, 3, 0, 1),
                                      ("enable_alarm_interrupt", True), ("turn_off",)])
        self.assertEqual(len(self.resets), 1)                              # on USB power: start again, as a wake does
        # A clock that takes no such alarm: Badger OS's own sleep, to the minute.
        del self.calls[:]
        self.badger.rtc.datetime = lambda: (_ for _ in ()).throw(OSError(5))
        hardware.sleep(0)
        self.assertEqual(self.calls, [("sleep_for", 1)])


class FakeWlan:
    """The badge's Wi-Fi radio as MicroPython 1.23 presents it (network.WLAN on a Pico W)."""

    def __init__(self, networks):
        self.networks = networks                    # name -> (password, the address its DHCP gives, or None)
        self.calls = []
        self.joined, self.code = "", 0
        self.dhcp, self.address = True, ("0.0.0.0", "255.255.255.0", "192.168.0.1", "8.8.8.8")
        self.deaf = False
        self.misses = {}                            # name -> how many more asks for it find nothing
        self.where = []                             # the address and channel each ask named
        self.lingering = 0                          # questions still answered "connected" after leaving
        self.plain = False                          # a firmware whose connect() knows no address or channel

    @staticmethod
    def address_of(name):
        return name.encode()[:6].ljust(6, b"-")

    def active(self, on):
        self.calls.append(("active", on))

    def config(self, *names, **settings):
        if names == ("ssid",):
            return self.joined
        self.calls.append(("config", settings))

    def scan(self):
        self.calls.append(("scan",))
        if self.deaf:
            raise OSError(5)
        return [(name.encode(), self.address_of(name), 6, -40, 5, 1) for name in self.networks]

    def _given(self):
        """DHCP runs by itself while it is on; a fixed address stays whatever the network."""
        given = self.networks[self.joined][1]
        if self.dhcp:
            self.address = ((given, "255.255.255.0", "192.168.50.1", "192.168.50.1") if given else
                            ("0.0.0.0",) + self.address[1:])

    def connect(self, name, password, **where):
        if where and self.plain:
            raise TypeError("extra keyword arguments given")
        self.calls.append(("connect", name, password))
        self.where.append((where.get("bssid"), where.get("channel")))
        known = self.networks.get(name)
        if known is None or self.misses.get(name, 0) > 0:
            self.misses[name] = self.misses.get(name, 0) - 1               # the radio's quick search found nothing
            self.code = -2
        elif known[0] != password:
            self.code = -3
        else:
            self.joined, self.code = name, 2
            self._given()

    def disconnect(self):
        self.calls.append(("disconnect",))
        self.lingering = 3 if self.joined else 0                           # as the Pico W's radio does
        self.joined, self.code = "", 0

    def isconnected(self):
        if self.lingering:
            self.lingering -= 1
            return True
        return bool(self.joined) and self.address[0] != "0.0.0.0"

    def status(self):
        return 3 if self.isconnected() else self.code

    def ifconfig(self, *arguments):
        if not arguments:
            return self.address
        self.calls.append(("ifconfig", arguments[0]))
        if arguments[0] == "dhcp":
            self.dhcp = True
            if not self.networks[self.joined][1]:                          # the address it had stays meanwhile
                raise OSError("timeout waiting for DHCP to get IP address")
            self._given()
        else:
            self.dhcp, self.address = False, tuple(arguments[0])


class RadioTests(unittest.TestCase):
    """The badge's own Wi-Fi code, against a radio that behaves as MicroPython's does."""
    OWN = ("ifconfig", ("10.72.79.2", "255.255.255.0", "10.72.79.1", "10.72.79.1"))

    def setUp(self):
        clock = types.SimpleNamespace(ticks_ms=lambda: int(time.monotonic() * 1000),
                                      ticks_diff=lambda later, earlier: later - earlier,
                                      sleep_ms=lambda milliseconds: None)
        patch = mock.patch.object(app, "time", clock)                      # MicroPython's time, for this file alone
        patch.start()
        self.addCleanup(patch.stop)

    def hardware(self, **lines):
        config = dict(SSID="home", PSK="hunter2hunter2", COUNTRY="PL", HOG_NET="hog-1a2b",
                      HOG_NET_PSK="pw-of-hogs-network", HOG_NET_IP="10.72.79.2", HOG_NET_HOST="10.72.79.1",
                      HOG_NET_MASK="255.255.255.0")
        config.update(lines)
        hardware = app.Hardware.__new__(app.Hardware)                      # no badge: the radio and its settings
        hardware.config = types.SimpleNamespace(**config)
        hardware.display = types.SimpleNamespace(keepalive=lambda: None)
        hardware.wlan = FakeWlan({"hog-1a2b": ("pw-of-hogs-network", None), "home": ("hunter2hunter2", "192.168.50.63")})
        hardware._on = hardware._tried = ""
        hardware._heard = None
        return hardware

    def test_hogs_network_is_joined_with_the_fixed_address_and_no_address_is_asked_for(self):
        hardware = self.hardware()
        self.assertEqual((hardware.own_network(), hardware.wifi_name()), ("hog-1a2b", "home"))
        self.assertTrue(hardware.wifi_join("hog-1a2b", 1000))
        calls = hardware.wlan.calls
        self.assertLess(calls.index(self.OWN), calls.index(("connect", "hog-1a2b", "pw-of-hogs-network")))
        self.assertNotIn(("ifconfig", "dhcp"), calls)
        self.assertEqual(hardware.wlan.ifconfig()[0], "10.72.79.2")
        self.assertEqual((hardware.wifi_on(), hardware.wifi_connected()), ("hog-1a2b", True))
        self.assertEqual(hardware.own_host(), ("10.72.79.1", 47873))

    def test_a_shared_network_gives_the_address_as_before(self):
        hardware = self.hardware()
        self.assertTrue(hardware.wifi_join("home", 1000))
        self.assertEqual([call for call in hardware.wlan.calls if call[0] in ("ifconfig", "connect", "disconnect")],
                         [("connect", "home", "hunter2hunter2")])          # the join the badge was verified with
        self.assertEqual((hardware.wlan.ifconfig()[0], hardware.wifi_on()), ("192.168.50.63", "home"))

    def test_moving_from_hogs_network_to_a_shared_one_asks_for_an_address_again(self):
        hardware = self.hardware()
        self.assertTrue(hardware.wifi_join("hog-1a2b", 1000))
        del hardware.wlan.calls[:]
        self.assertTrue(hardware.wifi_join("home", 1000))
        moves = [call for call in hardware.wlan.calls if call[0] in ("ifconfig", "connect", "disconnect")]
        self.assertEqual(moves, [("disconnect",), ("connect", "home", "hunter2hunter2"), ("ifconfig", "dhcp")])
        self.assertEqual((hardware.wlan.ifconfig()[0], hardware.wifi_on()), ("192.168.50.63", "home"))
        # ... and back: the fixed address again, and no address service.
        del hardware.wlan.calls[:]
        self.assertTrue(hardware.wifi_join("hog-1a2b", 1000))
        self.assertIn(self.OWN, hardware.wlan.calls)
        self.assertEqual(hardware.wlan.ifconfig()[0], "10.72.79.2")

    def test_a_shared_network_that_gives_no_address_is_not_joined(self):
        hardware = self.hardware()
        hardware.wlan.networks["home"] = ("hunter2hunter2", None)
        self.assertTrue(hardware.wifi_join("hog-1a2b", 1000))
        self.assertFalse(hardware.wifi_join("home", 1000))
        self.assertEqual(hardware.wlan.calls[-2:], [("ifconfig", "dhcp"), ("disconnect",)])
        self.assertEqual(hardware.wifi_on(), "")                           # not left there with hog's address

    def test_a_look_says_whether_hogs_network_is_on_the_air(self):
        hardware = self.hardware()
        self.assertIs(hardware.wifi_heard("hog-1a2b", 2), True)
        self.assertEqual(hardware.wlan.calls.count(("scan",)), 1)          # heard: one look is enough
        del hardware.wlan.networks["hog-1a2b"], hardware.wlan.calls[:]
        self.assertIs(hardware.wifi_heard("hog-1a2b", 2), False)
        self.assertEqual(hardware.wlan.calls.count(("scan",)), 2)          # one look can miss a network
        self.assertEqual(hardware.wlan.calls[0], ("active", True))         # the radio is on before it looks
        hardware.wlan.deaf = True
        self.assertIsNone(hardware.wifi_heard("hog-1a2b", 2))

    def test_a_refusal_names_the_network_and_what_to_do(self):
        hardware = self.hardware(HOG_NET_PSK="an-old-password-of-hogs")
        self.assertFalse(hardware.wifi_join("hog-1a2b", 1000))
        self.assertEqual(hardware.wifi_problem(), "hog's network hog-1a2b: wrong password; install again")
        self.assertEqual(hardware.wifi_on(), "")
        self.assertEqual(len(hardware.wlan.where), 1)                      # asking again would change nothing
        del hardware.wlan.networks["home"]
        self.assertFalse(hardware.wifi_join("home", 1000))
        self.assertEqual(hardware.wifi_problem(), "network home not found")

    def test_a_network_the_radio_misses_is_asked_for_again_where_the_look_found_it(self):
        # Seen on the badge: the radio's own search missed hog's access point
        # on two asks in three, half a second each, right after a scan heard it.
        hardware = self.hardware()
        hardware.wlan.misses = {"hog-1a2b": 3}
        self.assertTrue(hardware.wifi_heard("hog-1a2b", 2))
        self.assertTrue(hardware.wifi_join("hog-1a2b", 1000))
        self.assertEqual(hardware.wlan.where, [(b"hog-1a", 6)] * 4)        # the address and channel of the scan
        self.assertEqual((hardware.wifi_on(), hardware.wlan.ifconfig()[0]), ("hog-1a2b", "10.72.79.2"))
        # What was heard is used once: the next join looks for itself.
        hardware.wlan.disconnect()
        del hardware.wlan.where[:]
        self.assertTrue(hardware.wifi_join("hog-1a2b", 1000))
        self.assertEqual(hardware.wlan.where, [(None, None)])

    def test_a_network_that_stays_missing_is_given_up(self):
        hardware = self.hardware()
        hardware.wlan.misses = {"hog-1a2b": 99, "home": 99}
        self.assertTrue(hardware.wifi_heard("hog-1a2b", 1))
        self.assertFalse(hardware.wifi_join("hog-1a2b", 1000))
        self.assertEqual(len(hardware.wlan.where), 8)                      # heard a moment ago: worth eight asks
        self.assertEqual(hardware.wifi_problem(), "hog's network hog-1a2b not found")
        del hardware.wlan.where[:]
        self.assertFalse(hardware.wifi_join("home", 1000))
        self.assertEqual(hardware.wlan.where, [(None, None)] * 3)          # not heard: three

    def test_what_was_heard_of_one_network_is_not_used_for_another(self):
        hardware = self.hardware()
        self.assertTrue(hardware.wifi_heard("hog-1a2b", 1))
        self.assertTrue(hardware.wifi_join("home", 1000))
        self.assertEqual(hardware.wlan.where, [(None, None)])

    def test_the_radio_is_not_believed_while_it_is_still_leaving(self):
        # Seen on the badge: connected, by its own account, for a moment after disconnect().
        hardware = self.hardware()
        self.assertTrue(hardware.wifi_join("home", 1000))
        del hardware.wlan.networks["hog-1a2b"]                             # gone since it was heard
        hardware._heard = ("hog-1a2b", b"hog-1a", 6)
        self.assertFalse(hardware.wifi_join("hog-1a2b", 1000))
        self.assertEqual(hardware.wifi_on(), "")

    def test_a_firmware_that_takes_no_address_is_asked_by_name(self):
        hardware = self.hardware()
        hardware.wlan.plain = True
        self.assertTrue(hardware.wifi_heard("hog-1a2b", 1))
        self.assertTrue(hardware.wifi_join("hog-1a2b", 1000))
        self.assertEqual(hardware.wlan.where, [(None, None)])

    def test_a_restarted_app_asks_the_radio_which_network_it_is_still_on(self):
        hardware = self.hardware()
        hardware.wlan.connect("home", "hunter2hunter2")                    # joined before the app started again
        self.assertEqual(hardware.wifi_on(), "home")
        hardware._on = ""
        hardware.wlan.config = lambda *names: (_ for _ in ()).throw(ValueError("unknown config param"))
        self.assertEqual(hardware.wifi_on(), "?")                          # some network: left for a known one
        hardware.wlan.joined = ""                                          # the access point went away
        self.assertEqual(hardware.wifi_on(), "")

    def test_a_badge_is_paired_only_with_every_line_of_hogs_network(self):
        for missing in ("HOG_NET", "HOG_NET_PSK", "HOG_NET_IP", "HOG_NET_HOST"):
            self.assertEqual(self.hardware(**{missing: ""}).own_network(), "", missing)
        hardware = self.hardware()
        hardware.config = None                                             # no WIFI_CONFIG.py at all
        self.assertEqual((hardware.own_network(), hardware.wifi_name()), ("", ""))


class CommandLineTests(unittest.TestCase):
    def free_port(self):
        with socket.socket() as sock:
            sock.bind(("", 0))
            return sock.getsockname()[1]

    def test_a_demo_session_serves_a_badge(self):
        port = self.free_port()
        result = []
        thread = threading.Thread(target=lambda: result.append(
            main(["--demo", "--frames", "40", "--size", "80x24", "--badge", str(port)])), daemon=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            thread.start()
            hal = FakeBadge(port)
            badge = app.Badge(hal)
            deadline = time.monotonic() + 8.0
            while not hal.shown and time.monotonic() < deadline:
                try:
                    badge.serve() if badge.sock is None else None
                except app.LinkError:
                    time.sleep(0.05)
                except FakeBadge.Stop:
                    break
                if badge.sock is not None:
                    hal.stop = bool(hal.shown)
            thread.join(timeout=15.0)
        badge.close()
        self.assertEqual(result, [0])
        self.assertTrue(hal.shown)
        self.assertTrue(title(bc.unpack(hal.shown[0][0])).startswith("PANORAMA 2437.000 MHz"))

    def test_a_port_in_use_is_reported_before_the_session_starts(self):
        from hog.app import App
        host = App(lambda: None, headless=True)
        self.addCleanup(host.scr.out.close)
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("", 0))
            sock.listen(1)
            error = io.StringIO()
            with mock.patch("hog.app.App", return_value=host), contextlib.redirect_stderr(error), \
                    self.assertRaises(SystemExit) as raised:
                main(["--demo", "--frames", "2", "--size", "80x24", "--badge", str(sock.getsockname()[1])])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--badge: cannot listen on port", error.getvalue())
        self.assertTrue(host.scr.out.closed)
        for bad in ("0", "65536", "wifi"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(["--demo", "--frames", "2", "--badge", bad])


if __name__ == "__main__":
    unittest.main()
