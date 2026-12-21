# First session

[Field guide](Home.md) · [Operator manual](../docs/operator-manual.md#quick-start)

## Start without a radio

Open a terminal at least **40 columns wide and 12 rows high**.

**[Debian package](../README.md#install-the-debian-package)**

```sh
spectrumhog --demo
```

**[Git checkout](../docs/operator-manual.md#run-from-a-checkout)**

On Debian with Python 3.11 or later, run these at the repository root.

```sh
sudo apt install python3-numpy python3-serial
/usr/bin/python3 -m hog --demo
```

Look for **DEMO** and a moving 2.4 GHz panorama. The signals are
synthetic. The USB cable has yet to give evidence.

**F10 quits from anywhere.** Keys are case-sensitive. If your terminal
keeps the function keys for itself, use Ctrl-C to quit and `h` for help.

## Read one sweep

[![Synthetic 2.4 GHz panorama with a trace above the waterfall and a peak readout below](../docs/warhog-sweep.png)](../docs/warhog-sweep.png?raw=true)

**Two readings, one sweep.** In this frame the yellow cursor sits at
2437 MHz, where the trace reads −13 dB. The `PEAK` line at the bottom
reports −9.73 dB at 2432.890625 MHz. Move the cursor with Left or Right
and watch which reading follows it. On a wide screen,
[compare `PEAK` with `FLOOR`](../docs/operator-manual.md#read-the-units)
to see how far the signal stands out.

1. **Look down.** A stripe in the waterfall shows what happened at that
   frequency over time. The newest row sits at the top.
2. **Press `V`.** In the [isometric view](../docs/operator-manual.md#flat-and-isometric-views)
   the newest trace sits at the front. Press `V` again to switch back.
3. **Check a label.** Press `s` to freeze the peak list, pick a row with
   Up/Down and press `i` to see the [evidence](Reading-the-Evidence.md).
   Esc returns to the list. Esc again returns to the sweep.

## Stop on a peak

1. Press `3` for **LIVE**. Give the trace a second to build up some history.
2. Press `!` to set a [single-shot trigger](../docs/operator-manual.md#catch-a-burst-in-live).
   Home sets the threshold 3 dB above the latest peak, rounded up.
   Press PgDn once to lower it by 10 dB, then Enter to arm.
3. Look for **TRIGGERED**. If it stays **ARMED**, press `!`, lower the
   threshold again and press Enter. Any bin in the trace can trip it.
4. Press Up to see an earlier trace. Backspace returns to the hit.
   Space resumes reception. Press `1` for the 2.4 GHz panorama.

We caught the peak. We even got the time. Then we went looking for
the file. The trigger keeps traces in memory. To try writing fresh
samples to disk, [check a demo recording](../docs/operator-manual.md#check-an-iq-recording).

## Find a control or recover a notice

- Press F7, type `log` and press Enter. The shortcut from the main
  view is lowercase `l`. Look for the trigger level and hit frequency.
- Press Esc, then `h` for help. Tab jumps to the next section.
  In [builds with text search](../docs/operator-manual.md#which-copy-is-running),
  press `/` and type `waterfall`. Enter finds the next match. Esc
  returns to reading.
- Press F10 to quit. The next session gets a new event log.

---

[The bench →](The-Bench.md) · [Skip to the evidence](Reading-the-Evidence.md)
