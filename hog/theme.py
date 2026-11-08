# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 0ct0 <0ct0sec@users.noreply.github.com>
"""Neon-on-black palette and DOS-style glyphs for the SPECTRUMHOG UI."""

# RGB tuples. Names describe use, not hue, so a theme swap is one edit.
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


WATERFALL = gradient(WATERFALL_STOPS, steps=48)
# Spectrum bars: lime at the floor through cyan to magenta/white at the top.
TRACE_STOPS = [(0.0, (20, 120, 40)), (0.45, LIME), (0.75, CYAN), (0.92, MAGENTA), (1.0, WHITE)]
TRACE_LUT = gradient(TRACE_STOPS, steps=24)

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
