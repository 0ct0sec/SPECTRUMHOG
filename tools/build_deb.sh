#!/bin/bash
# Build the host application from the working tree on Debian.
set -euo pipefail
umask 022

usage() {
    echo "Usage: $0 [--install]"
    echo "Build the Debian host package in dist/. With --install, ask APT to install this build."
}
case "$#:${1-}" in
    0:|1:--install) ;;
    1:-h|1:--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac

cd -- "$(dirname -- "$0")/.."
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git log -1 --format=%ct)}"

mkdir -p dist
work=$(mktemp -d dist/.spectrumhog.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
root="$work/root"
app="$root/usr/share/spectrumhog"
docs="$root/usr/share/doc/spectrumhog"

# Keep relative paths for runtime assets and links in the offline manual.
install_tracked() {
    local destination=$1
    shift
    git ls-files -z -- "$@" | while IFS= read -r -d '' file; do
        install -Dm644 "$file" "$destination/$file"
    done
}
install_tracked "$app" hog
install_tracked "$docs" README.md LICENSE licenses docs/operator-manual.md \
    'docs/warhog-*.png' docs/logo.svg docs/cover.svg 'wiki/*.md' \
    firmware/NOTICE firmware/NOTICE.espsoup
install -Dm644 packaging/debian/__main__.py "$app/__main__.py"
install -Dm644 requirements.txt "$app/requirements.txt"
install -Dm755 packaging/debian/spectrumhog "$root/usr/bin/spectrumhog"
install -Dm644 packaging/debian/spectrumhog.desktop "$root/usr/share/applications/spectrumhog.desktop"
install -d "$root/usr/share/pixmaps"
ln -s ../spectrumhog/hog/data/logo.png "$root/usr/share/pixmaps/spectrumhog.png"
install -Dm644 NOTICE "$docs/copyright"
ln -s copyright "$docs/NOTICE"
ln -s ../../spectrumhog/hog "$docs/hog"
# Catch assets or link targets that exist only in the checkout.
python3 -B tools/check_guides.py "$docs"
install -Dm644 packaging/debian/control "$root/DEBIAN/control"
(
    cd "$root"
    du -sk --apparent-size usr | awk '{print "Installed-Size: " $1}' >> DEBIAN/control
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
