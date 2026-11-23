# SPDX-License-Identifier: GPL-3.0-or-later
"""Meshtastic messaging through the TCP client API of a separate LoRa node."""
from __future__ import annotations

from collections import deque
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from queue import Queue
import re
import socket
import threading
import time

from .proto import clean_text

DEFAULT_ENDPOINT = ("127.0.0.1", 4403)
BROADCAST = "^all"
FIELDS = {"region": "Region", "modem_preset": "Modem preset", "hop_limit": "Hop limit",
          "tx_enabled": "Transmit", "tx_power": "TX power"}


def setting_text(field, value):
    if field == "tx_enabled":
        return "On" if value else "Off"
    if field == "tx_power":
        return "%d dBm" % value if value else "Automatic"
    return str(value)


@dataclass(frozen=True)
class Radio:
    node: str
    channels: tuple
    settings: dict
    choices: dict
    max_bytes: int

    def address(self, target):
        if re.fullmatch(r"![0-9a-fA-F]{8}", target) and target.lower() not in ("!ffffffff", "!00000000"):
            return target.lower(), 0
        if re.fullmatch(r"#[0-7]", target) and int(target[1:]) in dict(self.channels):
            return BROADCAST, int(target[1:])
        raise ValueError("Choose an active #channel or a node ID such as !abcdef01.")


def read_radio(interface, max_bytes):
    node = interface.localNode
    if not node.localConfig.HasField("lora"):
        raise ValueError("The node did not supply its LoRa settings. Reconnect to read them.")
    lora = node.localConfig.lora
    settings = {key: getattr(lora, key) for key in FIELDS}
    choices = {"hop_limit": tuple(range(1, 8)), "tx_enabled": (False, True), "tx_power": tuple(range(31))}
    for field in ("region", "modem_preset"):
        enum = lora.DESCRIPTOR.fields_by_name[field].enum_type
        choices[field] = tuple(enum.values_by_name)
        value = enum.values_by_number.get(settings[field])
        settings[field] = value.name if value else "Unknown (%d)" % settings[field]
    if not lora.use_preset:
        settings["modem_preset"] = "Custom"
    channels = tuple((ch.index, clean_text(ch.settings.name, 24) or
                      ("Primary" if ch.role == 1 else "Secondary"))
                     for ch in node.channels if ch.role)
    return Radio("!%08x" % interface.myInfo.my_node_num, channels, settings, choices, max_bytes)


def write_radio(interface, baseline, changes):
    current = read_radio(interface, baseline.max_bytes)
    if current != baseline:
        raise ValueError("LoRa settings changed. Reconnect and review the current values.")
    if not changes or any(key not in FIELDS or value not in current.choices[key]
                          for key, value in changes.items()):
        raise ValueError("Choose a changed LoRa setting before saving.")
    # The admin API writes the entire section. Preserve custom modem parameters,
    # unknown protobuf fields and every setting outside the operator's edit.
    lora = interface.localNode.localConfig.lora
    for key, value in changes.items():
        setattr(lora, key, value)
    if "modem_preset" in changes:
        lora.use_preset = True
    interface.localNode.writeConfig("lora")


@contextmanager
def open_radio(endpoint, receive, lost, stop):
    try:
        from meshtastic.protobuf import mesh_pb2
        from meshtastic.tcp_interface import TCPInterface
        from pubsub import pub
    except ImportError as exc:
        raise RuntimeError("Install meshtastic in hog's Python environment. See the operator manual.") from exc

    class SessionTCP(TCPInterface):
        # The SDK normally redials on EOF. A dropped link ends this session:
        # queued operator input must never cross into a new node connection.
        def _reconnect(self):
            raise ConnectionError("Meshtastic node disconnected")

        def myConnect(self):
            self.socket = socket.create_connection(endpoint, timeout=5)
            self.socket.settimeout(None)

        def _waitConnected(self, timeout=15):
            deadline = time.monotonic() + timeout
            while not self.isConnected.wait(.1):
                if stop.is_set() or time.monotonic() >= deadline:
                    raise ConnectionError("Node handshake interrupted or timed out")
            super()._waitConnected(timeout=0)

        def _queueHasFreeSpace(self):
            # The SDK waits indefinitely here if a full radio queue disappears.
            if self.socket is None:  # SDK drains its bookkeeping after closing the socket
                return True
            if stop.is_set():
                raise ConnectionError("Mesh session ended")
            return super()._queueHasFreeSpace()

    link = SessionTCP(endpoint[0], portNumber=endpoint[1], connectNow=False, timeout=10)

    def on_text(packet, interface):
        if interface is link:
            receive(packet)

    def on_lost(interface):
        if interface is link:
            lost()

    with ExitStack() as cleanup:
        cleanup.callback(link.close)
        for listener, topic in ((on_text, "meshtastic.receive.text"), (on_lost, "meshtastic.connection.lost")):
            pub.subscribe(listener, topic)
            cleanup.callback(pub.unsubscribe, listener, topic)
        link.connect()
        yield link, read_radio(link, mesh_pb2.Constants.DATA_PAYLOAD_LEN)


@dataclass(frozen=True)
class MeshMessage:
    time: str
    sender: str | None   # None for a submission to the local client
    target: str          # #channel, DM for received direct text, or a node ID
    text: str
    session: int
    local_node: str | None
    channel_name: str | None

    @property
    def reply_target(self):
        return self.sender if self.target == "DM" else self.target


@dataclass(frozen=True)
class MeshState:
    status: str
    radio: Radio | None
    phase: str
    messages: tuple[MeshMessage, ...]
    session: int

    @property
    def history(self):
        """Timestamped log lines for callers that consume the session transcript."""
        return tuple("%s  %s %s  %s" % (msg.time, msg.sender or "Queued to", msg.target, msg.text)
                     for msg in self.messages)

    @property
    def busy(self):
        return self.phase == "busy"


class MeshLink:
    """One worker owns all SDK calls. The panel only queues explicit operations."""

    def __init__(self, endpoint=DEFAULT_ENDPOINT, *, demo=False, opener=open_radio):
        self.endpoint = endpoint
        self._opener = opener
        self._lock = threading.Lock()
        self._thread = None
        self._jobs = Queue()
        self._stop = threading.Event()
        self._radio = None
        self._phase = "demo" if demo else "disconnected"
        self._history = deque(maxlen=100)
        self._session = 0
        self._pending_readbacks = {}
        self._status = "Offline in demo mode." if demo else "Disconnected. Press c to connect."

    def snapshot(self):
        with self._lock:
            return MeshState(self._status, self._radio, self._phase, tuple(self._history), self._session)

    def connect(self):
        with self._lock:
            if self._phase != "disconnected":
                return
            # SDK notifications can outlive their connection. A retired session's
            # callbacks must keep seeing its own, permanently set stop event.
            self._stop = threading.Event()
            self._session += 1
            self._phase = "connecting"
            self._status = "Connecting..."
            self._jobs = Queue()
            self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True, name="hog-meshtastic")
            self._thread.start()

    def disconnect(self):
        with self._lock:
            if self._thread is None or self._stop.is_set():
                return
            self._stop.set()
            self._phase = "disconnecting"
            self._radio = None
            self._status = "Disconnecting..."
            self._jobs.put(None)

    def close(self):
        self.disconnect()
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout=1)

    def _enqueue(self, radio, job):
        if radio is None or radio is not self._radio or self._stop.is_set():
            raise ValueError("Connect and read the node first.")
        if self._phase == "busy":
            raise ValueError("Wait for the current request.")
        self._phase = "busy"
        self._jobs.put(job)

    def send(self, radio, target, message):
        with self._lock:
            if radio is None:
                raise ValueError("Connect to a node first.")
            dest, channel = radio.address(target)
            if not message.strip() or not message.isprintable():
                raise ValueError("Enter a single line of message text.")
            if len(message.encode("utf-8")) > radio.max_bytes:
                raise ValueError("The message exceeds %d UTF-8 bytes." % radio.max_bytes)
            if radio.settings["region"] == "UNSET" or not radio.settings["tx_enabled"]:
                raise ValueError("Set the node's region and enable transmit under LoRa settings.")
            self._enqueue(radio, ("send", dest, channel, message, target))

    def configure(self, radio, changes):
        with self._lock:
            self._enqueue(radio, ("configure", dict(changes)))

    def _record(self, radio, sender, target, message):
        name = None
        if radio and re.fullmatch(r"#[0-7]", target):
            name = dict(radio.channels).get(int(target[1:]))
        self._history.append(MeshMessage(time.strftime("%H:%M:%S"), sender, target,
                                         clean_text(message, 512), self._session, radio.node if radio else None, name))

    def _receive(self, stop, packet):
        message = packet.get("decoded", {}).get("text")
        if not isinstance(message, str):
            return
        sender = clean_text(packet.get("fromId") or "!%08x" % packet.get("from", 0), 32) or "Unknown"
        broadcast = packet["to"] == 0xffffffff if "to" in packet else packet.get("toId") == BROADCAST
        target = "#%d" % packet.get("channel", 0) if broadcast else "DM"
        with self._lock:
            if not stop.is_set():
                self._record(self._radio, sender, target, message)

    def _lost(self, stop):
        with self._lock:
            if not stop.is_set():
                self._radio = None
                self._phase = "lost"
                self._status = "Link lost. Closing the connection."
                stop.set()
                self._jobs.put(None)

    def _connected_status(self, radio):
        status = ["Connected to " + radio.node]
        expected = self._pending_readbacks.pop(radio.node, None)
        if expected is not None:
            differences = ["%s requested %s, read %s" % (FIELDS[key], setting_text(key, value),
                                                         setting_text(key, radio.settings[key]))
                           for key, value in expected.items() if radio.settings[key] != value]
            status.extend(["Readback differs", *differences] if differences else ["LoRa settings verified"])
        if self._pending_readbacks:
            status.append("Readback pending for " + ", ".join(self._pending_readbacks))
        return ". ".join(status) + "."

    def _run(self, stop):
        status = "Link lost. Press c to reconnect."
        try:
            with self._opener(self.endpoint, lambda packet: self._receive(stop, packet),
                              lambda: self._lost(stop), stop) as (interface, radio):
                with self._lock:
                    if stop.is_set():
                        return
                    self._radio = radio
                    self._phase = "connected"
                    self._status = self._connected_status(radio)
                while (job := self._jobs.get()) is not None:
                    with self._lock:
                        if self._radio is None:
                            break
                    if job[0] == "configure":
                        write_radio(interface, radio, job[1])
                        self._pending_readbacks[radio.node] = {**radio.settings, **job[1]}
                        status = "LoRa write requested. Press c to reconnect and verify."
                        break
                    _, dest, channel, message, target = job
                    interface.sendText(message, destinationId=dest, channelIndex=channel, wantAck=dest != BROADCAST)
                    with self._lock:
                        self._record(radio, None, target, message)
                        if not stop.is_set():
                            self._phase = "connected"
        except (Exception, SystemExit) as exc:
            status = "Mesh error: " + clean_text(str(exc), 180)
        finally:
            with self._lock:
                stop.set()
                if self._phase == "disconnecting":
                    status = "Disconnected. Press c to connect."
                self._status = status
                self._radio = None
                self._phase = "disconnected"
                self._thread = None
