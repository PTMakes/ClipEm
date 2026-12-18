"""Settings > Input Overlay's overlay editor (tray-widget/input_overlay_editor.py):
choosing, making and changing overlays - each a .json file - with presets
never changed, and nothing written until Settings' Save."""

import json
import os
import sys

import pytest
from conftest import TRAY_WIDGET_DIR, show_window

sys.path.insert(0, TRAY_WIDGET_DIR)
import input_capture  # noqa: E402
import input_overlay_editor  # noqa: E402
import input_overlays  # noqa: E402

REAL_POPUP_MENU = input_overlay_editor.popup_menu  # the editor fixture fakes it

pytest.importorskip("PIL")

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82")


class FakeDialogs:
    def __init__(self):
        self.answers = {"confirm": True, "string": None, "open": None, "save": None, "color": None}
        self.errors = []

    def confirm(self, title, text):
        return self.answers["confirm"]

    def error(self, title, text):
        self.errors.append(text)

    def ask_string(self, title, prompt, initial=""):
        return self.answers["string"]

    def open_file(self, title, filetypes):
        return self.answers["open"]

    def save_file(self, title, initialfile):
        return self.answers["save"]

    def color(self, initial, title):
        return self.answers["color"]


class FakeTester:
    def __init__(self):
        self.running, self.started = False, []

    def start(self, overlay, settings):
        self.running = True
        self.started.append((overlay, settings))

    def refresh(self, overlay, settings):
        self.refreshed = settings

    def unavailable(self):
        return None

    def stop(self, quiet=False):
        self.running = False


@pytest.fixture
def editor(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    # A real menu would wait for a click on Windows (tk_popup is modal there).
    menus = []
    monkeypatch.setattr(input_overlay_editor, "popup_menu", lambda menu, x, y: menus.append(menu))
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    dialogs = FakeDialogs()
    user_dir = tmp_path / "input-overlays"
    made = input_overlay_editor.OverlayEditor(root, {"overlay": "preset:racing", "scale": 1.5, "keys": ["W", "A"]},
                                              dialogs=dialogs, user_dir=str(user_dir), tester=FakeTester())
    made.pack()
    made.dialogs_fake, made.user_path, made.menus_shown = dialogs, user_dir, menus
    root.update()
    yield made
    try:
        root.destroy()
    except tk.TclError:
        pass


def test_it_opens_on_settings_overlay_and_saves_what_it_shows(editor):
    # An old preset (Racing) is All Selected Keys now.
    assert editor.current_id == "preset:all" and editor.overlay_var.get() == "All Selected Keys (preset)"
    assert editor.value() == {"overlay": "preset:all", "position": "bottom-left", "x": None, "y": None, "scale": 1.5,
                              "opacity": 0.85}
    editor.new_overlay("blank", "Mine")
    assert editor.value()["overlay"] == "user:Mine"
    editor.overlay_combo.current(0)
    editor._on_pick()
    assert editor.value()["overlay"] == "preset:all"
    editor.scale_var.set("9000")
    with pytest.raises(ValueError, match="Size"):
        editor.value()


def test_changing_a_preset_changes_the_users_own_copy(editor):
    editor.select("W")
    editor.set_property("label", "GO")
    assert editor.current_id == "user:All Selected Keys (edited)" and editor.selected == "W"
    assert editor.element()["label"] == "GO"
    assert input_overlays.load_overlay("preset:all", settings={"keys": ["W"], "controller": False})[
        "elements"][0]["label"] == "W"  # the preset as it was
    assert editor.changed == {"user:All Selected Keys (edited)"}
    assert "Presets stay" not in editor.status_label.cget("text")
    assert not editor.user_path.exists()  # nothing written before Save
    editor.save_files()
    saved = input_overlays.load_overlay("user:All Selected Keys (edited)", user_dir=str(editor.user_path))
    assert saved["elements"][0]["label"] == "GO" and saved["name"] == "All Selected Keys (edited)"


def test_elements_are_added_copied_moved_sized_and_removed(editor):
    editor.new_overlay("blank", "Pad")
    assert editor.current_id == "user:Pad" and editor.current["elements"] == []
    button = editor.add_element("button")
    bar = editor.add_element("bar")
    assert [e["id"] for e in editor.current["elements"]] == [button["id"], bar["id"]] and editor.selected == bar["id"]
    assert bar["y"] > button["y"]  # under what's there
    editor.move_to(2.03, 1.51)
    assert (editor.element()["x"], editor.element()["y"]) == (2.05, 1.5)  # snapped
    editor.resize_to(3, -1)
    assert (editor.element()["w"], editor.element()["h"]) == (3.0, input_overlays.MIN_SIZE)
    editor.nudge(-5, 0)
    assert editor.element()["x"] == 0.0  # never off the top left
    copy = editor.duplicate_element()
    assert copy["id"] == f"{bar['id']}-2" and copy["w"] == 3.0
    editor.delete_element()
    editor.select(button["id"])
    editor.delete_element()
    assert [e["id"] for e in editor.current["elements"]] == [bar["id"]] and editor.selected is None


def test_an_elements_settings(editor):
    editor.new_overlay("blank", "Pad")
    editor.add_element("button")
    inputs, bad = editor.parse_inputs("W, pad:A; Banana, pad:LX-")
    assert inputs == ["W", "pad:A", "pad:LX-"] and bad == ["Banana"]
    editor.prop_vars["inputs"].set("W, Banana")
    editor._on_inputs_typed()
    assert editor.element()["inputs"] == [] and "Banana" in editor.status_label.cget("text")
    editor.prop_vars["inputs"].set("W, pad:A")
    editor._on_inputs_typed()
    editor.prop_vars["add_input"].set(input_overlays.input_label("Space"))
    editor._on_add_input()
    assert editor.element()["inputs"] == ["W", "pad:A", "Space"]
    editor.prop_vars["kind"].set("Stick")
    editor._set_from_combo("kind", input_overlay_editor.KIND_LABELS)
    assert editor.element()["kind"] == "stick" and editor.element()["shape"] == "circle"
    editor.prop_vars["stick"].set("Right stick")
    editor._on_stick()
    assert editor.element()["axes"] == ["RX", "RY"]
    editor.prop_vars["w"].set("2.5")
    editor._on_number("w")
    assert editor.element()["w"] == 2.5
    editor.prop_vars["font_size"].set("50")
    editor._on_font_size()
    assert editor.element()["font_size"] == 0.5
    editor.dialogs_fake.answers["color"] = "#FF0000"
    editor.pick_element_color("pressed", "Pressed")
    assert editor.element()["colors"] == {"pressed": "#ff0000"}
    editor.clear_element_colors()
    assert editor.element()["colors"] == {}
    editor.prop_vars["kind"].set("Label")
    editor._set_from_combo("kind", input_overlay_editor.KIND_LABELS)
    assert editor.element()["inputs"] == []  # a label never lights


def test_a_chosen_image_goes_in_the_overlay(editor, tmp_path):
    editor.new_overlay("blank", "Pad")
    editor.add_element("button")
    picture = tmp_path / "my key.png"
    picture.write_bytes(PNG)
    editor.choose_image("image", str(picture))
    name = editor.element()["image"]
    assert name == "my-key.png" and editor.current["images"][name].startswith("data:image/png;base64,")
    (tmp_path / "notes.txt").write_text("x")
    editor.choose_image("pressed_image", str(tmp_path / "notes.txt"))
    assert editor.element()["pressed_image"] is None and editor.dialogs_fake.errors
    editor.redraw()  # draws with it
    editor.save_files()
    picture.unlink()
    saved = input_overlays.load_overlay("user:Pad", user_dir=str(editor.user_path))
    assert input_overlays.image_bytes(saved, "my-key.png") == PNG  # the .json is the whole overlay
    editor.set_image("image", None)
    assert editor.element()["image"] is None


def test_new_from_the_allowed_keys(editor):
    editor.keys_source = lambda: ["Q", "E", "Mouse1"]
    editor.new_overlay("keys", "Mine")
    assert input_overlays.overlay_keys(editor.current) == ["Q", "E", "Mouse1"]
    editor.dialogs_fake.answers["string"] = None
    assert editor.new_overlay("copy") is None  # cancelled: nothing made
    editor.dialogs_fake.answers["string"] = "Copied"
    assert editor.new_overlay("copy") == "user:Copied"
    assert input_overlays.overlay_keys(editor.current) == ["Q", "E", "Mouse1"]


def test_renaming_deleting_and_presets_that_cant_be(editor):
    editor.rename_overlay("Nope")
    editor.delete_overlay(ask=False)
    assert editor.current_id == "preset:all" and editor.current["name"] == "All Selected Keys"  # the preset stays
    assert str(editor.rename_button.cget("state")) == "disabled"
    editor.new_overlay("blank", "Old")
    editor.save_files()
    editor.rename_overlay("New name")
    assert editor.current["name"] == "New name" and editor.overlay_var.get() == "New name"
    editor.dialogs_fake.answers["confirm"] = False
    editor.delete_overlay()
    assert editor.current_id == "user:Old"
    editor.dialogs_fake.answers["confirm"] = True
    editor.delete_overlay()
    assert editor.current_id == input_overlays.DEFAULT_ID and editor.value()["overlay"] == input_overlays.DEFAULT_ID
    assert (editor.user_path / "Old.json").exists()  # until Save
    editor.save_files()
    assert not (editor.user_path / "Old.json").exists()


def test_import_and_export(editor, tmp_path):
    source = tmp_path / "friend.json"
    source.write_text(json.dumps({"format": input_overlays.FORMAT, "version": 1, "name": "Friend's",
                                  "elements": [{"kind": "button", "inputs": ["F"], "label": "F"}]}))
    assert editor.import_overlay(str(source)) == "user:Friends"
    assert editor.current["name"] == "Friend's"
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]")
    assert editor.import_overlay(str(bad)) is None and "isn't" in editor.dialogs_fake.errors[-1]
    out = tmp_path / "out.json"
    editor.export_overlay(str(out))
    assert input_overlays.read_file(str(out))["elements"][0]["inputs"] == ["F"]


def test_a_drag_moves_and_its_corner_sizes(editor):
    show_window(editor.winfo_toplevel())
    editor.new_overlay("blank", "Pad")
    element = editor.add_element("button")
    editor.redraw()
    unit, ox, oy = editor._view
    canvas = editor.canvas
    x0, y0 = ox + element["x"] * unit + 5, oy + element["y"] * unit + 5

    def drag(x, y, to_x, to_y):
        for kind, at in (("ButtonPress-1", (x, y)), ("B1-Motion", ((x + to_x) / 2, (y + to_y) / 2)),
                         ("B1-Motion", (to_x, to_y)), ("ButtonRelease-1", (to_x, to_y))):
            canvas.event_generate(f"<{kind}>", x=round(at[0]), y=round(at[1]))
            canvas.update()

    drag(x0, y0, x0 + 2 * unit, y0 + unit)
    moved = editor.element(element["id"])
    assert (moved["x"], moved["y"]) == (2.0, 1.0)
    unit, ox, oy = editor._view
    corner = (ox + (moved["x"] + moved["w"]) * unit, oy + (moved["y"] + moved["h"]) * unit)
    width = moved["w"]
    drag(*corner, corner[0] + unit, corner[1])
    assert editor.element(element["id"])["w"] == pytest.approx(width + 1, abs=0.06)
    drag(2, 2, 3, 3)  # nothing there: nothing chosen, and what to add offered
    assert editor.selected is None and editor.add_list_shown()


def test_the_picture_is_drawn_in_ui_customizations_colours(editor):
    colors = {"key": "#ff0000", "pressed": "#00ff00", "text": "#0000ff", "outline": "#ffff00",
              "background": "#000000"}
    editor.colors_source = lambda: colors
    editor.redraw()
    picture, _left, _top = editor.render(editor._view[0])
    data = picture.tobytes()
    pixels = {tuple(data[i:i + 3]) for i in range(0, len(data), 4)}
    assert (255, 0, 0) in pixels and (255, 255, 0) in pixels  # its keys, outlined


def test_the_preset_follows_the_allowed_keys(editor):
    editor.keys_source = lambda: ["W", "A", "Mouse1"]
    editor.controller_source = lambda: True
    editor.keys_changed()
    ids = {e["id"] for e in editor.current["elements"]}
    assert {"W", "A", "Mouse1", "MouseBody", "Body", "LT"} <= ids


def test_an_empty_spot_offers_what_to_add_there(editor):
    editor.new_overlay("blank", "Mine")
    editor.redraw()
    unit, ox, oy = editor._view
    editor.show_add_menu(ox + 2 * unit, oy + unit)
    assert editor.add_list_shown() and editor._add_at == (2.0, 1.0)
    # A list on the picture itself, headed "Add:" - not a popup over other apps.
    assert editor.add_list.master is editor.canvas and editor.canvas.find_withtag("addlist")
    assert editor.add_list.winfo_children()[0].cget("text") == "Add:"
    editor.redraw()
    assert editor.canvas.find_withtag("addlist")  # kept through a redraw
    editor.add_list_buttons["label"].invoke()  # picked: added there, and the list goes
    assert not editor.add_list_shown() and editor.element()["kind"] == "label"
    assert (editor.element()["x"], editor.element()["y"]) == (2.0, 1.0)
    editor.show_add_menu(ox + 2 * unit, oy + unit)
    editor._press(_event(ox + 9 * unit, oy + 3 * unit))  # a click away only closes it
    assert not editor.add_list_shown() and editor._drag is None
    element = editor.add_element("button", editor._add_at)
    assert (element["x"], element["y"]) == (2.0, 1.0) and editor.selected == element["id"]
    # Right-click on an empty spot too; on an element it chooses it.
    event = type("E", (), {"x": ox + 10 * unit, "y": oy + 10 * unit})()
    editor._right_press(event)
    assert editor.add_list_shown() and editor.selected is None
    event.x, event.y = ox + 2.2 * unit, oy + 1.2 * unit
    editor._right_press(event)
    assert editor.selected == element["id"] and not editor.add_list_shown()


def test_copy_remove_and_scale_show_under_the_picture_while_any_are_chosen(editor):
    editor.select("W")
    # In one place under the picture - never moved about over it.
    assert editor.element_tools.winfo_manager() == "pack" and editor.element_tools.master is editor.details_button.master
    assert not editor.canvas.find_withtag("tools")
    editor.select("A")
    assert editor.element_tools.winfo_manager() == "pack"
    editor.select(None)
    assert not editor.element_tools.winfo_manager()


def test_scale_sizes_the_chosen_together_gaps_and_all(editor):
    ids = _three(editor)[:2]  # buttons at x 0 and 2
    editor.select_many(ids)
    before = [dict(editor.element(i)) for i in ids]
    editor.scale_selection(2.0)
    after = [editor.element(i) for i in ids]
    assert after[0]["x"] == before[0]["x"] and after[1]["x"] == pytest.approx(before[1]["x"] * 2)
    assert after[0]["w"] == pytest.approx(before[0]["w"] * 2) and after[1]["h"] == pytest.approx(before[1]["h"] * 2)
    editor.scale_selection(0.5)
    editor.scale_selection(0.001)  # never smaller than MIN_SIZE
    assert min(e["w"] for e in editor.chosen()) >= input_overlays.MIN_SIZE - 1e-9
    editor.undo()
    editor.undo()
    editor.undo()
    assert [editor.element(i)["w"] for i in ids] == pytest.approx([b["w"] for b in before])


def test_the_box_round_several_chosen_sizes_them_by_its_corner(editor):
    ids = _three(editor)[:2]
    editor.select_many(ids)
    editor.redraw()
    unit, ox, oy = editor._view
    left, top, right, bottom = editor._group_box()
    corner = (ox + right * unit + 3, oy + bottom * unit + 3)
    assert editor._at(*corner) == (editor.selected, "group")
    width = right - left
    editor._press(_event(*corner))
    editor._motion(_event(corner[0] + width * unit, corner[1] + (bottom - top) * unit))  # twice as big
    editor._release(_event(corner[0] + width * unit, corner[1] + (bottom - top) * unit))
    new = editor._group_box()
    assert new[0] == left and new[2] - new[0] == pytest.approx(2 * width, abs=0.1)
    assert editor.element(ids[1])["x"] == pytest.approx(2 * editor.element(ids[0])["x"] + 4.0, abs=0.1)


def test_element_settings_are_closed_until_opened(editor):
    assert not editor.props.winfo_manager() and not editor.details_open
    editor.toggle_details()
    assert editor.props.winfo_manager() == "pack" and editor.details_button.cget("text").startswith("▾")
    editor.toggle_details()
    assert not editor.details_open


def test_test_it_starts_and_stops_the_on_screen_overlay(editor):
    editor.toggle_test()
    started = editor.tester.started
    assert started and started[0][1]["keys"] == ["W", "A"] and editor.test_button.cget("text") == "Stop Test"
    editor.toggle_test()
    assert not editor.tester.running and editor.test_button.cget("text") == "Test It"


def test_test_it_follows_corner_size_and_opacity(editor):
    editor.toggle_test()
    editor.position_var.set("Top right")
    assert editor.tester.refreshed["position"] == "top-right"
    editor.scale_var.set("150")  # typed: no Spinbox command
    assert editor.tester.refreshed["scale"] == 1.5
    editor.opacity_var.set("40")
    assert editor.tester.refreshed["opacity"] == 0.4


def test_the_new_menu_isnt_left_holding_no_grab(editor, monkeypatch):
    # The New menu used to let go of its grab straight away - and then stayed on the screen.
    calls = []
    monkeypatch.setattr(editor.new_menu, "tk_popup", lambda x, y: calls.append("popup"))
    monkeypatch.setattr(editor.new_menu, "grab_release", lambda: calls.append("release"))
    monkeypatch.setattr(input_overlay_editor, "popup_menu", REAL_POPUP_MENU)
    editor._show_new_menu()
    assert calls == ["popup"]


def test_settings_save_writes_the_overlays_and_the_tray_reads_the_choice(editor, tmp_path, monkeypatch):
    editor.new_overlay("blank", "Pad")
    editor.add_element("label")
    editor.save_files()
    value = input_capture.normalize_settings(editor.value())
    assert value["overlay"] == "user:Pad"
    assert os.path.isfile(input_overlays.path_of("user:Pad", user_dir=str(editor.user_path)))


# --- choosing several, undo and redo, the Save-first bar, the dragged spot ---


def _event(x, y, state=0):
    return type("E", (), {"x": x, "y": y, "state": state})()


def _spot(editor, element_id, fx=0.5, fy=0.5):
    """Canvas pixels inside an element (fx, fy of its box)."""
    unit, ox, oy = editor._view or editor._fit()
    e = editor.element(element_id) or next(e for e in editor.current["elements"] if e["id"] == element_id)
    return ox + (e["x"] + e["w"] * fx) * unit, oy + (e["y"] + e["h"] * fy) * unit


def _three(editor):
    editor.new_overlay("blank", "Mine")
    for x in (0.0, 2.0, 4.0):
        editor.add_element("button", (x, 0.0))
    editor.add_element("label", (0.0, 3.0))
    editor.redraw()
    return [e["id"] for e in editor.current["elements"]]


def test_dragging_across_an_empty_spot_chooses_what_the_box_touches(editor):
    ids = _three(editor)
    unit, ox, oy = editor._view
    editor._press(_event(ox + 6 * unit, oy + 2.4 * unit))  # empty: below the buttons, right of the label
    editor._motion(_event(ox + 1.5 * unit, oy - 0.05 * unit))  # up and left, across the 2nd and 3rd buttons
    assert editor.selection == ids[1:3]
    editor._release(_event(ox + 1.5 * unit, oy - 0.05 * unit))
    assert editor.selection == ids[1:3] and editor.selected in ids[1:3]
    assert not editor.add_list_shown()  # a drag isn't a click: no Add list
    # A click on an empty spot still offers Add, and chooses nothing.
    editor._press(_event(ox + 6 * unit, oy + 2.4 * unit))
    editor._release(_event(ox + 6 * unit, oy + 2.4 * unit))
    assert editor.selection == [] and editor.add_list_shown()


def test_shift_or_ctrl_click_adds_and_takes_away_and_ctrl_a_chooses_all(editor):
    ids = _three(editor)
    editor._press(_event(*_spot(editor, ids[0])))
    editor._release(_event(*_spot(editor, ids[0])))
    editor._press(_event(*_spot(editor, ids[2]), state=input_overlay_editor.SHIFT))
    assert editor.selection == [ids[0], ids[2]] and editor.selected == ids[2]
    editor._press(_event(*_spot(editor, ids[3]), state=input_overlay_editor.CONTROL))
    assert editor.selection == [ids[0], ids[2], ids[3]]
    editor._press(_event(*_spot(editor, ids[0]), state=input_overlay_editor.SHIFT))  # again: taken away
    assert editor.selection == [ids[2], ids[3]] and editor.selected == ids[3]  # it wasn't the shown one
    editor._press(_event(*_spot(editor, ids[3]), state=input_overlay_editor.SHIFT))  # the shown one goes
    assert editor.selection == [ids[2]] and editor.selected == ids[2]
    editor.select_all()
    assert editor.selection == ids
    assert "3 more chosen" in editor.props_title.cget("text")


def test_dragging_one_of_the_chosen_moves_them_all_and_none_past_the_edge(editor):
    ids = _three(editor)
    editor.select_many(ids[1:3])
    unit = editor._view[0]
    x, y = _spot(editor, ids[1])
    editor._press(_event(x, y))
    assert editor.selection == ids[1:3]  # pressing one of them keeps them all
    editor._motion(_event(x + unit, y + 2 * unit))
    editor._release(_event(x + unit, y + 2 * unit))
    moved = {e["id"]: (e["x"], e["y"]) for e in editor.current["elements"]}
    assert moved[ids[1]] == (3.0, 2.0) and moved[ids[2]] == (5.0, 2.0)
    assert moved[ids[0]] == (0.0, 0.0)  # not chosen: left
    # Far left: the leftmost stops at 0, and the other keeps its distance.
    x, y = _spot(editor, ids[1])
    editor._press(_event(x, y))
    editor._motion(_event(x - 20 * unit, y))
    editor._release(_event(x - 20 * unit, y))
    moved = {e["id"]: e["x"] for e in editor.current["elements"]}
    assert moved[ids[1]] == 0.0 and moved[ids[2]] == 2.0


def test_nudge_remove_and_copy_work_on_all_the_chosen(editor):
    ids = _three(editor)
    editor.select_many(ids[:2])
    editor.nudge(0.5, 0.25)
    xs = {e["id"]: (e["x"], e["y"]) for e in editor.current["elements"]}
    assert xs[ids[0]] == (0.5, 0.25) and xs[ids[1]] == (2.5, 0.25) and xs[ids[2]] == (4.0, 0.0)
    editor.nudge(-5, 0)  # the leftmost stops at 0, the rest keep their distance
    xs = {e["id"]: e["x"] for e in editor.current["elements"]}
    assert xs[ids[0]] == 0.0 and xs[ids[1]] == 2.0
    copied = editor.duplicate_element()
    assert len(editor.current["elements"]) == 6 and len(editor.selection) == 2
    assert copied["id"] == editor.selected and copied["id"] not in ids
    editor.delete_element()
    assert [e["id"] for e in editor.current["elements"]] == ids


def test_undo_and_redo_step_through_changes(editor):
    ids = _three(editor)
    editor.select(ids[0])
    editor.nudge(1, 0)
    editor.nudge(1, 0)  # a run of nudges: one step
    editor.set_property("label", "G")
    editor.set_property("label", "GO")  # typing: one step
    assert editor.element(ids[0])["x"] == 2.0 and editor.element(ids[0])["label"] == "GO"
    assert editor.undo_button.cget("state") == "normal" and editor.redo_button.cget("state") == "disabled"
    assert editor.undo()
    assert editor.element(ids[0])["label"] == "" and editor.element(ids[0])["x"] == 2.0
    assert editor.selected == ids[0]  # still chosen
    assert editor.undo()
    assert editor.element(ids[0])["x"] == 0.0
    assert editor.redo() and editor.element(ids[0])["x"] == 2.0
    assert editor.redo() and editor.element(ids[0])["label"] == "GO"
    assert not editor.redo() and editor.redo_button.cget("state") == "disabled"
    editor.undo()
    editor.delete_element()  # a new change: nothing left to redo
    assert not editor._redo


def test_undo_takes_back_the_presets_copy_and_new_overlays(editor):
    assert editor.is_preset()
    editor.select("W")
    editor.nudge(1, 0)  # makes "(edited)"
    assert not editor.is_preset() and editor.current_id in editor.changed
    editor.undo()
    assert editor.current_id == "preset:all" and not editor.changed
    assert all(e["preset"] for e in editor.entries)
    editor.new_overlay("blank", "Fresh")
    editor.rename_overlay("Renamed")
    editor.undo()
    assert editor.current["name"] == "Fresh"
    editor.undo()
    assert editor.current_id == "preset:all" and not any(e["name"] == "Fresh" for e in editor.entries)
    editor.redo()
    assert editor.current["name"] == "Fresh"


def test_ctrl_z_y_and_shift_z_are_undo_and_redo(editor):
    ids = _three(editor)
    editor.select(ids[0])
    editor.nudge(1, 0)
    root = editor.winfo_toplevel()
    root.deiconify()  # keys go only to a shown window
    root.update()
    editor.canvas.focus_force()
    root.update()
    editor.canvas.event_generate("<Control-z>")
    assert editor.element(ids[0])["x"] == 0.0
    editor.canvas.event_generate("<Control-y>")
    assert editor.element(ids[0])["x"] == 1.0
    editor.undo()
    editor.canvas.event_generate("<Control-Shift-Z>")
    assert editor.element(ids[0])["x"] == 1.0


def test_the_bar_says_to_save_while_the_allowed_keys_arent_saved(editor):
    keys = ["W", "A"]
    editor.keys_source = lambda: keys
    editor.controller_source = lambda: False
    editor.keys_changed()
    assert not editor.notice.winfo_manager()  # as saved
    keys.append("S")
    editor.keys_changed()
    assert editor.notice.winfo_manager() == "pack" and "Save" in editor.notice_label.cget("text")
    editor.mark_saved(["W", "A", "S"], False)
    assert not editor.notice.winfo_manager()
    editor.controller_source = lambda: True  # controllers too
    editor.keys_changed()
    assert editor.notice.winfo_manager() == "pack"


def test_add_and_undo_are_above_the_picture_test_it_right_of_it_and_settings_below(editor):
    editor.winfo_toplevel().deiconify()  # laid out only once it's shown
    editor.update()

    def top(widget):
        return widget.winfo_rooty()

    assert top(editor.add_button) < top(editor.canvas) and top(editor.undo_button) < top(editor.canvas)
    assert editor.test_button.master is editor.canvas.master
    assert editor.test_button.winfo_x() >= editor.canvas.winfo_x() + editor.canvas.winfo_width()
    assert top(editor.test_button) < top(editor.canvas) + editor.canvas.winfo_height()
    # Level with the picture's middle.
    middle = top(editor.canvas) + editor.canvas.winfo_height() / 2
    assert abs(top(editor.test_button) + editor.test_button.winfo_height() / 2 - middle) <= 2
    assert top(editor.details_button) > top(editor.canvas) + editor.canvas.winfo_height() - 1


def test_a_dragged_test_overlay_is_a_custom_spot_until_a_corner_is_picked(editor):
    assert editor.tester.on_moved == editor.set_spot  # Test It reports where it was dragged
    width, height = editor.winfo_screenwidth(), editor.winfo_screenheight()
    editor.set_spot(0.3, 0.6)
    assert editor.position_var.get() == input_overlay_editor.CUSTOM_LABEL
    # X and Y beside it say where: its centre, in the screen's pixels.
    assert editor.spot_box.winfo_manager() == "pack"
    assert (editor.spot_x_var.get(), editor.spot_y_var.get()) == (str(round(0.3 * width)), str(round(0.6 * height)))
    value = editor.value()
    assert (value["x"], value["y"], value["position"]) == (0.3, 0.6, "bottom-left")
    editor.position_var.set("Top right")
    editor._on_position()
    value = editor.value()
    assert (value["x"], value["y"], value["position"]) == (None, None, "top-right")
    assert not editor.spot_box.winfo_manager()


def test_custom_x_and_y_can_be_typed(editor):
    width, height = editor.winfo_screenwidth(), editor.winfo_screenheight()
    editor.position_var.set("Top right")
    editor._on_position()
    editor.position_var.set(input_overlay_editor.CUSTOM_LABEL)  # Custom: from where it is now
    editor._on_position()
    assert editor.spot and editor.spot[0] > 0.5 and editor.spot[1] < 0.5  # top right
    assert editor.spot_box.winfo_manager() == "pack"
    editor.spot_x_var.set(str(width // 4))
    editor.spot_y_var.set(str(height // 2))
    editor._on_spot_typed()
    assert editor.spot == pytest.approx((0.25, 0.5), abs=0.001)
    assert (editor.value()["x"], editor.value()["y"]) == pytest.approx((0.25, 0.5), abs=0.001)
    editor.spot_x_var.set("nonsense")
    editor._on_spot_typed()  # put back as it was
    assert editor.spot_x_var.get() == str(round(editor.spot[0] * width))
    editor.spot_x_var.set(str(width * 5))  # kept on the screen
    editor._on_spot_typed()
    assert editor.spot[0] == 1.0


def test_a_saved_spot_opens_as_custom(tmp_path):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    try:
        made = input_overlay_editor.OverlayEditor(root, {"x": 0.1, "y": 0.2}, user_dir=str(tmp_path),
                                                  tester=FakeTester())
        assert made.position_var.get() == input_overlay_editor.CUSTOM_LABEL
        assert (made.value()["x"], made.value()["y"]) == (0.1, 0.2)
    finally:
        root.destroy()


def test_every_dropdown_shows_its_longest_choice_whole(editor):
    import tkinter.font as tkfont
    from tkinter import ttk

    def combos(widget):
        if isinstance(widget, ttk.Combobox):
            yield widget
        for child in widget.winfo_children():
            yield from combos(child)

    font = tkfont.nametofont("TkTextFont")
    for combo in combos(editor):
        room = font.measure("0") * int(combo.cget("width"))
        for text in [*combo.cget("values"), combo.get()]:
            assert font.measure(str(text)) <= room, (str(combo), text)
