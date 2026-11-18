#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Put the SPECTRUMHOG app on a Pimoroni Badger 2040 W over its USB serial port.

The badge runs Pimoroni's MicroPython with Badger OS; its files are reached
through the MicroPython prompt, which is what this tool speaks (no mpremote
or Thonny needed, only python3-serial). Connect the badge by USB first.

    tools/badger_install.py                     copy the app and its launcher icon
    tools/badger_install.py --info              firmware, free space, Wi-Fi name, installed app
    tools/badger_install.py --wifi NAME --country PL
                                                write the network into WIFI_CONFIG.py; the
                                                password is asked for and not echoed
    tools/badger_install.py --host 192.168.1.20 name hog's address instead of searching for it
    tools/badger_install.py --run               start the app now, as the launcher would
    tools/badger_install.py --remove            delete the app and its icon

Options combine: --wifi NAME --country PL --run installs, configures and starts.
"""
import argparse
import base64
import getpass
import hashlib
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "badger" / "spectrumhog.py"
ICON = ROOT / "badger" / "icon-spectrumhog.png"
APP_PATH = "/examples/spectrumhog.py"
ICON_PATH = "/examples/icon-spectrumhog.png"
CONFIG_PATH = "/WIFI_CONFIG.py"
RUNNING = "/examples/spectrumhog"
PICO_USB = ((0x2E8A, 0x0005),)                  # Raspberry Pi Pico MicroPython, CDC
CHUNK = 192


class BadgeError(Exception):
    pass


class Repl:
    """MicroPython's raw prompt: send a program, get what it printed."""

    def __init__(self, port):
        self.port = port

    def _read_until(self, ending, timeout):
        data = b""
        deadline = time.monotonic() + timeout
        while not data.endswith(ending):
            chunk = self.port.read(1)
            if chunk:
                data += chunk
            elif time.monotonic() > deadline:
                raise BadgeError("the badge did not answer (%r so far)" % data[-60:])
        return data

    def enter(self):
        self.port.write(b"\r\x03\x03")          # stop whatever runs (the launcher, an app)
        time.sleep(0.3)
        self.port.reset_input_buffer()
        self.port.write(b"\r\x01")
        self._read_until(b"raw REPL; CTRL-B to exit\r\n>", 5.0)

    def run(self, code, timeout=15.0):
        self.port.write(code.encode("utf-8") + b"\x04")
        if self._read_until(b"OK", timeout)[-2:] != b"OK":
            raise BadgeError("the badge refused the program")
        output = self._read_until(b"\x04", timeout)[:-1]
        error = self._read_until(b"\x04", timeout)[:-1]
        self._read_until(b">", timeout)
        if error:
            raise BadgeError(error.decode("utf-8", "replace").strip().splitlines()[-1])
        return output.decode("utf-8", "replace")

    def leave(self, restart=False):
        self.port.write(b"\r\x02")              # back to the ordinary prompt
        if restart:
            time.sleep(0.2)
            self.port.write(b"\x04")            # soft reset: main.py, the launcher, the running app


def find_port():
    from serial.tools import list_ports
    found = [port.device for port in list_ports.comports() if (port.vid, port.pid) in PICO_USB]
    if not found:
        raise BadgeError("no Badger 2040 W found on USB (looked for a MicroPython serial port); "
                         "connect it, or name the port with --port")
    if len(found) > 1:
        raise BadgeError("several MicroPython boards are connected (%s); choose one with --port" % ", ".join(found))
    return found[0]


def put(repl, path, data):
    """Write a file in small pieces and compare its hash with ours."""
    repl.run("import binascii\nf=open(%r,'wb')" % path)
    for start in range(0, len(data), CHUNK):
        repl.run("f.write(binascii.a2b_base64(%r))" % base64.b64encode(data[start:start + CHUNK]).decode("ascii"))
    repl.run("f.close()")
    if digest(repl, path) != hashlib.sha256(data).hexdigest():
        raise BadgeError("%s on the badge differs from what was sent" % path)


def digest(repl, path):
    return repl.run(
        "import hashlib,binascii\nh=hashlib.sha256()\n"
        "try:\n f=open(%r,'rb')\nexcept OSError:\n print('')\nelse:\n"
        " while True:\n  b=f.read(512)\n  if not b:\n   break\n  h.update(b)\n"
        " f.close()\n print(binascii.hexlify(h.digest()).decode())" % path).strip()


def read_text(repl, path):
    text = repl.run("try:\n print(open(%r).read(),end='')\nexcept OSError:\n pass" % path)
    return text.replace("\r\n", "\n")


def set_config(text, values):
    """WIFI_CONFIG.py with the given NAME = "value" lines set; other lines stay."""
    lines = text.splitlines()
    for name, value in values.items():
        line = "%s = %s" % (name, value if isinstance(value, int) else '"%s"' % str(value).replace("\\", "\\\\")
                            .replace('"', '\\"'))
        pattern = re.compile(r"^\s*%s\s*=" % re.escape(name))
        for index, existing in enumerate(lines):
            if pattern.match(existing):
                lines[index] = line
                break
        else:
            lines.append(line)
    return "\n".join(lines) + "\n"


def config_value(text, name):
    match = re.search(r'^\s*%s\s*=\s*["\']?([^"\'\n#]*)' % re.escape(name), text, re.MULTILINE)
    return match.group(1).strip() if match else ""


def info(repl):
    firmware = repl.run("import os\nu=os.uname()\nprint(u.machine,'|',u.release,'|',u.version)").strip()
    free = repl.run("import os\ns=os.statvfs('/')\nprint(s[0]*s[3])").strip()
    config = read_text(repl, CONFIG_PATH)
    installed = repl.run(
        "v=''\ntry:\n for l in open(%r):\n  if l.startswith('VERSION ='):\n   v=l.split('\"')[1]\n   break\n"
        "except OSError:\n pass\nprint(v)" % APP_PATH).strip()
    ours = re.search(r'^VERSION = "([^"]+)"', APP.read_text(), re.MULTILINE).group(1)
    return {
        "firmware": firmware,
        "free": int(free) if free.isdigit() else 0,
        "ssid": config_value(config, "SSID"),
        "password": bool(config_value(config, "PSK")),
        "country": config_value(config, "COUNTRY"),
        "host": config_value(config, "HOG_HOST"),
        "installed": installed,
        "current": digest(repl, APP_PATH) == hashlib.sha256(APP.read_bytes()).hexdigest(),
        "ours": ours,
    }


def report(facts):
    print("Badge:      %s" % facts["firmware"])
    print("Free space: %d KB" % (facts["free"] // 1024))
    print("Wi-Fi:      %s" % ("%s, password %s, country %s" % (
        facts["ssid"], "set" if facts["password"] else "not set", facts["country"] or "not set")
        if facts["ssid"] else "not set: use --wifi NAME --country CODE"))
    print("hog:        %s" % (facts["host"] or "found by broadcast"))
    if not facts["installed"]:
        print("App:        not installed")
    else:
        print("App:        %s%s" % (facts["installed"], "" if facts["current"] else
                                    " (differs from this checkout's %s)" % facts["ours"]))


def main(argv=None, port=None):
    parser = argparse.ArgumentParser(description="Install the SPECTRUMHOG app on a Pimoroni Badger 2040 W.")
    parser.add_argument("--port", help="the badge's serial port (default: the one MicroPython board on USB)")
    parser.add_argument("--info", action="store_true", help="show what is on the badge and change nothing")
    parser.add_argument("--wifi", metavar="NAME", help="set the Wi-Fi network; the password is asked for")
    parser.add_argument("--country", metavar="CODE", help="two-letter country code for the Wi-Fi radio, e.g. PL")
    parser.add_argument("--host", metavar="ADDRESS", help="hog's address, for a network without broadcasts "
                                                           "(an empty value searches again)")
    parser.add_argument("--run", action="store_true", help="start the app after installing")
    parser.add_argument("--remove", action="store_true", help="delete the app and its icon")
    args = parser.parse_args(argv)
    if args.country is not None and not re.fullmatch(r"[A-Za-z]{2}", args.country):
        parser.error("--country is a two-letter code such as PL, DE or US")
    if args.remove and (args.run or args.wifi):
        parser.error("--remove cannot be combined with --run or --wifi")
    password = None
    if args.wifi is not None:
        password = os.environ.get("HOG_BADGE_PSK")
        if password is None:
            password = getpass.getpass("Password for %s: " % args.wifi)
    try:
        if port is None:
            import serial
            port = serial.Serial(args.port or find_port(), 115200, timeout=0.2)
        repl = Repl(port)
        repl.enter()
        try:
            if args.info:
                report(info(repl))
                return 0
            if args.remove:
                repl.run("import os\nfor p in (%r,%r):\n try:\n  os.remove(p)\n except OSError:\n  pass"
                         % (APP_PATH, ICON_PATH))
                print("Removed the app from the badge.")
                return 0
            put(repl, APP_PATH, APP.read_bytes())
            put(repl, ICON_PATH, ICON.read_bytes())
            print("Installed %s (%d bytes) and its icon." % (APP_PATH, APP.stat().st_size))
            values = {}
            if args.wifi is not None:
                values.update(SSID=args.wifi, PSK=password)
            if args.country is not None:
                values["COUNTRY"] = args.country.upper()
            if args.host is not None:
                values["HOG_HOST"] = args.host
            if values:
                put(repl, CONFIG_PATH, set_config(read_text(repl, CONFIG_PATH), values).encode("utf-8"))
                print("Wrote %s to WIFI_CONFIG.py." % ", ".join(sorted(values)))
            facts = info(repl)
            if not facts["ssid"]:
                print("The badge has no Wi-Fi network yet: run this again with --wifi NAME --country CODE.")
            elif not facts["country"]:
                print("WIFI_CONFIG.py has no COUNTRY: run this again with --country CODE.")
            if args.run:
                repl.run("import os,json\ntry:\n os.mkdir('/state')\nexcept OSError:\n pass\n"
                         "try:\n d=json.loads(open('/state/launcher.json').read())\nexcept (OSError,ValueError):\n d={}\n"
                         "d['running']=%r\nf=open('/state/launcher.json','w')\nf.write(json.dumps(d))\nf.close()" % RUNNING)
                print("Starting the app: the badge restarts into it.")
            else:
                print("Start it from the badge's launcher (spectrumhog), or run this again with --run.")
        finally:
            repl.leave(restart=True)            # back to the launcher, or to the app that was running
    except BadgeError as exc:
        print("badger_install: %s" % exc, file=sys.stderr)
        return 1
    except OSError as exc:
        print("badger_install: %s" % (exc.strerror or exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
