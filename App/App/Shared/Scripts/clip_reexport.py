"""
Post-processes every saved replay-buffer clip, in a background thread:

1. Split audio tracks (split_tracks_enabled): the replay buffer records 3
   audio tracks (see setup.save_split_tracks) - this copies all of them,
   losslessly and always in the same order, into "<clip>-tracks.mkv" with
   each track named (Mix, Mic, Desktop), and strips the clip itself back to
   track 1, the full mix, so it plays the same everywhere. Where the tray
   widget records the apps too (tray_tracks_enabled), it does all of this
   itself, adding their tracks, and this script leaves the clip to it -
   unless the tray hasn't claimed it CLAIM_WAIT_SECONDS later (see
   clip_claim.py: it was disconnected, restarting or not running), when
   this script finishes it without the app tracks.
2. Post-clip saves (see clip_post.py): split into the clip and its
   "-extra.mkv" before anything else - the clip then gets its smaller copy.
3. Smaller copy (reexport_enabled): the last `crop_seconds` of the clip,
   re-encoded to H.264/AAC MP4 at the bitrate that lands it near
   `target_mb` - sized for upload limits (e.g. Discord's 20 MB). The
   full-quality clip is never re-encoded.

Settings (set by ClipEm's setup wizard, editable in OBS's Tools > Scripts):
  split_tracks_enabled, tray_tracks_enabled, reexport_enabled, target_mb,
  crop_seconds

Uses the ffmpeg ClipEm installs (App/Windows/ffmpeg or App/Linux/ffmpeg,
built from official source by Dev/build/build-ffmpeg.sh), falling back to one on
PATH (macOS). Encoding runs in a background thread at low CPU priority so it
never stalls OBS or the game being recorded.
"""

import os
import platform
import shutil
import subprocess  # noqa: F401 - tests patch clip_tracks' subprocess.run through this name
import sys
import threading
import time

import obspython as obs

# clip_tracks.py sits next to this script; OBS runs scripts with their folder
# on the path, but not everything that loads this one does.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clip_claim  # noqa: E402 - next to this script too
import clip_naming  # noqa: E402
import clip_post  # noqa: E402
from clip_tracks import (  # noqa: F401 - the rest are this script's public names
    AUDIO_BITRATE_KBPS,
    DEFAULT_CROP_SECONDS,
    DEFAULT_TARGET_MB,
    FIRST_APP_TRACK,
    FIXED_TRACK_TITLES,
    KBIT_PER_MB,
    MIN_VIDEO_BITRATE_KBPS,
    OUTPUT_SUFFIX,
    SILENCE_MAX_DB,
    SIZE_HEADROOM,
    TRACKS_SUFFIX,
    build_command,
    build_split_command,
    build_strip_command,
    low_priority_kwargs,
    output_path_for,
    peak_db,
    reexport,
    run_to,
    silent_app_tracks,
    track_pcm_command,
    track_titles,
    tracks_path_for,
    video_bitrate_kbps,
)

_SYSTEM = platform.system()

# This script's own folder (App/Shared/Scripts). Not OBS's script_path(),
# which OBS injects into the script's module rather than obspython.
SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))

split_tracks_enabled = False
tray_tracks_enabled = False
reexport_enabled = False
target_mb = DEFAULT_TARGET_MB
crop_seconds = DEFAULT_CROP_SECONDS


def find_ffmpeg(scripts_dir):
    app_dir = os.path.dirname(os.path.dirname(os.path.abspath(scripts_dir)))
    exe = "ffmpeg.exe" if _SYSTEM == "Windows" else "ffmpeg"
    platform_dir = {"Windows": "Windows", "Linux": "Linux", "Darwin": "macOS"}.get(_SYSTEM, "")
    bundled = os.path.join(app_dir, platform_dir, "ffmpeg", "bin", exe)
    if os.path.isfile(bundled):
        return bundled
    return shutil.which("ffmpeg")


def split_tracks(ffmpeg, clip_path, app_labels, log, suffix=TRACKS_SUFFIX):
    """Writes the "-tracks.mkv" copy, then strips the clip to the mix. The
    clip keeps every track if the copy couldn't be made."""
    out_path = tracks_path_for(clip_path, suffix)
    titles = track_titles(app_labels, silent_app_tracks(ffmpeg, clip_path, app_labels, log))
    if not run_to(lambda partial: build_split_command(ffmpeg, clip_path, partial, titles),
                   out_path, f"splitting the audio tracks of {clip_path}", log):
        return None
    log(f"saved {out_path} (tracks: {', '.join(titles)})")
    # The .partial sits next to the clip, so os.replace over it is atomic
    # (build_strip_command names the container, which ".partial" hides).
    if not run_to(lambda partial: build_strip_command(ffmpeg, clip_path, partial),
                   clip_path, f"stripping {clip_path} to the mixed track", log):
        log(f"{clip_path} still has every audio track")
    return out_path


def process_clip(ffmpeg, clip_path, options, log):
    """Everything for one saved clip, one step after another - the steps
    read the clip the step before may have replaced. options["naming"]:
    clip_naming's settings (the defaults if missing)."""
    naming = options.get("naming") or clip_naming.DEFAULTS
    if options.get("split_tracks"):
        split_tracks(ffmpeg, clip_path, options.get("app_labels", ()), log, clip_naming.suffix(naming, "tracks"))
    if options.get("reexport"):
        reexport(ffmpeg, clip_path, options["target_mb"], options["crop_seconds"], log, clip_naming.suffix(naming, "small"))


def finish_unclaimed(clip_path, post_state, naming, wait_seconds=None):
    """With the tray finishing clips: waits for it to claim clip_path, and
    finishes the clip here if it doesn't (without app tracks). Runs on a
    background thread."""
    time.sleep(clip_claim.CLAIM_WAIT_SECONDS if wait_seconds is None else wait_seconds)
    if not clip_claim.claim(clip_path, "obs"):
        return  # the tray has it
    if not os.path.isfile(clip_path):
        _log(f"saved clip {clip_path} is gone - nothing to finish")
        return
    _log(f"the ClipEm tray didn't pick up {os.path.basename(clip_path)} (not running or not connected to OBS) "
         "- finishing it here, without app tracks")
    ffmpeg = find_ffmpeg(SCRIPTS_DIR)
    if post_state is not None:
        if not ffmpeg:
            _log("no ffmpeg found (re-run ClipEm Setup to install it) - the clip keeps its post-clip seconds")
            clip_claim.note(clip_path, clip_path, clip_claim.DONE)
            return
        finish_post_save(ffmpeg, clip_path, post_state, {"naming": naming, "reexport": reexport_enabled,
                                                        "target_mb": target_mb, "crop_seconds": crop_seconds})
        return
    saved_path = clip_path
    with _naming_lock:
        clip_path = clip_naming.rename_clip(clip_path, naming, log=_log)
    clip_claim.note(saved_path, clip_path, clip_claim.NAMED)
    try:
        if not ffmpeg:
            _log("no ffmpeg found (re-run ClipEm Setup to install it) - skipping")
            return
        process_clip(ffmpeg, clip_path, {"split_tracks": split_tracks_enabled, "app_labels": [],
                                         "reexport": reexport_enabled, "target_mb": target_mb,
                                         "crop_seconds": crop_seconds, "naming": naming}, _log)
    finally:
        clip_claim.note(saved_path, clip_path, clip_claim.DONE)


def finish_post_save(ffmpeg, clip_path, state, options):
    saved_path = clip_path
    try:
        result = clip_post.finish_post_save(ffmpeg, clip_path, state, options, _log)
        if isinstance(result, tuple) and result and result[0]:
            clip_path = result[0]
    except Exception as exc:
        _log(f"finishing the post-clip save {clip_path} failed: {exc}")
        clip_path = (clip_claim.status(saved_path) or {}).get("clip", clip_path)
    clip_claim.note(saved_path, clip_path, clip_claim.DONE)


# ---------------------------------------------------------------------------
# OBS script API
# ---------------------------------------------------------------------------

def script_description():
    return (
        "Saves a copy of every replay-buffer clip with each audio track kept "
        f"separate (\"{TRACKS_SUFFIX}.mkv\"), and/or a smaller copy "
        f"(\"{OUTPUT_SUFFIX}.mp4\"), cropped to the last N seconds and sized for "
        "upload limits such as Discord's."
    )


def script_properties():
    props = obs.obs_properties_create()
    obs.obs_properties_add_bool(
        props, "split_tracks_enabled", "Save a copy with every audio track (\"-tracks.mkv\")"
    )
    obs.obs_properties_add_bool(props, "reexport_enabled", "Save a smaller copy of each clip")
    obs.obs_properties_add_float(props, "target_mb", "Target file size (MB)", 1.0, 2000.0, 0.5)
    obs.obs_properties_add_int(props, "crop_seconds", "Keep the last N seconds", 1, 3600, 1)
    return props


def script_defaults(settings):
    obs.obs_data_set_default_bool(settings, "split_tracks_enabled", False)
    obs.obs_data_set_default_bool(settings, "tray_tracks_enabled", False)
    obs.obs_data_set_default_bool(settings, "reexport_enabled", False)
    obs.obs_data_set_default_double(settings, "target_mb", DEFAULT_TARGET_MB)
    obs.obs_data_set_default_int(settings, "crop_seconds", DEFAULT_CROP_SECONDS)


def script_update(settings):
    global split_tracks_enabled, tray_tracks_enabled, reexport_enabled, target_mb, crop_seconds
    split_tracks_enabled = obs.obs_data_get_bool(settings, "split_tracks_enabled")
    tray_tracks_enabled = obs.obs_data_get_bool(settings, "tray_tracks_enabled")
    reexport_enabled = obs.obs_data_get_bool(settings, "reexport_enabled")
    target_mb = obs.obs_data_get_double(settings, "target_mb")
    crop_seconds = obs.obs_data_get_int(settings, "crop_seconds")


def script_load(settings):
    obs.obs_frontend_add_event_callback(on_event)


def script_unload():
    obs.obs_frontend_remove_event_callback(on_event)


def _log(message):
    obs.script_log(obs.LOG_INFO, f"clip_reexport: {message}")


def on_event(event):
    if event != obs.OBS_FRONTEND_EVENT_REPLAY_BUFFER_SAVED:
        return
    clip_path = obs.obs_frontend_get_last_replay()
    if not clip_path or not os.path.isfile(clip_path):
        _log(f"saved clip not found ({clip_path!r}) - skipping")
        return
    # Read each time: Settings changes it while OBS runs. The post-clip state
    # now, too: the next press replaces it.
    naming = clip_naming.load()
    post_state = clip_post.read_state(clip_path=clip_path)
    if tray_tracks_enabled:
        # The tray widget records the app tracks and finishes the clip -
        # naming it too (tray-widget/tray_tracks.py); two writers would race
        # on it, so this only steps in if the tray never claims it.
        threading.Thread(target=finish_unclaimed, args=(clip_path, post_state, naming), daemon=True).start()
        return
    if post_state is not None:
        ffmpeg = find_ffmpeg(SCRIPTS_DIR)
        if not ffmpeg:
            _log("no ffmpeg found (re-run ClipEm Setup to install it) - the clip keeps its post-clip seconds")
            clip_claim.note(clip_path, clip_path, clip_claim.DONE)
            return
        options = {"naming": naming, "reexport": reexport_enabled, "target_mb": target_mb,
                   "crop_seconds": crop_seconds}
        threading.Thread(target=finish_post_save, args=(ffmpeg, clip_path, post_state, options), daemon=True).start()
        return
    options = {
        "split_tracks": split_tracks_enabled,
        "app_labels": [],
        "reexport": reexport_enabled,
        "target_mb": target_mb,
        "crop_seconds": crop_seconds,
        "naming": naming,
    }
    # Not on this thread (OBS's own): on Windows the rename waits for the
    # clip editor to let go of the new clip - up to replace_file.WAIT_SECONDS.
    threading.Thread(target=finish_saved, args=(clip_path, options), daemon=True).start()


# One clip named at a time: the next number counts the names already there.
_naming_lock = threading.Lock()


def finish_saved(clip_path, options):
    """Names a saved clip, then makes its copies. Runs on a background thread."""
    saved_path = clip_path
    with _naming_lock:
        clip_path = clip_naming.rename_clip(clip_path, options["naming"], log=_log)
    clip_claim.note(saved_path, clip_path, clip_claim.NAMED)
    try:
        if not (options["split_tracks"] or options["reexport"]):
            return
        ffmpeg = find_ffmpeg(SCRIPTS_DIR)
        if not ffmpeg:
            _log("no ffmpeg found (re-run ClipEm Setup to install it) - skipping")
            return
        process_clip(ffmpeg, clip_path, options, _log)
    finally:
        clip_claim.note(saved_path, clip_path, clip_claim.DONE)
