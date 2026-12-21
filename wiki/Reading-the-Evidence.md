# Reading the evidence

[Field guide](Home.md) · [Operator manual](../docs/operator-manual.md#carrier-labels)

From a spectrum view, press `s` to freeze the signal list, select a row
with Up/Down and press `i`. Esc returns to that row. Press Esc again
to get back to the spectrum.

[![Synthetic carrier evidence at 2445.320312 MHz with the proposed label Zigbee? and a nearby network named net-01](../docs/warhog-carrier.png)](../docs/warhog-carrier.png?raw=true)

## Why the question mark

1. **Check the offset.** Subtract the 2445 MHz channel centre from
   2445.320312 MHz. The result is 0.320312 MHz, about **320 kHz**.
2. **Check the shape.** The top is flat. At 6 dB below the peak the
   signal spans 2.03 MHz. Those measurements fit the
   [`Zigbee?` rule](../docs/operator-manual.md#rules).
3. **Check where the name came from.** A separate Wi-Fi survey supplied
   `net-01`. The peak detector never decoded a Zigbee packet. We asked
   the nearest network for a witness statement. It gave us its name again.

## What the screen can tell you

| Observation | What it establishes |
| --- | --- |
| Peak above the local floor | The receiver saw energy there. The source and its location are unknown. |
| Repeated stripe in the waterfall | The signal appeared in several sweeps. It could have stopped between them. |
| Label ending in `?` | The measured features fit a rule. Other services can fit too. |
| No visible peak | Nothing stood out at these settings during this observation. |

## Compare two readings

Keep the receiver, antenna, span and gain fixed. In a panorama, put
the cursor on the first frequency, press `d` and move to the second.
Read the frequency and level differences. Both levels are live. The
marker remembers the frequency. Press `D` to clear it. If the signal
comes and goes, [review frozen traces](../docs/operator-manual.md#review-the-last-32-traces)
before comparing levels.

Check the [units](../docs/operator-manual.md#read-the-units). Treat levels
as relative unless you've calibrated the whole measurement chain. Record the dial, peak frequency, level with its displayed unit,
width and observation time. Keep the question mark on a proposed label.
Label synthetic examples and [check for private data](../docs/operator-manual.md#check-an-iq-recording)
before sharing.

[Read the waterfall](../docs/operator-manual.md#flat-and-isometric-views) · [Check the label rules](../docs/operator-manual.md#rules)

---

[← The bench](The-Bench.md) · [Troubleshooting →](Troubleshooting-and-Support.md)
