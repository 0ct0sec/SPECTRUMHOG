# SPDX-License-Identifier: GPL-3.0-or-later
"""The badge link as the terminal has it: started and stopped, shown, steered, its settings kept.

Nothing here needs the badge or a radio: the link listens on a port of the
test's own on the loopback interface, and hog's network is a stand-in.
"""
import contextlib
import json
import socket
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from hog import actions, badge_link, badge_net, badge_proto as bp, key_reference, power, theme
from hog.app import App
from hog.engine import State, configure_start
from hog.radios import AC1200_PROFILE, AIOV2_PROFILE
from tests.test_badge import FakeBadge, app as badge_app

NETWORK = badge_net.Network("hog-1a2b", "pw-of-hogs-network")


class RadiosInUseTests(unittest.TestCase):
    def engine(self, **fields):
        engine = types.SimpleNamespace(
            _radio_held=False, _survey_active=False, state=None, receivers=None,
            monitor_worker=None, bluetooth_worker=None, wifi_worker=None)
        for name, value in fields.items():
            setattr(engine, name, value)
        return engine

    def test_an_idle_card_is_free_for_the_badge(self):
        self.assertEqual(badge_link.radios_in_use(self.engine(), "wlan1"), frozenset())
        self.assertEqual(badge_link.radios_in_use(self.engine(), ""), frozenset())
        self.assertEqual(badge_link.radios_in_use(None, "wlan1"), frozenset())

    def test_a_listen_names_the_card(self):
        self.assertEqual(badge_link.radios_in_use(self.engine(_radio_held=True), "wlan1"), frozenset({"wlan1"}))
        self.assertEqual(badge_link.radios_in_use(self.engine(_survey_active=True), "wlan1"), frozenset({"wlan1"}))
        profile = types.SimpleNamespace(key="ac1200")
        self.assertEqual(badge_link.radios_in_use(
            self.engine(state=types.SimpleNamespace(profile=profile)), "wlan1"), frozenset({"wlan1"}))
        alive = types.SimpleNamespace(is_alive=lambda: True)
        self.assertEqual(badge_link.radios_in_use(self.engine(bluetooth_worker=alive), "wlan1"),
                         frozenset({"wlan1"}))
        scanning = types.SimpleNamespace(radio=object(), activity_done=threading.Event())
        self.assertEqual(badge_link.radios_in_use(self.engine(wifi_worker=scanning), "wlan1"), frozenset({"wlan1"}))
        idle = types.SimpleNamespace(radio=None, activity_done=threading.Event())
        idle.activity_done.set()
        self.assertEqual(badge_link.radios_in_use(self.engine(wifi_worker=idle), "wlan1"), frozenset())


class FakeEngine:
    def __init__(self):
        self.row_taps, self.events = [], []

    def log(self, message):
        self.events.append(message)

    def post(self, command, *args):
        done = threading.Event()
        done.set()
        return done


def text_of(lines):
    return [line[0] if isinstance(line, tuple) else line for line in lines]


class LinkTests(unittest.TestCase):
    def link(self, **settings):
        state = State(profile=AIOV2_PROFILE)
        configure_start(state, "fm", "LIVE")
        link = badge_link.BadgeLink(FakeEngine(), state, threading.Lock())
        link.port, link.access_point = 0, "off"
        for name, value in settings.items():
            setattr(link, name, value)
        self.addCleanup(link.close)
        return link

    def test_the_link_is_off_until_started_and_leaves_nothing_behind_when_stopped(self):
        link = self.link()
        self.assertFalse(link.running)
        self.assertEqual((link.readout(), link.notices(), link.engine.row_taps), (None, [], []))
        with mock.patch.object(badge_net, "config_path", return_value=Path("/nonexistent/badge-network.json")):
            self.assertEqual(link.status(), {"running": False, "port": 0, "paired": False})
            link.start()
        link.start()                                                       # already running: the same link
        port = link.server.port
        self.assertTrue(link.running and link.server.is_alive())
        self.assertEqual(link.engine.events, ["Badge server listening on port %d" % port])
        self.assertEqual(len(link.engine.row_taps), 1)                     # the head's waterfall tap, once
        status = link.status()
        self.assertEqual((status["running"], status["port"], status["state"], status["network"]),
                         (True, port, "waiting", {"state": "off"}))
        self.assertEqual((status["interval"], status["sleep"], status["white"]), ("2 s", "off", False))
        self.assertEqual(link.readout(), ("BADGE --", "off"))
        with socket.socket() as sock:
            self.assertNotEqual(sock.connect_ex(("127.0.0.1", port)), 111)     # it listens
        link.stop()
        self.assertFalse(link.running)
        self.assertEqual((link.engine.row_taps, link.engine.events[-1]), ([], "Badge link stopped"))
        with socket.socket() as sock:
            sock.bind(("", port))                                          # the port is free again
        link.stop()                                                        # stopped twice: nothing to do
        self.assertEqual(link.engine.events.count("Badge link stopped"), 1)

    def test_a_port_in_use_is_an_error_and_starts_nothing(self):
        with socket.socket() as taken:
            taken.bind(("", 0))
            taken.listen(1)
            link = self.link(port=taken.getsockname()[1])
            with self.assertRaises(OSError):
                link.start()
        self.assertFalse(link.running)
        self.assertEqual((link.engine.row_taps, link.engine.events), ([], []))

    def test_hogs_network_runs_on_the_radio_the_session_named_and_ends_with_the_link(self):
        link = self.link(access_point="wlan9", exclude=lambda: {"wlan1"})
        with mock.patch.object(badge_net, "load", return_value=NETWORK), \
                mock.patch.object(badge_net, "BadgeNetwork") as made:
            made.return_value.status = {"state": "up", "ssid": "hog-1a2b", "interface": "wlan9", "channel": 6}
            link.start()
            (network,), options = made.call_args
            self.assertEqual((network, options["interface"], options["exclude"]()), (NETWORK, "wlan9", {"wlan1"}))
            made.return_value.start.assert_called_once_with()
            self.assertEqual(link.status()["network"],
                             {"state": "up", "ssid": "hog-1a2b", "interface": "wlan9", "channel": 6})
            link.stop()
            made.return_value.close.assert_called_once_with()              # the radio goes back to what it was doing

    def test_without_a_pairing_the_link_runs_and_says_why_there_is_no_network(self):
        link = self.link(access_point="auto")
        with mock.patch.object(badge_net, "load", return_value=None), \
                mock.patch.object(badge_net, "BadgeNetwork") as made:
            link.start()
        made.assert_not_called()
        self.assertTrue(link.running)                                      # a shared network may still carry the link
        self.assertEqual(link.status()["network"],
                         {"state": "none", "reason": "no badge is paired (tools/badger_install.py)"})
        self.assertIn("Badge network not started: no badge is paired (tools/badger_install.py)", link.engine.events)
        link.stop()
        with mock.patch.object(badge_net, "load", side_effect=badge_net.NetworkError("badge-network.json: not JSON")):
            link.start()
        self.assertEqual(link.status()["network"], {"state": "none", "reason": "badge-network.json: not JSON"})
        self.assertIn("Badge network: badge-network.json: not JSON", link.engine.events)

    def test_shared_only_link_answers_discovery_for_its_pair_with_the_ap_off(self):
        link = self.link(access_point="off")
        with mock.patch.object(badge_net, "load", return_value=NETWORK), \
                mock.patch.object(badge_net, "BadgeNetwork") as network:
            link.start()
        network.assert_not_called()
        hal = FakeBadge(link.server.port)
        self.assertEqual(hal.discover(link.server.port, NETWORK.ssid), ("127.0.0.1", link.server.port))
        panel = " ".join(text_of(badge_link.lines(link.status(), 60)))
        self.assertIn("paired name " + NETWORK.ssid, panel)

    def test_the_badges_settings_are_kept_from_one_session_to_the_next(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "spectrumhog" / "badge.json"             # the folder is made when first needed
            link = self.link(settings_path=path)
            link.start()
            self.assertFalse(path.exists())                                # nothing changed: nothing written
            self.assertEqual(link.next_interval(), "Badge: a picture every 5 s")
            self.assertEqual(link.toggle_white(), "Badge: black on white")
            self.assertEqual(json.loads(path.read_text()), {"interval": 5.0, "white": True, "range_nm": 50})
            link.head.range_index = 3                                      # and what the badge's own menu changes
            link.head._changed()
            self.assertEqual(json.loads(path.read_text())["range_nm"], 100)
            link.stop()
            later = self.link(settings_path=path)
            later.start()
            self.assertEqual((later.head.interval_s, later.head.invert, later.head.range_index), (5.0, True, 3))
            self.assertEqual(later.status()["interval"], "5 s")
            later.stop()
            path.write_text("{ not json")                                  # a damaged file is the same as none
            damaged = self.link(settings_path=path)
            damaged.start()
            self.assertEqual((damaged.head.interval_s, damaged.head.invert), (2.0, False))

    def test_a_link_stopped_and_started_again_keeps_its_settings_without_a_file(self):
        link = self.link()
        link.start()
        link.next_interval()
        link.toggle_white()
        link.stop()
        link.start()
        self.assertEqual((link.head.interval_s, link.head.invert), (5.0, True))

    def test_a_setting_that_cannot_be_written_still_applies_and_says_so(self):
        with tempfile.TemporaryDirectory() as folder:
            blocker = Path(folder) / "file"
            blocker.write_text("")
            link = self.link(settings_path=blocker / "badge.json")         # a folder cannot be made under a file
            link.start()
            said = link.next_interval()
            self.assertTrue(said.startswith("Badge: a picture every 5 s (not saved: "), said)
            self.assertEqual(link.head.interval_s, 5.0)

    def test_sleep_and_a_clean_redraw_are_asked_of_the_running_link(self):
        link = self.link()
        self.assertEqual((link.next_interval(), link.next_sleep(), link.toggle_white(), link.refresh()),
                         ("", "", "", ""))                                 # no link: nothing to change, nothing to say
        link.start()
        self.assertEqual(link.next_sleep(), "Badge: sleep between pictures 1 min")
        self.assertEqual((link.head.sleep_min, link.status()["sleep"]), (1, "1 min"))
        # Chosen in the terminal: the badge's own kept setting does not replace it at its next greeting.
        self.assertTrue(link.server._greeted)
        self.assertEqual(link.refresh(), "Badge: clean redraw with its next picture")
        self.assertTrue(link.head.full_refresh)


class WordsTests(unittest.TestCase):
    """What the panel, the header and About say; plain functions of the link's status."""
    UP = {"state": "up", "ssid": "hog-1a2b", "interface": "wlan1", "channel": 6}

    def status(self, **fields):
        status = {"running": True, "port": 47873, "state": "connected", "for_s": 725.0, "wake_in": None,
                  "late": False, "app": "1.5.1", "fw": "1.23.0", "peer": "10.72.79.2", "net": "own", "rssi": -52,
                  "supply": bp.SUPPLY_USB, "shown": 412, "shown_ms": 1098, "keys": 37, "network": self.UP,
                  "interval": "2 s", "sleep": "off", "white": False}
        status.update(fields)
        return status

    def test_a_connected_badge(self):
        lines = badge_link.lines(self.status(), 72)
        self.assertEqual(text_of(lines), [
            "Link      connected for 12 min over hog's own network",
            "Badge     10.72.79.2, app 1.5.1, MicroPython 1.23.0",
            "Signal    -52 dBm",
            "Battery   on USB power",
            "Pictures  412 shown, the last in 1.1 s; 37 button events",
            "Network   hog-1a2b on wlan1, channel 6",
            "",
            "Picture   every 2 s (p)",
            "Sleep     off between pictures (s)",
            "Display   white on black (w); r redraws it cleanly"])
        self.assertEqual(lines[0][1], theme.LIME)
        self.assertEqual(badge_link.readout(self.status()), ("BADGE USB", "ok"))
        self.assertEqual(badge_link.summary(self.status()), "connected over hog's own network")

    def test_the_battery_and_a_weak_signal(self):
        lines = badge_link.lines(self.status(supply=197, rssi=-88, net="shared", keys=1, white=True, sleep="5 min"), 72)
        text = text_of(lines)
        self.assertEqual(text[0], "Link      connected for 12 min over a shared network")
        self.assertEqual(text[2:5], ["Signal    -88 dBm, weak", "Battery   81% (3.94 V)",
                                     "Pictures  412 shown, the last in 1.1 s; 1 button event"])
        self.assertEqual(lines[2][1], theme.WARN)
        self.assertEqual(text[-2:], ["Sleep     5 min between pictures (s)",
                                     "Display   black on white (w); r redraws it cleanly"])
        self.assertEqual(badge_link.readout(self.status(supply=197)), ("BADGE 81%", "ok"))
        low = self.status(supply=170)                                      # 3.40 V: a lithium cell nearly empty
        self.assertEqual(text_of(badge_link.lines(low, 72))[3], "Battery   5% (3.40 V), low")
        self.assertEqual(badge_link.readout(low), ("BADGE 5%", "low"))
        cells = self.status(supply=145)                                    # 2.9 V: two AAA cells
        self.assertEqual(text_of(badge_link.lines(cells, 72))[3], "Battery   2.90 V, no lithium cell")
        self.assertEqual(badge_link.readout(cells), ("BADGE 2.9V", "ok"))
        self.assertEqual(badge_link.battery_text(115), ("2.30 V, no lithium cell; nearly empty", True))
        silent = self.status(supply=None, rssi=0, shown=0)                 # an app that reports neither
        self.assertEqual([line.split()[0] for line in text_of(badge_link.lines(silent, 72)) if line][:3],
                         ["Link", "Badge", "Network"])
        self.assertEqual(badge_link.readout(silent), ("BADGE on", "ok"))

    def test_a_badge_asleep_is_due_back_at_a_time_and_late_after_it(self):
        asleep = self.status(state="asleep", for_s=40.0, wake_in=260.0)
        clock = lambda: time.mktime((2026, 11, 18, 12, 30, 0, 0, 0, -1))  # noqa: E731
        lines = badge_link.lines(asleep, 72, clock)
        self.assertEqual(text_of(lines)[0], "Link      asleep, back at 12:34:20")
        self.assertEqual(lines[0][1], theme.CYAN)
        self.assertNotIn("Signal", " ".join(text_of(lines)))               # nothing is measured while it sleeps
        self.assertEqual(badge_link.readout(asleep), ("BADGE asleep", "idle"))
        late = self.status(state="asleep", for_s=600.0, wake_in=-300.0, late=True)
        lines = badge_link.lines(late, 72, clock)
        self.assertEqual(text_of(lines)[:2], ["Link      asleep, and 5 min late: out of reach, out of battery or",
                                              "          switched off"])
        self.assertEqual(lines[0][1], theme.WARN)
        self.assertEqual(badge_link.readout(late), ("BADGE --", "off"))
        self.assertEqual((badge_link.summary(asleep), badge_link.summary(late)),
                         ("asleep between pictures", "asleep between pictures, and late"))
        untimed = self.status(state="asleep", wake_in=None)
        self.assertEqual(text_of(badge_link.lines(untimed, 72))[0], "Link      asleep between pictures")

    def test_no_badge_yet_and_a_badge_that_was_lost(self):
        waiting = {"running": True, "port": 47873, "state": "waiting", "for_s": 12.0, "wake_in": None, "late": False,
                   "network": {"state": "waiting", "ssid": "hog-1a2b", "reason": ""},
                   "interval": "2 s", "sleep": "off", "white": False}
        lines = badge_link.lines(waiting, 72)
        self.assertEqual(text_of(lines)[:2], [
            "Link      waiting for the badge on port 47873",
            "Network   hog-1a2b starts when a radio has stayed free for a few seconds"])
        self.assertEqual(lines[0][1], theme.WARN)
        self.assertEqual(badge_link.readout(waiting), ("BADGE --", "off"))
        lost = self.status(state="waiting", for_s=200.0)
        self.assertEqual(text_of(badge_link.lines(lost, 72))[:2], [
            "Link      lost 3 min ago; waiting for the badge on port 47873",
            "Badge     10.72.79.2, app 1.5.1, MicroPython 1.23.0"])
        self.assertEqual(badge_link.summary(lost), "no badge connected")

    def test_why_hogs_network_is_not_on_the_air(self):
        busy = {"state": "waiting", "ssid": "hog-1a2b", "reason": 'wlan0 is on "home" (--badge-ap wlan0 takes it)'}
        lines = badge_link.lines(self.status(network=busy, net="shared"), 72)
        at = text_of(lines).index('Network   hog-1a2b not on the air: wlan0 is on "home" (--badge-ap wlan0')
        self.assertEqual(text_of(lines)[at + 1], "          takes it)")
        self.assertEqual(lines[at][1], theme.WARN)
        self.assertEqual(badge_link.network_text({"state": "off"}),
                         "none of hog's own (--badge-ap off): the badge comes over a shared network")
        self.assertEqual(badge_link.network_text({"state": "none", "reason": "no badge is paired (tools/badger_install.py)"}),
                         "not started: no badge is paired (tools/badger_install.py)")

    def test_a_link_that_is_off_says_how_to_start_it_and_how_to_pair(self):
        lines = badge_link.lines({"running": False, "port": 47873, "paired": True}, 60)
        text = text_of(lines)
        self.assertEqual(text[0], "The badge link is off.")
        self.assertIn("b starts it: hog then listens for the badge on port 47873", " ".join(text))
        self.assertNotIn("paired", " ".join(text))
        unpaired = text_of(badge_link.lines({"running": False, "port": 47873, "paired": False}, 60))
        self.assertIn("No badge is paired with this uConsole: connect one by USB and run "
                      "tools/badger_install.py --run.", " ".join(unpaired))
        self.assertEqual(badge_link.readout({"running": False}), None)
        self.assertEqual(badge_link.summary({"running": False}), "link off")

    def test_no_line_is_wider_than_the_panel(self):
        late = self.status(state="asleep", wake_in=-300.0, late=True,
                           network={"state": "waiting", "ssid": "hog-1a2b",
                                    "reason": 'wlan0 is on "a network with quite a long name" (--badge-ap wlan0 takes it)'})
        for status in (self.status(), late, {"running": False, "port": 47873, "paired": False}):
            for width in (24, 36, 52, 72):
                with self.subTest(state=status.get("state"), width=width):
                    self.assertLessEqual(max(len(line) for line in text_of(badge_link.lines(status, width))), width)


class TerminalTests(unittest.TestCase):
    def app(self, size=(124, 27), profile=AIOV2_PROFILE, mode="LIVE"):
        with mock.patch("threading.Thread.start", side_effect=AssertionError("worker started")):
            app = App(lambda: (_ for _ in ()).throw(AssertionError("receiver opened")), headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        self.addCleanup(app.badge.close)
        app.state.profile = profile
        configure_start(app.state, profile.default_band, mode)
        app.badge.port, app.badge.access_point = 0, "off"
        app._battery = mock.Mock(snapshot=lambda: power.BatteryStatus(capacity=70, watts=5.2, status="Discharging",
                                                                      present=True))
        return app

    def screen(self, app):
        app.draw()
        return app.scr.dump_text().splitlines()

    def panel_text(self, app):
        return "\n".join(self.screen(app))

    def test_f5_opens_the_badge_panel_and_b_starts_and_stops_the_link(self):
        app = self.app()
        app.handle_key("F5")
        self.assertEqual(app.overlay_kind, "badge")
        text = self.panel_text(app)
        self.assertIn("BADGER 2040 W", text)
        self.assertIn("The badge link is off.", text)
        self.assertIn("b start  Esc close", text)
        self.assertNotIn("BADGE", self.screen(app)[0].replace("BADGER", ""))   # no link: nothing in the header
        with mock.patch.object(badge_net, "load", return_value=NETWORK):
            app.handle_key("b")
        self.assertTrue(app.badge.running)
        port = app.badge.server.port
        self.assertEqual(app.toast, "Badge link started on port %d" % port)
        text = self.panel_text(app)
        self.assertIn("Link      waiting for the badge on port %d" % port, text)
        self.assertIn("Network   shared Wi-Fi, paired name %s (--badge-ap off)" % NETWORK.ssid, text)
        self.assertIn("Picture   every 2 s (p)", text)
        self.assertIn("p interval  s sleep  w white  r redraw  b stop  Esc close", text)
        self.assertEqual(app.overlay_kind, "badge")                        # the panel stays to show the link
        app.handle_key("b")
        self.assertFalse(app.badge.running)
        self.assertEqual(app.toast, "Badge link stopped")
        self.assertIn("The badge link is off.", self.panel_text(app))
        app.handle_key("ESC")
        self.assertIsNone(app.panel)

    def test_a_link_that_cannot_start_says_why_and_stays_off(self):
        app = self.app()
        with socket.socket() as taken:
            taken.bind(("", 0))
            taken.listen(1)
            app.badge.port = taken.getsockname()[1]
            app.handle_key("F5")
            app.handle_key("b")
        self.assertFalse(app.badge.running)
        self.assertTrue(app.toast.startswith("Badge link not started: cannot listen on port %d (" % app.badge.port))

    def test_the_panels_keys_change_the_badges_settings(self):
        app = self.app()
        app.handle_key("F5")
        for key in "pswr":                                                 # no link: these are the running link's keys
            app.handle_key(key)
        self.assertEqual((app.toast, app.overlay_kind), ("", "badge"))
        app.handle_key("b")
        head = app.badge.head
        app.handle_key("p")
        self.assertEqual((head.interval_s, app.toast), (5.0, "Badge: a picture every 5 s"))
        app.handle_key("s")
        self.assertEqual((head.sleep_min, app.toast), (1, "Badge: sleep between pictures 1 min"))
        app.handle_key("w")
        self.assertEqual((head.invert, app.toast), (True, "Badge: black on white"))
        head.full_refresh = False
        app.handle_key("r")
        self.assertEqual((head.full_refresh, app.toast), (True, "Badge: clean redraw with its next picture"))
        text = self.panel_text(app)
        for row in ("Picture   every 5 s (p)", "Sleep     1 min between pictures (s)", "Display   black on white (w)"):
            self.assertIn(row, text)
        with app.lock:
            logged = list(app.state.log)
        self.assertFalse(any("a picture every" in line for line in logged))     # a setting is no event of the session

    def test_the_panel_fits_a_small_terminal(self):
        app = self.app(size=(40, 12))
        app.handle_key("F5")
        app.handle_key("b")
        lines = self.screen(app)
        self.assertTrue(all(len(line) <= 40 for line in lines))
        self.assertIn("BADGER 2040 W", "\n".join(lines))
        self.assertIn("Esc close", "\n".join(lines))
        app.handle_key("DOWN")                                             # more than a page: it scrolls
        self.assertEqual(app.overlay_kind, "badge")

    def test_the_header_shows_the_badge_beside_the_uconsoles_battery(self):
        app = self.app()
        self.assertNotIn("BADGE", self.screen(app)[0])
        app.badge.start()
        self.assertIn("BADGE --  BAT 70% 5.2W", self.screen(app)[0])
        for readout, shown in ((("BADGE 87%", "ok"), "BADGE 87%  BAT 70% 5.2W"),
                               (("BADGE asleep", "idle"), "BADGE asleep  BAT 70% 5.2W")):
            with mock.patch.object(app.badge, "readout", return_value=readout):
                self.assertIn(shown, self.screen(app)[0])
        with mock.patch.object(app.badge, "readout", return_value=("BADGE 5%", "low")):
            app.draw()
            row = app.scr.cells[0]
            at = "".join(cell[0] for cell in row).index("BADGE 5%")
            self.assertEqual(row[at][1], theme.WARN)                       # a battery to change is marked
        # The badge takes room that is going spare and never a mode key's: the watts make way for it,
        # and where that is not enough the bar is as it is without a badge.
        narrow = self.app(size=(106, 27))
        plain = self.screen(narrow)[0]
        self.assertIn("7 Aircraft  h Help  q Quit", plain)
        self.assertIn("BAT 70% 5.2W", plain)
        narrow.badge.start()
        with mock.patch.object(narrow.badge, "readout", return_value=("BADGE 87%", "ok")):
            header = self.screen(narrow)[0]
        self.assertIn("7 Aircraft  h Help  q Quit", header)
        self.assertIn("BADGE 87%  BAT 70%  ", header)
        self.assertNotIn("5.2W", header)
        with mock.patch.object(narrow.badge, "readout", return_value=("BADGE asleep", "idle")):
            self.assertEqual(self.screen(narrow)[0][:-5], plain[:-5])      # all but the clock's minutes
        small = self.app(size=(40, 12))
        small.badge.start()
        self.assertNotIn("BADGE", self.screen(small)[0])

    def test_what_the_badge_does_is_said_in_the_terminal_once(self):
        app = self.app()
        app.badge.start()
        app.badge.server.notices.append("Badge connected over hog's own network")
        app.draw()
        self.assertEqual(app.toast, "Badge connected over hog's own network")
        self.assertEqual(list(app.badge.server.notices), [])
        with app.lock:
            logged = [line for line in app.state.log if "Badge connected" in line]
        self.assertEqual(logged, [])                                       # the server logs its own events
        app.toast = ""
        app.draw()
        self.assertEqual(app.toast, "")

    def test_about_names_the_badge_while_the_session_serves_one(self):
        app = self.app()
        app.handle_key("F4")
        self.assertNotIn("Badge", self.panel_text(app))
        app.badge.start()
        self.assertIn("Badge     no badge connected", self.panel_text(app))

    def test_a_badge_that_connects_is_shown_in_the_panel_and_the_header(self):
        app = self.app()
        app.handle_key("F5")
        app.handle_key("b")
        hal = FakeBadge(app.badge.server.port)
        badge = badge_app.Badge(hal)

        def run():
            with contextlib.suppress(FakeBadge.Stop):
                badge.run()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()

        def stop():
            hal.stop = True
            thread.join(timeout=3.0)
            badge.close()

        self.addCleanup(stop)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not app.badge.status().get("shown"):
            time.sleep(0.02)
        lines = self.screen(app)
        text = "\n".join(lines)
        self.assertIn("BADGE USB  BAT 70% 5.2W", lines[0])
        self.assertIn("Link      connected for", text)
        self.assertIn("over a shared network", text)
        self.assertIn("Badge     127.0.0.1, app %s, MicroPython 1.23.0" % badge_app.VERSION, text)
        self.assertIn("Signal    -48 dBm", text)
        self.assertIn("Battery   on USB power", text)
        self.assertIn("Pictures  1 shown", text)
        self.assertEqual(app.toast, "Badge connected over a shared network")
        # The sleep the terminal sets reaches the badge, which keeps it.
        app.handle_key("s")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and hal.state.get("sleep") != 1:
            time.sleep(0.02)
        self.assertEqual(hal.state.get("sleep"), 1)
        app.handle_key("b")                                                # stopping is no loss of the link
        self.assertEqual(app.toast, "Badge link stopped")

    def test_the_badge_panel_has_its_place_in_the_menu_the_help_and_the_key_reference(self):
        for profile in (AIOV2_PROFILE, AC1200_PROFILE):
            with self.subTest(profile=profile.key):
                app = self.app(profile=profile, mode="WIFI" if profile.key == "ac1200" else "LIVE")
                session = dict(actions.feature_groups(app.state))["Session"]
                self.assertEqual([(action.key, action.label) for action in session][-1],
                                 ("F5", "Badger 2040 W badge"))
                app.handle_key("F5")
                self.assertEqual(app.overlay_kind, "badge")
                app.handle_key("h")
                self.assertEqual(app.overlay_kind, "help")
                text = self.panel_text(app)
                self.assertIn("BADGE HELP", text)
                self.assertIn("b: Start / stop the badge link.", text)
                app.handle_key("ESC")
                self.assertEqual(app.overlay_kind, "badge")                # help returns to the panel it explains
        reference = key_reference.markdown("aiov2")
        self.assertIn("| `F5` | Badger 2040 W badge | Show the e-paper badge's link, battery and settings; "
                      "start or stop the link. |", reference)
        for row in ("| badge | `b` | Start / stop the badge link |", "| badge | `p` | Picture interval |",
                    "| badge | `s` | Sleep between pictures |", "| badge | `w` | White background |",
                    "| badge | `r` | Redraw the badge's display |"):
            self.assertIn(row, reference)

    def test_the_link_ends_with_the_session(self):
        app = self.app()
        app.badge.start()
        port = app.badge.server.port
        with mock.patch.object(app.engine, "start"), mock.patch.object(app.engine, "join"):
            app.run(frames=1)
        self.assertFalse(app.badge.running)
        with socket.socket() as sock:
            sock.bind(("", port))


if __name__ == "__main__":
    unittest.main()
