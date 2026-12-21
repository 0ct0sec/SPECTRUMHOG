# SPECTRUMHOG operator manual

[README](../README.md) · [Field guide](../wiki/Home.md) · [Install](#debian-package) · [Keys](../README.md#keyboard-reference) · [Troubleshooting](#troubleshooting)

**The Cable Marked GOOD** · Service edition · [0ct0](https://github.com/0ct0sec)

The red light came on, the pig appeared and the waterfall started
moving. We signed the cable off. Then we found `--demo` in the command
line. Here's how to check each part of the receiver separately.

## Find a procedure

| Job | Start here | Go further |
| --- | --- | --- |
| Install or update | [Quick start](#quick-start) · [Package](#debian-package) · [Checkout](#run-from-a-checkout) | [Identify a build](#which-copy-is-running) · [Upgrade or remove](#upgrade-or-remove) · [Rebuild](#rebuild-from-a-debian-source-package) |
| Start receiving | [Choose a radio](#choose-a-receiver) · [Dependencies](#receiver-dependencies) | [Choose a mode](#choose-a-starting-mode) · [Application menu](#python-environment-for-the-application-menu) · [Run without a terminal](#dump-a-frame) |
| Drive the terminal | [First controls](#first-controls) · [Find an action](#feature-menu-and-search) · [Find text](#search-help-and-the-event-log) | [Status bars](#reading-the-header-and-status-bars) · [Themes](#colour-themes) · [Sarge](#sgt-warhog) |
| Measure a signal | [Switch radios](#switching-aio-c5-and-ac1200) · [Read a sweep](#reading-the-spectrum-and-waterfall) · [Flat and isometric](#flat-and-isometric-views) | [Trigger](#catch-a-burst-in-live) · [Frozen traces](#review-the-last-32-traces) · [Carrier labels](#carrier-labels) |
| Save evidence | [Recordings and settings](#recordings-and-saved-settings) · [Check I/Q files](#check-an-iq-recording) | [WAV audio](#audio-recording) · [Aircraft sightings](#sighting-log) · [Temporary settings](#try-a-temporary-profile) |
| Tune the AIO v2 | [Setup](#aio-v2-rtl-sdr) · [Kraków presets](#kraków-presets) · [FM and RDS](#fm-broadcast-audio) | [AM and NFM](#analog-amnfm-voice) · [Sideband and CW](#usb-lsb-and-cw-audio) · [DATA](#aprs-ais-and-weather-sensors) · [TETRA](#tetra-downlink) |
| Follow aircraft | [Sources](#offline-aircraft-sources) · [Decoders](#install-aircraft-decoders) · [Map and rewind](#aircraft-map-and-rewind) · [Find and watch](#find-and-watch-aircraft) | [Airband](#listen-to-airband) · [Channels](#saved-listening-channels) · [Speech follow](#airband-speech-follow) |
| Use the C5 | [Limits](#c5-receiver-limits) · [Firmware](#building-the-firmware) · [Start a survey](#c5-wi-fi-surveys) | [Bluetooth LE](#c5-bluetooth-le-table) · [Analog video](#analog-vtx-video) · [Fusion](#fusion-video) |
| Survey Wi-Fi | [Companion](#independent-wi-fi-companion) · [Standalone card](#standalone-wi-fi-view) | [Channel activity](#channel-activity) · [Experimental snapshots](#ac1200-workspace) · [Rollback](#snapshot-build-and-rollback) |
| Connect a second device | [Meshtastic](#meshtastic-messages-and-lora-settings) · [Badger](#badger-2040-w-remote-head) · [Pair a badge](#badge-installation) | [Desktop power](#aio-v2-desktop-power-controls) · [ELRS bench setup](#elrs-drone-setup-and-telemetry) · [Pocket USB](#pocket-usb-bench-checks) |
| Diagnose a problem | [Startup](#installation-and-startup) · [Reception](#reception-and-playback) · [Files and settings](#files-and-settings) | [Badge link](#when-it-does-not-connect) · [Report a problem](../wiki/Troubleshooting-and-Support.md#report-a-problem) |
| Check a build | [Offline tests](#checks) · [Display checks](#repeatable-checks) | [AIO measurements](#hardware-validation) · [C5 measurements](#hardware-validation-history) · [Recreate the illustrations](#recreate-the-illustrations) |

Open any screenshot for the full **2560×1440** terminal frame.
The [two spectrum views](#recorded-fm-spectrum) and [FM audio display](#fm-broadcast-audio)
marked `RF REPLAY` use recorded AIO v2 samples. The other screens use the
C5 demo or offline fixtures, including all aircraft, alerts and network names.

## Quick start

1. **Check the display.** Install the [Debian package](#debian-package)
   and run `spectrumhog --demo` in a terminal at least 40 columns wide
   and 12 rows high. Or [run the demo from source](#run-from-a-checkout).
   Look for `DEMO` in the status line and a moving 2.4 GHz waterfall.
2. **Check the controls.** Press Left or Right. The cursor frequency
   moves. `PEAK` still follows the loudest bin. Press `V` to turn the
   history on end. Press `F10` to quit. [Read one sweep](../wiki/First-Session.md#read-one-sweep)
   explains the numbers. For a script, [dump a frame](#dump-a-frame).
3. **Check USB.** Power the receiver and [list the devices](#choose-a-receiver).
   A listing shows what Linux can see. Another program can still own the tuner.
4. **Check reception.** Start the receiver without `--demo`. Look for a fresh
   sweep, a new scan time or a decoded frame. A retained trace marked
   `OFFLINE` shows what you heard before the link failed. Press lowercase
   `l` for the log if the screen stops updating.

### Debian package

**Debian 12 or later.** Follow the [README install steps](../README.md#install-the-debian-package)
or download the `.deb` and `SHA256SUMS` from the
[v0.3.0 release](https://github.com/0ct0sec/SPECTRUMHOG/releases/tag/v0.3.0).
In the directory containing both files, check the entry for the binary
package and install it with APT.

```sh
deb=spectrumhog_0.3.0-1_all.deb
awk -v file="$deb" '$2 == file' SHA256SUMS | sha256sum -c - &&
    sudo apt install "./$deb"
```

Expect the package name followed by `OK`. If the entry is missing or the
checksum fails, APT won't start. Check the release and filename before
downloading both files again.

**Build this version from Git.** Use a trusted checkout on Debian with
Git, Bash, Python 3.11 or later and `dpkg-deb`. A host build needs no
firmware submodules.

* **Desktop.** In the checkout folder open **Install SPECTRUMHOG**
  (`Install.desktop`). Choose **Execute** if prompted. Keep the launcher
  with the checkout. The terminal stays open for the result.
* **Terminal.** From the repository root run the same build and install
  command.

```sh
./tools/build_deb.sh --install
```

The builder copies tracked files from the working tree, including local
edits, and checks the links and illustrations in the staged guides.
Only the APT step uses `sudo` as needed. APT resolves dependencies and
stops if it would need to remove packages. Review its proposed changes.

To build for another machine, omit `--install`. Copy the `.deb` and its
`.deb.sha256` file from `dist/` together. A local build can have the same
filename as the release and different contents. Keep the two builds in
separate directories. On the destination, run

```sh
sha256sum -c spectrumhog_0.3.0-1_all.deb.sha256 &&
    sudo apt install ./spectrumhog_0.3.0-1_all.deb
```

#### Which copy is running

Press F4 for the **host version**. A local build and a published package
can report the same version and Debian revision. The C5 has its own
firmware number in `i` diagnostics. Host 0.3.0 and C5 firmware 0.2.0
can be on the bench together.

| Check | Command | What it identifies |
| --- | --- | --- |
| Shell command | `command -v spectrumhog` | Which launcher your shell finds. The Debian package installs `/usr/bin/spectrumhog`. |
| Installed package | `dpkg-query -W spectrumhog` | The Debian revision on this machine. |
| Source tree | `git rev-parse --short HEAD` in the checkout | The commit you started from. Check `git status --short` for local edits. |
| Available controls | `spectrumhog --keys c5` | The launcher's own reference. From the checkout use `/usr/bin/python3 -m hog --keys c5`. |

For example, **F7 action search** shipped in v0.3.0. **Search inside help
and the log** came later. To check for it without opening a receiver, run

```sh
spectrumhog --keys c5 | grep -F 'Find text'
```

A matching row gives the shortcut. If the reference prints normally but
has no such row, browse help with Tab and the log with PgUp/PgDn.

| Debian revision | What to expect |
| --- | --- |
| `0.3.0-1` | DATA, Kraków presets, selectable aircraft scans, Sgt. Warhog and `man spectrumhog`. Desktops with launcher actions offer **Try the demo without a receiver**. |
| `0.2.0-1` | First release. Use its bundled manual and `spectrumhog --keys c5` or `spectrumhog --keys aiov2` for its controls. |

Run `spectrumhog` in a terminal from any directory. The menu entry
opens a terminal and starts automatic receiver selection. A per-user
`~/.local/share/applications/spectrumhog.desktop` can take precedence
over the packaged entry. If the menu still runs a checkout, use
`/usr/bin/spectrumhog` for the installed copy. Keep any local power
wrapper you rely on. The package leaves your radio power policy alone.

| Installed file | Purpose |
| --- | --- |
| `/usr/share/doc/spectrumhog/wiki/Home.md` | [Field guide](../wiki/Home.md) for a first session |
| `/usr/share/doc/spectrumhog/docs/operator-manual.md` | Procedures for that build, with local links and images |
| `/usr/share/spectrumhog/hog/data/` | Bundled data, including channel lists |
| `/usr/share/spectrumhog/requirements.txt` | Optional Python packages |

The package installs the host. Use a checkout to [build aircraft helpers](#install-aircraft-decoders)
or the [TETRA decoder](#tetra-downlink), [flash the C5](#build-and-flash),
[provision a Badger](#badge-installation) or run `tools/`.

#### Rebuild from a Debian source package

Download the `.dsc`, `.orig.tar.xz` and `.debian.tar.xz` files from the
[v0.3.0 release](https://github.com/0ct0sec/SPECTRUMHOG/releases/tag/v0.3.0).
Put them in an empty directory with `SHA256SUMS`. Run
`sha256sum --ignore-missing -c SHA256SUMS` and check for three `OK` lines.
These are unsigned upstream packages. Use a trusted source.

To export the same three files from Git, install `dpkg-dev` and
`xz-utils` and run `./tools/build_deb.sh --source`. It copies tracked
host files, including edits in the working tree, into archives in `dist/`.

On a clean Debian build system install `build-essential`, `debhelper`,
`dh-python`, `desktop-file-utils`, `python3-numpy` and `python3-serial`.
From the directory with the three files, run as a regular user

```sh
dpkg-source -x spectrumhog_0.3.0-1.dsc source &&
    (cd source && dpkg-buildpackage -us -uc -b)
```

The rebuild runs the demo, checks the desktop entry and offline guides
and writes the binary package one directory up. It needs no Git checkout,
network connection or receiver. The Debian changelog names the target
suite. A GitHub release does not add the package to the Debian archive.

#### Upgrade or remove

For a newer checkout, run `./tools/build_deb.sh --install` again. It picks
the file it just built even if `dist/` holds older packages. It reinstalls
the same revision when the source has changed. For a newer published
release, follow its checksum and install instructions. A local `.deb`
adds no update repository.

Quit hog before removing the package with `sudo apt remove spectrumhog`.
Your [settings and captures](#recordings-and-saved-settings), any separate
checkout, local menu overrides and optional Python environment remain in
your home directory or the working directory where you saved them.

#### Optional Python dependencies

For **F6 Meshtastic** and **airband speech follow**, run this once as
your regular desktop user after installing the package. The launcher
uses this environment on the next start. No shell activation is needed.

```sh
sudo apt install python3-venv python3-pil python3-dbus
case ${XDG_DATA_HOME-} in
    /*) data=$XDG_DATA_HOME ;;
    *)  data=$HOME/.local/share ;;
esac
hog_venv="$data/spectrumhog/venv"
/usr/bin/python3 -m venv --system-site-packages "$hog_venv"
"$hog_venv/bin/python" -m pip install -r /usr/share/spectrumhog/requirements.txt
"$hog_venv/bin/python" -m pip check
```

To update those dependencies, repeat the two pip commands with
`hog_venv` set as above. If `bin/python` there is missing or not
executable, the launcher uses `/usr/bin/python3`.

### Run from a checkout

If you already have this checkout, open its root directory. Otherwise
use Git to get the main branch. Check that the README there describes
the features and installation options you want. Older revisions can
share a host version.

```sh
git clone https://github.com/0ct0sec/SPECTRUMHOG.git
cd SPECTRUMHOG
```

On Debian with Python 3.11 or later, install the two base dependencies
and run the demo in place.

```sh
sudo apt install python3-numpy python3-serial
/usr/bin/python3 -m hog --demo
```

Use `/usr/bin/python3` to see the Debian modules even inside an active
virtual environment. In the receiver examples below, replace
`spectrumhog` with `/usr/bin/python3 -m hog` or `.venv/bin/python -m hog`.
Commands beginning with `tools/` or `.venv/` already assume a checkout.

### Python environment for the application menu

For a checkout with the full set of Python dependencies, use a local
environment. It shares Debian's NumPy, serial, Pillow and D-Bus modules.

```sh
sudo apt install python3-venv python3-numpy python3-serial python3-pil python3-dbus
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
.venv/bin/python -m hog --demo
```

For a custom **SPECTRUMHOG** desktop entry, set `Path` to the checkout
and use the absolute path to `.venv/bin/python` before `-m hog` on the
`Exec` line. The packaged entry has its [own environment](#optional-python-dependencies).

### Choose a receiver

Plug in the radios before starting `spectrumhog`. Automatic selection
tries AIO v2 first, then C5, then AC1200. With none attached it waits
for the AIO. Detection runs at startup. Each tuner opens when selected.

| Receiver | Check USB first | Start this receiver |
| --- | --- | --- |
| AIO v2 | `spectrumhog --list-devices` | `spectrumhog --radio aiov2` retries even if the SDR is off. |
| XIAO ESP32-C5 | `/usr/bin/python3 -m serial.tools.list_ports 303A:1001` | `spectrumhog --radio c5` uses the detected port. |
| Stock AC1200 | `spectrumhog --list-wifi` | `spectrumhog --radio ac1200` starts a survey. Add `--monitor` for a dedicated live monitor. |

Run each listing on its own. Put `--device`, `--wifi-interface`,
`--theme` and other launch options on the receiver command.

For AIO with a specific C5 port and any detected AC1200, run
`spectrumhog --radio aiov2 --port /dev/ttyACM0`. Press `W` then `r`
to scan with the card while the AIO keeps receiving. To monitor live
frames, let the scan finish, press Esc and use `F3` to select the card.
[Switching receivers](#switching-aio-c5-and-ac1200) stops the current
tuned stream.

### Choose a starting mode

`--radio` chooses the hardware. `--mode` chooses what to do with it.
**Frequencies are in MHz.** A dial setting by itself opens LIVE on a
spectrum receiver. For example, these three commands use the same
frequency. Only the last one puts the programme on the speaker.

| What you want at 98 MHz | Command |
| --- | --- |
| Sweep the FM band | `spectrumhog --radio aiov2 --mode PANO --band fm --frequency 98` |
| Watch a tuned spectrum | `spectrumhog --radio aiov2 --frequency 98` |
| Play FM audio | `spectrumhog --radio aiov2 --mode FM --frequency 98` |

For PANO the cursor must fall inside the selected band. Mode names use
capitals. Run `spectrumhog --help` for the options in your build.

| Job | How to choose the channel |
| --- | --- |
| [AM or NFM](#analog-amnfm-voice), [USB, LSB or CW](#usb-lsb-and-cw-audio), [TETRA](#tetra-downlink) | Supply both `--mode` and `--frequency`. Check the mode's tuning limits. |
| [APRS, AIS or sensors](#aprs-ais-and-weather-sensors) | `--mode DATA` picks the decoder from the dial. Use `--frequency 162` for both AIS channels. |
| [Aircraft](#offline-aircraft-sources) | `--mode ADSB` uses the selected source. Set `--aircraft-source` to override it for one run. Omit `--frequency` when scanning. |
| [C5 video](#analog-vtx-video) | Tune the carrier, then press `6` in the terminal. For a test picture use `spectrumhog --demo --frequency 5880` then `6`. |
| [Stock AC1200](#standalone-wi-fi-view) | Use `--survey-band` and `--survey-channel` together for one channel. The card scans by channel number. |

### Receiver dependencies

APT normally installs the recommended playback, RTL-SDR, Wi-Fi, Pillow
and D-Bus packages. If you skipped recommendations or run a checkout,
pick the rows you need.

| Job | What to add |
| --- | --- |
| [AIO spectra and I/Q](#aio-v2-rtl-sdr) | `sudo apt install librtlsdr0` and power the SDR rail. |
| [Audio](#fm-broadcast-audio) and [aircraft cues](#aircraft-and-airband) | `sudo apt install alsa-utils` supplies `aplay`. RDS, CTCSS and WAV recording need no extra decoder. |
| [APRS, AIS and weather](#aprs-ais-and-weather-sensors) | APRS and AIS use NumPy. For sensors run `sudo apt install rtl-433`. |
| [TETRA](#tetra-downlink) | Build `hog-tetra-rx` from a checkout. |
| [Aircraft](#offline-aircraft-sources) | For 1090 MHz put `wiedehopf/readsb` on `PATH`. Build local helpers for other sources. [Sighting logs](#sighting-log) need no extra package. |
| [Receiver position](#aircraft-map-and-rewind) | Supply both coordinates or use `gpsd` with a working fix. |
| [Speech follow](#airband-speech-follow) and [Meshtastic](#meshtastic-messages-and-lora-settings) | [Optional Python dependencies](#optional-python-dependencies) for WebRTC VAD and the Meshtastic client. Mesh also needs a reachable node with a TCP API. |
| [AC1200 survey](#ac1200-wi-fi-survey) | `sudo apt install iw iproute2`, stock `mt7921u` driver and scan privileges. |
| [C5](#building-the-firmware) | Build and flash the receive-only firmware. For [Fusion video](#fusion-video) add `sudo apt install python3-pil`. |
| [Badger 2040 W](#badge-installation) | Pair over USB. For hog's own network use NetworkManager and `sudo apt install python3-dbus`. |

### First controls

| From | Press | Result |
| --- | --- | --- |
| Main view | `/` or F2 | Browse the [feature menu](#feature-menu-and-search). |
| Main view or menu | F7 | Find an action by name or shortcut. Enter runs it, Esc cancels. |
| Help or event log | `/` | [Find text](#search-help-and-the-event-log) in [builds after v0.3.0](#which-copy-is-running). Enter advances to the next match. |
| Main view | `h`, `?` or F1 | Open [help for the current mode](#moving-around-help). |
| Any view | Ctrl-L | Redraw the screen and keep your place and input. |
| Any view | F9 | Switch and save the [colour theme](#colour-themes), even in the demo. |
| Any view | F10 or Ctrl‑C | Quit. In the main view, `q` also quits. |

**Move around.** The `>` points to the selected row. An asterisk in
the menu marks an active setting. PgUp/PgDn jump a page. Home/End reach
the ends of a list. Help holds your reading position across a resize.
After resizing, wait for the screen to redraw before clicking a row.

**Check what the wheel controls.** It scrolls panels, selects rows and
pages through the C5 Bluetooth table. In [airband](#listen-to-airband)
it tunes the radio. In [DATA](#aprs-ais-and-weather-sensors), press
Space first to scroll through paused reports.

Click a signal, network or channel row to select it. Enter tunes from
the signal list. On the AC1200, Enter opens network details and `t`
scans or holds the selected channel.

**Frequency entry.** Press `f` in the spectrum view, type a value in MHz
and press Enter to tune. Invalid entries stay open for correction.
Left/Right and Home/End move the cursor. Backspace/Delete erase beside it.
Ctrl-U clears the entry and Esc cancels.

**Bracketed paste.** If your terminal supports it, paste one MHz value
at the cursor, then press Enter to tune. Hog trims surrounding whitespace
and rejects multiple values or other text. You can also paste into
[action search](#feature-menu-and-search), [help and log search](#search-help-and-the-event-log),
[aircraft search](#find-and-watch-aircraft) and the
[mesh message editor](#meshtastic-messages-and-lora-settings).
Hog ignores bracketed pastes everywhere else.

The event log (`l` from the main view) follows the latest events and keeps up
to 200 entries. It retains the full text of brief interface notices, marked
`UI:`, so messages remain readable after they disappear or another replaces them.
Scrolling freezes the displayed history so new events cannot move the text
under the cursor. End loads the latest events and resumes following.

### Recordings and saved settings

Start hog in a writable directory. It creates `captures/` there when you
record. In the main view, press lowercase `l` for the event log to check
the filename or read a save error.

| What to keep | Keys | Files |
| --- | --- | --- |
| One fresh I/Q snapshot | In the spectrum view, press `c`, check the frequency and sample rate, then Enter. Esc cancels. | Keep the `.sigmf-meta` file with its matching `.cs8` samples (AIO v2 or C5) or `.cs16` samples ([experimental AC1200](#ac1200-workspace)). |
| [Demodulated audio](#audio-recording) | On AIO v2 in FM, AM, NFM, USB, LSB, CW or airband listening, press `C` to start and `C` again to stop. | Each uninterrupted stream gets its own 48 kHz mono `.wav`. Muting the speaker leaves the recorder running. |

The I/Q panel updates as queued controls take effect. Enter confirms the
settings last shown. Later adjustments leave that request alone. Each
capture briefly interrupts streaming, then the receiver returns to the
selected frequency. You can queue several captures. A [trigger](#catch-a-burst-in-live)
freezes a spectrum in memory. Pressing `c` then Enter takes new samples
even if you're looking at an older trace.

**Before sharing**, inspect [both parts of an I/Q capture](#check-an-iq-recording)
or the [WAV comment](#audio-recording). On AIO v2, start with `--no-gps`
to omit the gpsd fix from new recordings. This also turns off gpsd for
the map. [Manual coordinates](#receiver-position-and-aircraft-details)
can still put you on the map. They never supply the fix in a recording.

**After a restart**, interactive sessions read the files below from
`~/.config/spectrumhog/`. If `$XDG_CONFIG_HOME` is an absolute path,
look in `$XDG_CONFIG_HOME/spectrumhog/` instead.

| Choice | File | How to change it |
| --- | --- | --- |
| [Colour theme](#colour-themes) | `theme` | F9 saves a choice. Use `--theme NAME` to preview one for a single run. |
| [Aircraft sources and scan interval](#offline-aircraft-sources) | `aircraft-source.json` | Press `7`, then `u`. Enter holds a named source. Use Space to pick several, then Enter to save. |
| [Aircraft watchlist](#find-and-watch-aircraft) | `aircraft-watch.json` | Press `*` on an aircraft to add or remove its address. |
| [Airband presets](#saved-listening-channels) | `airband-channels.json` | Copy and edit the bundled list, then press `R` in the listening panel to reload. |
| [Sgt. Warhog](#sgt-warhog) | `sarge.json` | Press `O` for care, `l` for his look and `v` for visits. Interactive demos share the same pig. |
| [Badge display](#in-hogs-terminal) | `badge.json` | Press F5 to change the picture interval or background. The badge itself remembers its sleep setting. |

Keep the separate [pairing file](#badge-installation) `badge-network.json`
private. It contains the password for the badge network.

[F3](#switching-aio-c5-and-ac1200) remembers each receiver's tuning while
hog runs. Quitting clears that tuning, the event log, the frozen traces
and the five-minute aircraft and airband histories. DATA reports clear
on retune, reconnect, leaving DATA or exit. To keep a summary of aircraft
sightings, start with [`--aircraft-log FILE`](#sighting-log).

#### Check an I/Q recording

The two files share a name up to the extension. The samples live in
`.cs8` or `.cs16`. The `.sigmf-meta` file is JSON. Open it in a text
editor and check these fields before you move the pair or import it.

| Look under | Field | Read it as |
| --- | --- | --- |
| `global` | `core:dataset` | Exact sample filename. Keep the files together and preserve this name. |
| `global` | `core:datatype`, `core:sample_rate` | Sample format and complex samples per second per channel. |
| `captures[0]` | `core:frequency`, `core:datetime` | Tuned frequency in **Hz** and host time in **UTC**. The I/Q filename uses UTC too. WAV filenames use local time. |
| `global` | `core:hw`, `core:description` | Device identity and receiver notes. The C5 description specifies the Q orientation. |

**Try it in the demo.** From a writable directory run
`spectrumhog --demo`. Leave the dial at 2437 MHz, press `c` and check for
16,384 samples at 80 MS/s. Press Enter. Wait for the save, press
lowercase `l` for the filename and quit with F10.

Look in `captures/`. In this example `core:hw` reads `DEMO on demo`,
`core:frequency` is `2437000000` and `core:sample_rate` is `80000000`.
The `ci8` file has one signed byte each for I and Q per sample. That
makes **32,768 bytes** covering **204.8 µs**. The demo generates noise
for the file separately from the peaks it draws. We spent a while
looking for the transmitter in those 32 KiB.

For a real AIO capture, a fresh fix appears twice. Check the text in
`core:description` and the longitude and latitude in `core:geolocation`.
Review `core:hw` for identifiers. The samples themselves can contain
private traffic. Use a demo frame for a public bug report.

#### Try a temporary profile

Interactive demos share settings with the real radios. To reproduce a
problem with default settings while keeping your usual theme, aircraft
choices and pig, run this in a terminal.

```sh
(
    profile=$(mktemp -d /tmp/spectrumhog-profile.XXXXXXXX) || exit 1
    trap 'rm -rf -- "$profile"' EXIT
    XDG_CONFIG_HOME="$profile" spectrumhog --demo
)
```

F10 closes the demo and the subshell removes the temporary profile.
This isolates the configuration only. A capture still goes into
`captures/` in your working directory. The packaged launcher still
uses its [usual Python environment](#optional-python-dependencies).

[Back to the procedure index](#find-a-procedure)

## What it does

A peak, a packet and a name can all land on the same line. We used to
give the name credit for the whole performance. Check which receiver
supplied each piece.

### AIO v2 spectrum and audio

One RTL-SDR tuner feeds the [spectrum](#spectrum-views-and-tuning),
[packet decoders](#aprs-ais-and-weather-sensors), [TETRA](#tetra-downlink)
or [aircraft](#aircraft-and-airband). Retuning costs you reception on the
old channel. [Meshtastic](#meshtastic-messages-and-lora-settings) has its
own radio and can stay connected.

| To hear | Controls and evidence |
| --- | --- |
| [Broadcast FM](#fm-broadcast-audio) | `4` plays mono audio. `R` shows RDS station name, programme type, text, clock and alternative frequencies when received. |
| [AM or narrow FM](#analog-amnfm-voice) | Set squelch and noise reduction, check frequency correction and look for CTCSS tones on NFM. |
| [USB, LSB or CW](#usb-lsb-and-cw-audio) | Tune with a fixed offset, including on the HF direct sampling path. |
| [Airband](#listen-to-airband) | `7` then `L` gives the tuner to AM voice. Esc resumes aircraft decoding. |

Press `C` to [record audio](#audio-recording) in these listening modes.

### C5 spectrum and video

The C5 stitches snapshot FFTs into panoramas from 2400 to 2520 MHz
and 5150 to 5910 MHz. `5lo` covers 5150–5350 MHz and `5hi` covers
5470–5910 MHz. In LIVE, choose 80 MS/s snapshots or the continuous
4 to 10 MS/s engine. Use `d` to mark a reference and read frequency
and level differences as you move the cursor.

* `s` lists peaks and their widths. `i` on a row opens the
  [evidence](#carrier-labels) behind a candidate such as `Zigbee?`.
  `o` shows Wi-Fi channel power and activity over eight seconds.
* `4` catches [BLE advertisements](#c5-bluetooth-le-table) from I/Q.
  `5` requests a passive Wi-Fi survey. With [the C5 doing the scan](#c5-wi-fi-surveys),
  dwell runs from 20 to 1500 ms per channel. A matching name on the
  panorama comes from the survey.
* `6` checks [analog video](#analog-vtx-video) sync and builds a grayscale
  preview. A strong carrier can survive a scan without a single line of
  video. Check sync and fresh row counts.
* `i` in the main view shows firmware, temperature, uptime, heap,
  minimum free heap and largest block. Check the board LED there.
  Use `c` on the spectrum to [save I/Q](#recordings-and-saved-settings).

### AC1200 Wi-Fi and Bluetooth

The [stock card](#standalone-wi-fi-view) lists networks on enabled
2.4, 5 and 6 GHz channels. A scan supplies SSID, BSSID, frequency, RSSI
and advertised width. Enter opens security, Wi-Fi generation, streams,
country, uptime, vendor and any advertised station count and airtime.
Check the age of the last successful scan before drawing conclusions.

Press `4` to see LE advertisements from the card's Bluetooth controller.
Details can include address type, name, vendor, level, advertising set,
PHYs and the announced periodic interval. Hog recognises iBeacon, Find
My, Fast Pair, Swift Pair, Remote ID, Auracast and other LE Audio,
trackers and mesh. It does not follow a periodic advertising train.

For a fresh network scan press `r`. For frames as they arrive, see
[live monitoring](#standalone-wi-fi-view). The [snapshot workspace](#ac1200-workspace)
uses separate experimental firmware for short I/Q captures.

[Back to the procedure index](#find-a-procedure)

## Running the UI

[Themes](#colour-themes) · [Menu and search](#feature-menu-and-search) · [Sarge](#sgt-warhog) · [Status bars](#reading-the-header-and-status-bars) · [Help](#moving-around-help) · [Waterfall](#reading-the-spectrum-and-waterfall)

**Pick one start.** `spectrumhog --demo` supplies a synthetic C5.
For hardware, run `spectrumhog` for [automatic selection](#choose-a-receiver)
or name the receiver. These examples use a flashed C5.

| Opening view | Command |
| --- | --- |
| Label a panorama with a Wi-Fi scan | `spectrumhog --radio c5 --no-wifi --survey` |
| Scan channel 36 for 250 ms | `spectrumhog --radio c5 --no-wifi --survey --survey-band 5 --survey-channel 36 --survey-dwell 250` |
| Full 5 GHz panorama, 5150–5910 MHz | `spectrumhog --radio c5 --band 5` |
| Lower section, 5150–5350 MHz | `spectrumhog --radio c5 --band 5lo` |
| Upper section, 5470–5910 MHz | `spectrumhog --radio c5 --band 5hi` |

Hog uses truecolour where available and falls back to 256 colours.
If a receiver is absent or stops answering, hog reports the failure and
retries the selected type.
The spectrum receivers restore their gain and bandwidth after reconnect.
A command the C5 firmware rejects is shown and does not reconnect.

The three-eyed pig sits above the name at startup. A terminal with sixel
graphics (Foot on the uConsole) draws the picture with smooth edges.
Other terminals draw six pixels per cell with sextant characters. The
pig starts in the text colour of the selected theme.
The mark takes 8 to 14 rows. With fewer than 21 rows, the pig sits this
one out. Below 55 columns the name switches to a single line. The first
key ends the start screen and runs its command.

Press `F4` for About. A wave of colour travels round the pig's contours
and through the third eye every four seconds. Grayscale does it in shades
of grey. The panel also shows the version, `0ct0/0ct0sec.github.com`, the
session's receivers, the theme and the licence. At 40×12 you get the text
alone. Use the arrows to scroll and Esc to close.

The mark is the project's logo, kept as its pixels in
`hog/data/logo.png`: two tones, the ground and the hog
([NOTICE](../NOTICE) records where it came from). `hog/logo.py` draws every
size from those pixels, and the Badger 2040 W shows the same hog on its
start screen, in its menu's About page and as its launcher icon.
`tools/make_logo.py --from IMAGE` accepts ink on a transparent background
or a light drawing on a dark one. Importing needs `python3-pil`. Without
arguments the tool redraws the badge icon, its start screen and the
[transparent logo](logo.svg) in the README and field guide. It traces the
pixel edges once for both page colours. Light pages get dark ink and dark
pages get cream.

### Colour themes

| Theme | Look |
| --- | --- |
| WarHog (`warhog`, the default) | Dark teal panels, a cream trace, coral selections and a blue-to-salmon waterfall with yellow at the top |
| DOS cyan (`dos-cyan`) | The EGA cyan of DOS menus on a dark teal screen, with a black-on-cyan status bar and selection, cyan frames and dimmed accents |
| Neon (`neon`) | Saturated cyan, magenta, lime and yellow on near-black |
| Grayscale (`grayscale`) | No hue. Near-black ground, light grey text, and black on light grey for the status bar, selection and cursor. Alerts are white and warnings the step under them. Altitude bands and map features stay separate greys; the legend still names the bands |

F9 switches themes from any view, panel or frequency entry. The display
repaints while reception continues. Look for F9, Ctrl-L and F10 in the
keyboard help. These global keys stay out of the feature menu.

F9 saves your choice for the next session in `~/.config/spectrumhog/theme`
or under `$XDG_CONFIG_HOME` when it holds an absolute path. `--theme NAME`
sets the starting palette for one run. Pressing F9 still saves the new
choice, even in the demo.

In DOS cyan and Neon, warnings stay orange and alerts stay red. The cursor
and selected aircraft stay yellow. The altitude bands keep their hues. Grayscale
keeps those roles and drops the hues. Flat spectrum columns use the theme's
waterfall scale as a heatmap, as described under spectrum views.

### Feature menu and search

[![Spectrum menu with Live spectrum active and selected, and F7 Find in the corner](warhog-menu.png)](warhog-menu.png?raw=true)

**Selected and active.** In this frame `>` and `*` are on the same row.
Tap Down once. Selection moves to Signals, LIVE keeps running and the
two witnesses finally tell different stories.

Press `/` or F2 to open the feature menu. The first visit starts on the
current workflow. Left/Right and Tab/Shift-Tab change groups. You can also
click a group in the left column or, on a small screen, use the arrows
beside its name. The menu remembers the last group and keeps your place in
each list while you browse.

Up/Down or a click moves `>` to an action. The `*` stays with the current
mode or enabled setting. Read the explanation below the list and press
Enter to run the selection. Shortcuts and aliases work within the displayed
group. Where the menu needs a key for navigation, the row shows Enter.
For example, `q` closes the menu. To quit from the menu, select Quit and
press Enter, or use F10.

Press F7 in the main view or menu to search all available groups. You can
also click **F7 Find** in the menu's top border. Try `gain`, `log` or `F6`.
Up/Down selects a result. Press Enter to run it or Esc to return.
The last column shows the shortcut to use back in the main view.
On a narrow screen the selected group sits beside your query.

**Find a shortcut.** Search matches the beginnings of words in action
names, descriptions and groups. Try `freq` for frequency, `iq` for I/Q
capture or `adsb` for ADS-B on the AIO. Both `wifi` and `wi fi` find Wi-Fi.
You can use `ble` or `bluetooth` on the C5 or AC1200. Words ignore case.
A one-letter shortcut keeps its case, so `g` and `G` put different gain
controls first.

**Edit your query.** While searching, `q` and `h` are letters. Use F1 for
help. Left and Right move the cursor. Backspace erases to the left,
Delete to the right. Ctrl-U clears the line. Paste inserts at the cursor.
The limit is 64 ASCII characters. Home and End still select the first
and last results.

| Group | Features |
| --- | --- |
| Spectrum | Panoramas, live spectrum, signal candidates and AIO v2 span occupancy |
| Wi-Fi | AC1200: run/configure a passive survey and inspect networks; with `--monitor`, listen continuously and inspect stations. C5: also compare FFT-derived channel occupancy |
| Decoders | BLE and analog video on supported receivers, DATA and TETRA on AIO v2 |
| Audio (AIO) | FM, AM, NFM, USB, LSB and CW listening, volume, mute, station seek and voice squelch |
| Aircraft (AIO) | ADS-B, airband listening, telemetry, sorting/filtering, map and history |
| Receiver | Frequency, gain, acquisition settings for the current mode, and radio diagnostics |
| Display | Spectrum style, peak hold, labels and dB range |
| Session | Pause or resume, capture I/Q, read the event log, About (F4), Badger badge (F5), Meshtastic messages (F6), ELRS bench setup (F8), help and quit |

You see the groups and actions available for the current receiver and view.
Browsing the menu sends no receiver commands.

### Sgt. Warhog

Press uppercase **`O`** in a main view, or press F7 and find `pet`.
[Sarge](https://github.com/0ct0sec/SGTWARHOG) comes into focus a few
pixels at a time. We halved the width and height of his window.
His opinions still come in full size, letter by letter above him.
At 40×12 the bubble sits beside him.

[![A pig named Pink Noise offering tea at 2445.320 MHz on the demo receiver, with O and Esc above him](warhog-sarge.png)](warhog-sarge.png?raw=true)

He answers to Sarge. On his first appearance he draws one of 56 names,
puts it under his picture and introduces himself. We put “Ground Hog”
in the hat. He asked if he'd already introduced himself.

In care, uppercase **`N`** draws another name and saves it straight
away. Each name has its own punchline. The names shuffle without
repeating until he runs through the pack in that session. Lowercase
**`n`** still puts him to bed.

Watch the two zeroes on his snout. Two quick sniffs, then a blink.
Scratch an ear with `e` and a small heart floats up. Cycle through his
looks with `l` and catch him tipping the fedora. At bond 25, try the
moonwalk and watch the paving stones under his feet.

The short point follows his head. When he walks to the edge, the words
go with him. The point disappears while he's out of sight. The bubble
lifts a row for a close-up and settles back as he steps away. He tries
to leave the cursor, loudest peak, alerts and selected rows visible.
Esc gives you the whole view back.

He calls in for eight seconds, first after 25–45 seconds and then at
intervals of two to four minutes after he leaves. He waits for six
seconds without input. Panels, frequency entry, notices, receiver and
decoder faults, pause, LIVE triggers, recording and aircraft replay
keep him away. Click his window or his bubble, or press `O`, to stay
for care. Esc dismisses a visit.
Other keys go straight to the receiver, so Space still pauses it.
Press **`v`** in care to turn visits off or back on. You can always
call him with `O`.

Leave `O` open on a steady signal. Alongside his 600 receiver and care
lines, Sarge has 32 passing remarks and 40 two-part jokes. He shuffles
each pool separately and remembers the draw between visits. We gave him
two bubbles per joke. He insisted on the silence in between.

The bubble disappears for 3–9 seconds between idle comments. His ears
keep working. Let him see an armed trigger, then watch what he says
when it trips. A trigger can interrupt a punchline. So can a biscuit.
Give him a second biscuit straight away and he remembers that too.

He compares readings less than five minutes apart. This memory stays in
RAM for the session. He never quotes message text, identifiers or file
paths. His comments are snapshots. Read the instrument for measurements.
He gets no say in tuning, logging or audio.

| In care | What happens |
| --- | --- |
| `f` / `n` | Feed him to fill chow or put him down for a nap to fill energy. |
| `p` then `1`, `2` or `3` | Hunt a truffle. Follow his left or right hint on a miss. Press `p` again to cancel. A hunt needs two energy. A find costs one, fills spirit and banks a truffle if the tin has room. At full spirit you practise for free. |
| `s` | Spend one of up to three truffles to restore up to two chow and one energy. |
| `e` or click the picture | Scratch an ear. Spirit comes up to three even when energy is empty. |
| Space | Poke him. He counts. |
| `t` | Cycle the tricks he knows. Bond 3 earns a salute, 10 a tail chase and 25 the moonwalk. |
| `l` | Cycle Classic, Rose, Ice, Gold, Fedora, Hype, Star Crown and Ascended. The whole wardrobe is open here. |
| `N` | Draw a new name. His needs, bond, truffles, look and visits stay as they were. |
| `?` then Shift-Tab | Check his name, bond title, needs, truffles, bond points and visit setting. Tab returns to the controls. |
| Esc | Return from help or leave care. Reception continues behind the window. |

We used to miss the punchline while looking up the keys. He now waits
for you to close help. If the terminal shrinks below 40×12, he waits
for you to make room too.

Sarge asks for a biscuit, a nap or company when he runs low. Chow,
spirit and energy each hold up to five points. They lose one
every 8, 12 and 16 minutes respectively **while his window is visible**.
Tending a need at two points or below earns bond. Ear scratches are
free. Close the window for a week and he'll be exactly as hungry as
you left him.

Interactive launches, including the demo, share his name, care, look and visits in
`$XDG_CONFIG_HOME/spectrumhog/sarge.json` (normally
`~/.config/spectrumhog/sarge.json`). Screen dumps never load or write it.
An older save gets a name the first time you see him. He keeps his progress.

Feed him in one window and put him down for a nap in another. Both count.
We tried the same trick with the last truffle. Still one truffle.
Each care action checks the latest save. Press `?` then Shift-Tab
in either window to see the shared totals. If you both pick a name or
look, the last saved choice sticks. Other windows check the visit setting
when a visit comes due. A passing visit can't undo fresh care.

`Care in RAM only` or `RAM only` means your changes may be lost on exit.
For a busy or unwritable file, Sarge retries on the next care action
and when you close care. If the warning persists, check the file and
directory permissions. A malformed record stays untouched.

### Reading the header and status bars

The top bar puts the active workflow first and highlights it when space
allows. The main view keeps the menu, help, quit and cursor frequency
visible at every supported size. Spare space goes to **F7 Find**. Click
Menu, Find or Help to open it. Click a workflow such as Audio to browse
its controls without switching modes. Quit stays on the keyboard.

When a panel shows **Help**, click it for the panel's controls. Click
**Back** to return with your selection or search intact. Esc discards
a message draft or LoRa edit, cancels frequency entry or leaves video
or airband listening. Enter in frequency entry tunes. F10 quits.

**Check whether the picture is current.**

| What you see | What is still live |
| --- | --- |
| `OFFLINE` over a spectrum | The trace and its peak come from before the disconnect. Read the reason in the status bar. Transfer rates and temperature return with the link. |
| Wi-Fi or Bluetooth rows during a disconnect | You can still read earlier observations. The Wi-Fi monitor hides its activity plot. A separate Bluetooth controller can keep listening. |
| [Scan age](#standalone-wi-fi-view) increasing | The network list belongs to the last successful scan. A failed refresh leaves it intact. |
| [`LAST FIX`](#offline-aircraft-sources) on the aircraft map | The marker shows the last observed position. New messages can arrive without a new position. |

**Read the bottom bar as a list of actions.** Pause, resume, mute and
BLE hop or hold tell you what pressing the key will do. Spectrum views
give tuning priority, BLE shows channel controls and audio shows seek,
volume, mute or squelch. LIVE adds rate, FFT size and averaging. On the
C5, continuous acquisition fixes FFT size and averaging. You can still
change the sample rate.

**On a small terminal**, the title keeps the mode and operating state.
Measurements take priority over the firmware version. With no room for
an audio plot, look just above the bottom border for extra keys. In
Wi-Fi and Bluetooth tables, `…` marks a shortened name. Widen the
terminal to see more. Your selection stays on the same row.

**Battery and clock.** The top bar shows host charge, instantaneous
battery power in watts and local time on a 24-hour clock. Watts give up
their space first, then charge, then the clock. Hog reads the first
internal Linux battery by name every five seconds, even while paused
or disconnected.

| Mark | Meaning |
| --- | --- |
| `CHG` | Power flowing into the battery. The charger may also be powering the host. |
| No state beside the charge | Watts drawn from the battery by the whole device. |
| `FULL` or `IDLE` | Battery full or idle, respectively. |
| `?` or `--` | Unknown charge state or missing reading, respectively. |

### C5 Bluetooth LE table

Press `4` on the C5. The header follows the advertising channel. Left and
Right lock to a channel, and `t` resumes hopping. The spectrum cursor stays
where you left it. The gain number is a table index. With `a` selected, the
catcher holds index 60 within the receiver's limits and restores automatic
gain after each catch. Use `g` and `G` for manual gain.

Use Up, Down or the wheel to page through devices, strongest first. Press
Space to pause if the order keeps changing. From 54 columns, **CH** and **AGE** tell you
where and how long ago the last packet in each row arrived. The header
can already be on the next channel. A dash in NAME means no name was
decoded. An ellipsis marks a name shortened to fit.

### Moving around help

The first short-screen edition put the instructions for leaving Help
just below the bottom row. For the avoidance of doubt, it's **Esc**.

Use `h`, `?` or F1 for help in the current view. In action search,
aircraft search or a message draft, use F1. Finish or cancel frequency
entry before opening help.
Main-view help opens on your current workflow. In NFM, for example, the
volume and squelch keys come before the other audio modes. Indented lines
continue the previous instruction. Read wide columns down the left first,
then down the right.

At 40×12 we give you four lines of help at a time. Press Shift-Tab from the
first section to get straight to the notes. Tab jumps to the next section,
Shift-Tab to the previous one. The top line tracks the section and, on wide
screens, the column to read. PgUp and PgDn still move by a page.

Esc, `q` or Enter returns to the same panel and selection. Airband keeps its
inline help. Tab pages it, and Esc/`q`/`L` ends listening. Tab still cycles
modes in the main view.

#### Search help and the event log

[Check your build](#which-copy-is-running) if `/` has no effect here.
From the main view, press `h` then `/` and type `peak`. The highlight
starts at the first match in help.

For a notice you missed, press lowercase `l` from the main view, then
`/` and type `UI:`. Search freezes the displayed log and starts at the
newest match. Press Up to work backwards.

| In Find | What happens |
| --- | --- |
| Enter, Down or Tab | Advance one match, wrapping at the end. |
| Up or Shift-Tab | Return to the previous match, wrapping at the start. |
| Left or Right | Move the cursor within the query. |
| Backspace or Delete | Erase to the left or right of the cursor. |
| Ctrl-U | Clear the line. |
| Esc | Keep your place and return to reading. Press End in the log to follow new events. |

Type or paste one line of up to 64 characters. Search ignores case and
finds phrases across wrapped rows within a single entry. Punctuation
counts. While typing, `q` and `h` go into the query. F10 still quits.

### Reading the spectrum and waterfall

[Read the units](#read-the-units) · [Interpret labels](#carrier-labels) · [Compare the two views](#flat-and-isometric-views)

**Follow one frequency down the screen.** The menu bar shows the
cursor frequency. Read its relative level on the strip above the
waterfall. A chevron at the edge means the cursor is outside the visible
span. Each band remembers where you left it. The left gutter marks the
middle and oldest rows as history fills.

**Check the source of a label.** A diamond marks a detected signal on
the frequency axis. The nearest network name and RSSI come from a survey.
Colour shows the advertised channel width of 20, 40, 80 or 160 MHz.
Wide terminals print that key on the waterfall strip. Press `s` to
compare frequency, candidate type, width, level and the nearest name.
On the C5, `o` shows channel power and how often the channel was busy
in the last eight seconds. Spectrum levels are relative.

Live spectra and panoramas also show candidate type labels such as
`FM bcast?`, `Airband?`, `DAB?`, `GSM?`, `TETRA?`, `PMR446?`, `LoRa/ELRS?`,
`BT/BLE?`, `Zigbee?`, `Wi-Fi?` and `VTX?` above matching peaks. `w` toggles
these labels together with the Wi-Fi labels. In the signal list, select a
carrier and press `i` for the evidence and its limits: band, plateau and
occupied width, channel grid offset, crest, how often the peak was present in
the retained waterfall rows, hopping, and the other rules that also fit.
Compact lists keep frequency and type; the information panel retains level and
width. Esc from the evidence panel returns to the same signal list and selected
carrier, even if reception has changed meanwhile.

These are band, width, grid, shape and presence hints, not packet decoding.
`LoRa/ELRS?` does not identify a drone or prove frequency hopping, and `GSM?`
or `TETRA?` do not decode a cell. Weak, unresolved and edge-clipped peaks
receive no hint. `--` means no supported match at the current resolution, not
that the carrier is unknown to every decoder. The
[carrier label notes](#carrier-labels) describe every rule, the evidence
terms, measurement limits and sources.

Channel occupancy is the fraction of acquired spectra that were busy in
the trailing 8 seconds, independent of the UI frame rate. Every retained
row in a continuous-spectrum block counts separately. The channel panel
refreshes levels and percentages while preserving the selected channel;
`--` means no recent applicable samples, or incomplete retained history.
On AIO v2 the same window is the fraction of bins in the span on screen,
still uncalibrated dBFS, and a panorama hop keeps each window's recent samples.
Changing receiver settings while paused hides data from the old settings
until acquisition resumes. Delayed drawing does not make a spectrum or
waterfall row younger.

The automatic dB range follows a burst and the peak-hold line at once, so
neither clips at the top of the plot, and eases back slowly afterwards; `z`
settles on the current data immediately. `--fps` is the drawing cadence:
drawing time counts towards each frame, and a frame drawn early for a key or
late after a stall starts a fresh cadence. The help panel re-chooses one or
two columns when the terminal is resized, and a long notice is cut inside the
frame.

Press `c` for a [fresh I/Q snapshot](#recordings-and-saved-settings).

#### Read the units

In [this demo sweep](../wiki/First-Session.md#read-one-sweep), `PEAK`
reads −9.73 dB and `FLOOR` reads −62.4 dB. Subtract the floor from
the peak and you get **52.7 dB above the floor**, rounded to one
decimal place. That tells you how far the peak stands out in this sweep.
It takes a calibrated receiver to say how much power reached the antenna
connector.

| Readout | What it measures |
| --- | --- |
| MHz, kHz | A frequency or a spacing. 1 MHz is 1,000 kHz. A [delta marker](#flat-and-isometric-views) shows the distance from your reference. |
| `BIN` | Frequency width of one bin in the source spectrum. Several bins can share one screen column. |
| dB, dBFS | The C5 shows relative dB. The AIO measures against digital full scale in dBFS. Changing gain can change the reading. |
| RSSI | The Wi-Fi driver's received signal strength for a frame. Keep it separate from the level of a nearby spectrum peak. |
| MS/s | Millions of complex samples per second. Each [I/Q sample](#check-an-iq-recording) has an in-phase component and a quadrature component. |
| sweeps/s, fps | PANO counts completed sweeps per second. LIVE reports the rate of incoming spectra in frames per second. |
| ui fps | How often the terminal redraws. Raising the display rate cannot recover a missed burst. |

### C5 Wi-Fi surveys

**Which radio does the scan?** With an AC1200 companion, `5` on the C5
requests a scan from the card. In `W`, Enter opens network details.
To use the C5 itself even with a card attached, launch with
`spectrumhog --radio c5 --no-wifi`. This leaves the AC1200 out of the
session. The C5 can still scan.

Press `5` to run a passive scan. To change the scope, press
`S`, then `b` for band, `d` for dwell and Left/Right for channel.
Enter starts the scan. Channel `0` means all channels. For a single channel,
choose 2.4 or 5 GHz. The driver can limit channels to the configured
country plan.

For a [scan at startup](#running-the-ui), use `--radio c5 --no-wifi --survey`.
To test just channel 36, add `--survey-band 5 --survey-channel 36`.
Spectrum acquisition pauses until the scan completes. A full scan at
1500 ms per channel can take over a minute.

Press `W` to inspect the C5's last successful survey. Enter tunes the
selected network. A failed scan leaves the previous list in place.
Check `l` for the error before counting networks.
See [AC1200 companion](#independent-wi-fi-companion) for a separate scan
while listening.

Single-channel scans and uptime/heap diagnostics need SPECTRUMHOG firmware
0.2.0 (`SURVEYCHAN` and `HOGSTAT` in `CAPS`). Band scans, temperature, and LED
control work with 0.1.0. The diagnostics panel displays the time of its last
sample; opening it or pressing `r` requests fresh data. Status and LED
commands briefly stop a continuous-spectrum or BLE stream, then resume it.
The selected LED state is preserved across surveys and resets at board boot.

[Back to the procedure index](#find-a-procedure)

## Carrier labels

Press `s` to freeze the signal list, pick a row and press `i`. Reopen
the list to refresh it. Our senior RF engineer, the question mark,
refuses to identify a transmitter on looks alone.

[![C5 candidate at 2445.320312 MHz with width, offset and crest in its evidence window](warhog-carrier.png)](warhog-carrier.png?raw=true)

**Why the question mark?** Here `Zigbee?` fits the channel grid and
the flat top. `net-01` is a nearby survey result. Neither tells you
who sent a packet. When more than one rule fits, read *Also fits* in
the evidence panel.

### Evidence

Each rule names where a service lives and what its carrier looks like. A peak
matches when every piece of evidence the current resolution can verify agrees
with the rule. When several rules fit, the one with the most verified evidence
is shown and the others are listed under *Also fits* in the evidence panel.

| Evidence | Meaning |
| --- | --- |
| Band | The peak centre lies inside one of the rule's frequency ranges, within half a bin. |
| Width | The peak picker's plateau width (about the -6 dB width). A lower bound needs at least four bins across the peak; an upper bound needs three bins to fit under it, so the narrow-channel rules need 2.4 MS/s with a 512- or 1024-point FFT. A rule with only an upper bound accepts a peak of two or three bins, which is what a narrow carrier, and also a receiver spur, looks like. |
| Occupied width | The contiguous extent of raw bins around the strongest one that stays within 20 dB of it and above the detection threshold; a single bin below that inside a rippled block does not end it. Wider than the plateau for a carrier with sidebands. |
| Channel grid | The centre sits on the service's channel raster within max(1 bin, step / 8). A grid whose tolerance would cover half its step is not evidence at that resolution. Named centres (DAB blocks, Wi-Fi channels, VTX presets, ACARS, APRS, AIS, satellites) use their own tolerance. |
| Crest | The power of the strongest bin and its stronger neighbour relative to the rest of the occupied extent, in dB. A dominant carrier gives a positive crest (AM at full modulation is +3 dB), a flat OFDM or GMSK block a clearly negative one. The shape is judged only when the top clears the detection threshold by at least 10 dB and the extent is either a lone carrier of one or two bins or at least six bins wide; otherwise the panel says so and the rule proceeds without this evidence. A peak whose extent reaches a span edge or a missing bin gets no shape-based hint. |
| Presence | The fraction of waterfall rows from the last 8 s in which the median bin of the peak's measured extent cleared the threshold, so one noise bin in a wide footprint does not count. It is judged after at least four rows spanning one second; before that the panel says the history is too short. Rows are max-held over 0.2 s. |
| Spread | The occupied extent measured on the max-hold of those rows. One 1.7 ms capture of a modulated FM station shows a sliver of its deviation; the max-hold over a second shows all of it. |
| Hopping | Other positions in the span where a burst of similar width appeared while this one was quiet, leaving out positions that are on the air in 70 % or more of the rows, which are neighbours rather than hops. |

### Rules

| Label | Where | What has to fit |
| --- | --- | --- |
| `FM bcast?` | 87.5–108 MHz | plateau ≤ 300 kHz, occupied ≤ 450 kHz, spread ≥ 40 kHz over the retained rows, present in at least 80 % of them; the 100 kHz grid is noted when it fits |
| `VOR/ILS?` | 108–117.975 MHz | ≤ 30 kHz plateau, occupied ≤ 35 kHz, 50 kHz grid, crest ≥ +2 dB, present in at least 80 % of rows |
| `ACARS?` | 129.125, 130.025, 131.525, 131.550, 131.725, 131.825 MHz (±4 kHz) | ≤ 16 kHz plateau, occupied ≤ 22 kHz, crest ≥ +2 dB |
| `Airband?` | 118–137 MHz | ≤ 16 kHz plateau, occupied ≤ 22 kHz, crest ≥ +2 dB; the 8.33 kHz grid is noted when it fits |
| `Wx sat?` | 137.1, 137.5, 137.62, 137.9, 137.9125 MHz (±30 kHz) | 15–200 kHz plateau |
| `APRS?` | 144.390, 144.640, 144.800, 145.175 MHz (±4 kHz) | ≤ 16 kHz plateau, occupied ≤ 30 kHz |
| `2m NFM?` | 144–148 MHz | ≤ 16 kHz plateau, occupied ≤ 30 kHz, 12.5 kHz grid |
| `AIS?` | 161.975, 162.025 MHz (±5 kHz) | ≤ 20 kHz plateau, occupied ≤ 30 kHz |
| `Marine?` | 156–162.025 MHz | ≤ 16 kHz plateau, occupied ≤ 30 kHz, 25 kHz grid |
| `DAB?` | Band III block centres 5A–13F (±350 kHz) | 0.9–1.8 MHz plateau, occupied ≤ 2 MHz, crest ≤ −2 dB, present in at least 80 % of rows |
| `TETRA?` | 380–400, 410–430, 450–470 MHz | 12–35 kHz plateau, occupied 18–50 kHz, 25 kHz grid with the 12.5 kHz offset, crest ≤ −2 dB; steady presence is noted, not required |
| `LoRa/ELRS?` | 433.1–434.45, 863.275–869.575 or 903.5–926.9 MHz | 350–650 kHz plateau |
| `LoRa/ELRS?` | 2400.4–2479.4 MHz | 550–1000 kHz plateau; hopping is noted |
| `LoRa?` | 433.05–434.79, 863–870 or 902–925 MHz | 100–300 kHz plateau, crest ≤ −2 dB |
| `LPD433?` | 433.075–434.775 MHz | ≤ 16 kHz plateau, occupied ≤ 30 kHz, 25 kHz grid from 433.075 MHz |
| `ISM 433?` | 433.05–434.79 MHz | 16–400 kHz plateau |
| `PMR446?` | 446.00625–446.19375 MHz | ≤ 16 kHz plateau, occupied ≤ 30 kHz, 12.5 kHz grid from 446.00625 MHz |
| `FRS/GMRS?` | 462.550–462.725 or 467.550–467.725 MHz | ≤ 16 kHz plateau, occupied ≤ 30 kHz, 12.5 kHz grid from 462.550 MHz |
| `ISM 868?` | 863–870 MHz | 10–350 kHz plateau |
| `GSM?` | 921–960 MHz | 80–260 kHz plateau, occupied 150–800 kHz, 200 kHz grid, crest ≤ −2 dB; steady presence is noted, not required |
| `Mode S?` | 1030 or 1090 MHz (±500 kHz) | 0.4–2.5 MHz plateau |
| `BT/BLE?` | 2401.5–2480.5 MHz | 0.6–1.5 MHz plateau, integer-MHz grid; hopping is noted |
| `Zigbee?` | 802.15.4 channels 11–26, 2405–2480 MHz on 5 MHz centres (±500 kHz) | 1.2–3.2 MHz plateau, crest ≤ −2 dB |
| `Wi-Fi?` | 2.4 and 5 GHz 20 MHz channel centres (±1 MHz) | 14–23 MHz plateau, crest ≤ −2 dB |
| `Wi-Fi 40?` | 2.4 GHz centres 2422–2462 MHz and 5 GHz 40 MHz centres (±1.5 MHz) | 30–44 MHz plateau, crest ≤ −2 dB |
| `Wi-Fi 80?` | 5 GHz 80 MHz centres (±2 MHz) | 60–88 MHz plateau, crest ≤ −2 dB |
| `Wi-Fi 160?` | 5 GHz 160 MHz centres (±2 MHz) | 120–170 MHz plateau, crest ≤ −2 dB |
| `VTX?` | 5.8 GHz A/B/E/F/R presets (±1 MHz) | 0.3–12 MHz plateau, present in at least 80 % of rows |

A hint also requires at least 10 dB estimated SNR and room for the entire
peak plus one bin on either side inside the view; a peak whose occupied
extent reaches a span edge or a missing bin gets no shape-based hint. Labels
disappear when new receiver settings invalidate the displayed spectrum, and
the presence history restarts with them. Pausing retains hints for the paused
measurement. `--` means no supported match at the current resolution, not
that the carrier is unknown to every decoder.

On the AIO v2 the signal list is picked twice, once with a three-bin median
that keeps narrow carriers and once with a median of 100 kHz or a fortieth
of the span, whichever is narrower, that keeps rippled blocks whole;
coarse-pass peaks at least 300 kHz wide replace the fragments inside them or
within half that median of their edges, provided no four raw bins in a row under the coarse plateau fall
15 dB below its level: averaged noise dips are shallow and narrow, while the
gaps between adjacent channels are deep and wider, so a cluster of 25 kHz
channels that the coarse median smears into one hump keeps its individual
carriers. Without the merge, noise dips split a DAB or GSM block into pieces
that fit no rule. Inside the FM broadcast and Band III ranges, where no narrow
channel lives, a coarse-pass peak of 50 kHz already takes over and gaps up to
25 dB are allowed, because a short capture of a modulated FM station is a
ragged hump that the fine pass breaks into two or three peaks; the gap check
still keeps a coarse hump of noise from swallowing one strong tone, and a
coarse hump wider than 300 kHz in the FM band is two stations, which keep
their own peaks.

The measured widths are the peak picker's plateau and the raw-bin extent, not
certified occupied-bandwidth measurements. The windows above are
implementation tolerances around nominal channel widths. Other analog and
digital signals can fit them. Keep the question mark when you report the result.

### Sources

ELRS uses LoRa configurations with nominal 500 kHz bandwidth below 1 GHz and
800 kHz at 2.4 GHz. The selected frequency ranges come from the project's
[hopping tables](https://github.com/ExpressLRS/ExpressLRS/blob/master/src/lib/FHSS/FHSS.cpp),
and the bandwidths from its
[modulation configurations](https://github.com/ExpressLRS/ExpressLRS/blob/master/src/src/common.cpp).
The hint does not observe hopping, decode ELRS packets or distinguish ELRS from
other links. ELRS also has other domains and modulation modes; this is not a
complete ELRS detector. A compatible signal does not identify a drone.

DAB block centres follow ETSI TS 101 756 (Band III, 5A–13F). TETRA bands and
the 25 kHz channel follow ETSI TS 100 392-15; band membership does not imply
exclusive TETRA allocation. GSM 900 ARFCN centres are 935.0 + 0.2 n MHz for
the P-GSM and E-GSM downlink, which the 200 kHz grid from 925.0 MHz also
covers for GSM-R. Wi-Fi centres are the 2.4 GHz channels 1–14 and the 5 GHz
20/40/80/160 MHz channel plan; 802.15.4 channels 11–26 are 2405 + 5 (k − 11)
MHz. VTX presets are the receiver's own A/B/E/F/R tables. The ACARS, APRS,
AIS, NOAA and Meteor frequencies are the commonly published channels;
regional plans differ. The LoRa rule stops at 925 MHz because the European
GSM and LTE 900 downlink starts there; LTE blocks have no rule, since a
2.4 MHz span rarely holds one whole and its scheduled resource blocks make
a ragged top.

[Back to the procedure index](#find-a-procedure)

## Troubleshooting

Run `spectrumhog --demo`. If the fault appears there, leave the
receiver unplugged and start with the first table. If the demo works,
[check USB](../wiki/Troubleshooting-and-Support.md#check-the-receiver)
and try a cable that has actually transferred a file. Our previous
qualification procedure involved a marker pen.

[Installation](#installation-and-startup) · [Reception](#reception-and-playback) · [Files and settings](#files-and-settings) · [Badge link](#when-it-does-not-connect) · [Report a problem](../wiki/Troubleshooting-and-Support.md#report-a-problem)

### Installation and startup

| Symptom | Next check |
| --- | --- |
| The desktop opens the package as an archive | Use the [checked terminal install](../README.md#install-the-debian-package). Opening the archive only shows its contents. |
| The checkout launcher opens as text or cannot find the build | Open a terminal in the checkout and run `./tools/build_deb.sh --install`. Some file managers omit or shorten the launcher path. |
| `sha256sum` reports a failure | Stop. Check the release tag, exact filename and matching checksum. Download again from the same release. |
| The build cannot find Git files | Use a Git checkout. An extracted source archive lacks the index the builder uses. For a downloaded `.deb`, skip the build. |
| `spectrumhog` is missing | Run `dpkg-query -W spectrumhog`. Building without `--install` only writes files to `dist/`. |
| The menu opens an older build or a documented key is missing | [Identify the launcher](#which-copy-is-running). Try `/usr/bin/spectrumhog --demo` to check the packaged copy directly. |
| A listing rejects my options | Run `--list-devices`, `--list-wifi` or `--keys c5` separately. Put tuning, device and display options on the [launch command](#choose-a-receiver). |
| The screen says to resize | Run `stty size` in the same terminal. It prints rows first. You need at least `12 40`. The [headless size](#dump-a-frame) uses the opposite order, `40x12`. |
| `No module named numpy` or `serial` | Check the [base packages](#run-from-a-checkout) and interpreter. An existing [optional environment](#optional-python-dependencies) takes priority over system Python in the package. |
| `interactive mode needs a terminal` | Open a terminal, or supply `--frames N` for a headless run. `--dump` alone still needs a terminal. |

### Reception and playback

| Symptom | Next check |
| --- | --- |
| AIO missing from the list | Check USB and the SDR rail, then repeat `spectrumhog --list-devices`. A [power wrapper](#aio-v2-rtl-sdr) may enable the rail only when you use its launcher. |
| Receiver reports busy | Close the other SDR client or decoder service using that receiver, then let hog reconnect. USB enumeration alone does not claim the device. |
| F3 skips my receiver | Check F4 for the receivers in this session. Start with the radios attached and [select AIO or C5](#choose-a-receiver) for switching. The demo and standalone AC1200 each have just one receiver. |
| The C5 survey uses the card | Start with `spectrumhog --radio c5 --no-wifi` to [scan on the C5 itself](#c5-wi-fi-surveys). |
| AC1200 missing from the list | Check USB power, `lsusb` for `0e8d:7961` and the `mt7921u` driver. Use the interface from `spectrumhog --list-wifi`. Its name can change. |
| AC1200 scan fails or reports busy | Read the error in `i` or the log. Check [scan privileges](#standalone-wi-fi-view) and let any other scan finish before retrying with `r`. |
| AC1200 `--monitor` refuses to start | Start with a managed, unassociated interface and permission to change mode (root or `sudo -n`). Read the log. If a killed session left the card in monitor mode, restore it with `sudo iw dev wlan1 set type managed` (use your interface name) and restart. |
| No 6 GHz results | Run `iw phy PHY info` with the PHY from `--list-wifi`. Check which channels are enabled. An enabled channel can still be quiet. |
| The FM band is moving but silent | PANO sweeps the band. Press `4` at a local station for [FM audio](#fm-broadcast-audio). For [other modes](#choose-a-starting-mode), check the title first. |
| Playback fails or stays silent | Check the playback error, `command -v aplay` and the default ALSA output. Then check mute, volume and voice squelch. |
| DATA has no reports | Check the [protocol and dial](#aprs-ais-and-weather-sensors). For sensors check `command -v rtl_433`, read `l` and press `I` to retry. |
| TETRA shows a cell but no audio | Check [Sync and speech status](#tetra-downlink). A cell can send signalling alone. Only confirmed clear speech plays. |
| No aircraft | Check the [decoder](#install-aircraft-decoders), report age and list filter. A working decoder can hear no traffic. Press `7` to retry a failed decoder. |
| Aircraft map has no receiver position | Check the gpsd endpoint and fix or supply [both coordinates](#receiver-position-and-aircraft-details). The `--no-gps` option disables the watcher. |
| C5 flashing stops with `Packet content transfer stopped` | Use the [uConsole flash wrapper](#build-and-flash), which handles the CM5 USB polling quirk. |

### Files and settings

| Symptom | Next check |
| --- | --- |
| No I/Q file after a trigger | A hit freezes a trace in RAM. Press `c` then Enter to save a **new** snapshot. Check `l` for the [filename](#check-an-iq-recording) or a write error. |
| A voice recording is short or missing | [Voice recording](#audio-recording) skips closed squelch. A take with no audio is removed. Retuning splits files. |
| The aircraft log is empty | Open `S` in aircraft mode. [Sightings](#sighting-log) stay open until the contact leaves or you exit normally. |
| Edits to a channel list have no effect | Check [which file is loaded](#saved-listening-channels). Press `R` in airband listening. An invalid reload keeps the last good list. |
| The demo changed my theme | F9 saves the choice across interactive sessions. Use [a temporary profile](#try-a-temporary-profile) to experiment. |

[Back to the procedure index](#find-a-procedure)

## AIO v2 RTL-SDR

[Tuning](#spectrum-views-and-tuning) · [Audio](#fm-broadcast-audio) · [DATA](#aprs-ais-and-weather-sensors) · [TETRA](#tetra-downlink) · [Aircraft](#aircraft-and-airband) · [Dependencies](#receiver-limits-and-dependencies)

Power the SDR rail and check `spectrumhog --list-devices`. The AIO
uses `librtlsdr0` and needs no SPECTRUMHOG firmware. With the SDR off,
`--radio aiov2` waits for it. If the launcher handles power for you,
keep that wrapper when switching between a checkout and a package.

**Start with one of these commands.** The opening panorama covers the
FM band. You can have the finest antenna in the street and still spend
all morning waiting for a panorama to make a noise. Press `4` for audio.

| First view | Command |
| --- | --- |
| FM panorama | `spectrumhog --radio aiov2` |
| Airband panorama | `spectrumhog --radio aiov2 --band air` |
| Live spectrum | `spectrumhog --radio aiov2 --frequency 145.525` |
| Broadcast audio | `spectrumhog --radio aiov2 --mode FM --frequency 98.0` |
| Aircraft | `spectrumhog --radio aiov2 --mode ADSB` |
| Aircraft with an AM channel ready for `L` | `spectrumhog --radio aiov2 --mode ADSB --airband 121.5` |
| Second USB tuner, 70 cm panorama | `spectrumhog --radio aiov2 --device 1 --band 70cm` |

A detected C5 or AC1200 can join the session. Use `--port` for a
specific C5 and `F3` to [switch](#switching-aio-c5-and-ac1200).
The AC1200 survey companion can reconnect independently.

Use `--serial SERIAL` in place of `--device N` to choose an exact USB serial
from `--list-devices`. The serial is resolved again on every reconnect, so
USB index changes do not select a different receiver. Missing or duplicate
serials report an error; use an index when receivers share a serial. Listing
does not claim the receiver, and unreadable USB identities are reported.
Serials are quoted so surrounding spaces remain visible; use `--device N`
for serials displayed with escaped characters.

`--ppm N` applies a whole-number frequency correction from -1000 to 1000 ppm
through `librtlsdr` (default: 0). FM, AM and NFM measure the residual error
from received carriers; AM and NFM correct each channel digitally
(see [automatic RF](#automatic-rf-gain-frequency-and-noise)). USB, LSB and CW
use the learned correction without tracking a carrier. The
`i` diagnostics panel reports that estimate and the `--ppm` value that would
centre the receiver. For example, after substituting your serial and the
reported correction:

```
spectrumhog --radio aiov2 --serial YOUR_SERIAL --ppm -2 --frequency 145.525
```

Both options stay in effect after reconnect. The `i` diagnostics panel shows
the applied correction, and saved SigMF descriptions record it alongside the
receiver identity in `core:hw`. Capture frequencies remain the requested tuning
frequencies; the driver applies the correction to the receiver clocks.

### Automatic RF: gain, frequency and noise

With the gain left on `a` (automatic, the default), hog runs its own gain
loop on continuous AIO tuner streams: broadcast FM, AM/NFM, USB/LSB/CW,
airband listening, aircraft decoding, DATA and TETRA. HF direct sampling
bypasses the tuner and leaves its remembered gain unchanged. Each 100 ms
block's peak and clipped sample count set the tuner gain so the 8-bit ADC
keeps a few dB of headroom: the gain rises by about 2 dB after half a second with more than
12 dB unused, falls by 3 dB (6 or 12 dB as more samples clip) as soon as
samples clip, and a level that clipped stays off limits for ten seconds so
speech bursts do not pump the gain between transmissions. The new gain is written
to the tuner on the running stream, without a restart or a gap in the audio,
and reaches the samples about two blocks later. The title shows `auto 32.8 dB`
with the gain in force. `g`/`G` step the manual gain from that value and
switch the loop off; `a` switches it on again. The snapshot modes (panorama
and live spectrum) have no continuous stream and keep the hardware AGC when
the gain is automatic, so levels there are unchanged. The C5 has only its
hardware AGC.

AM and NFM channels, including airband listening and the speech scan, are
fine-tuned digitally: the demodulator measures the carrier's offset from the
channel centre on every block with a channel/noise ratio of 8 dB or more
and moves its mixer to follow it, within ±2.5 kHz (AM) or ±3 kHz (NFM) of
the starting offset, so it cannot drift to a neighbouring channel. The
status line and the listening panel show the applied `AFC` offset. Those
carrier offsets, and the mean discriminator output of a found FM station,
vote on the receiver's reference error: one smoothed vote per channel, the
median across the last sixteen channels. New channels start from that
estimate, and the airband scan compares the carrier grid against the window
centre the receiver actually tuned. The `i` panel shows the estimate, how
many channels voted, and the whole-number `--ppm` that would centre the
receiver; broadcast FM itself is not corrected, since its 100 kHz channel
filter tolerates the offset. A transmitter's own frequency error enters its
vote, so an estimate from one channel is only as good as that transmitter.

AM, NFM, USB, LSB and CW playback passes through spectral noise reduction
(`e` toggles it; the status line and listening panel show `NR on` or `NR off`).
It tracks the broadband noise floor in each 10 ms frame's spectrum with minimum statistics
and attenuates bins that are mostly noise by up to 12 dB, so residual hiss
is reduced without a tonal "musical" residue. Frames of closed squelch are
left alone and keep the estimate for the next transmission. The output lags
by 5 ms. Broadcast FM is not processed. Nothing here identifies a station,
and the levels remain relative, not dBm.

### Spectrum views and tuning

`--frequency` accepts MHz with decimals. With no `--mode` it starts LIVE.
Use [`--mode PANO`](#choose-a-starting-mode) to set the cursor on a sweep.
The starting frequency must fall inside the selected preset.
The AIO presets are `fm` (88–108 MHz),
`air` (118–138 MHz), `2m` (144–148 MHz), `70cm` (430–440 MHz), and
`ism` (863–870 MHz). Key `1` returns to FM, `2` cycles the presets, and
`3` or Enter opens the live view. Tab cycles panorama and live. Left/Right
and the wheel step 0.01 MHz; PgUp/PgDn step 20 MHz. Press `f` to enter a
frequency directly. Returning to a panorama restores its saved cursor when
the current frequency is outside that preset.

#### Catch a burst in LIVE

[Try the trigger without a receiver](../wiki/First-Session.md#stop-on-a-peak) · [Review traces](#review-the-last-32-traces) · [Save fresh samples](#check-an-iq-recording)

Our first trigger was a man saying “There!” and pointing at an empty
patch of screen. This one keeps the trace.

The spike always waits for us to look away. We borrowed the single-shot
trigger and trace history idea from [SGT. WARHOG](https://github.com/0ct0sec/SGTWARHOG).
Press `3` for LIVE, then `!` or use F7 and search for `trigger`.

1. Check the latest peak. The starting threshold sits 3 dB above it, rounded
   up to a whole dB. The editor stops at the limits of the data format
   (0 to 127 dB for C5 continuous, −327 to +327 dB for snapshots).
   Up/Down move 1 dB, PgUp/PgDn move 10 dB, and Home measures that
   starting point again. Esc discards your edits.
2. Enter arms the trigger and resumes reception. Look for `ARMED` and the
   threshold in the title. A dashed line marks that level whenever it's on
   the scale. In isometric view the line crosses the front trace.
   Press `!` then `x` to disarm.
3. The first new spectrum with a bin at or above the threshold freezes the
   trace. `TRIGGERED` stays in the title. The peak readout and event log show
   the strongest bin's centre and level. Space resumes without rearming.
   To wait for another hit at the same level, press `!` then Enter.

Use the dB scale of the current receiver and settings. The trigger checks
the bins after the centre spur correction, before peak hold. On C5 continuous
it checks every spectrum in the block and stops at the first hit. A snapshot
can miss a burst between reads. No I/Q file is written. Changing the receiver,
mode, tuning, gain, filter or acquisition settings clears the trigger.

[![C5 demo stopped at a −25 dB threshold with the latest of 32 traces selected](warhog-triggered.png)](warhog-triggered.png?raw=true)

**Why the trigger fired.** The cursor at 2437 MHz reads −63 dB.
Over at 2405.085938 MHz a bin reached −18.46 dB, above the −25 dB
threshold. The trigger watches the whole trace. The small `pk` beside
the cursor reading shows the maximum held at that cursor frequency.

#### Review the last 32 traces

After a hit or a manual pause with Space, the peak strip shows one bar
per retained trace, oldest on the left. The height compares its peak with
the other peaks in the strip. A dot marks a trace with no usable bins.
You can still select it, and its peak reads `—`.
The diamond marks your selection. Press Up
for an older trace, Down for a newer one, or click or drag along the strip.
Backspace jumps to the latest trace. Space resumes reception.

`PRE-HIT 30/32  -19ms` puts you two traces and 19 ms before the hit. The
time comes from the host's acquisition timestamps. The selected peak sits
beside the strip or, on a narrow screen, in the status bar below it.
While you look back, the waterfall or isometric view shows only traces
up to that point. Backspace restores the usual waterfall
and peak hold. Channel occupancy still uses the rolling reception window.

One trace is a snapshot or a C5 continuous block maximum, except for the
triggered trace itself, which shows the first matching spectrum. The last
32 traces can cover much less than a second. They live in RAM for this
setup. Main-view `x` clears the strip, waterfall, peak hold and trigger.

#### Recorded FM spectrum

[![AIO v2 recording centred at 97.99 MHz with a bright stripe below the strongest peak](warhog-rf-waterfall.png)](warhog-rf-waterfall.png?raw=true)

**Dial and peak.** The waterfall divider reads −68 dB at the yellow line,
97.99 MHz. Follow the bright stripe on the left up to the trace.
That's the peak, 97.232969 MHz at −19.78 dBFS. We were dead on until
somebody switched the scale on.

[![AIO v2 recording centred at 102.02 MHz with a front peak at 102.901250 MHz and older ridges behind](warhog-rf-isometric.png)](warhog-rf-isometric.png?raw=true)

**Now and then.** At 102.02 MHz the front ridge reads −42 dB.
Follow the yellow line back. The highest reading at that frequency
was −35 dB ten replay seconds ago (`history max`). The strongest bin
anywhere on the front ridge is at 102.901250 MHz, −17.63 dBFS (`PEAK`).

**Read the replay clock.** Both pictures use AIO v2 RTL-SDR samples
rendered offline in Foot with Sixel graphics. Each recording holds
16,384 complex samples at 2.4 MS/s, about 6.83 ms. The front trace
averages 16 Hann-windowed, 1,024-point power spectra.

| View | Step between windows | Time on the replay clock |
| --- | ---: | ---: |
| Waterfall | 128 samples | 0.1 s |
| Isometric | 256 samples | 0.2 s |

In both views, 12 seconds of replay cover 6.4 ms between the first and
last window centres. Only the time axis runs 1,875× slower. Levels are
uncalibrated dBFS.

#### Flat and isometric views

[![C5 panorama with a yellow cursor at 2437 MHz and the strongest bin at 2432.890625 MHz](warhog-sweep.png)](warhog-sweep.png?raw=true)

**Flat view.** The peak and the stripe directly below it share a
frequency. The cursor sits at 2437 MHz, but the
strongest bin is at 2432.890625 MHz. Each new row pushes the older
ones down. Press `V` to put the past behind the trace instead.

[![C5 demo with the filled LIVE trace in front and 8.8 seconds of history on the right](warhog-isometric.png)](warhog-isometric.png?raw=true)

**Isometric view.** This v0.2.0 C5 demo shows LIVE at 2437 MHz. Read the
filled ridge first. Its peak is at 2443.914062 MHz, to the right of
the cursor. The scale on the right gives the age of each ridge behind
it. We added that after a reader asked when the ski lifts opened.

The layout follows the [Spectrum screens in 0ct0sec's SGT. WARHOG](https://github.com/0ct0sec/SGTWARHOG/blob/main/MANUAL.md#---0x0a----spectrum-the-band-live).
The title shows the band or tuned frequency. On a wide screen `SWEEP` or
`TRACE` counts acquisitions. The flat trace and waterfall share the MHz
axis below them. The `HI` to `LO` strip, when it fits, shows the colour
scale. Click or drag inside the plot to tune.

In Foot and other Sixel terminals that report cell size, the trace and
waterfall can resolve several peaks within one character. They use the
same frequency positions and dB colour scale. Read a waterfall colour
against the fill at that height on the trace or the `HI` to `LO` strip.

The newest waterfall row is at the top. Each three-pixel stripe holds
the strongest levels received during that interval, so a burst can remain
visible after the live trace drops. The times on the left follow the
actual acquisitions. In text mode, each column keeps its strongest bin
and each line shows two rows of history. Press `p` to toggle the thin
peak-hold line above the waterfall.

`PEAK` gives the centre and level of the strongest finite bin in the displayed
trace. In PANORAMA, move the cursor off that peak. The reading beside
`WATERFALL` follows you. `PEAK` still reports the loudest bin in the
sweep. On wider screens `FLOOR` gives the estimated noise
floor and `BIN` the width of one source bin. The last figure gives the
peak's height above that floor. AIO v2 and MediaTek levels use uncalibrated
dBFS. The C5 reports relative dB. A dash means no usable peak.

On a narrow screen, both views keep the cursor level or the word
`outside`. The top bar shows the frequency. An active delta reading
takes priority over the held peak and the repeated frequency. Widen
the terminal to see the span and additional readings together.

Press uppercase `V` to switch views. Tuning, acquisition and audio keep
running. Frequency runs across the front axis and level rises vertically.
Diamonds mark detected signals where no label sits. The filled front ridge
uses the waterfall colour scale. Its outline stays visible where the
thinner peak-hold line meets it. In Sixel, the older ridges use dimmer
shades of the same colours. Press `z` to fit the loudest burst still on
the plot, even with peak hold off. The noise floor follows the front trace.
Manual range settings can still clip the tops.

**Follow one frequency.** In Sixel, the solid dot marks the cursor reading
on the front trace. Follow the line back to the ring for the strongest
reading at that frequency in the displayed history. Read its level and age
beside `history max` in the title or, when space is tight, beside the
history ages. At 40 columns, `max -3@7.4s` means −3 dB at the cursor
7.4 seconds ago. The cursor follows one source bin even if a louder
neighbour shares its screen column. Missing readings break the line.

**Read the right edge.** Older ridges fade into the distance. The caption
gives the newest and oldest ages. If you see `64 rows → 10 ridges`, each
ridge keeps the strongest reading in each bin across a group of consecutive
waterfall rows. A brief burst can survive the squeeze. The tick beside a
ridge gives the age of its oldest row. The ring marks the group containing
the maximum, so use `history max` for the age of the actual reading.

**Count the rows.** On a wide screen, look beside `cursor` when several
rows share a ridge. The strip shows one bar per original row, oldest on
the left and newest on the right. Bar height uses the plot's dB range.
The highlighted bar marks the maximum. Ties go to the newest row.
A dot means no reading. The strip appears only when all the bars fit.
One tall bar tells you which row caught the burst. The burst itself
could have been shorter than that row.

Depth follows row order. Ages advance while paused without adding samples.
Resizing preserves the original bins and acquisition times, including
while a compact audio layout hides the plot. Terminals without pixel
graphics use eighth blocks for the flat trace and sextant blocks for the
ridges. Each bar keeps the strongest bin in its column.

Click or drag the front frequency axis to tune. The wheel and keyboard
also work. In either view, `w` toggles carrier candidates and `x` clears
history.
Use the [WarHog display checks](#warhog-display-standard) to compare both views.

Press `d` to set a **delta marker** at the cursor. The readout then reports
the cursor's offset from the marker and the level difference between the two
source bins, both live, so a modulation sideband, a channel spacing or the
drop into an adjacent channel can be read directly: `Δ +600 kHz -15 dB`.
The flat view draws the marker as a dotted line. The isometric view
draws it on the front plane. Both show `△` on the axis, even beside the
cursor or at a detected peak. When both markers share a character cell,
the cursor `▲` takes priority.

Press `d` on the marker or `D` anywhere to clear it. Press `d` elsewhere
to move it. The marker stays through band and mode changes. Its reading
returns when the frequency comes back into view. You can use it in
panorama, LIVE and the spectrum beneath the audio modes.

### Kraków presets

Press uppercase **`P`** on an AIO main screen or use F7 and type `krakow`.
Left/Right or Tab changes the group. Up/Down, the wheel or a click
selects a row. **Enter** tunes the carrier and selects the audio mode.
**Esc** closes the list without touching the dial. Lowercase `p` still
toggles peak hold on the spectrum.

| Group | Bundled channels | Try it from the opening FM panorama |
| --- | --- | --- |
| [FM](../hog/data/fm-channels.json) | 24 Kraków broadcast stations | `P` then Enter for Radio Kraków at 101.6 MHz, or Down before Enter for RMF Classic at 87.8 MHz |
| [NFM](../hog/data/repeater-channels.json) | Six analog amateur repeater outputs on 2 m and 70 cm | `P`, Right, Enter for SR9P on Koskowa Góra at 145.6625 MHz |
| [AM](../hog/data/airband-channels.json) | 11 airband channels around Kraków | `P`, Left, Enter for Balice Tower at 123.250 MHz |

We set the bottom of the FM dial to 88 MHz. RMF Classic had been
waiting 200 kHz downstairs.

The lists ship with hog and work offline. An asterisk marks a matching
mode and frequency. The names come from the lists. Check `R` in FM for
what the station sends over RDS. A repeater may be quiet or out of range.
Each file links to its sources. Assignments can change.

In FM, NFM or AM the picker opens on that group. From aircraft mode it
opens on AM. Enter leaves aircraft decoding for ordinary AM audio.
For a quick listen with a return to aircraft decoding, use **`7`, `L`, `p`**
instead. Both menus use the same [saved airband list](#saved-listening-channels),
including your own file if configured.

### FM broadcast audio

[![Paused FM display with the dial at 98.25 MHz and a recorded peak at 97.200781 MHz](warhog-fm.png)](warhog-fm.png?raw=true)

**Dial and peak.** The yellow triangle marks 98.25 MHz. In FM mode the
receiver centres the sampled band 250 kHz below the dial, here at 98 MHz.
The strongest bin in this [offline replay](#recorded-fm-spectrum) is
97.200781 MHz at −10.09 dBFS. The display is paused. The picture tells
you where the energy was. We can't get a station name out of it.

Press `4` for FM broadcast audio at the cursor (87.5–108 MHz). Outside
that range it starts at 98 MHz. The FM panorama still spans 88–108 MHz.
`--mode FM --frequency 98.0` starts listening
directly. Audio uses the default ALSA output through `aplay`, supplied by
Debian's `alsa-utils` package. Install it with `sudo apt install alsa-utils`
if needed. The spectrum and waterfall continue from the same I/Q stream.

In FM audio mode, `j` seeks the previous station and `k` seeks the next,
wrapping through the broadcast band once. `Esc` stops seeking; manual tuning
also stops a seek. Left/Right and the wheel tune by 100 kHz, Home/End select
87.5/108 MHz, and `f` enters a frequency. `-`/`+` adjusts volume, `m` toggles
mute, `C` records the audio (see [audio recording](#audio-recording)), and
Space pauses audio and acquisition. Press `3` for live spectrum
or `1` for the FM panorama. Seeking mutes audio while probing frequencies;
the display reports progress and the result. Detection uses signal strength
and occupied bandwidth, so it can miss weak or quiet stations; the station
name comes from RDS once the station is playing.

FM playback is mono at 48 kHz with 50 microsecond de-emphasis, using continuous
2.4 MS/s I/Q reads and an offset receiver frequency to keep the station away
from the DC notch. The tuner gain follows hog's automatic gain loop unless
`g`/`G` set it by hand. Stereo is not decoded. Audio output failures
appear on screen; the receiver remains connected. The C5 cannot tune the
broadcast FM band and does not provide this mode.

#### RDS

The station's **Radio Data System** is decoded from the same stream. The
title shows the programme service name as soon as all of its eight
characters have arrived, and the status line adds `RDS <name> · <type> · TP`
(or `TA` during a traffic announcement) with the radiotext on the row below
when the screen has room. Press `R` for the RDS panel: PI code, name,
programme type (and PTYN where sent), traffic and music/speech flags, the
stereo bit, radiotext, clock time with its UTC offset, the alternative
frequencies the station lists, and decoder statistics (block
synchronisation, pilot level, groups by type, failed and corrected blocks).
Everything resets when the frequency changes.

The decoder translates the 57 kHz subcarrier with a matched filter, takes
the stereo pilot's third harmonic as its carrier reference when the pilot is
present, removes any residual offset from the squared signal, reads each
bit from the sign of its two halves, synchronises on two consecutive blocks
in A-B-C-D order and corrects bursts of up to five wrong bits. It costs about
16 ms per 100 ms block on the uConsole together with the FM demodulator. On
the bench, two Polish public stations decoded 535 and 3194 consecutive
blocks without a failed block.
Stations that scroll text through the name field show the segments as they
arrive, so a name can briefly mix two messages. RDS is what the station
transmits about itself: nothing here verifies it. `tools/rds_probe.py MHz`
decodes a station outside the UI and prints the result.

### Analog AM/NFM voice

For **analog voice**, press `5` for narrow FM (`NFM`) or `6` for `AM` at the
cursor, then `f` to enter the channel frequency. These modes use the AIO v2
tuner from 29.05 to 1740 MHz. Starting directly from the command line requires
an explicit frequency; these examples illustrate the controls and do not
identify a local emergency service:

```
spectrumhog --radio aiov2 --mode NFM --frequency 145.5
spectrumhog --radio aiov2 --mode AM --frequency 121.5 --squelch 8
```

Use the modulation and frequency assigned to the channel you want to hear.
Medical, search-and-rescue, emergency and police names are not frequency
presets. Their local channel assignments and radio systems must be established
before tuning. These modes decode analog AM or NFM only: they do not decode
digital voice, follow trunked systems, or decrypt encrypted traffic.

In AM/NFM, Left/Right and the wheel step 6.25 kHz, and PgUp/PgDn step 1 MHz.
`f` accepts frequencies to 1 Hz precision in MHz. `,` lowers the squelch
threshold and `.` raises it, from 0 to 40 dB. The default is 8 dB;
`--squelch 0` keeps audio open for weak
signals or manual tuning. Squelch uses estimated channel/noise power, not a
calibrated signal level. `-`/`+` changes volume, `m` mutes, and Space pauses
audio and acquisition. `j`/`k` station seek is available in broadcast FM only.
`C` records the audio (see [audio recording](#audio-recording)).
Press `3` to return to live spectrum. Audio uses the same `aplay` output and
continuous 2.4 MS/s stream as broadcast FM, with mono playback at 48 kHz.
The status line adds the digital `AFC` offset that keeps the carrier centred
and whether noise reduction is on; `e` toggles it. The tuner gain is
automatic unless `g`/`G` set it (see
[automatic RF](#automatic-rf-gain-frequency-and-noise)).

In NFM the status line also shows a **CTCSS** tone when one is detected
under the speech, as `CTCSS 88.5 Hz`, and `last CTCSS 88.5 Hz` after that
transmission ends until the next one is heard. The detector decimates the
demodulated audio below 300 Hz to 2 kHz, keeps the last two seconds of
open-squelch audio and reports the standard tone (67.0 to 254.1 Hz) nearest
a line that stands at least 10 dB above the rest of the band, is narrow
enough to be a steady tone, has no second harmonic, and holds within half a
hertz for half a second; it needs about a second and a half of
transmission. A sub-audible whistle without harmonics would also be
reported. Digital coded
squelch (DCS) is not decoded, and the tone identifies a squelch setting, not
a user or an agency.

### USB, LSB and CW audio

Press `8` for USB, `9` for LSB or `0` for CW at the current frequency.
These modes tune 0.35-1740 MHz, skipping 28.8 up to 29.05 MHz so the
250 kHz listening offset stays on the same receiver path as the dial.
Enter a valid frequency in live spectrum before selecting the mode, or
start directly:

```sh
spectrumhog --radio aiov2 --mode USB --frequency 14.2
spectrumhog --radio aiov2 --mode CW --frequency 7.03 --squelch 0
```

USB and LSB pass 300-2700 Hz on their respective side of the dial; CW
plays the dial carrier as a 700 Hz tone through a 500 Hz filter. They keep
a fixed offset and do not track or vote on a carrier. Left/Right and the
wheel step 1 kHz; PgUp/PgDn step 100 kHz. Both skip the path gap.
Volume, mute, squelch, noise reduction and recording use the same controls
as AM/NFM. HF direct sampling bypasses tuner gain and the tuner IF filter.

### Audio recording

Two takes in the same second used to be a very efficient way of owning
one take. Look for a suffix on the second WAV. Check the event log if a
recording stops early.

1. In FM, NFM, AM, USB, LSB, CW or the airband listening panel,
   press uppercase `C`. Look for `REC` and the length in the title.
2. Press `C` again to stop. Open the event log with `l` from the main
   view. Each completed take appears there.
3. Look in `captures/` under the directory you started in. Each file
   follows `hog_<MHz>MHz_<mode>_<time>.wav`. The clock uses host local time.

The recorder writes 16-bit mono at 48 kHz after noise reduction and
before volume and mute. Muting the speaker leaves the recording running.

| During the take | On disk |
| --- | --- |
| Broadcast FM | Continuous audio at about 5.8 MB per minute. |
| Voice or airband with closed squelch | Quiet blocks are skipped. A file with no audio is removed. |
| Retune, scan hop or mode change | The current file closes. The next transmission starts a new file at its own frequency. A numeric suffix separates takes started in the same second. |
| Storage failure | Recording stops. Hog closes the file with the audio it has, reports the error and keeps playing. |

**Before sharing**, check the WAV INFO comment. It names the clock
and records a fresh GPS fix at file close if available. A single fix
describes the receiver at that moment. Start with `--no-gps` to omit
coordinates. That also disables GPS for the aircraft map.

In the `L` listening panel, `C` enables automatic saving across channel
changes and scan hits. It starts off. Once enabled, each transmission
gets saved without another key press. The [rolling playback buffer](#listen-to-airband)
works independently.

[Back to the procedure index](#find-a-procedure)

### APRS, AIS and weather sensors

Press uppercase **`I`** in the AIO main view or search for `aprs` with
F7. DATA keeps the dial if it falls in a supported range. Otherwise it
starts on 144.8 MHz. Lowercase `i` still opens radio diagnostics.

From the `s` signal list, highlight a peak and press `I`. Hog uses
the nominal APRS or AIS channel within the [carrier rule](#rules)
tolerance and the measured frequency elsewhere. An unsupported peak
leaves the list open. Decoding starts on fresh samples, so a short burst
may already be over.

| What to read | Enter with `f` in MHz | What can appear |
| --- | --- | --- |
| APRS on 2 m | 144–148 | AX.25 source, destination, path and information field. Unambiguous station, object and item positions show decimal degrees. |
| Marine AIS | 161.975, 162 or 162.025 | Both channels together, marked A or B. MMSI, report type and the fields present in that report. |
| Weather sensors | 310–320, 433–435, 863–870 or 902–928 | Model and fields supplied by `rtl_433`, such as channel, temperature, humidity and battery status. |

Use Left/Right or PgUp/PgDn to cycle through 144.8, 162, 433.92, 868.3,
915, 315, 144.39, 144.64 and 145.175 MHz. Home and End take you to the
first and last presets. Pick the channel used in your area. One tuner
stays on one preset until you move it. To start directly on AIS, run

```sh
spectrumhog --radio aiov2 --mode DATA --frequency 162
```

**Reading the list.** Each row starts with the local reception time.
The count includes all reports since tuning. The newest 64 stay in RAM.
AIS reports from both channels share one list, newest completed packet
first. Several reports can show the same second.

Press Space to pause reception. Up/Down and the wheel scroll one line
at a time, including wrapped lines. The wheel leaves the preset alone.
Backspace returns to the newest report. Space resumes with a fresh decoder.
Changing frequency, leaving DATA or reconnecting clears the list.
Press `3` for LIVE. A running stream with zero reports tells you samples
are arriving. A question mark over a spectrum peak still means a guess.

**What earns a row.** The AIO supplies continuous signed I/Q at 2.4 MS/s.
Hog checks the HDLC flags, bit stuffing and frame checksum for both
packet decoders. A pause, capture, manual gain change or other interruption
discards any incomplete packet.

* **APRS** uses 1200 baud AFSK with 1200 and 2200 Hz tones. Hog tracks
  the timing of tone changes alongside its fixed sampling phases. A long
  packet can drift past one sampling point and still pass the checksum.
  Several good reads of the same closing flag earn one row. Hog accepts
  [AX.25](https://files.tapr.org/tech_docs/AX25/AX25.2.2.pdf) UI frames
  with PID `F0`. A `*` marks a used relay. Hog reads ordinary and
  compressed [APRS](https://www.aprs.org/doc/APRS101.PDF) positions
  and preserves timestamps and comments. Objects and items show their
  names and whether the sender marked them `live` or `removed`.
  Compressed reports can include motion, wind, altitude or radio range.
  **Mic-E** puts half the fix in the destination address. Hog reads the
  latitude and hemisphere flags there and the longitude in the packet
  body. You get position, speed, course when known and
  message status. Ambiguous positions and unsupported information fields
  stay as printable text where possible.
* **AIS** uses one passband centred at 162 MHz and two 9600 baud
  channels at 161.975 and 162.025 MHz. [Message types](https://gpsd.gitlab.io/gpsd/AIVDM.html)
  1–3, 18 and 19 can give position, speed in knots and course over
  ground. Type 9 adds altitude in metres for search and rescue aircraft.
  Long-range type 27 uses coarser coordinates and whole degrees for
  course. Its [latency flag](https://www.itu.int/dms_pubrec/itu-r/rec/m/R-REC-M.1371-6-202602-I%21%21PDF-E.pdf#page=147)
  can mark a fix over five seconds old. A trailing `+` on speed or
  altitude means at least that much.
  Types 5 and 24 can supply a name or callsign and type 5 a destination.
  Type 21 identifies navigation aids, including virtual ones, and joins
  extended names. Types 4 and 11 show station positions and UTC, 10 a
  UTC request, 12 addressed safety text and 14 broadcast text. Types 7
  and 13 show acknowledgements and 20 shows slot reservations.
  For binary messages (6 and 8) hog identifies the application by its
  DAC/FID codes and shows the destination when addressed. It leaves the
  application payload undecoded. Unavailable position, speed and course
  fields are omitted. Use this display for observation only.
* **Sensors** use the default device decoders in the installed
  [rtl_433](https://github.com/merbanan/rtl_433). Hog sends 240 kS/s
  through a local pipe with configuration files disabled. Support and
  integrity checks vary by model. A wideband or off-frequency sensor
  may be missed. If the helper stops, check `l` for the error and press
  uppercase `I` to retry. APRS and AIS work without the helper.

**Offline check.** Run `./tools/check.py host 'test_packet*.py'`.
The tests supply synthetic I/Q, including two simultaneous AIS signals,
alternating AIS channels split across reads, a damaged checksum, Mic-E
and APRS packets at 1194 and 1206 baud. These are fixture speeds. The
receiver still listens for 1200 baud. With `rtl_433` on PATH, the
[Nexus](https://github.com/merbanan/rtl_433/blob/22.11/src/devices/nexus.c)
fixture should report 21.5 °C and 56% humidity. Without the helper that
test skips. On air, compare a nearby known sensor with its display.
Change presets and check that its old reading disappears.

### TETRA downlink

**Check the Sync count before the volume knob.** A cell can send
valid signalling all evening without carrying clear speech. We learnt
this with the speaker at full tilt. The next FM station came through
beautifully in the kitchen.

On the AIO v2, press `f` to tune a downlink in MHz, then uppercase `T`.
From the `s` signal list, `T` starts the decoder at the highlighted peak.
A `TETRA?` label gets you a frequency to try. The first CRC-valid sync burst
gives you the mobile country code (MCC), network code (MNC) and cell colour
code. When the cell broadcasts SYSINFO, the screen also shows its advertised
main downlink. The tuner stays where you put it. To change it while
decoding, press `f` or choose **Receiver → Enter frequency** in the menu.
Left and Right step by 6.25 kHz.

To open the decoder directly, use your channel frequency in MHz. This one
advertised itself as the main downlink on our AIO v2 bench.

```sh
spectrumhog --radio aiov2 --mode TETRA --frequency 420.0625
```

The AIO streams at 2.4 MS/s with the local oscillator 250 kHz below the dial.
If three consecutive I/Q blocks put the carrier at least 5 kHz to the same
side of the dial, the decoder shifts its digital filter by 5 kHz and starts
the frequency-tracking loop near the estimated carrier. That first correction
takes about 41 ms of I/Q. If lock still eludes it, the decoder checks the
offset again after a second. The displayed offset includes the filter shift.
The Sync count beside it tracks CRC-valid sync bursts.
Left/Right moves your dial by 6.25 kHz. If the ADC clipping figure
climbs, `g` lowers gain. Press `3` to return to the spectrum.

Speech plays when the decoder confirms a clear speech call on this
carrier. Encrypted and unclassified calls stay silent. Use `m` to mute and
`-` / `+` for volume. If the audio output fails, cell decoding continues
and `T` retries playback. Retuning, pausing or reconnecting starts a fresh decode.

The optional helper lives at `~/.local/bin/hog-tetra-rx`. To build or update
it, run the following from the checkout. The build uses Git, CMake, a C/C++
compiler, patch and the VOLK development library. It fetches the pinned
decoder sources and the checksum-verified ETSI speech codec. Press `T` to
retry after installing it.

```sh
.venv/bin/python tools/build_tetra.py
```

For a repeatable reception check without a transmitter, run the two commands
below. The Python tests cover keyboard tuning, the clipping and voice readouts
at 40×12, and stream resets after an interruption. The native check fetches
a public speech fixture on first use and compares the decoded samples with
the reference. A 680 ms fixture checks that you get the cell identity and
advertised downlink at both −8 and +8 kHz of mistuning. Longer fixtures
check clear speech, reacquisition after a gap, and adjacent-channel rejection.

```sh
.venv/bin/python -m unittest discover -s tests -p 'test_tetra*.py'
.venv/bin/python tools/tetra_smoke.py
```

[Back to the procedure index](#find-a-procedure)

### Aircraft and airband

[Sources](#offline-aircraft-sources) · [Install decoders](#install-aircraft-decoders) · [Listen](#listen-to-airband) · [Channels](#saved-listening-channels) · [Map](#aircraft-map-and-rewind) · [Search](#find-and-watch-aircraft) · [Alerts](#alerts-altitude-colours-and-session-statistics)

Press **`7`** or run `spectrumhog --radio aiov2 --mode ADSB`. A fresh
setup uses Mode S and ADS-B on 1090 MHz. Press `u` for the
[decoder list](#offline-aircraft-sources). Check the source, age and
reception status before reading a contact as live.

| From | Press | Result |
| --- | --- | --- |
| Aircraft list | Up/Down or click, then Enter | Open telemetry for the selected contact. |
| Telemetry | Left/Right | Visit the previous or next contact in the filtered, sorted list. Up/Down scrolls the fields. Esc closes the panel. |
| List or telemetry | `[` / `]`, `{` / `}`, `\` | [Rewind or return to live](#aircraft-map-and-rewind) while keeping the selection. |
| List or telemetry | Space | Pause or resume reception. A cached field keeps ageing even when the picture stands still. |
| Aircraft view | `?` | Read the controls at the current terminal width. `g` / `G` and `a` control gain. |
| Aircraft view | `3` or Esc, `1` | Return to LIVE with `3` or Esc. Press `1` for the FM panorama. |

The telemetry title reports pause, airband listening, stale data and
decoder failure. Replay shows the age of the selected frame and which
fields came from cache during a reception gap.

Aircraft arrivals play **"Traffic, traffic"**; departures from the live list play
**"Clear of conflict"**, using bundled synthesized voices and the existing
`aplay` output. These are familiar [TCAS callouts](https://www.faa.gov/documentLibrary/media/Advisory_Circular/AC_90-120.pdf)
used here only for list changes: hog does not assess collision risk, and a
departure does not establish clear airspace. Cues are on by default; **`M`**
mutes/unmutes them in the aircraft view and telemetry panel. They share mute
and volume with the radio audio modes; adjust volume in the `L` listening panel.
One cue covers each batch of arrivals or departures, including the first
received contacts. Sorting, filtering, map changes and replay do not generate
cues. Replay stays quiet while live membership continues updating.

Paused, disconnected, stale or failed reception and airband listening cancel
cues without announcing departures. After a decoder restart, contacts already
known before the gap can reappear silently until their original 60-second
message expiry. Playback runs separately from reception, coalesces pending
cues, and releases the sound output between callouts. Audio failures appear in
the `l` log and leave decoding running; mute then unmute with `M` to retry.
The voices are bundled, so no speech service or runtime speech synthesizer is
needed. [Audio provenance and regeneration](#aircraft-list-callouts)
are included with the clips.

#### Offline aircraft sources

[Install decoders](#install-aircraft-decoders) · [Verify reception](#verify-aircraft-reception) · [Watchlist](#find-and-watch-aircraft)

Press **`7` then `u`** on AIO v2, or click **u source** when it appears
beside the aircraft count. Highlight a source with Up/Down, the wheel or
a click on its name. Press **Enter** to hold it. **Esc** discards edits
and leaves reception alone. The asterisk marks the current preset.

Press **`i`** on a preset to check the tuner centre, decoder, sample rate
and individual channels. Esc takes you back to your selection. Each
preset uses one continuous I/Q stream. Its channels run together.
Switching sources stops the previous decoder.
The same address gets one row across presets. ACARS registrations match
other registrations only. A shared callsign alone never joins two aircraft.
In a mixed list, `@ABC123` is a registration and `ABC123` is a transponder
address. The terminal and badge keep the `@` so you can tell them apart.

On a held source, a contact and its position each expire after 60 seconds.
A scan adds one dwell time per checked preset, even if some are
unavailable. At 10 seconds per visit the map keeps the last fix for
80 seconds with two sources and 130 seconds with all seven. We used to
give a fix 60 seconds to survive a 70-second lap.

**LAST FIX** marks an observed position held on the map. The seconds beside
it count from the fix. The list age counts from the last message. A new
message without coordinates can update the row while the marker stays put.
Retuning restarts neither clock. A new fix moves the marker.
Increasing the dwell extends the window for reports and fixes still on
screen. Anything that already expired stays gone.

Message counts and rates follow the current decoder. Retained contacts
cannot trigger alerts or tune a voice assignment. Use `[` to review
the original reports.

**Choose a scan.** Press **`u` then End** for the scan row. A fresh
picker offers **Scan all**. If only some boxes are checked, `a` checks
all seven. With all seven checked, `a` clears the boxes.

To try **ADS-B and VDL2** from a full list, press `a`, Home, Space,
Down, Space. Check for **Scan 2/7**. Left/Right cycles through 10, 30,
60 and 120 seconds per visit. Enter starts the scan. The terminal
counts down the current visit. The badge shows the configured interval.

| In the picker | What happens |
| --- | --- |
| Space on a source, or click its box | Add or remove that preset. The receiver carries on while you edit. |
| End, then `i` | Review the checked sources. Esc returns to the scan row. |
| Left/Right | Jump to the scan row, then change the interval. While editing boxes the arrows change it in place. |
| Enter after editing | Apply the checked boxes from any row. One check holds that source. An empty list keeps the picker open. |
| Enter on a name before editing | Hold that source, even if it was outside your scan. |

The first pass starts on the current preset if checked, otherwise the
first checked preset in the table below. It follows table order and
wraps to the top. With seven working presets at the default 30 seconds,
allow just over 3½ minutes for that pass.

Open `u` again. **`*`** marks the tuned preset. **`+`** means it decoded
at least one aircraft on its last completed visit. A single ACARS
registration earns the same priority as a hundred ADS-B contacts.
Cached rows and anonymous Mode A/C replies don't count. A quiet visit
clears the `+`.

After the first pass, the tuner favours presets with a `+`. Each turn
they wait counts double, and they win ties. If only 1090 MHz keeps
hearing aircraft with all seven presets available, it comes round every
four visits instead of every seven. Quiet presets keep moving up the
queue. Available presets that haven't had a turn yet go first.
If all presets are quiet or all have a `+`, the tuner visits the one
that has waited longest.

The title counts down from the first good block of I/Q. Every visit
gets the full interval. Two consecutive visits to the same preset keep
the stream open. Retuning and decoder startup take extra time.
While the tuner is away it misses transmissions. Pick any named source
and press Enter to hold it indefinitely. Selecting the one already
tuned keeps its stream running.
Press `H` to search up to five minutes of earlier reports across presets.
Pausing, listening to airband or losing the receiver interrupts the dwell.
Reception resumes with a full dwell on the same preset if it's still
available. An interrupted visit leaves its previous priority alone.

The picker marks missing programs, failed decoders and Glider with
**no fix** when the receiver position is unknown. The scan skips those
sources. If a decoder fails, `l` from the main view shows the reason.
Press `7` to retry failed decoders. With one usable preset the stream stays
open. With no installed decoders or only Glider waiting for a fix, hog waits
for one to become available. You can still press `u` to change the selection.

| Preset | Tuner centre | Sample rate | Local reception |
| --- | --- | --- | --- |
| `1090` | 1090 MHz | 2.4 MS/s | Mode S, ADS-B, ADS-R, TIS-B and anonymous Mode A/C replies through [readsb](https://github.com/wiedehopf/readsb) |
| `vdl2` | 136.8 MHz | 1.05 MS/s | Aircraft addresses, ACARS identities and XID positions when present through [dumpvdl2](https://github.com/szpajder/dumpvdl2) |
| `acars` | 131.4 MHz | 2.4 MS/s | VHF ACARS registrations and flight IDs through [acarsdec](https://github.com/f00b4r0/acarsdec) |
| `acars-low` | 129.7 MHz | 2.4 MS/s | Lower VHF ACARS channels |
| `glider` | 868.3 MHz | 1 MS/s | European FLARM, OGN1 tracker and ADS-L positions on 868.2 and 868.4 MHz |
| `p3i` | 869.4 MHz | 1.152 MS/s | PilotAware P3I positions on 869.525 MHz |
| `uat` | 978 MHz | 2.083334 MS/s | UAT downlinks and TIS-B through [dump978](https://github.com/mutability/dump978) |

VDL2 monitors 136.675 through 136.975 MHz in 50 kHz steps. ACARS monitors
130.825, 130.850, 131.125, 131.475, 131.525, 131.550, 131.725, 131.825
and 131.850 MHz. The lower preset covers 129.125, 129.350, 130.025,
130.425 and 130.450 MHz. Enter on a contact shows the received data channel.
Only aircraft transmissions create contacts. A VDL2 ground message can
supply a [voice assignment](#listen-to-airband) for a matching contact.
Message bodies are discarded. The optional sighting log omits assignments.
When the same ACARS block arrives on several channels within 200 ms, the
list counts one message and shows the channel with the strongest signal.
ACARS contacts use `@REGISTRATION` in the watchlist and have a null `hex`
in the sighting log. A `~` prefix marks a non-ICAO address. When available,
the log includes the observed report types in `sources`.

The two ACARS presets show the channel count and frequency range in the
picker. While earlier addressed contacts remain, press `m` to switch
between the map and the combined list. Once only ACARS remains, the
list shows registrations, flight IDs and channels. Press `s` to sort by registration, age or signal strength.
Press `f` to switch between all reports and watched registrations. A wider
list also shows the signal in dBFS. At 40 columns, press Enter to see it.
Position filters and the map return when you switch back to a source that
can report positions. Rewind uses the controls for the recorded source.
Closing airband listening always resumes the live preset.

In `1090`, `S` shows Mode A/C activity for the current decoder and the most
frequent codes when replies are detected. These pulse patterns can be
ambiguous or caused by noise. They carry no unique aircraft address and
do not create tracks, raise squawk alerts or add to the aircraft count.

Glider needs a current GPS fix or both `--receiver-lat` and `--receiver-lon`.
Check the system clock against UTC for FLARM. The receiver uses the local
[traffic demodulators from dump1090-gg](https://github.com/47494749/dump1090-gg)
and the [OGN1 packet layout](https://github.com/pjalocha/esp32-ogn-tracker/blob/master/main/ogn1.h).
The glider helper skips encrypted OGN packets and position reports marked
stealth or no-track. Only received coordinates appear on the map. A single
receiver cannot multilaterate. Coverage depends on local transmitters,
regional frequencies and the antenna.

##### Install aircraft decoders

For 1090 MHz put [wiedehopf/readsb](https://github.com/wiedehopf/readsb#how-to-install--build)
on `PATH`. Check with `command -v readsb`. Close other clients or services
using this RTL-SDR. Hog sends its own 2.4 MS/s I/Q stream to a private
readsb process. It needs no running readsb service, internet connection
or web map. The AIO device, serial and ppm correction still apply.

If the decoder is missing, stops or stalls, read `l` for the error and
press `7` to retry once resolved. The receiver stays available for other
modes. Tuning and sample rate follow the active preset, including for
I/Q captures.

Build the other helpers once from a [checkout](#run-from-a-checkout)
as the user who runs hog.

```sh
sudo apt install git build-essential cmake pkg-config libglib2.0-dev zlib1g-dev
python3 tools/build_aircraft.py
```

To hold VDL2, run `spectrumhog --radio aiov2 --mode ADSB --aircraft-source vdl2`.
To scan with 30 seconds per visit, run

```sh
spectrumhog --radio aiov2 --mode ADSB --aircraft-source all --aircraft-dwell 30
```

For just ADS-B and VDL2, give two or more distinct preset names separated
by commas. The first pass follows picker order even if you reverse them.

```sh
spectrumhog --radio aiov2 --mode ADSB --aircraft-source 1090,vdl2 --aircraft-dwell 10
```

Only the explicit build fetches missing pinned sources from GitHub.
For a disconnected build, copy the populated `~/.cache/spectrumhog/aircraft`
directory from another machine and pass its location with `--cache`.
The helpers and their local libacars live in
`~/.local/lib/spectrumhog/aircraft/`. Hog sends I/Q over private pipes.
No aircraft feeds, remote lookups or decoder services are needed.

The interactive launcher remembers the choice in
`$XDG_CONFIG_HOME/spectrumhog/aircraft-source.json`, under `~/.config`
by default. A missing or unreadable choice falls back to 1090 MHz.
A scan saves the checked presets and interval. The next session starts
at the first checked preset. Priorities stay in RAM. Starting a new scan or leaving
aircraft mode clears them. `--aircraft-source` overrides startup for one run.
`--aircraft-dwell` requires `--aircraft-source all` or a list. Omit `--frequency`
when scanning in ADSB mode. Headless runs default to `1090` independently
of the saved choice. If a helper is missing,
press `u` to choose another source or build the helpers and press `7` to retry.

##### Verify aircraft reception

Run `./tools/check.py host 'test_aircraft*.py'` after building the helpers.
The native tests pipe synthetic I/Q directly to the decoders and replay
the VHF examples from the default build cache. They skip unavailable
helpers and fixtures. Check the source picker with
`.venv/bin/python tools/ui_audit.py --sizes 40x12,80x24,124x27 --only 'aio/ADSB*+sources'`.
For the hardware check, use a temporary XDG_CONFIG_HOME for two launches.
Select VDL2, press `L` then Esc, and verify that the status returns to
136.8 MHz. Exit with F10 and launch again with `--mode ADSB` and no source
option. Check the same preset returns. Try each preset with a suitable
antenna and check the rate, fresh telemetry and received fields. A fresh
empty list confirms the stream only. It cannot confirm on-air decoding.

Repeat with `u`, End, Left, Enter for a 10-second scan. Verify the countdown
and centre change, then open `L` during VDL2. Esc should restart VDL2 with
10 seconds. With an RX fix and a positioned 1090 contact, watch its marker
through a full lap. Check the LAST FIX age keeps increasing until a new
position arrives. Open `u` after the first pass. Check for `+` beside
presets that heard aircraft and watch for earlier returns to those
presets. Check a fresh launch restores scanning with no `+` marks, then
select a named preset and relaunch to verify the hold.

Repeat with just ADS-B and VDL2 at 10 seconds. Check **Scan 2/7**,
open `L` and return with Esc. Relaunch and verify the same two boxes
and interval. Uncheck one, press Esc and reopen `u` to check both
are still selected. Press `a` then Enter to restore Scan all. For a synthetic
voice assignment and the compact picker, run the following check.

```sh
.venv/bin/python tools/ui_audit.py --sizes 40x12,80x24,124x27 \
    --only 'aio/ADSB*+scan*' --only 'aio/ADSB*+assignment'
```

#### Listen to airband

To hear **pilot and controller voice** from the aircraft view, press `L`.
The AIO v2 has one tuner. Hog closes the decoder, retunes to the
listening channel and plays AM audio through the same `aplay` output as the
other audio modes. Cached aircraft keep aging while the listening panel is
open, and the rewind history records a reception gap. Esc or `L` closes
the panel and restarts the selected decoder from a fresh stream.
After listening or pausing, telemetry says **LAST HEARD** for a cached
contact until the decoder hears it again or the report expires.

**When a controller assigns a voice channel**, the VDL2 view can show
**Voice** beside an aircraft address. Select that aircraft to see the
channel, press Enter to check its age, then **`L` in telemetry** to listen.
For example, channel 127.835 tunes the AM carrier at 127.833333 MHz.
If the assignment changes before the tuner switches, Hog stays in
telemetry and leaves the AM dial alone. Press Home if you've scrolled
down, check the new channel and press `L` again to listen. A pause or
stream restart clears the assignment.
From the main list or map, `L` keeps your own listening frequency.

Hog accepts immediate [CPDLC CONTACT and MONITOR instructions, UM117 and
UM120](https://www.icao.int/sites/default/files/APAC/APAC-APANPIRG/Report/apanpirg24rpt.pdf#page=471)
decoded by dumpvdl2. The ground message must address an aircraft heard
on the same VDL2 stream. The aircraft report and the assignment each
expire after 60 seconds. Conditional handoffs, free text and the frequency
of the data packet cannot set the dial. Replayed, paused or stale telemetry
cannot tune it either. An assignment doesn't prove the pilot changed
frequency or identify a voice on a shared channel.

ADS-B alone supplies no voice channel. If you miss the handoff, try
`L` then `p` for saved channels, `s` for activity or `v` for speech.

Airband listening continuously keeps the latest **five minutes of received
audio** in a rolling RAM buffer, enabled by default. `B` toggles this buffer;
turning it off clears it. Press `[` to replay the previous ten seconds, `]`
to move forward ten seconds, `{` to start at the oldest retained audio, and
`\` (or `}`) to return live. Replay plays the selected buffer segment and then
returns live automatically. Reception, scanning and any `C` WAV recording
continue during replay. Volume and mute apply to replay too.

The panel title shows `LIVE` or `REPLAY`, the retained duration and its `5:00`
limit; wider panels also show replay's offset behind the latest buffered
sample. The frequency and signal readings still describe the receiver's
current channel. Replay can contain earlier tuned channels and does not
identify an aircraft, pilot or controller.

The buffer captures audio after noise reduction and before volume or mute,
including closed-squelch silence. Its five-minute limit counts received
samples, not elapsed wall time: scan and reception gaps add no audio.
Retuning, pausing, and closing/reopening `L` preserve the buffer; leaving
aircraft mode clears it. Space stops replay while pausing/resuming reception;
rewind is also available while reception is paused. Closing `L` stops replay
and returns to the selected aircraft source. The buffer uses at most about 28.8 MB of PCM storage,
plus a temporary copy of the selected segment during replay. It does not
write files; use `C` to save WAV recordings.

The dedicated listening panel shows the paused decoder, for example `ADS-B PAUSED`. Larger terminals
show `MANUAL`, `ACTIVITY` or `SPEECH`, distinguish a scan's `SWEEP` from a
channel `HOLD`, and share one control block above scan hits or saved channels.
Tuning, audio, filter, scan and replay controls occupy grouped rows as space
allows. Controls and audio readouts stay in place when switching lists, and
these screens omit the duplicate bottom shortcut bar. Click a bracketed control
to use its displayed keyboard action. Related buttons wrap together; compact
terminals retain the readouts, a paged channel list and the shortcut bar. The panel
shows the channel, squelch state, estimated SNR, volume and receiver gain
(`auto` with the gain hog's loop chose, `gain` for manual gain, or `AGC`
before a stream starts), the applied `AFC` offset and whether noise
reduction (`e`) is on; paused or disconnected reception hides old signal
readings. Readings also disappear
after five seconds without a fresh audio block, with a `STALE` notice.
A failed I/Q save stays visible while fresh audio readings continue. Opening
or closing the listening panel, or retrying the decoder, also preserves
unrelated capture-save and control errors. `?` shows all listening controls,
with `Tab` for the next help page on small terminals.
Left/Right and the wheel step 25 kHz, Up/Down step 8.33 kHz, PgUp/PgDn step 1 MHz, Home/End
select 118.000/136.975 MHz, and `f` enters a frequency. Enter 8.33 kHz
channels by carrier frequency, for example `127.833333` for the channel
labelled 127.835. The [EUROCONTROL channel table](https://www.eurocontrol.int/archive_download/all/node/10364#page=89)
shows the spacing. `-`/`+` set volume, `m` mutes, `,`/`.` adjust squelch,
`e` toggles noise reduction, `C` records the audio, `g`/`G`/`a` set gain and
Space pauses. The default channel is 121.500 MHz,
the published aeronautical emergency frequency, so routine traffic there is
rare; `--airband MHz` presets another channel at start, and `--squelch`
applies here too. Use the published tower, approach or information
frequency for the airfield you want to hear, choose a saved channel with `p`,
or let the scan below find busy channels. The panel accepts
the tuner's whole AM voice range, 29.05 to 1740 MHz. This is receive only
and decodes analog AM; it does not decode digital voice or data links such
as ACARS or VDL.

#### Saved listening channels

Press **`p` in the listening panel** to open the saved frequency list. Click
a row or press its displayed **`1`–`8`** key to tune; **`Tab`** shows the next
page and **`p`** returns to scan hits. Selecting a saved channel stops a running
activity or speech scan and keeps AM listening open. The arrow keys still tune
normally, and the shared audio controls remain available above the list on
larger terminals. The compact list also fits a 40×12 terminal; `?` shows all
shortcuts, including controls omitted to fit the screen.

The bundled [Kraków/Balice list](../hog/data/airband-channels.json) contains Tower,
three Approach channels, Ground, Delivery, ATIS, both Kraków Information
sectors, Pobiednik Radio and Czyżyny Radio. The file includes source links
and the check date.
Names are saved labels, not identifications from received audio; assignments
are not updated automatically. Wider panels show the published channel beside
the carrier. For example, Tower's channel **123.255** tunes **123.250 MHz**.

To keep your own list, copy the bundled file. The commands below use the
installed package. From a checkout, use `hog/data/airband-channels.json`
as the source instead. The `-n` flag leaves an existing list alone.

```sh
case ${XDG_CONFIG_HOME-} in
    /*) config=$XDG_CONFIG_HOME ;;
    *)  config=$HOME/.config ;;
esac
mkdir -p "$config/spectrumhog" &&
    cp -n /usr/share/spectrumhog/hog/data/airband-channels.json \
        "$config/spectrumhog/airband-channels.json"
```

Edit that JSON file, then press **`R`** in listen mode to reload it. A valid
reload replaces the list without retuning or restarting reception. A failed
reload reports the error and retains the last good list. `r` still clears scan
lockouts. To use a different file:

```sh
spectrumhog --radio aiov2 --mode ADSB --airband-channels ./my-channels.json
```

Use this format for the channel list.

```json
{
  "name": "Local aircraft",
  "channels": [
    {"name": "Balice Tower", "frequency_mhz": 123.250, "channel": "123.255"},
    {"name": "Krakow Approach", "frequency_mhz": 121.075}
  ]
}
```

`frequency_mhz` is the actual carrier, a number from 29.05 to 1740 MHz;
`channel` is optional display text and never controls tuning. All entries use
AM. Up to 256 entries are supported, in file order; an empty `channels` list
disables the presets. An explicit `--airband-channels` file takes precedence
over the user file, which takes precedence over the bundled list. The default
user location is `~/.config/spectrumhog/airband-channels.json`, or under an
absolute `$XDG_CONFIG_HOME`. Invalid configuration is reported before startup.
`--airband MHz` still sets the initial listening frequency independently.

#### Airband activity scan

Press `s` in the panel to **scan the airband** for activity. One pass covers
118.000 to 136.975 MHz in ten 2 MHz windows, each a single retune and a
41 ms I/Q capture. The scan checks the full 8.33 kHz carrier grid, including
every 25 kHz channel. Each carrier is compared with the median power of its
own 300 kHz surroundings. A hit must exceed that floor by the squelch threshold
and contain AM modulation in the speech band. A strong silent carrier alone
does not stop the sweep or outrank a weaker modulated channel.
The scan parks on the strongest hit, plays it, and moves on once the squelch
has been closed for three seconds by default. Press `d` to cycle the reply wait
through 1, 3, 5 and 10 seconds; the panel shows the selected wait. A longer wait
leaves room for a reply on the same channel. Changing it keeps audio playing
and applies to the current quiet interval. Pausing, reconnecting or changing
gain starts a fresh wait when reception resumes; time without samples does
not count as a quiet channel. The wait counts consecutive closed-squelch audio
samples after the squelch estimator's 20 ms settling interval, so a slow read
or busy CPU cannot consume the reply wait. The setting lasts until hog exits.

`n` locks the parked channel out until the panel closes; `N` moves on without
locking it out, and `r` clears all lockouts.
`s` or any manual tuning stops scanning on the current channel. The panel shows
the sweep position, lockout count, detected carriers with their level and age,
and the hold countdown. Wider panels label the carrier, level, age and channel
state in a table. Click a hit row or press its displayed `1`–`8` key to tune it;
`Tab` pages through hits on a small terminal, and `?` opens paged help.
`>` marks the tuned channel and `x` marks
a lockout; manual recall can still tune a locked-out channel. The last eight
hits survive stopping and restarting the scan until the listening panel closes.
An audio-output failure leaves scanning available. Parked hits wait for `N`
or `n` to move on; unheard audio cannot count as silence. Close and reopen the
listening panel with `L` to retry playback after fixing the audio output.
A hit is a signal/noise and modulation estimate from one short capture: it does
not identify the station or distinguish speech from modulated interference or
data. A transmission shorter than a pass, or sampled during a pause in speech,
can be missed. Use `n` to lock out interference that still passes the detector.
The scan needs a squelch above 0 dB; raise it with `.` if local noise keeps
stopping it. Lowering squelch to 0 dB stops the scan and monitors the current
channel.

#### Airband speech follow

Press `L` in the aircraft view, then **`v` to scan for probable speech** across
the full airband. This mode adds WebRTC voice activity detection after the RF
and AM-modulation checks. It checks candidates in signal-strength order and
plays the first one that passes the speech check. To bound processing time,
each window visit tests at most eight candidates. With more than eight, the
starting point rotates on later visits so weaker channels also get checked;
the selected channel is then not necessarily the strongest in that window.
The panel marks this mode `SPEECH`. Press `v` again to stop, or `s` to switch to the
existing activity scan; `v` switches back. Manual tuning also stops either
scan. The usual `n` lockout, `N` next, `r` clear and `d` reply-wait controls
apply to both modes. Recent hits survive stopping and restarting the same
scan mode; switching between activity and speech clears the displayed hits.
Lockouts remain until cleared or the listening panel closes.

Speech follow uses [`webrtcvad-wheels`](https://github.com/daanzu/py-webrtcvad-wheels),
included in the [packaged extras](#optional-python-dependencies) and the
[checkout environment](#python-environment-for-the-application-menu).
Run `spectrumhog --radio aiov2 --mode ADSB` or start the checkout with
`.venv/bin/python -m hog --radio aiov2 --mode ADSB`. If WebRTC VAD is
missing, `v` reports the problem. Listening and `s` activity scans still
work. No speech is uploaded or transcribed.

Each speech-scan window captures 100 ms instead of the activity scan's 41 ms.
The detector uses WebRTC mode 1 and requires two positive 20 ms frames among
the latest three. A narrow-tone check also rejects frames whose speech-band
power is concentrated around a single tone; nearly tonal voice can be rejected
too. A selected channel plays its captured audio first, then
continues from the same receiver frequency with digital channel selection.
This avoids discarding the detection window and retuning before playback.
Startup filter settling still affects the first samples; buffered audio can
only recover what the tuner actually received.

The scan stays on the selected channel until it has heard three seconds
without confirmed speech by default. `d` changes this wait to 1, 3, 5 or
10 seconds. The wait counts received audio samples, so a pause or slow read
cannot consume it. Speech confirmation helps reject some interference, but
it can reject weak calls or accept tones and noise. It does not identify a
pilot, controller, aircraft or station, and ADS-B does not supply the voice
channel to follow.

Ten windows require at least one second of samples per pass, plus receiver
settling and processing. Calls outside the current window, overlapping calls,
and calls on other frequencies while this scan holds can still be missed.
The single tuner also pauses aircraft decoding throughout airband listening.

While listening, the squelch compares the tuned channel with noise references
40 and 70 kHz to either side and uses the quietest reference. This leaves a
usable floor when nearby transmissions occupy both 40 kHz references.
Interference on all four references can still hold the squelch closed.
The gate also checks AM modulation in the 300 Hz to 3 kHz speech band above
the estimated noise, so a silent carrier cannot keep a parked scan open
indefinitely. Its hold bridges short pauses between syllables. These checks
estimate signal and modulation, not speech intelligibility. `,` lowers the RF
threshold; 0 dB bypasses both checks and monitors continuously.
The audio gate follows the speech filter's 5 ms delay, keeping the noise
just before a transmission out of its opening syllable. A further 5 ms audio
buffer compensates for the modulation detector's filter delay, preserving
quiet syllables that start while the carrier is already on. AM level tracking
also reduces clipping as a carrier arrives. The activity scan's reply wait
uses the modulation detector state before these output delays. Speech follow
instead counts silence from VAD decisions on the demodulated audio.

```
spectrumhog --radio aiov2 --mode ADSB --airband 121.5 --squelch 8
```

[Back to the procedure index](#find-a-procedure)

### Aircraft map and rewind

[Find a contact](#find-and-watch-aircraft) · [Military flags](#military-aircraft) · [Alerts](#alerts-altitude-colours-and-session-statistics) · [Set receiver position](#receiver-position-and-aircraft-details) · [Log sightings](#sighting-log)

[![Six sample aircraft at 50 NM range, with SAMPLE0 selected in yellow and an emergency on SAMPLE3 in red](warhog-map.png)](warhog-map.png?raw=true)

**What just went over the house?** Match the yellow arrow to `SAMPLE0`
in the list. The `~` marks an estimate. Here `EST 2.4s` means the map
has projected the aircraft 2.4 seconds beyond its last reported position.
`OBS RNG NM 25.4` gives the range to the last reported position. Check the age
before you tell the neighbours where it is. We once spent a very
pleasant minute waving at the past.

All six aircraft and the red emergency on `SAMPLE3` are test data.
The rivers, borders and towns come from the [offline map](#aircraft-basemap-data).
`MANUAL RX` means we supplied the [receiver coordinates](#receiver-position-and-aircraft-details).

With a fresh GPS fix, aircraft mode opens a north-up **aircraft map** in
the terminal's colour theme. A local `gpsd` service supplies the receiver
location; hog connects to `127.0.0.1:2947` by default. Configure gpsd for the
board's GPS device and confirm a 2D or 3D fix with `cgps -s` before using the
map. Debian supplies these programs in `gpsd` and `gpsd-clients`. Hog does
not start gpsd, configure its serial device, or switch GPS power on.
`--gpsd HOST:PORT` selects another service (`--gpsd '[::1]:2947'` for IPv6),
and `--no-gps` disables the watcher. These options require the AIO receiver.
A lost or stale fix is shown explicitly; no receiver position is invented.

For short 1090 MHz visits, hog gives readsb a GPS or manual receiver
reference rounded to 0.1° in the local process arguments. It tells readsb
to omit that location from its JSON output. If GPS locks after decoding
starts, hog restarts readsb once with the reference and keeps the dwell
clock running. The map uses the full receiver fix.

Press `m` to switch between map and list. The chart starts at 50 NM and
widens up to 200 NM if the first positioned contacts are farther away.
Press `-`/`+` to pick a range from 5 to 200 NM. Your choice sticks for the
session. Press `w` to toggle labels.
Up/Down selects aircraft, Enter opens telemetry, and clicking an aircraft
or its caption selects it. Solid triangle arrows point along the exact
on-screen direction of the reported ground track; captions show callsign (or
address), altitude, ground speed and true track where space permits. Unknown
track uses a generic plane symbol and `TRK --`. This view shows received
broadcasts; an arrow or callsign does not establish aircraft type or
military affiliation. [MIL](#military-aircraft) comes from a database.
A scale bar and the `RX` marker anchor the map. Only
the selected aircraft shows its observed trail, including visible parts of
the path after it moves offscreen or loses its latest position. Fresh reports
at unchanged coordinates preserve continuity. Millisecond rounding of a
cached position's age does not split the trail or renew that position;
missing or expired positions and tracks omitted from a recorded snapshot
break the trail. Every recorded
turn is kept when drawing the trail. On a terminal with
sixel graphics (foot, WezTerm, xterm, recent VTE), map lines and trails use
solid, anti-aliased pixel strokes, with landmark dots drawn over them.
Each arrow is a small anti-aliased image turned to its exact track and
floated over the map, so
every heading shows the same shape with the geography visible around it;
the terminal is asked at start-up and `SPECTRUMHOG_SIXEL=0` or `=1` in the
environment overrides its answer (overlays also need the terminal to report
its cell size in pixels, which multiplexers may not). Elsewhere map lines,
trails and landmarks use a 2-by-2 grid of solid quadrant blocks, and arrows
are filled on a finer 2-by-3 sextant grid within their cells; that terminal
must draw Unicode 13
sextants (foot, kitty, WezTerm and recent VTE do so without font support).
Labels remain ordinary terminal text.

Live positions use short dead reckoning when ground speed, ground track,
and recent position/message ages are available: at most 15 seconds after the
reported position, with an aircraft message no more than five seconds old. `~` marks
an estimated plane and caption; the selected plane also shows `EST` and the
projection duration. The marker remains marked with labels hidden. This is
a constant-ground-velocity estimate; the decoder supplies no individual
velocity timestamps. Ground reports, missing motion data, pause, stale or
disconnected reception, and replay use the observed position. When an
estimate expires, the marker returns to the observation. Range, details and
recorded trails always use observations. Aircraft without a fresh position
remain available in the list.

The map includes an offline vector basemap with major cities, airports,
coasts, rivers, lakes and country boundaries from
[Natural Earth](https://www.naturalearthdata.com/). Coastlines stand out from
inland detail, and zooming in reveals lower-ranked city labels. Country
boundaries follow the bundled source representation; they are not airspace
limits. Its simplified landmarks provide orientation, not a navigation chart
or current airport information. No map tiles, online map account or network
download is needed at runtime.

Rewind uses up to **five minutes of this session's received telemetry**.
Press `[`/`]` to move back/forward 10 seconds, `{`/`}` for 60 seconds, or
click the timeline. Press `\` to return to live. Reception continues while
reviewing history; Space still pauses radio acquisition. History is bounded
in memory to 256 aircraft per sample and is lost when hog exits. The live list
keeps all received aircraft. Rewind uses recorded observations,
without interpolating aircraft across missing data, and cannot show time
before recording began. Positions and ages are evaluated at the selected
time, including its receiver reference. Telemetry panels show `REPLAY` in
their title while reviewing history.

Press `s` to cycle sorting by address, most recent message, highest reported
altitude, nearest range (when a receiver location is available), and strongest
signal. Press `f` to cycle through all, positioned, airborne and ground.
When the [watchlist](#find-and-watch-aircraft) has entries, watched comes next.
With a database, [military](#military-aircraft) is the last filter before all.
Airborne requires a numeric altitude, and ground requires the decoder's
explicit ground indication. The altitude column uses barometric altitude
when available. VDL2 can supply an XID altitude, and Glider, P3I and UAT
can supply geometric altitude. Missing status stays unknown. The
altitude sort places ground reports below every reported altitude, and missing
sort values appear last. Selection follows the aircraft address across updates
and sorting; an open detail panel keeps following that address even if the
aircraft leaves the current filter. PgUp/PgDn and Home/End navigate longer lists.
On a wide map, paging follows the number of visible sidebar rows, the final
page stays filled, and the sidebar shows the selected aircraft's row number
and the total. Empty maps distinguish reception gaps, paused or unavailable
telemetry, and filters with no matches, just as the list does.
The footer shows the current sort and filter, and a filtered count shows
matching aircraft / all recent aircraft.

#### Find and watch aircraft

We sorted by most recent and the bloody thing moved again. Press **`F`**
in the list or map. Type part of a callsign, address, registration, type
code or squawk. Try `RYR`, then narrow it to `RYR 7000` to require both
pieces. Case doesn't matter. You can paste one line of up to 24 ASCII
characters. Backspace erases one character and Ctrl-U clears the line.
F1 opens help. The letters `q`, `h` and the mode digits stay in the search.

Search covers all recent reports at the time you're viewing, including
those outside the current filter and map range. In rewind it uses that
recorded frame. Use Up/Down, Page Up/Down or a click to pick a row.
Enter selects that address in the list or map and switches the filter to
all if needed. Map range stays put. Esc cancels the jump.

**Find a contact that has left the list**

Press **`H`** to search up to five minutes of [recorded frames](#aircraft-map-and-rewind).
If you've already typed a query in `F`, press Right to search history
with the same words. Left goes back to searching the displayed frame.
Tab limits history to watched contacts with a matching recording.

[![History search for early showing an ACARS report and a VDL2 report](warhog-history.png)](warhog-history.png?raw=true)

**Read the two clocks.** On the highlighted row, `-1:15` means the
receiver saved the frame 75 seconds ago. The `1.0` under `AGE s` tells
you the `EARLY2` report was one second old **when the frame was saved**.
Enter opens that ACARS frame at 130.025 MHz. The live tuner stays at
1090 MHz.

Each contact appears once per source, at the latest frame matching all
your terms. For example, an old callsign can still find the frame where
it appeared. The two ACARS presets appear separately. On narrower
screens `ACARS-LOW` shortens to `AC-LOW` and the age column may disappear.

Replay uses the receiver position saved with the frame. An alert marked
`LIVE` comes from the live tuner. Press `\` to return to live reports.
Esc from search leaves your original view in place. History keeps rolling
while you search and clears on exit.

When the decoder supplies no identity metadata, the interactive AIO
session can look up an ICAO address in an existing
[tar1090-db](https://github.com/wiedehopf/tar1090-db) installation at
`/usr/local/share/tar1090/git-db/db`. Look for **DB** beside the search
result and **(local DB)** in telemetry. These labels can be out of date.
Even in rewind they come from the local database available this session.
Hog doesn't download it or send addresses anywhere for lookup. A missing
entry leaves those fields blank or marked `--`.

Press **`*`** on a row, a selected plane or inside telemetry to watch its
address. Press it again to remove it. A star marks the address in the
list, map captions and sidebar, and telemetry. The **`f` watched filter**
shows only recent reports from saved addresses. Other aircraft still
count towards statistics, alerts and the optional sighting log.

Press **`F` then Tab** to review saved addresses, even on a quiet receiver.
Tab switches back to all reports. To add an address ahead of time,
type it in full on the watchlist and press `*`. For example, enter
`4CA1B2`. Keep a leading `~` for a non-ICAO address. For an ACARS
registration, include the leading `@`, as in `@SP-XYZ`.
`No recent report` means there's nothing to select on the map or list
at this time. You can still remove the entry. The watch follows the
address across callsign changes. A matching address alone can't establish
identity.

The `l` event log records **`LIVE WATCH`** once per watched arrival,
including the first batch after startup. It uses the same reception-gap
rules as the [aircraft cues](#aircraft-and-airband). Muting the cues leaves
the log running. A brief notice appears when the screen has no other
notice to show. Broadcast alerts take priority. While you rewind, new
live arrivals go to the log quietly. Scrolling through old reports never
triggers one.

The interactive AIO session saves up to 1,024 addresses in
`~/.config/spectrumhog/aircraft-watch.json` (or under an absolute
`$XDG_CONFIG_HOME`). The file contains just the address list. Changes
take effect on each successful `*` and survive a restart. If another
session is saving at the same time, a busy notice asks you to retry.
If the list changed on disk, restart hog to load it before editing
again. Headless runs and the offline audit leave the file alone.

#### Military aircraft

Press **`7`** and look for **MIL** in the list or beside a map label.
Press **`f`** until the filter reads **military** to see just those
reports. One more `f` returns to all. Try **`F`** and type `mil` for the
displayed frame, or **`H`** and `mil` for the last five minutes.
`mil` and `military` as whole search terms require the flag. You can add
another term, such as `mil 7000`, to narrow the results.

Enter on the aircraft shows **Military flag** and its source. The
interactive AIO session checks the ICAO address against the
[local tar1090 database](#find-and-watch-aircraft) even if the decoder
already supplied a registration. If the decoder supplies
[`dbFlags`](https://github.com/wiedehopf/readsb/blob/dev/README-json.md),
that value takes precedence, including zero. Without either source the
filter is skipped. Registration-only ACARS and `~` addresses stay unmarked.

The receiver still needs an ordinary report it can decode. A database can
be incomplete or stale. We gave a test flight the callsign `MIL123` and
the bloody thing still needed a database entry. A blank leaves affiliation
unknown. The flag changes no alerts, callouts or sighting records.

#### Alerts, altitude colours and session statistics

Squawk **7500**, **7600** and **7700**, a broadcast emergency or priority
status (`general`, `lifeguard`, `minfuel`, `nordo`, `unlawful`, `downed`; the
`reserved` value is undefined and ignored) and the **IDENT** pulse are
highlighted as received: emergencies in red and IDENT in pink, in the list,
the map sidebar, the map marker and a note beside the aircraft count. The map
caption gains a `!` prefix. Each episode is written once to the `l` log and
shown as a toast, emergencies first; a contact that leaves the list and
returns with the same code is reported again, while reception gaps and decoder
restarts keep the episode for the 60-second message expiry so a rebuilt list
does not repeat it. A listed contact keeps its episode until its squawk or
status (its flight status for IDENT) is seen without the alert, so a rebuilt
list that has not yet heard those replies neither repeats nor forgets it.
These are the transponder's own codes, not an assessment:
hog does not verify an emergency, and no audio cue is attached. Paused, stale
or unavailable telemetry shows no alert colours.

Press **`A`** to colour aircraft by reported altitude band. Ground reports
appear in grey. Airborne colours start at orange below 5,000 ft, then lime
below 10,000, cyan below 20,000, blue below 30,000, purple below 40,000
and magenta above. The map shows the swatches beside the range caption
or on its legend row when that is full. The list and sidebar use the
same colours. The selected aircraft stays yellow and
alerts keep their colours. Altitude captions and narrow list layouts add `↑`
or `↓` for a reported climb or descent of at least 128 ft/min with a numeric
altitude; wider layouts show the rate itself.

Press **`S`** for **session statistics**: time observed, with and without
reception; aircraft seen and how many had a position; the peak number at once;
total decoded messages (summed across decoder restarts) and the peak message
rate; the farthest report with its bearing, address and altitude; a histogram
of each aircraft's highest reported altitude; the farthest report in every
30-degree bearing sector; and the latest alerts. `x` in the panel resets the
figures, which otherwise cover the run from its first live report; messages
then count from the reset. Only live
reports count: replay, sorting, filters and the map range do not change them,
and time in other modes counts as a gap. Ranges need a receiver position and
are relative to the position at the time of each report.

On the map, **`o`** draws the **coverage outline**: the farthest report in each
10-degree sector, joined between adjacent sectors and dotted where a sector
stands alone. It is observed data for judging antenna placement, not a range
prediction; sectors without reports stay open, and `x` in the statistics panel
clears it with the rest of the session. Each report is drawn where it was
heard, so a receiver that has moved since does not drag the outline along.

#### Receiver position and aircraft details

For a fixed receiver without GPS, supply its latitude and longitude in
decimal degrees to enable the map, range and bearing. Manual coordinates
take precedence over GPS. Replace the example coordinates near Kraków
with your own.

```sh
spectrumhog --radio aiov2 --mode ADSB --receiver-lat 50.06 --receiver-lon 19.94
```

Both coordinates are required; zero and negative coordinates are valid.
They can also be set when starting another AIO v2 mode, then used on pressing
`7`. The table shows range in nautical miles (`RNG NM`) and initial true bearing
in degrees (`BRG deg`) when space permits. Enter always exposes these fields
and the configured receiver reference. These are calculated from the last
unexpired position using a spherical ground-distance approximation; altitude
is not part of the distance. Without a fresh position, range and bearing show
`--`. Receiver coordinates are used locally for this display.

The list and detail panel show the received ICAO address or other broadcast
identifier, callsign, barometric and geometric altitude in feet, latitude and
longitude, ground speed in knots, track in degrees, vertical rate in ft/min,
squawk, emergency status, message count and signal level when available.
The detail panel also shows registration, aircraft type and description from
the decoder or the [local database](#find-and-watch-aircraft), plus MLAT/TIS-B
field provenance for values still present. Neither source verifies identity.
Documented codes are explained beside their values: emergency squawks and the
VFR conspicuity codes, readsb's source types, the DO-260B emitter categories
(for example `A3 (large, 75,000 to 300,000 lb)`), emergency states and the
ADS-B version. Undocumented codes stay bare. With a receiver position and a
reported altitude, the panel adds a derived **look direction**: the true
bearing and the elevation above the horizon, with the **slant range**. They
assume a spherical Earth and a receiver at sea level. They use geometric
altitude when available, then the altitude shown in the list. Ground reports
count as sea level. Earth curvature is included, so a 35,000 ft aircraft
reaches the horizon near 200 NM. They help point binoculars; they are not a
measurement of where the aircraft is.
The list adds ground speed and track as soon as both columns fit, before the
wider vertical-rate and squawk layout. The vertical rate uses barometric
climb when present and geometric climb otherwise. With a receiver reference,
range and bearing take priority. Motion columns appear when space permits.
Signal level is relative dBFS, not calibrated dBm. `--` means unavailable;
a detected transponder need not provide a position or a callsign. The
[retention window](#offline-aircraft-sources) depends on the scan setting.
Message and position ages are shown separately. Field meanings follow
[readsb's telemetry format](https://github.com/wiedehopf/readsb/blob/dev/README-json.md).

Wide terminals also show the number of aircraft with an unexpired position
and the recent decoded message rate. `msg/s` uses changes in the decoder's
message counter over up to five seconds, independent of display refresh rate.
The rate starts at `--` until two fresh decoder updates arrive and resets on
pause, lost telemetry, or decoder restart. A fresh measurement window with no
new messages shows `0.0`. Decoder age is shown separately from each aircraft's
message age; telemetry older than five seconds is marked `STALE` even while old
rows remain visible. Press `7` to retry a stopped decoder.

#### Sighting log

`--aircraft-log FILE` appends one JSON line per aircraft sighting, written
when the aircraft leaves the live list and for every open sighting when hog
exits. Choose a writable file and press `S` in aircraft mode to see how
many sightings are open and how many have been written.

```sh
spectrumhog --radio aiov2 --mode ADSB --aircraft-log ~/sightings.jsonl
```

This synthetic example wraps for readability. Each record on disk
occupies one line.

```json
{"hex":"ABC123","flight":"SAMPLE0","flights":["SAMPLE0"],"first_seen":"2026-11-02T21:04:11Z",
 "last_seen":"2026-11-02T21:19:48Z","duration_s":937.0,"messages":812,"max_alt_baro_ft":37000,
 "min_alt_baro_ft":35975,"ground":false,"max_gs_kt":463,"positioned":true,"min_range_nm":18.4,
 "max_range_nm":96.2,"squawks":["1000"],"emergency":[],
 "registration":null,"type":null,"description":null}
```

Times are the system clock in UTC; `first_seen` and `last_seen` subtract the
decoder's message age. Values are the extremes of what was received, with up
to eight callsigns and squawks in order of appearance, and `messages` is the
decoder's highest per-aircraft count. Range needs a receiver position. A
reception gap or decoder restart neither closes nor extends a sighting: the
aircraft has 60 seconds, its message expiry, to be heard again before the
record is written, so an aircraft heard before and after airband listening is
one record. The file is opened before the receiver, so an unwritable path is
reported at startup; a write failure later disables the log, reports it in
the `S` panel and leaves reception running. Nothing is interpolated or
looked up.

[Install or retry a decoder](#install-aircraft-decoders) · [Review past reports](#find-and-watch-aircraft)

### Local channel notes

For Kraków, the [LPR Małopolska guide dated 9 December 2025](https://bip.lpr.com.pl/download/456%2Cfaq%2C04e848d3949a51d174b9affd6186f03b)
documents these analog channels:

| Frequency | Mode | Assignment |
| --- | --- | --- |
| 169.000 MHz | NFM | LPR channel 39 |
| 149.900 MHz | NFM | LPR ground coordination, U02 |

```
spectrumhog --radio aiov2 --mode NFM --frequency 169.000 --squelch 8
```

Documented channel assignments do not establish current traffic or reception
at the antenna.

### Receiver limits and dependencies

The [manufacturer specifies 0.1–1740 MHz reception](https://hackergadgets.com/products/uconsole-aio-v2),
with HF direct sampling below 28.8 MHz. The backend selects the Q input for
that HF path and restores the tuner above it. Live sample rates are 2.4,
2.048 and 1.024 MS/s (`r` cycles them); panoramas use 2.4 MS/s and retain the
middle 1 MHz of each step. FFT size, averaging, peak hold, waterfall, signal
list and SigMF capture work with this receiver. `g`/`G` selects the tuner's
reported gain settings, shown in dB; `a` enables tuner AGC. Tuner gain has no
effect in the HF direct-sampling path. Displayed signal levels remain relative,
not calibrated dBm. Saved samples are signed 8-bit
I/Q in standard orientation.

BLE decoding, analog VTX video, the C5 continuous engine, and its
temperature/LED controls require the C5. Wi-Fi surveys use the AC1200
companion. `b` steps the R820T/R860 IF filter. Live spectrum offers
automatic (follows the sample rate), 350 kHz, 700 kHz, 1.2 MHz, 1.7 MHz and
2.43 MHz. Those are the driver's nominal steps, not calibrated widths. FM,
AM, NFM, USB, LSB and CW offer automatic and the steps from 1.2 MHz up: the
LO sits 250 kHz off the channel, and a narrower filter would put the station
on the skirt. USB and LSB pass 300-2700 Hz on one side of the dial frequency.
CW hears that carrier as a 700 Hz tone in a 500 Hz filter. Those three tune
from 0.35 MHz, so the listening offset stays inside 0.1-1740 MHz, and they
skip 28.8 up to 29.05 MHz so that offset does not cross the direct-sampling
switch. The switch follows the dial. AM and NFM stay at 29.05-1740 MHz.
A narrower choice is kept for the live spectrum. Panorama tiles, aircraft
decoding and the airband scan stay on the sample-rate filter. HF direct
sampling bypasses the tuner filter and restores the selection above 28.8 MHz.
This is not the C5's megahertz channel presets. The Blog driver maps offset
tuning to the bias tee on this tuner, and hog does not call it.
The receiver backend uses the RTL-SDR receiver and can read a gpsd fix for
the aircraft map and for WAV and SigMF captures. It does not start gpsd,
control LoRa, GPS power or the RTC, and does not enable the SDR bias tee.
WAV filenames stay in host local time. SigMF `core:datetime` stays host UTC.
Both files name that clock. A fresh fix is `core:geolocation` on the SigMF
capture and an INFO comment on the WAV; without a fix the files say the
position is unavailable. `o` on this receiver is the fraction of bins at or
above the noise floor + 8 dB over eight seconds, still in uncalibrated dBFS.

Hog loads `librtlsdr0` when detecting or selecting an RTL-SDR.
If the board uses the manufacturer's `aiov2_ctl`, check its power state
and use `aiov2_ctl SDR on` to power the receiver for the session.
See the [AIO setup guide](https://hackergadgets.com/pages/hackergadgets-uconsole-rtl-sdr-lora-gps-rtc-usb-hub-all-in-one-extension-board-setup-guide).

If opening it reports busy, close SDR++, `readsb`, or another program using
the RTL-SDR before retrying.

### Hardware validation

Verified on the installed AIO v2 on 2026-10-28: all five panorama presets,
all three sample rates, fractional tuning, HF/tuner transitions, gain
restoration after reconnect, and 16,384-sample SigMF capture. The FM sweep
took about 1.3 seconds on this CM5. These checks verify acquisition and
controls; they do not calibrate RF levels or receiver sensitivity.

Checked on the installed AIO v2 on 2026-10-29: device listing, serial selection,
-2/+2/0 ppm application and readback, reopening with the same settings,
HF/tuner transitions, and correction recorded in SigMF descriptions. These
checks verify driver settings and acquisition, not RF frequency accuracy.

FM audio checked on the installed AIO v2 on 2026-10-29: automatic seek from
98.2 to 99.4 MHz and back, audible broadcast reception confirmed by the
operator, and real-time mono playback through the default ALSA output.
Pause/resume, I/Q capture during listening, gain changes, and returning to
the saved live-spectrum sample rate passed. This checks those received
signals and controls; it does not establish sensitivity across the band.

AM/NFM checked on the installed AIO v2 on 2026-10-29: continuous reception
and default ALSA playback at 169.000 MHz NFM and 121.500 MHz AM completed
without reported stream or audio errors. Synthetic tests verify tone recovery,
adjacent-channel rejection, squelch and continuity across I/Q reads. These
checks do not confirm intelligible live speech or identify a transmitting service.

Aircraft reception checked on the installed AIO v2 on 2026-10-29: a
20-second 1090 MHz run decoded 47 messages from three aircraft, with altitude,
ground speed, track and vertical rate received. I/Q acquisition sustained
about 4.8 MB/s without reported errors. A separate 55-second run passed
pause/resume, manual gain changes, a 16,384-sample capture at 1090 MHz and
2.4 MS/s, switching to live spectrum and back, and clean shutdown. That
control run decoded no aircraft. These checks do not establish receiver
sensitivity or validate position accuracy.

Airband listening from aircraft mode checked on the installed AIO v2 on
2026-11-01: a 32-second headless UI run received aircraft before and after
AM listening, sustaining about 4.8 MB/s while streaming. Default ALSA playback
stayed unmuted at 50% application volume. The run passed `L` listening,
continuous monitoring, manual gain and AGC, pause/resume, scan next and
lockout, numbered hit recall, entry of 121.508333 MHz and Esc back to readsb,
without reported stream, decoder or audio errors. Panel readouts were also
checked at 40x12 and 80x24. Synthetic AM bursts verify reduced onset noise
and clipping; intelligible live pilot/controller speech was not established.

The airband scan was checked on 2026-10-31: a full ten-window pass took
1.13 seconds, and with an
8 dB squelch the receiver reported steady carriers at 120.000, 125.000,
122.875, 132.475 and 133.675 MHz on every pass at both automatic and 20 dB
gain. These are local spurs, which is what the `n` lock-out is for. In a
48-second headless run the scan parked on each of the first four within half
a second of `s` or of the previous `n`, then swept freely at about one pass
per second; a marginal hit at 133.625 MHz that the squelch did not confirm
released after the three-second hold, and `s` and Esc returned to listening
and to a restarted decoder without errors. No voice was heard during the check.

A full checkup on 2026-11-06 repeated the host suites, device listing, the
bounded live view, the RF, RDS and carrier probes (including HF direct
sampling at 7.1 MHz and a 2 ppm correction) and headless UI runs of the live
spectrum controls, FM seek, RDS and recording, aircraft mode with airband
listening, scanning and lockout, and analog voice. Everything took effect
without reported errors; a panorama needs about 2.5 seconds of sweeps before
carriers are labelled.

The first hardware check returned repeating data with a constant Q channel
in both hog and the installed `rtl_sdr` utility. Cycling the SDR rail with
`aiov2_ctl SDR off`, then `aiov2_ctl SDR on`, restored changing I/Q samples.
If that symptom recurs, close SDR clients before cycling the SDR rail.

[Back to the procedure index](#find-a-procedure)

## Meshtastic messages and LoRa settings

“Did you get my message?” is a popular second message. Before you send
a third, check the receipt on the first. Even a direct acknowledgement
comes from the radio. The bloke holding it can still be in the bath.

F6 opens the Meshtastic inbox over any receiver. On the AIO v2, fit the
LoRa antenna, turn on the LoRa rail and run `meshtasticd` with the
vendor's SX1262 configuration. The daemon owns the SPI radio. Hog connects
to its TCP client API at `127.0.0.1:4403`. The RTL-SDR can keep sweeping
or playing audio throughout. [AIO board setup](https://hackergadgets.com/pages/hackergadgets-uconsole-rtl-sdr-lora-gps-rtc-usb-hub-all-in-one-extension-board-setup-guide)

Install the [packaged client dependencies](#optional-python-dependencies)
or use the [checkout environment](#python-environment-for-the-application-menu).
Launch directly with `spectrumhog --mesh` or, from the checkout,
`.venv/bin/python -m hog --mesh`.

For a different TCP node, add `--mesh-endpoint HOST:PORT`. Press **c**
to connect. **Tab** switches between the inbox and link details, where
you can check the TCP endpoint, node ID, enabled channels, region, modem
preset and transmit switch. If the connection fails, check the LoRa rail,
the daemon and the endpoint, then press **c** again.

- Press **n** for the radio's node directory. It loads stored names and
  readings at connect and adds senders as packets arrive. **Local** is
  the connected radio. **Online** means heard within the last two hours,
  **Offline** means the last packet is older and **Unknown** means the radio
  supplied no usable time. **Link down** means hog has lost its view of the mesh.
  A quiet node can still be listening. [Meshtastic node database](https://github.com/meshtastic/firmware/blob/develop/src/mesh/NodeDB.cpp)
- Select a node and press **Enter** for its ID, last-heard time, position,
  signal, hops and reported telemetry. Device, environment, air quality,
  power, local statistics, health, host and traffic-management reports
  appear as they arrive. A reading's age uses the receiving radio's clock.
  Stored readings use the node record's last-heard time. **Sensor time**
  shows the source timestamp when the report includes one.
  In a peer's details, **t** opens the report list.
  Choose a type and press **Enter** to request it. The peer needs the
  corresponding firmware feature or sensor to answer. **m** starts a DM
  to the selected node, even if all you knew was its short name. Under
  **Identity**, **Public key  Present** means the node record contains a key.
  Meshtastic advertises its name and public key in NodeInfo packets. Each
  radio uses the peer's public key and its own private key for encrypted DMs.
  [Meshtastic encryption](https://meshtastic.org/docs/overview/encryption/)
- The inbox follows the newest message. Use **Up/Down**, **PgUp/PgDn** or
  click a row to browse. Your selection stays put as packets arrive. **Home**
  shows the latest arrivals. **Enter** opens the full text with its timestamp and address.
  **Esc** returns to the same row.
- In the message reader, **m** starts a reply to the original channel or
  direct-message peer. Check the recipient at the top of the draft. After
  reconnecting, channel replies are available when the same node reports
  the same channel number and name.
- From the inbox, **m** opens a message addressed to channel `#0` when it is enabled.
  **Tab** opens the recipient field and lists the node's active channels.
  If `#0` is disabled, you start in this field with a blank address.
  **Ctrl-U** clears the field. Type a channel such as `#1` or a node ID
  such as `!1234abcd`, then press **Enter** to accept it.
- Use **Left/Right** to move the cursor in either field. Type or paste
  at the cursor. **Backspace** erases to its left and **Delete** erases
  to its right. **Tab** remembers your place in each field. Use **Up/Down**
  to scroll a long draft or channel list. **F1** opens help and **Esc**
  brings you back to the draft. The counter shows UTF-8 bytes. In the text
  field, **Enter** sends the message and **Esc** discards it.
- Incoming messages show the sender and channel or DM. **Queued** records
  an outgoing submission. **Relayed** means the local radio reported a mesh
  acknowledgment. **Delivered** on a DM means the addressed node acknowledged
  the packet. A channel broadcast has no receipt from every listener.
  **Failed** carries the routing error in the reader. For
  `PKI_UNKNOWN_PUBKEY`, the peer needs your public node information before
  it can decrypt the DM. **Unconfirmed** means the link closed or two minutes
  passed without a receipt. A late receipt can still update the status
  until you disconnect. Hog tracks your last 100 outgoing messages, even
  if incoming traffic pushes the DM you're reading out of the inbox.
  [Meshtastic routing](https://meshtastic.org/docs/overview/mesh-algo/)
- **r** opens the radio settings. Use **Up/Down** to choose region, modem
  preset, hop limit, transmit switch or TX power. Use **Left/Right** to
  change the value. Automatic power lets the node select its output.
  Choose the region for your location and a modem preset shared by your
  mesh. A star marks each edit. **Esc** discards edits. **Enter** submits
  them in one write to the connected node. The node may restart. Press
  **c** to reconnect. Hog compares the readback with the settings you
  requested. Open the link details with **Tab** to read all differences
  and see which nodes still need a readback. On our simulated
  `meshtasticd` 2.7.26 node, the first region write enabled transmit even when we
  requested Off. Check the transmit switch after initial setup.
  [Meshtastic LoRa settings](https://meshtastic.org/docs/configuration/radio/lora/)
- **Esc** from the inbox returns to the receiver. The link keeps listening
  and F6 shows the latest 100 entries, newest first. **d** disconnects.
  Exiting hog closes the client and clears the in-memory history.

To repeat the software check, run
`.venv/bin/python -m unittest discover -s tests -p test_mesh.py` in the checkout.
It exercises the F6 controls and a local TCP peer using real Meshtastic frames.
It also checks that texts received during the connection handshake appear in
the inbox before later arrivals.
For an over-the-air check, select a second radio in the directory, send it a
DM and check for **Delivered**. Reply from that radio and open the incoming
DM on the uConsole.

[Back to the procedure index](#find-a-procedure)

## AIO v2 desktop power controls

The optional Waybar button opens global module power controls independently of
the terminal UI. It matches the uConsole's neutral dark panel and shows how many
modules are powered on. Click **AIO** to switch SDR, GPS, LoRa or internal USB.
**Save energy** remembers the current radio settings and turns off SDR,
GPS and LoRa. **Restore radios** brings those settings back even after
the menu closes. **Unmount attached drives before turning USB off.**

Install into your existing Waybar configuration from the checkout.

```sh
/usr/bin/python3 tools/install_aiov2_taskbar.py
```

This needs GTK 3/Python GObject, `pinctrl` access and the installed
[manufacturer's `aiov2_ctl`](https://github.com/hackergadgets/aiov2_ctl) at
`/usr/local/bin/aiov2_ctl`. The installer copies a standalone application into
`~/.local/share/aiov2-power`, creates the `~/.local/bin/aiov2-power` launcher and
an **AIO v2 Power** application shortcut, then reloads `waybar.service`.
Existing files are backed up under `~/.local/state/aiov2-power/backups`.
Rerunning the installer updates the installed copy. Use `--no-reload` when the
panel is managed outside that user service. The menu uses GTK layer shell when
available and a normal GTK window otherwise.

Power readings refresh every 15 seconds in the bar, every five seconds in the
menu, and immediately after changes. Unknown readings disable the relevant
switch; each change is checked against GPIO readback. The number reports enabled
rails, not measured watts or receiver health. Save/restore keeps its recovery
snapshot until every radio has been restored successfully.

These are runtime controls: existing board boot settings still apply at restart.
LoRa follows the vendor helper's Meshtastic service policy. Restarting `gpsd`
may power GPS back on. Turning off a radio interrupts applications using it.
Opening the menu and installing the button only read the current power state.

The power backend and installer have hardware-free unit tests in the normal
test suite. Hidden GTK integration checks can also be run in a desktop session:

```
HOG_DESKTOP_TESTS=1 /usr/bin/python3 -m unittest discover -s tests -p test_aio_power_ui.py
```

## AC1200 Wi-Fi survey

[Switch radios](#switching-aio-c5-and-ac1200) · [Companion](#independent-wi-fi-companion) · [Standalone](#standalone-wi-fi-view) · [Snapshots](#ac1200-workspace)

A scan stayed beautifully quiet for three hours. We were about to
recommend the neighbourhood to a friend when we saw the timestamp.

Start with `spectrumhog --list-wifi`. On the bench the
[HackerGadgets AC1200](https://hackergadgets.com/products/ac1200-usb-c-wifi-card)
reported USB `0e8d:7961` and driver `mt7921u`. This MT7921AUN card
uses its stock Linux driver for the following jobs.

| Job | How to start | What keeps running |
| --- | --- | --- |
| Refresh a list while listening | `W` then `r` on the AIO | The [companion](#independent-wi-fi-companion) scans with `iw`. The AIO stays tuned. |
| Survey with just the card | `spectrumhog --radio ac1200` | A passive scan runs once in managed mode. Check the age or press `r` to scan again. |
| Watch frames arrive | [Dedicated monitor](#standalone-wi-fi-view) or `F3` from an AIO or C5 session | The card needs an unassociated interface. Switching to it stops the tuned stream. |

Raw I/Q requires a separate [experimental session](#ac1200-workspace).
Keep the stock driver on a machine that has locked up.

### Switching AIO, C5 and AC1200

Start on AIO v2 or C5 with the other receivers connected. Press F4 to
check which receivers joined the session. A standalone AC1200 launch
stays on the card. To switch from that session to the AIO, quit and
start `spectrumhog --radio aiov2`.

From the main view, F3 cycles registered receivers. The feature menu
also lists **Next receiver**. Each receiver remembers its mode, cursor,
gain, bandwidth, spectrum settings and pause state. The current stream
stops before the next receiver opens. Frequency entry (`f`) and band
selection can also choose a receiver with matching coverage. With AIO and
C5 connected, `f` → `5880` → Enter selects C5; `6` then opens video.
`Esc` closes video before another main-view receiver switch. With the
AC1200 attached, `F3` also reaches its live Wi-Fi and Bluetooth tables:
monitor mode lasts only while that receiver is selected, and managed mode
returns when you leave. Band key `2` walks the session's bands in turn; a
2.4, 5 or 6 GHz landing on the AC1200 narrows its hop, and the next step
can return to AIO or C5.

`--radio` selects the initial receiver. `--port` alone starts on C5;
`--radio aiov2 --port /dev/ttyACM0` starts on AIO and registers that C5
even if it is temporarily disconnected. Automatic detection uses the
Espressif USB identity, never an arbitrary serial port. If no AIO is
present, C5 takes precedence over the standalone Wi-Fi view. An automatic
launch with a C5-only frequency, band or mode starts on the detected C5.
Discovered C5 routes resolve the Espressif port again when connecting, so a
USB reconnect can change its tty name. An explicit `--port` stays fixed.
An explicit AIO `--serial` or `--device` keeps automatic startup on that AIO
while it is disconnected; an explicit `--port` or C5-only launch setting can
still start C5 with the configured AIO registered for a later switch.
`--demo` stays isolated from real receivers.

The AC1200 survey companion can run beside AIO or C5, and the same card is
also a switchable receiver behind `F3` (see
[Independent Wi-Fi companion](#independent-wi-fi-companion)). Its
experimental I/Q route is enabled only by an explicit `--radio mediatek`
session with the required driver and exact interface. That session also
registers detected AIO/C5 receivers; `--port` names a C5 explicitly. One
tuned route acquires at a time: switching from AC1200 LoRa observation to
C5 video pauses those LoRa observations and clears their old evidence.

The host Bluetooth observer can keep receiving while C5 is selected. Its
device list, dBm levels and packet count stay separate from the C5 BLE
catcher's dBFS observations. Switching back selects the corresponding list.
An AIO registered beside C5 also loads saved listening channels and prepares
aircraft map data at startup, ready for a later receiver switch.
Its receiver, listening-channel, GPS and aircraft-log options also apply when
C5 or MediaTek starts first. In those sessions, `--serial` or `--device`
registers an AIO route even while that receiver is disconnected; the other
AIO options need a detected or explicitly selected AIO. Airband frequencies
keep their precision regardless of which receiver starts first. For example:

```sh
spectrumhog --radio c5 --serial YOUR_SERIAL --ppm -2 \
  --airband 126.525 --airband-channels /path/to/channels.json --no-gps
```

Returning to an AIO audio mode retries playback if its previous audio output
failed. A restarted host Bluetooth scan discards unfinished advertisement
fragments and expired devices before accepting reports from the new scan.
During a continuous scan, an address returning after its observation expires
also starts a fresh entry, without inheriting the old identity or fragments.

The snapshot route detects **LoRa-like chirps and possible ELRS hopping**.
Stock AC1200 Wi-Fi scans cannot detect ELRS, and this adapter has no
implemented ELRS transmit path. ExpressLRS uses dedicated Semtech radio
hardware ([ExpressLRS FAQ](https://www.expresslrs.org/faq/)); a Wi-Fi
transmit function is not an ELRS transmitter. No binding or control packets
are sent by this workspace.

### Independent Wi-Fi companion

With the AC1200 connected, start `spectrumhog --radio aiov2` or
`spectrumhog --radio c5`. The card waits for a request. Press `W`
for the list, then `r` for a fresh scan. The primary receiver stays
tuned. On the C5, `5` also requests a scan from the card. To have
[the C5 scan instead](#c5-wi-fi-surveys), start it with `--no-wifi`.

| Inside the Wi-Fi list | Action |
| --- | --- |
| `r` | Request another scan with the saved scope. |
| `S` | Set band, channel and dwell. Dwell controls monitor hopping. The stock driver times its own scans. |
| `t` | Limit the scan to the selected network's channel. Press again to widen it. |
| Enter, Esc | Read the network details, then return to the list. |

Outside the list, `S` in ADS-B opens aircraft statistics and `5` on
the AIO selects NFM.

To switch from a companion scan to live monitoring, let the scan finish
and press Esc to close the network list. From the main view, press `F3`
until the AC1200 is selected. The AIO stream stops, the companion releases
the interface and the card enters monitor mode. The tables now fill with
networks and stations across 2.4, 5 and 6 GHz (`t` holds a channel,
`Tab` shows stations). Leaving that receiver, or quitting, restores
managed mode and NetworkManager state. Spectrum and video remain the snapshot
session's job. `--monitor` is only for a standalone AC1200 run that stays
in monitor mode for the whole session.

```sh
spectrumhog
spectrumhog --radio aiov2 --wifi-interface wlan1
spectrumhog --radio aiov2 --mode FM --frequency 98.0 --survey
spectrumhog --radio aiov2 --mode ADSB --survey-band 6
spectrumhog --radio aiov2 --no-wifi  # leave out the AC1200
```

Discovery runs at startup. `--wifi-interface` selects an exact companion
and receiver, and `--survey` requests a startup scan and enables the
companion even when temporarily absent; its worker retries without
restarting the AIO. Wi-Fi errors and reconnects belong to the Wi-Fi status
and leave the primary receiver running. Use `--no-wifi` to leave the card
out of the session entirely. `--band` still selects the AIO panorama;
`--survey-band` and `--survey-channel` control the companion independently.

### Standalone Wi-Fi view

```sh
sudo apt install iw iproute2
spectrumhog --list-wifi
spectrumhog --radio ac1200
spectrumhog --mode WIFI       # selects AC1200 even with AIO connected
spectrumhog --radio ac1200 --wifi-interface wlan1
spectrumhog --radio ac1200 --survey-band 5 --survey-channel 36
spectrumhog --radio ac1200 --survey-band 6
```

To open the standalone table even with other radios attached, use
`--radio ac1200` or `--mode WIFI` with automatic receiver selection.
With no explicit mode or receiver, a detected AIO or C5 takes priority.
In that case `--wifi-interface` names the companion card. A startup
`--survey` uses that card when available. To guarantee a
[C5 survey](#c5-wi-fi-surveys) use `--radio c5 --no-wifi --survey`.

Use the interface reported by `--list-wifi`; `wlan1` is the name on the
validated uConsole, not a naming guarantee. Discovery checks USB identity and
driver rather than taking the first wireless interface. On this machine,
`wlan0` is the existing network connection and `wlan1` is the AC1200.
The scanner does not change interface mode, disconnect a connection, stop
NetworkManager or alter the regulatory domain. The selected interface must
already be up and usable by its driver.

A scan needs root or `CAP_NET_ADMIN`. Hog first tries `iw` as the current user;
on a permission error it retries through `sudo -n iw`, which never asks for a
password inside the TUI. If sudo authorization is missing, establish it in the
shell with `sudo -v` before starting hog, or use your existing administrator
policy for `iw`. Hog does not install a sudo rule or grant capabilities.

The standalone AC1200 opens its Wi-Fi view and scans once. Each thing the
view can do has one key, named once in the key bar: `r` scans again with
the saved scope, `S` sets that scope (band, channel, dwell), `t` scans
only the highlighted network's channel until `t` widens it again, Enter
opens the highlighted row's details, `4` is the Bluetooth device list and
`i` the interface and scan diagnostics. `5` is the Wi-Fi view's mode key:
it comes back from Bluetooth (scanning once on the way) and orders nothing
while the table is already shown. The table is the network list, so there
is no separate list panel. The view is
a table in the same style as the aircraft list: BSSID, frequency, channel,
driver RSSI, advertised width, security, Wi-Fi generation and the station
count the network reports (marked `*`), strongest first, with level bars on
wide terminals and the width column in the spectrum views' 20/40/80/160
colours. Up/Down, Page keys, Home/End, the wheel or a click select a row;
the position in the list is shown on the rule under the column heading.
Below the rows, when the terminal is tall enough, bars count the
networks per 20 MHz channel in the selected network's band; they count decoded
advertisements, not channel power. The list shows access points received
during the last successful scan, with its age; a failed scan keeps those
observations and reports the error. It is not a continuous RF trace.

For the continuous version in a default AIO/C5 session, press `F3` until the
AC1200 is selected: the companion releases the interface, the card enters
monitor mode, and the same tables fill live. That open also starts the
card's passive Bluetooth scan, and the scan keeps running after you leave,
because an idle controller is reset by Linux after about two minutes and
the reset drops the USB device. A session that never selects the card
sends the controller nothing. Leaving the receiver restores managed mode. A standalone session that stays in monitor mode for the whole
run still uses `--radio ac1200 --monitor`. Either path hops the enabled
2.4, 5 and 6 GHz channels (80 MHz blocks where they exist, about 15 ms per
retune); `t` holds the selected channel as the control frequency inside
its block, `Tab` moves through networks, stations and handshakes (the
first row names the three and highlights the one shown), and Enter shows
each sender's two antenna-chain levels and last PHY. There is no scan key
here, because the table listens all the time. The interface must be unassociated; hog
refuses an associated one, takes NetworkManager off the card, and restores
managed mode and NetworkManager state when the monitor ends. The frame
reader stops before that restore. Nothing is transmitted. This is the stock driver's frame
capture, so stations no longer need the snapshot session; spectrum and
video still do.

The live monitor also reads what the driver measures beside the frames.
After each dwell it takes the chip's receiver-busy counter and shows the
share for the selected network's tuning (`channel 1.3 % busy`), in the
network's details and, for the busiest tunings, in the radio panel (`i`).
The counter follows real airtime, including transmissions the receiver
cannot decode, on 5 and 6 GHz; it does not run on 2.4 GHz, where nothing
is shown. The radio panel also has the chip temperature and how many
delivered frames failed their checksum. A beacon's reduced neighbor report
is listed as the 6 GHz (or other) access points it points to, the networks
a beacon carries for others (multiple BSSID) get rows of their own, and a
drone sending Remote ID in Wi-Fi NAN frames appears under `Tab` as a
station marked Remote ID. One caveat is worth keeping in mind. There is an unconfirmed report says this chip radiates a short burst when
it retunes in monitor mode, and holding a channel with `t` avoids retunes.

#### Channel activity

While the card listens, the lower part of the Wi-Fi view is its activity by
channel, laid out like a spectrum view. One bar per 20 MHz channel of the
highlighted row's band shows the frames decoded there per second of
listening, on a logarithmic scale that tops out at 1000 frames a second
(ten beacons a second from one quiet network is a third of the way up).
Under the bars a waterfall keeps one row a second, newest on top, in the
same colours as the spectrum waterfall, with ages in the left margin. The
rule above the bars names the band and, for the highlighted row's channel,
its current rate and the chip's busy share. The lit band behind the channel
numbers marks the channels being listened to at this moment, so the hop is
visible as it moves; a hold keeps it still.

The rate is frames divided by listening time, both counted per channel, so
it does not depend on how the hop divides its time. A frame is counted on
its network's channel when it was sent by or to a listed network or one of
its stations on a channel the tuning listens on; any other frame, and every
2.4 GHz frame, is counted where the receiver was tuned. Frames decoded
while the hop is paused are not measured, and the history starts again
after another view or receiver was shown. This is decoded traffic and
not channel power: a channel that was listened to and gave nothing is drawn
faintly, and one the hop has stopped visiting (during a hold, or after the
scope was narrowed) goes blank instead of keeping an old value. A scan-only
session has no frames to count; there the bars are networks per channel
and there is no waterfall.

The band selector includes 2.4, 5 and 6 GHz. Channel numbers need a band:
`--survey-band 6 --survey-channel 1` means 5955 MHz, while 2.4 GHz channel 1
means 2412 MHz. Available frequencies come from the driver and current
regulatory settings. A request for a disabled or unavailable channel fails
with an explanation; hog does not enable it. Empty results mean no access
points were observed in that scan's scope.

`--survey-dwell` sets 20-1500 ms per tuning for the live monitor's hop
(default 120 ms). A scan does not use it: this driver sends its firmware no
dwell at all. A one-channel scan takes about 0.2 s whatever is asked, and
the 27 enabled 5 GHz channels took 1.8 s. The scan's scope line reports
how long the scan took. A busy scanner
gets a bounded retry, then a visible error. Closing hog cancels its waiting
process; a scan already handed to the kernel may finish naturally.

RSSI is the driver's received level for Wi-Fi frames, and width comes from
access-point advertisements. Neither is a calibrated spectrum measurement.
The scan backend provides no raw I/Q, FFTs or occupancy measurements, so
spectrum and video sync need the
[workspace session](#ac1200-workspace); stations come from that session
or from `--monitor` above. Use the AIO v2 for its supported
spectrum/audio bands.

### AC1200 workspace

**Experimental driver and firmware.** Two uConsole lockups occurred
during work involving live driver swaps. The cause is unknown. If the
machine has frozen or a swap was interrupted, keep the stock driver.
Use `spectrumhog --radio ac1200`. Read
[Snapshot build and rollback](#snapshot-build-and-rollback) before any
experiment. A host marked `stock-only` blocks session start and run.

On a separate test setup with a prepared build, the session tool
runs hog as the calling user. Substitute the verified adapter for
`IFACE`. The first example uses the default command. The second names
the program and requests LIVE at 5500 MHz.

```sh
sudo tools/mediatek_session.py run --interface IFACE --build /path/to/mtk79-build
sudo tools/mediatek_session.py run --interface IFACE --build /path/to/mtk79-build \
    -- /usr/bin/python3 -m hog --radio mediatek --wifi-interface IFACE --frequency 5500
```

On normal exit the helper attempts to restore the saved firmware,
distribution modules, managed mode, NetworkManager and Bluetooth.
Check `tools/mediatek_session.py status` afterwards. A crash can
interrupt restoration.

This path refuses the stock driver before opening an I/Q node. Its initial
code range is 5035–5965 MHz on a 5 MHz grid, with 80,003,200 samples/s,
uncalibrated 14-bit levels and gaps between snapshots. This is an experimental
code range, not validated board coverage. The panorama stitches fifteen 60 MHz
tiles, one snapshot each, from 5035 to 5935 MHz; LIVE shows one snapshot and
flags the 20 MHz Wi-Fi channels it contains. The default `c` save is one
frozen snapshot (8192 samples, about 102 microseconds) as `captures/*.cs16`
with SigMF metadata. There is no continuous recording or manual gain.
The controls below also cover 2.4 GHz, Wi-Fi, Bluetooth and video.

With an AIO v2 detected, or named with
`--device` or `--serial`, the explicit session registers both receivers:
frequency entry and the band keys (`1`, `2`) select the receiver, and the
previous one stops before the next starts. Automatic launches never register
the MediaTek route; Wi-Fi scan coverage and the presence of an I/Q device
node do not admit it either.

`--build` points to a built tree. For a copy that survives a reboot,
`tools/mediatek_snapshot.py keep --source <tree>` saves the build in
`~/.local/share/spectrumhog/mediatek-build/<kernel release>/`.
Startup takes about six seconds, or about twenty when Bluetooth resets.
After forty seconds of waiting for Bluetooth, the helper gives up and
attempts rollback. The driver patch in this
repository provides snapshot ABI 2; an older build (ABI 1) still gives the
5 GHz views and says which views need the rebuild. The keys follow the C5
layout:

| Key | View | What it shows |
| --- | --- | --- |
| `1` | 2.4 GHz panorama | 2402 to 2482 MHz from two captures, with Wi-Fi channel flags, the BLE advertising channels and labels of the networks heard |
| `2` | next band | the 5 GHz panorama, then the AIO v2 bands when that receiver is present |
| `3` | live | one 80 MHz capture at the cursor, about four per second on 2.4 GHz and five on 5 GHz |
| `4` | Bluetooth | advertisers heard by the card's own controller |
| `5` | Wi-Fi | networks and, with `Tab`, stations, from frames received on the hopped control channel |
| `6` | video | 5.8 GHz preset scan for line sync, then one carrier's evidence |

**Spectrum lanes and resolution.** Press uppercase `L` in LIVE or panorama
to switch the displayed I/Q lane. The status bar shows `L0` or `L1`. Changing
lanes clears the old traces, peak hold history and trigger. The lanes can
give very different levels. Neither one comes with a calibrated antenna
label. Video keeps using lane 0.

In LIVE, `n` cycles the FFT size and `v` changes the number of averages.
Read `L1 8192x4` as four 8192-point FFTs on lane 1, all from one snapshot.
Increasing the FFT size cuts the average count when necessary. ABI 1 stops
at 8192 points. With ABI 2 and a 256 KiB ring, the largest FFT is 32768
points, giving about 2.44 kHz between bins at 80.0032 MS/s. A longer ring
can slow the update rate. Gaps remain between captures.

**Save I/Q.** Press `c` to review one fresh snapshot. Each review starts
with 8192 samples at 80 MHz width. If you pressed `L` just before `c`,
the preview follows the spectrum lane as the switch completes. Press
lowercase `l` to choose a lane for this save. Enter takes the snapshot
with the settings last shown. Esc cancels.

| Key | Choice |
| --- | --- |
| `l` (lowercase L) | Lane 0, lane 1 or both from the same trigger |
| `n` (ABI 2) | 8192 or 32768 complex samples per lane |
| `b` (ABI 2) | 80, 40 or 20 MHz channel width at the same centre |

At 80 MHz the sample rate is 80.0032 MS/s per lane. At 40 and 20 MHz the
rate is 40.0016 MS/s, giving up to 819.2 microseconds per trigger. The
panel shows the rate and duration before the save. Keep the SigMF metadata
beside the signed little-endian CS16 file. A paired file has
[`core:num_channels`](https://sigmf.org/#num_channels) set to 2 with
`I0 Q0 I1 Q1` for each instant. Choose one lane for software that expects
one I/Q stream. Levels have 14 valid bits per component.

**Wi-Fi.** The engine hops the 2.4 and 5 GHz control channels (120 ms each by
default; `S` sets band, channel and dwell) while a reader takes frames from
the monitor interface through `dumpcap` (unprivileged where it has file
capabilities, as in Debian's `wireshark` group) or `sudo -n tcpdump`. The
table lists each network with security, Wi-Fi generation and the number of
stations seen with it; the two rows under the table describe the highlighted
network. `Tab` switches to the stations: address, level, network, frames,
vendor, the furthest EAPOL exchange heard and the names a station probed for. A station whose level is `--` was
only addressed by its network and never heard itself. `Enter` opens
everything decoded about the highlighted row, including a network's
stations. `t` holds the hop on the highlighted row's channel, which is how
one network's stations fill in quickly; `t` again resumes the scope that was
hopping. A station is listed with a network once it exchanges frames with
it; a probe response alone is not membership. From a spectrum view `W`
lists the networks and `Enter` tunes to one; a 2.4 GHz channel beyond the
capture centres (1, 2, 12 to 14) is shown from the nearest centre.
A 5 GHz channel is tuned as its 80 MHz block with that channel as
the control subchannel, so 20, 40 and 80 MHz frames can all be received.
Under the table, [channel activity](#channel-activity) shows the frames
decoded per second of listening on each channel, with a waterfall of the
last minutes.
Frames with a failed checksum are never used, payloads are never inspected,
and 6 GHz is outside this driver's tuning plan (the stock-driver survey
covers it).

**Bluetooth.** A passive LE scan on the card's own controller starts with
the session (a scan-only stock driver waits until `4` opens; a stock
monitor listen starts the scan with the listen), and the list keeps
filling while other views are open.
The scan runs in `hog/hci_helper.py`, a standard-library relay started with
`sudo -n python3 -I`; it sets passive scan parameters (extended scanning on
1M and Coded PHY where the controller has it), copies report events to hog
and switches the scan off when hog exits. Nothing is paired, connected or
asked: only advertisements are listed, so the two ends of a connection are
not visible, and a phone's private address changes every few minutes.
`Enter` shows the decoded advertisement; `r` restarts the scan after an
error. `--bluetooth hciN` names another controller and `--bluetooth off`
disables the scan; another controller is never taken implicitly. The same
view works on the stock driver (`--radio ac1200`). On a controller whose
host was already scanning (for its paired devices), the relay takes the scan
over and leaves a host-style scan running when it exits.

The card's controller has a habit worth knowing: left idle for about two
minutes it stops answering commands, and Linux recovers it by resetting the
whole USB device, Wi-Fi included. The relay waits for the controller to
return and asks again (about six seconds on the stock driver). A snapshot
session cannot afford that reset, which is why its scan starts at once and
keeps the controller busy; with `--bluetooth off` nothing is sent to it.
The controller has also gone silent right after the session bound it, so
the session tool waits until it answers before it sets the receiver up:
those resets then cost seconds at the start instead of the session. And
once, the reports stopped half a minute into a scan. The relay sends the
controller nothing after its scan is up, since a command to a silent
controller is what triggers the reset; after 20 s without a report the
view reads `QUIET <n> s` instead of `LISTENING`. If devices are near, the
scan has stopped, and ending the session and starting it again is the way
to get it back. A place with no advertisers reads the same.

**Video.** `6` opens scanning: five tunings hold all 39 presets, and every
preset whose band rises above the noise is demodulated and searched for
horizontal sync pulses of the right width with blanking on both sides. Two
pulses one line apart give the standard (64.000 us PAL, 63.556 us NTSC); a
carrier is reported after three agreeing captures of the last eight. The
view then watches that carrier: captures with sync, measured line period,
sync-tip and blanking offsets, band level, and the lines sampled, newest
last. It is not a picture. A capture lasts 410 microseconds (six lines) and
carries no usable capture time, so a line's position in the frame is
unknown; the transport cannot stream continuously over USB 2.0. `s` scans
again, `n` finds the next carrier upwards from the one being watched (and
wraps), the arrows choose presets and single megahertz, `f` enters any
frequency from 5040 to 5960 MHz.

**ELRS-like links.** Every 2.4 GHz capture is tested for LoRa chirps at the
ELRS bandwidth (812.5 kHz, spreading factors 5 to 9): a narrow signal that
turns into steady tones when the expected frequency ramp is removed. The
title shows `LoRa SF6 chirps x3` for chirps, and `ELRS? LoRa SF6 hopping
12/80 ch (250 Hz mode fits)` once chirps were seen on four or more of the 80
ELRS 2.4 GHz channels within 30 seconds. The count is how much of the hop
plan was observed, so it doubles as control-link evidence: a link that keeps
running eventually visits all 80 channels, while a few channels is a fixed
link, a short capture, or a reduced hop set such as a bind session, and the
three are not told apart here. The spreading factor fixes the ExpressLRS
packet rate when it maps to one (SF5 500 Hz, SF6 250 Hz, SF7 150 Hz, SF8 50
Hz); the chirp and its spreading factor are measured, while that the link is
ELRS, binding, or controlling anything is inference. Nothing is demodulated,
no bind phrase or control channel is recovered, and ELRS's FLRC modes are
not LoRa and are not detected. On 868 MHz the AIO v2's `LoRa/ELRS?` label
still applies.

**Remote ID.** ASTM F3411 broadcasts are decoded where they appear: in
Bluetooth advertisements (rows marked `RID`) and in Wi-Fi beacons. The
details show the identifier, aircraft type, status, position, height and
operator fields the sender broadcasts; nothing authenticates them.

[Back to the procedure index](#find-a-procedure)

## Snapshot build and rollback

Use stock Wi-Fi for [ordinary surveys and monitoring](#standalone-wi-fi-view).
The experimental AC1200 path is for short I/Q snapshots. It temporarily
replaces modules and firmware. Do not use the interface carrying your
session or a card sharing those modules with another active device.

**After a freeze or an interrupted driver change**, leave the adapter on
the stock driver. Check `tools/mediatek_session.py status` before attempting
another session. Two uConsole lockups occurred during testing that included
live driver replacements. The cause was not established. A
`/var/lib/spectrumhog/mediatek-session/stock-only` marker on the host blocks
`start` and `run` before either can change firmware, drivers or networking.
It leaves `status` and `stop` available. Use `--radio ac1200` for stock Wi-Fi.

A `pending_update` means the session directory contains a `state.json.tmp`
from a write in progress or an interruption. A previous `restored` record
alone cannot verify the newer attempt. Preserve both records, check the
firmware against the saved original and check the loaded driver and interface
mode. Do not retry the swap on an unstable host. A new start refuses to
overwrite that evidence.

The driver patch is pinned to
[Mtk79ICAP 358cd7f](https://github.com/MtkWifiRev/Mtk79ICAP/tree/358cd7fbd359f07c1db86c8ff9022c9658b46816).
It adds an idle-open session and explicit one-shot RAW80 capture. Preparation,
preflight, build, and backup commands below do not install firmware, change
interfaces, or load modules.

### Prepare exact inputs

Use a clean checkout at the pinned revision and an empty output directory:

```sh
git clone https://github.com/MtkWifiRev/Mtk79ICAP.git /tmp/mtk79-source
git -C /tmp/mtk79-source checkout --detach 358cd7fbd359f07c1db86c8ff9022c9658b46816
```

The firmware input must have SHA-256
`b94217a951518a9c14095765f367bc5dd7698f2dc033941d6f18fc2ebd6a2ab9`.
A matching date string is insufficient. The pinned file is available from
[linux-firmware commit ced02591](https://gitlab.com/kernel-firmware/linux-firmware/-/blob/ced02591a80209ece29604db57ee87126293a3f0/mediatek/WIFI_RAM_CODE_MT7961_1.bin).
Keep the download separate from the installed file.

```sh
base=https://gitlab.com/kernel-firmware/linux-firmware/-/raw
rev=ced02591a80209ece29604db57ee87126293a3f0
curl -fL -o /tmp/mt7961-stock.bin \
  "$base/$rev/mediatek/WIFI_RAM_CODE_MT7961_1.bin" &&
python3 tools/mediatek_snapshot.py prepare \
  --source /tmp/mtk79-source --output /tmp/mtk79-build \
  --firmware-input /tmp/mt7961-stock.bin
```

Preparation verifies the source commit, applies only this repository's patch,
and invokes the pinned firmware patcher after checking the decompressed input.
It verifies the resulting firmware SHA-256 is
`df3c6bcc256458953e64a38858c833a4a794e042c175dcce920850f407aab1f3`.
Neither stock nor patched firmware is included in this repository.

Match the compiler to your kernel's GCC major version. Substitute the
actual adapter name for `wlan1` and the compiler path for this example.

```sh
python3 tools/mediatek_snapshot.py preflight --interface wlan1 \
  --firmware-input /tmp/mt7961-stock.bin --cc /path/to/gcc-14
python3 tools/mediatek_snapshot.py build --source /tmp/mtk79-build \
  --cc /path/to/gcc-14 --jobs 2
```

`--interface` must be the exact identified adapter. Preflight follows its
sysfs USB parents and requires `0e8d:7961` and `mt7921u`; interface and PHY
numbers are never assumed stable. A successful preflight means inputs are
ready for a build, not that the driver or hardware is validated.

A build staged on a temporary filesystem is gone after a reboot. Keep what a
session loads, 1.6 MB of the tree, in the user's data directory:

```sh
python3 tools/mediatek_snapshot.py keep --source /tmp/mtk79-build
```

`keep` checks the tree against the pinned commit and patch, the patched
firmware against its SHA-256, and that all seven modules name one kernel
release in their `vermagic`. It then copies the modules and the firmware to
`~/.local/share/spectrumhog/mediatek-build/<kernel release>/` (or `--output`)
with a `manifest.json` of their hashes, verifying each copy, and refuses to
overwrite an existing copy without `--replace`. Nothing is installed. The
session tool takes that directory as `--build`, and the desktop shortcut
looks there first.

### Preserve the installed system

Before any live replacement, save the existing firmware variants and all
seven module files, with hashes and original paths. Preflight and backup
include the firmware loader's custom path, `updates/KERNEL`, `updates`,
`KERNEL` and ordinary firmware paths, in that order. A higher-priority file
can override the ordinary file even when the latter has the correct hash:

```sh
python3 tools/mediatek_snapshot.py backup --interface wlan1 \
  --output "$HOME/mt7921-backup-$(date +%Y%m%d-%H%M%S)"
```

Keep the manifest and original files together. Use the
[session wrapper](#independent-wi-fi-companion) with the verified build.
After it exits, compare the effective firmware and module paths and hashes
with your backup. Check managed mode, NetworkManager ownership and the
Bluetooth function. If the session is interrupted, including by a reboot,
check `tools/mediatek_session.py status`. For an unfinished session,
run `sudo tools/mediatek_session.py stop` to restore the saved files and
driver state. Check status again before retrying. The wrapper loads
modules directly from the build directory.

[Back to the procedure index](#find-a-procedure)

## C5 receiver limits

[Build and flash](#building-the-firmware) · [Check the board](#hardware-checks) · [Wi-Fi survey](#c5-wi-fi-surveys) · [BLE](#c5-bluetooth-le-table) · [Video](#analog-vtx-video)

The ESP32-C5 receiver locks from about 2130 to 2730 MHz and 4790 to 5990 MHz.
Nothing below 2.1 GHz is receivable (no ADS-B, GNSS, 433/868 MHz). Raw I/Q
comes in bursts of up to 32,704 samples; the continuous spectrum engine covers
about 90 to 96 % of the signal. It is receive only. Gain is an uncalibrated
PHY table index, so levels are relative, not dBm. The stock XIAO antenna is a
2.4 GHz part. Use a dual-band antenna on the U.FL connector for 5 GHz work.

## Building the firmware

Only the XIAO ESP32-C5 needs this firmware. The AC1200 uses its Linux driver.
The data cable matters here. We have tried charging the firmware into
the board for eight hours and can report no appreciable benefit.

### Toolchain

Install the build dependencies first. On the uConsole running Debian, use

```sh
sudo apt install git cmake ninja-build ccache gperf flex bison \
    python3-venv python3-pip libffi-dev libssl-dev dfu-util libusb-1.0-0
```

The receiver uses undocumented functions in Espressif's binary PHY
libraries. Use the ESP-IDF revision the upstream projects validated.
Start with a new `~/esp/esp-idf` directory. If you already have a
different SDK there, choose a separate directory and adjust the
`export.sh` path below.

```sh
mkdir -p ~/esp && cd ~/esp
git init esp-idf && cd esp-idf
git remote add origin https://github.com/espressif/esp-idf.git
git fetch --depth 1 origin 25fe69f946311abdaf9ad56591f25fedbc20ac98
git checkout FETCH_HEAD
git submodule update --init --depth 1 --recursive
./install.sh esp32c5
```

### Build and flash

Start at the SPECTRUMHOG repository root. Close hog and other serial
clients first. Identify the board with
`/usr/bin/python3 -m serial.tools.list_ports 303A:1001`. Several boards
share this USB ID. Check which port disappears when you unplug the C5,
reconnect it and use its current port in place of `/dev/ttyACM0` below.

```sh
. ~/esp/esp-idf/export.sh
cd firmware
git submodule update --init          # components/esp-dsp
idf.py set-target esp32c5            # first time only
idf.py build
idf.py -p /dev/ttyACM0 flash
```

On the uConsole's CM5 USB host, ordinary flashing can stop with
`Packet content transfer stopped`. After a successful build, use the bundled
wrapper in the same ESP-IDF environment. Return to the repository root first.

```sh
python3 tools/c5_flash.py --port /dev/ttyACM0
```

The wrapper validates `firmware/build/flasher_args.json` and its images before
opening the port, resets the board into its loader, and nudges stalled USB
reads. `--build PATH` selects another build directory. `--info` identifies the
chip and flash without writing an image, but still resets the running board.
Close hog and other serial clients first.

The XIAO's USB-C port is the chip's native USB Serial/JTAG: it is both the
flashing port and the data port (`/dev/ttyACM0` on the uConsole). No baud
rate applies on USB; the optional UART0 bridge on GPIO11/12 runs at 2 Mbaud.

If ModemManager is installed, keep it from probing and resetting the board.
Create `/etc/udev/rules.d/99-espressif-no-modemmanager.rules` with this rule
for the C5's USB Serial/JTAG ID:

```udev
ATTRS{idVendor}=="303a", ATTRS{idProduct}=="1001", \
  ENV{ID_MM_DEVICE_IGNORE}="1", ENV{ID_MM_PORT_IGNORE}="1"
```

Run `sudo udevadm control --reload-rules`, then reconnect the board to apply it.

### C5 command reference

`hog.h` is included by `families/c5_c6_c61/receiver.c` after the ESPsoup
extensions. All upstream commands are unchanged. Version 0.2.0 announces the
`CAPS` tokens `HOG SURVEY SURVEYCHAN LED HOGSTAT`.

| Command | Reply | Notes |
| --- | --- | --- |
| `HOG?` | `HOG <version> xiao-esp32c5 heap <free> largest <block>` | identity and heap state |
| `HOGSTAT?` | `HOGSTAT uptime_ms <u64> heap <free> min_heap <minimum> largest <block> led <0\|1>` | uptime since boot in milliseconds; heap values in bytes for 8-bit-capable memory; LED is the commanded state |
| `SURVEY <ms> <band> [channel]` | `SVA <bssid> <mhz> <rssi> <width> <ssid>` per access point, then `END SURVEY <aps> <us>` | passive Wi-Fi driver scan, `<ms>` 20 to 1500 per channel, band 0 = both, 2 or 5; omitted channel or 0 scans the whole selected band |
| `LED <0\|1>` | `OK` | XIAO user LED (GPIO27) |

The optional survey channel requires `SURVEYCHAN` in `CAPS`. For a single
channel, select band 2 with channel 1–14, or band 5 with channels 36–64 and
100–144 in steps of 4, or 149–177 in steps of 4. For example,
`SURVEY 120 2 6` listens on 2437 MHz and `SURVEY 120 5 36` listens on 5180 MHz.
The Wi-Fi driver's country configuration can further restrict which channels
are available. A single channel cannot be combined with band 0.
Invalid, missing or extra arguments return `ERR survey_args`; malformed LED
arguments return `ERR led_args`. Old clients can keep sending two survey
arguments unchanged.

The survey uses the ordinary `esp_wifi_scan_start` API (station mode for the
duration of the scan, then back to the receiver's null mode). The UI uses the
result to label the panorama with network names at their channel frequencies.
The scan remains passive, including single-channel scans. It blocks command
handling until it finishes; long dwell times over both bands can take more
than a minute. The receiver retunes on the next capture.

SSID output is limited to 32 bytes, with ASCII control bytes replaced by `?`
to keep every access point on one protocol line. Empty names are `<hidden>`.
The driver scan list is cleared after success and failure. Survey activity
temporarily turns the LED on, then restores its previous state.

`HOGSTAT?` is available only with the `HOGSTAT` capability. `min_heap` is the
allocator's low-water mark since boot (summed across memory regions), not the
memory consumed by a single operation. `HOG?` retains its existing reply
shape. Diagnostics and LED commands must be issued after stopping a running
CSPEC/GFSK stream, like other request/reply commands.

Host tests compile the actual command header against mocked ESP-IDF drivers:

```
python3 -m unittest discover -s firmware/tests -p test_hog_commands.py -v
```

They cover argument validation, passive channel selection, scan cleanup on
each failure path, SSID framing, LED restoration, and diagnostics. RF behavior
and country restrictions still require the connected board.

The upstream [ESP-SDR](https://github.com/ESPARGOS/esp-sdr) protocol and
[ESPsoup C5 extensions](https://github.com/pit711/espsoup-firmware)
provide snapshot spectra, continuous streams and tuning. The matched host
client is `hog/proto.py`. Use `./tools/check.py firmware` with `cc` and
UndefinedBehaviorSanitizer. Install Node.js for the VFM/GFSK vector checks.

[Back to the procedure index](#find-a-procedure)

## Analog VTX video

At 5658 MHz we got a picture clear enough to read the lettering.
Then we counted the actual rows. Several actors in the preview were
playing twins. Check native coverage before you applaud the picture.

This section describes the C5's decoder, which streams lines and
assembles a preview. The AC1200 workspace's `6` measures line sync from
short captures instead and shows sampled lines without a picture; see
[AC1200 workspace](#ac1200-workspace).
Tune the video carrier with `f`, then press `6`. From the signal list (`s`),
select a signal and press `6` to inspect it. In the video overlay, `s` makes
one pass over 39 distinct common 5.8 GHz channel frequencies; the scan stops
on measured horizontal and vertical video sync. A matching channel frequency
or a strong spectrum peak alone does not identify an analog VTX. Press `n`
to find the next signal, starting at the preset above the current frequency
and wrapping once through all 39 presets. Press `s` during either scan to
stop and watch the current frequency.

Each probe allows 0.8 seconds for sync after setup by default, so a full pass
takes at least 32 seconds. Press `d` to cycle through 0.8, 1.6 and 3.2 seconds
per preset; a longer dwell gives weak or intermittent video more acquisition
time. The change applies to the current probe without restarting it. The
overlay shows scan position and dwell; manual watching has no time limit.

Left/Right selects the next preset, Up/Down tunes up/down 1 MHz, and `f`
opens frequency entry inside the video overlay. Enter applies the frequency;
Esc cancels entry. Manual tuning stops a scan and clears the old signal's
evidence. `g`/`G` adjusts gain, Space pauses, and Esc closes the overlay and
returns to the previous mode and cursor.

The receiver tunes its LO 2 MHz below the selected carrier to avoid the DC
notch. Video uses 20 MS/s with a phase measurement on every sample (`D=1`),
wide bandwidth, and fixed gain. When the normal view uses AGC, video starts
at index 60 (limited to the device's range), measures a short I/Q capture,
and reduces gain if the input clips or lacks headroom. Explicit manual gain
is preserved. The app restores the selected gain and bandwidth
after video stops. Firmware must advertise
`DEMODFM`; the bundled firmware already includes it. The app selects the dump
capture source (`VFMSRC 0`) when source selection is available. It does not
enable the PARLIO path, which drives board GPIOs.

Video requests the firmware's maximum **256 luminance samples per line**
by default. `--vtx-width 192` or `--vtx-width 96` trades horizontal detail
for more rows through the USB budget. The 20 MS/s input and 800 kB/s output
budget are retained. `D=1` keeps the discriminator's full +/-10 MHz range;
the firmware's automatic `D=2` setting wraps beyond +/-5 MHz and can corrupt
wide video modulation with the 2 MHz tuning offset. The extra phase work may
increase capture gaps; measure row coverage on the bench. When the serial
queue fills, the firmware keeps capturing and tracking sync, slicing only
rows that fit in the queue. Omitted rows count toward `drop_rate`; they are
not reconstructed measurements. Even ideally, 256
samples plus each line's header allow fewer than 3031 lines/s, below full-frame
PAL/NTSC rate; capture gaps reduce that further.

The terminal preview uses half blocks. PAL/NTSC fields are merged into a
field-height image; missing rows are filled from nearby received rows for
display. A separate native raster retains both field parities at 256×576
(PAL) or 256×480 (NTSC) at the default width, with missing rows black and
per-row freshness retained. This is sparse reception, not a complete frame.
Preview coverage counts rows with a fresh sample from either field before
the display fills any gaps. The telemetry also reports fresh measured sync
rows (at least eight distinct rows are needed for detection), line rate,
observed field pairs per second, serial sequence gaps, input samples lost,
and sync-tip/back-porch frequency offsets.
Partial sync progress is visible before detection. It is a
sparse grayscale preview with no audio; it is not a full-resolution video
recording. Picture and detection expire after 0.6 seconds without enough
fresh sync evidence.

RF level and estimated SNR come from a spectrum taken **before** the video
stream. Their age is shown beside them; these are relative dB, not calibrated
dBm or continuously sampled RSSI. Spectrum acquisition pauses during video.
PAL/NTSC assembly has offline signal-vector tests. A live NTSC VTX at
5658 MHz produced a recognizable picture with readable OSD after the serial
queue repair. The normal automatic-gain path at 256 pixels held sync in
94 of 97 observations over ten seconds, with 67% median native-row coverage.
Brief dropouts remain; this does not establish full-frame video, PAL reception
on hardware, or sensitivity across transmitters.

For a synthetic moving picture, run `spectrumhog --demo`, tune `5880` with
`f`, and press `6`. The overlay labels this as demo video.

`--video-port 8767` exposes fresh measured C5 rows at
`http://127.0.0.1:8767/video.mjpg` for Fusion Console's existing video input.
It requires Pillow, preserves missing rows, and sends black when sync or
fresh-row coverage is insufficient. See the [Fusion Console setup and
validation limits](#fusion-video).

## Fusion video

Install `python3-pil` and run `spectrumhog --radio c5 --video-port 8767`.
Press `6` for video. The bridge listens on loopback. Check
`http://127.0.0.1:8767/status.json` for sync and fresh coverage.
Use this profile in a separate viewer. Adjust `source` if you change ports.

```json
{
  "source": "http://127.0.0.1:8767/video.mjpg",
  "backend": "any",
  "deinterlace": "none",
  "rotation": 0,
  "crop": null,
  "output_size": null,
  "buffer_size": 1
}
```

The stream uses the measured raster. Absent rows stay black. If sync
or coverage fails, the whole picture goes black. The neighbouring rows
that fill in for their mates in the terminal have no speaking parts here.

[Back to the procedure index](#find-a-procedure)

## Badger 2040 W remote head

The trick to testing e-paper is to wait for the ink. We know because
we once started the reunion test before the two machines had met.
See [pairing and controls](#badge-installation) for the USB installer.

`--badge` serves a Pimoroni Badger 2040 W over Wi-Fi as a second head. The
badge shows what hog draws for its 296x128 e-paper (the spectrum with a
slow waterfall, the audio channel, the aircraft list and map, the Wi-Fi
networks, the Bluetooth devices, a menu) and its five buttons tune, select
and switch views; the terminal and the badge follow each other, because
both drive the same session. The menu also selects a receiver directly
and offers USB, LSB and CW audio when the session has an AIO receiver.
A picture goes out every two seconds by default, at once after a badge
button, and promptly after control changes at the uConsole. Its top row
shows the badge's battery and the uConsole's beside the clock. The badge
has no speaker: sound stays on the uConsole.

The terminal has the badge's side of it. `F5` opens the badge panel: whether
the badge is connected, asleep and when it is due back, or lost; its
address, app, signal and battery; what hog's own network is doing, or why
it is not on the air; and the badge's settings, which the panel also
changes (`p` picture interval, `s` sleep between pictures, `w` white
background, `r` a clean redraw). `b` there starts and stops the link, so a
session started without `--badge` can serve the badge later and give the
radio back afterwards. While the link runs, the header shows the badge
beside the uConsole's battery (`BADGE 87%`, `BADGE USB`, `BADGE asleep`,
or `BADGE --` when none is connected) wherever that costs no mode key its
place, and a notice says when the badge connects, goes to sleep, is lost
or does not come back from its sleep. The picture interval, the white
background and the map range are kept in `~/.config/spectrumhog/badge.json`
for later sessions.

The two need no access point of anyone else's. hog puts a small WPA2
network of its own on the air, through NetworkManager, on a Wi-Fi radio of
the uConsole that has no network. An idle AC1200 is that radio, so the one
that holds the internet can keep it; a scan, the Wi-Fi receiver or Bluetooth
borrows the card and the network comes back when the card is free. The badge
joins with the name, password and fixed addresses the installer gave it over
USB. The network ends with the link: when it is stopped in the badge panel,
and with the hog process. `--badge-ap IFACE` names the radio, which then
leaves its network for as long as the link runs; `--badge-ap off` starts
none, for a badge that was also given a network both are on.

| When | Command |
| --- | --- |
| Once, with the badge on USB | `tools/badger_install.py --run` |
| Start hog's network on a free radio | `spectrumhog --badge` |
| Start on `wlan0` now, offline while the link runs | `spectrumhog --badge --badge-ap wlan0` |
| Start later with `F5`, then `b`. Press `b` again to release `wlan0`. | `spectrumhog --badge-ap wlan0` |

[Badge installation](#badge-installation) covers installing the app, hog's
network and the optional shared one, the firewall rule an inbound-filtered
uConsole needs, the buttons, the sleep setting and troubleshooting.

**The badge link uses TCP and UDP port 47873.** It is unencrypted and
unauthenticated beyond the network's password.

## Badge installation

[Install](#install) · [Dedicated Wi-Fi](#hogs-own-network) · [Shared network](#a-shared-network-optional) · [Buttons](#badge-buttons) · [Connection problems](#when-it-does-not-connect)

* A **Badger 2040 W** (the RP2040 one with Wi-Fi; not the 2350) running
  Pimoroni's firmware with Badger OS, v0.0.5 or later.
* On the uConsole, a Wi-Fi radio that can be a **2.4 GHz** access point
  (the uConsole's own can), NetworkManager, which Raspberry Pi OS runs, and
  `python3-dbus`, through which hog asks it for the network.
* `python3-serial` on the uConsole, which hog already needs.

No network that both are on is needed. One can be [added](#a-shared-network-optional)
for the times the uConsole's radio is busy with something else.

### Install

1. **Firmware**, only if the badge does not start Badger OS (no launcher
   with icons): hold BOOT on the back, tap RESET, and copy
   `pimoroni-badger2040w-v0.0.5-micropython-with-badger-os.uf2` from
   [Pimoroni's releases](https://github.com/pimoroni/badger2040/releases)
   onto the `RPI-RP2` drive that appears. That image replaces every file on
   the badge; `...-micropython.uf2` replaces the firmware and keeps them.

2. **The app and the pairing.** Connect the badge by USB and run, from the
   repository root:

   ```sh
   tools/badger_install.py --run
   ```

   It copies `badger/spectrumhog.py` and its icon into the badge's
   `/examples`, pairs the badge with this uConsole, and starts the app.
   Pairing asks for nothing: the first run makes a name and a password for
   hog's network, keeps them in `~/.config/spectrumhog/badge-network.json`
   (readable by you alone) and writes them, with the badge's address and
   hog's, into the badge's `WIFI_CONFIG.py`. Later runs update the app and
   leave a paired badge's file alone; `--info` shows what is on the badge
   and changes nothing; `--remove` deletes the app.

3. **The firewall.** The badge connects to hog on TCP port 47873; on a
   shared network it first searches for hog with a broadcast to UDP port
   47873. A firewall that drops inbound traffic has to let both in from
   private addresses, which hog's network (10.72.79.0/24) is one of. With
   nftables, beside the other `accept` rules of the input chain:

   ```
   ip saddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } tcp dport 47873 accept
   ip saddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } udp dport 47873 accept
   ```

4. **Start the host.** Add `--badge` to your usual command.

   ```sh
   spectrumhog --badge
   ```

   The badge connects within a few seconds of either side starting, and
   again by itself whenever the link was lost. The event log (`l`) names
   hog's network when it starts, the badge when it connects and when it
   goes to sleep. A hog that is already running needs no restart: `F5`
   opens the badge panel and `b` there starts the link.

To use a different link port, set the same value on both sides:

```sh
tools/badger_install.py --link-port 47874 --run
spectrumhog --badge 47874
```

The setting applies to hog's own network and to discovery on a shared
network. Allow that port for both TCP and UDP in the firewall. Later
installs preserve it when `--link-port` is omitted; `--info` reports it.
Use `--link-port 47873` to return the badge to the default.

### hog's own network

`--badge` starts it, and `--badge-ap` says where:

| `--badge-ap` | hog's network runs on |
| --- | --- |
| `auto` (the default) | A Wi-Fi radio that has been without a network for six seconds: in the field, the uConsole's own, and at a desk the AC1200 while nothing is listening with it. A radio that is on a network is left there, and the log says so; when it loses that network, hog's starts. A scan, the Wi-Fi receiver or Bluetooth borrows the card: hog's network pauses, and starts again once the card has been free for six seconds |
| an interface, such as `wlan0` | That radio, at once. It leaves the network it is on and goes back to it when the link is stopped (`b` in the badge panel) or hog exits |
| `off` | Nothing: the badge reaches hog over a [shared network](#a-shared-network-optional) only |

What it is:

* A WPA2 access point on 2.4 GHz, on whichever of channels 1, 6 and 11 has
  the least on and beside it. Its name is `hog-` and four characters; its
  password is twenty random ones. Both were made by the installer, are
  kept on the uConsole and on the paired badge, and are shown nowhere.
* Two fixed addresses: hog is 10.72.79.1, the badge 10.72.79.2. Nobody
  hands out addresses, nothing is routed or shared, and the badge has
  nothing to search for: it connects to hog's address.
* A part of the hog session. NetworkManager holds it in memory only and
  ends it when the link is stopped or the hog process is gone, also one
  that was killed, so a radio is not left behind as an access point. While
  the link runs, the radio stays hog's: it does not join a known network
  that comes into reach.
  If Wi-Fi is switched off or another network is chosen by hand, hog lets
  go, says so, and starts its network again only on a radio that is free.

A uConsole whose only free radio is its connection to the internet has to
choose, because one radio is on one channel and the badge has 2.4 GHz
only:

| You want | Start hog with |
| --- | --- |
| The internet and the badge | `--badge`. The idle AC1200 carries hog's network and the uConsole's own radio keeps the internet. A Wi-Fi listen borrows the card; the badge uses a [shared network](#a-shared-network-optional) for that while, if it was given one |
| The internet and the badge, and only one radio | `--badge`, with the badge also on that network |
| The badge without anyone's network, here and now | `--badge --badge-ap wlan0`: the uConsole is offline while the link runs. Without `--badge` the link starts when the badge panel is told to (`F5`, `b`), and `b` again gives `wlan0` back to its network |
| The card stays the access point for the whole session | `--badge --no-wifi`: the Wi-Fi views are off, so nothing borrows the card |

`tools/badger_install.py --new-network` makes a new name and password and
pairs the connected badge with them; a second badge paired earlier has to
be installed again. The link itself is not encrypted or authenticated
beyond the network's password: whoever is on the network and speaks the
protocol can see the pictures and press the badge's buttons, which tune
the receiver and switch modes. On hog's own network that is the badge.

### A shared network, optional

The badge can also be given a Wi-Fi network that the uConsole is on, such
as the one at home:

```sh
tools/badger_install.py --wifi "NETWORK NAME" --country PL
```

It asks for that network's password without echoing it (or takes it from
the `HOG_BADGE_PSK` environment variable) and writes it into the badge's
`WIFI_CONFIG.py`; `--country` is the two-letter code for the radio's
regulations there. The badge looks for hog's own network before every
connection and uses the shared one only while hog's is not on the air; on
it, it finds hog by a broadcast, or at the address `--host` names. The
network must be 2.4 GHz, a dual-band one's 2.4 GHz side included, and
whoever else is on it can reach the link. `--forget-wifi` takes it off the
badge again.

With two uConsoles on the same Wi-Fi, badge app 1.6.0 uses the `hog-…`
network name saved during USB pairing to find yours. This works even with
`--badge-ap off`. On reconnect the badge tries its last address once.
If another uConsole has taken that address, its current badge keeps working
and yours searches again. The badge waits for the matching greeting before
it saves the address, takes the sleep setting or sends a button press.
With the access point off, the Network row in the uConsole's `F5` panel
shows the paired name. The name is public. Anyone on the shared network
can read it.

Update hog on the uConsole and run `tools/badger_install.py --run` with
the badge on USB to use paired discovery. A badge with only a shared
network configured still uses the original broadcast. To use a particular
host, including one running an older hog, set
`tools/badger_install.py --host ADDRESS`. That address takes precedence
over paired discovery. Use `--host ""` to go back to automatic discovery.

### Badge buttons

The badge starts with the three-eyed pig, the app's version and the
network it is looking for. The pig sits still on e-paper. The first
picture from hog replaces it. A badge that wakes
on its clock for one picture skips the start screen and keeps the picture
it shows. The same mark is the app's icon in the Badger OS launcher and
stands in the menu's About page.

The bottom row of the picture names A, B and C above the buttons. The top
row holds what hog has to say, the clock, and beside it the two batteries:
the badge's own and that of the computer hog runs on.

| Top row | Means |
| --- | --- |
| `badge 87%` | The badge's battery, as a lithium cell's charge at the voltage the badge measures on itself: an estimate, good to about a tenth |
| `badge 2.9V` | A battery under 3.3 V is no lithium cell (two AAA cells are 3.2 V new and 2.2 V nearly empty): its voltage is the level |
| `badge USB` | The badge runs from its USB socket |
| `hog 70%`, `hog 70%+` | The uConsole's battery, as its terminal shows it; `+` while it charges |
| `!` after a level | Low: 15 % or less and not charging, or under 2.4 V |
| `B87% H70%` | The same as a letter each, when hog has more to say than fits beside the words |

A badge with an app older than 1.5.0 does not say what feeds it and shows
hog's battery only; a computer without a battery shows the badge's only.

| Button | Does |
| --- | --- |
| UP / DOWN | Change the selected value, or move the selection. Held, they repeat and step faster |
| A | Select what UP / DOWN change (shown in the bottom row), or open what is selected |
| B | The view's own action: LIVE / PANO, seek or mute, list / map, scan |
| C | The menu. Held for a second: redraw the display cleanly |
| A and C together | Leave the app (Badger OS's own shortcut) |

UP and DOWN act when pressed, A, B and C when let go; A and B held longer
than that act all the same. The display takes one second to change, four
for a clean redraw, and the app can do nothing else meanwhile: a button
tapped in that time is noted by an interrupt and acts when the display is
done. The LED blinks when a press was taken.

| View | UP / DOWN change | A | B |
| --- | --- | --- | --- |
| Spectrum (LIVE) | tune by one step, jump 20 MHz, gain | next of those | PANO |
| Panorama | tune the cursor, band, gain | next of those | LIVE |
| FM audio | tune 0.1 MHz, jump 1 MHz, volume | next of those | seek / stop |
| AM and NFM voice | tune 6.25 kHz, jump 1 MHz, volume, squelch | next of those | mute |
| USB, LSB and CW audio | tune 1 kHz, jump 100 kHz, volume, squelch | next of those | mute |
| Aircraft list | the highlighted aircraft | its details | map |
| Aircraft map | the highlighted aircraft | its details | list |
| Airband listening | 25 kHz channel, 8.33 kHz channel, volume, squelch | next of those | scan / next |
| Wi-Fi networks | the highlighted network | its details | scan again; on a receiver that hops, hold its channel / hop again |
| Bluetooth | the highlighted device | its details | restart a scan that failed; on the C5, hold the channel / hop |

The Wi-Fi list names each network with its frequency, level, security and
stations, strongest first as the terminal lists them; a network's details
are what the terminal's own details panel says about it. It is the
session's view when the session is in Wi-Fi mode (the AC1200 as the
receiver). Where a card scans beside the tuned receiver, or the C5 keeps
its last survey, "Wi-Fi networks" in the menu opens the list as a page of
the badge's own: the receiver stays where it is, B orders another scan,
and choosing any other view leaves the page. The Bluetooth list is the
session's Bluetooth mode: the advertisers the card's own controller hears,
or the packets the C5 catches, with name or address, level, age and what
is advertised. Analog video has no view on the badge: its picture names
the mode and points at the menu.

The menu (C) switches between the views the session has, including USB,
LSB and CW audio when an AIO receiver is available. In a session with
multiple receivers, its **Receiver:** rows select the AIO, C5 or AC1200
directly and mark the active one with a star. Selecting one uses the same
handoff as the terminal's F3 key, restoring that receiver's settings and
closing the badge's local Wi-Fi page or details.

The menu also starts and stops airband listening in aircraft mode, sets
the map range, toggles peak hold,
automatic gain, pause and the uConsole's mute, and holds the badge's own
settings:

* **Picture every** 1 s, 2 s, 5 s, 15 s or 1 min. A picture is sent only
  when it differs from the one on the display, and a button is answered at
  once whatever the interval. Changes to the receiver, mode, tuning,
  gain, pause or audio controls at the uConsole also request a picture
  promptly. If the display is busy, it finishes that update and then gets
  the newest state. Spectrum data and automatic seek or scan steps keep
  the chosen interval. In aircraft mode `SCAN 30s` shows the configured
  dwell. The terminal carries the live countdown.
* **Sleep between pictures** off, 1, 5, 15 or 60 min. A minute after the
  last button the badge switches off, wakes on its clock for one picture
  that many minutes later, to the second, and switches off again; any
  button wakes it and keeps it connected for another minute. The picture
  stays on the display while it is off. The badge keeps the setting in
  `/state/spectrumhog.json`, because switching off forgets everything
  else, and a hog started later takes it over from the badge. A wake that
  finds no hog replaces the picture once with "No link to hog", the
  reason, and as its last line "Asleep; trying again every N min. Any
  button wakes it."; then it goes on sleeping and trying, so a stopped hog
  does not leave a stale picture up or the radio on. Switched off in the
  menu while the badge sleeps, the setting is off from the badge's next
  wake: it stays up and says so when it loses the link.
* **White background** for black on white.
* **Refresh the display** for a slow, clean redraw. hog also does one by
  itself every five minutes.
* **About**: the mark, the versions of hog and of the badge's app, the
  receiver, the badge's address and whether the link runs on hog's own
  network or a shared one, Wi-Fi level, both batteries (the badge's with
  its voltage) and how long the last picture took.

The volume is the uConsole's, since that is where the sound is. The map
needs the receiver's position (GPS, or `--receiver-lat` and
`--receiver-lon`), as in the terminal. The tuned frequency, mode and gain
are the session's: the terminal follows what the badge changes, and the
badge follows the terminal.

### In hog's terminal

`F5` (last in the Session group of the feature menu) opens the badge panel:

| Row | Says |
| --- | --- |
| Link | `connected for 12 min over hog's own network` (or `a shared network`); `asleep, back at 12:34:20` after the badge said goodbye until its next picture, and `asleep, and 5 min late` when it did not come back; `waiting for the badge on port 47873` before any badge, `lost 3 min ago` after one |
| Badge | Its address, the app's version and the firmware's, as it last greeted hog |
| Signal | The Wi-Fi level the badge reports with each picture; `weak` from -85 dBm down, where the link was seen to drop |
| Battery | `on USB power`, a lithium cell's charge with its voltage, or the voltage of a battery that is none; `low` as on the badge |
| Pictures | How many the badge has shown, how long the last took, and how many button events it sent |
| Network | `hog-... on wlan0, channel 6`, or why hog's network is not on the air: the words the log has, without a search for them |
| Picture, Sleep, Display | The badge's settings, with the keys that change them |

| Key | Does |
| --- | --- |
| `b` | Starts the link, or stops it: hog stops listening, its network goes off the air and a radio taken from a network goes back to it. `--badge` is the same start made with the session |
| `p` | Picture every 1 s, 2 s, 5 s, 15 s or 1 min |
| `s` | Sleep between pictures: off, 1, 5, 15 or 60 min. The badge is told at once when connected, at its next wake when asleep |
| `w` | White background |
| `r` | A clean redraw with the badge's next picture |

These are the settings of the badge's own menu, and either place changes
them. The picture interval, the white background and the map range are
kept in `~/.config/spectrumhog/badge.json` and a later session starts with
them; the sleep setting is kept by the badge, as before. A panel opened
while the link is off says so, and how to pair a badge when none is.

While the link runs, the header shows the badge beside the uConsole's own
battery: `BADGE 87%`, `BADGE USB` or `BADGE 2.9V` for what feeds a
connected badge (marked when low), `BADGE asleep`, and `BADGE --` when no
badge is connected or one is late. It uses room that is going spare: a
bar too narrow for it keeps its mode keys and shows the watts, or nothing
of the badge, instead. A notice in the terminal says when the badge
connects, when one that was in use goes to sleep (not at every wake for a
picture), when the link is lost and when a sleeping badge does not come
back; the log has every event. About (`F4`) names the link in a line.

### When it does not connect

| The badge says | Meaning |
| --- | --- |
| Not paired with hog | `WIFI_CONFIG.py` holds neither hog's network nor a shared one: run the installer |
| No link to hog: hog's network hog-... is not on the air | The badge looked twice and did not hear it. hog is not running with `--badge`, or its log (`l`) says why the network was not started: most often the radio is on another network (`--badge-ap`) |
| No link to hog: Wi-Fi: hog's network hog-...: wrong password; install again | The uConsole's network was made anew (`--new-network`, or another uConsole): pair the badge again |
| No link to hog: Wi-Fi: wrong password / network ... not found / connection failed | What the radio reported about the shared network, which must be 2.4 GHz |
| No link to hog: no hog found on this network | On the shared network, no answer to the search: hog is not running with `--badge`, a firewall drops UDP 47873, or the access point keeps wireless clients apart. `tools/badger_install.py --host ADDRESS` names hog's address and skips the search |
| No link to hog: paired hog hog-... not found on this network | Check that `spectrumhog --badge` is running on the paired uConsole. With the badge on USB, `tools/badger_install.py --info` checks the pairing. An older hog needs an update or an explicit `--host ADDRESS` on the badge |
| No link to hog: hog at ... does not answer ([Errno 104] ECONNRESET) | The uConsole is reached and refuses: nothing listens on TCP 47873 there. hog is not running, or not with `--badge` (the badge's firmware reports a refused connection as a reset) |
| No link to hog: hog at ... does not answer, with any other reason | No answer at all from that address: a firewall drops TCP 47873, or the address is not hog's |
| No link to hog: OSError: ..., MemoryError: ... or another error's name | A fault in the badge's own firmware or app, named as MicroPython names it. The app tries again every two seconds as with any lost link; it does not end and drop the badge into the launcher |
| (the installer) the badge takes no input on USB | The badge is on USB and its firmware stands still: press RESET on its back and run the installer again |

| hog's log says | Meaning |
| --- | --- |
| Badge network hog-... on wlan0, channel 6 | The network is on the air |
| Badge network not started: wlan0 is on "..." (--badge-ap wlan0 takes it) | The radio is on a network and was left there; hog's starts when the radio is free, or at once with that option |
| Badge network hog-... on wlan1 paused: wlan1 is in use by this session | A scan, the Wi-Fi receiver or Bluetooth has the card. The network comes back when the card has been free for six seconds; until then a shared network is how the badge connects |
| Badge network not started: no badge is paired | Run the installer with the badge on USB |
| Badge network not started: wlan0 is switched off / cannot be an access point / ... | What NetworkManager reports about the radio |
| Badge network: needs python3-dbus | `sudo apt install python3-dbus` |
| Badge network hog-... on wlan0 ended | Wi-Fi was switched off or another network was chosen while hog ran |

The badge panel (`F5`) has the same on its Network row, as the state the
network is in now.

A failure is retried every two seconds and named on the display only after
ten, so a brief drop leaves the last picture up. `tools/badge_probe.py`
runs a session without the terminal UI, with hog's network as hog itself
would start it, and prints what the badge does:

```sh
tools/badge_probe.py --demo --seconds 60     # synthetic radio
tools/badge_probe.py --seconds 120           # AIO v2, LIVE at 98 MHz
tools/badge_probe.py --demo --ap wlan0       # hog's network on wlan0 for the run
```

[Back to the procedure index](#find-a-procedure)

## ELRS drone setup and telemetry

**Remove the props. Verify AETR and AUX1-high arming before connecting.**

Press `F8` for the Air65 II Champion bench-link panel. Use
`spectrumhog --demo --elrs` to inspect it without hardware.

With an external 2.4 GHz ELRS transmitter and compatible bidirectional CRSF
bridge, `--elrs-port PATH` configures binding and telemetry. The panel opens
the bridge only when you press `c`; `b` requests transmitter binding and `d`
disconnects. Output stays at minimum throttle with all auxiliary channels
low.

For the RadioMaster Pocket Crush, select `--elrs-transport pocket-usb` with
`--elrs-port /dev/serial/by-id/POCKET_DEVICE`. This uses one cable to the top
USB-C data port and requires custom EdgeTX CRSF trainer firmware; joystick
mode does not provide trainer input. The Pocket path sends only the fixed
bench channels at 50 Hz, uses 115200 USB line coding and leaves binding to the
handset. Verify a physical hold-to-enable trainer switch and ARM ownership:
low AUX requests do not override every model's physical ARM switch. Preview
it with `--demo --elrs --elrs-transport pocket-usb`. See the
[firmware review and setup recipe](#pocket-usb-bench-checks) before hardware
bring-up. Host writes and optional telemetry do not prove trainer acceptance.

The C5 and AC1200 chips can transmit their supported Wi-Fi/Bluetooth signals,
but their current project interfaces cannot transmit ELRS. The stock drone
also lacks the sensing needed for reliable automatic takeoff and landing;
this feature does not arm or fly it. `--demo` rejects a real ELRS serial port.

[Back to the procedure index](#find-a-procedure)

## Pocket USB bench checks

**Props off.** This optional path requires the pinned development branch
and both patches in `patches/edgetx-pocket-usb/`. The host checks do not
establish trainer acceptance or safe takeover on hardware.

Use a separate checkout. The commands below do not flash anything. Set
`HOG_CHECKOUT` to this repository and `POCKET_TOOLCHAIN` to the **bin directory**
of Arm GNU Toolchain 14.2.Rel1 for the build host. The source enforces compiler
version 14.2.1. CMake 3.21 or later, a native C++ compiler, Python 3 with venv,
Git and Make are also required. The published snapshot's instructions point
at `radio/src`; this tree actually uses its repository root as the CMake
entry point.

The local aarch64 build used the official
[Arm 14.2.Rel1 archive](https://developer.arm.com/-/media/Files/downloads/gnu/14.2.rel1/binrel/arm-gnu-toolchain-14.2.rel1-aarch64-arm-none-eabi.tar.xz),
SHA-256 `87330bab085dd8749d4ed0ad633674b9dc48b237b61069e3b481abd364d0a684`.
Choose the matching host architecture when rebuilding elsewhere. Python
dependency versions are pinned in
`requirements-build.txt`.

```sh
HOG_CHECKOUT="$PWD"
cd "$(mktemp -d)"
POCKET_TOOLCHAIN=/path/to/arm-gnu-toolchain-14.2.rel1/bin
git clone https://github.com/RCSIM-Git/edgetx-crsf-vcp-fullduplex.git pocket-edgetx
cd pocket-edgetx
git checkout --detach 4fc6a0c5c9460d0e41449eefb19dcc1ecfab1365
git submodule update --init --depth 1 \
  radio/src/thirdparty/FreeRTOS radio/src/thirdparty/AccessDenied \
  radio/src/thirdparty/stb radio/src/thirdparty/uf2
git apply --check "$HOG_CHECKOUT/patches/edgetx-pocket-usb/0001-harden-crsf-trainer.patch"
git apply "$HOG_CHECKOUT/patches/edgetx-pocket-usb/0001-harden-crsf-trainer.patch"
git apply --check "$HOG_CHECKOUT/patches/edgetx-pocket-usb/0002-stable-usb-mode-enum.patch"
git apply "$HOG_CHECKOUT/patches/edgetx-pocket-usb/0002-stable-usb-mode-enum.patch"
python3 "$HOG_CHECKOUT/patches/edgetx-pocket-usb/verify_parser.py" "$PWD"
python3 "$HOG_CHECKOUT/patches/edgetx-pocket-usb/verify_usb_mode.py" "$PWD"
python3 -m venv --system-site-packages .build-python
.build-python/bin/python -m pip install \
    -r "$HOG_CHECKOUT/patches/edgetx-pocket-usb/requirements-build.txt"
cmake -S . -B build-pocket \
  -DCMAKE_BUILD_TYPE=Release -DPCB=X7 -DPCBREV=POCKET \
  -DHELI=NO -DGHOST=NO -DPXX1=OFF -DPXX2=OFF \
  -DPython3_EXECUTABLE="$PWD/.build-python/bin/python" \
  -DARM_TOOLCHAIN_DIR="$POCKET_TOOLCHAIN"
cmake --build build-pocket --target firmware --parallel 2
git rev-parse HEAD
git submodule status
sha256sum "$HOG_CHECKOUT"/patches/edgetx-pocket-usb/*.patch
find build-pocket -name firmware.bin -exec sha256sum '{}' \;
.build-python/bin/python -m pip freeze > build-pocket/python-packages.txt
```

### Restoration and physical checks

1. With aircraft power disconnected, record the Pocket's installed EdgeTX
   version/options, internal ELRS version, SD version and USB identity. Record
   the Air65 flight-controller target, board/IMU revision, firmware, channel
   map and ARM assignment separately. Verify the physical device before any
   host connection; the C5 and aircraft USB ports are different devices.
2. Back up the entire SD card, including `RADIO` and `MODELS`, and read/save
   recoverable firmware with a compatible Companion/bootloader workflow before
   modifying anything. Retain the exact known-working Pocket binary and its
   hash. Verify the backup can be opened and keep an untouched copy. The
   [EdgeTX bootloader guide](https://manual.edgetx.org/installing-and-updating-edgetx/update-from-an-earlier-version-of-edgetx-using-the-bootloader)
   describes USB Storage backup and firmware restore. For rollback, restore
   the known-working firmware for the Pocket target, then the matching saved
   radio/model/SD files; newer settings may have been migrated. Recheck sticks,
   switches, endpoints and failsafe after restoration. Do not overwrite the
   only pre-update copy.
3. After verifying the backup and exact target, install the reviewed
   candidate in a separate, explicit hardware
   session. Use the top USB-C data
   port near the antenna. Set the radio USB mode to **USB Serial (VCP)**,
   then **SYS -> Hardware -> Serial Port -> USB-VCP = CRSF Trainer**. Set
   **Model Setup -> Trainer -> Mode = Master/CRSF** afterwards. The serial
   selection makes that model trainer mode available. Keep internal and
   external RF disabled during the first channel-monitor checks.
4. In **SYS -> Trainer**, explicitly map Ail/Ele/Thr/Rud to host channels
   1/2/3/4, choose replacement (`:=`) and check weights, inversion and
   calibration. Start from verified zero center offsets for this digital
   source. **Do not press Cal while this host's minimum-throttle pattern is
   active:** it would treat the low throttle value as the center. If existing
   offsets cannot be established, stop and complete a separate RF-off
   centered-source calibration before using trainer authority. The
   [Trainer menu reference](https://manual.edgetx.org/bw-radios/radio-settings/trainer)
   explains the mapping, weight and calibration fields.
5. Assign an enabled **Trainer / Axis** special function to a verified
   physical momentary hold switch. Releasing it must return all four primary
   inputs to the pilot even while the host writes. Keep ARM on its verified
   physical switch. Do not select **Trainer / Chans** for this setup: it
   replaces all output channels, including AUX. These function choices are
   described in the [special-functions reference](https://manual.edgetx.org/bw-radios/model-select/special-functions).
   Audit other special functions and mixes for trainer sources. Low AUX bytes
   in the host stream do not disarm a model whose AUX remains local.
6. With RF still disabled, inspect the channel monitor while holding/releasing
   trainer enable. The fixed stream provides neutral axes and low throttle;
   no host sweep is supplied. Verify receiver channels again with props
   removed before enabling RF bench work. Bind/configure ELRS on the handset.
   Return USB-VCP to **CLI** before any later internal ELRS USB passthrough
   update; CRSF Trainer occupies that serial function.
7. Measure takeover during output, stopped frames with USB open, host exit,
   freeze/kill, unplug, corrupt frames, telemetry loss and explicit reconnect.
   Observe actual throttle and ARM after each failure, including when the
   pilot's throttle is above minimum. Test RF loss separately. A warning
   sound alone does not establish the resulting channel values.

Disconnect stops trainer packets. It does not land the aircraft.

[Back to the procedure index](#find-a-procedure)

## Layout

| Path | Contents |
| --- | --- |
| `firmware/` | ESP-IDF project for the ESP32-C5, derived from [ESPsoup firmware](https://github.com/pit711/espsoup-firmware) and [ESP-SDR](https://github.com/ESPARGOS/esp-sdr) (GPL-3.0), reduced to the C5 target, plus SPECTRUMHOG additions in `firmware/main/hog/`. |
| `hog/` | The uConsole terminal UI, AC1200 Linux Wi-Fi and AIO v2 RTL-SDR backends, plus the C5 serial client (Python 3, pyserial, numpy). |
| `badger/` | The MicroPython app for a Pimoroni Badger 2040 W used as a second, e-paper head, and its icon. |
| `tools/` | Bench scripts, capture helpers, the offline UI audit (`ui_audit.py`), the badge installer and link probe (`badger_install.py`, `badge_probe.py`), the logo's picture files (`make_logo.py`) and the optional AIO v2 desktop power controls. |
| `docs/` | This manual, its terminal screenshots and the transparent project logo. |
| `wiki/` | The [field guide](../wiki/Home.md) for a first session. |

[Back to the procedure index](#find-a-procedure)

## Checks

[Procedure index](#find-a-procedure) · [Troubleshooting](#troubleshooting) · [Repeatable checks](#repeatable-checks)

### Offline checks

From the checkout, run `./tools/check.py`. It checks the host, firmware
harnesses and a 124×27 demo without opening a receiver. It uses
`.venv/bin/python` when available and otherwise the Python interpreter
running the script. To narrow a failure, run one check at a time.

| Check | Command |
| --- | --- |
| Python host | `./tools/check.py host` |
| Firmware on the host | `./tools/check.py firmware` |
| Synthetic terminal frame | `./tools/check.py demo` |
| Guide links, installation examples and generated keys | `./tools/check.py host 'test_*reference.py'` |
| CLI options and compact help | `./tools/check.py host test_cli.py` |
| Map captions, arrows and crowded layout | `./tools/check.py host test_ui_audit_tool.py` |
| Installed links and pictures | `./tools/check_guides.py /usr/share/doc/spectrumhog` |

**Check the skip count.** The firmware tests compile C on the host.
Check `command -v cc` and `command -v node` in the same shell. The
video and GFSK demodulator test also needs Node.js. The hidden
[GTK checks](#aio-v2-desktop-power-controls) run separately in a
desktop session. Quote filename patterns as shown above
so the runner gets the whole pattern.

The Debian builder runs `./tools/check_guides.py` against the staged
files. For hands-on checks see [compact navigation](#repeatable-checks),
[watchlists](#aircraft-search-and-watchlist), [display](#warhog-display-standard)
and [trigger checks](#live-trigger-and-frozen-trace-checks).

`tools/ui_audit.py` draws every view and panel of each receiver from fixture
state at eight terminal sizes without opening a receiver. Run
`/usr/bin/python3 tools/ui_audit.py --list` for the current names.
The audit saves each frame as plain text and reports clipped and
overlapping text by call site. The summary counts cuts to fields
joined by ` | ` separately.

```
/usr/bin/python3 tools/ui_audit.py                         # frames and report.txt in a new temp dir
/usr/bin/python3 tools/ui_audit.py --sizes 60x27 --only 'acm/*'
/usr/bin/python3 tools/ui_audit.py --sweep                 # main views at 160 sizes, for crashes
/usr/bin/python3 tools/ui_audit.py --contrast              # also list text below 4.5:1
/usr/bin/python3 tools/ui_audit.py --show acm/WIFI/stations ENTER   # one frame in this terminal
```

### Hardware checks

**C5.** After [flashing firmware 0.2.0](#build-and-flash), close other
serial clients. Use the [port you found](#choose-a-receiver) to check
diagnostics, LED restoration, single-channel scans on both bands and
spectrum acquisition after scanning.

```sh
/usr/bin/python3 tools/c5_radio_check.py --port /dev/ttyACM0
```

This receive-only bench check does not flash the board and restores its
original LED state when finished.

`tools/badge_probe.py` serves a Badger 2040 W from a session without the
terminal UI and prints each connection, picture (with the time the e-paper
took) and button; `--demo` needs no receiver, and `--ap` names the radio
for hog's own network or switches it off. The suites above run the badge's
own app against the server with a stand-in for its hardware, and hog's
network against a stand-in for NetworkManager.

For the AIO v2, close other SDR clients, list the receiver, and run a bounded
live view. Replace `YOUR_SERIAL` with the receiver's exact USB serial from
the list; use shell quotes if it contains spaces:

```sh
spectrumhog --list-devices
spectrumhog --radio aiov2 --serial YOUR_SERIAL --frequency 98.0 \
  --frames 60 --size 124x27 --dump /tmp/hog-live.txt
```

Inspect the saved frame for a connected receiver and a spectrum. A completed
frame count alone is not an acquisition check: the app keeps drawing while
waiting for absent or disconnected hardware. See [AIO validation](#hardware-validation).

To watch the automatic gain loop, AFC and the reference-error estimate on a
live channel without the UI or a sound device, stream it for a few seconds
with the bench probe; it prints the tuner gain, ADC peak, clipping, SNR,
carrier offset, AFC and ppm vote per 100 ms block:

```sh
/usr/bin/python3 tools/rf_probe.py --mode FM 98.0
/usr/bin/python3 tools/rf_probe.py --mode AM --seconds 8 126.125
```

### Dump a frame

To check the display from a script, use `--frames` to stop after a
fixed number of redraws and `--dump` to write the last screen as text.
This example works from any directory with the package installed.
From a checkout, replace `spectrumhog` with `/usr/bin/python3 -m hog`.

```sh
spectrumhog --demo --frames 12 --size 124x27 --dump /tmp/hog-frame.txt &&
    cat /tmp/hog-frame.txt
```

Look for `DEMO` and `PEAK` in the 27 rows. The synthetic peaks vary.
This text file holds **one screen**. To save samples, use the
[I/Q capture panel](#check-an-iq-recording). On real hardware a frame
can show the receiver still waiting for USB. [Check the contents](#hardware-checks)
before treating a completed run as evidence of reception.

`--frames` takes a positive count. `--fps` takes a finite, positive frame
rate (12 by default). `--size` uses columns first, at least `40x12`.
Without `--frames`, both input and output need a terminal. `--dump`
alone saves the screen when you quit.
If an interactive terminal shrinks below 40x12, hog shows a resize prompt
and keeps the current view and open panel. Resize it to resume the display,
or press `q` or Ctrl-C to quit. Other keys are ignored while the panel is hidden.

## Repeatable checks

[Logo](#logo-and-about) · [Aircraft](#aircraft-search-and-watchlist) · [Display](#warhog-display-standard) · [Trigger](#live-trigger-and-frozen-trace-checks) · [Performance](#host-performance) · [Illustrations](#recreate-the-illustrations)

Run `./tools/check.py` and `git diff --check`. Review the fixed text and
colour fixtures for intentional changes. Run the offline audit below and
check the report for crashes and cut fields. The audit uses synthetic state.

```sh
.venv/bin/python tools/ui_audit.py --sizes 40x12,80x24,124x27
```

For a keyboard check, start `.venv/bin/python -m hog --demo` in a terminal.
The demo uses the C5 profile. Use the offline audit for the other receivers.

1. At 40×12 open `/`. The Spectrum menu shows four actions and a full
   explanation. Use Left to reach Session and End to select Quit. Press
   F7, type `log` and press Esc. The selection returns to Quit. Press Esc
   to close the menu.
2. From the main view press F7, type `log` and press Enter. The event log
   opens. Esc returns to the receiver. Typing `q` in search finds Quit.
   It takes Enter to run the selected result. At 124×27 click Decoders
   in the header. Check that the menu opens on Decoders and reception
   stays in the same mode. Click F7 Find on the menu, type `log`, then
   click Help and Back. Check the query still reads `log`. Click Back
   again to return to Decoders. Close the menu and click Find in the header.
3. In LIVE press `h`. Check that the first command is `3` for Live
   spectrum. Press Shift-Tab. Notes should be in view. Widen the terminal
   to 124 columns and check the column indicator. Tab wraps to the first
   section. Esc returns to the previous view. F10 exits.
4. In the audit frames, check `aio/PANO` for the whole PANORAMA title
   and sweep rate, `aio/FM` for tuning and pause hints, and `ac/WIFI+features`
   for at least three action rows. Check `aio/LIVE+find` for the selected
   result, its group and its main-view shortcut. Compare `acm/WIFI` and
   `ac/BLE` at 40 and 124 columns. Long names should end in `…` until
   the full name fits.
5. At 40×12 compare `c5/BLE` and `c5/BLE+page`. Down or one wheel step
   moves from rows 1–3 to 4–6. The header and channel line both show 2402 MHz. At 80×24
   check the last channel and age beside each packet count.
6. In `aiow/LIVE+offline`, `c5/PANO+offline` and `aio/FM+offline`, check
   for OFFLINE and the retained peak wherever a plot fits. At 40×12
   check for the USB error even with the Wi-Fi companion. At 124×27
   check that transfer rates and temperature disappear. Compare
   `acm/WIFI+offline` with `acm/BLE+offline`. The Wi-Fi hop and rates
   should disappear while the separate Bluetooth controller still
   shows LISTENING.
7. Check `aio/TETRA` at 40×12 for both the SYSINFO counts and `f MHz`.
   Compare `aio/TETRA+find` and `aio/TETRA+entry`. Searching for `f`
   and pressing Enter should open frequency entry and keep TETRA selected.
8. Compare `c5/LIVE+find-edit`, `+help-find`, `+help-no-match` and
   `+log-find`. In F7, type `log` and press Left. Check the cursor between
   `o` and `g`. In help press `/` and type `receiver`. Step through the
   matches with Tab and Shift-Tab. Resize across 110 columns and check
   that the same occurrence stays highlighted. In the log, search for
   `UI:`, press Esc and then End to see the latest events.

### Checking Sarge

Run `./tools/check.py host test_sarge.py`. Compare `+sarge-arrival` with
`+sarge-visit` for the mosaic and the finished picture. At 124×27 in
Foot with 10×22 pixel cells, expect a 15×7 visit and a 20×9 care
window. The offer of tea takes two lines above the square. Check the
header and status bars, then compare the single-ink face in Foot and
text mode. At 80×24 press `l` from Classic. In `+sarge-close` check
that the bubble lifts one row and settles back without moving the frame.
Click the words in care, then the picture. Only the picture should
earn an ear scratch.

Compare `+sarge-left`, `+sarge-right` and `+sarge-far` at 124×27 in
pixels and text. Look for “Honk.” near the pig, a short point aimed
at him and two intact bottom corners. At 40×12 the point should come
from the left edge of the bubble. In `+sarge-ear` the pointer should
follow his head as the heart rises.
Compare `+sarge-nap`, `+sarge-sniff` and `+sarge-fedora` at 40×12. Look
for the closed eye under the Z, the smaller `oo` and the full tilted
brim. In `+sarge-moonwalk` check the bright step under the right
hoof at 124×27. At 40×12 in text mode he lifts a foot instead.
In `+sarge-hunt` look for all three patches in the bottom bar. In
`+sarge-latched` check the trigger threshold above the pig.

Compare `+sarge-joke`, `+sarge-breath` and `+sarge-punchline` at 40×12.
The cable gets labelled, the bubble and its point disappear, then
the other end gets a word in. The picture stays put. In the demo,
leave `O` open for a minute. Look for varied pauses between remarks.
Press `e` during a setup. The ear scratch should replace the joke
immediately and the punchline should stay gone.

At 40×12 check that `+sarge-visit` shows both `O` and Esc above Pink
Noise. Compare `+sarge-name` and `+sarge-intro` for a new name and
its punchline. The name below the picture should stay put through both.
Check that `n Nap` and `N Name` both fit. Compare `+sarge-help` with
`?` then Shift-Tab in care. All four rows should fit. Try opening help
halfway through a name, wait ten seconds and press Esc. He should finish
the introduction where he left off.

```sh
.venv/bin/python tools/ui_audit.py --only '*+sarge*' --sizes 40x12,80x24,124x27
SPECTRUMHOG_SIXEL=1 .venv/bin/python tools/ui_audit.py --show c5/LIVE+sarge-close
SPECTRUMHOG_SIXEL=1 .venv/bin/python tools/ui_audit.py --show c5/LIVE+sarge-ear
SPECTRUMHOG_SIXEL=0 .venv/bin/python tools/ui_audit.py --show c5/LIVE+sarge-fedora
```

With a temporary `XDG_CONFIG_HOME`, open `.venv/bin/python -m hog --demo`.
Let Sarge arrive and click his bubble. Press `f`, `p`, find the truffle,
then press `l`, `v` and F10. Check `spectrumhog/sarge.json` in the
temporary directory for chow 5, spirit 5, energy 3, bond 1, tin 1,
look 1, visits false and the name you saw. Launch again using the same
directory. Press `O` and check for the same name, Rose and quiet visits.
Press `N`, let him finish the joke and restart again. Check the new name
stuck. Press `s` and check that he eats the saved truffle. Repeat with
`SPECTRUMHOG_SIXEL=0` for text.

Open two demos using the same temporary directory. Leave the first
on the main view. In the second, press `O`, draw a name with `N` and
turn visits off with `v` if still on. Let an existing visit finish.
The first window should stay quiet. Press `O` there and check for the
new name and quiet setting. Turn visits back on and close care in both
windows. Leave them idle for four minutes and check that visits resume.

Point both demos at the same fresh `XDG_CONFIG_HOME`. Press `O` in
both before feeding him with `f` in one and pressing `n` in the other.
Press `?` then Shift-Tab in each. Both should show chow 5, energy 5
and bond 1. Close help. Hunt with `p` in the first window and find
the truffle. Press `s` in each window. Only one should get a snack.
Check both summaries again, then quit and relaunch. Before and after
restart, expect an empty tin, spirit 5, energy 5 and bond 1 with no
RAM warning.

The bundled scenes need only NumPy. To verify the original poses, build
the sampler with a C++17 compiler and a local checkout of
[SGTWARHOG at ef7dc21](https://github.com/0ct0sec/SGTWARHOG/tree/ef7dc21c50fb00749de50939baf09f568737d6e5).
Run `.venv/bin/python tools/import_sarge.py /path/to/SGTWARHOG --check`.
Omit `--check` to rebuild `hog/data/sarge.npz`.

### Logo and About

Run `./tools/check.py host test_logo.py` and
`.venv/bin/python tools/make_logo.py --check` to check the source drawing,
terminal layouts, animation loop, badge artwork and both guides' shared SVG.
If a copy is stale, run `.venv/bin/python tools/make_logo.py` and check again.
Start the demo at 40×12 and check for the complete name, receiver and
version. Shrink to 20×6 and check for `40x12` and `q quit`. Enlarge the
terminal to resume.

At 80×24 or larger, try both runs below. In each, press `F4` and watch
the rings for four seconds. The lettering and snout should stay still.
Press `F9` to check the next theme, then Esc and `F10`. The second run
forces the text path. Both runs save the F9 choice in a temporary directory.

```sh
(
    config=$(mktemp -d /tmp/spectrumhog.XXXXXXXX) || exit 1
    trap 'rm -rf -- "$config"' EXIT
    export XDG_CONFIG_HOME="$config"
    .venv/bin/python -m hog --demo --theme warhog
    SPECTRUMHOG_SIXEL=0 .venv/bin/python -m hog --demo --theme warhog
)
```

### Aircraft search and watchlist

Run these checks from the desktop launcher's checkout.

```sh
./tools/check.py host 'test_aircraft*.py'
.venv/bin/python tools/ui_audit.py --sizes 40x12,80x24,124x27 \
    --only 'aio/ADSB*+find-aircraft' --only 'aio/ADSB*+watch*' --only 'aio/ADSB*+history*' \
    --only 'aio/ADSB*+military*'
```

In the frames, check that `sample1` finds eleven matches, the second is
selected, and the watched list and map show one of thirty. In the
[operator controls](#find-and-watch-aircraft), try
`F` then Tab with no traffic. Save a spare address, quit with F10, and
check it appears on the next launch. Remove it with `*`. With traffic,
watch a received address and check the next live arrival in `l`. Rewind
over it twice and check the log still has just one arrival.

The [military filter](#military-aircraft) fixtures show two of thirty.
Check for `MIL` beside `SAMPLE0` and `SAMPLE3`, the star on the first
and the emergency on the second. Both should appear in history.
Enter on the first should show `Military flag: readsb DB` even at 40×12.

In the history frames, `F` then `early` and Right should find both
`EARLY1` from VDL2 and `EARLY2` from the lower ACARS preset. The watched
history shows just `@SP-XYZA`. Enter on that result should show replay
at 130.025 MHz while the live receiver stays at 1090 MHz. At 40×12 check
that the live alert appears below the replay status. Press `\` to
return to live. Try `H` after a fresh start and check that recordings
from the previous run are gone.

The aircraft tests also check that toggling a partial match twice keeps
the same address selected, even when another result matches exactly.
At 40×12 only the four visible rows of a 500-result list need formatting.
Two simultaneous saves must leave one complete watchlist on disk. The
other session should report a busy or changed list and keep its own view.

### WarHog display standard

The [panorama](warhog-sweep.png) and [isometric history](warhog-isometric.png)
show the C5 demo in Foot at 2560×1440. The palette and default
live in `hog/theme.py`. A saved F9 choice in `~/.config/spectrumhog/theme`
or its XDG equivalent takes precedence. The tests check a fresh start
without a saved theme. Preview WarHog without changing that choice.

```sh
./tools/check.py host test_theme.py
./tools/check.py host test_widgets.py
./tools/check.py host 'test_spectrum*.py'
./tools/check.py host test_isometric_ui.py
./tools/check.py host test_graphics.py
./tools/check.py host test_sixel.py
./tools/check.py host test_ui_baseline.py
.venv/bin/python -m hog --demo --theme warhog
```

Check the coral selection and cream outline. In Foot, check that the
fill meets the outline at steep edges. Toggle `p` and check that the
thinner line follows held peaks. Watch for blank flashes when bursts
change the picture. The launcher loads the pixel and text paths from
`hog/widgets.py`, `hog/graphics.py` and `hog/screen.py`. Repeat with
`SPECTRUMHOG_SIXEL=0` to check the eighth-block trace and half-block
waterfall. In both cases the plots should line up above one MHz axis.
Moving the cursor changes the reading on the waterfall divider.

In Foot, let the waterfall fill. Look for three-pixel stripes and the
same fine frequency detail as the trace. The `HI` to `LO` key should
show the full fill gradient. Pause with Space and check that the ages
advance while the stripes stay put. Resize, adjust the range with
`[` and `]`, then press `z` for automatic range. Check that the colours
track both plots and the oldest label follows the last visible sample.
Open and close the menu over the waterfall, then resume with Space.
The spectrum tests check two peaks within a character, a one-pixel gap,
the colour key in each theme and the ages with and without Sixel.

The peak strip reports the strongest finite
source bin even when the terminal combines several bins into a column.
At 40×12 check for one row of history. Press `d` and move the cursor.
Check the cursor level and delta in both views while the marker notice
is visible. Move the cursor one column to either side of the reference.
Both `▲` and `△` should stay visible, including near the edge of the axis.
Press `D` to clear the marker. At 124×27 check the colour scale,
noise floor and bin width. Press `V` for the filled front ridge. In Foot,
follow the solid cursor dot back to the ring. At 80×24 check that
`history max` still fits with peak hold on. Arm an in-range trigger
in LIVE and check that its dashed line stays on the front plane.
Open the menu and press Esc. The menu should close even during a slow
redraw. F10 exits. The theme tests cover saving and restarting separately.

To check a short burst without a radio, run this fixture in Foot.

```sh
SPECTRUMHOG_SIXEL=1 .venv/bin/python tools/ui_audit.py --show aio/LIVE+iso-burst --hold 10
```

At 124×27 look for 64 bars above ten ridges. The cursor at 98 MHz
reads −64 dB now. Follow it back to the ring at −3 dB about 7.4 seconds
ago. Only one bar reaches that height. With peak hold off, the automatic
ceiling should still clear the burst. At 40×12 check the short maximum
beside the ages. Repeat with `SPECTRUMHOG_SIXEL=0` for the text view.

### LIVE trigger and frozen trace checks

The desktop entry loads the checkout's `hog/engine.py`, `hog/panels.py`,
`hog/actions.py`, `hog/app.py`, `hog/widgets.py` and `hog/spectrum_view.py`.
Start a fresh demo to verify that the trigger starts off and the history
starts empty. No receiver configuration or saved theme changes.

```sh
./tools/check.py host 'test_live_trigger*.py'
./tools/check.py host test_trace_review.py
./tools/check.py host test_delta_marker.py
.venv/bin/python tools/ui_audit.py --sizes 40x12,80x24,124x27 \
    --only '*+trigger*' --only '*+armed' --only '*+review*'
```

In the demo press `3`, wait for the waterfall, then press F7, type
`trigger` and press Enter. Lower the threshold two pages and press Enter.
Check for `TRIGGERED`, a peak frequency and level, and the strip of peaks.
Up selects an earlier trace. Press `V` and resize. The diamond should stay
on the same trace. Backspace returns to the hit and Space resumes LIVE.
Repeat with `t` for C5 continuous and `!` to open the trigger directly.
The [trigger section](#catch-a-burst-in-live) explains
what each trace contains. The automated checks also cover missing bins.
A gap must neither fire the trigger nor hide a valid hit. A trace with no
usable bins keeps a selectable dot in the strip and reports a dash for its peak.

### Host performance

Run `.venv/bin/python tools/benchmark.py` before and after a change with
the same Python, NumPy, CPU and background load. Compare median CPU
milliseconds per operation on the synthetic 124×27 screen. The cable
marked GOOD gets no vote here. USB latency, terminal throughput and
audio continuity each need a device check.

### Recreate the illustrations

We captured Foot directly at 2560×1440 with the WarHog theme, 100 columns
and 27 rows. On a display of that size at 100% scaling, open a fresh
terminal from the checkout with these settings.

```sh
foot -c /dev/null -F -o dpi-aware=no -o pad=30x18 -o line-height=52px \
    -f 'JetBrains Mono:pixelsize=42'
```

This window ignores your saved Foot settings. Run `stty size` inside it
and check for `27 100` (rows, then columns). Each fixture below holds
for ten seconds. The audit needs `SPECTRUMHOG_SIXEL=1` for pixel graphics.

```sh
for view in c5/LIVE+sarge-visit c5/LIVE+features c5/LIVE+siginfo \
            aio/ADSB/rx/spaced+map aio/ADSB/history+history-search
do
    SPECTRUMHOG_SIXEL=1 .venv/bin/python tools/ui_audit.py --hold 10 --show "$view"
done
```

Check the curves on the spectrum and the river bends on the map.
Look for six separate arrows with readable callsigns. If you see blocks,
check that the terminal reports its cell size in pixels.

For the C5 demo follow the [display](#warhog-display-standard) and
[trigger](#live-trigger-and-frozen-trace-checks) checks above. The
[recorded FM screens](#recorded-fm-spectrum) use private I/Q captures.
For a synthetic FM display, run
`SPECTRUMHOG_SIXEL=1 .venv/bin/python tools/ui_audit.py --show aio/FM`.

[Back to the procedure index](#find-a-procedure)

## Hardware validation history

These are measurements from individual sessions. For the AC1200, see
the [stock Wi-Fi view](#standalone-wi-fi-view) and the separate
[experimental snapshot path](#ac1200-workspace).

C5, 2026-10-22: firmware flashed and verified on the XIAO ESP32-C5 (8 MB
flash). Measured on the uConsole over USB: 2.4 GHz panorama 26 sweeps/s, 5 GHz panorama (19 steps)
2.8 sweeps/s, live 1024-point spectra 44 fps, continuous spectra 418 lines/s,
BLE catcher 50 packets/s with valid CRC on one channel, Wi-Fi survey of 22
networks in 1.5 s. See [USB flashing](#build-and-flash) for the CM5 workaround.

AIO v2 RTL-SDR, measured 2026-10-30 on the same uConsole: FM panorama (20
steps of 1 MHz) 0.9 sweeps/s, live 1024-point snapshots paced to 25 fps.
The default 1090 MHz preset streams at 2.4 MS/s through readsb.

[Back to the procedure index](#find-a-procedure)

## Aircraft basemap data

Made with [Natural Earth](https://www.naturalearthdata.com/). The bundled
`natural_earth.json.gz` contains a simplified subset of the public-domain
1:10 million vector datasets by Tom Patterson, Nathaniel Vaughn Kelso, and
Natural Earth contributors. Natural Earth's [terms of use](https://www.naturalearthdata.com/about/terms-of-use/)
permit modification and redistribution without a license fee or attribution
requirement. This attribution documents provenance; the geography remains
public domain independently of SPECTRUMHOG's source-code license.

Sources downloaded on 2026-10-30 from Natural Earth's download host:

| Layer | Version | Archive |
| --- | --- | --- |
| Coastline | 4.1.0 | [ne_10m_coastline.zip](https://naturalearth.s3.amazonaws.com/10m_physical/ne_10m_coastline.zip) |
| Rivers and lake centerlines | 5.0.0 | [ne_10m_rivers_lake_centerlines.zip](https://naturalearth.s3.amazonaws.com/10m_physical/ne_10m_rivers_lake_centerlines.zip) |
| Lakes | 5.0.0 | [ne_10m_lakes.zip](https://naturalearth.s3.amazonaws.com/10m_physical/ne_10m_lakes.zip) |
| Country boundary lines, land | 5.1.0 | [ne_10m_admin_0_boundary_lines_land.zip](https://naturalearth.s3.amazonaws.com/10m_cultural/ne_10m_admin_0_boundary_lines_land.zip) |
| Populated places, simple | 5.1.2 | [ne_10m_populated_places_simple.zip](https://naturalearth.s3.amazonaws.com/10m_cultural/ne_10m_populated_places_simple.zip) |
| Airports | 5.0.0 | [ne_10m_airports.zip](https://naturalearth.s3.amazonaws.com/10m_cultural/ne_10m_airports.zip) |

The maintainer tool `build_natural_earth.py` contains the source SHA-256
digests and rebuilds the compressed asset deterministically using Python's
standard library:

```sh
python3 hog/data/build_natural_earth.py --cache /tmp/hog-natural-earth
```

The tool retains all source cities and airports, with names, scale ranks,
and airport identifiers. Coordinates are latitude/longitude in decimal
degrees, rounded to four decimals. It simplifies linework using a 0.005-degree
Douglas-Peucker tolerance (about 560 m of additional simplification), with
longitude scaled at each part's mean latitude. Segments crossing the date
line are split, and lines are divided into overlapping chunks of at most 64
points for viewport filtering. Lake boundaries are outlines, not filled
polygons. No additional placenames or synthetic geography are added.

Country boundary lines give inland views regional context. They retain Natural
Earth's default boundary representation, including disputed and indefinite
segments, without political labels. The [source layer](https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-admin-0-boundary-lines/)
uses de facto boundaries by default. These outlines do not establish a current
border or an airspace limit.

Natural Earth is generalized cartographic context, with uneven coverage and
positional accuracy; small cities, minor rivers, airfields, and local roads
are often absent. Source airport positions may be approximate. It is not a
current aeronautical database or navigation chart. Runtime rendering is
entirely offline and does not send receiver positions to a map service.

## Aircraft list callouts

- `arrived.wav` says “Traffic, traffic”.
- `left.wav` says “Clear of conflict”.

These original synthetic clips were generated for this project with the rms
voice in CMU Flite 2.2, through FFmpeg 5.1.9. They are not recordings copied
from an aircraft or avionics product. The files are mono 48 kHz signed 16-bit
PCM WAV and are distributed under this repository's GPL-3.0-or-later license.
Runtime playback needs aplay (alsa-utils); Flite and FFmpeg are not required.

To regenerate the clips from the repository root, run these commands.

```sh
ffmpeg -f lavfi -i "flite=text='Traffic, traffic':voice=rms" \
    -ar 48000 -ac 1 -c:a pcm_s16le -fflags +bitexact -flags:a +bitexact \
    hog/data/aircraft-audio/arrived.wav
ffmpeg -f lavfi -i "flite=text='Clear of conflict':voice=rms" \
    -ar 48000 -ac 1 -c:a pcm_s16le -fflags +bitexact -flags:a +bitexact \
    hog/data/aircraft-audio/left.wav
```

The phrases indicate list membership only. They do not establish proximity,
a collision threat, or safe separation. A lost reception report says nothing
about where the aircraft went.

## Licence

[Procedure index](#find-a-procedure) · [Field guide](../wiki/Home.md) · [README](../README.md)

**End of transmission.** If the pig is still on the screen, press F10.
If the pig is still on the badge, remember what e-paper does. We once
spent quite a while trying to kill a process that was ink.

SPECTRUMHOG is GPL-3.0. The firmware derives from GPL-3.0 work by ESPARGOS
and ESPsoup. [Licence](../LICENSE) · [Project credits](../NOTICE) · [Firmware lineage](../firmware/NOTICE)
