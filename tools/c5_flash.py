#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Flash the SPECTRUMHOG firmware onto the XIAO ESP32-C5 from the uConsole.

Why not plain `idf.py flash`: on the uConsole (CM5, dwc2 USB host) the C5 sits
as a full-speed device behind the mainboard's high-speed hub, and the host
stops polling the bulk IN endpoint after a short packet until the host sends
something. The ROM loader's replies then arrive truncated and esptool gives
up with "Packet content transfer stopped". This wrapper drives esptool with a
serial port that sends a harmless SLIP delimiter (0xC0, an empty frame the
loader ignores) whenever a reply goes quiet, which releases the stalled data.

Usage: tools/c5_flash.py [--port /dev/ttyACM0] [--build firmware/build] [--no-stub] [--info]
Run inside an ESP-IDF environment (. ~/esp/esp-idf/export.sh) so esptool is importable.
"""
import argparse
import json
import os
import sys
import time

import serial

FLASH_ERRORS = (OSError,)
try:
    import esptool
    from esptool.cmds import attach_flash, flash_id, reset_chip, run_stub, write_flash
    from esptool.targets import ESP32C5ROM
except ImportError:
    esptool = None
else:
    FLASH_ERRORS += (esptool.FatalError,)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class WakeSerial(serial.Serial):
    """pyserial port that kicks the host's IN polling during silent reads."""

    wake_byte = b"\xc0"
    wake_interval = 0.08
    wakes = 0
    stalls = 0

    def read(self, size=1):
        total = self.timeout
        if total is None or total <= self.wake_interval * 2:
            return super().read(size)
        deadline = time.monotonic() + total
        try:
            data = b""
            woke = False
            while len(data) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.timeout = min(self.wake_interval, remaining)
                chunk = super().read(size - len(data))
                if chunk:
                    data += chunk
                    continue
                if time.monotonic() >= deadline:
                    break
                try:
                    super().write(self.wake_byte)
                    self.wakes += 1
                    if not woke:
                        self.stalls += 1
                        woke = True
                except serial.SerialTimeoutException:
                    pass
            return data
        finally:
            self.timeout = total


def load_build(build):
    """Check local artifacts before resetting a running board into its loader."""
    with open(os.path.join(build, "flasher_args.json")) as stream:
        manifest = json.load(stream)
    settings = {key: manifest["flash_settings"][key] for key in ("flash_freq", "flash_mode")}
    files = sorted((int(addr, 16), os.path.join(build, rel))
                   for addr, rel in manifest["flash_files"].items())
    if not files:
        raise ValueError("build contains no firmware images")
    sector_size = ESP32C5ROM.FLASH_SECTOR_SIZE
    previous_end, previous_path = 0, None
    for address, path in files:
        if address < 0:
            raise ValueError("negative flash address for " + path)
        with open(path, "rb") as stream:
            if not stream.read(1):
                raise ValueError("empty firmware image: " + path)
            size = stream.seek(0, os.SEEK_END)
        # Calling write_flash directly bypasses esptool's CLI overlap check.
        # Each image erases whole sectors and its payload is padded to 4 bytes.
        padded_size = (size + 3) // 4 * 4
        sector_start = address // sector_size * sector_size
        sector_end = (address + padded_size + sector_size - 1) // sector_size * sector_size
        if sector_start < previous_end:
            raise ValueError("flash erase sectors overlap: %s and %s" % (previous_path, path))
        previous_end, previous_path = sector_end, path
    return files, settings


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--port", default="/dev/ttyACM0", help="C5 serial port (default: %(default)s)")
    ap.add_argument("--build", default=os.path.join(ROOT, "firmware", "build"),
                    help="ESP-IDF build directory (default: firmware/build in this checkout)")
    ap.add_argument("--no-stub", action="store_true", help="use the ROM loader only")
    ap.add_argument("--info", action="store_true", help="identify the chip and flash, do not write")
    ap.add_argument("--baud", type=int, default=115200, help="serial baud rate (default: %(default)s)")
    a = ap.parse_args()
    if a.baud <= 0:
        ap.error("--baud must be positive")
    if esptool is None:
        ap.error("esptool not importable: source ~/esp/esp-idf/export.sh first")

    try:
        images = None if a.info else load_build(a.build)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        ap.error("cannot load firmware build: %s" % exc)
    port = WakeSerial(a.port, a.baud, timeout=3, write_timeout=1)
    try:
        return flash(port, a, images)
    finally:
        port.close()


def flash(port, a, images=None):
    if not a.info and images is None:
        images = load_build(a.build)
    t0 = time.time()
    esp = ESP32C5ROM(port, a.baud)
    esp.connect("usb-reset", attempts=10)
    print("connected: %s, MAC %s" % (esp.get_chip_description(), ":".join("%02x" % b for b in esp.read_mac())))
    if not a.no_stub:
        try:
            esp = run_stub(esp)
            print("stub running")
        except Exception as e:  # noqa: BLE001
            print("stub failed (%s); continuing with the ROM loader" % str(e)[:80])
            # A failed greeting can leave the stub running. Reset and sync a
            # fresh ROM connection before issuing any flash commands.
            esp = ESP32C5ROM(port, a.baud)
            esp.connect("usb-reset", attempts=10)
    attach_flash(esp)
    flash_id(esp)
    print("wakes so far: %d (stalled reads: %d)" % (port.wakes, port.stalls))
    if a.info:
        reset_chip(esp, "hard-reset")
        return 0

    files, settings = images
    for addr, path in files:
        print("  0x%06x  %7d bytes  %s" % (addr, os.path.getsize(path), os.path.relpath(path, a.build)))
    write_flash(esp, files, flash_freq=settings["flash_freq"], flash_mode=settings["flash_mode"],
                flash_size="detect", compress=esp.IS_STUB, no_progress=True)
    print("flashed in %.0f s, wakes %d (stalled reads %d)" % (time.time() - t0, port.wakes, port.stalls))
    reset_chip(esp, "hard-reset")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FLASH_ERRORS as e:
        print("FATAL:", e, file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
