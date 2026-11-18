# SPDX-License-Identifier: GPL-3.0-or-later
"""Read frames from a monitor-mode interface without holding privileges.

The capture runs in a standard tool and hog reads its pcap stream: `dumpcap`
where it carries file capabilities (Debian's wireshark group), else `sudo -n
tcpdump`. This worker only reads. It never changes channel, interface type or
link state; the engine thread owns tuning, so the frames seen are those of
whatever control channel the receiver is on.
"""
from __future__ import annotations

import os
import select
import shutil
import struct
import subprocess
import threading
import time

from . import dot11
from .proto import clean_text

SNAPLEN = 1600          # whole beacons, and EAPOL headers; encrypted payloads are not read
LINKTYPE_RADIOTAP = 127
PUBLISH_S = 0.5
RETRY_S = 3.0


def capture_commands(interface: str) -> list:
    """Candidate capture commands, most preferred first."""
    commands = []
    dumpcap = shutil.which("dumpcap")
    if dumpcap:
        commands.append(("dumpcap", [dumpcap, "-i", interface, "-P", "-q", "-s", str(SNAPLEN), "-w", "-"]))
    tcpdump = shutil.which("tcpdump")
    if tcpdump:
        base = [tcpdump, "-i", interface, "-U", "-s", str(SNAPLEN), "-w", "-"]
        if os.geteuid() == 0:
            commands.append(("tcpdump", base))
        elif shutil.which("sudo"):
            commands.append(("sudo tcpdump", [shutil.which("sudo"), "-n", *base]))
    return commands


def bad_checksum_text(status: dict) -> str:
    """", N failed their checksum (P %)" for the radio panel, or "" when none did.

    The share is of every frame the driver delivered. Those frames are
    counted and otherwise ignored: a failed checksum says a transmission
    was there, and nothing about what it carried.
    """
    bad = status.get("bad_fcs") or 0
    if not bad:
        return ""
    total = bad + (status.get("frames") or 0)
    return ", %d failed their checksum (%d %%)" % (bad, round(100.0 * bad / total))


class PcapStream:
    """Incremental classic-pcap parser; yields packets as bytes arrive."""

    def __init__(self):
        self._buffer = bytearray()
        self._endian = None
        self.linktype = None

    def feed(self, data: bytes):
        self._buffer.extend(data)
        if self._endian is None:
            if len(self._buffer) < 24:
                return
            magic = bytes(self._buffer[:4])
            if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
                self._endian = "<"
            elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
                self._endian = ">"
            else:
                raise ValueError("capture stream is not pcap")
            self.linktype = struct.unpack_from(self._endian + "I", self._buffer, 20)[0] & 0x0FFFFFFF
            del self._buffer[:24]
            if self.linktype != LINKTYPE_RADIOTAP:
                raise ValueError("interface is not delivering radiotap frames (link type %d); "
                                 "it is not in monitor mode" % self.linktype)
        header = struct.Struct(self._endian + "IIII")
        while len(self._buffer) >= header.size:
            _, _, captured, _ = header.unpack_from(self._buffer)
            if captured > 262144:
                raise ValueError("corrupt capture record")
            if len(self._buffer) < header.size + captured:
                return
            packet = bytes(self._buffer[header.size:header.size + captured])
            del self._buffer[:header.size + captured]
            yield packet


class MonitorWorker(threading.Thread):
    """Feed captured frames to an Observatory and publish it into State."""

    def __init__(self, interface, state, lock, *, commands=None, popen=subprocess.Popen):
        super().__init__(name="hog-monitor", daemon=True)
        self.interface, self.state, self.lock = interface, state, lock
        self._commands = commands
        self._popen = popen
        self._stop_requested = threading.Event()
        self._process = None
        self.observatory = dot11.Observatory()
        with self.lock:
            self.state.wifi_monitor = {"running": False, "source": "", "frames": 0, "rate": 0.0, "error": ""}

    def stop(self):
        self._stop_requested.set()
        process = self._process
        if process is not None:
            try:
                process.terminate()
            except OSError:
                pass

    def _status(self, **values):
        with self.lock:
            self.state.wifi_monitor = {**self.state.wifi_monitor, **values}

    def _publish(self, rate):
        rows, details, stations = self.observatory.publish()
        with self.lock:
            s = self.state
            s.aps = rows
            s.wifi_details = details
            s.wifi_clients = stations
            s.wifi_handshakes = self.observatory.handshakes()
            s.wifi_heard = dict(self.observatory.heard)
            s.survey_time = time.time()
            s.wifi_monitor = {**s.wifi_monitor, "running": True, "error": "",
                              "frames": self.observatory.frames, "rate": rate,
                              "bad_fcs": self.observatory.bad_fcs,
                              "kinds": dict(self.observatory.kinds)}

    def _capture(self, label, command):
        try:
            process = self._popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)
        except OSError as exc:
            return "cannot run %s: %s" % (label, exc)
        self._process = process
        stream = PcapStream()
        descriptor = process.stdout.fileno()
        published = time.monotonic()
        marked, mark_frames, rate = published, self.observatory.frames, 0.0
        problem = ""
        try:
            while not self._stop_requested.is_set():
                readable, _, _ = select.select([descriptor], [], [], 0.2)
                now = time.monotonic()
                if readable:
                    chunk = os.read(descriptor, 262144)
                    if not chunk:
                        break
                    wall = time.time()
                    for packet in stream.feed(chunk):
                        self.observatory.packet(packet, wall)
                    if stream.linktype is not None and not self.state.wifi_monitor.get("source"):
                        self._status(source=label, running=True, error="")
                if now - published >= PUBLISH_S:
                    if now - marked >= 1.0:
                        rate = (self.observatory.frames - mark_frames) / (now - marked)
                        marked, mark_frames = now, self.observatory.frames
                    self.observatory.expire(time.time())
                    self._publish(rate)
                    published = now
        except (OSError, ValueError) as exc:
            problem = str(exc)
        finally:
            try:
                process.terminate()
                process.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    process.kill()
                    process.wait(timeout=1.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            self._process = None
        if not problem and not self._stop_requested.is_set():
            try:
                detail = (process.stderr.read() or b"").decode("utf-8", "replace").strip().splitlines()
            except (OSError, ValueError):
                detail = []
            problem = detail[-1] if detail else "%s stopped" % label
        for pipe in (process.stdout, process.stderr):
            try:
                pipe.close()
            except OSError:
                pass
        return clean_text(problem, 200)

    def run(self):
        while not self._stop_requested.is_set():
            commands = self._commands if self._commands is not None else capture_commands(self.interface)
            if not commands:
                self._status(running=False, error="frame capture needs dumpcap or tcpdump")
                return
            problem = ""
            for label, command in commands:
                started = time.monotonic()
                problem = self._capture(label, command)
                if self._stop_requested.is_set():
                    break
                # A tool that ran for a while failed with the interface, not
                # with its own permissions; trying the next tool cannot help.
                if time.monotonic() - started > 5.0:
                    break
            if self._stop_requested.is_set():
                break
            self._status(running=False, source="", error=problem or "frame capture stopped")
            self._stop_requested.wait(RETRY_S)
        self._status(running=False)
