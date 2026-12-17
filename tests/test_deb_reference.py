# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a tiny checkout offline. Never install anything on the test host."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(all(shutil.which(cmd) for cmd in ("bash", "git", "dpkg-deb", "sha256sum")),
                     "requires the Debian build tools")
class DebianBuildTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "test checkout"
        self.root.mkdir()
        self.builder = self.root / "tools/build_deb.sh"
        (self.root / "tools").mkdir()
        for name in ("build_deb.sh", "check_guides.py"):
            shutil.copy(ROOT / "tools" / name, self.root / "tools")
        shutil.copytree(ROOT / "packaging/debian", self.root / "packaging/debian")
        for name in ("NOTICE", "requirements.txt", "README.md", "docs/operator-manual.md", "hog/data/logo.png"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

        # Keep Git and package management independent of the caller's checkout.
        self.env = dict(HOME=folder.name, SOURCE_DATE_EPOCH="1700000000",
                        PATH=f"{self.root}/tools:{os.defpath}")
        for command, script in (("sudo", 'exec "$@"'),
                                ("apt-get", 'echo "$@" > apt-args\nexit "$APT_EXIT"')):
            path = self.root / "tools" / command
            path.write_text("#!/bin/sh\n" + script + "\n")
            path.chmod(0o755)
        for args in (("init", "-q"), ("add", ".")):
            subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True)
        self.called = self.root / "apt-args"

    def build(self, *args, apt_exit=0):
        return subprocess.run([self.builder, *args], cwd=self.root.parent,
                              env=dict(self.env, APT_EXIT=str(apt_exit)), text=True, capture_output=True)

    def test_build_only_then_install_uses_just_the_new_package(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.called.exists())
        dist = self.root / "dist"
        package, = dist.glob("*.deb")
        subprocess.run(["sha256sum", "--check", package.name + ".sha256"], cwd=dist, check=True,
                       capture_output=True)
        (dist / "spectrumhog_0.0.1-1_all.deb").touch()
        result = self.build("--install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.called.read_text().split(),
                         ["--no-remove", "install", "--reinstall", "./dist/" + package.name])
        self.assertIn("spectrumhog --demo", result.stdout)

    def test_bad_arguments_or_broken_guides_stop_before_apt(self):
        for args in (("--instal",), ("--install", "extra")):
            self.assertEqual(self.build(*args).returncode, 2)
        (self.root / "README.md").write_text("[Missing](not-in-the-package.md)")
        result = self.build("--install")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Broken guide link", result.stderr)
        self.assertFalse(self.called.exists())

    def test_desktop_uses_its_own_checkout_or_stops_if_the_path_is_missing(self):
        desktop = self.root / "Install.desktop"
        shutil.copy(ROOT / desktop.name, desktop)
        lines = desktop.read_text().splitlines()
        self.assertIn("Terminal=true", lines)
        command = shlex.split(next(line[5:] for line in lines if line.startswith("Exec=")))
        self.assertEqual(command.pop(), "%k")
        # File managers pass a filename, a file URI or the folder itself.
        for location in ([str(desktop)], [desktop.as_uri()], str(self.root).split(" "), []):
            with self.subTest(location=location):
                self.called.unlink(missing_ok=True)
                # With no location, even a checkout as the current directory
                # must not be enough to trigger a build.
                result = subprocess.run([*command, *location], cwd=self.root.parent if location else self.root, input="\n",
                                        capture_output=True, text=True, env=dict(self.env, APT_EXIT="0"))
                self.assertEqual(result.returncode, 0 if location else 1, result.stderr)
                self.assertEqual(self.called.exists(), bool(location))

    def test_apt_failure_is_returned_to_the_caller(self):
        result = self.build("--install", apt_exit=100)
        self.assertEqual(result.returncode, 100, result.stderr)
        self.assertNotIn("spectrumhog --demo", result.stdout)
