# SPDX-License-Identifier: GPL-3.0-or-later
"""Pixel art for Sarge. The sampled LCD scenes supply the sets and choreography."""
from functools import lru_cache

import numpy as np

from . import theme
from .sarge import ACCESSORIES


def palette(colour):
    """Keep the scenery cool and dim, even when Hype cycles through his inks."""
    if theme.current == "grayscale":
        return [(v, v, v) for v in (14, 23, 31, 47, 60, 76, 89, 106,
                                    8, 77, 149, 187, 217, 255, 62, 137, 235, 113, 227, 180)]

    def tint(amount):
        return tuple(round(c + (w - c) * amount) for c, w in zip(colour, theme.WHITE))

    return [
        (13, 23, 39), (16, 30, 47), (21, 39, 57), (33, 54, 74),
        (39, 72, 90), (50, 95, 107), (69, 119, 124), (106, 151, 148),
        (29, 15, 37), tuple((c + d) // 2 for c, d in zip(colour, (37, 8, 56))),
        colour, tint(.35), tint(.67), theme.WHITE, (17, 69, 82), (70, 193, 184),
        (255, 207, 100), (160, 85, 49), (255, 211, 131), (255, 96, 130),
    ]


# 0..7 are the backdrop, 8..17 are Sarge and his wardrobe. Keep floating
# effects separate so a rising heart can't pull the speech pointer with it.
INK = {ch: i for i, ch in enumerate("#dprhwtagb", 8)}
INK["."] = 0
SPARK, HEART = 18, 19


def silhouette(scene):
    return (scene >= INK["#"]) & (scene < SPARK)


def expression(pose, tick):
    """Give the neutral face a brief ear flick between blinks."""
    face = bytes(pose[:6]).decode("ascii")
    if face.startswith("??o") and tick % 32 in (11, 12):
        return "/" + face[1:]
    return face


@lru_cache(maxsize=128)
def _tile(rows):
    return np.array([[INK[ch] for ch in row] for row in rows], dtype=np.uint8)


def _stamp(canvas, x, y, rows, flip=False):
    tile = _tile(rows)
    if flip:
        tile = tile[:, ::-1]
    h, w = tile.shape
    np.copyto(canvas[y:y + h, x:x + w], tile, where=tile != 0)


_BODY = (
    "............###########.........",
    ".........###hhhhhhhhrrr###......",
    ".......##hhwwrrrrrrrrrrrrr##....",
    "......#rhwwrrrrrrrrrrrrrrrrr#...",
    ".....#rhhrrrrrrrrrrrrrrrrrrrr#..",
    "....#rhhrrrrrrrrrrrrrrrrrrrrrr#.",
    "...#prrrrrrrrrrrrrrrrrrrrrrrrr#.",
    "..#prrrrrrrrrrrrrrrrrrrrrrrrrrr#",
    "..#prrrrrrrrrrrrrrrrrrrrrrrrrrr#",
    ".#dprrrpppprrrrrrrrrrrrrrrrpppp#",
    ".#dprrrpppprrrrrrrrrrrrrrrrpppp#",
    ".#dprrrrrrrrrrrrrrrrrrrrrrrrrrp#",
    ".#dppprrrrrrrrrrrrrrrrrrrrrrppd#",
    ".#ddppppprrrrrrrrrrrrrrrrpppdd#.",
    "..#ddpppppppprrrrrrrrrpppddd##..",
    "..#dddppppttttttttttttttttt#....",
    "...#ddddttaaaaaaaaggggaaaat#....",
    "...#dddtaaatttttttgwwgtttt#.....",
    "....#dpppd#dddddd#bggb#ppd#.....",
    "....#drrpd#######dpppd#ppd#.....",
    "....#dpppd#.....#drrpd#ddd#.....",
    "....#dddd#......#dpppd####......",
    ".....####........####...........",
)

_EAR = (
    ".####.....",
    ".#hhr##...",
    "..#rhpr##.",
    "..#rddprr#",
    "..#pdddppr",
    "..#pdddprr",
    "...#pdprrr",
    "....#prrrr",
)
_FOLDED = ("...#####..", ".##hhrrr##", "#rppddddpr", "#pd###dppr", "###...#prr")

_EYES = {
    "o": (".##.", "w###", "####", ".##."),
    "O": (".##.", "ww##", "w###", "####", ".##."),
    "@": (".##.", "ww##", "####", "##w#", ".##."),
    "^": (".##.", "#..#"),
    "-": ("####",),
    "u": ("#..#", ".##."),
    "=": ("####", "....", ".##."),
    "T": ("####", ".##.", ".aa.", ".a.."),
    "x": ("#..#", ".##.", "#..#"),
    "#": ("##..", ".###", "..##"),
    ">": ("##..", "..##", "##.."),
    "*": (".w..", "www.", ".w.."),
}
_MUZZLE = (
    "..dddddddd..",
    ".dhwwhhhhhd.",
    "dhhhhhhhhhhd",
    "dhhhhhhhhhhd",
    "drhhhhhhhhrd",
    ".drrrrrrrrd.",
    "..dddddddd..",
)
_TAIL = (".ppp..", "p..rp.", "p.p.p.", ".ppppp", "....pr")
_WAG = ("......", ".pp...", "p..p.p", "....pr", "......")


@lru_cache(maxsize=128)
def _sprite(face, step):
    """Draw facing right. Mirror the whole pose, including the curl and tag."""
    left, right, eye, nose1, nose2, tail = face
    pig = np.zeros((28, 40), dtype=np.uint8)
    _stamp(pig, 0, 15, _WAG if tail == "~" else _TAIL)
    _stamp(pig, 4, 5, _BODY)
    for far, ear in enumerate((left, right)):
        folded = ear in "v./"
        x = (26 if far else 7) + {"(": -1, ")": 1}.get(ear, 0)
        y = 5 if folded else 0 if ear in "!|" else 1
        _stamp(pig, x, y, _FOLDED if folded else _EAR, far)
    eyes = _EYES.get(eye, _EYES["o"])
    for far, x in enumerate((13, 29)):
        _stamp(pig, x, 12 - len(eyes) // 2, eyes, far and eye in "#>")
    _stamp(pig, 17, 12, _MUZZLE)
    for x, nostril in ((20, nose1), (24, nose2)):
        height = {"o": 1, "O": 3}.get(nostril, 2)
        pig[14:14 + height, x:x + 2] = INK["#"]
    _stamp(pig, 14, 16, ("w..", "ww.", ".ww"))
    _stamp(pig, 29, 16, ("..w", ".ww", "ww."))
    if step:
        # Alternate hoof lifts with both feet planted between steps.
        hoof = pig[-4:, 8:15] if step == 1 else pig[-4:, 20:26]
        hoof[:2] = hoof[2:]
        hoof[2:] = 0
    return pig


def raster(frame, look, routine="", tick=0):
    """Replace the LCD's solid ink with the matching pose, retaining the scenery."""
    scene, pose = frame["scene"], frame["pose"]
    stage = scene & 15
    body = stage == 8
    if not body.any():  # Out of shot during a wrap or a game of hide and seek.
        return stage
    stage[body] = 0

    # The high dots of the set are the gag's own sparks, exclamation
    # marks and floating Z. Send the heart up over the ear being scratched.
    sky = stage[:34, 48:112]
    face = expression(pose, tick)
    if face.startswith("/^"):
        heart = sky == 7
        sky[heart] = 0
        sky[heart[:, ::-1]] = HEART
    else:
        sky[(sky == 7) | (sky == 4)] = SPARK

    right, cx, feet = map(int, pose[6:9])
    if cx >= 224:
        cx -= 256
    step = (0, 1, 0, 2)[tick % 4] if routine in ("Stroll", "Moonwalk", "Wrap") else 0
    pig = _sprite(face, step)
    if not right:
        pig = pig[:, ::-1]

    # The sampler records his feet but not the bob of his head. The Fedora
    # layer gives a second anchor even when the hat is off. CloseUp drops
    # the feet to 79, 88, 100 on its three zoom steps. Far halves the scale
    # at 71, where Hide can also land but keeps a full-sized hat.
    brim = np.flatnonzero((scene & 16).any(axis=1))
    scale = {79: 3, 88: 4, 100: 5}.get(feet, 2)
    if feet == 71 and 0 < len(brim) <= 7:
        scale = 1
    height = len(pig) * scale
    if len(brim):
        height = max(height - 10, min(height + 8, feet - int(brim[-1]) + 5 * scale))
    width = pig.shape[1] * scale
    x, y = cx - width // 2, feet - height
    # Clip after scaling. Never wrap negative slices to the opposite edge.
    left, top = max(0, x), max(0, y)
    target = stage[top:feet, left:max(0, x + width)]
    xx = (np.arange(target.shape[1]) + left - x) // scale
    yy = ((np.arange(len(target)) + top - y + .5) * len(pig) / height).astype(int)
    sprite = pig[yy[:, None], xx]
    np.copyto(target, sprite, where=sprite != 0)

    if look in ACCESSORIES:
        decoration = (scene & (1 << look)) != 0
        if look == 4 and len(brim):
            stage[decoration] = INK["b"]
            band = slice(max(0, brim[-1] - 3 * scale), max(0, brim[-1] - 2 * scale))
            stage[band][decoration[band]] = INK["g"]
        else:
            stage[decoration] = INK["g" if look == 6 else "w"]
    return stage
