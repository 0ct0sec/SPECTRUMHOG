# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in hidden GTK checks using simulated hardware and no desktop signals.

Run with HOG_DESKTOP_TESTS=1 and the system Python on a graphical session.
The regular test suite does not require GTK or an available display.
"""
import os
import subprocess
import threading
import time
import unittest
from unittest import mock

from tools import aiov2_power as ui
from hog.aio_power import PowerError


class FakeController:
    def __init__(self):
        self.states = {"SDR": False, "GPS": True, "LORA": True, "USB": True}
        self.calls = []
        self.started = threading.Event()
        self.proceed = threading.Event()
        self.write_error = None
        self.read_error = None
        self.restore_error = None
        self.restore_available = False

    def read_status(self):
        if self.read_error:
            raise self.read_error
        return self.states.copy()

    def can_restore(self):
        if self.restore_error:
            raise self.restore_error
        return self.restore_available

    def set_rail(self, rail, enabled):
        self.calls.append((rail, enabled))
        self.started.set()
        if not self.proceed.wait(3):
            raise RuntimeError("Test did not release the simulated power change")
        if self.write_error:
            raise self.write_error
        self.states[rail] = enabled
        return self.states.copy()


@unittest.skipUnless(os.environ.get("HOG_DESKTOP_TESTS") == "1",
                     "Set HOG_DESKTOP_TESTS=1 to run hidden GTK lifecycle checks")
class AIOPowerUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            from gi.repository import Gtk
        except (ImportError, ValueError) as exc:
            raise unittest.SkipTest("GTK 3 Python bindings unavailable: %s" % exc)
        initialized, _ = Gtk.init_check([])
        if not initialized:
            raise unittest.SkipTest("A graphical session is required for the opt-in GTK tests")
        cls.bindings = ui.load_gtk()
        # Register one separate application for this suite. Reuse it to avoid
        # GTK's process-global application exports leaking between test cases.
        with mock.patch.object(ui, "load_gtk", return_value=(*cls.bindings[:5], None)):
            cls.application = ui.make_application(FakeController())
        _, Gio, _, _, _, _ = cls.bindings
        cls.application.set_application_id("io.spectrumhog.AIOPowerTests")
        cls.application.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.application.register(None)

    def setUp(self):
        self.controller = FakeController()
        # No real subprocess, GPIO helper, signal, or application instance is used.
        self.process = mock.patch.object(ui.subprocess, "run", side_effect=self.fake_signal)
        self.process.start()
        self.addCleanup(self.process.stop)
        hardware = mock.patch.object(ui, "Controller", side_effect=AssertionError("Real controller forbidden"))
        hardware.start()
        self.addCleanup(hardware.stop)
        # Ordinary hidden GTK windows exercise the widgets without layer surfaces.
        self.app = self.application
        self.app.controller = self.controller
        self.app.error = ""
        self.app.refresh_error = ""
        self.app.restore_available = False
        self.assertFalse(self.app.pending)
        _, _, self.GLib, _, _, _ = self.bindings
        self.hold = mock.patch.object(self.app, "hold", wraps=self.app.hold)
        self.release = mock.patch.object(self.app, "release", wraps=self.app.release)
        self.hold_mock = self.hold.start()
        self.release_mock = self.release.start()
        self.addCleanup(self.hold.stop)
        self.addCleanup(self.release.stop)
        self.app.states = self.controller.states.copy()
        self.app.build_window()
        self.assertFalse(self.app.window.get_visible())

    def tearDown(self):
        self.controller.proceed.set()
        self.complete()
        if self.app.window:
            self.app.window.destroy()
        self.assertEqual(self.hold_mock.call_count, self.release_mock.call_count)

    def fake_signal(self, command, **kwargs):
        self.assertEqual(command, ["pkill", "-RTMIN+8", "-x", "waybar"])
        return subprocess.CompletedProcess(command, 0, "", "")

    def complete(self):
        deadline = time.monotonic() + 4
        context = self.GLib.MainContext.default()
        while self.app.pending and time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            time.sleep(0.005)
        self.assertFalse(self.app.pending, "Worker failed to clear the pending operation")

    def start_switch(self, enabled):
        self.controller.started.clear()
        self.controller.proceed.clear()
        switch = self.app.switches["SDR"]
        switch.set_active(enabled)
        self.assertTrue(self.controller.started.wait(1), "Switch did not invoke the backend")
        self.assertTrue(self.app.pending)
        self.assertFalse(switch.get_sensitive())
        return switch

    def test_switch_waits_for_measured_readback_in_both_directions(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                switch = self.start_switch(enabled)
                self.assertEqual(switch.get_active(), not enabled)
                self.assertEqual(switch.get_state(), not enabled)
                self.controller.proceed.set()
                self.complete()
                self.assertEqual(switch.get_active(), enabled)
                self.assertEqual(switch.get_state(), enabled)
                self.assertTrue(switch.get_sensitive())
        self.assertEqual(self.controller.calls, [("SDR", True), ("SDR", False)])

    def test_close_and_reopen_during_failed_change_keeps_measured_state(self):
        self.controller.write_error = PowerError("Simulated GPIO failure")
        self.controller.restore_available = True
        self.start_switch(True)
        self.app.window.destroy()
        self.assertIsNone(self.app.window)
        self.app.build_window()
        self.assertFalse(self.app.window.get_visible())
        self.assertFalse(self.app.switches["SDR"].get_sensitive())
        self.controller.proceed.set()
        self.complete()
        self.assertFalse(self.app.switches["SDR"].get_active())
        self.assertFalse(self.app.switches["SDR"].get_state())
        self.assertTrue(self.app.switches["SDR"].get_sensitive())
        self.assertIn("Simulated GPIO failure", self.app.message.get_text())
        self.assertTrue(self.app.restore_button.get_sensitive())
        self.assertEqual(self.controller.calls, [("SDR", True)])

    def test_closing_window_does_not_abandon_inflight_change(self):
        self.start_switch(True)
        self.app.window.destroy()
        self.assertTrue(self.app.pending)
        self.assertEqual(self.release_mock.call_count, 0)
        self.controller.proceed.set()
        self.complete()
        self.assertIsNone(self.app.window)
        self.assertTrue(self.app.states["SDR"])
        self.assertEqual(self.release_mock.call_count, 1)

    def test_unexpected_worker_and_fallback_errors_finish_with_unknown_states(self):
        self.controller.write_error = RuntimeError("Unexpected worker failure")
        self.controller.read_error = OSError("Status unavailable")
        self.start_switch(True)
        self.controller.proceed.set()
        self.complete()
        self.assertEqual(self.app.states, dict.fromkeys(ui.RAILS))
        self.assertIn("Unexpected worker failure", self.app.message.get_text())
        self.assertFalse(self.app.switches["SDR"].get_sensitive())
        self.assertEqual(self.app.readings["SDR"].get_text(), "UNKNOWN")

    def test_restore_availability_failure_finishes_successful_change(self):
        self.controller.restore_error = RuntimeError("Saved states unavailable")
        self.start_switch(True)
        self.controller.proceed.set()
        self.complete()
        self.assertTrue(self.app.switches["SDR"].get_active())
        self.assertTrue(self.app.switches["SDR"].get_sensitive())
        self.assertIn("Saved states unavailable", self.app.message.get_text())
        self.assertFalse(self.app.restore_button.get_sensitive())

    def test_status_poll_error_clears_after_readback_recovers(self):
        self.controller.read_error = OSError("Status temporarily unavailable")
        self.app.refresh()
        self.complete()
        self.assertIn("Status temporarily unavailable", self.app.message.get_text())
        self.assertTrue(self.app.message.get_style_context().has_class("error"))
        self.assertFalse(self.app.switches["SDR"].get_sensitive())

        self.controller.read_error = None
        self.app.refresh()
        self.complete()
        self.assertNotIn("unavailable", self.app.message.get_text())
        self.assertFalse(self.app.message.get_style_context().has_class("error"))
        self.assertTrue(self.app.switches["SDR"].get_sensitive())
        self.assertEqual(self.controller.calls, [])

    def test_failed_user_action_survives_background_poll_recovery(self):
        self.controller.write_error = PowerError("Simulated GPIO failure")
        self.start_switch(True)
        self.controller.proceed.set()
        self.complete()
        for failure in (OSError("Status temporarily unavailable"), None):
            self.controller.read_error = failure
            self.app.refresh()
            self.complete()
            self.assertIn("Simulated GPIO failure", self.app.message.get_text())
            self.assertTrue(self.app.message.get_style_context().has_class("error"))
        self.assertFalse(self.app.switches["SDR"].get_active())


if __name__ == "__main__":
    unittest.main()
