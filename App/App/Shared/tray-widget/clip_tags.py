"""The clip editor's tags (clip_browser.py): the four built-in ones ClipEm
gives a clip from what's been done to it - what the clip list's "Status"
used to be - and the user's own.

The built-in ones are worked out each time (auto_tags), so ClipEm swaps
them as a clip is edited and exported. The user can still take one off or
put one on by hand: that's kept with the clip's "stamp" (its last edit and
export), and lapses when the stamp changes - a new edit or export applies
ClipEm's own tags again.

Kept in cache/tags.json, keyed by the clip's real path:
    {"clips": {path: {"tags": [custom...], "added": {built-in: stamp},
                      "hidden": {built-in: stamp}}},
     "known": [custom tags, in the order first used]}
Renames, moves and deletes carry it (move(), drop()); so does Settings'
folder move (Installer/clip_move.py).
"""

import os
import re
import threading

from clipem_common import load_json, write_json_atomic

NOT_EXPORTED = "Not Exported"
EDITED = "Edited Not Exported"
EXPORTED = "Edited And Exported"
VIDEO = "Exported Video"
BUILT_IN = (NOT_EXPORTED, EDITED, EXPORTED, VIDEO)
MAX_LENGTH = 32


def auto_tags(exported_from, exported, edited):
    """The built-in tags ClipEm gives a clip: an export is the finished
    video; a clip not exported yet is Not Exported, and Edited Not Exported
    too once edited; one exported (even if that export's gone since) is
    Edited And Exported."""
    if exported_from:
        return [VIDEO]
    if exported is not None:
        return [EXPORTED]
    return [NOT_EXPORTED, EDITED] if edited else [NOT_EXPORTED]


def stamp(exported, edited_at):
    """What a hand change to a built-in tag lasts for: until the clip's next
    edit or export."""
    return f"{exported or ''}|{edited_at or ''}"


def clean(text):
    """A tag as typed: spaces trimmed and run together, at most MAX_LENGTH
    characters - or None if nothing's left."""
    if not isinstance(text, str):
        return None
    text = re.sub(r"\s+", " ", text).strip()[:MAX_LENGTH].strip()
    return text or None


def _same(a, b):
    return a.casefold() == b.casefold()


def built_in(tag):
    """The built-in tag this is (any case), or None."""
    return next((b for b in BUILT_IN if _same(b, tag)), None)


class TagStore:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def load(self):
        data = load_json(self.path, {})
        if not isinstance(data, dict):
            data = {}
        clips = data.get("clips")
        known = data.get("known")
        clean_clips = {}
        for path, entry in (clips.items() if isinstance(clips, dict) else ()):
            if not isinstance(entry, dict):
                continue
            tags = [t for t in entry.get("tags", []) if isinstance(t, str)] \
                if isinstance(entry.get("tags"), list) else []
            marks = {key: {t: s for t, s in entry[key].items() if t in BUILT_IN and isinstance(s, str)}
                     if isinstance(entry.get(key), dict) else {} for key in ("added", "hidden")}
            clean_clips[path] = {"tags": tags, **marks}
        return {"clips": clean_clips,
                "known": [t for t in known if isinstance(t, str)] if isinstance(known, list) else []}

    def _save(self, data):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        write_json_atomic(self.path, data)

    @staticmethod
    def known(data):
        """Every tag to offer: the built-in ones, then the user's own."""
        return list(BUILT_IN) + [t for t in data["known"] if not built_in(t)]

    @staticmethod
    def tags_for(data, path, auto, current):
        """The clip's tags: its built-in ones (with any hand changes still
        current), in their fixed order, then its own."""
        entry = data["clips"].get(os.path.realpath(path)) or {"tags": [], "added": {}, "hidden": {}}
        hidden = {t for t, s in entry["hidden"].items() if s == current}
        added = {t for t, s in entry["added"].items() if s == current}
        return [t for t in BUILT_IN if (t in auto and t not in hidden) or t in added] + entry["tags"]

    def change(self, clips, add=(), remove=()):
        """Puts the tags `add` on and takes `remove` off every clip in clips
        ([(path, its auto_tags, its stamp)]). A tag added keeps the spelling
        it was first used with. Returns the tags added, as spelled."""
        with self._lock:
            data = self.load()
            spelled = []
            for text in add:
                tag = clean(text)
                if not tag:
                    continue
                tag = built_in(tag) or next((k for k in data["known"] if _same(k, tag)), tag)
                if tag not in BUILT_IN and tag not in data["known"]:
                    data["known"].append(tag)
                if tag not in spelled:
                    spelled.append(tag)
            removing = [t for t in (clean(text) for text in remove) if t]
            for path, auto, current in clips:
                key = os.path.realpath(path)
                entry = data["clips"].setdefault(key, {"tags": [], "added": {}, "hidden": {}})
                for mark in ("added", "hidden"):  # lapsed hand changes
                    entry[mark] = {t: s for t, s in entry[mark].items() if s == current}
                for tag in spelled:
                    if tag in BUILT_IN:
                        entry["hidden"].pop(tag, None)
                        if tag not in auto:
                            entry["added"][tag] = current
                    elif not any(_same(t, tag) for t in entry["tags"]):
                        entry["tags"].append(tag)
                for text in removing:
                    tag = built_in(text)
                    if tag:
                        entry["added"].pop(tag, None)
                        if tag in auto:
                            entry["hidden"][tag] = current
                    else:
                        entry["tags"] = [t for t in entry["tags"] if not _same(t, text)]
                if not (entry["tags"] or entry["added"] or entry["hidden"]):
                    del data["clips"][key]
            self._save(data)
            return spelled

    def forget(self, text):
        """Takes the user's tag off every clip and out of the list. Returns
        how many clips had it. Built-in tags can't be forgotten."""
        tag = clean(text)
        if not tag or built_in(tag):
            raise ValueError("ClipEm's own tags can't be removed.")
        with self._lock:
            data = self.load()
            count = 0
            for key, entry in list(data["clips"].items()):
                kept = [t for t in entry["tags"] if not _same(t, tag)]
                if len(kept) != len(entry["tags"]):
                    count += 1
                    entry["tags"] = kept
                    if not (kept or entry["added"] or entry["hidden"]):
                        del data["clips"][key]
            data["known"] = [k for k in data["known"] if not _same(k, tag)]
            self._save(data)
            return count

    def move(self, moved, copy=False):
        """Renamed or moved clips ({old path: new path}) keep their tags
        (copy: and the old path keeps them too)."""
        moved = {os.path.realpath(old): os.path.realpath(new) for old, new in moved.items()}
        with self._lock:
            data = self.load()
            found = [old for old in moved if old in data["clips"]]
            if not found:
                return
            for old in found:
                entry = data["clips"][old] if copy else data["clips"].pop(old)
                data["clips"][moved[old]] = entry
            self._save(data)

    def restore(self, path, entry):
        with self._lock:
            data = self.load()
            data["clips"][os.path.realpath(path)] = entry
            self._save(data)

    def drop(self, path):
        """A deleted clip's tags (a clip given its name later has none)."""
        key = os.path.realpath(path)
        with self._lock:
            data = self.load()
            if key in data["clips"]:
                del data["clips"][key]
                self._save(data)
