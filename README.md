<div align="center">

<img src="docs/logo.svg" width="156" alt="The three-eyed SPECTRUMHOG sitting in the lotus position">

# SPECTRUMHOG

Spectrum analyser, radio receiver and Wi-Fi survey terminal for the ClockworkPi uConsole.

[Demo](#quick-start) · [Install](#install-the-debian-package) · [Radios](#the-radios-on-the-bench) · [Keys](#keyboard-reference) · [Troubleshooting](#when-the-screen-is-a-little-too-quiet) · [Field guide](wiki/Home.md) · [Manual](docs/operator-manual.md)

</div>

“Could you put the radio on?”

We said yes. It was a small favour. The sort of thing you can do in a
minute if you own a radio, or in several hundred commits if you own a
soldering iron and have a problem accepting help.

## Quick start

**No radio required.** Open a terminal at least 40 columns wide and 12
rows high. With the [Debian package](#install-the-debian-package) installed,
run `spectrumhog --demo`. From a checkout on Debian with Python 3.11 or
later, run these commands at the repository root.

```sh
sudo apt install python3-numpy python3-serial
/usr/bin/python3 -m hog --demo
```

The demo supplies a synthetic ESP32-C5 and everything it hears. Leave
the cable marked GOOD in the drawer. We shall be calling it as a witness.

![C5 demo with two labelled peaks above the 2.4 GHz waterfall and a yellow cursor at 2437 MHz](docs/warhog-sweep.png)

**Read down the yellow line.** The cursor is at 2437 MHz. The loudest
bin in this sweep is over to the left at 2432.890625 MHz. Press `V` to
put the history behind the trace. [Compare the two views](docs/operator-manual.md#flat-and-isometric-views).

1. **Inspect a peak.** Press `s` to freeze the list, choose a row with
   Up/Down and press `i` to see what earned it a label. `Wi-Fi?` is a
   guess. That question mark is our senior RF engineer.
2. **Try the test picture.** Press Esc twice to return to the panorama.
   Press `2` for 5 GHz, then `f`, type `5880`, press Enter and then `6`.
   The video overlay shows a moving test picture. Enjoy the production
   values. Real scanlines have to get here by USB.
3. **Find your way back.** Esc closes the overlay, `h` shows the controls
   for the current view and `F10` quits from anywhere.

Press **`O`** for [Sgt. Warhog](docs/operator-manual.md#sgt-warhog).
He drops in occasionally to comment on reception. We gave him a
three-patch truffle hunt and he immediately found something underground
with better signal strength. Press `v` in his window for a quiet shift.

[Read a carrier label](wiki/Reading-the-Evidence.md) · [Listen to FM](#put-the-fm-radio-on) · [Rewind aircraft reports](#aircraft-and-airband-on-one-tuner)

### Install the Debian package

**From a release.** On Debian 12 or later, download the `.deb` and
`SHA256SUMS` together from [v0.2.0](https://github.com/0ct0sec/SPECTRUMHOG/releases/tag/v0.2.0).
In the download directory, run the two commands together. A failed
checksum stops the install.

```sh
sha256sum -c SHA256SUMS &&
    sudo apt install ./spectrumhog_0.2.0-1_all.deb
```

**From a Git checkout.** To include the latest guide and command-line
help, build the local revision at the repository root.

```sh
./tools/build_deb.sh &&
    sudo apt install ./dist/spectrumhog_0.2.0-2_all.deb
```

After either install, try `spectrumhog --demo`. For the receiver commands
below, replace `/usr/bin/python3 -m hog` with `spectrumhog`. The app and
the [offline guides](docs/operator-manual.md#debian-package) work from
any directory.

An existing per-user **SPECTRUMHOG** menu entry takes precedence over the
packaged one. If the menu still launches your checkout, run `spectrumhog`
in a terminal to use the installed copy.

## The radios on the bench

Plug in the receivers before you start `spectrumhog` or run
`/usr/bin/python3 -m hog` from the checkout. Hog prefers the AIO v2,
then the C5, then the AC1200. With none attached it waits for the AIO.
In an AIO or C5 session, press `F3` in the main view to
[switch receivers](docs/operator-manual.md#switching-aio-c5-and-ac1200).
Each one keeps its settings for the session.
[See what survives a restart](docs/operator-manual.md#recordings-and-saved-settings).
Missing a receiver?
[Check what USB can see](wiki/Troubleshooting-and-Support.md#check-the-receiver).

| What you want to do | Receiver | Start here |
| --- | --- | --- |
| Listen to FM, voice or airband | AIO v2 RTL-SDR | [Audio](#put-the-fm-radio-on) · [Aircraft](#aircraft-and-airband-on-one-tuner) |
| Read APRS, marine AIS or weather sensors | AIO v2 RTL-SDR | [DATA](#read-a-data-stream) |
| Measure a peak at 2.4 or 5 GHz | XIAO ESP32-C5 | [Firmware](docs/operator-manual.md#build-and-flash) · [Peak measurements](#measure-that-suspicious-lump-at-5-ghz) |
| Check network names and channels | AC1200 | [Wi-Fi survey](docs/operator-manual.md#standalone-wi-fi-view) |

### HackerGadgets AIO v2 RTL-SDR

The AIO delivers I/Q samples. Sweep a band, listen to FM with RDS, AM,
NFM, sideband or CW, or save the audio to WAV. It also hears aircraft on
VHF, 868/869, 978 and 1090 MHz.

Power the SDR rail and install `librtlsdr0`. Playback uses `aplay` from
`alsa-utils`. The default aircraft decoder is `readsb`. A surprisingly
large part of radio engineering consists of making sure the radio has
electricity. [AIO setup](docs/operator-manual.md#aio-v2-rtl-sdr)

### Seeed XIAO ESP32-C5

The C5 shows 2.4 and 5 GHz snapshot spectra, live waterfalls, BLE
advertisements decoded from I/Q and sparse grayscale analog video.

Flash the receive-only firmware and use a USB data cable. For 5 GHz,
fit a dual-band antenna to the U.FL connector. The stock antenna is a 2.4 GHz
part and has shown very little interest in our plans for its career.
[C5 build and flash](docs/operator-manual.md#build-and-flash)

### HackerGadgets AC1200

This one lets the networks introduce themselves.
With stock Linux `mt7921u`, `iw` and scan privileges, a passive scan picks up
network names and advertised channel widths, including on 6 GHz where the
driver enables it. Live monitoring sees networks and stations in the frames
it hears. It needs an unassociated interface, permission to change modes and
a capture helper. BLE advertisements come in through the card's Bluetooth
controller. [AC1200 setup](docs/operator-manual.md#standalone-wi-fi-view)

A C5 spectrum peak can tell you there's something at a frequency even when
nobody's supplied a name. “Big bastard, just there” is a fair reading of a
trace. For raw 2.4/5 GHz I/Q from the AC1200 itself, explicitly select its
experimental driver and firmware. In the [snapshot workspace](docs/operator-manual.md#ac1200-workspace),
`L` changes the spectrum lane, `n` changes LIVE resolution and `c` can save
both lanes from the same trigger. Read the
[driver replacement warning and rollback procedure](docs/operator-manual.md#snapshot-build-and-rollback)
before trying it.

## At the keyboard

[FM](#put-the-fm-radio-on) · [Record](#keep-a-recording) · [Mesh](#send-a-mesh-message-while-the-tuner-is-busy) · [Aircraft](#aircraft-and-airband-on-one-tuner) · [5 GHz](#measure-that-suspicious-lump-at-5-ghz) · [All keys](#keyboard-reference)

### Put the FM radio on

In Kraków, press **`P`** on the AIO v2 main screen. From the opening
panorama, **Enter** tunes Radio Kraków at 101.6 MHz. Left/Right switches
between [FM stations, amateur repeaters and airband](docs/operator-manual.md#kraków-presets).

Pick a local FM frequency in place of 98.0. To survey Wi-Fi while you
listen, plug in the AC1200 before starting hog.

```sh
/usr/bin/python3 -m hog \
    --radio aiov2 --mode FM \
    --frequency 98.0
```

If reception holds and the station sends RDS, its name and radiotext appear.
If the bloke selling mattresses comes on, press `m`. Several thousand
lines of signal processing and the best filter in the box is still Mute.

With the AC1200 attached, press `W` for its network list, then `r` to scan.
The AIO keeps playing. For live monitoring, let the scan finish, close the list
with Esc and press `F3` until the AC1200 is selected. That stops FM.
Switch away from the card to restore managed mode.
[Wi-Fi companion controls](docs/operator-manual.md#independent-wi-fi-companion)

### Read a data stream

On the AIO, press uppercase **`I`** for DATA. From the FM panorama that
lands on **144.8 MHz APRS**. Press Right once to hear **both AIS channels**
and again for **433.92 MHz sensors**. Press `f` to enter a frequency in
MHz or `3` for the live spectrum. The sensor presets need
`sudo apt install rtl-433`. APRS and AIS are built in.

```sh
/usr/bin/python3 -m hog --radio aiov2 --mode DATA --frequency 144.8
```

Our test thermometer reported 21.5 °C and 56% humidity. Lovely weather
inside that Python script.

The newest report appears first. Press Space to pause, then use Down
or the wheel to read older lines. Backspace takes you back to the top.
[Presets, decoded fields and limits](docs/operator-manual.md#aprs-ais-and-weather-sensors)

### Keep a recording

We muted the mattress advert. It came out beautifully on the recording.

* **Audio** — Press uppercase `C` in FM to start a WAV and `C` again to
  stop. The recorder takes the audio before volume and mute.
* **I/Q** — In the AIO or C5 spectrum view, press lowercase `c`, check
  the frequency and sample rate, then press Enter for one fresh snapshot.
  Esc cancels. Even on a frozen trace, the samples come from the next read.

Look in `captures/` under the directory you started hog from. Press
lowercase `l` in the main view for the filename or any error.
[Files, GPS metadata and saved settings](docs/operator-manual.md#recordings-and-saved-settings)

### Send a mesh message while the tuner is busy

The AIO v2 has an SX1262 with its own antenna. Fit the antenna, power
the LoRa rail and start the board's configured `meshtasticd`. Install the
Meshtastic client for the [Debian package](docs/operator-manual.md#debian-package)
or [checkout](docs/operator-manual.md#python-environment-for-the-application-menu).
From the checkout, use `.venv/bin/python` in the FM command above.
Press `F6` for the inbox. The FM station keeps playing while you type.

| From | Press | Result |
| --- | --- | --- |
| Inbox | `c` | Connect to the daemon. |
| Inbox | `m` | Write to a channel or node. |
| Inbox | `r` | Open LoRa settings. |
| Message row | Enter, then `m` | Read the text and reply. |
| Inbox | `n`, then Enter | Inspect a node's last-heard time, signal and sensors. Press `m` there to message it. |
| Inbox | Esc | Return to the tuner. Incoming texts wait for the next `F6`. |

[Meshtastic setup and controls](docs/operator-manual.md#meshtastic-messages-and-lora-settings)

### Aircraft and airband on one tuner

```sh
/usr/bin/python3 -m hog \
    --radio aiov2 --mode ADSB
```

Already running the AIO? Press `7` to open the same view. Press `u`
to pick an offline source and Enter to save it.
The default 1090 MHz view includes Mode S and ADS-B, with
anonymous Mode A/C counts in `S`. For VDL2, either VHF ACARS band,
FLARM/OGN/ADS-L, PilotAware or 978 MHz UAT, build the
[local decoders](docs/operator-manual.md#offline-aircraft-sources) once
with `python3 tools/build_aircraft.py`.

Want the lot? Press **`u` then End** for **Scan all**. Left/Right sets
10, 30, 60 or 120 seconds per source. Press Enter to save. The countdown
starts when the first block arrives. Pick a named source to stay there.
One tuner visits the presets in turn. At 30 seconds apiece
with all seven available, we give 1090 MHz a full three minutes to do
something interesting while we're away.

Looking for the one callsign you managed to read before the list shuffled?
Press `F`, type the bit you remember and press Enter. Press `*` to watch
that address. Next time it turns up, check `l` for `LIVE WATCH`.
[`F` then Tab shows the watchlist](docs/operator-manual.md#find-and-watch-aircraft).
Already gone? Press `H` to search the last five minutes across the sources
you used. Enter jumps to the matching recording. Press `\` to return to live.

Press `f` until you see `military` to show reports with a **MIL** database
flag. You can also search for `mil` in `F` or `H`. Enter on the aircraft
shows [where the flag came from](docs/operator-manual.md#military-aircraft).
A blank there tells you nothing about who operates it.

With a GPS fix or manual receiver coordinates, the map can plot aircraft
that report a position. In the aircraft view, press `L` to listen to
airband AM. Try `p` for saved channels or `s` for activity. ADS-B doesn't
tell you where the pilot is talking. If VDL2 picks up a
[voice assignment](docs/operator-manual.md#listen-to-airband), select the
aircraft marked **Voice** and press **Enter then `L`** to tune it.
Esc returns to the selected aircraft source with a fresh dwell if scanning.
Press `[` to step back ten seconds in the aircraft history. The gap marks
the time you spent listening. Press `\` to return to live reports.

![Five-minute history search for EARLY with two results from different sources](docs/warhog-history.png)

**The one that got away.** These are synthetic reports. The
highlighted ACARS frame is 75 seconds old. The tuner behind it is on
1090 MHz. Press Enter to visit the past without touching the dial. We've
had requests for the same key on the soldering iron.

[Aircraft, listening channels and rewind](docs/operator-manual.md#aircraft-and-airband)

### Measure that suspicious lump at 5 GHz

```sh
/usr/bin/python3 -m hog \
    --radio c5 --band 5
```

Start with the whole 5 GHz panorama. Put the cursor on the peak and press
Enter for a closer look. Press `d` to mark a reference, then move the
cursor to read the difference in frequency and level. Levels are relative.
The gain setting is an index into a PHY table. There's an “m” on the keyboard
if anyone needs “dBm” for a slide deck. That concludes the fraudulent portion
of our calibration seminar. [C5 receiver limits](docs/operator-manual.md#c5-receiver-limits)

## Bench log / where the missing rows went

At **5658 MHz**, a real C5 received an NTSC picture clear enough to read the
on-screen display. “Holy shit, television” is a perfectly respectable reaction.
As a unit of measurement it leaves a little to be desired.

**uConsole · 14 November 2026**

| Observation | Result |
| --- | ---: |
| Run length | 10 seconds |
| Luminance samples per line | 256 |
| Observations with NTSC sync | 94 of 97 |
| Native rows fresh within 0.6 s (median) | 66.7% |
| Preview rows fresh within 0.6 s (median) | 90.4% |

When USB backs up, the firmware keeps tracking sync and sends the rows that
fit. The native NTSC raster counts 480 rows and leaves missing ones black.
The preview merges the two fields into 240 rows, so a fresh sample from
either field counts toward its coverage. Once hog has counted the rows,
it fills the gaps on screen with neighbours. Some of those scanlines went
round again in a false moustache.

PAL still needs a hardware check. [Video controls and coverage limits](docs/operator-manual.md#analog-vtx-video)

## When the screen is a little too quiet

[First checks and bug reports](wiki/Troubleshooting-and-Support.md) · [Receiver troubleshooting](docs/operator-manual.md#troubleshooting)

| Complaint from the bench | First thing to check |
| --- | --- |
| “The AIO has been thinking about starting.” | Run `/usr/bin/python3 -m hog --list-devices`. Empty list? Check the SDR power rail. Busy receiver? Close the other SDR client. |
| “Wi-Fi hasn't changed since lunch. How peaceful.” | The AC1200 scan list shows the age of the last successful scan. Press `r` there to scan again. In the C5's own network list, press Esc and then `5`. Check the event log (`l` from the main view) if the scan fails. |
| “Enormous peak. My film appears to be about darkness.” | The peak establishes RF energy. Check the overlay for fresh sync rows, check the channel and antenna, then compare with the bench run above. |
| “My script would like to see the screen. It hasn't got a terminal.” | Render twelve synthetic frames and dump the result with `/usr/bin/python3 -m hog --demo --frames 12 --size 124x27 --dump /tmp/hog-frame.txt`. |

## Dispatches from the rest of the bench

- **Badger 2040 W.** Put the session on e-paper. Five buttons control the same receiver as the terminal. Audio stays on the uConsole. You can hold the badge to your ear if you need a moment alone. [Badge setup and controls](docs/operator-manual.md#badge-installation)
- **Waybar.** The optional desktop button switches the AIO's power rails and remembers which radios to restore. Finally, somebody on this bench remembers what they switched off. [Desktop power controls](docs/operator-manual.md#aio-v2-desktop-power-controls)
- **ELRS. Take the props off for bench setup.** F8 opens the panel. Binding and telemetry need an external transmitter and a compatible bridge. [ELRS bench guide](docs/operator-manual.md#elrs-drone-setup-and-telemetry)

## Keyboard reference

Press `/` or `F2` to browse the [menu](docs/operator-manual.md#feature-menu-and-search).
If you remember the job and we've buried the key, press `F7` and type
`gain`, `log` or `mesh`. Enter runs the selected action. Esc takes you back.

Press `h` in the main view for [help](docs/operator-manual.md#moving-around-help)
on the current mode. Tab and Shift-Tab jump between sections. In search,
use `F1` for help. Typing `h` there adds a letter to your query.

Back in the main view, press `F4` to see the pig reach enlightenment.
We got as far as figuring out which bloody USB socket works.

To print a receiver's whole layout, run `spectrumhog --keys c5` or, from
the checkout, `/usr/bin/python3 -m hog --keys c5`. You can also ask for
`aiov2`, `aiov2-wifi`, `ac1200` or `mediatek`. The two lists
below come straight from hog. Take any dispute over what a key does up with
the executable. It has prepared a lengthy statement.

<details>
<summary>XIAO ESP32-C5 keys</summary>

<!-- BEGIN GENERATED KEYS c5 -->
### C5 keyboard reference

Generated by `python3 -m hog --keys c5`.
Context names identify the main receiver mode or the panel that owns input.
Keys separated by `/` share a control; the meaning states directional differences.
Shortcuts remain available when compact menus or footers hide their hints.

| Context | Keys / aliases | Action | Meaning |
| --- | --- | --- | --- |
| PANO, LIVE, BLE, WIFI | `1` | 2.4 GHz panorama | Sweep the default band; restore its saved cursor. |
| PANO, LIVE, BLE, WIFI | `2` | 5 GHz panorama | Switch band and start its panorama sweep. |
| PANO, LIVE, BLE, WIFI | `3` | Live spectrum | Inspect the spectrum at the cursor frequency. |
| PANO, LIVE, BLE, WIFI | `ENTER` | Live spectrum | Inspect the spectrum at the cursor frequency. |
| PANO, LIVE, BLE, WIFI | `s` | Signals | Inspect carrier candidates; Enter tunes, i explains. |
| PANO, LIVE, BLE, WIFI | `5` | Run Wi-Fi survey | Run a passive scan using the saved survey settings. |
| PANO, LIVE, BLE, WIFI | `S` | Wi-Fi survey settings | Choose band, channel and dwell; Enter starts a scan. |
| PANO, LIVE, BLE, WIFI | `W` | Wi-Fi networks | Inspect the last survey; Enter tunes a network. |
| PANO, LIVE, BLE, WIFI | `o` | Channel occupancy | Compare channel power and eight-second occupancy. |
| PANO, LIVE, BLE, WIFI | `4` | BLE advertising | Catch advertisements on channels 37, 38 and 39. |
| PANO, LIVE, BLE, WIFI | `6` | Analog VTX video | Open video at the cursor; Esc restores the view. |
| PANO, LIVE, BLE, WIFI, vtx | `f` | Enter frequency | Type a frequency in MHz; Enter tunes, Esc cancels. |
| PANO, LIVE, BLE, WIFI, vtx | `g` | Gain down | Lower receiver gain by one step. |
| PANO, LIVE, BLE, WIFI, vtx | `G` | Gain up | Raise receiver gain by one step. |
| PANO, LIVE, WIFI, vtx | `a` | Automatic gain | Enable the receiver's automatic gain control. |
| PANO, LIVE, BLE, WIFI | `b` | Analog bandwidth | Cycle analog bandwidth; zero selects the widest. |
| PANO, LIVE, BLE, WIFI | `r` | Sample rate | Cycle the live spectrum sample rate. |
| PANO, LIVE, BLE, WIFI | `n` | FFT size | Cycle the live spectrum FFT size. |
| PANO, LIVE, BLE, WIFI | `v` | Spectrum averages | Cycle the number of spectra averaged per result. |
| PANO, LIVE, WIFI | `t` | Use continuous acquisition | Switch between snapshot and continuous live spectrum acquisition. |
| PANO, LIVE, BLE, WIFI | `i` | Radio diagnostics | Read receiver status; opening this briefly stops streams. |
| PANO, LIVE, WIFI | `LEFT` / `RIGHT` | Tune frequency | Step the cursor or centre by 1 MHz. |
| PANO, LIVE, BLE, WIFI | `PGUP` / `PGDN` / `HOME` / `END` | Tune page / band edges | Page keys step 20 MHz; Home/End choose panorama band or receiver-window edges. |
| PANO, LIVE, BLE, WIFI | `V` | Show isometric history | Switch flat spectrum/waterfall and isometric history. Changing the spectrum style keeps the receiver mode. |
| PANO, LIVE, BLE, WIFI | `p` | Enable peak hold | Toggle the peak trace for the displayed spectrum. |
| PANO, LIVE, BLE, WIFI | `w` | Hide labels | Toggle carrier candidates and surveyed network labels. |
| PANO, LIVE, BLE, WIFI | `z` | Automatic dB range | Fit the displayed level range to the received spectrum. |
| PANO, LIVE, WIFI | `d` | Delta marker at cursor | Reference the cursor; the readout then shows offset and level difference. Setting the marker again at its current reference clears it. |
| PANO, LIVE, WIFI | `D` | Clear delta marker | Remove the delta reference from the spectrum. |
| PANO, LIVE, BLE, WIFI | `[` | Lower dB floor | Lower the display floor by 5 dB; disable auto range. |
| PANO, LIVE, BLE, WIFI | `]` | Raise dB floor | Raise the display floor by 5 dB; disable auto range. |
| PANO, LIVE, BLE, WIFI | `{` | Lower dB ceiling | Lower the display ceiling by 5 dB; disable auto range. |
| PANO, LIVE, BLE, WIFI | `}` | Raise dB ceiling | Raise the display ceiling by 5 dB; disable auto range. |
| PANO, LIVE, BLE, WIFI | `x` | Clear spectrum history | Clear peak traces and the waterfall. |
| PANO, LIVE, BLE, vtx | `SPACE` | Pause reception | Pause or resume receiver acquisition. |
| PANO, LIVE, BLE, WIFI | `c` | Capture I/Q | Review then save one I/Q snapshot (SigMF); briefly stops streams. |
| PANO, LIVE, BLE, WIFI | `l` | Event log | Inspect recent receiver events and errors. |
| PANO, LIVE, BLE, WIFI, sarge, mesh, mesh_read, mesh_radio, mesh_nodes, mesh_node, mesh_report, elrs (Pocket USB), trigger, features, signals, signal_info, log, radio, capture, elrs, about, badge, survey, aps, channels, vtx | `h` / `?` / `F1` | Keyboard help | Read shortcuts and measurement limitations. |
| PANO, LIVE, BLE, WIFI | `q` | Quit | Close the application and release the receiver. |
| PANO, LIVE, BLE, WIFI | `F8` | ELRS drone setup | Open Air65 II bench setup and telemetry for a CRSF module bridge or Pocket USB trainer. |
| PANO, LIVE, BLE, WIFI | `F6` | Meshtastic messages | Read and send mesh text or configure the LoRa node. |
| PANO, LIVE, BLE, WIFI | `O` | Sgt. Warhog pet | Visit Sarge, feed the pig or switch surprise visits off and on. |
| PANO, LIVE, BLE, WIFI | `F4` | About SPECTRUMHOG | Show the logo, the version, the session's receivers and the licence. |
| PANO, LIVE, BLE, WIFI | `F5` | Badger 2040 W badge | Show the e-paper badge's link, battery and settings; start or stop the link. |
| All contexts | `F10` / `CTRL-C` | Quit from any context | Close the application, including from panels and frequency entry. |
| All contexts | `CTRL-L` | Redraw screen | Repaint the terminal from any view; keep reception, selection and pending input. |
| All contexts | `F9` | Next colour theme | Switch to the next colour theme (WarHog, DOS cyan, Neon, Grayscale); the choice is kept for later sessions. |
| PANO, LIVE, BLE, WIFI | `/` / `F2` | Feature menu | Browse grouped controls for the active receiver. |
| PANO, LIVE, BLE, WIFI | `TAB` | Next mode | Cycle panorama, live spectrum and BLE when supported. |
| PANO, LIVE, BLE, WIFI | `7` | Aircraft unavailable | Aircraft reception needs AIO v2 RTL-SDR. |
| PANO, LIVE, BLE, WIFI, features | `F7` | Find an action | Search the current receiver's menu by name, group, shortcut or description. |
| LIVE | `!` | Single-shot trigger | Freeze on the first new peak at or above a chosen dB level. Space disarms and toggles pause. The trigger checks source bins before peak hold. It saves no I/Q. Gaps between snapshots can hide short bursts. |
| LIVE | `UP` / `DOWN` / `BACKSPACE` | Review paused traces | While paused, Up goes older, Down newer and Backspace returns to the latest trace. Click a bar in the peak strip to jump to that trace. |
| BLE | `LEFT` | Previous BLE channel | Lock to the previous advertising channel. |
| BLE | `RIGHT` | Next BLE channel | Lock to the next advertising channel. |
| BLE | `UP` / `DOWN` | Page through BLE devices | Up and Down page by signal level. Pause to keep the order steady. |
| BLE | `t` | Stop channel hopping | Toggle hopping across advertising channels 37-39. |
| BLE | `a` | Default BLE gain | Hold a fixed gain while catching. Restore AGC after the catch. |
| WIFI | `SPACE` | Pause reception | Pause/resume the returning view; the survey still finishes. |
| sarge, mesh, mesh_read, mesh_nodes, mesh_node, mesh_report, elrs (Pocket USB), trigger, signals, signal_info, log, radio, capture, elrs, about, badge, survey, aps, channels | `ESC` / `q` | Close panel | Return to the underlying view. |
| sarge | `f` | Feed | Fill chow. |
| sarge | `p` | Play | Start or cancel a truffle hunt. Needs two energy. Full spirit gives free practice. |
| sarge | `1` / `2` / `3` | Pick a patch | Follow the snout. A find fills spirit, costs one energy and adds a truffle if the tin has room. |
| sarge | `n` | Nap | Restore all five energy bars. |
| sarge | `s` | Snack | Spend a truffle for up to two chow and one energy. |
| sarge | `e` | Scratch an ear | Bring low spirit up to three. Clicking Sarge does the same. |
| sarge | `SPACE` | Poke | Test the sergeant's patience. |
| sarge | `t` | Show a trick | Cycle learned tricks at 3, 10 and 25 bond. |
| sarge | `l` | Restyle | Cycle all eight looks. The choice sticks. |
| sarge | `v` | Toggle visits | Turn surprise visits off or on. O always works from the main view. |
| mesh | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Browse messages with the arrows or page keys. Home follows the latest arrival. |
| mesh | `TAB` | Switch inbox and link details | View the TCP endpoint, node status and active channels. Tab returns to the inbox. |
| mesh | `ENTER` | Read selected message | Open the full message and its addressing details. |
| mesh | `n` | Browse mesh nodes | Show discovered nodes, their last-heard times and online status. |
| mesh | `c` | Connect to the mesh node | Connect to the configured TCP endpoint and read the local node. |
| mesh | `d` | Disconnect the mesh node | Release the TCP connection and keep this session's messages. |
| mesh | `m` | Write a mesh message | Compose a channel broadcast or a direct message to a node ID. |
| mesh | `r` | LoRa radio settings | Review or edit the connected node's region, modem preset, hop limit, transmit switch and power. |
| mesh_read, mesh_message, mesh_nodes, mesh_node, mesh_report, elrs (Pocket USB), signals, signal_info, radio, capture, elrs, about, badge, help, survey, aps, channels | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Up/Down move one row; Page Up/Down move a page; Home/End choose the first/last row. |
| mesh_read | `m` | Reply to message | Open a draft addressed to the same channel or direct-message peer. |
| mesh_message, mesh_radio | `ESC` | Discard edits | Return to messages. |
| mesh_message | `F1` | Message help | Show message controls and keep the current draft. |
| mesh_message | `TAB` | Switch message field | Switch between the text and recipient. Use #0 to #7 for an active channel or !1234abcd for a node. |
| mesh_message | `LEFT` / `RIGHT` | Move text cursor | Move one character within the active field. Typing and pasting insert at the cursor. |
| mesh_message | `BACKSPACE` / `DELETE` / `CTRL-U` | Erase text | Backspace removes the character before the cursor. Delete removes the next one. Ctrl-U clears the field. |
| mesh_message | `ENTER` | Send mesh text | In the recipient field, accept the address. In the text field, submit the message to the node. |
| mesh_radio | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select LoRa setting | Select the radio setting to edit. |
| mesh_radio | `LEFT` / `RIGHT` | Change LoRa value | Stage the previous or next value for the selected setting. |
| mesh_radio | `ENTER` | Save LoRa settings | Write the edited settings to the local node. Reconnect to check the values after a restart. |
| mesh_nodes | `ENTER` | Inspect node | Read the selected node's reported telemetry and link data. |
| mesh_node | `m` | Message node | Open a direct message addressed to this node. |
| mesh_node | `t` | Choose telemetry report | Select a telemetry report to request from this node. |
| mesh_report | `ENTER` | Request telemetry | Ask this peer for the selected report. Its reply appears in node details. |
| elrs (Pocket USB) | `c` | Connect Pocket USB trainer | Props off; verify trainer mapping and physical ARM ownership. Open Pocket USB and request fixed minimum-throttle bench channels. |
| elrs (Pocket USB), elrs | `d` | Disconnect ELRS transport | Stop outgoing channels and close the serial port; this sends no landing command. |
| trigger | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` | Set trigger level | Up/Down change 1 dB, Page Up/Down change 10 dB. Home sets 3 dB above the latest peak. |
| trigger | `ENTER` | Arm trigger | Resume LIVE and wait for a new spectrum to reach this level. |
| trigger | `x` | Disarm trigger | Stop waiting. A frozen trace stays paused. |
| features | `ESC` / `q` / `/` / `F2` | Close feature menu | Return to the view without running the selected action. |
| features | `LEFT` / `RIGHT` / `TAB` / `SHIFT-TAB` | Change workflow | Left and Shift-Tab choose the previous workflow; Right and Tab choose the next. |
| features, feature_search | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select action | Up/Down select a row; Page Up/Down move a page; Home/End choose the first/last action. |
| features | `ENTER` | Run selected action | Run the selected action, or use its shortcut or alias in the current workflow. |
| feature_search | `ESC` / `F7` | Cancel search | Return to the menu or main view without running an action. |
| feature_search | `BACKSPACE` / `CTRL-U` | Edit search | Backspace removes one character. Ctrl-U clears the search. |
| feature_search | `F1` | Search help | Show search controls and keep the query. |
| feature_search | `ENTER` | Run selected action | Enter runs the selected result. Letters, digits and spaces type into the search. |
| signals, aps, channels | `ENTER` | Tune selected row | Tune the frozen selected signal, network or channel and close the panel. |
| signals | `i` | Carrier type evidence | Inspect the selected signal's measured evidence; return to the same list. |
| signals | `6` | Video at selected signal | Open video at the selected signal's frequency; requires C5. |
| signal_info | `ENTER` | Return to signals | Restore the original signal list, selection and scroll position. |
| log, radio, about, badge | `ENTER` | Close panel | Return to the underlying view. |
| log | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Up/Down and Page Up/Down browse a frozen event log; Home goes to its start. End loads the latest events and resumes following. |
| radio | `r` | Refresh diagnostics | Request receiver status again; briefly stops streams. |
| radio | `l` | Toggle LED | Toggle the receiver's indicator LED. |
| capture | `ENTER` | Capture I/Q | Save one I/Q snapshot at the displayed settings (SigMF). |
| elrs | `c` | Connect ELRS bridge | Props off; verify AETR and AUX1 ARM-high. Open the configured bridge and send fixed minimum-throttle bench channels. |
| elrs | `b` | Request ELRS binding | Put the receiver in bind mode, then request binding from the responding TX; this does not confirm pairing. |
| badge | `b` | Start / stop the badge link | Start serving the badge: hog listens for it and puts its own Wi-Fi network on the air when a radio is free. Stopping ends both and gives the radio back. |
| badge | `p` | Picture interval | Send the badge a picture every 1, 2, 5, 15 or 60 seconds. A button is answered at once whatever the interval. |
| badge | `s` | Sleep between pictures | Let the badge switch off between pictures for 1, 5, 15 or 60 minutes, or keep it connected. The badge keeps this setting itself. |
| badge | `w` | White background | Draw the badge's pictures black on white, or white on black as the terminal is. |
| badge | `r` | Redraw the badge's display | Clear the e-paper's ghosts with one slow, clean redraw. |
| help | `ESC` / `q` | Close panel | Restore the retained parent panel, or return to the main view. Help keys do not nest help. |
| help | `ENTER` | Close panel | Restore the retained parent panel, or return to the main view. |
| help | `TAB` / `SHIFT-TAB` | Jump between help sections | Tab jumps to the next heading. Shift-Tab goes back. Both wrap around. |
| survey | `b` / `d` / `LEFT` / `RIGHT` | Survey settings | b cycles bands; Left/Right choose a channel; d cycles dwell time. |
| survey | `ENTER` | Start survey | Start a passive Wi-Fi scan using the selected settings. |
| vtx | `s` | Scan / stop video | Scan 5.8 GHz presets, or stop the scan. |
| vtx | `n` | Find next video | Seek the next video preset. |
| vtx | `LEFT` / `RIGHT` | Video channel | Choose the previous or next video channel. |
| vtx | `UP` / `DOWN` | Video frequency | Step video frequency up/down by 1 MHz. |
| vtx | `d` | Video dwell | Cycle video scan dwell time. |
| vtx | `ESC` / `q` / `ENTER` | Close video | Stop video and restore the previous view and cursor. |
| Frequency entry | `0` / `1` / `2` / `3` / `4` / `5` / `6` / `7` / `8` / `9` / `.` | Frequency digits | Insert MHz digits and one decimal point at the cursor. Terminals supporting bracketed paste insert one MHz value without submitting it. |
| Frequency entry | `BACKSPACE` | Erase digit | Remove the character before the cursor. |
| Frequency entry | `DELETE` | Delete digit | Remove the character after the cursor. |
| Frequency entry | `LEFT` / `RIGHT` / `HOME` / `END` | Move cursor | Left/Right move the cursor; Home/End go to the start/end of the frequency. |
| Frequency entry | `CTRL-U` | Clear frequency | Clear the pending frequency and validation message; keep entry open. |
| Frequency entry | `ENTER` | Tune frequency | Validate and tune the entered MHz value in the owning workflow. |
| Frequency entry | `ESC` | Cancel frequency | Discard the frequency entry and return to its owning workflow. |
<!-- END GENERATED KEYS c5 -->

</details>

<details>
<summary>AIO v2 RTL-SDR keys</summary>

<!-- BEGIN GENERATED KEYS aiov2 -->
### AIO v2 keyboard reference

Generated by `python3 -m hog --keys aiov2`.
Context names identify the main receiver mode or the panel that owns input.
Keys separated by `/` share a control; the meaning states directional differences.
Shortcuts remain available when compact menus or footers hide their hints.

| Context | Keys / aliases | Action | Meaning |
| --- | --- | --- | --- |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `1` | FM panorama | Sweep the default band; restore its saved cursor. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `2` | Next panorama preset | Switch band and start its panorama sweep. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `3` | Live spectrum | Inspect the spectrum at the cursor frequency. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA, DATA | `ENTER` | Live spectrum | Inspect the spectrum at the cursor frequency. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `s` | Signals | Inspect carrier candidates; Enter tunes, i explains. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `P` | Krakow presets | Browse FM stations, amateur repeaters and airband. Enter tunes the selected mode and carrier. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `4` | FM broadcast audio | Listen to 87.5-108 MHz mono FM. Requires aplay. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `5` | NFM voice | Listen to analog narrowband FM; requires aplay. Voice tunes 29.05-1740 MHz. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `6` | AM voice | Listen to analog AM voice; requires aplay. Voice tunes 29.05-1740 MHz. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `8` | USB voice | Listen to upper sideband, 300-2700 Hz above the dial frequency; requires aplay. Tunes 0.35-1740 MHz, except 28.8 up to 29.05 MHz. The 250 kHz LO offset stays on one HF path. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `9` | LSB voice | Listen to lower sideband, 300-2700 Hz below the dial frequency; requires aplay. Tunes 0.35-1740 MHz, except 28.8 up to 29.05 MHz. The 250 kHz LO offset stays on one HF path. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `0` | CW | Listen to CW with the dial carrier as a 700 Hz tone in a 500 Hz filter; requires aplay. Tunes 0.35-1740 MHz, except 28.8 up to 29.05 MHz. The 250 kHz LO offset stays on one HF path. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA, airband | `-` | Volume down | Lower audio playback volume by ten percent. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA, airband | `+` / `=` | Volume up | Raise audio playback volume by ten percent. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA, airband | `m` | Mute audio | Mute or unmute audio playback. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA | `j` | Seek previous station | Search downward for an FM broadcast candidate. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA | `k` | Seek next station | Search upward for an FM broadcast candidate. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `ESC` | Stop station seek | Stop the current FM broadcast search. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, airband | `,` | Lower voice squelch | Lower squelch by 1 dB; zero opens the audio. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, airband | `.` | Raise voice squelch | Raise squelch by 1 dB to reject weaker audio. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `7` | Aircraft / ADS-B | Receive local aircraft reports. Default 1090 MHz uses readsb. Selecting aircraft mode again retries a stopped decoder. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA, DATA | `S` | Wi-Fi survey settings | Wi-Fi survey is unavailable on AIO v2. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `W` | Wi-Fi networks | Wi-Fi survey is unavailable on AIO v2. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `o` | Span occupancy | Fraction of bins at or above the noise floor + 8 dB over 8 s. Levels stay uncalibrated dBFS. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `T` | TETRA downlink | Decode one TETRA downlink and play confirmed clear speech. T retries after a decoder or playback error. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `I` | APRS, AIS and sensors | Read AX.25 packets, marine AIS or weather sensors (rtl_433). Left/Right changes preset. I retries a stopped decoder. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA, DATA, airband | `f` | Enter frequency | Type a frequency in MHz; Enter tunes, Esc cancels. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA, airband | `g` | Gain down | Lower receiver gain by one step. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA, airband | `G` | Gain up | Raise receiver gain by one step. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA, airband | `a` | Automatic gain | On AIO, hog steps the tuner gain on continuous streams. Snapshots use hardware AGC. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `r` | Sample rate | Cycle the live spectrum sample rate. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `n` | FFT size | Cycle the live spectrum FFT size. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `v` | Spectrum averages | Cycle the number of spectra averaged per result. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `t` | Use continuous acquisition | Continuous acquisition needs C5; AIO v2 uses snapshots. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `i` | Radio diagnostics | Read receiver status; opening this briefly stops streams. |
| PANO, LIVE | `LEFT` / `RIGHT` | Tune frequency | Step the cursor or centre by 10 kHz. |
| PANO, LIVE | `PGUP` / `PGDN` / `HOME` / `END` | Tune page / band edges | Page keys step 20 MHz; Home/End choose panorama band or receiver-window edges. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA | `V` | Show isometric history | Switch flat spectrum/waterfall and isometric history. Changing the spectrum style keeps the receiver mode. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA | `p` | Enable peak hold | Toggle the peak trace for the displayed spectrum. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `w` | Hide labels | Toggle carrier candidates and surveyed network labels. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA | `z` | Automatic dB range | Fit the displayed level range to the received spectrum. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `d` | Delta marker at cursor | Reference the cursor; the readout then shows offset and level difference. Setting the marker again at its current reference clears it. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `D` | Clear delta marker | Remove the delta reference from the spectrum. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `[` | Lower dB floor | Lower the display floor by 5 dB; disable auto range. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `]` | Raise dB floor | Raise the display floor by 5 dB; disable auto range. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `{` | Lower dB ceiling | Lower the display ceiling by 5 dB; disable auto range. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, TETRA | `}` | Raise dB ceiling | Raise the display ceiling by 5 dB; disable auto range. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA | `x` | Clear spectrum history | Clear peak traces and the waterfall. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA, airband | `SPACE` | Pause reception | Pause or resume receiver acquisition. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `c` | Capture I/Q | Review then save one I/Q snapshot (SigMF); briefly stops streams. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `l` | Event log | Inspect recent receiver events and errors. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA, sarge, mesh, mesh_read, mesh_radio, mesh_nodes, mesh_node, mesh_report, elrs (Pocket USB), trigger, features, signals, signal_info, log, radio, capture, elrs, about, badge, rds, presets, aircraft, aircraft_source, aircraft_stats | `h` / `?` / `F1` | Keyboard help | Read shortcuts and measurement limitations. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `q` | Quit | Close the application and release the receiver. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `F8` | ELRS drone setup | Open Air65 II bench setup and telemetry for a CRSF module bridge or Pocket USB trainer. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `F6` | Meshtastic messages | Read and send mesh text or configure the LoRa node. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `O` | Sgt. Warhog pet | Visit Sarge, feed the pig or switch surprise visits off and on. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `F4` | About SPECTRUMHOG | Show the logo, the version, the session's receivers and the licence. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `F5` | Badger 2040 W badge | Show the e-paper badge's link, battery and settings; start or stop the link. |
| All contexts | `F10` / `CTRL-C` | Quit from any context | Close the application, including from panels and frequency entry. |
| All contexts | `CTRL-L` | Redraw screen | Repaint the terminal from any view; keep reception, selection and pending input. |
| All contexts | `F9` | Next colour theme | Switch to the next colour theme (WarHog, DOS cyan, Neon, Grayscale); the choice is kept for later sessions. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `/` / `F2` | Feature menu | Browse grouped controls for the active receiver. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `TAB` | Next mode | Cycle panorama, live spectrum and BLE when supported. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA, features | `F7` | Find an action | Search the current receiver's menu by name, group, shortcut or description. |
| LIVE | `!` | Single-shot trigger | Freeze on the first new peak at or above a chosen dB level. Space disarms and toggles pause. The trigger checks source bins before peak hold. It saves no I/Q. Gaps between snapshots can hide short bursts. |
| LIVE | `UP` / `DOWN` / `BACKSPACE` | Review paused traces | While paused, Up goes older, Down newer and Backspace returns to the latest trace. Click a bar in the peak strip to jump to that trace. |
| LIVE, FM, NFM, AM, USB, LSB, CW | `b` | IF filter | Auto follows the sample rate. Audio stays at 1.2 MHz or wider. |
| FM, NFM, AM, USB, LSB, CW, airband | `C` | Record audio | Write the audio to captures/*.wav; voice modes skip closed squelch. |
| FM | `R` | RDS station data | Programme service, radiotext, type, clock and alternative frequencies. |
| FM | `LEFT` / `RIGHT` | Tune frequency | Step the cursor or centre by 100 kHz. |
| FM | `PGUP` / `PGDN` / `HOME` / `END` | Tune page / band edges | Page keys step 1 MHz. Home/End choose 87.5 / 108 MHz. |
| NFM, AM, USB, LSB, CW, airband | `e` | Noise reduction on | Spectral noise reduction of the voice audio. AM and NFM still track the carrier. |
| NFM, AM, TETRA | `LEFT` / `RIGHT` | Tune frequency | Step the cursor or centre by 6.25 kHz. |
| NFM, AM, TETRA | `PGUP` / `PGDN` / `HOME` / `END` | Tune page / band edges | Page keys step 1 MHz; Home/End choose 29.05 / 1740 MHz. |
| USB, LSB, CW | `LEFT` / `RIGHT` | Tune frequency | Step the cursor or centre by 1 kHz. |
| USB, LSB, CW | `PGUP` / `PGDN` / `HOME` / `END` | Tune page / band edges | Page keys step 100 kHz and skip 28.8 up to 29.05 MHz; Home/End choose 0.35 / 1740 MHz. |
| ADSB | `u` | Aircraft source | Hold one source or scan all. Left/Right sets the dwell time. |
| ADSB | `ENTER` | Aircraft telemetry | Inspect the selected aircraft's received telemetry. |
| ADSB | `L` | Listen to airband | Listen to AM. Esc resumes aircraft decoding. |
| ADSB | `m` | Show aircraft map | Switch between the aircraft map and telemetry list. |
| ADSB | `s` | Sort aircraft | Cycle address, age, altitude, range or signal order. |
| ADSB | `f` | Filter aircraft | Cycle all, positioned, airborne, ground, watched (if saved) and military (with DB). |
| ADSB | `F` | Find aircraft | Find a callsign or address. Tab opens the watchlist. Search by registration, type or squawk. MIL finds military database flags. |
| ADSB | `H` | Search aircraft history | Find a report from the last five minutes. Enter replays the selected frame. |
| ADSB, aircraft, aircraft_search | `*` | Watch or unwatch aircraft | Save or remove this address. The log shows live arrivals. |
| ADSB, aircraft | `M` | Mute aircraft cues | Toggle arrival/departure callouts; shares the audio mute and volume. |
| ADSB | `S` | Session statistics | Totals, peaks, altitude bands and observed coverage for this run. |
| ADSB | `A` | Colour by altitude | Colour aircraft by reported altitude band; emergencies stay red. |
| ADSB | `-` | Zoom out | Show a wider aircraft map range. |
| ADSB | `+` / `=` | Zoom in | Show a narrower aircraft map range. |
| ADSB | `w` | Hide map labels | Toggle labels on the aircraft map. |
| ADSB | `o` | Show coverage outline | Outline this session's farthest report in each bearing sector. |
| ADSB | `[` | Rewind 10 seconds | Inspect retained aircraft history; reception continues. |
| ADSB | `]` | Forward 10 seconds | Move forward through retained aircraft history. |
| ADSB | `{` | Rewind 60 seconds | Inspect up to five minutes of retained RAM history. |
| ADSB | `}` | Forward 60 seconds | Move forward through retained aircraft history. |
| ADSB | `\` | Return to live | Leave history replay and show the latest reports. |
| ADSB | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select aircraft | Move through the aircraft list; Page keys move a screen, Home/End choose the ends. |
| ADSB | `ESC` | Return to live spectrum | Leave aircraft reception and return to live spectrum. |
| ADSB | `b` | IF filter | Aircraft decoding and the airband scan stay on the sample-rate filter. |
| ADSB | `r` | Sample rate | The selected aircraft decoder sets the sample rate. |
| ADSB | `n` | FFT size | Ignored during aircraft reception. |
| ADSB | `v` | Spectrum averages | Ignored during aircraft reception. |
| ADSB | `t` | Use continuous acquisition | Ignored during aircraft reception. |
| ADSB | `LEFT` / `RIGHT` | Tune frequency | The aircraft receiver stays at 1090 MHz. |
| DATA | `LEFT` / `RIGHT` / `PGUP` / `PGDN` / `HOME` / `END` | Change data preset | Left/Right or page keys cycle presets. Home/End go to the first/last. |
| DATA | `UP` / `DOWN` / `BACKSPACE` | Read paused reports | Pause with Space. Up/Down scroll the text and Backspace returns to the newest report. |
| sarge, mesh, mesh_read, mesh_nodes, mesh_node, mesh_report, elrs (Pocket USB), trigger, signals, signal_info, log, radio, capture, elrs, about, badge, rds, presets, aircraft, aircraft_source, aircraft_stats | `ESC` / `q` | Close panel | Return to the underlying view. |
| sarge | `f` | Feed | Fill chow. |
| sarge | `p` | Play | Start or cancel a truffle hunt. Needs two energy. Full spirit gives free practice. |
| sarge | `1` / `2` / `3` | Pick a patch | Follow the snout. A find fills spirit, costs one energy and adds a truffle if the tin has room. |
| sarge | `n` | Nap | Restore all five energy bars. |
| sarge | `s` | Snack | Spend a truffle for up to two chow and one energy. |
| sarge | `e` | Scratch an ear | Bring low spirit up to three. Clicking Sarge does the same. |
| sarge | `SPACE` | Poke | Test the sergeant's patience. |
| sarge | `t` | Show a trick | Cycle learned tricks at 3, 10 and 25 bond. |
| sarge | `l` | Restyle | Cycle all eight looks. The choice sticks. |
| sarge | `v` | Toggle visits | Turn surprise visits off or on. O always works from the main view. |
| mesh | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Browse messages with the arrows or page keys. Home follows the latest arrival. |
| mesh | `TAB` | Switch inbox and link details | View the TCP endpoint, node status and active channels. Tab returns to the inbox. |
| mesh | `ENTER` | Read selected message | Open the full message and its addressing details. |
| mesh | `n` | Browse mesh nodes | Show discovered nodes, their last-heard times and online status. |
| mesh | `c` | Connect to the mesh node | Connect to the configured TCP endpoint and read the local node. |
| mesh | `d` | Disconnect the mesh node | Release the TCP connection and keep this session's messages. |
| mesh | `m` | Write a mesh message | Compose a channel broadcast or a direct message to a node ID. |
| mesh | `r` | LoRa radio settings | Review or edit the connected node's region, modem preset, hop limit, transmit switch and power. |
| mesh_read, mesh_message, mesh_nodes, mesh_node, mesh_report, elrs (Pocket USB), signals, signal_info, radio, capture, elrs, about, badge, help, rds, presets, aircraft, aircraft_search, aircraft_source, aircraft_stats | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Up/Down move one row; Page Up/Down move a page; Home/End choose the first/last row. |
| mesh_read | `m` | Reply to message | Open a draft addressed to the same channel or direct-message peer. |
| mesh_message, mesh_radio | `ESC` | Discard edits | Return to messages. |
| mesh_message | `F1` | Message help | Show message controls and keep the current draft. |
| mesh_message | `TAB` | Switch message field | Switch between the text and recipient. Use #0 to #7 for an active channel or !1234abcd for a node. |
| mesh_message | `LEFT` / `RIGHT` | Move text cursor | Move one character within the active field. Typing and pasting insert at the cursor. |
| mesh_message | `BACKSPACE` / `DELETE` / `CTRL-U` | Erase text | Backspace removes the character before the cursor. Delete removes the next one. Ctrl-U clears the field. |
| mesh_message | `ENTER` | Send mesh text | In the recipient field, accept the address. In the text field, submit the message to the node. |
| mesh_radio | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select LoRa setting | Select the radio setting to edit. |
| mesh_radio | `LEFT` / `RIGHT` | Change LoRa value | Stage the previous or next value for the selected setting. |
| mesh_radio | `ENTER` | Save LoRa settings | Write the edited settings to the local node. Reconnect to check the values after a restart. |
| mesh_nodes | `ENTER` | Inspect node | Read the selected node's reported telemetry and link data. |
| mesh_node | `m` | Message node | Open a direct message addressed to this node. |
| mesh_node | `t` | Choose telemetry report | Select a telemetry report to request from this node. |
| mesh_report | `ENTER` | Request telemetry | Ask this peer for the selected report. Its reply appears in node details. |
| elrs (Pocket USB) | `c` | Connect Pocket USB trainer | Props off; verify trainer mapping and physical ARM ownership. Open Pocket USB and request fixed minimum-throttle bench channels. |
| elrs (Pocket USB), elrs | `d` | Disconnect ELRS transport | Stop outgoing channels and close the serial port; this sends no landing command. |
| trigger | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` | Set trigger level | Up/Down change 1 dB, Page Up/Down change 10 dB. Home sets 3 dB above the latest peak. |
| trigger | `ENTER` | Arm trigger | Resume LIVE and wait for a new spectrum to reach this level. |
| trigger | `x` | Disarm trigger | Stop waiting. A frozen trace stays paused. |
| features | `ESC` / `q` / `/` / `F2` | Close feature menu | Return to the view without running the selected action. |
| features | `LEFT` / `RIGHT` / `TAB` / `SHIFT-TAB` | Change workflow | Left and Shift-Tab choose the previous workflow; Right and Tab choose the next. |
| features, feature_search | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select action | Up/Down select a row; Page Up/Down move a page; Home/End choose the first/last action. |
| features | `ENTER` | Run selected action | Run the selected action, or use its shortcut or alias in the current workflow. |
| feature_search | `ESC` / `F7` | Cancel search | Return to the menu or main view without running an action. |
| feature_search, aircraft_search | `BACKSPACE` / `CTRL-U` | Edit search | Backspace removes one character. Ctrl-U clears the search. |
| feature_search, aircraft_search | `F1` | Search help | Show search controls and keep the query. |
| feature_search | `ENTER` | Run selected action | Enter runs the selected result. Letters, digits and spaces type into the search. |
| signals | `ENTER` | Tune selected row | Tune the frozen selected signal, network or channel and close the panel. |
| signals | `i` | Carrier type evidence | Inspect the selected signal's measured evidence; return to the same list. |
| signals | `T` | Decode selected TETRA carrier | Tune the selected signal and start the TETRA decoder. |
| signals | `I` | Read data at signal | Try APRS, AIS or sensor decoding on the selected channel. |
| signal_info | `ENTER` | Return to signals | Restore the original signal list, selection and scroll position. |
| log, radio, about, badge, rds, aircraft, aircraft_stats | `ENTER` | Close panel | Return to the underlying view. |
| log | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Up/Down and Page Up/Down browse a frozen event log; Home goes to its start. End loads the latest events and resumes following. |
| radio | `r` | Refresh diagnostics | Request receiver status again; briefly stops streams. |
| capture | `ENTER` | Capture I/Q | Save one I/Q snapshot at the displayed settings (SigMF). |
| elrs | `c` | Connect ELRS bridge | Props off; verify AETR and AUX1 ARM-high. Open the configured bridge and send fixed minimum-throttle bench channels. |
| elrs | `b` | Request ELRS binding | Put the receiver in bind mode, then request binding from the responding TX; this does not confirm pairing. |
| badge | `b` | Start / stop the badge link | Start serving the badge: hog listens for it and puts its own Wi-Fi network on the air when a radio is free. Stopping ends both and gives the radio back. |
| badge | `p` | Picture interval | Send the badge a picture every 1, 2, 5, 15 or 60 seconds. A button is answered at once whatever the interval. |
| badge | `s` | Sleep between pictures | Let the badge switch off between pictures for 1, 5, 15 or 60 minutes, or keep it connected. The badge keeps this setting itself. |
| badge | `w` | White background | Draw the badge's pictures black on white, or white on black as the terminal is. |
| badge | `r` | Redraw the badge's display | Clear the e-paper's ghosts with one slow, clean redraw. |
| help | `ESC` / `q` | Close panel | Restore the retained parent panel, or return to the main view. Help keys do not nest help. |
| help | `ENTER` | Close panel | Restore the retained parent panel, or return to the main view. |
| help | `TAB` / `SHIFT-TAB` | Jump between help sections | Tab jumps to the next heading. Shift-Tab goes back. Both wrap around. |
| presets | `LEFT` / `RIGHT` / `TAB` | Change preset group | Left goes back. Right or Tab advances through FM, NFM and AM. |
| presets | `ENTER` | Tune preset | Start listening on the highlighted carrier in the indicated mode. |
| aircraft | `[` / `]` / `{` / `}` / `\` | Replay aircraft history | [ / ] move -/+10 seconds; { / } move -/+60 seconds; \ returns to live aircraft reports. |
| aircraft | `SPACE` | Pause / resume reception | Pause or resume acquisition while inspecting this aircraft. |
| aircraft | `LEFT` / `RIGHT` | Previous / next aircraft | Inspect the previous or next aircraft in the current ordering. |
| aircraft | `L` | Listen to assigned channel | Tune AM to this aircraft's recent VDL2 voice assignment from live telemetry. |
| aircraft_search | `ESC` | Cancel aircraft search | Return to the list or map without jumping to a result. |
| aircraft_search | `TAB` | Switch watchlist | Switch between all and watched contacts. In history only recorded matches appear. |
| aircraft_search | `LEFT` / `RIGHT` | Search frame or history | Left searches the displayed frame. Right searches five minutes across all recorded sources. |
| aircraft_search | `ENTER` | Select search result | Enter selects the address and opens the recorded frame for a history result. |
| aircraft_source | `ENTER` | Use source | Retune the AIO and remember this source for the next launch. |
| aircraft_source | `LEFT` / `RIGHT` | Scan all | Select Scan all and change the seconds spent on each available source. |
| aircraft_stats | `x` | Reset session statistics | Clear the session's accumulated aircraft statistics. |
| airband | `p` | Saved channels | Switch between saved channels and recent scan hits. |
| airband | `s` | Activity scan | Scan 118-137 MHz for channels above squelch; toggle scan off. |
| airband | `n` | Lock out channel | Skip this channel until lockouts are cleared. |
| airband | `N` | Next channel | Move to the next scan channel without locking out this one. |
| airband | `v` | Speech scan | Scan for speech; needs the optional WebRTC detector. |
| airband | `d` | Scan reply wait | Cycle reply wait through 1, 3, 5 and 10 seconds. Current wait: 3 seconds. |
| airband | `ESC` / `q` / `L` | Return to 1090 MHz | End listening and resume the selected aircraft decoder. |
| airband | `LEFT` / `RIGHT` | Tune 25 kHz | Step airband frequency down/up by 25 kHz; wheel also tunes. Stops scanning. |
| airband | `UP` / `DOWN` | Tune 8.33 kHz | Step airband frequency up/down by 8.33 kHz; stops scanning. |
| airband | `PGUP` / `PGDN` | Tune 1 MHz | Step airband frequency down/up by 1 MHz; stops scanning. |
| airband | `HOME` / `END` | Airband edges | Tune to 118 / 136.975 MHz; stops scanning. |
| airband | `r` | Clear lockouts | Allow skipped scan channels again. |
| airband | `R` | Reload saved channels | Reload the channel configuration from disk. |
| airband | `h` / `?` / `F1` | Listening help | Toggle inline listening help; Tab pages it. |
| airband | `TAB` | Next page | Page through scan hits, saved channels or inline help. |
| airband | `1` / `2` / `3` / `4` / `5` / `6` / `7` / `8` | Recall channel | Tune the numbered channel on the displayed page. |
| airband | `B` | Five-minute voice buffer | Toggle the five-minute airband audio buffer in RAM. |
| airband | `[` / `]` / `{` / `}` / `\` | Replay buffered voice | [ / ] move -/+10 seconds; { oldest; } and \ return to live audio. |
| Frequency entry | `0` / `1` / `2` / `3` / `4` / `5` / `6` / `7` / `8` / `9` / `.` | Frequency digits | Insert MHz digits and one decimal point at the cursor. Terminals supporting bracketed paste insert one MHz value without submitting it. |
| Frequency entry | `BACKSPACE` | Erase digit | Remove the character before the cursor. |
| Frequency entry | `DELETE` | Delete digit | Remove the character after the cursor. |
| Frequency entry | `LEFT` / `RIGHT` / `HOME` / `END` | Move cursor | Left/Right move the cursor; Home/End go to the start/end of the frequency. |
| Frequency entry | `CTRL-U` | Clear frequency | Clear the pending frequency and validation message; keep entry open. |
| Frequency entry | `ENTER` | Tune frequency | Validate and tune the entered MHz value in the owning workflow. |
| Frequency entry | `ESC` | Cancel frequency | Discard the frequency entry and return to its owning workflow. |
<!-- END GENERATED KEYS aiov2 -->

</details>

## Read the serial

**The Cable Marked GOOD** · A radio zine by [0ct0](https://github.com/0ct0sec)

One file per commit, in hexadecimal, from the first C5 on the bench to
the present state of the cable.

| Start at | What went wrong |
| --- | --- |
| `0x001` | We labelled the cable before we tested it. |
| `0x054` | FM works. A man immediately tries to sell us a mattress. |
| `0x073` | The pilot speaks. His plane vanishes from the live feed. |
| `0x135` | The badge joins the show. The test finishes before the ink. |
| `0x18f` | We find a missing flight and get the original question back. |

Read in order from a Git checkout. Type `/0x054` in the pager to skip
to FM or press `q` to leave.

```sh
git log --reverse \
    --format='%s%n%n%b' | less
```

## Support the project

If SPECTRUMHOG earned a place on your bench,
[buy 0ct0 a coffee](https://buymeacoffee.com/0ct0). Entirely optional.
The code still boots without one, which is more than we can say for its
authors.

## Greetz and licence

SPECTRUMHOG by [0ct0](https://github.com/0ct0sec).

ESPARGOS got raw I/Q out of an ESP32. ESPsoup brought that work to the C5.
Every time the C5 waterfall moves, you're looking at their work too. The pig
and any damage done to the English language are ours. SPECTRUMHOG is GPL-3.0.
[Licence](LICENSE) · [Project credits](NOTICE) · [Firmware lineage](firmware/NOTICE)

Greetz to the other end of the workbench, where the pig and the horse have
somehow been left in charge of the label maker again.
[M5PORKCHOP](https://github.com/0ct0sec/M5PORKCHOP) · [KEY-HORSE](https://github.com/0ct0s3c/m5khorse-flasher)

**Errata / file 0x001.** GOOD charges a phone beautifully. We put it
beside a data cable, labelled the second one GOOD and went to bed.

In the morning there were two of the bastards.
