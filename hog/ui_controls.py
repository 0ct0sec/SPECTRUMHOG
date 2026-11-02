# SPDX-License-Identifier: GPL-3.0-or-later
"""Prioritized footer shortcuts for the active receiver workflow."""
from __future__ import annotations


def context_keys(profile_key, mode, *, spectrum_style="flat", show_spectrum=True,
                 airband=False, map_mode=False, width=124):
    """Return active shortcuts in task, receiver, then display/session order.

    The key bar fits a prefix of these hints. The grouped menu exposes the
    remaining actions, so a compact screen need not advertise inactive controls
    or reserve most of its footer for receiver settings.
    """
    receiver = [("g/G", "gain"), ("a", "agc")]
    session = [("c", "cap"), ("l", "log")]
    display = [("V", "flat" if spectrum_style == "isometric" else "iso"),
               ("p", "peak"), ("w", "labels"), ("z", "auto"), ("x", "clr")]

    if mode == "BLE":
        return [("←→", "chan"), ("t", "hop"), ("Space", "pause"),
                *receiver, ("l", "log")]
    if mode == "VTX":
        return [("s", "scan/stop"), ("n", "next"), ("Space", "pause"),
                ("←→", "channel"), ("↑↓", "MHz"), ("f", "tune"),
                ("d", "dwell"), ("Esc", "close"), *receiver]
    if mode == "ADSB":
        if airband:
            return [("s", "scan"), ("n", "lockout"), ("N", "next"),
                    ("Space", "pause"), ("d", "wait"), ("Esc", "1090"),
                    ("←→", "25kHz"), ("↑↓", "8.33kHz"), ("Pg", "±1MHz"),
                    ("f", "MHz"), ("-/+", "vol"), ("m", "mute"), (",/.", "sql"),
                    *receiver]
        tasks = [("Up/Dn", "select"), ("Enter", "info"), ("3", "live"),
                 ("L", "listen"), ("Space", "pause"),
                 ("m", "list" if map_mode else "map"), ("[ ]", "rewind"),
                 ("s", "sort"), ("f", "filter")]
        if map_mode and width < 74:
            # The compact map's footer has no room for its usual range hints.
            tasks = [("-/+", "range"), ("w", "labels"), tasks[1], tasks[0], *tasks[2:]]
        return [*tasks, *receiver, *session]
    if mode in ("FM", "NFM", "AM"):
        tasks = ([("j/k", "seek"), ("-/+", "vol"), ("m", "mute")]
                 if mode == "FM" else
                 [("-/+", "vol"), (",/.", "sql"), ("m", "mute")])
        tasks += [("Space", "pause"),
                  ("←→", "100kHz" if mode == "FM" else "6.25kHz"),
                  ("f", "MHz"), ("3", "live")]
        if mode == "FM":
            tasks.append(("Esc", "stop"))
        return [*tasks, *receiver, *(display if show_spectrum else []), *session]

    aio = profile_key == "aiov2"
    tasks = [("←→", "10kHz" if aio else "tune"),
             ("f", "MHz" if aio else "mhz"), ("Space", "pause"), ("s", "sig")]
    if not aio:
        tasks += ([("W", "list"), ("S", "scan"), ("o", "ch")] if mode == "WIFI"
                  else [("o", "ch"), ("W", "list"), ("S", "scan")])
        receiver.append(("b", "bw"))
    if mode == "LIVE":
        receiver += [("r", "rate"), ("n", "fft"), ("v", "avg"), ("t", "cont")]
    return [*tasks, *receiver, *(display if show_spectrum else []), *session]
