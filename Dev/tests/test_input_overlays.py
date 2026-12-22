"""tray-widget/input_overlays.py: input overlays - the one preset (All
Selected Keys: the keyboard, mouse and controller), the user's own .json
files, what a file may say, and the theme's colours."""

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


WASD = input_capture.QUICK_SELECTIONS["wasd"][1]


def _ids(overlay):
    return {e["id"]: e for e in overlay["elements"]}


def test_the_presets_are_listed_first_and_arent_files(tmp_path):
    listed = input_overlays.list_overlays(user_dir=str(tmp_path))
    assert listed == [{"id": "preset:all", "name": "All Selected Keys", "preset": True},
                      {"id": "preset:wasd-mouse", "name": "WASD+ and Mouse", "preset": True},
                      {"id": "preset:controller", "name": "Controller Only", "preset": True}]
    assert all(input_overlays.path_of(e["id"]) is None for e in listed)
    assert input_capture.DEFAULT_SETTINGS["overlay"] == "preset:wasd-mouse"


def test_wasd_and_mouse_is_the_keys_packed_beside_a_small_mouse():
    overlay = input_overlays.load_overlay("preset:wasd-mouse", settings={"keys": ["F"], "controller": True})
    boxes = _ids(overlay)
    assert overlay["id"] == "preset:wasd-mouse" and overlay["name"] == "WASD+ and Mouse"
    # Its own keys, whatever's allowed - and the mouse's buttons.
    keys = input_overlays.overlay_keys(overlay)
    assert {*WASD, "Mouse1", "Mouse2"} <= set(keys) and "F" not in keys
    assert not input_overlays.overlay_uses_pad(overlay)
    assert boxes["Tab"]["x"] == boxes["Shift"]["x"] == boxes["Ctrl"]["x"] == 0
    assert boxes["Tab"]["y"] < boxes["Shift"]["y"] < boxes["Ctrl"]["y"]
    assert boxes["A"]["y"] == boxes["S"]["y"] == boxes["D"]["y"] == boxes["Shift"]["y"] > boxes["W"]["y"]
    assert boxes["A"]["x"] < boxes["W"]["x"] < boxes["S"]["x"]  # as on a keyboard
    assert boxes["Space"]["y"] == boxes["Ctrl"]["y"] and boxes["Space"]["x"] > boxes["Ctrl"]["x"]
    row = [boxes[k] for k in ("Tab", "Q", "W", "E", "R")]
    assert len({e["y"] for e in row}) == 1 and [e["x"] for e in row] == sorted(e["x"] for e in row)
    placed = [boxes[k] for k in WASD if k not in input_capture.MOUSE_KEYS]
    assert all(_apart(a, b) for i, a in enumerate(placed) for b in placed[i + 1:])
    keys_right = boxes["R"]["x"] + boxes["R"]["w"]
    mouse = [e for e in overlay["elements"] if e["id"].startswith(("Mouse", "Wheel"))]
    assert min(e["x"] for e in mouse) - keys_right < 0.5  # close beside them
    _left, _top, _width, height = input_overlays.bounds(overlay)
    assert height < 3  # the mouse no taller than the three rows of keys


def test_controller_only_is_just_the_controller():
    overlay = input_overlays.load_overlay("preset:controller", settings={"keys": ["W", "Mouse1"], "controller": False})
    assert overlay["id"] == "preset:controller" and input_overlays.overlay_keys(overlay) == []
    assert input_overlays.overlay_uses_pad(overlay) and "Body" in _ids(overlay)


def test_the_preset_is_the_allowed_keys_on_a_keyboard_then_the_mouse():
    keys = [k for k in WASD if k not in input_capture.MOUSE_KEYS] + ["Mouse1", "Mouse2"]
    overlay = input_overlays.load_overlay("preset:all", settings={"keys": keys, "controller": False})
    boxes = _ids(overlay)
    assert input_overlays.overlay_keys(overlay) == keys  # every allowed key, nothing else
    assert boxes["A"]["y"] == boxes["S"]["y"] == boxes["D"]["y"] > boxes["W"]["y"]
    assert boxes["A"]["x"] < boxes["S"]["x"] < boxes["D"]["x"]
    mouse_ids = {*input_capture.MOUSE_KEYS, "MouseBody"}
    keyboard = [e for e in overlay["elements"] if e["id"] in input_capture.KEYS and e["id"] not in mouse_ids]
    mouse = [e for e in overlay["elements"] if e["id"] in mouse_ids]
    assert min(e["x"] for e in keyboard) == 0  # trimmed to the keys used
    assert min(e["x"] for e in mouse) > max(e["x"] + e["w"] for e in keyboard)  # to its right
    for i, a in enumerate(keyboard):
        for b in keyboard[i + 1:]:
            assert _apart(a, b), (a["id"], b["id"])
    assert not input_overlays.overlay_uses_pad(overlay)


def test_the_mouse_has_both_side_buttons_lit_only_if_allowed():
    boxes = {e["id"]: e for e in input_overlays.mouse_elements(["Mouse1", "Mouse4"])}
    assert set(boxes) == {"Mouse1", "Mouse2", "Mouse3", "Mouse4", "Mouse5", "WheelUp", "WheelDown", "MouseBody"}
    assert boxes["Mouse1"]["inputs"] == ["Mouse1"] and boxes["Mouse4"]["inputs"] == ["Mouse4"]
    assert boxes["Mouse2"]["inputs"] == [] and boxes["Mouse5"]["inputs"] == []  # drawn, never lit
    assert boxes["MouseBody"]["kind"] == "panel"
    side = [boxes["Mouse4"], boxes["Mouse5"]]
    assert all(e["x"] + e["w"] < boxes["MouseBody"]["w"] / 2 for e in side)  # on its left side
    assert all(e["y"] > boxes["Mouse1"]["y"] + boxes["Mouse1"]["h"] for e in side)  # below the buttons
    assert boxes["Mouse1"]["corners"][0] > boxes["Mouse1"]["corners"][1]  # its outer corner rounded


def test_no_mouse_without_a_mouse_button():
    overlay = input_overlays.all_keys_overlay(["W", "A"], False)
    assert not any(e["id"].startswith("Mouse") for e in overlay["elements"])


def test_the_controller_has_every_button_both_sticks_and_its_body():
    overlay = input_overlays.load_overlay("preset:all", settings={"keys": ["W", "Mouse1"], "controller": True})
    shown = {name[4:] for e in overlay["elements"] for name in e["inputs"] if name.startswith("pad:")}
    assert set(input_capture.PAD_BUTTONS) <= shown and {"LT", "RT"} <= shown
    sticks = {tuple(e["axes"]) for e in overlay["elements"] if e["kind"] == "stick"}
    assert sticks == {("LX", "LY"), ("RX", "RY")}
    body = _ids(overlay)["Body"]
    assert body["kind"] == "panel" and body["shape"] == "gamepad"
    mouse_right = max(e["x"] + e["w"] for e in overlay["elements"] if e["id"].startswith("Mouse"))
    assert body["x"] > mouse_right  # the controller is right of the mouse
    for e in overlay["elements"]:
        if e["inputs"] and e["inputs"][0].startswith("pad:") and e["id"] not in ("LT", "RT", "LB", "RB"):
            assert body["x"] <= e["x"] and e["x"] + e["w"] <= body["x"] + body["w"], e["id"]  # on the body


def test_the_preset_has_an_outline_and_no_keys_means_empty():
    overlay = input_overlays.all_keys_overlay([], False)
    assert overlay["elements"] == [] and overlay["style"]["outline_width"] > 0


def test_a_missing_or_broken_overlay_falls_back_to_the_preset(tmp_path):
    (tmp_path / "Broken.json").write_text("{nope")
    for overlay_id in ("user:Gone", "user:Broken", "nonsense", None, "preset:wasd", "preset:racing"):
        loaded = input_overlays.load_overlay(overlay_id, user_dir=str(tmp_path),
                                             settings={"keys": ["Q"], "controller": False})
        assert loaded["id"] == input_overlays.DEFAULT_ID and input_overlays.overlay_keys(loaded) == ["Q"]


def test_every_overlay_is_drawn_in_the_themes_colours():
    overlay = input_overlays.normalize_overlay({"style": {"key": "#123456", "pressed": "#654321"},
                                                "elements": [{"kind": "button", "inputs": ["W"],
                                                              "colors": {"key": "#abcdef"}}]})
    colors = {"key": "#111111", "pressed": "#222222", "text": "#333333", "outline": "#444444",
              "background": "#555555"}
    themed = input_overlays.themed(overlay, colors)
    assert {k: themed["style"][k] for k in colors} == colors
    assert themed["elements"][0]["colors"] == {"key": "#abcdef"}  # an element's own still win
    assert overlay["style"]["key"] == "#123456"  # the overlay itself is left as it was


def test_corners_and_outlines_are_checked():
    overlay = input_overlays.normalize_overlay({"style": {"outline_width": 9, "outline": "#ff0000"}, "elements": [
        {"kind": "button", "corners": [1, 0.5, 0, 0.25]}, {"kind": "button", "corners": [1, 2]},
        {"kind": "panel", "inputs": ["W"], "shape": "gamepad"}]})
    assert overlay["style"]["outline_width"] == input_overlays.MAX_OUTLINE and overlay["style"]["outline"] == "#ff0000"
    first, second, panel = overlay["elements"]
    assert first["corners"] == [1.0, 0.5, 0.0, 0.25] and second["corners"] is None
    assert panel["inputs"] == [] and panel["shape"] == "gamepad"  # a panel never lights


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


def test_the_preset_cant_be_saved_over_or_deleted(tmp_path):
    overlay = input_overlays.load_overlay("preset:all")
    with pytest.raises(input_overlays.OverlayError):
        input_overlays.save_user_overlay("preset:all", overlay, str(tmp_path))
    with pytest.raises(input_overlays.OverlayError):
        input_overlays.delete_user_overlay("preset:all", str(tmp_path))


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


def test_the_nav_keys_sit_right_of_the_keyboard_and_dont_overlap():
    keys = ["Backspace", "F12", "Enter", "PrintScreen", "Home", "End", "PageUp", "PageDown", "Up", "Left", "Down",
            "Right"]
    elements = input_overlays.keyboard_elements(keys)
    for i, a in enumerate(elements):
        for b in elements[i + 1:]:
            assert _apart(a, b), (a["id"], b["id"])
    boxes = {e["id"]: e for e in elements}
    assert boxes["Home"]["x"] > boxes["Backspace"]["x"] + boxes["Backspace"]["w"]
    assert boxes["PageUp"]["x"] > boxes["Home"]["x"] and boxes["End"]["y"] > boxes["Home"]["y"]


def test_the_mouse_wheel_ticks_sit_around_its_click():
    boxes = {e["id"]: e for e in input_overlays.mouse_elements(["WheelUp", "WheelDown"])}
    assert boxes["WheelUp"]["inputs"] == ["WheelUp"] and boxes["WheelDown"]["inputs"] == ["WheelDown"]
    assert boxes["Mouse3"]["inputs"] == []
    assert boxes["WheelUp"]["y"] + boxes["WheelUp"]["h"] <= boxes["Mouse3"]["y"]
    assert boxes["Mouse3"]["y"] + boxes["Mouse3"]["h"] <= boxes["WheelDown"]["y"]
    assert input_overlays.all_keys_overlay(["WheelUp"], False)["elements"]  # the wheel alone shows the mouse


def test_the_controller_looks_like_a_playstation_pad():
    boxes = {e["id"]: e for e in input_overlays.gamepad_elements()}
    assert [boxes[i]["label"] for i in ("Y", "B", "A", "X")] == ["△", "○", "✕", "□"]
    assert [boxes[i]["label"] for i in ("LB", "RB", "LT", "RT")] == ["L1", "R1", "L2", "R2"]
    assert boxes["Touchpad"]["kind"] == "panel" and boxes["PS"]["kind"] == "panel"
    left, right = boxes["L"], boxes["R"]
    assert left["y"] == right["y"] and left["x"] < boxes["PS"]["x"] < right["x"]  # side by side, PS between
    assert left["y"] > boxes["DDown"]["y"]  # the sticks below the d-pad and face buttons
    body = boxes["Body"]
    for element in boxes.values():
        assert element["x"] + element["w"] <= body["x"] + body["w"] + 0.01
