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
"""

import os
import queue
import sys
import threading
import time

USAGE = """
Usage: detection_notice.py --title <check> --message <text> [--seconds N]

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
# Silence's choices: (label, what the tray is told) - the clip-saved window's,
# without "Until <game> closes" (a problem isn't about one game).
SILENCE_CHOICES = [("For 5 minutes", "minutes 5"), ("For 10 minutes", "minutes 10"),
                   ("For 15 minutes", "minutes 15"), ("For 30 minutes", "minutes 30"),
                   ("For 1 hour", "minutes 60"), ("Forever (Settings turns it back on)", "forever")]


def args_from(argv):
    """{"title", "message", "seconds", "parent_pid"} from the command line."""
    found = {"title": "", "message": "", "seconds": DEFAULT_SECONDS, "parent_pid": None}
    for flag in ("--title", "--message", "--seconds", "--parent-pid"):
        if flag in argv and argv.index(flag) + 1 < len(argv):
            value = argv[argv.index(flag) + 1]
            if flag in ("--title", "--message"):
                found[flag[2:]] = value
            elif value.isdigit():
                if flag == "--seconds":
                    found["seconds"] = max(MIN_SECONDS, min(MAX_SECONDS, int(value)))
                else:
                    found["parent_pid"] = int(value)
    return found


class AlertWindow:
    def __init__(self, root, px, title, message, seconds=DEFAULT_SECONDS, out=None, log=None):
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
        self.choosing = False  # the Silence choices are showing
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

        self.message = tk.Label(body, text=message, bg=theme.PANEL, fg=theme.TEXT, anchor="w", justify="left",
                                wraplength=px(WIDTH - 30))
        self.message.pack(fill="x", pady=(px(8), px(8)))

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

        self.bar = tk.Canvas(body, height=px(3), bg=theme.PANEL, highlightthickness=0)
        self.bar.pack(fill="x", side="bottom")
        root.bind("<Enter>", lambda _e: self._hover(True), add="+")
        root.bind("<Leave>", lambda _e: self._hover(False), add="+")
        root.bind("<Escape>", lambda _e: self.close(), add="+")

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

    def toggle_silence(self):
        self.choosing = not self.choosing
        if self.choosing:
            self.message.pack_forget()
            self.choices.pack(fill="x", pady=(self.px(8), self.px(8)), before=self.bar)
            self.silence_button.config(text="Silence Notifications ▴")
        else:
            self.choices.pack_forget()
            self.message.pack(fill="x", pady=(self.px(8), self.px(8)), before=self.bar)
            self.silence_button.config(text="Silence Notifications ▾")
        self.place()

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
    window = AlertWindow(root, px, args["title"], args["message"], args["seconds"], log=log.info)
    if sys.stdin is not None and not sys.stdin.isatty():
        threading.Thread(target=read_commands, args=(sys.stdin, window.commands), daemon=True).start()
    window.show()
    root.mainloop()


if __name__ == "__main__":
    main()
