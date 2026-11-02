# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""SPECTRUMHOG terminal application: DOS overlays, neon colours, one engine thread."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace
import math
import os
import select
import signal
import sys
import termios
import textwrap
import threading
import time
import tty
from typing import Optional

import numpy as np

from . import aircraft, aircraft_history, aircraft_map, aircraft_view, carriers, gps, measure, spectrum_view, tetra, theme, video, widgets
from .engine import (AUDIO_MODES, BLE_ADV, CONTROL_KEYS, Engine, State, VOICE_MAX_MHZ, VOICE_MIN_MHZ, VOICE_MODES,
                     WIFI24, continuous_params, rx_tunable)
from .proto import clean_text
from .screen import Screen

VERSION = "0.2.0"
WF_ROW_S = 0.2          # waterfall advance; rows between pushes are max-held
_BW_COLOR = {20: theme.LIME, 40: theme.YELLOW, 80: theme.ORANGE, 160: theme.PINK}

KEYMAP = {
    "\x1b[A": "UP", "\x1b[B": "DOWN", "\x1b[C": "RIGHT", "\x1b[D": "LEFT", "\x1b[H": "HOME", "\x1b[F": "END",
    "\x1b[1~": "HOME", "\x1b[4~": "END", "\x1b[5~": "PGUP", "\x1b[6~": "PGDN", "\x1bOA": "UP", "\x1bOB": "DOWN",
    "\x1bOC": "RIGHT", "\x1bOD": "LEFT", "\x1bOH": "HOME", "\x1bOF": "END",
    "\x1bOP": "F1", "\x1bOQ": "F2", "\x1bOR": "F3", "\x1bOS": "F4", "\x1b[11~": "F1", "\x1b[12~": "F2",
    "\x1b[13~": "F3", "\x1b[14~": "F4", "\x1b[15~": "F5", "\x1b[17~": "F6", "\x1b[18~": "F7", "\x1b[19~": "F8",
    "\x1b[20~": "F9", "\x1b[21~": "F10", "\x1b": "ESC", "\r": "ENTER", "\n": "ENTER", "\t": "TAB", "\x7f": "BACKSPACE",
    "\x03": "CTRL-C", "\x08": "BACKSPACE", " ": "SPACE",
}
HELP = [
    ("MODES", theme.OVERLAY_TITLE),
    "  1 / 2       panorama 2.4 GHz / 5 GHz (device sweep, stitched)",
    "               the cursor is remembered for each band",
    "  3 / Enter   live spectrum at the cursor frequency",
    "  4           BLE advertising catcher (channels 37/38/39)",
    "  5           passive Wi-Fi survey with the selected settings",
    "  6           analog VTX video at cursor; s scans 5.8 GHz presets",
    "               video: Left/Right channel, Up/Down +/-1 MHz, f frequency",
    "               s scan/stop, n find next, d dwell, g/G gain, Space pause",
    "               Esc returns to the previous view and cursor",
    "  S           survey settings: band, channel and dwell time",
    "  Tab         next mode        Space  pause",
    ("TUNING", theme.OVERLAY_TITLE),
    "  Left/Right  cursor or centre -/+ 1 MHz      PgUp/PgDn  -/+ 20 MHz",
    "  Home/End    band edges     f  type a frequency in MHz",
    "  Trackball   click or drag the plot to tune; wheel steps 1 MHz",
    "  In BLE, Left/Right locks one advertising channel; t resumes hopping",
    ("RECEIVER", theme.OVERLAY_TITLE),
    "  g / G       gain index down / up (PHY table index)   a  hardware AGC",
    "  b           analog bandwidth (0 = widest)   r  sample rate   n  FFT size",
    "  v           averages per spectrum           t  continuous engine (live)",
    ("DISPLAY", theme.OVERLAY_TITLE),
    "  V  flat / isometric spectrum history (keeps the receiver mode)",
    "  p  peak hold   x  clear peaks and waterfall",
    "  w  carrier / Wi-Fi labels on/off    W  network list (Enter tunes)",
    "  [ / ]  dB floor down / up   { / }  dB ceiling   z  auto range",
    ("TOOLS", theme.OVERLAY_TITLE),
    "  i  radio diagnostics (r refresh, l LED)   S  survey settings",
    "  s  signals (Enter tunes, i explains type, 6 video)   o  channels",
    "  ? on a carrier label means a band/width candidate, not decoded identity",
    "  c  capture I/Q to captures/ (SigMF)   l  log   h or F1  this help   q  quit",
    "  F10 / Ctrl-C quits from any panel or frequency entry",
]
# Two columns for a wide, short terminal. The long form above is one column
# and needs a scroll on 27 rows; these lines are short enough to sit side by
# side on the uConsole's 124 columns.
_HELP_LEFT = [
    ("MODES", theme.OVERLAY_TITLE),
    "  1 / 2      2.4 / 5 GHz panorama",
    "             cursor remembered per band",
    "  3 / Enter  live spectrum at the cursor",
    "  4          BLE catcher, channels 37-39",
    "  5          Wi-Fi survey    S settings",
    "  6          analog VTX video; s scans",
    "  VTX        Left/Right ch; Up/Down MHz",
    "             n next, d dwell, f MHz",
    "  Tab        next mode       Space pause",
    ("TUNING", theme.OVERLAY_TITLE),
    "  Left/Right 1 MHz     PgUp/PgDn 20 MHz",
    "  Home / End band edges",
    "  f          type a frequency in MHz",
    "  Plot       click or drag; wheel 1 MHz",
    "  BLE        Left/Right locks, t hops",
]
_HELP_RIGHT = [
    ("RECEIVER", theme.OVERLAY_TITLE),
    "  g / G      gain down / up      a  AGC",
    "  b          bandwidth      r  rate",
    "  n          FFT size       v  averages",
    "  t          continuous engine (live)",
    "",
    ("DISPLAY", theme.OVERLAY_TITLE),
    "  V          flat / isometric spectrum",
    "  p          peak hold      x  clear",
    "  w          labels on/off",
    "  W          network list, Enter tunes",
    "  [ ]        dB floor     { } ceiling",
    "  z          auto range",
    ("TOOLS", theme.OVERLAY_TITLE),
    "  s / o      signals (i info) / channels",
    "  ? labels   candidates, not decoded",
    "  c          capture I/Q     l  log",
    "  i          radio: status and LED",
    "  h / F1     this help       q  quit",
    "  F10/Ctrl-C quit from any panel",
]


def help_lines(width: int, aiov2: bool = False):
    """Help body. Two columns when they fit; otherwise the single long form."""
    if aiov2:
        lines = [
            ("AIO V2 / RTL-SDR", theme.OVERLAY_TITLE),
            "1  FM panorama   2  next preset   3 / Enter  live",
            "4  FM audio (88-108 MHz, mono; needs aplay)",
            "5  NFM voice   6  AM voice (29.05-1740 MHz)",
            "7  aircraft: 1090 MHz Mode S / ADS-B (needs readsb)",
            "8  TETRA: experimental single carrier, clear voice",
            "TETRA: tune a downlink; no trunk following or decryption",
            "TETRA: 8 retries a stopped decoder",
            "TETRA: FLL offset after sync; ADC clip helps set g/G gain",
            "Aircraft: Up/Down select; Enter telemetry; 3/Esc live",
            "Aircraft: s sort; f filter all/positioned/airborne/ground",
            "Aircraft: range/bearing uses --receiver-lat/--receiver-lon",
            "Aircraft: GPS auto map; m map/list; -/+ range; w labels",
            "Aircraft: ~ EST <=15s; plane orientation uses ground track",
            "Aircraft: [/] rewind/forward 10s; {/} 60s; \\ live",
            "Aircraft: click tracks/timeline; five-minute RAM history",
            "Aircraft: fixed 1090 MHz / 2.4 MS/s; Space pause",
            "Presets: FM, airband, 2m, 70cm, 863-870 MHz",
            "Spectrum: Left/Right or wheel -/+ 10 kHz",
            "Tab  panorama / live   Space  pause",
            "FM: j/k seek previous/next   Esc stop seek",
            "Audio: -/+ volume   m mute (all modes need aplay)",
            "FM: Left/Right 100 kHz; NFM/AM/TETRA: 6.25 kHz",
            "NFM/AM/TETRA: PgUp/PgDn -/+ 1 MHz",
            "Analog voice: ,/. squelch down/up; 0 dB opens audio",
            "Aircraft: L listen airband AM; Esc/L back to 1090 MHz",
            "Airband: one tuner, so ADS-B decoding pauses while listening",
            "Airband: Left/Right 25 kHz; Up/Down 8.33 kHz; PgUp/PgDn 1 MHz",
            "Airband: f MHz; -/+ volume; m mute; ,/. squelch; --airband MHz",
            "Airband: s squelch scan 118-137 MHz; n skips a channel; tuning stops it",
            "Airband: N next without lockout; r clears lockouts; 1-8 recall hits",
            "Airband: d cycles scan reply wait (1/3/5/10 seconds; default 3)",
            "Airband: Tab pages through hits; ? shows all listening controls",
            "TETRA: encrypted voice unavailable; sync is not speech.",
            "f  enter MHz (decimals accepted)",
            "Spectrum: PgUp/PgDn -/+ 20 MHz; Home/End edges",
            "Trackball  click or drag the plot to tune",
            "g/G  tuner gain down/up   a  tuner AGC",
            "r  sample rate   n  FFT size   v  averages",
            "V  flat / isometric spectrum history; receiver mode stays",
            "p  peak hold   x  clear peaks and waterfall",
            "[ / ]  dB floor   { / }  dB ceiling   z  auto range",
            "w  carrier labels on/off (? means candidate)",
            "s  signals: Enter tune, i type evidence, 8 TETRA check",
            "Carrier types use band/width; voice is not established.",
            "c  capture I/Q (SigMF)",
            "i  radio details   l  log   h  help   q  quit",
            "F10 / Ctrl-C quits from any panel or frequency entry",
            "Startup: --serial SERIAL, --ppm N; --list-devices",
            "0.1-1740 MHz; HF uses direct sampling below 28.8 MHz.",
            "Levels are relative dB, not calibrated dBm.",
            "Wi-Fi survey, BLE and VTX decoding need the C5.",
        ]
        # The generic overlay scrolls vertically, but does not wrap. Reserve
        # its outer margin and padding so every hint survives a narrow screen.
        return wrap_lines(lines, max(20, width - 10))
    def plain(ln):
        return ln[0] if isinstance(ln, tuple) else str(ln)

    gap = 2
    lw = max(len(plain(ln)) for ln in _HELP_LEFT)
    rw = max(len(plain(ln)) for ln in _HELP_RIGHT)
    if lw + gap + rw > width - 8:
        return wrap_lines(HELP, max(20, width - 10))
    rows = []
    n = max(len(_HELP_LEFT), len(_HELP_RIGHT))
    for i in range(n):
        segs = []
        if i < len(_HELP_LEFT):
            ln = _HELP_LEFT[i]
            text, fg = (ln[0], ln[1]) if isinstance(ln, tuple) else (ln, theme.OVERLAY_FG)
            segs.append((text.ljust(lw), fg))
        else:
            segs.append((" " * lw, theme.OVERLAY_FG))
        segs.append((" " * gap, theme.OVERLAY_FG))
        if i < len(_HELP_RIGHT):
            ln = _HELP_RIGHT[i]
            text, fg = (ln[0], ln[1]) if isinstance(ln, tuple) else (ln, theme.OVERLAY_FG)
            segs.append((text, fg))
        rows.append(segs)
    return rows


def airband_text(mhz: float) -> str:
    """An airband channel readout: at least kHz, and the full 8.33 kHz grid."""
    text = ("%.6f" % mhz).rstrip("0")
    if len(text.split(".")[-1]) < 3:
        text = "%.3f" % mhz
    return text + " MHz"


def wrap_lines(lines, width):
    """Wrap prose while preserving the colour of overlay section headings."""
    result = []
    for line in lines:
        text, colour = line if isinstance(line, tuple) else (line, None)
        parts = textwrap.wrap(text, width) or [""]
        result.extend((part, colour) if colour is not None else part for part in parts)
    return result


class App:
    def __init__(self, radio_factory, demo: bool = False, size=None, headless: bool = False):
        self.state = State()
        self.lock = threading.Lock()
        self.engine = Engine(radio_factory, self.state, self.lock)
        self.scr = Screen(out=open(os.devnull, "w") if headless else None)
        self._owned_output = self.scr.out if headless else None
        if size:
            self.scr.resize(size)
        self.headless = headless
        self.demo = demo
        self.overlay: Optional[widgets.Overlay] = None
        self.overlay_kind = ""
        self._help_width = 0
        self.wf = widgets.Waterfall(10)
        self.spectrum_style = "flat"
        self.wf_mode = ""
        self._wf_pending = None
        self._wf_pending_time = None
        self._wf_last = 0.0
        self.show_labels = True
        self.auto_range = True
        self.lo_db, self.hi_db = -70.0, 0.0
        self._range_snap = 3
        self.quit = False
        self.resized = False
        self.frame = 0
        self.fps = 0.0
        self._last_frame = time.monotonic()
        self.toast = ""
        self.toast_until = 0.0
        self.tune_entry: Optional[str] = None
        self._keybuf = b""
        self._tty_active = False
        self._sigwinch_installed = False
        self._plot = None          # (x, y, w, h, f0, f1) of the spectrum hit target
        self._pointer_mhz = None   # last click or drag this frame; posted once
        self.signals: list = []
        self.channels: list = []
        self._menu_signals: list = []
        self._signal_list_overlay = None
        self._menu_channels: list = []
        self._menu_aps: list = []
        self._aircraft_selected = None
        self._aircraft_detail = None
        self._aircraft_scroll = 0
        self._aircraft_sort = "address"
        self._aircraft_filter = "all"
        self._aircraft_rate = aircraft.MessageRate()
        self._aircraft_history = aircraft_history.History()
        self._aircraft_replay_at = None
        self._aircraft_map_mode = None  # Auto-open once a receiver position arrives.
        self._aircraft_range = 50
        self._aircraft_targets = []
        self._aircraft_table = None  # Last drawn list bounds and row addresses.
        self._aircraft_timeline = None
        self._airband_help = False
        self._airband_page = 0
        self._airband_recall = {}  # Keys refer to the channels on the last drawn page.
        self.gps_endpoint = ("127.0.0.1", 2947)
        self._gps_client = None
        self._running = False
        self._capture_settings = (int(round(self.state.centre_mhz)), self.state.rate)
        self._occ = self.state.occupancy
        self._visible_meas_key = None
        self._menu_meas_key = None
        self._meas_gen = None
        self._meas_key = None
        self._meas_aps = None
        self._meas_results = ([], [])

    # ------------------------------------------------------------ terminal
    def _setup_tty(self):
        self.fd = sys.stdin.fileno()
        self.saved = termios.tcgetattr(self.fd)
        self._saved_sigwinch = signal.getsignal(signal.SIGWINCH)
        self._tty_active = True
        tty.setraw(self.fd)
        signal.signal(signal.SIGWINCH, lambda *_: setattr(self, "resized", True))
        self._sigwinch_installed = True
        self._probe_terminal()

    def _probe_terminal(self):
        """Ask for primary device attributes; sixel graphics arrive as feature 4.

        SPECTRUMHOG_SIXEL=0 keeps the glyph map markers on any terminal and
        =1 assumes support without asking; overlays still need the pty to
        report the cell size in pixels.
        """
        wanted = os.environ.get("SPECTRUMHOG_SIXEL", "")
        if wanted == "1":
            self.scr.sixel = True
        elif wanted != "0":
            self.scr.out.write("\x1b[c")
            self.scr.out.flush()

    def _restore_tty(self):
        try:
            if self._sigwinch_installed:
                signal.signal(signal.SIGWINCH, self._saved_sigwinch)
                self._sigwinch_installed = False
        finally:
            if self._tty_active:
                termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
                self._tty_active = False

    def _read_key(self, timeout: float) -> Optional[str]:
        """One key. Bytes already read stay buffered, so a second keystroke in
        the same read is not thrown away, and a partial escape sequence is
        finished on the next call instead of becoming a bare Esc."""
        if not self._keybuf:
            ready, _, _ = select.select([self.fd], [], [], timeout)
            if not ready:
                return None
            chunk = os.read(self.fd, 64)
            if not chunk:
                return "CTRL-C"
            self._keybuf += chunk
            if len(self._keybuf) > 512:
                self._keybuf = self._keybuf[-64:]
        return self._pop_key(0.03 if timeout > 0 else 0.0)

    def _pop_key(self, wait: float) -> Optional[str]:
        buf = self._keybuf
        if not buf:
            return None
        if buf.startswith(b"\x1b[<"):
            return self._pop_mouse(wait)
        if buf.startswith((b"\x1b[", b"\x1bO")):
            return self._pop_control_sequence(wait)
        if buf == b"\x1b":
            fd = getattr(self, "fd", None)
            if wait > 0 and fd is not None:
                ready, _, _ = select.select([fd], [], [], wait)
                if ready:
                    chunk = os.read(fd, 64)
                    if chunk:
                        self._keybuf += chunk
                        return self._pop_key(0.0)
                    self._keybuf = b""
                    return "CTRL-C"
            elif fd is not None:
                return None
        if buf[:1] == b"\x1b":
            self._keybuf = buf[1:]
            return "ESC"
        self._keybuf = buf[1:]
        ch = bytes([buf[0]]).decode("latin1")
        return KEYMAP.get(ch, ch)

    def _pop_control_sequence(self, wait: float):
        """Consume CSI/SS3 keys atomically, including unsupported keys.

        Delete and modified arrows contain digits and punctuation that are
        also app commands. Their parameters must never become keystrokes.
        """
        buf = self._keybuf
        for i in range(2, len(buf)):
            if 0x40 <= buf[i] <= 0x7e:
                self._keybuf = buf[i + 1:]
                if buf[i] == ord("c") and buf[2:3] == b"?":
                    # Primary device attributes answer the startup probe.
                    self.scr.sixel = b"4" in buf[3:i].split(b";")
                    return self._pop_key(0)
                key = KEYMAP.get(buf[:i + 1].decode("ascii"))
                return key if key is not None else self._pop_key(0)
            if not 0x20 <= buf[i] <= 0x3f:
                # Keep a real control key or new escape sequence that arrived
                # after a truncated terminal report, especially Ctrl-C.
                self._keybuf = buf[i:]
                return self._pop_key(0)
        if len(buf) > 48:
            self._keybuf = b""
            return None
        fd = getattr(self, "fd", None)
        if wait > 0 and fd is not None:
            ready, _, _ = select.select([fd], [], [], wait)
            if ready:
                chunk = os.read(fd, 64)
                if chunk:
                    self._keybuf += chunk
                    return self._pop_key(0)
                self._keybuf = b""
                return "CTRL-C"
            self._keybuf = b""
        return None

    def _pop_mouse(self, wait: float):
        """SGR mouse: Esc [ < btn ; x ; y M/m. One event, or None if it is still arriving."""
        buf = self._keybuf
        for i in range(3, len(buf)):
            if buf[i] in (ord("M"), ord("m")):
                body = buf[3:i]
                self._keybuf = buf[i + 1:]
                try:
                    btn, x, y = (int(p) for p in body.split(b";"))
                except ValueError:
                    return self._pop_key(0)
                return ("mouse", btn, x, y, buf[i:i + 1] == b"M")
            if buf[i] not in b"0123456789;":
                # A key or a new escape sequence after an incomplete packet
                # still belongs to the user, especially Ctrl-C.
                self._keybuf = buf[i:]
                return self._pop_key(0)
        if len(buf) > 48:
            self._keybuf = b""
            return None
        fd = getattr(self, "fd", None)
        if wait > 0 and fd is not None:
            ready, _, _ = select.select([fd], [], [], wait)
            if ready:
                chunk = os.read(fd, 64)
                if chunk:
                    self._keybuf += chunk
                    return self._pop_key(0)
                self._keybuf = b""
                return "CTRL-C"
            # Match the keyboard escape timeout. Keep partial packets during
            # a nonblocking drain, but do not let a lost suffix trap input.
            self._keybuf = b""
        return None

    def _mhz_at(self, col: int, row: int):
        box = self._plot
        if not box:
            return None
        x, y, w, h, f0, f1 = box
        if w < 2 or f1 <= f0 or not (x <= col < x + w and y <= row < y + h):
            return None
        return f0 + (col - x) / (w - 1) * (f1 - f0)

    def _handle_mouse(self, btn: int, x: int, y: int, down: bool):
        if self.scr.w < 40 or self.scr.h < 12:
            return
        if self.overlay is not None and self.tune_entry is None and down:
            wheel = btn & ~0b11100
            if wheel in (64, 65):
                if self.overlay_kind == "airband":
                    self.handle_key("RIGHT" if wheel == 64 else "LEFT")
                elif self.overlay_kind != "vtx":
                    self.handle_key("UP" if wheel == 64 else "DOWN")
            return
        if self.overlay is not None or self.tune_entry is not None or not down:
            return
        kind = btn & ~0b11100  # drop shift, alt, ctrl
        if self.state.mode == "ADSB":
            if kind in (64, 65):
                self.handle_key("UP" if kind == 64 else "DOWN")
            elif kind in (0, 32):
                col, row = x - 1, y - 1
                timeline = self._aircraft_timeline
                if timeline and row == timeline[1] and timeline[0] <= col < timeline[0] + timeline[2]:
                    left, _, width, oldest, now = timeline
                    self._aircraft_replay_at = None if col >= left + width - 2 else (
                        oldest + (now - oldest) * (col - left) / max(1, width - 1))
                elif kind == 0 and self._aircraft_table:
                    left, top, width, addresses = self._aircraft_table
                    if left <= col < left + width and 0 <= row - top < len(addresses):
                        self._aircraft_selected = addresses[row - top]
                elif kind == 0 and self._aircraft_targets:
                    nearest = min(self._aircraft_targets, key=lambda p: abs(p[0] - col) + abs(p[1] - row) * 2)
                    if abs(nearest[0] - col) <= 2 and abs(nearest[1] - row) <= 1:
                        self._aircraft_selected = nearest[2]
            return
        if kind in (64, 65):
            self.handle_key("RIGHT" if kind == 64 else "LEFT")
            return
        if kind not in (0, 32):
            return
        mhz = self._mhz_at(x - 1, y - 1)
        if mhz is not None:
            self._pointer_mhz = round(mhz, self.state.profile.frequency_digits)

    def _flush_pointer_tune(self):
        if self._pointer_mhz is not None:
            # Adjacent drag events coalesce, but a later keyboard command
            # must follow the tune. State may lag earlier queued commands.
            self.engine.post("centre", self._pointer_mhz)
            self._pointer_mhz = None

    # ------------------------------------------------------------ actions
    def say(self, text: str, seconds: float = 2.0):
        self.toast = text
        self.toast_until = time.monotonic() + seconds

    def _survey_lines(self):
        with self.lock:
            s = self.state
            band, channel, dwell = s.survey_band, s.survey_channel, s.survey_dwell_ms
            supported = "SURVEYCHAN" in s.radio_caps
            connected = s.connected
            scope = s.survey_scope
        lines = [
            "Band:     %s" % {0: "both bands", 2: "2.4 GHz", 5: "5 GHz"}[band],
            "Channel:  %s" % (str(channel) if channel else "all"),
            "Dwell:    %d ms per channel" % dwell,
            "", "b band   Left/Right channel   d dwell",
            "Channel steps from both bands select 2.4 GHz.",
            "Passive scan; available channels follow the radio country.",
            "All-channel scans can take over a minute at 1500 ms.",
            "Single-channel scan needs SURVEYCHAN firmware." if connected and not supported else "Enter runs the scan; settings also apply to key 5.",
            "Last scan: %s" % (scope or "none"),
        ]
        return wrap_lines(lines, max(20, min(self.scr.w - 4, 66) - 4))

    def _radio_lines(self):
        with self.lock:
            s = self.state
            connected, device, fw, temperature = s.connected, s.device, s.fw, s.temperature
            caps, status = s.radio_caps, dict(s.radio_status)
            updated, error, led = s.radio_status_time, s.radio_status_error, s.led_on
            profile, gain_values = s.profile, s.gain_values
            ppm = s.freq_correction_ppm
        if profile.key == "aiov2":
            direct = not connected or "HF_DIRECT" in caps
            lines = [device if connected else "No radio connected", "Driver: %s" % (fw or "librtlsdr"),
                     "Receiver: 0.1-1740 MHz; " + ("HF direct sampling below 28.8 MHz" if direct else "HF through tuner/upconverter"),
                     "Sample rates: 2.4 / 2.048 / 1.024 MS/s",
                     "Frequency correction: %s" % ("%+d ppm" % ppm if connected and ppm is not None else "-- (receiver not ready)"),
                     "Spectrum, waterfall, peaks and signed 8-bit I/Q capture.",
                     "FM audio: 88-108 MHz mono; j/k seeks stations; needs aplay.",
                     "NFM / AM: analog voice, 29.05-1740 MHz; adjustable squelch.",
                     "Aircraft: 1090 MHz Mode S / ADS-B telemetry; needs readsb.",
                     "TETRA: experimental single-carrier clear voice.",
                     "No trunk following or encrypted voice decoding.",
                     "Tuner gain has %d steps%s." % (len(gain_values), "; HF bypasses tuner gain" if direct else ""),
                     "Levels are relative dB, not calibrated dBm.",
                     "", "r refresh   Esc close"]
            if error:
                lines += [clean_text(error, 100)]
            return wrap_lines(lines, max(20, min(self.scr.w - 4, 66) - 4))
        lines = [device if connected else "No radio connected", "Firmware: %s" % (fw or "--"),
                 "Temperature: %s" % ("%.1f C" % temperature if temperature is not None else "--")]
        if status:
            seconds = status["uptime_ms"] // 1000
            lines += ["Uptime: %dh %02dm %02ds" % (seconds // 3600, seconds // 60 % 60, seconds % 60),
                      "Free heap:     %s bytes" % format(status["heap"], ","),
                      "Minimum heap:  %s bytes" % format(status["min_heap"], ","),
                      "Largest block: %s bytes" % format(status["largest"], ",")]
        elif "HOGSTAT" in caps:
            lines += ["Device status pending; streams stop briefly for a query."]
        else:
            lines += ["Uptime and heap need HOGSTAT firmware."]
        lines += ["LED: %s" % ("unsupported" if "LED" not in caps else "unknown" if led is None else "on" if led else "off"),
                  "Status sampled: %s" % (time.strftime("%H:%M:%S", time.localtime(updated)) if updated else "--"),
                  "", "r refresh status   l toggle board LED", "S survey settings   Esc close"]
        if error:
            lines += [clean_text(error, 100)]
        return wrap_lines(lines, max(20, min(self.scr.w - 4, 66) - 4))

    def _capture_lines(self):
        with self.lock:
            profile = self.state.profile
            rate = 0 if self.state.mode in (*AUDIO_MODES, "ADSB", "TETRA") else self.state.rate
            self._capture_settings = (round(self.state.centre_mhz, profile.frequency_digits), rate)
        centre, rate = self._capture_settings
        lines = ["Snapshot at %s, rate %g MS/s" % (widgets.fmt_mhz(centre, profile.frequency_digits), profile.rates[rate] / 1_000_000),
                 "16384 samples -> captures/*.cs8 + .sigmf-meta", "", "Enter capture   Esc cancel"]
        return wrap_lines(lines, max(20, self.scr.w - 10))

    def open_overlay(self, kind: str, mhz: Optional[float] = None):
        s = self.state
        if s.profile.key == "aiov2" and kind in ("vtx", "survey", "aps", "channels"):
            self.say("%s is unavailable on AIO v2" % {
                "vtx": "VTX video", "survey": "Wi-Fi survey", "aps": "Wi-Fi survey", "channels": "Wi-Fi channel occupancy",
            }[kind])
            return
        self._signal_list_overlay = None
        if kind == "airband":
            if "ADSB" not in s.profile.modes:
                self.say("Airband listening needs AIO v2 RTL-SDR")
                return
            if s.mode != "ADSB":
                self.say("Airband listening starts from the aircraft view (7)")
                return
            self.engine.post("aircraft_listen", True)
            self._airband_help = False
            self._airband_page = 0
            self._airband_recall = {}
            self.toast = ""
            self.overlay = widgets.Overlay("AIRBAND LISTEN", [], width=min(self.scr.w - 4, 66),
                                           footer="Esc / L resume 1090 MHz")
            self.overlay_kind = kind
            self._refresh_airband_overlay()
            return
        if kind == "vtx":
            self.overlay = widgets.VideoOverlay()
            self.engine.post("vtx_open", *(() if mhz is None else (mhz,)))
        elif kind == "help":
            self.overlay = widgets.Overlay("SPECTRUMHOG %s  HELP" % VERSION, [], footer="Esc close")
            self._refresh_help_overlay()
        elif kind == "log":
            self.overlay = widgets.Overlay("LOG", [], width=min(self.scr.w - 4, 100),
                                           footer="Esc close", follow_end=True)
            self._refresh_log_overlay()
        elif kind == "survey":
            self.overlay = widgets.Overlay("PASSIVE WI-FI SURVEY", self._survey_lines(),
                                           width=min(self.scr.w - 4, 66), footer="Enter scan  Esc close")
        elif kind == "radio":
            self.engine.post("radio_status")
            self.overlay = widgets.Overlay("RADIO DIAGNOSTICS", self._radio_lines(),
                                           width=min(self.scr.w - 4, 66),
                                           footer="r refresh  Esc close" if s.profile.key == "aiov2" else "r refresh  l LED  Esc close")
        elif kind == "aps":
            with self.lock:
                aps = list(s.aps)
            self._menu_aps = aps
            self.overlay = widgets.Overlay("WI-FI NETWORKS (%d)" % len(aps), [], width=min(self.scr.w - 4, 80),
                                           footer="Enter tune  Esc close", selectable=bool(aps), select_min=1 if aps else 0)
            self._refresh_ap_overlay()
        elif kind == "capture":
            self.overlay = widgets.Overlay("CAPTURE I/Q", self._capture_lines(),
                footer="Enter / Esc")
        elif kind == "aircraft":
            rows = self._aircraft_rows()
            self._select_aircraft(rows)
            if self._aircraft_selected is None:
                self.say("No recent aircraft to inspect")
                return
            self._aircraft_detail = self._aircraft_selected
            self.overlay = widgets.Overlay("AIRCRAFT " + self._aircraft_detail.upper(), [],
                                           width=min(self.scr.w - 4, 82), footer="Up/Down scroll  Esc close")
            self._refresh_aircraft_overlay()
        elif kind == "signals":
            sigs = list(self.signals)
            self._menu_signals = sigs
            self.overlay = widgets.Overlay("SIGNALS (%d)" % len(sigs), [],
                                           selectable=bool(sigs), select_min=1 if sigs else 0)
            self._refresh_signal_overlay()
        elif kind == "channels":
            chans = list(self.channels)
            self._menu_channels = chans
            self._menu_meas_key = self._visible_meas_key
            title, lines = self._channel_lines()
            self.overlay = widgets.Overlay(title, lines, width=min(self.scr.w - 4, 48),
                                           footer="Enter tune  Esc close",
                                           selectable=bool(chans), select_min=1 if chans else 0)
        self.overlay_kind = kind

    def _refresh_log_overlay(self):
        with self.lock:
            lines = list(self.state.log)[-60:]
        self.overlay.width = min(self.scr.w - 4, 100)
        self.overlay.lines = wrap_lines(lines or ["(empty)"], self.overlay.width - 4)

    def _refresh_help_overlay(self):
        self._help_width = self.scr.w
        self._help_mode = self.state.mode
        if self.state.mode == "ADSB":
            self.overlay.title = "AIRCRAFT HELP"
            self.overlay.width = min(self.scr.w - 4, 82)
            self.overlay.lines = aircraft_view.help_lines(self.overlay.width - 4)
        else:
            self.overlay.title = "SPECTRUMHOG %s  HELP" % VERSION
            self.overlay.width = None
            self.overlay.lines = help_lines(self.scr.w, self.state.profile.key == "aiov2")

    def _refresh_ap_overlay(self):
        """Keep one row per frozen network while making room for its name."""
        self.overlay.width = min(self.scr.w - 4, 80)
        body_width = self.overlay.width - 4
        if body_width >= 55:
            lines = ["%-17s %6s %5s %4s  %s" % ("BSSID", "MHz", "dBm", "BW", "SSID")]
            lines += ["%-17s %6d %5d %4d  %s" % (a[0], a[1], a[2], a[3], a[4]) for a in self._menu_aps]
        else:
            lines = [" MHz  dBm SSID"]
            lines += ["%4d %4d %s" % (a[1], a[2], a[4] or "(hidden)") for a in self._menu_aps]
        if not self._menu_aps:
            lines.append("no survey yet: press 5")
        self.overlay.lines = lines

    def _refresh_signal_overlay(self):
        """Reflow the frozen selection list; each carrier keeps exactly one row."""
        width = min(self.scr.w - 4, 96)
        body = width - 4
        self.overlay.width = width
        hints = [("? candidate", 0), ("i info", 0), ("Enter tune", 1), ("Esc", 0),
                 ("8 TETRA" if self.state.profile.key == "aiov2" else "6 video", 2)]
        self.overlay.footer = widgets.fit_hints(hints, width - 4)
        if not self._menu_signals:
            text = "measured on the spectrum, not the catcher" if self.state.mode == "BLE" else "nothing above the noise floor"
            self.overlay.lines = wrap_lines([text], body)
            return
        header = "%2s %9s %-10s" % ("#", "MHz", "type")
        if body >= 40:
            header += " %5s %4s" % ("dB", "snr")
        if body >= 50:
            header += " %7s" % "MHz wid"
        if body >= 62:
            header += "  near"
        lines = [header]
        for i, p in enumerate(self._menu_signals, 1):
            hint = getattr(p, "hint", None)
            line = "%2d %9.3f %-10s" % (i, p.mhz, hint.label if hint else "--")
            if body >= 40:
                line += " %+5.0f %4.0f" % (p.level_db, p.snr_db)
            if body >= 50:
                line += " %7.3f" % p.width_mhz
            if body >= 62:
                line += "  " + (p.near or "--")
            lines.append(line)
        self.overlay.lines = lines

    def _open_signal_info(self, peak):
        self._signal_detail = peak
        # Return to the displayed evidence, even if acquisition has moved on.
        self._signal_list_overlay = self.overlay
        self.overlay = widgets.Overlay("CARRIER TYPE EVIDENCE", [], footer="Up/Down scroll  Esc signals")
        self.overlay_kind = "signal_info"
        self._refresh_signal_info()

    def _refresh_signal_info(self):
        p = self._signal_detail
        self.overlay.width = min(self.scr.w - 4, 76)
        lines = [widgets.fmt_mhz(p.mhz, 6),
                 "Level %+.0f dB | SNR %.0f dB | width %.1f kHz" % (
                     p.level_db, p.snr_db, p.width_mhz * 1000),
                 "Levels are relative, not dBm.", "",
                 "Type: " + (p.hint.label if p.hint else "unclassified"),
                 p.hint.reason if p.hint else
                 "No supported band/width match at this resolution. This does not rule out a protocol.",
                 "", "? marks a spectrum candidate, not a decoded identity.",
                 "Spectrum width does not establish voice traffic or a drone."]
        if p.near:
            lines.extend(["", "Nearby surveyed network: " + p.near])
        if self.state.profile.key == "aiov2":
            lines.extend(["", "In the signal list, 8 tunes the selected carrier and starts the optional TETRA decoder.",
                          "TETRA confirmation needs CRC-valid sync; speech needs separate decoder evidence."])
        self.overlay.lines = wrap_lines(lines, self.overlay.width - 4)

    def _refresh_vtx_overlay(self):
        s = self.state
        with self.lock:
            snap = s.vtx_snapshot
            mhz = s.vtx_frequency
            view = dict(snapshot=snap, mhz=mhz, lo=s.vtx_lo_mhz, channel=video.channel_label(mhz),
                        status=s.vtx_status, scanning=s.vtx_scanning,
                        dwell_s=s.vtx_dwell_s, scan_position=s.vtx_scan_position,
                        scan_total=s.vtx_scan_total,
                        connected=s.connected, paused=s.paused, gain=s.vtx_gain,
                        level=s.vtx_level_db, snr=s.vtx_snr_db,
                        measured_at=s.vtx_measured_at, demo=self.demo,
                        error=s.error, tune_entry=self.tune_entry,
                        notice=self.toast if time.monotonic() < self.toast_until else "")
        self.overlay.view = view

    def _refresh_airband_overlay(self):
        s = self.state
        with self.lock:
            mhz, listening = s.aircraft_comms_mhz, s.aircraft_listen
            status, snr = s.fm_status, s.fm_snr_db
            measured_at = s.aircraft_audio_at
            squelch_db, squelch_open = s.voice_squelch_db, s.voice_squelch_open
            volume, muted = s.fm_volume, s.fm_muted
            gain, gain_values = s.gain, s.gain_values
            connected, paused, error = s.connected, s.paused, s.error
            scan, scan_position, scan_total = s.aircraft_scan, s.aircraft_scan_position, s.aircraft_scan_total
            hits, skipped = s.aircraft_scan_hits, s.aircraft_scan_skipped
            holding = s.aircraft_scan_holding
            delay = s.aircraft_scan_delay_s
        width = min(self.scr.w - 4, 84)
        columns, rows = width - 4, self.scr.h - 6
        wide = columns >= 60
        now = time.monotonic()
        current = (connected and not paused and listening and measured_at > 0
                   and 0 <= now - measured_at <= aircraft.SOURCE_TTL)
        stale = measured_at > 0 and not current and not (scan and not holding)
        if not connected:
            status = error or "Connecting to receiver..."
        elif paused:
            status = "PAUSED - Space resumes audio"
        elif error:
            status = error
        elif stale:
            status = "STALE - waiting for fresh airband audio"
        elif self.toast and now < self.toast_until:
            status = self.toast
        elif not listening or not status:
            status = "Starting airband audio..."
        elif not wide and scan:
            if not holding:
                status = "SCAN %d/%d | %d locked out" % (scan_position, scan_total, len(skipped))
            elif squelch_open:
                status = "HOLD - channel above squelch"
            else:
                status = status.replace("Squelch closed - scan resumes in", "Quiet; scan resumes in")
        gain_text = "AGC" if gain is None else (
            "gain %.1f dB" % (gain_values[gain] / 10) if 0 <= gain < len(gain_values)
            else "gain %d" % gain)
        heading = ("%s  AM voice" % airband_text(mhz) if wide else
                   "%s AM | %s" % (airband_text(mhz), gain_text))
        if wide:
            if scan:
                heading += "  SCAN %d/%d" % (scan_position, scan_total)
                if holding:
                    heading += " HOLD"
            if skipped:
                heading += "  %d locked out" % len(skipped)
        receiving = current and not (scan and not holding)
        squelch = ("MONITOR" if squelch_db <= 0 else "OPEN" if squelch_open else "closed") if receiving else "--"
        level = "--" if not current or snr is None or scan and not holding else "%.1f dB" % snr
        volume_text = "MUTED" if muted else "volume %d%%" % round(volume * 100)
        lines = [
            (heading, theme.VALUE),
            (status, theme.YELLOW if error or paused or not connected or stale else theme.OVERLAY_FG),
        ]
        if wide:
            readout = "Squelch %g dB %s | SNR %s | %s" % (squelch_db, squelch, level, volume_text)
            settings = "%s | d wait %gs" % (gain_text, delay)
            if len(readout) + len(settings) + 3 <= columns:
                lines.append("%s | %s" % (readout, settings))
            else:
                lines += [readout, settings]
        else:
            lines += ["SQL %g %s | SNR %s" % (squelch_db, squelch, level),
                      "%s | d wait %gs" % (volume_text, delay)]
        self._airband_recall = {}
        if self._airband_help:
            # Give the controls the available space; a six-row terminal
            # should not need a separate page for every key binding.
            lines = lines[:1]
            help_lines = wrap_lines([
                "Left/Right or wheel: 25 kHz", "Up/Down: 8.33 kHz", "PgUp/PgDn: -/+ 1 MHz",
                "Home/End: 118 / 136.975 MHz", "f: enter carrier MHz",
                "s: scan/stop 118-137 MHz", "n: lock out parked channel", "N: next without locking out",
                "d: scan reply wait 1/3/5/10 s (now %g s)" % delay,
                "Wait starts after the last open squelch; a new stream restarts it.",
                "r: clear all channel lockouts", "1-8: tune a displayed scan hit", "Tab: next page of hits or keys",
                "Hits: > tuned, x locked out; age is time since the scan heard it.",
                "-/+: volume   m: mute", ",/.: squelch (0 dB monitors)", "g/G: gain   a: auto gain",
                "Space: pause/resume audio", "Esc/L: resume 1090 MHz",
                "Scan hits estimate signal/noise; they do not identify a station.",
                "121.500 MHz is the emergency channel; routine traffic is rare.",
                "Enter carrier frequencies for 8.33 kHz channels, e.g. 127.833333.",
            ], columns)
            capacity = max(1, rows - len(lines) - 1)
            pages = max(1, math.ceil(len(help_lines) / capacity))
            page = self._airband_page % pages
            lines += help_lines[page * capacity:(page + 1) * capacity]
            lines.append(("KEYS %d/%d  Tab more  ? back" % (page + 1, pages), theme.CYAN))
        else:
            controls = ["1-8 tune  s scan  ? keys  Tab"]
            if wide and rows >= 14:
                controls = ["s scan/stop  n lockout  N next  r clear  1-8 tune hit",
                            "Left/Right 25 kHz  Up/Down 8.33 kHz  PgUp/PgDn 1 MHz",
                            "f MHz  -/+ volume  m mute  ,/. squelch  Space pause  ? keys  Tab more"]
            available = rows - len(lines) - len(controls)
            if wide and available >= 4:
                lines.append(("One tuner: 1090 MHz decoding paused; aircraft keep aging.", theme.DIM))
                available -= 1
            if available >= 3:
                lines.append(("HEARD ABOVE SQUELCH - 1-8 tune; Tab more", theme.CYAN))
                available -= 1
            capacity = max(1, available)
            pages = max(1, math.ceil(len(hits) / capacity))
            page = self._airband_page % pages
            now = time.monotonic()
            for index in range(page * capacity, min(len(hits), (page + 1) * capacity)):
                channel, strength, heard_at = hits[index]
                key = str(index + 1)
                self._airband_recall[key] = channel
                age = max(0, int(now - heard_at))
                age_text = "%ds" % age if age < 60 else "%dm" % (age // 60)
                marker = "x" if channel in skipped else ">" if channel == mhz else " "
                line = "%s%s %s %4.0fdB %4s" % (key, marker, airband_text(channel), strength, age_text)
                lines.append((line, theme.DIM if channel in skipped else theme.VALUE if channel == mhz else theme.OVERLAY_FG))
            if not hits:
                lines.append("No hits yet; s scans 118-137 MHz")
            lines += [(control, theme.CYAN) for control in controls]
        # This panel uses arrows for tuning. Fit its content explicitly so the
        # generic overlay never advertises an unreachable arrow-scroll region.
        self.overlay.width = width
        self.overlay.height = len(lines) + 4
        self.overlay.footer = ("MHz %s_ Enter/Esc" % self.tune_entry if self.tune_entry is not None
                               else "Esc / L resume 1090 MHz")
        self.overlay.scroll = 0
        self.overlay.lines = [
            ((text[:columns - 3] + "...") if len(text) > columns else text, color)
            for text, color in (line if isinstance(line, tuple) else (line, theme.OVERLAY_FG) for line in lines)
        ]

    def _channel_lines(self):
        chans = self._menu_channels
        with self.lock:
            count, fractions, incomplete = self._occ.snapshot(
                self._menu_meas_key, [c.number for c in chans], time.monotonic())
            mode = self.state.mode
        title = "CHANNELS (%d)  %d/%ds spectra%s" % (
            len(chans), count, int(measure.OCC_WINDOW_S), " incomplete" if incomplete else "")
        compact = self.scr.w < 48
        if compact:
            title = "CHANNELS %d/%ds%s" % (count, int(measure.OCC_WINDOW_S),
                                          " incomplete" if incomplete else " spectra")
        if not chans:
            lines = ["measured on the spectrum, not the catcher"] if mode == "BLE" else ["no channels in this span"]
        else:
            header = "%3s %4s %5s %5s %4s" if compact else "%4s %8s %7s %7s %5s"
            row = "%3d %4.0f %+5.0f %+5.0f %4s" if compact else "%4d %8.0f %+7.0f %+7.0f %5s"
            lines = [header % ("ch", "MHz", "power", "peak", "occ")]
            for c in chans:
                frac = fractions.get(c.number)
                occ = "--" if frac is None else "%3.0f%%" % (100.0 * frac)
                lines.append(row % (c.number, c.mhz, c.power_db, c.peak_db, occ))
        return title, lines

    def _refresh_channel_overlay(self):
        selected = self.overlay.selected - 1
        number = self._menu_channels[selected].number if 0 <= selected < len(self._menu_channels) else None
        self._menu_channels = list(self.channels)
        self._menu_meas_key = self._visible_meas_key
        self.overlay.width = min(self.scr.w - 4, 48)
        self.overlay.footer = widgets.fit_hints(
            (("Enter tune", 0), ("Esc close", 0), ("busy: floor+8dB", 1)), self.overlay.width - 4)
        self.overlay.title, self.overlay.lines = self._channel_lines()
        self.overlay.selectable = bool(self._menu_channels)
        self.overlay.select_min = 1 if self._menu_channels else 0
        self.overlay.selected = next((i for i, c in enumerate(self._menu_channels, 1) if c.number == number),
                                     self.overlay.select_min)

    def _measurement_applies(self, measurement, mode, band, centre, gain, bandwidth, rate, nfft, navg, continuous):
        if measurement is None:
            return True  # A supplied spectrum without source metadata has no occupancy history.
        if mode in ("PANO", "WIFI"):
            plan = self.state.profile.bands[band]
            return measurement.key[:5] == (float(plan["f0"]), float(plan["f1"]), "pano", gain, bandwidth)
        if mode in ("LIVE", *AUDIO_MODES):
            kind = mode.lower() if mode in AUDIO_MODES else "cont" if continuous else "snap"
            if mode in AUDIO_MODES:
                rate, centre = 0, round(centre - 0.25, 6)
            elif continuous:
                rate, nfft, navg = continuous_params(rate, nfft)
            fs = self.state.profile.rates[rate] / 1e6
            half_bin = fs / (2 * nfft) if self.state.profile.key == "aiov2" else 0.0
            return measurement.key == (centre - fs / 2 - half_bin, centre + fs / 2 - half_bin,
                                       kind, gain, bandwidth, nfft, navg)
        return False

    def _tune_mhz(self, mhz: float):
        """Move the cursor. Stay on the panorama when the frequency is inside
        one, or stay in the video overlay; otherwise open the live view.
        Tuning precision and receiver windows follow the selected radio."""
        profile = self.state.profile
        if not math.isfinite(mhz):
            self.say("need a finite frequency in MHz")
            return
        mhz = round(mhz, profile.frequency_digits)
        if not rx_tunable(mhz, profile.rx_windows):
            self.say("%s is outside the receiver" % widgets.fmt_mhz(mhz, profile.frequency_digits))
            return
        # Resolve the mode and band after earlier input queued this frame.
        self.engine.post("tune", mhz)
        self.say("tune %s" % widgets.fmt_mhz(mhz, profile.frequency_digits))

    def _tune_airband(self, mhz: float):
        """Change the aircraft-mode listening channel without touching 1090 MHz."""
        profile = self.state.profile
        if (not math.isfinite(mhz) or not VOICE_MIN_MHZ <= mhz <= VOICE_MAX_MHZ
                or not rx_tunable(mhz, profile.rx_windows)):
            self.say("airband audio tunes 29.05 to 1740 MHz")
            return
        mhz = round(mhz, profile.frequency_digits)
        self.engine.post("aircraft_comms", mhz)
        self.say("listen %s" % airband_text(mhz))

    def handle_key(self, key: str):
        s = self.state
        e = self.engine
        if key in ("CTRL-C", "F10"):
            self.quit = True
            return
        if self.scr.w < 40 or self.scr.h < 12:
            if key in ("q", "F10"):
                self.quit = True
            return
        self._flush_pointer_tune()
        if self.tune_entry is not None and (self.overlay is None or self.overlay_kind in ("vtx", "airband")):
            if key == "ESC":
                self.tune_entry = None
            elif key == "ENTER":
                text = self.tune_entry.strip()
                self.tune_entry = None
                try:
                    mhz = float(text)
                except ValueError:
                    self.say("need a frequency in MHz")
                else:
                    if self.overlay is not None and self.overlay_kind == "airband":
                        self._tune_airband(mhz)
                    else:
                        self._tune_mhz(mhz)
            elif key == "BACKSPACE":
                self.tune_entry = self.tune_entry[:-1]
            elif len(key) == 1 and key in "0123456789." and len(self.tune_entry) < max(8, 5 + s.profile.frequency_digits):
                if key != "." or "." not in self.tune_entry:
                    self.tune_entry += key
            return
        if self.overlay:
            if self.overlay_kind == "airband":
                if key in ("ESC", "q", "L"):
                    e.post("aircraft_listen", False)
                    self.overlay = None
                    self.overlay_kind = ""
                elif key in ("LEFT", "RIGHT", "UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
                    e.post("aircraft_comms_step", key)
                elif key == "s":
                    e.post("aircraft_scan")
                elif key == "n":
                    e.post("aircraft_scan_skip")
                elif key == "N":
                    e.post("aircraft_scan_next")
                elif key == "r":
                    e.post("aircraft_scan_clear")
                elif key == "d":
                    e.post("aircraft_scan_delay")
                elif key in ("?", "h", "F1"):
                    self._airband_help = not self._airband_help
                    self._airband_page = 0
                elif key == "TAB":
                    self._airband_page += 1
                elif key in self._airband_recall:
                    self._tune_airband(self._airband_recall[key])
                elif key == "f":
                    self.tune_entry = ""
                elif key in ("-", "+", "="):
                    e.post("fm_volume", -0.1 if key == "-" else 0.1)
                elif key == "m":
                    e.post("fm_mute")
                elif key in (",", "."):
                    e.post("voice_squelch", -1 if key == "," else 1)
                elif key in ("g", "G", "SPACE"):
                    e.post("control", key)
                elif key == "a":
                    e.post("gain", None)
                return
            if self.overlay_kind == "vtx":
                if key in ("ESC", "q", "ENTER"):
                    e.post("vtx_close")
                    self.overlay = None
                    self.overlay_kind = ""
                elif key == "s":
                    e.post("vtx_scan")
                elif key == "n":
                    e.post("vtx_seek")
                elif key == "d":
                    e.post("vtx_dwell")
                elif key in ("LEFT", "RIGHT"):
                    e.post("vtx_channel", -1 if key == "LEFT" else 1)
                elif key in ("UP", "DOWN"):
                    e.post("vtx_step", 1 if key == "UP" else -1)
                elif key == "f":
                    self.tune_entry = ""
                elif key in ("g", "G", "SPACE"):
                    e.post("control", key)
                elif key == "a":
                    e.post("gain", None)
                return
            if (self.overlay_kind == "signal_info" and key in ("ESC", "q", "ENTER")
                    and self._signal_list_overlay is not None):
                self.overlay = self._signal_list_overlay
                self._signal_list_overlay = None
                self.overlay_kind = "signals"
                self._refresh_signal_overlay()
            elif key in ("ESC", "q"):
                self.overlay = None
            elif self.overlay_kind == "aircraft" and key in ("[", "]", "{", "}", "\\"):
                self._seek_aircraft(key)
                self._refresh_aircraft_overlay()
            elif self.overlay_kind == "aircraft" and key == "SPACE":
                e.post("control", key)
            elif self.overlay_kind == "aircraft" and key in ("LEFT", "RIGHT"):
                rows = self._aircraft_rows()
                if rows:
                    step = -1 if key == "LEFT" else 1
                    index = next((i for i, row in enumerate(rows) if row["hex"] == self._aircraft_detail),
                                 len(rows) if step < 0 else -1)
                    address = rows[max(0, min(len(rows) - 1, index + step))]["hex"]
                    if address != self._aircraft_detail:
                        self._aircraft_selected = self._aircraft_detail = address
                        self.overlay.scroll = 0
                    self._refresh_aircraft_overlay()
            elif self.overlay_kind == "signals" and key in ("i", "8"):
                idx = self.overlay.selected - 1
                if self.overlay.selectable and 0 <= idx < len(self._menu_signals):
                    peak = self._menu_signals[idx]
                    if key == "i":
                        self._open_signal_info(peak)
                    elif s.profile.key == "aiov2":
                        self._tune_mhz(peak.mhz)
                        e.post("mode", "TETRA")
                        self.overlay = None
            elif self.overlay_kind == "signals" and key == "6":
                idx = self.overlay.selected - 1
                if self.overlay.selectable and 0 <= idx < len(self._menu_signals):
                    self.open_overlay("vtx", self._menu_signals[idx].mhz)
            elif self.overlay_kind == "radio" and key in ("r", "l", "S"):
                if key == "S":
                    self.open_overlay("survey")
                else:
                    e.post("radio_status" if key == "r" else "led_toggle")
            elif self.overlay_kind == "survey" and key in ("b", "d", "LEFT", "RIGHT"):
                e.post("survey_control", key)
            elif key in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
                page = self.overlay.page_rows(self.scr)
                step = {"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page,
                        "HOME": -10 ** 9, "END": 10 ** 9}[key]
                if self.overlay.selectable:
                    self.overlay.move(step)
                else:
                    self.overlay.scroll_by(step)
                    if self.overlay_kind == "log" and key == "END":
                        self.overlay.user_scrolled = False
            elif key == "ENTER":
                if self.overlay_kind == "survey":
                    e.post("mode", "WIFI")
                    self.say("Wi-Fi survey running...")
                elif self.overlay_kind == "capture":
                    if s.connected:
                        e.post("capture", 16384, *self._capture_settings)
                        self.say("capturing...")
                    else:
                        self.say("no radio to capture from")
                elif self.overlay_kind == "aps" and self.overlay.selectable and self.overlay.selected >= 1:
                    idx = self.overlay.selected - 1
                    if 0 <= idx < len(self._menu_aps):
                        self._tune_mhz(self._menu_aps[idx][1])
                elif self.overlay_kind == "signals" and self.overlay.selectable and self.overlay.selected >= 1:
                    idx = self.overlay.selected - 1
                    if 0 <= idx < len(self._menu_signals):
                        self._tune_mhz(self._menu_signals[idx].mhz)
                elif self.overlay_kind == "channels" and self.overlay.selectable and self.overlay.selected >= 1:
                    idx = self.overlay.selected - 1
                    if 0 <= idx < len(self._menu_channels):
                        self._tune_mhz(self._menu_channels[idx].mhz)
                self.overlay = None
            return
        if s.mode == "ADSB":
            if key == "L":
                self.open_overlay("airband")
                return
            if key == "m":
                self._aircraft_map_mode = not self._aircraft_map_mode
                return
            if key in ("-", "+", "="):
                ranges = aircraft_map.RANGES_NM
                index = ranges.index(self._aircraft_range)
                self._aircraft_range = ranges[max(0, min(len(ranges) - 1, index + (1 if key == "-" else -1)))]
                return
            if key in ("[", "]", "{", "}", "\\"):
                self._seek_aircraft(key)
                return
            if key in ("s", "f"):
                if key == "s":
                    receiver, _ = self._aircraft_receiver()
                    if self._aircraft_replay_at is not None:
                        receiver = self._aircraft_history.frame(self._aircraft_replay_at).receiver
                    modes = tuple(mode for mode in aircraft_view.SORT_MODES
                                  if mode != "range" or receiver is not None)
                    index = modes.index(self._aircraft_sort) if self._aircraft_sort in modes else -1
                    self._aircraft_sort = modes[(index + 1) % len(modes)]
                    self.say("Aircraft sort: " + self._aircraft_sort)
                else:
                    modes = aircraft_view.FILTER_MODES
                    self._aircraft_filter = modes[(modes.index(self._aircraft_filter) + 1) % len(modes)]
                    self.say("Aircraft filter: " + self._aircraft_filter)
                self._select_aircraft(self._aircraft_rows())
                return
            if key in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
                rows = self._aircraft_rows()
                self._select_aircraft(rows)
                if rows:
                    index = next((i for i, row in enumerate(rows) if row["hex"] == self._aircraft_selected), 0)
                    page = max(1, self.scr.h - 9)
                    if self._aircraft_map_mode:
                        _, sidebar_rows = aircraft_map.sidebar_size(self.scr.w - 4, self.scr.h - 8)
                        page = sidebar_rows or page
                    step = {"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page,
                            "HOME": -len(rows), "END": len(rows)}[key]
                    self._aircraft_selected = rows[max(0, min(len(rows) - 1, index + step))]["hex"]
                return
            if key == "ENTER":
                self.open_overlay("aircraft")
                return
            if key == "ESC":
                e.post("mode", "LIVE")
                return
            if key in ("LEFT", "RIGHT", "r", "b", "n", "v", "t"):
                # The engine ignores these while receiving aircraft, and
                # resolves them after an earlier queued return to LIVE.
                e.post("control", key)
                return
            if key == "o":
                self.say("Aircraft receive at 1090 MHz / 2.4 MS/s; 3 returns to live")
                return
        if key in ("q", "F10"):
            self.quit = True
        elif key in ("h", "?", "F1"):
            self.open_overlay("help")
        elif key == "f":
            self.tune_entry = ""
        elif key == "l":
            self.open_overlay("log")
        elif key == "i":
            self.open_overlay("radio")
        elif key == "S":
            self.open_overlay("survey")
        elif key == "1":
            e.post("band", s.profile.default_band)
            e.post("mode", "PANO")
        elif key == "2":
            if s.profile.key == "aiov2":
                e.post("band_next")
            else:
                e.post("band", "5")
            e.post("mode", "PANO")
        elif key in ("3", "ENTER"):
            e.post("mode", "LIVE")
        elif key == "4":
            if "FM" in s.profile.modes:
                e.post("mode", "FM")
            elif "BLE" in s.profile.modes:
                e.post("mode", "BLE")
            else:
                self.say("BLE decoding is unavailable on AIO v2")
        elif key == "5":
            if "NFM" in s.profile.modes:
                e.post("mode", "NFM")
            elif "WIFI" in s.profile.modes:
                e.post("mode", "WIFI")
                self.say("Wi-Fi survey running...")
            else:
                self.say("Wi-Fi survey is unavailable on AIO v2")
        elif key == "6":
            if "AM" in s.profile.modes:
                e.post("mode", "AM")
            else:
                self.open_overlay("vtx")
        elif key == "7":
            if "ADSB" in s.profile.modes:
                self._pointer_mhz = None
                e.post("mode", "ADSB")
            else:
                self.say("Aircraft reception needs AIO v2 RTL-SDR")
        elif key == "8":
            if "TETRA" in s.profile.modes:
                self._pointer_mhz = None
                e.post("mode", "TETRA")
            else:
                self.say("TETRA reception needs AIO v2 RTL-SDR")
        elif key == "w":
            self.show_labels = not self.show_labels
            self.say("labels %s" % ("on" if self.show_labels else "off"))
        elif key == "V":
            self.spectrum_style = "isometric" if self.spectrum_style == "flat" else "flat"
            if s.mode in ("PANO", "LIVE", "WIFI", *AUDIO_MODES):
                self.toast = ""  # The view label already confirms the switch.
            else:
                self.say("spectrum view: %s; 3 opens live spectrum" % self.spectrum_style)
        elif key == "W":
            self.open_overlay("aps")
        elif key == "s":
            self.open_overlay("signals")
        elif key == "o":
            self.open_overlay("channels")
        elif "FM" in s.profile.modes and key in ("j", "k"):
            e.post("fm_seek", -1 if key == "j" else 1)
        elif "FM" in s.profile.modes and key == "ESC":
            e.post("fm_seek_stop")
        elif "FM" in s.profile.modes and key in ("-", "+", "="):
            e.post("fm_volume", -0.1 if key == "-" else 0.1)
        elif "FM" in s.profile.modes and key == "m":
            e.post("fm_mute")
        elif "NFM" in s.profile.modes and key in (",", "."):
            e.post("voice_squelch", -1 if key == "," else 1)
        elif key in CONTROL_KEYS:
            e.post("control", key)
        elif key == "a":
            e.post("gain", None)
        elif key == "x":
            e.post("clear")
            self.wf.clear()
            self._wf_pending = None
            self._wf_pending_time = None
        elif key == "c":
            self.open_overlay("capture")
        elif key == "z":
            self.auto_range = True
            self._range_snap = 3
        elif key in ("[", "]", "{", "}"):
            self.auto_range = False
            if key == "[":
                self.lo_db -= 5
            elif key == "]":
                self.lo_db = min(self.hi_db - 10, self.lo_db + 5)
            elif key == "{":
                self.hi_db = max(self.lo_db + 10, self.hi_db - 5)
            else:
                self.hi_db += 5

    def _aircraft_rows(self, *, filtered=True):
        with self.lock:
            snapshot = self.state.aircraft_snapshot
        receiver, _ = self._aircraft_receiver()
        at = None
        if self._aircraft_replay_at is not None:
            frame = self._aircraft_history.frame(self._aircraft_replay_at)
            snapshot, receiver, at = frame.snapshot, frame.receiver, frame.at
        return aircraft_view.rows(snapshot, at, receiver=receiver, sort=self._aircraft_sort,
                                  filter_mode=self._aircraft_filter if filtered else "all")

    def _aircraft_receiver(self, now=None):
        return self._aircraft_reference(now)[:2]

    def _aircraft_reference(self, now=None):
        """Receiver position, label and an optional monotonic GPS deadline."""
        if self.state.aircraft_receiver is not None:
            return self.state.aircraft_receiver, "MANUAL RX", None
        if self.gps_endpoint is None:
            return None, "GPS disabled", None
        if self._gps_client is None and self._running and self.state.mode == "ADSB":
            self._gps_client = gps.Client(self.gps_endpoint)
            self._gps_client.start()
        if self._gps_client is not None:
            status = self._gps_client.snapshot(now)
            if status.fix is not None:
                return status.fix.receiver, "GPS %dD LOCK" % status.fix.mode, status.fix.updated_at + gps.FIX_TTL
            return None, status.text, None
        return None, "Waiting for GPS lock", None

    def _close_gps(self):
        self._running = False
        if self._gps_client is not None:
            self._gps_client.close()

    def _seek_aircraft(self, key):
        if key == "\\":
            self._aircraft_replay_at = None
            return
        now = time.monotonic()
        self._aircraft_history.prune(now)
        oldest = self._aircraft_history.oldest_at
        if oldest is None:
            self.say("Rewind is filling; waiting for decoded telemetry")
            return
        step = {"[": -10, "]": 10, "{": -60, "}": 60}[key]
        target = (now if self._aircraft_replay_at is None else self._aircraft_replay_at) + step
        self._aircraft_replay_at = None if target >= now else max(oldest, now - 300, target)

    def _draw_aircraft_timeline(self, x, y, w, now):
        oldest = self._aircraft_history.oldest_at
        self._aircraft_timeline = None
        if oldest is None:
            self.scr.put(x, y, "LIVE | rewind fills with reception", theme.DIM, maxw=w)
            return
        oldest = max(oldest, now - 300)
        replay = self._aircraft_replay_at
        label = ("LIVE %02d:%02d" % divmod(max(0, int(now - oldest)), 60) if replay is None
                 else "REPLAY -%02d:%02d" % divmod(max(0, int(now - replay)), 60))
        suffix = " [/]10s \\live"
        # Keep mouse seek coordinates stable when LIVE becomes REPLAY.
        label_width = 13
        bar_x, bar_w = x + label_width + 1, w - label_width - len(suffix) - 2
        self.scr.put(x, y, label, theme.LIME if replay is None else theme.YELLOW, bold=True, maxw=w)
        if bar_w > 3:
            self.scr.hline(bar_x, y, bar_w, "─", theme.PURPLE)
            fraction = 1 if replay is None or now <= oldest else (replay - oldest) / (now - oldest)
            cursor = bar_x + round(max(0, min(1, fraction)) * (bar_w - 1))
            self.scr.put(cursor, y, "◆", theme.LIME if replay is None else theme.YELLOW)
            self.scr.put(bar_x + bar_w + 1, y, suffix.strip(), theme.CYAN, maxw=len(suffix))
            self._aircraft_timeline = (bar_x, y, bar_w, oldest, now)

    def _select_aircraft(self, rows):
        if not any(row["hex"] == self._aircraft_selected for row in rows):
            self._aircraft_selected = rows[0]["hex"] if rows else None
            self._aircraft_scroll = 0

    def _refresh_aircraft_overlay(self):
        # A pinned detail must survive landing or position expiry even if
        # that change removes its row from the current table filter.
        rows = self._aircraft_rows(filtered=False)
        row = next((row for row in rows if row["hex"] == self._aircraft_detail), None)
        self.overlay.width = min(self.scr.w - 4, 82)
        self.overlay.title = "AIRCRAFT " + self._aircraft_detail.upper()
        replay_lines = []
        if self._aircraft_replay_at is not None:
            self.overlay.title += " | REPLAY"
            frame = self._aircraft_history.frame(self._aircraft_replay_at)
            age = max(0, int(time.monotonic() - frame.at))
            replay_lines = wrap_lines([
                "Replay -%02d:%02d | %s" % (*divmod(age, 60),
                    "recorded telemetry" if frame.available else "reception gap; cached telemetry")
            ], self.overlay.width - 4) + [""]
        else:
            with self.lock:
                s = self.state
                snapshot = s.aircraft_snapshot
                if s.paused:
                    status = "PAUSED"
                elif not s.connected:
                    status = "OFFLINE"
                elif s.aircraft_listen:
                    status = "LISTENING"
                elif s.aircraft_error:
                    status = "DECODER ERROR"
                elif snapshot is None or not snapshot.source_time:
                    status = "WAITING"
                elif not aircraft_view.source_is_fresh(snapshot):
                    status = "STALE"
                else:
                    status = "LIVE"
            self.overlay.title += " | " + status
        # The generic overlay appends a scroll indicator to this footer.
        self.overlay.footer = widgets.fit_hints(
            [("Left/Right browse", 0), ("Up/Down scroll", 1), ("[/] rewind", 2),
             ("\\ live", 2), ("Space pause", 3), ("Esc close", 0)], self.overlay.width - 8)
        self.overlay.lines = replay_lines + aircraft_view.detail_lines(row, self.overlay.width - 4)

    def _draw_aircraft(self, x, y, w, h, snapshot, status, paused, connected, error, decoder_error,
                       receiver=None, listening=False, comms_mhz=None, scanning=False):
        now = time.monotonic()
        receiver, receiver_label, receiver_expires_at = self._aircraft_reference(now)
        if receiver is not None and self._aircraft_map_mode is None:
            self._aircraft_map_mode = True
        live_available = (connected and not paused and not decoder_error and not listening
                          and aircraft_view.source_is_fresh(snapshot, now))
        self._aircraft_history.observe(snapshot, now=now, receiver=receiver,
                                       receiver_label=receiver_label, receiver_expires_at=receiver_expires_at,
                                       available=live_available)
        self._aircraft_targets = []
        self._aircraft_table = None
        self._aircraft_timeline = None
        at = now
        replay = self._aircraft_replay_at is not None
        if replay:
            oldest = self._aircraft_history.oldest_at
            if oldest is None:
                self._aircraft_replay_at = None
                replay = False
            else:
                self._aircraft_replay_at = max(self._aircraft_replay_at, oldest, now - 300)
                frame = self._aircraft_history.frame(self._aircraft_replay_at)
                snapshot, receiver, receiver_label, at = frame.snapshot, frame.receiver, frame.receiver_label, frame.at
        all_rows = aircraft_view.rows(snapshot, at, receiver=receiver)
        rows = aircraft_view.select_rows(all_rows, sort=self._aircraft_sort, filter_mode=self._aircraft_filter)
        self._select_aircraft(rows)
        fresh = aircraft_view.source_is_fresh(snapshot, at)
        available = frame.available if replay else live_available
        rate = self._aircraft_rate.update(snapshot, now=at, available=available and not replay)
        messages = snapshot.messages if snapshot is not None else 0
        count = str(len(rows)) if self._aircraft_filter == "all" else "%d/%d" % (len(rows), len(all_rows))
        summary = "%s aircraft | %d messages" % (count, messages)
        rate_text = "--" if rate is None else "%.1f" % rate
        if w >= 72:
            positioned = sum("lat" in row and "lon" in row for row in all_rows)
            summary += " | %s msg/s | %d positioned" % (rate_text, positioned)
        self.scr.put(x + 1, y, summary, theme.CYAN, maxw=w - 2)
        if replay:
            status = "REPLAY | %s | %s" % (receiver_label or "No recorded GPS fix", "recorded telemetry" if available else "reception gap")
        elif paused:
            status = "PAUSED - telemetry continues aging"
        elif not connected:
            status = error or "Connecting to receiver..."
        elif listening and scanning:
            status = "SCANNING airband AM - 1090 MHz decoding paused; telemetry aging"
        elif listening:
            status = "LISTENING %s AM - 1090 MHz decoding paused; telemetry aging" % airband_text(comms_mhz or 0)
        elif decoder_error:
            # A readsb failure can include its entire startup banner. Keep
            # the recovery control visible before that diagnostic is clipped.
            status = "press 7 to retry | " + decoder_error
        elif snapshot is not None and snapshot.source_time and not fresh:
            status = "STALE - decoder telemetry %.1f s old" % max(0, now - snapshot.updated_at)
        else:
            status = status or "Waiting for decoder..."
            if fresh:
                if w < 72 and status.startswith("Receiving"):
                    status = "Receiving"
                status += " | telemetry %.1f s old" % max(0, now - snapshot.updated_at)
        self.scr.put(x + 1, y + 1, clean_text(status, 240), theme.YELLOW, maxw=w - 2)
        empty_lines = ()
        if not rows:
            if replay:
                empty = "No aircraft at this replay time." if available else "Recorded reception gap."
                hint = "[ / ] seeks; \\ returns to live."
            elif not connected or decoder_error:
                empty, hint = "Aircraft telemetry unavailable.", "Check the receiver/decoder status."
            elif paused:
                empty, hint = "Aircraft reception paused.", "Space resumes reception."
            elif listening:
                empty, hint = "1090 MHz decoding paused for airband listening.", "Esc or L resumes decoding."
            elif snapshot is None or not snapshot.source_time:
                empty, hint = "Waiting for aircraft telemetry.", "The decoder has not reported yet."
            elif not fresh:
                empty, hint = "Aircraft telemetry unavailable.", "Waiting for fresh decoder telemetry."
            elif all_rows:
                empty, hint = "No aircraft match this filter.", "Press f to change the aircraft filter."
            else:
                empty, hint = "No aircraft heard in the last 60 s.", "Waiting for Mode S / ADS-B messages."
            empty_lines = (empty, hint)
        if self._aircraft_map_mode:
            map_status = status if replay or not available else receiver_label + " | " + status
            if not replay and receiver is None and not decoder_error:
                map_status = receiver_label + " | " + status
            self.scr.put(x + 1, y + 1, " " * (w - 2), maxw=w - 2)
            self.scr.put(x + 1, y + 1, clean_text(map_status, 240), theme.YELLOW, maxw=w - 2)
            self._aircraft_targets = aircraft_map.draw(
                self.scr, x + 1, y + 2, w - 2, h - 3, receiver=receiver, rows=rows,
                selected=self._aircraft_selected, radius_nm=self._aircraft_range,
                trails=self._aircraft_history.trails(at, addresses=(row["hex"] for row in rows)), available=available,
                receiver_label=receiver_label, labels=self.show_labels,
                sort=self._aircraft_sort, filter_mode=self._aircraft_filter, replay=replay,
                empty_lines=empty_lines)
            self._draw_aircraft_timeline(x + 1, y + h - 1, w - 2, now)
            return
        self.scr.put(x + 1, y + 2, aircraft_view.table_header(w - 2, receiver=receiver is not None),
                     theme.LABEL, maxw=w - 2)
        visible = max(1, h - 4)
        index = next((i for i, row in enumerate(rows) if row["hex"] == self._aircraft_selected), 0)
        self._aircraft_scroll = max(0, min(self._aircraft_scroll, max(0, len(rows) - visible)))
        if index < self._aircraft_scroll:
            self._aircraft_scroll = index
        elif index >= self._aircraft_scroll + visible:
            self._aircraft_scroll = index - visible + 1
        if not rows:
            empty, hint = empty_lines
            self.scr.put(x + 1, y + 3, empty, theme.DIM, maxw=w - 2)
            if visible > 1:
                self.scr.put(x + 1, y + 4, hint, theme.DIM, maxw=w - 2)
        shown_rows = rows[self._aircraft_scroll:self._aircraft_scroll + visible]
        self._aircraft_table = (x + 1, y + 3, w - 2, tuple(row["hex"] for row in shown_rows))
        for i, row in enumerate(shown_rows):
            selected = row["hex"] == self._aircraft_selected
            fg, bg = (theme.SELECT_FG, theme.SELECT_BG) if selected else (theme.TEXT if available else theme.DIM, None)
            if selected:
                self.scr.fill(x + 1, y + 3 + i, w - 2, 1, " ", fg, bg)
            self.scr.put(x + 1, y + 3 + i,
                         aircraft_view.table_row(row, w - 2, receiver=receiver is not None), fg, bg, maxw=w - 2)
        footer = "s:%s f:%s" % (self._aircraft_sort, self._aircraft_filter)
        if w >= 72:
            footer += " | -- unavailable | Age: last message"
        if receiver is not None and w >= 100:
            footer += " | range: ground NM"
        if rows and len(rows) > visible:
            footer = "%d/%d | %s" % (index + 1, len(rows), footer)
        self.scr.put(x + 1, y + h - 1, footer, theme.DIM, maxw=w - 2)
        if replay:
            self.scr.fill(x + 1, y + h - 1, w - 2, 1)
            self._draw_aircraft_timeline(x + 1, y + h - 1, w - 2, now)

    def _draw_tetra(self, x, y, w, h, snapshot, status, paused, connected, error, decoder_error):
        width = w - 2
        compact = width < 70
        self.scr.put(x + 1, y, "Experimental single-carrier TETRA", theme.CYAN, maxw=width)
        # The UI keeps drawing while the engine waits for USB or the helper.
        # A cached lock is not current reception evidence during that wait.
        received_at = getattr(snapshot, "received_at", 0.0)
        stale = bool(received_at and time.monotonic() - received_at > tetra.SOURCE_TTL)
        available = connected and not paused and not decoder_error and not stale
        if not connected:
            status = error or "Connecting to receiver..."
        elif paused:
            status = "PAUSED - Space resumes reception."
        elif decoder_error:
            status = decoder_error
        elif stale:
            status = "TETRA status stale - waiting for decoder updates."
        elif compact and snapshot is not None and snapshot.sync:
            if snapshot.slot is not None and snapshot.encrypted is False:
                status = "Listening - clear speech on slot %d" % snapshot.slot
            elif any(value is True for value in snapshot.slot_encryption):
                status = "Synced - encrypted slot observed"
            else:
                status = "Synced - clear speech unconfirmed"
        else:
            status = status or "Waiting for TETRA decoder..."
        status_lines = wrap_lines([clean_text(status, 240)], width)[:max(1, h - 3)]
        for index, line in enumerate(status_lines):
            self.scr.put(x + 1, y + 1 + index, line, theme.YELLOW, maxw=width)
        details = []
        if available and snapshot is not None:
            def field(name):
                value = getattr(snapshot, name, None)
                return "--" if value is None else str(value)
            sync = getattr(snapshot, "sync", False)
            clipped = getattr(snapshot, "input_clipped_percent", None)
            bursts = getattr(snapshot, "sync_bursts", None)
            clip_warning = compact and clipped is not None and clipped >= 1
            counts = "Sync: %s | Voice frames %s" % ("locked" if sync else "searching", field("frames"))
            if clip_warning:
                details.append("ADC clip %.2f%% - g lowers gain" % clipped)
            if compact:
                details.append("Sync bursts %s | CRC %s" % (field("sync_bursts"), field("crc_errors"))
                               if bursts is not None else counts)
            else:
                details.append(counts + " | CRC errors " + field("crc_errors"))
            if sync:
                if not compact:
                    details.append("MCC %s | MNC %s | colour %s" % (
                        field("mcc"), field("mnc"), field("colour_code")))
                slots = getattr(snapshot, "slot_encryption", (None,) * 4)
                details.append("Air encryption: " + " ".join(
                    "%d:%s" % (index + 1, "Y" if value is True else "N" if value is False else "?")
                    for index, value in enumerate(slots)))
                encrypted = getattr(snapshot, "encrypted", None)
                details.append("Audio slot %s | encryption: %s" % (field("slot"),
                    "indicated - voice unavailable" if encrypted is True else
                    "clear" if encrypted is False else "unknown"))
                if compact:
                    details.append("MCC %s MNC %s CC %s | CRC %s" % (
                        field("mcc"), field("mnc"), field("colour_code"), field("crc_errors")))
                else:
                    details.append("Air encryption: Y indicated / N not indicated / ? unknown")
            offset = getattr(snapshot, "frequency_error_hz", None) if sync else None
            details.append("FLL offset: %s" % ("%+.0f Hz" % offset if offset is not None else "-- (needs sync)"))
            if bursts is not None and not compact:
                details[-1] += " | Sync bursts %d" % bursts
            if compact and bursts is not None:
                details.append("Voice frames %s" % field("frames"))
            if clipped is not None and not clip_warning:
                details.append("ADC clip: %.2f%%%s" % (clipped,
                    " - lower gain with g" if clipped >= 1 else " | g/G gain"))
            if any(getattr(snapshot, name, None) is not None for name in tetra.SIGNALLING_COUNTERS):
                labels = ("SIG %s SYS %s RES %s ALLOC %s" if compact else
                          "Signalling blocks %s | SYSINFO %s | RESOURCE %s | Allocations %s")
                details.append(labels % tuple(field(name) for name in tetra.SIGNALLING_COUNTERS))
            downlink = getattr(snapshot, "sysinfo_downlink_hz", None) if sync else None
            if downlink is not None:
                details.append("SYSINFO downlink: %.5f MHz" % (downlink / 1e6))
            if not sync:
                details.append("Check downlink, --ppm and antenna; 3 shows spectrum.")
        elif connected and decoder_error:
            details.append("Resolve the error; press 8 to retry.")
        details.append("Clear voice only; no trunk following.")
        row = y + 1 + len(status_lines)
        for line in wrap_lines(details, width):
            if row >= y + h - 1:
                break
            self.scr.put(x + 1, row, line, theme.DIM, maxw=width)
            row += 1
        self.scr.put(x + 1, y + h - 1, "f tune  -/+ volume  m mute  3 live", theme.DIM, maxw=width)

    # ------------------------------------------------------------ drawing
    def _draw_size_warning(self):
        if self.scr.w >= 40 and self.scr.h >= 12:
            return False
        self.scr.put(0, 0, "SPECTRUMHOG", theme.TITLE, bold=True)
        self.scr.put(0, 2, "Resize to at least 40x12", theme.TEXT)
        self.scr.put(0, 4, "q quit", theme.DIM)
        self.scr.flush()
        return True

    def _range(self, data: Optional[np.ndarray], peak: Optional[np.ndarray] = None):
        if not self.auto_range or data is None or len(data) == 0:
            return self.lo_db, self.hi_db
        finite = data[np.isfinite(data)]
        if len(finite) == 0:
            return self.lo_db, self.hi_db
        floor = float(np.percentile(finite, 8))
        top = float(finite.max())
        if peak is not None:
            held = peak[np.isfinite(peak)]
            if len(held):
                # The peak-hold line is part of the picture: off the top of
                # the plot it would sit in the label row.
                top = max(top, float(held.max()))
        lo = floor - 6.0
        hi = max(top + 8.0, lo + 30.0)
        # smooth so the plot does not jump; snap after a band or mode change
        if self._range_snap > 0:
            self._range_snap -= 1
            self.lo_db, self.hi_db = lo, hi
        else:
            # Easing must not lag the data: a burst above the eased ceiling
            # clipped at the top row for several frames, which hid its level.
            self.lo_db = min(0.85 * self.lo_db + 0.15 * lo, floor - 1.0)
            self.hi_db = max(0.85 * self.hi_db + 0.15 * hi, top + 1.0)
        return self.lo_db, self.hi_db

    def draw(self):
        if self.resized:
            # Consume the request just before drawing, including a SIGWINCH
            # delivered while waiting for input. A later signal stays pending
            # for the next frame instead of being erased after flush().
            self.resized = False
            self.scr.resize()
        scr, s = self.scr, self.state
        scr.clear()
        self._plot = None
        self._aircraft_targets = []
        self._aircraft_table = None
        self._aircraft_timeline = None
        if s.mode != "ADSB" and self._aircraft_history.oldest_at is not None:
            self._aircraft_history.observe(None, available=False)
        if self._draw_size_warning():
            if s.mode == "ADSB":
                now = time.monotonic()
                receiver, label, receiver_expires_at = self._aircraft_reference(now)
                with self.lock:
                    snapshot = s.aircraft_snapshot
                    available = s.connected and not s.paused and not s.aircraft_error and not s.aircraft_listen
                self._aircraft_history.observe(snapshot, now=now, receiver=receiver, receiver_label=label,
                                               receiver_expires_at=receiver_expires_at,
                                               available=available and aircraft_view.source_is_fresh(snapshot, now))
            return
        with self.lock:
            profile, gain_values, radio_caps = s.profile, s.gain_values, s.radio_caps
            mode, band = s.mode, s.band
            pano, pano_peak = s.pano, s.pano_peak
            live, live_peak = s.live, s.live_peak
            pano_f0, pano_f1, live_f0, live_f1 = s.pano_f0, s.pano_f1, s.live_f0, s.live_f1
            pano_rows, live_rows = s.pano_rows, s.live_rows
            wf_row, s.wf_acc = s.wf_acc, None
            wf_acquired_at = s.wf_acquired_at
            pano_measurement, live_measurement = s.pano_measurement, s.live_measurement
            aps = list(s.aps)
            devices = {key: dict(device) for key, device in s.ble_devices.items()}
            err, survey_time = s.error, s.survey_time
            last_capture = s.last_capture
            ble_channel, ble_hop = s.ble_channel, s.ble_hop
            centre, paused, gain = s.centre_mhz, s.paused, s.gain
            vtx_gain = s.vtx_gain
            fm_status, fm_seeking = s.fm_status, s.fm_seeking
            fm_scan_position, fm_scan_total = s.fm_scan_position, s.fm_scan_total
            fm_volume, fm_muted, fm_snr = s.fm_volume, s.fm_muted, s.fm_snr_db
            squelch_db, squelch_open = s.voice_squelch_db, s.voice_squelch_open
            aircraft_snapshot, aircraft_status = s.aircraft_snapshot, s.aircraft_status
            aircraft_error = s.aircraft_error
            aircraft_receiver = s.aircraft_receiver
            aircraft_listen, aircraft_comms = s.aircraft_listen, s.aircraft_comms_mhz
            aircraft_scan = s.aircraft_scan
            tetra_snapshot = getattr(s, "tetra_snapshot", None)
            tetra_status, tetra_error = getattr(s, "tetra_status", ""), getattr(s, "tetra_error", "")
            peak_hold, connected = s.peak_hold, s.connected
            device, fw = s.device, s.fw
            rate, nfft, navg = s.rate, s.nfft, s.navg
            continuous, bandwidth = s.continuous, s.bandwidth
            bytes_per_s, temperature = s.bytes_per_s, s.temperature
            sweeps_per_s, frames_per_s, ble_packets = s.sweeps_per_s, s.frames_per_s, s.ble_packets
        if survey_time and survey_time != getattr(self, "_seen_survey", 0.0):
            self._seen_survey = survey_time
            self.say("survey: %d networks" % len(aps))
        if self.overlay is not None and self.overlay_kind == "airband" and mode != "ADSB":
            # The engine left aircraft mode (a queued command or a fault);
            # the panel must not claim a listen that is no longer running.
            self.overlay = None
            self.overlay_kind = ""
        if mode in ("PANO", "WIFI"):
            spec, sf0, sf1, gen = pano, pano_f0, pano_f1, pano_rows
            measurement = pano_measurement
        elif mode in ("LIVE", *AUDIO_MODES):
            spec, sf0, sf1, gen = live, live_f0, live_f1, live_rows
            measurement = live_measurement
        else:
            spec = None
        waiting = ""
        if spec is not None and not self._measurement_applies(
                measurement, mode, band, centre, gain, bandwidth, rate, nfft, navg, continuous):
            spec = None
            if mode in ("PANO", "WIFI"):
                pano = pano_peak = None
            else:
                live = live_peak = None
            wf_row = None
            waiting = "settings changed; Space resumes acquisition" if paused else "waiting for a spectrum with the new settings..."
        if spec is not None:
            kind = "pano" if mode in ("PANO", "WIFI") else mode.lower() if mode in AUDIO_MODES else ("cont" if continuous else "snap")
            self._update_measure(spec, sf0, sf1, aps, gen, kind, measurement)
        else:
            self.signals = []
            self.channels = []
            self._visible_meas_key = None
        if connected and err and err != getattr(self, "_seen_err", ""):
            self._seen_err = err
            self.say(err, 3.5)
        elif not err:
            self._seen_err = ""
        if last_capture and last_capture != getattr(self, "_seen_capture", ""):
            self._seen_capture = last_capture
            self.say("saved %s" % os.path.basename(last_capture), 3.0)
        mode_items = [("1", "2.4G"), ("2", "5G"), ("3", "LIVE"), ("4", "BLE"), ("5", "WIFI"), ("6", "VTX"), ("i", "Radio")]
        if profile.key == "aiov2":
            mode_items = [("1", "FM"), ("2", "Band"), ("3", "LIVE"), ("4", "FM audio"), ("5", "NFM"), ("6", "AM"), ("7", "Aircraft"), ("8", "TETRA"), ("i", "Radio")]
        cursor_txt = widgets.fmt_mhz(centre, max(1, profile.frequency_digits))
        if mode in ("PANO", "WIFI") and not (pano_f0 <= centre <= pano_f1):
            cursor_txt += " off"
        widgets.draw_menu_bar(scr, 0, mode_items, right=cursor_txt, right_fg=theme.VALUE,
                              tail_items=(("h", "Help"), ("q", "Quit")))
        title = {"PANO": "%s PANORAMA" % profile.bands[band]["name"], "LIVE": "LIVE %s" % widgets.fmt_mhz(centre, max(1, profile.frequency_digits)),
                 "BLE": "BLE ADVERTISING CATCHER", "WIFI": "WI-FI SURVEY", "VTX": "ANALOG VIDEO", "ADSB": "ADS-B 1090 MHz",
                 "TETRA": "TETRA %s" % widgets.fmt_mhz(centre, profile.frequency_digits),
                 "FM": "FM AUDIO %s" % widgets.fmt_mhz(centre, profile.frequency_digits)}.get(mode, mode)
        if mode in VOICE_MODES:
            title = "%s VOICE %s" % (mode, widgets.fmt_mhz(centre, profile.frequency_digits))
        if mode == "ADSB" and aircraft_listen:
            title += "  LISTEN %s AM" % airband_text(aircraft_comms) + ("  SCAN" if aircraft_scan else "")
        right = "PAUSED" if paused else ("AGC" if gain is None else "gain %d" % gain)
        if not paused and gain is not None and 0 <= gain < len(gain_values):
            right = "gain %.1f dB" % (gain_values[gain] / 10)
        if "HF_DIRECT" in radio_caps and mode == "LIVE" and centre < 28.8 and not paused:
            right = "HF direct"
        if mode == "VTX" and not paused:
            right = "video gain %s" % ("--" if vtx_gain is None else vtx_gain)
        if (mode in (*AUDIO_MODES, "TETRA") or mode == "ADSB" and aircraft_listen) and not paused:
            right = "MUTED" if fm_muted else "volume %d%%" % round(fm_volume * 100)
        if peak_hold and not paused and mode not in ("VTX", "ADSB", "TETRA", *AUDIO_MODES):
            right += "  peak"
        if self.signals and mode in ("PANO", "LIVE", "WIFI"):
            right += "  %d sig" % len(self.signals)
        scr.box(0, 1, scr.w, scr.h - 3, theme.BORDER, None, theme.DOUBLE, "SPECTRUMHOG  " + title, theme.TITLE, title_right=right)
        ix, iy, iw, ih = 1, 2, scr.w - 2, scr.h - 5
        if mode == "BLE":
            self._wf_pending = None
            self._wf_pending_time = None
            self._draw_ble(ix, iy, iw, ih, devices, ble_channel, ble_packets, ble_hop, gain)
        elif mode == "ADSB":
            self._wf_pending = None
            self._wf_pending_time = None
            self._draw_aircraft(ix, iy, iw, ih, aircraft_snapshot, aircraft_status, paused, connected, err,
                                aircraft_error, aircraft_receiver, listening=aircraft_listen,
                                comms_mhz=aircraft_comms, scanning=aircraft_scan)
        elif mode == "TETRA":
            self._wf_pending = None
            self._wf_pending_time = None
            self._draw_tetra(ix, iy, iw, ih, tetra_snapshot, tetra_status, paused, connected, err,
                             tetra_error)
        elif mode == "VTX":
            self._wf_pending = None
            self._wf_pending_time = None
            if self.overlay is None or self.overlay_kind != "vtx":
                scr.put(ix + 2, iy + 2, "Analog video owns the receiver; spectrum resumes on close.",
                        theme.DIM, maxw=iw - 4)
        else:
            acquisition = (gain, bandwidth)
            if mode == "LIVE":
                actual = continuous_params(rate, nfft) if continuous else (rate, nfft, navg)
                acquisition += (centre, continuous, *actual)
            elif mode in AUDIO_MODES:
                acquisition += (centre, False, 0, nfft, navg)
                if not connected:
                    status = err or "connecting..."
                else:
                    status = "PAUSED" if paused else fm_status or "Starting %s audio..." % mode
                    if mode in VOICE_MODES:
                        status = "SQL %g dB %s | %s" % (squelch_db, "OPEN" if squelch_open else "closed", status)
                    if fm_seeking:
                        progress = "Seeking %d/%d" % (fm_scan_position, fm_scan_total)
                        if status != progress:
                            status = "%s - %s" % (progress, status)
                    elif fm_snr is not None:
                        status += " | estimated SNR %.1f dB" % fm_snr
                # Compact audio has no plot; use its spare rows for status so
                # squelch and seek prefixes do not hide playback errors.
                status_lines = wrap_lines([status], iw - 2) if ih < 10 else [status]
                status_lines = status_lines[:max(1, ih - 2)]
                for offset, line in enumerate(status_lines):
                    scr.put(ix + 1, iy + offset, line, theme.YELLOW if fm_seeking else theme.CYAN, maxw=iw - 2)
                iy, ih = iy + len(status_lines), ih - len(status_lines)
            if mode not in AUDIO_MODES or ih >= 9:
                self._draw_spectrum_area(ix, iy, iw, ih, mode, band, pano, pano_peak, live, live_peak,
                                         pano_f0, pano_f1, live_f0, live_f1, wf_row, aps,
                                         centre, peak_hold, connected, err, acquisition, wf_acquired_at, waiting,
                                         row_current=(spec is not None and measurement is not None and
                                                      wf_acquired_at == measurement.acquired_at))
            else:
                controls = ",/. squelch  -/+ volume  m mute" if mode in VOICE_MODES else "j/k seek  Esc stop  -/+ volume  m mute"
                scr.put(ix + 1, iy + 1, controls, theme.DIM, maxw=iw - 2)
        # status + key bars. Trailing fields are dropped by the bar when the line is short.
        left = "%s │ %s" % (device or "no device", fw) if connected else (err or "connecting...")
        # Each mode reports the measurement it is actually taking. A survey is
        # not a packet count, and the catcher is not the live FFT.
        if mode == "PANO":
            rates = "%.1f sweeps/s" % sweeps_per_s
            plan = profile.bands[band]
            extra = " │ step %d MHz %d-pt x%d" % (plan["centres"][2], plan["nfft"], plan["navg"])
        elif mode == "LIVE":
            rates = "%.0f fps" % frames_per_s
            if continuous:
                rate, nfft, navg = continuous_params(rate, nfft)   # what the engine really runs
            extra = " │ %g MS/s %d-pt x%d%s" % (profile.rates[rate] / 1_000_000, nfft, navg, " cont" if continuous else "")
        elif mode == "BLE":
            rates = "%d pkts" % ble_packets
            extra = " │ ch %d %s" % (ble_channel, "hop" if ble_hop else "lock")
        elif mode == "VTX":
            rates = "analog video"
            extra = " │ 20 MS/s grayscale"
        elif mode in AUDIO_MODES:
            rates = "48 kHz mono"
            extra = " │ 2.4 MS/s %s" % mode
        elif mode == "ADSB":
            rates = "Mode S / ADS-B"
            extra = " │ 2.4 MS/s readsb"
            if aircraft_listen:
                rates, extra = "airband AM", " │ 2.4 MS/s 48 kHz mono"
        elif mode == "TETRA":
            rates = "TETRA downlink"
            extra = " │ 2.4 MS/s single carrier"
        else:
            rates = "survey"
            extra = ""
        extra += " │ bw %s" % ("wide" if mode == "VTX" or not bandwidth else "%d MHz" % bandwidth)
        rightbar = "%s%s │ %.0f kB/s │ %s │ ui %.0f fps" % (rates, extra, bytes_per_s / 1000.0,
                                                           "%.1f°C" % temperature if temperature is not None else "--°C", self.fps)
        widgets.draw_status_bar(scr, scr.h - 2, left, rightbar)
        if mode == "BLE":
            keys = [("←→", "chan"), ("t", "hop"), ("f", "mhz"), ("g/G", "gain"), ("a", "agc"), ("p", "peak"),
                    ("x", "clr"), ("c", "cap"), ("l", "log")]
        elif mode == "VTX":
            keys = [("s", "scan/stop"), ("n", "next"), ("d", "dwell"), ("←→", "channel"),
                    ("↑↓", "MHz"), ("f", "tune"), ("g/G", "gain"), ("Space", "pause"), ("Esc", "close")]
        else:
            keys = [("←→", "tune"), ("f", "mhz"), ("s", "sig"), ("S", "scan"), ("o", "ch"), ("Pg", "±20"), ("g/G", "gain"), ("a", "agc"),
                    ("b", "bw"), ("r", "rate"), ("n", "fft"), ("t", "cont"), ("p", "peak"), ("x", "clr"), ("c", "cap"),
                    ("W", "list"), ("l", "log")]
        if mode == "FM":
            keys = [("j/k", "seek"), ("Esc", "stop"), ("-/+", "vol"), ("m", "mute"), ("←→", "100kHz"),
                    ("f", "MHz"), ("g/G", "gain"), ("Space", "pause"), ("3", "live")]
        elif mode in VOICE_MODES:
            keys = [("-/+", "vol"), (",/.", "sql"), ("m", "mute"), ("←→", "6.25kHz"),
                    ("f", "MHz"), ("g/G", "gain"), ("Space", "pause"), ("3", "live")]
        elif mode == "TETRA":
            keys = [("-/+", "vol"), ("m", "mute"), ("←→", "6.25kHz"), ("f", "MHz"),
                    ("g/G", "gain"), ("Space", "pause"), ("8", "retry"), ("3", "live")]
        elif mode == "ADSB" and self.overlay is not None and self.overlay_kind == "airband":
            keys = [("s", "scan"), ("n", "lockout"), ("N", "next"), ("d", "wait"), ("←→", "25kHz"), ("↑↓", "8.33kHz"), ("Pg", "±1MHz"), ("f", "MHz"),
                    ("-/+", "vol"), ("m", "mute"), (",/.", "sql"), ("g/G", "gain"), ("Space", "pause"), ("Esc", "1090")]
        elif mode == "ADSB":
            keys = [("Up/Dn", "select"), ("Enter", "info"), ("3", "live"), ("L", "listen"), ("m", "map"), ("[ ]", "rewind"),
                    ("g/G", "gain"), ("s", "sort"), ("f", "filter"), ("a", "agc"), ("Space", "pause"), ("c", "cap"), ("l", "log")]
            if self._aircraft_map_mode:
                keys[4] = ("m", "list")
            if self._aircraft_map_mode and scr.w < 74:
                # The compact map footer holds sort/filter state. Keep its
                # range and label controls discoverable in the key bar.
                keys = [("-/+", "range"), ("w", "labels"), keys[1], keys[0], *keys[2:]]
        elif profile.key == "aiov2":
            keys = [("←→", "10kHz"), ("f", "MHz"), ("s", "sig"), ("g/G", "gain"), ("a", "agc"),
                    ("r", "rate"), ("n", "fft"), ("v", "avg"), ("p", "peak"), ("x", "clr"), ("c", "cap"), ("l", "log")]
        if mode in ("PANO", "LIVE", "WIFI") or (mode in AUDIO_MODES and ih >= 9):
            keys.insert(0, ("V", "flat" if self.spectrum_style == "isometric" else "iso"))
        widgets.draw_menu_bar(scr, scr.h - 1, keys, theme.MENU_BG, theme.MENU_FG, theme.CYAN)
        if self.tune_entry is not None:
            t = " tune %s_ MHz " % self.tune_entry
            scr.put(max(2, scr.w - 2 - len(t)), 2, t, theme.BLACK, theme.YELLOW, True, maxw=scr.w - 4)
        elif self.toast and time.monotonic() < self.toast_until:
            # A long message is cut inside the frame, not drawn over its border.
            t = " %s " % self.toast
            scr.put(max(2, scr.w - 2 - len(t)), 2, t, theme.BLACK, theme.YELLOW, True, maxw=scr.w - 4)
        if self.overlay:
            if self.overlay_kind == "help" and (self._help_width != scr.w or self._help_mode != mode):
                # Two columns were chosen for the width at opening time; a
                # narrower terminal clipped the right column.
                self._refresh_help_overlay()
            elif self.overlay_kind == "radio":
                self.overlay.width = min(scr.w - 4, 66)
                self.overlay.lines = self._radio_lines()
            elif self.overlay_kind == "survey":
                self.overlay.width = min(scr.w - 4, 66)
                self.overlay.lines = self._survey_lines()
            elif self.overlay_kind == "log":
                self._refresh_log_overlay()
            elif self.overlay_kind == "aps":
                self._refresh_ap_overlay()
            elif self.overlay_kind == "capture":
                self.overlay.lines = self._capture_lines()
            elif self.overlay_kind == "channels":
                self._refresh_channel_overlay()
            elif self.overlay_kind == "signals":
                self._refresh_signal_overlay()
            elif self.overlay_kind == "signal_info":
                self._refresh_signal_info()
            elif self.overlay_kind == "vtx":
                self._refresh_vtx_overlay()
            elif self.overlay_kind == "airband":
                self._refresh_airband_overlay()
            elif self.overlay_kind == "aircraft":
                self._refresh_aircraft_overlay()
            self.overlay.draw(scr)
        scr.flush()

    def _draw_spectrum_area(self, x, y, w, h, mode, band, pano, pano_peak, live, live_peak,
                            pano_f0, pano_f1, live_f0, live_f1, wf_row, aps,
                            centre, peak_hold, connected, err, acquisition, acquired_at=None, waiting="",
                            row_current=False):
        scr = self.scr
        if mode in ("PANO", "WIFI"):
            data, peak, f0, f1 = pano, pano_peak, pano_f0, pano_f1
        else:
            data, peak, f0, f1 = live, live_peak, live_f0, live_f1
        cursor = centre
        isometric = self.spectrum_style == "isometric"
        spec_h = max(6, int(h * 0.48))
        if h >= 16:
            spec_h = min(spec_h, h - 6)
        wf_y = y + spec_h + 1
        wf_h = h - spec_h - 1
        plot_w = w - 6
        self._plot = None if isometric else (x + 6, y, plot_w, h, f0, f1)
        kind = "PANO" if mode in ("PANO", "WIFI") else mode
        wf_key = (kind, band if kind == "PANO" else "", round(f0, 6), round(f1, 6), plot_w, acquisition)
        if self.wf_mode != wf_key:
            if self.wf.width != plot_w:
                self.wf.resize(plot_w)
            else:
                self.wf.clear()
            self._wf_pending = None
            self._wf_pending_time = None
            self._range_snap = 3
            self.wf_mode = wf_key
            if not row_current:
                # Keep a first row only when its acquisition metadata matches
                # the validated spectrum. Unattributed buffers may be stale.
                wf_row = None
        now = time.monotonic()
        if wf_row is not None:
            # Pace the waterfall at about five rows per second. The engine has
            # already max-held everything since the previous frame, so a burst
            # between draws is not dropped on the way to this slower pace.
            r = widgets.resample_max(np.asarray(wf_row, dtype=float), plot_w)
            self._wf_pending = r if self._wf_pending is None or len(self._wf_pending) != len(r) else np.fmax(self._wf_pending, r)
            self._wf_pending_time = now if acquired_at is None else acquired_at
        if self._wf_pending is not None and now - self._wf_last >= WF_ROW_S:
            self.wf.push(self._wf_pending, timestamp=self._wf_pending_time)
            self._wf_pending = None
            self._wf_pending_time = None
            self._wf_last = now
        readout = ""
        if data is None:
            msg = waiting or ("waiting for the radio..." if connected else (err or "connecting to the radio..."))
            message_y, message_h = (y + 1, h - 1) if isometric else (y, spec_h)
            lines = wrap_lines([msg], w - 2)[:message_h]
            top = message_y + (message_h - len(lines)) // 2
            for offset, line in enumerate(lines):
                scr.put(x + max(1, (w - len(line)) // 2), top + offset, line, theme.DIM, maxw=w - 2)
            lo, hi = self.lo_db, self.hi_db
        else:
            cols = widgets.resample_max(data, plot_w)
            pk = widgets.resample_max(peak, plot_w) if peak is not None and peak_hold else None
            lo, hi = self._range(cols, pk)
            markers = []
            carrier_markers = []
            if self.show_labels:
                carrier_markers = [(p.hint.label, p.mhz, theme.ORANGE)
                                   for p in self.signals if p.hint is not None]
                if f0 < 3000:
                    for ch, mhz in WIFI24.items():
                        if ch in (1, 6, 11, 13):
                            markers.append(("ch%d" % ch, mhz, theme.BLUE))
                    for ch, mhz in BLE_ADV.items():
                        markers.append(("ble%d" % ch, mhz, theme.PURPLE))
                # Strongest in this span, not the strongest anywhere. A loud
                # 2.4 GHz list used to crowd out every 5 GHz name.
                in_view = [a for a in aps if f0 <= a[1] <= f1]
                for a in in_view[:max(8, plot_w // 6)]:
                    rssi = "%d" % a[2]
                    name = a[4][:max(0, 12 - len(rssi) - 1)]
                    markers.append(("%s %s" % (name, rssi) if name else rssi, a[1], _BW_COLOR.get(a[3], theme.LIME)))
            if isometric:
                self._plot = spectrum_view.draw_isometric(
                    scr, x, y + 1, w, h - 1, cols, self.wf, lo, hi, f0, f1,
                    cursor_mhz=cursor, peak=pk, markers=[*carrier_markers, *markers],
                    frequency_digits=self.state.profile.frequency_digits, now=now)
            else:
                widgets.draw_spectrum(scr, x, y, w, spec_h, cols, lo, hi, f0, f1, pk, cursor, markers,
                                      marks=[p.mhz for p in self.signals[:measure.AXIS_MARKS]],
                                      frequency_digits=self.state.profile.frequency_digits,
                                      priority_markers=carrier_markers)
            if f1 > f0 and plot_w > 1 and f0 <= cursor <= f1:
                i = max(0, min(plot_w - 1, int((cursor - f0) / (f1 - f0) * (plot_w - 1))))
                if np.isfinite(cols[i]):
                    readout = "%s %+.0f dB" % (widgets.fmt_mhz(cursor, max(1, self.state.profile.frequency_digits)), cols[i])
                    if pk is not None and np.isfinite(pk[i]):
                        readout += "  pk %+.0f" % pk[i]
            elif f1 > f0 and not (f0 <= cursor <= f1):
                readout = "%s outside" % widgets.fmt_mhz(cursor, max(1, self.state.profile.frequency_digits))
        if isometric:
            label = " ISOMETRIC | %s | V flat " % mode
            scr.put(x, y, label, theme.TITLE, bold=True, maxw=w)
            if readout and len(label) + len(readout) + 2 <= w:
                scr.put(x + w - len(readout) - 1, y, readout, theme.VALUE)
            return
        # waterfall separator: span on the left, level at the cursor on the right
        scr.hline(x, wf_y - 1, w, theme.DOUBLE["h"], theme.BORDER)
        scr.cell(x - 1, wf_y - 1, theme.DOUBLE["lt"], theme.BORDER, None, True)
        scr.cell(x + w, wf_y - 1, theme.DOUBLE["rt"], theme.BORDER, None, True)
        label = " WATERFALL  %s " % ("%g-%g MHz" % (f0, f1) if data is not None else "")
        scr.put(x + 2, wf_y - 1, label, theme.TITLE, None, True, maxw=w - 2)
        if readout and x + 2 + len(label) + 2 < x + w - len(readout) - 1:
            scr.put(x + w - len(readout) - 1, wf_y - 1, readout, theme.VALUE, None, True)
        self._draw_bw_key(x, wf_y - 1, w, label, readout)
        if wf_h > 0:
            self.wf.draw(scr, x + 6, wf_y, plot_w, wf_h, lo, hi)
            # Ages are the rows on screen. An empty waterfall does not claim
            # to be several seconds deep.
            filled = min(wf_h, (self.wf.count + 1) // 2)
            if self.wf.count:
                newest_age = self.wf.age_at(0, now)
                scr.put(x, wf_y, "now" if newest_age < 1 else "%ds" % round(newest_age), theme.DIM, maxw=5)

                def age_at(line):
                    row = min(self.wf.count - 1, 2 * line + 1)
                    return max(1, round(self.wf.age_at(row, now)))

                if filled >= 2:
                    scr.put(x, wf_y + filled - 1, "%ds" % age_at(filled - 1), theme.DIM, maxw=5)
                    mid = filled // 2
                    if filled >= 6 and 1 < mid < filled - 1:
                        scr.put(x, wf_y + mid, "%ds" % age_at(mid), theme.DIM, maxw=5)

    def _near_ap(self, mhz: float, aps) -> str:
        """Strongest surveyed network whose channel covers this frequency."""
        best = None
        best_rssi = None
        for ap in aps:
            try:
                amhz, rssi, width = float(ap[1]), float(ap[2]), float(ap[3])
                name = str(ap[4] or ap[0])
            except (TypeError, ValueError, IndexError):
                continue
            if abs(amhz - mhz) > max(10.0, width / 2.0):
                continue
            if best is None or rssi > best_rssi:
                best, best_rssi = name, rssi
        if not best:
            return ""
        return clean_text(best, 16)

    def _update_measure(self, db, f0, f1, aps, generation, kind, measurement):
        """Detect visible peaks once; acquisition owns floor and occupancy."""
        self._visible_meas_key = measurement.key if measurement is not None else None
        if db is None or len(db) < 5 or not (f1 > f0):
            self.signals = []
            self.channels = []
            return
        key = measurement.key if measurement is not None else (float(f0), float(f1), kind)
        new_frame = generation != self._meas_gen or key != self._meas_key
        ap_key = tuple(aps)
        if not new_frame:
            # BLE clears the visible lists, but returning to a paused spectrum
            # must restore them without counting the same sweep a second time.
            sigs, chans = self._meas_results
            if ap_key != self._meas_aps:
                sigs = [replace(p, near=self._near_ap(p.mhz, aps)) for p in sigs]
            self.signals, self.channels = sigs, chans
            self._meas_results = (sigs, chans)
            self._meas_aps = ap_key
            return
        self._meas_gen, self._meas_key, self._meas_aps = generation, key, ap_key
        n = len(db)
        # A wide live window has the analog passband rolling off towards its
        # edges; those bins would drag the floor below the real noise level.
        sample = db[n // 4:n - n // 4] if kind != "pano" and f1 - f0 > 40 else db
        floor = measurement.floor_db if measurement is not None else measure.noise_floor_db(sample)
        # RTL views contain narrow voice/data channels. A Wi-Fi-sized median
        # window would erase them before the signal list sees the peaks.
        smooth = 3 * (f1 - f0) / n if self.state.profile.key == "aiov2" and n else measure.SMOOTH_MHZ
        peaks = measure.find_peaks(db, f0, f1, floor_db=floor, smooth_mhz=smooth)
        self.signals = [replace(p, near=self._near_ap(p.mhz, aps),
                                hint=carriers.classify_peak(p, bin_mhz=(f1 - f0) / n, f0=f0, f1=f1))
                        for p in peaks]
        chans = list(measurement.channels) if measurement is not None else measure.channel_powers(
            db, f0, f1, measure.band_channels(f0, f1), floor_db=floor)
        self.channels = chans
        self._meas_results = (self.signals, self.channels)

    def _draw_bw_key(self, x, y, w, label, readout):
        """20/40/80/160 colour key, centred in whatever the separator has spare."""
        if not self.show_labels or self.state.profile.key == "aiov2":
            return
        parts = (("20", theme.LIME), ("40", theme.YELLOW), ("80", theme.ORANGE), ("160", theme.PINK))
        prefix = "bw "
        legend_w = len(prefix) + sum(len(t) for t, _ in parts) + len(parts) - 1
        left = x + 2 + len(label)
        right = x + w - (len(readout) + 1 if readout else 0)
        if right - left < legend_w + 4:
            return
        lx = left + (right - left - legend_w) // 2
        self.scr.put(lx, y, prefix, theme.DIM, None, False)
        lx += len(prefix)
        for i, (text, color) in enumerate(parts):
            chunk = text if i == len(parts) - 1 else text + " "
            self.scr.put(lx, y, chunk, color, None, True)
            lx += len(chunk)

    def _draw_ble(self, x, y, w, h, devices, channel, packets, hop, gain):
        scr = self.scr
        rows = sorted(devices.values(), key=lambda d: -d.get("rssi", -99))
        wide = w >= 96
        counted = w >= 52
        if wide:
            hdr = "%-17s %-12s %6s %5s %4s  %-10s %s" % ("ADDRESS", "PDU", "dBFS", "N", "CRC", "VENDOR", "NAME")
        elif counted:
            hdr = "%-17s %6s %5s %s" % ("ADDRESS", "dBFS", "N", "NAME")
        else:
            hdr = "%-17s %6s %s" % ("ADDRESS", "dBFS", "NAME")
        scr.put(x + 1, y, hdr, theme.LABEL, None, True, maxw=w - 2)
        scr.hline(x + 1, y + 1, w - 2, "─", theme.GRID)
        now = time.time()
        for i, d in enumerate(rows[: h - 4]):
            age = now - d.get("last", now)
            fg = theme.WHITE if age < 2 else theme.TEXT if age < 10 else theme.DIM
            # Names are one cell wide, same rule as survey SSIDs, or a wide
            # glyph shifts the level bar. The bar needs a wide row; on a short
            # one it would land on top of the RSSI.
            vendor = clean_text(d.get("vendor", ""), 10)
            name = clean_text(d.get("name", ""), 24)
            if wide:
                line = "%-17s %-12s %6.1f %5d %4d  %-10s %s" % (d["addr"], d.get("type", ""), d.get("rssi", 0), d.get("count", 0),
                                                               d.get("crc_ok", 0), vendor, name)
            elif counted:
                line = "%-17s %6.1f %5d %s" % (d["addr"], d.get("rssi", 0), d.get("count", 0), name)
            else:
                line = "%-17s %6.1f %s" % (d["addr"], d.get("rssi", 0), name)
            scr.put(x + 1, y + 2 + i, line, fg, None, maxw=(w - 12) if wide else (w - 2))
            if wide:
                bar = "█" * max(0, min(8, int((d.get("rssi", -90) + 90) / 6)))
                scr.put(x + w - 10, y + 2 + i, bar, theme.LIME if age < 2 else theme.DIM)
        if gain is None:
            gain_txt = "gain held at 60 while catching"
        else:
            gain_txt = "gain %d" % gain
        foot = "channel %d (%d MHz, %s)  packets %d  devices %d   %s" % (
            channel, BLE_ADV[channel], "locked" if not hop else "hopping", packets, len(rows), gain_txt)
        scr.put(x + 1, y + h - 1, foot, theme.DIM, None, maxw=w - 2)

    # ------------------------------------------------------------ main loop
    def splash(self):
        scr = self.scr
        scr.clear()
        if self._draw_size_warning():
            return
        logo_h = len(theme.LOGO)
        widgets.draw_logo(scr, max(1, scr.h // 2 - logo_h), small=False)
        sub = "spectrum hog for the uConsole  ·  %s  ·  v%s" % (
            "AIO v2 RTL-SDR" if self.state.profile.key == "aiov2" else "XIAO ESP32-C5 radio", VERSION)
        scr.put((scr.w - len(sub)) // 2, scr.h // 2 + 2, sub, theme.CYAN)
        tip = "connecting to the radio..." if not self.demo else "demo radio, no hardware"
        scr.put((scr.w - len(tip)) // 2, scr.h // 2 + 4, tip, theme.DIM)
        scr.flush(force=True)

    def run(self, frames: Optional[int] = None, dump: Optional[str] = None, fps: float = 12.0, survey: bool = False):
        with ExitStack() as cleanup:
            self._running = True
            cleanup.callback(self._close_gps)
            if self._owned_output is not None:
                cleanup.callback(self._owned_output.close)
            self.engine.start()
            cleanup.callback(self.engine.join, timeout=3.0)
            try:
                if survey:
                    self.engine.post("mode", "WIFI")
                if not self.headless:
                    cleanup.callback(self._restore_tty)
                    self._setup_tty()
                    cleanup.callback(self.scr.leave)
                    self.scr.enter()
                    self.splash()
                    # The logo yields to the first key without eating it.
                    t0 = time.monotonic()
                    while time.monotonic() - t0 < 1.2 and not self.quit:
                        key = self._read_key(0.05)
                        if key is not None:
                            if isinstance(key, tuple) and key[0] == "mouse":
                                self._handle_mouse(*key[1:])
                            else:
                                self.handle_key(key)
                            break
                        if time.monotonic() - t0 >= 0.35:
                            with self.lock:
                                up = self.state.connected
                            if up:
                                break
                period = 1.0 / fps
                next_frame = time.monotonic()
                while not self.quit:
                    if not self.headless:
                        key = self._read_key(max(0.0, next_frame - time.monotonic()))
                        while key is not None and not self.quit:
                            if isinstance(key, tuple) and key[0] == "mouse":
                                self._handle_mouse(*key[1:])
                            else:
                                self.handle_key(key)
                            if not self.quit:
                                key = self._read_key(0)
                        if self.quit:
                            break
                        self._flush_pointer_tune()
                    else:
                        time.sleep(max(0.0, next_frame - time.monotonic()))
                    now = time.monotonic()
                    # The wait ends at the frame deadline, not a whole period
                    # after the previous draw finished, so drawing time does
                    # not lower the frame rate. A frame drawn early for a key,
                    # or more than a period late after a stall, starts a new
                    # cadence instead of a run of catch-up frames.
                    if now - period <= next_frame <= now:
                        next_frame += period
                    else:
                        next_frame = now + period
                    self.fps = 0.9 * self.fps + 0.1 / max(1e-3, now - self._last_frame) if self.fps else fps
                    self._last_frame = now
                    self.draw()
                    self.frame += 1
                    if frames is not None and self.frame >= frames:
                        break
            finally:
                self.engine.post("quit")
                if dump:
                    with open(dump, "w") as f:
                        f.write(self.scr.dump_text())
