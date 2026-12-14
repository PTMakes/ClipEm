"""Starts the clip-saved window (clip_notice.py) for each clip OBS saves -
Settings > Clip Sound's "Show the clip-saved window" - and does what it asks
over its stdout: "edit <path>" opens the clip in the editor, and "silence
<for>" stops the windows for a while (Silence in the window): "minutes N",
"app <name>" - until that app isn't seen any more (not on the captured
screen and making no sound) when a clip's saved - or "forever", which turns
the window off in Settings. A new clip's
window replaces the last one's (it's told "replace" on its stdin); one that's
only still running to hold the clipboard (file_clipboard.py) stays.

Its stderr goes to logs/clip_notice.stderr.log, as other helper windows' do
(tray_widget._start_helper)."""

import json
import logging
import os
import subprocess
import sys
import threading
import time

from clipem_common import LOG_DIR, load_run_config, save_run_config

log = logging.getLogger("tray")

CLIP_NOTICE_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "clip_notice.py")


def window_settings(config=None):
    """(shown, seconds) from run_config.json."""
    config = load_run_config() if config is None else config
    try:
        seconds = int(config.get("clip_saved_window_seconds", 5))
    except (TypeError, ValueError):
        seconds = 5
    return bool(config.get("clip_saved_window", True)), max(3, min(120, seconds))


class ClipNotices:
    def __init__(self, on_edit, apps=lambda: [], settings=window_settings, popen=subprocess.Popen,
                 python=sys.executable, script=CLIP_NOTICE_SCRIPT):
        self._on_edit = on_edit
        self._apps = apps
        self._clock = time.monotonic
        self._silenced_until = None  # clock() until when no window shows
        self._silenced_app = None  # no window while this app's still seen
        self._settings = settings
        self._popen = popen
        self._python = python
        self._script = script
        self._shown = []  # Popen of each window started, newest last
        self._lock = threading.Lock()

    def on_replay_saved(self, event):
        """OBS's ReplayBufferSaved (on the websocket's thread): starts the
        window on a worker - listing the apps takes a moment."""
        clip_path = (event or {}).get("savedReplayPath")
        if not clip_path:
            return
        try:
            shown, seconds = self._settings()
        except Exception:
            log.exception("Couldn't read the clip-saved window's settings - not showing it")
            return
        if not shown:
            return
        if self._silenced_until is not None:
            if self._clock() < self._silenced_until:
                log.info("Clip-saved window: silenced for now - not showing it.")
                return
            self._silenced_until = None
            log.info("Clip-saved window: no longer silenced.")
        threading.Thread(target=self.show, args=(clip_path, seconds), daemon=True).start()

    def silence(self, spec):
        """The window's Silence: "minutes N", "app <name>" or "forever"."""
        kind, _, value = spec.partition(" ")
        if kind == "minutes" and value.isdigit() and int(value) > 0:
            self._silenced_until = self._clock() + int(value) * 60
            log.info(f"Clip-saved window: silenced for {int(value)} min.")
        elif kind == "app" and value.strip():
            self._silenced_app = value.strip()
            log.info(f"Clip-saved window: silenced until {self._silenced_app} is closed.")
        elif kind == "forever":
            try:
                config = load_run_config()
                config["clip_saved_window"] = False
                save_run_config(config)
                log.info("Clip-saved window: turned off from the window (Settings turns it back on).")
            except Exception:
                log.exception("Couldn't turn the clip-saved window off in Settings")
        else:
            log.warning(f"Clip-saved window: ignoring silence {spec!r}")

    def _silenced_by_app(self, apps):
        """While the app it was silenced for is still seen - running, as far
        as the tray can tell."""
        if self._silenced_app is None:
            return False
        if self._silenced_app.lower() in {str(app).lower() for app in apps}:
            log.info(f"Clip-saved window: silenced while {self._silenced_app} runs - not showing it.")
            return True
        log.info(f"Clip-saved window: {self._silenced_app} isn't running any more - no longer silenced.")
        self._silenced_app = None
        return False

    def show(self, clip_path, seconds):
        try:
            apps = list(self._apps())
        except Exception as exc:
            log.warning(f"Couldn't list the apps for the clip-saved window: {exc!r}")
            apps = []
        if self._silenced_by_app(apps):
            return None
        stderr_path = os.path.join(LOG_DIR, "clip_notice.stderr.log")
        with self._lock:
            self._replace_open()
            try:
                os.makedirs(LOG_DIR, exist_ok=True)
                with open(stderr_path, "ab") as stderr_file:
                    proc = self._popen(
                        [self._python, self._script, "--parent-pid", str(os.getpid()), "--clip", clip_path,
                         "--apps", json.dumps(apps), "--seconds", str(seconds)],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr_file,
                        text=True, encoding="utf-8", bufsize=1,
                    )
            except Exception as exc:
                log.warning(f"Couldn't show the clip-saved window: {exc!r}")
                return None
            self._shown.append(proc)
        threading.Thread(target=self._follow, args=(proc,), daemon=True).start()
        return proc

    def _replace_open(self):
        self._shown = [proc for proc in self._shown if proc.poll() is None]
        for proc in self._shown:
            try:
                proc.stdin.write("replace\n")
                proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def _follow(self, proc):
        try:
            for line in proc.stdout:
                command, _, argument = line.rstrip("\r\n").partition(" ")
                if command == "edit" and argument:
                    try:
                        self._on_edit(argument)
                    except Exception:
                        log.exception(f"Couldn't open {argument} for editing")
                elif command == "silence" and argument:
                    self.silence(argument)
        except (OSError, ValueError):
            pass
        proc.wait()

    def stop(self):
        """Closes every window (the tray is quitting)."""
        with self._lock:
            for proc in self._shown:
                if proc.poll() is None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
            self._shown = []
