# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit bench trainer output to a Pocket running reviewed CRSF USB firmware.

The radio consumes packed channels addressed to 0xEA or 0xC8. Its USB serial
driver ignores line coding; 115200 8N1 is the host convention. It may mirror
raw module telemetry, but provides no trainer-acceptance acknowledgement.
See docs/operator-manual.md#pocket-usb-bench-checks for the pinned source and required fixes.
"""
from __future__ import annotations

from . import crsf
from .elrs import CHANNEL_PERIOD, ElrsLink


class PocketUsbLink(ElrsLink):
    """Reuse serial lifetime and telemetry age, with a channel-only USB worker.

    Channel requests stay fixed: AETR, throttle minimum, all AUX low. EdgeTX
    trainer mapping controls which of these reach the model; AUX low does not
    override a handset-owned ARM switch. Binding belongs to the handset.
    """

    transport = "pocket-usb"
    supports_bind = False
    baudrates = (115200,)
    _port_label = "Pocket USB trainer"
    _configured_detail = "Press c to open the configured Pocket USB trainer."
    _unconfigured_detail = "Set --elrs-port to the Pocket data port; C5 spectrum USB is not a trainer."
    _connecting_detail = "Opening Pocket USB; trainer throttle and AUX requested low."
    _closing_detail = "Pocket USB is still closing; reconnect is blocked."
    _stopped_detail = "Trainer output stopped; no landing command was sent."
    _thread_name = "hog-pocket-usb"

    def __init__(self, port=None, baudrate=115200, *, serial_factory=None, clock=None):
        super().__init__(port, baudrate, serial_factory=serial_factory, clock=clock)

    def bind(self):
        """USB trainer input has no transmitter bind command."""
        with self._lock:
            self._detail = "Pocket USB cannot request binding; bind and configure ELRS on the handset."
        return False

    def _receive(self, data, now):
        with self._lock:
            for frame in self._parser.feed(data):
                if frame.address not in (0x00, 0xC8, crsf.ADDRESS_RADIO):
                    continue
                # Channel echoes, ping replies and device info say nothing
                # about trainer acceptance. Only decoded telemetry is counted.
                if self._telemetry.update(frame, now):
                    self._frames_rx += 1
                    self._last_rx = now

    def _run(self):
        stream = None
        try:
            stream = self._factory(self.port, self.baudrate)
            if self._stop.is_set():
                return
            stream.reset_input_buffer()
            with self._lock:
                if self._stop.is_set():
                    return
                self._status = "connected"
                self._detail = "Pocket serial open; host writes do not confirm trainer acceptance."
            channels = crsf.channels_frame(address=crsf.ADDRESS_RADIO)
            next_channels = self._clock()
            while not self._stop.is_set():
                now = self._clock()
                if now >= next_channels:
                    self._write(stream, channels)
                    # A delayed host never catches up by bursting old frames.
                    next_channels = now + CHANNEL_PERIOD
                data = stream.read(4096)
                if data:
                    self._receive(data, self._clock())
                self._stop.wait(min(CHANNEL_PERIOD, max(0, next_channels - self._clock())))
        except (OSError, ValueError, ImportError) as exc:
            with self._lock:
                self._status = "error"
                self._detail = "Pocket USB stopped: " + str(exc)[:240]
        finally:
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
