# SPDX-License-Identifier: GPL-3.0-or-later
"""Responsive task navigation; browsing never touches the receiver."""
import re
import textwrap

from . import theme, widgets
from .features import Action, feature_groups


class FeatureMenu(widgets.Overlay):
    """Task rail on wide terminals, paged groups on compact terminals."""
    key_column = len("  Main key")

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
        self.find_hint = ""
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
        self._find_target = None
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

    def _rail_width(self, w):
        return 19 if w >= 72 else 0

    def _placement(self, scr, capacity, overhead):
        # Anchor the workflow column even when a longer list expands below it.
        rows = min(max(len(self.groups), len(self.actions)), capacity)
        height = max(len(items) for _, items in self.groups) + 6
        return rows, max(1, (scr.h - max(height, rows + overhead)) // 2)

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
        rail = self._rail_width(w)
        # Leave the top bar and notice row free. A floating dialog also
        # leaves the entire receiver status line visible below its shadow.
        limit = scr.h - (2 if w == scr.w else 3)
        overhead = detail_rows + 4
        rows, y = self._placement(scr, max(1, limit - overhead), overhead)
        return w, rows + overhead, rows, detail_rows, rail, y

    def page_rows(self, scr):
        return self._layout(scr)[2]

    def click(self, col, row, size=None):
        # Resizing clears the screen before the menu is painted again. Match
        # the cell buffer too: resizing away and back leaves the same size.
        if (self._painted_screen is None or self._painted_cells is not self._painted_screen.cells
                or (size is not None and size != self._size)):
            return
        if self._find_target and row == self._find_target[0] and col in self._find_target[1]:
            return "F7"
        for x, y, w, group in self._group_targets:
            if y == row and x <= col < x + w:
                self.change_group(group - self.group)
                return
        for x, y, w, index in self._targets:
            if y == row and x <= col < x + w:
                self.selected = index
                return

    def _heading(self, scr, x, y, w, rows, rail):
        ax, body = x + 2 + rail, w - 4
        if self.find_hint:
            scr.put(x + 2, y, " " + self.find_hint + " ", theme.MENU_HOT, theme.OVERLAY_BG, True)
            self._find_target = y, range(x + 3, x + 3 + len(self.find_hint))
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

    def _row_hints(self, action, width):
        key = action.key if len(action.key) == 1 else action.key.title()
        return "", "Enter" if action.key in self.reserved_keys else key

    def draw(self, scr):
        self.invalidate_pointer()
        w, h, rows, detail_rows, rail, y = self._layout(scr)
        x = (scr.w - w) // 2
        body = w - 4
        ax, aw = x + 2 + rail, body - rail
        scr.clear_gutters(x, y, w, h)
        scr.box(x, y, w, h, theme.OVERLAY_BORDER, theme.OVERLAY_BG, theme.DOUBLE,
                self.title, theme.OVERLAY_TITLE, shadow=w < scr.w)
        self._heading(scr, x, y, w, rows, rail)
        self.scroll = max(0, min(self.scroll, max(0, len(self.actions) - rows)))
        if self.selected < self.scroll:
            self.scroll = self.selected
        elif self.selected >= self.scroll + rows:
            self.scroll = self.selected - rows + 1
        self._targets = []
        for offset, action in enumerate(self.actions[self.scroll:self.scroll + rows]):
            index = self.scroll + offset
            group, hint = self._row_hints(action, aw)
            room = aw - (len(group) + self.key_column if group else len(hint)) - 4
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
            if group:
                scr.put(ax + aw - self.key_column - len(group), y + 2 + offset, group,
                        fg if selected else theme.DIM, bg)
            if hint:
                scr.put(ax + aw - len(hint), y + 2 + offset, hint,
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


_SEARCH_ALIASES = {"wi-fi": "wifi", "ads-b": "adsb", "i/q": "iq",
                   "ble": "bluetooth le", "bluetooth": "ble"}
_ALIAS_WORD = re.compile(r"\b(?:" + "|".join(map(re.escape, _SEARCH_ALIASES)) + r")\b")


def _search_text(text):
    """Keep the printed spelling and index common radio abbreviations beside it."""
    return _ALIAS_WORD.sub(lambda match: match[0] + " " + _SEARCH_ALIASES[match[0]], text.casefold())


class Query:
    """Single-line search input. Moving the caret preserves the selected result."""
    limit = 64

    def __init__(self):
        self.text = ""
        self.cursor = 0

    def insert(self, text):
        if not text.isprintable() or len(self.text) + len(text) > self.limit:
            return False
        self.text = self.text[:self.cursor] + text + self.text[self.cursor:]
        self.cursor += len(text)
        return True

    def edit(self, key):
        if key == "LEFT":
            self.cursor = max(0, self.cursor - 1)
        elif key == "RIGHT":
            self.cursor = min(len(self.text), self.cursor + 1)
        elif key == "CTRL-U":
            self.text, self.cursor = "", 0
        elif key in ("BACKSPACE", "DELETE"):
            start = self.cursor - (key == "BACKSPACE")
            if 0 <= start < len(self.text):
                self.text = self.text[:start] + self.text[start + 1:]
                self.cursor = start

    def display(self, width):
        """Show the insertion point and mark either end hidden by the window."""
        line = self.text[:self.cursor] + "▏" + self.text[self.cursor:]
        if len(line) <= width:
            return line
        start = max(0, min(self.cursor - width // 2, len(line) - width))
        end = start + width
        window = line[start:end]
        if start:
            window = "…" + window[1:]
        if end < len(line):
            window = window[:-1] + "…"
        return window


class FeatureSearch(FeatureMenu):
    """Filter the same rendered actions, without changing the browser's group."""
    group_width = 48  # label, workflow and main-view shortcut all fit

    def __init__(self, groups, shortcuts):
        self._shortcuts = shortcuts
        self.field = Query()
        self._results = []
        self._workflows = {}
        super().__init__(groups)
        self.title = "FIND ACTION"

    @property
    def actions(self):
        return self._results

    @property
    def query(self):
        return self.field.text

    def refresh(self, groups):
        if groups != self.groups:
            selected = self.action.identity if self.action else None
            self.groups = groups
            self._detail_cache = None
            self.filter(selected)

    def filter(self, selected=None):
        query = self.query
        self.invalidate_pointer()
        # A word prefix lets "freq" find "frequency" without "log" running
        # into "analog" or "gain" into "scan again". Treat punctuation literally.
        # Keep "wi fi" together so unrelated words like "with filter" do not match.
        words = re.sub(r"\b(?:wi +fi|ads +b|i +q)\b", lambda m: m[0].replace(" ", ""), query.casefold())
        terms = [re.compile(r"(?<!\w)" + re.escape(word)) for word in words.split()]
        shortcut = query.strip()
        # Prefer exact shortcuts, then names, then explanations. Keep menu
        # order within each rank. In particular g and G are different keys.
        matches = []
        self._workflows = {}
        for group, items in self.groups:
            for action in items:
                name = _search_text(group + " " + action.label)
                text = name + " " + _search_text(action.detail)
                keys = self._shortcuts[action.identity]
                if shortcut in keys or (len(shortcut) > 1 and shortcut.upper() in keys):
                    rank = 0
                elif terms and all(term.search(name) for term in terms):
                    rank = 1
                elif terms and all(term.search(text) for term in terms):
                    rank = 2
                else:
                    continue
                matches.append((rank, action))
                self._workflows[action.identity] = group
        self._results = [action for _, action in sorted(matches, key=lambda match: match[0])]
        self.lines = [action.label for action in self.actions]
        self.selected = next((i for i, action in enumerate(self.actions) if action.identity == selected), 0)
        self.scroll = 0

    def _rail_width(self, w):
        return 0

    def _placement(self, scr, capacity, overhead):
        # Grow down from a fixed query row. Leave the mode line visible on
        # taller screens and enough room for hints when there are no results.
        top = 2 if scr.h >= 14 else 1
        return min(max(3, len(self.actions)), capacity - (top - 1)), top

    def _row_hints(self, action, width):
        group = self._workflows[action.identity] if width >= self.group_width else ""
        key = action.key if len(action.key) == 1 else action.key.title()
        return group, key

    def _heading(self, scr, x, y, w, rows, rail):
        prefix = "Find  "
        # Compact results need the full line for the action label. Show the
        # selected workflow beside the query instead.
        headings = ""
        if self.action:
            headings = ("Group  Main key" if w - 4 >= self.group_width else
                        self._workflows[self.action.identity] + "  Key")
        limit = w - 4 - len(prefix) - (len(headings) + 2 if headings else 0)
        scr.fill(x + 1, y + 1, w - 2, 1, bg=theme.MENU_BG)
        scr.put(x + 2, y + 1, prefix, theme.MENU_FG, theme.MENU_BG)
        scr.put(x + 2 + len(prefix), y + 1, self.field.display(limit), theme.MENU_HOT, theme.MENU_BG, True)
        if headings:
            scr.put(x + w - 2 - len(headings), y + 1, headings, theme.MENU_FG, theme.MENU_BG)
        if not self.actions:
            if self.query.strip():
                prompt, example = "No matching actions.", "Backspace to shorten the search."
            else:
                prompt, example = "Type an action, group or shortcut.", "Try log, Session or F6."
            scr.put(x + 2, y + 3, prompt, theme.OVERLAY_TITLE, bold=True)
            scr.put(x + 2, y + 4, example, theme.MENU_FG)
