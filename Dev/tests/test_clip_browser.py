"""The tray's clip editor (tray-widget/clip_browser.py): its local server -
clip listing, Range requests for the video player, path checks, token -
plus how it picks a window and opens the editor (Installer/editor_install.py)."""

import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest
from conftest import TRAY_WIDGET_DIR, fake_program

sys.path.insert(0, TRAY_WIDGET_DIR)
import clip_browser  # noqa: E402
import clip_edit  # noqa: E402
import editor_install  # noqa: E402


def _touch(folder, name, data=b"x", mtime=None):
    path = folder / name
    path.write_bytes(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


# ---------------------------------------------------------------------------
# Listing and paths
# ---------------------------------------------------------------------------

def test_clips_newest_first_with_their_copies_attached(tmp_path):
    _touch(tmp_path, "2026-10-01 10-00-00.mp4", mtime=100)
    _touch(tmp_path, "2026-10-01 10-00-00-tracks.mkv", mtime=101)
    _touch(tmp_path, "2026-10-01 10-00-00-small.mp4", mtime=102)
    _touch(tmp_path, "2026-10-02 10-00-00.mp4", mtime=200)
    _touch(tmp_path, "2026-10-02 10-00-00-small.mp4.partial", mtime=201)  # still being written
    _touch(tmp_path, "orphan-small.mp4", mtime=50)  # its clip was deleted
    _touch(tmp_path, ".hidden.mp4", mtime=300)
    _touch(tmp_path, "notes.txt", mtime=300)
    (tmp_path / "folder.mp4").mkdir()

    clips = clip_browser.list_clips(str(tmp_path))
    assert [c["name"] for c in clips] == ["2026-10-02 10-00-00.mp4", "2026-10-01 10-00-00.mp4", "orphan-small.mp4"]
    assert clips[1]["tracks_file"] == "2026-10-01 10-00-00-tracks.mkv"
    assert clips[1]["small_file"] == "2026-10-01 10-00-00-small.mp4"
    assert clips[0]["tracks_file"] is None and clips[0]["small_file"] is None


def test_missing_folder_lists_nothing(tmp_path):
    assert clip_browser.list_clips(str(tmp_path / "nope")) == []


def test_resolve_clip_refuses_anything_outside_the_folder(tmp_path):
    clips = tmp_path / "clips"
    clips.mkdir()
    _touch(clips, "a.mp4")
    _touch(tmp_path, "secret.mp4")
    os.symlink(tmp_path / "secret.mp4", clips / "link.mp4")
    assert clip_browser.resolve_clip(str(clips), "a.mp4") == os.path.realpath(clips / "a.mp4")
    for bad in ("../secret.mp4", str(tmp_path / "secret.mp4"), "link.mp4", "sub/a.mp4", "..\\secret.mp4",
                ".", "", None, "missing.mp4"):
        assert clip_browser.resolve_clip(str(clips), bad) is None, bad


def test_the_editor_gets_the_tracks_copy_when_there_is_one(tmp_path):
    _touch(tmp_path, "a.mp4")
    _touch(tmp_path, "a-tracks.mkv")
    _touch(tmp_path, "b.mp4")
    assert clip_browser.file_to_edit(str(tmp_path), "a.mp4").endswith("a-tracks.mkv")
    assert clip_browser.file_to_edit(str(tmp_path), "b.mp4").endswith("b.mp4")
    assert clip_browser.file_to_edit(str(tmp_path), "../b.mp4") is None


def test_the_editor_gets_the_post_clip_copy_first(tmp_path):
    for name in ("a.mp4", "a-tracks.mkv", "a-extra.mkv", "a-small.mp4"):
        _touch(tmp_path, name)
    clip, = clip_browser.list_clips(str(tmp_path))
    assert (clip["extra_file"], clip["tracks_file"], clip["small_file"]) == ("a-extra.mkv", "a-tracks.mkv", "a-small.mp4")
    assert clip_browser.file_to_edit(str(tmp_path), "a.mp4").endswith("a-extra.mkv")
    assert sorted(os.path.basename(p) for p in clip_browser.clip_files(str(tmp_path), "a.mp4")) == [
        "a-extra.mkv", "a-small.mp4", "a-tracks.mkv", "a.mp4"]


@pytest.mark.parametrize("header, expected", [
    (None, None),
    ("", None),
    ("bytes=0-", (0, 999)),
    ("bytes=100-199", (100, 199)),
    ("bytes=900-5000", (900, 999)),
    ("bytes=-100", (900, 999)),
    ("bytes=-5000", (0, 999)),
    ("bytes=10-20, 30-40", (10, 20)),
    ("items=0-1", None),
])
def test_parse_range(header, expected):
    assert clip_browser.parse_range(header, 1000) == expected


@pytest.mark.parametrize("header", ["bytes=1000-", "bytes=500-100", "bytes=-0"])
def test_unsatisfiable_ranges(header):
    with pytest.raises(clip_browser.RangeNotSatisfiable):
        clip_browser.parse_range(header, 1000)


def test_duration_from_ffmpeg_output():
    assert clip_browser.parse_duration("  Duration: 00:01:02.50, start: 0.000") == 62.5
    assert clip_browser.parse_duration("garbage") is None


def test_thumbnail_cache_key_changes_with_the_file(tmp_path):
    path = str(tmp_path / "a.mp4")
    assert clip_browser.thumb_key(path, 1.0) != clip_browser.thumb_key(path, 2.0)
    assert clip_browser.thumb_key(path, 1.0) == clip_browser.thumb_key(path, 1.0)


# ---------------------------------------------------------------------------
# The server
# ---------------------------------------------------------------------------

class FakeThumbnailer(clip_browser.Thumbnailer):
    def __init__(self):
        super().__init__(ffmpeg="")

    def info(self, path):
        return {"duration": 12.0}

    def thumbnail(self, path):
        return None


@pytest.fixture
def server(tmp_path):
    clips = tmp_path / "clips"
    clips.mkdir()
    _touch(clips, "a.mp4", bytes(range(256)) * 4, mtime=100)
    _touch(clips, "a-tracks.mkv", b"mkv", mtime=101)
    srv = clip_browser.ClipBrowserServer(lambda: str(clips), token="tok", thumbnailer=FakeThumbnailer())
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _get(server, path, headers=None, data=None):
    request = urllib.request.Request(server.url + path, headers=headers or {}, data=data)
    try:
        with urllib.request.urlopen(request, timeout=5) as res:
            return res.status, dict(res.headers), res.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), err.read()


def test_every_request_needs_the_token(server):
    port = server.server_address[1]
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/clips", timeout=5)
    assert err.value.code == 404
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/wrong/api/clips", timeout=5)


def test_launch_page_and_icon_need_no_token_and_never_leak_it(server):
    port = server.server_address[1]
    assert server.launch_url == f"http://127.0.0.1:{port}/clipem-editor/#tok"
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/clipem-editor/", timeout=5) as res:
        page = res.read()
    assert b'location.replace("/" + token + "/")' in page and b"/tok/" not in page and b"#tok" not in page
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/clipem-editor/icon.png", timeout=5) as res:
        assert res.headers["Content-Type"] == "image/png" and res.read(8) == b"\x89PNG\r\n\x1a\n"
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/clipem-editor/../tok/api/clips", timeout=5)
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/clipem-editor/api/clips", timeout=5)


def test_desktop_entry_gives_the_window_clipem_icon(tmp_path, monkeypatch):
    import autostart

    config = {}
    monkeypatch.setattr(autostart, "load_run_config", lambda: dict(config))
    stale = tmp_path / "chrome-127.0.0.1__clipem-editor_-Default.desktop"
    stale.write_text("old browser window entry")
    path = clip_browser.ensure_app_desktop_entry(directory=str(tmp_path))
    assert os.path.basename(path) == "clipem-editor.desktop" and not stale.exists()
    text = open(path, encoding="utf-8").read()
    assert "StartupWMClass=clipem-editor" in text
    assert "NoDisplay" not in text and text.count("Icon=") == 1 and "ClipEmEditor.png" in text
    mtime = os.path.getmtime(path)
    assert clip_browser.ensure_app_desktop_entry(directory=str(tmp_path)) == path
    assert os.path.getmtime(path) == mtime  # unchanged - not rewritten
    config["editor_menu_shortcut"] = False  # uninstalled in Settings: only the window's icon
    clip_browser.ensure_app_desktop_entry(directory=str(tmp_path))
    assert "NoDisplay=true" in open(path, encoding="utf-8").read()


def test_window_app_id_matches_the_desktop_entry():
    with open(os.path.join(clip_browser.EDITOR_APP_DIR, "package.json"), encoding="utf-8") as f:
        package = json.load(f)
    assert package["desktopName"] == clip_browser.DESKTOP_ID + ".desktop"
    assert os.path.isfile(os.path.join(clip_browser.EDITOR_APP_DIR, package["main"]))


def test_page_and_clip_list(server):
    status, headers, body = _get(server, "")
    assert status == 200 and headers["Content-Type"].startswith("text/html") and b"editor.js" in body
    status, _headers, body = _get(server, "api/clips")
    data = json.loads(body)
    assert [c["name"] for c in data["clips"]] == ["a.mp4"]
    assert data["clips"][0]["tracks_file"] == "a-tracks.mkv" and data["clips"][0]["duration"] == 12.0


def test_clips_are_listed_with_their_game_and_an_export_with_its_clips(server, tmp_path, monkeypatch):
    monkeypatch.setattr(clip_browser.clip_naming, "load", lambda: dict(clip_browser.clip_naming.DEFAULTS))
    clips = tmp_path / "clips"
    _touch(clips, "Replay-2026-10-25-21-50-07-Deadlock.mp4", b"x", mtime=200)
    _touch(clips, "Replay-2026-10-25-21-50-07-Deadlock-discord.mp4", b"x", mtime=300)
    games = {c["name"]: c["game"] for c in json.loads(_get(server, "api/clips")[2])["clips"]}
    assert games == {"a.mp4": None, "Replay-2026-10-25-21-50-07-Deadlock.mp4": "Deadlock",
                     "Replay-2026-10-25-21-50-07-Deadlock-discord.mp4": "Deadlock"}


def test_page_and_theme_carry_settings_colors(server, monkeypatch):
    config = {"dark_mode": False, "custom_colors": {"light": {"wave": "#123456"}, "dark": {"wave": "#654321"}}}
    monkeypatch.setattr(clip_browser, "load_run_config", lambda: config)
    _status, _headers, body = _get(server, "")
    assert b'<html lang="en" data-theme="light">' in body
    assert b'<style id="custom-colors">html:root[data-theme] {\n  --wave: #123456;\n}\n</style>' in body
    # Settings saved again: the page's poll sees the change.
    config.update(dark_mode=True)
    theme = json.loads(_get(server, "api/theme")[2])
    assert theme == {"theme": "dark", "css": "html:root[data-theme] {\n  --wave: #654321;\n}\n"}
    config.clear()
    assert json.loads(_get(server, "api/theme")[2]) == {"theme": "dark", "css": ""}


SPLIT_PROBE = """  Duration: 00:00:12.00, start: 0.000000, bitrate: 2000 kb/s
  Stream #0:0: Video: h264 (High), yuv420p(progressive), 1920x1080, 60 fps, 60 tbr, 1k tbn
  Stream #0:1: Audio: aac (LC), 48000 Hz, stereo, fltp (default)
      Metadata:
        title           : Mix
  Stream #0:2: Audio: aac (LC), 48000 Hz, stereo, fltp
      Metadata:
        title           : Mic
  Stream #0:3: Audio: aac (LC), 48000 Hz, stereo, fltp
      Metadata:
        title           : Desktop
"""


@pytest.fixture
def editor(server, tmp_path, monkeypatch):
    """The server's editor, probing the fake clips as a 12 s split-tracks clip."""
    editor = clip_browser.Editor(ffmpeg="ffmpeg", edits_dir=str(tmp_path / "edits"),
                                 tags_path=str(tmp_path / "tags.json"))
    probed = []

    def info(source):
        probed.append(os.path.basename(source))
        return clip_browser.clip_edit.parse_probe(SPLIT_PROBE)

    monkeypatch.setattr(editor, "info", info)
    editor._missing = []
    server.editor = editor
    editor.probed = probed
    return editor


def _post(server, path, body):
    return _get(server, path, {"Content-Type": "application/json"}, json.dumps(body).encode())


def test_project_is_loaded_from_the_tracks_copy_and_saved(server, editor):
    status, _h, body = _get(server, "api/project?name=a.mp4")
    data = json.loads(body)
    assert status == 200 and data["source"] == "a-tracks.mkv" and editor.probed == ["a-tracks.mkv"]
    assert data["info"]["split"] and [t["title"] for t in data["info"]["tracks"]] == ["Mix", "Mic", "Desktop"]
    assert data["project"]["keep"] == [[0.0, 12.0]] and data["missing"] == []
    assert data["discord"]["target_mb"] == 20

    project = data["project"]
    project["keep"] = [[1, 4], [6, 20]]
    project["tracks"][1]["regions"] = [{"start": 2, "end": 3, "db": 6}]
    status, _h, body = _post(server, "api/project", {"name": "a.mp4", "project": project})
    assert status == 200 and json.loads(body)["project"]["keep"] == [[1.0, 4.0], [6.0, 12.0]]
    _status, _h, body = _get(server, "api/project?name=a.mp4")
    saved = json.loads(body)["project"]
    assert saved["keep"] == [[1.0, 4.0], [6.0, 12.0]]
    assert saved["tracks"][1]["regions"] == [{"start": 2.0, "end": 3.0, "db": 6.0, "channel": None}]


def test_project_of_a_missing_clip(server, editor):
    assert _get(server, "api/project?name=nope.mp4")[0] == 404
    assert _get(server, "api/project?name=..%2Fa.mp4")[0] == 404
    assert _post(server, "api/project", {"name": "nope.mp4", "project": {}})[0] == 404


def test_export_needs_a_new_enough_ffmpeg(server, editor):
    editor._missing = ["concat", "matroska"]
    status, _h, body = _post(server, "api/export", {"name": "a.mp4", "preset": "full"})
    assert status == 409 and "update ClipEm" in json.loads(body)["error"]
    assert json.loads(_get(server, "api/project?name=a.mp4")[2])["missing"] == ["concat", "matroska"]


def test_export_starts_the_job_with_safe_names(server, editor, monkeypatch):
    started = []
    monkeypatch.setattr(editor.export_job, "start",
                        lambda steps, outputs, total, cleanup=(), on_done=None, fallback=None:
                        (started.append((steps, outputs, total)), editor.export_job.release()))
    clips = server.folder_fn()
    open(os.path.join(clips, "a-edit.mp4"), "w").close()
    status, _h, _body = _post(server, "api/export", {"name": "a.mp4", "preset": "full"})
    assert status == 200
    steps, outputs, total = started[0]
    assert sorted(os.path.basename(p) for p in outputs.values()) == ["a-edit-2-tracks.mkv", "a-edit-2.mp4"]
    assert all(os.path.basename(p).startswith(".") for p in outputs)  # hidden until done
    assert total == 12.0 and steps[0][0][steps[0][0].index("-i") + 1].endswith("a-tracks.mkv")
    _post(server, "api/export", {"name": "a.mp4", "preset": "discord"})
    assert [os.path.basename(p) for p in started[1][1].values()] == ["a-discord.mp4"]
    status, _h, _body = _post(server, "api/export", {"name": "a.mp4", "preset": "custom",
                                                     "custom": {"height": 2160, "fps": None, "video_kbps": 8000}})
    assert status == 400 and len(started) == 2
    _post(server, "api/export", {"name": "a.mp4", "preset": "discord", "out_name": "a"})
    assert [os.path.basename(p) for p in started[2][1].values()] == ["a-discord.mp4"]  # its own name: suffixed as usual
    _post(server, "api/export", {"name": "a.mp4", "preset": "full", "out_name": "../My: clip.mp4"})
    assert sorted(os.path.basename(p) for p in started[3][1].values()) == ["My clip-tracks.mkv", "My clip.mp4"]
    assert all(os.path.dirname(p) == clips for p in started[3][1].values())


def test_track_routes_check_the_track_number(server, editor):
    assert _get(server, "track/9/a.mp4")[0] == 404
    assert _get(server, "peaks/x/a.mp4")[0] == 404
    assert _get(server, "track/0/missing.mp4")[0] == 404


def test_media_supports_ranges(server):
    status, headers, body = _get(server, "media/a.mp4")
    assert status == 200 and len(body) == 1024 and headers["Accept-Ranges"] == "bytes"
    status, headers, body = _get(server, "media/a.mp4", {"Range": "bytes=10-19"})
    assert status == 206 and body == bytes(range(10, 20))
    assert headers["Content-Range"] == "bytes 10-19/1024"
    status, headers, _body = _get(server, "media/a.mp4", {"Range": "bytes=5000-"})
    assert status == 416 and headers["Content-Range"] == "bytes */1024"


def test_media_refuses_paths_outside_the_folder(server):
    assert _get(server, "media/..%2F..%2Fetc%2Fpasswd")[0] == 404
    assert _get(server, "media/missing.mp4")[0] == 404
    assert _get(server, "thumb/a.mp4")[0] == 404  # no ffmpeg in this fake


def test_opening_an_editor(server, monkeypatch):
    opened = []
    editor = None
    monkeypatch.setattr(clip_browser.editor_install, "external_editor", lambda: editor)
    monkeypatch.setattr(clip_browser.editor_install, "open_in_editor",
                        lambda editor, path, log=None: opened.append((editor, os.path.basename(path))))
    body = json.dumps({"name": "a.mp4"}).encode()
    status, _h, response = _get(server, "api/open", {"Content-Type": "application/json"}, body)
    assert status == 400 and "Settings" in json.loads(response)["error"]

    editor = "/usr/bin/kdenlive"
    status, _h, response = _get(server, "api/open", {"Content-Type": "application/json"}, body)
    assert status == 200 and json.loads(response)["file"] == "a-tracks.mkv"
    assert opened == [("/usr/bin/kdenlive", "a-tracks.mkv")]


def test_last_export_is_listed_with_its_clip(tmp_path):
    clips = tmp_path / "clips"
    clips.mkdir()
    _touch(clips, "a.mp4", b"a", mtime=100)
    _touch(clips, "b.mp4", b"b", mtime=100)
    _touch(clips, "a-edit.mp4", b"e", mtime=200)
    editor = clip_browser.Editor(ffmpeg="ffmpeg", edits_dir=str(tmp_path / "edits"),
                                 exports_path=str(tmp_path / "cache" / "exports.json"))
    editor.record_export(str(clips / "a.mp4"), [str(clips / "a-edit.mp4"), str(clips / "a-edit-tracks.mkv")], now=123)
    editor.record_export(str(clips / "b.mp4"), [str(clips / "b-gone.mp4")], now=5)  # export since deleted
    srv = clip_browser.ClipBrowserServer(lambda: str(clips), token="tok", thumbnailer=FakeThumbnailer(), editor=editor)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        listed = {c["name"]: c["last_export"] for c in json.loads(_get(srv, "api/clips")[2])["clips"]}
    finally:
        srv.shutdown()
        srv.server_close()
    assert listed == {"a.mp4": {"name": "a-edit.mp4", "path": str(clips / "a-edit.mp4"), "time": 123,
                                "in_folder": True},
                      "b.mp4": None, "a-edit.mp4": None}
    assert editor.last_exports(str(tmp_path)) == {}  # another folder's clips


def test_exports_point_back_to_their_clip(tmp_path):
    clips = tmp_path / "clips"
    clips.mkdir()
    for name in ("Replay 1.mp4", "Replay 1-edit.mp4", "Replay 1-discord-2.mp4", "Replay 1-1080p60.mp4",
                 "Replay 1-best.mp4", "Funny moment.mp4", "Replay 2.mp4", "Replay 2-edition.mp4", "Lone-edit.mp4"):
        _touch(clips, name, b"x", mtime=100)
    editor = clip_browser.Editor(ffmpeg="ffmpeg", edits_dir=str(tmp_path / "edits"),
                                 exports_path=str(tmp_path / "exports.json"))
    editor.record_export(str(clips / "Replay 2.mp4"), [str(clips / "Funny moment.mp4")], now=1)  # "Export As"
    names = [p.name for p in clips.iterdir()]
    assert editor.export_origins(str(clips), names) == {
        "Replay 1-edit.mp4": "Replay 1.mp4", "Replay 1-discord-2.mp4": "Replay 1.mp4",
        "Replay 1-1080p60.mp4": "Replay 1.mp4", "Funny moment.mp4": "Replay 2.mp4",
    }  # not "-best" or "-edition" (not export names), nor an export whose clip is gone


def test_clips_are_listed_as_edited_or_exported_even_after_the_export_is_deleted(tmp_path, monkeypatch):
    clips = tmp_path / "clips"
    clips.mkdir()
    for name in ("new.mp4", "edited.mp4", "done.mp4", "old.mp4", "old-discord.mp4"):
        _touch(clips, name, b"x", mtime=100)
    _touch(clips, "done-edit.mp4", b"e", mtime=200)
    editor = clip_browser.Editor(ffmpeg="ffmpeg", edits_dir=str(tmp_path / "edits"),
                                 exports_path=str(tmp_path / "exports.json"))
    project = editor.project_path(str(clips / "edited.mp4"))
    os.makedirs(os.path.dirname(project))
    open(project, "w").close()
    editor.record_export(str(clips / "done.mp4"), [str(clips / "done-edit.mp4")], now=123)
    srv = clip_browser.ClipBrowserServer(lambda: str(clips), token="tok", thumbnailer=FakeThumbnailer(), editor=editor)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def listed():
        return {c["name"]: (c["edited"], c["exported"]) for c in json.loads(_get(srv, "api/clips")[2])["clips"]}

    try:
        assert listed() == {"new.mp4": (False, None), "edited.mp4": (True, None), "done.mp4": (False, 123),
                            "done-edit.mp4": (False, None),
                            "old.mp4": (False, 100),  # no record - its export's named after it
                            "old-discord.mp4": (False, None)}
        (clips / "done-edit.mp4").unlink()  # uploaded and deleted: still exported
        editor.record_export(str(clips / "new.mp4"), [str(clips / "new-edit.mp4")], now=200)  # doesn't forget it
        assert listed()["done.mp4"] == (False, 123)
        monkeypatch.setattr(clip_browser, "move_to_trash", lambda path, system=None: os.remove(path))
        clip_browser.delete_clip(str(clips), "done.mp4", editor)
        _touch(clips, "done.mp4", b"x", mtime=100)  # a new clip by that name hasn't been exported
        assert listed()["done.mp4"] == (False, None)
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_saved_edit_with_nothing_changed_is_not_edited(server, editor):
    clips = server.folder_fn()
    path = os.path.join(clips, "a.mp4")
    mtime = os.path.getmtime(path)
    assert not editor.has_project(path, mtime)
    edited = {"name": "a.mp4", "project": {"fade_in": 1.0}}
    assert _post(server, "api/project", edited)[0] == 200
    assert editor.has_project(path, mtime)
    assert _post(server, "api/project", {**edited, "edited": False})[0] == 200  # Reset
    assert not editor.has_project(path, mtime)
    with open(editor.project_path(path), "w") as f:
        json.dump({"keep": [[0, 1]]}, f)  # saved before edits said
    os.utime(editor.project_path(path), (1, 1))
    assert editor.has_project(path, mtime)


def test_export_as_goes_where_picked_and_can_be_shown(server, editor, tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(editor.export_job, "start", lambda steps, outputs, total, cleanup=(), on_done=None, fallback=None:
                        (started.append((outputs, on_done)), editor.export_job.release()))
    monkeypatch.setattr(editor, "exports_path", str(tmp_path / "exports.json"))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    custom = {"height": None, "fps": None, "video_kbps": 4000}
    status, _h, _b = _post(server, "api/export", {"name": "a.mp4", "preset": "custom", "custom": custom,
                                                  "out_path": str(elsewhere / "My clip")})
    assert status == 200
    outputs, on_done = started[0]
    assert list(outputs.values()) == [str(elsewhere / "My clip.mp4")]
    assert os.path.dirname(next(iter(outputs))) == str(elsewhere)  # the partial is beside it
    for bad in ("relative.mp4", str(tmp_path / "missing" / "x.mp4"), os.path.join(server.folder_fn(), "a.mp4")):
        assert _post(server, "api/export", {"name": "a.mp4", "preset": "custom", "custom": custom,
                                            "out_path": bad})[0] == 400

    (elsewhere / "My clip.mp4").write_bytes(b"x")
    shown = []
    monkeypatch.setattr(clip_browser, "reveal_in_file_manager", shown.append)
    path = str(elsewhere / "My clip.mp4")
    assert _post(server, "api/reveal", {"path": path})[0] == 404  # not one of ours yet
    on_done([path])
    assert _post(server, "api/reveal", {"path": path})[0] == 200 and shown == [path]


def test_export_job_reports_its_files_when_done(tmp_path):
    partial, final = tmp_path / ".x.mp4.partial", tmp_path / "x.mp4"
    partial.write_bytes(b"x")
    done = []
    job = clip_edit.ExportJob()
    job._run([], {str(partial): str(final)}, 1.0, (), on_done=done.append)
    assert job.status["state"] == "done" and done == [[str(final)]]
    assert job.status["sizes"] == [1]  # the page shows the real size


def test_playing_and_revealing_an_export(server, monkeypatch):
    calls = []
    monkeypatch.setattr(clip_browser, "open_with_default_app", lambda path: calls.append(("play", path)))
    monkeypatch.setattr(clip_browser, "reveal_in_file_manager", lambda path: calls.append(("reveal", path)))
    assert _post(server, "api/play", {"name": "a.mp4"})[0] == 200
    assert _post(server, "api/reveal", {"name": "a.mp4"})[0] == 200
    assert [(what, os.path.basename(path)) for what, path in calls] == [("play", "a.mp4"), ("reveal", "a.mp4")]
    assert _post(server, "api/play", {"name": "../a.mp4"})[0] == 404
    assert _post(server, "api/play", {"name": "gone.mp4"})[0] == 404
    assert len(calls) == 2


def test_copy_asks_for_a_clips_full_path(server):
    status, _h, body = _post(server, "api/path", {"name": "a.mp4"})
    assert status == 200 and os.path.basename(json.loads(body)["path"]) == "a.mp4"
    assert _post(server, "api/path", {"name": "../a.mp4"})[0] == 404
    assert _post(server, "api/path", {"name": "gone.mp4"})[0] == 404


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_real_thumbnail_and_duration(tmp_path):
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=640x360:d=2",
                    "-c:v", "libx264", str(clip)], check=True)
    thumbs = clip_browser.Thumbnailer(ffmpeg=shutil.which("ffmpeg"), cache_dir=str(tmp_path / "thumbs"))
    assert thumbs.info(str(clip)) == {}
    jpg = thumbs.thumbnail(str(clip))
    assert jpg and open(jpg, "rb").read(2) == b"\xff\xd8"
    assert abs(thumbs.info(str(clip))["duration"] - 2.0) < 0.1
    assert thumbs.thumbnail(str(clip)) == jpg  # cached


# ---------------------------------------------------------------------------
# Window and editors
# ---------------------------------------------------------------------------

def test_window_command_runs_clipems_own_window_app(monkeypatch):
    monkeypatch.setattr(clip_browser.editor_window, "linux_needs_no_sandbox", lambda root: False)
    cmd = clip_browser.window_command("/app/editor-window/clipem-editor", "Linux")
    assert cmd[:2] == ["/app/editor-window/clipem-editor", clip_browser.EDITOR_APP_DIR]
    assert not any("http" in arg for arg in cmd)  # other users can read a command line
    assert f"--clipem-profile={clip_browser.EDITOR_PROFILE_DIR}" in cmd and "--no-sandbox" not in cmd
    assert any(arg.startswith("--clipem-icon=") and arg.endswith("ClipEmEditor.png") for arg in cmd)
    monkeypatch.setattr(clip_browser.editor_window, "linux_needs_no_sandbox", lambda root: True)
    assert "--no-sandbox" in clip_browser.window_command("/x/clipem-editor", "Linux")
    windows = clip_browser.window_command("C:/x/ClipEm Editor.exe", "Windows")
    assert windows[-1].endswith("ClipEmEditor.ico") and "--no-sandbox" not in windows


def test_window_runs_as_electron_not_node(monkeypatch):
    monkeypatch.setenv("ELECTRON_RUN_AS_NODE", "1")
    env = clip_browser.window_env("http://127.0.0.1:1/x/#t")
    assert "ELECTRON_RUN_AS_NODE" not in env and env["CLIPEM_EDITOR_URL"] == "http://127.0.0.1:1/x/#t"


def test_editor_label_and_command():
    assert editor_install.editor_label("C:\\Program Files\\Resolve\\Resolve.exe") == "Resolve"
    assert editor_install.editor_label("/Applications/DaVinci Resolve.app") == "DaVinci Resolve"
    assert editor_install.editor_label("/opt/kdenlive.AppImage") == "kdenlive"
    assert editor_install.editor_command("/Applications/Kdenlive.app", "/c/a.mkv", "Darwin") == \
        ["open", "-a", "/Applications/Kdenlive.app", "/c/a.mkv"]
    assert editor_install.editor_command("/usr/bin/kdenlive", "/c/a.mkv", "Linux") == ["/usr/bin/kdenlive", "/c/a.mkv"]


def test_open_in_editor_reports_an_editor_that_dies(tmp_path, monkeypatch):
    monkeypatch.setattr(editor_install, "EDITOR_LOG_PATH", str(tmp_path / "editor.log"))
    exe = fake_program(tmp_path, "editor", "cannot open display", 2)
    with pytest.raises(editor_install.EditorError, match="cannot open display"):
        editor_install.open_in_editor(exe, "/clips/a.mkv", system="Linux")



def test_quit_closes_the_window_and_cancels_the_export(server, monkeypatch):
    window = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setitem(clip_browser._window, "proc", window)
    monkeypatch.setattr(clip_browser, "_quitting", threading.Event())
    cancelled = []
    monkeypatch.setattr(server.editor.export_job, "cancel", lambda: cancelled.append(True))
    server.on_quit = lambda: clip_browser.quit_editor(server)
    status, _h, _body = _post(server, "api/quit", {})
    assert status == 200
    assert window.wait(timeout=5) is not None and cancelled == [True]
    assert clip_browser._quitting.is_set()
    assert _get(server, "../api/quit")[0] == 404  # needs the token like every API


def test_delete_moves_the_clip_and_its_copies_to_the_trash(server, editor, monkeypatch):
    clips = server.folder_fn()
    _touch(pathlib.Path(clips), "a-small.mp4", b"small", mtime=102)
    project = editor.project_path(os.path.join(clips, "a.mp4"))
    os.makedirs(os.path.dirname(project), exist_ok=True)
    open(project, "w").close()
    trashed = []
    monkeypatch.setattr(clip_browser, "move_to_trash", lambda path, system=None: trashed.append(path) or os.remove(path))
    status, _h, body = _post(server, "api/delete", {"name": "a.mp4"})
    assert status == 200
    assert sorted(json.loads(body)["files"]) == ["a-small.mp4", "a-tracks.mkv", "a.mp4"]
    assert trashed[-1] == project
    assert sorted(os.path.basename(p) for p in trashed[:-1]) == ["a-small.mp4", "a-tracks.mkv", "a.mp4"]
    assert not os.path.exists(project)
    assert _post(server, "api/delete", {"name": "a.mp4"})[0] == 404
    assert _post(server, "api/delete", {"name": "../a.mp4"})[0] == 404


def test_delete_waits_for_an_export(server, editor, monkeypatch):
    monkeypatch.setattr(editor.export_job, "running", lambda: True)
    assert _post(server, "api/delete", {"name": "a.mp4"})[0] == 409
    assert os.path.exists(os.path.join(server.folder_fn(), "a.mp4"))


def test_rename_moves_the_clip_its_copies_its_edit_and_its_export_record(server, editor, tmp_path):
    clips = pathlib.Path(server.folder_fn())
    _touch(clips, "a-small.mp4", b"small", mtime=102)
    editor.exports_path = str(tmp_path / "exports.json")
    _touch(clips, "a-discord.mp4", b"export", mtime=103)
    editor.record_export(str(clips / "a.mp4"), [str(clips / "a-discord.mp4")])
    _status, _h, body = _get(server, "api/project?name=a.mp4")
    project = json.loads(body)["project"]
    project["master_db"] = -3.0
    assert _post(server, "api/project", {"name": "a.mp4", "project": project})[0] == 200
    old_project = editor.project_path(str(clips / "a.mp4"))
    _touch(clips, "a-1080p60.mp4", b"older export", mtime=99)  # found by its name
    _touch(clips, "a2.mp4", b"another clip", mtime=98)

    status, _h, body = _post(server, "api/rename", {"name": "a.mp4", "to": " Big Win.mp4 "})
    assert status == 200 and json.loads(body) == {"name": "Big Win.mp4"}
    assert sorted(os.listdir(clips)) == ["Big Win-1080p60.mp4", "Big Win-discord.mp4", "Big Win-small.mp4",
                                         "Big Win-tracks.mkv", "Big Win.mp4", "a2.mp4"]
    assert os.path.getmtime(clips / "Big Win.mp4") == 100
    assert not os.path.exists(old_project)
    _status, _h, body = _get(server, "api/project?name=Big%20Win.mp4")
    assert json.loads(body)["project"]["master_db"] == -3.0
    listed = {c["name"]: c for c in json.loads(_get(server, "api/clips")[2])["clips"]}
    assert listed["Big Win.mp4"]["last_export"]["name"] == "Big Win-discord.mp4"
    assert listed["Big Win-1080p60.mp4"]["exported_from"]["name"] == "Big Win.mp4"
    assert listed["a2.mp4"]["exported_from"] is None
    assert _post(server, "api/rename", {"name": "Big Win.mp4", "to": "Big Win"})[2] == b'{"name": "Big Win.mp4"}'


def test_rename_refuses_names_that_are_taken_or_empty_and_clips_still_being_saved(server, editor):
    clips = pathlib.Path(server.folder_fn())
    _touch(clips, "b.mp4", mtime=50)
    _touch(clips, "c-discord.mp4", mtime=50)  # what a-discord.mp4 would become
    _touch(clips, "a-discord.mp4", mtime=60)
    for to in ("b", "B", "b-tracks", "  ", "../", "c"):
        status, _h, body = _post(server, "api/rename", {"name": "a.mp4", "to": to})
        assert status == 409, to
    assert _post(server, "api/rename", {"name": "nope.mp4", "to": "c"})[0] == 404
    _touch(clips, "a-small.mp4.partial")
    assert b"still being saved" in _post(server, "api/rename", {"name": "a.mp4", "to": "d"})[2]
    os.remove(clips / "a-small.mp4.partial")
    os.utime(clips / "a.mp4")  # just saved
    assert b"still being saved" in _post(server, "api/rename", {"name": "a.mp4", "to": "d"})[2]
    assert sorted(os.listdir(clips)) == ["a-discord.mp4", "a-tracks.mkv", "a.mp4", "b.mp4", "c-discord.mp4"]


def test_rename_puts_back_what_it_renamed_when_a_copy_cant_be(server, editor, monkeypatch):
    clips = pathlib.Path(server.folder_fn())
    real = os.rename

    def rename(old, new):
        if old.endswith("-tracks.mkv"):
            raise OSError("in use")
        real(old, new)

    monkeypatch.setattr(clip_browser.os, "rename", rename)
    status, _h, body = _post(server, "api/rename", {"name": "a.mp4", "to": "c"})
    assert status == 500 and b"in use" in body
    assert sorted(os.listdir(clips)) == ["a-tracks.mkv", "a.mp4"]


def test_rename_waits_for_an_export(server, editor, monkeypatch):
    monkeypatch.setattr(editor.export_job, "running", lambda: True)
    assert _post(server, "api/rename", {"name": "a.mp4", "to": "c"})[0] == 409
    assert os.path.exists(os.path.join(server.folder_fn(), "a.mp4"))


# --- Tags, Delete All and Move All -------------------------------------------------

def _listed(server):
    data = json.loads(_get(server, "api/clips")[2])
    return {c["name"]: c for c in data["clips"]}, data["known_tags"]


def _tags(server):
    return {name: clip["tags"] for name, clip in _listed(server)[0].items()}


def test_clips_are_listed_with_their_tags(server, editor, tmp_path):
    clips = pathlib.Path(server.folder_fn())
    editor.exports_path = str(tmp_path / "exports.json")
    _touch(clips, "b.mp4", mtime=90)
    _touch(clips, "a-discord.mp4", b"export", mtime=103)
    editor.record_export(str(clips / "a.mp4"), [str(clips / "a-discord.mp4")], now=150)
    listed, known = _listed(server)
    assert {n: c["tags"] for n, c in listed.items()} == {
        "a-discord.mp4": ["Exported Video"], "a.mp4": ["Edited And Exported"], "b.mp4": ["Not Exported"]}
    assert known == ["Not Exported", "Edited Not Exported", "Edited And Exported", "Exported Video"]
    assert all("auto" in c and "stamp" not in c for c in listed.values())


def test_tags_are_set_on_several_clips_at_once(server, editor):
    clips = pathlib.Path(server.folder_fn())
    _touch(clips, "b.mp4", mtime=90)
    _touch(clips, "c.mp4", mtime=80)
    status, _h, body = _post(server, "api/tags", {"names": ["a.mp4", "b.mp4"], "add": ["Funny", " clutch "]})
    data = json.loads(body)
    assert status == 200 and data["clips"] == {"a.mp4": ["Not Exported", "Funny", "clutch"],
                                               "b.mp4": ["Not Exported", "Funny", "clutch"]}
    assert data["known_tags"][4:] == ["Funny", "clutch"]
    _post(server, "api/tags", {"names": ["b.mp4", "c.mp4", "gone.mp4"], "add": ["CLUTCH"], "remove": ["funny"]})
    assert _tags(server) == {"a.mp4": ["Not Exported", "Funny", "clutch"], "b.mp4": ["Not Exported", "clutch"],
                             "c.mp4": ["Not Exported", "clutch"]}
    assert _post(server, "api/tags", {"names": ["gone.mp4"], "add": ["x"]})[0] == 404
    assert _post(server, "api/tags", {"names": "a.mp4", "add": ["x"]})[0] == 400
    assert _post(server, "api/tags", {"names": ["a.mp4"], "add": "x"})[0] == 400


def test_a_built_in_tag_taken_off_comes_back_with_the_next_edit(server, editor):
    _status, _h, body = _get(server, "api/project?name=a.mp4")
    project = json.loads(body)["project"]
    project["master_db"] = -3.0
    assert _post(server, "api/project", {"name": "a.mp4", "project": project})[0] == 200
    assert _tags(server)["a.mp4"] == ["Not Exported", "Edited Not Exported"]
    _post(server, "api/tags", {"names": ["a.mp4"], "remove": ["Edited Not Exported"]})
    assert _tags(server)["a.mp4"] == ["Not Exported"]
    # The same edit saved again (the window closing) isn't a new edit.
    assert _post(server, "api/project", {"name": "a.mp4", "project": project})[0] == 200
    assert _tags(server)["a.mp4"] == ["Not Exported"]
    project["master_db"] = -4.0
    assert _post(server, "api/project", {"name": "a.mp4", "project": project})[0] == 200
    assert _tags(server)["a.mp4"] == ["Not Exported", "Edited Not Exported"]


def test_a_saved_edit_keeps_when_it_last_changed(tmp_path, monkeypatch):
    editor = clip_browser.Editor(ffmpeg="ffmpeg", edits_dir=str(tmp_path / "edits"))
    monkeypatch.setattr(editor, "assets", lambda: {})
    clip = _touch(tmp_path, "a.mp4", mtime=100)
    info = clip_edit.parse_probe(SPLIT_PROBE)
    project = clip_edit.default_project(info)
    monkeypatch.setattr(clip_browser.time, "time", lambda: 1000.0)
    editor.save_project(str(clip), info, project)
    assert editor.edited_at(str(clip), 100.0) == 1000.0
    monkeypatch.setattr(clip_browser.time, "time", lambda: 2000.0)
    editor.save_project(str(clip), info, project)  # the same edit
    assert editor.edited_at(str(clip), 100.0) == 1000.0
    editor.save_project(str(clip), info, {**project, "master_db": -2.0})
    assert editor.edited_at(str(clip), 100.0) == 2000.0
    editor.save_project(str(clip), info, project, edited=False)  # reset: not edited
    assert editor.edited_at(str(clip), 100.0) is None
    assert editor.edited_at(str(tmp_path / "none.mp4"), 100.0) is None


def test_forgetting_a_tag_takes_it_off_every_clip(server, editor):
    clips = pathlib.Path(server.folder_fn())
    _touch(clips, "b.mp4", mtime=90)
    _post(server, "api/tags", {"names": ["a.mp4", "b.mp4"], "add": ["Funny", "Keep"]})
    status, _h, body = _post(server, "api/tag-forget", {"tag": "funny"})
    assert status == 200 and json.loads(body)["clips"] == 2 and "Funny" not in json.loads(body)["known_tags"]
    assert _tags(server) == {"a.mp4": ["Not Exported", "Keep"], "b.mp4": ["Not Exported", "Keep"]}
    assert _post(server, "api/tag-forget", {"tag": "Not Exported"})[0] == 409


def test_tags_follow_a_rename_and_go_with_a_delete(server, editor, monkeypatch):
    clips = pathlib.Path(server.folder_fn())
    _post(server, "api/tags", {"names": ["a.mp4"], "add": ["Funny"]})
    assert _post(server, "api/rename", {"name": "a.mp4", "to": "b"})[0] == 200
    assert _tags(server) == {"b.mp4": ["Not Exported", "Funny"]}
    monkeypatch.setattr(clip_browser, "move_to_trash", lambda path, system=None: os.remove(path))
    assert _post(server, "api/delete", {"name": "b.mp4"})[0] == 200
    _touch(clips, "b.mp4", mtime=100)  # a new clip by that name has no tags
    assert _tags(server) == {"b.mp4": ["Not Exported"]}


def test_undo_delete_keeps_edits_and_never_overwrites_a_new_recording(server, editor, tmp_path, monkeypatch):
    monkeypatch.setattr(clip_browser, "move_to_trash", os.remove)
    editor.exports_path = str(tmp_path / "exports.json")
    clips = pathlib.Path(server.folder_fn())
    source = clips / "a.mp4"
    before = source.read_bytes()
    editor.record_export(source, [tmp_path / "out.mp4"], now=110)
    _post(server, "api/tags", {"names": [source.name], "add": ["Keep"]})
    _post(server, "api/project", {"name": source.name, "project": {"markers": [2.5]}})
    result = json.loads(_post(server, "api/delete", {"name": source.name, "undo": True})[2])
    request = {"token": result["undo"]}
    source.write_bytes(b"new")
    assert _post(server, "api/undo-delete", request)[0] == 409
    assert source.read_bytes() == b"new"
    source.unlink()
    assert _post(server, "api/undo-delete", request)[0] == 200
    assert source.read_bytes() == before and (clips / "a-tracks.mkv").read_bytes() == b"mkv"
    assert "Keep" in _tags(server)[source.name]
    assert json.loads(_get(server, "api/project?name=a.mp4")[2])["project"]["markers"] == [2.5]
    assert clip_browser.load_json(editor.exports_path)[str(source)]["time"] == 110
    assert _post(server, "api/undo-delete", request)[0] == 409


def test_delete_all_moves_every_clip_and_its_copies_to_the_trash(server, editor, monkeypatch):
    clips = pathlib.Path(server.folder_fn())
    _touch(clips, "b.mp4", mtime=90)
    _touch(clips, "c.mp4", mtime=80)
    trashed = []
    monkeypatch.setattr(clip_browser, "move_to_trash", lambda path, system=None: trashed.append(path) or os.remove(path))
    status, _h, body = _post(server, "api/delete-many", {"names": ["a.mp4", "b.mp4", "gone.mp4"]})
    result = json.loads(body)
    assert status == 200 and sorted(result["files"]) == ["a-tracks.mkv", "a.mp4", "b.mp4"]
    assert result["failed"] == [["gone.mp4", "That clip isn't there any more."]]
    assert sorted(os.listdir(clips)) == ["c.mp4"]
    assert _post(server, "api/delete-many", {"names": []})[0] == 400
    assert _post(server, "api/delete-many", {"names": "c.mp4"})[0] == 400


def test_delete_all_waits_for_an_export(server, editor, monkeypatch):
    monkeypatch.setattr(editor.export_job, "running", lambda: True)
    assert _post(server, "api/delete-many", {"names": ["a.mp4"]})[0] == 409
    assert os.path.exists(os.path.join(server.folder_fn(), "a.mp4"))


def _move(server, names, to):
    """Move All through the server, waiting for it."""
    status, _h, body = _post(server, "api/move", {"names": names, "to": str(to)})
    assert status == 200, body
    deadline = time.monotonic() + 10
    while True:
        state = json.loads(_get(server, "api/move-status")[2])
        if not state["running"]:
            return state
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_move_all_takes_the_clips_copies_exports_edits_records_and_tags(server, editor, tmp_path):
    clips = pathlib.Path(server.folder_fn())
    dest = tmp_path / "dest"
    dest.mkdir()
    editor.exports_path = str(tmp_path / "exports.json")
    _touch(clips, "a-small.mp4", b"small", mtime=102)
    _touch(clips, "a-discord.mp4", b"export", mtime=103)
    editor.record_export(str(clips / "a.mp4"), [str(clips / "a-discord.mp4")])
    _touch(clips, "a-1080p60.mp4", b"older export", mtime=99)  # found by its name
    _touch(clips, "b.mp4", mtime=90)  # not picked
    _status, _h, body = _get(server, "api/project?name=a.mp4")
    project = json.loads(body)["project"]
    project["master_db"] = -3.0
    assert _post(server, "api/project", {"name": "a.mp4", "project": project})[0] == 200
    old_project = editor.project_path(str(clips / "a.mp4"))
    _post(server, "api/tags", {"names": ["a.mp4", "a-discord.mp4"], "add": ["Funny"]})

    state = _move(server, ["a.mp4", "a-discord.mp4"], dest)  # an export picked too: moved once
    assert state["error"] is None and state["result"] == {"moved": ["a.mp4"], "skipped": [], "failed": []}
    assert state["done"] == state["total"] > 0
    assert sorted(os.listdir(clips)) == ["b.mp4"]
    assert sorted(os.listdir(dest)) == ["a-1080p60.mp4", "a-discord.mp4", "a-small.mp4", "a-tracks.mkv", "a.mp4"]
    assert os.path.getmtime(dest / "a.mp4") == 100 and not os.path.exists(old_project)
    server.folder_override = str(dest)  # viewed there now
    _status, _h, body = _get(server, "api/project?name=a.mp4")
    assert json.loads(body)["project"]["master_db"] == -3.0
    listed, _known = _listed(server)
    assert listed["a.mp4"]["last_export"]["name"] == "a-discord.mp4"
    assert listed["a.mp4"]["tags"] == ["Edited And Exported", "Funny"]
    assert listed["a-discord.mp4"]["tags"] == ["Exported Video", "Funny"]


def test_move_all_leaves_a_clip_whose_name_is_taken_there(server, editor, tmp_path):
    clips = pathlib.Path(server.folder_fn())
    dest = tmp_path / "dest"
    dest.mkdir()
    _touch(clips, "b.mp4", mtime=90)
    _touch(dest, "a-tracks.mkv", b"someone else's")
    state = _move(server, ["a.mp4", "b.mp4"], dest)
    assert state["result"] == {"moved": ["b.mp4"], "skipped": ["a.mp4"], "failed": []}
    assert sorted(os.listdir(clips)) == ["a-tracks.mkv", "a.mp4"]
    assert (dest / "a-tracks.mkv").read_bytes() == b"someone else's"


def test_move_all_copies_across_drives_keeping_the_dates(server, editor, tmp_path, monkeypatch):
    clips = pathlib.Path(server.folder_fn())
    dest = tmp_path / "dest"
    dest.mkdir()
    real = os.rename

    def rename(old, new):
        if os.path.dirname(old) != os.path.dirname(new):
            raise OSError(18, "Invalid cross-device link")
        real(old, new)

    monkeypatch.setattr(clip_browser.os, "rename", rename)
    monkeypatch.setattr(clip_browser.clip_move, "_same_drive", lambda path, folder: False)
    state = _move(server, ["a.mp4"], dest)
    assert state["result"]["moved"] == ["a.mp4"]
    assert sorted(os.listdir(clips)) == [] and sorted(os.listdir(dest)) == ["a-tracks.mkv", "a.mp4"]
    assert (dest / "a.mp4").read_bytes() == bytes(range(256)) * 4
    assert os.path.getmtime(dest / "a.mp4") == 100


def test_move_all_across_drives_leaves_a_clip_it_cant_remove(server, editor, tmp_path, monkeypatch):
    clips = pathlib.Path(server.folder_fn())
    dest = tmp_path / "dest"
    dest.mkdir()
    real_rename, real_remove = os.rename, os.remove

    def rename(old, new):
        if os.path.dirname(old) != os.path.dirname(new):
            raise OSError(18, "Invalid cross-device link")
        real_rename(old, new)

    def remove(path):
        if str(path).startswith(str(clips)) and str(path).endswith(".mp4"):
            raise PermissionError(13, "In use")  # open in another program
        real_remove(path)

    monkeypatch.setattr(clip_browser.os, "rename", rename)
    monkeypatch.setattr(clip_browser.os, "remove", remove)
    monkeypatch.setattr(clip_browser.clip_move, "_same_drive", lambda path, folder: False)
    monkeypatch.setattr(clip_browser.time, "sleep", lambda s: None)
    state = _move(server, ["a.mp4"], dest)
    assert state["result"]["failed"] == [["a.mp4", "In use"]]
    assert sorted(os.listdir(clips)) == ["a-tracks.mkv", "a.mp4"] and os.listdir(dest) == []


def test_same_drive_is_told_by_the_device():
    assert clip_browser.clip_move._same_drive(__file__, os.path.dirname(__file__))
    assert clip_browser.clip_move._same_drive("/no/such/file", "/")  # unknown: no copy across


def test_move_all_puts_back_a_clip_it_could_only_partly_move(server, editor, tmp_path, monkeypatch):
    clips = pathlib.Path(server.folder_fn())
    dest = tmp_path / "dest"
    dest.mkdir()
    real = clip_browser.clip_move.replace_file.rename_new

    def rename(old, new, **kwargs):
        if old.endswith("-tracks.mkv"):
            raise PermissionError(13, "In use")
        real(old, new, **kwargs)

    monkeypatch.setattr(clip_browser.clip_move.replace_file, "rename_new", rename)
    monkeypatch.setattr(clip_browser.time, "sleep", lambda s: None)
    _post(server, "api/tags", {"names": ["a.mp4"], "add": ["Funny"]})
    state = _move(server, ["a.mp4"], dest)
    assert state["result"] == {"moved": [], "skipped": [], "failed": [["a.mp4", "In use"]]}
    assert sorted(os.listdir(clips)) == ["a-tracks.mkv", "a.mp4"] and os.listdir(dest) == []
    assert _tags(server)["a.mp4"] == ["Not Exported", "Funny"]


def test_move_all_refuses_a_missing_or_the_same_folder(server, editor, tmp_path):
    clips = server.folder_fn()
    assert _post(server, "api/move", {"names": ["a.mp4"], "to": str(tmp_path / "nope")})[0] == 400
    assert _post(server, "api/move", {"names": ["a.mp4"], "to": "relative"})[0] == 400
    assert _post(server, "api/move", {"names": ["a.mp4"], "to": clips})[0] == 400
    assert _post(server, "api/move", {"names": [], "to": str(tmp_path)})[0] == 400
    with pytest.raises(clip_browser.MoveError):
        clip_browser.move_clips(clips, ["a.mp4"], clips, editor)
    with pytest.raises(clip_browser.MoveError):
        clip_browser.move_clips(clips, ["a.mp4"], str(tmp_path / "nope"), editor)


def test_move_all_refuses_a_folder_inside_clipems_own(server, editor, tmp_path, monkeypatch):
    """Uninstalling or reinstalling deletes it, clips and all."""
    app = tmp_path / "App"
    (app / "cache").mkdir(parents=True)
    monkeypatch.setattr(clip_browser, "APP_DIR", str(app))
    for dest in (app, app / "cache"):
        status, _h, body = _post(server, "api/move", {"names": ["a.mp4"], "to": str(dest)})
        assert status == 400 and b"App folder" in body
        with pytest.raises(clip_browser.MoveError):
            clip_browser.move_clips(server.folder_fn(), ["a.mp4"], str(dest), editor)


def test_a_move_refused_by_the_job_isnt_reported_as_started(server, editor, tmp_path, monkeypatch):
    """Another window's move started meanwhile: its result isn't this one's."""
    dest = tmp_path / "dest"
    dest.mkdir()
    monkeypatch.setattr(editor.move_job, "start", lambda work: False)
    status, _h, body = _post(server, "api/move", {"names": ["a.mp4"], "to": str(dest)})
    assert status == 409 and b"being moved" in body


def test_tags_wait_for_a_move(server, editor, monkeypatch):
    """A clip's tags are kept by its path, which the move is changing."""
    monkeypatch.setattr(editor.move_job, "running", lambda: True)
    status, _h, body = _post(server, "api/tags", {"names": ["a.mp4"], "add": ["Funny"]})
    assert status == 409 and b"being moved" in body
    monkeypatch.setattr(editor.move_job, "running", lambda: False)
    assert _tags(server)["a.mp4"] == ["Not Exported"]


def _other_drive(monkeypatch):
    """Every rename fails as across drives, and _same_drive says so."""
    real = clip_browser.clip_move.replace_file.rename_new

    def across(old, new, **kwargs):
        if os.path.dirname(old) == os.path.dirname(new):
            return real(old, new, **kwargs)
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(clip_browser.clip_move.replace_file, "rename_new", across)
    monkeypatch.setattr(clip_browser.clip_move, "_same_drive", lambda path, folder: False)
    monkeypatch.setattr(clip_browser.time, "sleep", lambda s: None)


def test_a_file_still_open_across_drives_is_copied_once_and_left_where_it_was(tmp_path, monkeypatch):
    """Windows: the copy works but the original can't be removed - not
    copied again for each retry, its bytes taken back, not in both folders."""
    _other_drive(monkeypatch)
    source = _touch(tmp_path, "a.mp4", b"x" * 1000)
    (tmp_path / "dest").mkdir()
    target = tmp_path / "dest" / "a.mp4"
    copies, counted = [], []
    real_copy = clip_browser.clip_move._copy
    monkeypatch.setattr(clip_browser.clip_move, "_copy", lambda *a: (copies.append(a[0]), real_copy(*a)))
    real_remove = os.remove

    def remove(path):
        if os.path.abspath(path) == str(source):
            raise PermissionError(13, "In use")
        real_remove(path)

    monkeypatch.setattr(clip_browser.os, "remove", remove)
    with pytest.raises(PermissionError):
        clip_browser.clip_move._move_file(str(source), str(target), counted.append)
    assert len(copies) == 1 and sum(counted) == 0
    assert source.exists() and not target.exists()


def test_move_all_progress_never_passes_the_total(server, editor, tmp_path, monkeypatch):
    _other_drive(monkeypatch)
    clips = pathlib.Path(server.folder_fn())
    dest = tmp_path / "dest"
    dest.mkdir()
    _touch(clips, "b.mp4", b"y" * 500, mtime=90)
    _touch(dest, "b.mp4", b"there")  # skipped
    seen = []
    result = clip_browser.move_clips(str(clips), ["a.mp4", "b.mp4"], str(dest), editor,
                                     lambda done, total: seen.append((done, total)))
    assert result["moved"] == ["a.mp4"] and result["skipped"] == ["b.mp4"]
    assert all(done <= total for done, total in seen) and seen[-1][0] == seen[-1][1]


def test_a_file_gone_before_its_turn_doesnt_stop_the_move(server, editor, tmp_path, monkeypatch):
    clips = pathlib.Path(server.folder_fn())
    dest = tmp_path / "dest"
    dest.mkdir()
    _touch(clips, "b.mp4", mtime=90)
    _touch(clips, "b-tracks.mkv", mtime=91)
    _touch(dest, "b.mp4", b"there")
    real = clip_browser.clip_move._move_file

    def move_file(path, target, copied):
        (clips / "b-tracks.mkv").unlink(missing_ok=True)  # deleted elsewhere meanwhile
        real(path, target, copied)

    monkeypatch.setattr(clip_browser.clip_move, "_move_file", move_file)
    result = clip_browser.move_clips(str(clips), ["a.mp4", "b.mp4"], str(dest), editor)
    assert result == {"moved": ["a.mp4"], "skipped": ["b.mp4"], "failed": []}


def test_files_stay_put_while_a_move_or_an_export_runs(server, editor, tmp_path, monkeypatch):
    dest = tmp_path / "dest"
    dest.mkdir()
    monkeypatch.setattr(editor.move_job, "running", lambda: True)
    for route, body in (("api/move", {"names": ["a.mp4"], "to": str(dest)}), ("api/delete", {"name": "a.mp4"}),
                        ("api/delete-many", {"names": ["a.mp4"]}), ("api/rename", {"name": "a.mp4", "to": "c"})):
        status, _h, text = _post(server, route, body)
        assert status == 409 and b"being moved" in text, route
    monkeypatch.setattr(editor.move_job, "running", lambda: False)
    monkeypatch.setattr(editor.export_job, "running", lambda: True)
    assert _post(server, "api/move", {"names": ["a.mp4"], "to": str(dest)})[0] == 409
    assert os.listdir(dest) == []


def test_no_export_starts_while_clips_are_being_moved(server, editor, monkeypatch):
    monkeypatch.setattr(editor.move_job, "running", lambda: True)
    status, _h, body = _post(server, "api/export", {"name": "a.mp4", "kind": "full"})
    assert status == 409 and b"being moved" in body


def test_move_all_records_each_clip_as_it_goes(server, editor, tmp_path, monkeypatch):
    """Stopped partway (the editor closing ends its thread): what moved keeps its tags."""
    clips = pathlib.Path(server.folder_fn())
    dest = tmp_path / "dest"
    dest.mkdir()
    _touch(clips, "b.mp4", mtime=90)
    _post(server, "api/tags", {"names": ["a.mp4", "b.mp4"], "add": ["Funny"]})
    real = clip_browser.clip_move._move_file

    def move_file(path, target, copied):
        if os.path.basename(path) == "b.mp4":
            raise RuntimeError("the editor closed")
        real(path, target, copied)

    monkeypatch.setattr(clip_browser.clip_move, "_move_file", move_file)
    with pytest.raises(RuntimeError):
        clip_browser.move_clips(str(clips), ["a.mp4", "b.mp4"], str(dest), editor)
    data = editor.tags.load()
    assert data["clips"][os.path.realpath(dest / "a.mp4")]["tags"] == ["Funny"]
    assert os.path.realpath(clips / "a.mp4") not in data["clips"]


def test_the_move_job_runs_one_move_at_a_time_and_reports_failures():
    job = clip_browser.MoveJob()
    release = threading.Event()
    assert job.start(lambda progress: (progress(1, 2), release.wait(5), {"moved": []})[2])
    assert job.running() and not job.start(lambda progress: None)
    release.set()
    deadline = time.monotonic() + 5
    while job.running():
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert job.status == {"running": False, "done": 1, "total": 2, "result": {"moved": []}, "error": None}

    def fail(progress):
        raise clip_browser.MoveError("That folder isn't there.")

    assert job.start(fail)
    while job.running():
        time.sleep(0.01)
    assert job.status["error"] == "That folder isn't there." and job.status["result"] is None


def test_linux_trash_follows_the_freedesktop_layout(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    for _ in range(2):
        clip = tmp_path / "my clip.mp4"
        clip.write_bytes(b"video")
        clip_browser._trash_linux(str(clip), now=lambda: time.struct_time((2026, 10, 17, 15, 0, 0, 5, 290, 0)))
        assert not clip.exists()
    trash = tmp_path / "data" / "Trash"
    assert sorted(p.name for p in (trash / "files").iterdir()) == ["my clip.2.mp4", "my clip.mp4"]
    info = (trash / "info" / "my clip.mp4.trashinfo").read_text()
    assert info == f"[Trash Info]\nPath={urllib.parse.quote(str(tmp_path / 'my clip.mp4'))}\nDeletionDate=2026-10-17T15:00:00\n"


def test_which_editor_clips_are_edited_in():
    kind, disabled, external = (editor_install.editor_kind, editor_install.editors_disabled,
                                editor_install.external_editor)
    assert kind({}) == "internal" and external({}) is None
    old = {"custom_editor_path": "/usr/bin/kdenlive"}  # set before the choice existed
    assert kind(old) == "external" and external(old) == "/usr/bin/kdenlive"
    chosen_internal = dict(old, clip_editor="internal")
    assert external(chosen_internal) is None  # its path is kept, just not used
    off = dict(old, clip_editor="external", clip_editors_disabled=True)
    assert disabled(off) and external(off) is None
    assert external({"clip_editor": "external", "custom_editor_path": "  "}) is None


# --- Imported files ------------------------------------------------------------

def _post_file(server, name, data):
    request = urllib.request.Request(f"{server.url}api/asset?name={urllib.parse.quote(name)}", data=data, method="POST")
    with urllib.request.urlopen(request) as response:
        return json.loads(response.read())


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_importing_a_file_keeps_it_for_the_editor(tmp_path):
    png = tmp_path / "logo.png"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=blue:s=64x32:d=1", "-frames:v", "1",
                    str(png)], check=True)
    editor = clip_browser.Editor(assets_dir=str(tmp_path / "assets"))
    server = clip_browser.ClipBrowserServer(lambda: str(tmp_path), editor=editor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        data = png.read_bytes()
        asset = _post_file(server, "My Logo.png", data)
        assert asset["kind"] == "image" and asset["name"] == "My Logo.png" and "path" not in asset
        assert (asset["width"], asset["height"]) == (64, 32)
        assert _post_file(server, "again.png", data)["id"] == asset["id"]  # one copy of one file
        with urllib.request.urlopen(f"{server.url}asset/{asset['id']}") as response:
            assert response.read() == data
            assert response.headers["Content-Type"] == "image/png"
        with urllib.request.urlopen(f"{server.url}api/assets") as response:
            assert [a["id"] for a in json.loads(response.read())["assets"]] == [asset["id"]]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_clip_in_the_folder_can_be_imported_by_name(tmp_path):
    clip = tmp_path / "Replay 1.ts"  # OBS can record MPEG-TS
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=blue:s=64x32:d=1", "-f", "lavfi",
                    "-i", "sine=d=1", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(clip)], check=True)
    editor = clip_browser.Editor(assets_dir=str(tmp_path / "assets"))
    server = clip_browser.ClipBrowserServer(lambda: str(tmp_path), token="tok", editor=editor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _h, body = _post(server, "api/asset-clip", {"name": "Replay 1.ts"})
        asset = json.loads(body)
        assert status == 200 and asset["kind"] == "video" and asset["has_audio"] and asset["name"] == "Replay 1.ts"
        assert (tmp_path / "assets" / asset["id"]).read_bytes() == clip.read_bytes()
        assert _post(server, "api/asset-clip", {"name": "../Replay 1.ts"})[0] == 404
        assert _post(server, "api/asset-clip", {"name": "gone.mp4"})[0] == 404
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("name, data", [("notes.txt", b"hello"), ("fake.png", b"not a picture")])
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_file_that_cant_be_used_is_refused_and_not_kept(tmp_path, name, data):
    editor = clip_browser.Editor(assets_dir=str(tmp_path / "assets"))
    with pytest.raises(ValueError):
        editor.import_asset(io.BytesIO(data), len(data), name)
    assert editor.assets() == {} and not (tmp_path / "assets" / name).exists()
    if (tmp_path / "assets").exists():
        assert os.listdir(tmp_path / "assets") == []


def test_only_kept_assets_are_served(tmp_path):
    editor = clip_browser.Editor(assets_dir=str(tmp_path / "assets"))
    server = clip_browser.ClipBrowserServer(lambda: str(tmp_path), editor=editor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"{server.url}asset/..%2F..%2Frun_config.json")
        assert error.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def _asset(editor, name="a.png", when=None):
    """An import, without ffmpeg."""
    asset_id = hashlib.sha256(name.encode()).hexdigest()[:32] + ".png"
    os.makedirs(editor.assets_dir, exist_ok=True)
    path = os.path.join(editor.assets_dir, asset_id)
    pathlib.Path(path).write_bytes(b"x")
    pathlib.Path(path + ".json").write_text(json.dumps({"name": name, "kind": "image", "duration": None,
                                                        "width": 10, "height": 10, "has_audio": False}))
    if when is not None:
        os.utime(path, (when, when))
    return asset_id


def _edit_using(editor, tmp_path, asset_id, clip_exists=True):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    info = {"duration": 10.0, "width": 100, "height": 100, "fps": 30.0, "video_codec": "h264", "mark": None,
            "audio": []}
    item = {"asset": asset_id, "start": 0, "in": 0, "out": 2}
    editor.save_project(str(clip), info, {"layers": [{"kind": "video", "items": [item]}]})
    if not clip_exists:
        clip.unlink()


def test_an_import_in_use_is_kept_and_an_unused_one_can_go(tmp_path):
    editor = clip_browser.Editor(ffmpeg="ffmpeg", edits_dir=str(tmp_path / "edits"),
                                 assets_dir=str(tmp_path / "assets"))
    used, unused = _asset(editor, "used.png"), _asset(editor, "unused.png")
    _edit_using(editor, tmp_path, used)
    assert editor.assets_in_use() == {used}
    with pytest.raises(ValueError):
        editor.remove_asset(used)
    editor.remove_asset(unused)
    assert set(editor.assets()) == {used}
    assert sorted(os.listdir(tmp_path / "assets")) == [used, used + ".json"]


def test_an_edit_of_a_clip_thats_gone_doesnt_keep_its_imports(tmp_path):
    editor = clip_browser.Editor(ffmpeg="ffmpeg", edits_dir=str(tmp_path / "edits"),
                                 assets_dir=str(tmp_path / "assets"))
    asset = _asset(editor)
    _edit_using(editor, tmp_path, asset, clip_exists=False)
    assert editor.prune_assets() == 1 and editor.assets() == {}


def test_only_old_unused_imports_go_by_themselves(tmp_path):
    editor = clip_browser.Editor(ffmpeg="ffmpeg", edits_dir=str(tmp_path / "edits"),
                                 assets_dir=str(tmp_path / "assets"))
    now = 1_000_000_000
    old = _asset(editor, "old.png", when=now - 31 * 86400)
    recent = _asset(editor, "recent.png", when=now - 86400)
    used = _asset(editor, "used.png", when=now - 31 * 86400)
    _edit_using(editor, tmp_path, used)
    assert editor.prune_assets(clip_browser.ASSET_KEEP_DAYS, now=now) == 1
    assert set(editor.assets()) == {recent, used} and old not in editor.assets()


def test_a_path_is_no_asset_id(tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    editor = clip_browser.Editor(ffmpeg="ffmpeg", edits_dir=str(tmp_path / "edits"),
                                 assets_dir=str(tmp_path / "assets"))
    editor.remove_asset("../outside.json")
    assert outside.exists()


@pytest.mark.parametrize("name, copied", [("a.flv", True), ("a.gif", True), ("a.mp4", False)])
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_video_the_window_cant_play_gets_a_preview_copy(tmp_path, name, copied):
    source = tmp_path / name
    codec = ["-c:v", "libx264", "-pix_fmt", "yuv420p"] if name != "a.gif" else []
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=66x34:r=10:d=1", *codec,
                    str(source)], check=True)
    editor = clip_browser.Editor(assets_dir=str(tmp_path / "assets"), track_dir=str(tmp_path / "tracks"))
    data = source.read_bytes()
    asset = editor.import_asset(io.BytesIO(data), len(data), name)
    played = editor.asset_preview(asset)
    assert (played != asset["path"]) == copied
    if copied:
        info = clip_edit.probe("ffmpeg", played)
        assert info["video_codec"] == "h264" and info["height"] % 2 == 0 and abs(info["duration"] - 1) < 0.3
        editor.remove_asset(asset["id"])
        assert not os.path.exists(played)


def test_send_bug_report_from_the_page_opens_the_report_window(server, monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(clip_browser, "LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(clip_browser.subprocess, "Popen", lambda cmd, **kwargs: started.append(cmd))
    status, _h, _body = _post(server, "api/bug-report", {"title": "ClipEm Editor", "message": "Export failed: x" * 1000})
    assert status == 200 and len(started) == 1
    cmd = started[0]
    assert cmd[1] == clip_browser.BUG_REPORT_DIALOG_SCRIPT and os.path.isfile(cmd[1])
    assert cmd[cmd.index("--title") + 1] == "ClipEm Editor"
    assert len(cmd[cmd.index("--message") + 1]) == clip_browser.BUG_REPORT_MAX_CHARS


def test_a_clip_being_played_can_be_replaced(server, monkeypatch, tmp_path):
    # The player can hold a response open for minutes; on Windows, a clip open
    # that long couldn't be finished (replaced) once it was saved.
    import socket

    size = 64 * 1024 * 1024  # far more than the sockets' buffers hold
    monkeypatch.setattr(clip_browser, "CHUNK_BYTES", 64 * 1024)
    clip = tmp_path / "clips" / "big.mp4"
    clip.write_bytes(b"o" * size)
    with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5) as sock:
        sock.sendall(b"GET /tok/media/big.mp4 HTTP/1.1\r\nHost: x\r\n\r\n")
        received = sock.recv(4096)  # and no more for now: the server is left stuck sending the rest
        assert b" 200 " in received.split(b"\r\n")[0]
        time.sleep(0.5)
        partial = tmp_path / "clips" / "big.mp4.partial"
        partial.write_bytes(b"n" * 1000)
        os.replace(partial, clip)  # what finishing a clip does
        while data := sock.recv(1024 * 1024):
            received += data
    body = received.split(b"\r\n\r\n", 1)[1]
    assert 0 < len(body) < size and set(body) == {ord("o")}  # stopped short, never the new file's bytes


def test_which_videos_the_window_plays_as_they_are():
    assert clip_edit.plays_in_window("a.mp4", "h264") and clip_edit.plays_in_window("a.MKV", "av1")
    assert not clip_edit.plays_in_window("a.ts", "h264") and not clip_edit.plays_in_window("a.flv", "h264")
    assert not clip_edit.plays_in_window("a.mkv", "hevc")  # Chromium decodes it only through some hardware


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
@pytest.mark.parametrize("name, codec, copied", [
    ("a.ts", "libx264", True), ("a.flv", "libx264", True), ("a.mkv", "libx265", True), ("a.mp4", "libx264", False),
])
def test_a_clip_the_window_cant_play_is_played_from_a_preview_copy(tmp_path, name, codec, copied):
    folder = tmp_path / "clips"
    folder.mkdir()
    clip = folder / name
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=2",
                    "-f", "lavfi", "-i", "sine=d=2", "-c:v", codec, "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(clip)], check=True)
    assert [c["name"] for c in clip_browser.list_clips(str(folder))] == [name]  # listed, .ts too
    editor = clip_browser.Editor(ffmpeg=shutil.which("ffmpeg"), track_dir=str(tmp_path / "tracks"))
    played = editor.playable(str(clip))
    assert (played != str(clip)) == copied
    if copied:
        info = clip_edit.probe("ffmpeg", played)
        assert played.endswith(".mp4") and info["video_codec"] == "h264"
        assert info["duration"] == pytest.approx(clip_edit.probe("ffmpeg", str(clip))["duration"], abs=0.1)
        assert editor.playable(str(clip)) == played  # made once
        os.utime(clip, (1, 1))
        assert editor.playable(str(clip)) != played  # a new copy once the clip changes


def test_the_editor_prunes_its_caches(tmp_path):
    editor = clip_browser.Editor(track_dir=str(tmp_path / "tracks"), peaks_dir=str(tmp_path / "peaks"))
    for folder, name in (("tracks", "a-1.m4a"), ("peaks", "a-1-v3.json")):
        (tmp_path / folder).mkdir()
        path = tmp_path / folder / name
        path.write_bytes(b"x" * 5)
        os.utime(path, (1, 1))
    assert editor.prune_caches() == (2, 10)
    assert clip_browser.Editor(track_dir=str(tmp_path / "none"), peaks_dir=str(tmp_path / "none")).prune_caches() == (0, 0)


def test_thumbnails_unused_for_a_while_go_but_not_the_clip_lists(tmp_path):
    folder, cache = tmp_path / "clips", tmp_path / "thumbs"
    folder.mkdir()
    cache.mkdir()
    shown = _touch(folder, "shown.mp4", b"v", mtime=100)
    thumbs = clip_browser.Thumbnailer(ffmpeg="", cache_dir=str(cache))
    gone = tmp_path / "gone.mp4"  # a clip deleted since, or from another folder
    gone.write_bytes(b"v")
    for clip in (shown, gone):
        for path in thumbs.paths(str(clip)):
            with open(path, "w") as f:
                f.write("{}")
            os.utime(path, (1, 1))  # not used for decades
    old_gone = thumbs.paths(str(gone))
    assert thumbs.prune(str(folder)) == (2, 4)
    assert all(os.path.exists(path) for path in thumbs.paths(str(shown)))
    assert not any(os.path.exists(path) for path in old_gone)


def test_a_thumbnail_served_counts_as_used_and_a_half_pruned_one_is_made_again(tmp_path):
    cache = tmp_path / "thumbs"
    cache.mkdir()
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"v")
    made = []

    def run(cmd, **_kwargs):
        made.append(cmd)
        with open(cmd[-1], "wb") as f:
            f.write(b"jpg")
        return subprocess.CompletedProcess(cmd, 0, "", "Duration: 00:00:05.00,")

    thumbs = clip_browser.Thumbnailer(ffmpeg="ffmpeg", cache_dir=str(cache), run=run)
    jpg, meta = thumbs.paths(str(clip))
    assert thumbs.thumbnail(str(clip)) == jpg and len(made) == 1
    for path in (jpg, meta):
        os.utime(path, (1, 1))
    assert thumbs.thumbnail(str(clip)) == jpg and len(made) == 1  # served: used now
    assert thumbs.prune() == (0, 0)
    os.remove(meta)  # e.g. Windows refused to delete the .jpg alongside it
    assert thumbs.thumbnail(str(clip)) == jpg and len(made) == 2  # made again, its length with it
    assert thumbs.info(str(clip)) == {"duration": 5.0}


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _making_thumbnails(tmp_path, run=None, clock=None):
    """A Thumbnailer whose ffmpeg writes a jpg, and a clip for it."""
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"v")
    made = []

    def make(cmd, **kwargs):
        made.append(kwargs)
        with open(cmd[-1], "wb") as f:
            f.write(b"jpg")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    thumbs = clip_browser.Thumbnailer(ffmpeg="ffmpeg", cache_dir=str(tmp_path / "thumbs"), run=run or make,
                                      clock=clock or time.monotonic)
    return thumbs, str(clip), made


def test_no_thumbnail_starts_while_the_users_requests_run_or_just_after(tmp_path):
    clock = _Clock()
    thumbs, clip, made = _making_thumbnails(tmp_path, clock=clock)
    with thumbs.foreground():
        assert thumbs.thumbnail(clip) == clip_browser.BUSY
    assert thumbs.thumbnail(clip) == clip_browser.BUSY  # and a moment after
    clock.now += clip_browser.FOREGROUND_QUIET + 0.01
    assert thumbs.thumbnail(clip).endswith(".jpg") and len(made) == 1
    thumbs.hold_off(clip_browser.MEDIA_QUIET)  # a clip being opened
    other = tmp_path / "b.mp4"
    other.write_bytes(b"v")
    assert thumbs.thumbnail(str(other)) == clip_browser.BUSY
    assert thumbs.thumbnail(clip).endswith(".jpg")  # one made already is served still
    clock.now += clip_browser.MEDIA_QUIET + 0.01
    assert thumbs.thumbnail(str(other)).endswith(".jpg")


def test_a_thumbnail_never_waits_for_a_job_its_busy(tmp_path):
    started, finish = threading.Event(), threading.Event()

    def slow(cmd, **_kwargs):
        started.set()
        finish.wait(5)
        with open(cmd[-1], "wb") as f:
            f.write(b"jpg")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    thumbs, clip, _made = _making_thumbnails(tmp_path, run=slow)
    others = []
    for index in range(clip_browser.MAX_THUMBNAIL_JOBS):
        path = tmp_path / f"o{index}.mp4"
        path.write_bytes(b"v")
        others.append(str(path))
    jobs = [threading.Thread(target=thumbs.thumbnail, args=(path,)) for path in others[:-1]]
    jobs.append(threading.Thread(target=thumbs.thumbnail, args=(clip,)))
    for job in jobs:
        job.start()
    assert started.wait(5)
    deadline = time.monotonic() + 5
    while len(thumbs._making) < clip_browser.MAX_THUMBNAIL_JOBS and time.monotonic() < deadline:
        time.sleep(0.01)
    assert thumbs.thumbnail(clip) == clip_browser.BUSY  # already being made
    assert thumbs.thumbnail(others[-1]) == clip_browser.BUSY  # every job taken
    finish.set()
    for job in jobs:
        job.join(5)
    assert thumbs.thumbnail(clip).endswith(".jpg") and thumbs.thumbnail(others[-1]).endswith(".jpg")


def test_a_thumbnail_ffmpeg_takes_too_long_on_is_stopped_and_not_tried_again(tmp_path):
    ran = []

    def stuck(cmd, **kwargs):
        ran.append(kwargs)
        with open(cmd[-1], "wb") as f:
            f.write(b"half")
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    thumbs, clip, _made = _making_thumbnails(tmp_path, run=stuck)
    assert thumbs.thumbnail(clip) is None
    assert ran == [ran[0]] and ran[0]["timeout"] == clip_browser.THUMB_TIMEOUT
    assert os.listdir(tmp_path / "thumbs") == []  # its half-made file gone
    assert thumbs.thumbnail(clip) is None and len(ran) == 1  # given up on


def test_a_clip_ffmpeg_cant_make_a_thumbnail_of_is_not_tried_again_until_it_changes(tmp_path):
    ran = []

    def fails(cmd, **kwargs):
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "Invalid data")

    thumbs, clip, _made = _making_thumbnails(tmp_path, run=fails)
    assert thumbs.thumbnail(clip) is None and len(ran) == 2  # at 1s, then 0s
    assert thumbs.thumbnail(clip) is None and len(ran) == 2
    os.utime(clip, (5000, 5000))  # a new recording in its place
    assert thumbs.thumbnail(clip) is None and len(ran) == 4


@pytest.fixture
def thumb_server(tmp_path):
    clips = tmp_path / "clips"
    clips.mkdir()
    _touch(clips, "a.mp4", b"v" * 64, mtime=100)
    thumbs, _clip, made = _making_thumbnails(tmp_path)
    editor = clip_browser.Editor(edits_dir=str(tmp_path / "edits"), exports_path=str(tmp_path / "exports.json"),
                                 tags_path=str(tmp_path / "tags.json"))
    srv = clip_browser.ClipBrowserServer(lambda: str(clips), token="tok", thumbnailer=thumbs, editor=editor)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, made
    srv.shutdown()
    srv.server_close()


def test_the_page_is_told_to_ask_for_a_thumbnail_again_while_the_user_comes_first(thumb_server, monkeypatch):
    server, made = thumb_server
    # Background requests don't hold thumbnails back.
    assert _get(server, "api/clips")[0] == 200
    assert _get(server, "api/move-status")[0] == 200
    status, _h, body = _get(server, "thumb/a.mp4")
    assert status == 200 and body == b"jpg" and len(made) == 1
    shutil.rmtree(server.thumbnailer._cache_dir)
    # Something the user did (any POST): for a moment after, "busy".
    _post(server, "api/tags", {"names": ["a.mp4"], "add": ["Funny"], "remove": []})
    status, headers, _body = _get(server, "thumb/a.mp4")
    assert status == 503 and headers["Retry-After"] == "1" and len(made) == 1
    # Opening a clip too - its start, not all of it.
    server.thumbnailer._quiet_until = 0
    assert _get(server, "media/a.mp4")[0] == 200
    assert _get(server, "thumb/a.mp4")[0] == 503
    server.thumbnailer._quiet_until = 0
    # And while clips are being moved.
    monkeypatch.setattr(server.editor.move_job, "running", lambda: True)
    assert _get(server, "thumb/a.mp4")[0] == 503 and len(made) == 1
    monkeypatch.setattr(server.editor.move_job, "running", lambda: False)
    assert _get(server, "thumb/a.mp4")[0] == 200 and len(made) == 2


@pytest.mark.parametrize("route, user", [
    ("api/project?name=a.mp4", True), ("peaks/0/a.mp4", True), ("track/0/a.mp4", True),
    ("gate/a.mp4", True), ("asset/x", True), ("asset-peaks/x", True),
    ("api/clips", False), ("api/move-status", False), ("api/export-status", False), ("thumb/a.mp4", False),
    ("media/a.mp4", False), ("index.html", False),
])
def test_which_requests_are_the_users_own(route, user):
    handler = clip_browser.Handler.__new__(clip_browser.Handler)
    handler.command, handler.path = "GET", "/tok/" + route
    assert handler._user_request() is user
    handler.command = "POST"
    assert handler._user_request() is True


def test_the_window_folder_dialog_takes_the_pages_title():
    """Move All asks "Move clips to" through the same folder dialog as the
    folder button (editor-window/main.js, preload.js), and can make a new folder."""
    window_dir = os.path.join(TRAY_WIDGET_DIR, "editor-window")
    with open(os.path.join(window_dir, "preload.js"), encoding="utf-8") as f:
        preload = f.read()
    with open(os.path.join(window_dir, "main.js"), encoding="utf-8") as f:
        main = f.read()
    assert 'chooseFolder: (defaultPath, title) => ipcRenderer.invoke("clipem:choose-folder"' in preload
    assert 'title: String(title || "")' in preload
    assert 'typeof options.title === "string" && options.title.slice(0, 80)) || "Choose a clips folder"' in main
    assert 'properties: ["openDirectory", "createDirectory"]' in main


def test_a_new_clip_its_finisher_says_is_done_can_be_renamed_straight_away(server, editor):
    clips = pathlib.Path(server.folder_fn())
    os.utime(clips / "a.mp4")  # just saved
    with pytest.raises(clip_browser.RenameError, match="still being saved"):
        clip_browser.rename_clip(str(clips), "a.mp4", "d", editor)
    assert clip_browser.rename_clip(str(clips), "a.mp4", "d", editor, settled=True) == "d.mp4"
    _touch(clips, "d-small.mp4.partial")  # a copy still being made: never
    with pytest.raises(clip_browser.RenameError, match="still being saved"):
        clip_browser.rename_clip(str(clips), "d.mp4", "e", editor, settled=True)


def test_a_clips_inputs_are_listed_renamed_and_deleted_with_it(server, editor, monkeypatch):
    clips = pathlib.Path(server.folder_fn())
    (clips / "a-inputs.json").write_text("{}")
    (clips / "orphan-inputs.json").write_text("{}")
    listed = {c["name"]: c for c in clip_browser.list_clips(str(clips))}
    assert listed["a.mp4"]["inputs_file"] == "a-inputs.json"
    assert "orphan-inputs.json" not in listed
    os.utime(clips / "a.mp4", (100, 100))
    assert clip_browser.rename_clip(str(clips), "a.mp4", "b", editor, now=1000) == "b.mp4"
    assert (clips / "b-inputs.json").exists() and not (clips / "a-inputs.json").exists()
    trashed = []
    monkeypatch.setattr(clip_browser, "move_to_trash", lambda path, system=None: trashed.append(os.path.basename(path)))
    clip_browser.delete_clip(str(clips), "b.mp4", editor)
    assert "b-inputs.json" in trashed


def test_failed_trash_preserves_saved_project(server, editor):
    folder = server.folder_fn()
    path = pathlib.Path(editor.project_path(os.path.join(folder, "a.mp4")))
    path.parent.mkdir(exist_ok=True)
    path.write_text("saved edit")

    def busy(_path):
        raise PermissionError("busy")

    with pytest.raises(PermissionError):
        clip_browser.delete_clip(folder, "a.mp4", editor, trash=busy, attempts=1)
    assert path.read_text() == "saved edit"


def test_project_identity_binds_same_named_clips_to_folder(server, editor, tmp_path):
    original = json.loads(_get(server, "api/project?name=a.mp4")[2])
    other = tmp_path / "other"
    other.mkdir()
    _touch(other, "a.mp4")
    assert _post(server, "api/folder", {"path": str(other)})[0] == 200
    for route in ("project", "export", "captions-srt", "captions-make"):
        assert _post(server, "api/" + route, {"name": "a.mp4", "key": original["key"]})[0] == 409
    assert not os.path.exists(editor.project_path(str(other / "a.mp4")))


def test_caption_result_waits_for_originating_clip_and_acknowledged_save(server, editor, tmp_path, monkeypatch):
    work = tmp_path / "work"
    monkeypatch.setattr(clip_browser, "CAPTIONS_WORK_DIR", str(work))
    monkeypatch.setattr(clip_browser.captions, "supported", lambda: True)
    started, finish = threading.Event(), threading.Event()

    def transcribe(job, ffmpeg, source, indexes, project, model, directory, **kwargs):
        (pathlib.Path(directory) / "track.wav").touch()
        started.set()
        assert finish.wait(5)
        return {"tracks": [], "model": model}

    monkeypatch.setattr(clip_browser.captions, "transcribe", transcribe)
    original = json.loads(_get(server, "api/project?name=a.mp4")[2])
    body = {"name": "a.mp4", "key": original["key"], "tracks": [0], "project": original["project"]}
    assert _post(server, "api/captions-make", body)[0] == 200
    assert started.wait(5)
    other = tmp_path / "other"
    other.mkdir()
    _touch(other, "a.mp4")
    server.folder_override = str(other)
    finish.set()
    editor.caption_job._thread.join(5)
    assert editor.caption_job.status["state"] == "done" and not list(work.iterdir())
    assert "pending_captions" not in json.loads(_get(server, "api/project?name=a.mp4")[2])
    server.folder_override = None
    assert _post(server, "api/project", body)[0] == 200
    batch = json.loads(_get(server, "api/project?name=a.mp4")[2])["pending_captions"]
    assert batch["key"] == original["key"]
    assert _post(server, "api/project", {**body, "applied": batch["id"]})[0] == 200
    assert "pending_captions" not in json.loads(_get(server, "api/project?name=a.mp4")[2])


def test_edits_of_clips_on_a_drive_thats_gone_keep_their_imports(editor, tmp_path):
    edits, unplugged, folder = tmp_path / "e", tmp_path / "unplugged", tmp_path / "mount"
    edits.mkdir()
    folder.mkdir()
    editor.edits_dir = str(edits)

    def used_by(clip):
        (edits / "x.json").write_text(json.dumps({"clip": str(clip), "layers": [{"items": [{"asset": "import"}]}]}))
        return editor.assets_in_use()

    assert used_by(unplugged / "a.mp4") == {"import"}  # its folder is gone
    assert used_by(folder / "a.mp4") == {"import"}  # an empty mount point
    _touch(folder, "b.mp4")
    assert used_by(folder / "a.mp4") == set()  # deleted: other clips are there


def test_export_records_of_a_drive_thats_gone_are_kept(editor, tmp_path):
    editor.exports_path = str(tmp_path / "exports.json")
    gone = str(tmp_path / "unplugged" / "a.mp4")
    with open(editor.exports_path, "w", encoding="utf-8") as f:
        json.dump({gone: {"file": "/x.mp4", "time": 1}}, f)
    clip = _touch(tmp_path, "b.mp4")
    editor.record_export(str(clip), [str(clip)])
    with open(editor.exports_path, encoding="utf-8") as f:
        assert gone in json.load(f)


def test_only_videos_are_served_or_opened_from_a_folder(server, monkeypatch):
    folder = server.folder_fn()
    with open(os.path.join(folder, "passwords.txt"), "w", encoding="utf-8") as f:
        f.write("secret")
    monkeypatch.setattr(clip_browser, "open_with_default_app", lambda path: pytest.fail("opened it"))
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"{server.url}media/passwords.txt", timeout=5)
    for route in ("api/play", "api/path", "api/reveal"):
        assert _post(server, route, {"name": "passwords.txt"})[0] == 404


def test_an_edit_shows_through_a_linked_clip_folder(server, editor, tmp_path, monkeypatch, links):
    folder = server.folder_fn()
    link = tmp_path / "linked"
    os.symlink(folder, link)
    monkeypatch.setattr(server, "folder_fn", lambda: str(link))
    clip = os.path.realpath(os.path.join(folder, "a.mp4"))
    os.makedirs(editor.edits_dir, exist_ok=True)
    with open(editor.project_path(clip), "w", encoding="utf-8") as f:
        json.dump({"edited": True}, f)
    listed = json.loads(urllib.request.urlopen(f"{server.url}api/clips", timeout=5).read())["clips"]
    assert next(c for c in listed if c["name"] == "a.mp4")["edited"]


def test_export_as_doesnt_replace_a_file_the_dialog_never_asked_about(tmp_path):
    _touch(tmp_path, "Taken.mp4")
    clip = str(tmp_path / "clip.mp4")
    with pytest.raises(ValueError, match="already there"):
        clip_browser.export_as_target(str(tmp_path / "Taken"), clip, clip)
    picked = str(tmp_path / "Taken.mp4")  # picked as it is: the dialog asked
    assert clip_browser.export_as_target(picked, clip, clip) == picked


def test_an_export_counts_as_running_while_its_prepared(server, editor, monkeypatch, tmp_path):
    frames = tmp_path / "frames"
    seen = []

    def draw(*_args):
        frames.mkdir()
        seen.append((editor.export_job.running(), _post(server, "api/export", {"name": "a.mp4", "preset": "full"})[0],
                     _post(server, "api/delete", {"name": "a.mp4"})[0]))
        return str(frames)

    def fail(*_args):
        raise ValueError("no fonts")

    monkeypatch.setattr(editor, "render_input_overlay", draw)
    monkeypatch.setattr(editor, "render_captions", fail)
    assert _post(server, "api/export", {"name": "a.mp4", "preset": "full"})[0] == 400
    assert seen == [(True, 409, 409)]
    assert not frames.exists() and not editor.export_job.running()


def test_leftovers_of_a_crash_are_removed(tmp_path, monkeypatch):
    cache, clips = tmp_path / "cache", tmp_path / "clips"
    monkeypatch.setattr(clip_browser, "CACHE_DIR", str(cache))
    for name in ("input-overlay-abcd1234", "captions-abcd1234", "edits/undo-abcd", "edits", "thumbs"):
        (cache / name).mkdir(parents=True, exist_ok=True)
    clips.mkdir()
    staging = cache / "edits/undo-abcd"
    owned = _touch(clips, ".clipem-undo-" + "a" * 32)
    identity = clip_browser._undo_identity(owned)
    (staging / (owned.name + ".json")).write_text(json.dumps(identity))
    replaced = _touch(clips, ".clipem-undo-" + "b" * 32)
    (staging / (replaced.name + ".json")).write_text(json.dumps(identity))
    unowned = _touch(clips, ".clipem-undo-" + "c" * 32)
    other = _touch(clips, ".clipem-undo-example.mp4")
    _touch(clips, "a.mp4")
    clip_browser.remove_leftovers(str(clips))
    assert sorted(os.listdir(cache)) == ["edits", "thumbs"] and os.listdir(cache / "edits") == []
    assert set(clips.iterdir()) == {replaced, unowned, other, clips / "a.mp4"}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the freedesktop.org trash")
def test_undoing_a_delete_takes_it_out_of_the_trash_again(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    clip, other = _touch(tmp_path, "a.mp4"), _touch(tmp_path, "b.mp4")
    os.link(clip, tmp_path / "kept")
    clip_browser._trash_linux(str(clip))
    clip_browser._trash_linux(str(other))
    os.link(tmp_path / "kept", clip)  # as TrashUndo puts it back
    clip_browser.forget_trash_copies([str(clip)], system="Linux")
    trash = tmp_path / "data" / "Trash"
    assert os.listdir(trash / "files") == ["b.mp4"] and os.listdir(trash / "info") == ["b.mp4.trashinfo"]
    assert clip.read_bytes() == b"x"
