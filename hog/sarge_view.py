# SPDX-License-Identifier: GPL-3.0-or-later
"""One square window, in pixels when available and in Sarge's own type elsewhere."""
from functools import lru_cache
from pathlib import Path
import textwrap

import numpy as np

from . import graphics, sixel, theme

ART = Path(__file__).with_name("data") / "sarge.npz"
# Classic RGB565 inks from warhog_ui/include/warhog/palette.hpp.
INKS = (0xF92A, 0xFC30, 0x6E5F, 0xFEA0, 0x77EC, 0xC39F)


@lru_cache(maxsize=4)
def clip(name):
    with np.load(ART) as gallery:
        return gallery[name]


def ink(look, elapsed):
    if theme.current == "grayscale":
        return theme.WHITE
    index = look if look < 4 else 0
    if look == 5:
        index = (0, 1, 3, 4, 2, 5)[int(elapsed / .36) % 6]
    code = INKS[index]
    return (round((code >> 11) * 255 / 31), round(((code >> 5) & 63) * 255 / 63), round((code & 31) * 255 / 31))


def bounds(scr, visiting):
    # A character is typically twice as high as it is wide. Foot supplies
    # actual dimensions. Keep both the header and the notice row accessible.
    cw, ch = scr.cell_px or (1, 2)
    aspect = ch / cw
    h = max(10, min(15 if visiting else 20, scr.h - 2, round((scr.w - 2) / aspect)))
    w = min(scr.w - 2, max(22, round(h * aspect)))
    return (scr.w - w) // 2, (scr.h - h) // 2, w, h


def raster(scene, look):
    levels = scene & 15
    if look in (4, 6, 7):
        levels[(scene & (1 << look)) != 0] = 8
    return levels


def pixels(scr, x, y, w, h, scene, colour):
    cw, ch = scr.cell_px
    scale = min(w * cw / 160, h * ch / 80)
    pw, ph = round(160 * scale), round(80 * scale)
    if pw < 80 or ph < 40:
        return False
    yy = ((np.arange(ph) + .5) * 80 / ph).astype(int)
    xx = ((np.arange(pw) + .5) * 160 / pw).astype(int)
    shades = scene[yy[:, None], xx]
    image = np.zeros((ch * h, cw * w), dtype=np.uint8)
    top, left = (ch * h - ph) // 2, (cw * w - pw) // 2
    image[top:top + ph, left:left + pw] = shades
    palette = [tuple(round(c * step / 8) for c in colour) for step in range(1, 9)]
    return scr.image(x, y, w, h, sixel.encode(image, palette), spill=sixel.rows_covered(image, ch) - h)


def blocks(scr, x, y, w, h, scene, colour):
    """Two inks per sextant cell keep the snout distinct from the scenery."""
    yy = ((np.arange(h * 3) + .5) * 80 / (h * 3)).astype(int)
    xx = ((np.arange(w * 2) + .5) * 160 / (w * 2)).astype(int)
    samples = scene[yy[:, None], xx].reshape(h, 3, w, 2).transpose(0, 2, 1, 3).reshape(h, w, 6)
    high, low = samples.max(axis=2), samples.min(axis=2)
    masks = ((samples * 2 >= (high + low)[:, :, None]) * (1 << np.arange(6))).sum(axis=2)
    palette = [tuple(round(c * step / 8) for c in colour) for step in range(9)]
    for row, col in zip(*np.nonzero(high)):
        scr.cell(x + col, y + row, graphics.sextant(int(masks[row, col])),
                 palette[high[row, col]], palette[low[row, col]])


def glyphs(scr, x, y, w, h, pose, colour, look):
    ears, eye, nose, tail = (bytes(pose[a:b]).decode("ascii") for a, b in ((0, 2), (2, 3), (3, 5), (5, 6)))
    right, px, py = map(int, pose[6:9])
    # Gags take him off the edge of the LCD. Tuck him inside the text frame.
    px = px if px < 224 else px - 256
    cx = x + max(6, min(w - 6, round(px * w / 160)))
    ground = y + h - 1
    if h >= 5:
        dim = tuple(c // 2 for c in colour)
        scr.hline(x, ground, w, "─", dim)
        scr.put(x + 2, y + 1, "·  +", dim)
        scr.put(x + w - 5, y, "· *", dim)
        ground -= 1
    base = max(y + 2, ground - max(0, 74 - py) * h // 80)
    if look in (4, 6, 7) and base - 3 >= y:
        scr.put(cx - 3, base - 3, "▄███▄" if look == 4 else "* * *", colour)
    scr.put(cx - 3, base - 2, ears[0] + "    " + ears[1], colour, theme.BLACK, True)
    face = f" {eye}  {nose} " if right else f" {nose}  {eye} "
    scr.put(cx - 4, base - 1, face.center(8), theme.BLACK, colour, True)
    scr.put(cx - 4, base, "▀██████▀", colour, theme.BLACK)
    scr.put(cx - 5 if right else cx + 4, base, tail, colour, theme.BLACK)


def draw(app, now):
    scr, pet = app.scr, app.sarge
    pet.tick(now)
    pet.comment(app, now)
    c = pet.care
    visiting = pet.until is not None
    x, y, w, h = pet.bounds = bounds(scr, visiting)
    pet.targets.clear()
    bg = theme.OVERLAY_BG
    scr.box(x, y, w, h, theme.OVERLAY_BORDER, bg, title="SGT. WARHOG", title_fg=theme.OVERLAY_TITLE, shadow=True)

    def center(row, text, fg=theme.TEXT, bold=False):
        scr.put(x + (w - len(text)) // 2, row, text, fg, bold=bold)

    def buttons(row, items, size=0):
        width = sum(max(size, len(label)) for _, label in items) + len(items) - 1
        left = x + (w - width) // 2
        for key, label in items:
            label = label.ljust(size)
            if large and not visiting:
                scr.put(left, row, label[0], theme.SELECT_FG, theme.SELECT_BG, True)
                scr.put(left + 1, row, label[1:], theme.TEXT)
            else:
                scr.put(left, row, label, theme.SELECT_FG, theme.SELECT_BG, True)
            for col in range(left, left + len(label)):
                pet.targets[col, row] = key
            left += len(label) + 1

    large = w >= 34 and h >= 16
    room = w - 2
    # Balance the setup and punchline. No single-word orphan against the border.
    width = max(20, room - 4)
    speech = textwrap.wrap(pet.line, width)
    while width > 20 and len(speech) > 1:
        width -= 1
        balanced = textwrap.wrap(pet.line, width)
        if len(balanced) > len(speech):
            break
        speech = balanced
    controls = 1 if visiting else 5 if large else 2
    # On a ten-row terminal window the caption doubles as the bottom border.
    space = h - 2 - controls - max(2, len(speech))
    picture = space - 1 if space >= 4 else space
    elapsed = max(0., now - pet.since)
    colour = ink(c.look, elapsed)
    frames = clip(pet.routine)
    frame = int(elapsed * 10)
    if pet.routine == pet.mood:
        frames = frames.reshape(4, -1)[0]
    elif frame >= len(frames):
        frame -= len(frames)
        biome = frames[-1]["pose"][9]
        frames = clip(pet.mood).reshape(4, -1)[biome]
    current = frames[frame % len(frames)]
    scr.fill(x + 1, y + 1, room, picture, bg=theme.BLACK)
    scene = raster(current["scene"], c.look)
    if not (scr.sixel and scr.cell_px and pixels(scr, x + 1, y + 1, room, picture, scene, colour)):
        if room >= 34 and picture >= 8:
            blocks(scr, x + 1, y + 1, room, picture, scene, colour)
        else:
            glyphs(scr, x + 1, y + 1, room, picture, current["pose"], colour, c.look)
    pet.picture = picture

    line = y + picture + 1
    caption = (pet.warning or pet.caption)[:room]
    if space > picture:
        if caption:
            center(line, caption, theme.CYAN, True)
        line += 1
    for i, words in enumerate(speech):
        center(line + i, words, theme.OVERLAY_TITLE)
    bottom = y + h - 1
    if visiting:
        buttons(bottom - 1, [("O", " O Care "), ("ESC", " Esc Back ")])
    else:
        if large:
            center(bottom - 5, f"{c.rank} · Bond {c.bond} · Tin {c.tin}/3", theme.CYAN, True)
            meters = [name + " " + "▰" * v + "▱" * (5 - v)
                      for name, v in (("Chow", c.chow), ("Joy", c.spirit), ("Rest", c.energy))]
            center(bottom - 4, " ".join(meters), theme.LIME)
        if pet.hunt:
            buttons(bottom - 2, [("p", "p Cancel")])
            buttons(bottom - 1, [(str(i), f"{i} Dig") for i in range(1, 4)])
        elif large:
            buttons(bottom - 2, [("f", "f Feed"), ("p", "p Play"), ("n", "n Nap"), ("s", "s Snack")], 7)
            buttons(bottom - 1, [("e", "e Ear"), ("t", "t Trick"), ("l", "l Look"),
                                  ("v", "v " + ("Visits" if c.visits else "Quiet"))], 7)
        else:
            center(bottom - 2, f"F{c.chow} J{c.spirit} E{c.energy} T{c.tin} B{c.bond}", theme.LIME)
            buttons(bottom - 1, [("f", "f Feed"), ("p", "p Play"), ("n", "n Nap")])
        hint = caption if space == picture and caption else " ? keys · Esc back "
        left = x + (w - len(hint)) // 2
        scr.put(left, bottom, hint, theme.OVERLAY_TITLE, bg)
        if hint.startswith(" ?"):
            for col in range(len(hint)):
                pet.targets[left + col, bottom] = "?" if col < 8 else "ESC"
