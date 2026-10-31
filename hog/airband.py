# SPDX-License-Identifier: GPL-3.0-or-later
"""Aeronautical VHF voice channels and a wideband squelch scan for the AIO.

The airband is 118.000 to 136.975 MHz in 25 kHz channels, with 8.33 kHz
channels on the same grid. A scan pass tunes a few 2 MHz windows and compares
every channel in each window with its own local noise floor from one short
I/Q capture; it stops on channels above the squelch threshold. Activity above
the threshold is a signal/noise estimate, not identification of a station.
"""
from __future__ import annotations

import math

import numpy as np

from . import fm

MIN_MHZ, MAX_MHZ = 118.0, 136.975
DEFAULT_MHZ = 121.5          # the published aeronautical emergency frequency
GRID_PER_MHZ = 120           # 8.33 kHz grid; 25 kHz channels are every third point
CHANNEL_MHZ = 0.025
# One scan window: 80 channels across 2 MHz inside the 2.4 MS/s span, with the
# tuner centre between two channels so the DC residue sits between carriers.
WINDOW_CHANNELS = 80
SCAN_SAMPLES = 24 * 4096     # 41 ms at 2.4 MS/s: 24 averaged 4096-point spectra
SCAN_HOLD_S = 3.0            # closed squelch this long resumes a parked scan
_NFFT = 4096
_SIGNAL_HZ = 3_500           # AM voice sidebands around the carrier
_GUARD_HZ = 6_000            # excluded from the local floor around the carrier
_FLOOR_HZ = 150_000          # local floor window either side of the carrier
_DC_HZ = 5_000               # tuner DC residue excluded from the floor


def channels():
    """All 25 kHz airband carriers, exact to 1 Hz."""
    count = int(round((MAX_MHZ - MIN_MHZ) / CHANNEL_MHZ)) + 1
    return tuple(round(MIN_MHZ + index * CHANNEL_MHZ, 6) for index in range(count))


def scan_windows():
    """(centre MHz, channel MHz tuple) per window, covering the whole band."""
    carriers = channels()
    windows = []
    for start in range(0, len(carriers), WINDOW_CHANNELS):
        group = carriers[start:start + WINDOW_CHANNELS]
        centre = (group[0] + group[-1]) / 2
        if len(group) % 2:
            centre += CHANNEL_MHZ / 2   # keep the tuner centre between carriers
        windows.append((round(centre, 6), group))
    return tuple(windows)


def window_index(mhz):
    """The scan window whose channels include mhz, else the first window."""
    for index, (_, group) in enumerate(scan_windows()):
        if group[0] - CHANNEL_MHZ / 2 <= mhz < group[-1] + CHANNEL_MHZ / 2:
            return index
    return 0


def activity(iq, rate_hz, centre_mhz, carriers, threshold_db):
    """Channels above threshold as (MHz, SNR dB), strongest first.

    Each channel's power is the mean within +-3.5 kHz of its carrier; its floor
    is the median power within +-150 kHz, excluding the channel itself and the
    tuner DC residue. Noise alone measures about 0 dB. Channels outside the
    sampled span are ignored.
    """
    if not math.isfinite(threshold_db) or not math.isfinite(rate_hz) or rate_hz <= 0:
        return []
    samples = fm._complex(iq)
    count = len(samples) // _NFFT
    if count < 1:
        return []
    blocks = samples[:count * _NFFT].reshape(count, _NFFT)
    window = np.hanning(_NFFT).astype(np.float32)
    power = np.mean(np.abs(np.fft.fftshift(np.fft.fft(blocks * window, axis=1), axes=1)) ** 2, axis=0)
    frequencies = np.fft.fftshift(np.fft.fftfreq(_NFFT, 1 / rate_hz))
    valid = np.abs(frequencies) >= _DC_HZ
    hits = []
    for carrier in carriers:
        offset = (carrier - centre_mhz) * 1e6
        if abs(offset) + _SIGNAL_HZ > rate_hz / 2:
            continue
        distance = np.abs(frequencies - offset)
        signal = distance <= _SIGNAL_HZ
        floor = valid & (distance <= _FLOOR_HZ) & (distance > _GUARD_HZ)
        if not signal.any() or np.count_nonzero(floor) < 16:
            continue
        noise = max(float(np.median(power[floor])), 1e-12)
        snr_db = 10 * math.log10(max(float(power[signal].mean()), 1e-12) / noise)
        if snr_db >= threshold_db:
            hits.append((carrier, round(snr_db, 1)))
    hits.sort(key=lambda hit: (-hit[1], hit[0]))
    return hits
