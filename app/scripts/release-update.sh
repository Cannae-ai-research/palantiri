#!/bin/sh
# Makes a release from the notarized DMG: the DMG itself (new downloads and Sparkle
# updates use the same file) and the appcast.xml feed that points to it, signed with
# the update key. Upload both to the GitHub release tagged v<version>; Palantiri reads
# the feed from the latest release.
#
#   scripts/release-update.sh      uses build/notarized (from notarize.sh), writes build/release/<version>
#
# The private key stays in a file only this user can read, never in the repo:
#   PALANTIRI_UPDATE_KEY   default ~/.palantiri-release/sparkle-ed25519.key
#   PALANTIRI_RELEASES     default Cannae-ai-research/palantiri (GitHub owner/repo)
set -eu

cd "$(dirname "$0")/.."
APP="build/notarized/Palantiri.app"
KEY="${PALANTIRI_UPDATE_KEY:-$HOME/.palantiri-release/sparkle-ed25519.key}"
REPO="${PALANTIRI_RELEASES:-Cannae-ai-research/palantiri}"
PLIST="$APP/Contents/Info.plist"
SIGN="Vendor/Sparkle/bin/sign_update"

[ -d "$APP" ] || { echo "no app at $APP" >&2; exit 1; }
[ -f "$KEY" ] || { echo "no update key at $KEY" >&2; exit 1; }
[ -x "$SIGN" ] || scripts/fetch-sparkle.sh
perm="$(stat -f %Lp "$KEY")"
[ "$perm" = 600 ] || [ "$perm" = 400 ] || { echo "update key must be readable only by you (chmod 600 $KEY)" >&2; exit 1; }

pl() { /usr/libexec/PlistBuddy -c "Print :$1" "$PLIST"; }
VERSION="$(pl CFBundleShortVersionString)"
BUILD="$(pl CFBundleVersion)"
MINOS="$(pl LSMinimumSystemVersion)"
DMG="Palantiri-$VERSION.dmg"
SRC="build/notarized/$DMG"
[ -f "$SRC" ] || { echo "no $SRC; run scripts/notarize.sh first" >&2; exit 1; }
xcrun stapler validate "$SRC" >/dev/null || { echo "$SRC is not notarized and stapled" >&2; exit 1; }
xcrun stapler validate "$APP" >/dev/null || { echo "$APP is not notarized and stapled" >&2; exit 1; }
OUT="build/release/$VERSION"
rm -rf "$OUT"; mkdir -p "$OUT"
cp "$SRC" "$OUT/$DMG"

# sign_update prints: sparkle:edSignature="..." length="..."
ATTRS="$("$SIGN" --ed-key-file "$KEY" "$OUT/$DMG")"
URL="https://github.com/$REPO/releases/download/v$VERSION/$DMG"
DATE="$(LC_ALL=C date -u '+%a, %d %b %Y %H:%M:%S +0000')"

cat > "$OUT/appcast.xml" <<EOF
<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">
  <channel>
    <title>Palantiri</title>
    <item>
      <title>Palantiri $VERSION</title>
      <pubDate>$DATE</pubDate>
      <sparkle:version>$BUILD</sparkle:version>
      <sparkle:shortVersionString>$VERSION</sparkle:shortVersionString>
      <sparkle:minimumSystemVersion>$MINOS</sparkle:minimumSystemVersion>
      <sparkle:hardwareRequirements>arm64</sparkle:hardwareRequirements>
      <enclosure url="$URL" type="application/octet-stream" $ATTRS/>
    </item>
  </channel>
</rss>
EOF
echo "==> $OUT/$DMG and $OUT/appcast.xml"
echo "    upload both to the GitHub release v$VERSION of $REPO"
