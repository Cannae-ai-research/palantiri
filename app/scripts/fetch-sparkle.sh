#!/bin/sh
# Fetches Sparkle (the MIT-licensed macOS updater) into Vendor/Sparkle, pinned to
# one release and checked against its SHA-256 before anything is unpacked.
# Nothing here is committed: bundle.sh runs this when Vendor/Sparkle is missing.
#
#   scripts/fetch-sparkle.sh
set -eu

cd "$(dirname "$0")/.."
VERSION="2.11.0"
SHA256="34940e60a4f8a0b1c3bcbb8a6ecc15a0708b55d0b667e9a3bfc732df354bb89e"
URL="https://github.com/sparkle-project/Sparkle/releases/download/$VERSION/Sparkle-$VERSION.tar.xz"
DEST="Vendor/Sparkle"

if [ -f "$DEST/VERSION" ] && [ "$(cat "$DEST/VERSION")" = "$VERSION" ]; then
    echo "==> Sparkle $VERSION already in $DEST"; exit 0
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
echo "==> downloading Sparkle $VERSION"
curl -fsSL --proto '=https' --tlsv1.2 -o "$TMP/sparkle.tar.xz" "$URL"
GOT="$(shasum -a 256 "$TMP/sparkle.tar.xz" | cut -d' ' -f1)"
if [ "$GOT" != "$SHA256" ]; then
    echo "Sparkle download checksum mismatch (got $GOT); refusing to use it" >&2; exit 1
fi
mkdir "$TMP/x"
tar -xJf "$TMP/sparkle.tar.xz" -C "$TMP/x"
codesign --verify --strict --deep "$TMP/x/Sparkle.framework"

rm -rf "$DEST"
mkdir -p "$DEST"
ditto "$TMP/x/Sparkle.framework" "$DEST/Sparkle.framework"
mkdir -p "$DEST/bin"
for tool in generate_appcast sign_update; do cp "$TMP/x/bin/$tool" "$DEST/bin/$tool"; done
cp "$TMP/x/LICENSE" "$DEST/LICENSE"
echo "$VERSION" > "$DEST/VERSION"
echo "==> Sparkle $VERSION in $DEST"
