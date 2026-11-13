# SPDX-License-Identifier: GPL-3.0-or-later
"""LoRa chirp evidence in 2.4 GHz snapshots, and what it says about ELRS.

ExpressLRS on 2.4 GHz sends LoRa packets of 812.5 kHz bandwidth (SX1280) at
spreading factors 5 to 8 and hops between 80 channels 1 MHz apart, from
2400.4 MHz. A snapshot of 102 or 410 microseconds catches part of a packet:
a narrow signal whose frequency ramps at the rate the bandwidth and spreading
factor fix. Removing that ramp ("dechirping") turns a real LoRa symbol into a
steady tone, and anything else (Bluetooth, Wi-Fi, a carrier) into a smear.

A chirp that dechirps is LoRa-like modulation, measured. That it is ELRS is
an inference from the band, the bandwidth and, over many captures, the
number of 1 MHz channels visited; other SX1280 links fit the same evidence,
and ELRS's FLRC modes are not LoRa and are not detected here.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

BANDWIDTH_HZ = 812_500.0
SPREADING_FACTORS = (5, 6, 7, 8, 9)
ELRS_FIRST_MHZ = 2400.4
ELRS_CHANNELS = 80
# ExpressLRS SX1280 LoRa rates. SF5 is also the 333 Hz full mode and SF7 the
# 100 Hz full mode; the label is the ordinary rate. SF9 is not an ELRS mode.
ELRS_RATES = {5: "500 Hz", 6: "250 Hz", 7: "150 Hz", 8: "50 Hz"}
DECIMATION = 32
PAD = 4
TONE_BINS = 32              # padded bins that may hold a segment's dechirped tones
MIN_SNR_DB = 8.0
MIN_SCORE = 0.60
MIN_GAIN = 0.18             # dechirped concentration above the undechirped one


@dataclass(frozen=True)
class Chirp:
    mhz: float              # centre of the occupied band
    sf: int
    up: bool
    score: float            # share of energy in the dechirped tones, 0 to 1
    snr_db: float
    width_mhz: float

    @property
    def elrs_channel(self):
        """Index of the nearest ELRS 2.4 GHz channel, or None outside the plan."""
        index = round(self.mhz - ELRS_FIRST_MHZ)
        return index if 0 <= index < ELRS_CHANNELS and abs(self.mhz - ELRS_FIRST_MHZ - index) <= 0.35 else None


def _candidates(iq, sample_rate_hz, limit):
    """Narrow occupied regions: (centre offset Hz, width Hz, SNR dB), strongest first."""
    nfft = 1024
    count = len(iq) // nfft
    if count < 2:
        return []
    blocks = iq[:count * nfft].reshape(count, nfft)
    blocks = blocks - blocks.mean(axis=1, keepdims=True)
    window = np.hanning(nfft)
    power = (np.abs(np.fft.fftshift(np.fft.fft(blocks * window, axis=1), axes=1)) ** 2).mean(axis=0)
    db = 10 * np.log10(np.maximum(power, 1e-30))
    usable = np.ones(nfft, dtype=bool)
    edge = int(nfft * 0.04)
    usable[:edge] = usable[-edge:] = False
    usable[nfft // 2 - 2:nfft // 2 + 3] = False
    floor = float(np.percentile(db[usable], 30))
    above = usable & (db >= floor + MIN_SNR_DB)
    hz_per_bin = sample_rate_hz / nfft
    regions = []
    start = None
    gap = 0
    for index in range(nfft + 1):
        on = index < nfft and above[index]
        if on:
            if start is None:
                start = index
            gap = 0
            end = index
        elif start is not None:
            gap += 1
            if gap > 2 or index == nfft:
                regions.append((start, end))
                start = None
    out = []
    for start, end in regions:
        width = (end - start + 1) * hz_per_bin
        if not 60e3 <= width <= 1.35e6:
            continue
        weights = power[start:end + 1]
        centre = float(np.sum(np.arange(start, end + 1) * weights) / np.sum(weights))
        out.append(((centre - nfft / 2) * hz_per_bin, width, float(db[start:end + 1].max() - floor)))
    out.sort(key=lambda item: -item[2])
    return out[:limit]


def _concentration(samples, rate_hz, slope_hz_per_s, segment):
    """Energy-weighted share of each segment's power in its strongest bins."""
    segment = min(segment, len(samples))
    count = len(samples) // segment
    if count < 1 or segment < 32:
        return 0.0
    blocks = samples[:count * segment].reshape(count, segment)
    t = np.arange(segment) / rate_hz
    ramp = np.exp(-1j * np.pi * slope_hz_per_s * t * t)
    spectrum = np.abs(np.fft.fft(blocks * ramp * np.hanning(segment), n=PAD * segment, axis=1)) ** 2
    total = spectrum.sum(axis=1)
    keep = min(TONE_BINS, spectrum.shape[1] // 4)
    top = np.sort(spectrum, axis=1)[:, -keep:].sum(axis=1)
    weight = total.sum()
    return float(top.sum() / weight) if weight > 0 else 0.0


def detect(iq, sample_rate_hz, centre_mhz, *, limit=3):
    """LoRa-like chirps in one capture, strongest first."""
    iq = np.asarray(iq)
    found = []
    n = np.arange(len(iq))
    for offset, width, snr in _candidates(iq, sample_rate_hz, limit):
        shifted = iq * np.exp(-2j * np.pi * offset / sample_rate_hz * n)
        usable = len(shifted) - len(shifted) % DECIMATION
        samples = shifted[:usable].reshape(-1, DECIMATION).mean(axis=1)
        rate = sample_rate_hz / DECIMATION
        best = None
        for sf in SPREADING_FACTORS:
            segment = int(round(2 ** sf / BANDWIDTH_HZ * rate))
            slope = BANDWIDTH_HZ ** 2 / 2 ** sf
            plain = _concentration(samples, rate, 0.0, segment)
            for up in (True, False):
                score = _concentration(samples, rate, slope if up else -slope, segment)
                if best is None or score - plain > best[0]:
                    best = (score - plain, score, sf, up)
        if best is None:
            continue
        gain, score, sf, up = best
        if score >= MIN_SCORE and gain >= MIN_GAIN:
            found.append(Chirp(centre_mhz + offset / 1e6, sf, up, score, snr, width / 1e6))
    return found


class Tracker:
    """Chirps over recent captures: how many, which channels, which spreading factor."""

    def __init__(self, window_s: float = 30.0):
        self.window_s = window_s
        self.hits = []              # (time, MHz, sf, channel)
        self.captures = []          # times of analysed captures
        self.total = 0

    def update(self, chirps, now: float) -> None:
        self.captures.append(now)
        for chirp in chirps:
            self.hits.append((now, chirp.mhz, chirp.sf, chirp.elrs_channel))
            self.total += 1
        horizon = now - self.window_s
        self.hits = [hit for hit in self.hits if hit[0] >= horizon]
        self.captures = [stamp for stamp in self.captures if stamp >= horizon]

    def summary(self, now: float) -> dict:
        hits = [hit for hit in self.hits if now - hit[0] <= self.window_s]
        captures = sum(1 for stamp in self.captures if now - stamp <= self.window_s)
        channels = sorted({hit[3] for hit in hits if hit[3] is not None})
        factors = [hit[2] for hit in hits]
        sf = max(set(factors), key=factors.count) if factors else None
        # Hopping evidence: chirps on several plan channels. One channel is a
        # fixed LoRa link (or one lucky capture), not a hopping one.
        hopping = len(channels) >= 4
        # Measured hop-set evidence about the control link, not a protocol
        # state. A running ExpressLRS link eventually visits all 80 channels;
        # a small observed set is a fixed link, a short capture, or a reduced
        # hop set such as a bind session, and the three are not told apart.
        span = channels[-1] - channels[0] + 1 if channels else 0
        return {"chirps": len(hits), "captures": captures, "channels": len(channels),
                "channel_list": tuple(channels), "sf": sf, "hopping": hopping, "total": self.total,
                "coverage": len(channels) / ELRS_CHANNELS, "span": span,
                "last": max((hit[0] for hit in hits), default=0.0),
                "last_mhz": hits[-1][1] if hits else None}


def describe(summary: dict) -> str:
    """One status phrase; empty when nothing chirped recently.

    The hopping phrase reports the observed hop set against the 80-channel
    ExpressLRS 2.4 GHz plan. Few channels is weak coverage, not proof of a
    bind or a fixed link; the control link is characterised, never decoded.
    """
    if not summary or not summary.get("chirps"):
        return ""
    sf = summary.get("sf")
    text = "LoRa SF%d" % sf if sf else "LoRa"
    if summary.get("hopping"):
        rate = ELRS_RATES.get(sf)
        return "ELRS? %s hopping %d/%d ch%s" % (
            text, summary["channels"], ELRS_CHANNELS,
            " (%s mode fits)" % rate if rate else "")
    return "%s chirps x%d" % (text, summary["chirps"])


def synthesise(samples, sample_rate_hz, offset_hz, sf, *, snr_db=15.0, seed=1, up=True,
               start=0, length=None, bandwidth_hz=BANDWIDTH_HZ):
    """A test vector: random LoRa symbols in complex noise (SNR in the LoRa bandwidth)."""
    rng = np.random.default_rng(seed)
    length = samples - start if length is None else length
    t = np.arange(length) / sample_rate_hz
    symbol_s = 2 ** sf / bandwidth_hz
    index = np.floor(t / symbol_s).astype(int)
    values = rng.integers(0, 2 ** sf, size=index.max() + 2)
    within = t - index * symbol_s
    sweep = np.mod(values[index] / 2 ** sf * bandwidth_hz + bandwidth_hz * within / symbol_s, bandwidth_hz)
    frequency = (sweep - bandwidth_hz / 2) * (1 if up else -1) + offset_hz
    phase = 2 * np.pi * np.cumsum(frequency) / sample_rate_hz
    out = (rng.standard_normal(samples) + 1j * rng.standard_normal(samples)) / math.sqrt(2)
    # Noise power is spread over the whole sample rate; scale the signal so its
    # ratio to the noise inside the LoRa bandwidth is snr_db.
    amplitude = 10 ** (snr_db / 20.0) * math.sqrt(bandwidth_hz / sample_rate_hz)
    out[start:start + length] += amplitude * np.exp(1j * phase)
    return out * 60.0
