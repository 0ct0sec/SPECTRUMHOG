# SPDX-License-Identifier: GPL-3.0-or-later
"""Named listening channels, with separate published airband channel labels.

Frequencies are actual SDR carriers in MHz. A published 8.33 kHz channel
designator is display metadata and never changes the tuned frequency.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path

from .radios import FM_MIN_MHZ, FM_MAX_MHZ


MAX_CHANNELS = 256
MAX_FILE_BYTES = 1_048_576
BUNDLED_PATH = Path(__file__).with_name("data") / "airband-channels.json"


@dataclass(frozen=True)
class Channel:
    name: str
    frequency_mhz: float
    channel: str = ""


@dataclass(frozen=True)
class ChannelList:
    name: str
    channels: tuple[Channel, ...]
    path: Path


class ChannelConfigError(ValueError):
    """Keep the cause available when a compact UI cannot show the full path."""

    def __init__(self, path: Path, detail: str):
        self.path = Path(path)
        self.detail = detail
        super().__init__("%s: %s" % (self.path, detail))


def default_path() -> Path:
    """The per-user list; relative XDG_CONFIG_HOME values are not valid."""
    configured = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(configured) if configured and Path(configured).is_absolute() else Path.home() / ".config"
    return base / "spectrumhog" / "airband-channels.json"


def _label(value, field, *, optional=False, limit=80):
    if optional and value == "":
        return ""
    if (not isinstance(value, str) or not value.strip()
            or not value.isprintable() or len(value) > limit):
        raise ValueError("%s must be printable text, 1-%d characters" % (field, limit))
    return value.strip()


def _read_channels(path: Path, low=29.05, high=1740) -> ChannelList:
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise ValueError("file exceeds %d bytes" % MAX_FILE_BYTES)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("expected an object with name and channels")
        name = _label(data.get("name"), "name")
        entries = data.get("channels")
        if not isinstance(entries, list) or len(entries) > MAX_CHANNELS:
            raise ValueError("channels must be a list of at most %d entries" % MAX_CHANNELS)
        channels = []
        for index, entry in enumerate(entries, 1):
            field = "channels[%d]" % index
            if not isinstance(entry, dict):
                raise ValueError("%s must be an object" % field)
            label = _label(entry.get("name"), field + ".name")
            frequency = entry.get("frequency_mhz")
            if (type(frequency) not in (int, float) or not low <= frequency <= high
                    or not math.isfinite(frequency)):
                raise ValueError("%s.frequency_mhz must be a finite number from %g to %g MHz" % (field, low, high))
            channel = _label(entry.get("channel", ""), field + ".channel", optional=True, limit=24)
            channels.append(Channel(label, round(float(frequency), 6), channel))
        return ChannelList(name, tuple(channels), path)
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise ChannelConfigError(path, str(exc)) from None


def bundled_channels(mode="AM") -> ChannelList:
    """Read the shipped list without consulting the user's configuration."""
    if mode == "FM":
        return _read_channels(BUNDLED_PATH.with_name("fm-channels.json"), FM_MIN_MHZ, FM_MAX_MHZ)
    if mode == "NFM":
        return _read_channels(BUNDLED_PATH.with_name("repeater-channels.json"))
    if mode != "AM":
        raise ValueError("No listening presets for %s" % mode)
    return _read_channels(BUNDLED_PATH)


def load_channels(path=None) -> ChannelList:
    """Explicit file, else user configuration, else the bundled Krakow list.

    Only an absent default file falls back. Invalid or unreadable configuration
    is reported so a typo cannot silently select a different frequency list.
    """
    if path is not None:
        return _read_channels(Path(path).expanduser())
    configured = default_path()
    # stat rather than exists keeps permission and other I/O failures visible.
    try:
        configured.stat()
    except FileNotFoundError:
        return bundled_channels()
    except OSError as exc:
        raise ChannelConfigError(configured, str(exc)) from None
    return _read_channels(configured)
