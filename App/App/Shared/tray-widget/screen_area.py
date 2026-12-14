"""Where on screen a small always-on-top window (the clip-saved window,
clip_notice.py) can go: the primary monitor's area less the taskbar.

Tk only knows the whole desktop (winfo_screenwidth/height): with monitors
of different sizes, its bottom right corner can be off every monitor - the
window's bottom, its buttons, then can't be seen. So:

- Windows: SPI_GETWORKAREA, the primary monitor less the taskbar.
- Linux (X11, and Xwayland, which Tk runs on under Wayland): the monitors
  from XRandR (libXrandr's XRRGetMonitors, else `xrandr --listmonitors`),
  the primary one - less the usual taskbar height, which X can't tell.
- Else, or if those fail: the whole screen, as Tk sees it.
"""

import re
import shutil
import subprocess
import sys

LINUX_TASKBAR = 48  # 96 DPI pixels: KDE's and GNOME's panels, about


def _windows_work_area():
    """(left, top, right, bottom) of the primary screen less the taskbar."""
    import ctypes
    from ctypes import wintypes

    rect = wintypes.RECT()
    if not ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
        raise OSError("SPI_GETWORKAREA failed")
    return rect.left, rect.top, rect.right, rect.bottom


def xrandr_monitors(display=None):
    """[(x, y, width, height, primary)] from libXrandr, or [] if it can't say."""
    import ctypes
    import ctypes.util

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("name", ctypes.c_ulong), ("primary", ctypes.c_int), ("automatic", ctypes.c_int),
                    ("noutput", ctypes.c_int), ("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int),
                    ("height", ctypes.c_int), ("mwidth", ctypes.c_int), ("mheight", ctypes.c_int),
                    ("outputs", ctypes.c_void_p)]

    try:
        x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        xrandr = ctypes.CDLL(ctypes.util.find_library("Xrandr") or "libXrandr.so.2")
    except OSError:
        return []
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    xrandr.XRRGetMonitors.restype = ctypes.POINTER(MonitorInfo)
    xrandr.XRRGetMonitors.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    xrandr.XRRFreeMonitors.argtypes = [ctypes.POINTER(MonitorInfo)]
    dpy = x11.XOpenDisplay(display.encode() if display else None)
    if not dpy:
        return []
    try:
        count = ctypes.c_int(0)
        found = xrandr.XRRGetMonitors(dpy, x11.XDefaultRootWindow(dpy), 1, ctypes.byref(count))
        if not found:
            return []
        try:
            return [(m.x, m.y, m.width, m.height, bool(m.primary)) for m in found[:count.value]
                    if m.width > 0 and m.height > 0]
        finally:
            xrandr.XRRFreeMonitors(found)
    finally:
        x11.XCloseDisplay(dpy)


_LISTED = re.compile(r"^\s*\d+:\s+\+?(\*?)\S*\s+(\d+)/\d+x(\d+)/\d+\+(-?\d+)\+(-?\d+)")


def parse_listmonitors(text):
    """`xrandr --listmonitors`' monitors: [(x, y, width, height, primary)]."""
    found = []
    for line in text.splitlines():
        match = _LISTED.match(line)
        if match:
            star, width, height, x, y = match.groups()
            found.append((int(x), int(y), int(width), int(height), star == "*"))
    return found


def listed_monitors(run=subprocess.run, which=shutil.which):
    xrandr = which("xrandr")
    if not xrandr:
        return []
    try:
        out = run([xrandr, "--listmonitors"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_listmonitors(out)


def linux_monitors():
    try:
        found = xrandr_monitors()
    except Exception:
        found = []
    return found or listed_monitors()


def pick_monitor(monitors, pointer=None):
    """The primary monitor - else the one the pointer is on, else the first."""
    if not monitors:
        return None
    primary = [m for m in monitors if m[4]]
    if primary:
        return primary[0]
    if pointer:
        px, py = pointer
        for m in monitors:
            if m[0] <= px < m[0] + m[2] and m[1] <= py < m[1] + m[3]:
                return m
    return monitors[0]


def work_area(root, px=lambda n: n, system=sys.platform, monitors=None):
    """(left, top, right, bottom) a window in the corner of the screen should
    stay within - see the module notes."""
    if system == "win32":
        try:
            return _windows_work_area()
        except (AttributeError, OSError):
            pass
    elif system.startswith("linux"):
        if monitors is None:
            monitors = linux_monitors()
        try:
            pointer = root.winfo_pointerxy()
        except Exception:
            pointer = None
        monitor = pick_monitor(monitors, pointer)
        if monitor:
            x, y, width, height, _primary = monitor
            return x, y, x + width, y + height - px(LINUX_TASKBAR)
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight() - px(LINUX_TASKBAR)
