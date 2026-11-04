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

from . import airband_view, aircraft, aircraft_alerts, aircraft_audio, aircraft_history, aircraft_map, aircraft_map_data, aircraft_stats, aircraft_view, audiorec, carriers, gps, listen_channels, measure, navigation, power, spectrum_view, theme, ui_controls, video, widgets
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
    # The Linux console sends F1 to F5 with a second bracket.
    "\x1b[[A": "F1", "\x1b[[B": "F2", "\x1b[[C": "F3", "\x1b[[D": "F4", "\x1b[[E": "F5",
}
HELP = [
    ("MODES", theme.OVERLAY_TITLE),
    "  / or F2     feature menu: Spectrum, Wi-Fi, Decoders, Receiver, Display, Session",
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
    "  g / G       gain index down / up (PHY table index)   a  automatic gain",
    "  b           analog bandwidth (0 = widest)   r  sample rate   n  FFT size",
    "  v           averages per spectrum           t  continuous engine (live)",
    ("DISPLAY", theme.OVERLAY_TITLE),
    "  V  flat / isometric spectrum history (keeps the receiver mode)",
    "  p  peak hold   x  clear peaks and waterfall",
    "  w  carrier / Wi-Fi labels on/off    W  network list (Enter tunes)",
    "  [ / ]  dB floor down / up   { / }  dB ceiling   z  auto range",
    "  d  delta marker at the cursor (again on it clears)   D  clear marker",
    ("TOOLS", theme.OVERLAY_TITLE),
    "  i  radio diagnostics (r refresh, l LED)   S  survey settings",
    "  s  signals (Enter tunes, i explains type, 6 video)   o  channels",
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
    "  g / G      gain down / up      a  auto",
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
    "  d / D      delta marker / clear",
    "  z          auto range",
    ("TOOLS", theme.OVERLAY_TITLE),
    "  / or F2    grouped feature menu",
    "  s / o      signals (i info) / channels",
    "  c          capture I/Q     l  log",
    "  i          radio: status and LED",
    "  h / F1     this help       q  quit",
    "  F10/Ctrl-C quit from any panel",
]

_SPECTRUM_NOTES = [
    "Levels are relative dB, not calibrated dBm.",
    "? labels are band, width, grid and shape candidates, not decoded identities.",
    "Spectrum width does not establish voice traffic or a drone.",
    "No matching label does not rule out a protocol.",
]
_C5_NOTES = [
    ("NOTES", theme.OVERLAY_TITLE),
    *_SPECTRUM_NOTES,
    "VTX: grayscale preview, no audio. RF snapshot is measured before streaming.",
    "Channels: occupancy counts spectra above the noise floor + 8 dB.",
    "Signals and channel power need spectrum mode; BLE uses the packet catcher.",
    "Survey: b band, Left/Right channel, d dwell; Enter scans. Key 5 reuses settings.",
    "Stepping channels from both bands selects 2.4 GHz. Radio country limits channels.",
    "Scanning all channels at 1500 ms dwell can take over a minute.",
    "Radio diagnostics briefly stop streams while querying status.",
]
HELP += _C5_NOTES


def help_lines(width: int, aiov2: bool = False):
    """Help body. Two columns when they fit; otherwise the single long form."""
    if aiov2:
        lines = [
            ("AIO V2 / RTL-SDR", theme.OVERLAY_TITLE),
            "/ or F2  feature menu: Spectrum, Audio, Aircraft, Receiver, Display, Session",
            "1  FM panorama   2  next preset   3 / Enter  live",
            "4  FM audio (88-108 MHz, mono; needs aplay)",
            "5  NFM voice   6  AM voice (29.05-1740 MHz)",
            "7  aircraft: 1090 MHz Mode S / ADS-B (needs readsb)",
            "Aircraft: Up/Down select; Enter telemetry; 3/Esc live",
            "Aircraft: s sort; f filter; S statistics; A altitude colours; o coverage",
            "Aircraft: M mute/unmute arrival/departure callouts (needs aplay)",
            "Aircraft: range/bearing uses --receiver-lat/--receiver-lon",
            "Aircraft: GPS auto map; m map/list; -/+ range; w labels",
            "Aircraft: --aircraft-log FILE saves sightings; 7700 and IDENT highlighted",
            "Aircraft: ~ EST <=15s; plane orientation uses ground track",
            "Aircraft: [/] rewind/forward 10s; {/} 60s; \\ live",
            "Aircraft: click tracks/timeline; five-minute RAM history",
            "Aircraft: fixed 1090 MHz / 2.4 MS/s; Space pause",
            "Presets: FM, airband, 2m, 70cm, 863-870 MHz",
            "Spectrum: Left/Right or wheel -/+ 10 kHz",
            "Tab  panorama / live   Space  pause",
            "FM: j/k seek previous/next   Esc stop seek   R RDS station data",
            "Audio: -/+ volume   m mute (all modes need aplay)",
            "Audio: C record/stop to captures/*.wav; voice modes skip closed squelch",
            "FM: Left/Right 100 kHz; NFM/AM: 6.25 kHz",
            "NFM/AM: PgUp/PgDn -/+ 1 MHz",
            "Analog voice: ,/. squelch down/up; 0 dB opens audio",
            "NFM: a CTCSS tone under the speech is shown when detected (no DCS)",
            "Aircraft: L listen airband AM; Esc/L back to 1090 MHz",
            "Airband: one tuner, so ADS-B decoding pauses while listening",
            "Airband: Left/Right 25 kHz; Up/Down 8.33 kHz; PgUp/PgDn 1 MHz",
            "Airband: f MHz; -/+ volume; m mute; ,/. squelch; --airband MHz",
            "Airband: B five-minute voice buffer; [/] replay -/+10s; { oldest; \\ live",
            "Airband: s squelch scan 118-137 MHz; n skips a channel; tuning stops it",
            "Airband: v speech scan/stop (optional WebRTC); s returns to activity scan",
            "Airband: N next without lockout; r clears lockouts; 1-8 recall hits",
            "Airband: p saved channels; R reloads channel configuration",
            "Airband: d cycles scan reply wait (1/3/5/10 seconds; default 3)",
            "Airband: Tab pages through hits; ? shows all listening controls",
            "f  enter MHz (decimals accepted)",
            "Spectrum: PgUp/PgDn -/+ 20 MHz; Home/End edges",
            "Trackball  click or drag the plot to tune",
            "g/G  manual tuner gain down/up   a  automatic gain",
            "Auto gain: hog steps the tuner from the I/Q level on audio and aircraft",
            "streams (title shows auto xx dB); snapshot modes use the hardware AGC",
            "e  voice noise reduction on/off (AM/NFM and airband listening)",
            "AFC: voice channels are tuned digitally onto their carrier; the measured",
            "offsets estimate the receiver's ppm error (i shows it and a ppm value)",
            "r  sample rate   n  FFT size   v  averages",
            "V  flat / isometric spectrum history; receiver mode stays",
            "p  peak hold   x  clear peaks and waterfall",
            "[ / ]  dB floor   { / }  dB ceiling   z  auto range",
            "d  delta marker at the cursor; readout shows the cursor's offset and level",
            "   difference from it; d on the marker or D clears it",
            "w  carrier labels on/off",
            "s  signals: Enter tune, i type evidence",
            "c  capture I/Q (SigMF)",
            "i  radio details   l  log   h  help   q  quit",
            "F10 / Ctrl-C quits from any panel or frequency entry",
            "Startup: --serial SERIAL, --ppm N; --list-devices",
            ("NOTES", theme.OVERLAY_TITLE),
            *_SPECTRUM_NOTES,
            "FM: mono, 50 us de-emphasis; RDS decoded (R); no stereo audio.",
            "AM/NFM: analog voice only; no digital or encrypted speech.",
            "0.1-1740 MHz; HF uses direct sampling below 28.8 MHz.",
            "HF direct sampling bypasses tuner gain.",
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
    return rows + wrap_lines(_C5_NOTES, max(20, width - 10))


def gain_label(gain, gain_values, auto_index=None) -> str:
    """AGC, ``auto 29.7 dB`` or ``gain 29.7 dB``; a bare index without a table."""
    index = gain if gain is not None else auto_index
    if index is None:
        return "AGC"
    value = ("%.1f dB" % (gain_values[index] / 10) if 0 <= index < len(gain_values)
             else "%d" % index)
    return "%s %s" % ("gain" if gain is not None else "auto", value)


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
        self._battery = power.BatteryMonitor()
        self.overlay: Optional[widgets.Overlay] = None
        self.overlay_kind = ""
        self._feature_group = None
        self._feature_context = None
        self._feature_signature = None
        self._feature_catalogue = None
        self._help_width = 0
        self.wf = widgets.Waterfall(10)
        self.spectrum_style = "flat"
        self.wf_mode = ""
        self._wf_meas_key = None  # measurement key the retained waterfall rows belong to
        self._wf_pending = None
        self._wf_pending_time = None
        self._wf_last = 0.0
        self.show_labels = True
        self._reference_mhz = None   # delta marker frequency, or None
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
        self._mode_request = None  # intended input context until this command finishes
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
        self._aircraft_membership = aircraft_alerts.Membership()
        self._aircraft_alerts = aircraft_alerts.Alerts()
        self._aircraft_stats = aircraft_stats.Session()
        self._aircraft_altitude_colours = False
        self._aircraft_coverage = False
        self._aircraft_stats_key = None
        self._aircraft_observed_document = None  # Last document fed to the live trackers
        self.aircraft_log = None  # Optional SightingLog, owned by the CLI
        self._aircraft_audio = aircraft_audio.Player(self.engine.log)
        self._aircraft_history = aircraft_history.History()
        self._aircraft_replay_at = None
        self._aircraft_map_mode = None  # Auto-open once a receiver position arrives.
        self._aircraft_range = 50
        self._aircraft_targets = []
        self._aircraft_table = None  # Last drawn list bounds and row addresses.
        self._aircraft_timeline = None
        self._airband_help = False
        self._airband_saved = False
        self._airband_page = 0
        self._airband_recall = {}  # Keys refer to the channels on the last drawn page.
        self.listen_channels = listen_channels.bundled_channels()
        self.listen_channels_path = None
        self._airband_channels_error = ""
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
            if i == 2 and buf[2:3] == b"[":
                # Linux console function keys: the bracket is not the final
                # byte, or F1 would open nothing and leave an 'A' behind.
                continue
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
        # SIGWINCH marks a pending resize; screen dimensions and pointer
        # targets still describe the old frame until draw() rebuilds them.
        if self.resized or self.scr.w < 40 or self.scr.h < 12:
            return
        if self.overlay is not None and self.tune_entry is None and down:
            wheel = btn & ~0b11100
            if self.overlay_kind == "features" and wheel == 0:
                self.overlay.click(x - 1, y - 1, (self.scr.w, self.scr.h))
                return
            if self.overlay_kind == "airband" and wheel == 0:
                key = self.overlay.click(x - 1, y - 1, (self.scr.w, self.scr.h))
                if key:
                    if key == "p":
                        self._set_airband_saved(self._airband_click_saved)
                        return
                    command = self._airband_click_commands.get(key)
                    if command:
                        self.engine.post(command[0], command[1])
                    else:
                        self.handle_key(key)
                return
            if wheel in (64, 65):
                if self.overlay_kind == "airband":
                    self.handle_key("RIGHT" if wheel == 64 else "LEFT")
                elif self.overlay_kind != "vtx":
                    self.handle_key("UP" if wheel == 64 else "DOWN")
            return
        if self.overlay is not None or self.tune_entry is not None or not down:
            return
        kind = btn & ~0b11100  # drop shift, alt, ctrl
        if self._input_mode() == "ADSB":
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

    def _input_mode(self):
        if self._mode_request is not None:
            mode, done = self._mode_request
            if not done.is_set():
                return mode
            self._mode_request = None
        return self.state.mode

    def _post_mode(self, mode, key=None):
        if mode != "ADSB" and not self._aircraft_audio.cancel(wait=True):
            self.say("Aircraft sound output still closing; retry the mode change")
            return
        # State can still describe the previous view while the receiver stops
        # streaming. Retire this intent by acknowledgement, not by matching a
        # mode value: a queued round trip can end at the already visible mode.
        done = self.engine.post("control", key) if key else self.engine.post("mode", mode)
        self._mode_request = (mode, done)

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
            "Last scan: %s" % (scope or "none"),
        ]
        if connected and not supported:
            lines.append("Single-channel scan needs SURVEYCHAN firmware.")
        return wrap_lines(lines, max(20, min(self.scr.w - 4, 66) - 4))

    def _radio_lines(self):
        with self.lock:
            s = self.state
            connected, device, fw, temperature = s.connected, s.device, s.fw, s.temperature
            caps, status = s.radio_caps, dict(s.radio_status)
            updated, error, led = s.radio_status_time, s.radio_status_error, s.led_on
            profile, gain_values = s.profile, s.gain_values
            ppm = s.freq_correction_ppm
            gain, auto_index, level = s.gain, s.rf_gain_index, s.rf_level_dbfs
            estimate, voters, mode = s.rf_ppm_estimate, s.rf_ppm_channels, s.mode
        if profile.key == "aiov2":
            direct = not connected or "HF_DIRECT" in caps
            if gain is None and auto_index is not None:
                gain_line = "Gain: %s on the %s stream, ADC peak %s" % (
                    gain_label(gain, gain_values, auto_index), "airband" if mode == "ADSB" else mode,
                    "%.1f dBFS" % level if level is not None else "--")
            elif gain is None:
                gain_line = "Gain: hardware AGC; hog steps the tuner on audio and aircraft streams"
            else:
                gain_line = "Gain: %s (manual; a returns to automatic)" % gain_label(gain, gain_values)
            if estimate is None:
                error_line = "Reference error: not measured; voice carriers and FM stations vote while received"
            elif connected and ppm is not None:
                error_line = "Reference error: %+.1f ppm from %d channel%s; --ppm %+d would centre them" % (
                    estimate, voters, "" if voters == 1 else "s", round(ppm + estimate))
            else:
                error_line = "Reference error: %+.1f ppm from %d channel%s" % (
                    estimate, voters, "" if voters == 1 else "s")
            lines = [device if connected else "No radio connected", "Driver: %s" % (fw or "librtlsdr"),
                     "Receiver: 0.1-1740 MHz; " + ("HF direct sampling below 28.8 MHz" if direct else "HF through tuner/upconverter"),
                     "Sample rates: 2.4 / 2.048 / 1.024 MS/s",
                     "Frequency correction: %s" % ("%+d ppm" % ppm if connected and ppm is not None else "-- (receiver not ready)"),
                     error_line,
                     "Tuner gain: %d steps" % len(gain_values), gain_line]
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
            lines += ["Device status pending."]
        else:
            lines += ["Uptime and heap need HOGSTAT firmware."]
        lines += ["LED: %s" % ("unsupported" if "LED" not in caps else "unknown" if led is None else "on" if led else "off"),
                  "Status sampled: %s" % (time.strftime("%H:%M:%S", time.localtime(updated)) if updated else "--")]
        if error:
            lines += [clean_text(error, 100)]
        return wrap_lines(lines, max(20, min(self.scr.w - 4, 66) - 4))

    def _rds_lines(self):
        with self.lock:
            s = self.state
            info, centre, connected, mode = s.fm_rds, s.centre_mhz, s.connected, s.mode
        width = max(20, min(self.scr.w - 4, 72) - 4)
        if mode != "FM":
            return wrap_lines(["RDS is decoded while listening to FM broadcast audio (4)."], width)
        if info is None:
            return wrap_lines(["Waiting for the %s audio stream..." % widgets.fmt_mhz(centre, 1)
                               if connected else "No radio connected."], width)

        def flag(value, yes, no):
            return "--" if value is None else yes if value else no

        lines = ["Station:   %s" % (widgets.fmt_mhz(centre, 1)
                                   + ("  %s" % info.ps if info.ps else "")),
                 "PI code:   %s" % ("--" if info.pi is None else "%04X" % info.pi),
                 "Name:      %s" % (info.ps or (info.ps_partial and info.ps_partial + "  (partial)") or "--"),
                 "Type:      %s" % (info.pty_name + ("  (%s)" % info.ptyn if info.ptyn else "")
                                    if info.pty is not None else "--"),
                 "Traffic:   %s, %s" % (flag(info.tp, "carries traffic programmes", "no traffic programmes"),
                                        flag(info.ta, "announcement now", "no announcement")),
                 "Content:   %s, %s" % (flag(info.music, "music", "speech"),
                                        flag(info.stereo, "stereo", "mono")),
                 "Radiotext: %s" % ((info.rt + ("" if info.rt_complete else "  (partial)")) if info.rt else "--"),
                 "Clock:     %s" % (info.ct or "--"),
                 "Other frequencies: %s" % (", ".join("%.1f" % mhz for mhz in info.af) + " MHz"
                                            if info.af else "--"),
                 "Decoder:   %s, pilot %s" % (
                     "synchronised" if info.synced else "no block sync",
                     "%.1f%% (stereo)" % (100 * info.pilot_level * 2) if info.pilot
                     else "%.1f%%" % (100 * info.pilot_level * 2)),
                 "Groups:    %d received%s" % (
                     info.groups, "; " + ", ".join("%s x%d" % pair for pair in info.group_counts)
                     if info.group_counts else ""),
                 "Blocks:    %d, %d failed, %d corrected" % (info.blocks, info.block_errors, info.corrected),
                 "RDS is what the station transmits about itself; it is not verified."]
        return wrap_lines(lines, width)

    def _refresh_rds_overlay(self):
        self.overlay.width = min(self.scr.w - 4, 72)
        with self.lock:
            name = self.state.fm_rds.ps if self.state.fm_rds is not None else ""
        self.overlay.title = "RDS  " + name if name else "RDS"
        self.overlay.lines = self._rds_lines()

    def _capture_lines(self):
        with self.lock:
            profile = self.state.profile
            rate = 0 if self.state.mode in (*AUDIO_MODES, "ADSB") else self.state.rate
            self._capture_settings = (round(self.state.centre_mhz, profile.frequency_digits), rate)
        centre, rate = self._capture_settings
        lines = ["Snapshot at %s, rate %g MS/s" % (widgets.fmt_mhz(centre, profile.frequency_digits), profile.rates[rate] / 1_000_000),
                 "16384 samples -> captures/*.cs8 + .sigmf-meta"]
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
            if self._input_mode() != "ADSB":
                self.say("Airband listening starts from the aircraft view (7)")
                return
            if not self._aircraft_audio.cancel(wait=True):
                self.say("Aircraft sound output still closing; press L to retry")
                return
            self.engine.post("aircraft_listen", True)
            self._airband_help = False
            self._airband_saved = False
            self._airband_page = 0
            self._airband_recall = {}
            self.toast = ""
            self.overlay = airband_view.AirbandOverlay()
            self.overlay_kind = kind
            self._refresh_airband_overlay()
            return
        if kind == "features":
            group = self._feature_group or ui_controls.active_workflow(s.profile.key, s.mode)
            self.overlay = navigation.FeatureMenu(self._feature_groups(), group)
            self._feature_context = (s.profile.key, s.mode)
        elif kind == "vtx":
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
            self.overlay = widgets.Overlay("RADIO DIAGNOSTICS", [])
            self._refresh_radio_overlay()
        elif kind == "aps":
            with self.lock:
                aps = list(s.aps)
            self._menu_aps = aps
            self.overlay = widgets.Overlay("WI-FI NETWORKS (%d)" % len(aps), [], width=min(self.scr.w - 4, 80),
                                           footer="Enter tune  Esc close", selectable=bool(aps), select_min=1 if aps else 0)
            self._refresh_ap_overlay()
        elif kind == "capture":
            self.overlay = widgets.Overlay("CAPTURE I/Q", self._capture_lines(),
                footer="Enter capture  Esc cancel")
        elif kind == "rds":
            if "FM" not in s.profile.modes:
                self.say("RDS needs AIO v2 broadcast FM audio (4)")
                return
            if self._input_mode() != "FM":
                self.say("RDS data shows while listening to FM audio (4)")
                return
            self.overlay = widgets.Overlay("RDS", [], width=min(self.scr.w - 4, 72), footer="Esc close")
            self._refresh_rds_overlay()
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
        elif kind == "aircraft_stats":
            if "ADSB" not in s.profile.modes:
                self.say("Aircraft statistics need AIO v2 RTL-SDR")
                return
            self.overlay = widgets.Overlay("AIRCRAFT SESSION", [], width=min(self.scr.w - 4, 82),
                                           footer="Up/Down scroll  x reset  Esc close")
            self._refresh_aircraft_stats_overlay()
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

    def _feature_groups(self):
        s = self.state
        signature = (s.profile.key, s.mode, s.band, s.paused, s.fm_muted, s.peak_hold, s.audio_record, s.rf_denoise,
                     s.continuous, s.gain is None, s.ble_hop, self.spectrum_style, self.show_labels,
                     self._aircraft_map_mode, self._aircraft_altitude_colours, self._aircraft_coverage)
        if signature != self._feature_signature:
            self._feature_catalogue = navigation.feature_groups(
                s, spectrum_style=self.spectrum_style, labels=self.show_labels,
                map_mode=self._aircraft_map_mode, altitude_colours=self._aircraft_altitude_colours,
                coverage=self._aircraft_coverage)
            self._feature_signature = signature
        return self._feature_catalogue

    def _handle_feature_key(self, key):
        menu = self.overlay
        if key in ("ESC", "q", "/", "F2"):
            self._feature_group = menu.group_name
            self.overlay = None
            self.overlay_kind = ""
        elif key in ("LEFT", "RIGHT", "TAB"):
            menu.change_group(-1 if key == "LEFT" else 1)
        elif key in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
            page = menu.page_rows(self.scr)
            menu.move({"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page,
                       "HOME": -10 ** 9, "END": 10 ** 9}[key])
        else:
            action = menu.action if key == "ENTER" else next(
                (action for action in menu.actions if action.key == key), None)
            if action is None:
                return
            # Queued commands may change a mode or toggle after drawing.
            # Never turn 'f frequency' into 'f filter', or 'Mute' into 'Unmute'.
            groups = self._feature_groups()
            current_action = next((candidate for name, actions in groups if name == menu.group_name
                                   for candidate in actions if candidate.key == action.key), None)
            if (self._feature_context != (self.state.profile.key, self._input_mode())
                    or current_action != action):
                menu.refresh(groups)
                self._feature_context = (self.state.profile.key, self.state.mode)
                return
            self._feature_group = menu.group_name
            self.overlay = None
            self.overlay_kind = ""
            self.handle_key(action.key)

    def _refresh_overlay(self):
        """Reflow panel content before drawing or applying scroll commands."""
        scr, s = self.scr, self.state
        profile, mode = s.profile, s.mode
        if self.overlay_kind == "features":
            self.overlay.refresh(self._feature_groups())
            self._feature_context = (profile.key, mode)
        elif self.overlay_kind == "help" and (self._help_width != scr.w or self._help_mode != mode
                                              or self._help_profile != profile.key):
            # Two columns were chosen for the width at opening time; a
            # narrower terminal clipped the right column. Auto-detection
            # can also change receivers while help is already open.
            self._refresh_help_overlay()
        elif self.overlay_kind == "radio":
            self._refresh_radio_overlay()
        elif self.overlay_kind == "survey":
            self.overlay.width = min(scr.w - 4, 66)
            self.overlay.lines = self._survey_lines()
        elif self.overlay_kind == "log":
            self._refresh_log_overlay()
        elif self.overlay_kind == "aps":
            self._refresh_ap_overlay()
        elif self.overlay_kind == "capture":
            self.overlay.lines = self._capture_lines()
        elif self.overlay_kind == "rds":
            self._refresh_rds_overlay()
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
        elif self.overlay_kind == "aircraft_stats":
            self._refresh_aircraft_stats_overlay()

    def _refresh_radio_overlay(self):
        self.overlay.width = min(self.scr.w - 4, 66)
        self.overlay.lines = self._radio_lines()
        hints = [("r refresh", 0)]
        if self.state.profile.key == "c5":
            hints += [("l LED", 1), ("S survey", 2)]
        hints.append(("Esc close", 0))
        self.overlay.footer = widgets.fit_hints(hints, self.overlay.width - 8)

    def _refresh_log_overlay(self):
        with self.lock:
            lines = list(self.state.log)[-60:]
        self.overlay.width = min(self.scr.w - 4, 100)
        self.overlay.lines = wrap_lines(lines or ["(empty)"], self.overlay.width - 4)

    def _refresh_help_overlay(self):
        self._help_width = self.scr.w
        self._help_mode = self.state.mode
        self._help_profile = self.state.profile.key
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
        hints = [("i info", 0), ("Enter tune", 1), ("Esc", 0)]
        if self.state.profile.key == "c5":
            hints.append(("6 video", 2))
        self.overlay.footer = widgets.fit_hints(hints, width - 4)
        if not self._menu_signals:
            text = "Use spectrum mode for signals." if self.state.mode == "BLE" else "nothing above the noise floor"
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
                 "",
                 "Type: " + (p.hint.label if p.hint else "unclassified"),
                 p.hint.reason if p.hint else
                 "No band/width match at this resolution."]
        if p.hint and p.hint.evidence:
            lines.append("")
            lines.extend("- " + line for line in p.hint.evidence)
        if p.near:
            lines.extend(["", "Nearby surveyed network: " + p.near])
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
            auto_index, afc_hz, denoise = s.rf_gain_index, s.rf_afc_hz, s.rf_denoise
            recording, record_seconds = s.audio_record, s.audio_record_seconds
            buffering, buffer_seconds = s.aircraft_buffer, s.aircraft_buffer_seconds
            replay_seconds = s.aircraft_replay_seconds
            connected, paused, error = s.connected, s.paused, s.error
            scan, scan_position, scan_total = s.aircraft_scan, s.aircraft_scan_position, s.aircraft_scan_total
            speech_scan = scan and s.aircraft_scan_speech
            hits, skipped = s.aircraft_scan_hits, s.aircraft_scan_skipped
            holding = s.aircraft_scan_holding
            delay = s.aircraft_scan_delay_s
        panel = self.overlay
        panel.reset()
        # A pointer chooses the label that was painted. Preserve that intent
        # even when queued keys change a toggle before the click is processed.
        self._airband_click_commands = {
            "m": ("fm_mute", not muted),
            "C": ("audio_record", not recording),
            "B": ("aircraft_buffer", not buffering),
            "SPACE": ("paused", not paused),
            "s": ("aircraft_scan", not (scan and not speech_scan)),
            "v": ("aircraft_speech_scan", not speech_scan),
        }
        self._airband_click_saved = not self._airband_saved
        panel.width = min(self.scr.w - 4, 96)
        columns, rows = panel.width - 4, min(21, self.scr.h - 6)
        wide = columns >= 60
        dashboard = rows >= 12
        retained = audiorec.duration_text(buffer_seconds) + "/5:00" if buffering else "off"
        playback = "LIVE" if replay_seconds is None else "REPLAY -" + audiorec.duration_text(replay_seconds)
        if columns >= 80:
            panel.title = "AIRBAND LISTEN / ADS-B PAUSED | %s | BUF %s" % (playback, retained)
        elif wide:
            panel.title = "%s | BUF %s | ADS-B PAUSED" % (playback, retained)
        else:
            # Six body rows must still fit at 40x12. Keep the buffer amount
            # and replay state in the title instead of hiding a scan result.
            panel.title = "%s %s | ADS-B PAUSED" % (
                "LIVE" if replay_seconds is None else "REPLAY", retained if buffering else "BUF off")
        scan_label = "SPEECH" if speech_scan else "SCAN"
        now = time.monotonic()
        current = (connected and not paused and listening and measured_at > 0
                   and 0 <= now - measured_at <= aircraft.SOURCE_TTL)
        sweeping = scan and not holding
        stale = measured_at > 0 and not current and not sweeping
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
                status = "%s %d/%d | %d locked out" % (scan_label, scan_position, scan_total, len(skipped))
            elif squelch_open:
                status = "SPEECH HOLD - VAD active" if speech_scan else "HOLD - channel above squelch"
            else:
                status = status.replace("Squelch closed - scan resumes in", "Quiet; scan resumes in")
                status = status.replace("Speech quiet - scan resumes in", "Quiet; scan resumes in")
        gain_text = gain_label(gain, gain_values, auto_index)
        operation = "SPEECH" if speech_scan else "ACTIVITY" if scan else "MANUAL"
        phase = "PAUSED" if paused else "OFFLINE" if not connected else (
            "SWEEP" if sweeping else "HOLD" if scan else "CHANNEL")
        heading = "%s  AM voice" % airband_text(mhz)
        saved_channel = next((channel for channel in self.listen_channels.channels
                              if channel.frequency_mhz == mhz), None)
        if wide and dashboard:
            heading += "  |  %s / %s" % (operation, phase)
            if sweeping:
                heading += " | last tuned"
        elif not wide:
            heading = "%s | %s" % (airband_text(mhz), gain_text)
        elif scan:
            heading += "  %s %d/%d%s" % (scan_label, scan_position, scan_total, " HOLD" if holding else "")
            heading += "  %d locked out" % len(skipped)
        if wide and saved_channel and not sweeping:
            heading += " | Saved: " + saved_channel.name
        panel.line(heading, theme.VALUE, "hero")
        self._airband_recall = {}
        if self._airband_help:
            help_lines = wrap_lines([
                "TUNE A CHANNEL",
                "Left/Right or wheel: 25 kHz", "Up/Down: 8.33 kHz", "PgUp/PgDn: -/+ 1 MHz",
                "Home/End: 118 / 136.975 MHz", "f: enter carrier MHz",
                "SAVED CHANNELS",
                "p: saved channels / scan hits; 1-8 or click tunes a displayed row.",
                "Tab: next page; R: reload channel JSON (keeps the last good list on error).",
                "File: %s" % self.listen_channels.path,
                "Custom file: --airband-channels FILE. Default user file: %s" % listen_channels.default_path(),
                "Names are saved labels, not station identifications from received audio.",
                "FIND ACTIVITY OR SPEECH",
                "s: activity scan/stop 118-137 MHz", "v: speech scan/stop (needs WebRTC)",
                "s/v switches between activity and speech scans.",
                "n: lock out parked channel", "N: next without locking out",
                "d: scan reply wait 1/3/5/10 s (now %g s)" % delay,
                "Wait follows squelch, or VAD speech in speech scan; a new stream restarts it.",
                "r: clear all channel lockouts", "1-8: tune a displayed scan hit", "Tab: next page of hits or keys",
                "Click a displayed hit or bracketed control to use it.",
                "Hits: > tuned, x locked out; age is time since the scan heard it.",
                "AUDIO AND RECEIVER",
                "-/+: volume   m: mute", ",/.: squelch (0 dB monitors)",
                "C: record/stop audio to captures/*.wav (closed squelch is skipped)",
                "B: rolling voice buffer on/off (on by default; up to five minutes in RAM).",
                "[ / ]: replay back/forward 10 s; {: oldest retained audio; \\ or }: live.",
                "Replay plays a saved buffer segment, then returns live; reception and WAV recording continue.",
                "Buffer time counts received audio, including closed squelch; scan and reception gaps are omitted.",
                "The channel and signal readings describe reception; replay may contain earlier channels.",
                "B off clears the buffer. Retunes and closing L keep it; leaving aircraft mode clears it.",
                "e: noise reduction on/off (now %s)" % ("on" if denoise else "off"),
                "g/G: manual gain   a: automatic gain (hog steps the tuner on this stream)",
                "AFC tunes the channel digitally onto its carrier; the reading is the applied offset.",
                "Space: pause/resume reception and stop replay; rewind also works while paused.",
                "Esc/L: stop replay and resume 1090 MHz",
                "RECEPTION LIMITS",
                "One tuner: 1090 MHz decoding pauses while listening; aircraft keep aging.",
                "Scan hits are channels heard above squelch; they do not identify a station.",
                "Speech scan confirms probable voice; weak calls can be missed.",
                "Calls outside the current window or during a hold can be missed.",
                "121.500 MHz is the emergency channel; routine traffic is rare.",
                "Enter carrier frequencies for 8.33 kHz channels, e.g. 127.833333.",
            ], columns)
            capacity = max(1, rows - 2)
            pages = max(1, math.ceil(len(help_lines) / capacity))
            page = self._airband_page % pages
            for text in help_lines[page * capacity:(page + 1) * capacity]:
                panel.line(text, theme.CYAN if text.isupper() else theme.OVERLAY_FG)
            panel.actions([("TAB", "keys %d/%d" % (page + 1, pages), False), ("?", "back", False)])
        elif self._airband_saved:
            listing = self.listen_channels
            panel.line("SAVED CHANNELS | " + listing.name, theme.CYAN, "section")
            panel.line(self._airband_channels_error or status,
                       theme.YELLOW if self._airband_channels_error or error or paused or not current
                       else theme.OVERLAY_FG)
            if dashboard:
                panel.line("File: %s" % listing.path, theme.MENU_FG)
                panel.line("Saved labels; select a row to tune its carrier.", theme.MENU_FG)
                panel.actions([("f", "Tune MHz", False), ("m", "Unmute" if muted else "Mute", muted),
                               ("SPACE", "Resume" if paused else "Pause", paused)])
                if wide:
                    panel.line("   %-14s %-10s %s" % ("CARRIER MHz", "CHANNEL", "NAME"), theme.MENU_FG)
            capacity = max(1, min(8, rows - len(panel.lines) - 2))
            pages = max(1, math.ceil(len(listing.channels) / capacity))
            page = self._airband_page % pages
            start = page * capacity
            for index, channel in enumerate(listing.channels[start:start + capacity], 1):
                key = str(index)
                self._airband_recall[key] = channel.frequency_mhz
                tuned = channel.frequency_mhz == mhz
                carrier = airband_text(channel.frequency_mhz).removesuffix(" MHz")
                if wide:
                    line = "%s%s %-14s %-10s %s" % (key, ">" if tuned else " ", carrier,
                                                   channel.channel or "-", channel.name)
                else:
                    line = "%s%s %s %s" % (key, ">" if tuned else " ", carrier, channel.name)
                panel.line(line, theme.VALUE if tuned else theme.OVERLAY_FG,
                           "tuned" if tuned else None, key)
            if not listing.channels:
                panel.line("No saved channels. Edit JSON; R reloads.", theme.MENU_FG)
            panel.actions([("TAB", "%d/%d" % (page + 1, pages), False), ("p", "Hits", False)])
            panel.actions([("R", "Reload", False), ("?", "Help", False)])
        else:
            if dashboard:
                panel.actions([("f", "Tune MHz" if wide else "Tune", not scan),
                               ("s", ("Stop activity" if wide else "Stop") if scan and not speech_scan else
                                "Activity" if wide else "Scan", scan and not speech_scan),
                               ("v", ("Stop speech" if wide else "Stop") if speech_scan else "Speech", speech_scan)])
            panel.line(status, theme.YELLOW if error or paused or not connected or stale else theme.OVERLAY_FG)
            receiving = current and not sweeping
            squelch = ("MONITOR" if squelch_db <= 0 else "OPEN" if squelch_open else "closed") if receiving else "--"
            level = "%.1f dB" % snr if receiving and snr is not None else "--"
            volume_text = "MUTED" if muted else "volume %d%%" % round(volume * 100)
            if recording:
                volume_text += " | REC " + audiorec.duration_text(record_seconds)
            if wide:
                panel.line("Squelch %g dB %s | SNR %s | %s" % (squelch_db, squelch, level, volume_text))
                afc_text = "%+.2f kHz" % (afc_hz / 1000) if receiving and afc_hz is not None else "--"
                panel.line("%s | AFC %s | NR %s | d wait %gs" % (
                    gain_text, afc_text, "on" if denoise else "off", delay))
            else:
                panel.line("SQL %g %s | SNR %s" % (squelch_db, squelch, level))
                panel.line("%s | d wait %gs" % (volume_text, delay))
            if dashboard:
                audio_rows = panel.action_rows([
                    [("m", "Unmute" if muted else "Mute", muted),
                     ("SPACE", "Resume" if paused else "Pause", paused)],
                    [("C", "Stop rec" if recording else "Record", recording)],
                    [("B", "Buffer off" if buffering else "Buffer on", buffering)],
                    [("-", "Vol -", False), ("+", "Vol +", False)],
                    [(",", "SQL -", False), (".", "SQL +", False)],
                ])
                scan_rows = []
                if scan:
                    scan_rows = panel.action_rows([
                        [("N", "Next", False), ("n", "Lockout", False)],
                        [("d", "Wait %gs" % delay, False), ("r", "Clear lockouts", False)],
                    ])
                elif skipped:
                    scan_rows = [[("r", "Clear lockouts", False)]]
                # Spend spare rows on complete controls before adding hits.
                # Keep one hit, its pager, the reception warning and scan
                # progress visible even on the shortest dashboard.
                control_rows = max(0, rows - len(panel.lines) - len(scan_rows) - (1 if scan else 0) - 3)
                for buttons in audio_rows[:control_rows]:
                    panel.actions(buttons)
                control_rows -= min(len(audio_rows), control_rows)
                if wide and rows >= 14:
                    tune_rows = panel.action_rows([
                        [("LEFT", "25kHz -", False), ("RIGHT", "25kHz +", False)],
                        [("UP", "8.33kHz +", False), ("DOWN", "8.33kHz -", False)],
                    ])
                    for buttons in tune_rows[:control_rows]:
                        panel.actions(buttons)
                    control_rows -= min(len(tune_rows), control_rows)
                replay_rows = panel.action_rows([
                    [("[", "-10s", False), ("]", "+10s", False)],
                    [("{", "Oldest", False), ("\\", "Live", replay_seconds is None)],
                ]) if buffering else []
                for buttons in replay_rows[:control_rows]:
                    panel.actions(buttons)
                for buttons in scan_rows:
                    panel.actions(buttons)
            # Reserve a hit and a pager even at 40x12. Larger panels put the
            # scan's progress and evidence labels beside the recent channels.
            detailed_hits = dashboard and rows - len(panel.lines) >= 4
            if detailed_hits:
                summary = "%s %d/%d  %d locked out" % (scan_label, scan_position, scan_total, len(skipped)) if scan else (
                    "%s / %d locked out" % ("MANUAL", len(skipped)))
                panel.line("SCAN HITS  |  " + summary if wide else summary, theme.CYAN, "section")
                if wide and rows - len(panel.lines) >= 4:
                    panel.line("   %-14s %6s %5s   %s" % ("CARRIER", "LEVEL", "AGE", "STATE"), theme.MENU_FG)
            capacity = max(1, min(8, rows - len(panel.lines) - (2 if dashboard else 1)))
            pages = max(1, math.ceil(len(hits) / capacity))
            page = self._airband_page % pages
            for index in range(page * capacity, min(len(hits), (page + 1) * capacity)):
                channel, strength, heard_at = hits[index]
                key = str(index + 1)
                self._airband_recall[key] = channel
                age = max(0, int(now - heard_at))
                age_text = "%ds" % age if age < 60 else "%dm" % (age // 60)
                locked, tuned = channel in skipped, channel == mhz
                marker = "x" if locked else ">" if tuned else " "
                line = "%s%s %s %4.0fdB %4s" % (key, marker, airband_text(channel), strength, age_text)
                if wide and dashboard:
                    label = "LAST TUNED" if tuned and sweeping else "TUNED" if tuned else "HEARD"
                    if locked:
                        label = label + " / LOCKED" if tuned else "LOCKED OUT"
                    line = "%s%s %-14s %4.0fdB %5s   %s" % (key, marker, airband_text(channel), strength, age_text, label)
                panel.line(line, theme.DIM if locked else theme.VALUE if tuned else theme.OVERLAY_FG,
                           "tuned" if tuned else None, key)
            if not hits:
                if dashboard:
                    empty = ("No scan hits yet; reception paused." if paused else
                             "No scan hits yet; receiver offline." if not connected else
                             "No scan hits recorded." if error else
                             "Scanning 118-137 MHz; no hits yet." if scan else "No scan hits yet. Find a channel:")
                    panel.line(empty, theme.MENU_FG)
                    if capacity >= 2:
                        panel.line("s activity / v speech / f tune MHz", theme.CYAN)
                    if capacity >= 3:
                        panel.line("121.500 MHz: emergency; routine traffic is rare." if mhz == 121.5 else
                                   "Hits show received channels, not station identities.", theme.MENU_FG)
                else:
                    panel.line("No hits: s activity / v speech", theme.CYAN)
            if dashboard:
                # Keep the dashboard steady as hits arrive, without adding
                # blank pages or hiding controls on short terminals.
                while len(panel.lines) < rows - 2:
                    panel.line("")
                panel.line("One tuner: 1090 MHz decoding paused; aircraft keep aging." if wide else
                           "One tuner: ADS-B reception paused.", theme.MENU_FG)
            if hits:
                panel.actions([("p", "Saved", False), ("TAB", "%d/%d" % (page + 1, pages), False),
                               ("?", "Help", False)], prefix="1-8 / click tune" if wide and dashboard else "")
            else:
                panel.actions([("p", "Saved", False), ("?", "All controls" if wide else "Help", False)])
        panel.recall = dict(self._airband_recall)
        panel.height = len(panel.lines) + 4
        panel.footer = ("MHz %s_ Enter/Esc" % self.tune_entry if self.tune_entry is not None
                        else "Esc / L resume 1090 MHz")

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
            lines = ["Use spectrum mode for channels."] if mode == "BLE" else ["no channels in this span"]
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
            (("Enter tune", 0), ("Esc close", 0)), self.overlay.width - 4)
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

    def _reload_airband_channels(self):
        try:
            listing = listen_channels.load_channels(self.listen_channels_path)
        except ValueError as exc:
            detail = getattr(exc, "detail", str(exc))
            self._airband_channels_error = "Reload failed: " + clean_text(detail, 1000)
            self.say(self._airband_channels_error)
        else:
            self.listen_channels = listing
            self._airband_channels_error = ""
            self._airband_page = 0
            self.say("Loaded %d saved channels" % len(listing.channels))
        self._airband_help = False
        self._airband_saved = True
        self._airband_recall = {}

    def _set_airband_saved(self, saved):
        self._airband_saved = saved
        self._airband_help = False
        self._airband_page = 0
        self._airband_recall = {}

    def handle_key(self, key: str):
        s = self.state
        e = self.engine
        if key in ("CTRL-C", "F10"):
            self.quit = True
            return
        if (key == "M" and self._input_mode() == "ADSB"
                and (self.overlay is None or self.overlay_kind == "aircraft")):
            # Reset a failed player even when two buffered toggles reach us
            # before the engine applies either one. Retry also cancels cues.
            self._aircraft_audio.retry()
            e.post("fm_mute")
            self.say("Aircraft cue mute toggled")
            return
        self._apply_resize()
        if self.scr.w < 40 or self.scr.h < 12:
            if key in ("q", "F10"):
                self.quit = True
            return
        self._flush_pointer_tune()
        mode = self._input_mode()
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
            if self.overlay_kind == "features":
                self._handle_feature_key(key)
                return
            if self.overlay_kind == "airband":
                if key in ("ESC", "q", "L"):
                    e.post("aircraft_listen", False)
                    self.overlay = None
                    self.overlay_kind = ""
                elif key in ("LEFT", "RIGHT", "UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
                    e.post("aircraft_comms_step", key)
                elif key == "s":
                    e.post("aircraft_scan")
                elif key == "v":
                    e.post("aircraft_speech_scan")
                elif key == "n":
                    e.post("aircraft_scan_skip")
                elif key == "N":
                    e.post("aircraft_scan_next")
                elif key == "r":
                    e.post("aircraft_scan_clear")
                elif key == "d":
                    e.post("aircraft_scan_delay")
                elif key == "p":
                    self._set_airband_saved(not self._airband_saved)
                elif key == "R":
                    self._reload_airband_channels()
                elif key in ("?", "h", "F1"):
                    self._airband_help = not self._airband_help
                    self._airband_page = 0
                    self._airband_recall = {}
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
                elif key == "e":
                    e.post("rf_denoise")
                elif key == "C":
                    e.post("audio_record")
                elif key == "B":
                    e.post("aircraft_buffer")
                elif key in ("[", "]", "{", "}", "\\"):
                    e.post("aircraft_replay", key)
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
            elif self.overlay_kind == "aircraft_stats" and key == "x":
                self._aircraft_stats.reset()
                self._aircraft_stats_key = None
                self._aircraft_observed_document = None
                self._refresh_aircraft_stats_overlay()
                self.say("Aircraft statistics reset")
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
            elif self.overlay_kind == "signals" and key == "i":
                idx = self.overlay.selected - 1
                if self.overlay.selectable and 0 <= idx < len(self._menu_signals):
                    self._open_signal_info(self._menu_signals[idx])
            elif self.overlay_kind == "signals" and key == "6":
                idx = self.overlay.selected - 1
                if self.overlay.selectable and 0 <= idx < len(self._menu_signals):
                    self.open_overlay("vtx", self._menu_signals[idx].mhz)
            elif self.overlay_kind == "radio" and key in ("r", "l", "S"):
                if key == "r":
                    e.post("radio_status")
                elif s.profile.key == "c5":
                    if key == "S":
                        self.open_overlay("survey")
                    else:
                        e.post("led_toggle")
            elif self.overlay_kind == "survey" and key in ("b", "d", "LEFT", "RIGHT"):
                e.post("survey_control", key)
            elif key in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
                self._refresh_overlay()
                page = self.overlay.page_rows(self.scr)
                step = {"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page,
                        "HOME": -10 ** 9, "END": 10 ** 9}[key]
                if self.overlay.selectable:
                    self.overlay.move(step)
                else:
                    self.overlay.scroll_by(step, page_rows=page)
                    if self.overlay_kind == "log" and key == "END":
                        self.overlay.user_scrolled = False
            elif key == "ENTER":
                if self.overlay_kind == "survey":
                    self._post_mode("WIFI")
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
        if mode == "ADSB":
            if key == "L":
                self.open_overlay("airband")
                return
            if key == "m":
                self._aircraft_map_mode = not self._aircraft_map_mode
                return
            if key == "A":
                self._aircraft_altitude_colours = not self._aircraft_altitude_colours
                self.say("Aircraft altitude colours %s" % ("on" if self._aircraft_altitude_colours else "off"))
                return
            if key == "o":
                self._aircraft_coverage = not self._aircraft_coverage
                self.say("Coverage outline %s; m shows the map" % ("on" if self._aircraft_coverage else "off")
                         if not self._aircraft_map_mode else
                         "Coverage outline %s" % ("on" if self._aircraft_coverage else "off"))
                return
            if key == "S":
                self.open_overlay("aircraft_stats")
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
                self._post_mode("LIVE")
                return
            if key in ("LEFT", "RIGHT", "r", "b", "n", "v", "t"):
                # The engine ignores these while receiving aircraft, and
                # resolves them after an earlier queued return to LIVE.
                e.post("control", key)
                return
        if key in ("q", "F10"):
            self.quit = True
        elif key in ("/", "F2"):
            self.open_overlay("features")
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
            self._post_mode("PANO")
        elif key == "2":
            if s.profile.key == "aiov2":
                e.post("band_next")
            else:
                e.post("band", "5")
            self._post_mode("PANO")
        elif key in ("3", "ENTER"):
            self._post_mode("LIVE")
        elif key == "4":
            if "FM" in s.profile.modes:
                self._post_mode("FM")
            elif "BLE" in s.profile.modes:
                self._post_mode("BLE")
            else:
                self.say("BLE decoding is unavailable on AIO v2")
        elif key == "5":
            if "NFM" in s.profile.modes:
                self._post_mode("NFM")
            elif "WIFI" in s.profile.modes:
                self._post_mode("WIFI")
                self.say("Wi-Fi survey running...")
            else:
                self.say("Wi-Fi survey is unavailable on AIO v2")
        elif key == "6":
            if "AM" in s.profile.modes:
                self._post_mode("AM")
            else:
                self.open_overlay("vtx")
        elif key == "7":
            if "ADSB" in s.profile.modes:
                self._pointer_mhz = None
                self._post_mode("ADSB")
            else:
                self.say("Aircraft reception needs AIO v2 RTL-SDR")
        elif key == "w":
            self.show_labels = not self.show_labels
            self.say("labels %s" % ("on" if self.show_labels else "off"))
        elif key in ("d", "D") and mode in ("PANO", "LIVE", "WIFI", *AUDIO_MODES):
            if key == "D" or (self._reference_mhz is not None
                              and abs(self._reference_mhz - s.centre_mhz) < 1e-9):
                self._reference_mhz = None
                self.say("delta marker cleared")
            else:
                self._reference_mhz = s.centre_mhz
                self.say("delta marker at %s; d on it or D clears" % widgets.fmt_mhz(
                    s.centre_mhz, max(1, s.profile.frequency_digits)))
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
        elif mode == "FM" and key == "R":
            self.open_overlay("rds")
        elif "FM" in s.profile.modes and key in ("j", "k"):
            done = e.post("fm_seek", -1 if key == "j" else 1)
            if mode not in VOICE_MODES:
                self._mode_request = ("FM", done)
        elif "FM" in s.profile.modes and key == "ESC":
            e.post("fm_seek_stop")
        elif "FM" in s.profile.modes and key in ("-", "+", "="):
            e.post("fm_volume", -0.1 if key == "-" else 0.1)
        elif "FM" in s.profile.modes and key == "m":
            e.post("fm_mute")
        elif "NFM" in s.profile.modes and key in (",", "."):
            e.post("voice_squelch", -1 if key == "," else 1)
        elif mode in VOICE_MODES and key == "e":
            e.post("rf_denoise")
        elif mode in AUDIO_MODES and key == "C":
            e.post("audio_record")
        elif key == "TAB":
            modes = tuple(value for value in ("PANO", "LIVE", "BLE") if value in s.profile.modes)
            target = modes[(modes.index(mode) + 1) % len(modes)] if mode in modes else "PANO"
            self._post_mode(target, key)
        elif key in CONTROL_KEYS:
            e.post("control", key)
        elif key == "a":
            e.post("gain", None)
        elif key == "x":
            e.post("clear")
            self.wf.clear()
            self._wf_meas_key = None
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

    def _update_aircraft_audio(self, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            s = self.state
            snapshot = s.aircraft_snapshot
            available = (self._running and s.mode == "ADSB" and self._input_mode() == "ADSB"
                         and not (self.overlay is not None and self.overlay_kind == "airband") and s.connected
                         and not s.paused and not s.aircraft_listen and not s.aircraft_error
                         and aircraft_view.source_is_fresh(snapshot, now))
            muted, volume = s.fm_muted, s.fm_volume
        events = self._aircraft_membership.update(snapshot, now=now, available=available)
        if not available or muted or volume <= 0 or self._aircraft_replay_at is not None:
            self._aircraft_audio.cancel()
        else:
            if self._aircraft_membership.interrupted:
                self._aircraft_audio.cancel()
            if events:
                self._aircraft_audio.notify(events, volume=volume)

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

    def _refresh_aircraft_stats_overlay(self):
        self.overlay.width = min(self.scr.w - 4, 82)
        now = time.monotonic()
        log_status = None if self.aircraft_log is None else self.aircraft_log.status()
        with self.lock:
            snapshot = self.state.aircraft_snapshot
        document = None if snapshot is None else (snapshot.decoder_started_at, snapshot.source_time)
        # Ages change once a second; the figures change with decoder documents.
        key = (self.overlay.width, int(now), document, self._aircraft_stats.started_at, log_status)
        if key == self._aircraft_stats_key:
            return
        self._aircraft_stats_key = key
        lines = self._aircraft_stats.lines(self.overlay.width - 4, now=now,
                                           heading=theme.OVERLAY_TITLE, dim=theme.MENU_FG)
        if log_status is not None:
            lines += [("", None), ("SIGHTING LOG", theme.OVERLAY_TITLE), (log_status, None)]
        lines += [("", None), ("Live reports only; replay, filters and sorting do not change these figures.",
                               theme.MENU_FG)]
        self.overlay.lines = [wrapped for text, colour in lines
                              for wrapped in wrap_lines([(text, colour) if colour is not None else text],
                                                        self.overlay.width - 4)]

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
             ("\\ live", 2), ("Esc close", 0)], self.overlay.width - 8)
        self.overlay.lines = replay_lines + aircraft_view.detail_lines(row, self.overlay.width - 4)

    def _observe_live_aircraft(self, rows, snapshot, now, available, rate):
        """Feed live rows to the alert, statistics and sighting trackers; never replay rows.

        `snapshot` is the live document the rows came from. Replay passes
        rows=None and the trackers derive the live rows themselves. Between
        decoder documents only the time accounting and the rate peak can
        change, so the row passes run once per document.
        """
        session = snapshot.decoder_started_at if snapshot is not None else None
        document = (None if snapshot is None else (session, snapshot.source_time, snapshot.received_at),
                    bool(available))
        if available and document == self._aircraft_observed_document:
            self._aircraft_stats.observe((), now=now, available=True, snapshot=snapshot, rate=rate)
            return
        self._aircraft_observed_document = document
        if rows is None:
            receiver, _ = self._aircraft_receiver(now)
            rows = aircraft_view.rows(snapshot, now, receiver=receiver)
        events = self._aircraft_alerts.update(rows, now=now, available=available, session=session)
        notices = []
        for address, kind, reason in sorted(events, key=lambda event: event[1] != "emergency"):
            detail = "" if reason == kind.upper() else ": " + reason
            self.engine.log("aircraft %s %s%s" % (address, kind.upper(), detail))
            notices.append("%s %s%s" % (kind.upper(), address, detail))
        if notices:
            # One toast per frame; emergencies come first.
            self.say(" | ".join(notices), 6.0)
        self._aircraft_stats.observe(rows, now=now, available=available, snapshot=snapshot, rate=rate,
                                     alerts=[(now, address, reason) for address, _, reason in events])
        if self.aircraft_log is not None:
            self.aircraft_log.observe(rows, available=available, session=session)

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
        # The rate keeps measuring live documents through a replay.
        live_snapshot = snapshot
        live_rate = self._aircraft_rate.update(snapshot, now=now, available=live_available)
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
        rate = None if replay else live_rate
        self._observe_live_aircraft(None if replay else all_rows, live_snapshot, now, live_available, live_rate)
        messages = snapshot.messages if snapshot is not None else 0
        count = str(len(rows)) if self._aircraft_filter == "all" else "%d/%d" % (len(rows), len(all_rows))
        summary = "%s aircraft | %d messages" % (count, messages)
        rate_text = "--" if rate is None else "%.1f" % rate
        if w >= 72:
            positioned = sum("lat" in row and "lon" in row for row in all_rows)
            summary += " | %s msg/s | %d positioned" % (rate_text, positioned)
        self.scr.put(x + 1, y, summary, theme.CYAN, maxw=w - 2)
        # Alerts stay visible beside the count even when the filter hides the row.
        alerting = [(row, state) for row in all_rows for state in (aircraft_view.alert(row),) if state is not None]
        if alerting and w - 2 - len(summary) > 12:
            emergencies = [row for row, state in alerting if state[0] == "emergency"]
            if emergencies:
                text = "%s %s" % ("EMERGENCY" if len(emergencies) == 1 else "%d EMERGENCY" % len(emergencies),
                                  " ".join(row["hex"] for row in emergencies[:4]))
                colour = theme.ALERT
            else:
                text = "IDENT " + " ".join(row["hex"] for row, _ in alerting[:4])
                colour = theme.PINK
            self.scr.put(x + 1 + len(summary) + 3, y, text, colour, bold=True, maxw=w - 5 - len(summary))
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
            # The map only displays the selected track's history. Building
            # every aircraft's five-minute trail delays each new source frame.
            trails = (self._aircraft_history.trails(at, addresses=(self._aircraft_selected,))
                      if receiver is not None and self._aircraft_selected is not None else {})
            self._aircraft_targets = aircraft_map.draw(
                self.scr, x + 1, y + 2, w - 2, h - 3, receiver=receiver, rows=rows,
                selected=self._aircraft_selected, radius_nm=self._aircraft_range,
                trails=trails, available=available,
                receiver_label=receiver_label, labels=self.show_labels,
                sort=self._aircraft_sort, filter_mode=self._aircraft_filter, replay=replay,
                empty_lines=empty_lines, altitude_colours=self._aircraft_altitude_colours,
                coverage=self._aircraft_stats.coverage() if self._aircraft_coverage else None)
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
            if not selected and available:
                state = aircraft_view.alert(row)
                if state is not None:
                    fg = theme.ALERT if state[0] == "emergency" else theme.PINK
                elif self._aircraft_altitude_colours:
                    fg = aircraft_view.altitude_colour(row) or fg
            if selected:
                self.scr.fill(x + 1, y + 3 + i, w - 2, 1, " ", fg, bg)
            self.scr.put(x + 1, y + 3 + i,
                         aircraft_view.table_row(row, w - 2, receiver=receiver is not None), fg, bg, maxw=w - 2)
        footer = "s:%s f:%s" % (self._aircraft_sort, self._aircraft_filter)
        if rows and len(rows) > visible:
            footer = "%d/%d | %s" % (index + 1, len(rows), footer)
        self.scr.put(x + 1, y + h - 1, footer, theme.DIM, maxw=w - 2)
        if replay:
            self.scr.fill(x + 1, y + h - 1, w - 2, 1)
            self._draw_aircraft_timeline(x + 1, y + h - 1, w - 2, now)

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

    def _apply_resize(self):
        if self.resized:
            # Update input bounds without refreshing actions the user has
            # not seen yet. A later signal remains pending for the next frame.
            self.resized = False
            self.scr.resize()
            self._plot = None
            self._aircraft_targets = []
            self._aircraft_table = None
            self._aircraft_timeline = None

    def _header_readouts(self, frequency):
        battery = self._battery.snapshot()
        colour = theme.DIM
        full = compact = "BAT --"
        if battery.present:
            capacity = "--" if battery.capacity is None else str(battery.capacity)
            state = {"Charging": "CHG", "Discharging": "", "Full": "FULL",
                     "Not charging": "IDLE"}.get(battery.status, "?")
            compact = ("BAT %s%% %s" % (capacity, state)).rstrip()
            watts = "--W" if battery.watts is None else "%.1fW" % battery.watts
            full = compact + " " + watts
            colour = theme.CYAN if battery.status == "Charging" else theme.LIME
            if battery.capacity is None or battery.status == "Unknown":
                colour = theme.DIM
            elif battery.status != "Charging" and battery.capacity <= 20:
                colour = theme.PINK if battery.capacity <= 10 else theme.WARN
        clock = ("  " + time.strftime("%H:%M"), theme.CYAN)
        cursor = (frequency, theme.VALUE)
        return [[cursor, ("  " + full, colour), clock],
                [cursor, ("  " + compact, colour), clock],
                [cursor, clock]]

    def draw(self):
        self._apply_resize()
        self._update_aircraft_audio()
        scr, s = self.scr, self.state
        scr.clear()
        self._plot = None
        self._aircraft_targets = []
        self._aircraft_table = None
        self._aircraft_timeline = None
        if s.mode != "ADSB" and self._aircraft_history.oldest_at is not None:
            self._aircraft_history.observe(None, available=False)
        if s.mode != "ADSB" and self._aircraft_stats.observed_at is not None:
            # Another mode is a reception gap for the session trackers too.
            self._observe_live_aircraft([], None, time.monotonic(), False, None)
        if self._draw_size_warning():
            if s.mode == "ADSB":
                now = time.monotonic()
                receiver, label, receiver_expires_at = self._aircraft_reference(now)
                with self.lock:
                    snapshot = s.aircraft_snapshot
                    available = s.connected and not s.paused and not s.aircraft_error and not s.aircraft_listen
                available = available and aircraft_view.source_is_fresh(snapshot, now)
                self._aircraft_history.observe(snapshot, now=now, receiver=receiver, receiver_label=label,
                                               receiver_expires_at=receiver_expires_at, available=available)
                self._observe_live_aircraft(None, snapshot, now, available, None)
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
            rf_gain_index, rf_afc_hz, rf_denoise = s.rf_gain_index, s.rf_afc_hz, s.rf_denoise
            fm_status, fm_seeking, fm_rds = s.fm_status, s.fm_seeking, s.fm_rds
            fm_scan_position, fm_scan_total = s.fm_scan_position, s.fm_scan_total
            fm_volume, fm_muted, fm_snr = s.fm_volume, s.fm_muted, s.fm_snr_db
            squelch_db, squelch_open = s.voice_squelch_db, s.voice_squelch_open
            voice_tone, voice_tone_last = s.voice_tone_hz, s.voice_tone_last_hz
            recording, record_seconds = s.audio_record, s.audio_record_seconds
            aircraft_snapshot, aircraft_status = s.aircraft_snapshot, s.aircraft_status
            aircraft_error = s.aircraft_error
            aircraft_receiver = s.aircraft_receiver
            aircraft_listen, aircraft_comms = s.aircraft_listen, s.aircraft_comms_mhz
            aircraft_scan = s.aircraft_scan
            aircraft_scan_speech = s.aircraft_scan_speech
            peak_hold, connected = s.peak_hold, s.connected
            device, fw = s.device, s.fw
            rate, nfft, navg = s.rate, s.nfft, s.navg
            continuous, bandwidth = s.continuous, s.bandwidth
            bytes_per_s, temperature = s.bytes_per_s, s.temperature
            sweeps_per_s, frames_per_s, ble_packets = s.sweeps_per_s, s.frames_per_s, s.ble_packets
        if survey_time and survey_time != getattr(self, "_seen_survey", 0.0):
            self._seen_survey = survey_time
            self.say("survey: %d networks" % len(aps))
        if (self.overlay is not None and self.overlay_kind == "airband"
                and mode != "ADSB" and self._input_mode() != "ADSB"):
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
        mode_items, active_key = ui_controls.mode_keys(profile.key, mode)
        tail_items = (("h", "Help"), ("q", "Quit"))
        if self.overlay is not None or self.tune_entry is not None:
            mode_items = [("Esc", "Cancel" if self.tune_entry is not None else "Back")]
            tail_items = (("F10", "Quit"),)
            active_key = None
        cursor_txt = (airband_text(aircraft_comms) if self.overlay is not None and self.overlay_kind == "airband"
                      else widgets.fmt_mhz(centre, max(1, profile.frequency_digits)))
        if scr.w >= 60 and mode in ("PANO", "WIFI") and not (pano_f0 <= centre <= pano_f1):
            cursor_txt += " off"
        widgets.draw_menu_bar(scr, 0, mode_items, right=cursor_txt, right_fg=theme.VALUE,
                              tail_items=tail_items, gap=1 if scr.w < 60 else 2,
                              active_key=active_key, right_options=self._header_readouts(cursor_txt))
        title = {"PANO": "%s PANORAMA" % profile.bands[band]["name"], "LIVE": "LIVE %s" % widgets.fmt_mhz(centre, max(1, profile.frequency_digits)),
                 "BLE": "BLE ADVERTISING CATCHER", "WIFI": "WI-FI SURVEY", "VTX": "ANALOG VIDEO", "ADSB": "ADS-B 1090 MHz",
                 "FM": "FM AUDIO %s" % widgets.fmt_mhz(centre, profile.frequency_digits)}.get(mode, mode)
        if mode in VOICE_MODES:
            title = "%s VOICE %s" % (mode, widgets.fmt_mhz(centre, profile.frequency_digits))
        if mode == "FM" and fm_rds is not None and fm_rds.ps:
            title += "  " + clean_text(fm_rds.ps, 8)
        if mode == "ADSB" and aircraft_listen:
            scan_title = "  SPEECH" if aircraft_scan_speech else "  SCAN"
            title += "  LISTEN %s AM" % airband_text(aircraft_comms) + (scan_title if aircraft_scan else "")
        right = "PAUSED" if paused else gain_label(gain, gain_values, rf_gain_index)
        if "HF_DIRECT" in radio_caps and mode == "LIVE" and centre < 28.8 and not paused:
            right = "HF direct"
        if mode == "VTX" and not paused:
            right = "video gain %s" % ("--" if vtx_gain is None else vtx_gain)
        if (mode in AUDIO_MODES or mode == "ADSB" and aircraft_listen) and not paused:
            right = "MUTED" if fm_muted else "volume %d%%" % round(fm_volume * 100)
            if recording:
                right += "  REC " + audiorec.duration_text(record_seconds)
        if peak_hold and not paused and mode not in ("VTX", "ADSB", *AUDIO_MODES):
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
        elif mode == "VTX":
            self._wf_pending = None
            self._wf_pending_time = None
            if self.overlay is None or self.overlay_kind != "vtx":
                scr.put(ix + 2, iy + 2, "VTX active",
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
                    if mode in VOICE_MODES and not paused:
                        if rf_afc_hz is not None:
                            status += " | AFC %+.2f kHz" % (rf_afc_hz / 1000)
                        status += " | NR %s" % ("on" if rf_denoise else "off")
                        if voice_tone is not None:
                            status += " | CTCSS %.1f Hz" % voice_tone
                        elif voice_tone_last is not None:
                            status += " | last CTCSS %.1f Hz" % voice_tone_last
                    if mode == "FM" and not paused and not fm_seeking and fm_rds is not None:
                        summary = fm_rds.summary()
                        if summary:
                            status += " | RDS " + summary
                        elif fm_rds.synced:
                            status += " | RDS sync"
                        elif fm_rds.pilot:
                            status += " | stereo pilot"
                # Compact audio has no plot; use its spare rows for status so
                # squelch and seek prefixes do not hide playback errors.
                status_lines = wrap_lines([status], iw - 2) if ih < 10 else [status]
                if (mode == "FM" and fm_rds is not None and fm_rds.rt and not paused
                        and not fm_seeking and ih >= 12):
                    # Radiotext on its own row; a short panel keeps the spectrum.
                    status_lines.append("RT " + clean_text(fm_rds.rt, iw - 5))
                status_lines = status_lines[:max(1, ih - 2)]
                for offset, line in enumerate(status_lines):
                    scr.put(ix + 1, iy + offset, line, theme.YELLOW if fm_seeking else theme.CYAN, maxw=iw - 2)
                iy, ih = iy + len(status_lines), ih - len(status_lines)
            self._draw_spectrum_area(ix, iy, iw, ih, mode, band, pano, pano_peak, live, live_peak,
                                     pano_f0, pano_f1, live_f0, live_f1, wf_row, aps,
                                     centre, peak_hold, connected, err, acquisition, wf_acquired_at, waiting,
                                     row_current=(spec is not None and measurement is not None and
                                                  wf_acquired_at == measurement.acquired_at),
                                     visible=(mode not in AUDIO_MODES or ih >= 9))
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
        else:
            rates = "survey"
            extra = ""
        extra += " │ bw %s" % ("wide" if mode == "VTX" or not bandwidth else "%d MHz" % bandwidth)
        rightbar = "%s%s │ %.0f kB/s │ %s │ ui %.0f fps" % (rates, extra, bytes_per_s / 1000.0,
                                                           "%.1f°C" % temperature if temperature is not None else "--°C", self.fps)
        widgets.draw_status_bar(scr, scr.h - 2, left, rightbar)
        show_spectrum = mode in ("PANO", "LIVE", "WIFI") or (mode in AUDIO_MODES and ih >= 9)
        if self.tune_entry is not None:
            keys = [("Enter", "tune"), ("Esc", "cancel"), ("Backspace", "delete")]
        elif self.overlay is not None and self.overlay_kind == "aircraft":
            keys = [("Space", "resume" if paused else "pause"), ("M", "unmute" if fm_muted else "mute")]
        elif self.overlay is not None and self.overlay_kind != "airband":
            # Panels carry their own controls; main-view shortcuts do not run here.
            keys = []
        else:
            keys = ui_controls.context_keys(
                profile.key, mode, spectrum_style=self.spectrum_style, show_spectrum=show_spectrum,
                airband=self.overlay is not None and self.overlay_kind == "airband",
                map_mode=self._aircraft_map_mode, width=scr.w, paused=paused,
                muted=fm_muted, ble_hop=ble_hop, continuous=continuous, recording=recording)
        widgets.draw_menu_bar(scr, scr.h - 1, keys, theme.MENU_BG, theme.MENU_FG, theme.CYAN)
        if self.tune_entry is not None:
            t = " tune %s_ MHz " % self.tune_entry
            scr.put(max(2, scr.w - 2 - len(t)), 2, t, theme.BLACK, theme.YELLOW, True, maxw=scr.w - 4)
        elif self.toast and time.monotonic() < self.toast_until:
            # A long message is cut inside the frame, not drawn over its border.
            t = " %s " % self.toast
            scr.put(max(2, scr.w - 2 - len(t)), 2, t, theme.BLACK, theme.YELLOW, True, maxw=scr.w - 4)
        if self.overlay:
            self._refresh_overlay()
            self.overlay.draw(scr)
        scr.flush()

    def _draw_spectrum_area(self, x, y, w, h, mode, band, pano, pano_peak, live, live_peak,
                            pano_f0, pano_f1, live_f0, live_f1, wf_row, aps,
                            centre, peak_hold, connected, err, acquisition, acquired_at=None, waiting="",
                            row_current=False, visible=True):
        scr = self.scr
        if mode in ("PANO", "WIFI"):
            data, peak, f0, f1 = pano, pano_peak, pano_f0, pano_f1
        else:
            data, peak, f0, f1 = live, live_peak, live_f0, live_f1
        cursor = centre
        isometric = self.spectrum_style == "isometric"
        spec_h = max(6, int(h * 0.48))
        if h >= 7:
            spec_h = min(spec_h, h - 2)  # Keep one waterfall line at the minimum terminal size.
        if h >= 16:
            spec_h = min(spec_h, h - 6)
        wf_y = y + spec_h + 1
        wf_h = h - spec_h - 1
        plot_w = w - 6
        kind = "PANO" if mode in ("PANO", "WIFI") else mode
        # History belongs to the acquisition, not the terminal geometry. Keep
        # source bins intact so resizing or switching views cannot erase rows
        # or repeatedly widen narrow peaks through max-resampling.
        source_width = len(data) if data is not None else self.wf.width
        wf_key = (kind, band if kind == "PANO" else "", round(f0, 6), round(f1, 6), acquisition)
        if self.wf_mode != wf_key:
            if self.wf.width != source_width:
                self.wf.resize(source_width)
            else:
                self.wf.clear()
            self._wf_meas_key = None
            self._wf_pending = None
            self._wf_pending_time = None
            self._range_snap = 3
            self.wf_mode = wf_key
            if not row_current:
                # Keep a first row only when its acquisition metadata matches
                # the validated spectrum. Unattributed buffers may be stale.
                wf_row = None
        elif self.wf.width != source_width:
            self.wf.resize(source_width)
            self._wf_meas_key = None
            self._wf_pending = None
            self._wf_pending_time = None
        now = time.monotonic()
        if wf_row is not None:
            # Pace the waterfall at about five rows per second. The engine has
            # already max-held everything since the previous frame, so a burst
            # between draws is not dropped on the way to this slower pace.
            r = widgets.resample_max(np.asarray(wf_row, dtype=float), self.wf.width)
            self._wf_pending = r if self._wf_pending is None or len(self._wf_pending) != len(r) else np.fmax(self._wf_pending, r)
            self._wf_pending_time = now if acquired_at is None else acquired_at
        if self._wf_pending is not None and now - self._wf_last >= WF_ROW_S:
            if self._wf_meas_key is not None and self._wf_meas_key != self._meas_key:
                # Rows of another measurement must not become this one's history.
                self.wf.clear()
            self.wf.push(self._wf_pending, timestamp=self._wf_pending_time)
            self._wf_meas_key = self._meas_key
            self._wf_pending = None
            self._wf_pending_time = None
            self._wf_last = now
        # Compact audio layouts still acquire history while their status takes
        # the plot's space. Restoring the plot must show those received rows.
        if not visible:
            return
        if not isometric and data is not None:
            self._plot = (x + 6, y, plot_w, h, f0, f1)
        readout = history_readout = ""
        if data is None:
            msg = waiting or ("waiting for the radio..." if connected else (err or "connecting to the radio..."))
            message_y, message_h = (y + 1, h - 1) if isometric else (y, spec_h)
            lines = wrap_lines([msg], w - 2)[:message_h]
            top = message_y + (message_h - len(lines)) // 2
            for offset, line in enumerate(lines):
                scr.put(x + max(1, (w - len(line)) // 2), top + offset, line, theme.DIM, maxw=w - 2)
            lo, hi = self.lo_db, self.hi_db
        else:
            pk = peak if peak is not None and peak_hold else None
            lo, hi = self._range(data, pk)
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
            reference = self._reference_mhz
            if isometric:
                self._plot = spectrum_view.draw_isometric(
                    scr, x, y + 1, w, h - 1, data, self.wf, lo, hi, f0, f1,
                    cursor_mhz=cursor, peak=pk, markers=[*carrier_markers, *markers],
                    marks=[p.mhz for p in self.signals[:measure.AXIS_MARKS]],
                    frequency_digits=self.state.profile.frequency_digits, now=now,
                    reference_mhz=reference)
            else:
                cols = widgets.resample_max(data, plot_w)
                peak_cols = widgets.resample_max(pk, plot_w) if pk is not None else None
                widgets.draw_spectrum(scr, x, y, w, spec_h, cols, lo, hi, f0, f1, peak_cols, cursor, markers,
                                      marks=[p.mhz for p in self.signals[:measure.AXIS_MARKS]],
                                      frequency_digits=self.state.profile.frequency_digits,
                                      priority_markers=carrier_markers, reference_mhz=reference)
            if f1 > f0 and len(data) and f0 <= cursor <= f1:
                # The displayed bars max-hold whole frequency intervals. The
                # readout is the source bin at the cursor, not a nearby peak
                # that happens to share its screen column.
                i = spectrum_view.source_bin(len(data), (cursor - f0) / (f1 - f0))
                if np.isfinite(data[i]):
                    readout = "%s %+.0f dB" % (widgets.fmt_mhz(cursor, max(1, self.state.profile.frequency_digits)), data[i])
                    if pk is not None and i < len(pk) and np.isfinite(pk[i]):
                        readout += "  pk %+.0f" % pk[i]
                    if reference is not None and f0 <= reference <= f1:
                        # Cursor minus reference, both from live source bins.
                        j = spectrum_view.source_bin(len(data), (reference - f0) / (f1 - f0))
                        if np.isfinite(data[j]):
                            readout += "  Δ %s %+.0f dB" % (widgets.fmt_delta(cursor - reference), data[i] - data[j])
            elif f1 > f0 and not (f0 <= cursor <= f1):
                readout = "%s outside" % widgets.fmt_mhz(cursor, max(1, self.state.profile.frequency_digits))
            if isometric and f1 > f0 and f0 <= cursor <= f1:
                # The strongest level the displayed history holds at the
                # cursor's source bin, and how long ago it was acquired.
                held = spectrum_view.cursor_history(self.wf, (cursor - f0) / (f1 - f0), now)
                if held is not None:
                    history_readout = "history max %+.0f dB %s ago" % (held[0], spectrum_view.age_text(held[1]))
        if isometric:
            label = " ISOMETRIC | %s | V flat " % mode
            scr.put(x, y, label, theme.TITLE, bold=True, maxw=w)
            # The history readout is the first to go when the header is short.
            for text in ("  ".join(part for part in (readout, history_readout) if part), readout):
                if text and len(label) + len(text) + 2 <= w:
                    scr.put(x + w - len(text) - 1, y, text, theme.VALUE)
                    break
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
        now = time.monotonic()
        history = self._spectrum_history(key, n, now)
        labelled = carriers.label_peaks(db, f0, f1, floor, rtl=self.state.profile.key == "aiov2",
                                        history=history, now=now)
        self.signals = [replace(item.peak, near=self._near_ap(item.peak.mhz, aps), hint=item.hint)
                        for item in labelled]
        chans = list(measurement.channels) if measurement is not None else measure.channel_powers(
            db, f0, f1, measure.band_channels(f0, f1), floor_db=floor)
        self.channels = chans
        self._meas_results = (self.signals, self.channels)

    def _spectrum_history(self, key, n, now):
        """Retained rows of the acquisition being measured, prepared for every peak.

        The waterfall is cleared when the acquisition changes, but that
        happens after this frame's measurement; rows pushed under another
        measurement key must not lend their presence to the new spectrum.
        """
        if key is None or self._wf_meas_key != key or self.wf.width != n or not self.wf.count:
            return None
        rows, times = self.wf.recent(now, measure.ACTIVITY_WINDOW_S)
        if not len(rows):
            return None
        history = measure.RowHistory(rows, times, now, measure.ACTIVITY_WINDOW_S)
        return history if history.finite is not None else None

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
        def count_text(value, columns):
            text = str(value)
            if len(text) <= columns:
                return text
            # Packet totals keep growing; keep abbreviated counts inside
            # their columns so device names and CRC totals stay aligned.
            for scale, suffix in ((1000, "k"), (10 ** 6, "M"), (10 ** 9, "G"), (10 ** 12, "T")):
                text = "%d%s" % (value // scale, suffix)
                if value < scale * 1000 and len(text) <= columns:
                    return text
            return "--"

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
                line = "%-17s %-12s %6.1f %5s %4s  %-10s %s" % (
                    d["addr"], d.get("type", ""), d.get("rssi", 0), count_text(d.get("count", 0), 5),
                    count_text(d.get("crc_ok", 0), 4), vendor, name)
            elif counted:
                line = "%-17s %6.1f %5s %s" % (
                    d["addr"], d.get("rssi", 0), count_text(d.get("count", 0), 5), name)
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
            cleanup.callback(self._aircraft_audio.close)
            if self.aircraft_log is not None:
                cleanup.callback(self.aircraft_log.close)
            if self._owned_output is not None:
                cleanup.callback(self._owned_output.close)
            if "ADSB" in self.state.profile.modes:
                # A later mode switch or first GPS fix can open the map while
                # streaming. Finish its GIL-holding JSON decode beforehand.
                aircraft_map_data.preload()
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
                self._aircraft_audio.cancel()
                self.engine.post("quit")
                if dump:
                    with open(dump, "w") as f:
                        f.write(self.scr.dump_text())
