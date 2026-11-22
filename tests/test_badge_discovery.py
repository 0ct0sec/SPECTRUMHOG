# SPDX-License-Identifier: GPL-3.0-or-later
"""Find the paired uConsole on the configured port, including after its address moves."""
import json
import socket
import struct
import time
import types
import unittest
from unittest import mock

from hog import badge_proto as bp, badge_server
from tests.test_badge import FakeBadge, app, session


class ConfiguredBadge(FakeBadge):
    """Keep the app's configuration readers; send discovery over loopback."""

    def __init__(self, config):
        super().__init__(bp.PORT)
        self.config = config
        self.searched = []

    configured_host = app.Hardware.configured_host
    own_host = app.Hardware.own_host

    def discover(self, port, paired_name):
        self.searched.append(port)
        return super().discover(port, paired_name)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.state, self.engine, self.head = session()
        self.server = badge_server.BadgeServer(self.head, port=0, host="127.0.0.1")
        self.server.paired_name = "hog-a123"
        self.server.start()
        self.addCleanup(self.server.close)

    def show_picture(self, hal, badge=None):
        if badge is None:
            badge = app.Badge(hal)
            self.addCleanup(badge.close)
        badge.connect()
        deadline = time.monotonic() + 3.0
        while not hal.shown and time.monotonic() < deadline:
            for kind, payload in badge.receive(50):
                badge.handle(kind, payload)
        self.assertTrue(badge.welcomed)
        self.assertTrue(hal.shown)
        return badge

    def test_a_shared_network_discovers_and_receives_on_the_configured_port(self):
        hal = ConfiguredBadge(types.SimpleNamespace(HOG_PORT=self.server.port))
        badge = self.show_picture(hal)
        self.assertEqual(hal.searched, [self.server.port])
        self.assertEqual(badge.find(), ("127.0.0.1", self.server.port))
        self.assertEqual(hal.searched, [self.server.port])

    def test_hogs_own_network_uses_the_same_configured_port_without_discovery(self):
        hal = ConfiguredBadge(types.SimpleNamespace(HOG_PORT=self.server.port, HOG_NET_HOST="127.0.0.1"))
        hal.own, hal.on = "hog-test", "hog-test"
        self.show_picture(hal)
        self.assertEqual(hal.searched, [])

    def test_a_stale_cached_address_falls_back_to_the_configured_discovery_port(self):
        hal = ConfiguredBadge(types.SimpleNamespace(HOG_PORT=self.server.port))
        badge = app.Badge(hal)
        badge.host = ("192.0.2.1", self.server.port)
        self.assertEqual(badge.find(), ("192.0.2.1", self.server.port))
        self.assertEqual(badge.find(), ("127.0.0.1", self.server.port))
        self.assertEqual(hal.searched, [self.server.port])

    def test_two_uconsoles_on_the_same_port_after_a_cached_address_changes_owner(self):
        port = self.server.port
        _, other_engine, other_head = session()
        other = badge_server.BadgeServer(other_head, port=port, host="127.0.0.2")
        other.paired_name = "hog-b456"
        other.start()
        self.addCleanup(other.close)
        # The second console already has someone using it.
        resident = self.show_picture(FakeBadge(port, host="127.0.0.2"))

        hal = ConfiguredBadge(types.SimpleNamespace(HOG_PORT=port))
        hal.own = self.server.paired_name
        hal._broadcasts = lambda: ["127.0.0.2", "127.0.0.1"]
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        badge.host = ("127.0.0.2", port)
        badge.connect()
        with self.assertRaisesRegex(app.LinkError, "closed"):
            badge.receive(2000)
        self.assertFalse(badge.welcomed)
        badge.close()
        self.assertEqual(hal.searched, [])

        self.show_picture(hal, badge)
        self.assertEqual(hal.searched, [port])
        self.assertEqual(badge.host, ("127.0.0.1", port))
        for connected in (resident, badge):
            connected.hal.held = {app.BUTTON_UP}
            connected.keys()
        deadline = time.monotonic() + 2
        while not (self.head.link.get("keys") and other_head.link.get("keys")) and time.monotonic() < deadline:
            time.sleep(0.01)
        for engine in (self.engine, other_engine):
            self.assertEqual(engine.take(), [("control", "RIGHT")])

    def test_discovery_ignores_unrelated_replies_while_waiting_for_its_pair(self):
        hal = FakeBadge(self.server.port)
        name = "hog-ł" + "x" * 26   # a full 32-byte SSID
        port = struct.pack("<H", self.server.port)
        packets = [bp.ANNOUNCE + port, bp.PAIRED_ANNOUNCE + port + b"other",
                   bp.PAIRED_ANNOUNCE + b"\x00\x00" + name.encode(), bp.PAIRED_ANNOUNCE + port + name.encode()]
        sock = mock.Mock()
        sock.recvfrom.side_effect = [(data, ("127.0.0.1", 9876)) for data in packets]
        with mock.patch.object(app.socket, "socket", return_value=sock):
            self.assertEqual(hal.discover(self.server.port, name), ("127.0.0.1", self.server.port))
        sock.sendto.assert_called_once_with(bp.PAIRED_DISCOVER + name.encode(), ("127.0.0.1", self.server.port))
        sock.close.assert_called_once_with()

    def test_an_explicit_shared_host_can_welcome_without_a_pair_name(self):
        hal = ConfiguredBadge(types.SimpleNamespace(HOG_PORT=self.server.port, HOG_HOST="127.0.0.1"))
        hal.own = "paired-elsewhere"
        badge = self.show_picture(hal)
        self.assertEqual(hal.searched, [])
        self.assertNotIn("pair", badge.policy)

    def test_an_old_address_that_accepts_tcp_but_cannot_welcome_is_rediscovered(self):
        hal = ConfiguredBadge(types.SimpleNamespace(HOG_PORT=self.server.port))
        badge = app.Badge(hal)
        self.addCleanup(badge.close)
        with socket.socket() as old_host:
            old_host.bind(("127.0.0.1", 0))
            old_host.listen(1)
            badge.host = old_host.getsockname()
            badge.connect()
            with old_host.accept()[0] as peer:
                peer.settimeout(1)
                reader, messages = bp.Reader(), []
                while not messages:
                    data = peer.recv(4096)
                    self.assertTrue(data)
                    messages = reader.feed(data)
                self.assertEqual(messages[0][0], bp.HELLO)
                hal.held = {app.BUTTON_UP}
                badge.keys()
                peer.sendall(bp.json_message(bp.WELCOME, {"proto": bp.VERSION + 1}))
                with self.assertRaisesRegex(app.LinkError, "protocol"):
                    for kind, payload in badge.receive(1000):
                        badge.handle(kind, payload)
                self.assertFalse(badge.welcomed)
                badge.close()
                self.assertEqual(peer.recv(64), b"")   # no button reached the old service
        self.assertEqual(hal.searched, [])
        self.show_picture(hal, badge)
        self.assertEqual(hal.searched, [self.server.port])
        self.assertEqual(badge.host, ("127.0.0.1", self.server.port))

    def test_only_a_valid_welcome_can_set_the_badges_sleep_or_cache_the_host(self):
        hal = FakeBadge(self.server.port, state={"sleep": 5})
        badge = app.Badge(hal)
        badge.net, badge.target = "shared", ("127.0.0.1", self.server.port)
        badge.pair = self.server.paired_name
        for kind, fields in ((bp.CONFIG, {"sleep": 0}), (bp.WELCOME, {"proto": 1, "sleep": -1}),
                             (bp.WELCOME, {"proto": 1, "idle": "later"}),
                             (bp.WELCOME, {"proto": 1, "sleep": 0}),
                             (bp.WELCOME, {"proto": 1, "pair": "another hog", "sleep": 0})):
            with self.subTest(kind=kind, fields=fields), self.assertRaises(app.LinkError):
                badge.handle(kind, json.dumps(fields).encode())
            self.assertFalse(badge.welcomed)
            self.assertIsNone(badge.host)
            self.assertEqual((badge.policy["sleep"], hal.saves), (5, 0))


if __name__ == "__main__":
    unittest.main()
