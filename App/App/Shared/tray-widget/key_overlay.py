"""The input overlay's picture: the keys, mouse buttons and controller of a
clip's "-inputs.json" (input_capture.py), lit when pressed, in the corner of
the video.

layout() is where everything goes, in key-sized units - the one source for
both the editor's preview (clip_browser/inputs.js draws the same boxes) and
the export, for which render_frames() draws a PNG sequence with Pillow that
clip_edit lays over the clip like any added video track (ffmpeg's image2
demuxer and overlay filter, both in ClipEm's own build). A frame is only
drawn when what's pressed changes; the rest are links to it.

Layouts: "keys" (the allowed keys where they are on a keyboard, mouse
buttons beside them), "controller" (sticks, buttons, triggers) and "racing"
(accelerate, brake and steering, from keys or a controller's triggers and
stick - see input_capture's racing_map). Drawn in ClipEm's own plain style.
"""

import bisect
import os

import input_capture

UNIT_OF_HEIGHT = 0.045  # a key is this much of the frame's height at scale 1
MARGIN_OF_HEIGHT = 0.03
GAP = 0.12  # between keys, in units
FPS = 30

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


ARROWS = {"\u2191": "up", "\u2193": "down", "\u2190": "left", "\u2192": "right",
          "\u25b2": "up", "\u25bc": "down", "\u25c0": "left", "\u25b6": "right"}


def _box(kind, ident, label, x, y, w, h, **extra):
    if label in ARROWS:  # drawn as a triangle: fonts don't all have the arrows
        extra["arrow"], label = ARROWS[label], ""
    return {"kind": kind, "id": ident, "label": label, "x": round(x, 3), "y": round(y, 3), "w": round(w, 3),
            "h": round(h, 3), **extra}


def _keys_layout(keys):
    boxes = []
    board = [k for k in keys if k in KEY_SPOTS]
    if board:
        left = min(KEY_SPOTS[k][0] for k in board)
        top = min(KEY_SPOTS[k][1] for k in board)
        for key in board:
            x, y, w = KEY_SPOTS[key]
            boxes.append(_box("key", key, input_capture.KEYS[key][0], x - left, y - top, w - GAP, 1 - GAP))
    mouse = [k for k in keys if k in MOUSE_SPOTS]
    if mouse:
        right = max((b["x"] + b["w"] for b in boxes), default=-GAP) + GAP + (0.4 if boxes else 0)
        top = min(MOUSE_SPOTS[k][1] for k in mouse)
        for key in mouse:
            x, y, w, h = MOUSE_SPOTS[key]
            boxes.append(_box("key", key, input_capture.KEYS[key][0], right + x, y - top, w - GAP, h - GAP))
    return boxes


def _controller_layout():
    s = 1.0 - GAP
    boxes = [
        _box("trigger", "LT", "LT", 0, 0, 1.6, 0.7, direction="right"),
        _box("trigger", "RT", "RT", 5.4, 0, 1.6, 0.7, direction="left"),
        _box("button", "LB", "LB", 0, 0.8, 1.6, 0.6), _box("button", "RB", "RB", 5.4, 0.8, 1.6, 0.6),
        _box("stick", "L", "", 0, 1.6, 2, 2, axes=["LX", "LY"], click="LS"),
        _box("stick", "R", "", 4.4, 4.0, 2, 2, axes=["RX", "RY"], click="RS"),
        _box("button", "Back", "Back", 2.4, 1.6, 1.0, 0.6),
        _box("button", "Start", "Start", 3.5, 1.6, 1.0, 0.6),
        _box("button", "DUp", "↑", 2.1, 3.0, s, s), _box("button", "DLeft", "←", 1.1, 4.0, s, s),
        _box("button", "DRight", "→", 3.1, 4.0, s, s), _box("button", "DDown", "↓", 2.1, 5.0, s, s),
        _box("button", "Y", "Y", 5.1, 1.5, s, s), _box("button", "X", "X", 4.1, 2.2, s, s),
        _box("button", "B", "B", 6.1, 2.2, s, s), _box("button", "A", "A", 5.1, 2.9, s, s),
    ]
    return boxes


def _racing_layout(racing_map):
    s = 1.0 - GAP
    return [
        _box("bar", "accelerate", "▲", 1, 0, s, s * 1.4, direction="up", inputs=racing_map["accelerate"]),
        _box("bar", "left", "◀", 0, 1.5, s, s, direction="left", inputs=racing_map["left"]),
        _box("bar", "brake", "▼", 1, 1.5, s, s, direction="down", inputs=racing_map["brake"]),
        _box("bar", "right", "▶", 2, 1.5, s, s, direction="right", inputs=racing_map["right"]),
    ]


def layout(settings):
    """{"boxes": [...], "width", "height"} in units, for input_capture's
    (normalized) settings."""
    if settings["layout"] == "controller":
        boxes = _controller_layout()
    elif settings["layout"] == "racing":
        boxes = _racing_layout(settings["racing_map"])
    else:
        boxes = _keys_layout(settings["keys"])
    width = max((b["x"] + b["w"] for b in boxes), default=0)
    height = max((b["y"] + b["h"] for b in boxes), default=0)
    return {"boxes": boxes, "width": round(width, 3), "height": round(height, 3)}


def placement(settings, box_layout, frame_w, frame_h, place=None):
    """(unit px, left, top) of the overlay in a frame_w x frame_h frame.
    place: the editor's {"x", "y"} (its centre, in frame fractions), else
    the corner from Settings."""
    unit = max(4, round(frame_h * UNIT_OF_HEIGHT * settings["scale"]))
    pad = unit * 0.3
    width, height = box_layout["width"] * unit + 2 * pad, box_layout["height"] * unit + 2 * pad
    if place and isinstance(place.get("x"), (int, float)) and isinstance(place.get("y"), (int, float)):
        left, top = frame_w * place["x"] - width / 2, frame_h * place["y"] - height / 2
    else:
        margin = frame_h * MARGIN_OF_HEIGHT
        corner = settings["position"]
        left = margin if corner.endswith("left") else frame_w - width - margin
        top = margin if corner.startswith("top") else frame_h - height - margin
    left = min(max(0, left), max(0, frame_w - width))
    top = min(max(0, top), max(0, frame_h - height))
    return unit, round(left), round(top)


# ---------------------------------------------------------------------------
# What's pressed when
# ---------------------------------------------------------------------------


class Timeline:
    """A loaded "-inputs.json" (input_capture.load_sidecar), asked about clip
    times. The sidecar's times are seconds before the save event, which is
    the end of the source file, give or take the recorder's latency."""

    def __init__(self, data, source_duration):
        self.data = data
        self.offset = source_duration - data["latency"]  # clip time of the save event
        self._starts = {kind: {name: [s for s, _e in spans] for name, spans in data[kind].items()}
                        for kind in ("keys", "buttons")}
        self._axis_times = {name: [t for t, _v in samples] for name, samples in data["axes"].items()}

    def _held(self, kind, name, rel):
        spans = self.data[kind].get(name)
        if not spans:
            return False
        i = bisect.bisect_right(self._starts[kind][name], rel) - 1
        if i < 0:
            return False
        start, end = spans[i]
        return start <= rel and (rel < end or end == 0)  # end 0: still held when the clip was saved

    def _axis(self, name, rel):
        samples = self.data["axes"].get(name)
        if not samples:
            return 0.0
        i = bisect.bisect_right(self._axis_times[name], rel) - 1
        return samples[i][1] if i >= 0 else 0.0

    def state(self, t):
        """{"keys": {id}, "buttons": {id}, "axes": {id: value}} at clip time t."""
        rel = t - self.offset
        return {"keys": {k for k in self.data["keys"] if self._held("keys", k, rel)},
                "buttons": {b for b in self.data["buttons"] if self._held("buttons", b, rel)},
                "axes": {a: self._axis(a, rel) for a in self.data["axes"]}}

    def changes(self, start, end):
        """Every clip time in [start, end] something changes at, sorted."""
        times = {start}
        for kind in ("keys", "buttons"):
            for spans in self.data[kind].values():
                for s, e in spans:
                    times.update(t + self.offset for t in (s, e))
        for samples in self.data["axes"].values():
            times.update(t + self.offset for t, _v in samples)
        return sorted(t for t in times if start <= t <= end)


def input_value(name, state):
    """0..1 for one of the racing map's inputs ("W", "pad:A", "pad:RT", "pad:LX-")."""
    if not name.startswith("pad:"):
        return 1.0 if name in state["keys"] else 0.0
    name = name[4:]
    if name in state["buttons"]:
        return 1.0
    sign = 1 if name.endswith("+") else -1 if name.endswith("-") else 0
    axis = state["axes"].get(name.rstrip("+-"), 0.0)
    return max(0.0, min(1.0, axis * sign if sign else axis))


def lit(box, state):
    """How pressed a box is, 0..1."""
    if box["kind"] == "key":
        return 1.0 if box["id"] in state["keys"] else 0.0
    if box["kind"] == "button":
        return 1.0 if box["id"] in state["buttons"] else 0.0
    if box["kind"] == "trigger":
        return max(0.0, min(1.0, state["axes"].get(box["id"], 0.0)))
    if box["kind"] == "stick":
        return 1.0 if box.get("click") in state["buttons"] else 0.0
    if box["kind"] == "bar":
        return max((input_value(i, state) for i in box["inputs"]), default=0.0)
    return 0.0


def frame_key(box_layout, state):
    """What a frame shows - equal for frames that look the same."""
    parts = []
    for box in box_layout["boxes"]:
        value = round(lit(box, state), 2)
        if box["kind"] == "stick":
            x, y = (round(state["axes"].get(a, 0.0), 2) for a in box["axes"])
            parts.append((value, x, y))
        else:
            parts.append(value)
    return tuple(parts)


# ---------------------------------------------------------------------------
# Drawing (Pillow) - clip_browser/inputs.js draws the same
# ---------------------------------------------------------------------------


def _rgb(color, alpha=255):
    return (int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16), alpha)


def _mix(a, b, amount):
    return tuple(round(x + (y - x) * amount) for x, y in zip(a, b, strict=True))


_fonts = {}


def _arrow(canvas, box, x0, y0, x1, y1, fill):
    cx, cy, r = (x0 + x1) / 2, (y0 + y1) / 2, min(x1 - x0, y1 - y0) * 0.26
    points = {"up": [(cx - r, cy + r * 0.6), (cx + r, cy + r * 0.6), (cx, cy - r * 0.9)],
              "down": [(cx - r, cy - r * 0.6), (cx + r, cy - r * 0.6), (cx, cy + r * 0.9)],
              "left": [(cx + r * 0.6, cy - r), (cx + r * 0.6, cy + r), (cx - r * 0.9, cy)],
              "right": [(cx - r * 0.6, cy - r), (cx - r * 0.6, cy + r), (cx + r * 0.9, cy)]}[box["arrow"]]
    canvas.polygon(points, fill=fill)


def _label(canvas, box, x0, y0, x1, y1, fill, size):
    font = _font(size)
    while size > 6 and canvas.textlength(box["label"], font=font) > (x1 - x0) * 0.86:
        size -= 1
        font = _font(size)
    canvas.text(((x0 + x1) / 2, (y0 + y1) / 2), box["label"], fill=fill, font=font, anchor="mm")


def _font(size):
    from PIL import ImageFont

    if size not in _fonts:
        try:
            _fonts[size] = ImageFont.load_default(size)
        except TypeError:  # an old Pillow without the scalable default
            _fonts[size] = ImageFont.load_default()
    return _fonts[size]


def draw(box_layout, state, settings, unit):
    """One frame: an RGBA picture of the overlay at this unit size."""
    from PIL import Image, ImageDraw

    pad = unit * 0.3
    width = max(1, round(box_layout["width"] * unit + 2 * pad))
    height = max(1, round(box_layout["height"] * unit + 2 * pad))
    style = settings["style"]
    alpha = round(255 * settings["opacity"])
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    canvas = ImageDraw.Draw(image)
    canvas.rounded_rectangle([0, 0, width - 1, height - 1], radius=round(unit * 0.25),
                             fill=_rgb(style["background"], round(alpha * 0.55)))
    key, pressed, text = _rgb(style["key"], alpha), _rgb(style["pressed"], alpha), _rgb(style["text"], alpha)
    size = max(6, round(unit * 0.38))
    for box in box_layout["boxes"]:
        x0, y0 = pad + box["x"] * unit, pad + box["y"] * unit
        x1, y1 = x0 + box["w"] * unit, y0 + box["h"] * unit
        value = lit(box, state)
        radius = min(round(unit * 0.15), int((x1 - x0) / 2), int((y1 - y0) / 2))
        if box["kind"] == "stick":
            canvas.ellipse([x0, y0, x1, y1], fill=pressed if value else key)
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            reach = (x1 - x0) / 2 * 0.62
            dx = state["axes"].get(box["axes"][0], 0.0) * reach
            dy = -state["axes"].get(box["axes"][1], 0.0) * reach
            dot = (x1 - x0) * 0.17
            canvas.ellipse([cx + dx - dot, cy + dy - dot, cx + dx + dot, cy + dy + dot], fill=text)
            continue
        if box["kind"] in ("trigger", "bar"):
            canvas.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=key)
            if value > 0:
                direction = box.get("direction", "up")
                if direction == "up":
                    fill = [x0, y1 - (y1 - y0) * value, x1, y1]
                elif direction == "down":
                    fill = [x0, y0, x1, y0 + (y1 - y0) * value]
                elif direction == "left":
                    fill = [x1 - (x1 - x0) * value, y0, x1, y1]
                else:
                    fill = [x0, y0, x0 + (x1 - x0) * value, y1]
                canvas.rounded_rectangle(fill, radius=min(radius, int((fill[2] - fill[0]) / 2),
                                                          int((fill[3] - fill[1]) / 2)), fill=pressed)
        else:
            canvas.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=_mix(key, pressed, value))
        if box.get("arrow"):
            _arrow(canvas, box, x0, y0, x1, y1, text)
        elif box["label"]:
            _label(canvas, box, x0, y0, x1, y1, text, size)
    return image


def render_frames(timeline, settings, unit, start, end, out_dir, fps=FPS):
    """PNGs of the overlay from clip time start to end, fps a second, named
    %06d.png from 0 - a frame drawn only when it changes. Returns how many."""
    box_layout = layout(settings)
    count = max(1, int((end - start) * fps) + 1)
    last_key, last_path = None, None
    for number in range(count):
        state = timeline.state(start + number / fps)
        key = frame_key(box_layout, state)
        path = os.path.join(out_dir, f"{number:06d}.png")
        if key == last_key:
            try:
                os.link(last_path, path)
                continue
            except OSError:
                pass
        draw(box_layout, state, settings, unit).save(path, compress_level=1)
        last_key, last_path = key, path
    return count
