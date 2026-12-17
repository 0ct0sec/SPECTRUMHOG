# SPDX-License-Identifier: GPL-3.0-or-later
"""Read optional local tar1090-db labels for display only.

The upstream toJson.py format is JSON, often gzip-compressed despite the
.js extension. files.js lists address prefixes. Each block maps the remaining
digits to [registration, type, flags, description]. Never execute the files.
"""
import gzip
import json
from pathlib import Path
import zlib

from .aircraft import database_flags, valid_address
from .proto import clean_text


DEFAULT_DIR = Path("/usr/local/share/tar1090/git-db/db")
MAX_BLOCK = 2 * 1024 * 1024


def _read(path):
    try:
        with path.open("rb") as source:
            if source.peek(2).startswith(b"\x1f\x8b"):
                with gzip.GzipFile(fileobj=source) as stream:
                    data = stream.read(MAX_BLOCK + 1)
            else:
                data = source.read(MAX_BLOCK + 1)
        if len(data) <= MAX_BLOCK:
            return json.loads(data)
    except (OSError, EOFError, ValueError, RecursionError, zlib.error):
        pass  # A missing or damaged index must not interrupt reception.
    return None


class Directory:
    def __init__(self, path=DEFAULT_DIR):
        self.path = path
        files = _read(path / "files.js")
        self.prefixes = {p for p in files if isinstance(p, str)} if isinstance(files, list) else set()
        self._labels = {}

    def annotate(self, rows, *, flags_only=False):
        """Add labels to fresh display copies. A decoder identity always wins."""
        if not self.prefixes:
            return
        # Decode each required block once per batch. Retain only the few
        # addresses requested, including misses, never a whole database.
        if len(self._labels) > 10_000:
            self._labels.clear()
        pending = {}
        for row in rows:
            address = row["hex"]
            if address in self._labels:
                continue
            if not valid_address(address) or address.startswith("~"):
                continue
            if database_flags(row) is not None and (flags_only or any(row.get(k) for k in ("r", "t", "desc"))):
                continue
            prefix = next((address[:n] for n in range(5, 0, -1) if address[:n] in self.prefixes), None)
            self._labels[address] = None
            if prefix:
                pending.setdefault(prefix, []).append(address)
        for prefix, addresses in pending.items():
            block = _read(self.path / (prefix + ".js"))
            if not isinstance(block, dict):
                continue
            for address in addresses:
                entry = block.get(address[len(prefix):])
                if not isinstance(entry, list):
                    continue
                # tar1090-db uses a string in flag order, not a binary integer.
                flags = entry[2] if len(entry) > 2 else None
                military = (isinstance(flags, str) and len(flags) in (2, 4)
                            and flags.startswith("1") and set(flags) <= {"0", "1"})
                labels = {}
                for i, key in ((0, "r"), (1, "t"), (3, "desc")):
                    if i < len(entry) and isinstance(entry[i], str):
                        text = clean_text(entry[i], 80)
                        if text:
                            labels[key] = text
                self._labels[address] = (military, labels)
        for row in rows:
            match = self._labels.get(row["hex"])
            if not match:
                continue
            military, labels = match
            if military and database_flags(row) is None:
                row["_local_military"] = True
            if not flags_only and labels and not any(row.get(key) for key in ("r", "t", "desc")):
                row.update(labels, _local_db=True)
