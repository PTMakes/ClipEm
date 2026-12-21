#!/usr/bin/env bash
# Builds and publishes a ClipEm release.
#
#   1. Preflight - tools, signing key, version checks, lint + tests (here,
#      then on the Windows test VM - see test-windows.sh). Nothing is
#      modified if any of these fail. Then the clip editor's screenshot (for
#      the website and Setup) is retaken if the editor changed since the last
#      one (screenshot_editor.py), and any uncommitted changes are
#      committed (you're asked for a message).
#   2. Build     - everything goes into Dev/dist; the only source-tree
#                  changes are App/Shared/VERSION + checksums.json (and new
#                  upstream pins), which belong in the release commit.
#   3. Sign      - install-manifest.json and clipem-latest.json get Ed25519
#                  signatures (see release/release_common.py).
#   4. Upload    - (asked first) every file (manifests last) becomes an asset of a draft
#                  GitHub Release v<version> of PTMakes/ClipEm. Needs the
#                  GitHub CLI, logged in (`gh auth login`).
#   5. Website   - the signed manifests are copied into
#                  Website/public - the legacy update feed for
#                  installs from before updates moved to GitHub (<= 1.3.5).
#   6. Commit    - "Update <version>", then (asked first) push main and
#                  publish the draft release, which tags the pushed commit.
#
# Usage: ./release.sh [--allow-dirty] [--no-upload] [--auto-upload] [--skip-windows-tests] [--dev] [patch|minor|major|X.Y.Z]
#   (bump defaults to "patch")
#   -h, --help     show this help and exit
#   --allow-dirty  build from uncommitted changes without committing them
#                  first (the build info records it)
#   --no-upload    stop after step 3 - for a dry run; nothing is published
#   --auto-upload  answer yes to the "Upload ... now?" question (the draft
#                  release, or the dev build's prerelease with --dev) so the run
#                  needs no terminal for it. The final "Push main and
#                  publish" question is still asked: that one goes live.
#   --skip-windows-tests  don't run the tests on the Windows VM - needed
#                  when it's off or nobody is logged in on it, which
#                  otherwise stops the release (test-windows.sh)
#   --dev          a test build of HEAD for the "Latest" update channel:
#                  version <next>-dev.<UTC timestamp>, published as its own
#                  prerelease v<version> (releases are immutable, so each
#                  dev build gets a new one; older dev prereleases beyond
#                  the newest 10 are deleted). Nothing is committed and the
#                  website isn't touched; installs on the "Releases"
#                  channel never see it.
set -euo pipefail

ALLOW_DIRTY=0
UPLOAD=1
AUTO_UPLOAD=0
DEV=0
WINDOWS_TESTS=1
BUMP="patch"
for arg in "$@"; do
  case "$arg" in
    -h|--help)
      # This file's header comment, up to the first line of code.
      sed -n '2,/^set -euo pipefail/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'
      exit 0 ;;
    --allow-dirty) ALLOW_DIRTY=1 ;;
    --no-upload) UPLOAD=0 ;;
    --auto-upload) AUTO_UPLOAD=1 ;;
    --dev) DEV=1 ;;
    --skip-windows-tests) WINDOWS_TESTS=0 ;;
    -*) echo "Unknown option: $arg" >&2; exit 1 ;;
    *) BUMP="$arg" ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
APP_DIR="$ROOT_DIR/App"
WEBSITE_DIR="$ROOT_DIR/Website"
WEBSITE_UPDATES="$WEBSITE_DIR/public/updates"
DIST_DIR="$SCRIPT_DIR/dist"

die() { echo "ERROR: $*" >&2; exit 1; }

# Step headers: "=== [3/12] Shared resources ===", and how long the previous
# step took. STEP_TOTAL is filled in once preflight knows which optional
# steps (pre-release commit, upload) will run.
STEP_NUM=0
STEP_TOTAL=""
STEP_STARTED=$SECONDS
RELEASE_STARTED=$SECONDS
fmt_duration() { printf '%dm%02ds' $(($1 / 60)) $(($1 % 60)); }
end_step() {
  (( STEP_NUM > 0 )) && echo "   (took $(fmt_duration $((SECONDS - STEP_STARTED))))"
  return 0
}
step() {
  end_step
  STEP_NUM=$((STEP_NUM + 1))
  STEP_STARTED=$SECONDS
  echo -e "\n=== [$STEP_NUM${STEP_TOTAL:+/$STEP_TOTAL}] $* ==="
}

# The last pytest percentage ("[ 42%]") in a log, or nothing.
test_percent() { grep -o '\[ *[0-9]*%\]' "$1" 2>/dev/null | tail -n 1 || true; }

# The Windows tests run in the background alongside the Linux ones (see
# start_windows_tests); WINDOWS_PID is theirs until they're waited for.
WINDOWS_LOG="$DIST_DIR/windows-tests.log"
WINDOWS_PID=""

# wait_with_progress <pid> <log> <what> - waits for a background command
# whose output goes to <log>, showing it's alive meanwhile: a live
# elapsed-time line (with pytest's percentage, and the Windows tests' while
# they run too) on a terminal, a line every 10s otherwise. Returns its status.
wait_with_progress() {
  local pid="$1" log="$2" what="$3" status=0 started=$SECONDS pct elapsed windows
  while kill -0 "$pid" 2>/dev/null; do
    elapsed=$((SECONDS - started))
    pct="$(test_percent "$log")"
    windows=""
    if [[ -n "$WINDOWS_PID" && "$pid" != "$WINDOWS_PID" ]] && kill -0 "$WINDOWS_PID" 2>/dev/null; then
      windows="  (Windows: $(test_percent "$WINDOWS_LOG" | grep . || echo "starting"))"
    fi
    if [[ -t 1 ]]; then
      printf '\r\033[K   %s... %s %s%s' "$what" "$(fmt_duration "$elapsed")" "$pct" "$windows"
    elif (( elapsed > 0 && elapsed % 10 == 0 )); then
      echo "   $what... $(fmt_duration "$elapsed") $pct$windows"
    fi
    sleep 1
  done
  wait "$pid" || status=$?
  [[ -t 1 ]] && printf '\r\033[K'
  return "$status"
}

# run_with_progress <log> <command...> - runs the command with its output in
# <log>, as wait_with_progress shows it. Returns its status.
run_with_progress() {
  local log="$1"
  shift
  "$@" > "$log" 2>&1 &
  wait_with_progress "$!" "$log" "running tests"
}

# Ends Windows tests still running when the release stops early (test-windows.sh
# then ends its task on the VM and starts ClipEm there again).
stop_windows_tests() {
  if [[ -n "$WINDOWS_PID" ]] && kill -0 "$WINDOWS_PID" 2>/dev/null; then
    echo " - Stopping the Windows tests..." >&2
    kill -TERM "$WINDOWS_PID" 2>/dev/null || true
    # And what it's waiting on (a $(...) subshell polling the VM), or its
    # trap would only run once that's done.
    pkill -TERM -P "$WINDOWS_PID" 2>/dev/null || true
    wait "$WINDOWS_PID" 2>/dev/null || true
  fi
  WINDOWS_PID=""
}
trap stop_windows_tests EXIT

# --- Versions --------------------------------------------------------------
# Upstream artifact versions: setup.py is the single source of truth for
# what Windows/macOS installs fetch (setup.py and this script both read it).
SETUP_PY="$APP_DIR/App/Shared/Installer/setup.py"
read_setup_constant() {
  local value
  value="$(grep -oP "(?<=^$1 = \")[^\"]+" "$SETUP_PY" || true)"
  [[ -n "$value" ]] || die "Could not read $1 from $SETUP_PY"
  echo "$value"
}
WINDOWS_OBS_VERSION="$(read_setup_constant WINDOWS_OBS_VERSION)"
WINDOWS_PYTHON_VERSION="$(read_setup_constant WINDOWS_PYTHON_VERSION)"
WINDOWS_PYTHON_PBS_TAG="$(read_setup_constant WINDOWS_PYTHON_PBS_TAG)"
MACOS_OBS_VERSION="$(read_setup_constant MACOS_OBS_VERSION)"
# Electron for the clip editor's window - Installer/editor_window.py is its source of truth.
ELECTRON_VERSION="$(grep -oP '(?<=^ELECTRON_VERSION = ")[^"]+' "$APP_DIR/App/Shared/Installer/editor_window.py" || true)"
[[ -n "$ELECTRON_VERSION" ]] || die "Could not read ELECTRON_VERSION from Installer/editor_window.py"
# pip wheel the Windows embeddable Python bootstraps itself with (pinned in
# the manifest with PyPI's own sha256). Must support WINDOWS_PYTHON_VERSION.
WINDOWS_PIP_VERSION="26.2.1"

# Linux OBS is our own build - read its version from the build itself
# (build-obs-from-source-for-linux.sh's OBS_REF), not Windows' pin.
LIBOBS_CMAKE_VERSION="$SCRIPT_DIR/obs-install/lib/cmake/libobs/libobsConfigVersion.cmake"
LINUX_OBS_VERSION="$(grep -oP '(?<=^set\(PACKAGE_VERSION ")[0-9.]+(?="\))' "$LIBOBS_CMAKE_VERSION" 2>/dev/null || true)"
[[ -n "$LINUX_OBS_VERSION" ]] || die "Could not read the Linux OBS version from $LIBOBS_CMAKE_VERSION - run Dev/build/build-obs-from-source-for-linux.sh first"

# The Linux portable Python (python-build-standalone, Xft-repacked by
# build/repack-linux-python-xft.sh). Bump both together when moving to a new PBS
# release; the repack script pins it from PBS's published SHA256SUMS. Kept
# the same as setup.py's WINDOWS_PYTHON_VERSION + WINDOWS_PYTHON_PBS_TAG
# (checked below) - both platforms run PBS's build.
LINUX_PYTHON_VERSION="3.12.16"
LINUX_PYTHON_PBS_TAG="20261026"

# --- 1. Preflight ----------------------------------------------------------
step "Preflight"
required_tools=(git jq zip tar gzip openssl curl python3 makensis x86_64-w64-mingw32-g++
  g++ pkg-config clang-cl lld-link llvm-dlltool llvm-readobj unzip cargo) # second line: build-obs-plugin.sh
for tool in "${required_tools[@]}"; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required (see README.md)"
done
python3 "$SCRIPT_DIR/release/release_common.py" check-key
[[ "$LINUX_PYTHON_VERSION+$LINUX_PYTHON_PBS_TAG" == "$WINDOWS_PYTHON_VERSION+$WINDOWS_PYTHON_PBS_TAG" ]] \
  || die "Linux Python $LINUX_PYTHON_VERSION+$LINUX_PYTHON_PBS_TAG and Windows Python $WINDOWS_PYTHON_VERSION+$WINDOWS_PYTHON_PBS_TAG should be the same build"
python3 -m pytest --version >/dev/null 2>&1 \
  || die "pytest is required: python3 -m pip install 'pytest==9.1.*' 'ruff==0.16.*' 'Pillow==13.0.0'"
if command -v ruff >/dev/null 2>&1; then RUFF=(ruff); else RUFF=(python3 -m ruff); fi
"${RUFF[@]}" --version >/dev/null 2>&1 || die "ruff is required: python3 -m pip install 'ruff==0.16.*'"

# Setup_Windows.bat (the from-checkout path) hardcodes the Windows
# Python's URL + sha256 - they must match setup.py and the pinned hash.
SETUP_BAT="$APP_DIR/App/Shared/Installer/Scripts/Setup_Windows.bat"
BAT_SHA256="$(grep -oP '(?<=^set "PYTHON_SHA256=)[0-9a-f]{64}' "$SETUP_BAT" || true)"
WINDOWS_PYTHON_ASSET="cpython-$WINDOWS_PYTHON_VERSION+$WINDOWS_PYTHON_PBS_TAG-x86_64-pc-windows-msvc-install_only.tar.gz"
PINNED_PY_SHA256="$(jq -r --arg url "https://github.com/astral-sh/python-build-standalone/releases/download/$WINDOWS_PYTHON_PBS_TAG/$WINDOWS_PYTHON_ASSET" '.[$url] // empty' "$SCRIPT_DIR/release/upstream-pins.json")"
grep -qF "/$WINDOWS_PYTHON_PBS_TAG/$WINDOWS_PYTHON_ASSET" "$SETUP_BAT" \
  || die "Setup_Windows.bat doesn't fetch $WINDOWS_PYTHON_ASSET (setup.py's WINDOWS_PYTHON_VERSION/_PBS_TAG)"
[[ -z "$PINNED_PY_SHA256" || "$BAT_SHA256" == "$PINNED_PY_SHA256" ]] \
  || die "Setup_Windows.bat's PYTHON_SHA256 ($BAT_SHA256) doesn't match upstream-pins.json ($PINNED_PY_SHA256)"

# obs-src is always "dirty" (the build script patches it in place).
is_dirty() { [[ -n "$(git -C "$ROOT_DIR" status --porcelain --ignore-submodules=dirty)" ]]; }
# commit_all <message> <pathspec...> - no-op when nothing is staged.
commit_all() {
  local msg="$1"; shift
  git -C "$ROOT_DIR" add -A -- "$@"
  if git -C "$ROOT_DIR" diff --cached --quiet; then
    echo " - nothing to commit"
  else
    git -C "$ROOT_DIR" commit -q -m "$msg"
    echo " - committed $(git -C "$ROOT_DIR" rev-parse --short HEAD) \"$msg\""
  fi
}

# Uncommitted changes get committed at the end of preflight (unless
# --allow-dirty). Ask for the message now so nothing fails after committing.
# A dev build must match a commit instead - it never commits anything.
PRE_COMMIT_MSG=""
if [[ "$ALLOW_DIRTY" == 0 ]] && is_dirty; then
  echo "Uncommitted changes:"
  git -C "$ROOT_DIR" status --short --ignore-submodules=dirty
  [[ "$DEV" == 0 ]] || die "Commit these first - a dev build is built from a commit (or pass --allow-dirty)"
  [[ -t 0 ]] || die "Uncommitted changes and no terminal to ask for a commit message - commit them first (or pass --allow-dirty)"
  read -rp "Commit message for these changes (empty to abort): " PRE_COMMIT_MSG
  [[ -n "$PRE_COMMIT_MSG" ]] || die "Aborted - nothing was modified"
fi

# Preflight, lint/tests, shared, Linux OBS, ffmpeg, Whisper, Python, manifest,
# Windows installer, portable bundle, signing - plus the optional ones
# (editor screenshot for a real release; upload; website + commit for a real release).
STEP_TOTAL=$((13 + WINDOWS_TESTS + (DEV == 0 ? 1 : 0) + (${#PRE_COMMIT_MSG} > 0 ? 1 : 0) + (UPLOAD == 1 ? (DEV == 1 ? 1 : 3) : 0)))

VERSION_MANIFEST="$WEBSITE_UPDATES/install-manifest.json"
[[ -f "$VERSION_MANIFEST" ]] || die "Current manifest not found: $VERSION_MANIFEST"
current_version="$(jq -r .version "$VERSION_MANIFEST")"
[[ "$current_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Current version in $VERSION_MANIFEST isn't X.Y.Z: '$current_version'"

if [[ "$BUMP" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  new_version="$BUMP"
else
  IFS='.' read -r major minor patch <<< "$current_version"
  case "$BUMP" in
    major) major=$((major + 1)); minor=0; patch=0 ;;
    minor) minor=$((minor + 1)); patch=0 ;;
    patch) patch=$((patch + 1)) ;;
    *) die "Unknown bump type: $BUMP (use patch|minor|major or an explicit X.Y.Z)" ;;
  esac
  new_version="$major.$minor.$patch"
fi
if [[ "$DEV" == 1 ]]; then
  new_version="$new_version-dev.$(date -u +%Y%m%d%H%M)"
fi
TAG="v$new_version"

# What's new is written by hand in release_notes.json: shown in the update
# prompts and the GitHub release. A dev build shows its coming version's.
RELEASE_HISTORY="$APP_DIR/App/Shared/release_notes.json"
python3 "$SCRIPT_DIR/release/release_common.py" check-release-notes "$new_version" "$RELEASE_HISTORY"

if [[ "$UPLOAD" == 1 ]]; then
  python3 "$SCRIPT_DIR/release/release_common.py" check-github
  if [[ "$DEV" == 0 ]] && python3 "$SCRIPT_DIR/release/release_common.py" release-exists "$new_version"; then
    die "Release $TAG already exists on GitHub (delete the draft there to redo it)"
  fi
fi

echo " - ClipEm version: $current_version -> $new_version"
echo " - Windows OBS $WINDOWS_OBS_VERSION, Windows Python $WINDOWS_PYTHON_VERSION (pip $WINDOWS_PIP_VERSION)"
echo " - macOS OBS $MACOS_OBS_VERSION, Linux OBS $LINUX_OBS_VERSION, Linux Python $LINUX_PYTHON_VERSION+$LINUX_PYTHON_PBS_TAG"
echo " - Release assets: $(python3 "$SCRIPT_DIR/release/release_common.py" asset-url "$new_version" "")"

step "Lint and tests"
mkdir -p "$DIST_DIR"
if [[ "$WINDOWS_TESTS" == 1 ]]; then
  # On the VM meanwhile: they take longer than everything here (waited for below).
  echo " - Windows tests started alongside (log: $WINDOWS_LOG)"
  "$SCRIPT_DIR/test-windows.sh" > "$WINDOWS_LOG" 2>&1 &
  WINDOWS_PID=$!
fi
# The OBS script tests check against obspython's real API as of our Linux
# OBS build - regenerate the snapshot whenever that build changes.
python3 "$SCRIPT_DIR/generate_obspython_api.py" --check \
  || die "Run Dev/generate_obspython_api.py and commit Dev/tests/obspython_api.json"
(cd "$APP_DIR" && "${RUFF[@]}" check .) || die "ruff found problems in App"
(cd "$SCRIPT_DIR" && "${RUFF[@]}" check .) || die "ruff found problems in Dev/"
if [[ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then
  echo "WARNING: no display - the GUI layout test will be skipped (run it under xvfb-run before releasing)." >&2
fi
TEST_LOG="$DIST_DIR/test_results.txt"
if ! (cd "$SCRIPT_DIR" && run_with_progress "$TEST_LOG" python3 -m pytest -q -rs tests); then
  cat "$TEST_LOG"
  die "Tests FAILED - see $TEST_LOG"
fi
tail -n 1 "$TEST_LOG"
grep '^SKIPPED' "$TEST_LOG" || true  # why any test was skipped

if [[ "$WINDOWS_TESTS" == 1 ]]; then
  step "Tests on Windows (started with the Linux ones)"
  windows_status=0
  wait_with_progress "$WINDOWS_PID" "$WINDOWS_LOG" "waiting for the Windows tests" || windows_status=$?
  WINDOWS_PID=""
  grep -vE '^ +Windows tests\.\.\.' "$WINDOWS_LOG" || true  # its summary, without the progress lines
  (( windows_status == 0 )) \
    || die "Windows tests FAILED - see $DIST_DIR/windows-tests and $WINDOWS_LOG (--skip-windows-tests skips them)"
fi

# A dev build leaves the source tree alone, so it keeps the last screenshot.
if [[ "$DEV" == 0 ]]; then
  step "Clip editor screenshot (retaken only if the editor changed)"
  python3 "$SCRIPT_DIR/screenshot_editor.py" --if-changed || die "Couldn't take the clip editor screenshot"
fi

if [[ -n "$PRE_COMMIT_MSG" ]]; then
  step "Committing pre-release changes"
  commit_all "$PRE_COMMIT_MSG" .
fi

# --- 2. Build --------------------------------------------------------------
# Dev builds share one folder, so they don't pile up.
if [[ "$DEV" == 1 ]]; then RELEASE_DIR="$DIST_DIR/dev"; else RELEASE_DIR="$DIST_DIR/$TAG"; fi
rm -rf "$RELEASE_DIR"
mkdir -p "$RELEASE_DIR"

# Deterministic archives: fixed mtimes (HEAD's commit time), sorted
# entries, no owner/extra attributes.
SOURCE_DATE_EPOCH="$(git -C "$ROOT_DIR" log -1 --format=%ct)"
export SOURCE_DATE_EPOCH

step "Shared resources"
# The Windows app-capture helper ships inside them (see build/build-app-capture.sh).
"$SCRIPT_DIR/build/build-app-capture.sh"
# Shared/Tools is git-ignored, so the git-listed staging below skips it: it is added explicitly.
APP_CAPTURE_EXE="$APP_DIR/App/Shared/Tools/clipem-app-capture.exe"
[[ -s "$APP_CAPTURE_EXE" ]] || die "Shared/Tools/clipem-app-capture.exe is missing - refusing to release without the Windows app-capture helper."
# The input overlay's Linux key helper (build/build-input-helper.sh - reproducible, so its hash can be checked).
"$SCRIPT_DIR/build/build-input-helper.sh"
[[ -s "$APP_DIR/App/Shared/Tools/clipem-keys" ]] || die "Shared/Tools/clipem-keys is missing - refusing to release without the Linux key helper."
# ClipEm's OBS plugin too (see build/build-obs-plugin.sh; Linux builds against Dev/obs-install).
"$SCRIPT_DIR/build/build-obs-plugin.sh"
OBS_PLUGIN_FILES=(Shared/OBS-Plugin/linux/clipem-obs.so Shared/OBS-Plugin/windows/clipem-obs.dll)
for f in "${OBS_PLUGIN_FILES[@]}"; do
  [[ -s "$APP_DIR/App/$f" ]] || die "$f is missing - refusing to release without ClipEm's OBS plugin."
done
# A dev build doesn't change the source tree: VERSION and checksums.json
# are put back once the shared zip is built.
DEV_RESTORE_DIR="$RELEASE_DIR/restore"
if [[ "$DEV" == 1 ]]; then
  mkdir -p "$DEV_RESTORE_DIR"
  cp "$APP_DIR/App/Shared/VERSION" "$APP_DIR/App/Shared/checksums.json" "$DEV_RESTORE_DIR/"
fi
# Shipped inside App/Shared so the installed copy knows its own version.
echo "$new_version" > "$APP_DIR/App/Shared/VERSION"
# Checksums must be written before zipping, or the zip ships stale ones.
python3 "$SCRIPT_DIR/release/generate_checksums.py" "$APP_DIR/App/Shared"

STAGE_DIR="$RELEASE_DIR/stage"
mkdir -p "$STAGE_DIR"
git -C "$APP_DIR" ls-files -z --cached --others --exclude-standard -- App/Shared \
  | (cd "$APP_DIR/App" && sed -z 's#^App/##' | xargs -0 cp --parents -t "$STAGE_DIR")
(cd "$APP_DIR/App" && cp --parents Shared/Tools/clipem-app-capture.exe Shared/Tools/clipem-keys "${OBS_PLUGIN_FILES[@]}" \
  "$STAGE_DIR")
# checksums.json as a signed release asset too: Settings > Input Overlay > i checks the installed
# files against the release of the installed version (tray-widget/input_privacy.py).
cp "$APP_DIR/App/Shared/checksums.json" "$RELEASE_DIR/checksums.json"
SHARED_ZIP="$RELEASE_DIR/clipem-shared-$new_version.zip"
python3 "$SCRIPT_DIR/release/release_common.py" zip-dir "$STAGE_DIR" Shared "$SHARED_ZIP"
rm -rf "$STAGE_DIR"
if [[ "$DEV" == 1 ]]; then
  cp "$DEV_RESTORE_DIR/VERSION" "$DEV_RESTORE_DIR/checksums.json" "$APP_DIR/App/Shared/"
  rm -rf "$DEV_RESTORE_DIR"
fi
echo "Wrote $SHARED_ZIP"

step "Linux OBS (built from source)"
LINUX_OBS_TAR="$RELEASE_DIR/linux-obs-install-$LINUX_OBS_VERSION.tar.gz"
# A fixed mtime, not the commit's: installs tell OBS builds apart by this
# archive's sha256 (components.check), so it must only change with Dev/obs-install.
tar --sort=name --mtime="@0" --owner=0 --group=0 --numeric-owner \
  -C "$SCRIPT_DIR" -cf - obs-install \
  | python3 "$SCRIPT_DIR/release/release_common.py" pipe --label "Compressing Linux OBS" \
      --total "$(du -sb "$SCRIPT_DIR/obs-install" | cut -f1)" \
  | gzip -n > "$LINUX_OBS_TAR"
echo "Wrote $LINUX_OBS_TAR"

step "ffmpeg for clip re-export (see build/build-ffmpeg.sh; reused once built)"
"$SCRIPT_DIR/build/build-ffmpeg.sh"
FFMPEG_VERSION="$(grep -oP '(?<=^FFMPEG_TAG="n)[^"]+' "$SCRIPT_DIR/build/build-ffmpeg.sh")"
FFMPEG_VERSION="$FFMPEG_VERSION-$(grep -oP '(?<=^BUILD_REV=")[^"]+' "$SCRIPT_DIR/build/build-ffmpeg.sh")"
for f in linux-x86_64.tar.gz windows-x86_64.zip source.tar.gz; do
  cp "$DIST_DIR/ffmpeg/ffmpeg-$FFMPEG_VERSION-$f" "$RELEASE_DIR/"
done
LINUX_FFMPEG="$RELEASE_DIR/ffmpeg-$FFMPEG_VERSION-linux-x86_64.tar.gz"
WINDOWS_FFMPEG="$RELEASE_DIR/ffmpeg-$FFMPEG_VERSION-windows-x86_64.zip"
FFMPEG_SOURCE="$RELEASE_DIR/ffmpeg-$FFMPEG_VERSION-source.tar.gz"

step "Whisper for local captions"
"$SCRIPT_DIR/build/build-whisper.sh"
mapfile -t whisper_assets < <("$SCRIPT_DIR/build/build-whisper.sh" --list-assets)
WHISPER_FILES=()
for asset in "${whisper_assets[@]}"; do
  cp "$asset" "$RELEASE_DIR/"
  WHISPER_FILES+=("$RELEASE_DIR/${asset##*/}")
done

step "Xft-enabled portable Linux Python (see build/repack-linux-python-xft.sh)"
"$SCRIPT_DIR/build/repack-linux-python-xft.sh" "$LINUX_PYTHON_VERSION" "$LINUX_PYTHON_PBS_TAG"
LINUX_PYTHON_XFT_NAME="cpython-${LINUX_PYTHON_VERSION}+${LINUX_PYTHON_PBS_TAG}-x86_64-unknown-linux-gnu-install_only-xft.tar.gz"
cp "$DIST_DIR/$LINUX_PYTHON_XFT_NAME" "$RELEASE_DIR/"
LINUX_PYTHON_XFT_TAR="$RELEASE_DIR/$LINUX_PYTHON_XFT_NAME"

step "Install manifest"
python3 "$SCRIPT_DIR/release/generate_install_manifest.py" \
  --version "$new_version" \
  --out "$RELEASE_DIR/install-manifest.json" \
  --shared-zip "$SHARED_ZIP" \
  --linux-obs-tar "$LINUX_OBS_TAR" \
  --linux-python-tar "$LINUX_PYTHON_XFT_TAR" \
  --linux-ffmpeg "$LINUX_FFMPEG" \
  --windows-ffmpeg "$WINDOWS_FFMPEG" \
  --ffmpeg-source "$FFMPEG_SOURCE" \
  --linux-whisper "${WHISPER_FILES[0]}" --windows-whisper "${WHISPER_FILES[1]}" \
  --whisper-source "${WHISPER_FILES[2]}" --whisper-models "${WHISPER_FILES[@]:3}" \
  --windows-obs-version "$WINDOWS_OBS_VERSION" \
  --windows-python-version "$WINDOWS_PYTHON_VERSION" \
  --windows-python-pbs-tag "$WINDOWS_PYTHON_PBS_TAG" \
  --windows-pip-version "$WINDOWS_PIP_VERSION" \
  --macos-obs-version "$MACOS_OBS_VERSION" \
  --electron-version "$ELECTRON_VERSION" \
  --release-history "$RELEASE_HISTORY"

# Legacy update feed, only read by pre-1.0.22 installs.
python3 "$SCRIPT_DIR/release/generate_checksums.py" "$APP_DIR/App/Shared" --skip-checksums \
  --zip "$SHARED_ZIP" --version "$new_version" \
  --url "$(python3 "$SCRIPT_DIR/release/release_common.py" asset-url "$new_version" "$(basename "$SHARED_ZIP")")" \
  --manifest-out "$RELEASE_DIR/clipem-latest.json"

step "Windows installer"
# Built after the manifest step so the Windows Python it bundles a pin
# for is guaranteed to be in upstream-pins.json.
"$SCRIPT_DIR/installer/windows/build.sh" "$new_version"
cp "$SCRIPT_DIR/installer/windows/dist/ClipEmSetupWindows.exe" "$RELEASE_DIR/"

step "Offline packages for the tray widget and mic filter (wheelhouses)"
TRAY_REQUIREMENTS="$APP_DIR/App/Shared/tray-widget/requirements.txt"
MIC_FILTER_REQUIREMENTS="$APP_DIR/App/Shared/Installer/mic-filter/requirements.txt"
WINDOWS_WHEELHOUSE="$RELEASE_DIR/wheelhouse-windows"
LINUX_WHEELHOUSE="$RELEASE_DIR/wheelhouse-linux"
python3 "$SCRIPT_DIR/release/release_common.py" wheelhouse --system Windows --python-version "$WINDOWS_PYTHON_VERSION" \
  --dest "$WINDOWS_WHEELHOUSE" "$TRAY_REQUIREMENTS" "$MIC_FILTER_REQUIREMENTS"
# Linux records mic levels with parecord - no mic filter packages there.
python3 "$SCRIPT_DIR/release/release_common.py" wheelhouse --system Linux --python-version "$LINUX_PYTHON_VERSION" \
  --dest "$LINUX_WHEELHOUSE" "$TRAY_REQUIREMENTS"

step "Portable Linux bundle (offline alternative to ClipEmSetupLinux.sh)"
PORTABLE_ZIP="$RELEASE_DIR/clipem-linux-portable-$new_version.zip"
# Also leaves the unpacked bundle at Dev/test/ClipEm.
python3 "$SCRIPT_DIR/release/release_common.py" portable-bundle \
  --shared-zip "$SHARED_ZIP" --obs-install "$SCRIPT_DIR/obs-install" \
  --python-tar "$LINUX_PYTHON_XFT_TAR" --ffmpeg-tar "$LINUX_FFMPEG" \
  --setup-script "$APP_DIR/App/Shared/Installer/Scripts/ClipEmSetupLinux.sh" \
  --wheelhouse "$LINUX_WHEELHOUSE" \
  --stage-dir "$SCRIPT_DIR/test" --out "$PORTABLE_ZIP" >/dev/null
echo "Wrote $PORTABLE_ZIP"

step "Portable Windows bundle (offline alternative to ClipEmSetupWindows.exe)"
WINDOWS_PORTABLE_ZIP="$RELEASE_DIR/clipem-windows-portable-$new_version.zip"
WINDOWS_INSTALLER_BUILD="$SCRIPT_DIR/installer/windows/build"
python3 "$SCRIPT_DIR/release/release_common.py" windows-offline-bundle \
  --manifest "$RELEASE_DIR/install-manifest.json" --shared-zip "$SHARED_ZIP" --ffmpeg-zip "$WINDOWS_FFMPEG" \
  --vcruntime-zip "$WINDOWS_INSTALLER_BUILD/vcruntime.zip" \
  --setup-script "$APP_DIR/App/Shared/Installer/Scripts/Setup_Windows.bat" \
  --wheelhouse "$WINDOWS_WHEELHOUSE" --stage-dir "$RELEASE_DIR/stage-windows" --out "$WINDOWS_PORTABLE_ZIP"
rm -rf "$RELEASE_DIR/stage-windows"

# Listed in the manifest for clipem.app's download links (before signing).
python3 "$SCRIPT_DIR/release/release_common.py" add-offline --manifest "$RELEASE_DIR/install-manifest.json" \
  --version "$new_version" --windows "$WINDOWS_PORTABLE_ZIP" --linux "$PORTABLE_ZIP"

# Which exact sources this release was built from.
BUILD_COMMIT="$(git -C "$ROOT_DIR" rev-parse HEAD)"
jq -n \
  --arg version "$new_version" \
  --arg built "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --arg commit "$BUILD_COMMIT" --argjson dirty "$(is_dirty && echo true || echo false)" \
  --arg obs "$(git -C "$SCRIPT_DIR/obs-src" rev-parse HEAD)" \
  '{version: $version, built_at: $built, commit: $commit, obs_src: $obs, uncommitted_changes: $dirty}' \
  > "$RELEASE_DIR/build-info.json"

# --- 3. Sign ---------------------------------------------------------------
step "Signing manifests"
python3 "$SCRIPT_DIR/release/release_common.py" sign "$RELEASE_DIR/install-manifest.json" "$RELEASE_DIR/clipem-latest.json" \
  "$RELEASE_DIR/checksums.json"
python3 "$APP_DIR/App/Shared/Installer/ed25519_verify.py" "$APP_DIR/App/Shared/Installer/signing_public_key.txt" \
  "$RELEASE_DIR/checksums.json" "$RELEASE_DIR/checksums.json.sig"
python3 "$APP_DIR/App/Shared/Installer/ed25519_verify.py" "$APP_DIR/App/Shared/Installer/signing_public_key.txt" \
  "$RELEASE_DIR/install-manifest.json" "$RELEASE_DIR/install-manifest.json.sig"

if [[ "$UPLOAD" == 0 ]]; then
  end_step
  echo -e "\n--no-upload: stopping before anything is published. Release files: $RELEASE_DIR"
  echo "Total: $(fmt_duration $((SECONDS - RELEASE_STARTED)))"
  exit 0
fi

# --- 4. Upload -------------------------------------------------------------
RELEASE_FILES=(
  "$SHARED_ZIP" "$LINUX_OBS_TAR" "$LINUX_PYTHON_XFT_TAR"
  "$LINUX_FFMPEG" "$WINDOWS_FFMPEG" "$FFMPEG_SOURCE"
  "${WHISPER_FILES[@]}"
  "$RELEASE_DIR/ClipEmSetupWindows.exe" "$APP_DIR/App/Shared/Installer/Scripts/ClipEmSetupLinux.sh"
  "$PORTABLE_ZIP" "$WINDOWS_PORTABLE_ZIP" "$RELEASE_DIR/build-info.json"
  "$RELEASE_DIR/install-manifest.json" "$RELEASE_DIR/install-manifest.json.sig"
  "$RELEASE_DIR/clipem-latest.json" "$RELEASE_DIR/clipem-latest.json.sig"
  "$RELEASE_DIR/checksums.json" "$RELEASE_DIR/checksums.json.sig"
)
# Nothing has left this machine yet - ask before anything does.
if [[ "$DEV" == 1 ]]; then upload_target="a new GitHub prerelease $TAG"; else upload_target="a draft GitHub release $TAG"; fi
if [[ "$AUTO_UPLOAD" == 1 ]]; then
  answer=y
  echo "--auto-upload: uploading $new_version to $upload_target without asking."
else
  [[ -t 0 ]] || die "No terminal to confirm the upload - nothing was published (or pass --auto-upload). Release files: $RELEASE_DIR"
  read -rp "Upload $new_version to $upload_target now? [y/N] " answer
fi
if [[ ! "$answer" =~ ^[Yy] ]]; then
  end_step
  echo -e "\nUpload cancelled - nothing was published. Release files: $RELEASE_DIR"
  echo "Total: $(fmt_duration $((SECONDS - RELEASE_STARTED)))"
  exit 0
fi
if [[ "$DEV" == 1 ]]; then
  step "Publishing dev build $new_version as prerelease $TAG"
  python3 "$SCRIPT_DIR/release/release_common.py" upload --commit "$BUILD_COMMIT" "$new_version" "${RELEASE_FILES[@]}"
  end_step
  echo
  echo "Done. Dev build $new_version is live in $(fmt_duration $((SECONDS - RELEASE_STARTED)))."
  echo "Installs with Settings > Update channel set to \"Latest\" get it at their next update check."
  exit 0
fi

step "Uploading release assets to a draft GitHub release $TAG"
python3 "$SCRIPT_DIR/release/release_common.py" upload --commit "$BUILD_COMMIT" --release-history "$RELEASE_HISTORY" \
  "$new_version" "${RELEASE_FILES[@]}"

# --- 5. Legacy update feed on the website ----------------------------------
step "Publishing manifests to the website (feed for installs up to 1.3.5)"
cp "$RELEASE_DIR/install-manifest.json" "$RELEASE_DIR/install-manifest.json.sig" \
  "$RELEASE_DIR/clipem-latest.json" "$RELEASE_DIR/clipem-latest.json.sig" "$WEBSITE_UPDATES/"

# --- 6. Commit, push and publish -------------------------------------------
step "Committing release $new_version"
# VERSION + checksums.json, the website's manifests, new upstream pins and a
# retaken editor screenshot (with the hash of what it shows).
commit_all "Update $new_version" App/App/Shared Website/public Dev/release/upstream-pins.json \
  Dev/assets/editor-screenshot.sha256

end_step
echo
echo "Built and uploaded $new_version in $(fmt_duration $((SECONDS - RELEASE_STARTED)))."
RELEASE_COMMIT="$(git -C "$ROOT_DIR" rev-parse HEAD)"
PUBLISH_CMDS="git -C \"$ROOT_DIR\" push origin $RELEASE_COMMIT:main && python3 \"$SCRIPT_DIR/release/release_common.py\" publish --commit $RELEASE_COMMIT $new_version"
answer=""
if [[ -t 0 ]]; then
  read -rp "Push main and publish GitHub release $TAG now? This makes it live for every install. [y/N] " answer
fi
if [[ "$answer" =~ ^[Yy] ]]; then
  git -C "$ROOT_DIR" push origin "$RELEASE_COMMIT:main"
  python3 "$SCRIPT_DIR/release/release_common.py" publish --commit "$RELEASE_COMMIT" "$new_version"
  echo "Released. Deploy Website too, so installs up to 1.3.5 see it."
else
  echo "Not published yet - the release is a draft. When ready:"
  echo "  $PUBLISH_CMDS"
  echo "then deploy Website, so installs up to 1.3.5 see it."
fi
