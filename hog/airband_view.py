# SPDX-License-Identifier: GPL-3.0-or-later
"""Listening dashboard styling and pointer targets for existing radio actions."""
from . import theme, widgets


class AirbandOverlay(widgets.Overlay):
    """A paged radio panel: arrows tune, only visible controls accept clicks."""

    def __init__(self):
        super().__init__("AIRBAND LISTEN / ADS-B PAUSED", [], width=84,
                         footer="Esc / L resume 1090 MHz", shadow=False)
        self.targets = []
        self._size = None
        self.reset()

    def reset(self):
        self.lines = []
        self._styles = {}
        self._actions = []
        self.recall = {}
        self.scroll = 0
        self.targets = []

    def line(self, text, color=theme.OVERLAY_FG, style=None, key=None):
        row = len(self.lines)
        columns = self.width - 4
        text = text if len(text) <= columns else text[:columns - 3] + "..."
        self.lines.append((text, color))
        if style:
            self._styles[row] = style
        if key:
            self._actions.append((row, 0, columns, key, False))

    def actions(self, items, prefix=""):
        """Draw complete buttons only; never leave a clipped, clickable label."""
        row, text = len(self.lines), prefix
        for key, label, active in items:
            name = {"SPACE": "Space", "TAB": "Tab", "LEFT": "Left", "RIGHT": "Right",
                    "UP": "Up", "DOWN": "Down"}.get(key, key)
            button = "[%s] %s" % (name, label)
            start = len(text) + (2 if text else 0)
            if start + len(button) > self.width - 4:
                break
            text = text.ljust(start) + button
            self._actions.append((row, start, len(button), key, active))
        self.line(text, theme.CYAN)

    def click(self, col, row, size):
        # A resize can arrive before the next paint. Old coordinates no longer
        # describe a visible control, so wait for the new frame.
        if size != self._size:
            return None
        return next((key for x, y, width, key in self.targets
                     if row == y and x <= col < x + width), None)

    def draw(self, scr):
        # Listening owns the work area. Fragments of the cached aircraft view
        # must not look like live telemetry around the edges of this panel.
        scr.fill(0, 1, scr.w, scr.h - 2)
        scr.images = []
        super().draw(scr)
        w, h = self.width, self.page_rows(scr) + 4
        x, y = (scr.w - w) // 2 + 2, (scr.h - h) // 2 + 2
        columns = w - 4
        for row, style in self._styles.items():
            text, color = self.lines[row]
            if style == "section":
                scr.hline(x, y + row, columns, fg=theme.GRID)
                scr.put(x, y + row, text + " ", theme.CYAN, theme.OVERLAY_BG, True, maxw=columns)
            else:
                bg = theme.MENU_BG if style in ("hero", "tuned") else theme.OVERLAY_BG
                scr.fill(x, y + row, columns, 1, " ", color, bg)
                scr.put(x, y + row, text, color, bg, True, maxw=columns)
        self.targets = []
        for row, start, width, key, active in self._actions:
            if row >= self.page_rows(scr):
                continue
            self.targets.append((x + start, y + row, width, key))
            if key in self.recall:
                continue  # Preserve the tuned/locked-out row's own styling.
            text = self.lines[row][0][start:start + width]
            scr.put(x + start, y + row, text, theme.BLACK if active else theme.CYAN,
                    theme.CYAN if active else theme.MENU_BG, True)
        footer = " " + self.footer + " "
        fx = max(x - 1, x + w - 3 - len(footer) - 1)
        # Frequency-entry footer is an input prompt, not a close button.
        if self.footer == "Esc / L resume 1090 MHz":
            self.targets.append((fx, y + h - 3, min(len(footer), x + w - 3 - fx), "ESC"))
        self._size = (scr.w, scr.h)
