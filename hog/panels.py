# SPDX-License-Identifier: GPL-3.0-or-later
"""Panel lifecycles and local navigation, composed around drawing widgets.

A controller owns the workflow; its ``view`` only paints and scrolls. Receiver
commands still pass through the application's helpers and the action catalogue.
"""
from __future__ import annotations

import math
import textwrap
import time

from . import actions, airband_view, aircraft, aircraft_history, aircraft_sources, aircraft_view, user_config, helptext, listen_channels, navigation, theme, ui_controls, widgets
from .mediatek import LONG_SAMPLES
from .mesh_nodes import age_text, field_label, field_value


class Panel:
    kind = ""
    title = ""
    renderer = None
    width = None
    footer_margin = 4
    invalidates_on_change = False

    def __init__(self, app, *, parent=None, mhz=None):
        self.app = app
        self.parent = parent
        self.profile_key = app.state.profile.key
        self.mode = app._input_mode()
        self.opened = False
        self.closed = False
        self.view = widgets.Overlay(self.title, [], width=self.width, footer="")

    @classmethod
    def validate(cls, app, mhz=None):
        return True

    def valid(self):
        return self.app.state.profile.key == self.profile_key

    def open(self):
        if not self.opened:
            self.opened = True
            if self.parent is not None:
                self.parent.view.invalidate_pointer()
            self.on_open()
        self.refresh()

    def on_open(self):
        pass

    def refresh(self):
        if self.renderer:
            getattr(self.app, self.renderer)()
        self.refresh_footer()

    @property
    def input_owner(self):
        return self.kind

    def refresh_footer(self):
        from dataclasses import replace
        from . import actions
        width = self.view.width or self.app.scr.w - 4
        context = replace(actions.snapshot(self.app, owner=self.input_owner), width=width)
        self.view.footer = widgets.fit_hints(actions.panel_hints(context), width - self.footer_margin)

    def handle_key(self, key):
        return actions.dispatch(self.app, key, owner=self.input_owner)

    def navigate(self, key):
        self.refresh()
        self._navigate_view(key)

    def _navigate_view(self, key):
        view = self.view
        page = view.page_rows(self.app.scr)
        step = {"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page,
                "HOME": -10 ** 9, "END": 10 ** 9}[key]
        if view.selectable:
            view.move(step)
        else:
            view.scroll_by(step, page_rows=page)
            if view.follow_end and key == "END":
                view.user_scrolled = False

    def handle_mouse(self, btn, col, row, down):
        if down:
            wheel = btn & ~0b11100
            if wheel in (64, 65):
                self.handle_key("UP" if wheel == 64 else "DOWN")

    def draw(self):
        self.view.draw(self.app.scr)

    def close(self, reason):
        if self.closed:
            return
        self.closed = True
        self.on_close(reason)
        if self.app.panel is self:
            self.app.panel = None

    def on_close(self, reason):
        pass


class FeaturePanel(Panel):
    kind = "features"

    def valid(self):
        return super().valid() and self.app._input_mode() == self.mode

    def on_open(self):
        app = self.app
        group = app._feature_group or ui_controls.active_workflow(app.state.profile.key, app.state.mode)
        self.view = navigation.FeatureMenu(app._feature_groups(), group)

    def refresh(self):
        self.view.refresh(self.app._feature_groups())
        self.app._feature_context = (self.app.state.profile.key, self.app.state.mode)
        context = actions.snapshot(self.app, owner=self.kind)
        # A mode change already shown in the menu should not invalidate
        # subsequently opened help. Changes while help owns input still do.
        self.profile_key, self.mode = context.profile.key, context.mode
        # A main-view shortcut may already belong to menu navigation.
        self.view.reserved_keys = {key for action in actions.eligible_actions(context)
                                   if action.identity.startswith("menu.") for key in action.keys}
        body = self.view.body_width(self.app.scr)
        self.view.footer = widgets.fit_hints(actions.panel_hints(context), body - 2,
                                            gap=" " if context.width < 60 else "  ")
        self.view.group_hint = widgets.fit_hints(actions.panel_hints(context, "navigation"), body)
        self.view.find_hint = widgets.fit_hints(actions.panel_hints(context, "find"), body)

    def handle_key(self, key):
        if not super().handle_key(key):
            self.activate(key)

    def change_group(self, key):
        self.view.change_group(-1 if key in ("LEFT", "SHIFT-TAB") else 1)

    def navigate(self, key):
        # Keep the painted actions until redraw or activation revalidates them.
        self._navigate_view(key)

    def activate(self, key):
        app, menu = self.app, self.view
        if key == "ENTER":
            action = menu.action
        else:
            definitions = {definition.identity: definition for definition in actions.all_actions()}
            action = next((action for action in menu.actions
                           if key in definitions[action.identity].keys), None)
        if action is None:
            return
        context = actions.snapshot(app)
        definition = actions.resolve_rendered(context, action)
        # Compare the rendered semantic state as well as identity: a queued
        # mode change must not turn frequency entry into a filter toggle.
        if (app._feature_context != (context.profile.key, context.mode) or definition is None):
            self.refresh()
            return
        if definition.identity != "help":
            self.close("action")
        definition.handler(app, action.key if key == "ENTER" else key)

    def handle_mouse(self, btn, col, row, down):
        if down and btn & ~0b11100 == 0:
            key = self.view.click(col, row, (self.app.scr.w, self.app.scr.h))
            if key and self.valid():
                self.handle_key(key)
        else:
            super().handle_mouse(btn, col, row, down)

    def on_close(self, reason):
        self.app._feature_group = self.view.group_name


class FeatureSearchPanel(FeaturePanel):
    kind = "feature_search"

    def on_open(self):
        shortcuts = {a.identity: a.keys for a in actions.all_actions()}
        self.view = navigation.FeatureSearch(self.app._feature_groups(), shortcuts)

    @property
    def selected_item(self):
        return self.view.action

    def handle_key(self, key):
        # Even q, /, h and numeric mode shortcuts are text while finding.
        if key == "SPACE" or len(key) == 1 and key.isprintable():
            self.insert(" " if key == "SPACE" else key)
        else:
            actions.dispatch(self.app, key, owner=self.kind)

    def insert(self, text):
        if not text.isascii() or not self.view.field.insert(text):
            self.app.say("Use one line of up to %d ASCII characters." % self.view.field.limit)
            return
        self.view.filter()

    def paste(self, payload):
        if payload is None:
            self.app.say("Paste is too long for search.")
        elif payload:
            self.insert(payload.decode("ascii", errors="replace"))

    def edit(self, key):
        before = self.view.query
        self.view.field.edit(key)
        if self.view.query != before:
            self.view.filter()

    def on_close(self, reason):
        if self.parent is not None:
            if reason == "user":
                self.app.panel = self.parent
            else:
                self.parent.close(reason)


class ReaderPanel(Panel):
    """Help and the log share a searchable, reflowable reading position."""

    def __init__(self, app, **options):
        super().__init__(app, **options)
        self._source = []
        self._row_origins = []
        self._reading_anchor = None
        self._reading_column = 0
        self.finder = None
        self.matches = []

    @property
    def input_owner(self):
        return "reader_search" if self.finder is not None else self.kind

    def _top_origin(self):
        origins = self._row_origins[min(self.view.scroll, len(self._row_origins) - 1)]
        return origins[min(self._reading_column, len(origins) - 1)]

    def _show_anchor(self):
        line, offset = self._reading_anchor
        fragments = [(origin[1], row, column)
                     for row, origins in enumerate(self._row_origins)
                     for column, origin in enumerate(origins) if origin[0] == line]
        if not fragments:
            return
        _, row, self._reading_column = max(part for part in fragments if part[0] <= offset)
        page = self.view.page_rows(self.app.scr)
        if self.finder is not None and self.matches:
            # Bring the shortcut or timestamp along when the hit is on a
            # continuation line. Leave room for the end of a wrapped hit.
            end = self.matches[self.match][2]
            rows = [r for pos, r, col in fragments if col == self._reading_column and pos < end]
            row = min(row, max(rows[0], rows[-1] - page + 1))
        self.view.scroll = min(row, max(0, len(self.view.lines) - page))

    def start_find(self):
        # Take the log the user saw, even when the live deque has moved on.
        self.view.user_scrolled = True
        self.app._header_pointer = None
        self.finder = navigation.Query()
        self._find_matches()

    def stop_find(self):
        self.app._header_pointer = None
        self.finder = None
        self.matches = []

    def _find_matches(self):
        self.matches = helptext.matches(self._source, self.finder.text)
        self.match = len(self.matches) - 1 if self.matches and self.view.follow_end else 0
        self.step_find(0)

    def step_find(self, step):
        if self.matches:
            self.match = (self.match + step) % len(self.matches)
            self._reading_anchor = self.matches[self.match][:2]
            self._show_anchor()

    def handle_key(self, key):
        if self.finder is not None and (key == "SPACE" or len(key) == 1 and key.isprintable()):
            self.insert(" " if key == "SPACE" else key)
        else:
            super().handle_key(key)

    def paste(self, payload):
        if self.finder is None or not self.valid():
            return
        try:
            self.insert(payload.decode("utf-8") if payload is not None else None)
        except UnicodeDecodeError:
            self.app.say("Paste one line of UTF-8 text.")

    def insert(self, text):
        if text is None or not self.finder.insert(text):
            self.app.say("Use one line of up to %d characters." % self.finder.limit)
        elif text:
            self._find_matches()

    def edit(self, key):
        before = self.finder.text
        self.finder.edit(key)
        if self.finder.text != before:
            self._find_matches()

    def draw(self):
        scr = self.app.scr
        hint = None
        if self.finder is not None:
            hint = "←→ edit  Ctrl-U clear" if self.view.width >= 40 else "←→ edit  Ctrl-U"
        self.view.draw(scr, navigation_hint=hint)
        x, y, width, _ = self.view._frame
        if self.finder is not None:
            count = ("%d/%d" % (self.match + 1, len(self.matches)) if self.matches else
                     "No matches" if self.finder.text.strip() else "Type to find")
            field = self.finder.display(width - 11 - len(count))
            scr.fill(x + 1, y + 1, width - 2, 1, bg=theme.MENU_BG)
            scr.put(x + 2, y + 1, "Find ", theme.MENU_FG)
            scr.put(x + 7, y + 1, field, theme.MENU_HOT, bold=True)
            scr.put(x + width - 2 - len(count), y + 1, count, theme.MENU_FG)
        # Style only visible fragments. A paragraph can wrap through the
        # column break, and each column has its own source offset.
        current = self.matches[self.match] if self.matches else None
        top = self.view.scroll
        for dy, origins in enumerate(self._row_origins[top:top + self.view.page_rows(scr)]):
            row = self.view.lines[top + dy]
            left = x + 2
            segments = widgets.line_segments(row)
            for (text, _), (index, offset) in zip(segments[::2], origins):
                if offset == 0:
                    self.style_prefix(left, y + 2 + dy, text, index)
                if current and index == current[0]:
                    helptext.highlight(scr, left, y + 2 + dy, text, offset, current)
                left += len(text) + 3

    def style_prefix(self, x, y, text, index):
        pass


class HelpPanel(ReaderPanel):
    kind = "help"
    invalidates_on_change = True

    def on_open(self):
        if self.parent is not None and self.parent.kind == "sarge":
            self.app.sarge.suspend(time.monotonic())
            self.app.sarge.save(refresh=True)  # Include care from other windows in the summary.

    def __init__(self, app, **options):
        super().__init__(app, **options)
        self.signature = None
        self._sections = []

    def valid(self):
        return self.parent is None or (not self.parent.closed and self.parent.valid())

    def refresh(self):
        if not self.valid():
            self.close("invalid")
            return
        app = self.app
        context = actions.snapshot(app, owner=self.parent.kind if self.parent is not None else "main")
        size = app.scr.w, app.scr.h
        signature = (context, size, theme.current)   # the laid-out lines carry colours
        if signature != self.signature:
            source = helptext.context_lines(context, care=app.sarge.care if context.owner == "sarge" else None)
            reflow = self.signature is not None and self.signature[1] != size
            changed = helptext.plain(source) != helptext.plain(self._source)
            if changed:
                self._reading_anchor = None
                self._reading_column = 0
            elif reflow and self._row_origins and self._reading_anchor is None:
                self._reading_anchor = self._top_origin()
            title = self.parent.kind.replace("_", " ").upper() if self.parent is not None else (
                "AIRCRAFT" if context.mode == "ADSB" else "SPECTRUMHOG")
            self.view.title = title + " HELP"
            self.view.width = app.scr.w - 6
            self.view.lines, self._row_origins = helptext.column_layout(source, app.scr.w)
            self._sections = helptext.sections(source)
            self._notes = next((i for i, label in self._sections if label == "NOTES"), len(source))
            if reflow and self._reading_anchor is not None:
                self._show_anchor()
            self._source = source
            if changed and self.finder is not None:
                self._find_matches()
            self.signature = signature
        self.refresh_footer()

    def _section_index(self):
        # A heading near the end can be visible without being the top row.
        line, _ = self._reading_anchor or self._top_origin()
        return max((i for i, (start, _) in enumerate(self._sections) if start <= line), default=0)

    def change_section(self, key):
        self.refresh()
        if not self._sections:
            return
        step = 1 if key == "TAB" else -1
        target = (self._section_index() + step) % len(self._sections)
        self._reading_anchor = self._sections[target][0], 0
        self._show_anchor()

    def style_prefix(self, x, y, text, index):
        if index < self._notes and not isinstance(self._source[index], tuple):
            keys, separator, _ = text.partition(":")
            if separator:
                self.app.scr.put(x, y, keys, theme.MENU_HOT, bold=True)

    def draw(self):
        super().draw()
        if self._sections and self.finder is None:
            index = self._section_index()
            x, y, width, _ = self.view._frame
            start, label = self._sections[index]
            status = "%d/%d" % (index + 1, len(self._sections))
            # Pin the section name unless its heading already opens the page.
            top, _ = self._top_origin()
            if top < start or not isinstance(self._source[top], tuple):
                status += "  " + label
            if len("Section " + status) <= width - 4:
                status = "Section " + status
            if len(self._row_origins[0]) > 1:
                status += "  ·  " + ("Right column" if self._reading_column else "Left column")
            self.app.scr.put(x + 2, y + 1, status, theme.MENU_FG, theme.OVERLAY_BG, maxw=width - 4)

    def navigate(self, key):
        scroll = self.view.scroll
        super().navigate(key)
        if key not in ("HOME", "END") and self.view.scroll == scroll:
            return
        # A resize can move the anchor into the right column or clamp it near
        # the bottom. Keep it through further resizes until the reader moves.
        self._reading_anchor = None
        if key == "HOME":
            self._reading_column = 0
        elif key == "END" and self._row_origins:
            self._reading_anchor, self._reading_column = max(
                (origin, column) for origins in self._row_origins
                for column, origin in enumerate(origins))

    def handle_key(self, key):
        if not self.valid():
            self.close("invalid")
            return
        super().handle_key(key)

    def on_close(self, reason):
        if self.parent is None:
            return
        if reason == "user" and self.valid():
            self.app.panel = self.parent
            # Keep the last painted selection/settings until the next draw.
            # Refreshing here could turn a stale Mute into an unseen Unmute,
            # or replace the capture frequency before the next Enter.
        else:
            self.parent.close("invalid" if reason == "user" else reason)


class MeshPanel(Panel):
    kind = "mesh"

    def on_open(self):
        self.link_details = False
        self.browsing = False
        self.items = ()
        self.view.selected = self.view.select_min = 1

    @property
    def selected_item(self):
        index = self.view.selected - 1
        if not self.link_details and 0 <= index < len(self.items):
            return self.items[index]

    def valid(self):
        return True

    def refresh(self):
        link = self.app.mesh
        state = link.snapshot()
        self.phase = state.phase
        self.view.width = min(self.app.scr.w - 4, 92)
        width = max(1, self.view.width - 4)
        host, port = link.endpoint
        address = "[%s]:%d" % (host, port) if ":" in host else "%s:%d" % (host, port)
        if self.link_details:
            self.show_link(state, address, width)
        else:
            self.show_inbox(state, address, width)
        self.view.height = min(self.app.scr.h - 4, max(9, len(self.view.lines) + 4), 22)
        self.refresh_footer()

    def show_link(self, state, address, width):
        self.view.title = "MESHTASTIC / LINK"
        lines = [(state.status, theme.OVERLAY_TITLE), ("TCP  " + address, theme.MENU_FG)]
        if state.busy:
            lines.append(("Request in progress", theme.WARN))
        if state.radio:
            settings = state.radio.settings
            lines.append(("n nodes  ·  %d in directory" % len(state.nodes), theme.LABEL))
            lines.append(("%s / %s / TX %s" % (settings["region"], settings["modem_preset"],
                                                "on" if settings["tx_enabled"] else "off"), theme.OVERLAY_FG))
            lines.append(("Active channels", theme.LABEL))
            lines.extend(("#%d  %s" % ch, theme.OVERLAY_FG) for ch in state.radio.channels)
            if not state.radio.channels:
                lines.append(("None enabled", theme.MENU_FG))
        self.view.lines = [(row, colour) for line, colour in lines for row in textwrap.wrap(line, width)]

    def show_inbox(self, state, address, width):
        if not self.browsing:
            self.items = state.messages[::-1]
            self.view.selected = 1
        else:
            self.items = tuple(state.current_message(msg) for msg in self.items)
        self.view.title = "MESHTASTIC / INBOX (%d)" % len(self.items)
        self.view.selectable = bool(self.items)
        if not self.items:
            status = "Request in progress" if state.busy else state.status
            self.view.lines = [(row, theme.OVERLAY_TITLE) for row in textwrap.wrap(status, width)]
            if state.radio is None:
                self.view.lines.extend((row, theme.MENU_FG) for row in textwrap.wrap("TCP  " + address, width))
            self.view.lines.extend(["", "No messages this session."])
            if state.radio:
                self.view.lines.append("n nodes  ·  %d in directory" % len(state.nodes))
            return
        summary = state.status.rstrip(".")
        if state.radio:
            summary = summary.removeprefix("Connected to %s. " % state.radio.node)
        if state.busy:
            summary = "Request in progress"
        if self.browsing:
            arrived = state.messages and state.messages[-1] is not self.items[0]
            summary = ("New mail · Home latest" if arrived else "Home latest") + "  ·  " + summary
        if len(summary) > width:
            summary = summary[:width - 1] + "…"
        self.view.lines = [summary, *(self.preview(msg, width) for msg in self.items)]

    @staticmethod
    def preview(msg, width):
        sender = msg.sender or msg.delivery.split(" · ")[0]
        if len(sender) > 9:
            sender = sender[:8] + "…"
        if width >= 54:
            route = msg.target
            if msg.channel_name:
                route += " " + msg.channel_name
            route = route if len(route) <= 14 else route[:13] + "…"
            meta = [(msg.time + "  ", theme.MENU_FG), (route.ljust(14) + "  ", theme.LABEL),
                    (sender.ljust(9) + "  ", theme.VALUE if msg.sender is None else theme.MENU_FG)]
        elif msg.sender is None:
            meta = [(sender + "  " + msg.target + "  ", theme.VALUE)]
        else:
            meta = [(msg.target + "  ", theme.LABEL), (sender + "  ", theme.MENU_FG)]
        room = width - sum(len(part) for part, _ in meta)
        body = msg.text if len(msg.text) <= room else msg.text[:max(0, room - 1)] + "…"
        return [*meta, (body, theme.OVERLAY_FG)]

    def switch_tab(self):
        self.link_details = not self.link_details
        self.view.selectable = False
        self.view.scroll = 0
        self.view.invalidate_pointer()
        self.refresh()

    def follow_latest(self):
        self.link_details = False
        self.browsing = False
        self.view.invalidate_pointer()
        self.refresh()

    def navigate(self, key):
        if self.link_details:
            return super().navigate(key)
        # Work from the rows the operator saw, even if a packet arrived between keys.
        if key == "HOME":
            self.follow_latest()
        else:
            self.browsing = bool(self.items)
            self._navigate_view(key)

    def handle_mouse(self, btn, col, row, down):
        if down and btn & ~0b11100 == 0 and self.view.selectable:
            if self.view.select_at(col, row, self.app.scr) is not None:
                self.browsing = True
        else:
            super().handle_mouse(btn, col, row, down)

    def read(self):
        if self.selected_item is not None:
            self.browsing = True
            self.app.panel = MeshReadPanel(self.app, parent=self, message=self.selected_item)
            self.app.panel.open()

    def nodes(self):
        self.app.panel = MeshNodesPanel(self.app, parent=self)
        self.app.panel.open()

    def edit(self, key):
        editor = MeshMessagePanel if key == "m" else MeshRadioPanel
        state = self.app.mesh.snapshot()
        if state.phase != "connected":
            self.app.say("Wait for the current request." if state.busy else state.status)
            return
        child = editor(self.app, radio=state.radio, parent=self)
        self.app.panel = child
        child.open()


class MeshChild(Panel):
    def valid(self):
        return True

    def handle_mouse(self, btn, col, row, down):
        if down and btn & ~0b11100 == 0:
            self.view.select_at(col, row, self.app.scr)
        else:
            super().handle_mouse(btn, col, row, down)

    def on_close(self, reason):
        if reason == "user":
            self.app.panel = self.parent
        else:
            self.parent.close(reason)


class MeshNodesPanel(MeshChild):
    kind = "mesh_nodes"

    def on_open(self):
        self.items = ()
        self.view.select_min = self.view.selected = 1

    @property
    def selected_item(self):
        index = self.view.selected - 1
        if 0 <= index < len(self.items):
            return self.items[index]

    def refresh(self):
        state = self.app.mesh.snapshot()
        selected = self.selected_item
        local = state.radio.node if state.radio else None
        self.items = sorted(state.nodes, key=lambda n: (n.address != local, -n.last_heard, n.address))
        self.view.width = min(self.app.scr.w - 4, 92)
        self.view.selectable = bool(self.items)
        self.view.title = "MESHTASTIC / NODES (%d)" % len(self.items)
        now = time.time()
        lines = [("Status     Last heard   Node", theme.LABEL)]
        for index, node in enumerate(self.items, 1):
            if selected and selected.address == node.address:
                self.view.selected = index
            heard = age_text(now - node.last_heard) if node.last_heard else "unknown"
            _, short = node.groups.get("user", {}).get("shortName", (0, ""))
            name = "%s  %s" % (short, node.name) if short and short != node.name else node.name
            lines.append("%-10s %-12s %s" % (node.presence(now, state.radio), heard, name))
        self.view.lines = lines if self.items else [state.status, "Waiting for node records."]
        self.refresh_footer()

    def navigate(self, key):
        self._navigate_view(key)

    def inspect(self):
        if self.selected_item:
            self.app.panel = MeshNodePanel(self.app, parent=self, address=self.selected_item.address)
            self.app.panel.open()


class MeshNodePanel(MeshChild):
    kind = "mesh_node"

    def __init__(self, app, *, parent, address):
        super().__init__(app, parent=parent)
        self.address = address

    def refresh(self):
        state = self.app.mesh.snapshot()
        node = next((n for n in state.nodes if n.address == self.address), None)
        self.reply_available = bool(node and state.phase == "connected" and state.radio.node != self.address)
        self.view.width = min(self.app.scr.w - 4, 92)
        self.view.title = "NODE / " + self.address
        now = time.time()
        lines = []
        if node:
            heard = age_text(now - node.last_heard) if node.last_heard else "unknown"
            lines.append(("%s  ·  %s" % (node.name, node.presence(now, state.radio)), theme.OVERLAY_TITLE))
            lines.append(("Last heard  " + heard, theme.MENU_FG))
            for group in sorted(node.groups, key=lambda group: (group in ("user", "position"), group)):
                fields = node.groups[group]
                lines.append((field_label(group), theme.LABEL))
                for key, (stamp, value) in fields.items():
                    age = "  ·  " + age_text(now - stamp) if stamp and group != "user" else ""
                    lines.append(("  %s  %s%s" % (field_label(key), field_value(key, value), age), theme.OVERLAY_FG))
            if not any(group not in ("link", "user", "position") for group in node.groups):
                lines.append(("Awaiting telemetry.", theme.MENU_FG))
        else:
            lines.append(("Node unavailable on this link.", theme.MENU_FG))
        self.view.lines = [(row, colour) for line, colour in lines
                           for row in textwrap.wrap(line, max(1, self.view.width - 4))]
        self.refresh_footer()

    def compose(self):
        state = self.app.mesh.snapshot()
        if state.phase == "connected" and self.address != state.radio.node and any(
                n.address == self.address for n in state.nodes):
            self.app.panel = MeshMessagePanel(self.app, parent=self, radio=state.radio, target=self.address)
            self.app.panel.open()

    def choose_report(self):
        state = self.app.mesh.snapshot()
        if state.phase == "connected" and self.address != state.radio.node:
            self.app.panel = MeshReportPanel(self.app, parent=self, radio=state.radio)
            self.app.panel.open()


class MeshReportPanel(MeshChild):
    kind = "mesh_report"
    title = "REQUEST TELEMETRY"

    def __init__(self, app, *, parent, radio):
        super().__init__(app, parent=parent)
        self.radio = radio

    def on_open(self):
        from .mesh import TELEMETRY_TYPES
        self.types = TELEMETRY_TYPES
        self.view.selectable = True
        self.view.selected = self.view.select_min = 1
        self.view.lines = ["From  " + self.parent.address,
                           *(kind.replace("_", " ").capitalize() for kind in self.types)]

    def submit(self):
        kind = self.types[self.view.selected - 1]
        try:
            self.app.mesh.request_telemetry(self.radio, self.parent.address, kind)
        except ValueError as exc:
            self.app.say(str(exc))
            return
        self.close("user")
        self.app.say("%s request queued for %s." % (kind.replace("_", " ").capitalize(), self.parent.address))


class MeshReadPanel(MeshChild):
    kind = "mesh_read"
    title = "MESHTASTIC / MESSAGE"

    def __init__(self, app, *, parent, message):
        super().__init__(app, parent=parent)
        self.message = message

    def can_reply(self, state):
        msg = self.message
        if state.phase != "connected":
            return False
        if msg.target == "DM" and not msg.sender.startswith("!"):
            return False
        try:
            _, channel = state.radio.address(msg.reply_target)
        except ValueError:
            return False
        if msg.target.startswith("#") and state.session != msg.session:
            return (state.radio.node == msg.local_node
                    and msg.channel_name == dict(state.radio.channels)[channel])
        return True

    def refresh(self):
        state = self.app.mesh.snapshot()
        self.reply_available = self.can_reply(state)
        self.view.width = min(self.app.scr.w - 4, 92)
        width = max(1, self.view.width - 4)
        msg = state.current_message(self.message)
        direction = "Received" if msg.sender is not None else msg.delivery
        route = "Direct message" if msg.target == "DM" else msg.target
        if msg.channel_name:
            route += "  " + msg.channel_name
        route = "%s → %s" % (msg.sender, route) if msg.sender is not None else "To  " + route
        self.view.lines = [*((part, theme.MENU_FG) for part in textwrap.wrap(direction + "  " + msg.time, width)),
                           *((part, theme.LABEL) for part in textwrap.wrap(route, width)),
                           *(textwrap.wrap(msg.text, width, drop_whitespace=False) or [""])]
        if not self.reply_available:
            hint = ("Reply address unavailable on this node." if state.phase == "connected"
                    else "Wait for the current request." if state.busy else "Connect from the inbox to reply.")
            self.view.lines.extend((part, theme.MENU_FG) for part in textwrap.wrap(hint, width))
        self.refresh_footer()

    def reply(self):
        state = self.app.mesh.snapshot()
        if not self.can_reply(state):
            self.refresh()
            return
        self.app.panel = MeshMessagePanel(self.app, parent=self, radio=state.radio, target=self.message.reply_target)
        self.app.panel.open()


class MeshEditor(MeshChild):
    def __init__(self, app, *, radio, parent):
        super().__init__(app, parent=parent)
        self.radio = radio


class MeshMessagePanel(MeshEditor):
    kind = "mesh_message"
    title = "MESHTASTIC / WRITE"

    def __init__(self, app, *, radio, parent, target=None):
        super().__init__(app, radio=radio, parent=parent)
        self.target = target

    def on_open(self):
        self.channels = {"#%d" % index: name for index, name in self.radio.channels}
        if self.target is None:
            self.target = "#0" if "#0" in self.channels else ""
        elif isinstance(self.parent, MeshReadPanel):
            self.view.title = "MESHTASTIC / REPLY"
        self.message = ""
        self.field = "message" if self.target else "target"
        self.cursors = {"target": len(self.target), "message": 0}

    def refresh(self):
        self.view.width = min(self.app.scr.w - 4, 92)
        width = max(1, self.view.width - 4)
        editing_target = self.field == "target"
        cursor = self.cursors[self.field]
        value = getattr(self, self.field)
        entry = value[:cursor] + "_" + value[cursor:]
        recipient = entry if editing_target else self.target
        if self.target in self.channels:
            recipient += "  " + self.channels[self.target]
        lines = ["To   " + recipient]
        if editing_target:
            lines.extend("   ".join(item) for item in self.channels.items())
            lines.append("DM format  !1234abcd")
        lines.append("Text   %d/%d bytes" % (len(self.message.encode("utf-8")), self.radio.max_bytes))
        self.view.lines = [row for line in lines for row in (textwrap.wrap(line, width) or [""])]
        draft = self.message if editing_target else entry
        # Keep spaces at wrap boundaries so each displayed character has a draft offset.
        draft_rows = textwrap.wrap(draft, width, drop_whitespace=False) or [""]
        first_row = len(self.view.lines)
        self.view.lines.extend(draft_rows)
        self.refresh_footer()
        if self.view.user_scrolled:
            return
        if editing_target:
            self.view.scroll = 0
            return
        row = first_row
        for part in draft_rows:
            if cursor < len(part):
                break
            cursor -= len(part)
            row += 1
        page = self.view.page_rows(self.app.scr)
        self.view.scroll = max(row - page + 1, min(row, self.view.scroll))

    def paste(self, payload):
        try:
            if payload is None:
                raise ValueError
            self.insert(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self.app.say("Paste one line of UTF-8 text within the field limit.")

    def replace_text(self, start, end, text):
        limit = self.radio.max_bytes if self.field == "message" else 9
        previous = getattr(self, self.field)
        value = previous[:start] + text + previous[end:]
        if not text.isprintable() or len(value.encode("utf-8")) > limit:
            raise ValueError("Field accepts one line, up to %d UTF-8 bytes." % limit)
        setattr(self, self.field, value)
        self.cursors[self.field] = start + len(text)
        self.view.user_scrolled = False

    def insert(self, text):
        cursor = self.cursors[self.field]
        self.replace_text(cursor, cursor, text)

    def move_cursor(self, key):
        step = -1 if key == "LEFT" else 1
        self.cursors[self.field] = max(0, min(len(getattr(self, self.field)), self.cursors[self.field] + step))
        self.view.user_scrolled = False

    def erase(self, key):
        cursor = self.cursors[self.field]
        if key == "CTRL-U":
            self.replace_text(0, len(getattr(self, self.field)), "")
        elif key == "BACKSPACE":
            self.replace_text(max(0, cursor - 1), cursor, "")
        else:
            self.replace_text(cursor, cursor + 1, "")

    def handle_key(self, key):
        if key == "SPACE" or len(key) == 1 and key.isprintable():
            try:
                self.insert(" " if key == "SPACE" else key)
            except ValueError as exc:
                self.app.say(str(exc))
        else:
            super().handle_key(key)

    def change_field(self):
        self.field = "target" if self.field == "message" else "message"
        self.view.user_scrolled = False

    def submit(self):
        try:
            if self.field == "target":
                self.radio.address(self.target)
                self.change_field()
                return
            self.app.mesh.send(self.radio, self.target, self.message)
        except ValueError as exc:
            self.app.say(str(exc))
            return
        self.close("user")
        while not isinstance(self.app.panel, MeshPanel):
            self.app.panel.close("user")
        self.app.panel.follow_latest()


class MeshRadioPanel(MeshEditor):
    kind = "mesh_radio"
    title = "LORA RADIO"

    def on_open(self):
        self.values = dict(self.radio.settings)
        self.view.selectable = True

    def refresh(self):
        from .mesh import FIELDS, setting_text
        self.view.width = min(self.app.scr.w - 4, 66)
        self.view.lines = []
        for field, label in FIELDS.items():
            value = self.values[field]
            changed = value != self.radio.settings[field]
            self.view.lines.append("%-13s %s%s" % (label, setting_text(field, value), " *" if changed else ""))
        self.refresh_footer()

    def change(self, key):
        from .mesh import FIELDS
        field = tuple(FIELDS)[self.view.selected]
        options = self.radio.choices[field]
        original = self.radio.settings[field]
        if original not in options:
            options = (original, *options)
        index = options.index(self.values[field]) + (1 if key == "RIGHT" else -1)
        self.values[field] = options[index % len(options)]
        if (field in ("region", "tx_enabled") and self.radio.settings["region"] == "UNSET"
                and self.values["region"] != "UNSET" and not self.values["tx_enabled"]):
            self.app.say("The first region write can enable TX. Reconnect to check it.", log=False)

    def submit(self):
        changes = {key: value for key, value in self.values.items() if value != self.radio.settings[key]}
        if changes:
            try:
                self.app.mesh.configure(self.radio, changes)
            except ValueError as exc:
                self.app.say(str(exc))
                return
        self.close("user")


class ElrsPanel(Panel):
    kind = "elrs"
    title = "AIR65 II / ELRS BENCH"

    def valid(self):
        return True

    def refresh(self):
        from . import elrs_view
        self.view.width = min(self.app.scr.w - 4, 100)
        self.view.lines = elrs_view.lines(self.app.elrs_link.snapshot(), self.view.width - 4)
        self.refresh_footer()

    def connect(self):
        self.app.elrs_link.connect()
        self.refresh()

    def disconnect(self):
        self.app.elrs_link.close()
        self.refresh()

    def bind(self):
        snapshot = self.app.elrs_link.snapshot()
        supported = snapshot.get("capabilities", {}).get(
            "bind", snapshot.get("transport", "module-bridge") == "module-bridge")
        if not supported:
            self.app.say("USB trainer binding is unavailable; bind on the handset")
            self.refresh()
            return
        if self.app.elrs_link.bind():
            self.app.say("Bind requested; pairing is not confirmed")
        else:
            self.app.say("Bind not queued; check link status or wait before retrying")
        self.refresh()


class SargePanel(Panel):
    kind = "sarge"

    def on_open(self):
        self.app.sarge.open(time.monotonic())

    def refresh(self):
        pass  # The square has its own controls and needs no scrolling view.

    def draw(self):
        from . import sarge_view
        sarge_view.draw(self.app, time.monotonic())

    def handle_mouse(self, btn, col, row, down):
        if down and btn & ~0b11100 == 0:
            pet = self.app.sarge
            key = pet.targets.get((col, row))
            if key:
                self.handle_key(key)
            elif pet.bounds and pet.picture:
                x, y, w, h = pet.picture
                if x <= col < x + w and y <= row < y + h:
                    self.handle_key("e")

    def on_close(self, reason):
        self.app.sarge.close(time.monotonic())


class AboutPanel(Panel):
    kind = "about"
    title = "ABOUT"

    def __init__(self, app, **options):
        super().__init__(app, **options)
        self.view = widgets.MarkOverlay(self.title, [], width=self.width, footer="")

    def valid(self):
        return True                 # it describes the session, whichever receiver is selected

    def refresh(self):
        self.view.lines = self.app._about_lines()
        self.refresh_footer()


class BadgePanel(Panel):
    """The Badger 2040 W as the terminal sees it: its link, its battery, its settings."""
    kind = "badge"
    title = "BADGER 2040 W"

    def valid(self):
        return True                 # the link belongs to the session, whichever receiver is selected

    def refresh(self):
        from . import badge_link
        self.view.width = min(self.app.scr.w - 4, 76)
        self.view.lines = badge_link.lines(self.app.badge.status(), self.view.width - 4)
        self.refresh_footer()

    def toggle(self):
        """Start the link, or stop it and give the radio back."""
        app = self.app
        if app.badge.running:
            app.badge.stop()
            app.say("Badge link stopped")
        else:
            try:
                app.badge.start()
            except OSError as exc:
                app.say("Badge link not started: cannot listen on port %d (%s)" % (
                    app.badge.port, exc.strerror or exc))
            else:
                app.say("Badge link started on port %d" % app.badge.server.port, log=False)
        self.refresh()

    def change(self, setting):
        """One of the link's settings, by the name of the method that changes it."""
        said = getattr(self.app.badge, setting)()
        if said:
            self.app.say(said, log=False)
        self.refresh()


class LogPanel(ReaderPanel):
    kind = "log"
    title = "LOG"

    def valid(self):
        return True

    def __init__(self, app, **options):
        super().__init__(app, **options)
        self.view.follow_end = True
        self.events = ()
        self._height = None

    def refresh(self):
        view = self.view
        width = min(self.app.scr.w - 4, 100)
        if not view.user_scrolled:
            with self.app.lock:
                self.events = tuple(self.app.state.log)
        # Reflow only when the contents or available width change. The
        # frozen tuple survives duplicate messages and live deque eviction.
        resized = width != view.width or self._height != self.app.scr.h
        if resized and view.user_scrolled and self._row_origins and self._reading_anchor is None:
            self._reading_anchor = self._top_origin()
        if self.events != self._source or width != view.width:
            self._source = self.events
            view.width = width
            view.lines, origins = helptext.wrap_layout(self.events or ("(empty)",), width - 4)
            self._row_origins = [(origin,) for origin in origins]
        self._height = self.app.scr.h
        if not view.user_scrolled:
            view.scroll = max(0, len(view.lines) - view.page_rows(self.app.scr))
        elif resized and self._reading_anchor is not None:
            self._show_anchor()
        self.refresh_footer()

    def style_prefix(self, x, y, text, index):
        if len(text) >= 9 and text[2] == text[5] == ":" and text[8] == " ":
            self.app.scr.put(x, y, text[:8], theme.DIM)
            if text[9:12] == "UI:":
                self.app.scr.put(x + 9, y, "UI:", theme.MENU_HOT, bold=True)

    def navigate(self, key):
        # Freeze the last displayed snapshot before refresh sees new arrivals.
        # End reloads the live deque and resumes following immediately, even
        # when another navigation key follows in the same input batch.
        self.view.user_scrolled = key != "END"
        super().navigate(key)
        self._reading_anchor = None


class RadioPanel(Panel):
    footer_margin = 8
    kind = "radio"
    title = "RADIO DIAGNOSTICS"
    renderer = "_refresh_radio_overlay"

    def valid(self):
        return True

    def on_open(self):
        self.app.engine.post("radio_status")
        if self.app.state.wifi_enabled:
            self.app.engine.post("wifi_status")


class SurveyPanel(Panel):
    kind = "survey"
    title = "PASSIVE WI-FI SURVEY"

    @classmethod
    def validate(cls, app, mhz=None):
        if "WIFI" not in app.state.profile.modes and not app.state.wifi_enabled:
            app.say("Wi-Fi survey is unavailable on AIO v2")
            return False
        return True

    def refresh(self):
        state = self.app.state
        self.view.title = ("WI-FI LISTEN SCOPE" if state.profile.monitor_hop else
                           "WI-FI SCAN SCOPE" if actions.card_scans(state.profile, state.wifi_enabled) else
                           "PASSIVE WI-FI SURVEY")
        self.view.width = min(self.app.scr.w - 4, 66)
        self.view.lines = self.app._survey_lines()
        self.refresh_footer()

    def scan(self):
        actions._scan(self.app, "ENTER")
        self.close("action")


class TriggerPanel(Panel):
    """Keep edits local until Enter. Reception and the existing trigger stay live."""
    kind = "trigger"
    title = "SINGLE-SHOT TRIGGER"
    invalidates_on_change = True

    def valid(self):
        return super().valid() and self.app._input_mode() == "LIVE"

    def on_open(self):
        self.level = self.key = None

    def set_level(self, value):
        low, high = self.limits
        self.level = max(low, min(high, value))

    def refresh(self):
        with self.app.lock:
            s = self.app.state
            latest = s.live_history[-1] if s.live_history else None
            threshold, paused = s.trigger_db, s.paused
        self.view.width = min(44, self.app.scr.w - 4)
        peak = latest.peak() if latest is not None else None
        if latest is None or self.key != latest.measurement.key:
            self.key = latest.measurement.key if latest is not None else None
            self.level = threshold if latest is not None else None
            if latest is not None:
                self.limits = latest.trigger_limits
        if self.level is None and peak is not None:
            self.set_level(math.ceil(peak[1] + 3))
        if self.level is None:
            self.view.lines = ["Waiting for a LIVE spectrum.",
                               "Esc then Space to resume." if paused else "The first trace sets the scale."]
        else:
            status = "OFF" if threshold is None else ("%s %+d dB" % ("HIT" if paused else "ARMED", threshold))
            self.view.lines = [
                "Peak %s   %s" % ("—" if peak is None else "%+.1f dB" % peak[1], status),
                ("Freeze when peak ≥ %+d dB" % self.level, theme.OVERLAY_TITLE),
                "↑↓ 1 dB   PgUp/PgDn 10 dB",
                "Home  last peak + 3 dB",
            ]
        self.refresh_footer()

    def adjust(self, key):
        if key == "HOME":
            with self.app.lock:
                history = self.app.state.live_history
                if history and history[-1].measurement.key == self.key:
                    peak = history[-1].peak()
                    if peak is not None:
                        self.set_level(math.ceil(peak[1] + 3))
        elif self.level is not None:
            step = {"UP": 1, "DOWN": -1, "PGUP": 10, "PGDN": -10}[key]
            self.set_level(self.level + step)

    def apply(self, arm):
        if self.key is not None and (not arm or self.level is not None):
            self.app.engine.post("trigger", self.level if arm else None, self.key)
            self.close("action")


class CapturePanel(Panel):
    kind = "capture"
    title = "CAPTURE I/Q"

    @classmethod
    def validate(cls, app, mhz=None):
        if not app.state.profile.raw_capture:
            app.say("Raw recording is unavailable for this receiver")
            return False
        return True

    def on_open(self):
        self.samples = self.app.state.profile.capture_samples
        self.follow_lane = self.profile_key == "mediatek"
        self.lane = 0
        self.width_mhz = 80

    def change(self, key):
        if key == "l":
            self.follow_lane = False
            self.lane = {0: 1, 1: "both", "both": 0}[self.lane]
        elif key == "b":
            self.width_mhz = {80: 40, 40: 20, 20: 80}[self.width_mhz]
        elif key == "n":
            short = self.app.state.profile.capture_samples
            self.samples = LONG_SAMPLES if self.samples == short else short
        self.refresh()

    def refresh(self):
        # A queued L may finish after the panel opens. Update only the
        # preview so Enter still saves the last displayed choice.
        if self.follow_lane:
            self.lane = self.app.state.snapshot_lane
        if "SNAPSHOT_ABI2" not in self.app.state.radio_caps:
            self.samples = self.app.state.profile.capture_samples
            self.width_mhz = 80
        self.view.lines = self.app._capture_lines(self.samples, self.lane, self.width_mhz)
        self.refresh_footer()

    def capture(self):
        app = self.app
        if app.state.connected:
            options = (self.lane, self.width_mhz) if self.lane != 0 or self.width_mhz != 80 else ()
            app.engine.post("capture", self.samples, *app._capture_settings, *options)
            app.say("capturing...")
        else:
            app.say("no radio to capture from")
        self.close("action")


class RDSPanel(Panel):
    kind = "rds"
    title = "RDS"
    renderer = "_refresh_rds_overlay"

    @classmethod
    def validate(cls, app, mhz=None):
        if "FM" not in app.state.profile.modes:
            app.say("RDS needs AIO v2 broadcast FM audio (4)")
            return False
        if app._input_mode() != "FM":
            app.say("RDS data shows while listening to FM audio (4)")
            return False
        return True

    def valid(self):
        return super().valid() and self.app._input_mode() == "FM"


class ListPanel(Panel):
    """One frozen row identity per item; scrolling and tuning share one path."""
    title = ""

    def __init__(self, app, **options):
        super().__init__(app, **options)
        self.items = tuple(self.freeze())
        self.view.title = "%s (%d)" % (self.title, len(self.items))
        self.view.selectable = bool(self.items)
        self.view.selected = self.view.select_min = 1 if self.items else 0

    def freeze(self):
        return ()

    @property
    def selected_item(self):
        index = self.view.selected - 1
        return self.items[index] if self.view.selectable and 0 <= index < len(self.items) else None

    def frequency(self, item):
        return item.mhz

    def tune(self):
        item = self.selected_item
        if item is not None:
            self.app._tune_mhz(self.frequency(item))
        self.close("action")

    def handle_mouse(self, btn, col, row, down):
        if down and btn & ~0b11100 == 0:
            self.view.select_at(col, row, self.app.scr)
        else:
            super().handle_mouse(btn, col, row, down)


class PresetsPanel(ListPanel):
    """Browse named audio channels without disturbing the current stream."""
    kind = "presets"
    invalidates_on_change = True
    modes = ("FM", "NFM", "AM")

    def on_open(self):
        self.lists = {
            "FM": listen_channels.bundled_channels("FM"),
            "NFM": listen_channels.bundled_channels("NFM"),
            "AM": self.app.listen_channels,
        }
        self.group = self.mode if self.mode in self.modes else "AM" if self.mode == "ADSB" else "FM"
        self._select_group()

    def _select_group(self):
        self.view.invalidate_pointer()
        self.items = self.lists[self.group].channels
        self.view.selectable = bool(self.items)
        self.view.select_min = 1 if self.items else 0
        self.view.scroll = 0
        state = self.app.state
        self.view.selected = next((i for i, item in enumerate(self.items, 1)
                                   if self.group == state.mode and item.frequency_mhz == state.centre_mhz),
                                  self.view.select_min)

    def change_group(self, step):
        self.group = self.modes[(self.modes.index(self.group) + step) % len(self.modes)]
        self._select_group()
        self.refresh()

    def refresh(self):
        from .engine import airband_frequency
        view = self.view
        view.width = min(60 if self.group == "AM" else 46, self.app.scr.w - 4)
        view.title = self.lists[self.group].name[:view.width - 6]
        tabs = "  ".join("[%s]" % mode if mode == self.group else " %s " % mode for mode in self.modes)
        view.lines = ["    MHz    " + tabs]
        if not self.items:
            view.lines.append("No saved channels")
        for item in self.items:
            mhz = item.frequency_mhz
            if self.group == "AM":
                dial = airband_frequency(mhz)
            else:
                dial = "%.1f" % mhz if self.group == "FM" else "%.4f" % mhz
            tuned = self.group == self.app.state.mode and mhz == self.app.state.centre_mhz
            compact = self.group == "AM" and view.width < 40
            prefix = ("%s%7s " if compact else "%s%8s  ") % ("*" if tuned else " ", dial)
            label = item.name
            if item.channel and view.width >= 56:
                label += "  (ch %s)" % item.channel
            room = view.width - 4 - len(prefix)
            if len(label) > room:
                label = label[:room - 1] + "…"
            view.lines.append((prefix + label, theme.VALUE if tuned else theme.OVERLAY_FG))
        super().refresh()

    def tune(self):
        item = self.selected_item
        if item is None:
            return
        command = ("mode", (self.group, item.frequency_mhz))
        if self.app._post_mode_commands(self.group, (command,)):
            self.close("action")
            self.app.say("%s  %s  %s" % (self.group, widgets.fmt_mhz(item.frequency_mhz, 6), item.name))


class NetworksPanel(ListPanel):
    """The network list over a spectrum: the C5's survey, or the AC1200 companion's.

    A receiver whose own view is the network table has no such panel.
    """
    kind = "aps"
    title = "WI-FI NETWORKS"
    renderer = "_refresh_ap_overlay"

    @classmethod
    def validate(cls, app, mhz=None):
        if app._list_view() or app.state.profile.key == "ac1200":
            app.say("The table is the network list")
            return False
        return SurveyPanel.validate(app, mhz)

    def freeze(self):
        with self.app.lock:
            self.scan_time = self.app.state.survey_time
            return tuple(self.app.state.aps)

    def refresh(self):
        super().refresh()
        if self.app.state.wifi_enabled:
            self.view.title = "WI-FI (%d) - %s" % (len(self.items), self.app._wifi_status_text())

    def draw(self):
        if self.app.state.wifi_enabled:
            with self.app.lock:
                sampled = self.app.state.survey_time
                current = tuple(self.app.state.aps)
            if sampled != self.scan_time:
                # Replace rows only immediately before painting them. Input
                # between frames still acts on the identities the user saw.
                selected = self.selected_item
                identity = selected[:2] if selected is not None else None
                self.items, self.scan_time = current, sampled
                self.view.selectable = bool(current)
                self.view.select_min = 1 if current else 0
                self.view.selected = next((i + 1 for i, ap in enumerate(current) if ap[:2] == identity),
                                          1 if current else 0)
                self.view.invalidate_pointer()
                self.refresh()
        super().draw()

    def frequency(self, item):
        return item[1]

    def tune(self):
        """Enter: the C5 tunes to its network; the companion's network opens its details."""
        item = self.selected_item
        if not self.app.state.wifi_enabled:
            if item is not None:
                self.app._tune_network(item[1])
            return self.close("action")
        if item is None:
            return self.close("action")
        self.app._open_network_details((item[0], item[1]), parent=self)

    def scan_channel(self):
        """t: scan only the selected network's channel, or the whole scope again."""
        item = self.selected_item
        if self.app._wifi_narrowed():
            self.app._post_wifi_select(0)
            self.app.say("Scanning all channels of the scope again")
        elif item is not None:
            self.app._post_wifi_select(item[1])
            self.app.say("Passive scan requested at %d MHz; t scans all channels again" % item[1])


class SignalsPanel(ListPanel):
    kind = "signals"
    title = "SIGNALS"
    renderer = "_refresh_signal_overlay"

    def freeze(self):
        return self.app.signals

    def details(self):
        if self.selected_item is not None:
            self.app._open_signal_info(self.selected_item)

    def video(self):
        if self.selected_item is not None:
            self.app.open_overlay("vtx", self.selected_item.mhz)

    def data(self):
        from . import carriers, packet_radio
        if self.selected_item is None:
            return
        mhz = carriers.packet_frequency(self.selected_item.mhz)
        if not packet_radio.protocol(mhz):
            self.app.say(packet_radio.BANDS)
            return
        self.close("action")
        self.app._post_mode_commands("DATA", (("mode", ("DATA",)), ("centre", (mhz,))))

    def tetra(self):
        from .engine import voice_tune_error, voice_tune_ok
        item = self.selected_item
        if item is None:
            return
        if not voice_tune_ok("TETRA", item.mhz):
            self.app.say(voice_tune_error("TETRA"))
            return
        self.close("action")
        self.app._post_mode_commands("TETRA", (("mode", ("LIVE",)), ("centre", (item.mhz,)), ("mode", ("TETRA",))))


class ChannelsPanel(ListPanel):
    kind = "channels"
    title = "CHANNELS"
    renderer = "_refresh_channel_overlay"

    @classmethod
    def validate(cls, app, mhz=None):
        if app.state.profile.key == "ac1200":
            app.say("AC1200 reports Wi-Fi advertisements, not spectrum occupancy")
            return False
        if app.state.profile.key == "aiov2":
            return True
        if app.state.profile.key == "mediatek":
            app.say("Snapshot gaps do not establish Wi-Fi channel occupancy")
            return False
        return True

    def freeze(self):
        self.measurement_key = self.app._visible_meas_key
        return self.app.channels

    def refresh(self):
        # Fresh measurements can update the fixed rows, but a different span
        # cannot replace the row the operator selected before pressing Enter.
        # AIO has no channel rows. The fraction is the span on screen, including
        # the first spectrum that arrives after the panel opens.
        if self.app.state.profile.key == "aiov2":
            self.measurement_key = self.app._visible_meas_key
        else:
            current = {(item.number, item.mhz): item for item in self.app.channels}
            if self.app._visible_meas_key == self.measurement_key:
                self.items = tuple(current.get((item.number, item.mhz), item) for item in self.items)
        super().refresh()


class SignalInfoPanel(Panel):
    kind = "signal_info"
    title = "CARRIER TYPE EVIDENCE"
    renderer = "_refresh_signal_info"

    def __init__(self, app, *, peak, **options):
        super().__init__(app, **options)
        self.peak = peak

    def valid(self):
        return super().valid() and (self.parent is None or self.parent.valid())

    def on_close(self, reason):
        if reason == "user" and self.parent is not None and not self.parent.closed:
            self.app.panel = self.parent
            self.parent.refresh()


class DetailPanel(Panel):
    """Details of a listed item.

    The rows are read again on every frame, so levels, counts and newly
    decoded fields stay current while the panel is open.
    """
    kind = "details"
    renderer = "_refresh_detail_overlay"

    def __init__(self, app, *, title, lines, **options):
        super().__init__(app, **options)
        self.view.title = title
        self.lines = lines

    def valid(self):
        return super().valid() and (self.parent is None or (not self.parent.closed and self.parent.valid()))

    def draw(self):
        self.refresh()
        super().draw()

    def on_close(self, reason):
        # Opened from a list: Esc returns to it, with its selection, as the
        # signal evidence panel does.
        if self.parent is None or self.parent.closed:
            return
        if reason == "user":
            self.app.panel = self.parent
            self.parent.refresh()
        else:
            self.parent.close(reason)


class AircraftSourcePanel(ListPanel):
    """Browsing does not interrupt the current decoder."""
    kind = "aircraft_source"
    title = "AIRCRAFT SOURCE"
    invalidates_on_change = True

    def freeze(self):
        return (*aircraft_sources.SOURCES, "all")

    def on_open(self):
        app = self.app
        with app.lock:
            pending = app._aircraft_source_request
            if pending is not None and not pending[-1].is_set():
                # A second u can arrive while the old decoder is closing.
                name, dwell, members, _ = pending
            else:
                app._aircraft_source_request = None
                state = app.state
                name, dwell, members = state.aircraft_source, state.aircraft_dwell_s, state.aircraft_scan_sources
        self.dwell = dwell or aircraft_sources.DEFAULT_DWELL_S
        self.picked = set(members)
        self.editing = False
        self.view.selected = 1 + self.items.index("all" if dwell else name)
        self._check_helpers()

    def _check_helpers(self):
        self.installed = {name for name, spec in aircraft_sources.SOURCES.items()
                          if aircraft_sources.executable(spec)}
        self.checked_at = time.monotonic()

    def valid(self):
        return super().valid() and self.app._input_mode() == "ADSB"

    @property
    def selection(self):
        """Only explicit checkbox edits change Enter on a named row from hold to scan."""
        if not self.editing and self.selected_item != "all":
            return (self.selected_item,)
        return tuple(name for name in aircraft_sources.SOURCES if name in self.picked)

    def adjust(self, key):
        if self.editing or self.selected_item == "all":
            times = aircraft_sources.DWELL_SECONDS
            step = 1 if key == "RIGHT" else -1
            self.dwell = times[(times.index(self.dwell) + step) % len(times)]
        else:
            self.view.selected = len(self.items)
        self.refresh()

    def pick(self, *, all_rows=False):
        if all_rows or self.selected_item == "all":
            sources = aircraft_sources.SOURCES
            self.picked = set() if len(self.picked) == len(sources) else set(sources)
        else:
            self.picked.symmetric_difference_update((self.selected_item,))
        self.editing = True
        self.refresh()

    def handle_mouse(self, btn, col, row, down):
        if down and btn & ~0b11100 == 0:
            index = self.view.select_at(col, row, self.app.scr)
            if index and self.selected_item != "all" and 0 <= col - (self.view._frame[0] + 2) < 3:
                self.pick()
        else:
            super().handle_mouse(btn, col, row, down)

    def draw(self):
        action = "clear" if len(self.picked) == len(aircraft_sources.SOURCES) else "all"
        hint = "↑↓  a %s  i info" % action
        if self.view.width >= 48:
            hint += "   %d picked" % len(self.picked)
        self.view.draw(self.app.scr, navigation_hint=hint)

    def info(self):
        source = aircraft_sources.SOURCES.get(self.selected_item)
        title = source.title if source else "SCAN SELECTION"
        self.app.open_details(title, self._details, parent=self)

    def _details(self):
        self._availability()
        sources = aircraft_sources.SOURCES
        if self.selected_item == "all":
            yield ("%d selected" % len(self.picked), theme.CYAN)
            for name in self.selection:
                yield "%-17s %s" % (sources[name].title, self.status[name])
            if len(self.picked) >= 2:
                yield "%d s per visit. + returns sooner." % self.dwell
            elif self.picked:
                yield "Enter holds this source."
            else:
                yield "Use Space to pick sources."
            return
        name = self.selected_item
        source = sources[name]
        if self.status[name] == "missing":
            yield ("Install readsb" if name == "1090" else "Run python3 tools/build_aircraft.py", theme.WARN)
        elif self.status[name] == "failed":
            yield ("Decoder failed. See log (l). Press 7 from aircraft to retry.", theme.WARN)
        elif self.status[name] == "no fix":
            yield ("Glider needs GPS or manual receiver coordinates.", theme.WARN)
        if source.channels:
            yield ("Channels (MHz)", theme.CYAN)
            yield "  ".join("%.3f" % mhz for mhz in source.channels)
        yield "Tuner centre  " + source.tuning
        yield "%s  %s MS/s" % (source.program, source.rate / 1e6)
        yield source.description

    def _availability(self):
        if time.monotonic() - self.checked_at >= 2:
            self._check_helpers()
        with self.app.lock:
            state = self.app.state
            failed = state.aircraft_failed_sources
            if not state.aircraft_dwell_s and state.aircraft_error:
                failed = (state.aircraft_source,)
        has_fix = self.app._aircraft_receiver()[0] is not None
        self.status = {name: "missing" if name not in self.installed else "failed" if name in failed else
                       "no fix" if name == "glider" and not has_fix else "" for name in aircraft_sources.SOURCES}

    def refresh(self):
        self._availability()
        with self.app.lock:
            state = self.app.state
            active, preferred = state.aircraft_source, state.aircraft_preferred
            listening = self.app.engine.airband_requested()
        sources = aircraft_sources.SOURCES
        count = len(self.picked)
        scope = "Scan all" if count == len(sources) else "Scan %d/%d" % (count, len(sources))
        scan = "%s  %d s each" % (scope, self.dwell)
        if not count:
            scan = "Space picks sources"
        elif count == 1:
            scan = "Hold " + sources[next(iter(self.picked))].tuning
        preview = scan if self.editing or self.selected_item == "all" else "End → " + scope
        if listening:
            preview = "Close airband first"
        self.view.width = min(72, self.app.scr.w - 4)
        wide = self.view.width >= 70
        self.view.title = (self.title if wide else "AIRCRAFT") + " | " + preview
        selected = sources.get(self.selected_item)
        heading = "* tuned   + aircraft heard last visit   MHz = tuner centre"
        if not wide:
            heading = selected.picker_detail if selected else "* tuned   + heard on last visit"
        self.view.lines = [heading]
        for name, spec in sources.items():
            status = self.status[name]
            markers = ("*" if name == active else " ") + ("+" if name in preferred else " ")
            check = "[x]" if name in self.picked else "[ ]"
            line = "%s %s %-16s" % (check, markers, spec.title)
            if wide:
                line += "  %-32s  %s" % (spec.picker_detail, status)
            elif status:
                line += " " + status
            colour = theme.WARN if status else theme.VALUE if name == active else theme.OVERLAY_FG
            self.view.lines.append((line.rstrip(), colour))
        if count >= 2:
            scan += "  Revisit + sooner   Skip missing" if wide else "  + sooner"
        self.view.lines.append((scan, theme.CYAN))
        super().refresh()

    def choose(self):
        if not self.valid():
            self.close("invalid")
            return
        selected = self.selection
        if not selected:
            self.app.say("Pick a source with Space")
            return
        name = selected[0] if len(selected) == 1 else "all"
        self._check_helpers()
        if name == "all" and not self.installed.intersection(self.picked):
            self.app.say("No selected decoder installed. Check help (h)")
            return
        if name != "all" and name not in self.installed:
            self.app.say("Install readsb" if name == "1090" else "Run python3 tools/build_aircraft.py")
            return
        members = tuple(aircraft_sources.SOURCES)
        if name == "all":
            members = selected
            args = (name, self.dwell)
            value = {"source": name, "dwell_s": self.dwell}
            if len(members) < len(aircraft_sources.SOURCES):
                args += (members,)
                value["sources"] = members
        else:
            args = (name,)
            value = name
        done = self.app.engine.request_aircraft_source(*args)
        if done is None:
            self.app.say("Return to aircraft and try again")
            return
        self.close("action")
        self.app._aircraft_replay_at = None
        self.app._aircraft_source_request = (name, self.dwell if name == "all" else 0, members, done)
        if not self.app.headless:
            try:
                user_config.write_json(user_config.config_path("aircraft-source.json"), value)
            except OSError:
                self.app.say("Source changed for this run only. Could not save aircraft-source.json")


class AircraftSearchPanel(ListPanel):
    """Keep the highlighted contact and source across updates and reordering."""
    kind = "aircraft_search"
    invalidates_on_change = True
    limit = 24

    def on_open(self):
        self.query = ""
        self.saved_only = False
        self.history = False
        self.index = aircraft_history.SearchIndex()

    def valid(self):
        return super().valid() and self.app._input_mode() == "ADSB"

    def refresh(self):
        app, view = self.app, self.view
        watched = app.aircraft_watch.addresses
        selected = self.selected_item
        address = selected["hex"] if selected else app._aircraft_selected
        source = app._aircraft_view_source()
        if self.history:
            rows = self.index.candidates(app._aircraft_history)
        else:
            rows = app._aircraft_rows(filtered=False)
        if app.aircraft_db:
            app.aircraft_db.annotate(rows)
        self.items = aircraft_view.search_rows(rows, self.query, watched, saved_only=self.saved_only,
                                               history=self.history)
        view.width = min(80, app.scr.w - 4)
        view.height = min(22, app.scr.h - 4)
        if self.history:
            view.title = "WATCHED HISTORY" if self.saved_only else "AIRCRAFT HISTORY"
            view.title += " | 5 MIN"
        else:
            view.title = "WATCHLIST" if self.saved_only else "FIND AIRCRAFT"
            view.title += " | " + app._aircraft_status_label()
        view.selectable = bool(self.items)
        view.select_min = 1 if self.items else 0
        preferred = selected.get("_source", source) if selected else source
        matching = [(i, row.get("_source")) for i, row in enumerate(self.items, 1) if row["hex"] == address]
        view.selected = next((i for i, name in matching if name == preferred),
                             matching[0][0] if matching else view.select_min)
        prompt = aircraft_view.search_prompt(self.query, view.width - 4,
                                             registration_only=app._registration_only(), history=self.history)
        view.lines = [(prompt, theme.OVERLAY_TITLE)]
        if self.items:
            view.lines.extend(self.items)
        elif self.saved_only and app.aircraft_watch.error:
            view.lines += ["Cannot read aircraft-watch.json", "See the event log (l)."]
        elif self.history:
            view.lines += ["No matching recordings." if self.query else
                           "No watched reports recorded." if self.saved_only else "No recorded aircraft yet.",
                           "Left returns to frame search."]
        elif aircraft.valid_contact(self.query.strip().upper()):
            action = "remove" if self.query.strip().upper() in watched else "watch"
            view.lines += ["Address not saved." if self.saved_only else "No matching report.",
                           "* to %s %s" % (action, self.query.strip().upper())]
        elif self.query:
            view.lines += ["No matches. Ctrl-U clears."]
        elif self.saved_only:
            view.lines += ["No saved addresses.", "Type an address and press *."]
        else:
            view.lines += ["No recent aircraft.", "Tab shows saved addresses."]
        hints = actions.panel_hints(actions.snapshot(app, owner=self.kind))
        view.footer = widgets.fit_hints(hints, view.width - 4, gap=" " if view.width < 48 else "  ")

    def draw(self):
        def result(row):
            return aircraft_view.search_line(row, self.view.width - 4, self.app.aircraft_watch.addresses, self.query)

        self.view.draw(self.app.scr, format_item=result)

    def handle_key(self, key):
        # Printable shortcuts belong to the editor except the watch key.
        if key == "SPACE" or len(key) == 1 and key != "*" and key.isprintable():
            self.insert(" " if key == "SPACE" else key)
        else:
            super().handle_key(key)

    def insert(self, text):
        if not text.isascii() or not text.isprintable() or len(self.query + text) > self.limit:
            self.app.say("Use up to %d ASCII characters" % self.limit)
            return
        self.query += text
        self.changed()

    def paste(self, payload):
        if payload is None:
            self.app.say("Paste is too long for search")
        elif payload:
            self.insert(payload.decode("ascii", errors="replace"))

    def edit(self, key):
        self.query = "" if key == "CTRL-U" else self.query[:-1]
        self.changed()

    def switch(self):
        self.saved_only = not self.saved_only
        self.changed()

    def change_time(self, key):
        self.history = key == "RIGHT"
        self.changed()

    def changed(self):
        self.view.invalidate_pointer()
        self.view.scroll = 0
        self.refresh()
        if (self.items and self.items[0]["hex"] == self.query.strip().upper()
                and self.selected_item["hex"] != self.items[0]["hex"]):
            self.view.selected = 1

    def watch(self):
        row = self.selected_item
        address = row["hex"] if row else self.query.strip().upper()
        if not aircraft.valid_contact(address):
            self.app.say("Select a row or type a full address")
            return
        self.app._toggle_aircraft_watch(address)
        # A watch edit can remove a row, but it doesn't change the query.
        # Keep the user's choice even if a different row is an exact match.
        self.view.invalidate_pointer()
        self.refresh()

    def jump(self):
        row = self.selected_item
        if not row:
            self.app.say("No aircraft selected")
            return
        app, address = self.app, row["hex"]
        if self.history:
            # Never substitute a newer report if this exact sample aged out.
            history, target = app._aircraft_history, row["_frame"]
            history.prune()
            frame = history.frame(target.at)
            current = None
            if frame.available and frame.snapshot is target.snapshot:
                current = next((r for r in frame.rows if r["hex"] == address), None)
            if current is None:
                app.say("Recording expired for " + address)
                self.refresh()
                return
            if app.aircraft_db:
                app.aircraft_db.annotate([current], flags_only=True)
            app._aircraft_replay_at = target.at
        else:
            # The decoder can replace its document between drawing and Enter.
            current = next((r for r in app._aircraft_rows(filtered=False) if r["hex"] == address), None)
            if current is None:
                app.say("No recent report for " + address)
                return
        _, mode = app._aircraft_ordering()
        if not aircraft_view.select_rows([current], filter_mode=mode,
                                         watched=app.aircraft_watch.addresses):
            app._aircraft_filter = "all"
            app.say("Showing all aircraft")
        app._aircraft_selected = address
        self.close("action")


class AircraftPanel(Panel):
    footer_margin = 8
    kind = "aircraft"
    title = "AIRCRAFT"
    renderer = "_refresh_aircraft_overlay"

    @classmethod
    def validate(cls, app, mhz=None):
        app._select_aircraft(app._aircraft_rows())
        if app._aircraft_selected is None:
            app.say("No recent aircraft to inspect")
            return False
        return True

    def on_open(self):
        self.app._aircraft_detail = self.app._aircraft_selected
        self.listen_target = None

    def draw(self):
        super().draw()
        # A refresh can run between buffered keys without painting anything.
        # Only arm a channel the operator has seen on this contact.
        if self.view.scroll == 0:
            self.listen_target = self.voice_target

    def valid(self):
        return super().valid() and self.app._input_mode() == "ADSB"

    def seek(self, key):
        self.app._seek_aircraft(key)
        self.refresh()

    def can_listen(self):
        app = self.app
        # A dwell, expiry or replay seek can replace the displayed document.
        if (app._aircraft_replay_at is None and self.listen_target is not None
                and self.voice_target == self.listen_target):
            with app.lock:
                if self.listen_target.live_carrier(app.state) is not None:
                    return True
        row = app._aircraft_detail_row()
        if row and "voice_channel" in row and app._aircraft_status_label() == "LIVE":
            app.say("New channel. Home to check before L" if self.view.scroll else "New channel. Check before L")
        else:
            app.say("No live assignment. Esc then L for AM")
        return False

    def listen(self):
        if self.can_listen():
            self.app.open_overlay("airband")

    def select_aircraft(self, key):
        app = self.app
        rows = app._aircraft_rows()
        if rows:
            step = -1 if key == "LEFT" else 1
            index = next((i for i, row in enumerate(rows) if row["hex"] == app._aircraft_detail),
                         len(rows) if step < 0 else -1)
            address = rows[max(0, min(len(rows) - 1, index + step))]["hex"]
            if address != app._aircraft_detail:
                app._aircraft_selected = app._aircraft_detail = address
                self.view.scroll = 0
            self.refresh()


class AircraftStatsPanel(Panel):
    kind = "aircraft_stats"
    title = "AIRCRAFT SESSION"
    renderer = "_refresh_aircraft_stats_overlay"

    @classmethod
    def validate(cls, app, mhz=None):
        if "ADSB" not in app.state.profile.modes:
            app.say("Aircraft statistics need AIO v2 RTL-SDR")
            return False
        return True

    def on_open(self):
        # The cached signature belongs to the previous panel's rendered rows.
        self.app._aircraft_stats_key = None

    def reset(self):
        app = self.app
        app._aircraft_stats.reset()
        app._aircraft_stats_key = None
        app._aircraft_observed_document = None
        self.refresh()
        app.say("Aircraft statistics reset")


class VideoPanel(Panel):
    kind = "vtx"
    invalidates_on_change = True
    renderer = "_refresh_vtx_overlay"

    def __init__(self, app, *, mhz=None, **options):
        super().__init__(app, **options)
        self.mhz = mhz
        self.ack = None
        self.view = widgets.VideoOverlay()

    @classmethod
    def validate(cls, app, mhz=None):
        if "VTX" not in app.state.profile.modes:
            app.say("VTX video is unavailable on AIO v2")
            return False
        return True

    def on_open(self):
        self.ack = self.app.engine.post("vtx_open", *(() if self.mhz is None else (self.mhz,)))

    def valid(self):
        return (self.app.state.profile.key == self.profile_key
                and (self.ack is None or not self.ack.is_set() or self.app._input_mode() == "VTX"))

    def on_close(self, reason):
        if reason in ("user", "replace"):
            self.app.engine.post("vtx_close")

    def handle_mouse(self, btn, col, row, down):
        pass


class AirbandPanel(Panel):
    kind = "airband"
    invalidates_on_change = True

    def __init__(self, app, **options):
        super().__init__(app, **options)
        self.listen_ack = None
        self.view = airband_view.AirbandOverlay()
        self.painted = {}

    @classmethod
    def validate(cls, app, mhz=None):
        if "ADSB" not in app.state.profile.modes:
            app.say("Airband listening needs AIO v2 RTL-SDR")
            return False
        if app._input_mode() != "ADSB":
            app.say("Airband listening starts from the aircraft view (7)")
            return False
        if not app._aircraft_audio.cancel(wait=True):
            app.say("Aircraft sound output still closing; press L to retry")
            return False
        # Releasing the sound output can take up to a second.
        return app.overlay_kind != "aircraft" or app.panel.can_listen()

    def on_open(self):
        app = self.app
        if self.parent is not None:
            self.listen_ack = app.engine.post("aircraft_listen", True, self.parent.listen_target)
        else:
            app.engine.post("aircraft_listen", True)
        app._airband_help = False
        app._airband_saved = False
        app._airband_page = 0
        app._airband_recall = {}
        app.toast = ""

    def valid(self):
        if not super().valid() or (self.app.state.mode != "ADSB" and self.app._input_mode() != "ADSB"):
            return False
        return self.listen_ack is None or not self.listen_ack.is_set() or self.app.state.aircraft_listen

    def on_close(self, reason):
        if self.parent is not None:
            if reason == "invalid" and self.parent.valid():
                self.app.panel = self.parent
                self.app.say("Assignment changed. Check before L")
                return
            self.parent.close(reason)
        if reason in ("user", "replace"):
            self.app.engine.post("aircraft_listen", False)

    def refresh(self):
        if self.listen_ack is not None and self.listen_ack.is_set() and self.app.state.aircraft_listen:
            # The badge may have opened airband first on the operator's dial.
            if self.app.state.aircraft_comms_mhz != self.parent.listen_target.carrier:
                self.app.say("Airband already open. Check the frequency")
            self.parent.close("replace")
            self.parent = self.listen_ack = None
        self.app._refresh_airband_overlay()

    def handle_key(self, key):
        # A buffered key or wheel event must not change the dial if the
        # engine rejects the assignment and restores the telemetry panel.
        if self.listen_ack is None or key in ("ESC", "q", "L"):
            return super().handle_key(key)

    def handle_mouse(self, btn, col, row, down):
        app = self.app
        if not down or self.listen_ack is not None:
            return
        wheel = btn & ~0b11100
        if wheel == 0:
            key = self.view.click(col, row, (app.scr.w, app.scr.h))
            intent = self.painted.get(key)
            if intent is not None:
                intent.run(app)
        elif wheel in (64, 65):
            self.handle_key("RIGHT" if wheel == 64 else "LEFT")


PANEL_TYPES = {cls.kind: cls for cls in (
    FeaturePanel, FeatureSearchPanel, HelpPanel, LogPanel, RadioPanel, SurveyPanel, CapturePanel, TriggerPanel,
    RDSPanel, PresetsPanel, NetworksPanel, SignalsPanel, ChannelsPanel, AircraftPanel, AircraftSourcePanel, AircraftSearchPanel,
    AircraftStatsPanel, VideoPanel, AirbandPanel, MeshPanel, ElrsPanel, AboutPanel, SargePanel, BadgePanel,
)}


def create(app, kind, mhz=None):
    cls = PANEL_TYPES.get(kind)
    if cls is None:
        raise ValueError("Unknown panel: " + kind)
    return cls(app, mhz=mhz) if cls.validate(app, mhz) else None

