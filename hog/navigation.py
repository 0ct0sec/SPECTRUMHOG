# SPDX-License-Identifier: GPL-3.0-or-later
"""Task groups for the terminal UI; browsing never touches the receiver."""
from dataclasses import dataclass
import textwrap

from . import theme, widgets


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    detail: str


def feature_groups(state, *, spectrum_style="flat", labels=True, map_mode=False):
    """Only offer actions that apply to the selected radio and current view."""
    aio = state.profile.key == "aiov2"
    mode = state.mode
    spectrum = mode in ("PANO", "LIVE", "WIFI", "FM", "NFM", "AM")
    receive = [
        Action("1", "FM panorama" if aio else "2.4 GHz panorama", "Sweep the default band; restore its saved cursor."),
        Action("2", "Next panorama preset" if aio else "5 GHz panorama", "Switch band and start its panorama sweep."),
        Action("3", "Live spectrum", "Inspect the spectrum at the cursor frequency."),
    ]
    if aio:
        receive += [
            Action("4", "FM broadcast audio", "Listen to 88-108 MHz mono FM; requires aplay."),
            Action("5", "NFM voice", "Listen to analog narrowband FM; requires aplay."),
            Action("6", "AM voice", "Listen to analog AM voice; requires aplay."),
            Action("7", "Aircraft / ADS-B", "Receive 1090 MHz aircraft reports; requires readsb."),
        ]
        if mode == "ADSB":
            receive.append(Action("L", "Listen to airband", "Listen to AM; pauses ADS-B until Esc returns."))
    else:
        receive += [
            Action("4", "BLE advertising", "Catch advertisements on channels 37, 38 and 39."),
            Action("5", "Run Wi-Fi survey", "Run a passive scan using the saved survey settings."),
            Action("6", "Analog VTX video", "Open video at the cursor; Esc restores the view."),
        ]

    inspect = []
    if spectrum:
        inspect.append(Action("s", "Signals", "Inspect carrier candidates; Enter tunes, i explains."))
    if not aio:
        inspect += [
            Action("S", "Wi-Fi survey settings", "Choose band, channel and dwell; Enter starts a scan."),
            Action("W", "Wi-Fi networks", "Inspect the last survey; Enter tunes a network."),
        ]
        if spectrum:
            inspect.append(Action("o", "Channel occupancy", "Compare channel power and eight-second occupancy."))
    if mode == "ADSB":
        inspect += [
            Action("ENTER", "Aircraft telemetry", "Inspect the selected aircraft's received telemetry."),
            Action("s", "Sort aircraft", "Cycle address, age, altitude, range or signal order."),
            Action("f", "Filter aircraft", "Cycle all, positioned, airborne and ground reports."),
        ]

    receiver = [Action("g", "Gain down", "Lower receiver gain by one step."),
                Action("G", "Gain up", "Raise receiver gain by one step."),
                Action("a", "Automatic gain", "Enable the receiver's automatic gain control.")]
    if spectrum:
        receiver.insert(0, Action("f", "Enter frequency", "Type a frequency in MHz; Enter tunes, Esc cancels."))
    if mode in ("FM", "NFM", "AM"):
        receiver[1:1] = [
            Action("-", "Volume down", "Lower audio playback volume by ten percent."),
            Action("+", "Volume up", "Raise audio playback volume by ten percent."),
            Action("m", "Mute: " + ("on" if state.fm_muted else "off"), "Toggle audio playback muting."),
        ]
        if mode == "FM":
            receiver += [Action("j", "Seek previous station", "Search downward for an FM broadcast candidate."),
                         Action("k", "Seek next station", "Search upward for an FM broadcast candidate."),
                         Action("ESC", "Stop station seek", "Stop the current FM broadcast search.")]
        else:
            receiver += [Action(",", "Lower voice squelch", "Lower squelch by 1 dB; zero opens the audio."),
                         Action(".", "Raise voice squelch", "Raise squelch by 1 dB to reject weaker audio.")]
    if not aio and mode in ("PANO", "LIVE", "WIFI"):
        receiver.append(Action("b", "Analog bandwidth", "Cycle analog bandwidth; zero selects the widest."))
    if mode == "LIVE":
        receiver += [
            Action("r", "Sample rate", "Cycle the live spectrum sample rate."),
            Action("n", "FFT size", "Cycle the live spectrum FFT size."),
            Action("v", "Spectrum averages", "Cycle the number of spectra averaged per result."),
            Action("t", "Continuous engine", "Toggle continuous live spectrum acquisition."),
        ]
    if mode == "BLE":
        receiver += [Action("LEFT", "Previous BLE channel", "Lock to the previous advertising channel."),
                     Action("RIGHT", "Next BLE channel", "Lock to the next advertising channel."),
                     Action("t", "Channel hopping", "Toggle hopping across advertising channels 37-39.")]
    receiver.append(Action("i", "Radio diagnostics", "Read receiver status; opening this briefly stops streams."))

    display = []
    if spectrum:
        display = [
            Action("V", "Spectrum: " + spectrum_style, "Switch flat spectrum/waterfall and isometric history."),
            Action("p", "Peak hold: " + ("on" if state.peak_hold else "off"), "Toggle the peak trace for the displayed spectrum."),
            Action("x", "Clear spectrum history", "Clear peak traces and the waterfall."),
            Action("w", "Labels: " + ("on" if labels else "off"), "Toggle carrier candidates and surveyed network labels."),
            Action("z", "Automatic dB range", "Fit the displayed level range to the received spectrum."),
            Action("[", "Lower dB floor", "Lower the display floor by 5 dB; disable auto range."),
            Action("]", "Raise dB floor", "Raise the display floor by 5 dB; disable auto range."),
            Action("{", "Lower dB ceiling", "Lower the display ceiling by 5 dB; disable auto range."),
            Action("}", "Raise dB ceiling", "Raise the display ceiling by 5 dB; disable auto range."),
        ]
    elif mode == "ADSB":
        display = [
            Action("m", "Aircraft: " + ("map" if map_mode else "list"), "Switch between the aircraft map and telemetry list."),
            Action("[", "Rewind 10 seconds", "Inspect retained aircraft history; reception continues."),
            Action("]", "Forward 10 seconds", "Move forward through retained aircraft history."),
            Action("{", "Rewind 60 seconds", "Inspect up to five minutes of retained RAM history."),
            Action("}", "Forward 60 seconds", "Move forward through retained aircraft history."),
            Action("\\", "Return to live", "Leave history replay and show the latest reports."),
        ]
        if map_mode:
            display[1:1] = [Action("-", "Zoom out", "Show a wider aircraft map range."),
                            Action("+", "Zoom in", "Show a narrower aircraft map range."),
                            Action("w", "Map labels: " + ("on" if labels else "off"), "Toggle labels on the aircraft map.")]
    session = [
        Action("SPACE", "Resume reception" if state.paused else "Pause reception", "Pause or resume receiver acquisition."),
        Action("c", "Capture I/Q", "Review then save 16k I/Q samples to captures/ (SigMF)."),
        Action("l", "Event log", "Inspect recent receiver events and errors."),
        Action("h", "Keyboard help", "Read shortcuts and measurement limitations."),
        Action("q", "Quit", "Close the application and release the receiver."),
    ]
    return [("Receive", receive), ("Inspect", inspect), ("Receiver", receiver),
            ("Display", display), ("Session", session)]


class FeatureMenu(widgets.Overlay):
    """A small-screen action list with pinned group, detail and key hints."""
    def __init__(self, groups, group=0):
        super().__init__("FEATURES", [], selectable=True)
        self.group = group % len(groups)
        self.groups = groups
        self._targets = []
        self._group_targets = []
        self.refresh(groups)

    @property
    def actions(self):
        return self.groups[self.group][1]

    @property
    def action(self):
        return self.actions[self.selected] if self.actions else None

    def refresh(self, groups):
        selected_key = self.action.key if self.action else None
        self.groups = groups
        self.lines = [action.label for action in self.actions]
        self.selected = next((i for i, action in enumerate(self.actions) if action.key == selected_key),
                             min(self.selected, max(0, len(self.actions) - 1)))

    def change_group(self, delta):
        self.group = (self.group + delta) % len(self.groups)
        self.selected = self.scroll = 0
        self.lines = [action.label for action in self.actions]

    def page_rows(self, scr):
        return max(1, min(scr.h - 2, len(self.actions) + 8) - 8)

    def click(self, col, row):
        for x, y, w, group in self._group_targets:
            if y == row and x <= col < x + w:
                self.change_group(group - self.group)
                return
        for x, y, w, index in self._targets:
            if y == row and x <= col < x + w:
                self.selected = index
                return

    def draw(self, scr):
        w = min(scr.w - 4, 88)
        rows = self.page_rows(scr)
        h = rows + 8
        x, y = (scr.w - w) // 2, (scr.h - h) // 2
        body = w - 4
        scr.box(x, y, w, h, theme.OVERLAY_BORDER, theme.OVERLAY_BG, theme.DOUBLE,
                "FEATURES", theme.OVERLAY_TITLE, shadow=True)
        self._group_targets = []
        tabs = [name for name, _ in self.groups]
        if sum(len(name) + 3 for name in tabs) <= body:
            cx = x + 2
            for index, name in enumerate(tabs):
                text = " " + name + " "
                active = index == self.group
                scr.put(cx, y + 1, text, theme.SELECT_FG if active else theme.OVERLAY_FG,
                        theme.SELECT_BG if active else theme.OVERLAY_BG, active)
                self._group_targets.append((cx, y + 1, len(text), index))
                cx += len(text) + 1
        else:
            scr.put(x + 2, y + 1, "< %s  %d/%d >" % (tabs[self.group], self.group + 1, len(tabs)),
                    theme.OVERLAY_TITLE, maxw=body)
        scr.hline(x + 1, y + 2, w - 2, fg=theme.GRID)
        self.scroll = max(0, min(self.scroll, max(0, len(self.actions) - rows)))
        if self.selected < self.scroll:
            self.scroll = self.selected
        elif self.selected >= self.scroll + rows:
            self.scroll = self.selected - rows + 1
        self._targets = []
        for offset, action in enumerate(self.actions[self.scroll:self.scroll + rows]):
            index = self.scroll + offset
            key = {"ENTER": "Enter", "SPACE": "Space", "ESC": "Esc",
                   "LEFT": "Left", "RIGHT": "Right"}.get(action.key, action.key)
            room = body - len(key) - 2
            label = action.label if len(action.label) <= room else action.label[:room - 3] + "..."
            active = index == self.selected
            fg, bg = (theme.SELECT_FG, theme.SELECT_BG) if active else (theme.OVERLAY_FG, theme.OVERLAY_BG)
            scr.fill(x + 1, y + 3 + offset, w - 2, 1, fg=fg, bg=bg)
            scr.put(x + 2, y + 3 + offset, label.ljust(body - len(key)) + key, fg, bg, active)
            self._targets.append((x + 1, y + 3 + offset, w - 2, index))
        if not self.actions:
            scr.put(x + 2, y + 3, "No controls in this view.", theme.DIM, maxw=body)
        position = "%d/%d" % (self.selected + 1, len(self.actions)) if self.actions else ""
        scr.hline(x + 1, y + h - 5, w - 2, fg=theme.GRID)
        if position:
            scr.put(x + w - len(position) - 3, y + h - 5, " " + position + " ", theme.DIM)
        detail = self.action.detail if self.action else "Use Receive to choose another receiver mode."
        for offset, line in enumerate(textwrap.wrap(detail, body)[:2]):
            scr.put(x + 2, y + h - 4 + offset, line, theme.OVERLAY_FG, maxw=body)
        scr.put(x + 2, y + h - 2, "Left/Right or Tab: group", theme.DIM, maxw=body)
        scr.put(x + 2, y + h - 1, " Up/Dn select  Enter run  Esc ", theme.OVERLAY_TITLE,
                theme.OVERLAY_BG, maxw=body)
