# SPDX-License-Identifier: GPL-3.0-or-later
"""Desktop power controls with simulated GPIOs, never live rail writes."""
import fcntl
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from hog import aio_power as power


class AIOPowerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.controller = power.Controller(self.temp.name)
        self.states = {"SDR": True, "GPS": False, "LORA": True, "USB": True}
        self.commands = []
        self.failure = None
        self.runner = mock.patch.object(power.subprocess, "run", side_effect=self.run_command)
        self.runner.start()
        self.addCleanup(self.runner.stop)

    def run_command(self, argv, **options):
        self.assertGreater(options["timeout"], 0)
        self.assertFalse(options.get("shell", False))
        if argv[0] == power.PINCTRL:
            output = "\n".join("%2d: op dh pd | %s // GPIO%d = output" % (
                pin, "hi" if self.states[name] is True else "lo" if self.states[name] is False else "--", pin)
                for name, pin in power.PINS.items())
            return subprocess.CompletedProcess(argv, 0, output, "")
        self.assertEqual(argv[:2], ["/usr/bin/python3", power.HELPER])
        name, value = argv[2:]
        self.commands.append((name, value))
        if name == self.failure:
            return subprocess.CompletedProcess(argv, 1, "", "GPIO unavailable")
        self.states[name] = value == "on"
        return subprocess.CompletedProcess(argv, 0, "", "")

    def test_status_only_observes_levels_and_preserves_unknown(self):
        self.states["GPS"] = None
        self.assertEqual(self.controller.read_status(), self.states)
        self.assertEqual(self.commands, [])
        with mock.patch.object(power.subprocess, "run", side_effect=OSError("missing")):
            self.assertEqual(self.controller.read_status(), dict.fromkeys(power.RAILS))
        self.assertFalse(self.controller.snapshot_path.exists())

    def test_failed_partial_and_conflicting_reads_are_unknown(self):
        for result in (
            subprocess.CompletedProcess([], 1, "7: op dh | hi", "denied"),
            subprocess.CompletedProcess([], 0, "7: op dh | hi\n7: op dl | lo", ""),
            subprocess.CompletedProcess([], 0, "7: op dh | broken", ""),
        ):
            with self.subTest(result=result), mock.patch.object(power.subprocess, "run", return_value=result):
                self.assertEqual(self.controller.read_status(), dict.fromkeys(power.RAILS))

    def test_input_and_alternate_function_pins_do_not_confirm_power(self):
        for configuration, level, enabled in (("ip pu", "hi", True), ("ip pd", "lo", False),
                                               ("a0 pu", "hi", True), ("no pd", "lo", False)):
            result = subprocess.CompletedProcess(
                [], 0, "7: %s | %s // GPIO7\n27: op dl | lo\n16: op dh | hi\n23: op dh | hi"
                % (configuration, level), "")
            with self.subTest(configuration=configuration), \
                    mock.patch.object(power.subprocess, "run", return_value=result):
                self.assertIsNone(self.controller.read_status()["SDR"])
                with self.assertRaisesRegex(power.PowerError, "reported unknown"):
                    self.controller.set_rail("SDR", enabled)
                with self.assertRaisesRegex(power.PowerError, "Cannot read all"):
                    self.controller.save_energy()
                self.assertFalse(self.controller.snapshot_path.exists())

    def test_conflicting_pin_modes_remain_unknown_in_either_order(self):
        for lines in (("7: ip pu | hi", "7: op dh | hi"),
                      ("7: op dh | hi", "7: ip pu | hi")):
            result = subprocess.CompletedProcess([], 0, "\n".join(lines), "")
            with self.subTest(lines=lines), \
                    mock.patch.object(power.subprocess, "run", return_value=result):
                self.assertIsNone(self.controller.read_status()["SDR"])

    def test_toggle_confirms_observed_state(self):
        self.assertFalse(self.controller.set_rail("SDR", False)["SDR"])
        self.assertEqual(self.commands, [("SDR", "off")])
        with mock.patch.object(self.controller, "read_status", return_value=dict.fromkeys(power.RAILS)):
            with self.assertRaisesRegex(power.PowerError, "did not confirm on"):
                self.controller.set_rail("GPS", True)

    def test_invalid_actions_never_run_hardware_commands(self):
        for name, value in (("SDR;bad", True), ("LORA", 1), ("SDR", "off"), ([], True)):
            with self.subTest(name=name, value=value), self.assertRaises(power.PowerError):
                self.controller.set_rail(name, value)
        self.assertEqual(self.commands, [])

    def test_timeout_and_helper_failure_are_reported(self):
        self.failure = "SDR"
        with self.assertRaisesRegex(power.PowerError, "GPIO unavailable"):
            self.controller.set_rail("SDR", False)
        with mock.patch.object(power.subprocess, "run", side_effect=subprocess.TimeoutExpired([], 15)):
            with self.assertRaisesRegex(power.PowerError, "timed out"):
                self.controller.set_rail("GPS", True)

    def test_energy_saving_preserves_original_snapshot_and_internal_usb(self):
        original = self.states.copy()
        self.controller.save_energy()
        self.assertEqual(self.states, dict.fromkeys(power.RADIO_RAILS, False) | {"USB": True})
        snapshot = self.controller.snapshot_path.read_bytes()
        self.assertTrue(self.controller.can_restore())
        self.states["GPS"] = True
        self.controller.save_energy()
        self.assertEqual(self.controller.snapshot_path.read_bytes(), snapshot)
        # Snapshot remains useful to a newly launched process/controller.
        restarted = power.Controller(self.temp.name)
        self.assertEqual(restarted.restore(), original)
        self.assertFalse(restarted.can_restore())
        self.assertNotIn("USB", [name for name, _ in self.commands])

    def test_snapshot_is_durable_before_first_write(self):
        actual = self.controller._set_rail

        def check_saved(name, enabled):
            self.assertEqual(json.loads(self.controller.snapshot_path.read_text())["rails"],
                             {"SDR": True, "GPS": False, "LORA": True})
            return actual(name, enabled)

        with mock.patch.object(self.controller, "_set_rail", side_effect=check_saved):
            self.controller.save_energy()

    def test_failed_save_and_restore_keep_original_snapshot_for_retry(self):
        original = self.states.copy()
        self.failure = "LORA"
        with self.assertRaises(power.PowerError):
            self.controller.save_energy()
        snapshot = self.controller.snapshot_path.read_bytes()
        self.assertFalse(self.states["SDR"])
        with self.assertRaises(power.PowerError):
            self.controller.save_energy()
        self.assertEqual(self.controller.snapshot_path.read_bytes(), snapshot)
        self.failure = None
        self.controller.save_energy()
        self.failure = "LORA"
        with self.assertRaises(power.PowerError):
            self.controller.restore()
        self.assertEqual(self.controller.snapshot_path.read_bytes(), snapshot)
        self.assertTrue(self.controller.can_restore())
        self.failure = None
        self.assertEqual(self.controller.restore(), original)

    def test_unknown_radio_or_failed_snapshot_write_prevents_saving(self):
        self.states["GPS"] = None
        with self.assertRaisesRegex(power.PowerError, "Cannot read all"):
            self.controller.save_energy()
        self.states["GPS"] = False
        with mock.patch.object(power.os, "replace", side_effect=OSError("read only")):
            with self.assertRaisesRegex(power.PowerError, "No rails were changed"):
                self.controller.save_energy()
        self.assertEqual(self.commands, [])
        self.assertFalse(self.controller.can_restore())
        self.assertEqual(list(Path(self.temp.name).glob("snapshot-*")), [])

    def test_malformed_snapshot_is_kept_and_blocks_overwrite(self):
        for value in ("broken", '{"version": 1, "rails": {"SDR": true}}',
                      '{"version": 1, "rails": {"SDR": 1, "GPS": false, "LORA": true}}'):
            self.controller.snapshot_path.write_text(value)
            self.assertFalse(self.controller.can_restore())
            with self.assertRaises(power.PowerError):
                self.controller.save_energy()
            self.assertEqual(self.controller.snapshot_path.read_text(), value)
        self.assertEqual(self.commands, [])

    def test_lock_prevents_overlapping_changes_between_controllers(self):
        with (Path(self.temp.name) / "operation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for action in (lambda: self.controller.set_rail("SDR", False),
                           self.controller.save_energy, self.controller.restore):
                with self.assertRaisesRegex(power.PowerError, "in progress"):
                    action()
        self.assertEqual(self.commands, [])

    def test_waybar_unknown_is_not_off_and_tooltip_names_internal_usb(self):
        status = power.waybar_status(self.states)
        self.assertEqual(status["text"], "AIO 3")
        self.assertIn("Internal USB: On", status["tooltip"])
        self.assertEqual(json.loads(json.dumps(status)), status)
        self.states["SDR"] = None
        unknown = power.waybar_status(self.states)
        self.assertEqual(unknown["text"], "AIO ?")
        self.assertEqual(unknown["class"], "error")
        self.assertIn("SDR: Unknown", unknown["tooltip"])
        saving = power.waybar_status(dict.fromkeys(power.RADIO_RAILS, False) | {"USB": True})
        self.assertEqual(saving["text"], "AIO 1")
        self.assertEqual(saving["class"], "saving")


if __name__ == "__main__":
    unittest.main()
