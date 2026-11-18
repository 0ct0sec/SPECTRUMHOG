# SPDX-License-Identifier: GPL-3.0-or-later
"""The stock AC1200 as a session receiver beside AIO v2 and C5.

A default launch registers the card's live monitor as a route: F3 and the
band keys reach it, monitor mode lasts only while it is selected, and the
scan companion keeps serving the other receivers.
"""
import contextlib
import io
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from hog import actions, helptext
from hog.__main__ import main
from hog.ac1200 import AC1200MonitorRadio, WiFiDevice
from hog.app import App
from hog.engine import Engine, State, configure_start
from hog.key_reference import markdown
from hog.proto import DeviceInfo, HogError, Spectrum
from hog.radios import AC1200_MONITOR_PROFILE, AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE, ReceiverRoute

CHANNELS = ((2, 1, 2412), (2, 6, 2437), (5, 36, 5180), (5, 100, 5500), (6, 1, 5955), (6, 5, 5975))
ROUTES = (AIOV2_PROFILE, AC1200_MONITOR_PROFILE)


class SpectrumRadio:
    bytes_in = 0
    port_name = "fixture"

    def __init__(self, profile, events):
        self.profile, self.events = profile, events
        self.frequency = None
        self.frames = 0
        self.cancelled = lambda: False

    def open(self):
        self.events.append((self.profile.key, "open"))
        return DeviceInfo(family=self.profile.key)

    def close(self):
        self.events.append((self.profile.key, "close"))

    def temperature(self):
        return None

    def gain_hardware(self):
        pass

    def bandwidth(self, value):
        pass

    def set_freq(self, frequency):
        self.frequency = frequency

    def spec(self, rate, nfft, navg):
        self.frames += 1
        return Spectrum(self.frequency, nfft, self.profile.rates[rate],
                        np.full(nfft, -5000, dtype="<i2").tobytes())


class MonitorRadio:
    profile = AC1200_MONITOR_PROFILE
    restores_interface = True
    bytes_in = 0
    port_name = "wlan1"
    channels = CHANNELS

    def __init__(self, events):
        self.events = events
        self.tuned = []
        self.refusal = ""
        self.cancelled = lambda: False

    def open(self):
        if self.refusal:
            raise HogError(self.refusal)
        self.events.append(("ac1200", "open"))
        return DeviceInfo(family="AC1200 MT7921", fwopt="Linux mt7921u monitor", caps={"HOG", "MONITOR", "HOGSTAT"})

    def close(self):
        self.events.append(("ac1200", "close"))

    def temperature(self):
        return None

    def hog_status(self):
        return {"interface": "wlan1", "scan_type": "monitor (continuous hop, passive listen only)"}

    def tune_wifi(self, centre, width=80, primary=0):
        self.tuned.append((centre, width))

    def survey(self, *args, **kwargs):
        raise AssertionError("the monitor receiver never scans")


class Reader:
    """A frame reader that records when it runs, in place of dumpcap."""

    def __init__(self, events):
        self.events, self.observatory = events, object()
        self.ident, self.alive = None, False

    def start(self):
        self.ident, self.alive = 1, True
        self.events.append(("reader", "start"))

    def stop(self):
        self.alive = False
        self.events.append(("reader", "stop"))

    def join(self, timeout=None):
        pass

    def is_alive(self):
        return self.alive


def session(*, c5=False):
    """AIO first, the card last, with a scan companion and a frame reader."""
    events, readers = [], []
    radios = {"aiov2": SpectrumRadio(AIOV2_PROFILE, events), "ac1200": MonitorRadio(events)}
    if c5:
        radios["c5"] = SpectrumRadio(C5_PROFILE, events)
    state = State(profile=AIOV2_PROFILE, mode="LIVE", band="fm", centre_mhz=98)
    state.survey_dwell_ms = 20
    engine = Engine(lambda: radios["aiov2"], state, threading.Lock())
    order = ("aiov2", "c5", "ac1200") if c5 else ("aiov2", "ac1200")
    engine.configure_receivers(tuple(
        ReceiverRoute(radios[key].profile, lambda key=key: radios[key], validated=True,
                      resource="ac1200" if key == "ac1200" else "") for key in order))

    def reader(state, lock):
        readers.append(Reader(events))
        return readers[-1]

    engine.configure_observers(monitor=reader)
    engine.configure_wifi(Mock(side_effect=AssertionError("no scan was requested")), auto_scan=False)
    return engine, radios, events, readers


def last(events, event):
    return len(events) - 1 - events[::-1].index(event)


class RouteLaunchTests(unittest.TestCase):
    def launch(self, arguments=(), *, rtl=1, wifi="wlan1", c5=None):
        app = Mock(state=State())
        with patch("hog.app.App", return_value=app), \
                patch("hog.aiov2.device_count", return_value=rtl), \
                patch("hog.ac1200.find_interface", return_value=wifi), \
                patch("hog.proto.find_port", return_value=c5), \
                patch("hog.proto.C5Radio"), patch("hog.aiov2.AIOV2Radio"), patch("hog.ac1200.AC1200Radio"), \
                patch("hog.ac1200.AC1200MonitorRadio") as monitor:
            self.assertEqual(main(["--frames", "1", *arguments]), 0)
            routes = (app.engine.configure_receivers.call_args.args[0]
                      if app.engine.configure_receivers.called else ())
            for route in routes:
                if route.profile.key == "ac1200":
                    route.factory()
        return app, routes, monitor

    def test_default_launch_registers_the_detected_card_beside_the_aio(self):
        for arguments in ([], ["--radio", "aiov2"]):
            with self.subTest(arguments=arguments):
                app, routes, monitor = self.launch(arguments)
                self.assertEqual([route.profile.key for route in routes], ["aiov2", "ac1200"])
                card = routes[1]
                self.assertIs(card.profile, AC1200_MONITOR_PROFILE)
                self.assertEqual((card.resource, card.validated), ("ac1200", True))
                monitor.assert_called_once_with(interface="wlan1")
                # The session still starts on the AIO and keeps its companion.
                self.assertEqual((app.state.profile.key, app.state.mode), ("aiov2", "PANO"))
                app.engine.configure_wifi.assert_called_once()
                observers = app.engine.configure_observers.call_args.kwargs
                self.assertFalse(observers["bluetooth_at_start"])
                self.assertTrue(callable(observers["bluetooth"]))
                state, lock = object(), object()
                with patch("hog.wifi_monitor.MonitorWorker") as reader:
                    observers["monitor"](state, lock)
                reader.assert_called_once_with("wlan1", state, lock)

    def test_card_is_last_so_a_c5_keeps_the_shared_band_keys(self):
        _, routes, _ = self.launch(c5="/dev/ttyACM0")
        self.assertEqual([route.profile.key for route in routes], ["aiov2", "c5", "ac1200"])
        _, routes, _ = self.launch(["--port", "/dev/ttyACM0"])
        self.assertEqual([route.profile.key for route in routes], ["c5", "aiov2", "ac1200"])

    def test_named_interface_registers_even_when_not_detected(self):
        _, routes, monitor = self.launch(["--wifi-interface", "wlan9"], wifi=None)
        self.assertEqual([route.profile.key for route in routes], ["aiov2", "ac1200"])
        monitor.assert_called_once_with(interface="wlan9")

    def test_no_card_no_route(self):
        for arguments, wifi in ((["--no-wifi"], "wlan1"), ([], None), (["--survey"], None)):
            with self.subTest(arguments=arguments, wifi=wifi):
                app, routes, monitor = self.launch(arguments, wifi=wifi)
                self.assertEqual(routes, ())
                app.engine.configure_observers.assert_not_called()
                monitor.assert_not_called()
                self.assertEqual(app.state.profile.key, "aiov2")

    def test_standalone_card_keeps_its_scan_contract(self):
        app, routes, monitor = self.launch(["--radio", "ac1200"])
        self.assertEqual(routes, ())
        self.assertIs(app.state.profile, AC1200_PROFILE)
        monitor.assert_not_called()

    def test_bluetooth_option_follows_the_card_into_the_session(self):
        for arguments in (["--bluetooth", "off"], ["--radio", "aiov2", "--bluetooth", "hci1"]):
            with self.subTest(arguments=arguments):
                _, routes, _ = self.launch(arguments)
                self.assertEqual([route.profile.key for route in routes], ["aiov2", "ac1200"])
        for arguments in (["--no-wifi", "--bluetooth", "off"], ["--demo", "--bluetooth", "off"]):
            with self.subTest(arguments=arguments), patch("hog.app.App") as app, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit) as result:
                    main(["--frames", "1", *arguments])
                self.assertEqual(result.exception.code, 2)
                self.assertIn("--bluetooth belongs to the AC1200 views", stderr.getvalue())
                app.assert_not_called()


class RouteEngineTests(unittest.TestCase):
    def wait_for(self, predicate):
        end = time.monotonic() + 3
        while not predicate() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(predicate())

    def test_selection_closes_the_source_suspends_the_companion_and_listens(self):
        engine, radios, events, readers = session()
        worker = engine.wifi_worker = Mock()
        worker.suspend.return_value = True
        engine._start_observers()
        self.assertEqual(readers, [])                   # the AIO has no monitor interface to read
        engine._connect()
        s = engine.state
        self.assertTrue(s.wifi_enabled)
        engine._apply("receiver_next", ())
        self.assertIs(s.profile, AC1200_MONITOR_PROFILE)
        self.assertEqual((s.mode, s.connected, s.wifi_enabled), ("WIFI", True, False))
        self.assertLess(events.index(("aiov2", "close")), events.index(("ac1200", "open")))
        worker.suspend.assert_called()
        self.assertTrue(s.wifi_monitor)                 # a live table before the first frame
        self.assertEqual(readers, [])
        engine._wifi_hop_round()
        self.assertEqual(radios["ac1200"].tuned, [(2412, 20)])
        self.assertLess(events.index(("ac1200", "open")), events.index(("reader", "start")))
        self.assertTrue(s.survey_running)

        engine._apply("receiver_next", ())
        self.assertIs(s.profile, AIOV2_PROFILE)
        self.assertEqual((s.mode, s.centre_mhz, s.connected, s.wifi_enabled), ("LIVE", 98, True, True))
        # The reader leaves before managed mode returns, and the AIO opens last.
        self.assertLess(events.index(("reader", "stop")), events.index(("ac1200", "close")))
        self.assertLess(events.index(("ac1200", "close")), last(events, ("aiov2", "open")))
        self.assertFalse(s.survey_running)
        worker.resume.assert_called()
        worker.post.assert_not_called()

        engine._apply("receiver_next", ())
        engine._wifi_hop_round()
        self.assertEqual(len(readers), 2)
        self.assertIs(readers[1].observatory, readers[0].observatory)

    def test_wifi_controls_reach_the_selected_card_not_its_suspended_companion(self):
        engine, _, _, _ = session()
        worker = engine.wifi_worker = Mock()
        worker.suspend.return_value = True
        engine._connect()
        s = engine.state
        engine.post("survey_control", "d")
        worker.post.assert_called_once_with("control", "d")      # beside the AIO: the companion's
        worker.post.reset_mock()
        engine._apply("receiver", ("ac1200",))
        for command, arguments in (("wifi_select", (5975,)), ("survey_control", ("d",)), ("radio_status", ())):
            engine.post(command, *arguments)
        worker.post.assert_not_called()
        engine._drain_cmds()
        self.assertEqual((s.survey_band, s.survey_channel, s.survey_dwell_ms), (6, 5, 60))
        self.assertTrue(engine._status_pending)
        self.assertEqual(s.error, "")

    def test_band_keys_walk_into_and_out_of_the_card(self):
        engine, radios, events, _ = session()
        engine._connect()
        s = engine.state
        engine._apply("band", ("ism",))
        engine._apply("band_next", ())
        self.assertEqual((s.profile.key, s.band, s.mode, s.survey_band, s.survey_channel),
                         ("ac1200", "2.4", "WIFI", 2, 0))
        engine._apply("mode", ("BLE",))
        engine._apply("band_next", ())                  # the card owns this band too: no reopen
        self.assertEqual((s.profile.key, s.band, s.mode, s.survey_band), ("ac1200", "5", "WIFI", 5))
        engine._apply("wifi_select", (5500,))
        self.assertEqual(s.survey_channel, 100)
        engine._apply("band_next", ())                  # a band replaces a held channel
        self.assertEqual((s.band, s.survey_band, s.survey_channel), ("6", 6, 0))
        self.assertEqual(events.count(("ac1200", "open")), 1)
        engine._wifi_hop_round()
        self.assertEqual(radios["ac1200"].tuned[-1], (5965, 40))  # only channels 1 and 5 are enabled
        self.assertIn("6 GHz", s.survey_scope)
        engine._apply("band_next", ())
        self.assertEqual((s.profile.key, s.band, s.mode), ("aiov2", "fm", "PANO"))
        self.assertEqual(s.error, "")

    def test_first_band_key_leaves_the_card_for_the_first_receiver(self):
        engine, _, _, _ = session()
        engine._connect()
        engine._apply("receiver", ("ac1200",))
        done = engine.post("band", "fm")
        engine._drain_cmds()
        self.assertTrue(done.is_set())
        self.assertEqual((engine.state.profile.key, engine.state.band, engine.state.mode), ("aiov2", "fm", "PANO"))

    def test_c5_takes_the_shared_bands_and_the_card_takes_six_ghz(self):
        engine, _, _, _ = session(c5=True)
        engine._connect()
        s = engine.state
        engine._apply("band", ("ism",))
        engine._apply("band_next", ())
        self.assertEqual((s.profile.key, s.band, s.mode), ("c5", "2.4", "PANO"))
        engine._apply("band", ("5hi",))
        engine._apply("band_next", ())
        self.assertEqual((s.profile.key, s.band, s.mode, s.survey_band), ("ac1200", "6", "WIFI", 6))
        engine._apply("band_next", ())
        self.assertEqual((s.profile.key, s.band), ("aiov2", "fm"))
        # F3 visits every receiver in registration order.
        for expected in ("c5", "ac1200", "aiov2"):
            engine._apply("receiver_next", ())
            self.assertEqual(s.profile.key, expected)

    def test_standalone_card_still_refuses_band_commands(self):
        radio = MonitorRadio([])
        engine = Engine(lambda: radio, State(profile=AC1200_MONITOR_PROFILE, mode="WIFI"), threading.Lock())
        engine._connect()
        for command, arguments in (("band", ("6",)), ("band_next", ())):
            engine.state.error = ""
            self.assertFalse(engine._apply(command, arguments))
            self.assertIn("needs an I/Q receiver", engine.state.error)
        self.assertEqual(engine.state.survey_band, 0)

    def test_scan_in_flight_keeps_the_card_until_it_ends(self):
        engine, _, events, _ = session()
        worker = engine.wifi_worker = Mock()
        worker.suspend.return_value = False
        engine._connect()
        s = engine.state
        engine._apply("receiver", ("ac1200",))
        self.assertNotIn(("ac1200", "open"), events)
        self.assertIn("survey has not confirmed completion; switch again when the scan ends", s.error)
        self.assertIs(s.profile, AIOV2_PROFILE)
        self.assertEqual((s.connected, s.wifi_enabled, engine._route_blocked), (False, True, True))
        worker.suspend.return_value = True
        engine._apply("receiver", ("ac1200",))
        self.assertEqual((s.profile.key, s.connected), ("ac1200", True))

    def test_refused_interface_is_explicit_and_f3_moves_on(self):
        engine, radios, _, readers = session()
        worker = engine.wifi_worker = Mock()
        worker.suspend.return_value = True
        engine._connect()
        s = engine.state
        radios["ac1200"].refusal = "wlan1 is associated with a network; refusing to take it into monitor mode"
        engine._apply("receiver_next", ())
        self.assertIs(s.profile, AC1200_MONITOR_PROFILE)
        self.assertEqual((s.connected, s.wifi_enabled, engine._route_blocked), (False, False, True))
        self.assertIn("handoff failed: ac1200", s.error)
        self.assertIn("associated", s.error)
        self.assertEqual(readers, [])
        engine._apply("receiver_next", ())
        self.assertEqual((s.profile.key, s.connected, s.wifi_enabled), ("aiov2", True, True))
        worker.resume.assert_called()
        self.assertEqual(engine._ownership_uncertain, "")

    def test_served_session_switches_to_the_card_and_back(self):
        engine, radios, events, readers = session()
        aio, card = radios["aiov2"], radios["ac1200"]
        engine.start()
        try:
            self.wait_for(lambda: aio.frames >= 2)
            self.assertTrue(engine.post("receiver_next").wait(3))
            self.wait_for(lambda: len(card.tuned) >= 3)
            self.assertEqual(engine.state.profile.key, "ac1200")
            self.assertEqual(len(readers), 1)
            before = aio.frames
            self.assertTrue(engine.post("receiver_next").wait(3))
            self.wait_for(lambda: aio.frames >= before + 2)
            self.assertEqual(engine.state.profile.key, "aiov2")
            self.assertLess(events.index(("reader", "stop")), events.index(("ac1200", "close")))
            tuned = len(card.tuned)
            time.sleep(0.1)
            self.assertEqual(len(card.tuned), tuned)    # an unselected card is left alone
        finally:
            engine.post("quit")
            engine.join(3)
        self.assertFalse(engine.is_alive())
        self.assertFalse(engine.wifi_worker.is_alive())

    def test_selecting_the_card_starts_bluetooth_before_its_view_opens(self):
        engine, _, _, _ = session()
        started = []

        class Relay:
            controller = "hci1"

            def __init__(self):
                self.ident = None

            def start(self):
                self.ident = 1
                started.append(self)

            def is_alive(self):
                return self.ident is not None

            def stop(self):
                self.ident = None

            def join(self, timeout=None):
                pass

        engine._bluetooth_factory = lambda state, lock: Relay()
        engine._start_observers()
        engine._connect()
        self.assertEqual(started, [])                    # still on the AIO: the controller is left alone
        engine._apply("receiver_next", ())
        self.assertEqual(engine.state.mode, "WIFI")
        self.assertEqual(len(started), 1)
        engine._apply("receiver_next", ())
        self.assertEqual(engine.state.profile.key, "aiov2")
        self.assertTrue(started[0].is_alive())           # leaving keeps the scan, so the controller cannot idle-reset
        started[0].ident = None
        engine._apply("receiver_next", ())
        self.assertEqual(len(started), 2)                # a dead relay is replaced on the next listen

    def test_a_refused_bluetooth_scan_does_not_block_the_listen(self):
        engine, _, _, _ = session()

        def refuse(state, lock):
            raise OSError("Bluetooth is switched off for this run (--bluetooth off)")

        engine._bluetooth_factory = refuse
        engine._connect()
        engine._apply("receiver_next", ())
        self.assertEqual((engine.state.profile.key, engine.state.connected, engine.state.mode),
                         ("ac1200", True, "WIFI"))
        self.assertIn("switched off", engine.state.bt_status["error"])

    def test_scan_only_connect_leaves_bluetooth_until_its_view(self):
        class ScanRadio(MonitorRadio):
            profile = AC1200_PROFILE
            restores_interface = False

        events, started = [], []
        engine = Engine(lambda: ScanRadio(events), State(profile=AC1200_PROFILE, mode="WIFI"), threading.Lock())
        engine._bluetooth_factory = lambda state, lock: started.append("scan")
        engine._connect()
        self.assertEqual((started, engine.state.connected), ([], True))


class RealRadioTests(unittest.TestCase):
    """The real monitor radio over recorded commands and a temporary sysfs."""

    PHY = ("Wiphy phy3\n\tAvailable Antennas: TX 0x3 RX 0x3\n\tSupported interface modes:\n"
           "\t\t * managed\n\t\t * monitor\n\tFrequencies:\n"
           "\t\t * 2412 MHz [1] (20.0 dBm)\n\t\t * 5180 MHz [36] (23.0 dBm)\n\t\t * 5955 MHz [1] (23.0 dBm)\n")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        usb = root / "usb"
        usb.mkdir()
        (usb / "uevent").write_text("PRODUCT=e8d/7961/100\nDRIVER=mt7921u\n")
        (root / "drivers" / "mt7921u").mkdir(parents=True)
        (usb / "driver").symlink_to(root / "drivers" / "mt7921u")
        for phy in ("phy3", "phy7"):
            (root / phy).mkdir()
        self.net = root / "net" / "wlan1"
        self.net.mkdir(parents=True)
        (self.net / "device").symlink_to(usb)
        (self.net / "phy80211").symlink_to(root / "phy3")
        (self.net / "flags").write_text("0x1003\n")
        self.root = root
        for target, value in (("hog.ac1200.SYS_NET", root / "net"),
                              ("hog.ac1200.list_devices",
                               Mock(return_value=[WiFiDevice("wlan1", "phy3", "mt7921u", "0e8d:7961")])),
                              ("hog.ac1200.shutil.which", Mock(return_value="/usr/sbin/tool"))):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.commands = []
        self.mode = "managed"

    def system(self, command):
        self.commands.append(" ".join(command))
        if command[:3] == ["iw", "dev", "wlan1"] and command[3:] == ["info"]:
            return "Interface wlan1\n\ttype %s\n" % self.mode
        if command[:3] == ["iw", "dev", "wlan1"] and command[3:] == ["link"]:
            return "Not connected.\n"
        if command[:2] == ["iw", "phy"]:
            return self.PHY
        if command[0] == "nmcli" and "-g" in command:
            return "yes\n"
        if "monitor" in command:
            self.mode = "monitor"
        if command[-2:] == ["type", "managed"]:
            self.mode = "managed"
        return ""

    def changes(self):
        return [command for command in self.commands
                if command.startswith(("ip link", "nmcli device set")) or " set type " in command]

    def radio(self):
        return AC1200MonitorRadio("wlan1", runner=self.system)

    def test_vanished_card_has_nothing_to_restore_and_reports_no_failure(self):
        radio = self.radio()
        radio.open()
        self.commands.clear()
        shutil.rmtree(self.net)
        with self.assertRaises(OSError):
            radio.tune_wifi(5210, 80, 0)
        radio.close()
        self.assertEqual(self.changes(), [])
        self.assertFalse(radio._taken)

    def test_reprobed_card_is_given_back_in_full(self):
        radio = self.radio()
        radio.open()
        self.commands.clear()
        (self.net / "phy80211").unlink()
        (self.net / "phy80211").symlink_to(self.root / "phy7")      # same name, new PHY after a USB reset
        radio.close()
        self.assertEqual(self.changes(), ["ip link set dev wlan1 down", "iw dev wlan1 set type managed",
                                          "ip link set dev wlan1 up", "nmcli device set wlan1 managed yes"])

    def test_session_keeps_switching_after_the_selected_card_vanished(self):
        events = []
        aio = SpectrumRadio(AIOV2_PROFILE, events)
        state = State(profile=AIOV2_PROFILE, mode="LIVE", band="fm", centre_mhz=98)
        engine = Engine(lambda: aio, state, threading.Lock())
        engine.configure_receivers((ReceiverRoute(AIOV2_PROFILE, lambda: aio, validated=True),
                                    ReceiverRoute(AC1200_MONITOR_PROFILE, self.radio, validated=True,
                                                  resource="ac1200")))
        engine._connect()
        engine._apply("receiver", ("ac1200",))
        self.assertEqual((state.profile.key, state.connected, self.mode), ("ac1200", True, "monitor"))
        shutil.rmtree(self.net)
        engine._apply("receiver", ("aiov2",))
        self.assertEqual((state.profile.key, state.connected), ("aiov2", True))
        self.assertEqual(engine._ownership_uncertain, "")

    def test_handoff_restores_managed_mode_before_the_next_receiver_opens(self):
        events = []
        aio = SpectrumRadio(AIOV2_PROFILE, events)
        state = State(profile=AIOV2_PROFILE, mode="LIVE", band="fm", centre_mhz=98)
        engine = Engine(lambda: aio, state, threading.Lock())
        engine.configure_receivers((ReceiverRoute(AIOV2_PROFILE, lambda: aio, validated=True),
                                    ReceiverRoute(AC1200_MONITOR_PROFILE, self.radio, validated=True,
                                                  resource="ac1200")))
        engine._connect()
        engine._apply("receiver", ("ac1200",))
        self.assertEqual(self.mode, "monitor")
        opened = aio.open
        aio.open = lambda: (self.assertEqual(self.mode, "managed"), opened())[1]
        engine._apply("receiver", ("aiov2",))
        self.assertEqual((state.profile.key, state.connected, self.mode), ("aiov2", True, "managed"))
        self.assertEqual(self.changes()[-1], "nmcli device set wlan1 managed yes")

    def test_monitor_diagnostics_are_read_from_the_receiver(self):
        radio = self.radio()
        state = State(profile=AC1200_MONITOR_PROFILE, mode="WIFI")
        engine = Engine(lambda: radio, state, threading.Lock())
        engine._connect()
        engine._refresh_radio_status()
        self.assertEqual(state.radio_status["scan_type"], "monitor (continuous hop, passive listen only)")
        self.assertEqual((state.radio_status["interface"], state.radio_status["antennas"]), ("wlan1", 2))


class RouteViewTests(unittest.TestCase):
    def app(self, profile=AC1200_MONITOR_PROFILE, *, routed=True, mode=None, size=(124, 27)):
        app = App(lambda: None, headless=True, size=size)
        self.addCleanup(app.scr.out.close)
        s = app.state
        s.profile = profile
        s.receiver_profiles = ROUTES if routed else ()
        s.receiver_status = "active: " + profile.key
        configure_start(s, profile.default_band, mode or ("WIFI" if profile.key == "ac1200" else "LIVE"))
        s.connected = True
        if profile.key == "ac1200":
            s.wifi_monitor = {"running": True, "source": "dumpcap", "frames": 900, "rate": 42.0, "error": ""}
            s.aps = [("02:aa:bb:cc:00:01", 5500, -52.0, 80, "hangar")]
            s.survey_time = time.time()
            s.survey_running = True
            s.wifi_channel_mhz = 5500
        return app

    def test_tables_keep_the_way_out_to_other_receivers(self):
        for mode in ("WIFI", "BLE"):
            for key, command in (("F3", ("receiver_next", ())), ("1", ("band", ("fm",))), ("2", ("band_next", ()))):
                with self.subTest(mode=mode, key=key):
                    app = self.app(mode=mode)
                    app.handle_key(key)
                    self.assertEqual(list(app.engine.cmds.queue), [command])
                    self.assertIsNotNone(app._receiver_request)

    def test_standalone_tables_have_no_receiver_keys(self):
        app = self.app(routed=False)
        for key in ("F3", "1", "2"):
            app.handle_key(key)
        self.assertTrue(app.engine.cmds.empty())
        self.assertIsNone(app._receiver_request)

    def test_view_names_the_active_card_the_idle_receiver_and_f3(self):
        for size in ((80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(size=size)
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("WI-FI NETWORKS", text)
                self.assertIn("LISTENING on ch 100 (5500 MHz)", text)
                self.assertIn("AC1200 active | idle aiov2", text)
                self.assertIn("F3 receiver", text)
        labels = [action.label for _, entries in actions.feature_groups(self.app().state) for action in entries]
        for expected in ("Next receiver", "First receiver band", "Next receiver band", "Wi-Fi live monitor"):
            self.assertIn(expected, labels)

    def test_companion_status_stays_visible_beside_the_tuned_receiver(self):
        for size in ((40, 12), (80, 24), (124, 27)):
            with self.subTest(size=size):
                app = self.app(AIOV2_PROFILE, size=size)
                app.state.wifi_enabled = True
                app.state.wifi_status = {"idle": True}
                app.draw()
                text = app.scr.dump_text()
                self.assertIn("AIOV2 active", text)
                self.assertIn("Wi-Fi idle", text)
                self.assertEqual("idle ac1200" in text, size[0] >= 60)
                app.state.wifi_status = {}
                app.state.wifi_error = "adapter unavailable"
                app.draw()
                self.assertIn("Wi-Fi error", app.scr.dump_text())

    def test_settings_and_diagnostics_say_how_long_monitor_mode_lasts(self):
        def text(lines):
            return " ".join(" ".join(lines).split())    # panels wrap; the wording is what matters

        app = self.app()
        self.assertIn("F3 or exit restores managed mode", text(app._survey_lines()))
        self.assertIn("Other receivers: aiov2 (F3 switches; managed mode is restored first)",
                      text(app._radio_lines()))
        alone = self.app(routed=False)
        self.assertIn("managed mode is restored on exit", text(alone._survey_lines()))
        self.assertNotIn("Other receivers", text(alone._radio_lines()))

    def test_help_describes_the_card_as_a_receiver_and_as_a_companion(self):
        card = helptext.plain(helptext.context_lines(
            actions.Snapshot(AC1200_MONITOR_PROFILE, mode="WIFI", receiver_profiles=ROUTES)))
        self.assertIn("F3 or exit restores managed mode", card)
        self.assertIn("narrows the hop", card)
        self.assertIn("F3 switches receiver", card)
        self.assertNotIn("(--monitor)", card)
        alone = helptext.plain(helptext.context_lines(actions.Snapshot(AC1200_MONITOR_PROFILE, mode="WIFI")))
        self.assertIn("This session took the interface into monitor mode", alone)
        self.assertNotIn("F3", alone)
        beside = helptext.plain(helptext.context_lines(
            actions.Snapshot(AIOV2_PROFILE, mode="LIVE", wifi_enabled=True, receiver_profiles=ROUTES)))
        self.assertIn("AIO v2 and AC1200 run independently", beside)
        self.assertIn("F3 also reaches the AC1200 itself", beside)
        self.assertNotIn("snapshot ownership", beside)

    def test_combined_reference_lists_the_card_views_and_unique_bindings(self):
        reference = markdown("aiov2-wifi")
        self.assertIn("| `F3` | Next receiver |", reference)
        self.assertIn("AC1200 WIFI", reference)
        self.assertIn("Hold / hop channel", reference)
        # The companion's Wi-Fi is one list, W; scanning and the scope are inside it.
        self.assertIn("| `W` | Wi-Fi networks |", reference)
        self.assertIn("| aps | `r` | Scan again | Run another AC1200 scan", reference)
        self.assertIn("| aps | `S` | Scan scope |", reference)
        self.assertNotIn("`U`", reference)
        for _, context in helptext.reference_contexts(AC1200_MONITOR_PROFILE, receiver_profiles=ROUTES):
            for action in actions.eligible_actions(context):
                for key in action.keys:
                    self.assertIs(actions.resolve(context, key), action)


class RouteInputTests(unittest.TestCase):
    def test_f3_round_trip_resolves_buffered_keys_against_each_receiver(self):
        app = App(lambda: None, headless=True, size=(124, 27))
        self.addCleanup(app.scr.out.close)
        app.state.profile = AIOV2_PROFILE
        configure_start(app.state, "fm", "LIVE")
        events = []
        radios = {"aiov2": SpectrumRadio(AIOV2_PROFILE, events), "ac1200": MonitorRadio(events)}
        app.engine.configure_receivers(tuple(
            ReceiverRoute(radio.profile, lambda radio=radio: radio, validated=True,
                          resource="ac1200" if key == "ac1200" else "") for key, radio in radios.items()))
        app.engine.configure_observers(monitor=lambda state, lock: Reader(events))
        app.engine._connect()
        for key in ("F3", "4"):                         # 4 is FM on the AIO, Bluetooth on the card
            app.handle_key(key)
        self.assertEqual(list(app.engine.cmds.queue), [("receiver_next", ())])
        app.engine._drain_cmds()
        app.draw()
        self.assertIs(app.state.profile, AC1200_MONITOR_PROFILE)
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("BLE",))])
        app.engine._drain_cmds()
        app.draw()
        self.assertIn("BLUETOOTH LE", app.scr.dump_text())
        for key in ("F3", "4"):
            app.handle_key(key)
        app.engine._drain_cmds()
        app.draw()
        self.assertIs(app.state.profile, AIOV2_PROFILE)
        self.assertEqual(list(app.engine.cmds.queue), [("mode", ("FM",))])
        app.engine.cmds.queue.clear()
        app._mode_request = None
        app.handle_key("F3")
        app.engine._drain_cmds()
        app.draw()
        self.assertEqual((app.state.profile.key, app.state.mode), ("ac1200", "BLE"))      # its view was kept
        self.assertEqual(events.count(("ac1200", "close")), 1)


if __name__ == "__main__":
    unittest.main()
