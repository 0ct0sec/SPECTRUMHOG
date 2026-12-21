#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Draw every view and panel from fixtures and report what the frames lose.

Each receiver profile (C5, AIO v2, AC1200 in scan and monitor mode, MediaTek)
is drawn offline at several terminal sizes from state that is awkward on
purpose: long names, large counts, more rows than fit. Every Screen.put is
watched while a frame is drawn, and the report lists, per call site,

    clip   text that lost characters to a width limit or the screen edge
    over   text drawn on top of different text in the same frame
    crash  a scenario that raised, or a frame of the wrong size

Each frame is also saved as plain text so a finding can be read in place.

    tools/ui_audit.py                                # every scenario, eight sizes
    tools/ui_audit.py --sizes 60x27,124x31 --only 'acm/*'
    tools/ui_audit.py --sweep                        # main views at 160 sizes
    tools/ui_audit.py --contrast                     # also text below 4.5:1
    tools/ui_audit.py --contrast --theme dos-cyan    # the same audit of another colour theme
    tools/ui_audit.py --show acm/WIFI/stations ENTER # one frame, this terminal
    tools/ui_audit.py --show c5/LIVE+vtx --hold 20   # a frame named in a report
    tools/ui_audit.py --list

A scenario is PROFILE/MODE[/VIEW][+TAG]; --list prints them with their steps.
A step is a key name (f, ENTER, PGDN), open:PANEL, say:TEXT or badge:STATE
(a running badge link from a fixture: on, late or none). Use offline to
drop the fixture link while keeping its last trace. The report names a
frame SCENARIO@WIDTHxHEIGHT.

A clip or an overdraw is evidence, not a verdict. A notice is drawn over the
view, and two axis labels share a row on a three-row plot. Fields joined by
" | " are different: they are fitted clause by clause before drawing, so the
summary counts any that were still cut and that count should be zero.
See the repeatable checks in docs/operator-manual.md.

No receiver, worker thread or audio player is started. The run changes into
the output directory first, so nothing can land in the repository's captures.
The exit status is 1 when a scenario crashed.
"""
import argparse
import collections
import fnmatch
import os
import sys
import tempfile
import time
import traceback

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog import screen, tetra, theme  # noqa: E402
from hog.aircraft import Snapshot as AircraftSnapshot  # noqa: E402
from hog.app import App  # noqa: E402
from hog.engine import AUDIO_MODES, SIDEBAND_MODES, VOICE_MODES, LiveFrame, configure_start  # noqa: E402
from hog.measure import SpectrumMeasurement  # noqa: E402
from hog.mediatek import MEDIATEK_PROFILE  # noqa: E402
from hog.power import BatteryStatus  # noqa: E402
from hog.radios import AC1200_MONITOR_PROFILE, AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE  # noqa: E402
from hog.video import VideoSnapshot  # noqa: E402

SIZES = ((40, 12), (48, 14), (60, 18), (64, 20), (80, 24), (100, 30), (128, 32), (160, 45))
SWEEP_SIZES = tuple((w, h) for w in range(40, 136, 3) for h in (12, 15, 19, 24, 31))
CONTRAST_FLOOR = 4.5     # WCAG AA for body text
SAMPLES = 14             # distinct samples kept per call site in the report

# "c5w" and "aiow" are the C5 and AIO v2 with the AC1200 attached as the
# second, Wi-Fi radio; "ac" is the AC1200 scanning, "acm" in monitor mode.
PROFILES = {"c5": C5_PROFILE, "c5w": C5_PROFILE, "aio": AIOV2_PROFILE, "aiow": AIOV2_PROFILE,
            "ac": AC1200_PROFILE, "acm": AC1200_MONITOR_PROFILE, "mt": MEDIATEK_PROFILE}
MAIN = ("c5/PANO", "c5/LIVE", "c5/BLE", "c5/WIFI", "c5w/LIVE",
        "aio/PANO", "aio/LIVE", *("aio/" + mode for mode in AUDIO_MODES),
        "aio/TETRA", "aio/DATA", "aio/ADSB", "aio/ADSB/rx", "aiow/LIVE", "aiow/ADSB",
        "ac/WIFI", "ac/BLE", "acm/WIFI", "acm/WIFI/stations", "acm/WIFI/handshakes", "acm/BLE",
        "mt/PANO", "mt/LIVE", "mt/WIFI", "mt/BLE")
PANELS = {
    "c5": ("features", "help", "log", "radio", "survey", "capture", "aps", "signals", "channels", "vtx", "elrs", "about",
           "badge"),
    "c5w": ("features", "help", "radio", "survey", "aps"),
    "aio": ("features", "help", "log", "radio", "capture", "signals", "elrs", "about", "badge"),
    "aiow": ("features", "help", "radio", "survey", "aps"),
    "ac": ("features", "help", "log", "radio", "survey", "elrs", "about", "badge"),
    "acm": ("features", "help", "log", "radio", "survey"),
    "mt": ("features", "help", "log", "radio", "survey", "capture", "aps", "signals", "vtx"),
}
PANEL_MODE = {"c5": "LIVE", "c5w": "LIVE", "aio": "LIVE", "aiow": "LIVE", "ac": "WIFI", "acm": "WIFI", "mt": "LIVE"}
SWEEP_PANELS = (("aiow", "aps"), ("acm", "radio"), ("mt", "radio"), ("c5", "features"), ("aio", "help"),
                ("c5", "vtx"), ("aio", "radio"), ("ac", "survey"))
SPECTRUM_MODES = ("PANO", "LIVE", *AUDIO_MODES)
WORKSPACES = ("acm/WIFI", "acm/WIFI/stations", "acm/WIFI/handshakes", "acm/BLE", "ac/WIFI", "ac/BLE", "mt/WIFI")
NOTICE = "A fairly long notice that explains what just happened and why it matters to the operator right now"
ALERT = "EMERGENCY ABC103: squawk 7700 (emergency)"

# The badge link as the badge panel, the header and About show it.
_BADGE = {"interval": "2 s", "sleep": "5 min", "white": False, "for_s": 725.0, "wake_in": None, "late": False,
          "app": "1.5.1", "fw": "1.23.0", "peer": "10.72.79.2", "net": "own", "rssi": -52, "supply": 197,
          "shown": 412, "shown_ms": 1098, "keys": 37,
          "network": {"state": "up", "ssid": "hog-1a2b", "interface": "wlan0", "channel": 6}}
BADGE_LINKS = {
    "on": dict(_BADGE, state="connected"),
    "late": dict(_BADGE, state="asleep", for_s=1500.0, wake_in=-900.0, late=True, supply=160, rssi=-91, net="shared",
                 network={"state": "waiting", "ssid": "hog-1a2b",
                          "reason": 'wlan0 is on "Extremely Long Guest Network Name 5G!" '
                                    "(--badge-ap wlan0 takes it)"}),
    "none": {"state": "waiting", "for_s": 12.0, "wake_in": None, "late": False, "interval": "1 min",
             "sleep": "off", "white": True,
             "network": {"state": "none", "reason": "no badge is paired (tools/badger_install.py)"}},
}

Scenario = collections.namedtuple("Scenario", "kind tag steps")


def scenario_name(scenario):
    return scenario.kind + ("+" + scenario.tag if scenario.tag else "")


# ---------------------------------------------------------------- recorder
def _site():
    """The nearest caller outside Screen and this tool, as "file:line function"."""
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_globals.get("__name__") not in (__name__, screen.__name__):
            code = frame.f_code
            return "%s:%d %s" % (os.path.basename(code.co_filename), frame.f_lineno, code.co_name)
        frame = frame.f_back
    return "?"


class Recorder:
    """Watches Screen drawing while installed and collects events per frame.

    `events` maps a frame name to (kind, site, detail) tuples. Only draws
    inside `frame(name)` are recorded, so setup draws stay out of the report.
    """

    WATCHED = ("put", "fill", "clear", "cell")

    def __init__(self):
        self.events = collections.defaultdict(list)
        self.frames = 0
        self._name = None
        self._owner = None       # per cell: (site, text) of the put that drew it, or None
        self._saved = None

    def __enter__(self):
        cls, rec = screen.Screen, self
        self._saved = {name: getattr(cls, name) for name in self.WATCHED}
        put, fill, clear, cell = (self._saved[name] for name in self.WATCHED)

        def watched_put(scr, x, y, text, fg=None, bg=None, bold=False, maxw=None):
            if rec._name is not None:
                rec._note_put(scr, x, y, text, maxw)
            return put(scr, x, y, text, fg, bg, bold, maxw)

        def watched_fill(scr, x, y, w, h, ch=" ", fg=None, bg=None, bold=False):
            own = rec._grid(scr)
            if own is not None:
                for yy in range(max(0, y), min(scr.h, y + h)):
                    own[yy][max(0, x):min(scr.w, x + w)] = [None] * max(0, min(scr.w, x + w) - max(0, x))
            return fill(scr, x, y, w, h, ch, fg, bg, bold)

        def watched_clear(scr, bg=None):
            rec._owner = [[None] * scr.w for _ in range(scr.h)]
            return clear(scr, bg)

        def watched_cell(scr, x, y, ch, fg=None, bg=None, bold=None):
            own = rec._grid(scr)
            if own is not None and 0 <= x < scr.w and 0 <= y < scr.h:
                own[y][x] = None
            return cell(scr, x, y, ch, fg, bg, bold)

        cls.put, cls.fill, cls.clear, cls.cell = watched_put, watched_fill, watched_clear, watched_cell
        return self

    def __exit__(self, *exc):
        for name, original in self._saved.items():
            setattr(screen.Screen, name, original)
        self._saved = self._owner = None
        return False

    def frame(self, name):
        return _Frame(self, name)

    def crash(self, name, text):
        self.events[name].append(("crash", "", text))

    def _grid(self, scr):
        own = self._owner
        return own if own is not None and len(own) == scr.h and len(own[0]) == scr.w else None

    def _note_put(self, scr, x, y, text, maxw):
        if not 0 <= y < scr.h or x >= scr.w:
            return
        limited = text if maxw is None else text[:max(0, maxw)]
        shown = limited[max(0, -x):max(0, scr.w - x)]
        start = max(0, x)
        site = _site()
        if len(shown) < len(text.rstrip()):
            self.events[self._name].append(("clip", site, (text, shown)))
        own = self._grid(scr)
        if own is None:
            return
        row, cells = own[y], scr.cells[y]
        for i, ch in enumerate(shown):
            before = row[start + i]
            # Redrawing the same glyph restyles it (a highlighted key); it hides nothing.
            if ch != " " and before is not None and cells[start + i][0] not in (" ", screen.cell_glyph(ch)):
                self.events[self._name].append(("over", site, (before[0], before[1], shown, start + i, y)))
                break
        for i, ch in enumerate(shown):
            row[start + i] = None if ch == " " else (site, shown)


class _Frame:
    def __init__(self, recorder, name):
        self.recorder, self.name = recorder, name

    def __enter__(self):
        self.recorder._name = self.name
        self.recorder.frames += 1

    def __exit__(self, *exc):
        self.recorder._name = None
        return False


# ---------------------------------------------------------------- fixtures
LONG_SSID = "Extremely Long Guest Network Name 5G!"
APS = [
    ("02:aa:bb:cc:00:01", 5500, -52.0, 80, "hangar"),
    ("02:aa:bb:cc:00:02", 2437, -80.0, 20, "cafe"),
    ("02:aa:bb:cc:00:03", 2412, -44.0, 40, LONG_SSID),
    ("02:aa:bb:cc:00:04", 5180, -61.0, 160, "campus-eduroam"),
    ("02:aa:bb:cc:00:05", 5955, -70.0, 0, ""),
    ("02:aa:bb:cc:00:06", 2462, -88.0, 20, "printer_direct_HP_LaserJet"),
] + [("02:aa:bb:cc:01:%02x" % i, (2412, 2437, 2462, 5180, 5260, 5745, 5805, 6135)[i % 8], -50.0 - i * 1.5,
      (20, 40, 80, 160)[i % 4], "net-%02d" % i) for i in range(30)]


def ap_details(monitor):
    out = {}
    for i, ap in enumerate(APS):
        out[(ap[0], ap[1])] = {
            "security": ("WPA2/3", "Open", "WPA2", "WPA2-EAP", "OWE", "WEP")[i % 6],
            "standards": (["n", "ac", "ax"], ["b"], ["n"], ["n", "ac"], ["ax", "be"], ["g"])[i % 6],
            "streams": 1 + i % 4, "stations": i % 7 if i % 3 else None, "utilisation": (i * 13) % 100,
            "country": "PL", "vendor": ("Ubiquiti Networks Inc.", "TP-Link", "", "Cisco Systems")[i % 4],
            "source": "monitor" if monitor else "scan", "clients": i % 5, "last": time.time() - i,
            "uptime_s": 86400.0 * (i + 1) + 7200, "mfp": "capable" if i % 2 else "", "wps": i % 4 == 0,
            "antennas": (-50.0 - i, -55.0 - i), "bss_color": i % 60, "features": ["roaming k/v", "TWT", "MU-MIMO"],
            "beacons": 40, "frames": 55}
        if monitor and i % 3 == 0:
            # What the audit of 2026-11-17 added: neighbours a beacon names,
            # networks it carries, and a network carried by another.
            out[(ap[0], ap[1])]["neighbors"] = [
                {"mhz": 6135 + 80 * (i % 4), "channel": 37 + 16 * (i % 4), "bssid": "02:aa:bb:cc:%02x:16" % i,
                 "short_ssid": 0x1A2B3C4D, "same_ssid": i % 2 == 0, "colocated": True, "psd": 5.0},
                {"mhz": 5180, "channel": 36, "bssid": "", "short_ssid": None, "same_ssid": False,
                 "colocated": False, "psd": None}]
            out[(ap[0], ap[1])]["rnr"] = True
        if monitor and i % 4 == 0:       # the first row, which the details scenarios open, has both
            out[(ap[0], ap[1])]["multi_bssid"] = True
            out[(ap[0], ap[1])]["mbssid"] = [
                {"index": 1 + n, "indicator": 4, "ssid": (LONG_SSID, "", "guests")[n], "hidden": n == 1,
                 "privacy": n != 2, "own_security": n == 0, "security": "WPA3", "akm": ["SAE"],
                 "ciphers": ["CCMP"], "mfp": "required"} for n in range(3)]
        if monitor and i % 5 == 4:
            out[(ap[0], ap[1])]["carried_by"] = "02:aa:bb:cc:%02x:10" % i
    return out


def busy_table():
    """The chip's busy share for every tuning that holds a fixture network, from idle to saturated."""
    from hog.ac1200 import credit_busy, monitor_hop_plan
    table, now = {}, time.time()
    for index, (_control, centre, width, _primary) in enumerate(monitor_hop_plan()):
        table = credit_busy(table, centre, width, 400, (0, 3, 28, 231, 400)[index % 5], now)
    return table


def fill_activity(app, seconds=40):
    """Frames and listening time as a hop would have counted them, a row a second.

    Every tuning is visited once in each second. A channel's rate is ten
    beacons a second for each fixture network on it, a steady load on some
    channels, and a burst that moves across the band so the rows differ.
    """
    from hog.ac1200 import covered_channels, monitor_hop_plan
    networks = collections.Counter(ap[1] for ap in APS)
    plan = monitor_hop_plan()
    heard, listen = {}, {}
    end = time.monotonic()
    for step in range(seconds + 1):
        for _control, centre, width, _primary in plan:
            for position, mhz in enumerate(covered_channels(centre, width)):
                rate = 10.0 * networks.get(mhz, 0) + (0, 0, 4, 60, 900)[(mhz // 20) % 5]
                if (mhz // 20 + step // 4) % 9 == 0:
                    rate += 250.0
                listen[mhz] = listen.get(mhz, 0.0) + 0.12
                heard[mhz] = heard.get(mhz, 0) + int(rate * 0.12 + 0.5)
        app._activity.update(heard, listen, end - seconds + step)
    return heard, listen


def stations():
    out, now = {}, time.time()
    for i in range(24):
        mac = "0c:11:22:33:44:%02x" % i
        heard = i % 6 != 5
        out[mac] = {
            "mac": mac, "bssid": APS[i % 6][0] if i % 5 else "", "signal": -48.0 - 2 * i if heard else None,
            "first": now - 30, "last": now - 2, "frames": 10 ** (i % 6), "sent": 7 if heard else 0,
            "probes": ("home-net", "Free Airport WiFi", "eduroam")[:i % 4], "mhz": APS[i % 6][1], "heard": heard,
            "local": i % 4 == 2, "vendor": ("Apple, Inc.", "Samsung Electronics Co.,Ltd", "", "Espressif Inc.")[i % 4],
            "retries": i, "pm": bool(i % 2)}
    # A drone that sends its Remote ID in NAN frames belongs to no network.
    out["0c:11:22:33:44:03"].update(bssid="", remote_id={
        "id": "1596F1234567890ABCDE", "id_type": "serial number", "ua_type": "multirotor", "status": "airborne",
        "height_m": 42.0, "position": (50.0614, 19.9366), "operator_id": "POL-OP-1234567890"})
    return out


def handshakes():
    out, now = {}, time.time()
    states = ("4-way", "M1-M3", "mixed", "group", "partial", "EAP", "seen")
    for i in range(14):
        key = (APS[i % 6][0], "0c:11:22:33:44:%02x" % i)
        out[key] = {
            "bssid": key[0], "station": key[1], "state": states[i % len(states)], "last": now - 3 * i,
            "messages": ("M1", "M2", "M3", "M4")[:1 + i % 4], "replay": i, "signal": -50.0 - i,
            "mhz": APS[i % 6][1], "count": 4 + i, "first": now - 60 - i, "descriptor": "RSN v2 HMAC-SHA1 AES",
            "flags": ("pairwise", "ack", "mic", "secure"), "anonce": bytes.fromhex("ab" * 32),
            "snonce": bytes.fromhex("cd" * 32), "pmkids": [bytes.fromhex("ef" * 16)], "heard_station": bool(i % 2),
            "summary": "complete exchange heard", "eap": ("EAP Identity", "EAP-TLS") if i % 3 == 0 else (), "log": []}
    return out


def bluetooth_devices():
    out, now = {}, time.time()
    for i in range(26):
        addr = "c0:ff:ee:00:00:%02x" % i
        out[(addr, bool(i % 2))] = {
            "addr": addr, "random": bool(i % 2), "rssi": -40.0 - 2.5 * i, "last": now - i * 2, "count": 10 ** (i % 7),
            "name": ("", "Galaxy Buds2 Pro (Left Earbud)", "Polar H10 A1B2C3D4", "LE-Bose QuietComfort Ultra")[i % 4],
            "vendor": ("Apple, Inc.", "Samsung Electronics", "", "Garmin International")[i % 4],
            "kind": ("Apple Nearby", "Fast Pair", "iBeacon", "Heart Rate service", "")[i % 5],
            "address_kind": ("public", "static", "resolvable", "non-resolvable")[i % 4]}
        if i % 4 == 0:      # an extended advertisement that announces an LE Audio broadcast
            out[(addr, bool(i % 2))].update(
                type="ADV_EXT", primary_phy="Coded" if i % 8 == 0 else "1M", secondary_phy="2M", sid=i % 16,
                periodic_ms=1250.0, periodic_sid=i % 16, directed_to="aa:bb:cc:dd:ee:%02x" % i if i % 8 == 0 else "",
                broadcast={"id": 0x123456 + i, "public": True, "encrypted": bool(i % 8 == 0),
                           "quality": "standard/high", "name": "Departures Gate B12 English"})
    return out


def aircraft_rows(count=30):
    return [{"hex": "%06X" % (0xABC100 + i), "flight": ("SAMPLE%d" % i)[:8], "seen": 0.5 + i,
             "alt_baro": 1000 + 1500 * i, "alt_geom": 1200 + 1500 * i, "gs": 180.0 + 9 * i,
             "track": (i * 37) % 360, "baro_rate": (-1 if i % 2 else 1) * 64 * i,
             "squawk": "7700" if i == 3 else "1200", "lat": 50.0 + 0.05 * i, "lon": 20.0 + 0.07 * i,
             "seen_pos": 1 + i * 0.2, "messages": 100 + i, "rssi": -20.0 - i, "type": "adsb_icao",
             "category": "A3", "emergency": "general" if i == 3 else "none"} for i in range(count)]


def _guide_aircraft_rows():
    """Space the six captions around the Kraków receiver for the 100×27 map."""
    positions = ((50.25, 19.35), (50.62, 20.60), (49.67, 18.80),
                 (49.95, 21.12), (49.50, 20.12), (50.50, 18.30))
    rows = aircraft_rows(len(positions))
    for row, (lat, lon) in zip(rows, positions):
        row.update(lat=lat, lon=lon)
    return rows


def _spectrum(state, with_aps):
    s, now = state, time.monotonic()
    if s.mode in ("PANO", "WIFI"):
        plan = s.profile.bands[s.band]
        bins = np.arange(1536)
        data = (-78 + 6 * np.sin(bins / 17.0) + 45 * np.exp(-((bins - 461) / 30) ** 2)
                + 38 * np.exp(-((bins - 1106) / 60) ** 2))
        s.pano, s.pano_peak, s.pano_rows = data, data + 4, 1
        s.pano_f0, s.pano_f1 = float(plan["f0"]), float(plan["f1"])
        s.pano_measurement = SpectrumMeasurement((s.pano_f0, s.pano_f1, "pano", s.gain, s.bandwidth), now, -78.0, ())
        s.wf_acc, s.wf_acquired_at = data.copy(), now
    else:
        audio = s.mode in AUDIO_MODES
        span = s.profile.rates[0 if audio else s.rate] / 1e6
        half_bin = span / (2 * s.nfft) if s.profile.fft_bin_centres else 0.0
        centre = round(s.centre_mhz - 0.25, 6) if audio else s.centre_mhz
        s.live_f0, s.live_f1 = centre - span / 2 - half_bin, centre + span / 2 - half_bin
        bins = np.arange(s.nfft)
        s.live = -65 + 4 * np.sin(bins / 9.0) + 42 * np.exp(-((bins - s.nfft * 0.6) / 28) ** 2)
        s.live_peak, s.live_rows = s.live + 3, 1
        s.live_measurement = SpectrumMeasurement(
            (s.live_f0, s.live_f1, s.mode.lower() if audio else "snap", s.gain, s.bandwidth, s.nfft, s.navg),
            now, -65.0, ())
        if s.mode == "LIVE":
            s.live_history.append(LiveFrame(s.live, s.live_measurement))
        s.wf_acc, s.wf_acquired_at = s.live.copy(), now
    if with_aps:
        s.aps, s.survey_time = list(APS), time.time() - 12


def make(kind, size):
    """A headless App holding the fixture state for "profile/MODE[/view]"."""
    prof, mode, *views = kind.split("/")
    if prof not in PROFILES:
        raise ValueError("unknown profile %r; one of %s" % (prof, ", ".join(PROFILES)))
    profile = PROFILES[prof]
    app = App(lambda: None, headless=True, size=size)
    s = app.state
    s.profile = profile
    configure_start(s, profile.default_band, mode)
    if mode in SIDEBAND_MODES:
        s.centre_mhz = 7.1
    s.connected, s.device, s.fw = True, "Fixture receiver on /dev/ttyACM0", "fixture-firmware-v1.2.3"
    s.frames_per_s, s.bytes_per_s, s.temperature, s.sweeps_per_s = 25, 123456, 41.5, 3.2
    app._battery.snapshot = lambda: BatteryStatus(73, 4.2, "Discharging", True)
    if prof in ("aiow", "c5w"):
        s.wifi_connected = s.wifi_enabled = True
        s.wifi_device = "AC1200 on wlan1"
        s.wifi_caps = frozenset({"SURVEYCHAN"})
        s.wifi_status = {"interface": "wlan1", "driver": "mt7921u", "usb_id": "0e8d:7961",
                         "bands": "2.4/5/6 GHz", "channels": 64, "temperature_c": 58.0}
        s.aps, s.survey_time, s.wifi_details = list(APS), time.time() - 15, ap_details(False)
    if prof in ("aio", "aiow"):
        s.gain_values = tuple(range(0, 500, 17))
        s.rf_gain_index, s.rf_level_dbfs, s.freq_correction_ppm = 12, -14.2, 0
    if prof == "mt":
        s.radio_caps = frozenset({"SNAPSHOT_ABI2"})
    if prof in ("ac", "acm") or (prof == "mt" and mode in ("WIFI", "BLE")):
        monitor = prof != "ac"
        s.device = "AC1200 on wlan1 (mt7921u)"
        s.aps, s.survey_time, s.wifi_details = list(APS), time.time() - 9, ap_details(monitor)
        s.radio_status = {"interface": "wlan1", "phy": "phy1", "driver": "mt7921u", "usb_id": "0e8d:7961",
                          "bands": "2.4/5/6 GHz", "channels": "64 of 97", "antennas": 2}
        if monitor:
            s.wifi_clients, s.wifi_handshakes = stations(), handshakes()
            s.wifi_monitor = {"running": True, "source": "dumpcap", "frames": 90000, "rate": 142.0, "error": "",
                              "bad_fcs": 41234}
            s.wifi_channel_mhz, s.survey_running = 5500, True
            s.wifi_tuned = (5530, 80)
            s.wifi_heard, s.wifi_listen = fill_activity(app)
            s.survey_scope = "2.4, 5 and 6 GHz, hopping 97 channels; 120 ms per channel"
            if prof == "acm":           # the stock monitor reads the chip's counter and sensor
                s.wifi_busy, s.temperature = busy_table(), 61.0
        else:
            s.survey_scope = "all enabled bands, 64 enabled channels; 4.2 s, driver-timed dwell"
            s.temperature = 58.0
        s.bt_devices, s.bt_packets = bluetooth_devices(), 123456
        s.bt_status = {"running": True, "scan": "LE", "controller": "hci1", "reports": 123456,
                       "description": "MediaTek MT7921 Bluetooth", "phys": "1M+Coded"}
    if mode in SPECTRUM_MODES or (mode == "WIFI" and prof in ("c5", "c5w")):
        _spectrum(s, with_aps=prof in ("c5", "mt") and mode in ("PANO", "WIFI", "LIVE"))
    if mode == "FM":
        s.fm_status, s.fm_snr_db = "Playing 48 kHz mono", 31.2
    if mode in VOICE_MODES:
        s.fm_status, s.fm_snr_db, s.voice_squelch_open = "Squelch open - playing", 18.4, True
        s.rf_afc_hz = -420.0
    if mode == "NFM":
        s.voice_tone_hz = 88.5
    if mode == "DATA":
        s.data_running = True
        if "ais" in views:
            s.centre_mhz, s.paused, s.data_running = 162, True, False
            aid = "AIS A  123456789  type 21  navigation aid  TEST HARBOUR CHANNEL EAST  -1.00000,2.00000"
            s.data_reports = (("12:34:56", aid),) + tuple(
                ("12:34:%02d" % (56 - i // 2),
                 "AIS %s  123456789  type 1  48.00000,-3.00000  12.3 kn  COG 45.6 deg" % "AB"[i % 2])
                for i in range(1, 32))
        elif "sensors" in views:
            s.centre_mhz, s.data_running = 433.919654, False
            s.error = s.data_error = "Missing rtl_433. Install rtl-433 for weather sensors"
        else:
            s.data_reports = (("12:34:56", "AX.25  N0CALL-1>T4SQPP-2,WIDE1-1  Mic-E 44.51667N 112.12900W "
                                           "20 kn course 251 deg In Service"),
                              ("12:34:52", "AX.25  N0CALL-1>APRS,WIDE1-1  49.05833N 72.02917W Test station"),
                              ("12:34:49", "AX.25  N0CALL-2>APRS  >Weather station online"))
        s.data_count = len(s.data_reports)
    if mode == "TETRA":
        s.centre_mhz = 420.0625
        s.tetra_snapshot = tetra.Snapshot(sync=True, mcc=1, mnc=1, colour_code=7, frames=42,
                                          frequency_error_hz=-320, input_clipped_percent=0.1,
                                          sync_bursts=100, sysinfo_pdus=12, allocation_pdus=2,
                                          sysinfo_downlink_hz=420062500, received_at=time.monotonic())
    if mode == "BLE" and prof in ("c5", "c5w"):
        now = time.time()
        s.ble_devices = {i: {"addr": "c0:ff:ee:00:00:%02x" % i, "type": "ADV_NONCONN_IND", "rssi": -30.0 - 2 * i,
                             "chan": 37 + i % 3, "count": 10 ** (i % 8), "crc_ok": 10 ** (i % 6), "vendor": "Samsung Electronics",
                             "name": "Galaxy Buds2 Pro (Left Earbud)" if i % 2 else "", "last": now - i}
                         for i in range(25)}
        s.ble_packets = 1234567
    if mode == "ADSB":
        mono = time.monotonic()
        s.aircraft_status = "Receiving 1090 MHz - readsb"
        rows = _guide_aircraft_rows() if "spaced" in views else aircraft_rows()
        s.aircraft_snapshot = AircraftSnapshot(tuple(rows), 12345, mono, mono, time.time(), mono - 60)
        if "dwell" in views:
            s.aircraft_source, s.centre_mhz = "vdl2", 136.8
            s.aircraft_dwell_s, s.aircraft_dwell_until = 30, mono + 17
            s.aircraft_preferred = ("1090", "vdl2", "uat")
            if "subset" in views:
                s.aircraft_scan_sources = ("1090", "vdl2", "acars-low")
                s.aircraft_preferred = ("1090",)
                s.aircraft_failed_sources = ("acars-low",)
            s.aircraft_status = "Receiving 136.8 MHz - dumpvdl2"
            row = dict(hex="ABC100", type="vdl2", seen=1, flight="SAMPLE1", channel=136.975,
                       voice_channel=127.835, seen_voice=2, messages=4)
            s.aircraft_snapshot = AircraftSnapshot((row,), 4, mono, mono, time.time(), mono - 13, "vdl2")
        if "flags" in views:
            for row, flags in zip(s.aircraft_snapshot.aircraft, (1, 2, 0, 3)):
                row["dbFlags"] = flags
        if "rx" in views:
            s.aircraft_receiver = (50.06, 19.94)
        if "history" in views:
            for seconds, source, row in (
                    (125, "vdl2", dict(hex="ABC100", type="vdl2", flight="EARLY1", seen=2)),
                    (75, "acars-low", dict(hex="@SP-XYZA", type="acars", r="SP-XYZA",
                                           flight="EARLY2", channel=130.025, seen=1))):
                at = mono - seconds
                app._aircraft_history.observe(
                    AircraftSnapshot((row,), 1, at, at, time.time() - seconds, at, source),
                    now=at, receiver=s.aircraft_receiver)
        app.gps_endpoint = None
    if mode == "VTX":
        now = time.monotonic()
        s.vtx_frequency, s.vtx_lo_mhz, s.vtx_gain = 5880, 5878, 60
        s.vtx_level_db, s.vtx_snr_db, s.vtx_measured_at = -30, 20, now - 1
        s.vtx_snapshot = VideoSnapshot(
            image=np.tile(np.arange(96, dtype=np.uint8), (288, 1)), locked=True, standard="PAL", sync_rows=216,
            coverage=0.75, lines_per_s=7200, frames_per_s=25, seq_drops=3, input_gaps=15, tip_khz=-900,
            blank_khz=200, updated_at=now, last_sync_at=now)
    s.log.extend("12:34:%02d event number %d with a moderately long description of what happened" % (i % 60, i)
                 for i in range(80))
    for view in views:
        if view in ("stations", "handshakes"):
            app._wifi_view = view
    return app


# --------------------------------------------------------------- scenarios
def scenarios():
    """Every main view and panel, with the states that change their layout."""
    out = []

    def add(kind, tag="", *steps):
        out.append(Scenario(kind, tag, steps))

    for kind in MAIN:
        add(kind)
        add(kind, "toast", "say:" + NOTICE)
        add(kind, "offline", "offline")
        if kind.endswith("/LIVE"):
            add(kind, "trigger", "!")
            add(kind, "armed", "trigger:armed")
            add(kind, "triggered", "trigger:hit")
            add(kind, "review", "trigger:hit", "UP")
            add(kind, "review-iso", "trigger:hit", "UP", "V")
        if kind == "aio/TETRA":
            add(kind, "find", "F7", "f")
            add(kind, "entry", "F7", "f", "ENTER", *"420.0")
        if kind.count("/") == 1 and kind.split("/")[1] in SPECTRUM_MODES:
            add(kind, "entry", "f", "1", "2", "3", ".", "4")
            add(kind, "entryerr", "f", "9", "9", "9", "9", "9", "ENTER")
            add(kind, "iso", "V")
    add("aio/LIVE", "iso-burst", "history:burst", "V")
    add("c5/LIVE", "sarge-arrival", "sarge:arrival")
    add("c5/LIVE", "sarge-visit", "sarge:visit")
    add("c5/LIVE", "sarge", "sarge:care")
    add("c5/LIVE", "sarge-help", "sarge:care", "?", "SHIFT-TAB")
    add("c5/LIVE", "sarge-name", "sarge:name")
    add("c5/LIVE", "sarge-intro", "sarge:intro")
    add("c5/LIVE", "sarge-joke", "sarge:joke")
    add("c5/LIVE", "sarge-breath", "sarge:breath")
    add("c5/LIVE", "sarge-punchline", "sarge:punchline")
    add("c5/LIVE", "sarge-ear", "sarge:ear")
    add("c5/LIVE", "sarge-nap", "sarge:nap")
    add("c5/LIVE", "sarge-fedora", "sarge:fedora")
    add("c5/LIVE", "sarge-sniff", "sarge:sniff")
    add("c5/LIVE", "sarge-moonwalk", "sarge:moonwalk")
    add("c5/LIVE", "sarge-close", "sarge:close")
    add("c5/LIVE", "sarge-far", "sarge:far")
    add("c5/LIVE", "sarge-right", "sarge:right")
    add("c5/LIVE", "sarge-left", "sarge:left")
    add("c5/LIVE", "sarge-hunt", "sarge:care", "p")
    add("aio/LIVE", "sarge-latched", "trigger:hit", "sarge:care")
    add("aio/DATA", "sarge", "sarge:care")
    add("aio/DATA/ais", "sarge", "sarge:care")
    add("ac/WIFI", "sarge", "sarge:care")
    add("c5/BLE", "page", "DOWN")
    add("aio/DATA/ais", "paused")
    add("aio/DATA/ais", "scroll", "DOWN", "DOWN")
    add("aio/DATA/sensors", "retry")
    for prof, panels in PANELS.items():
        kind = "%s/%s" % (prof, PANEL_MODE[prof])
        for panel in panels:
            opened = "open:" + panel
            add(kind, panel, opened)
            if panel == "features":
                add(kind, "find", opened, "F7", *"session", "PGDN")
                add(kind, "find-edit", "F7", *"log", "LEFT")
                add(kind, "find-empty", "F7", *"zzzz")
                add(kind, "find-help", "F7", "F1")
                for moves in range(1, 9):
                    add(kind, "features%d" % moves, opened, *["RIGHT"] * moves)
            if panel in ("aps", "signals", "channels", "log", "help"):
                add(kind, panel + "-pg", opened, "PGDN", "PGDN")
                add(kind, panel + "-end", opened, "END")
            if panel == "help":
                add(kind, "help-find", opened, "/", *"receiver", "TAB")
                add(kind, "help-no-match", opened, "/", *"zzz")
            if panel == "log":
                add(kind, "log-find", opened, "/", *"moderately", "SPACE", *"long", "UP")
            if panel == "signals":
                add(kind, "siginfo", opened, "i")
            if panel not in ("help", "vtx"):
                add(kind, panel + "-help", opened, "h")
                add(kind, panel + "-toast", opened, "say:" + NOTICE[:72])
            if panel == "badge":
                # The link running: a badge connected, one that is late from
                # its sleep while hog's network waits for a radio, and none.
                for state in BADGE_LINKS:
                    add(kind, "badge-" + state, "badge:" + state, opened)
    for kind in WORKSPACES:
        add(kind, "details", "ENTER")
        add(kind, "nav", "DOWN", "DOWN", "DOWN", "PGDN")
        add(kind, "end", "END")
    add("aio/FM", "rds", "R")
    add("aio/PANO", "presets", "P")
    add("aio/PANO", "presets-nfm", "P", "RIGHT")
    add("aio/PANO", "presets-am", "P", "LEFT", "END")
    add("aio/ADSB/rx/spaced", "map")
    for kind in ("aio/ADSB", "aio/ADSB/rx"):
        add(kind, "aircraft", "ENTER")
        add(kind, "sources", "u", "DOWN")
        add(kind, "scan-all", "u", "END", "RIGHT")
        add(kind, "scan-pick", "u", "a", "SPACE", "DOWN", "SPACE", "LEFT")
        add(kind, "scan-channels", "u", "DOWN", "DOWN", "i")
        add(kind + "/dwell/subset", "scan-subset")
        add(kind + "/dwell/subset", "scan-review", "u", "i")
        add(kind + "/dwell", "scanning")
        add(kind + "/dwell", "scan-priority", "u")
        add(kind + "/dwell", "assignment", "ENTER")
        add(kind, "find-aircraft", "F", *"sample1", "DOWN")
        add(kind + "/flags", "military", "*", "f", "f", "f", "f", "f")
        add(kind + "/flags", "military-history", "H", *"mil")
        add(kind + "/flags", "military-detail", "ENTER")
        add(kind + "/history", "history-search", "F", *"early", "RIGHT", "HOME")
        add(kind + "/history", "history-watch", "H", *"early2", "*", "TAB")
        add(kind + "/history", "history-jump", "H", *"early2", "ENTER")
        add(kind, "watchlist", "F", "*", "TAB")
        add(kind, "watched", "F", "*", "ESC", "f", "f", "f", "f")
        add(kind, "stats", "S")
        add(kind, "airband", "L")
        add(kind, "airband-saved", "L", "p")
        add(kind, "airband-help", "L", "?")
        add(kind, "airband-entry", "L", "f", "1", "2", "1")
        add(kind, "toggle", "m")
        add(kind, "nav", "DOWN", "DOWN", "PGDN")
    for state in BADGE_LINKS:       # the header's readout beside the battery, and About's line
        add("aio/LIVE", "badgebar-" + state, "badge:" + state)
        add("aio/LIVE", "badgebar-%s-about" % state, "badge:" + state, "open:about")
    add("c5/LIVE", "vtx-key", "6")
    add("mt/LIVE", "vtx-key", "6")
    add("c5/LIVE", "vtx-entry", "6", "f", "5", "8")
    return out


def sweep_scenarios():
    """Main views with and without a notice, and eight panels: cheap enough for 160 sizes."""
    out = []
    for kind in MAIN:
        out += [Scenario(kind, "", ()), Scenario(kind, "alert", ("say:" + ALERT,)), Scenario(kind, "ok", ("say:ok",))]
    for prof, panel in SWEEP_PANELS:
        out.append(Scenario("%s/%s" % (prof, PANEL_MODE[prof]), panel, ("open:" + panel,)))
    return out


class FixtureBadge:
    """A running badge link in one of BADGE_LINKS' states, without a server or a network."""
    running = True
    port = 47873

    def __init__(self, state):
        self._status = dict(BADGE_LINKS[state], running=True, port=self.port)

    def status(self):
        return dict(self._status)

    def readout(self):
        from hog import badge_link
        return badge_link.readout(self._status)

    def notices(self):
        return []

    def close(self):
        pass


def apply_step(app, step):
    if step == "history:burst":
        # A single hot row among drifting carriers, with peak hold off.
        s = app.state
        s.peak_hold, s.live_rows = False, 64
        bins, now = np.arange(s.nfft), time.monotonic()
        centre = s.nfft // 2
        app.wf.clear()
        for age in reversed(range(s.live_rows)):
            row = s.live.copy()
            row += min(1, age / 10) * 32 * np.exp(-((bins - 340 + age * 2) / 18) ** 2)
            row += 24 * np.sin(age / 9) ** 2 * np.exp(-((bins - centre) / 12) ** 2)
            if age == 37:
                row = np.maximum(row, -3 - .16 * (bins - centre) ** 2)
            app.wf.push(row, timestamp=now - age * .2)
    elif step in ("trigger:armed", "trigger:hit"):
        s = app.state
        s.paused = step == "trigger:hit"
        s.trigger_db = -30 if s.paused else -22
        if s.paused:
            from dataclasses import replace
            latest = s.live_history.pop()
            for age in range(31, 0, -1):
                measurement = replace(latest.measurement, acquired_at=latest.measurement.acquired_at - age * .025)
                s.live_history.append(LiveFrame(latest.db - 12 - 5 * np.sin(age), measurement))
            s.live_history.append(latest)
            s.live_rows = len(s.live_history)
    elif step.startswith("sarge:"):
        # Freeze the entrance or a settled visit without sleeping between frames.
        app.toast_until = 0
        app.sarge.rng.seed(31)
        now = time.monotonic()
        if step == "sarge:visit":
            app.sarge.next_visit = now
            app.sarge.idle_since = now - 7
            app.sarge.visit(now, True)
            app.sarge.arrived_at = now - 2.5
            app.sarge.comment(app, now)
            app.sarge.since = now - 1.15  # Land after the jump, before the double sniff.
        else:
            app.handle_key("O")
            app.sarge.arrived_at = None
            if step == "sarge:arrival":
                app.sarge.arrived_at = now - .22
            elif step == "sarge:care":
                app.sarge.arrived_at = now - 2.5
            elif step in ("sarge:name", "sarge:intro"):
                app.sarge.press("N", now - (1 if step == "sarge:name" else 3.8))
            elif step in ("sarge:joke", "sarge:breath", "sarge:punchline"):
                from hog.sarge_dialogue import LINES

                age = {"sarge:joke": 2, "sarge:breath": 3.2, "sarge:punchline": 5}[step]
                app.sarge.decks["joke"] = [LINES["joke"][0]]
                app.sarge.say(now - age, "Content", "Content", "joke", spontaneous=True)
            elif step == "sarge:ear":
                app.sarge.press("e", now - .55)
            elif step == "sarge:nap":
                app.sarge.press("n", now - 1.2)
            elif step == "sarge:fedora":
                app.sarge.care.look = 3
                app.sarge.press("l", now - .55)
            elif step == "sarge:sniff":
                app.sarge.say(now - .35, "Content", "Content", "hungry")
            elif step == "sarge:moonwalk":
                app.sarge.care.bond = 25
                app.sarge.trick = 2
                app.sarge.press("t", now - .85)
            elif step == "sarge:close":
                app.sarge.press("l", now - 1.1)
            elif step in ("sarge:far", "sarge:right", "sarge:left"):
                # The shortest reply used to leave a long diagonal to either edge.
                routine, tick = {"sarge:far": ("Far", 20), "sarge:right": ("Wrap", 21),
                                 "sarge:left": ("Wrap", 42)}[step]
                app.sarge.say(now - tick / 10, routine, "Happy", "poke")
                app.sarge.line = "Honk."
    elif step == "offline":
        app.state.connected, app.state.error = False, "USB disconnected"
    elif step.startswith("open:"):
        app.open_overlay(step[5:])
    elif step.startswith("badge:"):
        app.badge = FixtureBadge(step[6:])
    elif step.startswith("say:"):
        app.say(step[4:], log=False)
    else:
        app.handle_key(step)


def render(scenario, size, recorder, dump_dir=None, contrast=None):
    """Draw one scenario; a failure becomes a crash event. Returns the frame name."""
    name = "%s@%dx%d" % (scenario_name(scenario), size[0], size[1])
    app = None
    try:
        app = make(scenario.kind, size)
        app.draw()
        for step in scenario.steps:
            apply_step(app, step)
        with recorder.frame(name):
            app.draw()
        cells = app.scr.cells
        if len(cells) != size[1] or any(len(row) != size[0] for row in cells):
            raise AssertionError("the frame is not %dx%d cells" % size)
        if dump_dir is not None:
            with open(os.path.join(dump_dir, name.replace("/", "_") + ".txt"), "w") as f:
                f.write(app.scr.dump_text() + "\n")
        if contrast is not None:
            contrast.scan(name, cells)
    except Exception:  # noqa: BLE001 - every failure is a finding
        recorder.crash(name, traceback.format_exc())
    finally:
        if app is not None:
            app.scr.out.close()
    return name


# ---------------------------------------------------------------- contrast
def _luminance(colour):
    def channel(value):
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(value) for value in colour)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a, b):
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


class Contrast:
    """Collects text runs whose foreground and background are closer than the floor."""

    def __init__(self, floor=CONTRAST_FLOOR):
        self.floor = floor
        self.pairs = collections.defaultdict(lambda: [0, set()])   # (fg, bg) -> [runs, samples]

    def scan(self, name, cells):
        for row in cells:
            x = 0
            while x < len(row):
                ch, fg, bg, _bold = row[x]
                if not ch.isalnum():
                    x += 1
                    continue
                start = x
                while x < len(row) and row[x][1] == fg and row[x][2] == bg and (
                        row[x][0].isalnum() or row[x][0] in " .:-/%+"):
                    x += 1
                text = "".join(cell[0] for cell in row[start:x]).strip()
                if len(text) >= 2 and contrast_ratio(fg, bg) < self.floor:
                    entry = self.pairs[(fg, bg)]
                    entry[0] += 1
                    if len(entry[1]) < 6:
                        entry[1].add((name, text[:40]))

    def lines(self):
        names = {getattr(theme, key): key for key in reversed(theme.COLOURS)}   # the first slot names a shared colour
        out = []
        for (fg, bg), (count, samples) in sorted(self.pairs.items(), key=lambda item: contrast_ratio(*item[0])):
            out.append("%.2f  fg %s %s  bg %s %s  %d runs" % (
                contrast_ratio(fg, bg), fg, names.get(fg, ""), bg, names.get(bg, ""), count))
            out.extend("      %-34s %r" % sample for sample in sorted(samples)[:4])
        return out


# ------------------------------------------------------------------ report
def cut_clauses(recorder):
    """Clip events on text whose fields are joined by " | ": those are fitted before drawing."""
    return sorted({(site, text[:70], shown[-24:]) for events in recorder.events.values()
                   for kind, site, (text, shown) in (event for event in events if event[0] == "clip")
                   if " | " in text})


def _detail(kind, detail):
    if kind == "clip":
        return "%r -> %r" % detail
    if kind == "over":
        site, old, new, x, y = detail
        return "%r over %r from %s at %d,%d" % (new, old, site, x, y)
    return "\n" + detail


def report(recorder, contrast=None):
    """(summary lines for the terminal, full report text)."""
    counts = collections.Counter()
    by_site = collections.defaultdict(list)
    for name, events in recorder.events.items():
        for kind, site, detail in events:
            counts[kind] += 1
            by_site[(kind, site)].append((name, detail))
    clauses = cut_clauses(recorder)
    summary = ["%d frames, %d with events: crash %d, clip %d, over %d" % (
        recorder.frames, len(recorder.events), counts["crash"], counts["clip"], counts["over"]),
        "clause text cut: %d" % len(clauses)]
    summary.extend("   %s  %r -> ...%r" % item for item in clauses[:SAMPLES])
    body = list(summary) + [""]
    order = {"crash": 0, "clip": 1, "over": 2}
    for (kind, site), items in sorted(by_site.items(), key=lambda item: (order[item[0][0]], -len(item[1]))):
        body.append("== %s %s (%d)" % (kind, site, len(items)))
        if kind != "crash":
            summary.append("%6d  %s %s" % (len(items), kind, site))
        seen = set()
        for name, detail in items:
            text = _detail(kind, detail)
            if text[:160] in seen:
                continue
            seen.add(text[:160])
            if len(seen) > SAMPLES:
                body.append("   ...")
                break
            body.append("   %-34s %s" % (name, text if kind == "crash" else text[:330]))
            if kind == "crash":
                summary.append("crash  %s: %s" % (name, detail.strip().splitlines()[-1]))
    if contrast is not None:
        head = "text below %.1f:1 contrast: %d colour pairs" % (contrast.floor, len(contrast.pairs))
        summary.append(head)
        body += ["", "== " + head] + contrast.lines()
    return summary, "\n".join(body) + "\n"


# -------------------------------------------------------------------- show
def show(kind, steps, hold):
    """Draw one scenario in this terminal, with its colours, and hold it for a screenshot."""
    if not sys.stdout.isatty():
        raise SystemExit("--show needs a terminal on standard output")
    time.sleep(1.0)                      # a window that has just opened still reports its first size
    probe = screen.Screen(out=sys.stdout, truecolor=True)
    size = (probe.w, probe.h)
    app = make(kind, size)
    app.scr.out.close()
    app.scr = screen.Screen(out=sys.stdout, truecolor=True)
    app.scr.resize(size)
    app.scr.sixel = os.environ.get("SPECTRUMHOG_SIXEL") == "1"
    app.scr.enter()
    try:
        app.draw()
        for step in steps:
            apply_step(app, step)
        app.scr.invalidate()
        app.draw()
        time.sleep(hold)
    finally:
        app.scr.leave()
    print("%s at %dx%d" % (kind, size[0], size[1]))


# --------------------------------------------------------------------- cli
def parse_sizes(text):
    sizes = []
    for token in text.split(","):
        try:
            w, h = (int(part) for part in token.lower().split("x"))
        except ValueError:
            raise argparse.ArgumentTypeError("%r is not WIDTHxHEIGHT" % token) from None
        if w < 20 or h < 6:
            raise argparse.ArgumentTypeError("%r is smaller than 20x6" % token)
        sizes.append((w, h))
    return tuple(sizes)


def run(selected, sizes, dump_dir=None, contrast=None, progress=None):
    """Render scenarios x sizes with the recorder installed; returns the recorder."""
    with Recorder() as recorder:
        for index, size in enumerate(sizes):
            for scenario in selected:
                render(scenario, size, recorder, dump_dir, contrast)
            if progress is not None:
                progress(index + 1, len(sizes), recorder)
    return recorder


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     epilog="See the module docstring for the scenario and step syntax.")
    parser.add_argument("--sizes", type=parse_sizes, metavar="WxH[,WxH...]",
                        help="terminal sizes to draw (default: eight from 40x12 to 160x45)")
    parser.add_argument("--only", action="append", metavar="GLOB",
                        help="keep scenarios whose name matches, e.g. 'acm/*' or '*+radio'; repeatable")
    parser.add_argument("--sweep", action="store_true",
                        help="main views, notices and eight panels at 160 sizes; no frame dumps")
    parser.add_argument("--contrast", action="store_true",
                        help="also list text whose colour contrast is below %.1f:1" % CONTRAST_FLOOR)
    parser.add_argument("--out", metavar="DIR", help="directory for frames and report.txt (default: a new temp dir)")
    parser.add_argument("--list", action="store_true", help="print the scenario names and steps, then exit")
    parser.add_argument("--show", metavar="SCENARIO",
                        help="draw PROFILE/MODE[/VIEW], or a name from --list, in this terminal and hold it")
    parser.add_argument("--hold", type=float, default=5.0, metavar="S", help="seconds --show stays up (default 5)")
    parser.add_argument("--theme", choices=theme.NAMES, default=theme.DEFAULT,
                        help="colour theme of the frames (default: %(default)s)")
    parser.add_argument("steps", nargs="*",
                        help="with --show: keys, open:PANEL, say:TEXT or badge:STATE applied before the frame")
    args = parser.parse_args(argv)
    if args.steps and not args.show:
        parser.error("steps are only used with --show")
    previous = theme.current
    theme.apply(args.theme)
    try:
        return _audit(parser, args)
    finally:
        theme.apply(previous)


def _audit(parser, args):
    selected = sweep_scenarios() if args.sweep else scenarios()
    if args.only:
        selected = [item for item in selected
                    if any(fnmatch.fnmatchcase(scenario_name(item), glob) for glob in args.only)]
        if not selected:
            parser.error("no scenario matches %s" % " ".join(args.only))
    if args.list:
        for item in selected:
            print("%-34s %s" % (scenario_name(item), " ".join(step.split(":")[0] + ":..." if step.startswith("say:")
                                                             else step for step in item.steps)))
        return 0

    before = os.getcwd()
    if args.show:
        # A frame name from a report works too: "c5/LIVE+vtx" brings that scenario's steps.
        kind, _, tag = args.show.partition("+")
        named = [item for item in scenarios() + sweep_scenarios() if scenario_name(item) == args.show]
        if kind.split("/")[0] not in PROFILES or len(kind.split("/")) < 2 or (tag and not named):
            parser.error("--show takes PROFILE/MODE[/VIEW] or a name from --list, not %r" % args.show)
        steps = (list(named[0].steps) if tag else []) + args.steps
        with tempfile.TemporaryDirectory(prefix="hog-ui-audit-") as scratch:
            os.chdir(scratch)            # anything a key might save lands here, not in ./captures
            try:
                show(kind, steps, args.hold)
            finally:
                os.chdir(before)
        return 0

    out = os.path.abspath(args.out) if args.out else tempfile.mkdtemp(prefix="hog-ui-audit-")
    dump_dir = None if args.sweep else os.path.join(out, "frames")
    os.makedirs(dump_dir or out, exist_ok=True)
    os.chdir(out)                        # as above
    try:
        sizes = args.sizes or (SWEEP_SIZES if args.sweep else SIZES)
        started = time.monotonic()

        def progress(done, total, recorder):
            if sys.stderr.isatty():
                sys.stderr.write("\r%d/%d sizes, %d frames " % (done, total, recorder.frames))
                sys.stderr.flush()

        contrast = Contrast() if args.contrast else None
        recorder = run(selected, sizes, dump_dir, contrast, progress)
        if sys.stderr.isatty():
            sys.stderr.write("\r" + " " * 40 + "\r")
        summary, text = report(recorder, contrast)
        with open(os.path.join(out, "report.txt"), "w") as f:
            f.write(text)
        print("\n".join(summary))
        print("%.0f s; report %s%s" % (time.monotonic() - started, os.path.join(out, "report.txt"),
                                       "; frames %s" % dump_dir if dump_dir else ""))
        return 1 if any(event[0] == "crash" for events in recorder.events.values() for event in events) else 0
    finally:
        os.chdir(before)


if __name__ == "__main__":
    sys.exit(main())
