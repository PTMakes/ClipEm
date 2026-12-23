"use strict";

// The input overlay in the editor: the keys, mouse buttons and controller
// recorded with the clip ("-inputs.json", tray-widget/input_capture.py), as
// a track above the clip's video while it's on - one thin line per input, its
// On/Off and Edit in the bar above the tracks - and drawn over the preview where the export puts
// it. The overlay itself is a .json file (tray-widget/input_overlays.py,
// made in Settings > Input Overlay); key_overlay.py draws the export's
// frames from the same layout and numbers (api/project's "inputs"), so the
// two match.
//
// The edit's choice is ed.inputs_overlay: null until it makes one (Settings
// > Clip Editor's "Input overlay on by default" decides), else {shown, x, y,
// scale, opacity, overlay} - x/y the overlay's centre in frame fractions, or
// null for Settings' corner; scale/opacity/overlay null for Settings'.

const inputsCanvas = $("inputs-overlay");
const TINT = 0.6; // key_overlay.TINT and the rest: drawn the same
const STICK_REACH = 0.62;
const KNOB = 0.17;
const LABEL_SIZE = 0.38;
let overlayData = {}; // overlay id -> api/input-overlay's {id, name, layout, images}, or "loading"
let overlayDataOf = null; // the ed.inputs they were fetched for: a clip opened again fetches them again
const overlayPictures = {}; // data: URL -> Image

function overlayShown() {
  if (!ed.inputs) return false;
  return ed.inputs_overlay ? ed.inputs_overlay.shown : !!ed.inputs.settings.auto_show;
}

function overlayChoice() {
  return ed.inputs_overlay || { shown: overlayShown(), x: null, y: null, scale: null, opacity: null, overlay: null };
}

function overlaySettings() {
  const settings = ed.inputs.settings;
  const chosen = ed.inputs_overlay || {};
  return { ...settings, scale: chosen.scale || settings.scale, opacity: chosen.opacity || settings.opacity,
    overlay: chosen.overlay || settings.overlay };
}

function setOverlay(changes) {
  ed.inputs_overlay = { ...overlayChoice(), ...changes };
}

// The overlay drawn now: the edit's, else Settings' - fetched the first time
// it's asked for (null until then).
function currentOverlay() {
  if (!ed.inputs) return null;
  if (overlayDataOf !== ed.inputs) {
    overlayData = {};
    overlayDataOf = ed.inputs;
  }
  const first = ed.inputs.overlay;
  if (first && !overlayData[first.id]) overlayData[first.id] = first;
  if (first && !overlayData[ed.inputs.settings.overlay]) overlayData[ed.inputs.settings.overlay] = first;
  const id = overlaySettings().overlay;
  const found = overlayData[id];
  if (found === undefined) {
    overlayData[id] = "loading";
    const table = overlayData;
    api(`api/input-overlay?id=${encodeURIComponent(id)}`).then((data) => {
      table[id] = data;
      if (ed.inputs && overlayShown()) drawInputs(position());
    }).catch(() => { delete table[id]; });
  }
  return found && found !== "loading" ? found : null;
}

function overlayPicture(overlay, name) {
  const url = name && overlay.images[name];
  if (!url) return null;
  if (!overlayPictures[url]) {
    const image = new Image();
    image.addEventListener("load", () => { if (ed.inputs && overlayShown()) drawInputs(position()); });
    image.src = url;
    overlayPictures[url] = image;
  }
  const image = overlayPictures[url];
  return image.complete && image.naturalWidth ? image : null;
}

// ---------------------------------------------------------------------------
// What's pressed when (key_overlay.Timeline)
// ---------------------------------------------------------------------------

function heldAt(spans, rel) {
  return (spans || []).some(([start, end]) => start <= rel && (rel < end || end === 0));
}

function axisAt(samples, rel) {
  let value = 0;
  for (const [t, v] of samples || []) {
    if (t > rel) break;
    value = v;
  }
  return value;
}

// At clip time t: {keys: Set, buttons: Set, axes: {id: value}}.
function inputsState(t) {
  const data = ed.inputs;
  const rel = t - data.offset;
  const held = (table) => new Set(Object.keys(table).filter((id) => heldAt(table[id], rel)));
  const axes = {};
  for (const [id, samples] of Object.entries(data.axes)) axes[id] = axisAt(samples, rel);
  return { keys: held(data.keys), buttons: held(data.buttons), axes };
}

function inputValue(name, state) {
  if (!name.startsWith("pad:")) return state.keys.has(name) ? 1 : 0;
  const id = name.slice(4);
  if (state.buttons.has(id)) return 1;
  const sign = id.endsWith("+") ? 1 : id.endsWith("-") ? -1 : 0;
  const axis = state.axes[id.replace(/[+-]$/, "")] || 0;
  return clamp(sign ? axis * sign : axis, 0, 1);
}

function boxLit(box, state) {
  if (box.kind === "label") return 0;
  return Math.max(0, ...box.inputs.map((name) => inputValue(name, state)));
}

function stickPosition(box, state) {
  if (box.kind !== "stick") return [0, 0];
  return box.axes.map((axis) => clamp(state.axes[axis] || 0, -1, 1));
}

// ---------------------------------------------------------------------------
// Where it goes (key_overlay.placement), in the exported frame's pixels
// ---------------------------------------------------------------------------

function exportFrame() {
  return ed.crop ? { x: ed.crop.x, y: ed.crop.y, w: ed.crop.w, h: ed.crop.h }
    : { x: 0, y: 0, w: ed.info.width, h: ed.info.height };
}

function overlayPlacement(settings, frameW, frameH, place, layout) {
  const unit = Math.max(4, Math.round(frameH * ed.inputs.unit_of_height * settings.scale));
  const pad = unit * layout.style.padding;
  const width = layout.width * unit + 2 * pad;
  const height = layout.height * unit + 2 * pad;
  let left;
  let top;
  // The edit's own spot, else Settings' (moved in Test It), else Settings' corner.
  if (!(place && place.x != null && place.y != null) && settings.x != null && settings.y != null) {
    place = { x: settings.x, y: settings.y };
  }
  if (place && place.x != null && place.y != null) {
    left = frameW * place.x - width / 2;
    top = frameH * place.y - height / 2;
  } else {
    const margin = frameH * ed.inputs.margin_of_height;
    left = settings.position.endsWith("left") ? margin : frameW - width - margin;
    top = settings.position.startsWith("top") ? margin : frameH - height - margin;
  }
  left = clamp(left, 0, Math.max(0, frameW - width));
  top = clamp(top, 0, Math.max(0, frameH - height));
  return { unit, left: Math.round(left), top: Math.round(top), width, height };
}

// ---------------------------------------------------------------------------
// The preview (key_overlay.draw)
// ---------------------------------------------------------------------------

function mixColour(a, b, amount) {
  const pa = parseInt(a.slice(1), 16);
  const pb = parseInt(b.slice(1), 16);
  const part = (shift) => Math.round(((pa >> shift) & 255) + (((pb >> shift) & 255) - ((pa >> shift) & 255)) * amount);
  return `#${[16, 8, 0].map((s) => part(s).toString(16).padStart(2, "0")).join("")}`;
}

// Each corner's radius in pixels (key_overlay.corner_radii).
function cornerRadii(box, unit, style) {
  if (box.shape === "rect") return [0, 0, 0, 0];
  if (box.corners) return box.corners.map((r) => r * unit);
  return [unit * style.radius, unit * style.radius, unit * style.radius, unit * style.radius];
}

// The element's shape, inset pixels smaller all round (key_overlay._shape_mask):
// its outline is the shape in the outline colour, then this in its own.
function shapePath(ctx, x0, y0, x1, y1, box, radii, inset = 0) {
  const i = inset;
  const w = x1 - x0;
  const h = y1 - y0;
  ctx.beginPath();
  if (w - 2 * i <= 0 || h - 2 * i <= 0) return;
  if (box.shape === "circle") {
    ctx.ellipse((x0 + x1) / 2, (y0 + y1) / 2, w / 2 - i, h / 2 - i, 0, 0, Math.PI * 2);
  } else if (box.shape === "gamepad" && box.parts) {
    for (const [kind, ...n] of box.parts) {
      if (kind === "rrect") {
        const [a, b, c, d, r] = n;
        const pw = (c - a) * w - 2 * i;
        const ph = (d - b) * h - 2 * i;
        if (pw > 0 && ph > 0) ctx.roundRect(x0 + a * w + i, y0 + b * h + i, pw, ph, Math.max(0, Math.min(r * h - i, pw / 2, ph / 2)));
      } else {
        const [cx, cy, rx, ry] = n;
        if (rx * w - i > 0 && ry * h - i > 0) {
          ctx.moveTo(x0 + cx * w + rx * w - i, y0 + cy * h);
          ctx.ellipse(x0 + cx * w, y0 + cy * h, rx * w - i, ry * h - i, 0, 0, Math.PI * 2);
        }
      }
    }
  } else {
    const sw = w - 2 * i;
    const sh = h - 2 * i;
    ctx.roundRect(x0 + i, y0 + i, sw, sh, radii.map((r) => Math.max(0, Math.min(r - i, sw / 2, sh / 2))));
  }
}

function outlinePx(style, unit) {
  const width = style.outline_width || 0;
  return width > 0 ? Math.max(1, Math.round(unit * width)) : 0;
}

// A controller's face-button mark (key_overlay.symbol_points), as lines.
function drawSymbol(ctx, symbol, x0, y0, x1, y1) {
  const w = x1 - x0;
  const h = y1 - y0;
  const cx = x0 + w / 2;
  const cy = y0 + h / 2;
  let r = Math.min(w, h) * 0.26;
  ctx.save();
  ctx.strokeStyle = ctx.fillStyle;
  ctx.lineWidth = Math.max(1, Math.round(Math.min(w, h) * 0.09));
  ctx.lineJoin = "round";
  ctx.beginPath();
  if (symbol === "triangle") {
    ctx.moveTo(cx - r, cy + r * 0.75);
    ctx.lineTo(cx + r, cy + r * 0.75);
    ctx.lineTo(cx, cy - r * 0.95);
    ctx.closePath();
  } else if (symbol === "square") {
    r *= 0.85;
    ctx.rect(cx - r, cy - r, 2 * r, 2 * r);
  } else if (symbol === "cross") {
    r *= 0.85;
    ctx.moveTo(cx - r, cy - r);
    ctx.lineTo(cx + r, cy + r);
    ctx.moveTo(cx + r, cy - r);
    ctx.lineTo(cx - r, cy + r);
  } else {
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
  }
  ctx.stroke();
  ctx.restore();
}

function drawArrow(ctx, direction, x0, y0, x1, y1) {
  const cx = (x0 + x1) / 2;
  const cy = (y0 + y1) / 2;
  const r = Math.min(x1 - x0, y1 - y0) * 0.26;
  const points = {
    up: [[cx - r, cy + r * 0.6], [cx + r, cy + r * 0.6], [cx, cy - r * 0.9]],
    down: [[cx - r, cy - r * 0.6], [cx + r, cy - r * 0.6], [cx, cy + r * 0.9]],
    left: [[cx + r * 0.6, cy - r], [cx + r * 0.6, cy + r], [cx - r * 0.9, cy]],
    right: [[cx - r * 0.6, cy - r], [cx - r * 0.6, cy + r], [cx + r * 0.9, cy]],
  }[direction];
  ctx.beginPath();
  ctx.moveTo(...points[0]);
  ctx.lineTo(...points[1]);
  ctx.lineTo(...points[2]);
  ctx.closePath();
  ctx.fill();
}

// image, in the pressed colour where it isn't see-through (key_overlay._tint).
function tinted(image, w, h, colour) {
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(w));
  canvas.height = Math.max(1, Math.round(h));
  const ctx = canvas.getContext("2d");
  ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
  ctx.globalCompositeOperation = "source-in";
  ctx.fillStyle = colour;
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  return canvas;
}

function fillRegion(direction, value, x0, y0, x1, y1) {
  const w = x1 - x0;
  const h = y1 - y0;
  if (direction === "up") return [x0, y1 - h * value, w, h * value];
  if (direction === "down") return [x0, y0, w, h * value];
  if (direction === "left") return [x1 - w * value, y0, w * value, h];
  return [x0, y0, w * value, h];
}

// One element (key_overlay.draw_element).
function drawElement(ctx, overlay, box, state, unit, x0, y0, x1, y1) {
  const style = overlay.layout.style;
  const colours = {};
  for (const key of ["key", "pressed", "text"]) colours[key] = (box.colors && box.colors[key]) || style[key];
  const radii = cornerRadii(box, unit, style);
  const value = boxLit(box, state);
  const image = overlayPicture(overlay, box.image);
  const pressedImage = overlayPicture(overlay, box.pressed_image);
  const w = x1 - x0;
  const h = y1 - y0;
  const line = !image && box.kind !== "label" ? outlinePx(style, unit) : 0;
  const paint = (picture, alpha) => {
    ctx.globalAlpha = alpha;
    ctx.drawImage(picture, x0, y0, w, h);
    ctx.globalAlpha = 1;
  };
  const shape = (colour) => {
    ctx.fillStyle = colour;
    shapePath(ctx, x0, y0, x1, y1, box, radii, line);
    ctx.fill();
  };
  if (line) {
    ctx.fillStyle = style.outline || style.text;
    shapePath(ctx, x0, y0, x1, y1, box, radii);
    ctx.fill();
  }
  if (box.kind === "label") {
    if (image) paint(image, 1);
  } else if (box.kind === "panel") {
    if (image) paint(image, 1);
    else shape(colours.key);
  } else if (box.kind === "button" || box.kind === "stick") {
    if (image) {
      paint(image, 1);
      if (value > 0) {
        if (pressedImage) paint(pressedImage, value);
        else paint(tinted(image, w, h, colours.pressed), TINT * value);
      }
    } else {
      shape(mixColour(colours.key, colours.pressed, value));
      if (value > 0 && pressedImage) paint(pressedImage, value);
    }
  } else if (box.kind === "bar") {
    if (image) paint(image, 1);
    else shape(colours.key);
    if (value > 0) {
      ctx.save();
      ctx.beginPath();
      ctx.rect(...fillRegion(box.direction, value, x0, y0, x1, y1));
      ctx.clip();
      if (pressedImage) paint(pressedImage, 1);
      else if (image) paint(tinted(image, w, h, colours.pressed), 1);
      else shape(colours.pressed);
      ctx.restore();
    }
  }
  ctx.fillStyle = colours.text;
  if (box.kind === "stick") {
    const [x, y] = stickPosition(box, state);
    const cx = x0 + w / 2 + x * (w / 2) * STICK_REACH;
    const cy = y0 + h / 2 - y * (h / 2) * STICK_REACH;
    const dot = Math.max(1, w * KNOB);
    const knob = overlayPicture(overlay, box.knob_image);
    if (knob) {
      ctx.drawImage(knob, cx - dot, cy - dot, 2 * dot, 2 * dot);
    } else {
      ctx.beginPath();
      ctx.arc(cx, cy, dot, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  if (box.arrow) {
    drawArrow(ctx, box.arrow, x0, y0, x1, y1);
  } else if (box.symbol) {
    drawSymbol(ctx, box.symbol, x0, y0, x1, y1);
  } else if (box.label) {
    let fit = Math.max(6, Math.round(unit * (box.font_size || LABEL_SIZE)));
    ctx.font = `${fit}px sans-serif`;
    while (fit > 6 && ctx.measureText(box.label).width > w * 0.86) ctx.font = `${--fit}px sans-serif`;
    ctx.fillText(box.label, x0 + w / 2, y0 + h / 2);
  }
}

// The whole overlay at full opacity on its own canvas, then onto ctx at the
// opacity - as key_overlay.draw fades the finished picture.
function drawOverlay(ctx, overlay, state, settings, unit, originX, originY) {
  const layout = overlay.layout;
  const style = layout.style;
  const pad = unit * style.padding;
  const width = Math.max(1, Math.round(layout.width * unit + 2 * pad));
  const height = Math.max(1, Math.round(layout.height * unit + 2 * pad));
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const off = canvas.getContext("2d");
  if (style.background_opacity > 0) {
    off.globalAlpha = style.background_opacity;
    off.fillStyle = style.background;
    shapePath(off, 0, 0, width, height, { shape: "rounded" }, [unit * 0.25, unit * 0.25, unit * 0.25, unit * 0.25]);
    off.fill();
    off.globalAlpha = 1;
  }
  off.textAlign = "center";
  off.textBaseline = "middle";
  for (const box of layout.boxes) {
    const x0 = Math.round(pad + box.x * unit);
    const y0 = Math.round(pad + box.y * unit);
    drawElement(off, overlay, box, state, unit, x0, y0, Math.max(x0 + 1, Math.round(pad + (box.x + box.w) * unit)),
      Math.max(y0 + 1, Math.round(pad + (box.y + box.h) * unit)));
  }
  ctx.globalAlpha = settings.opacity;
  ctx.drawImage(canvas, originX, originY);
  ctx.globalAlpha = 1;
}

// Called every frame (editor.js frame()): the overlay at timeline time t.
function drawInputs(t) {
  const overlay = ed.info && ed.inputs && overlayShown() && !outsideClip(t) ? currentOverlay() : null;
  const shown = !!overlay;
  inputsCanvas.hidden = !shown;
  if (!shown) return;
  const rect = inputsCanvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  // Not laid out yet (or no room): at the clip's own size until it is.
  const width = rect.width ? Math.round(rect.width * ratio) : ed.info.width;
  const height = rect.height ? Math.round(rect.height * ratio) : ed.info.height;
  if (inputsCanvas.width !== width || inputsCanvas.height !== height) {
    inputsCanvas.width = width;
    inputsCanvas.height = height;
  }
  const ctx = inputsCanvas.getContext("2d");
  ctx.clearRect(0, 0, width, height);
  const scale = width / ed.info.width; // canvas pixels per frame pixel
  const frameBox = exportFrame();
  const settings = overlaySettings();
  const place = overlayPlacement(settings, frameBox.w, frameBox.h, overlayChoice(), overlay.layout);
  drawOverlay(ctx, overlay, inputsState(t - ed.clip_start), settings, place.unit * scale,
    (frameBox.x + place.left) * scale, (frameBox.y + place.top) * scale);
  if (ed.inputsPanel && !ed.cropping) {
    drawHandles(ctx, (frameBox.x + place.left) * scale, (frameBox.y + place.top) * scale,
      place.width * scale, place.height * scale, ratio);
  }
}

// With Edit open: the overlay's outline and a grab handle on each corner (preview only).
const HANDLE_PX = 9; // a handle's size, in CSS pixels
function drawHandles(ctx, left, top, width, height, ratio) {
  ctx.save();
  ctx.lineWidth = ratio;
  ctx.setLineDash([4 * ratio, 3 * ratio]);
  ctx.strokeStyle = "rgba(255, 255, 255, 0.7)";
  ctx.strokeRect(left + 0.5 * ratio, top + 0.5 * ratio, width - ratio, height - ratio);
  ctx.setLineDash([]);
  const size = HANDLE_PX * ratio;
  for (const [x, y] of [[left, top], [left + width, top], [left, top + height], [left + width, top + height]]) {
    ctx.fillStyle = "#fff";
    ctx.strokeStyle = "rgba(0, 0, 0, 0.8)";
    ctx.fillRect(x - size / 2, y - size / 2, size, size);
    ctx.strokeRect(x - size / 2, y - size / 2, size, size);
  }
  ctx.restore();
}

// ---------------------------------------------------------------------------
// The track
// ---------------------------------------------------------------------------

const INPUT_LINES_MAX = 16;
const AXIS_ON = 0.3; // a stick or trigger past this shows as pressed on the track

// [{id, label, spans: [[start, end] timeline seconds]}] - what the track draws.
function inputLines() {
  const data = ed.inputs;
  const toTimeline = (rel) => clamp(ed.clip_start + data.offset + rel, ed.clip_start, clipEnd());
  const lines = [];
  const add = (id, spans) => {
    const placed = spans.map(([s, e]) => [toTimeline(s), e === 0 ? clipEnd() : toTimeline(e)]).filter(([s, e]) => e > s);
    if (placed.length) lines.push({ id, label: id, spans: placed });
  };
  for (const [id, spans] of Object.entries(data.keys)) add(id, spans);
  for (const [id, spans] of Object.entries(data.buttons)) add(id, spans);
  for (const [id, samples] of Object.entries(data.axes)) {
    const spans = [];
    let start = null;
    for (const [t, v] of samples) {
      if (Math.abs(v) >= AXIS_ON && start === null) start = t;
      else if (Math.abs(v) < AXIS_ON && start !== null) {
        spans.push([start, t]);
        start = null;
      }
    }
    if (start !== null) spans.push([start, 0]);
    add(id, spans);
  }
  return lines.slice(0, INPUT_LINES_MAX);
}

// The overlay's On/Off and Edit, in the bar above the tracks - only for a clip with inputs.
function renderInputsTools() {
  $("inputs-tools").hidden = !ed.inputs;
  const shown = overlayShown();
  const toggle = $("inputs-toggle");
  toggle.textContent = shown ? "On" : "Off";
  toggle.setAttribute("aria-pressed", String(shown));
  toggle.title = shown ? "Turn the input overlay off (it isn't exported)" : "Show the keys pressed over the video, and export them";
  $("inputs-button").classList.toggle("open", !!ed.inputsPanel);
}

$("inputs-toggle").addEventListener("click", () => change(() => setOverlay({ shown: !overlayShown() })));
$("inputs-button").addEventListener("click", () => {
  ed.inputsPanel = !ed.inputsPanel;
  if (ed.inputsPanel) {
    ed.selection = null;
    ed.region = null;
    ed.fx = null;
    ed.item = null;
    ed.showAssets = false;
  }
  renderTimeline();
  renderPanel();
});

// [] without inputs or while the overlay's off, else [the row] - renderTimeline() puts it above the clip's video.
function inputsRows() {
  if (!ed.info || !overlayShown()) return [];
  const row = el("div", "row inputs-row");
  const head = el("div", "row-head");
  const title = el("div", "title-line");
  title.append(el("strong", null, "Inputs Overlay"));
  head.append(title);
  const lane = el("div", "lane inputs-lane");
  lane.title = "The keys and buttons recorded with this clip (Settings > Input Overlay) - drag to select, as on the video";
  const lines = inputLines();
  lines.forEach((line, number) => {
    for (const [start, end] of line.spans) {
      const bar = el("div", "input-press");
      placeSpan(bar, start, end);
      bar.style.top = `${(number / lines.length) * 100}%`;
      bar.style.height = `max(2px, calc(${100 / lines.length}% - 1px))`;
      bar.title = line.label;
      lane.append(bar);
    }
  });
  addRemoved(lane, false);
  // The clip video's selection, shown and made here too: the inputs follow the video.
  addSelection(lane, null);
  lane.append(el("div", "playhead"));
  lane.addEventListener("pointerdown", (e) => laneDown(e, null));
  row.append(head, lane);
  return [row];
}

// ---------------------------------------------------------------------------
// The panel (Edit in the bar above the tracks)
// ---------------------------------------------------------------------------

const OVERLAY_CORNERS = [["top-left", "Top left"], ["top-right", "Top right"], ["bottom-left", "Bottom left"],
  ["bottom-right", "Bottom right"]];

// A corner's spot: the centre of the overlay put in that corner, in the frame's fractions - or null.
function cornerSpot(corner) {
  const overlay = currentOverlay();
  if (!overlay || !ed.info) return null;
  const frameBox = exportFrame();
  const place = overlayPlacement({ ...overlaySettings(), position: corner, x: null, y: null }, frameBox.w, frameBox.h,
    null, overlay.layout);
  return { x: Math.round(((place.left + place.width / 2) / frameBox.w) * 1000) / 1000,
    y: Math.round(((place.top + place.height / 2) / frameBox.h) * 1000) / 1000 };
}

// The corner a spot is in (picked, or dragged back to exactly there) - or null.
function spotCorner(x, y) {
  for (const [corner] of OVERLAY_CORNERS) {
    const spot = cornerSpot(corner);
    if (spot && Math.abs(spot.x - x) < 0.0015 && Math.abs(spot.y - y) < 0.0015) return corner;
  }
  return null;
}

// "X:960 Y:540": a spot's centre in the exported video's pixels.
function spotXY(x, y) {
  const frameBox = ed.info ? exportFrame() : { w: 0, h: 0 };
  return `X:${Math.round(x * frameBox.w)} Y:${Math.round(y * frameBox.h)}`;
}

// The overlay's centre where it's drawn now, in the frame's fractions - or null.
function currentSpot() {
  const overlay = currentOverlay();
  if (!overlay || !ed.info) return null;
  const frameBox = exportFrame();
  const place = overlayPlacement(overlaySettings(), frameBox.w, frameBox.h, overlayChoice(), overlay.layout);
  return { x: (place.left + place.width / 2) / frameBox.w, y: (place.top + place.height / 2) / frameBox.h };
}

// A typed X, Y (the centre, in the exported video's pixels) as a spot - the
// overlay kept inside the frame, as a drag keeps it.
function typedSpot(px, py) {
  const overlay = currentOverlay();
  const frameBox = exportFrame();
  if (!overlay || !frameBox.w || !frameBox.h) return null;
  const place = overlayPlacement(overlaySettings(), frameBox.w, frameBox.h, overlayChoice(), overlay.layout);
  const halfW = Math.min(0.5, place.width / 2 / frameBox.w);
  const halfH = Math.min(0.5, place.height / 2 / frameBox.h);
  return { x: Math.round(clamp(px / frameBox.w, halfW, 1 - halfW) * 1000) / 1000,
    y: Math.round(clamp(py / frameBox.h, halfH, 1 - halfH) * 1000) / 1000 };
}

// The Preset list's last entry: opens Settings > Input Overlay's editor.
const EDIT_OVERLAYS = "edit-in-settings";

function renderInputsPanel(panel) {
  const choice = overlayChoice();
  const settings = overlaySettings();
  panel.append(el("strong", null, "Input overlay"));
  const which = el("select", "overlay-which");
  which.title = "Which overlay is drawn on this clip (Settings > Input Overlay makes them)";
  const savedName = (ed.inputs.overlays.find((o) => o.id === ed.inputs.settings.overlay) || { name: "?" }).name;
  which.append(new Option(`As in Settings (${savedName})`, ""));
  for (const overlay of ed.inputs.overlays) which.append(new Option(overlay.name, overlay.id));
  const line = new Option("──────────", "-");
  line.disabled = true;
  which.append(line, new Option("Edit In Settings", EDIT_OVERLAYS));
  which.value = choice.overlay || "";
  which.addEventListener("change", () => {
    if (which.value === EDIT_OVERLAYS) {
      which.value = choice.overlay || "";  // only opens Settings: the overlay stays as it was
      openOverlayEditor();
      return;
    }
    change(() => setOverlay({ overlay: which.value || null }));
  });
  panel.append(el("span", "muted", "Preset"), which);
  const where = el("select", "overlay-where");
  where.title = "Where the overlay goes - or drag it on the video";
  const saved = ed.inputs.settings;
  const savedWhere = saved.x != null && saved.y != null
    ? (OVERLAY_CORNERS.find(([v]) => v === spotCorner(saved.x, saved.y)) || [null, spotXY(saved.x, saved.y)])[1]
    : OVERLAY_CORNERS.find(([v]) => v === saved.position)[1];
  where.append(new Option(`As in Settings (${savedWhere})`, ""));
  for (const [value, label] of OVERLAY_CORNERS) where.append(new Option(label, value));
  where.append(new Option("Custom", "moved"));
  const corner = choice.x == null || ed.overlayCustom ? null : spotCorner(choice.x, choice.y);
  where.value = choice.x == null ? "" : corner || "moved";
  where.addEventListener("change", () => change(() => {
    if (where.value === "moved") {
      // Custom: from where it is now - then typed, or dragged, somewhere else.
      // It stays Custom (with X and Y showing) even while that's a corner's spot.
      ed.overlayCustom = true;
      const spot = currentSpot();
      if (spot) setOverlay({ x: Math.round(spot.x * 1000) / 1000, y: Math.round(spot.y * 1000) / 1000 });
      return;
    }
    ed.overlayCustom = false;
    const spot = where.value ? cornerSpot(where.value) : null;
    if (where.value && !spot) return;
    setOverlay(spot || { x: null, y: null });
  }));
  panel.append(el("span", "muted", "Position"), where);
  // Custom's X and Y: the centre, in the exported video's pixels - typed, or followed while dragged.
  const coords = el("span", "overlay-coords");
  coords.hidden = where.value !== "moved";
  const frameBox = ed.info ? exportFrame() : { w: 0, h: 0 };
  for (const [axis, size] of [["x", frameBox.w], ["y", frameBox.h]]) {
    const input = el("input", `overlay-${axis}`);
    input.type = "number";
    input.min = 0;
    input.max = size;
    input.step = 1;
    input.title = `The overlay's centre, ${axis === "x" ? "across" : "down"} the video, in pixels - type it, or drag left or right (Shift: 10 at a time)`;
    if (choice.x != null) input.value = Math.round(choice[axis] * size);
    const typed = () => {
      const x = Number(coords.querySelector("input.overlay-x").value);
      const y = Number(coords.querySelector("input.overlay-y").value);
      if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
      return typedSpot(x, y);
    };
    input.addEventListener("change", () => change(() => {
      const spot = typed();
      if (spot) setOverlay(spot);
    }));
    dragNumber(input, () => {
      const spot = typed();
      if (!spot) return;
      setOverlay(spot);
      showDraggedSpot(spot); // where it was kept inside the frame
      drawInputs(position());
    });
    coords.append(el("span", "muted", axis.toUpperCase()), input);
  }
  panel.append(coords);

  const slider = (label, min, max, step, value, key, format) => {
    const input = el("input", `overlay-${key}`);
    input.type = "range";
    input.min = min;
    input.max = max;
    input.step = step;
    input.value = value;
    const shown = el("span", `mono overlay-${key}-shown`, format(value));
    input.addEventListener("input", () => {
      beginEdit();
      setOverlay({ [key]: Number(input.value) });
      shown.textContent = format(Number(input.value));
    });
    input.addEventListener("change", endEdit);
    panel.append(el("span", "muted", label), input, shown);
  };
  slider("Size", 0.25, 4, 0.05, settings.scale, "scale", (v) => `${Math.round(v * 100)}%`);
  slider("Opacity", 0.1, 1, 0.05, settings.opacity, "opacity", (v) => `${Math.round(v * 100)}%`);
  panel.append(closeButton());
}

// A number box dragged left or right: its value down or up by a pixel per
// pixel moved (Shift: ten), as one undo step. A click without a drag types.
function dragNumber(input, onValue) {
  input.classList.add("drag-number");
  input.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    const startX = e.clientX;
    const start = Number(input.value) || 0;
    let dragging = false;
    trackPointer(e, (ev) => {
      const moved = ev.clientX - startX;
      if (!dragging) {
        if (Math.abs(moved) < DRAG_THRESHOLD_PX) return;
        dragging = true;
        input.blur();
        window.getSelection()?.removeAllRanges();
        beginEdit();
      }
      const step = ev.shiftKey ? 10 : 1;
      const value = clamp(Math.round(start + moved * step), Number(input.min), Number(input.max));
      if (String(value) === input.value) return;
      input.value = value;
      onValue(value);
    }, () => {
      if (dragging) endEdit();
    });
  });
}

// While it's dragged: Position shows Custom, and where it is.
function showDraggedSpot(spot) {
  const where = $("panel").querySelector("select.overlay-where");
  const coords = $("panel").querySelector(".overlay-coords");
  if (!where || !coords) return;
  where.value = "moved";
  coords.hidden = false;
  const frameBox = exportFrame();
  coords.querySelector("input.overlay-x").value = Math.round(spot.x * frameBox.w);
  coords.querySelector("input.overlay-y").value = Math.round(spot.y * frameBox.h);
}

// Edit In Settings: Settings on its Input Overlay page. Once this window is
// back in front, the overlays and Settings' look are fetched again, so what
// was saved there shows here.
function openOverlayEditor() {
  api("api/settings", { tab: "overlay" }).then(() => {
    setStatus("Settings > Input Overlay is open - Save there, and the overlay here follows.");
    window.addEventListener("focus", refreshOverlays, { once: true });
  }).catch((err) => setStatus(err.message, true));
}

function refreshOverlays() {
  if (!ed.inputs) return Promise.resolve();
  const inputs = ed.inputs;
  return api("api/input-overlays").then((data) => {
    if (ed.inputs !== inputs) return;
    inputs.overlays = data.overlays;
    inputs.settings = { ...inputs.settings, ...data.settings };
    inputs.overlay = null;
    overlayData = {};
    overlayDataOf = inputs;
    renderPanel();
    if (overlayShown()) drawInputs(position());
  }).catch(() => {});
}

// ---------------------------------------------------------------------------
// Dragging it on the video (with Edit open)
// ---------------------------------------------------------------------------

// The overlay's box under a pointer, in the video's pixels - or null. On a
// corner's handle, handle is that corner: [-1 left / 1 right, -1 top / 1 bottom].
function overlayBoxAt(clientX, clientY) {
  if (!ed.inputsPanel || !ed.info || !ed.inputs || !overlayShown() || ed.cropping) return null;
  const overlay = currentOverlay();
  if (!overlay) return null;
  const rect = $("stage").getBoundingClientRect();
  if (!rect.width || !rect.height) return null;
  const perX = ed.info.width / rect.width;
  const perY = ed.info.height / rect.height;
  const x = (clientX - rect.left) * perX;
  const y = (clientY - rect.top) * perY;
  const frameBox = exportFrame();
  const place = overlayPlacement(overlaySettings(), frameBox.w, frameBox.h, overlayChoice(), overlay.layout);
  const left = frameBox.x + place.left;
  const top = frameBox.y + place.top;
  const reachX = (HANDLE_PX / 2 + 3) * perX;
  const reachY = (HANDLE_PX / 2 + 3) * perY;
  for (const sx of [-1, 1]) {
    for (const sy of [-1, 1]) {
      const cx = sx < 0 ? left : left + place.width;
      const cy = sy < 0 ? top : top + place.height;
      if (Math.abs(x - cx) <= reachX && Math.abs(y - cy) <= reachY) return { place, frameBox, perX, perY, handle: [sx, sy] };
    }
  }
  if (x < left || x > left + place.width || y < top || y > top + place.height) return null;
  return { place, frameBox, perX, perY, handle: null };
}

// Its size and centre with a corner's handle dragged: the opposite corner
// stays put, and it's kept inside the frame.
function resizedOverlay(found, start, ev) {
  const { place, frameBox, perX, perY, handle: [sx, sy] } = found;
  const anchorX = sx < 0 ? place.left + place.width : place.left;
  const anchorY = sy < 0 ? place.top + place.height : place.top;
  const grabX = (sx < 0 ? place.left : place.left + place.width) + (ev.clientX - start.cx) * perX;
  const grabY = (sy < 0 ? place.top : place.top + place.height) + (ev.clientY - start.cy) * perY;
  const ratio = Math.max(sx * (grabX - anchorX) / place.width, sy * (grabY - anchorY) / place.height);
  const scale = Math.round(clamp(start.scale * ratio, 0.25, 4) * 100) / 100;
  const sized = overlayPlacement({ ...overlaySettings(), scale, x: null, y: null }, frameBox.w, frameBox.h, null,
    currentOverlay().layout);
  const halfW = Math.min(0.5, sized.width / 2 / frameBox.w);
  const halfH = Math.min(0.5, sized.height / 2 / frameBox.h);
  const x = (anchorX + (sx * sized.width) / 2) / frameBox.w;
  const y = (anchorY + (sy * sized.height) / 2) / frameBox.h;
  return { scale, x: Math.round(clamp(x, halfW, 1 - halfW) * 1000) / 1000,
    y: Math.round(clamp(y, halfH, 1 - halfH) * 1000) / 1000 };
}

// While it's resized: the panel's Size follows.
function showDraggedScale(scale) {
  const slider = $("panel").querySelector("input.overlay-scale");
  const shown = $("panel").querySelector(".overlay-scale-shown");
  if (slider) slider.value = scale;
  if (shown) shown.textContent = `${Math.round(scale * 100)}%`;
}

// Its centre at where it's dragged, in the frame's fractions - kept inside the frame.
function draggedSpot(found, start, ev) {
  const { place, frameBox, perX, perY } = found;
  const halfW = Math.min(0.5, place.width / 2 / frameBox.w);
  const halfH = Math.min(0.5, place.height / 2 / frameBox.h);
  const x = start.x + ((ev.clientX - start.cx) * perX) / frameBox.w;
  const y = start.y + ((ev.clientY - start.cy) * perY) / frameBox.h;
  return { x: Math.round(clamp(x, halfW, 1 - halfW) * 1000) / 1000,
    y: Math.round(clamp(y, halfH, 1 - halfH) * 1000) / 1000 };
}

// Before the pictures, the crop and the video: with Edit open, a press on the overlay moves it.
$("player-wrap").addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  const found = overlayBoxAt(e.clientX, e.clientY);
  if (!found) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  const { place, frameBox, handle } = found;
  const start = { cx: e.clientX, cy: e.clientY, x: (place.left + place.width / 2) / frameBox.w,
    y: (place.top + place.height / 2) / frameBox.h, scale: overlaySettings().scale };
  beginEdit();
  if (handle) document.body.classList.add(handle[0] === handle[1] ? "resizing-nwse" : "resizing-nesw");
  trackPointer(e, (ev) => {
    if (handle) {
      const sized = resizedOverlay(found, start, ev);
      setOverlay(sized);
      showDraggedSpot(sized);
      showDraggedScale(sized.scale);
    } else {
      const spot = draggedSpot(found, start, ev);
      setOverlay(spot);
      showDraggedSpot(spot);
    }
    drawInputs(position());
  }, () => {
    document.body.classList.remove("resizing-nwse", "resizing-nesw");
    endEdit();
    renderPanel();
  });
}, true);

$("player-wrap").addEventListener("pointermove", (e) => {
  if (document.body.classList.contains("dragging")) return;
  const found = overlayBoxAt(e.clientX, e.clientY);
  const handle = found && found.handle;
  const wrap = $("player-wrap");
  wrap.classList.toggle("over-input-overlay", !!found && !handle);
  wrap.classList.toggle("over-input-handle-nwse", !!handle && handle[0] === handle[1]);
  wrap.classList.toggle("over-input-handle-nesw", !!handle && handle[0] !== handle[1]);
});
