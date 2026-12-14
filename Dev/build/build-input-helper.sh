#!/usr/bin/env bash
# Builds clipem-keys, the Linux helper the input overlay reads the allowed
# keys with (App/Shared/tray-widget/input_capture.py's LinuxKeys). Source:
# Dev/input-helper/main.c - read it: it's short, and it's all there is.
#
# Reproducible: no paths (-ffile-prefix-map), no build ID, no timestamps,
# static and stripped, so the same source and compiler make the same bytes
# and anyone can check the hash Settings > Input Overlay > i shows against
# one they built. Written to App/App/Shared/Tools/ (git-ignored), so
# release.sh's shared zip and checksums.json include it.
#
# Requirements: a C compiler (gcc or clang) and the kernel headers
# (Arch/CachyOS: sudo pacman -S --needed gcc linux-api-headers).
# musl-gcc is used when it's there: a small static binary.
#
# Usage: ./build/build-input-helper.sh [out-dir]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEV_DIR="$(dirname "$SCRIPT_DIR")"
OUT_DIR="${1:-$(dirname "$DEV_DIR")/App/App/Shared/Tools}"
CC="${CC:-$(command -v musl-gcc || command -v gcc || command -v cc)}"

[ -n "$CC" ] || { echo "ERROR: a C compiler is required" >&2; exit 1; }

mkdir -p "$OUT_DIR"
export SOURCE_DATE_EPOCH=0 LC_ALL=C
"$CC" -std=c11 -O2 -Wall -Wextra -Werror -static -s \
  -fno-ident -ffile-prefix-map="$DEV_DIR"=. -Wl,--build-id=none \
  -o "$OUT_DIR/clipem-keys" "$DEV_DIR/input-helper/main.c"
echo "Wrote $OUT_DIR/clipem-keys ($(sha256sum "$OUT_DIR/clipem-keys" | cut -d' ' -f1), built with $("$CC" --version | head -1))"
