# SPDX-License-Identifier: GPL-3.0-or-later
"""Read optional local tar1090-db labels for search and details only.

The upstream toJson.py format is JSON, often gzip-compressed despite the
.js extension. files.js lists address prefixes. Each block maps the remaining
digits to [registration, type, flags, description]. Never execute the files.
"""
import gzip
import json
from pathlib import Path
import zlib

from .aircraft import valid_address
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

    def annotate(self, rows):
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
            if (not valid_address(address) or address.startswith("~")
                    or any(row.get(key) for key in ("r", "t", "desc"))):
                continue
            if address not in self._labels:
                prefix = next((address[:n] for n in range(5, 0, -1) if address[:n] in self.prefixes), None)
                self._labels[address] = {}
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
                for i, key in ((0, "r"), (1, "t"), (3, "desc")):
                    if i < len(entry) and isinstance(entry[i], str):
                        text = clean_text(entry[i], 80)
                        if text:
                            self._labels[address][key] = text
        for row in rows:
            labels = self._labels.get(row["hex"])
            if labels and not any(row.get(key) for key in ("r", "t", "desc")):
                row.update(labels, _local_db=True)
