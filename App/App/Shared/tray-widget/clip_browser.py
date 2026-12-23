"""ClipEm's clip editor: every clip in the clips folder, newest first, in a
sidebar that can be hidden - hover one to play it with sound, move across
it to scrub - and the selected clip in the main pane, with trim handles, a
cut tool, per-track audio editing and full-quality/Discord exports (the
media work is clip_edit.py's). A button also opens the clip in the user's
own editor, if one is set (see Installer/editor_install.py).

Launched as a separate process from the tray's "Open Clip Editor" menu item,
like the settings dialog. The page itself (clip_browser/) is served from a
local HTTP server on 127.0.0.1, every URL carrying a random token, and shown
in ClipEm's own window - nothing the user has installed is needed: ClipEm's
pinned Electron (Installer/editor_window.py, installed by Setup or on first
open) runs the small app in editor-window/, which shows this page with
ClipEm's name and icon and plays clips' H.264/AAC itself. The window closing
ends this process.

The window opens at a fixed launch page (LAUNCH_PATH, the token after its
"#", which never reaches the server) that hands over to the token URL. On
Linux the window's app id is "clipem-editor" (editor-window/package.json),
and ensure_app_desktop_entry() writes the matching desktop entry, so the
taskbar shows ClipEm's icon.

Quitting the tray widget closes the editor too, however it was opened
(the tray menu or the Start menu entry): it POSTs api/quit to the URL in
URL_PATH, which cancels any export and closes the window (see quit_editor()).
SIGTERM does the same.
"""

import atexit
import contextlib
import glob
import hashlib
import json
import logging
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USAGE = """
Usage: clip_browser.py

Opens ClipEm's clip editor (the tray menu's "Open Clip Editor"). If it's
already open, brings its window to the front instead.

  -h, --help  Show this help and exit.

The tray icon passes --parent-pid <pid> itself, so the editor closes with it.
"""
if __name__ == "__main__" and {"-h", "--help"} & set(sys.argv[1:]):
    print(USAGE.strip())
    sys.exit(0)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SHARED_DIR = os.path.dirname(SCRIPT_DIR)
INSTALLER_DIR = os.path.join(SHARED_DIR, "Installer")
# Both folders explicitly: Windows' embeddable Python (its ._pth file) doesn't
# put the script's own folder on sys.path, so clip_edit wouldn't be found.
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(1, INSTALLER_DIR)
sys.path.insert(2, os.path.join(SHARED_DIR, "Scripts"))
import captions  # noqa: E402
import clip_edit  # noqa: E402
import clip_move  # noqa: E402 - Installer/clip_move.py
import clip_naming  # noqa: E402 - Scripts/clip_naming.py
import clip_tags  # noqa: E402
import editor_install  # noqa: E402
import editor_window  # noqa: E402
import encoders  # noqa: E402
import file_manager  # noqa: E402 - Installer/file_manager.py
import input_capture  # noqa: E402
import input_overlays  # noqa: E402
import key_overlay  # noqa: E402
import obs_apply  # noqa: E402 - Installer/obs_apply.py
import obs_config  # noqa: E402
import obs_install  # noqa: E402
import ui_colors  # noqa: E402
import updater  # noqa: E402 - Installer/updater.py
from autostart import applications_dir, editor_desktop_entry, write_window_desktop_entry  # noqa: E402
from clip_groups import COPY_KEYS, VIDEO_EXTENSIONS, list_clips  # noqa: E402
from clipem_common import (  # noqa: E402
    APP_DIR,
    LOG_DIR,
    SETTINGS_REQUEST_PATH,
    TRAY_LOCK_PATH,
    acquire_instance_lock,
    exit_with_parent,
    is_tray_widget_process,
    load_json,
    load_run_config,
    pid_alive,
    release_instance_lock,
    setup_logging,
    write_json_atomic,
    write_text_atomic,
)

# Pillow (the overlay's and captions' frames), when this wasn't started by the
# tray widget, which has it on its path: opened from the menu, say.
for _platform_dir in ("Linux", "macOS"):
    _tray_deps = os.path.join(APP_DIR, _platform_dir, "tray-deps")
    if os.path.isdir(_tray_deps) and _tray_deps not in sys.path:
        sys.path.append(_tray_deps)

log = logging.getLogger("clip_browser")

UI_DIR = os.path.join(SCRIPT_DIR, "clip_browser")
UI_FILES = {"": "index.html", "index.html": "index.html", "browser.js": "browser.js", "editor.js": "editor.js",
            "workspace.js": "workspace.js", "shortcuts.js": "shortcuts.js",
            "project.js": "project.js", "persistence.js": "persistence.js", "layers.js": "layers.js",
            "inputs.js": "inputs.js", "captions.js": "captions.js", "view.js": "view.js", "app.css": "app.css"}
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".mp4": "video/mp4", ".mkv": "video/x-matroska", ".mov": "video/quicktime", ".flv": "video/x-flv", ".ts": "video/mp2t",
    ".jpg": "image/jpeg", ".m4a": "audio/mp4", ".png": "image/png", ".ico": "image/x-icon",
    ".jpeg": "image/jpeg", ".webp": "image/webp", ".bmp": "image/bmp", ".gif": "image/gif", ".webm": "video/webm",
    ".aac": "audio/aac", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg",
    ".opus": "audio/ogg", ".ttf": "font/ttf",
}
CACHE_DIR = os.path.join(APP_DIR, "cache")
THUMB_DIR = os.path.join(CACHE_DIR, "thumbs")
EDITS_DIR = os.path.join(CACHE_DIR, "edits")
# Files imported into the editor: <sha256>.<ext>, and <that>.json saying what
# it is (clip_edit.probe_asset) - projects keep working if the original moves.
ASSETS_DIR = os.path.join(CACHE_DIR, "assets")
ASSET_ID_RE = re.compile(r"^[0-9a-f]{32}\.[a-z0-9]{2,5}$")
# An import no saved edit uses goes after this long (prune_assets), unless
# Settings says otherwise.
ASSET_KEEP_DAYS = 30
EDITOR_SETTINGS_TAB = "Clip Editor"
OVERLAY_SETTINGS_TAB = "Input Overlay"  # the page's Overlay Editor...
OPEN_IN = ("last", "trim", "full")
TRACK_AUDIO_DIR = os.path.join(CACHE_DIR, "track-audio")
PEAKS_DIR = os.path.join(CACHE_DIR, "peaks")
PASSLOG_PATH = os.path.join(CACHE_DIR, "x264-pass")
CAPTIONS_WORK_DIR = os.path.join(CACHE_DIR, "captions-work")  # each track's audio, while whisper reads it
# Each clip's newest export, for the clip list's "Last exported" link:
# {clip path: {"file": export path, "time": epoch seconds}}. Kept while the
# clip is there, even after its export is deleted - the clip's still been
# exported (the list's "Exported" filter).
EXPORTS_PATH = os.path.join(CACHE_DIR, "exports.json")
# The clips' tags (clip_tags.py), by path like exports.json.
TAGS_PATH = os.path.join(CACHE_DIR, "tags.json")
LOCK_PATH = os.path.join(SCRIPT_DIR, ".clip_browser.lock")
LAUNCH_PATH = "clipem-editor"
# Public (no token): the launch page and the logo it and the editor use.
LAUNCH_FILES = {"icon.png": os.path.join(SCRIPT_DIR, "ClipEmEditor.png"),
                "icon.ico": os.path.join(SCRIPT_DIR, "ClipEmEditor.ico")}
LAUNCH_PAGE = b"""<!doctype html>
<meta charset="utf-8">
<title>ClipEm Editor</title>
<link rel="icon" href="icon.png">
<script>
  const token = location.hash.slice(1);
  if (/^[A-Za-z0-9_-]+$/.test(token)) location.replace("/" + token + "/");
</script>
"""
# The running instance's URL, for a second "Open Clip Editor" to reopen.
URL_PATH = os.path.join(SCRIPT_DIR, ".clip_browser.url")
# A clip to open (the clip-saved window's Edit Now, through the tray): the
# page's next clip list (api/clips) opens it - in a running editor or one
# just starting. Only for a moment: an old one isn't acted on.
OPEN_REQUEST_PATH = os.path.join(SCRIPT_DIR, ".clip_browser.open")
OPEN_REQUEST_SECONDS = 60

THUMB_WIDTH = 320
MAX_THUMBNAIL_JOBS = 2
# A thumbnail ffmpeg still hasn't made by then is given up on (until the
# editor opens again): a clip on a cloud drive (pCloud...) is downloaded as
# it's read, and a huge one could hold a job for many minutes.
THUMB_TIMEOUT = 20
# Thumbnails are background work: none starts while the user's own requests
# run (Thumbnailer.foreground) nor for this long after.
FOREGROUND_QUIET = 1.0
# The page's thumbnail requests answered "busy, ask again" (503): no
# thumbnail job free, or the user's requests come first.
BUSY = "busy"
MEDIA_QUIET = 3.0  # how long a clip being opened keeps thumbnails waiting
CHUNK_BYTES = 1024 * 1024

_SYSTEM = platform.system()


# ---------------------------------------------------------------------------
# Clips
# ---------------------------------------------------------------------------

def resolve_clip(folder, name):
    """The full path of the file `name` in folder, or None if it isn't a
    plain file name of a file inside it (no paths, no symlinks out)."""
    if not name or name != os.path.basename(name) or "/" in name or "\\" in name or name.startswith("."):
        return None
    root = os.path.realpath(folder)
    path = os.path.realpath(os.path.join(root, name))
    if os.path.dirname(path) != root or not os.path.isfile(path):
        return None
    return path


def resolve_video(folder, name):
    """resolve_clip(), for videos only: the page can be shown any folder, and
    mustn't read or open what else is in there."""
    path = resolve_clip(folder, name)
    return path if path and os.path.splitext(path)[1].lower() in VIDEO_EXTENSIONS else None


def clip_deleted(path):
    """Whether a clip that was at path has been deleted. Not when its folder is
    gone or empty: that's also how a drive that isn't connected looks."""
    if os.path.isfile(path):
        return False
    try:
        with os.scandir(os.path.dirname(path)) as entries:
            return any(True for _ in entries)
    except OSError:
        return False


class RangeNotSatisfiable(Exception):
    pass


def parse_range(header, size):
    """(start, end) inclusive for an HTTP Range header, or None to send the
    whole file. Only the first range of a multi-range request is honoured."""
    if not header:
        return None
    match = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*(?:,.*)?", header)
    if not match or (not match.group(1) and not match.group(2)):
        return None
    first, last = match.groups()
    if not first:  # suffix: the last N bytes
        length = int(last)
        if length == 0:
            raise RangeNotSatisfiable()
        return max(0, size - length), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        raise RangeNotSatisfiable()
    return start, end


# ---------------------------------------------------------------------------
# Thumbnails (and durations, which ffmpeg prints while making them)
# ---------------------------------------------------------------------------

def find_ffmpeg():
    exe = "ffmpeg.exe" if _SYSTEM == "Windows" else "ffmpeg"
    platform_dir = {"Windows": "Windows", "Linux": "Linux"}.get(_SYSTEM)
    if platform_dir:
        bundled = os.path.join(APP_DIR, platform_dir, "ffmpeg", "bin", exe)
        if os.path.isfile(bundled):
            return bundled
    return shutil.which("ffmpeg")


def thumb_key(path, mtime):
    return clip_move.edit_key(path, mtime)


def parse_duration(ffmpeg_stderr):
    match = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", ffmpeg_stderr or "")
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


class Thumbnailer:
    """Makes each clip's thumbnail once (cached under THUMB_DIR by path and
    mtime) with ffmpeg, at most MAX_THUMBNAIL_JOBS at a time - and never
    waits for one: a request that would is told BUSY, so the page's few
    connections to the server aren't held by thumbnails while the user
    waits for what they asked for."""

    def __init__(self, ffmpeg=None, cache_dir=THUMB_DIR, run=subprocess.run, clock=time.monotonic):
        self._ffmpeg = ffmpeg if ffmpeg is not None else find_ffmpeg()
        self._cache_dir = cache_dir
        self._run = run
        self._clock = clock
        self._lock = threading.Lock()
        self._making = set()  # the keys of the thumbnails being made
        self._failed = set()  # and of those ffmpeg couldn't make: not tried again
        self._foreground = 0
        self._quiet_until = 0.0

    @contextlib.contextmanager
    def foreground(self, quiet=FOREGROUND_QUIET):
        """While the user's own request runs, and for quiet seconds after,
        no thumbnail starts."""
        with self._lock:
            self._foreground += 1
        try:
            yield
        finally:
            with self._lock:
                self._foreground -= 1
            self.hold_off(quiet)

    def hold_off(self, seconds):
        """No thumbnail starts for that long."""
        with self._lock:
            self._quiet_until = max(self._quiet_until, self._clock() + seconds)

    def paths(self, clip_path):
        key = thumb_key(clip_path, os.path.getmtime(clip_path))
        return os.path.join(self._cache_dir, key + ".jpg"), os.path.join(self._cache_dir, key + ".json")

    def info(self, clip_path):
        """{"duration": seconds or None} once the thumbnail exists, else {}."""
        _jpg, meta = self.paths(clip_path)
        try:
            with open(meta, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _used(self, jpg, meta):
        """Whether the thumbnail (both its files) is there, marking it used
        now (prune() goes by that) - under prune()'s lock, so it can't be
        deleted between the two."""
        with clip_edit._cache_lock(jpg):
            try:
                os.utime(jpg)
                os.utime(meta)
            except OSError:  # not made yet, or half pruned: made (again)
                return False
        return True

    def thumbnail(self, clip_path):
        """The thumbnail's path, making it if needed; None if ffmpeg can't;
        BUSY if it can't start now (every job taken, this one already being
        made, or the user's requests first): ask again later."""
        jpg, meta = self.paths(clip_path)
        if self._used(jpg, meta):
            return jpg
        if not self._ffmpeg:
            return None
        key = os.path.basename(jpg)
        with self._lock:
            if key in self._failed:
                return None
            if key in self._making or len(self._making) >= MAX_THUMBNAIL_JOBS \
                    or self._foreground > 0 or self._clock() < self._quiet_until:
                return BUSY
            self._making.add(key)
        made = None
        try:
            made = self._make(clip_path, jpg, meta)
        finally:
            with self._lock:
                self._making.discard(key)
                if not made:
                    self._failed.add(key)
        return made

    def _make(self, clip_path, jpg, meta):
        if self._used(jpg, meta):
            return jpg
        os.makedirs(self._cache_dir, exist_ok=True)
        partial = jpg + ".partial.jpg"
        duration = None
        try:
            for seek in ("1", "0"):  # a clip under a second long has no frame at 1s
                result = self._run(
                    [self._ffmpeg, "-hide_banner", "-nostdin", "-y", "-ss", seek, "-i", clip_path,
                     "-frames:v", "1", "-vf", f"scale={THUMB_WIDTH}:-2", partial],
                    capture_output=True, text=True, errors="replace", timeout=THUMB_TIMEOUT,
                    **_no_window_kwargs(),
                )
                duration = duration or parse_duration(result.stderr)
                if result.returncode == 0 and os.path.isfile(partial) and os.path.getsize(partial):
                    os.replace(partial, jpg)
                    write_text_atomic(meta, json.dumps({"duration": duration}))
                    return jpg
            reason = result.stderr.strip()[-300:]
        except subprocess.TimeoutExpired:  # ffmpeg is stopped
            reason = f"ffmpeg took over {THUMB_TIMEOUT} s"
        finally:
            if os.path.exists(partial):
                try:
                    os.remove(partial)
                except OSError:
                    pass
        log.info(f"No thumbnail for {clip_path}: {reason}")
        return None


    def prune(self, folder=None, now=None):
        """Deletes the thumbnails not used lately (clip_edit.prune_cache) -
        never those of the clips in folder (the clip list's), which the page
        may not have asked for again only because it keeps them. Returns
        (files, bytes) deleted."""
        keep = set()
        if folder:
            for clip in list_clips(folder):
                try:
                    keep.update(self.paths(os.path.join(os.path.realpath(folder), clip["name"])))
                except OSError:
                    pass
        removed = clip_edit.prune_cache(self._cache_dir, max_bytes=None, now=now, keep=keep)
        if removed[0]:
            log.info(f"Cleaned up the clip thumbnails: {removed[0]} files, {removed[1] / 1e6:.1f} MB")
        return removed


def _no_window_kwargs():
    return {"creationflags": 0x08000000} if _SYSTEM == "Windows" else {}


def editors_info():
    # Only when clips are edited in the user's editor (Settings > Clip Editor).
    custom = editor_install.external_editor()
    return {
        "custom": {"label": editor_install.editor_label(custom)} if custom else None,
    }


def file_to_edit(folder, clip):
    """The "-extra.mkv" copy when there is one - the clip with its post-clip
    seconds (Scripts/clip_post.py) and every audio track - else the
    "-tracks.mkv" copy - editors get every audio track - else the clip."""
    info = next((c for c in list_clips(folder) if c["name"] == clip), None)
    return resolve_video(folder, (info and (info["extra_file"] or info["tracks_file"])) or clip)


def inputs_file_of(folder, clip):
    """The clip's "-inputs.json" (input_capture.py), or None."""
    info = next((c for c in list_clips(folder) if c["name"] == clip), None)
    return resolve_clip(folder, info["inputs_file"]) if info and info["inputs_file"] else None


def overlay_settings(project, settings=None):
    """Settings > Input Overlay's, with the edit's own scale, opacity and
    overlay, and whether it's shown: the edit's choice, else Settings > Clip
    Editor's "Input overlay on by default"."""
    settings = settings or input_capture.load_settings()
    chosen = project.get("inputs_overlay") or {}
    settings = dict(settings, scale=chosen.get("scale") or settings["scale"],
                    opacity=chosen.get("opacity") or settings["opacity"],
                    overlay=chosen.get("overlay") or settings["overlay"])
    return settings, chosen["shown"] if chosen else settings["auto_show"]


def overlay_page_data(overlay_id):
    """An overlay for the editor's page: its elements as drawn (key_overlay.layout),
    its images as data: URLs - in the theme's input overlay colors."""
    overlay = input_overlays.themed(input_overlays.load_overlay(overlay_id))
    return {"id": overlay["id"], "name": overlay["name"], "layout": key_overlay.layout(overlay),
            "images": input_overlays.embedded(overlay)["images"]}


def inputs_payload(path, info, settings=None, project=None):
    """What the editor draws the overlay from: the presses, mapped onto the
    edited file (offset: its time of the save event), and the overlay - the
    edit's, else Settings' - or None."""
    data = input_capture.load_sidecar(path) if path else None
    if not data:
        return None
    settings = settings or input_capture.load_settings()
    chosen = ((project or {}).get("inputs_overlay") or {}).get("overlay")
    return {"offset": key_overlay.event_time(info["duration"], data["latency"]),
            "keys": data["keys"], "buttons": data["buttons"], "axes": data["axes"],
            "overlay": overlay_page_data(chosen or settings["overlay"]),
            "overlays": [{"id": o["id"], "name": o["name"]} for o in input_overlays.list_overlays()],
            "settings": {key: settings.get(key) for key in ("auto_show", "position", "x", "y", "scale", "opacity",
                                                             "overlay")},
            "unit_of_height": key_overlay.UNIT_OF_HEIGHT, "margin_of_height": key_overlay.MARGIN_OF_HEIGHT}


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------

class Editor:
    """The editor's per-clip state: what each source file holds (probed once
    per file version), saved projects, and the one export that can run."""

    def __init__(self, ffmpeg=None, edits_dir=EDITS_DIR, track_dir=TRACK_AUDIO_DIR, peaks_dir=PEAKS_DIR,
                 exports_path=EXPORTS_PATH, assets_dir=ASSETS_DIR, tags_path=TAGS_PATH):
        self.assets_dir = assets_dir
        self.tags = clip_tags.TagStore(tags_path)
        self.move_job = MoveJob()
        self.ffmpeg = ffmpeg if ffmpeg is not None else find_ffmpeg()
        self.edits_dir, self.track_dir, self.peaks_dir = edits_dir, track_dir, peaks_dir
        self.exports_path = exports_path
        self.export_job = clip_edit.ExportJob(log=log.warning)
        self.undo_batch = None
        self.workspace_path = os.path.join(os.path.dirname(edits_dir), "editor-workspace.json")
        self.caption_model_path = os.path.join(os.path.dirname(edits_dir), "caption-model.json")
        self.caption_job = captions.CaptionJob(log=log.warning)
        self._info = {}
        self._missing = None
        self._found = None
        self._can_level = None
        self._can_channels = None
        self._can_gate = None
        self._lock = threading.Lock()
        self._project_lock = threading.Lock()
        self._edited = {}  # {project path: (its mtime, whether it's edited, when)} - has_project

    def _features(self):
        if self._found is None:
            try:
                self._found = clip_edit.ffmpeg_features(self.ffmpeg, run=subprocess.run)
            except OSError:
                self._found = set()
        return self._found

    def missing_features(self):
        if not self.ffmpeg:
            return ["ffmpeg"]
        if self._missing is None:
            self._missing = clip_edit.missing_features(self.ffmpeg, found=self._features())
        return self._missing

    def can_level(self):
        """Whether this ffmpeg has the "Level" filters (newer ClipEm builds)."""
        if self._can_level is None:
            self._can_level = bool(self.ffmpeg) and all(f in self._features() for f in clip_edit.LEVEL_FILTERS)
        return self._can_level

    def gate_presets(self, source, index):
        """{"noise_db", "speech_db", "presets": {strength: threshold}} for a
        track (measured once per file version), or None if unreadable."""
        key = ("gate", source, index, os.path.getmtime(source))
        with self._lock:
            cached = self._info.get(key)
        if cached is None:
            levels = clip_edit.gate_levels(self.ffmpeg, source, index)
            cached = {"noise_db": round(levels[0], 1), "speech_db": round(levels[1], 1),
                      "presets": clip_edit.gate_presets(*levels)} if levels else {}
            with self._lock:
                self._info[key] = cached
        return cached or None

    def can_crop(self):
        """Whether this ffmpeg can crop video (ClipEm's builds since r3)."""
        return bool(self.ffmpeg) and all(f in self._features() for f in clip_edit.CROP_FILTERS)

    def can_gate(self):
        """Whether it has the noise gate filter (newer builds too)."""
        if self._can_gate is None:
            self._can_gate = bool(self.ffmpeg) and all(f in self._features() for f in clip_edit.GATE_FILTERS)
        return self._can_gate

    def can_split_channels(self):
        """Whether it has the "Mono" / one-channel filters (newer builds too)."""
        if self._can_channels is None:
            self._can_channels = bool(self.ffmpeg) and all(
                f in self._features() for f in clip_edit.CHANNEL_FILTERS)
        return self._can_channels

    def export_choice(self):
        """Settings' export choices, with the encoder's device and ffmpeg
        if this PC still has it (a GPU can be swapped) - else x264."""
        saved = load_run_config().get("editor_export")
        export = clip_edit.normalize_export(saved)
        wanted = saved.get("encoder") if isinstance(saved, dict) else None
        if wanted and wanted != encoders.X264 and self.ffmpeg:
            for encoder, device, _label, ffmpeg in encoders.export_options(self.ffmpeg):
                if encoder == wanted:
                    export.update(encoder=encoder, device=device, ffmpeg=ffmpeg)
        return export

    def can_layer(self):
        """Whether it has what added video tracks and fades of the picture need."""
        return bool(self.ffmpeg) and all(f in self._features() for f in clip_edit.LAYER_FILTERS)

    def info(self, source):
        key = (source, os.path.getmtime(source))
        with self._lock:
            cached = self._info.get(key)
        if cached is None:
            cached = clip_edit.probe(self.ffmpeg, source)
            with self._lock:
                self._info[key] = cached
        return cached

    def _key(self, path):
        return clip_move.edit_key(path)

    def project_path(self, clip_path):
        return os.path.join(self.edits_dir, self._key(clip_path) + ".json")

    def load_project(self, clip_path, info):
        try:
            with open(self.project_path(clip_path), "r", encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = None
        return (clip_edit.normalize_project(saved, info, self.assets()) if saved
                else clip_edit.normalize_project(clip_edit.default_project(info), info))

    def assets(self):
        """{id: clip_edit.probe_asset()'s answer, plus "path"} of everything imported."""
        found = {}
        try:
            names = os.listdir(self.assets_dir)
        except OSError:
            return found
        for name in names:
            asset_id = name.removesuffix(".json")
            if name.endswith(".json") and ASSET_ID_RE.match(asset_id):
                meta = load_json(os.path.join(self.assets_dir, name), None)
                path = os.path.join(self.assets_dir, asset_id)
                if isinstance(meta, dict) and os.path.isfile(path):
                    found[asset_id] = {**meta, "id": asset_id, "path": path, "size": os.path.getsize(path)}
        return found

    def assets_in_use(self):
        """The ids of the imports saved edits use. An edit whose clip was
        deleted (clip_deleted) doesn't count; one from before edits named
        their clip does."""
        used = set()
        try:
            names = os.listdir(self.edits_dir)
        except OSError:
            return used
        for name in names:
            saved = load_json(os.path.join(self.edits_dir, name), None) if name.endswith(".json") else None
            if not isinstance(saved, dict) or (saved.get("clip") and clip_deleted(saved["clip"])):
                continue
            used.update(item.get("asset") for layer in saved.get("layers") or [] for item in layer.get("items") or [])
        return used

    def remove_asset(self, asset_id):
        """Deletes an import no saved edit uses; ValueError if one does."""
        if asset_id in self.assets_in_use():
            raise ValueError("A clip's edit still uses that file - take it off the timeline first.")
        if self.export_job.running():
            raise ValueError("An export is running - wait for it to finish first.")
        if isinstance(asset_id, str) and ASSET_ID_RE.match(asset_id):
            for path in (os.path.join(self.assets_dir, asset_id), os.path.join(self.assets_dir, asset_id + ".json"),
                         self.asset_preview_path({"id": asset_id})):
                try:
                    os.remove(path)
                except OSError:
                    pass

    def prune_caches(self, now=None):
        """The track audio, preview copies and waveforms not used lately
        (clip_edit.prune_cache) - all made again when they're needed."""
        files = size = 0
        for directory in (self.track_dir, self.peaks_dir):
            removed = clip_edit.prune_cache(directory, now=now)
            files, size = files + removed[0], size + removed[1]
        if files:
            log.info(f"Cleaned up the editor's cache: {files} files, {size / 1e6:.0f} MB")
        return files, size

    def prune_assets(self, older_than_days=0, now=None):
        """Deletes every import no saved edit uses, that's been here this
        long. Returns how many."""
        now = time.time() if now is None else now
        used = self.assets_in_use()
        old = [asset_id for asset_id, asset in self.assets().items()
               if asset_id not in used and now - os.path.getmtime(asset["path"]) >= older_than_days * 86400]
        for asset_id in old:
            self.remove_asset(asset_id)
        return len(old)

    def import_asset(self, stream, length, name):
        """Keeps a file the page is uploading (`length` bytes from stream).
        Returns what assets() says of it; ValueError if it can't be used."""
        name = os.path.basename(str(name or "").replace("\\", "/"))
        ext = os.path.splitext(name)[1].lower()
        os.makedirs(self.assets_dir, exist_ok=True)
        digest = hashlib.sha256()
        partial = os.path.join(self.assets_dir, f".{secrets.token_hex(8)}.partial")
        try:
            with open(partial, "wb") as f:
                remaining = length
                while remaining > 0:
                    chunk = stream.read(min(CHUNK_BYTES, remaining))
                    if not chunk:
                        raise ValueError(f"The upload of {name} stopped halfway.")
                    f.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            # Only now: the page can't read an answer until it's sent the file.
            if ext not in clip_edit.ASSET_EXTENSIONS:
                raise ValueError(f"Can't import {name}: pick a video, a picture or a sound file.")
            asset_id = digest.hexdigest()[:32] + ext
            path = os.path.join(self.assets_dir, asset_id)
            # The file's own extension: ffmpeg and the page's players go by it.
            probed = partial + ext
            os.replace(partial, probed)
            partial = probed
            meta = clip_edit.probe_asset(self.ffmpeg, partial, name)
            os.replace(partial, path)
        finally:
            if os.path.exists(partial):
                os.remove(partial)
        write_text_atomic(path + ".json", json.dumps(meta))
        return {**meta, "id": asset_id, "path": path, "size": os.path.getsize(path)}

    def playable(self, path):
        """The file for the page to play for a clip (or its -extra/-tracks
        copy): itself, or - for one the window can't play (FLV, MPEG-TS,
        HEVC) - a preview copy, made the first time (a few seconds) and kept
        until the clip changes. Exports, waveforms and thumbnails still read
        the clip itself."""
        if not self.ffmpeg:
            return path
        info = self.info(path)
        if not info.get("width") or clip_edit.plays_in_window(path, info.get("video_codec")):
            return path
        preview = os.path.join(self.track_dir, f"{self._key(path)}-preview.mp4")
        made = not os.path.isfile(preview)
        preview = clip_edit.asset_preview(self.ffmpeg, path, preview)
        if made:  # the biggest thing in the cache: keep it under its limit
            threading.Thread(target=self.prune_caches, daemon=True).start()
        return preview

    def asset_preview_path(self, asset):
        return os.path.join(self.track_dir, f"{asset['id']}-preview.mp4")

    def asset_preview(self, asset):
        """The file for the page to play: the import, or a copy it can play."""
        if not clip_edit.needs_preview_copy(asset):
            return asset["path"]
        return clip_edit.asset_preview(self.ffmpeg, asset["path"], self.asset_preview_path(asset))

    def asset_peaks(self, asset):
        """An imported sound's waveform, like peaks()."""
        path = os.path.join(self.peaks_dir, f"{asset['id']}-v3.json")
        return clip_edit.track_peaks(self.ffmpeg, asset["path"], 0, path)

    def save_project(self, clip_path, info, project, edited=True, applied=None):
        """edited: whether the page has anything changed from the clip as it
        came (false after Reset, or undoing every change) - the clip list's
        "Edited" (has_project)."""
        project = clip_edit.normalize_project(project, info, self.assets())
        path = self.project_path(clip_path)
        with self._project_lock:
            return self._store_project(path, clip_path, project, edited, applied)

    def _store_project(self, path, clip_path, project, edited, applied):
        # When it last changed (a save of the same edit, as when the window
        # closes, isn't a new edit): a new edit lapses hand changes to the
        # built-in tags (clip_tags.stamp).
        old = load_json(path, None)
        old = old if isinstance(old, dict) else {}
        pending = old.pop("pending_captions", None)
        same = {k: v for k, v in old.items() if k not in ("clip", "edited", "edited_at")} \
            == json.loads(json.dumps(project))
        edited_at = old.get("edited_at") if same else (time.time() if edited else None)
        os.makedirs(self.edits_dir, exist_ok=True)
        record = {**project, "clip": os.path.realpath(clip_path), "edited": bool(edited), "edited_at": edited_at}
        if pending and pending["id"] != applied:
            record["pending_captions"] = pending
        write_text_atomic(path, json.dumps(record))
        return project

    def move_project(self, old_project, clip_path):
        """A renamed clip's saved edit (old_project, its project_path before
        the rename) under its new path - a rename keeps the clip's mtime."""
        clip_move.carry_edit(old_project, clip_path, move=True)

    def move_export_records(self, moved):
        """Renamed clips and exports ({old path: new path}) in the export
        records, so a clip's newest export stays its own (last_exports,
        export_origins)."""
        moved = {os.path.realpath(old): os.path.realpath(new) for old, new in moved.items()}
        with self._lock:
            clip_move.carry_exports(self.exports_path, moved, move=True)

    def record_export(self, clip_path, files, now=None):
        """Remembers files[0] (the .mp4) as clip_path's newest export, and
        forgets entries whose clip was deleted (not ones whose export is: the
        clip was still exported - export_times)."""
        with self._lock:
            exports = load_json(self.exports_path, {})
            if not isinstance(exports, dict):
                exports = {}
            exports = {clip: entry for clip, entry in exports.items()
                       if isinstance(entry, dict) and not clip_deleted(clip)}
            exports[os.path.realpath(clip_path)] = {"file": os.path.realpath(files[0]),
                                                    "time": time.time() if now is None else now}
            os.makedirs(os.path.dirname(self.exports_path), exist_ok=True)
            write_json_atomic(self.exports_path, exports)

    def last_exports(self, folder):
        """{clip name: {"name", "path", "time"}} for the clips in folder
        whose newest export (beside them, or wherever "Export As" put it) is
        still there."""
        exports = load_json(self.exports_path, {})
        if not isinstance(exports, dict):
            return {}
        root = os.path.realpath(folder)
        found = {}
        for clip, entry in exports.items():
            if not isinstance(entry, dict) or os.path.dirname(clip) != root:
                continue
            path = str(entry.get("file"))
            if os.path.isfile(path):
                # in_folder: it's in the clip list too ("Export As" can save anywhere).
                found[os.path.basename(clip)] = {"name": os.path.basename(path), "path": path,
                                                 "time": entry.get("time"),
                                                 "in_folder": os.path.dirname(os.path.realpath(path)) == root}
        return found

    def forget_export(self, clip_path):
        """Drops a deleted clip's export record (a clip given its name later
        hasn't been exported)."""
        clip_path = os.path.realpath(clip_path)
        with self._lock:
            exports = load_json(self.exports_path, {})
            if isinstance(exports, dict) and clip_path in exports:
                del exports[clip_path]
                write_json_atomic(self.exports_path, exports)

    def export_times(self, folder):
        """{clip name: when it was last exported} for the clips in folder
        with an export record - whether or not that export's still there."""
        exports = load_json(self.exports_path, {})
        if not isinstance(exports, dict):
            return {}
        root = os.path.realpath(folder)
        return {os.path.basename(clip): entry.get("time") or 0 for clip, entry in exports.items()
                if isinstance(entry, dict) and os.path.dirname(clip) == root}

    def has_project(self, clip_path, mtime):
        """Whether the clip has a saved edit with something changed in it
        (one saved before edits said so counts). Read once per save."""
        path = os.path.join(self.edits_dir, thumb_key(clip_path, mtime) + ".json")
        try:
            saved_at = os.path.getmtime(path)
        except OSError:
            return False
        return self._edit_state(path, saved_at)[0]

    def _edit_state(self, path, saved_at):
        cached = self._edited.get(path)
        if cached and cached[0] == saved_at:
            return cached[1:]
        saved = load_json(path, None)
        edited = not isinstance(saved, dict) or saved.get("edited") is not False
        when = saved.get("edited_at") if isinstance(saved, dict) and edited else None
        self._edited[path] = (saved_at, edited, when)
        return edited, when

    def edited_at(self, clip_path, mtime):
        """When the clip's saved edit last changed, or None (not edited, or
        saved before that was kept)."""
        path = os.path.join(self.edits_dir, thumb_key(clip_path, mtime) + ".json")
        try:
            saved_at = os.path.getmtime(path)
        except OSError:
            return None
        return self._edit_state(path, saved_at)[1]

    def export_origins(self, folder, names):
        return clip_move.export_origins(folder, names, self.exports_path)

    def is_recorded_export(self, path):
        """Whether path is an export this editor wrote (exports.json) - the
        only files outside the clips folder it will open or show."""
        exports = load_json(self.exports_path, {})
        if not isinstance(path, str) or not isinstance(exports, dict):
            return False
        path = os.path.realpath(path)
        return any(isinstance(e, dict) and e.get("file") == path for e in exports.values())

    def track_audio(self, source, index, level=False, gate_db=None, volume_db=0.0):
        info = self.info(source)
        suffix = _effects_suffix(level, gate_db, volume_db)
        path = os.path.join(self.track_dir, f"{self._key(source)}-{index}{suffix}.m4a")
        return clip_edit.track_audio(self.ffmpeg, source, info, index, path, level=level, gate_db=gate_db,
                                     volume_db=volume_db)

    def peaks(self, source, index, level=False, gate_db=None, volume_db=0.0):
        # "-v3": per-channel, 16-bit peaks (older cache files are 8-bit, or combined).
        suffix = _effects_suffix(level, gate_db, volume_db)
        path = os.path.join(self.peaks_dir, f"{self._key(source)}-{index}{suffix}-v3.json")
        return clip_edit.track_peaks(self.ffmpeg, source, index, path, level=level, gate_db=gate_db,
                                     volume_db=volume_db,
                                     channels=clip_edit.channel_count(self.info(source), index))

    def render_input_overlay(self, folder, clip_path, info, project):
        """Draws the input overlay for the kept part of the clip into a new
        folder in the cache, when the clip has its "-inputs.json" and the
        overlay is shown, and puts project["overlay_frames"] for the export.
        Returns the folder (the export removes it), or None."""
        path = inputs_file_of(folder, os.path.basename(clip_path))
        data = input_capture.load_sidecar(path) if path else None
        if not data:
            return None
        settings, shown = overlay_settings(project)
        if not shown:
            return None
        clip_start = project.get("clip_start") or 0.0
        start = max(0.0, project["keep"][0][0] - clip_start)
        end = min(info["duration"], project["keep"][-1][1] - clip_start)
        if end <= start:
            return None
        frame = clip_edit.cropped_info(info, project)
        overlay = input_overlays.themed(input_overlays.load_overlay(settings["overlay"], settings=settings))
        box_layout = key_overlay.layout(overlay)
        chosen = project.get("inputs_overlay") or {}
        place = {"x": chosen["x"], "y": chosen["y"]} if chosen.get("x") is not None else None
        unit, left, top = key_overlay.placement(settings, box_layout, frame["width"], frame["height"], place)
        crop = project.get("crop") or {}
        os.makedirs(CACHE_DIR, exist_ok=True)
        out_dir = tempfile.mkdtemp(prefix="input-overlay-", dir=CACHE_DIR)
        try:
            key_overlay.render_frames(key_overlay.Timeline(data, info["duration"]), overlay, settings, unit, start,
                                      end, out_dir)
        except Exception:
            shutil.rmtree(out_dir, ignore_errors=True)
            raise
        project["overlay_frames"] = {"pattern": os.path.join(out_dir, "%06d.png"), "fps": key_overlay.FPS,
                                     "start": round(clip_start + start, 3), "x": left + crop.get("x", 0),
                                     "y": top + crop.get("y", 0)}
        return out_dir

    def render_captions(self, info, project):
        """Draws the project's captions for the kept part of the timeline
        into a new folder in the cache and puts project["caption_frames"]
        for the export. Returns the folder (the export removes it), or None
        when there are none to show."""
        found = project.get("captions")
        if not found or not captions.groups(found, (project["keep"][0][0], project["keep"][-1][1]),
                                            mic_index(info)):
            return None
        if not captions.whisper_installed():
            raise ValueError("The caption fonts aren't installed - make captions once in this editor to get them.")
        frame = clip_edit.cropped_info(info, project)
        os.makedirs(CACHE_DIR, exist_ok=True)
        out_dir = tempfile.mkdtemp(prefix="captions-", dir=CACHE_DIR)
        try:
            frames = captions.render_frames(found, frame["width"], frame["height"],
                                            (project["keep"][0][0], project["keep"][-1][1]), out_dir,
                                            mic_index=mic_index(info))
        except Exception:
            shutil.rmtree(out_dir, ignore_errors=True)
            raise
        crop = project.get("crop") or {}
        frames["x"] += crop.get("x", 0)
        frames["y"] += crop.get("y", 0)
        project["caption_frames"] = frames
        return out_dir

    def start_captions(self, clip, source, project, indexes, model, language=None):
        """Starts making captions for these tracks. Returns the job's status."""
        info = self.info(source)
        titles = {t["index"]: clip_edit.track_title(info, t["index"]) for t in info["audio"]}

        key = self._key(clip)
        path = self.project_path(clip)

        def work(job):
            def download(url, target, sha256, progress):
                def report(done, total):
                    job.check()
                    if progress:
                        progress(done, total)

                updater.download_file(url, target, sha256, timeout=600, progress=report)

            os.makedirs(CAPTIONS_WORK_DIR, mode=0o700, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=CAPTIONS_WORK_DIR) as work_dir:
                result = captions.transcribe(job, self.ffmpeg, source, indexes, project, model, work_dir,
                                             language=language, manifest_fn=updater.fetch_manifest,
                                             download=download, titles=titles)
            job.check()
            # Keep the result with its original project, even across a window
            # restart. Only an acknowledged save consumes this batch.
            result.update(id=secrets.token_hex(16), key=key, name=os.path.basename(clip))
            with self._project_lock:
                if self._key(clip) != key:
                    raise captions.CaptionError("The original clip changed during transcription.")
                record = load_json(path, None) or {**project, "clip": os.path.realpath(clip), "edited": False}
                record["pending_captions"] = result
                os.makedirs(self.edits_dir, exist_ok=True)
                write_json_atomic(path, record)
            return result

        log.info(f"Making captions for {os.path.basename(source)}: tracks {indexes}, {model}")
        if not self.caption_job.start(work):
            raise captions.CaptionError("Captions are already being made or the editor is closing.")
        return self.caption_job.status

    def start_export(self, folder, clip_path, source, preset, custom=None, out_name=None, solo=None,
                     out_path=None):
        """Starts exporting next to the clip. Returns the job's status.
        custom: {"height", "fps", "video_kbps"} for the "custom" preset.
        out_name: the name typed on the page - used as is when it isn't the
        clip's own name; otherwise the export gets a suffix (-edit, -discord...).
        solo: the track indexes soloed on the page - the mix is just those,
        as it's heard there (solo isn't saved with the project).
        out_path: "Export As" - the custom export goes exactly there."""
        # Taken before the overlay and captions are drawn, which can take a
        # while: nothing else may start, or move the clip, meanwhile.
        if not self.export_job.reserve():
            raise ValueError("An export is already running.")
        drawn = []  # folders of frames
        try:
            self._prepare_export(drawn, folder, clip_path, source, preset, custom, out_name, solo, out_path)
        except BaseException:
            for path in drawn:
                shutil.rmtree(path, ignore_errors=True)
            self.export_job.release()
            raise
        return self.export_job.status

    def _prepare_export(self, drawn, folder, clip_path, source, preset, custom, out_name, solo, out_path):
        info = self.info(source)
        project = self.load_project(clip_path, info)
        if preset == "custom" and isinstance(custom, dict) and custom.get("portrait"):
            project["crop"] = clip_edit.portrait_crop(info, project)
        for draw in (lambda: self.render_input_overlay(folder, clip_path, info, project),
                     lambda: self.render_captions(info, project)):
            made = draw()
            if made:
                drawn.append(made)
        if isinstance(solo, list):
            project["solo"] = [index for index in solo if isinstance(index, int) and not isinstance(index, bool)]
        stem = os.path.splitext(os.path.basename(clip_path))[0]
        name = clip_edit.clean_name(out_name)
        export = self.export_choice()
        plain = dict(export, encoder=encoders.X264, device=None, ffmpeg=None)  # what a failed hardware export falls back on
        fallback = None
        exact = name if name and name != stem else None
        if preset == "custom":
            custom = custom or {}
            settings = clip_edit.custom_settings(clip_edit.cropped_info(info, project), custom.get("height"),
                                                 custom.get("fps"),
                                                 custom.get("video_kbps"))
            label = f"{settings['height']}p{round(settings['fps']) if settings['fps'] else ''}"
            if out_path is not None:
                mp4 = export_as_target(out_path, clip_path, source)
            else:
                mp4 = clip_edit.unique_path(folder, exact or f"{stem}-{label}", ".mp4")
            partial = os.path.join(os.path.dirname(mp4), f".{os.path.basename(mp4)}.partial")
            os.makedirs(CACHE_DIR, exist_ok=True)
            steps = clip_edit.two_pass_commands(self.ffmpeg, source, project, info, settings, partial, PASSLOG_PATH,
                                                export)
            fallback = clip_edit.two_pass_commands(self.ffmpeg, source, project, info, settings, partial,
                                                   PASSLOG_PATH, plain)
            outputs, cleanup = {partial: mp4}, [PASSLOG_PATH]
        elif preset == "discord":
            mp4 = clip_edit.unique_path(folder, exact or f"{stem}-discord", ".mp4")
            partial = os.path.join(folder, f".{os.path.basename(mp4)}.partial")
            os.makedirs(CACHE_DIR, exist_ok=True)
            target_mb = discord_target_mb()
            steps = clip_edit.discord_commands(self.ffmpeg, source, project, info, partial, PASSLOG_PATH, export,
                                               target_mb)
            fallback = clip_edit.discord_commands(self.ffmpeg, source, project, info, partial, PASSLOG_PATH, plain,
                                                  target_mb)
            outputs, cleanup = {partial: mp4}, [PASSLOG_PATH]
        else:
            mp4 = clip_edit.unique_path(folder, exact or f"{stem}-edit", ".mp4")
            mp4_stem = os.path.splitext(os.path.basename(mp4))[0]
            mkv = clip_naming.tracks_path(os.path.join(folder, mp4_stem + ".mp4"))
            mp4_partial = os.path.join(folder, f".{os.path.basename(mp4)}.partial")
            mkv_partial = os.path.join(folder, f".{os.path.basename(mkv)}.partial")
            steps = clip_edit.full_quality_commands(self.ffmpeg, source, project, info, mkv_partial, mp4_partial,
                                                    export)
            fallback = clip_edit.full_quality_commands(self.ffmpeg, source, project, info, mkv_partial, mp4_partial,
                                                       plain)
            outputs = {mp4_partial: mp4}
            if clip_edit.is_multitrack(project, info):
                outputs[mkv_partial] = mkv
            cleanup = []
        cleanup = list(cleanup) + drawn
        log.info(f"Exporting {os.path.basename(clip_path)} ({preset}) to {', '.join(outputs.values())}")
        self.export_job.start(steps, outputs, clip_edit.kept_duration(project), cleanup=cleanup,
                              on_done=lambda files: self.record_export(clip_path, files),
                              fallback=fallback if export["encoder"] != encoders.X264 else None)


def mic_index(info):
    """The track whose lines are dropped when they echo another's: a split
    clip's Mic - None for a plain clip."""
    return captions.MIC_INDEX if clip_edit.is_split_layout(info) else None


def write_srt(folder, clip_path, project, info):
    """The project's captions as "<clip>.srt" next to it (a new name if
    that's taken), in the export's times. Returns the path, or None if
    there are none."""
    text = captions.srt_text(project.get("captions"), project["keep"], mic_index(info))
    if not text:
        return None
    stem = os.path.splitext(os.path.basename(clip_path))[0]
    path = clip_edit.unique_path(folder, stem, ".srt")
    write_text_atomic(path, text)
    return path


def _effects_suffix(level, gate_db, volume_db=0.0):
    """Cache file names' part for a track's preview effects."""
    return (("-level" if level else "") + (f"-gate{-gate_db}" if gate_db is not None else "")
            + (f"-vol{volume_db:g}" if volume_db else ""))


def export_as_target(path, clip_path, source):
    """The .mp4 an "Export As" writes: the path picked in the window's save
    dialog - absolute, in a folder that exists, never the clip itself."""
    if not isinstance(path, str) or not os.path.isabs(path):
        raise ValueError("Pick where to save the export.")
    path = os.path.normpath(path)
    if os.path.splitext(path)[1].lower() != ".mp4":
        path += ".mp4"
        if os.path.lexists(path):  # the dialog only asked about the name without it
            raise ValueError(f"{os.path.basename(path)} is already there - pick it in the dialog to replace it.")
    if not os.path.isdir(os.path.dirname(path)):
        raise ValueError(f"The folder {os.path.dirname(path)} isn't there.")
    if os.path.realpath(path) in (os.path.realpath(clip_path), os.path.realpath(source)):
        raise ValueError("Pick another name - that's the clip being exported.")
    return path


def discord_target_mb():
    """Settings' size for "Export for Discord"."""
    size = load_run_config().get("editor_discord_mb")
    return size if isinstance(size, int) and not isinstance(size, bool) and size > 0 else clip_edit.DISCORD_TARGET_MB


def editor_options():
    """What Settings > Clip Editor tells the page."""
    config = load_run_config()
    return {"open_in": config.get("editor_open_in") if config.get("editor_open_in") in OPEN_IN else "last",
            "sub_tracks": config.get("editor_sub_tracks", True) is not False,
            "captions_on": config.get("editor_captions_on") is True}


def asset_keep_days():
    days = load_run_config().get("editor_asset_days")
    return days if isinstance(days, int) and not isinstance(days, bool) and days > 0 else ASSET_KEEP_DAYS


def tray_running():
    try:
        with open(TRAY_LOCK_PATH, encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return False
    return pid_alive(pid) and is_tray_widget_process(pid)


def open_settings(tab=EDITOR_SETTINGS_TAB):
    """Has the tray widget open Settings on a page (the editor's, or the
    input overlay's) - only it has what Settings needs to run, on every
    platform. False if it isn't running."""
    if not tray_running():
        return False
    write_text_atomic(SETTINGS_REQUEST_PATH, f"tab={tab}")
    return True


BUG_REPORT_DIALOG_SCRIPT = os.path.join(INSTALLER_DIR, "bug_report_dialog.py")
BUG_REPORT_MAX_CHARS = 4000  # of an error the page sends: far more than any it shows


def open_bug_report(title, message):
    """The page's "Send Bug Report" for an error it showed: ClipEm's Send Bug
    Report window (bug_report_dialog.py), on its own - the page has no Tk."""
    title = str(title or "")[:200]
    message = str(message or "")[:BUG_REPORT_MAX_CHARS]
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(os.path.join(LOG_DIR, "bug_report_dialog.stderr.log"), "wb") as stderr_file:
        subprocess.Popen([sys.executable, BUG_REPORT_DIALOG_SCRIPT, "--title", title, "--message", message],
                         stdin=subprocess.DEVNULL, stdout=stderr_file, stderr=stderr_file, **_no_window_kwargs())


def public_asset(asset):
    """An asset as the page sees it: not where it's kept."""
    return {key: value for key, value in asset.items() if key != "path"}


def project_payload(clip, source, info, project, missing):
    return {
        "clip": clip,
        "source": os.path.basename(source),
        "info": {
            "duration": info["duration"], "width": info["width"], "height": info["height"], "fps": info["fps"],
            "split": clip_edit.is_split_layout(info),
            "mark": info.get("mark"),
            "tracks": [{"index": t["index"], "title": clip_edit.track_title(info, t["index"]),
                        "channels": clip_edit.channel_count(info, t["index"])} for t in info["audio"]],
        },
        "project": project,
        "discord": clip_edit.discord_settings(clip_edit.cropped_info(info, project), clip_edit.kept_duration(project),
                                              discord_target_mb()),
        "custom": clip_edit.custom_options(clip_edit.cropped_info(info, project)),
        "missing": missing,
        "editor": editor_options(),
    }


# ---------------------------------------------------------------------------
# Deleting: to the Recycle Bin / Trash, never for good
# ---------------------------------------------------------------------------

def _trash_windows(path):
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p),
                    ("pTo", ctypes.c_wchar_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]

    FO_DELETE = 3
    FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(wFunc=FO_DELETE, pFrom=os.path.abspath(path) + "\0",
                         fFlags=FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI)
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if result or op.fAnyOperationsAborted:
        raise OSError(f"Windows couldn't move it to the Recycle Bin (error {result:#x}) - is it open somewhere?")


def _trash_macos(path, run=subprocess.run):
    script = ["-e", "on run argv", "-e", 'tell application "Finder" to delete (POSIX file (item 1 of argv))',
              "-e", "end run"]
    result = run(["osascript", *script, os.path.abspath(path)], capture_output=True, text=True)
    if result.returncode != 0:
        raise OSError(f"Couldn't move it to the Trash: {result.stderr.strip()}")


def _linux_trash_dir(path):
    """The freedesktop.org trash for path: the home trash if it's on the
    same filesystem, else $topdir/.Trash-$uid on path's own."""
    home_trash = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "Trash")
    os.makedirs(home_trash, exist_ok=True)
    if os.stat(home_trash).st_dev == os.stat(path).st_dev:
        return home_trash
    top = os.path.dirname(os.path.abspath(path))
    while os.path.dirname(top) != top and os.stat(os.path.dirname(top)).st_dev == os.stat(path).st_dev:
        top = os.path.dirname(top)
    return os.path.join(top, f".Trash-{os.getuid()}")


def _trash_linux(path, now=None):
    path = os.path.abspath(path)
    trash = _linux_trash_dir(path)
    files, info = os.path.join(trash, "files"), os.path.join(trash, "info")
    os.makedirs(files, mode=0o700, exist_ok=True)
    os.makedirs(info, mode=0o700, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(path))
    number = 1
    while True:
        name = os.path.basename(path) if number == 1 else f"{stem}.{number}{ext}"
        info_path = os.path.join(info, name + ".trashinfo")
        try:
            fd = os.open(info_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            number += 1
    when = (now or time.localtime)()
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"[Trash Info]\nPath={urllib.parse.quote(path)}\n"
                f"DeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S', when)}\n")
    try:
        os.rename(path, os.path.join(files, name))
    except OSError:
        os.remove(info_path)
        raise


def move_to_trash(path, system=None):
    system = system or _SYSTEM
    if system == "Windows":
        _trash_windows(path)
    elif system == "Darwin":
        _trash_macos(path)
    else:
        _trash_linux(path)


def forget_trash_copies(paths, system=None):
    """Takes files that were put back out of the trash again. Only ever another
    name (hard link) of the file that's back, so nothing can be lost. Windows
    and Linux; elsewhere, or if it can't be read, it stays in there."""
    system = system or _SYSTEM
    for path in paths:
        try:
            if system == "Windows":
                folders = glob.glob(os.path.join(glob.escape(os.path.splitdrive(os.path.abspath(path))[0] + os.sep),
                                                 "$Recycle.Bin", "*"))
            elif system == "Linux":
                folders = [os.path.join(_linux_trash_dir(path), "files")]
            else:
                return
            for folder in folders:
                _forget_trash_copy(path, folder, system)
        except OSError as exc:
            log.info(f"{os.path.basename(path)} is back, but its copy in the trash stays: {exc}")


def _forget_trash_copy(path, folder, system):
    ext = os.path.splitext(path)[1].lower()
    try:
        names = os.listdir(folder)
    except OSError:
        return  # another user's recycle bin
    for name in names:
        if os.path.splitext(name)[1].lower() != ext or (system == "Windows" and not name.startswith("$R")):
            continue
        copy = os.path.join(folder, name)
        if os.path.islink(copy) or not os.path.isfile(copy) or not os.path.samefile(copy, path):
            continue
        os.remove(copy)
        about = (os.path.join(folder, "$I" + name[2:]) if system == "Windows"
                 else os.path.join(os.path.dirname(folder), "info", name + ".trashinfo"))
        with contextlib.suppress(OSError):
            os.remove(about)


def request_open(clip_path, now=None):
    """Asks the editor to open clip_path (see OPEN_REQUEST_PATH)."""
    now = time.time() if now is None else now
    write_text_atomic(OPEN_REQUEST_PATH, json.dumps({"path": os.path.abspath(clip_path), "at": now}))


def take_open_request(path=None, now=None):
    """The clip path request_open() asked for, once - or None."""
    path = path or OPEN_REQUEST_PATH
    try:
        with open(path, encoding="utf-8") as f:
            request = json.load(f)
        os.remove(path)
    except (OSError, ValueError):
        return None
    now = time.time() if now is None else now
    if not isinstance(request, dict) or not isinstance(request.get("path"), str) \
            or not isinstance(request.get("at"), (int, float)) or not 0 <= now - request["at"] <= OPEN_REQUEST_SECONDS:
        return None
    return request["path"]


def clip_files(folder, name):
    """The clip `name` and the copies listed with it (-tracks.mkv, -small)."""
    clip = next((c for c in list_clips(folder) if c["name"] == name), None)
    if not clip:
        return []
    names = [name] + [clip[key] for key in COPY_KEYS if clip[key]]
    return [path for n in names if (path := resolve_clip(folder, n))]


UNDO_PREFIX = ".clipem-undo-"


def _undo_identity(path):
    st = os.lstat(path)
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def _remove_external_undo_links(staging, clip_folder):
    """A clip folder is user-owned. Only unlink files matching our saved records."""
    for record in glob.glob(os.path.join(glob.escape(staging), UNDO_PREFIX + "*.json")):
        name = os.path.basename(record).removesuffix(".json")
        if not re.fullmatch(UNDO_PREFIX + r"[0-9a-f]{32}", name):
            continue
        link = os.path.join(clip_folder, name)
        with contextlib.suppress(OSError):
            identity = _undo_identity(link)
            if identity[1] and not os.path.islink(link) and load_json(record) == identity:
                os.remove(link)


class TrashUndo:
    """One short-lived undo per editor. Never overwrite a new recording."""
    def __init__(self, editor, folder, names):
        self.token = secrets.token_hex(16)
        self.editor = editor
        self.lock = threading.RLock()
        self.links = {}
        self.staging = None
        self.folder = folder
        self.tags = editor.tags.load()["clips"]
        self.exports = load_json(editor.exports_path, {})
        self.timer = threading.Timer(15, self.expire)
        self.timer.daemon = True
        try:
            os.makedirs(editor.edits_dir, exist_ok=True)
            self.staging = tempfile.TemporaryDirectory(prefix="undo-", dir=editor.edits_dir)
            for name in names:
                paths = clip_files(folder, name)
                if paths:
                    paths = [*paths, editor.project_path(paths[0])]
                for path in paths:
                    if path in self.links or not os.path.isfile(path):
                        continue
                    directory = self.staging.name
                    if os.stat(path).st_dev != os.stat(directory).st_dev:
                        directory = os.path.dirname(path)
                    backup = os.path.join(directory, UNDO_PREFIX + secrets.token_hex(16))
                    if directory != self.staging.name:
                        # Cross-volume links must live beside the clip. Keep
                        # their identity in our cache for cleanup after a crash.
                        record = os.path.join(self.staging.name, os.path.basename(backup) + ".json")
                        write_text_atomic(record, json.dumps(_undo_identity(path)))
                    os.link(path, backup, follow_symlinks=False)
                    self.links[path] = backup
        except OSError:
            self.expire()

    def offer(self, result):
        # Filesystems without hard links still use the regular system trash.
        if not self.links or not result["files"] or result.get("failed") or any(map(os.path.lexists, self.links)):
            self.expire()
            return result
        previous = self.editor.undo_batch
        if previous:
            previous.expire()
        self.editor.undo_batch = self
        atexit.register(self.expire)
        self.timer.start()
        return dict(result, undo=self.token)

    def expire(self):
        with self.lock:
            self.timer.cancel()
            atexit.unregister(self.expire)
            for backup in self.links.values():
                with contextlib.suppress(OSError):
                    os.unlink(backup)
            self.links.clear()
            if self.staging:
                self.staging.cleanup()
                self.staging = None
            if self.editor.undo_batch is self:
                self.editor.undo_batch = None

    def restore(self):
        with self.lock:
            if not self.links:
                raise ValueError("Undo expired. Restore the files from the trash.")
            restored = []
            try:
                for path, backup in self.links.items():
                    os.link(backup, path, follow_symlinks=False)
                    restored.append(path)
            except OSError:
                for path in restored:
                    if os.path.samefile(path, self.links[path]):
                        os.unlink(path)
                raise
            self.expire()
            forget_trash_copies(restored)
            for path in restored:
                key = os.path.realpath(path)
                if key in self.tags:
                    self.editor.tags.restore(path, self.tags[key])
                entry = self.exports.get(key) if isinstance(self.exports, dict) else None
                if isinstance(entry, dict) and entry.get("file"):
                    self.editor.record_export(path, [entry["file"]], entry.get("time"))


def delete_clip(folder, name, editor, trash=None, attempts=10):
    """Moves the clip, its copies and finally its saved edit to the trash.
    Retry briefly while Windows releases the file. Returns the file names moved."""
    trash = trash or move_to_trash
    paths = clip_files(folder, name)
    if not paths:
        raise FileNotFoundError("That clip isn't there any more.")
    project = editor.project_path(paths[0])
    moved = []
    for path in paths:
        for attempt in range(attempts):
            try:
                trash(path)
                break
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.2)
        moved.append(os.path.basename(path))
    if os.path.isfile(project):
        try:
            trash(project)
        except OSError as exc:
            log.warning("Could not trash the saved edit for %s: %s", name, exc)
    editor.forget_export(paths[0])
    editor.tags.drop(paths[0])
    return moved


def delete_clips(folder, names, editor, trash=None):
    """delete_clip for each of names (the list's Delete All). Returns
    {"files": [every file moved], "failed": [[name, why]]}."""
    result = {"files": [], "failed": []}
    for name in names if isinstance(names, list) else []:
        try:
            result["files"] += delete_clip(folder, name, editor, trash=trash)
        except OSError as exc:
            result["failed"].append([str(name), exc.strerror or str(exc)])
    return result


RENAME_SETTLE_SECONDS = 30  # a clip this new may still be getting its name and copies (tray_tracks, clip_post)


def export_rest_alnum(export, stem):
    """Whether export only starts with stem by chance ("a2.mp4" for "a")."""
    return export[len(stem):len(stem) + 1].isalnum()


class RenameError(Exception):
    """A rename the user can fix - the message says how."""


def rename_clip(folder, name, new_stem, editor, attempts=10, now=None, settled=False):
    """Renames the clip `name`, its copies (-tracks, -small, -extra) and its
    exports beside it (-edit, -discord, -1080p60...) to new_stem - each
    keeping its extension and what follows the clip's name - and moves their
    saved edits and export records with them. An export whose name doesn't
    start with the clip's keeps it. Retries for a moment like delete_clip.
    settled: whoever finished the clip says it's done (clip_claim.DONE), so
    a new clip needn't wait RENAME_SETTLE_SECONDS. Returns the clip's new
    file name."""
    clips = list_clips(folder)
    clip = next((c for c in clips if c["name"] == name), None)
    old_path = clip and resolve_clip(folder, name)
    if not old_path:
        raise FileNotFoundError("That clip isn't there any more.")
    old_stem, ext = os.path.splitext(name)
    stem = clip_edit.clean_name(new_stem)
    if stem.lower().endswith(ext.lower()):
        stem = stem[: -len(ext)].rstrip(" .")
    if not stem:
        raise RenameError("Type a name for the clip.")
    if stem == old_stem:
        return name
    copy_suffixes = clip_naming.copy_suffixes()
    renames = [(name, stem + ext)]
    for key in COPY_KEYS:
        if clip[key]:
            copy_stem, copy_ext = os.path.splitext(clip[key])
            renames.append((clip[key], stem + copy_stem[len(old_stem):] + copy_ext))
    origins = editor.export_origins(folder, [c["name"] for c in clips])
    for export in sorted(e for e, origin in origins.items() if origin == name and e.startswith(old_stem)
                         and not export_rest_alnum(e, old_stem)):
        renames.append((export, stem + export[len(old_stem):]))

    try:
        others = [n for n in os.listdir(folder) if n not in {old for old, _new in renames}]
    except OSError:
        others = []
    if any(n.endswith(".partial") and n.lstrip(".").startswith(old_stem) for n in others) \
            or not settled and (now or time.time()) - clip["mtime"] < RENAME_SETTLE_SECONDS:
        raise RenameError("This clip is still being saved - try again in a moment.")
    # Another clip with that name, or a file that would be listed as its copy (or it as theirs).
    taken = {os.path.splitext(n)[0].lower() for n in others}
    suffixes = [s.lower() for s in copy_suffixes]
    if stem.lower() in taken or any(stem.lower() + s in taken for s in suffixes) \
            or any(stem.lower().endswith(s) and stem.lower()[: -len(s)] in taken for s in suffixes):
        raise RenameError(f"There's already a clip called {stem}.")
    clash = next((new for _old, new in renames if os.path.splitext(new)[0].lower() in taken), None)
    if clash:
        raise RenameError(f"There's already a file called {clash}.")

    # Saved edits are keyed by path and mtime - read before the rename (which keeps the mtime).
    projects = {old: editor.project_path(os.path.join(folder, old)) for old, _new in renames}
    done = []
    try:
        for old, new in renames:
            for attempt in range(attempts):
                try:
                    os.rename(os.path.join(folder, old), os.path.join(folder, new))
                    break
                except PermissionError:
                    if attempt == attempts - 1:
                        raise
                    time.sleep(0.2)
            done.append((old, new))
    except OSError:
        for old, new in reversed(done):  # all or nothing
            try:
                os.rename(os.path.join(folder, new), os.path.join(folder, old))
            except OSError:
                log.exception(f"Couldn't put {new} back as {old}")
        raise
    for old, new in renames:
        editor.move_project(projects[old], os.path.join(folder, new))
    paths = {os.path.join(folder, old): os.path.join(folder, new) for old, new in renames}
    editor.move_export_records(paths)
    editor.tags.move(paths)
    return stem + ext


class MoveError(Exception):
    """A move that can't start - the message says why."""


def move_problem(folder, dest):
    """Why clips can't be moved from folder to dest, or None."""
    if not isinstance(dest, str) or not os.path.isabs(dest) or not os.path.isdir(dest):
        return "That folder isn't there."
    if clip_move.same_folder(folder, dest):
        return "The clips are already in that folder."
    app, target = (os.path.normcase(os.path.realpath(p)) for p in (APP_DIR, dest))
    if target == app or target.startswith(app.rstrip(os.sep) + os.sep):
        # Uninstalling or reinstalling ClipEm deletes everything in there.
        return "That folder is inside ClipEm's own App folder - pick one outside it."
    return None


def move_clips(folder, names, dest, editor, progress=lambda done, total: None):
    """Moves the listed items `names` - each with its copies and its exports
    beside it - into dest (the list's Move All). Their saved edits, export
    records and tags go with them. Nothing's overwritten: an item with any
    of its files' names already in dest stays where it is. Returns
    {"moved": [names], "skipped": [names], "failed": [[name, why]]}."""
    problem = move_problem(folder, dest)
    if problem:
        raise MoveError(problem)
    clips = list_clips(folder)
    origins = editor.export_origins(folder, [c["name"] for c in clips])
    def carry(moved, projects):
        for old, new in moved.items():
            editor.move_project(projects[old], new)
        editor.move_export_records(moved)
        editor.tags.move(moved)

    return clip_move.transfer_groups(folder, dest, clips, origins, names, True, editor.project_path, carry, progress)


class MoveJob:
    """The one Move All that can run, in the background: status is what
    api/move-status sends - {"running", "done", "total", "result", "error"}."""

    def __init__(self):
        self._lock = threading.Lock()
        self._status = {"running": False, "done": 0, "total": 0, "result": None, "error": None}

    @property
    def status(self):
        with self._lock:
            return dict(self._status)

    def running(self):
        return self.status["running"]

    def start(self, work):
        """Runs work(progress) on a thread; False if a move's running."""
        with self._lock:
            if self._status["running"]:
                return False
            self._status = {"running": True, "done": 0, "total": 0, "result": None, "error": None}

        def progress(done, total):
            with self._lock:
                self._status.update(done=done, total=total)

        def run():
            result, error = None, None
            try:
                result = work(progress)
            except (OSError, MoveError) as exc:
                error = str(exc)
            except Exception as exc:  # noqa: BLE001 - reported to the page, not lost on a thread
                log.exception("Move All failed")
                error = str(exc)
            with self._lock:
                self._status.update(running=False, result=result, error=error)

        threading.Thread(target=run, daemon=True).start()
        return True


def reveal_in_file_manager(path):
    file_manager.reveal(path)


def open_with_default_app(path):
    """Opens path in the app the system uses for its type - for an export,
    the user's own video player."""
    if _SYSTEM == "Windows":
        os.startfile(path)  # noqa: S606 - user-initiated, a file in the clips folder
    elif _SYSTEM == "Darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class ClipBrowserServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, folder_fn, token=None, thumbnailer=None, editor=None, port=0, open_request_path=None):
        super().__init__(("127.0.0.1", port), Handler)
        self.folder_fn = folder_fn
        self.folder_override = None  # a folder picked in the editor, until it closes
        self.token = token or secrets.token_urlsafe(24)
        self.thumbnailer = thumbnailer or Thumbnailer()
        self.editor = editor or Editor()
        self.on_quit = lambda: None  # api/quit - main() closes the window
        self.open_request_path = open_request_path or OPEN_REQUEST_PATH

    def current_folder(self):
        return self.folder_override or self.folder_fn()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/{self.token}/"

    @property
    def launch_url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/{LAUNCH_PATH}/#{self.token}"


def page_theme():
    """Settings > Use Dark Mode and its custom colors, for the page: its
    data-theme and the CSS that sets the changed colors."""
    dark, custom = ui_colors.theme_from_config(load_run_config())
    return {"theme": "dark" if dark else "light", "css": ui_colors.css_overrides(dark, custom)}


class Handler(BaseHTTPRequestHandler):
    server: ClipBrowserServer

    def log_message(self, fmt, *args):
        log.debug("http: " + fmt, *args)

    # -- helpers --------------------------------------------------------------

    def _route(self):
        """The path after the token, or None (and a 404 sent) without it."""
        path = urllib.parse.urlparse(self.path).path
        prefix = f"/{self.server.token}/"
        if not path.startswith(prefix):
            self._send(404, b"Not found", "text/plain")
            return None
        return urllib.parse.unquote(path[len(prefix):])

    def _send(self, status, body, content_type, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, status=200):
        self._send(status, json.dumps(data).encode(), "application/json")

    def _query(self, key):
        values = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get(key)
        return values[0] if values else None

    def _content_length(self):
        """The request's Content-Length, or 0 when it's missing, not a
        number or negative - rfile.read(-1) would wait for the client to
        hang up."""
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            return 0

    def _read_json(self, limit=1024 * 1024):
        """The JSON object posted, or {} for anything else - every route
        reads its fields with .get()."""
        try:
            body = json.loads(self.rfile.read(min(self._content_length(), limit)) or b"{}")
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    def _clip_and_source(self, folder, name):
        """(clip path, file to edit) - the "-tracks.mkv" copy when there is
        one - or (None, None), with a 404 sent, if the clip is gone."""
        clip = resolve_video(folder, name)
        source = file_to_edit(folder, name) if clip else None
        if not source:
            self._json({"error": "That clip isn't there any more."}, 404)
            return None, None
        return clip, source

    def _track_route(self, folder, route):
        """For "<kind>/<n>/<clip name>": (source, n), or None with a 404 sent."""
        _kind, _sep, rest = route.partition("/")
        number, _sep, name = rest.partition("/")
        source = file_to_edit(folder, name) if number.isdigit() and resolve_video(folder, name) else None
        if not source or int(number) >= len(self.server.editor.info(source)["audio"]):
            self._send(404, b"Not found", "text/plain")
            return None
        return source, int(number)

    def _send_file(self, path, cache=False):
        stat = os.stat(path)
        size = stat.st_size
        content_type = CONTENT_TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream")
        try:
            byte_range = parse_range(self.headers.get("Range"), size)
        except RangeNotSatisfiable:
            self._send(416, b"", "text/plain", {"Content-Range": f"bytes */{size}"})
            return
        start, end = byte_range or (0, size - 1)
        length = max(0, end - start + 1)
        self.send_response(206 if byte_range else 200)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "private, max-age=86400" if cache else "no-store")
        if byte_range:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        # Opened for each chunk, and closed before it's sent: the player can
        # hold a response open for minutes, and on Windows an open file can't
        # be replaced - as a clip is when it's finished (stripped to its mix
        # track) just after it's saved, maybe already open in the editor.
        # Stopped short if it's replaced meanwhile, rather than send a mix of
        # the two files: the player asks again, and gets the new one.
        version = (stat.st_size, stat.st_mtime_ns)
        position, remaining = start, length
        try:
            while remaining > 0:
                try:
                    with open(path, "rb") as f:
                        now = os.fstat(f.fileno())
                        if (now.st_size, now.st_mtime_ns) != version:
                            break
                        f.seek(position)
                        chunk = f.read(min(CHUNK_BYTES, remaining))
                except OSError:
                    break  # gone or being replaced: the player asks again
                if not chunk:
                    break
                self.wfile.write(chunk)
                position += len(chunk)
                remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # the player seeked elsewhere and dropped this request
        if remaining > 0:
            self.close_connection = True  # short of its Content-Length: nothing more can follow on it

    def _clips(self, folder, with_info=True):
        """The listed clips with what the page shows of them, each with its
        "auto" tags and "stamp" (clip_tags) - and the tags data they came from."""
        editor = self.server.editor
        root = os.path.realpath(folder)  # as edits are saved (resolve_clip)
        clips = list_clips(folder)
        exports = editor.last_exports(folder)
        origins = editor.export_origins(folder, [clip["name"] for clip in clips])
        mtimes = {clip["name"]: clip["mtime"] for clip in clips}
        naming = clip_naming.load()
        games = {clip["name"]: clip_naming.app_of(clip["name"], naming) for clip in clips}
        exported = editor.export_times(folder)
        # A clip with an export beside it named after it, but no record
        # (exported before records were kept): exported then.
        for name, origin in origins.items():
            exported.setdefault(origin, mtimes[name])
        data = editor.tags.load()
        for clip in clips:
            path = os.path.join(root, clip["name"])
            if with_info:
                clip["duration"] = self.server.thumbnailer.info(path).get("duration")
            clip["last_export"] = exports.get(clip["name"])
            origin = origins.get(clip["name"])
            clip["exported_from"] = {"name": origin, "time": mtimes[origin]} if origin else None
            clip["exported"] = exported.get(clip["name"])
            clip["edited"] = editor.has_project(path, clip["mtime"])
            # An export goes under its clip's game (its own name has its suffix too).
            clip["game"] = games[origin] if origin else games[clip["name"]]
            # Its tags: the list's marks and Tags filter.
            clip["auto"] = clip_tags.auto_tags(clip["exported_from"], clip["exported"], clip["edited"])
            clip["stamp"] = clip_tags.stamp(clip["exported"], editor.edited_at(path, clip["mtime"]))
            clip["tags"] = clip_tags.TagStore.tags_for(data, path, clip["auto"], clip["stamp"])
        return clips, data

    def _set_tags(self, folder, body):
        names = body.get("names")
        add, remove = body.get("add") or [], body.get("remove") or []
        if not (isinstance(names, list) and isinstance(add, list) and isinstance(remove, list)):
            self._json({"error": "Bad request."}, 400)
            return
        clips = {clip["name"]: clip for clip in self._clips(folder, with_info=False)[0]}
        chosen = [clips[name] for name in names if name in clips]
        if not chosen:
            self._json({"error": "Those clips aren't there any more."}, 404)
            return
        self.server.editor.tags.change([(os.path.join(folder, c["name"]), c["auto"], c["stamp"]) for c in chosen],
                                       add, remove)
        log.info(f"Tags on {len(chosen)} clip(s): +{add} -{remove}")
        data = self.server.editor.tags.load()
        self._json({"clips": {c["name"]: clip_tags.TagStore.tags_for(data, os.path.join(folder, c["name"]),
                                                                      c["auto"], c["stamp"]) for c in chosen},
                    "known_tags": clip_tags.TagStore.known(data)})

    def _busy(self):
        """Why files can't be moved, deleted or renamed now, or None."""
        if self.server.editor.caption_job.running():
            return "Captions are being made. Wait for them to finish or cancel first."
        if self.server.editor.export_job.running():
            return "An export is running - wait for it to finish first."
        if self.server.editor.move_job.running():
            return "Clips are being moved - wait for that to finish first."
        return None

    # -- routes ---------------------------------------------------------------

    def do_HEAD(self):
        self.do_GET()

    def _user_request(self):
        """Whether this request is the user's own - what's done, the clip
        opened (its audio tracks, waveforms, the gate's), the Full Editor's
        assets - not background work (thumbnails, the clip list's refresh,
        progress checks): no thumbnail starts while it runs."""
        if self.command == "POST":
            return True
        route = urllib.parse.urlparse(self.path).path.split("/", 2)[-1]
        return route.startswith(("track/", "peaks/", "gate/", "asset-peaks/", "asset/")) or route == "api/project"

    def do_GET(self):
        if self._user_request():
            with self.server.thumbnailer.foreground():
                self._do_get()
        else:
            if urllib.parse.urlparse(self.path).path.split("/", 2)[-1].startswith("media/"):
                # The clip being opened (or hovered): its start comes first, but
                # thumbnails needn't wait for all of it - a player holds it open.
                self.server.thumbnailer.hold_off(MEDIA_QUIET)
            self._do_get()

    def _do_get(self):
        path = urllib.parse.urlparse(self.path).path
        if path.startswith(f"/{LAUNCH_PATH}/"):
            name = path[len(LAUNCH_PATH) + 2:]
            if name == "":
                self._send(200, LAUNCH_PAGE, "text/html; charset=utf-8")
            elif name in LAUNCH_FILES:
                self._send_file(LAUNCH_FILES[name], cache=True)
            else:
                self._send(404, b"Not found", "text/plain")
            return
        route = self._route()
        if route is None:
            return
        folder = self.server.current_folder()
        if route in UI_FILES and UI_FILES[route] == "index.html":
            theme = page_theme()
            with open(os.path.join(UI_DIR, "index.html"), "rb") as page:
                html = page.read().replace(
                    b'<html lang="en">', b'<html lang="en" data-theme="%s">' % theme["theme"].encode(), 1)
            prefs = escape(json.dumps(load_json(self.server.editor.workspace_path, {})))
            style = f'<meta name="workspace" content="{prefs}"><style id="custom-colors">{theme["css"]}</style>\n</head>'
            html = html.replace(b"</head>", style.encode(), 1)
            self._send(200, html, "text/html; charset=utf-8")
        elif route == "api/theme":
            # Polled by the page (browser.js), so Settings' Save shows straight away.
            self._json(page_theme())
        elif route in UI_FILES:
            self._send_file(os.path.join(UI_DIR, UI_FILES[route]))
        elif route == "api/clips":
            wanted = take_open_request(self.server.open_request_path)
            if wanted:
                folder = self._show_folder_of(wanted)
            clips, data = self._clips(folder)
            for clip in clips:
                clip.pop("stamp")
            self._json({"folder": folder, "clips": clips, "known_tags": clip_tags.TagStore.known(data),
                        "clip_folder": obs_config.load_clip_folder(),
                        "open": os.path.basename(wanted) if wanted else None})
        elif route == "api/editors":
            self._json(editors_info())
        elif route == "api/input-overlays":  # the list and Settings' look again, after Settings changed them
            settings = input_capture.load_settings()
            self._json({"overlays": [{"id": o["id"], "name": o["name"]} for o in input_overlays.list_overlays()],
                        "settings": {key: settings.get(key) for key in ("auto_show", "position", "x", "y", "scale",
                                                                         "opacity", "overlay")}})
        elif route == "api/input-overlay":  # another overlay, picked in the editor's Input overlay panel
            overlay_id = input_capture.clean_overlay_id(self._query("id"))
            if overlay_id:
                self._json(overlay_page_data(overlay_id))
            else:
                self._json({"error": "No such overlay."}, 404)
        elif route == "api/project":
            self._get_project(folder)
        elif route == "api/move-status":
            self._json(self.server.editor.move_job.status)
        elif route == "api/export-status":
            self._json(self.server.editor.export_job.status)
        elif route == "api/captions":
            editor = self.server.editor
            model = load_json(editor.caption_model_path)
            info = captions.status_info()
            if isinstance(model, str) and model in captions.MODELS:
                info["default_model"] = model
            self._json(dict(info, job=editor.caption_job.status))
        elif route == "api/captions-status":
            self._json(self.server.editor.caption_job.status)
        elif route.startswith("captions-font/"):
            font_id = route[len("captions-font/"):]
            path = captions.font_path(font_id) if font_id in captions.FONTS else None
            if path and os.path.isfile(path):
                self._send_file(path, cache=True)
            else:
                self._send(404, b"Not found", "text/plain")
        elif route.startswith("gate/"):
            try:
                found = self._track_route(folder, route)
                presets = self.server.editor.gate_presets(*found) if found else None
            except Exception as exc:
                log.exception(f"{route} failed")
                self._json({"error": str(exc)}, 500)
                return
            if found:
                self._json(presets or {"error": "Couldn't measure this track."}, 200 if presets else 500)
        elif route.startswith(("track/", "peaks/")):
            try:
                found = self._track_route(folder, route)
                level = self._query("level") == "1"
                gate = self._query("gate")
                gate_db = clip_edit._gate_db(int(gate)) if gate and gate.lstrip("-").isdigit() else None
                # The volume before Level Out Audio (clip_edit.pre_level_db): a
                # whole number of half dB within the slider's range.
                try:
                    volume_db = round(float(self._query("vol") or 0) * 2) / 2 if level else 0.0
                except ValueError:
                    volume_db = 0.0
                volume_db = volume_db if clip_edit.MUTE_DB < volume_db <= clip_edit.MAX_GAIN_DB else 0.0
                editor = self.server.editor
                if found and ((level and not editor.can_level()) or (gate_db is not None and not editor.can_gate())):
                    self._json({"error": "ClipEm's ffmpeg can't do that effect - update ClipEm."}, 409)
                elif found and route.startswith("track/"):
                    self._send_file(editor.track_audio(*found, level=level, gate_db=gate_db, volume_db=volume_db),
                                    cache=True)
                elif found:
                    self._json(editor.peaks(*found, level=level, gate_db=gate_db, volume_db=volume_db))
            except Exception as exc:
                log.exception(f"{route} failed")
                self._json({"error": str(exc)}, 500)
        elif route == "api/assets":
            self._json({"assets": [public_asset(a) for a in self.server.editor.assets().values()]})
        elif route.startswith("asset-peaks/"):
            asset = self.server.editor.assets().get(route[len("asset-peaks/"):])
            if not asset or not (asset["has_audio"] or asset["kind"] == "audio"):
                self._send(404, b"Not found", "text/plain")
                return
            try:
                self._json(self.server.editor.asset_peaks(asset))
            except Exception as exc:
                log.exception(f"{route} failed")
                self._json({"error": str(exc)}, 500)
        elif route.startswith("asset/"):
            asset = self.server.editor.assets().get(route[len("asset/"):])
            if not asset:
                self._send(404, b"Not found", "text/plain")
                return
            try:
                self._send_file(self.server.editor.asset_preview(asset), cache=True)
            except Exception as exc:
                log.exception(f"{route} failed")
                self._json({"error": str(exc)}, 500)
        elif route.startswith("media/"):
            path = resolve_video(folder, route[len("media/"):])
            if not path:
                self._send(404, b"Not found", "text/plain")
                return
            try:
                path = self.server.editor.playable(path)
            except Exception as exc:  # the clip itself, then: the page says it can't play it
                log.warning(f"No preview copy of {os.path.basename(path)}: {exc}")
            self._send_file(path)
        elif route.startswith("thumb/"):
            path = resolve_video(folder, route[len("thumb/"):])
            # Not while clips are being moved: that's the user's, and reads the same drive.
            moving = self.server.editor.move_job.running()
            thumb = BUSY if moving and path else self.server.thumbnailer.thumbnail(path) if path else None
            if thumb == BUSY:
                self._send(503, b"Busy", "text/plain", {"Retry-After": "1"})
            elif thumb:
                self._send_file(thumb, cache=True)
            else:
                self._send(404, b"No thumbnail", "text/plain")
        else:
            self._send(404, b"Not found", "text/plain")

    def do_POST(self):
        with self.server.thumbnailer.foreground():
            self._do_post()

    def _do_post(self):
        route = self._route()
        if route is None:
            return
        folder = self.server.current_folder()
        if route == "api/asset":  # the body is the file, not JSON
            self._import_asset()
            return
        if route == "api/asset-clip":  # another clip, dragged in from the list
            self._import_clip(folder, self._read_json())
            return
        # A long transcript with several tracks can exceed the small command limit.
        limit = (32 if route == "api/project" else 1) * 1024 * 1024
        if self._content_length() > limit:
            self._json({"error": "This edit is too large to save."}, 413)
            return
        body = self._read_json(limit)
        try:
            if body.get("folder") and not clip_move.same_folder(body["folder"], folder) and route != "api/folder":
                self._json({"error": "The current folder changed. Reopen the original folder."}, 409)
                return
            if "key" in body and route in ("api/project", "api/export", "api/captions-srt", "api/captions-make"):
                clip = resolve_clip(folder, body.get("name"))
                if not clip or self.server.editor._key(clip) != body["key"]:
                    self._json({"error": "This clip changed. Reopen it before continuing.",
                                "code": "clip-changed" if clip else "clip-gone"}, 409)
                    return
            if route == "api/folder":
                self._set_folder(body)
            elif route == "api/clip-folder":
                self._set_clip_folder(body)
            elif route == "api/restart-obs":
                error = obs_apply.restart_obs_with_queued_settings(log)
                if error:
                    self._json({"error": error}, 409)
                else:
                    self._json({"ok": True})
            elif route == "api/open":
                self._open_editor(folder, body)
            elif route == "api/project":
                clip, source = self._clip_and_source(folder, body.get("name"))
                if clip:
                    editor = self.server.editor
                    info = editor.info(source)
                    project = editor.save_project(clip, info, body.get("project"), body.get("edited") is not False,
                                                  body.get("applied"))
                    # The export options follow the crop (a cropped clip is smaller).
                    sized = clip_edit.cropped_info(info, project)
                    self._json({"project": project,
                                "discord": clip_edit.discord_settings(sized, clip_edit.kept_duration(project),
                                                                      discord_target_mb()),
                                "custom": clip_edit.custom_options(sized)})
            elif route == "api/settings":
                tab = OVERLAY_SETTINGS_TAB if body.get("tab") == "overlay" else EDITOR_SETTINGS_TAB
                if open_settings(tab):
                    self._json({"ok": True})
                else:
                    self._json({"error": "Settings opens from ClipEm's tray icon, which isn't running."}, 409)
            elif route == "api/bug-report":
                try:
                    open_bug_report(body.get("title"), body.get("message"))
                except OSError as exc:
                    log.warning(f"Couldn't open Send Bug Report: {exc}")
                    self._json({"error": f"Couldn't open Send Bug Report: {exc}"}, 500)
                    return
                self._json({"ok": True})
            elif route == "api/asset-delete":
                try:
                    self.server.editor.remove_asset(body.get("id"))
                except ValueError as exc:
                    self._json({"error": str(exc)}, 409)
                    return
                self._json({"ok": True})
            elif route == "api/assets-clean":
                self._json({"removed": self.server.editor.prune_assets()})
            elif route == "api/automix":
                self._automix(folder, body)
            elif route == "api/export":
                self._export(folder, body)
            elif route == "api/quit":
                self._json({"ok": True})
                threading.Thread(target=self.server.on_quit, daemon=True).start()
            elif route == "api/workspace":
                prefs = body.get("preferences")
                if not isinstance(prefs, dict) or len(json.dumps(prefs)) > 24000:
                    self._json({"error": "Invalid workspace preferences."}, 400)
                    return
                write_json_atomic(self.server.editor.workspace_path, prefs)
                self._json({"ok": True})
            elif route == "api/captions-model":
                model = body.get("model")
                if not isinstance(model, str) or model not in captions.MODELS:
                    self._json({"error": "Unknown caption model."}, 400)
                    return
                write_json_atomic(self.server.editor.caption_model_path, model)
                self._json({"ok": True})
            elif route == "api/captions-make":
                self._make_captions(folder, body)
            elif route == "api/captions-cancel":
                self.server.editor.caption_job.cancel()
                self._json(self.server.editor.caption_job.status)
            elif route == "api/captions-srt":
                clip, source = self._clip_and_source(folder, body.get("name"))
                if clip:
                    info = self.server.editor.info(source)
                    path = write_srt(folder, clip, self.server.editor.load_project(clip, info), info)
                    if path:
                        self._json({"file": os.path.basename(path), "path": path})
                    else:
                        self._json({"error": "There are no captions in the kept part of the clip."}, 409)
            elif route == "api/export-cancel":
                self.server.editor.export_job.cancel()
                self._json(self.server.editor.export_job.status)
            elif route == "api/undo-delete":
                batch = self.server.editor.undo_batch
                if not batch or batch.token != body.get("token") or batch.folder != folder:
                    self._json({"error": "Undo expired. Restore the files from the trash."}, 409)
                    return
                try:
                    batch.restore()
                except FileExistsError:
                    self._json({"error": "A new file has that name. Restore the original from the trash."}, 409)
                    return
                self._json({"ok": True})
            elif route == "api/delete":
                if self._busy():
                    self._json({"error": self._busy()}, 409)
                    return
                batch = TrashUndo(self.server.editor, folder, [body.get("name")]) if body.get("undo") else None
                try:
                    moved = delete_clip(folder, body.get("name"), self.server.editor)
                except OSError as exc:
                    if batch:
                        batch.expire()
                    if not isinstance(exc, FileNotFoundError):
                        raise
                    self._json({"error": str(exc)}, 404)
                    return
                log.info(f"Moved to the trash: {', '.join(moved)}")
                result = {"files": moved}
                self._json(batch.offer(result) if batch else result)
            elif route in ("api/delete-many", "api/move"):
                if self._busy():
                    self._json({"error": self._busy()}, 409)
                    return
                names = body.get("names")
                if not isinstance(names, list) or not names:
                    self._json({"error": "Pick some clips first."}, 400)
                    return
                if route == "api/delete-many":
                    batch = TrashUndo(self.server.editor, folder, names) if body.get("undo") else None
                    result = delete_clips(folder, names, self.server.editor)
                    if batch:
                        result = batch.offer(result)
                    log.info(f"Moved to the trash: {', '.join(result['files'])}; failed: {result['failed']}")
                    self._json(result)
                    return
                dest = body.get("to")
                editor = self.server.editor
                problem = move_problem(folder, dest)
                if problem:
                    self._json({"error": problem}, 400)
                    return
                if not editor.move_job.start(lambda progress: move_clips(folder, names, dest, editor, progress)):
                    # Another window's move started meanwhile: its result isn't this one's.
                    self._json({"error": "Clips are being moved - wait for that to finish first."}, 409)
                    return
                log.info(f"Moving {len(names)} clip(s) to {dest}")
                self._json(editor.move_job.status)
            elif route == "api/tags":
                if self.server.editor.move_job.running():
                    # A clip's tags are kept by its path, which the move is changing.
                    self._json({"error": "Clips are being moved - wait for that to finish first."}, 409)
                    return
                self._set_tags(folder, body)
            elif route == "api/tag-forget":
                try:
                    count = self.server.editor.tags.forget(body.get("tag"))
                except ValueError as exc:
                    self._json({"error": str(exc)}, 409)
                    return
                log.info(f"Forgot the tag {body.get('tag')!r} ({count} clip(s))")
                data = self.server.editor.tags.load()
                self._json({"clips": count, "known_tags": clip_tags.TagStore.known(data)})
            elif route == "api/rename":
                if self._busy():
                    self._json({"error": self._busy()}, 409)
                    return
                name = body.get("name")
                try:
                    renamed = rename_clip(folder, name, body.get("to"), self.server.editor)
                except FileNotFoundError as exc:
                    self._json({"error": str(exc)}, 404)
                    return
                except RenameError as exc:
                    self._json({"error": str(exc)}, 409)
                    return
                if renamed != name:
                    log.info(f"Renamed {name} to {renamed}")
                self._json({"name": renamed})
            elif route in ("api/reveal", "api/play", "api/path"):
                path = body.get("path")
                if not (self.server.editor.is_recorded_export(path) and os.path.isfile(path)):
                    path = resolve_video(folder, body.get("name"))
                if not path:
                    self._json({"error": "That clip isn't there any more."}, 404)
                    return
                if route == "api/path":  # the page's Copy: the window puts the file on the clipboard
                    self._json({"path": path})
                    return
                # Explorer gives no error for a bad /select, so log what was asked for.
                log.info(f"{route}: {path}")
                (reveal_in_file_manager if route == "api/reveal" else open_with_default_app)(path)
                self._json({"ok": True})
            else:
                self._send(404, b"Not found", "text/plain")
        except Exception as exc:
            log.exception(f"{route} failed")
            self._json({"error": str(exc)}, 500)

    def _get_project(self, folder):
        clip, source = self._clip_and_source(folder, self._query("name"))
        if not clip:
            return
        editor = self.server.editor
        try:
            info = editor.info(source)
        except Exception as exc:
            self._json({"error": f"Can't edit this clip: {exc}"}, 422)
            return
        try:
            project = editor.load_project(clip, info)
            key = editor._key(clip)
            record = load_json(editor.project_path(clip), None)
        except FileNotFoundError:
            self._json({"error": "Clip removed while opening."}, 404)
            return
        payload = project_payload(os.path.basename(clip), source, info, project, editor.missing_features())
        payload["key"] = key
        payload["new"] = record is None  # nothing saved for it yet: "Captions on by default" makes them
        payload["defaults"] = clip_edit.default_project(info)
        if isinstance(record, dict) and record.get("pending_captions"):
            payload["pending_captions"] = {**record["pending_captions"], "key": payload["key"]}
        payload["can_level"] = editor.can_level()
        payload["can_channels"] = editor.can_split_channels()
        payload["can_gate"] = editor.can_gate()
        payload["can_crop"] = editor.can_crop()
        payload["can_layer"] = editor.can_layer()
        payload["assets"] = [public_asset(asset) for asset in editor.assets().values()]
        payload["gate_default_db"] = clip_edit.GATE_DEFAULT_DB
        try:
            payload["inputs"] = inputs_payload(inputs_file_of(folder, os.path.basename(clip)), info, project=project)
        except Exception as exc:  # the edit still opens without it
            log.warning(f"Couldn't read the clip's inputs: {exc}")
            payload["inputs"] = None
        self._json(payload)

    def _import_asset(self):
        length = self._content_length()
        try:
            asset = self.server.editor.import_asset(self.rfile, length, self._query("name"))
        except ValueError as exc:
            self.close_connection = True  # what wasn't read of the file is still coming
            self._json({"error": str(exc)}, 422)
            return
        except Exception as exc:
            log.exception("Importing a file failed")
            self.close_connection = True
            self._json({"error": str(exc)}, 500)
            return
        self._json(public_asset(asset))

    def _import_clip(self, folder, body):
        """Imports a clip in the folder as _import_asset() does an upload."""
        path = resolve_video(folder, body.get("name"))
        if not path:
            self._json({"error": "That clip isn't there any more."}, 404)
            return
        try:
            with open(path, "rb") as f:
                asset = self.server.editor.import_asset(f, os.fstat(f.fileno()).st_size, os.path.basename(path))
        except ValueError as exc:
            self._json({"error": str(exc)}, 422)
            return
        except Exception as exc:
            log.exception("Importing a clip failed")
            self._json({"error": str(exc)}, 500)
            return
        self._json(public_asset(asset))

    def _automix(self, folder, body):
        """The master gain that takes the page's current mix to the target
        loudness (the page has already turned Level Out Audio on)."""
        clip, source = self._clip_and_source(folder, body.get("name"))
        if not clip:
            return
        editor = self.server.editor
        if not editor.ffmpeg:
            self._json({"error": "ffmpeg isn't available."}, 422)
            return
        info = editor.info(source)
        project = clip_edit.normalize_project(body.get("project"), info, editor.assets())
        if isinstance(body.get("solo"), list):
            project["solo"] = [i for i in body["solo"] if isinstance(i, int) and not isinstance(i, bool)]
        cmd = clip_edit.mix_loudness_command(editor.ffmpeg, source, project, info)
        result = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                                **clip_edit._no_window_kwargs())
        lufs = clip_edit.parse_integrated_lufs(result.stderr)
        if result.returncode != 0 or lufs is None:
            detail = result.stderr.strip().splitlines()[-1] if result.returncode != 0 and result.stderr.strip() else ""
            self._json({"error": "Couldn't measure the mix" + (f": {detail}" if detail else " - is it silent?")}, 422)
            return
        self._json({"lufs": round(lufs, 1), "master_db": clip_edit.auto_master_db(lufs)})

    def _make_captions(self, folder, body):
        clip, source = self._clip_and_source(folder, body.get("name"))
        if not clip:
            return
        editor = self.server.editor
        if not captions.supported():
            self._json({"error": "Captions can't be made on this system yet."}, 409)
            return
        if not editor.ffmpeg:
            self._json({"error": "ffmpeg isn't available."}, 422)
            return
        if editor.move_job.running():
            self._json({"error": "Wait for the clips to finish moving first."}, 409)
            return
        if editor.caption_job.running():
            self._json({"error": "Captions are already being made."}, 409)
            return
        info = editor.info(source)
        wanted = body.get("tracks") if isinstance(body.get("tracks"), list) else []
        indexes = sorted({i for i in wanted if isinstance(i, int) and not isinstance(i, bool)
                          and 0 <= i < len(info["audio"])})
        model = body.get("model") if body.get("model") in captions.MODELS else captions.DEFAULT_MODEL
        if not indexes:
            self._json({"error": "Pick a track to make captions from."}, 400)
            return
        project = editor.load_project(clip, info)
        self._json(editor.start_captions(clip, source, project, indexes, model, body.get("language")))

    def _export(self, folder, body):
        clip, source = self._clip_and_source(folder, body.get("name"))
        if not clip:
            return
        editor = self.server.editor
        missing = editor.missing_features()
        if missing:
            self._json({"error": "ClipEm's ffmpeg is too old to export edits - update ClipEm "
                                 f"(missing: {', '.join(missing)})."}, 409)
            return
        if editor.export_job.running():
            self._json({"error": "An export is already running."}, 409)
            return
        if editor.move_job.running():
            self._json({"error": "Clips are being moved - wait for that to finish first."}, 409)
            return
        saved = editor.load_project(clip, editor.info(source))
        if any(t.get("level") for t in saved["tracks"]) and not editor.can_level():
            self._json({"error": "A track is set to Level Out Audio, which needs a newer ffmpeg - update ClipEm "
                                 "or turn Level off."}, 409)
            return
        if saved.get("crop") and not editor.can_crop():
            self._json({"error": "This clip is cropped, which needs a newer ffmpeg - update ClipEm or "
                                 "remove the crop."}, 409)
            return
        if any(t.get("gate_db") is not None for t in saved["tracks"]) and not editor.can_gate():
            self._json({"error": "A track has the noise gate on, which needs a newer ffmpeg - update ClipEm "
                                 "or turn it off."}, 409)
            return
        if clip_edit.uses_layers(saved, editor.info(source)) and not editor.can_layer():
            self._json({"error": "Added tracks and picture fades need a newer ffmpeg - update ClipEm or undo "
                                 "them."}, 409)
            return
        if clip_edit.uses_channels(saved) and not editor.can_split_channels():
            self._json({"error": "Mono and left/right-only volume changes need a newer ffmpeg - update "
                                 "ClipEm or undo them."}, 409)
            return
        try:
            status = editor.start_export(folder, clip, source, body.get("preset"), body.get("custom"),
                                         body.get("out_name"), body.get("solo"), body.get("out_path"))
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
            return
        self._json(status)

    def _show_folder_of(self, clip_path):
        """Views the folder clip_path is in (Edit Now's clip): the clips
        folder, or that one for now. Returns the folder shown."""
        wanted = os.path.normcase(os.path.normpath(os.path.dirname(clip_path)))
        if wanted != os.path.normcase(os.path.normpath(self.server.current_folder())) and os.path.isdir(wanted):
            same = wanted == os.path.normcase(os.path.normpath(self.server.folder_fn()))
            self.server.folder_override = None if same else os.path.normpath(os.path.dirname(clip_path))
        return self.server.current_folder()

    def _set_clip_folder(self, body):
        """Makes path the folder OBS saves new clips to (the page's offer after
        Change folder) - as Settings > Clip Output does. Clips already saved
        stay where they are."""
        path = body.get("path")
        if not (isinstance(path, str) and os.path.isabs(path) and os.path.isdir(path)):
            self._json({"error": f"The folder {path} isn't there."}, 400)
            return
        path = os.path.normpath(path)
        if not os.access(path, os.W_OK):
            self._json({"error": f"ClipEm can't save clips to {path} (no permission)."}, 400)
            return
        result = obs_apply.save_obs_settings({"clip_folder": path}, {"clip_folder": obs_config.load_clip_folder()})
        log.info(f"Clips folder set to {path} from the editor ({result}).")
        if result == "applied" or result == "unchanged":
            self.server.folder_override = None  # it is the clips folder now
        self._json({"result": result, "folder": self.server.current_folder()})

    def _set_folder(self, body):
        """Views another folder's clips (until the editor closes); an empty
        path goes back to the clips folder."""
        path = body.get("path")
        if path and not (isinstance(path, str) and os.path.isabs(path) and os.path.isdir(path)):
            self._json({"error": f"The folder {path} isn't there."}, 400)
            return
        self.server.folder_override = os.path.normpath(path) if path else None
        self._json({"folder": self.server.current_folder(), "clip_folder": obs_config.load_clip_folder()})

    def _open_editor(self, folder, body):
        path = file_to_edit(folder, body.get("name"))
        if not path:
            self._json({"error": "That clip isn't there any more."}, 404)
            return
        editor = editor_install.external_editor()
        if not editor:
            self._json({"error": "No external editor is set - choose one in ClipEm's Settings."}, 400)
            return
        log.info(f"Opening {path} in {editor}")
        editor_install.open_in_editor(editor, path, log=log.info)
        self._json({"ok": True, "file": os.path.basename(path)})


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------

EDITOR_APP_DIR = os.path.join(SCRIPT_DIR, "editor-window")
EDITOR_PROFILE_DIR = os.path.join(CACHE_DIR, "editor-window-profile")
# The window's app id on Linux - package.json's desktopName in EDITOR_APP_DIR.
DESKTOP_ID = "clipem-editor"


def ensure_app_desktop_entry(directory=None):
    """Linux taskbars take a window's icon from the desktop entry named after
    its app id. It's also the editor's own menu entry (autostart.py), rewritten if this install has
    moved, and the entries older versions wrote for browser --app windows
    (chrome-127.0.0.1__clipem-editor_-Default.desktop...) are removed."""
    directory = directory or applications_dir()
    path = os.path.join(directory, DESKTOP_ID + ".desktop")
    try:
        for name in os.listdir(directory):
            if name.endswith(f"-127.0.0.1__{LAUNCH_PATH}_-Default.desktop"):
                os.remove(os.path.join(directory, name))
    except OSError:
        pass
    try:
        return write_window_desktop_entry(DESKTOP_ID + ".desktop", editor_desktop_entry(), directory)
    except OSError as exc:
        log.warning(f"Couldn't write {path} for the editor's taskbar icon: {exc}")
        return None


def window_command(exe, system=None):
    """ClipEm's Electron running its editor-window app, at window_env()'s url."""
    system = system or _SYSTEM
    icon = LAUNCH_FILES["icon.ico" if system == "Windows" else "icon.png"]
    cmd = [exe, EDITOR_APP_DIR, f"--clipem-profile={EDITOR_PROFILE_DIR}", f"--clipem-icon={icon}"]
    if system == "Linux" and editor_window.linux_needs_no_sandbox(os.path.dirname(exe)):
        cmd.append("--no-sandbox")
    return cmd


def window_env(url):
    """Its environment. The url is in here and not on the command line, which
    other users can read: its token lets whoever has it use the editor."""
    env = dict(os.environ, CLIPEM_EDITOR_URL=url)
    # Set when started from inside another Electron app (e.g. a VS Code
    # terminal) - it would run Electron as plain Node, with no window.
    env.pop("ELECTRON_RUN_AS_NODE", None)
    return env


def ensure_window_runtime():
    """The editor window's executable, downloading it first (a pinned,
    signed-manifest-verified Electron - see Installer/editor_window.py) if
    Setup didn't install it. None if that fails."""
    if editor_window.installed():
        return editor_window.exe_path()
    log.info("The editor window isn't installed - downloading it now.")
    try:
        entry = editor_window.install(obs_install.fetch_verified, log=log.info)
        obs_install.record_installed_sha256(editor_window.SHA256_COMPONENT, entry)
        obs_install.record_local_checksums([editor_window.runtime_dir()], "editor window", log=log.info)
    except Exception as exc:
        log.error(f"Couldn't install the editor window: {exc}")
        return None
    return editor_window.exe_path()


# The window this process is showing, so quit_editor() can close it.
_window = {"proc": None}
_quitting = threading.Event()


def _start_window(exe, url, wait):
    if _SYSTEM == "Linux":
        ensure_app_desktop_entry()
    os.makedirs(EDITOR_PROFILE_DIR, exist_ok=True)
    kwargs = {"creationflags": 0x08000000} if _SYSTEM == "Windows" else {}
    cmd = window_command(exe)
    if wait:
        # The window serving this process's page closes if this process dies
        # without closing it (killed, or a lost terminal's SIGHUP).
        cmd.append(f"--clipem-parent-pid={os.getpid()}")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env=window_env(url), **kwargs)
    if wait:
        _window["proc"] = proc
        if _quitting.is_set():  # quit while it was starting
            proc.terminate()
        proc.wait()


def quit_editor(server):
    """Cancels any export and closes the window - main() then returns."""
    if _quitting.is_set():
        return
    _quitting.set()
    log.info("Closing the clip editor (ClipEm is quitting).")
    server.editor.export_job.cancel()
    server.editor.caption_job.cancel()
    proc = _window["proc"]
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def open_window(url):
    """Shows url in ClipEm's own editor window until it's closed. Returns
    False if the window can't be shown (its runtime couldn't be installed)."""
    exe = ensure_window_runtime()
    if not exe:
        return False
    log.info("Opening the clip editor window.")
    _start_window(exe, url, wait=True)
    return True


def reopen_existing():
    """Another clip editor is running: bring its window to the front (the
    window's own single-instance lock hands this launch over to it)."""
    try:
        with open(URL_PATH, "r", encoding="utf-8") as f:
            url = f.read().strip()
    except OSError:
        return
    if editor_window.installed():
        _start_window(editor_window.exe_path(), url, wait=False)


def show_open_error():
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("ClipEm Editor", "The clip editor couldn't open: its window isn't installed, and "
                                              "downloading it failed. Check your internet connection and try again.")
        root.destroy()
    except Exception as exc:
        log.warning(f"Couldn't show why the editor didn't open: {exc}")


def parent_pid_from_args(argv):
    """The tray widget passes --parent-pid <its pid> when it opens this."""
    if "--parent-pid" in argv:
        index = argv.index("--parent-pid")
        if index + 1 < len(argv) and argv[index + 1].isdigit():
            return int(argv[index + 1])
    return None


def remove_leftovers(clip_folder):
    """What an editor that crashed or was killed left: frames drawn for an
    export, and a delete's undo (hard links of files that are in the trash).
    Only with the editor's lock held, so none of it is in use."""
    for pattern in ("input-overlay-*", "captions-????????", os.path.join("edits", "undo-*")):
        for path in glob.glob(os.path.join(glob.escape(CACHE_DIR), pattern)):
            if os.path.isdir(path) and not os.path.islink(path):
                if clip_folder and os.path.basename(path).startswith("undo-"):
                    _remove_external_undo_links(path, clip_folder)
                shutil.rmtree(path, ignore_errors=True)


def main():
    setup_logging("clip_browser")
    parent_pid = parent_pid_from_args(sys.argv[1:])
    exit_with_parent(parent_pid)
    if not acquire_instance_lock(LOCK_PATH):
        log.info("Clip editor already open; showing it again.")
        reopen_existing()
        return
    # The editor lock ensures no active job is using these temporary recordings.
    shutil.rmtree(CAPTIONS_WORK_DIR, ignore_errors=True)
    remove_leftovers(obs_config.load_clip_folder())
    server = ClipBrowserServer(obs_config.load_clip_folder)
    server.on_quit = lambda: quit_editor(server)
    if _SYSTEM != "Windows":
        # Terminated (the tray widget's fallback, or exit_with_parent):
        # close the window and stop the export rather than orphaning them.
        for signum in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(signum, lambda _sig, _frame: threading.Thread(
                target=quit_editor, args=(server,), daemon=True).start())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=server.editor.prune_assets, args=(asset_keep_days(),), daemon=True).start()
    threading.Thread(target=server.editor.prune_caches, daemon=True).start()
    threading.Thread(target=lambda: server.thumbnailer.prune(server.current_folder()), daemon=True).start()
    write_text_atomic(URL_PATH, server.launch_url)
    log.info(f"Clip editor serving {obs_config.load_clip_folder()}")
    try:
        opened = open_window(server.launch_url)
    finally:
        server.editor.export_job.cancel()  # its ffmpeg would outlive us
        server.editor.caption_job.shutdown()
        server.shutdown()
        try:
            with open(URL_PATH, "r", encoding="utf-8") as f:
                ours = f.read().strip() == server.launch_url
            if ours:  # not a newer editor's, after this one was slow to close
                os.remove(URL_PATH)
        except OSError:
            pass
        release_instance_lock(LOCK_PATH)
    if not opened:
        if parent_pid is None:  # opened from the menu; else the tray widget tells the user
            show_open_error()
        sys.exit(1)


if __name__ == "__main__":
    main()
