# SPECTRUMHOG operator manual

Run the commands in this manual from the repository root.
The [project README](../README.md) has a first session and the
[generated keyboard references](../README.md#keyboard-reference).

| Find a procedure | Go to |
| --- | --- |
| Set up a receiver | [Dependencies](#quick-start) · [Switch radios](#switching-aio-c5-and-ac1200) · [AIO v2 setup](#aio-v2-rtl-sdr) |
| Survey Wi-Fi | [Companion scans](#independent-wi-fi-companion) · [Standalone card](#standalone-wi-fi-view) · [Experimental snapshots](#ac1200-workspace) |
| Listen on the AIO | [FM and RDS](#fm-broadcast-audio) · [Voice](#analog-amnfm-voice) · [Sideband and CW](#usb-lsb-and-cw-audio) · [Record audio](#audio-recording) |
| Watch aircraft | [ADS-B and airband](#aircraft-and-airband) · [Find and watch](#find-and-watch-aircraft) · [Map and rewind](#aircraft-map-and-rewind) · [Sighting log](#sighting-log) |
| Run the C5 | [Receiver limits](#c5-receiver-limits) · [Firmware](#building-the-firmware) · [Controls](#running-the-ui) · [Analog video](#analog-vtx-video) |
| Set up the rest of the bench | [Badger](#badger-2040-w-remote-head) · [Desktop power controls](#aio-v2-desktop-power-controls) · [ELRS bench setup](#elrs-drone-setup-and-telemetry) |
| Check a setup | [Troubleshooting](#troubleshooting) · [Tests and receiver checks](#checks) |

## Quick start

Run from this checkout with Python 3.11 or later. On Debian, install the base
dependencies once:

```sh
sudo apt install python3-numpy python3-serial
```

Use `/usr/bin/python3` below so a shell's active virtual environment does not
hide those packages. Try the display without a receiver, or select the
hardware explicitly. Automatic selection uses the AIO v2 spectrum receiver
with a detected C5 route and AC1200 companion. Without an AIO it uses C5,
then AC1200; with none present, it waits for the AIO. Discovery enumerates
USB devices; each tuned receiver opens only when selected:

```sh
/usr/bin/python3 -m hog --demo
/usr/bin/python3 -m hog                 # AIO spectrum; W opens the AC1200 list, r scans, F3 selects live monitor
/usr/bin/python3 -m hog --radio aiov2    # same session; keep retrying if AIO is off
/usr/bin/python3 -m hog --radio aiov2 --port /dev/ttyACM0  # explicit AIO + C5 + AC1200
/usr/bin/python3 -m hog --radio ac1200   # standalone Wi-Fi survey view
/usr/bin/python3 -m hog --radio ac1200 --monitor  # standalone live monitor for the whole run
/usr/bin/python3 -m hog --list-wifi      # identify the onboard Wi-Fi interface
```

### Debian package

After installing the `.deb`, run `spectrumhog` from any working directory.
It accepts the same arguments as `python3 -m hog` in the checkout. Start
in a writable directory to save recordings under `captures/`. To check
the installed display with both radios still in the drawer, run
`spectrumhog --demo --frames 12 --size 124x27 --dump /tmp/hog-frame.txt`.
The installed copy of this manual lives at
`/usr/share/doc/spectrumhog/docs/operator-manual.md`.

For F6 Meshtastic messages and airband speech detection, install the
optional Python dependencies once as your usual desktop user. Both the
packaged menu entry and the terminal command use this environment on the
next launch.

```sh
sudo apt install python3-venv python3-pil python3-dbus
hog_venv="${XDG_DATA_HOME:-$HOME/.local/share}/spectrumhog/venv"
/usr/bin/python3 -m venv --system-site-packages "$hog_venv"
"$hog_venv/bin/python" -m pip install -r /usr/share/spectrumhog/requirements.txt
"$hog_venv/bin/python" -m pip check
```

The package contains the host application. Use the checkout for C5 firmware,
Badger provisioning and the optional TETRA decoder build. The receiver setup
table below lists the hardware-specific dependencies.

### Python environment for the application menu

From the checkout root, install the Python dependencies for every receiver
and panel into one environment. The venv can use Debian's NumPy, serial,
Pillow and D-Bus packages directly.

```sh
sudo apt install python3-venv python3-numpy python3-serial python3-pil python3-dbus
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
```

In the **SPECTRUMHOG** desktop entry, set `Path` to the checkout and use
the absolute path to `.venv/bin/python` before `-m hog` on the `Exec` line.
From a terminal in the checkout, run `.venv/bin/python -m hog` to use the
same environment.

| Optional function | Additional dependency |
| --- | --- |
| AC1200 Wi-Fi survey | `sudo apt install iw`; working `mt7921u` driver and scan privileges ([setup below](#ac1200-wi-fi-survey)) |
| AIO v2 spectra and I/Q capture | `sudo apt install librtlsdr0` |
| FM, AM/NFM, USB/LSB/CW or aircraft cue playback | `sudo apt install alsa-utils` for `aplay` |
| Airband speech-follow scan | Optional `webrtcvad-wheels` in the Python environment running hog; [setup below](#airband-speech-follow) |
| Meshtastic messages and settings | Meshtastic Python client and a node with a reachable TCP API. [LoRa setup](#meshtastic-messages-and-lora-settings) |
| Aircraft decoding | [wiedehopf/readsb on `PATH`](#aircraft-and-airband) |
| Aircraft GPS position | A working [gpsd service and receiver fix](#aircraft-map-and-rewind); manual coordinates also work |
| Aircraft sighting log | None; `--aircraft-log FILE` writes [JSON lines](#sighting-log) |
| RDS, CTCSS and audio recording | None; see [FM audio](#fm-broadcast-audio), [analog voice](#analog-amnfm-voice) and [audio recording](#audio-recording) |
| C5 reception | [Build and flash the C5 firmware](../firmware/README.md) |
| C5 video feed for Fusion Console | `sudo apt install python3-pil`; [capture profile and launch guide](fusion-video.md) |
| Badger 2040 W e-paper head (`--badge`) | A Pimoroni Badger 2040 W paired over USB; NetworkManager and `sudo apt install python3-dbus` for hog's own Wi-Fi network, so that no other network is needed; [install and controls](../badger/README.md) |

Press `h` for controls, `q` to quit the main view, or F10 / Ctrl-C to quit
from any panel. Ctrl-L redraws the screen while preserving the current view
and input. F9 switches the [colour theme](#colour-themes). The wheel scrolls panels and selects rows in lists; in the
airband listening panel it tunes the channel. For scripts or a shell without
a terminal, use `--demo --frames 12 --size 124x27 --dump /tmp/hog-frame.txt`.

Click a signal, Wi-Fi network or channel row to select it, then press Enter
to tune. On the AC1200, Enter on a network opens its details and `t` scans
or holds its channel. List
panels, workspace tables and the feature menu mark the selected row with `>`;
the menu's `*` still marks an active mode or setting. Feature menus show
PgUp/PgDn navigation at every supported width, plus Home/End when space permits.
List headings stay visible while scrolling; long panels show position and PgUp/PgDn
hints. Help keeps your reading position when the terminal width changes.
Menu, airband and workspace table clicks wait for a redraw after a
resize; menus and tables also discard old targets when a panel covers them.
Invalid frequency entries stay open for correction. Left/Right and
Home/End move the cursor; Backspace/Delete erase beside it. Ctrl-U clears the
entry and Esc cancels. On terminals supporting bracketed paste, pasting one
MHz value inserts it at the cursor; surrounding whitespace is ignored and
Enter still tunes. Pastes containing multiple values or other text leave the
entry unchanged. Pasted text outside frequency entry is ignored.

The event log (`l` from the main view) follows the latest events and keeps up
to 200 entries. It retains the full text of brief interface notices, marked
`UI:`, so messages remain readable after they disappear or another replaces them.
Scrolling freezes the displayed history so new events cannot move the text
under the cursor. End loads the latest events and resumes following.

## What it does

With the AC1200:

* **Passive Wi-Fi survey** on the frequencies enabled by the Linux driver and
  current regulatory settings, including 2.4, 5 and 6 GHz where available.
* **Network list** with SSID, BSSID, frequency, received signal level and
  advertised channel width. The view keeps the last successful scan until
  another completes; its timestamp distinguishes saved observations from a
  running scan.
* **Scan controls** for band and channel, with interface, driver and scan
  diagnostics. The driver times its own scans and does not use a requested
  dwell; the dwell setting times the live monitor's hop. Frequencies
  identify networks across bands; channel 1 alone does not.
* **Network details**: security (WPA2, WPA3, PMF, WPS), Wi-Fi generation and
  streams, the station count and airtime a network reports about itself,
  country, uptime, vendor. Enter opens them for the highlighted row.
* **Bluetooth LE devices** (`4`) heard by the card's own controller in a
  passive scan: address type, level, name, vendor and what the advertisement
  is (iBeacon, Find My, Fast Pair, Swift Pair, Remote ID, an Auracast or
  other LE Audio broadcast with its name and ID, trackers, mesh). An
  extended advertisement's details add its advertising set, the PHYs it
  used and the interval of a periodic train it announces; hog does not
  follow the train.
* In a **snapshot session** (experimental driver, below) the same card is a
  workspace: 2.4 and 5 GHz panoramas and live spectrum, the stations seen
  with each network, analog video line sync on the 5.8 GHz presets, and
  LoRa chirp evidence for ELRS-like links on 2.4 GHz.

With the AIO v2 receiver, in addition to its panoramas, live spectrum,
aircraft and airband modes described below:

* **Broadcast FM audio with RDS**: station name, programme type, radiotext,
  clock time and alternative frequencies decoded from the station's own
  data channel.
* **AM and NFM voice** with squelch, automatic frequency correction, noise
  reduction and CTCSS tone detection.
* **USB, LSB and CW audio**, including HF direct sampling, with squelch and
  noise reduction. These modes keep a fixed frequency offset.
* **Audio recording** of any listening mode to WAV files.

With the C5 receiver:

* **Panorama** of 2400 to 2520 MHz and 5150 to 5910 MHz from on-device
  snapshot FFTs (`SWEEP`), stitched on the uConsole, with peak hold and a
  waterfall of past sweeps. `5lo` is 5150 to 5350 MHz and `5hi` is 5470 to
  5910 MHz.
* **Live view** at one centre frequency: 80 MS/s snapshot spectra or the
  continuous 4 to 10 MS/s engine, with a waterfall.
* **BLE** advertising packets decoded from the raw I/Q (GFSK catcher), listed
  by address, RSSI and name.
* **Wi-Fi survey**: access points from a passive Wi-Fi driver scan, used to
  label the panorama with network names. Select both bands, one band, or a
  single channel, with 20–1500 ms dwell per channel.
* **Radio diagnostics**: firmware identity, temperature, uptime, free/minimum
  heap and largest free block, plus control of the XIAO LED.
* **Signals**: peaks above the noise floor, marked on the axis and listed
  with level and width. Candidate type labels (`Wi-Fi?`, `BT/BLE?`,
  `Zigbee?`, `LoRa/ELRS?`, `VTX?`; on the AIO v2 also `FM bcast?`,
  `Airband?`, `DAB?`, `TETRA?`, `GSM?`, `PMR446?` and more) appear when band,
  width, channel grid, peak shape and presence fit; `?` means unconfirmed.
  Wi-Fi channel power, and how often each channel was busy over the last
  8 seconds.
* **Analog VTX**: PAL/NTSC sync detection, a grayscale video overlay, and
  decoder telemetry. Tune inside the overlay, scan common 5.8 GHz A/B/E/F/R
  channels with adjustable dwell, or find the next signal after a detection.
  The telemetry shows the line delivery rate while a preset is still reaching
  sync, and a scan keeps the strongest RF carrier it measured so a live
  channel is not lost when its dwell ends without a lock. That carrier is a
  measured level, not a video detection: a digital link or any other occupant
  of the channel shows there too.
* **I/Q capture** to file for offline analysis.
* **Delta marker** in every spectrum view: `d` references the cursor
  frequency, and the readout then shows the cursor's offset and level
  difference from it.

## C5 receiver limits

The ESP32-C5 receiver locks from about 2130 to 2730 MHz and 4790 to 5990 MHz.
Nothing below 2.1 GHz is receivable (no ADS-B, GNSS, 433/868 MHz). Raw I/Q
comes in bursts of up to 32,704 samples; the continuous spectrum engine covers
about 90 to 96 % of the signal. It is receive only. Gain is an uncalibrated
PHY table index, so levels are relative, not dBm. The stock XIAO antenna is a
2.4 GHz part; use a dual-band antenna on the U.FL connector for 5 GHz work.

## ELRS drone setup and telemetry

Press `F8` for the Air65 II Champion bench-link panel, or launch it with
`/usr/bin/python3 -m hog --demo --elrs` to inspect setup without hardware.
With an external 2.4 GHz ELRS transmitter and compatible bidirectional CRSF
bridge, `--elrs-port PATH` configures binding and telemetry. The panel opens
the bridge only when you press `c`; `b` requests transmitter binding and `d`
disconnects. Output stays at minimum throttle with all auxiliary channels
low. Remove props and verify AETR/AUX1-high arming before connecting.

For the RadioMaster Pocket Crush, select `--elrs-transport pocket-usb` with
`--elrs-port /dev/serial/by-id/POCKET_DEVICE`. This uses one cable to the top
USB-C data port and requires custom EdgeTX CRSF trainer firmware; joystick
mode does not provide trainer input. The Pocket path sends only the fixed
bench channels at 50 Hz, uses 115200 USB line coding and leaves binding to the
handset. Verify a physical hold-to-enable trainer switch and ARM ownership:
low AUX requests do not override every model's physical ARM switch. Preview
it with `--demo --elrs --elrs-transport pocket-usb`. See the
[firmware review and setup recipe](pocket-usb-firmware.md) before hardware
bring-up. Host writes and optional telemetry do not prove trainer acceptance.

The C5 and AC1200 chips can transmit their supported Wi-Fi/Bluetooth signals,
but their current project interfaces cannot transmit ELRS. The stock drone
also lacks the sensing needed for reliable automatic takeoff and landing;
this feature does not arm or fly it. See the [ELRS setup guide](elrs.md)
for the hardware distinction, bridge requirements, telemetry limits and
remaining hardware validation. `--demo` rejects a real ELRS serial port.

## AC1200 Wi-Fi survey

The [HackerGadgets AC1200](https://hackergadgets.com/products/ac1200-usb-c-wifi-card)
uses a MediaTek MT7921AUN. The installed card was identified as USB
`0e8d:7961`, with Linux driver `mt7921u`. The manufacturer lists Wi-Fi 6E
and monitor-mode support. On the stock driver hog uses passive
managed-interface scans through `iw` and the card's Bluetooth controller; it
needs no C5 firmware and leaves the interface in managed mode. The
[AC1200 workspace](#ac1200-workspace) below needs the experimental snapshot
driver for one session.

### Switching AIO, C5 and AC1200

`F3` cycles the registered receivers from the main view; the feature menu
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
/usr/bin/python3 -m hog --radio c5 --serial YOUR_SERIAL --ppm -2 \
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

With both receivers connected, plain `hog` or `--radio aiov2` uses the AIO
for spectrum, audio or ADS-B and adds the AC1200 twice: as an independent
survey companion, and as a switchable receiver behind `F3`. The companion
stays idle until requested, and everything it does is in one place: `W`
opens its network list over whatever the AIO is showing. In the list `r`
scans again, `S` opens the scan scope (band, channel, dwell), `t` scans
only the selected network's channel until `t` widens it again, and Enter
opens that network's details, from which Esc returns to the list. The AIO
view itself has no other Wi-Fi key: `S` there stays the aircraft
statistics in ADS-B and `5` still selects NFM. The AIO keeps its mode,
frequency and stream while scans and Wi-Fi panels run; nothing in the list
retunes it.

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
/usr/bin/python3 -m hog
/usr/bin/python3 -m hog --radio aiov2 --wifi-interface wlan1
/usr/bin/python3 -m hog --radio aiov2 --mode FM --frequency 98.0 --survey
/usr/bin/python3 -m hog --radio aiov2 --mode ADSB --survey-band 6
/usr/bin/python3 -m hog --radio aiov2 --no-wifi  # AIO alone; no AC1200 route
```

Discovery runs at startup. `--wifi-interface` selects an exact companion
and receiver, and `--survey` requests a startup scan and enables the
companion even when temporarily absent; its worker retries without
restarting the AIO. Wi-Fi errors and reconnects belong to the Wi-Fi status
and leave the primary receiver running. Use `--no-wifi` to leave the card
out of the session entirely. `--band` still selects the AIO panorama;
`--survey-band` and `--survey-channel` control the companion independently.

The experimental snapshot path is selected explicitly, after following
the [build, backup and validation procedure](mediatek-snapshots.md):

```sh
/usr/bin/python3 -m hog --radio mediatek --wifi-interface IFACE                   # 5 GHz panorama
/usr/bin/python3 -m hog --radio mediatek --wifi-interface IFACE --frequency 5500  # one 80 MHz snapshot
```

`tools/mediatek_session.py` brings the built driver up around one command and
always rolls the system back afterwards (saved firmware, distribution modules,
managed mode, NetworkManager and the card's Bluetooth function); the command
runs as the calling user:

```sh
sudo tools/mediatek_session.py run --interface IFACE --build /path/to/mtk79-build \
    -- /usr/bin/python3 -m hog --radio mediatek --wifi-interface IFACE
```

This path refuses the stock driver before opening an I/Q node. Its initial
code range is 5035–5965 MHz on a 5 MHz grid, with 80,003,200 samples/s,
uncalibrated 14-bit levels and gaps between snapshots. This is an experimental
code range, not validated board coverage. The panorama stitches fifteen 60 MHz
tiles, one snapshot each, from 5035 to 5935 MHz; LIVE shows one snapshot and
flags the 20 MHz Wi-Fi channels it contains. `c` saves one frozen snapshot
(8192 samples, about 102 microseconds) as `captures/*.cs16` with SigMF
metadata; there is no continuous recording and no manual gain. The
[workspace](#ac1200-workspace) section describes the 2.4 GHz band and the
Wi-Fi, Bluetooth and video views of this session. With an AIO v2 detected, or named with
`--device` or `--serial`, the explicit session registers both receivers:
frequency entry and the band keys (`1`, `2`) select the receiver, and the
previous one stops before the next starts. Automatic launches never register
the MediaTek route; Wi-Fi scan coverage and the presence of an I/Q device
node do not admit it either.

### AC1200 workspace

```sh
sudo tools/mediatek_session.py run --interface wlan1 --build /path/to/mtk79-build
```

Without a command the session tool runs `hog --radio mediatek` on the
adapter and rolls everything back when hog exits. `--build` is a built
tree or the copy `tools/mediatek_snapshot.py keep --source <tree>` puts in
`~/.local/share/spectrumhog/mediatek-build/<kernel release>/`; keep one,
because a tree staged on a temporary filesystem is gone after a reboot.
The start takes about six seconds, or about twenty when the card's
Bluetooth half is reset on the way (below); it gives up, and rolls back,
after forty seconds of waiting for that half. The driver patch in this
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

### Standalone Wi-Fi view

```sh
sudo apt install iw
/usr/bin/python3 -m hog --list-wifi
/usr/bin/python3 -m hog --radio ac1200
/usr/bin/python3 -m hog --mode WIFI       # selects AC1200 even with AIO connected
/usr/bin/python3 -m hog --radio ac1200 --wifi-interface wlan1
/usr/bin/python3 -m hog --radio ac1200 --survey-band 5 --survey-channel 36
/usr/bin/python3 -m hog --radio ac1200 --survey-band 6
```

`--radio ac1200` or `--mode WIFI` explicitly opens the standalone Wi-Fi
view. With automatic selection, `--wifi-interface` and `--survey` add Wi-Fi
to an available AIO; without an AIO they select the standalone AC1200.
Use `--radio c5 --survey` for the legacy panorama-label workflow.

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
video still do. Design and live measurements:
AC1200 live monitor.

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
station marked Remote ID. What the card offers and what hog uses of it is
recorded in the capability audit, with one
caution: an unconfirmed report says this chip radiates a short burst when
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
spectrum/audio bands. The migration plan, hardware evidence and checks are in
the AC1200 integration record.

## AIO v2 RTL-SDR

The AIO v2 uses the installed `librtlsdr` driver; it needs no SPECTRUMHOG
firmware. At startup, `hog` chooses an available AIO v2 RTL-SDR and attaches
a detected AC1200 Wi-Fi companion. Use `--radio aiov2` to select the internal spectrum receiver
explicitly, including when it is temporarily powered off. Use `--radio ac1200`
for the Wi-Fi survey view. A detected C5 joins the session, or can be named
with `--port`. `F3` switches the active receiver. Reconnects and those of
the AC1200 survey companion are independent.

```
/usr/bin/python3 -m hog                          # auto-select; AIO starts with FM panorama
/usr/bin/python3 -m hog --radio aiov2
/usr/bin/python3 -m hog --radio aiov2 --band air
/usr/bin/python3 -m hog --radio aiov2 --frequency 145.525
/usr/bin/python3 -m hog --radio aiov2 --mode FM --frequency 98.0
/usr/bin/python3 -m hog --radio aiov2 --mode ADSB
/usr/bin/python3 -m hog --radio aiov2 --mode ADSB --airband 121.5   # L listens to that AM channel
/usr/bin/python3 -m hog --radio aiov2 --device 1 --band 70cm
/usr/bin/python3 -m hog --list-devices          # USB indices, identities and serials; no TUI
```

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
/usr/bin/python3 -m hog --radio aiov2 --serial YOUR_SERIAL --ppm -2 --frequency 145.525
```

Both options stay in effect after reconnect. The `i` diagnostics panel shows
the applied correction, and saved SigMF descriptions record it alongside the
receiver identity in `core:hw`. Capture frequencies remain the requested tuning
frequencies; the driver applies the correction to the receiver clocks.

### Automatic RF: gain, frequency and noise

With the gain left on `a` (automatic, the default), hog runs its own gain
loop on continuous AIO tuner streams: broadcast FM, AM/NFM, USB/LSB/CW,
airband listening and aircraft decoding. HF direct sampling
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

`--frequency` accepts MHz with decimals and starts the live view unless an
explicit `--mode PANO` is given. In a panorama, the starting frequency must
be inside the selected preset. The AIO presets are `fm` (88–108 MHz),
`air` (118–138 MHz), `2m` (144–148 MHz), `70cm` (430–440 MHz), and
`ism` (863–870 MHz). Key `1` returns to FM, `2` cycles the presets, and
`3` or Enter opens the live view. Tab cycles panorama and live. Left/Right
and the wheel step 0.01 MHz; PgUp/PgDn step 20 MHz. Press `f` to enter a
frequency directly. Returning to a panorama restores its saved cursor when
the current frequency is outside that preset.

#### Catch a burst in LIVE

The spike always waits for us to look away. We borrowed the single-shot
trigger and trace history idea from [SGT. WARHOG](https://github.com/0ct0sec/SGTWARHOG).
Press `3` for LIVE, then `!` or use F7 and search for `trigger`.

1. Check the latest peak. The starting threshold sits 3 dB above it, rounded
   up to a whole dB. The editor stops at the limits of the data format
   (0 to 127 dB for C5 continuous, −327 to +327 dB for snapshots).
   Up/Down move 1 dB, PgUp/PgDn move 10 dB, and Home measures that
   starting point again. Esc discards your edits.
2. Enter arms the trigger and resumes reception. Look for `ARMED` and the
   threshold in the title. In the flat view a dashed line marks that level
   whenever it's on the scale. Press `!` then `x` to disarm.
3. The first new spectrum with a bin at or above the threshold freezes the
   trace. `TRIGGERED` stays in the title. The peak readout and event log show
   the strongest bin's centre and level. Space resumes without rearming.
   To wait for another hit at the same level, press `!` then Enter.

Use the dB scale of the current receiver and settings. The trigger checks
the bins after the centre spur correction, before peak hold. On C5 continuous
it checks every spectrum in the block and stops at the first hit. A snapshot
can miss a burst between reads. No I/Q file is written. Changing the receiver,
mode, tuning, gain, filter or acquisition settings clears the trigger.

![C5 demo stopped at a −25 dB threshold with the latest of 32 traces selected](warhog-triggered.png)

In this demo the cursor at 2437 MHz reads −63 dB. The trigger fired
because a bin at 2405.085938 MHz reached −18.46 dB, above the −25 dB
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

#### Flat and isometric views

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

Press uppercase `V` to switch between the flat spectrum/waterfall and an
isometric spectrum history. The display names the active view and receiver
mode; switching views keeps tuning, acquisition and audio running. Frequency
runs across the front axis, level rises vertically, and older spectra recede
into the background. A time axis along the receding right edge labels each
depth line with the age of the row drawn there, from `now` at the front axis
to the oldest visible row at the back; the caption gives the newest and oldest
ages. The cursor drops a line to its level on the front trace and slices back
through the history at its source bin, and the heading reports the strongest
level that history holds at the cursor and how long ago it was acquired.
Detected signals mark the front axis with diamonds where no label sits.
History uses the waterfall's acquired, max-held rows.
Compact isometric ridges combine neighboring rows with max-hold so brief
signals survive reducing the number of visible ridges. Depth follows row order,
and age labels continue to advance while paused without adding samples.
Resizing preserves the original history bins and acquisition times, including
while a compact audio layout hides the plot. The cursor reads its source
bin. The flat trace and the front isometric ridge both use the waterfall
colour scale. The older ridges fade with distance. Terminals without
pixel graphics use eighth blocks for the flat trace and sextant blocks
for the ridges. Each bar keeps the strongest bin in its column.

Click or drag the front frequency axis to tune. The wheel and keyboard
also work. In either view, `w` toggles carrier candidates and `x` clears
history.
See the spectrum view audit for fixes, validation and
rendering costs.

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

### FM broadcast audio

Press `4` for FM broadcast audio at the cursor (88–108 MHz); from another
band it starts at 98 MHz. `--mode FM --frequency 98.0` starts listening
directly. Audio uses the default ALSA output through `aplay`, supplied by
Debian's `alsa-utils` package. Install it with `sudo apt install alsa-utils`
if needed. The spectrum and waterfall continue from the same I/Q stream.

In FM audio mode, `j` seeks the previous station and `k` seeks the next,
wrapping through the broadcast band once. `Esc` stops seeking; manual tuning
also stops a seek. Left/Right and the wheel tune by 100 kHz, Home/End select
88/108 MHz, and `f` enters a frequency. `-`/`+` adjusts volume, `m` toggles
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
blocks without a failed block (see the bench notes).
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
/usr/bin/python3 -m hog --radio aiov2 --mode NFM --frequency 145.5
/usr/bin/python3 -m hog --radio aiov2 --mode AM --frequency 121.5 --squelch 8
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
/usr/bin/python3 -m hog --radio aiov2 --mode USB --frequency 14.2
/usr/bin/python3 -m hog --radio aiov2 --mode CW --frequency 7.03 --squelch 0
```

USB and LSB pass 300-2700 Hz on their respective side of the dial; CW
plays the dial carrier as a 700 Hz tone through a 500 Hz filter. They keep
a fixed offset and do not track or vote on a carrier. Left/Right and the
wheel step 1 kHz; PgUp/PgDn step 100 kHz. Both skip the path gap.
Volume, mute, squelch, noise reduction and recording use the same controls
as AM/NFM. HF direct sampling bypasses tuner gain and the tuner IF filter.

### Audio recording

Press `C` in FM, NFM, AM, USB, LSB or CW audio and in the airband listening
panel to record what is being demodulated to
`captures/hog_<MHz>MHz_<mode>_<time>.wav`
(16-bit mono, 48 kHz); press it again to stop. The title shows `REC` and the
recorded length while a file is open. Recording takes the audio before volume
and mute, after noise reduction, so a muted radio still records. Each
contiguous stream gets its own file: retuning, a scan hop or leaving the
mode finishes the current file and the next transmission opens another,
named after its frequency; a second file started within the same second
gets a numeric suffix. Voice modes and airband listening skip blocks of
closed squelch, so a long watch on a quiet channel yields a file holding just
the transmissions; broadcast FM records continuously (about 5.8 MB per
minute). A file that received no audio is removed. A storage failure ends
the recording, finishes the file with what it holds, reports the reason and
leaves the audio playing. Finished files are announced like I/Q captures
and listed in the log.

The filename uses host local time. When the file closes, an INFO comment
names that clock and the fresh gpsd position, or says the fix is unavailable.
That position describes the receiver at close; it does not trace its route
during the recording. `--no-gps` disables capture positions as well as the
aircraft GPS view.

In the aircraft `L` listening panel, `C` also enables automatic saving across
channel changes and scan hits. It starts off; once enabled, each received
transmission is saved without another key press. This WAV setting is separate
from the rolling playback buffer below.

### TETRA downlink

On the AIO v2, press `f` to tune a downlink in MHz, then uppercase `T`.
From the `s` signal list, `T` starts the decoder at the highlighted peak.
A `TETRA?` label gets you a frequency to try. The first CRC-valid sync burst
gives you the mobile country code (MCC), network code (MNC) and cell colour
code. When the cell broadcasts SYSINFO, the screen also shows its advertised
main downlink. The tuner stays where you put it.

To open the decoder directly, use your channel frequency in MHz. This one
advertised itself as the main downlink on our AIO v2 bench.

```sh
.venv/bin/python -m hog --radio aiov2 --mode TETRA --frequency 420.0625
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

A cell can send sync and SYSINFO all evening with the voice counter still at
zero. Speech plays when the decoder confirms a clear speech call on this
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

### Aircraft and airband

Press **`7`** or start with `--radio aiov2 --mode ADSB`. Press **`u`** to
[choose an offline source](#offline-aircraft-sources). The default is
1090 MHz Mode S / ADS-B. Up/Down selects an aircraft and
clicking a list row selects the aircraft shown there. Enter opens its telemetry;
Left/Right browses the current sorted, filtered list without closing the panel,
Up/Down scrolls its fields, and Esc closes it. Rewind keys (`[`/`]`, `{`/`}`,
and `\`) also work inside telemetry, keeping the same aircraft selected;
Space pauses or resumes reception with the panel open. Replay details show
the selected time's age and distinguish recorded reception from cached fields
during a reception gap. Press `?` in the aircraft view
for its controls; the help reflows when the terminal is resized. Press `3`
or Esc from the aircraft view for live spectrum, or `1` for the FM panorama.
Space pauses reception; `g`/`G` and `a` keep the usual gain controls.
The telemetry panel's title shows the reception state, including pause,
airband listening, stale data and decoder failure, while cached fields keep aging.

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
needed. [Audio provenance and regeneration](../hog/data/aircraft-audio/README.txt)
are included with the clips.

#### Offline aircraft sources

Press **`7` then `u`** on AIO v2. Highlight a source with Up/Down and press
Enter to switch. Esc leaves reception alone. The asterisk marks the active
preset. Each preset uses one continuous I/Q stream. Channels inside its
passband run together. Switching sources stops the previous decoder and
starts a fresh live list. Use `[` to review earlier reports.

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
130.425 and 130.450 MHz. Enter on a contact shows the actual channel.
The two VHF decoders ignore ground senders. Only aircraft metadata enters
the list, history and optional sighting log. Message bodies are discarded.
When the same ACARS block arrives on several channels within 200 ms, the
list counts one message and shows the channel with the strongest signal.
ACARS contacts use `@REGISTRATION` in the watchlist and have a null `hex`
in the sighting log. A `~` prefix marks a non-ICAO address. When available,
the log includes the observed report types in `sources`.

The two ACARS presets show the channel count and frequency range in the
picker. Their reports carry registrations and flight IDs, so the list
replaces the map. Press `s` to sort by registration, age or signal strength.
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

**Installation and startup**

The default uses `readsb` on PATH. The other presets need local helpers.
From the checkout, build once with Git, build-essential, CMake, pkg-config,
libglib2.0-dev and zlib1g-dev available.

```sh
python3 tools/build_aircraft.py
.venv/bin/python -m hog --radio aiov2 --mode ADSB --aircraft-source vdl2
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
`--aircraft-source` overrides startup for one run. Headless runs default
to `1090` independently of the saved choice. If a helper is missing,
press `u` to choose another source or build the helpers and press `7` to retry.

**Verification**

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

#### Listen to airband

To hear **pilot and controller voice** from the aircraft view, press `L`.
The AIO v2 has one tuner. Hog closes the decoder, retunes to the
listening channel and plays AM audio through the same `aplay` output as the
other audio modes. Cached aircraft keep aging while the listening panel is
open, and the rewind history records a reception gap. Esc or `L` closes
the panel and restarts the selected decoder from a fresh stream.
Aircraft reappear as new messages arrive.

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
labelled 127.830. `-`/`+` set volume, `m` mutes, `,`/`.` adjust squelch,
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
three Approach channels, Ground, Delivery, ATIS and both Kraków Information
sectors. Its source links and verification date are saved with the entries.
Names are saved labels, not identifications from received audio; assignments
are not updated automatically. Wider panels show the published channel beside
the carrier. For example, Tower's channel **123.255** tunes **123.250 MHz**.

To keep your own list, copy the bundled file from the repository root:

```sh
mkdir -p "${XDG_CONFIG_HOME:-$HOME/.config}/spectrumhog"
cp -n hog/data/airband-channels.json "${XDG_CONFIG_HOME:-$HOME/.config}/spectrumhog/airband-channels.json"
```

Edit that JSON file, then press **`R`** in listen mode to reload it. A valid
reload replaces the list without retuning or restarting reception. A failed
reload reports the error and retains the last good list. `r` still clears scan
lockouts. To use a different file:

```sh
/usr/bin/python3 -m hog --radio aiov2 --mode ADSB --airband-channels ./my-channels.json
```

The file format is:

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
included in the [application menu environment](#python-environment-for-the-application-menu).
From the checkout, start in aircraft mode with that interpreter.

```sh
.venv/bin/python -m hog --radio aiov2 --mode ADSB
```

Use that same environment to run hog. If the package is absent, `v` reports
the missing dependency; ordinary listening and the `s` activity scan still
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
See the [research and implementation plan](airband-follow.md) for related
projects, ATC papers, design choices and remaining coverage limits.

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
/usr/bin/python3 -m hog --radio aiov2 --mode ADSB --airband 121.5 --squelch 8
```

### Aircraft map and rewind

With a fresh GPS fix, aircraft mode opens a north-up **aircraft map** in
the terminal's colour theme. A local `gpsd` service supplies the receiver
location; hog connects to `127.0.0.1:2947` by default. Configure gpsd for the
board's GPS device and confirm a 2D or 3D fix with `cgps -s` before using the
map. Debian supplies these programs in `gpsd` and `gpsd-clients`. Hog does
not start gpsd, configure its serial device, or switch GPS power on.
`--gpsd HOST:PORT` selects another service (`--gpsd '[::1]:2947'` for IPv6),
and `--no-gps` disables the watcher. These options require the AIO receiver.
A lost or stale fix is shown explicitly; no receiver position is invented.

Press `m` to switch between map and list. On the map, `-`/`+` changes the
range from 5 to 200 nautical miles, and `w` toggles labels.
Up/Down selects aircraft, Enter opens telemetry, and clicking an aircraft
or its caption selects it. Solid triangle arrows point along the exact
on-screen direction of the reported ground track; captions show callsign (or
address), altitude, ground speed and true track where space permits. Unknown
track uses a generic plane symbol and `TRK --`. This view shows received
broadcasts; an arrow or callsign does not establish aircraft type or
military affiliation. A scale bar and the `RX` marker anchor the map. Only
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

Each contact appears once per source, at the latest frame matching all
your terms. For example, an old callsign can still find the frame where
it appeared. `-1:15` means the frame was recorded 75 seconds ago. On a
wide screen, `AGE s` gives the message age **at that moment**. The two
ACARS presets appear separately. `AC-LOW` means the lower band.

Enter selects that contact in replay with the recorded receiver position.
It leaves the live tuner on its current source. A broadcast alert marked
`LIVE` is arriving on that tuner. Press `\` to return to live reports.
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

For a fixed receiver without GPS, supply its latitude and longitude in decimal
degrees. This also enables the map, range and bearing. Manual coordinates take
precedence over GPS. For example, using an illustrative location:

```
/usr/bin/python3 -m hog --radio aiov2 --mode ADSB --receiver-lat 50.06 --receiver-lon 19.94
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
a detected transponder need not provide a position or a callsign. Aircraft
and positions older than 60 seconds are removed from the current view;
message and position ages are shown separately. Field meanings follow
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
exits:

```
/usr/bin/python3 -m hog --radio aiov2 --mode ADSB --aircraft-log ~/sightings.jsonl
```

```json
{"hex":"4CA1B2","flight":"RYR12AB","flights":["RYR12AB"],"first_seen":"2026-11-02T21:04:11Z",
 "last_seen":"2026-11-02T21:19:48Z","duration_s":937.0,"messages":812,"max_alt_baro_ft":37000,
 "min_alt_baro_ft":35975,"ground":false,"max_gs_kt":463,"positioned":true,"min_range_nm":18.4,
 "max_range_nm":96.2,"squawks":["1000"],"emergency":[],"registration":null,"type":null,"description":null}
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

The 1090 MHz preset needs the [wiedehopf/readsb executable](https://github.com/wiedehopf/readsb#how-to-install--build)
on `PATH`. If it is missing, the app reports the dependency and keeps the
receiver connected so another mode can be selected. A stopped or stalled
decoder reports an error; press `7` to retry after resolving it. On 1090 MHz hog feeds its own
continuous 2.4 MS/s I/Q stream to a private decoder process; no readsb service,
internet connection or web map is needed. GPS uses the configured gpsd socket.
Close any other program or service
using the RTL-SDR before starting hog. The selected device, serial and PPM
correction remain those of hog's AIO backend. Tuning and sample-rate controls
follow the active preset, including for I/Q capture.

### Local channel notes

For Kraków, the [LPR Małopolska guide dated 9 December 2025](https://bip.lpr.com.pl/download/456%2Cfaq%2C04e848d3949a51d174b9affd6186f03b)
documents these analog channels:

| Frequency | Mode | Assignment |
| --- | --- | --- |
| 169.000 MHz | NFM | LPR channel 39 |
| 149.900 MHz | NFM | LPR ground coordination, U02 |

```
/usr/bin/python3 -m hog --radio aiov2 --mode NFM --frequency 169.000 --squelch 8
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

The examples use the system Python so Debian's `python3-numpy` and
`python3-serial` packages are available even when a shell virtual environment
is active. AIO support additionally needs `librtlsdr0`; the native library is
loaded only when selecting or detecting RTL-SDR. If the receiver is absent,
check its power with the installed `aiov2_ctl` helper and enable it with
`aiov2_ctl SDR on`. See the [AIO setup guide](https://hackergadgets.com/pages/hackergadgets-uconsole-rtl-sdr-lora-gps-rtc-usb-hub-all-in-one-extension-board-setup-guide).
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
carriers are labelled. Details and limits are in the
bench notes.

The first hardware check returned repeating data with a constant Q channel
in both hog and the installed `rtl_sdr` utility. Cycling the SDR rail with
`aiov2_ctl SDR off`, then `aiov2_ctl SDR on`, restored changing I/Q samples.
If that symptom recurs, close SDR clients before cycling the SDR rail.

## Meshtastic messages and LoRa settings

F6 opens the Meshtastic inbox over any receiver. On the AIO v2, fit the
LoRa antenna, turn on the LoRa rail and run `meshtasticd` with the
vendor's SX1262 configuration. The daemon owns the SPI radio. Hog connects
to its TCP client API at `127.0.0.1:4403`. The RTL-SDR can keep sweeping
or playing audio throughout. [AIO board setup](https://hackergadgets.com/pages/hackergadgets-uconsole-rtl-sdr-lora-gps-rtc-usb-hub-all-in-one-extension-board-setup-guide)

The [application menu environment](#python-environment-for-the-application-menu)
includes the Meshtastic TCP client. To open the panel directly from the
checkout, run the same Python as the menu entry.

```sh
.venv/bin/python -m hog --mesh
```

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

## AIO v2 desktop power controls

The optional Waybar button opens global module power controls independently of
the terminal UI. It matches the uConsole's neutral dark panel and shows how many
modules are powered on. Click **AIO** to switch SDR, GPS, LoRa or internal USB.
**Save energy** remembers the current radio settings and turns off SDR, GPS and
LoRa. **Restore radios** reinstates those settings, including after closing the
menu. USB is controlled separately; unmount attached drives before turning it off.

Install into the current user's existing Waybar configuration:

```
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

## Badger 2040 W remote head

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

```
tools/badger_install.py --run                # once, badge on USB: the app and the pairing
/usr/bin/python3 -m hog --badge              # hog's network when a radio is free; TCP and UDP port 47873
/usr/bin/python3 -m hog --badge --badge-ap wlan0    # ... on wlan0 now, offline while the link runs
/usr/bin/python3 -m hog --badge-ap wlan0            # the same once F5, b starts the link; b again gives wlan0 back
```

[badger/README.md](../badger/README.md) covers installing the app, hog's
network and the optional shared one, the firewall rule an inbound-filtered
uConsole needs, the buttons, the sleep setting for battery use and what
has been verified on the badge. The link is unencrypted and
unauthenticated beyond the network's password.

## Layout

| Path | Contents |
| --- | --- |
| `firmware/` | ESP-IDF project for the ESP32-C5, derived from [ESPsoup firmware](https://github.com/pit711/espsoup-firmware) and [ESP-SDR](https://github.com/ESPARGOS/esp-sdr) (GPL-3.0), reduced to the C5 target, plus SPECTRUMHOG additions in `firmware/main/hog/`. |
| `hog/` | The uConsole terminal UI, AC1200 Linux Wi-Fi and AIO v2 RTL-SDR backends, plus the C5 serial client (Python 3, pyserial, numpy). |
| `badger/` | The MicroPython app for a Pimoroni Badger 2040 W used as a second, e-paper head, and its guide. |
| `tools/` | Bench scripts, capture helpers, the offline UI audit (`ui_audit.py`), the badge installer and link probe (`badger_install.py`, `badge_probe.py`), the logo's picture files (`make_logo.py`) and the optional AIO v2 desktop power controls. |
| `docs/` | Research notes (`research.md`), hardware notes, protocol notes. |

## Building the firmware

Only the C5 needs this firmware; the AC1200 uses its Linux driver.
The [firmware guide](../firmware/README.md#toolchain) gives the pinned ESP-IDF
revision, build commands and uConsole flashing procedure.

## Running the UI

```
python3 -m hog                          # AIO v2 plus detected AC1200 companion
python3 -m hog --radio ac1200            # onboard Wi-Fi survey
python3 -m hog --radio c5 --survey       # Wi-Fi survey at start (network labels)
python3 -m hog --radio c5 --survey --survey-band 5 --survey-channel 36 --survey-dwell 250
python3 -m hog --radio c5 --band 5       # 5150 to 5910 MHz, cursor in that span
python3 -m hog --radio c5 --band 5lo     # 5150 to 5350 MHz
python3 -m hog --radio c5 --band 5hi     # 5470 to 5910 MHz
python3 -m hog --demo          # synthetic signals, no hardware
```

Needs Python 3.11 with `pyserial` and `numpy` (both in Debian) and a
truecolor terminal (falls back to 256 colours). If a receiver is absent or
stops answering, hog reports the failure and retries the selected type.
The spectrum receivers restore their gain and bandwidth after reconnect.
A command the C5 firmware rejects is shown and does not reconnect.

The start screen shows the SPECTRUMHOG mark over the name for a moment: a
hog with the peaks of a spectrum on its back and their trace drawn over
them. A terminal with sixel graphics (foot on the uConsole) draws the
picture's own pixels with smooth edges; any other draws it in sextant
cells, six pixels to a cell. The hog takes the text colour of the selected
theme.
The mark is as tall as the screen has rows to spare, 8 to 14; a terminal
with fewer than 21 rows shows the name alone. The first key ends the start
screen and is acted on. `F4` shows the mark again in the About panel, with
the version, the session's receivers, the colour theme and the licence.

The mark is the project's logo, kept as its pixels in
`hog/data/logo.png`: two tones, the ground and the hog
([NOTICE](../NOTICE) records where it came from). `hog/logo.py` draws every
size from those pixels, and the Badger 2040 W shows the same hog on its
start screen, in its menu's About page and as its launcher icon.
`tools/make_logo.py --from IMAGE` takes another picture, a light drawing
on a dark ground (it needs `python3-pil`), and without arguments rewrites
the badge's copies.

### Colour themes

| Theme | Look |
| --- | --- |
| WarHog (`warhog`, the default) | Dark teal panels, a cream trace, coral selections and a blue-to-salmon waterfall with yellow at the top |
| DOS cyan (`dos-cyan`) | The EGA cyan of DOS menus on a dark teal screen, with a black-on-cyan status bar and selection, cyan frames and dimmed accents |
| Neon (`neon`) | Saturated cyan, magenta, lime and yellow on near-black |
| Grayscale (`grayscale`) | No hue. Near-black ground, light grey text, and black on light grey for the status bar, selection and cursor. Alerts are white and warnings the step under them. Altitude bands and map features stay separate greys; the legend still names the bands |

F9 switches to the next theme from any view, panel or frequency entry, and
repaints at once; reception is not interrupted. Like Ctrl-L and F10 it is
listed in the keyboard help, not in the feature menu. A terminal session saves the choice in
`~/.config/spectrumhog/theme` (under `$XDG_CONFIG_HOME` when that is set to
an absolute path) and the next session starts with it. `--theme NAME` selects
a theme for one run and leaves the saved choice alone. DOS cyan and Neon keep the
meaning of every colour: warnings stay orange, alerts red, the cursor and
selected aircraft yellow, and the altitude bands keep their hues. Grayscale
keeps those roles and drops the hues. Flat spectrum columns use the theme's
waterfall scale as a heatmap, as described under spectrum views.

### Feature menu and search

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

Press F7 in the main view or menu to find an action across all available
groups. Try `gain`, `log` or `F6`. Search matches the beginnings of words
in action names, descriptions and groups. You can type `freq` for frequency.
Words ignore case. A one-letter shortcut keeps its case, so
`g` and `G` put different gain controls first. Up/Down selects a result.
Enter runs it. While searching, `q` and `h` are letters. Use F1 for help,
Backspace to correct a letter, Ctrl-U to clear the query and Esc to return.
You can also paste one line of up to 64 ASCII characters.

| Group | Features |
| --- | --- |
| Spectrum | Panoramas, live spectrum, signal candidates and AIO v2 span occupancy |
| Wi-Fi | AC1200: run/configure a passive survey and inspect networks; with `--monitor`, listen continuously and inspect stations. C5: also compare FFT-derived channel occupancy |
| Decoders | BLE and analog video on supported receivers, TETRA on AIO v2 |
| Audio (AIO) | FM, AM, NFM, USB, LSB and CW listening, volume, mute, station seek and voice squelch |
| Aircraft (AIO) | ADS-B, airband listening, telemetry, sorting/filtering, map and history |
| Receiver | Frequency, gain, acquisition settings for the current mode, and radio diagnostics |
| Display | Spectrum style, peak hold, labels and dB range |
| Session | Pause or resume, capture I/Q, read the event log, About (F4), Badger badge (F5), Meshtastic messages (F6), ELRS bench setup (F8), help and quit |

You see the groups and actions available for the current receiver and view.
Browsing the menu sends no receiver commands.

### Reading the header and status bars

The top bar puts the active workflow first and highlights it when space
allows. The main view keeps the menu, help, quit and cursor frequency
visible at every supported size.
The upper bar also shows the host battery percentage, instantaneous battery
power in watts and a local 24-hour clock. `CHG` marks power flowing into the
battery; discharging watts measure battery draw, not the receiver alone. `FULL`
and `IDLE` mark a full battery and a battery that is not charging. `?` marks an
unknown charge state, and `--` marks unavailable readings. Charging watts do
not measure total device consumption from the charger. Readings come from the
first internal Linux battery by name and refresh every five seconds, including
while reception is paused or disconnected. On narrow terminals, watts, then
the battery readout, then the clock yield to the current workflow, essential
shortcuts and frequency.
Inside a panel, the header shows Esc to return and F10 to quit; the panel
provides its own controls. Frequency entry shows Enter to tune and Esc to cancel.
The bottom bar prioritizes actions for the current view: tuning and pause for
spectrum work, channel and hopping controls for BLE, and seek, volume, mute or
squelch for audio. Pause/resume, mute/unmute and BLE hop/hold hints describe
the next action. Rate, FFT and averaging hints appear only in live mode.
C5 continuous acquisition fixes FFT size and averaging, so those two controls
appear only for snapshots; its sample rate remains adjustable. The continuous
acquisition hint appears only on the C5.
On a short screen without an audio plot, look just above the bottom border
for any pause and tuning keys missing from the bar. On a narrow screen the
receiver's current measurement takes priority over its firmware version.
The mode and operating state keep their places in the title as extra details
drop away.

### Moving around help

Use `h`, `?` or F1 for help in the current view. In search and the message
editor use F1. Finish or cancel frequency entry before opening help.
At 40×12 we give you four lines of help at a time. Press Shift-Tab from the
first section to get straight to the notes. Tab jumps to the next section,
Shift-Tab to the previous one. The top line tracks the section and, on wide
screens, the column to read. PgUp and PgDn still move by a page.

Esc, `q` or Enter returns to the same panel and selection. Airband keeps its
inline help. Tab pages it, and Esc/`q`/`L` ends listening. Tab still cycles
modes in the main view.

### Reading the spectrum and waterfall

The waterfall separator shows the level at the cursor, on the same relative
dB scale as the axis, and the left edge of the waterfall is how far back the
oldest row is. The menu bar keeps that frequency. When it sits outside the
span on screen, the separator says so and a chevron marks the edge. Switching
bands restores the cursor that band last had, and `--band 5` (also `5lo` and
`5hi`) starts inside that span. Network labels carry the survey RSSI of the
strongest networks in the span on screen;
colour follows channel width (20 / 40 / 80 / 160 MHz), and that key is drawn
on the waterfall rule when the line has room. Detected signals are diamonds
on the frequency axis. The cursor reading moves around nearby diamonds
when space permits. Press `s` to list frequency, candidate type, level,
width and the nearest surveyed name. Press `o` for Wi-Fi channel power
and how often each channel was busy over the last 8 seconds.
The gutter marks the middle of the waterfall and the oldest row once
those rows exist. Levels are relative and use no dBm calibration.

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
[carrier label notes](carriers.md) describe every rule, the evidence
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

The capture panel refreshes its frequency and sample rate as queued controls
take effect. Enter saves the settings last shown for that request; later
controls do not change it. Multiple confirmed captures remain queued, and
the receiver returns to the selected frequency after each completed capture.

For the C5, survey settings apply to key `5` and to `--survey` at
startup. Open `S` to cycle the band with `b`, the dwell with `d`, and the
channel with Left/Right;
Enter starts the scan. Channel `0` means all channels. A single channel needs
an explicit `--survey-band 2.4` or `5`; the driver may further restrict it to
the configured country plan. Scans are passive and synchronous: spectrum
acquisition pauses until the scan completes, and a full scan at 1500 ms
dwell can take over a minute. The last successful scan replaces the network
list; a failed scan preserves it and returns to the previous mode.

Single-channel scans and uptime/heap diagnostics need SPECTRUMHOG firmware
0.2.0 (`SURVEYCHAN` and `HOGSTAT` in `CAPS`). Band scans, temperature, and LED
control work with 0.1.0. The diagnostics panel displays the time of its last
sample; opening it or pressing `r` requests fresh data. Status and LED
commands briefly stop a continuous-spectrum or BLE stream, then resume it.
The selected LED state is preserved across surveys and resets at board boot.

## Checks

The terminal UI checks cover menu
search, compact layouts and help navigation. The UI usability audit
records the earlier findings and offline validation.

The AC1200 integration record includes its
interface and passive-scan checks.

Run the host suites from the repository root; neither opens a receiver:

```
/usr/bin/python3 -m unittest discover -s tests
/usr/bin/python3 -m unittest discover -s firmware/tests
```

`tools/ui_audit.py` draws every view and panel of each receiver from fixture
state at eight terminal sizes, about 2,900 frames in a minute, and opens no
receiver either. It reports, per call site, text that a width limit or the
screen edge cut and text drawn over other text, and saves each frame as plain
text. Names and SSIDs that end at the border are expected; fields joined by
` | ` are not, and the summary counts those separately.

```
/usr/bin/python3 tools/ui_audit.py                         # frames and report.txt in a new temp dir
/usr/bin/python3 tools/ui_audit.py --sizes 60x27 --only 'acm/*'
/usr/bin/python3 tools/ui_audit.py --sweep                 # main views at 160 sizes, for crashes
/usr/bin/python3 tools/ui_audit.py --contrast              # also list text below 4.5:1
/usr/bin/python3 tools/ui_audit.py --show acm/WIFI/stations ENTER   # one frame in this terminal
```

After installing firmware 0.2.0, exercise diagnostics, LED restoration,
single-channel scans on both bands, and spectrum acquisition after scanning:

```
python3 tools/c5_radio_check.py --port /dev/ttyACM0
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
/usr/bin/python3 -m hog --list-devices
/usr/bin/python3 -m hog --radio aiov2 --serial YOUR_SERIAL --frequency 98.0 \
  --frames 60 --size 124x27 --dump /tmp/hog-live.txt
```

Inspect the saved frame for a connected receiver and a spectrum. A completed
frame count alone is not an acquisition check: the app keeps drawing while
waiting for absent or disconnected hardware. Recorded hardware results and
their limits are in the bench notes.

To watch the automatic gain loop, AFC and the reference-error estimate on a
live channel without the UI or a sound device, stream it for a few seconds
with the bench probe; it prints the tuner gain, ADC peak, clipping, SNR,
carrier offset, AFC and ppm vote per 100 ms block:

```sh
/usr/bin/python3 tools/rf_probe.py --mode FM 98.0
/usr/bin/python3 tools/rf_probe.py --mode AM --seconds 8 126.125
```

To inspect the display without a terminal or radio, render a fixed number of
demo frames and save the last one as text:

```
python3 -m hog --demo --frames 12 --size 124x27 --dump /tmp/hog-frame.txt
```

`--frames` takes a positive count; `--fps` takes a finite, positive frame rate
(12 by default). `--size` needs at least 40 columns and 12 rows. Interactive
runs need a terminal on both input and output; use `--frames` in scripts.
If an interactive terminal shrinks below 40x12, hog shows a resize prompt
and keeps the current view and open panel. Resize it to resume the display,
or press `q` or Ctrl-C to quit. Other keys are ignored while the panel is hidden.

## Troubleshooting

| Symptom | Next check |
| --- | --- |
| `No module named numpy` or `serial` | Install the base dependencies above and use `/usr/bin/python3` from the repository root. |
| No RTL-SDR in `--list-devices` | Check USB and the AIO SDR power state. The app does not turn on the rail; see [receiver dependencies](#receiver-limits-and-dependencies). |
| Receiver reports busy | Close the other SDR client or decoder service using that receiver, then let hog reconnect. USB enumeration alone does not claim the device. |
| Wrong receiver view | Press `F3` in the main view to switch registered receivers. Discovery runs at startup; reconnect does not change the selected receiver. Use `--radio ac1200` for standalone stock Wi-Fi. |
| No AC1200 in `--list-wifi` | Check its USB connection/power, `lsusb` for `0e8d:7961`, and the `mt7921u` driver. Interface names can change; do not assume `wlan1`. |
| AC1200 scan fails or reports busy | Read the error in `i` or the log. Check scan privileges and retry after another Wi-Fi scan completes; hog does not disconnect NetworkManager or change interface mode. |
| AC1200 `--monitor` refuses to start | The interface must start managed and unassociated, and mode changes need root or `sudo -n`. Read the error in the log; if a killed session left the card in monitor mode, restore it with `sudo iw dev wlan1 set type managed` (use your interface name) and restart. |
| No 6 GHz results | Inspect the enabled frequencies in `iw phy PHY info`; use the PHY from `--list-wifi`. A supported band does not guarantee channels are enabled or that an AP was received. |
| `interactive mode needs a terminal` | Run in a terminal, or supply `--frames N` for a bounded headless run. `--dump` by itself does not select headless mode. |
| Audio error or silence | Check the displayed playback error, `aplay` availability and default ALSA output, then application mute/volume and AM/NFM squelch. A spectrum does not establish decoded audio. |
| No aircraft | Check decoder status, data age and the reception filter. Fresh decoder updates with zero aircraft can mean no traffic was received; press `7` to retry a failed decoder. |
| Aircraft map has no receiver position | Check the configured gpsd endpoint and fix, or supply both `--receiver-lat` and `--receiver-lon`. `--no-gps` disables the watcher. |
| C5 flashing stops with `Packet content transfer stopped` | Use the [uConsole flash wrapper](../firmware/README.md#build-and-flash), which handles the CM5 USB polling quirk. |

## Analog VTX video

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
on hardware, or sensitivity across transmitters. See the
live bench results.
For a synthetic moving picture, run `python3 -m hog --demo`, tune `5880` with
`f`, and press `6`. The overlay labels this as demo video.

`--video-port 8767` exposes fresh measured C5 rows at
`http://127.0.0.1:8767/video.mjpg` for Fusion Console's existing video input.
It requires Pillow, preserves missing rows, and sends black when sync or
fresh-row coverage is insufficient. See the [Fusion Console setup and
validation limits](fusion-video.md).

## Hardware validation history

The AC1200 migration and validation notes are in
the integration record. The C5 measurements below
are historical and do not describe the replacement Wi-Fi card.

C5, 2026-10-22: firmware flashed and verified on the XIAO ESP32-C5 (8 MB
flash). Measured on the uConsole over USB: 2.4 GHz panorama 26 sweeps/s, 5 GHz panorama (19 steps)
2.8 sweeps/s, live 1024-point spectra 44 fps, continuous spectra 418 lines/s,
BLE catcher 50 packets/s with valid CRC on one channel, Wi-Fi survey of 22
networks in 1.5 s. The bench record describes the USB stall seen on the
CM5 host and how the flash wrapper handles it. USB bench notes

AIO v2 RTL-SDR, measured 2026-10-30 on the same uConsole: FM panorama (20
steps of 1 MHz) 0.9 sweeps/s, live 1024-point snapshots paced to 25 fps,
The default 1090 MHz preset streams at 2.4 MS/s through readsb. Per-step timing

## Licence

SPECTRUMHOG is GPL-3.0. The firmware derives from GPL-3.0 work by ESPARGOS
and ESPsoup. [Licence](../LICENSE) · [Project credits](../NOTICE) · [Firmware lineage](../firmware/NOTICE)
