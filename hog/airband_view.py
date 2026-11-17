# SPDX-License-Identifier: GPL-3.0-or-later
"""Listening dashboard styling and pointer targets for existing radio actions."""
from . import theme, widgets


def _button_text(item):
    key, label, _ = item
    name = {"SPACE": "Space", "TAB": "Tab", "LEFT": "Left", "RIGHT": "Right",
            "UP": "Up", "DOWN": "Down"}.get(key, key)
    return "[%s] %s" % (name, label)


class AirbandOverlay(widgets.Overlay):
    """A paged radio panel: arrows tune, only visible controls accept clicks."""

    def __init__(self):
        super().__init__("AIRBAND LISTEN / ADS-B PAUSED", [], width=84,
                         footer="", shadow=False)
        self.close_key = None
        self.targets = []
        self._size = None
        self._painted_screen = None
        self.reset()

    def reset(self):
        self.lines = []
        self._styles = {}
        self._actions = []
        self.recall = {}
        self.scroll = 0
        self.targets = []

    def line(self, text, color=None, style=None, key=None):
        row = len(self.lines)
        columns = self.width - 4
        text = text if len(text) <= columns else text[:columns - 3] + "..."
        self.lines.append((text, theme.OVERLAY_FG if color is None else color))
        if style:
            self._styles[row] = style
        if key:
            self._actions.append((row, 0, columns, key, False))

    def actions(self, items, prefix=""):
        """Draw complete buttons only; never leave a clipped, clickable label."""
        row, text = len(self.lines), prefix
        for key, label, active in items:
            button = _button_text((key, label, active))
            start = len(text) + (2 if text else 0)
            if start + len(button) > self.width - 4:
                break
            text = text.ljust(start) + button
            self._actions.append((row, start, len(button), key, active))
        self.line(text, theme.CYAN)

    def action_rows(self, groups, prefix=""):
        """Pack related buttons together so a +/- pair never loses one side."""
        rows, current = [], []
        used, columns = 0, self.width - 4 - (len(prefix) + 2 if prefix else 0)
        for group in groups:
            width = sum(len(_button_text(item)) for item in group) + 2 * (len(group) - 1)
            if not group or width > columns:
                continue
            if current and used + 2 + width > columns:
                rows.append(current)
                current, used = [], 0
            used += width + (2 if current else 0)
            current.extend(group)
        if current:
            rows.append(current)
        return rows

    def controls(self, button, *, rows, scan, skipped, buffering, wide):
        """One shared control dock; reserve space for channels before reflowing.

        Priority determines which complete rows fit, never the order in which
        they are drawn. Switching channel lists therefore leaves controls put.
        """
        candidates = []

        def group(label, groups, priority, first_priority=None):
            prefix = label.ljust(6) if wide else ""
            for index, items in enumerate(self.action_rows(groups, prefix)):
                rank = first_priority if index == 0 and first_priority is not None else priority
                candidates.append((rank, prefix if index == 0 else " " * len(prefix), items))

        group("Tune", [[button('f'), button('p'), button('?')]], 0)
        if wide:
            group("Step", [[button('LEFT'), button('RIGHT')],
                           [button('UP'), button('DOWN')]], 4)
        group("Audio", [[button('m'), button('SPACE')], [button('C')],
                        [button('-'), button('+')]], 2, first_priority=0)
        group("Filter", [[button(','), button('.')], [button('e')]], 3)
        group("Scan", [[button('s'), button('v')]], 1)
        if scan:
            group("", [[button('N'), button('n')], [button('d'), button('r')]], 0)
        elif skipped:
            group("", [[button('r')]], 2)
        if buffering:
            group("Replay", [[button('B')], [button('['), button(']')],
                             [button('{'), button('\\')]], 5)
        else:
            group("Buffer", [[button('B')]], 5)
        chosen = set(sorted(range(len(candidates)), key=lambda i: candidates[i][0])[:rows])
        for index, (_, prefix, items) in enumerate(candidates):
            if index in chosen:
                self.actions(items, prefix=prefix)

    def click(self, col, row, size):
        # A resize can arrive before the next paint. Old coordinates no longer
        # describe a visible control, so wait for the new frame.
        if (size != self._size or self._painted_screen is None
                or self._painted_cells is not self._painted_screen.cells):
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
        if self.close_key is not None:
            self.targets.append((fx, y + h - 3, min(len(footer), x + w - 3 - fx), self.close_key))
        self._size = (scr.w, scr.h)
        self._painted_screen = scr
