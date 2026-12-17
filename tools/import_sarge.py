#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Render every SGT. WARHOG routine once, using a local source checkout."""
import argparse
from pathlib import Path
import re
import subprocess
import tempfile

import numpy as np

REVISION = "ef7dc21c50fb00749de50939baf09f568737d6e5"
HERE = Path(__file__).resolve().parent
DEST = HERE.parent / "hog/data/sarge.npz"
FRAME = np.dtype([("pose", "u1", 10), ("scene", "u1", (80, 160))])


def render(source, work):
    revision = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    if revision != REVISION:
        raise SystemExit("Expected 0ct0sec/SGTWARHOG at " + REVISION)
    components = source / "components"
    ui = components / "warhog_ui"
    core = components / "warhog_core"
    companion = ui / "src/companion"
    header = (ui / "include/warhog/sarge.hpp").read_text()
    # Give the sampler access to the actual poses. SPECTRUMHOG draws speech
    # as terminal text, so leave just the balloon out of the original scene.
    (work / "warhog").mkdir()
    (work / "warhog/sarge.hpp").write_text(header.replace(
        "class Sarge {", "class Sarge {\n    friend struct Sampler;"))
    scene = (companion / "sarge_scene.cpp").read_text()
    call = "    drawBalloon(canvas, x, y, width, height, pig);"
    assert scene.count(call) == 1
    (work / "scene.cpp").write_text(scene.replace(call, ""))
    includes = (work, ui / "src", ui / "include", ui / "donor", companion,
                core / "include", components / "warhog_board/include")
    sources = [p for p in sorted(companion.glob("*.cpp")) if p.name != "sarge_scene.cpp"]
    exe = work / "sample"
    subprocess.run(["c++", "-std=c++17", "-O2", "-ffunction-sections", "-Wl,--gc-sections",
                    "-o", exe, *("-I" + str(p) for p in includes),
                    HERE / "sample_sarge.cpp", work / "scene.cpp", *sources, ui / "src/graphics/canvas.cpp",
                    ui / "src/graphics/theme.cpp", ui / "src/wardrive/actions.cpp",
                    core / "src/care.cpp", core / "src/survey/progression.cpp"],
                   check=True)

    def names(kind):
        body = re.search(r"enum class " + kind + r"[^{}]*{([^}]+)}", header)[1]
        return re.findall(r"\w+", body)

    routines = names("Gag")[1:-1] + names("Mood")
    clips = {}
    for i, name in enumerate(routines, 1):
        clips[name] = np.frombuffer(subprocess.check_output([exe, str(i)]), FRAME)
    return clips


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="SGTWARHOG at " + REVISION)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        clips = render(args.source, Path(work))
    if args.check:
        with np.load(DEST) as saved:
            if set(saved) != set(clips) or any(not np.array_equal(saved[k], v) for k, v in clips.items()):
                raise SystemExit("Sarge frames have changed")
    else:
        np.savez_compressed(DEST, **clips)
    print(f"{len(clips)} clips, {sum(map(len, clips.values()))} frames")


if __name__ == "__main__":
    main()
