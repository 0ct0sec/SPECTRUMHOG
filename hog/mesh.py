# SPDX-License-Identifier: GPL-3.0-or-later
"""Meshtastic messaging through the TCP client API of a separate LoRa node."""
from __future__ import annotations

from collections import OrderedDict, deque
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from queue import Queue
import re
import socket
import threading
import time

from .proto import clean_text
from .mesh_nodes import MeshNode, NodeDirectory, node_id, timestamp

DEFAULT_ENDPOINT = ("127.0.0.1", 4403)
BROADCAST = "^all"
ACK_WAIT_SECONDS = 120
HISTORY_LIMIT = 100
FIELDS = {"region": "Region", "modem_preset": "Modem preset", "hop_limit": "Hop limit",
          "tx_enabled": "Transmit", "tx_power": "TX power"}
TELEMETRY_TYPES = ("device_metrics", "environment_metrics", "air_quality_metrics", "power_metrics",
                   "local_stats", "health_metrics", "host_metrics", "traffic_management_stats")


def request_report(interface, dest, channel, kind):
    from meshtastic.protobuf import portnums_pb2, telemetry_pb2
    report = telemetry_pb2.Telemetry()
    getattr(report, kind).SetInParent()
    # The SDK's CLI helper blocks waiting for a reply and prints to the terminal.
    # Responses arrive on the same subscription as unsolicited telemetry.
    interface.sendData(report, destinationId=dest, channelIndex=channel,
                       portNum=portnums_pb2.TELEMETRY_APP, wantResponse=True)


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

    def check_transmit(self):
        if self.settings["region"] == "UNSET" or not self.settings["tx_enabled"]:
            raise ValueError("Set the node's region and enable transmit under LoRa settings.")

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
def open_radio(endpoint, receive, lost, stop, node_update):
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

    def on_packet(packet, interface):
        if interface is link:
            receive(packet)

    def on_node(node, interface):
        if interface is link:
            node_update(node)

    def on_lost(interface):
        if interface is link:
            lost()

    with ExitStack() as cleanup:
        cleanup.callback(link.close)
        for listener, topic in ((on_packet, "meshtastic.receive"), (on_node, "meshtastic.node.updated"),
                                (on_lost, "meshtastic.connection.lost")):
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
    packet_id: int | None = None
    delivery: str = "Queued"
    ack_deadline: float = 0

    @property
    def reply_target(self):
        return self.sender if self.target == "DM" else self.target

    def latest(self, outbox):
        if self.sender is None and self.packet_id:
            return outbox.get((self.session, self.packet_id), self)
        return self


@dataclass(frozen=True)
class MeshState:
    status: str
    radio: Radio | None
    phase: str
    messages: tuple[MeshMessage, ...]
    session: int
    nodes: tuple[MeshNode, ...]
    outbox: dict[tuple[int, int], MeshMessage]

    def current_message(self, msg):
        return msg.latest(self.outbox)

    @property
    def history(self):
        """Timestamped log lines for callers that consume the session transcript."""
        return tuple("%s  %s %s  %s" % (msg.time, msg.sender or msg.delivery + " to", msg.target, msg.text)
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
        self._history = deque(maxlen=HISTORY_LIMIT)
        # Incoming traffic can evict a sent message while its reader is still open.
        self._outbox = OrderedDict()
        self._early_receipts = None
        self._nodes = NodeDirectory()
        self._received_ids = deque(maxlen=256)
        self._session = 0
        self._pending_readbacks = {}
        self._status = "Offline in demo mode." if demo else "Disconnected. Press c to connect."

    def snapshot(self):
        with self._lock:
            now = time.monotonic()
            for key, msg in self._outbox.items():
                if msg.ack_deadline and (now >= msg.ack_deadline or self._stop.is_set() or msg.session != self._session):
                    self._outbox[key] = replace(msg, delivery="Unconfirmed", ack_deadline=0)
            messages = tuple(msg.latest(self._outbox) for msg in self._history)
            return MeshState(self._status, self._radio, self._phase, messages, self._session,
                             tuple(self._nodes.values()), dict(self._outbox))

    def connect(self):
        with self._lock:
            if self._phase != "disconnected":
                return
            # SDK notifications can outlive their connection. A retired session's
            # callbacks must keep seeing its own, permanently set stop event.
            self._stop = threading.Event()
            self._session += 1
            self._received_ids.clear()
            self._nodes.clear()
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
            radio.check_transmit()
            self._enqueue(radio, ("send", dest, channel, message, target))

    def request_telemetry(self, radio, address, kind):
        with self._lock:
            if radio is None or address not in self._nodes or address == radio.node or kind not in TELEMETRY_TYPES:
                raise ValueError("Choose a peer and a telemetry report.")
            radio.check_transmit()
            _, channel = self._nodes[address].groups.get("link", {}).get("channel", (0, 0))
            self._enqueue(radio, ("telemetry", address, channel if channel in dict(radio.channels) else 0, kind))

    def configure(self, radio, changes):
        with self._lock:
            self._enqueue(radio, ("configure", dict(changes)))

    def _record(self, radio, sender, target, message, *, packet_id=None, received_at=None):
        name = None
        if re.fullmatch(r"#[0-7]", target):
            name = dict(radio.channels).get(int(target[1:]))
        clock = time.strftime("%H:%M:%S", time.localtime(received_at))
        deadline = time.monotonic() + ACK_WAIT_SECONDS if sender is None and packet_id else 0
        msg = MeshMessage(clock, sender, target, clean_text(message, 512), self._session,
                          radio.node, name, packet_id, ack_deadline=deadline)
        self._history.append(msg)
        if sender is None and packet_id:
            self._outbox[self._session, packet_id] = msg
            if len(self._outbox) > HISTORY_LIMIT:
                self._outbox.popitem(last=False)

    def _node_update(self, stop, node):
        with self._lock:
            if not stop.is_set():
                self._nodes.node_info(node, time.time())

    def _packet(self, packet):
        decoded = packet.get("decoded", {})
        sender = node_id(packet.get("from")) or node_id(packet.get("fromId"))
        now = time.time()
        self._nodes.packet(sender, packet, now)
        recipient = node_id(packet.get("to")) or node_id(packet.get("toId"))
        if "routing" in decoded and decoded.get("requestId") and recipient == self._radio.node:
            self._receipt(sender, decoded["requestId"], decoded["routing"])
        message = decoded.get("text")
        if decoded.get("portnum", "TEXT_MESSAGE_APP") != "TEXT_MESSAGE_APP" or not isinstance(message, str):
            return
        if sender == self._radio.node or (recipient and recipient != self._radio.node):
            return
        packet_id = packet.get("id")
        if packet_id:
            if (sender, packet_id) in self._received_ids:
                return
            self._received_ids.append((sender, packet_id))
        broadcast = packet["to"] == 0xffffffff if "to" in packet else packet.get("toId") == BROADCAST
        target = "#%d" % packet.get("channel", 0) if broadcast else "DM"
        self._record(self._radio, sender or "Unknown", target, message,
                     received_at=timestamp(packet.get("rxTime"), now) or now)

    def _receipt(self, sender, request_id, routing):
        if not sender or "routeRequest" in routing or "routeReply" in routing:
            return
        key = (self._session, request_id)
        msg = self._outbox.get(key)
        if msg is None:
            if self._early_receipts is not None:
                # sendText can publish a receipt before it returns the packet ID.
                self._early_receipts.append((sender, request_id, routing))
            return
        if msg.delivery == "Delivered" or msg.delivery.startswith("Failed"):
            return
        reason = routing.get("errorReason", "NONE")
        if reason != "NONE":
            status = "Failed · " + clean_text(reason, 48)
        elif sender == msg.local_node:
            status = "Relayed"
        elif sender == msg.target.lower():
            status = "Delivered"
        else:
            return
        self._outbox[key] = replace(msg, delivery=status, ack_deadline=0)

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
        handshake_packets = []

        def receive(packet):
            with self._lock:
                if stop.is_set():
                    return
                if self._radio is None:
                    handshake_packets.append(packet)
                else:
                    self._packet(packet)

        try:
            with self._opener(self.endpoint, receive, lambda: self._lost(stop),
                              stop, lambda node: self._node_update(stop, node)) as (interface, radio):
                with self._lock:
                    if stop.is_set():
                        return
                    self._radio = radio
                    self._nodes.setdefault(radio.node, MeshNode(radio.node))
                    # Apply the handshake backlog before later callbacks or the
                    # first connected inbox snapshot can observe the radio.
                    for packet in handshake_packets:
                        self._packet(packet)
                    handshake_packets.clear()
                    self._phase = "connected"
                    self._status = self._connected_status(radio)
                while (job := self._jobs.get()) is not None:
                    with self._lock:
                        if self._radio is None:
                            break
                        if job[0] == "send":
                            early_receipts = self._early_receipts = []
                    if job[0] == "configure":
                        write_radio(interface, radio, job[1])
                        self._pending_readbacks[radio.node] = {**radio.settings, **job[1]}
                        status = "LoRa write requested. Press c to reconnect and verify."
                        break
                    if job[0] == "telemetry":
                        request_report(interface, *job[1:])
                        with self._lock:
                            if not stop.is_set():
                                self._phase = "connected"
                        continue
                    _, dest, channel, message, target = job
                    packet = interface.sendText(message, destinationId=dest, channelIndex=channel, wantAck=True)
                    with self._lock:
                        self._record(radio, None, target, message, packet_id=packet.id)
                        self._early_receipts = None
                        for receipt in early_receipts:
                            self._receipt(*receipt)
                        if not stop.is_set():
                            self._phase = "connected"
        except (Exception, SystemExit) as exc:
            status = "Mesh error: " + clean_text(str(exc), 180)
        finally:
            with self._lock:
                stop.set()
                self._early_receipts = None
                if self._phase == "disconnecting":
                    status = "Disconnected. Press c to connect."
                self._status = status
                self._radio = None
                self._phase = "disconnected"
                self._thread = None
