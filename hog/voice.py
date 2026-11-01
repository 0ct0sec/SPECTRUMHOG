# SPDX-License-Identifier: GPL-3.0-or-later
"""Streaming analog AM/NFM voice from the AIO's signed I/Q samples.

The channel and two nearby noise-reference channels share the same filters.
Squelch is a relative signal/noise estimate, not a calibrated RSSI or a
digital-protocol detector. The quieter reference supplies the noise floor;
interference in both references can still hold it closed.
"""
from __future__ import annotations

import math

import numpy as np

from . import fm
from .proto import HogError

SAMPLE_RATE = fm.SAMPLE_RATE
AUDIO_RATE = fm.AUDIO_RATE
BLOCK_SAMPLES = fm.BLOCK_SAMPLES
LO_OFFSET_MHZ = fm.LO_OFFSET_MHZ


class Demodulator:
    """2.4 MS/s I/Q to 48 kHz mono; preserve one instance per contiguous stream.

    NFM uses 2.5 kHz nominal deviation and 530 us de-emphasis. AM uses envelope
    detection with carrier tracking and RMS normalization. Both have a
    300 Hz to 3 kHz speech filter. ``squelch_db <= 0`` monitors the channel
    continuously; the gate has up to 3 dB hysteresis, a 100 ms hold and a short
    fade. Allow 20 ms for the power estimates to settle before opening on a
    new stream.
    The output gate follows the speech filter's 5 ms delay; ``snr_db`` and
    ``squelch_open`` describe the latest sample before that delay.
    ``squelch_closed_samples`` counts consecutive closed-squelch samples at
    AUDIO_RATE, excluding startup settling. An open sample resets the count,
    including the gate's hold and continuous monitoring; empty input does
    not advance it. They cannot identify an agency or distinguish voice from data.
    """

    def __init__(self, mode="NFM", rate_hz=SAMPLE_RATE, offset_hz=250_000,
                 squelch_db=8.0):
        if mode not in ("NFM", "AM"):
            raise HogError("voice audio mode must be AM or NFM")
        if rate_hz != SAMPLE_RATE:
            raise HogError("voice audio needs the 2.4 MS/s receiver rate")
        if not math.isfinite(offset_hz) or abs(offset_hz) > rate_hz / 2 - 120_000:
            raise HogError("voice channel is outside the sampled span")
        self.mode = mode
        self.rate_hz = rate_hz
        self.offset_hz = offset_hz
        self.squelch_db = self._threshold(squelch_db)
        self.snr_db = 0.0
        self.squelch_open = self.squelch_db <= 0
        self.squelch_closed_samples = 0
        self._phase = 0.0
        self._wide = fm._Decimator(fm._lowpass(481, 100_000, rate_hz), 10, np.complex64)
        cutoff = 6_000 if mode == "NFM" else 4_000
        channel_filter = fm._lowpass(481, cutoff, rate_hz / 10)
        self._channel = fm._Decimator(channel_filter, 5, np.complex64)
        self._noise = fm._Decimator(channel_filter, 5, np.complex64)
        self._noise_lower = fm._Decimator(channel_filter, 5, np.complex64)
        # +/-40 kHz after the first mixer: outside the wanted channel and
        # inside the first-stage passband. The oscillator repeats every 6
        # samples. Using the quieter side keeps a single neighboring carrier
        # from silencing the wanted channel.
        self._noise_oscillator = np.exp(-2j * np.pi * np.arange(6) / 6).astype(np.complex64)
        self._noise_count = 0
        speech_filter = (fm._lowpass(481, 3_000, AUDIO_RATE)
                         - fm._lowpass(481, 300, AUDIO_RATE))
        self._audio = fm._Decimator(speech_filter, 1, np.float32)
        # The detector sees channel samples before the speech FIR delays
        # them. Delay its gain by the same amount, or an arriving carrier
        # opens the gate onto the preceding noise still inside that filter.
        self._gate_delay = np.full((len(speech_filter) - 1) // 2,
                                   float(self.squelch_open), dtype=np.float32)
        self._previous = np.complex64(0)
        self._carrier = 0.0
        self._signal_power = self._noise_power = self._noise_lower_power = 0.0
        self._deemphasis = 0.0
        self._dc_input = self._dc_output = 0.0
        self._hold = 0
        self._gate = 1.0 if self.squelch_open else 0.0
        self._settle = AUDIO_RATE // 50

    @staticmethod
    def _threshold(value):
        value = float(value)
        if not math.isfinite(value):
            raise HogError("voice squelch must be finite")
        return value

    def process(self, iq, squelch_db=None):
        """Decode a contiguous chunk; an optional threshold updates the gate."""
        if squelch_db is not None:
            self.squelch_db = self._threshold(squelch_db)
        samples = fm._complex(iq)
        if not len(samples):
            return np.empty(0, dtype=np.float32)
        increment = -2 * np.pi * self.offset_hz / self.rate_hz
        phase = self._phase + increment * np.arange(len(samples))
        samples *= np.exp(1j * phase).astype(np.complex64)
        self._phase = (self._phase + increment * len(samples)) % (2 * np.pi)
        wide = self._wide.process(samples)
        noise_indices = (np.arange(len(wide)) + self._noise_count) % 6
        oscillator = self._noise_oscillator[noise_indices]
        noise = self._noise.process(wide * oscillator)
        noise_lower = self._noise_lower.process(wide * np.conj(oscillator))
        self._noise_count = (self._noise_count + len(wide)) % 6
        channel = self._channel.process(wide)
        if not len(channel):
            return np.empty(0, dtype=np.float32)
        signal_power = np.abs(channel) ** 2
        noise_power = np.abs(noise) ** 2
        noise_lower_power = np.abs(noise_lower) ** 2
        if self.mode == "NFM":
            previous = np.concatenate(([self._previous], channel[:-1]))
            self._previous = channel[-1]
            audio = np.angle(channel * np.conj(previous)).astype(np.float32)
            audio *= AUDIO_RATE / (2 * np.pi * 2_500)
        else:
            audio = np.abs(channel).astype(np.float32)

        smoothing = math.exp(-1 / (AUDIO_RATE * 0.020))
        deemphasis = math.exp(-1 / (AUDIO_RATE * 530e-6))
        dc = math.exp(-2 * np.pi * 30 / AUDIO_RATE)
        threshold_db = max(0.0, min(120.0, self.squelch_db))
        threshold = 10 ** (threshold_db / 10)
        # Noise alone measures about 0 dB. Fixed 3 dB hysteresis would put
        # low positive settings below that floor and latch an open gate.
        hysteresis_db = min(3.0, threshold_db / 2)
        close_threshold = 10 ** ((threshold_db - hysteresis_db) / 10)
        monitor = self.squelch_db <= 0
        power, background = self._signal_power, self._noise_power
        background_lower = self._noise_lower_power
        carrier, last = self._carrier, self._deemphasis
        xlast, ylast = self._dc_input, self._dc_output
        opened, hold, gate = self.squelch_open, self._hold, self._gate
        closed_samples = self.squelch_closed_samples
        settle = self._settle
        gains = np.empty(len(audio), dtype=np.float32)
        for index, value in enumerate(audio):
            power = smoothing * power + (1 - smoothing) * float(signal_power[index])
            background = smoothing * background + (1 - smoothing) * float(noise_power[index])
            background_lower = smoothing * background_lower + (1 - smoothing) * float(noise_lower_power[index])
            # Compare averaged power, not each sample's minimum: selecting
            # instantaneous minima would underestimate ordinary noise.
            reference = max(min(background, background_lower), 1e-12)
            above_open = power > reference * threshold
            above_close = power > reference * close_threshold
            settling = settle > 0
            if settling:
                # The first FIR transients can have a large power ratio even
                # on noise, otherwise opening a full 100 ms squelch hold.
                settle -= 1
                above_open = above_close = False
            if monitor or above_open:
                opened, hold = True, AUDIO_RATE // 10
            else:
                # The hysteresis band can sustain the current transmission,
                # but only a new opening-level signal refreshes its hold.
                # Noise crossings near the closing level must not latch it.
                if hold > 0:
                    hold -= 1
                elif not above_close:
                    opened = False
            closed_samples = 0 if opened or settling else closed_samples + 1
            gate = min(1.0, gate + 1 / 240) if opened else max(0.0, gate - 1 / 240)
            gains[index] = gate

            value = float(value)
            if self.mode == "AM":
                # The floor avoids amplifying vanishing RF/numerical residue.
                carrier = smoothing * carrier + (1 - smoothing) * value
                # RMS rises faster than the mean on a new carrier, limiting
                # first-syllable overload while the mean still tracks DC.
                value = max(-2.0, min(2.0, (value - carrier) / max(math.sqrt(power), 1e-4)))
            else:
                last = (1 - deemphasis) * value + deemphasis * last
                # Restore useful voice level after de-emphasis; output still
                # clips safely when over-deviated or severely mistuned.
                value = last * 3.0
            output = value - xlast + dc * ylast
            xlast, ylast = value, output
            audio[index] = output

        self._signal_power, self._noise_power = power, background
        self._noise_lower_power = background_lower
        self._carrier, self._deemphasis = carrier, last
        self._dc_input, self._dc_output = xlast, ylast
        self._hold, self._gate, self.squelch_open = hold, gate, opened
        self.squelch_closed_samples = closed_samples
        self._settle = settle
        reference = max(min(background, background_lower), 1e-12)
        self.snr_db = max(-60.0, min(60.0, 10 * math.log10(max(power, 1e-18) / reference)))
        audio = self._audio.process(audio)
        pending_gains = np.concatenate((self._gate_delay, gains))
        self._gate_delay = pending_gains[len(gains):].copy()
        return (np.clip(audio, -1, 1) * pending_gains[:len(gains)]).astype(np.float32)
