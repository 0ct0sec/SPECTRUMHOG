# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent AC1200 commands cannot interrupt the AIO acquisition owner."""
import threading
import time
import unittest
from unittest.mock import Mock

import numpy as np

from hog.engine import Engine, State
from hog.proto import DeviceInfo, HogCancelled, HogError, Spectrum
from hog.radios import AIOV2_PROFILE


class SpectrumRadio:
    profile = AIOV2_PROFILE
    port_name = 'USB 0'
    bytes_in = 0

    def __init__(self):
        self.info = DeviceInfo(family='AIO v2 RTL-SDR', fwopt='librtlsdr')
        self.frequency = None
        self.frames = 0
        self.close = Mock()

    def open(self):
        return self.info

    def temperature(self):
        return None

    def gain_hardware(self):
        pass

    def bandwidth(self, bandwidth):
        pass

    def set_freq(self, mhz):
        self.frequency = mhz

    def spec(self, rate, nfft, navg):
        self.frames += 1
        return Spectrum(self.frequency, nfft, 2400000, np.full(nfft, -5000, dtype='<i2').tobytes())


class ScanRadio:
    bytes_in = 0
    port_name = 'wlan1'
    channels = ((2, 1, 2412), (5, 36, 5180), (6, 5, 5975))

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.error = None
        self.close = Mock()
        self.info = DeviceInfo(family='AC1200', fwopt='Linux mt7921u', caps={'WIFI_SCAN', 'SURVEYCHAN', 'HOGSTAT'})

    def open(self):
        return self.info

    def temperature(self):
        return None

    def hog_status(self):
        return {'interface': 'wlan1', 'driver': 'mt7921u', 'channels': 3}

    def survey(self, dwell, band, channel=0):
        self.started.set()
        while not self.release.wait(0.01):
            if self.cancelled():
                raise HogCancelled()
        if self.error:
            raise self.error
        return {'aps': [('aa:bb:cc:dd:ee:01', 5975, -50, 80, 'Wi-Fi')], 'scope': '6 GHz, channel 5'}


class DualRadioEngineTests(unittest.TestCase):
    def make_engine(self):
        aio, wifi = SpectrumRadio(), ScanRadio()
        state = State(profile=AIOV2_PROFILE, mode='LIVE', band='fm', centre_mhz=98)
        engine = Engine(lambda: aio, state, threading.Lock())
        engine.configure_wifi(lambda: wifi)
        return engine, aio, wifi

    def wait_until(self, predicate):
        end = time.monotonic() + 3
        while not predicate() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(predicate())

    def stop(self, engine):
        engine.post('quit')
        engine.join(3)
        self.assertFalse(engine.is_alive())
        self.assertFalse(engine.wifi_worker.is_alive())

    def test_spectrum_advances_during_scan_and_result_cannot_retune_it(self):
        engine, aio, wifi = self.make_engine()
        engine.start()
        try:
            self.assertTrue(wifi.started.wait(2))
            self.wait_until(lambda: aio.frames >= 3)
            before = aio.frames
            self.wait_until(lambda: aio.frames >= before + 3)
            self.assertTrue(engine.state.survey_running)
            self.assertEqual((engine.state.mode, engine.state.centre_mhz, aio.frequency), ('LIVE', 98, 98))
            # Primary controls still execute while the independent scan waits.
            changed = engine.post('centre', 99.1)
            self.assertTrue(changed.wait(1))
            self.wait_until(lambda: aio.frequency == 99.1)
            self.assertTrue(engine.state.survey_running)
            wifi.release.set()
            self.wait_until(lambda: engine.state.survey_time > 0)
            self.assertEqual(engine.state.aps[0][1], 5975)
            self.assertEqual(engine.state.profile, AIOV2_PROFILE)
            self.assertEqual(aio.frequency, 99.1)
            self.assertIsNotNone(engine.state.live)
        finally:
            self.stop(engine)
        aio.close.assert_called_once()
        wifi.close.assert_called_once()

    def test_scan_errors_leave_primary_status_and_acquisition_healthy(self):
        engine, aio, wifi = self.make_engine()
        wifi.error = HogError('Wi-Fi scan busy')
        wifi.release.set()
        engine.start()
        try:
            self.wait_until(lambda: engine.state.wifi_error)
            before = aio.frames
            self.wait_until(lambda: aio.frames >= before + 2)
            self.assertTrue(engine.state.connected)
            self.assertEqual(engine.state.error, '')
            self.assertIn('busy', engine.state.wifi_error)
            self.assertEqual(engine.state.mode, 'LIVE')
        finally:
            self.stop(engine)

    def test_wifi_requests_bypass_primary_queue_and_leave_every_stream_mode_untouched(self):
        engine, _, _ = self.make_engine()
        worker = engine.wifi_worker = Mock()
        engine._stop_streams = Mock()
        engine._streaming = True
        for mode in ('FM', 'AM', 'NFM', 'ADSB', 'PANO', 'LIVE'):
            for command, args, target in (('wifi_scan', (), 'scan'), ('wifi_select', (5975,), 'select'),
                                          ('survey_control', ('b',), 'control'), ('wifi_status', (), 'status')):
                with self.subTest(mode=mode, command=command):
                    engine.state.mode = mode
                    before = engine.state.centre_mhz
                    self.assertIs(engine.post(command, *args), worker.post.return_value)
                    worker.post.assert_called_with(target, *args)
                    self.assertTrue(engine.cmds.empty())
                    self.assertFalse(engine._apply(command, args))
                    self.assertEqual((engine.state.mode, engine.state.centre_mhz), (mode, before))
                    self.assertTrue(engine._streaming)
                    engine._stop_streams.assert_not_called()

    def test_quit_cancels_a_scan_while_spectrum_is_running(self):
        engine, aio, wifi = self.make_engine()
        engine.start()
        self.assertTrue(wifi.started.wait(2))
        started = time.monotonic()
        self.stop(engine)
        self.assertLess(time.monotonic() - started, 2)
        self.assertFalse(engine.state.survey_running)
        self.assertFalse(engine.state.wifi_connected)

    def test_companion_recovers_independently_when_primary_is_missing(self):
        wifi = ScanRadio()
        wifi.release.set()
        def absent_aio():
            raise HogError('AIO power off')
        engine = Engine(absent_aio, State(profile=AIOV2_PROFILE, mode='LIVE', band='fm'), threading.Lock())
        engine.configure_wifi(lambda: wifi)
        engine.start()
        try:
            self.wait_until(lambda: engine.state.survey_time > 0)
            self.wait_until(lambda: 'AIO power off' in engine.state.error)
            self.assertTrue(engine.state.wifi_connected)
            self.assertFalse(engine.state.connected)
            self.assertIn('AIO power off', engine.state.error)
        finally:
            self.stop(engine)


if __name__ == '__main__':
    unittest.main()
