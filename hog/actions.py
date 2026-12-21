# SPDX-License-Identifier: GPL-3.0-or-later
"""Immutable controls, input resolution and receiver-aware presentations.

Eligibility describes what a key does. Visibility describes what a surface has
room to advertise; hiding a hint never removes its keyboard binding.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
import time
from typing import Callable

from . import aircraft_sources, theme

_SIDEBAND = ("USB", "LSB", "CW")
_VOICE = ("NFM", "AM", *_SIDEBAND)
_LISTENING = ("FM", *_VOICE)


@dataclass(frozen=True)
class Snapshot:
    profile: object
    mode: str = "PANO"
    owner: str = "main"
    band: str = ""
    paused: bool = False
    trigger_db: int | None = None
    muted: bool = False
    recording: bool = False
    denoise: bool = False
    peak_hold: bool = False
    gain: object = None
    # None means the control itself, as in a keyboard reference. A session
    # snapshot carries the selected step so the menu can name it.
    bandwidth: object = None
    centre_mhz: float = 0.0
    aircraft_source: str = "1090"
    source_pick_count: int = 1
    mixed_traffic: bool = False
    search_history: bool = False
    radio_caps: frozenset = field(default_factory=frozenset)
    continuous: bool = False
    ble_hop: bool = True
    spectrum_style: str = "flat"
    labels: bool = True
    map_mode: bool = False
    altitude_colours: bool = False
    coverage: bool = False
    show_spectrum: bool = True
    width: int = 124
    scan: bool = False
    speech_scan: bool = False
    buffering: bool = False
    replay_seconds: object = None
    delay: float = 3
    saved: bool = False
    wifi_enabled: bool = False
    receiver_profiles: tuple = ()
    has_selection: bool = True
    elrs_transport: str = "module-bridge"
    elrs_bind: bool = True
    wifi_view: str = "networks"
    survey_channel: int = 0
    badge_running: bool = False
    mesh_phase: str = "disconnected"
    mesh_field: str = "message"
    mesh_link_details: bool = False
    mesh_reply_available: bool = False

    @property
    def aircraft_radio(self):
        return aircraft_sources.SOURCES[self.aircraft_source]

    @property
    def registration_only(self):
        return self.aircraft_radio.registration_only and not self.mixed_traffic

    @property
    def routed(self):
        return len(self.receiver_profiles) > 1

    @property
    def wifi(self):
        return self.wifi_enabled or "WIFI" in self.profile.modes

    @property
    def native_wifi(self):
        return native_wifi(self.profile, self.wifi_enabled)

    @property
    def card_scans(self):
        return card_scans(self.profile, self.wifi_enabled)

    @property
    def companion(self):
        """The AC1200 scans beside this receiver; its Wi-Fi lives in the W panel."""
        return self.wifi_enabled and self.profile.key not in ("ac1200", "mediatek")

    @property
    def list_view(self):
        return list_view(self.profile, self.mode)

    @property
    def workspace(self):
        """The AC1200 receivers, whose Wi-Fi and Bluetooth views are tables."""
        return self.profile.key in ("ac1200", "mediatek")

    @property
    def aio(self):
        return self.profile.key == "aiov2"

    @property
    def spectrum(self):
        return not self.list_view and self.mode in ("PANO", "LIVE", "WIFI", *_LISTENING)

    @property
    def audio(self):
        return self.mode in (*_LISTENING, "TETRA")

    @classmethod
    def from_state(cls, state, **options):
        aliases = dict(muted="fm_muted", recording="audio_record", denoise="rf_denoise",
                       scan="aircraft_scan", speech_scan="aircraft_scan_speech",
                       buffering="aircraft_buffer", replay_seconds="aircraft_replay_seconds",
                       delay="aircraft_scan_delay_s")
        values = {field.name: getattr(state, aliases.get(field.name, field.name), field.default)
                  for field in fields(cls) if field.name not in options}
        return cls(**values, **options)


def native_wifi(profile, wifi_enabled=False):
    """The AC1200 itself lists the networks (either driver), not a C5 survey."""
    return wifi_enabled or profile.key in ("ac1200", "mediatek")


def list_view(profile, mode):
    """A table of decoded observations owns the main view, not a spectrum."""
    return profile.key == "ac1200" or (profile.key == "mediatek" and mode in ("WIFI", "BLE"))


def card_scans(profile, wifi_enabled=False):
    """The AC1200's stock driver does the scanning, as the receiver itself or
    as the companion: its networks are scanned and inspected, never tuned as
    a spectrum. The settings panel and the network list both ask here."""
    return wifi_enabled or profile.key == "ac1200"


def snapshot(app, *, owner="main"):
    """Copy presentation fields once; callers execute handlers after releasing the lock."""
    panel = app.panel
    while panel is not None and panel.kind != owner:
        panel = panel.parent
    has_selection = (panel.selected_item is not None
                     if panel is not None and owner in ("signals", "aps", "channels", "mesh", "mesh_nodes",
                                                          "feature_search") else True)
    link = app.elrs_link.snapshot() if owner == "elrs" else {}
    transport = link.get("transport", "module-bridge")
    with app.lock:
        mode = app._input_mode()
        return Snapshot.from_state(
            app.state, mode=mode, owner=owner, width=app.scr.w,
            **app._aircraft_controls(owner=owner),
            source_pick_count=(len(panel.selection) if owner == "aircraft_source" and panel is not None else 1),
            search_history=owner == "aircraft_search" and panel is not None and panel.history,
            spectrum_style=app.spectrum_style, labels=app.show_labels,
            map_mode=app._aircraft_map_mode, altitude_colours=app._aircraft_altitude_colours,
            coverage=app._aircraft_coverage, saved=app._airband_saved,
            has_selection=has_selection, elrs_transport=transport,
            elrs_bind=link.get("capabilities", {}).get("bind", transport == "module-bridge"),
            wifi_view=getattr(app, "_wifi_view", "networks"),
            badge_running=owner == "badge" and app.badge.running,
            mesh_phase=panel.phase if owner == "mesh" and panel is not None else "disconnected",
            mesh_link_details=owner == "mesh" and panel is not None and panel.link_details,
            mesh_reply_available=owner in ("mesh_read", "mesh_node") and panel is not None and panel.reply_available,
            mesh_field=panel.field if owner == "mesh_message" and panel is not None else "message")


def value(resolver, context):
    return resolver(context) if callable(resolver) else resolver


def main(c):
    return c.owner == "main"


def never(c):
    return False


@dataclass(frozen=True)
class Footer:
    key: str
    label: object
    order: object
    when: Callable = lambda c: True


@dataclass(frozen=True)
class Action:
    """Resolved presentation; the first four fields retain the public menu API."""
    key: str
    label: str
    detail: str
    active: bool = False
    identity: str = ""
    context: tuple = ()


@dataclass(frozen=True)
class ActionDef:
    identity: str
    keys: tuple
    group: str
    order: int
    label: object
    detail: object
    handler: object = None
    eligible: Callable = main
    visible: Callable = main
    active: object = False
    footer: tuple = ()
    launch: bool = False
    button: object = None
    button_active: object = False
    pointer: object = None
    panel_footer: tuple = ()
    notes: object = ""

    @property
    def key(self):
        return self.keys[0]

    def present(self, context):
        return Action(self.key, value(self.label, context), value(self.detail, context),
                      bool(value(self.active, context)), self.identity,
                      (context.profile.key, context.mode, context.owner))

    def explain(self, context):
        """Full reference text; extra explanation never changes compact menu layout."""
        notes = value(self.notes, context)
        return value(self.detail, context) + (" " + notes if notes else "")


@dataclass(frozen=True)
class PanelHint:
    """One panel footer hint, with independent fit priority and display order."""
    key: str
    label: object
    order: int
    priority: int = 0
    when: Callable = lambda c: True
    surface: str = "footer"


def panel_hint(key, label, order, priority=0, when=lambda c: True, surface="footer"):
    return PanelHint(key, label, order, priority, when, surface)


def _panel_hints(context, surface):
    return (hint for action, hint in _PANEL_HINTS.get(surface, ())
            if available(action, context) and hint.when(context))


def panel_hints(context, surface="footer"):
    result = []
    for hint in _panel_hints(context, surface):
        label = value(hint.label, context)
        result.append((hint.key + (" " + str(label) if label else ""), hint.priority))
    return result


def panel_keybar(context, surface="keybar"):
    return [(hint.key, str(value(hint.label, context))) for hint in _panel_hints(context, surface)]


def button_tuple(context, key, *, wide=True, variant="", label=None):
    """Resolve a painted button without consulting mutable application state."""
    action = resolve(context, key)
    if action is None or action.button is None:
        raise ValueError("No button presentation for %r in %s" % (key, context.owner))
    text = (action.button(context, key, wide, variant) if callable(action.button) else action.button)
    active = action.button_active(context, key) if callable(action.button_active) else action.button_active
    return key, text if label is None else label, bool(active)


@dataclass(frozen=True)
class PaintedAction:
    """The intention painted on one frame, including explicit toggle targets."""
    identity: str
    owner: str
    key: str
    handler: Callable

    def run(self, app):
        if app.panel is not None and app.panel.kind == self.owner:
            self.handler(app, self.key)


def painted_actions(context, recall=()):
    """Freeze commands and channel identities from the same rendered snapshot."""
    recall = dict(recall)
    result = {}
    for action in eligible_actions(context):
        if action.handler is None:
            continue
        for key in action.keys:
            if action.identity == "airband.recall" and key not in recall:
                continue
            handler = action.pointer(context, key, recall.get(key)) if action.pointer else action.handler
            result[key] = PaintedAction(action.identity, context.owner, key, handler)
    return result


def pointer_toggle(command, field):
    return lambda context, key, target: post(command, not getattr(context, field))


def hint(key, label, order, when=lambda c: True):
    return Footer(key, label, order, when)


def owners(*names):
    return lambda c: c.owner in names


ORDINARY_PANELS = ("help", "log", "radio", "survey", "capture", "trigger", "rds", "presets", "aps", "signals",
                  "channels", "signal_info", "aircraft", "aircraft_source", "aircraft_stats", "details", "elrs", "about", "sarge", "badge",
                  "mesh", "mesh_read", "mesh_nodes", "mesh_node", "mesh_report")


def contextual_help(context):
    return context.owner in ("main", "features", "vtx", "mesh_radio", *ORDINARY_PANELS[1:])


def post(command, *args):
    return lambda app, key: app.engine.post(command, *args)


def control(app, key):
    app.engine.post("control", key)


def _pause(app, key):
    done = app.engine.post("control", key)
    if app._input_mode() == "DATA":
        # Report scrolling runs on the UI thread. Keep buffered arrows
        # behind the receiver's pause or resume acknowledgement.
        app._wait_for_receiver(done)


def _filter_bypass(context):
    from .radios import aio_direct_sampling
    return context.aio and aio_direct_sampling(context.mode, context.centre_mhz, context.radio_caps)


def _if_filter_label(context):
    if not context.aio:
        return "Analog bandwidth"
    from .radios import aio_filter_label
    return aio_filter_label(context.mode, context.bandwidth, bypass=_filter_bypass(context))


def _if_filter_detail(context):
    if not context.aio:
        return "Cycle analog bandwidth; zero selects the widest."
    from .radios import aio_filter_detail
    return aio_filter_detail(context.mode, context.bandwidth, bypass=_filter_bypass(context))


def panel(kind):
    return lambda app, key: app.open_overlay(kind)


def tune_entry(app, key):
    app.tune_entry = ""
    app.tune_error = ""


def _frequency_insert(app, key):
    if len(app.tune_entry) >= app._frequency_entry_limit() or (key == "." and "." in app.tune_entry):
        return
    cursor = app.tune_cursor
    app.tune_entry = app.tune_entry[:cursor] + key + app.tune_entry[cursor:]
    app.tune_cursor = cursor + 1
    app._clear_tune_error()


def _frequency_erase(app, key):
    cursor = app.tune_cursor
    start = cursor - 1 if key == "BACKSPACE" else cursor
    if not 0 <= start < len(app.tune_entry):
        return
    app.tune_entry = app.tune_entry[:start] + app.tune_entry[start + 1:]
    app.tune_cursor = start
    app._clear_tune_error()


def _frequency_cursor(app, key):
    cursor = app.tune_cursor
    app.tune_cursor = {"LEFT": max(0, cursor - 1), "RIGHT": min(len(app.tune_entry), cursor + 1),
                       "HOME": 0, "END": len(app.tune_entry)}[key]


def _frequency_clear(app, key):
    app.tune_entry = ""
    app._clear_tune_error()


def _frequency_cancel(app, key):
    app.tune_entry = None
    app._clear_tune_error()


def _frequency_accept(app, key):
    try:
        mhz = float(app.tune_entry.strip())
    except ValueError:
        app.say("need a frequency in MHz")
        accepted = False
    else:
        accepted = app._tune_airband(mhz) if app.overlay_kind == "airband" else app._tune_mhz(mhz)
    if accepted:
        _frequency_cancel(app, key)
    else:
        app.tune_error = app.toast


def _mode(mode):
    return lambda app, key: app._post_mode(mode)


def _panorama(app, key):
    profiles = app.state.receiver_profiles
    band_keys = app.state.profile.band_keys
    if band_keys and len(profiles) <= 1:
        band = band_keys[0] if key == "1" else band_keys[-1]
        app._post_mode_commands("PANO", (("band", (band,)), ("mode", ("PANO",))))
        return
    if len(profiles) > 1:
        # The engine resolves the destination's supported mode together with
        # the band; a snapshot-only route must never receive a PANO command.
        if not app._aircraft_audio.cancel(wait=True):
            app.say("Aircraft sound output still closing; retry the band change")
            return
        if key == "1":
            first = profiles[0]
            done = app.engine.post("band", first.band_keys[0] if first.band_keys else first.default_band)
        else:
            done = app.engine.post("band_next")
        app._wait_for_receiver(done)
        return
    if key == "1":
        command = ("band", (app.state.profile.default_band,))
    elif app.state.profile.key == "aiov2":
        command = ("band_next", ())
    else:
        command = ("band", ("5",))
    app._post_mode_commands("PANO", (command, ("mode", ("PANO",))))


def _receiver_next(app, key):
    if not app._aircraft_audio.cancel(wait=True):
        app.say("Aircraft sound output still closing; retry the receiver change")
        return
    app._post_receiver_next()


def _scan(app, key):
    """Order one passive scan with the saved scope."""
    if app.state.wifi_enabled:
        app.engine.post("wifi_scan")
        app.say("AC1200 scan requested")
    elif app.state.profile.monitor_hop:
        app._post_mode("WIFI")      # the live table listens; there is no scan to order
    else:
        app._post_mode("WIFI")
        app.say("Wi-Fi survey running...")


def _open_wifi(app, key):
    """The Wi-Fi mode key. A receiver whose Wi-Fi view is a table shows it and
    orders nothing there: r is the table's scan. The C5 has no such view, so
    its key runs the survey."""
    state = app.state
    if not state.wifi_enabled and state.profile.key in ("ac1200", "mediatek"):
        if app._input_mode() != "WIFI":
            app._post_mode("WIFI")
        return
    _scan(app, key)


def _radio_status(app, key):
    app.engine.post("radio_status")
    if app.state.wifi_enabled:
        app.engine.post("wifi_status")


def _aircraft_mode(app, key):
    app._pointer_mhz = None
    app._post_mode("ADSB")


def _cycle_mode(app, key):
    modes = tuple(mode for mode in ("PANO", "LIVE", "BLE") if mode in app.state.profile.modes)
    mode = app._input_mode()
    target = modes[(modes.index(mode) + 1) % len(modes)] if mode in modes else "PANO"
    app._post_mode(target, key)


def _quit(app, key):
    app.quit = True
    app._receiver_keys.clear()


def _theme(app, key):
    app.set_theme(theme.following())


def _labels(app, key):
    app.show_labels = not app.show_labels
    app.say("labels %s" % ("on" if app.show_labels else "off"))


def _style(app, key):
    app.spectrum_style = "isometric" if app.spectrum_style == "flat" else "flat"
    if app.state.mode in ("PANO", "LIVE", "WIFI", *_LISTENING):
        app.toast = ""
    else:
        app.say("spectrum view: %s; 3 opens live spectrum" % app.spectrum_style)


def _delta(app, key):
    from . import widgets
    with app.lock:
        centre, digits = app.state.centre_mhz, app.state.profile.frequency_digits
    if key == "D" or (app._reference_mhz is not None and abs(app._reference_mhz - centre) < 1e-9):
        app._reference_mhz = None
        app.say("delta marker cleared")
    else:
        app._reference_mhz = centre
        app.say("delta marker at %s; d on it or D clears" % widgets.fmt_mhz(centre, max(1, digits)))


def _clear(app, key):
    app.engine.post("clear")
    app.wf.clear()
    app._wf_meas_key = app._wf_pending = app._wf_pending_time = None


def _auto_range(app, key):
    app.auto_range = True
    app._range_snap = 3


def _range(app, key):
    app.auto_range = False
    if key == "[":
        app.lo_db -= 5
    elif key == "]":
        app.lo_db = min(app.hi_db - 10, app.lo_db + 5)
    elif key == "{":
        app.hi_db = max(app.lo_db + 10, app.hi_db - 5)
    else:
        app.hi_db += 5


def _seek(app, key):
    mode = app._input_mode()
    direction = -1 if key == "j" else 1
    if mode in (*_VOICE, "TETRA"):
        app.engine.post("fm_seek", direction)
    else:
        app._post_mode_commands("FM", (("fm_seek", (direction,)),))


def _aircraft_map(app, key):
    app._aircraft_map_mode = not app._aircraft_map_mode


def _altitude(app, key):
    app._aircraft_altitude_colours = not app._aircraft_altitude_colours
    app.say("Aircraft altitude colours %s" % ("on" if app._aircraft_altitude_colours else "off"))


def _coverage(app, key):
    app._aircraft_coverage = not app._aircraft_coverage
    app.say("Coverage outline %s%s" % ("on" if app._aircraft_coverage else "off",
                                      "; m shows the map" if not app._aircraft_map_mode else ""))


def _zoom(app, key):
    from .aircraft_map import RANGES_NM
    app._aircraft_initial_range = False
    index = RANGES_NM.index(app._aircraft_range)
    app._aircraft_range = RANGES_NM[max(0, min(len(RANGES_NM) - 1, index + (1 if key == "-" else -1)))]


def _aircraft_order(app, key):
    from . import aircraft_view
    registration_only = app._registration_only()
    sort, mode = app._aircraft_ordering(registration_only)
    if key == "s":
        if registration_only:
            modes = aircraft_view.ACARS_SORT_MODES
        else:
            receiver = (app._aircraft_history.frame(app._aircraft_replay_at).receiver
                        if app._aircraft_replay_at is not None else app._aircraft_receiver()[0])
            modes = tuple(m for m in aircraft_view.SORT_MODES if m != "range" or receiver is not None)
        index = modes.index(sort) if sort in modes else -1
        app._aircraft_sort = modes[(index + 1) % len(modes)]
        label = "registration" if registration_only and app._aircraft_sort == "address" else app._aircraft_sort
        app.say("Aircraft sort: " + label)
    else:
        modes = aircraft_view.ACARS_FILTER_MODES if registration_only else aircraft_view.FILTER_MODES
        if not app.aircraft_watch.addresses:
            if registration_only:
                app.say("Watch a registration with * first", status=True)
                return
            modes = tuple(m for m in modes if m != "watched")
        # A filter already in use must remain escapable after the last report expires.
        if (not registration_only and mode != "military"
                and not (app.aircraft_db and app.aircraft_db.prefixes)
                and not any("dbFlags" in row for row in app._aircraft_rows(filtered=False))):
            modes = tuple(m for m in modes if m != "military")
        app._aircraft_filter = modes[(modes.index(mode) + 1) % len(modes)]
        app.say("Aircraft filter: " + app._aircraft_filter, status=True)
    app._select_aircraft(app._aircraft_rows())


def _aircraft_watch(app, key):
    if app.overlay_kind == "aircraft_search":
        app.panel.watch()
    else:
        address = app._aircraft_detail if app.overlay_kind == "aircraft" else app._aircraft_selected
        app._toggle_aircraft_watch(address)


def _find_recording(app, key):
    app.open_overlay("aircraft_search")
    app.panel.change_time("RIGHT")


def _aircraft_select(app, key):
    from . import aircraft_map
    rows = app._aircraft_rows()
    app._select_aircraft(rows)
    if not rows:
        return
    index = next((i for i, row in enumerate(rows) if row["hex"] == app._aircraft_selected), 0)
    page = max(1, app.scr.h - 9)
    if app._aircraft_map_mode and not app._registration_only():
        _, sidebar_rows = aircraft_map.sidebar_size(app.scr.w - 4, app.scr.h - 8)
        page = sidebar_rows or page
    step = {"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page,
            "HOME": -len(rows), "END": len(rows)}[key]
    app._aircraft_selected = rows[max(0, min(len(rows) - 1, index + step))]["hex"]


def _cue_mute(app, key):
    app._aircraft_audio.retry()
    app.engine.post("fm_mute")
    app.say("Aircraft cue mute toggled")


def _airband_help(app, key):
    app._airband_help = not app._airband_help
    app._airband_page = 0
    app._airband_recall = {}


def _airband_page(app, key):
    app._airband_page += 1


def _airband_recall(app, key):
    if key in app._airband_recall:
        app._tune_airband(app._airband_recall[key])


def _close_stream(app, key):
    app.panel.close("user")


def _audio(c):
    return c.owner == "airband" or (main(c) and c.audio)


def _normal_audio(c):
    return c.owner == "airband" or (main(c) and c.aio and c.mode != "ADSB")


def _receiver(c):
    return c.owner in ("main", "airband", "vtx")


def _survey_view(c):
    """The AC1200 network table; the companion's list lives in its panel."""
    return main(c) and c.list_view and c.mode != "BLE"


def _scan_table(c):
    """The table of a card that looks by scanning; a monitor table listens instead."""
    return _survey_view(c) and not c.profile.monitor_hop


def _wifi_list(c):
    """A network list over a spectrum: the C5's survey, or the AC1200 companion's."""
    return main(c) and not c.list_view and (not c.aio or c.wifi_enabled)


def _scope_label(c):
    return "Listen scope" if c.profile.monitor_hop else "Scan scope"


def _bluetooth_view(c):
    return main(c) and c.list_view and c.mode == "BLE"


def _aircraft(c):
    return main(c) and c.mode == "ADSB"


def _spectrum(c):
    return main(c) and c.spectrum


def _tunable(c):
    return main(c) and (c.spectrum or c.mode in ("TETRA", "DATA"))


def _live(c):
    return main(c) and c.mode == "LIVE"


def _display(c):
    return _spectrum(c) and c.show_spectrum


def _ordinary(c):
    return main(c) and c.mode != "ADSB"


def _tuning_label(c):
    return ("1kHz" if c.mode in _SIDEBAND else "100kHz" if c.mode == "FM"
            else "6.25kHz" if c.mode in ("NFM", "AM", "TETRA") else "10kHz" if c.aio else "tune")


# Group order and intra-group order are presentation metadata, never precedence.
GROUP_ORDER = ("Spectrum", "Audio", "Aircraft", "Wi-Fi", "Decoders", "Receiver", "Display", "Session", "Navigation")
GLOBAL_ACTIONS = (
    ActionDef("quit.global", ("F10", "CTRL-C"), "Session", 5, "Quit from any context",
              "Close the application, including from panels and frequency entry.", _quit,
              eligible=lambda c: True, visible=never,
              panel_footer=(panel_hint("F10", "Quit", 0, when=lambda c: c.owner != "main", surface="header"),)),
    ActionDef("display.redraw", ("CTRL-L",), "Display", 11, "Redraw screen",
              "Repaint the terminal from any view; keep reception, selection and pending input.",
              lambda app, key: app.scr.invalidate(), eligible=lambda c: True, visible=never),
    ActionDef("display.theme", ("F9",), "Display", 12, "Next colour theme",
              "Switch to the next colour theme (%s); the choice is kept for later sessions."
              % ", ".join(theme.label(name) for name in theme.NAMES),
              _theme, eligible=lambda c: True, visible=never),
)
GLOBAL_IDENTITIES = frozenset(action.identity for action in GLOBAL_ACTIONS)


MAIN_ACTIONS = (
    ActionDef("panorama.default", ("1",), "Spectrum", 0,
              lambda c: "First receiver band" if c.routed else "FM panorama" if c.aio else
              "%s panorama" % c.profile.bands[c.profile.band_keys[0]]["name"] if c.profile.band_keys else "2.4 GHz panorama",
              lambda c: "Select the first receiver's default band and restore its saved cursor." if c.routed else
              "Sweep the default band; restore its saved cursor.", _panorama,
              active=lambda c: c.mode == "PANO" and c.band == (
                  c.profile.band_keys[0] if c.profile.band_keys and not c.routed else c.profile.default_band),
              launch=True),
    ActionDef("panorama.next", ("2",), "Spectrum", 1,
              lambda c: "Next receiver band" if c.routed else "Next panorama preset" if c.aio else "5 GHz panorama",
              lambda c: "Select the next supported band and its receiver." if c.routed else
              "Switch band and start its panorama sweep.", _panorama,
              active=lambda c: not c.aio and c.mode == "PANO" and c.band == "5", launch=True),
    ActionDef("mode.live", ("3",), "Spectrum", 2, "Live spectrum",
              "Inspect the spectrum at the cursor frequency.", _mode("LIVE"),
              active=lambda c: c.mode == "LIVE", launch=True,
              footer=(hint("3", "live", 2.5, lambda c: main(c) and c.mode == "DATA"),
                      hint("3", "live", 2, _aircraft), hint("3", "live", 18, lambda c: main(c) and c.audio))),
    ActionDef("mode.live.enter", ("ENTER",), "Spectrum", 2, "Live spectrum",
              "Inspect the spectrum at the cursor frequency.", _mode("LIVE"),
              eligible=_ordinary, visible=never),
    ActionDef("signals", ("s",), "Spectrum", 3, "Signals",
              "Inspect carrier candidates; Enter tunes, i explains.", panel("signals"),
              eligible=_ordinary, visible=_spectrum,
              footer=(hint("s", "sig", 3, lambda c: _spectrum(c) and not c.audio),)),
    ActionDef("trigger", ("!",), "Spectrum", 4, "Single-shot trigger",
              "Freeze on the first new peak at or above a chosen dB level.", panel("trigger"),
              eligible=_live, visible=_live, active=lambda c: c.trigger_db is not None,
              footer=(hint("!", lambda c: "trig" if c.width < 60 else "trigger", 2.5, _live),),
              notes="Space disarms and toggles pause. The trigger checks source bins before peak hold. "
                    "It saves no I/Q. Gaps between snapshots can hide short bursts."),
    ActionDef("trace.review", ("UP", "DOWN", "BACKSPACE"), "Spectrum", 5, "Review paused traces",
              "While paused, Up goes older, Down newer and Backspace returns to the latest trace. "
              "Click a bar in the peak strip to jump to that trace.",
              lambda app, key: app.browse_trace(key), eligible=_live, visible=never,
              footer=(hint("↑↓", lambda c: "hist" if c.width < 42 else "trace", -1, lambda c: _live(c) and c.paused),
                      hint("Bksp", "latest", 2.6, lambda c: _live(c) and c.paused))),
    ActionDef("presets", ("P",), "Audio", 2.4, "Krakow presets",
              "Browse FM stations, amateur repeaters and airband. Enter tunes the selected mode and carrier.",
              panel("presets"), eligible=lambda c: main(c) and c.aio, visible=lambda c: main(c) and c.aio,
              footer=(hint("P", "presets", lambda c: 17.5 if c.audio else 2.8,
                           lambda c: main(c) and c.aio and c.mode in ("PANO", "FM", "NFM", "AM")),)),
    ActionDef("mode.fm", ("4",), "Audio", 0, "FM broadcast audio",
              "Listen to 87.5-108 MHz mono FM. Requires aplay.", _mode("FM"),
              eligible=lambda c: main(c) and "FM" in c.profile.modes,
              visible=lambda c: main(c) and c.aio, active=lambda c: c.mode == "FM", launch=True),
    ActionDef("mode.nfm", ("5",), "Audio", 1, "NFM voice",
              "Listen to analog narrowband FM; requires aplay.", _mode("NFM"),
              eligible=lambda c: main(c) and "NFM" in c.profile.modes,
              visible=lambda c: main(c) and c.aio, active=lambda c: c.mode == "NFM", launch=True,
              notes="Voice tunes 29.05-1740 MHz."),
    ActionDef("mode.am", ("6",), "Audio", 2, "AM voice",
              "Listen to analog AM voice; requires aplay.", _mode("AM"),
              eligible=lambda c: main(c) and "AM" in c.profile.modes,
              visible=lambda c: main(c) and c.aio, active=lambda c: c.mode == "AM", launch=True,
              notes="Voice tunes 29.05-1740 MHz."),
    ActionDef("mode.usb", ("8",), "Audio", 2.1, "USB voice",
              "Listen to upper sideband, 300-2700 Hz above the dial frequency; requires aplay.",
              _mode("USB"), eligible=lambda c: main(c) and "USB" in c.profile.modes,
              visible=lambda c: main(c) and c.aio, active=lambda c: c.mode == "USB", launch=True,
              notes="Tunes 0.35-1740 MHz, except 28.8 up to 29.05 MHz. The 250 kHz LO offset stays on one HF path."),
    ActionDef("mode.lsb", ("9",), "Audio", 2.2, "LSB voice",
              "Listen to lower sideband, 300-2700 Hz below the dial frequency; requires aplay.",
              _mode("LSB"), eligible=lambda c: main(c) and "LSB" in c.profile.modes,
              visible=lambda c: main(c) and c.aio, active=lambda c: c.mode == "LSB", launch=True,
              notes="Tunes 0.35-1740 MHz, except 28.8 up to 29.05 MHz. The 250 kHz LO offset stays on one HF path."),
    ActionDef("mode.cw", ("0",), "Audio", 2.3, "CW",
              "Listen to CW with the dial carrier as a 700 Hz tone in a 500 Hz filter; requires aplay.",
              _mode("CW"), eligible=lambda c: main(c) and "CW" in c.profile.modes,
              visible=lambda c: main(c) and c.aio, active=lambda c: c.mode == "CW", launch=True,
              notes="Tunes 0.35-1740 MHz, except 28.8 up to 29.05 MHz. The 250 kHz LO offset stays on one HF path."),
    ActionDef("audio.volume_down", ("-",), "Audio", 3, "Volume down",
              "Lower audio playback volume by ten percent.", post("fm_volume", -0.1),
              eligible=_normal_audio, visible=lambda c: main(c) and c.audio,
              footer=(hint("-/+", "vol", lambda c: 12 if c.owner == "airband" else 1 if c.mode == "FM" else 0, _audio),),
              button="Vol -"),
    ActionDef("audio.volume_up", ("+", "="), "Audio", 4, "Volume up",
              "Raise audio playback volume by ten percent.", post("fm_volume", 0.1),
              eligible=_normal_audio, visible=lambda c: main(c) and c.audio,
              button="Vol +"),
    ActionDef("audio.mute", ("m",), "Audio", 5, lambda c: "Unmute audio" if c.muted else "Mute audio",
              "Mute or unmute audio playback.", post("fm_mute"), eligible=_normal_audio,
              visible=lambda c: main(c) and c.audio, active=lambda c: c.muted,
              footer=(hint("m", lambda c: "unmute" if c.muted else "mute", lambda c: 13 if c.owner == "airband" else 2, _audio),),
              button=lambda c, key, wide, variant: "Unmute" if c.muted else "Mute", button_active=lambda c, key: c.muted, pointer=pointer_toggle("fm_mute", "muted")),
    ActionDef("audio.record", ("C",), "Audio", 6, lambda c: "Stop audio recording" if c.recording else "Record audio",
              "Write the audio to captures/*.wav; voice modes skip closed squelch.", post("audio_record"),
              eligible=lambda c: _audio(c) and c.mode != "TETRA",
              visible=lambda c: main(c) and c.mode in _LISTENING, active=lambda c: c.recording,
              footer=(hint("C", lambda c: "stop rec" if c.recording else "rec", lambda c: 14 if c.owner == "airband" else 3,
                           lambda c: _audio(c) and c.mode != "TETRA"),),
              button=lambda c, key, wide, variant: "Stop rec" if c.recording else "Record", button_active=lambda c, key: c.recording, pointer=pointer_toggle("audio_record", "recording")),
    ActionDef("fm.seek_previous", ("j",), "Audio", 7, "Seek previous station",
              "Search downward for an FM broadcast candidate.", _seek,
              eligible=lambda c: main(c) and "FM" in c.profile.modes,
              visible=lambda c: main(c) and c.mode == "FM",
              footer=(hint("j/k", "seek", 0, lambda c: main(c) and c.mode == "FM"),)),
    ActionDef("fm.seek_next", ("k",), "Audio", 8, "Seek next station",
              "Search upward for an FM broadcast candidate.", _seek,
              eligible=lambda c: main(c) and "FM" in c.profile.modes,
              visible=lambda c: main(c) and c.mode == "FM"),
    ActionDef("fm.seek_stop", ("ESC",), "Audio", 9, "Stop station seek", "Stop the current FM broadcast search.",
              post("fm_seek_stop"), eligible=lambda c: main(c) and c.aio and c.mode != "ADSB",
              visible=lambda c: main(c) and c.mode == "FM",
              footer=(hint("Esc", "stop", 20, lambda c: main(c) and c.mode == "FM"),)),
    ActionDef("fm.rds", ("R",), "Audio", 10, "RDS station data",
              "Programme service, radiotext, type, clock and alternative frequencies.", panel("rds"),
              eligible=lambda c: main(c) and c.mode == "FM", visible=lambda c: main(c) and c.mode == "FM",
              footer=(hint("R", "rds", 19, lambda c: main(c) and c.mode == "FM"),)),
    ActionDef("voice.squelch_down", (",",), "Audio", 11, "Lower voice squelch",
              "Lower squelch by 1 dB; zero opens the audio.", post("voice_squelch", -1),
              eligible=lambda c: c.owner == "airband" or (main(c) and "NFM" in c.profile.modes),
              visible=lambda c: main(c) and c.mode in _VOICE,
              footer=(hint(",/.", "sql", lambda c: 15 if c.owner == "airband" else 1,
                           lambda c: c.owner == "airband" or (main(c) and c.mode in _VOICE)),),
              button="SQL -"),
    ActionDef("voice.squelch_up", (".",), "Audio", 12, "Raise voice squelch",
              "Raise squelch by 1 dB to reject weaker audio.", post("voice_squelch", 1),
              eligible=lambda c: c.owner == "airband" or (main(c) and "NFM" in c.profile.modes),
              visible=lambda c: main(c) and c.mode in _VOICE,
              button="SQL +"),
    ActionDef("voice.denoise", ("e",), "Audio", 13, lambda c: "Noise reduction off" if c.denoise else "Noise reduction on",
              "Spectral noise reduction of the voice audio. AM and NFM still track the carrier.",
              post("rf_denoise"),
              eligible=lambda c: c.owner == "airband" or (main(c) and c.mode in _VOICE),
              visible=lambda c: main(c) and c.mode in _VOICE, active=lambda c: c.denoise,
              footer=(hint("e", "nr", lambda c: 16 if c.owner == "airband" else 4,
                           lambda c: c.owner == "airband" or (main(c) and c.mode in _VOICE)),),
              button=lambda c, key, wide, variant: "NR off" if c.denoise else "NR on",
              button_active=lambda c, key: c.denoise, pointer=pointer_toggle("rf_denoise", "denoise")),
    ActionDef("mode.aircraft", ("7",), "Aircraft", 0, "Aircraft / ADS-B",
              "Receive local aircraft reports. Default 1090 MHz uses readsb.", _aircraft_mode,
              eligible=lambda c: main(c) and "ADSB" in c.profile.modes,
              visible=lambda c: main(c) and c.aio, active=lambda c: c.mode == "ADSB", launch=True,
              notes="Selecting aircraft mode again retries a stopped decoder."),
    ActionDef("aircraft.source", ("u",), "Aircraft", 5.3, "Aircraft source",
              "Hold one, scan all or mix ADS-B, VDL2, ACARS, Glider, P3I and UAT. Press i for channels.",
              panel("aircraft_source"), eligible=_aircraft, visible=_aircraft),
    ActionDef("aircraft.telemetry", ("ENTER",), "Aircraft", 1, "Aircraft telemetry",
              "Inspect the selected aircraft's received telemetry.", panel("aircraft"),
              eligible=_aircraft, visible=_aircraft,
              footer=(hint("Enter", "info", lambda c: -2 if c.map_mode and c.width < 74 else 1, _aircraft),)),
    ActionDef("aircraft.listen", ("L",), "Aircraft", 2, "Listen to airband",
              "Listen to AM. Esc resumes aircraft decoding.", panel("airband"), eligible=_aircraft, visible=_aircraft,
              footer=(hint("L", "listen", 3, _aircraft),)),
    ActionDef("aircraft.map", ("m",), "Aircraft", 3, lambda c: "Show aircraft list" if c.map_mode else "Show aircraft map",
              "Switch between the aircraft map and telemetry list.", _aircraft_map, eligible=_aircraft, visible=_aircraft,
              footer=(hint("m", lambda c: "list" if c.map_mode else "map", 6, _aircraft),)),
    ActionDef("aircraft.sort", ("s",), "Aircraft", 4, "Sort aircraft",
              lambda c: "Cycle registration, age or signal order." if c.registration_only else
              "Cycle address, age, altitude, range or signal order.", _aircraft_order, eligible=_aircraft, visible=_aircraft,
              footer=(hint("s", "sort", 8, _aircraft),)),
    ActionDef("aircraft.filter", ("f",), "Aircraft", 5, "Filter aircraft",
              lambda c: "Show all or watched registrations." if c.registration_only else
              "Cycle all, positioned, airborne, ground, watched (if saved) and military (with DB).",
              _aircraft_order, eligible=_aircraft, visible=_aircraft,
              footer=(hint("f", "filter", 9, _aircraft),)),
    ActionDef("aircraft.search", ("F",), "Aircraft", 5.1, "Find aircraft",
              "Find a callsign or address. Tab opens the watchlist.",
              panel("aircraft_search"), eligible=_aircraft, visible=_aircraft,
              notes="Search by registration, type or squawk. MIL finds military database flags.",
              footer=(hint("F", "find", 12, _aircraft),)),
    ActionDef("aircraft.history", ("H",), "Aircraft", 5.15, "Search aircraft history",
              "Find a report from the last five minutes. Enter replays the selected frame.",
              _find_recording, eligible=_aircraft, visible=_aircraft),
    ActionDef("aircraft.watch", ("*",), "Aircraft", 5.2, "Watch or unwatch aircraft",
              "Save or remove this address. The log shows live arrivals.", _aircraft_watch,
              eligible=lambda c: c.mode == "ADSB" and c.owner in ("main", "aircraft", "aircraft_search"),
              visible=_aircraft, footer=(hint("*", "watch", 13, _aircraft),),
              panel_footer=(panel_hint("*", "watch", 2, when=owners("aircraft_search")),
                            panel_hint("*", "watch", 4, 2, owners("aircraft"), surface="keybar"))),
    ActionDef("aircraft.cue_mute", ("M",), "Aircraft", 6,
              lambda c: "Unmute aircraft cues" if c.muted else "Mute aircraft cues",
              "Toggle arrival/departure callouts; shares the audio mute and volume.", _cue_mute,
              eligible=lambda c: c.mode == "ADSB" and c.owner in ("main", "aircraft"), visible=_aircraft,
              active=lambda c: c.muted,
              footer=(hint("M", lambda c: "unmute" if c.muted else "mute", 4, _aircraft),),
              panel_footer=(panel_hint("M", lambda c: "unmute" if c.muted else "mute", 1, when=owners("aircraft"), surface="keybar"),)),
    ActionDef("aircraft.stats", ("S",), "Aircraft", 7, "Session statistics",
              "Totals, peaks, altitude bands and observed coverage for this run.", panel("aircraft_stats"),
              eligible=_aircraft, visible=_aircraft, footer=(hint("S", "stats", 10, _aircraft),)),
    ActionDef("aircraft.altitude", ("A",), "Aircraft", 8,
              lambda c: "Plain aircraft colours" if c.altitude_colours else "Colour by altitude",
              "Colour aircraft by reported altitude band; emergencies stay red.", _altitude,
              eligible=_aircraft, visible=_aircraft, active=lambda c: c.altitude_colours,
              footer=(hint("A", "colours", 11, _aircraft),)),
    ActionDef("aircraft.zoom_out", ("-",), "Aircraft", 9, "Zoom out", "Show a wider aircraft map range.", _zoom,
              eligible=_aircraft, visible=lambda c: _aircraft(c) and c.map_mode,
              footer=(hint("-/+", "range", -4, lambda c: _aircraft(c) and c.map_mode and c.width < 74),)),
    ActionDef("aircraft.zoom_in", ("+", "="), "Aircraft", 10, "Zoom in", "Show a narrower aircraft map range.", _zoom,
              eligible=_aircraft, visible=lambda c: _aircraft(c) and c.map_mode),
    ActionDef("aircraft.labels", ("w",), "Aircraft", 11, lambda c: "Hide map labels" if c.labels else "Show map labels",
              "Toggle labels on the aircraft map.", _labels, eligible=_aircraft,
              visible=lambda c: _aircraft(c) and c.map_mode, active=lambda c: c.labels,
              footer=(hint("w", "labels", -3, lambda c: _aircraft(c) and c.map_mode and c.width < 74),)),
    ActionDef("aircraft.coverage", ("o",), "Aircraft", 12,
              lambda c: "Hide coverage outline" if c.coverage else "Show coverage outline",
              "Outline this session's farthest report in each bearing sector.", _coverage,
              eligible=_aircraft, visible=lambda c: _aircraft(c) and c.map_mode, active=lambda c: c.coverage),
    *(ActionDef("aircraft.replay." + identity, (key,), "Aircraft", 13 + index, label, detail,
                lambda app, key: app._seek_aircraft(key), eligible=_aircraft, visible=_aircraft,
                footer=(hint("[ ]", "rewind", 7, _aircraft),) if key == "[" else ())
      for index, (identity, key, label, detail) in enumerate((
          ("back10", "[", "Rewind 10 seconds", "Inspect retained aircraft history; reception continues."),
          ("forward10", "]", "Forward 10 seconds", "Move forward through retained aircraft history."),
          ("back60", "{", "Rewind 60 seconds", "Inspect up to five minutes of retained RAM history."),
          ("forward60", "}", "Forward 60 seconds", "Move forward through retained aircraft history."),
          ("live", "\\", "Return to live", "Leave history replay and show the latest reports.")))),
    ActionDef("aircraft.select", ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"), "Aircraft", 18,
              "Select aircraft", "Move through the aircraft list; Page keys move a screen, Home/End choose the ends.",
              _aircraft_select, eligible=_aircraft, visible=never,
              footer=(hint("Up/Dn", "select", lambda c: -1 if c.map_mode and c.width < 74 else 0, _aircraft),)),
    ActionDef("aircraft.close", ("ESC",), "Aircraft", 19, "Return to live spectrum",
              "Leave aircraft reception and return to live spectrum.", _mode("LIVE"), eligible=_aircraft, visible=never),
    # Wi-Fi: one key for each verb, the same wherever the verb exists. 5 is the
    # mode key and is named once, in the header; r scans again; S sets the
    # scope; t narrows to the highlighted row's channel and back; Enter opens
    # details; W is the list over a spectrum, never over the table itself.
    ActionDef("survey.run", ("5",), "Wi-Fi", 0,
              lambda c: "Wi-Fi live monitor" if c.profile.monitor_hop else
              "Wi-Fi networks" if c.list_view else "Run Wi-Fi survey",
              lambda c: "Show the networks and stations the monitor receiver is hearing now; it hops until held."
              if c.profile.monitor_hop else
              "Show the network table. Coming back from Bluetooth scans once; r scans again."
              if c.list_view else "Run a passive scan using the saved survey settings.", _open_wifi,
              eligible=lambda c: main(c) and "WIFI" in c.profile.modes,
              visible=lambda c: main(c) and not c.aio, active=lambda c: c.mode == "WIFI", launch=True),
    ActionDef("wifi.rescan", ("r",), "Wi-Fi", 1, "Scan again",
              "Run a passive scan with the saved scope; the table keeps the last scan until this one completes.",
              _scan, eligible=_scan_table, visible=_scan_table,
              footer=(hint("r", "rescan", 5, _scan_table),)),
    ActionDef("survey.settings", ("S",), "Wi-Fi", 2,
              lambda c: _scope_label(c) if c.workspace or c.wifi_enabled else "Wi-Fi survey settings",
              lambda c: "Wi-Fi survey is unavailable on AIO v2." if c.aio else
              "Choose the band, channel and dwell the receiver hops. One channel holds it there."
              if c.profile.monitor_hop else
              "Choose band, channel and dwell; Enter starts a scan.", panel("survey"),
              # Beside an AIO the companion's scope is set from its list (W, then
              # S): S alone is the aircraft statistics there in ADS-B.
              eligible=lambda c: _ordinary(c) and not (c.aio and c.wifi_enabled),
              visible=lambda c: main(c) and not c.aio,
              footer=(hint("S", "scope", lambda c: 5.5 if c.list_view else 5 if c.mode == "WIFI" else 6,
                           lambda c: _survey_view(c) or (_spectrum(c) and not c.aio and not c.audio)),)),
    ActionDef("wifi.select", ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"), "Wi-Fi", 3, "Select network",
              "Move through the listed networks; Page keys move a screen, Home/End choose the ends.",
              lambda app, key: app._wifi_select(key), eligible=_survey_view, visible=never,
              footer=(hint("Up/Dn", "select", 1, _survey_view),)),
    ActionDef("wifi.details", ("ENTER",), "Wi-Fi", 4, "Network, station or handshake details",
              "Open everything decoded about the highlighted row: security, standard, station capabilities, or the EAPOL messages heard.",
              lambda app, key: app._open_wifi_details(), eligible=_survey_view, visible=never,
              footer=(hint("Enter", "details", 2, _survey_view),)),
    ActionDef("wifi.hold", ("t",), "Wi-Fi", 5,
              lambda c: "Hold / hop channel" if c.profile.monitor_hop else
              "Scan all channels again" if c.survey_channel else "Scan this channel only",
              lambda c: ("Resume hopping across the listen scope." if c.survey_channel else
                         "Hold the selected channel. Press t again to resume hopping.")
              if c.profile.monitor_hop else ("Return to the full scan scope." if c.survey_channel else
                                             "Scan the selected channel. Press t again for the full scope."),
              lambda app, key: app._scan_selected_wifi(), eligible=_survey_view, visible=_survey_view,
              notes=lambda c: "The station list updates while the receiver stays on that channel."
              if c.profile.monitor_hop else "The table keeps the last scan until the new one completes.",
              footer=(hint("t", lambda c: ("resume" if c.survey_channel else "hold") if c.profile.monitor_hop else
                           "all ch" if c.survey_channel else "this ch", 3, _survey_view),)),
    ActionDef("wifi.view", ("TAB",), "Wi-Fi", 6, "Switch Wi-Fi table",
              "Networks / stations / handshakes (requires frame capture).",
              lambda app, key: app._wifi_toggle_view(), eligible=_survey_view,
              visible=lambda c: _survey_view(c) and c.profile.monitor_hop,
              footer=(hint("Tab", lambda c: {"stations": "handshakes", "handshakes": "networks"}.get(c.wifi_view, "stations"), 4,
                           lambda c: _survey_view(c) and c.profile.monitor_hop),)),
    ActionDef("ble.select", ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"), "Decoders", 5, "Select device",
              "Move through the listed Bluetooth devices; Page keys move a screen, Home/End choose the ends.",
              lambda app, key: app._bluetooth_select(key), eligible=_bluetooth_view, visible=never,
              footer=(hint("Up/Dn", "select", 1, _bluetooth_view),)),
    ActionDef("ble.details", ("ENTER",), "Decoders", 6, "Device details",
              "Open the decoded advertisement of the highlighted device.",
              lambda app, key: app._open_bluetooth_details(), eligible=_bluetooth_view, visible=never,
              footer=(hint("Enter", "details", 2, _bluetooth_view),)),
    ActionDef("ble.retry", ("r",), "Decoders", 7, "Restart Bluetooth scan",
              "Start the passive Bluetooth scan again after an error.",
              post("bluetooth_retry"), eligible=_bluetooth_view, visible=_bluetooth_view,
              footer=(hint("r", "rescan", 3, _bluetooth_view),)),
    ActionDef("survey.networks", ("W",), "Wi-Fi", 2.5, "Wi-Fi networks",
              lambda c: "Wi-Fi survey is unavailable on AIO v2." if c.aio and not c.wifi_enabled else
              "List the AC1200's networks. Enter opens a network's details." if c.wifi_enabled else
              "Inspect the last survey; Enter tunes a network.", panel("aps"),
              notes=lambda c: "In the list r scans again, S sets the scope and t scans one channel."
              if c.wifi_enabled else "",
              # A table receiver's own view is this list; it has no panel of it.
              eligible=lambda c: main(c) and not c.list_view,
              visible=_wifi_list,
              footer=(hint("W", lambda c: "wifi" if c.companion else "list", lambda c: 4 if c.mode == "WIFI" else 5,
                           lambda c: _wifi_list(c) and (c.wifi_enabled or (_spectrum(c) and not c.audio))),)),
    ActionDef("span.occupancy", ("o",), "Spectrum", 3.5, "Span occupancy",
              "Fraction of bins at or above the noise floor + 8 dB over 8 s.",
              panel("channels"), notes="Levels stay uncalibrated dBFS.", eligible=lambda c: _ordinary(c) and c.aio,
              visible=lambda c: _spectrum(c) and c.aio),
    ActionDef("channels", ("o",), "Wi-Fi", 3, "Channel occupancy",
              "Compare channel power and eight-second occupancy.", panel("channels"),
              eligible=lambda c: _ordinary(c) and not c.aio,
              visible=lambda c: _spectrum(c) and not c.aio and not c.audio,
              footer=(hint("o", "ch", lambda c: 6 if c.mode == "WIFI" else 4,
                           lambda c: _spectrum(c) and not c.aio and not c.audio),)),
    ActionDef("mode.tetra", ("T",), "Decoders", 0, "TETRA downlink",
              "Decode one TETRA downlink and play confirmed clear speech.",
              _mode("TETRA"), eligible=lambda c: main(c) and "TETRA" in c.profile.modes,
              visible=lambda c: main(c) and c.aio, active=lambda c: c.mode == "TETRA", launch=True,
              notes="T retries after a decoder or playback error."),
    ActionDef("mode.data", ("I",), "Decoders", 1, "APRS, AIS and sensors",
              "Read AX.25 packets, marine AIS or weather sensors (rtl_433).",
              _mode("DATA"), eligible=lambda c: main(c) and "DATA" in c.profile.modes,
              visible=lambda c: main(c) and c.aio, active=lambda c: c.mode == "DATA", launch=True,
              notes="Left/Right changes preset. I retries a stopped decoder."),
    ActionDef("data.preset", ("LEFT", "RIGHT", "PGUP", "PGDN", "HOME", "END"), "Decoders", 2,
              "Change data preset", "Left/Right or page keys cycle presets. Home/End go to the first/last.",
              control, eligible=lambda c: main(c) and c.mode == "DATA", visible=never,
              footer=(hint("←→", "preset", 0, lambda c: main(c) and c.mode == "DATA"),)),
    ActionDef("data.scroll", ("UP", "DOWN", "BACKSPACE"), "Decoders", 3, "Read paused reports",
              "Pause with Space. Up/Down scroll the text and Backspace returns to the newest report.",
              lambda app, key: app.scroll_data(key), eligible=lambda c: main(c) and c.mode == "DATA", visible=never,
              footer=(hint("↑↓", "read", -1, lambda c: main(c) and c.mode == "DATA" and c.paused),)),
    ActionDef("mode.ble", ("4",), "Decoders", 0,
              lambda c: "Bluetooth LE devices" if c.workspace else "BLE advertising",
              lambda c: "List advertisers heard by the card's own Bluetooth controller; a passive scan."
              if c.workspace else "Catch advertisements on channels 37, 38 and 39.", _mode("BLE"),
              eligible=lambda c: main(c) and "BLE" in c.profile.modes,
              visible=lambda c: main(c) and not c.aio, active=lambda c: c.mode == "BLE", launch=True),
    ActionDef("mode.vtx", ("6",), "Decoders", 1, "Analog VTX video",
              lambda c: "Scan the 5.8 GHz presets for line sync and watch a carrier's sampled lines; Esc restores the view."
              if c.profile.key == "mediatek" else "Open video at the cursor; Esc restores the view.", panel("vtx"),
              eligible=lambda c: main(c) and "AM" not in c.profile.modes,
              visible=lambda c: main(c) and not c.aio, active=lambda c: c.mode == "VTX", launch=True),
    ActionDef("ble.previous", ("LEFT",), "Decoders", 2, "Previous BLE channel",
              "Lock to the previous advertising channel.", control,
              eligible=lambda c: main(c) and c.mode == "BLE", visible=lambda c: main(c) and c.mode == "BLE",
              footer=(hint("←→", "chan", 0, lambda c: main(c) and c.mode == "BLE"),)),
    ActionDef("ble.next", ("RIGHT",), "Decoders", 3, "Next BLE channel",
              "Lock to the next advertising channel.", control,
              eligible=lambda c: main(c) and c.mode == "BLE", visible=lambda c: main(c) and c.mode == "BLE"),
    ActionDef("ble.page", ("UP", "DOWN"), "Decoders", 3.5, "Page through BLE devices",
              "Up and Down page by signal level. Pause to keep the order steady.",
              lambda app, key: app.page_catcher(key),
              eligible=lambda c: main(c) and c.mode == "BLE" and c.profile.key == "c5", visible=never),
    ActionDef("ble.hop", ("t",), "Decoders", 4,
              lambda c: "Stop channel hopping" if c.ble_hop else "Start channel hopping",
              "Toggle hopping across advertising channels 37-39.", control,
              eligible=lambda c: main(c) and c.mode == "BLE", visible=lambda c: main(c) and c.mode == "BLE",
              active=lambda c: c.ble_hop,
              footer=(hint("t", lambda c: "hold" if c.ble_hop else "hop", 1, lambda c: main(c) and c.mode == "BLE"),)),
    ActionDef("frequency", ("f",), "Receiver", 0, "Enter frequency",
              "Type a frequency in MHz; Enter tunes, Esc cancels.", tune_entry,
              eligible=lambda c: c.owner in ("vtx", "airband") or _ordinary(c), visible=_tunable,
              # Full decoder diagnostics can leave no extra row for tuning.
              # Keep direct entry ahead of the longer step hint in TETRA.
              footer=(hint("f", lambda c: "tune" if c.owner == "vtx" else "MHz",
                           lambda c: 5 if c.owner == "vtx" else 11 if c.owner == "airband" else
                           15.5 if c.mode == "TETRA" else 17 if c.audio else 1,
                           lambda c: c.owner in ("vtx", "airband") or _tunable(c)),),
              button=lambda c, key, wide, variant: "Tune MHz" if wide else "Tune", button_active=lambda c, key: not c.scan and not c.saved, panel_footer=(panel_hint("f", "tune", 6, 3, owners("vtx")), panel_hint("f", "tune MHz", 2, when=owners("airband"), surface="empty"),)),
    ActionDef("gain.down", ("g",), "Receiver", 1, "Gain down", "Lower receiver gain by one step.",
              control, eligible=_receiver,
              footer=(hint("g/G", "gain", 30, _receiver),),
              panel_footer=(panel_hint("g/G", "gain", 7, 5, lambda c: c.owner == "vtx" and c.width >= 80),)),
    ActionDef("gain.up", ("G",), "Receiver", 2, "Gain up", "Raise receiver gain by one step.", control, eligible=_receiver),
    ActionDef("gain.auto", ("a",), "Receiver", 3,
              lambda c: "Default BLE gain" if c.mode == "BLE" else "Automatic gain",
              lambda c: "Hold a fixed gain while catching. Restore AGC after the catch." if c.mode == "BLE" else
              "Tuner gain is bypassed in HF direct sampling. The selection returns with the tuner."
              if _filter_bypass(c) else
              "On AIO, hog steps the tuner gain on continuous streams. Snapshots use hardware AGC."
              if c.aio else "Enable the receiver's automatic gain control.", post("gain", None),
              eligible=_receiver, active=lambda c: c.gain is None,
              footer=(hint("a", lambda c: "auto" if c.aio else "default" if c.mode == "BLE" else "agc", 31, _receiver),)),
    ActionDef("bandwidth", ("b",), "Receiver", 4, _if_filter_label, _if_filter_detail, control,
              eligible=lambda c: main(c) and (not c.aio or c.mode in ("LIVE", "ADSB", *_LISTENING)),
              visible=lambda c: main(c) and ((not c.aio and c.mode in ("PANO", "LIVE", "WIFI"))
                                             or (c.aio and c.mode in ("LIVE", *_LISTENING))),
              # Keep the AIO LIVE filter beside gain at 80 columns. The bar
              # stops at the first hint that does not fit.
              footer=(hint("b", "bw", lambda c: 30.5 if c.aio and c.mode == "LIVE" else 32,
                           lambda c: (_spectrum(c) and not c.aio and not c.audio)
                           or (c.aio and c.mode in ("LIVE", *_LISTENING))),)),
    ActionDef("sample_rate", ("r",), "Receiver", 5, "Sample rate",
              lambda c: "The selected aircraft decoder sets the sample rate." if c.mode == "ADSB" else
              "Cycle the live spectrum sample rate.", control,
              visible=lambda c: main(c) and c.mode == "LIVE",
              footer=(hint("r", "rate", 33, lambda c: main(c) and c.mode == "LIVE"),)),
    ActionDef("snapshot.lane", ("L",), "Receiver", 5.5, "Switch I/Q lane",
              "Switch between lane 0 and 1 for LIVE and panorama. Clears traces and trigger.",
              post("snapshot_lane"), eligible=_spectrum, visible=_spectrum,
              footer=(hint("L", "lane", 33, _spectrum),)),
    ActionDef("fft_size", ("n",), "Receiver", 6, "FFT size",
              lambda c: "Ignored during aircraft reception." if c.mode == "ADSB" else
              "Cycle the live spectrum FFT size.", control,
              visible=lambda c: main(c) and c.mode == "LIVE" and not (c.profile.continuous and c.continuous),
              footer=(hint("n", "fft", 34, lambda c: main(c) and c.mode == "LIVE" and (c.aio or not c.continuous)),)),
    ActionDef("averages", ("v",), "Receiver", 7, "Spectrum averages",
              lambda c: "Ignored during aircraft reception." if c.mode == "ADSB" else
              "Cycle the number of spectra averaged per result.", control,
              visible=lambda c: main(c) and c.mode == "LIVE" and not (c.profile.continuous and c.continuous),
              footer=(hint("v", "avg", 35, lambda c: main(c) and c.mode == "LIVE" and (c.aio or not c.continuous)),)),
    ActionDef("continuous", ("t",), "Receiver", 8,
              lambda c: "Use snapshot acquisition" if c.continuous else "Use continuous acquisition",
              lambda c: "Ignored during aircraft reception." if c.mode == "ADSB" else
              "Continuous acquisition needs C5; AIO v2 uses snapshots." if not c.profile.continuous else
              "Switch between snapshot and continuous live spectrum acquisition.", control,
              eligible=lambda c: main(c) and c.mode != "BLE",
              visible=lambda c: main(c) and c.mode == "LIVE" and c.profile.continuous, active=lambda c: c.continuous,
              footer=(hint("t", "cont", 36, lambda c: main(c) and c.mode == "LIVE" and not c.aio),)),
    ActionDef("radio", ("i",), "Receiver", 9, "Radio diagnostics",
              lambda c: "Read interface, driver and scan diagnostics." if c.profile.key == "ac1200" else
              "Read receiver and AC1200 status; receiver queries briefly stop streams." if c.wifi_enabled else
              "Read receiver status; opening this briefly stops streams.", panel("radio"),
              footer=(hint("i", "radio", 6, lambda c: main(c) and c.profile.key == "ac1200"),)),
    ActionDef("receiver.next", ("F3",), "Receiver", 10, "Next receiver",
              "Switch receiver and restore its mode, frequency and gain; the current stream stops first.",
              _receiver_next, eligible=lambda c: main(c) and c.routed,
              visible=lambda c: main(c) and c.routed,
              # A table has no frequency entry to leave by, so its hint comes
              # before the ones an 80-column footer has to drop.
              footer=(hint("F3", "receiver", lambda c: 3.5 if c.list_view else 7, lambda c: main(c) and c.routed),)),
    ActionDef("tune.step", ("LEFT", "RIGHT"), "Receiver", 10, "Tune frequency",
              lambda c: "The aircraft receiver stays at " + c.aircraft_radio.tuning + "." if c.mode == "ADSB" else
              "Step the cursor or centre by " + ("1 kHz." if c.mode in _SIDEBAND else
                          "100 kHz." if c.mode == "FM" else "6.25 kHz."
                          if c.mode in ("NFM", "AM", "TETRA") else "10 kHz." if c.aio else
                          "5 MHz." if c.profile.key == "mediatek" else "1 MHz."),
              control, eligible=lambda c: main(c) and c.mode not in ("BLE", "DATA"), visible=never,
              footer=(hint("←→", _tuning_label, lambda c: 16 if c.audio else 0,
                           lambda c: _tunable(c) and c.mode != "DATA"),)),
    ActionDef("tune.page", ("PGUP", "PGDN", "HOME", "END"), "Receiver", 11, "Tune page / band edges",
              lambda c: "Page keys step 100 kHz and skip 28.8 up to 29.05 MHz; Home/End choose 0.35 / 1740 MHz." if c.mode in _SIDEBAND else
              "Page keys step 1 MHz; Home/End choose 29.05 / 1740 MHz." if c.mode in ("NFM", "AM", "TETRA") else
              "Page keys step 1 MHz. Home/End choose 87.5 / 108 MHz." if c.mode == "FM" else
              "Page keys step 20 MHz; Home/End choose panorama band or receiver-window edges.",
              control, eligible=lambda c: _ordinary(c) and c.mode != "DATA", visible=never),
    ActionDef("display.style", ("V",), "Display", 0,
              lambda c: "Show flat spectrum" if c.spectrum_style == "isometric" else "Show isometric history",
              "Switch flat spectrum/waterfall and isometric history.", _style, visible=_spectrum,
              footer=(hint("V", lambda c: "flat" if c.spectrum_style == "isometric" else "iso",
                           lambda c: 40 if c.audio else 2.7, _display),),
              notes="Changing the spectrum style keeps the receiver mode."),
    ActionDef("display.peak", ("p",), "Display", 1, lambda c: "Disable peak hold" if c.peak_hold else "Enable peak hold",
              "Toggle the peak trace for the displayed spectrum.", control, visible=_spectrum, active=lambda c: c.peak_hold,
              footer=(hint("p", lambda c: "hold" if c.width < 90 else "max hold",
                           lambda c: 41 if c.audio else 2.8, _display),)),
    ActionDef("display.labels", ("w",), "Display", 2, lambda c: "Hide labels" if c.labels else "Show labels",
              "Toggle carrier candidates and surveyed network labels.", _labels, eligible=_ordinary,
              visible=_spectrum, active=lambda c: c.labels, footer=(hint("w", "labels", 42, _display),)),
    ActionDef("display.auto_range", ("z",), "Display", 3, "Automatic dB range",
              "Fit the displayed level range to the received spectrum.", _auto_range, visible=_spectrum,
              footer=(hint("z", "auto", 43, _display),)),
    ActionDef("display.delta", ("d",), "Display", 4, "Delta marker at cursor",
              "Reference the cursor; the readout then shows offset and level difference.", _delta,
              eligible=_spectrum, visible=_spectrum, footer=(hint("d", "delta", 44, _display),),
              notes="Setting the marker again at its current reference clears it."),
    ActionDef("display.delta_clear", ("D",), "Display", 5, "Clear delta marker",
              "Remove the delta reference from the spectrum.", _delta, eligible=_spectrum, visible=_spectrum),
    *(ActionDef("display." + identity, (key,), "Display", 6 + index, label, detail,
                _range, eligible=_ordinary, visible=_spectrum)
      for index, (identity, key, label, detail) in enumerate((
          ("floor_down", "[", "Lower dB floor", "Lower the display floor by 5 dB; disable auto range."),
          ("floor_up", "]", "Raise dB floor", "Raise the display floor by 5 dB; disable auto range."),
          ("ceiling_down", "{", "Lower dB ceiling", "Lower the display ceiling by 5 dB; disable auto range."),
          ("ceiling_up", "}", "Raise dB ceiling", "Raise the display ceiling by 5 dB; disable auto range.")))),
    ActionDef("display.clear", ("x",), "Display", 10, "Clear spectrum history",
              "Clear peak traces and the waterfall.", _clear, visible=_spectrum,
              footer=(hint("x", "clr", 45, _display),)),
    ActionDef("pause", ("SPACE",), "Session", 0, lambda c: "Resume reception" if c.paused else "Pause reception",
              lambda c: "Pause/resume the returning view; the survey still finishes." if c.mode == "WIFI" else
              "Pause or resume receiver acquisition.", _pause, eligible=_receiver, active=lambda c: c.paused,
              footer=(hint("Space", lambda c: "resume" if c.paused else "pause",
                           lambda c: -2 if (_live(c) or c.mode == "DATA") and c.paused else 5 if c.owner == "airband" or c.mode == "ADSB" else
                           2 if c.owner == "vtx" or c.mode == "BLE" or not c.audio else 15, _receiver),),
              button=lambda c, key, wide, variant: "Resume" if c.paused else "Pause", button_active=lambda c, key: c.paused, pointer=pointer_toggle("paused", "paused"), panel_footer=(panel_hint("Space", lambda c: "resume" if c.paused else "pause", 2, 0, owners("vtx")),)),
    ActionDef("capture", ("c",), "Session", 1, "Capture I/Q",
              "Review then save one I/Q snapshot (SigMF); briefly stops streams.", panel("capture"),
              footer=(hint("c", "cap", 50, lambda c: main(c) and c.mode not in ("BLE", "VTX")),)),
    ActionDef("log", ("l",), "Session", 2, "Event log", "Inspect recent receiver events and errors.", panel("log"),
              footer=(hint("l", "log", 51, lambda c: main(c) and c.mode != "VTX"),)),
    ActionDef("help", ("h", "?", "F1"), "Session", 7, "Keyboard help",
              "Read shortcuts and measurement limitations.", panel("help"), eligible=contextual_help,
              panel_footer=(panel_hint("h", "Help", 0, when=contextual_help, surface="header"),)),
    ActionDef("quit", ("q",), "Session", 8, "Quit", "Close the application and release the receiver.", _quit,
              panel_footer=(panel_hint("q", "Quit", 1, when=main, surface="header"),)),
    ActionDef("elrs", ("F8",), "Session", 6, "ELRS drone setup",
              "Open Air65 II bench setup and telemetry for a CRSF module bridge or Pocket USB trainer.", panel("elrs")),
    ActionDef("mesh", ("F6",), "Session", 5, "Meshtastic messages",
              "Read and send mesh text or configure the LoRa node.", panel("mesh")),
    ActionDef("sarge", ("O",), "Session", 6.5, "Sgt. Warhog pet",
              "Visit Sarge, feed the pig, draw a new name or toggle visits.", panel("sarge")),
    ActionDef("about", ("F4",), "Session", 3, "About SPECTRUMHOG",
              "Show the logo, the version, the session's receivers and the licence.", panel("about")),
    ActionDef("badge", ("F5",), "Session", 4, "Badger 2040 W badge",
              "Show the e-paper badge's link, battery and settings; start or stop the link.", panel("badge")),
    *GLOBAL_ACTIONS,
    ActionDef("menu", ("/", "F2"), "Navigation", 0, "Feature menu",
              "Browse grouped controls for the active receiver.", panel("features"), visible=never),
    ActionDef("mode.next", ("TAB",), "Navigation", 1, "Next mode",
              "Cycle panorama, live spectrum and BLE when supported.", _cycle_mode, visible=never),
    ActionDef("aircraft.unavailable", ("7",), "Aircraft", 20, "Aircraft unavailable",
              "Aircraft reception needs AIO v2 RTL-SDR.",
              lambda app, key: app.say("Aircraft reception needs AIO v2 RTL-SDR"),
              eligible=lambda c: main(c) and "ADSB" not in c.profile.modes, visible=never),
)


STREAM_ACTIONS = (
    ActionDef("vtx.scan", ("s",), "Decoders", 0, "Scan / stop video", "Scan 5.8 GHz presets, or stop the scan.",
              post("vtx_scan"), eligible=owners("vtx"), visible=never,
              footer=(hint("s", "scan/stop", 0, owners("vtx")),),
              panel_footer=(panel_hint("s", lambda c: "scan/stop" if c.width >= 80 else "scan", 0, 0, owners("vtx")),)),
    ActionDef("vtx.next", ("n",), "Decoders", 1, "Find next video", "Seek the next video preset.",
              post("vtx_seek"), eligible=owners("vtx"), visible=never,
              footer=(hint("n", "next", 1, owners("vtx")),),
              panel_footer=(panel_hint("n", "next", 1, 1, owners("vtx")),)),
    ActionDef("vtx.channel", ("LEFT", "RIGHT"), "Decoders", 2, "Video channel", "Choose the previous or next video channel.",
              lambda app, key: app.engine.post("vtx_channel", -1 if key == "LEFT" else 1),
              eligible=owners("vtx"), visible=never, footer=(hint("←→", "channel", 3, owners("vtx")),),
              panel_footer=(panel_hint("←→", lambda c: "channel" if c.width >= 80 else "ch", 4, 2, owners("vtx")),)),
    ActionDef("vtx.frequency", ("UP", "DOWN"), "Decoders", 3, "Video frequency", "Step video frequency up/down by 1 MHz.",
              lambda app, key: app.engine.post("vtx_step", 1 if key == "UP" else -1),
              eligible=owners("vtx"), visible=never, footer=(hint("↑↓", "MHz", 4, owners("vtx")),),
              panel_footer=(panel_hint("↑↓", "MHz", 5, 4, owners("vtx")),)),
    ActionDef("vtx.dwell", ("d",), "Decoders", 4, "Video dwell", "Cycle video scan dwell time.",
              post("vtx_dwell"), eligible=owners("vtx"), visible=never, footer=(hint("d", "dwell", 6, owners("vtx")),),
              panel_footer=(panel_hint("d", "dwell", 3, 3, owners("vtx")),)),
    ActionDef("vtx.close", ("ESC", "q", "ENTER"), "Decoders", 5, "Close video", "Stop video and restore the previous view and cursor.",
              _close_stream, eligible=owners("vtx"), visible=never, footer=(hint("Esc", "close", 7, owners("vtx")),),
              panel_footer=(panel_hint("Esc", "close", 8, 0, owners("vtx")), panel_hint("Esc", "Back", 0, when=owners("vtx"), surface="header_navigation"),)),
    ActionDef("airband.saved", ("p",), "Aircraft", 0, "Saved channels", "Switch between saved channels and recent scan hits.",
              lambda app, key: app._set_airband_saved(not app._airband_saved), eligible=owners("airband"), visible=never,
              footer=(hint("p", "saved", 0, owners("airband")),),
              button=lambda c, key, wide, variant: "Hits" if c.saved else "Saved", pointer=lambda c, key, target: lambda app, key: app._set_airband_saved(not c.saved)),
    ActionDef("airband.scan", ("s",), "Aircraft", 1, "Activity scan", "Scan 118-137 MHz for channels above squelch; toggle scan off.",
              post("aircraft_scan"), eligible=owners("airband"), visible=never,
              footer=(hint("s", "scan", 1, owners("airband")),),
              button=lambda c, key, wide, variant: ("Stop activity" if wide else "Stop") if c.scan and not c.speech_scan else "Activity" if wide else "Scan", button_active=lambda c, key: c.scan and not c.speech_scan, pointer=lambda c, key, target: post("aircraft_scan", not (c.scan and not c.speech_scan)),
              panel_footer=(panel_hint("s", "activity", 0, when=owners("airband"), surface="empty"),)),
    ActionDef("airband.lockout", ("n",), "Aircraft", 2, "Lock out channel", "Skip this channel until lockouts are cleared.",
              post("aircraft_scan_skip"), eligible=owners("airband"), visible=never,
              footer=(hint("n", "lockout", 2, owners("airband")),),
              button="Lockout"),
    ActionDef("airband.next", ("N",), "Aircraft", 3, "Next channel", "Move to the next scan channel without locking out this one.",
              post("aircraft_scan_next"), eligible=owners("airband"), visible=never,
              footer=(hint("N", "next", 3, owners("airband")),),
              button="Next"),
    ActionDef("airband.speech", ("v",), "Aircraft", 4, "Speech scan", "Scan for speech; needs the optional WebRTC detector.",
              post("aircraft_speech_scan"), eligible=owners("airband"), visible=never,
              footer=(hint("v", "speech", 4, owners("airband")),),
              button=lambda c, key, wide, variant: ("Stop speech" if wide else "Stop") if c.scan and c.speech_scan else "Speech", button_active=lambda c, key: c.scan and c.speech_scan, pointer=lambda c, key, target: post("aircraft_speech_scan", not (c.scan and c.speech_scan)),
              panel_footer=(panel_hint("v", "speech", 1, when=owners("airband"), surface="empty"),)),
    ActionDef("airband.wait", ("d",), "Aircraft", 5, "Scan reply wait", "Cycle reply wait through 1, 3, 5 and 10 seconds.",
              post("aircraft_scan_delay"), eligible=owners("airband"), visible=never,
              footer=(hint("d", "wait", 6, owners("airband")),),
              button=lambda c, key, wide, variant: "Wait %gs" % c.delay,
              notes=lambda c: "Current wait: %g seconds." % c.delay),
    ActionDef("airband.close", ("ESC", "q", "L"), "Aircraft", 6, lambda c: "Return to " + c.aircraft_radio.tuning,
              "End listening and resume the selected aircraft decoder.",
              _close_stream, eligible=owners("airband"), visible=never,
              footer=(hint("Esc", lambda c: "%g" % c.aircraft_radio.mhz, 7, owners("airband")),),
              panel_footer=(panel_hint("Esc / L", lambda c: "resume " + c.aircraft_radio.tuning, 99, when=owners("airband")), panel_hint("Esc", "Back", 0, when=owners("airband"), surface="header_navigation"),)),
    *(ActionDef("airband.tune." + identity, keys, "Aircraft", 7 + index, label, detail,
                lambda app, key: app.engine.post("aircraft_comms_step", key), eligible=owners("airband"), visible=never,
                footer=(hint(shortkey, shortlabel, 8 + index, owners("airband")),) if shortkey else (),
              button=lambda c, key, wide, variant: {"LEFT": "-25kHz", "RIGHT": "+25kHz", "UP": "+8.33kHz", "DOWN": "-8.33kHz"}.get(key, key))
      for index, (identity, keys, label, detail, shortkey, shortlabel) in enumerate((
          ("channel", ("LEFT", "RIGHT"), "Tune 25 kHz", "Step airband frequency down/up by 25 kHz; wheel also tunes. Stops scanning.", "←→", "25kHz"),
          ("fine", ("UP", "DOWN"), "Tune 8.33 kHz", "Step airband frequency up/down by 8.33 kHz; stops scanning.", "↑↓", "8.33kHz"),
          ("page", ("PGUP", "PGDN"), "Tune 1 MHz", "Step airband frequency down/up by 1 MHz; stops scanning.", "Pg", "±1MHz"),
          ("edge", ("HOME", "END"), "Airband edges", "Tune to 118 / 136.975 MHz; stops scanning.", "", "")))),
    ActionDef("airband.lockouts_clear", ("r",), "Aircraft", 11, "Clear lockouts", "Allow skipped scan channels again.",
              post("aircraft_scan_clear"), eligible=owners("airband"), visible=never,
              button="Clear lockouts"),
    ActionDef("airband.reload", ("R",), "Aircraft", 12, "Reload saved channels", "Reload the channel configuration from disk.",
              lambda app, key: app._reload_airband_channels(), eligible=owners("airband"), visible=never,
              button="Reload"),
    ActionDef("airband.help", ("h", "?", "F1"), "Aircraft", 13, "Listening help", "Toggle inline listening help; Tab pages it.",
              _airband_help, eligible=owners("airband"), visible=never,
              button=lambda c, key, wide, variant: "back" if variant == "back" else "All controls" if wide and variant == "empty" else "Help"),
    ActionDef("airband.page", ("TAB",), "Aircraft", 14, "Next page", "Page through scan hits, saved channels or inline help.",
              _airband_page, eligible=owners("airband"), visible=never,
              button="Page"),
    ActionDef("airband.recall", tuple("12345678"), "Aircraft", 15, "Recall channel", "Tune the numbered channel on the displayed page.",
              _airband_recall, eligible=owners("airband"), visible=never,
              pointer=lambda c, key, target: lambda app, key: app._tune_airband(target),
              panel_footer=(panel_hint("1-8 / click", "tune", 0, when=owners("airband"), surface="recall"),)),
    ActionDef("airband.buffer", ("B",), "Aircraft", 16, "Five-minute voice buffer", "Toggle the five-minute airband audio buffer in RAM.",
              post("aircraft_buffer"), eligible=owners("airband"), visible=never,
              button=lambda c, key, wide, variant: "Buffer off" if c.buffering else "Buffer on", button_active=lambda c, key: c.buffering, pointer=pointer_toggle("aircraft_buffer", "buffering")),
    ActionDef("airband.replay", ("[", "]", "{", "}", "\\"), "Aircraft", 17, "Replay buffered voice",
              "[ / ] move -/+10 seconds; { oldest; } and \\ return to live audio.",
              lambda app, key: app.engine.post("aircraft_replay", key), eligible=owners("airband"), visible=never,
              button=lambda c, key, wide, variant: {"[": "-10s", "]": "+10s", "{": "Oldest", "\\": "Live"}[key], button_active=lambda c, key: key == "\\" and c.replay_seconds is None),
)


ENTRY_ACTIONS = (
    ActionDef("frequency.input", tuple("0123456789."), "Receiver", 0, "Frequency digits",
              "Insert MHz digits and one decimal point at the cursor. Terminals supporting bracketed paste insert one MHz value without submitting it.",
              _frequency_insert, eligible=owners("frequency"), visible=never),
    ActionDef("frequency.erase", ("BACKSPACE",), "Receiver", 1, "Erase digit",
              "Remove the character before the cursor.",
              _frequency_erase, eligible=owners("frequency"), visible=never,
              panel_footer=(panel_hint("Backspace/Del", "erase", 4, when=owners("frequency"), surface="keybar"),)),
    ActionDef("frequency.delete", ("DELETE",), "Receiver", 1, "Delete digit",
              "Remove the character after the cursor.",
              _frequency_erase, eligible=owners("frequency"), visible=never),
    ActionDef("frequency.cursor", ("LEFT", "RIGHT", "HOME", "END"), "Receiver", 1, "Move cursor",
              "Left/Right move the cursor; Home/End go to the start/end of the frequency.",
              _frequency_cursor, eligible=owners("frequency"), visible=never,
              panel_footer=(panel_hint("Left/Right", "cursor", 3, when=owners("frequency"), surface="keybar"),)),
    ActionDef("frequency.clear", ("CTRL-U",), "Receiver", 2, "Clear frequency",
              "Clear the pending frequency and validation message; keep entry open.",
              _frequency_clear, eligible=owners("frequency"), visible=never,
              panel_footer=(panel_hint("Ctrl-U", "clear", 2, when=owners("frequency"), surface="keybar"),)),
    ActionDef("frequency.accept", ("ENTER",), "Receiver", 3, "Tune frequency",
              "Validate and tune the entered MHz value in the owning workflow.",
              _frequency_accept, eligible=owners("frequency"), visible=never,
              panel_footer=(panel_hint("Enter", "tune", 0, when=owners("frequency"), surface="keybar"),)),
    ActionDef("frequency.cancel", ("ESC",), "Receiver", 4, "Cancel frequency",
              "Discard the frequency entry and return to its owning workflow.",
              _frequency_cancel, eligible=owners("frequency"), visible=never,
              panel_footer=(panel_hint("Esc", "cancel", 1, when=owners("frequency"), surface="keybar"), panel_hint("Esc", "Cancel", 0, when=owners("frequency"), surface="header_navigation"),)),
)


PANEL_SCROLL_KEYS = ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END")


def _companion_list(context):
    """The AC1200 companion's network list, opened with W over another receiver's view."""
    return context.owner == "aps" and context.wifi_enabled


def _badge_on(context):
    """The badge panel while the link runs: its settings are the running head's."""
    return context.owner == "badge" and context.badge_running


def _panel_actions():
    """Controls owned by the ordinary panel controllers."""
    ordinary = ORDINARY_PANELS
    closable = ("help", "log", "radio", "rds", "aircraft", "aircraft_stats", "details", "about", "badge")

    def menu_rows(c):
        return c.owner == "features" or c.owner == "feature_search" and c.has_selection

    def mesh_phases(*phases):
        return lambda c: c.owner == "mesh" and c.mesh_phase in phases

    return (
        ActionDef("panel.close", ("ESC", "q"), "Navigation", 0, "Close panel",
                  lambda c: "Restore the retained parent panel, or return to the main view. Help keys do not nest help."
                  if c.owner == "help" else "Return to the underlying view.", lambda app, key: app.panel.close("user"),
                  eligible=owners(*ordinary), visible=never,
              panel_footer=(
                  panel_hint("Esc", "close", 99, when=owners("help", "log", "radio", "rds", "aircraft", "aircraft_stats", "survey", "aps", "channels", "details", "about", "badge")),
                  panel_hint("Esc", lambda c: "close" if c.width >= 60 else "", 99, when=owners("elrs")),
                  panel_hint("Esc", lambda c: "close" if c.width >= 60 else "", 99, 3, owners("mesh")),
                  panel_hint("Esc", "inbox", 99, when=owners("mesh_read", "mesh_nodes")),
                  panel_hint("Esc", "nodes", 99, when=owners("mesh_node")),
                  panel_hint("Esc", "back", 99, when=owners("mesh_report")),
                  panel_hint("Esc", "cancel", 99, when=owners("capture", "trigger")),
                  panel_hint("Esc", "", 2, when=owners("signals")),
                  panel_hint("Esc", "signals", 99, when=owners("signal_info")),
               panel_hint("Esc", "Back", 0, when=owners(*ordinary), surface="header_navigation"),)),
        *(ActionDef("sarge." + name, keys, "Session", order, label, detail,
                    lambda app, key: app.sarge.press(key, time.monotonic()), eligible=owners("sarge"), visible=never)
          for order, (name, keys, label, detail) in enumerate((
              ("feed", ("f",), "Feed", "Fill chow."),
              ("play", ("p",), "Play", "Start or cancel a truffle hunt. Needs two energy. Full spirit gives free practice."),
              ("patch", ("1", "2", "3"), "Pick a patch", "Follow the snout. A find fills spirit, costs one energy and adds a truffle if the tin has room."),
              ("nap", ("n",), "Nap", "Restore all five energy points."),
              ("snack", ("s",), "Snack", "Spend a truffle for up to two chow and one energy."),
              ("ear", ("e",), "Scratch an ear", "Bring low spirit up to three. Clicking the picture does the same."),
              ("poke", ("SPACE",), "Poke", "Test the sergeant's patience."),
              ("trick", ("t",), "Show a trick", "Cycle learned tricks at 3, 10 and 25 bond."),
              ("look", ("l",), "Restyle", "Cycle all eight looks. The choice sticks."),
              ("name", ("N",), "New name", "Draw and save another pig name. Keep the same pig and bond."),
              ("visits", ("v",), "Toggle visits", "Turn surprise visits off or on. O always works from the main view."),
          ))),
        ActionDef("presets.group", ("LEFT", "RIGHT", "TAB"), "Audio", 0, "Change preset group",
                  "Left goes back. Right or Tab advances through FM, NFM and AM.",
                  lambda app, key: app.panel.change_group(-1 if key == "LEFT" else 1),
                  eligible=owners("presets"), visible=never,
                  panel_footer=(panel_hint("←→", "group", 0, when=owners("presets")),)),
        ActionDef("presets.tune", ("ENTER",), "Audio", 1, "Tune preset",
                  "Start listening on the highlighted carrier in the indicated mode.",
                  lambda app, key: app.panel.tune(), eligible=owners("presets"), visible=never,
                  panel_footer=(panel_hint("Enter", "tune", 1, when=owners("presets")),
                                panel_hint("Esc", "back", 2, when=owners("presets")))),
        ActionDef("aircraft.source.choose", ("ENTER",), "Aircraft", 0, "Apply selection",
                  "Hold the highlighted source. After editing the boxes, use the checked sources. One checked source means hold.",
                  lambda app, key: app.panel.choose(), eligible=owners("aircraft_source"), visible=never,
                  panel_footer=(panel_hint("Enter", lambda c: "hold" if c.source_pick_count == 1 else "scan",
                                           2, when=lambda c: c.owner == "aircraft_source" and c.source_pick_count),
                                panel_hint("Esc", "cancel", 3, 1, owners("aircraft_source")))),
        ActionDef("aircraft.source.dwell", ("LEFT", "RIGHT"), "Aircraft", 1, "Scan interval",
                  "Jump to the scan row, then change seconds per visit. While editing, adjust the interval in place.",
                  lambda app, key: app.panel.adjust(key), eligible=owners("aircraft_source"), visible=never,
                  panel_footer=(panel_hint("←→", "dwell", 1, when=owners("aircraft_source")),)),
        ActionDef("aircraft.source.pick", ("SPACE",), "Aircraft", 2, "Pick scan sources",
                  "Toggle the highlighted checkbox. On the scan row, select all or clear all. Esc discards edits.",
                  lambda app, key: app.panel.pick(), eligible=owners("aircraft_source"), visible=never,
                  panel_footer=(panel_hint("Space", "pick", 0, when=owners("aircraft_source")),)),
        ActionDef("aircraft.source.all", ("a",), "Aircraft", 3, "All or none",
                  "Check all sources, or clear the boxes if all are checked.",
                  lambda app, key: app.panel.pick(all_rows=True), eligible=owners("aircraft_source"), visible=never),
        ActionDef("aircraft.source.info", ("i",), "Aircraft", 4, "Source details",
                  "Inspect channels, sample rate and decoder, or review the checked sources on the scan row.",
                  lambda app, key: app.panel.info(), eligible=owners("aircraft_source"), visible=never),
        ActionDef("panel.dismiss", ("ENTER",), "Navigation", 1, "Close panel",
                  lambda c: "Restore the retained parent panel, or return to the main view."
                  if c.owner == "help" else "Return to the underlying view.", lambda app, key: app.panel.close("user"),
                  eligible=owners(*closable), visible=never),
        ActionDef("panel.scroll", PANEL_SCROLL_KEYS, "Navigation", 2, "Select / scroll",
                  lambda c: "Up/Down and Page Up/Down browse a frozen event log; Home goes to its start. End loads the latest events and resumes following."
                  if c.owner == "log" else "Browse messages with the arrows or page keys. Home follows the latest arrival."
                  if c.owner == "mesh" else "Up/Down move one row; Page Up/Down move a page; Home/End choose the first/last row.",
                  lambda app, key: app.panel.navigate(key),
                  eligible=lambda c: c.owner not in ("trigger", "sarge") and c.owner in (*ordinary, "mesh_message", "aircraft_search"), visible=never,
              panel_footer=(
                  panel_hint("Up/Down", "scroll", 0, when=owners("signal_info", "aircraft_stats", "details")),
                  panel_hint("Up/Down", "scroll", 1, 1, owners("aircraft")),
              )),
        ActionDef("trigger.level", ("UP", "DOWN", "PGUP", "PGDN", "HOME"), "Spectrum", 0,
                  "Set trigger level", "Up/Down change 1 dB, Page Up/Down change 10 dB. Home sets 3 dB above the latest peak.",
                  lambda app, key: app.panel.adjust(key), eligible=owners("trigger"), visible=never),
        ActionDef("trigger.arm", ("ENTER",), "Spectrum", 1, "Arm trigger",
                  "Resume LIVE and wait for a new spectrum to reach this level.",
                  lambda app, key: app.panel.apply(True), eligible=owners("trigger"), visible=never,
                  panel_footer=(panel_hint("Enter", "arm", 0, when=owners("trigger")),)),
        ActionDef("trigger.off", ("x",), "Spectrum", 2, "Disarm trigger",
                  "Stop waiting. A frozen trace stays paused.",
                  lambda app, key: app.panel.apply(False), eligible=owners("trigger"), visible=never,
                  panel_footer=(panel_hint("x", "off", 1, when=owners("trigger")),)),
        ActionDef("help.section", ("TAB", "SHIFT-TAB"), "Navigation", 3, "Jump between help sections",
                  "Tab jumps to the next heading. Shift-Tab goes back. Both wrap around.",
                  lambda app, key: app.panel.change_section(key), eligible=owners("help"), visible=never,
                  panel_footer=(panel_hint("Tab/Shift-Tab", lambda c: "section" if c.width >= 36 else "jump",
                                           0, when=owners("help")),)),
        ActionDef("reader.find", ("/",), "Navigation", 4, "Find text",
                  "Search this page, including wrapped lines. Enter finds the next match. Esc keeps your place.",
                  lambda app, key: app.panel.start_find(), eligible=owners("help", "log"), visible=never,
                  panel_footer=(panel_hint("/", "Find", 1, when=owners("help"), surface="header_navigation"),
                                panel_hint("/", "find", 1, when=owners("log")))),
        ActionDef("reader.back", ("ESC",), "Navigation", 0, "Return to reading",
                  "Close the search and stay at the match. In the log, End resumes following.",
                  lambda app, key: app.panel.stop_find(), eligible=owners("reader_search"), visible=never,
                  panel_footer=(panel_hint("Esc", "Back", 0, when=owners("reader_search"), surface="header_navigation"),
                                panel_hint("Esc", "back", 2, when=owners("reader_search")))),
        ActionDef("reader.next", ("ENTER", "TAB", "DOWN", "SHIFT-TAB", "UP"), "Navigation", 1, "Move between matches",
                  "Enter, Tab or Down advances. Shift-Tab or Up goes back. Both directions wrap.",
                  lambda app, key: app.panel.step_find(-1 if key in ("SHIFT-TAB", "UP") else 1),
                  eligible=owners("reader_search"), visible=never,
                  panel_footer=(panel_hint("↑↓", "match", 0, when=owners("reader_search")),
                                panel_hint("Enter", "next", 1, when=owners("reader_search")))),
        ActionDef("mesh.tab", ("TAB",), "Navigation", 0, "Switch inbox and link details",
                  "View the TCP endpoint, node status and active channels. Tab returns to the inbox.",
                  lambda app, key: app.panel.switch_tab(), eligible=owners("mesh"), visible=never,
                  panel_footer=(panel_hint("Tab", lambda c: "inbox" if c.mesh_link_details else "link", 4,
                                           when=owners("mesh")),)),
        ActionDef("mesh.read", ("ENTER",), "Session", 0, "Read selected message",
                  "Open the full message and its addressing details.", lambda app, key: app.panel.read(),
                  eligible=lambda c: c.owner == "mesh" and c.has_selection, visible=never,
                  panel_footer=(panel_hint("Enter", "read", 0, when=lambda c: c.owner == "mesh" and c.has_selection),)),
        ActionDef("mesh.nodes", ("n",), "Session", 0, "Browse mesh nodes",
                  "Show discovered nodes, their last-heard times and online status.",
                  lambda app, key: app.panel.nodes(), eligible=owners("mesh"), visible=never,
                  panel_footer=(panel_hint("n", "nodes", 2, when=lambda c: c.owner == "mesh" and not c.mesh_link_details
                                           and c.mesh_phase == "connected"),)),
        ActionDef("mesh.node_detail", ("ENTER",), "Session", 0, "Inspect node",
                  "Read the selected node's reported telemetry and link data.", lambda app, key: app.panel.inspect(),
                  eligible=lambda c: c.owner == "mesh_nodes" and c.has_selection, visible=never,
                  panel_footer=(panel_hint("Enter", "details", 0, when=lambda c: c.owner == "mesh_nodes" and c.has_selection),)),
        ActionDef("mesh.node_message", ("m",), "Session", 0, "Message node",
                  "Open a direct message addressed to this node.", lambda app, key: app.panel.compose(),
                  eligible=lambda c: c.owner == "mesh_node" and c.mesh_reply_available, visible=never,
                  panel_footer=(panel_hint("m", "write", 0, when=lambda c: c.owner == "mesh_node" and c.mesh_reply_available),)),
        ActionDef("mesh.telemetry", ("t",), "Session", 0, "Choose telemetry report",
                  "Select a telemetry report to request from this node.", lambda app, key: app.panel.choose_report(),
                  eligible=lambda c: c.owner == "mesh_node" and c.mesh_reply_available, visible=never,
                  panel_footer=(panel_hint("t", "telemetry", 1, when=lambda c: c.owner == "mesh_node" and c.mesh_reply_available),)),
        ActionDef("mesh.request", ("ENTER",), "Session", 0, "Request telemetry",
                  "Ask this peer for the selected report. Its reply appears in node details.",
                  lambda app, key: app.panel.submit(), eligible=owners("mesh_report"), visible=never,
                  panel_footer=(panel_hint("Enter", "request", 0, when=owners("mesh_report")),)),
        ActionDef("mesh.reply", ("m",), "Session", 0, "Reply to message",
                  "Open a draft addressed to the same channel or direct-message peer.", lambda app, key: app.panel.reply(),
                  eligible=lambda c: c.owner == "mesh_read" and c.mesh_reply_available, visible=never,
                  panel_footer=(panel_hint("m", "reply", 0, when=lambda c: c.owner == "mesh_read" and c.mesh_reply_available),)),
        ActionDef("mesh.connect", ("c",), "Session", 0, "Connect to the mesh node",
                  "Connect to the configured TCP endpoint and read the local node.",
                  lambda app, key: app.mesh.connect(), eligible=owners("mesh"), visible=never,
                  panel_footer=(panel_hint("c", "connect", 0, when=mesh_phases("disconnected")),)),
        ActionDef("mesh.disconnect", ("d",), "Session", 1, "Disconnect the mesh node",
                  "Release the TCP connection and keep this session's messages.",
                  lambda app, key: app.mesh.disconnect(), eligible=owners("mesh"), visible=never,
                  panel_footer=(panel_hint("d", "stop", 3, 2, mesh_phases("connecting", "connected", "busy")),)),
        ActionDef("mesh.compose", ("m",), "Session", 2, "Write a mesh message",
                  "Compose a channel broadcast or a direct message to a node ID.",
                  lambda app, key: app.panel.edit(key), eligible=owners("mesh"), visible=never,
                  panel_footer=(panel_hint("m", "write", 1, when=lambda c: c.owner == "mesh" and c.mesh_phase == "connected"
                                           and (not c.mesh_link_details or c.width >= 60)),)),
        ActionDef("mesh.settings", ("r",), "Session", 3, "LoRa radio settings",
                  "Review or edit the connected node's region, modem preset, hop limit, transmit switch and power.",
                  lambda app, key: app.panel.edit(key), eligible=owners("mesh"), visible=never,
                  panel_footer=(panel_hint("r", "LoRa", 2, 1, mesh_phases("connected")),)),
        ActionDef("mesh.cancel", ("ESC",), "Navigation", 0, "Discard edits",
                  "Return to messages.", lambda app, key: app.panel.close("user"),
                  eligible=owners("mesh_message", "mesh_radio"), visible=never,
                  panel_footer=(panel_hint("Esc", "cancel", 3, when=owners("mesh_message", "mesh_radio")),
                                panel_hint("Esc", "Back", 0, when=owners("mesh_message", "mesh_radio"),
                                           surface="header_navigation"),)),
        ActionDef("mesh.help", ("F1",), "Navigation", 1, "Message help",
                  "Show message controls and keep the current draft.", panel("help"),
                  eligible=owners("mesh_message"), visible=never,
                  panel_footer=(panel_hint("F1", "Help", 0, when=owners("mesh_message"), surface="header"),)),
        ActionDef("mesh.recipient", ("TAB",), "Session", 0, "Switch message field",
                  "Switch between the text and recipient. Use #0 to #7 for an active channel or !1234abcd for a node.",
                  lambda app, key: app.panel.change_field(), eligible=owners("mesh_message"), visible=never,
                  panel_footer=(panel_hint("Tab", lambda c: "to" if c.mesh_field == "message" else "text",
                                           0, when=owners("mesh_message")),)),
        ActionDef("mesh.cursor", ("LEFT", "RIGHT"), "Navigation", 2, "Move text cursor",
                  "Move one character within the active field. Typing and pasting insert at the cursor.",
                  lambda app, key: app.panel.move_cursor(key), eligible=owners("mesh_message"), visible=never,
                  panel_footer=(panel_hint("←→", "cursor", 2, 1, owners("mesh_message")),)),
        ActionDef("mesh.erase", ("BACKSPACE", "DELETE", "CTRL-U"), "Session", 1, "Erase text",
                  "Backspace removes the character before the cursor. Delete removes the next one. Ctrl-U clears the field.",
                  lambda app, key: app.panel.erase(key), eligible=owners("mesh_message"), visible=never),
        ActionDef("mesh.send", ("ENTER",), "Session", 1, "Send mesh text",
                  "In the recipient field, accept the address. In the text field, submit the message to the node.",
                  lambda app, key: app.panel.submit(), eligible=owners("mesh_message"), visible=never,
                  panel_footer=(panel_hint("Enter", lambda c: "send" if c.mesh_field == "message" else "set",
                                           1, when=owners("mesh_message")),)),
        ActionDef("mesh.field", PANEL_SCROLL_KEYS, "Session", 0, "Select LoRa setting",
                  "Select the radio setting to edit.", lambda app, key: app.panel.navigate(key),
                  eligible=owners("mesh_radio"), visible=never,
                  panel_footer=(panel_hint("↑↓", "field", 0, when=owners("mesh_radio")),)),
        ActionDef("mesh.change", ("LEFT", "RIGHT"), "Session", 1, "Change LoRa value",
                  "Stage the previous or next value for the selected setting.", lambda app, key: app.panel.change(key),
                  eligible=owners("mesh_radio"), visible=never,
                  panel_footer=(panel_hint("←→", "edit", 1, when=owners("mesh_radio")),)),
        ActionDef("mesh.save", ("ENTER",), "Session", 2, "Save LoRa settings",
                  "Write the edited settings to the local node. Reconnect to check the values after a restart.",
                  lambda app, key: app.panel.submit(), eligible=owners("mesh_radio"), visible=never,
                  panel_footer=(panel_hint("Enter", "save", 2, when=owners("mesh_radio")),)),
        ActionDef("elrs.connect", ("c",), "Session", 0,
                  lambda c: "Connect Pocket USB trainer" if c.elrs_transport == "pocket-usb" else "Connect ELRS bridge",
                  lambda c: "Props off; verify trainer mapping and physical ARM ownership. Open Pocket USB and request fixed minimum-throttle bench channels."
                  if c.elrs_transport == "pocket-usb" else
                  "Props off; verify AETR and AUX1 ARM-high. Open the configured bridge and send fixed minimum-throttle bench channels.",
                  lambda app, key: app.panel.connect(), eligible=owners("elrs"), visible=never,
                  panel_footer=(panel_hint("c", "connect", 1, when=owners("elrs")),)),
        ActionDef("elrs.disconnect", ("d",), "Session", 1, "Disconnect ELRS transport",
                  "Stop outgoing channels and close the serial port; this sends no landing command.",
                  lambda app, key: app.panel.disconnect(), eligible=owners("elrs"), visible=never,
                  panel_footer=(panel_hint("d", lambda c: "disconnect" if c.width >= 60 else "stop", 2, when=owners("elrs")),)),
        ActionDef("elrs.bind", ("b",), "Session", 2, "Request ELRS binding",
                  "Put the receiver in bind mode, then request binding from the responding TX; this does not confirm pairing.",
                  lambda app, key: app.panel.bind(), eligible=owners("elrs"), visible=never,
                  panel_footer=(panel_hint("b", "bind", 3, when=owners("elrs")),)),
        ActionDef("badge.link", ("b",), "Session", 0, "Start / stop the badge link",
                  "Start serving the badge: hog listens for it and puts its own Wi-Fi network on the air when a "
                  "radio is free. Stopping ends both and gives the radio back.",
                  lambda app, key: app.panel.toggle(), eligible=owners("badge"), visible=never,
                  panel_footer=(panel_hint("b", lambda c: "stop" if c.badge_running else "start", 4, 0,
                                           owners("badge")),)),
        ActionDef("badge.interval", ("p",), "Session", 1, "Picture interval",
                  "Send the badge a picture every 1, 2, 5, 15 or 60 seconds. A button is answered at once "
                  "whatever the interval.",
                  lambda app, key: app.panel.change("next_interval"), eligible=_badge_on, visible=never,
                  panel_footer=(panel_hint("p", "interval", 0, 2, _badge_on),)),
        ActionDef("badge.sleep", ("s",), "Session", 2, "Sleep between pictures",
                  "Let the badge switch off between pictures for 1, 5, 15 or 60 minutes, or keep it connected. "
                  "The badge keeps this setting itself.",
                  lambda app, key: app.panel.change("next_sleep"), eligible=_badge_on, visible=never,
                  panel_footer=(panel_hint("s", "sleep", 1, 1, _badge_on),)),
        ActionDef("badge.white", ("w",), "Session", 3, "White background",
                  "Draw the badge's pictures black on white, or white on black as the terminal is.",
                  lambda app, key: app.panel.change("toggle_white"), eligible=_badge_on, visible=never,
                  panel_footer=(panel_hint("w", "white", 2, 3, _badge_on),)),
        ActionDef("badge.refresh", ("r",), "Session", 4, "Redraw the badge's display",
                  "Clear the e-paper's ghosts with one slow, clean redraw.",
                  lambda app, key: app.panel.change("refresh"), eligible=_badge_on, visible=never,
                  panel_footer=(panel_hint("r", "redraw", 3, 4, _badge_on),)),
        ActionDef("menu.close", ("ESC", "q", "/", "F2"), "Navigation", 0, "Close feature menu",
                  "Return to the view without running the selected action.",
                  lambda app, key: app.panel.close("user"), eligible=owners("features"), visible=never,
              panel_footer=(panel_hint("Esc", "close", 99, when=owners("features")), panel_hint("Esc", "Back", 0, when=owners("features"), surface="header_navigation"),)),
        ActionDef("menu.group", ("LEFT", "RIGHT", "TAB", "SHIFT-TAB"), "Navigation", 1, "Change workflow",
                  "Left and Shift-Tab choose the previous workflow; Right and Tab choose the next.",
                  lambda app, key: app.panel.change_group(key), eligible=owners("features"), visible=never,
              panel_footer=(
                  panel_hint("Left/Right or Tab:", "group", 0, when=lambda c: c.owner == "features" and c.width >= 60, surface="navigation"),
                  panel_hint("←→/Tab", "group", 0, when=lambda c: c.owner == "features" and c.width < 60, surface="navigation"),)),
        ActionDef("menu.find", ("F7",), "Navigation", 4, "Find an action",
                  "Search the current receiver's menu by name, group, shortcut or description.",
                  panel("feature_search"), eligible=owners("main", "features"), visible=never,
                  panel_footer=(panel_hint("F7", "Find", 0, when=owners("main", "features"), surface="find"),)),
        ActionDef("menu.back", ("ESC", "F7"), "Navigation", 0, "Cancel search",
                  "Return to the menu or main view without running an action.",
                  lambda app, key: app.panel.close("user"), eligible=owners("feature_search"), visible=never,
                  panel_footer=(panel_hint("Esc", "back", 99, when=owners("feature_search")),
                                panel_hint("Esc", "Back", 0, when=owners("feature_search"), surface="header_navigation"))),
        ActionDef("menu.edit", ("LEFT", "RIGHT", "DELETE"), "Navigation", 1, "Edit at the cursor",
                  "Left and Right move the cursor. Delete removes the character after it. Paste inserts at the cursor.",
                  lambda app, key: app.panel.edit(key), eligible=owners("feature_search", "reader_search"), visible=never,
                  panel_footer=(panel_hint("←→", "edit", 0, when=owners("feature_search"), surface="navigation"),)),
        ActionDef("menu.erase", ("BACKSPACE", "CTRL-U"), "Navigation", 1, "Edit search",
                  "Backspace removes one character. Ctrl-U clears the search.",
                  lambda app, key: app.panel.edit(key),
                  eligible=owners("feature_search", "aircraft_search", "reader_search"), visible=never,
                  panel_footer=(panel_hint("Ctrl-U", "clear", 0, when=owners("feature_search"), surface="navigation"),
                                panel_hint("Ctrl-U", "clear", 3, 1, owners("aircraft_search")))),
        ActionDef("menu.help", ("F1",), "Navigation", 4, "Search help",
                  "Show search controls and keep the query.", panel("help"),
                  eligible=owners("feature_search", "aircraft_search"), visible=never,
                  panel_footer=(panel_hint("F1", "Help", -1, when=owners("feature_search", "aircraft_search"), surface="header"),)),
        ActionDef("menu.select", PANEL_SCROLL_KEYS, "Navigation", 2, "Select action",
                  "Up/Down select a row; Page Up/Down move a page; Home/End choose the first/last action.",
                  lambda app, key: app.panel.navigate(key), eligible=owners("features", "feature_search"), visible=never,
              panel_footer=(
                  panel_hint("Up/Dn", "select", 0, when=lambda c: menu_rows(c) and c.width >= 60),
                  panel_hint("↑↓", "select", 0, when=lambda c: menu_rows(c) and c.width < 60),
                  panel_hint("PgUp/PgDn", "page", 1, 1, menu_rows, surface="navigation"),
                  panel_hint("Home/End", "first/last", 2, 2, menu_rows, surface="navigation"),)),
        ActionDef("menu.activate", ("ENTER",), "Navigation", 3, "Run selected action",
                  lambda c: "Enter runs the selected result. Letters, digits and spaces type into the search."
                  if c.owner == "feature_search" else "Run the selected action, or use its shortcut or alias in the current workflow.",
                  lambda app, key: app.panel.activate(key), eligible=owners("features", "feature_search"), visible=never,
              panel_footer=(panel_hint("Enter", "run", 1, when=menu_rows),)),
        ActionDef("list.tune", ("ENTER",), "Receiver", 0,
                  lambda c: "Close empty panel" if not c.has_selection else
                  "Network details" if _companion_list(c) else "Tune selected row",
                  lambda c: "Return to the underlying view; this list has no selected row." if not c.has_selection else
                  "Open everything the scan decoded about the selected network; Esc returns to this list."
                  if _companion_list(c) else "Tune the frozen selected signal, network or channel and close the panel.",
                  lambda app, key: app.panel.tune(), eligible=owners("signals", "aps", "channels"), visible=never,
              panel_footer=(panel_hint("Enter", lambda c: "tune" if c.has_selection else "close", 1, 1, owners("signals")),
                            panel_hint("Enter", lambda c: "close" if not c.has_selection else
                                       "details" if _companion_list(c) else "tune",
                                       0, when=owners("aps", "channels")),)),
        ActionDef("signal.info", ("i",), "Spectrum", 0, "Carrier type evidence",
                  "Inspect the selected signal's measured evidence; return to the same list.",
                  lambda app, key: app.panel.details(), eligible=lambda c: c.owner == "signals" and c.has_selection, visible=never,
              panel_footer=(panel_hint("i", "info", 0, when=lambda c: c.owner == "signals" and c.has_selection),)),
        ActionDef("signal.tetra", ("T",), "Decoders", 1, "Decode selected TETRA carrier",
                  "Tune the selected signal and start the TETRA decoder.",
                  lambda app, key: app.panel.tetra(), eligible=lambda c: c.owner == "signals" and c.aio and c.has_selection,
                  visible=never, panel_footer=(panel_hint("T", "TETRA", 3, 2,
                      lambda c: c.owner == "signals" and c.aio and c.has_selection),)),
        ActionDef("signal.data", ("I",), "Decoders", 2, "Read data at signal",
                  "Try APRS, AIS or sensor decoding on the selected channel.",
                  lambda app, key: app.panel.data(), eligible=lambda c: c.owner == "signals" and c.aio and c.has_selection,
                  visible=never, panel_footer=(panel_hint("I", "DATA", 4, 3,
                      lambda c: c.owner == "signals" and c.aio and c.has_selection),)),
        ActionDef("signal.video", ("6",), "Decoders", 1, "Video at selected signal",
                  "Open video at the selected signal's frequency; requires C5.",
                  lambda app, key: app.panel.video(), eligible=lambda c: c.owner == "signals" and c.has_selection, visible=never,
              panel_footer=(panel_hint("6", "video", 3, 2, lambda c: c.owner == "signals" and c.has_selection and c.profile.key == "c5"),)),
        ActionDef("signal.return", ("ENTER",), "Navigation", 1, "Return to signals",
                  "Restore the original signal list, selection and scroll position.",
                  lambda app, key: app.panel.close("user"), eligible=owners("signal_info"), visible=never),
        ActionDef("radio.refresh", ("r",), "Receiver", 0, "Refresh diagnostics",
                  lambda c: "Read interface, driver and available scan channels again." if c.profile.key == "ac1200" else
                  "Refresh AIO and AC1200 status; querying AIO briefly stops streams." if c.wifi_enabled else
                  "Request receiver status again; briefly stops streams.", _radio_status,
                  eligible=owners("radio"), visible=never,
              panel_footer=(panel_hint("r", "refresh", 0, when=owners("radio")),)),
        ActionDef("radio.led", ("l",), "Receiver", 1, "Toggle LED",
                  "Toggle the receiver's indicator LED.", post("led_toggle"),
                  eligible=lambda c: c.owner == "radio" and c.profile.key == "c5", visible=never,
              panel_footer=(panel_hint("l", "LED", 1, 1, lambda c: c.owner == "radio" and c.profile.key == "c5"),)),
        ActionDef("wifi.scan.panel", ("r",), "Wi-Fi", 1, "Scan again",
                  "Run another AC1200 scan with the saved scope; the other receiver keeps its current mode.", _scan,
                  eligible=_companion_list, visible=never,
              panel_footer=(panel_hint("r", "rescan", 2, when=_companion_list),)),
        ActionDef("wifi.channel.panel", ("t",), "Wi-Fi", 2,
                  lambda c: "Scan all channels again" if c.survey_channel else "Scan this channel only",
                  "Narrow the AC1200 scan to the selected network's channel and scan it; t again scans the whole scope.",
                  lambda app, key: app.panel.scan_channel(),
                  eligible=lambda c: _companion_list(c) and (c.has_selection or bool(c.survey_channel)), visible=never,
              panel_footer=(panel_hint("t", lambda c: "all ch" if c.survey_channel else "this ch", 1, 3,
                                       lambda c: _companion_list(c) and (c.has_selection or bool(c.survey_channel))),)),
        ActionDef("wifi.settings.panel", ("S",), "Wi-Fi", 3, "Scan scope",
                  "Choose the AC1200 scan's band, channel and dwell without changing the other receiver.", panel("survey"),
                  eligible=_companion_list, visible=never,
              panel_footer=(panel_hint("S", "scope", 3, 2, _companion_list),)),
        ActionDef("survey.control", ("b", "d", "LEFT", "RIGHT"), "Wi-Fi", 0, "Survey settings",
                  "b cycles bands; Left/Right choose a channel; d cycles dwell time.",
                  lambda app, key: app.engine.post("survey_control", key), eligible=owners("survey"), visible=never,
              panel_footer=(panel_hint("b", "band", 0, when=owners("survey"), surface="settings"),
                  panel_hint("Left/Right", "channel", 1, when=owners("survey"), surface="settings"),
                  panel_hint("d", "dwell", 2, when=owners("survey"), surface="settings"),)),
        ActionDef("survey.start", ("ENTER",), "Wi-Fi", 1,
                  lambda c: "Show the live table" if c.profile.monitor_hop else "Start survey",
                  lambda c: "Leave this panel and show the live table. Band, channel and dwell apply as they are set."
                  if c.profile.monitor_hop else "Start a passive Wi-Fi scan using the selected settings.",
                  lambda app, key: app.panel.scan(), eligible=owners("survey"), visible=never,
              panel_footer=(panel_hint("Enter", lambda c: "listen" if c.profile.monitor_hop else "scan",
                                       0, when=owners("survey")),)),
        ActionDef("capture.lane", ("l",), "Session", 1, "I/Q lane",
                  "Save lane 0, lane 1 or both interleaved from the same ring.",
                  lambda app, key: app.panel.change(key),
                  eligible=owners("capture"), visible=never,
                  panel_footer=(panel_hint("l", "lane", 1, 2, owners("capture")),)),
        ActionDef("capture.ring", ("n", "b"), "Session", 2, "Ring length and bandwidth",
                  "n switches 8192/32768 samples per lane. b cycles 80/40/20 MHz. Requires snapshot ABI 2.",
                  lambda app, key: app.panel.change(key),
                  eligible=owners("capture"), visible=never,
                  panel_footer=(panel_hint("n", "length", 2, 3, owners("capture")),
                                panel_hint("b", "width", 3, 3, owners("capture")))),
        ActionDef("capture.confirm", ("ENTER",), "Session", 0, "Capture I/Q",
                  "Save one I/Q snapshot at the displayed settings (SigMF).",
                  lambda app, key: app.panel.capture(), eligible=owners("capture"), visible=never,
              panel_footer=(panel_hint("Enter", "capture", 0, when=owners("capture")),)),
        ActionDef("aircraft.search.close", ("ESC",), "Navigation", 0, "Cancel aircraft search",
                  "Return to the list or map without jumping to a result.",
                  lambda app, key: app.panel.close("user"), eligible=owners("aircraft_search"), visible=never,
                  panel_footer=(panel_hint("Esc", "", 4, 2, when=owners("aircraft_search")),
                                panel_hint("Esc", "Back", 0, when=owners("aircraft_search"), surface="header_navigation"))),
        ActionDef("aircraft.search.tab", ("TAB",), "Aircraft", 1, "Switch watchlist",
                  "Switch between all and watched contacts. In history only recorded matches appear.",
                  lambda app, key: app.panel.switch(), eligible=owners("aircraft_search"), visible=never,
                  panel_footer=(panel_hint("Tab", "list", 1, when=owners("aircraft_search")),)),
        ActionDef("aircraft.search.time", ("LEFT", "RIGHT"), "Aircraft", 1.5, "Search frame or history",
                  "Left searches the displayed frame. Right searches five minutes across all recorded sources.",
                  lambda app, key: app.panel.change_time(key), eligible=owners("aircraft_search"), visible=never,
                  panel_footer=(panel_hint("→", lambda c: "past" if c.width < 42 else "history", 0.5,
                                           when=lambda c: c.owner == "aircraft_search" and not c.search_history),
                                panel_hint("←", lambda c: "back" if c.width < 42 else "frame", 0.5,
                                           when=lambda c: c.owner == "aircraft_search" and c.search_history))),
        ActionDef("aircraft.search.jump", ("ENTER",), "Aircraft", 2, "Select search result",
                  "Enter selects the address and opens the recorded frame for a history result.",
                  lambda app, key: app.panel.jump(), eligible=owners("aircraft_search"), visible=never,
                  panel_footer=(panel_hint("Enter", lambda c: "replay" if c.search_history and c.width >= 42 else "go",
                                           0, when=owners("aircraft_search")),)),
        ActionDef("aircraft.detail.replay", ("[", "]", "{", "}", "\\"), "Aircraft", 0, "Replay aircraft history",
                  "[ / ] move -/+10 seconds; { / } move -/+60 seconds; \\ returns to live aircraft reports.",
                  lambda app, key: app.panel.seek(key), eligible=owners("aircraft"), visible=never,
              panel_footer=(panel_hint("[/]", "rewind", 2, 2, owners("aircraft")), panel_hint("\\", "live", 3, 2, owners("aircraft")),)),
        ActionDef("aircraft.detail.pause", ("SPACE",), "Aircraft", 1, "Pause / resume reception",
                  "Pause or resume acquisition while inspecting this aircraft.", post("control", "SPACE"),
                  eligible=owners("aircraft"), visible=never,
              panel_footer=(panel_hint("Space", lambda c: "resume" if c.paused else "pause", 0, when=owners("aircraft"), surface="keybar"),)),
        ActionDef("aircraft.detail.select", ("LEFT", "RIGHT"), "Aircraft", 2, "Previous / next aircraft",
                  "Inspect the previous or next aircraft in the current ordering.",
                  lambda app, key: app.panel.select_aircraft(key), eligible=owners("aircraft"), visible=never,
              panel_footer=(panel_hint("Left/Right", "browse", 0, when=owners("aircraft")),)),
        ActionDef("aircraft.detail.listen", ("L",), "Aircraft", 3, "Listen to assigned channel",
                  "Tune AM to this aircraft's recent VDL2 voice assignment from live telemetry.",
                  lambda app, key: app.panel.listen(), eligible=owners("aircraft"), visible=never),
        ActionDef("aircraft.stats.reset", ("x",), "Aircraft", 0, "Reset session statistics",
                  "Clear the session's accumulated aircraft statistics.",
                  lambda app, key: app.panel.reset(), eligible=owners("aircraft_stats"), visible=never,
              panel_footer=(panel_hint("x", "reset", 1, when=owners("aircraft_stats")),)),
    )


PANEL_ACTIONS = _panel_actions()
_ACTIONS = MAIN_ACTIONS + STREAM_ACTIONS + ENTRY_ACTIONS + PANEL_ACTIONS
_BY_IDENTITY = {action.identity: action for action in _ACTIONS}
_LAUNCHERS = tuple(action for action in MAIN_ACTIONS if action.launch)


def _index_controls():
    # Only the catalogue is static. A key can have several meanings, and
    # eligibility and labels must still follow the latest receiver snapshot.
    by_key, by_surface = {}, {}
    for action in _ACTIONS:
        for key in action.keys:
            by_key.setdefault(key, []).append(action)
        for hint in action.panel_footer:
            by_surface.setdefault(hint.surface, []).append((action, hint))
    for hints in by_surface.values():
        hints.sort(key=lambda pair: pair[1].order)
    return by_key, by_surface


_BY_KEY, _PANEL_HINTS = _index_controls()


def all_actions():
    """Return the immutable control catalogue without constructing an application."""
    return _ACTIONS


def available(action, context):
    """Every advertised or hidden control must belong to this receiver."""
    if action.identity in GLOBAL_IDENTITIES:
        return True
    identity = action.identity
    profile = context.profile
    if context.mode == "DATA" and main(context) and (
            identity.startswith(("audio.", "fm.", "voice.", "display.")) or
            identity in ("signals", "span.occupancy", "sample_rate", "fft_size", "averages", "continuous")):
        return False
    if identity in ("mesh", "sarge") or identity.startswith(("mesh.", "sarge.")):
        return True
    if identity == "elrs.bind" and not context.elrs_bind:
        return False
    if (context.mode == "ADSB" and identity in ("aircraft.map", "aircraft.zoom_in", "aircraft.zoom_out",
                                               "aircraft.labels", "aircraft.coverage", "aircraft.altitude")
            and context.registration_only):
        return False
    if identity.startswith("panorama.") and "PANO" not in profile.modes and not context.routed:
        return False
    if identity in ("mode.vtx", "signal.video") and "VTX" not in profile.modes:
        return False
    if identity == "mode.ble" and "BLE" not in profile.modes:
        return False
    if identity in ("ble.previous", "ble.next", "ble.hop") and profile.key != "c5":
        return False    # advertising-channel controls of the I/Q catcher
    if identity in ("ble.select", "ble.details", "ble.retry", "wifi.view") and not context.workspace:
        return False
    if identity == "vtx.dwell" and profile.key == "mediatek":
        return False    # a pass over every preset takes a second; there is no dwell to choose
    if identity.startswith("gain.") and not profile.gain_control:
        return False
    if identity == "snapshot.lane":
        return profile.key == "mediatek" and context.mode in ("LIVE", "PANO")
    if identity in ("capture.lane", "capture.ring"):
        return profile.key == "mediatek" and (identity == "capture.lane" or "SNAPSHOT_ABI2" in context.radio_caps)
    if identity in ("capture", "capture.confirm") and not profile.raw_capture:
        return False
    if profile.key == "mediatek":
        if identity in ("bandwidth", "sample_rate", "continuous", "channels"):
            return False
    if profile.key == "mediatek" and context.owner == "main" and context.list_view:
        # The tables own the arrow keys, Enter and Tab; the mode keys remain.
        return identity in LIST_VIEW_ACTIONS or identity in (
            "panorama.default", "panorama.next", "mode.live", "mode.vtx", "pause", "aircraft.unavailable", "receiver.next"
        ) or (identity == "mode.next" and context.mode == "BLE")    # Tab is the Wi-Fi table's own key
    if context.profile.key != "ac1200":
        return True
    # Beside other receivers the tables keep the way out: F3 and the band
    # keys, which then choose a band and whichever receiver owns it.
    return action.identity in LIST_VIEW_ACTIONS or (context.routed and identity in ROUTED_LIST_ACTIONS)


ROUTED_LIST_ACTIONS = frozenset(("receiver.next", "panorama.default", "panorama.next"))
LIST_VIEW_ACTIONS = frozenset((
    "survey.run", "wifi.rescan", "survey.settings", "survey.control", "survey.start",
    "wifi.select", "wifi.details", "wifi.hold", "wifi.view", "mode.ble", "ble.select", "ble.details",
    "ble.retry", "radio", "radio.refresh", "log", "help", "quit", "quit.global", "menu",
    "elrs", "elrs.connect", "elrs.disconnect", "elrs.bind", "about",
    "badge", "badge.link", "badge.interval", "badge.sleep", "badge.white", "badge.refresh",
    "panel.close", "panel.dismiss", "panel.scroll", "help.section", "reader.find", "reader.back", "reader.next",
    "menu.close", "menu.group", "menu.edit",
    "menu.select", "menu.activate", "menu.find", "menu.back", "menu.erase", "menu.help",
))


def eligible_actions(context):
    return tuple(action for action in all_actions() if available(action, context) and action.eligible(context))


def resolve(context, key):
    matches = [action for action in _BY_KEY.get(key, ())
               if available(action, context) and action.eligible(context)]
    if len(matches) > 1:
        raise ValueError("ambiguous control %r in %s/%s: %s" %
                         (key, context.owner, context.mode, ", ".join(action.identity for action in matches)))
    return matches[0] if matches else None


def resolve_rendered(context, rendered):
    """Revalidate the painted identity and meaning before a menu action runs."""
    definition = _BY_IDENTITY.get(rendered.identity)
    if (definition is not None and available(definition, context) and definition.eligible(context) and definition.visible(context)
            and definition.present(context) == rendered):
        return definition
    return None


def dispatch_global(app, key):
    """Run terminal controls before resize or receiver waits, without taking the state lock."""
    for action in GLOBAL_ACTIONS:
        if key in action.keys:
            action.handler(app, key)
            return True
    return False


def dispatch(app, key, *, owner="main"):
    action = resolve(snapshot(app, owner=owner), key)
    if action is None or action.handler is None:
        return False
    action.handler(app, key)
    return True


def feature_groups(state, *, spectrum_style="flat", labels=True, map_mode=False,
                   altitude_colours=False, coverage=False):
    options = dict(spectrum_style=spectrum_style, labels=labels, map_mode=map_mode,
                   altitude_colours=altitude_colours, coverage=coverage)
    context = replace(state, **options) if isinstance(state, Snapshot) else Snapshot.from_state(state, **options)
    groups = {}
    for action in all_actions():
        if available(action, context) and action.visible(context):
            groups.setdefault(action.group, []).append(action)
    return [(group, [action.present(context) for action in sorted(groups[group], key=lambda action: action.order)])
            for group in GROUP_ORDER if group in groups]


def active_workflow(profile_key, mode, profile=None):
    profile = profile if profile is not None else _profile(profile_key)
    context = Snapshot(profile=profile, mode=mode)
    return next((action.group for action in _LAUNCHERS
                 if available(action, context) and action.visible(context) and value(action.active, context)), "Spectrum")


def _profile(key):
    from .radios import AC1200_PROFILE, AIOV2_PROFILE, C5_PROFILE
    if key == "mediatek":
        from .mediatek import PROFILE
        return PROFILE
    return {"ac1200": AC1200_PROFILE, "aiov2": AIOV2_PROFILE, "c5": C5_PROFILE}[key]


def mode_keys(profile_key, mode, *, wifi_enabled=False, receiver_profiles=(), profile=None):
    # ``profile`` overrides the key lookup for profile variants that share a
    # key (the AC1200's scan and monitor contracts are both "ac1200").
    profile = profile if profile is not None else _profile(profile_key)
    context = Snapshot(profile=profile, mode=mode, wifi_enabled=wifi_enabled,
                       receiver_profiles=receiver_profiles)
    keys = {}
    for action in _LAUNCHERS:
        if available(action, context) and action.visible(context):
            keys.setdefault(action.group, []).append(action.key)
    groups = [("/".join(keys[group]), group) for group in GROUP_ORDER if group in keys]
    workflow = active_workflow(profile_key, mode, profile)
    active = next(item for item in groups if item[1] == workflow)
    ordered = [active, *(item for item in groups if item != active)]
    # Leave room for both power readouts on the uConsole.
    items = [(keys, "Data" if keys == "T/I" else group) for keys, group in ordered]
    return [("/", "Menu"), *items], active[0]


def context_keys(profile_key, mode, *, spectrum_style="flat", show_spectrum=True,
                 airband=False, aircraft_source="1090", mixed_traffic=False, map_mode=False, width=124, paused=False,
                 muted=False, ble_hop=True, continuous=False, recording=False, wifi_enabled=False,
                 receiver_profiles=(), profile=None, wifi_view="networks", survey_channel=0):
    context = Snapshot(profile=profile if profile is not None else _profile(profile_key), mode=mode,
                       owner="airband" if mode == "ADSB" and airband else "vtx" if mode == "VTX" else "main",
                       spectrum_style=spectrum_style, show_spectrum=show_spectrum, map_mode=map_mode,
                       aircraft_source=aircraft_source, mixed_traffic=mixed_traffic,
                       width=width, paused=paused, muted=muted, ble_hop=ble_hop,
                       continuous=continuous, recording=recording, wifi_enabled=wifi_enabled,
                       receiver_profiles=receiver_profiles, wifi_view=wifi_view,
                       survey_channel=survey_channel)
    hints = [footer for action in all_actions() for footer in action.footer if available(action, context) and footer.when(context)]
    return [(footer.key, value(footer.label, context)) for footer in sorted(hints, key=lambda footer: value(footer.order, context))]
