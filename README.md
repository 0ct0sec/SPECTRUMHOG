# ![SPECTRUMHOG](docs/cover.svg)

<div align="center">

**A spectrum analyser and radio receiver for the ClockworkPi uConsole.**

[Install](#install-the-debian-package) · [Radios](#the-radios-on-the-bench) · [Keys](#keyboard-reference) · [Field guide](wiki/Home.md) · [Manual](docs/operator-manual.md) · [Help](#when-the-screen-is-a-little-too-quiet) · **[☕ Buy me a coffee](https://buymeacoffee.com/0ct0)**

</div>

## Quick start

**No receiver required.** The demo simulates an ESP32-C5 and a whole
neighbourhood of synthetic signals. We even put the interference back in.

Open a terminal at least **40 columns × 12 rows**. Pick the command for
your copy of SPECTRUMHOG.

| Starting point | Run the demo |
| --- | --- |
| [Debian package](#install-the-debian-package) installed | `spectrumhog --demo` |
| [Checkout root](docs/operator-manual.md#run-from-a-checkout) with `python3-numpy` and `python3-serial` | `/usr/bin/python3 -m hog --demo` |

Look for **`DEMO`** and a moving 2.4 GHz waterfall. Press Left or Right
to move the cursor, `V` to see older traces behind it and F10 to quit.
[Read your first sweep](#read-your-first-sweep) or
[save a text frame without a terminal](docs/operator-manual.md#dump-a-frame).

[![Recorded FM waterfall with the dial at 97.99 MHz and the strongest bin at 97.232969 MHz](docs/warhog-rf-waterfall.png)](docs/warhog-rf-waterfall.png?raw=true)

**Same display, different radio.** This is an
[AIO v2 recording](docs/operator-manual.md#recorded-fm-spectrum).
Follow the bright stripe up. The yellow line marks our dial at 97.99 MHz.
The loudest bin is three quarters of a megahertz to the left. The `PEAK`
line gives its frequency and level, 97.232969 MHz at −19.78 dBFS.

The recording lasts **6.83 ms**. We slowed the waterfall down 1,875×.
The `12s` mark is 6.4 ms back in the recording. Click any screenshot for
the full 2560×1440 frame.

[Isometric history](#hackergadgets-aio-v2-rtl-sdr) · [FM audio](#put-the-fm-radio-on) · [Aircraft map](#aircraft-and-airband-on-one-tuner) · [More examples](#at-the-keyboard)

### Install the Debian package

On **Debian 12 or later**, pick one route. Each installs the host,
a terminal command, a menu entry and the offline guides. Firmware and
[optional decoders](docs/operator-manual.md#receiver-dependencies) are separate.

**Published release · 0.3.0-1**

[Download the Debian package](https://github.com/0ct0sec/SPECTRUMHOG/releases/download/v0.3.0/spectrumhog_0.3.0-1_all.deb)
and open it with your desktop's package installer, such as GDebi.
The [v0.3.0 release](https://github.com/0ct0sec/SPECTRUMHOG/releases/tag/v0.3.0)
also includes the checksums and Debian source package.

**Install from a terminal** with `curl` and `sudo`. Paste the whole block.
It checks the package against its entry in `SHA256SUMS` before starting APT.

```sh
(
  dir=$(mktemp -d /tmp/spectrumhog.XXXXXXXX) || exit 1
  trap 'rm -r -- "$dir"' EXIT
  cd "$dir" || exit 1
  base=https://github.com/0ct0sec/SPECTRUMHOG/releases/download/v0.3.0
  deb=spectrumhog_0.3.0-1_all.deb
  curl -fsSL --proto '=https' -o "$deb" "$base/$deb" &&
  curl -fsSL --proto '=https' -o SHA256SUMS "$base/SHA256SUMS" &&
  awk -v file="$deb" '$2 == file' SHA256SUMS | sha256sum -c - &&
  sudo apt install "./$deb"
)
```

**Build from a trusted [Git checkout](docs/operator-manual.md#run-from-a-checkout).**
Open **Install SPECTRUMHOG** (`Install.desktop`) and choose **Execute**
if prompted. The launcher builds the package as your user, checks the
guides and asks APT to install it. Or run this from the repository root.

```sh
./tools/build_deb.sh --install
```

After installation, run **`spectrumhog --demo`**. For the guides that
came with your build, run `man spectrumhog` or look in
`/usr/share/doc/spectrumhog/`. A local build and the published package
can both report `0.3.0-1`. [Check which controls you have](docs/operator-manual.md#which-copy-is-running).

[Check a download by hand](docs/operator-manual.md#debian-package) · [Run the source without installing](docs/operator-manual.md#run-from-a-checkout) · [Upgrade or remove](docs/operator-manual.md#upgrade-or-remove)

### Read your first sweep

1. **Move Left or Right.** In [this demo frame](docs/warhog-sweep.png) the yellow cursor reads −13 dB
   at 2437 MHz. `PEAK` reads −9.73 dB at 2432.890625 MHz. One follows
   your hand. The other follows the loudest bin. Press `V` to put the
   [history behind the trace](docs/operator-manual.md#flat-and-isometric-views).
2. **Interrogate a lump.** Press `s` to freeze the peak list, Up/Down
   to pick a row and `i` to inspect it. `Wi-Fi?` means the shape fits.
   The question mark is our senior RF engineer. Esc twice takes you back.
3. **Try the test picture.** Press `2` for 5 GHz, then `f`, type `5880`,
   press Enter and then `6`. Esc closes video. `F1` opens help.
   `F10` quits from anywhere.

Press `O` to meet [Sgt. Warhog](docs/operator-manual.md#sgt-warhog).
We asked the pig for his name. He said “Ham.exe” and waited for us
to double-click.
Your pig draws a name on his first appearance. In care, `N` draws another
and `n` puts him to bed. Press `?` then Shift-Tab to count the truffles
and check his needs. Switch visits off with `v`. `O` still calls him back.

If the waterfall moves, we've proved the terminal works. The USB lead
marked GOOD has so far answered every question through its solicitor.

## The radios on the bench

Survey 2.4 and 5 GHz Wi-Fi, tune FM or follow aircraft from a terminal.

Connect the hardware before launch. With no arguments `spectrumhog`
tries AIO v2, C5 and AC1200 in that order. With none attached it waits
for the AIO. To pick the first receiver yourself, use one of these.

| I want to… | Start here | Look for |
| --- | --- | --- |
| [Tune a station](#put-the-fm-radio-on) | `spectrumhog --radio aiov2` | FM panorama. Press `4` for audio. |
| [Measure a peak](#measure-that-suspicious-lump-at-5-ghz) | `spectrumhog --radio c5` | 2.4 GHz panorama. Press `2` for 5 GHz. |
| [List Wi-Fi networks](docs/operator-manual.md#standalone-wi-fi-view) | `spectrumhog --radio ac1200` | One scan. Press `r` for a fresh one. |

In an AIO or C5 session, F3 [switches receivers](docs/operator-manual.md#switching-aio-c5-and-ac1200)
and stops the current stream. To keep listening while the AC1200 scans,
use `W` then `r` on the AIO. [Check the hardware and dependencies](wiki/The-Bench.md)
if a receiver is missing.

### HackerGadgets AIO v2 RTL-SDR

Power the SDR rail and run `spectrumhog --list-devices`. Reception uses
`librtlsdr0`. Audio uses `aplay` from `alsa-utils`. Start with
[FM](#put-the-fm-radio-on), [packets](#read-a-data-stream) or
[aircraft](#aircraft-and-airband-on-one-tuner). The same tuner does
all three jobs. Airband gets its turn when you let go of ADS-B.

[![Recorded spectrum centred at 102.02 MHz with a peak at 102.901250 MHz and older ridges behind it](docs/warhog-rf-isometric.png)](docs/warhog-rf-isometric.png?raw=true)

**Press `V` for isometric history.** Start at `now` on the right.
The filled ridge is the latest trace. Follow the yellow line back to
see how the level at 102.02 MHz changed during this
[replay](docs/operator-manual.md#recorded-fm-spectrum).

### Seeed XIAO ESP32-C5

[Flash the receive-only firmware](docs/operator-manual.md#build-and-flash)
and use a USB data cable. Try a [2.4 or 5 GHz sweep](#measure-that-suspicious-lump-at-5-ghz),
catch BLE advertisements or inspect [analog video](#bench-log--where-the-missing-rows-went).
For 5 GHz fit a dual-band antenna to U.FL. The stock one is a 2.4 GHz
part and has shown very little interest in our plans for its career.

With an AC1200 attached, `5` requests a scan on the card. To [scan on
the C5 itself](docs/operator-manual.md#c5-wi-fi-surveys), start with
`spectrumhog --radio c5 --no-wifi`.

### HackerGadgets AC1200

Check `spectrumhog --list-wifi`. Use the stock `mt7921u` driver,
`iw` and scan privileges for [Wi-Fi surveys](docs/operator-manual.md#standalone-wi-fi-view).
The driver decides which channels are available, including 6 GHz.
The card's Bluetooth controller listens for LE advertisements.

A network name comes from a frame. A peak on its own earns you
“big bastard, just there”. To get names while you listen to FM, use
the [AC1200 companion](docs/operator-manual.md#independent-wi-fi-companion).
The [experimental I/Q workspace](docs/operator-manual.md#ac1200-workspace)
requires driver and firmware replacement. **Keep the stock driver on
a host that has locked up.** Read the
[rollback warnings](docs/operator-manual.md#snapshot-build-and-rollback)
before considering snapshots.

## At the keyboard

The examples use the installed command. From the repository root,
substitute `/usr/bin/python3 -m hog` or `.venv/bin/python -m hog` for
`spectrumhog`. Keys are case-sensitive.

[FM](#put-the-fm-radio-on) · [DATA](#read-a-data-stream) · [Trigger](#catch-a-burst) · [Record](#keep-a-recording) · [Mesh](#send-a-mesh-message-while-the-tuner-is-busy) · [Aircraft](#aircraft-and-airband-on-one-tuner) · [5 GHz](#measure-that-suspicious-lump-at-5-ghz)

### Put the FM radio on

“Could you put the radio on?”

We did. Then we wanted to see the station, measure the lump next door
and find out what was making that noise every eight seconds. By the
time we got the speaker working the programme had finished.

Use a local station in place of `98.0`. Plug in the AC1200 as well if
you want a Wi-Fi survey while you listen.

```sh
spectrumhog --radio aiov2 --mode FM --frequency 98.0
```

Press `j` or `k` to seek, `R` for RDS and `m` to mute the bloke selling
mattresses. Check the station name against what you hear. RDS needs a
clean enough signal and a station sending it.

[![Paused FM display with the dial at 98.25 MHz and a recorded peak at 97.200781 MHz](docs/warhog-fm.png)](docs/warhog-fm.png?raw=true)

**Read the yellow triangle.** In this [paused replay](docs/operator-manual.md#fm-broadcast-audio)
the dial sits at 98.25 MHz. `PEAK` reads 97.200781 MHz.
We called that a megahertz out. The pig wants the other 49 kHz on record.

**Kraków presets.** From the opening AIO panorama press `P`
then Enter for Radio Kraków at 101.6 MHz. Press Down before Enter for
RMF Classic at 87.8 MHz. Left/Right changes the
[preset group](docs/operator-manual.md#kraków-presets). Those names
come from a file. We get marvellous reception in that file.

**While FM plays**, press `W` then `r` to scan with the AC1200.
To monitor live frames, wait for the scan to finish, press Esc and use
`F3` to select the card. That stops FM. Monitoring needs an unassociated
interface, mode-change privileges and a capture helper. Switching away
restores managed mode.

### Read a data stream

**AIO v2.** Press uppercase `I` from the opening FM
panorama for APRS on 144.8 MHz. Press Right once for both marine AIS
channels or twice for 433.92 MHz sensors. APRS and AIS are built in.
For sensors install `rtl-433`. To go straight to AIS, run

```sh
spectrumhog --radio aiov2 --mode DATA --frequency 162
```

Our test thermometer reported 21.5 °C and 56% humidity. Lovely weather
inside that Python script.

Space pauses reception. Scroll the newest 64 reports with the wheel or
Up/Down. Backspace returns to the top. Retuning clears the list.
[Presets, decoded fields and limits](docs/operator-manual.md#aprs-ais-and-weather-sensors)

### Catch a burst

On the C5 or AIO, press `3` for **LIVE**. The C5 demo works too.
Watch `PEAK` for a few seconds, then press `!`. Set the threshold with Up/Down in 1 dB
steps and press Enter. The first new trace to reach that level **anywhere
in the span** freezes the display. Look for `TRIGGERED`.

Press Up to step back through [earlier traces](docs/operator-manual.md#review-the-last-32-traces),
Backspace to return to the hit and Space to resume. The trigger keeps
the trace in memory. To try it without waiting for a real burst, follow
the [demo exercise](wiki/First-Session.md#stop-on-a-peak).

### Keep a recording

We muted the mattress advert. It came out beautifully on the recording.

| What to keep | What to press | What lands in `captures/` |
| --- | --- | --- |
| [Audio](docs/operator-manual.md#audio-recording) | `C` in AIO audio, then `C` again to stop | A mono WAV taken before volume and mute. |
| [Raw I/Q samples](docs/operator-manual.md#check-an-iq-recording) | `c` in AIO or C5 spectrum, then Enter to save or Esc to cancel | A **fresh** snapshot and its SigMF metadata. Even on a frozen trace you get the next read. |

Start in a writable directory. Press lowercase `l` in the main view
to find the filename or read any error. **Check for receiver coordinates
before sharing.** On the AIO, add `--no-gps` at launch to omit GPS fixes
from new recordings. [Files and saved settings](docs/operator-manual.md#recordings-and-saved-settings)

### Send a mesh message while the tuner is busy

Fit the LoRa antenna, power the rail and start `meshtasticd` configured
for the AIO's SX1262. Install the [Meshtastic client](docs/operator-manual.md#optional-python-dependencies).
LoRa uses a separate radio. The FM programme carries on.

Press F6 for the inbox, `c` to connect and `m` to compose. Check the
recipient before sending. Tab switches fields. **Enter in the address
field accepts the recipient. Enter in the text field sends.** Esc
discards the draft.

In the inbox, `n` lists nodes and `r` opens LoRa settings. Open a message
with Enter and press `m` to reply. On a direct message,
`Delivered` means the other radio acknowledged the packet. Its owner
could still be looking for his glasses.
[Nodes, settings and receipts](docs/operator-manual.md#meshtastic-messages-and-lora-settings)

### Aircraft and airband on one tuner

Press `7` on the AIO to use the saved aircraft source. To start on
**1090 MHz** for this run, put [readsb](docs/operator-manual.md#install-aircraft-decoders)
on your path and run

```sh
spectrumhog --radio aiov2 --mode ADSB --aircraft-source 1090
```

[![Six sample aircraft on the 50 NM map with SAMPLE0 selected in yellow and SAMPLE3 in red](docs/warhog-map.png)](docs/warhog-map.png?raw=true)

**Only seeing a list?** The [map](docs/operator-manual.md#aircraft-map-and-rewind)
needs a fresh GPS fix or [both receiver coordinates](docs/operator-manual.md#receiver-position-and-aircraft-details).
Press `m` to switch views. The yellow arrow matches the selected row,
`SAMPLE0`. The `~` marks an estimated position. All six aircraft and the
red emergency on `SAMPLE3` are test data.

| You want to… | Press |
| --- | --- |
| Find a callsign or watch an address | `F`, type a fragment, then Enter. Press `*` on the contact to toggle a watch. `F` then Tab shows the [watchlist](docs/operator-manual.md#find-and-watch-aircraft). |
| Find a flight that just vanished | `H` searches up to five minutes of reports in RAM. Enter opens the matching frame. `\` returns to live. |
| Listen to airband | `L` opens AM audio. Try `p` for channels or `s` for activity. Esc returns to aircraft. The gap in reception is real. |
| Change decoder | `u` opens the [sources](docs/operator-manual.md#offline-aircraft-sources). The other presets need local helpers built from the checkout. |

**Try a two-source scan.** Press `u` then End. If only some boxes are
checked, press `a` for **Scan all**. With all seven checked, press `a`
to clear them. Press Home, Space, Down, Space to pick ADS-B and VDL2.
Look for **Scan 2/7**. Left/Right sets 10, 30, 60 or 120 seconds per
visit. Enter saves the choice. Esc discards your edits.

Press `i` on a source to see which channels run together. The first
pass tries every available source you picked. Open `u` again and look
for `+` beside the ones that heard aircraft on their last visit.
They get another turn sooner. Quiet presets still get a full listen.
We've been wrong about an empty sky before.

A VDL2 **Voice** assignment lets you press Enter then `L` to
[tune the assigned carrier](docs/operator-manual.md#listen-to-airband).
ADS-B alone can't tell you where the pilot is talking. A
[MIL flag](docs/operator-manual.md#military-aircraft) needs an explicit
database entry. A blank tells you nothing about who operates the aircraft.

[![Synthetic history search with two matches for EARLY from different sources](docs/warhog-history.png)](docs/warhog-history.png?raw=true)

**Read the two clocks.** We saved the highlighted frame 75 seconds ago
(`-1:15`). The ACARS report for `EARLY2` was already a second old
(`AGE s`). Enter replays the frame while the tuner stays on 1090 MHz.
We've had requests for the same key on the soldering iron.

### Measure that suspicious lump at 5 GHz

```sh
spectrumhog --radio c5 --band 5
```

Put the cursor on the peak and press Enter for a closer look. Press `d`
to mark a reference, then move the cursor to measure the difference in
frequency and level. The gain setting indexes a PHY table. Levels are
relative. There's an “m” on the keyboard if anyone needs “dBm” for a
slide deck. That concludes the fraudulent portion of our calibration
seminar. [C5 receiver limits](docs/operator-manual.md#c5-receiver-limits)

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
| “The AIO has been thinking about starting.” | Run `spectrumhog --list-devices`. Empty list? Check the SDR power rail. Busy receiver? Close the other SDR client. |
| “Wi-Fi hasn't changed since lunch. How peaceful.” | The AC1200 scan list shows the age of the last successful scan. Press `r` there to scan again. In the C5's own network list, press Esc and then `5`. Check the event log (`l` from the main view) if the scan fails. |
| “Enormous peak. My film appears to be about darkness.” | The peak establishes RF energy. Check the overlay for fresh sync rows, check the channel and antenna, then compare with the bench run above. |
| “My script would like to see the screen. It hasn't got a terminal.” | Render twelve synthetic frames and dump the result with `spectrumhog --demo --frames 12 --size 124x27 --dump /tmp/hog-frame.txt`. |

## Dispatches from the rest of the bench

- **Badger 2040 W.** Put the session on e-paper. Five buttons control the same receiver as the terminal. Audio stays on the uConsole. You can hold the badge to your ear if you need a moment alone. [Badge setup and controls](docs/operator-manual.md#badge-installation)
- **Waybar.** The optional desktop button switches the AIO's power rails and remembers which radios to restore. Finally, somebody on this bench remembers what they switched off. [Desktop power controls](docs/operator-manual.md#aio-v2-desktop-power-controls)
- **ELRS. Take the props off for bench setup.** F8 opens the panel. Binding and telemetry need an external transmitter and a compatible bridge. [ELRS bench guide](docs/operator-manual.md#elrs-drone-setup-and-telemetry)

## Keyboard reference

For the keys in your installed build,
run `spectrumhog --keys aiov2` or `spectrumhog --keys c5`.

Press `/` or `F2` to browse the [menu](docs/operator-manual.md#feature-menu-and-search).
If you remember the job and we've buried the key, press `F7` and type
`gain`, `log` or `mesh`. Enter runs the selected action. Esc takes you back.

Press `h` in the main view for [help](docs/operator-manual.md#moving-around-help)
on the current mode. Tab and Shift-Tab jump between sections. In F7 search,
use `F1` for help. Typing `h` there adds a letter to your query.

**Find text.** This checkout adds `/` inside help and the
[event log](docs/operator-manual.md#search-help-and-the-event-log) (`l`).
The published v0.3.0 package predates this shortcut.
[Check your build](docs/operator-manual.md#which-copy-is-running) if you're unsure.
Try `peak` in help or `UI:` in the log. Enter finds the next match.
Esc leaves you on the page. We gave the notice two seconds.
We spent the first one saying “What?”

Back in the main view, press `F4` to see the pig reach enlightenment.
We got as far as figuring out which bloody USB socket works.

From a checkout, run `/usr/bin/python3 -m hog --keys c5`. Use `aiov2-wifi`
for an AIO with the AC1200 companion, `ac1200` for the standalone card or
`mediatek` for the experimental workspace. Run the reference command separately from launch options.
We asked for a short answer. The executable has prepared a lengthy statement.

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
| PANO, LIVE, BLE, WIFI | `O` | Sgt. Warhog pet | Visit Sarge, feed the pig, draw a new name or toggle visits. |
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
| sarge | `n` | Nap | Restore all five energy points. |
| sarge | `s` | Snack | Spend a truffle for up to two chow and one energy. |
| sarge | `e` | Scratch an ear | Bring low spirit up to three. Clicking the picture does the same. |
| sarge | `SPACE` | Poke | Test the sergeant's patience. |
| sarge | `t` | Show a trick | Cycle learned tricks at 3, 10 and 25 bond. |
| sarge | `l` | Restyle | Cycle all eight looks. The choice sticks. |
| sarge | `N` | New name | Draw and save another pig name. Keep the same pig and bond. |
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
| Help / log search | `ESC` | Return to reading | Close the search and stay at the match. In the log, End resumes following. |
| Help / log search | `ENTER` / `TAB` / `DOWN` / `SHIFT-TAB` / `UP` | Move between matches | Enter, Tab or Down advances. Shift-Tab or Up goes back. Both directions wrap. |
| Help / log search, feature_search | `LEFT` / `RIGHT` / `DELETE` | Edit at the cursor | Left and Right move the cursor. Delete removes the character after it. Paste inserts at the cursor. |
| Help / log search, feature_search | `BACKSPACE` / `CTRL-U` | Edit search | Backspace removes one character. Ctrl-U clears the search. |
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
| feature_search | `F1` | Search help | Show search controls and keep the query. |
| feature_search | `ENTER` | Run selected action | Enter runs the selected result. Letters, digits and spaces type into the search. |
| signals, aps, channels | `ENTER` | Tune selected row | Tune the frozen selected signal, network or channel and close the panel. |
| signals | `i` | Carrier type evidence | Inspect the selected signal's measured evidence; return to the same list. |
| signals | `6` | Video at selected signal | Open video at the selected signal's frequency; requires C5. |
| signal_info | `ENTER` | Return to signals | Restore the original signal list, selection and scroll position. |
| log, radio, about, badge | `ENTER` | Close panel | Return to the underlying view. |
| log | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Up/Down and Page Up/Down browse a frozen event log; Home goes to its start. End loads the latest events and resumes following. |
| log, help | `/` | Find text | Search this page, including wrapped lines. Enter finds the next match. Esc keeps your place. |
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
| PANO, LIVE, FM, NFM, AM, USB, LSB, CW, ADSB, TETRA, DATA | `O` | Sgt. Warhog pet | Visit Sarge, feed the pig, draw a new name or toggle visits. |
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
| ADSB | `u` | Aircraft source | Hold one, scan all or mix ADS-B, VDL2, ACARS, Glider, P3I and UAT. Press i for channels. |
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
| sarge | `n` | Nap | Restore all five energy points. |
| sarge | `s` | Snack | Spend a truffle for up to two chow and one energy. |
| sarge | `e` | Scratch an ear | Bring low spirit up to three. Clicking the picture does the same. |
| sarge | `SPACE` | Poke | Test the sergeant's patience. |
| sarge | `t` | Show a trick | Cycle learned tricks at 3, 10 and 25 bond. |
| sarge | `l` | Restyle | Cycle all eight looks. The choice sticks. |
| sarge | `N` | New name | Draw and save another pig name. Keep the same pig and bond. |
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
| Help / log search | `ESC` | Return to reading | Close the search and stay at the match. In the log, End resumes following. |
| Help / log search | `ENTER` / `TAB` / `DOWN` / `SHIFT-TAB` / `UP` | Move between matches | Enter, Tab or Down advances. Shift-Tab or Up goes back. Both directions wrap. |
| Help / log search, feature_search | `LEFT` / `RIGHT` / `DELETE` | Edit at the cursor | Left and Right move the cursor. Delete removes the character after it. Paste inserts at the cursor. |
| Help / log search, feature_search, aircraft_search | `BACKSPACE` / `CTRL-U` | Edit search | Backspace removes one character. Ctrl-U clears the search. |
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
| feature_search, aircraft_search | `F1` | Search help | Show search controls and keep the query. |
| feature_search | `ENTER` | Run selected action | Enter runs the selected result. Letters, digits and spaces type into the search. |
| signals | `ENTER` | Tune selected row | Tune the frozen selected signal, network or channel and close the panel. |
| signals | `i` | Carrier type evidence | Inspect the selected signal's measured evidence; return to the same list. |
| signals | `T` | Decode selected TETRA carrier | Tune the selected signal and start the TETRA decoder. |
| signals | `I` | Read data at signal | Try APRS, AIS or sensor decoding on the selected channel. |
| signal_info | `ENTER` | Return to signals | Restore the original signal list, selection and scroll position. |
| log, radio, about, badge, rds, aircraft, aircraft_stats | `ENTER` | Close panel | Return to the underlying view. |
| log | `UP` / `DOWN` / `PGUP` / `PGDN` / `HOME` / `END` | Select / scroll | Up/Down and Page Up/Down browse a frozen event log; Home goes to its start. End loads the latest events and resumes following. |
| log, help | `/` | Find text | Search this page, including wrapped lines. Enter finds the next match. Esc keeps your place. |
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
| aircraft_source | `ENTER` | Apply selection | Hold the highlighted source. After editing the boxes, use the checked sources. One checked source means hold. |
| aircraft_source | `LEFT` / `RIGHT` | Scan interval | Jump to the scan row, then change seconds per visit. While editing, adjust the interval in place. |
| aircraft_source | `SPACE` | Pick scan sources | Toggle the highlighted checkbox. On the scan row, select all or clear all. Esc discards edits. |
| aircraft_source | `a` | All or none | Check all sources, or clear the boxes if all are checked. |
| aircraft_source | `i` | Source details | Inspect channels, sample rate and decoder, or review the checked sources on the scan row. |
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
| `0x072` | The pilot speaks. His plane vanishes from the live feed. |
| `0x134` | We hold the same radio in both hands, one screen apiece. |
| `0x18d` | We find a missing flight and get the original question back. |
| `0x1ab` | A boat overtakes itself in a hundred milliseconds of I/Q. |
| `0x1af` | We measure the upper limit of a pig's affection. |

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

<img align="right" src="docs/logo.svg" width="88" alt="The three-eyed hog in the lotus position">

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
