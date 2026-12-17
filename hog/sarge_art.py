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


def _sniff(routine, tick):
    # Two short sniffs, then a pause before the blink.
    return routine in ("Content", "Working", "Happy", "Excited") and tick % 32 in (3, 4, 7, 8)


def hat_tip(look, routine, tick):
    """Lift the far end of the brim, then settle it as he turns."""
    if look == 4 and routine == "Look" and 1 <= tick <= 9:
        return (1, 3, 6, 9, 10, 9, 6, 3, 1)[tick - 1]
    return 0


def moonwalk_step(tick):
    """Four beats at 100 BPM, alternating hooves before the final hop."""
    if tick >= 24:
        return 0
    return -1 if tick % 12 < 6 else 1


def expression(pose, tick, routine=""):
    """Match the sniffs and ear twitch in the punctuation face."""
    face = bytes(pose[:6]).decode("ascii")
    if _sniff(routine, tick):
        return face[:3] + "oo" + face[5]
    if face.startswith("??o") and tick % 32 in (11, 12):
        return "/" + face[1:]
    return face


def raster(frame, look, routine="", tick=0):
    """Keep the original silhouette, foreground occlusion and walk cycle."""
    scene, pose = frame["scene"], frame["pose"]
    stage = scene & 15
    if _sniff(routine, tick):
        # All four idle poses share the same two zeroes. Borrow the round
        # little 'oo' from the end of a scratch, leaving the cheeks alone.
        stage[43:57, 80:102] = clip("EarScritch")[-1]["scene"][44:58, 80:102] & 15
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
        mask = (scene & (1 << look)) != 0
        tilt = hat_tip(look, routine, tick)
        if tilt:
            # The Look brim spans columns 62..97. Pivot on its left edge.
            y, x = np.nonzero(mask)
            stage[y - ((x - 62) * tilt + 17) // 35, x] = 8
        else:
            stage[mask] = 8
    if routine == "Sleepy":
        # Echo the original drifting Z on each slow breath, once the
        # first nap clip has finished. Fade it before the next inhale.
        phase = tick % 32
        if 4 <= phase <= 20:
            letter = clip("FieldNap")[phase]["scene"][:34, 48:112] & 15
            sky = stage[:34, 48:112]
            sky[(letter == 4) & (sky != 8)] = min(5, phase - 2, 21 - phase)
    if routine == "Moonwalk" and (step := moonwalk_step(tick)):
        # Light one paving stone under each step. The foreground stays dark.
        centre = int(pose[7]) + 14 * step
        tile = stage[76:80, centre - 8:centre + 8]
        tile[tile <= 4] = (5, 6, 7, 7, 6, 5)[tick % 6]
    return stage
