# SPDX-License-Identifier: GPL-3.0-or-later
"""North-up aircraft chart rendered with eight Braille dots per terminal cell."""
import math
from functools import lru_cache

from . import aircraft_map_data, aircraft_motion, aircraft_view, theme
from .aircraft_motion import destination

RANGES_NM = (5, 10, 25, 50, 100, 200)
_DOT_BITS = ((1, 8), (2, 16), (4, 32), (64, 128))
_MAP_COLORS = {"border": (72, 62, 88), "river": (28, 80, 112),
               "lake": (40, 112, 144), "coast": (56, 144, 168)}
_TRAIL_COLOR = (60, 82, 72)
# Braille has one foreground per cell. Preserve every dot, using the most
# prominent feature's ink where geography, trails and landmarks share a cell.
_INK_PRIORITY = {ink: rank for rank, ink in enumerate(
    (*_MAP_COLORS.values(), _TRAIL_COLOR, theme.DIM, theme.PURPLE), 1)}


def _cell(point):
    return round(point[0]) // 2, round(point[1]) // 4


def _dot_mask(x, y):
    return _DOT_BITS[y % 4][x % 2]


def _line_points(x0, y0, x1, y1):
    steps = max(1, math.ceil(max(abs(x1 - x0), abs(y1 - y0))))
    for i in range(steps + 1):
        t = i / steps
        yield round(x0 + (x1 - x0) * t), round(y0 + (y1 - y0) * t)


def project(receiver, lat, lon):
    """Azimuthal equidistant east/north offsets in nautical miles."""
    distance, bearing = aircraft_view.range_bearing(receiver, lat, lon)
    if distance is None:
        return None
    if distance < 1e-8:
        return 0.0, 0.0
    if bearing is None:
        return None
    angle = math.radians(bearing)
    return distance * math.sin(angle), distance * math.cos(angle)


class Pixels:
    """Square subpixels: two across and four down in each terminal cell."""

    def __init__(self, w, h):
        self.w, self.h = w, h
        self.data = [[theme.BG] * w for _ in range(h)]

    def dot(self, x, y, color):
        x, y = round(x), round(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            self.data[y][x] = color

    def line(self, x0, y0, x1, y1, color):
        # Liang-Barsky clipping bounds work even for a distant/offscreen vector.
        dx, dy = x1 - x0, y1 - y0
        lo, hi = 0.0, 1.0
        for p, q in ((-dx, x0), (dx, self.w - 1 - x0),
                     (-dy, y0), (dy, self.h - 1 - y0)):
            if abs(p) < 1e-12:
                if q < 0:
                    return
            elif p < 0:
                lo = max(lo, q / p)
            else:
                hi = min(hi, q / p)
        if lo > hi:
            return
        ax, ay = x0 + lo * dx, y0 + lo * dy
        bx, by = x0 + hi * dx, y0 + hi * dy
        for xx, yy in _line_points(ax, ay, bx, by):
            self.dot(xx, yy, color)

    def draw(self, scr, x, y):
        for top in range(0, self.h, 4):
            for left in range(0, self.w, 2):
                mask, ink, priority = 0, theme.BG, (-1, 0)
                for yy in range(top, min(top + 4, self.h)):
                    for xx in range(left, min(left + 2, self.w)):
                        color = self.data[yy][xx]
                        if color == theme.BG:
                            continue
                        mask |= _dot_mask(xx, yy)
                        rank = (_INK_PRIORITY.get(color, 0), sum(color))
                        if rank > priority:
                            ink, priority = color, rank
                scr.cell(x + left // 2, y + top // 4,
                         chr(0x2800 + mask) if mask else " ", ink, theme.BG, False)


@lru_cache(maxsize=12)
def _geography(lat, lon, radius):
    # Fetch a little extra around the quantized centre, then project precisely.
    return aircraft_map_data.nearby((lat, lon), radius + 5)


def _trail(pixels, segments, point):
    """Only draw received observations; gaps stay separate."""
    for segment in segments:
        if len(segment) < 2:
            continue
        stride = max(1, math.ceil((len(segment) - 1) / 47))
        sampled = list(segment[::stride])
        if sampled[-1] != segment[-1]:
            sampled.append(segment[-1])
        previous = None
        for observation in sampled:
            current = point(observation.lat, observation.lon)
            if current is not None and previous is not None:
                pixels.line(*previous, *current, _TRAIL_COLOR)
            previous = current


def _plane(p, angle, mw, mh, reserved):
    """Rasterize a rotated fuselage, swept wings and tail on the fine grid.

    Return Braille masks, reserving whole terminal cells against text labels.
    An unknown ground track uses a compact aircraft symbol instead.
    """
    px, py = round(p[0]), round(p[1])
    if angle is None:
        cell = _cell((px, py))
        return {cell: 0} if 0 <= px < mw * 2 and 0 <= py < mh * 4 and cell not in reserved else {}
    outline = ((0, -7), (1, -5), (1, -2), (6, 1), (6, 3), (1, 1),
               (1, 4), (3, 6), (3, 7), (0, 6), (-3, 7), (-3, 6),
               (-1, 4), (-1, 1), (-6, 3), (-6, 1), (-1, -2), (-1, -5), (0, -7))
    cosine, sine = math.cos(angle), math.sin(angle)
    vertices = [(px + right * cosine - forward * sine,
                 py + right * sine + forward * cosine) for right, forward in outline]
    # Keep the fuselage connected through the wing and tail outlines.
    vertices.extend(((px, py), (px - 6 * sine, py + 6 * cosine)))
    cells = {}
    for start, end in zip(vertices, vertices[1:]):
        for xx, yy in _line_points(*start, *end):
            cell = _cell((xx, yy))
            if 0 <= xx < mw * 2 and 0 <= yy < mh * 4 and cell not in reserved:
                cells[cell] = cells.get(cell, 0) | _dot_mask(xx, yy)
    return cells


def _telemetry_caption(row):
    altitude = "GND" if row.get("alt_baro") == "ground" else aircraft_view.value(row, "alt_baro", "%.0f") + "ft"
    track = row.get("track")
    track_text = "%03dT" % (round(track) % 360) if aircraft_view.number(track) and 0 <= track <= 360 else "TRK --"
    return "%s %skt %s" % (altitude, aircraft_view.value(row, "gs", "%.0f"), track_text)


def draw(scr, x, y, w, h, *, receiver, rows, selected, radius_nm=50,
         trails=None, available=True, receiver_label="GPS", labels=True,
         sort=None, filter_mode=None, replay=False):
    """Draw offline geography and captioned planes; return visible hit cells.

    Only the selected aircraft shows its observed trail. Live estimates are
    display-only and marked '~'/EST; replay always retains observations.
    """
    if w < 10 or h < 3:
        return []
    sidebar = 32 if w >= 92 and h >= 10 else 0
    mw, mh = w - sidebar - (1 if sidebar else 0), h - 2
    pixels = Pixels(mw * 2, mh * 4)
    cx, cy = (pixels.w - 1) / 2, (pixels.h - 1) / 2
    # Double both axes of the old 1x2 grid, retaining its range and margins.
    scale = max(2, min(pixels.w - 6, pixels.h - 6) / 2) / radius_nm
    color = theme.LIME if available else theme.DIM
    caption = "N ↑  %g NM " % radius_nm
    scale_nm = radius_nm / 2
    bar_width = round(scale_nm * scale / 2)
    scale_text = "|" + "-" * (bar_width - 1) + "| %g NM" % scale_nm
    scale_x = mw - len(scale_text)
    if bar_width < 2 or scale_x <= len(caption) + 2:
        scale_text = ""
    reserved = {(col, 0) for col in range(min(mw, len(caption)))}
    reserved.update((col, 0) for col in range(scale_x, mw) if scale_text)

    def point(lat, lon):
        offset = project(receiver, lat, lon)
        if offset is None:
            return None
        return cx + offset[0] * scale, cy - offset[1] * scale

    def inside(p):
        return (p is not None and 2 <= p[0] < pixels.w - 2 and 2 <= p[1] < pixels.h - 2
                and _cell(p) not in reserved)

    landmarks, water_labels = [], []
    map_error = ""
    if receiver is not None:
        extent = math.hypot(pixels.w / 2, pixels.h / 2) / scale
        geography = _geography(round(receiver[0], 1), round(receiver[1], 1), math.ceil(extent))
        map_error = geography.error
        # Draw coasts above inland detail. Skip duplicate screen pixels so
        # detailed source geometry does not repeatedly overdraw coarse views.
        for feature in sorted(geography.polylines, key=lambda line: line.kind == "coast"):
            previous, label_point = None, None
            for lat, lon in feature.points:
                current = point(lat, lon)
                if current is not None:
                    current = tuple(map(round, current))
                if current is not None and previous is not None and current != previous:
                    pixels.line(*previous, *current, _MAP_COLORS.get(feature.kind, theme.GRID))
                if inside(current):
                    label_point = current
                previous = current
            if feature.kind in ("river", "lake") and feature.name and label_point is not None:
                water_labels.append((feature.name, label_point))
        rank_limit = 10 if radius_nm <= 25 else 7 if radius_nm <= 100 else 4
        for landmark in geography.landmarks:
            p = point(landmark.lat, landmark.lon)
            if inside(p) and (landmark.rank <= rank_limit or landmark.kind == "airport"):
                landmarks.append((landmark, p))
                pixels.dot(*p, theme.PURPLE if landmark.kind == "airport" else theme.DIM)

    # Keep the receiver discreet. No scope rings, crosshairs or velocity lines.
    rx_cell = _cell((cx, cy))
    visible = []
    for row in rows:
        pos = aircraft_motion.position(row, available=available, replay=replay)
        if receiver is None or pos is None:
            continue
        p = point(pos.lat, pos.lon)
        if not inside(p):
            continue
        chosen = row["hex"] == selected
        ink = theme.YELLOW if chosen else color
        if chosen:
            _trail(pixels, (trails or {}).get(row["hex"], ()), point)
        track, angle = row.get("track"), None
        if aircraft_view.number(track) and 0 <= track <= 360:
            heading = point(*destination(pos.lat, pos.lon, track, .1))
            if heading is not None:
                angle = math.atan2(heading[0] - p[0], p[1] - heading[1])
        cells = _plane(p, angle, mw, mh, reserved)
        visible.append((row, p, ink, cells, pos))

    pixels.draw(scr, x, y)
    scr.put(x, y, caption, theme.CYAN, theme.BG, maxw=mw)
    if scale_text:
        scr.put(x + scale_x, y, scale_text, theme.DIM, theme.BG)
    if receiver is not None:
        scr.cell(x + rx_cell[0], y + rx_cell[1], "+", theme.MAGENTA, theme.BG)

    occupied = set(reserved)
    if receiver is not None:
        occupied.add(rx_cell)
    occupied.update(cell for _, _, _, cells, _ in visible for cell in cells)
    targets = {}

    def label(tx, ty, text, ink, bold=False, address=None):
        # Try another placement rather than silently chopping off an identity.
        if tx < 0 or tx + len(text) > mw or ty < 0 or ty >= mh or not text:
            return False
        area = {(col, ty) for col in range(tx, tx + len(text))}
        if occupied.intersection(area):
            return False
        scr.put(x + tx, y + ty, text, ink, theme.BG, bold)
        occupied.update(area)
        if address is not None:
            targets.update({(x + col, y + ty): address for col in range(tx, tx + len(text))})
        return True

    for row, p, ink, cells, pos in sorted(visible, key=lambda item: item[0]["hex"] != selected):
        px, py = _cell(p)
        chosen = row["hex"] == selected
        name = aircraft_view.value(row, "flight") if row.get("flight") else row["hex"]
        name = ("~" if pos.estimated else "") + name[:8]
        if not labels:
            name = "~EST" if pos.estimated else ""
        if not name:
            continue
        telemetry = _telemetry_caption(row)
        for tx, ty in ((px + 5, py), (px - len(name) - 5, py),
                       (px + 4, py - 2), (px - len(name) - 4, py - 2),
                       (px - len(name) // 2, py + 3), (px - len(name) // 2, py - 3)):
            if label(tx, ty, name, ink, chosen, row["hex"]):
                if labels:
                    detail_x = tx if tx >= px else max(0, tx + len(name) - len(telemetry))
                    label(detail_x, ty + 1, telemetry, ink, False, row["hex"])
                break
        else:
            if pos.estimated and cells:
                # A compact estimate badge must sit outside the silhouette:
                # replacing its center erases a 2-by-4 patch of the plane.
                left = min(col for col, _ in cells)
                right = max(col for col, _ in cells)
                top = min(line for _, line in cells)
                bottom = max(line for _, line in cells)
                candidates = ([(right + 1, line) for line in range(top, bottom + 1)]
                              + [(left - 1, line) for line in range(top, bottom + 1)]
                              + [(col, top - 1) for col in range(left, right + 1)]
                              + [(col, bottom + 1) for col in range(left, right + 1)])
                for tx, ty in sorted(candidates, key=lambda cell: abs(cell[0] - px) + 2 * abs(cell[1] - py)):
                    if label(tx, ty, "~", ink, chosen, row["hex"]):
                        break
    if receiver is not None:
        label(rx_cell[0] + 2, rx_cell[1], "RX", theme.MAGENTA)
        if labels:
            for landmark, p in sorted(landmarks, key=lambda item: item[0].rank)[:60]:
                px, py = _cell(p)
                name = ("+" if landmark.kind == "airport" else ".") + (landmark.code or landmark.name)[:16]
                for tx, ty in ((px + 1, py), (px - len(name), py - 1), (px + 1, py + 1)):
                    if label(tx, ty, name, theme.PURPLE if landmark.kind == "airport" else theme.DIM):
                        break
            named = set()
            for name, p in water_labels:
                px, py = _cell(p)
                if name not in named and label(px + 1, py, name[:14], (48, 112, 144)):
                    named.add(name)
                    if len(named) == 3:
                        break
    else:
        scr.put(x + 1, y + max(1, mh // 2), "Waiting for GPS lock", theme.YELLOW, maxw=mw - 2)

    # Draw and hit-test in the same order. Selected pixels win every overlap.
    # Estimate captions/badges reserve their own cells beside the silhouettes.
    for row, p, ink, cells, pos in sorted(visible, key=lambda item: item[0]["hex"] == selected):
        for (px, py), mask in cells.items():
            glyph = chr(0x2800 + mask) if mask else "✈"
            scr.cell(x + px, y + py, glyph, ink, theme.BG, row["hex"] == selected)
            targets[x + px, y + py] = row["hex"]

    if sidebar:
        sx = x + mw + 1
        scr.vline(sx - 1, y, mh, fg=theme.GRID)
        scr.put(sx, y, "TRACKED / %d in view" % len(visible), theme.CYAN, maxw=sidebar)
        scr.put(sx, y + 1, "CALLSIGN  ICAO     ALT ft AGE s", theme.DIM, maxw=sidebar)
        index = next((i for i, row in enumerate(rows) if row["hex"] == selected), 0)
        start = max(0, index - max(0, mh - 6) // 2)
        for i, row in enumerate(rows[start:start + max(1, mh - 5)]):
            chosen = row["hex"] == selected
            line = "%s%-8s %-7s %6s %4s" % (
                ">" if chosen else " ", aircraft_view.value(row, "flight")[:8], row["hex"],
                aircraft_view.value(row, "alt_baro", "%.0f"), aircraft_view.value(row, "_age", "%.0f"))
            scr.put(sx, y + 2 + i, line, theme.YELLOW if chosen else color, maxw=sidebar)
            targets.update({(sx + col, y + 2 + i): row["hex"] for col in range(sidebar)})
        scr.put(sx, y + mh - 2, "~ EST | range/details observed", theme.DIM, maxw=sidebar)
        scr.put(sx, y + mh - 1, "Natural Earth / approximate", theme.DIM, maxw=sidebar)

    chosen = next((row for row in rows if row["hex"] == selected), None)
    if chosen is None:
        info = "No positioned aircraft" if not rows else "No aircraft selected"
    elif not aircraft_view.valid_position(chosen.get("lat"), chosen.get("lon")):
        info = "%s | No fresh position" % chosen["hex"]
    elif receiver is None:
        info = "%s | No receiver position" % chosen["hex"]
    elif not any(row["hex"] == selected for row, *_ in visible):
        hint = "- zoom out" if radius_nm < RANGES_NM[-1] else "m list"
        info = "%s | Offscreen; %s" % (chosen["hex"], hint)
    else:
        info = "%s %s | ALT ft %s | OBS RNG NM %s | AGE s %s" % (
            chosen["hex"], aircraft_view.value(chosen, "flight"),
            aircraft_view.value(chosen, "alt_baro", "%.0f"),
            aircraft_view.value(chosen, "_range_nm", "%.1f"), aircraft_view.value(chosen, "_age", "%.0f"))
        if w < 80:
            info = "%s ALT %s OBS RNG NM %s AGE s %s" % (
                chosen["hex"], aircraft_view.value(chosen, "alt_baro", "%.0f"),
                aircraft_view.value(chosen, "_range_nm", "%.1f"), aircraft_view.value(chosen, "_age", "%.0f"))
        if w < 50:
            info = "%s ALT %s AGE s %s" % (chosen["hex"], aircraft_view.value(chosen, "alt_baro", "%.0f"),
                                               aircraft_view.value(chosen, "_age", "%.0f"))
    estimate = next((pos for row, _, _, _, pos in visible if row["hex"] == selected), None)
    if estimate is not None and estimate.estimated:
        info = "EST %.1fs | " % estimate.seconds + info
    scr.put(x, y + h - 2, info, theme.YELLOW, maxw=w)
    legend = "-/+ range  m list  w labels | ~ EST <=15s | selected trail 5m"
    if not sidebar:
        legend = "-/+ range  m list  w labels | ~ EST"
    if sort is not None and filter_mode is not None:
        selection = "s:%s f:%s" % (sort, filter_mode)
        legend = legend + " | " + selection if w >= 70 else "m list | " + selection
        if w < 70 and any(pos.estimated for *_, pos in visible):
            legend = "~EST | " + legend
    if map_error:
        legend = map_error + " | -/+ range  m list"
    scr.put(x, y + h - 1, legend, theme.DIM, maxw=w)
    return [(tx, ty, address) for (tx, ty), address in targets.items()]
