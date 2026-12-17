"""Settings > Input Overlay (settings_dialog.py): whether the keys, mouse
buttons and controller are recorded for the editor's input overlay, and
which keys - the allow list, the only ones ever asked about. How it works,
and checks of it: the "i" by the section's title (input_privacy.py). What
the overlay looks like is the overlay editor's, below it
(input_overlay_editor.py).

The allowed keys: Choose Keys opens a list with a checkbox for every key,
and Quick Selections at its top (input_capture.QUICK_SELECTIONS: ALL, WASD+,
Mouse, MOBA, Controller) - ticking one adds its keys, its X takes them all
away again, and one is ticked whenever all of its keys are, however they
were chosen. Controller has no keys: it's "Controllers too". Under it,
every allowed key, each with an x to take it away.

InputOverlayForm(parent, saved run_config["input_overlay"], ...).value()
is its part of run_config; key_list_text() names the keys for a
confirmation; on_change() is called when the keys or controllers change."""

import sys
import tkinter as tk

import input_capture


def supported(system=sys.platform):
    return system == "win32" or system.startswith("linux")


def key_label(key):
    label = input_capture.KEYS[key][0]
    return label if label == key else f"{label} ({key})"


def key_list_text(keys):
    """The keys' names for a sentence: "↑" reads as "Up"."""
    def name(key):
        label = input_capture.KEYS[key][0]
        return label if any(c.isalnum() for c in label) else key

    return ", ".join(name(k) for k in keys)


def quick_selection_active(name, keys, controller=False):
    """Whether all of a Quick Selection's keys are allowed (Controller:
    whether controllers are recorded)."""
    if name == input_capture.CONTROLLER_SELECTION:
        return bool(controller)
    return set(input_capture.QUICK_SELECTIONS[name][1]) <= set(keys)


class KeyChooser:
    """Choose Keys' list: a window under the button, closed by a click
    anywhere outside it (or Esc). form: the InputOverlayForm it changes."""

    def __init__(self, form, anchor):
        self.form = form
        px = form._px
        self.top = top = tk.Toplevel(form)
        top.overrideredirect(True)
        try:
            top.attributes("-topmost", True)
        except tk.TclError:
            pass
        border = tk.Frame(top, highlightthickness=1, highlightbackground="#808080")
        border.pack(fill="both", expand=True)
        tk.Label(border, text="Quick Selections", font=("", 9, "bold")).pack(anchor="w", padx=px(8), pady=(px(6), 0))
        self.quick_vars = {}
        for name, (label, _keys) in input_capture.QUICK_SELECTIONS.items():
            row = tk.Frame(border)
            row.pack(anchor="w", fill="x", padx=(px(8), px(8)))
            var = self.quick_vars[name] = tk.BooleanVar()
            tk.Checkbutton(row, text=label, variable=var, command=lambda n=name: self._quick_ticked(n)).pack(
                side="left")
            tk.Button(row, text="×", padx=px(4), pady=0, borderwidth=0, cursor="hand2",
                      command=lambda n=name: form.clear_selection(n)).pack(side="right")
        tk.Frame(border, height=1, background="#808080").pack(fill="x", padx=px(6), pady=px(6))
        tk.Label(border, text="Keys", font=("", 9, "bold")).pack(anchor="w", padx=px(8))
        holder = tk.Frame(border)
        holder.pack(fill="both", expand=True, padx=(px(8), 0), pady=(0, px(6)))
        self.canvas = tk.Canvas(holder, highlightthickness=0, width=px(190), height=px(260))
        scroll = tk.Scrollbar(holder, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(self.canvas)
        self.canvas.create_window(0, 0, window=inner, anchor="nw")
        self.key_vars = {}
        for key in input_capture.KEYS:
            var = self.key_vars[key] = tk.BooleanVar()
            tk.Checkbutton(inner, text=key_label(key), variable=var, anchor="w",
                           command=lambda k=key: self._key_ticked(k)).pack(anchor="w", fill="x")
        inner.update_idletasks()
        self.canvas.configure(scrollregion=(0, 0, inner.winfo_reqwidth(), inner.winfo_reqheight()),
                              width=inner.winfo_reqwidth())
        for widget in (self.canvas, inner, *inner.winfo_children()):
            widget.bind("<MouseWheel>", self._wheel, add="+")
            widget.bind("<Button-4>", lambda _e: self.canvas.yview_scroll(-2, "units"), add="+")
            widget.bind("<Button-5>", lambda _e: self.canvas.yview_scroll(2, "units"), add="+")
        self.sync()
        top.update_idletasks()
        top.geometry(f"+{anchor.winfo_rootx()}+{anchor.winfo_rooty() + anchor.winfo_height()}")
        top.bind("<Escape>", lambda _e: self.close())
        top.bind("<ButtonPress>", self._pressed, add="+")
        try:
            top.grab_set()
        except tk.TclError:
            pass  # still closes from Choose Keys and Esc
        top.focus_force()

    def _wheel(self, event):
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def _pressed(self, event):
        """A click outside the list (the grab sends it here) closes it."""
        x, y = event.x_root, event.y_root
        top = self.top
        if not (top.winfo_rootx() <= x < top.winfo_rootx() + top.winfo_width()
                and top.winfo_rooty() <= y < top.winfo_rooty() + top.winfo_height()):
            self.close()

    def _quick_ticked(self, name):
        if self.quick_vars[name].get():
            self.form.use_selection(name)
        else:
            self.form.clear_selection(name)

    def _key_ticked(self, key):
        if self.key_vars[key].get():
            self.form.allow([key])
        else:
            self.form.remove_key(key)

    def sync(self):
        """The ticks as the form's keys are."""
        keys = self.form.keys
        for key, var in self.key_vars.items():
            var.set(key in keys)
        for name, var in self.quick_vars.items():
            var.set(quick_selection_active(name, keys, self.form.controller_var.get()))

    @property
    def open(self):
        try:
            return bool(self.top.winfo_exists())
        except tk.TclError:
            return False

    def close(self):
        try:
            self.top.grab_release()
            self.top.destroy()
        except tk.TclError:
            pass
        if self.form.chooser is self:
            self.form.chooser = None


class InputOverlayForm(tk.Frame):
    """overlay_needs: () -> (the keys the chosen overlay shows, whether it
    shows a controller) - for keys the overlay shows that aren't allowed."""

    def __init__(self, parent, saved, px=lambda n: n, confirm=None, error=None, overlay_needs=None, on_change=None):
        super().__init__(parent)
        self.settings = input_capture.normalize_settings(saved)
        self._px = px
        self._confirm = confirm or (lambda title, text: True)
        self._error = error or (lambda title, text: None)
        self.overlay_needs = overlay_needs or (lambda: ([], False))
        self.on_change = on_change or (lambda: None)
        s = self.settings
        self.record_var = tk.BooleanVar(value=s["record"])
        self.auto_show_var = tk.BooleanVar(value=s["auto_show"])
        self.controller_var = tk.BooleanVar(value=s["controller"])
        self.keys = list(s["keys"])
        self.chooser = None

        self.record_check = tk.Checkbutton(
            self, text="Record the allowed keys, mouse buttons and controller while the replay buffer runs, "
                       "for the editor's input overlay", variable=self.record_var, wraplength=px(560),
            justify="left", command=self._sync)
        self.record_check.pack(anchor="w")
        tk.Checkbutton(self, text="Show the overlay on clips that have it, when they're opened in the editor",
                       variable=self.auto_show_var).pack(anchor="w")
        tk.Checkbutton(self, text="Controllers too (buttons, sticks and triggers)", variable=self.controller_var,
                       command=self._controller_changed).pack(anchor="w")

        row = tk.Frame(self)
        row.pack(anchor="w", pady=(px(6), 0))
        tk.Label(row, text="Allowed keys:").pack(side="left")
        self.choose_button = tk.Button(row, text="Choose Keys ▾", command=self.toggle_chooser)
        self.choose_button.pack(side="left", padx=(px(4), 0))
        self.count_label = tk.Label(row)
        self.count_label.pack(side="left", padx=(px(8), 0))
        self.chips = tk.Frame(self)
        self.chips.pack(anchor="w", fill="x", pady=(px(4), 0))

        self.status_label = tk.Label(self, justify="left", wraplength=px(640))
        self.status_label.pack(anchor="w", pady=(px(4), 0))
        self._render_keys()
        self._sync()

    # --- keys -------------------------------------------------------------

    def toggle_chooser(self):
        if self.chooser and self.chooser.open:
            self.chooser.close()
        else:
            self.chooser = KeyChooser(self, self.choose_button)

    def active_selections(self):
        """The Quick Selections all of whose keys are allowed."""
        return [name for name in input_capture.QUICK_SELECTIONS
                if quick_selection_active(name, self.keys, self.controller_var.get())]

    def _keys_changed(self):
        self._render_keys()
        if self.chooser and self.chooser.open:
            self.chooser.sync()
        self._sync()
        self.on_change()

    def _render_keys(self):
        for child in self.chips.winfo_children():
            child.destroy()
        line = None
        for number, key in enumerate(self.keys):
            if number % 14 == 0:
                line = tk.Frame(self.chips)
                line.pack(anchor="w")
            chip = tk.Frame(line, highlightthickness=1, highlightbackground="#808080")
            chip.pack(side="left", padx=(0, self._px(4)), pady=self._px(1))
            tk.Label(chip, text=input_capture.KEYS[key][0], padx=self._px(3)).pack(side="left")
            tk.Button(chip, text="×", padx=0, pady=0, borderwidth=0, cursor="hand2",
                      command=lambda k=key: self.remove_key(k)).pack(side="left")
        if not self.keys:
            tk.Label(self.chips, text="None - no keys are recorded.").pack(anchor="w")
        active = [input_capture.QUICK_SELECTIONS[n][0] for n in self.active_selections()]
        self.count_label.config(text=f"{len(self.keys)} of {len(input_capture.KEYS)}"
                                     + (f" - {', '.join(active)}" if active else ""))

    def remove_key(self, key):
        if key in self.keys:
            self.keys.remove(key)
            self._keys_changed()

    def use_selection(self, name):
        """A Quick Selection's keys added to the list (Controller: controllers on)."""
        self.allow(input_capture.QUICK_SELECTIONS[name][1], pad=name == input_capture.CONTROLLER_SELECTION)

    def clear_selection(self, name):
        """A Quick Selection's keys taken away - all of them."""
        if name == input_capture.CONTROLLER_SELECTION:
            if self.controller_var.get():
                self.controller_var.set(False)
                self._controller_changed()
            elif self.chooser and self.chooser.open:
                self.chooser.sync()
            return
        gone = set(input_capture.QUICK_SELECTIONS[name][1])
        if gone & set(self.keys):
            self.keys = [k for k in self.keys if k not in gone]
            self._keys_changed()
        elif self.chooser and self.chooser.open:
            self.chooser.sync()

    def missing_keys(self, keys=None):
        """The overlay's keys that aren't allowed (so would never light)."""
        keys = self.overlay_needs()[0] if keys is None else keys
        return [k for k in dict.fromkeys(keys) if k in input_capture.KEYS and k not in self.keys]

    def allow(self, keys, pad=False):
        """Adds keys to the list (in the keyboard's order, as many as fit),
        and controllers if pad."""
        wanted = set(self.keys) | {k for k in keys if k in input_capture.KEYS}
        self.keys = [k for k in input_capture.KEYS if k in wanted][:input_capture.MAX_KEYS]
        if pad:
            self.controller_var.set(True)
        self._keys_changed()

    def allow_overlay_keys(self, ask=True):
        """Allows what the chosen overlay shows - after saying which."""
        keys, pad = self.overlay_needs()
        extra = self.missing_keys(keys)
        add_pad = pad and not self.controller_var.get()
        if not extra and not add_pad:
            self.set_status("The overlay's keys are all allowed already.")
            return True
        text = ""
        if extra:
            text += f"These keys will be allowed - recorded while the replay buffer runs: {key_list_text(extra)}."
        if add_pad:
            text += " Controllers will be recorded too (buttons, sticks and triggers)."
        if ask and not self._confirm("Input Overlay", text.strip()):
            return False
        self.allow(extra, add_pad)
        return True

    def _controller_changed(self):
        self._render_keys()
        if self.chooser and self.chooser.open:
            self.chooser.sync()
        self._sync()
        self.on_change()

    # --- state ------------------------------------------------------------

    def _sync(self):
        self.set_status(None)

    def set_status(self, text):
        if text is None:
            if not supported():
                text = "Not on this system yet - Windows and Linux only."
            elif self.record_var.get():
                text = ("Only the keys above are ever asked about - others can't be seen, by design. Nothing is "
                        "kept but the last replay buffer's worth, in memory, and it's saved only beside a clip.")
            else:
                text = "Off: nothing is recorded."
        self.status_label.config(text=text)

    def value(self):
        """Its part of run_config["input_overlay"]."""
        return {"record": bool(self.record_var.get()) and supported(), "auto_show": bool(self.auto_show_var.get()),
                "controller": bool(self.controller_var.get()), "keys": list(self.keys)}
