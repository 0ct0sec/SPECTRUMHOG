# SPDX-License-Identifier: GPL-3.0-or-later
"""The badge discovers a server on the port its configuration actually names."""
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

    def show_picture(self, hal):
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
        self.show_picture(hal)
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


if __name__ == "__main__":
    unittest.main()
