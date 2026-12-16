"""Settings > Input Overlay's Test It: the overlay on the screen, in its
corner, lit by the keys, mouse buttons and controller as they're pressed.

It reads them with the recording's own backends (input_capture.default_backends),
so it sees what a recording would and nothing more: only the allowed keys -
on Linux, the ones the key helper's allow list has, which Save updates.
Nothing is kept: what's held now is only what's drawn next, and none of it
is logged or written anywhere. A click on the overlay, or Stop Test, ends it.
"""

import sys
import tkinter as tk

import input_capture
import key_overlay
import screen_area

POLL_MS = 16  # ~60 a second: a press shows as it happens
UNIT = 30  # a key's size at 100%, 96 DPI pixels
MARGIN = 24
# Windows draws this colour as see-through (-transparentcolor): the overlay's
# rounded corners. Elsewhere the window is the overlay's box.
SEE_THROUGH = "#010203"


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
            if self.system == "win32":
                window.attributes("-transparentcolor", SEE_THROUGH)
        except tk.TclError:
            pass
        self.picture = tk.Label(window, borderwidth=0, highlightthickness=0, cursor="hand2",
                                background=SEE_THROUGH if self.system == "win32" else "#000000")
        self.picture.pack()
        self.picture.bind("<Button-1>", lambda _e: self.stop())
        self._draw()
        self._tick()

    def refresh(self, overlay, settings):
        """The overlay or its settings changed: drawn again - and if the keys
        or the controller did, read with new backends."""
        if not self.running:
            return
        if (settings["keys"], settings["controller"]) != (self.settings["keys"], self.settings["controller"]):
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

    def _unit(self):
        return max(6, round(self.px(UNIT) * self.settings["scale"]))

    def _image(self):
        from PIL import Image

        box_layout = key_overlay.layout(self.overlay)
        if not box_layout["boxes"]:
            return None
        picture = key_overlay.draw(box_layout, self.state, {"opacity": self.settings["opacity"]}, self._unit(),
                                   key_overlay.Images(self.overlay))
        backing = Image.new("RGBA", picture.size, SEE_THROUGH if self.system == "win32" else "#000000")
        backing.alpha_composite(picture)
        return backing.convert("RGB")

    def _draw(self):
        if not self.running:
            return
        from PIL import ImageTk

        image = self._image()
        if image is None:
            self.picture.config(image="", text="Nothing to show - no keys are allowed.", foreground="#ffffff",
                                padx=self.px(10), pady=self.px(6))
            size = (self.picture.winfo_reqwidth(), self.picture.winfo_reqheight())
        else:
            self._photo = ImageTk.PhotoImage(image, master=self.picture)
            self.picture.config(image=self._photo, text="", padx=0, pady=0)
            size = image.size
        area = screen_area.work_area(self.root, self.px)
        x, y = corner_spot(area, size, self.settings["position"], self.px(MARGIN))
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
        if apply_changes(self.state, changes):
            self._draw()
        self._after = self.root.after(POLL_MS, self._tick)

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
        was_running = self.window is not None
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None
        if was_running and not quiet:
            self.on_stop()
