# SPDX-License-Identifier: GPL-3.0-or-later
"""hog's own Wi-Fi network for the badge.

The badge link needs no access point of anyone else's. hog starts one on a
Wi-Fi radio of the uConsole, through NetworkManager, and the badge joins it
with the name, the password and the addresses the installer gave it over
USB. The network holds two fixed addresses and nothing else: no address
service, no route to anywhere, nothing to search for.

The access point belongs to the hog process. NetworkManager is asked to end
it when the process that asked is gone, however it went, so a radio is
never left behind as an access point.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

NAME = "hog-badge"                  # the connection's name in NetworkManager
HOST, BADGE, PREFIX = "10.72.79.1", "10.72.79.2", 24
CHANNELS = (1, 6, 11)               # 2.4 GHz channels every country allows, clear of each other
FREE_FOR_S = 6.0                    # a radio is taken only after being without a network this long
WATCH_S = 3.0                       # how often the network is looked after
RETRY_S = 30.0                      # a radio that refused to be an access point is asked again after this
START_TIMEOUT_S = 20.0
CALL_TIMEOUT_S = 10.0
_INTERFACE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,14}\Z")
_PASSWORD_LETTERS = "abcdefghijkmnpqrstuvwxyz23456789"      # none that read alike, none that need quoting

# NetworkManager's numbers
_WIFI = 2                                                   # NM_DEVICE_TYPE_WIFI
_UNMANAGED, _UNAVAILABLE, _DISCONNECTED = 10, 20, 30        # NM_DEVICE_STATE_*
_CAN_AP, _BANDS_KNOWN, _BAND_24 = 0x40, 0x100, 0x200        # NM_WIFI_DEVICE_CAP_*
_ACTIVATING, _ACTIVATED = 1, 2                              # NM_ACTIVE_CONNECTION_STATE_*


class NetworkError(Exception):
    """The network cannot be started or kept; the text says why."""


@dataclass(frozen=True)
class Network:
    """What hog and a paired badge both know about the network."""
    ssid: str
    psk: str
    host: str = HOST                # hog's address, where the badge connects
    badge: str = BADGE              # the badge's own
    prefix: int = PREFIX

    @property
    def netmask(self) -> str:
        return str(ipaddress.ip_network("%s/%d" % (self.host, self.prefix), strict=False).netmask)


def config_path() -> Path:
    """The per-user file; relative XDG_CONFIG_HOME values are not valid."""
    configured = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(configured) if configured and Path(configured).is_absolute() else Path.home() / ".config"
    return base / "spectrumhog" / "badge-network.json"


def _checked(fields) -> Network:
    if not isinstance(fields, dict):
        raise ValueError("not a JSON object")
    ssid, psk = fields.get("ssid"), fields.get("psk")
    if not isinstance(ssid, str) or not 1 <= len(ssid.encode("utf-8")) <= 32 or not ssid.isprintable():
        raise ValueError("ssid must be 1 to 32 bytes of printable text")
    if not isinstance(psk, str) or not 8 <= len(psk) <= 63 or not psk.isascii() or not psk.isprintable():
        raise ValueError("psk must be 8 to 63 printable ASCII characters")
    prefix = fields.get("prefix", PREFIX)
    if type(prefix) is not int or not 16 <= prefix <= 30:
        raise ValueError("prefix must be 16 to 30")
    try:
        host = ipaddress.IPv4Address(fields.get("host", HOST))
        badge = ipaddress.IPv4Address(fields.get("badge", BADGE))
    except (ValueError, TypeError):
        raise ValueError("host and badge must be IPv4 addresses") from None
    network = ipaddress.ip_network("%s/%d" % (host, prefix), strict=False)
    if host == badge or badge not in network or not network.is_private \
            or {host, badge} & {network.network_address, network.broadcast_address}:
        raise ValueError("host and badge must be two addresses of one private network")
    return Network(ssid, psk, str(host), str(badge), prefix)


def load(path=None) -> Network | None:
    """The network a badge was paired with, or None when none was."""
    path = Path(path or config_path())
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise NetworkError("%s: %s" % (path, exc.strerror or exc)) from None
    try:
        return _checked(json.loads(text))
    except ValueError as exc:
        raise NetworkError("%s: %s" % (path, exc)) from None


def create(path=None) -> Network:
    """A new network with a name and a password of its own, kept for the owner alone."""
    path = Path(path or config_path())
    network = Network("hog-" + secrets.token_hex(2),
                      "".join(secrets.choice(_PASSWORD_LETTERS) for _ in range(20)))
    text = json.dumps({"ssid": network.ssid, "psk": network.psk, "host": network.host,
                       "badge": network.badge, "prefix": network.prefix}, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".new")
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(text)
    os.chmod(partial, 0o600)                                # also when the file was there before
    os.replace(partial, path)
    return network


def ensure(path=None) -> tuple[Network, bool]:
    """The network, made now if there was none; and whether it was made now."""
    network = load(path)
    return (network, False) if network is not None else (create(path), True)


def interface_argument(text: str) -> str:
    """auto, off or a network interface's name."""
    if text in ("auto", "off") or _INTERFACE.fullmatch(text):
        return text
    raise ValueError("takes auto, off or a Wi-Fi interface such as wlan0")


def quietest(heard) -> int:
    """The channel with the least on and beside it; `heard` is (channel, strength 0-100) of other networks."""
    def load_of(channel):
        return sum(strength for other, strength in heard if abs(other - channel) <= 2)
    return min(CHANNELS, key=load_of)


@dataclass(frozen=True)
class Radio:
    """A Wi-Fi interface as NetworkManager describes it."""
    name: str
    path: str
    state: int
    can_ap: bool = True
    has_24: bool = True
    connection: str = ""            # the name of the network it is on
    profile: str = ""               # ... and that network's saved profile, to go back to

    @property
    def problem(self) -> str:
        """Why this radio cannot carry the network, or ""."""
        if not self.can_ap:
            return "cannot be an access point"
        if not self.has_24:
            return "has no 2.4 GHz band, the only one the badge has"
        if self.state <= _UNMANAGED:
            return "is not managed by NetworkManager"
        if self.state == _UNAVAILABLE:
            return "is switched off"
        return ""

    @property
    def free(self) -> bool:
        return self.state == _DISCONNECTED


class Manager:
    """The NetworkManager calls the network needs, over D-Bus."""
    NM = "org.freedesktop.NetworkManager"

    def __init__(self):
        try:
            import dbus
        except ImportError:
            raise NetworkError("needs python3-dbus (sudo apt install python3-dbus)") from None
        self._dbus = dbus
        try:
            # A connection of this object's own: NetworkManager ends the
            # access point when this connection closes.
            self._bus = dbus.SystemBus(private=True)
            self._nm = self._interface("/org/freedesktop/NetworkManager", self.NM)
            self._nm.GetDevices(timeout=CALL_TIMEOUT_S)
        except dbus.DBusException as exc:
            raise NetworkError("NetworkManager does not answer (%s)" % _reason(exc)) from None

    def _interface(self, path, name):
        return self._dbus.Interface(self._bus.get_object(self.NM, path), name)

    def _all(self, path, name) -> dict:
        return self._interface(path, "org.freedesktop.DBus.Properties").GetAll(name, timeout=CALL_TIMEOUT_S)

    def radios(self) -> list[Radio]:
        dbus = self._dbus
        found = []
        try:
            for path in self._nm.GetDevices(timeout=CALL_TIMEOUT_S):
                device = self._all(path, self.NM + ".Device")
                if int(device.get("DeviceType", 0)) != _WIFI:
                    continue
                capabilities = int(self._all(path, self.NM + ".Device.Wireless").get("WirelessCapabilities", 0))
                connection = profile = ""
                active = str(device.get("ActiveConnection", "/"))
                if active != "/":
                    try:
                        fields = self._all(active, self.NM + ".Connection.Active")
                        connection, profile = str(fields.get("Id", "")), str(fields.get("Connection", ""))
                    except dbus.DBusException:
                        pass                                # it ended between the two questions
                found.append(Radio(str(device.get("Interface", "")), str(path), int(device.get("State", 0)),
                                   bool(capabilities & _CAN_AP),
                                   not capabilities & _BANDS_KNOWN or bool(capabilities & _BAND_24),
                                   connection, profile))
        except dbus.DBusException as exc:
            raise NetworkError("NetworkManager: %s" % _reason(exc)) from None
        return found

    def heard(self, radio: Radio) -> list[tuple[int, int]]:
        """(channel, strength) of the 2.4 GHz networks the radio last heard."""
        dbus = self._dbus
        result = []
        try:
            wireless = self._interface(radio.path, self.NM + ".Device.Wireless")
            for path in wireless.GetAllAccessPoints(timeout=CALL_TIMEOUT_S):
                try:
                    point = self._all(path, self.NM + ".AccessPoint")
                except dbus.DBusException:
                    continue
                mhz = int(point.get("Frequency", 0))
                if 2412 <= mhz <= 2472:
                    result.append(((mhz - 2407) // 5, int(point.get("Strength", 0))))
        except dbus.DBusException:
            pass                                            # no list: any channel will do
        return result

    def start(self, radio: Radio, network: Network, channel: int) -> str:
        dbus = self._dbus
        words = lambda *values: dbus.Array(values, signature="s")  # noqa: E731
        address = dbus.Dictionary({"address": network.host, "prefix": dbus.UInt32(network.prefix)}, signature="sv")
        settings = {
            "connection": {"id": NAME, "type": "802-11-wireless", "autoconnect": False,
                           "interface-name": radio.name},
            "802-11-wireless": {"ssid": dbus.ByteArray(network.ssid.encode("utf-8")), "mode": "ap",
                                "band": "bg", "channel": dbus.UInt32(channel)},
            # WPA2 with AES only, and no protected management frames to
            # negotiate: what the badge's radio is sure to speak.
            "802-11-wireless-security": {"key-mgmt": "wpa-psk", "proto": words("rsn"), "pairwise": words("ccmp"),
                                         "group": words("ccmp"), "pmf": dbus.Int32(1), "psk": network.psk},
            # One fixed address and nothing shared: no address service, no
            # forwarding, and never the uConsole's way out.
            "ipv4": {"method": "manual", "never-default": True,
                     "address-data": dbus.Array([address], signature="a{sv}")},
            "ipv6": {"method": "disabled"},
        }
        try:
            # Kept in memory only, and bound to this D-Bus connection: when
            # hog is gone, so are the access point and its profile.
            _profile, active, _result = self._nm.AddAndActivateConnection2(
                settings, dbus.ObjectPath(radio.path), dbus.ObjectPath("/"),
                {"persist": "volatile", "bind-activation": "dbus-client"}, timeout=CALL_TIMEOUT_S)
        except dbus.DBusException as exc:
            raise NetworkError("%s: %s" % (radio.name, _reason(exc))) from None
        return str(active)

    def state(self, active: str) -> int | None:
        """The access point's state as NetworkManager numbers it; None when it is no more."""
        try:
            return int(self._all(active, self.NM + ".Connection.Active").get("State", 0))
        except self._dbus.DBusException:
            return None

    def stop(self, active: str) -> None:
        try:
            self._nm.DeactivateConnection(self._dbus.ObjectPath(active), timeout=CALL_TIMEOUT_S)
        except self._dbus.DBusException:
            pass                                            # ended already

    def rejoin(self, radio: Radio) -> None:
        """Put the radio back on the network it was taken from."""
        try:
            self._nm.ActivateConnection(self._dbus.ObjectPath(radio.profile), self._dbus.ObjectPath(radio.path),
                                        self._dbus.ObjectPath("/"), timeout=CALL_TIMEOUT_S)
        except self._dbus.DBusException:
            pass                                            # NetworkManager connects by itself when it can

    def close(self) -> None:
        try:
            self._bus.close()
        except Exception:  # noqa: BLE001
            pass


def _reason(exc) -> str:
    try:
        text = exc.get_dbus_message() or exc.get_dbus_name()
    except Exception:  # noqa: BLE001
        text = str(exc)
    return " ".join(str(text).split())[:160]


class BadgeNetwork(threading.Thread):
    """Keep hog's network on the air for as long as the session lasts.

    `interface` is a radio's name, which is then taken from whatever network
    it is on and put back at the end, or "auto": the first radio that has
    been without a network for a few seconds, never one in `exclude`. With
    no such radio the thread waits for one and says once why it waits.

    A network that someone else ended (Wi-Fi switched off, another network
    chosen by hand) is started again only on a radio that is free: hog
    takes a radio from its network once, when told to, and does not fight
    for it afterwards.
    """

    def __init__(self, network: Network, *, interface: str = "auto", exclude=(), log=None, manager=Manager):
        super().__init__(daemon=True, name="hog-badge-net")
        self.network = network
        self.interface = interface
        self.exclude = frozenset(exclude)
        self.log = log or (lambda message: None)
        self._manager = manager
        self._stop_event = threading.Event()
        self._said = None
        self._free_since = {}               # radio name -> when it was first seen without a network
        self._active = None                 # the access point's path in NetworkManager
        self._radio = None                  # the radio it is on
        self._taken = False                 # whether that radio was on a network when hog took it
        self._insist = interface != "auto"  # a named radio is taken from its network, the first time
        self._not_before = 0.0              # no new attempt before this time
        # For whoever shows the network's state: replaced whole, never
        # changed in place, so another thread reads a consistent one.
        # "reason" says why a waiting network is not on the air, "" while
        # a free radio is still being watched.
        self.status = {"state": "waiting", "ssid": network.ssid, "reason": ""}

    # ------------------------------------------------------------ lifecycle
    def close(self):
        self._stop_event.set()
        if self.is_alive():
            self.join(timeout=CALL_TIMEOUT_S + 5.0)

    @property
    def up(self) -> bool:
        return self.status.get("state") == "up"

    def run(self):
        manager = None
        try:
            while not self._stop_event.is_set():
                try:
                    if manager is None:
                        manager = self._manager()
                    self._step(manager)
                except NetworkError as exc:
                    self._say("Badge network: %s" % exc)
                    manager = self._end(manager)            # a fresh connection for the next try
                    self.status = dict(self.status, reason=str(exc))
                    self._not_before = time.monotonic() + RETRY_S
                    if "python3-dbus" in str(exc):
                        return                              # nothing will change while hog runs
                except Exception as exc:  # noqa: BLE001 - the session goes on without its own network
                    self._say("Badge network: %s" % exc)
                    manager = self._end(manager)
                    self.status = dict(self.status, reason=str(exc))
                    self._not_before = time.monotonic() + RETRY_S
                self._stop_event.wait(WATCH_S)
        finally:
            self._end(manager)

    def _say(self, text):
        if text and text != self._said:                     # a standing condition is named once
            self._said = text
            self.log(text)

    def _end(self, manager):
        """Take the network down and give the radio back. Returns None: there is no manager after it."""
        active, radio, taken = self._active, self._radio, self._taken
        self._active, self._radio, self._taken = None, None, False
        self.status = {"state": "waiting", "ssid": self.network.ssid, "reason": ""}
        if manager is not None:
            if active is not None:
                manager.stop(active)
                if taken and radio is not None and radio.profile:
                    manager.rejoin(radio)
            manager.close()
        return None

    # ----------------------------------------------------------------- loop
    def _step(self, manager):
        now = time.monotonic()
        if self._active is not None:
            state = manager.state(self._active)
            if state == _ACTIVATED:
                return
            # Someone else has the radio now: Wi-Fi switched off, another
            # network chosen by hand, the adapter unplugged. It is theirs.
            self._say("Badge network %s on %s ended" % (self.network.ssid, self._radio.name))
            if state is not None:
                manager.stop(self._active)
            self._active, self._radio, self._taken, self._insist = None, None, False, False
            self._free_since.clear()
            self.status = {"state": "waiting", "ssid": self.network.ssid, "reason": ""}
            return
        if now < self._not_before:
            return
        radio, reason = self._choose(manager.radios(), now)
        if radio is None:
            if reason != self.status.get("reason"):
                self.status = dict(self.status, reason=reason)
            self._say(reason and "Badge network not started: %s" % reason)
            return
        channel = quietest(manager.heard(radio))
        active = manager.start(radio, self.network, channel)
        self._active, self._radio, self._taken = active, radio, not radio.free
        while True:
            state = manager.state(active)
            if state != _ACTIVATING or time.monotonic() - now > START_TIMEOUT_S or self._stop_event.wait(0.2):
                break
        if state != _ACTIVATED:
            if self._stop_event.is_set():
                return                                      # the end of the session tidies up
            manager.stop(active)
            if self._taken and radio.profile:
                manager.rejoin(radio)
            self._active, self._radio, self._taken = None, None, False
            self._free_since.pop(radio.name, None)
            raise NetworkError("%s did not become an access point" % radio.name)
        self.status = {"state": "up", "ssid": self.network.ssid, "interface": radio.name, "channel": channel}
        self._said = None
        self._say('Badge network %s on %s, channel %d%s' % (
            self.network.ssid, radio.name, channel,
            '; %s left "%s" until hog exits' % (radio.name, radio.connection) if self._taken else ""))

    def _choose(self, radios, now):
        """The radio to use, or None and why not ("" while a free one is still being watched)."""
        if self.interface != "auto":
            radio = next((radio for radio in radios if radio.name == self.interface), None)
            if radio is None:
                return None, "%s is not a Wi-Fi interface NetworkManager knows" % self.interface
            if radio.problem:
                return None, "%s %s" % (radio.name, radio.problem)
            if self._insist:
                return radio, ""
            able = [radio]
        else:
            able = [radio for radio in radios if radio.name not in self.exclude and radio.can_ap and radio.has_24]
        for name in list(self._free_since):
            if not any(radio.name == name and radio.free for radio in able):
                del self._free_since[name]
        waiting = False
        for radio in able:
            if radio.free:
                # NetworkManager joins a known network within moments of
                # seeing it; a radio still free after this long has none.
                if now - self._free_since.setdefault(radio.name, now) >= FREE_FOR_S:
                    return radio, ""
                waiting = True
        if waiting:
            return None, ""
        busy = [radio for radio in able if radio.state > _DISCONNECTED and radio.connection]
        if busy:
            radio = busy[0]
            return None, '%s is on "%s"%s' % (radio.name, radio.connection,
                                              " (--badge-ap %s takes it)" % radio.name
                                              if self.interface == "auto" else "")
        if able:
            return None, "%s %s" % (able[0].name, able[0].problem or "is busy")
        return None, "no Wi-Fi radio here can be a 2.4 GHz access point"
