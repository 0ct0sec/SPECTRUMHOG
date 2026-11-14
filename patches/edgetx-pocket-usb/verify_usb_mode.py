#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check the real USB header across C/C++ and USB_SERIAL on/off contexts.

Usage: python3 verify_usb_mode.py /path/to/patched/edgetx
Requires native GCC/G++ with LTO support. No network or hardware access.
"""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--cxx", default="c++")
    parser.add_argument("--cc", default="cc")
    args = parser.parse_args()
    header = args.source / "radio/src/hal/usb_driver.h"
    with tempfile.TemporaryDirectory(prefix="pocket-usb-mode-") as directory:
        work = Path(directory)
        (work / "hal").mkdir()
        shutil.copyfile(header, work / "usb_driver.h")
        (work / "hal/serial_port.h").write_text(
            "typedef struct etx_serial_port etx_serial_port_t;\n")
        (work / "definitions.h").write_text('''#ifdef __cplusplus
#define EXTERN_C(x) extern "C" { x; }
#else
#define EXTERN_C(x) x;
#endif
''')
        (work / "peer.cpp").write_text('''#include "usb_driver.h"
static_assert(USB_MAX_MODE == 2);
usbMode peer_mode(int value) { return usbMode(value); }
int peer_limit() { return USB_MAX_MODE; }
''')
        (work / "main.cpp").write_text('''#include "usb_driver.h"
static_assert(USB_MAX_MODE == 3);
static_assert(USB_UNSELECTED_MODE == 0 && USB_JOYSTICK_MODE == 1);
static_assert(USB_MASS_STORAGE_MODE == 2 && USB_SERIAL_MODE == 3);
static_assert(USB_DFU_MODE == 4);
usbMode peer_mode(int);
int peer_limit();
int main() {
  return peer_mode(USB_SERIAL_MODE) != USB_SERIAL_MODE || peer_limit() != 2;
}
''')
        for name, defines in (("main", ["-DUSB_SERIAL"]), ("peer", [])):
            subprocess.run([args.cxx, "-std=c++17", "-flto", "-Wall", "-Wextra",
                            "-Werror", *defines, "-I", str(work), "-c",
                            str(work / (name + ".cpp")), "-o",
                            str(work / (name + ".o"))], check=True)
        subprocess.run([args.cxx, "-flto", "-Werror=odr", str(work / "main.o"),
                        str(work / "peer.o"), "-o", str(work / "verify")], check=True)
        subprocess.run([str(work / "verify")], check=True)
        (work / "check.c").write_text('''#include "usb_driver.h"
#ifdef USB_SERIAL
_Static_assert(USB_MAX_MODE == 3, "serial mode limit");
#else
_Static_assert(USB_MAX_MODE == 2, "storage mode limit");
#endif
_Static_assert(USB_UNSELECTED_MODE == 0 && USB_JOYSTICK_MODE == 1, "mode IDs");
_Static_assert(USB_MASS_STORAGE_MODE == 2 && USB_SERIAL_MODE == 3, "mode IDs");
_Static_assert(USB_DFU_MODE == 4, "mode IDs");
''')
        for defines in ([], ["-DUSB_SERIAL"]):
            subprocess.run([args.cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                            *defines, "-I", str(work), "-c", str(work / "check.c"),
                            "-o", str(work / "check.o")], check=True)
    print("PASS: actual USB header in C/C++, USB_SERIAL on/off; "
          "mode IDs and limits preserved; mixed-context LTO with -Werror=odr")


if __name__ == "__main__":
    main()
