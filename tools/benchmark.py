#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare host CPU costs on synthetic data without opening a receiver or terminal."""

import argparse
from contextlib import closing
from pathlib import Path
import statistics
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.ui_audit import make  # noqa: E402
from hog import actions, audio_buffer, fm  # noqa: E402
from hog.aiov2 import AIOV2Radio  # noqa: E402
from hog.proto import Capture  # noqa: E402
from hog.radios import AIOV2_PROFILE  # noqa: E402

SIZE = (124, 27)


def measure(name, operation, count, repeats):
    operation()  # warm up imports and caches
    batches = []
    for _ in range(repeats):
        start = time.process_time_ns()
        for _ in range(count):
            operation()
        batches.append((time.process_time_ns() - start) / count / 1e6)
    print(f"{name:32} {statistics.median(batches):9.4f}", flush=True)


def display(kind, style, repeats):
    app = make(kind, SIZE)
    with closing(app.scr.out):
        app.scr.truecolor = True
        if style in ("isometric", "sixel"):
            app.spectrum_style = "isometric"
        if style in ("flat sixel", "sixel"):
            app.scr.cell_px = (8, 16)
            app.scr.sixel = True
        app.draw()
        state = app.state
        if state.mode != "LIVE":
            measure(kind, app.draw, 12, repeats)
            return
        # Fill a complete history before timing. Give each redraw a different
        # measured trace and advance the waterfall every other frame.
        for i in range(64):
            app.wf.push(np.roll(state.live, i))

        def frame():
            state.live = np.roll(state.live, 1)
            state.live_rows += 1
            if state.live_rows % 2 == 0:
                app.wf.push(state.live)
            app.draw()

        measure(kind + " " + style, frame, 2 if style == "sixel" else 6, repeats)
        if style == "flat":
            measure("Unchanged screen flush", app.scr.flush, 100, repeats)
            measure("Waterfall 22 x 1024 bins",
                    lambda: app.wf.draw(app.scr, 0, 0, 116, 11, -80, 0), 30, repeats)


def signal_processing(repeats):
    rng = np.random.default_rng(42)
    iq = rng.bytes(2 * fm.BLOCK_SAMPLES)
    measure("Signed I/Q to complex 100 ms", lambda: fm._complex(iq), 20, repeats)
    measure("FM station probe 100 ms", lambda: fm.station_quality(iq), 3, repeats)
    samples = fm._complex(iq)
    for offset in (250_000, 250_123.5):
        mixer = fm._Mixer(fm.SAMPLE_RATE, offset)
        measure(f"Mixer 100 ms at {offset} Hz", lambda: mixer.process(samples), 10, repeats)
    demod = fm.Demodulator()
    measure("FM demodulation 100 ms", lambda: demod.process(iq), 3, repeats)

    radio = AIOV2Radio()
    capture = Capture(4096, fm.SAMPLE_RATE, 98, iq[:8192])
    radio.capture = lambda n, rate: capture
    measure("AIO FFT 4 x 1024", lambda: radio.spec(0, 1024, 4), 100, repeats)

    app = make("c5/LIVE", SIZE)
    with closing(app.scr.out):
        db = rng.uniform(-65, -35, 1024)
        rows = rng.integers(0, 200, (16, 256)) * .5
        with app.lock:
            for label, data, span in (("C5 snapshot", db, 80), ("C5 continuous block", rows, 10)):
                app.state.continuous = data.ndim == 2
                app.state.nfft = data.shape[-1]
                measure(label, lambda: app.engine._publish_live(
                    data, 2437 - span / 2, 2437 + span / 2, time.monotonic()), 100, repeats)


def replay(repeats):
    history = audio_buffer.RollingBuffer()
    block = np.zeros(fm.AUDIO_RATE // 10, dtype=np.float32)
    for _ in range(audio_buffer.MAX_SECONDS * 10):
        history.append(block)
    measure(f"Airband replay snapshot {audio_buffer.MAX_SECONDS} s", history.snapshot, 2, repeats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5, help="timed batches per case (default 5)")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    print(f"Python {sys.version.split()[0]}, NumPy {np.__version__}, {SIZE[0]}x{SIZE[1]}, "
          f"median of {args.repeats} batches")
    print("Workload                          CPU ms/op")
    context = actions.Snapshot(AIOV2_PROFILE, "LIVE")
    measure("Resolve LIVE key", lambda: actions.resolve(context, "n"), 500, args.repeats)
    for kind in ("c5/BLE", "acm/WIFI", "aio/ADSB/rx"):
        display(kind, "", args.repeats)
    for style in ("flat", "flat sixel", "isometric", "sixel"):
        display("aio/LIVE", style, args.repeats)
    signal_processing(args.repeats)
    replay(args.repeats)


if __name__ == "__main__":
    main()
