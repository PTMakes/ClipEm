"""Moves or copies the clips of the old clip folder when Settings changes it -
files only, from the folder itself, keeping their dates. What the editor knows
of a clip goes with it: saved edits are found by path and date (clip_browser's
thumb_key), and exports.json and tags.json by path.

Nothing's ever overwritten: a name already in the new folder stays where it is
and is reported. Every copy is written under a hidden name first, so a failed
one leaves nothing that looks like a clip.
"""

import hashlib
import json
import os
import shutil

from clipem_common import load_json, write_json_atomic

VIDEO_EXTENSIONS = (".mp4", ".mkv", ".mov", ".flv", ".ts")
CHUNK_BYTES = 1024 * 1024


def list_clips(folder):
    """The video files directly in folder (hidden ones are partial saves)."""
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return []
    return sorted(entry.path for entry in entries
                  if entry.is_file() and not entry.name.startswith(".")
                  and os.path.splitext(entry.name)[1].lower() in VIDEO_EXTENSIONS)


def same_folder(old, new):
    return os.path.normcase(os.path.realpath(old)) == os.path.normcase(os.path.realpath(new))


def bytes_needed(paths):
    return sum(os.path.getsize(path) for path in paths)


def room_problem(paths, new, move):
    """Why these won't fit in the new folder, or None. A move on one drive
    needs no room."""
    try:
        if move and os.stat(paths[0]).st_dev == os.stat(new).st_dev:
            return None
        free, needed = shutil.disk_usage(new).free, bytes_needed(paths)
    except (OSError, IndexError):
        return None
    if needed <= free:
        return None
    return f"The clips need {needed / 1e9:.1f} GB, and that drive has {free / 1e9:.1f} GB free."


def _copy(path, target, copied):
    """Copies path to target, adding each chunk's size to copied(n)."""
    partial = os.path.join(os.path.dirname(target), f".{os.path.basename(target)}.partial")
    try:
        with open(path, "rb") as source, open(partial, "wb") as out:
            while True:
                chunk = source.read(CHUNK_BYTES)
                if not chunk:
                    break
                out.write(chunk)
                copied(len(chunk))
        shutil.copystat(path, partial)
        os.replace(partial, target)
    finally:
        if os.path.exists(partial):
            os.remove(partial)


def edit_key(path):
    """clip_browser.thumb_key, for a file as it is now."""
    return hashlib.sha1(f"{os.path.abspath(path)}|{os.path.getmtime(path)}".encode()).hexdigest()


def _carry_edit(edits_dir, key, target, move):
    """A clip's saved edit, found again under its new path."""
    if not edits_dir:
        return
    old = os.path.join(edits_dir, f"{key}.json")
    try:
        with open(old, encoding="utf-8") as f:
            project = json.load(f)
        project["clip"] = os.path.realpath(target)
        with open(os.path.join(edits_dir, f"{edit_key(target)}.json"), "w", encoding="utf-8") as f:
            json.dump(project, f)
        if move:
            os.remove(old)
    except (OSError, ValueError):
        pass  # no edit, or one that can't be read: the clip itself is what matters


def _carry_exports(exports_path, carried, move):
    """exports.json's paths, for the clips and exports that moved - or, for
    a copy, the same records under the copies' paths too, so a copied clip
    is still one that was exported."""
    if not exports_path or not carried:
        return
    exports = load_json(exports_path, None)
    if not isinstance(exports, dict):
        return
    updated = {} if move else dict(exports)
    for clip, entry in exports.items():
        if isinstance(entry, dict) and entry.get("file") in carried:
            entry = {**entry, "file": carried[entry["file"]]}
        if move:
            updated[carried.get(clip, clip)] = entry
        elif clip in carried and carried[clip] not in exports:
            updated[carried[clip]] = entry
    if updated != exports:
        write_json_atomic(exports_path, updated)


def _carry_tags(tags_path, carried, move):
    """tags.json's clips (clip_tags.py), under the paths they moved or were
    copied to - a copy keeps its tags in both folders."""
    if not tags_path or not carried:
        return
    tags = load_json(tags_path, None)
    clips = tags.get("clips") if isinstance(tags, dict) else None
    if not isinstance(clips, dict) or not any(old in clips for old in carried):
        return
    for old, target in carried.items():
        if old in clips:
            clips[target] = clips.pop(old) if move else clips[old]
    write_json_atomic(tags_path, tags)


def transfer(old, new, move, edits_dir=None, exports_path=None, progress=lambda done, total: None,
             tags_path=None):
    """Moves (or copies) every clip of old into new. progress(bytes done,
    bytes in all) is called along the way. Returns {"done": number of files,
    "skipped": [names already in new], "failed": [(name, why)]}."""
    os.makedirs(new, exist_ok=True)
    paths = list_clips(old)
    total = bytes_needed(paths)
    state = {"bytes": 0}

    def copied(count):
        state["bytes"] += count
        progress(state["bytes"], total)

    result = {"done": 0, "skipped": [], "failed": []}
    carried = {}  # moved or copied: their records go with them
    for path in paths:
        name = os.path.basename(path)
        target = os.path.join(new, name)
        size = os.path.getsize(path)
        if os.path.exists(target):
            result["skipped"].append(name)
            copied(size)
            continue
        try:
            key = edit_key(path)
            if move:
                try:
                    os.rename(path, target)  # same drive: instant
                    copied(size)
                except OSError:
                    _copy(path, target, copied)
                    try:
                        os.remove(path)
                    except OSError:
                        # Still open (Windows: in the clip editor, say): not
                        # moved, then - or it'd be in both folders, and moving
                        # again would skip it as already there.
                        os.remove(target)
                        raise
            else:
                _copy(path, target, copied)
            _carry_edit(edits_dir, key, target, move)
            carried[os.path.realpath(path)] = os.path.realpath(target)
            result["done"] += 1
        except OSError as exc:
            result["failed"].append((name, str(exc)))
    _carry_exports(exports_path, carried, move)
    _carry_tags(tags_path, carried, move)
    return result
