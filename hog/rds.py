# SPDX-License-Identifier: GPL-3.0-or-later
"""Radio Data System decoding from the broadcast FM multiplex, NumPy only.

RDS rides on a 57 kHz suppressed subcarrier of the FM multiplex, locked to
the third harmonic of the 19 kHz stereo pilot: 1187.5 bit/s, differentially
encoded, biphase (Manchester) shaped with a 100 % cosine roll-off, then
double-sideband modulated. Groups of four 26-bit blocks carry a 16-bit word
and a 10-bit check word that also identifies the block (offset words A, B,
C or C', D). This decoder recovers the programme identification (PI), the
programme service name (PS), programme type (PTY), traffic flags, radiotext
(RT), the clock time (CT), alternative frequencies (AF) and the programme
type name (PTYN). Everything else is counted by group type only.

The multiplex arrives as the FM discriminator at 240 kHz in 100 ms blocks.
Each block is translated by 57 kHz, matched-filtered and decimated to
12 kHz; the pilot is extracted the same way and its cube supplies a
coherent carrier when it is strong enough. A non-data-aided estimate of the
squared signal removes the residual frequency and phase per block, since a
phase that is constant over a block is all the differential code needs.
Half-symbol instants come from the squared symbol stream's line at 2375 Hz;
each bit is the sign of the difference of its two halves, so a polarity
inversion changes nothing after differential decoding. Block
synchronisation needs two consecutive blocks whose offsets follow the
A-B-C-D order; bursts of up to five wrong bits are corrected from the
syndrome. Text uses the RDS basic character set. Nothing here identifies a
station beyond what it transmits about itself.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass
from datetime import datetime, timedelta
import math
from typing import Optional

import numpy as np

from . import fm, measure
from .proto import HogError

MPX_RATE = 240_000                   # the FM demodulator's discriminator rate
SUBCARRIER_HZ = 57_000
PILOT_HZ = 19_000
BIT_RATE = 1187.5
DECIMATION = 20
RATE = MPX_RATE // DECIMATION        # 12 kHz data rate after the matched filter
HALF_SYMBOL = RATE / (2 * BIT_RATE)  # 5.05 samples between the two halves of a bit
TAPS = 601
PILOT_MIN = 0.01          # mean pilot envelope for a coherent reference; 0.045 nominal
PILOT_STEREO = 0.02       # a pilot this strong means the station transmits stereo
FREQUENCY_SEARCH_HZ = 60  # residual subcarrier offset searched either side of zero
PAIRING_BIAS = 0.25       # extra opposite-sign fraction needed to re-pair half-symbols
SYNC_WINDOW = 16          # recent blocks judged for loss of synchronisation
SYNC_MIN_GOOD = 5         # fewer uncorrected blocks in that window drops synchronisation

GENERATOR = 0x5B9         # x^10 + x^8 + x^7 + x^5 + x^4 + x^3 + 1
OFFSETS = {"A": 0x0FC, "B": 0x198, "C": 0x168, "C'": 0x350, "D": 0x1B4}
OFFSET_NAMES = {value: name for name, value in OFFSETS.items()}
SEQUENCE = ("A", "B", "C", "D")
PTY_NAMES = (
    "None", "News", "Current affairs", "Information", "Sport", "Education", "Drama", "Culture",
    "Science", "Varied", "Pop music", "Rock music", "Easy listening", "Light classical",
    "Serious classical", "Other music", "Weather", "Finance", "Children's programmes",
    "Social affairs", "Religion", "Phone in", "Travel", "Leisure", "Jazz music", "Country music",
    "National music", "Oldies music", "Folk music", "Documentary", "Alarm test", "Alarm")
# RDS basic character set (IEC 62106 Annex E, code table G0 with its upper half).
_ASCII_SUBSTITUTIONS = {0x24: "¤", 0x5E: "―", 0x60: "‖", 0x7E: "¯"}
_UPPER_CHARSET = (
    "áàéèíìóòúùÑÇŞβ¡Ĳ"
    "âäêëîïôöûüñçşǧıĳ"
    "ªα©‰Ǧěňőπ€£$←↑→↓"
    "º¹²³±İńűµ¿÷°¼½¾§"
    "ÁÀÉÈÍÌÓÒÚÙŘČŠŽÐĿ"
    "ÂÄÊËÎÏÔÖÛÜřčšžđŀ"
    "ÃÅÆŒŷÝÕØÞŊŔĆŚŹŦð"
    "ãåæœŵýõøþŋŕćśźŧ ")
assert len(_UPPER_CHARSET) == 128


def character(code: int) -> str:
    """One RDS character; control codes and the unassigned 0x7F become a space."""
    code &= 0xFF
    if code < 0x20 or code == 0x7F:
        return " "
    if code < 0x80:
        return _ASCII_SUBSTITUTIONS.get(code, chr(code))
    return _UPPER_CHARSET[code - 0x80]


def syndrome(block: int) -> int:
    """Remainder of a 26-bit block by the generator polynomial.

    The check word is the information word's remainder plus an offset word,
    so an error-free block's syndrome is its offset word.
    """
    reg = block & 0x3FFFFFF
    for bit in range(25, 9, -1):
        if reg >> bit & 1:
            reg ^= GENERATOR << (bit - 10)
    return reg


def check_word(data: int, offset: str) -> int:
    """The 10 check bits that follow a 16-bit word under the named offset."""
    return syndrome((data & 0xFFFF) << 10) ^ OFFSETS[offset]


def _burst_table():
    """Syndrome to error pattern for every burst of at most five bits."""
    table = {}
    for start in range(26):
        for pattern in range(1, 32, 2):
            error = pattern << start
            if error >= 1 << 26:
                continue
            table.setdefault(syndrome(error), error)
    return table


BURSTS = _burst_table()


def matched_taps(taps: int = TAPS, rate_hz: int = MPX_RATE) -> np.ndarray:
    """Receiver half of the data shaping: cos(pi f td / 4) up to 2375 Hz.

    Transmitter and receiver share the 100 % cosine roll-off equally; the
    overall pulse is then zero at every other half-symbol instant, so the two
    halves of a bit are read without interference from their neighbours.
    """
    position = (np.arange(taps) - (taps - 1) / 2) / rate_hz
    x = 4 * position * BIT_RATE
    kernel = (np.sinc(x + 0.5) + np.sinc(x - 0.5)) * np.blackman(taps)
    return (kernel / kernel.sum()).astype(np.float32)


def _follows(previous: str, name: str) -> bool:
    order = {"A": ("B",), "B": ("C", "C'"), "C": ("D",), "C'": ("D",), "D": ("A",)}
    return name in order[previous]


def mjd_date(mjd: int):
    """Modified Julian Date to (year, month, day), as the RDS standard computes it."""
    years = int((mjd - 15078.2) / 365.25)
    months = int((mjd - 14956.1 - int(years * 365.25)) / 30.6001)
    day = mjd - 14956 - int(years * 365.25) - int(months * 30.6001)
    k = 1 if months in (14, 15) else 0
    return 1900 + years + k, months - 1 - k * 12, day


def clock_time(b: int, c: int, d: int) -> Optional[str]:
    """Group 4A clock time as local time with its UTC offset, or None when invalid."""
    mjd = ((b & 3) << 15) | (c >> 1)
    hour = ((c & 1) << 4) | (d >> 12)
    minute = (d >> 6) & 0x3F
    offset = (d & 0x1F) * (-30 if d >> 5 & 1 else 30)
    if hour > 23 or minute > 59 or not 15079 <= mjd <= 88069:
        return None
    year, month, day = mjd_date(mjd)
    try:
        utc = datetime(year, month, day, hour, minute)
    except ValueError:
        return None
    local = utc + timedelta(minutes=offset)
    sign = "-" if offset < 0 else "+"
    return "%s UTC%s%02d:%02d" % (local.strftime("%Y-%m-%d %H:%M"), sign, abs(offset) // 60, abs(offset) % 60)


AF_LF_MF_FOLLOWS = 250


def alternative_mhz(code: int) -> Optional[float]:
    """An AF code's VHF frequency; counts, fillers and LF/MF markers give None."""
    return round(87.5 + 0.1 * code, 1) if 1 <= code <= 204 else None


def _bytes(word):
    """A block's two character codes, or (None, None) for a failed block."""
    return (None, None) if word is None else (word >> 8, word & 0xFF)


@dataclass(frozen=True)
class StationInfo:
    """What the station has said about itself so far; relative, not verified."""
    pi: Optional[int] = None
    ps: str = ""              # complete eight-character programme service name
    ps_partial: str = ""      # segments received so far; unreceived ones are spaces
    pty: Optional[int] = None
    tp: Optional[bool] = None
    ta: Optional[bool] = None
    music: Optional[bool] = None
    stereo: Optional[bool] = None    # decoder identification d0
    rt: str = ""
    rt_complete: bool = False
    ptyn: str = ""
    af: tuple = ()
    ct: Optional[str] = None
    synced: bool = False
    pilot: bool = False
    pilot_level: float = 0.0
    groups: int = 0
    group_counts: tuple = ()
    blocks: int = 0
    block_errors: int = 0
    corrected: int = 0

    @property
    def pty_name(self) -> str:
        return PTY_NAMES[self.pty] if self.pty is not None and 0 <= self.pty < 32 else ""

    @property
    def name(self) -> str:
        """The PS name, else the PI code, else nothing."""
        if self.ps:
            return self.ps
        return "PI %04X" % self.pi if self.pi is not None else ""

    def summary(self) -> str:
        """One line for a status bar: name, programme type and traffic flags."""
        parts = [self.name]
        if self.pty:
            parts.append(self.pty_name)
        if self.ta:
            parts.append("TA")
        elif self.tp:
            parts.append("TP")
        return " · ".join(part for part in parts if part)


class _Station:
    """Fields assembled from decoded groups; a new PI starts afresh."""

    def __init__(self):
        self.pi = None
        self.ps = [None] * 8
        self.rt = [None] * 64
        self.rt_ab = None
        self.rt_version = None
        self.rt_length = 64
        self.pty = self.tp = self.ta = self.music = self.stereo = None
        self.ptyn = [None] * 8
        self.ptyn_ab = None
        self.af = set()
        self.ct = None
        self.counts = collections.Counter()
        self.groups = 0

    def _reset_texts(self):
        self.ps = [None] * 8
        self.rt = [None] * 64
        self.rt_ab = None
        self.rt_version = None
        self.rt_length = 64
        self.ptyn = [None] * 8
        self.ptyn_ab = None
        self.af = set()
        self.ct = None
        self.pty = self.tp = self.ta = self.music = self.stereo = None

    def group(self, a, b, c, d):
        """Decode one group; None marks a block that failed its check."""
        if a is not None:
            if self.pi is not None and a != self.pi:
                self._reset_texts()
            self.pi = a
        if b is None:
            return
        gtype, version = b >> 12, (b >> 11) & 1
        self.counts["%d%s" % (gtype, "AB"[version])] += 1
        self.groups += 1
        self.tp = bool(b >> 10 & 1)
        self.pty = (b >> 5) & 0x1F
        if gtype == 0:
            self.ta = bool(b >> 4 & 1)
            self.music = bool(b >> 3 & 1)
            segment = b & 3
            if segment == 3:
                self.stereo = bool(b >> 2 & 1)
            if d is not None:
                self.ps[2 * segment], self.ps[2 * segment + 1] = _bytes(d)
            if version == 0 and c is not None:
                first, second = _bytes(c)
                # After the LF/MF marker the second code is a kilohertz
                # frequency, not a VHF one; those are not listed.
                codes = () if first == AF_LF_MF_FOLLOWS else (first, second)
                for code in codes:
                    mhz = alternative_mhz(code)
                    if mhz is not None and len(self.af) < 25:
                        self.af.add(mhz)
        elif gtype == 2:
            flag = (b >> 4) & 1
            if flag != self.rt_ab or version != self.rt_version:
                self.rt = [None] * 64
                self.rt_length = 64 if version == 0 else 32
                self.rt_ab = flag
                self.rt_version = version
            segment = b & 0xF
            if version == 0:
                codes = [*_bytes(c), *_bytes(d)]
                start = 4 * segment
            else:
                codes = _bytes(d)
                start = 2 * segment
            for index, code in enumerate(codes):
                position = start + index
                if code is None or position >= len(self.rt):
                    continue
                self.rt[position] = code
            # 0x0D ends the text that is stored now. A later group can
            # overwrite that marker, so the end is not allowed to stick
            # at the shortest position ever seen.
            limit = 64 if self.rt_version != 1 else 32
            self.rt_length = next((index for index, stored in enumerate(self.rt[:limit]) if stored == 0x0D), limit)
        elif gtype == 4 and version == 0 and c is not None and d is not None:
            self.ct = clock_time(b, c, d) or self.ct
        elif gtype == 10 and version == 0:
            flag = (b >> 4) & 1
            if flag != self.ptyn_ab:
                self.ptyn = [None] * 8
                self.ptyn_ab = flag
            segment = b & 1
            for index, code in enumerate((*_bytes(c), *_bytes(d))):
                if code is not None:
                    self.ptyn[4 * segment + index] = code

    @staticmethod
    def _text(codes, length=None):
        codes = codes if length is None else codes[:length]
        return "".join(" " if code is None else character(code) for code in codes)

    def snapshot(self, *, synced, pilot_level, blocks, errors, corrected) -> StationInfo:
        ps = self._text(self.ps)
        rt = self._text(self.rt, self.rt_length)
        return StationInfo(
            pi=self.pi, ps=ps.strip() if all(code is not None for code in self.ps) else "",
            ps_partial=ps.rstrip(), pty=self.pty, tp=self.tp, ta=self.ta, music=self.music,
            stereo=self.stereo, rt=rt.rstrip(),
            rt_complete=bool(self.rt_ab is not None
                             and all(code is not None for code in self.rt[:self.rt_length])),
            ptyn=self._text(self.ptyn).strip() if any(code is not None for code in self.ptyn) else "",
            af=tuple(sorted(self.af)), ct=self.ct, synced=synced,
            pilot=pilot_level >= PILOT_STEREO, pilot_level=pilot_level,
            groups=self.groups, group_counts=tuple(sorted(self.counts.items())),
            blocks=blocks, block_errors=errors, corrected=corrected)


class _BlockSync:
    """Differential decoding, block synchronisation and burst correction."""

    def __init__(self):
        self.reg = 0
        self.count = 0
        self.position = 0
        self.last_bit = 0
        self.synced = False
        self.expected = 0
        # Offset-word matches seen while unsynchronised, as (name, position).
        # A random match between two true blocks must not displace the first.
        self.candidates = collections.deque()
        self.recent = collections.deque(maxlen=SYNC_WINDOW)
        self.blocks = self.errors = self.corrected = 0
        self.group = [None] * 4

    def feed(self, raw_bits, station: _Station):
        for raw in raw_bits:
            bit = raw ^ self.last_bit
            self.last_bit = raw
            self.reg = ((self.reg << 1) | bit) & 0x3FFFFFF
            self.position += 1
            self.count += 1
            if self.count < 26:
                continue
            if self.synced:
                self.count = 0
                self._block(station)
                continue
            name = OFFSET_NAMES.get(syndrome(self.reg))
            if name is None:
                continue
            while self.candidates and self.position - self.candidates[0][1] > 26:
                self.candidates.popleft()
            if any(self.position - at == 26 and _follows(previous, name) for previous, at in self.candidates):
                self.synced = True
                self.count = 0
                self.candidates.clear()
                self.recent.clear()
                self.group = [None] * 4
                self._store(name, self.reg >> 10, station)
                continue
            self.candidates.append((name, self.position))

    def _store(self, name, data, station):
        index = SEQUENCE.index("C" if name == "C'" else name)
        self.group[index] = data
        if name == "C'" and self.group[0] is None:
            # Version B repeats the PI here, including when initial block
            # synchronisation or an uncorrectable error lost block A.
            self.group[0] = data
        self.expected = (index + 1) % 4
        if self.expected == 0:
            station.group(*self.group)
            self.group = [None] * 4

    def _lose_sync(self):
        self.synced = False
        self.count = 0
        self.candidates.clear()
        self.recent.clear()
        self.group = [None] * 4

    def _block(self, station):
        expected = SEQUENCE[self.expected]
        names = ("C", "C'") if expected == "C" else (expected,)
        if expected == "C" and self.group[1] is not None:
            names = ("C'" if self.group[1] >> 11 & 1 else "C",)
        value = syndrome(self.reg)
        name = OFFSET_NAMES.get(value)
        corrected = False
        if name not in names:
            name = None
            candidates = []
            for candidate in names:
                error = BURSTS.get(value ^ OFFSETS[candidate])
                if error is not None:
                    candidates.append((candidate, error))
            # Without a valid block B the two offset words can give
            # different plausible repairs. Do not invent a word or PI.
            if len(candidates) == 1:
                name, error = candidates[0]
                self.reg ^= error
                corrected = True
        self.blocks += 1
        if name is not None:
            self.corrected += corrected
            # More than a third of random syndromes have a burst repair.
            # Corrections recover payload, but only exact offset matches
            # establish that this is still the aligned block stream.
            self.recent.append(not corrected)
            self._store(name, self.reg >> 10, station)
        else:
            self.errors += 1
            self.recent.append(False)
            self.group[self.expected] = None
            self.expected = (self.expected + 1) % 4
            if self.expected == 0:
                station.group(*self.group)
                self.group = [None] * 4
        if len(self.recent) == SYNC_WINDOW and sum(self.recent) < SYNC_MIN_GOOD:
            self._lose_sync()


class Decoder:
    """Streaming RDS decoder fed with the FM demodulator's 240 kHz multiplex.

    ``process`` consumes one contiguous block (100 ms blocks are intended)
    and refreshes ``info``. Create a new decoder after an I/Q discontinuity.
    """

    def __init__(self, rate_hz: int = MPX_RATE):
        if rate_hz != MPX_RATE:
            raise HogError("RDS decoding needs the 240 kHz FM multiplex")
        self._pilot_mixer = fm._Mixer(rate_hz, PILOT_HZ)
        self._data_mixer = fm._Mixer(rate_hz, SUBCARRIER_HZ)
        self._pilot_filter = fm._Decimator(fm._lowpass(TAPS, 800, rate_hz), DECIMATION, np.complex64)
        self._data_filter = fm._Decimator(matched_taps(TAPS, rate_hz), DECIMATION, np.complex64)
        self._nco_phase = 0.0
        self._phase = None
        self._pending = np.empty(0, dtype=np.float32)
        self._paired = False
        self._no_clock_samples = 0
        self._sync = _BlockSync()
        self._station = _Station()
        self.pilot_level = 0.0
        self.offset_hz = 0.0
        self.info = StationInfo()

    def process(self, multiplex) -> StationInfo:
        mpx = np.asarray(multiplex, dtype=np.float32).ravel()
        if not len(mpx):
            return self.info
        pilot = mpx.astype(np.complex64)
        self._pilot_mixer.process(pilot)
        pilot = self._pilot_filter.process(pilot)
        data = mpx.astype(np.complex64)
        self._data_mixer.process(data)
        data = self._data_filter.process(data)
        if not len(data):
            return self.info
        magnitude = np.abs(pilot)
        self.pilot_level = float(magnitude.mean())
        if self.pilot_level >= PILOT_MIN:
            # The subcarrier is the pilot's third harmonic: its cube is a
            # coherent reference, leaving only a constant phase.
            unit = pilot / np.maximum(magnitude, 1e-9)
            data = data * np.conj(unit * unit * unit)
        data = self._derotate(data)
        symbols = self._symbols(data)
        bits = self._bits(symbols)
        if bits:
            self._no_clock_samples = 0
        else:
            # With no symbol clock, no blocks reach the ordinary loss-of-lock
            # window. Expire it in signal time as well, or a silent multiplex
            # keeps the last station marked synchronized indefinitely.
            self._no_clock_samples += len(data)
            if self._no_clock_samples >= SYNC_WINDOW * 26 * RATE / BIT_RATE:
                self._sync._lose_sync()
                self._paired = False
        self._sync.feed(bits, self._station)
        sync = self._sync
        self.info = self._station.snapshot(synced=sync.synced, pilot_level=self.pilot_level,
                                           blocks=sync.blocks, errors=sync.errors, corrected=sync.corrected)
        return self.info

    def _derotate(self, data):
        """Remove the residual carrier frequency measured on the squared signal.

        Squaring BPSK removes the data and leaves a line at twice the offset.
        The oscillator phase carries across blocks so a correct estimate
        leaves no phase step at the boundary.
        """
        count = len(data)
        squared = data * data
        nfft = measure.fft_size(count)
        spectrum = np.fft.fft(squared * np.hanning(count), nfft)
        power = np.abs(spectrum) ** 2
        frequencies = np.fft.fftfreq(nfft, 1 / RATE)
        search = np.abs(frequencies) <= 2 * FREQUENCY_SEARCH_HZ
        indices = np.flatnonzero(search)
        peak = indices[int(np.argmax(power[indices]))]
        fraction = measure.peak_offset(power[(peak - 1) % nfft], power[peak], power[(peak + 1) % nfft])
        self.offset_hz = float(frequencies[peak] + fraction * RATE / nfft) / 2
        step = 2 * np.pi * self.offset_hz / RATE
        phase = self._nco_phase + step * np.arange(count)
        data = data * np.exp(-1j * phase).astype(np.complex64)
        self._nco_phase = (self._nco_phase + step * count) % (2 * np.pi)
        return data

    def _symbols(self, data):
        """Project onto the data axis with a phase that is continuous modulo pi."""
        rotation = complex(np.sum(data * data))
        if rotation != 0:
            phi = math.atan2(rotation.imag, rotation.real) / 2
            if self._phase is not None:
                if phi - self._phase > math.pi / 2:
                    phi -= math.pi
                elif phi - self._phase < -math.pi / 2:
                    phi += math.pi
            # Drop whole turns to preserve polarity. With the previous phase
            # in [-pi, pi], the next block needs at most one half-turn above.
            self._phase = math.remainder(phi, math.tau)
        phase = self._phase or 0.0
        return (data * complex(math.cos(phase), -math.sin(phase))).real.astype(np.float32)

    def _bits(self, symbols):
        """Half-symbol timing from the clock line; bits from the sign of each pair."""
        x = np.concatenate((self._pending, symbols))
        count = len(x)
        if count < 4 * HALF_SYMBOL + 2:
            self._pending = x
            return []
        index = np.arange(count)
        clock = complex(np.sum(x * x * np.exp(-2j * np.pi * (2 * BIT_RATE / RATE) * index)))
        if clock == 0:
            self._pending = x[-int(2 * HALF_SYMBOL):]
            return []
        first_instant = (-math.atan2(clock.imag, clock.real) / (2 * math.pi) * HALF_SYMBOL) % HALF_SYMBOL
        instants = first_instant + HALF_SYMBOL * np.arange(int((count - 1 - first_instant) / HALF_SYMBOL) + 1)
        values = np.interp(instants, index, x)
        if len(values) < 3:
            self._pending = x
            return []
        products = values[:-1] * values[1:]
        even = float(np.mean(products[0::2] < 0))
        odd = float(np.mean(products[1::2] < 0)) if len(products) > 1 else 0.0
        # The two halves of a bit always differ in sign; halves of neighbouring
        # bits differ only half the time. Once paired, the retained tail keeps
        # the next first half near the start, so re-pairing needs clear evidence.
        first = 1 if odd > even + (PAIRING_BIAS if self._paired else 0.0) else 0
        starts = np.arange(first, len(values) - 1, 2)
        starts = starts[instants[starts + 1] + HALF_SYMBOL / 2 < count]
        if not len(starts):
            self._pending = x
            return []
        bits = (values[starts] > values[starts + 1]).astype(np.uint8).tolist()
        consumed = int(math.floor(instants[starts[-1] + 1] + HALF_SYMBOL / 2))
        self._pending = x[consumed:].copy()
        self._paired = True
        return bits
