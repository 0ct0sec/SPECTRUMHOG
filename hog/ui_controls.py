# SPDX-License-Identifier: GPL-3.0-or-later
"""Workflow navigation and prioritized shortcuts for the active receiver."""
from __future__ import annotations


def active_workflow(profile_key, mode):
    """Name the task group that owns the current receiver mode."""
    if profile_key == "aiov2":
        if mode in ("FM", "NFM", "AM"):
            return "Audio"
        if mode == "ADSB":
            return "Aircraft"
    elif mode == "WIFI":
        return "Wi-Fi"
    elif mode in ("BLE", "VTX"):
        return "Decoders"
    return "Spectrum"


def mode_keys(profile_key, mode):
    """Keep the active workflow first after Menu when the bar must shorten."""
    spectrum = ("1/2/3", "Spectrum")
    if profile_key == "aiov2":
        groups = [spectrum, ("4/5/6", "Audio"), ("7", "Aircraft")]
    else:
        groups = [spectrum, ("5", "Wi-Fi"), ("4/6", "Decoders")]
    workflow = active_workflow(profile_key, mode)
    active = next(item for item in groups if item[1] == workflow)
    return [("/", "Menu"), active, *(item for item in groups if item != active)], active[0]


def context_keys(profile_key, mode, *, spectrum_style="flat", show_spectrum=True,
                 airband=False, map_mode=False, width=124, paused=False,
                 muted=False, ble_hop=True, continuous=False, recording=False):
    """Return active shortcuts in task, receiver, then display/session order.

    The key bar fits a prefix of these hints. The grouped menu exposes the
    remaining actions, so a compact screen need not advertise inactive controls
    or reserve most of its footer for receiver settings.
    """
    # The AIO runs hog's own gain loop on streams; the C5 only has its AGC.
    receiver = [("g/G", "gain"), ("a", "auto" if profile_key == "aiov2" else "agc")]
    session = [("c", "cap"), ("l", "log")]
    display = [("V", "flat" if spectrum_style == "isometric" else "iso"),
               ("p", "peak"), ("w", "labels"), ("z", "auto"), ("d", "delta"), ("x", "clr")]
    pause = ("Space", "resume" if paused else "pause")
    mute = ("m", "unmute" if muted else "mute")
    record = ("C", "stop rec" if recording else "rec")

    if mode == "BLE":
        return [("←→", "chan"), ("t", "hold" if ble_hop else "hop"), pause,
                *receiver, ("l", "log")]
    if mode == "VTX":
        return [("s", "scan/stop"), ("n", "next"), pause,
                ("←→", "channel"), ("↑↓", "MHz"), ("f", "tune"),
                ("d", "dwell"), ("Esc", "close"), *receiver]
    if mode == "ADSB":
        if airband:
            return [("p", "saved"), ("s", "scan"), ("n", "lockout"), ("N", "next"), ("v", "speech"),
                    pause, ("d", "wait"), ("Esc", "1090"),
                    ("←→", "25kHz"), ("↑↓", "8.33kHz"), ("Pg", "±1MHz"),
                    ("f", "MHz"), ("-/+", "vol"), mute, record, (",/.", "sql"), ("e", "nr"),
                    *receiver]
        tasks = [("Up/Dn", "select"), ("Enter", "info"), ("3", "live"),
                 ("L", "listen"), ("M", "unmute" if muted else "mute"), pause,
                 ("m", "list" if map_mode else "map"), ("[ ]", "rewind"),
                 ("s", "sort"), ("f", "filter"), ("S", "stats"), ("A", "colours")]
        if map_mode and width < 74:
            # The compact map's footer has no room for its usual range hints.
            tasks = [("-/+", "range"), ("w", "labels"), tasks[1], tasks[0], *tasks[2:]]
        return [*tasks, *receiver, *session]
    if mode in ("FM", "NFM", "AM"):
        tasks = ([("j/k", "seek"), ("-/+", "vol"), mute, record]
                 if mode == "FM" else
                 [("-/+", "vol"), (",/.", "sql"), mute, record, ("e", "nr")])
        tasks += [pause,
                  ("←→", "100kHz" if mode == "FM" else "6.25kHz"),
                  ("f", "MHz"), ("3", "live")]
        if mode == "FM":
            tasks += [("R", "rds"), ("Esc", "stop")]
        return [*tasks, *receiver, *(display if show_spectrum else []), *session]

    aio = profile_key == "aiov2"
    tasks = [("←→", "10kHz" if aio else "tune"),
             ("f", "MHz" if aio else "mhz"), pause, ("s", "sig")]
    if not aio:
        tasks += ([("W", "list"), ("S", "scan"), ("o", "ch")] if mode == "WIFI"
                  else [("o", "ch"), ("W", "list"), ("S", "scan")])
        receiver.append(("b", "bw"))
    if mode == "LIVE":
        receiver.append(("r", "rate"))
        if aio or not continuous:
            receiver += [("n", "fft"), ("v", "avg")]
        if not aio:
            receiver.append(("t", "cont"))
    return [*tasks, *receiver, *(display if show_spectrum else []), *session]
