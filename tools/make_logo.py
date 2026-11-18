#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Write the pictures that are drawn from the SPECTRUMHOG mark (hog/logo.py).

The mark is a bitmap in the source. The terminal and the badge draw it from
there; the badge's launcher needs it as a file, and so does anything else
that wants a picture of it.

    tools/make_logo.py                          rewrite badger/icon-spectrumhog.png, the launcher's icon
    tools/make_logo.py --check                  say whether that icon is the one the mark gives; change nothing
    tools/make_logo.py --png FILE --scale 8     write the mark alone, white on black, each pixel 8 wide

After changing the mark, copy its rows into badger/spectrumhog.py as well and
run this tool; the tests fail until the three agree.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog import badge_canvas, logo  # noqa: E402

ICON = Path(__file__).resolve().parents[1] / "badger" / "icon-spectrumhog.png"


def icon_png() -> bytes:
    return badge_canvas.png(logo.icon())


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write the pictures drawn from the SPECTRUMHOG mark.")
    parser.add_argument("--check", action="store_true", help="compare the launcher icon with the mark; write nothing")
    parser.add_argument("--png", metavar="FILE", help="also write the mark alone, white on black")
    parser.add_argument("--scale", type=int, default=8,
                        help="pixels to one of the mark's in --png (default: %(default)s)")
    args = parser.parse_args(argv)
    if args.scale < 1:
        parser.error("--scale must be at least 1")
    if args.check:
        current = ICON.read_bytes() == icon_png() if ICON.exists() else False
        print("%s %s" % (ICON, "matches the mark" if current else "does not match the mark; run tools/make_logo.py"))
        return 0 if current else 1
    ICON.write_bytes(icon_png())
    print("Wrote %s (%dx%d)" % (ICON, logo.ICON_SIZE, logo.ICON_SIZE))
    if args.png:
        Path(args.png).write_bytes(badge_canvas.png(logo.pixels(), args.scale))
        print("Wrote %s (%dx%d)" % (args.png, logo.WIDTH * args.scale, logo.HEIGHT * args.scale))
    return 0


if __name__ == "__main__":
    sys.exit(main())
