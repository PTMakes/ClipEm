"use strict";

// The editor: the selected clip in the main pane with a timeline - trim
// handles, a cut tool, and one lane per audio track for volume changes,
// muting and shifting - and the exports. The project (see clip_edit.py)
// is saved as it changes; clip_browser.py turns it into ffmpeg commands.
// Trim mode shows the video and the Mix; the Full Editor every track, plus
// added video and audio tracks (layers.js).
//
// Preview: the video plays muted and each audio track plays from its own
// extracted .m4a through Web Audio, kept in step with the video, so track
// edits are heard as they'll be exported. What plays is what's exported
// (mixInputs()): with split tracks that's the Mix; with it muted, Mic +
// Desktop; with Desktop muted too, Mic + each app - or just the soloed tracks.

const MIN_SLIDER_DB = -30; // the slider's left end means "muted"
const MUTE_DB = -60;
const MAX_DB = 12;
const MIN_SPAN = 0.05;
const SAVE_DELAY_MS = 400;
const EXPORT_POLL_MS = 500;
const SYNC_TOLERANCE = 0.12;
const DRAG_THRESHOLD_PX = 4;
const NUDGE_MS = 10;
const WAVE_RANGE_DB = 60; // a waveform's height: 0 dBFS at the top, -60 dB at the middle line

const ed = {
  name: null, // the clip being edited
  info: null, // {duration, width, height, fps, split, tracks: [{index, title}]}
  trim: [0, 0],
  cuts: [], // removed [start, end] ranges inside the trim
  tracks: [], // the project's tracks
  peaks: {}, // track index -> {per_second, peaks}
  showUnused: false, // lanes for app slots nothing was recorded on
  mode: "trim", // or "multi" (layers.js)
  layers: [], // the added tracks
  sources: "auto", // whose Mix and Desktop choice this is: "auto" or "chosen" (layers.js)
  editor: { open_in: "last", sub_tracks: true }, // Settings > Clip Editor
  clip_start: 0, // where the clip sits on the timeline
  fade_in: 0, // of the whole picture, from black
  fade_out: 0,
  library: {}, // imported files: id -> what clip_edit.probe_asset says
  item: null, // the id of the added item the panel shows
  itemPeaks: {}, // asset id -> {per_second, peaks}
  showAssets: false,
  selection: null, // {start, end, track} - track null: the video lane
  region: null, // {track, index} - the volume change being edited
  solo: new Set(),
  history: [],
  future: [],
  pending: null, // snapshot from the start of an edit still in progress
  saveTimer: null,
  saving: Promise.resolve(),
  discord: null,
  custom: null, // the custom export's options: {heights, fps, video_kbps, audio_kbps}
  missing: [],
  loadToken: 0,
};

const audio = { ctx: null, out: null, nodes: new Map() };

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function clamp(value, low, high) {
  return Math.min(high, Math.max(low, value));
}

function formatTime(seconds) {
  if (seconds == null || !isFinite(seconds)) return "0:00.0";
  const sign = seconds < 0 ? "-" : "";
  const total = Math.abs(seconds);
  const m = Math.floor(total / 60);
  const s = (total - m * 60).toFixed(1).padStart(4, "0");
  return `${sign}${m}:${s}`;
}

// Double-click puts a dB slider back to `db`, through its own input/change handlers.
function resetOnDoubleClick(slider, db) {
  slider.addEventListener("dblclick", () => {
    slider.value = dbToSlider(db);
    slider.dispatchEvent(new Event("input", { bubbles: true }));
    slider.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

function formatDb(db) {
  if (db <= MUTE_DB) return "Muted";
  return `${db > 0 ? "+" : ""}${Math.round(db * 10) / 10} dB`;
}

function dbToGain(db) {
  return db <= MUTE_DB ? 0 : 10 ** (db / 20);
}

function sliderToDb(value) {
  return Number(value) <= MIN_SLIDER_DB ? MUTE_DB : Number(value);
}

function dbToSlider(db) {
  return db <= MUTE_DB ? MIN_SLIDER_DB : clamp(db, MIN_SLIDER_DB + 1, MAX_DB);
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function clipLength() {
  return (ed.info && ed.info.duration) || 0;
}

function clipEnd() {
  return ed.clip_start + clipLength();
}

// The timeline: on to the clip's end, or the last added item's.
function duration() {
  return Math.max(clipEnd(), layersEnd());
}

// A post-clip save's clip hotkey press (Scripts/clip_post.py), or null: the
// clip ends there unless the seconds after it are added.
function mark() {
  const at = ed.info && ed.info.mark;
  return at && at > 0 && at < clipLength() ? at + ed.clip_start : null;
}

// Where the clip ends before any edit: the press, or the end.
function defaultEnd() {
  return mark() ?? clipEnd();
}

const MARK_SNAP_PX = 8;

// A track recorded in stereo (left and right shown, and editable, apart).
function isStereo(index) {
  const info = ed.info && ed.info.tracks.find((t) => t.index === index);
  return ((info && info.channels) || 2) >= 2;
}

const CHANNEL_NAMES = ["left", "right"];

function hasEffects(track) {
  return !!(track.level || track.mono || track.gate_db != null);
}

function effectNames(track, index) {
  const names = [];
  if (track.mono && isStereo(index)) names.push("Mono");
  if (track.gate_db != null) names.push(`Noise gate (${track.gate_db} dB)`);
  if (track.level) names.push("Level Out Audio");
  return names;
}

function trackTitle(index) {
  const track = ed.info.tracks.find((t) => t.index === index);
  return track ? track.title : `Track ${index + 1}`;
}

// ---------------------------------------------------------------------------
// The project: trim + cuts <-> the kept ranges clip_edit.py exports
// ---------------------------------------------------------------------------

function keepRanges() {
  const [start, end] = ed.trim;
  const cuts = ed.cuts.filter(([a, b]) => b > start && a < end).sort((x, y) => x[0] - y[0]);
  const keep = [];
  let pos = start;
  for (const [a, b] of cuts) {
    if (a > pos) keep.push([pos, a]);
    pos = Math.max(pos, b);
  }
  if (end > pos) keep.push([pos, end]);
  return keep.filter(([a, b]) => b - a >= MIN_SPAN);
}

function loadKeep(keep) {
  if (!keep.length) {
    ed.trim = [0, defaultEnd()];
    ed.cuts = [];
    return;
  }
  ed.trim = [keep[0][0], keep[keep.length - 1][1]];
  ed.cuts = keep.slice(1).map((segment, i) => [keep[i][1], segment[0]]);
}

function project() {
  return { version: 2, keep: keepRanges(), tracks: ed.tracks, master_db: ed.master_db, crop: ed.crop || null,
    sources: ed.sources, clip_start: ed.clip_start, fade_in: ed.fade_in, fade_out: ed.fade_out, layers: ed.layers,
    inputs_overlay: ed.inputs_overlay, captions: ed.captions };
}

// The exported video's height before any scaling: the crop's, or the clip's.
function outputHeight() {
  return ed.crop ? ed.crop.h : ed.info.height;
}

function keptLength() {
  return keepRanges().reduce((sum, [a, b]) => sum + b - a, 0);
}

function snapshot() {
  return JSON.stringify({ trim: ed.trim, cuts: ed.cuts, tracks: ed.tracks, master_db: ed.master_db,
    crop: ed.crop || null, sources: ed.sources, clip_start: ed.clip_start, fade_in: ed.fade_in,
    fade_out: ed.fade_out, layers: ed.layers, inputs_overlay: ed.inputs_overlay, captions: ed.captions });
}

function restore(snap) {
  const data = JSON.parse(snap);
  ed.trim = data.trim;
  ed.cuts = data.cuts;
  ed.tracks = data.tracks;
  ed.master_db = data.master_db || 0;
  ed.crop = data.crop || null;
  ed.sources = data.sources || "auto";
  ed.clip_start = data.clip_start || 0;
  ed.fade_in = data.fade_in || 0;
  ed.fade_out = data.fade_out || 0;
  ed.layers = data.layers || [];
  ed.inputs_overlay = data.inputs_overlay || null;
  ed.captions = data.captions || null;
  captionsChanged(); // captions.js
  if (ed.captionCue && !selectedCue()) ed.captionCue = null;
  ed.region = null;
  if (ed.item && !findItem(ed.item)) ed.item = null;
  syncSources();
}

// An edit made in one go (a click) - or, with beginEdit/endEdit, one made
// over many events (a drag, a slider) - is one undo step.
function change(fn) {
  beginEdit();
  fn();
  endEdit();
}

function beginEdit() {
  if (ed.pending === null) ed.pending = snapshot();
}

function endEdit() {
  if (ed.pending === null) return;
  const before = ed.pending;
  ed.pending = null;
  if (snapshot() === before) return;
  if (!keepRanges().length) {
    restore(before);
    setStatus("That would remove the whole clip.", true);
  } else {
    ed.history.push(before);
    ed.future = [];
  }
  edited();
}

// Something changed (mid-edit too): redraw and save soon.
function edited() {
  captionsChanged(); // captions.js
  if (typeof renderCrop === "function") renderCrop(); // view.js
  renderTimeline();
  renderPanel();
  renderCaptionsSidebar(); // captions.js
  renderToolbar();
  renderExportBar(); // its warnings follow the edit, not the save
  renderMaster();
  scheduleSave();
}

function undo() {
  if (!ed.history.length) return;
  ed.future.push(snapshot());
  restore(ed.history.pop());
  edited();
}

function redo() {
  if (!ed.future.length) return;
  ed.history.push(snapshot());
  restore(ed.future.pop());
  edited();
}

function scheduleSave() {
  clearTimeout(ed.saveTimer);
  ed.saveTimer = setTimeout(flushSave, SAVE_DELAY_MS);
}

function flushSave() {
  clearTimeout(ed.saveTimer);
  ed.saveTimer = null;
  const name = ed.name;
  if (!name) return ed.saving;
  const body = { name, project: project(), edited: !isUnedited() };
  ed.saving = ed.saving.then(async () => {
    try {
      const result = await api("api/project", body);
      // The list's "Edited" mark and Status filter, now rather than at the next poll.
      const clip = state.clips.find((c) => c.name === name);
      if (clip && clip.edited !== body.edited) {
        clip.edited = body.edited;
        // Its built-in tags follow (the server's say so at the next poll too).
        if (Array.isArray(clip.tags)) clip.tags = [...autoTags(clip), ...clip.tags.filter((t) => !BUILT_IN_TAGS.includes(t))];
        renderList();
      }
      if (ed.name === name) {
        ed.discord = result.discord;
        if (result.custom) ed.custom = result.custom; // follows the crop
        renderExportBar();
      }
    } catch (err) {
      setStatus(`Couldn't save the edit: ${err.message}`, true);
    }
  });
  return ed.saving;
}

// ---------------------------------------------------------------------------
// Loading a clip
// ---------------------------------------------------------------------------

function select(name) {
  if (state.selected === name) {
    renderDetails();
    return;
  }
  if (ed.name && ed.saveTimer) flushSave();
  state.selected = name;
  for (const li of list.children) li.classList.toggle("selected", li.dataset.name === name);
  setStatus("");
  // The file the editor works on (clip_browser.file_to_edit): a post-clip
  // save's "-extra.mkv" runs on past the press, where the clip itself stops.
  const clip = state.clips.find((c) => c.name === name);
  player.src = mediaUrl((clip && clip.extra_file) || name);
  player.muted = true;
  // The clip opened goes before the thumbnails: until it can play and its
  // editor's loaded (or OPEN_FIRST_MS, if they take long - a clip on a cloud
  // drive), or another's opened.
  if (openedFirst) openedFirst(); // the one opened before: this one now
  userJob(Promise.race([
    Promise.all([playerReady(), loadEditor(name)]),
    new Promise((resolve) => setTimeout(resolve, OPEN_FIRST_MS)),
    new Promise((resolve) => { openedFirst = resolve; }),
  ]).catch(() => {}));
  renderDetails();
}

const OPEN_FIRST_MS = 10000;
let openedFirst = null; // ends the clip opened last's turn before the thumbnails

// Settles when the player can show its clip, or can't.
function playerReady() {
  return new Promise((resolve) => {
    const done = () => {
      player.removeEventListener("loadeddata", done);
      player.removeEventListener("error", done);
      resolve();
    };
    player.addEventListener("loadeddata", done);
    player.addEventListener("error", done);
  });
}

// Stops showing the selected clip and lets go of its files (before it's deleted).
function closeClip() {
  if (ed.name && ed.saveTimer) flushSave();
  ed.loadToken++;
  ed.name = null;
  ed.info = null;
  teardownAudio();
  teardownLayers();
  resetTail();
  player.pause();
  state.selected = null;
  for (const li of list.children) li.classList.remove("selected");
  renderDetails();
}

async function loadEditor(name) {
  const token = ++ed.loadToken;
  $("out-name").value = name.replace(/\.[^.]+$/, "");
  $("out-name-ext").textContent = (name.match(/\.[^.]+$/) || [""])[0];
  $("export-done").hidden = true; // that was another clip's export
  ed.name = null;
  ed.info = null;
  teardownAudio();
  teardownLayers();
  resetTail();
  renderDetails();
  let data;
  try {
    data = await api("api/project?name=" + encodeURIComponent(name));
  } catch (err) {
    if (token === ed.loadToken) {
      setStatus(err.message, true);
      renderDetails();
    }
    return;
  }
  if (token !== ed.loadToken) return;
  ed.name = name;
  ed.info = data.info;
  ed.tracks = data.project.tracks;
  ed.master_db = data.project.master_db || 0;
  loadKeep(data.project.keep);
  ed.crop = data.project.crop || null;
  ed.clip_start = data.project.clip_start || 0;
  ed.fade_in = data.project.fade_in || 0;
  ed.fade_out = data.project.fade_out || 0;
  ed.layers = data.project.layers || [];
  ed.inputs = data.inputs || null; // the keys etc. recorded with it (inputs.js)
  ed.inputs_overlay = data.project.inputs_overlay || null;
  ed.inputsPanel = false;
  ed.captions = data.project.captions || null; // captions.js
  ed.captionCue = null;
  captionsChanged();
  ed.overlayCustom = false; // inputs.js: Position stays Custom once picked
  ed.library = Object.fromEntries((data.assets || []).map((asset) => [asset.id, asset]));
  ed.item = null;
  ed.showAssets = false;
  // Added tracks only show in Multi-track mode - don't hide this clip's.
  ed.editor = data.editor || ed.editor;
  ed.mode = ed.layers.length || ed.clip_start ? "multi" : loadMode(ed.editor.open_in);
  ed.canCrop = !!data.can_crop;
  ed.canLayer = !!data.can_layer;
  ed.discord = data.discord;
  ed.custom = data.custom;
  ed.missing = data.missing || [];
  ed.canLevel = !!data.can_level;
  ed.canGate = !!data.can_gate;
  ed.gateDefault = data.gate_default_db ?? -60;
  ed.gatePresets = {}; // track index -> "pending" | {noise_db, speech_db, presets} | {error}
  ed.fx = null;
  ed.canChannels = !!data.can_channels;
  ed.peaks = {};
  ed.selection = null;
  ed.region = null;
  ed.solo = new Set();
  ed.showUnused = false;
  ed.history = [];
  ed.future = [];
  ed.pending = null;
  // Muted with no say as to who by: an edit from before there was one.
  const muted = ed.tracks.some((t) => (t.index === 0 || t.index === DESKTOP) && t.muted);
  ed.sources = data.project.sources || (muted ? "chosen" : "auto");
  syncSources();
  setupAudio(name);
  renderDetails();
  for (const track of ed.info.tracks) loadPeaks(name, track.index, token);
}

// What a track's preview audio and waveform are made with: its Level and
// noise gate (the server renders them; Mono is done here).
function effectsQuery(track) {
  const params = [];
  if (track.level) params.push("level=1");
  if (preLevelDb(track)) params.push(`vol=${preLevelDb(track)}`);
  if (track.gate_db != null) params.push(`gate=${track.gate_db}`);
  return params.length ? `?${params.join("&")}` : "";
}

function trackPath(kind, index, name) {
  return `${kind}/${index}/${encodeURIComponent(name)}${effectsQuery(trackOf(index))}`;
}

async function loadPeaks(name, index, token) {
  const wanted = effectsQuery(trackOf(index));
  try {
    const data = await api(trackPath("peaks", index, name));
    if (token !== ed.loadToken || effectsQuery(trackOf(index)) !== wanted) return;
    ed.peaks[index] = data;
    drawWaveform(index);
  } catch (err) {
    /* no waveform - the lane still works */
  }
}

function renderDetails() {
  // The clip list is re-fetched every few seconds and calls this each time; the
  // redraw replaces the sliders and lanes, which would drop a drag in progress.
  // The next refresh catches up.
  if (document.body.classList.contains("dragging-slider") || document.body.classList.contains("dragging")) return;
  const clip = selectedClip();
  const ready = !!(clip && ed.info && ed.name === clip.name);
  $("editor").hidden = !ready;
  $("splitter").hidden = !ready;
  $("meter").hidden = !ready || !audio.out;
  renderMaster();
  $("no-selection").hidden = !!clip;
  $("stage").hidden = !clip;
  if (typeof renderCrop === "function") renderCrop(); // view.js
  $("out-name-wrap").hidden = !clip;
  $("clip-meta").textContent = clip
    ? [formatWhen(clip.mtime), formatDuration(clip.duration), formatSize(clip.size)].filter(Boolean).join(" · ")
    : "";
  if (!clip) {
    player.removeAttribute("src");
    player.load();
  }
  renderToolbar();
  if (ready) {
    renderTimeline();
    renderPanel();
    renderExportBar();
    renderEditorButtons();
    if (captionsSidebarFor() !== ed.name) renderCaptionsSidebar(); // captions.js: another clip's open
  }
}

function renderToolbar() {
  const ready = !!ed.info;
  $("undo").disabled = !ready || !ed.history.length;
  $("redo").disabled = !ready || !ed.future.length;
  $("reset").disabled = !ready || isUnedited();
}

// Nothing changed - in one track, or (no index) in the whole clip.
function isUnedited(index) {
  // The Full Editor's own choice of sub-tracks isn't an edit.
  const auto = (t) => ed.sources === "auto" && (t.index === 0 || t.index === DESKTOP);
  const plain = (t) => !t.volume_db && !t.offset && !hasEffects(t) && (!t.muted || auto(t)) && !t.regions.length &&
    !t.fade_in && !t.fade_out;
  if (index !== undefined) return plain(trackOf(index));
  const [start, end] = ed.trim;
  return start <= 0.001 && Math.abs(end - defaultEnd()) <= 0.001 && !ed.cuts.length && !ed.crop &&
    !ed.layers.length && !ed.clip_start && !ed.fade_in && !ed.fade_out && !ed.captions && ed.tracks.every(plain);
}

function resetEdits() {
  change(() => {
    ed.trim = [0, defaultEnd()];
    ed.cuts = [];
    ed.crop = null;
    ed.tracks = ed.tracks.map((t) => ({ index: t.index, volume_db: 0, offset: 0, muted: false, level: false,
      gate_db: null, mono: false, fade_in: 0, fade_out: 0, regions: [] }));
    ed.layers = [];
    ed.clip_start = 0;
    ed.fade_in = 0;
    ed.fade_out = 0;
    ed.item = null;
    ed.selection = null;
    ed.sources = "auto";
    ed.captions = null;
    ed.captionCue = null;
    syncSources();
  });
}

// ---------------------------------------------------------------------------
// Timeline
// ---------------------------------------------------------------------------

const timeline = $("timeline");

function pct(seconds) {
  return `${(clamp(seconds, 0, duration()) / (duration() || 1)) * 100}%`;
}

function placeSpan(node, start, end) {
  node.style.left = pct(start);
  node.style.width = `calc(${pct(end)} - ${pct(start)})`;
}

// Every lane spans the same x range; the timeline is redrawn during drags,
// so this always measures the lanes on the page now.
function laneRect() {
  const lane = timeline.querySelector(".lane");
  return lane ? lane.getBoundingClientRect() : { left: 0, width: 1 };
}

function laneTime(clientX) {
  const rect = laneRect();
  return clamp((clientX - rect.left) / (rect.width || 1), 0, 1) * duration();
}

function secondsPerPixel() {
  return duration() / (laneRect().width || 1);
}

// "Track-5" (older clips: "Track 5 (unused)"): an app slot no app played
// sound on during the clip.
function isUnused(index) {
  return /^Track-\d+$|\(unused\)$/.test(trackTitle(index)) && isUnedited(index);
}

function shownTracks() {
  if (ed.mode === "trim") return ed.info.tracks.slice(0, 1); // the Mix
  return ed.info.tracks.filter((t) => ed.showUnused || !isUnused(t.index));
}

function renderTimeline() {
  if (!ed.info) return;
  const shown = shownTracks();
  const multi = ed.mode === "multi";
  // The top video track first, as it sits over the ones below it.
  const added = (kind) => (multi ? ed.layers.filter((l) => l.kind === kind).map(layerRow) : []);
  timeline.replaceChildren(scrubRow(), ...added("video").reverse(), ...captionsRows(), ...inputsRows(), videoRow(),
    ...shown.map((t) => audioRow(t.index)), ...added("audio"), ...(multi ? [addAudioRow()] : []));
  for (const track of shown) drawWaveform(track.index);
  drawItemWaves();
  syncEffects();
  renderModeBar();
  const hidden = ed.info.tracks.length - shown.length;
  const toggle = $("toggle-unused");
  toggle.hidden = !multi || (!hidden && !ed.showUnused);
  toggle.textContent = ed.showUnused ? "Hide unused tracks" : `Show ${hidden} unused track${hidden === 1 ? "" : "s"}`;
  updatePlayheads();
  $("kept-length").textContent = `Export length ${formatTime(keptLength())}`;
  applyEditorHeight(); // the tracks' height may have changed
}

function removedSpans() {
  const spans = [];
  if (ed.trim[0] > 0) spans.push({ start: 0, end: ed.trim[0], kind: "trimmed" });
  if (ed.trim[1] < duration()) spans.push({ start: ed.trim[1], end: duration(), kind: "trimmed" });
  ed.cuts.forEach(([start, end], index) => spans.push({ start, end, kind: "cut", index }));
  return spans;
}

function addRemoved(lane, interactive) {
  for (const span of removedSpans()) {
    const node = el("div", `removed ${span.kind}`);
    placeSpan(node, span.start, span.end);
    if (interactive && span.kind === "cut") {
      const restoreBtn = el("button", "restore", "↺");
      restoreBtn.title = "Put this section back";
      restoreBtn.addEventListener("pointerdown", (e) => e.stopPropagation());
      restoreBtn.addEventListener("click", () => change(() => ed.cuts.splice(span.index, 1)));
      node.append(restoreBtn);
    }
    lane.append(node);
  }
}

function addSelection(lane, track) {
  const sel = ed.selection;
  if (!sel || sel.track !== track) return;
  const node = el("div", "selection");
  if (sel.channel != null) node.classList.add(`ch-${sel.channel}`);
  placeSpan(node, sel.start, sel.end);
  lane.append(node);
}

function rulerTicks(lane) {
  const width = timeline.getBoundingClientRect().width || 800;
  const steps = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300];
  const step = steps.find((s) => (s / (duration() || 1)) * width >= 70) || 600;
  for (let t = 0; t <= duration() + 1e-6; t += step) {
    const tick = el("span", "tick", formatDuration(t));
    tick.style.left = pct(t);
    lane.append(tick);
  }
}

// A thin lane above the clip with a playhead knob: click or drag anywhere
// on it to move the playhead (playback carries on from where it's let go).
function scrubRow() {
  const row = el("div", "row scrub-row");
  const lane = el("div", "lane scrub-lane");
  lane.title = "Drag to move the playhead";
  lane.append(el("div", "playhead scrub-head"));
  lane.addEventListener("pointerdown", dragPlayhead);
  const head = el("div", "row-head");
  if (ed.mode === "multi") head.append(addVideoButton());
  row.append(head, lane);
  return row;
}

function dragPlayhead(e) {
  if (e.button !== 0) return;
  e.preventDefault();
  const wasPlaying = isPlaying();
  if (wasPlaying) pausePlayback();
  scrub.head = laneTime(e.clientX);
  seek(scrub.head);
  trackPointer(e, (ev) => scrubSeek(laneTime(ev.clientX)), () => {
    scrub.target = null;
    scrub.head = null;
    updatePlayheads();
    if (wasPlaying) togglePlay();
  });
}

// Setting currentTime on every pointermove makes the browser drop each seek
// that's still decoding when the next one lands, so few frames ever show.
// Keep one seek in flight and always send the latest target when it finishes.
const scrub = { target: null, head: null }; // head: where the pointer is, while dragging
player.addEventListener("seeked", () => {
  if (scrub.target === null) return;
  const t = scrub.target;
  scrub.target = null;
  player.currentTime = clamp(t - ed.clip_start, 0, clipLength());
});

function scrubSeek(t) {
  scrub.head = t;
  updatePlayheads();
  if (player.seeking && !outsideClip(t)) {
    scrub.target = t;
  } else {
    seek(t);
  }
}

function videoRow() {
  const row = el("div", "row video-row");
  const head = el("div", "row-head");
  head.append(el("strong", null, "Clip Video"));
  if (ed.mode === "multi") head.append(clipStartLine());
  const at = mark();
  if (at !== null) head.append(extraToggle(at));
  const lane = el("div", "lane video-lane");
  rulerTicks(lane);
  addRemoved(lane, true);
  addSelection(lane, null);
  if (ed.canLayer) addLaneFades(lane, ed);
  if (ed.mode === "multi" && ed.canLayer) lane.append(clipBar());
  if (at !== null) {
    const line = el("div", "hotkey-mark");
    line.style.left = pct(at);
    line.title = "Clip hotkey pressed - the seconds after it are the post-clip ones";
    lane.append(line);
  }
  for (const which of [0, 1]) {
    const handle = el("div", `handle ${which ? "end" : "start"}`);
    handle.title = which ? "Drag to trim the end (O)" : "Drag to trim the start (I)";
    handle.style.left = pct(ed.trim[which]);
    handle.addEventListener("pointerdown", (e) => dragTrim(e, which));
    lane.append(handle);
  }
  lane.append(el("div", "playhead"));
  lane.addEventListener("pointerdown", (e) => laneDown(e, null));
  row.append(head, lane);
  return row;
}

function trackOf(index) {
  return ed.tracks.find((t) => t.index === index);
}

function isMaster(index) {
  return ed.info.split && index === 0;
}

const SUB_MIX = [1, 2]; // a split clip's Mix is recorded from Mic + Desktop

// The tracks a split clip's track is recorded inside: Mic and Desktop are
// in the Mix, an app is in Desktop (and so in the Mix).
function containers(index) {
  if (index === 0) return [];
  return SUB_MIX.includes(index) ? [0] : [2, 0];
}

// What plays, and so what's exported - clip_edit.mix_inputs(): the soloed
// tracks, else every unmuted track whose containers are all muted (nothing
// is heard twice). A plain clip's mix is its first track.
function mixInputs() {
  if (ed.solo.size) return [...ed.solo].sort((a, b) => a - b);
  if (!ed.info.split) return ed.info.tracks.length ? [ed.info.tracks[0].index] : [];
  const heard = ed.tracks.filter((t) => !t.muted && containers(t.index).every((c) => trackOf(c).muted));
  return heard.length ? heard.map((t) => t.index) : [0];
}

// A sub-track's edits that change how it sounds (a mute just takes it out).
function hasSoundEdits(t) {
  return !!(t.volume_db || t.offset || hasEffects(t) || t.regions.length || t.fade_in || t.fade_out);
}

// Edited sub-tracks that aren't heard or in the exported mix because the
// track they're recorded inside is used instead: the Mix track, or (for an
// app) the Desktop Mix. One warning per covering track.
function coveredWarnings() {
  if (!ed.info || !ed.info.split || ed.solo.size) return [];
  const covered = new Map(); // covering track index -> edited track titles
  for (const t of ed.tracks) {
    if (t.index === 0 || t.muted || !hasSoundEdits(t)) continue;
    const over = [...containers(t.index)].reverse().find((c) => !trackOf(c).muted); // the outermost one heard
    if (over === undefined) continue;
    covered.set(over, [...(covered.get(over) || []), trackTitle(t.index)]);
  }
  return [...covered].map(([over, titles]) => {
    const names = titles.length > 1 ? `${titles.slice(0, -1).join(", ")} and ${titles.at(-1)} have` : `${titles[0]} has`;
    if (ed.mode === "trim") return `${names} edits that Trim doesn't play or export - it uses the recorded Mix.`;
    return over === 0
      ? `${names} edits that aren't played or exported while the Mix track is used - pick Sub-tracks.`
      : `${names} edits that aren't played or exported while the Desktop Mix is used - pick App Tracks.`;
  });
}

// Not heard - and not exported - right now (it's still its own .mkv track).
function outOfMix(index) {
  return !mixInputs().includes(index);
}

// The Mix lane's mute, as a choice: the recorded Mix track, or the
// separately edited Mic and Desktop (or their apps - see mixInputs()).
function mixSourceLine() {
  const line = el("div", "shift-line");
  line.append(el("span", "small muted", "Use"));
  for (const [value, label, title] of [
    [false, "Mix track", "Play and export the recorded Mix track - Mic, Desktop and the apps are left out"],
    [true, "Sub-tracks", "Play and export Mic + Desktop - or, with Desktop muted, Mic + each app. The Mix track is left out."],
  ]) {
    const button = el("button", "toggle", label);
    button.title = title;
    button.setAttribute("aria-pressed", String(trackOf(0).muted === value));
    button.addEventListener("click", () => chooseSources(() => { trackOf(0).muted = value; }));
    line.append(button);
  }
  return line;
}

// Desktop's mute, as a choice, when the clip has app tracks: the recorded
// Desktop mix, or the apps that were recorded inside it (see mixInputs()).
const DESKTOP = 2;
function hasAppTracks() {
  return ed.tracks.some((t) => t.index > DESKTOP);
}

function desktopSourceLine() {
  const line = el("div", "shift-line");
  line.append(el("span", "small muted", "Use"));
  for (const [value, label, title] of [
    [false, "Desktop Mix", "Play and export the recorded Desktop track - the apps are left out"],
    [true, "App Tracks", "Play and export each app's own track instead of the Desktop track"],
  ]) {
    const button = el("button", "toggle", label);
    button.title = title;
    // Desktop's choice only matters while the Mix track is off (Sub-tracks):
    // with the Mix track on, neither is selected, and picking one turns the
    // Mix track off so the choice is what's heard.
    button.setAttribute("aria-pressed", String(trackOf(0).muted && trackOf(DESKTOP).muted === value));
    button.addEventListener("click", () => chooseSources(() => {
      trackOf(0).muted = true;
      trackOf(DESKTOP).muted = value;
    }));
    line.append(button);
  }
  return line;
}

function audioRow(index) {
  const track = trackOf(index);
  const row = el("div", "row audio-row");
  row.classList.toggle("muted-track", track.muted || outOfMix(index));
  const head = el("div", "row-head");
  const titleLine = el("div", "title-line");
  const title = el("strong", null, isMaster(index) ? "Mix" : trackTitle(index));
  titleLine.append(title);
  // The Mix lane's mute is its Mix track / Sub-tracks choice, and it has no solo;
  // Desktop's, with app tracks, is its Desktop Mix / App Tracks choice.
  const desktopChoice = ed.info.split && index === DESKTOP && hasAppTracks();
  // Left for its sub-tracks: nothing of it to edit, just the way back.
  if (ed.mode === "multi" && track.muted && (isMaster(index) || desktopChoice)) {
    row.classList.add("collapsed-row");
    head.append(titleLine, isMaster(index) ? mixSourceLine() : desktopSourceLine());
    row.append(head, el("div"));
    return row;
  }
  if (isMaster(index)) {
    head.title = "Mic + Desktop, as recorded.";
  } else if (outOfMix(index) && !track.muted && !ed.solo.size) {
    const container = index >= 3 && !trackOf(0).muted ? "Mix" : index >= 3 ? "Desktop" : "Mix";
    head.title = `Not heard or exported while ${container} is on - it's already in it. ` +
      "Changes here still apply to this track in the .mkv export.";
  }
  const mute = el("button", "toggle", "M");
  mute.title = "Mute this track";
  mute.setAttribute("aria-pressed", String(track.muted));
  mute.addEventListener("click", () => (index === DESKTOP ? chooseSources : change)(() => {
    track.muted = !track.muted;
  }));
  const solo = el("button", "toggle", "S");
  solo.title = "Play - and export - only the soloed tracks";
  solo.setAttribute("aria-pressed", String(ed.solo.has(index)));
  solo.addEventListener("click", () => {
    if (ed.solo.has(index)) ed.solo.delete(index);
    else ed.solo.add(index);
    renderTimeline();
    renderExportBar();
  });
  if (!isMaster(index)) titleLine.append(...(desktopChoice ? [solo] : [mute, solo]));
  // Mono, Noise gate and Level: set in the panel below the timeline (renderFx),
  // so the track's row keeps its height.
  const fx = el("button", "toggle", "FX");
  fx.setAttribute("aria-pressed", String(hasEffects(track)));
  fx.classList.toggle("open", ed.fx === index);
  fx.title = `Effects: ${effectNames(track, index).join(", ") ||
    (isStereo(index) ? "Mono, " : "") + "Noise gate, Level Out Audio"}`;
  fx.addEventListener("click", () => {
    ed.fx = ed.fx === index ? null : index;
    ed.selection = null;
    ed.region = null;
    renderTimeline();
    renderPanel();
  });
  titleLine.append(fx);

  const volume = el("label", "slider-line");
  const slider = el("input");
  slider.type = "range";
  slider.min = MIN_SLIDER_DB;
  slider.max = MAX_DB;
  slider.step = 0.5;
  slider.value = dbToSlider(track.volume_db);
  const value = el("span", "small mono", formatDb(track.volume_db));
  slider.addEventListener("input", () => {
    beginEdit();
    track.volume_db = sliderToDb(slider.value);
    value.textContent = formatDb(track.volume_db);
    drawWaveform(index);
    scheduleSave();
  });
  slider.addEventListener("change", endEdit);
  resetOnDoubleClick(slider, 0);
  slider.title = "Volume of the whole track (double-click: 0 dB)";
  volume.append(el("span", "small muted", "Vol"), slider, value);
  head.append(titleLine, volume);

  // Mic and Desktop come from OBS, in step with the Mix: only apps can be shifted.
  const fromObs = ed.info.split && index > 0 && index <= DESKTOP;
  if (isMaster(index)) {
    if (ed.mode === "multi" || track.muted) head.append(mixSourceLine());
  } else if (desktopChoice) {
    head.append(desktopSourceLine());
  } else if (!fromObs) {
    const shift = el("div", "shift-line");
    const grip = el("span", "grip", "⇔");
    grip.title = "Drag to shift this track earlier or later";
    grip.addEventListener("pointerdown", (e) => dragShift(e, index));
    const minus = el("button", "nudge", "−");
    const plus = el("button", "nudge", "+");
    minus.title = plus.title = `Shift by ${NUDGE_MS} ms (Shift-click: 100 ms)`;
    minus.addEventListener("click", (e) => nudge(index, e.shiftKey ? -100 : -NUDGE_MS));
    plus.addEventListener("click", (e) => nudge(index, e.shiftKey ? 100 : NUDGE_MS));
    const ms = el("span", "small mono shift-value", `${Math.round(track.offset * 1000)} ms`);
    shift.append(el("span", "small muted", "Shift"), grip, minus, ms, plus);
    head.append(shift);
  }

  const lane = el("div", "lane audio-lane");
  lane.dataset.track = index;
  lane.classList.toggle("stereo", showsChannels(index));
  const canvas = el("canvas", "wave");
  lane.append(canvas);
  addRemoved(lane, false);
  track.regions.forEach((region, regionIndex) => {
    const node = el("div", "region", formatDb(region.db));
    node.classList.toggle("boost", region.db > 0);
    if (region.channel != null) node.classList.add(`ch-${region.channel}`);
    node.classList.toggle("active", !!ed.region && ed.region.track === index && ed.region.index === regionIndex);
    placeSpan(node, region.start, region.end);
    node.title = region.channel != null
      ? `Click to change this volume change (${CHANNEL_NAMES[region.channel]} channel only)`
      : "Click to change this volume change";
    node.addEventListener("pointerdown", (e) => {
      e.stopPropagation();
      ed.region = { track: index, index: regionIndex };
      ed.selection = null;
      renderTimeline();
      renderPanel();
    });
    lane.append(node);
  });
  addSelection(lane, index);
  addLaneFades(lane, track);
  lane.append(el("div", "playhead"));
  lane.addEventListener("pointerdown", (e) => laneDown(e, index));
  row.append(head, lane);
  return row;
}

function drawWaveform(index) {
  const lane = timeline.querySelector(`.audio-lane[data-track="${index}"]`);
  const canvas = lane && lane.querySelector("canvas");
  const data = ed.peaks[index];
  if (!canvas || !data) return;
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(1, Math.round(canvas.clientWidth * ratio));
  const height = Math.max(1, Math.round(canvas.clientHeight * ratio));
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--wave").trim() || "#6c9bc7";
  const offset = trackOf(index).offset + ed.clip_start;
  const perPixel = duration() / width;
  // Stereo: left on top, right below; mono (or "Mono" on): one, combined.
  const rows = showsChannels(index) && data.channels ? data.channels : [data.peaks];
  const rowHeight = height / rows.length;
  // In dB (full height is 0 dBFS, empty WAVE_RANGE_DB below), as it will
  // sound: with the track's volume, volume changes and mute - so quiet
  // noise, and what Level Out Audio and the noise gate do to it, show up.
  const track = trackOf(index);
  const full = data.scale || 255;
  rows.forEach((peaks, row) => {
    const mid = rowHeight * (row + 0.5);
    for (let x = 0; x < width; x++) {
      const t = (x + 0.5) * perPixel;
      const from = Math.floor((x * perPixel - offset) * data.per_second);
      const to = Math.max(from + 1, Math.floor(((x + 1) * perPixel - offset) * data.per_second));
      let peak = 0;
      for (let i = Math.max(0, from); i < Math.min(peaks.length, to); i++) peak = Math.max(peak, peaks[i]);
      const gain = rows.length === 2 ? gainAt(track, t, row) : Math.max(gainAt(track, t, 0), gainAt(track, t, 1));
      const level = (peak / full) * gain;
      if (level <= 0) continue;
      const fraction = clamp(1 + (20 * Math.log10(level)) / WAVE_RANGE_DB, 0, 1);
      const h = fraction * (rowHeight - 2);
      if (h >= 0.5) ctx.fillRect(x, mid - h / 2, 1, h);
    }
  });
  if (rows.length === 2) {
    ctx.save();
    ctx.globalAlpha = 0.6;
    ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--muted").trim() || "#888";
    ctx.fillRect(0, Math.round(rowHeight), width, Math.max(1, Math.round(ratio)));
    ctx.font = `${Math.round(10 * ratio)}px sans-serif`;
    ctx.textBaseline = "top";
    // On a small patch of the lane colour, so they show over the waveform.
    for (const [label, top] of [["L", 0], ["R", rowHeight]]) {
      ctx.globalAlpha = 0.85;
      ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--lane").trim() || "#eee";
      ctx.fillRect(1 * ratio, top + 1 * ratio, 11 * ratio, 12 * ratio);
      ctx.globalAlpha = 1;
      ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--muted").trim() || "#888";
      ctx.fillText(label, 3 * ratio, top + 2 * ratio);
    }
    ctx.restore();
  }
}

// Whether a track's lane shows (and lets you Alt-select) left and right apart.
function showsChannels(index) {
  return isStereo(index) && !trackOf(index).mono;
}

window.addEventListener("resize", () => {
  if (ed.info) renderTimeline();
});

// --- Pointer interactions ----------------------------------------------------

// Follows a drag on the whole document - the element it started on may be
// replaced by a redraw before it ends.
function trackPointer(e, onMove, onUp) {
  const id = e.pointerId;
  const move = (ev) => {
    if (ev.pointerId === id) onMove(ev);
  };
  const up = (ev) => {
    if (ev.pointerId !== id) return;
    document.removeEventListener("pointermove", move);
    document.removeEventListener("pointerup", up);
    document.removeEventListener("pointercancel", up);
    document.body.classList.remove("dragging");
    onUp(ev);
  };
  document.body.classList.add("dragging");
  document.addEventListener("pointermove", move);
  document.addEventListener("pointerup", up);
  document.addEventListener("pointercancel", up);
}

// Click: move the playhead. Drag: select a range on this lane - with Alt,
// on a stereo track, just the channel (left on top, right below) it starts on.
function laneDown(e, track) {
  if (e.button !== 0) return;
  e.preventDefault();
  const startX = e.clientX;
  const anchor = laneTime(e.clientX);
  let channel = null;
  if (e.altKey && track !== null && ed.canChannels && showsChannels(track)) {
    const rect = e.currentTarget.getBoundingClientRect();
    channel = e.clientY - rect.top < rect.height / 2 ? 0 : 1;
  }
  let dragging = false;
  trackPointer(e, (ev) => {
    if (!dragging && Math.abs(ev.clientX - startX) < DRAG_THRESHOLD_PX) return;
    dragging = true;
    const t = laneTime(ev.clientX);
    ed.selection = { start: Math.min(anchor, t), end: Math.max(anchor, t), track, channel };
    ed.region = null;
    ed.item = null;
    renderTimeline();
  }, () => {
    if (!dragging) {
      ed.selection = null;
      ed.region = null;
      ed.item = null;
      seek(anchor);
      renderTimeline();
    } else if (ed.selection.end - ed.selection.start < MIN_SPAN) {
      ed.selection = null;
      renderTimeline();
    }
    renderPanel();
  });
}

// "Include extra Ns": the clip's end at the end of the post-clip seconds, or
// back on the press.
function extraToggle(at) {
  const included = ed.trim[1] > at + 0.001;
  const button = el("button", "toggle", `Include extra ${Math.round(clipEnd() - at)}s`);
  button.setAttribute("aria-pressed", String(included));
  button.title = included ? "End the clip at the hotkey press" : "Keep the seconds recorded after the hotkey press";
  button.addEventListener("click", () => change(() => {
    ed.trim[1] = included ? Math.max(at, ed.trim[0] + MIN_SPAN) : clipEnd();
    ed.cuts = ed.cuts.filter(([start]) => start < ed.trim[1]);
  }));
  const line = el("div", "title-line");
  line.append(button);
  return line;
}

function dragTrim(e, which) {
  if (e.button !== 0) return;
  e.preventDefault();
  e.stopPropagation();
  beginEdit();
  trackPointer(e, (ev) => {
    const t = laneTime(ev.clientX);
    if (which === 0) ed.trim[0] = clamp(t, 0, ed.trim[1] - MIN_SPAN);
    else {
      const at = mark();
      const snapped = at !== null && Math.abs(t - at) <= MARK_SNAP_PX * secondsPerPixel() ? at : t;
      ed.trim[1] = clamp(snapped, ed.trim[0] + MIN_SPAN, duration());
    }
    seek(ed.trim[which]);
    renderTimeline();
  }, endEdit);
}

function dragShift(e, index) {
  if (e.button !== 0) return;
  e.preventDefault();
  const track = trackOf(index);
  const startX = e.clientX;
  const startOffset = track.offset;
  const perPx = secondsPerPixel();
  beginEdit();
  trackPointer(e, (ev) => {
    track.offset = Math.round(clamp(startOffset + (ev.clientX - startX) * perPx, -30, 30) * 1000) / 1000;
    const row = timeline.querySelector(`.audio-lane[data-track="${index}"]`).parentElement;
    row.querySelector(".shift-value").textContent = `${Math.round(track.offset * 1000)} ms`;
    drawWaveform(index);
  }, endEdit);
}

function nudge(index, ms) {
  change(() => {
    const track = trackOf(index);
    track.offset = Math.round(clamp(track.offset + ms / 1000, -30, 30) * 1000) / 1000;
  });
}

// --- Actions on the selection --------------------------------------------------

function removeSelection() {
  const sel = ed.selection;
  if (!sel) return;
  change(() => {
    ed.cuts.push([sel.start, sel.end]);
    ed.cuts = mergeRanges(ed.cuts);
    ed.selection = null;
  });
}

function trimToSelection() {
  const sel = ed.selection;
  if (!sel) return;
  change(() => {
    ed.trim = [sel.start, sel.end];
    ed.cuts = ed.cuts.filter(([a, b]) => b > sel.start && a < sel.end);
    ed.selection = null;
  });
  seek(ed.trim[0]);
}

function mergeRanges(ranges) {
  const sorted = ranges.map((r) => [...r]).sort((a, b) => a[0] - b[0]);
  const merged = [];
  for (const [a, b] of sorted) {
    if (merged.length && a <= merged[merged.length - 1][1]) {
      merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], b);
    } else {
      merged.push([a, b]);
    }
  }
  return merged;
}

function activeRegion() {
  if (!ed.region) return null;
  const track = trackOf(ed.region.track);
  return (track && track.regions[ed.region.index]) || null;
}

// A volume slider for the selected range of a track: the first move makes
// the volume change, later ones adjust it.
function setRangeVolume(db) {
  beginEdit();
  let region = activeRegion();
  if (!region) {
    const sel = ed.selection;
    if (!sel || sel.track === null) return;
    const track = trackOf(sel.track);
    region = { start: sel.start, end: sel.end, db, channel: sel.channel ?? null };
    track.regions.push(region);
    track.regions.sort((a, b) => a.start - b.start);
    ed.region = { track: sel.track, index: track.regions.indexOf(region) };
    ed.selection = null;
  }
  region.db = db;
  renderTimeline();
  scheduleSave();
}

function deleteRegion() {
  const region = activeRegion();
  if (!region) return;
  change(() => {
    const track = trackOf(ed.region.track);
    track.regions.splice(ed.region.index, 1);
    ed.region = null;
  });
}

function renderPanel() {
  const panel = $("panel");
  const sel = ed.selection;
  const region = activeRegion();
  const found = ed.item ? findItem(ed.item) : null;
  panel.replaceChildren();
  if (sel || region || found) ed.inputsPanel = false;
  if (sel || region) ed.fx = null; // a selection takes the panel over
  if (ed.inputsPanel && !ed.inputs) ed.inputsPanel = false;
  panel.hidden = !ed.info || (!sel && !region && ed.fx === null && !found && !ed.showAssets && !ed.inputsPanel);
  if (panel.hidden) return;
  if (found) {
    renderItemPanel(panel, found);
    return;
  }
  if (ed.showAssets) {
    renderAssetsPanel(panel);
    return;
  }
  if (ed.fx !== null) {
    renderFx(panel, ed.fx);
    return;
  }
  if (ed.inputsPanel) {
    renderInputsPanel(panel); // inputs.js
    return;
  }

  if (sel && sel.track === null) {
    panel.append(
      el("span", null, `Selected ${formatTime(sel.start)} – ${formatTime(sel.end)} `),
      el("span", "muted", `(${(sel.end - sel.start).toFixed(1)} s)`),
    );
    const remove = el("button", "primary", "Remove section");
    remove.title = "Cut this part out (Delete)";
    remove.addEventListener("click", removeSelection);
    const keepOnly = el("button", null, "Keep only this");
    keepOnly.title = "Trim the clip to this part";
    keepOnly.addEventListener("click", trimToSelection);
    panel.append(remove, keepOnly, closeButton());
    return;
  }

  const start = region ? region.start : sel.start;
  const end = region ? region.end : sel.end;
  const index = region ? ed.region.track : sel.track;
  const db = region ? region.db : 0;
  const channel = region ? region.channel : sel.channel;
  const side = channel != null ? ` (${CHANNEL_NAMES[channel]})` : "";
  panel.append(el("span", null,
    `${isMaster(index) ? "Mix" : trackTitle(index)}${side} ${formatTime(start)} – ${formatTime(end)}`));
  const slider = el("input");
  slider.type = "range";
  slider.min = MIN_SLIDER_DB;
  slider.max = MAX_DB;
  slider.step = 0.5;
  slider.value = dbToSlider(db);
  slider.className = "wide";
  const value = el("span", "mono", formatDb(db));
  slider.addEventListener("input", () => {
    const newDb = sliderToDb(slider.value);
    value.textContent = formatDb(newDb);
    setRangeVolume(newDb);
  });
  slider.addEventListener("change", () => {
    endEdit();
  });
  resetOnDoubleClick(slider, 0);
  const mute = el("button", null, "Mute section");
  mute.addEventListener("click", () => {
    setRangeVolume(MUTE_DB);
    endEdit();
  });
  panel.append(el("span", "muted", "Volume"), slider, value, mute);
  if (region) {
    const remove = el("button", null, "Remove change");
    remove.addEventListener("click", deleteRegion);
    panel.append(remove);
  }
  panel.append(closeButton());
}

// A track's effects, in the panel: for a stereo track, Mono; Noise gate
// (with its threshold); and Level.
function renderFx(panel, index) {
  const track = trackOf(index);
  panel.append(el("strong", null, `${isMaster(index) ? "Mix" : trackTitle(index)} effects`));

  const check = (label, checked, enabled, title, onToggle) => {
    const wrap = el("label", "fx-option");
    const box = el("input");
    box.type = "checkbox";
    box.checked = checked;
    box.disabled = !enabled;
    box.addEventListener("change", () => onToggle(box.checked));
    wrap.title = title;
    wrap.append(box, document.createTextNode(label));
    return wrap;
  };
  const update = "its ffmpeg is too old - update ClipEm";
  if (isStereo(index)) {
    panel.append(check("Mono", !!track.mono, ed.canChannels,
      ed.canChannels ? "Combine left and right into one channel, played on both sides"
        : `Can't make tracks mono: ${update}`,
      (on) => change(() => { track.mono = on; })));
  }

  // The gate's threshold comes from this track's own noise floor and speech
  // level (measured by the server), as Light / Normal / Strong.
  const gateOn = track.gate_db != null;
  const presets = ed.gatePresets[index];
  const normal = presets && presets !== "pending" && !presets.error ? presets.presets.normal : ed.gateDefault;
  panel.append(check("Noise gate", gateOn, ed.canGate,
    ed.canGate ? "Turn down background noise (hiss, hum, keyboard) in the quiet moments " +
      "between words" : `Can't gate audio: ${update}`,
    (on) => change(() => { track.gate_db = on ? normal : null; })));
  const strength = el("select");
  strength.title = "How much counts as noise. Stronger cuts more of it - and, too strong, the " +
    "ends of quiet words.";
  strength.disabled = !gateOn || !ed.canGate || !presets || presets === "pending";
  const options = presets && presets !== "pending" && !presets.error
    ? Object.entries(presets.presets).map(([name, db]) => [db, `${name[0].toUpperCase()}${name.slice(1)} (${db} dB)`])
    : [[ed.gateDefault, presets === "pending" ? "Measuring..." : `${ed.gateDefault} dB`]];
  if (gateOn && !options.some(([db]) => db === track.gate_db)) options.push([track.gate_db, `${track.gate_db} dB`]);
  for (const [db, label] of options) {
    const option = el("option", null, label);
    option.value = String(db);
    strength.append(option);
  }
  strength.value = String(gateOn ? track.gate_db : normal);
  strength.addEventListener("change", () => change(() => { track.gate_db = Number(strength.value); }));
  panel.append(strength);
  if (presets === undefined) loadGatePresets(index);

  panel.append(check("Level Out Audio", !!track.level, ed.canLevel,
    ed.canLevel ? "Even out the volume: quiet parts up, loud peaks down, to about -14 LUFS - " +
      "the usual level for videos on Discord and the web" : `Can't level audio: ${update}`,
    (on) => change(() => { track.level = on; })));
  panel.append(closeButton());
}

async function loadGatePresets(index) {
  const name = ed.name;
  ed.gatePresets[index] = "pending";
  let result;
  try {
    result = await api(`gate/${index}/${encodeURIComponent(name)}`);
  } catch (err) {
    result = { error: err.message };
  }
  if (ed.name !== name) return;
  ed.gatePresets[index] = result;
  if (ed.fx === index) renderPanel();
}

function closeButton() {
  const close = el("button", null, "Done");
  close.addEventListener("click", () => {
    ed.selection = null;
    ed.region = null;
    ed.fx = null;
    ed.item = null;
    ed.showAssets = false;
    ed.inputsPanel = false;
    renderTimeline();
    renderPanel();
  });
  return close;
}

// ---------------------------------------------------------------------------
// Playback
// ---------------------------------------------------------------------------

// Before or past the clip (added items are there) there's no video to keep
// time: the playhead runs on its own, with the clip's picture hidden.
const tail = { at: null, playing: false, last: 0 };

function resetTail() {
  tail.at = null;
  tail.playing = false;
}

function position() {
  return tail.at ?? (player.currentTime || 0) + ed.clip_start;
}

function outsideClip(t) {
  return t < ed.clip_start || (t >= clipEnd() && duration() > clipEnd());
}

function isPlaying() {
  return tail.playing || !player.paused;
}

function pausePlayback() {
  tail.playing = false;
  player.pause();
}

function startTail(at) {
  player.pause();
  tail.at = at;
  tail.playing = true;
  tail.last = performance.now();
}

function seek(t) {
  const target = clamp(t, 0, duration());
  if (outsideClip(target)) {
    if (isPlaying()) startTail(target);
    else tail.at = target;
    player.currentTime = clamp(target - ed.clip_start, 0, clipLength());
  } else {
    const resume = tail.playing;
    resetTail();
    player.currentTime = target - ed.clip_start;
    if (resume) player.play().catch(() => {});
  }
  updatePlayheads();
}

function togglePlay() {
  if (!ed.info) return;
  if (!isPlaying()) {
    const keep = keepRanges();
    const end = keep.length ? keep[keep.length - 1][1] : duration();
    if (position() >= end - 0.05 || position() < ed.trim[0]) seek(ed.trim[0]);
    if (audio.ctx && audio.ctx.state === "suspended") audio.ctx.resume();
    if (tail.at !== null) startTail(tail.at);
    else player.play().catch((err) => setStatus(`Can't play: ${err.message}`, true));
  } else {
    pausePlayback();
  }
}

function updatePlayheads() {
  const t = scrub.head ?? position();
  for (const head of timeline.querySelectorAll(".playhead")) head.style.left = pct(t);
  $("time").textContent = `${formatTime(t)} / ${formatTime(duration())}`;
  $("play").innerHTML = isPlaying() ? "&#10074;&#10074;" : "&#9654;";
  $("play").setAttribute("aria-label", isPlaying() ? "Pause" : "Play");
}

// While playing: jump over what's cut, stop at the end.
function skipRemoved() {
  const t = position();
  const keep = keepRanges();
  if (!keep.length) return;
  if (keep.some(([a, b]) => t >= a - 0.02 && t < b)) return;
  const next = keep.find(([a]) => a > t);
  if (next) {
    seek(next[0]);
  } else {
    pausePlayback();
    seek(keep[keep.length - 1][1]);
  }
}

// The clip ran out with the timeline still going: carry on past it - and,
// reaching the clip from before it, hand over to the video.
function runTail() {
  if (!player.paused && duration() > clipEnd() && player.currentTime >= clipLength() - 0.03) startTail(clipEnd());
  if (!tail.playing) return;
  const now = performance.now();
  const before = tail.at;
  tail.at = Math.min(duration(), tail.at + (now - tail.last) / 1000);
  tail.last = now;
  if (before < ed.clip_start && tail.at >= ed.clip_start) seek(tail.at);
  else if (tail.at >= duration()) tail.playing = false;
}

player.addEventListener("ended", () => {
  if (duration() > clipEnd() && ed.trim[1] > clipEnd()) startTail(clipEnd());
});

// With Level Out Audio on, the track's volume goes before it (as
// clip_edit.pre_level_db): it's in the audio the server renders, not added here.
function preLevelDb(track) {
  return track.level && track.volume_db > MUTE_DB ? track.volume_db : 0;
}

// The gain on one output channel (0 left, 1 right) at t.
function gainAt(track, t, channel) {
  if (track.muted) return 0;
  // Level Out Audio on: the volume is already in the rendered audio.
  let gain = track.level && track.volume_db > MUTE_DB ? 1 : dbToGain(track.volume_db);
  gain *= fadeLevel(track, t, ed.trim[0], ed.trim[1]);
  for (const region of track.regions) {
    const here = region.channel == null || region.channel === channel;
    if (here && t >= region.start && t < region.end) gain *= dbToGain(region.db);
  }
  return gain;
}

// How much of each recorded channel goes to each side: [L->L, L->R, R->L,
// R->R]. Mono averages them onto both, as the export does; a one-channel
// recording plays on both.
function channelMatrix(index) {
  if (!isStereo(index)) return [1, 1, 0, 0];
  return trackOf(index).mono ? [0.5, 0.5, 0.5, 0.5] : [1, 0, 0, 1];
}

function audibleTracks() {
  return new Set(mixInputs());
}

function setupAudio(name) {
  teardownAudio();
  try {
    audio.ctx = audio.ctx || new AudioContext();
  } catch (err) {
    setStatus("This window can't play the tracks separately - preview is silent.", true);
    return;
  }
  if (!audio.out) setupOutput();
  for (const track of ed.info.tracks) {
    const media = new Audio();
    media.preload = "auto";
    const effects = effectsQuery(trackOf(track.index));
    media.src = trackPath("track", track.index, name);
    // source -> split -> [L->L, L->R, R->L, R->R] -> left/right gain -> merge:
    // each side has its own gain, for one-channel volume changes.
    const source = audio.ctx.createMediaElementSource(media);
    const split = audio.ctx.createChannelSplitter(2);
    const merge = audio.ctx.createChannelMerger(2);
    const sides = [0, 1].map((channel) => {
      const side = audio.ctx.createGain();
      side.channelCount = 1;
      side.channelCountMode = "explicit";
      side.gain.value = 0;
      side.connect(merge, 0, channel);
      return side;
    });
    const matrix = [[0, 0], [0, 1], [1, 0], [1, 1]].map(([from, to]) => {
      const gain = audio.ctx.createGain();
      split.connect(gain, from);
      gain.connect(sides[to]);
      return gain;
    });
    source.connect(split);
    merge.connect(audio.out);
    const node = { media, source, split, matrix, sides, merge, effects, mix: null };
    audio.nodes.set(track.index, node);
  }
}

// Level or the noise gate changed (or undone): play and draw that track as
// it now sounds. The server makes each version the first time it's asked.
function syncEffects() {
  if (!ed.name) return;
  for (const [index, node] of audio.nodes) {
    const effects = effectsQuery(trackOf(index));
    if (node.effects === effects) continue;
    node.effects = effects;
    node.media.pause();
    node.media.src = trackPath("track", index, ed.name);
    const busy = effects ? `Applying effects to ${isMaster(index) ? "Mix" : trackTitle(index)}...` : "";
    if (busy) setStatus(busy);
    loadPeaks(ed.name, index, ed.loadToken).then(() => {
      if (busy && $("status").textContent === busy) setStatus("");
    });
  }
}

function teardownAudio() {
  for (const node of audio.nodes.values()) {
    node.media.pause();
    node.media.removeAttribute("src");
    node.media.load();
    for (const part of [node.source, node.split, ...node.matrix, ...node.sides, node.merge]) part.disconnect();
  }
  audio.nodes.clear();
}

function syncAudio() {
  if (!audio.ctx || !ed.info) return;
  const t = position();
  const playing = tail.playing || (!player.paused && !player.seeking);
  const heard = audibleTracks();
  const now = audio.ctx.currentTime;
  if (audio.master !== ed.master_db) {
    audio.master = ed.master_db;
    audio.out.gain.setTargetAtTime(dbToGain(ed.master_db), now, 0.015);
  }
  for (const [index, node] of audio.nodes) {
    const track = trackOf(index);
    const desired = t - ed.clip_start - track.offset;
    const inRange = desired >= 0 && (!isFinite(node.media.duration) || desired < node.media.duration);
    const on = playing && heard.has(index) && inRange;
    const mix = channelMatrix(index);
    if (String(mix) !== String(node.mix)) {
      node.mix = mix;
      node.matrix.forEach((gain, i) => gain.gain.setTargetAtTime(mix[i], now, 0.015));
    }
    node.sides.forEach((side, channel) => side.gain.setTargetAtTime(on ? gainAt(track, t, channel) : 0, now, 0.015));
    if (!on) {
      if (!node.media.paused) node.media.pause();
      continue;
    }
    if (node.media.paused) {
      node.media.currentTime = desired;
      node.media.play().catch(() => {});
    } else if (Math.abs(node.media.currentTime - desired) > SYNC_TOLERANCE) {
      node.media.currentTime = desired;
    }
  }
}

function frame() {
  if (ed.info) {
    runTail();
    if (isPlaying()) skipRemoved();
    updatePlayheads();
    syncAudio();
    syncLayers(position(), tail.playing || (!player.paused && !player.seeking));
    drawInputs(position()); // inputs.js
    drawCaptions(position()); // captions.js
    followTranscript(position());
    drawMeter();
  }
  requestAnimationFrame(frame);
}

// ---------------------------------------------------------------------------
// Master volume and Auto Mix
// ---------------------------------------------------------------------------

const MASTER_MIN_DB = -30;
const masterSlider = $("master-slider");

function renderMaster() {
  if (ed.master_db === undefined) return;
  masterSlider.value = ed.master_db;
  syncSliderFill(masterSlider);
  $("master-number").textContent = `${ed.master_db > 0 ? "+" : ""}${ed.master_db.toFixed(1)}`;
  $("auto-mix").disabled = !ed.canLevel || ed.autoMixing;
  $("auto-mix").title = ed.canLevel
    ? "Turn on Level Out Audio for every track, set them to equal volumes, then set the master so the mix lands at about -14 LUFS"
    : "Can't level audio: its ffmpeg is too old - update ClipEm";
}

// Keeps a slider's red fill (the --fill the stylesheet draws) at its value.
function syncSliderFill(slider) {
  const span = Number(slider.max) - Number(slider.min);
  const fraction = span > 0 ? (Number(slider.value) - Number(slider.min)) / span : 0;
  slider.style.setProperty("--fill", `${clamp(fraction, 0, 1) * 100}%`);
}

function syncAllSliderFills(root) {
  for (const slider of root.querySelectorAll('input[type="range"]')) syncSliderFill(slider);
}

document.addEventListener("input", (e) => {
  if (e.target instanceof HTMLInputElement && e.target.type === "range") syncSliderFill(e.target);
}, true);
// Sliders are rebuilt, and set from code (which fires no event), all over the editor.
new MutationObserver((records) => {
  for (const record of records) {
    for (const node of record.addedNodes) {
      if (!(node instanceof Element)) continue;
      if (node.matches('input[type="range"]')) syncSliderFill(node);
      else syncAllSliderFills(node);
    }
  }
}).observe(document.body, { childList: true, subtree: true });
syncAllSliderFills(document);

// Drags a slider ourselves with the pointer captured, so it keeps following the
// mouse over buttons and anything else until the button is released.
const SLIDER_THUMB = 18; // px, the thumb's length along the track (app.css)
document.addEventListener("pointerdown", (e) => {
  const slider = e.target;
  if (!(slider instanceof HTMLInputElement) || slider.type !== "range" || slider.disabled || e.button !== 0) return;
  e.preventDefault();
  slider.focus({ preventScroll: true });
  slider.setPointerCapture(e.pointerId);
  document.body.classList.add("dragging-slider");
  const vertical = getComputedStyle(slider).writingMode.startsWith("vertical");
  const min = Number(slider.min);
  const max = Number(slider.max);
  const step = Number(slider.step) || 1;
  const follow = (ev) => {
    const rect = slider.getBoundingClientRect();
    const room = Math.max(1, (vertical ? rect.height : rect.width) - SLIDER_THUMB);
    // The vertical master slider has its minimum at the bottom.
    const along = vertical ? rect.bottom - ev.clientY : ev.clientX - rect.left;
    const fraction = clamp((along - SLIDER_THUMB / 2) / room, 0, 1);
    const value = clamp(min + Math.round((fraction * (max - min)) / step) * step, min, max);
    if (String(value) === slider.value) return;
    slider.value = value;
    slider.dispatchEvent(new Event("input", { bubbles: true }));
  };
  const finish = () => {
    slider.removeEventListener("pointermove", follow);
    slider.removeEventListener("pointerup", finish);
    slider.removeEventListener("pointercancel", finish);
    document.body.classList.remove("dragging-slider");
    slider.dispatchEvent(new Event("change", { bubbles: true }));
  };
  slider.addEventListener("pointermove", follow);
  slider.addEventListener("pointerup", finish);
  slider.addEventListener("pointercancel", finish);
  follow(e);
}, true);

masterSlider.addEventListener("input", () => {
  beginEdit();
  ed.master_db = Number(masterSlider.value);
  renderMaster();
  scheduleSave();
});
masterSlider.addEventListener("change", endEdit);
masterSlider.addEventListener("dblclick", () => change(() => { ed.master_db = 0; }));

// Level Out Audio brings every track to the same loudness, so their volume
// sliders go back to 0 (Level evens out any volume change anyway); the
// server then measures the resulting mix and the master takes it to the target.
async function autoMix() {
  const name = ed.name;
  if (!name || ed.autoMixing) return;
  ed.autoMixing = true;
  // The measurement has no progress to report, so show it's alive: a spinner
  // and the seconds so far, with the button off until it's done.
  const started = performance.now();
  const frames = ["|", "/", "-", "\\"];
  const tick = () => {
    const elapsed = (performance.now() - started) / 1000;
    setStatus(`Auto Mix: measuring the mix ${frames[Math.floor(elapsed * 6) % frames.length]} ${elapsed.toFixed(0)}s`);
  };
  tick();
  const ticker = setInterval(tick, 160);
  $("auto-mix").disabled = true;
  beginEdit();
  try {
    for (const track of ed.tracks) {
      if (track.muted) continue;
      track.level = true;
      track.volume_db = 0;
    }
    ed.master_db = 0;
    edited();
    const result = await api("api/automix", { name, project: project(), solo: [...ed.solo] });
    if (ed.name !== name) {
      clearInterval(ticker);
      setStatus("");
      return;
    }
    ed.master_db = result.master_db;
    clearInterval(ticker);
    setStatus(`Auto Mix: the mix was ${result.lufs} LUFS - master set to ${formatMaster(result.master_db)}.`);
  } catch (err) {
    clearInterval(ticker);
    setStatus(`Auto Mix failed: ${err.message}`, true);
  } finally {
    clearInterval(ticker);
    $("auto-mix").disabled = false;
    ed.autoMixing = false;
    if (ed.name === name) endEdit();
    renderMaster();
  }
}

function formatMaster(db) {
  return `${db > 0 ? "+" : ""}${db} dB`;
}

$("auto-mix").addEventListener("click", autoMix);

// ---------------------------------------------------------------------------
// Level meter: the RMS of what the preview plays, after the track edits
// ---------------------------------------------------------------------------

const METER_FLOOR_DB = -60;
const METER_TICKS = [0, -6, -12, -18, -24, -36, -48, -60];
const METER_WARN_DB = -18; // yellow from here, red from METER_HOT_DB
const METER_HOT_DB = -6;
const METER_RELEASE_S = 0.3; // how fast a bar falls back
const METER_HOLD_S = 1.5; // how long the highest level stays marked
const meter = { canvas: $("meter"), channels: [], last: 0, colors: null };

// Everything the preview plays goes through one stereo bus, which the meter
// taps (mono tracks count on both sides, as they're heard).
function setupOutput() {
  audio.out = audio.ctx.createGain();
  audio.out.channelCount = 2;
  audio.out.channelCountMode = "explicit";
  audio.out.channelInterpretation = "speakers";
  audio.out.connect(audio.ctx.destination);
  const splitter = audio.ctx.createChannelSplitter(2);
  audio.out.connect(splitter);
  meter.channels = [0, 1].map((channel) => {
    const analyser = audio.ctx.createAnalyser();
    analyser.fftSize = 2048;
    splitter.connect(analyser, channel);
    return { analyser, samples: new Float32Array(analyser.fftSize), power: 0, hold: -Infinity, holdAt: 0 };
  });
}

function meterColors() {
  if (!meter.colors) {
    const css = getComputedStyle(document.documentElement);
    const color = (name) => css.getPropertyValue(name).trim();
    meter.colors = { ok: color("--boost"), warn: color("--warn"), hot: color("--cut") };
  }
  return meter.colors;
}

matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { meter.colors = null; });
// Settings changed Dark Mode or a color (browser.js loadTheme): redraw with them.
document.addEventListener("clipem-theme", () => {
  meter.colors = null;
  timeline.querySelectorAll(".audio-lane[data-track]").forEach((lane) => drawWaveform(Number(lane.dataset.track)));
});

// RMS with an instant rise and a smooth fall, like a hardware meter.
function readLevels() {
  const now = performance.now() / 1000;
  const fall = Math.exp(-Math.min(0.1, now - (meter.last || now)) / METER_RELEASE_S);
  meter.last = now;
  return meter.channels.map((ch) => {
    ch.analyser.getFloatTimeDomainData(ch.samples);
    let sum = 0;
    for (const sample of ch.samples) sum += sample * sample;
    ch.power = Math.max(sum / ch.samples.length, ch.power * fall);
    const db = ch.power > 1e-10 ? 10 * Math.log10(ch.power) : -Infinity;
    if (db >= ch.hold || now - ch.holdAt > METER_HOLD_S) {
      ch.hold = db;
      ch.holdAt = now;
    }
    return { db, hold: ch.hold };
  });
}

const METER_PAD = 5; // room for the half-height of the 0 and -60 labels

function drawMeter() {
  const canvas = meter.canvas;
  if (canvas.hidden) return;
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(1, Math.round(canvas.clientWidth * ratio));
  const height = Math.max(1, Math.round(canvas.clientHeight * ratio));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  const w = width / ratio;
  // Bars span the master slider's full length (its margin matches METER_PAD).
  const top = METER_PAD;
  const bottom = height / ratio - METER_PAD;
  const yOf = (db) => top + (clamp(db, METER_FLOOR_DB, 0) / METER_FLOOR_DB) * (bottom - top);
  ctx.clearRect(0, 0, w, height / ratio);

  ctx.font = "10px system-ui, sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  ctx.fillStyle = "rgba(255, 255, 255, 0.5)";
  for (const db of METER_TICKS) {
    ctx.fillText(String(db), 22, yOf(db));
    ctx.fillRect(24, Math.round(yOf(db)) - 0.5, 3, 1);
  }

  const { ok, warn, hot } = meterColors();
  const zones = [[METER_FLOOR_DB, METER_WARN_DB, ok], [METER_WARN_DB, METER_HOT_DB, warn], [METER_HOT_DB, 0, hot]];
  const levels = meter.channels.length ? readLevels() : [{ db: -Infinity, hold: -Infinity }, { db: -Infinity, hold: -Infinity }];
  levels.forEach(({ db, hold }, i) => {
    const x = 30 + i * 13;
    ctx.fillStyle = "rgba(255, 255, 255, 0.08)";
    ctx.fillRect(x, top, 10, bottom - top);
    for (const [from, to, color] of zones) {
      if (db <= from) break;
      ctx.fillStyle = color;
      ctx.fillRect(x, yOf(Math.min(db, to)), 10, yOf(from) - yOf(Math.min(db, to)));
    }
    if (hold > METER_FLOOR_DB) {
      ctx.fillStyle = (zones.find(([from, to]) => hold <= to) || zones[2])[2];
      ctx.fillRect(x, yOf(hold) - 1, 10, 2);
    }
  });
}

player.addEventListener("play", () => {
  if (state.hovering) stopHover(state.hovering.thumb);
});
player.addEventListener("click", togglePlay);
$("play").addEventListener("click", togglePlay);

// ---------------------------------------------------------------------------
// Export
// ---------------------------------------------------------------------------

function renderExportBar() {
  const missing = ed.missing && ed.missing.length;
  const running = $("export-progress").hidden === false;
  $("export-full").disabled = !!missing || running;
  $("export-discord").disabled = !!missing || running;
  $("export-custom").disabled = !!missing || running || !ed.custom;
  renderCustomExport();
  const note = $("discord-note");
  note.classList.remove("warn");
  if (missing) {
    note.textContent = "Update ClipEm to export edits (its ffmpeg is too old).";
    note.classList.add("warn");
    return;
  }
  const d = ed.discord;
  // Only warnings - the button already says the size, so the bar fits one line.
  const warnings = [];
  if (ed.solo.size) warnings.push("Solo is on - only the soloed tracks are exported.");
  warnings.push(...coveredWarnings());
  if (d) {
    $("export-discord").textContent = `Export for Discord (${d.target_mb} MB)`;
    if (d.too_long) warnings.push(`Too long for ${d.target_mb} MB - trim it for a sharper video.`);
  }
  note.textContent = warnings.join(" ");
  note.classList.toggle("warn", warnings.length > 0);
}

// The custom export's dropdowns: the clip's options, keeping what was
// picked, with each bitrate's file size for the clip's current length -
// rebuilt only when they change (that closes an open list).
function fillSelect(select, options, fallback) {
  const previous = select.value;
  const signature = JSON.stringify(options);
  if (select.dataset.signature === signature && select.options.length) return;
  select.dataset.signature = signature;
  select.replaceChildren(...options.map(([value, label]) => {
    const option = el("option", null, label);
    option.value = value;
    return option;
  }));
  const values = options.map(([value]) => value);
  select.value = values.includes(previous) ? previous : values.includes(fallback) ? fallback : values[0];
}

// The custom export's "max" size: its bitrate for this long, plus a margin.
const MAX_SIZE_MARGIN = 1.05;
const MAX_SIZE_EXTRA_S = 0.5;

function formatMb(mb) {
  return mb < 10 ? mb.toFixed(1) : String(Math.round(mb));
}

function renderCustomExport() {
  const options = ed.custom;
  $("custom-export").hidden = !options;
  if (!options) return;
  const sourceHeight = ed.info && ed.info.height ? ` (${outputHeight()}p)` : "";
  const sourceFps = ed.info && ed.info.fps ? ` (${Math.round(ed.info.fps)})` : "";
  fillSelect($("custom-height"), [["", `Source${sourceHeight}`],
    ...options.heights.map((h) => [String(h), `${h}p`])], "1080");
  fillSelect($("custom-fps"), [["", `Source fps${sourceFps}`],
    ...options.fps.map((f) => [String(f), `${f} fps`])], "60");
  const seconds = keptLength();
  fillSelect($("custom-bitrate"), options.video_kbps.map((kbps) => {
    // A maximum: x264 doesn't pad simple footage (menus, static screens) up
    // to the bitrate, so those come out smaller. Two-pass can run a little
    // over, most on short clips (the first keyframe) - up to 16% on a 1 s
    // clip, ~1% from 5 s - so the margin covers both.
    const mb = ((kbps + options.audio_kbps) * (seconds * MAX_SIZE_MARGIN + MAX_SIZE_EXTRA_S)) / 8 / 1000;
    // Rounded up, so it's never under.
    const max = mb < 10 ? (Math.ceil(mb * 10) / 10).toFixed(1) : String(Math.ceil(mb));
    return [String(kbps), `${kbps / 1000} Mbps · max ${max} MB`];
  }), "8000");
}

function customSettings() {
  const height = $("custom-height").value;
  const fps = $("custom-fps").value;
  return {
    height: height ? Number(height) : null,
    fps: fps ? Number(fps) : null,
    video_kbps: Number($("custom-bitrate").value),
  };
}

// "Export As" default: the clip's name and size, in the clips folder (the folder
// the clip is in - the dialog starts there).
function exportAsDefault(custom) {
  const stem = ed.name.replace(/\.[^.]+$/, "");
  const height = custom.height || (ed.info && outputHeight()) || "";
  const fps = custom.fps || (ed.info && ed.info.fps ? Math.round(ed.info.fps) : "");
  const name = `${stem}-${height}p${fps}`;
  if (!state.folder) return `${name}.mp4`;
  const sep = state.folder.includes("\\") ? "\\" : "/";
  return `${state.folder.replace(/[\\/]+$/, "")}${sep}${name}.mp4`;
}

async function startExport(preset) {
  if (!ed.name) return;
  setStatus("");
  try {
    await flushSave();
    const body = { name: ed.name, preset };
    if (preset === "custom") {
      body.custom = customSettings();
      // ClipEm's own window has a save dialog (editor-window/preload.js);
      // anywhere else the export goes next to the clip, as before.
      if (window.clipem && window.clipem.saveAs) {
        const path = await window.clipem.saveAs(exportAsDefault(body.custom));
        if (!path) return; // cancelled
        body.out_path = path;
      }
    }
    $("export-done").hidden = true;
    body.solo = [...ed.solo]; // what's heard is what's exported
    showExportProgress(await api("api/export", body));
    pollExport();
  } catch (err) {
    setStatus(err.message, true);
  }
}

let exportPoll = null;
let lastExportFile = null;
let lastExportPath = null; // the full path - "Export As" can put it anywhere

function showExportProgress(status) {
  const running = status.state === "running";
  $("export-progress").hidden = !running;
  $("export-progress").querySelector(".fill").style.width = `${Math.round((status.progress || 0) * 100)}%`;
  $("export-message").textContent = `${status.message || ""} ${Math.round((status.progress || 0) * 100)}%`;
  renderExportBar();
  return running;
}

async function pollExport() {
  clearTimeout(exportPoll);
  let status;
  try {
    status = await api("api/export-status");
  } catch (err) {
    exportPoll = setTimeout(pollExport, EXPORT_POLL_MS * 4);
    return;
  }
  if (showExportProgress(status)) {
    exportPoll = setTimeout(pollExport, EXPORT_POLL_MS);
    return;
  }
  if (status.state === "done") {
    lastExportFile = status.files[0] || null;
    lastExportPath = (status.paths && status.paths[0]) || null;
    await loadClips(); // first, so the export isn't announced as a new clip
    setStatus(`Saved ${status.files.join(" and ")} next to your clips.`);
    if (lastExportFile) {
      const size = status.sizes && status.sizes[0] != null ? ` (${formatMb(status.sizes[0] / 1e6)} MB)` : "";
      $("export-done-message").textContent = `Exported ${lastExportFile}${size}`;
      $("export-done").hidden = false;
    }
  } else if (status.state === "error") {
    setStatus(`Export failed: ${status.message}`, true);
  } else if (status.state === "cancelled") {
    setStatus("Export cancelled.");
  }
}

$("export-full").addEventListener("click", () => startExport("full"));
$("export-discord").addEventListener("click", () => startExport("discord"));
$("export-custom").addEventListener("click", () => startExport("custom"));
$("out-name").addEventListener("keydown", (e) => {
  if (e.key === "Escape" && state.selected) e.target.value = state.selected.replace(/\.[^.]+$/, ""); // not renamed
  if (e.key === "Enter" || e.key === "Escape") e.target.blur();
});
// Enter, or leaving the box, renames the clip (browser.js).
$("out-name").addEventListener("change", (e) => {
  if (state.selected) renameClip(state.selected, e.target.value);
});
$("export-cancel").addEventListener("click", () => api("api/export-cancel", {}).catch(() => {}));

async function exportFileAction(route) {
  if (!lastExportFile) return;
  try {
    await api(route, { name: lastExportFile, path: lastExportPath });
  } catch (err) {
    setStatus(err.message, true);
  }
}

$("export-play").addEventListener("click", () => exportFileAction("api/play"));
// Copy: only in ClipEm's own window (preload.js), which can put a file on the clipboard.
async function copyToClipboard(name, path) {
  let result;
  try {
    result = await window.clipem.copyFile(path);
  } catch (err) {
    result = { error: err.message };
  }
  if (result && result.error) {
    setStatus(result.error, true);
  } else {
    setStatus(`Copied ${name} - paste it into Discord.`);
  }
}

const canCopy = !!(window.clipem && window.clipem.copyFile);
$("export-copy").hidden = !canCopy;
$("copy-clip").hidden = !canCopy;
$("export-copy").addEventListener("click", () => {
  if (lastExportPath) copyToClipboard(lastExportFile, lastExportPath);
});
// The selected clip itself (its export has the Copy above).
$("copy-clip").addEventListener("click", async () => {
  const name = state.selected;
  if (!name) return;
  try {
    copyToClipboard(name, (await api("api/path", { name })).path);
  } catch (err) {
    setStatus(err.message, true);
  }
});
$("export-reveal").addEventListener("click", () => exportFileAction("api/reveal"));

// ---------------------------------------------------------------------------
// Resizing the video and the tracks
// ---------------------------------------------------------------------------

const EDITOR_HEIGHT_KEY = "clipem.editorHeight";
const MIN_EDITOR_PX = 240;
const MIN_PLAYER_PX = 180;
let editorHeight = null; // px, or null: the default (CSS max-height)
// The selection panel (#panel) appears between the video and the tracks and
// takes its room from the video. Its room is always kept free (the tallest
// it has been, at least this much), so opening it never squeezes the video
// below MIN_PLAYER_PX - however tall the tracks have been dragged.
const PANEL_RESERVE_PX = 64;
let panelTallest = PANEL_RESERVE_PX;

// The most the tracks can be: the room left once the video has its minimum,
// the toolbar and splitter their height, and the panel its (possible) height.
function maxEditorHeight() {
  const panel = $("panel");
  if (!panel.hidden) panelTallest = Math.max(panelTallest, Math.ceil(panel.getBoundingClientRect().height));
  const main = $("main").getBoundingClientRect().height;
  const fixed = ["toolbar", "splitter"].reduce((sum, id) => sum + $(id).getBoundingClientRect().height, 0);
  return main - fixed - panelTallest - MIN_PLAYER_PX;
}

function applyEditorHeight() {
  const editor = $("editor");
  let max = maxEditorHeight();
  if (editorHeight == null) {
    editor.style.height = "";
    editor.style.maxHeight = editor.hidden ? "" : `${Math.max(Math.min(MIN_EDITOR_PX, max), Math.min(max, window.innerHeight * 0.62))}px`;
    return;
  }
  if (!editor.hidden) {
    // No taller than it takes to show every track: no empty space below them.
    // Measured from unrounded sizes (and rounded up), so the answer doesn't
    // depend on the height it's at now - e.g. on how fast the splitter moved.
    const scroll = $("timeline-scroll").getBoundingClientRect().height;
    const toggle = $("toggle-unused");
    const content = timeline.getBoundingClientRect().height + (toggle.hidden ? 0 : toggle.getBoundingClientRect().height);
    max = Math.min(max, Math.ceil(editor.getBoundingClientRect().height - scroll + content));
  }
  const min = Math.min(MIN_EDITOR_PX, max);
  const height = clamp(editorHeight, min, Math.max(min, max));
  editor.style.maxHeight = "none";
  editor.style.height = `${height}px`;
}

function saveEditorHeight() {
  try {
    if (editorHeight == null) localStorage.removeItem(EDITOR_HEIGHT_KEY);
    else localStorage.setItem(EDITOR_HEIGHT_KEY, String(Math.round(editorHeight)));
  } catch (err) { /* storage unavailable - just not remembered */ }
}

$("splitter").addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  e.preventDefault();
  const startY = e.clientY;
  const startHeight = $("editor").getBoundingClientRect().height;
  document.body.classList.add("resizing");
  trackPointer(e, (ev) => {
    editorHeight = startHeight + (startY - ev.clientY);
    applyEditorHeight();
  }, () => {
    document.body.classList.remove("resizing");
    editorHeight = $("editor").getBoundingClientRect().height; // as clamped
    saveEditorHeight();
  });
});

$("splitter").addEventListener("dblclick", () => {
  editorHeight = null;
  applyEditorHeight();
  saveEditorHeight();
});

try {
  const saved = Number(localStorage.getItem(EDITOR_HEIGHT_KEY));
  if (saved > 0) editorHeight = saved;
} catch (err) { /* storage unavailable */ }
window.addEventListener("resize", applyEditorHeight);
new ResizeObserver(applyEditorHeight).observe($("panel"));
applyEditorHeight();

// ---------------------------------------------------------------------------
// Typing a slider's value: right-click it
// ---------------------------------------------------------------------------

let valueBox = null;

function closeValueBox() {
  if (!valueBox) return;
  const box = valueBox;
  valueBox = null;
  box.remove();
}

// A text box at the cursor, for any range slider. Enter sets it (the number
// in dB, clamped to the slider's range - the same events as dragging it, so
// the slider's own handlers apply it and it's one undo step); Escape or
// clicking away cancels.
// Anything clicked besides the box closes it (the timeline stops the click
// from moving focus, so the box's blur alone isn't enough).
document.addEventListener("pointerdown", (e) => {
  if (valueBox && e.target !== valueBox) closeValueBox();
}, true);

document.addEventListener("contextmenu", (e) => {
  const slider = e.target instanceof Element && e.target.closest('input[type="range"]');
  if (!slider || slider.disabled) return;
  e.preventDefault();
  closeValueBox();
  const box = el("input", "value-box");
  box.type = "text";
  box.value = slider.value;
  box.title = "Type a value in dB and press Enter";
  box.style.left = `${Math.min(e.clientX, window.innerWidth - 90)}px`;
  box.style.top = `${Math.min(e.clientY, window.innerHeight - 34)}px`;
  valueBox = box;
  document.body.append(box);
  box.focus();
  box.select();
  box.addEventListener("keydown", (ev) => {
    ev.stopPropagation(); // not Space (play) or the editor's other keys
    if (ev.key === "Escape") {
      closeValueBox();
    } else if (ev.key === "Enter") {
      const number = parseFloat(box.value.replace(",", "."));
      closeValueBox();
      if (!Number.isFinite(number)) return;
      slider.value = clamp(number, Number(slider.min), Number(slider.max));
      slider.dispatchEvent(new Event("input", { bubbles: true }));
      slider.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
  box.addEventListener("blur", closeValueBox);
});

// ---------------------------------------------------------------------------
// Other buttons and keys
// ---------------------------------------------------------------------------

function renderEditorButtons() {
  const editors = state.editors;
  const custom = $("edit-custom");
  custom.hidden = !(editors && editors.custom);
  if (editors && editors.custom) custom.textContent = `Open in ${editors.custom.label}`;
}

$("edit-custom").addEventListener("click", async () => {
  const clip = selectedClip();
  if (!clip) return;
  try {
    const result = await api("api/open", { name: clip.name });
    setStatus(`Opened ${result.file}.`);
  } catch (err) {
    setStatus(err.message, true);
  }
});

$("reveal").addEventListener("click", async () => {
  const name = lastExportFile || state.selected;
  if (!name) return;
  try {
    await api("api/reveal", lastExportFile ? { name, path: lastExportPath } : { name });
  } catch (err) {
    setStatus(err.message, true);
  }
});

$("toggle-unused").addEventListener("click", () => {
  ed.showUnused = !ed.showUnused;
  renderTimeline();
});
$("undo").addEventListener("click", undo);
$("redo").addEventListener("click", redo);
$("reset").addEventListener("click", resetEdits);
$("open-settings").addEventListener("click", () => api("api/settings", {}).catch((err) => setStatus(err.message, true)));

// Space always plays/pauses - even with a button, slider, dropdown or clip
// focused - except while typing text. Captured first so nothing else sees it.
function spaceForPlayback(e) {
  if (e.key !== " " || e.ctrlKey || e.metaKey || e.altKey || !ed.info) return false;
  const t = e.target;
  if (t instanceof HTMLTextAreaElement || t.isContentEditable) return false;
  return !(t instanceof HTMLInputElement) || ["range", "checkbox", "radio", "button"].includes(t.type);
}

window.addEventListener("keydown", (e) => {
  if (!spaceForPlayback(e)) return;
  e.preventDefault();
  e.stopPropagation();
  if (!e.repeat) togglePlay();
}, { capture: true });

// A focused button would otherwise click on release.
window.addEventListener("keyup", (e) => {
  if (!spaceForPlayback(e)) return;
  e.preventDefault();
  e.stopPropagation();
}, { capture: true });

// Left/Right: a tap moves one frame; held, the steps grow quickly (over
// ARROW_RAMP_MS from the first key repeat - the OS waits a moment before
// repeating) to a second each. Shift jumps 5 s at once.
const ARROW_RAMP_MS = 400;
const ARROW_FULL_STEP = 1;
let arrowRepeatSince = 0;

function arrowStep(e) {
  if (e.shiftKey) return 5;
  const frame = 1 / (ed.info.fps || 60);
  if (!e.repeat) {
    arrowRepeatSince = 0;
    return frame;
  }
  if (!arrowRepeatSince) arrowRepeatSince = performance.now();
  const t = Math.min(1, (performance.now() - arrowRepeatSince) / ARROW_RAMP_MS);
  return frame + (ARROW_FULL_STEP - frame) * t * t;
}

document.addEventListener("keydown", (e) => {
  if (!ed.info || e.defaultPrevented || typingIn(e.target)) return;
  const key = e.key.toLowerCase();
  if ((e.ctrlKey || e.metaKey) && key === "z") {
    e.preventDefault();
    if (e.shiftKey) redo();
    else undo();
  } else if ((e.ctrlKey || e.metaKey) && key === "y") {
    e.preventDefault();
    redo();
  } else if (e.ctrlKey || e.metaKey || e.altKey) {
    // leave everything else alone
  } else if (key === "i") {
    change(() => { ed.trim[0] = clamp(position(), 0, ed.trim[1] - MIN_SPAN); });
  } else if (key === "o") {
    change(() => { ed.trim[1] = clamp(position(), ed.trim[0] + MIN_SPAN, duration()); });
  } else if ((key === "delete" || key === "backspace") && ed.item) {
    e.preventDefault();
    deleteItem(ed.item);
  } else if ((key === "delete" || key === "backspace") && ed.selection && ed.selection.track === null) {
    e.preventDefault();
    removeSelection();
  } else if ((key === "delete" || key === "backspace") && activeRegion()) {
    e.preventDefault();
    deleteRegion();
  } else if (key === "arrowleft" || key === "arrowright") {
    e.preventDefault();
    seek(position() + (key === "arrowleft" ? -1 : 1) * arrowStep(e));
  } else if (key === "escape") {
    ed.selection = null;
    ed.region = null;
    ed.item = null;
    renderTimeline();
    renderPanel();
  }
});

window.addEventListener("beforeunload", () => {
  if (ed.saveTimer && ed.name) {
    navigator.sendBeacon("api/project", new Blob([JSON.stringify({ name: ed.name, project: project(),
      edited: !isUnedited() })],
      { type: "application/json" }));
  }
});

// ---------------------------------------------------------------------------
// Start
// ---------------------------------------------------------------------------

async function loadEditors() {
  try {
    state.editors = await api("api/editors");
  } catch (err) {
    /* no custom editor button */
  }
  renderEditorButtons();
}

loadEditors();
loadClips();
setInterval(loadClips, POLL_MS);
setInterval(loadTheme, POLL_MS);
pollExport();
requestAnimationFrame(frame);
