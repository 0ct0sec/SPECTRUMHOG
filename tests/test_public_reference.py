# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the two public guides without a browser, network or Git checkout."""
import re
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
GUIDES = [ROOT / "README.md", ROOT / "docs/operator-manual.md"]


class PublicGuideTests(unittest.TestCase):
    def test_local_links_and_anchors(self):
        # The guides use simple inline links and unique, plain-text headings.
        pages = {p: p.read_text(encoding="utf-8") for p in GUIDES}
        headings = {
            p: {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-")
                for h in re.findall(r"^#{1,6} (.+)$", text, re.M)}
            for p, text in pages.items()
        }
        for page, text in pages.items():
            for href in re.findall(r'\]\(([^)]+)\)|<img src="([^"]+)"', text):
                url = urlsplit(href[0] or href[1])
                if url.scheme:
                    continue
                with self.subTest(page=page.name, link=url.geturl()):
                    target = (page.parent / unquote(url.path)).resolve() if url.path else page
                    self.assertTrue(target.is_file(), target)
                    if url.fragment:
                        self.assertIn(unquote(url.fragment), headings[target])

    def test_manual_illustrations_are_linked_terminal_frames(self):
        manual = GUIDES[1]
        images = set(re.findall(r"!\[[^]]+\]\(([^)]+)\)", manual.read_text(encoding="utf-8")))
        self.assertTrue(images)
        self.assertEqual(images, {p.name for p in manual.parent.glob("warhog-*.png")})
        for name in images:
            with self.subTest(image=name):
                header = (manual.parent / name).read_bytes()[:24]
                self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(int.from_bytes(header[16:20], "big"), 1280)
                self.assertEqual(int.from_bytes(header[20:24], "big"), 720)
