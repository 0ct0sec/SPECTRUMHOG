# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only host battery telemetry from Linux power_supply sysfs.

Watts measure battery flow: discharge while running on battery, or charge
entering the battery. They do not measure whole-device consumption on mains.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import time
from typing import Optional


POWER_SUPPLY = Path("/sys/class/power_supply")
_STATUSES = {"Charging", "Discharging", "Not charging", "Full", "Unknown"}


@dataclass(frozen=True)
class BatteryStatus:
    capacity: Optional[int] = None
    watts: Optional[float] = None
    status: str = "Unknown"
    present: bool = False


def _text(path):
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None


def _integer(path):
    value = _text(path)
    if value is None or not value.lstrip("+-").isdecimal():
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _watts(battery):
    power = _integer(battery / "power_now")
    if power is not None:
        try:
            watts = abs(power) / 1_000_000
            if math.isfinite(watts):
                return watts
        except OverflowError:
            pass
    voltage = _integer(battery / "voltage_now")
    current = _integer(battery / "current_now")
    if voltage is not None and voltage > 0 and current is not None:
        try:
            watts = voltage * abs(current) / 1_000_000_000_000
            if math.isfinite(watts):
                return watts
        except OverflowError:
            pass
    return None


def read_battery(root=POWER_SUPPLY) -> BatteryStatus:
    """Read the first internal battery in name order; do not combine packs.

    Absent packs and supplies with scope=Device (such as peripheral batteries)
    are skipped. Optional or unreadable readings stay unknown.
    """
    try:
        batteries = sorted(Path(root).iterdir())
    except OSError:
        return BatteryStatus()
    for battery in batteries:
        if (_text(battery / "type") != "Battery"
                or _text(battery / "scope") == "Device"
                or _integer(battery / "present") == 0):
            continue
        capacity = _integer(battery / "capacity")
        if capacity is not None and not 0 <= capacity <= 100:
            capacity = None
        status = _text(battery / "status")
        return BatteryStatus(capacity=capacity, watts=_watts(battery),
                             status=status if status in _STATUSES else "Unknown",
                             present=True)
    return BatteryStatus()


class BatteryMonitor:
    """Cache sysfs reads for a short monotonic interval, including failures."""

    def __init__(self, root=POWER_SUPPLY, interval=5.0):
        self.root = Path(root)
        self.interval = interval
        self._updated_at = None
        self._status = BatteryStatus()

    def snapshot(self, now=None) -> BatteryStatus:
        now = time.monotonic() if now is None else now
        if self._updated_at is None or not 0 <= now - self._updated_at < self.interval:
            self._status = read_battery(self.root)
            self._updated_at = now
        return self._status
