"""The clip-saved window's preview (clip_notice.py): the clip's first frame
with a play button over it - it plays, muted and on a loop, only once that or
the bar's play button is clicked - with a speaker button (sound on/off; a
volume slider over it while the mouse is on it) and a scrub bar - both the
editor's slider (dark_theme.RedSlider): a click on it jumps there.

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
        return [which("pw-cat"), "--playback", "--format", "s16", "--rate", str(RATE), "--channels", str(CHANNELS),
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
        self.photo = None
        self.closed = False
        self.can_play = None

        self.frame = tk.Frame(parent, bg=theme.PANEL)
        # The play button over the picture: Tk draws a label's text over its image.
        self.picture = tk.Label(self.frame, bg="#000000", fg="#ffffff", text="", cursor="hand2",
                                font=("", 44), compound="center",
                                width=self.size[0], height=self.size[1], borderwidth=0, highlightthickness=0,
                                image=self._blank())
        self.picture.pack()
        self.picture.bind("<Button-1>", lambda _e: self.toggle_play(by_user=True))
        controls = self.controls = tk.Frame(self.frame, bg=theme.PANEL)
        controls.pack(fill="x", pady=(px(4), 0))
        self.play_button = tk.Button(controls, text="▶", width=3, font=("", 13),
                                     command=lambda: self.toggle_play(by_user=True))
        self.play_button.pack(side="left")
        # A speaker (crossed out while muted) - drawn, as emoji fonts vary.
        self.sound_button = tk.Canvas(controls, width=px(28), height=px(22), bg=theme.PANEL, highlightthickness=0,
                                      cursor="hand2")
        self.sound_button.pack(side="right")
        self.sound_button.bind("<Button-1>", lambda _e: self.toggle_sound())
        self.sound_button.bind("<Enter>", lambda _e: self._show_volume())
        self.sound_button.bind("<Leave>", lambda _e: self._hide_volume_soon())
        # Over the picture, above the speaker, while the mouse is on either.
        self.volume_box = tk.Frame(self.frame, bg=theme.PANEL, highlightthickness=1, highlightbackground=theme.LINE)
        self.volume_var = tk.IntVar(value=100)
        self.volume_scale = theme.RedSlider(self.volume_box, from_=0, to=100, variable=self.volume_var,
                                            command=self._volume_moved, orient="vertical", background=theme.PANEL)
        self.volume_scale.config(height=px(96))
        self.volume_scale.pack(padx=px(3), pady=px(4))
        for widget in (self.volume_box, self.volume_scale):
            widget.bind("<Enter>", lambda _e: self._show_volume(), add="+")
            widget.bind("<Leave>", lambda _e: self._hide_volume_soon(), add="+")
        self._draw_speaker()
        self.time_label = tk.Label(controls, text="0:00", bg=theme.PANEL, fg=theme.MUTED, width=5)
        self.time_label.pack(side="right", padx=(px(4), px(4)))
        self.scrub_var = tk.DoubleVar(value=0.0)
        # The editor's slider: a press jumps it there, a drag moves it - this
        # pauses for the drag and plays on (or shows that frame) once let go.
        self.scrub = theme.RedSlider(controls, from_=0, to=1, variable=self.scrub_var, background=theme.PANEL,
                                     command=lambda _value: self._dragged())
        self.scrub.pack(side="left", fill="x", expand=True, padx=(px(6), 0))
        self.scrub.bind("<Button-1>", lambda _e: self._drag(True), add="+")
        self.scrub.bind("<ButtonRelease-1>", lambda _e: self._drag(False), add="+")
        self._set_controls("disabled")

    def _blank(self):
        self.photo = self.tk.PhotoImage(width=self.size[0], height=self.size[1])
        return self.photo

    def _set_controls(self, state):
        for widget in (self.play_button, self.scrub):
            widget.config(state=state)
        self.sound_button.config(state=state)
        self._draw_speaker()

    # -- the speaker and its volume ------------------------------------------------

    def _sound_usable(self):
        return not self.no_sound and str(self.sound_button.cget("state")) != "disabled"

    def _draw_speaker(self):
        icon, px = self.sound_button, self.px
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

    def _show_volume(self):
        if self._volume_hide is not None:
            self.frame.after_cancel(self._volume_hide)
            self._volume_hide = None
        if not self._sound_usable() or self.volume_box.winfo_manager():
            return
        self.volume_var.set(0 if self.muted else round(self.volume * 100))
        self.volume_box.place(in_=self.sound_button, relx=0.5, rely=0.0, y=-self.px(2), anchor="s")
        self.volume_box.lift()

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
        if under in (self.sound_button, self.volume_box, self.volume_scale):
            return
        self.volume_box.place_forget()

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
        self.size = preview_size(info.get("width"), info.get("height"), self.box_width, self.max_height)
        self.picture.config(width=self.size[0], height=self.size[1], image=self._blank())
        self.scrub.set_range(0, max(0.01, self.duration))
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
        self.play(at)
        self.poster = self.playing
        self._paused_look()

    def now(self):
        if self.playing and self.started_at is not None:
            return min(self.duration, self.position + (time.monotonic() - self.started_at))
        return self.position

    def play(self, at):
        self.stop_streams()
        if not self.path or self.closed:
            return
        self.position = max(0.0, min(at, max(0.0, self.duration - 0.05)))
        try:
            self.frames = self.make_frames(self.ffmpeg, self.path, self.position, *self.size, popen=self.popen)
        except OSError:
            self.still()
            return
        self.playing = True
        self.started_at = None  # set by the first frame
        self.shown = 0
        self.poster = False
        self.play_button.config(text="❚❚")
        self.picture.config(text="")
        if not self.muted:
            self._start_sound()
        self.picture.after(5, self._next)

    def pause(self):
        self.position = self.now()
        self.stop_streams()
        self.playing = False
        self.poster = False
        self._paused_look()

    def _paused_look(self):
        self.play_button.config(text="▶")
        self.picture.config(text="▶")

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
            self.volume_box.place_forget()
            self._draw_speaker()

    def _dragged(self):
        """The scrub bar moved under the mouse (it sets scrub_var itself)."""
        self.time_label.config(text=_clock(self.scrub_var.get()))

    def _drag(self, down):
        if not self.scrub.enabled:
            return
        self.on_use()
        if down:
            self.dragging = True
            self.was_playing = self.playing and not self.poster
            self.pause()
        elif self.dragging:
            self.dragging = False
            target = self.scrub_var.get()
            if self.was_playing:
                self.play(target)
            else:
                self.show_at(target)  # a frame of where it was let go

    def _next(self):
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
                self.scrub_var.set(round(self.position, 2))
                self.time_label.config(text=_clock(self.position))
                self.stop_streams()
                self.playing = self.poster = False
                return
        if not self.dragging:
            self.scrub_var.set(round(self.now(), 2))
        self.time_label.config(text=_clock(self.now()))
        self.picture.after(max(1, int(1000 / FPS / 2)), self._next)

    def show_frame(self, data):
        from PIL import Image

        self.show_image(Image.frombuffer("RGB", self.size, data, "raw", "RGB", 0, 1))

    def show_image(self, image):
        from PIL import ImageTk

        if image is None:
            return
        self.photo = ImageTk.PhotoImage(image, master=self.picture)
        self.picture.config(image=self.photo)

    def stop_streams(self):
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
