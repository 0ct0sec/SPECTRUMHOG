# SPDX-License-Identifier: GPL-3.0-or-later
"""One square window, in pixels when available and in Sarge's own type elsewhere."""
from functools import lru_cache
from pathlib import Path
import textwrap

import numpy as np

from . import graphics, sixel, theme, widgets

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


@lru_cache(maxsize=64)
def _speech(line, width):
    """Balance lines without adding a row for the sake of a short last word."""
    rows = textwrap.wrap(line, width)
    for limit in range(width - 1, 11, -1):
        shorter = textwrap.wrap(line, limit)
        if len(shorter) > len(rows):
            break
        rows = shorter
    return rows


def _obstacles(app):
    """Summed-area table of the receiver frame before we draw over it."""
    scr = app.scr
    weights = np.zeros((scr.h + 1, scr.w + 1), dtype=int)
    for y, row in enumerate(scr.cells, 1):
        for x, (ch, fg, bg, bold) in enumerate(row, 1):
            if bg == theme.SELECT_BG or fg == theme.ALERT:
                weights[y, x] = 100
            elif ch.isalnum() or ch in "▲◆>":
                weights[y, x] = 12 if bold else 5
    # Pixel traces don't have text cells. Keep the loudest peak and the
    # tuning cursor in view even if the driver drew them entirely in sixel.
    if app._plot:
        x, y, w, h, start, end = app._plot
        if end > start:
            marks = [app.state.centre_mhz]
            if app.signals:
                marks.append(max(app.signals, key=lambda p: p.level_db).mhz)
            for mhz in marks:
                if start <= mhz <= end:
                    col = x + round((mhz - start) / (end - start) * (w - 1))
                    weights[y + 1:y + h + 1, col:col + 3] += 18
    return weights.cumsum(0).cumsum(1)


def _portraits(scr, visiting):
    """Leave room for the longest reply on at least one side of each square."""
    cw, ch = scr.cell_px or (1, 2)
    height = scr.h - 6  # header, mode, readout above. Peak, status, keys below.
    for stacked in (False, True):
        limit = scr.w - (2 if stacked else 23)
        space = height - (4 if stacked else 0)
        if space < 6:
            continue
        largest = min(14 if visiting else 18, space, max(6, round(limit * cw / ch)))
        for h in range(largest, max(5, largest - 5), -2):
            w = min(limit, max(15, round(h * ch / cw)))
            for i in range(5):
                dx = round((limit - w) * i / 4)
                for j in range(5):
                    dy = round((space - h) * j / 4)
                    yield 1 + dx, 3 + dy + (4 if stacked else 0), w, h
                    yield scr.w - 1 - w - dx, scr.h - 3 - h - dy, w, h


def _balloons(scr, box, line):
    x, y, w, h = box
    # The balloon straddles the top rail. Its tail reaches into the scene.
    rows = _speech(line, 32)
    bw, bh = max(map(len, rows)) + 4, len(rows) + 2
    if y + 1 - bh >= 3:
        for shift in (bw // 4, 0, -(bw // 4)):
            bx = max(1, min(scr.w - 1 - bw, x + (w - bw) // 2 + shift))
            yield (bx, y + 1 - bh, bw, bh), "above", rows
    # Short screens can still put the words outside the picture.
    for side, space in (("right", scr.w - x - w - 1), ("left", x - 1)):
        if space < 21:
            continue
        rows = _speech(line, min(32, space - 4))
        bw, bh = max(map(len, rows)) + 4, len(rows) + 2
        bx = x + w if side == "right" else x - bw
        for offset in (0, (h - bh) // 3, (h - bh) // 2):
            by = min(scr.h - 3 - bh, max(3, y + offset))
            yield (bx, by, bw, bh), side, rows


def _layout(app, visiting, face_right=True):
    """Pin the portrait until resize. Reconsider the balloon with each line."""
    scr, pet = app.scr, app.sarge
    size = scr.w, scr.h, scr.cell_px, visiting
    fixed = pet.layout and pet.layout[0] == size
    if fixed and pet.layout[1] == pet.line:
        return pet.layout[2]
    area = _obstacles(app)

    def cost(box):
        x, y, w, h = box
        return area[y + h, x + w] - area[y + h, x] - area[y, x + w] + area[y, x]

    boxes = [pet.bounds] if fixed else dict.fromkeys(_portraits(scr, visiting))
    best = float("inf")
    for box in boxes:
        x, y, w, h = box
        # Favour a large, central portrait when the background is clear.
        base = cost(box) - 42 * h + abs(scr.w - 2 * x - w) + 2 * abs(scr.h - 2 * y - h)
        for bubble, side, rows in _balloons(scr, box, pet.line):
            score = base + 3 * cost(bubble) + len(rows) * 4
            if side != "above":
                score += 200 if (side == "right") == face_right else 300
            if score < best:
                best = score
                placement = box, bubble, side, rows
    pet.layout = size, pet.line, placement
    return placement


def _head(pose, scene, box, side, cell):
    """Project the facing head into terminal coordinates, including letterboxing."""
    x, y, w, h = box
    right, px = map(int, pose[6:8])
    px = px if px < 224 else px - 256
    width = scene.shape[1]
    # The bright ink belongs to Sarge and his hat. Find the silhouette
    # immediately over the snout, even when he crouches or jumps.
    cx = px - (160 - width) // 2
    head = max(0, min(width - 1, cx + (18 if right else -18)))
    yy, xx = np.nonzero(scene == 8)
    if len(xx):
        near = yy[abs(xx - head) <= 5]
        top = int(near.min() if len(near) else yy.min())
        if side == "above":
            head_y = top - 2
        else:
            head_y = min(top + 10, int(yy.max()))
            band = xx[abs(yy - head_y) <= 4]
            if len(band):
                head = int(band.max()) + 3 if side == "right" else int(band.min()) - 3
    else:
        head_y = 20  # Between entrances, aim at the edge he left by.
    sx, sy = w / width, h / 80
    if cell:
        cw, ch = cell
        scale = min(sx * cw, sy * ch)
        sx, sy = scale / cw, scale / ch
    tx = x + w / 2 + (head - width / 2) * sx
    ty = y + h / 2 + (head_y - 40) * sy
    return max(x + .5, min(x + w - .5, tx)), max(y + .5, min(y + h - .5, ty))


def _pixel_balloon(scr, box, side, tip, colour, paper, sleepy):
    """A transparent sixel border and pointer over terminal lettering and sprite."""
    x, y, w, h = box
    cw, ch = scr.cell_px
    tx, ty = tip
    left, top = min(x, int(tx)), min(y, int(ty))
    cols, rows = max(x + w, int(tx) + 1) - left, max(y + h, int(ty) + 1) - top
    sheet = np.zeros((rows * ch, cols * cw), dtype=np.uint8)
    bx, by = (x - left) * cw, (y - top) * ch
    bw, bh = w * cw, h * ch
    tx, ty = int((tx - left) * cw), int((ty - top) * ch)
    pen = max(2, cw // 3)
    # Stepped corners and one continuous ink outline, open at the tail.
    yy, xx = np.ogrid[:bh, :bw]
    dx, dy = np.minimum(xx, bw - 1 - xx), np.minimum(yy, bh - 1 - yy)
    border = sheet[by:by + bh, bx:bx + bw]
    border[(dx < pen) | (dy < pen) | (dx + dy < cw + pen)] = 1
    border[dx + dy < cw] = 3
    if side == "above":
        base = max(bx + 2 * cw, min(bx + bw - 2 * cw, tx - 2 * cw))
        edge, end, across = by + bh - pen, ty, tx
        layer = sheet
    else:
        base = by + bh // 2
        edge = bx + bw - pen if side == "left" else bx + pen - 1
        end, across = tx, ty
        layer = sheet.T
    length = max(1, abs(end - edge))
    sign = 1 if end > edge else -1
    if sleepy:
        # The sleeping pig thinks in progressively smaller bubbles.
        for t, radius in ((.25, cw), (.56, cw * .65), (.84, cw * .35)):
            yy, xx = np.ogrid[:layer.shape[0], :layer.shape[1]]
            radius = min(radius, length / 8)
            distance = (yy - edge - t * (end - edge)) ** 2 + (xx - base - t * (across - base)) ** 2
            layer[distance <= radius ** 2] = 1
            if radius > pen:
                layer[distance < (radius - pen) ** 2] = 2
    else:
        for step in range(length + 1):
            t = step / length
            centre = base + t * (across - base)
            radius = (1 - t) * 1.65 * cw
            lo, hi = round(centre - radius), round(centre + radius)
            row = layer[edge + sign * step]
            row[max(0, lo - pen):hi + pen] = 1
            row[max(0, lo):hi] = 2
    return scr.image(left, top, cols, rows, sixel.encode(sheet, [colour, paper, theme.BLACK]),
                     spill=sixel.rows_covered(sheet, ch) - rows)


def _balloon(scr, box, side, rows, tip, colour, sleepy, pixels, visible):
    x, y, w, h = box
    paper = tuple(c // 8 for c in colour)
    scr.fill(x, y, w, h, bg=paper)
    for i, words in enumerate(rows):
        # Reserve the whole line so the lettering never shifts while he speaks.
        scr.put(x + (w - len(words)) // 2, y + 1 + i, words[:max(0, visible)], theme.WHITE, paper, True)
        visible -= len(words)
    if pixels and _pixel_balloon(scr, box, side, tip, colour, paper, sleepy):
        return
    style = dict(theme.SINGLE, tl="╭", tr="╮", bl="╰", br="╯")
    scr.box(x, y, w, h, colour, style=style)
    tx, ty = map(int, tip)
    if side == "above":
        sx, sy = max(x + 2, min(x + w - 3, tx - 2)), y + h - 1
    else:
        sx = x + w - 1 if side == "left" else x
        sy = min(y + h - 2, max(y + 1, ty))
    if side == "above" and not sleepy:
        # Three subrows per character keep the pointer continuous on a
        # terminal without pixels, even as the head moves sideways.
        length = 3 * (ty - sy) + 1
        for row in range(sy, ty + 1):
            masks = {}
            for sub in range(3):
                t = (3 * (row - sy) + sub) / length
                if t > 1:
                    break
                centre = sx + (tx - sx) * t
                radius = 2 * (1 - t)
                for col in range(round(2 * (centre - radius)), round(2 * (centre + radius)) + 1):
                    masks[col // 2] = masks.get(col // 2, 0) | 1 << (sub * 2 + col % 2)
            for col, mask in masks.items():
                scr.cell(col, row, graphics.sextant(mask), colour, theme.BLACK, True)
        return
    length = max(abs(tx - sx), abs(ty - sy), 1)
    for step in range(length + 1):
        col = sx + round((tx - sx) * step / length)
        row = sy + round((ty - sy) * step / length)
        if sleepy:
            mark = "○" if step < length // 2 else "·"
        elif not step:
            mark = "┤" if side == "right" else "├"
        elif step == length:
            mark = "◂" if side == "right" else "▸"
        else:
            mark = "━"
        scr.cell(col, row, mark, colour, theme.BLACK, True)


def _controls(app, now):
    scr, pet = app.scr, app.sarge
    # A notice replaces the key bar. Don't leave invisible click targets.
    if app.toast and now < app.toast_until:
        return
    if pet.hunt:
        items = [("1", "Dig"), ("2", "Dig"), ("3", "Dig"), ("p", "Stop")]
    else:
        items = [("f", "Feed"), ("p", "Play"), ("n", "Nap"), ("s", "Snack"),
                 ("e", "Ear"), ("t", "Trick"), ("l", "Look"),
                 ("v", "Visits" if pet.care.visits else "Quiet"), ("Space", "Poke")]
    compact = scr.w < 50
    tail = [("?", "All"), ("Esc", "Out")] if compact else [("?", "Keys"), ("Esc", "Back")]
    targets = {}
    widgets.draw_menu_bar(scr, scr.h - 1, items, tail_items=tail,
                          gap=1 if scr.w < 90 else 2, targets=targets)
    for key, columns in targets.items():
        for col in columns:
            pet.targets[col, scr.h - 1] = key.upper() if len(key) > 1 else key


REVEAL = .65


def _materialize(scene, age):
    """Light scattered tiles, then resolve the mosaic to the original pixels."""
    if age >= REVEAL:
        return scene
    block = (16, 10, 8, 5, 4, 2)[int(age / REVEAL * 6)]
    tiles = scene.reshape(80 // block, block, 160 // block, block)
    levels = np.rint(tiles.mean(axis=(1, 3))).astype(np.uint8)
    y, x = np.indices(levels.shape)
    levels[(x * 37 + y * 17 + x * y * 3) % 31 > 9 + age * 55] = 0
    return levels.repeat(block, axis=0).repeat(block, axis=1)


def raster(scene, look):
    levels = scene & 15
    if look in (4, 6, 7):
        levels[(scene & (1 << look)) != 0] = 8
    return levels


def pixels(scr, x, y, w, h, scene, colour):
    cw, ch = scr.cell_px
    width = scene.shape[1]
    scale = min(w * cw / width, h * ch / 80)
    pw, ph = round(width * scale), round(80 * scale)
    if pw < 80 or ph < 40:
        return False
    yy = ((np.arange(ph) + .5) * 80 / ph).astype(int)
    xx = ((np.arange(pw) + .5) * width / pw).astype(int)
    shades = scene[yy[:, None], xx]
    image = np.zeros((ch * h, cw * w), dtype=np.uint8)
    top, left = (ch * h - ph) // 2, (cw * w - pw) // 2
    image[top:top + ph, left:left + pw] = shades
    palette = [tuple(round(c * step / 8) for c in colour) for step in range(1, 9)]
    return scr.image(x, y, w, h, sixel.encode(image, palette), spill=sixel.rows_covered(image, ch) - h)


def blocks(scr, x, y, w, h, scene, colour):
    """Two inks per sextant cell keep the snout distinct from the scenery."""
    yy = ((np.arange(h * 3) + .5) * 80 / (h * 3)).astype(int)
    xx = ((np.arange(w * 2) + .5) * scene.shape[1] / (w * 2)).astype(int)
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
    return cx, base


def draw(app, now):
    scr, pet = app.scr, app.sarge
    pet.tick(now)
    pet.comment(app, now)
    c = pet.care
    visiting = pet.until is not None
    age = REVEAL if pet.arrived_at is None else max(0., now - pet.arrived_at)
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
    pet.bounds, bubble, side, rows = _layout(app, visiting, current["pose"][6])
    x, y, w, h = pet.bounds
    pet.targets.clear()
    bg = theme.OVERLAY_BG
    title = "SGT. WARHOG"
    scr.box(x, y, w, h, theme.OVERLAY_BORDER, bg, title="" if side == "above" else title,
            title_fg=theme.OVERLAY_TITLE)
    room, picture = w - 2, h - 2
    scr.fill(x + 1, y + 1, room, picture, bg=theme.BLACK)
    scene = _materialize(raster(current["scene"], c.look), age)
    # Frame the pig closely in the square, keeping the wide stage for
    # routines that actually use its edges.
    if pet.routine not in ("Stroll", "Lurk", "Peek", "Wrap", "CloseUp", "Far", "Hide"):
        scene = scene[:, 28:-28]
    stage = x + 1, y + 1, room, picture
    pixel_art = scr.sixel and scr.cell_px and pixels(scr, *stage, scene, colour)
    if pixel_art or age < REVEAL or (room >= 20 and picture >= 9):
        if not pixel_art:
            blocks(scr, *stage, scene, colour)
        tip = _head(current["pose"], scene, stage, side, scr.cell_px if pixel_art else None)
    else:
        cx, base = glyphs(scr, *stage, current["pose"], colour, c.look)
        if side == "above":
            tip = cx + (2 if current["pose"][6] else -2), max(y + 1, base - 4)
        else:
            tip = cx + (4 if side == "right" else -5), base - 1
    pet.picture = picture
    bottom = y + h - 1
    if pet.warning:
        warning = pet.warning if w >= len(pet.warning) + 2 else "RAM only"
        scr.put(x + (w - len(warning)) // 2, bottom, warning, theme.YELLOW, bg, True)
    elif visiting:
        hint = " O Care  Esc " if w < 20 else " O Care  Esc Back "
        if side == "above" and w >= 27:
            hint = " " + title + "  O Care  Esc "
        left = x + (w - len(hint)) // 2
        scr.put(left, bottom, hint, theme.OVERLAY_TITLE, bg, True)
        for i in range(len(hint)):
            pet.targets[left + i, bottom] = "O" if i < hint.index("Esc") else "ESC"
    elif side == "above":
        scr.put(x + (w - len(title) - 2) // 2, bottom, " " + title + " ", theme.OVERLAY_TITLE, bg, True)
    if not visiting:
        _controls(app, now)
    pet.bubble = bubble if age >= REVEAL else None
    if pet.bubble:
        visible = len(pet.line) if pet.arrived_at is None else int((age - REVEAL) * 44)
        _balloon(scr, bubble, side, rows, tip, colour, pet.mood == "Sleepy", pixel_art, visible)
