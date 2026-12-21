"""Moving or copying clips when the clip folder changes (Installer/clip_move.py)."""

import json
import os
import sys

import pytest
from conftest import INSTALLER_DIR, TRAY_WIDGET_DIR

sys.path.insert(0, INSTALLER_DIR)
sys.path.insert(0, TRAY_WIDGET_DIR)
import clip_browser  # noqa: E402
import clip_move  # noqa: E402


def clip(folder, name="a.mp4", data=b"video", when=1_000_000):
    path = folder / name
    path.write_bytes(data)
    os.utime(path, (when, when))
    return path


def folders(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    return old, new


def test_only_clips_are_listed(tmp_path):
    old, _new = folders(tmp_path)
    for name in ("a.mp4", "b.MKV", ".hidden.mp4", "notes.txt", "c.mov.partial"):
        clip(old, name)
    (old / "sub").mkdir()
    clip(old / "sub", "deep.mp4")
    assert [os.path.basename(p) for p in clip_move.list_clips(old)] == ["a.mp4", "b.MKV"]


def test_a_missing_folder_has_no_clips(tmp_path):
    assert clip_move.list_clips(tmp_path / "gone") == []


def test_moving_takes_them_all_keeping_their_dates(tmp_path):
    old, new = folders(tmp_path)
    clip(old, "a.mp4", b"one")
    clip(old, "a-tracks.mkv", b"two")
    (old / "keep.txt").write_text("not a clip")
    seen = []
    result = clip_move.transfer(old, new, move=True, progress=lambda done, total: seen.append((done, total)))
    assert result == {"done": 2, "skipped": [], "failed": []}
    assert sorted(os.listdir(old)) == ["keep.txt"]
    assert (new / "a.mp4").read_bytes() == b"one" and (new / "a-tracks.mkv").read_bytes() == b"two"
    assert os.path.getmtime(new / "a.mp4") == 1_000_000
    assert seen[-1] == (6, 6)


def test_copying_leaves_them_too(tmp_path):
    old, new = folders(tmp_path)
    clip(old)
    assert clip_move.transfer(old, new, move=False)["done"] == 1
    assert (old / "a.mp4").exists() and (new / "a.mp4").read_bytes() == b"video"
    assert os.path.getmtime(new / "a.mp4") == 1_000_000
    assert [n for n in os.listdir(new) if n.startswith(".")] == []


def test_nothing_is_overwritten(tmp_path):
    old, new = folders(tmp_path)
    clip(old, "a.mp4", b"old one")
    new.mkdir()
    clip(new, "a.mp4", b"new one")
    assert clip_move.transfer(old, new, move=True) == {"done": 0, "skipped": ["a.mp4"], "failed": []}
    assert (old / "a.mp4").read_bytes() == b"old one" and (new / "a.mp4").read_bytes() == b"new one"


def simulate_move(monkeypatch, rename):
    real = clip_move.replace_file.rename_new

    def move(src, dst, **kwargs):
        if os.path.dirname(src) == os.path.dirname(dst):
            return real(src, dst, **kwargs)
        return rename(src, dst)

    monkeypatch.setattr(clip_move.replace_file, "rename_new", move)
    monkeypatch.setattr(clip_move, "_same_drive", lambda *_: False)
    monkeypatch.setattr(clip_move.time, "sleep", lambda _: None)


def test_a_clip_that_wont_move_is_reported_and_the_rest_go_on(tmp_path, monkeypatch):
    old, new = folders(tmp_path)
    clip(old, "a.mp4")
    clip(old, "b.mp4")
    real_rename = os.rename

    def rename(path, target):
        if str(path).endswith("a.mp4"):
            raise OSError("cross-device")
        real_rename(path, target)

    def copy(path, target, copied):
        raise PermissionError("in use")

    simulate_move(monkeypatch, rename)
    monkeypatch.setattr(clip_move, "_copy", copy)
    result = clip_move.transfer(old, new, move=True)
    assert result["done"] == 1 and result["failed"][0][0] == "a.mp4"
    assert (old / "a.mp4").exists() and (new / "b.mp4").exists()


def test_a_move_across_drives_copies_then_removes(tmp_path, monkeypatch):
    old, new = folders(tmp_path)
    clip(old)

    def rename(path, target):
        raise OSError("cross-device")

    simulate_move(monkeypatch, rename)
    assert clip_move.transfer(old, new, move=True)["done"] == 1
    assert not (old / "a.mp4").exists() and (new / "a.mp4").read_bytes() == b"video"


def test_a_clip_still_open_isnt_left_in_both_folders(tmp_path, monkeypatch):
    # Windows: a clip open in the editor can be neither renamed nor removed.
    old, new = folders(tmp_path)
    clip(old)
    real_remove = os.remove

    def rename(path, target):
        raise PermissionError("in use")

    def remove(path):
        if os.path.dirname(str(path)) == str(old):
            raise PermissionError("in use")
        real_remove(path)

    simulate_move(monkeypatch, rename)
    monkeypatch.setattr(clip_move.os, "remove", remove)
    result = clip_move.transfer(old, new, move=True)
    assert result["done"] == 0 and result["failed"][0][0] == "a.mp4"
    assert (old / "a.mp4").exists() and not (new / "a.mp4").exists()  # so moving again moves it


def test_the_key_is_the_editors(tmp_path):
    old, _new = folders(tmp_path)
    path = clip(old)
    assert clip_move.edit_key(path) == clip_browser.thumb_key(str(path), os.path.getmtime(path))


def test_a_clips_edit_goes_with_it(tmp_path):
    old, new = folders(tmp_path)
    path = clip(old)
    edits = tmp_path / "edits"
    edits.mkdir()
    key = clip_move.edit_key(path)
    (edits / f"{key}.json").write_text(json.dumps({"clip": str(path), "layers": []}))
    clip_move.transfer(old, new, move=True, edits_dir=str(edits))
    assert not (edits / f"{key}.json").exists()
    moved = json.loads((edits / f"{clip_move.edit_key(new / 'a.mp4')}.json").read_text())
    assert moved["clip"] == os.path.realpath(new / "a.mp4")


def test_a_copy_keeps_the_edit_for_both(tmp_path):
    old, new = folders(tmp_path)
    path = clip(old)
    edits = tmp_path / "edits"
    edits.mkdir()
    (edits / f"{clip_move.edit_key(path)}.json").write_text("{}")
    clip_move.transfer(old, new, move=False, edits_dir=str(edits))
    assert len(os.listdir(edits)) == 2


def test_exports_follow_a_move(tmp_path):
    old, new = folders(tmp_path)
    source, export = clip(old, "a.mp4"), clip(old, "a-edit.mp4")
    record = tmp_path / "exports.json"
    source_path, export_path = os.path.realpath(source), os.path.realpath(export)
    record.write_text(json.dumps({source_path: {"file": export_path, "time": 5},
                                  "/other/x.mp4": {"file": "/other/y.mp4", "time": 1}}))
    clip_move.transfer(old, new, move=True, exports_path=str(record))
    assert json.loads(record.read_text()) == {
        os.path.realpath(new / "a.mp4"): {"file": os.path.realpath(new / "a-edit.mp4"), "time": 5},
        "/other/x.mp4": {"file": "/other/y.mp4", "time": 1}}


def test_a_copy_is_still_exported(tmp_path):
    old, new = folders(tmp_path)
    source, export = clip(old, "a.mp4"), clip(old, "a-edit.mp4")
    record = tmp_path / "exports.json"
    source_path, export_path = os.path.realpath(source), os.path.realpath(export)
    record.write_text(json.dumps({source_path: {"file": export_path, "time": 5}}))
    clip_move.transfer(old, new, move=False, exports_path=str(record))
    assert json.loads(record.read_text()) == {
        source_path: {"file": export_path, "time": 5},
        os.path.realpath(new / "a.mp4"): {"file": os.path.realpath(new / "a-edit.mp4"), "time": 5}}


def test_the_records_are_never_left_half_written(tmp_path, monkeypatch):
    """Written whole beside them, then swapped in - a crash keeps the old ones."""
    old, new = folders(tmp_path)
    source = clip(old, "a.mp4")
    tags = tmp_path / "tags.json"
    tags.write_text(json.dumps({"clips": {os.path.realpath(source): {"tags": ["Funny"]}}}))

    def crash(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(clip_move, "write_json_atomic", crash)
    result = clip_move.transfer(old, new, move=True, tags_path=str(tags))
    assert result["failed"][0][0] == "a.mp4" and "disk full" in result["failed"][0][1]
    assert json.loads(tags.read_text())["clips"] == {os.path.realpath(source): {"tags": ["Funny"]}}


@pytest.mark.parametrize("move", [True, False])
def test_tags_follow_a_move_and_a_copy_keeps_them_in_both(tmp_path, move):
    old, new = folders(tmp_path)
    source, untagged = clip(old, "a.mp4"), clip(old, "b.mp4")
    tags = tmp_path / "tags.json"
    entry = {"tags": ["Funny"], "added": {}, "hidden": {}}
    tags.write_text(json.dumps({"clips": {os.path.realpath(source): entry, "/other/x.mp4": entry},
                                "known": ["Funny"]}))
    clip_move.transfer(old, new, move=move, tags_path=str(tags))
    clips = json.loads(tags.read_text())["clips"]
    expected = {os.path.realpath(new / "a.mp4"): entry, "/other/x.mp4": entry}
    if not move:
        expected[os.path.realpath(source)] = entry
    assert clips == expected and os.path.realpath(untagged) not in clips


def test_no_tags_file_is_left_alone(tmp_path):
    old, new = folders(tmp_path)
    clip(old, "a.mp4")
    clip_move.transfer(old, new, move=True, tags_path=str(tmp_path / "tags.json"))
    assert not (tmp_path / "tags.json").exists()
    (tmp_path / "tags.json").write_text("garbled")
    clip(old, "b.mp4")
    clip_move.transfer(old, new, move=True, tags_path=str(tmp_path / "tags.json"))
    assert (tmp_path / "tags.json").read_text() == "garbled"


def test_too_little_room_is_said_before_starting(tmp_path, monkeypatch):
    old, new = folders(tmp_path)
    new.mkdir()
    path = clip(old, data=b"x" * 2000)

    class Usage:
        free = 1000

    monkeypatch.setattr(clip_move.shutil, "disk_usage", lambda folder: Usage)
    assert "free" in clip_move.room_problem([str(path)], new, move=False)
    assert clip_move.room_problem([str(path)], new, move=True) is None  # one drive: nothing to write


def test_a_move_to_another_drive_copies_then_removes(tmp_path, monkeypatch):
    old, new = folders(tmp_path)
    clip(old, "a.mp4", b"x" * 10)

    def other_drive(_old, _new):
        raise OSError(18, "Invalid cross-device link")

    simulate_move(monkeypatch, other_drive)
    monkeypatch.setattr(clip_move, "CHUNK_BYTES", 4)
    seen = []
    result = clip_move.transfer(old, new, move=True, progress=lambda done, total: seen.append((done, total)))
    assert result == {"done": 1, "skipped": [], "failed": []}
    assert not (old / "a.mp4").exists() and (new / "a.mp4").read_bytes() == b"x" * 10
    assert os.path.getmtime(new / "a.mp4") == 1_000_000
    assert seen == [(4, 10), (8, 10), (10, 10)]


def test_a_clip_that_cant_be_copied_stays_and_leaves_nothing(tmp_path, monkeypatch):
    old, new = folders(tmp_path)
    clip(old, "a.mp4")

    def other_drive(_old, _new):
        raise OSError("cross-device")

    def full(_source, _target):
        raise OSError("disk full")

    simulate_move(monkeypatch, other_drive)
    monkeypatch.setattr(clip_move.shutil, "copystat", full)
    result = clip_move.transfer(old, new, move=True)
    assert result["done"] == 0 and result["failed"] == [("a.mp4", "disk full")]
    assert (old / "a.mp4").read_bytes() == b"video" and os.listdir(new) == []


def test_skipped_clips_still_count_towards_the_progress(tmp_path):
    old, new = folders(tmp_path)
    clip(old, "a.mp4", b"old one")
    new.mkdir()
    clip(new, "a.mp4", b"new")
    seen = []
    clip_move.transfer(old, new, move=True, progress=lambda done, total: seen.append((done, total)))
    assert seen == [(7, 7)]


@pytest.mark.usefixtures("links")
def test_the_same_folder_is_recognised_through_links(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    assert clip_move.same_folder(str(real), str(link)) is True
    assert clip_move.same_folder(str(real), str(tmp_path)) is False


def _room(monkeypatch, tmp_path, free):
    monkeypatch.setattr(clip_move.shutil, "disk_usage", lambda _path: type("Usage", (), {"free": free}))
    old, new = folders(tmp_path)
    new.mkdir()
    return [str(clip(old, "a.mp4", b"x" * 100))], new


def test_copying_needs_room_for_every_clip(tmp_path, monkeypatch):
    paths, new = _room(monkeypatch, tmp_path, 99)
    assert "need 0.0 GB" in clip_move.room_problem(paths, new, move=False)


def test_exactly_enough_room_is_enough(tmp_path, monkeypatch):
    paths, new = _room(monkeypatch, tmp_path, 100)
    assert clip_move.room_problem(paths, new, move=False) is None


def test_a_move_on_one_drive_needs_no_room(tmp_path, monkeypatch):
    paths, new = _room(monkeypatch, tmp_path, 0)
    assert clip_move.room_problem(paths, new, move=True) is None


def test_a_move_to_another_drive_needs_room(tmp_path, monkeypatch):
    paths, new = _room(monkeypatch, tmp_path, 0)
    real_stat = os.stat

    def stat(path, **kwargs):
        result = real_stat(path, **kwargs)
        if str(path) == str(new):
            return type("Stat", (), {"st_dev": result.st_dev + 1})
        return result

    monkeypatch.setattr(clip_move.os, "stat", stat)
    assert clip_move.room_problem(paths, new, move=True) is not None


def test_no_clips_or_no_folder_is_no_problem(tmp_path):
    assert clip_move.room_problem([], tmp_path, move=True) is None
    assert clip_move.room_problem([str(tmp_path / "a.mp4")], tmp_path / "gone", move=False) is None


def test_settings_carries_the_clip_editors_tags_file():
    """Settings' folder move hands transfer() the tags file the editor keeps."""
    with open(os.path.join(TRAY_WIDGET_DIR, "settings_dialog.py"), encoding="utf-8") as f:
        source = f.read()
    assert 'tags_path=os.path.join(APP_DIR, "cache", "tags.json")' in source
    assert clip_browser.TAGS_PATH == os.path.join(clip_browser.APP_DIR, "cache", "tags.json")


@pytest.mark.parametrize("move", [True, False])
def test_folder_transfer_keeps_the_whole_family_together(tmp_path, move):
    old, new = folders(tmp_path)
    names = ["a.mp4", "a-tracks.mkv", "a-extra.mkv", "a-inputs.json", "a-edit.mp4"]
    for name in names:
        clip(old, name)
    new.mkdir()
    collision = clip(new, "a.mp4", b"different")
    assert clip_move.transfer(old, new, move)["skipped"] == ["a.mp4"]
    assert sorted(os.listdir(old)) == sorted(names) and os.listdir(new) == ["a.mp4"]
    collision.unlink()
    assert clip_move.transfer(old, new, move)["done"] == len(names)
    assert sorted(os.listdir(new)) == sorted(names)
    assert sorted(os.listdir(old)) == ([] if move else sorted(names))


def test_ambiguous_and_nested_companions_are_never_lost(tmp_path):
    names = ["a.mkv", "a.mp4", "a-tracks.mkv", "b.mp4", "b-small.mp4", "b-small-extra.mkv"]
    for name in names:
        clip(tmp_path, name)
    listed = clip_browser.list_clips(tmp_path)
    assert {"a.mp4", "a.mkv", "a-tracks.mkv", "b-small.mp4"} <= {c["name"] for c in listed}
    assert sorted(os.path.basename(p) for p in clip_move.list_clips(tmp_path)) == sorted(names)


@pytest.mark.parametrize("existing", ["a.mkv", "a-tracks.mkv", "a-inputs.json"])
def test_existing_companions_cannot_attach_to_an_unrelated_clip(tmp_path, existing):
    old, new = folders(tmp_path)
    new.mkdir()
    clip(old)
    clip(new, existing)
    assert clip_move.transfer(old, new, True)["skipped"] == ["a.mp4"]
    assert (old / "a.mp4").is_file() and os.listdir(new) == [existing]
