#!/bin/sh
# Builds the brain that ships inside Palantiri.app: a relocatable CPython
# (python-build-standalone, managed by uv) with the brain and its dependencies.
#
#   scripts/brain-runtime.sh   -> build/brain-runtime/python
#
# The Python and the dependencies are rebuilt only when brain/pyproject.toml
# changes; the brain's own code is refreshed on every run.
set -eu
cd "$(dirname "$0")/.."
UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
BRAIN="$(cd ../brain && pwd)"
OUT="build/brain-runtime"
PY="$OUT/python/bin/python3"
STAMP="$OUT/.deps"
WANT="$(cat "$BRAIN/pyproject.toml" "$0" | shasum | cut -d' ' -f1)"

if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$WANT" ]; then
    echo "==> brain runtime: Python and dependencies"
    rm -rf "$OUT"
    mkdir -p "$OUT"
    SRC="$("$UV" python find --managed-python 3.13)"
    BASE="$(cd "$(dirname "$SRC")/.." && pwd -P)"
    cp -R "$BASE" "$OUT/python"
    # Never used by a running brain: PyTorch only converts Whisper checkpoints (530 MB);
    # numba, llvmlite and scipy only give word timestamps (200 MB; see import_mlx_whisper).
    printf 'torch\nnumba\nllvmlite\nscipy\n' > "$OUT/excludes.txt"
    "$UV" pip install --quiet --python "$PY" --break-system-packages --excludes "$OUT/excludes.txt" \
        "$BRAIN[all]"
    # Trim what a running brain never uses.
    LIB="$OUT/python/lib/python3.13"
    rm -rf "$LIB/test" "$LIB/idlelib" "$LIB/tkinter" "$LIB/turtledemo" "$LIB/ensurepip" "$LIB/lib2to3" \
           "$LIB/config-3.13-darwin" "$OUT/python/include" "$OUT/python/share" \
           "$OUT/python/lib/tcl"* "$OUT/python/lib/tk"* "$OUT/python/lib/itcl"* "$OUT/python/lib/thread"* \
           "$OUT/python/lib/pkgconfig" "$LIB/site-packages/pip" "$LIB/site-packages/pip-"*
    find "$LIB/site-packages" -type d \( -name tests -o -name test \) -prune -exec rm -rf {} +
    rm -rf "$LIB/site-packages/mlx/include"                 # C++ headers for custom kernels
    find "$OUT/python/bin" -type f ! -name 'python3*' -delete
    find "$OUT/python/bin" -type l ! -name 'python3*' -delete
    echo "$WANT" > "$STAMP"
fi

echo "==> brain runtime: the brain"
"$UV" pip install --quiet --python "$PY" --break-system-packages --no-deps \
    --reinstall-package palantiri --refresh-package palantiri "$BRAIN"
# Compile ahead of time: a signed app must never write into itself at run time.
find "$OUT/python" -name __pycache__ -type d -prune -exec rm -rf {} +
"$PY" -m compileall -q -j 0 "$OUT/python/lib/python3.13" >/dev/null || true
"$PY" -c "import palantiri, anthropic, openai, numpy; from palantiri.voice.stt import import_mlx_whisper; import_mlx_whisper(); print('==> brain runtime ready')"
