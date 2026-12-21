# SPDX-License-Identifier: GPL-3.0-or-later
"""Ownership, settings and publication barriers across receiver handoffs."""
from dataclasses import replace
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hog import fm
from hog.aiov2 import AIOV2Radio
from hog.engine import Engine, State
from hog.proto import Capture, DeviceInfo, HogCancelled, HogError, HogTimeout, Spectrum
from hog.radios import AIOV2_PROFILE, C5_PROFILE, ReceiverRegistry, ReceiverRoute
from hog.mediatek import PROFILE as MEDIATEK_PROFILE
from hog.wifi_worker import WiFiWorker


WIDE = replace(AIOV2_PROFILE, key="test-wide", bands={
    "5": {"name": "5 GHz", "f0": 5035, "f1": 5965}},
    default_band="5", rates={0: 80_003_200}, rx_windows=((5035, 5965),),
    modes=("LIVE",), tune_step=5, snapshot_samples=8192,
    raw_capture=False, gain_control=False, live_period_s=0.01)


class Radio:
    bytes_in = 0
    port_name = "fixture"

    def __init__(self, profile, events):
        self.profile, self.events = profile, events
        self.frequency = None
        self.cancelled = lambda: False
        self.frames = 0

    def open(self):
        self.events.append((self.profile.key, "open"))
        return DeviceInfo(family=self.profile.key, limits={"gain": [0, 84, 1]})

    def close(self):
        self.events.append((self.profile.key, "close"))

    def temperature(self):
        return None

    def gain_hardware(self):
        pass

    def gain_manual(self, gain):
        self.events.append((self.profile.key, "gain", gain))

    def bandwidth(self, value):
        pass

    def set_freq(self, frequency):
        self.frequency = frequency

    def spec(self, rate, nfft, navg):
        self.frames += 1
        return Spectrum(self.frequency, nfft, self.profile.rates[rate],
                        np.full(nfft, -5000, dtype="<i2").tobytes())

    def sweep(self, f0, f1, step, rate, nfft, navg, on_step=None):
        out = []
        for index in range(int((f1 - f0) / step + 1e-9) + 1):
            self.set_freq(f0 + index * step)
            self.events.append((self.profile.key, "tile", self.frequency))
            out.append(self.spec(rate, nfft, navg))
        return out


class SurveyRadio(Radio):
    channels = ((5, 36, 5180),)

    def __init__(self, events):
        super().__init__(replace(WIDE, key="wifi"), events)
        self.started = threading.Event()
        self.release = threading.Event()

    def hog_status(self):
        return {"interface": "fixture"}

    def survey(self, *args, **kwargs):
        self.events.append(("wifi", "scan"))
        self.started.set()
        while not self.release.wait(0.01):
            if self.cancelled():
                raise HogCancelled()
        return {"aps": [("00:11:22:33:44:55", 5180, -50, 20, "fixture")]}


class RoutingTests(unittest.TestCase):
    def make_engine(self, *, wide_factory=None, wifi_resource="", wide_profile=WIDE):
        events = []
        aio = Radio(AIOV2_PROFILE, events)
        wide = Radio(wide_profile, events)
        state = State(profile=AIOV2_PROFILE, mode="LIVE", band="fm", centre_mhz=98)
        engine = Engine(lambda: aio, state, threading.Lock())
        engine.configure_receivers((ReceiverRoute(AIOV2_PROFILE, lambda: aio, validated=True),
                                   ReceiverRoute(wide_profile, wide_factory or (lambda: wide), validated=True, resource=wifi_resource)))
        return engine, aio, wide, events

    def wait_for(self, predicate):
        end = time.monotonic() + 3
        while not predicate() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(predicate())

    def test_registry_refuses_unvalidated_routes_and_unsupported_modes(self):
        with self.assertRaisesRegex(ValueError, "unvalidated"):
            ReceiverRegistry([ReceiverRoute(WIDE, lambda: None, validated=False)])
        registry = ReceiverRegistry([ReceiverRoute(AIOV2_PROFILE, lambda: None, validated=True), ReceiverRoute(WIDE, lambda: None, validated=True)])
        for frequency, mode in ((2500, "LIVE"), (5180, "FM"), (float("nan"), "LIVE")):
            with self.subTest(frequency=frequency, mode=mode), self.assertRaises(ValueError):
                registry.resolve(frequency=frequency, mode=mode)

    def test_close_precedes_open_and_settings_do_not_cross_profiles(self):
        engine, aio, wide, events = self.make_engine()
        engine._connect()
        engine._apply("rate", (2,))
        engine._apply("gain", (35,))
        engine._apply("nfft", (512,))
        engine._apply("navg", (8,))
        engine._capture_pending.append((256, 98, 2))
        engine.state.live = np.ones(3)
        engine.state.rf_ppm_estimate = 3.2
        engine._apply("tune", (5180,))
        self.assertLess(events.index(("aiov2", "close")), events.index(("test-wide", "open")))
        self.assertIs(engine.state.profile, WIDE)
        self.assertEqual((engine.state.rate, engine.state.gain, engine.state.nfft, engine.state.navg), (0, None, 1024, 4))
        self.assertIsNone(engine.state.live)
        self.assertIsNone(engine.state.rf_ppm_estimate)
        self.assertFalse(engine._capture_pending)
        engine._apply("tune", (99.5,))
        self.assertEqual((engine.state.rate, engine.state.gain, engine.state.nfft, engine.state.navg), (2, 35, 512, 8))
        self.assertEqual(engine.state.centre_mhz, 99.5)
        self.assertIs(engine.state.profile, AIOV2_PROFILE)

    def test_gap_rejection_preserves_source_and_its_frame(self):
        engine, aio, _, events = self.make_engine()
        engine._connect()
        engine.state.live = frame = np.ones(3)
        generation = engine.state.acquisition_generation
        done = engine.post("tune", 3000)
        engine._drain_cmds()
        self.assertTrue(done.is_set())
        self.assertIs(engine.radio, aio)
        self.assertIs(engine.state.live, frame)
        self.assertEqual(generation, engine.state.acquisition_generation)
        self.assertNotIn(("aiov2", "close"), events)
        self.assertIn("no validated receiver", engine.state.error)

    def test_failed_destination_is_explicit_and_never_relabels_source_frame(self):
        def missing():
            raise HogError("adapter missing")
        engine, _, _, events = self.make_engine(wide_factory=missing)
        engine._connect()
        engine.state.live = np.ones(10)
        engine._apply("tune", (5180,))
        self.assertFalse(engine.state.connected)
        self.assertIsNone(engine.state.live)
        self.assertEqual(engine.state.profile, WIDE)
        self.assertIn("adapter missing", engine.state.error)
        self.assertTrue(engine._route_blocked)
        self.assertIn(("aiov2", "close"), events)
        engine._apply("tune", (98,))
        self.assertTrue(engine.state.connected)
        self.assertFalse(engine._route_blocked)

    def test_unconfirmed_close_never_opens_destination(self):
        engine, aio, _, events = self.make_engine()
        engine._connect()
        aio.close = Mock(side_effect=HogError("stop unconfirmed"))
        engine._apply("tune", (5180,))
        self.assertNotIn(("test-wide", "open"), events)
        self.assertFalse(engine.state.connected)
        self.assertIn("stop unconfirmed", engine.state.error)
        # A second close may be a no-op after the backend drops its fd; that
        # cannot establish a device stop or authorize another receiver.
        aio.close.side_effect = None
        engine._apply("tune", (5180,))
        self.assertNotIn(("test-wide", "open"), events)
        self.assertIn("recover the device", engine.state.error)

    def test_standalone_aio_retries_close_before_replacing_a_stuck_worker(self):
        owner = AIOV2Radio()
        worker = owner._process = Mock()
        worker.is_alive.return_value = True
        factory = Mock(return_value=Radio(AIOV2_PROFILE, []))
        engine = Engine(factory, State(profile=AIOV2_PROFILE, mode="LIVE", band="fm"), threading.Lock())
        engine.radio = owner

        for _ in range(2):
            with self.assertRaisesRegex(HogError, "stop unconfirmed"):
                engine._connect()
            self.assertIs(engine.radio, owner)
            factory.assert_not_called()
        worker.is_alive.return_value = False
        engine._connect()
        worker.close.assert_called_once()
        factory.assert_called_once()
        self.assertIs(engine.radio, factory.return_value)
        self.assertTrue(engine.state.connected)

    def test_mode_handoff_uses_destination_workflow_initialization(self):
        for mode, expected in (("FM", 98.0), ("ADSB", 1090.0)):
            with self.subTest(mode=mode):
                engine, _, _, _ = self.make_engine()
                engine._connect()
                engine._apply("tune", (121.5,))
                engine._apply("tune", (5180,))
                engine._apply("mode", (mode,))
                self.assertEqual((engine.state.profile.key, engine.state.mode, engine.state.centre_mhz),
                                 ("aiov2", mode, expected))

    def test_slow_old_frame_is_discarded_at_request_time_even_when_returning_to_same_frequency(self):
        engine, aio, _, _ = self.make_engine()
        engine._connect()
        original = aio.spec
        def delayed(*args):
            result = original(*args)
            engine.post("tune", 5180)
            engine.post("tune", 98)
            return result
        aio.spec = delayed
        engine._live_once()
        self.assertIsNone(engine.state.live)
        engine._drain_cmds()
        self.assertEqual((engine.state.profile.key, engine.state.centre_mhz), ("aiov2", 98))
        self.assertIsNone(engine.state.live)

    def test_handoff_cancellation_does_not_quit_engine(self):
        engine, aio, wide, _ = self.make_engine()
        began = threading.Event()
        def blocked(*_):
            began.set()
            end = time.monotonic() + 2
            while not aio.cancelled() and time.monotonic() < end:
                time.sleep(0.005)
            raise HogCancelled()
        aio.spec = blocked
        engine.start()
        try:
            self.assertTrue(began.wait(2))
            self.assertTrue(engine.post("tune", 5180).wait(2))
            self.wait_for(lambda: wide.frames > 1)
            self.assertTrue(engine.is_alive())
            self.assertFalse(engine.stop_flag)
        finally:
            engine.post("quit")
            engine.join(3)
        self.assertFalse(engine.is_alive())

    def test_handoff_during_connect_retry_serves_destination_without_reopening(self):
        engine, aio, wide, events = self.make_engine()
        failed = threading.Event()

        def absent():
            failed.set()
            raise HogError("AIO unplugged")

        aio.open = Mock(side_effect=absent)
        engine.retry_s = 30
        engine.start()
        try:
            self.assertTrue(failed.wait(2))
            self.assertTrue(engine.post("receiver", WIDE.key).wait(2))
            self.wait_for(lambda: wide.frames > 1)
            self.assertEqual(events.count((WIDE.key, "open")), 1)
            self.assertNotIn((WIDE.key, "close"), events)
            aio.open.assert_called_once()
            self.assertTrue(engine.state.connected)
        finally:
            engine.post("quit")
            engine.join(3)
        self.assertFalse(engine.is_alive())

    def test_new_selection_can_cancel_a_handoff_during_connect_retry(self):
        engine, aio, c5, events = self.make_engine(wide_profile=C5_PROFILE)
        receipts = []
        opened, spec = aio.open, aio.spec

        def absent():
            aio.open = opened
            receipts.append(engine.post("receiver", "c5"))
            raise HogError("AIO unplugged")

        def interrupted():
            receipts.append(engine.post("receiver", "aiov2"))
            self.assertTrue(c5.cancelled())
            raise HogCancelled()

        def acquired(*args):
            engine.post("quit")
            return spec(*args)

        aio.open, c5.open, aio.spec = absent, interrupted, acquired
        engine.run()
        self.assertEqual([done.is_set() for done in receipts], [True, True])
        self.assertEqual(aio.frames, 1)
        self.assertEqual(events.count(("aiov2", "open")), 1)
        self.assertLess(events.index(("c5", "close")), events.index(("aiov2", "open")))

    def test_failed_handoff_stays_blocked_until_explicit_retry_then_serves_once(self):
        engine, aio, wide, events = self.make_engine()
        failed = threading.Event()

        def absent():
            failed.set()
            raise HogError("AIO unplugged")

        aio.open = Mock(side_effect=absent)
        opened = wide.open
        wide.open = Mock(side_effect=HogError("destination unplugged"))
        engine.retry_s = 30
        engine.start()
        try:
            self.assertTrue(failed.wait(2))
            self.assertTrue(engine.post("receiver", WIDE.key).wait(2))
            self.assertFalse(engine.state.connected)
            self.assertTrue(engine._route_blocked)
            # Rejected input must neither resume the failed destination nor
            # silently turn its explicit retry barrier into an automatic loop.
            self.assertTrue(engine.post("receiver", "missing").wait(2))
            self.assertEqual(wide.frames, 0)
            wide.open.assert_called_once()
            aio.open.assert_called_once()
            wide.open.side_effect = opened
            self.assertTrue(engine.post("receiver", WIDE.key).wait(2))
            self.wait_for(lambda: wide.frames > 1)
            self.assertEqual(wide.open.call_count, 2)
            self.assertEqual(events.count((WIDE.key, "open")), 1)
            self.assertFalse(engine._route_blocked)
        finally:
            engine.post("quit")
            engine.join(3)
        self.assertFalse(engine.is_alive())

    def test_rejected_handoff_preserves_automatic_connection_retry_delay(self):
        engine, aio, wide, events = self.make_engine()
        failed, retried = threading.Event(), threading.Event()
        opened = aio.open

        def retry():
            if not failed.is_set():
                failed.set()
                raise HogError("AIO unplugged")
            retried.set()
            return opened()

        aio.open = Mock(side_effect=retry)
        engine.retry_s = 1.0
        engine.start()
        try:
            self.assertTrue(failed.wait(2))
            self.assertTrue(engine.post("receiver", "missing").wait(0.5))
            self.assertFalse(engine.state.connected)
            self.assertFalse(engine._route_blocked)
            self.assertFalse(retried.wait(0.1))
            self.assertTrue(retried.wait(2))
            self.wait_for(lambda: aio.frames > 1)
            self.assertEqual(aio.open.call_count, 2)
            self.assertEqual(events.count(("aiov2", "open")), 1)
            self.assertEqual(wide.frames, 0)
            self.assertNotIn((WIDE.key, "open"), events)
        finally:
            engine.post("quit")
            engine.join(3)
        self.assertFalse(engine.is_alive())

    def test_stream_handoff_waits_for_its_finally_cleanup(self):
        engine, _, _, events = self.make_engine()
        engine._connect()
        engine._streaming = True
        self.assertTrue(engine._apply("tune", (5180,)))
        self.assertNotIn(("aiov2", "close"), events)
        engine._streaming = False
        engine._apply_deferred()
        self.assertIn(("test-wide", "open"), events)

    def test_streamed_opposing_route_requests_keep_queue_order_and_latest_intent(self):
        engine, _, _, events = self.make_engine()
        engine._connect()
        engine._streaming = True
        engine.post("tune", 5180)
        engine.post("tune", 98)
        engine._drain_cmds()
        self.assertNotIn(("test-wide", "open"), events)
        engine._streaming = False
        engine._apply_deferred()
        self.assertEqual((engine.state.profile.key, engine.state.centre_mhz), ("aiov2", 98))
        self.assertIsNone(engine._pending_route)
        self.assertTrue(engine.cmds.empty())

    def test_global_band_navigation_selects_live_for_snapshot_only_receiver(self):
        engine, _, _, _ = self.make_engine()
        engine._connect()
        engine.state.band = "ism"
        engine._apply("band_next", ())
        self.assertEqual((engine.state.profile.key, engine.state.band, engine.state.mode), ("test-wide", "5", "LIVE"))
        engine._apply("band_next", ())
        self.assertEqual((engine.state.profile.key, engine.state.band, engine.state.mode), ("aiov2", "fm", "PANO"))

    def test_band_selection_into_a_panorama_capable_snapshot_route_sweeps_its_plan(self):
        panorama = replace(WIDE, key="test-pano", modes=("PANO", "LIVE"), bands={
            "5": {"name": "5 GHz", "f0": 5035, "f1": 5155, "centres": (5065, 5125, 60),
                  "rate": 0, "nfft": 1024, "navg": 2}})
        engine, aio, wide, events = self.make_engine(wide_profile=panorama)
        engine._connect()
        engine._apply("band", ("5",))
        state = engine.state
        self.assertIs(state.profile, panorama)
        self.assertEqual((state.mode, state.band), ("PANO", "5"))
        self.assertLess(events.index(("aiov2", "close")), events.index(("test-pano", "open")))
        engine._pano_once()
        self.assertEqual(state.pano_rows, 1)
        self.assertEqual((state.pano_f0, state.pano_f1), (5035.0, 5155.0))
        self.assertEqual(len(state.pano), 2 * 768)
        self.assertEqual([event[2] for event in events if event[:2] == ("test-pano", "tile")], [5065, 5125])
        self.assertIsNone(state.live)
        # Returning to the AIO restores its own workflow, not the panorama's tiles.
        engine._apply("tune", (99.5,))
        self.assertIs(state.profile, AIOV2_PROFILE)
        self.assertIsNone(state.pano)

    def test_unsupported_capture_and_gain_never_touch_snapshot_hardware(self):
        engine, _, wide, _ = self.make_engine()
        engine._connect()
        engine._apply("tune", (5180,))
        wide.capture = Mock()
        wide.gain_manual = Mock()
        engine._apply("capture", (1024,))
        self.assertIn("sample format", engine.state.error)
        engine._apply("gain", (12,))
        self.assertIn("no validated gain", engine.state.error)
        wide.capture.assert_not_called()
        wide.gain_manual.assert_not_called()

    def test_unknown_scan_completion_blocks_snapshot_open(self):
        engine, _, _, events = self.make_engine(wifi_resource="ac1200")
        engine._connect()
        engine.wifi_worker = Mock()
        engine.wifi_worker.suspend.return_value = False
        engine._apply("tune", (5180,))
        self.assertNotIn(("test-wide", "open"), events)
        self.assertIn("survey has not confirmed", engine.state.error)
        self.assertFalse(engine.state.connected)

    def test_lazy_wifi_never_opens_until_explicit_scan_and_then_returns_idle(self):
        events = []
        radio = SurveyRadio(events)
        radio.release.set()
        factory = Mock(return_value=radio)
        worker = WiFiWorker(factory, State(), threading.Lock(), auto_scan=False)
        worker.start()
        try:
            self.assertTrue(worker.post("control", "b").wait(1))
            factory.assert_not_called()
            self.assertTrue(worker.post("select", 1234).wait(1))
            self.assertTrue(worker.activity_done.wait(1))
            self.assertIn("supported Wi-Fi", worker.state.wifi_error)
            factory.assert_not_called()
            worker.post("scan")
            self.assertTrue(radio.started.wait(1))
            self.assertTrue(worker.activity_done.wait(1))
            self.assertEqual(events.count(("wifi", "scan")), 1)
            self.assertIn(("wifi", "close"), events)
            self.assertTrue(worker.state.wifi_status["idle"])
        finally:
            worker.post("quit")
            worker.join(2)
        self.assertFalse(worker.is_alive())

    def test_survey_lends_the_snapshot_adapter_and_restores_it_after_confirmed_completion(self):
        engine, _, wide, events = self.make_engine(wifi_resource="ac1200")
        wifi = SurveyRadio(events)
        engine.configure_wifi(lambda: wifi, auto_scan=False)
        engine.start()
        try:
            self.assertTrue(engine.post("tune", 5180).wait(2))
            self.wait_for(lambda: wide.frames >= 2)
            engine.post("wifi_scan")
            self.assertTrue(wifi.started.wait(2))
            self.assertLess(events.index(("test-wide", "close")), events.index(("wifi", "scan")))
            self.assertFalse(engine.state.connected)
            before = wide.frames
            wifi.release.set()
            self.wait_for(lambda: wide.frames > before and engine.state.connected)
            self.assertLess(events.index(("wifi", "close")),
                            len(events) - 1 - events[::-1].index(("test-wide", "open")))
            self.assertEqual(engine.state.aps[0][1], 5180)
            self.assertEqual((engine.state.profile, engine.state.centre_mhz), (WIDE, 5180))
        finally:
            engine.post("quit")
            engine.join(3)
        self.assertFalse(engine.is_alive())

    def test_suspending_an_active_scan_does_not_treat_userspace_cancellation_as_release(self):
        wifi = SurveyRadio([])
        worker = WiFiWorker(lambda: wifi, State(), threading.Lock())
        worker.start()
        try:
            self.assertTrue(wifi.started.wait(1))
            self.assertFalse(worker.suspend(timeout=0.02))
            self.assertFalse(wifi.cancelled())
            wifi.release.set()
            self.assertTrue(worker.suspend(timeout=1))
            self.assertIsNone(worker.radio)
        finally:
            worker.post("quit")
            worker.join(2)

    def test_resuming_during_close_cannot_leave_a_stale_ownership_acknowledgement(self):
        wifi = SurveyRadio([])
        worker = WiFiWorker(lambda: wifi, State(), threading.Lock(), auto_scan=False)
        close_started, close_release = threading.Event(), threading.Event()
        original_close = worker._close
        def slow_close():
            if not close_started.is_set():
                close_started.set()
                close_release.wait(1)
            original_close()
        worker._close = slow_close
        worker.start()
        try:
            self.assertFalse(worker.suspend(timeout=0.02))
            self.assertTrue(close_started.wait(1))
            worker.resume()
            worker.post("scan")
            close_release.set()
            self.assertTrue(wifi.started.wait(1))
            self.assertFalse(worker.suspend(timeout=0.02))
            wifi.release.set()
            self.assertTrue(worker.suspend(timeout=1))
        finally:
            close_release.set()
            worker.post("quit")
            worker.join(2)


class ExplicitReceiverTests(unittest.TestCase):
    def make_engine(self, initial=AIOV2_PROFILE):
        events = []
        radios = {profile.key: Radio(profile, events)
                  for profile in (AIOV2_PROFILE, C5_PROFILE, MEDIATEK_PROFILE)}
        state = State(profile=initial, mode="LIVE", band=initial.default_band,
                      centre_mhz=98 if initial is AIOV2_PROFILE else 2437)
        engine = Engine(lambda: radios[initial.key], state, threading.Lock())
        engine.configure_receivers(tuple(
            ReceiverRoute(radio.profile, lambda radio=radio: radio, validated=True,
                          resource="ac1200" if radio.profile is MEDIATEK_PROFILE else "")
            for radio in radios.values()))
        engine._connect()
        return engine, radios, events

    def test_cancellation_during_resync_distinguishes_handoff_from_quit(self):
        for quit_now in (False, True):
            with self.subTest(quit_now=quit_now):
                engine, radios, events = self.make_engine(C5_PROFILE)
                aio, c5 = radios["aiov2"], radios["c5"]
                receipts = []
                spec = aio.spec

                def interrupted():
                    if quit_now:
                        engine.post("quit")
                    else:
                        receipts.append(engine.post("receiver", "aiov2"))
                    self.assertTrue(c5.cancelled())
                    raise HogCancelled()

                def acquired(*args):
                    engine.post("quit")
                    return spec(*args)

                c5.spec = Mock(side_effect=HogTimeout("missed block"))
                c5.sync = Mock(side_effect=interrupted)
                aio.spec = acquired
                engine.run()
                c5.sync.assert_called_once()
                self.assertEqual(events.count(("c5", "close")), 1)
                if quit_now:
                    self.assertNotIn(("aiov2", "open"), events)
                else:
                    self.assertTrue(receipts[0].is_set())
                    self.assertEqual(aio.frames, 1)
                    self.assertLess(events.index(("c5", "close")), events.index(("aiov2", "open")))

    def test_selection_restores_each_receiver_frequency_mode_and_controls(self):
        engine, _, events = self.make_engine()
        engine._apply("centre", (121.5,))
        engine._apply("mode", ("AM",))
        engine._apply("gain", (25,))
        engine._apply("receiver", ("c5",))
        engine._apply("centre", (5800,))
        engine._apply("gain", (72,))
        engine._apply("bandwidth", (24,))
        engine._apply("continuous", (True,))
        engine._apply("receiver", ("mediatek",))
        engine._apply("centre", (5180,))
        engine._apply("receiver", ("aiov2",))
        self.assertEqual((engine.state.mode, engine.state.centre_mhz, engine.state.gain), ("AM", 121.5, 25))
        engine._apply("receiver", ("c5",))
        self.assertEqual((engine.state.centre_mhz, engine.state.gain, engine.state.bandwidth,
                          engine.state.continuous), (5800, 72, 24, True))
        engine._apply("receiver", ("mediatek",))
        self.assertEqual((engine.state.centre_mhz, engine.state.gain, engine.state.continuous), (5180, None, False))
        self.assertLess(events.index(("aiov2", "close")), events.index(("c5", "open")))
        self.assertLess(events.index(("c5", "close")), events.index(("mediatek", "open")))

    def test_repeated_cycle_commands_resolve_in_queue_order(self):
        engine, _, events = self.make_engine()
        done = [engine.post("receiver_next") for _ in range(3)]
        engine._drain_cmds()
        self.assertTrue(all(request.is_set() for request in done))
        self.assertEqual(engine.state.profile, AIOV2_PROFILE)
        self.assertEqual([key for key, event, *rest in events if event == "open"],
                         ["aiov2", "c5", "mediatek", "aiov2"])

    def test_paused_receiver_does_not_freeze_another_and_keeps_its_pause_on_return(self):
        engine, _, _ = self.make_engine()
        engine._apply("paused", (True,))
        engine._apply("peak_hold", (False,))
        engine._apply("receiver", ("c5",))
        self.assertFalse(engine.state.paused)
        self.assertTrue(engine.state.peak_hold)
        engine._live_once()
        self.assertIsNotNone(engine.state.live)
        engine._apply("receiver", ("aiov2",))
        self.assertTrue(engine.state.paused)
        self.assertFalse(engine.state.peak_hold)

    def test_return_to_audio_retries_failed_output_and_clears_old_telemetry(self):
        engine, radios, _ = self.make_engine()
        self.addCleanup(engine._stop_streams)
        engine._apply("mode", ("FM",))
        radio = radios["aiov2"]
        radio.sync = Mock()
        radio.stop_stream = Mock()
        radio.read_stream = Mock(return_value=Capture(
            fm.BLOCK_SAMPLES, fm.SAMPLE_RATE, 98 + fm.LO_OFFSET_MHZ,
            bytes(fm.BLOCK_SAMPLES * 2)))
        output = Mock()
        output.start.side_effect = HogError("audio output unavailable")
        with patch("hog.engine.fm.AudioOutput", return_value=output), \
                patch("hog.engine.fm.station_quality", return_value=(False, 0.0)):
            engine._fm_once()
            engine._fm_once()
            # An active failed workflow must not repeatedly reopen aplay.
            output.start.assert_called_once()
            self.assertEqual(engine._fm_audio_error, "audio output unavailable")
            output.start.side_effect = None
            engine.state.fm_snr_db = 18.0
            engine.state.voice_squelch_open = True
            engine._apply("receiver", ("c5",))
            self.assertEqual(engine.state.fm_status, "")
            self.assertIsNone(engine.state.fm_snr_db)
            self.assertFalse(engine.state.voice_squelch_open)
            engine._apply("receiver", ("aiov2",))
            self.assertEqual(engine.state.mode, "FM")
            engine._fm_once()
            self.assertEqual(output.start.call_count, 2)
            output.write.assert_called_once()
            self.assertEqual(engine.state.fm_status, "Listening")
            self.assertEqual(engine.state.error, "")

    def test_unknown_and_current_receiver_leave_acquisition_untouched(self):
        for key in ("missing", "aiov2"):
            with self.subTest(key=key):
                engine, radios, events = self.make_engine()
                engine.state.live = frame = np.ones(8)
                generation = engine.state.acquisition_generation
                done = engine.post("receiver", key)
                engine._drain_cmds()
                self.assertTrue(done.is_set())
                self.assertIs(engine.radio, radios["aiov2"])
                self.assertIs(engine.state.live, frame)
                self.assertEqual(engine.state.acquisition_generation, generation)
                self.assertNotIn(("aiov2", "close"), events)
                if key == "missing":
                    self.assertIn("receiver is not available", engine.state.error)

    def test_selection_invalidates_old_snapshot_at_request_time(self):
        engine, radios, _ = self.make_engine()
        original = radios["aiov2"].spec
        def delayed(*args):
            result = original(*args)
            engine.post("receiver", "c5")
            return result
        radios["aiov2"].spec = delayed
        engine._live_once()
        self.assertIsNone(engine.state.live)
        engine._drain_cmds()
        self.assertEqual(engine.state.profile, C5_PROFILE)

    def test_stream_defers_selection_and_later_cycles_see_destination(self):
        engine, _, events = self.make_engine()
        engine._streaming = True
        engine.post("receiver", "c5")
        engine.post("receiver_next")
        engine._drain_cmds()
        self.assertNotIn(("aiov2", "close"), events)
        engine._streaming = False
        engine._apply_deferred()
        self.assertEqual(engine.state.profile, MEDIATEK_PROFILE)
        self.assertIsNone(engine._pending_route)

    def test_deferred_receipt_is_not_replaced_while_source_is_recovering(self):
        engine, _, _ = self.make_engine()
        engine._streaming = True
        first = engine.post("receiver", "c5")
        engine._drain_cmds()
        second = engine.post("receiver", "aiov2")
        engine._drain_cmds()
        self.assertFalse(first.is_set())
        self.assertFalse(second.is_set())
        engine._streaming = False
        engine._apply_deferred()
        self.assertTrue(first.is_set())
        self.assertTrue(second.is_set())
        self.assertEqual(engine.state.profile, AIOV2_PROFILE)

    def test_failed_selection_can_retry_the_same_receiver(self):
        engine, radios, _ = self.make_engine()
        original = radios["c5"].open
        radios["c5"].open = Mock(side_effect=HogError("C5 unplugged"))
        engine._apply("receiver", ("c5",))
        self.assertFalse(engine.state.connected)
        self.assertTrue(engine._route_blocked)
        self.assertIn("C5 unplugged", engine.state.error)
        self.assertEqual(engine.state.device, "")
        radios["c5"].open = original
        engine._apply("receiver", ("c5",))
        self.assertTrue(engine.state.connected)
        self.assertFalse(engine._route_blocked)

    def test_busy_shared_adapter_never_opens_but_an_independent_c5_can_recover(self):
        engine, _, events = self.make_engine()
        engine.wifi_worker = Mock()
        engine.wifi_worker.suspend.return_value = False
        engine._apply("receiver", ("mediatek",))
        self.assertNotIn(("mediatek", "open"), events)
        self.assertIn("survey has not confirmed", engine.state.error)
        engine._apply("receiver", ("c5",))
        self.assertTrue(engine.state.connected)
        self.assertEqual(engine.state.profile, C5_PROFILE)
        engine.wifi_worker.resume.assert_called()

    def test_video_return_and_ble_controls_belong_to_the_receiver(self):
        engine, _, _ = self.make_engine(C5_PROFILE)
        engine.state.ble_channel, engine.state.ble_hop = 39, False
        engine._apply("vtx_open", (5800,))
        engine.state.vtx_dwell_s = 4.0
        engine.state.vtx_scanning = True
        engine.state.vtx_hits = ((5800, "fixture", "PAL", -50, time.time()),)
        engine.state.lora = {"chirps": 4}
        engine._apply("receiver", ("mediatek",))
        self.assertIsNone(engine._vtx_return)
        self.assertFalse(engine.state.vtx_scanning)
        self.assertEqual(engine.state.vtx_hits, ())
        self.assertEqual(engine.state.lora, {})
        self.assertEqual((engine.state.ble_channel, engine.state.ble_hop), (37, True))
        engine._apply("vtx_open", (5780,))
        engine._apply("receiver", ("c5",))
        self.assertEqual((engine.state.mode, engine.state.centre_mhz), ("VTX", 5800))
        self.assertEqual((engine.state.ble_channel, engine.state.ble_hop), (39, False))
        self.assertEqual(engine.state.vtx_dwell_s, 4.0)
        engine._apply("vtx_close", ())
        self.assertEqual((engine.state.mode, engine.state.centre_mhz), ("LIVE", 2437))

    def test_c5_can_keep_independent_wifi_companion_during_receiver_switch(self):
        engine, _, events = self.make_engine(C5_PROFILE)
        wifi = SurveyRadio(events)
        factory = Mock(return_value=wifi)
        engine.configure_wifi(factory, auto_scan=False)
        self.assertTrue(engine.state.wifi_enabled)
        engine._apply("receiver", ("aiov2",))
        self.assertEqual(engine.state.profile, AIOV2_PROFILE)
        self.assertTrue(engine.state.wifi_enabled)
        factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
