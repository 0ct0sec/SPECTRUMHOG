# SPDX-License-Identifier: GPL-3.0-or-later
"""The badge link as one part of a session, for the terminal.

Serving a Badger 2040 W takes three things that start and stop together:
the head that draws its pictures (badge_views), the server that sends them
(badge_server) and hog's own Wi-Fi network (badge_net). BadgeLink holds the
three for the application, so that the terminal can start and stop the
link, show how it is doing and change the badge's settings. It also keeps
those settings from one session to the next.
"""
from __future__ import annotations

import json
import textwrap
import threading
import time
from pathlib import Path

from . import badge_config, badge_proto as bp, theme
from .badge_views import badge_supply

LABEL_W = 10                        # the panel's label column, as in About
WEAK_DBM = -85                      # the link was lost at -87 to -97 dBm on the bench


def radios_in_use(engine, interface) -> frozenset:
    """The Wi-Fi interface a listen holds right now.

    An idle card is not here. hog's own network may use it until a scan,
    the Wi-Fi receiver or Bluetooth needs it, and then that listen names it.
    `interface` is the card's name, or empty when the session has none.
    """
    if not interface or engine is None:
        return frozenset()
    if getattr(engine, "_radio_held", False) or getattr(engine, "_survey_active", False):
        return frozenset({interface})
    state = getattr(engine, "state", None)
    profile = getattr(state, "profile", None)
    key = getattr(profile, "key", "")
    if key in ("ac1200", "mediatek"):
        return frozenset({interface})
    receivers = getattr(engine, "receivers", None)
    if receivers is not None and key:
        try:
            route = receivers.get(key)
        except (StopIteration, KeyError, AttributeError):
            route = None
        if getattr(route, "resource", "") == "ac1200":
            return frozenset({interface})
    for name in ("monitor_worker", "bluetooth_worker"):
        worker = getattr(engine, name, None)
        alive = getattr(worker, "is_alive", None)
        if callable(alive) and alive():
            return frozenset({interface})
    wifi = getattr(engine, "wifi_worker", None)
    if wifi is not None:
        if getattr(wifi, "radio", None) is not None:
            return frozenset({interface})
        done = getattr(wifi, "activity_done", None)
        if done is not None and not done.is_set():
            return frozenset({interface})
    return frozenset()


def settings_path() -> Path:
    """The per-user file; relative XDG_CONFIG_HOME values are not valid."""
    return badge_config.config_path("badge.json")


class BadgeLink:
    """Head, server and network of one badge link; passive until start()."""

    def __init__(self, engine, state, lock):
        self.engine, self.state, self.lock = engine, state, lock
        self.port = bp.PORT
        self.access_point = "auto"          # where hog's own network runs: auto, off or an interface
        self.exclude = lambda: ()           # the interfaces "auto" never takes: those hog listens with
        self.receiver = None                # callable: the receiver's (lat, lon) for the aircraft map
        self.settings_path = None           # where the badge's settings are kept; None keeps them for the session only
        self.head = self.server = self.network = None
        self._kept = {}                     # the settings a link started later begins with
        self._save_lock = threading.Lock()
        self._unsaved = ""                  # why the last change was not written
        self._network_note = ""             # why hog's own network was not asked for

    # ------------------------------------------------------------ lifecycle
    @property
    def running(self) -> bool:
        return self.server is not None

    def start(self):
        """Serve the badge. Raises OSError when the port cannot be listened on."""
        if self.server is not None:
            return
        from .badge_server import BadgeServer
        from .badge_views import BadgeHead
        head = BadgeHead(self.engine, self.state, self.lock, receiver=self.receiver)
        head.apply(self._load())
        try:
            server = BadgeServer(head, port=self.port, log=self.engine.log)
        except OSError:
            head.close()
            raise
        head.on_change = self._save
        self.head, self.server = head, server
        self.engine.log("Badge server listening on port %d" % server.port)
        self._start_network()
        server.start()

    def _start_network(self):
        self._network_note = ""
        from . import badge_net
        try:
            paired = badge_net.load()
        except badge_net.NetworkError as exc:
            self._network_note = str(exc)
            self.engine.log("Badge network: %s" % exc)
            return
        if paired is not None:
            self.server.paired_name = paired.ssid
        if self.access_point == "off":
            return
        if paired is None:
            self._network_note = "no badge is paired (tools/badger_install.py)"
            self.engine.log("Badge network not started: %s" % self._network_note)
            return
        self.network = badge_net.BadgeNetwork(paired, interface=self.access_point,
                                              exclude=self.exclude, log=self.engine.log)
        self.network.start()

    def stop(self):
        """End the link: the radio goes back to what it was doing, the port is free again."""
        network, server, head = self.network, self.server, self.head
        self.network = self.server = self.head = None
        if head is not None:
            self._kept = head.settings()
        if network is not None:
            network.close()
        if server is not None:
            server.close()                  # closes the head with it
            self.engine.log("Badge link stopped")

    close = stop

    # ------------------------------------------------------------- settings
    def _load(self) -> dict:
        if self.settings_path is not None:
            try:
                kept = json.loads(Path(self.settings_path).read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                kept = None
            if isinstance(kept, dict):
                self._kept = kept
        return self._kept

    def _save(self):
        """Keep the head's settings; called from whichever thread changed one."""
        with self._save_lock:
            head = self.head
            if head is None:
                return
            self._kept, self._unsaved = head.settings(), ""
            if self.settings_path is not None:
                try:
                    badge_config.write_json(Path(self.settings_path), self._kept)
                except OSError as exc:
                    self._unsaved = " (not saved: %s)" % (exc.strerror or exc)

    def next_interval(self) -> str:
        """Each of these changes one setting and returns what to say about it."""
        if self.head is None:
            return ""
        self.head.next_interval()
        return "Badge: a picture every %s%s" % (self.head.interval_text(), self._unsaved)

    def next_sleep(self) -> str:
        if self.head is None:
            return ""
        self.head.next_sleep()
        self.server.sleep_is_set()
        return "Badge: sleep between pictures %s" % self.head.sleep_text()

    def toggle_white(self) -> str:
        if self.head is None:
            return ""
        self.head.toggle_white()
        return "Badge: %s%s" % ("black on white" if self.head.invert else "white on black", self._unsaved)

    def refresh(self) -> str:
        if self.head is None:
            return ""
        self.head.full_refresh = True
        return "Badge: clean redraw with its next picture"

    # --------------------------------------------------------------- status
    def status(self) -> dict:
        """How the link is doing: what the panel, the header and About show."""
        server, head, network = self.server, self.head, self.network
        if server is None or head is None:
            from . import badge_net
            try:
                paired = badge_net.config_path().exists()
            except OSError:
                paired = False
            return {"running": False, "port": self.port, "paired": paired}
        if network is not None:
            net = dict(network.status)
        elif self.access_point == "off":
            net = {"state": "off"}
            if server.paired_name:
                net["ssid"] = server.paired_name
        else:
            net = {"state": "none", "reason": self._network_note}
        result = server.status()
        result.update(running=True, port=server.port, network=net, interval=head.interval_text(),
                      sleep=head.sleep_text(), white=head.invert)
        return result

    def readout(self):
        """The badge beside the terminal's own battery, every frame: (text, tone), or None while the link is off."""
        server = self.server
        return readout(dict(server.status(), running=True)) if server is not None else None

    def notices(self) -> list:
        """What the terminal has not yet said about the badge, oldest first."""
        server, found = self.server, []
        while server is not None and server.notices:
            try:
                found.append(server.notices.popleft())
            except IndexError:
                break
        return found


def battery_text(supply) -> tuple:
    """(words, low) about what feeds the badge; ("", False) when it does not say."""
    found = badge_supply(supply)
    if found is None:
        return "", False
    level, volts, low = found
    if volts is None:
        return "on USB power", False
    if level.endswith("V"):
        return "%.2f V, no lithium cell%s" % (volts, "; nearly empty" if low else ""), low
    return "%s (%.2f V)%s" % (level, volts, ", low" if low else ""), low


def readout(status):
    """The badge beside the terminal's own battery: (text, tone) or None while the link is off.

    The tone is "ok", "low" (a battery to change or charge), "idle" (asleep,
    as it was told to be) or "off" (no badge is there).
    """
    if not status.get("running"):
        return None
    state = status.get("state")
    if state == "connected":
        found = badge_supply(status.get("supply"))
        if found is None:
            return "BADGE on", "ok"
        return "BADGE %s" % found[0], "low" if found[2] else "ok"
    if state == "asleep" and not status.get("late"):
        return "BADGE asleep", "idle"
    return "BADGE --", "off"


def _duration(seconds) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return "%d s" % seconds
    if seconds < 90 * 60:
        return "%d min" % round(seconds / 60)
    return "%.1f h" % (seconds / 3600)


def link_text(status, clock=time.time) -> str:
    """One clause on how the link is doing."""
    state = status.get("state")
    over = {"own": " over hog's own network", "shared": " over a shared network"}.get(status.get("net"), "")
    if state == "connected":
        return "connected for %s%s" % (_duration(status.get("for_s", 0)), over)
    if state == "asleep":
        wake_in = status.get("wake_in")
        if wake_in is None:
            return "asleep between pictures"
        if status.get("late"):
            return "asleep, and %s late: out of reach, out of battery or switched off" % _duration(-wake_in)
        return "asleep, back at %s" % time.strftime("%H:%M:%S", time.localtime(clock() + wake_in))
    if status.get("app"):
        return "lost %s ago; waiting for the badge on port %d" % (_duration(status.get("for_s", 0)), status["port"])
    return "waiting for the badge on port %d" % status["port"]


def network_text(net) -> str:
    """One clause on hog's own network."""
    state = net.get("state")
    if state == "up":
        return "%s on %s, channel %s" % (net.get("ssid", "?"), net.get("interface", "?"), net.get("channel", "?"))
    if state == "off":
        if net.get("ssid"):
            return "shared Wi-Fi, paired name %s (--badge-ap off)" % net["ssid"]
        return "none of hog's own (--badge-ap off): the badge comes over a shared network"
    if state == "none":
        return "not started: %s" % (net.get("reason") or "unknown")
    reason = net.get("reason", "")
    return ("%s not on the air: %s" % (net.get("ssid", "?"), reason) if reason else
            "%s starts when a radio has stayed free for a few seconds" % net.get("ssid", "?"))


def summary(status) -> str:
    """The link in a few words, for About: the panel has the rest."""
    if not status.get("running"):
        return "link off"
    state = status.get("state")
    if state == "connected":
        return "connected%s" % {"own": " over hog's own network", "shared": " over a shared network"}.get(
            status.get("net"), "")
    if state == "asleep":
        return "asleep between pictures%s" % (", and late" if status.get("late") else "")
    return "no badge connected"


def lines(status, width, clock=time.time) -> list:
    """The terminal's panel about the badge: rows of text or (text, colour)."""
    width = max(24, width)

    def rows(label, text, colour=None):
        parts = textwrap.wrap(text, width - LABEL_W) or [""]
        made = ["%-*s%s" % (LABEL_W, label if index == 0 else "", part) for index, part in enumerate(parts)]
        return [(line, colour) for line in made] if colour is not None else made

    if not status.get("running"):
        result = [("The badge link is off.", theme.OVERLAY_TITLE), ""]
        result += textwrap.wrap(
            "b starts it: hog then listens for the badge on port %d and puts its own Wi-Fi network on the air "
            "when a radio is free. Started with --badge, hog begins with the link on." % status.get("port", bp.PORT),
            width)
        if not status.get("paired"):
            result += [""] + [(line, theme.WARN) for line in textwrap.wrap(
                "No badge is paired with this uConsole: connect one by USB and run tools/badger_install.py --run.",
                width)]
        return result
    state = status.get("state")
    colour = (theme.LIME if state == "connected" else theme.WARN if state == "waiting" or status.get("late")
              else theme.CYAN)
    result = rows("Link", link_text(status, clock), colour)
    if status.get("app"):
        result += rows("Badge", "%s, app %s, MicroPython %s" % (
            status.get("peer", "?"), status["app"], status.get("fw", "?")))
    if state == "connected":
        rssi = status.get("rssi")
        if rssi:
            result += rows("Signal", "%d dBm%s" % (rssi, ", weak" if rssi <= WEAK_DBM else ""),
                           theme.WARN if rssi <= WEAK_DBM else None)
    battery, low = battery_text(status.get("supply"))
    if battery:
        result += rows("Battery", battery, theme.WARN if low else None)
    if status.get("shown"):
        keys = status.get("keys", 0)
        result += rows("Pictures", "%d shown, the last in %.1f s%s" % (
            status["shown"], status.get("shown_ms", 0) / 1000,
            "; %d button event%s" % (keys, "" if keys == 1 else "s") if keys else ""))
    net = status.get("network", {})
    result += rows("Network", network_text(net), theme.WARN if net.get("state") == "none" or net.get("reason")
                   else None)
    result += [""]
    result += rows("Picture", "every %s (p)" % status.get("interval", "?"))
    result += rows("Sleep", "%s between pictures (s)" % status.get("sleep", "?"))
    result += rows("Display", "%s (w); r redraws it cleanly" % (
        "black on white" if status.get("white") else "white on black"))
    return result
