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
                                      environ={"WAYLAND_DISPLAY": "wayland-1"}, share=lambda p: p)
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
                                      environ={}, share=lambda p: p)
    assert result == file_clipboard.KEEP_ALIVE
    assert root.board[0][0] == "text/uri-list" and root.board[0][1].startswith("file://")


def test_a_failure_says_why(clip):
    with pytest.raises(file_clipboard.CopyError, match="denied"):
        file_clipboard.copy_file(clip, system="win32", run=_runner([], code=1, stderr=b"access denied"))
    with pytest.raises(file_clipboard.CopyError, match="isn't there"):
        file_clipboard.copy_file(clip + ".gone", system="win32", run=_runner([]))
    with pytest.raises(file_clipboard.CopyError):
        file_clipboard.copy_file(clip, system="linux", run=_runner([]), which=lambda _n: None, environ={}, share=lambda p: p)


def _flatpak(apps="com.discordapp.Discord\norg.example.Other\n", exported=None, grant_code=0):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[1:3] == ["list", "--app"]:
            return subprocess.CompletedProcess(cmd, 0, apps, "")
        if cmd[1] == "document-export":
            return subprocess.CompletedProcess(cmd, 0, exported or "", "")
        return subprocess.CompletedProcess(cmd, grant_code, "()", "")
    return calls, run


@pytest.mark.skipif(sys.platform == "win32", reason="the document portal and its /run/user paths are Linux's")
def test_flatpak_apps_get_the_document_portals_copy_to_read(clip, tmp_path):
    shared = tmp_path / "doc" / "AbC123" / "Best Play.mkv"
    shared.parent.mkdir(parents=True)
    shared.write_bytes(b"x")
    calls, run = _flatpak(exported=f"{shared}\n")
    found = file_clipboard.shared_with_sandboxes(clip, run=run, which=lambda name: f"/usr/bin/{name}")
    assert found == str(shared)
    assert ["--transient"] == [a for a in calls[1] if a == "--transient"] and not any("--app" in a for a in calls[1])
    grants = [c for c in calls if "GrantPermissions" in " ".join(c)]
    assert [c[-3:] for c in grants] == [["AbC123", "com.discordapp.Discord", "['read']"],
                                        ["AbC123", "org.example.Other", "['read']"]]


def test_without_flatpak_or_a_grant_its_the_file_itself(clip, tmp_path):
    assert file_clipboard.shared_with_sandboxes(clip, which=lambda _n: None) == clip
    calls, run = _flatpak(apps="")
    assert file_clipboard.shared_with_sandboxes(clip, run=run, which=lambda n: f"/usr/bin/{n}") == clip
    shared = tmp_path / "doc" / "AbC123" / "Best Play.mkv"
    shared.parent.mkdir(parents=True)
    shared.write_bytes(b"x")
    calls, run = _flatpak(exported=str(shared), grant_code=1)
    assert file_clipboard.shared_with_sandboxes(clip, run=run, which=lambda n: f"/usr/bin/{n}") == clip


@pytest.mark.skipif(sys.platform == "win32", reason="the document portal and its /run/user paths are Linux's")
def test_linux_puts_the_shared_path_on_the_clipboard(clip):
    calls = []
    file_clipboard.copy_file(clip, system="linux", run=_runner(calls), which=lambda _n: "/usr/bin/wl-copy",
                             environ={"WAYLAND_DISPLAY": "wayland-1"}, share=lambda _p: "/run/user/1000/doc/X/c.mkv")
    assert calls[0][1]["input"].decode() == "file:///run/user/1000/doc/X/c.mkv\r\n"
