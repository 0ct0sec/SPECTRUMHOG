# First session: no radio required

[Home](Home.md) · [The bench](The-Bench.md) · [Reading the evidence](Reading-the-Evidence.md)

Start here if you want to understand the display rather than debug a USB cable. The demo is synthetic. It does not need a receiver or a live capture.

On Debian with Python 3.11 or later, from the checkout:

```sh
sudo apt install python3-numpy python3-serial
/usr/bin/python3 -m hog --demo
```

1. Let a few synthetic sweeps accumulate. The trace shows the current levels; the waterfall shows how they changed over time.
2. Press `V` to compare flat and isometric history. You're looking at two views of the same observations, not two independent measurements.
3. Press `s` to freeze the peak list, select a row, and press `i` to inspect its evidence. A label ending in `?` is a hypothesis.
4. Use `h` for context help and `F10` to exit.

![Synthetic panorama showing a trace above a waterfall](../docs/warhog-sweep.png)

The demo proves the display is running. It does not prove a USB receiver is present or an antenna is hearing anything. See the [README quick start](../README.md#quick-start) for the Debian package path.
