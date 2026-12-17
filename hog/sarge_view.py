# SPDX-License-Identifier: GPL-3.0-or-later
"""One square window, in pixels when available and in Sarge's own type elsewhere."""
from functools import lru_cache
import math
import textwrap

import numpy as np

from . import graphics, sarge_art, sixel, theme, widgets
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
    """Leave a few rows above the square for the close-up, when possible."""
    cw, ch = scr.cell_px or (1, 2)
    height = scr.h - 6  # header, mode, readout above. Peak, status, keys below.
    if height < 12:
        # A 40×12 terminal has four usable rows inside the frame. Put both
        # the speech and the little LCD side by side under the same rail.
        h = height
        w = min(scr.w - 2, 36 + round((h - 2) * ch / cw))
        sizes = [(w, h)]
    else:
        largest = min(14 if visiting else 18, max(12, height - 3))
        sizes = [(min(scr.w - 2, max(24, round(h * ch / cw))), h)
                 for h in range(largest, max(11, largest - 5), -2)]
    for w, h in sizes:
        headroom = min(3, height - h)
        for i in range(9):
            x = 1 + round((scr.w - 2 - w) * i / 8)
            for j in range(5):
                y = 3 + headroom + round((height - h - headroom) * j / 4)
                yield x, y, w, h


def _layout(app, visiting):
    """Pin the window until resize. Reserve the entire reply before typing."""
    scr, pet = app.scr, app.sarge
    size = scr.w, scr.h, scr.cell_px, visiting
    if pet.layout and pet.layout[0] == size:
        if pet.layout[1] == pet.line:
            return pet.layout[2]
        box = pet.bounds
    else:
        pet.pointer = None
        area = _obstacles(app)

        def score(box):
            x, y, w, h = box
            covered = area[y + h, x + w] - area[y + h, x] - area[y, x + w] + area[y, x]
            return covered - 70 * h + abs(scr.w - 2 * x - w) + 2 * abs(scr.h - 2 * y - h)

        box = min(_portraits(scr, visiting), key=score)
    x, y, w, h = box
    if h < 12:
        cw, ch = scr.cell_px or (1, 2)
        room = min(w - 25, max(13, round((h - 2) * ch / cw)))
        rows = _speech(pet.line, min(32, w - room - 7))
        bw = max(map(len, rows)) + 4
        bh = len(rows) + 2 if len(rows) + 2 <= h - 2 else len(rows)
        # On an odd split, line up the pointer with the compact snout.
        bubble = x + room + 2, y + (h - bh + 1) // 2, bw, bh
        side = "right"
    else:
        rows = _speech(pet.line, min(32, w - 6))
        bw = max(map(len, rows)) + 4
        bubble = x + (w - bw) // 2, y + 1, bw, len(rows) + 2
        side = "above"
    placement = box, bubble, side, rows
    pet.bubble = None  # Don't glide from another reply or terminal size.
    pet.layout = size, pet.line, placement
    return placement


def _framing(box, bubble, side, routine, tick):
    """Raise the words as the snout arrives, then settle back on the same path."""
    x, y, w, h = box
    bx, by, bw, bh = bubble
    if side == "right":
        # Centre the pair, including the one-column gap, for short replies.
        shift = (x + w - 1 - bx - bw) // 2
        return (bx + shift, by, bw, bh), (x + 1 + shift, y + 1, bx - x - 2, h - 2)
    if routine == "CloseUp":
        # The LCD zooms in over six ticks and starts backing off at tick 26.
        # Ease through the four discrete sizes without moving the window.
        progress = min(1., tick / 6, max(0., (len(clip(routine)) - 1 - tick) / 6))
        # Keep the lower part in the square, even at full zoom.
        lift = round(max(2, bh - 2) * progress * progress * (3 - 2 * progress))
        by = max(3, by - lift)
    top = by + bh
    return (bx, by, bw, bh), (x + 1, top, w - 2, y + h - 1 - top)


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


def _place(bubble, stage, side, head, routine, previous):
    """Borrow empty sky without rescaling the picture or moving the outer frame."""
    bx, by, bw, bh = bubble
    x, y, w, h = stage

    def slide(target, axis):
        if previous is None:
            return round(target)
        # Ignore a bob of a few pixels. Ease back to centre while he's offstage.
        old = previous[axis]
        if abs(target - old) < .75:
            return old
        step = 2 if axis == 0 else 1  # Roughly one cell height.
        return max(old - step, min(old + step, round(target)))

    if head is None:
        bx = slide(bx, 0)
        if previous is not None:
            by = previous[1]
    elif side == "right":
        # Put the left edge beside his cheek, including on shallow, wide screens.
        tx, ty = head
        by = max(y, min(y + h - bh, slide(ty - bh / 2 - .25, 1)))
        bx = min(bx, max(math.ceil(tx + 1), slide(tx + 3, 0)))
    elif routine != "CloseUp":  # The zoom has its own lift and return.
        # Slide the words only when the speaker would run past a corner.
        tx, ty = head
        inset = min(4, bw / 2)
        bx = slide(max(tx + inset - bw, min(tx - inset, bx)), 0)
        bx = max(x, min(x + w - bw, bx))
        # Reserve the full sky for the heart and Z.
        if routine not in ("EarScritch", "FieldNap", "Sleepy"):
            # Move up immediately for a jump, but don't chase the last
            # visible hoof downwards as the ears leave the window.
            bottom = min(y + h // 2, int(ty - 1))
            if previous and min(tx - x, x + w - tx) < inset:
                bottom = min(bottom, previous[1] + bh)
            by = max(by, min(bottom - bh, slide(ty - bh - 1.75, 1)))
    if side == "right":
        picture = x, y, min(w, bx - x), h
    else:
        picture = x, by + bh, w, y + h - by - bh
    return (bx, by, bw, bh), picture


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
        if not pad:  # Long replies at 40×12 share the corner rows.
            for row in (y, y + h - 1):
                scr.fill(x + 1, row, w - 2, 1, bg=paper)
    for i, words in enumerate(rows):
        # Reserve the whole line so the lettering never shifts while he speaks.
        scr.put(x + (w - len(words)) // 2, y + pad + i, words[:max(0, visible)], theme.WHITE, paper, True)
        visible -= len(words)
    if pixels and _pixel_balloon(scr, box, side, tip, colour, paper, sleepy):
        return
    if tip is None:
        return
    (sx, sy), (tx, ty) = _tail(box, side, tip, None)
    if side == "right":
        row = min(y + h - 2, max(y + 1, int(sy)))
        if sleepy:
            scr.put(x - 2, row, "·○", colour, bold=True)
        else:
            scr.cell(x, row, "┤", colour, bold=True)
            scr.cell(x - 1, row, "◀", colour, bold=True)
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


def _pixel_size(scr, w, h, scene):
    cw, ch = scr.cell_px
    width = scene.shape[1]
    scale = min(w * cw / width, h * ch / 80)
    pw, ph = round(width * scale), round(80 * scale)
    return (pw, ph) if pw >= 80 and ph >= 40 else None


def pixels(scr, stage, picture, scene, palette, size):
    cw, ch = scr.cell_px
    pw, ph = size
    _, _, w, h = stage
    yy = ((np.arange(ph) + .5) * 80 / ph).astype(int)
    xx = ((np.arange(pw) + .5) * scene.shape[1] / pw).astype(int)
    shades = scene[yy[:, None], xx]
    image = np.zeros((ch * h, cw * w), dtype=np.uint8)
    # Keep his feet on the same baseline as the bubble rises and settles.
    top, left = ch * h - ph, (cw * w - pw) // 2
    image[top:top + ph, left:left + pw] = shades
    # Register only the visible rows/columns. Writing text over a registered
    # sixel would otherwise cause Screen.flush to discard the entire sprite.
    _, _, w, h = picture
    image = image[-h * ch:, :w * cw]
    return scr.image(*picture, sixel.encode(image, palette[1:]), spill=sixel.rows_covered(image, ch) - h)


def blocks(scr, stage, picture, scene, palette):
    """Two inks per sextant cell keep the snout distinct from the scenery."""
    _, _, w, h = stage
    yy = ((np.arange(h * 3) + .5) * 80 / (h * 3)).astype(int)
    xx = ((np.arange(w * 2) + .5) * scene.shape[1] / (w * 2)).astype(int)
    samples = scene[yy[:, None], xx].reshape(h, 3, w, 2).transpose(0, 2, 1, 3).reshape(h, w, 6)
    x, y, w, h = picture
    samples = samples[-h:, :w]
    high, low = samples.max(axis=2), samples.min(axis=2)
    masks = ((samples * 2 >= (high + low)[:, :, None]) * (1 << np.arange(6))).sum(axis=2)
    for row, col in zip(*np.nonzero(high)):
        scr.cell(x + col, y + row, graphics.sextant(int(masks[row, col])),
                 palette[high[row, col]], palette[low[row, col]])


def glyphs(scr, x, y, w, h, pose, colour, look, frame):
    """Keep the original punctuation face even on a four-row stage."""
    face = sarge_art.expression(pose, frame)
    ears, eye, nose, tail = face[:2], face[2], face[3:5], face[5]
    right, px, py = map(int, pose[6:9])
    px = px if px < 224 else px - 256
    py = py if py < 224 else py - 256
    cx = x + max(6, min(w - 6, round(px * w / 160)))
    ground = y + h - 1 - (h >= 5)
    base = max(y + 3, ground - max(0, 74 - py) * h // 80)
    if h >= 5:
        dim = tuple(c // 2 for c in colour)
        scr.hline(x, ground + 1, w, "─", dim)
        # Leave the top of a compact portrait clear for hats and gestures.
        if base - y >= 5:
            scr.put(x + 2, y + 1, "·  +", dim)
        if base - y >= 4:
            scr.put(x + w - 5, y, "· *", dim)
    hat = {4: "▄███▄", 6: "⋆ ✶ ⋆", 7: "◦═◊═◦"}.get(look)
    if hat:
        scr.put(cx - 3, base - 3, hat, colour)
    if ears == "/^" and 2 <= frame < 12:
        scr.cell(cx - 4, max(y, base - 3 - frame // 6), "♥", colour)
    elif ears == "vv":
        scr.cell(cx - 4, y, "zZ"[frame // 5 % 2], colour)
    scr.put(cx - 3, base - 2, ears[0] + "    " + ears[1], colour, theme.BLACK, True)
    face = f" {eye}  {nose} " if right else f" {nose}  {eye} "
    scr.put(cx - 4, base - 1, face.center(8), theme.BLACK, colour, True)
    scr.put(cx - 4, base, "▀██████▀", colour, theme.BLACK)
    scr.put(cx - 5 if right else cx + 4, base, tail, colour, theme.BLACK)
    return cx, base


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
    bubble, stage = _framing(pet.bounds, bubble, side, routine, elapsed * 10)
    x, y, w, h = pet.bounds
    pet.targets.clear()
    bg = theme.OVERLAY_BG
    title = "SGT. WARHOG"
    scr.box(x, y, w, h, theme.OVERLAY_BORDER, bg, title="" if side == "above" else title,
            title_fg=theme.OVERLAY_TITLE)
    palette = sarge_art.palette(colour)
    scr.fill(x + 1, y + 1, w - 2, h - 2, bg=theme.BLACK)
    scene = _materialize(sarge_art.raster(current, c.look, routine, frame), age)
    _, top, room, picture = stage
    # Open up the landscape for walks and gags that use the screen edges.
    if routine not in ("Stroll", "Lurk", "Peek", "Wrap", "Far", "Hide"):
        cw, ch = scr.cell_px or (1, 2)
        # A close-up needs both ears and the full '00' under the pointer.
        limit = 16 if routine == "CloseUp" else 28
        margin = max(0, min(limit, 80 - round(40 * room * cw / (picture * ch))))
        scene = scene[:, margin:160 - margin]
    size = _pixel_size(scr, room, picture, scene) if scr.sixel and scr.cell_px else None
    pixel_art = False
    raster = size is not None or age < REVEAL or (room >= 20 and picture >= 7)
    if raster:
        tip = _head(current["pose"], scene, stage, side, scr.cell_px if size else None)
    else:
        cx, base = glyphs(scr, *stage, current["pose"], colour, c.look, frame)
        if side == "above":
            tip = cx + (2 if current["pose"][6] else -2), max(top, base - 4)
        else:
            tip = cx + 5, base - .5
    if age >= REVEAL:
        bubble, pet.picture = _place(bubble, stage, side, tip, pet.routine, pet.bubble)
    else:
        pet.picture = stage
    if raster:
        if size:
            pixel_art = pixels(scr, stage, pet.picture, scene, palette, size)
        if not pixel_art:
            blocks(scr, stage, pet.picture, scene, palette)
        tip = _follow(pet, tip, pet.picture, now, side)
    bottom = y + h - 1
    if pet.warning:
        warning = pet.warning if w >= len(pet.warning) + 2 else "RAM only"
        scr.put(x + (w - len(warning)) // 2, bottom, warning, theme.YELLOW, bg, True)
    elif visiting:
        hint = " O Care  Esc Back "
        if side == "above":
            hint = " " + title + ("  O Care  Esc " if w >= 27 else "  O  Esc ")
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
