#!/bin/sh
# Builds Palantiri.app signed with the Developer ID, has Apple notarize it, staples the
# ticket, then does the same for the DMG people download:
# build/notarized/Palantiri.app and Palantiri-<version>.dmg, ready for release-update.sh.
# Never asks for a password and never touches the login keychain.
#
#   scripts/notarize.sh              build, sign, notarize, staple
#   scripts/notarize.sh --sign-only  build and sign only (no upload to Apple)
#
# Everything private is in ~/.palantiri-release (PALANTIRI_RELEASE_DIR), readable only by you:
#   signing.keychain-db + signing-keychain.pass   the Developer ID key, in its own keychain
#   developerID_application.cer                   the certificate (picks the identity)
#   notary.env   how to sign in to Apple's notary service, either
#                  NOTARY_KEY_ID=... and NOTARY_ISSUER=...  (with AuthKey_<KEY_ID>.p8 beside it), or
#                  NOTARY_APPLE_ID=... and NOTARY_TEAM_ID=... (with the app-specific password in notary-password)
set -eu

cd "$(dirname "$0")/.."
D="${PALANTIRI_RELEASE_DIR:-$HOME/.palantiri-release}"
KC="$D/signing.keychain-db"
CERT="$D/developerID_application.cer"
OUT="build/notarized"
APP="$OUT/Palantiri.app"
SIGN_ONLY=0; [ "${1:-}" = "--sign-only" ] && SIGN_ONLY=1

for f in "$KC" "$D/signing-keychain.pass" "$CERT"; do [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }; done
HASH="$(openssl x509 -inform der -in "$CERT" -noout -fingerprint -sha1 | cut -d= -f2 | tr -d :)"

# The signing keychain joins the keychain list only while signing, then is locked
# and removed again, so nothing on this Mac ever asks to unlock it.
ORIG="$(security list-keychains -d user | sed 's/^ *"//; s/"$//')"
restore() {
    security lock-keychain "$KC" 2>/dev/null || true
    # shellcheck disable=SC2086
    security list-keychains -d user -s $ORIG
}
unlock() {
    trap restore EXIT INT TERM
    # shellcheck disable=SC2086
    security list-keychains -d user -s "$KC" $ORIG
    security unlock-keychain -p "$(cat "$D/signing-keychain.pass")" "$KC"
}
unlock

mkdir -p "$OUT"
PALANTIRI_APP_OUT="$APP" SIGN_IDENTITY="$HASH" SIGN_KEYCHAIN="$KC" scripts/bundle.sh release
restore; trap - EXIT INT TERM

codesign --verify --strict --deep "$APP"
codesign -dvv "$APP" 2>&1 | grep -E "^Authority=Developer ID Application|^Timestamp" >/dev/null ||
    { echo "$APP is not signed with a timestamped Developer ID" >&2; exit 1; }
echo "==> signed $APP"
[ "$SIGN_ONLY" = 1 ] && exit 0

[ -f "$D/notary.env" ] || { echo "missing $D/notary.env (see the top of this script)" >&2; exit 1; }
# shellcheck disable=SC1091
. "$D/notary.env"
if [ -n "${NOTARY_KEY_ID:-}" ]; then
    set -- --key "$D/AuthKey_$NOTARY_KEY_ID.p8" --key-id "$NOTARY_KEY_ID"
    [ -n "${NOTARY_ISSUER:-}" ] && set -- "$@" --issuer "$NOTARY_ISSUER"   # Team keys only
else
    set -- --apple-id "$NOTARY_APPLE_ID" --team-id "$NOTARY_TEAM_ID" --password "$(cat "$D/notary-password")"
fi

# notarize FILE NAME: uploads FILE, waits for Apple's scan, keeps its log as NAME-log.json.
notarize() {
    file="$1"; name="$2"; shift 2
    echo "==> sending $name to Apple's notary service (usually a few minutes)"
    xcrun notarytool submit "$file" "$@" --wait --timeout 2h --output-format json > "$OUT/$name-submit.json" || true
    status="$(plutil -extract status raw -o - "$OUT/$name-submit.json" 2>/dev/null || echo unknown)"
    id="$(plutil -extract id raw -o - "$OUT/$name-submit.json" 2>/dev/null || echo)"
    [ -n "$id" ] && xcrun notarytool log "$id" "$@" "$OUT/$name-log.json" >/dev/null 2>&1 || true
    [ "$status" = "Accepted" ] || { echo "notarization of $name: $status; Apple's log: $OUT/$name-log.json" >&2; exit 1; }
    echo "==> $name accepted"
}

ZIP="$OUT/Palantiri-notarize.zip"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"
notarize "$ZIP" app "$@"
rm -f "$ZIP"
xcrun stapler staple "$APP"
xcrun stapler validate "$APP"
spctl --assess --type execute --verbose=2 "$APP"

# The DMG: the stapled app beside a shortcut to Applications.
VERSION="$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$APP/Contents/Info.plist")"
DMG="$OUT/Palantiri-$VERSION.dmg"
STAGE="$(mktemp -d)"
ditto "$APP" "$STAGE/Palantiri.app"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
hdiutil create -quiet -volname Palantiri -srcfolder "$STAGE" -fs HFS+ -format ULFO "$DMG"
rm -rf "$STAGE"
unlock
codesign --force --timestamp --keychain "$KC" --sign "$HASH" "$DMG"
restore; trap - EXIT INT TERM
notarize "$DMG" dmg "$@"
xcrun stapler staple "$DMG"
xcrun stapler validate "$DMG"
spctl --assess --type open --context context:primary-signature --verbose=2 "$DMG"
echo "==> notarized and stapled: $APP and $DMG (next: scripts/release-update.sh)"
