"""tray-widget/file_clipboard.py: a file onto the clipboard, as each
system's file manager would put it there."""

import subprocess
import sys

import pytest
from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import file_clipboard  # noqa: E402


def _runner(calls, code=0, stderr=b""):
    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, code, b"", stderr)
    return run


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "Best Play.mkv"
    path.write_bytes(b"x")
    return str(path)


def test_windows_uses_set_clipboard_with_the_path_out_of_the_script(clip):
    calls = []
    assert file_clipboard.copy_file(clip, system="win32", run=_runner(calls)) == file_clipboard.DONE
    cmd, kwargs = calls[0]
    assert cmd[0] == "powershell.exe" and "$env:CLIPEM_COPY" in cmd[-1] and clip not in " ".join(cmd)
    assert kwargs["env"]["CLIPEM_COPY"] == clip


def test_macos_uses_a_posix_file(clip):
    calls = []
    file_clipboard.copy_file(clip, system="darwin", run=_runner(calls))
    assert calls[0][0][0] == "osascript" and calls[0][1]["env"]["CLIPEM_COPY"] == clip


def test_wayland_uses_wl_copy_with_a_file_uri(clip):
    calls = []
    result = file_clipboard.copy_file(clip, system="linux", run=_runner(calls), which=lambda _n: "/usr/bin/wl-copy",
                                      environ={"WAYLAND_DISPLAY": "wayland-1"})
    assert result == file_clipboard.DONE
    cmd, kwargs = calls[0]
    assert cmd == ["/usr/bin/wl-copy", "--type", "text/uri-list"]
    assert kwargs["input"].decode().startswith("file://") and "Best%20Play.mkv" in kwargs["input"].decode()


class FakeTk:
    def __init__(self):
        self.board = []

    def clipboard_clear(self):
        self.board.clear()

    def clipboard_append(self, text, type="STRING"):  # noqa: A002 - Tk's name
        self.board.append((type, text))

    def update(self):
        pass


def test_without_wl_copy_tk_holds_it_and_has_to_stay_running(clip):
    root = FakeTk()
    result = file_clipboard.copy_file(clip, root=root, system="linux", run=_runner([]), which=lambda _n: None,
                                      environ={})
    assert result == file_clipboard.KEEP_ALIVE
    assert root.board[0][0] == "text/uri-list" and root.board[0][1].startswith("file://")


def test_a_failure_says_why(clip):
    with pytest.raises(file_clipboard.CopyError, match="denied"):
        file_clipboard.copy_file(clip, system="win32", run=_runner([], code=1, stderr=b"access denied"))
    with pytest.raises(file_clipboard.CopyError, match="isn't there"):
        file_clipboard.copy_file(clip + ".gone", system="win32", run=_runner([]))
    with pytest.raises(file_clipboard.CopyError):
        file_clipboard.copy_file(clip, system="linux", run=_runner([]), which=lambda _n: None, environ={})
