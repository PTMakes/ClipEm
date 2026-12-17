"""Settings > Input Overlay's Test It: the overlay on the screen, in its
corner, lit by the keys, mouse buttons and controller as they're pressed.

It reads them with the recording's own backends (input_capture.default_backends),
so it sees what a recording would and nothing more: only the allowed keys -
on Linux, the ones the key helper's allow list has, which Save updates.
Nothing is kept: what's held now is only what's drawn next, and none of it
is logged or written anywhere. A click on the overlay, or Stop Test, ends it;
dragging it moves it - and the overlay's spot on clips with it (on_moved:
its centre, in fractions of the screen, which is what's recorded).
"""

import sys
import time
import tkinter as tk

import input_capture
import key_overlay
import screen_area

POLL_MS = 16  # ~60 a second: a press shows as it happens
UNIT = 30  # a key's size at 100%, 96 DPI pixels
MARGIN = 24
# If Windows can't take the picture with its own see-through-ness
# (layered_show), it draws this colour as see-through (-transparentcolor):
# the overlay's rounded corners. Elsewhere the window is the overlay's box.
SEE_THROUGH = "#010203"


def layered_show(window, image, x, y):
    """Windows: shows image (RGBA) as the window, each pixel as see-through
    as it is - the overlay's backing too - at x, y. False if it couldn't."""
    try:
        import ctypes
        from ctypes import wintypes

        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        hwnd = int(window.wm_frame(), 16)
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        ex_style = user32.GetWindowLongPtrW(hwnd, -20)  # GWL_EXSTYLE
        if not ex_style & 0x80000:  # WS_EX_LAYERED
            user32.SetWindowLongPtrW(hwnd, -20, ex_style | 0x80000)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                        ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

        width, height = image.size
        pixels = image.convert("RGBa").tobytes("raw", "BGRa")  # premultiplied, as Windows wants
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                           ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        user32.GetDC.restype = wintypes.HDC
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                               ctypes.POINTER(wintypes.SIZE), wintypes.HDC,
                                               ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
                                               ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
        screen = user32.GetDC(None)
        memory = gdi32.CreateCompatibleDC(screen)
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(memory, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        try:
            if not bitmap or not bits.value:
                return False
            ctypes.memmove(bits, pixels, len(pixels))
            old = gdi32.SelectObject(memory, bitmap)
            blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
            done = user32.UpdateLayeredWindow(hwnd, screen, ctypes.byref(wintypes.POINT(x, y)),
                                              ctypes.byref(wintypes.SIZE(width, height)), memory,
                                              ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(blend),
                                              2)  # ULW_ALPHA
            gdi32.SelectObject(memory, old)
            return bool(done)
        finally:
            if bitmap:
                gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(memory)
            user32.ReleaseDC(None, screen)
    except Exception:  # noqa: BLE001 - an older Windows, or no ctypes: the see-through colour then
        return False


def idle_state():
    return {"keys": set(), "buttons": set(), "axes": {}}


def apply_changes(state, changes):
    """state with the backends' changes (input_capture's ("key", id, down),
    ("button", id, down), ("axis", id, value)) - True if any changed it."""
    changed = False
    for change in changes:
        kind, name, value = change[:3]
        if kind in ("key", "button"):
            held = state["keys" if kind == "key" else "buttons"]
            if value and name not in held:
                held.add(name)
                changed = True
            elif not value and name in held:
                held.discard(name)
                changed = True
        elif kind == "axis" and state["axes"].get(name) != value:
            state["axes"][name] = value
            changed = True
    return changed


def taps(changes):
    """The keys and buttons that went down and up again within changes - a
    wheel tick, a tap shorter than a poll: they'd never show otherwise."""
    down, found = set(), set()
    for change in changes:
        kind, name, value = change[:3]
        if kind in ("key", "button"):
            if value:
                down.add((kind, name))
            elif (kind, name) in down:
                found.add((kind, name))
    return found


def windows_pointer():
    """Windows: (whether the left button is down, the cursor's x, y)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return bool(user32.GetAsyncKeyState(0x01) & 0x8000), point.x, point.y


DRAG_START = 4  # pixels the pointer moves before a press is a drag, not a click


def spot_of(screen, size, x, y):
    """(left, top) of a window of size with its centre at x, y - fractions of
    the screen (width, height) - kept on it."""
    width, height = size
    left = min(max(0, screen[0] * x - width / 2), max(0, screen[0] - width))
    top = min(max(0, screen[1] * y - height / 2), max(0, screen[1] - height))
    return round(left), round(top)


def centre_of(screen, size, left, top):
    """The window's centre as fractions of the screen - spot_of's x, y."""
    return (round(min(1.0, max(0.0, (left + size[0] / 2) / max(1, screen[0]))), 4),
            round(min(1.0, max(0.0, (top + size[1] / 2) / max(1, screen[1]))), 4))


def corner_spot(area, size, position, margin):
    """(x, y) of a window of size in the work area's position corner."""
    left, top, right, bottom = area
    width, height = size
    x = left + margin if position.endswith("left") else right - width - margin
    y = top + margin if position.startswith("top") else bottom - height - margin
    return round(x), round(y)


class OverlayTest:
    """start(overlay, settings) - a themed overlay (input_overlays.themed)
    and input_capture's settings (keys, controller, position, scale,
    opacity); refresh() for a changed overlay; stop()."""

    def __init__(self, root, px=lambda n: n, backends=input_capture.default_backends, on_stop=None,
                 system=sys.platform):
        self.root, self.px = root, px
        self._backends_for = backends
        self.on_stop = on_stop or (lambda: None)
        self.system = system
        self.window = None
        self.backends = []
        self.state = idle_state()
        self._after = None
        self._photo = None
        self.flashes = {}  # (kind, id): until when it's shown lit - see taps()
        self.on_moved = None  # (x, y) -> None: dragged there (centre_of)
        self._grab = None  # a press on it: {"cx", "cy", "left", "top", "moved"}
        self._moved_to = None  # (left, top) while it's dragged

    @property
    def running(self):
        return self.window is not None

    def start(self, overlay, settings):
        self.stop(quiet=True)
        self.overlay, self.settings = overlay, settings
        self.state = idle_state()
        self.backends = self._backends_for({"keys": list(settings["keys"]), "controller": settings["controller"]})
        window = self.window = tk.Toplevel(self.root)
        window.overrideredirect(True)
        try:
            window.attributes("-topmost", True)
        except tk.TclError:
            pass
        self._layered = self.system == "win32"  # until Windows says it can't
        self._mouse_down = True  # a press already held when it starts isn't a click on it
        self.picture = tk.Label(window, borderwidth=0, highlightthickness=0, cursor="hand2",
                                background=SEE_THROUGH if self.system == "win32" else "#000000")
        self.picture.pack()
        # The window's tag: on the picture too. (A layered window on Windows gets
        # no clicks: _tick watches the mouse for it.)
        window.bind("<ButtonPress-1>", lambda e: self.press(e.x_root, e.y_root))
        window.bind("<B1-Motion>", lambda e: self.drag(e.x_root, e.y_root))
        window.bind("<ButtonRelease-1>", lambda e: self.release(e.x_root, e.y_root))
        self._draw()
        self._tick()

    def refresh(self, overlay, settings):
        """The overlay or its settings changed: drawn again - and if the keys
        or the controller did, read with new backends."""
        if not self.running:
            return
        if (list(settings["keys"]), settings["controller"]) != (list(self.settings["keys"]),
                                                                 self.settings["controller"]):
            self.start(overlay, settings)
            return
        self.overlay, self.settings = overlay, settings
        self._draw()

    def unavailable(self):
        """Why some of what's allowed can't be seen now, or None (Linux:
        the key helper isn't set up, or not running yet)."""
        for backend in self.backends:
            if getattr(backend, "available", True) is False:
                return ("The key helper isn't running - keys show once Settings is saved and the helper is set up. "
                        "The mouse and controller still do.")
        return None

    # --- dragging it ----------------------------------------------------------

    def press(self, x, y):
        if self.running:
            self._grab = {"cx": x, "cy": y, "left": self.window.winfo_x(), "top": self.window.winfo_y(),
                          "moved": False}

    def drag(self, x, y):
        grab = self._grab
        if not grab or not self.running:
            return
        if not grab["moved"] and abs(x - grab["cx"]) < DRAG_START and abs(y - grab["cy"]) < DRAG_START:
            return
        grab["moved"] = True
        self._moved_to = (grab["left"] + x - grab["cx"], grab["top"] + y - grab["cy"])
        self._draw()

    def release(self, x, y):
        """The end of a press: a click stops the test; a drag puts the overlay there."""
        grab, self._grab = self._grab, None
        if not grab or not self.running:
            return
        if not grab["moved"]:
            self.stop()
            return
        self.drag(x, y)
        size = (self.window.winfo_width(), self.window.winfo_height())
        spot = centre_of(self._screen(), size, *self._moved_to)
        if self.on_moved:
            self._moved_to = None  # the settings say where now (refresh)
            self.on_moved(*spot)

    def _screen(self):
        return self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def _spot(self, size):
        """Where the window goes: dragged, else Settings' spot, else its corner."""
        if self._moved_to is not None:
            left, top = self._moved_to
            screen = self._screen()
            return (round(min(max(0, left), max(0, screen[0] - size[0]))),
                    round(min(max(0, top), max(0, screen[1] - size[1]))))
        if self.settings.get("x") is not None and self.settings.get("y") is not None:
            return spot_of(self._screen(), size, self.settings["x"], self.settings["y"])
        area = screen_area.work_area(self.root, self.px)
        return corner_spot(area, size, self.settings["position"], self.px(MARGIN))

    def shown_state(self):
        """What's held, and what's flashing (taps())."""
        if not self.flashes:
            return self.state
        shown = {"keys": set(self.state["keys"]), "buttons": set(self.state["buttons"]), "axes": self.state["axes"]}
        for kind, name in self.flashes:
            shown["keys" if kind == "key" else "buttons"].add(name)
        return shown

    def _unit(self):
        return max(6, round(self.px(UNIT) * self.settings["scale"]))

    def _picture(self):
        """The overlay as it's drawn now (RGBA), or None if it has nothing."""
        box_layout = key_overlay.layout(self.overlay)
        if not box_layout["boxes"]:
            return None
        return key_overlay.draw(box_layout, self.shown_state(), {"opacity": self.settings["opacity"]}, self._unit(),
                                key_overlay.Images(self.overlay))

    def _image(self, picture=None):
        """The picture on a solid colour, for a window that can't be see-through
        pixel by pixel."""
        from PIL import Image

        picture = self._picture() if picture is None else picture
        if picture is None:
            return None
        backing = Image.new("RGBA", picture.size, SEE_THROUGH if self.system == "win32" else "#000000")
        backing.alpha_composite(picture)
        return backing.convert("RGB")

    def _draw(self):
        if not self.running:
            return
        from PIL import ImageTk

        picture = self._picture()
        if picture is not None and self._layered:
            x, y = self._spot(picture.size)
            self.window.geometry(f"{picture.size[0]}x{picture.size[1]}+{x}+{y}")
            self.window.update_idletasks()
            if layered_show(self.window, picture, x, y):
                return
            self._layered = False  # the see-through colour from now on
            try:
                self.window.attributes("-transparentcolor", SEE_THROUGH)
            except tk.TclError:
                pass
        image = self._image(picture) if picture is not None else None
        if image is None:
            self.picture.config(image="", text="Nothing to show - no keys are allowed.", foreground="#ffffff",
                                padx=self.px(10), pady=self.px(6))
            size = (self.picture.winfo_reqwidth(), self.picture.winfo_reqheight())
        else:
            self._photo = ImageTk.PhotoImage(image, master=self.picture)
            self.picture.config(image=self._photo, text="", padx=0, pady=0)
            size = image.size
        x, y = self._spot(size)
        self.window.geometry(f"{size[0]}x{size[1]}+{x}+{y}")

    def _tick(self):
        self._after = None
        if not self.running:
            return
        changes = []
        for backend in self.backends:
            try:
                changes += backend.poll()
            except Exception:  # noqa: BLE001 - a controller unplugged mid-test: the rest go on
                continue
        now = time.monotonic()
        changed = apply_changes(self.state, changes)
        for tap in taps(changes):
            self.flashes[tap] = now + input_capture.WHEEL_PRESS_SECONDS
            changed = True
        for tap, until in list(self.flashes.items()):
            if until <= now:
                del self.flashes[tap]
                changed = True
        if changed:
            self._draw()
        if self._layered and self.running:
            try:
                self._watch_mouse(*windows_pointer())
            except Exception:  # noqa: BLE001 - no ctypes: Stop Test still ends it
                pass
            if not self.running:
                return
        self._after = self.root.after(POLL_MS, self._tick)

    def _watch_mouse(self, down, x, y):
        """Windows, a layered window: presses on it, from the mouse's state."""
        was_down, self._mouse_down = self._mouse_down, down
        if down and not was_down:
            left, top = self.window.winfo_rootx(), self.window.winfo_rooty()
            if left <= x < left + self.window.winfo_width() and top <= y < top + self.window.winfo_height():
                self.press(x, y)
        elif down and self._grab:
            self.drag(x, y)
        elif not down and was_down and self._grab:
            self.release(x, y)

    def stop(self, quiet=False):
        if self._after is not None:
            try:
                self.root.after_cancel(self._after)
            except tk.TclError:  # Settings already closing
                pass
            self._after = None
        for backend in self.backends:
            try:
                backend.close()
            except Exception:  # noqa: BLE001 - closing what's already gone
                pass
        self.backends = []
        self.state = idle_state()
        self.flashes = {}
        self._grab = self._moved_to = None
        was_running = self.window is not None
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None
        if was_running and not quiet:
            self.on_stop()
