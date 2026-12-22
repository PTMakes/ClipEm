"""
Paths, small file helpers, and logging shared by every ClipEm entry point
(setup.py, run.py, updater.py, the tray widget and its settings dialog).

Standard library only and free of side effects at import time, so anything
- including the always-running tray widget - can import it cheaply. The
tray widget reaches it by putting App/Shared/Installer on sys.path.
"""

import atexit
import contextlib
import hashlib
import json
import logging
import logging.handlers
import os
import sys
import tempfile
import time

INSTALLER_DIR = os.path.dirname(os.path.abspath(__file__))
SHARED_DIR = os.path.dirname(INSTALLER_DIR)
APP_DIR = os.path.dirname(SHARED_DIR)
ROOT_DIR = os.path.dirname(APP_DIR)

# Bumped by Dev/release.sh as part of cutting a release, and shipped with
# the rest of App/Shared so the installed copy knows its own version.
VERSION_PATH = os.path.join(SHARED_DIR, "VERSION")

# Only consulted when run.py is invoked with --boot (the OS-level autostart
# entry autostart.apply_boot_autostart creates) - a plain launch always
# starts everything. Missing/corrupt file means "start everything".
RUN_CONFIG_PATH = os.path.join(SHARED_DIR, "run_config.json")
# custom_editor_path: the clip editor's "Open in..." editor (tray Settings).
# clip_saved_notification: the tray's "Clip saved." notification. On when
# the key is missing (installs from before it existed keep what they had);
# the shipped run_config.json turns it off for new installs.
# show_recording_item, show_save_clip_item, show_replay_item, show_obs_item,
# show_clip_editor_item: whether the tray menu has that item.
# clip_saved_window, clip_saved_window_seconds: the clip-saved window
# (tray-widget/clip_notice.py) after every save, and how long it stays;
# clip_saved_window_muted/_autoplay: how its preview starts.
DEFAULT_RUN_CONFIG = {"autostart_obs": True, "autostart_tray": True, "custom_editor_path": "",
                      "clip_saved_notification": True, "clip_saved_window": True,
                      "clip_saved_window_seconds": 5, "clip_saved_window_muted": True,
                      "clip_saved_window_autoplay": False, "show_recording_item": True,
                      "show_save_clip_item": True, "show_replay_item": True, "show_obs_item": True,
                      "show_clip_editor_item": True}

# Written next to the macOS/Linux tray-deps by setup.install_tray_widget():
# the exact interpreter its compiled dependencies (Pillow) were installed
# for - see run.py's _resolve_tray_python().
TRAY_PYTHON_PIN_FILENAME = ".tray-python-executable"

# Base64 Ed25519 public key that clipem.app's install manifest must be
# signed with - see updater.fetch_manifest() and Dev/generate-signing-key.sh.
SIGNING_PUBLIC_KEY_PATH = os.path.join(INSTALLER_DIR, "signing_public_key.txt")

# The running tray widget's single-instance lock (its pid) - see tray_widget.LOCK_PATH.
TRAY_LOCK_PATH = os.path.join(SHARED_DIR, "tray-widget", ".tray.lock")
# Asks the tray widget to open Settings on these (comma-separated) settings:
# only it has what Settings needs to run, on every platform.
SETTINGS_REQUEST_PATH = os.path.join(SHARED_DIR, "tray-widget", ".settings.request")
TRAY_WIDGET_SCRIPT_NAME = "tray_widget.py"

LOG_DIR = os.path.join(APP_DIR, "logs")
LOG_MAX_BYTES = 512 * 1024
LOG_BACKUP_COUNT = 3

def read_version():
    try:
        with open(VERSION_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "unknown"


def sha256_of_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_text_atomic(path, text):
    """Writes via a temp file in the same folder + os.replace, so a crash or
    full disk mid-write leaves the previous file intact instead of a
    truncated one (these are OBS's own config files - a half-written scene
    collection loses the user's whole setup)."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        _replace_when_free(tmp_path, path)
    except BaseException:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


# Windows can't replace a file another process has open, even just to read
# it - and every ClipEm process reads these (run_config.json, the hand-over
# files...). A read is over in moments: so a refused replace is tried again
# for a while (Scripts/replace_file.py does the same for clips, which OBS's
# scripts can't import this for).
REPLACE_WAIT_SECONDS = 5.0


def _replace_when_free(src, dst):
    deadline = time.monotonic() + REPLACE_WAIT_SECONDS
    while True:
        try:
            return os.replace(src, dst)
        except PermissionError:
            if sys.platform != "win32" or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def write_json_atomic(path, data, **dump_kwargs):
    dump_kwargs.setdefault("indent", 2)
    write_text_atomic(path, json.dumps(data, **dump_kwargs))


def load_json(path, default=None):
    """Parsed JSON at `path`, or `default` if it's missing or unreadable."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load_run_config():
    config = dict(DEFAULT_RUN_CONFIG)
    loaded = load_json(RUN_CONFIG_PATH)
    if isinstance(loaded, dict):
        config.update(loaded)
    return config


def save_run_config(config):
    write_json_atomic(RUN_CONFIG_PATH, config)


def _is_zombie(pid):
    """Linux: an ended process its parent hasn't collected yet still answers
    os.kill(pid, 0) - run.py restarting itself in place never collects the
    tray widget it started, whose lock then looked taken."""
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as f:
            return f.read().rpartition(")")[2].split()[0] == "Z"  # the name can hold spaces and ")"
    except (OSError, IndexError):
        return False


def pid_alive(pid):
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            # A process that has exited can still be opened while anything
            # holds a handle to it (its parent's Popen, say): ask if it's done.
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True  # can't tell: as before, an openable pid is alive
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, just owned by someone else
    return not _is_zombie(pid)


def _windows_process_start(pid):
    """When a process started, in seconds since the epoch; None if unknown."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.c_void_p,) * 4
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
    finally:
        kernel32.CloseHandle(handle)
    ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime  # 100 ns since 1601
    return ticks / 10_000_000 - 11644473600


def _linux_process_start(pid, proc="/proc"):
    """When a process started, in seconds since the epoch, from /proc: its
    start in clock ticks after boot, plus when the system booted."""
    with open(os.path.join(proc, str(pid), "stat"), "r", encoding="utf-8", errors="replace") as f:
        stat = f.read()
    # Field 22, counted past the command name - which can hold spaces and ")".
    ticks = int(stat.rsplit(")", 1)[1].split()[19])
    with open(os.path.join(proc, "stat"), "r", encoding="utf-8") as f:
        boot = next(int(line.split()[1]) for line in f if line.startswith("btime "))
    return boot + ticks / os.sysconf("SC_CLK_TCK")


def _ps_process_start(pid):
    """When a process started, in seconds since the epoch, from ps (macOS)."""
    import subprocess

    out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                         env=dict(os.environ, LC_ALL="C"), timeout=5).stdout.strip()
    return time.mktime(time.strptime(out, "%a %b %d %H:%M:%S %Y")) if out else None


def process_start_time(pid):
    """When a process started, in seconds since the epoch; None if unknown."""
    try:
        if sys.platform == "win32":
            return _windows_process_start(pid)
        if sys.platform.startswith("linux"):
            return _linux_process_start(pid)
        if sys.platform == "darwin":
            return _ps_process_start(pid)
    except Exception:  # unreadable or unexpected: then it's taken at its word
        pass
    return None


def holds_lock(pid, lock_path, process_start=None):
    """Whether pid, read from lock_path, is really the process that wrote it.
    PIDs get reused - on Linux, low ones early in every boot - so after an
    unclean exit and a reboot the pid can be some system process: one started
    after the lock was written isn't its writer, and left standing it would
    block every launch from then on."""
    if not pid_alive(pid):
        return False
    started = (process_start or process_start_time)(pid)
    try:
        return started is None or started <= os.path.getmtime(lock_path) + 2  # file times are coarse
    except OSError:
        return False


def release_instance_lock(lock_path):
    """Removes lock_path if this process holds it (not if a newer instance
    has taken it over since)."""
    try:
        with open(lock_path, "r", encoding="utf-8") as f:
            if f.read().strip() != str(os.getpid()):
                return
        os.remove(lock_path)
    except OSError:
        pass


# run.py's argument for a launch that only restarts OBS (Settings' "Restart
# OBS"): the tray widget stays running on purpose, so it's not a second copy.
OBS_RESTART_FLAG = "--restart-obs"

# run.py's argument for a restart that closed the clip editor (updating or
# restarting ClipEm): it has the new tray widget open the editor again
# (OPEN_EDITOR_ENV), so it comes back on the new version.
REOPEN_EDITOR_FLAG = "--reopen-editor"
OPEN_EDITOR_ENV = "CLIPEM_OPEN_EDITOR"

# The running clip editor's pid and launch URL (written by clip_browser.py).
CLIP_EDITOR_LOCK_PATH = os.path.join(SHARED_DIR, "tray-widget", ".clip_browser.lock")
CLIP_EDITOR_URL_PATH = os.path.join(SHARED_DIR, "tray-widget", ".clip_browser.url")


def clip_editor_quit_url(launch_url):
    """http://127.0.0.1:port/<token>/api/quit from the editor's launch URL
    (http://127.0.0.1:port/clipem-editor/#<token>), or None."""
    import urllib.parse

    parts = urllib.parse.urlsplit(launch_url or "")
    if parts.hostname != "127.0.0.1" or not parts.port or not parts.fragment:
        return None
    return f"http://127.0.0.1:{parts.port}/{urllib.parse.quote(parts.fragment)}/api/quit"


def stop_clip_editor(log, timeout_seconds=3):
    """Closes the clip editor if one is running - started from the tray or
    on its own from the Start menu: asks it to quit (it cancels any export
    and closes its window), then terminates it if it's still there. True if
    one was running (so it can be opened again after a restart)."""
    import subprocess
    import urllib.request

    try:
        with open(CLIP_EDITOR_LOCK_PATH, "r", encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return False
    if pid == os.getpid() or not pid_alive(pid):
        return False
    try:
        with open(CLIP_EDITOR_URL_PATH, "r", encoding="utf-8") as f:
            url = clip_editor_quit_url(f.read().strip())
    except OSError:
        url = None
    if not url:
        return False
    try:
        request = urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=2).close()
    except Exception as exc:
        # Nothing answered: a stale lock file whose pid may now be some
        # other program - leave it alone.
        log.warning(f"Couldn't ask the clip editor to close: {exc}")
        return False
    deadline = time.monotonic() + timeout_seconds + 2  # it gives its window 3 s to close
    while pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    if pid_alive(pid):
        log.warning("The clip editor didn't close - ending it.")
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                               creationflags=0x08000000)
            else:
                import signal

                os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    return True


def start_clipem(extra_args=()):
    """Starts run.py detached, as the desktop shortcut does: applies queued
    OBS settings, then starts OBS and the tray widget (whichever aren't
    already running)."""
    import subprocess

    kwargs = {"cwd": ROOT_DIR}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, os.path.join(INSTALLER_DIR, "run.py"), *extra_args], **kwargs)


def process_exe_path_win32(pid):
    """Full path of pid's executable on Windows, or None."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return None
    finally:
        kernel32.CloseHandle(handle)


def is_tray_widget_process(pid):
    """True only if pid is (still) a ClipEm tray widget. The lock file's pid
    can be stale - the tray crashed or was killed without removing it - and
    the OS may since have handed that pid to an unrelated program, which
    must never be stopped in its place. Anything that can't be checked
    counts as not the tray widget."""
    try:
        if sys.platform.startswith("linux"):
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = f.read().decode("utf-8", "replace").split("\0")
            return any(os.path.basename(arg) == TRAY_WIDGET_SCRIPT_NAME for arg in args)
        if sys.platform == "darwin":
            import subprocess

            command = subprocess.run(
                ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5
            ).stdout
            return TRAY_WIDGET_SCRIPT_NAME in command
        if sys.platform == "win32":
            # A command line isn't readable without much more ctypes - check
            # it's this install's bundled Python running, which the tray is.
            exe = process_exe_path_win32(pid)
            if not exe:
                return False
            exe = os.path.normcase(os.path.realpath(exe))
            return exe.startswith(os.path.normcase(ROOT_DIR) + os.sep) and os.path.basename(exe) in (
                "python.exe", "pythonw.exe",
            )
    except Exception:  # gone meanwhile, no access, ps timed out...
        pass
    return False


def stop_tray_widget(log, timeout_seconds=5):
    """Ends the running tray widget (its pid is in its single-instance lock)
    so run.py can start the freshly updated one. Best-effort."""
    try:
        with open(TRAY_LOCK_PATH, "r", encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return
    if pid == os.getpid() or not pid_alive(pid):
        return
    if not is_tray_widget_process(pid):
        log.info(f"Restart ClipEm: the tray lock's pid {pid} isn't the tray widget any more (stale lock) - "
                 "not stopping it.")
        return
    try:
        if sys.platform == "win32":
            import ctypes

            PROCESS_TERMINATE = 0x0001
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
            if handle:
                ctypes.windll.kernel32.TerminateProcess(handle, 0)
                ctypes.windll.kernel32.CloseHandle(handle)
        else:
            import signal

            os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        log.warning(f"Restart ClipEm: couldn't stop the tray widget (pid {pid}): {exc}")
        return
    deadline = time.monotonic() + timeout_seconds
    while pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    if sys.platform != "win32":
        try:
            os.waitpid(pid, os.WNOHANG)  # if it's this process's child: macOS has no /proc to tell
        except OSError:
            pass


PR_SET_PDEATHSIG = 1  # linux/prctl.h


def _set_parent_death_signal(signum):
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    return libc.prctl(PR_SET_PDEATHSIG, signum, 0, 0, 0) == 0


def exit_with_parent(parent_pid):
    """Linux: have the kernel end this process (SIGTERM) as soon as its
    parent_pid parent dies - for helper windows the tray widget opens, so
    none outlive it even if it's killed or crashes. Exits right away if the
    parent is already gone. A no-op elsewhere (the tray widget stops its
    helpers itself when it quits)."""
    if not sys.platform.startswith("linux") or not parent_pid:
        return
    import signal

    try:
        if not _set_parent_death_signal(signal.SIGTERM):
            return
    except (OSError, AttributeError):
        return
    if os.getppid() != parent_pid:  # died before the signal was set up
        os._exit(0)


def outlive_parent():
    """Undoes exit_with_parent - for a helper that's about to stop its parent
    on purpose (the settings dialog restarting ClipEm after an update).
    Call it on the thread that called exit_with_parent (the main thread):
    the parent-death signal is per thread on Linux, so clearing it on
    another one leaves the process to be killed anyway."""
    if sys.platform.startswith("linux"):
        try:
            _set_parent_death_signal(0)
        except (OSError, AttributeError):
            pass


@contextlib.contextmanager
def _lock_guard(lock_path):
    """One process at a time: held while an instance lock is looked at and
    taken, or two starting together could both take it. Goes on without after
    a few seconds, or where the file can't be locked."""
    try:
        guard = open(lock_path + ".guard", "a+b")  # noqa: SIM115
    except OSError:
        yield
        return
    with guard:
        deadline = time.monotonic() + 5
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    guard.seek(0)
                    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    break
                time.sleep(0.02)
        yield  # closing the file lets go of it


def acquire_instance_lock(lock_path):
    """True if no other live process holds lock_path (a pid file), in which
    case it's now ours and removed again at exit. False if another process
    that's still running owns it."""
    with _lock_guard(lock_path):
        try:
            with open(lock_path, "r", encoding="utf-8") as f:
                old_pid = int(f.read().strip())
        except (ValueError, OSError):
            old_pid = None
        if old_pid and old_pid != os.getpid() and holds_lock(old_pid, lock_path):
            return False

        with open(lock_path, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))

    atexit.register(release_instance_lock, lock_path)
    return True


def run_pip(pip_args):
    """Runs pip, echoing its output (the GUI wizard shows print()ed text in
    its log box - a subprocess's own output would otherwise be lost). Raises
    RuntimeError with pip's last lines if it fails."""
    import subprocess

    result = subprocess.run(pip_args, capture_output=True, text=True, errors="replace")
    output = (result.stdout + result.stderr).strip()
    if output:
        print(output)
    if result.returncode != 0:
        tail = "\n".join(output.splitlines()[-8:]) or "(no output)"
        raise RuntimeError(f"pip install failed (exit {result.returncode}):\n{tail}")


def wheelhouse_dir():
    """App/<platform>/wheelhouse: the pinned packages' wheels, shipped in the
    offline install zips so Setup can install the tray widget (and, on
    Windows, Mic Filter Configuration) without internet."""
    folder = {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "Linux")
    return os.path.join(APP_DIR, folder, "wheelhouse")


def install_requirements(pip_install_args, requirements):
    """`pip install -r requirements` (pip_install_args: everything up to and
    including "install", plus any --target): from the offline wheelhouse
    when there is one, else - or if it doesn't have every pinned version,
    e.g. after an update changed a pin - from PyPI."""
    wheelhouse = wheelhouse_dir()
    if os.path.isdir(wheelhouse):
        try:
            run_pip(pip_install_args + ["--no-index", "--find-links", wheelhouse, "-r", requirements])
            return
        except RuntimeError:
            print("The bundled packages don't cover these requirements - downloading them instead.")
    run_pip(pip_install_args + ["-r", requirements])


def setup_logging(name):
    """Returns a logger that writes to App/logs/<name>.log (rotated) and, when
    there is one, the console. Boot-time launches run under pythonw/autostart
    with no console at all, so without the file their failures vanish."""
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            os.path.join(LOG_DIR, f"{name}.log"),
            maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8",
        )
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(file_handler)
    except OSError:
        pass  # read-only install folder - console only
    if sys.stderr is not None:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(console)
    return logger
