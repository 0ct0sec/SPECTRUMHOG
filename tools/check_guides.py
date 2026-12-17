#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check local links in the checkout or a staged Debian documentation tree."""
import argparse
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit


def broken_links(root):
    root = root.resolve()
    guides = [root / "README.md", root / "docs/operator-manual.md", *sorted((root / "wiki").glob("*.md"))]
    pages = {p: p.read_text(encoding="utf-8") for p in guides}
    # The guides use inline links and unique, plain-text headings.
    headings = {
        p: {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-")
            for h in re.findall(r"^#{1,6} (.+)$", text, re.M)}
        for p, text in pages.items()
    }
    for page, text in pages.items():
        for link, image in re.findall(r'\]\(([^)]+)\)|<img\b[^>]*\bsrc="([^"]+)"', text):
            url = urlsplit(link or image)
            if url.scheme or url.netloc:
                continue
            target = (page.parent / unquote(url.path)).resolve() if url.path else page
            if not target.is_file() or (url.fragment and unquote(url.fragment) not in headings.get(target, ())):
                yield f"{page.relative_to(root)} -> {url.geturl()}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", default=Path(__file__).resolve().parents[1])
    try:
        errors = list(broken_links(parser.parse_args().root))
    except OSError as exc:
        parser.error(str(exc))
    for error in errors:
        print(f"Broken guide link: {error}", file=sys.stderr)
    sys.exit(bool(errors))
