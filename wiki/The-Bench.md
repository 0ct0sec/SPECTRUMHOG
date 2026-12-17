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
- **C5** — The stock antenna is a 2.4 GHz part. Use a dual-band antenna
  on the U.FL connector for 5 GHz.
- **AC1200** — The stock driver supplies Wi-Fi scans. Raw I/Q snapshots
  require the [experimental driver and firmware](../docs/operator-manual.md#snapshot-build-and-rollback).
  Check the age of the last scan before you call the band quiet.

Connect the receivers before launch. Press `F3` in the main view to
[switch radios](../docs/operator-manual.md#switching-aio-c5-and-ac1200).
If yours is missing, [check which devices Linux can see](Troubleshooting-and-Support.md#check-the-receiver).
Compare against a known source you're authorised to measure and change
one setting at a time.

---

[← First session](First-Session.md) · [Reading the evidence →](Reading-the-Evidence.md)
