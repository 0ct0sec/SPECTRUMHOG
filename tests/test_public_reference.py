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
        self.assertRegex(version, rf"^{re.escape(VERSION)}(?:\+git\d{{8}})?-\d+$")
        changelog = (ROOT / "packaging/debian/changelog").read_text(encoding="utf-8")
        self.assertTrue(changelog.startswith(f"spectrumhog ({version}) "))
        man_page = (ROOT / "packaging/debian/spectrumhog.1").read_text(encoding="utf-8")
        self.assertIn(f'"SPECTRUMHOG {VERSION}"', man_page.splitlines()[0])
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        manual = (ROOT / "docs/operator-manual.md").read_text(encoding="utf-8")
        self.assertIn(f"dpkg-source -x spectrumhog_{version}.dsc source &&", manual)
        for guide in (readme, manual):
            self.assertIn("./tools/build_deb.sh --install\n", guide)
            self.assertIn(version, guide)
        local = f"spectrumhog_{version}_all.deb"
        self.assertIn(f"sha256sum -c {local}.sha256 &&\n    sudo apt install ./{local}\n", manual)

    def test_published_install_checks_the_named_binary_in_both_guides(self):
        # A local Debian revision can be newer than the published download.
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        manual = (ROOT / "docs/operator-manual.md").read_text(encoding="utf-8")
        release = re.search(r"/releases/tag/v([\d.]+)\)", readme)
        self.assertIsNotNone(release, "link to the release that supplies the downloaded package")
        self.assertIn(f"/releases/tag/v{release[1]})", manual)
        revision = re.search(r"Published release · ([\d.]+-\d+)\b", readme)
        self.assertIsNotNone(revision)
        published = revision[1]
        self.assertEqual(published.split("-")[0], release[1])
        base = f"https://github.com/0ct0sec/SPECTRUMHOG/releases/download/v{release[1]}"
        deb = f"spectrumhog_{published}_all.deb"
        self.assertIn(f"]({base}/{deb})", readme)
        check = """awk -v file="$deb" '$2 == file' SHA256SUMS | sha256sum -c - &&"""
        self.assertIn(f"""  base={base}
  deb={deb}
  curl -fsSL --proto '=https' -o "$deb" "$base/$deb" &&
  curl -fsSL --proto '=https' -o SHA256SUMS "$base/SHA256SUMS" &&
  {check}
  sudo apt install "./$deb"
""", readme)
        self.assertIn(f'deb={deb}\n{check}\n    sudo apt install "./$deb"\n', manual)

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
                with (manual.parent / name).open("rb") as png:
                    header = png.read(24)
                self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(header[12:16], b"IHDR")
                self.assertEqual(int.from_bytes(header[16:20], "big"), 2560)
                self.assertEqual(int.from_bytes(header[20:24], "big"), 1440)

    def test_terminal_screenshots_get_their_own_line_and_open_full_size(self):
        guides = [ROOT / "README.md", ROOT / "docs/operator-manual.md", *ROOT.glob("wiki/*.md")]
        for guide in guides:
            for line in guide.read_text(encoding="utf-8").splitlines():
                if "![" in line and "warhog-" in line:
                    with self.subTest(guide=guide.name, line=line):
                        self.assertRegex(line, r"^\[!\[[^]]+\]\(([^()]*warhog-[\w-]+\.png)\)\]\(\1\?raw=true\)$")
