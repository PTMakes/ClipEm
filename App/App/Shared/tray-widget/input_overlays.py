"""Input overlays: what the editor's input overlay looks like - every one a
.json file, made in Settings > Input Overlay's editor
(input_overlay_editor.py), drawn by key_overlay.py for exports and by
clip_browser/inputs.js in the editor.

Where they are:

- Presets, shipped: tray-widget/overlays/<name>.json - ids "preset:<name>".
  WASD+, FPS, MOBA, Mouse and Arrows are keyboards; Controller and Racing
  are just presets too.
- The user's own: App/Shared/input-overlays/<name>.json - ids "user:<name>"
  (kept by updates, as Settings are).

A file (FORMAT, VERSION):

    {"format": "clipem-input-overlay", "version": 1, "name": "Racing",
     "style": {"background": "#000000", "background_opacity": 0.55,
               "key": "#2b2b33", "pressed": "#2080ec", "text": "#ffffff",
               "radius": 0.15, "padding": 0.3},
     "elements": [
       {"id": "accelerate", "kind": "bar", "inputs": ["Up", "W", "pad:RT"],
        "label": "▲", "x": 1, "y": 0, "w": 0.88, "h": 1.23,
        "direction": "up", "shape": "rounded",
        "image": "pedal.png", "pressed_image": null,
        "colors": {"pressed": "#20c060"}}],
     "images": {"pedal.png": "data:image/png;base64,..."}}

Positions and sizes are in key units (a key is 1 x 1, its gap included):
how big a unit is on the video is Settings' Size, where it goes Settings'
corner (key_overlay.placement). x/y are each element's top left.

Element kinds:
  button - lit while any of its inputs is (a key, a mouse button, a
           controller button - or a stick/trigger, as far as it's pushed)
  bar    - filled as far as its most pressed input, towards `direction`:
           triggers, accelerate/brake, steering
  stick  - a controller stick: its dot moves with `axes` (["LX", "LY"] or
           ["RX", "RY"]); lit while its inputs are (its click, "pad:LS")
  label  - text or a picture that never lights

Inputs: a key's ID (input_capture.KEYS: "W", "Space", "Mouse1"), or a
controller's "pad:<button>" (input_capture.PAD_BUTTONS: "pad:A"),
"pad:<axis>" (a trigger, "pad:RT") or "pad:<axis>+" / "pad:<axis>-" (one
way of a stick, "pad:LX-" is left). Only allowed keys are ever recorded:
Settings offers to allow an overlay's keys when it's chosen.

Images: "image" (as it is), "pressed_image" (as it is pressed - else the
image is tinted the pressed colour) and, for sticks, "knob_image" (the
dot). Each names an entry of "images" (a data: URL - what the editor
writes, so one .json file is the whole overlay), or else a file next to
the .json. PNG, JPEG, GIF or WebP, at most MAX_IMAGE_BYTES each.
"""

import base64
import json
import os
import re

import input_capture

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SHARED_DIR = os.path.dirname(SCRIPT_DIR)
PRESETS_DIR = os.path.join(SCRIPT_DIR, "overlays")
USER_DIR = os.path.join(SHARED_DIR, "input-overlays")

FORMAT = "clipem-input-overlay"
VERSION = 1
DEFAULT_ID = "preset:wasd"
KINDS = ("button", "bar", "stick", "label")
SHAPES = ("rounded", "rect", "circle")
DIRECTIONS = ("up", "down", "left", "right")
STICK_AXES = (("LX", "LY"), ("RX", "RY"))
IMAGE_KEYS = ("image", "pressed_image", "knob_image")
COLOR_KEYS = ("key", "pressed", "text")
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp"}
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGES_BYTES = 16 * 1024 * 1024
MAX_FILE_BYTES = 24 * 1024 * 1024  # the images are base64 in it
MAX_ELEMENTS = 160
MAX_INPUTS = 8
MAX_LABEL = 24
MAX_NAME = 48
MAX_UNITS = 64.0  # how far an element can be from the overlay's top left
MIN_SIZE = 0.1
DEFAULT_STYLE = {"background": "#000000", "background_opacity": 0.55, "key": "#2b2b33", "pressed": "#2080ec",
                 "text": "#ffffff", "radius": 0.15, "padding": 0.3}
GAP = 0.12  # between keys, in units (key_overlay draws a key 1 - GAP wide)
ID_RE = re.compile(r"^(preset|user):([A-Za-z0-9][A-Za-z0-9 _.()+-]{0,63})$")


class OverlayError(Exception):
    """An overlay file that can't be read, or one that can't be saved."""


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def valid_input(name):
    """Whether name is something an element can show - see the module notes."""
    if not isinstance(name, str):
        return False
    if not name.startswith("pad:"):
        return name in input_capture.KEYS
    pad = name[4:]
    if pad in input_capture.PAD_BUTTONS or pad in input_capture.PAD_AXES:
        return True
    return pad[-1:] in ("+", "-") and pad[:-1] in input_capture.PAD_AXES


def input_label(name):
    """How an input reads in a list: "W", "Space", "Pad A", "Pad left stick ←"."""
    if not name.startswith("pad:"):
        label = input_capture.KEYS[name][0] if name in input_capture.KEYS else name
        return label if label == name else f"{label} ({name})"
    pad = name[4:]
    sides = {"LX-": "left stick ←", "LX+": "left stick →", "LY+": "left stick ↑", "LY-": "left stick ↓",
             "RX-": "right stick ←", "RX+": "right stick →", "RY+": "right stick ↑", "RY-": "right stick ↓",
             "LT": "left trigger", "RT": "right trigger", "LS": "left stick click", "RS": "right stick click",
             "DUp": "d-pad ↑", "DDown": "d-pad ↓", "DLeft": "d-pad ←", "DRight": "d-pad →"}
    return f"Pad {sides.get(pad, pad)}"


def all_inputs():
    """Every input an element can show, keys first."""
    pad = [f"pad:{b}" for b in input_capture.PAD_BUTTONS]
    pad += [f"pad:{a}" for a in ("LT", "RT")]
    pad += [f"pad:{a}{s}" for a in ("LX", "LY", "RX", "RY") for s in ("-", "+")]
    return list(input_capture.KEYS) + pad


def overlay_keys(overlay):
    """The keys (not controller inputs) an overlay shows - they need to be allowed."""
    found = []
    for element in overlay["elements"]:
        for name in element["inputs"]:
            if not name.startswith("pad:") and name not in found:
                found.append(name)
    return found


def overlay_uses_pad(overlay):
    return any(name.startswith("pad:") for e in overlay["elements"] for name in e["inputs"]) or any(
        e["kind"] == "stick" for e in overlay["elements"])


# ---------------------------------------------------------------------------
# Checking a file's contents
# ---------------------------------------------------------------------------


def _color(value, default):
    if isinstance(value, str) and len(value) == 7 and value.startswith("#"):
        try:
            int(value[1:], 16)
            return value.lower()
        except ValueError:
            pass
    return default


def _number(value, default, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return default
    return round(min(high, max(low, float(value))), 3)


def safe_image_name(name):
    """A plain file name with an image extension, or None."""
    if not isinstance(name, str) or not name or len(name) > 96:
        return None
    if name != os.path.basename(name) or name.startswith(".") or "\\" in name or "/" in name:
        return None
    return name if os.path.splitext(name)[1].lower() in IMAGE_TYPES else None


def decode_data_url(url):
    """(bytes, mime) of a base64 image data: URL, or None."""
    if not isinstance(url, str) or not url.startswith("data:image/"):
        return None
    head, _, data = url.partition(",")
    if not head.endswith(";base64"):
        return None
    mime = head[5:-7]
    if mime not in IMAGE_TYPES.values():
        return None
    if len(data) > MAX_IMAGE_BYTES * 4 // 3 + 8:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        return None
    return (raw, mime) if raw and len(raw) <= MAX_IMAGE_BYTES else None


def data_url(raw, name):
    mime = IMAGE_TYPES.get(os.path.splitext(name)[1].lower(), "image/png")
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _element(item, number, taken):
    if not isinstance(item, dict):
        return None
    kind = item.get("kind") if item.get("kind") in KINDS else "button"
    ident = item.get("id") if isinstance(item.get("id"), str) and item["id"].strip() else f"{kind}{number + 1}"
    ident = ident.strip()[:32]
    base, n = ident, 2
    while ident in taken:
        ident, n = f"{base}-{n}", n + 1
    taken.add(ident)
    inputs = []
    for name in item.get("inputs") if isinstance(item.get("inputs"), list) else []:
        if valid_input(name) and name not in inputs:
            inputs.append(name)
    label = item.get("label") if isinstance(item.get("label"), str) else ""
    element = {
        "id": ident, "kind": kind, "inputs": inputs[:MAX_INPUTS] if kind != "label" else [],
        "label": label[:MAX_LABEL],
        "x": _number(item.get("x"), 0.0, 0.0, MAX_UNITS), "y": _number(item.get("y"), 0.0, 0.0, MAX_UNITS),
        "w": _number(item.get("w"), 1.0 - GAP, MIN_SIZE, MAX_UNITS),
        "h": _number(item.get("h"), 1.0 - GAP, MIN_SIZE, MAX_UNITS),
        "shape": item.get("shape") if item.get("shape") in SHAPES else ("circle" if kind == "stick" else "rounded"),
        "direction": item.get("direction") if item.get("direction") in DIRECTIONS else "up",
        "axes": list(item["axes"]) if isinstance(item.get("axes"), list) and tuple(item["axes"]) in STICK_AXES
        else list(STICK_AXES[0]),
        "font_size": _number(item.get("font_size"), None, 0.1, 4.0),
        "colors": {},
    }
    for key in IMAGE_KEYS:
        element[key] = safe_image_name(item.get(key))
    colors = item.get("colors") if isinstance(item.get("colors"), dict) else {}
    for key in COLOR_KEYS:
        value = _color(colors.get(key), None)
        if value:
            element["colors"][key] = value
    return element


def normalize_overlay(data, name=None):
    """A checked overlay - see the module notes - from what a file says.
    Raises OverlayError if it isn't an overlay at all."""
    if not isinstance(data, dict) or (data.get("format") not in (None, FORMAT)) or not isinstance(
            data.get("elements"), list):
        raise OverlayError("That isn't a ClipEm input overlay (.json).")
    if isinstance(data.get("version"), int) and data["version"] > VERSION:
        raise OverlayError("That overlay was made by a newer ClipEm - update ClipEm to use it.")
    style_in = data.get("style") if isinstance(data.get("style"), dict) else {}
    style = {key: _color(style_in.get(key), DEFAULT_STYLE[key])
             for key in ("background", "key", "pressed", "text")}
    style["background_opacity"] = _number(style_in.get("background_opacity"), DEFAULT_STYLE["background_opacity"],
                                          0.0, 1.0)
    style["radius"] = _number(style_in.get("radius"), DEFAULT_STYLE["radius"], 0.0, 0.5)
    style["padding"] = _number(style_in.get("padding"), DEFAULT_STYLE["padding"], 0.0, 2.0)
    taken = set()
    elements = [e for e in (_element(item, n, taken) for n, item in enumerate(data["elements"][:MAX_ELEMENTS])) if e]
    title = data.get("name") if isinstance(data.get("name"), str) and data["name"].strip() else (name or "Overlay")
    images = {}
    total = 0
    images_in = data.get("images") if isinstance(data.get("images"), dict) else {}
    used = {e[key] for e in elements for key in IMAGE_KEYS if e[key]}
    for image_name in sorted(used):
        decoded = decode_data_url(images_in.get(image_name))
        if decoded and total + len(decoded[0]) <= MAX_IMAGES_BYTES:
            images[image_name] = images_in[image_name]
            total += len(decoded[0])
    return {"format": FORMAT, "version": VERSION, "name": title.strip()[:MAX_NAME], "style": style,
            "elements": elements, "images": images}


def _file_element(element):
    """An element as a file has it: what's at its default left out."""
    out = {k: element[k] for k in ("id", "kind", "inputs", "label", "x", "y", "w", "h")}
    if element["kind"] == "bar" or element["direction"] != "up":
        out["direction"] = element["direction"]
    if element["shape"] != ("circle" if element["kind"] == "stick" else "rounded"):
        out["shape"] = element["shape"]
    if element["kind"] == "stick":
        out["axes"] = element["axes"]
    for key in ("font_size", *IMAGE_KEYS):
        if element.get(key) is not None:
            out[key] = element[key]
    if element.get("colors"):
        out["colors"] = element["colors"]
    return out


def to_file_json(overlay):
    """What's written to a .json file: one element a line, so it can be
    read and changed by hand too."""
    dumps = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731
    head = [f' "{key}": {dumps(overlay[key])}' for key in ("format", "version", "name", "style")]
    elements = ",\n".join(f"  {dumps(_file_element(e))}" for e in overlay["elements"])
    images = ",\n".join(f"  {dumps(name)}: {dumps(url)}" for name, url in sorted(overlay.get("images", {}).items()))
    return ("{\n" + ",\n".join(head) + ',\n "elements": [\n' + elements + ("\n" if elements else "") + " ],\n"
            + ' "images": {' + ("\n" + images + "\n " if images else "") + "}\n}\n")


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def _stem_of(overlay_id):
    match = ID_RE.match(overlay_id) if isinstance(overlay_id, str) else None
    return (match.group(1), match.group(2)) if match else (None, None)


def path_of(overlay_id, presets_dir=None, user_dir=None):
    where, stem = _stem_of(overlay_id)
    if not where:
        return None
    folder = (presets_dir or PRESETS_DIR) if where == "preset" else (user_dir or USER_DIR)
    return os.path.join(folder, f"{stem}.json")


def read_file(path, name=None):
    """A checked overlay from a .json file, with "dir" (for images next to
    it). Raises OverlayError."""
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            raise OverlayError("That overlay file is too big.")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as exc:
        raise OverlayError(f"Couldn't read {os.path.basename(path)}: {exc.strerror or exc}") from exc
    except ValueError as exc:
        raise OverlayError(f"{os.path.basename(path)} isn't valid JSON ({exc}).") from exc
    overlay = normalize_overlay(data, name or os.path.splitext(os.path.basename(path))[0])
    overlay["dir"] = os.path.dirname(os.path.abspath(path))
    return overlay


def list_overlays(presets_dir=None, user_dir=None):
    """[{"id", "name", "preset"}] - the presets in their own order, then the
    user's by name."""
    found = []
    for where, folder in (("preset", presets_dir or PRESETS_DIR), ("user", user_dir or USER_DIR)):
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
        except OSError:
            continue
        entries = []
        for name in names:
            overlay_id = f"{where}:{name[:-5]}"
            if not ID_RE.match(overlay_id):
                continue
            try:
                overlay = read_file(os.path.join(folder, name))
            except OverlayError:
                continue
            entries.append({"id": overlay_id, "name": overlay["name"], "preset": where == "preset"})
        if where == "preset":
            entries.sort(key=lambda e: (PRESET_ORDER.index(e["id"]) if e["id"] in PRESET_ORDER else 99, e["name"]))
        else:
            entries.sort(key=lambda e: e["name"].lower())
        found += entries
    return found


PRESET_ORDER = ["preset:wasd", "preset:fps", "preset:moba", "preset:mouse", "preset:arrows", "preset:controller",
                "preset:racing"]


def load_overlay(overlay_id, presets_dir=None, user_dir=None):
    """The overlay with this id - else the default preset (an overlay that's
    gone or broken still shows something)."""
    for candidate in (overlay_id, DEFAULT_ID):
        path = path_of(candidate, presets_dir, user_dir)
        if path and os.path.isfile(path):
            try:
                overlay = read_file(path)
                overlay["id"] = candidate
                return overlay
            except OverlayError:
                continue
    overlay = normalize_overlay({"name": "WASD+", "elements": keyboard_elements(input_capture.PRESETS["wasd"])})
    overlay["id"] = DEFAULT_ID
    return overlay


def image_bytes(overlay, name):
    """The bytes of one of an overlay's images (see the module notes), or None."""
    if not name:
        return None
    decoded = decode_data_url(overlay.get("images", {}).get(name))
    if decoded:
        return decoded[0]
    folder = overlay.get("dir")
    if folder and safe_image_name(name):
        path = os.path.join(folder, name)
        try:
            if os.path.getsize(path) <= MAX_IMAGE_BYTES:
                with open(path, "rb") as f:
                    return f.read()
        except OSError:
            pass
    return None


def embedded(overlay):
    """The overlay with every image it uses in "images" (data: URLs) -
    for a file of its own, or the editor's page."""
    out = dict(overlay)
    images = {}
    for element in overlay["elements"]:
        for key in IMAGE_KEYS:
            name = element.get(key)
            if name and name not in images:
                raw = image_bytes(overlay, name)
                if raw:
                    images[name] = data_url(raw, name)
    out["images"] = images
    out.pop("dir", None)
    return out


def file_stem(name):
    """A file name (no extension) from an overlay's name."""
    stem = re.sub(r"[^A-Za-z0-9 _.()+-]", "", name).strip(" .")[:60]
    return stem or "Overlay"


def unique_user_id(name, user_dir=None, taken=()):
    stem = file_stem(name)
    folder = user_dir or USER_DIR
    candidate, n = stem, 2
    while f"user:{candidate}" in taken or os.path.exists(os.path.join(folder, f"{candidate}.json")):
        candidate, n = f"{stem} {n}", n + 1
    return f"user:{candidate}"


def save_user_overlay(overlay_id, overlay, user_dir=None):
    """Writes a user overlay (images embedded) - its id says where."""
    where, stem = _stem_of(overlay_id)
    if where != "user":
        raise OverlayError("Presets can't be changed.")
    folder = user_dir or USER_DIR
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{stem}.json")
    text = to_file_json(normalize_overlay(embedded(overlay)))
    partial = f"{path}.partial"
    with open(partial, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(partial, path)
    return path


def delete_user_overlay(overlay_id, user_dir=None):
    where, _stem = _stem_of(overlay_id)
    if where != "user":
        raise OverlayError("Presets can't be deleted.")
    try:
        os.remove(path_of(overlay_id, user_dir=user_dir))
    except FileNotFoundError:
        pass


def export_overlay(overlay, path):
    """A .json file of its own - images in it - to share."""
    text = to_file_json(normalize_overlay(embedded(overlay)))
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


# ---------------------------------------------------------------------------
# Building overlays
# ---------------------------------------------------------------------------

# Where each key sits on a keyboard: (x, y, width), in units.
_ROWS = [
    (-1.2, ["Esc"] + [f"F{n}" for n in range(1, 13)], [1] * 13),
    (0, ["Grave", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "Backspace"], [1] * 11 + [2]),
    (1, ["Tab", "Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P"], [1.5] + [1] * 10),
    (2, ["CapsLock", "A", "S", "D", "F", "G", "H", "J", "K", "L", "Enter"], [1.75] + [1] * 9 + [2]),
    (3, ["Shift", "Z", "X", "C", "V", "B", "N", "M"], [2.25] + [1] * 7),
    (4, ["Ctrl", "Alt", "Space"], [1.5, 1.25, 5]),
]
KEY_SPOTS = {}
for _y, _names, _widths in _ROWS:
    _x = 0.0
    for _name, _width in zip(_names, _widths, strict=True):
        KEY_SPOTS[_name] = (_x, _y, _width)
        _x += _width
KEY_SPOTS.update({"Up": (12.2, 3, 1), "Left": (11.2, 4, 1), "Down": (12.2, 4, 1), "Right": (13.2, 4, 1)})
MOUSE_SPOTS = {"Mouse1": (0, 0, 1.3, 1.6), "Mouse3": (1.3, 0, 0.9, 1.6), "Mouse2": (2.2, 0, 1.3, 1.6),
               "Mouse4": (0, 1.75, 1.3, 0.8), "Mouse5": (2.2, 1.75, 1.3, 0.8)}
del _x, _y, _names, _widths, _name, _width


def _el(kind, ident, label, x, y, w, h, inputs=(), **extra):
    return {"id": ident, "kind": kind, "inputs": list(inputs), "label": label, "x": round(x, 3), "y": round(y, 3),
            "w": round(w, 3), "h": round(h, 3), **extra}


def keyboard_elements(keys):
    """Buttons for keys where they are on a keyboard, mouse buttons to their
    right - trimmed to the keys used."""
    elements = []
    board = [k for k in keys if k in KEY_SPOTS]
    if board:
        left = min(KEY_SPOTS[k][0] for k in board)
        top = min(KEY_SPOTS[k][1] for k in board)
        for key in board:
            x, y, w = KEY_SPOTS[key]
            elements.append(_el("button", key, input_capture.KEYS[key][0], x - left, y - top, w - GAP, 1 - GAP, [key]))
    mouse = [k for k in keys if k in MOUSE_SPOTS]
    if mouse:
        right = max((e["x"] + e["w"] for e in elements), default=-GAP) + GAP + (0.4 if elements else 0)
        top = min(MOUSE_SPOTS[k][1] for k in mouse)
        for key in mouse:
            x, y, w, h = MOUSE_SPOTS[key]
            elements.append(_el("button", key, input_capture.KEYS[key][0], right + x, y - top, w - GAP, h - GAP, [key]))
    return elements


def keyboard_overlay(keys, name="Keyboard"):
    return normalize_overlay({"name": name, "elements": keyboard_elements(keys)})


def controller_elements():
    s = 1.0 - GAP
    return [
        _el("bar", "LT", "LT", 0, 0, 1.6, 0.7, ["pad:LT"], direction="right"),
        _el("bar", "RT", "RT", 5.4, 0, 1.6, 0.7, ["pad:RT"], direction="left"),
        _el("button", "LB", "LB", 0, 0.8, 1.6, 0.6, ["pad:LB"]),
        _el("button", "RB", "RB", 5.4, 0.8, 1.6, 0.6, ["pad:RB"]),
        _el("stick", "L", "", 0, 1.6, 2, 2, ["pad:LS"], axes=["LX", "LY"], shape="circle"),
        _el("stick", "R", "", 4.4, 4.0, 2, 2, ["pad:RS"], axes=["RX", "RY"], shape="circle"),
        _el("button", "Back", "Back", 2.4, 1.6, 1.0, 0.6, ["pad:Back"]),
        _el("button", "Start", "Start", 3.5, 1.6, 1.0, 0.6, ["pad:Start"]),
        _el("button", "DUp", "↑", 2.1, 3.0, s, s, ["pad:DUp"]),
        _el("button", "DLeft", "←", 1.1, 4.0, s, s, ["pad:DLeft"]),
        _el("button", "DRight", "→", 3.1, 4.0, s, s, ["pad:DRight"]),
        _el("button", "DDown", "↓", 2.1, 5.0, s, s, ["pad:DDown"]),
        _el("button", "Y", "Y", 5.1, 1.5, s, s, ["pad:Y"]),
        _el("button", "X", "X", 4.1, 2.2, s, s, ["pad:X"]),
        _el("button", "B", "B", 6.1, 2.2, s, s, ["pad:B"]),
        _el("button", "A", "A", 5.1, 2.9, s, s, ["pad:A"]),
    ]


def racing_elements():
    s = 1.0 - GAP
    return [
        _el("bar", "accelerate", "▲", 1, 0, s, s * 1.4, ["Up", "W", "pad:RT", "pad:A"], direction="up"),
        _el("bar", "left", "◀", 0, 1.5, s, s, ["Left", "A", "pad:LX-"], direction="left"),
        _el("bar", "brake", "▼", 1, 1.5, s, s, ["Down", "S", "pad:LT", "pad:X"], direction="down"),
        _el("bar", "right", "▶", 2, 1.5, s, s, ["Right", "D", "pad:LX+"], direction="right"),
    ]


PRESET_SOURCES = {  # what Dev/tests/test_input_overlays.py checks the shipped presets against
    "wasd": ("WASD+", lambda: keyboard_elements(input_capture.PRESETS["wasd"])),
    "fps": ("FPS", lambda: keyboard_elements(input_capture.PRESETS["fps"])),
    "moba": ("MOBA", lambda: keyboard_elements(input_capture.PRESETS["moba"])),
    "mouse": ("Mouse", lambda: keyboard_elements(input_capture.PRESETS["mouse"])),
    "arrows": ("Arrows", lambda: keyboard_elements(input_capture.PRESETS["arrows"])),
    "controller": ("Controller", controller_elements),
    "racing": ("Racing", racing_elements),
}


def preset_overlay(stem):
    name, elements = PRESET_SOURCES[stem]
    return normalize_overlay({"name": name, "elements": elements()})


def new_element(kind, overlay, x=0.0, y=0.0):
    """A new element of kind, with an id the overlay doesn't have yet."""
    taken = {e["id"] for e in overlay["elements"]}
    base = {"button": "Button", "bar": "Bar", "stick": "Stick", "label": "Label"}[kind]
    n = 1
    while f"{base}{n}" in taken:
        n += 1
    item = {"id": f"{base}{n}", "kind": kind, "x": x, "y": y,
            "label": {"button": "", "bar": "", "stick": "", "label": "Text"}[kind],
            "inputs": {"stick": ["pad:LS"]}.get(kind, []),
            "w": 2 if kind == "stick" else 1 - GAP, "h": 2 if kind == "stick" else 1 - GAP}
    return _element(item, 0, set(taken))


def bounds(overlay):
    """(left, top, width, height) of all of its elements, in units."""
    elements = overlay["elements"]
    if not elements:
        return 0.0, 0.0, 0.0, 0.0
    left = min(e["x"] for e in elements)
    top = min(e["y"] for e in elements)
    right = max(e["x"] + e["w"] for e in elements)
    bottom = max(e["y"] + e["h"] for e in elements)
    return left, top, round(right - left, 3), round(bottom - top, 3)
