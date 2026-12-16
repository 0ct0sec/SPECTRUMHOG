# The bench: what the receiver actually supplies

[Home](Home.md) · [First session](First-Session.md) · [Troubleshooting](Troubleshooting-and-Support.md)

| Input | Useful for on a bench | Limit to keep in mind |
| --- | --- | --- |
| Synthetic demo | Learning the views and reproducing a display bug | No RF hardware is involved. |
| HackerGadgets AIO v2 RTL-SDR | Spectrum and broadcast listening with the supported receiver | A powered board and a usable antenna path are separate prerequisites. |
| Seeed XIAO ESP32-C5 | Supported 2.4 and 5 GHz snapshot and waterfall views | The stock antenna is a 2.4 GHz part; a 5 GHz observation needs a suitable antenna. |
| HackerGadgets AC1200 | Optional Linux radio device with a distinct backend | Stock-driver observations and experimental raw samples are not interchangeable. |

Keep a bench test bounded: use the demo or equipment you own and are authorized to measure, with a known source and one change at a time. An installed package, an enumerated USB device, and a valid RF reading are three different milestones. The power LED has strong opinions about only one of them.

[Receiver sections in the illustrated manual](../docs/operator-manual.md#quick-start)
