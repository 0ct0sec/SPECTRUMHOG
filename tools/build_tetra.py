#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the optional single-carrier TETRA helper from pinned upstream sources.

Requires git, CMake, a C/C++ compiler, patch, and the VOLK development library.
Downloads the ETSI reference speech codec directly from ETSI; the codec is not
redistributed by SPECTRUMHOG. Installs only the helper under the selected prefix.
No package manager, elevated privileges, or upstream install scripts are used.
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

REPOSITORY = "https://github.com/martinezpl/sdr-tetra-analyzer.git"
REVISION = "eb55fb187db47c96746ce7ef386f2d568cbd8cfe"
SUBMODULES = {
    "sdrpp-tetra-demodulator": "b76a49114cc82bb7cb3f0184ef89b3c1fcc91865",
    "third_party/sdrpp": "8c9f5ee8fe405775bfcd62c8c8f8c0fc928a64af",
}
CODEC_URL = (
    "https://www.etsi.org/deliver/etsi_en/300300_300399/30039502/"
    "01.03.01_60/en_30039502v010301p0.zip"
)
CODEC_SHA256 = "1fe18c4773c8ccb52ef23ca5b4a0b0841b38d54ddd5d9c7d86eb8b060f132f39"
PATCHES = (
    "makefile-cleanups.patch",
    "fix_64bit.patch",
    "round_private.patch",
    "filename-case.patch",
    "log_stderr.patch",
)
ROOT = Path(__file__).resolve().parents[1]


def run(*args, cwd=None, input=None):
    subprocess.run([str(arg) for arg in args], cwd=cwd, input=input, check=True)


def git_output(source, *args):
    return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()


def check_checkout(source, revision):
    if git_output(source, "rev-parse", "HEAD") != revision:
        raise RuntimeError("%s must be checked out at %s" % (source, revision))
    if git_output(
        source, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all"
    ):
        raise RuntimeError("%s has tracked changes; use a clean pinned checkout" % source)


def prepare_source(source):
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        run("git", "clone", "--no-checkout", REPOSITORY, source)
        run("git", "checkout", "--detach", REVISION, cwd=source)
    check_checkout(source, REVISION)
    for path, revision in SUBMODULES.items():
        target = source / path
        if not (target / ".git").exists():
            run("git", "submodule", "update", "--init", "--recursive", "--", path, cwd=source)
        check_checkout(target, revision)
    decoder = source / "sdrpp-tetra-demodulator"
    unexpected = git_output(
        decoder, "ls-files", "--others", "--exclude-standard", "--", "src/dsp", "src/decoder/src"
    )
    if unexpected:
        raise RuntimeError(
            "untracked files in decoder compilation directories; use a clean source checkout"
        )


def download_codec(archive):
    if archive.exists() and hashlib.sha256(archive.read_bytes()).hexdigest() == CODEC_SHA256:
        return
    archive.parent.mkdir(parents=True, exist_ok=True)
    print("Downloading the reference codec from ETSI over HTTPS", flush=True)
    request = urllib.request.Request(CODEC_URL, headers={"User-Agent": "SPECTRUMHOG-TETRA-build/1"})
    with urllib.request.urlopen(request, timeout=60) as response:
        if not response.url.startswith("https://"):
            raise RuntimeError("ETSI codec download redirected away from HTTPS")
        data = response.read(8 * 1024 * 1024 + 1)
    if hashlib.sha256(data).hexdigest() != CODEC_SHA256:
        raise RuntimeError("ETSI codec SHA-256 mismatch; refusing to build changed content")
    with tempfile.NamedTemporaryFile(dir=archive.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(data)
    temporary.replace(archive)


def prepare_codec(source, cache):
    decoder = source / "sdrpp-tetra-demodulator/src/decoder"
    patches = decoder / "etsi_codec-patches"
    archive = cache / "en_30039502v010301p0.zip"
    download_codec(archive)
    # Recreate expected source from the verified archive. Preserve an existing
    # codec directory (including ignored user edits in a supplied checkout).
    codec = decoder / "codec"
    with tempfile.TemporaryDirectory(prefix="hog-tetra-codec-", dir=decoder) as tmp:
        stage = Path(tmp)
        with zipfile.ZipFile(archive) as files:
            for entry in files.infolist():
                parts = Path(entry.filename).parts
                if not parts or parts[0].lower() not in ("c-code", "amr-code"):
                    continue
                if len(parts) != 2 or entry.is_dir():
                    continue
                name = parts[1].lower() if parts[1].isupper() else parts[1]
                target = stage / parts[0].lower() / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(files.read(entry).replace(b"\r\n", b"\n"))
        for name in PATCHES:
            run(
                "patch",
                "--batch",
                "--forward",
                "-p1",
                "-d",
                stage,
                input=(patches / name).read_bytes().replace(b"\r\n", b"\n"),
            )
        if "typedef int16_t Word16" not in (stage / "c-code/source.h").read_text():
            raise RuntimeError("reference codec 64-bit patch was not applied")
        if codec.is_symlink():
            raise RuntimeError("codec directory is a symlink; use an ordinary pinned checkout")
        if codec.exists():
            for expected in stage.rglob("*"):
                if expected.is_file():
                    existing = codec / expected.relative_to(stage)
                    if (
                        not existing.is_file()
                        or existing.is_symlink()
                        or existing.read_bytes() != expected.read_bytes()
                    ):
                        raise RuntimeError(
                            "%s differs from the verified codec; use a fresh --cache directory"
                            % existing
                        )
        else:
            shutil.copytree(stage, codec)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cache_default = (
        Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "spectrumhog/tetra"
    )
    parser.add_argument(
        "--source", type=Path, help="existing clean upstream checkout at the pinned revision"
    )
    parser.add_argument(
        "--cache", type=Path, default=cache_default, help="download/build directory"
    )
    parser.add_argument(
        "--prefix",
        type=Path,
        default=Path.home() / ".local",
        help="installation prefix (default: ~/.local)",
    )
    parser.add_argument(
        "--jobs", type=int, default=min(os.cpu_count() or 1, 4), help="parallel compiler jobs"
    )
    args = parser.parse_args(argv)
    if not 1 <= args.jobs <= 64:
        parser.error("--jobs must be from 1 to 64")
    for command in ("git", "cmake", "patch"):
        if shutil.which(command) is None:
            raise RuntimeError("missing build tool: " + command)
    cache = args.cache.expanduser().resolve()
    source = args.source.expanduser().resolve() if args.source else cache / "source"
    prepare_source(source)
    prepare_codec(source, cache)
    build = cache / "build"
    run(
        "cmake",
        "-S",
        ROOT / "tools/tetra_bridge",
        "-B",
        build,
        "-DTETRA_SOURCE=" + str(source),
        "-DCMAKE_BUILD_TYPE=Release",
    )
    run("cmake", "--build", build, "--parallel", args.jobs)
    executable = build / "hog-tetra-rx"
    target_dir = args.prefix.expanduser().resolve() / "bin"
    target_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=".hog-tetra-rx-", dir=target_dir, delete=False
    ) as handle:
        temporary = Path(handle.name)
    try:
        shutil.copyfile(executable, temporary)
        temporary.chmod(0o755)
        temporary.replace(target_dir / "hog-tetra-rx")
    finally:
        temporary.unlink(missing_ok=True)
    print("Installed %s" % (target_dir / "hog-tetra-rx"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError, zipfile.BadZipFile) as exc:
        print("TETRA build failed: %s" % exc, file=sys.stderr)
        sys.exit(1)
