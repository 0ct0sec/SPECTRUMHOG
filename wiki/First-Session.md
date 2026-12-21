# First session

[Field guide](Home.md) · [Operator manual](../docs/operator-manual.md#quick-start)

## Start without a radio

With the [Debian package](../README.md#install-the-debian-package)
installed, run `spectrumhog --demo`. From the checkout on Debian with
Python 3.11 or later, run the following at the repository root.

```sh
sudo apt install python3-numpy python3-serial
/usr/bin/python3 -m hog --demo
```

The demo makes up the signals. If the waterfall moves, the display
works. The USB cable has yet to give evidence.

## Read one sweep

[![Synthetic 2.4 GHz panorama with a trace above the waterfall and a peak readout below](../docs/warhog-sweep.png)](../docs/warhog-sweep.png?raw=true)

**Two readings, one sweep.** In this frame the yellow cursor sits at
2437 MHz, where the trace reads −13 dB. The `PEAK` line at the bottom
reports −9.73 dB at 2432.890625 MHz. Move the cursor with Left or Right
and watch which reading follows it.

1. **Look down.** A stripe in the waterfall shows what happened at that
   frequency over time. The newest row sits at the top.
2. **Press `V`.** In the [isometric view](../docs/operator-manual.md#flat-and-isometric-views)
   the newest trace sits at the front. Press `V` again to switch back.
3. **Check a label.** Press `s` to freeze the peak list, pick a row with
   Up/Down and press `i` to see the evidence.

Esc backs out one panel at a time. Press `F7`, type `log` and press Enter
to read the event log. Press Esc to return, `h` for help or `F10` to quit.

Running the checkout? Try `h` then `/` and type `waterfall`.
[Text search](../docs/operator-manual.md#search-help-and-the-event-log)
also works inside the log.

---

[The bench →](The-Bench.md) · [Skip to the evidence](Reading-the-Evidence.md)
