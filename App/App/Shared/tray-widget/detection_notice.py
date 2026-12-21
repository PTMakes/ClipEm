"""A problem-check alert: a small always-on-top window in the corner of the
screen, in ClipEm's theme, with what one of the "Check for ... problems"
settings found (stuck or black screen, disk space, audio devices - the tray
starts one per alert, see detection_notices.py). It closes by itself after
--seconds - not while the mouse is over it, and the countdown starts again
from the top each time the mouse leaves it.

Silence Notifications ▾ (at the top, like the clip-saved window's) stops
this check's alerts for a while, or for good - which turns its setting off
(Settings turns it back on). The tray keeps track: this prints
"silence <for>" on stdout ("minutes N" or "forever"). It reads "replace" on
stdin: another alert of the same check came, so this one makes way for it.

--picker <json> adds a device picker under the message (the audio check's,
when a mic or desktop audio stays silent): {"kind": "mic", "current":
{"value", "label"}, "suggested": {"value", "label"} or null, "items":
[{"value", "label"}]}. It shows the current device, the suggested one with
a Switch button, and "Choose a different <kind> ▾", a list of every device
shown in the message's place. Picking one prints "device <value>" on stdout
and closes the window: the tray switches to it. Nothing is switched
without a pick.
"""

import json
import os
import queue
import sys
import threading
import time

USAGE = """
Usage: detection_notice.py --title <check> --message <text> [--seconds N] [--picker <json>]

A problem-check alert. Started by the tray widget.

  -h, --help  Show this help and exit.
"""
if __name__ == "__main__" and {"-h", "--help"} & set(sys.argv[1:]):
    print(USAGE.strip())
    sys.exit(0)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SHARED_DIR = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(1, os.path.join(SHARED_DIR, "Installer"))
sys.path.insert(2, os.path.join(SHARED_DIR, "Scripts"))

DEFAULT_SECONDS = 20
MIN_SECONDS, MAX_SECONDS = 5, 300
POLL_MS = 400
WIDTH = 400  # 96 DPI pixels
DEVICE_LIST_ROWS = 8
# Silence's choices: (label, what the tray is told) - the clip-saved window's,
# without "Until <game> closes" (a problem isn't about one game).
SILENCE_CHOICES = [("For 5 minutes", "minutes 5"), ("For 10 minutes", "minutes 10"),
                   ("For 15 minutes", "minutes 15"), ("For 30 minutes", "minutes 30"),
                   ("For 1 hour", "minutes 60"), ("Forever (Settings turns it back on)", "forever")]


def args_from(argv):
    """{"title", "message", "seconds", "parent_pid", "picker"} from the
    command line. picker: None unless --picker is a usable device picker."""
    found = {"title": "", "message": "", "seconds": DEFAULT_SECONDS, "parent_pid": None, "picker": None}
    for flag in ("--title", "--message", "--seconds", "--parent-pid", "--picker"):
        if flag in argv and argv.index(flag) + 1 < len(argv):
            value = argv[argv.index(flag) + 1]
            if flag in ("--title", "--message"):
                found[flag[2:]] = value
            elif flag == "--picker":
                found["picker"] = picker_from(value)
            elif value.isdigit():
                if flag == "--seconds":
                    found["seconds"] = max(MIN_SECONDS, min(MAX_SECONDS, int(value)))
                else:
                    found["parent_pid"] = int(value)
    return found


def _device(value):
    if isinstance(value, dict) and isinstance(value.get("value"), str) and value["value"]:
        return {"value": value["value"], "label": str(value.get("label") or value["value"])}
    return None


def picker_from(text):
    """The --picker JSON, checked: None if it isn't one."""
    try:
        spec = json.loads(text)
    except ValueError:
        return None
    if not isinstance(spec, dict):
        return None
    items = [d for d in map(_device, spec.get("items") or []) if d is not None]
    current = _device(spec.get("current"))
    suggested = _device(spec.get("suggested"))
    if not items and suggested is None:
        return None
    return {"kind": str(spec.get("kind") or "device"), "current": current, "items": items,
            "suggested": suggested if suggested is not None and (current is None
                                                                 or suggested["value"] != current["value"]) else None}


class AlertWindow:
    def __init__(self, root, px, title, message, seconds=DEFAULT_SECONDS, out=None, log=None, picker=None):
        import tkinter as tk

        import dark_theme

        self.tk = tk
        self.theme = dark_theme
        self.root = root
        self.px = px
        self.seconds = seconds
        self.out = out if out is not None else sys.stdout
        self.log = log or (lambda message: None)
        self.left_ms = seconds * 1000
        self.hovered = False
        self.choosing = False  # the Silence choices or the device list are showing
        self.panel = None  # which of them: "silence" or "devices"
        self.picker = picker
        self.closed = False
        self.commands = queue.Queue()
        self._last_tick = time.monotonic()
        self._build(title, message)

    def _build(self, title, message):
        tk, px, theme = self.tk, self.px, self.theme
        root = self.root
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        outer = tk.Frame(root, bg=theme.PANEL, highlightthickness=1, highlightbackground=theme.LINE,
                         highlightcolor=theme.LINE)
        outer.pack(fill="both", expand=True)
        body = tk.Frame(outer, bg=theme.PANEL, padx=px(14), pady=px(12))
        body.pack(fill="both", expand=True)
        self.body = body
        self.panels = {}  # name -> frame shown in the message's place

        head = tk.Frame(body, bg=theme.PANEL)
        head.pack(fill="x")
        tk.Label(head, text=title or "ClipEm", bg=theme.PANEL, fg=theme.MUTED, font=("", 9)).pack(side="left")
        close = tk.Label(head, text="✕", bg=theme.PANEL, fg=theme.MUTED, cursor="hand2", padx=px(4))
        close.pack(side="right")
        close.bind("<Button-1>", lambda _e: self.close())
        self.silence_button = tk.Label(head, text="Silence Notifications ▾", bg=theme.PANEL, fg=theme.MUTED,
                                       cursor="hand2", font=("", 9), padx=px(6))
        self.silence_button.pack(side="right")
        self.silence_button.bind("<Button-1>", lambda _e: self.toggle_silence())

        # The message, and the device picker's rows: hidden while a list shows.
        self.main = tk.Frame(body, bg=theme.PANEL)
        self.main.pack(fill="x", pady=(px(8), px(8)))
        self.message = tk.Label(self.main, text=message, bg=theme.PANEL, fg=theme.TEXT, anchor="w", justify="left",
                                wraplength=px(WIDTH - 30))
        self.message.pack(fill="x")
        self.devices = None
        if self.picker is not None:
            self._build_picker()

        # Silence's choices: shown in the message's place, so the window never
        # needs a popup menu (no pointer grabs - see clip_notice._open_list).
        self.choices = tk.Frame(body, bg=theme.PANEL)
        tk.Label(self.choices, text="Stop these alerts:", bg=theme.PANEL, fg=theme.MUTED, anchor="w").pack(
            fill="x", pady=(0, px(4)))
        for label, spec in SILENCE_CHOICES:
            choice = tk.Label(self.choices, text=label, bg=theme.PANEL, fg=theme.TEXT, anchor="w", cursor="hand2",
                              padx=px(6), pady=px(2))
            choice.pack(fill="x")
            choice.bind("<Enter>", lambda _e, w=choice: w.config(bg=theme.ACCENT, fg="#ffffff"))
            choice.bind("<Leave>", lambda _e, w=choice: w.config(bg=theme.PANEL, fg=theme.TEXT))
            choice.bind("<Button-1>", lambda _e, s=spec: self.silence(s))
        self.panels["silence"] = self.choices

        self.bar = tk.Canvas(body, height=px(3), bg=theme.PANEL, highlightthickness=0)
        self.bar.pack(fill="x", side="bottom")
        root.bind("<Enter>", lambda _e: self._hover(True), add="+")
        root.bind("<Leave>", lambda _e: self._hover(False), add="+")
        root.bind("<Escape>", lambda _e: self.close(), add="+")

    def _build_picker(self):
        tk, px, theme, picker = self.tk, self.px, self.theme, self.picker
        kind = picker["kind"]
        rows = tk.Frame(self.main, bg=theme.PANEL)
        rows.pack(fill="x", pady=(px(8), 0))
        rows.columnconfigure(1, weight=1)
        current = picker["current"]["label"] if picker["current"] else "Unknown"
        tk.Label(rows, text=f"Current {kind}:", bg=theme.PANEL, fg=theme.MUTED, anchor="w").grid(
            row=0, column=0, sticky="w", padx=(0, px(8)))
        tk.Label(rows, text=current, bg=theme.PANEL, fg=theme.TEXT, anchor="w", justify="left",
                 wraplength=px(WIDTH - 140)).grid(row=0, column=1, columnspan=2, sticky="w")
        suggested = picker["suggested"]
        if suggested is not None:
            tk.Label(rows, text="Suggested:", bg=theme.PANEL, fg=theme.MUTED, anchor="w").grid(
                row=1, column=0, sticky="w", padx=(0, px(8)), pady=(px(4), 0))
            tk.Label(rows, text=suggested["label"], bg=theme.PANEL, fg=theme.TEXT, anchor="w", justify="left",
                     wraplength=px(WIDTH - 210)).grid(row=1, column=1, sticky="w", pady=(px(4), 0))
            self.switch_button = tk.Button(rows, text="Switch", command=lambda: self.pick(suggested["value"]))
            self.switch_button.grid(row=1, column=2, sticky="e", padx=(px(8), 0), pady=(px(4), 0))
        if picker["items"]:
            self.choose_button = tk.Label(self.main, text=f"Choose a different {kind} ▾", bg=theme.PANEL,
                                          fg=theme.ACCENT, cursor="hand2", anchor="w")
            self.choose_button.pack(fill="x", pady=(px(8), 0))
            self.choose_button.bind("<Button-1>", lambda _e: self.toggle_devices())
            self._build_device_list()

    def _build_device_list(self):
        """Every device, in the message's place (no popup - see above)."""
        tk, px, theme, picker = self.tk, self.px, self.theme, self.picker
        items = picker["items"]
        current = picker["current"]["value"] if picker["current"] else None
        frame = self.devices = tk.Frame(self.body, bg=theme.PANEL)
        head = tk.Frame(frame, bg=theme.PANEL)
        head.pack(fill="x", pady=(0, px(4)))
        tk.Label(head, text=f"Switch your {picker['kind']} to:", bg=theme.PANEL, fg=theme.MUTED, anchor="w").pack(
            side="left")
        back = tk.Label(head, text="Back", bg=theme.PANEL, fg=theme.ACCENT, cursor="hand2")
        back.pack(side="right")
        back.bind("<Button-1>", lambda _e: self.toggle_devices())
        box = tk.Frame(frame, bg=theme.LINE)
        box.pack(fill="x")
        rows = min(len(items), DEVICE_LIST_ROWS)
        listbox = self.device_listbox = tk.Listbox(
            box, height=rows, activestyle="none", exportselection=False, borderwidth=0, highlightthickness=0,
            bg=theme.PANEL, fg=theme.TEXT, selectbackground=theme.ACCENT, selectforeground="#ffffff")
        for item in items:
            listbox.insert("end", item["label"] + ("  (current)" if item["value"] == current else ""))
        listbox.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        if len(items) > rows:
            bar = tk.Scrollbar(box, orient="vertical", command=listbox.yview)
            listbox.config(yscrollcommand=bar.set)
            bar.pack(side="right", fill="y")

        def hover(index):
            listbox.selection_clear(0, "end")
            listbox.selection_set(index)

        def picked(index):
            if 0 <= index < len(items) and items[index]["value"] != current:
                self.pick(items[index]["value"])

        listbox.bind("<Motion>", lambda e: hover(listbox.nearest(e.y)))
        listbox.bind("<ButtonRelease-1>", lambda e: picked(listbox.nearest(e.y)))
        self.panels["devices"] = frame

    def area(self):
        if getattr(self, "_area", None) is None:
            import screen_area

            self._area = screen_area.work_area(self.root, self.px)
        return self._area

    def place(self):
        """Bottom right of the primary monitor, above the taskbar - as the
        clip-saved window."""
        root, px = self.root, self.px
        root.update_idletasks()
        width, height = px(WIDTH), root.winfo_reqheight()
        margin = px(16)
        left, top, right, bottom = self.area()
        root.geometry(f"{width}x{height}+{max(left, right - width - margin)}+{max(top, bottom - height - margin)}")

    def show(self):
        self.place()
        self.root.deiconify()
        if sys.platform == "win32":
            from clip_notice import _windows_no_activate

            self.root.after(10, lambda: _windows_no_activate(self.root, True))
        self.root.after(POLL_MS, self._tick)

    def _show_panel(self, panel):
        """panel: "silence", "devices", or None (the message)."""
        if self.panel is not None:
            self.panels[self.panel].pack_forget()
        else:
            self.main.pack_forget()
        self.panel = panel
        self.choosing = panel is not None
        shown = self.panels[panel] if panel is not None else self.main
        shown.pack(fill="x", pady=(self.px(8), self.px(8)), before=self.bar)
        self.silence_button.config(text="Silence Notifications " + ("▴" if panel == "silence" else "▾"))
        if getattr(self, "choose_button", None) is not None:
            self.choose_button.config(text=f"Choose a different {self.picker['kind']} "
                                           + ("▴" if panel == "devices" else "▾"))
        self.place()

    def toggle_silence(self):
        self._show_panel(None if self.panel == "silence" else "silence")

    def toggle_devices(self):
        self._show_panel(None if self.panel == "devices" else "devices")

    def pick(self, value):
        """A device picked: tells the tray, and goes."""
        try:
            self.out.write(f"device {value}\n")
            self.out.flush()
        except (OSError, ValueError) as exc:
            self.log(f"Couldn't tell the tray which device was picked: {exc}")
            return
        self.log(f"Picked device: {value}")
        self.close()

    def silence(self, spec):
        """Tells the tray, and goes."""
        try:
            self.out.write(f"silence {spec}\n")
            self.out.flush()
        except (OSError, ValueError) as exc:
            self.log(f"Couldn't ask the tray to silence these alerts: {exc}")
            return
        self.log(f"Silenced alerts: {spec}")
        self.close()

    def paused(self):
        return self.hovered or self.choosing

    def _hover(self, inside):
        # <Leave> also fires going into a child widget: check where the mouse is.
        if not inside:
            try:
                x, y = self.root.winfo_pointerxy()
                inside = self.root.winfo_containing(x, y) is not None
            except (KeyError, self.tk.TclError):
                inside = False
        if self.hovered and not inside:
            self.left_ms = self.seconds * 1000
            self._last_tick = time.monotonic()
        self.hovered = inside
        self._draw_bar()

    def _draw_bar(self):
        bar = self.bar
        bar.delete("all")
        fraction = max(0.0, self.left_ms / (self.seconds * 1000))
        bar.create_rectangle(0, 0, max(1, bar.winfo_width()) * fraction, self.px(3), fill=self.theme.ACCENT,
                             width=0)

    def _tick(self):
        if self.closed:
            return
        now = time.monotonic()
        elapsed = (now - self._last_tick) * 1000
        self._last_tick = now
        while True:
            try:
                command = self.commands.get_nowait()
            except queue.Empty:
                break
            if command == "replace":
                self.close()
                return
        if not self.paused():
            self.left_ms -= elapsed
            if self.left_ms <= 0:
                self.close()
                return
        self._draw_bar()
        self.root.after(POLL_MS, self._tick)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.root.destroy()
        except self.tk.TclError:
            pass


def read_commands(stream, commands):
    try:
        for line in stream:
            commands.put(line.strip())
    except (OSError, ValueError):
        pass


def main():
    args = args_from(sys.argv[1:])
    if not args["message"]:
        print(USAGE.strip(), file=sys.stderr)
        sys.exit(2)
    import tkinter as tk

    import dark_theme
    from clipem_common import exit_with_parent, setup_logging
    from ui_scale import UiScale, enable_dpi_awareness

    log = setup_logging("detection_notice")
    exit_with_parent(args["parent_pid"])
    enable_dpi_awareness()
    root = tk.Tk(className="ClipEm-Notice")
    root.withdraw()
    dark_theme.apply_theme(root)
    px = UiScale(root).px
    root.title(f"ClipEm: {args['title'] or 'Alert'}")
    window = AlertWindow(root, px, args["title"], args["message"], args["seconds"], log=log.info,
                         picker=args["picker"])
    if sys.stdin is not None and not sys.stdin.isatty():
        threading.Thread(target=read_commands, args=(sys.stdin, window.commands), daemon=True).start()
    window.show()
    root.mainloop()


if __name__ == "__main__":
    main()
