# SPDX-License-Identifier: GPL-3.0-or-later
"""Analog FM video evidence from short wideband snapshots.

An AC1200 snapshot holds 102 or 410 microseconds of an 80 MHz span: one to
six video lines of every 5.8 GHz channel inside it. That is enough to
demodulate the FM carrier, find the horizontal sync pulses, measure their
width and spacing (64.000 us for PAL, 63.556 us for NTSC) and read the
luminance of the lines between them. It is not enough for a picture: a
snapshot carries no usable capture time, so a line's place in the frame is
unknown, and the lines of successive snapshots are shown as sampled, in
arrival order.

Detection needs sync pulses of the right width with blanking level on both
sides and, for a standard, two of them one line apart. Channel power, a
preset frequency or one pulse alone never count.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import math
from typing import Optional

import numpy as np

from . import video

DECIMATION = 4                  # 80 MS/s -> 20 MS/s, +-10 MHz around the carrier
SMOOTH = 9                      # 0.45 us boxcar: nulls the PAL colour subcarrier
SYNC_US = 4.7
LINE_US = {"PAL": 64.0, "NTSC": 63.556}
# Sync leading edge to the first active sample, and the active line, per standard.
ACTIVE = {"PAL": (10.5, 51.95), "NTSC": (9.4, 52.66)}
ACTIVE_START_US, ACTIVE_US = ACTIVE["PAL"]
PIXELS = 96
MIN_DEPTH_HZ = 400e3            # sync tip below blanking, in FM deviation
PERIOD_TOLERANCE_US = 0.2
USABLE_OFFSET_MHZ = 31.0        # presets this far from the centre are analysed
POWER_MARGIN_DB = 6.0


@dataclass(frozen=True)
class LineEvidence:
    """What one snapshot shows about one carrier."""
    syncs: int = 0                      # pulses with sync width and blanking either side
    period_us: Optional[float] = None   # median spacing of consecutive pulses
    standard: str = ""                  # set only from a measured line period
    polarity: int = 1                   # +1: white is the higher frequency
    tip_hz: float = 0.0                 # sync tip and blanking, relative to the carrier
    blank_hz: float = 0.0
    lines: tuple = ()                   # uint8 luminance rows of complete lines
    level_db: Optional[float] = None
    snr_db: Optional[float] = None
    # Mean demodulated frequency: about where the carrier rests relative to
    # the frequency analysed, which tells neighbouring presets apart.
    mean_hz: float = 0.0

    @property
    def timed(self) -> bool:
        return bool(self.standard)


def channelise(iq: np.ndarray, sample_rate_hz: float, offset_hz: float) -> tuple:
    """Shift one carrier to zero and reduce the rate; returns (samples, rate)."""
    rate = sample_rate_hz / DECIMATION
    if len(iq) < DECIMATION:
        return np.empty(0, dtype=np.complex128), rate
    n = np.arange(len(iq))
    shifted = (iq - iq.mean()) * np.exp(-2j * np.pi * offset_hz / sample_rate_hz * n)
    # A four-sample average barely attenuates neighbouring video carriers:
    # after decimation their FM sync can alias onto the selected preset.
    # Retain the video band and roll off before the new Nyquist frequency
    # (7 to 9 MHz at 80 MS/s), then take one sample in four. The smooth
    # transition limits ringing at each finite capture's boundaries.
    frequencies = np.abs(np.fft.fftfreq(len(shifted), 1.0 / sample_rate_hz))
    nyquist = rate / 2.0
    transition = np.clip((0.9 * nyquist - frequencies) / (0.2 * nyquist), 0.0, 1.0)
    response = 0.5 - 0.5 * np.cos(np.pi * transition)
    filtered = np.fft.ifft(np.fft.fft(shifted) * response)
    usable = len(filtered) - len(filtered) % DECIMATION
    return filtered[:usable:DECIMATION], rate


def discriminate(samples: np.ndarray, rate_hz: float) -> np.ndarray:
    """Instantaneous frequency in Hz, smoothed to the luminance bandwidth."""
    step = np.angle(samples[1:] * np.conj(samples[:-1])) * rate_hz / (2 * np.pi)
    return np.convolve(step, np.ones(SMOOTH) / SMOOTH, mode="same")


def _running_mean(values: np.ndarray, width: int) -> np.ndarray:
    """Mean of values[i:i + width] for every valid i."""
    total = np.concatenate(([0.0], np.cumsum(values)))
    return (total[width:] - total[:-width]) / width


def _find_syncs(frequency: np.ndarray, rate_hz: float):
    """Leading-edge sample indices of sync-shaped pulses, with tip and blank levels."""
    per_us = rate_hz / 1e6
    sync_w = int(round(SYNC_US * per_us))
    porch_w = int(round(3.0 * per_us))          # part of the back porch, after the pulse
    # The front porch is 1.5 (NTSC) to 1.65 us (PAL): the window and its
    # guard have to fit inside it, or picture content reads as a porch.
    front_w = int(round(0.9 * per_us))
    guard = max(2, int(round(0.3 * per_us)))
    if len(frequency) < front_w + sync_w + porch_w + 4 * guard:
        return [], 0.0, 0.0
    tip = _running_mean(frequency, sync_w)
    back = _running_mean(frequency, porch_w)
    front = _running_mean(frequency, front_w)
    squares = _running_mean(frequency * frequency, sync_w)
    # Index i is the first sample of the pulse.
    first = front_w + guard
    last = len(frequency) - (sync_w + guard + porch_w)
    if last <= first:
        return [], 0.0, 0.0
    index = np.arange(first, last)
    tip_level = tip[index]
    back_level = back[index + sync_w + guard]
    front_level = front[index - guard - front_w]
    blank = np.minimum(back_level, front_level)
    depth = blank - tip_level
    ripple = np.sqrt(np.maximum(squares[index] - tip_level * tip_level, 0.0))
    # A sync pulse is flat, well below both porches, and the porches agree.
    good = ((depth > MIN_DEPTH_HZ) & (np.abs(back_level - front_level) < 0.4 * depth)
            & (ripple < 0.22 * depth))
    if not good.any():
        return [], 0.0, 0.0
    score = np.where(good, depth - ripple, -np.inf)
    found = []
    order = np.argsort(score)[::-1]
    taken = np.zeros(len(score), dtype=bool)
    exclusion = int(round(20.0 * per_us))
    for candidate in order:
        if not np.isfinite(score[candidate]):
            break
        if taken[candidate]:
            continue
        start = int(index[candidate])
        # Measure the pulse where it crosses halfway between tip and blank:
        # equalising (2.35 us) and broad (27.3 us) pulses are not line sync.
        half = (tip_level[candidate] + blank[candidate]) / 2.0
        left = start
        while left > 0 and frequency[left - 1] < half and start - left < sync_w:
            left -= 1
        right = start
        limit = min(len(frequency) - 1, start + 3 * sync_w)
        while right < limit and frequency[right + 1] < half:
            right += 1
        width_us = (right - left + 1) / per_us
        low, high = max(0, candidate - exclusion), min(len(score), candidate + exclusion)
        taken[low:high] = True
        if 3.9 <= width_us <= 5.6:
            found.append((left, float(tip_level[candidate]), float(blank[candidate])))
        if len(found) >= 12:
            break
    found.sort()
    if not found:
        return [], 0.0, 0.0
    return ([entry[0] for entry in found], float(np.median([entry[1] for entry in found])),
            float(np.median([entry[2] for entry in found])))


def _evidence(frequency: np.ndarray, rate_hz: float, polarity: int) -> LineEvidence:
    edges, tip, blank = _find_syncs(frequency, rate_hz)
    if not edges:
        return LineEvidence(polarity=polarity)
    per_us = rate_hz / 1e6
    spacings = np.diff(edges) / per_us
    period, standard = None, ""
    if len(spacings):
        # Keep spacings near one line; a missed pulse leaves a double spacing.
        near = spacings[(spacings > 62.0) & (spacings < 66.0)]
        if len(near):
            period = float(np.median(near))
            for name, nominal in LINE_US.items():
                if abs(period - nominal) <= PERIOD_TOLERANCE_US:
                    standard = name
    lines = []
    scale = 2.5 * (blank - tip)                     # sync is 40 IRE, white 100 IRE above blanking
    start_us, active_us = ACTIVE.get(standard, ACTIVE["PAL"])
    start_offset, active = start_us * per_us, active_us * per_us
    for edge in edges:
        begin, end = edge + start_offset, edge + start_offset + active
        if end >= len(frequency) or scale <= 0:
            continue
        positions = np.linspace(begin, end, PIXELS, endpoint=False)
        row = np.interp(positions, np.arange(len(frequency)), frequency)
        lines.append(np.clip((row - blank) / scale * 255.0, 0, 255).astype(np.uint8))
    return LineEvidence(syncs=len(edges), period_us=period, standard=standard, polarity=polarity,
                        tip_hz=polarity * tip, blank_hz=polarity * blank, lines=tuple(lines))


def analyse(iq: np.ndarray, sample_rate_hz: float, offset_hz: float) -> LineEvidence:
    """Look for line sync on a carrier ``offset_hz`` from the capture centre.

    Both modulation polarities are tried; the one with a measured line
    period, then more pulses, is reported.
    """
    samples, rate = channelise(np.asarray(iq), sample_rate_hz, offset_hz)
    if len(samples) < 64:
        return LineEvidence()
    frequency = discriminate(samples, rate)
    best = LineEvidence()
    for polarity in (1, -1):
        evidence = _evidence(polarity * frequency, rate, polarity)
        if (evidence.timed, evidence.syncs) > (best.timed, best.syncs):
            best = evidence
    return replace(best, mean_hz=float(np.mean(frequency)))


CARRIER_SEPARATION_MHZ = 12.0   # estimates closer than this are one carrier


def nearest_presets(candidates, separation_mhz: float = CARRIER_SEPARATION_MHZ) -> list:
    """Keep one preset per carrier from (MHz, ..., evidence) candidates.

    A video carrier also shows line sync when analysed from a preset a few
    megahertz away. Each candidate's own estimate of the carrier (its preset
    plus the mean demodulated frequency) picks the closest preset; candidates
    whose estimates lie within ``separation_mhz`` are the same carrier.
    """
    kept = []
    for candidate in sorted(candidates, key=lambda item: abs(item[-1].mean_hz)):
        estimate = candidate[0] + candidate[-1].mean_hz / 1e6
        if all(abs(estimate - (other[0] + other[-1].mean_hz / 1e6)) >= separation_mhz for other in kept):
            kept.append(candidate)
    return kept


def snapshot_iq(snapshot) -> np.ndarray:
    data = np.frombuffer(snapshot.iq, dtype="<i2").reshape(-1, 2).astype(np.float64)
    return data[:, 0] + 1j * data[:, 1]


def band_levels(iq: np.ndarray, sample_rate_hz: float, offsets_hz, half_width_hz: float = 8e6):
    """(peak dB within +-half_width of each offset, noise floor dB) from one capture."""
    nfft = 1024
    count = len(iq) // nfft
    if not count:
        return [None] * len(offsets_hz), None
    blocks = iq[:count * nfft].reshape(count, nfft)
    blocks = blocks - blocks.mean(axis=1, keepdims=True)
    window = np.hanning(nfft)
    power = (np.abs(np.fft.fftshift(np.fft.fft(blocks * window, axis=1), axes=1)) ** 2).mean(axis=0)
    db = 10 * np.log10(np.maximum(power / window.sum() ** 2, 1e-30)) - 20 * math.log10(8192.0)
    freqs = (np.arange(nfft) - nfft / 2) * sample_rate_hz / nfft
    usable = np.abs(freqs) <= 0.45 * sample_rate_hz
    usable[nfft // 2 - 1:nfft // 2 + 2] = False
    floor = float(np.percentile(db[usable], 25))
    levels = []
    for offset in offsets_hz:
        inside = usable & (np.abs(freqs - offset) <= half_width_hz)
        levels.append(float(db[inside].max()) if inside.any() else None)
    return levels, floor


def scan_groups(order=None) -> list:
    """Tuning centres that together cover every preset: [(centre MHz, presets)].

    Centres sit on the receiver's 5 MHz grid; each takes the presets within
    its usable span that no earlier centre has taken.
    """
    presets = list(order if order is not None else video.CHANNELS)
    groups = []
    remaining = sorted(presets)
    while remaining:
        low = remaining[0][0]
        centre = min(5965, int(math.floor((low + USABLE_OFFSET_MHZ) / 5.0)) * 5)
        members = [preset for preset in remaining if abs(preset[0] - centre) <= USABLE_OFFSET_MHZ]
        if not members:                 # cannot happen on the 5.8 GHz plan; never loop forever
            members = [remaining[0]]
            centre = int(round(low / 5.0)) * 5
        groups.append((float(centre), tuple(members)))
        remaining = [preset for preset in remaining if preset not in members]
    return groups


def watch_centre(carrier_mhz: float) -> float:
    """The grid centre used to watch one carrier (it stays inside +-2.5 MHz)."""
    return float(min(5965, max(5035, int(round(carrier_mhz / 5.0)) * 5)))


@dataclass
class Watch:
    """Evidence for one carrier accumulated over recent snapshots."""
    window: int = 8                     # snapshots considered recent
    need_timed: int = 3                 # of them with a measured line period
    max_lines: int = 96
    history: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    total_lines: int = 0
    captures: int = 0
    last_sync_at: float = 0.0
    updated_at: float = 0.0
    line_times: list = field(default_factory=list)

    def update(self, evidence: LineEvidence, now: float) -> None:
        self.captures += 1
        self.updated_at = now
        self.history.append(evidence)
        del self.history[:-self.window]
        if evidence.timed:
            self.last_sync_at = now
            self.total_lines += len(evidence.lines)
            self.line_times.append((now, len(evidence.lines)))
            self.rows.extend(evidence.lines)
            del self.rows[:-self.max_lines]
        self.line_times = [entry for entry in self.line_times if now - entry[0] <= 2.0]

    @property
    def timed(self) -> int:
        return sum(1 for evidence in self.history if evidence.timed)

    @property
    def standard(self) -> str:
        names = [evidence.standard for evidence in self.history if evidence.timed]
        if len(names) < self.need_timed:
            return ""
        best = max(set(names), key=names.count)
        # The recent captures have to agree: PAL and NTSC differ by 0.44 us.
        return best if names.count(best) >= max(self.need_timed, math.ceil(0.75 * len(names))) else ""

    @property
    def locked(self) -> bool:
        return bool(self.standard)

    @property
    def period_us(self) -> Optional[float]:
        values = [evidence.period_us for evidence in self.history if evidence.timed]
        return float(np.median(values)) if values else None

    def snapshot(self, now: float) -> video.VideoSnapshot:
        timed = [evidence for evidence in self.history if evidence.timed]
        image = np.array(self.rows, dtype=np.uint8) if self.locked and self.rows else None
        seconds = 2.0
        return video.VideoSnapshot(
            image=image, locked=self.locked, standard=self.standard,
            coverage=len(timed) / max(1, len(self.history)), sync_rows=len(timed),
            lines=self.total_lines, lines_per_s=sum(count for _, count in self.line_times) / seconds,
            tip_khz=int(round(np.median([e.tip_hz for e in timed]) / 1000)) if timed else 0,
            blank_khz=int(round(np.median([e.blank_hz for e in timed]) / 1000)) if timed else 0,
            updated_at=self.updated_at, last_sync_at=self.last_sync_at)


def synthesise(samples: int, sample_rate_hz: float, offset_hz: float, *, standard: str = "PAL",
               deviation_hz: float = 3.0e6, start_us: float = 7.0, snr_db: float = 25.0, seed: int = 1,
               polarity: int = 1) -> np.ndarray:
    """A test vector: FM composite video (grey ramp lines) in complex noise."""
    rng = np.random.default_rng(seed)
    t_us = np.arange(samples) / sample_rate_hz * 1e6 + start_us
    phase_in_line = np.mod(t_us, LINE_US[standard])
    line_number = np.floor(t_us / LINE_US[standard])
    # IRE levels: sync -40, blanking 0, picture a ramp from 10 to 90 with a line-dependent tilt.
    level = np.zeros(samples)
    level[phase_in_line < SYNC_US] = -40.0
    active_start, active_length = ACTIVE[standard]
    active = (phase_in_line >= active_start) & (phase_in_line < active_start + active_length)
    ramp = (phase_in_line - active_start) / active_length
    level[active] = (10.0 + 80.0 * np.mod(ramp + 0.13 * line_number, 1.0))[active]
    # deviation_hz is the excursion of 100 IRE; the carrier rests at 30 IRE.
    frequency = polarity * (level - 30.0) / 100.0 * deviation_hz + offset_hz
    phase = 2 * np.pi * np.cumsum(frequency) / sample_rate_hz
    signal = np.exp(1j * phase)
    noise = (rng.standard_normal(samples) + 1j * rng.standard_normal(samples)) / math.sqrt(2)
    return (signal * 10 ** (snr_db / 20.0) + noise) * 20.0
