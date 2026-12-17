"""The clip editor's local server (tray-widget/clip_browser.py) given
malformed requests: every one gets an answer, and none ties up a handler."""

import json
import os
import socket
import sys
import threading

import pytest
from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import clip_browser  # noqa: E402


@pytest.fixture
def server(tmp_path):
    clips = tmp_path / "clips"
    clips.mkdir()
    (clips / "a.mp4").write_bytes(b"x")
    srv = clip_browser.ClipBrowserServer(lambda: str(clips), token="tok")
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _raw(server, request, timeout=3):
    """The status line the server answers a raw request with."""
    with socket.create_connection(server.server_address, timeout=timeout) as sock:
        sock.sendall(request)
        try:
            data = sock.recv(256)
        except TimeoutError:
            return "<no answer in time>"
    return data.split(b"\r\n")[0].decode() or "<closed without an answer>"


def _post(route, body, length=None):
    length = str(len(body)) if length is None else length
    return (f"POST /tok/{route} HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n").encode() + body


@pytest.mark.parametrize("route", ["api/asset-clip", "api/rename", "api/project", "api/folder", "api/delete",
                                   "api/export", "api/reveal", "api/open", "api/automix"])
@pytest.mark.parametrize("body", [b"[]", b'"text"', b"5", b"null", b"not json"])
def test_a_body_that_isnt_a_json_object_is_answered(server, route, body):
    status = _raw(server, _post(route, body))
    assert status.startswith("HTTP/1.0 "), status
    assert " 500 " not in status, status  # read as {}: the route's own "missing" answer


@pytest.mark.parametrize("length", ["abc", "-1", "-5", ""])
@pytest.mark.parametrize("route", ["api/rename", "api/asset?name=a.png", "api/asset-clip"])
def test_a_bad_content_length_is_answered_straight_away(server, route, length):
    status = _raw(server, _post(route, b"{}", length=length), timeout=2)
    assert status.startswith("HTTP/1.0 "), status


def test_the_token_must_be_the_whole_first_segment(server):
    assert " 404 " in _raw(server, b"GET /tokx/api/clips HTTP/1.1\r\n\r\n")
    assert " 404 " in _raw(server, b"GET /to/api/clips HTTP/1.1\r\n\r\n")
    assert " 404 " in _raw(server, b"GET /tok HTTP/1.1\r\n\r\n")
    assert " 200 " in _raw(server, b"GET /tok/api/clips HTTP/1.1\r\n\r\n")


def test_media_requests_cant_escape_the_folder(server, tmp_path):
    (tmp_path / "secret.mp4").write_bytes(b"secret")
    for path in ("media/..%2Fsecret.mp4", "media/%2E%2E/secret.mp4", "media/..%5Csecret.mp4",
                 "thumb/..%2Fsecret.mp4", "media/" + str(tmp_path / "secret.mp4").replace("/", "%2F")):
        assert " 404 " in _raw(server, f"GET /tok/{path} HTTP/1.1\r\n\r\n".encode()), path


def test_setting_the_folder_needs_an_absolute_existing_one(server, tmp_path):
    for body in (b'{"path": "relative/dir"}', b'{"path": 5}', b'{"path": "/no/such/folder"}'):
        assert " 400 " in _raw(server, _post("api/folder", body)), body
    other = tmp_path / "other"
    other.mkdir()
    body = json.dumps({"path": str(other)}).encode()
    assert " 200 " in _raw(server, _post("api/folder", body))
    assert server.current_folder() == os.path.normpath(str(other))
    assert " 200 " in _raw(server, _post("api/folder", b'{"path": ""}'))  # back to the clips folder
    assert server.current_folder() == str(tmp_path / "clips")


def test_reveal_and_play_only_open_clips_or_recorded_exports(server, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(clip_browser, "reveal_in_file_manager", opened.append)
    monkeypatch.setattr(clip_browser, "open_with_default_app", opened.append)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"x")
    body = json.dumps({"path": str(outside)}).encode()
    for route in ("api/reveal", "api/play", "api/path"):
        assert " 404 " in _raw(server, _post(route, body)), route
    assert opened == []
    assert " 200 " in _raw(server, _post("api/play", b'{"name": "a.mp4"}'))
    assert opened == [os.path.realpath(tmp_path / "clips" / "a.mp4")]


def _get_json(server, route):
    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/tok/{route}", timeout=3) as res:
        return json.loads(res.read())


def _post_json(server, route, body):
    import urllib.error
    import urllib.request

    request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/tok/{route}",
                                     data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=3) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_edit_now_opens_its_clip_once(server, tmp_path, monkeypatch):
    monkeypatch.setattr(clip_browser, "OPEN_REQUEST_PATH", str(tmp_path / "open.json"))
    server.open_request_path = str(tmp_path / "open.json")
    clip_browser.request_open(str(tmp_path / "clips" / "a.mp4"))
    assert _get_json(server, "api/clips")["open"] == "a.mp4"
    assert _get_json(server, "api/clips")["open"] is None


def test_edit_now_shows_the_clips_folder_again(server, tmp_path, monkeypatch):
    monkeypatch.setattr(clip_browser, "OPEN_REQUEST_PATH", str(tmp_path / "open.json"))
    server.open_request_path = str(tmp_path / "open.json")
    other = tmp_path / "other"
    other.mkdir()
    server.folder_override = str(other)
    clip_browser.request_open(str(tmp_path / "clips" / "a.mp4"))
    data = _get_json(server, "api/clips")
    assert data["folder"] == str(tmp_path / "clips") and server.folder_override is None


def test_an_old_open_request_is_ignored(tmp_path):
    path = str(tmp_path / "open.json")
    clip_browser.write_text_atomic(path, json.dumps({"path": "/clips/a.mp4", "at": 100}))
    assert clip_browser.take_open_request(path, now=100 + clip_browser.OPEN_REQUEST_SECONDS + 1) is None
    assert not os.path.exists(path)


def test_making_a_folder_the_clips_folder(server, tmp_path, monkeypatch):
    saved = []
    monkeypatch.setattr(clip_browser.obs_apply, "save_obs_settings",
                        lambda new, old: saved.append((new, old)) or "queued")
    monkeypatch.setattr(clip_browser.obs_config, "load_clip_folder", lambda: "/old/clips")
    other = tmp_path / "other"
    other.mkdir()
    status, data = _post_json(server, "api/clip-folder", {"path": str(other)})
    assert status == 200 and data["result"] == "queued"
    assert saved == [({"clip_folder": str(other)}, {"clip_folder": "/old/clips"})]
    status, data = _post_json(server, "api/clip-folder", {"path": str(tmp_path / "missing")})
    assert status == 400 and len(saved) == 1


def test_restarting_obs_from_the_editor_reports_a_failure(server, monkeypatch):
    monkeypatch.setattr(clip_browser.obs_apply, "restart_obs_with_queued_settings", lambda log: "OBS didn't close")
    status, data = _post_json(server, "api/restart-obs", {})
    assert status == 409 and data["error"] == "OBS didn't close"


def test_overlay_editor_opens_settings_on_the_input_overlay_page(server, monkeypatch):
    opened = []
    monkeypatch.setattr(clip_browser, "open_settings", lambda tab=clip_browser.EDITOR_SETTINGS_TAB:
                        opened.append(tab) or True)
    assert _post_json(server, "api/settings", {"tab": "overlay"}) == (200, {"ok": True})
    assert _post_json(server, "api/settings", {}) == (200, {"ok": True})
    assert opened == [clip_browser.OVERLAY_SETTINGS_TAB, clip_browser.EDITOR_SETTINGS_TAB]


def test_open_settings_asks_the_tray_for_a_page(monkeypatch, tmp_path):
    request = tmp_path / "settings-request"
    monkeypatch.setattr(clip_browser, "SETTINGS_REQUEST_PATH", str(request))
    monkeypatch.setattr(clip_browser, "tray_running", lambda: True)
    assert clip_browser.open_settings(clip_browser.OVERLAY_SETTINGS_TAB)
    assert request.read_text() == "tab=Input Overlay"
    monkeypatch.setattr(clip_browser, "tray_running", lambda: False)
    assert not clip_browser.open_settings()


def test_the_overlays_and_settings_look_can_be_fetched_again(server, monkeypatch):
    import input_capture

    settings = input_capture.normalize_settings({"x": 0.2, "y": 0.4, "position": "top-right"})
    monkeypatch.setattr(input_capture, "load_settings", lambda: settings)
    data = _get_json(server, "api/input-overlays")
    assert data["overlays"][0]["id"] == "preset:all"
    assert data["settings"]["x"] == 0.2 and data["settings"]["y"] == 0.4
    assert data["settings"]["position"] == "top-right"
