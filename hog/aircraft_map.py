# SPDX-License-Identifier: GPL-3.0-or-later
"""North-up aircraft chart: solid graphic lines and triangle arrows for aircraft."""
import math
from functools import lru_cache

import numpy as np

from . import aircraft_map_data, aircraft_motion, aircraft_stats, aircraft_view, graphics, sixel, theme
from .aircraft_motion import destination

RANGES_NM = (5, 10, 25, 50, 100, 200)
SUBCOLS, SUBROWS = 2, 2          # map pixels across and down each terminal cell
# Quadrant block for a map pixel mask: bit 1 top-left, 2 top-right,
# 4 bottom-left, 8 bottom-right. Every pattern exists, so lines stay unbroken.
GLYPHS = tuple(" ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█")


_sextant = graphics.sextant


# Aircraft arrows use a finer 2-by-3 grid inside their own cells, so their
# edges are smoother than the coarse map lines they sit on.
ARROW_COLS, ARROW_ROWS = 2, 3
ARROW_GLYPHS = tuple(_sextant(mask) for mask in range(64))
PIXEL_GLYPHS = frozenset(GLYPHS[1:]) | frozenset(ARROW_GLYPHS[1:])


def _map_colors():
    """Geography inks of the active theme, by feature kind."""
    return {"border": theme.MAP_BORDER, "river": theme.MAP_RIVER,
            "lake": theme.MAP_LAKE, "coast": theme.MAP_COAST}


@lru_cache(maxsize=1)
def _ink_priority():
    # A cell has one foreground. Preserve every pixel, using the most prominent
    # feature's ink where geography, trails and landmarks share a cell.
    return {ink: rank for rank, ink in enumerate(
        (theme.MAP_COVERAGE, *_map_colors().values(), theme.MAP_TRAIL, theme.DIM, theme.PURPLE), 1)}


# Solid triangle arrow in square units (one unit is an arrow pixel width,
# half a cell), pointing forward with its centroid on the aircraft position:
# 5.25 cells long and 4.5 cells wide. A filled convex shape keeps a clean
# edge at any heading when sampled by pixels taller than they are wide.
_ARROW = ((0.0, 7.0), (4.5, -3.5), (-4.5, -3.5))
_ASPECT = 2 * ARROW_COLS / ARROW_ROWS  # arrow pixel height over width in a 1:2 cell
_REACH = math.ceil(max(math.hypot(*vertex) for vertex in _ARROW)) + 1   # pixel columns searched either side
_SAMPLES = 4                           # coverage samples across each pixel axis


def _covers(polygon, right, forward):
    """Convex polygon containment, edges included."""
    side = 0
    for (ax, ay), (bx, by) in zip(polygon, polygon[1:] + polygon[:1]):
        cross = (bx - ax) * (forward - ay) - (by - ay) * (right - ax)
        if abs(cross) < 1e-9:
            continue
        if side == 0:
            side = 1 if cross > 0 else -1
        elif (cross > 0) != (side > 0):
            return False
    return True


@lru_cache(maxsize=360)
def _sprite(degrees):
    """Pixel offsets of the arrow heading `degrees` clockwise from up.

    The centre sits between two pixel columns on a pixel row, so cardinal
    headings come out symmetric. Pixel (dx, dy) spans x in [dx - 1, dx] and
    y in [(dy - 1/2) a, (dy + 1/2) a] units for pixel aspect a; it is lit
    when at least half of it lies inside the arrow.
    """
    angle = math.radians(degrees)
    cosine, sine = math.cos(angle), math.sin(angle)
    rows = math.ceil(_REACH / _ASPECT)
    offsets = []
    for dy in range(-rows, rows + 1):
        for dx in range(-_REACH, _REACH + 2):
            hits = 0
            for i in range(_SAMPLES):
                x = dx - 1 + (i + .5) / _SAMPLES
                for j in range(_SAMPLES):
                    y = (dy - .5 + (j + .5) / _SAMPLES) * _ASPECT
                    hits += _covers(_ARROW, x * cosine + y * sine, x * sine - y * cosine)
            if 2 * hits >= _SAMPLES * _SAMPLES:
                offsets.append((dx, dy))
    return tuple(offsets)


# Terminals with sixel graphics get the arrow as a small anti-aliased image
# turned to the exact track: one shape at every heading, floating over the
# map with the geography visible around it. Its size follows the cell width
# so it scales with the font and never depends on the cell aspect ratio.
_OVERLAY_LENGTH, _OVERLAY_WIDTH = 4.5, 3.0    # cells
_OVERLAY_STEPS = 4                             # coverage levels blended toward the background
_OVERLAY_SAMPLES = 4                           # supersampling per pixel axis


@lru_cache(maxsize=2048)
def _overlay_bitmap(degrees, phase, cell_px):
    """Coverage steps of the arrow heading `degrees`, plus its (left, top) cell offsets.

    `phase` is the map pixel inside the centre cell. Array pixel (0, 0) is
    the top-left of the cell `left` columns and `top` rows from the centre
    cell. The array spans whole cells, but its height is trimmed to whole
    sixel bands, after taking enough rows for the whole arrow.
    """
    cw, ch = cell_px
    length, width = _OVERLAY_LENGTH * cw, _OVERLAY_WIDTH * cw
    cx, cy = (phase[0] + .5) * cw / SUBCOLS, (phase[1] + .5) * ch / SUBROWS
    reach = 2 * length / 3 + 1
    left, top = math.floor((cx - reach) / cw), math.floor((cy - reach) / ch)
    cols = math.floor((cx + reach) / cw) - left + 1
    rows = math.floor((cy + reach) / ch) - top + 1
    while rows * ch // sixel.BAND * sixel.BAND < cy + reach - top * ch:
        rows += 1
    w, h = cols * cw, rows * ch // sixel.BAND * sixel.BAND
    ss = _OVERLAY_SAMPLES
    x, y = np.meshgrid((np.arange(w * ss) + .5) / ss - (cx - left * cw),
                       (np.arange(h * ss) + .5) / ss - (cy - top * ch))
    angle = math.radians(degrees)
    right = x * math.cos(angle) + y * math.sin(angle)
    forward = x * math.sin(angle) - y * math.cos(angle)
    tip, port, starboard = (0.0, 2 * length / 3), (-width / 2, -length / 3), (width / 2, -length / 3)
    inside = np.ones(x.shape, dtype=bool)
    for (ax, ay), (bx, by) in ((tip, starboard), (starboard, port), (port, tip)):
        inside &= (bx - ax) * (forward - ay) - (by - ay) * (right - ax) <= 0
    coverage = inside.reshape(h, ss, w, ss).mean(axis=(1, 3))
    return np.rint(coverage * _OVERLAY_STEPS).astype(np.uint8), left, top


@lru_cache(maxsize=2048)
def _overlay_payload(degrees, phase, cell_px, ink, hidden, box):
    """Sixel string for the arrow cells in `box`, with `hidden` cells left clear.

    Returns the payload and the terminal rows its data reaches: whole bands
    may run a few transparent pixels into the row below the last painted cell.
    """
    levels, _, _ = _overlay_bitmap(degrees, phase, cell_px)
    cw, ch = cell_px
    if hidden:
        levels = levels.copy()
        for i, j in hidden:
            levels[j * ch:(j + 1) * ch, i * cw:(i + 1) * cw] = 0
    i0, j0, i1, j1 = box
    crop = levels[j0 * ch:(j1 + 1) * ch, i0 * cw:(i1 + 1) * cw]
    bands = -(-(int(np.flatnonzero(crop.any(axis=1))[-1]) + 1) // sixel.BAND)
    crop = np.pad(crop, ((0, max(0, bands * sixel.BAND - len(crop))), (0, 0)))[:bands * sixel.BAND]
    palette = tuple(tuple(round(b + (c - b) * k / _OVERLAY_STEPS) for b, c in zip(theme.BG, ink))
                    for k in range(1, _OVERLAY_STEPS + 1))
    return sixel.encode(crop, palette), sixel.rows_covered(crop, ch)


def _overlay_plane(p, angle, mw, mh, reserved, cell_px, ink):
    """Footprint cells and the sixel overlay of the arrow centred on map pixel `p`.

    Pixels over reserved text cells and beyond the map edges stay clear and
    the image is trimmed to the cells it still paints. Returns the footprint
    as {cell: None} and (col, row, cols, rows, spill, payload), where spill
    counts transparent rows below the painted ones, or ({}, None).
    """
    px, py = round(p[0]), round(p[1])
    col, row = px // SUBCOLS, py // SUBROWS
    degrees, phase = round(math.degrees(angle)) % 360, (px % SUBCOLS, py % SUBROWS)
    levels, left, top = _overlay_bitmap(degrees, phase, cell_px)
    cw, ch = cell_px
    painted, hidden = [], []
    for j in range(-(-len(levels) // ch)):
        for i in range(levels.shape[1] // cw):
            if not levels[j * ch:(j + 1) * ch, i * cw:(i + 1) * cw].any():
                continue
            cx, cy = col + left + i, row + top + j
            if 0 <= cx < mw and 0 <= cy < mh and (cx, cy) not in reserved:
                painted.append((i, j))
            else:
                hidden.append((i, j))
    if not painted:
        return {}, None
    box = (min(i for i, _ in painted), min(j for _, j in painted),
           max(i for i, _ in painted), max(j for _, j in painted))
    # Only hidden cells inside the box change the image; the rest would
    # just split the cache.
    hidden = tuple((i, j) for i, j in hidden if box[0] <= i <= box[2] and box[1] <= j <= box[3])
    payload, reach = _overlay_payload(degrees, phase, cell_px, ink, hidden, box)
    cells = {(col + left + i, row + top + j): None for i, j in painted}
    rows = box[3] - box[1] + 1
    return cells, (col + left + box[0], row + top + box[1], box[2] - box[0] + 1, rows, reach - rows, payload)


def _cell(point):
    return round(point[0]) // SUBCOLS, round(point[1]) // SUBROWS


@lru_cache(maxsize=4096)
def _pixel_cell(top_left, top_right, bottom_left, bottom_right):
    # Map frames reuse a small palette and mostly unchanged quadrant cells.
    # Resolve their shared foreground only when a color combination changes.
    mask, ink, priority = 0, theme.BG, (-1, 0)
    for bit, color in enumerate((top_left, top_right, bottom_left, bottom_right)):
        if color != theme.BG:
            mask |= 1 << bit
            rank = (_ink_priority().get(color, 0), sum(color))
            if rank > priority:
                ink, priority = color, rank
    return GLYPHS[mask], ink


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
    """Solid pixels: two across and two down in each terminal cell."""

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
        empty = [theme.BG] * self.w
        for top in range(0, self.h, SUBROWS):
            upper = self.data[top]
            lower = self.data[top + 1] if top + 1 < self.h else empty
            for left in range(0, self.w, SUBCOLS):
                right = left + 1
                glyph, ink = _pixel_cell(upper[left], upper[right] if right < self.w else theme.BG,
                                         lower[left], lower[right] if right < self.w else theme.BG)
                scr.cell(x + left // SUBCOLS, y + top // SUBROWS, glyph, ink, theme.BG, False)


class _LineOverlay:
    """Native terminal pixels for map vectors, using the aircraft image path."""

    def __init__(self, columns, rows, cell_px):
        self.columns, self.rows, self.cell_px = columns, rows, cell_px
        cw, ch = cell_px
        self.raster = graphics.Raster(columns * cw, rows * ch, graphics.shades(
            (*_map_colors().values(), theme.MAP_TRAIL, theme.MAP_COVERAGE, theme.GRID, theme.DIM, theme.PURPLE)))
        self.stroke = max(1.5, cw * .15)

    def point(self, x, y):
        cw, ch = self.cell_px
        return (x + .5) * cw / SUBCOLS, (y + .5) * ch / SUBROWS

    def line(self, x0, y0, x1, y1, color):
        self.raster.line(*self.point(x0, y0), *self.point(x1, y1), color, width=self.stroke)

    def dot(self, x, y, color):
        self.raster.dot(*self.point(x, y), color, width=max(3, self.cell_px[0] * .35))

    def draw(self, scr, x, y, hidden):
        # Replace coarse map glyphs, keeping text and fallback aircraft cells.
        # Restore them if the graphic would scroll the terminal.
        previous = []
        for row in range(max(0, -y), min(self.rows, scr.h - y)):
            for col in range(max(0, -x), min(self.columns, scr.w - x)):
                if (col, row) not in hidden:
                    previous.append((x + col, y + row, scr.cells[y + row][x + col]))
                    scr.cell(x + col, y + row, " ", theme.BG, theme.BG)
        if not self.raster.draw(scr, x, y, self.cell_px, hidden=hidden):
            for col, row, cell in previous:
                scr.cell(col, row, *cell)


@lru_cache(maxsize=12)
def _geography(lat, lon, radius):
    # Fetch a little extra around the quantized centre, then project precisely.
    return aircraft_map_data.nearby((lat, lon), radius + 5)


def _basemap_origin(receiver, east_scale, north_scale):
    """The receiver snapped to a quarter of a map pixel.

    The base layers are cached by their origin, and a live fix differs in
    its sixth decimal every second. Re-projecting twenty thousand coastline
    points for a shift the chart cannot show stalled the UI thread, and the
    I/Q consumer behind the GIL, for up to a third of each second."""
    lat, lon = receiver
    north = 0.25 / north_scale / 60.0
    lat = max(-90.0, min(90.0, round(lat / north) * north))
    # The longitude step follows the snapped latitude, or its own jitter
    # would move the snapped longitude by a few nanodegrees per report.
    east = 0.25 / east_scale / (60.0 * max(math.cos(math.radians(lat)), 0.01))
    return lat, (round(lon / east) * east + 180.0) % 360.0 - 180.0


@lru_cache(maxsize=4)
def _geography_raster(geography, receiver, columns, rows, scale, cell_px):
    """Keep detailed static geography out of the per-aircraft-frame work."""
    overlay = _LineOverlay(columns, rows, cell_px)
    colors = _map_colors()
    cx, cy = (columns * SUBCOLS - 1) / 2, (rows * SUBROWS - 1) / 2
    for feature in sorted(geography.polylines, key=lambda line: line.kind == "coast"):
        previous = None
        for lat, lon in feature.points:
            offset = project(receiver, lat, lon)
            current = None if offset is None else (cx + offset[0] * scale * SUBCOLS,
                                                   cy - offset[1] * scale * SUBROWS / 2)
            if previous is not None and current is not None:
                overlay.line(*previous, *current, colors.get(feature.kind, theme.GRID))
            previous = current
    overlay.raster.levels.flags.writeable = False
    return overlay.raster.levels


@lru_cache(maxsize=4)
def _geography_pixels(geography, receiver, columns, rows, scale, reserved):
    """Cache the block basemap, also needed when a native overlay is refused."""
    pixels = Pixels(columns * SUBCOLS, rows * SUBROWS)
    colors = _map_colors()
    cx, cy = (pixels.w - 1) / 2, (pixels.h - 1) / 2
    east_scale, north_scale = scale * SUBCOLS, scale * SUBROWS / 2
    water_labels = []
    # Draw coasts above inland detail; skip movements within coarse pixels.
    for feature in sorted(geography.polylines, key=lambda line: line.kind == "coast"):
        previous, label_point = None, None
        for lat, lon in feature.points:
            offset = project(receiver, lat, lon)
            current = None if offset is None else (
                round(cx + offset[0] * east_scale), round(cy - offset[1] * north_scale))
            if (current is not None and SUBCOLS <= current[0] < pixels.w - SUBCOLS
                    and SUBROWS // 2 <= current[1] < pixels.h - SUBROWS // 2
                    and _cell(current) not in reserved):
                label_point = current
            if current is None or previous is None:
                previous = current
            elif abs(current[0] - previous[0]) > 1 or abs(current[1] - previous[1]) > 1:
                pixels.line(*previous, *current, colors.get(feature.kind, theme.GRID))
                previous = current
        if feature.kind in ("river", "lake") and feature.name and label_point is not None:
            water_labels.append((feature.name, label_point))
    # Callers add changing trails and landmarks to independent mutable rows.
    return tuple(tuple(row) for row in pixels.data), tuple(water_labels)


# These hold colours, or palette positions, of the theme that drew them.
for _cache in (_ink_priority, _overlay_payload, _pixel_cell, _geography_raster, _geography_pixels):
    theme.on_change(_cache.cache_clear)


def _trail(pixels, segments, point):
    """Only draw received observations; gaps stay separate."""
    for segment in segments:
        if len(segment) < 2:
            continue
        previous = None
        # History is already bounded and only the selected track is drawn.
        # Skipping every nth report can cut across turns or hide a brief
        # visible part of a trail whose neighboring reports are offscreen.
        for observation in segment:
            current = point(observation.lat, observation.lon)
            if current is not None and previous is not None:
                pixels.line(*previous, *current, theme.MAP_TRAIL)
            previous = current


def _plane(p, angle, mw, mh, reserved):
    """Rasterize the arrow turned to its on-screen track, centred on the position.

    `p` is in map pixels. Return arrow-grid masks per terminal cell, skipping
    cells reserved for text. An unknown ground track uses a generic aircraft
    symbol instead.
    """
    if angle is None:
        px, py = round(p[0]), round(p[1])
        cell = _cell((px, py))
        return {cell: 0} if 0 <= px < mw * SUBCOLS and 0 <= py < mh * SUBROWS and cell not in reserved else {}
    # Map pixel rows are centred on integers; the arrow row centred nearest
    # the position is (y + 1/2) * 3/2 - 1/2, not 3/2 * y.
    px = math.floor(p[0] * ARROW_COLS / SUBCOLS)
    py = round((p[1] + .5) * ARROW_ROWS / SUBROWS - .5)
    cells = {}
    for dx, dy in _sprite(round(math.degrees(angle)) % 360):
        xx, yy = px + dx, py + dy
        cell = xx // ARROW_COLS, yy // ARROW_ROWS
        if 0 <= xx < mw * ARROW_COLS and 0 <= yy < mh * ARROW_ROWS and cell not in reserved:
            cells[cell] = cells.get(cell, 0) | 1 << ((yy % ARROW_ROWS) * ARROW_COLS + xx % ARROW_COLS)
    return cells


def _coverage_points(coverage, receiver, point):
    """Map pixels of the farthest report per sector, as (sector, point) pairs.

    A report with its own position is drawn where it was heard, so a
    receiver that has moved since does not drag the outline along. Without
    one, the bearing and range are laid out from the current receiver.
    """
    points = []
    for bearing, distance, *position in coverage:
        if (not aircraft_view.number(bearing) or not aircraft_view.number(distance)
                or distance < 0 or distance > 2 * aircraft_view._EARTH_RADIUS_NM):
            continue
        bearing %= 360
        if len(position) == 2 and aircraft_view.valid_position(*position):
            p = point(*position)
        else:
            p = point(*destination(receiver[0], receiver[1], bearing, distance))
        if p is not None:
            points.append((int(bearing // aircraft_stats.SECTOR_DEGREES), p))
    return points


def _coverage(canvas, points):
    """Join the farthest reports of adjacent bearing sectors; lone sectors stay dots."""
    if len(points) > 1:
        for (sector_a, pa), (sector_b, pb) in zip(points, points[1:] + points[:1]):
            if (sector_b - sector_a) % aircraft_stats.SECTORS == 1:
                canvas.line(*pa, *pb, theme.MAP_COVERAGE)
    for _, p in points:
        canvas.dot(*p, theme.MAP_COVERAGE)


def _telemetry_caption(row):
    if row.get("_retained_position"):
        return "LAST FIX %.0fs" % row["_position_age"]
    altitude = "GND" if row.get("alt_baro") == "ground" else aircraft_view.value(row, aircraft_view.altitude_key(row), "%.0f") + "ft"
    altitude += aircraft_view.trend(row)
    track = row.get("track")
    track_text = "%03dT" % (round(track) % 360) if aircraft_view.number(track) and 0 <= track <= 360 else "TRK --"
    return "%s %skt %s" % (altitude, aircraft_view.value(row, "gs", "%.0f"), track_text)


def _track_angle(receiver, position, track):
    """Direction of a ground track after projection onto this chart."""
    if aircraft_view.number(track) and 0 <= track <= 360:
        # The chart is not conformal away from the receiver: turn the
        # sprite to where the track actually leads on screen.
        here = project(receiver, position.lat, position.lon)
        ahead = project(receiver, *destination(position.lat, position.lon, track, .1))
        if here is not None and ahead is not None:
            return math.atan2(ahead[0] - here[0], ahead[1] - here[1])
    return None


def sidebar_size(w, h):
    """Sidebar width and visible aircraft rows for this chart rectangle."""
    return (32, max(1, h - 7)) if w >= 92 and h >= 10 else (0, 0)


def draw(scr, x, y, w, h, *, receiver, rows, selected, radius_nm=50,
         trails=None, available=True, receiver_label="GPS", labels=True,
         sort=None, filter_mode=None, replay=False, empty_lines=(),
         altitude_colours=False, coverage=None, watched=()):
    """Draw offline geography and captioned planes; return visible hit cells.

    Only the selected aircraft shows its observed trail. Live estimates are
    display-only and marked '~'/EST; replay always retains observations.
    Broadcast emergencies are drawn in the alert colour and captioned '!';
    altitude bands colour the other aircraft when `altitude_colours` is set.
    `coverage` is (bearing, NM[, lat, lon]) tuples of this session's farthest reports.
    """
    if w < 10 or h < 3:
        return []
    overlay = bool(getattr(scr, "sixel", False)) and getattr(scr, "cell_px", None)
    sidebar, visible_rows = sidebar_size(w, h)
    mw, mh = w - sidebar - (1 if sidebar else 0), h - 2
    pixels = Pixels(mw * SUBCOLS, mh * SUBROWS)
    line_overlay = _LineOverlay(mw, mh, scr.cell_px) if overlay else None
    cx, cy = (pixels.w - 1) / 2, (pixels.h - 1) / 2
    # Cell widths per nautical mile: the range radius fits the shorter map
    # side with the margins of the earlier grids. Pixels are not square, so
    # each axis gets its own pixel scale and shapes keep their proportions.
    scale = max(1, min(mw - 3, 2 * mh - 3) / 2) / radius_nm
    east_scale, north_scale = scale * SUBCOLS, scale * SUBROWS / 2
    color = theme.LIME if available else theme.DIM
    caption = "N ↑  %g NM " % radius_nm
    scale_nm = radius_nm / 2
    bar_width = round(scale_nm * scale)
    scale_text = "├" + "─" * (bar_width - 1) + "┤ %g NM" % scale_nm
    scale_x = mw - len(scale_text)
    if bar_width < 2 or scale_x <= len(caption) + 2:
        scale_text = ""
    reserved = {(col, 0) for col in range(min(mw, len(caption)))}
    reserved.update((col, 0) for col in range(scale_x, mw) if scale_text)
    legend_swatches, legend_x = [], None
    if altitude_colours:
        legend_swatches = [("ALT", theme.DIM)] + [("\u2586" + label, colour)
                                                  for label, colour in aircraft_view.altitude_legend()]
        legend_width = sum(len(text) + 1 for text, _ in legend_swatches) - 1
        legend_x = len(caption) + 1
        if legend_x + legend_width <= (scale_x if scale_text else mw) - 2:
            reserved.update((col, 0) for col in range(legend_x, legend_x + legend_width))
        else:
            legend_x = None

    def alert_kind(row):
        state = aircraft_view.alert(row)
        return None if state is None else state[0]

    def row_ink(row):
        if row["hex"] == selected:
            return theme.YELLOW
        if not available:
            return color
        kind = alert_kind(row)
        if kind is not None:
            return theme.ALERT if kind == "emergency" else theme.PINK
        if row.get("_retained_position"):
            return theme.CYAN
        if altitude_colours:
            return aircraft_view.altitude_colour(row) or color
        return color

    def point(lat, lon):
        offset = project(receiver, lat, lon)
        if offset is None:
            return None
        return cx + offset[0] * east_scale, cy - offset[1] * north_scale

    def inside(p):
        # Keep a cell clear at the sides and half a cell above and below.
        return (p is not None and SUBCOLS <= p[0] < pixels.w - SUBCOLS
                and SUBROWS // 2 <= p[1] < pixels.h - SUBROWS // 2 and _cell(p) not in reserved)

    def image_fits(image):
        return (x + image[0] + image[2] <= scr.w
                and y + image[1] + image[3] + image[4] < scr.h)

    landmarks, water_labels = [], []
    map_error = ""
    if receiver is not None:
        extent = math.hypot(pixels.w / 2 / east_scale, pixels.h / 2 / north_scale)
        geography = _geography(round(receiver[0], 1), round(receiver[1], 1), math.ceil(extent))
        map_error = geography.error
        origin = _basemap_origin(receiver, east_scale, north_scale)
        if line_overlay is not None:
            line_overlay.raster.levels[:] = _geography_raster(
                geography, origin, mw, mh, scale, scr.cell_px)
        base_pixels, water_labels = _geography_pixels(
            geography, origin, mw, mh, scale, frozenset(reserved))
        pixels.data = [list(row) for row in base_pixels]
        rank_limit = 10 if radius_nm <= 25 else 7 if radius_nm <= 100 else 4
        for landmark in geography.landmarks:
            p = point(landmark.lat, landmark.lon)
            if inside(p) and (landmark.rank <= rank_limit or landmark.kind == "airport"):
                landmarks.append((landmark, p))

    # Keep the receiver discreet. No scope rings, crosshairs or velocity lines.
    # The coverage outline is observed data: the farthest report per bearing.
    rx_cell = _cell((cx, cy))
    if receiver is not None and coverage:
        coverage_points = _coverage_points(coverage, receiver, point)
        _coverage(pixels, coverage_points)
        if line_overlay is not None:
            _coverage(line_overlay, coverage_points)
    if receiver is not None and any(row["hex"] == selected for row in rows):
        # A selected aircraft may have left the map or lost its latest fix;
        # its observed path still provides useful context within this view.
        _trail(pixels, (trails or {}).get(selected, ()), point)
        if line_overlay is not None:
            _trail(line_overlay, (trails or {}).get(selected, ()), point)
    # A trail often passes directly through an airport. Keep the landmark
    # pixel visible even when its label has been switched off or crowded out.
    for landmark, p in landmarks:
        ink = theme.PURPLE if landmark.kind == "airport" else theme.DIM
        pixels.dot(*p, ink)
        if line_overlay is not None:
            line_overlay.dot(*p, ink)
    visible = []
    for row in rows:
        pos = aircraft_motion.position(row, available=available, replay=replay)
        if receiver is None or pos is None:
            continue
        p = point(pos.lat, pos.lon)
        if not inside(p):
            continue
        chosen = row["hex"] == selected
        ink = row_ink(row)
        angle = _track_angle(receiver, pos, row.get("_fix_track", row.get("track")))
        image = None
        if overlay and angle is not None:
            cells, image = _overlay_plane(p, angle, mw, mh, reserved, scr.cell_px, ink)
            # The screen refuses an image that would scroll it; keep a glyph
            # arrow then rather than reserving cells for nothing.
            if image is not None and not image_fits(image):
                image = None
        if image is None:
            cells = _plane(p, angle, mw, mh, reserved)
        visible.append((row, p, ink, cells, pos, image))

    visible.sort(key=lambda item: item[0]["hex"] == selected)
    # Sixel images are emitted after all text. Cut holes for higher-priority
    # glyph aircraft (unknown track or an edge fallback), otherwise a lower
    # arrow would cover their marker while its hit cell still selected them.
    glyph_cells = set()
    for i in range(len(visible) - 1, -1, -1):
        row, p, ink, cells, pos, image = visible[i]
        if image is None:
            glyph_cells.update(cells)
        elif glyph_cells.intersection(cells):
            angle = _track_angle(receiver, pos, row.get("_fix_track", row.get("track")))
            cells, image = _overlay_plane(p, angle, mw, mh, reserved | glyph_cells, scr.cell_px, ink)
            # Cropping its top changes the sixel band alignment, so even a
            # smaller footprint can spill farther down than the original.
            # Markers can also cover every pixel of the arrow; the glyph
            # arrow has its own footprint, so draw and hit-test that rather
            # than keeping an aircraft that is neither drawn nor clickable.
            if image is None or not image_fits(image):
                cells, image = _plane(p, angle, mw, mh, reserved), None
                glyph_cells.update(cells)
            visible[i] = row, p, ink, cells, pos, image

    pixels.draw(scr, x, y)
    scr.put(x, y, caption, theme.CYAN, theme.BG, maxw=mw)
    if scale_text:
        scr.put(x + scale_x, y, scale_text, theme.DIM, theme.BG)
    if legend_x is not None:
        col = legend_x
        for text, colour in legend_swatches:
            scr.put(x + col, y, text, colour, theme.BG)
            col += len(text) + 1
    if receiver is not None:
        scr.cell(x + rx_cell[0], y + rx_cell[1], "+", theme.MAGENTA, theme.BG)

    occupied = set(reserved)
    line_hidden = set(reserved)
    if receiver is not None:
        occupied.add(rx_cell)
        line_hidden.add(rx_cell)
    occupied.update(cell for _, _, _, cells, _, _ in visible for cell in cells)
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
        line_hidden.update(area)
        if address is not None:
            targets.update({(x + col, y + ty): address for col in range(tx, tx + len(text))})
        return True

    for row, p, ink, cells, pos, _ in sorted(visible, key=lambda item: item[0]["hex"] != selected):
        px, py = _cell(p)
        chosen = row["hex"] == selected
        emergency = alert_kind(row) == "emergency"
        last_fix = row.get("_retained_position")
        badge = "!" if emergency else "~" if pos.estimated else "L" if last_fix else ""
        name = aircraft_view.value(row, "flight") if row.get("flight") else row["hex"]
        star = "*" if row["hex"] in watched else ""
        name = ("!" if emergency else "") + ("~" if pos.estimated else "") + star + name[:8]
        if aircraft_view.military_source(row):
            name += " MIL"
        if not labels:
            name = ("!" if emergency else "") + ("~EST" if pos.estimated else "LAST" if last_fix else "")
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
            if badge and cells:
                # A compact estimate badge must sit beside the arrow, never
                # in a cell of it: the arrow spans several cells either way.
                left = min(col for col, _ in cells)
                right = max(col for col, _ in cells)
                top = min(line for _, line in cells)
                bottom = max(line for _, line in cells)
                candidates = ([(right + 1, line) for line in range(top, bottom + 1)]
                              + [(left - 1, line) for line in range(top, bottom + 1)]
                              + [(col, top - 1) for col in range(left, right + 1)]
                              + [(col, bottom + 1) for col in range(left, right + 1)])
                for tx, ty in sorted(candidates, key=lambda cell: abs(cell[0] - px) + 2 * abs(cell[1] - py)):
                    if label(tx, ty, badge, ink, chosen, row["hex"]):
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
                if name not in named and label(px + 1, py, name[:14], theme.MAP_WATER_LABEL):
                    named.add(name)
                    if len(named) == 3:
                        break
    else:
        position_status = receiver_label if receiver_label and receiver_label != "GPS" else "No receiver position"
        row = max(1, mh // 2)
        scr.put(x + 1, y + row, position_status, theme.YELLOW, theme.BG, maxw=mw - 2)
        line_hidden.update((col, row) for col in range(1, 1 + min(len(position_status), mw - 2)))
    if not rows and len(empty_lines) > 1 and receiver is not None:
        row = max(1, mh // 2)
        scr.put(x + 1, y + row, empty_lines[1], theme.DIM, theme.BG, maxw=mw - 2)
        line_hidden.update((col, row) for col in range(1, 1 + min(len(empty_lines[1]), mw - 2)))

    # Draw and hit-test in the same order. Selected pixels win every overlap.
    # Estimate captions/badges reserve their own cells beside the arrows.
    # Overlays go on last, above the text they must not be hidden by.
    overlays = []
    for row, p, ink, cells, pos, image in visible:
        for (px, py), mask in cells.items():
            if mask is not None:
                scr.cell(x + px, y + py, ARROW_GLYPHS[mask] if mask else "✈", ink, theme.BG, row["hex"] == selected)
                line_hidden.add((px, py))
            targets[x + px, y + py] = row["hex"]
        if image is not None:
            overlays.append(image)

    if sidebar:
        sx = x + mw + 1
        scr.vline(sx - 1, y, mh, fg=theme.GRID)
        index = next((i for i, row in enumerate(rows) if row["hex"] == selected), 0)
        scr.put(sx, y, "TRACKED %d/%d | %d in view" % (index + 1 if rows else 0, len(rows), len(visible)),
                theme.CYAN, maxw=sidebar)
        start = max(0, min(index - (visible_rows - 1) // 2, len(rows) - visible_rows))
        shown = rows[start:start + visible_rows]
        show_flags = any(aircraft_view.military_source(row) for row in shown)
        age_width = 3 if show_flags else 4
        header = " CALLSIGN ICAO    ALT ft AGE  DB" if show_flags else "CALLSIGN  ICAO     ALT ft AGE s"
        if any(row["hex"].startswith(("@", "~")) for row in shown):
            header = header.replace("ICAO", "ID  ")
        scr.put(sx, y + 1, header, theme.DIM, maxw=sidebar)
        for i, row in enumerate(shown):
            chosen = row["hex"] == selected
            # Only ACARS needs the eighth cell, and it has no altitude.
            line = "%s%-8s%s%-8s%6s %*s" % (
                ">" if chosen else " ", aircraft_view.value(row, "flight")[:8],
                "*" if row["hex"] in watched else " ", row["hex"],
                aircraft_view.column_value(row, aircraft_view.altitude_key(row), 6, "%.0f"),
                age_width, aircraft_view.column_value(row, "_age", age_width, "%.0f"))
            if aircraft_view.military_source(row):
                line += " MIL"
            scr.put(sx, y + 2 + i, line, row_ink(row), maxw=sidebar)
            targets.update({(sx + col, y + 2 + i): row["hex"] for col in range(sidebar)})
        scr.put(sx, y + mh - 1, "Natural Earth / approximate", theme.DIM, maxw=sidebar)

    chosen = next((row for row in rows if row["hex"] == selected), None)
    if chosen is None:
        info = "No positioned aircraft" if not rows else "No aircraft selected"
        if not rows and empty_lines:
            info = empty_lines[0]
    elif not aircraft_view.valid_position(chosen.get("lat"), chosen.get("lon")):
        info = "%s | No fresh position" % chosen["hex"]
    elif receiver is None:
        info = "%s | No receiver position" % chosen["hex"]
    elif not any(row["hex"] == selected for row, *_ in visible):
        hint = "- zoom out" if radius_nm < RANGES_NM[-1] else "m list"
        info = "%s | Offscreen; %s" % (chosen["hex"], hint)
    elif chosen.get("_retained_position"):
        info = "%s | LAST FIX %.0fs ago" % (chosen["hex"], chosen["_position_age"])
        if w >= 50:
            info += " | OBS RNG NM " + aircraft_view.value(chosen, "_range_nm", "%.1f")
    else:
        info = "%s %s | ALT ft %s | OBS RNG NM %s | AGE s %s" % (
            chosen["hex"], aircraft_view.value(chosen, "flight"),
            aircraft_view.value(chosen, aircraft_view.altitude_key(chosen), "%.0f"),
            aircraft_view.value(chosen, "_range_nm", "%.1f"), aircraft_view.value(chosen, "_age", "%.0f"))
        if w < 80:
            info = "%s ALT %s OBS RNG NM %s AGE s %s" % (
                chosen["hex"], aircraft_view.value(chosen, aircraft_view.altitude_key(chosen), "%.0f"),
                aircraft_view.value(chosen, "_range_nm", "%.1f"), aircraft_view.value(chosen, "_age", "%.0f"))
        if w < 50:
            info = "%s ALT %s AGE s %s" % (chosen["hex"], aircraft_view.value(chosen, aircraft_view.altitude_key(chosen), "%.0f"),
                                               aircraft_view.value(chosen, "_age", "%.0f"))
    if chosen and selected in watched:
        info = "*" + info
    estimate = next((pos for row, _, _, _, pos, _ in visible if row["hex"] == selected), None)
    if estimate is not None and estimate.estimated:
        info = "EST %.1fs | " % estimate.seconds + info
    if chosen and aircraft_view.military_source(chosen) and len(info) + 4 <= w:
        info += " MIL"
    scr.put(x, y + h - 2, info, theme.YELLOW, maxw=w)
    legend = "-/+ range  m list  w labels | ~ EST"
    if sort is not None and filter_mode is not None:
        selection = "s:%s f:%s" % (sort, filter_mode)
        legend = legend + " | " + selection if w >= 70 else "m list | " + selection
        if w < 70 and any(pos.estimated for *_, pos, _ in visible):
            legend = "~EST | " + legend
            if len(legend) > w:
                legend = "~EST | " + selection
        for hint in ("F find", "* watch"):
            if len(legend) + 2 + len(hint) <= w:
                legend += "  " + hint
    if map_error:
        legend = map_error + " | -/+ range  m list"
    if altitude_colours and legend_x is None and not map_error:
        # No room beside the range caption: the swatches replace the key
        # hints, which the key bar and feature menu still provide.
        scr.fill(x, y + h - 1, w, 1)
        col = 0
        for text, colour in legend_swatches:
            if col + len(text) > w:
                break
            scr.put(x + col, y + h - 1, text, colour, maxw=w - col)
            col += len(text) + 1
        if sort is not None and filter_mode is not None and col + len(selection) + 2 <= w:
            scr.put(x + col + 2, y + h - 1, selection, theme.DIM, maxw=w - col - 2)
    else:
        scr.put(x, y + h - 1, legend, theme.DIM, maxw=w)
    if line_overlay is not None:
        line_overlay.draw(scr, x, y, line_hidden)
    for col, line, cols, lines, spill, payload in overlays:
        scr.image(x + col, y + line, cols, lines, payload, spill)
    return [(tx, ty, address) for (tx, ty), address in targets.items()]
