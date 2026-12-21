# SPDX-License-Identifier: GPL-3.0-or-later
"""Resolve per-user settings paths and save JSON files atomically."""
import json
import os
from pathlib import Path
import tempfile


def config_path(filename: str) -> Path:
    """Use the default config directory if XDG_CONFIG_HOME is unset or relative."""
    base = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not base.is_absolute():
        base = Path.home() / ".config"
    return base / "spectrumhog" / filename


def write_json(path, fields, *, replace=True):
    """Publish a complete, owner-only file. Exclusive creation elects one pairing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    partial = Path(handle.name)
    try:
        with handle:
            json.dump(fields, handle, indent=2)
            handle.write("\n")
        if replace:
            os.replace(partial, path)
        else:
            os.link(partial, path)
    finally:
        partial.unlink(missing_ok=True)
