"use strict";

// Serialize writes and keep the current project open until its last change is durable.
const SAVE_DELAY_MS = 400;
let revision = 0;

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
        saveStatus("Unsaved", true);
        setStatus("Couldn't save the edit: " + err.message, true);
      }
      return false;
    }
  });
  return ed.saving;
}

async function finishEdits() {
  if (!ed.dirty) return true;
  if (ed.saveTimer || !$("retry-save").hidden) return flushSave();
  return ed.saving;
}

$("retry-save").addEventListener("click", async () => {
  if (await flushSave()) setStatus("");
});

window.addEventListener("beforeunload", (event) => {
  if (!ed.dirty || !ed.name) return;
  if (ed.saveTimer) flushSave();
  event.preventDefault();
  event.returnValue = true;
});
