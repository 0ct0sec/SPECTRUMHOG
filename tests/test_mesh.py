# SPDX-License-Identifier: GPL-3.0-or-later
"""The mesh is a companion to the active receiver. All writes here use a fake node."""
from contextlib import contextmanager
from dataclasses import replace
import threading
import time
import unittest
from unittest.mock import Mock, patch

from hog import mesh
from hog.app import App
from hog.demo import DemoRadio


def wait_for(check, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.01)
    raise AssertionError("Mesh operation timed out")


def routing_receipt(sender, request_id, reason="NONE", to=0x1234):
    return {
        "from": sender,
        "to": to,
        "decoded": {"portnum": "ROUTING_APP", "requestId": request_id, "routing": {"errorReason": reason}},
    }


class MeshPanelTests(unittest.TestCase):
    def setUp(self):
        self.radio = mesh.Radio("!00001234", ((0, "Primary"), (2, "Bench")),
                                dict(region="EU_868", modem_preset="LONG_FAST", hop_limit=3, tx_enabled=True, tx_power=0),
                                dict(region=("UNSET", "EU_868"), modem_preset=("LONG_FAST", "SHORT_FAST"),
                                     hop_limit=tuple(range(1, 8)), tx_enabled=(False, True), tx_power=tuple(range(31))), 233)
        self.client = Mock()
        self.client.sendText.side_effect = (Mock(id=n) for n in range(1, 1000))
        self.app = App(DemoRadio, headless=True, size=(60, 18))
        self.addCleanup(self.app.scr.out.close)
        self.app.mesh = mesh.MeshLink(opener=self.open_radio)
        self.addCleanup(self.app.mesh.close)
        self.key = self.app.handle_key

    @contextmanager
    def open_radio(self, endpoint, receive, lost, stop, node_update):
        self.receive, self.lost, self.node_update = receive, lost, node_update
        yield self.client, self.radio

    def connect(self):
        self.key("F6")
        self.assertIsNone(self.app.mesh.snapshot().radio)
        self.key("c")
        wait_for(lambda: self.app.mesh.snapshot().radio)

    def frame(self):
        self.app.draw()
        return self.app.scr.dump_text()

    def test_compact_inbox_and_recipient_field_show_available_controls(self):
        self.app.scr.resize((40, 12))
        self.radio = replace(self.radio, channels=tuple((i, "Bench channel %d" % i) for i in range(1, 8)))
        self.key("F6")
        self.assertIn("c connect", self.frame())
        self.assertNotIn("m write", self.app.overlay.footer)
        self.key("c")
        wait_for(lambda: self.app.mesh.snapshot().radio)
        self.assertIn("m write  n nodes  Tab link", self.frame())
        self.key("TAB")
        self.assertIn("d stop", self.frame())
        self.assertIn("Tab inbox", self.app.overlay.footer)
        self.key("TAB")
        self.key("m")
        frame = self.frame()
        self.assertIn("To   _", frame)
        self.assertIn("Tab text  Enter set  Esc cancel", frame)
        self.key("PGDN")
        self.assertIn("#7   Bench channel 7", self.frame())
        self.key(("paste", b"#7"))
        self.assertIn("To   #7_  Bench channel 7", self.frame())
        self.key("ENTER")
        self.assertIn("Tab to  Enter send  Esc cancel", self.frame())
        self.key(("paste", b"start " + b"ab " * 60 + b"end"))
        self.assertIn("end_", self.frame())
        self.key("HOME")
        self.assertIn("start ab", self.frame())
        self.key("h")
        self.key("?")
        self.key("F1")
        self.assertEqual(self.app.overlay_kind, "help")
        self.key("ESC")
        self.assertIn("endh?_", self.frame())
        self.client.sendText.assert_not_called()

    def test_callbacks_from_a_closed_session_cannot_change_the_new_session(self):
        self.connect()
        old_receive, old_lost = self.receive, self.lost
        self.key("d")
        wait_for(lambda: self.app.mesh.snapshot().phase == "disconnected")
        self.key("c")
        wait_for(lambda: self.app.mesh.snapshot().radio)
        packet = {"fromId": "!11223344", "decoded": {"text": "hello"}}
        old_receive(packet)
        old_lost()
        self.receive(packet)
        state = self.app.mesh.snapshot()
        self.assertEqual(state.phase, "connected")
        self.assertEqual(len(state.history), 1)
        self.assertIn("!11223344 DM  hello", state.history[0])

    def test_live_packet_cannot_overtake_handshake_mail(self):
        link = self.app.mesh
        worker_ready = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        @contextmanager
        def opener(endpoint, receive, lost, stop, node_update):
            self.receive = receive
            receive({"from": 42, "decoded": {"text": "during handshake"}})
            get = link._jobs.get

            def wait_for_job():
                worker_ready.set()
                release.wait(3)
                return get()

            with patch.object(link._jobs, "get", wait_for_job):
                yield self.client, self.radio

        link._opener = opener
        self.connect()
        self.assertTrue(worker_ready.wait(3))
        self.receive({"from": 42, "decoded": {"text": "after handshake"}})
        self.assertEqual([msg.text for msg in link.snapshot().messages],
                         ["during handshake", "after handshake"])

    def test_browse_keeps_the_painted_message_through_arrivals_eviction_and_resize(self):
        self.app.scr.resize((40, 12))
        self.connect()

        def incoming(text):
            self.receive({"fromId": "!11223344", "to": 0xffffffff, "channel": 2, "decoded": {"text": text}})

        incoming("first")
        incoming("second")
        self.assertIn("second", self.frame())
        incoming("third")
        self.key("DOWN")  # The second row on the painted screen still says "first".
        for n in range(101):
            incoming("new %d" % n)
        self.assertIn("New mail", self.frame())
        self.key("TAB")
        self.key("END")
        self.assertIn("#2  Bench", self.frame())
        self.key("TAB")
        self.app.scr.resize((80, 24))
        self.key("ENTER")
        self.assertIn("first", self.frame())
        self.assertIn("!11223344 → #2  Bench", self.frame())
        self.key("ESC")
        self.key("HOME")
        self.key("ENTER")
        self.assertIn("new 100", self.frame())

    def test_read_full_message_and_reply_to_channel_or_direct_peer(self):
        self.connect()
        self.app.scr.resize((40, 12))
        for fields, target, dest, index in [({"toId": "^all", "channel": 2}, "#2", "^all", 2),
                                             ({"to": 0x1234}, "!11223344", "!11223344", 0)]:
            with self.subTest(target=target):
                self.receive({**fields, "fromId": "!11223344", "decoded": {"text": "long " * 36 + "tail"}})
                self.assertIn("long", self.frame())
                x, y, _w, _index = self.app.overlay._row_targets[0]
                self.app._handle_mouse(0, x + 1, y + 1, True)
                self.key("ENTER")
                self.key("END")
                self.assertIn("tail", self.frame())
                self.key("m")
                self.assertIn("To   " + target, self.frame())
                self.key("ESC")
                self.assertEqual(self.app.overlay_kind, "mesh_read")
                self.key("m")
                self.key(("paste", b"reply"))
                self.key("ENTER")
                wait_for(lambda: not self.app.mesh.snapshot().busy)
                self.assertEqual(self.app.overlay_kind, "mesh")
                self.assertIn("Queued  " + target, self.frame())
                self.client.sendText.assert_called_once_with("reply", destinationId=dest, channelIndex=index,
                                                            wantAck=True)
                self.client.sendText.reset_mock()

    def test_retained_broadcast_readable_offline_and_reply_checked_against_reconnected_node(self):
        self.connect()
        original = self.radio
        self.receive({"fromId": "!11223344", "to": 0xffffffff, "channel": 2, "decoded": {"text": "bench"}})
        for radio, can_reply in [(replace(original, node="!87654321"), False),
                                 (replace(original, channels=((2, "Other"),)), False), (original, True)]:
            self.key("d")
            wait_for(lambda: self.app.mesh.snapshot().phase == "disconnected")
            self.frame()
            self.key("ENTER")
            self.assertIn("bench", self.frame())
            self.assertNotIn("m reply", self.app.overlay.footer)
            self.key("ESC")
            self.radio = radio
            self.key("c")
            wait_for(lambda: self.app.mesh.snapshot().radio)
            self.key("ENTER")
            self.frame()
            self.assertEqual("m reply" in self.app.overlay.footer, can_reply)
            self.key("m")
            self.assertEqual(self.app.overlay_kind, "mesh_message" if can_reply else "mesh_read")
            if can_reply:
                self.key("ESC")
            self.key("ESC")
        self.client.sendText.assert_not_called()

    def test_edit_message_and_recipient_in_place(self):
        self.radio = replace(self.radio, max_bytes=8)
        self.connect()
        self.key("m")
        self.key(("paste", b"cafxx 17"))
        for _ in range(4):
            self.key("LEFT")
        self.key("DELETE")
        self.key("BACKSPACE")
        self.key(("paste", "é".encode()))
        self.assertIn("café_ 17", self.frame())
        self.key(("paste", "é".encode()))  # would exceed eight bytes
        self.key("TAB")
        self.key("LEFT")
        self.key("DELETE")
        self.key("2")
        self.assertIn("To   #2_  Bench", self.frame())
        self.key("ENTER")
        self.assertIn("café_ 17", self.frame())
        self.key("F1")
        self.key("ESC")
        self.key("RIGHT")
        self.key("RIGHT")
        self.key("DELETE")
        self.key("8")
        self.assertIn("8/8 bytes", self.frame())
        self.key("ENTER")
        wait_for(lambda: self.app.mesh.snapshot().history)
        self.client.sendText.assert_called_once_with("café 18", destinationId="^all", channelIndex=2, wantAck=True)

    def test_cursor_stays_visible_across_wrapped_rows(self):
        self.app.scr.resize((40, 12))
        self.connect()
        self.key("m")
        suffix = b" " * 32 + b"end " * 31 + b"done"
        self.key(("paste", b"_" * 40 + b"here" + suffix))
        self.assertIn("done_", self.frame())
        for _ in suffix:
            self.key("LEFT")
        self.assertIn("here_", self.frame())
        self.key("HOME")
        self.key("BACKSPACE")
        self.assertIn("her_", self.frame())

    def test_chat_keeps_receiving_behind_receiver_and_routes_broadcast_and_dm(self):
        self.connect()
        self.key("ESC")
        self.receive({"fromId": "!12345678", "to": 0xffffffff, "channel": 2,
                      "decoded": {"text": "back\x1b[31m"}})
        self.key("F6")
        self.assertIn("!12345678 #2  back?[31m", self.app.mesh.snapshot().history[-1])
        for target, dest, channel in (("#2", "^all", 2), ("!ABCDEF01", "!abcdef01", 0)):
            with self.subTest(target=target):
                self.key("m")
                self.key("TAB")
                self.key("CTRL-U")
                self.key(("paste", target.encode()))
                self.key("ENTER")
                self.app._keybuf = "ż".encode()[:1]
                self.assertIsNone(self.app._pop_key(0))
                self.app._keybuf += "ż".encode()[1:]
                self.key(self.app._pop_key(0))
                self.key("SPACE")
                self.key(("paste", b"hi"))
                self.key("q")   # text, even for a key that ordinarily closes the panel
                self.key("ENTER")
                wait_for(lambda: not self.app.mesh.snapshot().busy)
                self.client.sendText.assert_called_with("ż hiq", destinationId=dest, channelIndex=channel,
                                                        wantAck=True)
                self.assertEqual(self.app.overlay_kind, "mesh")
                self.assertIn("Queued to " + target, self.app.mesh.snapshot().history[-1])
        self.key("d")
        wait_for(lambda: self.app.mesh.snapshot().status.startswith("Disconnected"))
        self.assertEqual(len(self.app.mesh.snapshot().history), 3)

    def test_invalid_address_paste_and_lost_link_never_transmit(self):
        self.connect()
        self.key("m")
        for payload in (None, b"one\ntwo", b"\xff", ("é" * 117).encode()):
            self.key(("paste", payload))
            self.assertEqual(self.app.panel.message, "")
        self.key(("paste", b"hello"))
        self.key("TAB")
        for target in ("#5", "!ffffffff", "!00000000", "bad"):
            self.key("CTRL-U")
            self.key(("paste", target.encode()))
            self.key("ENTER")
            self.assertEqual(self.app.panel.field, "target")
        self.key("CTRL-U")
        self.key(("paste", b"#0"))
        self.key("ENTER")
        self.lost()
        self.key("ENTER")
        self.assertEqual(self.app.overlay_kind, "mesh_message")
        self.assertEqual(self.app.panel.message, "hello")
        self.client.sendText.assert_not_called()
        self.key("ESC")
        wait_for(lambda: self.app.mesh.snapshot().status.startswith("Link lost"))

    def test_settings_cancel_noop_and_single_explicit_write(self):
        self.connect()
        with patch.object(mesh, "write_radio") as write:
            self.key("r")
            self.key("RIGHT")
            self.key("ESC")
            self.key("r")
            self.key("ENTER")
            write.assert_not_called()
            self.key("r")
            self.key("DOWN")
            self.key("RIGHT")
            self.key("DOWN")
            self.key("LEFT")
            self.key("ENTER")
            wait_for(lambda: "verify" in self.app.mesh.snapshot().status)
            write.assert_called_once_with(self.client, self.radio, {"modem_preset": "SHORT_FAST", "hop_limit": 2})
            self.assertIsNone(self.app.mesh.snapshot().radio)
            self.key("c")
            wait_for(lambda: self.app.mesh.snapshot().radio)
            self.assertIn("Hop limit requested 2, read 3", self.app.mesh.snapshot().status)
            self.key("r")
            self.assertEqual(self.app.panel.values["hop_limit"], 3)  # newly read from the provider

    def test_interleaved_writes_verify_each_node_on_its_own_reconnect(self):
        link = self.app.mesh
        first = self.radio
        second = replace(first, node="!76543210")

        def reconnect(radio):
            self.radio = radio
            self.key("c")
            wait_for(lambda: link.snapshot().radio)
            return link.snapshot().status

        self.connect()
        with patch.object(mesh, "write_radio"):
            link.configure(first, {"hop_limit": 2})
            wait_for(lambda: link.snapshot().phase == "disconnected")
            self.assertIn("Readback pending for " + first.node, reconnect(second))
            link.configure(second, {"tx_power": 1})
            wait_for(lambda: link.snapshot().phase == "disconnected")
        status = reconnect(first)
        self.assertIn("Hop limit requested 2, read 3", status)
        self.assertIn("Readback pending for " + second.node, status)
        self.key("d")
        wait_for(lambda: link.snapshot().phase == "disconnected")
        status = reconnect(replace(second, settings={**second.settings, "tx_power": 1}))
        self.assertIn("LoRa settings verified", status)
        self.assertNotIn("pending", status)

    def test_busy_request_disconnect_and_send_failure(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.client.sendText.side_effect = lambda *a, **kw: release.wait(2) and Mock(id=22)
        self.connect()
        self.app.mesh.send(self.radio, "#0", "first")
        self.frame()
        self.assertIn("d stop", self.app.overlay.footer)
        self.assertNotIn("m write", self.app.overlay.footer)
        with self.assertRaisesRegex(ValueError, "current request"):
            self.app.mesh.send(self.radio, "#0", "second")
        release.set()
        wait_for(lambda: not self.app.mesh.snapshot().busy)
        self.client.sendText.side_effect = OSError("broken link")
        self.app.mesh.send(self.radio, "#0", "failed")
        wait_for(lambda: "broken link" in self.app.mesh.snapshot().status)
        self.assertEqual(len(self.app.mesh.snapshot().history), 1)

    def test_unset_region_or_disabled_transmit_blocks_sends(self):
        for key, value in (("tx_enabled", False), ("region", "UNSET")):
            with patch.dict(self.radio.settings, {key: value}):
                with self.assertRaisesRegex(ValueError, "region and enable transmit"):
                    self.app.mesh.send(self.radio, "#0", "hello")
        self.client.sendText.assert_not_called()

    def test_failed_connection_and_demo_are_offline(self):
        self.app.mesh = mesh.MeshLink(opener=Mock(side_effect=ConnectionRefusedError("connection refused")))
        self.key("F6")
        self.key("c")
        wait_for(lambda: "refused" in self.app.mesh.snapshot().status)
        self.key("m")
        self.assertEqual(self.app.overlay_kind, "mesh")
        opener = Mock()
        self.app.mesh = mesh.MeshLink(demo=True, opener=opener)
        self.key("c")
        self.assertIn("Offline in demo mode.", self.frame())
        self.assertEqual(self.app.overlay.footer, "Tab link  Esc")
        opener.assert_not_called()

    def test_node_directory_at_startup_live_telemetry_and_dm_from_detail(self):
        self.connect()
        now = int(time.time())
        self.node_update({"num": 11, "user": {"longName": "Porch", "shortName": "PRCH", "publicKey": "example"},
                          "lastHeard": now - 7201, "deviceMetrics": {"batteryLevel": 101}})
        self.node_update({"num": 22, "user": {"longName": "Shed"}})
        self.key("n")
        screen = self.frame()
        for label in ("Local", "Unknown", "Offline", "Porch", "Shed"):
            self.assertIn(label, screen)
        self.key("DOWN")
        snapshot = self.app.mesh.snapshot()
        self.receive({"from": 22, "rxTime": now, "decoded": {}})  # reorders rows under the cursor
        self.receive({"from": 11, "rxSnr": 0, "rxRssi": -84, "decoded": {"telemetry": {
            "time": now, "healthMetrics": {"heartBpm": 73}, "raw": object()}}})
        self.receive({"from": 11, "decoded": {"telemetry": {
            "environmentMetrics": {"relativeHumidity": 0, "oneWireTemperature": [1.5, -2]}}}})
        self.frame()
        self.assertEqual(self.app.panel.selected_item.address, "!0000000b")
        self.assertFalse(snapshot.messages)
        self.assertFalse(self.app.mesh.snapshot().messages)
        self.assertEqual(next(n for n in snapshot.nodes if n.address == "!0000000b").presence(now, self.radio), "Offline")
        self.key("ENTER")
        self.frame()
        lines = "\n".join(line for line, _ in self.app.panel.view.lines)
        for label in ("Online", "Heart rate  73 bpm", "Relative humidity  0%", "1.5, -2 °C", "External power",
                      "RSSI  -84 dBm", "SNR  0 dB", "Short name  PRCH", "Public key  Present"):
            self.assertIn(label, lines)
        self.assertNotIn("raw", lines)
        with patch.object(mesh, "request_report") as request:
            self.key("t")
            self.key("DOWN")
            self.key("ENTER")
            wait_for(lambda: not self.app.mesh.snapshot().busy)
            request.assert_called_once_with(self.client, "!0000000b", 0, "environment_metrics")
            self.frame()
        self.key("m")
        self.assertEqual(self.app.panel.target, "!0000000b")
        self.key(("paste", b"hello Porch"))
        self.key("ENTER")
        wait_for(lambda: self.app.mesh.snapshot().messages)
        self.client.sendText.assert_called_once_with("hello Porch", destinationId="!0000000b", channelIndex=0, wantAck=True)
        self.assertEqual(self.app.panel.kind, "mesh")
        old_update = self.node_update
        self.key("d")
        wait_for(lambda: self.app.mesh.snapshot().phase == "disconnected")
        self.key("n")
        self.assertIn("Link down", self.frame())
        self.key("ESC")
        self.key("c")
        wait_for(lambda: self.app.mesh.snapshot().radio)
        old_update({"num": 11, "lastHeard": now})
        self.assertEqual([n.address for n in self.app.mesh.snapshot().nodes], [self.radio.node])

    def test_delivery_receipts_correlate_to_packet_destination_and_session(self):
        self.connect()
        link = self.app.mesh

        def send_with_relay(*args, **kwargs):
            self.receive(routing_receipt(0x1234, 99))  # the SDK hasn't returned the ID yet
            return Mock(id=99)

        self.client.sendText.side_effect = send_with_relay
        link.send(self.radio, "!ABCDEF12", "ping")
        wait_for(lambda: link.snapshot().messages and link.snapshot().messages[-1].delivery == "Relayed")
        self.frame()
        self.key("ENTER")
        self.assertIn("Relayed", self.frame())
        self.receive(routing_receipt(0xabcdef12, 99, to=0x5678))
        self.receive(routing_receipt(0xabcdef12, 123, "NO_ROUTE"))
        self.receive(routing_receipt(0x7777, 99))
        self.receive(routing_receipt(0xabcdef12, 99))
        wait_for(lambda: link.snapshot().messages[-1].delivery == "Delivered")
        self.assertIn("Delivered", self.frame())
        self.key("ESC")
        self.assertIn("Delivered", self.frame())
        self.assertNotIn("New mail", self.frame())

        self.client.sendText.side_effect = None
        self.client.sendText.return_value = Mock(id=100)
        with patch.object(mesh, "ACK_WAIT_SECONDS", 0):
            link.send(self.radio, "#0", "roll call")
            wait_for(lambda: link.snapshot().messages[-1].delivery == "Unconfirmed")
        self.receive(routing_receipt(0x1234, 100, "MAX_RETRANSMIT"))
        wait_for(lambda: link.snapshot().messages[-1].delivery == "Failed · MAX_RETRANSMIT")
        self.assertEqual(len(link.snapshot().messages), 2)

    def test_receipt_before_send_returns_survives_link_loss(self):
        self.connect()
        link = self.app.mesh

        def send_then_lose_link(*args, **kwargs):
            self.receive(routing_receipt(42, 99))
            self.lost()
            return Mock(id=99)

        self.client.sendText.side_effect = send_then_lose_link
        link.send(self.radio, "!0000002a", "last message")
        wait_for(lambda: link.snapshot().phase == "disconnected")
        self.assertEqual(link.snapshot().messages[-1].delivery, "Delivered")

        # A new connection can reuse the ID without inheriting the old receipt.
        self.client.sendText.side_effect = None
        self.client.sendText.return_value = Mock(id=99)
        self.key("c")
        wait_for(lambda: link.snapshot().radio)
        link.send(self.radio, "!0000002a", "new session")
        wait_for(lambda: not link.snapshot().busy)
        self.assertEqual([m.delivery for m in link.snapshot().messages], ["Delivered", "Queued"])

    def test_reader_and_frozen_inbox_keep_receipts_after_incoming_traffic(self):
        self.connect()
        link = self.app.mesh
        link.send(self.radio, "!0000002a", "still reading")
        wait_for(lambda: not link.snapshot().busy)
        before = link.snapshot()
        message = before.messages[-1]
        self.frame()
        self.key("ENTER")
        self.assertIn("Queued", self.frame())
        self.receive(routing_receipt(0x1234, message.packet_id))
        self.assertIn("Relayed", self.frame())
        for i in range(100):
            self.receive({"from": 43, "to": 0xffffffff, "decoded": {"text": str(i)}})
        self.assertTrue(all(m.sender is not None for m in link.snapshot().messages))
        self.assertIn("Relayed", self.frame())

        self.receive(routing_receipt(42, message.packet_id))
        self.assertIn("Delivered", self.frame())
        self.assertEqual(before.current_message(message).delivery, "Queued")
        self.key("ESC")
        self.assertIn("Delivered", self.frame())
        self.assertIn("New mail", self.frame())
        self.key("HOME")
        self.assertNotIn("still reading", self.frame())
        self.assertEqual(len(link.snapshot().messages), 100)

    def test_incoming_text_only_once_and_addressed_to_this_client(self):
        self.connect()
        packet = {"from": 42, "id": 7, "to": 0x1234, "decoded": {"text": "ping"}}
        self.receive(packet)
        self.receive(packet)
        self.receive({**packet, "from": 43})  # same ID from another sender
        self.receive({**packet, "from": 0x1234, "to": 42})
        self.receive({**packet, "from": 44, "to": 42})
        self.receive({**packet, "from": 45, "decoded": {"portnum": "RANGE_TEST_APP", "text": "seq 1"}})
        self.assertEqual([m.sender for m in self.app.mesh.snapshot().messages], ["!0000002a", "!0000002b"])

    def test_node_age_and_metrics_follow_receiver_clock_across_partial_reports(self):
        self.connect()
        now = int(time.time())
        self.node_update({"num": 42, "lastHeard": now - 300, "deviceMetrics": {"batteryLevel": 84, "voltage": 4.1}})
        for received, charge in ((now - 30, 0), (now - 90, 82)):
            self.receive({"from": 42, "rxTime": received, "decoded": {"telemetry": {
                "time": 12, "deviceMetrics": {"batteryLevel": charge}}}})
        peer = next(n for n in self.app.mesh.snapshot().nodes if n.address == "!0000002a")
        self.assertEqual(peer.groups["deviceMetrics"], {"batteryLevel": (now - 30, 0), "voltage": (now - 300, 4.1),
                                                       "sampleTime": (now - 30, 12)})
        self.assertEqual(peer.presence(now + 7169, self.radio), "Online")
        self.assertEqual(peer.presence(now + 7170, self.radio), "Offline")
        self.receive({"from": 43, "rxTime": 100, "decoded": {"telemetry": {"time": 100, "localStats": {"noiseFloor": -75}}}})
        peer = next(n for n in self.app.mesh.snapshot().nodes if n.address == "!0000002b")
        self.assertEqual(peer.presence(time.time(), self.radio), "Online")
        from hog.mesh_nodes import field_value
        self.assertEqual(field_value("sampleTime", peer.groups["localStats"]["sampleTime"][1]), "Unsynced (100 s)")


class MeshWireTests(unittest.TestCase):
    """Exercise the optional SDK against a TCP peer with no RF hardware."""

    def test_client_handshake_text_and_local_config_write(self):
        import socket
        from contextlib import ExitStack
        try:
            from meshtastic.protobuf import admin_pb2, mesh_pb2, portnums_pb2, telemetry_pb2
        except ImportError:
            self.skipTest("optional meshtastic SDK is not installed")

        with ExitStack() as stack:
            server = stack.enter_context(socket.socket())
            server.bind(("127.0.0.1", 0))
            server.listen()
            server.settimeout(4)
            link = mesh.MeshLink(server.getsockname())
            stack.callback(link.close)
            link.connect()
            peer, _ = server.accept()
            stack.enter_context(peer)
            peer.settimeout(4)
            stream = stack.enter_context(peer.makefile("rb"))

            def read():
                while stream.read(1) == b"\xc3":  # SDK wake-up preamble
                    pass
                self.assertEqual(stream.read(1), b"\xc3")
                length = int.from_bytes(stream.read(2), "big")
                return mesh_pb2.ToRadio.FromString(stream.read(length))

            def send(frame):
                body = frame.SerializeToString()
                peer.sendall(b"\x94\xc3" + len(body).to_bytes(2, "big") + body)

            handshake = read().want_config_id
            self.assertTrue(handshake)
            FromRadio = mesh_pb2.FromRadio
            me = 0x1234abcd
            send(FromRadio(my_info={"my_node_num": me}))
            send(FromRadio(node_info={"num": me, "user": {"id": "!1234abcd"}}))
            send(FromRadio(node_info={"num": 53, "last_heard": int(time.time()) - 86400,
                                      "user": {"long_name": "Old bench"}}))
            send(FromRadio(channel={"role": "PRIMARY", "settings": {"name": "Bench"}}))
            send(FromRadio(config={"lora": {"region": "EU_868", "tx_enabled": True,
                                            "use_preset": False, "spread_factor": 9, "hop_limit": 3,
                                            "ignore_incoming": [123], "channel_num": 7}}))
            send(FromRadio(config_complete_id=handshake))
            radio = wait_for(lambda: link.snapshot().radio)
            self.assertEqual(radio.channels, ((0, "Bench"),))
            self.assertEqual(radio.settings["modem_preset"], "Custom")
            self.assertTrue(read().HasField("heartbeat"))

            send(FromRadio(packet={"from": 0xfedcba98, "to": 0xffffffff, "id": 456,
                                   "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": b"hello"}}))
            self.assertIn("!fedcba98 #0  hello", wait_for(lambda: link.snapshot().history)[0])
            send(FromRadio(packet={"from": 0xfedcba98, "to": me, "rx_rssi": -76, "decoded": {
                "portnum": "TELEMETRY_APP", "payload": telemetry_pb2.Telemetry(
                    host_metrics={"user_string": "on the bench"}).SerializeToString()}}))
            peer_node = wait_for(lambda: next((n for n in link.snapshot().nodes if "hostMetrics" in n.groups), None))
            self.assertEqual(peer_node.groups["hostMetrics"]["userString"][1], "on the bench")
            self.assertEqual(peer_node.groups["link"]["rssi"][1], -76)
            self.assertEqual(peer_node.presence(time.time(), radio), "Online")
            old = next(n for n in link.snapshot().nodes if n.name == "Old bench")
            self.assertEqual(old.presence(time.time(), radio), "Offline")
            link.request_telemetry(radio, peer_node.address, "health_metrics")
            packet = read().packet
            self.assertEqual((packet.to, packet.decoded.portnum, packet.decoded.want_response),
                             (0xfedcba98, portnums_pb2.TELEMETRY_APP, True))
            self.assertEqual(telemetry_pb2.Telemetry.FromString(packet.decoded.payload).WhichOneof("variant"),
                             "health_metrics")
            send(FromRadio(queueStatus={"mesh_packet_id": packet.id, "free": 4, "maxlen": 4}))
            wait_for(lambda: not link.snapshot().busy)

            link.send(radio, "!fedcba98", "ping")
            packet = read().packet
            self.assertEqual((packet.to, packet.want_ack, packet.decoded.portnum, packet.decoded.payload),
                             (0xfedcba98, True, portnums_pb2.TEXT_MESSAGE_APP, b"ping"))
            send(FromRadio(queueStatus={"mesh_packet_id": packet.id, "free": 4, "maxlen": 4}))
            send(FromRadio(packet={"from": 0xfedcba98, "to": me, "id": 457, "decoded": {
                "request_id": packet.id, "portnum": "ROUTING_APP",
                "payload": mesh_pb2.Routing(error_reason="NONE").SerializeToString()}}))
            wait_for(lambda: link.snapshot().messages[-1].delivery == "Delivered")
            link.configure(radio, {"modem_preset": "SHORT_FAST", "hop_limit": 2})
            packet = read().packet
            self.assertEqual((packet.to, packet.decoded.portnum), (me, portnums_pb2.ADMIN_APP))
            lora = admin_pb2.AdminMessage.FromString(packet.decoded.payload).set_config.lora
            self.assertEqual(lora.ModemPreset.Name(lora.modem_preset), "SHORT_FAST")
            self.assertEqual((lora.use_preset, lora.hop_limit, lora.spread_factor, lora.channel_num,
                              list(lora.ignore_incoming)), (True, 2, 9, 7, [123]))
            self.assertIn("verify", wait_for(lambda: link.snapshot().radio is None and link.snapshot().status))


if __name__ == "__main__":
    unittest.main()
