"""Settings > Input Overlay (settings_dialog.py): whether the keys, mouse
buttons and controller are recorded for the editor's input overlay, which
keys - the allow list, the only ones ever asked about - and how the overlay
looks. How it works, and checks of it: the "i" (input_privacy.py).

InputOverlayForm(parent, saved run_config["input_overlay"], ...).value()
is what goes back in run_config; key_list_text() names the keys for a
confirmation."""

import sys
import tkinter as tk
from tkinter import ttk

import input_capture

LAYOUT_LABELS = {"keys": "Keys", "controller": "Controller", "racing": "Racing"}
POSITION_LABELS = {"top-left": "Top left", "top-right": "Top right", "bottom-left": "Bottom left",
                   "bottom-right": "Bottom right"}
PRESET_LABELS = (("wasd", "WASD+"), ("fps", "FPS"), ("moba", "MOBA"), ("mouse", "Mouse"), ("arrows", "Arrows"),
                 ("racing", "Racing"))
RACING_LABELS = (("accelerate", "Accelerate"), ("brake", "Brake"), ("left", "Steer left"), ("right", "Steer right"))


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


def parse_racing(text):
    """"Up, W, pad:RT" -> (inputs, the words that aren't one)."""
    inputs, bad = [], []
    for word in (w.strip() for w in text.replace(";", ",").split(",")):
        if not word:
            continue
        if word in input_capture.KEYS or (word.startswith("pad:") and word[4:].rstrip("+-") in
                                          input_capture.PAD_BUTTONS + input_capture.PAD_AXES):
            if word not in inputs:
                inputs.append(word)
        else:
            bad.append(word)
    return inputs, bad


def racing_keys(racing_map):
    """The keys (not controller inputs) a racing map uses - they need to be allowed."""
    return [i for inputs in racing_map.values() for i in inputs if not i.startswith("pad:")]


def racing_uses_pad(racing_map):
    return any(i.startswith("pad:") for inputs in racing_map.values() for i in inputs)


class InputOverlayForm(tk.Frame):
    def __init__(self, parent, saved, px=lambda n: n, confirm=None, error=None, info_button=None):
        super().__init__(parent)
        self.settings = input_capture.normalize_settings(saved)
        self._px = px
        self._confirm = confirm or (lambda title, text: True)
        self._error = error or (lambda title, text: None)
        s = self.settings
        self.record_var = tk.BooleanVar(value=s["record"])
        self.auto_show_var = tk.BooleanVar(value=s["auto_show"])
        self.controller_var = tk.BooleanVar(value=s["controller"])
        self.layout_var = tk.StringVar(value=LAYOUT_LABELS[s["layout"]])
        self.position_var = tk.StringVar(value=POSITION_LABELS[s["position"]])
        self.scale_var = tk.StringVar(value=str(round(s["scale"] * 100)))
        self.opacity_var = tk.StringVar(value=str(round(s["opacity"] * 100)))
        self.keys = list(s["keys"])
        self.racing_vars = {element: tk.StringVar(value=", ".join(s["racing_map"][element]))
                            for element, _label in RACING_LABELS}

        top = tk.Frame(self)
        top.pack(anchor="w", fill="x")
        self.record_check = tk.Checkbutton(
            top, text="Record the allowed keys, mouse buttons and controller while the replay buffer runs, "
                       "for the editor's input overlay", variable=self.record_var, wraplength=px(470),
            justify="left", command=self._sync)
        self.record_check.pack(side="left", anchor="w")
        if info_button:
            info_button(top).pack(side="left", anchor="n", padx=(px(6), 0))
        tk.Checkbutton(self, text="Show the overlay on clips that have it, when they're opened in the editor",
                       variable=self.auto_show_var).pack(anchor="w")
        tk.Checkbutton(self, text="Controllers too (buttons, sticks and triggers)", variable=self.controller_var,
                       command=self._sync).pack(anchor="w")

        look = tk.Frame(self)
        look.pack(anchor="w", pady=(px(6), 0))
        tk.Label(look, text="Overlay:").pack(side="left")
        layout = ttk.Combobox(look, textvariable=self.layout_var, values=list(LAYOUT_LABELS.values()),
                              state="readonly", width=11)
        layout.pack(side="left", padx=(px(4), 0))
        layout.bind("<<ComboboxSelected>>", lambda _e: self._on_layout())
        tk.Label(look, text="Corner:").pack(side="left", padx=(px(10), 0))
        ttk.Combobox(look, textvariable=self.position_var, values=list(POSITION_LABELS.values()), state="readonly",
                     width=12).pack(side="left", padx=(px(4), 0))
        tk.Label(look, text="Size:").pack(side="left", padx=(px(10), 0))
        tk.Spinbox(look, from_=25, to=400, increment=5, textvariable=self.scale_var, width=4).pack(side="left")
        tk.Label(look, text="%  Opacity:").pack(side="left")
        tk.Spinbox(look, from_=10, to=100, increment=5, textvariable=self.opacity_var, width=4).pack(side="left")
        tk.Label(look, text="%").pack(side="left")

        presets = tk.Frame(self)
        presets.pack(anchor="w", pady=(px(8), 0))
        tk.Label(presets, text="Allowed keys:").pack(side="left")
        for preset, label in PRESET_LABELS:
            tk.Button(presets, text=label, command=lambda p=preset: self.use_preset(p)).pack(
                side="left", padx=(px(4), 0))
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

        self.racing = tk.Frame(self)
        tk.Label(self.racing, text="Racing - what each part shows (keys, or pad:A, pad:RT, pad:LX-...):").grid(
            row=0, column=0, columnspan=2, sticky="w")
        for row, (element, label) in enumerate(RACING_LABELS, start=1):
            tk.Label(self.racing, text=f"{label}:").grid(row=row, column=0, sticky="w")
            tk.Entry(self.racing, textvariable=self.racing_vars[element], width=34).grid(
                row=row, column=1, sticky="w", padx=(px(6), 0), pady=px(1))

        self.status_label = tk.Label(self, justify="left", wraplength=px(470))
        self.status_label.pack(anchor="w", pady=(px(6), 0))
        self._render_keys()
        self._sync()

    # --- keys -------------------------------------------------------------

    def _render_keys(self):
        for child in self.chips.winfo_children():
            child.destroy()
        line = None
        for number, key in enumerate(self.keys):
            if number % 10 == 0:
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
        """The preset's keys - Racing's are added to the list (with the
        overlay set to Racing), after saying which; others replace it."""
        keys = input_capture.PRESETS[preset]
        if preset == "racing":
            racing_map = self._racing_map(report=False)
            extra = [k for k in dict.fromkeys(keys + racing_keys(racing_map)) if k not in self.keys]
            text = "The Racing overlay shows accelerate, brake and steering."
            if extra:
                text += f" These keys will be allowed - recorded while the replay buffer runs: {key_list_text(extra)}."
            if racing_uses_pad(racing_map) and not self.controller_var.get():
                text += " Controllers will be recorded too (triggers, the left stick)."
            if not self._confirm("Racing Overlay", text):
                return
            self.keys = (self.keys + extra)[:input_capture.MAX_KEYS]
            self.layout_var.set(LAYOUT_LABELS["racing"])
            if racing_uses_pad(racing_map):
                self.controller_var.set(True)
        else:
            self.keys = list(keys)
            if self.layout_var.get() == LAYOUT_LABELS["racing"]:
                self.layout_var.set(LAYOUT_LABELS["keys"])
        self._render_keys()
        self._sync()

    def _on_layout(self):
        if self.layout_var.get() == LAYOUT_LABELS["racing"]:
            self.use_preset("racing")
        elif self.layout_var.get() == LAYOUT_LABELS["controller"] and not self.controller_var.get():
            self.controller_var.set(True)
        self._sync()

    def _racing_map(self, report=True):
        found = {}
        for element, label in RACING_LABELS:
            inputs, bad = parse_racing(self.racing_vars[element].get())
            if bad and report:
                raise ValueError(f"Racing {label.lower()}: {', '.join(bad)} isn't a key or controller input.")
            found[element] = inputs
        return found

    # --- state ------------------------------------------------------------

    def _sync(self):
        if self.layout_var.get() == LAYOUT_LABELS["racing"]:
            self.racing.pack(anchor="w", pady=(self._px(6), 0), before=self.status_label)
        else:
            self.racing.pack_forget()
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
        """run_config["input_overlay"]. Raises ValueError for what can't be saved."""
        racing = self._racing_map()
        layout = next(k for k, v in LAYOUT_LABELS.items() if v == self.layout_var.get())
        keys = list(self.keys)
        if layout == "racing":
            missing = [k for k in dict.fromkeys(racing_keys(racing)) if k not in keys]
            if missing:
                raise ValueError(f"Racing uses {key_list_text(missing)} - add them to the allowed keys.")
        for name, var, low, high in (("Size", self.scale_var, 25, 400), ("Opacity", self.opacity_var, 10, 100)):
            try:
                number = int(var.get())
            except ValueError:
                number = None
            if number is None or not low <= number <= high:
                raise ValueError(f"{name} has to be {low}-{high}%.")
        saved = dict(self.settings, record=bool(self.record_var.get()) and supported(),
                     auto_show=bool(self.auto_show_var.get()), controller=bool(self.controller_var.get()),
                     keys=keys, layout=layout,
                     position=next(k for k, v in POSITION_LABELS.items() if v == self.position_var.get()),
                     scale=int(self.scale_var.get()) / 100, opacity=int(self.opacity_var.get()) / 100,
                     racing_map=racing)
        return input_capture.normalize_settings(saved)
