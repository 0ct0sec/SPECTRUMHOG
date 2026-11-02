# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional speech classification after airband RF and modulation screening.

WebRTC VAD classifies audio, not a transmitting service or speaker. Its result
can miss weak or distorted speech and can accept interference. This module
does not change the audio gate or silently substitute a power detector.
"""
from __future__ import annotations

from collections import deque
import importlib

import numpy as np

from .proto import HogError

AUDIO_RATE = 48_000
FRAME_SAMPLES = AUDIO_RATE // 50  # WebRTC accepts 20 ms mono PCM frames.
_TONE_WINDOW = np.hanning(FRAME_SAMPLES).astype(np.float32)
_SPEECH_BINS = slice(6, 61)  # 300-3000 Hz, inclusive, at 50 Hz per bin.


def _narrow_tone(frame):
    """Veto nearly single-frequency audio, including off-bin tone leakage.

    Three adjacent Hann-spectrum bins cover a tone's main lobe. Requiring
    90% of speech-band power there leaves room for noise and taper leakage,
    but can also reject a nearly tonal voice frame. This is not a general
    interference classifier; complex tones and noisy carriers can pass.
    """
    power = (np.abs(np.fft.rfft(frame * _TONE_WINDOW)) ** 2)[_SPEECH_BINS]
    total = float(power.sum())
    if total <= 1e-10:  # Numerical silence supplies no tone evidence.
        return False
    peak = int(power.argmax())
    return float(power[max(0, peak - 1):peak + 2].sum()) >= 0.9 * total


class SpeechDetector:
    """Classify contiguous 48 kHz float audio with an optional WebRTC backend.

    Mode 1 favors recall over the more aggressive modes. Two positive frames
    among the latest three confirm activity; an isolated positive cannot open
    the detector. A frame with at least 90% of its 300-3000 Hz power in three
    adjacent 50 Hz bins is vetoed as a narrow tone. Nearly tonal voices can
    also be rejected. Digital silence cannot cast a positive vote, including
    backend hangover after a rejected tone. Each instance owns its backend
    state and frame history.

    ``process`` returns whether any newly completed frame confirmed speech.
    ``speech_open`` is the latest completed frame's confirmed decision;
    ``has_speech`` remains true once any frame confirmed speech.
    ``closed_samples`` counts consecutive negative or unconfirmed *complete*
    frames at 48 kHz, resetting on confirmed speech. A partial frame remains
    unclassified and does not advance this counter or change ``speech_open``.
    This conservative quiet-time measurement lags input by less than 20 ms,
    independent of how callers split the stream. Empty input changes nothing.

    Create a new instance after a tuning change or acquisition gap. The
    dependency is imported only on construction, so ordinary listening does
    not require it. Missing or failed classification raises ``HogError``.
    """

    def __init__(self, mode=1):
        if type(mode) is not int or mode not in (0, 1, 2, 3):
            raise HogError("Speech detection mode must be an integer from 0 to 3")
        try:
            backend = importlib.import_module("webrtcvad")
        except ImportError as exc:
            raise HogError("Speech detection needs webrtcvad-wheels; install it with "
                           "python3 -m pip install webrtcvad-wheels") from exc
        try:
            self._vad = backend.Vad(mode)
        except Exception as exc:
            raise HogError("Cannot start speech detector: %s" % exc) from exc
        self._pending = np.empty(0, dtype=np.float32)
        self._votes = deque(maxlen=3)
        self.speech_open = False
        self.closed_samples = 0
        self.has_speech = False

    def process(self, audio):
        """Consume contiguous mono audio; return any confirmed speech here."""
        samples = np.asarray(audio)
        if samples.ndim != 1 or np.iscomplexobj(samples):
            raise HogError("Speech detection needs mono 48 kHz float audio")
        samples = np.asarray(samples, dtype=np.float32)
        if not len(samples):
            return False
        samples = np.nan_to_num(samples, nan=0.0, posinf=1.0, neginf=-1.0)
        pending = np.concatenate((self._pending, samples))
        count = len(pending) // FRAME_SAMPLES
        found = False
        for index in range(count):
            frame = np.clip(pending[index * FRAME_SAMPLES:(index + 1) * FRAME_SAMPLES], -1.0, 1.0)
            # Explicit little endian keeps the byte contract independent of
            # NumPy's native dtype. Clip before conversion to prevent wrap.
            pcm_samples = np.rint(frame * 32767).astype("<i2")
            pcm = pcm_samples.tobytes()
            try:
                positive = bool(self._vad.is_speech(pcm, AUDIO_RATE))
            except Exception as exc:
                raise HogError("Speech detection failed: %s" % exc) from exc
            # Always feed WebRTC, even when vetoing: its internal timing and
            # noise estimates must follow every frame in the same stream.
            # WebRTC's hangover can keep voting for speech after a rejected
            # tone ends. Quantized silence supplies no new speech evidence;
            # accepting those votes would turn the rejected tone into a hit.
            positive = positive and bool(np.any(pcm_samples)) and not _narrow_tone(frame)
            self._votes.append(positive)
            self.speech_open = sum(self._votes) >= 2
            if self.speech_open:
                self.closed_samples = 0
                self.has_speech = found = True
            else:
                self.closed_samples += FRAME_SAMPLES
        self._pending = pending[count * FRAME_SAMPLES:].copy()
        return found
