"""The clip-saved window's preview (clip_notice.py): the clip's first frame
with a play button over it - it plays, muted and on a loop, only once that or
the bar's play button is clicked - with a speaker button (sound on/off; a
volume slider over it while the mouse is on it), a scrub bar - both the
editor's slider (dark_theme.RedSlider): a click on it jumps there, a drag
shows the frames it passes - and a fullscreen button: the clip fills the screen, decoded at that size, with a
play button, the scrub bar, the time and the speaker (and its volume) under it (Esc, F or a double-click
leaves it; Space plays/pauses; ← → jump 5 s).

ffmpeg decodes it - ClipEm's build has raw video out (rawvideo, see
Dev/build/build-ffmpeg.sh) - into frames the size of the preview, shown
in a Label with Pillow's ImageTk. Sound, once it's turned on: ffmpeg's raw
PCM into pw-cat / paplay / aplay on Linux, winmm's waveOut on Windows. An
ffmpeg too old to have rawvideo gets a still picture instead (mjpeg).

On Windows nothing reads the clip until it's finished (renamed, its copies
made): a file ffmpeg has open can't be renamed there."""

import io
import os
import queue
import shutil
import subprocess
import sys
import threading
import time

FPS = 30
QUEUE_FRAMES = 4  # decoded ahead
RATE, CHANNELS = 48000, 2
AUDIO_CHUNK = RATE * CHANNELS * 2 // 20  # 50 ms of s16
_features = {}


def _no_window():
    return {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def can_play(ffmpeg, run=subprocess.run):
    """Whether this ffmpeg can hand out raw frames (else: a still picture)."""
    if not ffmpeg:
        return False
    if ffmpeg not in _features:
        try:
            muxers = run([ffmpeg, "-hide_banner", "-muxers"], capture_output=True, text=True, timeout=10,
                         **_no_window()).stdout
            encoders = run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=10,
                           **_no_window()).stdout
        except (OSError, subprocess.SubprocessError):
            muxers = encoders = ""

        def listed(text, name):
            return any(line.split()[1:2] == [name] for line in text.splitlines() if line.strip())

        _features[ffmpeg] = listed(muxers, "rawvideo") and listed(encoders, "rawvideo")
    return _features[ffmpeg]


def preview_size(width, height, box_width, max_height):
    """Even (w, h) of a width x height video fitted into box_width x max_height."""
    if not width or not height:
        width, height = 16, 9
    scale = min(box_width / width, max_height / height)
    return max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2)


def video_command(ffmpeg, path, start, width, height, fps=FPS):
    # The frame rate is the output's -r, not the fps filter: ClipEm's ffmpeg
    # has only the filters its editor needs (Dev/build/build-ffmpeg.sh).
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", path,
            "-an", "-sn", "-dn", "-vf", f"scale={width}:{height}:flags=bilinear,format=rgb24", "-r", str(fps),
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]


def audio_command(ffmpeg, path, start, volume=1.0):
    level = ["-af", f"volume={volume:.2f}"] if volume != 1.0 else []
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", path,
            "-vn", "-sn", "-dn", *level, "-ac", str(CHANNELS), "-ar", str(RATE), "-f", "s16le", "pipe:1"]


def still_command(ffmpeg, path, at, width, height):
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{at:.3f}", "-i", path,
            "-frames:v", "1", "-vf", f"scale={width}:{height}", "-f", "image2", "-c:v", "mjpeg", "pipe:1"]


def linux_audio_sink(which=shutil.which):
    """The command that plays raw s16 stereo 48 kHz from stdin, or None."""
    if which("pw-cat"):
        # --raw: without it pw-cat reads stdin as a sound file, and headerless PCM isn't one.
        return [which("pw-cat"), "--playback", "--raw", "--format", "s16", "--rate", str(RATE), "--channels", str(CHANNELS),
                "-"]
    if which("paplay"):
        return [which("paplay"), "--raw", "--format=s16le", f"--rate={RATE}", f"--channels={CHANNELS}"]
    if which("aplay"):
        return [which("aplay"), "-q", "-f", "S16_LE", "-r", str(RATE), "-c", str(CHANNELS)]
    return None


class WaveOut:
    """Raw s16 stereo through winmm's waveOut - a few buffers in turn."""

    BUFFERS = 4

    def __init__(self, winmm=None):
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.winmm = winmm or ctypes.windll.winmm

        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
                        ("nSamplesPerSec", wintypes.DWORD), ("nAvgBytesPerSec", wintypes.DWORD),
                        ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD), ("cbSize", wintypes.WORD)]

        class WAVEHDR(ctypes.Structure):
            _fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wintypes.DWORD),
                        ("dwBytesRecorded", wintypes.DWORD), ("dwUser", ctypes.c_size_t),
                        ("dwFlags", wintypes.DWORD), ("dwLoops", wintypes.DWORD), ("lpNext", ctypes.c_void_p),
                        ("reserved", ctypes.c_size_t)]

        self.WAVEHDR = WAVEHDR
        fmt = WAVEFORMATEX(1, CHANNELS, RATE, RATE * CHANNELS * 2, CHANNELS * 2, 16, 0)
        self.handle = ctypes.c_void_p()
        if self.winmm.waveOutOpen(ctypes.byref(self.handle), 0xFFFFFFFF, ctypes.byref(fmt), 0, 0, 0) != 0:
            raise OSError("waveOutOpen failed")
        self.slots = []  # (header, buffer)

    def write(self, data, stopped):
        """Plays data, waiting for a free buffer. False once stopped() says so."""
        ctypes = self.ctypes
        while len(self.slots) >= self.BUFFERS:
            for slot in list(self.slots):
                if slot[0].dwFlags & 1:  # WHDR_DONE
                    self.winmm.waveOutUnprepareHeader(self.handle, ctypes.byref(slot[0]), ctypes.sizeof(slot[0]))
                    self.slots.remove(slot)
            if len(self.slots) >= self.BUFFERS:
                if stopped():
                    return False
                time.sleep(0.005)
        buffer = ctypes.create_string_buffer(data, len(data))
        header = self.WAVEHDR(ctypes.cast(buffer, ctypes.c_void_p), len(data), 0, 0, 0, 0, None, 0)
        self.winmm.waveOutPrepareHeader(self.handle, ctypes.byref(header), ctypes.sizeof(header))
        self.winmm.waveOutWrite(self.handle, ctypes.byref(header), ctypes.sizeof(header))
        self.slots.append((header, buffer))
        return True

    def close(self):
        self.winmm.waveOutReset(self.handle)
        for header, _buffer in self.slots:
            self.winmm.waveOutUnprepareHeader(self.handle, self.ctypes.byref(header), self.ctypes.sizeof(header))
        self.slots = []
        self.winmm.waveOutClose(self.handle)


class Sound:
    """The clip's sound from start, until stop()."""

    def __init__(self, ffmpeg, path, start, popen=subprocess.Popen, system=sys.platform, volume=1.0):
        self.procs = []
        self.stopped = False
        decoder = popen(audio_command(ffmpeg, path, start, volume), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        stdin=subprocess.DEVNULL, **_no_window())
        self.procs.append(decoder)
        if system == "win32":
            threading.Thread(target=self._wave_out, args=(decoder,), daemon=True).start()
            return
        sink = linux_audio_sink()
        if not sink:
            self.stop()
            raise OSError("no sound player (pw-cat, paplay or aplay)")
        self.procs.append(popen(sink, stdin=decoder.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        decoder.stdout.close()  # the sink has it now

    def _wave_out(self, decoder):
        try:
            out = WaveOut()
        except OSError:
            return
        try:
            while not self.stopped:
                data = decoder.stdout.read(AUDIO_CHUNK)
                if not data or not out.write(data, lambda: self.stopped):
                    break
        finally:
            out.close()

    def stop(self):
        self.stopped = True
        for proc in self.procs:
            if proc.poll() is None:
                proc.terminate()
        self.procs = []


class Frames:
    """Decoded frames from start, read on a thread: get() the next, None at the end."""

    def __init__(self, ffmpeg, path, start, width, height, popen=subprocess.Popen):
        self.size = width * height * 3
        self.queue = queue.Queue(maxsize=QUEUE_FRAMES)
        self.proc = popen(video_command(ffmpeg, path, start, width, height), stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, bufsize=self.size, **_no_window())
        self.stopped = False
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        stream = self.proc.stdout
        while not self.stopped:
            data = b""
            while len(data) < self.size:
                chunk = stream.read(self.size - len(data))
                if not chunk:
                    break
                data += chunk
            if len(data) < self.size:
                break
            while not self.stopped:
                try:
                    self.queue.put(data, timeout=0.2)
                    break
                except queue.Full:
                    continue
        self._put_end()

    def _put_end(self):
        while not self.stopped:
            try:
                self.queue.put(None, timeout=0.2)
                return
            except queue.Full:
                continue

    def get(self):
        """The next frame, None at the end, or False if it isn't decoded yet."""
        try:
            return self.queue.get_nowait()
        except queue.Empty:
            return False

    def stop(self):
        self.stopped = True
        if self.proc.poll() is None:
            self.proc.terminate()


class Preview:
    """The preview in the clip-saved window: a picture, the controls under it."""

    def __init__(self, parent, px, theme, width, ffmpeg, max_height=None, on_use=None, popen=subprocess.Popen,
                 frames=Frames, sound=Sound, muted=True, autoplay=False):
        import tkinter as tk

        self.tk, self.px, self.theme = tk, px, theme
        self.ffmpeg, self.popen = ffmpeg, popen
        self.make_frames, self.make_sound = frames, sound
        self.box_width, self.max_height = width, max_height or width * 9 // 16
        self.on_use = on_use or (lambda: None)
        self.path = None
        self.duration = 0.0
        self.video_size = (16, 9)
        self.size = preview_size(16, 9, width, self.max_height)
        self.frames = None
        self.audio = None
        self.playing = False
        self.muted = bool(muted)  # Settings: start muted
        self.autoplay = bool(autoplay)  # Settings: play as soon as it's loaded
        self.volume = 1.0  # 0-1, while not muted
        self._volume_restart = None  # after() id: the sound restarts once the slider stops
        self._volume_hide = None  # after() id: the slider goes once the mouse has left it
        self.no_sound = False
        self.position = 0.0  # seconds, where the frames being shown started from ...
        self.started_at = None  # ... at this time.monotonic(), when playing
        self.shown = 0  # frames shown since then
        self.dragging = False
        self.was_playing = False
        self.poster = False  # playing only to show one frame, then pausing
        self._timer = None  # after() id: the next _next()
        self._showing_pause = False  # what the play buttons show: pause, or play
        self.photo = None
        self.closed = False
        self.can_play = None
        self.fullscreen = None  # the fullscreen Toplevel, while it's up
        self.fs_picture = self.fs_play = self.fs_time = self.fs_scrub = None
        self.fs_sound = self.fs_volume_box = self.fs_volume_scale = None  # fullscreen's speaker and its volume
        self._fs_resize = None  # after() id: decoding at the new size, once it stops changing
        self._owner = None  # the notice's window, hidden while fullscreen
        # The small picture's image, kept while fullscreen: frames there replace
        # self.photo, and a freed image would make the small label's every
        # config() fail - play() among them, which then never shows a frame.
        self._small_photo = None

        self.frame = tk.Frame(parent, bg=theme.PANEL)
        # The play button over the picture: Tk draws a label's text over its image.
        self.picture = tk.Label(self.frame, bg="#000000", fg="#ffffff", text="", cursor="hand2",
                                font=("", 44), compound="center",
                                width=self.size[0], height=self.size[1], borderwidth=0, highlightthickness=0,
                                padx=0, pady=0, image=self._blank())
        self.picture.pack()
        self.picture.bind("<Button-1>", lambda _e: self.toggle_play(by_user=True))
        controls = self.controls = tk.Frame(self.frame, bg=theme.PANEL)
        controls.pack(fill="x", pady=(px(4), 0))
        self.play_button = self._make_play_button(controls)
        self.play_button.pack(side="left")
        # A speaker (crossed out while muted) - drawn, as emoji fonts vary.
        # Fullscreen: four corners, drawn like the speaker.
        self.fullscreen_button = tk.Canvas(controls, width=px(24), height=px(22), bg=theme.PANEL,
                                           highlightthickness=0, cursor="hand2")
        self.fullscreen_button.pack(side="right")
        self.fullscreen_button.bind("<Button-1>", lambda _e: self.toggle_fullscreen())
        self.sound_button = tk.Canvas(controls, width=px(28), height=px(22), bg=theme.PANEL, highlightthickness=0,
                                      cursor="hand2")
        self.sound_button.pack(side="right")
        self.volume_var = tk.IntVar(value=100)
        self.volume_box, self.volume_scale = self._volume_slider(self.frame, self.sound_button)
        self._draw_speaker()
        self.time_label = tk.Label(controls, text="0:00", bg=theme.PANEL, fg=theme.MUTED, width=5)
        self.time_label.pack(side="right", padx=(px(4), px(4)))
        self.scrub_var = tk.DoubleVar(value=0.0)
        # The editor's slider: a press jumps it there, a drag moves it - this
        # pauses for the drag, showing the frame it's at, and plays on once let go.
        self.scrub = theme.RedSlider(controls, from_=0, to=1, variable=self.scrub_var, background=theme.PANEL,
                                     command=lambda _value: self._dragged())
        self.scrub.pack(side="left", fill="x", expand=True, padx=(px(6), 0))
        self.scrub.bind("<Button-1>", lambda _e: self._drag(True), add="+")
        self.scrub.bind("<ButtonRelease-1>", lambda _e: self._drag(False), add="+")
        self._set_controls("disabled")

    def _make_play_button(self, parent):
        """Play or pause, drawn: the two characters aren't one size in every font."""
        button = self.tk.Canvas(parent, width=self.px(34), height=self.px(26), bg=self.theme.PANEL,
                                highlightthickness=0, cursor="hand2")
        button.bind("<Button-1>", lambda _e: self._play_clicked(button))
        self._draw_play_icon(button)
        return button

    def _play_clicked(self, button):
        if str(button.cget("state")) != "disabled":
            self.toggle_play(by_user=True)

    def _draw_play_icon(self, button):
        """Both fill the same square in the middle of the button."""
        button.delete("all")
        color = self.theme.TEXT if str(button.cget("state")) != "disabled" else self.theme.MUTED
        w, h = int(button.cget("width")), int(button.cget("height"))
        side = self.px(12)
        left, top = (w - side) / 2, (h - side) / 2
        if self._showing_pause:
            bar = side / 3
            for x in (left, left + side - bar):
                button.create_rectangle(x, top, x + bar, top + side, fill=color, width=0, tags="pause")
        else:
            button.create_polygon(left, top, left + side, top + side / 2, left, top + side, fill=color, tags="play")

    def _volume_slider(self, parent, button):
        """The volume slider for a speaker button: over the picture, above
        the speaker, while the mouse is on either. Both speakers' sliders
        share volume_var."""
        tk, theme, px = self.tk, self.theme, self.px
        button.bind("<Button-1>", lambda _e: self.toggle_sound())
        box = tk.Frame(parent, bg=theme.PANEL, highlightthickness=1, highlightbackground=theme.LINE)
        scale = theme.RedSlider(box, from_=0, to=100, variable=self.volume_var, command=self._volume_moved,
                                orient="vertical", background=theme.PANEL)
        scale.config(height=px(96))
        scale.pack(padx=px(3), pady=px(4))
        for widget in (button, box, scale):
            widget.bind("<Enter>", lambda _e: self._show_volume(box, button), add="+")
            widget.bind("<Leave>", lambda _e: self._hide_volume_soon(), add="+")
        return box, scale

    def _speakers(self):
        """(button, volume box, slider) of each speaker that's up."""
        speakers = [(self.sound_button, self.volume_box, self.volume_scale)]
        if self.fs_sound is not None:
            speakers.append((self.fs_sound, self.fs_volume_box, self.fs_volume_scale))
        return speakers

    def _hide_volumes(self):
        for _button, box, _scale in self._speakers():
            box.place_forget()

    def _blank(self):
        self.photo = self.tk.PhotoImage(width=self.size[0], height=self.size[1])
        return self.photo

    def _set_controls(self, state):
        for widget in (self.play_button, self.scrub, self.fs_play, self.fs_scrub):
            if widget is not None:
                widget.config(state=state)
        for button in (self.play_button, self.fs_play):
            if button is not None:
                self._draw_play_icon(button)
        for button, _box, _scale in self._speakers():
            button.config(state=state)
        self.fullscreen_button.config(state=state)
        self._draw_speaker()
        self._draw_fullscreen_icon(self.fullscreen_button, self.theme.TEXT if state != "disabled" else self.theme.MUTED)

    def _draw_fullscreen_icon(self, icon, color, leave=False):
        """Four corners pointing out - or, to leave fullscreen, in."""
        icon.delete("all")
        w, h = int(icon.cget("width")), int(icon.cget("height"))
        side = min(w, h) - 2 * self.px(5)
        left, top = (w - side) / 2, (h - side) / 2
        arm, line = side * 0.38, max(1, self.px(2))
        for x, dx in ((left, 1), (left + side, -1)):
            for y, dy in ((top, 1), (top + side, -1)):
                if leave:  # the corner's point at the inside
                    cx, cy = x + dx * arm, y + dy * arm
                    points = (cx - dx * arm, cy, cx, cy, cx, cy - dy * arm)
                else:
                    points = (x + dx * arm, y, x, y, x, y + dy * arm)
                icon.create_line(*points, fill=color, width=line, capstyle="projecting", joinstyle="miter")

    def _set_time(self, seconds):
        for label in (self.time_label, self.fs_time):
            if label is not None:
                label.config(text=_clock(seconds))

    def _show_pause(self, pause):
        self._showing_pause = pause
        for button in (self.play_button, self.fs_play):
            if button is not None:
                self._draw_play_icon(button)

    def _set_picture_text(self, text):
        for picture in (self.picture, self.fs_picture):
            if picture is not None:
                picture.config(text=text)

    # -- fullscreen ------------------------------------------------------------

    def toggle_fullscreen(self):
        if self.fullscreen is not None:
            self.leave_fullscreen()
        else:
            self.enter_fullscreen()

    def enter_fullscreen(self):
        if self.fullscreen is not None or self.closed or not self.can_play or not self.path:
            return
        if str(self.fullscreen_button.cget("state")) == "disabled":
            return
        self.on_use()
        tk, theme, px = self.tk, self.theme, self.px
        self._small_photo = self.photo
        top = self.fullscreen = tk.Toplevel(self.frame, bg="#000000")
        top.title("ClipEm preview")
        # On the notice's screen.
        top.geometry(f"+{self.frame.winfo_rootx()}+{self.frame.winfo_rooty()}")
        bar = tk.Frame(top, bg=theme.PANEL)
        bar.pack(side="bottom", fill="x")
        self.fs_picture = tk.Label(top, bg="#000000", fg="#ffffff", text=self.picture.cget("text"),
                                   font=("", 64), compound="center", cursor="hand2", borderwidth=0,
                                   highlightthickness=0, padx=0, pady=0)
        self.fs_picture.pack(fill="both", expand=True)
        self.fs_picture.bind("<Button-1>", lambda _e: self.toggle_play(by_user=True))
        self.fs_picture.bind("<Double-Button-1>", lambda _e: self._fs_double_click())
        self.fs_play = self._make_play_button(bar)
        self.fs_play.pack(side="left", padx=px(8), pady=px(6))
        leave = tk.Canvas(bar, width=px(28), height=px(26), bg=theme.PANEL, highlightthickness=0, cursor="hand2")
        leave.pack(side="right", padx=(0, px(8)))
        leave.bind("<Button-1>", lambda _e: self.leave_fullscreen())
        self._draw_fullscreen_icon(leave, theme.TEXT, leave=True)
        self.fs_sound = tk.Canvas(bar, width=px(32), height=px(26), bg=theme.PANEL, highlightthickness=0,
                                  cursor="hand2", state=self.sound_button.cget("state"))
        self.fs_sound.pack(side="right", padx=(px(4), px(4)))
        self.fs_volume_box, self.fs_volume_scale = self._volume_slider(top, self.fs_sound)
        self._draw_speaker()
        self.fs_time = tk.Label(bar, text=self.time_label.cget("text"), bg=theme.PANEL, fg=theme.MUTED, width=5)
        self.fs_time.pack(side="right", padx=px(6))
        # The same variable as the small one: they move together.
        self.fs_scrub = theme.RedSlider(bar, from_=0, to=max(0.01, self.duration), variable=self.scrub_var,
                                        background=theme.PANEL, command=lambda _value: self._dragged())
        self.fs_scrub.pack(side="left", fill="x", expand=True, padx=(px(6), 0))
        self.fs_scrub.bind("<Button-1>", lambda _e: self._drag(True), add="+")
        self.fs_scrub.bind("<ButtonRelease-1>", lambda _e: self._drag(False), add="+")
        for key in ("<Escape>", "<f>", "<F>"):
            top.bind(key, lambda _e: self.leave_fullscreen())
        top.bind("<space>", lambda _e: self.toggle_play(by_user=True))
        top.bind("<Left>", lambda _e: self._jump(-5))
        top.bind("<Right>", lambda _e: self._jump(5))
        top.protocol("WM_DELETE_WINDOW", self.leave_fullscreen)
        self.fs_picture.bind("<Configure>", lambda _e: self._fs_resized())
        try:
            top.attributes("-topmost", True)
        except tk.TclError:
            pass
        top.attributes("-fullscreen", True)
        # The notice itself is always on top (and override-redirect on Linux,
        # which a window manager's fullscreen window can't cover): hidden till back.
        self._owner = self.frame.winfo_toplevel()
        self._owner.withdraw()
        top.focus_force()

    def _fs_double_click(self):
        """Leaves fullscreen as it was playing (or not) before: the double
        click's first click played or paused it."""
        self.toggle_play(by_user=True)
        self.leave_fullscreen()

    def _fs_resized(self):
        if self._fs_resize is not None:
            self.frame.after_cancel(self._fs_resize)
        self._fs_resize = self.frame.after(60, self._fit_fullscreen)

    def _fit_fullscreen(self):
        self._fs_resize = None
        if self.fullscreen is None or self.closed:
            return
        width, height = self.fs_picture.winfo_width(), self.fs_picture.winfo_height()
        if width > 1 and height > 1:
            # Forced: the fullscreen picture has nothing in it until a frame is decoded for it.
            self._resize_to(preview_size(*self.video_size, width, height), force=True)

    def leave_fullscreen(self):
        if self.fullscreen is None:
            return
        if self._fs_resize is not None:
            self.frame.after_cancel(self._fs_resize)
            self._fs_resize = None
        top, self.fullscreen = self.fullscreen, None
        owner, self._owner = self._owner, None
        self.fs_picture = self.fs_play = self.fs_time = self.fs_scrub = None
        self.fs_sound = self.fs_volume_box = self.fs_volume_scale = None
        try:
            top.destroy()
        except self.tk.TclError:
            pass
        if not self.closed:
            try:
                owner.deiconify()
            except self.tk.TclError:
                pass
            # Always drawn again: the small picture's frame went with the
            # fullscreen one's PhotoImage, even if the size is the same.
            self._resize_to(preview_size(*self.video_size, self.box_width, self.max_height), force=True)
        self._small_photo = None

    def _resize_to(self, size, force=False):
        """Frames this size from here on: decoding restarts at the same place."""
        if size == self.size and not force:
            return
        was_playing = self.playing and not self.poster
        at = self.now()
        self.size = size
        if self.fullscreen is None:
            self.picture.config(width=size[0], height=size[1], image=self._blank())
        if was_playing:
            self.play(at)
        else:
            self.show_at(at)

    def _jump(self, seconds):
        if not self.can_play or not self.path:
            return
        self.on_use()
        at = max(0.0, min(self.duration, self.now() + seconds))
        if self.playing and not self.poster:
            self.play(at)
        else:
            self.show_at(at)

    # -- the speaker and its volume ------------------------------------------------

    def _sound_usable(self):
        return not self.no_sound and str(self.sound_button.cget("state")) != "disabled"

    def _draw_speaker(self):
        for icon, _box, _scale in self._speakers():
            self._draw_speaker_on(icon)

    def _draw_speaker_on(self, icon):
        px = self.px
        icon.delete("all")
        color = self.theme.TEXT if self._sound_usable() else self.theme.MUTED
        w, h = int(icon.cget("width")), int(icon.cget("height"))
        mid, unit, left = h / 2, h / 11, px(3)
        line = max(1, px(2))
        # The speaker: a box and its cone.
        icon.create_polygon(left, mid - 2 * unit, left + 3 * unit, mid - 2 * unit, left + 6 * unit, mid - 4.5 * unit,
                            left + 6 * unit, mid + 4.5 * unit, left + 3 * unit, mid + 2 * unit, left, mid + 2 * unit,
                            fill=color, outline=color)
        x = left + 7.5 * unit
        if self.muted or self.volume <= 0:
            # The slash through it, in red.
            icon.create_line(px(2), h - px(2), w - px(2), px(2), fill=self.theme.ERROR, width=line)
            return
        waves = 1 if self.volume < 0.34 else 2 if self.volume < 0.67 else 3
        for wave in range(waves):
            r = (wave + 1) * 2.2 * unit
            icon.create_arc(x - r, mid - r, x + r, mid + r, start=-50, extent=100, style="arc", outline=color,
                            width=line)

    def _show_volume(self, box=None, button=None):
        if box is None:
            box, button = self.volume_box, self.sound_button
        if self._volume_hide is not None:
            self.frame.after_cancel(self._volume_hide)
            self._volume_hide = None
        if not self._sound_usable() or box.winfo_manager():
            return
        self.volume_var.set(0 if self.muted else round(self.volume * 100))
        box.place(in_=button, relx=0.5, rely=0.0, y=-self.px(2), anchor="s")
        box.lift()

    def _hide_volume_soon(self):
        if self._volume_hide is not None:
            self.frame.after_cancel(self._volume_hide)
        self._volume_hide = self.frame.after(300, self._hide_volume_if_left)

    def _hide_volume_if_left(self):
        self._volume_hide = None
        try:
            x, y = self.frame.winfo_pointerxy()
            under = self.frame.winfo_containing(x, y)
        except (KeyError, self.tk.TclError):
            under = None
        for button, box, scale in self._speakers():
            if under in (button, box, scale):
                return
        self._hide_volumes()

    def _volume_moved(self, value):
        level = max(0, min(100, int(float(value)))) / 100
        if level == (0 if self.muted else self.volume):
            return  # set from here, not moved
        self.on_use()
        was_muted = self.muted
        self.volume = level
        self.muted = level == 0
        self._draw_speaker()
        if self.muted:
            self._stop_sound()
        elif self.playing and not self.poster:
            if self._volume_restart is not None:
                self.frame.after_cancel(self._volume_restart)
            # Once it stops moving: restarting the sound for every step stutters.
            self._volume_restart = self.frame.after(0 if was_muted else 250, self._sound_at_new_volume)

    def _sound_at_new_volume(self):
        self._volume_restart = None
        if self.playing and not self.poster and not self.muted:
            self.play(self.now())  # restarted, so the sound starts in step

    def _stop_sound(self):
        if self.audio:
            self.audio.stop()
            self.audio = None

    def pack(self, **options):
        self.frame.pack(**options)

    # -- loading ---------------------------------------------------------------

    def load(self, path, info):
        """Shows path (clip_edit.probe's info: width, height, duration)."""
        self.path = path
        self.duration = float(info.get("duration") or 0.0)
        self.video_size = (info.get("width") or 16, info.get("height") or 9)
        self.size = preview_size(*self.video_size, self.box_width, self.max_height)
        self.picture.config(width=self.size[0], height=self.size[1], image=self._blank())
        for scrub in (self.scrub, self.fs_scrub):
            if scrub is not None:
                scrub.set_range(0, max(0.01, self.duration))
        if self.can_play is None:
            self.can_play = can_play(self.ffmpeg)
        if self.can_play:
            self._set_controls("normal")
            if self.autoplay:
                self.play(0.0)
            else:
                self.show_at(0.0)
        else:
            self.still()

    def still(self):
        """A picture from a second in: when this ffmpeg can't play it."""
        try:
            data = subprocess.run(still_command(self.ffmpeg, self.path, min(1.0, self.duration / 2), *self.size),
                                  capture_output=True, timeout=15, **_no_window()).stdout
            self.show_image(_image(data))
        except Exception:
            pass
        self.controls.pack_forget()

    def renamed(self, path):
        """The clip has a new name: carry on from the same place."""
        if path == self.path:
            return
        self.path = path
        if self.poster:
            self.show_at(self.position)
        elif self.playing:
            self.play(self.now())

    # -- playing ---------------------------------------------------------------

    def show_at(self, at):
        """The frame at `at`, paused there: decoded like playing, then paused
        on the first frame."""
        self.play(at, sound=False)
        self.poster = self.playing
        self._paused_look()

    def now(self):
        if self.playing and self.started_at is not None:
            return min(self.duration, self.position + (time.monotonic() - self.started_at))
        return self.position

    def _playable(self, at):
        return max(0.0, min(at, max(0.0, self.duration - 0.05)))

    def play(self, at, sound=True):
        self.stop_streams()
        if not self.path or self.closed:
            return
        self.position = self._playable(at)
        try:
            self.frames = self.make_frames(self.ffmpeg, self.path, self.position, *self.size, popen=self.popen)
        except OSError:
            self.still()
            return
        self.playing = True
        self.started_at = None  # set by the first frame
        self.shown = 0
        self.poster = False
        self._show_pause(True)
        self._set_picture_text("")
        if sound and not self.muted:
            self._start_sound()
        self._timer = self.picture.after(5, self._next)

    def pause(self):
        self.position = self.now()
        self.stop_streams()
        self.playing = False
        self.poster = False
        self._paused_look()

    def _paused_look(self):
        self._show_pause(False)
        self._set_picture_text("" if self.dragging else "▶")  # not over the frames a drag shows

    def toggle_play(self, by_user=False):
        if by_user:
            self.on_use()
        if not self.can_play:
            return
        if self.playing and not self.poster:
            self.pause()
        else:
            self.play(self.position if self.position < self.duration - 0.05 else 0.0)

    def toggle_sound(self):
        if not self._sound_usable():
            return
        self.on_use()
        self.muted = not self.muted
        if not self.muted and self.volume <= 0:
            self.volume = 1.0
        self.volume_var.set(0 if self.muted else round(self.volume * 100))
        self._draw_speaker()
        if self.muted:
            self._stop_sound()
        elif self.playing and not self.poster:
            self.play(self.now())  # restarted, so the sound starts in step

    def _start_sound(self):
        try:
            self.audio = self.make_sound(self.ffmpeg, self.path, self.position, popen=self.popen, volume=self.volume)
        except OSError:
            self.audio = None
            self.muted = True
            self.no_sound = True  # no player for it: the speaker stays crossed out
            self._hide_volumes()
            self._draw_speaker()

    def _dragged(self):
        """The scrub bar moved under the mouse (it sets scrub_var itself)."""
        self._set_time(self.scrub_var.get())
        self._show_dragged()

    def _show_dragged(self):
        """While dragging, the frame the thumb's at. One at a time: a drag's
        next spot waits for the last one's frame, else none would ever show."""
        if not self.dragging or self.poster:
            return
        at = self.scrub_var.get()
        if abs(self._playable(at) - self.position) >= 1 / FPS:
            self.show_at(at)

    def _drag(self, down):
        if not self.scrub.enabled or not self.can_play:
            return
        self.on_use()
        if down:
            self.dragging = True
            self.was_playing = self.playing and not self.poster
            self.pause()
            self._show_dragged()
        elif self.dragging:
            self.dragging = False
            target = self.scrub_var.get()
            if self.was_playing:
                self.play(target)
            else:
                self.show_at(target)  # a frame of where it was let go

    def _next(self):
        self._timer = None
        if not self.playing or self.closed or self.frames is None:
            return
        due = (self.shown + 1) if self.started_at is None else int((time.monotonic() - self.started_at) * FPS) + 1
        frame = False
        while self.shown < due:
            got = self.frames.get()
            if got is False:
                break
            if got is None:  # the end: round again - unless nothing played at all
                if self.poster:
                    self.pause()
                    return
                if self.shown == 0 and self.position < 0.5:
                    self.pause()
                    self._set_controls("disabled")
                    return
                self.play(0.0)
                return
            frame = got
            self.shown += 1
            if self.started_at is None:
                self.started_at = time.monotonic()
        if frame:
            self.show_frame(frame)
            if self.poster:  # only that frame was wanted
                self.stop_streams()
                self.playing = self.poster = False
                if self.dragging:
                    self._show_dragged()  # it may have moved on meanwhile
                else:
                    self.scrub_var.set(round(self.position, 2))
                    self._set_time(self.position)
                return
        if not self.dragging:
            self.scrub_var.set(round(self.now(), 2))
            self._set_time(self.now())
        self._timer = self.picture.after(max(1, int(1000 / FPS / 2)), self._next)

    def show_frame(self, data):
        from PIL import Image

        self.show_image(Image.frombuffer("RGB", self.size, data, "raw", "RGB", 0, 1))

    def show_image(self, image):
        from PIL import ImageTk

        if image is None:
            return
        target = self.fs_picture if self.fullscreen is not None else self.picture
        self.photo = ImageTk.PhotoImage(image, master=target)
        target.config(image=self.photo)

    def stop_streams(self):
        if self._timer is not None:  # else it would go on beside the next play()'s own
            self.picture.after_cancel(self._timer)
            self._timer = None
        if self.frames:
            self.frames.stop()
            self.frames = None
        if self.audio:
            self.audio.stop()
            self.audio = None

    def close(self):
        self.closed = True
        self.playing = False
        self.stop_streams()
        self.leave_fullscreen()


def _image(data):
    from PIL import Image

    if not data:
        return None
    return Image.open(io.BytesIO(data))


def _clock(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def probe(ffmpeg, path):
    """{width, height, duration} of path, or {} - clip_edit.probe's."""
    try:
        import clip_edit

        info = clip_edit.probe(ffmpeg, path)
        return {"width": info.get("width"), "height": info.get("height"), "duration": info.get("duration")}
    except Exception:
        return {}


def find_ffmpeg():
    try:
        import clip_browser

        return clip_browser.find_ffmpeg()
    except Exception:
        return shutil.which("ffmpeg")


def exists(path):
    return bool(path) and os.path.isfile(path)
