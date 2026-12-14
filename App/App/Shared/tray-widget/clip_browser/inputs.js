"use strict";

// The input overlay in the editor: the keys, mouse buttons and controller
// recorded with the clip ("-inputs.json", tray-widget/input_capture.py), as
// a track above the clip's video - one thin line per input, the Overlay
// toggle at its right end - and drawn over the preview where the export puts
// it. key_overlay.py draws the export's frames from the same layout and
// numbers (api/project's "inputs"), so the two match.
//
// The edit's choice is ed.inputs_overlay: null until it makes one (Settings
// > Input Overlay's "show automatically" decides), else {shown, x, y,
// scale, opacity} - x/y the overlay's centre in frame fractions, or null
// for Settings' corner; scale/opacity null for Settings'.

const inputsCanvas = $("inputs-overlay");

function overlayShown() {
  if (!ed.inputs) return false;
  return ed.inputs_overlay ? ed.inputs_overlay.shown : !!ed.inputs.settings.auto_show;
}

function overlayChoice() {
  return ed.inputs_overlay || { shown: overlayShown(), x: null, y: null, scale: null, opacity: null };
}

function overlaySettings() {
  const settings = ed.inputs.settings;
  const chosen = ed.inputs_overlay || {};
  return { ...settings, scale: chosen.scale || settings.scale, opacity: chosen.opacity || settings.opacity };
}

function setOverlay(changes) {
  ed.inputs_overlay = { ...overlayChoice(), ...changes };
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
  switch (box.kind) {
    case "key": return state.keys.has(box.id) ? 1 : 0;
    case "button": return state.buttons.has(box.id) ? 1 : 0;
    case "trigger": return clamp(state.axes[box.id] || 0, 0, 1);
    case "stick": return state.buttons.has(box.click) ? 1 : 0;
    case "bar": return Math.max(0, ...box.inputs.map((name) => inputValue(name, state)));
    default: return 0;
  }
}

// ---------------------------------------------------------------------------
// Where it goes (key_overlay.placement), in the exported frame's pixels
// ---------------------------------------------------------------------------

function exportFrame() {
  return ed.crop ? { x: ed.crop.x, y: ed.crop.y, w: ed.crop.w, h: ed.crop.h }
    : { x: 0, y: 0, w: ed.info.width, h: ed.info.height };
}

function overlayPlacement(settings, frameW, frameH, place) {
  const layout = ed.inputs.layout;
  const unit = Math.max(4, Math.round(frameH * ed.inputs.unit_of_height * settings.scale));
  const pad = unit * 0.3;
  const width = layout.width * unit + 2 * pad;
  const height = layout.height * unit + 2 * pad;
  let left;
  let top;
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

function rgba(hex, alpha) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
}

function mixColour(a, b, amount) {
  const pa = parseInt(a.slice(1), 16);
  const pb = parseInt(b.slice(1), 16);
  const part = (shift) => Math.round(((pa >> shift) & 255) + (((pb >> shift) & 255) - ((pa >> shift) & 255)) * amount);
  return `#${[16, 8, 0].map((s) => part(s).toString(16).padStart(2, "0")).join("")}`;
}

function roundRect(ctx, x0, y0, x1, y1, radius) {
  const r = Math.max(0, Math.min(radius, (x1 - x0) / 2, (y1 - y0) / 2));
  ctx.beginPath();
  ctx.roundRect(x0, y0, x1 - x0, y1 - y0, r);
  ctx.fill();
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

function drawOverlay(ctx, state, settings, unit, originX, originY) {
  const layout = ed.inputs.layout;
  const style = settings.style;
  const alpha = settings.opacity;
  const pad = unit * 0.3;
  ctx.fillStyle = rgba(style.background, alpha * 0.55);
  roundRect(ctx, originX, originY, originX + layout.width * unit + 2 * pad, originY + layout.height * unit + 2 * pad,
    unit * 0.25);
  const size = Math.max(6, Math.round(unit * 0.38));
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (const box of layout.boxes) {
    const x0 = originX + pad + box.x * unit;
    const y0 = originY + pad + box.y * unit;
    const x1 = x0 + box.w * unit;
    const y1 = y0 + box.h * unit;
    const value = boxLit(box, state);
    const radius = unit * 0.15;
    if (box.kind === "stick") {
      ctx.fillStyle = rgba(value ? style.pressed : style.key, alpha);
      ctx.beginPath();
      ctx.ellipse((x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2, 0, 0, Math.PI * 2);
      ctx.fill();
      const reach = ((x1 - x0) / 2) * 0.62;
      const dot = (x1 - x0) * 0.17;
      ctx.fillStyle = rgba(style.text, alpha);
      ctx.beginPath();
      ctx.arc((x0 + x1) / 2 + (state.axes[box.axes[0]] || 0) * reach,
        (y0 + y1) / 2 - (state.axes[box.axes[1]] || 0) * reach, dot, 0, Math.PI * 2);
      ctx.fill();
      continue;
    }
    if (box.kind === "trigger" || box.kind === "bar") {
      ctx.fillStyle = rgba(style.key, alpha);
      roundRect(ctx, x0, y0, x1, y1, radius);
      if (value > 0) {
        ctx.fillStyle = rgba(style.pressed, alpha);
        const direction = box.direction || "up";
        if (direction === "up") roundRect(ctx, x0, y1 - (y1 - y0) * value, x1, y1, radius);
        else if (direction === "down") roundRect(ctx, x0, y0, x1, y0 + (y1 - y0) * value, radius);
        else if (direction === "left") roundRect(ctx, x1 - (x1 - x0) * value, y0, x1, y1, radius);
        else roundRect(ctx, x0, y0, x0 + (x1 - x0) * value, y1, radius);
      }
    } else {
      ctx.fillStyle = rgba(mixColour(style.key, style.pressed, value), alpha);
      roundRect(ctx, x0, y0, x1, y1, radius);
    }
    ctx.fillStyle = rgba(style.text, alpha);
    if (box.arrow) {
      drawArrow(ctx, box.arrow, x0, y0, x1, y1);
    } else if (box.label) {
      let fit = size;
      ctx.font = `${fit}px sans-serif`;
      while (fit > 6 && ctx.measureText(box.label).width > (x1 - x0) * 0.86) ctx.font = `${--fit}px sans-serif`;
      ctx.fillText(box.label, (x0 + x1) / 2, (y0 + y1) / 2);
    }
  }
}

// Called every frame (editor.js frame()): the overlay at timeline time t.
function drawInputs(t) {
  const shown = !!(ed.info && ed.inputs && overlayShown() && !outsideClip(t));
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
  const place = overlayPlacement(settings, frameBox.w, frameBox.h, overlayChoice());
  drawOverlay(ctx, inputsState(t - ed.clip_start), settings, place.unit * scale,
    (frameBox.x + place.left) * scale, (frameBox.y + place.top) * scale);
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
  const labels = Object.fromEntries(data.layout.boxes.map((b) => [b.id, b.label || b.id]));
  const lines = [];
  const add = (id, spans) => {
    const placed = spans.map(([s, e]) => [toTimeline(s), e === 0 ? clipEnd() : toTimeline(e)]).filter(([s, e]) => e > s);
    if (placed.length) lines.push({ id, label: labels[id] || id, spans: placed });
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

// [] without inputs, else [the row] - renderTimeline() puts it above the clip's video.
function inputsRows() {
  if (!ed.info || !ed.inputs) return [];
  const row = el("div", "row inputs-row");
  if (!overlayShown()) row.classList.add("muted-track");
  const head = el("div", "row-head");
  const title = el("div", "title-line");
  title.append(el("strong", null, "Inputs"));
  const options = el("button", "toggle", "Edit");
  options.title = "Where the overlay goes, its size and opacity";
  options.classList.toggle("open", !!ed.inputsPanel);
  options.addEventListener("click", () => {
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
  title.append(options);
  head.append(title);
  const lane = el("div", "lane inputs-lane");
  lane.title = "The keys and buttons recorded with this clip (Settings > Input Overlay)";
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
  lane.append(el("div", "playhead"));
  lane.addEventListener("pointerdown", dragPlayhead);
  const toggle = el("button", "toggle overlay-toggle", "Overlay");
  const shown = overlayShown();
  toggle.setAttribute("aria-pressed", String(shown));
  toggle.title = shown ? "Hide the input overlay (it isn't exported)" : "Show the keys pressed over the video, and export them";
  toggle.addEventListener("pointerdown", (e) => e.stopPropagation());
  toggle.addEventListener("click", () => change(() => setOverlay({ shown: !shown })));
  lane.append(toggle);
  row.append(head, lane);
  return [row];
}

// ---------------------------------------------------------------------------
// The panel (Edit on the track)
// ---------------------------------------------------------------------------

const OVERLAY_CORNERS = [["top-left", "Top left"], ["top-right", "Top right"], ["bottom-left", "Bottom left"],
  ["bottom-right", "Bottom right"]];

function renderInputsPanel(panel) {
  const choice = overlayChoice();
  const settings = overlaySettings();
  panel.append(el("strong", null, "Input overlay"));
  const where = el("select");
  where.title = "Where the overlay goes";
  const saved = ed.inputs.settings.position;
  where.append(new Option(`As in Settings (${OVERLAY_CORNERS.find(([v]) => v === saved)[1].toLowerCase()})`, ""));
  for (const [value, label] of OVERLAY_CORNERS) where.append(new Option(label, value));
  if (choice.x != null) where.append(new Option("Moved", "moved"));
  where.value = choice.x == null ? "" : "moved";
  where.addEventListener("change", () => change(() => {
    if (!where.value) {
      setOverlay({ x: null, y: null });
      return;
    }
    const frameBox = exportFrame();
    const place = overlayPlacement({ ...settings, position: where.value }, frameBox.w, frameBox.h, null);
    setOverlay({ x: Math.round(((place.left + place.width / 2) / frameBox.w) * 1000) / 1000,
      y: Math.round(((place.top + place.height / 2) / frameBox.h) * 1000) / 1000 });
  }));
  panel.append(el("span", "muted", "Position"), where);

  const slider = (label, min, max, step, value, key, format) => {
    const input = el("input");
    input.type = "range";
    input.min = min;
    input.max = max;
    input.step = step;
    input.value = value;
    const shown = el("span", "mono", format(value));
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
  const reset = el("button", null, "Use Settings'");
  reset.title = "Settings > Input Overlay's position, size and opacity";
  reset.addEventListener("click", () => change(() => setOverlay({ x: null, y: null, scale: null, opacity: null })));
  panel.append(reset, closeButton());
}
