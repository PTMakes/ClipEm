"""The tray's side of the clip-saved window (tray-widget/clip_notices.py):
one window per save, the last one replaced, Edit Now passed on."""

import io
import json
import sys

from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import clip_notices  # noqa: E402


class FakeProc:
    def __init__(self, cmd, lines=()):
        self.cmd = cmd
        self.stdin = io.StringIO()
        self.stdout = io.StringIO("".join(lines))
        self.running = True

    def poll(self):
        return None if self.running else 0

    def wait(self):
        return 0

    def terminate(self):
        self.running = False


def _notices(tmp_path, monkeypatch, lines=(), shown=True, edits=None):
    monkeypatch.setattr(clip_notices, "LOG_DIR", str(tmp_path / "logs"))
    procs = []

    def popen(cmd, **_kwargs):
        procs.append(FakeProc(cmd, lines))
        return procs[-1]

    notices = clip_notices.ClipNotices(
        on_edit=(edits if edits is not None else []).append, apps=lambda: ["Deadlock"],
        settings=lambda: (shown, 12), popen=popen, python="py", script="clip_notice.py")
    return notices, procs


def test_a_save_starts_the_window_with_the_clip_apps_and_seconds(tmp_path, monkeypatch):
    notices, procs = _notices(tmp_path, monkeypatch)
    notices.show("/clips/Replay.mkv", 12)
    cmd = procs[0].cmd
    assert cmd[:2] == ["py", "clip_notice.py"]
    assert cmd[cmd.index("--clip") + 1] == "/clips/Replay.mkv"
    assert json.loads(cmd[cmd.index("--apps") + 1]) == ["Deadlock"]
    assert cmd[cmd.index("--seconds") + 1] == "12"


def test_the_next_save_asks_the_open_window_to_make_way(tmp_path, monkeypatch):
    notices, procs = _notices(tmp_path, monkeypatch)
    notices.show("/clips/a.mkv", 10)
    notices.show("/clips/b.mkv", 10)
    assert procs[0].stdin.getvalue() == "replace\n" and procs[1].stdin.getvalue() == ""


def test_edit_now_is_passed_to_the_tray(tmp_path, monkeypatch):
    edits = []
    notices, procs = _notices(tmp_path, monkeypatch, lines=["edit /clips/Replay-Deadlock.mkv\n", "junk\n"],
                              edits=edits)
    notices._follow(notices.show.__self__._popen(["x"]))  # what the reader thread does
    assert edits == ["/clips/Replay-Deadlock.mkv"]


def test_turned_off_in_settings_shows_nothing(tmp_path, monkeypatch):
    notices, procs = _notices(tmp_path, monkeypatch, shown=False)
    notices.on_replay_saved({"savedReplayPath": "/clips/a.mkv"})
    notices.on_replay_saved({})
    assert procs == []


def test_settings_are_read_with_defaults_and_kept_in_range():
    assert clip_notices.window_settings({}) == (True, 10)
    assert clip_notices.window_settings({"clip_saved_window": False, "clip_saved_window_seconds": 500}) == (False, 120)
    assert clip_notices.window_settings({"clip_saved_window_seconds": "x"}) == (True, 10)


def test_quitting_closes_every_window(tmp_path, monkeypatch):
    notices, procs = _notices(tmp_path, monkeypatch)
    notices.show("/clips/a.mkv", 10)
    notices.stop()
    assert not procs[0].running
