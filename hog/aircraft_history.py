# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, observation-only aircraft replay on the local monotonic clock.

The cursor belongs to the UI. Recording continues while it is rewound, and
reading an old frame never substitutes today's receiver fix or aircraft ages.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import time

from .aircraft import Snapshot, SOURCE_TTL, AIRCRAFT_TTL, POSITION_TTL, database_flags
from .aircraft_view import SEARCH_FIELDS, number, rows, valid_position

HISTORY_SECONDS = 300.0
SAMPLE_INTERVAL = 1.0
MAX_AIRCRAFT = 256
MAX_FRAMES = 602  # One sample/second plus bounded status transitions.
TRAIL_GAP = 15.0
# readsb's now / seen_pos use milliseconds; epoch-to-monotonic subtraction
# adds floating-point noise. Permit this precision loss only at one location.
POSITION_TIME_SLOP = 0.001001


def _receiver(value):
    if isinstance(value, (list, tuple)) and len(value) == 2 and valid_position(*value):
        return tuple(value)
    return None


def _source_key(snapshot):
    if snapshot is None:
        return None
    return (snapshot.source, snapshot.decoder_started_at, snapshot.source_time,
            snapshot.updated_at, snapshot.received_at)


def _fresh(snapshot, at):
    # source_time=0 is useful for synthetic/offline snapshots. An uninitialised
    # Snapshot is still rejected by its missing observation timestamp.
    return (snapshot is not None and number(snapshot.updated_at)
            and snapshot.updated_at > 0 and 0 <= at - snapshot.updated_at <= SOURCE_TTL)


@dataclass(frozen=True)
class Frame:
    at: float
    observed_at: float | None = None
    snapshot: Snapshot | None = None
    receiver: tuple[float, float] | None = None
    receiver_label: str = ""
    available: bool = False
    receiver_expires_at: float | None = None

    @property
    def rows(self):
        """Independent display rows with message/position ages at the cursor."""
        return rows(self.snapshot, self.at, receiver=self.receiver)


@dataclass(frozen=True)
class TrailPoint:
    at: float
    lat: float
    lon: float


class SearchIndex:
    """Panel-local index of the latest sample of each searchable identity.

    An address can change callsign or squawk. Keep those versions separate
    until after matching, without copying five minutes of telemetry or
    rescanning every aircraft on each keystroke.
    """

    def __init__(self):
        self._last = None
        self._entries = {}

    def candidates(self, history):
        oldest = history.oldest_at
        pending = []
        for frame in reversed(history._frames):
            if frame is self._last:
                break
            if frame.available and frame.at >= oldest:
                pending.append(frame)
        else:
            self._entries.clear()  # First use, a reset or the entire window rolled over.
        self._last = history._frames[-1] if history._frames else None
        for frame in reversed(pending):
            snapshot = frame.snapshot
            elapsed = frame.at - snapshot.updated_at
            for row in snapshot.aircraft:
                seen = row.get("seen")
                if not number(seen) or not 0 <= seen + elapsed <= AIRCRAFT_TTL:
                    continue
                # Both the identity and explicit decoder flags can override local labels.
                key = (snapshot.source, *map(row.get, SEARCH_FIELDS), bool(row.get("desc")), database_flags(row))
                self._entries[key] = (frame, row)
        for key in [key for key, (frame, _) in self._entries.items() if frame.at < oldest]:
            del self._entries[key]
        # Only display copies may be annotated from the optional database.
        return [dict(row, _frame=frame, _source=frame.snapshot.source)
                for frame, row in self._entries.values()]


class History:
    """At most five minutes of sampled documents, plus one boundary anchor.

    Source documents are copied at most once a second; repeated screen draws
    do not create observations. Receiver changes are sampled independently,
    and loss/recovery of receiver or decoder availability is recorded promptly.
    The 256-aircraft cap limits replay memory without limiting the live list.
    """

    def __init__(self):
        self._frames = deque(maxlen=MAX_FRAMES)
        self._last_now = None
        self._last_sample = None
        self._last_key = None
        self._last_context = None
        self._last_snapshot = None
        self._window_start = None
        self._version = 0  # counts every change to the frame deque
        self._trail_cache_key = None
        self._trail_cache = {}

    @property
    def oldest_at(self):
        if not self._frames:
            return None
        return max(self._frames[0].at, self._window_start)

    @property
    def latest_at(self):
        return self._frames[-1].at if self._frames else None

    def clear(self):
        self._frames.clear()
        self._version += 1
        self._last_now = self._last_sample = self._last_key = None
        self._last_context = self._last_snapshot = self._window_start = None
        self._trail_cache_key = None
        self._trail_cache = {}

    def prune(self, now=None):
        now = time.monotonic() if now is None else now
        if not number(now):
            raise ValueError("Aircraft history time must be finite")
        if self._last_now is not None and now < self._last_now:
            self.clear()
        self._last_now = now
        self._window_start = now - HISTORY_SECONDS
        # Preserve one predecessor so the exact oldest permitted cursor can
        # use a sample received a fraction of a second before the boundary.
        while len(self._frames) > 1 and self._frames[1].at <= self._window_start:
            self._frames.popleft()
            self._version += 1
        if self._frames and self._frames[-1].at < self._window_start - SOURCE_TTL:
            self._frames.clear()
            self._version += 1
            self._last_snapshot = None
            self._last_key = None
            self._last_context = None
            self._trail_cache_key = None
            self._trail_cache = {}

    def observe(self, snapshot, *, now=None, receiver=None, receiver_label="", available=True,
                receiver_expires_at=None):
        """Record what was known now; return whether a frame was added.

        A document first received after a cursor time is never visible there,
        even if the decoder reports an earlier observation timestamp.
        """
        now = time.monotonic() if now is None else now
        if receiver_expires_at is not None and not number(receiver_expires_at):
            raise ValueError("Aircraft receiver expiry must be finite")
        self.prune(now)
        receiver = _receiver(receiver)
        if receiver is not None and receiver_expires_at is not None and now > receiver_expires_at:
            receiver, receiver_label = None, "GPS fix stale"
        if receiver is None:
            receiver_expires_at = None
        available = bool(available and _fresh(snapshot, now))
        context = (receiver, str(receiver_label), available, receiver_expires_at)
        key = _source_key(snapshot)
        # Do not start a history with the decoder's uninitialised document.
        if not self._frames and not available:
            return False
        # A document that cannot be copied is not a new source: an unsampled
        # one left behind by a pause must not add a frame every second.
        changed_source = key != self._last_key and (available or snapshot is None)
        changed_context = context != self._last_context
        if not changed_source and not changed_context:
            return False
        immediate = (self._last_context is None
                     or available != self._last_context[2]
                     or (receiver is None) != (self._last_context[0] is None))
        if (not immediate and self._last_sample is not None
                and now - self._last_sample < SAMPLE_INTERVAL):
            return False
        if changed_source and available:
            # Selection is deterministic and the live source remains intact.
            # Normalised row values are primitives or immutable tuples.
            copied = tuple(dict(row) for row in snapshot.aircraft[:MAX_AIRCRAFT])
            self._last_snapshot = replace(snapshot, aircraft=copied)
            self._last_key = key
        elif snapshot is None:
            # Keep the last sample for its normal TTL during decoder outages.
            self._last_key = key
        stored = self._last_snapshot
        self._frames.append(Frame(now, now, stored, receiver, str(receiver_label), available,
                                  receiver_expires_at))
        self._version += 1
        self._last_sample = now
        self._last_context = context
        return True

    def frame(self, at):
        """Return the most recent observation at/before a permitted cursor."""
        if not number(at):
            raise ValueError("Aircraft history cursor must be finite")
        if self._window_start is None or at < self._window_start:
            return Frame(at)
        for frame in reversed(self._frames):
            if frame.at <= at:
                result = replace(frame, at=at,
                                 available=frame.available and _fresh(frame.snapshot, at))
                if frame.receiver_expires_at is not None and at > frame.receiver_expires_at:
                    result = replace(result, receiver=None, receiver_label="GPS fix stale")
                return result
        return Frame(at)

    def trails(self, at, seconds=HISTORY_SECONDS, addresses=None):
        """Return observed positions grouped into continuous segments by ICAO.

        Points are never extrapolated. Same-position reports produce no extra
        point. Decoder restarts, unavailable source periods and gaps longer
        than 15 seconds split the polyline, preventing misleading joins.
        """
        if not number(at) or not number(seconds) or seconds < 0:
            raise ValueError("Aircraft trail time and duration must be finite and non-negative")
        if self._window_start is None or at < self._window_start:
            return {}
        start = max(self._window_start, at - min(seconds, HISTORY_SECONDS))
        addresses = None if addresses is None else frozenset(addresses)
        frames = tuple(frame for frame in self._frames if frame.at <= at)
        if not frames:
            return {}
        # Moving a live cursor between source updates cannot add positions.
        # Cache the expensive grouping, then apply the exact moving boundary
        # below. The frames up to the cursor are a prefix of the deque, so
        # the deque version and the prefix length identify them.
        cache_key = (self._version, len(frames), addresses)
        if cache_key != self._trail_cache_key:
            self._trail_cache = self._build_trails(frames, addresses)
            self._trail_cache_key = cache_key
        result = {}
        for address, segments in self._trail_cache.items():
            clipped = []
            for segment in segments:
                # Points in a continuous segment have increasing timestamps.
                lo, hi = 0, len(segment)
                while lo < hi:
                    mid = (lo + hi) // 2
                    if segment[mid].at < start:
                        lo = mid + 1
                    else:
                        hi = mid
                if lo < len(segment):
                    clipped.append(segment[lo:])
            if clipped:
                result[address] = tuple(clipped)
        return result

    @staticmethod
    def _build_trails(frames, addresses):
        result = {}
        current = {}
        last_session = None
        last_source = None
        last_frame = None
        for frame in frames:
            snapshot = frame.snapshot
            if snapshot is None or not frame.available:
                current.clear()
                last_session = last_source = last_frame = None
                continue
            session = snapshot.decoder_started_at
            if (session != last_session
                    or last_source is not None and snapshot.source_time < last_source
                    or last_frame is not None and frame.at - last_frame > SOURCE_TTL):
                current.clear()
            last_session, last_source, last_frame = session, snapshot.source_time, frame.at
            elapsed = max(0.0, frame.at - snapshot.updated_at)
            present = {row.get("hex") for row in snapshot.aircraft}
            for address in current.keys() - present:
                # A complete source document no longer contains this track.
                # A later reappearance must not bridge the missing interval.
                del current[address]
            for row in snapshot.aircraft:
                address = row.get("hex")
                if addresses is not None and address not in addresses:
                    continue
                if not address or not valid_position(row.get("lat"), row.get("lon")):
                    current.pop(address, None)
                    continue
                seen, seen_pos = row.get("seen"), row.get("seen_pos")
                if (not number(seen) or not 0 <= seen + elapsed <= AIRCRAFT_TTL
                        or not number(seen_pos) or not 0 <= seen_pos + elapsed <= POSITION_TTL):
                    current.pop(address, None)
                    continue
                point = TrailPoint(snapshot.updated_at - seen_pos, row["lat"], row["lon"])
                segment = current.get(address)
                if segment:
                    previous = segment[-1]
                    delta = point.at - previous.at
                    if delta < -POSITION_TIME_SLOP or delta > TRAIL_GAP:
                        segment = None
                    elif (point.lat, point.lon) == (previous.lat, previous.lon):
                        # A fresh report at the same coordinates still proves
                        # continuity. Keep its latest observation time without
                        # adding stationary points. Rounded decoder ages can
                        # move a cached fix's timestamp slightly backwards;
                        # that is neither a new point nor a broken trail.
                        if point.at > previous.at:
                            segment[-1] = point
                        continue
                    elif point.at <= previous.at:
                        segment = None
                if segment is None:
                    segment = []
                    result.setdefault(address, []).append(segment)
                    current[address] = segment
                segment.append(point)
        return {address: tuple(tuple(segment) for segment in segments)
                for address, segments in result.items()}
