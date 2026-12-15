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
        self.arrived = frozenset()

    def _suspend(self):
        self._quiet.update(self._present)
        self._present = {}
        self._session = self._source_time = self._observed_at = None
        self.interrupted = True

    def update(self, snapshot, *, now=None, available=True):
        now = time.monotonic() if now is None else now
        self.interrupted = False
        self.arrived = frozenset()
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
        self.arrived = current.keys() - self._present.keys() - self._quiet.keys()
        left = self._present.keys() - current.keys()
        self._quiet = {address: expiry for address, expiry in self._quiet.items() if address not in current}
        self._present = current
        self._session = snapshot.decoder_started_at
        self._source_time = snapshot.source_time
        self._observed_at = now
        return tuple(event for event, changed in (("arrived", self.arrived), ("left", left)) if changed)


class Alerts:
    """Report each live aircraft's broadcast emergency or IDENT once per episode.

    Reception gaps and decoder restarts keep the known episodes for their
    message expiry, so a rebuilt list does not repeat them. A listed contact
    keeps its episode until its codes are seen without an alert; one that
    leaves the live list and later returns with the same code is a new
    episode and is reported again.
    """

    def __init__(self):
        self._active = {}
        self._expires = {}
        self._quiet_until = {}
        self._session = None

    def _suspend(self, now):
        for address in self._active:
            self._quiet_until.setdefault(address, self._expires.get(address, now + AIRCRAFT_TTL))

    def update(self, rows, *, now=None, available=True, session=None):
        now = time.monotonic() if now is None else now
        if not available:
            self._suspend(now)
            return ()
        if session != self._session:
            self._suspend(now)
            self._session = session
        # Expire interrupted episodes before comparing recovered reports.
        # A contact can return in the first document after a long outage.
        for address, until in list(self._quiet_until.items()):
            if until < now:
                self._quiet_until.pop(address)
                self._active.pop(address, None)
                self._expires.pop(address, None)
        events = []
        current = {}
        present = set()
        for row in rows:
            address = row.get("hex")
            if not isinstance(address, str):
                continue
            present.add(address)
            age = row.get("_age")
            age = max(0.0, age) if aircraft_view.number(age) else 0.0
            self._expires[address] = now + AIRCRAFT_TTL - age
            state = aircraft_view.alert(row)
            if state is not None:
                current[address] = state
                if self._active.get(address) != state:
                    events.append((address, *state))
            elif address in self._active and not aircraft_view.alert_known(row, self._active[address][0]):
                # Listed again before its codes arrived: the episode ends
                # only once those codes are seen without an alert.
                current[address] = self._active[address]
        for address, until in list(self._quiet_until.items()):
            if address in present or until < now:
                self._quiet_until.pop(address, None)
            elif address in self._active:
                current[address] = self._active[address]
        self._active = current
        self._expires = {address: self._expires[address] for address in current}
        return tuple(events)
