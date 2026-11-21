# SPECTRUMHOG

A spectrum analyser and Wi-Fi survey terminal for the ClockworkPi uConsole.
The receiver workspace combines the HackerGadgets AIO v2 RTL-SDR, Seeed
XIAO ESP32-C5 and onboard HackerGadgets AC1200 Wi-Fi card.
The AIO supplies live spectra, panoramas, waterfalls, audio and raw I/Q.
The C5 supplies 2.4/5 GHz spectra, BLE and sparse analog video reception.
The AC1200 supplies passive Wi-Fi surveys through its Linux driver, with
network frequency, received signal level and advertised channel width, and
its live monitor views (networks and stations on 2.4, 5 and 6 GHz) when
selected as a receiver. All belong to the same UI. Beside AIO or C5 the
card also stays as a survey companion, idle until a scan is requested;
those scans leave AIO spectrum, audio and aircraft reception running.

```
 AIO v2 RTL-SDR -------- librtlsdr / raw I/Q ------> hog spectrum / audio / ADS-B
 XIAO ESP32-C5 --------- USB serial --------------> hog GHz spectrum / BLE / video
 AC1200 companion ------ Linux mt7921u / iw -------> hog Wi-Fi survey beside AIO/C5
 AC1200 receiver ------- stock monitor mode ------> hog live networks + stations
```

With its stock driver, the AC1200 supplies Wi-Fi observations only. An
experimental [USB2 snapshot backend](docs/mediatek-snapshots.md) requires the
pinned snapshot-only driver and firmware; automatic raw-spectrum routing stays
disabled until hardware validation. Its survey and monitor views do not claim
a 2.4/5/6 GHz FFT, non-Wi-Fi signal coverage or analog VTX video. Detected
AIO, C5 and AC1200 receivers join the session automatically. Press `F3` in
the main view to switch receivers, retaining each receiver's settings;
selecting the AC1200 takes it into monitor mode and restores managed mode
when you leave.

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
/usr/bin/python3 -m hog                 # AIO spectrum; AC1200 scans on U and is live on F3
/usr/bin/python3 -m hog --radio aiov2    # same session; keep retrying if AIO is off
/usr/bin/python3 -m hog --radio aiov2 --port /dev/ttyACM0  # explicit AIO + C5 + AC1200
/usr/bin/python3 -m hog --radio ac1200   # standalone Wi-Fi survey view
/usr/bin/python3 -m hog --radio ac1200 --monitor  # standalone live monitor for the whole run
/usr/bin/python3 -m hog --list-wifi      # identify the onboard Wi-Fi interface
```

| Optional function | Additional dependency |
| --- | --- |
| AC1200 Wi-Fi survey | `sudo apt install iw`; working `mt7921u` driver and scan privileges ([setup below](#ac1200-wi-fi-survey)) |
| AIO v2 spectra and I/Q capture | `sudo apt install librtlsdr0` |
| FM, AM/NFM, USB/LSB/CW or aircraft cue playback | `sudo apt install alsa-utils` for `aplay` |
| Airband speech-follow scan | Optional `webrtcvad-wheels` in the Python environment running hog; [setup below](#airband-speech-follow) |
| Aircraft decoding | [wiedehopf/readsb on `PATH`](#aircraft-and-airband) |
| Aircraft GPS position | A working [gpsd service and receiver fix](#aircraft-map-and-rewind); manual coordinates also work |
| Aircraft sighting log | None; `--aircraft-log FILE` writes [JSON lines](#sighting-log) |
| RDS, CTCSS and audio recording | None; see [FM audio](#fm-broadcast-audio), [analog voice](#analog-amnfm-voice) and [audio recording](#audio-recording) |
| C5 reception | [Build and flash the C5 firmware](firmware/README.md) |
| C5 video feed for Fusion Console | `sudo apt install python3-pil`; [capture profile and launch guide](docs/fusion-video.md) |
| Badger 2040 W e-paper head (`--badge`) | A Pimoroni Badger 2040 W paired over USB; NetworkManager and `sudo apt install python3-dbus` for hog's own Wi-Fi network, so that no other network is needed; [install and controls](badger/README.md) |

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

Jump to [AC1200 Wi-Fi survey](#ac1200-wi-fi-survey),
[AIO receiver selection](#aio-v2-rtl-sdr),
[FM audio](#fm-broadcast-audio), [analog voice](#analog-amnfm-voice),
[audio recording](#audio-recording),
[aircraft and airband](#aircraft-and-airband),
[map and rewind](#aircraft-map-and-rewind),
[C5 controls](#running-the-ui), the [Badger 2040 W head](#badger-2040-w-remote-head),
[troubleshooting](#troubleshooting), [checks](#checks), or
[firmware build](firmware/README.md).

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
[firmware review and setup recipe](docs/pocket-usb-firmware.md) before hardware
bring-up. Host writes and optional telemetry do not prove trainer acceptance.

The C5 and AC1200 chips can transmit their supported Wi-Fi/Bluetooth signals,
but their current project interfaces cannot transmit ELRS. The stock drone
also lacks the sensing needed for reliable automatic takeoff and landing;
this feature does not arm or fly it. See the [ELRS setup guide](docs/elrs.md)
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

`F3` selects the AC1200 itself: the companion releases the interface, the
card enters monitor mode, and the same tables fill live with networks and
stations across 2.4, 5 and 6 GHz (`t` holds a channel, `Tab` shows
stations). Leaving that receiver, or quitting, restores managed mode and
NetworkManager state. A scan still in flight has to finish before the
switch; the status bar says so. Spectrum and video remain the snapshot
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
the [build, backup and validation procedure](docs/mediatek-snapshots.md):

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
airband listening and 1090 MHz aircraft decoding. HF direct sampling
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
while a compact audio layout hides the plot. The cursor's level readout uses
its source bin; the displayed bars retain the strongest signal in each screen
column. Traces and the receding grid use solid, anti-aliased
Sixel lines on supported terminals, through the same graphics path as the
aircraft icons. Other terminals use solid sextant blocks. Click or drag the
front frequency axis to tune; the wheel and keyboard tuning still work.
`p` shows peak hold, `w` toggles carrier candidates, and `x` clears history
in either view. Levels remain relative dB. The same view is available on C5.
See the spectrum view audit for fixes, validation and
rendering costs.

Press `d` to set a **delta marker** at the cursor. The readout then reports
the cursor's offset from the marker and the level difference between the two
source bins, both live, so a modulation sideband, a channel spacing or the
drop into an adjacent channel can be read directly: `Δ +600 kHz -15 dB`.
The flat view draws the marker as a dotted line with `△` on the axis; the
isometric view draws it on the front plane. `d` on the marker, or `D`
anywhere, clears it; `d` elsewhere moves it. The marker stays through band
and mode changes and is simply not reported while it lies outside the
displayed span. It is available in both spectrum views, in the panorama and
live modes, and on the spectrum shown beneath the audio modes.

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

### Aircraft and airband

For **aircraft transponders**, press `7` or start with
`--radio aiov2 --mode ADSB`. The receiver stays at 1090 MHz and decodes
Mode S / ADS-B messages through `readsb`. Up/Down selects an aircraft;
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
needed. [Audio provenance and regeneration](hog/data/aircraft-audio/README.txt)
are included with the clips.

To hear **pilot and controller voice** from the aircraft view, press `L`.
The AIO v2 has one tuner, so it cannot receive 1090 MHz and a 118–137 MHz
voice channel at the same time: hog closes the decoder, retunes to the
listening channel and plays AM audio through the same `aplay` output as the
other audio modes. Cached aircraft keep aging while the listening panel is
open, and the rewind history records a reception gap. Esc or `L` closes
the panel and restarts 1090 MHz decoding
from a fresh stream; aircraft reappear as new messages arrive.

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
and returns to ADS-B. The buffer uses at most about 28.8 MB of PCM storage,
plus a temporary copy of the selected segment during replay. It does not
write files; use `C` to save WAV recordings.

The dedicated listening panel keeps `ADS-B PAUSED` visible. Larger terminals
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

The bundled [Kraków/Balice list](hog/data/airband-channels.json) contains Tower,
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

Speech follow needs the optional
[`webrtcvad-wheels`](https://github.com/daanzu/py-webrtcvad-wheels) package.
From this checkout, after installing the base dependencies above:

```sh
sudo apt install python3-venv
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install webrtcvad-wheels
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
The single tuner also pauses 1090 MHz decoding throughout airband listening.
See the [research and implementation plan](docs/airband-follow.md) for related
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

Press `s` to cycle sorting by address, most recent message, highest barometric
altitude, nearest range (when a receiver location is available), and strongest
signal. Press `f` to cycle the list filter: all, positioned, airborne, or ground.
Airborne requires a reported numeric barometric altitude; ground requires the
decoder's explicit ground indication. Missing status stays unknown. The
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

Press **`A`** to colour aircraft by reported barometric altitude band: ground
grey, then orange below 5,000 ft, lime below 10,000, cyan below 20,000, blue
below 30,000, purple below 40,000 and magenta above. The map shows the swatches
beside the range caption, or on its legend row when that is full; the list and
sidebar rows use the same colours. The selected aircraft stays yellow and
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
The detail panel also shows registration, aircraft type and description when
the decoder supplies them, plus MLAT/TIS-B field provenance for values still
present. These are decoder-provided metadata, not an independent identity check.
Documented codes are explained beside their values: emergency squawks and the
VFR conspicuity codes, readsb's source types, the DO-260B emitter categories
(for example `A3 (large, 75,000 to 300,000 lb)`), emergency states and the
ADS-B version. Undocumented codes stay bare. With a receiver position and a
reported altitude, the panel adds a derived **look direction**: the true
bearing and the elevation above the horizon, with the **slant range**. They
assume a spherical Earth and a receiver at sea level, and use the geometric
altitude when reported, otherwise the barometric one; a ground report counts
as that sea-level height. Earth curvature is included, so a 35,000 ft aircraft
reaches the horizon near 200 NM. They help point binoculars; they are not a
measurement of where the aircraft is.
The list adds ground speed and track as soon as both columns fit, before the
wider vertical-rate and squawk layout. With a receiver reference, range and
bearing take priority, with motion columns added when space permits.
Signal level is relative dBFS, not calibrated dBm. `--` means unavailable;
a detected transponder need not provide a position or a callsign. Aircraft
and positions older than 60 seconds are removed from the current view;
message and position ages are shown separately. Field meanings follow
[readsb's telemetry format](https://github.com/wiedehopf/readsb/blob/dev/README-json.md).
This mode receives 1090 MHz traffic only; it does not receive 978 MHz UAT
or decode legacy Mode A/C replies.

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

Aircraft mode needs the [wiedehopf/readsb executable](https://github.com/wiedehopf/readsb#how-to-install--build)
on `PATH`. If it is missing, the app reports the dependency and keeps the
receiver connected so another mode can be selected. A stopped or stalled
decoder reports an error; press `7` to retry after resolving it. Hog feeds its own
continuous 2.4 MS/s I/Q stream to a private decoder process; no readsb service,
internet connection or web map is needed. GPS uses the configured gpsd socket.
Close any other program or service
using the RTL-SDR before starting hog. The selected device, serial and PPM
correction remain those of hog's AIO backend. Tuning and sample-rate controls
are fixed in aircraft mode, and I/Q capture uses 1090 MHz at 2.4 MS/s.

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
A narrower choice is kept for the live spectrum. Panorama tiles, 1090 MHz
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

[badger/README.md](badger/README.md) covers installing the app, hog's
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
The firmware is pinned to ESP-IDF master commit
`25fe69f946311abdaf9ad56591f25fedbc20ac98` (the same commit ESP-SDR and
ESPsoup pin for the C5). See `firmware/README.md`.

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
([NOTICE](NOTICE) records where it came from). `hog/logo.py` draws every
size from those pixels, and the Badger 2040 W shows the same hog on its
start screen, in its menu's About page and as its launcher icon.
`tools/make_logo.py --from IMAGE` takes another picture, a light drawing
on a dark ground (it needs `python3-pil`), and without arguments rewrites
the badge's copies.

### Colour themes

| Theme | Look |
| --- | --- |
| DOS cyan (`dos-cyan`, the default) | The EGA cyan of DOS menus on a dark teal screen: black-on-cyan status bar and selection, cyan frames and spectrum, and dimmed accents that are easier on the eyes in a long session |
| Neon (`neon`) | Saturated cyan, magenta, lime and yellow on near-black |

F9 switches to the next theme from any view, panel or frequency entry, and
repaints at once; reception is not interrupted. Like Ctrl-L and F10 it is
listed in the keyboard help, not in the feature menu. A terminal session saves the choice in
`~/.config/spectrumhog/theme` (under `$XDG_CONFIG_HOME` when that is set to
an absolute path) and the next session starts with it. `--theme NAME` selects
a theme for one run and leaves the saved choice alone. Both themes keep the
meaning of every colour: warnings stay orange, alerts red, the cursor and
selected aircraft yellow, and the altitude bands keep their hues.

From the main view, `/` or F2 opens the feature menu. Left/Right or Tab changes
the group; Shift-Tab returns to the previous group. Up/Down selects an action
and Enter runs it. The highlighted action shows its direct shortcut and a
short explanation. Shortcuts and their aliases work within the displayed group;
menu navigation takes priority. Esc closes the menu without
changing reception. The menu first opens on the active workflow, then remembers
the last group and retains each group's selected action while browsing.
Wide terminals show a clickable category rail with action counts; compact
terminals use clickable previous/next arrows.
At 40x12, the group name, complete action details and navigation hints stay
visible while the action list scrolls. An asterisk marks a current mode or
enabled setting; toggle labels describe the action that Enter will perform.

| Group | Features |
| --- | --- |
| Spectrum | Panoramas, live spectrum and signal candidates |
| Wi-Fi | AC1200: run/configure a passive survey and inspect networks; with `--monitor`, listen continuously and inspect stations. C5: also compare FFT-derived channel occupancy |
| Decoders (C5) | BLE advertisements and channel hopping; analog VTX video |
| Audio (AIO) | FM/AM/NFM listening, volume, mute, station seek and voice squelch |
| Aircraft (AIO) | ADS-B, airband listening, telemetry, sorting/filtering, map and history |
| Receiver | Frequency, gain, acquisition settings for the current mode, and radio diagnostics |
| Display | Spectrum style, peak hold, labels and dB range |
| Session | Pause/resume, I/Q capture, event log, keyboard help, quit, ELRS bench setup, About (`F4`: the logo, the version, the session's receivers and the licence) and the Badger 2040 W badge (`F5`: its link, battery and settings) |

Only controls that apply to the current radio and view appear in each group;
empty groups are omitted. Mode launchers stay available in their task group.
Browsing the menu sends no receiver commands. All existing direct shortcuts
remain available; the top bar uses the same task groups, puts the active
workflow first and highlights it when space allows. In the main view, menu,
help, quit and the cursor frequency stay visible at every supported size.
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
Use the feature menu for actions that do not fit the bottom bar.

The C5 and AIO keyboard references follow. Generate the combined
receiver reference with `python3 -m hog --keys aiov2-wifi`. The standalone
references are `python3 -m hog --keys ac1200`, `python3 -m hog --keys aiov2`
and `python3 -m hog --keys c5`. These commands open no hardware or terminal.
The option cannot
be combined with launch options.

Outside frequency entry, `h`, `?` and F1 open help for the current panel.
Esc, `q` or Enter returns to that same panel and selection. Airband keeps its
inline help: Tab pages it, and Esc/`q`/`L` ends listening. Tab still cycles modes
in the main view.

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
| PANO, LIVE, BLE, WIFI, vtx | `a` | Automatic gain | Enable the receiver's automatic gain control. |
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
| PANO, LIVE, BLE, WIFI, elrs (Pocket USB), features, signals, signal_info, log, radio, capture, elrs, about, badge, survey, aps, channels, vtx | `h` / `?` / `F1` | Keyboard help | Read shortcuts and measurement limitations. |
| PANO, LIVE, BLE, WIFI | `q` | Quit | Close the application and release the receiver. |
| PANO, LIVE, BLE, WIFI | `F8` | ELRS drone setup | Open Air65 II bench setup and telemetry for a CRSF module bridge or Pocket USB trainer. |
| PANO, LIVE, BLE, WIFI | `F4` | About SPECTRUMHOG | Show the logo, the version, the session's receivers and the licence. |
| PANO, LIVE, BLE, WIFI | `F5` | Badger 2040 W badge | Show the e-paper badge's link, battery and settings; start or stop the link. |
| All contexts | `F10` / `CTRL-C` | Quit from any context | Close the application, including from panels and frequency entry. |
| All contexts | `CTRL-L` | Redraw screen | Repaint the terminal from any view; keep reception, selection and pending input. |
| All contexts | `F9` | Next colour theme | Switch to the next colour theme (DOS cyan, Neon); the choice is kept for later sessions. |
| PANO, LIVE, BLE, WIFI | `/` / `F2` | Feature menu | Browse grouped controls for the active receiver. |
| PANO, LIVE, BLE, WIFI | `TAB` | Next mode | Cycle panorama, live spectrum and BLE when supported. |
| PANO, LIVE, BLE, WIFI | `7` | Aircraft unavailable | Aircraft reception needs AIO v2 RTL-SDR. |
| BLE | `LEFT` | Previous BLE channel | Lock to the previous advertising channel. |
| BLE | `RIGHT` | Next BLE channel | Lock to the next advertising channel. |
| BLE | `t` | Stop channel hopping | Toggle hopping across advertising channels 37-39. |
| WIFI | `SPACE` | Pause reception | Pause/resume the returning view; the survey still finishes. |
| elrs (Pocket USB), signals, signal_info, log, radio, capture, elrs, about, badge, survey, aps, channels | `ESC` / `q` | Close panel | Return to the underlying view. |
| elrs (Pocket USB), signals, signal_info, radio, capture, elrs, about, badge, help, survey, aps, channels | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Up/Down move one row; Page Up/Down move a page; Home/End choose the first/last row. |
| elrs (Pocket USB) | `c` | Connect Pocket USB trainer | Props off; verify trainer mapping and physical ARM ownership. Open Pocket USB and request fixed minimum-throttle bench channels. |
| elrs (Pocket USB), elrs | `d` | Disconnect ELRS transport | Stop outgoing channels and close the serial port; this sends no landing command. |
| features | `ESC` / `q` / `/` / `F2` | Close feature menu | Return to the view without running the selected action. |
| features | `LEFT` / `RIGHT` / `TAB` / `SHIFT-TAB` | Change workflow | Left and Shift-Tab choose the previous workflow; Right and Tab choose the next. |
| features | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select action | Up/Down select a row; Page Up/Down move a page; Home/End choose the first/last action. |
| features | `ENTER` | Run selected action | Run the selected action, or use its shortcut or alias in the current workflow. |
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

<!-- BEGIN GENERATED KEYS aiov2 -->
### AIO v2 keyboard reference

Generated by `python3 -m hog --keys aiov2`.
Context names identify the main receiver mode or the panel that owns input.
Keys separated by `/` share a control; the meaning states directional differences.
Shortcuts remain available when compact menus or footers hide their hints.

| Context | Keys / aliases | Action | Meaning |
| --- | --- | --- | --- |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `1` | FM panorama | Sweep the default band; restore its saved cursor. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `2` | Next panorama preset | Switch band and start its panorama sweep. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `3` | Live spectrum | Inspect the spectrum at the cursor frequency. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `ENTER` | Live spectrum | Inspect the spectrum at the cursor frequency. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `s` | Signals | Inspect carrier candidates; Enter tunes, i explains. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `4` | FM broadcast audio | Listen to 88-108 MHz mono FM; requires aplay. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `5` | NFM voice | Listen to analog narrowband FM; requires aplay. Voice tunes 29.05-1740 MHz. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `6` | AM voice | Listen to analog AM voice; requires aplay. Voice tunes 29.05-1740 MHz. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `8` | USB voice | Listen to upper sideband, 300-2700 Hz above the dial frequency; requires aplay. Tunes 0.35-1740 MHz, except 28.8 up to 29.05 MHz. The 250 kHz LO offset stays on one HF path. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `9` | LSB voice | Listen to lower sideband, 300-2700 Hz below the dial frequency; requires aplay. Tunes 0.35-1740 MHz, except 28.8 up to 29.05 MHz. The 250 kHz LO offset stays on one HF path. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `0` | CW | Listen to CW with the dial carrier as a 700 Hz tone in a 500 Hz filter; requires aplay. Tunes 0.35-1740 MHz, except 28.8 up to 29.05 MHz. The 250 kHz LO offset stays on one HF path. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, airband | `-` | Volume down | Lower audio playback volume by ten percent. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, airband | `+` / `=` | Volume up | Raise audio playback volume by ten percent. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, airband | `m` | Mute audio | Toggle audio playback muting. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `j` | Seek previous station | Search downward for an FM broadcast candidate. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `k` | Seek next station | Search upward for an FM broadcast candidate. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `ESC` | Stop station seek | Stop the current FM broadcast search. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, airband | `,` | Lower voice squelch | Lower squelch by 1 dB; zero opens the audio. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, airband | `.` | Raise voice squelch | Raise squelch by 1 dB to reject weaker audio. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `7` | Aircraft / ADS-B | Receive 1090 MHz aircraft reports; requires readsb. Selecting aircraft mode again retries a stopped decoder. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `S` | Wi-Fi survey settings | Wi-Fi survey is unavailable on AIO v2. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `W` | Wi-Fi networks | Wi-Fi survey is unavailable on AIO v2. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `o` | Span occupancy | Fraction of this span's bins at or above the noise floor + 8 dB, over eight seconds. Levels stay uncalibrated dBFS. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, airband | `f` | Enter frequency | Type a frequency in MHz; Enter tunes, Esc cancels. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, airband | `g` | Gain down | Lower receiver gain by one step. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, airband | `G` | Gain up | Raise receiver gain by one step. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, airband | `a` | Automatic gain | AIO: hog steps the tuner gain on audio and aircraft streams; hardware AGC elsewhere. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `r` | Sample rate | Cycle the live spectrum sample rate. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `n` | FFT size | Cycle the live spectrum FFT size. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `v` | Spectrum averages | Cycle the number of spectra averaged per result. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `t` | Use continuous acquisition | Continuous acquisition needs C5; AIO v2 uses snapshots. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `i` | Radio diagnostics | Read receiver status; opening this briefly stops streams. |
| PANO, LIVE | `LEFT` / `RIGHT` | Tune frequency | Step the cursor or centre by 10 kHz. |
| PANO, LIVE | `PGUP` / `PGDN` / `HOME` / `END` | Tune page / band edges | Page keys step 20 MHz; Home/End choose panorama band or receiver-window edges. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `V` | Show isometric history | Switch flat spectrum/waterfall and isometric history. Changing the spectrum style keeps the receiver mode. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `p` | Enable peak hold | Toggle the peak trace for the displayed spectrum. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `w` | Hide labels | Toggle carrier candidates and surveyed network labels. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `z` | Automatic dB range | Fit the displayed level range to the received spectrum. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `d` | Delta marker at cursor | Reference the cursor; the readout then shows offset and level difference. Setting the marker again at its current reference clears it. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `D` | Clear delta marker | Remove the delta reference from the spectrum. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `[` | Lower dB floor | Lower the display floor by 5 dB; disable auto range. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `]` | Raise dB floor | Raise the display floor by 5 dB; disable auto range. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `{` | Lower dB ceiling | Lower the display ceiling by 5 dB; disable auto range. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW | `}` | Raise dB ceiling | Raise the display ceiling by 5 dB; disable auto range. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `x` | Clear spectrum history | Clear peak traces and the waterfall. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, airband | `SPACE` | Pause reception | Pause or resume receiver acquisition. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `c` | Capture I/Q | Review then save one I/Q snapshot (SigMF); briefly stops streams. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `l` | Event log | Inspect recent receiver events and errors. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, elrs (Pocket USB), features, signals, signal_info, log, radio, capture, elrs, about, badge, rds, aircraft, aircraft_stats | `h` / `?` / `F1` | Keyboard help | Read shortcuts and measurement limitations. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `q` | Quit | Close the application and release the receiver. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `F8` | ELRS drone setup | Open Air65 II bench setup and telemetry for a CRSF module bridge or Pocket USB trainer. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `F4` | About SPECTRUMHOG | Show the logo, the version, the session's receivers and the licence. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `F5` | Badger 2040 W badge | Show the e-paper badge's link, battery and settings; start or stop the link. |
| All contexts | `F10` / `CTRL-C` | Quit from any context | Close the application, including from panels and frequency entry. |
| All contexts | `CTRL-L` | Redraw screen | Repaint the terminal from any view; keep reception, selection and pending input. |
| All contexts | `F9` | Next colour theme | Switch to the next colour theme (DOS cyan, Neon); the choice is kept for later sessions. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `/` / `F2` | Feature menu | Browse grouped controls for the active receiver. |
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB | `TAB` | Next mode | Cycle panorama, live spectrum and BLE when supported. |
| LIVE, FM, NFM, AM, USB, LSB, CW | `b` | IF filter | Auto follows the sample rate. Audio stays at 1.2 MHz or wider. |
| FM, NFM, AM, USB, LSB, CW, airband | `C` | Record audio | Write the audio to captures/*.wav; voice modes skip closed squelch. |
| FM | `R` | RDS station data | Programme service, radiotext, type, clock and alternative frequencies. |
| FM | `LEFT` / `RIGHT` | Tune frequency | Step the cursor or centre by 100 kHz. |
| FM | `PGUP` / `PGDN` / `HOME` / `END` | Tune page / band edges | Page keys step 1 MHz; Home/End choose 88 / 108 MHz. |
| NFM, AM, USB, LSB, CW, airband | `e` | Noise reduction on | Spectral noise reduction of the voice audio. AM and NFM still track the carrier. |
| NFM, AM | `LEFT` / `RIGHT` | Tune frequency | Step the cursor or centre by 6.25 kHz. |
| NFM, AM | `PGUP` / `PGDN` / `HOME` / `END` | Tune page / band edges | Page keys step 1 MHz; Home/End choose 29.05 / 1740 MHz. |
| USB, LSB, CW | `LEFT` / `RIGHT` | Tune frequency | Step the cursor or centre by 1 kHz. |
| USB, LSB, CW | `PGUP` / `PGDN` / `HOME` / `END` | Tune page / band edges | Page keys step 100 kHz and skip 28.8 up to 29.05 MHz; Home/End choose 0.35 / 1740 MHz. |
| ADSB | `ENTER` | Aircraft telemetry | Inspect the selected aircraft's received telemetry. |
| ADSB | `L` | Listen to airband | Listen to AM; pauses ADS-B until Esc returns. |
| ADSB | `m` | Show aircraft map | Switch between the aircraft map and telemetry list. |
| ADSB | `s` | Sort aircraft | Cycle address, age, altitude, range or signal order. |
| ADSB | `f` | Filter aircraft | Cycle all, positioned, airborne and ground reports. |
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
| ADSB | `b` | IF filter | Ignored during ADS-B. Decoding and the airband scan stay on the sample-rate filter. |
| ADSB | `r` | Sample rate | Ignored during ADS-B reception; the stream stays at 2.4 MS/s. |
| ADSB | `n` | FFT size | Ignored during ADS-B reception. |
| ADSB | `v` | Spectrum averages | Ignored during ADS-B reception. |
| ADSB | `t` | Use continuous acquisition | Ignored during ADS-B reception. |
| ADSB | `LEFT` / `RIGHT` | Tune frequency | Ignored during ADS-B reception; the receiver stays at 1090 MHz. |
| elrs (Pocket USB), signals, signal_info, log, radio, capture, elrs, about, badge, rds, aircraft, aircraft_stats | `ESC` / `q` | Close panel | Return to the underlying view. |
| elrs (Pocket USB), signals, signal_info, radio, capture, elrs, about, badge, help, rds, aircraft, aircraft_stats | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Up/Down move one row; Page Up/Down move a page; Home/End choose the first/last row. |
| elrs (Pocket USB) | `c` | Connect Pocket USB trainer | Props off; verify trainer mapping and physical ARM ownership. Open Pocket USB and request fixed minimum-throttle bench channels. |
| elrs (Pocket USB), elrs | `d` | Disconnect ELRS transport | Stop outgoing channels and close the serial port; this sends no landing command. |
| features | `ESC` / `q` / `/` / `F2` | Close feature menu | Return to the view without running the selected action. |
| features | `LEFT` / `RIGHT` / `TAB` / `SHIFT-TAB` | Change workflow | Left and Shift-Tab choose the previous workflow; Right and Tab choose the next. |
| features | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select action | Up/Down select a row; Page Up/Down move a page; Home/End choose the first/last action. |
| features | `ENTER` | Run selected action | Run the selected action, or use its shortcut or alias in the current workflow. |
| signals | `ENTER` | Tune selected row | Tune the frozen selected signal, network or channel and close the panel. |
| signals | `i` | Carrier type evidence | Inspect the selected signal's measured evidence; return to the same list. |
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
| aircraft | `[` / `]` / `{` / `}` / `\` | Replay aircraft history | [ / ] move -/+10 seconds; { / } move -/+60 seconds; \ returns to live aircraft reports. |
| aircraft | `SPACE` | Pause / resume reception | Pause or resume acquisition while inspecting this aircraft. |
| aircraft | `LEFT` / `RIGHT` | Previous / next aircraft | Inspect the previous or next aircraft in the current ordering. |
| aircraft_stats | `x` | Reset session statistics | Clear the session's accumulated aircraft statistics. |
| airband | `p` | Saved channels | Switch between saved channels and recent scan hits. |
| airband | `s` | Activity scan | Scan 118-137 MHz for channels above squelch; toggle scan off. |
| airband | `n` | Lock out channel | Skip this channel until lockouts are cleared. |
| airband | `N` | Next channel | Move to the next scan channel without locking out this one. |
| airband | `v` | Speech scan | Scan for speech; needs the optional WebRTC detector. |
| airband | `d` | Scan reply wait | Cycle reply wait through 1, 3, 5 and 10 seconds. Current wait: 3 seconds. |
| airband | `ESC` / `q` / `L` | Return to 1090 MHz | End listening and resume ADS-B reception. |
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

The waterfall separator shows the level at the cursor, on the same relative
dB scale as the axis, and the left edge of the waterfall is how far back the
oldest row is. The menu bar keeps that frequency. When it sits outside the
span on screen, the separator says so and a chevron marks the edge. Switching
bands restores the cursor that band last had, and `--band 5` (also `5lo` and
`5hi`) starts inside that span. Network labels carry the survey RSSI of the
strongest networks in the span on screen;
colour follows channel width (20 / 40 / 80 / 160 MHz), and that key is drawn
on the waterfall rule when the line has room. Detected signals are diamonds
on the frequency axis; `s` lists frequency, candidate type, level, width and the nearest
surveyed name, and `o` lists Wi-Fi channel power and how often each channel
was busy over the last 8 seconds. The gutter marks the middle of the
waterfall and the oldest row, once those rows exist. Levels are relative,
not dBm.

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
[carrier label notes](docs/carriers.md) describe every rule, the evidence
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

The UI usability audit records the compact-layout
findings, implementation plan and offline validation.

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
| C5 flashing stops with `Packet content transfer stopped` | Use the [uConsole flash wrapper](firmware/README.md#build-and-flash), which handles the CM5 USB polling quirk. |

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
The telemetry reports actual fresh
row coverage, fresh measured sync rows (at least eight distinct rows are
needed for detection), line rate, observed field pairs per second, serial
sequence gaps, input samples lost, and sync-tip/back-porch frequency offsets.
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
validation limits](docs/fusion-video.md).

## Hardware validation history

The AC1200 migration and validation notes are in
the integration record. The C5 measurements below
are historical and do not describe the replacement Wi-Fi card.

C5, 2026-10-22: firmware flashed and verified on the XIAO ESP32-C5 (8 MB
flash). Measured on the uConsole over USB: 2.4 GHz panorama 26 sweeps/s, 5 GHz panorama (19 steps)
2.8 sweeps/s, live 1024-point spectra 44 fps, continuous spectra 418 lines/s,
BLE catcher 50 packets/s with valid CRC on one channel, Wi-Fi survey of 22
networks in 1.5 s. See `the operator manual` for the USB quirk of the CM5
host and the flashing procedure.

AIO v2 RTL-SDR, measured 2026-10-30 on the same uConsole: FM panorama (20
steps of 1 MHz) 0.9 sweeps/s, live 1024-point snapshots paced to 25 fps,
ADS-B streams at 2.4 MS/s through readsb. The per-step timing is in
`the operator manual`.

## Licence

GPL-3.0. The firmware is a derivative of GPL-3.0 work by ESPARGOS and ESPsoup;
see `NOTICE` and `firmware/NOTICE`.

## Carrier rules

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
