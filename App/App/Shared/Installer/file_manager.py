"""Shows a file or folder in the system's file manager - in front, on Windows.

Windows only lets the process the user last used take the foreground. Explorer's
windows are made by explorer.exe (the shell's own, when it's running), but the
click came to the clip editor's window, a Tk window or the tray menu - so the
folder opened, or the Explorer window already showing it was reused, behind
whatever the user was in. So after starting Explorer, a thread finds its
window (one new since, or after a moment one already showing the folder) and
brings it forward.
"""

import logging
import os
import pathlib
import subprocess
import sys
import threading
import time

log = logging.getLogger(__name__)

FIND_SECONDS = 5  # a cold Explorer on a slow disk can take a few seconds
POLL_SECONDS = 0.1
# An Explorer window that was open before counts only after this: Explorer may
# still open a new one, which would land in front of the old one raised.
REUSED_AFTER_SECONDS = 0.7
EXPLORER_CLASS = "CabinetWClass"
DBUS_SECONDS = 5  # D-Bus may have to start the file manager first


def reveal(path):
    """Shows path selected in its folder (on Linux, the folder alone if no file
    manager offers FileManager1 on D-Bus). Raises OSError if the file manager
    can't be started."""
    if sys.platform == "win32":
        path = os.path.normpath(path)
        # A single quoted "/select,<path>" arg (paths with spaces) makes Explorer
        # ignore it and open Documents, so pass "/select," separately.
        _windows_in_front(os.path.dirname(path), lambda: subprocess.Popen(["explorer", "/select,", path]))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    elif not _show_items(path):
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


def _show_items(path):
    """Asks the file manager to show path selected, through the freedesktop
    FileManager1 D-Bus interface (Nautilus, Dolphin, Nemo, Thunar, Caja...).
    False if that couldn't be asked, so only the folder should be opened."""
    uri = pathlib.Path(os.path.abspath(path)).as_uri()  # percent-encodes quotes: safe in the GVariant text
    try:
        result = subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.freedesktop.FileManager1",
             "--object-path", "/org/freedesktop/FileManager1",
             "--method", "org.freedesktop.FileManager1.ShowItems", f"['{uri}']", ""],
            capture_output=True, text=True, timeout=DBUS_SECONDS)
    except FileNotFoundError:
        log.info("No gdbus to ask the file manager to select the file; opening its folder.")
        return False
    except subprocess.TimeoutExpired:
        # A file manager starting cold may answer late but still show it: opening
        # the folder as well would make a second window.
        log.info(f"The file manager took over {DBUS_SECONDS}s to answer ShowItems.")
        return True
    if result.returncode:
        log.info(f"ShowItems failed, opening the folder instead: {result.stderr.strip()}")
        return False
    return True


def open_folder(path):
    """Opens a folder in the system's file manager. Raises OSError if it can't."""
    if sys.platform == "win32":
        path = os.path.normpath(path)
        _windows_in_front(path, lambda: os.startfile(path))  # noqa: S606 - a folder the user asked for
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------

def _windows_in_front(folder, launch):
    before = set()
    try:
        before = set(_explorer_windows())
        _user32().AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY: lets Explorer raise itself, if this process may
    except (AttributeError, OSError) as exc:
        log.info(f"Couldn't look at Explorer's windows before opening it: {exc}")
    launch()
    threading.Thread(target=_raise_when_shown, args=(folder, before), daemon=True, name="file-manager-front").start()


def _raise_when_shown(folder, before):
    """Waits for Explorer's window showing folder, then brings it to the front."""
    try:
        started = time.monotonic()
        with _ShellFolders() as shown:
            while time.monotonic() - started < FIND_SECONDS:
                hwnd = pick_window(_explorer_windows(), before, shown.windows_showing(folder),
                                   time.monotonic() - started >= REUSED_AFTER_SECONDS)
                if hwnd:
                    if not bring_to_front(hwnd):
                        log.info(f"Explorer's window for {folder} couldn't be brought to the front.")
                    return
                time.sleep(POLL_SECONDS)
        log.info(f"No Explorer window for {folder} showed up to bring to the front.")
    except Exception:  # noqa: BLE001 - on its own thread: the folder still opened
        log.exception("Bringing Explorer to the front failed")


def pick_window(windows, before, showing, reused_ok):
    """Which Explorer window to bring forward, if any yet: windows is every one,
    topmost first; before, those open before Explorer was started; showing,
    those showing the folder (None if that can't be told). A new one showing
    the folder first, then any new one - Explorer made it for this - then, once
    reused_ok, the topmost old one showing the folder."""
    new = [w for w in windows if w not in before]
    if showing is not None:
        for w in new:
            if w in showing:
                return w
    if new:
        return new[0]
    if reused_ok and showing:
        for w in windows:
            if w in showing:
                return w
    return None


def bring_to_front(hwnd):
    """Makes hwnd the foreground window. True if it is now."""
    import ctypes

    user32, kernel32 = _user32(), ctypes.WinDLL("kernel32")
    SW_RESTORE, VK_MENU, KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 9, 0x12, 0x1, 0x2
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    if user32.GetForegroundWindow() == hwnd:
        return True
    user32.SetForegroundWindow(hwnd)
    if user32.GetForegroundWindow() == hwnd:
        return True
    # Windows refused: sharing the foreground window's input state lifts that.
    foreground = user32.GetForegroundWindow()
    theirs = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    ours = kernel32.GetCurrentThreadId()
    attached = bool(theirs and theirs != ours and user32.AttachThreadInput(ours, theirs, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(ours, theirs, False)
    if user32.GetForegroundWindow() == hwnd:
        return True
    # Last resort: a key press of this process's own makes it the one the user
    # last used. Alt, released once Explorer is in front, so it's Explorer's.
    user32.keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY, 0)
    try:
        user32.SetForegroundWindow(hwnd)
    finally:
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
    return user32.GetForegroundWindow() == hwnd


def _user32():
    """user32 with its argument types set - an instance of its own, so the
    types don't change windll.user32's for the rest of the app."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    HWND, BOOL, DWORD = wintypes.HWND, wintypes.BOOL, wintypes.DWORD
    for name, restype, argtypes in (
        ("GetForegroundWindow", HWND, ()),
        ("SetForegroundWindow", BOOL, (HWND,)),
        ("BringWindowToTop", BOOL, (HWND,)),
        ("IsIconic", BOOL, (HWND,)),
        ("IsWindowVisible", BOOL, (HWND,)),
        ("ShowWindow", BOOL, (HWND, ctypes.c_int)),
        ("GetWindowThreadProcessId", DWORD, (HWND, ctypes.c_void_p)),
        ("AttachThreadInput", BOOL, (DWORD, DWORD, BOOL)),
        ("AllowSetForegroundWindow", BOOL, (DWORD,)),
        ("GetClassNameW", ctypes.c_int, (HWND, wintypes.LPWSTR, ctypes.c_int)),
        ("keybd_event", None, (wintypes.BYTE, wintypes.BYTE, DWORD, ctypes.c_void_p)),
    ):
        function = getattr(user32, name)
        function.restype, function.argtypes = restype, argtypes
    return user32


def _explorer_windows():
    """Every visible Explorer folder window's handle, topmost first."""
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    found = []
    buf = ctypes.create_unicode_buffer(64)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd) and user32.GetClassNameW(hwnd, buf, len(buf)) and buf.value == EXPLORER_CLASS:
            found.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    return found


def _same_folder(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


class _ShellFolders:
    """Which Explorer windows show which folder, from the shell's list of its
    windows (Shell.Application). Each tab of a Windows 11 window is listed,
    with its window's handle. Without comtypes, windows_showing says None."""

    def __enter__(self):
        self.shell = None
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            self._uninitialize = comtypes.CoUninitialize
            self.shell = comtypes.client.CreateObject("Shell.Application", dynamic=True)
        except Exception as exc:  # noqa: BLE001 - only finding a reused window needs it
            log.info(f"Can't ask the shell which folders its windows show: {exc}")
        return self

    def __exit__(self, *_exc):
        self.shell = None
        if hasattr(self, "_uninitialize"):
            self._uninitialize()

    def windows_showing(self, folder):
        if self.shell is None:
            return None
        found = set()
        windows = self.shell.Windows()
        for i in range(windows.Count):
            try:
                window = windows.Item(i)
                if window is not None and _same_folder(window.Document.Folder.Self.Path, folder):
                    found.add(int(window.HWND))
            except Exception:  # noqa: BLE001 - a window still opening, or not a folder (a browser)
                continue
        return found
