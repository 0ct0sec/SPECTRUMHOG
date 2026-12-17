# SPDX-License-Identifier: GPL-3.0-or-later
"""AC1200 workspace tables: networks, stations and Bluetooth devices.

These are lists of decoded observations, never spectra. A level is the
receiver's level for that sender's own frames or advertisements; a count is
how many were received. The network table's "Sta" column is the stations
this receiver saw with the network when frames are being captured, else the
number the network reports about itself (marked with ``*``).
"""
from __future__ import annotations

import time

from . import activity, bluetooth, dot11, lora, remoteid, theme
from .ac1200 import busy_share, busy_text, frequency_channel, listen_label
from .proto import clean_text

def bw_colours():
    """Channel-width colours in the active theme."""
    return {20: theme.LIME, 40: theme.YELLOW, 80: theme.ORANGE, 160: theme.PINK}


def security_colours():
    return {"Open": theme.WARN, "WEP": theme.WARN, "OWE": theme.YELLOW}


def age_text(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return "%ds" % seconds if seconds < 100 else "%dm" % (seconds // 60) if seconds < 6000 else "%dh" % (seconds // 3600)


def level_bar(dbm: float) -> str:
    return "█" * max(0, min(8, int((dbm + 90) / 6)))


def ellipsize(text: str, width: int) -> str:
    """Keep the longest visible prefix of a table entry and mark any cut."""
    if width <= 0:
        return ""
    return text if len(text) <= width else text[:width - 1].rstrip() + "…"


def table_field(value, width: int) -> str:
    """Clean one extra cell so an exact fit keeps its last character."""
    return ellipsize(clean_text(value, width + 1), width)


def fit_text(text: str, width: int) -> str:
    """Shorten at a word boundary. A clipped token is harder to read than a gap."""
    text = str(text)
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    cut = text[:width - 3]
    # Only a cut inside a word gives that word up; one that ends on a word
    # boundary keeps it ("64 channels...", not "64...").
    if " " in cut and cut[-1].isalnum() and text[width - 3].isalnum():
        trimmed = cut.rsplit(" ", 1)[0]
        if len(trimmed) >= max(8, width // 3):
            cut = trimmed
    return cut.rstrip() + "..."


def _scope_prefixes(scope: str):
    """Longest-first. Drop the dwell, then the hop, and keep a band list whole.

    The hop scope is ``band, hopping N channels; dwell``. The band can itself
    contain a comma (``2.4, 5 and 6 GHz``); splitting every comma would leave
    the status saying ``2.4`` and nothing else.
    """
    yield scope
    body, sep, _dwell = scope.rpartition("; ")
    if sep:
        yield body
        scope = body
    band, comma, activity = scope.rpartition(", ")
    if comma and activity.startswith(("hopping ", "holding ")):
        yield band


def fit_listen(text: str, width: int) -> str:
    """Keep the tuned channel. Drop dwell, then the hop count, before the place."""
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    head, sep, tail = text.partition(" - ")
    heads = [head]
    short = head.split(" (", 1)[0]
    if short != head:
        heads.append(short)
    candidates = []
    for place in heads:
        if sep:
            candidates.extend("%s - %s" % (place, scope) for scope in _scope_prefixes(tail))
        candidates.append(place)
    for candidate in candidates:
        if len(candidate) <= width:
            return candidate
    return fit_text(candidates[-1] if candidates else text, width)


def join_fit(parts, width: int, sep: str = " | ") -> str:
    """Join clauses that fit, in order. A later clause never cuts an earlier one."""
    shown = []
    for part in parts:
        if not part:
            continue
        trial = sep.join(shown + [part])
        if len(trial) <= width:
            shown.append(part)
            continue
        if not shown:
            return fit_text(part, width)
        break
    return sep.join(shown)


def fit_clauses(text: str, width: int, sep: str = " | ") -> str:
    """Whole clauses while they fit. A long one that does not keeps its beginning.

    A short clause cut in half ("telemetry 0.") says less than its absence;
    a long diagnostic uses every column that is left.
    """
    if len(text) <= width:
        return text
    shown = ""
    for part in text.split(sep):
        trial = shown + sep + part if shown else part
        if len(trial) <= width:
            shown = trial
            continue
        room = width - (len(shown) + len(sep) if shown else 0)
        if not shown or (len(part) > 30 and room >= 12):
            return (shown + sep if shown else "") + part[:max(0, room)]
        break
    return shown


def fit_variants(variants, width: int, sep: str = " | ") -> str:
    """The first wording whose clauses all fit, else the leading clauses of the last.

    A footer names its position and controls. Wide terminals spell them
    out; a narrow one takes the shorter wording, and then gives up whole
    trailing clauses instead of ending in half a word.
    """
    variants = [[part for part in parts if part] for parts in variants]
    for parts in variants:
        if len(sep.join(parts)) <= width:
            return sep.join(parts)
    return join_fit(variants[-1], width, sep) if variants else ""


def plural(count, noun: str) -> str:
    return "%d %s%s" % (count, noun, "" if count == 1 else "s")


def label_rows(rows, minimum: int = 9) -> list:
    """Detail rows with every value in one column, whatever the longest label is."""
    rows = list(rows)
    width = max([minimum] + [len(label) for label, _ in rows])
    return ["%-*s %s" % (width, label, value) for label, value in rows]


def frame_text(entry: dict) -> str:
    """PHY generation, width, MCS and rate of the last frame that carried them."""
    text = dot11.radio_text(entry)
    return "last frame " + text if text else ""


def _tab_target(view: str) -> str:
    return {"networks": "stations", "stations": "handshakes", "handshakes": "networks"}.get(view, "stations")


def _by_station(handshakes):
    """The furthest exchange heard for each station."""
    best = {}
    for item in (handshakes or {}).values():
        mac = item.get("station")
        if not mac:
            continue
        current = best.get(mac)
        if current is None or _HANDSHAKE_RANK.get(item.get("state"), 9) < _HANDSHAKE_RANK.get(current.get("state"), 9):
            best[mac] = item
    return best


_HANDSHAKE_RANK = {"4-way": 0, "M1-M3": 1, "mixed": 2, "group": 3, "partial": 4, "EAP": 5, "seen": 6}


def station_summary(station: dict, names: dict, now: float):
    """Identity on the first line, frame evidence on the second. Both are clause lists."""
    signal = station.get("signal")
    head = []
    vendor = station.get("vendor") or ("random" if station.get("local") else "")
    if vendor:
        head.append(vendor)
    network = names.get(station.get("bssid") or "", "")
    if station.get("remote_id"):
        head.append("Remote ID " + clean_text(remoteid.summary(station["remote_id"]), 40))
    if network:
        head.append(network)
    elif station.get("bssid"):
        head.append(station["bssid"])
    elif not station.get("remote_id"):
        head.append("no network")
    head.append("%d dBm" % signal if signal is not None else "addressed only")
    chains = dot11.chain_text(station.get("antennas"))
    if chains:
        head.append(chains)
    tail = []
    heard = frame_text(station)
    if heard:
        tail.append(heard)
    tail.append("%s, %d sent" % (plural(station.get("frames", 0), "frame"), station.get("sent", 0)))
    if now and station.get("last"):
        tail.append("last %s ago" % age_text(now - station["last"]))
    client = station.get("client") or {}
    standard = dot11.standard_label(client.get("standards") or ())
    if standard:
        tail.append(standard + (" %dx%d" % (client["streams"], client["streams"]) if client.get("streams") else ""))
    if station.get("pm"):
        tail.append("power save")
    if station.get("retries"):
        tail.append("%d retried" % station["retries"])
    if station.get("auth"):
        tail.append(station["auth"])
    if station.get("probes"):
        tail.append("asked for " + ", ".join(station["probes"]))
    return head, tail


class WorkspaceViews:
    """Mixin for App: the list views of the AC1200 receivers."""

    # ------------------------------------------------------------ selection
    def _wifi_station_rows(self, clients=None):
        """Stations, heard ones strongest first, then those only addressed."""
        if clients is None:
            with self.lock:
                clients = dict(self.state.wifi_clients)
        return sorted(clients.values(), key=lambda station: (
            station.get("signal") is None, -(station.get("signal") or 0.0), station["mac"]))

    @staticmethod
    def _scroll_to(scroll, index, count, visible):
        """The first visible row that keeps the selected one on screen."""
        scroll = max(0, min(scroll, max(0, count - visible)))
        return index if index < scroll else index - visible + 1 if index >= scroll + visible else scroll

    def _list_step(self, key, count, index, page):
        step = {"UP": -1, "DOWN": 1, "PGUP": -page, "PGDN": page, "HOME": -count, "END": count}[key]
        return max(0, min(count - 1, index + step))

    def _handshake_rows(self, handshakes=None):
        if handshakes is None:
            with self.lock:
                handshakes = dict(self.state.wifi_handshakes)
        return sorted(handshakes.values(), key=lambda item: (
            _HANDSHAKE_RANK.get(item.get("state"), 9), -(item.get("last") or 0), item.get("station") or ""))

    def _wifi_select(self, key):
        if self._wifi_view == "stations":
            rows = self._wifi_station_rows()
            if not rows:
                return
            names = [row["mac"] for row in rows]
            index = names.index(self._station_selected) if self._station_selected in names else 0
            self._station_selected = names[self._list_step(key, len(rows), index, max(1, self._wifi_page))]
            return
        if self._wifi_view == "handshakes":
            rows = self._handshake_rows()
            if not rows:
                return
            names = [(row["bssid"], row["station"]) for row in rows]
            index = names.index(self._handshake_selected) if self._handshake_selected in names else 0
            self._handshake_selected = names[self._list_step(key, len(rows), index, max(1, self._wifi_page))]
            return
        rows = self._wifi_rows()
        self._select_wifi(rows)
        if not rows:
            return
        identities = [self._wifi_identity(ap) for ap in rows]
        index = identities.index(self._wifi_selected)
        self._wifi_selected = identities[self._list_step(key, len(rows), index, max(1, self._wifi_page))]

    def _wifi_toggle_view(self):
        with self.lock:
            monitored = bool(self.state.wifi_monitor)
        if self._wifi_view == "networks" and not monitored:
            self.say("Stations and handshakes need frame capture: start the snapshot session (see docs)", 3.5)
            return
        self._wifi_view = _tab_target(self._wifi_view)
        self._workspace_pointer = None

    def _wifi_selected_mhz(self):
        if self._wifi_view == "handshakes":
            with self.lock:
                entry = self.state.wifi_handshakes.get(self._handshake_selected)
            return int(entry["mhz"]) if entry and entry.get("mhz") else None
        if self._wifi_view == "stations":
            with self.lock:
                station = self.state.wifi_clients.get(self._station_selected)
            return int(station["mhz"]) if station and station.get("mhz") else None
        rows = self._wifi_rows()
        self._select_wifi(rows)
        return int(self._wifi_selected[1]) if self._wifi_selected is not None else None

    def _scan_selected_wifi(self):
        """t narrows to the highlighted row's channel, and t again widens.

        A monitor hop holds the channel and resumes hopping; a scan-only
        card scans the one channel and then the whole scope again.
        """
        with self.lock:
            hopping = self.state.profile.monitor_hop
        if self._wifi_narrowed():
            self._post_wifi_select(0)
            self.say("Hopping all channels again" if hopping else "Scanning all channels of the scope again")
            return
        mhz = self._wifi_selected_mhz()
        if mhz is None:
            self.say("Select a network or station first" if hopping
                     else "No row selected; r scans with the saved scope")
            return
        self._post_wifi_select(mhz)
        self.say("Holding %d MHz; t resumes hopping" % mhz if hopping
                 else "Passive scan requested at %d MHz; t scans all channels again" % mhz)

    def _wifi_narrowed(self) -> bool:
        """Whether t has narrowed the scope to one channel, counting a request still on its way.

        The engine applies a selection after this thread posted it. A second
        t pressed in between must widen again, not narrow a second time.
        """
        pending = self._wifi_select_pending
        if pending is not None and pending[1] is not None and not pending[1].is_set():
            return pending[0]
        self._wifi_select_pending = None
        with self.lock:
            return bool(self.state.survey_channel)

    def _post_wifi_select(self, mhz):
        self._wifi_select_pending = (bool(mhz), self.engine.post("wifi_select", mhz))

    def _open_wifi_details(self):
        if self._wifi_view == "handshakes":
            identity = self._handshake_selected
            if identity is None:
                self.say("No handshake selected")
                return

            def lines():
                with self.lock:
                    entry = self.state.wifi_handshakes.get(identity)
                    entry = dict(entry) if entry is not None else None
                    aps = list(self.state.aps)
                    stations = list(self.state.wifi_clients.values())
                if entry is None:
                    return ["%s / %s is no longer listed." % identity]
                return label_rows(dot11.handshake_lines(entry, aps, stations, time.time()), 10)
            self.open_details("HANDSHAKE", lines)
            return
        if self._wifi_view == "stations":
            address = self._station_selected
            if address is None:
                self.say("No station selected")
                return

            def lines():
                with self.lock:
                    station = self.state.wifi_clients.get(address)
                    aps = list(self.state.aps)
                    caught = next((item for item in self.state.wifi_handshakes.values()
                                   if item.get("station") == address), None)
                if station is None:
                    return ["%s is no longer listed (not seen for five minutes)." % address]
                return label_rows(dot11.station_lines(station, aps, time.time(), caught))
            self.open_details("STATION", lines)
            return
        rows = self._wifi_rows()
        self._select_wifi(rows)
        if self._wifi_selected is None:
            self.say("No network selected")
            return
        self._open_network_details(self._wifi_selected)

    def _open_network_details(self, identity, parent=None):
        """Everything decoded about one (BSSID, MHz); ``parent`` is the list to return to."""
        def lines():
            with self.lock:
                ap = next((ap for ap in self.state.aps if (ap[0], ap[1]) == identity), None)
                details = dict(self.state.wifi_details.get(identity, {}))
                stations = list(self.state.wifi_clients.values())
                caught = [item for item in self.state.wifi_handshakes.values() if item.get("bssid") == identity[0]]
                measured = busy_share(self.state.wifi_busy, int(identity[1]), time.time())
            if ap is None:
                return ["%s on %d MHz is no longer listed." % identity]
            if not details:
                return label_rows(dot11.network_lines(ap, {}, (), time.time())) + [
                    "", "No further details were decoded for this network."]
            rows = dot11.network_lines(ap, details, stations, time.time(), caught)
            if measured is not None:
                share, centre, width = measured
                at = next((index for index, row in enumerate(rows) if row[0] == "Load"), len(rows))
                rows.insert(at, ("Airtime", "%s on the %d-%d MHz tuning (the chip's receiver-busy "
                                 "counter over about the last five visits)" % (
                                     busy_text(measured), centre - width // 2, centre + width // 2)))
            return label_rows(rows)
        self.open_details("NETWORK", lines, parent=parent)

    def _bluetooth_rows(self, devices=None):
        if devices is None:
            with self.lock:
                devices = {key: dict(value) for key, value in self.state.bt_devices.items()}
        return sorted(devices.values(), key=lambda device: (-device.get("rssi", -127.0), device["addr"]))

    def _bluetooth_select(self, key):
        rows = self._bluetooth_rows()
        if not rows:
            return
        keys = [(row["addr"], row["random"]) for row in rows]
        index = keys.index(self._ble_selected) if self._ble_selected in keys else 0
        self._ble_selected = keys[self._list_step(key, len(rows), index, max(1, self._ble_page))]

    def _open_bluetooth_details(self):
        key = self._ble_selected
        if key is None:
            self.say("No device selected")
            return

        def lines():
            with self.lock:
                entry = self.state.bt_devices.get(key)
                entry = dict(entry) if entry is not None else None
            if entry is None:
                return ["%s is no longer listed (not heard for two minutes)." % key[0]]
            return label_rows(bluetooth.detail_lines(entry, time.time()), 10)
        self.open_details("BLUETOOTH DEVICE", lines)

    def open_details(self, title, lines, parent=None):
        from . import panels
        self._workspace_pointer = None
        if self.panel is not None and self.panel is not parent:
            self.panel.close("replace")
        self.panel = panels.DetailPanel(self, title=title, lines=lines, parent=parent)
        self.panel.open()

    def _refresh_detail_overlay(self):
        from .app import wrap_lines
        self.overlay.width = min(self.scr.w - 4, 84)
        self.overlay.lines = wrap_lines(list(self.panel.lines()), self.overlay.width - 4)

    # ---------------------------------------------------------------- Wi-Fi
    @staticmethod
    def _table_rows(y, h, w, *, has_rows, live, reserved=0):
        """(first row, row after the last, summary rows) of a Wi-Fi table.

        Three rows above the table are its tabs, status and column heading,
        with a rule under them when there is room. Below the rows come two
        about the highlighted one, then whatever the activity block reserved.
        A finished scan keeps the older, taller threshold for the summary.
        """
        top = y + 3 + (1 if h >= 12 else 0)
        summary_rows = 2 if h >= (16 if live else 20) and w >= 60 and has_rows else 0
        bottom = max(top + 1, y + h - reserved - summary_rows)
        return top, bottom, summary_rows

    def _draw_table_head(self, x, y, w, h, header, position):
        """The column heading, the rule under it and, on that rule, where the selection is.

        A view too short for the rule shows the position beside the heading,
        or failing that at the end of the first row, after what is drawn there.
        """
        scr = self.scr
        scr.put(x + 1, y + 2, header, theme.LABEL, None, True, maxw=w - 2)
        if h < 12:
            start = x + w - 1 - len(position)
            if position and len(header) + len(position) + 3 <= w - 2:
                scr.put(start, y + 2, position, theme.DIM, maxw=len(position))
            elif position and self._wifi_row_end + 2 <= start:
                scr.put(start, y, position, theme.DIM, maxw=len(position))
            return
        scr.hline(x + 1, y + 3, w - 2, "─", theme.GRID)
        if position and len(position) + 6 <= w - 2:
            scr.put(x + w - 4 - len(position), y + 3, " %s " % position, theme.DIM, maxw=len(position) + 2)

    def _draw_tabs(self, x, y, w, view, counts, facts):
        """The three tables Tab cycles through, the shown one highlighted, then facts about it."""
        scr = self.scr
        names = ("networks", "stations", "handshakes")
        labels = {"networks": "Networks", "stations": "Stations", "handshakes": "Handshakes"}
        width = max(1, w - 2)
        order = names[names.index(view):] + names[:names.index(view)]
        texts = {name: " %s %d " % (labels[name], counts[name]) for name in names}
        shown = []
        for name in order:                      # the shown table first when not all fit
            if sum(len(texts[item]) for item in shown) + len(texts[name]) <= width:
                shown.append(name)
        if not shown:
            text = fit_text(texts[view].strip(), width)
            scr.put(x + 1, y, text, theme.CYAN, maxw=width)
            return x + 1 + len(text)
        cx = x + 1
        for name in names:
            if name not in shown:
                continue
            active = name == view
            scr.put(cx, y, texts[name], theme.SELECT_FG if active else theme.CYAN,
                    theme.SELECT_BG if active else None, active, maxw=x + 1 + width - cx)
            cx += len(texts[name])
        # Whole facts only: half a band count says less than none.
        room, tail = x + 1 + width - cx - 2, []
        for fact in facts:
            if fact and len(" | ".join(tail + [fact])) <= room:
                tail.append(fact)
            else:
                break
        if tail:
            text = "| " + " | ".join(tail)
            scr.put(cx, y, text, theme.CYAN, maxw=x + 1 + width - cx)
            cx += len(text)
        return cx

    def _activity_plan(self, w, h, aps, selected_mhz, live, scope_band):
        """(layout, bar rows, waterfall rows, networks per channel) of the block, or None."""
        if h < 11 or w < 48:
            return None
        counts = {}
        for ap in aps:
            band, channel = frequency_channel(int(ap[1]))
            if band and channel:
                counts[(band, channel)] = counts.get((band, channel), 0) + 1
        if not live and not counts:
            return None                         # a scan with nothing listed has nothing to count
        # The highlighted row's band when its channels fit this width, else
        # the next band that does: the block must not come and go, and the
        # table's height with it, as the selection moves between bands.
        lay = next((found for found in (activity.layout(band, w, selected_mhz)
                                        for band in activity.band_order(selected_mhz, counts, scope_band))
                    if found is not None), None)
        if lay is None:
            return None
        bars, falls = activity.block_rows(h, live)
        return lay, bars, falls, {channel: count for (band, channel), count in counts.items() if band == lay.band}

    def _draw_activity(self, x, y, w, plan, *, live, busy, listening, now):
        """Bars per channel under a titled rule and, for the live monitor, their waterfall."""
        scr = self.scr
        lay, bars, falls, counts = plan
        scr.hline(x, y, w, theme.DOUBLE["h"], theme.BORDER)
        scr.cell(x - 1, y, theme.DOUBLE["lt"], theme.BORDER, None, True)
        scr.cell(x + w, y, theme.DOUBLE["rt"], theme.BORDER, None, True)
        band = activity.BAND_NAMES[lay.band]
        mhz = next((centre for channel, centre in lay.plan if channel == lay.selected), 0)
        if live:
            labels = (" ACTIVITY  %s  frames/s by channel " % band, " ACTIVITY  %s " % band)
            rates = self._activity.rates(now)
            values = [rates[activity.INDEX[centre]] for _, centre in lay.plan]
            heights = [activity.level(value) / activity.HI if value == value else None for value in values]
            axis = activity.axis_labels(bars, None)
            readout = ""
            if mhz:
                rate = rates[activity.INDEX[mhz]]
                parts = ["ch %d" % lay.selected, activity.rate_text(rate) if rate == rate else "not heard yet",
                         busy_text(busy_share(busy or {}, mhz, time.time()))]
                readout = "  ".join(part for part in parts if part)
        else:
            labels = (" NETWORKS PER CHANNEL  %s  last scan " % band, " NETWORKS PER CHANNEL  %s " % band,
                      " PER CHANNEL  %s " % band)
            peak = max(counts.values(), default=0)
            heights = [counts[channel] / peak if counts.get(channel) else None for channel, _ in lay.plan]
            axis = activity.axis_labels(bars, peak)
            readout = "ch %d  %s" % (lay.selected, plural(counts.get(lay.selected, 0), "network")) if mhz else ""
        label = next((text for text in labels if len(text) + 4 <= w), "")
        if label:
            scr.put(x + 2, y, label, theme.TITLE, None, True, maxw=w - 2)
        if readout and 2 + len(label) + 2 + len(readout) + 1 <= w:
            scr.put(x + w - len(readout) - 1, y, readout, theme.VALUE, None, True)
        activity.draw_bars(scr, x, y + 1, bars, lay, heights, axis)
        activity.draw_labels(scr, x, y + 1 + bars, lay, listening)
        if falls:
            activity.draw_waterfall(scr, x, y + 2 + bars, falls, lay, self._activity, now)

    def _draw_wifi(self, x, y, w, h, aps, connected, running, sampled, scope, error, *,
                   details=None, clients=None, handshakes=None, monitor=None, hop_mhz=0, held=False,
                   busy=None, heard=None, listen=None, listening=(), scope_band=0, paused=False):
        """Networks, or with Tab stations and then EAPOL handshakes. Never a spectrum.

        Top to bottom: what is listed, what the receiver is doing, the table,
        two rows about the highlighted row, then activity by channel. The
        controls are in the key bar, not repeated here.
        """
        scr = self.scr
        details, clients, handshakes = details or {}, clients or {}, handshakes or {}
        monitor = monitor or {}
        capturing = bool(monitor)
        self._wifi_table = None
        self._select_wifi(aps)
        if self._wifi_view in ("stations", "handshakes") and not capturing:
            self._wifi_view = "networks"
        now = time.monotonic()
        if capturing and connected:
            self._activity.update(heard or {}, listen or {}, now, listening=not paused)
        if not connected:
            busy = None
        age = max(0, int(time.time() - sampled)) if sampled else None
        counts = {}
        for ap in aps:
            band, _ = frequency_channel(int(ap[1]))
            counts[band] = counts.get(band, 0) + 1
        bands = "  ".join("%s %d" % ({2: "2.4 GHz", 5: "5 GHz", 6: "6 GHz"}[band], count)
                          for band, count in sorted(counts.items()) if band in (2, 5, 6))
        if capturing:
            if self._wifi_view == "stations":
                heard_n = sum(1 for station in clients.values() if station.get("heard"))
                fact = "%d heard, %d only addressed" % (heard_n, len(clients) - heard_n)
            elif self._wifi_view == "handshakes":
                complete = sum(1 for item in handshakes.values() if item.get("state") == "4-way")
                fact = "%d complete (4-way)" % complete
            else:
                fact = bands
            self._wifi_row_end = self._draw_tabs(
                x, y, w, self._wifi_view,
                {"networks": len(aps), "stations": len(clients), "handshakes": len(handshakes)},
                [fact, "%.0f frames/s" % monitor.get("rate", 0.0) if connected else ""])
        else:
            if age is None:
                saved = "no completed scan"
            elif running or error or not connected:
                saved = "Saved scan %ds ago" % age
            else:
                saved = "scanned %ds ago" % age
            parts = ["%d network%s | %s" % (len(aps), "" if len(aps) == 1 else "s", saved), bands]
            summary = join_fit(parts, max(1, w - 2))
            scr.put(x + 1, y, summary, theme.CYAN, maxw=w - 2)
            self._wifi_row_end = x + 1 + len(summary)
        if not connected:
            status, colour = error or "Connecting to AC1200...", theme.WARN if error else theme.YELLOW
        elif capturing and monitor.get("error"):
            status, colour = "Frame capture: " + clean_text(monitor["error"], 200), theme.WARN
        elif capturing and error:
            status, colour = clean_text(error, 200), theme.WARN
        elif capturing:
            where = listen_label(int(hop_mhz) if hop_mhz else 0)
            if not running:
                status, colour = "PAUSED on %s" % where, theme.YELLOW
            elif held:
                status, colour = "HOLDING %s - the hop is stopped" % where, theme.YELLOW
            else:
                status, colour = "LISTENING on %s - %s" % (where, scope or "hopping"), theme.CYAN
            status = fit_listen(status, max(1, w - 2))
        elif running:
            status, colour = "SCANNING - passive scan in progress; saved observations stay listed", theme.YELLOW
        elif error:
            status, colour = "Scan failed: " + clean_text(error, 200), theme.WARN
        elif sampled:
            status, colour = "Last scan: " + (scope or "completed"), theme.YELLOW
        else:
            status, colour = "Waiting for the first passive scan; r scans with the saved scope.", theme.YELLOW
        scr.put(x + 1, y + 1, fit_text(clean_text(status, 400), max(1, w - 2)), colour, maxw=w - 2)
        # The row the table will highlight: a selection that is gone, or was
        # never made, becomes the first row before the block reads its channel.
        if self._wifi_view == "networks":
            chosen = {"mhz": self._wifi_selected[1]} if self._wifi_selected is not None else None
        elif self._wifi_view == "stations":
            self._select_station(self._wifi_station_rows(clients))
            chosen = clients.get(self._station_selected)
        else:
            self._select_handshake(self._handshake_rows(handshakes))
            chosen = handshakes.get(self._handshake_selected)
        selected_mhz = int(chosen["mhz"]) if chosen and chosen.get("mhz") else None
        # A saved scan still has network counts. A disconnected monitor
        # has no current per-channel rates or listening markers to plot.
        plan = self._activity_plan(w, h, aps, selected_mhz, capturing, scope_band) if connected or not capturing else None
        reserved = 2 + plan[1] + plan[2] if plan is not None else 0
        if plan is not None:
            self._draw_activity(x, y + h - reserved, w, plan, live=capturing, busy=busy,
                                listening=listening if capturing and running else (), now=now)
        if self._wifi_view == "stations":
            self._draw_stations(x, y, w, h, aps, clients, handshakes, reserved=reserved)
            return
        if self._wifi_view == "handshakes":
            self._draw_handshakes(x, y, w, h, aps, clients, handshakes, reserved=reserved)
            return
        wide, medium, counted = w >= 96, w >= 75, w >= 52
        if wide:
            header = "%-17s %5s %4s %4s %4s  %-8s %-7s %4s  %s" % (
                "BSSID", "MHz", "ch", "dBm", "BW", "SECURITY", "STD", "STA", "SSID")
        elif medium:
            header = "%-17s %5s %4s %4s %4s  %-8s %4s  %s" % ("BSSID", "MHz", "ch", "dBm", "BW", "SECURITY", "STA", "SSID")
        elif counted:
            header = "%5s %4s %4s %4s  %-8s  %s" % ("MHz", "ch", "dBm", "BW", "SECURITY", "SSID")
        else:
            header = "%4s %4s %3s  %s" % ("MHz", "dBm", "BW", "SSID")
        top, bottom, summary_rows = self._table_rows(y, h, w, has_rows=bool(aps), live=capturing, reserved=reserved)
        visible = max(1, bottom - top)
        self._wifi_page = visible
        identities = [self._wifi_identity(ap) for ap in aps]
        index = identities.index(self._wifi_selected) if self._wifi_selected in identities else 0
        self._wifi_scroll = self._scroll_to(self._wifi_scroll, index, len(aps), visible)
        self._draw_table_head(x, y, w, h, header, "%d/%d" % (index + 1, len(aps)) if len(aps) > visible else "")
        if not aps:
            if capturing:
                empty, hint = "No networks heard yet.", "Beacons arrive as the hop reaches each channel."
            elif sampled:
                empty, hint = "No networks observed in this scan.", "S changes the scope; r scans again."
            elif connected:
                empty, hint = "No networks listed yet.", "r scans with the saved scope."
            else:
                empty, hint = "Survey results unavailable.", "Check the interface in radio diagnostics (i)."
            scr.put(x + 1, top, empty, theme.DIM, maxw=w - 2)
            if visible > 1:
                scr.put(x + 1, top + 1, hint, theme.DIM, maxw=w - 2)
        shown = aps[self._wifi_scroll:self._wifi_scroll + visible]
        self._wifi_table = (x + 1, top, w - 2, tuple(self._wifi_identity(ap) for ap in shown))
        bars = w >= 110
        text_width = w - 12 if bars else w - 2
        bw_colour, security_colour = bw_colours(), security_colours()
        for offset, ap in enumerate(shown):
            bssid, mhz, rssi, width, ssid = ap[0], int(ap[1]), ap[2], ap[3], ap[4]
            info = details.get(self._wifi_identity(ap), {})
            band, channel = frequency_channel(mhz)
            selected = self._wifi_identity(ap) == self._wifi_selected
            level = theme.WHITE if rssi >= -55 else theme.TEXT if rssi >= -75 else theme.DIM
            fg, bg = (theme.SELECT_FG, theme.SELECT_BG) if selected else (level, None)
            security = info.get("security", "")
            if info.get("source") == "monitor":
                stations = str(info.get("clients", 0))
            else:
                stations = "%d*" % info["stations"] if info.get("stations") is not None else "--"
            parts = []
            if medium:
                parts.append(("%-17s " % bssid, fg))
            if counted:
                parts.append(("%5d %4s %4d " % (mhz, channel or "--", rssi), fg))
                parts.append(("%4s" % (width or "--"), fg if selected else bw_colour.get(width, theme.DIM)))
                parts.append(("  %-8s " % clean_text(security or "--", 8),
                              fg if selected else security_colour.get(security, level)))
                if wide:
                    parts.append(("%-7s " % dot11.standard_label(info.get("standards") or ()), fg))
                if medium:
                    parts.append(("%4s " % stations, fg))
            else:
                parts.append(("%4d %4d " % (mhz, rssi), fg))
                parts.append(("%3s " % (width or "--"), fg if selected else bw_colour.get(width, theme.DIM)))
            name = clean_text(ssid or "(hidden)", text_width)
            if info.get("remote_id"):
                name += "  RID " + table_field(remoteid.summary(info["remote_id"]), 30)
            parts.append((" " + name, fg))
            row = top + offset
            if selected:
                scr.fill(x + 1, row, w - 2, 1, " ", fg, bg)
                scr.put(x, row, ">", fg, bg, True)
            cx = x + 1
            for text, colour in parts:
                if cx >= x + 1 + text_width:
                    break
                scr.put(cx, row, ellipsize(text, x + 1 + text_width - cx), colour, bg, selected)
                cx += len(text)
            if bars:
                scr.put(x + w - 10, row, level_bar(rssi), fg if selected else
                        theme.LIME if rssi >= -60 else theme.YELLOW if rssi >= -75 else theme.DIM, bg)
        if summary_rows:
            self._draw_network_summary(x, bottom, w, aps, details, clients, handshakes, busy)

    def _draw_network_summary(self, x, y, w, aps, details, clients, handshakes=None, busy=None):
        """Two rows about the highlighted network, so the table needs no detour."""
        scr = self.scr
        ap = next((ap for ap in aps if self._wifi_identity(ap) == self._wifi_selected), None)
        if ap is None:
            return
        info = details.get(self._wifi_identity(ap), {})
        first = [ap[4] or "(hidden)"]
        if info.get("vendor"):
            first.append(info["vendor"])
        if info.get("security"):
            text = info["security"]
            if info.get("mfp"):
                text += " PMF " + info["mfp"]
            if info.get("wps"):
                text += " WPS"
            first.append(text)
        standard = dot11.standard_label(info.get("standards") or ())
        if standard:
            first.append("%s%s" % (standard, " %dx%d" % (info["streams"], info["streams"]) if info.get("streams") else ""))
        second = []
        # Chain levels and the last frame are not in the table. They lead so a
        # short terminal keeps them and drops the beacon's own report instead.
        chains = dot11.chain_text(info.get("antennas"))
        if chains:
            second.append(chains)
        radio = frame_text(info)
        if radio:
            second.append(radio)
        if info.get("last"):
            second.append("heard %s ago" % age_text(time.time() - info["last"]))
        measured = busy_text(busy_share(busy or {}, int(ap[1]), time.time()))
        if measured:
            second.append("channel " + measured)
        if info.get("stations") is not None:
            count = info["stations"]
            second.append("reports %d station%s, %d%% airtime" % (
                count, "" if count == 1 else "s", info.get("utilisation") or 0))
        if info.get("source") == "monitor":
            members = [station for station in clients.values() if station.get("bssid") == ap[0]]
            heard_n = sum(1 for station in members if station.get("heard"))
            second.append("%d station%s seen (%d heard)" % (len(members), "" if len(members) == 1 else "s", heard_n))
        if info.get("uptime_s"):
            second.append("up %dd %02dh" % (info["uptime_s"] // 86400, info["uptime_s"] % 86400 // 3600))
        if info.get("country"):
            second.append(info["country"])
        if info.get("remote_id"):
            second.append("Remote ID " + remoteid.summary(info["remote_id"]))
        if info.get("dji"):
            second.append("DJI drone ID element")
        hint = dot11.six_ghz_hint(info)
        if hint:
            second.append(hint)
        if info.get("carried_by"):
            second.append("carried by %s" % info["carried_by"])
        if info.get("bss_color") is not None:
            second.append("color %d" % info["bss_color"])
        if info.get("features"):
            second.append(", ".join(list(info["features"])[:4]))
        caught = [item for item in (handshakes or {}).values() if item.get("bssid") == ap[0]]
        if caught:
            second.append("%d handshake%s" % (len(caught), "" if len(caught) == 1 else "s"))
        if not info:
            second.append("no details decoded for this network")
        width = max(1, w - 2)
        scr.put(x + 1, y, clean_text(join_fit(first, width, " · "), 240), theme.VALUE, maxw=width)
        scr.put(x + 1, y + 1, clean_text(join_fit(second, width, " · "), 240), theme.TEXT, maxw=width)

    def _select_station(self, rows):
        """The rows' addresses, after moving a selection that is not among them to the first."""
        addresses = [row["mac"] for row in rows]
        if self._station_selected not in addresses:
            self._station_selected = addresses[0] if addresses else None
            self._wifi_scroll = 0
        return addresses

    def _select_handshake(self, rows):
        keys = [(row["bssid"], row["station"]) for row in rows]
        if self._handshake_selected not in keys:
            self._handshake_selected = keys[0] if keys else None
            self._wifi_scroll = 0
        return keys

    def _draw_stations(self, x, y, w, h, aps, clients, handshakes=None, reserved=0):
        scr = self.scr
        rows = self._wifi_station_rows(clients)
        caught = _by_station(handshakes)
        names = {ap[0]: ap[4] or "(hidden)" for ap in aps}
        addresses = self._select_station(rows)
        wide, medium = w >= 100, w >= 70
        if wide:
            header = "%-17s %4s %5s %6s %4s  %-14s %-20s %-7s %s" % (
                "STATION", "dBm", "MHz", "FRAMES", "AGE", "VENDOR", "NETWORK", "EAPOL", "ASKED FOR")
        elif medium:
            header = "%-17s %4s %5s %4s  %-18s %s" % ("STATION", "dBm", "MHz", "AGE", "NETWORK", "VENDOR")
        else:
            header = "%-17s %4s  %s" % ("STATION", "dBm", "NETWORK")
        top, bottom, summary_rows = self._table_rows(y, h, w, has_rows=bool(rows), live=True, reserved=reserved)
        visible = max(1, bottom - top)
        self._wifi_page = visible
        index = addresses.index(self._station_selected) if self._station_selected in addresses else 0
        self._wifi_scroll = self._scroll_to(self._wifi_scroll, index, len(rows), visible)
        self._draw_table_head(x, y, w, h, header, "%d/%d" % (index + 1, len(rows)) if len(rows) > visible else "")
        if not rows:
            scr.put(x + 1, top, "No stations seen yet.", theme.DIM, maxw=w - 2)
            if visible > 1:
                scr.put(x + 1, top + 1, "A station appears when it transmits, or when its network addresses it.",
                        theme.DIM, maxw=w - 2)
        now = time.time()
        shown = rows[self._wifi_scroll:self._wifi_scroll + visible]
        self._wifi_table = (x + 1, top, w - 2, tuple(row["mac"] for row in shown))
        bars = w >= 110
        text_width = w - 12 if bars else w - 2
        for offset, station in enumerate(shown):
            selected = station["mac"] == self._station_selected
            signal = station.get("signal")
            level = (theme.DIM if signal is None else theme.WHITE if signal >= -55
                     else theme.TEXT if signal >= -75 else theme.DIM)
            fg, bg = (theme.SELECT_FG, theme.SELECT_BG) if selected else (level, None)
            dbm = "%4.0f" % signal if signal is not None else "  --"
            vendor = station.get("vendor") or ("random" if station.get("local") else "--")
            network = names.get(station.get("bssid"), station.get("bssid") or "--")
            if station.get("remote_id") and not station.get("bssid"):
                network = "Remote ID"           # a drone's broadcast: it belongs to no network
            age = age_text(now - station["last"])
            if wide:
                # The furthest exchange heard has its own column: under
                # "ASKED FOR" a state would read as a network name.
                state = (caught.get(station["mac"]) or {}).get("state") or ""
                line = "%-17s %s %5s %6d %4s  %-14s %-20s %-7s %s" % (
                    station["mac"], dbm, station.get("mhz") or "--", station["frames"], age,
                    table_field(vendor, 14), table_field(network, 20), clean_text(state, 7),
                    table_field(", ".join(station.get("probes", ())), 40))
            elif medium:
                line = "%-17s %s %5s %4s  %-18s %s" % (station["mac"], dbm, station.get("mhz") or "--", age,
                                                      table_field(network, 18), table_field(vendor, 20))
            else:
                line = "%-17s %s  %s" % (station["mac"], dbm, clean_text(network, text_width))
            row = top + offset
            if selected:
                scr.fill(x + 1, row, w - 2, 1, " ", fg, bg)
                scr.put(x, row, ">", fg, bg, True)
            scr.put(x + 1, row, ellipsize(line, text_width), fg, bg, selected)
            if bars and signal is not None:
                scr.put(x + w - 10, row, level_bar(signal), fg if selected else
                        theme.LIME if signal >= -60 else theme.YELLOW if signal >= -75 else theme.DIM, bg)
        if summary_rows:
            chosen = next((row for row in rows if row["mac"] == self._station_selected), None)
            head, tail = station_summary(chosen, names, now) if chosen is not None else ([], [])
            if chosen is not None and caught.get(chosen["mac"]):
                item = caught[chosen["mac"]]
                tail.append("%s %s" % (item.get("state") or "EAPOL", " ".join(item.get("messages") or ())))
            width = max(1, w - 2)
            scr.put(x + 1, bottom, clean_text(join_fit(head, width, " · "), 240), theme.VALUE, maxw=width)
            scr.put(x + 1, bottom + 1, clean_text(join_fit(tail, width, " · "), 240), theme.TEXT, maxw=width)

    def _draw_handshakes(self, x, y, w, h, aps, clients, handshakes, reserved=0):
        """EAPOL exchanges. Enter shows the nonce, MIC, key data and PMKID."""
        scr = self.scr
        rows = self._handshake_rows(handshakes)
        names = {ap[0]: ap[4] or "(hidden)" for ap in aps}
        vendors = {station["mac"]: station.get("vendor") or "" for station in clients.values()}
        keys = self._select_handshake(rows)
        wide, medium = w >= 100, w >= 72
        if wide:
            header = "%-8s %-17s %-18s %-14s %6s %4s  %s" % (
                "STATE", "STATION", "NETWORK", "MESSAGES", "REPLAY", "AGE", "dBm")
        elif medium:
            header = "%-8s %-17s %-16s %4s  %s" % ("STATE", "STATION", "NETWORK", "AGE", "MESSAGES")
        else:
            header = "%-8s %-17s  %s" % ("STATE", "STATION", "NETWORK")
        top, bottom, summary_rows = self._table_rows(y, h, w, has_rows=bool(rows), live=True, reserved=reserved)
        visible = max(1, bottom - top)
        self._wifi_page = visible
        index = keys.index(self._handshake_selected) if self._handshake_selected in keys else 0
        self._wifi_scroll = self._scroll_to(self._wifi_scroll, index, len(rows), visible)
        self._draw_table_head(x, y, w, h, header, "%d/%d" % (index + 1, len(rows)) if len(rows) > visible else "")
        if not rows:
            scr.put(x + 1, top, "No EAPOL frames heard yet.", theme.DIM, maxw=w - 2)
            if visible > 1:
                scr.put(x + 1, top + 1, "A handshake is visible only while its channel is heard; hold one with t.",
                        theme.DIM, maxw=w - 2)
        now = time.time()
        shown = rows[self._wifi_scroll:self._wifi_scroll + visible]
        self._wifi_table = (x + 1, top, w - 2, tuple((row["bssid"], row["station"]) for row in shown))
        colours = {"4-way": theme.LIME, "M1-M3": theme.YELLOW, "mixed": theme.YELLOW,
                   "partial": theme.YELLOW, "group": theme.TEXT, "EAP": theme.CYAN}
        for offset, entry in enumerate(shown):
            selected = (entry["bssid"], entry["station"]) == self._handshake_selected
            signal = entry.get("signal")
            level = colours.get(entry.get("state"), theme.TEXT)
            fg, bg = (theme.SELECT_FG, theme.SELECT_BG) if selected else (level, None)
            network = names.get(entry.get("bssid"), entry.get("bssid") or "--")
            age = age_text(now - entry["last"]) if entry.get("last") else "--"
            messages = " ".join(entry.get("messages") or ()) or (entry.get("eap") or ("",))[-1]
            dbm = "%4.0f" % signal if signal is not None else "  --"
            replay = entry.get("replay")
            if wide:
                line = "%-8s %-17s %-18s %-14s %6s %4s  %s" % (
                    clean_text(entry.get("state") or "--", 8), entry["station"], table_field(network, 18),
                    table_field(messages, 14), replay if replay is not None else "--", age, dbm)
            elif medium:
                line = "%-8s %-17s %-16s %4s  %s" % (
                    clean_text(entry.get("state") or "--", 8), entry["station"], table_field(network, 16),
                    age, table_field(messages, 30))
            else:
                line = "%-8s %-17s  %s" % (clean_text(entry.get("state") or "--", 8), entry["station"],
                                           clean_text(network, w - 2))
            row = top + offset
            if selected:
                scr.fill(x + 1, row, w - 2, 1, " ", fg, bg)
                scr.put(x, row, ">", fg, bg, True)
            scr.put(x + 1, row, ellipsize(line, w - 2), fg, bg, selected)
        if summary_rows and self._handshake_selected in keys:
            chosen = rows[index]
            vendor = vendors.get(chosen["station"])
            head = [chosen.get("state") or "seen", names.get(chosen["bssid"], chosen["bssid"])]
            if vendor:
                head.append(vendor)
            if chosen.get("summary"):
                head.append(chosen["summary"])
            tail = []
            if chosen.get("descriptor"):
                tail.append(chosen["descriptor"])
            if chosen.get("flags"):
                tail.append(" ".join(chosen["flags"]))
            if chosen.get("eap"):
                tail.append(chosen["eap"][-1])
            tail.append("%d EAPOL" % chosen.get("count", 0))
            if not chosen.get("heard_station"):
                tail.append("station's EAPOL not heard")
            kept = [name for name, present in (
                ("ANonce", chosen.get("anonce")), ("SNonce", chosen.get("snonce")),
                ("PMKID", chosen.get("pmkids")),
                ("MIC", any(item.get("mic") for item in chosen.get("log") or ())),
                ("key data", any(item.get("key_data") for item in chosen.get("log") or ()))) if present]
            if kept:
                tail.append("kept " + ", ".join(kept))
            width = max(1, w - 2)
            scr.put(x + 1, bottom, clean_text(join_fit(head, width, " · "), 240), theme.VALUE, maxw=width)
            scr.put(x + 1, bottom + 1, clean_text(join_fit(tail, width, " · "), 240), theme.TEXT, maxw=width)

    # ------------------------------------------------------------ Bluetooth
    def _draw_bluetooth(self, x, y, w, h, devices, status, packets):
        """Advertisers heard by the host controller; a passive scan, no connections."""
        scr = self.scr
        rows = self._bluetooth_rows(devices)
        keys = [(row["addr"], row["random"]) for row in rows]
        if self._ble_selected not in keys:
            self._ble_selected = keys[0] if keys else None
            self._ble_scroll = 0
        drones = sum(1 for row in rows if row.get("remote_id"))
        summary = "%d device%s | %d reports" % (len(rows), "" if len(rows) == 1 else "s", packets)
        if drones:
            summary += " | Remote ID: %d" % drones
        scr.put(x + 1, y, summary, theme.CYAN, maxw=w - 2)
        error = status.get("error", "")
        quiet = bluetooth.quiet_seconds(status)
        if error:
            text, colour = "Bluetooth: " + clean_text(error, 200), theme.WARN
        elif quiet:
            # Reports can stop inside the controller while the scan is
            # nominally on; nothing is sent to it to find out.
            text = "QUIET %d s - no reports from the scan on %s; if devices are near it has stopped: restart to scan" % (
                quiet, status.get("controller", "hci"))
            colour = theme.WARN
        elif status.get("running"):
            listening = "LISTENING - passive %s scan on %s" % (
                status.get("scan") or "LE", status.get("controller", "hci"))
            described = " (%s)" % status["description"] if status.get("description") else ""
            phys = ", %s PHY" % status["phys"] if status.get("phys") else ""
            # The controller's name is the first to go, then its PHYs.
            text = next((candidate for candidate in (listening + described + phys, listening + phys, listening)
                         if len(candidate) <= w - 2), listening)
            colour = theme.YELLOW
        else:
            text, colour = "Starting the passive Bluetooth scan...", theme.YELLOW
        scr.put(x + 1, y + 1, fit_text(text, max(1, w - 2)), colour, maxw=w - 2)
        wide, medium = w >= 100, w >= 66
        if wide:
            header = "%-17s %-6s %4s %5s %4s  %-12s %-18s %s" % (
                "ADDRESS", "TYPE", "dBm", "N", "AGE", "VENDOR", "ADVERTISES", "NAME")
        elif medium:
            header = "%-17s %-6s %4s %4s  %-16s %s" % ("ADDRESS", "TYPE", "dBm", "AGE", "ADVERTISES", "NAME")
        else:
            header = "%-17s %4s  %s" % ("ADDRESS", "dBm", "NAME")
        scr.put(x + 1, y + 2, header, theme.LABEL, None, True, maxw=w - 2)
        top = y + 3
        if h >= 12:
            scr.hline(x + 1, top, w - 2, "─", theme.GRID)
            top += 1
        bottom = y + h - 1
        visible = max(1, bottom - top)
        self._ble_page = visible
        index = keys.index(self._ble_selected) if self._ble_selected in keys else 0
        self._ble_scroll = self._scroll_to(self._ble_scroll, index, len(rows), visible)
        if not rows:
            scr.put(x + 1, top, "No advertisers heard yet." if status.get("running") else
                    "No Bluetooth devices listed.", theme.DIM, maxw=w - 2)
        now = time.time()
        shown = rows[self._ble_scroll:self._ble_scroll + visible]
        self._ble_table = (x + 1, top, w - 2, tuple((row["addr"], row["random"]) for row in shown))
        bars = w >= 118
        text_width = w - 12 if bars else w - 2
        for offset, device in enumerate(shown):
            selected = (device["addr"], device["random"]) == self._ble_selected
            age = now - device.get("last", now)
            level = theme.WHITE if age < 3 else theme.TEXT if age < 15 else theme.DIM
            if device.get("remote_id"):
                level = theme.WARN
            fg, bg = (theme.SELECT_FG, theme.SELECT_BG) if selected else (level, None)
            kind = bluetooth.ADDRESS_KINDS.get(device.get("address_kind", ""), "rnd" if device["random"] else "pub")
            advert = device.get("kind") or ""
            if device.get("remote_id"):
                advert = "RID " + remoteid.summary(device["remote_id"])
            name = clean_text(device.get("name") or "", text_width)
            rssi = device.get("rssi", -127.0)
            if wide:
                count = device.get("count", 0)
                line = "%-17s %-6s %4.0f %5s %4s  %-12s %-18s %s" % (
                    device["addr"], kind, rssi, count if count < 100000 else "%dk" % (count // 1000),
                    age_text(age), table_field(device.get("vendor") or "--", 12), table_field(advert or "--", 18), name)
            elif medium:
                line = "%-17s %-6s %4.0f %4s  %-16s %s" % (
                    device["addr"], kind, rssi, age_text(age),
                    table_field(advert or device.get("vendor") or "--", 16), name)
            else:
                line = "%-17s %4.0f  %s" % (device["addr"], rssi, name or table_field(advert or device.get("vendor") or "", 20))
            row = top + offset
            if selected:
                scr.fill(x + 1, row, w - 2, 1, " ", fg, bg)
                scr.put(x, row, ">", fg, bg, True)
            scr.put(x + 1, row, ellipsize(line, text_width), fg, bg, selected)
            if bars:
                scr.put(x + w - 10, row, level_bar(rssi), fg if selected else
                        theme.LIME if age < 3 else theme.DIM, bg)
        # What the list is, not how to use it: the key bar names the controls.
        position = "%d/%d" % (index + 1, len(rows)) if rows and len(rows) > visible else ""
        scr.put(x + 1, y + h - 1, fit_variants(
            ([[position, "advertisers only; private addresses change"]] if w >= 60 else [])
            + [[position, "advertisers only"]], w - 2), theme.DIM, maxw=w - 2)

    # ------------------------------------------------------------- spectrum
    @staticmethod
    def _lora_text(summary) -> str:
        """Short chirp status for the frame title; empty when nothing recent."""
        if not summary or time.time() - summary.get("last", 0.0) > 30.0:
            return ""
        return lora.describe(summary)
