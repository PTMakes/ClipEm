"""Finishes every saved clip when the tray widget records the app tracks (see
obs_config's notes on app_tracks.json) - the work Scripts/clip_reexport.py
does inside OBS when it doesn't:

1. "<clip>-tracks.mkv": the clip's own tracks (Mix, Mic, Desktop) plus one
   track for every app that made sound during the clip, each cut from what
   the tray recorded and lined up with the clip (track_align.py), named
   after the app.
2. The clip itself is stripped back to the mix, so it plays the same everywhere.
3. The smaller copy, if that's on.

A post-clip save (Scripts/clip_post.py) is split into the clip and its
"-extra.mkv" instead, the app tracks going into the extra file.

OBS tells the tray a clip was saved over obs-websocket (ReplayBufferSaved) -
the snapshot of the recorded audio is taken right then, before the rings move
on; the rest runs on a worker thread at low priority. The clip is claimed
first (Scripts/clip_claim.py): a clip saved while the tray wasn't connected
is finished by the OBS script instead, and one it already took is left to it.
"""

import datetime
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import clip_edit
import input_capture
import obs_config
import track_align
from app_recorder import RATE, Snapshot
from clipem_common import APP_DIR, pid_alive

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Scripts"))
import clip_claim  # noqa: E402 - Scripts/clip_claim.py, shared with the OBS script
import clip_naming  # noqa: E402 - Scripts/clip_naming.py, shared with the OBS script
import clip_post  # noqa: E402 - Scripts/clip_post.py, shared with the OBS script
import clip_tracks  # noqa: E402 - Scripts/clip_tracks.py, shared with the OBS script

log = logging.getLogger("tray")

# How much recorded sound is taken either side of where the clip should be,
# to find where it really is in.
WINDOW_MARGIN_SECONDS = 3.0
SEARCH_SECONDS = 2.5
# The clip ends this long before OBS says it was saved (the file is written,
# then announced).
EVENT_LATENCY_SECONDS = 0.4
# Matches this good or better are believed; below it the tracks go where the
# clock says (a track's own match is only used when it's clearly there).
MIN_SCORE = 0.15
MIN_TRACK_SCORE = 0.3
TRACK_SPAN_MS = 60
# ...and has to be clearly better than where the others are: OBS's own app
# tracks sit a few dozen ms off its Desktop track too, and a sharp match
# there is the truth, while a flat one is noise.
TRACK_BETTER_BY = 0.05
DESKTOP_TRACK = len(clip_tracks.FIXED_TRACK_TITLES) - 1  # index of the Desktop track in the clip
ANALYSIS_RATE = 8000


def find_ffmpeg():
    exe, platform_dir = {"win32": ("ffmpeg.exe", "Windows"), "linux": ("ffmpeg", "Linux")}.get(
        sys.platform, ("ffmpeg", "macOS"))
    bundled = os.path.join(APP_DIR, platform_dir, "ffmpeg", "bin", exe)
    return bundled if os.path.isfile(bundled) else shutil.which("ffmpeg")


def desktop_pcm_command(ffmpeg, clip_path, rate=ANALYSIS_RATE):
    """The clip's Desktop track as mono 16-bit PCM on stdout."""
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", clip_path,
            "-map", f"0:a:{DESKTOP_TRACK}", "-ac", "1", "-ar", str(rate), "-f", "s16le", "pipe:1"]


def align_tracks(snapshot, track_ids, clip_env, duration, log=log.info, on_shift=None):
    """Where each app's sound for the clip starts, from the snapshot of
    what the tray recorded: {app key: (start frame, silent)}. clip_env: the
    clip's Desktop envelope (track_align). on_shift(seconds): called with how
    much later than the clock says the clip really is, when its sound says so."""
    count = round(duration * RATE)
    nominal_start = snapshot.end_frame - round(EVENT_LATENCY_SECONDS * RATE) - count
    margin = round(WINDOW_MARGIN_SECONDS * RATE)
    window_start = nominal_start - margin
    window_end = nominal_start + count + margin
    envelopes = {
        track_id: track_align.stereo_envelope(snapshot.window(track_id, window_start, window_end), RATE)
        for track_id in track_ids
    }
    nominal = round(WINDOW_MARGIN_SECONDS * track_align.ENV_RATE)
    lag, score = nominal, 0.0
    total = track_align.add_envelopes(envelopes.values())
    if total and clip_env and not track_align.is_silent(total, RATE // track_align.ENV_RATE):
        found, score = track_align.locate(clip_env, total, nominal, round(SEARCH_SECONDS * track_align.ENV_RATE))
        if score >= MIN_SCORE:
            lag = found
    if score >= MIN_SCORE:
        log(f"app tracks line up with the clip {lag - nominal:+d} ms from where the clock puts them "
            f"(match {score:.2f})")
        if on_shift is not None:
            on_shift((lag - nominal) / track_align.ENV_RATE)
    else:
        log("app tracks couldn't be matched to the clip's sound (quiet clip?) - using the clock")

    clip_length = round(duration * track_align.ENV_RATE)
    starts = {}
    for track_id, env in envelopes.items():
        quiet = track_align.is_silent(env[lag:lag + clip_length], RATE // track_align.ENV_RATE)
        track_lag = lag
        if not quiet and score >= MIN_SCORE:
            found, track_score, score_at_lag = track_align.refine(clip_env, env, lag, TRACK_SPAN_MS)
            if track_score >= MIN_TRACK_SCORE and track_score >= score_at_lag + TRACK_BETTER_BY:
                track_lag = found
        starts[track_id] = (window_start + track_lag * RATE // track_align.ENV_RATE, quiet)
    return starts


def finish_clip(clip_path, snapshot, ffmpeg, options, log=log.info, run=subprocess.run):
    """Everything for one saved clip. options: {"reexport", "target_mb",
    "crop_seconds", "naming"} (naming: clip_naming's settings)."""
    naming = options.get("naming") or clip_naming.DEFAULTS
    info = clip_edit.probe(ffmpeg, clip_path)
    duration = info["duration"]
    if len(info["audio"]) < len(clip_tracks.FIXED_TRACK_TITLES):
        log(f"{clip_path} has {len(info['audio'])} audio track(s), not "
            f"{len(clip_tracks.FIXED_TRACK_TITLES)} - Split audio tracks wasn't on when it was recorded; "
            "leaving it alone")
    else:
        starts = app_track_starts(clip_path, snapshot, duration, ffmpeg, log, run,
                                  on_shift=lambda shift: line_up_inputs(clip_path, naming, shift, log))
        split_tracks(clip_path, snapshot, starts, duration, ffmpeg, log, clip_naming.suffix(naming, "tracks"))
    if options.get("reexport"):
        clip_tracks.reexport(ffmpeg, clip_path, options["target_mb"], options["crop_seconds"], log,
                             clip_naming.suffix(naming, "small"))


def _resume_post_clip(clip_path, ffmpeg, naming, post_state, original, log):
    extra = clip_naming.extra_path(clip_path, naming)
    has_extra = os.path.isfile(extra)
    if original and clip_claim.file_version(clip_path) != original:
        # Cut already published. Replacing it again changes the editor's
        # project key. Never cut a replacement file or rebuild a lost extra from it.
        return has_extra
    info = clip_edit.probe(ffmpeg, clip_path)
    mark, start = clip_post.span(info["duration"], post_state)
    if not has_extra:
        if not clip_post.make_extra(ffmpeg, clip_path, extra, len(info["audio"]), mark, post_state, log):
            return False
    elif not original:
        # Older notes have no file version. The extra holds the full save
        # and its press time, even if the primary has been shortened.
        full = clip_edit.probe(ffmpeg, extra)
        if info["duration"] < full["duration"] - 0.1:
            return True
        if full.get("mark") is not None:
            mark = full["mark"]
            start = max(0, mark - float(post_state["clip_seconds"]))
    return clip_tracks.run_to(lambda partial: clip_post.build_cut_command(
        ffmpeg, clip_path, partial, start, mark, clip_path), clip_path, f"cutting {clip_path} to the clip", log)


def finish_interrupted(clip_path, ffmpeg, options, log=log.info, post_state=None, original=None):
    """Resume only missing steps. Published copies can include irreplaceable app audio."""
    naming = options.get("naming") or clip_naming.DEFAULTS
    if post_state is not None:
        if not _resume_post_clip(clip_path, ffmpeg, naming, post_state, original, log):
            return False
    else:
        tracks = clip_naming.suffix(naming, "tracks")
        info = clip_edit.probe(ffmpeg, clip_path)
        if os.path.isfile(clip_tracks.tracks_path_for(clip_path, tracks)):
            if len(info["audio"]) > 1 and not clip_tracks.run_to(
                    lambda partial: clip_tracks.build_strip_command(ffmpeg, clip_path, partial),
                    clip_path, f"stripping {clip_path} to the mixed track", log):
                return False
        elif len(info["audio"]) >= len(clip_tracks.FIXED_TRACK_TITLES):
            if not split_tracks(clip_path, Snapshot(0, 0, {}), {}, info["duration"], ffmpeg, log, tracks):
                return False

    small = clip_naming.suffix(naming, "small")
    if options.get("reexport") and not os.path.isfile(clip_tracks.output_path_for(clip_path, small)):
        return bool(clip_tracks.reexport(ffmpeg, clip_path, options["target_mb"], options["crop_seconds"], log, small))
    return True


def line_up_inputs(clip_path, naming, shift, log=log.info):
    """The clip's input file (input_capture), lined up by its sound too: it
    was saved with the same clock guess (both snapshots are taken as OBS's
    save event comes in)."""
    path = clip_naming.find_inputs(clip_path, naming)
    if path and input_capture.correct_latency(path, shift):
        log(f"lined {os.path.basename(path)} up with the clip ({shift * 1000:+.0f} ms)")


def app_track_starts(clip_path, snapshot, duration, ffmpeg, log=log.info, run=subprocess.run, on_shift=None):
    """align_tracks() for a saved clip, from its Desktop track."""
    clip_env = None
    try:
        result = run(desktop_pcm_command(ffmpeg, clip_path), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                     **clip_tracks.low_priority_kwargs())
        if result.returncode == 0:
            clip_env = track_align.mono_envelope(result.stdout, ANALYSIS_RATE)
    except Exception as exc:
        log(f"couldn't read the clip's Desktop track ({exc}) - lining the app tracks up by the clock")
    return align_tracks(snapshot, list(snapshot.tracks), clip_env, duration, log, on_shift)


def finish_post_save(save_path, snapshot, state, ffmpeg, options, log=log.info, run=subprocess.run):
    """A post-clip save: clip_post.finish_post_save(), with a track for every
    app heard in the whole save in the "-extra.mkv"."""
    info = clip_edit.probe(ffmpeg, save_path)
    duration = info["duration"]
    with tempfile.TemporaryDirectory(prefix="clipem-tracks-") as temp:
        app_tracks = []
        if len(info["audio"]) >= len(clip_tracks.FIXED_TRACK_TITLES) and snapshot.tracks:
            starts = app_track_starts(save_path, snapshot, duration, ffmpeg, log, run)
            heard = [key for key in snapshot.tracks if not starts[key][1]]
            count = round(duration * RATE)
            for number, (key, title) in enumerate(zip(heard, track_titles(snapshot, heard), strict=True)):
                path = os.path.join(temp, f"{number}.mov")
                clip_tracks.write_pcm_mov(path, snapshot.window(key, starts[key][0], starts[key][0] + count))
                app_tracks.append((title, path))
        return clip_post.finish_post_save(ffmpeg, save_path, state, options, log, app_tracks=app_tracks, run=run)


def track_titles(snapshot, heard):
    """Titles for the apps in `heard` (keys, in order): the app's name, with
    a number added to a name already used."""
    titles, used = [], {}
    for key in heard:
        name = snapshot.labels.get(key) or key
        used[name] = used.get(name, 0) + 1
        titles.append(name if used[name] == 1 else f"{name} {used[name]}")
    return titles


def split_tracks(clip_path, snapshot, starts, duration, ffmpeg, log, suffix=clip_tracks.TRACKS_SUFFIX):
    """Writes the "-tracks.mkv" - the clip's three tracks, then a track for
    each app heard during the clip - and strips the clip to the mix. The clip
    keeps every track if the copy couldn't be made."""
    out_path = clip_tracks.tracks_path_for(clip_path, suffix)
    count = round(duration * RATE)
    heard = [key for key in snapshot.tracks if not starts[key][1]]
    titles = list(clip_tracks.FIXED_TRACK_TITLES) + track_titles(snapshot, heard)
    with tempfile.TemporaryDirectory(prefix="clipem-tracks-") as temp:
        pcm_paths = []
        for number, key in enumerate(heard):
            start = starts[key][0]
            path = os.path.join(temp, f"{number}.mov")
            clip_tracks.write_pcm_mov(path, snapshot.window(key, start, start + count))
            pcm_paths.append(path)
        if not clip_tracks.run_to(
                lambda partial: clip_tracks.build_tray_split_command(ffmpeg, clip_path, partial, titles, pcm_paths),
                out_path, f"splitting the audio tracks of {clip_path}", log):
            return None
    log(f"saved {out_path} (tracks: {', '.join(titles)})")
    # The .partial sits next to the clip, so os.replace over it is atomic
    # (build_strip_command names the container, which ".partial" hides).
    if not clip_tracks.run_to(lambda partial: clip_tracks.build_strip_command(ffmpeg, clip_path, partial),
                              clip_path, f"stripping {clip_path} to the mixed track", log):
        log(f"{clip_path} still has every audio track")
        return None
    return out_path


def _number(value, default, kind):
    try:
        number = kind(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def finish_options():
    """The OBS script's settings for finishing clips - its defaults for any
    that are missing or garbled (a clip is never left unfinished over one)."""
    try:
        settings = obs_config.load_clip_script_settings()
    except Exception:
        log.exception("Couldn't read the clip script's settings - using the defaults")
        settings = {}
    settings = settings if isinstance(settings, dict) else {}
    return {
        "reexport": bool(settings.get("reexport_enabled")),
        "target_mb": _number(settings.get("target_mb"), clip_tracks.DEFAULT_TARGET_MB, float),
        "crop_seconds": _number(settings.get("crop_seconds"), clip_tracks.DEFAULT_CROP_SECONDS, int),
        "naming": clip_naming.load(),
    }


class ClipFinisher:
    """Hooks the tray up to OBS's ReplayBufferSaved event."""

    def __init__(self, recorder, enabled=lambda: obs_config.load_tray_tracks()
                 and obs_config.app_capture_supported(), claim=clip_claim.claim):
        self._recorder = recorder
        self._enabled = enabled
        self._claim = claim
        self._workers = []

    def on_replay_saved(self, event):
        """Runs on the websocket's thread: only takes the snapshot, which has
        to be now, and hands the rest to a worker."""
        try:
            if not self._enabled():
                return
            clip_path = (event or {}).get("savedReplayPath")
            if not clip_path:
                return
            # Everything that could fail first: once claimed, the OBS script won't finish it.
            options = finish_options()
            snapshot = self._recorder.snapshot()
            post_state = clip_post.read_state(clip_path=clip_path)  # now: the next press replaces it
            recovery = {"options": options, "post_state": post_state}
            if not self._claim(clip_path, "tray", recovery=recovery):
                log.warning(f"{clip_path} was already taken by ClipEm's OBS script - leaving it to it.")
                return
        except Exception:
            log.exception("Couldn't start finishing the saved clip - leaving it to ClipEm's OBS script")
            return
        self._start(self._finish, clip_path, snapshot, options, post_state)

    def _start(self, target, *args):
        worker = threading.Thread(target=target, args=args, daemon=True)
        self._workers = [w for w in self._workers if w.is_alive()] + [worker]
        worker.start()

    def wait(self, timeout_seconds):
        """Lets the clips being finished get done, for as long as this. False
        if one still wasn't: resume_unfinished() sees to it at the next start."""
        deadline = time.monotonic() + timeout_seconds
        for worker in self._workers:
            worker.join(max(0.0, deadline - time.monotonic()))
        return not any(worker.is_alive() for worker in self._workers)

    def resume_unfinished(self, alive=pid_alive):
        """Finishes the clips the last tray widget was closed in the middle
        of. What the apps sounded like went with it, so they get no tracks."""
        try:
            left = clip_claim.unfinished("tray", alive)
        except Exception:
            log.exception("Couldn't look for clips that weren't finished")
            return
        if left:
            self._start(self._resume, left)

    def _resume(self, saved_paths):
        for saved_path in saved_paths:
            named = clip_claim.status(saved_path)
            if named and named["stage"] == clip_claim.DONE:
                continue
            clip_path = (named or {}).get("clip", saved_path)
            try:
                ffmpeg = find_ffmpeg()
                if not ffmpeg or not os.path.isfile(clip_path):
                    continue
                log.info(f"{clip_path} wasn't finished when ClipEm closed - finishing it now, without app tracks.")
                recovery = clip_claim.recovery_for(saved_path)
                if recovery is None:  # older claims only recorded the pid
                    options = finish_options()
                    post_state = clip_post.read_state(now=os.path.getmtime(clip_path), clip_path=saved_path)
                else:
                    options, post_state = recovery["options"], recovery["post_state"]
                if not named:
                    pressed = datetime.datetime.fromtimestamp(float(post_state["pressed_at"])) if post_state else None
                    clip_path = clip_naming.rename_clip(clip_path, options["naming"], now=pressed, log=log.info)
                    clip_claim.note(saved_path, clip_path, clip_claim.NAMED)
                original = named and named.get("original")
                if finish_interrupted(clip_path, ffmpeg, options, log.info, post_state, original):
                    clip_claim.note(saved_path, clip_path, clip_claim.DONE)
            except Exception:
                log.exception(f"Finishing {clip_path} failed")

    @staticmethod
    def _finish(clip_path, snapshot, options, post_state=None):
        saved_path = clip_path
        try:
            ffmpeg = find_ffmpeg()
            if not ffmpeg:
                log.warning("No ffmpeg found (re-run ClipEm Setup to install it) - not finishing the saved clip.")
                return
            if not os.path.isfile(clip_path):
                log.warning(f"Saved clip not found ({clip_path!r}) - skipping.")
                return
            if post_state is not None:
                result = finish_post_save(clip_path, snapshot, post_state, ffmpeg, options, log.info)
                if isinstance(result, tuple) and result and result[0]:
                    clip_path = result[0]
                return
            # Named first - the copies are named after it.
            clip_path = clip_naming.rename_clip(clip_path, options["naming"], log=log.info)
            clip_claim.note(saved_path, clip_path, clip_claim.NAMED)
            finish_clip(clip_path, snapshot, ffmpeg, options, log.info)
        except Exception:
            log.exception(f"Finishing {clip_path} failed")
            # A post-clip save renamed it before it failed, maybe.
            clip_path = (clip_claim.status(saved_path) or {}).get("clip", clip_path)
        finally:
            # For the clip-saved window: it can act on the clip now.
            clip_claim.note(saved_path, clip_path, clip_claim.DONE)
