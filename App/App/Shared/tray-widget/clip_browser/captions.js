"use strict";

// Captions in the editor (tray-widget/captions.py makes them and draws the
// export's): made on this computer from the clip's audio tracks - one
// caption track per audio track, each in its own colour - and shown over the
// preview where the export puts them. The project keeps them in
// ed.captions: null, or {shown, echoes, style, tracks: [{track, color,
// shown, cues: [{start, end, text}]}]}; cues are on the timeline, like gain
// regions. Tracks are listed top to bottom, as their lines stack.
//
// The preview is drawn at the export's own size with the same font files
// and numbers as captions.py (api/captions' "layout"), then scaled to the
// video, so lines wrap and sit where the export puts them.

const captionsCanvas = $("captions-overlay");
const CAPTION_POLL_MS = 500;
const NEW_CUE_SECONDS = 2;
const CUE_MIN_SECONDS = 0.1;
const CUE_SLIDE_SECONDS = 0.02; // a pixel's worth, sliding a time in the transcript
const CUE_SLIDE_FINE = 0.25; // of that, with Shift
const CAPTION_LANGUAGES = [["auto", "Detect"], ["en", "English"], ["es", "Spanish"], ["fr", "French"],
  ["de", "German"], ["it", "Italian"], ["pt", "Portuguese"], ["nl", "Dutch"], ["pl", "Polish"], ["ru", "Russian"],
  ["uk", "Ukrainian"], ["tr", "Turkish"], ["ar", "Arabic"], ["hi", "Hindi"], ["ja", "Japanese"], ["ko", "Korean"],
  ["zh", "Chinese"], ["sv", "Swedish"], ["fi", "Finnish"], ["no", "Norwegian"], ["da", "Danish"]];
const MIC = 1; // a split clip's Mic (captions.MIC_INDEX)
const ECHO_SIMILARITY = 0.8; // captions.py's
const ECHO_OVERLAP = 0.5;

const caps = {
  info: null, // api/captions: {supported, installed, models, fonts, colors, style, layout, job}
  loading: null,
  fonts: {}, // font id -> "loading" | "ready" | "failed"
  poll: null,
  clip: null, // the clip captions are being made for
  expanded: false,
  regenOpen: false,
  starting: false,
  picked: null, // the tracks ticked in the panel, for this clip
  model: null,
  language: "auto",
  shown: null, // shownCues() for the captions as they are now
  drawn: null, // the key of what the offscreen canvas holds
  canvas: document.createElement("canvas"),
  drag: null,
};

function captionsChanged() {
  caps.shown = null;
  caps.drawn = null;
}

async function loadCaptionsInfo(force = false) {
  if (caps.info && !force) return caps.info;
  if (!caps.loading) {
    caps.loading = api("api/captions").then((info) => {
      caps.info = info;
      caps.model = caps.model || info.default_model;
      loadCaptionFonts();
      return info;
    }).finally(() => { caps.loading = null; });
  }
  return caps.loading;
}

function fontFamily(id) {
  return `ClipEm Caption ${id}`;
}

function captionFont(id) {
  return (caps.info && caps.info.fonts.find((f) => f.id === id)) || null;
}

// The fonts come with whisper (the first captions made download them).
function loadCaptionFonts() {
  if (!caps.info || !caps.info.installed || typeof FontFace === "undefined") return;
  for (const font of caps.info.fonts) {
    if (caps.fonts[font.id] === "ready" || caps.fonts[font.id] === "loading") continue;
    caps.fonts[font.id] = "loading";
    // Any weight asked for gets the file as it is - never a made-up bold (Pillow draws the file as it is).
    const face = new FontFace(fontFamily(font.id), `url(captions-font/${font.id}?v=${Date.now()})`,
      { weight: "100 900" });
    face.load().then((loaded) => {
      document.fonts.add(loaded);
      caps.fonts[font.id] = "ready";
      caps.drawn = null;
    }).catch(() => { caps.fonts[font.id] = "failed"; });
  }
}

function defaultStyle() {
  return caps.info ? { ...caps.info.style, ...prefs.captionStyle }
    : { font: "nunito", size: 1.3, position: "bottom", outline: true, outline_color: "shade", background: false };
}

function ensureCaptions() {
  if (!ed.captions) ed.captions = { shown: true, echoes: false, style: defaultStyle(), tracks: [] };
  return ed.captions;
}

function captionTrack(index) {
  return ed.captions ? ed.captions.tracks.find((t) => t.track === index) : null;
}

function nextColor() {
  const colors = (caps.info && caps.info.colors) || ["#ffffff", "#7cc4ff", "#ffd75e", "#8ef0a4"];
  const used = new Set((ed.captions ? ed.captions.tracks : []).map((t) => t.color));
  return colors.slice(1).find((c) => !used.has(c)) || colors[(ed.captions ? ed.captions.tracks.length : 0) % colors.length];
}

// ---------------------------------------------------------------------------
// What's on screen - as captions.shown_cues() and groups()
// ---------------------------------------------------------------------------

function captionWords(text) {
  return (text.toLowerCase().match(/[\p{L}\p{M}\p{N}_']+/gu) || []).join(" ");
}

// captions.similarity(): 1 - edit distance / the longer one's length.
function similarity(first, second) {
  const a = [...captionWords(first)];
  const b = [...captionWords(second)];
  if (!a.length && !b.length) return 1;
  let previous = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const current = [i];
    for (let j = 1; j <= b.length; j++) {
      current.push(Math.min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a[i - 1] !== b[j - 1] ? 1 : 0)));
    }
    previous = current;
  }
  return 1 - previous[b.length] / Math.max(a.length, b.length);
}

function isEcho(cue, other) {
  const overlap = Math.min(cue.end, other.end) - Math.max(cue.start, other.start);
  const shorter = Math.min(cue.end - cue.start, other.end - other.start);
  if (shorter <= 0 || overlap < ECHO_OVERLAP * shorter) return false;
  return similarity(cue.text, other.text) >= ECHO_SIMILARITY;
}

function micIndex() {
  return ed.info && ed.info.split ? MIC : null;
}

// [{position, track, cue, echo}] for every cue on a shown track; echo: a Mic
// line that's the other tracks heard through the mic (left out unless kept).
function captionCues() {
  if (caps.shown) return caps.shown;
  const found = [];
  const c = ed.captions;
  if (c) {
    const mic = micIndex();
    const tracks = c.tracks.map((track, position) => ({ track, position })).filter(({ track }) => track.shown);
    const others = tracks.filter(({ track }) => track.track !== mic).flatMap(({ track }) => track.cues);
    for (const { track, position } of tracks) {
      for (const cue of track.cues) {
        const echo = track.track === mic && others.some((other) => isEcho(cue, other));
        found.push({ position, track, cue, echo });
      }
    }
    found.sort((x, y) => x.position - y.position || x.cue.start - y.cue.start);
  }
  caps.shown = found;
  return found;
}

function linesAt(t) {
  const c = ed.captions;
  if (!c || !c.shown) return [];
  return captionCues().filter(({ cue, echo }) => cue.start <= t && t < cue.end && (!echo || c.echoes))
    .map(({ track, cue }) => ({ text: cue.text, color: track.color }));
}

// ---------------------------------------------------------------------------
// The preview - as captions.render_group()
// ---------------------------------------------------------------------------

function captionMetrics(frameH, style) {
  const L = caps.info.layout;
  const size = Math.max(8, Math.round(frameH * L.text * style.size));
  return { size, lineH: Math.round(size * L.line_spacing),
    outline: style.outline ? Math.max(1, Math.round(size * L.outline)) : 0, pad: Math.round(size * L.pad) };
}

function wrapCaption(ctx, text, maxWidth) {
  const lines = [];
  let line = "";
  for (const word of text.split(/\s+/).filter(Boolean)) {
    const candidate = line ? `${line} ${word}` : word;
    if (line && ctx.measureText(candidate).width > maxWidth) {
      lines.push(line);
      line = word;
    } else {
      line = candidate;
    }
  }
  return line ? [...lines, line] : lines;
}

// captions.outline_rgb(): a darker shade of the line's colour, or black.
function outlineColor(color, style) {
  if (style.outline_color === "black") return "#000";
  const shade = caps.info.layout.shade;
  const channel = (at) => Math.round(parseInt(color.slice(at, at + 2), 16) * shade);
  return `rgb(${channel(1)}, ${channel(3)}, ${channel(5)})`;
}

function drawCaptionFrame(lines, frameW, frameH, style) {
  const canvas = caps.canvas;
  if (canvas.width !== frameW || canvas.height !== frameH) {
    canvas.width = frameW;
    canvas.height = frameH;
  }
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, frameW, frameH);
  const L = caps.info.layout;
  const m = captionMetrics(frameH, style);
  const font = captionFont(style.font) || caps.info.fonts[0];
  const ready = caps.fonts[font.id] === "ready";
  ctx.font = `${font.weight} ${m.size}px ${ready ? `"${fontFamily(font.id)}"` : "sans-serif"}`;
  const rows = lines.flatMap((line) => wrapCaption(ctx, line.text, frameW * L.width).map((text) => ({ text, color: line.color })));
  const margin = Math.round(frameH * L.margin);
  const w = Math.min(frameW, Math.max(...rows.map(row => ctx.measureText(row.text).width)) + 2 * m.pad);
  const h = rows.length * m.lineH + 2 * m.pad;
  const x = (style.x ?? 0.5) * (frameW - w);
  const y = style.y == null ? (style.position === "top" ? margin : frameH - margin - h) : style.y * (frameH - h);
  caps.bounds = { x, y, w, h };
  const top = y + m.pad;
  const center = x + w / 2;
  const metrics = ctx.measureText("Hg");
  // Pillow's "mm" anchor: the middle of the font's ascender and descender.
  const baseline = (metrics.fontBoundingBoxAscent - metrics.fontBoundingBoxDescent) / 2;
  ctx.textAlign = "center";
  ctx.textBaseline = "alphabetic";
  ctx.lineJoin = "round";
  rows.forEach((row, number) => {
    const middle = top + number * m.lineH + m.lineH / 2;
    if (style.background) {
      const width = ctx.measureText(row.text).width;
      ctx.fillStyle = "rgba(0, 0, 0, 0.667)";
      ctx.fillRect(center - width / 2 - m.pad, middle - m.lineH / 2, width + 2 * m.pad, m.lineH);
    }
    if (m.outline) {
      ctx.strokeStyle = outlineColor(row.color, style);
      ctx.lineWidth = m.outline * 2;
      ctx.strokeText(row.text, center, middle + baseline);
    }
    ctx.fillStyle = row.color;
    ctx.fillText(row.text, center, middle + baseline);
  });
}

function drawCaptions(t) {
  const lines = ed.info && caps.info ? linesAt(t) : [];
  captionsCanvas.hidden = !lines.length;
  if (!lines.length) return;
  const rect = captionsCanvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  const width = rect.width ? Math.round(rect.width * ratio) : ed.info.width;
  const height = rect.height ? Math.round(rect.height * ratio) : ed.info.height;
  const box = exportFrame(); // inputs.js
  const style = ed.captions.style;
  const key = JSON.stringify([lines, style, box, width, height, caps.fonts[style.font]]);
  if (caps.drawn === key) return;
  caps.drawn = key;
  drawCaptionFrame(lines, box.w, box.h, style);
  if (captionsCanvas.width !== width || captionsCanvas.height !== height) {
    captionsCanvas.width = width;
    captionsCanvas.height = height;
  }
  const ctx = captionsCanvas.getContext("2d");
  ctx.clearRect(0, 0, width, height);
  const scale = width / ed.info.width;
  ctx.drawImage(caps.canvas, box.x * scale, box.y * scale, box.w * scale, box.h * scale);
}

// ---------------------------------------------------------------------------
// The tracks
// ---------------------------------------------------------------------------

function selectedCue() {
  const sel = ed.captionCue;
  const track = sel ? captionTrack(sel.track) : null;
  return track && track.cues[sel.cue] ? { track, cue: track.cues[sel.cue], index: sel.cue } : null;
}

function selectCue(trackIndex, cueIndex) {
  ed.captionCue = trackIndex === null ? null : { track: trackIndex, cue: cueIndex };
}

function sortCues(track, keep) {
  track.cues.sort((a, b) => a.start - b.start || a.end - b.end);
  if (keep) ed.captionCue = { track: track.track, cue: track.cues.indexOf(keep) };
}

function captionsOn() {
  return !!ed.captions?.tracks?.length && !!ed.captions.shown;
}

// Captions' On/Off and Edit, in the bar above the tracks.
function renderCaptionsTools() {
  const tracks = ed.captions?.tracks || [];
  const shown = captionsOn();
  const busy = caps.starting || caps.info?.job?.state === "running";
  const toggle = $("captions-toggle");
  toggle.textContent = shown ? "On" : "Off";
  toggle.setAttribute("aria-pressed", String(shown));
  toggle.disabled = busy || (!tracks.length && !ed.info.tracks.length);
  toggle.title = tracks.length ? "Show or hide captions in preview and export" :
    ed.info.tracks.length ? "Turn on captions and transcribe audio" : "No audio to transcribe";
  const edit = $("captions-button");
  edit.setAttribute("aria-expanded", String(captionsSidebarOpen()));
  edit.classList.toggle("open", captionsSidebarOpen());
}

$("captions-toggle").addEventListener("click", () => {
  if (ed.captions?.tracks?.length) change(() => { ed.captions.shown = !ed.captions.shown; });
  else {
    openCaptionsSidebar();
    startCaptions();
  }
});
$("captions-button").addEventListener("click", () => captionsSidebarOpen() ? closeCaptionsSidebar() : openCaptionsSidebar());

// [] while captions are off, else the row, and each track's when expanded.
function captionsRows() {
  if (!ed.info || !captionsOn()) return [];
  const tracks = ed.captions.tracks;
  const row = el("div", "row captions-row captions-master");
  const head = el("div", "row-head");
  const title = el("div", "title-line");
  const expand = el("button", "captions-expand", caps.expanded ? "▾" : "▸");
  expand.setAttribute("aria-expanded", String(caps.expanded));
  expand.setAttribute("aria-label", "Caption tracks");
  expand.addEventListener("click", () => {
    caps.expanded = !caps.expanded;
    remember({ expanded: caps.expanded });
    renderTimeline();
  });
  title.append(expand, el("strong", null, "Captions"));
  head.append(title);
  const lane = el("div", "lane captions-lane");
  if (!caps.expanded) {
    for (const { track, cue, position, echo } of captionCues()) {
      if (echo && !ed.captions.echoes) continue;
      const mark = el("div", "input-press cue-mark");
      mark.style.setProperty("--cue-color", track.color);
      mark.title = cue.text;
      draggableCue(mark, track, cue);
      placeSpan(mark, cue.start, cue.end);
      mark.style.background = track.color;
      mark.style.top = (100 * position / tracks.length) + "%";
      mark.style.height = (100 / tracks.length) + "%";
      lane.append(mark);
      if (caps.dragging && caps.dragging.cue === cue) lane.append(cueTimeTip(caps.dragging));
    }
  }
  addRemoved(lane, false);
  lane.append(el("div", "playhead"));
  lane.addEventListener("pointerdown", (e) => laneDown(e, null));
  row.append(head, lane);
  return caps.expanded ? [row, ...captionTrackRows()] : [row];
}

function captionTrackRows() {
  const echoes = new Set(captionCues().filter((c) => c.echo).map((c) => c.cue));
  return ed.captions.tracks.map((track) => {
    const row = el("div", "row captions-row");
    if (!track.shown) row.classList.add("muted-track");
    const head = el("div", "row-head");
    const title = el("div", "title-line");
    title.append(colorSwatch(track), el("strong", null, `Captions: ${trackTitle(track.track)}`));
    const toggle = el("button", "toggle", track.shown ? "On" : "Off");
    toggle.setAttribute("aria-pressed", String(track.shown));
    toggle.title = track.shown ? "Hide this track's captions (they aren't exported)" : "Show this track's captions";
    toggle.addEventListener("click", () => change(() => { track.shown = !track.shown; }));
    title.append(toggle);
    head.append(title);
    const lane = el("div", "lane captions-lane");
    lane.title = "Click a caption to edit it in the transcript, drag it to move it, or drag an end to change its time - double-click to add one";
    const selected = selectedCue();
    track.cues.forEach((cue) => {
      const block = el("div", "caption-cue", cue.text);
      placeSpan(block, cue.start, cue.end);
      block.style.setProperty("--cue-color", track.color);
      block.title = echoes.has(cue)
        ? `${cue.text}\n(The same as another track's - heard through the mic, so it's left out)` : cue.text;
      block.classList.toggle("echo", echoes.has(cue) && !ed.captions.echoes);
      block.classList.toggle("selected", !!selected && selected.cue === cue);
      draggableCue(block, track, cue);
      block.addEventListener("dblclick", (e) => e.stopPropagation());
      lane.append(block);
      if (caps.dragging && caps.dragging.cue === cue) lane.append(cueTimeTip(caps.dragging));
    });
    addRemoved(lane, false);
    lane.append(el("div", "playhead"));
    lane.addEventListener("pointerdown", (e) => laneDown(e, null));
    lane.addEventListener("dblclick", (e) => addCue(track, laneTime(e.clientX)));
    row.append(head, lane);
    return row;
  });
}

function colorSwatch(track) {
  const swatch = el("input", "caption-color");
  swatch.type = "color";
  swatch.value = track.color;
  swatch.title = `${trackTitle(track.track)}'s caption colour`;
  swatch.setAttribute("aria-label", swatch.title);
  swatch.addEventListener("input", () => {
    beginEdit();
    track.color = swatch.value;
    swatch.closest(".transcript-row")?.style.setProperty("--cue-color", track.color);
    captionsChanged();
    scheduleSave();
  });
  swatch.addEventListener("change", () => {
    remember({ colors: { ...prefs.colors, [colorKey(track.track)]: track.color } });
    endEdit();
  });
  return swatch;
}

function addCue(track, at, limit = duration()) {
  const next = track.cues.find((c) => c.start > at);
  const end = Math.min(limit, next ? next.start : at + NEW_CUE_SECONDS, at + NEW_CUE_SECONDS);
  if (end - at < 0.2) {
    setStatus("There's no room for a caption there.", true);
    return;
  }
  const cue = { start: round3(at), end: round3(end), text: "New caption" };
  change(() => {
    track.cues.push(cue);
    sortCues(track, cue);
  });
  openCaptionsSidebar();
  focusCue(cue, true);
}

// A caption on the timeline (either kind of row): dragged by its middle or an end.
function draggableCue(node, track, cue) {
  for (const edge of ["start", "end"]) {
    const handle = el("span", `cue-edge ${edge}`);
    handle.dataset.edge = edge;
    handle.title = `Drag to change when it ${edge === "start" ? "shows" : "goes"}`;
    node.append(handle);
  }
  node.oncontextmenu = (e) => captionMenu(e, track, cue);
  node.addEventListener("pointerdown", (e) => cueDown(e, track, cue));
}

// Moves one end of a caption, as far as its other end and the clip's allow.
function setCueEdge(cue, edge, seconds) {
  cue[edge] = round3(edge === "start" ? clamp(seconds, 0, Math.max(0, cue.end - CUE_MIN_SECONDS))
    : clamp(seconds, Math.min(cue.start + CUE_MIN_SECONDS, duration()), duration()));
}

// The transcript's times for a caption, while they're being dragged.
function showCueTimes(cue) {
  for (const field of ["start", "end"]) {
    const input = transcript.querySelector(`[data-cue="${cueId(cue)}"][data-field="${field}"]`);
    if (input) input.value = formatCueTime(cue[field]);
  }
}

// The time being dragged on the timeline, beside that end of the caption -
// or over it (inward), where there's no room outside.
function cueTimeTip({ cue, edge, inward }) {
  const tip = el("div", "cue-time-tip mono", edge === "move"
    ? `${formatCueTime(cue.start)} - ${formatCueTime(cue.end)}` : formatCueTime(cue[edge]));
  tip.style.left = pct(edge === "end" ? cue.end : cue.start);
  tip.classList.toggle("before", (edge !== "end") !== inward);
  return tip;
}

// Dragging a caption: its middle moves it, its ends change when it starts or stops.
function cueDown(e, track, cue) {
  if (e.button !== 0) return;
  e.stopPropagation();
  e.preventDefault();
  const edge = e.target.dataset.edge || "move";
  const begin = { x: e.clientX, start: cue.start, end: cue.end };
  let moved = false;
  const move = (ev) => {
    if (!moved && Math.abs(ev.clientX - begin.x) < DRAG_THRESHOLD_PX) return;
    if (!moved) {
      moved = true;
      beginEdit();
      document.body.classList.add("dragging");
    }
    const shift = (ev.clientX - begin.x) * secondsPerPixel();
    const snap = t => snapToEdges(t, cue, secondsPerPixel());
    if (edge === "move") {
      const length = begin.end - begin.start;
      const start = begin.start + shift;
      cue.start = round3(clamp(snap(start) === start ? snap(start + length) - length : snap(start), 0, duration() - length));
      cue.end = round3(cue.start + length);
    } else setCueEdge(cue, edge, snap(begin[edge] + shift));
    const lane = laneRect();
    const room = edge === "move" ? 130 : 70;
    caps.dragging = { cue, edge, inward: edge === "end" ? lane.right - ev.clientX < room : ev.clientX - lane.left < room };
    captionsChanged();
    showCueTimes(cue);
    renderTimeline();
  };
  const up = () => {
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", up);
    window.removeEventListener("pointercancel", up);
    caps.dragging = null;
    document.body.classList.remove("dragging");
    if (moved) {
      sortCues(track, cue);
      endEdit();
    } else {
      selectCue(track.track, track.cues.indexOf(cue));
      seek(cue.start);
      openCaptionsSidebar();
      renderTimeline();
      focusCue(cue, false);
    }
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
  window.addEventListener("pointercancel", up);
}

// A time in the transcript, pressed: dragged left or right it slides, with the
// video on that moment; let go without moving, it's typed in as usual.
function cueTimeDown(e, track, cue, field) {
  if (e.button !== 0 || e.currentTarget === document.activeElement) return;
  let x = e.clientX;
  let time = cue[field];
  let moved = false;
  trackPointer(e, (ev) => {
    if (!moved) {
      if (Math.abs(ev.clientX - x) < DRAG_THRESHOLD_PX) return;
      moved = true;
      document.activeElement.blur(); // finishes what was being typed elsewhere
      if (!track.cues.includes(cue)) return;
      beginEdit();
      selectCue(track.track, track.cues.indexOf(cue));
      markSelected(cue);
    }
    if (!track.cues.includes(cue)) return;
    time += (ev.clientX - x) * CUE_SLIDE_SECONDS * (ev.shiftKey ? CUE_SLIDE_FINE : 1);
    x = ev.clientX;
    setCueEdge(cue, field, time);
    time = clamp(time, cue[field] - 0.001, cue[field] + 0.001); // turning back at a limit answers at once
    captionsChanged();
    showCueTimes(cue);
    seek(field === "start" ? cue.start : Math.max(cue.start, cue.end - 0.05));
    renderTimeline();
  }, () => {
    if (moved) {
      if (track.cues.includes(cue)) sortCues(track, cue);
      endEdit();
      return;
    }
    document.activeElement.blur();
    const input = transcript.querySelector(`[data-cue="${cueId(cue)}"][data-field="${field}"]`);
    if (!input) return;
    input.focus();
    input.select();
  });
}

// ---------------------------------------------------------------------------
// The sidebar: the transcript at the top, the options below it
// ---------------------------------------------------------------------------

const captionsSidebar = $("captions-sidebar");
const transcript = $("transcript");
const cueIds = new WeakMap(); // cue -> a number, so a row keeps its focus when the sidebar's drawn again
let nextCueId = 1;
let activeRow = null;

function cueId(cue) {
  if (!cueIds.has(cue)) cueIds.set(cue, nextCueId++);
  return cueIds.get(cue);
}

const settingsHandle = $("captions-resize");
const settingsPanel = $("captions-options");

function resizeCaptionSettings(height) {
  const space = captionsSidebar.clientHeight - captionsSidebar.querySelector("header").offsetHeight
    - $("caption-tools").offsetHeight - settingsHandle.offsetHeight;
  const max = Math.max(24, space - 120);
  settingsPanel.style.maxHeight = height == null ? "" : max + "px";
  settingsPanel.style.height = height == null ? "" : clamp(height, 24, max) + "px";
  settingsHandle.setAttribute("aria-valuenow", String(Math.round(100 * settingsPanel.offsetHeight / max)));
}

settingsHandle.addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  const initial = settingsPanel.offsetHeight;
  settingsHandle.setPointerCapture(e.pointerId);
  trackPointer(e, (ev) => resizeCaptionSettings(initial + e.clientY - ev.clientY), () => {});
});
settingsHandle.addEventListener("dblclick", () => resizeCaptionSettings(null));
settingsHandle.addEventListener("keydown", (e) => {
  if (!["ArrowUp", "ArrowDown", "Home"].includes(e.key)) return;
  e.preventDefault();
  resizeCaptionSettings(e.key === "Home" ? null : settingsPanel.offsetHeight + (e.key === "ArrowUp" ? 24 : -24));
});
new ResizeObserver(() => {
  if (captionsSidebarOpen() && captionsSidebar.offsetWidth) {
    resizeCaptionSettings(prefs.settingsHeight || null);
    for (const box of transcript.querySelectorAll("textarea")) fitText(box);
  }
}).observe(captionsSidebar);

function captionsSidebarOpen() {
  return !captionsSidebar.hidden;
}

// The clip the sidebar was last drawn for.
function captionsSidebarFor() {
  return captionsSidebarOpen() ? caps.drawnFor : ed.key;
}

// Beside the clips list: the editor in the middle narrows to make room.
function openCaptionsSidebar() {
  if (captionsSidebarOpen()) return;
  captionsSidebar.hidden = false;
  document.body.classList.add("captions-open");
  renderCaptionsSidebar();
  renderTimeline();
  window.dispatchEvent(new Event("resize"));
}

function closeCaptionsSidebar() {
  if (!captionsSidebarOpen()) return;
  captionsSidebar.hidden = true;
  document.body.classList.remove("captions-open");
  ed.captionCue = null;
  if (ed.info) renderTimeline();
  window.dispatchEvent(new Event("resize"));
}

// "1:05.25" from seconds, and back ("65.25" and "1:05" too).
function formatCueTime(seconds) {
  const m = Math.floor(seconds / 60);
  return `${m}:${(seconds - m * 60).toFixed(2).padStart(5, "0")}`;
}

function parseCueTime(text) {
  const match = /^\s*(?:(\d+):)?(\d+(?:\.\d*)?)\s*$/.exec(text);
  return match ? Number(match[1] || 0) * 60 + Number(match[2]) : null;
}

// Draws it again, keeping whatever box was being typed in.
function renderCaptionsSidebar() {
  if (!captionsSidebarOpen()) return;
  if (caps.drawnFor !== ed.key) {
    $("cue-find").value = $("cue-replace").value = "";
    $("replace-row").hidden = true;
    $("cue-count").textContent = "";
  }
  caps.drawnFor = ed.key;
  const focused = document.activeElement && captionsSidebar.contains(document.activeElement) ? document.activeElement : null;
  const keep = focused && focused.dataset.cue ? { cue: focused.dataset.cue, field: focused.dataset.field,
    start: focused.selectionStart, end: focused.selectionEnd } : null;
  const scroll = transcript.scrollTop;
  renderTranscript();
  renderCaptionsOptions();
  transcript.scrollTop = scroll;
  if (keep) {
    const again = transcript.querySelector(`[data-cue="${keep.cue}"][data-field="${keep.field}"]`);
    if (again) {
      again.focus();
      if (keep.start != null) again.setSelectionRange(keep.start, keep.end);
    }
  }
}

// [{track, cue, index, echo}] every caption, in time order.
function transcriptCues() {
  const echoes = new Set(captionCues().filter((c) => c.echo).map((c) => c.cue));
  const rows = [];
  for (const track of ed.captions ? ed.captions.tracks : []) {
    track.cues.forEach((cue, index) => rows.push({ track, cue, index, echo: echoes.has(cue) && !ed.captions.echoes }));
  }
  return rows.sort((a, b) => a.cue.start - b.cue.start || ed.captions.tracks.indexOf(a.track) - ed.captions.tracks.indexOf(b.track));
}

function renderTranscript() {
  transcript.replaceChildren();
  activeRow = null;
  if (!ed.info) return;
  const rows = ed.captions ? transcriptCues() : [];
  if (!rows.length) {
    transcript.append(el("p", "muted transcript-empty",
      ed.captions ? "No captions yet - double-click a captions track to add one." :
        "Turn on Captions above the timeline to transcribe audio, or choose tracks and a model below."));
    return;
  }
  transcript.style.setProperty("--time-chars", formatCueTime(duration()).length);
  const selected = selectedCue();
  const multi = ed.captions.tracks.length > 1;
  transcript.append(insertGap(null, rows[0]));
  let lastEnd = 0;
  rows.forEach((entry, number) => {
    // Lines one track says in a row go together, under one name.
    const first = number === 0 || rows[number - 1].track !== entry.track;
    lastEnd = Math.max(lastEnd, entry.cue.end);
    const next = rows[number + 1];
    const gap = insertGap(entry, next, lastEnd);
    if (next && next.cue.start - lastEnd >= 0.55) {
      gap.classList.add("pause");
      const time = lastEnd;
      gap.title = "Seek to the gap or use + to add a caption";
      gap.onclick = e => { if (!e.target.closest("button")) seek(time); };
      gap.append(el("span", "muted", (next.cue.start - lastEnd).toFixed(1) + " s gap"));
    }
    transcript.append(transcriptRow(entry, selected, multi && first), gap);
  });
  for (const box of transcript.querySelectorAll("textarea")) fitText(box);
}

// A caption's row: its start over its end on the left, its words on the right.
// named: the first of a run of the same track's lines, with the track's name.
function transcriptRow({ track, cue, echo }, selected, named) {
  const id = cueId(cue);
  const row = el("div", "transcript-row");
  row.classList.toggle("first", named);
  row.dataset.row = id;
  row.onclick = e => {
    if (!e.target.closest("button,input")) {
      selectCue(track.track, track.cues.indexOf(cue));
      seek(cue.start);
      markSelected(cue);
    }
  };
  row.style.setProperty("--cue-color", track.color);
  row.classList.toggle("selected", !!selected && selected.cue === cue);
  row.classList.toggle("echo", echo);
  row.classList.toggle("hidden-track", !track.shown || !ed.captions.shown);
  if (echo) row.title = "The same words as another track's, heard through the mic - left out (Keep Mic echoes below shows them)";
  const times = el("div", "transcript-times");
  for (const field of ["start", "end"]) {
    const input = el("input", `mono cue-${field}`);
    input.value = formatCueTime(cue[field]);
    input.dataset.cue = id;
    input.dataset.field = field;
    input.title = field === "start" ? "When it shows - drag to slide it (Shift: finer), or click to type"
      : "When it goes - drag to slide it (Shift: finer), or click to type";
    // Not focused until it's let go: it may be a drag.
    input.addEventListener("mousedown", (e) => { if (e.button === 0 && input !== document.activeElement) e.preventDefault(); });
    input.addEventListener("pointerdown", (e) => cueTimeDown(e, track, cue, field));
    input.addEventListener("focus", () => {
      selectCue(track.track, track.cues.indexOf(cue));
      seek(field === "start" ? cue.start : Math.max(cue.start, cue.end - 0.05));
      markSelected(cue);
    });
    input.addEventListener("change", () => {
      const seconds = parseCueTime(input.value);
      const other = field === "start" ? cue.end : cue.start;
      const valid = seconds !== null && (field === "start" ? seconds < other - 0.05 : seconds > other + 0.05);
      if (!valid) {
        input.value = formatCueTime(cue[field]);
        setStatus(field === "start" ? "A caption has to start before it ends." : "A caption has to end after it starts.", true);
        return;
      }
      change(() => {
        cue[field] = round3(clamp(seconds, 0, duration()));
        sortCues(track, cue);
      });
    });
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") input.blur(); });
    times.append(input);
  }
  const body = el("div", "transcript-body");
  if (named) {
    const who = el("div", "transcript-who", trackTitle(track.track));
    who.title = trackTitle(track.track);
    row.append(who);
  }
  const text = el("textarea", "transcript-text");
  text.title = `Click to seek and edit.${keyHint("split", " ", " splits at the cursor.")}`;
  text.rows = 1;
  text.value = cue.text;
  text.maxLength = 200;
  text.spellcheck = true;
  text.dataset.cue = id;
  text.dataset.field = "text";
  text.addEventListener("focus", () => {
    selectCue(track.track, track.cues.indexOf(cue));
    if (!isPlaying()) seek(cue.start);
    markSelected(cue);
  });
  const saved = cue.text; // before anything's typed in this box
  let untyped = false; // all of the typing was undone, so redo brings it back
  text.addEventListener("input", (e) => {
    beginEdit();
    cue.text = text.value.replace(/\s*\n\s*/g, " ");
    untyped = e.inputType === "historyUndo" && text.value === saved;
    captionsChanged();
    renderTimeline();
    fitText(text);
    scheduleSave();
  });
  text.addEventListener("change", () => {
    const index = track.cues.indexOf(cue);
    if (!text.value.trim() && index >= 0) track.cues.splice(index, 1);
    endEdit();
  });
  text.addEventListener("keydown", (e) => {
    const typed = text.value !== saved;
    if (shortcutFor(e, "split")) {
      e.preventDefault();
      splitCaption(track, cue, text.selectionStart);
    } else if (shortcutFor(e, "undo")) {
      // What's being typed first, then the edits before it (a split puts the
      // cursor here, and has to be undone from here).
      e.preventDefault();
      if (typed) document.execCommand("undo");
      else {
        endEdit();
        undo();
      }
    } else if (shortcutFor(e, "redo")) {
      e.preventDefault();
      if (typed || untyped) document.execCommand("redo");
      else redo();
    } else if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      const next = text.closest(".transcript-row").nextElementSibling?.nextElementSibling;
      const box = next && next.querySelector("textarea");
      if (box) box.focus();
      else text.blur();
    }
  });
  const remove = el("button", "transcript-delete");
  remove.title = "Delete this caption";
  remove.setAttribute("aria-label", "Delete this caption");
  remove.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5M6.75 7v4M9.25 7v4"/></svg>';
  remove.addEventListener("click", () => change(() => {
    track.cues.splice(track.cues.indexOf(cue), 1);
    if (selected && selected.cue === cue) ed.captionCue = null;
  }));
  const replay = el("button", "cue-replay", "▶");
  replay.title = "Replay caption with surrounding audio";
  replay.onclick = () => replayCaption(track, cue);
  body.append(text, replay, remove);
  const strip = colorSwatch(track);
  strip.classList.add("transcript-strip");
  row.append(strip, times, body);
  return row;
}

// The gap between two rows: near it, a bar and a + show - clicked, a new
// caption goes there, on the track of the line above (the first: below's).
function insertGap(before, after, lastEnd) {
  const gap = el("div", "transcript-gap");
  const add = el("button", "transcript-add");
  add.title = "Add a caption here";
  add.setAttribute("aria-label", "Add a caption here");
  add.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3.5v9M3.5 8h9"/></svg>';
  add.addEventListener("click", () => {
    if (before && after && after.cue.start - lastEnd >= 0.2) {
      addCue(before.track, lastEnd, after.cue.start);
    } else insertCue(before, after);
  });
  gap.append(el("span", "transcript-gap-bar"), add);
  return gap;
}

// A new caption between two lines: in free time if there's some, else in the
// second half of the line above's time (whisper's lines run on from each other).
function insertCue(before, after) {
  const end = duration();
  const tries = [];
  if (before) tries.push([before.track, before.cue.end]);
  if (after) tries.push([after.track, Math.max(0, after.cue.start - NEW_CUE_SECONDS)]);
  for (const [track, at] of tries) {
    const next = track.cues.find((c) => c.start >= at + 0.01);
    const room = Math.min(next ? next.start : end, at + NEW_CUE_SECONDS) - at;
    const clash = track.cues.some((c) => c.start < at + room && c.end > at + 0.001);
    if (room >= 0.2 && !clash) {
      addCue(track, at);
      return;
    }
  }
  const host = before || after;
  const { track, cue: other } = host;
  if (other.end - other.start < 0.4) {
    setStatus("There's no room for a caption there - lengthen the one before or after first.", true);
    return;
  }
  const middle = round3((other.start + other.end) / 2);
  const cue = before ? { start: middle, end: other.end, text: "New caption" }
    : { start: other.start, end: middle, text: "New caption" };
  change(() => {
    if (before) other.end = middle;
    else other.start = middle;
    track.cues.push(cue);
    sortCues(track, cue);
  });
  focusCue(cue, true);
}

function fitText(box) {
  // The box is border-box: add its borders, or the words overflow by 2px and
  // sit low (or scroll) in their line.
  box.style.height = "auto";
  box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
}

function markSelected(cue) {
  const id = String(cueId(cue));
  for (const row of transcript.querySelectorAll(".transcript-row")) row.classList.toggle("selected", row.dataset.row === id);
  for (const node of timeline.querySelectorAll(".caption-cue.selected")) node.classList.remove("selected");
}

// Scrolls a caption's row into view, and puts the cursor in its words.
function focusCue(cue, selectAll) {
  const row = transcript.querySelector(`[data-row="${cueId(cue)}"]`);
  if (!row) return;
  row.scrollIntoView({ block: "nearest" });
  const text = row.querySelector("textarea");
  text.focus();
  if (selectAll) text.select();
}

// While it plays: the row being said now is lit, and kept in view (unless it's being typed in).
function followTranscript(t) {
  if (!captionsSidebarOpen() || !ed.captions) return;
  let found = null;
  for (const { cue } of captionCues()) {
    if (cue.start <= t && t < cue.end) {
      found = cue;
      break;
    }
  }
  const row = found ? transcript.querySelector(`[data-row="${cueId(found)}"]`) : null;
  if (row === activeRow) return;
  if (activeRow) activeRow.classList.remove("now");
  activeRow = row;
  if (!row) return;
  row.classList.add("now");
  const typing = document.activeElement && transcript.contains(document.activeElement);
  if ($("cue-follow").checked && isPlaying() && !typing) row.scrollIntoView({ block: "nearest" });
}

function renderCaptionsOptions() {
  const options = $("captions-options");
  options.replaceChildren();
  if (!ed.info) return;
  if (!caps.info) {
    options.append(el("span", "muted", "Loading..."));
    loadCaptionsInfo().then(renderCaptionsSidebar).catch((err) => setStatus(err.message, true));
    return;
  }
  if (!caps.info.supported) {
    options.append(el("span", "muted", "Captions can't be made on this system yet."));
    return;
  }
  if (ed.captions && ed.captions.tracks.length) renderCaptionLook(options);
  renderMakeCaptions(options);
}

// Which tracks to caption, first time: the Mic and each app (a split clip),
// else the clip's one track.
function defaultPicked() {
  if (!ed.info.tracks.length) return new Set();
  if (!ed.info.split) return new Set([ed.info.tracks[0].index]);
  return new Set(ed.info.tracks.filter((t) => t.index === MIC || (t.index > 2 && !isUnused(t.index))).map((t) => t.index));
}

function optionRow(parent, label, ...controls) {
  const row = el("div", "option-row");
  row.append(el("span", "muted option-label", label), ...controls);
  parent.append(row);
  return row;
}

function ensurePicked() {
  if (caps.clip !== ed.key || !caps.picked) {
    caps.clip = ed.key;
    const saved = prefs.picked?.[layoutKey()];
    const valid = ed.info.tracks.filter(t => saved?.includes(t.index) && !isUnused(t.index));
    caps.picked = valid.length ? new Set(valid.map(t => t.index)) : defaultPicked();
    caps.regenOpen = false;
  }
}

function renderMakeCaptions(parent) {
  ensurePicked();
  const job = caps.info.job || { state: "idle" };
  const busy = caps.starting || job.state === "running";
  const box = el("details", "captions-make");
  box.open = caps.regenOpen;
  box.append(el("summary", null, "Regenerate Captions"));
  box.addEventListener("toggle", () => {
    if (!box.isConnected) return;
    if (box.open && !caps.regenOpen) parent.scrollTop = parent.scrollHeight;
    caps.regenOpen = box.open;
  });
  const tracks = el("div", "captions-tracks");
  // Display Desktop before Mic, keeping the original indices for transcription.
  const ordered = [...ed.info.tracks];
  if (ed.info.split) [ordered[1], ordered[2]] = [ordered[2], ordered[1]];
  for (const t of ordered) {
    if (ed.info.split && isUnused(t.index)) continue;
    const label = el("label", "check");
    const check = el("input");
    check.type = "checkbox";
    check.checked = caps.picked.has(t.index);
    check.disabled = busy;
    check.addEventListener("change", () => {
      if (check.checked) caps.picked.add(t.index);
      else caps.picked.delete(t.index);
      if (caps.picked.size) remember({ picked: { ...prefs.picked, [layoutKey()]: [...caps.picked] } });
      renderCaptionsOptions();
    });
    label.append(check, document.createTextNode(` ${t.title}`));
    if (captionTrack(t.index)) {
      label.title = check.checked ? "Regenerating replaces this track's captions" : "Regenerating removes this track's captions";
    }
    tracks.append(label);
  }
  optionRow(box, "From", tracks);
  if (ed.info.split && caps.picked.has(0) && caps.picked.size > 1) {
    box.append(el("p", "muted small", "The Mix has every track's sound in it: their words would show twice."));
  } else if (ed.info.split && caps.picked.has(2) && [...caps.picked].some((i) => i > 2)) {
    box.append(el("p", "muted small", "Desktop has the apps' sound in it: their words would show twice."));
  }
  const model = el("select", "captions-model");
  model.disabled = busy;
  for (const m of caps.info.models) {
    model.append(new Option(m.installed ? m.label : `${m.label} - ${formatSize(m.size)} download`, m.id));
  }
  model.value = caps.model;
  model.title = "Accurate is slower (a few times), and a bigger download";
  model.addEventListener("change", () => {
    caps.model = model.value;
    api("api/captions-model", { model: caps.model }).catch((err) => setStatus(err.message, true));
    renderCaptionsOptions();
  });
  optionRow(box, "Model", model);
  const chosen = caps.info.models.find((m) => m.id === caps.model);
  if (chosen && !chosen.english) {
    const language = el("select", "captions-language");
    language.disabled = busy;
    for (const [code, name] of CAPTION_LANGUAGES) language.append(new Option(name, code));
    language.value = caps.language;
    language.addEventListener("change", () => { caps.language = language.value; });
    optionRow(box, "Language", language);
  }
  if (busy) {
    const bar = el("div", "bar");
    const fill = el("div", "fill");
    fill.style.width = `${Math.round((job.progress || 0) * 100)}%`;
    bar.append(fill);
    const cancel = el("button", null, "Cancel");
    cancel.addEventListener("click", () => api("api/captions-cancel", {}).catch((err) => setStatus(err.message, true)));
    cancel.disabled = caps.starting;
    const status = el("section", "captions-job");
    status.append(el("p", "muted small captions-progress", job.message || "Starting…"));
    optionRow(status, "", bar, cancel);
    parent.prepend(status);
  } else {
    const make = el("button", "primary", "Regenerate");
    make.disabled = !caps.picked.size;
    make.title = "Turns what's said on these tracks into captions - on this computer, nothing is sent anywhere";
    make.addEventListener("click", startCaptions);
    optionRow(box, "", make);
    if (!caps.info.installed || (chosen && !chosen.installed)) {
      box.append(el("p", "muted small", "The first time, the speech-to-text files are downloaded."));
    }
  }
  parent.append(box);
}

function renderCaptionLook(parent) {
  const c = ed.captions;
  const look = captionSection("Appearance", true);
  const tracks = captionSection("Track colours");
  const advanced = captionSection("Advanced settings");
  const setStyle = (changes) => change(() => {
    c.style = { ...c.style, ...changes };
    remember({ captionStyle: c.style });
    captionsChanged();
  });
  const colors = el("div", "captions-colors");
  for (const track of c.tracks) {
    const label = el("label", "check");
    label.append(colorSwatch(track), document.createTextNode(` ${trackTitle(track.track)}`));
    colors.append(label);
  }
  optionRow(tracks, "", colors);
  const preset = el("select", "caption-preset");
  const presets = {
    Classic: { font: "nunito", size: 1.3, background: false, outline: true },
    Minimal: { font: "atkinson", size: 1, background: true, outline: false },
    Bold: { font: "montserrat", size: 1.6, background: false, outline: true },
    Gaming: { font: "bangers", size: 1.9, background: false, outline: true },
  };
  for (const name of Object.keys(presets)) preset.append(new Option(name, name));
  // The one the settings below add up to - "Custom" once they're no preset's.
  const chosen = Object.keys(presets).find((name) => Object.entries(presets[name]).every(([key, value]) => c.style[key] === value));
  if (!chosen) {
    const custom = new Option("Custom", "");
    custom.disabled = true; // shown, not something to pick
    preset.prepend(custom);
  }
  preset.value = chosen || "";
  preset.onchange = () => setStyle(presets[preset.value]);
  optionRow(look, "Preset", preset);
  const font = el("select", "captions-font");
  for (const f of caps.info.fonts) font.append(new Option(f.label, f.id));
  font.value = c.style.font;
  font.addEventListener("change", () => setStyle({ font: font.value }));
  optionRow(look, "Font", font);
  const size = el("input", "captions-size");
  size.type = "range";
  size.min = 0.5;
  size.max = 2.5;
  size.step = 0.05;
  size.value = c.style.size;
  const sizeShown = el("span", "mono", `${Math.round(c.style.size * 100)}%`);
  size.addEventListener("input", () => {
    beginEdit();
    c.style = { ...c.style, size: Number(size.value) };
    sizeShown.textContent = `${Math.round(Number(size.value) * 100)}%`;
    captionsChanged();
  });
  size.addEventListener("change", () => { remember({ captionStyle: c.style }); endEdit(); });
  optionRow(look, "Size", size, sizeShown);
  const where = el("select", "captions-position");
  where.append(new Option("Bottom", "bottom"), new Option("Top", "top"));
  if (c.style.x != null) where.append(new Option("Custom", "custom"));
  where.value = c.style.x == null ? c.style.position : "custom";
  where.title = "Drag the caption in the preview for a custom position";
  where.addEventListener("change", () => setStyle({ position: where.value, x: undefined, y: undefined }));
  optionRow(look, "Position", where);
  const outline = el("select", "captions-outline");
  outline.append(new Option("Darker shade of the text", "shade"), new Option("Black", "black"), new Option("None", "none"));
  outline.value = c.style.outline ? c.style.outline_color || "shade" : "none";
  outline.addEventListener("change", () => setStyle(outline.value === "none" ? { outline: false }
    : { outline: true, outline_color: outline.value }));
  optionRow(advanced, "Outline", outline);
  const checks = el("div", "captions-checks");
  const checkbox = (text, value, onChange, title) => {
    const label = el("label", "check");
    const check = el("input");
    check.type = "checkbox";
    check.checked = value;
    check.addEventListener("change", () => onChange(check.checked));
    label.append(check, document.createTextNode(` ${text}`));
    if (title) label.title = title;
    checks.append(label);
  };
  checkbox("Background", c.style.background, (on) => setStyle({ background: on }));
  if (ed.info.split && c.tracks.some((t) => t.track === MIC)) {
    checkbox("Keep Mic echoes", c.echoes, (on) => change(() => { c.echoes = on; }),
      "Lines on the Mic that are another track's words heard through your speakers are left out - keep them anyway");
  }
  optionRow(advanced, "", checks);
  const add = el("select", "captions-add");
  add.append(new Option("Add a caption at the playhead...", ""));
  for (const track of c.tracks) add.append(new Option(trackTitle(track.track), String(track.track)));
  add.addEventListener("change", () => {
    const track = captionTrack(Number(add.value));
    add.value = ""; // so the same track can be chosen again
    if (track) addCue(track, position());
  });
  const srt = el("button", null, "Save .srt");
  srt.title = "A subtitles file next to the clip, with the export's times (save the edit's export with the same name to have players pick it up)";
  srt.addEventListener("click", async () => {
    try {
      const key = ed.key;
      if (!await flushSave() || key !== ed.key) return;
      const done = await api("api/captions-srt", { name: ed.name, key });
      setStatus(`Saved ${done.file}`);
    } catch (err) {
      setStatus(err.message, true);
    }
  });
  const remove = el("button", null, "Remove captions");
  remove.title = "Every caption on this clip (Undo brings them back)";
  remove.addEventListener("click", () => change(() => {
    ed.captions = null;
    ed.captionCue = null;
  }));
  parent.append(look, tracks, advanced);
  optionRow(parent, "", add);
  optionRow(parent, "", srt, remove);
}

// ---------------------------------------------------------------------------
// Making them
// ---------------------------------------------------------------------------

// Settings > Clip Editor's "Captions on by default": makes them for a clip with
// nothing saved yet. While another clip's are being made it waits its turn
// (ed.autoCaptions stays set, and this is called again when they're done).
async function autoCaptions() {
  if (!ed.autoCaptions) return;
  const { key } = ed;
  const info = await loadCaptionsInfo().catch(() => null);
  if (!info?.supported || key !== ed.key || !ed.autoCaptions) return;
  if (caps.starting || info.job?.state === "running") return;
  ensurePicked();
  if (ed.captions || !caps.picked.size) ed.autoCaptions = false;
  else {
    setStatus("Making captions...");
    startCaptions();
  }
}

async function startCaptions() {
  if (caps.starting || caps.info?.job?.state === "running") return;
  const { name, key } = ed;
  caps.starting = true;
  try {
    const info = await loadCaptionsInfo();
    if (key !== ed.key || info.job?.state === "running") return;
    ed.autoCaptions = false;
    if (!info.supported) throw new Error("Captions are unavailable on this system.");
    ensurePicked();
    if (!caps.picked.size) throw new Error("Choose an audio track under Regenerate Captions.");
    renderTimeline();
    renderCaptionsOptions();
    settingsPanel.scrollTop = 0;
    if (!await flushSave() || key !== ed.key) return;
    caps.info.job = await api("api/captions-make", { name, key, tracks: [...caps.picked], model: caps.model,
      language: caps.language });
    pollCaptions();
  } catch (err) {
    setStatus(err.message, true);
  } finally {
    caps.starting = false;
    renderTimeline();
    renderCaptionsSidebar();
    autoCaptions();
  }
}

function pollCaptions() {
  clearTimeout(caps.poll);
  caps.poll = setTimeout(async () => {
    let job;
    try {
      job = await api("api/captions-status");
    } catch (err) {
      pollCaptions();
      setStatus(err.message, true);
      return;
    }
    caps.info.job = job;
    if (job.state === "running") {
      pollCaptions();
      const progress = captionsSidebar.querySelector(".captions-progress");
      const fill = captionsSidebar.querySelector(".captions-job .fill");
      if (progress && fill) {
        progress.textContent = job.message || "";
        fill.style.width = `${Math.round((job.progress || 0) * 100)}%`;
        return;
      }
    } else if (job.state === "done") {
      await loadCaptionsInfo(true).catch(() => {});
      caps.info.job = { state: "idle" };
      acceptCaptions(job.result);
    } else if (job.state === "error") {
      setStatus(`Couldn't make captions: ${job.message}`, true);
    }
    renderTimeline();
    renderCaptionsSidebar();
    autoCaptions();
  }, CAPTION_POLL_MS);
}

// Results stay in the originating project until its next acknowledged save.
function acceptCaptions(result) {
  if (ed.key !== result.key) {
    setStatus("Captions ready for " + result.name + ". Open that clip to review them.");
    return;
  }
  if (ed.appliedCaptions === result.id) return;
  ed.appliedCaptions = result.id;
  applyCaptions(result);
  scheduleSave();
}

// Replaces the captions there were: a track that wasn't picked this time loses
// its own. One undo brings them all back. Keep the mic at the bottom.
function applyCaptions(result) {
  if (!result) return;
  change(() => {
    const c = ensureCaptions();
    c.tracks = c.tracks.filter((t) => result.tracks.some((made) => made.track === t.track));
    for (const made of result.tracks) {
      const existing = captionTrack(made.track);
      if (existing) {
        existing.cues = made.cues;
        continue;
      }
      const track = { track: made.track, color: prefs.colors?.[colorKey(made.track)] || (made.track === micIndex() ? "#ffffff" : nextColor()), shown: true,
        cues: made.cues };
      const mic = c.tracks.findIndex((t) => t.track === micIndex());
      if (mic >= 0 && made.track !== micIndex()) c.tracks.splice(mic, 0, track);
      else c.tracks.push(track);
    }
    c.shown = true;
    captionsChanged();
  });
  const count = result.tracks.reduce((sum, t) => sum + t.cues.length, 0);
  setStatus(count ? `Made ${count} caption${count === 1 ? "" : "s"}.` : "No speech was found on those tracks.");
}

$("captions-close").addEventListener("click", closeCaptionsSidebar);
loadCaptionsInfo().then((info) => {
  if (info.job?.state === "running") {
    renderTimeline();
    pollCaptions();
  }
}).catch(() => {});

function layoutKey() { return ed.info.split ? "split" : "plain"; }
function colorKey(index) { return layoutKey() + index; }
function captionSection(label, open = false) {
  const section = el("details", "caption-section");
  section.append(el("summary", null, label));
  section.open = prefs.sections?.[label] ?? open;
  section.ontoggle = () => {
    if (section.isConnected && (prefs.sections?.[label] ?? open) !== section.open)
      remember({ sections: { ...prefs.sections, [label]: section.open } });
  };
  return section;
}

function replayCaption(track, cue) {
  if (!ed.info) return;
  pausePlayback();
  selectCue(track.track, track.cues.indexOf(cue));
  markSelected(cue);
  seek(Math.max(0, cue.start - 0.25));
  caps.replayEnd = Math.min(cue.end + 0.25, duration());
  togglePlay();
}

function splitCaption(track, cue, cursor, time = position()) {
  endEdit(); // what was typed is a step of its own
  if (!track.cues.includes(cue)) return;
  const length = cue.end - cue.start;
  if (length < 0.2 || cue.text.trim().length < 2) return setStatus("This caption is too short to split.", true);
  const inside = time >= cue.start + 0.1 && time <= cue.end - 0.1;
  let cut = cursor;
  if (!cut || cut >= cue.text.length) {
    const ideal = cue.text.length * (inside ? (time - cue.start) / length : 0.5);
    const spaces = [...cue.text.matchAll(/\s+/g)].map(m => m.index);
    cut = spaces.sort((a,b) => Math.abs(a-ideal) - Math.abs(b-ideal))[0] || Math.round(ideal);
  }
  const first = cue.text.slice(0, cut).trim();
  const second = cue.text.slice(cut).trim();
  if (!first || !second) return setStatus("Place the cursor between words.", true);
  const start = round3(inside ? time : cue.start + clamp(length * cut / cue.text.length, 0.1, length - 0.1));
  const later = { text: second, start, end: cue.end };
  change(() => {
    cue.end = start;
    cue.text = first;
    track.cues.push(later);
    sortCues(track, later);
  });
  focusCue(later, false);
}

function mergeCaption(track, cue) {
  const index = track.cues.indexOf(cue);
  const next = track.cues[index + 1];
  if (!next) return setStatus("There is no later caption on this track.", true);
  if (next.text.length + cue.text.length >= 200) return setStatus("The merged caption would exceed 200 characters.", true);
  change(() => {
    cue.text += " " + next.text;
    cue.end = Math.max(cue.end, next.end);
    track.cues.splice(index + 1, 1);
    selectCue(track.track, index);
  });
}
function editSelectedCaption(action) {
  const selected = selectedCue();
  if (selected) action(selected.track, selected.cue);
  else setStatus("Select a caption first.");
}
$("cue-split").onclick = () => editSelectedCaption(splitCaption);
$("cue-merge").onclick = () => editSelectedCaption(mergeCaption);
$("cue-follow").onchange = () => { remember({ follow: $("cue-follow").checked }); activeRow = null; };

let matchIndex = 0;
function searchCaptions(step = 0) {
  const term = $("cue-find").value.toLowerCase();
  $("replace-row").hidden = !term;
  resizeCaptionSettings(prefs.settingsHeight || null);
  const matches = term && ed.info && ed.captions ? transcriptCues().filter(({ cue }) => cue.text.toLowerCase().includes(term)) : [];
  matchIndex = matches.length ? (matchIndex + step) % matches.length : 0;
  $("cue-count").textContent = term ? (matches.length ? (matchIndex + 1) + " / " + matches.length : "No matches") : "";
  for (const row of transcript.querySelectorAll(".found")) row.classList.remove("found");
  const found = matches[matchIndex];
  if (found) {
    const row = transcript.querySelector('[data-row="' + cueId(found.cue) + '"]');
    row?.classList.add("found");
    row?.scrollIntoView({ block: "nearest" });
    selectCue(found.track.track, found.index);
    seek(found.cue.start);
  }
  return matches;
}
function replaceCaptions(all) {
  const matches = searchCaptions();
  if (!matches.length) return;
  const term = $("cue-find").value;
  const replacement = $("cue-replace").value;
  const changes = (all ? matches : [matches[matchIndex]]).map(({ cue }) => {
    let rest = cue.text;
    let text = "";
    do {
      const index = rest.toLowerCase().indexOf(term.toLowerCase());
      if (index < 0) break;
      text += rest.slice(0, index) + replacement;
      rest = rest.slice(index + term.length);
    } while (all);
    return { cue, text: (text + rest).trim() };
  });
  if (changes.some(c => !c.text || c.text.length > 200)) return setStatus("Each caption needs 1–200 characters.", true);
  change(() => { for (const c of changes) c.cue.text = c.text; });
  searchCaptions();
}
$("cue-find").oninput = () => { matchIndex = 0; searchCaptions(); };
$("cue-find").onkeydown = e => { if (e.key === "Enter") searchCaptions(1); };
$("cue-next").onclick = () => searchCaptions(1);
$("replace-one").onclick = () => replaceCaptions(false);
$("replace-all").onclick = () => replaceCaptions(true);

// Only capture a drag starting on the letters' bounding box. Other presses
// still reach the video, crop handles and input overlay.
$("stage").addEventListener("pointerdown", e => {
  if (e.button || !ed.info || !ed.captions || ed.cropping || captionsCanvas.hidden || !caps.bounds || comparing) return;
  const box = exportFrame();
  const rect = captionsCanvas.getBoundingClientRect();
  const scale = rect.width / ed.info.width;
  const b = caps.bounds;
  const dx = (e.clientX - rect.left) / scale - box.x - b.x;
  const dy = (e.clientY - rect.top) / scale - box.y - b.y;
  if (dx < 0 || dy < 0 || dx > b.w || dy > b.h) return;
  e.stopImmediatePropagation();
  e.preventDefault();
  const c = ed.captions;
  let dragged = false;
  trackPointer(e, ev => {
    if (ed.captions !== c || Math.hypot(ev.clientX-e.clientX, ev.clientY-e.clientY) < 3) return;
    if (!dragged) beginEdit();
    dragged = true;
    const x = clamp((b.x + (ev.clientX - e.clientX) / scale) / Math.max(1, box.w - b.w), 0, 1);
    const y = clamp((b.y + (ev.clientY - e.clientY) / scale) / Math.max(1, box.h - b.h), 0, 1);
    c.style = { ...c.style, x, y };
    captionsChanged();
  }, () => {
    if (!dragged) return;
    remember({ captionStyle: c.style });
    endEdit();
    // A completed drag can also dispatch a click on the video.
    const ignore = ev => ev.stopImmediatePropagation();
    player.addEventListener("click", ignore, { capture: true, once: true });
    setTimeout(() => player.removeEventListener("click", ignore, true), 0);
  });
}, true);
