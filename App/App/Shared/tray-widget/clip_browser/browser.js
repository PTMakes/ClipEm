"use strict";

// The clip list sidebar (hover to play with sound, move to scrub) and what
// the editor (editor.js, which defines select() and renderDetails()) shares
// with it. Served by clip_browser.py under a per-run token path - every
// request here is relative to it.
const POLL_MS = 3000;
const SIDEBAR_KEY = "clipem.sidebarHidden";
const FILTERS_KEY = "clipem.clipFilters";
const SIDEBAR_WIDTH_KEY = "clipem.sidebarWidth";
const FILTERS_HIDDEN_KEY = "clipem.filtersHidden";
const CLIP_DRAG_TYPE = "application/x-clipem-clip"; // a clip dragged from the list (its name)

const state = {
  clips: [],
  selected: null,
  editors: null,
  soundAllowed: true, // false after the browser refused to play with sound
  hovering: null, // {name, thumb, fraction}
  picked: new Set(), // the clips Ctrl/Shift-clicked together (2+: the bulk bar)
  anchor: null, // where a Shift-click's range starts
  knownTags: [], // every tag to offer: ClipEm's own, then the user's (api/clips)
  tagChanges: 0, // counts tag saves, so a list asked for before one isn't shown after it (loadClips)
};

const $ = (id) => document.getElementById(id);
const list = $("clip-list");
const EMPTY_TEXT = $("empty").textContent;

// Ctrl and Shift are held to pick clips, so the wheel still scrolls the list
// with them down: left alone, Ctrl+wheel would zoom the page and Shift+wheel
// would scroll sideways.
list.addEventListener("wheel", (e) => {
  if (!e.ctrlKey && !e.shiftKey) return;
  e.preventDefault();
  // Shift may turn the wheel's turn into deltaX.
  let delta = e.deltaY || e.deltaX;
  if (e.deltaMode === WheelEvent.DOM_DELTA_LINE) delta *= 40;
  else if (e.deltaMode === WheelEvent.DOM_DELTA_PAGE) delta *= list.clientHeight;
  list.scrollTop += delta;
}, { passive: false });
const player = $("player");
const hoverVideo = document.createElement("video");
hoverVideo.preload = "auto";
hoverVideo.playsInline = true;

function mediaUrl(name) {
  return "media/" + encodeURIComponent(name);
}

function formatDuration(seconds) {
  if (seconds == null || !isFinite(seconds)) return "";
  const total = Math.round(seconds);
  const m = Math.floor(total / 60);
  const s = String(total % 60).padStart(2, "0");
  return `${m}:${s}`;
}

function formatSize(bytes) {
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(1) + " GB";
  return Math.max(1, Math.round(bytes / 1024 ** 2)) + " MB";
}

function formatWhen(mtime) {
  return new Date(mtime * 1000).toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folder: state.folder, ...body }),
  };
  // A POST is something the user did: it goes before the thumbnails.
  const res = await (body === undefined ? fetch(path, options) : userJob(fetch(path, options)));
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

// ---------------------------------------------------------------------------
// Thumbnails: background work, behind what the user asks for
// ---------------------------------------------------------------------------
// The window has only 6 connections to the server, and a thumbnail can take
// a while (a clip on a cloud drive is downloaded as it's read). So only the
// thumbnails in view load, THUMB_LOADS at a time, and none while one of the
// user's requests runs (userJob) - those under way are stopped to free their
// connections, and asked for again after. The server answers 503 when it
// can't start one now (clip_browser.Thumbnailer): asked again a bit later.
const THUMB_LOADS = 2;
const THUMB_RETRY_MS = 1000;
const thumbs = {
  inView: new Set(), // the not yet loaded thumbnails in view (or nearly)
  loading: new Map(), // img -> its fetch's AbortController
  notBefore: new WeakMap(), // img -> when it's asked for again (after a 503)
  userJobs: 0,
  timer: null,
};
const thumbObserver = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    if (entry.isIntersecting) thumbs.inView.add(entry.target);
    else thumbs.inView.delete(entry.target);
  }
  pumpThumbs();
}, { root: $("clip-list"), rootMargin: "300px 0px" });

function watchThumb(img, url) {
  img.dataset.src = url;
  thumbObserver.observe(img);
}

function pumpThumbs() {
  clearTimeout(thumbs.timer);
  thumbs.timer = null;
  if (thumbs.userJobs > 0) return;
  const now = Date.now();
  let next = Infinity;
  for (const img of thumbs.inView) {
    if (thumbs.loading.size >= THUMB_LOADS) break;
    if (!img.isConnected) {
      thumbs.inView.delete(img);
      thumbObserver.unobserve(img);
      continue;
    }
    if (thumbs.loading.has(img)) continue;
    const at = thumbs.notBefore.get(img) || 0;
    if (at > now) next = Math.min(next, at);
    else loadThumb(img);
  }
  if (next < Infinity && thumbs.loading.size < THUMB_LOADS) thumbs.timer = setTimeout(pumpThumbs, next - now);
}

async function loadThumb(img) {
  const stop = new AbortController();
  thumbs.loading.set(img, stop);
  let done = false;
  try {
    const res = await fetch(img.dataset.src, { signal: stop.signal });
    if (res.status === 503) {
      thumbs.notBefore.set(img, Date.now() + THUMB_RETRY_MS);
    } else if (!res.ok) {
      done = true;
      img.remove(); // none for this clip
    } else {
      const url = URL.createObjectURL(await res.blob());
      img.addEventListener("load", () => URL.revokeObjectURL(url), { once: true });
      img.src = url;
      done = true;
    }
  } catch (err) {
    // Stopped for the user's request (asked again after it), or the server's
    // connection lost: a bit later.
    if (!stop.signal.aborted) thumbs.notBefore.set(img, Date.now() + THUMB_RETRY_MS);
  } finally {
    thumbs.loading.delete(img);
  }
  if (done) {
    thumbs.inView.delete(img);
    thumbObserver.unobserve(img);
  }
  pumpThumbs();
}

// Runs the user's own request (a promise) before any thumbnail: none starts
// until it's settled, and those loading are stopped. Returns the promise.
function userJob(promise) {
  thumbs.userJobs++;
  for (const stop of thumbs.loading.values()) stop.abort();
  const done = () => {
    thumbs.userJobs--;
    pumpThumbs();
  };
  promise.then(done, done);
  return promise;
}

// The error the status line shows, for its Copy and Send Bug Report.
let statusError = null;

function setStatus(message, isError = false) {
  const status = $("status");
  status.textContent = message || "";
  status.title = message || "";
  status.classList.toggle("error", isError);
  statusError = isError && message ? message : null;
  $("status-actions").hidden = !statusError;
  $("status-copy").textContent = "Copy";
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (err) { // no clipboard API in this window: the old way
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const copied = document.execCommand("copy");
    area.remove();
    if (!copied) throw err;
  }
}

$("status-copy").addEventListener("click", async () => {
  if (!statusError) return;
  try {
    await copyText(statusError);
    $("status-copy").textContent = "Copied";
  } catch (err) {
    $("status-copy").textContent = "Couldn't copy";
  }
});

$("status-report").addEventListener("click", () => {
  if (!statusError) return;
  const message = statusError;
  // The report window keeps this error in the private attachment.
  api("api/bug-report", { title: "ClipEm Editor", message })
    .catch((err) => setStatus(`${message} (and Send Bug Report didn't open: ${err.message})`, true));
});

// ---------------------------------------------------------------------------
// Sidebar
// ---------------------------------------------------------------------------

function clipItem(clip) {
  const li = document.createElement("li");
  li.className = "clip";
  li.dataset.name = clip.name;
  li.tabIndex = 0;

  const thumb = document.createElement("div");
  thumb.className = "thumb";
  const img = document.createElement("img");
  img.alt = "";
  watchThumb(img, "thumb/" + encodeURIComponent(clip.name) + "?m=" + clip.mtime);
  img.onerror = () => { img.remove(); };
  img.draggable = false; // the clip is what's dragged (into the Full Editor - layers.js)
  const scrub = document.createElement("div");
  scrub.className = "scrub";
  const length = document.createElement("span");
  length.className = "length";
  const size = document.createElement("span");
  size.className = "size";
  const tags = document.createElement("div");
  tags.className = "thumb-tags";
  tags.append(size, length);
  thumb.append(img, scrub, tags);

  const text = document.createElement("div");
  text.className = "clip-text";
  const when = document.createElement("span");
  when.className = "when";
  const badges = document.createElement("span");
  badges.className = "badges";
  // Links on their own row under the thumbnail (the text beside it is too
  // narrow) - see updateItem: the clip's newest export - pointed out in the
  // list when it's there, else shown in its folder - and for an export, the
  // clip it was made from.
  const exported = linkButton("clip-export", () => {
    const name = exported.dataset.file;
    if (exported.dataset.listed === "1" && state.clips.some((c) => c.name === name)) highlightClip(name);
    else revealFile({ name, path: exported.dataset.path });
  });
  const origin = linkButton("clip-origin", () => highlightClip(origin.dataset.clip));
  const meta = document.createElement("div");
  meta.className = "clip-meta";
  meta.append(badges);
  text.append(when, meta);

  const reveal = document.createElement("button");
  reveal.className = "clip-action clip-reveal";
  reveal.title = "Show in folder";
  reveal.setAttribute("aria-label", "Show in folder");
  reveal.innerHTML = FOLDER_ICON;
  reveal.addEventListener("click", (e) => {
    e.stopPropagation();
    revealFile({ name: clip.name });
  });
  reveal.addEventListener("keydown", (e) => e.stopPropagation());

  const tagButton = document.createElement("button");
  tagButton.className = "clip-action clip-tags";
  tagButton.title = "Tags";
  tagButton.setAttribute("aria-label", "Tags");
  tagButton.innerHTML = TAG_ICON;
  tagButton.addEventListener("click", (e) => {
    e.stopPropagation();
    openTagsDialog([clip.name], (changes) => applyTags([clip.name], changes));
  });
  tagButton.addEventListener("keydown", (e) => e.stopPropagation());

  const remove = document.createElement("button");
  remove.className = "clip-action clip-delete";
  remove.title = `Move to the ${TRASH_NAME}`;
  remove.setAttribute("aria-label", `Delete clip`);
  remove.innerHTML = TRASH_ICON;
  remove.addEventListener("click", (e) => {
    e.stopPropagation();
    deleteClip(clip.name);
  });
  remove.addEventListener("keydown", (e) => e.stopPropagation());

  const exportRow = document.createElement("div");
  exportRow.className = "clip-export-row";
  exportRow.append(exported, origin);
  li.append(thumb, text, exportRow, tagButton, reveal, remove);
  li.draggable = true;
  li.addEventListener("dragstart", (e) => {
    if (state.hovering) stopHover(state.hovering.thumb);
    e.dataTransfer.setData(CLIP_DRAG_TYPE, clip.name);
    e.dataTransfer.effectAllowed = "copy";
  });
  li.addEventListener("mousedown", (e) => { if (e.shiftKey) e.preventDefault(); }); // no text selected
  li.addEventListener("click", (e) => clickClip(clip.name, e));
  li.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(clip.name); }
  });
  thumb.addEventListener("mouseenter", (e) => startHover(clip.name, thumb, e));
  thumb.addEventListener("mousemove", (e) => moveHover(thumb, e));
  thumb.addEventListener("mouseleave", () => stopHover(thumb));
  updateItem(li, clip);
  return li;
}

// The file manager, with the file selected.
async function revealFile(body) {
  try {
    await api("api/reveal", body);
  } catch (err) {
    setStatus(err.message, true);
  }
}

function linkButton(className, onClick) {
  const button = document.createElement("button");
  button.className = `clip-export ${className}`;
  button.innerHTML = LINK_ICON + "<span></span>";
  button.addEventListener("click", (e) => {
    e.stopPropagation();
    onClick();
  });
  button.addEventListener("keydown", (e) => e.stopPropagation());
  return button;
}

// Scrolls a clip in the list into view and makes it flash (not selected).
function highlightClip(name) {
  const li = [...list.children].find((item) => item.dataset.name === name);
  if (!li) return;
  li.scrollIntoView({ block: "nearest", behavior: "smooth" });
  li.classList.remove("flash");
  void li.offsetWidth; // restart the animation
  li.classList.add("flash");
}

function shortWhen(seconds) {
  return new Date(seconds * 1000).toLocaleString(undefined,
    { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function updateItem(li, clip) {
  // An export goes by its file name (they'd all show their export time).
  const from = clip.exported_from;
  const stem = clip.name.replace(/\.[^.]+$/, "");
  li.querySelector(".when").textContent = from ? stem : formatWhen(clip.mtime);
  li.querySelector(".when").title = from ? clip.name : formatWhen(clip.mtime); // when cut short
  li.querySelector(".when").classList.toggle("named", !!from);
  li.querySelector(".size").textContent = formatSize(clip.size);
  li.querySelector(".length").textContent = formatDuration(clip.duration);
  li.querySelector(".length").hidden = clip.duration == null;
  const badges = li.querySelector(".badges");
  badges.replaceChildren();
  // Its tags: ClipEm's own (colored as the status they were), then the user's.
  const tags = clipTags(clip);
  badges.title = tags.length ? `Tags: ${tags.join(", ")}` : "";
  for (const tag of tags) {
    const badge = document.createElement("span");
    const status = TAG_STATUS[tag];
    badge.className = status ? `badge status-${status}` : `badge tag${BUILT_IN_TAGS.includes(tag) ? "" : " custom"}`;
    badge.textContent = tag;
    badge.title = tag === "Edited And Exported" && clip.exported ? `Exported ${shortWhen(clip.exported)}` : tag;
    badges.append(badge);
  }
  for (const [key, label] of [["tracks_file", "+tracks"], ["small_file", "+small"]]) {
    if (clip[key]) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = label;
      badges.append(badge);
    }
  }
  const exported = li.querySelector(".clip-export:not(.clip-origin)");
  const origin = li.querySelector(".clip-origin");
  const last = clip.last_export;
  exported.hidden = !last;
  origin.hidden = !from;
  exported.parentElement.hidden = !last && !from;
  if (last) {
    exported.dataset.file = last.name;
    exported.dataset.path = last.path;
    exported.dataset.listed = last.in_folder ? "1" : "";
    exported.title = last.in_folder
      ? `Show ${last.name} in the list (exported ${shortWhen(last.time)})`
      : `Show ${last.name} in its folder (exported ${shortWhen(last.time)})`;
    exported.querySelector("span").textContent = `Last Exported As ${last.name}`;
  }
  if (from) {
    origin.dataset.clip = from.name;
    origin.title = `Show the clip this was exported from: ${from.name}`;
    // With seconds, as the original clip's own date shows them.
    origin.querySelector("span").textContent = `Exported From ${formatWhen(from.time)}`;
  }
  li.classList.toggle("selected", clip.name === state.selected);
  li.classList.toggle("picked", state.picked.size > 1 && state.picked.has(clip.name));
  li.setAttribute("aria-selected", String(clip.name === state.selected || state.picked.has(clip.name)));
}

// ClipEm's own tags (clip_tags.py), in their order; the badge colors of the
// statuses they were.
const BUILT_IN_TAGS = ["Not Exported", "Edited Not Exported", "Edited And Exported", "Exported Video"];
const TAG_STATUS = { "Edited Not Exported": "edited", "Edited And Exported": "exported", "Exported Video": "video" };
const TAG_MAX = 32;

// The tags ClipEm gives a clip (clip_tags.auto_tags).
function autoTags(clip) {
  if (clip.exported_from) return ["Exported Video"];
  if (clip.exported != null) return ["Edited And Exported"];
  return clip.edited ? ["Not Exported", "Edited Not Exported"] : ["Not Exported"];
}

function clipTags(clip) {
  return Array.isArray(clip.tags) ? clip.tags : autoTags(clip);
}

// A tag as typed (clip_tags.clean), or "".
function cleanTag(text) {
  return String(text || "").replace(/\s+/g, " ").trim().slice(0, TAG_MAX).trim();
}

function sameTag(a, b) {
  return a.toLowerCase() === b.toLowerCase();
}

const LINK_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6.8 9.2a2.6 2.6 0 0 0 3.7 0l2.3-2.3a2.6 2.6 0 0 0-3.7-3.7l-1 1M9.2 6.8a2.6 2.6 0 0 0-3.7 0L3.2 9.1a2.6 2.6 0 0 0 3.7 3.7l1-1"/></svg>';

const TRASH_NAME = /Windows/.test(navigator.userAgent) ? "Recycle Bin" : "Trash";
const FOLDER_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.75 4.25v8a1 1 0 0 0 1 1h10.5a1 1 0 0 0 1-1v-6.5a1 1 0 0 0-1-1H8L6.5 3.25H2.75a1 1 0 0 0-1 1z"/></svg>';
const TAG_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.25 2.25h5.2l6.3 6.3-5.2 5.2-6.3-6.3z"/><circle cx="5.25" cy="5.25" r="1.1"/></svg>';
const TRASH_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 4h11M6 4V2.5h4V4M4 4l.7 9.5h6.6L12 4M6.6 6.5v4.5M9.4 6.5v4.5"/></svg>';

function relatedFiles(clip) {
  return [clip.tracks_file, clip.small_file, clip.extra_file, clip.inputs_file].filter(Boolean);
}

const DELETE_DETAILS = "Saved edits, tags and export history for these clips will also be removed.";

async function deleteClip(name) {
  const clip = state.clips.find((c) => c.name === name);
  if (!clip) return;
  const copies = relatedFiles(clip);
  const also = copies.length ? `\n\nRelated files: ${copies.join(", ")}` : "";
  if (!window.confirm(`Move ${name} to the ${TRASH_NAME}?${also}\n\n${DELETE_DETAILS}`)) return;
  if (!await releaseFiles([name])) return;
  try {
    const result = await api("api/delete", { name, undo: true });
    offerUndo(result, 1);
    await loadClips();
    setStatus(`Moved ${name} to the ${TRASH_NAME}.`);
  } catch (err) {
    await loadClips();
    setStatus(`Couldn't delete ${name}: ${err.message}`, true);
  }
}

// Renames the clip and its copies (clip_browser.rename_clip), then opens it
// again under its new name. Its file is let go of first, as for a delete.
async function renameClip(name, typed) {
  const stem = name.replace(/\.[^.]+$/, "");
  const wanted = typed.trim();
  if (!wanted || wanted === stem) {
    if (state.selected === name) $("out-name").value = stem;
    return;
  }
  const wasOpen = state.selected === name;
  if (!await releaseFiles([name])) return;
  let renamed = null;
  let error = null;
  try {
    renamed = (await api("api/rename", { name, to: wanted })).name;
  } catch (err) {
    error = err;
  }
  await loadClips(wasOpen ? renamed || name : null);
  if (error) setStatus(`Couldn't rename ${name}: ${error.message}`, true);
  else setStatus(`Renamed to ${renamed}`);
}

// ---------------------------------------------------------------------------
// Filters (the rows under the title): words in the name or game, game, day
// or hour, tags, and whether exports are listed
// ---------------------------------------------------------------------------

const DAY_MS = 24 * 3600 * 1000;
const filters = { search: "", game: "", date: "", tags: [], exports: true };
const NO_GAME = "none:"; // the Game filter's "Not Detected" - no game name has the colon
const filterControls = {
  game: $("filter-game"), date: $("filter-date"), exports: $("filter-exports"),
};
// The Status filter's saved choices, as the tags they became.
const STATUS_TAGS = { todo: "Not Exported", edited: "Edited Not Exported", exported: "Edited And Exported",
  video: "Exported Video" };
// Remembered for next time: not the search or date (an hour or day that's
// gone by would hide everything new).
const SAVED_FILTERS = ["game", "tags", "exports"];

function loadSavedFilters() {
  try {
    const saved = JSON.parse(localStorage.getItem(FILTERS_KEY) || "{}");
    for (const key of ["game", "exports"]) {
      if (typeof saved[key] === typeof filters[key]) filters[key] = saved[key];
    }
    if (Array.isArray(saved.tags)) filters.tags = saved.tags.filter((t) => typeof t === "string" && t);
    else if (STATUS_TAGS[saved.status]) filters.tags = [STATUS_TAGS[saved.status]]; // before tags
  } catch (err) { /* storage unavailable or garbled - the defaults */ }
  filterControls.exports.checked = filters.exports;
}

function saveFilters() {
  try {
    localStorage.setItem(FILTERS_KEY, JSON.stringify(Object.fromEntries(SAVED_FILTERS.map((k) => [k, filters[k]]))));
  } catch (err) { /* storage unavailable - just not remembered */ }
}

// Whether the clip has every one of the tags.
function hasTags(clip, tags) {
  const own = clipTags(clip);
  return tags.every((tag) => own.some((t) => sameTag(t, tag)));
}

function searchTerms() {
  return filters.search.toLowerCase().split(/\s+/).filter(Boolean);
}

function dayKey(when) {
  const d = new Date(when);
  return `day:${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function hourStart(when) {
  const d = new Date(when);
  d.setMinutes(0, 0, 0);
  return d.getTime();
}

function dayName(when) {
  const key = dayKey(when);
  const yesterday = new Date();
  yesterday.setDate(yesterday.getDate() - 1);
  if (key === dayKey(Date.now())) return "Today";
  if (key === dayKey(yesterday)) return "Yesterday";
  return new Date(when).toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
}

function hourName(start) {
  const time = new Date(start).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return `${dayName(start)} ${time}`;
}

// Whether a clip is in the date filter's day, or hour ("hour:<start ms>").
function inDate(clip, value) {
  const when = clip.mtime * 1000;
  if (value.startsWith("hour:")) {
    const start = Number(value.slice(5));
    return when >= start && when < start + 3600 * 1000;
  }
  return dayKey(when) === value;
}

function matchesFilters(clip, terms = searchTerms()) {
  if (terms.length) {
    const text = `${clip.name} ${clip.game || ""}`.toLowerCase();
    if (!terms.every((term) => text.includes(term))) return false;
  }
  if (filters.tags.length && !hasTags(clip, filters.tags)) return false;
  if (filters.game && (clip.game || NO_GAME) !== filters.game) return false;
  if (filters.date && !inDate(clip, filters.date)) return false;
  // Exports ticked (the default) lists the editor's exports with the clips.
  return filters.exports || !clip.exported_from;
}

function filtering() {
  return !!(searchTerms().length || filters.game || filters.date || filters.tags.length || !filters.exports);
}

function visibleClips() {
  const terms = searchTerms();
  return filtering() ? state.clips.filter((clip) => matchesFilters(clip, terms)) : state.clips;
}

function countUp(map, key, label) {
  const entry = map.get(key) || { label, count: 0 };
  entry.count += 1;
  map.set(key, entry);
}

// Fills a <select> with [{value, label}] or [{group, options}], unless it
// already has them (rebuilding it would close it while it's open).
function setOptions(select, items) {
  const signature = JSON.stringify(items);
  if (select.dataset.signature === signature) return;
  select.dataset.signature = signature;
  const option = ({ value, label }) => new Option(label, value);
  select.replaceChildren(new Option("All", ""), ...items.map((item) => {
    if (!item.group) return option(item);
    const group = document.createElement("optgroup");
    group.label = item.group;
    group.append(...item.options.map(option));
    return group;
  }));
}

// The games and dates the clips have, with how many of each. One that's
// picked stays listed (with 0) after its clips are gone or its hour is past.
function renderFilterOptions() {
  const games = new Map();
  const undetected = new Map();
  const days = new Map();
  const hours = new Map();
  const since = Date.now() - DAY_MS;
  for (const clip of state.clips) {
    const when = clip.mtime * 1000;
    if (clip.game) countUp(games, clip.game, clip.game);
    else countUp(undetected, NO_GAME, "Not Detected");
    countUp(days, dayKey(when), dayName(when));
    if (when >= since) {
      const start = hourStart(when);
      countUp(hours, `hour:${start}`, hourName(start));
    }
  }
  if (filters.game === NO_GAME) {
    if (!undetected.size) undetected.set(NO_GAME, { label: "Not Detected", count: 0 });
  } else if (filters.game && !games.has(filters.game)) {
    games.set(filters.game, { label: filters.game, count: 0 });
  }
  if (filters.date.startsWith("hour:") && !hours.has(filters.date)) {
    hours.set(filters.date, { label: hourName(Number(filters.date.slice(5))), count: 0 });
  } else if (filters.date.startsWith("day:") && !days.has(filters.date)) {
    const [y, m, d] = filters.date.slice(4).split("-").map(Number);
    days.set(filters.date, { label: dayName(new Date(y, m - 1, d).getTime()), count: 0 });
  }
  const options = (map) => [...map].map(([value, { label, count }]) => ({ value, label: `${label} (${count})` }));
  // The games A-Z, then "Not Detected" for the clips without one.
  const gameOptions = options(games).sort((a, b) => a.value.localeCompare(b.value, undefined, { sensitivity: "base" }))
    .concat(options(undetected));
  // Newest first; keys of the same kind sort by time as text too.
  const newest = (a, b) => (a.value < b.value ? 1 : a.value > b.value ? -1 : 0);
  const hourOptions = [...hours].sort((a, b) => Number(b[0].slice(5)) - Number(a[0].slice(5)))
    .map(([value, { label, count }]) => ({ value, label: `${label} (${count})` }));
  const dateItems = [];
  if (hourOptions.length) dateItems.push({ group: "Last 24 hours", options: hourOptions });
  if (days.size) dateItems.push({ group: "Days", options: options(days).sort(newest) });
  setOptions(filterControls.game, gameOptions);
  setOptions(filterControls.date, dateItems);
  renderTagFilter();
  for (const key of ["game", "date"]) {
    filterControls[key].value = filters[key];
    filterControls[key].classList.toggle("active", !!filters[key]);
  }
}

for (const [key, control] of Object.entries(filterControls)) {
  control.addEventListener("change", () => {
    filters[key] = control.type === "checkbox" ? control.checked : control.value;
    saveFilters();
    renderList();
  });
}

// The Tags filter: a checkbox for each tag a clip has (and any ticked),
// with how many of the clips Show Exports lists have it - ClipEm's own
// first, then the user's A-Z. Shows the clips with every one ticked.
function renderTagFilter() {
  const listed = filters.exports ? state.clips : state.clips.filter((clip) => !clip.exported_from);
  const counts = new Map();
  for (const clip of state.clips) for (const tag of clipTags(clip)) if (!counts.has(tag)) counts.set(tag, 0);
  for (const tag of filters.tags) if (![...counts.keys()].some((t) => sameTag(t, tag))) counts.set(tag, 0);
  for (const clip of listed) for (const tag of clipTags(clip)) counts.set(tag, counts.get(tag) + 1);
  const rank = (tag) => (BUILT_IN_TAGS.includes(tag) ? BUILT_IN_TAGS.indexOf(tag) : BUILT_IN_TAGS.length);
  const tags = [...counts.keys()].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b, undefined, { sensitivity: "base" }));
  const menu = $("filter-tags-menu");
  const signature = JSON.stringify([tags.map((t) => [t, counts.get(t)]), filters.tags]);
  if (menu.dataset.signature !== signature) {
    menu.dataset.signature = signature;
    menu.replaceChildren(...tags.map((tag) => {
      const label = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = tag;
      box.checked = filters.tags.some((t) => sameTag(t, tag));
      box.addEventListener("change", () => {
        filters.tags = box.checked ? [...filters.tags, tag] : filters.tags.filter((t) => !sameTag(t, tag));
        saveFilters();
        renderList();
      });
      label.append(box, `${tag} (${counts.get(tag)})`);
      return label;
    }));
    if (!tags.length) menu.append(Object.assign(document.createElement("span"), { className: "muted", textContent: "No tags yet" }));
  }
  const button = $("filter-tags");
  button.textContent = filters.tags.length ? filters.tags.join(", ") : "All";
  button.title = filters.tags.length ? `Clips with every one of: ${filters.tags.join(", ")}` : "Every clip";
  button.classList.toggle("active", filters.tags.length > 0);
  $("filter-tags-wrap").classList.toggle("active", filters.tags.length > 0);
}

function setTagMenuOpen(open) {
  $("filter-tags-menu").hidden = !open;
  $("filter-tags").setAttribute("aria-expanded", String(open));
}

$("filter-tags").addEventListener("click", () => setTagMenuOpen($("filter-tags-menu").hidden));
document.addEventListener("mousedown", (e) => {
  if (!$("filter-tags-menu").hidden && !$("filter-tags-wrap").contains(e.target)) setTagMenuOpen(false);
});
$("filter-tags-wrap").addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("filter-tags-menu").hidden) {
    e.stopPropagation();
    setTagMenuOpen(false);
    $("filter-tags").focus();
  }
});

function searchChanged(e) {
  if (filters.search === e.target.value) return;
  filters.search = e.target.value;
  e.target.classList.toggle("active", !!searchTerms().length);
  renderList();
}
$("filter-search").addEventListener("input", searchChanged);
$("filter-search").addEventListener("search", searchChanged); // its clear button, and Escape
$("filter-search").addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !e.target.value) e.target.blur(); // Escape with text clears it (a search box's own)
  if (e.key === "Enter") e.target.blur();
});

loadSavedFilters();

// The filter button: shows or tucks away the filters (which still apply -
// the count says "x of y"). Remembered.
function setFiltersShown(shown) {
  $("clip-filters").hidden = !shown;
  $("toggle-filters").setAttribute("aria-pressed", String(shown));
  try {
    localStorage.setItem(FILTERS_HIDDEN_KEY, shown ? "" : "1");
  } catch (err) { /* storage unavailable - just not remembered */ }
}

$("toggle-filters").addEventListener("click", () => setFiltersShown($("clip-filters").hidden));
try {
  if (localStorage.getItem(FILTERS_HIDDEN_KEY)) setFiltersShown(false);
} catch (err) { /* storage unavailable */ }

function renderList() {
  renderFilterOptions();
  const shown = visibleClips();
  const existing = new Map([...list.children].map((li) => [li.dataset.name, li]));
  const wanted = shown.map((clip) => {
    const li = existing.get(clip.name) || clipItem(clip);
    existing.delete(clip.name);
    updateItem(li, clip);
    return li;
  });
  for (const li of existing.values()) {
    if (state.hovering && state.hovering.thumb.parentElement === li) stopHover(state.hovering.thumb);
    li.remove();
  }
  wanted.forEach((li, index) => {
    if (list.children[index] !== li) list.insertBefore(li, list.children[index] || null);
  });
  // A clip a filter hides isn't one a bulk action should touch.
  const names = new Set(shown.map((clip) => clip.name));
  for (const name of [...state.picked]) if (!names.has(name)) state.picked.delete(name);
  renderBulkBar();
  const total = state.clips.length;
  $("clip-count").textContent = !total ? "" : filtering() ? `${shown.length} of ${total}` : `${total}`;
  $("empty").textContent = total ? "No clips match these filters." : EMPTY_TEXT;
  $("empty").hidden = shown.length > 0;
}

// ---------------------------------------------------------------------------
// Picking several clips (Ctrl/Cmd-click one by one, Shift-click a range,
// Ctrl+A all shown) and the bulk bar: Delete All, Move All, Set Tags
// ---------------------------------------------------------------------------

function shownNames() {
  return [...list.children].map((li) => li.dataset.name);
}

// A click on a clip: a plain one opens it alone; Ctrl/Cmd adds it to the
// picked clips (or takes it out); Shift picks every clip shown from the last
// one clicked to it. The one clicked opens either way (taking one out keeps
// what's open).
function clickClip(name, event) {
  const toggle = event.ctrlKey || event.metaKey;
  if (event.shiftKey) {
    const names = shownNames();
    const anchor = names.includes(state.anchor) ? state.anchor : names.includes(state.selected) ? state.selected : name;
    const [from, to] = [names.indexOf(anchor), names.indexOf(name)].sort((a, b) => a - b);
    const range = names.slice(from, to + 1);
    state.picked = new Set(toggle ? [...state.picked, ...range] : range);
    state.anchor = anchor;
    renderBulkBar();
    select(name);
    return;
  }
  state.anchor = name;
  if (toggle) {
    if (!state.picked.size && state.selected && shownNames().includes(state.selected)) state.picked.add(state.selected);
    if (state.picked.has(name)) {
      state.picked.delete(name);
      renderBulkBar();
      return;
    }
    state.picked.add(name);
    renderBulkBar();
    select(name);
    return;
  }
  state.picked = new Set([name]);
  renderBulkBar();
  select(name);
}

function pickAll() {
  state.picked = new Set(shownNames());
  renderBulkBar();
}

// Back to just the open clip.
function clearPicked() {
  state.picked = new Set(state.selected ? [state.selected] : []);
  state.anchor = state.selected;
  renderBulkBar();
}

// The picked clips, in the list's order - a bulk action's (2 or more).
function pickedNames() {
  return state.picked.size > 1 ? shownNames().filter((name) => state.picked.has(name)) : [];
}

// ClipEm's window's folder dialog (editor-window/main.js) - null if cancelled.
function chooseFolder(defaultPath, title) {
  return window.clipem.chooseFolder(defaultPath, title);
}

const bulk = { moveTo: null, tags: null }; // what Move All and Set Tags were given
const bulkAction = $("bulk-action");
const BULK_LABELS = Object.fromEntries([...bulkAction.options].map((o) => [o.value, o.text]));

function resetBulk() {
  bulk.moveTo = null;
  bulk.tags = null;
  bulkAction.value = "";
  bulkAction.title = "";
  for (const option of bulkAction.options) option.text = BULK_LABELS[option.value];
  renderBulkBar();
}

function bulkReady() {
  const action = bulkAction.value;
  return action === "delete" || (action === "move" && !!bulk.moveTo) || (action === "tags" && !!bulk.tags);
}

function renderBulkBar() {
  const names = pickedNames();
  // Set Tags was worked out for other clips: choose it again for these.
  if (bulk.tags && bulk.tagsFor !== JSON.stringify(names)) resetBulk();
  $("bulk-bar").hidden = names.length < 2;
  $("bulk-count").textContent = `${names.length} selected`;
  $("bulk-ok").disabled = !bulkReady();
  // Move All needs ClipEm's own window (its folder dialog).
  const move = bulkAction.querySelector('option[value="move"]');
  const noMove = !(window.clipem && window.clipem.chooseFolder);
  if (move.hidden !== noMove) move.hidden = noMove; // only when it changes: that closes the list
  for (const li of list.children) {
    const name = li.dataset.name;
    li.classList.toggle("picked", names.length > 1 && state.picked.has(name));
    li.setAttribute("aria-selected", String(name === state.selected || (names.length > 1 && state.picked.has(name))));
  }
}

function setOptionText(value, text) {
  bulkAction.querySelector(`option[value="${value}"]`).text = text;
}

bulkAction.addEventListener("change", async () => {
  const action = bulkAction.value;
  bulk.moveTo = null;
  bulk.tags = null;
  bulkAction.title = "";
  for (const option of bulkAction.options) option.text = BULK_LABELS[option.value];
  renderBulkBar();
  if (action === "move") {
    let path = null;
    try {
      path = await chooseFolder(state.folder, "Move clips to");
    } catch (err) {
      setStatus(err.message, true);
    }
    if (bulkAction.value !== "move") return; // changed again meanwhile
    if (!path) {
      resetBulk();
      return;
    }
    bulk.moveTo = path;
    setOptionText("move", `Move All → ${path}`);
    bulkAction.title = path;
  } else if (action === "tags") {
    openTagsDialog(pickedNames(), (changes) => {
      if (bulkAction.value !== "tags") return;
      if (!changes.add.length && !changes.remove.length) {
        resetBulk();
        return;
      }
      bulk.tags = changes;
      bulk.tagsFor = JSON.stringify(pickedNames());
      setOptionText("tags", `Set Tags (+${changes.add.length} / −${changes.remove.length})`);
      renderBulkBar();
    }, () => { if (bulkAction.value === "tags" && !bulk.tags) resetBulk(); });
  }
  renderBulkBar();
});

$("bulk-ok").addEventListener("click", () => {
  const names = pickedNames();
  if (!bulkReady() || names.length < 2) return;
  // All of it - a move's progress checks and the list's refresh after it
  // too - goes before the thumbnails.
  return userJob(runBulk(names, bulkAction.value));
});

async function runBulk(names, action) {
  if (action === "delete") {
    if (!(await deleteClips(names))) return; // not confirmed: still picked
  } else if (action === "move") await moveClips(names, bulk.moveTo);
  else if (action === "tags") await applyTags(names, bulk.tags);
  resetBulk();
  clearPicked();
}

$("bulk-clear").addEventListener("click", () => clearPicked());

// Lets go of the clips' files (the hover preview, and the editor if one's
// open) before they're deleted, moved or renamed - its last edit saved
// first, while the clip's still where the save looks for it.
async function releaseFiles(names) {
  if (state.hovering) stopHover(state.hovering.thumb);
  hoverVideo.removeAttribute("src");
  hoverVideo.load();
  if (state.selected && names.includes(state.selected)) {
    if (!await finishEdits()) return false;
    closeClip();
    player.removeAttribute("src");
    player.load();
  }
  return true;
}

async function deleteClips(names) {
  const lines = names.map((name) => {
    const clip = state.clips.find((c) => c.name === name);
    const copies = clip ? relatedFiles(clip) : [];
    return copies.length ? `${name} (and ${copies.join(", ")})` : name;
  });
  if (!window.confirm(`Move these ${names.length} clips to the ${TRASH_NAME}?\n\n${lines.join("\n")}\n\n${DELETE_DETAILS}`)) return false;
  if (!await releaseFiles(names)) return false;
  try {
    const result = await api("api/delete-many", { names, undo: true });
    offerUndo(result, names.length);
    await loadClips();
    if (result.failed.length) {
      setStatus(`Couldn't delete ${result.failed.map(([name, why]) => `${name} (${why})`).join(", ")}`, true);
    } else {
      setStatus(`Moved ${names.length} clips to the ${TRASH_NAME}.`);
    }
  } catch (err) {
    await loadClips();
    setStatus(`Couldn't delete the clips: ${err.message}`, true);
  }
  return true;
}

const MOVE_POLL_MS = 300;

async function moveClips(names, to) {
  if (!await releaseFiles(names)) return false;
  let status;
  try {
    status = await api("api/move", { names, to });
    while (status.running) {
      if (status.total) setStatus(`Moving clips... ${Math.floor((status.done * 100) / status.total)}%`);
      else setStatus("Moving clips...");
      await new Promise((done) => setTimeout(done, MOVE_POLL_MS));
      status = await api("api/move-status");
    }
  } catch (err) {
    await loadClips();
    setStatus(`Couldn't move the clips: ${err.message}`, true);
    return;
  }
  await loadClips();
  if (status.error) {
    setStatus(`Couldn't move the clips: ${status.error}`, true);
    return;
  }
  const { moved, skipped, failed } = status.result;
  const parts = [`Moved ${moved.length} ${moved.length === 1 ? "clip" : "clips"} to ${to}.`];
  if (skipped.length) parts.push(`Already there, so left here: ${skipped.join(", ")}.`);
  if (failed.length) parts.push(`Couldn't move ${failed.map(([name, why]) => `${name} (${why})`).join(", ")}.`);
  setStatus(parts.join(" "), skipped.length > 0 || failed.length > 0);
}

async function applyTags(names, changes) {
  if (!changes || (!changes.add.length && !changes.remove.length)) return;
  state.tagChanges++;
  try {
    const result = await api("api/tags", { names, add: changes.add, remove: changes.remove });
    state.knownTags = result.known_tags;
    for (const clip of state.clips) if (result.clips[clip.name]) clip.tags = result.clips[clip.name];
    renderList();
    setStatus(names.length === 1 ? `Tags saved for ${names[0]}.` : `Tags saved for ${names.length} clips.`);
  } catch (err) {
    setStatus(`Couldn't save the tags: ${err.message}`, true);
  }
}

// ---------------------------------------------------------------------------
// The tags dialog: the tags on the clips (one on only some of them shows
// "2 of 3" - clicking it puts it on all), a box for a new one, and every tag
// used before. Nothing changes until Save, which hands onSave({add, remove}).
// ---------------------------------------------------------------------------

const tagsDialog = $("tags-dialog");
let tagEdit = null; // {names, counts, add: Set, remove: Set, extra: [], onSave, onCancel}

function openTagsDialog(names, onSave, onCancel = () => {}) {
  const clips = names.map((name) => state.clips.find((c) => c.name === name)).filter(Boolean);
  if (!clips.length) return;
  const counts = new Map();
  for (const clip of clips) for (const tag of clipTags(clip)) counts.set(tag, (counts.get(tag) || 0) + 1);
  tagEdit = { names: clips.map((c) => c.name), counts, add: new Set(), remove: new Set(), extra: [], onSave, onCancel };
  $("tags-for").textContent = clips.length === 1 ? clips[0].name : `${clips.length} clips`;
  $("tags-input").value = "";
  renderTagsDialog();
  tagsDialog.showModal();
  $("tags-input").focus();
}

function knownTags() {
  const tags = [...BUILT_IN_TAGS];
  for (const tag of [...state.knownTags, ...(tagEdit ? tagEdit.extra : [])]) {
    if (!tags.some((t) => sameTag(t, tag))) tags.push(tag);
  }
  return tags;
}

// How many of the clips will have the tag after Save.
function tagCount(tag) {
  if (tagEdit.remove.has(tag)) return 0;
  if (tagEdit.add.has(tag)) return tagEdit.names.length;
  return tagEdit.counts.get(tag) || 0;
}

function stageAdd(text) {
  const typed = cleanTag(text);
  if (!typed) return;
  const tag = knownTags().find((t) => sameTag(t, typed))
    || [...tagEdit.counts.keys()].find((t) => sameTag(t, typed)) || typed;
  if (!knownTags().includes(tag)) tagEdit.extra.push(tag);
  tagEdit.remove.delete(tag);
  if ((tagEdit.counts.get(tag) || 0) < tagEdit.names.length) tagEdit.add.add(tag);
  renderTagsDialog();
}

function stageRemove(tag) {
  tagEdit.add.delete(tag);
  if (tagEdit.counts.get(tag)) tagEdit.remove.add(tag);
  renderTagsDialog();
}

function tagChip(tag, { count, onClick, onRemove, removeTitle }) {
  const chip = document.createElement("span");
  chip.className = "tag-chip";
  chip.dataset.tag = tag;
  const status = TAG_STATUS[tag];
  if (status) chip.classList.add(`status-${status}`);
  const total = tagEdit.names.length;
  const label = document.createElement("button");
  label.type = "button";
  label.className = "tag-label";
  label.textContent = tag;
  if (count != null && count > 0 && count < total) {
    chip.classList.add("partial");
    label.append(Object.assign(document.createElement("small"), { textContent: ` ${count} of ${total}` }));
    label.title = `On ${count} of ${total} clips - click to put it on all of them`;
  } else if (count === total) {
    chip.classList.add("on");
    label.title = total === 1 ? "On this clip" : "On every one of these clips";
  } else {
    label.title = "Click to add";
  }
  label.addEventListener("click", onClick);
  chip.append(label);
  if (onRemove) {
    const x = document.createElement("button");
    x.type = "button";
    x.className = "tag-remove";
    x.title = removeTitle;
    x.setAttribute("aria-label", removeTitle);
    x.textContent = "×";
    x.addEventListener("click", onRemove);
    chip.append(x);
  }
  return chip;
}

function renderTagsDialog() {
  const all = knownTags();
  for (const tag of tagEdit.counts.keys()) if (!all.includes(tag)) all.push(tag);
  const applied = all.filter((tag) => tagCount(tag) > 0);
  $("tags-applied").replaceChildren(...applied.map((tag) => tagChip(tag, {
    count: tagCount(tag),
    onClick: () => stageAdd(tag),
    onRemove: () => stageRemove(tag),
    removeTitle: `Take ${tag} off`,
  })));
  $("tags-none").hidden = applied.length > 0;
  $("tags-known").replaceChildren(...knownTags().map((tag) => tagChip(tag, {
    count: tagCount(tag),
    onClick: () => stageAdd(tag),
    onRemove: BUILT_IN_TAGS.includes(tag) || tagEdit.extra.includes(tag) ? null : () => forgetTag(tag),
    removeTitle: `Remove the tag ${tag} from every clip`,
  })));
}

async function forgetTag(tag) {
  const count = state.clips.filter((clip) => clipTags(clip).some((t) => sameTag(t, tag))).length;
  if (!window.confirm(`Remove the tag ${tag} from ${count} ${count === 1 ? "clip" : "clips"}?`)) return;
  state.tagChanges++;
  try {
    const result = await api("api/tag-forget", { tag });
    state.knownTags = result.known_tags;
    for (const clip of state.clips) if (Array.isArray(clip.tags)) clip.tags = clip.tags.filter((t) => !sameTag(t, tag));
    if (tagEdit) {
      tagEdit.counts.delete(tag);
      tagEdit.add.delete(tag);
      tagEdit.remove.delete(tag);
      renderTagsDialog();
    }
    // Neither in the filter any more.
    filters.tags = filters.tags.filter((t) => !sameTag(t, tag));
    saveFilters();
    renderList();
    setStatus(`Removed the tag ${tag}.`);
  } catch (err) {
    setStatus(`Couldn't remove the tag ${tag}: ${err.message}`, true);
  }
}

function closeTagsDialog(saved) {
  const edit = tagEdit;
  tagEdit = null;
  if (tagsDialog.open) tagsDialog.close();
  if (!edit) return;
  if (saved) edit.onSave({ add: [...edit.add], remove: [...edit.remove] });
  else edit.onCancel();
}

$("tags-add").addEventListener("click", () => {
  stageAdd($("tags-input").value);
  $("tags-input").value = "";
  $("tags-input").focus();
});
$("tags-input").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault(); // not the form's Save
  if (!cleanTag(e.target.value)) return;
  stageAdd(e.target.value);
  e.target.value = "";
});
$("tags-form").addEventListener("submit", (e) => {
  e.preventDefault();
  closeTagsDialog(true);
});
$("tags-cancel").addEventListener("click", () => closeTagsDialog(false));
tagsDialog.addEventListener("cancel", (e) => { // Escape
  e.preventDefault();
  closeTagsDialog(false);
});
// Closed some other way. (The event comes a moment after close(): by then
// the dialog may have been opened again, for another edit.)
tagsDialog.addEventListener("close", () => { if (tagEdit && !tagsDialog.open) closeTagsDialog(false); });

// ---------------------------------------------------------------------------
// Hover to play (with sound), move to scrub
// ---------------------------------------------------------------------------

function fractionAt(thumb, event) {
  const rect = thumb.getBoundingClientRect();
  return Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
}

let seekFrame = null;
function seekHover() {
  seekFrame = null;
  const hover = state.hovering;
  if (!hover || !isFinite(hoverVideo.duration)) return;
  hoverVideo.currentTime = hover.fraction * hoverVideo.duration;
}

function scheduleSeek() {
  if (seekFrame === null) seekFrame = requestAnimationFrame(seekHover);
}

function playHover() {
  hoverVideo.muted = !state.soundAllowed;
  hoverVideo.play().catch((err) => {
    if (err && err.name === "NotAllowedError" && !hoverVideo.muted) {
      // Autoplay with sound blocked until the page is clicked - play muted
      // for now and say how to get sound.
      state.soundAllowed = false;
      $("sound-banner").hidden = false;
      hoverVideo.muted = true;
      hoverVideo.play().catch(() => {});
    }
  });
}

function startHover(name, thumb, event) {
  player.pause();
  state.hovering = { name, thumb, fraction: fractionAt(thumb, event) };
  const url = mediaUrl(name);
  if (!hoverVideo.src.endsWith(url)) {
    hoverVideo.src = url;
  }
  thumb.insertBefore(hoverVideo, thumb.querySelector(".scrub"));
  thumb.querySelector(".scrub").style.width = `${state.hovering.fraction * 100}%`;
  if (isFinite(hoverVideo.duration)) {
    scheduleSeek();
    playHover();
  } else {
    hoverVideo.addEventListener("loadedmetadata", () => {
      if (state.hovering && state.hovering.name === name) {
        scheduleSeek();
        playHover();
      }
    }, { once: true });
  }
}

function moveHover(thumb, event) {
  if (!state.hovering || state.hovering.thumb !== thumb) return;
  state.hovering.fraction = fractionAt(thumb, event);
  thumb.querySelector(".scrub").style.width = `${state.hovering.fraction * 100}%`;
  scheduleSeek();
}

function stopHover(thumb) {
  if (state.hovering && state.hovering.thumb === thumb) state.hovering = null;
  hoverVideo.pause();
  if (hoverVideo.parentElement === thumb) hoverVideo.remove();
  const scrub = thumb.querySelector(".scrub");
  if (scrub) scrub.style.width = "0";
}

document.addEventListener("click", () => {
  if (state.soundAllowed) return;
  state.soundAllowed = true;
  $("sound-banner").hidden = true;
  if (state.hovering) playHover();
}, { capture: true });

// ---------------------------------------------------------------------------
// Showing and hiding the sidebar
// ---------------------------------------------------------------------------

function setSidebarHidden(hidden) {
  document.body.classList.toggle("sidebar-hidden", hidden);
  $("toggle-sidebar").setAttribute("aria-pressed", String(!hidden));
  if (hidden && state.hovering) stopHover(state.hovering.thumb);
  try {
    localStorage.setItem(SIDEBAR_KEY, hidden ? "1" : "");
  } catch (err) { /* storage unavailable - just not remembered */ }
  window.dispatchEvent(new Event("resize"));
}

// Dragging its right edge; the width's remembered. Double-click: the default.
function setSidebarWidth(width) {
  const sidebar = $("sidebar");
  if (width) sidebar.style.width = `${Math.round(width)}px`; // CSS min/max-width keep it sane
  else sidebar.style.removeProperty("width");
  window.dispatchEvent(new Event("resize"));
}

$("sidebar-resizer").addEventListener("keydown", (e) => {
  if (!["ArrowLeft", "ArrowRight", "Home"].includes(e.key)) return;
  e.preventDefault();
  e.stopPropagation();
  if (e.key === "Home") return $("sidebar-resizer").dispatchEvent(new Event("dblclick"));
  setSidebarWidth($("sidebar").offsetWidth + (e.key === "ArrowRight" ? 24 : -24));
  try { localStorage.setItem(SIDEBAR_WIDTH_KEY, String($("sidebar").offsetWidth)); } catch { /* unavailable */ }
});

$("sidebar-resizer").addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  e.preventDefault();
  const handle = e.currentTarget;
  const startX = e.clientX;
  const startWidth = $("sidebar").getBoundingClientRect().width;
  handle.setPointerCapture(e.pointerId);
  document.body.classList.add("resizing-sidebar");
  const move = (ev) => setSidebarWidth(startWidth + ev.clientX - startX);
  const up = () => {
    handle.removeEventListener("pointermove", move);
    handle.removeEventListener("pointerup", up);
    handle.removeEventListener("pointercancel", up);
    document.body.classList.remove("resizing-sidebar");
    try {
      localStorage.setItem(SIDEBAR_WIDTH_KEY, String(Math.round($("sidebar").getBoundingClientRect().width)));
    } catch (err) { /* storage unavailable - just not remembered */ }
  };
  handle.addEventListener("pointermove", move);
  handle.addEventListener("pointerup", up);
  handle.addEventListener("pointercancel", up);
});

$("sidebar-resizer").addEventListener("dblclick", () => {
  setSidebarWidth(null);
  try {
    localStorage.removeItem(SIDEBAR_WIDTH_KEY);
  } catch (err) { /* storage unavailable */ }
});

try {
  const saved = Number(localStorage.getItem(SIDEBAR_WIDTH_KEY));
  if (saved > 0) setSidebarWidth(saved);
} catch (err) { /* storage unavailable */ }

$("toggle-sidebar").addEventListener("click", () => {
  setSidebarHidden(!document.body.classList.contains("sidebar-hidden"));
});

try {
  if (localStorage.getItem(SIDEBAR_KEY)) setSidebarHidden(true);
} catch (err) { /* storage unavailable */ }

function typingIn(target) {
  return target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement
    || target instanceof HTMLSelectElement;
}

document.addEventListener("keydown", (e) => {
  if (tagsDialog.open) return;
  // Ctrl+A picks every clip shown; Escape goes back to the open one.
  if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "a" && !typingIn(e.target)
      && (e.target === document.body || $("sidebar").contains(e.target))) {
    e.preventDefault();
    pickAll();
    return;
  }
  if (e.key === "Escape" && state.picked.size > 1 && !typingIn(e.target)) {
    clearPicked();
    return;
  }
  if (typingIn(e.target) || e.ctrlKey || e.metaKey || e.altKey) return;
  // Keep Tab available for normal keyboard navigation.
  if (e.key === "F6" && !e.shiftKey) {
    e.preventDefault();
    setSidebarHidden(!document.body.classList.contains("sidebar-hidden"));
    return;
  }
  if (!["ArrowUp", "ArrowDown"].includes(e.key)) return;
  const shown = visibleClips();
  const index = shown.findIndex((c) => c.name === state.selected);
  const next = shown[index + (e.key === "ArrowDown" ? 1 : -1)];
  if (next) {
    e.preventDefault();
    state.picked = new Set([next.name]);
    state.anchor = next.name;
    renderBulkBar();
    select(next.name);
    list.querySelector(`[data-name="${CSS.escape(next.name)}"]`)?.scrollIntoView({ block: "nearest" });
  }
});

// ---------------------------------------------------------------------------
// Changing the folder (ClipEm's own window has a folder dialog)
// ---------------------------------------------------------------------------

if (window.clipem && window.clipem.chooseFolder) {
  const button = $("change-folder");
  button.hidden = false;
  button.addEventListener("click", async () => {
    try {
      const path = await window.clipem.chooseFolder(state.folder);
      if (!path) return; // cancelled
      if (!await finishEdits()) return;
      closeClip();
      const shown = await api("api/folder", { path });
      listRequest++;
      state.clips = [];
      state.selected = null;
      state.picked = new Set();
      await loadClips();
      setStatus(`Viewing clips in ${path}`);
      folderOffer(shown.folder, shown.clip_folder);
    } catch (err) {
      setStatus(err.message, true);
    }
  });
}

// After Change folder, when it isn't where OBS saves clips: offer to save
// new clips there too (clip_browser.py's api/clip-folder, the same change as
// Settings > Clip Output). In the page, not a dialog; existing clips stay put.
function samePath(a, b) {
  const norm = (p) => String(p || "").replace(/[\\/]+$/, "");
  return navigator.platform.startsWith("Win") ? norm(a).toLowerCase() === norm(b).toLowerCase() : norm(a) === norm(b);
}

function folderOffer(folder, clipFolder) {
  const box = $("folder-offer");
  const text = $("folder-offer-text");
  const yes = $("folder-offer-yes");
  const no = $("folder-offer-no");
  box.classList.remove("error");
  if (!folder || !clipFolder || samePath(folder, clipFolder)) {
    box.hidden = true;
    return;
  }
  const show = (message, yesLabel, noLabel, onYes, error = false) => {
    text.textContent = message;
    box.classList.toggle("error", error);
    yes.hidden = !yesLabel;
    yes.textContent = yesLabel || "";
    yes.disabled = false;
    no.textContent = noLabel;
    yes.onclick = onYes;
    no.onclick = () => { box.hidden = true; };
    box.hidden = false;
  };
  const restart = async () => {
    yes.disabled = true;
    text.textContent = "Restarting OBS...";
    try {
      await api("api/restart-obs", {});
      show("OBS restarted - new clips are saved here.", null, "OK");
    } catch (err) {
      show(err.message, "Try again", "Later", restart, true);
    }
  };
  const apply = async () => {
    yes.disabled = true;
    try {
      const result = await api("api/clip-folder", { path: folder });
      await loadClips();
      if (result.result === "queued") {
        show("Saved. Restart OBS to start saving new clips here.", "Restart OBS now", "Later", restart);
      } else {
        show("New clips will be saved here.", null, "OK");
      }
    } catch (err) {
      show(`Couldn't change the clips folder: ${err.message}`, "Try again", "Not now", apply, true);
    }
  };
  show("Save new clips here too?", "Make this the clips folder", "Not now", apply);
}

// ---------------------------------------------------------------------------
// Loading
// ---------------------------------------------------------------------------

function selectedClip() {
  return state.clips.find((c) => c.name === state.selected) || null;
}

// Settings > Use Dark Mode and its colors (clip_browser.py's api/theme),
// polled so a Save there shows here straight away. Tells editor.js, whose
// canvases read the colors when they draw.
async function loadTheme() {
  let theme;
  try {
    theme = await api("api/theme");
  } catch (err) {
    return; // loadClips reports ClipEm being unreachable
  }
  const root = document.documentElement;
  let style = $("custom-colors");
  if (!style) {
    style = document.head.appendChild(document.createElement("style"));
    style.id = "custom-colors";
  }
  if (root.dataset.theme === theme.theme && style.textContent === theme.css) return;
  root.dataset.theme = theme.theme;
  style.textContent = theme.css;
  document.dispatchEvent(new Event("clipem-theme"));
}

// A <select> being chosen from - open, or just used: a refresh redraw would
// replace it and close it. Runs redraw once it's let go of instead (true), or
// returns false when nothing is.
function afterChoosing(redraw) {
  const active = document.activeElement;
  if (!active || active.tagName !== "SELECT" || !active.isConnected) return false;
  if (!active.dataset.redrawPending) {
    active.dataset.redrawPending = "1";
    active.addEventListener("blur", () => {
      delete active.dataset.redrawPending;
      redraw();
    }, { once: true });
  }
  return true;
}

// The file a clip is edited from (clip_browser.file_to_edit): its
// "-extra.mkv", else its "-tracks.mkv", else the clip - or null if it isn't listed.
function editSource(clips, name) {
  const clip = clips.find((c) => c.name === name);
  return clip ? clip.extra_file || clip.tracks_file || clip.name : null;
}

// open: the clip to open if none is (one just renamed), else the newest.
let listRequest = 0;
async function loadClips(open = null) {
  const request = ++listRequest;
  try {
    // Tags saved while the list was on its way may not be in it: ask again
    // (not just skip it - a rename's, delete's or move's list has to be shown).
    let data;
    for (let tries = 0; ; tries++) {
      const tagChanges = state.tagChanges;
      data = await api("api/clips");
      if (tagChanges === state.tagChanges || tries >= 3) break;
    }
    if (request !== listRequest) return;
    if (state.folder && !samePath(state.folder, data.folder)) {
      if (!await finishEdits()) return;
      closeClip();
      state.picked.clear();
    }
    const newest = data.clips[0] && data.clips[0].name;
    const hadNewest = state.clips[0] && state.clips[0].name;
    const first = state.clips.length === 0 && state.selected === null;
    const loaded = state.selected && editSource(state.clips, state.selected);
    state.clips = data.clips;
    state.knownTags = data.known_tags || [];
    if (state.folder && !samePath(state.folder, data.folder)) $("folder-offer").hidden = true;
    state.folder = data.folder;
    const folderBox = $("folder-path");
    folderBox.value = data.folder;
    folderBox.title = data.folder;
    renderList();
    // Edit Now in the clip-saved window (clip_browser.take_open_request).
    if (data.open && data.clips.some((c) => c.name === data.open)) {
      select(data.open);
      window.focus();
    } else if (!selectedClip()) {
      // First load (or the selected clip was deleted): open the latest one.
      state.selected = null;
      const pick = open && data.clips.some((c) => c.name === open) ? open : newest;
      if (pick) select(pick);
      else renderDetails();
    } else if (loaded !== editSource(state.clips, state.selected)) {
      // Its "-extra.mkv"/"-tracks.mkv" was finished after it was opened
      // (they're written just after the clip): open it again from that.
      const name = state.selected;
      state.selected = null; // or select() takes it as already open
      select(name);
    } else {
      if (!first && newest && newest !== hadNewest) setStatus(`New clip: ${newest}`);
      // Only a refresh: not while a dropdown is open (redrawing it would close it).
      if (!afterChoosing(renderDetails)) renderDetails();
    }
  } catch (err) {
    setStatus(`Can't reach ClipEm: ${err.message}`, true);
  }
}
