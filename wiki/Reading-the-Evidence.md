# Reading the evidence

[Field guide](Home.md) · [Operator manual](../docs/operator-manual.md#carrier-labels)

Press `s` to freeze the signal list, pick a row and press `i`.
Start with the numbers above the label.

[![Synthetic carrier evidence at 2445.320312 MHz with the proposed label Zigbee? and a nearby network named net-01](../docs/warhog-carrier.png)](../docs/warhog-carrier.png?raw=true)

**Why the question mark?** The peak sits 320 kHz above
the 2445 MHz channel centre. Its flat top and 2.03 MHz width at −6 dB
fit the `Zigbee?` rule. Nobody decoded a packet. The nearby network `net-01`
has volunteered its name and very little else.

## What the screen can tell you

| Observation | What it establishes |
| --- | --- |
| Peak above the local floor | The receiver saw energy there. The source and its location are unknown. |
| Repeated stripe in the waterfall | The signal appeared in several sweeps. It could have stopped between them. |
| Label ending in `?` | The measured features fit a rule. Other services can fit too. |
| No visible peak | Nothing stood out at these settings during this observation. |

Keep the receiver, antenna, span and gain fixed for comparisons. Treat
levels as relative unless you've calibrated the whole measurement chain.
Label synthetic examples and keep identifiers, coordinates and private
traffic out of public reports.

[Read the waterfall](../docs/operator-manual.md#flat-and-isometric-views) · [Check the label rules](../docs/operator-manual.md#rules)

---

[← The bench](The-Bench.md) · [Troubleshooting →](Troubleshooting-and-Support.md)
