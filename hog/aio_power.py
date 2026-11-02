# SPDX-License-Identifier: GPL-3.0-or-later
"""AIO v2 desktop power controls, independent of the spectrum receiver.

GPIO levels are observations, not evidence that a device is usable. Only an
explicit control action writes hardware; status checks never change rails.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


RAILS = ("SDR", "GPS", "LORA", "USB")
RADIO_RAILS = RAILS[:3]
PINS = {"SDR": 7, "GPS": 27, "LORA": 16, "USB": 23}
LABELS = {"SDR": "SDR", "GPS": "GPS", "LORA": "LoRa", "USB": "Internal USB"}
HELPER = "/usr/local/bin/aiov2_ctl"
PINCTRL = "/usr/bin/pinctrl"
READ_TIMEOUT = 3
WRITE_TIMEOUT = 15


class PowerError(RuntimeError):
    """A failed control action that can be displayed directly to the user."""


class Controller:
    def __init__(self, state_dir=None):
        if state_dir is None:
            base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
            state_dir = base / "aiov2-power"
        self.state_dir = Path(state_dir)
        self.snapshot_path = self.state_dir / "snapshot.json"

    def read_status(self) -> dict[str, bool | None]:
        """Return measured rail states; unreadable and undriven pins are unknown."""
        states = dict.fromkeys(RAILS)
        try:
            result = subprocess.run(
                [PINCTRL, "get", ",".join(str(PINS[name]) for name in RAILS)],
                capture_output=True, text=True, timeout=READ_TIMEOUT, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return states
        if result.returncode:
            return states
        by_pin = {pin: name for name, pin in PINS.items()}
        seen = set()
        for line in result.stdout.splitlines():
            match = re.match(r"^\s*(\d+):([^|]*)\|\s*(hi|lo|--)(?:\s|$)", line)
            if not match:
                continue
            pin = int(match[1])
            name = by_pin.get(pin)
            if name is None:
                continue
            # Conflicting/duplicate observations must not become a false certainty.
            if pin in seen:
                states[name] = None
                continue
            seen.add(pin)
            # Input pull-ups and alternate functions can also read high/low;
            # only GPIO output mode provides a controlled power-rail state.
            if "op" in match[2].split():
                states[name] = {"hi": True, "lo": False, "--": None}[match[3]]
        return states

    @contextmanager
    def _mutation(self):
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock = (self.state_dir / "operation.lock").open("a")
        except OSError as exc:
            raise PowerError("Cannot open the AIO power settings: %s" % exc) from exc
        with lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise PowerError("Another AIO power change is in progress. Try again shortly.") from exc
            except OSError as exc:
                raise PowerError("Cannot lock the AIO power controls: %s" % exc) from exc
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    @staticmethod
    def _validate(name, enabled):
        if type(name) is not str or name not in RAILS:
            raise PowerError("Choose an AIO rail: SDR, GPS, LoRa or internal USB.")
        if type(enabled) is not bool:
            raise PowerError("The requested power state must be on or off.")

    def _set_rail(self, name, enabled):
        target = "on" if enabled else "off"
        try:
            result = subprocess.run(
                ["/usr/bin/python3", HELPER, name, target],
                capture_output=True, text=True, timeout=WRITE_TIMEOUT, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise PowerError("%s power change timed out. Refresh its state before trying again."
                             % LABELS[name]) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise PowerError("Cannot change %s power: %s" % (LABELS[name], exc)) from exc
        if result.returncode:
            detail = (result.stderr or result.stdout).strip().splitlines()
            raise PowerError("Cannot turn %s %s%s" % (
                LABELS[name], target, ": " + detail[-1][:240] if detail else "."))
        states = self.read_status()
        if states[name] is not enabled:
            actual = "unknown" if states[name] is None else "on" if states[name] else "off"
            raise PowerError("%s did not confirm %s (reported %s)." % (LABELS[name], target, actual))
        return states

    def set_rail(self, name, enabled) -> dict[str, bool | None]:
        self._validate(name, enabled)
        with self._mutation():
            return self._set_rail(name, enabled)

    def _load_snapshot(self):
        try:
            with self.snapshot_path.open() as stream:
                snapshot = json.load(stream)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise PowerError("Cannot read the saved radio states: %s" % exc) from exc
        if (type(snapshot) is not dict or type(snapshot.get("version")) is not int
                or snapshot["version"] != 1 or type(snapshot.get("rails")) is not dict
                or set(snapshot["rails"]) != set(RADIO_RAILS)
                or any(type(value) is not bool for value in snapshot["rails"].values())):
            raise PowerError("The saved radio states are invalid; they have been kept for recovery.")
        return snapshot["rails"]

    def _sync_directory(self):
        fd = os.open(self.state_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _save_snapshot(self, states):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.state_dir,
                                             prefix="snapshot-", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({"version": 1, "rails": {name: states[name] for name in RADIO_RAILS}}, stream)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.snapshot_path)
            self._sync_directory()
        except OSError as exc:
            raise PowerError("Cannot save the current radio states. No rails were changed: %s" % exc) from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def can_restore(self) -> bool:
        try:
            return self._load_snapshot() is not None
        except PowerError:
            return False

    def save_energy(self) -> dict[str, bool | None]:
        """Save original radio states once, then turn off the three radio rails."""
        with self._mutation():
            saved = self._load_snapshot()
            states = self.read_status()
            if any(states[name] is None for name in RADIO_RAILS):
                raise PowerError("Cannot read all radio states. No rails were changed.")
            if saved is None:
                self._save_snapshot(states)
            for name in RADIO_RAILS:
                if states[name] is not False:
                    states = self._set_rail(name, False)
            states = self.read_status()
            if any(states[name] is not False for name in RADIO_RAILS):
                raise PowerError("The radios did not all stay off. The saved states are kept; refresh and try again.")
            return states

    def restore(self) -> dict[str, bool | None]:
        """Restore the original radio states; keep the snapshot until all succeed."""
        with self._mutation():
            saved = self._load_snapshot()
            if saved is None:
                raise PowerError("There are no saved radio states to restore.")
            states = self.read_status()
            for name in RADIO_RAILS:
                if states[name] is not saved[name]:
                    states = self._set_rail(name, saved[name])
            # A later change could affect an earlier rail; check the complete result.
            states = self.read_status()
            if any(states[name] is not saved[name] for name in RADIO_RAILS):
                raise PowerError("The radio states could not all be restored. The saved states are kept; try again.")
            try:
                self.snapshot_path.unlink()
                self._sync_directory()
            except OSError as exc:
                raise PowerError("Radios restored, but the saved states could not be cleared: %s" % exc) from exc
            return states


def waybar_status(states, error=None):
    """Format a Waybar custom-module record without treating unknown as off."""
    unknown = any(type(states.get(name)) is not bool for name in RAILS)
    enabled = sum(states.get(name) is True for name in RAILS)
    saving = all(states.get(name) is False for name in RADIO_RAILS)
    lines = ["AIO v2 power"]
    for name in RAILS:
        value = states.get(name)
        state = "On" if value is True else "Off" if value is False else "Unknown"
        lines.append("%s: %s" % (LABELS[name], state))
    if error:
        lines.extend(("", str(error)))
    elif unknown:
        lines.extend(("", "Could not read every rail state."))
    lines.extend(("", "Click to manage power"))
    return {
        "text": "AIO ?" if unknown else "AIO %d" % enabled,
        "tooltip": "\n".join(lines),
        "class": "error" if unknown or error else "saving" if saving else "active",
        "alt": "unknown" if unknown else "%d rails on" % enabled,
    }
