# SPDX-License-Identifier: GPL-3.0-or-later
"""Live aircraft membership changes, independent of display filters and replay."""
import time

from . import aircraft_view
from .aircraft import AIRCRAFT_TTL, SOURCE_TTL


class Membership:
    """Coalesce arrivals/departures; acquisition gaps never imply departures.

    Remember interrupted contacts until their original message expiry so a
    decoder rebuilding its list does not announce the same aircraft again.
    Muting and replay should still feed live observations to this tracker.
    """

    def __init__(self):
        self._present = {}
        self._quiet = {}
        self._session = None
        self._source_time = None
        self._observed_at = None
        self.interrupted = False

    def _suspend(self):
        self._quiet.update(self._present)
        self._present = {}
        self._session = self._source_time = self._observed_at = None
        self.interrupted = True

    def update(self, snapshot, *, now=None, available=True):
        now = time.monotonic() if now is None else now
        self.interrupted = False
        if not available or not aircraft_view.source_is_fresh(snapshot, now):
            self._suspend()
            return ()
        if self._observed_at is not None and (
                snapshot.decoder_started_at != self._session
                or not 0 <= snapshot.source_time - self._source_time <= SOURCE_TTL
                or not 0 <= now - self._observed_at <= SOURCE_TTL):
            self._suspend()
        self._quiet = {address: expiry for address, expiry in self._quiet.items() if expiry >= now}
        current = {row["hex"]: now + AIRCRAFT_TTL - row["_age"]
                   for row in aircraft_view.rows(snapshot, now)}
        arrived = current.keys() - self._present.keys() - self._quiet.keys()
        left = self._present.keys() - current.keys()
        self._quiet = {address: expiry for address, expiry in self._quiet.items() if address not in current}
        self._present = current
        self._session = snapshot.decoder_started_at
        self._source_time = snapshot.source_time
        self._observed_at = now
        return tuple(event for event, changed in (("arrived", arrived), ("left", left)) if changed)


class Alerts:
    """Report each live aircraft's broadcast emergency or IDENT once per episode.

    Reception gaps keep the known episodes, so a decoder restart does not
    repeat them. A contact that leaves the live list and later returns with
    the same code is a new episode and is reported again.
    """

    def __init__(self):
        self._active = {}

    def update(self, rows, *, available=True):
        if not available:
            return ()
        events = []
        current = {}
        for row in rows:
            state = aircraft_view.alert(row)
            address = row.get("hex")
            if state is None or not isinstance(address, str):
                continue
            current[address] = state
            if self._active.get(address) != state:
                events.append((address, *state))
        self._active = current
        return tuple(events)
