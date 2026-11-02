# SPDX-License-Identifier: GPL-3.0-or-later
"""Aeronautical VHF voice channels and a wideband squelch scan for the AIO.

The scan covers 118.000 to 136.975 MHz on the 8.33 kHz carrier grid,
including every 25 kHz channel. A scan pass tunes a few 2 MHz windows and compares
every channel in each window with its own local noise floor from one short
I/Q capture; it stops on channels above the squelch threshold with detectable
AM audio modulation. This is an activity estimate, not station identification
or speech recognition.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

from . import fm

MIN_MHZ, MAX_MHZ = 118.0, 136.975
DEFAULT_MHZ = 121.5          # the published aeronautical emergency frequency
GRID_PER_MHZ = 120           # 8.33 kHz grid; 25 kHz channels are every third point
CHANNEL_MHZ = 0.025
# One scan window: 240 carriers across 2 MHz inside the 2.4 MS/s span. Keep
# the tuner midway between 25 kHz carriers: this also puts it halfway between
# two 8.33 kHz carriers, outside their voice passbands.
WINDOW_CHANNELS = 240
SCAN_SAMPLES = 24 * 4096     # 41 ms at 2.4 MS/s: 24 averaged 4096-point spectra
SCAN_HOLD_S = 3.0            # default quiet interval before resuming a parked scan
SCAN_DELAYS_S = (1.0, 3.0, 5.0, 10.0)
# Bound per-window speech DSP so a dense RF window cannot starve commands or
# overflow the continuous receiver queue. Rotate remaining candidates next visit.
SPEECH_MAX_CANDIDATES = 8
_NFFT = 4096
_SIGNAL_HZ = 3_500           # AM voice sidebands around the carrier
_GUARD_HZ = 6_000            # excluded from the local floor around the carrier
_FLOOR_HZ = 150_000          # local floor window either side of the carrier
_DC_HZ = 5_000               # tuner DC residue excluded from the floor
_FFT_WINDOW = np.hanning(_NFFT).astype(np.float32)
_FFT_WINDOW_POWER = float(np.dot(_FFT_WINDOW, _FFT_WINDOW))


@lru_cache(maxsize=1)
def channels():
    """All scanned airband carriers, rounded to 1 Hz without accumulating drift."""
    count = int(round((MAX_MHZ - MIN_MHZ) * GRID_PER_MHZ)) + 1
    return tuple(round(MIN_MHZ + index / GRID_PER_MHZ, 6) for index in range(count))


@lru_cache(maxsize=1)
def scan_windows():
    """(centre MHz, channel MHz tuple) per window, covering the whole band."""
    carriers = channels()
    windows = []
    for start in range(0, len(carriers), WINDOW_CHANNELS):
        group = carriers[start:start + WINDOW_CHANNELS]
        # Preserve the 2 MHz tuning windows used for the 25 kHz grid. Their
        # extra 8.33 kHz carriers fit comfortably inside the sampled span.
        last_wide = group[(len(group) - 1) // 3 * 3]
        centre = (group[0] + last_wide) / 2
        windows.append((round(centre, 6), group))
    return tuple(windows)


def window_index(mhz):
    """The scan window whose channels include mhz, else the first window."""
    for index, (_, group) in enumerate(scan_windows()):
        if group[0] - 0.5 / GRID_PER_MHZ <= mhz < group[-1] + 0.5 / GRID_PER_MHZ:
            return index
    return 0


@lru_cache(maxsize=16)
def _channel_bins(rate_hz, centre_mhz, carriers):
    """Reuse fixed scan geometry; never retain captured I/Q or power arrays."""
    frequencies = np.fft.fftshift(np.fft.fftfreq(_NFFT, 1 / rate_hz))
    valid = np.abs(frequencies) >= _DC_HZ
    groups = {}
    for carrier in carriers:
        offset = (carrier - centre_mhz) * 1e6
        if abs(offset) + _SIGNAL_HZ > rate_hz / 2:
            continue
        distance = np.abs(frequencies - offset)
        signal = np.flatnonzero(distance <= _SIGNAL_HZ)
        floor = np.flatnonzero(valid & (distance <= _FLOOR_HZ) & (distance > _GUARD_HZ))
        if signal.size and floor.size >= 16:
            # Bin counts differ near DC and the sampled edges. Group equal
            # shapes so each reduction handles many channels without padding
            # or changing any channel's signal and noise regions.
            group = groups.setdefault((signal.size, floor.size), ([], [], []))
            group[0].append(carrier)
            group[1].append(signal)
            group[2].append(floor)
    return tuple((tuple(carriers), np.stack(signals), np.stack(floors))
                 for carriers, signals, floors in groups.values())


def _modulated(spectrum, rate_hz, offset_hz, noise, window_power):
    """Require AM envelope energy above noise in the 300 Hz to 3 kHz band.

    The full-capture Hann taper prevents an off-bin, unmodulated carrier's
    spectral leakage from masquerading as audio. Extract just one channel
    into a small inverse FFT; carrier tuning error then changes phase, not
    its envelope. The surrounding noise estimate has the same units as the
    scan's short FFT and is converted to expected real envelope-band power.
    """
    count = len(spectrum)
    bin_hz = rate_hz / count
    centre = round(offset_hz / bin_hz)
    width = int(_SIGNAL_HZ / bin_hz)
    bins = np.arange(-width, width + 1)
    # Enough output bandwidth for the envelope, without a full-rate IFFT
    # for every candidate. All retained RF bins fit below its Nyquist limit.
    size = max(64, 1 << (4 * width + 1).bit_length())
    channel = np.zeros(size, dtype=np.complex128)
    channel[bins % size] = spectrum[(centre + bins) % count] * (size / count)
    envelope = np.abs(np.fft.ifft(channel))
    audio_power = np.abs(np.fft.rfft(envelope)) ** 2
    frequencies = np.arange(len(audio_power)) * bin_hz
    # Very short probes cannot resolve the lower speech frequencies from
    # the taper itself. Exclude its first three bins as well as subaudio.
    speech = (frequencies >= max(300, 3 * bin_hz)) & (frequencies <= 3_000)
    if not np.any(speech):
        return False
    modulation = float(2 * audio_power[speech].sum() / size ** 2)
    expected_noise = (noise / _FFT_WINDOW_POWER * speech.sum() * bin_hz
                      / rate_hz * window_power)
    # Noise contributes to the envelope even on a strong silent carrier.
    # Require 3 dB above that expectation and at least 0.5% RMS modulation;
    # a carrier's level alone must never establish speech activity.
    return modulation > max(2 * expected_noise, float(np.mean(envelope ** 2)) * 0.005 ** 2)


def activity(iq, rate_hz, centre_mhz, carriers, threshold_db):
    """Channels above threshold as (MHz, SNR dB), strongest first.

    Each channel's power is the mean within +-3.5 kHz of its carrier; its floor
    is the median power within +-150 kHz, excluding the channel itself and the
    tuner DC residue. Noise alone measures about 0 dB. Above-threshold
    candidates also need AM envelope modulation above the estimated noise
    in the speech band. This rejects silent carriers without identifying
    speech or a station. Channels outside the sampled span are ignored.
    """
    if not math.isfinite(threshold_db) or not math.isfinite(rate_hz) or rate_hz <= 0:
        return []
    samples = fm._complex(iq)
    count = len(samples) // _NFFT
    if count < 1:
        return []
    blocks = samples[:count * _NFFT].reshape(count, _NFFT)
    power = np.mean(np.abs(np.fft.fftshift(np.fft.fft(blocks * _FFT_WINDOW, axis=1), axes=1)) ** 2, axis=0)
    hits = []
    spectrum = None
    for group, signals, floors in _channel_bins(rate_hz, centre_mhz, tuple(carriers)):
        channel_powers = power[signals].mean(axis=1)
        noise_powers = np.median(power[floors], axis=1)
        for carrier, channel_power, noise_power in zip(group, channel_powers, noise_powers):
            noise = max(float(noise_power), 1e-12)
            snr_db = 10 * math.log10(max(float(channel_power), 1e-12) / noise)
            if snr_db >= threshold_db:
                if spectrum is None:
                    window = np.hanning(len(blocks) * _NFFT)
                    spectrum = np.fft.fft(samples[:len(window)] * window)
                    window_power = float(np.mean(window ** 2))
                if _modulated(spectrum, rate_hz, (carrier - centre_mhz) * 1e6, noise, window_power):
                    hits.append((carrier, round(snr_db, 1)))
    hits.sort(key=lambda hit: (-hit[1], hit[0]))
    return hits
