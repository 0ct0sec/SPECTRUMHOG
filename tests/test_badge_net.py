# SPDX-License-Identifier: GPL-3.0-or-later
"""hog's own Wi-Fi network for the badge, against a stand-in for NetworkManager.

Nothing here touches a radio: the network's file lives in a temporary
directory and NetworkManager is an object that records what it is asked.
"""
import contextlib
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
import socket
import stat
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from hog import badge_net as bn
from hog.__main__ import main

NETWORK = bn.Network("hog-1a2b", "pw-of-hogs-network")
FREE, ON_A_NETWORK, SWITCHED_OFF, UNMANAGED = 30, 100, 20, 10


def radio(name="wlan0", state=FREE, **fields):
    if state == ON_A_NETWORK:
        fields.setdefault("connection", "home")
        fields.setdefault("profile", "/profiles/home")
    return bn.Radio(name, "/devices/" + name, state, **fields)


class FakeManager:
    """NetworkManager as badge_net.Manager presents it."""

    def __init__(self, *radios):
        self.list = list(radios)
        self.air = []                               # (channel, strength) of the networks heard
        self.started, self.stopped, self.rejoined, self.closed = [], [], [], 0
        self.states = {}                            # an access point's path -> its state
        self.refuse = ""
        self.becomes = 2                            # the state a started access point reaches: activated

    def set(self, name, state=FREE, **fields):
        self.list = [radio(name, state, **fields) if each.name == name else each for each in self.list]

    def radios(self):
        return list(self.list)

    def heard(self, radio):
        return list(self.air)

    def start(self, radio, network, channel):
        if self.refuse:
            raise bn.NetworkError("%s: %s" % (radio.name, self.refuse))
        path = "/active/%d" % (len(self.started) + 1)
        self.started.append((radio.name, network.ssid, channel))
        self.states[path] = self.becomes
        self.set(radio.name, ON_A_NETWORK, connection=bn.NAME)
        return path

    def state(self, active):
        return self.states.get(active)

    def stop(self, active):
        self.stopped.append(active)
        self.states.pop(active, None)

    def rejoin(self, radio):
        self.rejoined.append((radio.name, radio.profile))

    def close(self):
        self.closed += 1

    def ended_by_someone_else(self, name, state=ON_A_NETWORK):
        """The access point is gone and the radio is doing something else."""
        self.states.clear()
        self.set(name, state)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "spectrumhog" / "badge-network.json"

    def test_a_new_network_has_its_own_name_and_password_and_is_kept_for_the_owner(self):
        self.assertIsNone(bn.load(self.path))
        network, made = bn.ensure(self.path)
        self.assertTrue(made)
        self.assertRegex(network.ssid, r"\Ahog-[0-9a-f]{4}\Z")
        self.assertRegex(network.psk, r"\A[a-z2-9]{20}\Z")
        self.assertEqual((network.host, network.badge, network.prefix, network.netmask),
                         ("10.72.79.1", "10.72.79.2", 24, "255.255.255.0"))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(bn.ensure(self.path), (network, False))           # made once
        self.assertNotEqual(bn.create(self.path).psk, network.psk)         # unless asked for a new one
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(self.path.parent)), ["badge-network.json"])

    def test_simultaneous_pairings_read_the_same_network(self):
        make_name = bn.secrets.token_hex
        ready = threading.Barrier(2)

        def concurrent_name(size):
            ready.wait(timeout=3)
            return make_name(size)

        with mock.patch.object(bn.secrets, "token_hex", concurrent_name), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(bn.ensure, (self.path, self.path)))
        self.assertEqual(sorted(created for _, created in results), [False, True])
        self.assertEqual({network for network, _ in results}, {bn.load(self.path)})

    def test_the_file_is_found_under_the_users_configuration(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/somewhere/else"}):
            self.assertEqual(bn.config_path(), Path("/somewhere/else/spectrumhog/badge-network.json"))
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "relative"}):
            self.assertEqual(bn.config_path(), Path.home() / ".config" / "spectrumhog" / "badge-network.json")

    def test_a_file_that_is_not_a_network_is_refused_with_the_reason(self):
        self.path.parent.mkdir(parents=True)
        good = {"ssid": "hog-1a2b", "psk": "pw-of-hogs-network", "host": "10.72.79.1", "badge": "10.72.79.2",
                "prefix": 24}
        self.path.write_text(json.dumps(good))
        self.assertEqual(bn.load(self.path), NETWORK)
        self.path.write_text(json.dumps({"ssid": "hog-1a2b", "psk": "pw-of-hogs-network"}))
        self.assertEqual(bn.load(self.path), NETWORK)                      # the addresses have defaults
        for change, reason in (({"ssid": ""}, "ssid must be"), ({"ssid": "x" * 33}, "ssid must be"),
                               ({"psk": "short"}, "psk must be"), ({"psk": "pässwörd-long"}, "psk must be"),
                               ({"prefix": 8}, "prefix must be"), ({"host": "hog.local"}, "IPv4 addresses"),
                               ({"badge": "10.72.79.1"}, "two addresses of one private network"),
                               ({"badge": "10.72.80.2"}, "two addresses of one private network"),
                               ({"badge": "10.72.79.255"}, "two addresses of one private network"),
                               ({"host": "8.8.8.1", "badge": "8.8.8.2"}, "two addresses of one private network")):
            self.path.write_text(json.dumps(dict(good, **change)))
            with self.assertRaises(bn.NetworkError) as raised:
                bn.load(self.path)
            self.assertIn(reason, str(raised.exception), change)
            self.assertIn("badge-network.json", str(raised.exception))
        self.path.write_text("[1, 2")
        with self.assertRaises(bn.NetworkError):
            bn.load(self.path)
        self.path.write_bytes(b"\xff")
        with self.assertRaises(bn.NetworkError):
            bn.load(self.path)

    def test_the_quietest_of_the_three_channels_is_chosen(self):
        self.assertEqual(bn.quietest([]), 1)
        self.assertEqual(bn.quietest([(1, 80), (2, 40), (11, 60)]), 6)
        self.assertEqual(bn.quietest([(1, 80), (6, 30), (8, 30), (10, 20), (13, 20)]), 11)   # 4 to 8 count against 6
        self.assertEqual(bn.quietest([(3, 10), (6, 90), (11, 90)]), 1)

    def test_the_option_takes_auto_off_or_an_interface(self):
        for good in ("auto", "off", "wlan0", "wlx00c0cab4b58c", "uap0"):
            self.assertEqual(bn.interface_argument(good), good)
        for bad in ("", "wlan 0", "a-name-longer-than-linux-allows", "../wlan0"):
            with self.assertRaises(ValueError):
                bn.interface_argument(bad)


class NetworkTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("FREE_FOR_S", 0.15), ("WATCH_S", 0.02), ("RETRY_S", 0.2), ("START_TIMEOUT_S", 0.3)):
            self.addCleanup(setattr, bn, name, getattr(bn, name))
            setattr(bn, name, value)
        self.log = []

    def network(self, manager, **options):
        network = bn.BadgeNetwork(NETWORK, log=self.log.append, manager=lambda: manager, **options)
        self.addCleanup(network.close)
        network.start()
        return network

    def wait(self, condition, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.01)
        return bool(condition())

    def test_a_radio_without_a_network_carries_hogs(self):
        manager = FakeManager(radio("wlan0"))
        manager.air = [(1, 70), (6, 20), (11, 60)]
        started = time.monotonic()
        network = self.network(manager)
        self.assertTrue(self.wait(lambda: network.up))
        self.assertGreaterEqual(time.monotonic() - started, 0.15)          # not before it had stayed free a while
        self.assertEqual(manager.started, [("wlan0", "hog-1a2b", 6)])
        self.assertEqual(self.log, ["Badge network hog-1a2b on wlan0, channel 6"])
        self.assertEqual(network.status, {"state": "up", "ssid": "hog-1a2b", "interface": "wlan0", "channel": 6})
        network.close()
        self.assertEqual((manager.stopped, manager.rejoined, manager.closed), (["/active/1"], [], 1))
        self.assertFalse(network.up)

    def test_a_radio_hog_listens_with_is_never_chosen_by_itself(self):
        manager = FakeManager(radio("wlan1"), radio("wlan0", ON_A_NETWORK))
        network = self.network(manager, exclude={"wlan1"})
        self.assertTrue(self.wait(lambda: self.log))
        time.sleep(0.3)
        self.assertEqual(manager.started, [])
        self.assertEqual(self.log, [
            'Badge network not started: wlan1 is in use by this session; '
            'wlan0 is on "home" (--badge-ap wlan0 takes it)'])

    def test_an_idle_card_carries_the_network_while_another_radio_keeps_its_own(self):
        manager = FakeManager(radio("wlan1"), radio("wlan0", ON_A_NETWORK))
        network = self.network(manager)
        self.assertTrue(self.wait(lambda: network.up))
        self.assertEqual(manager.started, [("wlan1", "hog-1a2b", 1)])
        self.assertEqual(self.log, ["Badge network hog-1a2b on wlan1, channel 1"])

    def test_a_named_radio_the_session_is_using_is_not_taken(self):
        manager = FakeManager(radio("wlan1"))
        network = self.network(manager, interface="wlan1", exclude=lambda: {"wlan1"})
        self.assertTrue(self.wait(lambda: self.log))
        time.sleep(0.3)
        self.assertEqual(manager.started, [])
        self.assertEqual(self.log, ["Badge network not started: wlan1 is in use by this session"])

    def test_a_listen_pauses_the_network_and_the_card_carries_it_again_when_free(self):
        held = set()
        manager = FakeManager(radio("wlan1"), radio("wlan0", ON_A_NETWORK))
        network = self.network(manager, exclude=lambda: set(held))
        self.assertTrue(self.wait(lambda: network.up))
        held.add("wlan1")
        self.assertTrue(network.yield_if_excluded(timeout=2))
        self.assertFalse(network.up)
        self.assertTrue(any(line.endswith("paused: wlan1 is in use by this session") for line in self.log))
        self.assertEqual(manager.rejoined, [])          # the listen wants the radio; its old network stays off
        manager.set("wlan1", FREE)
        held.clear()
        self.assertTrue(self.wait(lambda: network.up and len(manager.started) == 2))

    def test_a_radio_on_a_network_is_left_alone_until_it_is_free(self):
        manager = FakeManager(radio("wlan0", ON_A_NETWORK))
        network = self.network(manager)
        self.assertTrue(self.wait(lambda: self.log))
        time.sleep(0.2)                                                    # said once, however long it lasts
        self.assertEqual((manager.started, len(self.log)), ([], 1))
        manager.set("wlan0", FREE)                                         # out of that network's reach
        self.assertTrue(self.wait(lambda: network.up))
        self.assertEqual(self.log[-1], "Badge network hog-1a2b on wlan0, channel 1")
        network.close()
        self.assertEqual(manager.rejoined, [])                             # it was on nothing when hog took it

    def test_a_radio_free_for_a_moment_only_is_not_taken(self):
        manager = FakeManager(radio("wlan0"))
        network = self.network(manager)
        time.sleep(0.07)
        manager.set("wlan0", ON_A_NETWORK)                                 # NetworkManager found its network again
        time.sleep(0.4)
        self.assertEqual(manager.started, [])
        self.assertFalse(network.up)

    def test_a_named_radio_is_taken_from_its_network_and_put_back(self):
        manager = FakeManager(radio("wlan1"), radio("wlan0", ON_A_NETWORK))
        network = self.network(manager, interface="wlan0")
        self.assertTrue(self.wait(lambda: network.up))
        self.assertEqual(manager.started, [("wlan0", "hog-1a2b", 1)])
        self.assertEqual(self.log, ['Badge network hog-1a2b on wlan0, channel 1; wlan0 left "home" until hog exits'])
        network.close()
        self.assertEqual((manager.stopped, manager.rejoined), (["/active/1"], [("wlan0", "/profiles/home")]))

    def test_a_named_radio_that_cannot_carry_the_network_is_named_with_the_reason(self):
        for fields, reason in ((dict(can_ap=False), "wlan0 cannot be an access point"),
                               (dict(has_24=False), "wlan0 has no 2.4 GHz band, the only one the badge has"),
                               (dict(state=SWITCHED_OFF), "wlan0 is switched off"),
                               (dict(state=UNMANAGED), "wlan0 is not managed by NetworkManager")):
            del self.log[:]
            manager = FakeManager(radio("wlan0", **fields))
            network = self.network(manager, interface="wlan0")
            self.assertTrue(self.wait(lambda: self.log))
            self.assertEqual(self.log, ["Badge network not started: " + reason])
            network.close()
        del self.log[:]
        network = self.network(FakeManager(radio("wlan0")), interface="wlan7")
        self.assertTrue(self.wait(lambda: self.log))
        self.assertEqual(self.log, ["Badge network not started: wlan7 is not a Wi-Fi interface NetworkManager knows"])

    def test_hog_does_not_fight_for_a_radio_someone_took_back(self):
        manager = FakeManager(radio("wlan0", ON_A_NETWORK))
        network = self.network(manager, interface="wlan0")
        self.assertTrue(self.wait(lambda: network.up))
        manager.ended_by_someone_else("wlan0")                             # another network chosen by hand
        self.assertTrue(self.wait(lambda: not network.up))
        time.sleep(0.4)
        self.assertEqual(len(manager.started), 1)                          # named, but taken only once
        self.assertEqual(self.log[1:], ["Badge network hog-1a2b on wlan0 ended",
                                        'Badge network not started: wlan0 is on "home"'])
        manager.set("wlan0", FREE)
        self.assertTrue(self.wait(lambda: network.up))                     # free again: hog's network returns
        network.close()
        self.assertEqual(manager.rejoined, [])                             # the radio was on nothing this time

    def test_wifi_switched_off_and_on_again_brings_the_network_back(self):
        manager = FakeManager(radio("wlan0"))
        network = self.network(manager)
        self.assertTrue(self.wait(lambda: network.up))
        manager.ended_by_someone_else("wlan0", SWITCHED_OFF)
        self.assertTrue(self.wait(lambda: len(self.log) == 3))
        self.assertEqual(self.log[1:], ["Badge network hog-1a2b on wlan0 ended",
                                        "Badge network not started: wlan0 is switched off"])
        manager.set("wlan0", FREE)
        self.assertTrue(self.wait(lambda: network.up))
        self.assertEqual(len(manager.started), 2)

    def test_a_refusal_is_said_once_and_tried_again_later(self):
        manager = FakeManager(radio("wlan0"))
        manager.refuse = "802.1x supplicant failed"
        network = self.network(manager)
        self.assertTrue(self.wait(lambda: manager.closed >= 2))            # refused twice, a fresh connection each
        self.assertEqual(self.log, ["Badge network: wlan0: 802.1x supplicant failed"])
        manager.refuse = ""
        self.assertTrue(self.wait(lambda: network.up))

    def test_a_radio_that_does_not_become_an_access_point_is_given_back(self):
        manager = FakeManager(radio("wlan0", ON_A_NETWORK))
        manager.becomes = 1                                                # activating, and never more
        network = self.network(manager, interface="wlan0")
        self.assertTrue(self.wait(lambda: self.log))
        self.assertEqual(self.log, ["Badge network: wlan0 did not become an access point"])
        self.assertEqual((manager.stopped, manager.rejoined), (["/active/1"], [("wlan0", "/profiles/home")]))
        self.assertFalse(network.up)

    def test_without_the_dbus_module_the_session_goes_on_and_says_what_to_install(self):
        def missing():
            raise bn.NetworkError("needs python3-dbus (sudo apt install python3-dbus)")

        network = bn.BadgeNetwork(NETWORK, log=self.log.append, manager=missing)
        network.start()
        network.join(timeout=3.0)
        self.assertFalse(network.is_alive())                               # nothing will change: no more tries
        self.assertEqual(self.log, ["Badge network: needs python3-dbus (sudo apt install python3-dbus)"])
        network.close()


class FakeDBus(types.SimpleNamespace):
    """The parts of dbus-python that Manager.start uses, without the bus."""

    class DBusException(Exception):
        def get_dbus_message(self):
            return str(self)

    def __init__(self):
        super().__init__(Array=lambda values, signature=None: list(values),
                         Dictionary=lambda values, signature=None: dict(values),
                         ByteArray=bytes, UInt32=int, Int32=int, ObjectPath=str)


class ManagerTests(unittest.TestCase):
    def manager(self):
        manager = bn.Manager.__new__(bn.Manager)                           # no bus: only what is sent matters
        manager._dbus = FakeDBus()
        manager._nm = mock.Mock()
        manager._nm.AddAndActivateConnection2.return_value = ("/profiles/9", "/active/9", {})
        return manager

    def test_the_access_point_is_wpa2_private_and_dies_with_hog(self):
        manager = self.manager()
        self.assertEqual(manager.start(radio("wlan0"), NETWORK, 11), "/active/9")
        (settings, device, specific, options), keywords = manager._nm.AddAndActivateConnection2.call_args
        self.assertEqual((device, specific), ("/devices/wlan0", "/"))
        # Gone with the process that asked, and never written to disk.
        self.assertEqual(options, {"persist": "volatile", "bind-activation": "dbus-client"})
        self.assertEqual(settings["connection"], {"id": "hog-badge", "type": "802-11-wireless",
                                                  "autoconnect": False, "interface-name": "wlan0"})
        self.assertEqual(settings["802-11-wireless"], {"ssid": b"hog-1a2b", "mode": "ap", "band": "bg", "channel": 11})
        self.assertEqual(settings["802-11-wireless-security"],
                         {"key-mgmt": "wpa-psk", "proto": ["rsn"], "pairwise": ["ccmp"], "group": ["ccmp"],
                          "pmf": 1, "psk": "pw-of-hogs-network"})
        # hog's address and nothing shared: no address service, no forwarding, no default route.
        self.assertEqual(settings["ipv4"], {"method": "manual", "never-default": True,
                                            "address-data": [{"address": "10.72.79.1", "prefix": 24}]})
        self.assertEqual(settings["ipv6"], {"method": "disabled"})

    def test_a_refusal_by_networkmanager_names_the_radio_and_the_reason(self):
        manager = self.manager()
        manager._nm.AddAndActivateConnection2.side_effect = FakeDBus.DBusException("Not   authorized to\ncontrol networking.")
        with self.assertRaises(bn.NetworkError) as raised:
            manager.start(radio("wlan0"), NETWORK, 1)
        self.assertEqual(str(raised.exception), "wlan0: Not authorized to control networking.")


class CommandLineTests(unittest.TestCase):
    def run_hog(self, *arguments, network=NETWORK):
        with socket.socket() as sock:
            sock.bind(("", 0))
            port = sock.getsockname()[1]
        with mock.patch.object(bn, "load", return_value=network), \
                mock.patch.object(bn, "BadgeNetwork") as made, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as error:
            try:
                code = main(["--demo", "--frames", "3", "--size", "80x24", "--badge", str(port), *arguments])
            except SystemExit as exc:
                code = exc.code
        return code, made, error.getvalue()

    def test_a_headless_run_puts_no_access_point_on_the_air_unless_told_to(self):
        code, made, error = self.run_hog()
        self.assertEqual(code, 0)
        made.assert_not_called()
        code, made, error = self.run_hog("--badge-ap", "off")
        made.assert_not_called()

    def test_the_network_lasts_as_long_as_the_session(self):
        code, made, error = self.run_hog("--badge-ap", "wlan9")
        self.assertEqual(code, 0)
        (network,), options = made.call_args
        self.assertEqual((network, options["interface"]), (NETWORK, "wlan9"))
        self.assertEqual(made.return_value.method_calls, [mock.call.start(), mock.call.close()])
        code, made, error = self.run_hog("--badge-ap", "auto")
        self.assertEqual(made.call_args[1]["interface"], "auto")

    def test_without_a_paired_badge_there_is_no_network_to_start(self):
        code, made, error = self.run_hog("--badge-ap", "auto", network=None)
        self.assertEqual(code, 0)
        made.assert_not_called()

    def test_the_option_belongs_to_the_badge_link(self):
        with contextlib.redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit) as raised:
            main(["--demo", "--frames", "2", "--badge-ap", "wlan0"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("--badge-ap belongs to the badge link; add --badge", error.getvalue())
        code, made, error = self.run_hog("--badge-ap", "wlan 0")
        self.assertEqual(code, 2)
        self.assertIn("use auto, off or a Wi-Fi interface such as wlan0", error)


if __name__ == "__main__":
    unittest.main()
