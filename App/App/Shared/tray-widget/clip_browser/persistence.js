"use strict";

// Serialize writes and keep the current project open until its last change is durable.
const SAVE_DELAY_MS = 400;
let revision = 0;
let saveError = null; // the last save's, until one works
let keptUnsaved = null; // the clip (ed.key) whose failed save was answered with Keep editing

function saveStatus(message, failed = false) {
  $("save-state").textContent = message;
  $("save-state").dataset.phase = failed ? "failed" : message;
  $("save-state").classList.toggle("error", failed);
  $("retry-save").hidden = !failed;
}

function scheduleSave() {
  if (!ed.key) return;
  revision++;
  ed.dirty = true;
  saveStatus("Unsaved");
  clearTimeout(ed.saveTimer);
  ed.saveTimer = setTimeout(flushSave, SAVE_DELAY_MS);
}

function saveBody() {
  return { name: ed.name, key: ed.key, project: project(), edited: !isUnedited(), applied: ed.appliedCaptions };
}

function flushSave() {
  clearTimeout(ed.saveTimer);
  ed.saveTimer = null;
  if (!ed.name) return ed.saving;
  const current = ++revision;
  const body = structuredClone(saveBody());
  const { name, key } = body;
  ed.dirty = true;
  saveStatus("Saving…");
  ed.saving = ed.saving.then(async () => {
    try {
      const result = await api("api/project", body);
      if (key !== ed.key || current !== revision) return false;
      ed.dirty = false;
      saveError = keptUnsaved = null;
      saveStatus("Saved");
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
      return true;
    } catch (err) {
      if (key === ed.key && current === revision) {
        ed.dirty = true;
        saveError = err;
        saveStatus("Unsaved", true);
        setStatus("Couldn't save the edit: " + err.message, true);
      }
      return false;
    }
  });
  return ed.saving;
}

// Saves what isn't yet, before the clip is left. If that can't be done, asks
// what to do with it. False: stay on this clip.
async function finishEdits() {
  // Again if there was another change while it saved.
  for (let tries = 0; ed.dirty && tries < 5; tries++) {
    await (ed.saveTimer || !$("retry-save").hidden ? flushSave() : ed.saving);
    if (ed.dirty && !$("retry-save").hidden) return resolveSaveProblem();
  }
  return !ed.dirty;
}

function discardEdits() {
  clearTimeout(ed.saveTimer);
  ed.saveTimer = null;
  revision++; // a save still under way no longer counts
  ed.dirty = false;
  ed.pending = null;
  saveError = keptUnsaved = null;
  saveStatus("");
}

let saveProblem = null; // the question being asked now, if any
function resolveSaveProblem() {
  saveProblem = saveProblem || askSaveProblem().finally(() => { saveProblem = null; });
  return saveProblem;
}

// The clip's file was replaced since it was opened (ClipEm finishes a new clip
// after saving it), or the save failed some other way.
async function askSaveProblem() {
  const dialog = $("save-problem");
  while (ed.dirty) {
    const key = ed.key;
    const changed = saveError?.code === "clip-changed";
    dialog.querySelector("p").textContent = changed
      ? "The clip's file changed after you opened it. Your changes can be used on the new file, or discarded."
      : (saveError ? saveError.message : "The changes couldn't be saved.");
    dialog.querySelector('[value="retry"]').hidden = changed;
    dialog.querySelector('[value="apply"]').hidden = !changed;
    const answer = await new Promise((resolve) => {
      dialog.onclick = (e) => { if (e.target.value) dialog.close(e.target.value); };
      dialog.onclose = () => resolve(dialog.returnValue || "keep");
      dialog.returnValue = "";
      dialog.showModal();
    });
    if (key !== ed.key) return false;
    if (answer === "discard") {
      discardEdits();
      return true;
    }
    if (answer === "keep") {
      keptUnsaved = key;
      return false;
    }
    try {
      if (answer === "apply") {
        const fresh = await api("api/project?name=" + encodeURIComponent(ed.name));
        if (key !== ed.key) return false;
        ed.key = fresh.key;
      }
      if (await flushSave()) return true;
    } catch (err) {
      saveError = err;
    }
  }
  return true;
}

$("retry-save").addEventListener("click", async () => {
  const { name } = ed;
  if (await flushSave()) setStatus("");
  else if (ed.dirty && saveError?.code === "clip-changed" && await resolveSaveProblem()) {
    setStatus("");
    if (ed.name === name) select(name, true); // as its file is now
  }
});

window.addEventListener("beforeunload", (event) => {
  if (!ed.dirty || !ed.name) return;
  if (ed.saveTimer) flushSave();
  event.preventDefault();
  event.returnValue = true;
});
