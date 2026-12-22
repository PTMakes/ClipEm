"use strict";

// The editor's keyboard shortcuts, and the "?" list where they're looked up
// and changed. Changed keys are kept with the workspace (workspace.js's prefs),
// as {action id: [key, ...]}; an action that isn't in it has its own keys.
//
// A key is written "Ctrl+Shift+Z": Ctrl (or Cmd), Alt, Shift, then
// KeyboardEvent.key, letters in capitals. Shift is left out of a symbol, which
// already says so ("?", not "Shift+?").

// run: what it does; returns false if there was nothing to do, which leaves the
// key alone. repeats: also while the key is held. anytime: without a clip open.
// textKey: used while typing, so it can't be a plain letter.
const SHORTCUTS = [
  { id: "play", label: "Play or pause", keys: ["Space"], run: () => togglePlay() },
  { id: "frame-back", label: "Step one frame back. Hold to scrub faster", keys: ["ArrowLeft"], repeats: true,
    run: (e) => seek(position() - arrowStep(e)) },
  { id: "frame-forward", label: "Step one frame forward. Hold to scrub faster", keys: ["ArrowRight"], repeats: true,
    run: (e) => seek(position() + arrowStep(e)) },
  { id: "jump-back", label: "Jump back five seconds", keys: ["Shift+ArrowLeft"], repeats: true, run: () => seek(position() - 5) },
  { id: "jump-forward", label: "Jump ahead five seconds", keys: ["Shift+ArrowRight"], repeats: true,
    run: () => seek(position() + 5) },
  { id: "trim-start", label: "Set the trim start at the playhead", keys: ["I"],
    run: () => change(() => { ed.trim[0] = clamp(position(), 0, ed.trim[1] - MIN_SPAN); }) },
  { id: "trim-end", label: "Set the trim end at the playhead", keys: ["O"],
    run: () => change(() => { ed.trim[1] = clamp(position(), ed.trim[0] + MIN_SPAN, duration()); }) },
  { id: "remove", label: "Remove the selected range, item or volume change", keys: ["Delete", "Backspace"], run: removeSelected },
  { id: "undo", label: "Undo", textKey: true, keys: ["Ctrl+Z"], repeats: true, run: () => undo() },
  { id: "redo", label: "Redo", textKey: true, keys: ["Ctrl+Shift+Z", "Ctrl+Y"], repeats: true, run: () => redo() },
  { id: "marker", label: "Add or remove a marker", keys: ["M"], run: () => toggleMarker(position()) },
  { id: "snap", label: "Toggle snapping", keys: ["S"], run: () => $("snap").click() },
  { id: "original", label: "Hold to preview the original video and sound", keys: ["B"],
    run: (e) => { heldForOriginal = e.code; compareOriginal(true); } },
  { id: "split", label: "Split the caption at the text cursor", keys: ["Ctrl+Enter"], textKey: true }, // captions.js
  { id: "clip-list", label: "Show or hide the clip list", keys: ["F6"], anytime: true,
    run: () => setSidebarHidden(!document.body.classList.contains("sidebar-hidden")) },
  { id: "clip-up", label: "Open the clip above", keys: ["ArrowUp"], anytime: true, repeats: true, run: () => stepClip(-1) },
  { id: "clip-down", label: "Open the clip below", keys: ["ArrowDown"], anytime: true, repeats: true, run: () => stepClip(1) },
  { id: "all-clips", label: "Select every clip in the list", keys: ["Ctrl+A"], anytime: true, run: (e) => {
    if (e.target !== document.body && !$("sidebar").contains(e.target)) return false;
    pickAll();
  } },
  { id: "help", label: "Show this list", keys: ["?"], anytime: true, run: () => $("help").click() },
];
const FIXED_CONTROLS = [
  ["Esc", "Clear the selection or close a menu"], ["Drag", "Select a timeline range or trim using the end handles"],
  ["Alt + drag", "Select just the left or right stereo channel"],
  ["Ctrl + wheel", "Zoom the timeline around the pointer"],
  ["Right-click", "Open timeline actions or enter a slider value"],
  ["Double-click", "Reset volume sliders and resize dividers"],
  ["Drag caption", "Move subtitles on the video, or retime on the timeline by the middle or an end"],
  ["Drag caption time", "Slide it in the transcript - with Shift, finer"],
];
// Keys with a meaning of their own everywhere (menus, buttons, the clipboard).
const RESERVED_KEYS = ["Escape", "Tab", "Shift+Tab", "Enter", "Ctrl+C", "Ctrl+V", "Ctrl+X"];

function safeWhileTyping(key) {
  return /^(Ctrl|Alt)\+|^(Shift\+)?F\d+$/.test(key);
}

function shortcutKeys(action) {
  const own = prefs.keys && prefs.keys[action.id];
  if (!Array.isArray(own)) return action.keys;
  // Earlier versions allowed printable keys for Undo and Redo.
  return own.filter((key) => typeof key === "string" && (!action.textKey || safeWhileTyping(key)));
}

// The key pressed, as written above - "" for a modifier on its own.
function pressedKey(e) {
  if (!e.key || ["Control", "Shift", "Alt", "Meta", "AltGraph", "Dead", "Process", "Unidentified"].includes(e.key)) return "";
  const letter = e.key.toLowerCase() !== e.key.toUpperCase();
  const symbol = e.key.length === 1 && !letter;
  // AltGr arrives as Ctrl + Alt on Windows, and is part of the symbol it types.
  const altGr = e.key.length === 1 && e.getModifierState && e.getModifierState("AltGraph");
  const parts = [];
  if ((e.ctrlKey || e.metaKey) && !altGr) parts.push("Ctrl");
  if (e.altKey && !altGr) parts.push("Alt");
  if (e.shiftKey && !symbol) parts.push("Shift");
  parts.push(e.key === " " ? "Space" : e.key.length === 1 ? e.key.toUpperCase() : e.key);
  return parts.join("+");
}

const KEY_LABELS = { ArrowLeft: "←", ArrowRight: "→", ArrowUp: "↑", ArrowDown: "↓", PageUp: "Page Up", PageDown: "Page Down" };
function keyLabel(key) {
  const [, modifiers, last] = /^((?:(?:Ctrl|Alt|Shift)\+)*)(.+)$/s.exec(key) || [null, "", key];
  return modifiers.replaceAll("+", " + ") + (KEY_LABELS[last] || last);
}

function shortcutFor(e, id) {
  const key = pressedKey(e);
  return !!key && shortcutKeys(SHORTCUTS.find((action) => action.id === id)).includes(key);
}

// " (Ctrl + Z)" for a tooltip, or "" when the action has no key.
function keyHint(id, before = " (", after = ")") {
  const [key] = shortcutKeys(SHORTCUTS.find((action) => action.id === id));
  return key ? before + keyLabel(key) + after : "";
}

function showKeyHints() {
  for (const [id, text, action] of [
    ["undo", "Undo last edit", "undo"], ["redo", "Redo last edit", "redo"], ["play", "Play or pause", "play"],
    ["snap", "Snap edits to nearby boundaries", "snap"], ["add-marker", "Add or remove a marker at the playhead", "marker"],
    ["original", "Hold to compare the unedited recording", "original"], ["help", "Keyboard shortcuts and controls", "help"],
  ]) $(id).title = text + keyHint(action);
}

// --- What the keys do ------------------------------------------------------------

function removeSelected() {
  if (ed.item) deleteItem(ed.item);
  else if (ed.selection && ed.selection.track === null) removeSelection();
  else if (activeRegion()) deleteRegion();
  else return false;
}

function stepClip(step) {
  const shown = visibleClips();
  const next = shown[shown.findIndex((c) => c.name === state.selected) + step];
  if (!next) return false;
  state.picked = new Set([next.name]);
  state.anchor = next.name;
  renderBulkBar();
  select(next.name);
  list.querySelector(`[data-name="${CSS.escape(next.name)}"]`)?.scrollIntoView({ block: "nearest" });
}

let heldForOriginal = null; // the key (KeyboardEvent.code) held for the original
window.addEventListener("keyup", (e) => {
  if (heldForOriginal === null || e.code !== heldForOriginal) return;
  heldForOriginal = null;
  compareOriginal(false);
});

// Whether what's focused has a use of its own for this key.
function typingIn(e) {
  const t = e.target;
  if (t instanceof HTMLTextAreaElement || t.isContentEditable) return true;
  if (t instanceof HTMLSelectElement) return !(e.ctrlKey || e.metaKey);
  if (!(t instanceof HTMLInputElement) || ["checkbox", "radio", "button", "color"].includes(t.type)) return false;
  return t.type !== "range" || /^(Arrow|Page|Home$|End$)/.test(e.key); // a slider is moved with these
}

// Does what the key is for. False if it's for nothing here.
function runShortcut(e) {
  const key = pressedKey(e);
  const action = key && SHORTCUTS.find((a) => a.run && shortcutKeys(a).includes(key));
  if (!action || (!ed.info && !action.anytime)) return false;
  if (e.repeat && !action.repeats) return true;
  return action.run(e) !== false;
}

// Space works even with a button, slider, dropdown or clip focused - except
// while typing text. Captured first so nothing else sees it.
function spaceForShortcut(e) {
  if (e.key !== " " || document.querySelector("dialog[open]")) return false;
  const t = e.target;
  if (t instanceof HTMLTextAreaElement || t.isContentEditable) return false;
  if (t instanceof HTMLInputElement && !["range", "checkbox", "radio", "button"].includes(t.type)) return false;
  const key = pressedKey(e);
  return SHORTCUTS.some((a) => a.run && (ed.info || a.anytime) && shortcutKeys(a).includes(key));
}

window.addEventListener("keydown", (e) => {
  if (!spaceForShortcut(e)) return;
  e.preventDefault();
  e.stopPropagation();
  runShortcut(e);
}, { capture: true });

// A focused button would otherwise click on release.
window.addEventListener("keyup", (e) => {
  if (!spaceForShortcut(e)) return;
  e.preventDefault();
  e.stopPropagation();
}, { capture: true });

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") $("actions").hidden = true;
  if (e.defaultPrevented || typingIn(e) || document.querySelector("dialog[open]")) return;
  if (e.key === "Escape") {
    if (state.picked.size > 1) clearPicked();
    if (!ed.info) return;
    ed.selection = null;
    ed.region = null;
    ed.item = null;
    renderTimeline();
    renderPanel();
  } else if (runShortcut(e)) e.preventDefault();
});

// --- The list, and changing them ---------------------------------------------------

const guide = $("guide");
const guideSearch = guide.querySelector("input");
let listeningFor = null; // the action whose next key press becomes its key

function guideNote(text) {
  $("guide-note").textContent = text || "Click a key to change it.";
}

// Gives the action these keys, taking them from any other that has them.
// Returns the names of those left without any.
function setShortcut(action, keys) {
  const changed = { ...prefs.keys };
  const without = [];
  for (const other of SHORTCUTS) {
    if (other === action) continue;
    const had = shortcutKeys(other);
    const left = had.filter((key) => !keys.includes(key));
    if (left.length === had.length) continue;
    changed[other.id] = left;
    if (!left.length) without.push(other.label);
  }
  if (keys.join() === action.keys.join()) delete changed[action.id];
  else changed[action.id] = keys;
  remember({ keys: changed });
  showKeyHints();
  if (ed.info) renderTimeline(); // the handles' and captions' tooltips
  return without;
}

function useShortcut(action, keys) {
  const without = setShortcut(action, keys);
  listeningFor = null;
  guideNote(without.length ? `Changed. No key now: ${without.join(", ")}.` : "Changed.");
  renderGuide(action.id);
}

// The arrows, small in most fonts, in a larger size.
function keyParts(text) {
  return text.split(/([←→↑↓])/).filter(Boolean).map((part) => /[←→↑↓]/.test(part) ? el("span", "arrow", part) : part);
}

// focus: the action whose key button gets the focus back.
function renderGuide(focus = null) {
  const query = guideSearch.value.trim().toLowerCase();
  const found = (keys, label) => `${keys} ${label}`.toLowerCase().includes(query);
  const rows = [];
  for (const action of SHORTCUTS) {
    const keys = shortcutKeys(action).map(keyLabel).join(" / ");
    if (!found(keys, action.label)) continue;
    const row = el("dt");
    const button = el("button", listeningFor === action ? "listening" : null, listeningFor === action ? "Press a key…" : null);
    if (listeningFor !== action) button.append(...keyParts(keys || "None"));
    button.dataset.shortcut = action.id;
    button.title = "Change this key";
    button.setAttribute("aria-label", `${action.label}: ${keys || "no key"}. Change`);
    button.onclick = () => {
      listeningFor = listeningFor === action ? null : action;
      guideNote(listeningFor && "Press the new key, or Esc to cancel.");
      renderGuide(action.id);
    };
    row.append(button);
    if (shortcutKeys(action).join() !== action.keys.join()) {
      const reset = el("button", null, "↺");
      reset.title = `Reset to ${action.keys.map(keyLabel).join(" / ")}`;
      reset.setAttribute("aria-label", `${action.label}: reset the key`);
      reset.onclick = () => useShortcut(action, action.keys);
      row.append(reset);
    }
    rows.push(row, el("dd", null, action.label));
  }
  for (const [control, label] of FIXED_CONTROLS) {
    if (found(control, label)) rows.push(el("dt", null, control), el("dd", null, label));
  }
  guide.querySelector("dl").replaceChildren(...rows);
  if (focus) guide.querySelector(`[data-shortcut="${focus}"]`)?.focus();
}

window.addEventListener("keydown", (e) => {
  if (!listeningFor) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  const action = listeningFor;
  const key = pressedKey(e);
  if (!key || e.repeat) return;
  if (key === "Escape") {
    listeningFor = null;
    guideNote();
    renderGuide(action.id);
  } else if (RESERVED_KEYS.includes(key)) {
    guideNote(`${keyLabel(key)} can't be used. Press another key.`);
  } else if (action.textKey && !safeWhileTyping(key)) {
    guideNote("This one is used while typing: add Ctrl or Alt, or use a function key.");
  } else {
    useShortcut(action, [key]);
  }
}, { capture: true });
// The release of the key just chosen (Space, on the focused button).
window.addEventListener("keyup", (e) => {
  if (guide.open && e.key === " " && e.target.dataset?.shortcut) e.preventDefault();
}, { capture: true });

guideSearch.oninput = () => { listeningFor = null; guideNote(); renderGuide(); };
$("guide-close").onclick = () => guide.close();
$("guide-reset").onclick = () => {
  listeningFor = null;
  remember({ keys: {} });
  showKeyHints();
  if (ed.info) renderTimeline();
  guideNote("Every key is back to what it was.");
  renderGuide();
};
guide.addEventListener("close", () => { if (!guide.open) listeningFor = null; });
$("help").onclick = () => {
  guideSearch.value = "";
  listeningFor = null;
  guideNote();
  renderGuide();
  guide.showModal();
  guideSearch.focus();
};

// A click outside closes it - not a drag that started inside (selecting text).
function outsideGuide(e) {
  const box = guide.getBoundingClientRect();
  return e.target === guide && (e.clientX < box.left || e.clientX >= box.right || e.clientY < box.top || e.clientY >= box.bottom);
}
let pressedOutsideGuide = false;
guide.addEventListener("pointerdown", (e) => { pressedOutsideGuide = outsideGuide(e); });
guide.addEventListener("click", (e) => { if (pressedOutsideGuide && outsideGuide(e)) guide.close(); });
