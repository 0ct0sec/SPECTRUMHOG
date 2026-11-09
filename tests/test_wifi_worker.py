# SPDX-License-Identifier: GPL-3.0-or-later
"""The Wi-Fi worker cannot retune, stop or fail the AIO receiver."""
import collections
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from hog.proto import DeviceInfo, HogCancelled, HogError, HogTimeout
from hog.wifi_worker import WiFiWorker


class FakeRadio:
    port_name = "wlan1"
    channels = ((2, 1, 2412), (2, 6, 2437), (5, 36, 5180), (6, 1, 5955), (6, 5, 5975))

    def __init__(self):
        self.cancelled = lambda: False
        self.info = DeviceInfo(family="AC1200", caps={"WIFI_SCAN", "SURVEYCHAN"})
        self.open = Mock(return_value=self.info)
        self.close = Mock()
        self.temperature = Mock(return_value=None)
        self.hog_status = Mock(return_value={"driver": "mt7921u", "interface": "wlan1"})
        self.survey = Mock(return_value={"aps": [("aa:bb:cc:dd:ee:01", 2412, -45, 20, "Two"),
                                                ("aa:bb:cc:dd:ee:01", 5955, -65, 80, "Six"),
                                                ("aa:bb:cc:dd:ee:01", 2412, -50, 20, "Weaker")]})


def state():
    return SimpleNamespace(
        wifi_enabled=True, wifi_connected=False, wifi_device="", wifi_error="",
        wifi_status={}, wifi_status_time=0.0, wifi_channels=(), wifi_caps=frozenset(),
        aps=[], survey_time=0.0, survey_scope="", survey_running=False,
        survey_band=0, survey_channel=0, survey_dwell_ms=120,
        log=collections.deque(maxlen=200), mode="FM", centre_mhz=98.0,
        connected=True, error="AIO status belongs to AIO", live=object(),
        fm_volume=0.7, aircraft_listen=True,
    )


class WiFiWorkerTests(unittest.TestCase):
    def worker(self, radio=None, factory=None):
        radio = radio or FakeRadio()
        worker = WiFiWorker(factory or (lambda: radio), state(), threading.Lock())
        worker.retry_s = 0.02
        worker.health_period_s = 0.03
        self.addCleanup(self.stop, worker)
        return worker, radio

    def stop(self, worker):
        worker.post("quit")
        if worker.ident is not None:
            worker.join(1)
        self.assertFalse(worker.is_alive())

    def until(self, condition, seconds=1.5):
        end = time.monotonic() + seconds
        while not condition() and time.monotonic() < end:
            time.sleep(0.005)
        self.assertTrue(condition())

    def aio_fields(self, s):
        return (s.mode, s.centre_mhz, s.connected, s.error, s.live, s.fm_volume, s.aircraft_listen)

    def test_startup_scans_once_and_keeps_both_frequency_identities(self):
        worker, radio = self.worker()
        before = self.aio_fields(worker.state)
        worker.start()
        self.until(lambda: worker.state.survey_time > 0 and not worker.state.survey_running)
        self.assertEqual(self.aio_fields(worker.state), before)
        self.assertEqual(worker.state.aps, [("aa:bb:cc:dd:ee:01", 2412, -45, 20, "Two"),
                                          ("aa:bb:cc:dd:ee:01", 5955, -65, 80, "Six")])
        self.until(lambda: radio.temperature.call_count >= 2)
        radio.survey.assert_called_once_with(120, 0, channel=0)
        self.assertTrue(worker.state.wifi_connected)
        self.assertIn("AC1200 on wlan1", worker.state.wifi_device)
        self.assertEqual(worker.state.wifi_status["driver"], "mt7921u")
        self.assertTrue(worker.state.wifi_status_time)
        self.assertFalse(worker.state.survey_running)

    def test_settings_queued_before_scan_are_applied_in_order(self):
        worker, radio = self.worker()
        acknowledgements = [worker.post("control", key) for key in ("b", "b", "b", "RIGHT", "RIGHT", "d")]
        acknowledgements.append(worker.post("scan"))
        worker.start()
        self.until(lambda: worker.state.survey_time > 0 and not worker.state.survey_running)
        self.assertTrue(all(event.is_set() for event in acknowledgements))
        # Before open, the documented 6GHz list starts with special channel2.
        radio.survey.assert_called_once_with(250, 6, channel=1)

    def test_channel_steps_use_driver_plan_and_selection_keeps_band(self):
        worker, radio = self.worker()
        worker.start()
        self.until(lambda: worker.state.survey_time > 0 and not worker.state.survey_running)
        first = worker.state.survey_time
        request = worker.post("select", 5975.0)
        self.until(lambda: worker.state.survey_time > first and not worker.state.survey_running)
        self.assertTrue(request.is_set())
        radio.survey.assert_called_with(120, 6, channel=5)
        request = worker.post("control", "RIGHT")
        self.assertTrue(request.wait(1))
        self.assertEqual(worker.state.survey_channel, 0)
        request = worker.post("control", "RIGHT")
        self.assertTrue(request.wait(1))
        self.assertEqual(worker.state.survey_channel, 1)
        request = worker.post("select", 1090)
        self.assertTrue(request.wait(1))
        self.assertEqual(worker.state.survey_band, 6)
        self.assertEqual(worker.state.survey_channel, 1)
        self.assertIn("supported Wi-Fi", worker.state.wifi_error)

    def test_slow_scan_does_not_hold_shared_lock_and_repeated_scans_coalesce(self):
        worker, radio = self.worker()
        entered, release = threading.Event(), threading.Event()
        result = radio.survey.return_value

        def slow(*args, **kwargs):
            if radio.survey.call_count == 1:
                entered.set()
                self.assertTrue(release.wait(1))
            return result

        radio.survey.side_effect = slow
        worker.start()
        self.assertTrue(entered.wait(1))
        self.assertTrue(worker.state.survey_running)
        self.assertTrue(worker.lock.acquire(timeout=0.1))
        worker.state.centre_mhz = 100.1  # The AIO thread/UI can work during iw.
        worker.lock.release()
        requests = [worker.post("scan") for _ in range(1000)]
        self.assertIs(requests[0], requests[-1])
        self.assertEqual(len(worker._commands), 1)
        release.set()
        self.until(lambda: radio.survey.call_count == 2 and not worker.state.survey_running)
        self.until(lambda: radio.temperature.call_count >= 2)
        self.assertEqual(radio.survey.call_count, 2)
        self.assertEqual(worker.state.centre_mhz, 100.1)
        self.assertTrue(requests[0].is_set())

    def test_failed_scan_preserves_last_observations_and_awaits_explicit_retry(self):
        for failure in (HogError("scan busy"), HogTimeout("scan timed out")):
            with self.subTest(failure=failure):
                worker, radio = self.worker()
                worker.start()
                self.until(lambda: worker.state.survey_time > 0 and not worker.state.survey_running)
                previous = (worker.state.survey_time, list(worker.state.aps), worker.state.survey_scope)
                before = self.aio_fields(worker.state)
                radio.survey.side_effect = failure
                worker.post("scan")
                self.until(lambda: worker.state.wifi_error == str(failure))
                health_count = radio.temperature.call_count
                self.until(lambda: radio.temperature.call_count > health_count)
                self.assertEqual(radio.survey.call_count, 2)
                self.assertEqual((worker.state.survey_time, worker.state.aps, worker.state.survey_scope), previous)
                self.assertEqual(self.aio_fields(worker.state), before)
                self.assertTrue(worker.state.wifi_connected)
                self.assertFalse(worker.state.survey_running)
                radio.survey.side_effect = None
                worker.post("scan")
                self.until(lambda: worker.state.survey_time > previous[0] and not worker.state.survey_running)
                self.assertFalse(worker.state.wifi_error)
                self.stop(worker)

    def test_missing_wifi_retries_without_changing_aio_and_quit_is_responsive(self):
        attempts = Mock(side_effect=HogError("adapter absent"))
        worker, _ = self.worker(factory=attempts)
        before = self.aio_fields(worker.state)
        worker.start()
        self.until(lambda: attempts.call_count >= 2)
        self.assertIn("adapter absent", worker.state.wifi_error)
        self.assertFalse(worker.state.wifi_connected)
        self.assertEqual(self.aio_fields(worker.state), before)
        self.stop(worker)

    def test_unplugged_idle_radio_reconnects_and_scans_new_receiver(self):
        first, second = FakeRadio(), FakeRadio()
        second.port_name = "wlan2"
        factory = Mock(side_effect=[first, second])
        worker, _ = self.worker(factory=factory)
        worker.start()
        self.until(lambda: worker.state.survey_time > 0 and not worker.state.survey_running)
        previous = worker.state.survey_time
        before = self.aio_fields(worker.state)
        first.temperature.side_effect = OSError("PHY disappeared")
        self.until(lambda: worker.state.survey_time > previous and not worker.state.survey_running
                   and worker.state.wifi_device.endswith("wlan2"))
        self.assertEqual(self.aio_fields(worker.state), before)
        first.close.assert_called_once()
        second.survey.assert_called_once()
        self.assertFalse(worker.state.wifi_error)
        self.stop(worker)
        second.close.assert_called_once()

    def test_transport_failure_during_scan_reconnects_independently(self):
        first, second = FakeRadio(), FakeRadio()
        first.survey.side_effect = OSError("USB removed")
        worker, _ = self.worker(factory=Mock(side_effect=[first, second]))
        before = self.aio_fields(worker.state)
        worker.start()
        self.until(lambda: worker.state.survey_time > 0 and not worker.state.survey_running)
        first.close.assert_called_once()
        second.survey.assert_called_once()
        self.assertEqual(self.aio_fields(worker.state), before)

    def test_quit_cancels_backend_without_waiting_for_scan_timeout(self):
        worker, radio = self.worker()
        entered = threading.Event()

        def blocked(*args, **kwargs):
            entered.set()
            while not radio.cancelled():
                time.sleep(0.005)
            raise HogCancelled()

        radio.survey.side_effect = blocked
        worker.start()
        self.assertTrue(entered.wait(1))
        pending = worker.post("status")
        before = self.aio_fields(worker.state)
        self.stop(worker)
        self.assertTrue(pending.is_set())
        self.assertFalse(worker.state.survey_running)
        self.assertEqual(self.aio_fields(worker.state), before)
        radio.close.assert_called_once()

    def test_diagnostics_refresh_never_starts_a_scan_or_requires_led_fields(self):
        worker, radio = self.worker()
        worker.start()
        self.until(lambda: worker.state.survey_time > 0 and not worker.state.survey_running)
        prior = worker.state.wifi_status_time
        radio.hog_status.return_value = {"driver": "mt7921u", "interface": "wlan1", "channels": 64}
        request = worker.post("status")
        self.until(lambda: worker.state.wifi_status_time > prior)
        self.assertTrue(request.is_set())
        self.assertEqual(worker.state.wifi_status["channels"], 64)
        radio.survey.assert_called_once()

    def test_malformed_commands_are_rejected_without_harming_other_receiver(self):
        worker, radio = self.worker()
        before = self.aio_fields(worker.state)
        for command, args in (("capture", ()), ("scan", (123,)), ("select", ()), ("select", ("bad",)),
                              ("select", (float("nan"),)), ("select", (float("inf"),)), ("select", (5975.5,)),
                              ("control", ("g",)), ("control", ()), ("status", (123,))):
            worker.post(command, *args)
            worker._drain()
            self.assertTrue(worker.state.wifi_error)
            self.assertEqual(self.aio_fields(worker.state), before)
        radio.open.assert_not_called()

    def test_pending_commands_are_bounded_and_shutdown_acknowledges_them(self):
        worker, _ = self.worker()
        requests = [worker.post("control", "b") for _ in range(worker.max_pending + 20)]
        self.assertEqual(len(worker._commands), worker.max_pending)
        self.assertTrue(all(event.is_set() for event in requests[worker.max_pending:]))
        self.assertIn("queue is full", worker.state.wifi_error)
        worker.post("quit")
        worker.start()
        worker.join(1)
        self.assertTrue(all(event.is_set() for event in requests))


if __name__ == "__main__":
    unittest.main()
