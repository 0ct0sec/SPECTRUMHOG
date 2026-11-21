# SPDX-License-Identifier: GPL-3.0-or-later
"""The badge discovers a server on the port its configuration actually names."""
import json
import socket
import struct
import time
import types
import unittest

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

    def discover(self, port):
        self.searched.append(port)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.0)
            sock.sendto(bp.DISCOVER, ("127.0.0.1", port))
            data, peer = sock.recvfrom(16)
        if data[:4] != bp.ANNOUNCE:
            return None
        return peer[0], struct.unpack("<H", data[4:6])[0]


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.state, self.engine, self.head = session()
        self.server = badge_server.BadgeServer(self.head, port=0, host="127.0.0.1")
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
        self.assertTrue(self.server.connected)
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
        for kind, fields in ((bp.CONFIG, {"sleep": 0}), (bp.WELCOME, {"proto": 1, "sleep": -1}),
                             (bp.WELCOME, {"proto": 1, "idle": "later"})):
            with self.subTest(kind=kind, fields=fields), self.assertRaises(app.LinkError):
                badge.handle(kind, json.dumps(fields).encode())
            self.assertFalse(badge.welcomed)
            self.assertIsNone(badge.host)
            self.assertEqual((badge.policy["sleep"], hal.saves), (5, 0))


if __name__ == "__main__":
    unittest.main()
