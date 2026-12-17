"""The input overlay's picture: an overlay (input_overlays.py - a .json file
of buttons, bars, sticks and labels, where they go, their images) lit by
the keys, mouse buttons and controller of a clip's "-inputs.json"
(input_capture.py), in the corner of the video.

layout() is the overlay's elements as drawn, in key-sized units - the one
source for both the editor's preview (clip_browser/inputs.js draws the same)
and the export, for which render_frames() draws a PNG sequence with Pillow
that clip_edit lays over the clip like any added video track (ffmpeg's
image2 demuxer and overlay filter, both in ClipEm's own build). A frame is
only drawn when what's pressed changes; the rest are links to it.
"""

import bisect
import io
import os

import input_overlays

UNIT_OF_HEIGHT = 0.045  # a key is this much of the frame's height at scale 1
MARGIN_OF_HEIGHT = 0.03
FPS = 30
TINT = 0.6  # how strongly an image without a pressed_image is tinted the pressed colour
STICK_REACH = 0.62  # how far a stick's dot goes, of the stick's radius
KNOB = 0.17  # the dot's radius, of the stick's width
LABEL_SIZE = 0.38  # text height, of a unit, unless the element says


ARROWS = {"↑": "up", "↓": "down", "←": "left", "→": "right",
          "▲": "up", "▼": "down", "◀": "left", "▶": "right"}
# A controller's face-button marks, drawn as outlines (fonts don't all have them).
SYMBOLS = {"△": "triangle", "○": "circle", "✕": "cross", "□": "square"}


def layout(overlay):
    """{"boxes", "width", "height", "style"} - the overlay's elements moved
    so the top left one is at 0, 0, in units; an arrow label as "arrow"
    (drawn as a triangle: fonts don't all have them), a face-button mark as
    "symbol" (SYMBOLS, drawn as lines); a "gamepad" shape's
    parts as "parts" (input_overlays.GAMEPAD_PARTS), for inputs.js too."""
    left, top, width, height = input_overlays.bounds(overlay)
    boxes = []
    for element in overlay["elements"]:
        box = dict(element, x=round(element["x"] - left, 3), y=round(element["y"] - top, 3))
        if box["label"] in ARROWS:
            box["arrow"], box["label"] = ARROWS[box["label"]], ""
        elif box["label"] in SYMBOLS:
            box["symbol"], box["label"] = SYMBOLS[box["label"]], ""
        if box["shape"] == "gamepad":
            box["parts"] = [list(part) for part in input_overlays.GAMEPAD_PARTS]
        boxes.append(box)
    return {"boxes": boxes, "width": width, "height": height, "style": dict(overlay["style"])}


def placement(settings, box_layout, frame_w, frame_h, place=None):
    """(unit px, left, top) of the overlay in a frame_w x frame_h frame.
    place: the editor's {"x", "y"} (its centre, in frame fractions), else
    Settings' own spot (its "x", "y", if it's been moved), else its corner."""
    unit = max(4, round(frame_h * UNIT_OF_HEIGHT * settings["scale"]))
    pad = unit * box_layout["style"]["padding"]
    width, height = box_layout["width"] * unit + 2 * pad, box_layout["height"] * unit + 2 * pad
    if not (place and place.get("x") is not None) and settings.get("x") is not None \
            and settings.get("y") is not None:
        place = {"x": settings["x"], "y": settings["y"]}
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
    """A loaded "-inputs.json" (input_capture.load_sidecar), asked about the
    times of the file it was saved with. The sidecar's times are seconds
    before the save event, and the file ends `latency` before that (the
    file is written, then announced - tray_tracks.EVENT_LATENCY_SECONDS)."""

    def __init__(self, data, source_duration):
        self.data = data
        self.offset = event_time(source_duration, data["latency"])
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
        """{"keys": {id}, "buttons": {id}, "axes": {id: value}} at file time t."""
        rel = t - self.offset
        return {"keys": {k for k in self.data["keys"] if self._held("keys", k, rel)},
                "buttons": {b for b in self.data["buttons"] if self._held("buttons", b, rel)},
                "axes": {a: self._axis(a, rel) for a in self.data["axes"]}}

    def changes(self, start, end):
        """Every file time in [start, end] something changes at, sorted."""
        times = {start}
        for kind in ("keys", "buttons"):
            for spans in self.data[kind].values():
                for s, e in spans:
                    times.update(t + self.offset for t in (s, e))
        for samples in self.data["axes"].values():
            times.update(t + self.offset for t, _v in samples)
        return sorted(t for t in times if start <= t <= end)


def event_time(source_duration, latency):
    """The time in the saved file of the save event the sidecar's times count
    back from: after the file's end, by the latency."""
    return round(source_duration + latency, 3)


def input_value(name, state):
    """0..1 for one of an element's inputs ("W", "pad:A", "pad:RT", "pad:LX-")."""
    if not name.startswith("pad:"):
        return 1.0 if name in state["keys"] else 0.0
    name = name[4:]
    if name in state["buttons"]:
        return 1.0
    sign = 1 if name.endswith("+") else -1 if name.endswith("-") else 0
    axis = state["axes"].get(name.rstrip("+-"), 0.0)
    return max(0.0, min(1.0, axis * sign if sign else axis))


def lit(box, state):
    """How pressed an element is, 0..1: its most pressed input."""
    if box["kind"] == "label":
        return 0.0
    return max((input_value(name, state) for name in box["inputs"]), default=0.0)


def stick_position(box, state):
    """Where a stick's dot is, -1..1 each way (up is +)."""
    if box["kind"] != "stick":
        return 0.0, 0.0
    return tuple(max(-1.0, min(1.0, state["axes"].get(axis, 0.0))) for axis in box["axes"])


def frame_key(box_layout, state):
    """What a frame shows - equal for frames that look the same."""
    parts = []
    for box in box_layout["boxes"]:
        value = round(lit(box, state), 2)
        if box["kind"] == "stick":
            x, y = (round(v, 2) for v in stick_position(box, state))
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


def _font(size):
    from PIL import ImageFont

    if size not in _fonts:
        try:
            _fonts[size] = ImageFont.load_default(size)
        except TypeError:  # an old Pillow without the scalable default
            _fonts[size] = ImageFont.load_default()
    return _fonts[size]


class Images:
    """An overlay's images (input_overlays.image_bytes), decoded once and
    kept at each size they're drawn at."""

    def __init__(self, overlay):
        self.overlay = overlay
        self._decoded = {}
        self._sized = {}

    def get(self, name, size):
        """The image, RGBA, stretched to size - or None."""
        if not name:
            return None
        key = (name, size)
        if key not in self._sized:
            if name not in self._decoded:
                self._decoded[name] = self._decode(name)
            image = self._decoded[name]
            self._sized[key] = image.resize(size) if image is not None else None
        return self._sized[key]

    def _decode(self, name):
        from PIL import Image

        raw = input_overlays.image_bytes(self.overlay, name)
        if not raw:
            return None
        try:
            image = Image.open(io.BytesIO(raw))
            image.seek(0)
            return image.convert("RGBA")
        except Exception:  # a broken picture draws as if there were none
            return None


def _mask(size, shape, radius):
    """A whole-box mask: the overlay's backing."""
    return _shape_mask(size, {"shape": shape, "corners": None}, 0, {"radius": 0}, radius_px=radius)


def corner_radii(box, unit, style):
    """Each corner's radius in pixels (top left, top right, bottom right, bottom left)."""
    if box["shape"] == "rect":
        return [0, 0, 0, 0]
    if box.get("corners"):
        return [r * unit for r in box["corners"]]
    return [unit * style["radius"]] * 4


def _rounded(canvas, x0, y0, x1, y1, radii, fill):
    w, h = x1 - x0, y1 - y0
    radii = [max(0.0, min(r, w / 2, h / 2)) for r in radii]
    if max(radii) - min(radii) < 0.5:
        canvas.rounded_rectangle([x0, y0, x1, y1], radius=round(radii[0]), fill=fill)
        return
    import math

    points = []
    # Clockwise from the top left: each corner's arc, around its centre.
    for (cx, cy, start), r in zip(((x0, y0, 180), (x1, y0, 270), (x1, y1, 0), (x0, y1, 90)), radii, strict=True):
        ox = cx + (r if cx == x0 else -r)
        oy = cy + (r if cy == y0 else -r)
        steps = max(1, int(r / 2))
        for n in range(steps + 1):
            angle = math.radians(start + 90 * n / steps)
            points.append((ox + r * math.cos(angle), oy + r * math.sin(angle)))
    canvas.polygon(points, fill=fill)


def _shape_mask(size, box, unit, style, inset=0, radius_px=None):
    """The element's shape as a mask - inset pixels smaller all round (for
    its outline: the shape in the outline colour, then this in its own)."""
    from PIL import Image, ImageDraw

    w, h = size
    mask = Image.new("L", size, 0)
    canvas = ImageDraw.Draw(mask)
    i = inset
    if w - 1 - 2 * i <= 0 or h - 1 - 2 * i <= 0:
        return mask
    shape = box["shape"]
    if shape == "circle":
        canvas.ellipse([i, i, w - 1 - i, h - 1 - i], fill=255)
    elif shape == "gamepad":
        for kind, *n in input_overlays.GAMEPAD_PARTS:
            if kind == "rrect":
                x0, y0, x1, y1, r = n
                _rounded(canvas, x0 * (w - 1) + i, y0 * (h - 1) + i, x1 * (w - 1) - i, y1 * (h - 1) - i,
                         [max(0.0, r * h - i)] * 4, 255)
            else:
                cx, cy, rx, ry = n
                canvas.ellipse([cx * (w - 1) - rx * w + i, cy * (h - 1) - ry * h + i,
                                cx * (w - 1) + rx * w - i, cy * (h - 1) + ry * h - i], fill=255)
    else:
        radii = [radius_px] * 4 if radius_px is not None else corner_radii(box, unit, style)
        _rounded(canvas, i, i, w - 1 - i, h - 1 - i, [max(0.0, r - i) for r in radii], 255)
    return mask


def _solid(size, color, mask):
    from PIL import Image

    layer = Image.new("RGBA", size, color[:3] + (0,))
    layer.putalpha(mask)
    return layer


def _faded(image, amount):
    """image with its alpha times amount."""
    if amount >= 1:
        return image
    out = image.copy()
    out.putalpha(out.getchannel("A").point(lambda a: round(a * amount)))
    return out


def _tint(image, color, amount):
    """The pressed colour over where image is, amount of the way."""
    from PIL import Image

    layer = Image.new("RGBA", image.size, color[:3] + (0,))
    layer.putalpha(image.getchannel("A").point(lambda a: round(a * TINT * amount)))
    return layer


def _fill_region(size, direction, value):
    w, h = size
    if direction == "up":
        return (0, round(h - h * value), w, h)
    if direction == "down":
        return (0, 0, w, round(h * value))
    if direction == "left":
        return (round(w - w * value), 0, w, h)
    return (0, 0, round(w * value), h)


def _only(layer, region):
    """layer, clear outside region (left, top, right, bottom)."""
    from PIL import Image, ImageChops

    keep = Image.new("L", layer.size, 0)
    keep.paste(255, region)
    out = layer.copy()
    out.putalpha(ImageChops.multiply(layer.getchannel("A"), keep))
    return out


def _arrow(canvas, direction, w, h, fill):
    cx, cy, r = w / 2, h / 2, min(w, h) * 0.26
    points = {"up": [(cx - r, cy + r * 0.6), (cx + r, cy + r * 0.6), (cx, cy - r * 0.9)],
              "down": [(cx - r, cy - r * 0.6), (cx + r, cy - r * 0.6), (cx, cy + r * 0.9)],
              "left": [(cx + r * 0.6, cy - r), (cx + r * 0.6, cy + r), (cx - r * 0.9, cy)],
              "right": [(cx - r * 0.6, cy - r), (cx - r * 0.6, cy + r), (cx + r * 0.9, cy)]}[direction]
    canvas.polygon(points, fill=fill)


def symbol_points(symbol, w, h):
    """(the lines' width, [the shape's points]) of a face-button mark in a
    w x h box - "circle" is its bounding box. inputs.js draws the same."""
    cx, cy, r = w / 2, h / 2, min(w, h) * 0.26
    width = max(1, round(min(w, h) * 0.09))
    if symbol == "triangle":
        return width, [(cx - r, cy + r * 0.75), (cx + r, cy + r * 0.75), (cx, cy - r * 0.95)]
    if symbol == "square":
        r *= 0.85
        return width, [(cx - r, cy - r), (cx + r, cy - r), (cx + r, cy + r), (cx - r, cy + r)]
    if symbol == "cross":
        r *= 0.85
        return width, [(cx - r, cy - r), (cx + r, cy + r), (cx + r, cy - r), (cx - r, cy + r)]
    return width, [(cx - r, cy - r), (cx + r, cy + r)]


def _symbol(canvas, symbol, w, h, fill):
    width, points = symbol_points(symbol, w, h)
    if symbol == "circle":
        canvas.ellipse(points, outline=fill, width=width)
    elif symbol == "cross":
        canvas.line(points[:2], fill=fill, width=width)
        canvas.line(points[2:], fill=fill, width=width)
    else:
        canvas.line(points + [points[0], points[1]], fill=fill, width=width, joint="curve")


def _label(canvas, text, w, h, fill, size):
    font = _font(size)
    while size > 6 and canvas.textlength(text, font=font) > w * 0.86:
        size -= 1
        font = _font(size)
    canvas.text((w / 2, h / 2), text, fill=fill, font=font, anchor="mm")


def outline_px(style, unit):
    """The outline's width in pixels (0: none)."""
    width = style.get("outline_width") or 0
    return max(1, round(unit * width)) if width > 0 else 0


def draw_element(box, size, state, style, unit, images):
    """One element, as an RGBA picture of size (its box, in pixels)."""
    from PIL import Image, ImageDraw

    w, h = size
    colors = {key: _rgb(box["colors"].get(key) or style[key]) for key in ("key", "pressed", "text")}
    colors["outline"] = _rgb(style.get("outline") or style["text"])
    value = lit(box, state)
    image = images.get(box["image"], size) if images else None
    pressed_image = images.get(box["pressed_image"], size) if images else None
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    kind = box["kind"]
    line = outline_px(style, unit) if image is None and kind != "label" else 0
    full = _shape_mask(size, box, unit, style)
    mask = _shape_mask(size, box, unit, style, line) if line else full
    if line:
        layer.alpha_composite(_solid(size, colors["outline"], full))

    if kind == "label":
        if image is not None:
            layer.alpha_composite(image)
    elif kind == "panel":
        layer.alpha_composite(image if image is not None else _solid(size, colors["key"], mask))
    elif kind in ("button", "stick"):
        if image is not None:
            layer.alpha_composite(image)
            if value > 0:
                layer.alpha_composite(_faded(pressed_image, value) if pressed_image is not None
                                      else _tint(image, colors["pressed"], value))
        else:
            layer.alpha_composite(_solid(size, _mix(colors["key"], colors["pressed"], value), mask))
            if value > 0 and pressed_image is not None:
                layer.alpha_composite(_faded(pressed_image, value))
    elif kind == "bar":
        layer.alpha_composite(image if image is not None else _solid(size, colors["key"], mask))
        if value > 0:
            if pressed_image is not None:
                fill = pressed_image
            elif image is not None:
                fill = _tint(image, colors["pressed"], 1 / TINT)
            else:
                fill = _solid(size, colors["pressed"], mask)
            layer.alpha_composite(_only(fill, _fill_region(size, box["direction"], value)))

    canvas = ImageDraw.Draw(layer)
    if kind == "stick":
        x, y = stick_position(box, state)
        reach = w / 2 * STICK_REACH
        cx, cy = w / 2 + x * reach, h / 2 - y * reach * (h / w if w else 1)
        dot = max(1, round(w * KNOB))
        knob = images.get(box["knob_image"], (2 * dot, 2 * dot)) if images else None
        if knob is not None:
            layer.alpha_composite(knob, (round(cx - dot), round(cy - dot)))
        else:
            canvas.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=colors["text"])
    if box.get("arrow"):
        _arrow(canvas, box["arrow"], w, h, colors["text"])
    elif box.get("symbol"):
        _symbol(canvas, box["symbol"], w, h, colors["text"])
    elif box["label"]:
        _label(canvas, box["label"], w, h, colors["text"],
               max(6, round(unit * (box["font_size"] or LABEL_SIZE))))
    return layer


def overlay_size(box_layout, unit):
    pad = unit * box_layout["style"]["padding"]
    return (max(1, round(box_layout["width"] * unit + 2 * pad)), max(1, round(box_layout["height"] * unit + 2 * pad)))


def element_rect(box, box_layout, unit):
    """(left, top, width, height) of an element in the overlay's picture, pixels."""
    pad = unit * box_layout["style"]["padding"]
    left, top = round(pad + box["x"] * unit), round(pad + box["y"] * unit)
    right, bottom = round(pad + (box["x"] + box["w"]) * unit), round(pad + (box["y"] + box["h"]) * unit)
    return left, top, max(1, right - left), max(1, bottom - top)


def draw(box_layout, state, settings, unit, images=None):
    """One frame: an RGBA picture of the overlay at this unit size.
    settings: its "opacity" (Settings', or the edit's)."""
    from PIL import Image

    style = box_layout["style"]
    width, height = overlay_size(box_layout, unit)
    frame = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if style["background_opacity"] > 0:
        background = _solid((width, height), _rgb(style["background"]), _mask((width, height), "rounded",
                                                                                round(unit * 0.25)))
        frame.alpha_composite(_faded(background, style["background_opacity"]))
    for box in box_layout["boxes"]:
        left, top, w, h = element_rect(box, box_layout, unit)
        frame.alpha_composite(draw_element(box, (w, h), state, style, unit, images), (left, top))
    opacity = settings.get("opacity", 1.0)
    return _faded(frame, opacity) if opacity < 1 else frame


def render_frames(timeline, overlay, settings, unit, start, end, out_dir, fps=FPS):
    """PNGs of the overlay from file time start to end, fps a second, named
    %06d.png from 0 - a frame drawn only when it changes. Returns how many."""
    box_layout = layout(overlay)
    images = Images(overlay)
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
        draw(box_layout, state, settings, unit, images).save(path, compress_level=1)
        last_key, last_path = key, path
    return count
