"""Moves or copies the clips of the old clip folder when Settings changes it -
files only, from the folder itself, keeping their dates. What the editor knows
of a clip goes with it: saved edits are found by path and date (clip_browser's
thumb_key), and exports.json and tags.json by path.

Nothing's ever overwritten: a name already in the new folder stays where it is
and is reported. Every copy is written under a hidden name first, so a failed
one leaves nothing that looks like a clip.
"""

import errno
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time

from clip_groups import destination_conflicts, export_origins, group_files
from clip_groups import list_clips as grouped_clips
from clipem_common import SHARED_DIR, load_json, write_json_atomic

sys.path.insert(1, os.path.join(SHARED_DIR, "Scripts"))
import replace_file  # noqa: E402

log = logging.getLogger(__name__)
CHUNK_BYTES = 1024 * 1024


def list_clips(folder):
    """The files included in Settings' transfer, including recorded inputs."""
    return sorted(os.path.join(folder, n) for c in grouped_clips(folder) for n in group_files(c))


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
    fd, partial = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".clip-", suffix=".partial")
    try:
        with os.fdopen(fd, "wb") as out, open(path, "rb") as source:
            while True:
                chunk = source.read(CHUNK_BYTES)
                if not chunk:
                    break
                out.write(chunk)
                copied(len(chunk))
        shutil.copystat(path, partial)
        replace_file.rename_new(partial, target)
    finally:
        if os.path.exists(partial):
            os.remove(partial)


def edit_key(path, mtime=None):
    """Stable project and thumbnail identity for one version of a clip."""
    if mtime is None:
        mtime = os.path.getmtime(path)
    return hashlib.sha1(f"{os.path.abspath(path)}|{mtime}".encode()).hexdigest()


def carry_edit(old, target, move):
    """Publish a complete project under the new identity before retiring the original."""
    try:
        with open(old, encoding="utf-8") as f:
            project = json.load(f)
    except (FileNotFoundError, ValueError):
        return
    if not isinstance(project, dict):
        return
    project["clip"] = os.path.realpath(target)
    new = os.path.join(os.path.dirname(old), f"{edit_key(target)}.json")
    write_json_atomic(new, project)
    if move and old != new:
        os.remove(old)


def carry_exports(exports_path, carried, move):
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
    clips = grouped_clips(old)
    names = [c["name"] for c in clips]
    origins = export_origins(old, names, exports_path)
    count = 0

    def carry(moved, keys):
        nonlocal count
        if edits_dir:
            for source, target in moved.items():
                carry_edit(os.path.join(edits_dir, keys[source] + ".json"), target, move)
        paths = {os.path.realpath(src): os.path.realpath(dst) for src, dst in moved.items()}
        carry_exports(exports_path, paths, move)
        _carry_tags(tags_path, paths, move)
        count += len(moved)

    result = transfer_groups(old, new, clips, origins, names, move, edit_key, carry, progress)
    return {"done": count, "skipped": result["skipped"], "failed": [tuple(pair) for pair in result["failed"]]}


def _same_drive(path, folder):
    try:
        return os.stat(path).st_dev == os.stat(folder).st_dev
    except OSError:
        return True


def _move_file(path, target, copied, attempts=10):
    """Moves path to target keeping its dates, never over a file there: a
    rename on one drive, else a copy (under a hidden name until it's whole)
    and the original removed. Retries for a moment while the file's in use
    (Windows: the page may still have it open) - the rename, or removing the
    original; a copy is only ever made once. A move that can't finish leaves
    the file only where it was, and takes back the bytes it counted."""
    for attempt in range(attempts):
        try:
            replace_file.rename_new(path, target, wait_seconds=0)
            copied(os.path.getsize(target))
            return
        except FileExistsError:
            raise
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.2)
        except OSError as exc:
            if exc.errno != errno.EXDEV and _same_drive(path, os.path.dirname(target)):
                raise
            break  # another drive: copied, below
    counted = {"bytes": 0}

    def counting(count):
        counted["bytes"] += count
        copied(count)

    try:
        _copy(path, target, counting)
    except OSError:
        copied(-counted["bytes"])
        raise
    for attempt in range(attempts):
        try:
            os.remove(path)
            return
        except PermissionError as exc:
            if attempt == attempts - 1:
                error = exc
                break
            time.sleep(0.2)
        except OSError as exc:
            error = exc
            break
    copied(-counted["bytes"])
    try:
        os.remove(target)  # still open: not moved, or it'd be in both folders
    except OSError:
        log.exception(f"Couldn't remove the copy {target} - {os.path.basename(path)} is in both folders")
    raise error


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0  # gone meanwhile


def transfer_groups(folder, dest, clips, origins, names, move, project_key, carry, progress):
    """Transfer one family at a time. Publish metadata only for complete groups."""
    by_name = {c["name"]: c for c in clips}
    children = {}
    for export, origin in sorted(origins.items()):
        children.setdefault(origin, []).append(export)
    names = names if isinstance(names, list) else []
    conflicts = destination_conflicts(dest)
    operation = _move_file if move else _copy
    groups = []
    taken = set()
    for name in sorted((n for n in names if isinstance(n, str)), key=lambda n: n in origins):
        if name not in by_name or name in taken:
            continue
        pending, group = [name], []
        while pending:
            item = pending.pop()
            if item in taken:
                continue
            taken.add(item)
            group.extend(group_files(by_name[item]))
            pending.extend(children.get(item, ()))
        groups.append((name, group))
    sizes = {n: _size(os.path.join(folder, n)) for _name, group in groups for n in group}
    total = sum(sizes.values())
    done = {"bytes": 0}

    def copied(count):
        done["bytes"] += count
        progress(done["bytes"], total)

    def group_done(before, group):
        """An item skipped or failed: its bytes count as done, once."""
        done["bytes"] = before + sum(sizes[n] for n in group)
        progress(done["bytes"], total)

    result = {"moved": [], "skipped": [], "failed": []}
    for name, group in groups:
        before = done["bytes"]
        if any(os.path.lexists(os.path.join(dest, n)) or os.path.normcase(os.path.splitext(n)[0]) in conflicts
               for n in group):
            result["skipped"].append(name)
            group_done(before, group)
            continue
        # Saved edits are keyed by path and mtime - read before the move (which keeps the mtime).
        done_here = []
        try:
            projects = {os.path.join(folder, n): project_key(os.path.join(folder, n)) for n in group}
            for n in group:
                operation(os.path.join(folder, n), os.path.join(dest, n), copied)
                done_here.append(n)
        except OSError as exc:
            for n in reversed(done_here):  # all of it or none
                try:
                    if move:
                        _move_file(os.path.join(dest, n), os.path.join(folder, n), lambda count: None)
                    else:
                        os.remove(os.path.join(dest, n))
                except OSError as undo:
                    exc = OSError(f"{exc}. Failed to undo transfer of {n}: {undo}")
            if isinstance(exc, FileExistsError):
                result["skipped"].append(name)  # one turned up there meanwhile
            else:
                result["failed"].append([name, exc.strerror or str(exc)])
            group_done(before, group)
            continue
        # Each item's records as it goes: the editor closing mid-move (its
        # thread goes with it) leaves what moved with what's known of it.
        moved = {os.path.join(folder, n): os.path.join(dest, n) for n in group}
        try:
            carry(moved, projects)
        except OSError as exc:
            result["failed"].append([name, f"Files transferred but metadata could not be updated: {exc}"])
        else:
            result["moved"].append(name)
    return result
