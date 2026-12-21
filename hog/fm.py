# SPDX-License-Identifier: GPL-3.0-or-later
"""Broadcast FM mono receiver and bounded ALSA playback, using NumPy only.

The radio tunes 250 kHz below the station, keeping tuner DC outside the
channel. FIR histories, decimation phases and the discriminator's previous
sample persist across reads; create a new demodulator after discontinuities.
"""
from __future__ import annotations

import math
import os
import select
import shutil
import subprocess
import time

import numpy as np

from .fft import hann, mean_power
from .proto import HogError

SAMPLE_RATE = 2_400_000
AUDIO_RATE = 48_000
BLOCK_SAMPLES = 240_000
LO_OFFSET_MHZ = -0.25
# A new demodulator's FIR histories are empty. The channel filter's first
# partial windows are tiny and phase-flipped, which the discriminator reads
# as a full-scale swing, and a tuning error enters the DC blocker as a step.
# Mute the first 5 ms of a fresh instance, then fade in over the next 5 ms.
SETTLE_MUTE_SAMPLES = AUDIO_RATE * 5 // 1000
SETTLE_FADE_SAMPLES = AUDIO_RATE * 5 // 1000


def _complex(iq, *, max_samples=None):
    """Decode the AIO backend's signed, standard-orientation I/Q bytes."""
    if len(iq) % 2:
        raise HogError("FM needs complete signed I/Q sample pairs")
    values = np.frombuffer(iq, dtype=np.int8)
    if max_samples is not None:
        values = values[:2 * max_samples]
    # Convert and scale both planes in one pass before pairing I and Q.
    return np.multiply(values, 1 / 128, dtype=np.float32).view(np.complex64)


def _lowpass(taps, cutoff, sample_rate):
    position = np.arange(taps) - (taps - 1) / 2
    kernel = np.sinc(2 * cutoff / sample_rate * position) * np.blackman(taps)
    return (kernel / kernel.sum()).astype(np.float32)


class _Mixer:
    """Translate I/Q in place, retaining oscillator phase between chunks."""

    def __init__(self, rate_hz, offset_hz):
        self._rate = float(rate_hz)
        self._increment = -2 * np.pi * offset_hz / rate_hz
        self._phase = 0.0
        self._position = 0
        self._oscillator = None
        # The normal 250 kHz offset at 2.4 MS/s repeats every 48 samples.
        # Reuse short exact periods instead of computing 2.4 million complex
        # exponentials per second. Other offsets keep the general oscillator;
        # never allocate a table proportional to a long stream or RF period.
        # A zero offset is the identity until retuned; it needs no table.
        if offset_hz == int(offset_hz) and offset_hz != 0:
            period = int(rate_hz) // math.gcd(int(rate_hz), int(offset_hz))
            if period <= 4096:
                self._oscillator = np.exp(
                    1j * self._increment * np.arange(period)).astype(np.complex64)

    def retune(self, offset_hz):
        """Change the translation without a phase step.

        Automatic frequency correction moves a channel by a few hundred Hz
        at a time; a phase jump there would click in the audio. The mixer
        continues from its current phase with a general oscillator.
        """
        if not math.isfinite(offset_hz) or abs(offset_hz) > self._rate / 2:
            raise HogError("mixer offset is outside the sampled span")
        if self._oscillator is not None:
            self._phase = (self._increment * self._position) % (2 * np.pi)
            self._oscillator = None
            self._position = 0
        self._increment = -2 * np.pi * offset_hz / self._rate

    def process(self, samples):
        count = len(samples)
        if not count:
            return
        if self._oscillator is not None:
            period = len(self._oscillator)
            # Finish a partial period, then broadcast one table over all
            # complete periods without allocating a copy per repetition.
            start = min(count, (-self._position) % period)
            samples[:start] *= self._oscillator[self._position:self._position + start]
            stop = count - (count - start) % period
            periods = samples[start:stop].reshape(-1, period)
            periods *= self._oscillator
            samples[stop:] *= self._oscillator[:count - stop]
            self._position = (self._position + count) % period
        elif self._increment != 0.0 or self._phase != 0.0:
            # exp(i*(a+b)) = exp(i*a)*exp(i*b). Compute each block's
            # starting phase directly so there is no accumulated drift.
            # Keep double precision until rounding the final rotation.
            block = 512
            if count <= block:
                phase = self._phase + self._increment * np.arange(count)
                samples *= np.exp(1j * phase).astype(np.complex64)
            else:
                starts = np.exp(1j * (self._phase + self._increment * np.arange(0, count, block)))
                steps = np.exp(1j * self._increment * np.arange(block))
                rotations = np.empty((len(starts), block), dtype=np.complex64)
                np.multiply(starts[:, None], steps, out=rotations)
                samples *= rotations.ravel()[:count]
            self._phase = (self._phase + self._increment * count) % (2 * np.pi)


class _Decimator:
    """Evaluate only the FIR outputs retained by the decimator."""

    def __init__(self, taps, factor, dtype):
        self.taps = taps[::-1].copy()
        self.factor = factor
        self.history = np.zeros(len(taps) - 1, dtype=dtype)
        self.count = 0

    def process(self, samples):
        if not len(samples):
            return np.empty(0, dtype=self.history.dtype)
        history = self.history
        samples = np.asarray(samples)
        start = (-self.count) % self.factor
        if (np.iscomplexobj(history) or np.iscomplexobj(samples)) and not np.iscomplexobj(self.taps):
            # Build each contiguous real plane directly for the fast FIR
            # reduction, avoiding a full interleaved copy of the input.
            out = np.empty(len(range(start, len(samples), self.factor)),
                           dtype=np.result_type(history, samples, self.taps))
            for head, values, result in ((history.real, samples.real, out.real),
                                         (history.imag, samples.imag, out.imag)):
                windows = np.lib.stride_tricks.sliding_window_view(
                    np.concatenate((head, values)), len(self.taps))
                np.einsum("ij,j->i", windows[start::self.factor], self.taps, out=result)
        else:
            combined = np.concatenate((history, samples))
            windows = np.lib.stride_tricks.sliding_window_view(combined, len(self.taps))
            out = np.einsum("ij,j->i", windows[start::self.factor], self.taps)
        self.count += len(samples)
        if len(history):
            # A short read replaces only the oldest part of the FIR history.
            self.history = np.concatenate((history[len(samples):], samples[-len(history):]))
        return out


class Demodulator:
    """2.4 MS/s signed I/Q to 48 kHz float mono with 50 us deemphasis.

    ``carrier_hz`` is the mean discriminator output of the last chunk as the
    station's carrier offset from the channel centre, in Hz. It is only a
    frequency measurement while a station is present; noise alone gives a
    random value, so callers gate it on their own signal check. Broadcast
    FM tolerates such offsets inside its 100 kHz channel filter, so no
    correction is applied here. ``multiplex`` is the last chunk's
    discriminator output at 240 kHz, scaled so 1.0 is 75 kHz deviation:
    the whole stereo multiplex, for the RDS decoder.
    """

    def __init__(self, rate_hz=SAMPLE_RATE, offset_hz=250_000):
        if rate_hz != SAMPLE_RATE:
            raise HogError("FM audio needs the 2.4 MS/s receiver rate")
        if not math.isfinite(offset_hz) or abs(offset_hz) > rate_hz / 2 - 120_000:
            raise HogError("FM channel is outside the sampled span")
        self.rate_hz = rate_hz
        self.offset_hz = offset_hz
        self._mixer = _Mixer(rate_hz, offset_hz)
        self._channel = _Decimator(_lowpass(481, 100_000, rate_hz), 10, np.complex64)
        self._audio = _Decimator(_lowpass(161, 15_000, rate_hz / 10), 5, np.float32)
        self._previous = np.complex64(0)
        self._deemphasis = 0.0
        self._dc_input = 0.0
        self._dc_output = 0.0
        self._produced = 0
        self.carrier_hz = None
        self.multiplex = np.empty(0, dtype=np.float32)

    def process(self, iq):
        samples = _complex(iq)
        self.multiplex = np.empty(0, dtype=np.float32)
        if not len(samples):
            return np.empty(0, dtype=np.float32)
        self._mixer.process(samples)
        channel = self._channel.process(samples)
        if not len(channel):
            return np.empty(0, dtype=np.float32)
        previous = np.concatenate(([self._previous], channel[:-1]))
        self._previous = channel[-1]
        discriminator = np.angle(channel * np.conj(previous)).astype(np.float32)
        discriminator *= (self.rate_hz / 10) / (2 * np.pi * 75_000)
        self.carrier_hz = float(discriminator.mean()) * 75_000
        self.multiplex = discriminator
        audio = self._audio.process(discriminator)
        # The recurrence runs at 48 kHz, after FIR rejection of the stereo
        # pilot/subcarrier. Remove residual tuning DC below the audio band.
        deemphasis = math.exp(-1.0 / (AUDIO_RATE * 50e-6))
        dc = math.exp(-2 * np.pi * 30 / AUDIO_RATE)
        last, xlast, ylast = self._deemphasis, self._dc_input, self._dc_output
        for index, value in enumerate(audio):
            last = (1 - deemphasis) * float(value) + deemphasis * last
            output = last - xlast + dc * ylast
            xlast, ylast = last, output
            audio[index] = output
        self._deemphasis, self._dc_input, self._dc_output = last, xlast, ylast
        start, self._produced = self._produced, self._produced + len(audio)
        if start < SETTLE_MUTE_SAMPLES + SETTLE_FADE_SAMPLES:
            # Counted in output samples, so chunk boundaries do not change
            # the result. The filters and DC state keep running underneath.
            index = np.arange(start, start + len(audio), dtype=np.float32)
            audio *= np.clip((index - SETTLE_MUTE_SAMPLES) / SETTLE_FADE_SAMPLES, 0.0, 1.0)
        return np.clip(audio, -1, 1).astype(np.float32)


def station_quality(iq, rate_hz=SAMPLE_RATE, offset_hz=250_000):
    """Return (FM-like candidate, channel/noise dB) from a fresh I/Q probe.

    This is a conservative spectrum heuristic, not station identification.
    Require excess energy, occupied bandwidth and a centered signal so a
    narrow carrier or a neighboring station's shoulder does not stop seek.
    """
    nfft = 4096
    samples = _complex(iq, max_samples=32 * nfft)
    count = len(samples) // nfft
    if count < 2 or not math.isfinite(rate_hz) or rate_hz <= 0:
        return False, 0.0
    blocks = samples[:count * nfft].reshape(count, nfft)
    power = mean_power(blocks, hann(nfft))
    frequencies = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate_hz))
    relative = frequencies - offset_hz
    signal = np.abs(relative) <= 100_000
    guard = (np.abs(relative) >= 200_000) & (np.abs(relative) <= 600_000) & (np.abs(frequencies) >= 20_000)
    if not signal.any() or not guard.any():
        return False, 0.0
    noise = max(float(np.median(power[guard])), 1e-12)
    snr_db = 10 * math.log10(max(float(power[signal].mean()), 1e-12) / noise)
    excess = np.maximum(power[signal] - noise, 0)
    total = float(excess.sum())
    if total <= 1e-9 or snr_db < 10:
        return False, snr_db
    bins = relative[signal]
    cumulative = np.cumsum(excess) / total
    low, high = np.searchsorted(cumulative, (0.05, 0.95))
    width = bins[min(high, len(bins) - 1)] - bins[min(low, len(bins) - 1)]
    centroid = float(np.sum(bins * excess) / total)
    return bool(width >= 20_000 and abs(centroid) <= 25_000), snr_db


class AudioOutput:
    """Feed raw PCM to the system ALSA default output without blocking forever."""

    def __init__(self):
        self._process = None

    def start(self):
        if self._process is not None and self._process.poll() is None:
            return
        self.close()
        executable = shutil.which("aplay")
        if executable is None:
            raise HogError("Audio needs aplay; install alsa-utils")
        try:
            self._process = subprocess.Popen(
                [executable, "-q", "-N", "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", str(AUDIO_RATE),
                 "--buffer-time=200000", "--period-time=25000"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=0)
            os.set_blocking(self._process.stdin.fileno(), False)
        except OSError as exc:
            self.close()
            raise HogError("cannot start audio: %s" % exc) from exc

    def write(self, audio, volume=0.5, muted=False):
        process = self._process
        if process is None or process.poll() is not None:
            raise HogError("Audio output stopped; check the default ALSA sound device")
        samples = np.asarray(audio, dtype=np.float32)
        level = 0 if muted else max(0.0, min(1.0, float(volume)))
        samples = np.nan_to_num(samples * level, nan=0.0, posinf=1.0, neginf=-1.0)
        payload = memoryview((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
        deadline = time.monotonic() + 0.25
        try:
            while payload:
                if process.poll() is not None:
                    raise HogError("Audio output stopped; check the default ALSA sound device")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HogError("Audio output stalled; check the default ALSA sound device")
                _, writable, _ = select.select([], [process.stdin.fileno()], [], min(remaining, 0.05))
                if not writable:
                    continue
                try:
                    written = os.write(process.stdin.fileno(), payload)
                except BlockingIOError:
                    continue
                if written <= 0:
                    raise HogError("Audio output stopped")
                payload = payload[written:]
        except OSError as exc:
            raise HogError("Audio output failed: %s" % exc) from exc

    def close(self):
        process, self._process = self._process, None
        if process is None:
            return
        if process.stdin is not None:
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass
        # Cleanup also runs during USB/audio failure and shutdown. A player
        # exiting between poll and signal must not replace the useful error.
        for stop in (process.terminate, process.kill):
            if process.poll() is None:
                try:
                    stop()
                except OSError:
                    pass
            try:
                process.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                break
