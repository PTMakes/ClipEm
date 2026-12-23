"""tray-widget/input_capture.py: the input overlay's recording, which must
never be a keylogger - only the allowed keys, only while the replay buffer
runs, only in memory until a clip is saved, never logged."""

import json
import logging
import os
import sys
import time

import pytest
from conftest import SCRIPTS_DIR, TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
sys.path.insert(0, SCRIPTS_DIR)
import clip_claim  # noqa: E402
import input_capture  # noqa: E402


class FakeUser32:
    """GetAsyncKeyState: which codes are down - and every code it was asked about."""

    def __init__(self):
        self.asked = set()
        self.down = set()
        self.tapped = set()  # pressed and let go since it was last asked: its "since" bit, once

    def GetAsyncKeyState(self, code):  # noqa: N802 - Win32's name
        self.asked.add(code)
        since = 0x0001 if code in self.tapped else 0
        self.tapped.discard(code)
        return (0x8000 if code in self.down else 0) | since


def test_windows_only_ever_asks_about_the_allowed_keys():
    user32 = FakeUser32()
    keys = input_capture.WindowsKeys(["W", "Space", "Mouse1", "NotAKey"], user32=user32)
    for _ in range(3):
        keys.poll()
    assert user32.asked == {0x57, 0x20, 0x01}


def test_windows_reports_presses_and_releases():
    user32 = FakeUser32()
    keys = input_capture.WindowsKeys(["W", "Shift"], user32=user32)
    assert keys.poll() == []
    user32.down = {0x57, 0x10}
    assert sorted(keys.poll()) == [("key", "Shift", True), ("key", "W", True)]
    assert keys.poll() == []
    user32.down = set()
    assert sorted(keys.poll()) == [("key", "Shift", False), ("key", "W", False)]


class FakeHelper:
    def __init__(self, lines):
        import io

        self.stdout = io.StringIO("".join(lines))

    def poll(self):
        return 0

    def terminate(self):
        pass


def test_linux_takes_only_the_allowed_keys_from_the_helper(tmp_path):
    helper = tmp_path / "clipem-keys"
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o755)
    lines = ["d 17\n", "d 30\n", "d 42\n", "d 54\n", "u 42\n", "u 54\n", "u 17\n", "x junk\n", "d\n"]
    keys = input_capture.LinuxKeys(["W", "Shift"], helper=str(helper), popen=lambda *a, **k: FakeHelper(lines))
    import time

    deadline = time.monotonic() + 2
    while len(keys._queue) < len(lines) and time.monotonic() < deadline:
        time.sleep(0.01)
    # 30 (A) isn't allowed; both Shifts are one key, up when both are.
    changes = keys.poll()
    assert [c[:3] for c in changes] == [("key", "W", True), ("key", "Shift", True), ("key", "Shift", False),
                                        ("key", "W", False)]
    # Each says how long before the poll its line came in, oldest first.
    ages = [c[3] for c in changes]
    assert all(0 <= age < 5 for age in ages) and ages == sorted(ages, reverse=True)


def test_the_allow_file_lists_both_sides_of_a_modifier():
    text = input_capture.allow_file_text(["W", "Shift", "Bogus"])
    assert [line for line in text.splitlines() if not line.startswith("#")] == ["17", "42", "54"]


def _recorder(settings, clock=None, backends=None):
    made = []

    def make(s):
        made.append(s)
        return backends if backends is not None else []

    recorder = input_capture.InputRecorder(lambda: 30, settings=lambda: input_capture.normalize_settings(settings),
                                           backends=make, clock=clock or (lambda: 0.0), supported=lambda: True)
    return recorder, made


def test_nothing_runs_unless_record_is_on_and_the_replay_buffer_is():
    recorder, made = _recorder({"record": False, "keys": ["W"]})
    recorder.update(True)
    assert not recorder.running and made == []
    recorder, made = _recorder({"record": True, "keys": ["W"]})
    recorder.update(False)
    assert not recorder.running and made == []
    recorder.update(True)
    assert recorder.running and made[0]["keys"] == ["W"]
    recorder.stop()


def test_stopping_forgets_everything():
    recorder, _made = _recorder({"record": True, "keys": ["W"]})
    recorder.update(True)
    recorder.record([("key", "W", True)], 0.0)
    recorder.stop()
    assert not recorder.running and recorder.snapshot() is None
    assert list(recorder._events) == [] and recorder._before == {}


def test_only_the_replay_buffers_worth_is_kept():
    t = [0.0]
    recorder, _made = _recorder({"record": True, "keys": ["W", "S"]}, clock=lambda: t[0])
    recorder.update(True)
    recorder.record([("key", "S", True)], 1.0)
    recorder.record([("key", "S", False)], 1.5)  # long gone by the save
    recorder.record([("key", "W", True)], 10.0)  # held through the window's start
    recorder.record([("key", "W", False)], 50.0)
    recorder.record([("key", "S", True)], 55.0)  # still held at the save
    t[0] = 60.0
    recorder._trim(60.0)
    data = recorder.snapshot(60.0)
    keep = 30 + input_capture.MARGIN_SECONDS
    assert data["keys"] == {"W": [[-keep, -10.0]], "S": [[-5.0, 0.0]]}
    recorder.stop()


def test_a_windows_tap_between_two_polls_is_kept_one_poll_long():
    user32 = FakeUser32()
    keys = input_capture.WindowsKeys(["W"], user32=user32)
    user32.tapped = {0x57}  # down and up again since the last poll
    assert keys.poll() == [("key", "W", True, 1.0 / input_capture.POLL_HZ), ("key", "W", False, 0.0)]
    assert keys.poll() == []
    user32.down = {0x57}  # a press seen held sets the bit too: it's a press, not a tap
    user32.tapped = {0x57}
    assert keys.poll() == [("key", "W", True)]


def test_changes_that_say_when_they_happened_are_put_then_in_time_order():
    recorder, _made = _recorder({"record": True, "keys": ["W", "S"]})
    recorder.update(True)
    recorder.record([("key", "W", True)], 1.0)
    # A poll started at 2.0 and returned at 2.01: one came 5 ms before it returned,
    # one says it came before what's already kept (kept after it), one says nothing.
    recorder.record([("key", "S", True, 0.005), ("key", "S", False, 5.0), ("key", "W", False)], 2.0, 2.01)
    assert [(round(t, 3), name, value) for t, _k, name, value in recorder._events] == [
        (1.0, "W", True), (2.005, "S", True), (2.005, "S", False), (2.005, "W", False)]
    recorder.stop()


def test_the_recorder_clock_is_exact_on_every_system():
    # time.monotonic on Windows moves in 15.6 ms steps.
    assert input_capture.CLOCK is time.perf_counter
    recorder = input_capture.InputRecorder(lambda: 30)
    assert recorder._clock is time.perf_counter


def test_an_input_file_is_lined_up_with_its_clip_by_a_shift(tmp_path):
    path = tmp_path / "Replay-inputs.json"
    input_capture._write_json(str(path), {"version": input_capture.SIDECAR_VERSION, "latency": 0.4, "keys": {},
                                          "pad": {"buttons": {}, "axes": {}}})
    assert input_capture.correct_latency(str(path), 0.04)  # the clip is 40 ms later than the clock guessed
    assert input_capture.load_sidecar(str(path))["latency"] == pytest.approx(0.36)
    assert input_capture.correct_latency(str(path), -0.1)  # from the guess, not from the last correction
    assert input_capture.load_sidecar(str(path))["latency"] == pytest.approx(0.5)
    path.write_text("not json")
    assert not input_capture.correct_latency(str(path), 0.04)
    assert not input_capture.correct_latency(str(tmp_path / "missing.json"), 0.04)


def test_nothing_about_keys_is_logged(caplog):
    caplog.set_level(logging.DEBUG)
    t = [0.0]
    user32 = FakeUser32()
    backend = input_capture.WindowsKeys(["W", "Q"], user32=user32)
    recorder, _made = _recorder({"record": True, "keys": ["W", "Q"]}, clock=lambda: t[0], backends=[backend])
    recorder.update(True)
    user32.down = {0x57}
    recorder.record(backend.poll(), 1.0)
    recorder.stop()
    text = caplog.text
    assert "recording 2 allowed keys" in text
    for word in ("'W'", "'Q'", " W ", " Q ", "0x57", "87"):
        assert word not in text


def test_sticks_keep_only_real_moves_and_always_their_last_position():
    axes = input_capture.AxisFilter()
    assert axes.changes({"LX": 0.0}, 0.0) == []  # at rest
    assert axes.changes({"LX": 0.5}, 0.1) == [("axis", "LX", 0.5)]
    assert axes.changes({"LX": 0.51}, 0.2) == []  # too small a move
    assert axes.changes({"LX": 0.8}, 0.105) == []  # too soon after the last: kept for later
    assert axes.changes({}, 0.2) == [("axis", "LX", 0.8)]  # ...and said, though it hasn't moved since
    assert axes.changes({"LX": 0.0}, 0.201) == [("axis", "LX", 0.0)]  # back to rest: always


def test_joysticks_are_found_by_udev_and_keyboards_never(tmp_path, monkeypatch):
    inputs, udev, sysfs = tmp_path / "input", tmp_path / "udev", tmp_path / "sys"
    inputs.mkdir(), udev.mkdir()
    for n, props in ((0, "E:ID_INPUT_KEYBOARD=1\n"), (1, "E:ID_INPUT_JOYSTICK=1\n"),
                     (2, "E:ID_INPUT_JOYSTICK=1\nE:ID_INPUT_KEYBOARD=1\n")):
        (inputs / f"event{n}").write_text("")
        (sysfs / f"event{n}").mkdir(parents=True)
        (sysfs / f"event{n}" / "dev").write_text(f"13:{64 + n}\n")
        (udev / f"c13:{64 + n}").write_text(props)
    real_open = open
    monkeypatch.setattr("builtins.open", lambda path, *a, **k: real_open(
        str(path).replace("/sys/class/input", str(sysfs)), *a, **k))
    assert input_capture.joystick_devices(str(udev), str(inputs)) == [str(inputs / "event1")]


def test_settings_are_cleaned():
    settings = input_capture.normalize_settings({"record": "yes", "keys": ["W", "W", "Nope", 5], "scale": 99,
                                                 "overlay": "user:../../etc/passwd", "position": "middle"})
    assert settings["record"] is False and settings["keys"] == ["W"] and settings["scale"] == 4.0
    assert settings["overlay"] == "preset:all" and settings["position"] == "bottom-left"
    assert input_capture.normalize_settings({"overlay": "user:My Pad (2)"})["overlay"] == "user:My Pad (2)"


@pytest.mark.parametrize("old, overlay", [
    ({"layout": "racing"}, "preset:all"), ({"layout": "keys", "keys": ["Q"]}, "preset:all"),
    ({"overlay": "preset:wasd"}, "preset:all"), ({"overlay": "preset:fps"}, "preset:all"),
    # Today's presets are kept.
    ({"overlay": "preset:wasd-mouse"}, "preset:wasd-mouse"), ({"overlay": "preset:controller"}, "preset:controller"),
    ({"layout": "racing", "overlay": "user:Mine"}, "user:Mine"),
])
def test_the_old_presets_and_layouts_are_all_selected_keys_now(old, overlay):
    settings = input_capture.normalize_settings(old)
    assert settings["overlay"] == overlay
    assert not {"layout", "style", "racing_map"} & set(settings)


def test_quick_selections():
    assert input_capture.QUICK_SELECTIONS["all"][1] == list(input_capture.KEYS)
    assert len(input_capture.KEYS) <= input_capture.MAX_KEYS  # ALL fits the allow list
    assert {"Tab", "Q", "E", "R"} <= set(input_capture.QUICK_SELECTIONS["wasd"][1])
    # All five mouse buttons, but not the wheel.
    assert set(input_capture.QUICK_SELECTIONS["wasd"][1]) & set(input_capture.MOUSE_KEYS) == {
        "Mouse1", "Mouse2", "Mouse3", "Mouse4", "Mouse5"}
    assert input_capture.QUICK_SELECTIONS["mouse"][1] == list(input_capture.MOUSE_KEYS)
    assert {"WheelUp", "WheelDown"} <= set(input_capture.QUICK_SELECTIONS["mouse"][1])
    assert input_capture.QUICK_SELECTIONS[input_capture.CONTROLLER_SELECTION][1] == []  # controllers, no keys
    assert input_capture.normalize_settings(None)["keys"] == input_capture.QUICK_SELECTIONS["wasd"][1]
    assert input_capture.normalize_settings({"record": True})["overlay"] == "preset:wasd-mouse"  # none chosen yet
    for _label, keys in input_capture.QUICK_SELECTIONS.values():
        assert input_capture.clean_keys(keys) == keys


def test_the_new_keys_have_their_codes():
    for key, vk, evdev in (("PrintScreen", 0x2C, 99), ("Home", 0x24, 102), ("End", 0x23, 107),
                           ("PageUp", 0x21, 104), ("PageDown", 0x22, 109)):
        assert input_capture.KEYS[key][1:] == ((vk,), (evdev,))
    # The wheel: no key code on Windows (WindowsWheel), codes no key has for the Linux helper.
    assert input_capture.KEYS["WheelUp"][1:] == ((), (0x2F0,))
    assert input_capture.KEYS["WheelDown"][1:] == ((), (0x2F1,))
    assert "752\n753\n" in input_capture.allow_file_text(["WheelUp", "WheelDown"])


def test_windows_keys_never_asks_about_the_wheel():
    asked = []

    class User32:
        def GetAsyncKeyState(self, code):
            asked.append(code)
            return 0

    keys = input_capture.WindowsKeys(["W", "WheelUp", "WheelDown"], user32=User32())
    keys.poll()
    assert asked == [0x57]


def test_a_wheel_tick_is_a_short_press():
    assert input_capture.wheel_press("WheelUp", 0.5) == [
        ("key", "WheelUp", True, 0.5 + input_capture.WHEEL_PRESS_SECONDS), ("key", "WheelUp", False, 0.5)]


def test_windows_wheel_reads_only_the_wheel_from_raw_input():
    import struct

    wheel = object.__new__(input_capture.WindowsWheel)
    wheel._keys = ["WheelUp", "WheelDown"]
    wheel._clock = lambda: 10.0
    wheel._queue = __import__("collections").deque()
    header = 24

    def raw(kind, flags, delta):
        return struct.pack("<IIQQ", kind, 48, 0, 0) + struct.pack("<HHHhIiiI", 0, 0, flags, delta, 0, 0, 0, 0)

    wheel._wheel(raw(0, 0x0400, 120), header)  # up
    wheel._wheel(raw(0, 0x0400, -240), header)  # down
    wheel._wheel(raw(0, 0x0001, 0), header)  # a button: not the wheel
    wheel._wheel(raw(1, 0x0400, 120), header)  # a keyboard's: never
    assert [key for _when, key in wheel._queue] == ["WheelUp", "WheelDown"]
    wheel._keys = ["WheelDown"]
    wheel._wheel(raw(0, 0x0400, 120), header)  # up isn't allowed
    assert len(wheel._queue) == 2
    changes = wheel.poll()
    assert [c[:3] for c in changes] == [("key", "WheelUp", True), ("key", "WheelUp", False),
                                         ("key", "WheelDown", True), ("key", "WheelDown", False)]


def test_windows_backends_read_the_wheel_only_when_its_allowed(monkeypatch):
    made = []
    monkeypatch.setattr(input_capture, "WindowsKeys", lambda keys: made.append("keys") or "keys")
    monkeypatch.setattr(input_capture, "WindowsWheel", lambda keys: made.append("wheel") or "wheel")
    assert input_capture.default_backends({"keys": ["W"], "controller": False}, system="win32") == ["keys"]
    assert input_capture.default_backends({"keys": ["W", "WheelDown"], "controller": False},
                                          system="win32") == ["keys", "wheel"]


class Snapshots:
    def __init__(self, data):
        self.data = data

    def snapshot(self):
        return self.data


def test_a_save_writes_the_inputs_next_to_the_clip(tmp_path):
    clip = tmp_path / "Replay 2026.mkv"
    clip.write_bytes(b"x")
    data = {"version": 1, "keys": {"W": [[-2.0, -1.0]]}, "pad": {}}
    path = input_capture.InputSaver(Snapshots(data)).on_replay_saved({"savedReplayPath": str(clip)})
    assert path == str(tmp_path / "Replay 2026-inputs.json")
    assert json.loads((tmp_path / "Replay 2026-inputs.json").read_text()) == data


def test_a_clip_renamed_already_gets_them_under_its_new_name(tmp_path):
    saved = tmp_path / "Replay 2026.mkv"
    renamed = tmp_path / "Replay-2026-Deadlock.mkv"
    renamed.write_bytes(b"x")
    clip_claim.note(str(saved), str(renamed), clip_claim.NAMED)
    path = input_capture.InputSaver(Snapshots({"version": 1})).on_replay_saved({"savedReplayPath": str(saved)})
    assert path == str(tmp_path / "Replay-2026-Deadlock-inputs.json") and os.path.exists(path)


def test_not_recording_writes_nothing(tmp_path):
    clip = tmp_path / "a.mkv"
    clip.write_bytes(b"x")
    assert input_capture.InputSaver(Snapshots(None)).on_replay_saved({"savedReplayPath": str(clip)}) is None
    assert os.listdir(tmp_path) == ["a.mkv"]


def test_a_sidecar_is_checked_when_read(tmp_path):
    path = tmp_path / "a-inputs.json"
    path.write_text(json.dumps({"version": 1, "latency": 0.4,
                                "keys": {"W": [[-3, -1], [2, 1], "x"], "Evil": [[-1, 0]]},
                                "pad": {"buttons": {"A": [[-1, 0]]}, "axes": {"LX": [[-1, 0.5]], "ZZ": [[0, 1]]}}}))
    data = input_capture.load_sidecar(str(path))
    assert data == {"keys": {"W": [[-3.0, -1.0]]}, "buttons": {"A": [[-1.0, 0.0]]}, "axes": {"LX": [[-1.0, 0.5]]},
                    "latency": 0.4}
    path.write_text("[]")
    assert input_capture.load_sidecar(str(path)) is None


@pytest.mark.parametrize("key", sorted(input_capture.KEYS))
def test_every_key_has_a_windows_and_linux_code(key):
    label, windows, linux = input_capture.KEYS[key]
    assert label and linux and (windows or key in input_capture.WHEEL_KEYS)


def test_settings_keep_a_dragged_spot_only_if_its_whole():
    assert input_capture.normalize_settings({"x": 0.25, "y": 0.75})[("x")] == 0.25
    settings = input_capture.normalize_settings({"x": 2, "y": -1})
    assert (settings["x"], settings["y"]) == (1.0, 0.0)  # kept on the video
    for bad in ({"x": 0.5}, {"x": 0.5, "y": None}, {"x": True, "y": 0.5}, {"x": "0.5", "y": 0.5},
                {"x": float("nan"), "y": 0.5}):
        settings = input_capture.normalize_settings(bad)
        assert (settings["x"], settings["y"]) == (None, None), bad


def test_linux_wheel_ticks_are_short_presses(tmp_path):
    helper = tmp_path / "clipem-keys"
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o755)
    lines = ["d 752\n", "u 752\n", "d 753\n", "u 753\n", "d 753\n", "u 753\n"]
    keys = input_capture.LinuxKeys(["WheelUp", "WheelDown"], helper=str(helper),
                                   popen=lambda *a, **k: FakeHelper(lines))
    import time

    deadline = time.monotonic() + 2
    while len(keys._queue) < len(lines) and time.monotonic() < deadline:
        time.sleep(0.01)
    changes = keys.poll()
    assert [c[:3] for c in changes] == [("key", "WheelUp", True), ("key", "WheelUp", False)] + [
        ("key", "WheelDown", True), ("key", "WheelDown", False)] * 2
    down, up = changes[0][3], changes[1][3]
    assert down - up == pytest.approx(input_capture.WHEEL_PRESS_SECONDS)  # a press that long, ending at the tick


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' Raw Input")
def test_windows_wheel_registers_for_mice_and_stops():
    wheel = input_capture.WindowsWheel(["WheelUp", "WheelDown"])
    assert wheel._thread_id is not None and wheel._thread.is_alive()  # its window is listening
    assert wheel.poll() == []  # nothing turned
    wheel.close()
    wheel._thread.join(2)
    assert not wheel._thread.is_alive()


def test_a_controller_unplugged_lets_go_of_what_it_held():
    pads = input_capture.EvdevPads(devices=lambda: [])
    pads.close()
    button = next(iter(input_capture.EVDEV_BUTTONS))
    axis = next(code for code, name in input_capture.EVDEV_AXES.items() if name == "LX")
    pads._queue.append((7, input_capture.EV_KEY, button, 1, {}))
    pads._queue.append((7, input_capture.EV_ABS, axis, 32767, {}))
    name = input_capture.EVDEV_BUTTONS[button]
    assert ("button", name, True) in pads.poll()
    pads._queue.append((7, None, 0, 0, {}))
    changes = pads.poll()
    assert ("button", name, False) in changes and ("axis", "LX", 0.0) in changes


def test_unplugging_another_pad_keeps_the_held_stick():
    pads = input_capture.EvdevPads(devices=lambda: [])
    pads.close()
    pads._queue.append((7, input_capture.EV_ABS, 0, 32767, {}))
    assert pads.poll() == [("axis", "LX", 1.0)]
    pads._queue.append((8, None, 0, 0, {}))
    assert pads.poll() == []
    pads._queue.append((7, None, 0, 0, {}))
    assert pads.poll() == [("axis", "LX", 0.0)]


def test_the_overlay_is_off_by_default_and_follows_the_editor_setting(monkeypatch):
    import clipem_common

    config = {"input_overlay": {"auto_show": True}}  # where it was kept before
    monkeypatch.setattr(clipem_common, "load_run_config", lambda: config)
    assert input_capture.load_settings()["auto_show"] is False
    config["editor_overlay_on"] = True
    assert input_capture.load_settings()["auto_show"] is True
