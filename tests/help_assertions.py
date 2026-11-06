# SPDX-License-Identifier: GPL-3.0-or-later
"""Inspect help without dropping styled text or reading columns out of order."""
from hog import helptext


def rendered_segments(row):
    parts = [part[0] for part in row] if isinstance(row, list) else [row[0] if isinstance(row, tuple) else row]
    return [part.strip() for part in parts if part.strip()]


def logical_text(lines):
    if lines and all(isinstance(row, list) for row in lines):
        # Columns are read top-to-bottom, then left-to-right. The middle
        # segment is spacing, not prose.
        lines = [row[column] for column in (0, 2) for row in lines]
    return " ".join(helptext.plain(lines).split())
