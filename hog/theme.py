# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Colour themes and terminal glyphs for the SPECTRUMHOG UI.

The module attributes are the active palette: ``apply`` rebinds them, and
``theme.NAME`` read while drawing follows the selected theme. Nothing may
keep a colour from import time (a default argument, a module constant); a
cache that holds colours registers with ``on_change``. The module ends by
applying ``DEFAULT``, so an import already has the default theme's colours.
"""
import os
from pathlib import Path

# RGB tuples. Names describe use, not hue, so a theme swap is one edit. The
# values below are the neon theme, collected into NEON further down; every
# theme defines the same slots.
BG = (6, 4, 14)                 # near-black with a blue tint
PANEL_BG = (10, 6, 24)
TEXT = (212, 208, 230)
DIM = (148, 136, 172)          # secondary text stays readable on dark panels
GRID = (56, 40, 92)
CYAN = (0, 240, 255)
MAGENTA = (255, 0, 229)
PINK = (255, 64, 160)
LIME = (57, 255, 20)
YELLOW = (255, 230, 0)
ORANGE = (255, 140, 0)
BLUE = (64, 96, 255)
PURPLE = (140, 60, 255)
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
SHADOW = (40, 32, 56)

BORDER = CYAN
TITLE = MAGENTA
TRACE = LIME
PEAK = MAGENTA
CURSOR = YELLOW
REFERENCE = PINK                # delta marker
LABEL = CYAN
VALUE = YELLOW
WARN = ORANGE
ALERT = (255, 48, 64)           # broadcast emergency: red, distinct from the warm altitude bands
GROUND = (118, 116, 140)        # aircraft reporting on the ground

# Bars and highlighted rows stay dark: accents, hotkeys and MENU_FG are
# drawn on MENU_BG, and MENU_FG is also secondary text on OVERLAY_BG.
MENU_BG = (28, 16, 56)          # DOS-style bars: light-on-dark with neon hotkeys
MENU_FG = (190, 180, 220)
MENU_HOT = YELLOW
STATUS_BG = (120, 0, 150)
STATUS_FG = WHITE

OVERLAY_BG = (16, 8, 48)        # DOS blue, cranked
OVERLAY_FG = (230, 226, 255)
OVERLAY_BORDER = LIME
OVERLAY_TITLE = YELLOW
SELECT_BG = (255, 0, 229)
SELECT_FG = BLACK

# Aircraft map inks. Each is a distinct colour: where features share a cell,
# the map chooses the ink by its identity.
MAP_BORDER = (72, 62, 88)
MAP_RIVER = (28, 80, 112)
MAP_LAKE = (40, 112, 144)
MAP_COAST = (56, 144, 168)
MAP_WATER_LABEL = (48, 112, 144)
MAP_TRAIL = (60, 82, 72)
MAP_COVERAGE = (36, 118, 100)

# Waterfall gradient: black -> deep purple -> blue -> cyan -> magenta -> yellow -> white
WATERFALL_STOPS = [
    (0.00, (4, 2, 10)),
    (0.18, (42, 10, 94)),
    (0.38, (0, 64, 255)),
    (0.56, (0, 240, 255)),
    (0.74, (255, 0, 229)),
    (0.90, (255, 230, 0)),
    (1.00, (255, 255, 255)),
]


def gradient(stops, steps=256):
    """Pre-computed RGB lookup table for a 0..1 value."""
    table = []
    for i in range(steps):
        x = i / (steps - 1)
        for (x0, c0), (x1, c1) in zip(stops, stops[1:]):
            if x0 <= x <= x1:
                t = 0.0 if x1 == x0 else (x - x0) / (x1 - x0)
                table.append(tuple(int(round(a + (b - a) * t)) for a, b in zip(c0, c1)))
                break
        else:
            table.append(stops[-1][1])
    return table


# Logo rows, channel-activity bars and isometric ridges. Flat spectrum
# columns use WATERFALL_STOPS instead, one colour per cell.
TRACE_STOPS = [(0.0, (20, 120, 40)), (0.45, LIME), (0.75, CYAN), (0.92, MAGENTA), (1.0, WHITE)]

COLOURS = (
    "BG", "PANEL_BG", "TEXT", "DIM", "GRID", "CYAN", "MAGENTA", "PINK", "LIME", "YELLOW", "ORANGE",
    "BLUE", "PURPLE", "WHITE", "BLACK", "SHADOW", "BORDER", "TITLE", "TRACE", "PEAK", "CURSOR",
    "REFERENCE", "LABEL", "VALUE", "WARN", "ALERT", "GROUND", "MENU_BG", "MENU_FG", "MENU_HOT",
    "STATUS_BG", "STATUS_FG", "OVERLAY_BG", "OVERLAY_FG", "OVERLAY_BORDER", "OVERLAY_TITLE",
    "SELECT_BG", "SELECT_FG", "MAP_BORDER", "MAP_RIVER", "MAP_LAKE", "MAP_COAST", "MAP_WATER_LABEL",
    "MAP_TRAIL", "MAP_COVERAGE")
GRADIENTS = ("WATERFALL_STOPS", "TRACE_STOPS")

NEON = {name: globals()[name] for name in COLOURS + GRADIENTS}

# 0ct0sec/SGTWARHOG, Spectrum. The instrument uses the same dark glass,
# warm ink and coral selection on every page. Keep the extra radio and
# map roles distinct, including where a flag has black text on its ink.
_GLASS = (16, 40, 41)
_INK = (246, 242, 222)
_CORAL = (255, 149, 115)
_STEEL = (98, 133, 139)
_ICE = (189, 214, 213)
_HEAT = (
    _GLASS, (16, 52, 57), (16, 68, 82), (24, 80, 98),
    (24, 97, 123), (32, 113, 148), (74, 113, 148), (115, 117, 139),
    (156, 117, 139), (197, 121, 131), (238, 125, 123), (238, 145, 123),
    (238, 170, 131), (246, 190, 131), (246, 214, 139), (255, 238, 148),
)
WARHOG = dict(
    BG=(0, 0, 0), PANEL_BG=(8, 20, 16), TEXT=_ICE, DIM=(157, 181, 181), GRID=(57, 80, 82),
    CYAN=(131, 203, 208), MAGENTA=(215, 153, 182), PINK=(242, 130, 130),
    LIME=(156, 211, 176), YELLOW=_HEAT[-1], ORANGE=_CORAL, BLUE=(128, 178, 210),
    PURPLE=(178, 166, 204), WHITE=_INK, BLACK=(0, 0, 0), SHADOW=(38, 63, 65),
    BORDER=_STEEL, TITLE=_INK, TRACE=_INK, PEAK=(172, 190, 189), CURSOR=_HEAT[-1],
    REFERENCE=(245, 156, 179), LABEL=_ICE, VALUE=_INK, WARN=_CORAL, ALERT=(255, 94, 98),
    GROUND=(135, 153, 155),
    MENU_BG=_GLASS, MENU_FG=_ICE, MENU_HOT=_CORAL, STATUS_BG=(8, 20, 16), STATUS_FG=_ICE,
    OVERLAY_BG=(8, 24, 25), OVERLAY_FG=_ICE, OVERLAY_BORDER=_STEEL, OVERLAY_TITLE=_INK,
    SELECT_BG=_CORAL, SELECT_FG=(35, 18, 12),
    MAP_BORDER=(49, 66, 68), MAP_RIVER=(34, 79, 99), MAP_LAKE=(39, 101, 126),
    MAP_COAST=(76, 134, 152), MAP_WATER_LABEL=(104, 170, 189), MAP_TRAIL=(71, 102, 91),
    MAP_COVERAGE=(64, 139, 120),
    WATERFALL_STOPS=[(i / (len(_HEAT) - 1), colour) for i, colour in enumerate(_HEAT)],
    TRACE_STOPS=[(0.0, _STEEL), (0.50, _ICE), (1.0, _INK)],
)

# The EGA cyan of DOS menus and dialogs on a dark teal screen. Bars and the
# selection are black on cyan; every accent keeps its hue at a lower
# saturation and brightness, so a long session is easy on the eyes.
_DOS = (0, 170, 170)            # EGA colour 3
_SAND = (216, 192, 112)
_SAGE = (120, 196, 128)
_CLAY = (214, 148, 92)
_ROSE = (206, 122, 150)
_ORCHID = (180, 116, 180)
DOS_CYAN = dict(
    BG=(5, 16, 20), PANEL_BG=(8, 24, 28), TEXT=(172, 202, 202), DIM=(100, 138, 142), GRID=(26, 60, 66),
    CYAN=_DOS, MAGENTA=_ORCHID, PINK=_ROSE, LIME=_SAGE, YELLOW=_SAND, ORANGE=_CLAY,
    BLUE=(100, 144, 210), PURPLE=(148, 128, 204), WHITE=(226, 238, 236), BLACK=(0, 0, 0),
    SHADOW=(28, 46, 50),
    BORDER=_DOS, TITLE=(116, 222, 222), TRACE=_DOS, PEAK=_ORCHID, CURSOR=_SAND, REFERENCE=_ROSE,
    LABEL=_DOS, VALUE=_SAND, WARN=_CLAY, ALERT=(224, 98, 98), GROUND=(112, 130, 132),
    MENU_BG=(10, 44, 50), MENU_FG=(152, 192, 194), MENU_HOT=_SAND,
    STATUS_BG=(0, 150, 150), STATUS_FG=(0, 0, 0),
    OVERLAY_BG=(8, 30, 36), OVERLAY_FG=(192, 218, 218), OVERLAY_BORDER=(76, 198, 198),
    OVERLAY_TITLE=_SAND, SELECT_BG=(0, 150, 150), SELECT_FG=(0, 0, 0),
    MAP_BORDER=(64, 80, 84), MAP_RIVER=(24, 84, 104), MAP_LAKE=(32, 108, 128), MAP_COAST=(48, 136, 148),
    MAP_WATER_LABEL=(48, 118, 136), MAP_TRAIL=(64, 88, 76), MAP_COVERAGE=(40, 120, 100),
    # Waterfall: black through teal to DOS cyan; only the strongest tenth
    # turns pale and warm, so a busy band stays a calm field of teal.
    WATERFALL_STOPS=[
        (0.00, (3, 10, 12)),
        (0.24, (6, 44, 52)),
        (0.50, (0, 98, 106)),
        (0.74, _DOS),
        (0.89, (120, 214, 200)),
        (0.96, (226, 220, 150)),
        (1.00, (245, 245, 225)),
    ],
    TRACE_STOPS=[(0.0, (10, 74, 80)), (0.58, _DOS), (0.84, (112, 214, 204)), (0.95, (216, 220, 160)),
                 (1.0, (240, 244, 228))],
)

def _grey(level):
    """One achromatic colour. The grayscale theme has no hue to keep apart."""
    return (level, level, level)


# No hue. The same roles stay: black on a light grey for the status bar, the
# selection and the cursor; alerts are white and warnings the step under
# them. Altitude bands and map inks are separate greys, because the map still
# picks a cell by colour identity. The waterfall, and the flat spectrum that
# uses it, brightens from the ground to white.
GRAYSCALE = dict(
    BG=_grey(12), PANEL_BG=_grey(18), TEXT=_grey(220), DIM=_grey(166), GRID=_grey(48),
    CYAN=_grey(210), MAGENTA=_grey(244), PINK=_grey(204), LIME=_grey(178), YELLOW=_grey(250),
    ORANGE=_grey(156), BLUE=_grey(142), PURPLE=_grey(192), WHITE=_grey(232), BLACK=_grey(0),
    SHADOW=_grey(28),
    BORDER=_grey(170), TITLE=_grey(236), TRACE=_grey(160), PEAK=_grey(255), CURSOR=_grey(250),
    REFERENCE=_grey(148), LABEL=_grey(198), VALUE=_grey(250), WARN=_grey(228), ALERT=_grey(255),
    GROUND=_grey(128),
    MENU_BG=_grey(36), MENU_FG=_grey(186), MENU_HOT=_grey(250),
    STATUS_BG=_grey(214), STATUS_FG=_grey(0),
    OVERLAY_BG=_grey(24), OVERLAY_FG=_grey(214), OVERLAY_BORDER=_grey(198), OVERLAY_TITLE=_grey(250),
    SELECT_BG=_grey(226), SELECT_FG=_grey(0),
    MAP_BORDER=_grey(60), MAP_RIVER=_grey(84), MAP_LAKE=_grey(102), MAP_COAST=_grey(118),
    MAP_WATER_LABEL=_grey(134), MAP_TRAIL=_grey(72), MAP_COVERAGE=_grey(152),
    WATERFALL_STOPS=[
        (0.00, _grey(16)),
        (0.18, _grey(48)),
        (0.36, _grey(84)),
        (0.54, _grey(124)),
        (0.72, _grey(168)),
        (0.86, _grey(210)),
        (1.00, _grey(255)),
    ],
    TRACE_STOPS=[(0.0, _grey(42)), (0.45, _grey(108)), (0.75, _grey(168)), (0.92, _grey(214)),
                 (1.0, _grey(245))],
)

# The default comes first: F9 walks the themes in this order.
DEFAULT = "warhog"
THEMES = {"warhog": ("WarHog", WARHOG), "dos-cyan": ("DOS cyan", DOS_CYAN),
          "neon": ("Neon", NEON), "grayscale": ("Grayscale", GRAYSCALE)}
NAMES = tuple(THEMES)
current = DEFAULT
_listeners = []


def on_change(callback):
    """Call `callback` after every theme change; for caches that hold colours."""
    _listeners.append(callback)
    return callback


def apply(name):
    """Make `name` the palette that every later frame draws with."""
    global current, WATERFALL, TRACE_LUT
    palette = THEMES[name][1]
    globals().update(palette)
    WATERFALL = gradient(palette["WATERFALL_STOPS"], steps=48)
    TRACE_LUT = gradient(palette["TRACE_STOPS"], steps=24)
    current = name
    for callback in _listeners:
        callback()


def label(name=None):
    return THEMES[current if name is None else name][0]


def following(name=None):
    """The theme after `name` (default: the active one), wrapping around."""
    return NAMES[(NAMES.index(current if name is None else name) + 1) % len(NAMES)]


def saved_path() -> Path:
    """The per-user choice; relative XDG_CONFIG_HOME values are not valid."""
    configured = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(configured) if configured and Path(configured).is_absolute() else Path.home() / ".config"
    return base / "spectrumhog" / "theme"


def read_saved(path=None):
    """The saved theme name, or None when there is no valid choice on disk."""
    try:
        name = Path(path or saved_path()).read_text(encoding="utf-8", errors="replace")[:64].strip()
    except OSError:
        return None
    return name if name in THEMES else None


def write_saved(name, path=None):
    """Remember `name` for the next session; raises OSError when it cannot."""
    path = Path(path or saved_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(name + "\n", encoding="utf-8")


apply(DEFAULT)

# Glyphs
DOUBLE = {"tl": "╔", "tr": "╗", "bl": "╚", "br": "╝", "h": "═", "v": "║", "lt": "╠", "rt": "╣"}
SINGLE = {"tl": "┌", "tr": "┐", "bl": "└", "br": "┘", "h": "─", "v": "│", "lt": "├", "rt": "┤"}
EIGHTHS = " ▁▂▃▄▅▆▇█"       # vertical eighth blocks, index 0..8
SHADE = "░▒▓█"
HALF_UPPER = "▀"
HALF_LOWER = "▄"

LOGO = [
    "███████ ██████  ███████  ██████ ████████ ██████  ██    ██ ███    ███ ██   ██  ██████   ██████ ",
    "██      ██   ██ ██      ██         ██    ██   ██ ██    ██ ████  ████ ██   ██ ██    ██ ██      ",
    "███████ ██████  █████   ██         ██    ██████  ██    ██ ██ ████ ██ ███████ ██    ██ ██   ███",
    "     ██ ██      ██      ██         ██    ██   ██ ██    ██ ██  ██  ██ ██   ██ ██    ██ ██    ██",
    "███████ ██      ███████  ██████    ██    ██   ██  ██████  ██      ██ ██   ██  ██████   ██████ ",
]
LOGO_SMALL = [
    "▗▄▄▖▗▄▄▖▗▄▄▖▗▄▄▖▗▄▄▄▖▗▄▄▖ ▗▖ ▗▖▗▖  ▗▖▗▖ ▗▖ ▗▄▖  ▗▄▄▖",
    "▐▌  ▐▌ ▐▌▐▌  ▐▌    █  ▐▌ ▐▌▐▌ ▐▌▐▛▚▞▜▌▐▌ ▐▌▐▌ ▐▌▐▌   ",
    " ▀▚▖▐▛▀▘ ▐▛▀▘▐▌    █  ▐▛▀▚▖▐▌ ▐▌▐▌  ▐▌▐▛▀▜▌▐▌ ▐▌▐▌▝▜▌",
    "▗▄▄▞▘▐▌   ▐▙▄▖▝▚▄▄▖█  ▐▌ ▐▌▝▚▄▞▘▐▌  ▐▌▐▌ ▐▌▝▚▄▞▘▝▚▄▞▘",
]
