#!/bin/sh
# Builds Palantiri with swiftc directly, module by module.
#
# SwiftPM works too (Package.swift is kept in step), but this script needs only
# swiftc, so it builds where `swift build` is unavailable or broken.
#
#   scripts/build.sh [debug|release] [target...]
#   targets: orb core system client app icon tests (default: all but tests)
set -eu

cd "$(dirname "$0")/.."
CONFIG="${1:-release}"
[ $# -gt 0 ] && shift
TARGETS="${*:-orb core system client app icon}"

# Pick an SDK whose Swift interface matches this compiler: a half-updated
# Command Line Tools install can ship a newer default SDK than its swiftc.
if [ -z "${SDKROOT:-}" ]; then
    want="$(swiftc --version 2>&1 | sed -n 's/.*Apple Swift version \([0-9]*\.[0-9]*\).*/\1/p' | head -1)"
    for sdk in $(ls -d "$(xcrun --show-sdk-platform-path 2>/dev/null || echo /Library/Developer/CommandLineTools)"/../SDKs/MacOSX*.sdk /Library/Developer/CommandLineTools/SDKs/MacOSX[0-9]*.sdk 2>/dev/null | sort -rV); do
        iface="$sdk/usr/lib/swift/Swift.swiftmodule/arm64e-apple-macos.swiftinterface"
        [ -f "$iface" ] || continue
        if sed -n 2p "$iface" | grep -q "Apple Swift version $want"; then SDKROOT="$sdk"; break; fi
    done
fi
export SDKROOT="${SDKROOT:-$(xcrun --show-sdk-path)}"

# One build at a time on this machine (RAM): wait for a lock directory.
LOCK="${TMPDIR:-/tmp}/palantiri-swiftc.lock"
while ! mkdir "$LOCK" 2>/dev/null; do
    if [ -f "$LOCK/pid" ] && ! kill -0 "$(cat "$LOCK/pid")" 2>/dev/null; then rm -rf "$LOCK"; continue; fi
    sleep 1
done
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT INT TERM

OUT=".build/swiftc-$CONFIG"
MODS="$OUT/modules"
mkdir -p "$MODS"
ARCH="$(uname -m)"
TARGET="$ARCH-apple-macos14.0"
if [ "$CONFIG" = release ]; then OPT="-O -whole-module-optimization"; else OPT="-Onone -g -DDEBUG"; fi
COMMON="-target $TARGET -sdk $SDKROOT $OPT -swift-version 5 -I $MODS -L $OUT"

lib() { # name sources-dir
    name="$1"; dir="$2"
    echo "==> $name"
    # shellcheck disable=SC2046,SC2086
    swiftc $COMMON -parse-as-library -module-name "$name" \
        -emit-module -emit-module-path "$MODS/$name.swiftmodule" \
        -emit-library -static -o "$OUT/lib$name.a" $(find "$dir" -name '*.swift' | sort)
}

exe() { # name sources-dir libs...
    name="$1"; dir="$2"; shift 2
    echo "==> $name"
    links=""
    for l in "$@"; do links="$links -l$l"; done
    # shellcheck disable=SC2086
    swiftc $COMMON -module-name "$(echo "$name" | tr -c 'A-Za-z0-9\n' '_')" $links ${EXTRA:-} \
        -o "$OUT/$name" $(find "$dir" -name '*.swift' | sort)
}

for t in $TARGETS; do
    case "$t" in
        orb) lib PalantiriOrb Sources/PalantiriOrb ;;
        core) lib PalantiriCore Sources/PalantiriCore ;;
        system) lib PalantiriSystem Sources/PalantiriSystem ;;
        client) lib PalantiriClient Sources/PalantiriClient ;;
        app) # Sparkle (updates) is linked from Vendor/ and embedded in Contents/Frameworks by bundle.sh.
            scripts/fetch-sparkle.sh
            EXTRA="-F Vendor/Sparkle -framework Sparkle -Xlinker -rpath -Xlinker @executable_path/../Frameworks"
            exe Palantiri Sources/PalantiriApp PalantiriClient PalantiriSystem PalantiriCore PalantiriOrb
            EXTRA="" ;;
        icon) exe palantiri-icon Sources/palantiri-icon PalantiriOrb ;;
        tests) exe palantiri-tests Tests/PalantiriCoreTests PalantiriCore ;;
        *) echo "unknown target $t" >&2; exit 2 ;;
    esac
done
echo "==> built into $OUT"
