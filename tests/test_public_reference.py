# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the public guides without a browser, network or Git checkout."""
import re
import tempfile
import unittest
from pathlib import Path

from tools.check_guides import broken_links

ROOT = Path(__file__).resolve().parents[1]


class PublicGuideTests(unittest.TestCase):
    def test_debian_install_commands_match_package_and_app(self):
        from hog import VERSION

        control = (ROOT / "packaging/debian/control").read_text(encoding="utf-8")
        version = re.search(r"^Version: (\S+)$", control, re.M).group(1)
        self.assertEqual(version.split("-")[0], VERSION)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        # A local Debian revision can be newer than the published download.
        release = re.search(r"/releases/tag/v([\d.]+)\)", readme)
        self.assertIsNotNone(release, "link to the release that supplies the downloaded package")
        download = re.search(r"sha256sum -c SHA256SUMS &&\s+sudo apt install "
                             r"\./spectrumhog_([\d.]+)-\d+_all\.deb\n", readme)
        self.assertIsNotNone(download, "check the downloaded package before installing it")
        self.assertEqual(download.group(1), release.group(1))
        self.assertIn(f"./tools/build_deb.sh &&\n    sudo apt install ./dist/spectrumhog_{version}_all.deb\n", readme)

    def test_local_links_and_anchors(self):
        self.assertEqual(list(broken_links(ROOT)), [])

    def test_staged_guides_report_missing_images_pages_and_headings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "docs").mkdir()
            (root / "README.md").write_text('<img width="156" src="docs/logo.svg">\n[Guide](wiki/Home.md)')
            (root / "docs/operator-manual.md").write_text("[Start](../README.md#quick-start)")
            self.assertEqual(list(broken_links(root)), [
                "README.md -> docs/logo.svg", "README.md -> wiki/Home.md",
                "docs/operator-manual.md -> ../README.md#quick-start",
            ])

    def test_manual_illustrations_are_linked_terminal_frames(self):
        manual = ROOT / "docs/operator-manual.md"
        images = set(re.findall(r"!\[[^]]+\]\(([^)]+)\)", manual.read_text(encoding="utf-8")))
        self.assertTrue(images)
        self.assertEqual(images, {p.name for p in manual.parent.glob("warhog-*.png")})
        for name in images:
            with self.subTest(image=name):
                header = (manual.parent / name).read_bytes()[:24]
                self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(int.from_bytes(header[16:20], "big"), 1280)
                self.assertEqual(int.from_bytes(header[20:24], "big"), 720)
