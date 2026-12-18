# SPDX-License-Identifier: GPL-3.0-or-later
"""One square window, in pixels when available and in Sarge's own type elsewhere."""
from functools import lru_cache
import math
import re
import textwrap

import numpy as np

from . import graphics, sarge_art, sixel, theme, widgets
from .sarge import REVEAL
from .sarge_art import clip

# Classic RGB565 inks from warhog_ui/include/warhog/palette.hpp.
INKS = (0xF92A, 0xFC30, 0x6E5F, 0xFEA0, 0x77EC, 0xC39F)
MAX_TAIL = 3.5  # Column widths, including the sideways reach.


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
    """Use the fewest rows, then balance their lengths around natural stops."""
    # Keep readings such as "2445.320 MHz" together and restore ordinary
    # spaces for the terminal. Never break a word just to centre the text.
    line = re.sub(r"(?<=\d) (?=(?:MHz|Hz|dB|s|baud)\b)", "\u00a0", line)
    words = line.split(" ")
    # Each entry holds the best wrap from this word to the end. Include
    # the last row in the cost to avoid leaving a single word there.
    best = {len(words): (0, 0, [])}
    for start in reversed(range(len(words))):
        choices = []
        for end in range(start + 1, len(words) + 1):
            row = " ".join(words[start:end])
            if len(row) > width:
                break
            count, cost, rest = best[end]
            slack = width - len(row)
            stop = row.endswith((".", "!", "?"))
            choices.append((count + 1, cost + slack ** 2 - (width if stop else 0), [row, *rest]))
        if not choices:  # A single word exceeds the entire balloon.
            return textwrap.wrap(line.replace("\u00a0", " "), width)
        best[start] = min(choices)
    return [row.replace("\u00a0", " ") for row in best[0][2]]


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


def _portrait_height(scr, visiting):
    """Half the old square, before rounding to whole terminal rows."""
    return min(7 if visiting else 9, max(6, (scr.h - 9) / 2))


def _layout(app, visiting):
    """Pin the square until resize. Let speech use full-size terminal cells."""
    scr, pet = app.scr, app.sarge
    size = scr.w, scr.h, scr.cell_px, visiting
    pinned = pet.layout and pet.layout[0] == size
    if pinned and pet.layout[1] == pet.line:
        return pet.layout[2]

    # Half of the original 14/18-row portraits. Leave at least four rows
    # inside for the hat, ears, snout and feet, even on a 40×12 terminal.
    cw, ch = scr.cell_px or (1, 2)
    height = scr.h - 6  # header, mode, readout above. Peak, status, keys below.
    h = math.ceil(_portrait_height(scr, visiting))
    above = height >= h + 5  # three lines plus the balloon outline
    # Keep both corners around the name. Beside it, leave at least 17
    # letters plus four columns for speech padding and its outline.
    w = min(max(13, round(h * ch / cw)), scr.w - 2 - (0 if above else 21))
    room = scr.w - 2 if above else scr.w - w - 2
    rows = _speech(pet.line, min(32, room - 4))
    bw, bh = max(map(len, rows)) + 4, len(rows) + 2

    def balloon(box):
        x, y, w, h = box
        if above:
            left = max(1, min(scr.w - 1 - bw, x + (w - bw) // 2))
            return left, y - bh, bw, bh
        return x + w, y + (h - bh + 1) // 2, bw, bh

    if pinned:
        box = pet.bounds
    else:
        pet.pointer = None
        area = _obstacles(app)

        def covered(rect):
            x, y, w, h = rect
            return area[y + h, x + w] - area[y + h, x] - area[y, x + w] + area[y, x]

        def score(box):
            x, y, w, h = box
            caption = balloon(box)
            bx, _, bw, _ = caption
            # Avoid covering readings with either part of the overlay. Keep
            # the speech centred on its speaker if two spots are equally clear.
            offset = abs(2 * x + w - 2 * bx - bw) if above else 0
            return (covered(box) + covered(caption) + offset
                    + abs(scr.w - 2 * x - w) + abs(scr.h - 2 * y - h))

        # Reserve space for the next reply and one row of lift on zoom.
        dx = scr.w - 2 - w - (0 if above else min(36, room))
        dy = height - h
        headroom = min(6, dy) if above else 0
        boxes = ((1 + round(dx * i / 8), 3 + headroom + round((dy - headroom) * j / 4), w, h)
                 for i in range(9) for j in range(5))
        box = min(boxes, key=score)
    placement = box, balloon(box), "above" if above else "right", rows
    pet.bubble = None  # Don't glide from another reply or terminal size.
    pet.layout = size, pet.line, placement
    return placement


def _head(pose, scene, box, side, cell):
    """Project the facing head into terminal coordinates, including letterboxing."""
    x, y, w, h = box
    right, px = map(int, pose[6:8])
    px = px if px < 224 else px - 256
    width = scene.shape[1]
    # Aim above the snout, ignoring scenery and floating effects.
    cx = px - (160 - width) // 2
    # The recorded feet descend as the LCD switches magnification. Track
    # the front ear outwards too, so the tip never runs down his forehead.
    reach = {71: 9, 79: 26, 88: 34, 100: 39}.get(int(pose[8]), 18)
    head = max(0, min(width - 1, cx + (reach if right else -reach)))
    yy, xx = np.nonzero(sarge_art.silhouette(scene))
    if not len(xx):
        return None  # The line stays readable while he walks out of shot.
    # Clear the whole silhouette, even when the brim sticks past the ear
    # or only the back half of a departing pig is still in the window.
    top = int(yy.min())
    if side == "above":
        head = max(int(xx.min()), min(int(xx.max()), head))
        head_y = top - 3
    else:
        head = int(xx.max()) + 3
        head_y = min(top + 14, int(yy.max()))
    sx, sy = w / width, h / 80
    if cell:
        cw, ch = cell
        scale = min(sx * cw, sy * ch)
        sx, sy = scale / cw, scale / ch
    tx = x + w / 2 + (head - width / 2) * sx
    ty = y + h + (head_y - 80) * sy
    # He can fill the very first row or walk right off the last column.
    # In those cases the tip must stop at the edge, outside the picture.
    if side == "right":
        return min(x + w, tx), max(y + .5, min(y + h - .5, ty))
    return max(x + .5, min(x + w - .5, tx)), max(y, ty)


def _place(scr, bubble, side, head, routine, tick, previous):
    """Keep long replies steady. Let short ones follow a walk or a turn."""
    bx, by, bw, bh = bubble
    if side == "right":
        if head:
            by = max(3, min(scr.h - 3 - bh, round(head[1] - bh / 2)))
            if previous:
                by = max(previous[1] - 1, min(previous[1] + 1, by))
        return bx, by, bw, bh
    if routine == "CloseUp":
        # Rise a row as he leans in, settle as the original zoom reverses.
        if 3 <= tick < len(clip(routine)) - 3:
            by = max(3, by - 1)
    else:
        if head:
            inset = min(4, bw / 2)
            bx = round(max(head[0] + inset - bw, min(head[0] - inset, bx)))
        if previous:
            bx = max(previous[0] - 2, min(previous[0] + 2, bx))
    return max(1, min(scr.w - 1 - bw, bx)), by, bw, bh


def _tail(box, side, head, cell):
    """Attach to the straight part of the near edge. Limit the diagonal too."""
    x, y, w, h = box
    tx, ty = head
    cw, ch = cell or (1, 2)
    aspect = ch / cw
    if side == "above":
        # Lean out from the middle, mirroring the curve when he changes sides.
        lean = max(-1.5, min(1.5, (tx - x - w / 2) / 2))
        inset = min(3, w / 2)
        sx = max(x + inset, min(x + w - inset, tx - lean))
        sy = y + h
    else:
        sx = x
        inset = min(3 / aspect, h / 2)
        sy = max(y + inset, min(y + h - inset, ty - .4))
    # Measure in column widths so a tall font doesn't stretch the point.
    dx, dy = tx - sx, ty - sy
    scale = MAX_TAIL / max(MAX_TAIL, math.hypot(dx, dy * aspect))
    return (sx, sy), (sx + dx * scale, sy + dy * scale)


def _pixel_balloon(scr, box, side, tip, colour, paper, sleepy):
    """A transparent sixel border and pointer over terminal lettering and sprite."""
    x, y, w, h = box
    cw, ch = scr.cell_px
    if tip is not None:
        (sx, sy), (tx, ty) = _tail(box, side, tip, scr.cell_px)
    else:
        tx, ty = x, y
    left, top = min(x, int(tx)), min(y, int(ty))
    cols, rows = max(x + w, int(tx) + 1) - left, max(y + h, int(ty) + 1) - top
    sheet = np.zeros((rows * ch, cols * cw), dtype=np.uint8)
    bx, by = (x - left) * cw, (y - top) * ch
    bw, bh = w * cw, h * ch
    tx, ty = math.ceil((tx - left) * cw), int((ty - top) * ch)
    pen = max(2, cw // 3)
    if tip is not None and side == "above":
        # Tuck a very short point into the lower padding at maximum zoom.
        ty -= 1
        if ty < by + bh + cw:
            bh = max(bh - ch // 2, ty - by - cw)
            sheet[by + bh:by + h * ch, bx:bx + bw] = 3
    # Stepped corners and one continuous ink outline, open at the tail.
    yy, xx = np.ogrid[:bh, :bw]
    dx, dy = np.minimum(xx, bw - 1 - xx), np.minimum(yy, bh - 1 - yy)
    border = sheet[by:by + bh, bx:bx + bw]
    border[(dx < pen) | (dy < pen) | (dx + dy < cw + pen)] = 1
    border[dx + dy < cw] = 3
    if tip is not None:
        base = round((sx - left) * cw) if side == "above" else round((sy - top) * ch)
        edge = by + bh - pen if side == "above" else bx + pen - 1
        layer, end, across = (sheet, ty, tx) if side == "above" else (sheet.T, tx, ty)
        _pixel_tail(layer, edge, base, end, across, cw, pen, sleepy)
    return scr.image(left, top, cols, rows, sixel.encode(sheet, [colour, paper, theme.BLACK]),
                     spill=sixel.rows_covered(sheet, ch) - rows)


def _pixel_tail(layer, edge, base, end, across, cw, pen, sleepy):
    length = max(1, abs(end - edge))
    sign = 1 if end > edge else -1
    if sleepy:
        # The sleeping pig thinks in progressively smaller bubbles.
        for t, factor in ((.28, 1.), (.64, .65), (.9, .35)):
            yy, xx = np.ogrid[:layer.shape[0], :layer.shape[1]]
            radius = min(cw, length / 6) * factor
            distance = (yy - edge - t * (end - edge)) ** 2 + (xx - base - t * (across - base)) ** 2
            layer[distance <= radius ** 2] = 1
            if radius > pen:
                layer[distance < (radius - pen) ** 2] = 2
    else:
        for step in range(length + 1):
            t = step / length
            # A short pointer tucks in as the head comes up to meet it.
            centre = base + t * (.65 + .35 * t) * (across - base)
            radius = (1 - t) ** 1.3 * min(1.35 * cw, length * .35)
            lo, hi = round(centre - radius), round(centre + radius)
            row = layer[edge + sign * step]
            stroke = min(pen, length - step + 1)
            row[max(0, lo - stroke):hi + stroke] = 1
            row[max(0, lo):hi] = 2


def _balloon(scr, box, side, rows, tip, colour, sleepy, pixels, visible):
    x, y, w, h = box
    paper = tuple(c // 8 for c in colour)
    scr.fill(x, y, w, h, bg=paper)
    pad = (h - len(rows)) // 2
    if not pixels:
        style = dict(theme.SINGLE, tl="╭", tr="╮", bl="╰", br="╯")
        scr.box(x, y, w, h, colour, style=style)
    for i, words in enumerate(rows):
        # Reserve the whole line so the lettering never shifts while he speaks.
        scr.put(x + (w - len(words)) // 2, y + pad + i, words[:len(visible)], theme.WHITE, paper, True)
        visible = visible[len(words):].lstrip()  # Wrapping may have swallowed a space.
    if pixels and _pixel_balloon(scr, box, side, tip, colour, paper, sleepy):
        return
    if tip is None:
        return
    (sx, sy), (tx, ty) = _tail(box, side, tip, None)
    if side == "right":
        row = min(y + h - 2, max(y + 1, int(sy)))
        scr.cell(x, row, "○" if sleepy else "◀", colour, bold=True)
        return
    if ty < sy + 1:
        scr.cell(int(sx), y + h - 1, "·" if sleepy else "▾", colour, bold=True)
    elif sleepy:
        scr.cell(int(sx), y + h - 1, "○", colour, bold=True)
        scr.cell(int(tx), y + h, "·", colour, bold=True)
    else:
        # Start at the mid-cell border. Mirror the two sextants at the tip.
        left = round(sx) - 1
        scr.put(left, y + h - 1, "▄▄", colour, bold=True)
        if abs(tx - sx) < .5:
            masks = 0b001011, 0b000111
        elif tx > sx:
            masks = 0b000010, 0b101111
        else:
            masks = 0b011111, 0b000001
        scr.put(left, y + h, "".join(map(graphics.sextant, masks)), colour, bold=True)


def _controls(app, now):
    scr, pet = app.scr, app.sarge
    # A notice replaces the key bar. Don't leave invisible click targets.
    if app.toast and now < app.toast_until:
        return
    if pet.hunt:
        items = [("1", "Dig"), ("2", "Dig"), ("3", "Dig"), ("p", "Stop")]
    else:
        items = [("f", "Feed"), ("p", "Play"), ("n", "Nap"), ("N", "Name"),
                 ("v", "Visits" if pet.care.visits else "Quiet"), ("s", "Snack"),
                 ("e", "Ear"), ("t", "Trick"), ("l", "Look"), ("Space", "Poke")]
    tail = [("?", "Keys"), ("Esc", "Back")]
    if scr.w < 82:
        tail = [("?", "All"), ("Esc", "Out")]
    if scr.w < 42 and not pet.hunt:
        tail = [("?", "Keys"), ("Esc", "")]  # Keep n and N side by side at 40 columns.
    targets = {}
    widgets.draw_menu_bar(scr, scr.h - 1, items, tail_items=tail,
                          gap=1 if scr.w < 104 else 2, targets=targets)
    for key, columns in targets.items():
        for col in columns:
            pet.targets[col, scr.h - 1] = key.upper() if len(key) > 1 else key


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


def _pixel_size(scr, w, h, scene):
    cw, ch = scr.cell_px
    width = scene.shape[1]
    scale = min(w * cw / width, h * ch / 80)
    pw, ph = round(width * scale), round(80 * scale)
    return (pw, ph) if pw >= 80 and ph >= 40 else None


def pixels(scr, picture, scene, palette, size):
    cw, ch = scr.cell_px
    pw, ph = size
    _, _, w, h = picture
    yy = ((np.arange(ph) + .5) * 80 / ph).astype(int)
    xx = ((np.arange(pw) + .5) * scene.shape[1] / pw).astype(int)
    shades = scene[yy[:, None], xx]
    image = np.zeros((ch * h, cw * w), dtype=np.uint8)
    # Keep his feet on the same baseline when magnification changes.
    top, left = ch * h - ph, (cw * w - pw) // 2
    image[top:top + ph, left:left + pw] = shades
    return scr.image(*picture, sixel.encode(image, palette[1:]), spill=sixel.rows_covered(image, ch) - h)


def blocks(scr, picture, scene, palette):
    """Two inks per sextant cell keep the snout distinct from the scenery."""
    x, y, w, h = picture
    yy = ((np.arange(h * 3) + .5) * 80 / (h * 3)).astype(int)
    xx = ((np.arange(w * 2) + .5) * scene.shape[1] / (w * 2)).astype(int)
    samples = scene[yy[:, None], xx].reshape(h, 3, w, 2).transpose(0, 2, 1, 3).reshape(h, w, 6)
    high, low = samples.max(axis=2), samples.min(axis=2)
    masks = ((samples * 2 >= (high + low)[:, :, None]) * (1 << np.arange(6))).sum(axis=2)
    for row, col in zip(*np.nonzero(high)):
        scr.cell(x + col, y + row, graphics.sextant(int(masks[row, col])),
                 palette[high[row, col]], palette[low[row, col]])


def glyphs(scr, picture, pose, colour, look, routine, frame):
    """Use the original punctuation face, even on a four-row stage."""
    x, y, w, h = picture
    face = sarge_art.expression(pose, frame, routine)
    ears, eye, nose, tail = face[:2], face[2], face[3:5], face[5]
    right, px, py = map(int, pose[6:9])
    px = px if px < 224 else px - 256
    py = py if py < 224 else py - 256
    cx = x + round(px * w / 160)
    ground = y + h - 1 - (h >= 5)
    hat = {4: "▄███▄", 6: "⋆ ✶ ⋆", 7: "◦═◊═◦"}.get(look)
    tilt = sarge_art.hat_tip(look, routine, frame)
    # Even the four-row pig can lift both feet if he isn't wearing a hat.
    clearance = 3 if hat or ears in ("/^", "vv") else 2
    base = max(y + clearance, ground - round(max(0, 74 - py) * h / 80))
    if h >= 5:
        dim = tuple(c // 2 for c in colour)
        scr.hline(x, ground + 1, w, "─", dim)
        if base - y >= 5 and not tilt:
            scr.put(x + 2, y + 1, "·  +", dim)
        if base - y >= 4:
            scr.put(x + w - 5, y, "· *", dim)

    visible = False

    def put(left, row, text, fg=colour, bg=theme.BLACK, bold=False):
        # Walk through the edges of the picture without painting the rails.
        nonlocal visible
        start, end = max(x, left), min(x + w, left + len(text))
        if start < end:
            part = text[start - left:end - left]
            scr.put(start, row, part, fg, bg, bold)
            if bg != theme.BLACK or part.strip():
                visible = True

    if hat:
        put(cx - 3, max(y, base - 3 - (tilt >= 9)), "▄███▀" if tilt >= 3 else hat)
    if ears == "/^" and 2 <= frame < 12:
        put(cx - 4, max(y, base - 3 - frame // 6), "♥")
    elif ears == "vv":
        put(cx - 4, y, "zZ"[frame // 5 % 2])
    if routine == "Far" and py == 71:
        put(cx - 2, base - 2, ears)
        put(cx - 2, base - 1, eye + nose if right else nose + eye, theme.BLACK, colour, True)
        put(cx - 2, base, "▀██▀")
    elif routine == "CloseUp" and py >= 88:
        # Open the face out to the rails on the last two zoom steps.
        width = w if py == 100 else w - 2
        edge = x + (w - width) // 2
        put(edge + 1, base - 3, ears[0] + " " * (width - 4) + ears[1], bold=True)
        put(edge, base - 2, "▄" + "█" * (width - 2) + "▄")
        put(edge, base - 1, "  " + nose + " " * (width - 6) + eye + " ", theme.BLACK, colour, True)
        put(edge, base, "█" * width)
    else:
        put(cx - 3, base - 2, ears[0] + "    " + ears[1], bold=True)
        face = f" {eye}  {nose} " if right else f" {nose}  {eye} "
        put(cx - 4, base - 1, face.center(8), theme.BLACK, colour, True)
        feet = "▀██████▀"
        if routine == "Moonwalk" and (step := sarge_art.moonwalk_step(frame)):
            if h >= 5:
                put(cx + 2 * step - 1, ground + 1, "━━")
            else:
                feet = "▀▀▀████▀" if step < 0 else "▀████▀▀▀"
        put(cx - 4, base, feet)
        put(cx - 5 if right else cx + 4, base, tail)
    return (cx, base) if visible else None


def _follow(pet, tip, stage, now, side="above"):
    """Damp turns and landings without lagging behind an approaching head."""
    if tip is None:
        pet.pointer = None
        return None
    x, y = tip
    if pet.pointer:
        px, py, when = pet.pointer
        if 0 < now - when < .4:
            carry = 2 ** (-(now - when) / .065)
            x += (max(0., px - x) if side == "right" else px - x) * carry
            y += (min(0., py - y) if side == "above" else py - y) * carry
    left, top, w, h = stage
    x = max(left + .5, min(left + w, x))
    y = max(top, min(top + h - .5, y))
    pet.pointer = x, y, now
    return x, y


def draw(app, now):
    scr, pet = app.scr, app.sarge
    pet.tick(now)
    pet.comment(app, now)
    c = pet.care
    visiting = pet.until is not None
    age = REVEAL if pet.arrived_at is None else max(0., now - pet.arrived_at)
    elapsed = max(0., now - pet.since)
    colour = ink(c.look, elapsed)
    routine = pet.routine
    frames = clip(routine)
    frame = int(elapsed * 10)
    if routine == pet.mood:
        frames = frames.reshape(4, -1)[0]
    elif frame >= len(frames):
        frame -= len(frames)
        biome = frames[-1]["pose"][9]
        routine = pet.mood
        frames = clip(routine).reshape(4, -1)[biome]
    current = frames[frame % len(frames)]
    pet.bounds, bubble, side, rows = _layout(app, visiting)
    x, y, w, h = pet.bounds
    pet.picture = x + 1, y + 1, w - 2, h - 2
    pet.targets.clear()
    bg = theme.OVERLAY_BG
    scr.box(x, y, w, h, theme.OVERLAY_BORDER, bg)
    palette = sarge_art.palette(colour)
    scr.fill(*pet.picture, bg=theme.BLACK)
    scene = _materialize(sarge_art.raster(current, c.look, routine, frame), age)
    left, top, room, height = pet.picture
    # Open up the landscape for walks and gags that use the screen edges.
    if routine not in ("Stroll", "Lurk", "Peek", "Wrap", "Far", "Hide"):
        cw, ch = scr.cell_px or (1, 2)
        # Half of the former picture, after two rails and a typical four-row
        # bubble. Keep that scale even when the words change or move outside.
        rows_high = _portrait_height(scr, visiting) - 3 if side == "above" else height / 2
        # Leave both ears in a close-up and the notes above the moonwalk.
        limit = {"CloseUp": 16, "Moonwalk": 12}.get(routine, 28)
        margin = max(0, min(limit, 80 - round(40 * room * cw / (rows_high * ch))))
        scene = scene[:, margin:160 - margin]
    size = _pixel_size(scr, room, height, scene) if scr.sixel and scr.cell_px else None
    pixel_art = size is not None and pixels(scr, pet.picture, scene, palette, size)
    tip = None
    if pixel_art or age < REVEAL:
        if not pixel_art:
            blocks(scr, pet.picture, scene, palette)
        tip = _head(current["pose"], scene, pet.picture, side, scr.cell_px if pixel_art else None)
    elif sarge_art.silhouette(scene).any():
        # A wide pixel silhouette may still be visible after the smaller
        # punctuation face has walked all the way through the edge.
        position = glyphs(scr, pet.picture, current["pose"], colour, c.look, routine, frame)
        if position:
            cx, base = position
            if side == "above":
                tx = cx + (2 if current["pose"][6] else -2)
                tip = max(left + 1, min(left + room - 1, tx)), max(top, base - 4)
            else:
                tip = min(left + room, cx + 5), base - .5
    tip = _follow(pet, tip, pet.picture, now, side)
    bubble = _place(scr, bubble, side, tip, routine, frame, pet.bubble)
    if tip and side == "above" and (visiting or bubble[1] + bubble[3] < y):
        # Tuck the point into the lower padding to clear the visit keys
        # or the row of receiver readings exposed during a close-up.
        tip = tip[0], bubble[1] + bubble[3]
    bottom = y + h - 1
    label = c.name
    if pet.warning:
        label = pet.warning if w >= len(pet.warning) + 2 else "RAM only"
    if w >= len(label) + 4:
        label = " " + label + " "
    start = x + (w - len(label)) // 2
    scr.put(start, bottom, label, theme.YELLOW if pet.warning else theme.OVERLAY_TITLE, bg, True)
    if visiting:
        for col, key in ((x + 1, " O "), (x + w - 6, " Esc ")):
            scr.put(col, y, key, theme.OVERLAY_TITLE, bg, True)
            for i in range(len(key)):
                pet.targets[col + i, y] = key.strip().upper()
    else:
        _controls(app, now)
    visible = pet.visible_text(now)
    pet.bubble = bubble if age >= REVEAL and visible else None
    pet.painted = pet.bounds, pet.bubble
    if pet.bubble:
        _balloon(scr, bubble, side, rows, tip, colour, pet.mood == "Sleepy", pixel_art, visible)
