"""The input overlay's picture (tray-widget/key_overlay.py) and its export
(clip_edit's "overlay_frames", clip_browser.Editor.render_input_overlay)."""

import copy
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "App", "App", "Shared", "tray-widget"))

import clip_edit  # noqa: E402
import input_capture  # noqa: E402
import input_overlays  # noqa: E402
import key_overlay  # noqa: E402

pytest.importorskip("PIL")


def _settings(**changes):
    settings = copy.deepcopy(input_capture.DEFAULT_SETTINGS)
    settings.update(changes)
    return dict(input_capture.normalize_settings(settings), auto_show=changes.get("auto_show", False))


def _data(keys=None, buttons=None, axes=None, latency=0.0):
    return {"keys": keys or {}, "buttons": buttons or {}, "axes": axes or {}, "latency": latency}


WASD = ["W", "A", "S", "D", "Space", "Shift", "Ctrl", "Mouse1", "Mouse2"]
RACING = [  # bars from keys and a controller - an overlay of the user's own
    {"id": "accelerate", "kind": "bar", "inputs": ["Up", "W", "pad:RT", "pad:A"], "label": "▲", "x": 1, "y": 0},
    {"id": "left", "kind": "bar", "inputs": ["Left", "A", "pad:LX-"], "label": "◀", "x": 0, "y": 1,
     "direction": "left"},
]


def _preset(name):
    """The preset with the keys of "wasd", or "controller" (just the
    controller) - or "racing", bars of the user's own."""
    if name == "racing":
        return _overlay(*RACING)
    settings = {"keys": [] if name == "controller" else WASD, "controller": name == "controller"}
    return input_overlays.load_overlay("preset:all", settings=settings)


def _overlay(*elements, **style):
    return input_overlays.normalize_overlay({"name": "Test", "elements": list(elements), "style": style})


IDLE = {"keys": set(), "buttons": set(), "axes": {}}


# ---------------------------------------------------------------------------
# Layout and placement
# ---------------------------------------------------------------------------


def test_the_layout_starts_at_the_top_left_element_and_draws_arrows():
    overlay = _overlay({"kind": "button", "inputs": ["Up"], "label": "↑", "x": 2, "y": 3},
                       {"kind": "bar", "inputs": ["W"], "label": "W", "x": 4, "y": 5, "w": 2, "h": 1})
    found = key_overlay.layout(overlay)
    first, second = found["boxes"]
    assert (first["x"], first["y"]) == (0, 0) and (second["x"], second["y"]) == (2, 2)
    assert first["arrow"] == "up" and first["label"] == ""
    assert (found["width"], found["height"]) == (4, 3)


@pytest.mark.parametrize("position, left, top", [
    ("top-left", True, True), ("top-right", False, True), ("bottom-left", True, False), ("bottom-right", False, False)])
def test_placement_is_in_the_corner_from_settings(position, left, top):
    settings = _settings(position=position)
    box_layout = key_overlay.layout(_preset("wasd"))
    unit, x, y = key_overlay.placement(settings, box_layout, 1920, 1080)
    assert unit == round(1080 * key_overlay.UNIT_OF_HEIGHT)
    assert (x < 960) == left and (y < 540) == top


def test_placement_follows_the_edit_and_stays_in_the_frame():
    settings = _settings()
    box_layout = key_overlay.layout(_preset("wasd"))
    unit, x, y = key_overlay.placement(settings, box_layout, 1000, 1000, {"x": 0.5, "y": 0.5})
    width = box_layout["width"] * unit + 2 * unit * 0.3
    assert x == round(500 - width / 2)
    assert key_overlay.placement(settings, box_layout, 1000, 1000, {"x": 1.0, "y": 0.0})[1:] == (
        round(1000 - width), 0)


def test_scale_makes_the_keys_bigger():
    box_layout = key_overlay.layout(_preset("wasd"))
    small = key_overlay.placement(_settings(scale=1.0), box_layout, 1920, 1080)[0]
    big = key_overlay.placement(_settings(scale=2.0), box_layout, 1920, 1080)[0]
    assert big == pytest.approx(small * 2, abs=1)


# ---------------------------------------------------------------------------
# What's pressed when
# ---------------------------------------------------------------------------


def test_the_timeline_maps_presses_onto_the_clip():
    # A 20 s file: the save was at its end; W was down from 5 to 3 s before.
    timeline = key_overlay.Timeline(_data(keys={"W": [[-5.0, -3.0]], "Space": [[-1.0, 0.0]]}), 20.0)
    assert timeline.state(14.9)["keys"] == set()
    assert timeline.state(15.0)["keys"] == {"W"}
    assert timeline.state(16.9)["keys"] == {"W"}
    assert timeline.state(17.0)["keys"] == set()
    assert timeline.state(19.5)["keys"] == {"Space"}
    assert timeline.state(20.0)["keys"] == {"Space"}  # still held when it was saved


def test_the_file_ends_before_the_save_is_announced():
    # tray_tracks: the file ends EVENT_LATENCY before OBS says it's saved - so
    # a press 5 s before the event is 4.5 s before the end of the file.
    timeline = key_overlay.Timeline(_data(keys={"W": [[-5.0, -3.0]]}, latency=0.5), 20.0)
    assert timeline.state(15.4)["keys"] == set()
    assert timeline.state(15.6)["keys"] == {"W"}
    assert timeline.state(17.4)["keys"] == {"W"}
    assert timeline.state(17.6)["keys"] == set()
    assert key_overlay.event_time(20.0, 0.5) == 20.5


def test_axes_keep_their_last_value():
    timeline = key_overlay.Timeline(_data(axes={"LX": [[-4.0, 0.5], [-2.0, -1.0]]}), 10.0)
    assert timeline.state(5.0)["axes"]["LX"] == 0.0
    assert timeline.state(6.5)["axes"]["LX"] == 0.5
    assert timeline.state(9.0)["axes"]["LX"] == -1.0


def test_changes_are_the_times_something_changes():
    timeline = key_overlay.Timeline(_data(keys={"W": [[-5.0, -3.0]]}, axes={"RT": [[-4.0, 1.0]]}), 10.0)
    assert timeline.changes(0.0, 10.0) == [0.0, 5.0, 6.0, 7.0]
    assert timeline.changes(5.5, 10.0) == [5.5, 6.0, 7.0]


@pytest.mark.parametrize("name, value", [
    ("W", 1.0), ("S", 0.0), ("pad:A", 1.0), ("pad:RT", 0.4), ("pad:LX+", 0.0), ("pad:LX-", 0.6)])
def test_inputs_are_full_or_as_far_as_pressed(name, value):
    state = {"keys": {"W"}, "buttons": {"A"}, "axes": {"RT": 0.4, "LX": -0.6}}
    assert key_overlay.input_value(name, state) == pytest.approx(value)


def test_an_element_is_its_most_pressed_input_and_a_label_never_lights():
    box = next(b for b in key_overlay.layout(_preset("racing"))["boxes"] if b["id"] == "accelerate")
    assert key_overlay.lit(box, {"keys": set(), "buttons": set(), "axes": {"RT": 0.3}}) == pytest.approx(0.3)
    assert key_overlay.lit(box, {"keys": {"W"}, "buttons": set(), "axes": {"RT": 0.3}}) == 1.0
    label = key_overlay.layout(_overlay({"kind": "label", "inputs": ["W"], "label": "Hi"}))["boxes"][0]
    assert label["inputs"] == [] and key_overlay.lit(label, {"keys": {"W"}, "buttons": set(), "axes": {}}) == 0


def test_a_stick_follows_its_own_axes():
    boxes = {b["id"]: b for b in key_overlay.layout(_preset("controller"))["boxes"]}
    state = {"keys": set(), "buttons": {"RS"}, "axes": {"LX": 0.5, "LY": -1.0, "RX": 2.0}}
    assert key_overlay.stick_position(boxes["L"], state) == (0.5, -1.0)
    assert key_overlay.stick_position(boxes["R"], state) == (1.0, 0.0)
    assert key_overlay.lit(boxes["R"], state) == 1.0 and key_overlay.lit(boxes["L"], state) == 0.0


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------


def _colour_count(image, colour):
    data = image.tobytes()
    return sum(1 for i in range(0, len(data), 4) if tuple(data[i:i + 3]) == colour)


def _hex(colour):
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


@pytest.mark.parametrize("preset", ["wasd", "controller", "racing"])
def test_a_pressed_element_is_drawn_in_the_pressed_colour(preset):
    overlay = _preset(preset)
    box_layout = key_overlay.layout(overlay)
    settings = {"opacity": 1.0}
    pressed = {"keys": {"W", "Up", "Mouse1"}, "buttons": {"A"}, "axes": {"RT": 1.0}}
    blue = _hex(overlay["style"]["pressed"])
    assert _colour_count(key_overlay.draw(box_layout, IDLE, settings, 40), blue) == 0
    assert _colour_count(key_overlay.draw(box_layout, pressed, settings, 40), blue) > 100


def test_opacity_is_in_the_picture():
    box_layout = key_overlay.layout(_preset("wasd"))
    image = key_overlay.draw(box_layout, IDLE, {"opacity": 0.5}, 40)
    assert max(image.tobytes()[3::4]) <= 128


def test_an_element_can_have_its_own_colours_and_shape():
    overlay = _overlay({"kind": "button", "inputs": ["W"], "x": 0, "y": 0, "w": 2, "h": 2, "shape": "circle",
                        "colors": {"key": "#ff0000"}}, background_opacity=0)
    image = key_overlay.draw(key_overlay.layout(overlay), IDLE, {"opacity": 1.0}, 40)
    assert image.getpixel((image.width // 2, image.height // 2))[:3] == (255, 0, 0)
    pad = round(40 * 0.3)
    assert image.getpixel((pad + 1, pad + 1))[3] == 0  # a circle: its corner is see-through


def _png(path, colour, size=(8, 8)):
    from PIL import Image

    Image.new("RGBA", size, colour).save(path)
    return str(path)


def _with_images(tmp_path, **element):
    image = _png(tmp_path / "up.png", (0, 255, 0, 255))
    pressed = _png(tmp_path / "down.png", (255, 0, 255, 255))
    images = {"up.png": input_overlays.data_url(open(image, "rb").read(), "up.png"),
              "down.png": input_overlays.data_url(open(pressed, "rb").read(), "down.png")}
    return input_overlays.normalize_overlay({"name": "Pictures", "images": images, "style": {"background_opacity": 0},
                                             "elements": [dict({"kind": "button", "inputs": ["W"], "x": 0, "y": 0,
                                                                "w": 2, "h": 2, "image": "up.png"}, **element)]})


def test_an_image_is_drawn_and_its_pressed_image_while_pressed(tmp_path):
    overlay = _with_images(tmp_path, pressed_image="down.png")
    box_layout, images = key_overlay.layout(overlay), key_overlay.Images(overlay)
    middle = lambda image: image.getpixel((image.width // 2, image.height // 2))[:3]  # noqa: E731
    assert middle(key_overlay.draw(box_layout, IDLE, {"opacity": 1.0}, 40, images)) == (0, 255, 0)
    held = {"keys": {"W"}, "buttons": set(), "axes": {}}
    assert middle(key_overlay.draw(box_layout, held, {"opacity": 1.0}, 40, images)) == (255, 0, 255)


def test_an_image_without_a_pressed_image_is_tinted(tmp_path):
    overlay = _with_images(tmp_path)
    box_layout, images = key_overlay.layout(overlay), key_overlay.Images(overlay)
    held = {"keys": {"W"}, "buttons": set(), "axes": {}}
    image = key_overlay.draw(box_layout, held, {"opacity": 1.0}, 40, images)
    r, g, b, _a = image.getpixel((image.width // 2, image.height // 2))
    assert b > 100 and g < 255  # towards the pressed blue


def test_a_bar_fills_as_far_as_pressed(tmp_path):
    overlay = _overlay({"kind": "bar", "inputs": ["pad:RT"], "x": 0, "y": 0, "w": 1, "h": 4, "direction": "up",
                        "shape": "rect"}, background_opacity=0, padding=0)
    box_layout = key_overlay.layout(overlay)
    image = key_overlay.draw(box_layout, {"keys": set(), "buttons": set(), "axes": {"RT": 0.5}}, {"opacity": 1.0}, 40)
    blue = _hex(overlay["style"]["pressed"])
    assert image.getpixel((20, 150))[:3] == blue and image.getpixel((20, 10))[:3] != blue


def test_a_missing_or_broken_image_draws_as_none(tmp_path):
    (tmp_path / "bad.png").write_bytes(b"not a png")
    overlay = input_overlays.normalize_overlay({"name": "x", "elements": [
        {"kind": "button", "inputs": ["W"], "image": "bad.png"}, {"kind": "button", "inputs": ["A"],
                                                                  "image": "gone.png", "x": 1}]})
    overlay["dir"] = str(tmp_path)
    image = key_overlay.draw(key_overlay.layout(overlay), IDLE, {"opacity": 1.0}, 40, key_overlay.Images(overlay))
    assert _colour_count(image, _hex(overlay["style"]["key"])) > 100


def test_render_frames_draws_each_look_once(tmp_path):
    timeline = key_overlay.Timeline(_data(keys={"W": [[-2.0, -1.0]]}), 3.0)
    count = key_overlay.render_frames(timeline, _preset("wasd"), _settings(), 20, 0.0, 3.0, str(tmp_path), fps=10)
    names = sorted(os.listdir(tmp_path))
    assert count == 31 and names[0] == "000000.png" and names[-1] == "000030.png"
    inodes = {os.stat(tmp_path / name).st_ino for name in names}
    assert len(inodes) == 3  # idle, W, idle again


def test_render_frames_starts_where_asked(tmp_path):
    timeline = key_overlay.Timeline(_data(keys={"W": [[-2.0, -1.0]]}), 3.0)
    key_overlay.render_frames(timeline, _preset("wasd"), _settings(), 20, 1.0, 2.0, str(tmp_path), fps=10)
    assert len(os.listdir(tmp_path)) == 11
    first, last = (os.stat(tmp_path / n).st_ino for n in ("000000.png", "000009.png"))
    assert first == last  # all of 1-2 s is W held


# ---------------------------------------------------------------------------
# The edit and its export
# ---------------------------------------------------------------------------


def _info(duration=10.0):
    return {"duration": duration, "width": 1280, "height": 720, "fps": 60.0, "audio": [], "video_codec": "h264"}


@pytest.mark.parametrize("given, expected", [
    (None, None), ({}, None), ({"shown": "yes"}, None),
    ({"shown": True}, {"shown": True, "x": None, "y": None, "scale": None, "opacity": None, "overlay": None}),
    ({"shown": False, "x": 0.2, "y": 2, "scale": 9, "opacity": 0, "overlay": "user:Mine"},
     {"shown": False, "x": 0.2, "y": 1.0, "scale": 4.0, "opacity": 0.1, "overlay": "user:Mine"}),
    ({"shown": True, "x": 0.5, "overlay": "../../etc/passwd"},
     {"shown": True, "x": None, "y": None, "scale": None, "opacity": None, "overlay": None}),
])
def test_the_edit_keeps_its_overlay_choices(given, expected):
    assert clip_edit.normalize_project({"inputs_overlay": given}, _info())["inputs_overlay"] == expected


def test_the_overlay_frames_go_in_last_and_over_everything_before_the_cut():
    project = clip_edit.normalize_project({"keep": [[1, 3], [5, 8]]}, _info())
    project["overlay_frames"] = {"pattern": "/c/f/%06d.png", "fps": 30, "start": 1.0, "x": 20, "y": 600}
    args = clip_edit.input_args("clip.mkv", project)
    assert args[-8:] == ["-framerate", "30", "-start_number", "0", "-f", "image2", "-i", "/c/f/%06d.png"]
    graph, _video, _audio = clip_edit.build_graph(project, _info())
    assert "[1:v:0]setpts=PTS-STARTPTS+1/TB,format=yuva420p" in graph
    assert "overlay=x=20:y=600:eof_action=pass" in graph
    assert graph.index("overlay=x=20") < graph.index("trim=")  # trims and cuts apply to it too
    assert clip_edit.uses_layers(project, _info())


def test_no_overlay_no_extra_input():
    project = clip_edit.normalize_project({}, _info())
    assert clip_edit.input_args("clip.mkv", project) == ["-i", "clip.mkv"]
    assert "eof_action=pass" not in clip_edit.build_graph(project, _info())[0]


def test_the_export_removes_the_frames_folder(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / "000000.png").write_bytes(b"x")

    class Done:
        returncode = 0
        stdout = iter(())

        def wait(self):
            return 0

    job = clip_edit.ExportJob(popen=lambda *a, **k: Done())
    job._run([], {}, 1.0, [str(frames)])
    assert not frames.exists()


FFMPEG = os.environ.get("CLIPEM_FFMPEG") or shutil.which("ffmpeg")


@pytest.mark.skipif(not FFMPEG or not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_real_export_shows_the_overlay(tmp_path):
    if clip_edit.missing_features(FFMPEG) or not all(
            f in clip_edit.ffmpeg_features(FFMPEG) for f in clip_edit.LAYER_FILTERS):
        pytest.skip("this ffmpeg lacks the editor's filters")
    clip = tmp_path / "clip.mkv"
    subprocess.run([shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=640x360:r=30:d=4", "-c:v", "libx264", "-preset", "ultrafast", str(clip)],
                   check=True)
    info = clip_edit.probe(FFMPEG, str(clip))
    settings = _settings(keys=["W"], opacity=1.0, position="top-left")
    overlay = input_overlays.keyboard_overlay(["W"])
    timeline = key_overlay.Timeline(_data(keys={"W": [[-3.0, -1.0]]}), info["duration"])
    box_layout = key_overlay.layout(overlay)
    unit, left, top = key_overlay.placement(settings, box_layout, info["width"], info["height"])
    frames = tmp_path / "frames"
    frames.mkdir()
    key_overlay.render_frames(timeline, overlay, settings, unit, 0.0, info["duration"], str(frames))
    project = clip_edit.normalize_project({}, info)
    project["overlay_frames"] = {"pattern": str(frames / "%06d.png"), "fps": key_overlay.FPS, "start": 0.0,
                                 "x": left, "y": top}
    mkv, mp4 = tmp_path / "out.mkv", tmp_path / "out.mp4"
    for cmd, _label, _weight in clip_edit.full_quality_commands(FFMPEG, str(clip), project, info, str(mkv), str(mp4)):
        result = subprocess.run(cmd, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    assert clip_edit.probe(FFMPEG, str(mp4))["duration"] == pytest.approx(info["duration"], abs=0.1)

    def pixel_at(seconds):
        key = box_layout["boxes"][0]
        x, y = (2 * (round(edge + unit * 0.3 + (spot + size * 0.2) * unit) // 2)
                for edge, spot, size in ((left, key["x"], key["w"]), (top, key["y"], key["h"])))
        out = subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-ss", str(seconds), "-i", str(mp4),
                              "-frames:v", "1", "-vf", f"crop=2:2:{x}:{y},format=rgb24", "-f", "rawvideo", "-pix_fmt", "rgb24",
                              "-"], capture_output=True, check=True).stdout
        return tuple(out[:3])

    idle, pressed = pixel_at(0.3), pixel_at(2.0)
    assert pressed[2] > 150 and pressed[2] > pressed[0] + 60  # blue: W is down
    assert idle[2] < 100  # the key's grey


def test_render_input_overlay_draws_the_kept_part(tmp_path, monkeypatch):
    import clip_browser

    folder = tmp_path / "clips"
    folder.mkdir()
    (folder / "clip.mp4").write_bytes(b"v")
    (folder / "clip-inputs.json").write_text(
        '{"version": 1, "latency": 0, "keys": {"W": [[-3, -1]]}, "pad": {"buttons": {}, "axes": {}}}')
    monkeypatch.setattr(clip_browser, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(input_capture, "load_settings", lambda: _settings(auto_show=True))
    editor = clip_browser.Editor.__new__(clip_browser.Editor)
    project = clip_edit.normalize_project({"keep": [[2, 6]], "crop": None}, _info())
    out = editor.render_input_overlay(str(folder), str(folder / "clip.mp4"), _info(), project)
    try:
        assert out and os.path.dirname(out) == str(tmp_path / "cache")
        assert len(os.listdir(out)) == 4 * key_overlay.FPS + 1
        frames = project["overlay_frames"]
        assert frames["start"] == 2.0 and frames["pattern"] == os.path.join(out, "%06d.png")
        assert frames["x"] < 640 and frames["y"] > 360  # bottom-left
    finally:
        shutil.rmtree(out, ignore_errors=True)


def test_render_input_overlay_skips_a_hidden_overlay(tmp_path, monkeypatch):
    import clip_browser

    folder = tmp_path / "clips"
    folder.mkdir()
    (folder / "clip.mp4").write_bytes(b"v")
    (folder / "clip-inputs.json").write_text(
        '{"version": 1, "latency": 0, "keys": {"W": [[-3, -1]]}, "pad": {"buttons": {}, "axes": {}}}')
    monkeypatch.setattr(clip_browser, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(input_capture, "load_settings", lambda: _settings(auto_show=True))
    editor = clip_browser.Editor.__new__(clip_browser.Editor)
    project = clip_edit.normalize_project({"inputs_overlay": {"shown": False}}, _info())
    assert editor.render_input_overlay(str(folder), str(folder / "clip.mp4"), _info(), project) is None
    assert "overlay_frames" not in project
    monkeypatch.setattr(input_capture, "load_settings", lambda: _settings(auto_show=False))
    project = clip_edit.normalize_project({}, _info())
    assert editor.render_input_overlay(str(folder), str(folder / "clip.mp4"), _info(), project) is None
    os.remove(folder / "clip-inputs.json")
    project = clip_edit.normalize_project({"inputs_overlay": {"shown": True}}, _info())
    assert editor.render_input_overlay(str(folder), str(folder / "clip.mp4"), _info(), project) is None


def test_inputs_payload_maps_the_presses_onto_the_edited_file(tmp_path, monkeypatch):
    import clip_browser

    path = tmp_path / "clip-inputs.json"
    path.write_text('{"version": 1, "latency": 0.25, "keys": {"W": [[-3, -1]], "Nope": [[-2, -1]]},'
                    ' "pad": {"buttons": {}, "axes": {}}}')
    monkeypatch.setattr(input_capture, "load_settings", lambda: _settings(keys=["W", "A"]))
    monkeypatch.setattr(input_overlays, "USER_DIR", str(tmp_path / "mine"))
    payload = clip_browser.inputs_payload(str(path), _info(12.0), _settings(overlay="preset:all"))
    assert payload["offset"] == 12.25 and payload["keys"] == {"W": [[-3.0, -1.0]]}
    overlay = payload["overlay"]
    assert overlay["id"] == "preset:all" and overlay["images"] == {}
    assert {b["id"] for b in overlay["layout"]["boxes"]} == {"W", "A"}  # Settings' allowed keys
    import ui_colors

    assert overlay["layout"]["style"]["pressed"] == ui_colors.configured_overlay_style()["pressed"]  # the theme's
    assert payload["overlays"] == [{"id": "preset:all", "name": "All Selected Keys"},
                                   {"id": "preset:wasd-mouse", "name": "WASD+ and Mouse"},
                                   {"id": "preset:controller", "name": "Controller Only"}]
    # The edit's own overlay, else Settings'.
    input_overlays.save_user_overlay("user:Bars", _overlay(*RACING), str(tmp_path / "mine"))
    chosen = clip_browser.inputs_payload(str(path), _info(12.0), _settings(),
                                         project={"inputs_overlay": {"shown": True, "overlay": "user:Bars"}})
    assert chosen["overlay"]["id"] == "user:Bars" and chosen["settings"]["overlay"] == "preset:wasd-mouse"
    assert clip_browser.inputs_payload(None, _info(), _settings()) is None


def test_render_input_overlay_draws_the_edits_overlay(tmp_path, monkeypatch):
    import clip_browser

    folder = tmp_path / "clips"
    folder.mkdir()
    (folder / "clip.mp4").write_bytes(b"v")
    (folder / "clip-inputs.json").write_text(
        '{"version": 1, "latency": 0, "keys": {"W": [[-3, -1]]}, "pad": {"buttons": {}, "axes": {}}}')
    monkeypatch.setattr(clip_browser, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(input_capture, "load_settings", lambda: _settings(auto_show=True))
    monkeypatch.setattr(input_overlays, "USER_DIR", str(tmp_path / "mine"))
    input_overlays.save_user_overlay("user:Bars", _overlay(*RACING), str(tmp_path / "mine"))
    drawn = []
    real = key_overlay.render_frames
    monkeypatch.setattr(key_overlay, "render_frames", lambda timeline, overlay, *a, **k: drawn.append(overlay["id"])
                        or real(timeline, overlay, *a, **k))
    editor = clip_browser.Editor.__new__(clip_browser.Editor)
    project = clip_edit.normalize_project({"keep": [[0, 1]], "inputs_overlay": {"shown": True,
                                                                                 "overlay": "user:Bars"}}, _info())
    out = editor.render_input_overlay(str(folder), str(folder / "clip.mp4"), _info(), project)
    shutil.rmtree(out, ignore_errors=True)
    assert drawn == ["user:Bars"]


def test_an_outline_is_drawn_round_each_element_in_the_outline_colour():
    overlay = _overlay({"kind": "button", "inputs": ["W"], "w": 2, "h": 2}, {"kind": "panel", "x": 3, "w": 2, "h": 2,
                                                                             "shape": "gamepad"},
                       outline="#ff0000", outline_width=0.1, background_opacity=0)
    picture = key_overlay.draw(key_overlay.layout(overlay), IDLE, {"opacity": 1.0}, 40)
    red = _colour_count(picture, (255, 0, 0))
    assert red > 200  # both outlined
    plain = _overlay({"kind": "button", "inputs": ["W"], "w": 2, "h": 2}, outline="#ff0000", background_opacity=0)
    assert _colour_count(key_overlay.draw(key_overlay.layout(plain), IDLE, {"opacity": 1.0}, 40), (255, 0, 0)) == 0


def test_corners_each_have_their_own_radius():
    overlay = _overlay({"kind": "button", "w": 2, "h": 2, "corners": [1, 0, 0, 0]}, background_opacity=0)
    picture = key_overlay.draw(key_overlay.layout(overlay), IDLE, {"opacity": 1.0}, 40)
    pad = round(40 * overlay["style"]["padding"])
    assert picture.getpixel((pad + 1, pad + 1))[3] == 0  # the rounded top left is see-through
    assert picture.getpixel((pad + 78, pad + 1))[3] == 255  # the square top right isn't


def test_the_gamepad_parts_go_to_the_editor_page():
    box = key_overlay.layout(_overlay({"kind": "panel", "shape": "gamepad"}))["boxes"][0]
    assert box["parts"] == [list(p) for p in input_overlays.GAMEPAD_PARTS]


def test_settings_own_spot_places_it_unless_the_edit_has_one():
    box_layout = key_overlay.layout(input_overlays.all_keys_overlay(["W"], False))
    moved = _settings(x=0.5, y=0.5, position="top-left")
    unit, left, top = key_overlay.placement(moved, box_layout, 1000, 1000)
    width, height = key_overlay.overlay_size(box_layout, unit)
    assert (left + width / 2, top + height / 2) == pytest.approx((500, 500), abs=1)
    corner = key_overlay.placement(_settings(position="top-left"), box_layout, 1000, 1000)
    assert corner[1:] != (left, top)
    edited = key_overlay.placement(moved, box_layout, 1000, 1000, {"x": 0.0, "y": 0.0})
    assert edited[1:] == (0, 0)  # the edit's own spot wins


def test_face_button_marks_are_drawn_as_shapes():
    from PIL import Image, ImageDraw

    overlay = input_overlays.all_keys_overlay([], True)
    boxes = {b["id"]: b for b in key_overlay.layout(overlay)["boxes"]}
    assert [boxes[i].get("symbol") for i in ("Y", "B", "A", "X")] == ["triangle", "circle", "cross", "square"]
    assert all(boxes[i]["label"] == "" for i in ("Y", "B", "A", "X"))
    for symbol in ("triangle", "circle", "cross", "square"):
        width, points = key_overlay.symbol_points(symbol, 40, 40)
        assert width >= 1 and all(0 <= x <= 40 and 0 <= y <= 40 for x, y in points)
        image = Image.new("RGBA", (40, 40))
        key_overlay._symbol(ImageDraw.Draw(image), symbol, 40, 40, (255, 255, 255, 255))
        assert image.getbbox(), symbol  # something drawn
    picture = key_overlay.draw(key_overlay.layout(input_overlays.themed(overlay, None)),
                               {"keys": set(), "buttons": {"A"}, "axes": {}}, _settings(opacity=1.0), 20,
                               key_overlay.Images(overlay))
    assert picture.size[0] > 100
