# SPDX-License-Identifier: GPL-3.0-or-later
"""Serve a Badger 2040 W over Wi-Fi: pictures out, button presses in.

One thread beside the engine. It answers the badge's broadcast, accepts its
TCP connection, and sends the picture badge_views draws: when the picture
changed and the interval has passed, or promptly after a button or a
control change at the terminal. A picture is sent only after the previous
one was reported shown, so a slow display or a weak link delays the badge's
picture and nothing else: the engine and the terminal never wait for a badge.
"""
from __future__ import annotations

import collections
import select
import socket
import struct
import threading
import time

import numpy as np

from . import badge_canvas, badge_proto as bp
from .badge_views import SLEEPS

IDLE_PING_S = 5.0                   # say something this often, so the badge knows the link is up
HELLO_TIMEOUT_S = 8.0               # time from accepting a socket to receiving a complete greeting
SILENCE_S = 30.0                    # a badge that says nothing for this long is gone
SHOWN_TIMEOUT_S = 40.0              # ... and so is one that never reports a picture shown
KEY_SETTLE_S = 0.3                  # after the engine applied a button's command: time for new data
KEY_WAIT_S = 1.5                    # longest wait for the engine before answering a button anyway
FULL_EVERY_S = 300.0                # fast updates leave ghosts: clear them this often
FULL_EVERY_FRAMES = 120
IDLE_BEFORE_SLEEP_S = 60            # a badge allowed to sleep waits this long after its last button
SETTLE_S = 1.2                      # a button's quick picture is redrawn cleanly this long after the last one
SUPPLY_JUMP = 5                     # a battery reading this many steps (0.1 V) higher is another or a charged battery
AWAKE_S = 30.0                      # a connection this long had someone at the badge; a wake for one picture is shorter
OVERDUE_S = 45.0                    # a sleeping badge this late was not heard at its wake: starting and joining take 5 to 20 s


def steady_supply(before, now):
    """The supply reading to show after `before`.

    A battery's voltage is read to a few hundredths of a volt and wanders
    by more, and a number that wanders redraws the picture. While a battery
    feeds the badge its level only falls, so the lowest reading stands.
    """
    if type(now) is not int or not 0 <= now <= bp.SUPPLY_UNKNOWN:
        return before
    if now == bp.SUPPLY_UNKNOWN and before is not None:
        return before                               # one reading that failed
    if now >= bp.SUPPLY_USB or type(before) is not int or before >= bp.SUPPLY_USB:
        return now
    return now if now < before or now >= before + SUPPLY_JUMP else before


class _Badge:
    """One connected badge."""

    def __init__(self, sock, peer):
        self.sock, self.peer = sock, peer
        self.reader = bp.Reader()
        self.hello = None
        self.uid = ""
        self.width, self.height = badge_canvas.WIDTH, badge_canvas.HEIGHT
        self.compress = False
        self.sequence = 0
        self.awaiting = None                # (sequence, picture, sent at) of the frame not yet shown
        self.shown = None                   # the picture the badge shows
        self.last_frame = 0.0               # when a picture was last sent or found unchanged
        self.last_full = None              # no picture sent or restored yet
        self.since_full = 0
        self.key_at = None                  # a button waits for its picture since then
        self.controls = None                # session controls represented by the last picture
        self.control_at = None              # host-side changes wait for a short settling period
        self.settle_at = None               # when to redraw a quick picture without its ghosts
        self.last_rx = self.last_tx = time.monotonic()
        self.hello_deadline = self.last_rx + HELLO_TIMEOUT_S
        self.policy = None                  # the sleep policy the badge was last told
        self.refused = False                # whether it has said of a picture that it cannot show it


class BadgeServer(threading.Thread):
    def __init__(self, head, *, port: int = bp.PORT, host: str = "", log=None):
        super().__init__(daemon=True, name="hog-badge")
        self.head = head
        self.log = log or (lambda message: None)
        self.paired_name = ""               # the public SSID from USB pairing, also used on shared Wi-Fi
        self._stop_event = threading.Event()
        self._badge = None
        self._pending = None                # one incoming connection still to greet us
        self._remembered = {}               # badge id -> (the picture it was left showing, fast updates since a full one)
        self._greeted = False               # whether a badge has connected to this session yet
        # For the terminal: how the link is doing, and what is worth a notice
        # there (oldest first). The log has every event; these are the few
        # that someone looking at the other screen should not miss.
        self.notices = collections.deque(maxlen=8)
        self._state, self._since = "waiting", time.monotonic()      # waiting, connected or asleep
        self._wake_at = None                # when a sleeping badge is due back (monotonic)
        self._late_said = False
        self._listen = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._listen.bind((host, port))
            self._listen.listen(1)
            self.port = self._listen.getsockname()[1]
            # Discovery answers on the link's own port number, so a server
            # on a port of its choosing (a test) is found the same way.
            self._udp.bind((host, self.port))
        except OSError:
            self._listen.close()
            self._udp.close()
            raise
        self._listen.setblocking(False)
        self._udp.setblocking(False)

    # ------------------------------------------------------------ lifecycle
    def close(self):
        self._stop_event.set()
        if self.is_alive():
            self.join(timeout=2.0)
        self._drop(self._pending, "server closed")
        self._drop(self._badge, "server closed")
        for sock in (self._listen, self._udp):
            try:
                sock.close()
            except OSError:
                pass
        self.head.close()

    def run(self):
        while not self._stop_event.is_set():
            try:
                self._step()
            except Exception as exc:  # noqa: BLE001 - a badge fault must not end the session's server
                self.log("Badge: %s" % exc)
                self._drop(self._badge, "")
                time.sleep(0.2)

    @property
    def connected(self) -> bool:
        badge = self._badge
        return badge is not None and badge.hello is not None

    def status(self) -> dict:
        """How the link is doing, for the terminal: a copy, safe to read from its thread.

        `state` is "connected", "asleep" (the badge said goodbye for
        `wake_in` seconds; `late` when it has not come back) or "waiting"
        (no badge). The other fields are what the badge last reported.
        """
        now = time.monotonic()
        state, wake_at = self._state, self._wake_at
        return dict(self.head.link, state=state, for_s=now - self._since,
                    wake_in=wake_at - now if state == "asleep" and wake_at is not None else None,
                    late=state == "asleep" and wake_at is not None and now > wake_at + OVERDUE_S)

    def sleep_is_set(self):
        """The session's sleep setting was chosen here: a badge's kept one no longer replaces it."""
        self._greeted = True

    def _enter(self, state, wake_at=None):
        self._state, self._since, self._wake_at, self._late_said = state, time.monotonic(), wake_at, False

    def last_picture(self):
        """The picture the badge last reported shown, or None; for bench checks."""
        badge = self._badge
        if badge is not None and badge.shown is not None:
            return badge.shown
        kept = list(self._remembered.values())
        return kept[-1][0] if kept else None

    # ----------------------------------------------------------------- loop
    def _step(self):
        clients = [client for client in (self._badge, self._pending) if client is not None]
        watched = [self._listen, self._udp] + [client.sock for client in clients]
        readable, _, _ = select.select(watched, [], [], 0.05)
        if self._udp in readable:
            self._discovery()
        for client in clients:
            if client is self._pending and time.monotonic() >= client.hello_deadline:
                self._drop(client, "greeting timed out")
            elif client.sock in readable:
                self._receive(client)
        if self._listen in readable:
            self._accept()
        badge = self._badge
        if badge is not None and badge.hello is not None:
            self._serve(badge, time.monotonic())
        elif (self._state == "asleep" and not self._late_said and self._wake_at is not None
              and time.monotonic() > self._wake_at + OVERDUE_S):
            # Out of reach, out of battery, or switched off by hand: the
            # terminal should not go on saying that it sleeps.
            self._late_said = True
            self.log("Badge did not come back from its sleep")
            self.notices.append("Badge did not come back from its sleep")

    def _discovery(self):
        try:
            data, peer = self._udp.recvfrom(64)
        except OSError:
            return
        port = struct.pack("<H", self.port)
        name = self.paired_name.encode()
        if name and data == bp.PAIRED_DISCOVER + name:
            reply = bp.PAIRED_ANNOUNCE + port + name
        elif data.startswith(bp.DISCOVER):
            reply = bp.ANNOUNCE + port
        else:
            return
        try:
            self._udp.sendto(reply, peer)
        except OSError:
            pass

    def _accept(self):
        try:
            sock, peer = self._listen.accept()
        except OSError:
            return
        try:
            sock.setblocking(False)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            sock.close()
            return
        # A badge coming back can greet us while the old link still serves
        # pictures and buttons. A TCP connection alone cannot replace it.
        self._drop(self._pending, "")
        self._pending = _Badge(sock, peer)

    def _drop(self, badge, reason, sleep=None):
        """End the connection. `sleep` is the minutes a badge said it will be away."""
        if badge is None:
            return
        if badge is self._pending:
            self._pending = None
            badge.sock.close()
            return
        if badge is not self._badge:
            return
        self._badge = None
        if self._state == "connected":
            lasted = time.monotonic() - self._since
            if sleep is not None:
                self._enter("asleep", time.monotonic() + 60.0 * sleep if sleep else None)
                if lasted >= AWAKE_S and sleep:     # not after every wake for one picture
                    self.notices.append("Badge asleep, back in %d min" % sleep)
            else:
                self._enter("waiting")
                if reason and reason != "server closed":
                    self.notices.append("Badge link lost: %s" % reason)
        if badge.uid and badge.awaiting is not None and badge.awaiting[1] is not None:
            # A picture was on its way: the display holds it or the one
            # before, and nobody knows which. The badge's next one is whole.
            self._remembered.pop(badge.uid, None)
        elif badge.uid and badge.shown is not None:
            self._remembered[badge.uid] = (badge.shown, badge.since_full)
        # Said before the connection closes: the close is what tells a badge
        # going to sleep that it was heard.
        if reason and badge.hello is not None:
            self.log("Badge %s: %s" % (badge.peer[0], reason))
        try:
            badge.sock.close()
        except OSError:
            pass

    def _send(self, badge, data) -> bool:
        """Write a whole message. The badge reads promptly or is dropped: hog does not wait."""
        deadline = time.monotonic() + 2.0
        view = memoryview(data)
        while view:
            try:
                sent = badge.sock.send(view)
            except (BlockingIOError, InterruptedError):
                if time.monotonic() > deadline:
                    self._drop(badge, "link too slow")
                    return False
                select.select([], [badge.sock], [], 0.1)
                continue
            except OSError as exc:
                self._drop(badge, "connection lost (%s)" % (exc.strerror or exc))
                return False
            if not sent:
                self._drop(badge, "disconnected")
                return False
            view = view[sent:]
        badge.last_tx = time.monotonic()
        return True

    # -------------------------------------------------------------- receive
    def _receive(self, badge):
        try:
            data = badge.sock.recv(4096)
        except (BlockingIOError, InterruptedError):
            return
        except OSError as exc:
            self._drop(badge, "connection lost (%s)" % (exc.strerror or exc))
            return
        if not data:
            self._drop(badge, "disconnected")
            return
        badge.last_rx = time.monotonic()
        try:
            for kind, _flags, payload in badge.reader.feed(data):
                self._message(badge, kind, payload)
                if self._badge is not badge:
                    return
        except bp.ProtocolError as exc:
            self._drop(badge, "protocol error: %s" % exc)
        except Exception as exc:  # noqa: BLE001 - isolate a client's message handling to its own connection
            self.log("Badge: %s" % exc)
            self._drop(badge, "")

    def _message(self, badge, kind, payload):
        now = time.monotonic()
        if kind == bp.HELLO:
            hello = bp.json_payload(payload)
            if hello.get("proto") != bp.VERSION or hello.get("format") != badge_canvas.FORMAT:
                raise bp.ProtocolError("speaks protocol %r, picture format %r"
                                       % (hello.get("proto"), hello.get("format")))
            if (hello.get("w"), hello.get("h")) != (badge_canvas.WIDTH, badge_canvas.HEIGHT):
                raise bp.ProtocolError("has a %sx%s screen" % (hello.get("w"), hello.get("h")))
            if "pair" in hello and (not self.paired_name or hello["pair"] != self.paired_name):
                raise bp.ProtocolError("greeting for a different uConsole")
            first = badge.hello is None
            badge.policy = self._policy()
            kept_sleep = hello.get("sleep")
            if (not self._greeted and not self.head.sleep_min
                    and type(kept_sleep) is int and kept_sleep in SLEEPS):
                badge.policy["sleep"] = kept_sleep
            welcome = dict(badge.policy, proto=bp.VERSION, name=socket.gethostname()[:32])
            if "pair" in hello:
                welcome["pair"] = self.paired_name
            if not self._send(badge, bp.json_message(bp.WELCOME, welcome)):
                return
            if first:
                self._drop(self._badge, "")
                self._badge, self._pending = badge, None
            badge.hello = hello
            badge.uid = str(hello.get("uid", ""))[:64]
            badge.compress = bool(hello.get("z"))
            # A badge that slept, or lost the link for a moment, kept its
            # picture, ghosts and all; any other start (also a wake that says
            # "lost": its display holds the app's words) shows the app's own
            # screen and begins with a full update.
            kept = self._remembered.get(badge.uid) if hello.get("wake") == "rtc" or hello.get("keeps") else None
            if kept is not None:
                badge.shown, badge.since_full = kept
                badge.last_full = now
            self.head.link.update(app=str(hello.get("app", "?"))[:16], fw=str(hello.get("fw", "?"))[:24],
                                  peer=badge.peer[0], rssi=0,
                                  net=hello.get("net") if hello.get("net") in ("own", "shared") else "",
                                  # An app that does not say what feeds it is not the one that said so before.
                                  supply=steady_supply(self.head.link.get("supply"), hello.get("batt"))
                                  if "batt" in hello else None)
            if not self._greeted:
                # "Sleep between pictures" is the badge's setting and the badge
                # keeps it: a session that has not been told otherwise takes it
                # over, instead of switching a battery-powered badge's sleep off.
                self._greeted = True
                self.head.sleep_min = badge.policy["sleep"]
            if first:
                self.log("Badge %s connected (app %s)" % (badge.peer[0], self.head.link["app"]))
                # A badge back from the sleep it announced is no news; one
                # that is new, was lost or was given up on is.
                expected = self._state == "asleep" and not self._late_said
                self._enter("connected")
                if not expected:
                    self.notices.append("Badge connected%s" % {
                        "own": " over hog's own network", "shared": " over a shared network"}.get(
                            self.head.link.get("net"), ""))
        elif badge.hello is None:
            raise bp.ProtocolError("message before HELLO")
        elif kind == bp.SHOWN:
            sequence, milliseconds, supply, rssi, status = bp.parse_shown(payload)
            if badge.awaiting is not None and badge.awaiting[0] == sequence:
                picture, badge.awaiting = badge.awaiting[1], None
                self.head.link.update(rssi=rssi, supply=steady_supply(self.head.link.get("supply"), supply))
                if status != bp.SHOWN_OK:
                    if not badge.refused:
                        badge.refused = True
                        self.log("Badge %s cannot show hog's pictures" % badge.peer[0])
                elif picture is not None:           # not the answer to "keep the picture you show"
                    badge.shown = picture
                    self.head.link.update(shown=self.head.link.get("shown", 0) + 1, shown_ms=milliseconds)
        elif kind == bp.KEY:
            button, key_kind, count = bp.parse_key(payload)
            self.head.link.update(keys=self.head.link.get("keys", 0) + 1)
            self.head.key(button, key_kind, count)
            if badge.key_at is None:
                badge.key_at = now
        elif kind == bp.PING:
            self._send(badge, bp.message(bp.PONG))
        elif kind == bp.BYE:
            fields = bp.json_payload(payload)
            minutes = fields.get("sleep")
            self._drop(badge, "asleep for %s min" % fields.get("sleep", "?"),
                       sleep=minutes if type(minutes) is int and 0 < minutes <= 24 * 60 else 0)
        elif kind == bp.PONG:
            if len(payload) == 1:                   # what feeds the badge, while its picture stays up
                self.head.link.update(supply=steady_supply(self.head.link.get("supply"), payload[0]))
        # Unknown types only prove the badge is there.

    # ---------------------------------------------------------------- serve
    def _policy(self) -> dict:
        return {"sleep": int(self.head.sleep_min), "idle": IDLE_BEFORE_SLEEP_S}

    def _serve(self, badge, now):
        if now - badge.last_rx > SILENCE_S:
            self._drop(badge, "silent")
            return
        policy = self._policy()
        if policy != badge.policy:
            badge.policy = policy
            if not self._send(badge, bp.json_message(bp.CONFIG, policy)):
                return
        controls = self.head.control_state()
        if badge.controls is not None and controls != badge.controls:
            if badge.control_at is None:
                badge.control_at = now
        else:
            badge.control_at = None
        if badge.awaiting is not None:
            if now - badge.awaiting[2] > SHOWN_TIMEOUT_S:
                self._drop(badge, "did not show a picture")
            return
        urgent = False
        if badge.key_at is not None:
            pending = self.head.pending
            applied = pending is None or pending.is_set()
            if (applied and now - badge.key_at >= KEY_SETTLE_S) or now - badge.key_at >= KEY_WAIT_S:
                urgent = True
        first = badge.last_frame == 0.0
        settle = badge.settle_at is not None and now >= badge.settle_at
        changed = badge.control_at is not None and now - badge.control_at >= KEY_SETTLE_S
        if not (urgent or changed or first or settle or self.head.full_refresh
                or now - badge.last_frame >= self.head.interval_s):
            if now - badge.last_tx > IDLE_PING_S:
                self._send(badge, bp.message(bp.PING))
            return
        if urgent:
            badge.key_at = None
        # A change made at the terminal reaches the other head without
        # waiting for its next timed picture. While the display is busy,
        # changes collapse into the newest state, just like button input.
        badge.controls, badge.control_at = controls, None
        picture = self.head.frame(now)
        badge.last_frame = now
        # Ghosts come from fast updates: a picture that has not changed since
        # the last full update has none to clear, however long ago that was.
        full = (badge.last_full is None or self.head.full_refresh or badge.since_full >= FULL_EVERY_FRAMES
                or (badge.since_full > 0 and now - badge.last_full >= FULL_EVERY_S))
        self.head.full_refresh = False
        badge.sequence = (badge.sequence + 1) & 0xFFFF
        if not full and not settle and badge.shown is not None and np.array_equal(picture, badge.shown):
            if first:
                # A badge that woke for a picture is told there is none, so it can sleep again.
                self._send(badge, bp.unchanged_message(badge.sequence, badge.width, badge.height))
                badge.awaiting = (badge.sequence, None, now)
            elif now - badge.last_tx > IDLE_PING_S:
                self._send(badge, bp.message(bp.PING))
            return
        # A button's picture is the quickest update the panel has. It leaves
        # ghosts of what it replaced, so when the buttons rest the same
        # picture is drawn once more with the ordinary update.
        mode = bp.FULL if full else bp.TURBO if urgent else bp.FAST
        badge.settle_at = now + SETTLE_S if mode == bp.TURBO else None
        if full:
            badge.since_full, badge.last_full = 0, now
        else:
            badge.since_full += 1
        if self._send(badge, bp.frame_message(badge.sequence, badge_canvas.pack(picture), badge.width, badge.height,
                                              mode=mode, compress=badge.compress)):
            badge.awaiting = (badge.sequence, picture, now)
