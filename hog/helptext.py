# SPDX-License-Identifier: GPL-3.0-or-later
"""Explanatory help prose; bindings are generated from actions, never copied here."""
from __future__ import annotations

import re
import textwrap

from . import theme

SPECTRUM_NOTES = (
    "Levels are relative dB, not calibrated dBm.",
    "? labels are band, width, grid and shape candidates, not decoded identities.",
    "Spectrum width does not establish voice traffic or a drone.",
    "No matching label does not rule out a protocol.",
    "The panorama cursor is remembered for each band.",
    "Click or drag the plot to tune; the wheel steps the receiver's tuning increment.",
)
C5_NOTES = (
    "The C5 panorama is swept on the device and stitched on the host. Manual gain selects a PHY table index.",
    "VTX: grayscale preview, no audio. RF snapshot is measured before streaming.",
    "Channels: occupancy counts spectra above the noise floor + 8 dB.",
    "Signals and channel power need spectrum mode; BLE uses the packet catcher.",
    "Stepping survey channels from both bands selects 2.4 GHz. Radio country limits channels.",
    "Scanning all channels at 1500 ms dwell can take over a minute.",
    "Radio diagnostics briefly stop streams while querying status.",
)
# What the standalone table draws under its rows; the companion's list has no bars.
AC1200_TABLE_NOTE = (
    "The bars under the table count the networks on each channel of the highlighted network's band in the last scan. "
    "They are not channel power.")
ACTIVITY_NOTE = (
    "ACTIVITY is the frames decoded per second of listening on each channel of the highlighted row's band, on a "
    "logarithmic scale that tops out at 1000. The rows under it keep one line a second, newest on top, in the "
    "spectrum waterfall's colours. It is decoded traffic, not channel power: a channel listened to in silence is "
    "drawn faintly, and one the hop no longer visits is left blank. The lit band under the bars marks the channels "
    "being listened to now.")
AC1200_NOTES = (
    "AC1200 shows decoded Wi-Fi advertisements from passive scans, with driver RSSI in dBm.",
    "BW is the advertised channel width in MHz when available; -- means unknown. It is not a measured spectrum width.",
    "One scan runs at startup. r scans again; results stay visible between scans.",
    "S chooses band and channel. Country rules limit the channels. The driver times its scans itself and does not use the requested dwell; the last scan's line says how long it took.",
    "SECURITY, STD and STA are what each network advertises; STA with * is the station count the network reports about itself.",
    "Enter opens the highlighted network's details. t scans only its channel; t again scans the whole scope.",
    "4 lists Bluetooth LE advertisers heard by the card's own controller: a passive scan through a sudo -n relay that never pairs or connects. Private addresses change, so one device can appear as several rows.",
    "2.4, 5 and 6 GHz channel numbers overlap; MHz identifies the band unambiguously.",
    "The scan preserves interface mode and network configuration; it does not associate with a network.",
    "No raw I/Q or FFT is available through this driver. Stations need --monitor or the snapshot session (tools/mediatek_session.py); spectrum and video need the snapshot session.",
    "A quiet scan means no advertisements observed in that scan's scope, not an empty RF band.",
)
_MONITOR_READING = (
    "Levels are the receiver's level for each sender's own frames, in dBm. The highlighted row's summary shows the receive-chain levels and the last frame's PHY; Enter has the rest of the beacon and of a station's own association elements. A station's -- means only its network addressed it.",
    "Tab cycles networks, stations and EAPOL handshakes. A handshake row keeps the EAPOL-Key fields heard for that station: messages, replay counter, descriptor, flags, nonces, MICs, key data and PMKIDs. Encrypted key data is stored as received. Nothing is transmitted to cause an exchange.",
    "t holds the selected row's channel so its stations and handshakes fill in; t again resumes hopping. S chooses band, channel and dwell per tuning.",
    ACTIVITY_NOTE,
    "\"channel N % busy\" is the chip's own receiver-busy counter over the selected network's tuning, about the last five visits. It rises with any transmission there, decoded or not. It does not run on 2.4 GHz, so nothing is shown there. The radio panel (i) lists the busiest tunings, the chip temperature and how many frames failed their checksum.",
    "A network that another network's beacon carries has no beacon of its own and is listed with that network's channel and level. \"points to 6 GHz\" is what a beacon's neighbor report names, not something heard. A drone sending Remote ID in Wi-Fi NAN frames is a station row marked Remote ID.",
)
_MONITOR_LIMITS = (
    "No raw I/Q or FFT is available in this mode. Spectrum and video need the snapshot session (tools/mediatek_session.py), whose driver stops below 6 GHz.",
    "Not hearing a network or station proves nothing: the hop may have been on another channel, or the frame was not demodulated.",
    "hog sends no frame. One unconfirmed report says this chip radiates a short burst when it retunes in monitor mode; holding a channel with t does not retune.",
    "4 lists Bluetooth LE advertisers heard by the card's own controller: a passive scan through a sudo -n relay that never pairs or connects. The scan starts with the listen. An idle controller stops answering after about two minutes, and Linux then resets the USB device, which drops this interface. Private addresses change, so one device can appear as several rows.",
)
AC1200_MONITOR_NOTES = (
    "AC1200 in monitor mode (--monitor) listens continuously: it hops the 2.4, 5 and 6 GHz control channels (80 MHz blocks where they exist) and lists networks, stations and EAPOL handshakes from received frames.",
    *_MONITOR_READING,
    "This session took the interface into monitor mode; managed mode and NetworkManager state are restored on exit. The interface had to be unassociated first. Nothing is transmitted, associated or connected.",
    *_MONITOR_LIMITS,
)
# The same receiver reached with F3 from an AIO v2 or C5 session: monitor mode
# lasts as long as the selection, not the session.
AC1200_ROUTE_NOTES = (
    "AC1200 selected as a receiver listens in monitor mode: it hops the 2.4, 5 and 6 GHz control channels (80 MHz blocks where they exist) and lists networks, stations and EAPOL handshakes from received frames.",
    *_MONITOR_READING,
    "Selecting this receiver took the interface into monitor mode; F3 or exit restores managed mode and NetworkManager state. The interface had to be unassociated first. Nothing is transmitted, associated or connected.",
    *_MONITOR_LIMITS,
    "2 selects the next band and the receiver that owns it. A 2.4, 5 or 6 GHz band that lands here narrows the hop to it; S widens the scope again.",
    "The other receivers stay closed while this one listens, and the tables keep what they heard for the next visit; entries still expire by age.",
    "The Bluetooth scan continues after F3 leaves, so the controller does not idle-reset the card before the next visit. A session that never selects the card sends the controller nothing.",
)
AC1200_ROUTE_COMPANION_NOTE = (
    "F3 also reaches the AC1200 itself: it leaves scan duty for monitor mode and lists networks and stations live on 2.4, 5 and 6 GHz. "
    "A scan still in flight has to finish first; switching away restores managed mode.")
DUAL_RADIO_NOTES = (
    "AIO v2 and AC1200 run independently. Wi-Fi scans do not retune or pause AIO spectrum, audio or aircraft reception.",
    "The companion stays idle at startup unless --survey requests a scan. Cached networks remain readable.",
    "W opens the AC1200's network list over the current AIO view; everything Wi-Fi is done there. r scans again, S changes the scan scope, and t scans only the selected network's channel until t widens it again.",
    "The network list refreshes when a completed scan is painted. Enter opens the selected network's details; Esc returns to the list.",
    "Wi-Fi failures leave AIO reception running and preserve the last completed scan with its age.",
)
C5_WIFI_NOTES = (
    "C5 and AC1200 run independently. Wi-Fi scans do not retune or pause C5 spectrum, BLE or video reception.",
    "The companion stays idle at startup unless --survey requests a scan. 5 scans with AC1200 and S changes the scan scope. W opens its network list, where r scans again and t scans only the selected network's channel until t widens it again.",
    "Enter on a network opens its details; Esc returns to the list. Wi-Fi errors preserve C5 reception and the last completed scan with its age.",
)
ROUTED_RADIO_NOTES = (
    "The selected receiver acquires spectra; inactive receivers stay idle.",
    "An explicit Wi-Fi scan releases AC1200 snapshot ownership first, then restores the requested receiver after the scan finishes.",
    "AIO reception can continue during an explicitly requested AC1200 survey. Selecting AC1200 for I/Q waits for confirmed scan completion.",
    "Saved Wi-Fi observations remain readable between scans; their timestamp is the last completed survey.",
)
MEDIATEK_NOTES = (
    "Each capture is one frozen ring. Gaps between snapshots can hide short transmissions.",
    "L switches the LIVE and panorama FFT between lanes 0 and 1 at 80.0032 MS/s. It clears traces and trigger.",
    "Levels are uncalibrated 14-bit dBFS. They are not C5 gain indices or calibrated dBm.",
    "LIVE n cycles FFT sizes up to 8192 points (32768 with ABI 2). v averages only blocks that fit one ring.",
    "c saves one CS16 ring with SigMF metadata. l selects lane 0, 1 or both. It is not a continuous recording.",
    "In the capture panel with ABI 2, n selects 8192 or 32768 samples per lane. b selects 80, 40 or 20 MHz. Narrower channels halve the sample rate.",
    "The experimental driver must open idle in snapshot-only mode; stock drivers cannot provide this data.",
    "The 5 GHz panorama stitches fifteen 60 MHz tiles, one snapshot each, from 5035 to 5935 MHz; LIVE shows one 80 MHz snapshot.",
    "2.4 GHz (driver ABI 2) stitches two 40 MHz tiles from 2402 to 2482 MHz; the channel is widened for each capture, which takes about a quarter of a second.",
    "Wi-Fi (5) hops the control channels and lists networks, stations and EAPOL handshakes from monitor frames; t holds one channel. A station's level is that of its own frames; -- means only its network addressed it. A handshake keeps its nonce, MIC, key data and PMKID.",
    ACTIVITY_NOTE,
    "Bluetooth (4) lists advertisers heard by the card's own controller in a passive scan; a controller cannot see connections.",
    "Video (6) measures line sync in each 410 microsecond capture and shows the sampled lines in arrival order. A capture has no usable time stamp, so there is no picture.",
    "2.4 GHz captures are tested for LoRa chirps. ELRS? needs chirps on four or more of its channels and remains an inference.",
    "Selectable gain is unavailable: captures run under the chip's AGC.",
    "With an AIO v2 detected, --radio mediatek registers both receivers: frequency entry and band keys choose the receiver; the previous one stops first.",
    "Automatic routes must be validated on the adapter. Wi-Fi scan bands do not establish raw-I/Q coverage.",
)
AIO_NOTES = (
    "Audio modes require aplay. The default 1090 MHz aircraft source requires readsb.",
    "Presets: FM, airband, 2m, 70cm, 863-870 MHz.",
    "FM: mono, 50 us de-emphasis; RDS decoded; no stereo audio.",
    "AM/NFM: analog voice only; no digital or encrypted speech. Tunes 29.05-1740 MHz.",
    "USB/LSB/CW tune 0.35-1740 MHz, so the 250 kHz LO offset stays inside 0.1-1740. They skip 28.8 up to 29.05 MHz, where that offset would change the HF path. The path follows the dial. USB and LSB pass 300-2700 Hz on one side of the dial. CW hears the dial carrier as a 700 Hz tone in a 500 Hz filter. Carrier tracking stays on AM and NFM.",
    "Broadcast FM audio uses 87.5-108 MHz. P opens Krakow presets. Names are saved labels.",
    "--airband MHz sets the aircraft-mode listening channel at startup.",
    "NFM: a CTCSS tone under the speech is shown when detected (no DCS).",
    "0.1-1740 MHz; HF uses direct sampling below 28.8 MHz.",
    "HF direct sampling bypasses tuner gain and the tuner IF filter; the selected filter returns with the tuner.",
    "b steps the tuner IF filter in live spectrum: auto, 350 kHz, 700 kHz, 1.2, 1.7 and 2.43 MHz. Auto follows the sample rate. These are nominal R820T/R860 steps, not calibrated widths.",
    "FM, AM, NFM, USB, LSB and CW start at 1.2 MHz, because the LO sits 250 kHz off the channel. A narrower live step is kept and restored with the live spectrum. Panorama, aircraft decoding and the airband scan stay on the sample-rate filter.",
    "Auto gain: hog steps the tuner from the I/Q level on continuous streams (the title shows auto xx dB); snapshot modes use the hardware AGC.",
    "AFC: AM and NFM tune digitally onto their carrier. USB, LSB and CW keep a fixed offset and do not track a carrier. Measured offsets estimate the receiver's ppm error, shown in radio diagnostics.",
    "Voice WAV recordings skip closed squelch.",
    "o is the fraction of bins at or above the noise floor + 8 dB over eight seconds. Levels stay uncalibrated dBFS.",
    "WAV filenames use host local time. SigMF core:datetime uses host UTC. Both name that clock and record a fresh gpsd fix when one exists. hog does not start gpsd.",
    "Use --radio ac1200 for passive Wi-Fi surveys and the Bluetooth device list; its snapshot session adds 2.4 and 5 GHz spectrum, stations and video sync.",
    "Startup: --serial SERIAL, --ppm N; --list-devices.",
)
AIRCRAFT_NOTES = (
    "Click a list row, map arrow or caption to select it; the wheel selects rows.",
    "F searches every report at the displayed time. Space separates terms. Tab shows saved addresses.",
    "H searches five minutes of recordings. Right in F keeps your query and searches history. Left returns to the frame.",
    "History shows the latest matching frame per contact and source. -TIME is the replay offset. Enter jumps there.",
    "Tab in history shows only watched reports. Press \\ in replay to return to live reception.",
    "DB marks registration and type from a local tar1090 database. These labels may be out of date.",
    "MIL means a database flagged this ICAO address as military. Enter shows the source. Search F or H for MIL.",
    "* toggles a watch on the selected address. With no matches, type a full address and press * to watch it.",
    "Watched addresses survive restart. The l log records LIVE WATCH arrivals even during replay.",
    "Squawk 7500/7600/7700, a broadcast emergency status and IDENT are highlighted and logged as sent.",
    "Arrows mark a reported climb or descent of at least 128 ft/min.",
    "Traffic, traffic: new contact. Clear of conflict: contact left the live list.",
    "Cues need aplay and use the audio volume/mute; list changes only, no collision assessment.",
    "Missing values sort last; unknown flight status stays unknown.",
    "Map and range need GPS or --receiver-lat/--receiver-lon.",
    "A GPS fix opens the map until you choose a view. ACARS alone uses the list.",
    "~ marks a position estimate, up to 15 s; details use observations. Plane orientation uses ground track.",
    "Click the map timeline to seek; aircraft history and selected trails keep up to five minutes in RAM.",
    "Reception continues during aircraft-history replay; gaps stay gaps. This history is separate from airband audio replay.",
    "Aircraft decoding pauses while listening to airband on the same tuner.",
    "u opens sources. Enter holds a named source. End selects the scan row. Left/Right sets seconds per visit.",
    "Space or a checkbox click edits the scan. Use a for all or none. Enter saves, Esc cancels. i lists channels.",
    "Scans try each selected preset, then revisit + presets sooner. + means aircraft heard on the last completed visit.",
    "Contacts and fixes last 60 s plus one dwell per checked source when scanning. LAST FIX shows the observed position age.",
    "Scans skip missing helpers and Glider without an RX fix. Press 7 to retry failed decoders.",
    "1090 MHz uses readsb for Mode S and ADS-B. H searches recent reports across sources.",
    "Voice beside a live VDL2 contact means a CPDLC channel assignment. Enter then L tunes the AM carrier.",
    "ADS-B has no voice channel. L from the main view keeps your listening frequency. Try p for presets or s to scan.",
    "S shows anonymous Mode A/C replies. A code can represent altitude or squawk.",
    "Glider needs GPS or manual coordinates and an accurate clock. ACARS uses @registration.",
    "For optional decoders run python3 tools/build_aircraft.py once.",
    "-- means unavailable. Age counts from the last message. A held source expires messages and fixes separately at 60 s.",
    "Other fields expire in the decoder. Signal is relative dBFS, not calibrated dBm.",
    "STALE means no fresh decoder telemetry for five seconds.",
    "Range/bearing use the receiver and last position; spherical ground distance, not slant range.",
    "Look direction assumes a sea-level receiver; reported altitude, not an observation.",
    "Statistics and coverage count this session's live reports; --aircraft-log FILE keeps sightings.",
    "The map is not a navigation chart.",
)
AIRBAND_NOTES = (
    "Names are saved labels, not station identifications from received audio.",
    "Reloading channel JSON keeps the last good list on error.",
    "Activity and speech scans cover 118-137 MHz. Speech scan needs optional WebRTC.",
    "Selecting activity or speech scan switches the scan strategy. Tuning a carrier stops the scan.",
    "Reply wait cycles through 1/3/5/10 seconds (default 3). Wait follows squelch, or VAD speech in speech scan; a new stream restarts it.",
    "Click a displayed hit or bracketed control to use it.",
    "Hits: > tuned, x locked out; age is time since the scan heard it.",
    "Squelch at 0 dB monitors audio. WAV recording skips closed squelch.",
    "The rolling voice buffer is on by default and keeps up to five minutes in RAM.",
    "Replay plays a saved buffer segment, then returns live; reception and WAV recording continue.",
    "Buffer time counts received audio, including closed squelch; scan and reception gaps are omitted.",
    "The channel and signal readings describe reception; replay may contain earlier channels.",
    "Turning the buffer off clears it. Retunes and closing listening keep it; leaving aircraft mode clears it.",
    "Automatic gain steps the tuner on this stream. AFC tunes the channel digitally onto its carrier; the reading is the applied offset.",
    "Pausing reception stops replay; rewind also works while paused.",
    "Ending listening stops audio replay and resumes the selected aircraft decoder.",
    "Reports keep aging while listening.",
    "Scan hits are channels heard above squelch; they do not identify a station.",
    "Speech scan confirms probable voice; weak calls can be missed.",
    "Calls outside the current window or during a hold can be missed.",
    "121.500 MHz is the emergency channel; routine traffic is rare.",
    "Enter carrier frequencies for 8.33 kHz channels, e.g. 127.833333.",
)


BADGE_NOTES = (
    "The badge is a Pimoroni Badger 2040 W paired with this uConsole over USB (tools/badger_install.py --run). It shows the pictures hog draws for its e-paper and reports its five buttons; the terminal and the badge drive the same session.",
    "b starts and stops the link without leaving hog. Started, hog listens on TCP and UDP port 47873 and puts a Wi-Fi network of its own on the air on a radio that has no network, including an idle AC1200; a scan, the Wi-Fi receiver or Bluetooth borrows that card and the network pauses until the card is free. --badge-ap names the radio or switches that off. Stopped, the radio goes back to what it was doing.",
    "Link: connected, asleep (the badge said goodbye until its next picture; late when it did not come back) or waiting. Signal and battery are the badge's own reports: the battery is a lithium cell's charge at the voltage it measures, good to about a tenth.",
    "Network names hog's own network and the radio it is on, or why it is not on the air. A badge that was also given a shared network connects over that one meanwhile.",
    "The picture interval and the white background are kept for later sessions, with the badge's map range. Sleep between pictures is kept by the badge, which has to know it when it wakes without hog.",
    "The header shows the badge beside the uConsole's battery while the link runs: its level, asleep, or -- when no badge is connected.",
    "The link is not encrypted or authenticated beyond the network's password: whoever is on that network can see the pictures and press the badge's buttons.",
)


def wrap(lines, width):
    """Wrap text and headings without clipping any explanatory paragraph."""
    return wrap_layout(lines, width)[0]


def wrap_layout(lines, width, *, indent=False):
    """Track non-space source offsets so a match survives wrapping and resizing."""
    result, origins = [], []
    for index, line in enumerate(lines):
        value, colour = line if isinstance(line, tuple) else (line, None)
        offset = 0
        # A hanging indent marks continuation lines. Never split a long
        # option or frequency that fits when given the full column.
        inset = "  " if indent and colour is None and all(len(w) <= width - 2 for w in value.split()) else ""
        for part in textwrap.wrap(value, max(1, width), break_on_hyphens=False, subsequent_indent=inset) or [""]:
            result.append((part, colour) if colour is not None else part)
            origins.append((index, offset))
            # Whitespace disappears at wrap boundaries; count only the source
            # characters that survive wrapping, including split long words.
            offset += len(''.join(part.split()))
    return result, origins


def matches(lines, query):
    """Literal hits in reading order, measured in the same offsets as wrap_layout."""
    words = query.split()
    if not words:
        return []
    pattern = re.compile(r"\s+".join(map(re.escape, words)), re.IGNORECASE)
    length = sum(map(len, words))
    hits = []
    for index, line in enumerate(lines):
        text = line[0] if isinstance(line, tuple) else line
        end = offset = 0
        for hit in pattern.finditer(text):
            offset += len("".join(text[end:hit.start()].split()))
            hits.append((index, offset, offset + length))
            offset += length
            end = hit.end()
    return hits


def highlight(scr, x, y, text, offset, hit):
    """Highlight just the part of the match in this column, excluding padding."""
    _, start, end = hit
    left = right = None
    for i, char in enumerate(text):
        if offset >= end:
            break
        if not char.isspace():
            if offset >= start:
                if left is None:
                    left = i
                right = i + 1
            offset += 1
    if left is not None:
        scr.put(x + left, y, text[left:right], theme.SELECT_FG, theme.SELECT_BG, True)


def columns(lines, width):
    """Balance a wide help body into two independently readable columns."""
    return column_layout(lines, width)[0]


def sections(lines):
    """A title immediately followed by a group heading makes one stop."""
    result = []
    for index, line in enumerate(lines):
        if isinstance(line, tuple):
            start = result.pop()[0] if index and isinstance(lines[index - 1], tuple) else index
            result.append((start, line[0]))
    return result


def column_layout(lines, width):
    """Return rendered rows and each column's (source line, text offset)."""
    body = max(1, width - 10)
    if width < 110:
        rows, origins = wrap_layout(lines, body, indent=True)
        return rows, [(origin,) for origin in origins]
    gap = " │ "
    column = (body - len(gap)) // 2
    wrapped, origins = wrap_layout(lines, column, indent=True)
    split = (len(wrapped) + 1) // 2
    # Prefer a new section or paragraph at the top right. Moving the break
    # by one row keeps both columns visible even on a four-row help page.
    if split + 1 < len(wrapped):
        headings = {start for start, _ in sections(lines)}

        def boundary(row):
            line, offset = origins[row]
            return 0 if offset else 2 if line in headings else 1

        if boundary(split + 1) > boundary(split):
            split += 1
    left, right = wrapped[:split], wrapped[split:]
    rows, row_origins = [], []
    for index, first in enumerate(left):
        second = right[index] if index < len(right) else ""
        a, ac = first if isinstance(first, tuple) else (first, theme.OVERLAY_FG)
        b, bc = second if isinstance(second, tuple) else (second, theme.OVERLAY_FG)
        rows.append([(a.ljust(column), ac), (gap, theme.GRID), (b, bc)])
        row_origins.append((origins[index],) +
                           ((origins[split + index],) if index < len(right) else ()))
    return rows, row_origins


def key_names(keys):
    names = {'/': 'Slash', 'CTRL-C': 'Ctrl-C', 'CTRL-L': 'Ctrl-L', 'CTRL-U': 'Ctrl-U',
             'ENTER': 'Enter', 'ESC': 'Esc', 'TAB': 'Tab', 'SHIFT-TAB': 'Shift-Tab', 'DELETE': 'Delete',
             'SPACE': 'Space', 'BACKSPACE': 'Backspace', 'LEFT': 'Left', 'RIGHT': 'Right',
             'UP': 'Up', 'DOWN': 'Down', 'PGUP': 'PgUp', 'PGDN': 'PgDn', 'HOME': 'Home', 'END': 'End'}
    if keys == tuple('12345678'):
        return '1-8'
    if keys == tuple('0123456789.'):
        return '0-9 / .'
    return ' / '.join(names.get(key, key) for key in keys)


def control_lines(context, *, exclude=(), headings=True):
    """Describe accepted keys, including shortcuts hidden from compact menus."""
    from . import actions
    result = []
    controls = tuple(action for action in actions.eligible_actions(context)
                     if action.identity not in exclude)
    if headings:
        # Start with this mode and its controls. Leave the other launchers
        # in the same section, after the controls the operator can use now.
        current = (actions.active_workflow(context.profile.key, context.mode, context.profile)
                   if context.owner == "main" else None)

        def order(item):
            if item.group == current:
                if item.launch:
                    return (-1 if actions.value(item.active, context) else 2), item.order
                if not item.visible(context):
                    return 1, item.order
            return 0, item.order

        groups = [(group, sorted((item for item in controls if item.group == group), key=order))
                  for group in sorted(actions.GROUP_ORDER, key=lambda group: group != current)]
    else:
        # A panel has a short list of its own. Lead with its controls, so
        # the first compact page does more than explain how to open help.
        groups = [(None, sorted(controls, key=lambda item: item.identity == 'help'))]
    for group, items in groups:
        if group and items:
            result.append((group.upper(), theme.OVERLAY_TITLE))
        for action in items:
            rendered = action.present(context)
            result.append('%s: %s. %s' % (key_names(action.keys), rendered.label, action.explain(context)))
    return result


def context_lines(context, *, care=None):
    """Controls for a workflow plus the evidence needed to interpret its display."""
    from dataclasses import replace
    from . import actions
    contextual = context.owner not in ('airband', 'frequency', 'help')
    lines = []
    if context.owner == 'sarge' and care is not None:
        lines += [('SARGE CONTROLS  Shift-Tab care', theme.OVERLAY_TITLE)]
    elif contextual and context.owner != 'main':
        lines += [(context.owner.replace('_', ' ').upper() + ' CONTROLS', theme.OVERLAY_TITLE)]
    lines += control_lines(context, exclude=actions.GLOBAL_IDENTITIES if contextual else (),
                           headings=not contextual or context.owner == 'main')
    if context.owner == 'main' and lines:
        # Leave three of the four compact help rows for the first command.
        lines[0] = (context.mode + ' CONTROLS  ' + lines[0][0], theme.MENU_HOT)
    if context.owner in ('features', 'feature_search'):
        # The menu's own section already lists help; global controls follow
        # once under help navigation, as for every other contextual panel.
        lines += [('UNDERLYING WORKFLOW', theme.OVERLAY_TITLE)]
        lines += control_lines(replace(context, owner='main'), exclude=(*actions.GLOBAL_IDENTITIES, 'help', 'menu.find'))
    if contextual:
        lines += [('HELP NAVIGATION', theme.OVERLAY_TITLE)]
        lines += control_lines(replace(context, owner='help'), headings=False)
    lines += [('NOTES', theme.OVERLAY_TITLE)]
    if context.owner == 'sarge':
        lines += ["Sarge asks for care in his speech bubble. Only time in the window drains needs.",
                  "Tending a need at two points or lower earns bond. Ear scratches are free.",
                  "During a hunt, pick 1, 2 or 3, or press p to cancel. Esc closes the window."]
    elif context.owner == 'elrs':
        if context.elrs_transport == 'pocket-usb':
            lines += ["Pocket USB uses one data cable to the top USB-C data port and reviewed CRSF USB trainer firmware. USB joystick mode sends controls in the opposite direction.",
                      "Set --elrs-transport pocket-usb --elrs-port PATH, then connect explicitly with c. Bind and configure ELRS on the handset; this transport sends no module ping or bind command.",
                      "Remove props. Verify channel order, inversions, endpoints and trainer replacement/mixing. Output requests neutral sticks, minimum throttle and low auxiliary channels; handset mixes decide which channels it controls.",
                      "Keep ARM on a verified physical switch. Low AUX requests cannot disarm a handset-owned ARM channel. Use a physical hold-to-enable trainer switch and measure pilot takeover while frames are still arriving.",
                      "TX counts host writes only. A USB telemetry mirror is optional; missing telemetry is not a serial failure. Incoming data does not acknowledge trainer acceptance, aircraft identity or motor state.",
                      "Measure fallback throttle and ARM on stopped frames, host failure and USB loss. d stops trainer frames; it does not land. Errors require explicit reconnect."]
        else:
            lines += ["The module bridge needs a separate 2.4 GHz ELRS transmitter and a compatible bidirectional CRSF USB bridge. The C5 spectrum firmware cannot send ELRS.",
                      "Set --elrs-port PATH, then connect explicitly with c. A module's USB socket may support flashing only; ordinary UART wiring is not automatically a half-duplex CRSF bridge.",
                      "Remove props and verify AETR channel order with AUX1 ARM-high before connecting. Output stays at neutral sticks, minimum throttle and AUX1 low; there is no arming or flight control.",
                      "Put the receiver in bind mode before pressing b. A transmitted bind request is not proof of pairing or drone identity."]
        lines += ["Missing telemetry remains not received. Each received field carries its own age; STALE means the value is retained without fresh evidence.",
                  "The stock Air65 II has no supported automatic takeoff or landing here. ELRS telemetry alone provides no measured height or position control.",
                  "Esc closes this panel and keeps the link running. d disconnects; exiting the application also closes the link."]
    elif context.owner in ('mesh', 'mesh_read', 'mesh_radio', 'mesh_message', 'mesh_nodes', 'mesh_node', 'mesh_report'):
        lines += ["In the F6 inbox, c connects to the node. Tab shows its endpoint, channels and LoRa readback.",
                  "n lists nodes. Online means heard within two hours. Enter shows the node's telemetry and m addresses a DM to it.",
                  "In a peer's details, t selects a telemetry report. Enter requests it. A peer can only return reports its firmware and sensors support.",
                  "Enter reads the selected message. In the reader, m opens a draft to its channel or direct-message peer.",
                  "Home follows the newest inbox row. Esc returns to the receiver while the inbox keeps listening.",
                  "Queued records a local submission. Relayed means a mesh repeat was acknowledged. Delivered means the addressed node acknowledged the DM. Open a failed message for its routing error.",
                  "Tab switches between text and recipient. Ctrl-U clears the active field. Choose a listed channel to broadcast, or enter a node ID such as !1234abcd for a direct message.",
                  "In LoRa settings, arrows stage changes, Enter writes them and Esc discards them. Reconnect to read the node's settings after a write."]
    elif context.owner == 'badge':
        lines += list(BADGE_NOTES)
    elif context.wifi_enabled and context.owner in ('survey', 'aps'):
        lines += [note.replace("One scan runs at startup.", "Use --survey to scan at startup.") for note in AC1200_NOTES]
    elif context.owner == 'aircraft_source':
        lines += ["* marks the tuned preset. + means it heard aircraft on its last completed visit.",
                  "End goes to the scan row. Press i there to review the checked sources.",
                  "To scan ADS-B and VDL2 from a full list, press a, Home, Space, Down, Space, Enter.",
                  "Checkboxes choose presets. The channels within each preset run together.",
                  "Missing decoders and Glider without a receiver position sit out the scan.",
                  "Install readsb for ADS-B. Run python3 tools/build_aircraft.py for the other helpers.",
                  "Return to aircraft and press 7 to retry failed decoders."]
    elif context.owner == 'airband':
        lines.append(context.aircraft_radio.tuning + " decoding pauses while listening.")
        lines += list(AIRBAND_NOTES)
    elif context.mode == 'ADSB' or context.owner in ('aircraft', 'aircraft_stats'):
        lines += list(AIRCRAFT_NOTES)
    elif context.mode == 'DATA':
        lines += ["I opens DATA. Left/Right changes preset and f enters MHz.",
                  "144-148 MHz selects 1200 baud AX.25 UI. Try 144.8 MHz for APRS.",
                  "161.975, 162 or 162.025 MHz reads both marine AIS channels together.",
                  "310-320, 433-435, 863-870 and 902-928 MHz use rtl_433 for sensors.",
                  "Space pauses reception. Scroll with Up/Down or the wheel. Backspace returns to the newest report.",
                  "Reports stay in RAM. Retuning clears the list."]
    elif context.mode == 'TETRA':
        lines += ["A CRC-valid sync burst supplies the network codes. SYSINFO can supply the main downlink.",
                  "Tune one downlink with f. Only confirmed clear speech on this carrier reaches the speaker.",
                  "Use g/G for gain, T to retry the helper and 3 to return to live spectrum."]
    elif context.profile.key == 'ac1200' and context.profile.monitor_hop:
        lines += list(AC1200_ROUTE_NOTES if context.routed else AC1200_MONITOR_NOTES)
    elif context.profile.key == 'ac1200':
        lines += [*AC1200_NOTES, AC1200_TABLE_NOTE]
    elif context.profile.key == 'mediatek':
        lines += list(MEDIATEK_NOTES)
    else:
        lines += list(SPECTRUM_NOTES)
        notes = AIO_NOTES if context.aio else C5_NOTES
        lines += [note for note in notes if not (context.wifi_enabled and note.startswith("Use --radio ac1200"))]
    if context.wifi_enabled:
        # Lending the card to a scan and taking it back is the snapshot
        # route's arrangement. Beside the stock card the companion scans on
        # its own, whichever other receivers are registered.
        routes = [profile.key for profile in context.receiver_profiles]
        lines += list(ROUTED_RADIO_NOTES if "mediatek" in routes else
                      C5_WIFI_NOTES if context.profile.key == "c5" else DUAL_RADIO_NOTES)
        if "ac1200" in routes:
            lines.append(AC1200_ROUTE_COMPANION_NOTE)
    if context.routed:
        lines += ["F3 switches receiver and restores its saved mode, frequency and gain. Frequency entry and next-band selection also choose a supported receiver; the previous receiver stops first."]
    if context.owner == 'sarge' and care is not None:
        # Shift-Tab from the controls shows the whole record in four rows.
        lines += [(f"CARE  {care.name} · {care.rank}", theme.OVERLAY_TITLE),
                  f"Chow {care.chow}/5  Spirit {care.spirit}/5",
                  f"Energy {care.energy}/5  Truffles {care.tin}/3",
                  f"Bond {care.bond}  Visits {'on' if care.visits else 'off'}"]
    return lines


def reference_contexts(profile, *, wifi_enabled=False, receiver_profiles=()):
    """Stable receiver-specific contexts, independent of an application instance.

    ``receiver_profiles`` names the session's receivers when there are several,
    which is what makes F3 and the receiver-wide band keys apply.
    """
    from dataclasses import replace
    for name, context in _reference_contexts(profile, wifi_enabled):
        yield name, replace(context, receiver_profiles=tuple(receiver_profiles))


def _reference_contexts(profile, wifi_enabled):
    from .actions import Snapshot
    for mode in profile.modes:
        if mode == 'VTX':
            continue  # The video controller owns its input.
        yield mode, Snapshot(profile=profile, mode=mode, band=profile.default_band, wifi_enabled=wifi_enabled)
    for owner in ('sarge', 'mesh', 'mesh_read', 'mesh_message', 'mesh_radio', 'mesh_nodes', 'mesh_node', 'mesh_report'):
        yield owner, Snapshot(profile=profile, mode='WIFI' if profile.key == 'ac1200' else 'LIVE',
                              owner=owner, band=profile.default_band, wifi_enabled=wifi_enabled,
                              mesh_reply_available=owner in ('mesh_read', 'mesh_node'))
    yield 'Help / log search', Snapshot(profile=profile, mode='WIFI' if profile.key == 'ac1200' else 'LIVE',
                                       owner='reader_search', band=profile.default_band, wifi_enabled=wifi_enabled)
    yield 'elrs (Pocket USB)', Snapshot(
        profile=profile, mode='WIFI' if profile.key == 'ac1200' else 'LIVE', owner='elrs',
        band=profile.default_band, wifi_enabled=wifi_enabled, elrs_transport='pocket-usb', elrs_bind=False)
    if profile.key == 'ac1200':
        # No 'aps': the table is the network list, so the card has no panel of it.
        for owner in ('features', 'feature_search', 'log', 'radio', 'survey', 'details', 'elrs', 'about', 'badge', 'help'):
            yield owner, Snapshot(profile=profile, mode='WIFI', owner=owner, band=profile.default_band,
                                  badge_running=owner == 'badge')
        return
    yield 'trigger', Snapshot(profile=profile, mode='LIVE', owner='trigger', band=profile.default_band,
                              wifi_enabled=wifi_enabled)
    if profile.key == 'mediatek':
        for owner in ('features', 'feature_search', 'signals', 'signal_info', 'log', 'radio', 'capture', 'survey', 'aps',
                      'details', 'elrs', 'about', 'badge', 'help', 'frequency'):
            yield owner, Snapshot(profile=profile, mode='LIVE', owner=owner, band=profile.default_band,
                                  radio_caps=frozenset({"SNAPSHOT_ABI2"}), badge_running=owner == 'badge')
        yield 'vtx', Snapshot(profile=profile, mode='VTX', owner='vtx', band=profile.default_band)
        return
    ordinary = [('features', 'PANO'), ('feature_search', 'PANO'), ('signals', 'LIVE'), ('signal_info', 'LIVE'),
                ('log', 'LIVE'), ('radio', 'LIVE'), ('capture', 'LIVE'), ('elrs', 'LIVE'), ('about', 'LIVE'),
                ('badge', 'LIVE'), ('help', 'LIVE')]
    ordinary += ([('rds', 'FM'), ('presets', 'PANO'), ('aircraft', 'ADSB'), ('aircraft_search', 'ADSB'),
                  ('aircraft_source', 'ADSB'), ('aircraft_stats', 'ADSB'), ('airband', 'ADSB')]
                 if profile.key == 'aiov2' else [('survey', 'WIFI'), ('aps', 'WIFI'), ('channels', 'LIVE'), ('vtx', 'VTX')])
    if wifi_enabled:
        ordinary += [('survey', 'PANO'), ('aps', 'PANO')]
    for owner, mode in ordinary:
        yield owner, Snapshot(profile=profile, mode=mode, owner=owner, band=profile.default_band,
                              wifi_enabled=wifi_enabled, badge_running=owner == 'badge')
    yield 'Frequency entry', Snapshot(profile=profile, mode='LIVE', owner='frequency', wifi_enabled=wifi_enabled)


def reference_lines(width, aiov2=False):
    """Complete plain-text reference for callers that do not have a UI context."""
    from .radios import AIOV2_PROFILE, C5_PROFILE
    lines = []
    for name, context in reference_contexts(AIOV2_PROFILE if aiov2 else C5_PROFILE):
        lines.append((name.upper(), theme.OVERLAY_TITLE))
        lines.extend(control_lines(context))
    lines += [('NOTES', theme.OVERLAY_TITLE), *SPECTRUM_NOTES]
    lines += [*AIO_NOTES, *AIRCRAFT_NOTES, *AIRBAND_NOTES] if aiov2 else list(C5_NOTES)
    return wrap(lines, max(1, width - 10))


def plain(lines):
    """Flatten styled rows for inspection without losing either help column."""
    return '\n'.join(''.join(part[0] for part in line) if isinstance(line, list)
                     else line[0] if isinstance(line, tuple) else line for line in lines)
