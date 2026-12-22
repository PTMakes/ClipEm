"use strict";

// The editor's localhost port changes on relaunch. Store layout and caption defaults
// with the editor, independently of the current project and its undo history.
const prefs = JSON.parse(document.querySelector('meta[name="workspace"]').content) || {};
let preferenceWrite = Promise.resolve();
function remember(values) {
  Object.assign(prefs, values);
  preferenceWrite = preferenceWrite.then(() => api("api/workspace", { preferences: prefs, folder: null }))
    .catch(err => setStatus(err.message, true));
}

$("clip-view").value = prefs.grid ? "grid" : "list";
list.classList.toggle("grid", !!prefs.grid);
$("clip-view").onchange = () => {
  const grid = $("clip-view").value === "grid";
  list.classList.toggle("grid", grid);
  remember({ grid });
};
let toastTimeout;
function offerUndo(result, count) {
  const toast = $("undo-toast");
  clearTimeout(toastTimeout);
  toast.hidden = !result.undo;
  if (!result.undo) return;
  toast.querySelector("span").textContent = count === 1 ? "Clip deleted" : count + " clips deleted";
  toast.querySelector("button").onclick = async () => {
    toast.hidden = true;
    try {
      await api("api/undo-delete", { token: result.undo });
      await loadClips();
      setStatus("Deletion undone.");
    } catch (err) { setStatus(err.message, true); }
  };
  toastTimeout = setTimeout(() => { toast.hidden = true; }, 12000);
}

const captionWidth = $("caption-width");
function setCaptionWidth(width) {
  captionsSidebar.style.width = width ? clamp(width, 292, innerWidth * 0.45) + "px" : "";
}
setCaptionWidth(prefs.captionWidth);
captionWidth.onpointerdown = e => {
  if (e.button) return;
  e.preventDefault();
  captionWidth.setPointerCapture(e.pointerId);
  const start = captionsSidebar.offsetWidth;
  trackPointer(e, ev => setCaptionWidth(start + e.clientX - ev.clientX),
    () => remember({ captionWidth: captionsSidebar.offsetWidth }));
};
captionWidth.ondblclick = () => { setCaptionWidth(null); remember({ captionWidth: null }); };
captionWidth.onkeydown = e => {
  if (!["ArrowLeft", "ArrowRight", "Home"].includes(e.key)) return;
  e.preventDefault();
  e.stopPropagation();
  if (e.key === "Home") return captionWidth.ondblclick();
  setCaptionWidth(captionsSidebar.offsetWidth + (e.key === "ArrowLeft" ? 24 : -24));
  remember({ captionWidth: captionsSidebar.offsetWidth });
};
if (prefs.width) setSidebarWidth(prefs.width);
if (prefs.editorHeight) { editorHeight = prefs.editorHeight; applyEditorHeight(); }
if (prefs.settingsHeight) settingsPanel.style.height = prefs.settingsHeight + "px";
caps.expanded = !!prefs.expanded;
$("cue-follow").checked = prefs.follow !== false;
$("sidebar-resizer").addEventListener("pointerup", () => remember({ width: $("sidebar").offsetWidth }));
$("sidebar-resizer").addEventListener("keydown", () => remember({ width: $("sidebar").offsetWidth }));
$("sidebar-resizer").addEventListener("dblclick", () => remember({ width: null }));
function saveCaptionHeight() {
  remember({ settingsHeight: settingsPanel.style.height ? settingsPanel.offsetHeight : null });
}
for (const event of ["pointerup", "keydown", "dblclick"]) settingsHandle.addEventListener(event, saveCaptionHeight);

const scrollPane = $("timeline-scroll");
let timelineZoom = 1;
function zoomTimeline(factor, x) {
  if (!ed.info) return;
  const before = laneRect();
  const anchor = x ?? clamp(before.left + position() / duration() * before.width,
    scrollPane.getBoundingClientRect().left + 218, scrollPane.getBoundingClientRect().right);
  const fraction = clamp((anchor - before.left) / before.width, 0, 1);
  timelineZoom = clamp(factor, 1, 12);
  timeline.style.width = timelineZoom === 1 ? "" : "min(7600px, " + timelineZoom * 100 + "%)";
  scrollPane.scrollLeft += laneRect().left + fraction * laneRect().width - anchor;
  $("timeline-fit").textContent = timelineZoom === 1 ? "Fit" : timelineZoom.toFixed(1) + "×";
  renderTimeline();
}
$("timeline-in").onclick = () => zoomTimeline(timelineZoom * 1.5);
$("timeline-out").onclick = () => zoomTimeline(timelineZoom / 1.5);
$("timeline-fit").onclick = () => zoomTimeline(1);
scrollPane.addEventListener("wheel", e => {
  if (!e.ctrlKey && !e.metaKey) return;
  e.preventDefault();
  zoomTimeline(timelineZoom * (e.deltaY < 0 ? 1.25 : 0.8), e.clientX);
}, { passive: false });
$("snap").onclick = () => {
  remember({ snap: prefs.snap === false });
  $("snap").setAttribute("aria-pressed", String(prefs.snap));
};
$("snap").setAttribute("aria-pressed", String(prefs.snap !== false));
function stepFrame(delta) {
  pausePlayback();
  seek(position() + delta / (ed.info.fps || 30));
}
$("previous-frame").onclick = () => stepFrame(-1);
$("next-frame").onclick = () => stepFrame(1);
function toggleMarker(t) {
  const at = round3(t);
  const existing = ed.markers.findIndex(m => Math.abs(at - m) < 0.01);
  change(() => {
    if (existing < 0) ed.markers.push(at);
    else ed.markers.splice(existing, 1);
    ed.markers.sort((a,b) => a-b);
  });
}
$("add-marker").onclick = () => toggleMarker(position());
function placeMarkers(lane) {
  for (const at of ed.markers) {
    const pin = el("button", "marker", "◆");
    pin.style.left = pct(at);
    pin.title = "Go to " + formatCueTime(at) + " · Right-click to remove";
    pin.onpointerdown = e => e.stopPropagation();
    pin.onclick = () => seek(at);
    pin.oncontextmenu = e => { e.preventDefault(); e.stopPropagation(); toggleMarker(at); };
    lane.append(pin);
  }
}

const folded = new Set(prefs.folded || []);
function saveFolds() {
  remember({ folded: [...folded].slice(-200), expanded: caps.expanded });
  renderTimeline();
}
function foldKeys() {
  return [...shownTracks().map(t => String(t.index)), ...ed.layers.filter(l => l.kind === "audio").map(l => l.id)];
}
function allFolded() {
  return foldKeys().every(id => folded.has(id)) && (!ed.captions || !caps.expanded);
}
$("fold-tracks").onclick = () => {
  const collapse = !allFolded();
  for (const key of foldKeys()) {
    if (collapse) folded.add(key);
    else folded.delete(key);
  }
  caps.expanded = !collapse;
  saveFolds();
};

function numberEntry(value, slider) {
  value.title = "Click to type a volume in dB";
  value.tabIndex = 0;
  value.setAttribute("role", "button");
  value.onclick = e => {
    e.preventDefault();
    const r = value.getBoundingClientRect();
    slider.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, clientX: r.left, clientY: r.top }));
  };
  value.onkeydown = e => { if (e.key === "Enter") value.click(); };
}
numberEntry($("master-value"), $("master-slider"));
function trackControls(row, track, key, value, slider) {
  const title = row.querySelector(".title-line");
  const closed = folded.has(key);
  row.classList.toggle("folded", closed);
  const fold = el("button", "captions-expand", closed ? "▸" : "▾");
  fold.setAttribute("aria-expanded", String(!closed));
  fold.title = closed ? "Expand track" : "Collapse track";
  fold.onclick = () => { if (closed) folded.delete(key); else folded.add(key); saveFolds(); };
  const color = el("input", "caption-color");
  color.type = "color";
  color.value = track.color || getComputedStyle(document.documentElement).getPropertyValue("--wave").trim();
  color.title = "Track colour";
  color.onchange = () => change(() => { track.color = color.value; });
  title.prepend(fold, color);
  if (track.color) row.style.setProperty("--wave", track.color);
  numberEntry(value, slider);
  const level = el("button", "track-meter");
  level.title = "Peak level · Click to clear clipping";
  level.dataset.meter = key;
  level.append(el("span"));
  level.onclick = () => clipped.delete(key);
  title.after(level);
}
const clipped = new Set();
meter.canvas.title = "Click to clear clipping indicators";
meter.canvas.onclick = () => { for (const ch of meter.channels) ch.clipped = false; };
function levelProbe(node) {
  const analyser = audio.ctx.createAnalyser();
  analyser.fftSize = 2048;
  node.connect(analyser);
  return { analyser, samples: new Float32Array(analyser.fftSize) };
}
function peakOf(probe) {
  probe.analyser.getFloatTimeDomainData(probe.samples);
  let peak = 0;
  for (const sample of probe.samples) peak = Math.max(peak, Math.abs(sample));
  return peak;
}
function drawTrackMeters() {
  for (const el of timeline.querySelectorAll(".track-meter")) {
    const id = el.dataset.meter;
    const node = audio.nodes.get(Number(id));
    let peak = node ? Math.max(...node.probes.map(peakOf)) : 0;
    if (!node) {
      const layer = ed.layers.find(l => l.id === id);
      for (const item of layer?.items || []) {
        const sound = layerPreview.get(item.id)?.sound;
        if (sound) peak = Math.max(peak, peakOf(sound.probe));
      }
    }
    if (peak >= 1) clipped.add(id);
    el.classList.toggle("clipped", clipped.has(id));
    el.firstChild.style.width = clamp(100 + 100 * Math.log10(peak) / 3, 0, 100) + "%";
  }
}


function menu(e, actions) {
  e.preventDefault();
  e.stopPropagation();
  const panel = $("actions");
  const key = ed.key;
  panel.replaceChildren();
  for (const [name, action] of actions) {
    const button = el("button", null, name);
    button.onclick = () => { panel.hidden = true; if (key === ed.key) action(); };
    panel.append(button);
  }
  panel.hidden = false;
  panel.style.left = Math.max(0, Math.min(e.clientX, innerWidth - panel.offsetWidth)) + "px";
  panel.style.top = Math.max(0, Math.min(e.clientY, innerHeight - panel.offsetHeight)) + "px";
  panel.firstChild.focus();
}
document.addEventListener("pointerdown", e => { if (!e.target.closest("#actions")) $("actions").hidden = true; }, true);
window.addEventListener("blur", () => { $("actions").hidden = true; compareOriginal(false); });
function captionMenu(e, track, cue) {
  const t = laneTime(e.clientX);
  menu(e, [
    ["Replay", () => replayCaption(track, cue)],
    ["Split here", () => splitCaption(track, cue, null, t)],
    ["Merge next", () => mergeCaption(track, cue)],
    ["Duplicate", () => {
      const next = track.cues[track.cues.indexOf(cue) + 1];
      const end = Math.min(next?.start ?? duration(), cue.end + cue.end - cue.start);
      if (end - cue.end < 0.1) return setStatus("No space after this caption.", true);
      change(() => {
        const copy = { start: cue.end, end, text: cue.text };
        track.cues.push(copy);
        sortCues(track, copy);
      });
    }],
    ["Delete caption", () => change(() => { track.cues.splice(track.cues.indexOf(cue), 1); selectCue(null); })],
  ]);
}
timeline.addEventListener("contextmenu", e => {
  if (e.target.closest("input,button")) return;
  const item = e.target.closest(".item");
  const t = laneTime(e.clientX);
  if (item) {
    const id = item.dataset.item;
    const { layer, item: source } = findItem(id);
    return menu(e, [
      ["Split here", () => splitItem(id, t)],
      ["Duplicate", () => change(() => {
        const before = duration();
        const start = Math.max(...layer.items.map(itemEnd));
        const copy = { ...source, start, id: newId("i") };
        layer.items.push(copy);
        ed.item = copy.id;
        followTimeline(before);
      })],
      ["Delete", () => deleteItem(id)],
    ]);
  }
  const lane = e.target.closest(".row")?.querySelector(".lane");
  if (!lane) return;
  const actions = [["Add marker", () => toggleMarker(t)], ["Seek here", () => seek(t)]];
  if (lane.dataset.layer) {
    const layer = ed.layers.find(l => l.id === lane.dataset.layer);
    actions.push(["Adjust volume", () => lane.closest(".row").querySelector(".slider-line span:last-child").click()],
      ["Reset volume", () => change(() => { layer.volume_db = 0; layer.muted = false; })],
      ["Duplicate track", () => change(() => {
        const copy = newLayer(layer.kind);
        if (!copy) return;
        const id = copy.id;
        Object.assign(copy, structuredClone(layer), { id, title: layer.title + " copy" });
        for (const item of copy.items) item.id = newId("i");
      })],
      ["Remove track", () => lane.closest(".row").querySelector(".remove-track").click()]);
  }
  if (lane.dataset.track != null) {
    const index = Number(lane.dataset.track);
    const track = trackOf(index);
    actions.push(["Adjust volume", () => lane.closest(".row").querySelector(".slider-line span:last-child").click()],
      ["Effects", () => { ed.fx = index; ed.selection = ed.region = ed.item = null; renderPanel(); }],
      ["Reset track", () => change(() => {
        Object.keys(track).forEach(key => delete track[key]);
        Object.assign(track, structuredClone(ed.defaults.tracks[index]));
        ed.solo.delete(index);
        syncSources();
      })]);
  }
  if (ed.selection && ed.selection.track === null) actions.push(["Delete selection", removeSelection]);
  if (activeRegion()) actions.push(["Delete volume change", deleteRegion]);
  menu(e, actions);
});

let comparing = false;
function compareOriginal(on) {
  if (on === comparing || (on && !ed.info)) return;
  comparing = on;
  document.body.classList.toggle("comparing", on);
  $("original").setAttribute("aria-pressed", String(on));
  player.muted = !on;
  if (audio.out) {
    audio.out.gain.cancelScheduledValues(audio.ctx.currentTime);
    audio.out.gain.value = on ? 0 : dbToGain(ed.master_db);
    audio.master = null;
  }
}
$("original").onpointerdown = e => {
  if (e.button) return;
  e.currentTarget.setPointerCapture(e.pointerId);
  compareOriginal(true);
};
$("original").onlostpointercapture = () => compareOriginal(false);
$("original").onpointerup = () => compareOriginal(false);
$("focus-mode").onclick = () => {
  const on = document.body.classList.toggle("focused");
  if (on && state.hovering) stopHover(state.hovering.thumb);
  $("focus-mode").setAttribute("aria-pressed", String(on));
  $("focus-mode").textContent = on ? "Exit focus" : "Focus";
  window.dispatchEvent(new Event("resize"));
};
const guide = $("guide");
const shortcuts = [
  ["Space", "Play or pause"], ["← / →", "Step one frame. Hold to scrub faster"],
  ["F6", "Toggle clip list"], ["Shift + ← / →", "Jump five seconds"],
  ["I / O", "Set trim start or end at the playhead"], ["Drag", "Select a timeline range or trim using the end handles"],
  ["Alt + drag", "Select just the left or right stereo channel"], ["Delete", "Remove the selected range, item or volume change"],
  ["Ctrl + wheel", "Zoom the timeline around the pointer"], ["M", "Add or remove a marker"], ["S", "Toggle snapping"],
  ["Right-click", "Open timeline actions or enter a slider value"], ["Double-click", "Reset volume sliders and resize dividers"],
  ["Ctrl + Enter", "Split caption at text cursor"], ["Drag caption", "Move subtitles on the video or retime on the timeline"],
  ["B (hold)", "Preview the original video and sound"], ["F", "Toggle focus mode"],
  ["Ctrl + Z", "Undo"], ["Ctrl + Shift + Z", "Redo"], ["Esc", "Clear selection or close menu"], ["?", "Show controls"],
];
function filterGuide() {
  const query = guide.querySelector("input").value.toLowerCase();
  guide.querySelector("dl").replaceChildren(...shortcuts.filter(pair => pair.join(" ").toLowerCase().includes(query))
    .flatMap(([key, text]) => [el("dt", null, key), el("dd", null, text)]));
}
guide.querySelector("input").oninput = filterGuide;
guide.querySelector("button").onclick = () => guide.close();
$("help").onclick = () => {
  guide.querySelector("input").value = "";
  filterGuide();
  guide.showModal();
  guide.querySelector("input").focus();
};
document.addEventListener("keydown", e => {
  if (e.key === "Escape") $("actions").hidden = true;
  if (typingIn(e.target) || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || document.querySelector("dialog[open]")) return;
  const key = e.key.toLowerCase();
  if (key === "?") $("help").click();
  if (!ed.info || e.repeat) return;
  if (key === "b") compareOriginal(true);
  if (key === "f") $("focus-mode").click();
  if (key === "m") toggleMarker(position());
  if (key === "s") $("snap").click();
});
window.addEventListener("keyup", e => { if (e.key.toLowerCase() === "b") compareOriginal(false); });
for (const [id, title] of Object.entries({
  undo: "Undo last edit (Ctrl + Z)", redo: "Redo last edit (Ctrl + Shift + Z)", play: "Play or pause (Space)",
  "export-start": "Export using this preset. You can edit another clip while it runs.",
  "mode-trim": "Quick trim using the recorded mix", "mode-multi": "Edit separate tracks and add media",
})) $(id).title = title;
$("export-preset").value = prefs.preset || "full";
if (!$("export-preset").value) $("export-preset").value = "full";
$("advanced-export").open = $("export-preset").value === "custom";

loadEditors();
loadClips();
setInterval(loadClips, POLL_MS);
setInterval(loadTheme, POLL_MS);
pollExport();
requestAnimationFrame(frame);
