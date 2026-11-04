# SPDX-License-Identifier: GPL-3.0-or-later
"""Receiver-aware action catalogue grouped by the operator's task."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    detail: str
    active: bool = False


def feature_groups(state, *, spectrum_style="flat", labels=True, map_mode=False,
                   altitude_colours=False, coverage=False):
    """Describe available tasks without changing receiver or display state.

    Mode launchers remain discoverable in their own task group. Controls for
    that task appear only when the active mode can use them.
    """
    profile, mode = state.profile, state.mode
    aio = profile.key == "aiov2"
    spectrum = mode in ("PANO", "LIVE", "WIFI", "FM", "NFM", "AM")
    groups = []
    spectrum_actions = [
        Action("1", "FM panorama" if aio else "2.4 GHz panorama",
               "Sweep the default band; restore its saved cursor.",
               mode == "PANO" and state.band == profile.default_band),
        Action("2", "Next panorama preset" if aio else "5 GHz panorama",
               "Switch band and start its panorama sweep.",
               not aio and mode == "PANO" and state.band == "5"),
        Action("3", "Live spectrum", "Inspect the spectrum at the cursor frequency.", mode == "LIVE"),
    ]
    if spectrum:
        spectrum_actions.append(Action("s", "Signals", "Inspect carrier candidates; Enter tunes, i explains."))
    groups.append(("Spectrum", spectrum_actions))

    if aio:
        audio = [
            Action("4", "FM broadcast audio", "Listen to 88-108 MHz mono FM; requires aplay.", mode == "FM"),
            Action("5", "NFM voice", "Listen to analog narrowband FM; requires aplay.", mode == "NFM"),
            Action("6", "AM voice", "Listen to analog AM voice; requires aplay.", mode == "AM"),
        ]
        if mode in ("FM", "NFM", "AM"):
            audio += [
                Action("-", "Volume down", "Lower audio playback volume by ten percent."),
                Action("+", "Volume up", "Raise audio playback volume by ten percent."),
                Action("m", "Unmute audio" if state.fm_muted else "Mute audio",
                       "Toggle audio playback muting.", state.fm_muted),
                Action("C", "Stop audio recording" if state.audio_record else "Record audio",
                       "Write the audio to captures/*.wav; voice modes skip closed squelch.",
                       state.audio_record),
            ]
            if mode == "FM":
                audio += [
                    Action("j", "Seek previous station", "Search downward for an FM broadcast candidate."),
                    Action("k", "Seek next station", "Search upward for an FM broadcast candidate."),
                    Action("ESC", "Stop station seek", "Stop the current FM broadcast search."),
                    Action("R", "RDS station data",
                           "Programme service, radiotext, type, clock and alternative frequencies."),
                ]
            else:
                audio += [
                    Action(",", "Lower voice squelch", "Lower squelch by 1 dB; zero opens the audio."),
                    Action(".", "Raise voice squelch", "Raise squelch by 1 dB to reject weaker audio."),
                    Action("e", "Noise reduction off" if state.rf_denoise else "Noise reduction on",
                           "Spectral noise reduction of the voice audio; AFC and gain stay automatic.",
                           state.rf_denoise),
                ]
        groups.append(("Audio", audio))

        aircraft = [Action("7", "Aircraft / ADS-B", "Receive 1090 MHz aircraft reports; requires readsb.",
                           mode == "ADSB")]
        if mode == "ADSB":
            aircraft += [
                Action("ENTER", "Aircraft telemetry", "Inspect the selected aircraft's received telemetry."),
                Action("L", "Listen to airband", "Listen to AM; pauses ADS-B until Esc returns."),
                Action("m", "Show aircraft list" if map_mode else "Show aircraft map",
                       "Switch between the aircraft map and telemetry list."),
                Action("s", "Sort aircraft", "Cycle address, age, altitude, range or signal order."),
                Action("f", "Filter aircraft", "Cycle all, positioned, airborne and ground reports."),
                Action("M", "Unmute aircraft cues" if state.fm_muted else "Mute aircraft cues",
                       "Toggle arrival/departure callouts; shares the audio mute and volume.", state.fm_muted),
                Action("S", "Session statistics",
                       "Totals, peaks, altitude bands and observed coverage for this run."),
                Action("A", "Plain aircraft colours" if altitude_colours else "Colour by altitude",
                       "Colour aircraft by reported altitude band; emergencies stay red.", altitude_colours),
            ]
            if map_mode:
                aircraft += [
                    Action("-", "Zoom out", "Show a wider aircraft map range."),
                    Action("+", "Zoom in", "Show a narrower aircraft map range."),
                    Action("w", "Hide map labels" if labels else "Show map labels",
                           "Toggle labels on the aircraft map.", labels),
                    Action("o", "Hide coverage outline" if coverage else "Show coverage outline",
                           "Outline this session's farthest report in each bearing sector.", coverage),
                ]
            aircraft += [
                Action("[", "Rewind 10 seconds", "Inspect retained aircraft history; reception continues."),
                Action("]", "Forward 10 seconds", "Move forward through retained aircraft history."),
                Action("{", "Rewind 60 seconds", "Inspect up to five minutes of retained RAM history."),
                Action("}", "Forward 60 seconds", "Move forward through retained aircraft history."),
                Action("\\", "Return to live", "Leave history replay and show the latest reports."),
            ]
        groups.append(("Aircraft", aircraft))
    else:
        wifi = [
            Action("5", "Run Wi-Fi survey", "Run a passive scan using the saved survey settings.", mode == "WIFI"),
            Action("S", "Wi-Fi survey settings", "Choose band, channel and dwell; Enter starts a scan."),
            Action("W", "Wi-Fi networks", "Inspect the last survey; Enter tunes a network."),
        ]
        if spectrum:
            wifi.append(Action("o", "Channel occupancy", "Compare channel power and eight-second occupancy."))
        groups.append(("Wi-Fi", wifi))
        decoders = [
            Action("4", "BLE advertising", "Catch advertisements on channels 37, 38 and 39.", mode == "BLE"),
            Action("6", "Analog VTX video", "Open video at the cursor; Esc restores the view.", mode == "VTX"),
        ]
        if mode == "BLE":
            decoders += [
                Action("LEFT", "Previous BLE channel", "Lock to the previous advertising channel."),
                Action("RIGHT", "Next BLE channel", "Lock to the next advertising channel."),
                Action("t", "Stop channel hopping" if state.ble_hop else "Start channel hopping",
                       "Toggle hopping across advertising channels 37-39.", state.ble_hop),
            ]
        groups.append(("Decoders", decoders))

    receiver = []
    if spectrum:
        receiver.append(Action("f", "Enter frequency", "Type a frequency in MHz; Enter tunes, Esc cancels."))
    receiver += [
        Action("g", "Gain down", "Lower receiver gain by one step."),
        Action("G", "Gain up", "Raise receiver gain by one step."),
        Action("a", "Automatic gain",
               "AIO: hog steps the tuner gain on audio and aircraft streams; hardware AGC elsewhere."
               if aio else "Enable the receiver's automatic gain control.", state.gain is None),
    ]
    if not aio and mode in ("PANO", "LIVE", "WIFI"):
        receiver.append(Action("b", "Analog bandwidth", "Cycle analog bandwidth; zero selects the widest."))
    if mode == "LIVE":
        receiver.append(Action("r", "Sample rate", "Cycle the live spectrum sample rate."))
        if not (profile.continuous and state.continuous):
            receiver += [
                Action("n", "FFT size", "Cycle the live spectrum FFT size."),
                Action("v", "Spectrum averages", "Cycle the number of spectra averaged per result."),
            ]
        if profile.continuous:
            receiver.append(Action("t", "Use snapshot acquisition" if state.continuous else "Use continuous acquisition",
                                   "Switch between snapshot and continuous live spectrum acquisition.", state.continuous))
    receiver.append(Action("i", "Radio diagnostics", "Read receiver status; opening this briefly stops streams."))
    groups.append(("Receiver", receiver))

    if spectrum:
        groups.append(("Display", [
            Action("V", "Show flat spectrum" if spectrum_style == "isometric" else "Show isometric history",
                   "Switch flat spectrum/waterfall and isometric history."),
            Action("p", "Disable peak hold" if state.peak_hold else "Enable peak hold",
                   "Toggle the peak trace for the displayed spectrum.", state.peak_hold),
            Action("w", "Hide labels" if labels else "Show labels",
                   "Toggle carrier candidates and surveyed network labels.", labels),
            Action("z", "Automatic dB range", "Fit the displayed level range to the received spectrum."),
            Action("d", "Delta marker at cursor",
                   "Reference the cursor; the readout then shows offset and level difference."),
            Action("D", "Clear delta marker", "Remove the delta reference from the spectrum."),
            Action("[", "Lower dB floor", "Lower the display floor by 5 dB; disable auto range."),
            Action("]", "Raise dB floor", "Raise the display floor by 5 dB; disable auto range."),
            Action("{", "Lower dB ceiling", "Lower the display ceiling by 5 dB; disable auto range."),
            Action("}", "Raise dB ceiling", "Raise the display ceiling by 5 dB; disable auto range."),
            Action("x", "Clear spectrum history", "Clear peak traces and the waterfall."),
        ]))
    groups.append(("Session", [
        Action("SPACE", "Resume reception" if state.paused else "Pause reception",
               ("Pause/resume the returning view; the survey still finishes." if mode == "WIFI" else
                "Pause or resume receiver acquisition."), state.paused),
        Action("c", "Capture I/Q", "Review then save 16k I/Q samples (SigMF); briefly stops streams."),
        Action("l", "Event log", "Inspect recent receiver events and errors."),
        Action("h", "Keyboard help", "Read shortcuts and measurement limitations."),
        Action("q", "Quit", "Close the application and release the receiver."),
    ]))
    return groups
