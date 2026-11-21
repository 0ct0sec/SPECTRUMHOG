#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Put the SPECTRUMHOG app on a Pimoroni Badger 2040 W over its USB serial port.

The badge runs Pimoroni's MicroPython with Badger OS; its files are reached
through the MicroPython prompt, which is what this tool speaks (no mpremote
or Thonny needed, only python3-serial). Connect the badge by USB first.

Installing also pairs the badge with this uConsole: hog's own Wi-Fi network
(a name and a password made here once, kept in
~/.config/spectrumhog/badge-network.json) is written into the badge's
WIFI_CONFIG.py, so the two need no access point of anyone else's.

    tools/badger_install.py                     copy the app and its launcher icon, and pair
    tools/badger_install.py --info              firmware, free space, networks, installed app
    tools/badger_install.py --run               start the app now, as the launcher would
    tools/badger_install.py --new-network       give hog's network a new name and password first
    tools/badger_install.py --remove            delete the app and its icon

Optional, for an access point both the badge and the uConsole are on, used
while hog's own network is not on the air:

    tools/badger_install.py --wifi NAME --country PL
                                                write that network into WIFI_CONFIG.py; the
                                                password is asked for and not echoed
    tools/badger_install.py --host 192.168.1.20 name hog's address there instead of searching
    tools/badger_install.py --link-port 47874  match hog --badge 47874 on either network
    tools/badger_install.py --forget-wifi       take that network off the badge again

Options combine: --wifi NAME --country PL --run installs, pairs, configures and starts.
"""
import argparse
import ast
import base64
import getpass
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hog import badge_net, badge_proto  # noqa: E402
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
        data = bytearray()
        deadline = time.monotonic() + timeout
        while not data.endswith(ending):
            if time.monotonic() >= deadline:
                raise BadgeError("the badge did not answer before the timeout")
            chunk = self.port.read(1)
            if chunk:
                data.extend(chunk)
        return bytes(data)

    def _write(self, data):
        try:
            self.port.write(data)
        except OSError as exc:
            # A badge that is on USB and reads nothing: its firmware stands still.
            raise BadgeError("the badge takes no input on USB (%s); press RESET on its back and run this again"
                             % (exc.strerror or exc)) from None

    def enter(self):
        self._write(b"\r\x03\x03")              # stop whatever runs (the launcher, an app)
        time.sleep(0.3)
        self.port.reset_input_buffer()
        self._write(b"\r\x01")
        self._read_until(b"raw REPL; CTRL-B to exit\r\n>", 5.0)

    def run(self, code, timeout=15.0):
        self._write(code.encode("utf-8") + b"\x04")
        if self._read_until(b"OK", timeout)[-2:] != b"OK":
            raise BadgeError("the badge refused the program")
        output = self._read_until(b"\x04", timeout)[:-1]
        error = self._read_until(b"\x04", timeout)[:-1]
        self._read_until(b">", timeout)
        if error:
            raise BadgeError(error.decode("utf-8", "replace").strip().splitlines()[-1])
        return output.decode("utf-8", "replace")

    def leave(self, restart=False):
        self._write(b"\r\x02")                  # back to the ordinary prompt
        if restart:
            time.sleep(0.2)
            self._write(b"\x04")                # soft reset: main.py, the launcher, the running app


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
    """Replace the installed file only after the staged copy verifies."""
    staged = path + ".new"
    repl.run("import binascii,os\nf=open(%r,'wb')" % staged)
    for start in range(0, len(data), CHUNK):
        repl.run("f.write(binascii.a2b_base64(%r))" % base64.b64encode(data[start:start + CHUNK]).decode("ascii"))
    repl.run("f.close()")
    if digest(repl, staged) != hashlib.sha256(data).hexdigest():
        repl.run("os.remove(%r)" % staged)
        raise BadgeError("%s on the badge differs from what was sent" % path)
    repl.run("os.rename(%r,%r)" % (staged, path))


def digest(repl, path):
    return repl.run(
        "import hashlib,binascii\nh=hashlib.sha256()\n"
        "try:\n f=open(%r,'rb')\nexcept OSError:\n print('')\nelse:\n"
        " while True:\n  b=f.read(512)\n  if not b:\n   break\n  h.update(b)\n"
        " f.close()\n print(binascii.hexlify(h.digest()).decode())" % path).strip()


def read_text(repl, path):
    text = repl.run("try:\n f=open(%r)\nexcept OSError as e:\n if e.args[0]!=2: raise\n"
                    "else:\n try:\n  print(f.read(),end='')\n finally:\n  f.close()" % path)
    return text.replace("\r\n", "\n")


def set_config(text, values):
    """WIFI_CONFIG.py with the given NAME = "value" lines set; other lines stay."""
    lines = text.removesuffix("\n").split("\n") if text else []
    for name, value in values.items():
        line = "%s = %s" % (name, json.dumps(value, ensure_ascii=False))
        pattern = re.compile(r"^%s\s*=(?!=)" % re.escape(name))
        for index in reversed(range(len(lines))):
            if pattern.match(lines[index]):
                lines[index] = line
                break
        else:
            lines.append(line)
    return "\n".join(lines) + "\n"


def config_value(text, name):
    pattern = re.compile(r"^%s\s*=(?!=)(.*)$" % re.escape(name))
    for line in reversed(text.split("\n")):
        match = pattern.match(line)
        if match:
            try:
                value = ast.literal_eval(match[1].strip())
            except (ValueError, SyntaxError):
                return ""
            return str(value) if type(value) in (str, int) else ""
    return ""


def pairing(network):
    """The lines of WIFI_CONFIG.py that put a badge on hog's own network."""
    return {"HOG_NET": network.ssid, "HOG_NET_PSK": network.psk, "HOG_NET_IP": network.badge,
            "HOG_NET_HOST": network.host, "HOG_NET_MASK": network.netmask}


def info(repl):
    firmware = repl.run("import os\nu=os.uname()\nprint(u.machine,'|',u.release,'|',u.version)").strip()
    free = repl.run("import os\ns=os.statvfs('/')\nprint(s[0]*s[3])").strip()
    config = read_text(repl, CONFIG_PATH)
    installed = repl.run(
        "v=''\ntry:\n for l in open(%r):\n  if l.startswith('VERSION ='):\n   v=l.split('\"')[1]\n   break\n"
        "except OSError:\n pass\nprint(v)" % APP_PATH).strip()
    ours = re.search(r'^VERSION = "([^"]+)"', APP.read_text(), re.MULTILINE).group(1)
    try:
        network = badge_net.load()
    except badge_net.NetworkError:
        network = None
    return {
        "net": config_value(config, "HOG_NET"),
        "net_ip": config_value(config, "HOG_NET_IP"),
        "net_host": config_value(config, "HOG_NET_HOST"),
        "here": network.ssid if network else "",
        "paired": network is not None and all(config_value(config, name) == str(value)
                                              for name, value in pairing(network).items()),
        "firmware": firmware,
        "free": int(free) if free.isdigit() else 0,
        "ssid": config_value(config, "SSID"),
        "password": bool(config_value(config, "PSK")),
        "country": config_value(config, "COUNTRY"),
        "host": config_value(config, "HOG_HOST"),
        "link_port": config_value(config, "HOG_PORT") or str(badge_proto.PORT),
        "installed": installed,
        "current": digest(repl, APP_PATH) == hashlib.sha256(APP.read_bytes()).hexdigest(),
        "ours": ours,
    }


def report(facts):
    print("Badge:      %s" % facts["firmware"])
    print("Free space: %d KB" % (facts["free"] // 1024))
    if facts["paired"]:
        print("hog's own:  %s, the badge at %s, hog at %s" % (facts["net"], facts["net_ip"], facts["net_host"]))
    elif facts["net"]:
        print("hog's own:  %s, which is not this uConsole's%s: install again to pair" % (
            facts["net"], " (%s)" % facts["here"] if facts["here"] else ""))
    else:
        print("hog's own:  not paired: install to pair the badge with this uConsole")
    if facts["ssid"]:
        print("Shared:     %s, password %s, country %s; hog %s" % (
            facts["ssid"], "set" if facts["password"] else "not set", facts["country"] or "not set",
            "at " + facts["host"] if facts["host"] else "found by broadcast"))
    else:
        print("Shared:     no network of anyone else's (--wifi NAME --country CODE adds one)")
    print("Link port:  %s (TCP and UDP; hog --badge %s)" % (facts["link_port"], facts["link_port"]))
    if not facts["installed"]:
        print("App:        not installed")
    else:
        print("App:        %s%s" % (facts["installed"], "" if facts["current"] else
                                    " (differs from this checkout's %s)" % facts["ours"]))


def main(argv=None, port=None):
    parser = argparse.ArgumentParser(description="Install the SPECTRUMHOG app on a Pimoroni Badger 2040 W.")
    parser.add_argument("--port", help="the badge's serial port (default: the one MicroPython board on USB)")
    parser.add_argument("--info", action="store_true", help="show what is on the badge and change nothing")
    parser.add_argument("--new-network", action="store_true",
                        help="give hog's own network a new name and password before pairing; "
                             "a badge paired earlier then has to be installed again")
    parser.add_argument("--wifi", metavar="NAME", help="also give the badge a shared Wi-Fi network, used while "
                                                       "hog's own is not on the air; the password is asked for")
    parser.add_argument("--forget-wifi", action="store_true", help="take the shared Wi-Fi network off the badge")
    parser.add_argument("--country", metavar="CODE", help="two-letter country code for the Wi-Fi radio, e.g. PL")
    parser.add_argument("--host", metavar="ADDRESS", help="hog's address on the shared network, for one without "
                                                           "broadcasts (an empty value searches again)")
    parser.add_argument("--link-port", type=int, metavar="PORT",
                        help="TCP and UDP port for hog on either network; match hog --badge PORT "
                             "(default: keep the badge's setting, or %d)" % badge_proto.PORT)
    parser.add_argument("--run", action="store_true", help="start the app after installing")
    parser.add_argument("--remove", action="store_true", help="delete the app and its icon")
    args = parser.parse_args(argv)
    if args.link_port is not None and not 1 <= args.link_port <= 65535:
        parser.error("--link-port must be from 1 to 65535")
    if args.link_port is not None and (args.info or args.remove):
        parser.error("--link-port cannot be combined with --info or --remove")
    if args.country is not None and not re.fullmatch(r"[A-Za-z]{2}", args.country):
        parser.error("--country is a two-letter code such as PL, DE or US")
    if args.remove and (args.run or args.wifi is not None or args.new_network or args.forget_wifi):
        parser.error("--remove cannot be combined with --run, --wifi, --forget-wifi or --new-network")
    if args.forget_wifi and args.wifi is not None:
        parser.error("--forget-wifi cannot be combined with --wifi")
    if args.info and args.new_network:
        parser.error("--info changes nothing; it cannot be combined with --new-network")
    password = None
    if args.wifi is not None:
        password = os.environ.get("HOG_BADGE_PSK")
        if password is None:
            password = getpass.getpass("Password for %s: " % args.wifi)
    try:
        if port is None:
            import serial
            # Without a limit a write to a badge that reads nothing waits for ever.
            port = serial.Serial(args.port or find_port(), 115200, timeout=0.2, write_timeout=3.0)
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
            # The network first: a file that cannot be made is known before the badge is touched.
            if args.new_network:
                network, made = badge_net.create(), True
            else:
                network, made = badge_net.ensure()
            put(repl, APP_PATH, APP.read_bytes())
            put(repl, ICON_PATH, ICON.read_bytes())
            print("Installed %s (%d bytes) and its icon." % (APP_PATH, APP.stat().st_size))
            before = read_text(repl, CONFIG_PATH)
            paired = pairing(network)
            values = {name: value for name, value in paired.items() if config_value(before, name) != str(value)}
            if args.wifi is not None:
                values.update(SSID=args.wifi, PSK=password)
            if args.forget_wifi:
                values.update(SSID="", PSK="")
            if args.country is not None:
                values["COUNTRY"] = args.country.upper()
            if args.host is not None:
                values["HOG_HOST"] = args.host
            if args.link_port is not None:
                values["HOG_PORT"] = args.link_port
            if values:
                put(repl, CONFIG_PATH, set_config(before, values).encode("utf-8"))
                print("Wrote %s to WIFI_CONFIG.py." % ", ".join(sorted(values)))
            print("%s with hog's own network %s%s: the badge is %s, hog is %s." % (
                "Paired the badge" if any(name in values for name in paired) else "The badge is paired",
                network.ssid, ", made now" if made else "", network.badge, network.host))
            facts = info(repl)
            if facts["link_port"] != str(badge_proto.PORT):
                print("Badge link uses TCP and UDP port %s; start hog with --badge %s." % (
                    facts["link_port"], facts["link_port"]))
            if facts["ssid"] and not facts["country"]:
                print("WIFI_CONFIG.py has no COUNTRY for the shared network: run this again with --country CODE.")
            if args.run:
                repl.run("import os,json\ntry:\n os.mkdir('/state')\nexcept OSError:\n pass\n"
                         "try:\n d=json.loads(open('/state/launcher.json').read())\nexcept (OSError,ValueError):\n d={}\n"
                         "d['running']=%r\nf=open('/state/launcher.json','w')\nf.write(json.dumps(d))\nf.close()" % RUNNING)
                print("Starting the app: the badge restarts into it.")
            else:
                print("Start it from the badge's launcher (spectrumhog), or run this again with --run.")
        finally:
            repl.leave(restart=True)            # back to the launcher, or to the app that was running
    except (BadgeError, badge_net.NetworkError) as exc:
        print("badger_install: %s" % exc, file=sys.stderr)
        return 1
    except OSError as exc:
        print("badger_install: %s" % (exc.strerror or exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
