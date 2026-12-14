"""tray-widget/input_overlays.py: input overlays as .json files - the shipped
presets (Controller and Racing among them), the user's own, and what a file
may say."""

import json
import os
import sys

import pytest
from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import input_capture  # noqa: E402
import input_overlays  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82")


def _apart(a, b):
    return (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
            or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"])


# ---------------------------------------------------------------------------
# The presets
# ---------------------------------------------------------------------------


def test_every_preset_ships_as_a_json_file_and_is_listed_in_order():
    listed = input_overlays.list_overlays(user_dir="/nonexistent")
    assert [o["id"] for o in listed] == input_overlays.PRESET_ORDER
    assert all(o["preset"] for o in listed)
    for name in input_overlays.PRESET_SOURCES:
        path = os.path.join(input_overlays.PRESETS_DIR, f"{name}.json")
        with open(path, encoding="utf-8") as f:
            assert json.load(f)["format"] == input_overlays.FORMAT


@pytest.mark.parametrize("name", sorted(input_overlays.PRESET_SOURCES))
def test_the_shipped_presets_are_what_their_sources_make(name):
    # The files are the presets: this keeps them and the code that made them in step.
    assert input_overlays.load_overlay(f"preset:{name}")["elements"] == input_overlays.preset_overlay(name)["elements"]


@pytest.mark.parametrize("name", sorted(input_overlays.PRESET_SOURCES))
def test_no_preset_has_overlapping_elements(name):
    elements = input_overlays.load_overlay(f"preset:{name}")["elements"]
    for i, a in enumerate(elements):
        for b in elements[i + 1:]:
            assert _apart(a, b), (a["id"], b["id"])


@pytest.mark.parametrize("name", ["wasd", "fps", "moba", "mouse", "arrows"])
def test_the_keyboard_presets_have_their_allowed_keys_where_they_are_on_a_keyboard(name):
    overlay = input_overlays.load_overlay(f"preset:{name}")
    assert input_overlays.overlay_keys(overlay) == input_capture.PRESETS[name]
    assert not input_overlays.overlay_uses_pad(overlay)


def test_a_keyboard_is_laid_out_like_one_with_the_mouse_to_its_right():
    boxes = {e["id"]: e for e in input_overlays.keyboard_elements(["W", "A", "S", "D", "Mouse1", "Mouse2"])}
    assert boxes["A"]["y"] == boxes["S"]["y"] == boxes["D"]["y"] > boxes["W"]["y"] == 0
    assert boxes["A"]["x"] < boxes["S"]["x"] < boxes["D"]["x"]
    assert min(b["x"] for b in boxes.values()) == 0  # trimmed to the keys used
    assert boxes["Mouse1"]["x"] > boxes["D"]["x"] + boxes["D"]["w"] and boxes["Mouse2"]["x"] > boxes["Mouse1"]["x"]


def test_the_controller_preset_has_every_button_and_both_sticks():
    overlay = input_overlays.load_overlay("preset:controller")
    shown = {name[4:] for e in overlay["elements"] for name in e["inputs"]}
    assert set(input_capture.PAD_BUTTONS) <= shown and {"LT", "RT"} <= shown
    sticks = {tuple(e["axes"]) for e in overlay["elements"] if e["kind"] == "stick"}
    assert sticks == {("LX", "LY"), ("RX", "RY")}
    assert input_overlays.overlay_uses_pad(overlay) and input_overlays.overlay_keys(overlay) == []


def test_the_racing_preset_is_four_bars_from_keys_and_a_controller():
    overlay = input_overlays.load_overlay("preset:racing")
    bars = {e["id"]: e for e in overlay["elements"]}
    assert set(bars) == {"accelerate", "brake", "left", "right"} and all(e["kind"] == "bar" for e in bars.values())
    assert bars["accelerate"]["inputs"] == ["Up", "W", "pad:RT", "pad:A"] and bars["left"]["direction"] == "left"
    assert set(input_overlays.overlay_keys(overlay)) <= set(input_capture.PRESETS["racing"])


def test_a_missing_or_broken_overlay_falls_back_to_the_default(tmp_path):
    (tmp_path / "Broken.json").write_text("{nope")
    for overlay_id in ("user:Gone", "user:Broken", "nonsense", None):
        assert input_overlays.load_overlay(overlay_id, user_dir=str(tmp_path))["id"] == input_overlays.DEFAULT_ID
    # And with no presets at all, still a keyboard.
    built_in = input_overlays.load_overlay("preset:x", presets_dir=str(tmp_path / "none"), user_dir=str(tmp_path))
    assert input_overlays.overlay_keys(built_in) == input_capture.PRESETS["wasd"]


# ---------------------------------------------------------------------------
# What a file may say
# ---------------------------------------------------------------------------


def test_elements_are_checked():
    overlay = input_overlays.normalize_overlay({"name": " Mine ", "elements": [
        {"id": "a", "kind": "rocket", "inputs": ["W", "W", "pad:LX-", "pad:Nope", "rm -rf", 5], "x": -3, "y": 999,
         "w": 0, "h": "big", "label": "x" * 99, "shape": "star", "direction": "sideways", "axes": ["LY", "LX"],
         "image": "../../secret.png", "pressed_image": "ok.png", "colors": {"key": "#ABCDEF", "text": "red"}},
        {"id": "a", "kind": "stick"}, "not an element"]})
    first, second = overlay["elements"]
    assert overlay["name"] == "Mine"
    assert first["kind"] == "button" and first["inputs"] == ["W", "pad:LX-"]
    assert (first["x"], first["y"], first["w"], first["h"]) == (0.0, input_overlays.MAX_UNITS,
                                                               input_overlays.MIN_SIZE, 0.88)
    assert len(first["label"]) == input_overlays.MAX_LABEL
    assert first["shape"] == "rounded" and first["direction"] == "up" and first["axes"] == ["LX", "LY"]
    assert first["image"] is None and first["pressed_image"] == "ok.png"
    assert first["colors"] == {"key": "#abcdef"}
    assert second["id"] == "a-2" and second["shape"] == "circle"  # ids stay unique; sticks are round


@pytest.mark.parametrize("data", [None, [], {"elements": "x"}, {"format": "something-else", "elements": []}])
def test_what_isnt_an_overlay_is_refused(data):
    with pytest.raises(input_overlays.OverlayError):
        input_overlays.normalize_overlay(data)


def test_a_newer_overlay_asks_for_a_newer_clipem():
    with pytest.raises(input_overlays.OverlayError, match="newer"):
        input_overlays.normalize_overlay({"version": input_overlays.VERSION + 1, "elements": []})


def test_only_real_used_images_are_kept():
    good = input_overlays.data_url(PNG, "a.png")
    overlay = input_overlays.normalize_overlay({"elements": [{"kind": "button", "image": "a.png",
                                                              "pressed_image": "b.png"}],
                                                "images": {"a.png": good, "b.png": "data:text/html;base64,PGI+",
                                                           "unused.png": good}})
    assert overlay["images"] == {"a.png": good}
    assert input_overlays.image_bytes(overlay, "a.png") == PNG and input_overlays.image_bytes(overlay, "b.png") is None


def test_images_can_be_files_next_to_the_json(tmp_path):
    (tmp_path / "pad.png").write_bytes(PNG)
    (tmp_path / "mine.json").write_text(json.dumps({"name": "Pad", "elements": [{"kind": "button", "image": "pad.png"}]}))
    overlay = input_overlays.read_file(str(tmp_path / "mine.json"))
    assert input_overlays.image_bytes(overlay, "pad.png") == PNG
    assert input_overlays.embedded(overlay)["images"]["pad.png"].startswith("data:image/png;base64,")


@pytest.mark.parametrize("name, safe", [("a.png", True), ("A b.JPG", True), ("../a.png", False), ("a/b.png", False),
                                        ("a.exe", False), (".png", False), ("", False), (None, False)])
def test_image_names_are_plain_file_names(name, safe):
    assert (input_overlays.safe_image_name(name) is not None) == safe


def test_too_big_an_image_isnt_kept():
    huge = input_overlays.data_url(b"\x89PNG" + bytes(input_overlays.MAX_IMAGE_BYTES), "huge.png")
    assert input_overlays.decode_data_url(huge) is None


# ---------------------------------------------------------------------------
# The user's own
# ---------------------------------------------------------------------------


def test_saving_listing_and_deleting_the_users_overlays(tmp_path):
    overlay = input_overlays.normalize_overlay({"name": "My Pad", "elements": [
        {"kind": "button", "inputs": ["W"], "image": "w.png"}], "images": {"w.png": input_overlays.data_url(PNG, "w.png")}})
    overlay_id = input_overlays.unique_user_id("My Pad", str(tmp_path))
    assert overlay_id == "user:My Pad"
    input_overlays.save_user_overlay(overlay_id, overlay, str(tmp_path))
    assert input_overlays.unique_user_id("My Pad", str(tmp_path)) == "user:My Pad 2"
    listed = input_overlays.list_overlays(user_dir=str(tmp_path))
    assert listed[-1] == {"id": "user:My Pad", "name": "My Pad", "preset": False}
    loaded = input_overlays.load_overlay(overlay_id, user_dir=str(tmp_path))
    assert loaded["elements"] == overlay["elements"] and input_overlays.image_bytes(loaded, "w.png") == PNG
    input_overlays.delete_user_overlay(overlay_id, str(tmp_path))
    assert not os.listdir(tmp_path)


def test_presets_cant_be_saved_over_or_deleted(tmp_path):
    overlay = input_overlays.load_overlay("preset:racing")
    with pytest.raises(input_overlays.OverlayError):
        input_overlays.save_user_overlay("preset:racing", overlay, str(tmp_path))
    with pytest.raises(input_overlays.OverlayError):
        input_overlays.delete_user_overlay("preset:racing", str(tmp_path))


@pytest.mark.parametrize("overlay_id", ["user:../x", "user:", "preset:a/b", "other:x", "user:.hidden", 7])
def test_ids_cant_point_outside_the_overlay_folders(overlay_id):
    assert input_overlays.path_of(overlay_id) is None
    assert input_capture.clean_overlay_id(overlay_id) is None


def test_an_exported_file_is_the_whole_overlay_one_element_a_line(tmp_path):
    (tmp_path / "pad.png").write_bytes(PNG)
    (tmp_path / "src.json").write_text(json.dumps({"name": "Pad", "elements": [
        {"kind": "button", "inputs": ["W"], "image": "pad.png"}, {"kind": "label", "label": "Hi", "x": 2}]}))
    out = tmp_path / "out" / "shared.json"
    out.parent.mkdir()
    input_overlays.export_overlay(input_overlays.read_file(str(tmp_path / "src.json")), str(out))
    text = out.read_text(encoding="utf-8")
    assert sum(1 for line in text.splitlines() if line.startswith('  {"id"')) == 2
    again = input_overlays.read_file(str(out))  # no pad.png next to it: the image is in the file
    assert input_overlays.image_bytes(again, "pad.png") == PNG and again["name"] == "Pad"


def test_new_elements_get_ids_of_their_own():
    overlay = input_overlays.normalize_overlay({"elements": [{"id": "Button1"}]})
    element = input_overlays.new_element("button", overlay)
    assert element["id"] == "Button2"
    stick = input_overlays.new_element("stick", overlay)
    assert stick["inputs"] == ["pad:LS"] and stick["shape"] == "circle"


@pytest.mark.parametrize("name, label", [("W", "W"), ("Up", "↑ (Up)"), ("pad:A", "Pad A"),
                                         ("pad:LX-", "Pad left stick ←"), ("pad:RT", "Pad right trigger")])
def test_inputs_read_well_in_a_list(name, label):
    assert input_overlays.input_label(name) == label
    assert name in input_overlays.all_inputs()
