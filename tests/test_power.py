# SPDX-License-Identifier: GPL-3.0-or-later
"""Battery telemetry, missing readings and refreshes without host hardware."""
from dataclasses import FrozenInstanceError
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hog import power


class BatteryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def supply(self, name="BAT0", **fields):
        directory = self.root / name
        directory.mkdir(exist_ok=True)
        for key, value in fields.items():
            (directory / key).write_text(str(value), encoding="ascii")
        return directory

    def test_host_charging_readings_use_power_now_and_remain_immutable(self):
        self.supply("axp20x-battery", type="Battery", present=1, status="Charging",
                    capacity=45, power_now=2_808_720, current_now=747_000,
                    voltage_now=3_760_000)
        self.supply("axp22x-ac", type="Mains", online=1)
        status = power.read_battery(self.root)
        self.assertEqual(status, power.BatteryStatus(45, 2.80872, "Charging", True))
        with self.assertRaises(FrozenInstanceError):
            status.capacity = 50

    def test_current_voltage_fallback_and_signed_power_use_magnitude(self):
        battery = self.supply(type="Battery", status="Discharging", capacity=72,
                              current_now=-1_250_000, voltage_now=3_800_000)
        self.assertEqual(power.read_battery(self.root).watts, 4.75)
        (battery / "power_now").write_text("-5000000")
        self.assertEqual(power.read_battery(self.root).watts, 5.0)
        (battery / "power_now").write_text("invalid")
        self.assertEqual(power.read_battery(self.root).watts, 4.75)

    def test_measured_zero_is_valid_but_missing_measurements_are_unknown(self):
        self.supply(type="Battery", capacity=0, power_now=0, status="Full")
        status = power.read_battery(self.root)
        self.assertEqual((status.capacity, status.watts), (0, 0.0))
        (self.root / "BAT0" / "power_now").unlink()
        self.assertIsNone(power.read_battery(self.root).watts)
        self.supply(current_now=0, voltage_now=4_000_000)
        self.assertEqual(power.read_battery(self.root).watts, 0.0)

    def test_missing_root_empty_root_and_non_battery_supply(self):
        self.assertEqual(power.read_battery(self.root / "missing"), power.BatteryStatus())
        self.assertEqual(power.read_battery(self.root), power.BatteryStatus())
        self.supply("AC", type="Mains", online=1)
        self.assertEqual(power.read_battery(self.root), power.BatteryStatus())

    def test_missing_and_malformed_optional_fields_do_not_invent_values(self):
        self.supply(type="Battery")
        self.assertEqual(power.read_battery(self.root), power.BatteryStatus(present=True))
        for value in ("NaN", "inf", "1.5", "", "unknown", "1_000", "9" * 400):
            with self.subTest(value=value):
                self.supply(capacity=value, power_now=value, current_now=value,
                            voltage_now=value, status="invalid status")
                self.assertEqual(power.read_battery(self.root), power.BatteryStatus(present=True))

    def test_out_of_range_capacity_and_nonpositive_voltage_are_unknown(self):
        for capacity in (-1, 101):
            for voltage in (0, -3_800_000):
                with self.subTest(capacity=capacity, voltage=voltage):
                    self.supply(type="Battery", capacity=capacity, current_now=1_000_000,
                                voltage_now=voltage)
                    self.assertEqual(power.read_battery(self.root), power.BatteryStatus(present=True))

    def test_unreadable_fields_and_root_are_unknown(self):
        self.supply(type="Battery", capacity=52, power_now=4_200_000)
        original = Path.read_text

        def read(path, *args, **kwargs):
            if path.name != "type":
                raise PermissionError("unreadable")
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read):
            self.assertEqual(power.read_battery(self.root), power.BatteryStatus(present=True))
        with patch.object(Path, "iterdir", side_effect=PermissionError("unreadable")):
            self.assertEqual(power.read_battery(self.root), power.BatteryStatus())

    def test_skip_absent_and_device_batteries_then_select_first_internal_name(self):
        self.supply("0-peripheral", type="Battery", present=1, scope="Device", capacity=99)
        self.supply("1-absent", type="Battery", present=0, capacity=100)
        self.supply("BAT1", type="Battery", capacity=80)
        self.supply("BAT0", type="Battery", scope="System", capacity=40)
        self.assertEqual(power.read_battery(self.root).capacity, 40)

    def test_refresh_interval_replaces_old_reading_and_failure(self):
        self.supply(type="Battery", capacity=60, status="Discharging", power_now=4_000_000)
        monitor = power.BatteryMonitor(self.root)
        first = monitor.snapshot(0)
        self.supply(capacity=61, status="Charging", power_now=2_000_000)
        self.assertIs(monitor.snapshot(4.999), first)
        refreshed = monitor.snapshot(5)
        self.assertEqual(refreshed, power.BatteryStatus(61, 2.0, "Charging", True))
        (self.root / "BAT0" / "type").unlink()
        self.assertIs(monitor.snapshot(9), refreshed)
        self.assertEqual(monitor.snapshot(10), power.BatteryStatus())
        self.supply(type="Battery")
        self.assertEqual(monitor.snapshot(15), refreshed)

    def test_monotonic_clock_default_custom_interval_and_backwards_refresh(self):
        self.supply(type="Battery", capacity=50)
        monitor = power.BatteryMonitor(self.root, interval=2)
        # Other threads may read the process clock while the fake battery changes.
        with patch("hog.power.time") as clock:
            clock.monotonic.side_effect = (100, 101, 102, 99)
            self.assertEqual(monitor.snapshot().capacity, 50)
            self.supply(capacity=49)
            self.assertEqual(monitor.snapshot().capacity, 50)
            self.assertEqual(monitor.snapshot().capacity, 49)
            self.supply(capacity=48)
            self.assertEqual(monitor.snapshot().capacity, 48)


if __name__ == "__main__":
    unittest.main()
