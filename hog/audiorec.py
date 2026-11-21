# SPDX-License-Identifier: GPL-3.0-or-later
"""Record demodulated audio to 16-bit mono WAV files under captures/.

The engine opens one recorder per contiguous audio stream, so a retune or a
scan hop starts a new file named after its frequency and mode. Voice modes
skip blocks of exact digital silence, which is what a closed squelch gate
produces, so a long watch on a quiet channel yields a file of just the
transmissions; broadcast FM records continuously. A file that received no
samples is removed when it is closed. Recording takes the audio before
volume and mute, so a muted radio still records.
"""
from __future__ import annotations

import os
import struct
import time
import wave

import numpy as np

from .proto import HogError

RATE = 48_000
DIRECTORY = "captures"
# The RIFF chunk length includes 36 header bytes before the mono int16 data.
# Refuse the next block before wave writes an unrepresentable 32-bit length.
_MAX_RIFF_SIZE = 0xFFFFFFFF
_MAX_FRAMES = (_MAX_RIFF_SIZE - 36) // 2


def file_name(mhz: float, label: str, when: float = None, directory: str = DIRECTORY) -> str:
    """captures/hog_<MHz>MHz_<label>_<local timestamp>.wav"""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(when))
    return os.path.join(directory, "hog_%sMHz_%s_%s.wav" % (format(mhz, ".9g"), label, stamp))


def position_text(fix, *, clock: str) -> str:
    """One sentence naming the timestamp clock and any fresh gpsd fix.

    ``fix`` is None, or an object with lat, lon and mode. Latitude and
    longitude are named so the order is not a GeoJSON assumption. SigMF
    stores the same position separately as a GeoJSON point.
    """
    text = "Timestamp clock: %s." % clock
    if fix is None:
        return text + " GPS fix: unavailable."
    return text + " GPS fix: latitude %.6f, longitude %.6f (%dD)." % (fix.lat, fix.lon, fix.mode)


def _info_comment(text: str) -> bytes:
    """A RIFF LIST/INFO/ICMT chunk. The size field excludes the pad byte."""
    payload = text.encode("ascii", "replace") + b"\0"
    stored = payload + (b"\0" if len(payload) % 2 else b"")
    comment = b"ICMT" + struct.pack("<I", len(payload)) + stored
    body = b"INFO" + comment
    return b"LIST" + struct.pack("<I", len(body)) + body


def append_comment(path: str, text: str) -> None:
    """Append an INFO comment and correct the RIFF size. Audio samples stay put."""
    chunk = _info_comment(text)
    with open(path, "r+b") as handle:
        handle.seek(0, os.SEEK_END)
        riff_size = handle.tell() + len(chunk) - 8
        # The note arrives at close, after audio may have filled the RIFF.
        # Check before appending so a full, readable WAV stays intact.
        if riff_size > _MAX_RIFF_SIZE:
            raise HogError("capture note exceeds the WAV size limit")
        handle.write(chunk)
        handle.seek(4)
        handle.write(struct.pack("<I", riff_size))


def duration_text(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return "%d:%02d:%02d" % (seconds // 3600, seconds // 60 % 60, seconds % 60)
    return "%d:%02d" % (seconds // 60, seconds % 60)


class Recorder:
    """One WAV file, created on the first non-skipped block."""

    def __init__(self, path: str, rate_hz: int = RATE, *, skip_silence: bool = False):
        self.path = path
        self.rate_hz = int(rate_hz)
        self.skip_silence = bool(skip_silence)
        self.note = ""
        self._file = None
        self._handle = None
        self.frames = 0
        self.skipped = 0

    @property
    def seconds(self) -> float:
        return self.frames / self.rate_hz

    def write(self, audio) -> None:
        samples = np.asarray(audio, dtype=np.float32).ravel()
        if not len(samples):
            return
        if self.skip_silence and not np.any(samples):
            self.skipped += len(samples)
            return
        if self.frames + len(samples) > _MAX_FRAMES:
            raise HogError("audio recording reached the WAV size limit; start a new recording")
        if self._file is None:
            self._open()
        samples = np.nan_to_num(samples, nan=0.0, posinf=1.0, neginf=-1.0)
        payload = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
        try:
            self._file.writeframes(payload)
        except (OSError, wave.Error) as exc:
            raise HogError("audio recording failed: %s" % exc) from exc
        self.frames += len(samples)

    def _open(self):
        """Create the file; a name already taken this second gets a suffix."""
        stem, extension = os.path.splitext(self.path)
        try:
            directory = os.path.dirname(self.path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            suffix = 0
            while True:
                path = stem + ("_%d" % suffix if suffix else "") + extension
                suffix += 1
                try:
                    self._handle = open(path, "xb")
                    break
                except FileExistsError:
                    continue
            self.path = path
            self._file = wave.open(self._handle, "wb")
            self._file.setnchannels(1)
            self._file.setsampwidth(2)
            self._file.setframerate(self.rate_hz)
        except (OSError, wave.Error) as exc:
            self._discard()
            raise HogError("cannot record audio: %s" % exc) from exc

    def _discard(self):
        handle, self._handle = self._handle, None
        self._file = None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def close(self):
        """Finish the file; return its path, or None when nothing was recorded."""
        writer, self._file = self._file, None
        if writer is None:
            return None
        try:
            writer.close()
        except (OSError, wave.Error) as exc:
            raise HogError("cannot finish audio recording: %s" % exc) from exc
        finally:
            self._discard()
        if self.frames and self.note:
            try:
                append_comment(self.path, self.note)
            except (OSError, HogError) as exc:
                raise HogError("cannot write the capture note on %s: %s" % (self.path, exc)) from exc
        if not self.frames:
            try:
                os.unlink(self.path)
            except OSError:
                pass
            return None
        return self.path
