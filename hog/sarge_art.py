# SPDX-License-Identifier: GPL-3.0-or-later
"""Small gestures in the original LCD artwork, in eighths of one ink."""
from functools import lru_cache
from pathlib import Path

import numpy as np

from .sarge import ACCESSORIES

ART = Path(__file__).with_name("data") / "sarge.npz"


@lru_cache(maxsize=4)
def clip(name):
    with np.load(ART) as gallery:
        return gallery[name]


def palette(colour):
    return [tuple(round(c * step / 8) for c in colour) for step in range(9)]


def silhouette(scene):
    return scene == 8


def expression(pose, tick):
    """A quick twitch of the rear ear just before the recorded idle blink."""
    face = bytes(pose[:6]).decode("ascii")
    if face.startswith("??o") and tick % 32 in (11, 12):
        return "/" + face[1:]
    return face


def raster(frame, look, routine="", tick=0):
    """Keep the original silhouette, foreground occlusion and walk cycle."""
    scene, pose = frame["scene"], frame["pose"]
    stage = scene & 15
    if routine == "Content" and look not in ACCESSORIES and 10 <= tick % 32 <= 13:
        # In all four resting scenes the rear '?' joins the head at row 42.
        # Bend the tip out, let it spring back, keep the root planted.
        bend = (1, 3, 2, 1)[tick % 32 - 10]
        ear = stage[32:42, 52:66]
        y, x = np.nonzero(silhouette(ear))
        ear[y, x] = 0
        ear[y, x - ((9 - y) * bend + 4) // 9] = 8
    elif bytes(pose[:2]) == b"/^":
        # The original heart floats over the far ear and through the tail
        # of the balloon. Let it rise from the ear being scratched instead.
        sky = stage[:34, 48:112]
        heart = sky == 7
        sky[heart] = 0
        sky[heart[:, ::-1]] = max(0, min(7, 3 * (12 - tick)))
    if look in ACCESSORIES:
        stage[(scene & (1 << look)) != 0] = 8
    if routine == "Sleepy":
        # Echo the original drifting Z on each slow breath, once the
        # first nap clip has finished. Fade it before the next inhale.
        phase = tick % 32
        if 4 <= phase <= 20:
            letter = clip("FieldNap")[phase]["scene"][:34, 48:112] & 15
            sky = stage[:34, 48:112]
            sky[(letter == 4) & (sky != 8)] = min(5, phase - 2, 21 - phase)
    return stage
