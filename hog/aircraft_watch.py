# SPDX-License-Identifier: GPL-3.0-or-later
"""Local address watchlist. Never persist callsigns, positions or message history."""
import fcntl
import json
import os

from . import user_config
from .aircraft import valid_address


MAX_ADDRESSES = 1024


def _read(path):
    try:
        with path.open("rb") as source:
            data = source.read(32769)
    except FileNotFoundError:
        return frozenset()
    if len(data) > 32768:
        raise ValueError("Watchlist exceeds 32 KiB")
    try:
        addresses = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid watchlist JSON") from exc
    if (not isinstance(addresses, list) or len(addresses) > MAX_ADDRESSES
            or not all(valid_address(address) for address in addresses)):
        raise ValueError("Expected a list of up to %d addresses" % MAX_ADDRESSES)
    return frozenset(address.upper() for address in addresses)


class Watchlist:
    """Only interactive AIO sessions attach a file. Offline UI runs stay in memory."""

    def __init__(self, path=None):
        self.path = path
        self.addresses = frozenset()
        self.error = ""
        if path is not None:
            try:
                self.addresses = _read(path)
            except (OSError, ValueError) as exc:
                self.error = str(exc)

    @classmethod
    def load(cls):
        return cls(user_config.config_path("aircraft-watch.json"))

    def _save(self, updated):
        # Lock the directory across the comparison and atomic rename. The
        # file itself can be absent, and a rename would replace its inode.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Watchlist busy. Try again") from exc
            if _read(self.path) != self.addresses:
                raise ValueError("Watchlist changed on disk. Restart hog")
            user_config.write_json(self.path, sorted(updated))
        finally:
            os.close(directory)

    def toggle(self, address):
        """Publish first, then update the view. Protect unreadable or edited files."""
        if not valid_address(address):
            raise ValueError("Invalid aircraft address")
        address = address.upper()
        updated = self.addresses ^ {address}
        if len(updated) > MAX_ADDRESSES:
            raise ValueError("Watchlist full (%d addresses)" % MAX_ADDRESSES)
        if self.path is not None:
            self._save(updated)
        self.addresses = updated
        self.error = ""
        return address in updated
