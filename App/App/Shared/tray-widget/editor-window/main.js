"use strict";

// ClipEm's editor window: run by clip_browser.py with ClipEm's own Electron
// (Installer/editor_window.py) as
//   <electron> <this folder> --clipem-profile=<dir> --clipem-icon=<png> [--clipem-parent-pid=<pid>]
// with the editor page in CLIPEM_EDITOR_URL: it has the page's token in it, and
// other users can read a command line.
// It shows that one page - ClipEm's local editor on 127.0.0.1 - in a
// maximized window with ClipEm's name and icon, and nothing else. A second
// launch with the same profile just brings the open window to the front. It
// closes if clip_browser.py (the parent pid, which serves the page) is gone,
// so a window whose server has died never stays around to be brought back.
//
// package.json's desktopName sets the window's app id on Linux (Wayland),
// matching the clipem-editor.desktop entry clip_browser.py writes, so the
// taskbar shows ClipEm's icon.

const fs = require("fs");
const path = require("path");
const { execFile } = require("child_process");
const { pathToFileURL } = require("url");
const { app, BrowserWindow, ClipboardItem, Menu, clipboard, dialog, ipcMain } = require("electron");

function arg(name) {
  const prefix = `--clipem-${name}=`;
  const found = process.argv.find((a) => a.startsWith(prefix));
  return found ? found.slice(prefix.length) : null;
}

const url = process.env.CLIPEM_EDITOR_URL;
delete process.env.CLIPEM_EDITOR_URL; // not for the programs this starts
const profile = arg("profile");
const icon = arg("icon");
const parentPid = Number(arg("parent-pid")) || null;
const PARENT_POLL_MS = 2000;
const FOCUS_CHECK_MS = 200;

if (!url || !/^http:\/\/127\.0\.0\.1:\d+\//.test(url)) {
  console.error("ClipEm editor window: CLIPEM_EDITOR_URL must be ClipEm's local editor page.");
  app.exit(2);
} else {
  start();
}

function start() {
  const origin = new URL(url).origin;
  if (profile) app.setPath("userData", profile);
  app.setName("ClipEm Editor");
  // Hover-to-play has sound from the first hover, no click needed.
  app.commandLine.appendSwitch("autoplay-policy", "no-user-gesture-required");
  if (process.platform === "win32") app.setAppUserModelId("ClipEm.Editor");
  // macOS keeps its default menu - copy/paste shortcuts live there.
  if (process.platform !== "darwin") Menu.setApplicationMenu(null);

  if (!app.requestSingleInstanceLock()) {
    app.quit();
    return;
  }

  let win = null;
  app.on("second-instance", () => {
    if (win) bringToFront(win);
  });

  if (parentPid) {
    setInterval(() => {
      try {
        process.kill(parentPid, 0);
      } catch (err) {
        if (err.code === "ESRCH") app.quit();
      }
    }, PARENT_POLL_MS);
  }

  app.whenReady().then(() => {
    if (process.platform === "darwin" && icon && app.dock) app.dock.setIcon(icon);
    win = new BrowserWindow({
      width: 1440,
      height: 900,
      title: "ClipEm Editor",
      icon: icon || undefined,
      autoHideMenuBar: true,
      show: false, // shown maximized, below
      webPreferences: {
        contextIsolation: true, nodeIntegration: false, sandbox: true, spellcheck: false,
        preload: path.join(__dirname, "preload.js"),
      },
    });
    // Only ClipEm's own page: no pop-ups, no navigating anywhere else.
    win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    win.webContents.on("will-navigate", (event, target) => {
      if (new URL(target).origin !== origin) event.preventDefault();
    });
    // A pending write can defer close. Wait for it before closing, and
    // give the user a way back to the edit when the write failed.
    let waitingForSave = false;
    win.webContents.on("will-prevent-unload", async () => {
      if (waitingForSave || !win) return;
      waitingForSave = true;
      const current = win;
      try {
        // It asks what to do itself if they can't be saved: false is "Keep editing".
        const done = await current.webContents.executeJavaScript("finishEdits()");
        if (done && !current.isDestroyed()) current.close();
      } catch (err) {
        console.error("Could not finish saving the edit", err);
        if (!current.isDestroyed() && dialog.showMessageBoxSync(current, {
          type: "warning", message: "The latest edit could not be saved.",
          buttons: ["Keep editing", "Discard and close"], defaultId: 0, cancelId: 0,
        }) === 1) current.destroy();
      } finally {
        waitingForSave = false;
      }
    });
    win.on("closed", () => { win = null; });
    win.maximize();
    win.show();
    win.loadURL(url);
  });

  // "Export As": the page asks for a save path (preload.js); only ClipEm's
  // own page, and only one dialog at a time on this window.
  ipcMain.handle("clipem:save-as", async (event, options) => {
    if (!win || new URL(event.senderFrame.url).origin !== origin) return null;
    const result = await dialog.showSaveDialog(win, {
      title: "Export As",
      defaultPath: (options && options.defaultPath) || undefined,
      filters: [{ name: "MP4 video", extensions: ["mp4"] }],
      properties: ["showOverwriteConfirmation", "createDirectory"],
    });
    return result.canceled || !result.filePath ? null : result.filePath;
  });

  // The clip list's folder button: pick another folder to view clips from
  // (or, titled by the page, one to move clips to).
  ipcMain.handle("clipem:choose-folder", async (event, options) => {
    if (!win || new URL(event.senderFrame.url).origin !== origin) return null;
    const result = await dialog.showOpenDialog(win, {
      title: (options && typeof options.title === "string" && options.title.slice(0, 80)) || "Choose a clips folder",
      defaultPath: (options && options.defaultPath) || undefined,
      properties: ["openDirectory", "createDirectory"],
    });
    return result.canceled || !result.filePaths.length ? null : result.filePaths[0];
  });

  // An export's "Copy": the video onto the clipboard as a file, to paste
  // into Discord (or a folder). Only a file that's there, from ClipEm's page.
  ipcMain.handle("clipem:copy-file", async (event, filePath) => {
    if (!win || new URL(event.senderFrame.url).origin !== origin) return { error: "Not allowed." };
    const stat = typeof filePath === "string" && path.isAbsolute(filePath)
      ? fs.statSync(filePath, { throwIfNoEntry: false }) : null;
    if (!stat || !stat.isFile()) return { error: "That export isn't there any more." };
    try {
      await copyFileToClipboard(filePath);
      return { ok: true };
    } catch (err) {
      console.error(`ClipEm editor window: couldn't copy ${filePath}: ${err.message}`);
      return { error: "Couldn't copy the video to the clipboard." };
    }
  });

  app.on("window-all-closed", () => app.quit());
}

// A file on the clipboard the way the system's file manager puts it there,
// which is what Discord's paste takes: Windows' file list (CF_HDROP) and
// macOS' file URL have no Electron API, so PowerShell and osascript set them
// (the path goes in an environment variable, never into the script). Linux
// has the text/uri-list type - Electron's own clipboard, which on Wayland
// only takes a write that follows a click in the window, as this one does -
// of the document portal's copy, for sandboxed apps (sharedWithSandboxes).
function copyFileToClipboard(filePath) {
  if (process.platform === "win32") {
    return run("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command",
      "Set-Clipboard -LiteralPath $env:CLIPEM_COPY"], filePath);
  }
  if (process.platform === "darwin") {
    return run("osascript", ["-e", 'set the clipboard to (POSIX file (system attribute "CLIPEM_COPY"))'], filePath);
  }
  return sharedWithSandboxes(filePath).then((shared) => {
    const uris = `${pathToFileURL(shared).href}\r\n`;
    return clipboard.write([new ClipboardItem({ "text/uri-list": new Blob([uris], { type: "text/uri-list" }) })]);
  });
}

// Where Flatpak apps (Discord from Flathub, say) can read the file - as
// file_clipboard.shared_with_sandboxes does for the clip-saved window: the
// document portal's copy, read only and until logout, granted to every
// Flatpak app installed. The path itself without Flatpak, or if that fails.
async function sharedWithSandboxes(filePath) {
  const out = (command, args) => new Promise((resolve) => {
    execFile(command, args, { timeout: 15000 }, (err, stdout) => resolve(err ? null : String(stdout)));
  });
  const apps = ((await out("flatpak", ["list", "--app", "--columns=application"])) || "")
    .split("\n").map((line) => line.trim()).filter(Boolean);
  if (!apps.length) return filePath;
  const shared = ((await out("flatpak", ["document-export", "--transient", filePath])) || "").trim();
  if (!shared.startsWith("/")) return filePath;
  const docId = path.basename(path.dirname(shared));
  let granted = false;
  for (const app of apps) {
    // GrantPermissions adds to who may read it; document-export --app would replace them.
    const done = await out("gdbus", ["call", "--session", "--dest", "org.freedesktop.portal.Documents",
      "--object-path", "/org/freedesktop/portal/documents",
      "--method", "org.freedesktop.portal.Documents.GrantPermissions", docId, app, "['read']"]);
    granted = granted || done !== null;
  }
  return granted && fs.existsSync(shared) ? shared : filePath;
}

function run(command, args, filePath) {
  return new Promise((resolve, reject) => {
    execFile(command, args, { env: { ...process.env, CLIPEM_COPY: filePath }, windowsHide: true, timeout: 15000 },
      (err, _stdout, stderr) => (err ? reject(new Error(String(stderr || err.message).trim())) : resolve()));
  });
}

// Wayland compositors (KWin, Mutter) ignore focus() from an app that has no
// activation token - and a launch from the tray menu brings none - so the
// window would only flash in the taskbar. They do activate a newly mapped
// window, so if focus() didn't take, hide it and show it again. The page
// itself is untouched.
function bringToFront(win) {
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
  setTimeout(() => {
    if (win.isDestroyed() || win.isFocused()) return;
    const maximized = win.isMaximized();
    win.hide();
    if (maximized) win.maximize();
    win.show();
    win.focus();
  }, FOCUS_CHECK_MS);
}
