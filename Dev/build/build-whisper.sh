#!/usr/bin/env bash
# Builds the whisper.cpp speech-to-text binary ClipEm's clip editor makes
# captions with (App/Shared/tray-widget/captions.py), from official source:
#   - whisper.cpp  https://github.com/ggml-org/whisper.cpp  (pinned tag + commit)
# and fetches the models it runs (pinned by sha256), from the whisper.cpp
# project's own Hugging Face repos:
#   - ggml-base.en.bin, ggml-base.bin, ggml-small.en.bin, ggml-small.bin
#   - ggml-silero-v5.1.2.bin (voice activity detection: skips the silence
#     and game noise between words, where whisper otherwise makes text up)
# and the caption fonts (SIL Open Font License), byte-identical copies from
# Google Fonts' own repository at a pinned commit:
#   - Nunito, Inter, Montserrat, Atkinson Hyperlegible (Bold), Bangers, Noto Sans
# They ship inside the archive (whisper/fonts/), so the editor's preview and
# the export (Pillow) draw captions in the very same font files.
# Nothing runs over the network on the user's machine except downloading
# these from ClipEm's own release; transcription itself is fully local.
#
# Targets (both fully static - no runtime dependencies on the user's system):
#   linux-x86_64    native build (the fonts are the same in both archives)
#   windows-x86_64  cross-compiled with mingw-w64
#
# CPU only, built for x86-64 with AVX2/FMA/F16C (every desktop CPU since
# 2013-2015; ClipEm's OBS already needs one that new). No GPU backends.
#
# Output (in Dev/dist/whisper/, reused if already built for these pins):
#   whisper-<ver>-<rev>-linux-x86_64.tar.gz   whisper/bin/whisper-cli + LICENSE/SOURCES
#   whisper-<ver>-<rev>-windows-x86_64.zip    whisper/bin/whisper-cli.exe + LICENSE/SOURCES
#   whisper-<ver>-<rev>-source.tar.gz         the exact sources built
#   models/<name>.bin                         the models, as published upstream
#
# Requirements (Arch/CachyOS):
#   sudo pacman -S --needed base-devel git cmake mingw-w64-gcc curl
#
# Usage: ./build/build-whisper.sh [--force]
#   --list-assets   print the archives and models included in a release and exit
#   --force     rebuild even if the archives for these pins already exist
#   -h, --help show this help and exit
set -euo pipefail

case "${1:-}" in
  -h|--help)
    sed -n '2,/^set -euo pipefail/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'
    exit 0 ;;
esac

WHISPER_TAG="v1.9.6"
WHISPER_COMMIT="96ec4d9823e9d0211944172da35f9f29134af990"
# ClipEm's own build revision: bump it whenever the build flags change.
BUILD_REV="r1"
# name sha256 url - checked after every download.
MODELS=(
  "ggml-base.en.bin a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002 https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin"
  "ggml-base.bin 60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin"
  "ggml-small.en.bin c6138d6d58ecc8322097e0f987c32f1be8bb0a18532a3f88f734d1bbf9c41e5d https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.en.bin"
  "ggml-small.bin 1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin"
  "ggml-silero-v5.1.2.bin 29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin"
)

FONTS_COMMIT="ba5b6e57f9ba58c967fbe54dafb5eaa12fcc77c9"  # github.com/google/fonts
# path-in-ofl/ sha256 - each family's OFL.txt goes along as OFL-<family>.txt.
FONTS=(
  "nunito/Nunito[wght].ttf bb55a5ca5c2042335b3991af27c4d0705d0ef41cac6164ac737fd8f2a1e85207"
  "nunito/OFL.txt 580df76c95a1ec5ab878ceb25bb3d85c6a076804e9c970c8c6972aea775fdf65"
  "inter/Inter[opsz,wght].ttf 29160a80ff49ddcab2c97711247e08b1fab27a484a329ce8b813d820dc559031"
  "inter/OFL.txt 5b9321a4298cfeb6b34354164a1c3afc3db114569984c502b9b35d988fd58c57"
  "montserrat/Montserrat[wght].ttf 0f7b311b2f3279e4eef9b2f968bcdbab6e28f4daeb1f049f4f278a902bcd82f7"
  "montserrat/OFL.txt 8b7141c03fa4f8d44e6345d5d4931709290f0f67875e452e95ac1fd3a027802e"
  "atkinsonhyperlegible/AtkinsonHyperlegible-Bold.ttf 5a3b0c8cc8ca545155150b4512a1fa248298df121c50d6557e651e61fbdab92f"
  "atkinsonhyperlegible/OFL.txt f32d22b3908fcad2c86a74000614ec22e6a7f66ea7e867e616026a27aebdc143"
  "bangers/Bangers-Regular.ttf 4160a7311de9342674cce9160cde9fcbb30f48190397d86ff1b70b455af65824"
  "bangers/OFL.txt 630dd5a307c0657b094d324e069b390edf90182fe5003639e06c02a0e5769af7"
  "notosans/NotoSans[wdth,wght].ttf bfb7bb691513f12e734dc346c03a03f784912432d7e3fa8e56efcf906fe86b3d"
  "notosans/OFL.txt cee9892f9f0cc8fe882c9e9537ee6a89621d86ee7ceaf70b02e2b2b1c25c061a"
)

DEV_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="$DEV_DIR/dist/whisper"
WORK_DIR="$DEV_DIR/.whisper-build"
VERSION="${WHISPER_TAG#v}"
LINUX_ARCHIVE="$OUT_DIR/whisper-$VERSION-$BUILD_REV-linux-x86_64.tar.gz"
WINDOWS_ARCHIVE="$OUT_DIR/whisper-$VERSION-$BUILD_REV-windows-x86_64.zip"
SOURCE_ARCHIVE="$OUT_DIR/whisper-$VERSION-$BUILD_REV-source.tar.gz"
if [[ "${1:-}" == "--list-assets" ]]; then
  printf '%s\n' "$LINUX_ARCHIVE" "$WINDOWS_ARCHIVE" "$SOURCE_ARCHIVE"
  for entry in "${MODELS[@]}"; do
    printf '%s/models/%s\n' "$OUT_DIR" "${entry%% *}"
  done
  exit 0
fi
JOBS="$(nproc)"

for tool in git python3 cmake make gcc g++ x86_64-w64-mingw32-gcc x86_64-w64-mingw32-g++ curl sha256sum zip tar; do
  command -v "$tool" >/dev/null 2>&1 || {
    echo "$tool is required - see the Requirements comment at the top of this script." >&2
    exit 1
  }
done
mkdir -p "$WORK_DIR" "$OUT_DIR/models"

# --- Models ----------------------------------------------------------------
echo "=== Models ==="
for entry in "${MODELS[@]}"; do
  read -r name sha url <<<"$entry"
  target="$OUT_DIR/models/$name"
  if [[ ! -f "$target" ]] || [[ "$(sha256sum "$target" | cut -d' ' -f1)" != "$sha" ]]; then
    echo "Downloading $name"
    curl -fL --retry 3 -o "$target.part" "$url"
    got="$(sha256sum "$target.part" | cut -d' ' -f1)"
    [[ "$got" == "$sha" ]] || { echo "$name: sha256 $got, expected $sha" >&2; rm -f "$target.part"; exit 1; }
    mv "$target.part" "$target"
  fi
done

# --- Fonts -----------------------------------------------------------------
echo "=== Fonts ==="
FONT_DIR="$WORK_DIR/fonts-$FONTS_COMMIT"
mkdir -p "$FONT_DIR"
for entry in "${FONTS[@]}"; do
  read -r path sha <<<"$entry"
  family="${path%%/*}" file="${path#*/}"
  [[ "$file" == OFL.txt ]] && file="OFL-$family.txt"
  target="$FONT_DIR/$file"
  if [[ ! -f "$target" ]] || [[ "$(sha256sum "$target" | cut -d' ' -f1)" != "$sha" ]]; then
    encoded="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$path")"
    curl -fsSL --retry 3 -o "$target.part" "https://raw.githubusercontent.com/google/fonts/$FONTS_COMMIT/ofl/$encoded"
    got="$(sha256sum "$target.part" | cut -d' ' -f1)"
    [[ "$got" == "$sha" ]] || { echo "$path: sha256 $got, expected $sha" >&2; rm -f "$target.part"; exit 1; }
    mv "$target.part" "$target"
  fi
done

if [[ "${1:-}" != "--force" && -f "$LINUX_ARCHIVE" && -f "$WINDOWS_ARCHIVE" && -f "$SOURCE_ARCHIVE" ]]; then
  echo "whisper.cpp $VERSION ($BUILD_REV) already built in $OUT_DIR (pass --force to rebuild)"
  exit 0
fi

# --- Source ----------------------------------------------------------------
SRC="$WORK_DIR/src/whisper.cpp"
if [[ ! -d "$SRC/.git" ]]; then
  git init -q "$SRC"
  git -C "$SRC" remote add origin https://github.com/ggml-org/whisper.cpp.git
fi
git -C "$SRC" fetch -q --depth 1 origin "$WHISPER_COMMIT"
git -C "$SRC" checkout -q --force FETCH_HEAD
git -C "$SRC" clean -qfdx
[[ "$(git -C "$SRC" rev-parse HEAD)" == "$WHISPER_COMMIT" ]] || { echo "whisper.cpp: wrong commit" >&2; exit 1; }
tag_commit="$(git ls-remote https://github.com/ggml-org/whisper.cpp.git "refs/tags/$WHISPER_TAG^{}" | awk '{print $1}')"
[[ "$tag_commit" == "$WHISPER_COMMIT" ]] || {
  echo "whisper.cpp tag $WHISPER_TAG now points at $tag_commit, not the pinned $WHISPER_COMMIT - investigate." >&2
  exit 1
}

# --- Build -----------------------------------------------------------------
COMMON_FLAGS=(
  -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF
  -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF -DWHISPER_BUILD_EXAMPLES=ON
  -DWHISPER_SDL2=OFF -DWHISPER_CURL=OFF -DWHISPER_FFMPEG=OFF
  -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DGGML_CCACHE=OFF
  -DGGML_AVX=ON -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_BMI2=ON
  -DGGML_AVX512=OFF -DGGML_CUDA=OFF -DGGML_VULKAN=OFF -DGGML_METAL=OFF -DGGML_BLAS=OFF
)

build_target() {  # <name> <extra cmake flags...>
  local name="$1"
  shift
  echo -e "\n=== Building whisper.cpp $WHISPER_TAG ($name) ==="
  rm -rf "${WORK_DIR:?}/${name:?}"
  cmake -S "$SRC" -B "$WORK_DIR/$name" "${COMMON_FLAGS[@]}" "$@"
  cmake --build "$WORK_DIR/$name" --target whisper-cli -j"$JOBS"
}

write_notices() {  # <dir>
  cp "$SRC/LICENSE" "$1/LICENSE.txt"
  cat > "$1/SOURCES.txt" <<EOF
This whisper-cli was built for ClipEm from unmodified official sources:
  whisper.cpp $WHISPER_TAG  https://github.com/ggml-org/whisper.cpp  commit $WHISPER_COMMIT
Licensed under the MIT license (see LICENSE.txt). The exact source code is
published next to this download as whisper-$VERSION-$BUILD_REV-source.tar.gz,
and the build script is Dev/build/build-whisper.sh in the ClipEm repository.

The fonts in fonts/ are unmodified copies from https://github.com/google/fonts
(commit $FONTS_COMMIT), each under the SIL Open Font License (fonts/OFL-*.txt).
EOF
}

package() {  # <name> <binary> <archive>
  local stage="$WORK_DIR/$1/package"
  rm -rf "$stage"
  mkdir -p "$stage/whisper/bin"
  cp "$WORK_DIR/$1/bin/$2" "$stage/whisper/bin/"
  mkdir -p "$stage/whisper/fonts"
  cp "$FONT_DIR"/* "$stage/whisper/fonts/"
  write_notices "$stage/whisper"
  find "$stage" -exec touch -h -d "@$(git -C "$SRC" log -1 --format=%ct)" {} +
  rm -f "$3"
  if [[ "$3" == *.zip ]]; then
    (cd "$stage" && find whisper -type f | LC_ALL=C sort | zip -X -q "$3" -@)
  else
    tar --sort=name --owner=0 --group=0 --numeric-owner -C "$stage" -cf - whisper | gzip -n > "$3"
  fi
  echo "Wrote $3"
}

build_target linux-x86_64 -DCMAKE_EXE_LINKER_FLAGS="-static"
strip "$WORK_DIR/linux-x86_64/bin/whisper-cli"
if ldd "$WORK_DIR/linux-x86_64/bin/whisper-cli" >/dev/null 2>&1; then
  echo "Linux build is dynamically linked - expected a static binary" >&2
  exit 1
fi
"$WORK_DIR/linux-x86_64/bin/whisper-cli" --help 2>&1 | grep -q -- "--output-json-full" || {
  echo "Linux build's whisper-cli has no --output-json-full" >&2
  exit 1
}
package linux-x86_64 whisper-cli "$LINUX_ARCHIVE"

cat > "$WORK_DIR/mingw.cmake" <<'TOOLCHAIN'
set(CMAKE_SYSTEM_NAME Windows)
set(CMAKE_SYSTEM_PROCESSOR x86_64)
set(CMAKE_C_COMPILER x86_64-w64-mingw32-gcc)
set(CMAKE_CXX_COMPILER x86_64-w64-mingw32-g++)
set(CMAKE_RC_COMPILER x86_64-w64-mingw32-windres)
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
TOOLCHAIN
build_target windows-x86_64 -DCMAKE_TOOLCHAIN_FILE="$WORK_DIR/mingw.cmake" \
  -DCMAKE_EXE_LINKER_FLAGS="-static -static-libgcc -static-libstdc++"
x86_64-w64-mingw32-strip "$WORK_DIR/windows-x86_64/bin/whisper-cli.exe"
package windows-x86_64 whisper-cli.exe "$WINDOWS_ARCHIVE"

echo -e "\n=== Source archive ==="
rm -f "$SOURCE_ARCHIVE"
tar --sort=name --owner=0 --group=0 --numeric-owner --exclude=.git --exclude=whisper.cpp/models/*.bin \
  -C "$WORK_DIR/src" -cf - whisper.cpp | gzip -n > "$SOURCE_ARCHIVE"
echo "Wrote $SOURCE_ARCHIVE"

rm -rf "$WORK_DIR/linux-x86_64" "$WORK_DIR/windows-x86_64"
echo -e "\nDone: whisper.cpp $VERSION ($BUILD_REV) for Linux and Windows in $OUT_DIR"
