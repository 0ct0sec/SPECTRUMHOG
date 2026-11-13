#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Privileged relay for a passive Bluetooth LE scan on one HCI controller.

    sudo -n /usr/bin/python3 -I hog/hci_helper.py hci1

Standard library only, so it can run isolated (``-I``) as root. It opens a raw
HCI socket, asks the controller for a *passive* scan (no scan requests are
transmitted), and copies advertising-report events to stdout until stdin
closes or a signal arrives; then it switches the scan off again. Records are
``<type u8><length u16 LE><payload>``: type 1 is one JSON object describing
the controller and scan, type 2 is a monotonic timestamp (f64 LE) followed by
one HCI event packet, type 3 is a UTF-8 error. Nothing is paired, connected
or written to the controller beyond the scan parameters.

bluetoothd keeps its own view of the controller. This relay does not change
power, discoverability or stored devices; a discovery started elsewhere while
it runs can replace its scan parameters.

A controller that is already scanning when the relay arrives (the host keeps
a background scan for the devices paired with it) refuses new parameters. The
relay then takes the scan over and, on exit, leaves a scan with the host's
own background parameters running instead of switching scanning off, so
those devices can still reconnect. The host replaces it on its next update.

A MediaTek controller that has sat idle for hours can leave its first command
unanswered. Linux then resets the device (the driver's command-timeout
recovery) and the controller returns a few seconds later, so the relay waits
for it and asks once more before reporting a failure.

Once its scan is up the relay sends the controller nothing until it leaves.
Reports can stop while the scan is nominally running (seen on 2026-11-13,
31 s into a scan), and the controller that had stopped did not answer the
next command either: asking for the scan again made Linux reset the card,
which inside a snapshot session takes the receiver away. hog shows how long
the scan has been quiet instead.
"""
import json
import os
import re
import select
import signal
import socket
import struct
import sys
import time

SOL_HCI = 0
HCI_FILTER = 2
EVT_CMD_COMPLETE = 0x0E
EVT_CMD_STATUS = 0x0F
EVT_LE_META = 0x3E
OGF_LE = 0x08
OGF_INFO = 0x04
OCF_READ_BD_ADDR = 0x0009
OCF_READ_LOCAL_VERSION = 0x0001
OCF_LE_SET_SCAN_PARAMETERS = 0x000B
OCF_LE_SET_SCAN_ENABLE = 0x000C
OCF_LE_SET_EXT_SCAN_PARAMETERS = 0x0041
OCF_LE_SET_EXT_SCAN_ENABLE = 0x0042
INTERVAL = 0x0060   # 60 ms scan interval and window: the receiver listens all the time
# Linux's background scan for paired devices: 60 ms interval, 30 ms window.
HOST_INTERVAL, HOST_WINDOW = 0x0060, 0x0030
UNKNOWN_COMMAND = 0x01
DISALLOWED = 0x0C   # scan parameters are refused while a scan is enabled
RECOVERY_S = 15.0   # a reset controller was back, set up and powered within 4 s here


class Leaving(Exception):
    """hog closed the relay's input, or a signal arrived, before the scan was up."""


def opcode(ogf, ocf):
    return ogf << 10 | ocf


def record(kind, payload):
    data = struct.pack("<BH", kind, len(payload)) + payload
    view = memoryview(data)
    while view:
        written = os.write(1, view)
        view = view[written:]


def info(**values):
    record(1, json.dumps(values, sort_keys=True).encode())


def fail(message):
    try:
        record(3, str(message).encode("utf-8", "replace")[:1000])
    except OSError:
        pass
    return 1


class Controller:
    def __init__(self, index):
        self.sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW | socket.SOCK_CLOEXEC,
                                  socket.BTPROTO_HCI)
        self.sock.bind((index,))
        # Event packets only: command complete/status for our own commands and
        # LE meta events for the advertising reports.
        events = (1 << EVT_CMD_COMPLETE) | (1 << EVT_CMD_STATUS) | (1 << EVT_LE_META)
        self.sock.setsockopt(SOL_HCI, HCI_FILTER,
                             struct.pack("<IIIH2x", 1 << 4, events & 0xFFFFFFFF, events >> 32, 0))
        self.pending = []

    def command(self, ogf, ocf, parameters=b"", timeout=2.0):
        """Send one command; return (status, return parameters after the status byte)."""
        code = opcode(ogf, ocf)
        self.sock.send(struct.pack("<BHB", 1, code, len(parameters)) + parameters)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("HCI command %#06x timed out" % code)
            readable, _, _ = select.select([self.sock], [], [], remaining)
            if not readable:
                continue
            packet = self.sock.recv(1024)
            if len(packet) < 3 or packet[0] != 4:
                continue
            event, body = packet[1], packet[3:3 + packet[2]]
            if event == EVT_CMD_COMPLETE and len(body) >= 4 and struct.unpack_from("<H", body, 1)[0] == code:
                return body[3], body[4:]
            if event == EVT_CMD_STATUS and len(body) >= 4 and struct.unpack_from("<H", body, 2)[0] == code:
                return body[0], b""
            if event == EVT_LE_META:
                self.pending.append(packet)

    def start(self, interval=INTERVAL, window=INTERVAL, duplicates=0):
        """Passive scan with extended commands where the controller has them.

        Returns (mode, PHY mask), or (None, 0) when a scan is already
        enabled: the first parameter command the controller knows is then
        answered Command Disallowed and nothing has been changed.
        """
        legacy_only = False
        # 1M and Coded PHY first; a controller without Coded rejects the
        # pair, and one without extended scanning rejects the command.
        for phys in (0x05, 0x01):
            entries = b"".join(struct.pack("<BHH", 0, interval, window) for bit in (1, 4) if phys & bit)
            status, _ = self.command(OGF_LE, OCF_LE_SET_EXT_SCAN_PARAMETERS,
                                     struct.pack("<BBB", 0, 0, phys) + entries)
            if status == DISALLOWED:
                return None, 0
            if status == 0:
                status, _ = self.command(OGF_LE, OCF_LE_SET_EXT_SCAN_ENABLE,
                                         struct.pack("<BBHH", 1, duplicates, 0, 0))
                if status == 0:
                    return "extended", phys
                break
            if status == UNKNOWN_COMMAND:
                legacy_only = True
                break
        status, _ = self.command(OGF_LE, OCF_LE_SET_SCAN_PARAMETERS,
                                 struct.pack("<BHHBB", 0, interval, window, 0, 0))
        if status == DISALLOWED and legacy_only:
            return None, 0
        if status:
            raise OSError("LE Set Scan Parameters failed with HCI status %#04x" % status)
        status, _ = self.command(OGF_LE, OCF_LE_SET_SCAN_ENABLE, struct.pack("<BB", 1, duplicates))
        if status:
            raise OSError("LE Set Scan Enable failed with HCI status %#04x" % status)
        return "legacy", 0x01

    def stop(self):
        for ocf, parameters in ((OCF_LE_SET_EXT_SCAN_ENABLE, struct.pack("<BBHH", 0, 0, 0, 0)),
                                (OCF_LE_SET_SCAN_ENABLE, struct.pack("<BB", 0, 0))):
            try:
                self.command(OGF_LE, ocf, parameters, timeout=1.0)
            except (OSError, TimeoutError):
                pass


def contact(index, *, opener=None, sleep=time.sleep, clock=time.monotonic, leaving=lambda: False):
    """Open the controller and read its address: (controller, status, address).

    An unanswered first command is retried once the controller is back from
    the reset Linux gives it; a second silence is reported. ``leaving`` is
    asked during that wait and ends it with `Leaving`.
    """
    opener = opener or Controller
    controller = opener(index)
    try:
        return (controller, *controller.command(OGF_INFO, OCF_READ_BD_ADDR))
    except TimeoutError:
        controller.sock.close()
    deadline = clock() + RECOVERY_S
    while True:
        sleep(0.5)
        if leaving():
            raise Leaving()
        try:
            controller = opener(index)          # ENODEV while it is away
        except OSError:
            if clock() >= deadline:
                raise
            continue
        try:
            return (controller, *controller.command(OGF_INFO, OCF_READ_BD_ADDR))
        except TimeoutError:                    # (an OSError itself) silent again: give up
            controller.sock.close()
            raise
        except OSError:                         # ENETDOWN until its setup has finished
            controller.sock.close()
            if clock() >= deadline:
                raise


def acquire(controller):
    """Start the relay's scan: (mode, PHY mask, borrowed).

    ``borrowed`` says a scan was already running and has been taken over;
    `release` then hands one back.
    """
    mode, phys = controller.start()
    if mode is not None:
        return mode, phys, False
    controller.stop()
    try:
        mode, phys = controller.start()
        if mode is None:
            raise OSError("the controller keeps refusing scan parameters; another program is scanning on it")
    except (OSError, TimeoutError):
        release(controller, True)
        raise
    return mode, phys, True


def release(controller, borrowed):
    """Switch the relay's scan off; leave a host-style scan where one was found."""
    controller.stop()
    if borrowed:
        try:
            controller.start(HOST_INTERVAL, HOST_WINDOW, duplicates=1)
        except (OSError, TimeoutError):
            pass


def main(argv):
    if len(argv) != 2 or not re.fullmatch(r"hci\d{1,3}", argv[1]):
        return fail("usage: hci_helper.py hciN")
    stop = []
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, lambda *_: stop.append(True))

    def leaving():
        if stop:
            return True
        readable, _, _ = select.select([0], [], [], 0)
        return bool(readable) and not os.read(0, 4096)

    try:
        controller, status, address = contact(int(argv[1][3:]), leaving=leaving)
    except Leaving:
        return 0
    except (OSError, TimeoutError) as exc:
        return fail("cannot open %s: %s" % (argv[1], exc))
    started = borrowed = False
    try:
        status2, version = controller.command(OGF_INFO, OCF_READ_LOCAL_VERSION)
        mode, phys, borrowed = acquire(controller)
        started = True
        info(controller=argv[1],
             address=":".join("%02x" % byte for byte in address[5::-1]) if not status and len(address) >= 6 else "",
             hci_version=version[0] if not status2 and version else None,
             manufacturer=struct.unpack_from("<H", version, 4)[0] if not status2 and len(version) >= 6 else None,
             scan=mode, phys=phys, passive=True, borrowed=borrowed)
        for packet in controller.pending:
            record(2, struct.pack("<d", time.monotonic()) + packet)
        controller.pending.clear()
        while not stop:
            readable, _, _ = select.select([controller.sock, 0], [], [], 0.5)
            if 0 in readable and not os.read(0, 4096):
                break
            if controller.sock in readable:
                try:
                    packet = controller.sock.recv(2048)
                except BrokenPipeError as exc:
                    # The controller going away is also EPIPE. A closed stdout,
                    # handled below, is the BrokenPipeError that means hog left.
                    return fail(exc)
                if len(packet) >= 3 and packet[0] == 4 and packet[1] == EVT_LE_META:
                    record(2, struct.pack("<d", time.monotonic()) + packet)
    except (OSError, TimeoutError) as exc:
        if not isinstance(exc, BrokenPipeError):
            return fail(exc)
    finally:
        if started:
            release(controller, borrowed)
        controller.sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
