#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build optional receive-only helpers. Only this explicit build fetches code."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

SOURCES = {
    "libacars": ("szpajder/libacars", "88402846bd0521627503e13c7c69e513f37979a0"),
    "cJSON": ("DaveGamble/cJSON", "c859b25da02955fef659d658b8f324b5cde87be3"),
    "dumpvdl2": ("szpajder/dumpvdl2", "686e87f2294ef6275855ba7364bd4bb9a0f8f56a"),
    "acarsdec": ("f00b4r0/acarsdec", "8f964205651b4b60dbfe0b4bf65ce8b7b2666741"),
    "dump978": ("mutability/dump978", "c7c4ad2f953692eadc5702aa8f059ea93fba2934"),
    "gg": ("47494749/dump1090-gg", "1fb886f403827afd8580c93bcd404146a5c12cd6"),
}


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def checkout(cache, name):
    project, commit = SOURCES[name]
    path = cache / name
    if not path.exists():
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            src = Path(tmp) / name
            run("git", "init", "-q", src)
            git = ("git", "-C", src)
            run(*git, "remote", "add", "origin", "https://github.com/" + project + ".git")
            if name == "gg":
                run(*git, "sparse-checkout", "set", "src/decode/flarm", "src/util")
            run(*git, "fetch", "--depth=1", "--filter=blob:none", "origin", commit)
            run(*git, "checkout", "--detach", commit)
            src.rename(path)
    git = ("git", "-C", path)
    if subprocess.check_output((*git, "rev-parse", "HEAD"), text=True).strip() != commit:
        raise SystemExit("Expected %s at %s. Use an empty --cache directory." % (path, commit))
    if subprocess.check_output((*git, "status", "--porcelain", "--untracked-files=no")):
        raise SystemExit("Tracked changes in " + str(path))
    return path


def build(cache, tmp, prefix):
    # Compile a clean copy of each pinned tree, never locally added or generated files.
    for name in SOURCES:
        src = checkout(cache, name)
        files = subprocess.check_output(("git", "-C", src, "ls-files", "-z"), text=True)
        for file in files.split("\0"):
            if file and (name != "gg" or file.startswith(("src/decode/flarm/", "src/util/"))):
                target = tmp / name / file
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src / file, target)
    stage = tmp / "stage"
    env = dict(os.environ, PKG_CONFIG_PATH=str(stage / "lib/pkgconfig"))
    for name, options in [
        ("libacars", []),
        ("cJSON", ["-DENABLE_CJSON_TEST=OFF", "-DBUILD_SHARED_LIBS=OFF"]),
        ("dumpvdl2", ["-DRTLSDR=OFF", "-DMIRISDR=OFF", "-DSDRPLAY=OFF", "-DSDRPLAY3=OFF",
                      "-DSOAPYSDR=OFF", "-DETSY_STATSD=OFF", "-DZMQ=OFF", "-DSQLITE=OFF",
                      "-DRAW_BINARY_FORMAT=OFF"]),
        ("acarsdec", ["-DRTLSDR=OFF", "-DALSA=OFF", "-DAIRSPY=OFF", "-DSDRPLAY=OFF",
                      "-DSOAPYSDR=OFF", "-DSNDFILE=OFF", "-DMQTT=OFF"]),
    ]:
        dest = tmp / ("build-" + name)
        run("cmake", "-S", tmp / name, "-B", dest, "-DCMAKE_INSTALL_PREFIX=" + str(stage),
            "-DCMAKE_INSTALL_LIBDIR=lib", "-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON",
            "-DCMAKE_INSTALL_RPATH=$ORIGIN", *options, env=env)
        run("cmake", "--build", dest, "-j3")
        if name in ("libacars", "cJSON"):
            run("cmake", "--install", dest)
    run("make", "-C", tmp / "dump978", "dump978")
    glider = tmp / "gg/src/decode/flarm"
    cxx = ("c++", "-std=c++17", "-O3", "-ffast-math", "-fno-finite-math-only",
           "-I", glider, "-I", tmp / "gg/src/util")
    # Keep the upstream LDPC check, but use our OGN1 parser after that check.
    run(*cxx, "-Dogntp_decode_packet=unused_ogn_parser", "-c", "ogntp_decode.cpp", cwd=glider)
    run(*cxx, "flarm_demod.cpp", "p3i_demod.cpp", "flarm_decode.cpp", "ogntp_decode.o",
        "adsl_decode.cpp", "p3i_decode.cpp", Path(__file__).resolve().with_name("aircraft_traffic.cpp"),
        "-o", tmp / "hog-traffic", cwd=glider)
    prefix.mkdir(parents=True, exist_ok=True)
    for artifact in ("stage/lib/libacars-2.so.2", "build-dumpvdl2/src/dumpvdl2",
                     "build-acarsdec/acarsdec", "dump978/dump978", "hog-traffic"):
        with tempfile.NamedTemporaryFile(dir=prefix, delete=False) as handle:
            out = Path(handle.name)
            shutil.copyfile(tmp / artifact, out)
            out.chmod(0o755)
        out.replace(prefix / Path(artifact).name)
    print("Installed aircraft decoders in", prefix)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/spectrumhog/aircraft")
    parser.add_argument("--prefix", type=Path, default=Path.home() / ".local/lib/spectrumhog/aircraft")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="hog-build-aircraft-") as directory:
        build(args.cache.resolve(), Path(directory), args.prefix.resolve())
