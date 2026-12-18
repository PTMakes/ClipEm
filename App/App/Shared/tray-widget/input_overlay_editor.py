"""Settings > Input Overlay's overlay editor: which overlay the editor and
exports draw, where on the video it goes, and the overlays themselves -
each a .json file (input_overlays.py) of buttons, bars, sticks and labels,
their inputs, positions, sizes, images and colours.

At the top, where the overlay goes on the video (Corner - or Custom, its
own spot, once Test It's overlay is dragged somewhere - Size, Opacity,
Backing); then the overlay itself (Preset: All Selected Keys, or the user's
own) and Test It (input_overlay_test.py: the overlay on the screen, lit as
keys are pressed - nothing kept). Its colours are UI Customization's
(themed() - colors_source, the page's colours as they're picked).

The picture is drawn by key_overlay.py, as exports draw it. Above it Add,
Undo and Redo (Ctrl+Z, Ctrl+Y or Ctrl+Shift+Z); Test It to its right,
level with its middle. Click an element to choose it - under the picture,
Copy, Remove and Scale (- / +) show while any are chosen; drag it to move
it, its corner square to size it (both snap to SNAP units; hold Alt not
to). Drag across an empty spot to choose every element the box touches,
Shift or Ctrl+click to add or take away one, Ctrl+A for all: dragging any
of them moves them all, and the corner square of the box round them sizes
them all together. The arrow keys move the chosen too (Shift: a whole
unit), Delete removes them, Ctrl+D copies them. A click or right-click on
an empty spot, or Add, offers what to add there: a list on the picture
itself ("Add:"), which a click anywhere else or Escape closes. The
element's settings are in Element Settings, below - closed until opened.

The allowed keys come from the Input Overlay section above; until they're
saved, Test It and the recording still see the saved ones (on Linux the
key helper's allow list changes only on Save) - the bar over the picture
says so.

The presets (All Selected Keys, WASD+ and Mouse, Controller Only) can't be changed: the first change makes the user's own copy
("<name> (edited)"), which is what's then changed. Nothing is written until
Settings' Save (save_files()); Cancel forgets it all.

OverlayEditor(parent, saved run_config["input_overlay"], ...).value() is
{"overlay", "position", "x", "y", "scale", "opacity"} for run_config."""

import copy
import os
import sys
import tkinter as tk
from tkinter import ttk

import input_capture
import input_overlay_test
import input_overlays
import key_overlay

POSITION_LABELS = {"top-left": "Top left", "top-right": "Top right", "bottom-left": "Bottom left",
                   "bottom-right": "Bottom right"}
# Its own spot: X and Y beside it say where (its centre, in the screen's pixels) - typed, or Test It dragged.
CUSTOM_LABEL = "Custom"


def _combobox(*args, **kw):
    """A ttk.Combobox wide enough for its longest entry (dark_theme.FitCombobox, where it's there)."""
    try:
        import dark_theme

        return dark_theme.FitCombobox(*args, **kw)
    except (ImportError, AttributeError):
        return ttk.Combobox(*args, **kw)


KIND_LABELS = {"button": "Button", "bar": "Bar", "stick": "Stick", "label": "Label", "panel": "Shape"}
SHAPE_LABELS = {"rounded": "Rounded", "rect": "Square corners", "circle": "Circle", "gamepad": "Controller"}
DIRECTION_LABELS = {"up": "Fills up", "down": "Fills down", "left": "Fills left", "right": "Fills right"}
STICK_LABELS = {("LX", "LY"): "Left stick", ("RX", "RY"): "Right stick"}
IMAGE_LABELS = (("image", "Image"), ("pressed_image", "Pressed"), ("knob_image", "Knob"))
ELEMENT_COLORS = (("key", "Key"), ("pressed", "Pressed"), ("text", "Text"))
SNAP = 0.05
SCALE_STEP = 1.1  # Scale's - and + : 10% at a time
ADD_LIST_BACKGROUND = "#2b2b33"
NUDGE, BIG_NUDGE = 0.05, 1.0
CANVAS_W, CANVAS_H = 470, 215  # 96 DPI pixels
MAX_UNDO = 100
MAX_UNIT = 56
HANDLE = 7  # the resize square's size, 96 DPI pixels
EDITOR_BACKGROUND = "#3a3a44"
GRID = "#46464f"
SELECTED = "#ffcc33"
NOTICE_BACKGROUND, NOTICE_TEXT = "#4a3d12", "#ffd76a"
SHIFT, CONTROL, ALT = 0x0001, 0x0004, 0x0008  # event.state bits


def snap(value, free=False):
    return round(value, 3) if free else round(round(value / SNAP) * SNAP, 3)


IDLE = {"keys": set(), "buttons": set(), "axes": {}}


def popup_menu(menu, x, y):
    """Shows menu at screen x, y; a click anywhere else closes it. (Its grab
    isn't let go here: on X11 that left it on the screen whatever was clicked.)"""
    menu.tk_popup(x, y)


def _muted():
    try:
        import dark_theme

        return dark_theme.MUTED or "#9a9aa6"
    except ImportError:
        return "#9a9aa6"


class Dialogs:
    """What the editor asks the user through - Settings' own popups and
    pickers; tests pass their own."""

    def __init__(self, root, px):
        self.root, self.px = root, px

    def confirm(self, title, text):
        import popups

        return popups.askyesno(title, text, parent=self.root)

    def error(self, title, text):
        import popups

        popups.showerror(title, text, parent=self.root, report=False)

    def ask_string(self, title, prompt, initial=""):
        import popups

        return popups.askstring(title, prompt, initialvalue=initial, parent=self.root)

    def open_file(self, title, filetypes):
        import file_dialogs

        return file_dialogs.askopenfilename(parent=self.root, title=title, filetypes=filetypes)

    def save_file(self, title, initialfile):
        import file_dialogs

        return file_dialogs.asksaveasfilename(parent=self.root, title=title, initialfile=initialfile,
                                              defaultextension=".json",
                                              filetypes=[("Input overlays", "*.json"), ("All files", "*")])

    def color(self, initial, title):
        import color_picker

        return color_picker.ask_color(self.root, initial, title, self.px)


class OverlayEditor(tk.Frame):
    def __init__(self, parent, saved, px=lambda n: n, dialogs=None, on_change=None, user_dir=None,
                 colors_source=None, tester=None):
        super().__init__(parent)
        self.settings = input_capture.normalize_settings(saved)
        self._px = px
        self.dialogs = dialogs or Dialogs(self.winfo_toplevel(), px)
        self.on_change = on_change or (lambda: None)
        self.user_dir = user_dir
        # The input overlay colours: () -> {"key", "pressed", ...}, else the saved theme's.
        self.colors_source = colors_source
        # The allowed keys and whether controllers are recorded - the preset shows them
        # (settings_dialog wires them to the Input Overlay section).
        self.keys_source = lambda: list(self.settings["keys"])
        self.controller_source = lambda: self.settings["controller"]
        self.tester = tester or input_overlay_test.OverlayTest(self.winfo_toplevel(), px, on_stop=self._test_stopped)
        self.tester.on_moved = self.set_spot  # Test It's overlay dragged: its spot is the overlay's
        self.entries = input_overlays.list_overlays(user_dir)  # [{"id", "name", "preset"}]
        self.overlays = {}  # id -> the overlay as it is in this window
        self.changed = set()  # user overlays to write on Save
        self.deleted = set()  # user overlays to remove on Save
        self.selected = None  # an element's id: the one Element Settings show
        self.selection = []  # every chosen element's id - selected among them
        self._drag = None
        self._undo, self._redo = [], []  # snapshots (_snapshot())
        self._undo_key = None  # what the last snapshot was for: one for a run of the same change
        self._quiet = 0  # inside one change: no more snapshots
        # The allowed keys and controllers as last saved: what Test It and
        # the recording really see until Save (the notice says so).
        self.saved_capture = (list(self.settings["keys"]), bool(self.settings["controller"]))
        self._photo = None
        self._view = None  # (unit, origin x, origin y) the picture is drawn at
        self._loading = False
        chosen = self.settings["overlay"]
        if not any(e["id"] == chosen for e in self.entries):
            chosen = input_overlays.DEFAULT_ID
        self.current_id = chosen

        s = self.settings
        self.overlay_var = tk.StringVar()
        # Where the overlay's centre is, in fractions of the video, once it's dragged - else None.
        self.spot = (s["x"], s["y"]) if s["x"] is not None and s["y"] is not None else None
        self.position_var = tk.StringVar(value=CUSTOM_LABEL if self.spot else POSITION_LABELS[s["position"]])
        self.spot_x_var, self.spot_y_var = tk.StringVar(), tk.StringVar()
        self._corner = s["position"]  # the last corner: where Custom starts from
        self.scale_var = tk.StringVar(value=str(round(s["scale"] * 100)))
        self.opacity_var = tk.StringVar(value=str(round(s["opacity"] * 100)))
        self.details_open = False
        # Test It follows Corner, Size and Opacity as they change, typed or picked.
        for var in (self.position_var, self.scale_var, self.opacity_var):
            var.trace_add("write", lambda *_a: self._test_refresh())
        self._build()
        self.show_overlay(self.current_id)

    # --- building ---------------------------------------------------------

    def _build(self):
        px = self._px
        place = tk.Frame(self)
        place.pack(anchor="w")
        tk.Label(place, text="Corner:").pack(side="left")
        self.position_combo = _combobox(place, textvariable=self.position_var, values=self._position_values(),
                                        state="readonly", width=8)
        self.position_combo.pack(side="left", padx=(px(4), 0))
        self.position_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_position())
        # Custom's X and Y: shown while it's Custom.
        self.spot_box = tk.Frame(place)
        screen = self._screen()
        self.spot_spins = {}
        for axis, var, size in (("X", self.spot_x_var, screen[0]), ("Y", self.spot_y_var, screen[1])):
            tk.Label(self.spot_box, text=f"{axis}:").pack(side="left", padx=(px(6), 0))
            spin = tk.Spinbox(self.spot_box, from_=0, to=size, increment=1, textvariable=var, width=5,
                              command=self._on_spot_typed)
            spin.pack(side="left")
            spin.bind("<Return>", lambda _e: self._on_spot_typed())
            spin.bind("<FocusOut>", lambda _e: self._on_spot_typed())
            self.spot_spins[axis] = spin
        self._show_spot()
        tk.Label(place, text="Size:").pack(side="left", padx=(px(10), 0))
        tk.Spinbox(place, from_=25, to=400, increment=5, textvariable=self.scale_var, width=4).pack(side="left")
        tk.Label(place, text="%  Opacity:").pack(side="left")
        tk.Spinbox(place, from_=10, to=100, increment=5, textvariable=self.opacity_var, width=4,
                   command=self.redraw).pack(side="left")
        tk.Label(place, text="%  Backing:").pack(side="left")
        self.backing_var = tk.StringVar()
        backing = tk.Spinbox(place, from_=0, to=100, increment=5, textvariable=self.backing_var, width=4,
                             command=self._on_backing)
        backing.pack(side="left")
        backing.bind("<Return>", lambda _e: self._on_backing())
        backing.bind("<FocusOut>", lambda _e: self._on_backing())
        tk.Label(place, text="%").pack(side="left")

        top = tk.Frame(self)
        top.pack(anchor="w", fill="x", pady=(px(4), 0))
        tk.Label(top, text="Preset:").pack(side="left")
        self.overlay_combo = _combobox(top, textvariable=self.overlay_var, state="readonly", width=22)
        self.overlay_combo.pack(side="left", padx=(px(4), 0))
        self.overlay_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_pick())
        self.new_menu = tk.Menu(self, tearoff=False)
        self.new_menu.add_command(label="Blank", command=lambda: self.new_overlay("blank"))
        self.new_menu.add_command(label="From the allowed keys", command=lambda: self.new_overlay("keys"))
        self.new_menu.add_command(label="Copy of this one", command=lambda: self.new_overlay("copy"))
        self.new_button = tk.Button(top, text="New ▾", command=self._show_new_menu)
        self.new_button.pack(side="left", padx=(px(6), 0))
        self.rename_button = tk.Button(top, text="Rename", command=self.rename_overlay)
        self.rename_button.pack(side="left", padx=(px(4), 0))
        self.delete_overlay_button = tk.Button(top, text="Delete", command=self.delete_overlay)
        self.delete_overlay_button.pack(side="left", padx=(px(4), 0))
        tk.Button(top, text="Import...", command=self.import_overlay).pack(side="left", padx=(px(4), 0))
        tk.Button(top, text="Export...", command=self.export_overlay).pack(side="left", padx=(px(4), 0))

        # Changed allowed keys aren't seen until Save: said here, over the picture.
        self.notice = tk.Frame(self, background=NOTICE_BACKGROUND)
        self.notice_label = tk.Label(
            self.notice, background=NOTICE_BACKGROUND, foreground=NOTICE_TEXT, justify="left", anchor="w",
            wraplength=px(CANVAS_W + 60),
            text="ⓘ The allowed keys changed - Save first: until then, Test It and the recording still use the "
                 "keys as they were last saved, so the new ones won't light up.")
        self.notice_label.pack(fill="x", padx=px(6), pady=px(3))

        tools = tk.Frame(self)
        tools.pack(anchor="w", fill="x", pady=(px(4), 0))
        self.tools_row = tools
        self.add_button = tk.Button(tools, text="Add ▾", command=self._show_add_menu_below)
        self.add_button.pack(side="left")
        self.undo_button = tk.Button(tools, text="↶ Undo", command=self.undo, state="disabled")
        self.undo_button.pack(side="left", padx=(px(6), 0))
        self.redo_button = tk.Button(tools, text="↷ Redo", command=self.redo, state="disabled")
        self.redo_button.pack(side="left", padx=(px(2), 0))
        tk.Label(tools, text="Click an empty spot to add; drag across to choose several", fg=_muted()).pack(
            side="left", padx=(px(6), 0))

        view = tk.Frame(self)
        view.pack(anchor="w", fill="x", pady=(px(3), 0))
        self.canvas = tk.Canvas(view, width=px(CANVAS_W), height=px(CANVAS_H), background=EDITOR_BACKGROUND,
                                highlightthickness=1, highlightbackground=GRID, takefocus=True, cursor="arrow")
        self.canvas.pack(side="left", anchor="n")
        self.test_button = tk.Button(view, text="Test It", command=self.toggle_test)
        self.test_button.pack(side="left", anchor="w", padx=(px(6), 0))  # centred beside the picture
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        for button in ("<ButtonPress-3>", "<ButtonPress-2>" if sys.platform == "darwin" else None):
            if button:
                self.canvas.bind(button, self._right_press)
        for key, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
            self.canvas.bind(f"<{key}>", lambda _e, x=dx, y=dy: self.nudge(x * NUDGE, y * NUDGE) or "break")
            self.canvas.bind(f"<Shift-{key}>", lambda _e, x=dx, y=dy: self.nudge(x * BIG_NUDGE, y * BIG_NUDGE)
                             or "break")
        self.canvas.bind("<Escape>", lambda _e: self.hide_add_list())
        self.canvas.bind("<Delete>", lambda _e: self.delete_element())
        self.canvas.bind("<BackSpace>", lambda _e: self.delete_element())
        self.canvas.bind("<Control-d>", lambda _e: self.duplicate_element() or "break")
        self.canvas.bind("<Control-a>", lambda _e: self.select_all() or "break")
        self.canvas.bind("<Control-z>", lambda _e: self.undo() or "break")
        for sequence in ("<Control-y>", "<Control-Shift-Z>", "<Control-Shift-z>"):
            self.canvas.bind(sequence, lambda _e: self.redo() or "break")
        # What to add: a list drawn on the picture itself (redraw() puts it
        # back) - part of this window, so never left over other apps, as a
        # popup menu could be.
        self.add_list = tk.Frame(self.canvas, background=ADD_LIST_BACKGROUND, highlightthickness=1,
                                 highlightbackground=SELECTED)
        tk.Label(self.add_list, text="Add:", font=("", 9, "bold"), background=ADD_LIST_BACKGROUND,
                 foreground=_muted(), anchor="w").pack(fill="x", padx=px(6), pady=(px(3), px(1)))
        self.add_list_buttons = {}
        for kind, label in KIND_LABELS.items():
            button = tk.Button(self.add_list, text=label, anchor="w", relief="flat", borderwidth=0, padx=px(10),
                               pady=px(1), cursor="hand2", command=lambda k=kind: self._add_from_list(k))
            button.pack(fill="x")
            self.add_list_buttons[kind] = button
        self._add_list_at = None  # canvas x, y while the list is shown
        self._add_at = None  # where on the picture the list was asked for, in units

        below = tk.Frame(self)
        below.pack(anchor="w", fill="x", pady=(px(3), 0))
        self.details_button = tk.Button(below, text="▸ Element Settings", relief="flat", cursor="hand2",
                                        command=self.toggle_details)
        self.details_button.pack(side="left")
        # For the chosen elements, in one place under the picture (shown while
        # any are chosen): Copy, Remove, and Scale - all of them together.
        self.element_tools = tk.Frame(below)
        self.duplicate_button = tk.Button(self.element_tools, text="Copy", command=self.duplicate_element)
        self.duplicate_button.pack(side="left")
        self.remove_button = tk.Button(self.element_tools, text="Remove", command=self.delete_element)
        self.remove_button.pack(side="left", padx=(px(3), 0))
        tk.Label(self.element_tools, text="Scale:").pack(side="left", padx=(px(10), px(2)))
        self.smaller_button = tk.Button(self.element_tools, text="−", width=2,
                                        command=lambda: self.scale_selection(1 / SCALE_STEP))
        self.smaller_button.pack(side="left")
        self.bigger_button = tk.Button(self.element_tools, text="+", width=2,
                                       command=lambda: self.scale_selection(SCALE_STEP))
        self.bigger_button.pack(side="left", padx=(px(2), 0))

        self.props = tk.Frame(self)  # packed by toggle_details()
        self._build_props()
        self.status_label = tk.Label(self, justify="left", anchor="w", wraplength=px(720))
        self.status_label.pack(anchor="w", fill="x", pady=(px(3), 0))
        self._status_color = self.status_label.cget("foreground")

    def _build_props(self):
        px, frame = self._px, self.props
        self.prop_vars = {key: tk.StringVar() for key in (
            "kind", "label", "inputs", "x", "y", "w", "h", "shape", "direction", "stick", "font_size", "add_input")}
        self.prop_widgets = []
        row = 0

        def put(widget, column, **options):
            widget.grid(row=row, column=column, sticky="w", pady=px(1), **options)
            self.prop_widgets.append(widget)
            return widget

        self.props_title = tk.Label(frame, text="", font=("", 9, "bold"))
        self.props_title.grid(row=row, column=0, columnspan=4, sticky="w")
        row += 1
        put(tk.Label(frame, text="Kind"), 0)
        kind = put(_combobox(frame, textvariable=self.prop_vars["kind"], values=list(KIND_LABELS.values()),
                                state="readonly", width=8), 1)
        kind.bind("<<ComboboxSelected>>", lambda _e: self._set_from_combo("kind", KIND_LABELS))
        put(tk.Label(frame, text="Shape"), 2, padx=(px(6), 0))
        shape = put(_combobox(frame, textvariable=self.prop_vars["shape"], values=list(SHAPE_LABELS.values()),
                                 state="readonly", width=11), 3)
        shape.bind("<<ComboboxSelected>>", lambda _e: self._set_from_combo("shape", SHAPE_LABELS))
        row += 1
        put(tk.Label(frame, text="Label"), 0)
        label = put(tk.Entry(frame, textvariable=self.prop_vars["label"], width=12), 1)
        label.bind("<KeyRelease>", lambda _e: self.set_property("label", self.prop_vars["label"].get()))
        put(tk.Label(frame, text="Text size"), 2, padx=(px(6), 0))
        size = put(tk.Spinbox(frame, from_=0, to=400, increment=5, textvariable=self.prop_vars["font_size"], width=5,
                              command=self._on_font_size), 3)
        size.bind("<Return>", lambda _e: self._on_font_size())
        size.bind("<FocusOut>", lambda _e: self._on_font_size())
        row += 1
        put(tk.Label(frame, text="Inputs"), 0)
        inputs = put(tk.Entry(frame, textvariable=self.prop_vars["inputs"], width=30), 1, columnspan=3)
        inputs.bind("<Return>", lambda _e: self._on_inputs_typed())
        inputs.bind("<FocusOut>", lambda _e: self._on_inputs_typed())
        row += 1
        put(tk.Label(frame, text="Add input"), 0)
        self._input_choices = {input_overlays.input_label(name): name for name in input_overlays.all_inputs()}
        add = put(_combobox(frame, textvariable=self.prop_vars["add_input"], values=list(self._input_choices),
                               state="readonly", width=22, height=18), 1, columnspan=3)
        add.bind("<<ComboboxSelected>>", lambda _e: self._on_add_input())
        row += 1
        self.number_spins = {}
        for pair in (("x", "X"), ("y", "Y")), (("w", "Width"), ("h", "Height")):
            for column, (key, text) in enumerate(pair):
                put(tk.Label(frame, text=text), column * 2, padx=(px(6), 0) if column else 0)
                spin = put(tk.Spinbox(frame, from_=0, to=input_overlays.MAX_UNITS, increment=SNAP, format="%.2f",
                                      textvariable=self.prop_vars[key], width=6,
                                      command=lambda k=key: self._on_number(k)), column * 2 + 1)
                spin.bind("<Return>", lambda _e, k=key: self._on_number(k))
                spin.bind("<FocusOut>", lambda _e, k=key: self._on_number(k))
                self.number_spins[key] = spin
            row += 1
        put(tk.Label(frame, text="Bar"), 0)
        self.direction_combo = put(_combobox(frame, textvariable=self.prop_vars["direction"],
                                                values=list(DIRECTION_LABELS.values()), state="readonly", width=10), 1)
        self.direction_combo.bind("<<ComboboxSelected>>", lambda _e: self._set_from_combo("direction",
                                                                                          DIRECTION_LABELS))
        put(tk.Label(frame, text="Stick"), 2, padx=(px(6), 0))
        self.stick_combo = put(_combobox(frame, textvariable=self.prop_vars["stick"],
                                            values=list(STICK_LABELS.values()), state="readonly", width=11), 3)
        self.stick_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_stick())
        row += 1
        self.image_labels = {}
        images = put(tk.Frame(frame), 0, columnspan=4)
        for key, text in IMAGE_LABELS:
            tk.Label(images, text=f"{text}:").pack(side="left", padx=(px(4) if key != "image" else 0, 0))
            name = tk.Label(images, text="-", width=6, anchor="w")
            name.pack(side="left")
            self.image_labels[key] = name
            tk.Button(images, text="...", padx=px(3), pady=0,
                      command=lambda k=key: self.choose_image(k)).pack(side="left")
            tk.Button(images, text="×", padx=px(3), pady=0,
                      command=lambda k=key: self.set_image(k, None)).pack(side="left")
        row += 1
        colours = put(tk.Frame(frame), 0, columnspan=4)
        tk.Label(colours, text="Own colours:").pack(side="left")
        self.element_color_buttons = {}
        for key, text in ELEMENT_COLORS:
            button = tk.Button(colours, text=text, command=lambda k=key, t=text: self.pick_element_color(k, t))
            button.pack(side="left", padx=(px(3), 0))
            self.element_color_buttons[key] = button
        tk.Button(colours, text="Overlay's", command=self.clear_element_colors).pack(side="left", padx=(px(6), 0))

    # --- overlays ---------------------------------------------------------

    def overlay(self, overlay_id=None):
        overlay_id = overlay_id or self.current_id
        if overlay_id not in self.overlays:
            loaded = input_overlays.load_overlay(overlay_id, self.user_dir, settings=self.capture_settings())
            self.overlays[overlay_id] = input_overlays.embedded(loaded)
        return self.overlays[overlay_id]

    def capture_settings(self):
        """input_capture's settings as this window has them: the allowed keys
        and controllers from the Input Overlay section, the rest from here."""
        settings = dict(self.settings, keys=list(self.keys_source()), controller=bool(self.controller_source()))
        try:
            settings.update(self.value())
        except ValueError:
            pass
        return settings

    def keys_changed(self):
        """The allowed keys or controllers changed: the preset shows them."""
        self.overlays.pop(input_overlays.DEFAULT_ID, None)
        if self.is_preset():
            self.selected = None
            self.selection = []
            self._view = None
            self.redraw()
            self._show_props()
            self.set_status(None)
        self.update_notice()
        self._test_refresh()

    def unsaved_keys(self):
        """Whether the allowed keys or controllers differ from the saved ones."""
        keys, controller = list(self.keys_source()), bool(self.controller_source())
        saved_keys, saved_controller = self.saved_capture
        return set(keys) != set(saved_keys) or controller != saved_controller

    def update_notice(self):
        """The "Save first" bar over the picture: shown while the allowed keys aren't saved."""
        if self.unsaved_keys():
            if not self.notice.winfo_manager():
                self.notice.pack(anchor="w", fill="x", pady=(self._px(4), 0), before=self.tools_row)
        elif self.notice.winfo_manager():
            self.notice.pack_forget()

    def mark_saved(self, keys, controller):
        """Settings were saved with these allowed keys and controllers."""
        self.saved_capture = (list(keys), bool(controller))
        self.update_notice()

    def colors(self):
        return self.colors_source() if self.colors_source else None

    @property
    def current(self):
        return self.overlay()

    def is_preset(self, overlay_id=None):
        return (overlay_id or self.current_id).startswith("preset:")

    def _names(self):
        return [f"{e['name']}{' (preset)' if e['preset'] else ''}" for e in self.entries]

    def show_overlay(self, overlay_id):
        self.current_id = overlay_id
        self.selected = None
        self.selection = []
        self.overlay_combo.config(values=self._names())
        index = next((i for i, e in enumerate(self.entries) if e["id"] == overlay_id), 0)
        self.overlay_var.set(self._names()[index] if self.entries else "")
        preset = self.is_preset()
        for button in (self.rename_button, self.delete_overlay_button):
            button.config(state="disabled" if preset else "normal")
        self.backing_var.set(str(round(self.current["style"]["background_opacity"] * 100)))
        self._view = None
        self.redraw()
        self._show_props()
        self.set_status(None)
        self.on_change()

    def _on_pick(self):
        index = self.overlay_combo.current()
        if 0 <= index < len(self.entries):
            self.show_overlay(self.entries[index]["id"])

    def _show_new_menu(self):
        popup_menu(self.new_menu, self.new_button.winfo_rootx(),
                   self.new_button.winfo_rooty() + self.new_button.winfo_height())

    def _show_add_menu_below(self):
        """Add ▾: the list at the picture's top left (again: it goes) - what's
        picked goes below the rest."""
        if self.add_list_shown() and self._add_at is None:
            self.hide_add_list()
            return
        self._add_at = None
        self._show_add_list(self._px(2), self._px(2))

    def show_add_menu(self, x, y):
        """The Add list at canvas point x, y - what's picked goes there."""
        unit, ox, oy = self._view or self._fit()
        self._add_at = (max(0.0, snap((x - ox) / unit)), max(0.0, snap((y - oy) / unit)))
        self._show_add_list(x, y)

    def _show_add_list(self, x, y):
        self.add_list.update_idletasks()
        width, height = self._px(CANVAS_W), self._px(CANVAS_H)
        x = max(2, min(x, width - self.add_list.winfo_reqwidth() - 2))
        y = max(2, min(y, height - self.add_list.winfo_reqheight() - 2))
        self._add_list_at = (x, y)
        self.canvas.delete("addlist")
        self.canvas.create_window(x, y, window=self.add_list, anchor="nw", tags="addlist")
        self.canvas.focus_set()

    def add_list_shown(self):
        return self._add_list_at is not None

    def hide_add_list(self):
        self._add_list_at = None
        self.canvas.delete("addlist")

    def _add_from_list(self, kind):
        at = self._add_at
        self.hide_add_list()
        self.add_element(kind, at)

    def toggle_details(self, open_=None):
        """Element Settings, under the picture: closed until opened."""
        self.details_open = not self.details_open if open_ is None else bool(open_)
        if self.details_open:
            self.props.pack(anchor="w", fill="x", pady=(self._px(4), 0), before=self.status_label)
        else:
            self.props.pack_forget()
        self.details_button.config(text=("▾ " if self.details_open else "▸ ") + "Element Settings")

    # --- Test It ------------------------------------------------------------

    def _position_values(self):
        return list(POSITION_LABELS.values()) + [CUSTOM_LABEL]

    def _screen(self):
        return self.winfo_screenwidth(), self.winfo_screenheight()

    def _show_spot(self):
        """X and Y beside Corner while it's Custom, saying where."""
        if self.position_var.get() == CUSTOM_LABEL and self.spot:
            width, height = self._screen()
            self.spot_x_var.set(str(round(self.spot[0] * width)))
            self.spot_y_var.set(str(round(self.spot[1] * height)))
            if not self.spot_box.winfo_manager():
                self.spot_box.pack(side="left", after=self.position_combo)
        elif self.spot_box.winfo_manager():
            self.spot_box.pack_forget()

    def _corner_spot(self, corner):
        """Where the overlay's centre is in that corner, in fractions of the screen."""
        width, height = self._screen()
        box_layout = key_overlay.layout(self._themed())
        settings = dict(self.settings, x=None, y=None, scale=self._scale(), position=corner)
        unit, left, top = key_overlay.placement(settings, box_layout, width, height)
        w, h = key_overlay.overlay_size(box_layout, unit)
        return round((left + w / 2) / width, 4), round((top + h / 2) / height, 4)

    def _scale(self):
        try:
            return min(4.0, max(0.25, int(self.scale_var.get()) / 100))
        except ValueError:
            return self.settings["scale"]

    def _on_position(self):
        """A corner picked: the spot is forgotten. Custom: from where it is now, to type or drag."""
        corner = next((k for k, v in POSITION_LABELS.items() if v == self.position_var.get()), None)
        if corner:
            self._corner = corner
            self.spot = None
        elif not self.spot:
            self.spot = self._corner_spot(self._corner)
        self._show_spot()
        self._test_refresh()

    def _on_spot_typed(self):
        """X or Y typed: the overlay's centre there (kept on the screen)."""
        if self.position_var.get() != CUSTOM_LABEL:
            return
        width, height = self._screen()
        try:
            x, y = float(self.spot_x_var.get()), float(self.spot_y_var.get())
        except ValueError:
            self._show_spot()
            return
        spot = (round(min(1.0, max(0.0, x / width)), 4), round(min(1.0, max(0.0, y / height)), 4))
        if spot != self.spot:
            self.spot = spot
            self._test_refresh()
        self._show_spot()

    def set_spot(self, x, y):
        """Test It's overlay was dragged: its centre at x, y (fractions of the screen - the video)."""
        self.spot = (round(min(1.0, max(0.0, x)), 4), round(min(1.0, max(0.0, y)), 4))
        self.position_var.set(CUSTOM_LABEL)  # Test It follows (the trace)
        self._show_spot()
        self.set_status("Moved: the overlay goes there on clips - pick a corner to put it back in one.")

    def toggle_test(self):
        if self.tester.running:
            self.stop_test()
            self.set_status(None)
            return
        self.tester.start(self._themed(), self.capture_settings())
        self.test_button.config(text="Stop Test")
        self.set_status(self.tester.unavailable() or "Testing: press the allowed keys - the overlay on your screen "
                        "lights up. Nothing is recorded. Drag it to put it anywhere; click it or Stop Test to end.")

    def _test_stopped(self):
        self.test_button.config(text="Test It")
        self.set_status(None)

    def _test_refresh(self):
        if self.tester.running:
            self.tester.refresh(self._themed(), self.capture_settings())

    def stop_test(self):
        self.tester.stop(quiet=True)
        self.test_button.config(text="Test It")

    def _add_user_overlay(self, overlay, name):
        overlay = input_overlays.normalize_overlay(dict(overlay, name=name))
        taken = {e["id"] for e in self.entries} | self.deleted
        overlay_id = input_overlays.unique_user_id(name, self.user_dir, taken)
        self.deleted.discard(overlay_id)
        self.overlays[overlay_id] = overlay
        self.changed.add(overlay_id)
        self.entries.append({"id": overlay_id, "name": overlay["name"], "preset": False})
        self.entries = [e for e in self.entries if e["preset"]] + sorted(
            (e for e in self.entries if not e["preset"]), key=lambda e: e["name"].lower())
        return overlay_id

    def new_overlay(self, how, name=None):
        """how: "blank", "keys" (a keyboard of the allowed keys - the keys
        the Input Overlay section has) or "copy"."""
        if name is None:
            suggestion = {"blank": "My overlay", "keys": "My keys", "copy": f"{self.current['name']} copy"}[how]
            name = self.dialogs.ask_string("New Overlay", "A name for the new overlay:", suggestion)
            if not name or not name.strip():
                return None
        name = name.strip()[:input_overlays.MAX_NAME]
        self._remember()
        if how == "blank":
            overlay = input_overlays.normalize_overlay({"name": name, "elements": []})
        elif how == "keys":
            keys = self.allowed_keys() or input_capture.QUICK_SELECTIONS["wasd"][1]
            overlay = input_overlays.keyboard_overlay(keys, name)
        else:
            overlay = copy.deepcopy(self.current)
        overlay_id = self._add_user_overlay(overlay, name)
        self.show_overlay(overlay_id)
        return overlay_id

    def allowed_keys(self):
        """The allowed keys, from the Input Overlay section (settings_dialog wires it)."""
        return getattr(self, "keys_source", lambda: [])()

    def rename_overlay(self, name=None):
        if self.is_preset():
            return
        if name is None:
            name = self.dialogs.ask_string("Rename Overlay", "The overlay's new name:", self.current["name"])
            if not name or not name.strip():
                return
        self._remember()
        self.current["name"] = name.strip()[:input_overlays.MAX_NAME]
        for entry in self.entries:
            if entry["id"] == self.current_id:
                entry["name"] = self.current["name"]
        self.changed.add(self.current_id)
        self.show_overlay(self.current_id)

    def delete_overlay(self, ask=True):
        if self.is_preset():
            return
        if ask and not self.dialogs.confirm("Delete Overlay", f"Delete the overlay \"{self.current['name']}\"? "
                                                             "Clips' edits that chose it get Settings' overlay."):
            return
        self._remember()
        gone = self.current_id
        self.entries = [e for e in self.entries if e["id"] != gone]
        self.overlays.pop(gone, None)
        self.changed.discard(gone)
        self.deleted.add(gone)
        self.show_overlay(input_overlays.DEFAULT_ID)

    def import_overlay(self, path=None):
        if path is None:
            path = self.dialogs.open_file("Import Input Overlay",
                                          [("Input overlays", "*.json"), ("All files", "*")])
            if not path:
                return None
        try:
            overlay = input_overlays.embedded(input_overlays.read_file(path))
        except input_overlays.OverlayError as exc:
            self.dialogs.error("Import Input Overlay", str(exc))
            return None
        self._remember()
        overlay_id = self._add_user_overlay(overlay, overlay["name"])
        self.show_overlay(overlay_id)
        return overlay_id

    def export_overlay(self, path=None):
        if path is None:
            path = self.dialogs.save_file("Export Input Overlay", f"{input_overlays.file_stem(self.current['name'])}.json")
            if not path:
                return
        try:
            input_overlays.export_overlay(self.current, path)
        except OSError as exc:
            self.dialogs.error("Export Input Overlay", f"Couldn't write {os.path.basename(path)}: {exc}")
            return
        self.set_status(f"Exported to {path}")

    def _editable(self, undo_key=None):
        """The overlay to change: a preset's change goes to the user's own copy.
        What it was is kept for Undo first (undo_key: see _remember)."""
        self._remember(undo_key)
        if not self.is_preset():
            self.changed.add(self.current_id)
            return self.current
        preset = self.current
        selected, selection = self.selected, list(self.selection)
        overlay_id = self._add_user_overlay(copy.deepcopy(preset), f"{preset['name']} (edited)")
        self.show_overlay(overlay_id)
        self.selected, self.selection = selected, selection
        self.set_status(f"Your changes are in \"{self.current['name']}\".")
        return self.current

    # --- undo and redo ----------------------------------------------------

    def _snapshot(self):
        return {"overlays": copy.deepcopy({k: v for k, v in self.overlays.items() if not self.is_preset(k)}),
                "entries": copy.deepcopy(self.entries), "changed": set(self.changed), "deleted": set(self.deleted),
                "current_id": self.current_id, "selected": self.selected, "selection": list(self.selection)}

    def _remember(self, key=None):
        """Keeps how things are for Undo, before a change. A run of changes
        with the same key (typing a label, nudging) is one step."""
        if self._quiet:
            return
        if key is not None and key == self._undo_key and self._undo:
            return
        self._undo.append(self._snapshot())
        del self._undo[:-MAX_UNDO]
        self._redo.clear()
        self._undo_key = key
        self._undo_buttons()

    def _restore(self, state):
        self.overlays = state["overlays"]
        self.entries = state["entries"]
        self.changed, self.deleted = state["changed"], state["deleted"]
        current = state["current_id"]
        if not any(e["id"] == current for e in self.entries):
            current = input_overlays.DEFAULT_ID
        self.show_overlay(current)
        ids = {e["id"] for e in self.current["elements"]}
        self.selection = [i for i in state["selection"] if i in ids]
        self.selected = state["selected"] if state["selected"] in ids else None
        self.redraw()
        self._show_props()

    def undo(self):
        if not self._undo or self._drag:
            return False
        self._redo.append(self._snapshot())
        self._undo_key = None
        self._restore(self._undo.pop())
        self._undo_buttons()
        return True

    def redo(self):
        if not self._redo or self._drag:
            return False
        self._undo.append(self._snapshot())
        self._undo_key = None
        self._restore(self._redo.pop())
        self._undo_buttons()
        return True

    def _undo_buttons(self):
        self.undo_button.config(state="normal" if self._undo else "disabled")
        self.redo_button.config(state="normal" if self._redo else "disabled")

    # --- elements ---------------------------------------------------------

    def element(self, element_id=None):
        element_id = element_id or self.selected
        return next((e for e in self.current["elements"] if e["id"] == element_id), None)

    def select(self, element_id):
        self.selected = element_id if self.element(element_id) else None
        self.selection = [self.selected] if self.selected else []
        self._undo_key = None
        self.redraw()
        self._show_props()

    def select_many(self, element_ids, primary=None):
        """Chooses these elements (primary: the one Element Settings show, else the last)."""
        ids = {e["id"] for e in self.current["elements"]}
        self.selection = [i for i in dict.fromkeys(element_ids) if i in ids]
        self.selected = primary if primary in self.selection else (self.selection[-1] if self.selection else None)
        self._undo_key = None
        self.redraw()
        self._show_props()

    def select_all(self):
        self.select_many([e["id"] for e in self.current["elements"]], self.selected)

    def toggle_selected(self, element_id):
        """Shift/Ctrl+click: adds the element to the chosen, or takes it away."""
        if element_id in self.selection:
            rest = [i for i in self.selection if i != element_id]
            self.select_many(rest, self.selected if self.selected != element_id else None)
        else:
            self.select_many(self.selection + [element_id], element_id)

    def chosen(self):
        """The chosen elements, in the overlay's order."""
        return [e for e in self.current["elements"] if e["id"] in self.selection]

    def add_element(self, kind, at=None):
        """A new element - at (x, y) units, else below the rest."""
        overlay = self._editable()
        if at is None:
            _left, _top, _width, height = input_overlays.bounds(overlay)
            at = (0.0, snap(height + 0.12) if overlay["elements"] else 0.0)
        element = input_overlays.new_element(kind, overlay, *at)
        overlay["elements"].append(element)
        self._view = None
        self.select(element["id"])
        return element

    def duplicate_element(self):
        """Copies of the chosen elements, a little down and right - chosen then.
        Returns the copy of the one Element Settings showed."""
        if not self.element():
            return None
        overlay = self._editable()
        taken = {e["id"] for e in overlay["elements"]}
        copies, primary = [], None
        for source in self.chosen():
            element = copy.deepcopy(source)
            base, n = source["id"], 2
            while f"{base}-{n}" in taken:
                n += 1
            element.update(id=f"{base}-{n}", x=snap(source["x"] + 0.25), y=snap(source["y"] + 0.25))
            taken.add(element["id"])
            copies.append(element)
            if source["id"] == self.selected:
                primary = element
        overlay["elements"].extend(copies)
        self._view = None
        self.select_many([e["id"] for e in copies], primary["id"] if primary else None)
        return primary

    def delete_element(self):
        """Removes the chosen elements."""
        if not self.element():
            return
        overlay = self._editable()
        gone = set(self.selection)
        overlay["elements"] = [e for e in overlay["elements"] if e["id"] not in gone]
        self._view = None
        self.select(None)

    def nudge(self, dx, dy):
        """Moves the chosen elements - none of them past the top or left."""
        if not self.element():
            return
        self._editable(("nudge", tuple(self.selection)))
        chosen = self.chosen()
        dx = max(dx, -min(e["x"] for e in chosen))
        dy = max(dy, -min(e["y"] for e in chosen))
        for element in chosen:
            element["x"] = max(0.0, round(element["x"] + dx, 3))
            element["y"] = max(0.0, round(element["y"] + dy, 3))
        self._view = None
        self.redraw()
        self._show_props()

    def set_property(self, key, value):
        element = self.element()
        if not element or element.get(key) == value:
            return
        element = self._editable(("property", element["id"], key)) and self.element()
        element[key] = value
        if key == "kind":
            if value in ("label", "panel"):
                element["inputs"] = []
            if value == "stick" and element["shape"] == "rounded":
                element["shape"] = "circle"
        self._view = None
        self.redraw()
        if key != "label":
            self._show_props()

    def set_inputs(self, names):
        inputs = []
        for name in names:
            if input_overlays.valid_input(name) and name not in inputs:
                inputs.append(name)
        self.set_property("inputs", inputs[:input_overlays.MAX_INPUTS])

    def parse_inputs(self, text):
        """"W, Space, pad:A" -> (inputs, the words that aren't one)."""
        inputs, bad = [], []
        for word in (w.strip() for w in text.replace(";", ",").split(",")):
            if not word:
                continue
            (inputs if input_overlays.valid_input(word) else bad).append(word)
        return inputs, bad

    def _on_inputs_typed(self):
        if not self.element():
            return
        inputs, bad = self.parse_inputs(self.prop_vars["inputs"].get())
        if bad:
            self.set_status(f"Not an input: {', '.join(bad)} - a key (W, Space, Mouse1...) or pad:A, pad:RT, "
                            "pad:LX-...", error=True)
            return
        self.set_inputs(inputs)
        self.set_status(None)

    def _on_add_input(self):
        name = self._input_choices.get(self.prop_vars["add_input"].get())
        self.prop_vars["add_input"].set("")
        element = self.element()
        if name and element and element["kind"] not in ("label", "panel"):
            self.set_inputs(element["inputs"] + [name])

    def _set_from_combo(self, key, labels):
        value = next((k for k, v in labels.items() if v == self.prop_vars[key].get()), None)
        if value:
            self.set_property(key, value)

    def _on_stick(self):
        axes = next((list(k) for k, v in STICK_LABELS.items() if v == self.prop_vars["stick"].get()), None)
        if axes:
            self.set_property("axes", axes)

    def _on_number(self, key):
        element = self.element()
        if not element:
            return
        try:
            value = float(self.prop_vars[key].get())
        except ValueError:
            self._show_props()
            return
        low = input_overlays.MIN_SIZE if key in ("w", "h") else 0.0
        self.set_property(key, round(min(input_overlays.MAX_UNITS, max(low, value)), 3))

    def _on_font_size(self):
        element = self.element()
        if not element:
            return
        text = self.prop_vars["font_size"].get().strip()
        try:
            percent = float(text) if text else 0
        except ValueError:
            self._show_props()
            return
        self.set_property("font_size", round(min(4.0, max(0.1, percent / 100)), 3) if percent > 0 else None)

    def _on_backing(self):
        try:
            value = round(min(100, max(0, float(self.backing_var.get()))) / 100, 3)
        except ValueError:
            return
        if value != self.current["style"]["background_opacity"]:
            self._editable(("backing",))["style"]["background_opacity"] = value
            self.redraw()

    # --- images and colours -----------------------------------------------

    def choose_image(self, key, path=None):
        if not self.element():
            return
        if path is None:
            path = self.dialogs.open_file("Choose an Image", [("Images", "*.png *.jpg *.jpeg *.gif *.webp"),
                                                              ("All files", "*")])
            if not path:
                return
        name = os.path.basename(path)
        if os.path.splitext(name)[1].lower() not in input_overlays.IMAGE_TYPES:
            self.dialogs.error("Choose an Image", "Pick a PNG, JPEG, GIF or WebP picture.")
            return
        try:
            if os.path.getsize(path) > input_overlays.MAX_IMAGE_BYTES:
                self.dialogs.error("Choose an Image", f"{name} is too big - "
                                   f"{input_overlays.MAX_IMAGE_BYTES // (1024 * 1024)} MB at most.")
                return
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as exc:
            self.dialogs.error("Choose an Image", f"Couldn't read {name}: {exc.strerror or exc}")
            return
        overlay = self._editable()
        self._quiet += 1  # one step for Undo, with set_image's
        try:
            self._put_image(overlay, key, name, raw)
        finally:
            self._quiet -= 1

    def _put_image(self, overlay, key, name, raw):
        safe = input_overlays.safe_image_name(name.replace(" ", "-")) or f"image{os.path.splitext(name)[1].lower()}"
        url = input_overlays.data_url(raw, safe)
        stem, ext = os.path.splitext(safe)
        n = 2
        while safe in overlay["images"] and overlay["images"][safe] != url:
            safe, n = f"{stem}-{n}{ext}", n + 1
        overlay["images"][safe] = url
        self.set_image(key, safe)

    def set_image(self, key, name):
        if not self.element():
            return
        self.set_property(key, name)

    def pick_element_color(self, key, label):
        element = self.element()
        if not element:
            return
        color = self.dialogs.color(element["colors"].get(key) or self._themed()["style"][key],
                                   f"{label} - {element['id']}")
        if color:
            colors = dict(element["colors"], **{key: color.lower()})
            self.set_property("colors", colors)

    def clear_element_colors(self):
        if self.element() and self.element()["colors"]:
            self.set_property("colors", {})

    # --- the picture ------------------------------------------------------

    def _fit(self):
        """(unit, origin x, origin y): the whole overlay - from 0, 0 - fits."""
        width, height = self._px(CANVAS_W), self._px(CANVAS_H)
        style = self.current["style"]
        elements = self.current["elements"]
        right = max([e["x"] + e["w"] for e in elements] + [4.0])
        bottom = max([e["y"] + e["h"] for e in elements] + [2.0])
        margin = self._px(14)
        unit = min((width - 2 * margin) / (right + 2 * style["padding"] + 0.5),
                   (height - 2 * margin) / (bottom + 2 * style["padding"] + 0.5), self._px(MAX_UNIT))
        unit = max(4, int(unit))
        return unit, margin + round(unit * style["padding"]), margin + round(unit * style["padding"])

    def redraw(self):
        if self._drag is None or self._view is None:
            self._view = self._fit()
        unit, ox, oy = self._view
        canvas = self.canvas
        canvas.delete("all")
        width, height = self._px(CANVAS_W), self._px(CANVAS_H)
        for n in range(int((width - ox) / unit) + 2):
            canvas.create_line(ox + n * unit, 0, ox + n * unit, height, fill=GRID)
        for n in range(int((height - oy) / unit) + 2):
            canvas.create_line(0, oy + n * unit, width, oy + n * unit, fill=GRID)
        self._photo = None
        try:
            picture = self.render(unit)
        except ImportError:  # no Pillow: outlines only
            picture = None
        if picture is not None:
            from PIL import ImageTk

            image, left, top = picture
            self._photo = ImageTk.PhotoImage(image, master=canvas)
            canvas.create_image(ox + left, oy + top, image=self._photo, anchor="nw")
        chosen = set(self.selection)
        if chosen and not self.element_tools.winfo_manager():
            self.element_tools.pack(side="left", padx=(self._px(10), 0))
        elif not chosen and self.element_tools.winfo_manager():
            self.element_tools.pack_forget()
        for element in self.current["elements"]:
            x0, y0 = ox + element["x"] * unit, oy + element["y"] * unit
            x1, y1 = x0 + element["w"] * unit, y0 + element["h"] * unit
            if element["id"] in chosen:
                primary = element["id"] == self.selected
                canvas.create_rectangle(x0 - 1, y0 - 1, x1 + 1, y1 + 1, outline=SELECTED, width=2 if primary else 1,
                                        dash=(4, 2))
                if primary and len(chosen) == 1:
                    h = self._px(HANDLE)
                    canvas.create_rectangle(x1 - h / 2, y1 - h / 2, x1 + h / 2, y1 + h / 2, fill=SELECTED, outline="")
            elif picture is None:
                canvas.create_rectangle(x0, y0, x1, y1, outline="#888888")
        group = self._group_box()
        if group:
            # Several chosen: a box round them all, its corner square sizes them together.
            x0, y0, x1, y1 = (ox + group[0] * unit, oy + group[1] * unit, ox + group[2] * unit,
                              oy + group[3] * unit)
            canvas.create_rectangle(x0 - 3, y0 - 3, x1 + 3, y1 + 3, outline=SELECTED, dash=(6, 3))
            h = self._px(HANDLE)
            canvas.create_rectangle(x1 + 3 - h / 2, y1 + 3 - h / 2, x1 + 3 + h / 2, y1 + 3 + h / 2, fill=SELECTED,
                                    outline="")
        if self._add_list_at:
            canvas.create_window(*self._add_list_at, window=self.add_list, anchor="nw", tags="addlist")
        if self._drag and self._drag.get("box"):
            canvas.create_rectangle(*self._drag["box"], outline=SELECTED, dash=(2, 2), tags="marquee")
        if not self.current["elements"]:
            canvas.create_text(width / 2, height / 2, fill="#bbbbbb",
                               text="Empty - click here, or Add, to put a button, bar, stick or label in.")

    def render(self, unit):
        """(picture, left, top): the overlay as exports draw it, at this unit,
        and where its top left element's corner is from the origin."""
        overlay = self._themed()
        if not overlay["elements"]:
            return None
        box_layout = key_overlay.layout(overlay)
        left, top, _w, _h = input_overlays.bounds(overlay)
        settings = {"opacity": self._opacity()}
        picture = key_overlay.draw(box_layout, IDLE, settings, unit, key_overlay.Images(overlay))
        pad = round(unit * overlay["style"]["padding"])
        return picture, round(left * unit) - pad, round(top * unit) - pad

    def _themed(self):
        return input_overlays.themed(self.current, self.colors())

    def _opacity(self):
        try:
            return min(1.0, max(0.1, int(self.opacity_var.get()) / 100))
        except ValueError:
            return self.settings["opacity"]

    def _at(self, x, y):
        """(element id, on its resize square) at canvas point x, y - the top one."""
        unit, ox, oy = self._view or self._fit()
        h = self._px(HANDLE)
        group = self._group_box()
        if group:
            gx, gy = ox + group[2] * unit + 3, oy + group[3] * unit + 3
            if abs(x - gx) <= h and abs(y - gy) <= h:
                return self.selected, "group"
        selected = self.element() if len(self.selection) <= 1 else None
        if selected:
            x1, y1 = ox + (selected["x"] + selected["w"]) * unit, oy + (selected["y"] + selected["h"]) * unit
            if abs(x - x1) <= h and abs(y - y1) <= h:
                return selected["id"], True
        for element in reversed(self.current["elements"]):
            x0, y0 = ox + element["x"] * unit, oy + element["y"] * unit
            if x0 <= x <= x0 + element["w"] * unit and y0 <= y <= y0 + element["h"] * unit:
                return element["id"], False
        return None, False

    def _in_box(self, box):
        """The elements a canvas box (x0, y0, x1, y1) touches."""
        unit, ox, oy = self._view or self._fit()
        left, top, right, bottom = min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])
        return [e["id"] for e in self.current["elements"]
                if ox + e["x"] * unit <= right and left <= ox + (e["x"] + e["w"]) * unit
                and oy + e["y"] * unit <= bottom and top <= oy + (e["y"] + e["h"]) * unit]

    def _press(self, event):
        self.canvas.focus_set()
        if self.add_list_shown():  # a click away from the list closes it - and is only that
            self.hide_add_list()
            return
        found, resize = self._at(event.x, event.y)
        adding = bool(event.state & (SHIFT | CONTROL))
        if found is None:
            # An empty spot: drag a box to choose what it touches; a click offers Add.
            self._drag = {"x": event.x, "y": event.y, "box": None, "moved": False,
                          "keep": list(self.selection) if adding else []}
            return
        if adding:
            self.toggle_selected(found)
            return
        if found not in self.selection:
            self.select(found)
        elif found != self.selected:
            self.selected = found
            self.redraw()
            self._show_props()
        self._drag = {"x": event.x, "y": event.y, "resize": resize, "moved": False,
                      "start": {e["id"]: (e["x"], e["y"], e["w"], e["h"]) for e in self.chosen()},
                      "corners": {e["id"]: e.get("corners") for e in self.chosen()}}

    def _right_press(self, event):
        """A right-click: chooses what's there - or on an empty spot, offers what to add."""
        self.canvas.focus_set()
        self.hide_add_list()
        found, _resize = self._at(event.x, event.y)
        if found:
            if found not in self.selection:
                self.select(found)
        else:
            self.select(None)
            self.show_add_menu(event.x, event.y)

    def _motion(self, event):
        drag = self._drag
        if not drag:
            return
        if not drag["moved"]:
            if abs(event.x - drag["x"]) < 3 and abs(event.y - drag["y"]) < 3:
                return
            drag["moved"] = True
            if "start" in drag:
                self._editable()
        if "box" in drag:
            drag["box"] = (drag["x"], drag["y"], event.x, event.y)
            self.selection = list(dict.fromkeys(drag["keep"] + self._in_box(drag["box"])))
            self.selected = self.selection[-1] if self.selection else None
            self.redraw()
            return
        if not self.element():
            return
        unit = self._view[0]
        dx, dy = (event.x - drag["x"]) / unit, (event.y - drag["y"]) / unit
        free = bool(event.state & ALT)  # no snapping
        if drag["resize"] == "group":
            starts = drag["start"].values()
            left, top = min(v[0] for v in starts), min(v[1] for v in starts)
            width = max(v[0] + v[2] for v in starts) - left
            height = max(v[1] + v[3] for v in starts) - top
            # How far along the box's own diagonal the corner was pulled.
            factor = ((width + dx) * width + (height + dy) * height) / max(1e-6, width * width + height * height)
            self._scale_from(drag["start"], drag["corners"], factor if free else round(factor / SNAP) * SNAP)
        elif drag["resize"]:
            x, y, w, h = drag["start"][self.selected]
            element = self.element()
            element["w"] = max(input_overlays.MIN_SIZE, snap(w + dx, free))
            element["h"] = max(input_overlays.MIN_SIZE, snap(h + dy, free))
        else:
            # The one held snaps; the rest move as far, none past the top or left.
            x, y, _w, _h = drag["start"][self.selected]
            move_x, move_y = snap(x + dx, free) - x, snap(y + dy, free) - y
            move_x = max(move_x, -min(start[0] for start in drag["start"].values()))
            move_y = max(move_y, -min(start[1] for start in drag["start"].values()))
            for element in self.chosen():
                start = drag["start"].get(element["id"])
                if start:
                    element["x"] = max(0.0, round(start[0] + move_x, 3))
                    element["y"] = max(0.0, round(start[1] + move_y, 3))
        self.redraw()

    def _release(self, event):
        drag, self._drag = self._drag, None
        if not drag:
            return
        if "box" in drag:
            if drag["moved"]:
                self.select_many(self.selection, self.selected)
            elif not drag["keep"]:
                self.select(None)
                self.show_add_menu(event.x, event.y)
            else:
                self.redraw()
            return
        if drag["moved"]:
            self._view = None
            self.redraw()
            self._show_props()

    def _group_box(self):
        """(left, top, right, bottom) of the chosen, in units - while there are several."""
        chosen = self.chosen()
        if len(chosen) < 2:
            return None
        return (min(e["x"] for e in chosen), min(e["y"] for e in chosen),
                max(e["x"] + e["w"] for e in chosen), max(e["y"] + e["h"] for e in chosen))

    def _scale_from(self, start, corners, factor):
        """The chosen as they were at start ({id: (x, y, w, h)}, their corners),
        sized by factor together - from their top left, the gaps too; none
        smaller than MIN_SIZE or past MAX_UNITS."""
        boxes = [start[e["id"]] for e in self.chosen() if e["id"] in start]
        if not boxes:
            return
        left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
        right, bottom = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
        smallest = min(min(b[2], b[3]) for b in boxes)
        low = input_overlays.MIN_SIZE / smallest if smallest > 0 else 1.0
        high = min((input_overlays.MAX_UNITS - left) / max(1e-6, right - left),
                   (input_overlays.MAX_UNITS - top) / max(1e-6, bottom - top))
        factor = min(max(factor, low), max(low, high))
        for element in self.chosen():
            if element["id"] not in start:
                continue
            x, y, w, h = start[element["id"]]
            element["x"] = round(left + (x - left) * factor, 3)
            element["y"] = round(top + (y - top) * factor, 3)
            element["w"] = max(input_overlays.MIN_SIZE, round(w * factor, 3))
            element["h"] = max(input_overlays.MIN_SIZE, round(h * factor, 3))
            if corners.get(element["id"]):
                element["corners"] = [round(r * factor, 3) for r in corners[element["id"]]]

    def scale_selection(self, factor):
        """Scale - / +: the chosen elements bigger or smaller together."""
        if not self.element():
            return
        self._editable(("scale", tuple(self.selection)))
        chosen = self.chosen()
        self._scale_from({e["id"]: (e["x"], e["y"], e["w"], e["h"]) for e in chosen},
                         {e["id"]: e.get("corners") for e in chosen}, factor)
        self._view = None
        self.redraw()
        self._show_props()

    def move_to(self, x, y):
        """The chosen element's top left at x, y (units) - as a drag ends."""
        element = self.element()
        if element:
            self._editable()
            element = self.element()
            element["x"], element["y"] = max(0.0, snap(x)), max(0.0, snap(y))
            self._view = None
            self.redraw()
            self._show_props()

    def resize_to(self, w, h):
        element = self.element()
        if element:
            self._editable()
            element = self.element()
            element["w"] = max(input_overlays.MIN_SIZE, snap(w))
            element["h"] = max(input_overlays.MIN_SIZE, snap(h))
            self._view = None
            self.redraw()
            self._show_props()

    # --- the selected element's settings ------------------------------------

    def _show_props(self):
        element = self.element()
        state = "normal" if element else "disabled"
        for widget in self.prop_widgets:
            for child in [widget, *widget.winfo_children()]:
                try:
                    if isinstance(child, ttk.Combobox):
                        child.config(state="readonly" if element else "disabled")
                    elif not isinstance(child, (tk.Label, tk.Frame)):
                        child.config(state=state)
                except tk.TclError:
                    pass
        if not element:
            self.props_title.config(text="Click an element in the picture to change it")
            for var in self.prop_vars.values():
                var.set("")
            for label in self.image_labels.values():
                label.config(text="-")
            return
        others = len(self.selection) - 1
        self.props_title.config(text=f"{KIND_LABELS[element['kind']]} \"{element['id']}\""
                                     + (f" (and {others} more chosen - these settings are its own)" if others > 0 else ""))
        v = self.prop_vars
        v["kind"].set(KIND_LABELS[element["kind"]])
        v["shape"].set(SHAPE_LABELS[element["shape"]])
        if self.focus_get() is not self._label_entry():
            v["label"].set(element["label"])
        v["inputs"].set(", ".join(element["inputs"]))
        for key in ("x", "y", "w", "h"):
            v[key].set(f"{element[key]:.2f}")
        v["direction"].set(DIRECTION_LABELS[element["direction"]])
        v["stick"].set(STICK_LABELS[tuple(element["axes"])])
        v["font_size"].set("" if element["font_size"] is None else str(round(element["font_size"] * 100)))
        self.direction_combo.config(state="readonly" if element["kind"] == "bar" else "disabled")
        self.stick_combo.config(state="readonly" if element["kind"] == "stick" else "disabled")
        for key, label in self.image_labels.items():
            label.config(text=(element[key] or "-")[:10])

    def _label_entry(self):
        return next((w for w in self.prop_widgets if isinstance(w, tk.Entry)
                     and str(w.cget("textvariable")) == str(self.prop_vars["label"])), None)

    # --- state ------------------------------------------------------------

    def set_status(self, text, error=False):
        if text is None:
            overlay = self.current
            keys = input_overlays.overlay_keys(overlay)
            text = (f"{len(overlay['elements'])} element{'s' if len(overlay['elements']) != 1 else ''}"
                    + (f"; keys: {', '.join(keys[:12])}{'...' if len(keys) > 12 else ''}" if keys else "")
                    + ("; uses a controller" if input_overlays.overlay_uses_pad(overlay) else "")
                    + (" - the allowed keys, and the mouse or controller: changing it makes your own copy."
                       if self.is_preset() else "."))
        self.status_label.config(text=text, foreground="#e06060" if error else self._status_color)

    def value(self):
        """{"overlay", "position", "x", "y", "scale", "opacity"} for run_config["input_overlay"].
        Raises ValueError for what can't be saved."""
        for name, var, low, high in (("Size", self.scale_var, 25, 400), ("Opacity", self.opacity_var, 10, 100)):
            try:
                number = int(var.get())
            except ValueError:
                number = None
            if number is None or not low <= number <= high:
                raise ValueError(f"{name} has to be {low}-{high}%.")
        corner = next((k for k, v in POSITION_LABELS.items() if v == self.position_var.get()), None)
        spot = self.spot if corner is None else None
        return {"overlay": self.current_id, "position": corner or self.settings["position"],
                "x": spot[0] if spot else None, "y": spot[1] if spot else None,
                "scale": int(self.scale_var.get()) / 100, "opacity": int(self.opacity_var.get()) / 100}

    def save_files(self):
        """Writes the user's overlays changed here and removes the deleted.
        Raises OSError / OverlayError."""
        for overlay_id in sorted(self.deleted):
            input_overlays.delete_user_overlay(overlay_id, self.user_dir)
        for overlay_id in sorted(self.changed):
            input_overlays.save_user_overlay(overlay_id, self.overlays[overlay_id], self.user_dir)
        self.deleted.clear()
        self.changed.clear()
