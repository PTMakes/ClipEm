"""A file on the clipboard the way the system's file manager puts it there -
what Discord's paste takes - for the clip-saved window's Copy buttons
(clip_notice.py). The editor window does the same in editor-window/main.js.

- Windows: PowerShell's Set-Clipboard -LiteralPath (a CF_HDROP file list).
- macOS: osascript's POSIX file.
- Linux: the text/uri-list type. wl-copy, if it's installed and this is a
  Wayland session: it keeps serving the clipboard on its own. Otherwise Tk's
  clipboard (through XWayland on Wayland) - which only lasts while this
  process does, so the caller has to stay running until another app takes
  the clipboard over (owns_clipboard()).

The path always goes in an environment variable or on stdin, never into a
script.
"""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

TIMEOUT_SECONDS = 15
DONE, KEEP_ALIVE = "done", "keep-alive"


class CopyError(Exception):
    pass


def file_uri(path):
    return pathlib.Path(os.path.abspath(path)).as_uri()


def _hidden():
    if sys.platform != "win32":
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def _run(cmd, path, run, stdin=None, stays=False):
    """stays: the tool leaves a process behind serving the clipboard (wl-copy
    forks one) - it keeps whatever it was given as stdout/stderr, so pipes
    would never close and run() would wait for it to end. It gets a file."""
    try:
        if stays:
            with tempfile.TemporaryFile() as errors:
                result = run(cmd, input=stdin, stdout=subprocess.DEVNULL, stderr=errors, timeout=TIMEOUT_SECONDS,
                             env={**os.environ, "CLIPEM_COPY": path}, **_hidden())
                errors.seek(0)
                stderr = errors.read()
        else:
            result = run(cmd, input=stdin, capture_output=True, timeout=TIMEOUT_SECONDS,
                         env={**os.environ, "CLIPEM_COPY": path}, **_hidden())
            stderr = result.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        raise CopyError(str(exc)) from exc
    if result.returncode != 0:
        detail = (stderr or b"").decode("utf-8", "replace").strip()
        raise CopyError(detail or f"{cmd[0]} exited with code {result.returncode}")


def copy_file(path, root=None, system=None, run=subprocess.run, which=shutil.which, environ=None):
    """Puts the file at path on the clipboard. Returns DONE, or KEEP_ALIVE if
    it's on Tk's clipboard (root, a Tk window) - see the module notes.
    Raises CopyError if it couldn't."""
    system = system or sys.platform
    environ = os.environ if environ is None else environ
    if not os.path.isfile(path):
        raise CopyError("That clip isn't there any more.")
    if system == "win32":
        _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
              "Set-Clipboard -LiteralPath $env:CLIPEM_COPY"], path, run)
        return DONE
    if system == "darwin":
        _run(["osascript", "-e", 'set the clipboard to (POSIX file (system attribute "CLIPEM_COPY"))'], path, run)
        return DONE
    uris = f"{file_uri(path)}\r\n"
    wl_copy = environ.get("WAYLAND_DISPLAY") and which("wl-copy")
    if wl_copy:
        try:
            _run([wl_copy, "--type", "text/uri-list"], path, run, stdin=uris.encode("utf-8"), stays=True)
            return DONE
        except CopyError:
            if root is None:
                raise
    if root is None:
        raise CopyError("No clipboard to copy to.")
    root.clipboard_clear()
    root.clipboard_append(uris, type="text/uri-list")
    root.clipboard_append(path, type="UTF8_STRING")  # a text field gets the path
    root.update()  # X hands the clipboard over only from the event loop
    return KEEP_ALIVE


def owns_clipboard(root):
    """Whether this Tk app still holds the clipboard (after KEEP_ALIVE)."""
    try:
        return bool(root.tk.call("selection", "own", "-selection", "CLIPBOARD"))
    except Exception:
        return False
