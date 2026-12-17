# SPDX-License-Identifier: GPL-3.0-or-later
"""Continuous AIO packet reception. One Decoder per uninterrupted tuning."""
from __future__ import annotations

import binascii
import collections
import json
import math
import shutil

import numpy as np

from . import fm, packets
from .iq_decoder import IQDecoder
from .proto import HogError, clean_text

# The dial selects the demodulator. Both AIS channels share a single passband.
PRESETS = (144.8, 162.0, 433.92, 868.3, 915.0, 315.0, 144.39, 144.64, 145.175)
AIS_CHANNELS = (161.975, 162.025)
BANDS = "DATA takes 144-148, 161.975/162/162.025, 310-320, 433-435, 863-870 or 902-928 MHz"


def protocol(mhz):
    if 144 <= mhz <= 148:
        return "APRS"
    if mhz in (*AIS_CHANNELS, 162.0):
        return "AIS"
    if 310 <= mhz <= 320 or 433 <= mhz <= 435 or 863 <= mhz <= 870 or 902 <= mhz <= 928:
        return "Sensors"
    return None


def preset(mhz, key):
    if key == "HOME":
        return PRESETS[0]
    if key == "END":
        return PRESETS[-1]
    index = min(range(len(PRESETS)), key=lambda i: abs(PRESETS[i] - mhz))
    return PRESETS[(index + (-1 if key in ("LEFT", "PGUP") else 1)) % len(PRESETS)]


_FLAG = bytes((0, 1, 1, 1, 1, 1, 1, 0))
_FIVE = b"\x01" * 5
# Ten AX.25 addresses, control, PID, 256 information bytes, FCS and stuffing.
_MAX_BITS = 330 * 8 * 6 // 5


def _frame(bits):
    """Check HDLC stuffing and the X.25 residue, then restore LSB-first octets."""
    if not 56 <= len(bits) <= _MAX_BITS or _FIVE + b"\x01" in bits or bits.endswith(_FIVE):
        return None
    bits = bits.replace(_FIVE + b"\x00", _FIVE)
    if len(bits) % 8:
        return None
    wire = np.frombuffer(bits, np.uint8)
    # crc_hqx shifts MSB first. Pack in transmission order for this check.
    if binascii.crc_hqx(np.packbits(wire), 0xffff) != 0x1d0f:
        return None
    return np.packbits(wire[:-16], bitorder="little").tobytes()


class _SymbolClock:
    """Follow Bell 202 tone changes when a packet outlasts a fixed phase."""

    def __init__(self, step):
        self.step = step
        self.phase = 0.0
        self.previous = self.level = False

    def process(self, samples):
        bits, offsets = bytearray(), []
        phase, previous, level = self.phase, self.previous, self.level
        # Phase runs from -half a symbol to +half, with zero at the
        # expected transition. Correct a quarter of the error at each
        # edge to follow drift without chasing individual noisy crossings.
        half = self.step / 2
        for i, high in enumerate((samples > 0).tolist()):
            if high != previous:
                phase *= 0.75
                previous = high
            phase += 1
            if phase >= half:
                phase -= self.step
                bits.append(high == level)
                offsets.append(i)
                level = high
        self.phase, self.previous, self.level = phase, previous, level
        return bits, offsets


class _HDLC:
    """Try each sampling phase. Merge only copies of the same closing flag."""

    def __init__(self, step, thresholds, *, track_clock=False):
        self.step = step
        self.thresholds = thresholds
        self.clock = _SymbolClock(step) if track_clock else None
        self.previous = np.zeros(step, np.float32)
        self.tails = {}
        self.count = 0
        self.last = None

    def _frames(self, key, bits, offsets):
        tail = self.tails.get(key, b"")
        data = tail + bits
        start = data.find(_FLAG)
        while start >= 0:
            end = data.find(_FLAG, start + 8)
            if end < 0:
                break
            packet = _frame(data[start + 8:end])
            if packet:
                # The last bit of the closing flag always falls in this
                # read, even when the clock moved or the flag straddled it.
                yield self.count + offsets[end + 7 - len(tail)], packet
            start = end
        # Only a final flag and its unfinished frame can carry over.
        if start < 0 or len(data) - start > _MAX_BITS + 15:
            self.tails[key] = data[-7:]
        else:
            self.tails[key] = data[start:]

    def process(self, samples):
        step = self.step
        joined = np.concatenate((self.previous, samples))
        self.previous = joined[-step:].copy()
        found = []
        for threshold in self.thresholds:
            high = joined > threshold
            # NRZI: no transition means one. Keep phase across short reads.
            bits = high[step:] == high[:-step]
            for phase in range(step):
                first = (phase - self.count) % step
                offsets = range(first, len(samples), step)
                found.extend(self._frames((threshold, phase), bits[first::step].tobytes(), offsets))
        if self.clock:
            found.extend(self._frames(None, *self.clock.process(samples)))
        self.count += len(samples)
        packets_out = []
        for at, packet in sorted(found):
            if self.last and at - self.last[0] <= step and packet == self.last[1]:
                continue
            self.last = (at, packet)
            packets_out.append(self.last)
        return packets_out


class _Channel:
    """240 kS/s complex to 48 kHz FM discriminator, then Bell 202 or AIS."""

    def __init__(self, offset, aprs):
        self.mixer = fm._Mixer(240000, offset)
        self.channel = fm._Decimator(fm._lowpass(241, 6500 if aprs else 9600, 240000),
                                     5, np.complex64)
        self.previous = 0j
        if aprs:
            # One symbol per 40 audio samples. Remove the DC term of each
            # correlator so carrier error cannot favour the 2200 Hz tone.
            self.tones = []
            for hz in (1200, 2200):
                kernel = np.exp(2j * np.pi * hz / 48000 * np.arange(40))
                self.tones.append(fm._Decimator((kernel - kernel.mean()).astype(np.complex64),
                                                5, np.float32))
            self.hdlc = _HDLC(8, (0,), track_clock=True)
        else:
            self.tones = None
            self.smooth = fm._Decimator(np.ones(3, np.float32) / 3, 1, np.float32)
            # Five samples per 9600 baud symbol. A bank of thresholds also
            # handles short bursts whose carrier is off by a few kHz.
            self.hdlc = _HDLC(5, (-2400, -1200, 0, 1200, 2400))

    def process(self, wide):
        self.mixer.process(wide)
        channel = self.channel.process(wide)
        if not len(channel):
            return []
        delta = np.empty_like(channel)
        delta[0] = channel[0] * self.previous.conjugate()
        delta[1:] = channel[1:] * channel[:-1].conj()
        self.previous = channel[-1]
        hz = np.angle(delta) * (48000 / (2 * np.pi))
        if self.tones:
            mark, space = (np.abs(tone.process(hz)) for tone in self.tones)
            return self.hdlc.process(mark - space)
        return self.hdlc.process(self.smooth.process(hz))


class _Sensors(IQDecoder):
    label = "Weather sensor decoder"

    def __init__(self, mhz, cancelled):
        executable = shutil.which("rtl_433")
        if not executable:
            raise HogError("Missing rtl_433. Install rtl-433 for weather sensors")
        super().__init__(cancelled, executable)
        self.mhz = mhz
        self.reports = collections.deque(maxlen=64)

    def command(self):
        # Disable automatic config loading, including network outputs and
        # recording. Read only the AIO stream on stdin, never claim a tuner.
        return [self.executable, "-c", "/dev/null", "-r", "cu8:-", "-s", "240000",
                "-f", str(round(self.mhz * 1e6)), "-F", "json", "-C", "si"]

    def consume(self, line):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(row, dict) or not isinstance(row.get("model"), str):
            return
        model = clean_text(row["model"], 48)
        fields = []
        for key, value in row.items():
            if key in ("time", "model", "mic") or not isinstance(value, (str, int, float)):
                continue
            if isinstance(value, float) and not math.isfinite(value):
                continue
            fields.append("%s=%s" % (clean_text(key, 32), clean_text(value, 48)))
            if len(fields) >= 16:
                break
        if model and fields:
            self.reports.append(model + "  " + "  ".join(fields))

    def process(self, wide):
        raw = np.clip(np.rint(wide.view(np.float32) * 128), -128, 127).astype(np.int8)
        self.feed(raw.tobytes())
        reports = list(self.reports)
        self.reports.clear()
        return reports


class Decoder:
    """Translate the offset AIO stream once, even when reading both AIS channels."""

    def __init__(self, mhz, correction_hz=0.0, cancelled=None):
        kind = protocol(mhz)
        if kind is None:
            raise HogError(BANDS)
        self.lo = round((162.0 if kind == "AIS" else mhz) + fm.LO_OFFSET_MHZ, 6)
        self.mixer = fm._Mixer(fm.SAMPLE_RATE, 250000 + correction_hz)
        self.wide = fm._Decimator(fm._lowpass(481, 100000, fm.SAMPLE_RATE), 10, np.complex64)
        self.sensors = None
        if kind == "Sensors":
            self.sensors = _Sensors(mhz, cancelled)
            self.sensors.start()
        elif kind == "APRS":
            self.channels = [("AX.25", _Channel(0, True), packets.ax25)]
        else:
            self.channels = [("AIS A", _Channel(-25000, False), packets.ais),
                             ("AIS B", _Channel(25000, False), packets.ais)]

    def feed(self, iq):
        samples = fm._complex(iq)
        self.mixer.process(samples)
        wide = self.wide.process(samples)
        if self.sensors:
            return self.sensors.process(wide)
        reports = []
        for name, channel, parse in self.channels:
            for at, frame in channel.process(wide.copy() if len(self.channels) > 1 else wide):
                text = parse(frame)
                if text:
                    reports.append((at, name + "  " + text))
        # Both AIS channels share a sample clock. Merge on the closing flag
        # before the engine reverses this batch for its newest-first display.
        return [text for _, text in sorted(reports)]

    def close(self):
        if self.sensors:
            self.sensors.close()
