# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""SPECTRUMHOG terminal application: DOS overlays, themed colours, one engine thread."""
from __future__ import annotations

from collections import deque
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

from . import VERSION
from . import actions, activity, aircraft, aircraft_alerts, aircraft_audio, aircraft_history, aircraft_map, aircraft_map_data, aircraft_sources, aircraft_stats, aircraft_view, audiorec, badge_link, carriers, gps, helptext, listen_channels, logo, measure, navigation, packet_radio, power, panels, sarge, sarge_view, spectrum_view, tetra, theme, ui_controls, video, widgets
from .ac1200 import busy_summary, covered_channels
from .aircraft_voice import ListenTarget
from .aircraft_watch import Watchlist
from .bluetooth import quiet_seconds as bluetooth_quiet_seconds
from .wifi_monitor import bad_checksum_text
from .workspace_views import WorkspaceViews, age_text, bw_colours, ellipsize, fit_clauses, join_fit, table_field
from .engine import (AUDIO_MODES, BLE_ADV, Engine, SIDEBAND_MODES, State, VOICE_MAX_MHZ, VOICE_MIN_MHZ,
                     VOICE_MODES, WIFI24, ble_default_gain, continuous_params, rx_tunable, voice_tune_error, voice_tune_ok)
from .mediatek import LONG_SAMPLES, sample_rate as snapshot_rate
from .proto import clean_text
from .radios import FM_MIN_MHZ, FM_MAX_MHZ, aio_direct_sampling, aio_filter_diagnostics, aio_programmed_bandwidth, bandwidth_text
from .sarge_lines import fault as sarge_fault
from .screen import Screen

WF_ROW_S = 0.2          # waterfall advance; rows between pushes are max-held
PAUSED_REDRAW_S = 1.0   # keep ages and the clock current on a frozen spectrum
INPUT_BATCH_LIMIT = 64  # service the display even during a continuous drag
RECEIVER_KEY_LIMIT = 64
CONTROL_SEQUENCE_LIMIT = 48
PASTE_LIMIT = 256
PASTE_END = b"\x1b[201~"

KEYMAP = {
    "\x1b[A": "UP", "\x1b[B": "DOWN", "\x1b[C": "RIGHT", "\x1b[D": "LEFT", "\x1b[H": "HOME", "\x1b[F": "END",
    "\x1b[1~": "HOME", "\x1b[3~": "DELETE", "\x1b[4~": "END", "\x1b[5~": "PGUP", "\x1b[6~": "PGDN", "\x1bOA": "UP", "\x1bOB": "DOWN",
    "\x1bOC": "RIGHT", "\x1bOD": "LEFT", "\x1bOH": "HOME", "\x1bOF": "END",
    "\x1bOP": "F1", "\x1bOQ": "F2", "\x1bOR": "F3", "\x1bOS": "F4", "\x1b[11~": "F1", "\x1b[12~": "F2",
    "\x1b[13~": "F3", "\x1b[14~": "F4", "\x1b[15~": "F5", "\x1b[17~": "F6", "\x1b[18~": "F7", "\x1b[19~": "F8",
    "\x1b[20~": "F9", "\x1b[21~": "F10", "\x1b": "ESC", "\r": "ENTER", "\n": "ENTER", "\t": "TAB", "\x7f": "BACKSPACE",
    "\x03": "CTRL-C", "\x08": "BACKSPACE", "\x15": "CTRL-U", "\x0c": "CTRL-L", " ": "SPACE",
    "\x1b[Z": "SHIFT-TAB",
    # The Linux console sends F1 to F5 with a second bracket.
    "\x1b[[A": "F1", "\x1b[[B": "F2", "\x1b[[C": "F3", "\x1b[[D": "F4", "\x1b[[E": "F5",
}

def channel_markers(f0: float, f1: float, plot_w: int) -> list:
    """Channel-plan flags for a span: 2.4 GHz primaries with BLE advertising
    channels, or the 5 GHz 20 MHz channels thinned to the columns available.

    A flag needs about seven columns, so a wide panorama labels every n-th
    channel while an 80 MHz snapshot names each channel it contains."""
    if not (math.isfinite(f0) and math.isfinite(f1) and f1 > f0):
        return []
    if f0 < 3000:
        markers = [("ch%d" % ch, mhz, theme.BLUE) for ch, mhz in WIFI24.items() if ch in (1, 6, 11, 13)]
        return markers + [("ble%d" % ch, mhz, theme.PURPLE) for ch, mhz in BLE_ADV.items()]
    if f1 < 5000 or f0 > 6000:
        return []
    in_view = [(ch, mhz) for ch, mhz, _ in measure.WIFI_5 if f0 <= mhz <= f1]
    columns = plot_w * 20.0 / (f1 - f0)
    every = max(1, math.ceil(7 / columns)) if columns > 0 else 1
    return [("ch%d" % ch, mhz, theme.BLUE) for index, (ch, mhz) in enumerate(in_view) if index % every == 0]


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


def receiver_name(profile) -> str:
    """A receiver as the splash and the About panel name it."""
    return {"aiov2": "AIO v2 RTL-SDR", "ac1200": "HackerGadgets AC1200 Wi-Fi",
            "mediatek": "AC1200 RAW80 snapshots"}.get(profile.key, "XIAO ESP32-C5 radio")


def wrap_lines(lines, width):
    """Wrap prose while preserving the colour of overlay section headings."""
    result = []
    for line in lines:
        text, colour = line if isinstance(line, tuple) else (line, None)
        parts = textwrap.wrap(text, width) or [""]
        result.extend((part, colour) if colour is not None else part for part in parts)
    return result


class App(WorkspaceViews):
    def __init__(self, radio_factory, demo: bool = False, size=None, headless: bool = False):
        self.state = State()
        self._data_scroll = 0
        self.lock = threading.Lock()
        self.engine = Engine(radio_factory, self.state, self.lock)
        self.engine.gps_status = self._gps_fix
        self.scr = Screen(out=open(os.devnull, "w") if headless else None)
        self._owned_output = self.scr.out if headless else None
        if size:
            self.scr.resize(size)
        self.headless = headless
        self.demo = demo
        from .elrs import ElrsLink
        self.elrs_link = ElrsLink()
        from .mesh import MeshLink
        self.mesh = MeshLink(demo=demo)
        # The Badger 2040 W link: off until --badge or the badge panel starts it.
        self.badge = badge_link.BadgeLink(self.engine, self.state, self.lock)
        self._battery = power.BatteryMonitor()
        self.sarge = sarge.Sarge()
        self.panel: Optional[panels.Panel] = None
        self._feature_group = None
        self._feature_context = None
        self._feature_signature = None
        self._feature_catalogue = None
        self.wf = widgets.Waterfall(10)
        self._review = self._review_target = None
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
        self._flat_limits = None
        self._range_snap = 3
        self.quit = False
        self.resized = False
        self.frame = 0
        self.fps = 0.0
        self._last_frame = time.monotonic()
        self.toast = ""
        self.toast_until = 0.0
        self._status_notice = False
        self._live_alert = False
        self._notice_bounds = None
        self.tune_entry: Optional[str] = None
        self.tune_error = ""
        self._keybuf = b""
        self._discard_sequence = None
        self._sixel_asked = False   # the terminal has been asked about sixel and has not answered
        self._paste_data = None
        self._paste_tail = b""
        self._paste_overflow = False
        self._tty_active = False
        self._sigwinch_installed = False
        self._plot = None          # (x, y, w, h, f0, f1) of the spectrum hit target
        self._pointer_mhz = None   # last click or drag this frame; posted once
        self._mode_request = None  # intended input context until this command finishes
        self._receiver_request = None  # receiver/profile input waits for the actual handoff
        self._receiver_keys = deque()
        self._draining_receiver_keys = False
        self.signals: list = []
        self.channels: list = []
        self._wifi_selected = None   # (BSSID, MHz) of the highlighted survey row
        self._wifi_scroll = 0
        self._wifi_page = 5          # rows the last survey table showed
        self._wifi_table = None      # last drawn table bounds and row identities
        self._wifi_row_end = 0       # first free column of the table's first row
        self._wifi_select_pending = None  # (narrowed, acknowledgement) of a t still on its way to the engine
        self._wifi_view = "networks" # or "stations" or "handshakes"; Tab cycles while frames are captured
        self._activity = activity.History()  # frames per second by Wi-Fi channel, as waterfall rows
        self._station_selected = None
        self._handshake_selected = None
        self._ble_selected = None    # (address, random) of the highlighted Bluetooth row
        self._ble_scroll = 0
        self._ble_page = 5
        self._ble_table = None
        self._catcher_start = 0       # first requested C5 BLE rank, independent of host Bluetooth
        self._header_pointer = None
        self._workspace_pointer = None  # cells and context that painted the active table
        self._aircraft_selected = None
        self._aircraft_source_request = None  # Picker choice until the engine acknowledges it.
        self._aircraft_source_target = None
        self._aircraft_detail = None
        self._aircraft_scroll = 0
        self._aircraft_sort = "address"
        self._aircraft_filter = "all"
        self.aircraft_watch = Watchlist()
        self.aircraft_db = None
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
        self._aircraft_initial_range = True
        self._aircraft_targets = []
        self._aircraft_table = None  # Last drawn list bounds and row addresses.
        self._aircraft_timeline = None
        self._airband_help = False
        self._airband_saved = False
        self._airband_page = 0
        self._airband_recall = {}  # Keys refer to the channels on the last drawn page.
        self.listen_channels = listen_channels.bundled_channels()
        self.listen_channels_path = None
        self.theme_path = None       # where F9 keeps the chosen theme; the CLI sets it for a terminal session
        self._airband_channels_error = ""
        self.gps_endpoint = ("127.0.0.1", 2947)
        self.video_port = None
        self._gps_client = None
        self._running = False
        self._capture_settings = (int(round(self.state.centre_mhz)), self.state.rate)
        self._occ = self.state.occupancy
        self._visible_meas_key = None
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
        self._sixel_asked = False
        if wanted == "1":
            self.scr.sixel = True
        elif wanted != "0":
            self.scr.out.write("\x1b[c")
            self.scr.out.flush()
            self._sixel_asked = True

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
        buffered = bool(self._keybuf)
        if not buffered:
            ready, _, _ = select.select([self.fd], [], [], timeout)
            if not ready:
                return None
            chunk = os.read(self.fd, 1024 if self._paste_data is not None else 64)
            if not chunk:
                self._discard_sequence = None
                self._paste_data = None
                self._paste_tail = b""
                self._paste_overflow = False
                return "CTRL-C"
            self._keybuf += chunk
        # A busy sixel display can miss every frame deadline. Once a partial
        # key is buffered, still let it collect its suffix or resolve Esc.
        return self._pop_key(0.03 if timeout > 0 or buffered else 0.0)

    def _pop_key(self, wait: float) -> Optional[str]:
        if self._paste_data is not None:
            return self._pop_paste()
        if self._discard_sequence is not None:
            return self._pop_discarded_sequence()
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
        if buf[0] >= 128:
            # A printable key can span several UTF-8 bytes and terminal reads.
            size = 4 if buf[0] >= 0xf0 else 3 if buf[0] >= 0xe0 else 2
            try:
                ch = buf[:size].decode("utf-8")
            except UnicodeDecodeError as exc:
                if exc.reason == "unexpected end of data":
                    fd = getattr(self, "fd", None)
                    if fd is not None and select.select([fd], [], [], wait)[0]:
                        chunk = os.read(fd, 64)
                        if not chunk:
                            self._keybuf = b""
                            return "CTRL-C"
                        self._keybuf += chunk
                        return self._pop_key(0)
                    return None
                self._keybuf = buf[max(1, exc.end):]
                return None
            self._keybuf = buf[size:]
            return ch
        self._keybuf = buf[1:]
        ch = chr(buf[0])
        return KEYMAP.get(ch, ch)

    def _pop_paste(self):
        """Keep pasted text atomic, retaining only a bounded body and marker tail."""
        buf = self._paste_tail + self._keybuf
        self._keybuf = b""
        end = buf.find(PASTE_END)
        if end >= 0:
            data = buf[:end]
            self._keybuf = buf[end + len(PASTE_END):]
            self._paste_tail = b""
        else:
            # A closing marker may be split at any byte across terminal reads.
            tail = next((n for n in range(min(len(buf), len(PASTE_END) - 1), 0, -1)
                         if buf.endswith(PASTE_END[:n])), 0)
            data = buf[:-tail] if tail else buf
            self._paste_tail = buf[-tail:] if tail else b""
        if len(self._paste_data) + len(data) > PASTE_LIMIT:
            self._paste_overflow = True
        room = max(0, PASTE_LIMIT - len(self._paste_data))
        self._paste_data.extend(data[:room])
        if end < 0:
            return None
        payload = None if self._paste_overflow else bytes(self._paste_data)
        self._paste_data = None
        self._paste_overflow = False
        return ("paste", payload)

    def _pop_discarded_sequence(self):
        """Drain an oversized packet through its terminator, retaining no body."""
        mouse = self._discard_sequence == "mouse"
        buf = self._keybuf
        for i, byte in enumerate(buf):
            final = byte in b"Mm" if mouse else 0x40 <= byte <= 0x7e
            if final:
                self._keybuf = buf[i + 1:]
                self._discard_sequence = None
                return self._pop_key(0)
            parameter = byte in b"0123456789;" if mouse else 0x20 <= byte <= 0x3f
            if not parameter:
                # Interrupts and a new Escape still recover from a malformed
                # report; its discarded parameter tail never becomes keys.
                self._keybuf = buf[i:]
                self._discard_sequence = None
                return self._pop_key(0)
        self._keybuf = b""
        return None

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
                if i + 1 > CONTROL_SEQUENCE_LIMIT:
                    return self._pop_key(0)
                if buf[:i + 1] == b"\x1b[200~":
                    self._paste_data = bytearray()
                    self._paste_tail = b""
                    self._paste_overflow = False
                    return self._pop_paste()
                if buf[i] == ord("c") and buf[2:3] == b"?":
                    # Primary device attributes answer the startup probe.
                    self.scr.sixel = b"4" in buf[3:i].split(b";")
                    self._sixel_asked = False
                    return self._pop_key(0)
                key = KEYMAP.get(buf[:i + 1].decode("ascii"))
                return key if key is not None else self._pop_key(0)
            if not 0x20 <= buf[i] <= 0x3f:
                # Keep a real control key or new escape sequence that arrived
                # after a truncated terminal report, especially Ctrl-C.
                self._keybuf = buf[i:]
                return self._pop_key(0)
        if len(buf) > CONTROL_SEQUENCE_LIMIT:
            self._discard_sequence = "control"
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
            # A recognized frame remains atomic across slow terminal reads.
            # Only a standalone Escape uses the short disambiguation timeout.
        return None

    def _pop_mouse(self, wait: float):
        """SGR mouse: Esc [ < btn ; x ; y M/m. One event, or None if it is still arriving."""
        buf = self._keybuf
        for i in range(3, len(buf)):
            if buf[i] in (ord("M"), ord("m")):
                body = buf[3:i]
                self._keybuf = buf[i + 1:]
                if i + 1 > CONTROL_SEQUENCE_LIMIT:
                    return self._pop_key(0)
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
        if len(buf) > CONTROL_SEQUENCE_LIMIT:
            self._discard_sequence = "mouse"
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
            # Keep the framed packet for its delayed suffix. A new Escape or
            # interrupt still recovers immediately if the suffix never arrives.
        return None

    def _mhz_at(self, col: int, row: int):
        box = self._plot
        if not box:
            return None
        x, y, w, h, f0, f1 = box
        if w < 2 or f1 <= f0 or not (x <= col < x + w and y <= row < y + h):
            return None
        return f0 + (col - x) / (w - 1) * (f1 - f0)

    def _click_header(self, col):
        painted = self._header_pointer
        if painted is None:
            return
        cells, profile, mode, panel, targets = painted
        if (cells is not self.scr.cells or profile is not self.state.profile
                or mode != self._input_mode() or panel is not self.panel):
            return
        key = next((key for key, columns in targets.items() if col in columns), None)
        if panel is not None:
            # Only navigate. Closing an editor can discard a draft and
            # closing a live dashboard can stop or retune the receiver.
            if key in ("h", "F1", "/"):
                self.handle_key(key)
            elif key == "Esc" and panel.kind in (*actions.ORDINARY_PANELS, "features",
                                                  "feature_search", "aircraft_search"):
                self.handle_key("ESC")
        elif key in ("/", "F7", "h"):
            self.handle_key(key)
        elif key:
            # The first shortcut in a group identifies its workflow. Browse
            # that group without dispatching a mode change or a Quit click.
            action = actions.resolve(actions.snapshot(self), key.partition("/")[0])
            if action and action.launch:
                self._feature_group = action.group
                self.handle_key("/")

    def _handle_mouse(self, btn: int, x: int, y: int, down: bool):
        # SIGWINCH marks a pending resize; screen dimensions and pointer
        # targets still describe the old frame until draw() rebuilds them.
        if self.resized or self.scr.w < 40 or self.scr.h < 12 or self._receiver_request is not None:
            return
        if down:
            self.sarge.idle_since = time.monotonic()
            # A second click can arrive before the first dismissal is
            # painted. Never tune through a picture still on the screen.
            if self.panel is None and self.sarge.contains(x - 1, y - 1):
                if self.sarge.until is not None and btn & ~0b11100 == 0:
                    self.handle_key(self.sarge.targets.get((x - 1, y - 1), "O"))
                return
            if self.sarge.until is not None:
                self.sarge.close(self.sarge.idle_since)
        if self._notice_bounds is not None:
            cells, left, top, width, height = self._notice_bounds
            if (cells is self.scr.cells and left <= x - 1 < left + width
                    and top <= y - 1 < top + height):
                return
        if self.tune_entry is not None or not down:
            return
        kind = btn & ~0b11100  # drop shift, alt, ctrl
        if y == 1 and kind == 0:
            self._click_header(x - 1)
            return
        if self.panel is not None:
            self.panel.handle_mouse(btn, x - 1, y - 1, down)
            return
        mode = self._input_mode()
        if kind in (64, 65) and (mode in ("ADSB", "BLE", "DATA") or self._list_view(mode=mode)):
            self.handle_key("UP" if kind == 64 else "DOWN")
            return
        if mode == "ADSB":
            if kind in (0, 32):
                col, row = x - 1, y - 1
                if kind == 0 and self._aircraft_source_target:
                    cells, left, top = self._aircraft_source_target
                    if cells is self.scr.cells and top == row and left <= col < left + len("u source"):
                        self.handle_key("u")
                        return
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
        if self._list_view(mode=mode):
            # A resize, panel or queued view change can leave old row bounds
            # behind. Only the table actually painted in this context owns
            # coordinates; keyboard and wheel navigation remain relative.
            painted = self._workspace_pointer
            if (kind != 0 or painted is None or painted[0] is not self.scr.cells
                    or painted[1:] != (self.state.profile.key, self._input_mode(), self._wifi_view)):
                return
            if self.state.mode == "BLE":
                if self._ble_table:
                    left, top, width, identities = self._ble_table
                    col, row = x - 1, y - 1
                    if left <= col < left + width and 0 <= row - top < len(identities):
                        self._ble_selected = identities[row - top]
            elif self._wifi_table:
                left, top, width, identities = self._wifi_table
                col, row = x - 1, y - 1
                if left <= col < left + width and 0 <= row - top < len(identities):
                    if self._wifi_view == "stations":
                        self._station_selected = identities[row - top]
                    elif self._wifi_view == "handshakes":
                        self._handshake_selected = identities[row - top]
                    else:
                        self._wifi_selected = identities[row - top]
            return
        if self._review_target is not None and kind in (0, 32):
            cells, left, row = self._review_target
            index = x - 1 - left
            if cells is self.scr.cells and y - 1 == row and 0 <= index < len(self._review.frames):
                self._review.select(index)
                return
        if kind in (64, 65):
            self.handle_key("RIGHT" if kind == 64 else "LEFT")
            return
        if kind not in (0, 32):
            return
        mhz = self._mhz_at(x - 1, y - 1)
        if mhz is not None:
            profile = self.state.profile
            mhz = profile.grid_snap(mhz)
            self._pointer_mhz = round(mhz, profile.frequency_digits)

    def browse_trace(self, key):
        with self.lock:
            s = self.state
            if not (s.mode == "LIVE" and s.paused and s.live_history):
                return
            frames = tuple(s.live_history)
        review = self._paused_traces(frames)
        review.select(len(frames) - 1 if key == "BACKSPACE" else review.index + (-1 if key == "UP" else 1))

    def _paused_traces(self, frames):
        if not frames:
            self._review = None
        elif self._review is None or self._review.frames[-1] is not frames[-1]:
            self._review = spectrum_view.TraceReview(frames)
        return self._review

    def _flush_pointer_tune(self):
        if self._pointer_mhz is not None:
            # Adjacent drag events coalesce, but a later keyboard command
            # must follow the tune. State may lag earlier queued commands.
            self.engine.post("centre", self._pointer_mhz)
            self._pointer_mhz = None

    def _list_view(self, profile=None, mode=None):
        """True while a table of decoded observations owns the main view."""
        profile = self.state.profile if profile is None else profile
        mode = self.state.mode if mode is None else mode
        return actions.list_view(profile, mode)

    def _input_mode(self):
        if self._mode_request is not None:
            mode, done = self._mode_request
            if not done.is_set():
                return mode
            self._mode_request = None
        return self.state.mode

    def _post_receiver_next(self):
        self._wait_for_receiver(self.engine.post("receiver_next"))

    def _wait_for_receiver(self, done):
        # A receiver can restore a different mode, and a failed handoff can
        # keep the source profile. Resolve buffered keys after its receipt.
        self._receiver_request = done
        self._pointer_mhz = self._plot = None
        self._header_pointer = None
        self._workspace_pointer = None

    def _drain_receiver_keys(self):
        if self._receiver_request is not None:
            if not self._receiver_request.is_set():
                return
            self._receiver_request = self._mode_request = None
        if self._draining_receiver_keys:
            return
        self._draining_receiver_keys = True
        try:
            while self._receiver_keys and self._receiver_request is None and not self.quit:
                self.handle_key(self._receiver_keys.popleft())
        finally:
            self._draining_receiver_keys = False

    def _post_mode(self, mode, key=None):
        command = ("control", (key,)) if key else ("mode", (mode,))
        self._post_mode_commands(mode, (command,))

    def _post_mode_commands(self, mode, commands):
        """Release cue playback before any command can change receiver mode."""
        if mode != "ADSB" and not self._aircraft_audio.cancel(wait=True):
            self.say("Aircraft sound output still closing; retry the mode change")
            return False
        # State can still describe the previous view while the receiver stops
        # streaming. Retire this intent by acknowledgement, not by matching a
        # mode value: a queued round trip can end at the already visible mode.
        for command, args in commands:
            done = self.engine.post(command, *args)
        self._mode_request = (mode, done)
        return True

    # ------------------------------------------------------------ actions
    def set_theme(self, name):
        """Repaint in another colour theme and keep the choice for later sessions.

        A global control: it works inside panels and during a receiver
        change, so it neither takes the state lock nor posts a command.
        """
        theme.apply(name)
        self.scr.invalidate()
        note = ""
        if self.theme_path is not None:
            try:
                theme.write_saved(name, self.theme_path)
            except OSError as exc:
                note = " (not saved: %s)" % (exc.strerror or exc)
        self.say("Theme: %s%s" % (theme.label(), note), log=False)

    def say(self, text: str, seconds: float = 2.0, *, log: bool = True, status: bool = False,
            live_alert: bool = False):
        """Show brief feedback and retain its full text in the session log."""
        self.toast = text
        self._status_notice = status
        self._live_alert = live_alert
        self.toast_until = time.monotonic() + max(seconds, min(6.0, len(text) / 25))
        if log:
            self.engine.log("UI: " + text)

    def _survey_lines(self):
        with self.lock:
            s = self.state
            band, channel, dwell = s.survey_band, s.survey_channel, s.survey_dwell_ms
            native = actions.card_scans(s.profile, s.wifi_enabled)
            hopping = s.profile.monitor_hop
            supported = hopping or "SURVEYCHAN" in (s.wifi_caps if s.wifi_enabled else s.radio_caps)
            connected = s.wifi_connected if s.wifi_enabled else s.connected
            scope = s.survey_scope
            wifi_error = s.wifi_error
            sampled = s.survey_time
            controls = actions.Snapshot.from_state(s, owner="survey")
        lines = [
            "Band:     %s" % {0: "all bands" if native else "both bands",
                                   2: "2.4 GHz", 5: "5 GHz", 6: "6 GHz"}[band],
            "Channel:  %s" % (str(channel) if channel else "all"),
            "Dwell:    %d ms per channel%s" % (dwell, " requested" if native else ""),
            "", "   ".join(text for text, _ in actions.panel_hints(controls, "settings")),
            "%s: %s" % ("Scope" if hopping else "Last scan", scope or "none"),
        ]
        if s.wifi_enabled:
            receiver = "AIO" if s.profile.key == "aiov2" else s.profile.key.upper()
            lines += ["AC1200: " + self._wifi_status_text(), receiver + " reception continues during scans."]
            if sampled:
                lines.append("Saved observations: %ds old" % max(0, int(time.time() - sampled)))
            if wifi_error:
                lines.append("Wi-Fi error: " + clean_text(wifi_error, 300))
        if native and not hopping:
            lines += ["Country rules limit the channels. This driver times its scans "
                      "itself and does not use the requested dwell.",
                      "Scanning leaves the interface in its existing mode."]
        if hopping:
            lines += ["The frame receiver hops these channels and dwells on each;",
                      "a single channel is a hold."]
            if s.profile.key == "mediatek":
                lines.append("6 GHz is outside this driver's plan.")
            elif len(s.receiver_profiles) > 1:
                lines.append("The interface is in monitor mode while this receiver is selected; "
                             "F3 or exit restores managed mode.")
            else:
                lines.append("This session holds the interface in monitor mode; "
                             "managed mode is restored on exit.")
        if connected and not supported:
            lines.append("Single-channel scan needs SURVEYCHAN firmware.")
        return wrap_lines(lines, max(20, min(self.scr.w - 4, 66) - 4))

    def _wifi_status_text(self):
        """Compact companion state; errors never overwrite the tuned receiver's status."""
        with self.lock:
            s = self.state
            connected, running, error = s.wifi_connected, s.survey_running, s.wifi_error
            sampled, count = s.survey_time, len(s.aps)
            idle = s.wifi_status.get("idle", False)
        age = "%ds" % max(0, int(time.time() - sampled)) if sampled else ""
        if running:
            return "scanning" + ("; saved " + age if age else "")
        if error:
            return "error" + ("; saved " + age if age else "")
        if idle:
            return "idle" + ("; saved " + age if age else "")
        if not connected:
            return "connecting" + ("; saved " + age if age else "")
        return "%d APs, %s" % (count, age) if sampled else "ready"

    def _radio_lines(self):
        with self.lock:
            s = self.state
            connected, device, fw, temperature = s.connected, s.device, s.fw, s.temperature
            caps, status = s.radio_caps, dict(s.radio_status)
            lane = s.snapshot_lane
            updated, error, led = s.radio_status_time, s.radio_status_error, s.led_on
            profile, gain_values = s.profile, s.gain_values
            ppm = s.freq_correction_ppm
            gain, auto_index, level = s.gain, s.rf_gain_index, s.rf_level_dbfs
            estimate, voters, mode = s.rf_ppm_estimate, s.rf_ppm_channels, s.mode
            bandwidth, centre = s.bandwidth, s.centre_mhz
            wifi_enabled, wifi_device, wifi_error = s.wifi_enabled, s.wifi_device, s.wifi_error
            wifi_status = dict(s.wifi_status)
            receiver_status = s.receiver_status
            receiver_profiles = s.receiver_profiles
            monitor, bt_status, lora_summary = dict(s.wifi_monitor), dict(s.bt_status), dict(s.lora)
            busy = dict(s.wifi_busy)
        observers = []
        if monitor:
            observers.append("Frames: %s" % (
                "capture failed: " + clean_text(monitor["error"], 120) if monitor.get("error") else
                "%d read via %s, %.0f/s%s" % (monitor.get("frames", 0), monitor.get("source") or "capture tool",
                                              monitor.get("rate", 0.0), bad_checksum_text(monitor))
                if monitor.get("running") else "reader starting"))
        busiest = busy_summary(busy, time.time())
        if busiest:
            observers.append("Channel busy: " + busiest)
        if bt_status:
            quiet = bluetooth_quiet_seconds(bt_status)
            observers.append("Bluetooth: %s" % (
                clean_text(bt_status["error"], 120) if bt_status.get("error") else
                "passive %s scan on %s, %d reports%s" % (
                    bt_status.get("scan") or "LE", bt_status.get("controller", "hci"), bt_status.get("reports", 0),
                    ", none for %d s" % quiet if quiet else "")
                if bt_status.get("running") else "reader not running"))
        elif profile.key == "ac1200" and profile.monitor_hop:
            observers.append("Bluetooth: passive scan starts with this listen")
        elif profile.key in ("mediatek", "ac1200"):
            observers.append("Bluetooth: starts when its view (4) opens")
        chirps = self._lora_text(lora_summary)
        if chirps:
            observers.append("2.4 GHz chirps: " + chirps)
        if profile.key == "mediatek":
            lines = [device if connected else "No AC1200 snapshot receiver connected",
                     "Receiver: %s" % receiver_status,
                     "Driver: %s" % (fw or "snapshot-only mt7921u"),
                     "Acquisition: frozen-ring snapshots; gaps between captures",
                     "Sample rate: %g MS/s" % (profile.rates[0] / 1_000_000),
                     "Levels: %s" % profile.level_reference,
                     "Format: CS16, 14 valid bits. Spectrum lane %d. Save either or both." % lane,
                     "Max FFT: %d points" % (LONG_SAMPLES if "SNAPSHOT_ABI2" in caps else profile.snapshot_samples),
                     "Bands: 2.4 GHz (2402-2482, needs driver ABI 2) and 5 GHz (5035-5935)",
                     "Interface: %s" % status.get("interface", "--"),
                     "Snapshot: %s" % status.get("snapshot", "waiting for capture"),
                     *observers,
                     "Other receivers: %s" % (", ".join(p.key for p in receiver_profiles if p.key != profile.key) or "none")]
            if error:
                lines.append(clean_text(error, 200))
            return wrap_lines(lines, max(20, self._radio_overlay_width(profile) - 4))
        if profile.key == "ac1200":
            monitor = profile.monitor_hop
            lines = [device if connected else "No AC1200 connected", "Driver: %s" % (status.get("driver") or fw or "mt7921u"),
                     "Interface: %s   PHY: %s" % (status.get("interface", "--"), status.get("phy", "--")),
                     "USB identity: %s" % status.get("usb_id", "--"),
                     "Available bands: %s" % status.get("bands", "pending"),
                     "Available scan channels: %s" % status.get("channels", "--"),
                     "Mode: %s" % status.get("scan_type", "passive scan; interface mode is preserved"),
                     *(("Receive chains: %s" % status["antennas"],) if status.get("antennas") else ()),
                     *(("Chip temperature: %.0f C (the driver's sensor)" % temperature,)
                       if temperature is not None else ()),
                     "Dwell: hog times each tuning itself; a retune takes about 15 ms" if monitor else
                     "Dwell: the driver times its scans itself and does not use a requested dwell",
                     "Data: decoded Wi-Fi frames and driver RSSI in dBm" if monitor else
                     "Data: decoded Wi-Fi advertisements and driver RSSI in dBm",
                     *observers,
                     "Stations come from received frames. EAPOL handshakes do too, and keep the nonce, MIC, key data and PMKID. Spectrum and video need the snapshot session." if monitor else
                     "Spectrum and video need the snapshot session; stations need it or --monitor.",
                     *(("Other receivers: %s (F3 switches; managed mode is restored first)" % ", ".join(
                         p.key for p in receiver_profiles if p.key != profile.key),)
                       if monitor and len(receiver_profiles) > 1 else ()),
                     "Status sampled: %s" % (time.strftime("%H:%M:%S", time.localtime(updated)) if updated else "pending")]
            if error:
                lines += [clean_text(error, 200)]
            return wrap_lines(lines, max(20, self._radio_overlay_width(profile) - 4))
        if profile.key == "aiov2":
            direct = not connected or "HF_DIRECT" in caps
            direct_path = connected and aio_direct_sampling(mode, centre, caps)
            if direct_path:
                remembered = ("hardware AGC" if gain is None and auto_index is None
                              else gain_label(gain, gain_values, auto_index))
                peak = "; ADC peak %.1f dBFS" % level if level is not None else ""
                gain_line = ("Gain: tuner bypassed in HF direct sampling; %s returns with the tuner%s"
                             % (remembered, peak))
            elif gain is None and auto_index is not None:
                gain_line = "Gain: %s on the %s stream, ADC peak %s" % (
                    gain_label(gain, gain_values, auto_index), "airband" if mode == "ADSB" else mode,
                    "%.1f dBFS" % level if level is not None else "--")
            elif gain is None:
                gain_line = "Gain: hardware AGC for snapshots. Hog steps the tuner on continuous streams."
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
                     aio_filter_diagnostics(mode, bandwidth, bypass=direct_path),
                     "Frequency correction: %s" % ("%+d ppm" % ppm if connected and ppm is not None else "-- (receiver not ready)"),
                     error_line,
                     "Tuner gain: %d steps" % len(gain_values), gain_line]
            if error:
                lines += [clean_text(error, 100)]
            if wifi_enabled:
                lines += ["", "AC1200 companion: " + self._wifi_status_text(),
                          "Wi-Fi interface: %s" % (wifi_status.get("interface") or wifi_device or "pending"),
                          "Wi-Fi driver: %s   USB: %s" % (wifi_status.get("driver", "pending"), wifi_status.get("usb_id", "--")),
                          "Wi-Fi bands: %s; %s enabled channels" % (wifi_status.get("bands", "pending"), wifi_status.get("channels", "--")),
                          *(("Wi-Fi chip temperature: %.0f C" % wifi_status["temperature_c"],)
                            if isinstance(wifi_status.get("temperature_c"), (int, float)) else ()),
                          "W lists its networks; scanning and the scan scope are in that list.",
                          "Wi-Fi scans leave AIO tuning and playback running."]
                if wifi_error:
                    lines.append("Wi-Fi error: " + clean_text(wifi_error, 300))
            return wrap_lines(lines, max(20, self._radio_overlay_width(profile) - 4))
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
        return wrap_lines(lines, max(20, self._radio_overlay_width(profile) - 4))

    def _radio_overlay_width(self, profile):
        """Panel width for the diagnostics of `profile`; its lines wrap to the same body."""
        return min(self.scr.w - 4, 76 if profile.key in ("ac1200", "mediatek") else 66)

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

    def _capture_lines(self, samples, lane, width):
        with self.lock:
            profile = self.state.profile
            rate = 0 if self.state.mode in (*AUDIO_MODES, "ADSB", "TETRA", "DATA") else self.state.rate
            if self.state.mode == "ADSB":
                rate = aircraft_sources.SOURCES[self.state.aircraft_source].rate_key
            self._capture_settings = (round(self.state.centre_mhz, profile.frequency_digits), rate)
        centre, rate = self._capture_settings
        frequency = widgets.fmt_mhz(centre, profile.frequency_digits)
        if profile.key == "mediatek":
            hz = snapshot_rate(width)
            extended = "SNAPSHOT_ABI2" in self.state.radio_caps
            lines = ["%s at %g MS/s" % (frequency, hz / 1e6),
                     "l lane %s   %s%d MHz" % (lane, "b " if extended else "", width),
                     "%s%d samples%s, %.1f us" % ("n " if extended else "", samples,
                                                   "/lane" if lane == "both" else "", samples * 1e6 / hz),
                     "captures/*.cs16 + .sigmf-meta"]
            if self.scr.h > 12:
                lines.append("One ring, not a continuous recording")
        else:
            lines = ["Snapshot at %s, rate %g MS/s" % (frequency, profile.rates.get(rate, rate) / 1_000_000),
                     "%d samples -> captures/*.cs8 + .sigmf-meta" % samples]
        return wrap_lines(lines, max(20, self.scr.w - 10))

    def _about_lines(self):
        """The mark, and what this program and this session are."""
        with self.lock:
            active = self.state.profile
            others = [profile for profile in self.state.receiver_profiles if profile.key != active.key]
        text = [
            ("SPECTRUMHOG %s" % VERSION, theme.OVERLAY_TITLE),
            ("© 2026 0ct0/0ct0sec.github.com", theme.MENU_HOT),
            "A spectrum analyser and Wi-Fi survey terminal for the ClockworkPi uConsole.",
            "",
            "Receiver  %s" % receiver_name(active),
            # The session's other receivers, which F3 selects.
            *("%-10s%s" % ("" if index else "Also", receiver_name(profile)) for index, profile in enumerate(others)),
            "Theme     %s" % theme.label(),
            # The second head, when the session serves one; F5 has the rest.
            *(["Badge     %s" % badge_link.summary(self.badge.status())] if self.badge.running else []),
            "",
            ("GPL-3.0-or-later (LICENSE, NOTICE)", theme.MENU_FG),
        ]
        # A panel's page is the screen less its frame, its margins and the bars: eight rows.
        return widgets.mark_lines(text, max(20, self.scr.w - 10), cell_px=self.scr.cell_px, page=self.scr.h - 8,
                                  inks=widgets.contour_inks(self._last_frame))

    @property
    def overlay(self):
        """The active renderer; controller state belongs to ``panel``."""
        return self.panel.view if self.panel is not None else None

    @property
    def overlay_kind(self):
        return self.panel.kind if self.panel is not None else ""

    def open_overlay(self, kind: str, mhz: Optional[float] = None):
        if kind == "help" and self.panel is not None and self.panel.kind == "help":
            self.panel.refresh()
            return
        candidate = panels.create(self, kind, mhz)
        if candidate is None:
            return
        self._header_pointer = None
        self._workspace_pointer = None
        self._aircraft_source_target = None
        if self.panel is not None:
            if (kind == "help" or (kind == "feature_search" and self.panel.kind == "features")
                    or (kind == "airband" and self.panel.kind == "aircraft")):
                candidate.parent = self.panel
            else:
                self.panel.close("replace")
        self.panel = candidate
        candidate.open()

    def _feature_groups(self):
        # Display the committed receiver state, while dispatch separately uses
        # pending mode acknowledgements. Capture every label from one snapshot.
        with self.lock:
            s = actions.Snapshot.from_state(self.state, spectrum_style=self.spectrum_style,
                                           **self._aircraft_controls(),
                                           labels=self.show_labels, map_mode=self._aircraft_map_mode,
                                           altitude_colours=self._aircraft_altitude_colours,
                                           coverage=self._aircraft_coverage)
        hf_bypass = aio_direct_sampling(s.mode, s.centre_mhz, s.radio_caps)
        signature = (s.profile.key, s.mode, s.band, s.paused, s.muted, s.peak_hold, s.recording, s.denoise,
                     s.continuous, s.gain is None, s.bandwidth, hf_bypass, s.ble_hop, s.spectrum_style,
                     s.labels, s.aircraft_source, s.mixed_traffic, s.map_mode, s.altitude_colours, s.coverage, s.wifi_enabled,
                     bool(s.survey_channel), s.trigger_db is not None)
        if signature != self._feature_signature:
            self._feature_catalogue = navigation.feature_groups(
                s, spectrum_style=s.spectrum_style, labels=s.labels, map_mode=s.map_mode,
                altitude_colours=s.altitude_colours, coverage=s.coverage)
            self._feature_signature = signature
        return self._feature_catalogue

    def _validate_panel(self):
        panel = self.panel
        if panel is not None and panel.invalidates_on_change and not panel.valid():
            panel.close("invalid")

    def _refresh_overlay(self):
        """Reflow the active controller without repeating opening effects."""
        self._validate_panel()
        if self.panel is not None:
            self.panel.refresh()

    def _refresh_radio_overlay(self):
        # The AC1200 diagnostics are sentences; wrapped for a wider body than
        # the panel had, they lost their last words at its edge.
        self.overlay.width = self._radio_overlay_width(self.state.profile)
        self.overlay.lines = self._radio_lines()

    def _refresh_ap_overlay(self):
        """Keep one row per frozen network while making room for its name."""
        self.overlay.width = min(self.scr.w - 4, 80)
        body_width = self.overlay.width - 4
        if not self.panel.items:
            status = ("No networks observed in the last scan." if self.state.survey_time
                      else "No survey yet.")
            next_step = "r scans with the saved scope." if self.state.wifi_enabled else "Esc, then 5 to scan."
            self.overlay.lines = wrap_lines([status, "", next_step], body_width)
            return
        if body_width >= 55:
            lines = ["%-17s %6s %5s %4s  %s" % ("BSSID", "MHz", "dBm", "BW", "SSID")]
            native = actions.native_wifi(self.state.profile, self.state.wifi_enabled)
            lines += ["%-17s %6d %5d %4s  %s" % (a[0], a[1], a[2], "--" if native and not a[3] else a[3],
                                                a[4] or "(hidden)") for a in self.panel.items]
        else:
            lines = [" MHz  dBm SSID"]
            lines += ["%4d %4d %s" % (a[1], a[2], a[4] or "(hidden)") for a in self.panel.items]
        self.overlay.lines = [ellipsize(line, body_width) for line in lines]

    def _refresh_signal_overlay(self):
        """Reflow the frozen selection list; each carrier keeps exactly one row."""
        width = min(self.scr.w - 4, 96)
        body = width - 4
        self.overlay.width = width
        if not self.panel.items:
            lines = (["Use spectrum mode for signals.", "", "Esc, then 3 for live spectrum."]
                     if self.state.mode == "BLE" else
                     ["Nothing above the noise floor.", "", "Esc, then s to refresh."])
            self.overlay.lines = wrap_lines(lines, body)
            return
        header = "%2s %9s %-10s" % ("#", "MHz", "type")
        if body >= 40:
            header += " %5s %4s" % ("dB", "snr")
        if body >= 50:
            header += " %7s" % "MHz wid"
        if body >= 62:
            header += "  near"
        lines = [header]
        for i, p in enumerate(self.panel.items, 1):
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
        # Details retain the original frozen list and its scroll position.
        self.panel = panels.SignalInfoPanel(self, peak=peak, parent=self.panel)
        self.panel.open()

    def _refresh_signal_info(self):
        p = self.panel.peak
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
                        error=s.error, tune_entry=self.tune_entry, tune_cursor=self.tune_cursor,
                        tune_error=self.tune_error,
                        notice=self.toast if time.monotonic() < self.toast_until else "")
            best = s.vtx_scan_best
            if best:
                label = video.channel_label(best[0])
                view["scan_best"] = "Strongest carrier: %s%s %+.0f dB" % (
                    "%s " % label if label else "", widgets.fmt_mhz(best[0]), best[1])
            if s.profile.key == "mediatek":
                view.update(self._vtx_snapshot_view(snap, s.vtx_period_us, s.vtx_hits, s.vtx_lo_mhz, s.vtx_scanning))
            controls = actions.Snapshot.from_state(s, owner="vtx", width=min(self.scr.w - 4, 116))
        view["footer_hints"] = actions.panel_hints(controls)
        self.overlay.view = view

    @staticmethod
    def _vtx_snapshot_view(snap, period, hits, centre, scanning):
        """Overlay wording for a receiver that measures line sync per capture."""
        timed = snap.sync_rows if snap is not None else 0
        telemetry = [
            "CAPTURE EVIDENCE",
            "Captures with line sync: %d of 8" % timed,
            "Line period: %s" % ("%.3f us" % period if period else "--"),
            "Lines sampled: %d (%.0f/s)" % ((snap.lines, snap.lines_per_s) if snap is not None else (0, 0)),
            "Tip / blank: %s kHz" % ("%+d / %+d" % (snap.tip_khz, snap.blank_khz) if timed else "-- / --"),
            "", "{rf}", "{age}",
            "AGC / 80 MS/s / 410 us captures",
            "Tuned %s" % widgets.fmt_mhz(centre or 0.0),
            "", "Lines are shown as sampled,", "newest last: not a picture.",
        ]
        if hits:
            now = time.time()
            telemetry += ["", "LINE SYNC FOUND"]
            telemetry += ["%d %s %s %s" % (hit[0], hit[1] or "", hit[2], age_text(now - hit[4]) + " ago")
                          for hit in sorted(hits, key=lambda hit: -hit[4])[:6]]
        return dict(telemetry=telemetry, stale_s=1.5, stretch=True, sync_name="line sync",
                    acquisition="scanning every preset, five tunings per pass" if scanning
                    else "captures with line sync %d/8 (three needed)" % timed,
                    compact="sync %d/8 / period %s" % (timed, "%.2f us" % period if period else "--"))

    def _refresh_airband_overlay(self):
        s = self.state
        with self.lock:
            mhz, listening = s.aircraft_comms_mhz, s.aircraft_listen
            radio = aircraft_sources.SOURCES[s.aircraft_source]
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
            controls = actions.Snapshot.from_state(s, owner="airband", saved=self._airband_saved)
        panel = self.overlay
        panel.reset()
        panel.width = min(self.scr.w - 4, 96)
        columns, rows = panel.width - 4, min(21, self.scr.h - 6)
        wide = columns >= 60

        def button(key, **options):
            return actions.button_tuple(controls, key, wide=wide, **options)

        dashboard = rows >= 12
        retained = audiorec.duration_text(buffer_seconds) + "/5:00" if buffering else "off"
        playback = "LIVE" if replay_seconds is None else "REPLAY -" + audiorec.duration_text(replay_seconds)
        if columns >= 80:
            panel.title = "AIRBAND LISTEN / %s PAUSED | %s | BUF %s" % (radio.label, playback, retained)
        elif wide:
            panel.title = "%s | BUF %s | %s PAUSED" % (playback, retained, radio.label)
        else:
            # Six body rows must still fit at 40x12. Keep the buffer amount
            # and replay state in the title instead of hiding a scan result.
            panel.title = "%s %s | %s PAUSED" % (
                "LIVE" if replay_seconds is None else "REPLAY", retained if buffering else "BUF off", radio.label)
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
            help_lines = helptext.wrap(helptext.context_lines(controls) + [
                "File: %s" % self.listen_channels.path,
                "Custom file: --airband-channels FILE. Default user file: %s" % listen_channels.default_path(),
            ], columns)
            capacity = max(1, rows - 2)
            pages = max(1, math.ceil(len(help_lines) / capacity))
            page = self._airband_page % pages
            for line in help_lines[page * capacity:(page + 1) * capacity]:
                text, colour = line if isinstance(line, tuple) else (line, theme.OVERLAY_FG)
                panel.line(text, colour)
            panel.actions([button('TAB', label="keys %d/%d" % (page + 1, pages)), button('?', variant="back")])
        else:
            status = self._airband_channels_error if self._airband_saved and self._airband_channels_error else status
            panel.line(status, theme.YELLOW if error or paused or not connected or stale
                       or (self._airband_saved and self._airband_channels_error) else theme.OVERLAY_FG)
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

            # The same dock owns both lists. Reserve a section heading, a
            # channel and its pager before spending any rows on extra controls.
            warning = dashboard and wide and rows >= 18
            if dashboard:
                control_rows = max(0, rows - len(panel.lines) - 3 - int(warning))
                panel.controls(button, rows=control_rows, scan=scan, skipped=skipped,
                               buffering=buffering, wide=wide)
                if self._airband_saved:
                    summary = "SAVED CHANNELS | " + self.listen_channels.name
                else:
                    summary = "SCAN HITS"
                    if scan:
                        summary = ("SCAN HITS | " if wide else "") + "%s %d/%d  %d locked out" % (
                            scan_label, scan_position, scan_total, len(skipped))
                    elif skipped:
                        summary += " | %d locked out" % len(skipped)
                panel.line(summary, theme.CYAN, "section")
                if self._airband_saved and wide and rows - len(panel.lines) - int(warning) >= 4:
                    panel.line("   %-14s %-10s %s" % ("CARRIER MHz", "CHANNEL", "NAME"), theme.MENU_FG)
            # Short panels retain one complete channel plus navigation. Saved
            # channels get the same audio readouts instead of a separate page.
            listing = self.listen_channels
            channels = listing.channels if self._airband_saved else hits
            capacity = max(1, min(8, rows - len(panel.lines) - 1 - int(warning)))
            pages = max(1, math.ceil(len(channels) / capacity))
            page = self._airband_page % pages
            start = page * capacity
            for index, item in enumerate(channels[start:start + capacity]):
                if self._airband_saved:
                    key = str(index + 1)
                    channel = item.frequency_mhz
                    tuned = channel == mhz
                    carrier = airband_text(channel).removesuffix(" MHz")
                    if wide:
                        line = "%s%s %-14s %-10s %s" % (
                            key, ">" if tuned else " ", carrier, item.channel or "-", item.name)
                    else:
                        line = "%s%s %s %s" % (key, ">" if tuned else " ", carrier, item.name)
                    locked = False
                else:
                    key = str(start + index + 1)
                    channel, strength, heard_at = item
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
                self._airband_recall[key] = channel
                panel.line(line, theme.DIM if locked else theme.VALUE if tuned else theme.OVERLAY_FG,
                           "tuned" if tuned else None, key)
            if not channels:
                if self._airband_saved:
                    empty = "No saved channels; R reloads."
                else:
                    empty = ("No scan hits yet; reception paused." if paused else
                             "No scan hits yet; receiver offline." if not connected else
                             "No scan hits recorded." if error else
                             "Scanning 118-137 MHz; no hits yet." if scan else "No scan hits yet. Tune or start a scan.")
                    if not dashboard and not (paused or error or not connected or scan):
                        empty = "No hits: s activity / v speech"
                panel.line(empty, theme.MENU_FG)
                if capacity >= 2 and not self._airband_saved:
                    panel.line("121.500 MHz: emergency; routine traffic is rare." if mhz == 121.5 else
                               "Hits show received channels, not station identities.", theme.MENU_FG)
            if dashboard:
                while len(panel.lines) < rows - 1 - int(warning):
                    panel.line("")
            if warning:
                panel.line("One tuner: %s decoding paused; aircraft keep aging." % radio.tuning, theme.MENU_FG)
            if dashboard:
                navigation = [button('TAB', label="Page %d/%d" % (page + 1, pages))]
                if self._airband_saved:
                    navigation.append(button('R'))
                panel.actions(navigation, prefix="1-8 / click tune" if wide else "")
            else:
                panel.actions([button('p'), button('TAB', label="%d/%d" % (page + 1, pages)), button('?')])
        panel.recall = dict(self._airband_recall)
        self.panel.painted = actions.painted_actions(controls, panel.recall)
        panel.height = len(panel.lines) + 4
        panel.footer = ("MHz %s Enter/Esc" % widgets.frequency_entry(self.tune_entry, self.tune_cursor) if self.tune_entry is not None
                        else "  ".join(text for text, _ in actions.panel_hints(controls)))
        panel.close_key = None if self.tune_entry is not None else actions.resolve(controls, "ESC").key
        if self.tune_entry is not None and self.tune_error:
            # Keep both the editable footer and its validation visible, even
            # when inline help or a receiver error owns the usual status row.
            for index, line in enumerate(wrap_lines([self.tune_error], columns), 1):
                if index >= len(panel.lines):
                    break
                panel.lines[index] = (line, theme.WARN)
                panel._styles.pop(index, None)
                panel._actions = [action for action in panel._actions if action[0] != index]

    def _span_occupancy_lines(self):
        key = getattr(self.panel, "measurement_key", None)
        with self.lock:
            spectra, fraction, incomplete = self.state.span_occupancy.snapshot(key, time.monotonic())
        title = "SPAN %d/%ds%s" % (spectra, int(measure.OCC_WINDOW_S), " incomplete" if incomplete else "")
        if not key or len(key) < 2 or not (key[1] > key[0]):
            lines = ["No span is on screen.", "", "Esc, then 3 for live spectrum."]
        else:
            occ = "--" if fraction is None else "%d%%" % round(100.0 * fraction)
            lines = ["%s to %s" % (widgets.fmt_mhz(key[0], 6), widgets.fmt_mhz(key[1], 6)),
                     "Bin-time at or above the noise floor + %g dB: %s" % (measure.SNR_DB, occ),
                     "Levels stay uncalibrated dBFS."]
        return title, wrap_lines(lines, max(8, self.overlay.width - 4))

    def _channel_lines(self):
        if self.state.profile.key == "aiov2":
            return self._span_occupancy_lines()
        chans = self.panel.items
        with self.lock:
            count, fractions, incomplete = self._occ.snapshot(
                self.panel.measurement_key, [c.number for c in chans], time.monotonic())
            mode = self.state.mode
        title = "CHANNELS (%d)  %d/%ds spectra%s" % (
            len(chans), count, int(measure.OCC_WINDOW_S), " incomplete" if incomplete else "")
        compact = self.scr.w < 48
        if compact:
            title = "CHANNELS %d/%ds%s" % (count, int(measure.OCC_WINDOW_S),
                                          " incomplete" if incomplete else " spectra")
        if not chans:
            lines = (["Use spectrum mode for channels.", "", "Esc, then 3 for live spectrum."]
                     if mode == "BLE" else
                     ["No channels in this span.", "", "Esc, then 1 for a panorama."])
            lines = wrap_lines(lines, self.overlay.width - 4)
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
        self.overlay.width = min(self.scr.w - 4, 48)
        self.overlay.title, self.overlay.lines = self._channel_lines()

    @staticmethod
    def _measurement_applies(measurement, profile, mode, band, centre, gain, bandwidth, rate, nfft, navg, continuous):
        if measurement is None:
            return True  # A supplied spectrum without source metadata has no occupancy history.
        if mode in ("PANO", "WIFI"):
            plan = profile.bands[band]
            return measurement.key[:5] == (float(plan["f0"]), float(plan["f1"]), "pano", gain, bandwidth)
        if mode in ("LIVE", *AUDIO_MODES):
            kind = mode.lower() if mode in AUDIO_MODES else "cont" if continuous else "snap"
            if mode in AUDIO_MODES:
                rate, centre = 0, round(centre - 0.25, 6)
            elif continuous:
                rate, nfft, navg = continuous_params(rate, nfft)
            fs = profile.rates[rate] / 1e6
            half_bin = fs / (2 * nfft) if profile.fft_bin_centres else 0.0
            return measurement.key == (centre - fs / 2 - half_bin, centre + fs / 2 - half_bin,
                                       kind, gain, bandwidth, nfft, navg)
        return False

    def _tune_mhz(self, mhz: float):
        """Move the cursor. Stay on the panorama when the frequency is inside
        one, or stay in the video overlay; otherwise open the live view.
        Tuning precision follows the destination receiver's validated route."""
        profile = self.state.profile
        source_key = profile.key
        if not math.isfinite(mhz):
            self.say("need a finite frequency in MHz")
            return False
        # Resolve the intent before validating against the active receiver.
        # A frequency typed on AIO can select the GHz receiver and vice versa.
        profiles = self.state.receiver_profiles or (profile,)
        supports = type(profile).supports_frequency
        if self.overlay_kind == "vtx":
            # The video view stays on its receiver, which may watch a carrier
            # between its tuning steps.
            profiles, supports = (profile,), type(profile).supports_video
        destination = next((candidate for candidate in (profile, *profiles)
                            if candidate in profiles and supports(candidate, mhz)), None)
        if destination is None:
            self.say("%s is outside the receiver" % widgets.fmt_mhz(mhz, profile.frequency_digits))
            return False
        profile = destination
        mhz = round(mhz, profile.frequency_digits)
        if not supports(profile, mhz):
            self.say("%s is outside the receiver" % widgets.fmt_mhz(mhz, profile.frequency_digits))
            return False
        # Listening keeps its mode on this receiver. Reject its narrower
        # range while the entry is still editable, including a rounded dial
        # that lands in the HF path gap. A different receiver opens LIVE.
        mode = self._input_mode()
        if destination.key == source_key:
            if mode == "FM" and not FM_MIN_MHZ <= mhz <= FM_MAX_MHZ:
                self.say("FM audio tunes %g to %g MHz" % (FM_MIN_MHZ, FM_MAX_MHZ))
                return False
            if mode == "DATA" and not packet_radio.protocol(mhz):
                self.say(packet_radio.BANDS)
                return False
            if not voice_tune_ok(mode, mhz):
                self.say(voice_tune_error(mode))
                return False
        # Resolve the mode and band after earlier input queued this frame.
        done = self.engine.post("tune", mhz)
        if destination.key != source_key:
            self._wait_for_receiver(done)
        self.say("tune %s" % widgets.fmt_mhz(mhz, profile.frequency_digits))
        return True

    def _tune_network(self, mhz: float):
        """Show a network's channel. One outside the tuning windows (2.4 GHz
        channels 1, 2 and 12 to 14 on the snapshot receiver) is shown from
        the nearest centre whose capture still holds the whole channel."""
        with self.lock:
            profiles = self.state.receiver_profiles or (self.state.profile,)
        if not any(profile.supports_frequency(mhz) for profile in profiles):
            for profile in profiles:
                centre = profile.nearest_centre(mhz)
                half_span = min(profile.rates.values()) / 2e6
                if centre is not None and abs(centre - mhz) + 11 <= half_span and self._tune_mhz(centre):
                    self.say("tune %s - %d MHz is in view" % (widgets.fmt_mhz(centre, profile.frequency_digits), mhz))
                    return True
        return self._tune_mhz(mhz)

    def _tune_airband(self, mhz: float):
        """Change the aircraft-mode listening channel without changing the aircraft source."""
        profile = self.state.profile
        if (not math.isfinite(mhz) or not VOICE_MIN_MHZ <= mhz <= VOICE_MAX_MHZ
                or not rx_tunable(mhz, profile.rx_windows)):
            self.say("airband audio tunes 29.05 to 1740 MHz")
            return False
        mhz = round(mhz, profile.frequency_digits)
        self.engine.post("aircraft_comms", mhz)
        self.say("listen %s" % airband_text(mhz))
        return True

    @property
    def tune_entry(self):
        return self._tune_entry

    @tune_entry.setter
    def tune_entry(self, value):
        # A fresh entry (including a supplied replacement) starts at its end.
        self._tune_entry = value
        self.tune_cursor = len(value) if value is not None else 0

    def _clear_tune_error(self):
        if self.tune_error and self.toast == self.tune_error:
            self.toast = ""
            self.toast_until = 0.0
        self.tune_error = ""

    def _frequency_entry_limit(self):
        profiles = self.state.receiver_profiles or (self.state.profile,)
        return max(8, 5 + max(profile.frequency_digits for profile in profiles))

    def _paste_frequency(self, payload):
        if self.tune_entry is None or (self.panel is not None and self.overlay_kind not in ("vtx", "airband")):
            self.say("Paste ignored outside frequency entry")
            return
        text = payload.strip(b" \t\r\n") if payload is not None else b""
        candidate = self.tune_entry[:self.tune_cursor] + text.decode("ascii", errors="replace") + self.tune_entry[self.tune_cursor:]
        if (not text or any(byte not in b"0123456789." for byte in text)
                or not any(byte in b"0123456789" for byte in text)
                or candidate.count(".") > 1):
            self.say("Paste one frequency in MHz" if payload is not None
                     else "Paste is too long; enter one frequency in MHz")
            self.tune_error = self.toast
            return
        if len(candidate) > self._frequency_entry_limit():
            self.say("Pasted frequency is too long; clear or shorten the entry")
            self.tune_error = self.toast
            return
        cursor = self.tune_cursor + len(text)
        self.tune_entry = candidate
        self.tune_cursor = cursor
        self._clear_tune_error()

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
        if self.sarge.key(key, time.monotonic()) or actions.dispatch_global(self, key):
            return
        self._apply_resize()
        if self._receiver_request is not None and key == "q":
            self.quit = True
            self._receiver_keys.clear()
            return
        self._drain_receiver_keys()
        if self.quit:
            return
        if self._receiver_request is not None:
            if len(self._receiver_keys) < RECEIVER_KEY_LIMIT:
                self._receiver_keys.append(key)
            else:
                self.say("Receiver change pending; input queue full")
            return
        if (key == "M" and self._input_mode() == "ADSB"
                and (self.overlay is None or self.overlay_kind == "aircraft")):
            # Reset a failed player even when two buffered toggles reach us
            # before the engine applies either one. Retry also cancels cues.
            self._aircraft_audio.retry()
            self.engine.post("fm_mute")
            self.say("Aircraft cue mute toggled")
            return
        if self.scr.w < 40 or self.scr.h < 12:
            if key in ("q", "F10"):
                self.quit = True
            return
        self._flush_pointer_tune()
        if isinstance(key, tuple) and key[0] == "paste":
            if self.panel is not None and self.panel.input_owner in (
                    "mesh_message", "feature_search", "aircraft_search", "reader_search"):
                self.panel.paste(key[1])
            else:
                self._paste_frequency(key[1])
            return
        if self.tune_entry is not None and (self.overlay is None or self.overlay_kind in ("vtx", "airband")):
            actions.dispatch(self, key, owner="frequency")
            return
        if self.panel is not None:
            self.panel.handle_key(key)
            return
        actions.dispatch(self, key)

    def _update_aircraft_audio(self, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            s = self.state
            snapshot = s.aircraft_snapshot
            available = (self._running and self._receiver_request is None
                         and s.mode == "ADSB" and self._input_mode() == "ADSB"
                         and not (self.overlay is not None and self.overlay_kind == "airband") and s.connected
                         and not s.paused and not s.aircraft_listen and not s.aircraft_error
                         and aircraft_view.source_is_fresh(snapshot, now))
            muted, volume = s.fm_muted, s.fm_volume
        events = self._aircraft_membership.update(snapshot, now=now, available=available)
        if self.aircraft_watch.addresses and "arrived" in events:
            # Use exactly the live membership transitions that drive the cues,
            # including their restart grace period. Replay never supplies rows.
            arrivals = sorted(self.aircraft_watch.addresses.intersection(self._aircraft_membership.arrived))
            for address in arrivals:
                self.engine.log("LIVE WATCH " + address)
            if arrivals and self._aircraft_replay_at is None and self.toast_until <= now:
                self.say("LIVE WATCH " + " ".join(arrivals[:3]), 5.0, log=False, status=True)
        if not available or muted or volume <= 0 or self._aircraft_replay_at is not None:
            self._aircraft_audio.cancel()
        else:
            if self._aircraft_membership.interrupted:
                self._aircraft_audio.cancel()
            if events:
                self._aircraft_audio.notify(events, volume=volume)

    def _toggle_aircraft_watch(self, address):
        if not address:
            self.say("Select an aircraft to watch", status=True)
            return
        try:
            watching = self.aircraft_watch.toggle(address)
        except ValueError as exc:
            self.say(str(exc), status=True)
            return
        except OSError as exc:
            self.say("Watchlist unchanged - " + clean_text(str(exc), 240), status=True)
            return
        if self._aircraft_filter == "watched" and not self.aircraft_watch.addresses:
            self._aircraft_filter = "all"
        self.say(("Watching " if watching else "Stopped watching ") + address, status=True)

    def _aircraft_view_source(self, live=None, *, owner="main"):
        """List controls follow the displayed recording. Listening always resumes the live tuner."""
        if owner != "airband" and self._aircraft_replay_at is not None:
            snapshot = self._aircraft_history.frame(self._aircraft_replay_at).snapshot
            if snapshot is not None:
                return snapshot.source
        return live if live is not None else self.state.aircraft_source

    def _registration_only(self):
        retained = self.state.aircraft_retained if self._aircraft_replay_at is None else None
        return aircraft_sources.registration_only(self._aircraft_view_source(), retained)

    def _aircraft_controls(self, live=None, retained=None, *, owner="main"):
        """Dispatch, menu and key hints share the displayed source and its map eligibility."""
        if live is None:
            live, retained = self.state.aircraft_source, self.state.aircraft_retained
        source = self._aircraft_view_source(live, owner=owner)
        mixed = (self._aircraft_replay_at is None and aircraft_sources.SOURCES[source].registration_only
                 and not aircraft_sources.registration_only(source, retained))
        return dict(aircraft_source=source, mixed_traffic=mixed)

    def _aircraft_ordering(self, registration_only=None):
        # Leave the operator's position-based preferences intact while
        # displaying registration-only reports, including during rewind.
        if registration_only is None:
            registration_only = self._registration_only()
        sort, mode = self._aircraft_sort, self._aircraft_filter
        if registration_only:
            if sort not in aircraft_view.ACARS_SORT_MODES:
                sort = "address"
            if mode not in aircraft_view.ACARS_FILTER_MODES:
                mode = "all"
        return sort, mode

    def _aircraft_rows(self, *, filtered=True):
        with self.lock:
            snapshot = self.state.aircraft_snapshot
            retained = self.state.aircraft_retained
        receiver, _ = self._aircraft_receiver()
        at = None
        if self._aircraft_replay_at is not None:
            frame = self._aircraft_history.frame(self._aircraft_replay_at)
            snapshot, receiver, at = frame.snapshot, frame.receiver, frame.at
        else:
            at = time.monotonic()
            snapshot = aircraft.traffic_picture(retained, snapshot, at)
        sort, mode = self._aircraft_ordering()
        return aircraft_view.rows(snapshot, at, receiver=receiver, sort=sort,
                                  filter_mode=mode if filtered else "all",
                                  watched=self.aircraft_watch.addresses, directory=self.aircraft_db)

    def _aircraft_receiver(self, now=None):
        return self._aircraft_reference(now)[:2]

    def _aircraft_reference(self, now=None):
        """Receiver position, label and an optional monotonic GPS deadline."""
        if self.state.aircraft_receiver is not None:
            return self.state.aircraft_receiver, "MANUAL RX", None
        if self.gps_endpoint is None:
            return None, "GPS disabled", None
        self._ensure_gps()
        if self._gps_client is not None:
            status = self._gps_client.snapshot(now)
            if status.fix is not None:
                return status.fix.receiver, "GPS %dD LOCK" % status.fix.mode, status.fix.updated_at + gps.FIX_TTL
            return None, status.text, None
        return None, "Waiting for GPS lock", None

    def _gps_fix(self):
        """Latest fresh gpsd fix, or None. The engine reads this while saving."""
        client = self._gps_client
        if client is None:
            return None
        return client.snapshot().fix

    def _ensure_gps(self):
        """Subscribe to an already running gpsd once an AIO receiver is in the session."""
        if self.gps_endpoint is None or self._gps_client is not None or not self._running:
            return
        profiles = self.state.receiver_profiles or (self.state.profile,)
        if not any(getattr(profile, "key", None) == "aiov2" for profile in profiles):
            return
        self._gps_client = gps.Client(self.gps_endpoint)
        self._gps_client.start()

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
        # The lines carry colours, so a theme change rebuilds them as well.
        key = (self.overlay.width, int(now), document, self._aircraft_stats.started_at, log_status,
               theme.current)
        if key == self._aircraft_stats_key:
            return
        self._aircraft_stats_key = key
        lines = self._aircraft_stats.lines(self.overlay.width - 4, now=now,
                                           heading=theme.OVERLAY_TITLE, dim=theme.MENU_FG)
        if snapshot is not None and snapshot.modeac:
            lines += [("", None), ("MODE A/C   current decoder", theme.OVERLAY_TITLE),
                      ("%d anonymous replies. Codes may mean squawk or altitude." % snapshot.modeac, None)]
            lines += [("  %s   %d replies" % pair, None) for pair in snapshot.modeac_codes]
        if log_status is not None:
            lines += [("", None), ("SIGHTING LOG", theme.OVERLAY_TITLE), (log_status, None)]
        lines += [("", None), ("Live reports only; replay, filters and sorting do not change these figures.",
                               theme.MENU_FG)]
        self.overlay.lines = [wrapped for text, colour in lines
                              for wrapped in wrap_lines([(text, colour) if colour is not None else text],
                                                        self.overlay.width - 4)]

    def _aircraft_status_label(self):
        if self._aircraft_replay_at is not None:
            return "REPLAY"
        with self.lock:
            s = self.state
            if s.paused:
                return "PAUSED"
            if not s.connected:
                return "OFFLINE"
            if s.aircraft_listen:
                return "LISTENING"
            if s.aircraft_error:
                return "DECODER ERROR"
            snapshot = s.aircraft_snapshot
            if snapshot is None or not snapshot.source_time:
                return "WAITING"
            return "LIVE" if aircraft_view.source_is_fresh(snapshot) else "STALE"

    def _aircraft_detail_row(self):
        # A pinned detail must survive landing or position expiry even if
        # that change removes its row from the current table filter.
        rows = self._aircraft_rows(filtered=False)
        return next((row for row in rows if row["hex"] == self._aircraft_detail), None)

    def _refresh_aircraft_overlay(self):
        row = self._aircraft_detail_row()
        if row and self.aircraft_db:
            self.aircraft_db.annotate([row])
        self.overlay.width = min(self.scr.w - 4, 82)
        star = "*" if self._aircraft_detail in self.aircraft_watch.addresses else ""
        status = self._aircraft_status_label()
        if row and row.get("_retained") and status in ("LIVE", "WAITING", "STALE"):
            status = "LAST HEARD"
        self.overlay.title = "AIRCRAFT %s%s | %s" % (star, self._aircraft_detail.upper(), status)
        replay_lines = []
        if self._aircraft_replay_at is not None:
            frame = self._aircraft_history.frame(self._aircraft_replay_at)
            age = max(0, int(time.monotonic() - frame.at))
            replay_lines = wrap_lines([
                "Replay -%02d:%02d | %s" % (*divmod(age, 60),
                    "recorded telemetry" if frame.available else "reception gap; cached telemetry")
            ], self.overlay.width - 4) + [""]
        voice = []
        self.panel.voice_target = None
        if row and "voice_channel" in row:
            voice.append("CPDLC voice %.3f  %.0f s ago" % (row["voice_channel"], row["_voice_age"]))
            if status == "LIVE":
                self.panel.voice_target = ListenTarget(row["hex"], row["voice_channel"], row["_voice_session"])
                voice.append("L listen %s AM" % airband_text(row["_voice_mhz"]))
        self.overlay.lines = replay_lines + voice + aircraft_view.detail_lines(row, self.overlay.width - 4)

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
            self.say(" | ".join(notices), 6.0, log=False, live_alert=True)
        self._aircraft_stats.observe(rows, now=now, available=available, snapshot=snapshot, rate=rate,
                                     alerts=[(now, address, reason) for address, _, reason in events])
        if self.aircraft_log is not None:
            self.aircraft_log.observe(rows, now=now, available=available, session=session)

    def _draw_aircraft(self, x, y, w, h, snapshot, status, paused, connected, error, decoder_error,
                       receiver=None, listening=False, comms_mhz=None, scanning=False, source="1090", retained=None):
        now = time.monotonic()
        receiver, receiver_label, receiver_expires_at = self._aircraft_reference(now)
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
        view_source = snapshot.source if replay and snapshot else source
        radio = aircraft_sources.SOURCES[view_source]
        registration_only = aircraft_sources.registration_only(view_source, None if replay else retained)
        if receiver is not None and self._aircraft_map_mode is None and not registration_only:
            self._aircraft_map_mode = True
        sort, filter_mode = self._aircraft_ordering(registration_only)
        picture = snapshot if replay else aircraft.traffic_picture(retained, snapshot, at)
        all_rows = aircraft_view.rows(picture, at, receiver=receiver, directory=self.aircraft_db)
        watched = self.aircraft_watch.addresses
        rows = aircraft_view.select_rows(all_rows, sort=sort, filter_mode=filter_mode, watched=watched)
        self._select_aircraft(rows)
        fresh = aircraft_view.source_is_fresh(snapshot, at)
        available = frame.available if replay else live_available
        rate = None if replay else live_rate
        # Cached rows must never count as receptions on the new preset.
        live_rows = None if replay or retained else all_rows
        self._observe_live_aircraft(live_rows, live_snapshot, now, live_available, live_rate)
        messages = snapshot.messages if snapshot is not None else 0
        count = str(len(rows)) if filter_mode == "all" else "%d/%d" % (len(rows), len(all_rows))
        summary = "%s aircraft | %d message%s" % (count, messages, "" if messages == 1 else "s")
        rate_text = "--" if rate is None else "%.1f" % rate
        if w >= 72:
            summary += " | %s msg/s" % rate_text
            if not registration_only:
                positioned = sum("lat" in row and "lon" in row for row in all_rows)
                summary += " | %d positioned" % positioned
        if snapshot and snapshot.modeac:
            activity = " | A/C %d" % snapshot.modeac
            if len(summary + activity) <= w - 2:
                summary += activity
        # Alerts stay visible beside the count even when the filter hides the row.
        alerting = [(row, state) for row in all_rows for state in (aircraft_view.alert(row),) if state is not None]
        alert = None
        if alerting:
            emergencies = [row for row, state in alerting if state[0] == "emergency"]
            if emergencies:
                label = "EMERGENCY" if len(emergencies) == 1 else "%d EMERGENCY" % len(emergencies)
                addresses = [row["hex"] for row in emergencies[:4]]
                colour = theme.ALERT if available else theme.DIM
            else:
                label, addresses = "IDENT", [row["hex"] for row, _ in alerting[:4]]
                colour = theme.PINK if available else theme.DIM

            def named(room):
                """The label and as many whole addresses as fit; half an address names none."""
                if len(label) > room:
                    return None
                text = label
                for address in addresses:
                    if len(text) + 1 + len(address) > room:
                        break
                    text += " " + address
                return text

            # The alert outranks the message figures: a row too narrow to
            # name an aircraft beside them keeps the count alone.
            options = [(text, named(w - 5 - len(text))) for text in (summary, "%s aircraft" % count)]
            summary, alert = next((option for option in options if option[1] not in (None, label)),
                                  next((option for option in options if option[1] is not None), (summary, None)))
        voice_hint = ""
        if not replay and live_available and source == "vdl2" and alert is None:
            assigned = [row for row in rows if "voice_channel" in row]
            if assigned:
                selected = next((r for r in assigned if r["hex"] == self._aircraft_selected), None)
                voice_hint = ("Voice %.3f  Enter" % selected["voice_channel"] if selected else
                              "Voice " + assigned[0]["hex"])
                if len(summary) + len(voice_hint) + 4 > w:
                    summary = "%s aircraft" % count
        self.scr.put(x + 1, y, summary, theme.CYAN, maxw=w - 2)
        if voice_hint:
            self.scr.put(x + w - 1 - len(voice_hint), y, voice_hint, theme.YELLOW)
        elif alert is None and len(summary) + 10 <= w - 2:
            self.scr.put(x + w - 9, y, "u source", theme.YELLOW)
            if self.panel is None:
                self._aircraft_source_target = (self.scr.cells, x + w - 9, y)
        if alert is not None:
            self.scr.put(x + 1 + len(summary) + 3, y, alert, colour, bold=True, maxw=w - 5 - len(summary))
        if replay:
            status = "REPLAY | %s | %s | %s" % (radio.title, receiver_label or "No recorded GPS fix", "recorded telemetry" if available else "reception gap")
        elif paused:
            status = "PAUSED - telemetry continues aging"
        elif not connected:
            status = error or "Connecting to receiver..."
        elif listening and scanning:
            status = "SCANNING airband AM - %s decoding paused; telemetry aging" % radio.tuning
        elif listening:
            status = "LISTENING %s AM - %s decoding paused; telemetry aging" % (airband_text(comms_mhz or 0), radio.tuning)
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
        self.scr.put(x + 1, y + 1, fit_clauses(clean_text(status, 240), w - 2), theme.YELLOW, maxw=w - 2)
        empty_lines = ()
        if not rows:
            if available and all_rows and filter_mode == "watched":
                empty, hint = "No watched aircraft here.", "f filter, F then Tab lists saved."
            elif available and all_rows and filter_mode == "military":
                empty, hint = "No military database flags here.", "Press f to show all aircraft."
            elif replay:
                empty = "No aircraft at this replay time." if available else "Recorded reception gap."
                hint = "[ / ] seeks; \\ returns to live."
            elif not connected or decoder_error:
                empty, hint = "Aircraft telemetry unavailable.", "Check the receiver/decoder status."
            elif paused:
                empty, hint = "Aircraft reception paused.", "Space resumes reception."
            elif listening:
                empty, hint = "%s decoding paused for airband listening." % radio.tuning, "Esc or L resumes decoding."
            elif snapshot is None or not snapshot.source_time:
                empty, hint = "Waiting for aircraft telemetry.", "The decoder has not reported yet."
            elif not fresh:
                empty, hint = "Aircraft telemetry unavailable.", "Waiting for fresh decoder telemetry."
            elif all_rows:
                empty, hint = "No aircraft match this filter.", "Press f to change the aircraft filter."
            else:
                empty = "No aircraft heard in the last 60 s."
                hint = ("Waiting for Mode S / ADS-B messages." if source == "1090"
                        else radio.description)
                if snapshot.modeac:
                    hint = "Mode A/C replies %d  S details" % snapshot.modeac
            empty_lines = (empty, hint)
        if self._aircraft_map_mode and not registration_only:
            # Fit the first plotted traffic once. Never chase a departing
            # contact, change a chosen zoom, or resize the map for replay.
            if self._aircraft_initial_range and not replay and receiver is not None:
                nearest = min((row["_range_nm"] for row in rows if "_range_nm" in row), default=None)
                if nearest is not None:
                    ranges = aircraft_map.RANGES_NM
                    if nearest > self._aircraft_range:
                        self._aircraft_range = next((r for r in ranges if r >= nearest), ranges[-1])
                    self._aircraft_initial_range = False
            map_status = status if replay or not available else receiver_label + " | " + status
            if not replay and receiver is None and not decoder_error:
                map_status = receiver_label + " | " + status
            self.scr.put(x + 1, y + 1, " " * (w - 2), maxw=w - 2)
            self.scr.put(x + 1, y + 1, fit_clauses(clean_text(map_status, 240), w - 2), theme.YELLOW, maxw=w - 2)
            # The map only displays the selected track's history. Building
            # every aircraft's five-minute trail delays each new source frame.
            trails = (self._aircraft_history.trails(at, addresses=(self._aircraft_selected,))
                      if receiver is not None and self._aircraft_selected is not None else {})
            self._aircraft_targets = aircraft_map.draw(
                self.scr, x + 1, y + 2, w - 2, h - 3, receiver=receiver, rows=rows,
                selected=self._aircraft_selected, radius_nm=self._aircraft_range,
                trails=trails, available=available, watched=watched,
                receiver_label=receiver_label, labels=self.show_labels,
                sort=sort, filter_mode=filter_mode, replay=replay,
                empty_lines=empty_lines, altitude_colours=self._aircraft_altitude_colours,
                coverage=self._aircraft_stats.coverage() if self._aircraft_coverage else None)
            self._draw_aircraft_timeline(x + 1, y + h - 1, w - 2, now)
            return
        show_flags = not registration_only and any(aircraft_view.military_source(row) for row in rows)
        # A registration can use all seven characters after its @. Reserve
        # that extra column before choosing the layout and placing watch stars.
        address_width = 8 if not registration_only and any(len(row["hex"]) == 8 for row in rows) else 7
        table_width = w - 2 - (4 if show_flags else 0) - (address_width - 7)
        header = aircraft_view.table_header(table_width, receiver=receiver is not None)
        if show_flags:
            header += " DB"
        if registration_only:
            header = aircraft_view.acars_line(width=w - 2)
        elif radio.label in ("Glider", "P3I") or any(r["hex"].startswith(("@", "~")) for r in rows):
            header = "ID".ljust(address_width) + header[7:]
        self.scr.put(x + 1, y + 2, header, theme.LABEL, maxw=w - 2)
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
            live = available and not row.get("_retained")
            fg, bg = (theme.SELECT_FG, theme.SELECT_BG) if selected else (theme.TEXT if live else theme.DIM, None)
            if not selected and live:
                state = aircraft_view.alert(row)
                if state is not None:
                    fg = theme.ALERT if state[0] == "emergency" else theme.PINK
                elif self._aircraft_altitude_colours:
                    fg = aircraft_view.altitude_colour(row) or fg
            if selected:
                self.scr.fill(x + 1, y + 3 + i, w - 2, 1, " ", fg, bg)
                self.scr.put(x, y + 3 + i, ">", fg, bg, True)
            text = (aircraft_view.acars_line(row, w - 2) if registration_only else
                    aircraft_view.table_row(row, table_width, receiver=receiver is not None,
                                            address_width=address_width))
            if show_flags and aircraft_view.military_source(row):
                text += " MIL"
            self.scr.put(x + 1, y + 3 + i, text, fg, bg, maxw=w - 2)
            if row["hex"] in watched:
                self.scr.put(x + 1 + address_width, y + 3 + i, "*", fg, bg, True)
        sort_label = "reg" if registration_only and sort == "address" else sort
        footer = "s:%s f:%s" % (sort_label, filter_mode)
        if rows and len(rows) > visible:
            footer = "%d/%d | %s" % (index + 1, len(rows), footer)
        for hint in ("F find", "* watch", "H history"):
            if len(footer) + len(hint) + 2 <= w - 2:
                footer += "  " + hint
        self.scr.put(x + 1, y + h - 1, footer, theme.DIM, maxw=w - 2)
        if replay:
            self.scr.fill(x + 1, y + h - 1, w - 2, 1)
            self._draw_aircraft_timeline(x + 1, y + h - 1, w - 2, now)

    # ------------------------------------------------------------ drawing
    def _draw_size_warning(self):
        if self.scr.w >= 40 and self.scr.h >= 12:
            return False
        scr = self.scr
        if scr.h == 1:
            scr.put(0, 0, "40x12  q quit" if scr.w >= 13 else "40x12 q", theme.TEXT)
        else:
            choices = ("Resize to at least 40x12", "Resize to 40x12", "Min 40x12")
            message = next((text for text in choices if len(text) <= scr.w), "40x12")
            title = scr.h >= 3 and scr.w >= len("SPECTRUMHOG")
            step = 2 if scr.h >= 5 else 1
            if title:
                scr.put(0, 0, "SPECTRUMHOG", theme.TITLE, bold=True)
            scr.put(0, step if title else 0, message, theme.TEXT)
            scr.put(0, 2 * step if title else step, "q quit" if scr.w >= 6 else "q", theme.DIM)
        scr.flush()
        return True

    def _range(self, data: Optional[np.ndarray], peak: Optional[np.ndarray] = None, history=None):
        if not self.auto_range or data is None or len(data) == 0:
            return self.lo_db, self.hi_db
        finite = data[np.isfinite(data)]
        if not len(finite) and history is not None:
            finite = history[np.isfinite(history)]
        if len(finite) == 0:
            return self.lo_db, self.hi_db
        floor = float(np.percentile(finite, 8))
        top = float(finite.max())
        if history is not None:
            # A burst can outlive peak hold. Fit the same finite rows that
            # form the ridges, keeping the noise floor on the front trace.
            top = float(np.fmax.reduce(history, axis=None, initial=top))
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
            self.sarge.clear_layout()
            if self.sarge.until is not None:
                self.sarge.close(time.monotonic())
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
        options = [[cursor, ("  " + full, colour), clock],
                   [cursor, ("  " + compact, colour), clock],
                   [cursor, clock]]
        spare = []
        badge = self.badge.readout()
        if badge is not None:
            # A session that serves a badge shows it beside its own battery:
            # the badge's level, or that it sleeps, or that none is there.
            # It takes room that is going spare and never a mode key's; the
            # watts make way for it.
            text, tone = badge
            segment = ("  " + text, {"ok": theme.LIME, "low": theme.WARN, "idle": theme.CYAN}.get(tone, theme.MENU_FG))
            spare = [[cursor, segment, ("  " + full, colour), clock],
                     [cursor, segment, ("  " + compact, colour), clock]]
        return options, spare

    def _notice_cut(self, row, left, width):
        """First column to blank beside a one-line notice that starts at `left`.

        The notice covers the right of its row. When the row's text runs on
        underneath it, what is left of that clause goes too: the "3" of
        "30 aircraft" read as a count of emergencies, and a "--" lost the
        unit that explained it. Earlier clauses and whole plot flags stay.
        """
        cells = self.scr.cells[row]
        # Plot flags use bold black letters on a solid strip. Remove the
        # exposed prefix when the notice cuts through a flag like "ch6".
        _, fg, bg, bold = cells[left]
        if bold and fg == theme.BLACK and bg != theme.BG:
            start = left
            while start > 1 and cells[start - 1][1:] == (fg, bg, bold):
                start -= 1
            return start

        def plain(x):
            glyph, _, background, _ = cells[x]
            return background == theme.BG and (glyph.isalnum() or glyph in " .,:;%/+-|·()~?!'*")

        if not any(cells[x][0] != " " and plain(x) for x in range(left, min(self.scr.w - 1, left + width))):
            return left
        start = left
        while start > 1 and plain(start - 1):
            start -= 1
        text = "".join(cells[x][0] for x in range(start, left))
        separator = max(text.rfind(" | "), text.rfind(" · "))
        if separator >= 0:
            return start + separator
        # No clause boundary to return to: only a word cut in two goes.
        return left if text.endswith(" ") else left - len(text.rsplit(" ", 1)[-1])

    def _draw_notice(self, top=2):
        """Keep feedback visible without painting over a panel's controls."""
        if self.tune_entry is not None or not self.toast or time.monotonic() >= self.toast_until:
            return
        if self.overlay_kind in ("airband", "vtx"):
            return  # These dashboards have their own notice area.
        scr = self.scr
        # A live alert can outlast the jump to a different source in replay.
        # Keep the recorded source visible and identify the alert at draw time.
        reviewing = self.state.mode == "ADSB" and (
            self._aircraft_replay_at is not None or self.overlay_kind == "aircraft_search" and self.panel.history)
        # DATA has no plot to cover. Keep the report count and newest
        # packet readable, and leave the status row to any disconnect.
        data = self.panel is None and self.state.mode == "DATA"
        if data and not self.state.connected:
            return
        if self.panel is not None or reviewing or data or self._status_notice and self.state.mode == "ADSB":
            # Ordinary panels leave the bottom key bar empty. Aircraft details
            # use that bar, but leave the status row above it outside the panel.
            row = scr.h - (2 if self.panel is None or self.overlay_kind == "aircraft" else 1)
            text = " ".join(self.toast.split())
            if self._live_alert and reviewing:
                text = "LIVE " + text
            if len(text) > scr.w - 2:
                text = text[:scr.w - 5].rstrip() + "..."
            widgets.draw_status_bar(scr, row, text, bg=theme.YELLOW, fg=theme.BLACK)
            return
        width = scr.w - 6
        wrapped = textwrap.wrap(self.toast, width)
        lines = wrapped[:3]
        if not lines:
            return
        if len(wrapped) > len(lines):
            lines[-1] = lines[-1][:width - 3].rstrip() + "..."
        for row, line in enumerate(lines, top):
            text = " " + line + " "
            # Clear whole rows for wrapped feedback, so old plot/status text
            # cannot appear to be part of the message between its lines.
            if len(lines) > 1:
                text = text.ljust(scr.w - 4)
            left = max(2, scr.w - 2 - len(text))
            cut = self._notice_cut(row, left, len(text)) if len(lines) == 1 else left
            scr.fill(cut, row, left - cut, 1)
            scr.put(left, row, text, theme.BLACK, theme.YELLOW, True, maxw=scr.w - 4)
        self._notice_bounds = (scr.cells, max(2, scr.w - 2 - len(text)), top, len(text), len(lines))

    def draw(self):
        self._apply_resize()
        self._drain_receiver_keys()
        self._update_aircraft_audio()
        scr, s = self.scr, self.state
        scr.clear()
        self.sarge.painted = ()
        scr.shadow_floor = scr.h - 2   # the status and key bars are not under any dialog
        self._notice_bounds = None
        self._plot = None
        self._review_target = None
        self._header_pointer = None
        self._workspace_pointer = None
        self._wifi_table = self._ble_table = None
        self._aircraft_targets = []
        self._aircraft_source_target = None
        self._aircraft_table = None
        self._aircraft_timeline = None
        if s.mode != "ADSB" and self._aircraft_history.oldest_at is not None:
            self._aircraft_history.observe(None, available=False)
        if s.mode != "ADSB" and self._aircraft_stats.observed_at is not None:
            # Another mode is a reception gap for the session trackers too.
            self._observe_live_aircraft([], None, time.monotonic(), False, None)
        if self._draw_size_warning():
            self.sarge.suspend(time.monotonic())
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
            receiver_profiles, receiver_status = s.receiver_profiles, s.receiver_status
            acquisition_generation = s.acquisition_generation
            wifi_enabled = s.wifi_enabled
            mode, band = s.mode, s.band
            pano, pano_peak = s.pano, s.pano_peak
            live, live_peak = s.live, s.live_peak
            pano_f0, pano_f1, live_f0, live_f1 = s.pano_f0, s.pano_f1, s.live_f0, s.live_f1
            pano_rows, live_rows = s.pano_rows, s.live_rows
            wf_row, s.wf_acc = s.wf_acc, None
            wf_acquired_at = s.wf_acquired_at
            pano_measurement, live_measurement = s.pano_measurement, s.live_measurement
            aps = list(s.aps)
            # Retained device tables can be large. Only copy the ones this
            # frame will draw, while the receiver still holds them steady.
            list_view = self._list_view(profile, mode)
            if mode == "BLE":
                bluetooth_devices = s.bt_devices if list_view else s.ble_devices
                devices = {key: dict(device) for key, device in bluetooth_devices.items()}
                ble_packets = s.bt_packets if list_view else s.ble_packets
                if list_view:
                    bt_status = dict(s.bt_status)
            elif list_view:
                wifi_details, wifi_clients = dict(s.wifi_details), dict(s.wifi_clients)
                wifi_handshakes = dict(s.wifi_handshakes)
                wifi_busy = dict(s.wifi_busy)
            wifi_monitor, wifi_hop_mhz = dict(s.wifi_monitor), s.wifi_channel_mhz
            wifi_heard, wifi_listen, wifi_tuned = s.wifi_heard, s.wifi_listen, s.wifi_tuned
            survey_channel, survey_band = s.survey_channel, s.survey_band
            lora_summary = dict(s.lora)
            err, survey_time = s.error, s.survey_time
            receiver_fault = sarge_fault(s)
            survey_running, survey_scope = s.survey_running, s.survey_scope
            last_capture = s.last_capture
            ble_channel, ble_hop, gain_range = s.ble_channel, s.ble_hop, s.gain_range
            centre, paused, gain = s.centre_mhz, s.paused, s.gain
            trigger_db = s.trigger_db if mode == "LIVE" else None
            frames = tuple(s.live_history) if paused and mode == "LIVE" else ()
            vtx_gain = s.vtx_gain
            rf_gain_index, rf_afc_hz, rf_denoise = s.rf_gain_index, s.rf_afc_hz, s.rf_denoise
            fm_status, fm_seeking, fm_rds = s.fm_status, s.fm_seeking, s.fm_rds
            fm_scan_position, fm_scan_total = s.fm_scan_position, s.fm_scan_total
            fm_volume, fm_muted, fm_snr = s.fm_volume, s.fm_muted, s.fm_snr_db
            squelch_db, squelch_open = s.voice_squelch_db, s.voice_squelch_open
            voice_tone, voice_tone_last = s.voice_tone_hz, s.voice_tone_last_hz
            recording, record_seconds = s.audio_record, s.audio_record_seconds
            tetra_snapshot, tetra_status = s.tetra_snapshot, s.tetra_status
            tetra_audio_error = s.tetra_audio_error
            data_reports, data_count = s.data_reports, s.data_count
            data_running, data_error = s.data_running, s.data_error
            aircraft_retained = s.aircraft_retained
            aircraft_snapshot, aircraft_status = s.aircraft_snapshot, s.aircraft_status
            aircraft_source = s.aircraft_source
            aircraft_radio = aircraft_sources.SOURCES[aircraft_source]
            aircraft_dwell, aircraft_deadline = s.aircraft_dwell_s, s.aircraft_dwell_until
            aircraft_scan_count = len(s.aircraft_scan_sources)
            aircraft_error = s.aircraft_error
            aircraft_receiver = s.aircraft_receiver
            aircraft_listen, aircraft_comms = s.aircraft_listen, s.aircraft_comms_mhz
            aircraft_scan = s.aircraft_scan
            aircraft_scan_speech = s.aircraft_scan_speech
            peak_hold, connected = s.peak_hold, s.connected
            device, fw = s.device, s.fw
            rate, nfft, navg = s.rate, s.nfft, s.navg
            lane = s.snapshot_lane
            continuous, bandwidth = s.continuous, s.bandwidth
            bytes_per_s, temperature = s.bytes_per_s, s.temperature
            sweeps_per_s, frames_per_s = s.sweeps_per_s, s.frames_per_s
        review = self._paused_traces(frames)
        if review is not None and review.history is not None:
            live, live_measurement = review.selected.db, review.selected.measurement
            live_peak = None
            live_rows -= len(frames) - 1 - review.index
        if mode == "BLE" and not list_view:
            catcher_gain = gain if gain is not None else ble_default_gain(gain_range)
        else:
            self._catcher_start = 0
        if survey_time and survey_time != getattr(self, "_seen_survey", 0.0):
            self._seen_survey = survey_time
            if profile.key not in ("ac1200", "mediatek") and not wifi_enabled and not wifi_monitor:
                self.say("survey: %d networks" % len(aps), log=False)
        self._validate_panel()
        for notice in self.badge.notices():
            self.say(notice, 3.0, log=False)        # the badge server has logged it already
        if list_view:
            spec = None
        elif mode in ("PANO", "WIFI"):
            spec, sf0, sf1, gen = pano, pano_f0, pano_f1, pano_rows
            measurement = pano_measurement
        elif mode in ("LIVE", *AUDIO_MODES):
            spec, sf0, sf1, gen = live, live_f0, live_f1, live_rows
            measurement = live_measurement
        else:
            spec = None
        waiting = ""
        if spec is not None and not self._measurement_applies(
                measurement, profile, mode, band, centre, gain, bandwidth, rate, nfft, navg, continuous):
            spec = None
            if mode in ("PANO", "WIFI"):
                pano = pano_peak = None
            else:
                live = live_peak = None
            wf_row = None
            waiting = "settings changed; Space resumes acquisition" if paused else "waiting for a spectrum with the new settings..."
            review = self._paused_traces(())
        if spec is not None:
            kind = "pano" if mode in ("PANO", "WIFI") else mode.lower() if mode in AUDIO_MODES else ("cont" if continuous else "snap")
            self._update_measure(spec, sf0, sf1, aps, gen, kind, measurement, profile)
        else:
            self.signals = []
            self.channels = []
            self._visible_meas_key = None
        if connected and err and err != getattr(self, "_seen_err", ""):
            self._seen_err = err
            # DATA already shows and logs decoder failures with a retry key.
            if not list_view and not (mode == "DATA" and err == data_error):
                # The engine often logs an error before publishing it to the
                # view. Retain unlogged errors without echoing that entry.
                with self.lock:
                    last_event = s.log[-1][9:] if s.log else ""
                self.say(err, 3.5, log=err not in (last_event, last_event.partition(": ")[2]))
        elif not err:
            self._seen_err = ""
        if last_capture and last_capture != getattr(self, "_seen_capture", ""):
            self._seen_capture = last_capture
            self.sarge.saved_until = time.monotonic() + 20
            self.say("saved %s" % os.path.basename(last_capture), 3.0, log=False)
        mode_items, active_key = ui_controls.mode_keys(profile.key, mode, wifi_enabled=wifi_enabled,
                                                     receiver_profiles=receiver_profiles, profile=profile)
        header_context = actions.Snapshot(profile, mode=mode, wifi_enabled=wifi_enabled,
                                         receiver_profiles=receiver_profiles, owner=(
            "frequency" if self.tune_entry is not None else self.panel.input_owner if self.panel is not None else "main"))
        tail_items = actions.panel_keybar(header_context, "header")
        if self.panel is not None or self.tune_entry is not None:
            mode_items = actions.panel_keybar(header_context, "header_navigation")
            active_key = None
        cursor_txt = (airband_text(aircraft_comms) if self.overlay is not None and self.overlay_kind == "airband"
                      else widgets.fmt_mhz(centre, max(1, profile.frequency_digits)))
        if list_view:
            cursor_txt = "AC1200"
        elif mode == "BLE":
            cursor_txt = "%d MHz" % BLE_ADV[ble_channel]
        elif scr.w >= 60 and mode in ("PANO", "WIFI") and not (pano_f0 <= centre <= pano_f1):
            cursor_txt += " off"
        if self.panel is not None and self.tune_entry is None:
            # Keep Back, global Quit and the exact frequency at every size.
            # Contextual Help uses spare columns before battery and clock.
            essential = mode_items[:1] + tail_items
            hint_width = sum(len(key) + len(label) + 1 for key, label in essential)
            hint_width += (1 if scr.w < 60 else 2) * max(0, len(essential) - 1)
            if hint_width + len(cursor_txt) + 3 > scr.w:
                tail_items = [item for item in tail_items if item[0] not in ("h", "F1")]
        readouts, spare_readouts = self._header_readouts(cursor_txt)
        header_targets = {}
        find = actions.panel_keybar(header_context, "find") if header_context.owner == "main" else ()
        widgets.draw_menu_bar(scr, 0, mode_items, right=cursor_txt, right_fg=theme.VALUE,
                              tail_items=tail_items, gap=1 if scr.w < 60 else 2,
                              active_key=active_key, right_options=readouts, spare_options=spare_readouts,
                              spare_items=find, targets=header_targets)
        if self.tune_entry is None:
            self._header_pointer = (scr.cells, profile, mode, self.panel, header_targets)
        title = {"PANO": "%s PANORAMA" % profile.bands[band]["name"], "LIVE": "LIVE %s" % widgets.fmt_mhz(centre, max(1, profile.frequency_digits)),
                 "BLE": "BLE ADVERTISING CATCHER", "WIFI": "WI-FI SURVEY", "VTX": "ANALOG VIDEO", "ADSB": aircraft_radio.title,
                 "FM": "FM AUDIO %s" % widgets.fmt_mhz(centre, profile.frequency_digits)}.get(mode, mode)
        if list_view:
            title = ("BLUETOOTH LE" if mode == "BLE" else
                     "WI-FI HANDSHAKES" if self._wifi_view == "handshakes" and wifi_monitor else
                     "WI-FI STATIONS" if self._wifi_view == "stations" and wifi_monitor else
                     "WI-FI NETWORKS" if wifi_monitor else "WI-FI SURVEY")
        if mode in VOICE_MODES:
            kind = "CW" if mode == "CW" else "%s VOICE" % mode
            title = "%s %s" % (kind, widgets.fmt_mhz(centre, profile.frequency_digits))
        if mode == "DATA":
            title = "DATA  %s  %s" % (packet_radio.protocol(centre), cursor_txt)
        if mode == "TETRA":
            title = "TETRA %s" % widgets.fmt_mhz(centre, profile.frequency_digits)
        if connected and mode == "FM" and fm_rds is not None and fm_rds.ps:
            title += "  " + clean_text(fm_rds.ps, 8)
        if mode == "ADSB" and aircraft_listen:
            scan_title = "  SPEECH" if aircraft_scan_speech else "  SCAN"
            title += "  LISTEN %s AM" % airband_text(aircraft_comms) + (scan_title if aircraft_scan else "")
        right = "PAUSED" if paused else gain_label(gain, gain_values, rf_gain_index)
        if not profile.gain_control:
            right = "PAUSED" if paused else "SNAPSHOT"
        if list_view and mode == "BLE":
            right = "%d device%s" % (len(devices), "" if len(devices) == 1 else "s")
        elif list_view and wifi_monitor:
            # What the receiver is doing. The counts are on the table's first row.
            right = "PAUSED" if paused else "HOLD" if survey_channel else "HOPPING"
        elif list_view:
            right = "SCANNING" if survey_running else "IDLE" if connected else "OFFLINE"
        elif mode == "BLE" and not paused:
            right = "gain %d" % catcher_gain if connected else "OFFLINE"
        if mode == "LIVE" and not paused and aio_direct_sampling(mode, centre, radio_caps):
            right = "HF direct"
        if review is not None:
            right = review.caption(trigger_db)
        elif trigger_db is not None:
            right = "ARMED %+d dB" % trigger_db
        if mode == "VTX" and not paused:
            right = "line sync per capture" if profile.key == "mediatek" else (
                "video gain %s" % ("--" if vtx_gain is None else vtx_gain))
        if mode in (*AUDIO_MODES, "TETRA") or mode == "ADSB" and aircraft_listen:
            if not paused:
                right = "MUTED" if fm_muted else "volume %d%%" % round(fm_volume * 100)
            if recording and mode != "TETRA":
                right += "  REC " + audiorec.duration_text(record_seconds)
        details = []
        if peak_hold and not paused and not list_view and mode not in ("VTX", "ADSB", "TETRA", "DATA", "BLE", *AUDIO_MODES):
            details.append("peak")   # the packet catcher draws no trace to hold
        if self.signals and mode in ("PANO", "LIVE", "WIFI") and not list_view:
            details.append("%d sig" % len(self.signals))
        if profile.key == "mediatek" and mode in ("PANO", "LIVE"):
            details.append(self._lora_text(lora_summary))
        ix, iy, iw, ih = 1, 2, scr.w - 2, scr.h - 5
        # Audio reserves at least one status row above a nine-row plot.
        show_spectrum = (not list_view and mode in ("PANO", "LIVE", "WIFI")) or (mode in AUDIO_MODES and ih >= 10)
        # A controller scanning for Bluetooth devices has its own link.
        # A receiver still starting up has neither an error nor old data.
        offline = (not connected and not (list_view and mode == "BLE")
                   and bool(err or spec is not None or (list_view and wifi_monitor)))
        if offline:
            # Review captions separate the optional position or time offset
            # with two spaces. Drop that tail before losing PRE-HIT or TRIGGERED.
            if review is not None or trigger_db is not None:
                details = right.split("  ")
            elif paused:
                details = ["PAUSED"]
            elif spec is not None and show_spectrum:
                details = ["last trace"]
            else:
                details = []
            right = "OFFLINE"
        # Reserve a complete mode and operating state before repeating the
        # header frequency or adding the running sweep/trace count.
        compact_title = {"PANO": "PANORAMA", "WIFI": "WI-FI" if list_view else "WI-FI SURVEY",
                         "BLE": "BLUETOOTH" if list_view else "BLE", "VTX": "ANALOG VIDEO", "ADSB": aircraft_radio.label,
                         "FM": "FM AUDIO", "NFM": "NFM VOICE", "AM": "AM VOICE",
                         "USB": "USB VOICE", "LSB": "LSB VOICE", "CW": "CW"}.get(mode, mode)
        if mode == "DATA":
            compact_title = "DATA " + (packet_radio.protocol(centre) or "")
        if mode == "ADSB" and aircraft_dwell and not aircraft_listen:
            countdown = ""
            if aircraft_deadline and connected and not paused:
                countdown = " %ds" % max(0, math.ceil(aircraft_deadline - time.monotonic()))
            subset = aircraft_scan_count < len(aircraft_sources.SOURCES)
            scope = " %d/%d" % (aircraft_scan_count, len(aircraft_sources.SOURCES)) if subset else ""
            title += "  SCAN" + (scope or " ALL") + countdown
            compact_title += " SCAN" + scope + countdown
            if len(compact_title) + len(right) > scr.w - 8:
                compact_title = aircraft_radio.label + " SCAN" + countdown
        # The accent, padding and gap between fields take eight cells.
        # A long recording timer can leave room only for the mode abbreviation.
        room = scr.w - 8
        right = join_fit([right, *details], max(len(right), room - len(compact_title)), sep="  ")
        frame_title = next((name for name in (title, compact_title)
                            if len(name) + len(right) <= room), mode)
        activity = ""
        if connected and not paused and spec is not None:
            if mode in ("PANO", "WIFI"):
                activity = "SWEEP %d" % pano_rows
            elif mode == "LIVE":
                activity = "TRACE %d" % live_rows
        widgets.draw_receiver_frame(scr, frame_title, right, activity,
                                    paused or trigger_db is not None or offline)
        extra_audio_hints = False
        if list_view and mode == "BLE":
            self._wf_pending = self._wf_pending_time = None
            self._draw_bluetooth(ix, iy, iw, ih, devices, bt_status, ble_packets)
        elif list_view:
            self._wf_pending = self._wf_pending_time = None
            # The stock driver's wide tuning listens on every control channel
            # of its block; the snapshot driver's frame receiver on one.
            listening = (covered_channels(*wifi_tuned) if profile.key == "ac1200" and wifi_tuned
                         else (wifi_hop_mhz,) if wifi_hop_mhz else ())
            self._draw_wifi(ix, iy, iw, ih, aps, connected, survey_running, survey_time, survey_scope, err,
                            details=wifi_details, clients=wifi_clients, handshakes=wifi_handshakes,
                            monitor=wifi_monitor, busy=wifi_busy,
                            hop_mhz=wifi_hop_mhz, held=bool(survey_channel) and profile.monitor_hop,
                            heard=wifi_heard, listen=wifi_listen, listening=listening, scope_band=survey_band,
                            paused=paused)
        elif mode == "BLE":
            self._wf_pending = None
            self._wf_pending_time = None
            self._draw_ble(ix, iy, iw, ih, devices, ble_channel, ble_packets, ble_hop,
                           catcher_gain, gain is None, connected, paused)
        elif mode == "DATA":
            self._wf_pending = self._wf_pending_time = None
            error = "I to retry. " + data_error if data_error and connected else err
            self._draw_data(ix + 1, iy, iw - 2, ih, centre, paused, connected, data_running,
                            error, data_reports, data_count)
        elif mode == "TETRA":
            self._wf_pending = self._wf_pending_time = None
            lines = tetra.display_lines(tetra_snapshot, tetra_status, paused, connected, err)
            if tetra_audio_error:
                lines.insert(0, tetra_audio_error)
            status_lines = wrap_lines(lines, iw - 2)
            extra_audio_hints = len(status_lines) < ih
            for row, line in enumerate(status_lines[:ih]):
                self.scr.put(ix + 1, iy + row, line, theme.VALUE if row == 0 else theme.DIM, maxw=iw - 2)
        elif mode == "ADSB":
            self._wf_pending = None
            self._wf_pending_time = None
            self._draw_aircraft(ix, iy, iw, ih, aircraft_snapshot, aircraft_status, paused, connected, err,
                                aircraft_error, aircraft_receiver, listening=aircraft_listen, source=aircraft_source,
                                comms_mhz=aircraft_comms, scanning=aircraft_scan, retained=aircraft_retained)
        elif mode == "VTX":
            self._wf_pending = None
            self._wf_pending_time = None
            if self.overlay is None or self.overlay_kind != "vtx":
                scr.put(ix + 2, iy + 2, "VTX active",
                        theme.DIM, maxw=iw - 4)
        else:
            acquisition = (profile.key, acquisition_generation, gain, bandwidth)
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
                        if aio_direct_sampling(mode, centre, radio_caps):
                            status += " | HF direct"
                        if mode in SIDEBAND_MODES:
                            if rf_afc_hz:
                                status += " | offset %+.2f kHz" % (rf_afc_hz / 1000)
                        elif rf_afc_hz is not None:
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
                # squelch and seek prefixes do not hide playback errors. Beside
                # a plot the row count depends on the size and mode alone, so
                # the plot does not move when the squelch or a tone changes
                # the wording. Clauses stay whole; trailing ones go first.
                status_lines = widgets.pack_clauses(status, iw - 2)
                if show_spectrum:
                    reserved = 1 if iw - 2 >= (104 if mode in VOICE_MODES else 72) else 2
                    reserved = max(1, min(reserved, ih - 9))
                    status_lines = (status_lines + [""] * reserved)[:reserved]
                if (connected and mode == "FM" and fm_rds is not None and fm_rds.rt and not paused
                        and not fm_seeking and ih >= 12):
                    # Radiotext on its own row; a short panel keeps the spectrum.
                    status_lines.append("RT " + clean_text(fm_rds.rt, iw - 5))
                status_lines = status_lines[:max(1, ih - 2)]
                extra_audio_hints = not show_spectrum
                for offset, line in enumerate(status_lines):
                    scr.put(ix + 1, iy + offset, line, theme.YELLOW if fm_seeking else theme.CYAN, maxw=iw - 2)
                iy, ih = iy + len(status_lines), ih - len(status_lines)
            self._draw_spectrum_area(ix, iy, iw, ih, profile, mode, band, pano, pano_peak, live, live_peak,
                                     pano_f0, pano_f1, live_f0, live_f1, wf_row, aps,
                                     centre, peak_hold, connected, err, acquisition, wf_acquired_at, waiting,
                                     row_current=(spec is not None and measurement is not None and
                                                  wf_acquired_at == measurement.acquired_at),
                                     visible=show_spectrum, trigger_db=trigger_db)
        # status + key bars. Trailing fields are dropped by the bar when the line is short.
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
            rates = "Mode S / ADS-B" if aircraft_source == "1090" else aircraft_radio.label
            extra = " │ %g MS/s %s" % (aircraft_radio.rate / 1e6, aircraft_radio.program)
            if aircraft_listen:
                rates, extra = "airband AM", " │ 2.4 MS/s 48 kHz mono"
        elif mode == "DATA":
            rates, extra = "DATA", " │ 2.4 MS/s"
        elif mode == "TETRA":
            rates, extra = "TETRA downlink", " │ 2.4 MS/s"
        else:
            rates = "survey"
            extra = ""
        if profile.key == "aiov2":
            if aio_direct_sampling(mode, centre, radio_caps):
                bw = "bypass"
            else:
                bw = bandwidth_text(profile, aio_programmed_bandwidth(mode, bandwidth))
            # Ahead of the long FFT clause, so a narrow line keeps the filter
            # after it has dropped the sample rate.
            bw = " │ bw " + bw
            extra = bw + extra if mode in ("LIVE", *AUDIO_MODES) else extra + bw
        else:
            extra += " │ bw %s" % ("wide" if mode == "VTX" or not bandwidth else "%d MHz" % bandwidth)
        # A connected receiver keeps its current measurement ahead of the
        # firmware version. Errors and receiver handoffs own the full line.
        left, rightbar = "connecting...", ""
        companion = "Wi-Fi " + self._wifi_status_text() if wifi_enabled else ""
        if connected:
            sensor = "%.1f°C" % temperature if temperature is not None else "--°C"
            rightbar = "%s%s │ %.0f kB/s │ %s │ ui %.0f fps" % (rates, extra, bytes_per_s / 1000.0, sensor, self.fps)
            room = scr.w - len(rates) - 4
            source = device or "no device"
            if len(source) > room:
                source = source.partition(" on ")[0]
            left = join_fit([source, fw], room, sep=" │ ")
        if profile.key == "ac1200":
            left = (device or "AC1200") if connected else "connecting to AC1200..."
            rightbar = ("passive Bluetooth LE | controller RSSI (dBm)" if mode == "BLE"
                        else "frames via %s | receiver level (dBm)" % (wifi_monitor.get("source") or "monitor capture")
                        if profile.monitor_hop and mode == "WIFI" else "passive Wi-Fi | driver RSSI (dBm)")
        elif wifi_enabled:
            receiver_name = "AIO v2" if profile.key == "aiov2" else profile.key.upper()
            left = "%s | %s" % (receiver_name if connected else receiver_name + " offline", companion)
        if len(receiver_profiles) > 1 or profile.key == "mediatek":
            inactive = ",".join(p.key for p in receiver_profiles if p.key != profile.key)
            status_text = receiver_status or ("active" if connected else "connecting")
            if status_text in ("active: " + profile.key, "idle: " + profile.key):
                status_text = status_text.split(":", 1)[0]
            left = "%s %s%s" % ("AC1200" if profile.key == "mediatek" else profile.key.upper(), status_text,
                                 " | idle " + inactive if inactive else "")
            if status_text.startswith(("switching", "handoff failed")):
                left = status_text
            elif wifi_enabled:
                # The survey companion still reports beside the tuned receiver;
                # a narrow bar names it before the receivers F3 would reach.
                left = "%s | %s" % (left if scr.w >= 60 else left.split(" | idle ")[0], companion)
            if profile.key == "mediatek":
                rightbar = "L%d" % lane
                if mode == "LIVE":
                    rightbar += " %dx%d │ %.2f kHz/bin" % (nfft, navg, profile.rates[rate] / nfft / 1000)
                rightbar += " │ %g MS/s snapshots; gaps │ %s" % (
                    profile.rates[rate] / 1_000_000, profile.level_reference)
                if mode == "WIFI":
                    rightbar = "frames via %s | receiver level (dBm)" % (wifi_monitor.get("source") or "monitor capture")
                elif mode == "BLE":
                    rightbar = "passive Bluetooth LE | controller RSSI (dBm)"
                elif mode == "VTX":
                    rightbar = "410 us captures | line sync and sampled lines, no picture"
        if not connected and err:
            # A failure takes priority over idle receivers and a companion
            # scan. Keep an in-progress handoff in view.
            left, rightbar = clean_text(err, 200), companion
            if receiver_status.startswith(("switching", "handoff failed")):
                left, rightbar = join_fit([receiver_status, left], scr.w - 2), ""
            elif companion or len(receiver_profiles) > 1:
                name = {"aiov2": "AIO v2", "mediatek": "AC1200"}.get(profile.key, profile.key.upper())
                label = name + " offline | " + left
                if len(label) <= scr.w - 2:
                    left = label
        if show_spectrum:
            scr.shadow_floor = scr.h - 3   # keep the peak strip legible under a short panel
            unit = "dBFS" if "dBFS" in profile.level_reference else "dB"
            peak_width = scr.w
            if review is not None and len(frames) > 1 and self.panel is None and self.tune_entry is None:
                # A short row gives the timeline the whole width. Keep the
                # selected peak in the status bar unless an error needs it.
                peak_width = scr.w - len(frames) - 8
                if peak_width < 40:
                    peak_width = 0
                    if connected and not err:
                        peak = review.peaks[review.index]
                        left = "Peak —" if peak is None else "Peak %.6f MHz %+.2f %s" % (*peak, unit)
                self._review_target = review.draw(scr, peak_width)
            if peak_width:
                spectrum_view.draw_peak(scr, spec, sf0, sf1, measurement, unit, peak_width)
        widgets.draw_status_bar(scr, scr.h - 2, left, rightbar)
        if self.tune_entry is not None:
            keys = actions.panel_keybar(actions.Snapshot(profile, mode=mode, owner="frequency"))
        elif self.overlay is not None and self.overlay_kind == "aircraft":
            keys = actions.panel_keybar(actions.Snapshot(profile, mode=mode, owner="aircraft", paused=paused, muted=fm_muted))
        elif self.overlay is not None and (self.overlay_kind != "airband" or scr.h >= 18):
            # Panels carry their own controls; main-view shortcuts do not run here.
            keys = []
        else:
            keys = ui_controls.context_keys(
                profile.key, mode, spectrum_style=self.spectrum_style, show_spectrum=show_spectrum,
                airband=self.overlay is not None and self.overlay_kind == "airband",
                **self._aircraft_controls(aircraft_source, aircraft_retained, owner=self.overlay_kind),
                map_mode=self._aircraft_map_mode, width=scr.w, paused=paused,
                muted=fm_muted, ble_hop=ble_hop, continuous=continuous, recording=recording,
                wifi_enabled=wifi_enabled, receiver_profiles=receiver_profiles, profile=profile,
                wifi_view=self._wifi_view, survey_channel=survey_channel)
        active = set()
        if show_spectrum and self.panel is None and self.tune_entry is None:
            if peak_hold:
                active.add("p")
            if paused:
                active.add("Space")
            if trigger_db is not None:
                active.add("!")
        shown = widgets.draw_menu_bar(scr, scr.h - 1, keys, active_keys=active)
        if extra_audio_hints and self.panel is None and self.tune_entry is None:
            # Continue the footer in spare space below the audio status.
            # A full set of decoder readings takes precedence.
            x, y = 2, scr.h - 4
            for key, label in keys:
                if key not in ("Space", "←→", "f") or key in shown:
                    continue
                end = x + len(key) + 1 + len(label)
                if end > scr.w - 2:
                    break
                scr.put(x, y, key, theme.CYAN, bold=True)
                scr.put(x + len(key) + 1, y, label, theme.TEXT)
                x = end + 2
        if self.tune_entry is not None:
            t = " tune %s MHz " % widgets.frequency_entry(self.tune_entry, self.tune_cursor)
            left = max(2, scr.w - 2 - len(t))
            cut = self._notice_cut(2, left, len(t))
            scr.fill(cut, 2, left - cut, 1)
            scr.put(left, 2, t, theme.BLACK, theme.YELLOW, True, maxw=scr.w - 4)
            for row, line in enumerate(wrap_lines([self.tune_error], scr.w - 6), 3):
                if row >= scr.h - 3:
                    break
                if line:
                    scr.put(2, row, (" " + line + " ").ljust(scr.w - 4),
                            theme.BLACK, theme.YELLOW, maxw=scr.w - 4)
        if self.panel is not None:
            self._refresh_overlay()
            if self.panel is not None:
                self.panel.draw()
        # Leave the isometric cursor reading and history ages visible
        # while confirming a marker change over the plot.
        self._draw_notice(iy + 2 if self._plot is not None and self.spectrum_style == "isometric" else 2)
        # A passing visit owns no input. Notices and the operator's work win.
        now = time.monotonic()
        available = (self.panel is None and self.tune_entry is None and now >= self.toast_until
                     and self._receiver_request is None and self._input_mode() == mode
                     and not recording and trigger_db is None and not paused and not receiver_fault
                     and self._aircraft_replay_at is None and mode != "VTX")
        if self.sarge.visit(now, available):
            sarge_view.draw(self, now)
        if list_view and self.panel is None and self.tune_entry is None:
            self._workspace_pointer = (scr.cells, profile.key, mode, self._wifi_view)
        scr.flush()

    # ------------------------------------------------------------ survey view
    def _wifi_rows(self):
        """Networks as the last completed survey listed them, strongest first."""
        with self.lock:
            return list(self.state.aps)

    @staticmethod
    def _wifi_identity(ap):
        return ap[0], ap[1]

    def _select_wifi(self, rows):
        identities = [self._wifi_identity(ap) for ap in rows]
        if self._wifi_selected not in identities:
            self._wifi_selected = identities[0] if identities else None
            self._wifi_scroll = 0

    def _draw_spectrum_area(self, x, y, w, h, profile, mode, band, pano, pano_peak, live, live_peak,
                            pano_f0, pano_f1, live_f0, live_f1, wf_row, aps,
                            centre, peak_hold, connected, err, acquisition, acquired_at=None, waiting="",
                            row_current=False, visible=True, trigger_db=None):
        scr = self.scr
        if mode in ("PANO", "WIFI"):
            data, peak, f0, f1 = pano, pano_peak, pano_f0, pano_f1
        else:
            data, peak, f0, f1 = live, live_peak, live_f0, live_f1
        cursor = centre
        isometric = self.spectrum_style == "isometric"
        # Stack trace and waterfall above one shared frequency axis. At
        # 40x12 there are three plot rows and still one history row.
        spec_h = max(3, round((h - 3) * .64))
        wf_y = y + spec_h + 1
        wf_h = h - spec_h - 3
        inner_width = w
        # Grow the margin gradually so widening the window never narrows
        # the plot. The colour key is outside the tuning target.
        margin = min(4, max(0, w - 54)) if not isometric and wf_h >= 3 else 0
        w -= margin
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
        history = self._review.history if self._review is not None and self._review.history is not None else self.wf
        if not isometric and data is not None:
            self._plot = (x + 6, y, plot_w, h, f0, f1)
        pk = peak if peak_hold else None
        reference = self._reference_mhz
        label, readout, caption_readout = spectrum_view.heading(
            inner_width, mode, data, f0, f1, cursor, profile.frequency_digits, peak=pk,
            reference=reference, history=history if isometric else None, now=now)
        if data is None:
            msg = waiting or ("waiting for the radio..." if connected else (err or "connecting to the radio..."))
            message_y, message_h = (y + 1, h - 1) if isometric else (y, spec_h)
            lines = wrap_lines([msg], w - 2)[:message_h]
            top = message_y + (message_h - len(lines)) // 2
            for offset, line in enumerate(lines):
                scr.put(x + max(1, (w - len(line)) // 2), top + offset, line, theme.DIM, maxw=w - 2)
            lo, hi = self.lo_db, self.hi_db
        else:
            samples = spectrum_view.visible_history(history) if isometric else None
            lo, hi = self._range(data, pk, samples)
            # Subpixel drift in automatic limits would recolour and resend
            # the entire history between sweeps. Keep both plots on the same
            # scale until it moves a pixel, without changing measured values.
            if not isometric and scr.sixel and scr.cell_px and self.auto_range:
                pixel = min(.25, (hi - lo) / (spec_h * scr.cell_px[1]))
                if self._flat_limits is not None and not self._range_snap:
                    old_lo, old_hi = self._flat_limits
                    if abs(lo - old_lo) < pixel and abs(hi - old_hi) < pixel:
                        lo, hi = old_lo, old_hi
                self._flat_limits = lo, hi
            else:
                self._flat_limits = None
            markers = []
            carrier_markers = []
            if self.show_labels:
                carrier_markers = [(p.hint.label, p.mhz, theme.ORANGE)
                                   for p in self.signals if p.hint is not None]
                markers.extend(channel_markers(f0, f1, plot_w))
                # Strongest in this span, not the strongest anywhere. A loud
                # 2.4 GHz list used to crowd out every 5 GHz name.
                in_view = [a for a in aps if f0 <= a[1] <= f1]
                bw_colour = bw_colours()
                for a in in_view[:max(8, plot_w // 6)]:
                    rssi = "%d" % a[2]
                    name = a[4][:max(0, 12 - len(rssi) - 1)]
                    markers.append(("%s %s" % (name, rssi) if name else rssi, a[1], bw_colour.get(a[3], theme.LIME)))
            if isometric:
                self._plot = spectrum_view.draw_isometric(
                    scr, x, y + 1, w, h - 1, data, history, lo, hi, f0, f1,
                    cursor_mhz=cursor, peak=pk, markers=[*carrier_markers, *markers],
                    marks=[p.mhz for p in self.signals[:measure.AXIS_MARKS]],
                    frequency_digits=profile.frequency_digits, now=now,
                    reference_mhz=reference, caption_readout=caption_readout, trigger_db=trigger_db,
                    samples=samples)
            else:
                widgets.draw_spectrum(scr, x, y, w, h, data, lo, hi, f0, f1, pk, cursor, markers,
                                      marks=[p.mhz for p in self.signals[:measure.AXIS_MARKS]],
                                      frequency_digits=profile.frequency_digits,
                                      priority_markers=carrier_markers, reference_mhz=reference, trigger_db=trigger_db,
                                      history_height=wf_h + 1, outline=True)
        heading_y = y if isometric else wf_y - 1
        if not isometric:
            scr.fill(x, heading_y, inner_width, 1, bg=theme.MENU_BG)
        scr.put(x, heading_y, label, theme.TITLE if isometric else theme.MENU_FG, bold=True, maxw=inner_width)
        if readout:
            scr.put(x + inner_width - len(readout) - 1, heading_y, readout, theme.VALUE, bold=not isometric)
        if isometric:
            return
        self._draw_bw_key(x, heading_y, inner_width, label, readout, profile)
        if wf_h > 0:
            oldest = history.draw(scr, x + 6, wf_y, plot_w, wf_h, lo, hi)
            if margin == 4:
                spectrum_view.draw_scale(scr, x + w + 1, wf_y, wf_h, pixels=bool(oldest))
            # Ages are the rows on screen. An empty waterfall does not claim
            # to be several seconds deep.
            filled = len(oldest)
            if filled:
                newest_age = history.age_at(0, now)
                scr.put(x, wf_y, "now" if newest_age < 1 else "%ds" % round(newest_age), theme.DIM, maxw=5)

                def age_at(line):
                    return max(1, round(history.age_at(oldest[line], now)))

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

    def _update_measure(self, db, f0, f1, aps, generation, kind, measurement, profile):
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
        # A classifier looking at a previous trace must not see later activity.
        historical = self._review is not None and self._review.history is not None
        history = None if historical else self._spectrum_history(key, n, now)
        labelled = carriers.label_peaks(db, f0, f1, floor, rtl=profile.key == "aiov2",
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

    def _draw_bw_key(self, x, y, w, label, readout, profile):
        """20/40/80/160 colour key, centred in whatever the separator has spare."""
        if not self.show_labels or profile.key == "aiov2":
            return
        parts = (("20", theme.LIME), ("40", theme.YELLOW), ("80", theme.ORANGE), ("160", theme.PINK))
        prefix = "bw "
        legend_w = len(prefix) + sum(len(t) for t, _ in parts) + len(parts) - 1
        left = x + len(label)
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

    def _catcher_window(self, total, step=0):
        # The receiver frame uses five rows and the table reserves four.
        # Keep the first visible rank in view after resize or expiry.
        size = max(1, self.scr.h - 9)
        self._catcher_start = min(self._catcher_start, max(0, total - 1))
        page = self._catcher_start // size
        if step:
            page = max(0, min(page + step, (total - 1) // size))
            self._catcher_start = page * size
        return page * size, min(total, (page + 1) * size)

    def page_catcher(self, key):
        with self.lock:
            total = len(self.state.ble_devices)
        self._catcher_window(total, -1 if key == "UP" else 1)

    def scroll_data(self, key):
        if not self.state.paused:
            self.say("Pause with Space to scroll reports", log=False)
            return
        if key == "BACKSPACE":
            self._data_scroll = 0
        else:
            self._data_scroll = max(0, self._data_scroll + (1 if key == "DOWN" else -1))

    def _draw_data(self, x, y, w, h, centre, paused, connected, running, error, reports, count):
        kind = packet_radio.protocol(centre)
        source = {"APRS": "AX.25 1200 baud", "AIS": "AIS A+B 161.975 / 162.025",
                  "Sensors": "rtl_433 240 kS/s"}.get(kind, "Select a preset")
        status = ("Offline" if not connected else "Paused" if paused else
                  "Receiving" if running else "Stopped" if error else "Starting")
        total = "1 report" if count == 1 else "%d reports" % count
        header = join_fit([status, total, source], w, sep="  ")
        self.scr.put(x, y, header, theme.VALUE, maxw=w)
        lines = []
        if error:
            lines += wrap_lines([(clean_text(error, 200), theme.YELLOW)], w)
        if not reports:
            self._data_scroll = 0
            lines += [(source, theme.DIM)] if source not in header else []
            lines += [("Waiting for a decoded report" if running else "No reports yet", theme.DIM),
                      ("", theme.DIM), ("Left/Right changes the preset", theme.VALUE),
                      ("144.8 APRS  162 AIS  433.92 sensors", theme.DIM),
                      ("f tunes MHz    3 returns to LIVE", theme.DIM)]
        else:
            if not paused:
                self._data_scroll = 0
            for index, (stamp, text) in enumerate(reports):
                lines.extend(wrap_lines([(stamp + "  " + text, theme.VALUE if index == 0 else theme.DIM)], w))
                if len(lines) >= self._data_scroll + h - 1:
                    break
            self._data_scroll = min(self._data_scroll, max(0, len(lines) - h + 1))
        for row, (line, colour) in enumerate(lines[self._data_scroll:self._data_scroll + h - 1]):
            self.scr.put(x, y + row + 1, line, colour, maxw=w)

    def _draw_ble(self, x, y, w, h, devices, channel, packets, hop, gain, default_gain, connected, paused):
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
            fmt = "%-17s %-15.15s %6s %5s %4s %2s %4s  %-10s %s"
            hdr = fmt % ("ADDRESS", "PDU", "dBFS", "N", "CRC", "CH", "AGE", "VENDOR", "NAME")
        elif counted:
            fmt = "%-17s %6s %5s %2s %4s %s"
            hdr = fmt % ("ADDRESS", "dBFS", "N", "CH", "AGE", "NAME")
        else:
            fmt = "%-17s %6s %s"
            hdr = fmt % ("ADDRESS", "dBFS", "NAME")
        scr.put(x + 1, y, hdr, theme.LABEL, None, True, maxw=w - 2)
        scr.hline(x + 1, y + 1, w - 2, "─", theme.GRID)
        first, end = self._catcher_window(len(rows))
        if not rows:
            prompt = ("Waiting for the receiver." if not connected else
                      "Paused. Space resumes reception." if paused else
                      "Waiting for BLE packets." if hop else "Channel locked. Press t to hop.")
            scr.put(x + 1, y + 3, prompt, theme.VALUE)
        if first or end < len(rows):
            summary = "%d-%d of %d by level  ↑↓ page" % (first + 1, end, len(rows))
            scr.put(x + 1, y + h - 2, summary, theme.CYAN, maxw=w - 2)
        now = time.time()
        name_width = w - (12 if wide else 2) - hdr.index("NAME")
        for i, d in enumerate(rows[first:end]):
            age = now - d.get("last", now)
            fg = theme.WHITE if age < 2 else theme.TEXT if age < 10 else theme.DIM
            name = table_field(d.get("name", ""), name_width) or "—"
            level = "%.1f" % d.get("rssi", 0)
            if counted:
                count = count_text(d.get("count", 0), 5)
                last_channel = d.get("chan", "--")
                elapsed = age_text(age) if "last" in d else "--"
            if wide:
                line = fmt % (d["addr"], d.get("type", ""), level, count, count_text(d.get("crc_ok", 0), 4),
                              last_channel, elapsed, table_field(d.get("vendor", ""), 10), name)
            elif counted:
                line = fmt % (d["addr"], level, count, last_channel, elapsed, name)
            else:
                line = fmt % (d["addr"], level, name)
            scr.put(x + 1, y + 2 + i, line, fg, None, maxw=(w - 12) if wide else (w - 2))
            if wide:
                bar = "█" * max(0, min(8, int((d.get("rssi", -90) + 90) / 6)))
                scr.put(x + w - 10, y + 2 + i, bar, theme.LIME if age < 2 else theme.DIM)
        gain_txt = "gain held at %d while catching" % gain if default_gain else "gain %d" % gain
        state = (", hopping" if hop else ", locked") if connected else ""
        channel_txt = "channel %d (%d MHz%s)" % (channel, BLE_ADV[channel], state)
        foot = join_fit([channel_txt, "packets %d" % packets, "devices %d" % len(rows),
                         gain_txt if connected else ""], w - 2, "  ")
        scr.put(x + 1, y + h - 1, foot, theme.DIM, None, maxw=w - 2)

    # ------------------------------------------------------------ main loop
    def _quiet_spectrum(self, now):
        """Only a bare, paused spectrum can wait between repaints."""
        if (self.headless or self.demo or self.resized or self.panel is not None
                or self.tune_entry is not None or now < self.toast_until
                or self._receiver_request is not None or self._wf_pending is not None
                or self._mode_request is not None and not self._mode_request[1].is_set()):
            return False
        with self.lock:
            s = self.state
            return (s.paused and s.mode in ("LIVE", "PANO") and s.connected and not s.error
                    and s.wf_acc is None and not s.survey_running and not s.audio_record)

    def splash(self):
        scr = self.scr
        scr.clear()
        if self._draw_size_warning():
            return
        name_h = len(theme.LOGO)
        # The name, two rows, the receiver line, a row, the tip: ten rows
        # from the name's top. The mark stands over them, a row apart, as
        # tall as the screen has rows to spare and columns to hold.
        top = max(1, scr.h // 2 - name_h)
        least, most = widgets.SPLASH_MARK_ROWS
        rows = min(most, scr.h - 13)
        while rows >= least and logo.columns(rows, scr.cell_px) + 2 > scr.w:
            rows -= 1
        if rows >= least:
            top = (scr.h - (rows + 11)) // 2
            widgets.draw_mark(scr, (scr.w - logo.columns(rows, scr.cell_px)) // 2, top, rows)
            top += rows + 1
        widgets.draw_logo(scr, top, small=False)
        tagline = "spectrum hog for the uConsole"
        receiver = "%s  ·  v%s" % (receiver_name(self.state.profile), VERSION)
        sub = tagline + "  ·  " + receiver
        if len(sub) > scr.w - 2:
            scr.put((scr.w - len(tagline)) // 2, top + name_h + 1, tagline, theme.DIM)
            sub = receiver
        scr.put((scr.w - len(sub)) // 2, top + name_h + 2, sub, theme.CYAN)
        tip = "connecting to the radio..." if not self.demo else "demo radio, no hardware"
        scr.put((scr.w - len(tip)) // 2, top + name_h + 4, tip, theme.DIM)
        scr.flush(force=True)

    def run(self, frames: Optional[int] = None, dump: Optional[str] = None, fps: float = 12.0, survey: bool = False):
        with ExitStack() as cleanup:
            self._running = True
            cleanup.callback(self.badge.close)      # the radio goes back to what it was doing
            cleanup.callback(self.elrs_link.close)
            cleanup.callback(self.mesh.close)
            cleanup.callback(self._close_gps)
            cleanup.callback(self._aircraft_audio.close)
            if self.aircraft_log is not None:
                cleanup.callback(self.aircraft_log.close)
            if self._owned_output is not None:
                cleanup.callback(self._owned_output.close)
            self._ensure_gps()
            if self.video_port is not None:
                from .video_bridge import VideoBridge

                def video_snapshot():
                    with self.lock:
                        s = self.state
                        if s.profile.key == "c5" and s.mode == "VTX" and s.connected and not s.paused:
                            return s.vtx_snapshot
                        return None

                bridge = VideoBridge(video_snapshot, port=self.video_port)
                bridge.start()
                cleanup.callback(bridge.close)
                self.engine.log("Video feed: " + bridge.url)
            if any("ADSB" in profile.modes for profile in
                   (self.state.receiver_profiles or (self.state.profile,))):
                # A later receiver/mode switch or first GPS fix can open the
                # map while streaming. Finish its JSON decode beforehand.
                aircraft_map_data.preload()
            self.engine.start()
            cleanup.callback(self.engine.join, timeout=3.0)
            try:
                if survey and not actions.card_scans(self.state.profile, self.state.wifi_enabled):
                    self.engine.post("mode", "WIFI")
                if not self.headless:
                    self.sarge.start(time.monotonic())
                    cleanup.callback(self._restore_tty)
                    self._setup_tty()
                    cleanup.callback(self.scr.leave)
                    self.scr.enter()
                    # The terminal says within milliseconds whether it draws
                    # pictures. The start screen waits for that, a tenth of
                    # a second at most, so that the mark is drawn once; an
                    # answer that comes later draws it again.
                    # The logo yields to the first key without eating it.
                    t0 = time.monotonic()
                    pictured = None
                    while time.monotonic() - t0 < 1.2 and not self.quit:
                        pictures = bool(self.scr.sixel and self.scr.cell_px)
                        asking = self._sixel_asked and time.monotonic() - t0 < 0.1
                        if pictured != pictures and not (pictured is None and asking):
                            self.splash()
                            pictured = pictures
                        key = self._read_key(0.01 if pictured is None else 0.05)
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
                next_paused_draw = 0.0
                while not self.quit:
                    had_input = False
                    if not self.headless:
                        timeout = max(0.0, next_frame - time.monotonic())
                        for _ in range(INPUT_BATCH_LIMIT):
                            key = self._read_key(timeout)
                            if key is None:
                                break
                            had_input = True
                            if isinstance(key, tuple) and key[0] == "mouse":
                                self._handle_mouse(*key[1:])
                            else:
                                self.handle_key(key)
                            if self.quit:
                                break
                            timeout = 0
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
                    # Check input, resize and acquisition at the normal cadence.
                    # Skip rebuilding frozen plots, even before Screen.flush()
                    # can recognise identical pixels. After input, draw again
                    # on the next tick to pick up queued receiver changes.
                    if had_input or period >= PAUSED_REDRAW_S or not self._quiet_spectrum(now):
                        next_paused_draw = 0.0
                    elif now < next_paused_draw:
                        next_frame = min(next_frame, next_paused_draw)
                        continue
                    else:
                        next_paused_draw = now + PAUSED_REDRAW_S
                    self.fps = 0.9 * self.fps + 0.1 / max(1e-3, now - self._last_frame) if self.fps else fps
                    self._last_frame = now
                    self.draw()
                    self.frame += 1
                    if frames is not None and self.frame >= frames:
                        break
            finally:
                with ExitStack() as shutdown:
                    shutdown.callback(self.engine.post, "quit")
                    shutdown.callback(self._aircraft_audio.cancel)
                    if self.sarge.until is not None:
                        self.sarge.close(time.monotonic())
                    if self.panel is not None:
                        self.panel.close("shutdown")
                if dump:
                    with open(dump, "w") as f:
                        f.write(self.scr.dump_text())
