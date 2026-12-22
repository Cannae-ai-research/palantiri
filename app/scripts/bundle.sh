#!/bin/sh
# Builds Palantiri.app: compiles with scripts/build.sh, assembles the bundle,
# adds the icon and Info.plist, and signs it ad hoc (or with $SIGN_IDENTITY).
#
#   scripts/bundle.sh [release|debug]     -> build/Palantiri.app
set -eu

cd "$(dirname "$0")/.."
CONFIG="${1:-release}"
scripts/build.sh "$CONFIG"

APP="${PALANTIRI_APP_OUT:-build/Palantiri.app}"   # notarize.sh builds into its own folder
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp ".build/swiftc-$CONFIG/Palantiri" "$APP/Contents/MacOS/Palantiri"
cp Resources/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
cp Resources/Info.plist "$APP/Contents/Info.plist"
cp -R Resources/ProviderLogos "$APP/Contents/Resources/ProviderLogos"
mkdir -p "$APP/Contents/Frameworks"
ditto Vendor/Sparkle/Sparkle.framework "$APP/Contents/Frameworks/Sparkle.framework"
cp Vendor/Sparkle/LICENSE "$APP/Contents/Resources/Sparkle-LICENSE.txt"   # MIT: its notice ships with it


# The brain ships inside the app: its own Python, libraries and code, so the app
# needs nothing outside itself. (Whisper Small is downloaded by users, not shipped.)
scripts/brain-runtime.sh
mkdir -p "$APP/Contents/Resources/brain"
ditto build/brain-runtime/python "$APP/Contents/Resources/brain/python"
# Leftovers naming the Mac it was built on: the unused console script (the app runs
# `python -m palantiri`), pip's record of the source folder, and Python's build paths.
BPY="$APP/Contents/Resources/brain/python"
SYSCFG="$BPY/lib/python3.13/_sysconfigdata__darwin_darwin.py"
rm -f "$BPY/bin/palantiri" "$BPY"/lib/python3.13/site-packages/palantiri-*.dist-info/direct_url.json
sed -i '' "s|$HOME/[^'\" ]*cpython-3[^/'\" ]*|/install|g" "$SYSCFG"
"$BPY/bin/python3.13" -E -s -m py_compile "$SYSCFG"
install_name_tool -id @rpath/libpython3.13.dylib "$BPY/lib/libpython3.13.dylib" 2>/dev/null
if grep -rlaF "$HOME" "$APP" >&2; then echo "the files above still name this Mac's home folder" >&2; exit 1; fi

IDENTITY="${SIGN_IDENTITY:--}"
# Developer ID builds need Apple's secure timestamp on every signature (notarization
# requires it); ad hoc builds skip it. SIGN_KEYCHAIN names the keychain holding the identity.
if [ "$IDENTITY" = "-" ]; then TS="--timestamp=none"; KCARG=""; else TS="--timestamp"; KCARG="${SIGN_KEYCHAIN:+--keychain $SIGN_KEYCHAIN}"; fi
# macOS remembers privacy grants (Screen Recording, Accessibility, Input
# Monitoring, Microphone) by the app's designated requirement. An ad hoc
# signature's default requirement is its code hash, which changes on every
# build, so macOS would forget the grants and ask again. Pin the requirement
# to the bundle id instead, so a rebuilt Palantiri keeps its permissions.
# The brain's Python first, inside out: every library, then the interpreter with
# its own entitlements (it loads its own modules and JIT-compiles). The app is
# signed last, without --deep, so these signatures are kept.
PYDIR="$APP/Contents/Resources/brain/python"
find "$PYDIR" -type f \( -name '*.so' -o -name '*.dylib' \) -print0 |
    xargs -0 -n 40 -P 4 codesign --force --options runtime $TS $KCARG --sign "$IDENTITY"
codesign --force --options runtime $TS $KCARG --entitlements Resources/Brain.entitlements \
    --sign "$IDENTITY" "$PYDIR/bin/python3.13"
# Sparkle (updates), inside out as its docs say: XPC services, its helper tools, then the framework.
SPK="$APP/Contents/Frameworks/Sparkle.framework/Versions/B"
codesign --force --options runtime $TS $KCARG --sign "$IDENTITY" "$SPK/XPCServices/Installer.xpc"
codesign --force --options runtime $TS $KCARG --preserve-metadata=entitlements --sign "$IDENTITY" "$SPK/XPCServices/Downloader.xpc"
codesign --force --options runtime $TS $KCARG --sign "$IDENTITY" "$SPK/Autoupdate"
codesign --force --options runtime $TS $KCARG --sign "$IDENTITY" "$SPK/Updater.app"
codesign --force --options runtime $TS $KCARG --sign "$IDENTITY" "$APP/Contents/Frameworks/Sparkle.framework"
if [ "$IDENTITY" = "-" ]; then
    REQ='designated => identifier "ai.cannae.palantiri"'
    # An ad hoc app has no team, so the hardened runtime would refuse to load the
    # embedded Sparkle framework; local ad hoc builds alone may load it. Developer ID
    # builds (SIGN_IDENTITY) share one team with Sparkle and keep library validation.
    ENT="$(mktemp)"; cp Resources/Palantiri.entitlements "$ENT"
    /usr/libexec/PlistBuddy -c "Add :com.apple.security.cs.disable-library-validation bool true" "$ENT"
    codesign --force --options runtime --entitlements "$ENT" \
        --requirements "=$REQ" --sign - "$APP" >/dev/null
    rm -f "$ENT"
else
    codesign --force --options runtime $TS $KCARG --entitlements Resources/Palantiri.entitlements \
        --sign "$IDENTITY" "$APP" >/dev/null
fi
codesign --verify --strict "$APP" && codesign --verify "$PYDIR/bin/python3.13"
echo "==> $APP"
