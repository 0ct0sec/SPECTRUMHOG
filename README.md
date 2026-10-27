# SPECTRUMHOG

A software-defined-radio spectrum analyser for the ClockworkPi uConsole, with a
Seeed Studio XIAO ESP32-C5 as the radio. The C5 plugs into the uConsole's
USB-C port; firmware on it captures raw I/Q samples from the chip's own Wi-Fi
receiver through an undocumented debug path, and `hog`, a terminal UI on the
uConsole, draws the 2.4 and 5 GHz bands in DOS-overlay style with neon colours.

```
 ┌──────────────────────┐   USB Serial/JTAG (≈0.94 MB/s)   ┌─────────────────────────┐
 │  XIAO ESP32-C5       │ ───────────────────────────────▶ │  uConsole (CM5, Debian) │
 │  SPECTRUMHOG firmware│ ◀─────────────────────────────── │  hog  (python3, TUI)    │
 │  raw I/Q · FFT · BLE │        line protocol + CRC        │  panorama · waterfall   │
 └──────────────────────┘                                   └─────────────────────────┘
```

## What it does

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
  with level and width. Wi-Fi channel power, and how often each channel was
  busy over the last 8 seconds.
* **Analog VTX**: PAL/NTSC sync detection, a grayscale video overlay, and
  decoder telemetry. Tune inside the overlay, scan common 5.8 GHz A/B/E/F/R
  channels with adjustable dwell, or find the next signal after a detection.
* **I/Q capture** to file for offline analysis.

## What the radio can and cannot do

The ESP32-C5 receiver locks from about 2130 to 2730 MHz and 4790 to 5990 MHz.
Nothing below 2.1 GHz is receivable (no ADS-B, GNSS, 433/868 MHz). Raw I/Q
comes in bursts of up to 32,704 samples; the continuous spectrum engine covers
about 90 to 96 % of the signal. It is receive only. Gain is an uncalibrated
PHY table index, so levels are relative, not dBm. The stock XIAO antenna is a
2.4 GHz part; use a dual-band antenna on the U.FL connector for 5 GHz work.

## Layout

| Path | Contents |
| --- | --- |
| `firmware/` | ESP-IDF project for the ESP32-C5, derived from [ESPsoup firmware](https://github.com/pit711/espsoup-firmware) and [ESP-SDR](https://github.com/ESPARGOS/esp-sdr) (GPL-3.0), reduced to the C5 target, plus SPECTRUMHOG additions in `firmware/main/hog/`. |
| `hog/` | The uConsole terminal UI and the serial protocol client (Python 3, pyserial, numpy). |
| `tools/` | Bench scripts: flashing, protocol smoke test, capture helpers. |
| `docs/` | Research notes (`research.md`), hardware notes, protocol notes. |

## Building the firmware

The firmware is pinned to ESP-IDF master commit
`25fe69f946311abdaf9ad56591f25fedbc20ac98` (the same commit ESP-SDR and
ESPsoup pin for the C5). See `firmware/README.md`.

## Running the UI

```
python3 -m hog                 # auto-detects the C5 on /dev/ttyACM*
python3 -m hog --survey        # also run a Wi-Fi survey at start (network labels)
python3 -m hog --survey --survey-band 5 --survey-channel 36 --survey-dwell 250
python3 -m hog --band 5        # 5150 to 5910 MHz, cursor in that span
python3 -m hog --band 5lo      # 5150 to 5350 MHz
python3 -m hog --band 5hi      # 5470 to 5910 MHz
python3 -m hog --demo          # synthetic signals, no hardware
```

Needs Python 3.11 with `pyserial` and `numpy` (both in Debian) and a
truecolor terminal (falls back to 256 colours). If the radio is absent or
the port stops answering, hog waits and opens it again, then puts the gain
and bandwidth back. A command the firmware rejects is shown and does not
reconnect. Keys inside the app:

| Key | Action |
| --- | --- |
| `1` / `2` | 2.4 GHz / 5 GHz panorama (device sweep, stitched on the uConsole) |
| `3` / Enter | live spectrum and waterfall at the cursor frequency |
| `4` | BLE advertising catcher; Left/Right locks a channel, `t` resumes hopping |
| `5` / `S` | run a passive Wi-Fi survey / configure its band, channel and dwell; `w` toggles labels, `W` opens the list (Enter tunes) |
| `6` | analog VTX video; inside, `s` scans/stops, `n` finds next, `d` changes dwell, Left/Right selects a channel, Up/Down tunes 1 MHz, `f` enters MHz, Esc returns |
| `i` | radio diagnostics; inside the panel, `r` refreshes and `l` toggles the board LED |
| Left/Right, PgUp/PgDn, Home/End | tune 1 MHz, 20 MHz, band edges (the live view steps across the gap between the two receiver windows) |
| `f` | type a frequency in MHz (Enter tunes, Esc cancels) |
| Trackball | click or drag the plot to tune; the wheel steps 1 MHz |
| `g`/`G`, `a` | gain index down/up, hardware AGC |
| `b`, `r`, `n`, `v`, `t` | bandwidth (0 is the widest), sample rate, FFT size, averages, continuous engine |
| `p`, `x`, `[` `]` `{` `}`, `z` | peak hold, clear, dB floor/ceiling, auto range |
| `s`, `o` | signal list (Enter tunes); channel power and 8 s occupancy |
| `c` | capture 16k I/Q samples to `captures/` (SigMF) |
| `l`, `h`, `q` | log, help, quit. Ctrl-C quits from an overlay or the frequency entry too |

The waterfall separator shows the level at the cursor, on the same relative
dB scale as the axis, and the left edge of the waterfall is how far back the
oldest row is. The menu bar keeps that frequency. When it sits outside the
span on screen, the separator says so and a chevron marks the edge. Switching
bands restores the cursor that band last had, and `--band 5` (also `5lo` and
`5hi`) starts inside that span. Network labels carry the survey RSSI of the
strongest networks in the span on screen;
colour follows channel width (20 / 40 / 80 / 160 MHz), and that key is drawn
on the waterfall rule when the line has room. Detected signals are diamonds
on the frequency axis; `s` lists frequency, level, width and the nearest
surveyed name, and `o` lists Wi-Fi channel power and how often each channel
was busy over the last 8 seconds. The gutter marks the middle of the
waterfall and the oldest row, once those rows exist. Levels are relative,
not dBm.

Channel occupancy is the fraction of acquired spectra that were busy in
the trailing 8 seconds, independent of the UI frame rate. Every retained
row in a continuous-spectrum block counts separately. The channel panel
refreshes levels and percentages while preserving the selected channel;
`--` means no recent applicable samples, or incomplete retained history.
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

Survey settings apply to key `5` and to `--survey` at startup. Open `S` to
cycle the band with `b`, the dwell with `d`, and the channel with Left/Right;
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

The UI has unit tests that need no hardware:

```
python3 -m unittest discover -s tests
python3 -m unittest discover -s firmware/tests
```

After installing firmware 0.2.0, exercise diagnostics, LED restoration,
single-channel scans on both bands, and spectrum acquisition after scanning:

```
python3 tools/c5_radio_check.py --port /dev/ttyACM0
```

This receive-only bench check does not flash the board and restores its
original LED state when finished.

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

## Analog VTX video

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
notch. Video uses 20 MS/s, wide bandwidth, and fixed gain (index 60, limited
to the device's range, when the normal view uses AGC). The app restores the
selected gain and bandwidth after video stops. Firmware must advertise
`DEMODFM`; the bundled firmware already includes it. The app selects the dump
capture source (`VFMSRC 0`) when source selection is available. It does not
enable the PARLIO path, which drives board GPIOs.

The preview uses 96 luminance samples per line, displayed as terminal half
blocks. PAL/NTSC fields are merged into a field-height image; missing rows
are filled from nearby received rows. The telemetry reports actual fresh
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
PAL/NTSC assembly has offline signal-vector tests. Stream handling, controls,
and a complete 39-channel scan were also checked on the connected C5; no
transmitter was powered and no video sync was detected. Picture quality and
scan sensitivity still need validation with a physical analog VTX.
For a synthetic moving picture, run `python3 -m hog --demo`, tune `5880` with
`f`, and press `6`. The overlay labels this as demo video.

## Status (2026-10-22, on the bench)

Firmware flashed and verified on the XIAO ESP32-C5 (8 MB flash). Measured on
the uConsole over USB: 2.4 GHz panorama 26 sweeps/s, 5 GHz panorama (19 steps)
2.8 sweeps/s, live 1024-point spectra 44 fps, continuous spectra 418 lines/s,
BLE catcher 50 packets/s with valid CRC on one channel, Wi-Fi survey of 22
networks in 1.5 s. See `the operator manual` for the USB quirk of the CM5
host and the flashing procedure.

## Licence

GPL-3.0. The firmware is a derivative of GPL-3.0 work by ESPARGOS and ESPsoup;
see `NOTICE` and `firmware/NOTICE`.
