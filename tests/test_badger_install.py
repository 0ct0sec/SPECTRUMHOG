# SPDX-License-Identifier: GPL-3.0-or-later
"""tools/badger_install.py against a stand-in for the badge's MicroPython prompt.

The stand-in speaks the raw REPL and runs the programs it is sent against a
file system held in memory, so the tool's transfers, checks and edits are
exercised end to end without a badge.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[1]
_SPEC = importlib.util.spec_from_file_location("badger_install", ROOT / "tools" / "badger_install.py")
tool = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(tool)


class _File:
    def __init__(self, files, path, mode):
        self.files, self.path, self.mode = files, path, mode
        if "w" in mode:
            files[path] = b""
        elif path not in files:
            raise OSError(2, "ENOENT")
        self.position = 0

    def write(self, data):
        self.files[self.path] += data if isinstance(data, bytes) else data.encode()

    def read(self, count=-1):
        data = self.files[self.path][self.position:]
        if count >= 0:
            data = data[:count]
        self.position += len(data)
        return data if "b" in self.mode else data.decode()

    def __iter__(self):
        return iter(self.files[self.path].decode().splitlines(True))

    def close(self):
        pass


class FakeBadgePort:
    """A serial port with MicroPython's raw REPL behind it."""

    def __init__(self, files=None):
        self.files = dict(files or {})
        self.incoming = b""
        self.outgoing = b""
        self.raw = False
        self.resets = 0
        self.interrupted = False
        self.drop_writes = False

    # the serial side
    def write(self, data):
        self.incoming += data
        self._process()

    def read(self, count=1):
        data, self.outgoing = self.outgoing[:count], self.outgoing[count:]
        return data

    def reset_input_buffer(self):
        self.outgoing = b""

    # the badge side
    def _process(self):
        while self.incoming:
            if not self.raw:
                if self.incoming.startswith(b"\r\x03\x03"):
                    self.interrupted, self.incoming = True, self.incoming[3:]
                elif self.incoming.startswith(b"\r\x01"):
                    self.raw, self.incoming = True, self.incoming[2:]
                    self.outgoing += b"raw REPL; CTRL-B to exit\r\n>"
                elif self.incoming.startswith(b"\x04"):
                    self.resets += 1
                    self.incoming = self.incoming[1:]
                else:
                    self.incoming = self.incoming[1:]
                continue
            if self.incoming.startswith(b"\r\x02"):
                self.raw, self.incoming = False, self.incoming[2:]
                continue
            if b"\x04" not in self.incoming:
                return
            code, self.incoming = self.incoming.split(b"\x04", 1)
            output, error = self._run(code.decode())
            self.outgoing += b"OK" + output.replace("\n", "\r\n").encode() + b"\x04" + error.encode() + b"\x04>"

    def _run(self, code):
        printed = io.StringIO()
        files = self.files
        port = self

        def fake_open(path, mode="r"):
            handle = _File(files, path, mode)
            if port.drop_writes and "w" in mode:
                handle.write = lambda data: None
            return handle

        def fake_import(name, *args):
            if name == "os":
                return types.SimpleNamespace(
                    remove=lambda path: files.pop(path) if path in files else (_ for _ in ()).throw(OSError(2)),
                    mkdir=lambda path: None,
                    statvfs=lambda path: (4096, 4096, 207, 120, 120, 0, 0, 0, 0, 255),
                    uname=lambda: types.SimpleNamespace(machine="Pimoroni Badger2040W 2MB with RP2040",
                                                        release="1.23.0", version="v0.0.5 on 2024-06-21"))
            return __import__(name, *args)

        scope = dict(self.__dict__.setdefault("scope", {}))
        scope["__builtins__"] = dict(vars(__import__("builtins")), open=fake_open, __import__=fake_import,
                                     print=lambda *parts, end="\n": printed.write(" ".join(map(str, parts)) + end))
        try:
            exec(code, scope)
        except Exception as exc:  # noqa: BLE001 - MicroPython reports it as a traceback's last line
            return printed.getvalue(), "Traceback (most recent call last):\r\n%s: %s\r\n" % (type(exc).__name__, exc)
        self.scope = {name: value for name, value in scope.items() if name != "__builtins__"}
        return printed.getvalue(), ""


def run(port, *arguments):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.object(tool.time, "sleep", lambda seconds: None):
        code = tool.main(list(arguments), port=port)
    return code, out.getvalue(), err.getvalue()


CONFIG = 'SSID = ""\nPSK = ""\nCOUNTRY = ""\n'


class InstallTests(unittest.TestCase):
    def test_the_app_and_icon_arrive_whole_and_the_badge_restarts(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode()})
        code, out, err = run(port)
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(port.interrupted)
        self.assertEqual(port.files[tool.APP_PATH], tool.APP.read_bytes())
        self.assertEqual(port.files[tool.ICON_PATH], tool.ICON.read_bytes())
        self.assertEqual(port.files["/WIFI_CONFIG.py"], CONFIG.encode())   # not asked to touch it
        self.assertIn("Installed /examples/spectrumhog.py", out)
        self.assertIn("no Wi-Fi network yet", out)
        self.assertEqual((port.raw, port.resets), (False, 1))              # left the prompt, restarted the badge
        self.assertNotIn("/state/launcher.json", port.files)

    def test_wifi_details_are_written_and_the_password_is_never_printed(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": (CONFIG + "# my note\nEXTRA = 1\n").encode()})
        with mock.patch.dict(os.environ, {"HOG_BADGE_PSK": 'p"a\\ss word'}):
            code, out, err = run(port, "--wifi", "home net", "--country", "pl", "--host", "192.168.50.96")
        self.assertEqual((code, err), (0, ""))
        scope = {}
        exec(port.files["/WIFI_CONFIG.py"].decode(), scope)                # the badge imports it as Python
        self.assertEqual((scope["SSID"], scope["PSK"], scope["COUNTRY"], scope["HOG_HOST"], scope["EXTRA"]),
                         ("home net", 'p"a\\ss word', "PL", "192.168.50.96", 1))
        self.assertIn("# my note", port.files["/WIFI_CONFIG.py"].decode())
        self.assertNotIn("ss word", out + err)
        self.assertIn("Wrote COUNTRY, HOG_HOST, PSK, SSID to WIFI_CONFIG.py.", out)
        self.assertNotIn("no Wi-Fi network", out)

    def test_the_password_is_asked_for_without_echo(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode()})
        environment = {name: value for name, value in os.environ.items() if name != "HOG_BADGE_PSK"}
        with mock.patch.dict(os.environ, environment, clear=True), \
                mock.patch.object(tool.getpass, "getpass", return_value="secret") as asked:
            code, out, err = run(port, "--wifi", "home")
        self.assertEqual(code, 0)
        asked.assert_called_once_with("Password for home: ")
        self.assertIn(b'PSK = "secret"', port.files["/WIFI_CONFIG.py"])
        self.assertIn("WIFI_CONFIG.py has no COUNTRY", out)

    def test_run_starts_the_app_as_the_launcher_would(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": b'SSID = "home"\nPSK = "x"\nCOUNTRY = "PL"\n',
                              "/state/launcher.json": b'{"page": 1, "running": "launcher"}'})
        code, out, err = run(port, "--run")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(port.files["/state/launcher.json"]), {"page": 1, "running": "/examples/spectrumhog"})
        self.assertEqual(port.resets, 1)
        self.assertIn("Starting the app", out)

    def test_info_reports_and_changes_no_file(self):
        files = {"/WIFI_CONFIG.py": b'SSID = "home"\nPSK = "hunter2"\nCOUNTRY = "PL"\n',
                 tool.APP_PATH: b'# old\nVERSION = "0.9.0"\n'}
        port = FakeBadgePort(files)
        code, out, err = run(port, "--info")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(port.files, files)
        self.assertIn("Pimoroni Badger2040W 2MB with RP2040 | 1.23.0", out)
        self.assertIn("Free space: 480 KB", out)
        self.assertIn("Wi-Fi:      home, password set, country PL", out)
        self.assertIn("App:        0.9.0 (differs from this checkout's", out)
        self.assertIn("hog:        found by broadcast", out)
        self.assertNotIn("hunter2", out)
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode(), tool.APP_PATH: tool.APP.read_bytes()})
        code, out, err = run(port, "--info")
        self.assertIn("Wi-Fi:      not set", out)
        self.assertRegex(out, r"App:        \d+\.\d+\.\d+\n")

    def test_remove_deletes_the_app(self):
        port = FakeBadgePort({tool.APP_PATH: b"x", tool.ICON_PATH: b"y", "/examples/clock.py": b"z"})
        code, out, err = run(port, "--remove")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(port.files), ["/examples/clock.py"])
        self.assertEqual(run(FakeBadgePort(), "--remove")[0], 0)           # nothing there: nothing to do

    def test_a_file_that_arrived_damaged_is_an_error(self):
        port = FakeBadgePort()
        port.drop_writes = True
        code, out, err = run(port)
        self.assertEqual(code, 1)
        self.assertIn("differs from what was sent", err)
        self.assertEqual(port.resets, 1)                                   # the badge is still put back

    def test_a_badge_that_does_not_answer_is_an_error_not_a_hang(self):
        port = FakeBadgePort()
        port._process = lambda: None
        with mock.patch.object(tool.time, "monotonic", side_effect=iter(range(0, 10_000, 3))):
            code, out, err = run(port)
        self.assertEqual(code, 1)
        self.assertIn("the badge did not answer", err)

    def test_an_error_on_the_badge_is_named(self):
        port = FakeBadgePort()
        repl = tool.Repl(port)
        repl.enter()
        with self.assertRaises(tool.BadgeError) as raised:
            repl.run("open('/nowhere/file')")
        self.assertIn("ENOENT", str(raised.exception))
        self.assertEqual(repl.run("print(6*7)"), "42\r\n")

    def test_options_that_make_no_sense_are_refused(self):
        for arguments in (("--country", "Poland"), ("--remove", "--run"), ("--remove", "--wifi", "x")):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                tool.main(list(arguments), port=FakeBadgePort())

    def test_config_lines_are_replaced_in_place_or_added(self):
        text = tool.set_config('SSID = "old"  # home\n  PSK="x"\nCOUNTRY = ""\n', {"SSID": "new", "HOG_PORT": 47873})
        self.assertEqual(text, 'SSID = "new"\nPSK="x"\nCOUNTRY = ""\nHOG_PORT = 47873\n'.replace('PSK="x"', '  PSK="x"'))
        self.assertEqual(tool.config_value(text, "SSID"), "new")
        self.assertEqual(tool.config_value(text, "COUNTRY"), "")
        self.assertEqual(tool.config_value(text, "MISSING"), "")

    def test_the_installed_files_are_what_the_checkout_holds(self):
        self.assertTrue(tool.APP.read_bytes().startswith(b"# SPDX-License-Identifier: GPL-3.0-or-later"))
        self.assertEqual(tool.ICON.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertLess(tool.APP.stat().st_size, 64 * 1024)                # the badge has 848 KB for everything
        self.assertEqual(len(hashlib.sha256(tool.APP.read_bytes()).hexdigest()), 64)


if __name__ == "__main__":
    unittest.main()
