#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Take the SPECTRUMHOG mark's picture, and write what is made from it.

The mark is a picture kept as pixels: hog/data/logo.png, three tones (the
ground, the hog, the bars). hog/logo.py draws it for the terminal and the
badge from those pixels. Two things carry a copy made from them: the badge
launcher's icon file, and the bitmap of the start screen in the badge app,
which is one file on the badge.

    tools/make_logo.py                          rewrite the icon and the badge app's bitmap from the picture
    tools/make_logo.py --check                  say whether those two are what the picture gives; change nothing
    tools/make_logo.py --from IMAGE             take a new picture first: IMAGE's pixels become the three tones
    tools/make_logo.py --png FILE --height 300  also write the mark as the terminal's default theme shows it

--from needs Pillow (python3-pil) and an image with a dark ground, a light
hog and bars in a strong colour; NOTICE records the picture in use. Nothing else here needs
Pillow.
"""
import argparse
import os
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from hog import badge_canvas, logo, theme, widgets  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ICON = ROOT / "badger" / "icon-spectrumhog.png"
APP = ROOT / "badger" / "spectrumhog.py"
BEGIN = "# --- the mark: tools/make_logo.py writes these lines from hog/data/logo.png ---\n"
END = "# --- end of the mark ---\n"
LIGHT, STRONG = 132, 120            # the least a hog pixel's darkest channel is; the least a bar pixel's channels differ


def icon_png() -> bytes:
    return badge_canvas.png(logo.icon())


def app_block() -> str:
    """The badge app's lines that hold its start screen's bitmap."""
    picture = logo.badge_bitmap()
    height, width = picture.shape
    packed = logo.runs(picture).hex()
    lines = ['    "%s"\n' % packed[at:at + 100] for at in range(0, len(packed), 100)]
    return "%sLOGO_SIZE = (%d, %d)\nLOGO = unhexlify(\n%s)\n%s" % (BEGIN, width, height, "".join(lines), END)


def with_block(source: str) -> str:
    """The badge app's source with its bitmap lines replaced by the picture's."""
    start, end = source.index(BEGIN), source.index(END) + len(END)
    return source[:start] + app_block() + source[end:]


def tones_of(path) -> np.ndarray:
    """An image's pixels as the mark's three tones, cut to what is drawn."""
    from PIL import Image

    rgb = np.asarray(Image.open(path).convert("RGB")).astype(int)
    darkest, spread = rgb.min(axis=2), rgb.max(axis=2) - rgb.min(axis=2)
    tones = np.where(spread > STRONG, logo.BARS, np.where(darkest > LIGHT, logo.HOG, logo.GROUND)).astype(np.uint8)
    rows, columns = np.nonzero(tones)
    if not len(rows):
        raise ValueError("the image has neither a light hog nor bars in a strong colour")
    tones = tones[rows.min():rows.max() + 1, columns.min():columns.max() + 1]
    problem = logo.check(tones)
    if problem:
        raise ValueError(problem)
    return tones


def terminal_png(height: int) -> bytes:
    """The mark as a terminal with pictures shows it in the default theme: a PNG file."""
    colours = (theme.BG, *logo.palette(theme.BG, theme.TEXT, widgets.mark_inks()))
    return logo.encode_png(logo.raster(height, round(height * logo.aspect())), colours)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Take the SPECTRUMHOG mark's picture, and write what is made from it.")
    parser.add_argument("--check", action="store_true",
                        help="compare the icon and the badge app's bitmap with the picture; write nothing")
    parser.add_argument("--from", dest="image", metavar="IMAGE",
                        help="take a new picture: a dark ground, a light hog, bars in a strong colour (needs Pillow)")
    parser.add_argument("--png", metavar="FILE", help="also write the mark as the terminal's default theme shows it")
    parser.add_argument("--height", type=int, default=300, help="the height of --png in pixels (default: %(default)s)")
    args = parser.parse_args(argv)
    if args.height < 1:
        parser.error("--height must be at least 1")
    if args.check and args.image:
        parser.error("--check changes nothing; it cannot take a new picture")
    if args.check:
        stale = [str(path) for path, current in ((ICON, ICON.exists() and ICON.read_bytes() == icon_png()),
                                                 (APP, APP.exists() and APP.read_text() == with_block(APP.read_text())))
                 if not current]
        for path in stale:
            print("%s is not what the picture gives; run tools/make_logo.py" % path)
        if not stale:
            print("%s and %s match the picture" % (ICON, APP))
        return 1 if stale else 0
    if args.image:
        try:
            tones = tones_of(args.image)
        except ImportError:
            parser.error("--from needs Pillow: sudo apt install python3-pil")
        except (OSError, ValueError) as err:
            parser.error("%s: %s" % (args.image, err))
        logo.ART.write_bytes(logo.encode_png(tones))
        for cached in (logo.art, logo.shares, logo.bars, logo.tones, logo.cells):
            cached.cache_clear()
        print("Wrote %s (%dx%d, %d bars)" % (logo.ART, tones.shape[1], tones.shape[0], len(logo.bars())))
    ICON.write_bytes(icon_png())
    print("Wrote %s (%dx%d)" % (ICON, logo.ICON_SIZE, logo.ICON_SIZE))
    APP.write_text(with_block(APP.read_text()))
    print("Wrote the %dx%d bitmap in %s" % (*logo.fit(*logo.BADGE_BOX), APP))
    if args.png:
        Path(args.png).write_bytes(terminal_png(args.height))
        print("Wrote %s (%dx%d)" % (args.png, round(args.height * logo.aspect()), args.height))
    return 0


if __name__ == "__main__":
    sys.exit(main())
