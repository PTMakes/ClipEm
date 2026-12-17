"""Showing a file or folder in the file manager, in front (Installer/file_manager.py).
Which window gets raised is tested everywhere; really opening Explorer and
checking it ends up in front of a window of ours, on Windows."""

import os
import shutil
import subprocess
import sys
import time
import uuid

import pytest
from conftest import INSTALLER_DIR

sys.path.insert(0, INSTALLER_DIR)
import file_manager  # noqa: E402


def test_a_new_window_showing_the_folder_is_picked_first():
    assert file_manager.pick_window([3, 2, 1], before={1}, showing={2}, reused_ok=False) == 2


def test_a_new_window_is_picked_even_if_what_it_shows_cant_be_told():
    assert file_manager.pick_window([3, 1], before={1}, showing=None, reused_ok=False) == 3
    assert file_manager.pick_window([3, 1], before={1}, showing=set(), reused_ok=False) == 3  # still loading


def test_an_old_window_showing_the_folder_waits_in_case_explorer_opens_a_new_one():
    assert file_manager.pick_window([2, 1], before={1, 2}, showing={1}, reused_ok=False) is None
    assert file_manager.pick_window([2, 1], before={1, 2}, showing={1}, reused_ok=True) == 1


def test_an_old_window_needs_to_be_showing_the_folder():
    assert file_manager.pick_window([2, 1], before={1, 2}, showing=set(), reused_ok=True) is None
    assert file_manager.pick_window([2, 1], before={1, 2}, showing=None, reused_ok=True) is None


def test_the_topmost_old_window_showing_the_folder_is_picked():
    assert file_manager.pick_window([5, 4, 3], before={3, 4, 5}, showing={3, 4}, reused_ok=True) == 4


@pytest.mark.skipif(sys.platform == "win32", reason="the other systems' file managers")
@pytest.mark.parametrize("platform, call, expected", [
    ("darwin", "reveal", ["open", "-R", "/clips/a.mp4"]),
    ("darwin", "open_folder", ["open", "/clips"]),
    ("linux", "open_folder", ["xdg-open", "/clips"]),
])
def test_other_systems_start_their_file_manager(monkeypatch, platform, call, expected):
    started = []
    monkeypatch.setattr(file_manager.sys, "platform", platform)
    monkeypatch.setattr(file_manager.subprocess, "Popen", started.append)
    getattr(file_manager, call)("/clips/a.mp4" if call == "reveal" else "/clips")
    assert started == [expected]


def _fake_gdbus(monkeypatch, outcome):
    """Linux, with gdbus answering as outcome says: a return code, or an
    exception to raise. Gives (gdbus calls, Popen calls)."""
    calls, started = [], []

    def run(args, **_kwargs):
        calls.append(args)
        if isinstance(outcome, BaseException):
            raise outcome
        return subprocess.CompletedProcess(args, outcome, "", "no FileManager1")

    monkeypatch.setattr(file_manager.sys, "platform", "linux")
    monkeypatch.setattr(file_manager.subprocess, "run", run)
    monkeypatch.setattr(file_manager.subprocess, "Popen", started.append)
    return calls, started


@pytest.mark.skipif(sys.platform == "win32", reason="Linux's file managers")
def test_linux_asks_the_file_manager_to_select_the_file(monkeypatch):
    calls, started = _fake_gdbus(monkeypatch, 0)
    file_manager.reveal("/clips/it's a clip.mp4")
    assert calls == [["gdbus", "call", "--session", "--dest", "org.freedesktop.FileManager1",
                      "--object-path", "/org/freedesktop/FileManager1",
                      "--method", "org.freedesktop.FileManager1.ShowItems",
                      "['file:///clips/it%27s%20a%20clip.mp4']", ""]]
    assert started == []


@pytest.mark.skipif(sys.platform == "win32", reason="Linux's file managers")
@pytest.mark.parametrize("outcome", [1, FileNotFoundError("gdbus")])
def test_linux_opens_the_folder_if_the_file_manager_cant_select(monkeypatch, outcome):
    _calls, started = _fake_gdbus(monkeypatch, outcome)
    file_manager.reveal("/clips/a.mp4")
    assert started == [["xdg-open", "/clips"]]


@pytest.mark.skipif(sys.platform == "win32", reason="Linux's file managers")
def test_linux_doesnt_open_a_second_window_when_the_file_manager_answers_late(monkeypatch):
    _calls, started = _fake_gdbus(monkeypatch, subprocess.TimeoutExpired("gdbus", 5))
    file_manager.reveal("/clips/a.mp4")
    assert started == []


# ---------------------------------------------------------------------------
# Real Explorer
# ---------------------------------------------------------------------------

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Explorer and the foreground lock are Windows'")


def _elevated():
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


@pytest.fixture
def folder():
    """A folder Explorer can open. Not tmp_path: pytest makes that owner-only,
    and the tests run elevated (Windows' test runner), so Explorer - not
    elevated - would say "Location is not available"."""
    path = os.path.join(os.path.expanduser("~"), f"ClipEm file_manager test {uuid.uuid4().hex[:8]}")
    os.makedirs(path)
    with open(os.path.join(path, "a clip.mp4"), "wb") as f:
        f.write(b"x")
    try:
        yield path
    finally:
        _close_explorer_windows_showing(path)
        time.sleep(0.5)  # Explorer lets go of the folder
        shutil.rmtree(path, ignore_errors=True)


def _wait_for(check, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.1)
    return False


def _foreground_is_explorer_showing(folder, new_since=None):
    """Explorer's window is in front, and shows folder - if the shell lets
    this process see what its windows show (not when elevated: then a
    window new since new_since will do)."""
    hwnd = file_manager._user32().GetForegroundWindow()
    if not hwnd or hwnd not in file_manager._explorer_windows():
        return False
    with file_manager._ShellFolders() as shown:
        showing = shown.windows_showing(folder)
    if showing:
        return hwnd in showing
    return new_since is not None and hwnd not in new_since


def _pid_of(hwnd):
    import ctypes
    from ctypes import wintypes

    pid = wintypes.DWORD()
    ctypes.WinDLL("user32").GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value


def _window_of(pid):
    import ctypes
    from ctypes import wintypes

    user32 = file_manager._user32()
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd) and _pid_of(hwnd) == pid:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(each, 0)
    return found[0] if found else None


@pytest.fixture
def cover():
    """cover() puts a Tk window of another process in front, the way the clip
    editor or Settings is when its button is clicked. A process the test
    runner's scheduled task starts can't take the foreground itself, so
    bring_to_front puts it there."""
    procs = []

    def put_in_front():
        script = "import tkinter as tk; r = tk.Tk(); r.title('ClipEm test cover'); r.geometry('700x500+0+0'); r.mainloop()"
        proc = subprocess.Popen([sys.executable, "-c", script])
        procs.append(proc)
        assert _wait_for(lambda: _window_of(proc.pid))
        file_manager.bring_to_front(_window_of(proc.pid))
        user32 = file_manager._user32()
        assert _wait_for(lambda: _pid_of(user32.GetForegroundWindow()) == proc.pid)

    yield put_in_front
    for proc in procs:
        proc.kill()
        proc.wait()


def _close_explorer_windows_showing(folder):
    WM_CLOSE = 0x0010
    user32 = file_manager._user32()
    with file_manager._ShellFolders() as shown:
        showing = shown.windows_showing(folder) or set()
    for hwnd in showing:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)


@windows_only
@pytest.mark.parametrize("call", ["reveal", "open_folder"])
def test_explorer_comes_to_the_front(folder, cover, call):
    cover()
    before = set(file_manager._explorer_windows())
    getattr(file_manager, call)(os.path.join(folder, "a clip.mp4") if call == "reveal" else folder)
    assert _wait_for(lambda: _foreground_is_explorer_showing(folder, new_since=before))


@windows_only
def test_an_explorer_window_already_showing_the_folder_comes_to_the_front(folder, cover):
    if _elevated():
        pytest.skip("elevated: the shell won't say what its windows show, so a reused one can't be found")
    file_manager.open_folder(folder)
    assert _wait_for(lambda: _foreground_is_explorer_showing(folder))
    cover()
    file_manager.reveal(os.path.join(folder, "a clip.mp4"))
    assert _wait_for(lambda: _foreground_is_explorer_showing(folder))
