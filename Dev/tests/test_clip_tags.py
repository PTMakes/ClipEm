"""The clip editor's tags (tray-widget/clip_tags.py): ClipEm's own, worked
out from what's been done to a clip and changeable by hand until the clip's
next edit or export, and the user's own, kept by path."""

import json
import os
import sys

import pytest
from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import clip_tags  # noqa: E402

NOT, EDITED, EXPORTED, VIDEO = clip_tags.BUILT_IN


@pytest.fixture
def store(tmp_path):
    return clip_tags.TagStore(str(tmp_path / "cache" / "tags.json"))


def tags(store, path, auto, stamp):
    return clip_tags.TagStore.tags_for(store.load(), path, auto, stamp)


@pytest.mark.parametrize("exported_from, exported, edited, expected", [
    (None, None, False, [NOT]),
    (None, None, True, [NOT, EDITED]),
    (None, 100.0, False, [EXPORTED]),
    (None, 100.0, True, [EXPORTED]),
    ({"name": "a.mp4", "time": 1}, None, False, [VIDEO]),
])
def test_built_in_tags_follow_the_clips_status(exported_from, exported, edited, expected):
    assert clip_tags.auto_tags(exported_from, exported, edited) == expected


def test_the_stamp_changes_with_a_new_edit_or_export():
    assert clip_tags.stamp(None, None) == clip_tags.stamp(None, None)
    assert clip_tags.stamp(None, None) != clip_tags.stamp(None, 5.0)
    assert clip_tags.stamp(10.0, 5.0) != clip_tags.stamp(11.0, 5.0)


@pytest.mark.parametrize("typed, expected", [
    ("  Funny  ", "Funny"),
    ("big   \t win", "big win"),
    ("x" * 40, "x" * 32),
    ("   ", None),
    ("", None),
    (None, None),
    (5, None),
])
def test_a_typed_tag_is_trimmed_and_capped(typed, expected):
    assert clip_tags.clean(typed) == expected


def test_no_tags_file_means_just_the_built_in_ones(store, tmp_path):
    data = store.load()
    assert data == {"clips": {}, "known": []}
    assert clip_tags.TagStore.known(data) == list(clip_tags.BUILT_IN)
    assert tags(store, str(tmp_path / "a.mp4"), [NOT], "s") == [NOT]


def test_a_garbled_tags_file_is_ignored(store):
    os.makedirs(os.path.dirname(store.path))
    for garbage in ("not json", "[1, 2]", json.dumps({"clips": [], "known": "x"}),
                    json.dumps({"clips": {"/a": "x", "/b": {"tags": "x", "added": [], "hidden": {"Nope": "s"}}}})):
        with open(store.path, "w") as f:
            f.write(garbage)
        data = store.load()
        assert data["known"] == [] and all(e == {"tags": [], "added": {}, "hidden": {}} for e in data["clips"].values())


def test_custom_tags_are_added_once_any_case_keeping_the_first_spelling(store, tmp_path):
    a, b = str(tmp_path / "a.mp4"), str(tmp_path / "b.mp4")
    assert store.change([(a, [NOT], "s")], add=["Funny", " funny ", "FUNNY"]) == ["Funny"]
    store.change([(b, [NOT], "s")], add=["fUnNy", "Clutch"])
    assert tags(store, a, [NOT], "s") == [NOT, "Funny"]
    assert tags(store, b, [NOT], "s") == [NOT, "Funny", "Clutch"]
    assert store.load()["known"] == ["Funny", "Clutch"]
    assert clip_tags.TagStore.known(store.load()) == list(clip_tags.BUILT_IN) + ["Funny", "Clutch"]


def test_a_tag_named_like_a_built_in_one_is_that_one(store, tmp_path):
    a = str(tmp_path / "a.mp4")
    store.change([(a, [NOT], "s")], add=["exported video"])
    assert tags(store, a, [NOT], "s") == [NOT, VIDEO]
    assert store.load()["known"] == []  # not a custom tag


def test_bulk_changes_add_to_and_remove_from_every_clip_leaving_the_rest(store, tmp_path):
    a, b, c = (str(tmp_path / n) for n in ("a.mp4", "b.mp4", "c.mp4"))
    store.change([(a, [NOT], "s")], add=["Funny", "Keep"])
    store.change([(b, [NOT], "s")], add=["Funny"])
    store.change([(a, [NOT], "s"), (b, [NOT], "s"), (c, [NOT], "s")], add=["Montage"], remove=["funny"])
    assert tags(store, a, [NOT], "s") == [NOT, "Keep", "Montage"]
    assert tags(store, b, [NOT], "s") == [NOT, "Montage"]
    assert tags(store, c, [NOT], "s") == [NOT, "Montage"]


def test_a_built_in_tag_taken_off_stays_off_until_the_next_edit_or_export(store, tmp_path):
    a = str(tmp_path / "a.mp4")
    store.change([(a, [NOT, EDITED], "edit1")], remove=[EDITED])
    assert tags(store, a, [NOT, EDITED], "edit1") == [NOT]
    # Another edit: ClipEm applies its own tags again.
    assert tags(store, a, [NOT, EDITED], "edit2") == [NOT, EDITED]
    # Exported: ClipEm swaps them for Edited And Exported.
    assert tags(store, a, [EXPORTED], "export1") == [EXPORTED]


def test_a_built_in_tag_put_on_by_hand_lasts_until_the_next_edit_or_export(store, tmp_path):
    a = str(tmp_path / "a.mp4")
    store.change([(a, [NOT], "s1")], add=[EXPORTED])
    assert tags(store, a, [NOT], "s1") == [NOT, EXPORTED]
    store.change([(a, [NOT], "s1")], add=[NOT])  # already on: nothing to keep
    assert store.load()["clips"][os.path.realpath(a)]["added"] == {EXPORTED: "s1"}
    assert tags(store, a, [NOT, EDITED], "s2") == [NOT, EDITED]
    # Lapsed changes are dropped at the next change, and an entry with nothing left goes.
    store.change([(a, [NOT, EDITED], "s2")], remove=["nothing"])
    assert store.load()["clips"] == {}


def test_putting_a_hidden_built_in_tag_back_and_taking_off_a_hand_added_one(store, tmp_path):
    a = str(tmp_path / "a.mp4")
    store.change([(a, [NOT], "s")], remove=[NOT])
    assert tags(store, a, [NOT], "s") == []
    store.change([(a, [NOT], "s")], add=[NOT])
    assert tags(store, a, [NOT], "s") == [NOT]
    store.change([(a, [NOT], "s")], add=[VIDEO])
    store.change([(a, [NOT], "s")], remove=[VIDEO])
    assert tags(store, a, [NOT], "s") == [NOT]


def test_forgetting_a_tag_takes_it_off_every_clip(store, tmp_path):
    a, b = str(tmp_path / "a.mp4"), str(tmp_path / "b.mp4")
    store.change([(a, [NOT], "s"), (b, [NOT], "s")], add=["Funny", "Keep"])
    store.change([(a, [NOT], "s")], add=["Solo"])
    assert store.forget("funny") == 2
    assert tags(store, a, [NOT], "s") == [NOT, "Keep", "Solo"]
    assert tags(store, b, [NOT], "s") == [NOT, "Keep"]
    assert store.load()["known"] == ["Keep", "Solo"]
    assert store.forget("Solo") == 1 and store.forget("Keep") == 2
    assert store.load() == {"clips": {}, "known": []}
    with pytest.raises(ValueError):
        store.forget("edited and exported")
    with pytest.raises(ValueError):
        store.forget("  ")


def test_tags_move_with_a_clip_and_a_copy_keeps_them_in_both(store, tmp_path):
    a, b, c = str(tmp_path / "a.mp4"), str(tmp_path / "b.mp4"), str(tmp_path / "c.mp4")
    store.change([(a, [NOT], "s")], add=["Funny"])
    store.move({a: b})
    assert tags(store, a, [NOT], "s") == [NOT] and tags(store, b, [NOT], "s") == [NOT, "Funny"]
    store.move({b: c}, copy=True)
    assert tags(store, b, [NOT], "s") == [NOT, "Funny"] and tags(store, c, [NOT], "s") == [NOT, "Funny"]
    store.drop(b)
    assert tags(store, b, [NOT], "s") == [NOT] and tags(store, c, [NOT], "s") == [NOT, "Funny"]


def test_nothing_is_written_when_nothing_has_tags(store, tmp_path):
    store.move({str(tmp_path / "a.mp4"): str(tmp_path / "b.mp4")})
    store.drop(str(tmp_path / "a.mp4"))
    assert not os.path.exists(store.path)
