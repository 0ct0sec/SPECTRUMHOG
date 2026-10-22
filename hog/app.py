# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""SPECTRUMHOG terminal application: DOS overlays, neon colours, one engine thread."""
from __future__ import annotations

import os
import select
import signal
import sys
import termios
import threading
import time
import tty
from typing import Optional

import numpy as np

from . import theme, widgets
from .engine import BANDS, BLE_ADV, Engine, NFFTS, RATES, State, WIFI24
from .proto import RATE_HZ
from .screen import Screen

BANDWIDTHS = [0, 11, 16, 24, 32, 40]
VERSION = "0.1.0"

KEYMAP = {
    "\x1b[A": "UP", "\x1b[B": "DOWN", "\x1b[C": "RIGHT", "\x1b[D": "LEFT", "\x1b[H": "HOME", "\x1b[F": "END",
    "\x1b[1~": "HOME", "\x1b[4~": "END", "\x1b[5~": "PGUP", "\x1b[6~": "PGDN", "\x1bOA": "UP", "\x1bOB": "DOWN",
    "\x1bOC": "RIGHT", "\x1bOD": "LEFT", "\x1bOH": "HOME", "\x1bOF": "END",
    "\x1bOP": "F1", "\x1bOQ": "F2", "\x1bOR": "F3", "\x1bOS": "F4", "\x1b[11~": "F1", "\x1b[12~": "F2",
    "\x1b[13~": "F3", "\x1b[14~": "F4", "\x1b[15~": "F5", "\x1b[17~": "F6", "\x1b[18~": "F7", "\x1b[19~": "F8",
    "\x1b[20~": "F9", "\x1b[21~": "F10", "\x1b": "ESC", "\r": "ENTER", "\n": "ENTER", "\t": "TAB", "\x7f": "BACKSPACE",
    "\x03": "CTRL-C", " ": "SPACE",
}
# Longest first so a complete F-key or arrow is not consumed as a bare Esc.
_SEQUENCES = tuple(sorted(
    ((k.encode("ascii"), v) for k, v in KEYMAP.items() if k[:1] == "\x1b"),
    key=lambda kv: len(kv[0]), reverse=True))

HELP = [
    ("MODES", theme.OVERLAY_TITLE),
    "  1 / 2       panorama 2.4 GHz / 5 GHz (device sweep, stitched)",
    "  3 / Enter   live spectrum at the cursor frequency",
    "  4           BLE advertising catcher (channels 37/38/39)",
    "  5           Wi-Fi survey: label the panorama with network names",
    "  Tab         next mode        Space  pause",
    ("TUNING", theme.OVERLAY_TITLE),
    "  Left/Right  cursor or centre -/+ 1 MHz      PgUp/PgDn  -/+ 20 MHz",
    "  Home/End    band edges",
    ("RECEIVER", theme.OVERLAY_TITLE),
    "  g / G       gain index down / up (PHY table index)   a  hardware AGC",
    "  b           analog bandwidth (0 = widest)   r  sample rate   n  FFT size",
    "  v           averages per spectrum           t  continuous engine (live)",
    ("DISPLAY", theme.OVERLAY_TITLE),
    "  p  peak hold   x  clear peaks and waterfall   w  toggle Wi-Fi labels",
    "  [ / ]  dB floor down / up   { / }  dB ceiling   z  auto range",
    ("TOOLS", theme.OVERLAY_TITLE),
    "  c  capture I/Q to captures/ (SigMF)   l  log   h or F1  this help   q  quit",
]


class App:
    def __init__(self, radio_factory, demo: bool = False, size=None, headless: bool = False):
        self.state = State()
        self.lock = threading.Lock()
        self.engine = Engine(radio_factory, self.state, self.lock)
        self.scr = Screen(out=open(os.devnull, "w") if headless else None)
        if size:
            self.scr.resize(size)
        self.headless = headless
        self.demo = demo
        self.overlay: Optional[widgets.Overlay] = None
        self.overlay_kind = ""
        self.wf = widgets.Waterfall(10)
        self.wf_mode = ""
        self._wf_pending = None
        self._wf_last = 0.0
        self.show_labels = True
        self.auto_range = True
        self.lo_db, self.hi_db = -70.0, 0.0
        self.quit = False
        self.resized = False
        self.frame = 0
        self.fps = 0.0
        self._last_frame = time.monotonic()
        self.toast = ""
        self.toast_until = 0.0
        self._keybuf = b""

    # ------------------------------------------------------------ terminal
    def _setup_tty(self):
        self.fd = sys.stdin.fileno()
        self.saved = termios.tcgetattr(self.fd)
        tty.setraw(self.fd)
        signal.signal(signal.SIGWINCH, lambda *_: setattr(self, "resized", True))

    def _restore_tty(self):
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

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
                return None
            self._keybuf += chunk
            if len(self._keybuf) > 512:
                self._keybuf = self._keybuf[-64:]
        return self._pop_key(0.03 if timeout > 0 else 0.0)

    def _pop_key(self, wait: float) -> Optional[str]:
        buf = self._keybuf
        if not buf:
            return None
        if buf[:1] == b"\x1b" and any(len(seq) > len(buf) and seq.startswith(buf) for seq, _ in _SEQUENCES):
            fd = getattr(self, "fd", None)
            if wait > 0 and fd is not None:
                ready, _, _ = select.select([fd], [], [], wait)
                if ready:
                    chunk = os.read(fd, 64)
                    if chunk:
                        self._keybuf += chunk
                        return self._pop_key(0.0)
                if buf == b"\x1b":
                    self._keybuf = b""
                    return "ESC"
                # waited out a sequence that never finished: keep the rest
                self._keybuf = buf[1:]
                return "ESC"
            if buf == b"\x1b" and fd is None:
                self._keybuf = b""
                return "ESC"
            return None
        if buf[:1] == b"\x1b":
            for seq, name in _SEQUENCES:
                if buf.startswith(seq):
                    self._keybuf = buf[len(seq):]
                    return name
            self._keybuf = buf[1:]
            return "ESC"
        self._keybuf = buf[1:]
        ch = bytes([buf[0]]).decode("latin1")
        return KEYMAP.get(ch, ch)

    # ------------------------------------------------------------ actions
    def say(self, text: str, seconds: float = 2.0):
        self.toast = text
        self.toast_until = time.monotonic() + seconds

    def open_overlay(self, kind: str):
        s = self.state
        if kind == "help":
            self.overlay = widgets.Overlay("SPECTRUMHOG %s  HELP" % VERSION, HELP, footer="Esc close")
        elif kind == "log":
            with self.lock:
                lines = list(s.log)[-60:]
            self.overlay = widgets.Overlay("LOG", lines or ["(empty)"], width=min(self.scr.w - 4, 100), footer="Esc close")
        elif kind == "aps":
            with self.lock:
                aps = list(s.aps)
            lines = ["%-17s %6s %5s %4s  %s" % ("BSSID", "MHz", "dBm", "BW", "SSID")]
            lines += ["%-17s %6d %5d %4d  %s" % (a[0], a[1], a[2], a[3], a[4]) for a in aps] or ["no survey yet: press 5"]
            self.overlay = widgets.Overlay("WI-FI NETWORKS (%d)" % len(aps), lines, width=min(self.scr.w - 4, 80),
                                           footer="Enter tune  Esc close", selectable=bool(aps))
            if aps:
                self.overlay.selected = 1
        elif kind == "capture":
            self.overlay = widgets.Overlay("CAPTURE I/Q", [
                "Snapshot at %.0f MHz, rate %d MS/s" % (s.centre_mhz, RATE_HZ[s.rate] // 1_000_000),
                "16384 samples -> captures/*.cs8 + .sigmf-meta", "", "Enter capture   Esc cancel"],
                footer="Enter / Esc")
        self.overlay_kind = kind

    def handle_key(self, key: str):
        s = self.state
        e = self.engine
        if self.overlay:
            if key in ("ESC", "q"):
                self.overlay = None
            elif key in ("UP", "DOWN", "PGUP", "PGDN") and self.overlay.selectable:
                self.overlay.move({"UP": -1, "DOWN": 1, "PGUP": -10, "PGDN": 10}[key])
            elif key == "ENTER":
                if self.overlay_kind == "capture":
                    e.post("capture", 16384)
                    self.say("capturing...")
                elif self.overlay_kind == "aps" and self.overlay.selectable and self.overlay.selected >= 1:
                    with self.lock:
                        aps = list(s.aps)
                    idx = self.overlay.selected - 1
                    if 0 <= idx < len(aps):
                        e.post("centre", aps[idx][1])
                        e.post("mode", "LIVE")
                self.overlay = None
            return
        if key in ("q", "F10", "CTRL-C"):
            self.quit = True
        elif key in ("h", "?", "F1"):
            self.open_overlay("help")
        elif key == "l":
            self.open_overlay("log")
        elif key == "1":
            e.post("band", "2.4")
            e.post("mode", "PANO")
        elif key == "2":
            e.post("band", "5")
            e.post("mode", "PANO")
        elif key in ("3", "ENTER"):
            e.post("mode", "LIVE")
        elif key == "4":
            e.post("mode", "BLE")
        elif key == "5":
            e.post("mode", "WIFI")
            self.say("Wi-Fi survey running...")
        elif key == "w":
            if s.aps:
                self.open_overlay("aps")
            else:
                self.show_labels = not self.show_labels
        elif key == "TAB":
            order = ["PANO", "LIVE", "BLE"]
            e.post("mode", order[(order.index(s.mode) + 1) % len(order)] if s.mode in order else "PANO")
        elif key == "SPACE":
            e.post("paused", not s.paused)
        elif key in ("LEFT", "RIGHT", "PGUP", "PGDN", "HOME", "END"):
            step = {"LEFT": -1, "RIGHT": 1, "PGUP": -20, "PGDN": 20}.get(key, 0)
            band = BANDS[s.band]
            lo, hi = (band["f0"], band["f1"]) if s.mode == "PANO" else (2130, 5990)
            new = band["f0"] if key == "HOME" else band["f1"] if key == "END" else s.centre_mhz + step
            e.post("centre", max(lo, min(hi, new)))
        elif key == "g":
            e.post("gain", max(0, (s.gain if s.gain is not None else 60) - 2))
        elif key == "G":
            e.post("gain", min(127, (s.gain if s.gain is not None else 60) + 2))
        elif key == "a":
            e.post("gain", None)
        elif key == "b":
            e.post("bandwidth", BANDWIDTHS[(BANDWIDTHS.index(s.bandwidth) + 1) % len(BANDWIDTHS)] if s.bandwidth in BANDWIDTHS else 0)
        elif key == "r":
            e.post("rate", RATES[(RATES.index(s.rate) + 1) % len(RATES)])
        elif key == "n":
            e.post("nfft", NFFTS[(NFFTS.index(s.nfft) + 1) % len(NFFTS)] if s.nfft in NFFTS else 1024)
        elif key == "v":
            e.post("navg", {1: 2, 2: 4, 4: 8, 8: 16, 16: 1}.get(s.navg, 4))
        elif key == "t":
            e.post("continuous", not s.continuous)
        elif key == "p":
            e.post("peak_hold", not s.peak_hold)
        elif key == "x":
            e.post("clear")
            self.wf.clear()
        elif key == "c":
            self.open_overlay("capture")
        elif key == "z":
            self.auto_range = True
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

    # ------------------------------------------------------------ drawing
    def _range(self, data: Optional[np.ndarray]):
        if not self.auto_range or data is None or len(data) == 0:
            return self.lo_db, self.hi_db
        finite = data[np.isfinite(data)]
        if len(finite) == 0:
            return self.lo_db, self.hi_db
        lo = float(np.percentile(finite, 8)) - 6.0
        hi = float(finite.max()) + 8.0
        hi = max(hi, lo + 30.0)
        # smooth so the plot does not jump
        self.lo_db = lo if self.frame < 3 else 0.85 * self.lo_db + 0.15 * lo
        self.hi_db = hi if self.frame < 3 else 0.85 * self.hi_db + 0.15 * hi
        return self.lo_db, self.hi_db

    def draw(self):
        scr, s = self.scr, self.state
        scr.clear()
        with self.lock:
            mode, band = s.mode, s.band
            pano, pano_peak = s.pano, s.pano_peak
            live, live_peak = s.live, s.live_peak
            pano_f0, pano_f1, live_f0, live_f1 = s.pano_f0, s.pano_f1, s.live_f0, s.live_f1
            new_rows, s.new_rows = s.new_rows, []
            aps = list(s.aps)
            devices = dict(s.ble_devices)
            err = s.error
            survey_time = s.survey_time
        if survey_time and survey_time != getattr(self, "_seen_survey", 0.0):
            self._seen_survey = survey_time
            self.say("survey: %d networks" % len(aps))
        mode_items = [("1", "2.4G"), ("2", "5G"), ("3", "LIVE"), ("4", "BLE"), ("5", "WIFI"), ("H", "Help"), ("Q", "Quit")]
        widgets.draw_menu_bar(scr, 0, mode_items)
        title = {"PANO": "%s PANORAMA" % BANDS[band]["name"], "LIVE": "LIVE %.0f MHz" % s.centre_mhz,
                 "BLE": "BLE ADVERTISING CATCHER", "WIFI": "WI-FI SURVEY"}.get(mode, mode)
        right = "PAUSED" if s.paused else ("AGC" if s.gain is None else "gain %d" % s.gain)
        scr.box(0, 1, scr.w, scr.h - 3, theme.BORDER, None, theme.DOUBLE, "SPECTRUMHOG  " + title, theme.TITLE, title_right=right)
        ix, iy, iw, ih = 1, 2, scr.w - 2, scr.h - 5
        if mode == "BLE":
            self._draw_ble(ix, iy, iw, ih, devices)
        else:
            self._draw_spectrum_area(ix, iy, iw, ih, mode, band, pano, pano_peak, live, live_peak,
                                     pano_f0, pano_f1, live_f0, live_f1, new_rows, aps)
        # status + key bars
        left = "%s │ %s" % (s.device or "no device", s.fw) if s.connected else (err or "connecting...")
        rates = ("%.1f sweeps/s" % s.sweeps_per_s) if mode == "PANO" else ("%.0f fps" % s.frames_per_s if mode == "LIVE" else "%d pkts" % s.ble_packets)
        if mode == "PANO":
            plan = BANDS[band]
            extra = " │ step %d MHz %d-pt x%d" % (plan["centres"][2], plan["nfft"], plan["navg"])
        else:
            extra = " │ %d MS/s %d-pt x%d%s" % (RATE_HZ[s.rate] // 1_000_000, s.nfft, s.navg, " cont" if s.continuous else "")
        extra += " │ bw %s" % ("auto" if not s.bandwidth else "%d MHz" % s.bandwidth)
        rightbar = "%s%s │ %.0f kB/s │ %s │ ui %.0f fps" % (rates, extra, s.bytes_per_s / 1000.0,
                                                           "%.1f°C" % s.temperature if s.temperature else "--°C", self.fps)
        widgets.draw_status_bar(scr, scr.h - 2, left, rightbar)
        keys = [("←→", "tune"), ("PgUp/Dn", "±20"), ("G/g", "gain"), ("A", "agc"), ("B", "bw"), ("R", "rate"), ("N", "fft"),
                ("T", "cont"), ("P", "peak"), ("X", "clear"), ("C", "capture"), ("W", "labels"), ("L", "log")]
        widgets.draw_menu_bar(scr, scr.h - 1, keys, theme.MENU_BG, theme.MENU_FG, theme.CYAN)
        if self.toast and time.monotonic() < self.toast_until:
            t = " %s " % self.toast
            scr.put(scr.w - 2 - len(t), 2, t, theme.BLACK, theme.YELLOW, True)
        if self.overlay:
            self.overlay.draw(scr)
        scr.flush(force=self.resized)
        self.resized = False

    def _draw_spectrum_area(self, x, y, w, h, mode, band, pano, pano_peak, live, live_peak,
                            pano_f0, pano_f1, live_f0, live_f1, new_rows, aps):
        scr, s = self.scr, self.state
        if mode == "PANO" or (mode == "WIFI"):
            data, peak, f0, f1 = pano, pano_peak, pano_f0, pano_f1
            cursor = s.centre_mhz
        else:
            data, peak, f0, f1 = live, live_peak, live_f0, live_f1
            cursor = None
        spec_h = max(8, int(h * 0.48))
        wf_y = y + spec_h + 1
        wf_h = h - spec_h - 1
        plot_w = w - 6
        if self.wf_mode != mode + band or self.wf.width != plot_w:
            self.wf.resize(plot_w)
            self.wf_mode = mode + band
        if new_rows:
            # Pace the waterfall at about five rows per second: rows arriving in
            # between are max-held so short bursts stay visible, and the terminal
            # is not flooded with escape sequences at 26 sweeps/s.
            for row in new_rows:
                r = widgets.resample_max(np.asarray(row, dtype=float), plot_w)
                self._wf_pending = r if self._wf_pending is None or len(self._wf_pending) != len(r) else np.maximum(self._wf_pending, r)
        now = time.monotonic()
        if self._wf_pending is not None and now - self._wf_last >= 0.2:
            self.wf.push(self._wf_pending)
            self._wf_pending = None
            self._wf_last = now
        if data is None:
            msg = "waiting for the radio..." if s.connected else (s.error or "connecting to the C5...")
            scr.put(x + (w - len(msg)) // 2, y + spec_h // 2, msg, theme.DIM)
            lo, hi = self.lo_db, self.hi_db
        else:
            cols = widgets.resample_max(data, plot_w)
            pk = widgets.resample_max(peak, plot_w) if peak is not None and s.peak_hold else None
            lo, hi = self._range(cols)
            markers = []
            if self.show_labels:
                if f0 < 3000:
                    for ch, mhz in WIFI24.items():
                        if ch in (1, 6, 11, 13):
                            markers.append(("ch%d" % ch, mhz, theme.BLUE))
                    for ch, mhz in BLE_ADV.items():
                        markers.append(("ble%d" % ch, mhz, theme.PURPLE))
                for a in aps[:12]:
                    if f0 <= a[1] <= f1:
                        markers.append((a[4][:14], a[1], theme.LIME))
            widgets.draw_spectrum(scr, x, y, w, spec_h, cols, lo, hi, f0, f1, pk, cursor, markers)
        # waterfall separator with title
        scr.hline(x, wf_y - 1, w, theme.DOUBLE["h"], theme.BORDER)
        scr.cell(x - 1, wf_y - 1, theme.DOUBLE["lt"], theme.BORDER, None, True)
        scr.cell(x + w, wf_y - 1, theme.DOUBLE["rt"], theme.BORDER, None, True)
        label = " WATERFALL  %s " % ("%.0f-%.0f MHz" % (f0, f1) if data is not None else "")
        scr.put(x + 2, wf_y - 1, label, theme.TITLE, None, True)
        if wf_h > 0:
            self.wf.draw(scr, x + 6, wf_y, plot_w, wf_h, lo, hi)
            scr.put(x, wf_y, "now ▸", theme.DIM)
            if wf_h > 2:
                scr.put(x, wf_y + wf_h - 1, "past▸", theme.DIM)

    def _draw_ble(self, x, y, w, h, devices):
        scr, s = self.scr, self.state
        rows = sorted(devices.values(), key=lambda d: -d.get("rssi", -99))
        hdr = "%-17s %-12s %6s %5s %4s  %-10s %s" % ("ADDRESS", "PDU", "dBFS", "N", "CRC", "VENDOR", "NAME")
        scr.put(x + 1, y, hdr, theme.LABEL, None, True, maxw=w - 2)
        scr.hline(x + 1, y + 1, w - 2, "─", theme.GRID)
        now = time.time()
        for i, d in enumerate(rows[: h - 4]):
            age = now - d.get("last", now)
            fg = theme.WHITE if age < 2 else theme.TEXT if age < 10 else theme.DIM
            bar = "█" * max(0, min(8, int((d.get("rssi", -90) + 90) / 6)))
            line = "%-17s %-12s %6.1f %5d %4d  %-10s %s" % (d["addr"], d.get("type", ""), d.get("rssi", 0), d.get("count", 0),
                                                           d.get("crc_ok", 0), d.get("vendor", "")[:10], d.get("name", ""))
            scr.put(x + 1, y + 2 + i, line, fg, None, maxw=w - 12)
            scr.put(x + w - 10, y + 2 + i, bar, theme.LIME if age < 2 else theme.DIM)
        foot = "channel %d (%d MHz)  packets %d  devices %d   gain fixed at 60 while catching" % (
            s.ble_channel, BLE_ADV[s.ble_channel], s.ble_packets, len(rows))
        scr.put(x + 1, y + h - 1, foot, theme.DIM, None, maxw=w - 2)

    # ------------------------------------------------------------ main loop
    def splash(self):
        scr = self.scr
        scr.clear()
        logo_h = len(theme.LOGO)
        widgets.draw_logo(scr, max(1, scr.h // 2 - logo_h), small=False)
        sub = "spectrum hog for the uConsole  ·  XIAO ESP32-C5 radio  ·  v%s" % VERSION
        scr.put((scr.w - len(sub)) // 2, scr.h // 2 + 2, sub, theme.CYAN)
        tip = "connecting to the radio..." if not self.demo else "demo radio, no hardware"
        scr.put((scr.w - len(tip)) // 2, scr.h // 2 + 4, tip, theme.DIM)
        scr.flush(force=True)

    def run(self, frames: Optional[int] = None, dump: Optional[str] = None, fps: float = 12.0, survey: bool = False):
        self.engine.start()
        if survey:
            self.engine.post("mode", "WIFI")
        if not self.headless:
            self._setup_tty()
            self.scr.enter()
            self.splash()
            t0 = time.monotonic()
            while time.monotonic() - t0 < 1.2 and not self.quit:
                if self._read_key(0.1):
                    break
        try:
            period = 1.0 / fps
            while not self.quit:
                if self.resized:
                    self.scr.resize()
                if not self.headless:
                    key = self._read_key(period)
                    while key is not None:
                        self.handle_key(key)
                        key = self._read_key(0)
                else:
                    time.sleep(period)
                now = time.monotonic()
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
            if not self.headless:
                self.scr.leave()
                self._restore_tty()
            self.engine.join(timeout=3.0)
