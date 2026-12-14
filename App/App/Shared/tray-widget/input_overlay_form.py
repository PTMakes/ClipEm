"""Settings > Input Overlay (settings_dialog.py): whether the keys, mouse
buttons and controller are recorded for the editor's input overlay, and
which keys - the allow list, the only ones ever asked about. How it works,
and checks of it: the "i" (input_privacy.py). What the overlay looks like
is the overlay editor's, below it (input_overlay_editor.py).

InputOverlayForm(parent, saved run_config["input_overlay"], ...).value()
is its part of run_config; key_list_text() names the keys for a
confirmation."""

import sys
import tkinter as tk
from tkinter import ttk

import input_capture

PRESET_LABELS = (("wasd", "WASD+"), ("fps", "FPS"), ("moba", "MOBA"), ("mouse", "Mouse"), ("arrows", "Arrows"),
                 ("racing", "Racing"))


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


class InputOverlayForm(tk.Frame):
    """overlay_needs: () -> (the keys the chosen overlay shows, whether it
    shows a controller) - for "Allow the Overlay's Keys"."""

    def __init__(self, parent, saved, px=lambda n: n, confirm=None, error=None, info_button=None,
                 overlay_needs=None):
        super().__init__(parent)
        self.settings = input_capture.normalize_settings(saved)
        self._px = px
        self._confirm = confirm or (lambda title, text: True)
        self._error = error or (lambda title, text: None)
        self.overlay_needs = overlay_needs or (lambda: ([], False))
        s = self.settings
        self.record_var = tk.BooleanVar(value=s["record"])
        self.auto_show_var = tk.BooleanVar(value=s["auto_show"])
        self.controller_var = tk.BooleanVar(value=s["controller"])
        self.keys = list(s["keys"])

        top = tk.Frame(self)
        top.pack(anchor="w", fill="x")
        self.record_check = tk.Checkbutton(
            top, text="Record the allowed keys, mouse buttons and controller while the replay buffer runs, "
                       "for the editor's input overlay", variable=self.record_var, wraplength=px(560),
            justify="left", command=self._sync)
        self.record_check.pack(side="left", anchor="w")
        if info_button:
            info_button(top).pack(side="left", anchor="n", padx=(px(6), 0))
        tk.Checkbutton(self, text="Show the overlay on clips that have it, when they're opened in the editor",
                       variable=self.auto_show_var).pack(anchor="w")
        tk.Checkbutton(self, text="Controllers too (buttons, sticks and triggers)", variable=self.controller_var,
                       command=self._sync).pack(anchor="w")

        presets = tk.Frame(self)
        presets.pack(anchor="w", pady=(px(6), 0))
        tk.Label(presets, text="Allowed keys:").pack(side="left")
        for preset, label in PRESET_LABELS:
            tk.Button(presets, text=label, command=lambda p=preset: self.use_preset(p)).pack(
                side="left", padx=(px(4), 0))
        tk.Button(presets, text="The Overlay's Keys", command=self.allow_overlay_keys).pack(
            side="left", padx=(px(10), 0))
        self.chips = tk.Frame(self)
        self.chips.pack(anchor="w", fill="x", pady=(px(4), 0))
        add = tk.Frame(self)
        add.pack(anchor="w", pady=(px(4), 0))
        self.add_var = tk.StringVar()
        self.add_combo = ttk.Combobox(add, textvariable=self.add_var, state="readonly", width=18, height=16)
        self.add_combo.pack(side="left")
        tk.Button(add, text="Add Key", command=self._add_key).pack(side="left", padx=(px(4), 0))
        tk.Button(add, text="Clear", command=self._clear_keys).pack(side="left", padx=(px(4), 0))
        self.count_label = tk.Label(add)
        self.count_label.pack(side="left", padx=(px(8), 0))

        self.status_label = tk.Label(self, justify="left", wraplength=px(640))
        self.status_label.pack(anchor="w", pady=(px(4), 0))
        self._render_keys()
        self._sync()

    # --- keys -------------------------------------------------------------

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
        choices = [k for k in input_capture.KEYS if k not in self.keys]
        self.add_combo.config(values=[key_label(k) for k in choices])
        self._choices = dict(zip([key_label(k) for k in choices], choices, strict=True))
        self.count_label.config(text=f"{len(self.keys)} of {input_capture.MAX_KEYS}")

    def remove_key(self, key):
        self.keys.remove(key)
        self._render_keys()

    def _add_key(self):
        key = self._choices.get(self.add_var.get())
        if key and key not in self.keys and len(self.keys) < input_capture.MAX_KEYS:
            self.keys.append(key)
            self.add_var.set("")
            self._render_keys()

    def _clear_keys(self):
        self.keys = []
        self._render_keys()

    def use_preset(self, preset):
        """The preset's keys, in place of the list."""
        self.keys = list(input_capture.PRESETS[preset])
        self._render_keys()
        self._sync()

    def missing_keys(self, keys=None):
        """The overlay's keys that aren't allowed (so would never light)."""
        keys = self.overlay_needs()[0] if keys is None else keys
        return [k for k in dict.fromkeys(keys) if k in input_capture.KEYS and k not in self.keys]

    def allow(self, keys, pad=False):
        """Adds keys to the list (as many as fit), and controllers if pad."""
        self.keys = (self.keys + [k for k in dict.fromkeys(keys) if k not in self.keys])[:input_capture.MAX_KEYS]
        if pad:
            self.controller_var.set(True)
        self._render_keys()
        self._sync()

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
