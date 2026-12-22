"""Who finishes a saved clip - renames it and makes its copies - when the tray
widget records app tracks (tray-widget/tray_tracks.py) and the OBS script
(Scripts/clip_reexport.py) could both do it.

The tray finishes every clip it hears about, claiming it the moment OBS's
ReplayBufferSaved event arrives. The OBS script hears about every save too,
waits CLAIM_WAIT_SECONDS, and finishes whatever the tray didn't claim by then
(without app tracks - only the tray records those): the tray was
disconnected or restarting when the clip was saved, or isn't running at all.
Two writers on one clip would race, so a claim is a file created with
O_EXCL - only one of them can ever make it. No OBS imports here.

Whichever finishes it also notes how far it got (note()): "named" once the
clip has its name, "done" when its copies are made too - for the clip-saved
window (tray-widget/clip_notice.py), which can't act on a clip that's still
being renamed or cut. Keyed by the path OBS saved it at, which is all the
window knows of it.
"""

import hashlib
import json
import os
import time

SHARED_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLAIMS_DIR = os.path.join(os.path.dirname(SHARED_DIR), "cache", "clip_claims")
# How long the OBS script gives the tray. The tray claims as the event comes
# in - milliseconds after the save - so this is only for a busy tray.
CLAIM_WAIT_SECONDS = 8
# Claims are only needed while both could still act on the save.
CLAIM_KEEP_SECONDS = 24 * 60 * 60
STATUS_DIR = os.path.join(os.path.dirname(SHARED_DIR), "cache", "clip_status")
NAMED, DONE = "named", "done"


def _key(clip_path):
    normalized = os.path.normcase(os.path.abspath(clip_path))
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()


def _prune(directory, now):
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        path = os.path.join(directory, name)
        try:
            if now - os.path.getmtime(path) > CLAIM_KEEP_SECONDS:
                os.remove(path)
        except OSError:
            pass


def claim(clip_path, who, directory=None, now=None, recovery=None):
    """True if `who` ("tray" or "obs") now finishes clip_path - False if the
    other one already claimed it. A claim that can't be written at all (no
    cache folder, read-only disk) counts as made: finishing a clip twice is
    better than not at all."""
    directory = directory or CLAIMS_DIR
    now = time.time() if now is None else now
    # Keep the original post-clip press and naming options with this save.
    # The next press can replace the shared state before a restart.
    record = json.dumps({"clip": clip_path, "pid": os.getpid(), "recovery": recovery})
    try:
        os.makedirs(directory, exist_ok=True)
        _prune(directory, now)
        fd = os.open(os.path.join(directory, _key(clip_path)), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    except OSError:
        return True
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"{who} {record}\n")
    return True


def _read_claim(path):
    with open(path, encoding="utf-8") as f:
        claimant, _, rest = f.read().partition(" ")
    if rest.startswith("{"):
        data = json.loads(rest)
        return claimant, data["clip"], int(data["pid"]), data.get("recovery")
    # Older claims contained just the path, then (in later versions) a pid.
    clip, _, pid = rest.rstrip("\n").rpartition("\n")
    return claimant, clip, int(pid), None


def recovery_for(saved_path):
    path = os.path.join(CLAIMS_DIR, _key(saved_path))
    return _read_claim(path)[3]


def unfinished(who, alive, directory=None, status_directory=None):
    """The clips `who` claimed but never got to DONE, as OBS saved them, whose
    process has gone since: it was closed, or the PC shut down, halfway.
    alive(pid): whether a process is still running."""
    directory = directory or CLAIMS_DIR
    found = []
    try:
        names = os.listdir(directory)
    except OSError:
        return found
    for name in names:
        try:
            claimant, clip_path, pid, _ = _read_claim(os.path.join(directory, name))
            if claimant != who or not isinstance(clip_path, str) or not clip_path or alive(pid):
                continue
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            continue
        if (status(clip_path, status_directory) or {}).get("stage") != DONE:
            found.append(clip_path)
    return found


def claimed_by(clip_path, directory=None):
    """Who claimed clip_path ("tray"/"obs"), or None."""
    try:
        with open(os.path.join(directory or CLAIMS_DIR, _key(clip_path)), encoding="utf-8") as f:
            return f.read().split(" ", 1)[0] or None
    except OSError:
        return None


def file_version(path):
    """The original recording changes when the cut replaces it atomically."""
    st = os.stat(path)
    return [st.st_size, st.st_mtime_ns]


def note(saved_path, clip_path, stage, directory=None, now=None):
    """Records that the clip OBS saved at saved_path is now clip_path, and
    has got to `stage` (NAMED or DONE). Never raises: the window just waits
    for a while and then makes do without it."""
    directory = directory or STATUS_DIR
    now = time.time() if now is None else now
    path = os.path.join(directory, _key(saved_path))
    try:
        os.makedirs(directory, exist_ok=True)
        _prune(directory, now)
        partial = f"{path}.partial"
        data = {"saved": saved_path, "clip": clip_path, "stage": stage, "at": now}
        if stage == NAMED:
            try:
                data["original"] = file_version(clip_path)
            except OSError:
                pass
        with open(partial, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(partial, path)
    except OSError:
        pass


def status(saved_path, directory=None):
    """{"clip", "stage", "at"} as note() last wrote it for saved_path, or None."""
    try:
        with open(os.path.join(directory or STATUS_DIR, _key(saved_path)), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("clip"), str) or data.get("stage") not in (NAMED, DONE):
        return None
    return data
