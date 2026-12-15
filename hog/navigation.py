# SPDX-License-Identifier: GPL-3.0-or-later
"""Responsive task navigation; browsing never touches the receiver."""
import textwrap

from . import theme, widgets
from .features import Action, feature_groups


class FeatureMenu(widgets.Overlay):
    """Task rail on wide terminals, paged groups on compact terminals."""
    def __init__(self, groups, group=0):
        super().__init__("FEATURES", [], selectable=True)
        self.groups = groups
        self.group = (next((i for i, (name, _) in enumerate(groups) if name == group), 0)
                      if isinstance(group, str) else group % len(groups))
        self._positions = {}
        self._targets = []
        self._group_targets = []
        self._size = None
        self._painted_screen = None
        self._detail_cache = None
        self.group_hint = ""
        self.reserved_keys = set()
        self._restore()

    @property
    def group_name(self):
        return self.groups[self.group][0]

    @property
    def actions(self):
        return self.groups[self.group][1]

    @property
    def action(self):
        return self.actions[self.selected] if self.actions else None

    def _remember(self):
        if self.action:
            self._positions[self.group_name] = (self.action.key, self.scroll)

    def _restore(self):
        key, scroll = self._positions.get(self.group_name, (None, 0))
        if key is None:
            # Start on the current mode, without jumping to enabled toggles
            # such as automatic gain or peak hold in the settings groups.
            key = next((action.key for action in self.actions
                        if action.active and action.key.isdigit()), None)
        self.selected = next((i for i, action in enumerate(self.actions) if action.key == key), 0)
        self.scroll = scroll if key is not None else 0
        self.lines = [action.label for action in self.actions]
        # Ignore pointer coordinates from a previously drawn group.
        self.invalidate_pointer()

    def invalidate_pointer(self):
        super().invalidate_pointer()
        self._targets = []
        self._group_targets = []
        self._size = None
        self._painted_screen = None

    def refresh(self, groups):
        if groups == self.groups:
            return
        name = self.group_name
        self._remember()
        self.groups = groups
        self.group = next((i for i, (label, _) in enumerate(groups) if label == name), 0)
        self._restore()
        self._detail_cache = None

    def change_group(self, delta):
        self._remember()
        self.group = (self.group + delta) % len(self.groups)
        self._restore()

    @staticmethod
    def body_width(scr):
        # Use the edges on small terminals. A two-column strip of the plot
        # on either side used to leave partial labels and stray status text.
        return (scr.w if scr.w < 104 else 96) - 4

    def _layout(self, scr):
        body = self.body_width(scr)
        # Keep the list still while moving between actions. Long descriptions
        # in another workflow should not push these actions off the page.
        if self._detail_cache is None or self._detail_cache[0] != body:
            details = {action.detail: textwrap.wrap(action.detail, body)
                       for _, actions in self.groups for action in actions}
            self._detail_cache = body, details
        details = self._detail_cache[1]
        detail_rows = max((len(details[a.detail]) for a in self.actions), default=1)
        w = body + 4
        rail = 19 if w >= 72 else 0
        # Leave the top bar and notice row free. A floating dialog also
        # leaves the entire receiver status line visible below its shadow.
        limit = scr.h - (2 if w == scr.w else 3)
        rows = min(max(len(self.groups), len(self.actions)), max(1, limit - detail_rows - 4))
        h = rows + detail_rows + 4
        return w, h, rows, detail_rows, rail

    def page_rows(self, scr):
        return self._layout(scr)[2]

    def click(self, col, row, size=None):
        # Resizing clears the screen before the menu is painted again. Match
        # the cell buffer too: resizing away and back leaves the same size.
        if (self._painted_screen is None or self._painted_cells is not self._painted_screen.cells
                or (size is not None and size != self._size)):
            return
        for x, y, w, group in self._group_targets:
            if y == row and x <= col < x + w:
                self.change_group(group - self.group)
                return
        for x, y, w, index in self._targets:
            if y == row and x <= col < x + w:
                self.selected = index
                return

    def draw(self, scr):
        self.invalidate_pointer()
        w, h, rows, detail_rows, rail = self._layout(scr)
        # Anchor the workflow column even when a longer list expands below it.
        height = max(len(items) for _, items in self.groups) + 6
        x, y = (scr.w - w) // 2, max(1, (scr.h - max(height, h)) // 2)
        body = w - 4
        ax, aw = x + 2 + rail, body - rail
        scr.clear_gutter(x, y, h)
        scr.box(x, y, w, h, theme.OVERLAY_BORDER, theme.OVERLAY_BG, theme.DOUBLE,
                "FEATURES", theme.OVERLAY_TITLE, shadow=w < scr.w)
        self._group_targets = []
        if rail:
            start = max(0, min(self.group - rows + 1, len(self.groups) - rows))
            heading = ("WORKFLOWS" if len(self.groups) <= rows else
                       "GROUPS %d-%d/%d" % (start + 1, start + rows, len(self.groups)))
            scr.put(x + 2, y + 1, heading, theme.MENU_FG, maxw=rail - 3)
            for offset, (name, actions) in enumerate(self.groups[start:start + rows]):
                index = start + offset
                active = index == self.group
                fg = theme.OVERLAY_TITLE if active else theme.OVERLAY_FG
                bg = theme.MENU_BG if active else theme.OVERLAY_BG
                label = ("> " if active else "  ") + name
                label = label.ljust(rail - 5) + str(len(actions)).rjust(2)
                scr.put(x + 1, y + 2 + offset, label.ljust(rail - 1), fg, bg, active)
                self._group_targets.append((x + 1, y + 2 + offset, rail - 1, index))
            for offset in range(rows + 1):
                scr.put(ax - 2, y + 1 + offset, "│", theme.GRID)
            scr.put(ax, y + 1, self.group_name, theme.OVERLAY_TITLE, bold=True)
        else:
            scr.put(x + 2, y + 1, "<", theme.OVERLAY_TITLE, bold=True)
            heading = "%s %d/%d" % (self.group_name, self.group + 1, len(self.groups))
            scr.put(x + 4, y + 1, heading, theme.OVERLAY_TITLE, maxw=body - 4)
            scr.put(x + w - 3, y + 1, ">", theme.OVERLAY_TITLE, bold=True)
            self._group_targets = [(x + 1, y + 1, 3, (self.group - 1) % len(self.groups)),
                                   (x + w - 4, y + 1, 3, (self.group + 1) % len(self.groups))]
        if any(action.active for action in self.actions):
            scr.put(x + w - (18 if rail else 13), y + 1, "* active", theme.MENU_FG)
        self.scroll = max(0, min(self.scroll, max(0, len(self.actions) - rows)))
        if self.selected < self.scroll:
            self.scroll = self.selected
        elif self.selected >= self.scroll + rows:
            self.scroll = self.selected - rows + 1
        self._targets = []
        for offset, action in enumerate(self.actions[self.scroll:self.scroll + rows]):
            index = self.scroll + offset
            key = action.key if len(action.key) == 1 else action.key.title()
            if action.key in self.reserved_keys:
                key = "Enter"
            room = aw - len(key) - 4
            label = action.label if len(action.label) <= room else action.label[:room - 3] + "..."
            selected = index == self.selected
            fg, bg = ((theme.SELECT_FG, theme.SELECT_BG) if selected
                      else (theme.OVERLAY_FG, theme.OVERLAY_BG))
            scr.fill(ax - 1, y + 2 + offset, aw + 2, 1, fg=fg, bg=bg)
            if selected:
                scr.put(ax - 1, y + 2 + offset, ">", fg, bg, True)
            if action.active:
                scr.put(ax, y + 2 + offset, "*", fg if selected else theme.VALUE, bg, True)
            scr.put(ax + 2, y + 2 + offset, label, fg, bg, selected)
            scr.put(ax + aw - len(key), y + 2 + offset, key,
                    fg if selected else theme.CYAN, bg, True)
            self._targets.append((ax - 1, y + 2 + offset, aw + 2, index))
        if rail and self.actions:
            position = "%d/%d" % (self.selected + 1, len(self.actions))
            scr.put(x + w - len(position) - 2, y + 1, position, theme.MENU_FG)
        elif self.actions:
            position = " %d/%d " % (self.selected + 1, len(self.actions))
            scr.put(x + w - len(position) - 2, y, position, theme.OVERLAY_TITLE, theme.OVERLAY_BG)
        if len(self.actions) > rows:
            pos = round(self.scroll * (rows - 1) / (len(self.actions) - rows))
            for offset in range(rows):
                scr.put(x + w - 1, y + 2 + offset, "█" if offset == pos else "░", theme.OVERLAY_BORDER)
        dy = y + h - detail_rows - 2
        scr.fill(x + 1, dy, w - 2, detail_rows, bg=theme.MENU_BG)
        if self.action:
            for offset, line in enumerate(self._detail_cache[1][self.action.detail]):
                scr.put(x + 2, dy + offset, line, theme.OVERLAY_FG, maxw=body)
        scr.put(x + 2, y + h - 2, self.group_hint, theme.MENU_FG, maxw=body)
        scr.put(x + 2, y + h - 1, " " + self.footer + " ", theme.OVERLAY_TITLE,
                theme.OVERLAY_BG, maxw=body)
        self._size = (scr.w, scr.h)
        self._painted_cells = scr.cells
        self._painted_screen = scr
