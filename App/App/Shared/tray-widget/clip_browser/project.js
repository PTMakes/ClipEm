"use strict";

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
  return { markers: ed.markers, version: ed.defaults.version, keep: keepRanges(), tracks: ed.tracks, master_db: ed.master_db, crop: ed.crop || null,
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
  return JSON.stringify({ markers: ed.markers, trim: ed.trim, cuts: ed.cuts, tracks: ed.tracks, master_db: ed.master_db,
    crop: ed.crop || null, sources: ed.sources, clip_start: ed.clip_start, fade_in: ed.fade_in,
    fade_out: ed.fade_out, layers: ed.layers, inputs_overlay: ed.inputs_overlay, captions: ed.captions });
}

function restore(snap) {
  const data = JSON.parse(snap);
  ed.markers = data.markers || [];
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

// Nothing changed - in one track, or (no index) in the whole clip.
function isUnedited(index) {
  // The Full Editor's own choice of sub-tracks isn't an edit.
  const auto = (t) => ed.sources === "auto" && (t.index === 0 || t.index === DESKTOP);
  const plain = (t) => !t.color && !t.title && !t.volume_db && !t.offset && !hasEffects(t) && (!t.muted || auto(t)) && !t.regions.length &&
    !t.fade_in && !t.fade_out;
  if (index !== undefined) return plain(trackOf(index));
  const [start, end] = ed.trim;
  return !ed.markers.length && start <= 0.001 && Math.abs(end - ed.defaults.keep[0][1]) <= 0.001 && !ed.cuts.length && !ed.crop &&
    !ed.layers.length && !ed.clip_start && !ed.fade_in && !ed.fade_out && !ed.captions &&
    !ed.master_db && !ed.inputs_overlay && ed.tracks.every(plain);
}

function resetEdits() {
  change(() => {
    // Restore the same defaults the server uses for a new clip, including
    // post-clip trim, master gain, and the inherited input overlay.
    restore(JSON.stringify({ ...ed.defaults, trim: ed.defaults.keep[0], cuts: [] }));
    ed.overlayCustom = false;
    ed.item = null;
    ed.selection = null;
    ed.captionCue = null;
  });
}
