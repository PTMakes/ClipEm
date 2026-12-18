"""The clip-saved window: a small always-on-top window in the corner of the
screen when a clip is saved (the tray widget starts one per save - see
tray_widget.ClipNotices), in ClipEm's theme. It shows the clip's name (click
to rename it) with ▾ beside it, to put another game in the name (from the
apps the tray saw and earlier clips), and has Copy (the clip onto the
clipboard, ready to paste into Discord), Copy Last N Seconds (its smaller copy, when Settings makes one),
Edit Now and Delete - which asks first, in the window itself, at its bottom
left.

A clip is renamed and cut by whichever finishes it (the tray or ClipEm's OBS
script) after OBS saves it, so until that's done (clip_claim.status) the
buttons wait: Copy once it has its name, the rest once it's finished.

The window closes by itself after Settings' number of seconds from when it
opens (finishing the clip doesn't hold it), counting down at its top left - not while the mouse is over it (the
countdown starts again from the top each time the mouse leaves it), and not at
all once it's been clicked: then it stays until it's closed. Silence Notifications
(at the top) stops these windows for a while: until the clip's game is
closed, for some minutes, or for good - the tray keeps track (clip_notices.py,
told "silence <for>" on stdout). On Linux a Copy can leave the clipboard to Tk (file_clipboard.py),
which only holds it while this runs - then the window goes, but the process
stays until another app takes the clipboard over (or for COPY_HOLD_SECONDS).

At the top, the clip's first frame with a play button over it: clicked, it
plays on a loop (notice_player.py) - muted, and only once clicked, unless
Settings has it otherwise (clip_saved_window_muted/_autoplay).

Talks to the tray over its stdin/stdout: it prints "edit <path>" for Edit
Now (the tray opens it in the editor the user chose), and reads "replace" -
another clip was saved, so this window makes way for its own.
"""

import json
import os
import queue
import sys
import threading
import time

USAGE = """
Usage: clip_notice.py --clip <path OBS saved the clip at> [--apps <json list>] [--seconds N]

The clip-saved window. Started by the tray widget when a clip is saved.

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
import clip_claim  # noqa: E402 - Scripts/clip_claim.py
import clip_naming  # noqa: E402 - Scripts/clip_naming.py
import file_clipboard  # noqa: E402

DEFAULT_SECONDS = 5
MIN_SECONDS, MAX_SECONDS = 3, 120
POLL_MS = 400
# No word from a finisher by then (neither the tray nor the OBS script is
# finishing clips): the clip is what OBS saved.
NO_FINISHER_SECONDS = clip_claim.CLAIM_WAIT_SECONDS + 20
GIVE_UP_SECONDS = 10 * 60  # finishing a clip never takes this long
COPY_HOLD_SECONDS = 10 * 60
DELETED_CLOSE_MS = 1500
WIDTH = 400  # 96 DPI pixels
MAX_APPS = 30
GAME_LIST_ROWS = 8
# Silence's choices: (label, what the tray is told). "Until <game> closes"
# goes first, when the clip has a game.
SILENCE_CHOICES = [("For 5 minutes", "minutes 5"), ("For 10 minutes", "minutes 10"),
                   ("For 15 minutes", "minutes 15"), ("For 30 minutes", "minutes 30"),
                   ("For 1 hour", "minutes 60"), ("Forever (Settings turns it back on)", "forever")]

WAITING, NAMED, READY, GONE = "waiting", "named", "ready", "gone"


def trash_name():
    return "Recycle Bin" if sys.platform == "win32" else "Trash"


def args_from(argv):
    """{"clip", "apps", "seconds", "parent_pid"} from the command line."""
    found = {"clip": None, "apps": [], "seconds": DEFAULT_SECONDS, "parent_pid": None}
    for flag in ("--clip", "--apps", "--seconds", "--parent-pid"):
        if flag in argv and argv.index(flag) + 1 < len(argv):
            value = argv[argv.index(flag) + 1]
            if flag == "--clip":
                found["clip"] = value
            elif flag == "--apps":
                try:
                    apps = json.loads(value)
                except ValueError:
                    apps = []
                found["apps"] = [str(a) for a in apps if isinstance(a, str) and a.strip()] if isinstance(apps, list) else []
            elif value.isdigit():
                if flag == "--seconds":
                    found["seconds"] = max(MIN_SECONDS, min(MAX_SECONDS, int(value)))
                else:
                    found["parent_pid"] = int(value)
    return found


class ClipState:
    """Where the saved clip is and how far it's been finished - no Tk, so it
    can be tested. poll() follows the finisher until it's done."""

    def __init__(self, saved_path, started=None, status=clip_claim.status, isfile=os.path.isfile):
        self.saved_path = saved_path
        self.path = saved_path
        self.stage = WAITING
        self._started = time.monotonic() if started is None else started
        self._status = status
        self._isfile = isfile

    @property
    def name(self):
        return os.path.basename(self.path)

    @property
    def folder(self):
        return os.path.dirname(self.path)

    def poll(self, now=None):
        """Updates path and stage; returns True if either changed."""
        if self.stage in (READY, GONE):
            return False
        now = time.monotonic() if now is None else now
        before = (self.path, self.stage)
        status = self._status(self.saved_path)
        if status:
            self.path = status["clip"]
            self.stage = READY if status["stage"] == clip_claim.DONE else NAMED
            if self.stage == READY and not self._isfile(self.path):
                self.stage = GONE
        elif now - self._started > NO_FINISHER_SECONDS and self._isfile(self.saved_path):
            self.stage = READY  # nothing finishing it: as OBS saved it
        elif now - self._started > GIVE_UP_SECONDS:
            self.stage = GONE
        return (self.path, self.stage) != before

    def renamed(self, new_name):
        self.path = os.path.join(self.folder, new_name)


def preview_settings(load=None):
    """(muted, autoplay): how Settings has the preview start."""
    if load is None:
        from clipem_common import load_run_config as load
    try:
        config = load()
    except Exception:
        config = {}
    if not isinstance(config, dict):
        config = {}
    return bool(config.get("clip_saved_window_muted", True)), bool(config.get("clip_saved_window_autoplay", False))


def small_copy_seconds(load_settings=None):
    """Settings' "Keep the last N seconds" if the smaller copy is made, else
    None - read as the finishers read it (tray_tracks.finish_options)."""
    if load_settings is None:
        import obs_config

        load_settings = obs_config.load_clip_script_settings
    try:
        settings = load_settings()
    except Exception:
        return None
    if not isinstance(settings, dict) or not settings.get("reexport_enabled"):
        return None
    try:
        seconds = int(settings.get("crop_seconds"))
    except (TypeError, ValueError):
        seconds = 0
    return seconds if seconds > 0 else clip_naming_default_crop()


def clip_naming_default_crop():
    import clip_tracks  # Scripts/clip_tracks.py

    return clip_tracks.DEFAULT_CROP_SECONDS


def history_apps(folder, names, naming=None):
    """The games in clip names, newest clip first (names already in that order)."""
    naming = naming or clip_naming.load()
    found = []
    for name in names:
        app = clip_naming.app_of(name, naming)
        if app and app.lower() not in {a.lower() for a in found}:
            found.append(app)
    return found


def game_choices(current, tray_apps, history):
    """The game list: the clip's own first, then what the tray saw, then
    games of earlier clips - each once, at most MAX_APPS."""
    choices, seen = [], set()
    for app in [current, *tray_apps, *history]:
        app = clip_naming.app_name(app) if app else ""
        if app and app.lower() not in seen:
            seen.add(app.lower())
            choices.append(app)
    return choices[:MAX_APPS]


# ---------------------------------------------------------------------------
# The window
# ---------------------------------------------------------------------------


def _windows_no_activate(root, on):
    """WS_EX_NOACTIVATE (the game keeps the keyboard) and WS_EX_TOOLWINDOW (no
    taskbar button) - off while the name or game is being typed."""
    import ctypes

    GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST = -20, 0x08000000, 0x00000080, 0x00000008
    try:
        hwnd = int(root.wm_frame(), 16)
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
        style = style | WS_EX_NOACTIVATE if on else style & ~WS_EX_NOACTIVATE
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        if not on:
            user32.SetForegroundWindow(hwnd)
    except (AttributeError, OSError, ValueError):
        pass


class NoticeWindow:
    def __init__(self, root, px, clip, tray_apps=(), seconds=DEFAULT_SECONDS, out=None, log=None, preview=True):
        import tkinter as tk

        import dark_theme

        self.tk = tk
        self.theme = dark_theme
        self.root = root
        self.px = px
        self.clip = clip
        self.tray_apps = list(tray_apps)
        self.seconds = seconds
        self.out = out if out is not None else sys.stdout
        self.log = log or (lambda message: None)
        self.small_seconds = small_copy_seconds()
        self.left_ms = seconds * 1000
        self.hovered = False  # the mouse is over it: no countdown
        self.pinned = False  # clicked in: no countdown at all, it stays till closed
        self.hidden = False  # closed, but holding the clipboard
        self.game_list = None  # the open list - games, or Silence's (a Frame over the window)
        self._list_button = None  # what opened it
        self._list_pick = None  # (index) -> what picking does
        self.busy = False  # renaming, copying, deleting
        self.confirming = False
        self.editing = False
        self.keep_alive_until = None
        self.closed = False
        self.deleted = False
        self.commands = queue.Queue()
        self._editor = None
        self._last_tick = time.monotonic()
        self.with_preview = preview
        self.preview = None  # notice_player.Preview, once there's something to show
        self.preview_used = False
        self._preview_state = None  # None, "loading", "shown" or "none"
        self._preview_found = queue.Queue()
        self._build()

    # -- building ------------------------------------------------------------

    def _build(self):
        tk, px, theme = self.tk, self.px, self.theme
        root = self.root
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        outer = tk.Frame(root, bg=theme.PANEL, highlightthickness=1, highlightbackground=theme.LINE,
                         highlightcolor=theme.LINE)
        outer.pack(fill="both", expand=True)
        body = self.body = tk.Frame(outer, bg=theme.PANEL, padx=px(14), pady=px(12))
        body.pack(fill="both", expand=True)

        head = tk.Frame(body, bg=theme.PANEL)
        head.pack(fill="x")
        # Seconds until it closes by itself.
        self.countdown = tk.Label(head, text="", bg=theme.PANEL, fg=theme.MUTED, font=("", 9), width=3, anchor="w")
        self.countdown.pack(side="left")
        self.title = tk.Label(head, text="Clip saved", bg=theme.PANEL, fg=theme.MUTED, font=("", 9))
        self.title.pack(side="left")
        close = tk.Label(head, text="✕", bg=theme.PANEL, fg=theme.MUTED, cursor="hand2", padx=px(4))
        close.pack(side="right")
        close.bind("<Button-1>", lambda _e: self.close())
        self.silence_button = tk.Label(head, text="Silence Notifications ▾", bg=theme.PANEL, fg=theme.MUTED, cursor="hand2",
                                       font=("", 9), padx=px(6))
        self.silence_button.pack(side="right")
        self.silence_button.bind("<Button-1>", lambda _e: self.toggle_silence())
        self.head = head

        if self.with_preview:
            import notice_player

            muted, autoplay = preview_settings()
            self.preview = notice_player.Preview(body, px, theme, px(WIDTH - 28), None, on_use=self._used_preview,
                                                 muted=muted, autoplay=autoplay)

        # The name: a label, an entry when clicked - and ▾ beside it, the list
        # of games to put in the name's game part.
        self.name_row = tk.Frame(body, bg=theme.PANEL)
        self.name_row.pack(fill="x", pady=(px(4), 0))
        self.game_button = tk.Button(self.name_row, text="▾", width=2, command=self.toggle_games)
        self.game_button.pack(side="right", padx=(px(4), 0))
        self.name_label = tk.Label(self.name_row, bg=theme.PANEL, fg=theme.TEXT, font=("", 11, "bold"), anchor="w",
                                   cursor="xterm", wraplength=px(WIDTH - 72), justify="left")
        self.name_label.pack(side="left", fill="x", expand=True)
        self.name_label.bind("<Button-1>", lambda _e: self.start_rename())
        self.name_var = tk.StringVar()
        self.name_entry = tk.Entry(self.name_row, textvariable=self.name_var, font=("", 11, "bold"))
        self.name_entry.bind("<Return>", lambda _e: self.finish_rename(True))
        self.name_entry.bind("<Escape>", lambda _e: self.finish_rename(False))
        # Not while the game list has the keyboard: its pick goes into what's typed.
        self.name_entry.bind("<FocusOut>", lambda _e: self.game_list is None and self.finish_rename(True))

        self.message = tk.Label(body, bg=theme.PANEL, fg=theme.MUTED, anchor="w", justify="left",
                                wraplength=px(WIDTH - 30))
        self.message.pack(fill="x", pady=(px(6), 0))

        # The buttons, in three columns - or, after Delete, the question.
        self.actions = tk.Frame(body, bg=theme.PANEL)
        self.actions.pack(fill="x", pady=(px(8), 0))
        for column in range(3):
            self.actions.columnconfigure(column, weight=1, uniform="actions", minsize=0)
        self.actions.grid_propagate(True)
        split = self.small_seconds is not None
        self.copy_button = tk.Button(self.actions, text="Copy", command=lambda: self.copy(False))
        self.copy_button.grid(row=0, column=0, sticky="nsew", padx=(0, px(4)), pady=(0, px(2) if split else 0))
        self.short_button = None
        if split:
            self.short_button = tk.Button(self.actions, text=f"Copy Last {self.small_seconds} Seconds",
                                          wraplength=px(WIDTH // 3 - 16), command=lambda: self.copy(True))
            self.short_button.grid(row=1, column=0, sticky="nsew", padx=(0, px(4)))
        rows = 2 if split else 1
        self.edit_button = tk.Button(self.actions, text="Edit Now", command=self.edit_now)
        self.edit_button.grid(row=0, column=1, rowspan=rows, sticky="nsew", padx=px(4))
        self.delete_button = tk.Button(self.actions, text="Delete", command=self.ask_delete)
        self.delete_button.grid(row=0, column=2, rowspan=rows, sticky="nsew", padx=(px(4), 0))

        self.confirm = tk.Frame(body, bg=theme.PANEL)
        self.confirm_text = tk.Label(self.confirm, bg=theme.PANEL, fg=theme.TEXT, anchor="w", justify="left",
                                     wraplength=px(WIDTH - 30))
        self.confirm_text.pack(side="top", anchor="w")
        buttons = tk.Frame(self.confirm, bg=theme.PANEL)
        buttons.pack(side="top", anchor="w", pady=(px(6), 0))
        self.confirm_delete = tk.Button(buttons, text="Delete", bg=theme.ERROR, fg="#ffffff",
                                        activebackground=theme.ERROR, activeforeground="#ffffff",
                                        command=self.delete)
        self.confirm_delete.pack(side="left")
        tk.Button(buttons, text="Cancel", command=self.cancel_delete).pack(side="left", padx=(px(6), 0))

        # How long until it closes.
        self.bar = tk.Canvas(body, height=px(3), bg=theme.PANEL, highlightthickness=0)
        self.bar.pack(fill="x", pady=(px(10), 0))

        root.bind("<Enter>", lambda _e: self._hover(True), add="+")
        root.bind("<Leave>", lambda e: self._hover(False, e), add="+")
        root.bind("<ButtonPress>", self._on_click, add="+")
        root.bind("<Escape>", lambda _e: self.close_games(), add="+")
        root.bind("<FocusOut>", lambda _e: root.after_idle(self._focus_left), add="+")
        self.refresh()

    def area(self):
        """(left, top, right, bottom) the window stays within: the primary
        monitor less the taskbar (screen_area.py) - asked once."""
        if getattr(self, "_area", None) is None:
            import screen_area

            self._area = screen_area.work_area(self.root, self.px)
        return self._area

    def place(self):
        """Bottom right of the primary monitor, above the taskbar - always
        WIDTH wide, as tall as what it shows now (the question after Delete
        is shorter)."""
        root, px = self.root, self.px
        root.update_idletasks()
        width, height = px(WIDTH), root.winfo_reqheight()
        if (width, height) == getattr(self, "_placed", None):
            return
        self._placed = (width, height)
        margin = px(16)
        left, top, right, bottom = self.area()
        x = max(left, right - width - margin)
        y = max(top, bottom - height - margin)
        root.geometry(f"{width}x{height}+{x}+{y}")

    def preview_room(self):
        """How tall the preview's picture can be with the whole window still
        on the monitor: never past the 16:9 of its width."""
        self.root.update_idletasks()
        _left, top, _right, bottom = self.area()
        controls = self.px(36)  # the play/sound/scrub row under the picture, and the gap above it
        room = (bottom - top) - 2 * self.px(16) - self.root.winfo_reqheight() - controls
        return max(self.px(60), min(self.preview.box_width * 9 // 16, room))

    def show(self):
        self.place()
        self.root.deiconify()
        self._last_tick = time.monotonic()  # the countdown starts now it's up
        if sys.platform == "win32":
            self.root.after(10, lambda: _windows_no_activate(self.root, True))
        self.root.after(POLL_MS, self._tick)
        self._load_preview()

    # -- the preview -------------------------------------------------------------

    def _load_preview(self):
        """Starts finding the preview's ffmpeg and the clip's size - on
        Windows only once it's finished, as reading it would stop its rename."""
        if self.preview is None or self._preview_state is not None or self.closed:
            return
        if self.clip.stage == GONE or not os.path.isfile(self.clip.path):
            return
        if sys.platform == "win32" and self.clip.stage != READY:
            return
        import notice_player

        self._preview_state = "loading"
        path = self.clip.path

        def find():
            ffmpeg = notice_player.find_ffmpeg()
            self._preview_found.put((path, ffmpeg, notice_player.probe(ffmpeg, path) if ffmpeg else {}))

        threading.Thread(target=find, daemon=True).start()

    def _show_preview(self):
        try:
            path, ffmpeg, info = self._preview_found.get_nowait()
        except queue.Empty:
            return
        if not info.get("duration") or self.closed or self.deleted:
            self._preview_state = "none"
            return
        self._preview_state = "shown"
        self.preview.ffmpeg = ffmpeg
        self.preview.max_height = self.preview_room()
        self.preview.pack(fill="x", pady=(self.px(8), 0), before=self.name_row)
        self.preview.load(self.clip.path if os.path.isfile(self.clip.path) else path, info)
        self.place()

    def _used_preview(self):
        self.preview_used = True
        self.pinned = True

    def _let_go_of_clip(self):
        """Stops the preview reading the clip, before it's renamed or deleted
        (Windows can't, while it's open). Returns what play() needs after."""
        if self._preview_state != "shown":
            return None
        was = (self.preview.playing, self.preview.now())
        self.preview.pause()
        return was

    def _carry_on(self, was):
        if was is None or self.closed or self.deleted:
            return
        self.preview.renamed(self.clip.path)
        if was[0]:
            self.preview.play(was[1])

    # -- state -----------------------------------------------------------------

    def stem(self):
        return os.path.splitext(self.clip.name)[0]

    def game(self):
        return clip_naming.app_of(self.clip.name) or ""

    def refresh(self):
        stage = self.clip.stage
        ready = stage == READY and not self.busy
        named = stage in (NAMED, READY) and not self.busy
        self.name_label.config(text=self.stem())
        has_game = bool(clip_naming.load()["app"])  # names have a game part
        if has_game and not self.game_button.winfo_manager():
            self.game_button.pack(side="right", padx=(self.px(4), 0), before=self.name_label)
        elif not has_game and self.game_button.winfo_manager():
            self.game_button.pack_forget()
        self.game_button.config(state="normal" if ready else "disabled")
        self.name_label.config(cursor="xterm" if ready else "arrow")
        self.copy_button.config(state="normal" if named and os.path.isfile(self.clip.path) else "disabled")
        if self.short_button is not None:
            self.short_button.config(state="normal" if ready and os.path.isfile(self.small_path()) else "disabled")
        for button in (self.edit_button, self.delete_button):
            button.config(state="normal" if ready else "disabled")
        if stage == GONE and not self.deleted:
            self.say("The clip isn't there any more.", error=True)
        elif stage != READY and not self.message.cget("text"):
            self.say("Finishing…")
        elif stage == READY and self.message.cget("text") == "Finishing…":
            self.say("")
        if self._preview_state == "shown" and os.path.isfile(self.clip.path):
            self.preview.renamed(self.clip.path)  # the finisher renamed it
        self._draw_bar()
        if self.root.winfo_ismapped():
            self.place()

    def small_path(self):
        return clip_naming.small_path(self.clip.path)

    def say(self, text, error=False):
        self.message.config(text=text, fg=self.theme.ERROR if error else self.theme.MUTED)

    def paused(self):
        """No counting down: a preview playing by itself (Settings' autoplay),
        even with its sound, doesn't hold it open - a click on it does."""
        return (self.pinned or self.hovered or self.busy or self.confirming or self.editing
                or (self.preview is not None and self.preview.fullscreen is not None))

    def _hover(self, inside, event=None):
        # <Leave> also fires going into a child widget: check where the mouse
        # went. The event's own place, not winfo_pointerxy(): under XWayland
        # that keeps the last place the pointer was over an X window, so it
        # would look like it never left.
        if not inside:
            try:
                if event is not None and isinstance(getattr(event, "x_root", None), int):
                    x, y = event.x_root, event.y_root
                    left, top = self.root.winfo_rootx(), self.root.winfo_rooty()
                    inside = left <= x < left + self.root.winfo_width() and top <= y < top + self.root.winfo_height()
                else:
                    x, y = self.root.winfo_pointerxy()
                    inside = self.root.winfo_containing(x, y) is not None
            except (KeyError, self.tk.TclError):
                inside = False
        if self.hovered and not inside:
            self.left_ms = self.seconds * 1000  # left it: the countdown starts again
            self._last_tick = time.monotonic()
        self.hovered = inside
        self._draw_bar()

    def _on_click(self, event):
        self.pinned = True  # clicked in: it stays till it's closed
        self._draw_bar()
        if self.game_list is not None and not self._in_game_list(event.widget):
            self.close_games()
            if self._renaming():
                if event.widget is self.name_entry:
                    self.name_entry.focus_set()
                else:
                    self.finish_rename(True)  # as a click away from the name does

    def _focus_left(self):
        """Another app was clicked: the game list goes."""
        try:
            focused = self.root.focus_get()
        except (KeyError, self.tk.TclError):
            focused = None
        if focused is None:
            self.close_games()

    def _draw_bar(self):
        bar = self.bar
        bar.delete("all")
        width = max(1, bar.winfo_width())
        fraction = max(0.0, self.left_ms / (self.seconds * 1000))
        bar.create_rectangle(0, 0, width * fraction, self.px(3), fill=self.theme.ACCENT, width=0)
        left = max(0, -(-int(self.left_ms) // 1000))
        if self.pinned:
            self.countdown.pack_forget()
        else:
            self.countdown.config(text=f"{left}s")

    def _tick(self):
        if self.closed:
            return
        now = time.monotonic()
        elapsed = (now - self._last_tick) * 1000
        self._last_tick = now
        self._take_commands()
        if self.hidden:  # holding the clipboard
            if not file_clipboard.owns_clipboard(self.root) or now > self.keep_alive_until:
                self._exit()
                return
            self.root.after(1000, self._tick)
            return
        if self.clip.poll():
            self.refresh()
        self._load_preview()
        self._show_preview()
        if not self.paused():
            self.left_ms -= elapsed
            if self.left_ms <= 0:
                self.close()
                return
        self._draw_bar()
        self.root.after(POLL_MS, self._tick)

    def _take_commands(self):
        while True:
            try:
                command = self.commands.get_nowait()
            except queue.Empty:
                return
            if command == "replace" and self.keep_alive_until is None:
                self.close()

    def close(self):
        """Hides the window - and ends, unless the clipboard is Tk's (see the
        module notes)."""
        if self.closed:
            return
        self.close_games()
        if self.keep_alive_until is not None and file_clipboard.owns_clipboard(self.root):
            if self.preview is not None:
                self.preview.close()
            self.root.withdraw()
            self.hidden = True
            return
        self._exit()

    def _exit(self):
        self.closed = True
        if self.preview is not None:
            self.preview.close()
        try:
            self.root.destroy()
        except self.tk.TclError:
            pass

    def _in_background(self, work, done):
        """work() on a thread, then done(result, error) back on Tk's."""
        self.busy = True
        self.refresh()
        result = {}

        def run():
            try:
                result["value"] = work()
            except Exception as exc:  # shown to the user, not raised
                result["error"] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()

        def wait():
            if thread.is_alive():
                self.root.after(50, wait)
                return
            self.busy = False
            done(result.get("value"), result.get("error"))
            if not self.closed:
                self.refresh()

        self.root.after(50, wait)

    def editor(self):
        if self._editor is None:
            import clip_browser

            self._editor = clip_browser.Editor()
        return self._editor

    # -- typing ------------------------------------------------------------------

    def _allow_typing(self, on):
        self.editing = on
        if sys.platform == "win32":
            _windows_no_activate(self.root, not on)
        if on:
            self.root.focus_force()

    def start_rename(self):
        if self.clip.stage != READY or self.busy or self.editing:
            return
        self._allow_typing(True)
        self.name_label.pack_forget()
        self.name_var.set(self.stem())
        self.name_entry.pack(side="left", fill="x", expand=True)
        self.name_entry.focus_set()
        self.name_entry.select_range(0, "end")
        self.name_entry.icursor("end")

    def finish_rename(self, save):
        if not self.name_entry.winfo_ismapped():
            return
        typed = self.name_var.get().strip()
        self.name_entry.pack_forget()
        self.name_label.pack(side="left", fill="x", expand=True)
        self._allow_typing(False)
        if save and typed and typed != self.stem():
            self.rename_to(typed)

    def rename_to(self, stem):
        import clip_browser

        clip = self.clip

        was = self._let_go_of_clip()

        def work():
            return clip_browser.rename_clip(clip.folder, clip.name, stem, self.editor(), settled=True)

        def done(new_name, error):
            if error is not None:
                message = str(error) if isinstance(error, clip_browser.RenameError) else f"Couldn't rename it: {error}"
                self.say(message, error=True)
                self._carry_on(was)
                return
            clip.renamed(new_name)
            self._carry_on(was)
            self.log(f"Renamed the clip to {new_name}")
            self.say(f"Renamed to {os.path.splitext(new_name)[0]}")

        self._in_background(work, done)

    def toggle_games(self):
        if self.game_list is not None and self._list_button is self.game_button:
            self.close_games()
        else:
            self.show_games()

    def show_games(self):
        """The game list, under (or, without the room, over) the name."""
        import clip_browser

        try:
            names = [c["name"] for c in clip_browser.list_clips(self.clip.folder)]
        except OSError:
            names = []
        choices = ["", *game_choices(self.game(), self.tray_apps, history_apps(self.clip.folder, names))]
        self._game_choices = choices
        current = self.game().lower()
        index = next((i for i, app in enumerate(choices) if app.lower() == current), 0)
        self._open_list(self.name_row, self.game_button, [app or "No game" for app in choices], index,
                        self._picked_game)

    def toggle_silence(self):
        if self.game_list is not None and self._list_button is self.silence_button:
            self.close_games()
        else:
            self.show_silence()

    def silence_choices(self):
        """[(label, what the tray is told)] - the clip's game first."""
        app = self.game() or next((a for a in self.tray_apps if a), "")
        until = [(f"Until {app} closes", f"app {app}")] if app else []
        return until + SILENCE_CHOICES

    def show_silence(self):
        choices = self.silence_choices()
        self._open_list(self.head, self.silence_button, [label for label, _ in choices], None,
                        lambda index: self.silence(choices[index][1]), width=self.px(250), align="right")

    def silence(self, spec):
        """Tells the tray, and goes."""
        try:
            self.out.write(f"silence {spec}\n")
            self.out.flush()
        except (OSError, ValueError) as exc:
            self.say(f"Couldn't ask ClipEm to silence these: {exc}", error=True)
            return
        self.log(f"Silenced the clip-saved window: {spec}")
        self.close()

    def _open_list(self, anchor, button, labels, current, on_pick, width=None, align="left"):
        """A list drawn over the window under (or, without the room, over)
        anchor - a part of this window, not a menu of its own: a popup menu
        needs a pointer grab to close when clicked away from, and that leaves
        the window unclickable where grabs don't work (XWayland). It closes
        on Escape, a click anywhere else, or another app taking the focus."""
        tk, px, theme = self.tk, self.px, self.theme
        self.close_games()
        self._list_button, self._list_pick = button, on_pick
        frame = self.game_list = tk.Frame(self.root, bg=theme.LINE, borderwidth=0, highlightthickness=0)
        rows = min(len(labels), GAME_LIST_ROWS)
        listbox = self.game_listbox = tk.Listbox(
            frame, height=rows, activestyle="none", exportselection=False, borderwidth=0, highlightthickness=0,
            bg=theme.PANEL, fg=theme.TEXT, selectbackground=theme.ACCENT, selectforeground="#ffffff")
        for label in labels:
            listbox.insert("end", label)
        listbox.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        if len(labels) > rows:
            bar = tk.Scrollbar(frame, orient="vertical", command=listbox.yview)
            listbox.config(yscrollcommand=bar.set)
            bar.pack(side="right", fill="y")
        if current is not None:
            listbox.selection_set(current)
            listbox.activate(current)
            listbox.see(current)
        listbox.bind("<Motion>", lambda e: self._hover_game(listbox.nearest(e.y)))
        listbox.bind("<ButtonRelease-1>", lambda e: self._pick_game(listbox.nearest(e.y)))
        listbox.bind("<Return>", lambda _e: self._pick_game(listbox.index("active")))
        listbox.bind("<Escape>", lambda _e: self.close_games())

        self.root.update_idletasks()
        width = min(width or anchor.winfo_width(), anchor.winfo_width())
        x = anchor.winfo_width() - width if align == "right" else 0
        height = listbox.winfo_reqheight() + 2
        above = anchor.winfo_rooty() - self.root.winfo_rooty()
        below = self.root.winfo_height() - above - anchor.winfo_height()
        if height <= below or below >= above:
            frame.place(in_=anchor, x=x, rely=1.0, y=px(1), width=width, height=min(height, below))
        else:
            frame.place(in_=anchor, x=x, rely=0.0, y=-px(1), anchor="sw", width=width, height=min(height, above))
        frame.lift()
        self._allow_typing(True)  # Escape and the arrow keys need the keyboard
        listbox.focus_set()

    def _in_game_list(self, widget):
        while widget is not None:
            if widget in (self.game_list, self._list_button):
                return True
            widget = getattr(widget, "master", None)
        return False

    def _hover_game(self, index):
        listbox = self.game_listbox
        listbox.selection_clear(0, "end")
        listbox.selection_set(index)
        listbox.activate(index)

    def _pick_game(self, index):
        """Something picked from the open list."""
        pick = self._list_pick
        if pick is None or not 0 <= index < self.game_listbox.size():
            return
        self.close_games()
        pick(index)

    def _picked_game(self, index):
        choices = getattr(self, "_game_choices", [])
        if not 0 <= index < len(choices):
            return
        if self._renaming():
            self._game_into_typed_name(choices[index])
        else:
            self.apply_game(choices[index])

    def _renaming(self):
        return self.name_entry.winfo_manager() == "pack"

    def _game_into_typed_name(self, app):
        """Being renamed: the game goes into what's typed, still to be saved."""
        typed = self.name_var.get().strip() or self.stem()
        stem = clip_naming.with_app(typed + os.path.splitext(self.clip.name)[1], app)
        if stem:
            self.name_var.set(stem)
        else:
            self.say("This name has no game part to change (Settings > Clip Names).", error=True)
        self.name_entry.icursor("end")

    def close_games(self):
        """Closes the game list - back to the name being typed, if it is."""
        if self.game_list is None:
            return
        self.game_list.destroy()
        self.game_list = None
        self._list_button = self._list_pick = None
        if self._renaming():
            self.name_entry.focus_set()
        else:
            self._allow_typing(False)

    def apply_game(self, app):
        if clip_naming.app_name(app) == self.game():
            return
        stem = clip_naming.with_app(self.clip.name, app)
        if not stem:
            self.say("This clip's name has no game part to change (Settings > Clip Names).", error=True)
            return
        self.rename_to(stem)

    # -- the buttons -------------------------------------------------------------

    def copy(self, short):
        path = self.small_path() if short else self.clip.path
        what = f"the last {self.small_seconds} seconds" if short else "the clip"

        def work():
            try:
                return file_clipboard.copy_file(path)  # a system tool, if there's one
            except file_clipboard.CopyError as exc:
                if sys.platform in ("win32", "darwin"):
                    raise
                return exc

        def done(result, error):
            if error is None and isinstance(result, file_clipboard.CopyError):
                try:  # Tk's own clipboard, on this thread
                    result = file_clipboard.copy_file(path, root=self.root, which=lambda _name: None)
                except file_clipboard.CopyError as exc:
                    error = exc
            if error is not None:
                self.say(f"Couldn't copy {what}: {error}", error=True)
                return
            if result == file_clipboard.KEEP_ALIVE:
                self.keep_alive_until = time.monotonic() + COPY_HOLD_SECONDS
            self.say(f"Copied {what} - paste it anywhere.")

        self._in_background(work, done)

    def edit_now(self):
        try:
            self.out.write(f"edit {self.clip.path}\n")
            self.out.flush()
        except (OSError, ValueError) as exc:
            self.say(f"Couldn't ask ClipEm to open the editor: {exc}", error=True)
            return
        self.close()

    def ask_delete(self):
        self.confirming = True
        self.actions.pack_forget()
        self.confirm_text.config(text=f"Move this clip and its copies to the {trash_name()}?")
        self.confirm.pack(fill="x", anchor="w", pady=(self.px(8), 0), before=self.bar)
        self.place()

    def cancel_delete(self):
        self.confirming = False
        self.confirm.pack_forget()
        self.actions.pack(fill="x", pady=(self.px(8), 0), before=self.bar)
        self.place()

    def delete(self):
        import clip_browser

        clip = self.clip
        was = self._let_go_of_clip()

        def work():
            return clip_browser.delete_clip(clip.folder, clip.name, self.editor())

        def done(moved, error):
            if error is not None:
                self._carry_on(was)
                self.cancel_delete()
                self.say(f"Couldn't delete it: {getattr(error, 'strerror', None) or error}", error=True)
                return
            self.log(f"Deleted {', '.join(moved)} from the clip-saved window")
            self.confirm.pack_forget()
            self.deleted = True
            self.clip.stage = GONE
            self.say(f"Moved to the {trash_name()}.")
            self.root.after(DELETED_CLOSE_MS, self._exit)

        self._in_background(work, done)


def read_commands(stream, commands):
    """The tray's lines on stdin, into commands - until it closes it."""
    try:
        for line in stream:
            commands.put(line.strip())
    except (OSError, ValueError):
        pass


def main():
    args = args_from(sys.argv[1:])
    if not args["clip"]:
        print(USAGE.strip(), file=sys.stderr)
        sys.exit(2)
    import tkinter as tk

    import dark_theme
    from clipem_common import exit_with_parent, setup_logging
    from ui_scale import UiScale, enable_dpi_awareness

    log = setup_logging("clip_notice")
    exit_with_parent(args["parent_pid"])
    enable_dpi_awareness()
    root = tk.Tk(className="ClipEm-Notice")
    root.withdraw()
    dark_theme.apply_theme(root)
    px = UiScale(root).px
    root.title("ClipEm: Clip saved")
    window = NoticeWindow(root, px, ClipState(args["clip"]), args["apps"], args["seconds"], log=log.info)
    if sys.stdin is not None and not sys.stdin.isatty():
        threading.Thread(target=read_commands, args=(sys.stdin, window.commands), daemon=True).start()
    window.show()
    root.mainloop()


if __name__ == "__main__":
    main()
