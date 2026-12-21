# The bench

[Field guide](Home.md) · [Operator manual](../docs/operator-manual.md#receiver-dependencies)

## Pick a receiver

The power LED can tell you the board has electricity. We once asked it
whether the USB cable had data wires. It gave us exactly the same answer.

| What you want to see | What to use |
| --- | --- |
| A working display with no receiver attached | [Synthetic C5 demo](First-Session.md) |
| A spectrum trace, FM audio or aircraft reports | [HackerGadgets AIO v2 RTL-SDR](../docs/operator-manual.md#aio-v2-rtl-sdr) |
| A 2.4 or 5 GHz panorama and waterfall | [Seeed XIAO ESP32-C5](../docs/operator-manual.md#c5-receiver-limits) |
| Network names, channels and advertised widths | [HackerGadgets AC1200](../docs/operator-manual.md#ac1200-wi-fi-survey) |

## Before the first reading

- **AIO v2** — Power the SDR rail and check the antenna path. The tuner
  can listen to airband or decode aircraft reports, one at a time.
- **C5** — Check that the board has the [receiver firmware](../docs/operator-manual.md#build-and-flash).
  The stock antenna is a 2.4 GHz part. Use a dual-band antenna on the
  U.FL connector for 5 GHz.
- **AC1200** — The stock driver supplies Wi-Fi scans. Raw I/Q snapshots
  require the [experimental driver and firmware](../docs/operator-manual.md#snapshot-build-and-rollback).
  Keep the stock driver on a host that has locked up.

## First live reading

Connect the receivers before launch. [Check what Linux can see](Troubleshooting-and-Support.md#check-the-receiver)
and quit the demo. These commands use the Debian package. From a
checkout, replace `spectrumhog` with `/usr/bin/python3 -m hog`.

**AIO v2** — `spectrumhog --radio aiov2`

Look for fresh sweeps in the FM panorama. Press `f`, enter a local
station in MHz, press Enter, then `4` for [audio](../docs/operator-manual.md#fm-broadcast-audio).

**XIAO ESP32-C5** — `spectrumhog --radio c5 --no-wifi`

Look for the 2.4 GHz panorama. Press `5` for a [C5 survey](../docs/operator-manual.md#c5-wi-fi-surveys),
then `W` for the results. The `--no-wifi` option leaves the AC1200 out
of this run.

**AC1200** — `spectrumhog --radio ac1200`

Let the first [stock Wi-Fi scan](../docs/operator-manual.md#standalone-wi-fi-view)
finish. Press `r` and check that the scan age resets. A failed scan
can leave the old list in place.

## Check the signal

If the spectrum says **OFFLINE**, you're looking at the last trace
before the link failed. Press lowercase `l` for the reason. For a live
check, compare against a known source you're authorised to measure and
change one setting at a time.

## With more than one radio

Start on the AIO or C5 with the other receivers connected. Press F4 to
see which ones joined this session. Esc returns to the main view.

- **Keep the tuner running.** With the AC1200 present, press `W` then
  `r` to [scan with the card](../docs/operator-manual.md#independent-wi-fi-companion).
- **Give another receiver a turn.** F3 [switches radios](../docs/operator-manual.md#switching-aio-c5-and-ac1200)
  and stops the current stream. Selecting the AC1200 this way enters
  live monitoring and needs an unassociated interface.
- **Started on the standalone AC1200?** Quit and launch on the AIO or
  C5 to get receiver switching.

---

[← First session](First-Session.md) · [Reading the evidence →](Reading-the-Evidence.md)
