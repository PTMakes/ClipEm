"""The input overlay's recording: which of the allowed keys, mouse buttons and
controller buttons and sticks were pressed, while the replay buffer runs -
kept in memory for as long as the replay buffer is, and written next to a
clip ("<clip>-inputs.json", InputSaver) only when one is saved, for just
that save. The clip editor shows it over the clip (key_overlay.py).

It must never be a keylogger, so:

- It's off unless Settings > Input Overlay's "Record" is on, and only runs
  while the replay buffer does. Nothing runs otherwise - no thread, no hook.
- It can only see the allowed keys: on Windows it asks GetAsyncKeyState
  about each of them and nothing else (no hook that sees every key); on
  Linux the clipem-keys helper (Dev/input-helper/main.c) only reports the
  keys in the root-owned /etc/clipem/keys.allow - not even ClipEm can widen
  that without the admin password.
- What it keeps is key IDs ("W", "Space") and when they went down and up -
  no characters, no layout, no order of letters typed - and only for the
  replay buffer's length: older presses are dropped as it goes.
- None of it is logged: the log only ever says recording started or stopped.

Controllers (XInput on Windows; on Linux the joystick devices, which the
desktop already lets the logged-in user read) are recorded only with
"Controller" on.

Settings > Input Overlay's "i" (input_privacy.py) explains all this, shows
what's recorded right now and checks these files against the published
release.
"""

import collections
import json
import logging
import os
import struct
import subprocess
import sys
import threading
import time

log = logging.getLogger("tray")

POLL_HZ = 125  # GetAsyncKeyState polling; a tap shorter than 8 ms can be missed
AXIS_MIN_CHANGE = 0.02  # stick and trigger positions: smaller moves aren't kept
AXIS_MAX_HZ = 60
DEADZONE = 0.12  # a stick at rest reads a little off-centre
MARGIN_SECONDS = 2.0  # kept past the replay buffer's length, for the save's own latency
SETTINGS_CHECK_SECONDS = 2.0
MAX_KEYS = 64  # the Linux helper's own limit too
# The clip ends this long before OBS says it was saved (tray_tracks.EVENT_LATENCY_SECONDS).
EVENT_LATENCY_SECONDS = 0.4
SIDECAR_VERSION = 1
# The recorder's clock. time.monotonic on Windows is GetTickCount64, which
# moves in 15.6 ms steps; perf_counter is exact on both.
CLOCK = time.perf_counter

# Every key the overlay can show: ID -> (label, Windows virtual-key codes,
# Linux evdev codes). Generic Shift/Ctrl/Alt cover both sides.
KEYS = {}
for _n, _letter in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
    KEYS[_letter] = (_letter, (0x41 + _n,), ())
_EVDEV_LETTERS = dict(zip("QWERTYUIOP", range(16, 26), strict=True)) | dict(zip("ASDFGHJKL", range(30, 39), strict=True)) \
    | dict(zip("ZXCVBNM", range(44, 51), strict=True))
for _letter, _code in _EVDEV_LETTERS.items():
    KEYS[_letter] = (_letter, KEYS[_letter][1], (_code,))
for _digit in range(10):
    KEYS[str(_digit)] = (str(_digit), (0x30 + _digit,), (11 if _digit == 0 else _digit + 1,))
for _n in range(1, 13):
    KEYS[f"F{_n}"] = (f"F{_n}", (0x6F + _n,), (58 + _n if _n <= 10 else 76 + _n,))
KEYS.update({
    "Space": ("Space", (0x20,), (57,)),
    "Shift": ("Shift", (0x10,), (42, 54)),
    "Ctrl": ("Ctrl", (0x11,), (29, 97)),
    "Alt": ("Alt", (0x12,), (56, 100)),
    "Tab": ("Tab", (0x09,), (15,)),
    "CapsLock": ("Caps", (0x14,), (58,)),
    "Enter": ("Enter", (0x0D,), (28,)),
    "Esc": ("Esc", (0x1B,), (1,)),
    "Backspace": ("Bksp", (0x08,), (14,)),
    "Grave": ("~", (0xC0,), (41,)),
    "Up": ("↑", (0x26,), (103,)),
    "Down": ("↓", (0x28,), (108,)),
    "Left": ("←", (0x25,), (105,)),
    "Right": ("→", (0x27,), (106,)),
    "Mouse1": ("LMB", (0x01,), (0x110,)),
    "Mouse2": ("RMB", (0x02,), (0x111,)),
    "Mouse3": ("MMB", (0x04,), (0x112,)),
    "Mouse4": ("M4", (0x05,), (0x113,)),
    "Mouse5": ("M5", (0x06,), (0x114,)),
})
del _n, _letter, _digit, _code

PAD_BUTTONS = ("A", "B", "X", "Y", "LB", "RB", "Back", "Start", "LS", "RS", "DUp", "DDown", "DLeft", "DRight")
PAD_AXES = ("LX", "LY", "RX", "RY", "LT", "RT")  # sticks -1..1 (up is +), triggers 0..1

# Settings > Input Overlay's presets: the keys each one allows.
PRESETS = {
    "wasd": ["W", "A", "S", "D", "Space", "Shift", "Ctrl", "Mouse1", "Mouse2"],
    "fps": ["W", "A", "S", "D", "Space", "Shift", "Ctrl", "R", "E", "Q", "F", "G", "1", "2", "3", "4",
            "Mouse1", "Mouse2", "Mouse3"],
    "moba": ["Q", "W", "E", "R", "D", "F", "1", "2", "3", "4", "B", "Tab", "Mouse1", "Mouse2"],
    "mouse": ["Mouse1", "Mouse2", "Mouse3", "Mouse4", "Mouse5"],
    "arrows": ["Up", "Down", "Left", "Right", "Space"],
    "racing": ["Up", "Down", "Left", "Right", "W", "A", "S", "D", "Space"],
}
DEFAULT_SETTINGS = {
    "record": False, "auto_show": True, "keys": list(PRESETS["wasd"]), "controller": False,
    # The overlay drawn: an input_overlays.py id - a preset's, or the user's own .json.
    "overlay": "preset:wasd", "position": "bottom-left", "scale": 1.0, "opacity": 0.85,
}
POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right")
# Before overlays were .json files, Settings chose one of three layouts.
OLD_LAYOUTS = {"controller": "preset:controller", "racing": "preset:racing"}
OVERLAY_ID_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 _.()+-")


def clean_keys(keys):
    """The known key IDs of keys, each once, at most MAX_KEYS."""
    found = []
    for key in keys if isinstance(keys, list) else []:
        if isinstance(key, str) and key in KEYS and key not in found:
            found.append(key)
    return found[:MAX_KEYS]


def clean_overlay_id(value):
    """"preset:<name>" or "user:<name>" (input_overlays.ID_RE), else None."""
    if not isinstance(value, str) or ":" not in value or len(value) > 72:
        return None
    where, _, name = value.partition(":")
    if where not in ("preset", "user") or not name or not set(name) <= OVERLAY_ID_CHARS or name[0] in " .-_()+":
        return None
    return value


def normalize_settings(saved):
    """run_config.json input_overlay, with defaults for anything missing or wrong."""
    settings = json.loads(json.dumps(DEFAULT_SETTINGS))
    if not isinstance(saved, dict):
        return settings
    for key in ("record", "auto_show", "controller"):
        if isinstance(saved.get(key), bool):
            settings[key] = saved[key]
    if "keys" in saved:
        settings["keys"] = clean_keys(saved["keys"])
    overlay = clean_overlay_id(saved.get("overlay"))
    if overlay:
        settings["overlay"] = overlay
    elif saved.get("layout") in OLD_LAYOUTS:
        settings["overlay"] = OLD_LAYOUTS[saved["layout"]]
    elif saved.get("layout") == "keys":  # the keys layout showed the allowed keys: the preset that has them
        settings["overlay"] = next((f"preset:{name}" for name, keys in PRESETS.items()
                                    if name != "racing" and keys == settings["keys"]), "preset:wasd")
    if saved.get("position") in POSITIONS:
        settings["position"] = saved["position"]
    for key, low, high in (("scale", 0.25, 4.0), ("opacity", 0.1, 1.0)):
        value = saved.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            settings[key] = min(high, max(low, float(value)))
    return settings


def load_settings():
    from clipem_common import load_run_config

    return normalize_settings(load_run_config().get("input_overlay"))


# ---------------------------------------------------------------------------
# Backends: each poll() returns what changed since the last one, as
# ("key", id, down), ("button", id, down) or ("axis", id, value) - with a
# fourth item, how many seconds before the poll it happened, when the
# backend knows (else it's put at the poll's start).
# ---------------------------------------------------------------------------


class WindowsKeys:
    """GetAsyncKeyState, asked about the allowed keys' virtual-key codes only.

    A tap shorter than a poll is caught by its "pressed since the last call"
    bit: it's kept as a press one poll long, ending at the poll. (Another
    program asking GetAsyncKeyState can clear that bit first - then the tap
    is missed, as it would be without it.)"""

    def __init__(self, keys, user32=None):
        if user32 is None:
            import ctypes

            user32 = ctypes.windll.user32
        self._user32 = user32
        self._codes = {key: KEYS[key][1] for key in clean_keys(keys)}
        self._down = dict.fromkeys(self._codes, False)

    def poll(self):
        changes = []
        for key, codes in self._codes.items():
            states = [self._user32.GetAsyncKeyState(code) for code in codes]
            down = any(state & 0x8000 for state in states)
            if down != self._down[key]:
                self._down[key] = down
                changes.append(("key", key, down))
            elif not down and any(state & 0x0001 for state in states):
                changes += [("key", key, True, 1.0 / POLL_HZ), ("key", key, False, 0.0)]
        return changes

    def close(self):
        pass


XINPUT_BUTTONS = {"DUp": 0x0001, "DDown": 0x0002, "DLeft": 0x0004, "DRight": 0x0008, "Start": 0x0010,
                  "Back": 0x0020, "LS": 0x0040, "RS": 0x0080, "LB": 0x0100, "RB": 0x0200,
                  "A": 0x1000, "B": 0x2000, "X": 0x4000, "Y": 0x8000}


def _stick(value):
    value = max(-1.0, value / 32767.0)
    return 0.0 if abs(value) < DEADZONE else value


class AxisFilter:
    """Keeps an axis's changes only when they're big enough and not too
    often - but always its last position, once it's held still, and a
    return to rest."""

    def __init__(self):
        self._kept = {}  # axis: (value, when)
        self._pending = {}  # axis: value not kept yet (too soon after the last)

    def changes(self, values, now):
        self._pending.update({axis: round(value, 3) for axis, value in values.items()})
        out = []
        for axis, value in list(self._pending.items()):
            kept = self._kept.get(axis)
            if kept is None and value == 0:
                del self._pending[axis]  # at rest from the start: nothing to say
                continue
            if kept is not None:
                if value == kept[0] or value != 0 and abs(value - kept[0]) < AXIS_MIN_CHANGE:
                    del self._pending[axis]
                    continue
                if value != 0 and now - kept[1] < 1 / AXIS_MAX_HZ:
                    continue  # later
            del self._pending[axis]
            self._kept[axis] = (value, now)
            out.append(("axis", axis, value))
        return out


class XInputPads:
    """The first connected XInput controller (Xbox, and most others through Steam)."""

    def __init__(self, xinput=None, clock=time.monotonic):
        import ctypes

        class Gamepad(ctypes.Structure):
            _fields_ = [("buttons", ctypes.c_ushort), ("lt", ctypes.c_ubyte), ("rt", ctypes.c_ubyte),
                        ("lx", ctypes.c_short), ("ly", ctypes.c_short), ("rx", ctypes.c_short), ("ry", ctypes.c_short)]

        class State(ctypes.Structure):
            _fields_ = [("packet", ctypes.c_uint), ("pad", Gamepad)]

        self._ctypes = ctypes
        self._state_type = State
        if xinput is None:
            xinput = next((getattr(ctypes.windll, name, None) for name in ("xinput1_4", "xinput1_3", "xinput9_1_0")
                           if _loads(ctypes, name)), None)
        self._xinput = xinput
        self._down = dict.fromkeys(XINPUT_BUTTONS, False)
        self._axes = AxisFilter()
        self._clock = clock
        self._next_scan = 0.0
        self._index = None

    def poll(self):
        if self._xinput is None:
            return []
        state = self._state_type()
        now = self._clock()
        index = self._index
        if index is None:
            if now < self._next_scan:
                return []
            self._next_scan = now + 2.0  # asking about a missing pad is slow
            index = next((i for i in range(4) if self._xinput.XInputGetState(i, self._ctypes.byref(state)) == 0), None)
            if index is None:
                return []
            self._index = index
        if self._xinput.XInputGetState(index, self._ctypes.byref(state)) != 0:
            self._index = None
            return self._release()
        pad = state.pad
        changes = []
        for button, mask in XINPUT_BUTTONS.items():
            down = bool(pad.buttons & mask)
            if down != self._down[button]:
                self._down[button] = down
                changes.append(("button", button, down))
        values = {"LX": _stick(pad.lx), "LY": _stick(pad.ly), "RX": _stick(pad.rx), "RY": _stick(pad.ry),
                  "LT": pad.lt / 255.0, "RT": pad.rt / 255.0}
        return changes + self._axes.changes(values, now)

    def _release(self):
        changes = [("button", button, False) for button, down in self._down.items() if down]
        self._down = dict.fromkeys(XINPUT_BUTTONS, False)
        return changes

    def close(self):
        pass


def _loads(ctypes, name):
    try:
        getattr(ctypes.windll, name)
        return True
    except OSError:
        return False


# Linux evdev: struct input_event is (timeval, type, code, value).
EV_KEY, EV_ABS = 0x01, 0x03
EVDEV_BUTTONS = {0x130: "A", 0x131: "B", 0x133: "Y", 0x134: "X", 0x136: "LB", 0x137: "RB", 0x13A: "Back",
                 0x13B: "Start", 0x13D: "LS", 0x13E: "RS", 0x220: "DUp", 0x221: "DDown", 0x222: "DLeft",
                 0x223: "DRight"}
EVDEV_AXES = {0x00: "LX", 0x01: "LY", 0x03: "RX", 0x04: "RY", 0x02: "LT", 0x05: "RT"}
ABS_HAT0X, ABS_HAT0Y = 0x10, 0x11
_EVENT = struct.Struct("llHHi")


def joystick_devices(udev_dir="/run/udev/data", input_dir="/dev/input"):
    """The /dev/input/event* nodes udev marks as joysticks - which systemd
    lets the logged-in user read anyway (uaccess). Never keyboards."""
    found = []
    try:
        names = sorted(os.listdir(input_dir))
    except OSError:
        return []
    for name in names:
        if not name.startswith("event"):
            continue
        try:
            with open(f"/sys/class/input/{name}/dev", encoding="ascii") as f:
                major, minor = f.read().strip().split(":")
            with open(os.path.join(udev_dir, f"c{major}:{minor}"), encoding="utf-8", errors="replace") as f:
                props = f.read()
        except (OSError, ValueError):
            continue
        if "E:ID_INPUT_JOYSTICK=1" in props and "E:ID_INPUT_KEYBOARD=1" not in props:
            found.append(os.path.join(input_dir, name))
    return found


def _absinfo(fd, axis):
    """(minimum, maximum) of an evdev axis (EVIOCGABS)."""
    import fcntl

    buffer = bytearray(24)
    request = (2 << 30) | (len(buffer) << 16) | (ord("E") << 8) | (0x40 + axis)
    try:
        fcntl.ioctl(fd, request, buffer)
    except OSError:
        return None
    _value, minimum, maximum = struct.unpack("iii", bytes(buffer[:12]))
    return (minimum, maximum) if maximum > minimum else None


class EvdevPads:
    """Linux controllers, read from their joystick event devices on a thread."""

    def __init__(self, devices=joystick_devices, clock=time.monotonic):
        self._devices = devices
        self._clock = clock
        self._queue = collections.deque()
        self._stop = threading.Event()
        self._axes = AxisFilter()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self):
        import select

        open_fds = {}
        ranges = {}
        next_scan = 0.0
        while not self._stop.is_set():
            now = self._clock()
            if now >= next_scan:
                next_scan = now + 5.0
                for path in self._devices():
                    if path in open_fds.values():
                        continue
                    try:
                        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                    except OSError:
                        continue
                    open_fds[fd] = path
                    ranges[fd] = {axis: _absinfo(fd, axis) for axis in EVDEV_AXES}
            if not open_fds:
                self._stop.wait(1.0)
                continue
            try:
                ready, _w, _x = select.select(list(open_fds), [], [], 0.25)
            except OSError:
                ready = []
            for fd in ready:
                try:
                    data = os.read(fd, _EVENT.size * 64)
                except BlockingIOError:
                    continue
                except OSError:  # unplugged
                    os.close(fd)
                    open_fds.pop(fd, None)
                    continue
                for offset in range(0, len(data) - _EVENT.size + 1, _EVENT.size):
                    _sec, _usec, kind, code, value = _EVENT.unpack_from(data, offset)
                    self._queue.append((fd, kind, code, value, ranges.get(fd, {})))
        for fd in open_fds:
            os.close(fd)

    def poll(self):
        changes, axes = [], {}
        while self._queue:
            _fd, kind, code, value, ranges = self._queue.popleft()
            if kind == EV_KEY and code in EVDEV_BUTTONS:
                changes.append(("button", EVDEV_BUTTONS[code], value != 0))
            elif kind == EV_ABS and code in (ABS_HAT0X, ABS_HAT0Y):
                minus, plus = ("DLeft", "DRight") if code == ABS_HAT0X else ("DUp", "DDown")
                changes += [("button", minus, value < 0), ("button", plus, value > 0)]
            elif kind == EV_ABS and code in EVDEV_AXES:
                axis = EVDEV_AXES[code]
                span = ranges.get(code) or ((0, 255) if axis in ("LT", "RT") else (-32768, 32767))
                fraction = (value - span[0]) / (span[1] - span[0])
                if axis in ("LT", "RT"):
                    axes[axis] = fraction
                else:
                    centred = fraction * 2 - 1
                    centred = -centred if axis in ("LY", "RY") else centred  # evdev's down is +
                    axes[axis] = 0.0 if abs(centred) < DEADZONE else centred
        return changes + self._axes.changes(axes, self._clock())

    def close(self):
        self._stop.set()


HELPER_PATH = "/usr/local/libexec/clipem-keys"
ALLOW_PATH = "/etc/clipem/keys.allow"
HELPER_REPLUG_EXIT = 75  # clipem-keys' EXIT_REPLUG: a device was plugged in
HELPER_RESTARTS_A_MINUTE = 6
# A helper that isn't there yet (Settings sets it up after turning recording
# on), won't run, or stopped is looked for again this often.
HELPER_RETRY_SECONDS = 5.0


def allowed_codes(path=ALLOW_PATH):
    """The evdev key codes the Linux helper is allowed to report."""
    try:
        with open(path, encoding="ascii") as f:
            return {int(line) for line in f if line.strip().isdigit()}
    except (OSError, ValueError):
        return set()


def allow_file_text(keys):
    """What /etc/clipem/keys.allow should say for these keys."""
    codes = sorted({code for key in clean_keys(keys) for code in KEYS[key][2]})
    return "# Written by ClipEm Settings > Input Overlay: the only keys clipem-keys reports.\n" + \
        "".join(f"{code}\n" for code in codes)


def _changed_at(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


class LinuxKeys:
    """The clipem-keys helper's reports ("d <code>" / "u <code>"), for the
    allowed keys - which it alone decides, from ALLOW_PATH.

    It's started again whenever it isn't running - not set up yet, stopped
    for a newly plugged-in device, refused or crashed - every
    HELPER_RETRY_SECONDS at most, and when the allow list changes (it reads
    it only as it starts)."""

    def __init__(self, keys, helper=HELPER_PATH, popen=subprocess.Popen, allow_path=ALLOW_PATH,
                 clock=time.monotonic):
        self._by_code = {}
        for key in clean_keys(keys):
            for code in KEYS[key][2]:
                self._by_code[code] = key
        self._held = {key: set() for key in self._by_code.values()}
        self._queue = collections.deque()  # (when it came, line)
        self._proc = None
        self._helper, self._popen, self._allow_path, self._clock = helper, popen, allow_path, clock
        self._restarts = []
        self._next_try = 0.0
        self._allow_seen = None
        self._closed = False
        if self._by_code:
            self._try_start(self._clock())

    def _try_start(self, now):
        self._next_try = now + HELPER_RETRY_SECONDS
        if not os.access(self._helper, os.X_OK):
            return False
        self._allow_seen = _changed_at(self._allow_path)
        try:
            self._proc = self._popen([self._helper], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     stdin=subprocess.DEVNULL, text=True, bufsize=1)
        except OSError as exc:
            log.warning(f"Input overlay: couldn't start {self._helper}: {exc}")
            self._proc = None
            return False
        threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()
        return True

    @property
    def available(self):
        return self._proc is not None and self._proc.poll() is None

    def _read(self, proc):
        try:
            for line in proc.stdout:
                self._queue.append((CLOCK(), line))
        except (OSError, ValueError):
            pass

    def _let_go(self):
        let_go = [("key", key, False) for key, held in self._held.items() if held]
        for held in self._held.values():
            held.clear()
        return let_go

    def _keep_running(self, now=None):
        """Starts the helper again if it isn't running, or if the allow list
        changed under it - keys held then are let go. A helper stopping for
        a plugged-in device (it can't open more once it's dropped its group)
        is started straight away, a few times a minute; otherwise it waits
        HELPER_RETRY_SECONDS."""
        if self._closed or not self._by_code:
            return []
        now = self._clock() if now is None else now
        code = self._proc.poll() if self._proc is not None else None
        running = self._proc is not None and code is None
        if running:
            if _changed_at(self._allow_path) == self._allow_seen:
                return []
            self._proc.terminate()  # a new allow list: the helper reads it only as it starts
            self._proc = None
            code = HELPER_REPLUG_EXIT
        else:
            self._proc = None
        self._restarts = [t for t in self._restarts if now - t < 60]
        if code == HELPER_REPLUG_EXIT:
            if len(self._restarts) >= HELPER_RESTARTS_A_MINUTE and now < self._next_try:
                return self._let_go()
        elif now < self._next_try:
            return self._let_go()
        let_go = self._let_go()
        self._restarts.append(now)
        self._try_start(now)
        return let_go

    def poll(self):
        changes = []
        now = CLOCK()
        while self._queue:
            came, line = self._queue.popleft()
            parts = line.split()
            if len(parts) < 2 or parts[0] not in ("d", "u") or not parts[1].isdigit():
                continue
            key = self._by_code.get(int(parts[1]))
            if key is None:
                continue  # the helper's list has more than Settings' now
            held = self._held[key]
            was = bool(held)
            held.add(int(parts[1])) if parts[0] == "d" else held.discard(int(parts[1]))
            if bool(held) != was:
                changes.append(("key", key, bool(held), max(0.0, now - came)))
        return changes + self._keep_running()

    def close(self):
        self._closed = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()


def default_backends(settings, system=sys.platform):
    """The backends for these settings on this system."""
    backends = []
    if settings["keys"]:
        if system == "win32":
            backends.append(WindowsKeys(settings["keys"]))
        elif system.startswith("linux"):
            backends.append(LinuxKeys(settings["keys"]))
    if settings["controller"]:
        if system == "win32":
            backends.append(XInputPads())
        elif system.startswith("linux"):
            backends.append(EvdevPads())
    return backends


# ---------------------------------------------------------------------------
# The recorder
# ---------------------------------------------------------------------------


class InputRecorder:
    """update(replay_active) from the tray's poll loop starts and stops it;
    snapshot() is the replay buffer's worth of presses."""

    def __init__(self, seconds, settings=load_settings, backends=default_backends, clock=None,
                 supported=lambda: sys.platform == "win32" or sys.platform.startswith("linux")):
        self._seconds = seconds
        self._settings = settings
        self._backends_for = backends
        self._clock = clock or CLOCK
        self._supported = supported
        self._lock = threading.Lock()
        self._events = collections.deque()  # (t, kind, id, value)
        self._before = {}  # (kind, id): value - what was held, or where an axis was, before the oldest event
        self._backends = []
        self._thread = None
        self._stop = threading.Event()
        self._wanted = None  # the settings it's running with
        self._next_check = 0.0
        self._last_active = None
        self.running = False

    def update(self, replay_active):
        """Runs only with the replay buffer on and Settings' Record on."""
        now = self._clock()
        replay_active = bool(replay_active)
        if now < self._next_check and replay_active == self._last_active:
            return  # Settings are read every SETTINGS_CHECK_SECONDS, and when the buffer starts or stops
        self._next_check = now + SETTINGS_CHECK_SECONDS
        self._last_active = replay_active
        try:
            settings = self._settings()
        except Exception:
            settings = normalize_settings(None)
        wanted = settings if replay_active and settings["record"] and self._supported() else None
        key = None if wanted is None else (tuple(wanted["keys"]), wanted["controller"])
        running_key = None if self._wanted is None else (tuple(self._wanted["keys"]), self._wanted["controller"])
        if key == running_key and self.running == (wanted is not None):
            return
        self.stop()
        if wanted is not None:
            self._start(wanted)

    def _start(self, settings):
        try:
            backends = self._backends_for(settings)
        except Exception as exc:
            log.warning(f"Input overlay: couldn't start recording: {exc!r}")
            return
        self._wanted = settings
        self._backends = backends
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop, backends), daemon=True)
        self.running = True
        self._thread.start()
        log.info(f"Input overlay: recording {len(settings['keys'])} allowed keys"
                 f"{' and controllers' if settings['controller'] else ''} while the replay buffer runs.")

    def stop(self):
        if not self.running:
            self._wanted = None
            return
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1)
        for backend in self._backends:
            try:
                backend.close()
            except Exception:
                pass
        self._backends = []
        self._wanted = None
        self.running = False
        with self._lock:
            self._events.clear()  # nothing kept once it's off
            self._before.clear()
        log.info("Input overlay: stopped recording.")

    def _run(self, stop, backends):
        period = 1.0 / POLL_HZ
        while not stop.is_set():
            started = self._clock()
            for backend in backends:
                try:
                    changes = backend.poll()
                except Exception:
                    changes = []
                if changes:
                    self.record(changes, started, self._clock())
            self._trim(started)
            # time.sleep, not stop.wait: on Windows a wait's timeout is rounded
            # up to the 15.6 ms timer tick - polling at 64 Hz, not POLL_HZ.
            time.sleep(max(0.0, period - (self._clock() - started)))

    def record(self, changes, now, polled=None):
        """changes from a poll that started at `now` and returned at `polled`:
        one that says how long before the poll it happened is put there."""
        with self._lock:
            last = self._events[-1][0] if self._events else None
            for change in changes:
                kind, name, value = change[:3]
                t = now
                if len(change) > 3 and polled is not None:
                    t = polled - change[3]
                if last is not None and t < last:
                    t = last  # in time order
                self._events.append((t, kind, name, value))
                last = t

    def _trim(self, now):
        """Drops what's older than the replay buffer - remembering what was
        held, and where the sticks were, then (so a press that started
        before still shows)."""
        cutoff = now - (self._seconds() + MARGIN_SECONDS)
        with self._lock:
            while self._events and self._events[0][0] < cutoff:
                _t, kind, name, value = self._events.popleft()
                if kind == "axis" or value:
                    self._before[(kind, name)] = value
                else:
                    self._before.pop((kind, name), None)

    def snapshot(self, now=None):
        """The sidecar's data (see build_sidecar), or None if it isn't recording."""
        if not self.running:
            return None
        now = self._clock() if now is None else now
        keep = self._seconds() + MARGIN_SECONDS
        with self._lock:
            start = [(now - keep, kind, name, value) for (kind, name), value in self._before.items()]
            events = start + list(self._events)
        return build_sidecar(events, now, keep)


def build_sidecar(events, now, keep_seconds):
    """Every press as [start, end] seconds before now (end 0: still held),
    every axis as [t, value] - events: (t, kind, id, value) in time order."""
    keys, buttons, axes, held = {}, {}, {}, {}
    for t, kind, name, value in events:
        rel = round(max(-keep_seconds, t - now), 3)
        if kind in ("key", "button"):
            target = keys if kind == "key" else buttons
            if value and (kind, name) not in held:
                held[(kind, name)] = rel
            elif not value and (kind, name) in held:
                target.setdefault(name, []).append([held.pop((kind, name)), rel])
        elif kind == "axis":
            axes.setdefault(name, []).append([rel, round(float(value), 3)])
    for (kind, name), start in held.items():
        (keys if kind == "key" else buttons).setdefault(name, []).append([start, 0.0])
    return {"version": SIDECAR_VERSION, "latency": EVENT_LATENCY_SECONDS, "keys": keys,
            "pad": {"buttons": buttons, "axes": axes}}


class InputSaver:
    """Writes "<clip>-inputs.json" when OBS saves a clip (ReplayBufferSaved),
    next to the clip - under its new name if it's been renamed already."""

    def __init__(self, recorder, write=None):
        self._recorder = recorder
        self._write = write or _write_json

    def on_replay_saved(self, event):
        clip_path = (event or {}).get("savedReplayPath")
        if not clip_path:
            return None
        try:
            data = self._recorder.snapshot()
            if data is None:
                return None
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Scripts"))
            import clip_claim
            import clip_naming

            target = clip_path
            if not os.path.exists(clip_path):  # renamed already (the OBS script was first)
                target = (clip_claim.status(clip_path) or {}).get("clip") or clip_path
            path = clip_naming.inputs_path(target)
            self._write(path, data)
            return path
        except Exception as exc:
            log.warning(f"Input overlay: couldn't save the clip's input file: {exc!r}")
            return None


def correct_latency(path, shift, write=None):
    """When the tray found where a clip really is by its sound (tray_tracks),
    `shift` seconds later than EVENT_LATENCY_SECONDS puts it: its input file
    is lined up the same way. Returns whether it was changed."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or data.get("version") != SIDECAR_VERSION:
        return False
    data["latency"] = round(EVENT_LATENCY_SECONDS - shift, 3)
    try:
        (write or _write_json)(path, data)
    except OSError as exc:
        log.warning(f"Input overlay: couldn't line {os.path.basename(path)} up with its clip ({exc})")
        return False
    return True


def _write_json(path, data):
    partial = f"{path}.partial"
    with open(partial, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(partial, path)


def load_sidecar(path):
    """A "-inputs.json", checked: {"keys", "buttons", "axes", "latency"} or None."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != SIDECAR_VERSION:
        return None

    def spans(table):
        out = {}
        for name, items in (table if isinstance(table, dict) else {}).items():
            good = [[float(a), float(b)] for a, b in (i for i in items if isinstance(i, list) and len(i) == 2)
                    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a <= b]
            if good:
                out[str(name)] = good
        return out

    pad = data.get("pad") if isinstance(data.get("pad"), dict) else {}
    axes = {}
    for name, items in (pad.get("axes") if isinstance(pad.get("axes"), dict) else {}).items():
        good = [[float(t), float(v)] for t, v in (i for i in items if isinstance(i, list) and len(i) == 2)
                if isinstance(t, (int, float)) and isinstance(v, (int, float))]
        if name in PAD_AXES and good:
            axes[name] = good
    latency = data.get("latency")
    return {"keys": {k: v for k, v in spans(data.get("keys")).items() if k in KEYS},
            "buttons": {k: v for k, v in spans(pad.get("buttons")).items() if k in PAD_BUTTONS},
            "axes": axes,
            "latency": float(latency) if isinstance(latency, (int, float)) else EVENT_LATENCY_SECONDS}
