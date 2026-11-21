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
import stat
import tempfile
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
                    rename=lambda source, dest: files.__setitem__(dest, files.pop(source)),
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
    def setUp(self):
        # hog's network file is the user's own: the tests keep theirs in a directory of their own.
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        patch = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": home.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.network_file = Path(home.name) / "spectrumhog" / "badge-network.json"

    @staticmethod
    def config(port):
        scope = {}
        exec(port.files["/WIFI_CONFIG.py"].decode(), scope)                # the badge imports it as Python
        return scope

    def test_the_app_and_icon_arrive_whole_and_the_badge_restarts(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode()})
        code, out, err = run(port)
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(port.interrupted)
        self.assertEqual(port.files[tool.APP_PATH], tool.APP.read_bytes())
        self.assertEqual(port.files[tool.ICON_PATH], tool.ICON.read_bytes())
        self.assertIn("Installed /examples/spectrumhog.py", out)
        self.assertEqual((port.raw, port.resets), (False, 1))              # left the prompt, restarted the badge
        self.assertNotIn("/state/launcher.json", port.files)

    def test_installing_pairs_the_badge_with_hogs_own_network(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode()})
        code, out, err = run(port)
        self.assertEqual((code, err), (0, ""))
        network = tool.badge_net.load()                                    # made by the first install, and kept
        self.assertRegex(network.ssid, r"\Ahog-[0-9a-f]{4}\Z")
        self.assertEqual(len(network.psk), 20)
        self.assertEqual(stat.S_IMODE(self.network_file.stat().st_mode), 0o600)
        config = self.config(port)
        self.assertEqual((config["HOG_NET"], config["HOG_NET_PSK"], config["HOG_NET_IP"], config["HOG_NET_HOST"],
                          config["HOG_NET_MASK"]),
                         (network.ssid, network.psk, "10.72.79.2", "10.72.79.1", "255.255.255.0"))
        self.assertEqual((config["SSID"], config["PSK"]), ("", ""))        # no network of anyone else's is needed
        self.assertIn("Paired the badge with hog's own network %s, made now: the badge is 10.72.79.2, "
                      "hog is 10.72.79.1." % network.ssid, out)
        self.assertNotIn(network.psk, out + err)
        self.assertNotIn("COUNTRY", out.replace("HOG_NET", ""))            # ... and so no country for one
        written = port.files["/WIFI_CONFIG.py"]
        code, out, err = run(port)
        self.assertEqual((code, port.files["/WIFI_CONFIG.py"]), (0, written))
        self.assertNotIn("Wrote", out)                                     # paired already: the file is left alone
        self.assertIn("The badge is paired with hog's own network %s: " % network.ssid, out)
        self.assertEqual(tool.badge_net.load(), network)

    def test_a_new_network_replaces_the_old_one_on_both_sides(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode()})
        run(port)
        first = tool.badge_net.load()
        code, out, err = run(port, "--new-network")
        second = tool.badge_net.load()
        self.assertEqual(code, 0)
        self.assertNotEqual(first.psk, second.psk)
        self.assertEqual(self.config(port)["HOG_NET_PSK"], second.psk)
        self.assertIn("Paired the badge with hog's own network %s, made now" % second.ssid, out)
        self.assertNotIn(second.psk, out + err)

    def test_a_network_file_that_cannot_be_read_stops_the_install(self):
        self.network_file.parent.mkdir(parents=True)
        self.network_file.write_text('{"ssid": "hog-1a2b", "psk": "short"}')
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode()})
        code, out, err = run(port)
        self.assertEqual(code, 1)
        self.assertIn("badge-network.json: psk must be 8 to 63 printable ASCII characters", err)
        self.assertEqual(port.files, {"/WIFI_CONFIG.py": CONFIG.encode()})  # nothing on the badge was changed
        self.assertEqual(port.resets, 1)                                   # and it runs again

    def test_the_shared_network_can_be_taken_off_again(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": b'SSID = "home"\nPSK = "hunter2"\nCOUNTRY = "PL"\n'})
        code, out, err = run(port, "--forget-wifi")
        self.assertEqual((code, err), (0, ""))
        config = self.config(port)
        self.assertEqual((config["SSID"], config["PSK"], config["COUNTRY"]), ("", "", "PL"))
        self.assertTrue(config["HOG_NET"])
        self.assertNotIn("hunter2", out)

    def test_wifi_details_are_written_and_the_password_is_never_printed(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": (CONFIG + "# my note\nEXTRA = 1\n").encode()})
        with mock.patch.dict(os.environ, {"HOG_BADGE_PSK": 'p"a\\ss word'}):
            code, out, err = run(port, "--wifi", "home net", "--country", "pl", "--host", "192.168.50.96")
        self.assertEqual((code, err), (0, ""))
        scope = self.config(port)
        self.assertEqual((scope["SSID"], scope["PSK"], scope["COUNTRY"], scope["HOG_HOST"], scope["EXTRA"]),
                         ("home net", 'p"a\\ss word', "PL", "192.168.50.96", 1))
        self.assertIn("# my note", port.files["/WIFI_CONFIG.py"].decode())
        self.assertNotIn("ss word", out + err)
        self.assertIn("Wrote COUNTRY, HOG_HOST, HOG_NET, HOG_NET_HOST, HOG_NET_IP, HOG_NET_MASK, HOG_NET_PSK, "
                      "PSK, SSID to WIFI_CONFIG.py.", out)
        self.assertEqual(scope["HOG_NET"], tool.badge_net.load().ssid)     # the shared network is an addition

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

    def test_a_custom_link_port_is_installed_preserved_reported_and_reset(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode()})
        code, out, err = run(port, "--link-port", "47874")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.config(port)["HOG_PORT"], 47874)
        self.assertIn("start hog with --badge 47874", out)
        config = port.files["/WIFI_CONFIG.py"]
        code, out, err = run(port)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(port.files["/WIFI_CONFIG.py"], config)
        self.assertNotIn("Wrote", out)
        code, out, err = run(port, "--info")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Link port:  47874 (TCP and UDP; hog --badge 47874)", out)
        self.assertEqual(port.files["/WIFI_CONFIG.py"], config)
        code, out, err = run(port, "--link-port", str(tool.badge_proto.PORT))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.config(port)["HOG_PORT"], tool.badge_proto.PORT)

    def test_a_default_install_leaves_the_apps_default_link_port_in_use(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode()})
        self.assertEqual(run(port)[0], 0)
        self.assertNotIn("HOG_PORT", self.config(port))
        code, out, err = run(port, "--info")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Link port:  47873 (TCP and UDP; hog --badge 47873)", out)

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
        self.assertIn("hog's own:  not paired: install to pair the badge with this uConsole", out)
        self.assertIn("Shared:     home, password set, country PL; hog found by broadcast", out)
        self.assertIn("App:        0.9.0 (differs from this checkout's", out)
        self.assertNotIn("hunter2", out)
        self.assertFalse(self.network_file.exists())                       # looking makes no network either
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode(), tool.APP_PATH: tool.APP.read_bytes()})
        code, out, err = run(port, "--info")
        self.assertIn("Shared:     no network of anyone else's", out)
        self.assertRegex(out, r"App:        \d+\.\d+\.\d+\n")

    def test_info_says_whether_the_badge_is_paired_with_this_uconsole(self):
        port = FakeBadgePort({"/WIFI_CONFIG.py": CONFIG.encode()})
        run(port)
        network = tool.badge_net.load()
        code, out, err = run(port, "--info")
        self.assertIn("hog's own:  %s, the badge at 10.72.79.2, hog at 10.72.79.1" % network.ssid, out)
        self.assertNotIn(network.psk, out)
        tool.badge_net.create()                                            # this uConsole's network changed
        code, out, err = run(port, "--info")
        self.assertIn("hog's own:  %s, which is not this uConsole's (%s): install again to pair"
                      % (network.ssid, tool.badge_net.load().ssid), out)

    def test_remove_deletes_the_app(self):
        port = FakeBadgePort({tool.APP_PATH: b"x", tool.ICON_PATH: b"y", "/examples/clock.py": b"z"})
        code, out, err = run(port, "--remove")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(port.files), ["/examples/clock.py"])
        self.assertEqual(run(FakeBadgePort(), "--remove")[0], 0)           # nothing there: nothing to do

    def test_a_file_that_arrived_damaged_is_an_error(self):
        port = FakeBadgePort({tool.APP_PATH: b"previous working version"})
        port.drop_writes = True
        code, out, err = run(port)
        self.assertEqual(code, 1)
        self.assertIn("differs from what was sent", err)
        self.assertEqual(port.files, {tool.APP_PATH: b"previous working version"})
        self.assertEqual(port.resets, 1)                                   # the badge is still put back

    def test_a_badge_that_does_not_answer_is_an_error_not_a_hang(self):
        port = FakeBadgePort()
        port._process = lambda: None
        with mock.patch.object(tool.time, "monotonic", side_effect=iter(range(0, 10_000, 3))):
            code, out, err = run(port)
        self.assertEqual(code, 1)
        self.assertIn("the badge did not answer", err)

    def test_unrelated_serial_output_cannot_extend_the_prompt_deadline(self):
        port = mock.Mock()
        port.read.side_effect = [b"x"] * 6 + [b">"]
        with mock.patch.object(tool.time, "monotonic", side_effect=range(10)):
            with self.assertRaises(tool.BadgeError):
                tool.Repl(port)._read_until(b">", 3)

    def test_punctuated_config_values_round_trip_and_last_assignment_wins(self):
        value = ' guest #1\'s "wifi"\\floor\n2\u2028📡 '
        text = tool.set_config('SSID = "first"\nSSID = "last"\n', {"SSID": value})
        text = tool.set_config(text, {"HOG_PORT": 47873})
        scope = {}
        exec(text, scope)
        self.assertEqual(scope["SSID"], value)
        self.assertEqual(tool.config_value(text, "SSID"), value)

    def test_a_badge_that_takes_no_input_is_an_error_not_a_hang(self):
        # On USB, and its firmware stands still: the serial port's write runs into its time limit.
        port = FakeBadgePort()

        def write(data):
            raise TimeoutError("Write timeout")                            # as pyserial's SerialTimeoutException, an OSError

        port.write = write
        code, out, err = run(port)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("the badge takes no input on USB (Write timeout); press RESET on its back", err)
        self.assertNotIn(self.network_file.name, [path.name for path in self.network_file.parent.glob("*")]
                         if self.network_file.parent.exists() else [])     # nothing was made for a badge not reached

    def test_an_error_on_the_badge_is_named(self):
        port = FakeBadgePort()
        repl = tool.Repl(port)
        repl.enter()
        with self.assertRaises(tool.BadgeError) as raised:
            repl.run("open('/nowhere/file')")
        self.assertIn("ENOENT", str(raised.exception))
        self.assertEqual(repl.run("print(6*7)"), "42\r\n")

    def test_options_that_make_no_sense_are_refused(self):
        for arguments in (("--country", "Poland"), ("--remove", "--run"), ("--remove", "--wifi", "x"),
                          ("--remove", "--new-network"), ("--forget-wifi", "--wifi", "x"),
                          ("--info", "--new-network"), ("--link-port", "0"),
                          ("--link-port", "65536"), ("--link-port", "wifi"),
                          ("--info", "--link-port", "47874"), ("--remove", "--link-port", "47874")):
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
