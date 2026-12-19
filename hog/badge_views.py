# SPDX-License-Identifier: GPL-3.0-or-later
"""What the Badger 2040 W shows and what its five buttons do.

The badge is a second head on a running session. hog draws its picture
here, 296x128 in black and white, from the engine's state, and turns the
badge's buttons into the commands the terminal's keys post. The badge only
shows the picture and reports the buttons (badger/spectrumhog.py).

Its views are the terminal's: the spectrum, the audio channel, the aircraft
list and map, airband listening, the Wi-Fi networks and the Bluetooth
devices. A session mode the badge has no view of (analog video) is named,
with the way to the others.

UP and DOWN change one value or move one selection; A chooses which value,
or opens what is selected; B is the view's own action; C is the menu, and
held, a clean redraw. The bottom row names A, B and C above the buttons
themselves.
"""
from __future__ import annotations

import math
import socket
import threading
import time
from collections import deque
from functools import lru_cache
from types import SimpleNamespace

import numpy as np

from . import VERSION, aircraft, aircraft_map_data, aircraft_sources, aircraft_view, badge_proto as bp, bluetooth, dot11, logo, power, remoteid, rfauto, widgets
from .ac1200 import frequency_channel
from .badge_canvas import BITMAP6, BLACK, CELL_H, CELL_W, WHITE, WIDTH, Canvas, fit, text_width
from .engine import BLE_ADV
from .workspace_views import age_text

# Layout, in pixels.
BAR_H = 9                           # top bar, rows 0..8
TITLE_Y = 10                        # frame title text, on the frame's top border
FRAME_Y, FRAME_H = 13, 103          # the double-line frame: rows 13..115
IN_X, IN_R = 5, 291                 # interior columns 5..290
IN_Y, IN_B = 19, 112                # interior rows 19..111
IN_W = IN_R - IN_X
KEYS_Y, KEYS_H = 118, 10            # soft-key bar, rows 118..127
KEY_CENTRES = (41, 147, 253)        # the middles of buttons A, B and C
PLOT_X, PLOT_W = 34, 256            # every plot: after the level axis, to the frame
TEXT_COLUMNS = IN_W // CELL_W       # 47
LIST_PITCH = CELL_H + 1             # table rows keep a pixel between them
MENU_Y = 12
# Menu rows use the same pitch: bitmap8 fills its cell, and a descender
# would otherwise sit on the highlight of the row below. Only as many as
# fit above the key bar, with the box's own padding and a small gap.
MENU_VISIBLE = (KEYS_Y - MENU_Y - 16) // LIST_PITCH

WF_ROW_PX = 2                       # a waterfall row's height
WF_ROWS = 24                        # rows kept
INTERVALS = (1.0, 2.0, 5.0, 15.0, 60.0)
SLEEPS = (0, 1, 5, 15, 60)          # minutes asleep between frames; 0 stays connected
RANGES_NM = (10, 25, 50, 100, 200)
NOTE_S = 6.0
LINES_PER_PAGE = (IN_B - IN_Y) // CELL_H
MARK_HEIGHT = 5 * CELL_H            # the mark on the About page: five lines of text high
LOW_PERCENT = 15                    # a battery at or under this is marked
# What a lithium cell holds at the volts the badge measures on itself, in
# use: an estimate, good to a tenth. Under the first entry no such cell is
# alive; what feeds the badge then is of another kind (two AAA cells).
_CELL = ((3.30, 0), (3.40, 5), (3.50, 12), (3.60, 24), (3.70, 42), (3.80, 60), (3.90, 75), (4.00, 90), (4.10, 100))
LOW_VOLTS = 2.4                     # ... and those are nearly empty under this

_FIELDS = (
    "profile", "receiver_profiles", "receiver_status", "mode", "band", "connected", "device", "error",
    "centre_mhz", "gain", "gain_values", "rf_gain_index", "paused", "peak_hold",
    "pano", "pano_peak", "pano_f0", "pano_f1", "live", "live_peak", "live_f0", "live_f1",
    "frames_per_s", "sweeps_per_s", "fm_status", "fm_seeking", "fm_snr_db", "fm_volume", "fm_muted",
    "voice_squelch_db", "voice_squelch_open", "fm_rds", "voice_tone_hz", "voice_tone_last_hz", "rf_denoise",
    "aircraft_source", "aircraft_dwell_s", "aircraft_scan_sources", "aircraft_snapshot", "aircraft_retained",
    "aircraft_status", "aircraft_error",
    "aircraft_receiver", "aircraft_listen",
    "aircraft_comms_mhz", "aircraft_scan", "aircraft_scan_holding", "aircraft_scan_position",
    "aircraft_scan_total", "aircraft_scan_hits",
    "wifi_enabled", "wifi_connected", "wifi_error", "survey_time", "survey_running", "survey_channel",
    "wifi_channel_mhz", "bt_packets", "ble_packets", "ble_channel", "ble_hop")
# Tables the engine goes on changing: copied under its lock, and only for the
# view that shows them. A device's record is changed in place, so each is copied.
_WIFI_TABLES = ("aps", "wifi_details", "wifi_clients", "wifi_handshakes", "wifi_monitor")
_HOST_BLUETOOTH = ("ac1200", "mediatek")        # receivers whose Bluetooth list is the host controller's
_FOCUS = {"spectrum": ("tune", "jump", "gain"),
          "audio": ("tune", "jump", "volume", "squelch"),
          "airband": ("channel", "fine", "volume", "squelch")}
_MODE_TITLES = {"PANO": "PANORAMA", "LIVE": "LIVE", "FM": "FM AUDIO", "NFM": "NFM VOICE", "AM": "AM VOICE",
                "USB": "USB AUDIO", "LSB": "LSB AUDIO", "CW": "CW AUDIO",
                "ADSB": "ADS-B", "WIFI": "WI-FI", "BLE": "BLUETOOTH", "VTX": "ANALOG VIDEO"}
_RECEIVER_TITLES = {"aiov2": "AIO v2", "c5": "C5", "ac1200": "AC1200 Wi-Fi", "mediatek": "AC1200 RAW80"}
_BANDS = {2: "2.4 GHz", 5: "5 GHz", 6: "6 GHz"}


def mhz_text(mhz: float, digits: int = 3) -> str:
    """A frequency with at least kHz, and more when the channel needs it (8.33 kHz airband)."""
    text = ("%.6f" % mhz).rstrip("0")
    if len(text.split(".")[-1]) < digits:
        text = "%.*f" % (digits, mhz)
    return text


def gain_text(snap) -> str:
    index = snap.gain if snap.gain is not None else snap.rf_gain_index
    if index is None:
        return "AGC"
    value = "%.1f dB" % (snap.gain_values[index] / 10) if 0 <= index < len(snap.gain_values) else "%d" % index
    return "%s %s" % ("gain" if snap.gain is not None else "auto", value)


def cell_percent(volts: float):
    """The charge of a lithium cell at this voltage; None under the range such a cell works in."""
    if volts < _CELL[0][0]:
        return None
    for (v0, p0), (v1, p1) in zip(_CELL, _CELL[1:]):
        if volts <= v1:
            return int(round(p0 + (p1 - p0) * (volts - v0) / (v1 - v0)))
    return 100


def badge_supply(supply):
    """What feeds the badge as (level, volts or None, low); None when the badge does not say.

    The level is "USB", a lithium cell's "87%", or the volts of a battery
    that is no lithium cell.
    """
    if supply == bp.SUPPLY_USB:
        return "USB", None, False
    volts = bp.supply_volts(supply)
    if volts is None:
        return None
    percent = cell_percent(volts)
    if percent is None:
        return "%.1fV" % volts, volts, volts < LOW_VOLTS
    return "%d%%" % percent, volts, percent <= LOW_PERCENT


def host_supply(status):
    """The battery of the computer hog runs on as (level, state, low); None when it has none to read."""
    if status is None or not status.present or status.capacity is None:
        return None
    charging = status.status == "Charging"
    return ("%d%%%s" % (status.capacity, "+" if charging else ""),
            {"Charging": "charging", "Full": "full"}.get(status.status, ""),
            status.capacity <= LOW_PERCENT and not charging)


def view_kind(snap) -> str:
    if snap.mode in ("PANO", "LIVE"):
        return "spectrum"
    if snap.mode in ("FM", "NFM", "AM", "USB", "LSB", "CW"):
        return "audio"
    if snap.mode == "ADSB":
        return "airband" if snap.aircraft_listen else "aircraft"
    if snap.mode == "WIFI":
        return "wifi"
    if snap.mode == "BLE":
        return "bluetooth"
    return "other"


def detail_rows(rows, columns: int) -> list:
    """(label, value) rows as lines of `columns` cells; a long value continues under itself."""
    rows = [(str(label), str(value)) for label, value in rows]
    indent = min(12, max([4] + [len(label) for label, _ in rows])) + 1
    lines = []
    for label, value in rows:
        parts = wrap(_ascii(value), max(8, columns - indent)) or [""]
        lines.append("%-*s%s" % (indent, label[:indent - 1], parts[0]))
        lines += [" " * indent + part for part in parts[1:]]
    return lines


def wrap(text: str, columns: int) -> list:
    lines, line = [], ""
    for word in str(text).split():
        if line and len(line) + 1 + len(word) > columns:
            lines.append(line)
            line = word
        else:
            line = (line + " " + word) if line else word
        while len(line) > columns:
            lines.append(line[:columns])
            line = line[columns:]
    return lines + ([line] if line else [])


@lru_cache(maxsize=4)
def _basemap(receiver, range_nm: int):
    """Coasts, borders and rivers around the receiver as picture points, and the places to name.

    Offsets use the local tangent plane, good to a pixel at these ranges.
    The result is cached: the geography does not move, and only the
    receiver's rounded position and the range select it.
    """
    lat0, lon0 = receiver
    scale = (IN_B - IN_Y - 4) / 2 / range_nm            # pixels per nautical mile
    half_w = IN_W / 2 / scale
    data = aircraft_map_data.nearby(receiver, max(range_nm, half_w) + 5)
    east_per_degree = 60.0 * math.cos(math.radians(lat0))
    points = set()
    cx, cy = (IN_X + IN_R) // 2, (IN_Y + IN_B) // 2
    for feature in data.polylines:
        coast = feature.kind in ("coast", "lake")
        previous = None
        for lat, lon in feature.points:
            x = cx + ((lon - lon0 + 180) % 360 - 180) * east_per_degree * scale
            y = cy - (lat - lat0) * 60.0 * scale
            current = (x, y)
            if previous is not None and (IN_X <= x < IN_R or IN_X <= previous[0] < IN_R) \
                    and (IN_Y <= y < IN_B or IN_Y <= previous[1] < IN_B):
                steps = int(max(abs(x - previous[0]), abs(y - previous[1]), 1))
                if steps < 2 * WIDTH:
                    for step in range(steps + 1):
                        px = int(round(previous[0] + (x - previous[0]) * step / steps))
                        py = int(round(previous[1] + (y - previous[1]) * step / steps))
                        # A coast is a solid line; borders and rivers are dotted.
                        if IN_X <= px < IN_R and IN_Y <= py < IN_B and (coast or (px + py) % 2 == 0):
                            points.add((px, py))
            previous = current
    places = []
    for landmark in data.landmarks:
        x = cx + ((landmark.lon - lon0 + 180) % 360 - 180) * east_per_degree * scale
        y = cy - (landmark.lat - lat0) * 60.0 * scale
        if IN_X + 2 <= x < IN_R - 2 and IN_Y + 2 <= y < IN_B - 2 and landmark.name:
            places.append((int(round(x)), int(round(y)), landmark.name))
    return tuple(points), tuple(places[:24]), scale


class BadgeHead:
    """The badge's view of the session: its picture, its selection, its buttons."""

    def __init__(self, engine, state, lock, *, receiver=None):
        self.engine, self.state, self.lock = engine, state, lock
        self._receiver = receiver               # callable: the receiver's (lat, lon) or None
        self.interval_s = 2.0
        self.sleep_min = 0
        self.invert = False
        self.full_refresh = False               # the next frame is to clear the ghosting
        self.menu = None                        # highlighted menu row while the menu is open
        self.menu_scroll = 0
        self.overlay = None                     # "detail" or "info"
        self.overlay_scroll = 0
        self.focus = {name: 0 for name in _FOCUS}
        self.map = False
        self.range_index = 2
        self.selected = None                    # the highlighted aircraft's address
        self.list_scroll = 0
        # The network list as a page of the badge's own, over a session that
        # is in another mode: a scan beside the tuned receiver fills it.
        self.page = None
        self.wifi_selected = None               # the highlighted network: (BSSID, MHz)
        self.wifi_scroll = 0
        self.ble_selected = None                # the highlighted device: (address, random)
        self.ble_scroll = 0
        self.rows = deque(maxlen=WF_ROWS)       # waterfall: (levels at PLOT_W, monotonic time)
        self.pending = None                     # acknowledgement of the last command posted
        self.note, self._note_until = "", 0.0
        self.link = {}                          # what the server knows about the badge
        self.on_change = None                   # called when a setting that outlives the session was changed
        self.clock = lambda: time.strftime("%H:%M")
        self.power = power.BatteryMonitor(interval=20.0).snapshot   # the battery of the computer hog runs on
        self._tap_lock = threading.Lock()
        self._held = None                       # strongest levels since the last frame
        self._wf_key = None
        self._lo, self._hi, self._snap_range = -70.0, 0.0, 3
        self._repeats = 0
        taps = getattr(engine, "row_taps", None)
        if taps is not None:
            taps.append(self._row)

    def close(self):
        taps = getattr(self.engine, "row_taps", None)
        if taps is not None and self._row in taps:
            taps.remove(self._row)

    # ------------------------------------------------------------ settings
    def settings(self) -> dict:
        """The badge's own settings that a later session should start with.

        Not the sleep between pictures: the badge keeps that one itself,
        because it has to know it when it wakes without a hog.
        """
        return {"interval": self.interval_s, "white": self.invert, "range_nm": RANGES_NM[self.range_index]}

    def apply(self, settings):
        """Take over what an earlier session kept; anything that is not a setting is left out."""
        if not isinstance(settings, dict):
            return
        if settings.get("interval") in INTERVALS:
            self.interval_s = float(settings["interval"])
        if type(settings.get("white")) is bool:
            self.invert = settings["white"]
        if settings.get("range_nm") in RANGES_NM:
            self.range_index = RANGES_NM.index(settings["range_nm"])

    def _changed(self):
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001 - a setting that cannot be kept still applies to this session
                pass

    def next_interval(self):
        self.interval_s = INTERVALS[(INTERVALS.index(self.interval_s) + 1) % len(INTERVALS)
                                    if self.interval_s in INTERVALS else 1]
        self._changed()

    def next_sleep(self):
        self.sleep_min = SLEEPS[(SLEEPS.index(self.sleep_min) + 1) % len(SLEEPS) if self.sleep_min in SLEEPS else 0]

    def toggle_white(self):
        self.invert = not self.invert
        self.full_refresh = True
        self._changed()

    def interval_text(self) -> str:
        return "%g s" % self.interval_s if self.interval_s < 60 else "%g min" % (self.interval_s / 60)

    def sleep_text(self) -> str:
        return "%d min" % self.sleep_min if self.sleep_min else "off"

    # ---------------------------------------------------------------- data
    def control_state(self) -> tuple:
        """User-controlled state whose changes should reach the other screen promptly.

        Scan progress, automatic gain and received data keep their ordinary
        picture interval; otherwise a seek or hopping receiver would redraw
        the e-paper on every sample.
        """
        with self.lock:
            state = self.state
            centre = (state.centre_mhz if state.mode in ("PANO", "LIVE", "FM", "NFM", "AM", "USB", "LSB", "CW")
                      and not state.fm_seeking else None)
            airband = state.aircraft_comms_mhz if state.aircraft_listen and not state.aircraft_scan else None
            ble_channel = state.ble_channel if not state.ble_hop else None
            selection = ((state.aircraft_dwell_s, state.aircraft_scan_sources) if state.aircraft_dwell_s
                         else state.aircraft_source)
            return (state.profile.key, state.mode, state.band, state.gain, state.paused, state.peak_hold,
                    state.fm_volume, state.fm_muted, state.voice_squelch_db, state.rf_denoise, state.aircraft_listen,
                    state.aircraft_scan, state.survey_band, state.survey_channel, state.ble_hop,
                    centre, airband, ble_channel, selection)

    def _row(self, row, acquired_at):
        """Engine thread, state lock held: keep the strongest level of every column."""
        reduced = widgets.resample_max(row, PLOT_W)
        with self._tap_lock:
            if self._held is None or len(self._held) != len(reduced):
                self._held = reduced
            else:
                np.fmax(self._held, reduced, out=self._held)

    def snapshot(self):
        with self.lock:
            state = self.state
            snap = SimpleNamespace(**{name: getattr(state, name) for name in _FIELDS})
            wifi = state.mode == "WIFI" or self.page == "wifi"
            snap.aps = list(state.aps) if wifi else []
            for name in _WIFI_TABLES[1:]:
                setattr(snap, name, dict(getattr(state, name)) if wifi else {})
            snap.host_bluetooth = state.profile.key in _HOST_BLUETOOTH
            devices = (state.bt_devices if snap.host_bluetooth else state.ble_devices) if state.mode == "BLE" else {}
            snap.devices = {key: dict(device) for key, device in devices.items()}
            snap.bt_status = dict(state.bt_status)
        try:
            snap.position = self._receiver() if self._receiver is not None else snap.aircraft_receiver
        except Exception:  # noqa: BLE001 - a position source must not stop the picture
            snap.position = snap.aircraft_receiver
        return snap

    def say(self, text):
        self.note, self._note_until = text, time.monotonic() + NOTE_S

    def _post(self, command, *args):
        self.pending = self.engine.post(command, *args)

    def _range(self, data, peak):
        """The level range of the plot: hog's autoscale, eased faster for a slow display."""
        finite = data[np.isfinite(data)]
        if not len(finite):
            return self._lo, self._hi
        floor, top = float(np.percentile(finite, 8)), float(finite.max())
        if peak is not None:
            held = peak[np.isfinite(peak)]
            if len(held):
                top = max(top, float(held.max()))
        lo = floor - 6.0
        hi = max(top + 8.0, lo + 30.0)
        if self._snap_range > 0:
            self._snap_range -= 1
            self._lo, self._hi = lo, hi
        else:
            self._lo = min(0.5 * self._lo + 0.5 * lo, floor - 1.0)
            self._hi = max(0.5 * self._hi + 0.5 * hi, top + 1.0)
        return self._lo, self._hi

    def _spectrum_data(self, snap):
        if snap.mode in ("PANO", "WIFI"):
            return snap.pano, snap.pano_peak, snap.pano_f0, snap.pano_f1
        return snap.live, snap.live_peak, snap.live_f0, snap.live_f1

    def _take_row(self, snap, f0, f1, now):
        """Move what was received since the last frame into the waterfall."""
        key = (snap.mode if snap.mode != "WIFI" else "PANO", snap.band if snap.mode == "PANO" else "",
               round(f0, 6), round(f1, 6))
        with self._tap_lock:
            held, self._held = self._held, None
        if key != self._wf_key:
            self._wf_key = key
            self.rows.clear()
            self._snap_range = 3
            return                              # those levels may belong to the previous span
        if held is not None and not snap.paused:
            self.rows.appendleft((held, now))

    def aircraft_rows(self, snap):
        now = time.monotonic()
        picture = aircraft.traffic_picture(snap.aircraft_retained, snap.aircraft_snapshot, now)
        return aircraft_view.rows(picture, now, receiver=snap.position)

    # ---------------------------------------------------------------- keys
    def key(self, button, kind=bp.PRESS, count=1):
        """One button event from the badge."""
        try:
            self._key(button, kind)
        except Exception as exc:  # noqa: BLE001 - a button that cannot be applied is said, not fatal
            self.say("%s: %s" % (type(exc).__name__, exc))

    def _key(self, button, kind):
        self._repeats = self._repeats + 1 if kind == bp.REPEAT else 0
        snap = self.snapshot()
        if kind == bp.LONG and button == bp.BUTTON_C:
            self.menu, self.overlay = None, None
            self.full_refresh = True
            self.say("Display refreshed")
            return
        # A and B have one meaning each: held a little longer, they still act.
        if self.menu is not None:
            self._menu_key(button, snap)
        elif self.overlay is not None:
            self._overlay_key(button, snap)
        elif button == bp.BUTTON_C:
            self.menu, self.menu_scroll = 0, 0
        else:
            getattr(self, "_key_" + self.kind(snap))(button, snap)

    def kind(self, snap) -> str:
        """The view the badge shows: the session's, or the badge's own page over it."""
        kind = view_kind(snap)
        if self.page == "wifi" and kind != "wifi":
            if snap.wifi_enabled or snap.aps or snap.profile.key == "c5":
                return "wifi"
            self.page = None                    # the receiver that filled the list has left the session
        return kind

    def _steps(self) -> int:
        """A held button moves faster: single steps, then fives, then twenty-fives."""
        return 1 if self._repeats < 4 else 5 if self._repeats < 10 else 25

    def _focus_name(self, kind, snap) -> str:
        names = _FOCUS[kind]
        if kind == "audio" and snap.mode == "FM":
            names = names[:3]                   # broadcast FM has no squelch
        self.focus[kind] %= len(names)
        return names[self.focus[kind]]

    def _cycle_focus(self, kind, snap):
        self.focus[kind] += 1
        self._focus_name(kind, snap)

    def _volume(self, up):
        self._post("fm_volume", 0.1 if up else -0.1)

    def _key_spectrum(self, button, snap):
        if button == bp.BUTTON_A:
            self._cycle_focus("spectrum", snap)
        elif button == bp.BUTTON_B:
            self._post("mode", "LIVE" if snap.mode == "PANO" else "PANO")
        elif button in (bp.BUTTON_UP, bp.BUTTON_DOWN):
            up = button == bp.BUTTON_UP
            focus = self._focus_name("spectrum", snap)
            if focus == "tune":
                for _ in range(self._steps()):
                    self._post("control", "RIGHT" if up else "LEFT")
            elif focus == "jump" and snap.mode == "PANO":
                # Every band the session has a panorama of, as the terminal's
                # band key walks them: one of another receiver hands over to it.
                names = tuple(dict.fromkeys(name for profile in (snap.receiver_profiles or (snap.profile,))
                                            if "PANO" in profile.modes for name in profile.bands))
                index = names.index(snap.band) if snap.band in names else 0
                self._post("band", names[(index + (1 if up else -1)) % len(names)])
            elif focus == "jump":
                self._post("control", "PGDN" if up else "PGUP")
            else:
                self._post("control", "G" if up else "g")

    def _key_audio(self, button, snap):
        if button == bp.BUTTON_A:
            self._cycle_focus("audio", snap)
        elif button == bp.BUTTON_B:
            if snap.mode == "FM":
                self._post("fm_seek_stop") if snap.fm_seeking else self._post("fm_seek", 1)
            else:
                self._post("fm_mute")
        elif button in (bp.BUTTON_UP, bp.BUTTON_DOWN):
            up = button == bp.BUTTON_UP
            focus = self._focus_name("audio", snap)
            if focus == "tune":
                for _ in range(min(self._steps(), 5)):
                    self._post("control", "RIGHT" if up else "LEFT")
            elif focus == "jump":
                self._post("control", "PGDN" if up else "PGUP")
            elif focus == "volume":
                self._volume(up)
            else:
                self._post("voice_squelch", 1.0 if up else -1.0)

    def _key_airband(self, button, snap):
        if button == bp.BUTTON_A:
            self._cycle_focus("airband", snap)
        elif button == bp.BUTTON_B:
            self._post("aircraft_scan_next" if snap.aircraft_scan and snap.aircraft_scan_holding else "aircraft_scan")
        elif button in (bp.BUTTON_UP, bp.BUTTON_DOWN):
            up = button == bp.BUTTON_UP
            focus = self._focus_name("airband", snap)
            if focus == "channel":
                self._post("aircraft_comms_step", "RIGHT" if up else "LEFT")
            elif focus == "fine":
                self._post("aircraft_comms_step", "UP" if up else "DOWN")
            elif focus == "volume":
                self._volume(up)
            else:
                self._post("voice_squelch", 1.0 if up else -1.0)

    def _select(self, rows, delta):
        """Move the highlighted aircraft; it is an address, so it follows its aircraft."""
        if not rows:
            self.selected = None
            return
        addresses = [str(row.get("hex", "")) for row in rows]
        index = addresses.index(self.selected) if self.selected in addresses else 0
        self.selected = addresses[max(0, min(len(rows) - 1, index + delta))]

    def _key_aircraft(self, button, snap):
        rows = self.aircraft_rows(snap)
        if button in (bp.BUTTON_UP, bp.BUTTON_DOWN):
            self._select(rows, (-1 if button == bp.BUTTON_UP else 1) * self._steps())
        elif button == bp.BUTTON_A:
            self._select(rows, 0)
            if self.selected is not None:
                self.overlay, self.overlay_scroll = "detail", 0
        elif button == bp.BUTTON_B:
            if aircraft_sources.registration_only(snap.aircraft_source, snap.aircraft_retained):
                self.say("ACARS reports have no positions")
            elif not self.map and snap.position is None:
                self.say("The map needs the receiver's position")
            else:
                self.map = not self.map

    def _key_other(self, button, snap):
        pass                                    # only the menu acts here

    @staticmethod
    def _step_identity(identities, selected, delta):
        """The identity `delta` rows from the selected one; lists change under the selection."""
        if not identities:
            return None
        index = identities.index(selected) if selected in identities else 0
        return identities[max(0, min(len(identities) - 1, index + delta))]

    def _live_wifi(self, snap) -> bool:
        """Whether the list comes from received frames (a receiver that hops) and not from scans."""
        return view_kind(snap) == "wifi" and bool(getattr(snap.profile, "monitor_hop", False))

    def _key_wifi(self, button, snap):
        identities = [(ap[0], ap[1]) for ap in snap.aps]
        if button in (bp.BUTTON_UP, bp.BUTTON_DOWN):
            self.wifi_selected = self._step_identity(identities, self.wifi_selected,
                                                     (-1 if button == bp.BUTTON_UP else 1) * self._steps())
        elif button == bp.BUTTON_A:
            self.wifi_selected = self._step_identity(identities, self.wifi_selected, 0)
            if self.wifi_selected is not None:
                self.overlay, self.overlay_scroll = "network", 0
        elif button == bp.BUTTON_B:
            if self._live_wifi(snap):
                # A receiver that hops is held on the highlighted network's
                # channel, so that its stations fill in, and let go again.
                if snap.survey_channel:
                    self._post("wifi_select", 0)
                    self.say("Hopping all channels again")
                elif self.wifi_selected in identities:
                    self._post("wifi_select", int(self.wifi_selected[1]))
                    self.say("Holding %d MHz" % self.wifi_selected[1])
            elif snap.survey_running:
                self.say("A scan is running")
            elif snap.wifi_enabled:
                self._post("wifi_scan")         # the card beside the tuned receiver: that one keeps its stream
                self.say("Scan requested")
            else:
                self._post("mode", "WIFI")      # a receiver that looks by scanning: its Wi-Fi key
                self.say("Scan requested")

    def _key_bluetooth(self, button, snap):
        identities = [key for key, _ in self._bluetooth_rows(snap)]
        if button in (bp.BUTTON_UP, bp.BUTTON_DOWN):
            self.ble_selected = self._step_identity(identities, self.ble_selected,
                                                    (-1 if button == bp.BUTTON_UP else 1) * self._steps())
        elif button == bp.BUTTON_A:
            self.ble_selected = self._step_identity(identities, self.ble_selected, 0)
            if self.ble_selected is not None:
                self.overlay, self.overlay_scroll = "device", 0
        elif button == bp.BUTTON_B:
            if not snap.host_bluetooth:
                self._post("control", "t")      # the packet catcher: hop its three channels, or stay on one
            elif snap.bt_status.get("error"):
                self._post("bluetooth_retry")
                self.say("Bluetooth scan restarting")

    def _overlay_key(self, button, snap):
        if button == bp.BUTTON_UP:
            self.overlay_scroll = max(0, self.overlay_scroll - 4)
        elif button == bp.BUTTON_DOWN:
            self.overlay_scroll += 4
        else:
            self.overlay = None

    # ---------------------------------------------------------------- menu
    def menu_items(self, snap) -> list:
        """(label, action, active) rows; active is None for a row that is not a switch."""
        available = set(snap.profile.modes)
        for profile in snap.receiver_profiles or ():
            available |= set(profile.modes)
        kind = self.kind(snap)
        items = [(label, ("mode", mode), snap.mode == mode and self.page is None)
                 for label, mode in (("Spectrum", "LIVE"), ("Panorama", "PANO"), ("FM radio", "FM"),
                                     ("AM voice", "AM"), ("NFM voice", "NFM"), ("USB audio", "USB"),
                                     ("LSB audio", "LSB"), ("CW audio", "CW"), ("Aircraft", "ADSB"))
                 if mode in available]
        if snap.wifi_enabled or "WIFI" in available:
            items.append(("Wi-Fi networks", ("wifi",), kind == "wifi"))
        if "BLE" in available:
            items.append(("Bluetooth", ("mode", "BLE"), snap.mode == "BLE" and self.page is None))
        if len(snap.receiver_profiles) > 1:
            items.extend(("Receiver: " + _RECEIVER_TITLES.get(profile.key, profile.key),
                          ("receiver", profile.key), snap.profile.key == profile.key)
                         for profile in snap.receiver_profiles)
        if snap.mode == "ADSB":
            items.append(("Airband listening", ("listen",), bool(snap.aircraft_listen)))
            if not aircraft_sources.registration_only(snap.aircraft_source, snap.aircraft_retained):
                items.append(("Map range %d NM" % RANGES_NM[self.range_index], ("range",), None))
        if kind in ("spectrum", "audio"):
            items.append(("Peak hold", ("peak",), bool(snap.peak_hold)))
            if snap.profile.gain_control:
                items.append(("Automatic gain", ("auto",), snap.gain is None))
        if "FM" in available:
            items.append(("Mute the uConsole", ("mute",), bool(snap.fm_muted)))
        items += [
            ("Pause", ("pause",), bool(snap.paused)),
            ("Picture every %s" % self.interval_text(), ("interval",), None),
            ("Sleep between pictures: %s" % self.sleep_text(), ("sleep",), None),
            ("White background", ("invert",), self.invert),
            ("Refresh the display", ("full",), None),
            ("About", ("info",), None),
        ]
        return items

    def _menu_key(self, button, snap):
        items = self.menu_items(snap)
        self.menu = min(self.menu, len(items) - 1)
        if button in (bp.BUTTON_B, bp.BUTTON_C):
            self.menu = None
            return
        if button in (bp.BUTTON_UP, bp.BUTTON_DOWN):
            self.menu = (self.menu + (-1 if button == bp.BUTTON_UP else 1)) % len(items)
            return
        action = items[self.menu][1]
        name = action[0]
        if name == "mode":
            self.page = None
            self._post("mode", action[1])
            self.menu = None
        elif name == "receiver":
            self.page = self.overlay = None
            self.overlay_scroll = 0
            self._post("receiver", action[1])
            self.menu = None
        elif name == "wifi":
            self.menu = None
            if view_kind(snap) == "wifi":
                pass                            # the session shows them already
            elif snap.wifi_enabled or snap.profile.key == "c5":
                # The list is there without leaving what the session does:
                # the card beside the tuned receiver scans on its own, and
                # the C5 keeps its last survey. One that has none yet is asked.
                self.page = "wifi"
                if not snap.survey_time and not snap.survey_running:
                    if snap.wifi_enabled:
                        self._post("wifi_scan")
                    else:
                        self._post("mode", "WIFI")
            else:
                self._post("mode", "WIFI")      # another receiver's view: the session goes there
        elif name == "listen":
            self._post("aircraft_listen", not snap.aircraft_listen)
            self.menu = None
        elif name == "range":
            self.range_index = (self.range_index + 1) % len(RANGES_NM)
            self._changed()
        elif name == "peak":
            self._post("control", "p")
        elif name == "auto":
            # A switch, as the star says. Turning it off keeps the level
            # automatic gain had reached, which is where a manual step starts.
            if snap.gain is None:
                index = snap.rf_gain_index
                if type(index) is not int:
                    index = rfauto.default_index(snap.gain_values) if snap.gain_values else 0
                self._post("gain", index)
            else:
                self._post("gain", None)
        elif name == "mute":
            self._post("fm_mute")
        elif name == "pause":
            self._post("control", "SPACE")
        elif name == "interval":
            self.next_interval()
        elif name == "sleep":
            self.next_sleep()
        elif name == "invert":
            self.toggle_white()
        elif name == "full":
            self.full_refresh = True
            self.menu = None
        elif name == "info":
            self.menu, self.overlay, self.overlay_scroll = None, "info", 0

    # ------------------------------------------------------------- drawing
    def frame(self, now=None) -> np.ndarray:
        """The picture to show now: rows by columns of 0 (black) and 1 (white)."""
        now = time.monotonic() if now is None else now
        snap = self.snapshot()
        c = Canvas()
        try:
            keys = getattr(self, "_draw_" + self.kind(snap))(c, snap, now)
            if self.menu is not None:
                self._draw_menu(c, snap)
                keys = ("choose", "back", "close")
            elif self.overlay == "detail":
                keys = self._draw_detail(c, snap) or keys
            elif self.overlay == "network":
                keys = self._draw_network(c, snap)
            elif self.overlay == "device":
                keys = self._draw_device(c, snap)
            elif self.overlay == "info":
                self._draw_info(c, snap)
                keys = ("close", "close", "close")
        except Exception as exc:  # noqa: BLE001 - a view that cannot draw says so; the link stays up
            c = Canvas()
            self._frame(c, "BADGE VIEW FAILED")
            self._message(c, "%s: %s" % (type(exc).__name__, exc))
            self.menu = self.overlay = None
            keys = ("", "", "menu")
        self._draw_bars(c, snap, keys, now)
        return c.levels(self.invert)

    def _supplies(self):
        """The batteries the top bar names: the badge's, then that of the computer hog runs on."""
        try:
            host = host_supply(self.power())
        except Exception:  # noqa: BLE001 - a battery that cannot be read is left out
            host = None
        return badge_supply(self.link.get("supply")), host

    def _draw_bars(self, c, snap, keys, now):
        c.fill(0, 0, WIDTH, BAR_H, WHITE)
        name = "SPECTRUMHOG  "
        if self.note and now < self._note_until:
            name, text = "", self.note
        elif snap.error:
            name, text = "", "! " + str(snap.error)
        elif not snap.connected:
            text = "connecting to the radio"
        else:
            text = self._status(snap)
        text = _ascii(text)
        # Beside the clock, the batteries: in words while what the bar says
        # has room, then without hog's name, then as a letter each. A level
        # that is low carries a mark.
        clock = self.clock()
        levels = [(label, level + ("!" if low else "")) for label, found in zip(("badge", "hog"), self._supplies())
                  if found is not None for level, _, low in (found,)]
        words = "  ".join(["%s %s" % pair for pair in levels] + [clock])
        letters = " ".join(["%s%s" % (label[0].upper(), level.replace("USB", " USB")) for label, level in levels]
                           + [clock])
        for left, right in ((name + text, words), (text, words), (name + text, letters), (text, letters)):
            room = WIDTH - 6 - text_width(right) - 2 * CELL_W
            if text_width(left) <= room:
                break
        c.text_right(WIDTH - 3, 1, right, BLACK, font=BITMAP6)
        c.text(3, 1, fit(left, room), BLACK, font=BITMAP6)
        c.fill(0, KEYS_Y, WIDTH, KEYS_H, WHITE)
        for index, label in enumerate(keys):
            if label:
                text = "%s %s" % ("ABC"[index], label)
                c.text(KEY_CENTRES[index] - text_width(text) // 2, KEYS_Y + 1, text, BLACK, font=BITMAP6)

    def _status(self, snap) -> str:
        kind = self.kind(snap)
        if kind == "wifi":
            return self._wifi_status(snap)
        if kind == "bluetooth":
            return self._bluetooth_status(snap)
        if kind in ("audio", "airband"):
            return str(snap.fm_status or "")
        if kind == "aircraft":
            return str(snap.aircraft_error or snap.aircraft_status or "")
        if kind == "spectrum":
            if snap.paused:
                return "PAUSED"
            rate = snap.sweeps_per_s if snap.mode == "PANO" else snap.frames_per_s
            name = {"aiov2": "AIO v2", "c5": "C5", "ac1200": "AC1200", "mediatek": "AC1200"}.get(snap.profile.key, "")
            return ("%s  %.0f %s" % (name, rate, "sweeps/s" if snap.mode == "PANO" else "fps")) if rate else name
        return ""

    def _frame(self, c, title, right="", short_right=""):
        c.frame(0, FRAME_Y, WIDTH, FRAME_H)
        end = c.text(8, TITLE_Y, " %s " % fit(title, WIDTH - 40), WHITE, BLACK)
        for label in (right, short_right):
            if label and end + text_width(label) + 3 * CELL_W <= WIDTH - 8:
                c.text_right(WIDTH - 8, TITLE_Y, " %s " % label, WHITE, BLACK)
                break

    def _message(self, c, text, y0=IN_Y, y1=IN_B):
        lines = wrap(text, TEXT_COLUMNS - 2)[:(y1 - y0) // CELL_H]
        top = y0 + ((y1 - y0) - len(lines) * CELL_H) // 2
        for index, line in enumerate(lines):
            c.text_centre(IN_X, IN_W, top + index * CELL_H, _ascii(line))

    # ............................................................ spectrum
    def _plot(self, c, snap, y, h, lo, hi, cols, peak_cols, f0, f1, labels=True):
        """Bars for the levels, a line for the held peaks, a dotted grid every 10 dB."""
        span = hi - lo
        c.vline(PLOT_X - 2, y, h, WHITE)
        last_label = None
        for db in range(int(math.ceil(lo / 10.0)) * 10, int(hi) + 1, 10) if labels else ():
            row = y + h - 1 - int(round((db - lo) / span * (h - 1)))
            if y <= row < y + h:
                c.dotted_h(PLOT_X, row, PLOT_W, WHITE, 4)
                if (last_label is None or last_label - row >= CELL_H) and row - 3 >= y - 2:
                    c.text_right(PLOT_X - 4, row - 3, "%d" % db)
                    last_label = row
        if f1 > f0 and f0 <= snap.centre_mhz <= f1:
            c.dotted_v(PLOT_X + int((snap.centre_mhz - f0) / (f1 - f0) * (PLOT_W - 1)), y, h, WHITE, 2)
        level = np.clip((np.nan_to_num(cols, nan=lo) - lo) / span, 0.0, 1.0)
        heights = np.where(np.isfinite(cols), np.maximum(1, np.round(level * h)), 0).astype(int)
        area = np.arange(h, 0, -1)[:, None] <= heights[None, :]
        box = c.tone[y:y + h, PLOT_X:PLOT_X + PLOT_W]
        # The body of a bar is grey and its top white: the trace reads as a
        # line over a shaded floor instead of a white block.
        body = area & (np.arange(h, 0, -1)[:, None] < heights[None, :])
        box[body] = 0.5
        c.dither[y:y + h, PLOT_X:PLOT_X + PLOT_W][body] = True
        top = area & ~body
        box[top] = WHITE
        c.dither[y:y + h, PLOT_X:PLOT_X + PLOT_W][top] = False
        if peak_cols is not None:
            held = np.clip((np.nan_to_num(peak_cols, nan=lo) - lo) / span, 0.0, 1.0)
            rows = y + h - np.maximum(1, np.round(held * h)).astype(int)
            for column in np.nonzero(np.isfinite(peak_cols))[0][::2]:      # every other column: a dotted line
                if rows[column] < y + h - heights[column]:
                    c.pixel(PLOT_X + int(column), int(rows[column]), WHITE)

    def _axis(self, c, snap, y, f0, f1, cols):
        """The frequency axis under a plot: ticks, their MHz, the tuned frequency and the peak."""
        c.hline(PLOT_X - 2, y, PLOT_W + 2, WHITE)
        if not f1 > f0:
            return
        decimals, ticks = widgets.axis_ticks(f0, f1, 5)
        if all(float(tick).is_integer() for tick in ticks):
            decimals = 0                        # 2425, not 2425.0
        end = PLOT_X - 2
        c.text(IN_X, y + 4, "MHz")
        for tick in ticks:
            x = PLOT_X + int(round((tick - f0) / (f1 - f0) * (PLOT_W - 1)))
            c.vline(x, y + 1, 2, WHITE)
            label = "%.*f" % (decimals, tick)
            start = min(max(x - text_width(label) // 2, PLOT_X), PLOT_X + PLOT_W - text_width(label))
            if start >= end + CELL_W:
                c.text(start, y + 4, label)
                end = start + text_width(label)
        if f0 <= snap.centre_mhz <= f1:
            x = PLOT_X + int((snap.centre_mhz - f0) / (f1 - f0) * (PLOT_W - 1))
            for row in range(3):                # a solid triangle under the tuned frequency
                c.hline(x - row, y + 1 + row, 2 * row + 1, WHITE)

    def _waterfall(self, c, y, h, lo, hi, now, ages=True):
        """Rows of the strongest levels between pictures, newest on top."""
        count = min(len(self.rows), h // WF_ROW_PX)
        if not count:
            return
        # The floor sits a little above `lo`: lift it out, so quiet spectrum
        # is black and only what stands above the noise is drawn.
        low, high = lo + 9.0, hi - 6.0
        tones = np.zeros((count * WF_ROW_PX, PLOT_W), dtype=np.float32)
        for index in range(count):
            levels = self.rows[index][0]
            tone = np.clip((np.nan_to_num(levels, nan=low) - low) / max(1.0, high - low), 0.0, 1.0)
            tones[index * WF_ROW_PX:(index + 1) * WF_ROW_PX] = tone[:PLOT_W]
        c.image(PLOT_X, y, tones)
        if ages:
            c.text(IN_X, y, "now")
            age = now - self.rows[count - 1][1]
            if count * WF_ROW_PX >= 2 * CELL_H + 2 and age >= 1:
                c.text(IN_X, y + count * WF_ROW_PX - CELL_H + 1,
                       "%ds" % round(age) if age < 100 else "%dm" % round(age / 60))

    def _draw_spectrum(self, c, snap, now):
        data, peak, f0, f1 = self._spectrum_data(snap)
        focus = self._focus_name("spectrum", snap)
        focus_label = {"tune": "tune", "jump": "band" if snap.mode == "PANO" else "jump", "gain": "gain"}[focus]
        keys = ("▲▼ " + focus_label, "live" if snap.mode == "PANO" else "pano", "menu")
        title = "%s %s MHz" % (_MODE_TITLES.get(snap.mode, snap.mode), mhz_text(snap.centre_mhz))
        self._frame(c, title, gain_text(snap) + ("  peak" if snap.peak_hold else ""))
        self._take_row(snap, f0, f1, now)
        if data is None or not len(data):
            self._message(c, "waiting for the radio..." if snap.connected else
                          str(snap.error or "connecting to the radio..."))
            return keys
        peak = peak if snap.peak_hold and peak is not None and len(peak) == len(data) else None
        lo, hi = self._range(data, peak)
        cols = widgets.resample_max(data, PLOT_W)
        peak_cols = widgets.resample_max(peak, PLOT_W) if peak is not None else None
        self._plot(c, snap, 20, 38, lo, hi, cols, peak_cols, f0, f1)
        self._axis(c, snap, 58, f0, f1, cols)
        c.rule(0, 74, WIDTH)
        label = " WATERFALL  %g-%g MHz " % (f0, f1)
        end = c.text(8, 71, label, WHITE, BLACK)
        if f1 > f0 and f0 <= snap.centre_mhz <= f1:
            index = min(len(data) - 1, max(0, int((snap.centre_mhz - f0) / (f1 - f0) * len(data))))
            if np.isfinite(data[index]):
                readout = " %+.0f dB " % data[index]
                if peak is not None and np.isfinite(peak[index]):
                    readout = " %+.0f dB  pk %+.0f " % (data[index], peak[index])
                if end + text_width(readout) + CELL_W <= WIDTH - 8:
                    c.text_right(WIDTH - 8, 71, readout, WHITE, BLACK)
        self._waterfall(c, 80, IN_B - 80, lo, hi, now)
        return keys

    # ............................................................... audio
    def _draw_audio(self, c, snap, now):
        focus = self._focus_name("audio", snap)
        keys = ("▲▼ " + focus,
                ("stop" if snap.fm_seeking else "seek") if snap.mode == "FM" else
                ("unmute" if snap.fm_muted else "mute"), "menu")
        self._frame(c, _MODE_TITLES.get(snap.mode, snap.mode), self._volume_text(snap))
        station = snap.fm_rds
        name = ""
        lines = []
        if snap.mode == "FM":
            if station is not None:
                name = (station.ps or station.ps_partial or "").strip()
                if station.rt:
                    lines.append(station.rt)
            if snap.fm_seeking:
                lines.insert(0, "Seeking...")
        else:
            name = "OPEN" if snap.voice_squelch_open else "closed"
            tone = (snap.voice_tone_hz or snap.voice_tone_last_hz) if snap.mode == "NFM" else None
            lines.append("squelch %.0f dB%s%s" % (snap.voice_squelch_db, "  tone %.1f Hz" % tone if tone else "",
                                                  "  denoise" if snap.rf_denoise else ""))
        self._audio_panel(c, snap, mhz_text(snap.centre_mhz), name, lines, now)
        return keys

    def _volume_text(self, snap) -> str:
        return "MUTED" if snap.fm_muted else "volume %d%%" % round(snap.fm_volume * 100)

    def _audio_panel(self, c, snap, frequency, name, lines, now):
        """The tuned channel in large digits, what is known about it, and its spectrum."""
        scale = 3 if len(frequency) <= 7 else 2
        end = c.text(IN_X + 3, 22, frequency, scale=scale)
        c.text(end + 3, 22 + CELL_H * (scale - 1), "MHz")
        if name:
            c.text_right(IN_R - 3, 22, fit(_ascii(name), 96, 2), scale=2)
        snr = snap.fm_snr_db
        if snr is not None and math.isfinite(snr):
            c.text_right(IN_R - 3, 40, "SNR %.0f dB" % snr)
        y = 49
        # The line is inset. A line that fits is kept as written, spaces and
        # all. One that does not is folded to the pixels it is given, or the
        # last letter is cut off and the next line never sees it.
        columns = (IN_W - 6) // CELL_W
        folded = []
        for line in lines:
            text = _ascii(line)
            if not text:
                continue
            folded.extend([text] if len(text) <= columns else wrap(text, columns))
            if len(folded) >= 2:
                break
        for line in folded[:2]:
            c.text(IN_X + 3, y, line)
            y += CELL_H + 1
        data, peak, f0, f1 = self._spectrum_data(snap)
        self._take_row(snap, f0, f1, now)
        top = 70
        c.rule(0, top, WIDTH)
        if data is None or not len(data):
            return
        lo, hi = self._range(data, None)
        self._plot(c, snap, top + 5, 20, lo, hi, widgets.resample_max(data, PLOT_W), None, f0, f1, labels=False)
        c.text(IN_X, top + 6, "dB")
        c.text(IN_X, top + 6 + CELL_H, "%4.0f" % hi, maxw=PLOT_X - IN_X - 4)
        self._waterfall(c, top + 27, IN_B - (top + 27), lo, hi, now, ages=False)

    def _draw_airband(self, c, snap, now):
        focus = self._focus_name("airband", snap)
        label = {"channel": "25 kHz", "fine": "8.33 kHz"}.get(focus, focus)
        scanning = snap.aircraft_scan
        keys = ("▲▼ " + label, ("next" if snap.aircraft_scan_holding else "stop") if scanning else "scan", "menu")
        self._frame(c, "AIRBAND AM", self._volume_text(snap))
        lines = ["squelch %.0f dB%s" % (snap.voice_squelch_db, "  denoise" if snap.rf_denoise else "")]
        if scanning and snap.aircraft_scan_total:
            lines[0] += "  scan %d/%d" % (snap.aircraft_scan_position, snap.aircraft_scan_total)
        hits = ["%s %+.0f" % (mhz_text(hit[0]), hit[1]) for hit in (snap.aircraft_scan_hits or ())[:4]
                if len(hit) >= 2]
        if hits:
            lines.append("heard " + "  ".join(hits))
        self._audio_panel(c, snap, mhz_text(snap.aircraft_comms_mhz),
                          "OPEN" if snap.voice_squelch_open else "closed", lines, now)
        return keys

    # ............................................................ aircraft
    @staticmethod
    def _aircraft_line(row, address_width=6, registration_only=True, age_width=4) -> str:
        if registration_only and row.get("type") == "acars":
            return aircraft_view.acars_line(row, TEXT_COLUMNS - 1)
        altitude = aircraft_view.column_value(row, aircraft_view.altitude_key(row), 6, "%.0f")
        if altitude != "--" and len(altitude) < 7:
            altitude += aircraft_view.trend(row)
        return "%-*s %-8s %7s %5s %6s %3s %*s" % (
            address_width, aircraft_view.value(row, "hex").upper(), aircraft_view.value(row, "flight")[:8], altitude,
            aircraft_view.column_value(row, "gs", 5, "%.0f"), aircraft_view.column_value(row, "_range_nm", 6, "%.1f"),
            aircraft_view.column_value(row, "_bearing_deg", 3, "%.0f"),
            age_width, aircraft_view.column_value(row, "_age", age_width, "%.0f"))

    def _draw_aircraft(self, c, snap, now):
        rows = self.aircraft_rows(snap)
        addresses = [str(row.get("hex", "")) for row in rows]
        if self.selected not in addresses:
            self.selected = addresses[0] if addresses else None
        messages = snap.aircraft_snapshot.messages if snap.aircraft_snapshot is not None else 0
        source = aircraft_sources.SOURCES[snap.aircraft_source]
        title = source.title
        if snap.aircraft_dwell_s:
            selected, total = len(snap.aircraft_scan_sources), len(aircraft_sources.SOURCES)
            subset = " %d/%d" % (selected, total) if selected < total else ""
            title += "  SCAN%s %ds" % (subset, snap.aircraft_dwell_s)
        self._frame(c, title, "%d aircraft" % len(rows), "%d acft" % len(rows))
        if snap.position is None:
            self.map = False
        registration_only = aircraft_sources.registration_only(snap.aircraft_source, snap.aircraft_retained)
        keys = ("details", "" if registration_only else "list" if self.map else "map", "menu")
        if self.map and not registration_only:
            self._draw_map(c, snap, rows)
            return keys
        if not rows:
            # The top bar already carries the decoder's status; say what the empty table means.
            self._message(c, str(snap.aircraft_error) if snap.aircraft_error else
                          "No aircraft heard yet." if snap.aircraft_snapshot is not None else
                          str(snap.aircraft_status or "Starting the aircraft decoder..."))
            return keys
        y = IN_Y + 1
        alerts = [(row, aircraft_view.alert(row)) for row in rows]
        alerts = [(row, found) for row, found in alerts if found is not None]
        if alerts:
            row, (kind, reason) = alerts[0]
            c.text(IN_X + 1, y, fit("! %s %s: %s" % (kind.upper(), aircraft_view.value(row, "hex").upper(), reason),
                                    IN_W - 2))
            y += LIST_PITCH
        # Three digits cover the longest scan window (900 s), leaving room for @ and a full registration.
        address_width = max(6, max(map(len, addresses)))
        age_width = 3 if address_width == 8 else 4
        label = "ID" if any(a.startswith(("@", "~")) for a in addresses) else "ICAO"
        header = (aircraft_view.acars_line(width=TEXT_COLUMNS - 1) if registration_only else
                  "%-*s %-8s %7s %5s %6s %3s %*s" % (
                      address_width, label, "CALLSIGN", "ALT ft", "GS kt", "RNG NM", "BRG", age_width, "AGE"))
        c.text(IN_X + 1 + CELL_W, y, header)
        y += LIST_PITCH + 1
        visible = (IN_B - LIST_PITCH - y) // LIST_PITCH
        index = addresses.index(self.selected)
        self.list_scroll = max(0, min(self.list_scroll, len(rows) - visible))
        if index < self.list_scroll:
            self.list_scroll = index
        if index >= self.list_scroll + visible:
            self.list_scroll = index - visible + 1
        for offset, row in enumerate(rows[self.list_scroll:self.list_scroll + visible]):
            line_y = y + offset * LIST_PITCH
            chosen = self.list_scroll + offset == index
            c.text(IN_X + 1, line_y, (">" if chosen else "!" if aircraft_view.alert(row) else " ")
                   + fit(self._aircraft_line(row, address_width, registration_only, age_width), IN_W - CELL_W - 2))
            if chosen:
                c.invert(IN_X, line_y - 1, IN_W, LIST_PITCH)
        c.text(IN_X + 1, IN_B - CELL_H, fit("%d/%d | %d messages%s" % (
            index + 1, len(rows), messages, "" if snap.position is not None else " | no receiver position"), IN_W - 2))
        return keys

    def _draw_map(self, c, snap, rows):
        receiver = (round(snap.position[0], 2), round(snap.position[1], 2))
        range_nm = RANGES_NM[self.range_index]
        points, places, scale = _basemap(receiver, range_nm)
        cx, cy = (IN_X + IN_R) // 2, (IN_Y + IN_B) // 2
        for x, y in points:
            c.pixel(x, y, WHITE)
        for ring in (range_nm, range_nm / 2):
            c.circle(cx, cy, ring * scale, WHITE, period=3)
        c.hline(cx - 2, cy, 5, WHITE)
        c.vline(cx, cy - 2, 5, WHITE)
        taken = []

        def label(x, y, text, inverse=False):
            box = (x, y, x + text_width(text), y + CELL_H)
            if box[0] < IN_X or box[2] > IN_R or box[1] < IN_Y or box[3] > IN_B:
                return False
            if any(box[0] < other[2] and other[0] < box[2] and box[1] < other[3] and other[1] < box[3]
                   for other in taken):
                return False
            taken.append(box)
            c.text(x, y, text, BLACK if inverse else WHITE, WHITE if inverse else BLACK)
            return True

        label(IN_X + 1, IN_Y + 1, "N↑ %d NM" % range_nm)
        taken.append((IN_X, IN_B - CELL_H - 1, IN_R, IN_B))       # the selected aircraft's readout
        east_per_degree = 60.0 * math.cos(math.radians(snap.position[0]))
        chosen = None
        marks = []
        for row in rows:
            lat, lon = row.get("lat"), row.get("lon")
            if not aircraft_view.valid_position(lat, lon):
                continue
            x = cx + ((lon - snap.position[1] + 180) % 360 - 180) * east_per_degree * scale
            y = cy - (lat - snap.position[0]) * 60.0 * scale
            if IN_X + 3 <= x < IN_R - 3 and IN_Y + 3 <= y < IN_B - CELL_H - 4:
                marks.append((int(round(x)), int(round(y)), row))
                if str(row.get("hex", "")) == self.selected:
                    chosen = marks[-1]
        for x, y, row in marks:
            self._plane(c, x, y, row.get("_fix_track", row.get("track")))
            taken.append((x - 5, y - 5, x + 6, y + 6))
        for x, y, row in sorted(marks, key=lambda mark: mark is not chosen):
            name = aircraft_view.value(row, "flight")
            name = name if name != "--" else aircraft_view.value(row, "hex").upper()
            if row.get("_retained_position"):
                name += " %.0fs" % row["_position_age"]
            for dx, dy in ((7, -3), (7, 4), (-7 - text_width(name), -3), (7, -11)):
                if label(x + dx, y + dy, name, inverse=chosen is not None and row is chosen[2]):
                    break
        for x, y, name in places:
            if label(x + 3, y - 3, _ascii(name)[:10]):
                c.fill(x - 1, y - 1, 2, 2, WHITE)
        if chosen is not None:
            row = chosen[2]
            text = " %s  %s ft  %s kt  %s°  %s NM " % (
                aircraft_view.value(row, "flight"), aircraft_view.column_value(row, aircraft_view.altitude_key(row), 6, "%.0f"),
                aircraft_view.column_value(row, "gs", 5, "%.0f"), aircraft_view.column_value(row, "track", 3, "%.0f"),
                aircraft_view.column_value(row, "_range_nm", 6, "%.1f"))
            if row.get("_retained_position"):
                text = " %s  LAST FIX %.0fs ago  %s NM " % (
                    row["hex"], row["_position_age"], aircraft_view.value(row, "_range_nm", "%.1f"))
            c.text(IN_X + 1, IN_B - CELL_H, fit(text, IN_W - 2), BLACK, WHITE)

    @staticmethod
    def _plane(c, x, y, track):
        """A solid arrowhead along the track; a square for an aircraft that reports none."""
        if not aircraft_view.number(track):
            c.fill(x - 2, y - 2, 4, 4, WHITE)
            c.fill(x - 1, y - 1, 2, 2, BLACK)
            return
        angle = math.radians(track)
        nose = (x + 6 * math.sin(angle), y - 6 * math.cos(angle))
        wings = [(x + 5 * math.sin(angle + turn), y - 5 * math.cos(angle + turn)) for turn in (2.5, -2.5)]
        for px in range(x - 7, x + 8):
            for py in range(y - 7, y + 8):
                signs = []
                for (ax, ay), (bx, by) in ((nose, wings[0]), (wings[0], wings[1]), (wings[1], nose)):
                    signs.append((bx - ax) * (py - ay) - (by - ay) * (px - ax))
                if all(sign >= -0.5 for sign in signs) or all(sign <= 0.5 for sign in signs):
                    c.pixel(px, py, WHITE)

    def _draw_other(self, c, snap, now):
        self._frame(c, _MODE_TITLES.get(snap.mode, snap.mode))
        self._message(c, "The terminal shows %s. The badge has the spectrum, audio, aircraft, Wi-Fi and "
                         "Bluetooth views: C opens the menu to choose one."
                      % _MODE_TITLES.get(snap.mode, snap.mode).lower())
        return ("", "", "menu")

    # ............................................................... Wi-Fi
    def _wifi_status(self, snap) -> str:
        """What the receiver that fills the list is doing, short enough for the top bar."""
        live = self._live_wifi(snap)
        if live:
            if snap.wifi_monitor.get("error"):
                return "! " + str(snap.wifi_monitor["error"])
            if snap.paused:
                return "PAUSED"
            if snap.survey_channel and snap.wifi_channel_mhz:
                return "holding %d MHz" % snap.wifi_channel_mhz
            return "hopping  %.0f frames/s" % snap.wifi_monitor.get("rate", 0.0)
        if snap.wifi_enabled and snap.wifi_error:
            return "! " + str(snap.wifi_error)
        if snap.survey_running:
            return "scanning..."
        if not snap.survey_time:
            return "no scan yet"
        return "scanned %s ago" % age_text(time.time() - snap.survey_time)

    def _draw_wifi(self, c, snap, now):
        """The networks the scan or the frame receiver listed, strongest first as the terminal has them."""
        aps = snap.aps
        live = self._live_wifi(snap)
        identities = [(ap[0], ap[1]) for ap in aps]
        # A network that left the list while its details are open stays the
        # one they are about: they say that it is gone, not what another is.
        if self.wifi_selected not in identities and self.overlay != "network":
            self.wifi_selected = identities[0] if identities else None
        self._frame(c, "WI-FI NETWORKS", "%d network%s" % (len(aps), "" if len(aps) == 1 else "s"))
        keys = ("details", ("hop" if snap.survey_channel else "hold") if live else "scan", "menu")
        if not aps:
            self._message(c, "No networks heard yet. Beacons arrive as the receiver reaches each channel." if live else
                          "A scan is running..." if snap.survey_running else
                          "No networks in the last scan. B scans again." if snap.survey_time else
                          "No scan yet. B scans.")
            return ("", keys[1], "menu")
        y = IN_Y + 1
        c.text(IN_X + 1 + CELL_W, y, "%-20s %4s %4s %-8s %4s" % ("SSID", "MHz", "dBm", "SECURITY", "STA"))
        y += LIST_PITCH + 1
        visible = (IN_B - LIST_PITCH - y) // LIST_PITCH
        index = identities.index(self.wifi_selected) if self.wifi_selected in identities else 0
        self.wifi_scroll = max(0, min(self.wifi_scroll, len(aps) - visible))
        if index < self.wifi_scroll:
            self.wifi_scroll = index
        if index >= self.wifi_scroll + visible:
            self.wifi_scroll = index - visible + 1
        for offset, ap in enumerate(aps[self.wifi_scroll:self.wifi_scroll + visible]):
            info = snap.wifi_details.get((ap[0], ap[1]), {})
            # The stations this receiver saw with the network, or the number
            # the network reports about itself, marked as the terminal marks it.
            if info.get("source") == "monitor":
                stations = str(info.get("clients", 0))
            else:
                stations = "%d*" % info["stations"] if info.get("stations") is not None else "--"
            line = "%-20s %4d %4.0f %-8s %4s" % (
                _ascii(ap[4] or "(hidden)")[:20], int(ap[1]), ap[2], str(info.get("security", ""))[:8], stations)
            line_y = y + offset * LIST_PITCH
            chosen = self.wifi_scroll + offset == index
            c.text(IN_X + 1, line_y, (">" if chosen else " ") + fit(line, IN_W - CELL_W - 2))
            if chosen:
                c.invert(IN_X, line_y - 1, IN_W, LIST_PITCH)
        counts = {}
        for ap in aps:
            band = frequency_channel(int(ap[1]))[0]
            counts[band] = counts.get(band, 0) + 1
        bands = "  ".join("%s %d" % (_BANDS[band], count) for band, count in sorted(counts.items()) if band in _BANDS)
        c.text(IN_X + 1, IN_B - CELL_H, fit("%d/%d | %s" % (index + 1, len(aps), bands), IN_W - 2))
        return keys

    def _draw_network(self, c, snap):
        """Everything decoded about the highlighted network, as the terminal's details panel has it."""
        ap = next((ap for ap in snap.aps if (ap[0], ap[1]) == self.wifi_selected), None)
        if ap is None:
            lines = ["That network is no longer listed."]
        else:
            details = snap.wifi_details.get(self.wifi_selected, {})
            caught = [item for item in snap.wifi_handshakes.values() if item.get("bssid") == ap[0]]
            lines = detail_rows(dot11.network_lines(ap, details, list(snap.wifi_clients.values()) if details else (),
                                                    time.time(), caught), 46)
            if not details:
                lines += ["", "No further details were decoded."]
        self._lines_box(c, "NETWORK", lines)
        return ("close", "close", "close")

    # ........................................................... Bluetooth
    @staticmethod
    def _bluetooth_rows(snap) -> list:
        """(identity, device) of the advertisers heard, strongest first."""
        return sorted(snap.devices.items(), key=lambda item: (-item[1].get("rssi", -127.0), item[1].get("addr", "")))

    def _bluetooth_status(self, snap) -> str:
        if not snap.host_bluetooth:
            return "ch %d %s  %d packets" % (snap.ble_channel, "hopping" if snap.ble_hop else "held", snap.ble_packets)
        status = snap.bt_status
        if status.get("error"):
            return "! Bluetooth: " + str(status["error"])
        quiet = bluetooth.quiet_seconds(status)
        if quiet:
            return "quiet for %d s" % quiet
        if status.get("running"):
            return "passive %s scan" % (status.get("scan") or "LE")
        return "starting the scan..."

    def _draw_bluetooth(self, c, snap, now):
        """The advertisers heard: by the card's own controller, or by the C5's packet catcher."""
        rows = self._bluetooth_rows(snap)
        identities = [key for key, _ in rows]
        if self.ble_selected not in identities and self.overlay != "device":
            self.ble_selected = identities[0] if identities else None
        host = snap.host_bluetooth
        self._frame(c, "BLUETOOTH LE", "%d device%s" % (len(rows), "" if len(rows) == 1 else "s"))
        keys = ("details", ("restart" if snap.bt_status.get("error") else "") if host else
                ("hold" if snap.ble_hop else "hop"), "menu")
        if not rows:
            self._message(c, str(snap.bt_status["error"]) if host and snap.bt_status.get("error") else
                          "No advertisers heard yet.")
            return ("", keys[1], "menu")
        y = IN_Y + 1
        c.text(IN_X + 1 + CELL_W, y, "%-19s %4s %4s %s" % ("NAME OR ADDRESS", "dBm" if host else "dBFS", "AGE",
                                                           "ADVERTISES" if host else "PACKETS"))
        y += LIST_PITCH + 1
        visible = (IN_B - LIST_PITCH - y) // LIST_PITCH
        index = identities.index(self.ble_selected) if self.ble_selected in identities else 0
        self.ble_scroll = max(0, min(self.ble_scroll, len(rows) - visible))
        if index < self.ble_scroll:
            self.ble_scroll = index
        if index >= self.ble_scroll + visible:
            self.ble_scroll = index - visible + 1
        wall = time.time()
        for offset, (_, device) in enumerate(rows[self.ble_scroll:self.ble_scroll + visible]):
            advert = device.get("kind") or device.get("vendor") or ""
            if device.get("remote_id"):
                advert = "RID " + remoteid.summary(device["remote_id"])     # a drone that says who it is
            line = "%-19s %4.0f %4s %s" % (
                _ascii(device.get("name") or device.get("addr", "?"))[:19], device.get("rssi", -127.0),
                age_text(wall - device.get("last", wall)), _ascii(advert) if host else "%d" % device.get("count", 0))
            line_y = y + offset * LIST_PITCH
            chosen = self.ble_scroll + offset == index
            c.text(IN_X + 1, line_y, (">" if chosen else " ") + fit(line, IN_W - CELL_W - 2))
            if chosen:
                c.invert(IN_X, line_y - 1, IN_W, LIST_PITCH)
        # What the list is: the longest wording that fits whole beside the position.
        position = "%d/%d | " % (index + 1, len(rows))
        notes = ("advertisers only; private addresses change", "private addresses change", "advertisers only") \
            if host else ("channel %d, %d MHz" % (snap.ble_channel, BLE_ADV.get(snap.ble_channel, 0)),)
        note = next((note for note in notes if text_width(position + note) <= IN_W - 2), "")
        c.text(IN_X + 1, IN_B - CELL_H, fit(position + note, IN_W - 2))
        return keys

    def _draw_device(self, c, snap):
        device = snap.devices.get(self.ble_selected)
        if device is None:
            lines = ["That device is no longer listed."]
        elif snap.host_bluetooth:
            lines = detail_rows(bluetooth.detail_lines(device, time.time()), 46)
        else:
            wall = time.time()
            rows = [("Address", "%s  %s" % (device.get("addr", "?"), "random" if device.get("random") else "public")),
                    ("Name", device.get("name") or "(none advertised)"),
                    ("Level", "%.1f dBFS, last %.0f s ago" % (device.get("rssi", 0.0),
                                                             max(0.0, wall - device.get("last", wall)))),
                    ("Packets", "%d, %d with a good checksum" % (device.get("count", 0), device.get("crc_ok", 0)))]
            if device.get("type"):
                rows.append(("PDU", "%s on channel %s" % (device["type"], device.get("chan", "?"))))
            if device.get("vendor"):
                rows.append(("Vendor", device["vendor"]))
            lines = detail_rows(rows, 46)
        self._lines_box(c, "BLUETOOTH DEVICE", lines)
        return ("close", "close", "close")

    # ............................................................ overlays
    def _box(self, c, x, y, w, h, title):
        c.shade(x + 4, y + 4, w, h)
        c.fill(x, y, w, h, BLACK)
        c.frame(x, y, w, h)
        c.text_centre(x, w, y - 2, " %s " % title, WHITE, BLACK)

    def _draw_menu(self, c, snap):
        items = self.menu_items(snap)
        self.menu = min(self.menu, len(items) - 1)
        visible = MENU_VISIBLE
        if self.menu < self.menu_scroll:
            self.menu_scroll = self.menu
        if self.menu >= self.menu_scroll + visible:
            self.menu_scroll = self.menu - visible + 1
        self.menu_scroll = max(0, min(self.menu_scroll, max(0, len(items) - visible)))
        w, h = 34 * CELL_W + 12, min(visible, len(items)) * LIST_PITCH + 12
        x, y = (WIDTH - w) // 2, MENU_Y
        self._box(c, x, y, w, h, "MENU %d/%d" % (self.menu + 1, len(items)))
        for offset, (label, _, active) in enumerate(items[self.menu_scroll:self.menu_scroll + visible]):
            chosen = self.menu_scroll + offset == self.menu
            line_y = y + 6 + offset * LIST_PITCH
            c.text(x + 6, line_y, "%s%s %s" % (">" if chosen else " ", "*" if active else " ", fit(label, w - 30)))
            if chosen:
                c.invert(x + 4, line_y, w - 8, CELL_H)

    def _lines_box(self, c, title, lines):
        rows = LINES_PER_PAGE - 1
        self.overlay_scroll = max(0, min(self.overlay_scroll, max(0, len(lines) - rows)))
        w, h = 46 * CELL_W + 12, _page_height(rows)
        x, y = (WIDTH - w) // 2, MENU_Y
        more = " %d-%d/%d" % (self.overlay_scroll + 1, min(len(lines), self.overlay_scroll + rows), len(lines)) \
            if len(lines) > rows else ""
        self._box(c, x, y, w, h, title + more)
        for offset, line in enumerate(lines[self.overlay_scroll:self.overlay_scroll + rows]):
            c.text(x + 6, y + 6 + offset * CELL_H, fit(_ascii(line), w - 12))

    def _draw_detail(self, c, snap):
        rows = self.aircraft_rows(snap)
        row = next((row for row in rows if str(row.get("hex", "")) == self.selected), None)
        lines = aircraft_view.detail_lines(row, 46)
        self._lines_box(c, "AIRCRAFT", lines)
        return ("close", "close", "close")

    def _draw_info(self, c, snap):
        """The mark, what runs at both ends of the link, and how the link is doing.

        One page of ten lines. The first five stand beside the mark and are
        the short ones; the others have the box's whole width.
        """
        link = self.link
        badge, host = self._supplies()
        batteries = []
        if badge is not None:
            level, volts, low = badge
            batteries.append("badge on USB" if volts is None else
                             "badge %s" % level if level.endswith("V") else "badge %s %.2f V" % (level, volts))
        if host is not None:
            level, state, low = host
            batteries.append(("hog %s %s" % (level.rstrip("+"), state)).rstrip())
        lines = [
            "SPECTRUMHOG %s on %s" % (VERSION, socket.gethostname()),
            "Receiver: %s" % (snap.device or snap.profile.key),
            "Badge app %s, firmware %s" % (link.get("app", "?"), link.get("fw", "?")),
            # Which network carries the link: hog's own, or an access point both are on.
            {"own": "Badge %s, hog's own network", "shared": "Badge %s, a shared network"}.get(
                link.get("net"), "Badge address %s") % link.get("peer", "?"),
            "Wi-Fi signal %s" % ("%d dBm" % link["rssi"] if link.get("rssi") else "not reported"),
            "Battery: %s" % (", ".join(batteries) or "not reported"),
            "Pictures shown %d, last in %s" % (link.get("shown", 0),
                                               "%.1f s" % (link["shown_ms"] / 1000) if link.get("shown_ms") else "--"),
            "A picture every %s; sleep %s" % (self.interval_text(), self.sleep_text()),
            "UP/DOWN change what A selects. B acts.",
            "C: menu; held: clean redraw. A and C: leave.",
        ]
        rows = LINES_PER_PAGE - 1
        w, h = 46 * CELL_W + 12, _page_height(rows)
        x, y = (WIDTH - w) // 2, MENU_Y
        self._box(c, x, y, w, h, "ABOUT")
        mark = logo.bitmap(MARK_HEIGHT)
        c.stamp(x + 6, y + 6, mark)
        beside = len(mark) // CELL_H                            # the lines the mark is high
        indent = (-(-mark.shape[1] // CELL_W) + 1) * CELL_W     # the mark in whole cells, and one more for a gap
        for row, line in enumerate(lines[:rows]):
            left = x + 6 + (indent if row < beside else 0)
            c.text(left, y + 6 + row * CELL_H, fit(_ascii(line), x + w - 6 - left))


def _page_height(rows: int) -> int:
    """A page of `rows`, tall enough that the list's own last line does not show under it."""
    return max(rows * CELL_H + 12, KEYS_Y - MENU_Y - 4)


def _ascii(text) -> str:
    """Text the badge font can draw: unknown characters become a question mark there."""
    return str(text).replace("–", "-").replace("—", "-").replace("‘", "'").replace("’", "'")
