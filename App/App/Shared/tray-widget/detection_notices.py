"""The tray's side of the problem-check alerts (detection_notice.py): what
the "Check for ... problems" settings find - stuck or black screen
(stuck_screen.py), disk space (disk_space.py), audio devices
(mic_check.py) - is shown in ClipEm's own alert window, which has Silence
Notifications: "silence minutes N" stops that check's alerts for a while,
"silence forever" turns its setting off in run_config.json (Settings turns it
back on). Silenced alerts are still logged.

One alert window at a time: another check's alert waits until it closes; a
newer alert of the same check replaces the one showing (or waiting). If the
window can't be started, the alert goes to the tray's notification instead.
Its stderr goes to logs/detection_notice.stderr.log.

An alert can carry a device picker (the audio check's: the current device,
a suggested one and a list of the rest - see detection_notice.py): the
window prints "device <value>" when the user picks one, and the picker's
on_pick(value) is called with it (on the window's reader thread)."""

import json
import logging
import os
import subprocess
import sys
import threading
import time

from clipem_common import LOG_DIR, load_run_config, save_run_config

log = logging.getLogger("tray")

NOTICE_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "detection_notice.py")
WINDOW_SECONDS = 20

# check -> (its run_config.json setting, the window's title)
CHECKS = {
    "stuck": ("stuck_check_enabled", "Stuck-screen problem"),
    "black": ("black_check_enabled", "Black-screen problem"),
    "disk": ("disk_space_warnings_enabled", "Disk space problem"),
    "audio": ("mic_check_enabled", "Audio device problem"),
}


class DetectionNotices:
    def __init__(self, fallback_notify, popen=subprocess.Popen, python=sys.executable, script=NOTICE_SCRIPT,
                 clock=time.monotonic, load_config=load_run_config, save_config=save_run_config):
        self._fallback = fallback_notify
        self._popen = popen
        self._python = python
        self._script = script
        self._clock = clock
        self._load_config = load_config
        self._save_config = save_config
        self._silenced_until = {}  # check -> clock() until when its alerts aren't shown
        self._lock = threading.Lock()
        self._showing = None  # (check, Popen) of the open window
        self._waiting = []  # [(check, message)] - one per check, oldest first
        self._stopped = False

    def notifier(self, check):
        """notify(message, picker=None) for one check."""
        return lambda message, picker=None: self.notify(check, message, picker)

    def notify(self, check, message, picker=None):
        """picker: None, or {"spec": what the window shows (JSON-able - see
        detection_notice.py), "on_pick": called with the value picked}."""
        until = self._silenced_until.get(check)
        if until is not None:
            if self._clock() < until:
                log.info(f"Alert silenced ({check}), not shown: {message}")
                return
            del self._silenced_until[check]
            log.info(f"Alerts no longer silenced ({check}).")
        with self._lock:
            if self._stopped:
                return
            self._waiting = [w for w in self._waiting if w[0] != check] + [(check, message, picker)]
            if self._showing is not None and self._showing[1].poll() is None:
                if self._showing[0] == check:
                    self._tell(self._showing[1], "replace")  # it closes, and this one shows
                return
            self._show_next()

    def silence(self, check, spec):
        """The window's Silence: "minutes N" or "forever"."""
        kind, _, value = spec.partition(" ")
        if kind == "minutes" and value.isdigit() and int(value) > 0:
            self._silenced_until[check] = self._clock() + int(value) * 60
            log.info(f"Alerts silenced ({check}) for {int(value)} min.")
        elif kind == "forever":
            setting = CHECKS[check][0]
            try:
                config = self._load_config()
                config[setting] = False
                self._save_config(config)
                log.info(f"Alerts silenced ({check}) for good: {setting} turned off (Settings turns it back on).")
            except Exception:
                log.exception(f"Couldn't turn {setting} off in Settings")
        else:
            log.warning(f"Alert window: ignoring silence {spec!r}")
            return
        with self._lock:
            self._waiting = [w for w in self._waiting if w[0] != check]

    def _show_next(self):
        """With the lock held: the oldest waiting alert, in a window."""
        while self._waiting:
            check, message, picker = self._waiting.pop(0)
            cmd = [self._python, self._script, "--parent-pid", str(os.getpid()), "--title", CHECKS[check][1],
                   "--message", message, "--seconds", str(WINDOW_SECONDS)]
            if picker is not None:
                cmd += ["--picker", json.dumps(picker["spec"])]
            try:
                os.makedirs(LOG_DIR, exist_ok=True)
                with open(os.path.join(LOG_DIR, "detection_notice.stderr.log"), "ab") as stderr_file:
                    proc = self._popen(
                        cmd,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr_file,
                        text=True, encoding="utf-8", bufsize=1,
                    )
            except Exception as exc:
                log.warning(f"Couldn't show the alert window ({exc!r}) - using a notification.")
                self._fallback(message)
                continue
            self._showing = (check, proc)
            on_pick = picker["on_pick"] if picker is not None else None
            threading.Thread(target=self._follow, args=(check, proc, on_pick), daemon=True).start()
            return
        self._showing = None

    @staticmethod
    def _tell(proc, line):
        try:
            proc.stdin.write(line + "\n")
            proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def _follow(self, check, proc, on_pick=None):
        try:
            for line in proc.stdout:
                command, _, argument = line.rstrip("\r\n").partition(" ")
                if command == "silence" and argument:
                    self.silence(check, argument)
                elif command == "device" and argument and on_pick is not None:
                    try:
                        on_pick(argument)
                    except Exception:
                        log.exception(f"Alert window ({check}): couldn't use the device picked")
        except (OSError, ValueError):
            pass
        proc.wait()
        with self._lock:
            if self._showing is not None and self._showing[1] is proc and not self._stopped:
                self._show_next()

    def stop(self):
        """Closes the window (the tray is quitting)."""
        with self._lock:
            self._stopped = True
            self._waiting = []
            if self._showing is not None and self._showing[1].poll() is None:
                try:
                    self._showing[1].terminate()
                except OSError:
                    pass
            self._showing = None
