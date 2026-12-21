"""Shared discovery of clips, recorded inputs, companion videos and exports."""

import os
import re
import sys

from clipem_common import load_json

sys.path.insert(1, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Scripts"))
import clip_naming  # noqa: E402

VIDEO_EXTENSIONS = (".mp4", ".mkv", ".mov", ".flv", ".ts")
EXPORT_SUFFIX_RE = re.compile(r"-(?:edit|discord|\d{3,4}p\d*)(?:-\d+)?$")
COPY_KEYS = ("tracks_file", "small_file", "extra_file", "inputs_file")  # what goes where its clip goes


def group_files(clip):
    return [clip["name"]] + [clip[key] for key in COPY_KEYS if clip[key]]


def unique_stems(names):
    stems = {}
    for name in names:
        stem = os.path.splitext(name)[0]
        stems[stem] = None if stem in stems else name
    return stems


def destination_conflicts(folder):
    """Existing names that would silently acquire a different clip's companion files."""
    names = set(os.listdir(folder))
    suffixes = clip_naming.copy_suffixes()
    inputs = clip_naming.inputs_suffixes()
    stems = {os.path.normcase(os.path.splitext(n)[0]) for n in names
             if os.path.splitext(n)[1].lower() in VIDEO_EXTENSIONS}
    conflicts = set(stems)
    for stem in stems:
        for suffix in suffixes:
            suffix = os.path.normcase(suffix)
            conflicts.add(stem + suffix)
            if stem.endswith(suffix):
                conflicts.add(stem[:-len(suffix)])
    for name in names:
        for suffix in inputs:
            tail = os.path.normcase(suffix + clip_naming.INPUTS_EXT)
            if os.path.normcase(name).endswith(tail):
                conflicts.add(os.path.normcase(name[:-len(tail)]))
    return conflicts


def list_clips(folder):
    """[{name, mtime, size, tracks_file, small_file, extra_file, inputs_file}],
    newest first. A "-small"/"-tracks"/"-extra" copy is listed under its clip;
    one whose clip is gone is listed as a clip itself. inputs_file: its
    "-inputs.json", the keys pressed (input_capture.py)."""
    try:
        entries = [e for e in os.scandir(folder) if e.is_file(follow_symlinks=False)]
    except OSError:
        return []
    videos = {}
    for entry in entries:
        stem, ext = os.path.splitext(entry.name)
        if entry.name.startswith(".") or ext.lower() not in VIDEO_EXTENSIONS:
            continue  # includes the ".partial" files of copies still being written
        try:
            videos[entry.name] = (stem, entry.stat())
        except OSError:
            continue

    stems = unique_stems(videos)
    clips = {name: dict.fromkeys(COPY_KEYS) | {"name": name, "mtime": stat.st_mtime, "size": stat.st_size}
             for name, (_, stat) in videos.items()}
    suffixes = clip_naming.copy_suffixes()
    candidates = {}
    for name, (stem, _) in videos.items():
        matches = [(stems[stem[:-len(s)]], key) for s, key in suffixes.items()
                   if stem.endswith(s) and stems.get(stem[:-len(s)])]
        if len(matches) == 1:
            candidates.setdefault(matches[0], []).append(name)
    # Only hide an unambiguous leaf. Nested or competing copies remain visible.
    parents = {parent for parent, key in candidates}
    children = {n for names in candidates.values() for n in names}
    for (parent, key), names in candidates.items():
        if len(names) == 1 and names[0] not in parents and parent not in children:
            clips[parent][key] = names[0]
            del clips[names[0]]
    files = {entry.name for entry in entries}
    inputs = clip_naming.inputs_suffixes()
    for stem, name in stems.items():
        if name in clips:
            clips[name]["inputs_file"] = next((stem + suffix + clip_naming.INPUTS_EXT for suffix in inputs
                                               if stem + suffix + clip_naming.INPUTS_EXT in files), None)
    return sorted(clips.values(), key=lambda c: (c["mtime"], c["name"]), reverse=True)


def export_origins(folder, names, exports_path):
    """{export's file name: its original clip's name} for the clips in
    folder (names) that are exports of another one there: as recorded
    when exported (exports.json - newest export only), else by the
    names exports get (<clip>-edit, -discord, -1080p60, ... -2)."""
    root = os.path.realpath(folder)
    names = set(names)
    origins = {}
    exports = load_json(exports_path, {}) if exports_path else {}
    for clip, entry in (exports.items() if isinstance(exports, dict) else ()):
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("file"))
        origin, export = os.path.basename(clip), os.path.basename(path)
        if os.path.dirname(clip) == root and os.path.dirname(path) == root and {origin, export} <= names:
            origins[export] = origin
    stems = unique_stems(names)
    for name in names - set(origins):
        stem = os.path.splitext(name)[0]
        match = EXPORT_SUFFIX_RE.search(stem)
        if match and stems.get(stem[:match.start()]):
            origins[name] = stems[stem[:match.start()]]
    return origins

