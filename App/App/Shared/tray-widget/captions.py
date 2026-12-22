"""Automatic captions for the clip editor, made on this computer: the speech
on each chosen audio track is turned into text by whisper.cpp's whisper-cli
(Dev/build/build-whisper.sh), and the export burns the captions into the
picture - each track's in its own colour, so a split clip's Mic, Discord
and game each read as a different voice.

Nothing is sent anywhere. The first time captions are made, whisper-cli
(with the caption fonts) and the chosen model are downloaded - from the
signed install manifest, sha256-checked like every other download - into
App/<platform>/whisper and App/whisper-models.

A project's captions (clip_edit.normalize_project keeps them clean):

    "captions": {"shown": true,
                 "echoes": false,      # keep lines the Mic picked up from the speakers
                 "style": {"font": "inter", "size": 1.0, "position": "bottom",
                           "outline": true, "background": false},
                 "tracks": [{"track": 1,          # the audio stream (clip_edit's "index")
                             "color": "#ffffff",
                             "shown": true,
                             "cues": [{"start": s, "end": e, "text": "..."}]}]}

Cues are on the timeline (before cuts), like gain regions, so a cut hides
what was said in it and nothing moves. Tracks are listed top to bottom:
lines on screen at the same time stack in that order.

The export draws the captions as a PNG sequence (render_frames) laid over
the picture like the input overlay - ClipEm's ffmpeg has no text filters.
"""

import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import wave

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(1, os.path.join(os.path.dirname(SCRIPT_DIR), "Installer"))
from clipem_common import APP_DIR  # noqa: E402

SAMPLE_RATE = 16000  # what whisper reads
CAPTION_FPS = 10  # the PNG sequence's rate: captions start and end within 0.1 s
MAX_LINE_CHARS = 42  # whisper splits its segments (on words) at this length
MAX_TRACKS = 8
MAX_CUES = 3000  # per track
MAX_TEXT = 200
MIN_CUE_SECONDS = 0.1
MAX_THREADS = 4  # more is slower on a busy machine, and leaves the game less
MIC_INDEX = 1  # a split clip's Mic track (clip_edit.SPLIT_TITLES)
# A Mic line that's this alike a line on another track it overlaps by at
# least ECHO_OVERLAP of the shorter one is the speakers heard through the
# mic (no headphones) - dropped unless the captions keep echoes.
ECHO_SIMILARITY = 0.8
ECHO_OVERLAP = 0.5

# Each track's colour, in the order tracks are added: Mic white, then easy
# to tell apart on game footage, every one readable with a black outline.
COLORS = ("#ffffff", "#7cc4ff", "#ffd75e", "#8ef0a4", "#ff9ecb", "#ffb36b", "#c9a7ff", "#7ff0ec")
COLOR_RE = re.compile(r"^#[0-9a-f]{6}$")

# whisper models (ggml), the manifest's "whisper_models" names them by file.
MODELS = {
    "base.en": {"file": "ggml-base.en.bin", "label": "Fast (English)", "size": 147964211, "english": True},
    "small.en": {"file": "ggml-small.en.bin", "label": "Accurate (English)", "size": 487614201, "english": True},
    "base": {"file": "ggml-base.bin", "label": "Fast (any language)", "size": 147951465, "english": False},
    "small": {"file": "ggml-small.bin", "label": "Accurate (any language)", "size": 487601967, "english": False},
}
DEFAULT_MODEL = "base.en"
# Voice activity detection: whisper skips what isn't speech (and doesn't
# make up words for the game's noise).
VAD_MODEL = "ggml-silero-v5.1.2.bin"
VAD_SIZE = 885098

# The caption fonts, in the whisper archive's fonts/ folder (unmodified Google
# Fonts files): the page draws its preview with the same files, at the
# export's size, so the two match. weight: what the page asks for (CSS
# font-weight - a variable font's Weight axis); axes: what Pillow sets, by
# axis name - "auto" as the browser does for an optical size axis: the
# font's size in pixels, within the axis's range.
FONTS = {
    "nunito": {"label": "Nunito (rounded)", "file": "Nunito[wght].ttf", "weight": 900, "axes": {"Weight": 900}},
    "inter": {"label": "Inter", "file": "Inter[opsz,wght].ttf", "weight": 800,
              "axes": {"Weight": 800, "Optical size": "auto"}},
    "montserrat": {"label": "Montserrat", "file": "Montserrat[wght].ttf", "weight": 800, "axes": {"Weight": 800}},
    "atkinson": {"label": "Atkinson Hyperlegible", "file": "AtkinsonHyperlegible-Bold.ttf", "weight": 700, "axes": {}},
    "bangers": {"label": "Bangers", "file": "Bangers-Regular.ttf", "weight": 400, "axes": {}},
    "noto": {"label": "Noto Sans (most languages)", "file": "NotoSans[wdth,wght].ttf", "weight": 700,
             "axes": {"Weight": 700, "Width": 100}},
}
DEFAULT_FONT = "nunito"
POSITIONS = ("bottom", "top")
# The outline: a darker shade of each line's own colour, or black.
OUTLINE_COLORS = ("shade", "black")
DEFAULT_STYLE = {"font": DEFAULT_FONT, "size": 1.3, "position": "bottom", "outline": True, "outline_color": "shade",
                 "background": False}
MIN_SIZE, MAX_SIZE = 0.5, 2.5

# Layout, in fractions of the frame's height (the page's preview uses the same).
TEXT_OF_HEIGHT = 0.05  # the font size at size 1
LINE_SPACING = 1.25
MARGIN_OF_HEIGHT = 0.06  # from the top or bottom edge
WIDTH_OF_FRAME = 0.86  # a line wraps past this much of the frame's width
OUTLINE_OF_TEXT = 0.08
OUTLINE_SHADE = 0.3  # the shade's channels: the text's times this
PAD_OF_TEXT = 0.3  # the background box around each line
BACKGROUND = (0, 0, 0, 170)
OUTLINE_COLOR = (0, 0, 0, 255)

# Lines that aren't speech: whisper's [BLANK_AUDIO], (music), [Laughs]...
NOT_SPEECH_RE = re.compile(r"^\s*[\[(\*][^\])\*]*[\])\*]\s*$")
PROGRESS_RE = re.compile(r"progress\s*=\s*(\d+)%")

_SYSTEM = platform.system()


class CaptionError(Exception):
    pass


class Cancelled(Exception):
    pass


def _no_window_kwargs():
    return {"creationflags": 0x08000000} if _SYSTEM == "Windows" else {}


# ---------------------------------------------------------------------------
# Where things are
# ---------------------------------------------------------------------------

PLATFORM_DIRS = {"Windows": "Windows", "Linux": "Linux"}  # obs_install's layouts


def supported(system=None):
    """Whether captions can be made here: ClipEm builds whisper for these."""
    return (system or _SYSTEM) in PLATFORM_DIRS


def whisper_dir(system=None):
    return os.path.join(APP_DIR, PLATFORM_DIRS.get(system or _SYSTEM, "unsupported"), "whisper")


def whisper_exe(system=None):
    system = system or _SYSTEM
    return os.path.join(whisper_dir(system), "bin", "whisper-cli.exe" if system == "Windows" else "whisper-cli")


def fonts_dir(system=None):
    return os.path.join(whisper_dir(system), "fonts")


def models_dir():
    return os.path.join(APP_DIR, "whisper-models")


def model_path(name):
    return os.path.join(models_dir(), MODELS[name]["file"])


def vad_path():
    return os.path.join(models_dir(), VAD_MODEL)


def font_path(font_id, directory=None):
    return os.path.join(directory or fonts_dir(), FONTS[font_id if font_id in FONTS else DEFAULT_FONT]["file"])


def whisper_installed(system=None):
    return os.path.isfile(whisper_exe(system)) and os.path.isdir(fonts_dir(system))


def model_installed(name):
    return name in MODELS and os.path.isfile(model_path(name))


def status_info(system=None):
    """What the page needs to offer captions: whether they can be made, and
    which downloads each model still needs (in bytes)."""
    return {"supported": supported(system), "installed": whisper_installed(system),
            "models": [{"id": name, "label": model["label"], "english": model["english"],
                        "installed": model_installed(name), "size": model["size"]}
                       for name, model in MODELS.items()],
            "default_model": DEFAULT_MODEL, "vad_installed": os.path.isfile(vad_path()),
            "fonts": [{"id": font_id, "label": font["label"], "weight": font["weight"]}
                      for font_id, font in FONTS.items()],
            "colors": list(COLORS), "style": dict(DEFAULT_STYLE),
            "layout": {"text": TEXT_OF_HEIGHT, "line_spacing": LINE_SPACING, "margin": MARGIN_OF_HEIGHT,
                       "width": WIDTH_OF_FRAME, "outline": OUTLINE_OF_TEXT, "pad": PAD_OF_TEXT,
                       "shade": OUTLINE_SHADE}}


# ---------------------------------------------------------------------------
# Installing (on first use)
# ---------------------------------------------------------------------------

def _platform_key(system):
    return "windows" if system == "Windows" else "linux"


def install_whisper(manifest, download, system=None, log=print):
    """Downloads the manifest's whisper archive (whisper/bin/whisper-cli and
    whisper/fonts/) and swaps it in for any older one.
    download(url, path, sha256, progress) is updater.download_file."""
    import updater  # Installer/

    system = system or _SYSTEM
    entry = updater.manifest_entry(manifest, _platform_key(system), "whisper")
    dest = whisper_dir(system)
    parent = os.path.dirname(dest)
    staging, backup = os.path.join(parent, ".whisper.update-staging"), os.path.join(parent, ".whisper.update-backup")
    archive = os.path.join(parent, "whisper-download" + (".zip" if entry["url"].endswith(".zip") else ".tar.gz"))
    os.makedirs(parent, exist_ok=True)
    for leftover in (staging, backup):
        shutil.rmtree(leftover, ignore_errors=True)
    os.makedirs(staging)
    try:
        log(f"Downloading {entry['url']} ...")
        download(entry["url"], archive, entry["sha256"], None)
        if archive.endswith(".zip"):
            import zipfile

            with zipfile.ZipFile(archive) as zf:
                updater.validate_zip(zf, root="whisper")
                zf.extractall(staging)
        else:
            import obs_install

            obs_install._extract(archive, staging)
        unexpected = sorted(set(os.listdir(staging)) - {"whisper"})
        exe = os.path.join(staging, os.path.relpath(whisper_exe(system), parent))
        if unexpected or not os.path.isfile(exe):
            raise CaptionError("the downloaded whisper package isn't what was expected")
        if system != "Windows":
            os.chmod(exe, 0o755)
        if os.path.lexists(dest):
            os.replace(dest, backup)
        try:
            os.replace(os.path.join(staging, "whisper"), dest)
        except OSError:
            if os.path.lexists(backup):
                os.replace(backup, dest)
            raise
    finally:
        if os.path.exists(archive):
            os.remove(archive)
        for leftover in (staging, backup):
            shutil.rmtree(leftover, ignore_errors=True)
    return entry


def install_model(manifest, file_name, download, progress=None):
    """Downloads one of the manifest's "whisper_models" into models_dir()."""
    entry = (manifest.get("whisper_models") or {}).get(file_name)
    if not entry or "url" not in entry or "sha256" not in entry:
        raise CaptionError(f"The install manifest has no whisper model {file_name}.")
    os.makedirs(models_dir(), exist_ok=True)
    target = os.path.join(models_dir(), file_name)
    partial = target + ".part"
    try:
        download(entry["url"], partial, entry["sha256"], progress)
        os.replace(partial, target)
    finally:
        if os.path.exists(partial):
            os.remove(partial)
    return target


# ---------------------------------------------------------------------------
# Transcribing
# ---------------------------------------------------------------------------

def threads(count=None):
    count = count or os.cpu_count() or 2
    return max(1, min(MAX_THREADS, count // 2))


def extract_command(ffmpeg, source, index, out_raw):
    """One audio track as 16 kHz mono 16-bit PCM, for whisper."""
    return [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-i", source, "-map", f"0:a:{index}",
            "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", "-f", "s16le", out_raw]


def raw_to_wav(raw_path, wav_path):
    """Wraps raw PCM in a WAV header (ClipEm's ffmpeg has no wav muxer)."""
    with open(raw_path, "rb") as raw, wave.open(wav_path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        while chunk := raw.read(1024 * 1024):
            out.writeframes(chunk)


def language_of(model, language=None):
    """whisper's -l: English models only know English; the others take the
    page's choice (a two-letter code) or detect it."""
    if MODELS[model]["english"]:
        return "en"
    return language if isinstance(language, str) and re.fullmatch(r"[a-z]{2,3}", language) else "auto"


def whisper_command(exe, model_file, wav_path, out_base, language, vad_file=None, thread_count=None):
    cmd = [exe, "-m", model_file, "-f", wav_path, "-ojf", "-of", out_base, "-l", language,
           "-ml", str(MAX_LINE_CHARS), "-sow", "-sns", "-pp", "-t", str(thread_count or threads())]
    if vad_file:
        cmd += ["--vad", "-vm", vad_file]
    return cmd


def parse_progress(line):
    """whisper's progress (0-1) from a line it printed, or None."""
    match = PROGRESS_RE.search(line)
    return min(100, int(match.group(1))) / 100 if match else None


def clean_text(text):
    """A caption's text on one line, or "" if it's no speech."""
    if not isinstance(text, str):
        return ""
    text = " ".join(text.split())[:MAX_TEXT]
    return "" if not text or NOT_SPEECH_RE.match(text) else text


# whisper.cpp maps segment times back to the source, but token times
# still refer to the audio with silence removed. Keep both clocks.
VAD_SPAN = re.compile(r"vad_segment_info: orig_start: (\d+\.\d+), orig_end: (\d+\.\d+), "
                      r"vad_start: (\d+\.\d+), vad_end: (\d+\.\d+)")


def speech_windows(spans):
    windows = []
    for start, end, compressed_start, compressed_end in spans:
        if windows and start - windows[-1][1] < 0.55:
            start, _, compressed_start, _ = windows.pop()
        windows.append((start, end, compressed_start, compressed_end))
    return windows


def split_words(segment, windows, words):
    if len(windows) == 1:
        return [words]
    parts = [""] * len(windows)
    index = 0
    for token in segment.get("tokens") or []:
        text = token.get("text", "")
        if text.startswith("[_") and text.endswith("]"):
            continue
        offsets = token.get("offsets", {})
        # Whisper can emit several tokens for one word. Keep continuations
        # and closing punctuation beside the preceding token.
        boundary = parts[index][-1:] + text[:1]
        continuation = len(boundary) == 2 and boundary.isascii() and boundary.isalnum()
        if not continuation and text.strip() and text.strip()[0] not in ",.!?;:。！？、，":
            midpoint = (offsets.get("from", 0) + offsets.get("to", 0)) / 2000
            while index + 1 < len(windows) and midpoint >= (windows[index][3] + windows[index + 1][2]) / 2:
                index += 1
        parts[index] += text
    if not any(parts):
        longest = max(range(len(windows)), key=lambda i: windows[i][1] - windows[i][0])
        parts[longest] = words
    return [clean_text(part) for part in parts]


def parse_transcript(text, shift=0.0, spans=()):
    """Split generated cues at detected pauses before applying the track offset."""
    try:
        segments = json.loads(text).get("transcription") or []
    except (ValueError, AttributeError) as exc:
        raise CaptionError(f"whisper's transcript couldn't be read: {exc}") from exc
    cues = []
    windows = speech_windows(spans)
    first = 0
    for segment in segments:
        try:
            start = segment["offsets"]["from"] / 1000
            end = segment["offsets"]["to"] / 1000
        except (KeyError, TypeError):
            continue
        words = clean_text(segment.get("text"))
        if not words or end <= start:
            continue
        while first < len(windows) and windows[first][1] <= start:
            first += 1
        last = first
        while last < len(windows) and windows[last][0] < end:
            last += 1
        active = windows[first:last] if windows else [(start, end, 0, 0)]
        if not active:
            continue
        for window, part in zip(active, split_words(segment, active, words), strict=True):
            left = round(max(0.0, max(start, window[0]) + shift), 3)
            right = round(min(end, window[1]) + shift, 3)
            if part and right > left:
                cues.append({"start": left, "end": right, "text": part})
    return cues


def track_shift(project, index):
    """Where a track's second 0 is on the timeline: the clip's start plus
    the track's own offset."""
    offset = next((t.get("offset") or 0.0 for t in project.get("tracks") or [] if t.get("index") == index), 0.0)
    return (project.get("clip_start") or 0.0) + offset


class CaptionJob:
    """Makes captions in a background thread: downloads what's missing,
    then transcribes each track in turn. status: {"state": idle|running|
    done|error|cancelled, "message", "progress" 0-1, "result"} - result,
    once done: {"model", "tracks": [{"track", "cues"}]}."""

    def __init__(self, popen=subprocess.Popen, log=None):
        self._popen = popen
        self._log = log or (lambda message: None)
        self._lock = threading.Lock()
        self._proc = None
        self._thread = None
        self._closed = False
        self._cancel = False
        self.status = {"state": "idle", "message": "", "progress": 0.0, "result": None}

    def running(self):
        return self.status["state"] == "running"

    def start(self, work):
        """work(job) does it all, through job.report/job.run. False if busy."""
        with self._lock:
            if self._closed or self.running():
                return False
            self._cancel = False
            self.status = {"state": "running", "message": "Starting...", "progress": 0.0, "result": None}
            self._thread = threading.Thread(target=self._run, args=(work,), daemon=True)
            self._thread.start()
        return True

    def cancel(self):
        with self._lock:
            self._cancel = True
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()

    def shutdown(self, timeout=3):
        """Stop accepting jobs, reap the child and allow the worker to remove its files."""
        with self._lock:
            self._closed = True
        self.cancel()
        if self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive():
                with self._lock:
                    if self._proc and self._proc.poll() is None:
                        self._proc.kill()
                self._thread.join(1)

    def check(self):
        if self._cancel:
            raise Cancelled()

    def report(self, message, progress):
        self.check()
        self.status = dict(self.status, message=message, progress=round(max(0.0, min(1.0, progress)), 3))

    def run(self, cmd, on_line=None):
        """Runs a command (cancellable); on_line(each line of its output)."""
        with self._lock:
            self.check()
            self._proc = self._popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     text=True, errors="replace", **_no_window_kwargs())
        proc = self._proc
        tail = []
        try:
            for line in proc.stdout:
                tail = (tail + [line.rstrip()])[-20:]
                if on_line:
                    on_line(line)
            code = proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()
            with self._lock:
                self._proc = None
        self.check()
        if code != 0:
            name = os.path.basename(cmd[0])
            raise CaptionError(f"{name} failed ({code}): " + " | ".join(line for line in tail if line)[-400:])

    def _run(self, work):
        try:
            result = work(self)
            self.check()
            self.status = {"state": "done", "message": "Captions made.", "progress": 1.0, "result": result}
        except Cancelled:
            self.status = {"state": "cancelled", "message": "Cancelled.", "progress": 0.0, "result": None}
        except Exception as exc:
            self._log(f"Captions failed: {exc}")
            self.status = {"state": "error", "message": str(exc), "progress": 0.0, "result": None}


def transcribe(job, ffmpeg, source, indexes, project, model, work_dir, language=None, manifest_fn=None,
               download=None, titles=None):
    """The work of one CaptionJob: cues for each track in `indexes`."""
    if model not in MODELS:
        raise CaptionError(f"Unknown model {model}")
    needed = []
    if not whisper_installed():
        needed.append(("whisper", None))
    if not model_installed(model):
        needed.append(("model", MODELS[model]["file"]))
    if not os.path.isfile(vad_path()):
        needed.append(("model", VAD_MODEL))
    if needed:
        job.report("Getting the caption files...", 0.0)
        manifest = manifest_fn()
        for kind, name in needed:
            job.check()
            if kind == "whisper":
                job.report("Downloading the speech-to-text program...", 0.0)
                install_whisper(manifest, download, log=lambda message: None)
            else:
                label = "voice detection" if name == VAD_MODEL else MODELS[model]["label"].lower()
                size = VAD_SIZE if name == VAD_MODEL else MODELS[model]["size"]

                def progress(done, total, label=label, size=size):
                    job.report(f"Downloading the {label} model ({done // 1_000_000} of "
                               f"{(total or size) // 1_000_000} MB)...", done / (total or size))

                install_model(manifest, name, download, progress)
    os.makedirs(work_dir, exist_ok=True)
    language = language_of(model, language)
    result = []
    for number, index in enumerate(indexes):
        name = (titles or {}).get(index) or f"track {index + 1}"
        base = os.path.join(work_dir, f"track-{index}")
        raw, wav = base + ".pcm", base + ".wav"
        try:
            job.report(f"Reading {name}...", number / len(indexes))
            job.run(extract_command(ffmpeg, source, index, raw))
            raw_to_wav(raw, wav)
            os.remove(raw)

            spans = []

            def on_line(line, number=number, name=name, spans=spans):
                match = VAD_SPAN.search(line)
                if match:
                    spans.append(tuple(map(float, match.groups())))
                done = parse_progress(line)
                if done is not None:
                    job.report(f"Listening to {name}... {round(done * 100)}%", (number + done) / len(indexes))

            job.report(f"Listening to {name}...", number / len(indexes))
            job.run(whisper_command(whisper_exe(), model_path(model), wav, base, language, vad_path()), on_line)
            with open(base + ".json", encoding="utf-8", errors="replace") as transcript:
                cues = parse_transcript(transcript.read(), track_shift(project, index), spans)
            result.append({"track": index, "cues": cues})
        finally:
            for path in (raw, wav, base + ".json"):
                if os.path.exists(path):
                    os.remove(path)
    return {"model": model, "tracks": result}


# ---------------------------------------------------------------------------
# The project's captions
# ---------------------------------------------------------------------------

def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def default_color(position):
    return COLORS[position % len(COLORS)]


def normalize_style(style):
    style = style if isinstance(style, dict) else {}
    size = _number(style.get("size"))
    point = {}
    if _number(style.get("x")) is not None and _number(style.get("y")) is not None:
        point = {axis: min(1, max(0, style[axis])) for axis in ("x", "y")}
    return {**point, "font": style.get("font") if style.get("font") in FONTS else DEFAULT_FONT,
            "size": round(min(MAX_SIZE, max(MIN_SIZE, size)), 2) if size is not None else DEFAULT_STYLE["size"],
            "position": style.get("position") if style.get("position") in POSITIONS else DEFAULT_STYLE["position"],
            "outline": bool(style.get("outline", DEFAULT_STYLE["outline"])),
            "outline_color": style.get("outline_color") if style.get("outline_color") in OUTLINE_COLORS
            else DEFAULT_STYLE["outline_color"],
            "background": bool(style.get("background", DEFAULT_STYLE["background"]))}


def normalize_captions(captions, track_count, duration):
    """A clean copy of a project's captions (see the module's docstring),
    for a clip with `track_count` audio tracks and a timeline `duration`
    seconds long - or None for none."""
    if not isinstance(captions, dict):
        return None
    tracks, seen = [], set()
    for given in captions.get("tracks") or []:
        if not isinstance(given, dict) or len(tracks) >= MAX_TRACKS:
            continue
        index = given.get("track")
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < track_count or index in seen:
            continue
        seen.add(index)
        cues = []
        for cue in given.get("cues") or []:
            if not isinstance(cue, dict):
                continue
            text, start, end = clean_text(cue.get("text")), _number(cue.get("start")), _number(cue.get("end"))
            if not text or start is None or end is None:
                continue
            start, end = max(0.0, start), min(duration, end)
            if end - start >= MIN_CUE_SECONDS:
                cues.append({"start": round(start, 3), "end": round(end, 3), "text": text})
        cues.sort(key=lambda cue: (cue["start"], cue["end"]))
        color = given.get("color").lower() if isinstance(given.get("color"), str) else ""
        tracks.append({"track": index, "color": color if COLOR_RE.match(color) else default_color(len(tracks)),
                       "shown": bool(given.get("shown", True)), "cues": cues[:MAX_CUES]})
    return {"shown": bool(captions.get("shown", True)), "echoes": bool(captions.get("echoes", False)),
            "style": normalize_style(captions.get("style")), "tracks": tracks}


def _words(text):
    return " ".join(re.findall(r"[\w']+", text.lower()))


def similarity(a, b):
    """1 - the edit distance between two texts' words over the longer's
    length: 1 for the same words. captions.js's similarity() is the same."""
    a, b = _words(a), _words(b)
    if not a and not b:
        return 1.0
    previous = list(range(len(b) + 1))
    for i, char in enumerate(a, start=1):
        current = [i]
        for j, other in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (char != other)))
        previous = current
    return 1 - previous[-1] / max(len(a), len(b))


def is_echo(cue, other):
    """Whether two cues on different tracks are the same words at the same time."""
    overlap = min(cue["end"], other["end"]) - max(cue["start"], other["start"])
    shorter = min(cue["end"] - cue["start"], other["end"] - other["start"])
    if shorter <= 0 or overlap < ECHO_OVERLAP * shorter:
        return False
    return similarity(cue["text"], other["text"]) >= ECHO_SIMILARITY


def shown_cues(captions, mic_index=MIC_INDEX):
    """[(position, track, cue)] of every caption to show, the Mic's echoes of
    the other tracks left out (unless the captions keep them). position: the
    track's place in the list - lines stack in that order."""
    if not captions or not captions.get("shown"):
        return []
    tracks = [(position, track) for position, track in enumerate(captions["tracks"]) if track["shown"]]
    others = [cue for _position, track in tracks if track["track"] != mic_index for cue in track["cues"]]
    found = []
    for position, track in tracks:
        for cue in track["cues"]:
            if (track["track"] == mic_index and not captions.get("echoes")
                    and any(is_echo(cue, other) for other in others)):
                continue
            found.append((position, track, cue))
    return found


def groups(captions, span=None, mic_index=MIC_INDEX):
    """[{"start", "end", "lines": [{"text", "color"}]}]: what's on screen,
    from one change to the next, within span (start, end) of the timeline."""
    cues = shown_cues(captions, mic_index)
    low, high = span if span else (0.0, math.inf)
    times = sorted({t for _p, _t, cue in cues for t in (cue["start"], cue["end"]) if low <= t <= high}
                   | ({low} if span else set()) | ({high} if span else set()))
    found = []
    for start, end in zip(times, times[1:], strict=False):
        middle = (start + end) / 2
        lines = [{"text": cue["text"], "color": track["color"]}
                 for _position, track, cue in sorted(cues, key=lambda c: (c[0], c[2]["start"]))
                 if cue["start"] <= middle < cue["end"]]
        if not lines:
            continue
        if found and found[-1]["end"] == start and found[-1]["lines"] == lines:
            found[-1]["end"] = end
        else:
            found.append({"start": start, "end": end, "lines": lines})
    return found


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------

_font_cache = {}


def load_font(font_id, size_px, directory=None):
    from PIL import ImageFont

    path = font_path(font_id, directory)
    key = (path, size_px)
    if key not in _font_cache:
        font = ImageFont.truetype(path, size_px)
        axes = FONTS.get(font_id, FONTS[DEFAULT_FONT])["axes"]
        if axes:
            values = []
            for axis in font.get_variation_axes():
                name = axis["name"] if isinstance(axis["name"], str) else axis["name"].decode()
                value = axes.get(name, axis["default"])
                values.append(min(axis["maximum"], max(axis["minimum"], size_px)) if value == "auto" else value)
            font.set_variation_by_axes(values)
        _font_cache[key] = font
    return _font_cache[key]


def wrap(text, font, max_width):
    """The text in lines no wider than max_width (a word longer than that
    gets a line of its own)."""
    lines, line = [], ""
    for word in text.split():
        candidate = f"{line} {word}" if line else word
        if line and font.getlength(candidate) > max_width:
            lines.append(line)
            line = word
        else:
            line = candidate
    return lines + ([line] if line else [])


def metrics(frame_h, style):
    """(font size px, line height px, outline px, pad px) for a frame this tall."""
    size = max(8, round(frame_h * TEXT_OF_HEIGHT * style["size"]))
    return size, round(size * LINE_SPACING), max(1, round(size * OUTLINE_OF_TEXT)) if style["outline"] else 0, \
        round(size * PAD_OF_TEXT)


def layout(lines, frame_w, frame_h, style, directory=None):
    """[(text, color)] rows of a group after wrapping, and its height in px."""
    size, line_h, _outline, pad = metrics(frame_h, style)
    font = load_font(style["font"], size, directory)
    rows = [(row, line["color"]) for line in lines for row in wrap(line["text"], font, frame_w * WIDTH_OF_FRAME)]
    return rows, len(rows) * line_h + 2 * pad


def _rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)) + (255,)


def outline_rgb(color, style):
    """The outline around a line in `color`: a darker shade of it, or black.
    captions.js's outlineColor() is the same."""
    if style.get("outline_color") == "black":
        return OUTLINE_COLOR
    return tuple(round(channel * OUTLINE_SHADE) for channel in _rgb(color)[:3]) + (255,)


def render_group(rows, frame_w, band_h, frame_h, style, directory=None):
    """A transparent frame_w x band_h picture of the rows, against the band's
    bottom (or top, for captions at the top)."""
    from PIL import Image, ImageDraw

    size, line_h, outline, pad = metrics(frame_h, style)
    font = load_font(style["font"], size, directory)
    image = Image.new("RGBA", (frame_w, band_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    top = pad if style["position"] == "top" else band_h - pad - len(rows) * line_h
    if "y" in style:
        top = pad + round((band_h - 2 * pad - len(rows) * line_h) * style["y"])
    width_max = max((font.getlength(text) for text, _ in rows), default=0) + 2 * pad
    center = frame_w / 2 + (style.get("x", 0.5) - 0.5) * max(0, frame_w - width_max)
    for number, (text, color) in enumerate(rows):
        middle = top + number * line_h + line_h / 2
        if style["background"]:
            width = font.getlength(text)
            draw.rectangle([center - width / 2 - pad, middle - line_h / 2,
                            center + width / 2 + pad, middle + line_h / 2], fill=BACKGROUND)
        draw.text((center, middle), text, font=font, fill=_rgb(color), anchor="mm",
                  stroke_width=outline, stroke_fill=outline_rgb(color, style))
    return image


def _link(source, target):
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def render_frames(captions, frame_w, frame_h, span, out_dir, directory=None, fps=CAPTION_FPS, mic_index=MIC_INDEX):
    """Draws the captions shown within span (start, end) of the timeline as
    %06d.png in out_dir at `fps`, one picture per change, linked for each
    frame it's up. Returns {"pattern", "fps", "start", "x", "y"} for
    clip_edit's "caption_frames" (x/y in the frame given) - None if there's
    nothing to show."""
    found = groups(captions, span, mic_index)
    if not found:
        return None
    style = captions["style"]
    laid = [layout(group["lines"], frame_w, frame_h, style, directory) for group in found]
    band_h = min(frame_h, max(height for _rows, height in laid))
    band_h += band_h % 2
    os.makedirs(out_dir, exist_ok=True)
    pictures = []
    for number, (rows, _height) in enumerate(laid):
        path = os.path.join(out_dir, f"group-{number}.png")
        render_group(rows, frame_w, band_h, frame_h, style, directory).save(path, optimize=False, compress_level=1)
        pictures.append(path)
    from PIL import Image

    blank = os.path.join(out_dir, "blank.png")
    Image.new("RGBA", (frame_w, band_h), (0, 0, 0, 0)).save(blank)
    start = math.floor(found[0]["start"] * fps) / fps
    count = max(1, math.ceil((found[-1]["end"] - start) * fps))
    current = 0
    for frame in range(count):
        middle = start + (frame + 0.5) / fps
        while current < len(found) and found[current]["end"] <= middle:
            current += 1
        inside = current < len(found) and found[current]["start"] <= middle
        _link(pictures[current] if inside else blank, os.path.join(out_dir, f"{frame:06d}.png"))
    margin = round(frame_h * MARGIN_OF_HEIGHT)
    top = margin if style["position"] == "top" else frame_h - margin - band_h
    if "y" in style:
        top = round((frame_h - band_h) * style["y"])
    return {"pattern": os.path.join(out_dir, "%06d.png"), "fps": fps, "start": round(start, 3), "x": 0,
            "y": max(0, top)}


# ---------------------------------------------------------------------------
# Subtitles file
# ---------------------------------------------------------------------------

def output_spans(start, end, keep):
    """[(start, end)] in the export's own time (after cuts) of a timeline span."""
    spans, before = [], 0.0
    for keep_start, keep_end in keep:
        low, high = max(start, keep_start), min(end, keep_end)
        if high - low > 0.01:
            spans.append((before + low - keep_start, before + high - keep_start))
        before += keep_end - keep_start
    return spans


def _srt_time(seconds):
    millis = round(seconds * 1000)
    return f"{millis // 3_600_000:02d}:{millis // 60_000 % 60:02d}:{millis // 1000 % 60:02d},{millis % 1000:03d}"


def srt_text(captions, keep, mic_index=MIC_INDEX):
    """The captions as an .srt for the export (its times, after cuts), each
    line in its track's colour."""
    entries = []
    for group in groups(captions, (keep[0][0], keep[-1][1]) if keep else None, mic_index):
        text = "\n".join(f'<font color="{line["color"]}">{line["text"]}</font>' for line in group["lines"])
        for start, end in output_spans(group["start"], group["end"], keep):
            entries.append((start, end, text))
    return "".join(f"{number}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n\n"
                   for number, (start, end, text) in enumerate(entries, start=1))
