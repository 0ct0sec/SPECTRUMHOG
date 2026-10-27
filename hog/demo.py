# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Synthetic radio with the same interface as proto.C5Radio, for running the
UI without hardware (`python3 -m hog --demo`) and for headless tests."""
from __future__ import annotations

import math
import random
import time

import numpy as np

from .proto import Capture, CspecBlock, DeviceInfo, GfskPacket, HogError, RATE_HZ, Spectrum, VfmBlock, VfmLine, validate_survey


class DemoRadio:
    def __init__(self, seed: int = 1):
        self.rng = np.random.default_rng(seed)
        self.random = random.Random(seed)
        self.mhz = 2412
        self.port_name = "demo"
        self.bytes_in = 0
        self.info = DeviceInfo()
        self.gain = None
        self._led = False
        self.t0 = time.monotonic()
        self.log = lambda s: None
        # emitters: (centre MHz, width MHz, level dB, duty 0..1, kind)
        self.emitters = [
            (2412, 20, 38, 0.9, "wifi"), (2437, 20, 46, 0.7, "wifi"), (2462, 40, 30, 0.5, "wifi"),
            (2402, 1, 24, 0.3, "ble"), (2426, 1, 24, 0.3, "ble"), (2480, 1, 24, 0.3, "ble"),
            (2441, 1, 42, 1.0, "cw"), (2470, 2, 20, 0.6, "hop"),
            (5180, 80, 34, 0.6, "wifi"), (5500, 40, 28, 0.5, "wifi"), (5745, 80, 40, 0.8, "wifi"),
            (5805, 20, 44, 0.9, "wifi"), (5880, 16, 36, 1.0, "video"),
        ]
        self._cspec_hdr = None
        self._gfsk = None
        self._vfm = None
        self._vfm_source = 0
        self._stop_at = 0.0

    # ------------------------------------------------------------ transport-ish
    def open(self):
        self.info = DeviceInfo(family="DEMO", protocol=6, mode="burst", max_samples=32704,
                               caps={"SWEEP", "SPECDB", "CSPEC", "GFSKPKT", "CAPT", "TEMP", "FWOPT",
                                     "HOG", "SURVEY", "SURVEYCHAN", "HOGSTAT", "LED", "DEMODFM", "PARLIO"},
                               limits={"gain": [0, 127, 1], "rates": list(RATE_HZ.values()), "lockMHz": [[2130, 2730], [4790, 5990]]},
                               fwopt="FWOPT demo", hog="HOG demo xiao-esp32c5")
        return self.info

    def close(self):
        pass

    def sync(self):
        pass

    def identify(self):
        return self.info

    def set_freq(self, mhz):
        self.mhz = int(mhz)

    def gain_hardware(self):
        self.gain = None

    def gain_manual(self, idx):
        self.gain = idx

    def bandwidth(self, mhz):
        pass

    def temperature(self):
        return 41.5 + 2.0 * math.sin(time.monotonic() / 30.0)

    def hog_status(self):
        return {"uptime_ms": int((time.monotonic() - self.t0) * 1000),
                "heap": 84872, "min_heap": 76000, "largest": 65536, "led": int(self._led)}

    def led(self, on):
        if type(on) not in (bool, int) or on not in (0, 1):
            raise HogError("LED state must be 0 or 1")
        self._led = bool(on)

    # ------------------------------------------------------------ signal model
    def _spectrum_db(self, centre: float, fs_mhz: float, nfft: int, integrate: float = 1.0) -> np.ndarray:
        f = centre + (np.arange(nfft) - nfft / 2) * fs_mhz / nfft
        noise = -62.0 + self.rng.normal(0, 1.6 / math.sqrt(integrate), nfft)
        # analog passband roll-off beyond +-20 MHz
        off = np.abs(f - centre)
        noise -= np.clip((off - 20.0) * 2.0, 0, 30)
        sig = np.full(nfft, -200.0)
        t = time.monotonic() - self.t0
        for fc, bw, lvl, duty, kind in self.emitters:
            if kind == "hop":
                fc = fc + 10 * math.sin(t * 0.7)
            on = self.random.random() < duty if kind != "cw" else True
            if not on:
                continue
            if kind == "wifi":
                shape = np.where(np.abs(f - fc) < bw / 2 * 0.9, lvl, lvl - 25 * np.clip(np.abs(f - fc) - bw / 2 * 0.9, 0, 6))
                shape = shape + self.rng.normal(0, 2.5, nfft)
            elif kind == "video":
                shape = lvl - 3.0 * np.abs(f - fc)
            else:
                shape = lvl - 40 * np.clip(np.abs(f - fc) - bw / 2, 0, 3)
            sig = np.maximum(sig, shape - 62.0)
        db = np.maximum(noise, sig)
        db[nfft // 2] += 18.0      # LO leakage spur
        return db

    def spec(self, rate, nfft, navg):
        fs = RATE_HZ[rate] / 1e6
        db = self._spectrum_db(self.mhz, fs, nfft, navg)
        bins = (db * 100).astype("<i2").tobytes()
        self.bytes_in += len(bins)
        time.sleep(0.004 + nfft * navg / 4e6)
        return Spectrum(self.mhz, nfft, RATE_HZ[rate], bins, 200, int((time.monotonic() - self.t0) * 1e6))

    def sweep(self, f0, f1, step, rate, nfft, navg, on_step=None):
        out = []
        for f in range(f0, f1 + 1, step):
            self.mhz = f
            s = self.spec(rate, nfft, navg)
            out.append(s)
            if on_step:
                on_step(s)
        return out

    def capture(self, n, rate):
        iq = self.rng.normal(0, 12, 2 * n).astype(np.int8).tobytes()
        self.bytes_in += len(iq)
        return Capture(n, RATE_HZ[rate], self.mhz, iq, 400, 0)

    def cspec_start(self, rate, nfft, navg, mode=1, stride=1):
        self._cspec_hdr = {"fs": RATE_HZ[rate], "nfft": nfft, "navg": navg, "mode": mode, "words": 8192, "lines": 8192 // (nfft * navg), "mhz": self.mhz}
        return dict(self._cspec_hdr)

    def cspec_iter(self, timeout=2.0):
        h = self._cspec_hdr
        seq = 0
        fs = h["fs"] / 1e6
        sh = max(0, int(math.log2(h["nfft"])) - 6)
        while True:
            lines = max(1, h["lines"])
            rows = []
            for _ in range(lines):
                db = self._spectrum_db(h["mhz"], fs, h["nfft"], h["navg"])
                rows.append(np.clip((db + 100) * 2 + 12 * sh, 0, 255))
            data = np.array(rows).astype(np.uint8).tobytes()
            self.bytes_in += len(data)
            time.sleep(8192 / h["fs"])
            seq += 1
            yield CspecBlock(seq, int((time.monotonic() - self.t0) * 1e6), lines, h["nfft"], h["mode"], 0, data)

    def cspec_stop(self):
        return "END CSPEC demo"

    def gfsk_start(self, rate=4, R=2, kbps=1000, mode=0, length=64, chan=-1, **kw):
        self._gfsk = {"fin": 8000000, "R": R, "fout": 4000000, "sps": 4, "mode": mode, "mhz": self.mhz}
        return dict(self._gfsk)

    _DEMO_DEVICES = [
        ("5c:f3:70:9a:11:22", "ADV_IND", "Apple", ""), ("c4:9e:8d:01:ab:cd", "ADV_NONCONN", "Google", ""),
        ("e8:1f:2a:77:00:03", "ADV_IND", "", "uConsole-Fan"), ("a0:76:4e:12:34:56", "ADV_IND", "Espressif", "ESP32-C5"),
        ("d4:3a:2c:9f:88:10", "ADV_SCAN", "Xiaomi", "Mi Band 7"), ("00:1a:7d:da:71:13", "ADV_IND", "Nordic", ""),
    ]

    def gfsk_iter(self, timeout=2.0, on_idle=None):
        seq = 0
        while True:
            time.sleep(0.02 + self.random.random() * 0.05)
            addr, ptype, vendor, name = self.random.choice(self._DEMO_DEVICES)
            pdu = self._make_pdu(addr, ptype, vendor, name)
            seq += 1
            self.bytes_in += len(pdu)
            yield GfskPacket(seq, int((time.monotonic() - self.t0) * 1e6), 1 | 4, -40 - self.random.random() * 30, 0, 250000, 0, pdu)

    def _make_pdu(self, addr, ptype, vendor, name):
        from . import ble
        types = {v: k for k, v in ble.PDU_TYPES.items()}
        companies = {v: k for k, v in ble.COMPANIES.items()}
        body = bytes(int(x, 16) for x in addr.split(":"))[::-1]
        ad = b""
        if name:
            nb = name.encode()
            ad += bytes([len(nb) + 1, 0x09]) + nb
        if vendor and vendor in companies:
            cid = companies[vendor]
            ad += bytes([5, 0xFF, cid & 0xFF, cid >> 8, 0x01, 0x02])
        ad += bytes([2, 0x01, 0x06])
        payload = body + ad
        return bytes([types[ptype] | 0x40, len(payload)]) + payload

    def gfsk_stop(self):
        return "END GFSK demo"

    def vfm_source(self, source):
        if source not in (0, 1):
            raise HogError("VFM source must be 0 or 1")
        self._vfm_source = source

    def vfm_start(self, rate=2, px=96, std=0, pol=0, *, D=0, sel=1, kbps=800):
        self._vfm = dict(fin=RATE_HZ[rate], D=D or (2 if rate == 2 else 1),
                         px=px, std=std, pol={0: 0, 1: 2, 2: 1}[pol], sel=sel,
                         rate_Bps=kbps * 1000, words=8192, mhz=self.mhz)
        return dict(self._vfm)

    def vfm_iter(self, timeout=0.5, on_idle=None):
        """A moving synthetic PAL scene at F8 (5880 MHz), clearly marked by UI."""
        h = self._vfm
        seq, field = 0, 0
        started_us = int((time.monotonic() - self.t0) * 1e6)
        while self._vfm is h:
            if h["mhz"] not in (5878, 5880):
                time.sleep(min(timeout, 0.05))
                if on_idle is not None and on_idle():
                    return
                continue
            time.sleep(0.02)
            seq += 1
            rows = []
            phase = field * 0.04
            field_us = started_us + field * 20000
            x = np.linspace(0, 1, h["px"])
            # Both fields cover the same field-height raster. A moving bright
            # square and horizon make a stopped or stale preview conspicuous.
            for row in range(field % 2, 288, 2):
                y = row / 288
                luma = np.full(h["px"], 90 if y < 0.5 else 135, dtype=float)
                luma += x * 40
                square = (abs(x - (0.5 + 0.3 * math.sin(phase))) < 0.09) & (abs(y - 0.4) < 0.12)
                luma[square] = 213
                line_number = (336 if field % 2 else 23) + row
                flags = 1 | 8 | (2 if field % 2 else 0)
                t16 = (field_us * 16 + row * 64 * 16) & 0xFFFFFFFF
                rows.append(VfmLine(line_number, flags, field & 255, t16,
                                    np.clip(luma, 64, 213).astype(np.uint8).tobytes()))
            field += 1
            self.bytes_in += len(rows) * (8 + h["px"])
            yield VfmBlock(seq, field_us, h["px"],
                           0, -900, 200, 3, tuple(rows))

    def vfm_stop(self):
        self._vfm = None
        return "END VFM demo"

    def survey(self, dwell_ms=120, band=0, on_line=None, *, channel=0):
        try:
            validate_survey(dwell_ms, band, channel)
        except ValueError as exc:
            raise HogError(str(exc)) from None
        t0 = time.monotonic()
        time.sleep(min(0.4, dwell_ms / 1000.0) if channel else 0.4)
        aps = [("3c:84:6a:11:22:33", 2412, -48, 20, "uConsole-HQ"), ("f0:9f:c2:aa:bb:cc", 2437, -60, 40, "neon_cafe"),
               ("18:e8:29:00:11:22", 2462, -71, 20, "<hidden>"), ("3c:84:6a:11:22:34", 5180, -52, 80, "uConsole-HQ-5G"),
               ("b4:fb:e4:99:88:77", 5745, -66, 80, "Pirate Radio"), ("dc:a6:32:12:34:56", 5805, -58, 20, "raspberrypi")]
        if band == 2:
            aps = [a for a in aps if a[1] < 3000]
        elif band == 5:
            aps = [a for a in aps if a[1] > 3000]
        if channel:
            mhz = 2484 if channel == 14 else 2407 + 5 * channel if band == 2 else 5000 + 5 * channel
            aps = [a for a in aps if a[1] == mhz]
        self.mhz = -1
        if on_line:
            for ap in aps:
                on_line("SVA %s %d %d %d %s" % ap)
            on_line("END SURVEY %d %d" % (len(aps), int((time.monotonic() - t0) * 1e6)))
        return {"channels": [], "aps": aps}
