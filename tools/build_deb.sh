#!/bin/bash
# Build the host application from the working tree on Debian.
set -euo pipefail
umask 022

usage() {
    echo "Usage: $0 [--install | --source]"
    echo "Use --source to export an unsigned Debian source package for review."
    echo "Build the Debian host package in dist/. With --install, ask APT to install this build."
}
case "$#:${1-}" in
    0:|1:--install|1:--source) ;;
    1:-h|1:--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac

cd -- "$(dirname -- "$0")/.."
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git log -1 --format=%ct)}"

mkdir -p dist
work=$(mktemp -d dist/.spectrumhog.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
# Export tracked working files only. Both builders start with the same host
# tree, without .git, firmware, local environments or receiver captures.
mkdir "$work/host"
git ls-files -z -- hog README.md LICENSE NOTICE licenses requirements.txt \
    docs/operator-manual.md 'docs/warhog-*.png' docs/logo.svg docs/cover.svg \
    'wiki/*.md' firmware/NOTICE firmware/NOTICE.espsoup tools/check_guides.py \
    packaging/debian/{stage,__main__.py,spectrumhog,spectrumhog.desktop} \
    tests/fixtures/logo-source.png tools/{make_logo.py,import_sarge.py,sample_sarge.cpp} \
    badger/{icon-spectrumhog.png,spectrumhog.py} |
    tar --no-recursion --null -T - -cf - | tar -xf - -C "$work/host"
if [[ ${1-} == --source ]]; then
    bash packaging/debian/build-source "$work"
    exit
fi

root="$work/root"
docs="$root/usr/share/doc/spectrumhog"
(cd "$work/host" && bash packaging/debian/stage ../root)
install -Dm644 packaging/debian/copyright "$docs/copyright"
gzip -9n < packaging/debian/changelog > "$docs/changelog.Debian.gz"
install -d "$root/usr/share/man/man1"
gzip -9n < packaging/debian/spectrumhog.1 > "$root/usr/share/man/man1/spectrumhog.1.gz"
install -Dm644 packaging/debian/control "$root/DEBIAN/control"
(
    cd "$root"
    # Like dpkg-gencontrol, round each file and symlink up to a KiB and
    # count directories as one KiB regardless of the build filesystem.
    find usr -printf '%y %s\n' | awk '
        { size += ($1 == "d" ? 1 : int(($2 + 1023) / 1024)) }
        END { print "Installed-Size: " size }
    ' >> DEBIAN/control
    find usr -type f -print0 | LC_ALL=C sort -z | xargs -0 md5sum > DEBIAN/md5sums
)
dpkg-deb --root-owner-group --build "$root" "$work"
# Only this build's private directory has exactly one package. dist/ may
# contain other revisions, including the one currently on GitHub.
packages=("$work"/spectrumhog_*.deb)
deb=${packages[0]##*/}
(cd "$work" && sha256sum "$deb" > "$deb.sha256")
mv -vT -- "$work/$deb" "dist/$deb"
mv -vT -- "$work/$deb.sha256" "dist/$deb.sha256"

if [[ ${1-} == --install ]]; then
    elevate=()
    if (( EUID != 0 )); then
        elevate=(sudo)
    fi
    # A new checkout may still carry the same Debian revision.
    "${elevate[@]}" apt-get --no-remove install --reinstall "./dist/$deb"
    echo "Try the receiver without hardware: spectrumhog --demo"
fi
