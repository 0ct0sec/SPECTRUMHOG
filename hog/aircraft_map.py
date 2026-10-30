# SPDX-License-Identifier: GPL-3.0-or-later
"""North-up vector scope rendered as square half-cell terminal pixels."""
import math
from functools import lru_cache

from . import aircraft_map_data, aircraft_view, theme

RANGES_NM = (5, 10, 25, 50, 100, 200)
VECTOR_SECONDS = 60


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


def destination(lat, lon, track, distance_nm):
    """Spherical destination for a reported true ground track and distance."""
    angle = distance_nm / aircraft_view._EARTH_RADIUS_NM
    lat, lon, bearing = map(math.radians, (lat, lon, track))
    out_lat = math.asin(max(-1, min(1, math.sin(lat) * math.cos(angle)
                                  + math.cos(lat) * math.sin(angle) * math.cos(bearing))))
    out_lon = lon + math.atan2(math.sin(bearing) * math.sin(angle) * math.cos(lat),
                              math.cos(angle) - math.sin(lat) * math.sin(out_lat))
    return math.degrees(out_lat), (math.degrees(out_lon) + 180) % 360 - 180


class Pixels:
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
        steps = max(1, math.ceil(max(abs(bx - ax), abs(by - ay))))
        for i in range(steps + 1):
            t = i / steps
            self.dot(ax + (bx - ax) * t, ay + (by - ay) * t, color)

    def draw(self, scr, x, y):
        for row in range(self.h // 2):
            for col in range(self.w):
                top, bottom = self.data[row * 2][col], self.data[row * 2 + 1][col]
                scr.cell(x + col, y + row, " " if top == bottom else "▀", top, bottom)


@lru_cache(maxsize=12)
def _geography(lat, lon, radius):
    # Fetch a little extra around the quantized centre, then project precisely.
    return aircraft_map_data.nearby((lat, lon), radius + 5)


def draw(scr, x, y, w, h, *, receiver, rows, selected, radius_nm=50,
         trails=None, available=True, receiver_label="GPS", labels=True,
         sort=None, filter_mode=None):
    """Draw geography, observed tracks and 60-second ground-velocity vectors.

    Returns visible aircraft hit targets in screen cell coordinates.
    """
    if w < 10 or h < 3:
        return []
    sidebar = 32 if w >= 92 and h >= 10 else 0
    mw, mh = w - sidebar - (1 if sidebar else 0), h - 2
    pixels = Pixels(mw, mh * 2)
    cx, cy = (mw - 1) / 2, (mh * 2 - 1) / 2
    scale = max(1, min(mw - 3, mh * 2 - 3) / 2) / radius_nm
    color = theme.LIME if available else theme.DIM
    caption = "N ↑  %g NM " % radius_nm
    reserved = {(col, 0) for col in range(min(mw, len(caption)))}

    def point(lat, lon):
        offset = project(receiver, lat, lon)
        if offset is None:
            return None
        return cx + offset[0] * scale, cy - offset[1] * scale

    def inside(p):
        return (p is not None and 1 <= p[0] < mw - 1 and 1 <= p[1] < mh * 2 - 1
                and (round(p[0]), round(p[1]) // 2) not in reserved)

    for fraction in (.5, 1):
        radius = radius_nm * fraction * scale
        for step in range(max(24, round(radius * 7))):
            angle = step * 2 * math.pi / max(24, round(radius * 7))
            pixels.dot(cx + math.cos(angle) * radius, cy + math.sin(angle) * radius, theme.GRID)
    for i in range(0, mw, 4):
        pixels.dot(i, cy, theme.GRID)
    for i in range(0, mh * 2, 4):
        pixels.dot(cx, i, theme.GRID)

    landmarks, water_labels = [], []
    map_error = ""
    if receiver is not None:
        # Include the rectangular corners beyond the circular range ring.
        extent = math.hypot(mw / 2, mh) / scale
        geography = _geography(round(receiver[0], 1), round(receiver[1], 1), math.ceil(extent))
        map_error = geography.error
        palette = {"coast": (32, 100, 132), "river": (28, 80, 120), "lake": (32, 100, 132)}
        for feature in geography.polylines:
            previous = None
            label_point = None
            for lat, lon in feature.points:
                current = point(lat, lon)
                if current is not None and previous is not None:
                    pixels.line(*previous, *current, palette.get(feature.kind, theme.GRID))
                if inside(current):
                    label_point = current
                previous = current
            if feature.name and label_point is not None:
                water_labels.append((feature.name, label_point))
        for landmark in geography.landmarks:
            p = point(landmark.lat, landmark.lon)
            if inside(p):
                landmarks.append((landmark, p))
                pixels.dot(*p, theme.PURPLE if landmark.kind == "airport" else theme.DIM)

    visible = []
    for row in rows:
        if receiver is None or not aircraft_view.valid_position(row.get("lat"), row.get("lon")):
            continue
        p = point(row["lat"], row["lon"])
        if not inside(p):
            continue
        chosen = row["hex"] == selected
        ink = theme.YELLOW if chosen else color
        for segment in (trails or {}).get(row["hex"], ()):
            if len(segment) < 2:
                continue
            # The terminal cannot resolve every one-second observation. Bound
            # projection work in dense airspace, retaining actual observations
            # and both endpoints without joining separate reception segments.
            stride = max(1, math.ceil((len(segment) - 1) / 47))
            sampled = segment[::stride]
            if sampled[-1] != segment[-1]:
                sampled += (segment[-1],)
            previous = None
            for observation in sampled:
                current = point(observation.lat, observation.lon)
                if current is not None and previous is not None:
                    if (round(current[0]), round(current[1])) != (round(previous[0]), round(previous[1])):
                        pixels.line(*previous, *current, theme.PURPLE if chosen else (27, 88, 63))
                previous = current
        speed, track = row.get("gs"), row.get("track")
        valid_track = aircraft_view.number(track) and 0 <= track <= 360
        glyph = "◆"
        if valid_track:
            heading = point(*destination(row["lat"], row["lon"], track, .1))
            if heading is not None:
                angle = math.atan2(heading[0] - p[0], p[1] - heading[1])
                glyph = "↑↗→↘↓↙←↖"[round(math.degrees(angle) / 45) % 8]
            if available and aircraft_view.number(speed) and 0 < speed <= 2000:
                end = point(*destination(row["lat"], row["lon"], track, speed * VECTOR_SECONDS / 3600))
                if end is not None:
                    pixels.line(*p, *end, ink)
                    angle = math.atan2(end[0] - p[0], p[1] - end[1])
                    # The end tick marks a prediction, not an observation.
                    pixels.dot(end[0] + math.cos(angle), end[1] + math.sin(angle), ink)
        pixels.dot(*p, ink)
        visible.append((row, p, ink, glyph))

    if receiver is not None:
        pixels.line(cx - 2, cy, cx + 2, cy, theme.MAGENTA)
        pixels.line(cx, cy - 2, cx, cy + 2, theme.MAGENTA)
    pixels.draw(scr, x, y)
    scr.put(x, y, caption, theme.CYAN, theme.BG, maxw=mw)

    # Reserve labels from most important to least important. Coordinates stay
    # in pixels; labels and clickable markers occupy whole terminal cells.
    occupied = set(reserved)
    occupied.update((round(p[0]), min(mh - 1, round(p[1]) // 2)) for _, p, _, _ in visible)

    def label(tx, ty, text, ink, bold=False):
        text = text[:max(0, mw - tx)]
        if tx < 0 or ty < 0 or ty >= mh or not text:
            return False
        area = {(col, ty) for col in range(tx, tx + len(text))}
        if occupied.intersection(area):
            return False
        scr.put(x + tx, y + ty, text, ink, theme.BG, bold, maxw=mw - tx)
        occupied.update(area)
        return True

    targets = []
    for row, p, ink, glyph in sorted(visible, key=lambda item: item[0]["hex"] != selected):
        px, py = round(p[0]), min(mh - 1, round(p[1]) // 2)
        scr.cell(x + px, y + py, glyph, ink, theme.BG, row["hex"] == selected)
        occupied.add((px, py))
        targets.append((x + px, y + py, row["hex"]))
        if labels:
            name = aircraft_view.value(row, "flight") if row.get("flight") else row["hex"]
            name = name[:8]
            for tx, ty in ((px + 2, py), (px - len(name) - 2, py), (px + 1, py - 1)):
                if label(tx, ty, name, ink, row["hex"] == selected):
                    break
    if receiver is not None:
        label(round(cx) + 2, round(cy) // 2, "RX", theme.MAGENTA)
        if labels:
            for landmark, p in sorted(landmarks, key=lambda item: item[0].rank)[:60]:
                px, py = round(p[0]), min(mh - 1, round(p[1]) // 2)
                name = ("+" if landmark.kind == "airport" else "·") + (landmark.code or landmark.name)[:16]
                for tx, ty in ((px + 1, py), (px - len(name), py - 1), (px + 1, py + 1)):
                    if label(tx, ty, name, theme.PURPLE if landmark.kind == "airport" else theme.DIM):
                        break
            named = set()
            for name, p in water_labels:
                if name not in named and label(round(p[0]) + 1, round(p[1]) // 2, name[:14], (48, 112, 144)):
                    named.add(name)
                    if len(named) == 3:
                        break
    else:
        scr.put(x + 1, y + max(1, mh // 2), "Waiting for GPS lock", theme.YELLOW, maxw=mw - 2)
    # Crowded tracks must not erase the selected aircraft's marker.
    for row, p, ink, glyph in visible:
        if row["hex"] == selected:
            scr.cell(x + round(p[0]), y + min(mh - 1, round(p[1]) // 2), glyph, ink, theme.BG, True)

    if sidebar:
        sx = x + mw + 1
        scr.vline(sx - 1, y, mh, fg=theme.GRID)
        scr.put(sx, y, "TRACKED / %d in view" % len(visible), theme.CYAN, maxw=sidebar)
        scr.put(sx, y + 1, "ICAO    ALT ft  RNG NM  AGE s", theme.DIM, maxw=sidebar)
        index = next((i for i, row in enumerate(rows) if row["hex"] == selected), 0)
        start = max(0, index - max(0, mh - 6) // 2)
        for i, row in enumerate(rows[start:start + max(1, mh - 5)]):
            chosen = row["hex"] == selected
            line = "%s%-7s %6s %6s %5s" % (
                ">" if chosen else " ", row["hex"], aircraft_view.value(row, "alt_baro", "%.0f"),
                aircraft_view.value(row, "_range_nm", "%.1f"), aircraft_view.value(row, "_age", "%.0f"))
            scr.put(sx, y + 2 + i, line, theme.YELLOW if chosen else color, maxw=sidebar)
            # Every visible cell in a sidebar row selects its aircraft.
            targets.extend((sx + col, y + 2 + i, row["hex"]) for col in range(sidebar))
        scr.put(sx, y + mh - 2, "+ airport  · city  + RX", theme.DIM, maxw=sidebar)
        scr.put(sx, y + mh - 1, "Natural Earth / approximate", theme.DIM, maxw=sidebar)

    chosen = next((row for row in rows if row["hex"] == selected), None)
    if chosen is None:
        info = "No positioned aircraft" if not rows else "No aircraft selected"
    elif not aircraft_view.valid_position(chosen.get("lat"), chosen.get("lon")):
        info = "%s | No fresh position" % chosen["hex"]
    elif receiver is None:
        info = "%s | No receiver position" % chosen["hex"]
    elif not any(row["hex"] == selected for row, _, _, _ in visible):
        hint = "- zoom out" if radius_nm < RANGES_NM[-1] else "m list"
        info = "%s | Offscreen; %s" % (chosen["hex"], hint)
    else:
        info = "%s %s | ALT ft %s | RNG NM %s | AGE s %s" % (
            chosen["hex"], aircraft_view.value(chosen, "flight"),
            aircraft_view.value(chosen, "alt_baro", "%.0f"),
            aircraft_view.value(chosen, "_range_nm", "%.1f"), aircraft_view.value(chosen, "_age", "%.0f"))
        if w < 80:
            info = "%s ALT %s RNG NM %s AGE s %s" % (
                chosen["hex"], aircraft_view.value(chosen, "alt_baro", "%.0f"),
                aircraft_view.value(chosen, "_range_nm", "%.1f"), aircraft_view.value(chosen, "_age", "%.0f"))
        if w < 50:
            info = "%s ALT %s AGE s %s" % (chosen["hex"], aircraft_view.value(chosen, "alt_baro", "%.0f"),
                                               aircraft_view.value(chosen, "_age", "%.0f"))
    scr.put(x, y + h - 2, info, theme.YELLOW, maxw=w)
    legend = "-/+ range  m list  w labels | vectors +60s | trails 5m"
    if not sidebar:
        legend = "-/+ range  m list  w labels | Natural Earth"
    if sort is not None and filter_mode is not None:
        selection = "s:%s f:%s" % (sort, filter_mode)
        legend = legend + " | " + selection if w >= 70 else "m list | " + selection
    if map_error:
        legend = map_error + " | -/+ range  m list"
    scr.put(x, y + h - 1, legend, theme.DIM, maxw=w)
    return targets
