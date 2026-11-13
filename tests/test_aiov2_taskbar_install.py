# SPDX-License-Identifier: GPL-3.0-or-later
"""Install desktop integration in temporary homes without touching a session."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import install_aiov2_taskbar as installer


class JsoncTests(unittest.TestCase):
    def test_comments_trailing_commas_and_string_literals_survive(self):
        source = '''// desktop preferences
{
  "modules-right": ["tray", "battery",], // retain this note
  "custom/example": {"exec": "printf 'https://example.test/a/*x*/[,]}'",},
  "height": 50 /* retain too */,
}
'''
        updated = installer.update_config(source, Path("/home/a b/.local/bin/aiov2-power"))
        config = json.loads(installer.clean_jsonc(updated))
        self.assertEqual(config["modules-right"], ["tray", installer.MODULE, "battery"])
        self.assertEqual(config["custom/example"]["exec"], "printf 'https://example.test/a/*x*/[,]}'")
        self.assertIn('"custom/example": {"exec": "printf \'https://example.test/a/*x*/[,]}\'",},', updated)
        self.assertIn("// retain this note", updated)
        self.assertIn('"height": 50 /* retain too */,', updated)
        self.assertEqual(config[installer.MODULE]["on-click"], "'/home/a b/.local/bin/aiov2-power' --menu")

    def test_trailing_comma_after_comment_is_not_duplicated(self):
        source = '{"modules-right": [] /* comma follows */, /* final note */}'
        updated = installer.update_config(source, Path("/bin/aio"))
        self.assertIn("/* comma follows */, /* final note */", updated)
        self.assertEqual(json.loads(installer.clean_jsonc(updated))["modules-right"], [installer.MODULE])

    def test_repeat_install_is_byte_stable_and_prefers_evening_light(self):
        source = json.dumps({"modules-right": ["battery", "custom/evening-light", "clock"]})
        first = installer.update_config(source, Path("/bin/aio"))
        self.assertEqual(installer.update_config(first, Path("/bin/aio")), first)
        self.assertEqual(json.loads(first)["modules-right"],
                         ["battery", installer.MODULE, "custom/evening-light", "clock"])

    def test_bad_configs_fail_clearly(self):
        for source in ('{"modules-right": [] /*', '{"modules-right": "tray"}',
                       '[]', '{"modules-right": [], "modules-right": []}', '{broken}'):
            with self.subTest(source=source), self.assertRaises(ValueError):
                installer.update_config(source, Path("/bin/aio"))

    def test_css_preserves_user_styles_and_updates_one_managed_block(self):
        existing = "/* personal style */\n#clock { color: white; }\n"
        first = installer.update_css(existing)
        self.assertTrue(first.startswith(existing))
        self.assertEqual(installer.update_css(first), first)
        old = first.replace("font-size: 16px;", "font-size: 14px;") + "\n#battery { opacity: 0.9; }"
        refreshed = installer.update_css(old)
        self.assertEqual(refreshed.count(installer.CSS_START), 1)
        self.assertIn("font-size: 16px;", refreshed)
        self.assertTrue(refreshed.endswith("#battery { opacity: 0.9; }"))
        with self.assertRaises(ValueError):
            installer.update_css(existing + installer.CSS_START)


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.home = self.root / "home with spaces"
        self.source = self.root / "source"
        self.config = self.home / ".config/waybar/config.jsonc"
        self.style = self.home / ".config/waybar/style.css"
        self.config.parent.mkdir(parents=True)
        self.original_config = '{"modules-right": ["tray", "battery"], "height": 50}\n'
        self.config.write_text(self.original_config)
        self.style.write_text("#clock { color: white; }\n")
        for relative, text in (("tools/aiov2_power.py", "print('menu')\n"),
                               ("hog/__init__.py", ""), ("hog/aio_power.py", "RAILS = ()\n")):
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def test_install_copies_app_backups_existing_files_and_is_idempotent(self):
        with patch.object(installer.subprocess, "run") as run:
            backup = installer.install(self.home, self.source)
            run.assert_called_once_with(["systemctl", "--user", "reload", "waybar.service"],
                                        check=True, timeout=15)
        self.assertEqual((backup / ".config/waybar/config.jsonc").read_text(), self.original_config)
        self.assertEqual((backup / ".config/waybar/style.css").read_text(), "#clock { color: white; }\n")
        self.assertEqual((self.home / ".local/share/aiov2-power/hog/aio_power.py").read_text(), "RAILS = ()\n")
        launcher = self.home / ".local/bin/aiov2-power"
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
        self.assertIn("/usr/bin/python3 '", launcher.read_text())
        self.assertIn(' "$@"', launcher.read_text())
        desktop = (self.home / ".local/share/applications/aiov2-power.desktop").read_text()
        self.assertIn(f'Exec="{launcher}" --menu', desktop)
        first_config = self.config.read_text()
        self.assertIsNone(installer.install(self.home, self.source, reload=False))
        self.assertEqual(self.config.read_text(), first_config)

    def test_symlinked_waybar_files_are_updated_through_their_links(self):
        # A dotfiles repository links the Waybar config and style into place.
        # Replacing the links with plain files would silently detach them.
        dots = self.root / "dots"
        dots.mkdir()
        for path in (self.config, self.style):
            path.rename(dots / path.name)
            path.symlink_to(Path("../../../dots") / path.name)
        self.assertEqual(self.config.read_text(), self.original_config)
        backup = installer.install(self.home, self.source, reload=False)
        self.assertEqual((backup / ".config/waybar/config.jsonc").read_text(), self.original_config)
        for path in (self.config, self.style):
            self.assertTrue(path.is_symlink())
            self.assertEqual(path.read_bytes(), (dots / path.name).read_bytes())
        self.assertIn("aiov2", (dots / "config.jsonc").read_text())
        self.assertIn(installer.CSS_START, (dots / "style.css").read_text())
        self.assertIsNone(installer.install(self.home, self.source, reload=False))
        # A failed write restores the linked content, not a plain file.
        original_write = installer.atomic_write

        def fail_at_style(path, content, mode):
            if path == self.style:
                raise OSError("write failed")
            original_write(path, content, mode)

        (dots / "config.jsonc").write_text(self.original_config)
        (dots / "style.css").write_text("#clock { color: white; }\n")
        with patch.object(installer, "atomic_write", side_effect=fail_at_style):
            with self.assertRaisesRegex(OSError, "write failed"):
                installer.install(self.home, self.source, reload=False)
        self.assertTrue(self.config.is_symlink() and self.style.is_symlink())
        self.assertEqual((dots / "config.jsonc").read_text(), self.original_config)
        self.assertEqual((dots / "style.css").read_text(), "#clock { color: white; }\n")

    def test_invalid_or_missing_config_leaves_home_untouched(self):
        for invalid in ("broken", None):
            with self.subTest(invalid=invalid):
                if invalid is None:
                    self.config.unlink()
                else:
                    self.config.write_text(invalid)
                with self.assertRaises((OSError, ValueError)):
                    installer.install(self.home, self.source, reload=False)
                self.assertFalse((self.home / ".local").exists())

    def test_invalid_style_markers_and_missing_sources_preflight_before_writes(self):
        self.style.write_text(installer.CSS_START)
        with self.assertRaises(ValueError):
            installer.install(self.home, self.source, reload=False)
        self.assertFalse((self.home / ".local").exists())
        self.style.write_text("#clock {}")
        (self.source / "hog/aio_power.py").unlink()
        with self.assertRaises(OSError):
            installer.install(self.home, self.source, reload=False)
        self.assertFalse((self.home / ".local").exists())

    def test_write_failure_rolls_back_previous_files(self):
        original_write = installer.atomic_write

        def fail_at_style(path, content, mode):
            if path == self.style:
                raise OSError("write failed")
            original_write(path, content, mode)

        with patch.object(installer, "atomic_write", side_effect=fail_at_style), \
                patch.object(installer.subprocess, "run") as reload:
            with self.assertRaisesRegex(OSError, "write failed"):
                installer.install(self.home, self.source)
            reload.assert_not_called()
        self.assertEqual(self.config.read_text(), self.original_config)
        self.assertEqual(self.style.read_text(), "#clock { color: white; }\n")
        self.assertFalse((self.home / ".local/bin/aiov2-power").exists())

    def test_updated_application_is_backed_up_too(self):
        installer.install(self.home, self.source, reload=False)
        (self.source / "tools/aiov2_power.py").write_text("print('new menu')\n")
        backup = installer.install(self.home, self.source, reload=False)
        self.assertEqual((backup / ".local/share/aiov2-power/aiov2_power.py").read_text(), "print('menu')\n")

    def test_existing_desktop_opener_detaches_menu_but_keeps_status_direct(self):
        opener = self.home / ".local/bin/uconsole-open"
        opener.parent.mkdir(parents=True)
        opener.write_text('#!/bin/sh\nexec "$@"\n')
        opener.chmod(0o755)
        installer.install(self.home, self.source, reload=False)
        module = json.loads(self.config.read_text())[installer.MODULE]
        launcher = self.home / ".local/bin/aiov2-power"
        self.assertEqual(module["on-click"], f"'{opener}' '{launcher}' --menu")
        self.assertEqual(module["exec"], f"'{launcher}' --waybar")

    def test_nonexecutable_opener_uses_direct_menu_fallback(self):
        opener = self.home / ".local/bin/uconsole-open"
        opener.parent.mkdir(parents=True)
        opener.write_text("disabled wrapper\n")
        opener.chmod(0o644)
        installer.install(self.home, self.source, reload=False)
        module = json.loads(self.config.read_text())[installer.MODULE]
        launcher = self.home / ".local/bin/aiov2-power"
        self.assertEqual(module["on-click"], f"'{launcher}' --menu")

    def test_a_failed_waybar_reload_reports_the_installed_files(self):
        def run(command, **_kwargs):
            if command[:3] == ["systemctl", "--user", "reload"]:
                raise subprocess.CalledProcessError(1, command)
            return subprocess.CompletedProcess(command, 0)

        real_is_file = Path.is_file

        def is_file(path):
            return True if path == Path("/usr/local/bin/aiov2_ctl") else real_is_file(path)

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(installer.subprocess, "run", side_effect=run), \
                patch.object(installer.shutil, "which", return_value="/usr/bin/pinctrl"), \
                patch.object(Path, "is_file", is_file), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                installer.main(["--home", str(self.home)])
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("Installed AIO v2 power controls.", stdout.getvalue())
        self.assertIn("Previous files:", stdout.getvalue())
        self.assertIn("Waybar did not reload", stderr.getvalue())
        self.assertNotIn("AIO taskbar installation", stderr.getvalue())
        self.assertIn("aiov2", self.config.read_text())


if __name__ == "__main__":
    unittest.main()
