# SPDX-License-Identifier: GPL-3.0-or-later
"""Streaming analog voice from the AIO's signed I/Q samples.

AM and NFM are envelope and discriminator receivers. USB, LSB and CW use the
same channel and noise references, then a one-sided filter: USB keeps
300-2700 Hz above the dial frequency, LSB the same span below it, and CW
shifts the dial carrier to a 700 Hz tone inside a 500 Hz filter. Squelch
compares that passband with the noise references after scaling for the
narrower bandwidth. It is a relative signal/noise estimate, not a calibrated
RSSI or a digital-protocol detector. The quietest reference supplies the
noise floor; interference in every reference can still hold it closed.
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
# Automatic frequency correction: the carrier's offset is measured on every
# chunk with at least this channel/noise ratio, and the fine mixer follows
# a fraction of it per chunk inside a window around the starting offset.
# The window is smaller than the channel filter, so AFC cannot leave the
# wanted channel for a neighbour on the 6.25 or 8.33 kHz grids.
AFC_SNR_DB = 8.0
AFC_LIMIT_HZ = {"NFM": 3_000.0, "AM": 2_500.0}
AFC_GAIN = {"NFM": 0.25, "AM": 0.5}
AFC_COARSE_STEP_HZ = 25_000.0
SIDEBAND_MODES = ("USB", "LSB", "CW")
SSB_LOW_HZ = 300.0
SSB_HIGH_HZ = 2_700.0
CW_PITCH_HZ = 700.0
CW_WIDTH_HZ = 500.0
_MODES = ("NFM", "AM", *SIDEBAND_MODES)


def _passband(mode):
    """Hz edges of the one-sided audio filter. CW is already at the pitch."""
    if mode == "USB":
        return SSB_LOW_HZ, SSB_HIGH_HZ
    if mode == "LSB":
        return -SSB_HIGH_HZ, -SSB_LOW_HZ
    return CW_PITCH_HZ - CW_WIDTH_HZ / 2.0, CW_PITCH_HZ + CW_WIDTH_HZ / 2.0


def _complex_bandpass(taps, low_hz, high_hz, sample_rate):
    """One-sided complex FIR. The real lowpass sum stays 1 at the new centre."""
    centre = (low_hz + high_hz) / 2.0
    half = (high_hz - low_hz) / 2.0
    kernel = fm._lowpass(taps, half, sample_rate).astype(np.complex64)
    position = np.arange(taps) - (taps - 1) / 2.0
    rotation = np.exp(2j * np.pi * centre * position / sample_rate)
    return (kernel * rotation).astype(np.complex64)


class Demodulator:
    """2.4 MS/s I/Q to 48 kHz mono; preserve one instance per contiguous stream.

    NFM uses 2.5 kHz nominal deviation and 530 us de-emphasis. AM uses envelope
    detection with carrier tracking and RMS normalization. USB, LSB and CW
    take the real part of a one-sided filter and normalize by its power.
    Carrier tracking stays on AM and NFM: a suppressed carrier has nothing
    for that loop to follow, and the CW tone is an injected pitch. The
    learned ``afc_hz`` offset still applies. All five modes have a 300 Hz to
    3 kHz speech filter. ``squelch_db <= 0`` monitors the channel
    continuously; the gate has up to 3 dB hysteresis, a 100 ms hold and a short
    fade. Allow 20 ms for the power estimates to settle before opening on a
    new stream.
    ``speech_squelch=True`` adds AM speech-band modulation detection and two
    extra noise references for aircraft listening. A silent carrier cannot
    sustain its gate; tones and modulated interference can still pass. RF
    monitoring at 0 dB bypasses both checks. Ordinary AM/NFM stays RF gated.
    Speech squelch buffers audio by another 5 ms to compensate for the
    modulation filter's delay and retain the beginning of each syllable.
    The output gate follows the speech filter's 5 ms delay; ``snr_db`` and
    ``squelch_open`` report detector state before output buffering.
    ``squelch_closed_samples`` counts consecutive closed-squelch samples at
    AUDIO_RATE, excluding startup settling. An open sample resets the count,
    including the gate's hold and continuous monitoring; empty input does
    not advance it. They cannot identify an agency or distinguish voice from data.
    ``afc_hz`` is a digital fine-tuning offset applied from the start, for a
    receiver reference error learned on another channel; ``afc=True`` then
    tracks the received carrier once per processed chunk (feed 100 ms
    blocks). ``carrier_hz`` reports the carrier's measured offset from the
    channel centre after each chunk with a usable channel/noise ratio, else
    None; ``afc_hz`` is the correction in force. ``tone_audio`` is the last
    chunk's demodulated audio before the speech band-pass, ungated, where
    CTCSS tones below 300 Hz are still present.
    """

    def __init__(self, mode="NFM", rate_hz=SAMPLE_RATE, offset_hz=250_000,
                 squelch_db=8.0, *, speech_squelch=False, afc=False, afc_hz=0.0):
        if mode not in _MODES:
            raise HogError("voice audio mode must be AM, NFM, USB, LSB or CW")
        if speech_squelch and mode != "AM":
            raise HogError("speech squelch needs AM audio")
        if rate_hz != SAMPLE_RATE:
            raise HogError("voice audio needs the 2.4 MS/s receiver rate")
        if not math.isfinite(offset_hz) or abs(offset_hz) > rate_hz / 2 - 120_000:
            raise HogError("voice channel is outside the sampled span")
        self.mode = mode
        self.speech_squelch = bool(speech_squelch)
        self.rate_hz = rate_hz
        self.offset_hz = offset_hz
        self.squelch_db = self._threshold(squelch_db)
        self.snr_db = 0.0
        self.squelch_open = self.squelch_db <= 0
        self.squelch_closed_samples = 0
        if not math.isfinite(afc_hz):
            raise HogError("voice fine tuning is outside the sampled span")
        # Move large learned errors before the wide filter. Shifting them
        # afterwards can discard the carrier or move a noise reference into
        # the filter stopband, making plain noise look like a strong signal.
        # Coarse 25 kHz steps keep a short repeating full-rate oscillator at
        # the normal LO offset; the remaining <=12.5 kHz and tracking run at
        # one tenth the rate, with all noise references inside the passband.
        self._afc_coarse = round(afc_hz / AFC_COARSE_STEP_HZ) * AFC_COARSE_STEP_HZ
        if abs(offset_hz + self._afc_coarse) > rate_hz / 2 - 120_000:
            raise HogError("voice fine tuning is outside the sampled span")
        self._mixer = fm._Mixer(rate_hz, offset_hz + self._afc_coarse)
        self._wide = fm._Decimator(fm._lowpass(481, 100_000, rate_hz), 10, np.complex64)
        # Suppressed-carrier SSB and the CW pitch are not carrier tracking.
        self.afc = bool(afc) and mode in AFC_LIMIT_HZ
        self.afc_hz = float(afc_hz)
        self._afc_base = float(afc_hz)
        self._fine = fm._Mixer(rate_hz / 10, 0.0)
        if self.afc_hz:
            self._fine.retune(self.afc_hz - self._afc_coarse)
        self.carrier_hz = None
        cutoff = 6_000 if mode == "NFM" else 2_000 if mode == "CW" else 4_000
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
        # Airband's 8.33 kHz grid can put transmissions in both +/-40 kHz
        # references. Two more independently filtered regions allow either
        # of those neighbors to remain occupied without hiding wanted voice.
        self._noise_outer = (tuple(fm._Decimator(channel_filter, 5, np.complex64)
                                   for _ in range(2)) if speech_squelch else ())
        self._outer_oscillator = np.exp(-2j * np.pi * np.arange(24) * 7 / 24).astype(np.complex64)
        self._outer_count = 0
        self._outer_power = (0.0, 0.0)
        self._speech_power = 0.0
        speech_filter = (fm._lowpass(481, 3_000, AUDIO_RATE)
                         - fm._lowpass(481, 300, AUDIO_RATE))
        self._noise_scale = 1.0
        self._pitch = None
        self._sideband = None
        if mode in SIDEBAND_MODES:
            low, high = _passband(mode)
            # The noise filters are complex lowpasses, so their two-sided
            # width is twice the design cutoff. The ratio estimates equal
            # noise density; it is not a calibrated bandwidth.
            self._noise_scale = (high - low) / (2.0 * cutoff)
            self._sideband = fm._Decimator(
                _complex_bandpass(481, low, high, AUDIO_RATE), 1, np.complex64)
            if mode == "CW":
                # A negative mixer offset shifts the dial carrier up to the pitch.
                self._pitch = fm._Mixer(AUDIO_RATE, -CW_PITCH_HZ)
        self._audio = fm._Decimator(speech_filter, 1, np.float32)
        self._speech = fm._Decimator(speech_filter, 1, np.float32) if speech_squelch else None
        # Modulation recognition has the same FIR delay as the output audio.
        # Buffer audio by that additional 5 ms so recognition does not trim
        # the beginning of a syllable on an already keyed, quiet carrier.
        self._speech_delay = np.zeros((len(speech_filter) - 1) // 2, dtype=np.float32)
        # The RF detector sees channel samples before the speech FIR delays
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
        self.tone_audio = np.empty(0, dtype=np.float32)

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
        self.tone_audio = np.empty(0, dtype=np.float32)
        if not len(samples):
            return np.empty(0, dtype=np.float32)
        self._mixer.process(samples)
        wide = self._wide.process(samples)
        self._fine.process(wide)
        noise_indices = (np.arange(len(wide)) + self._noise_count) % 6
        oscillator = self._noise_oscillator[noise_indices]
        noise = self._noise.process(wide * oscillator)
        noise_lower = self._noise_lower.process(wide * np.conj(oscillator))
        self._noise_count = (self._noise_count + len(wide)) % 6
        if self.speech_squelch:
            outer_indices = (np.arange(len(wide)) + self._outer_count) % 24
            outer_oscillator = self._outer_oscillator[outer_indices]
            noise_outer = np.abs(self._noise_outer[0].process(wide * outer_oscillator)) ** 2
            noise_outer_lower = np.abs(self._noise_outer[1].process(wide * np.conj(outer_oscillator))) ** 2
            self._outer_count = (self._outer_count + len(wide)) % 24
        channel = self._channel.process(wide)
        if not len(channel):
            return np.empty(0, dtype=np.float32)
        signal_power = np.abs(channel) ** 2
        noise_power = np.abs(noise) ** 2
        noise_lower_power = np.abs(noise_lower) ** 2
        previous = np.concatenate(([self._previous], channel[:-1]))
        self._previous = channel[-1]
        product = channel * np.conj(previous)
        # The power-weighted mean phase step of the chunk is the carrier's
        # residual offset: the carrier dominates AM, and voice deviation
        # averages out in NFM.
        rotation = complex(product.sum())
        if self.mode == "NFM":
            audio = np.angle(product).astype(np.float32)
            audio *= AUDIO_RATE / (2 * np.pi * 2_500)
        elif self.mode == "AM":
            audio = np.abs(channel).astype(np.float32)
        else:
            band = channel
            if self._pitch is not None:
                band = band.copy()
                self._pitch.process(band)
            band = self._sideband.process(band)
            signal_power = np.abs(band) ** 2
            audio = np.real(band).astype(np.float32)
        if self.speech_squelch:
            modulation_power = self._speech.process(audio) ** 2

        smoothing = math.exp(-1 / (AUDIO_RATE * 0.020))
        speech_smoothing = math.exp(-1 / (AUDIO_RATE * 0.010))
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
        outer, outer_lower = self._outer_power
        speech_power = self._speech_power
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
            reference = max(min(background, background_lower), 1e-12) * self._noise_scale
            if self.speech_squelch:
                outer = smoothing * outer + (1 - smoothing) * float(noise_outer[index])
                outer_lower = smoothing * outer_lower + (1 - smoothing) * float(noise_outer_lower[index])
                reference = max(min(background, background_lower, outer, outer_lower), 1e-12) * self._noise_scale
            above_open = power > reference * threshold
            above_close = power > reference * close_threshold
            if self.speech_squelch:
                # Measure unnormalized envelope modulation. Normalized audio
                # alone makes a weak, noisy carrier look like loud speech.
                # Use the output speech band: hum or a 4 kHz tone must not
                # keep a channel open while its audible output is silent.
                speech_power = (speech_smoothing * speech_power
                                + (1 - speech_smoothing) * float(modulation_power[index]))
                # Require modulation above envelope noise and a small
                # fraction of RF power. Hysteresis and the existing hold
                # bridge gaps between syllables; a silent carrier cannot
                # keep refreshing that hold. Filtered envelope noise is
                # roughly a third of reference RF power; require excess
                # above it and at least 0.5% RMS modulation to open.
                above_open &= speech_power > max(reference * 0.6, power * 0.005 ** 2)
                above_close &= speech_power > max(reference * 0.45, power * 0.0035 ** 2)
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
            elif self.mode == "NFM":
                last = (1 - deemphasis) * value + deemphasis * last
                # Restore useful voice level after de-emphasis; output still
                # clips safely when over-deviated or severely mistuned.
                value = last * 3.0
            else:
                value = max(-2.0, min(2.0, value / max(math.sqrt(max(power, 0.0)), 1e-4)))
            output = value - xlast + dc * ylast
            xlast, ylast = value, output
            audio[index] = output

        self._signal_power, self._noise_power = power, background
        self._noise_lower_power = background_lower
        self._outer_power = outer, outer_lower
        self._speech_power = speech_power
        self._carrier, self._deemphasis = carrier, last
        self._dc_input, self._dc_output = xlast, ylast
        self._hold, self._gate, self.squelch_open = hold, gate, opened
        self.squelch_closed_samples = closed_samples
        self._settle = settle
        reference = max(min(background, background_lower), 1e-12) * self._noise_scale
        if self.speech_squelch:
            reference = max(min(background, background_lower, outer, outer_lower), 1e-12) * self._noise_scale
        self.snr_db = max(-60.0, min(60.0, 10 * math.log10(max(power, 1e-18) / reference)))
        self.carrier_hz = None
        if self.mode in AFC_LIMIT_HZ and self.snr_db >= AFC_SNR_DB and rotation != 0:
            residual = math.atan2(rotation.imag, rotation.real) * AUDIO_RATE / (2 * np.pi)
            self.carrier_hz = self.afc_hz + residual
            if self.afc:
                limit = AFC_LIMIT_HZ[self.mode]
                corrected = self.afc_hz + AFC_GAIN[self.mode] * residual
                self.afc_hz = max(self._afc_base - limit, min(self._afc_base + limit, corrected))
                self._fine.retune(self.afc_hz - self._afc_coarse)
        self.tone_audio = audio
        audio = self._audio.process(audio)
        if self.speech_squelch:
            pending_audio = np.concatenate((self._speech_delay, audio))
            self._speech_delay = pending_audio[len(audio):].copy()
            audio = pending_audio[:len(audio)]
        pending_gains = np.concatenate((self._gate_delay, gains))
        self._gate_delay = pending_gains[len(gains):].copy()
        return (np.clip(audio, -1, 1) * pending_gains[:len(gains)]).astype(np.float32)
