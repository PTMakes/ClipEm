"""The clip editor's page itself (tray-widget/clip_browser/*.js), run in
ClipEm's own editor window - the pinned Electron Setup installs
(Installer/editor_window.py), running tray-widget/editor-window/ - against the
real server: what the Python tests of the server can't see, such as which file
the page actually plays. Headless on Linux (Ozone's headless platform); on
Windows it opens on the desktop, so the Windows VM runs these in the
logged-in session (Dev/test-windows.sh). Skipped where no editor window is
installed: CLIPEM_EDITOR_WINDOW can point at one (Dev/devtools.py)."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time

import pytest
from conftest import SCRIPTS_DIR, TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
sys.path.insert(1, SCRIPTS_DIR)

import clip_browser  # noqa: E402
import replace_file  # noqa: E402

import devtools  # noqa: E402 - Dev/devtools.py

EDITOR_WINDOW = devtools.editor_window_path()
FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(not (EDITOR_WINDOW and FFMPEG),
                                reason="needs ClipEm's editor window (run Setup) and ffmpeg")


@pytest.fixture
def page(tmp_path):
    """open(folder) -> DevTools on the editor's page, served from folder."""
    opened = []

    def open_page(folder):
        srv = clip_browser.ClipBrowserServer(lambda: str(folder), token="tok")
        srv.editor.workspace_path = str(tmp_path / "editor-workspace.json")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        opened.append((srv, None))
        try:
            window, tools = devtools.start_editor_window(srv.url, str(tmp_path / f"profile{len(opened)}"),
                                                         EDITOR_WINDOW)
        except RuntimeError as exc:
            pytest.fail(str(exc))
        opened.append((None, window))
        opened.append((None, tools))
        assert tools.wait_for("typeof state !== 'undefined' && state.clips.length > 0"), "the page listed no clips"
        return tools

    yield open_page
    for srv, other in reversed(opened):
        if isinstance(other, devtools.DevTools):
            other.close()
        elif other is not None:
            devtools.stop(other)
        else:
            srv.shutdown()
            srv.server_close()


def reload(tools):
    """Loads the page again and waits for its clips (its old self gone)."""
    tools.js("window.oldPage = true")
    tools.call("Page.reload")
    deadline = time.monotonic() + 15 * devtools.SLOWNESS
    while True:
        try:
            if tools.js("typeof oldPage === 'undefined' && typeof state !== 'undefined' && state.clips.length > 0"):
                return
        except RuntimeError:  # mid-navigation
            pass
        assert time.monotonic() < deadline, "the page didn't load again"
        time.sleep(0.1)


def post_clip_save(folder, seconds=8, press=5):
    """A post-clip save as clip_post leaves it: the clip, cut at the press,
    and the "-extra.mkv" running on past it, with every track."""
    extra = folder / "Replay-x-extra.mkv"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=s=160x90:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=f=440:d={seconds}", "-map", "0:v", "-map", "1:a", "-map", "1:a",
                    "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-metadata", f"CLIPEM_MARK={press:.3f}", "-metadata:s:a:0", "title=Mix",
                    "-metadata:s:a:1", "title=Mic", "-metadata:s:a:2", "title=Desktop", str(extra)], check=True)
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(extra), "-t", str(press), "-map", "0:v", "-map", "0:a:0",
                    "-c", "copy", str(folder / "Replay-x.mp4")], check=True)
    return "Replay-x.mp4"


def test_the_editor_plays_past_a_post_clip_press(tmp_path, page):
    """The timeline runs on to the "-extra.mkv"'s end, so that's what the
    player has to play - the clip itself stops at the press."""
    name = post_clip_save(tmp_path)
    tools = page(tmp_path)
    tools.js(f"select({json.dumps(name)})")
    assert tools.wait_for("ed.info && player.readyState >= 1 && isFinite(player.duration)"), "nothing loaded"
    timeline, mark = tools.js("[ed.info.duration, ed.info.mark]")
    assert mark == pytest.approx(5, abs=0.05) and timeline > 7.5
    assert tools.js("player.duration") == pytest.approx(timeline, abs=0.15)  # the file the editor works on
    reached = tools.js("new Promise((done) => { player.onseeked = () => done(player.currentTime);"
                       " player.currentTime = 7; setTimeout(() => done(player.currentTime), 5000); })")
    assert reached == pytest.approx(7, abs=0.1)


@pytest.fixture
def long_clip(tmp_path, page):
    """A 20 s clip with one keyframe - so seeks take a while - open and playing: (tools, x of a second, y)."""
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=60:d=20",
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "1200", "-pix_fmt", "yuv420p",
                    str(tmp_path / "Replay-l.mp4")], check=True)
    tools = page(tmp_path)
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    tools.js("select('Replay-l.mp4')")
    assert tools.wait_for("ed.info && player.readyState >= 3")
    tools.js("togglePlay()", gesture=True)
    assert tools.wait_for("player.currentTime > 0.1")
    left, width, y = tools.js("(() => { const r = document.querySelector('.scrub-lane').getBoundingClientRect();"
                              " return [r.left, r.width, r.top + r.height / 2]; })()")
    return tools, lambda seconds: left + width * seconds / 20, y


def _mouse(tools, kind, x, y):
    tools.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left",
               buttons=0 if kind == "mouseReleased" else 1, clickCount=1)


def test_clicking_on_while_a_seek_loads_is_no_error_and_plays_on(long_clip):
    # Each click pauses and plays again: the play() still waiting for the
    # last seek was reported as "Can't play: ... interrupted by ... pause()".
    tools, x, y = long_clip
    for seconds in (15, 4, 17, 8, 12):
        _mouse(tools, "mousePressed", x(seconds), y)
        _mouse(tools, "mouseReleased", x(seconds), y)
    assert tools.wait_for("!player.seeking && !player.paused && player.currentTime > 12.1")
    assert tools.js("$('status').textContent") == ""


def test_the_playhead_stays_where_a_drag_let_go(long_clip):
    # The last spot was dropped if the seek before it hadn't finished.
    tools, x, y = long_clip
    _mouse(tools, "mousePressed", x(3), y)
    for step in range(25):
        _mouse(tools, "mouseMoved", x(3 + step * 0.5), y)
    _mouse(tools, "mouseReleased", x(15), y)
    assert tools.js("position()") == pytest.approx(15, abs=0.3)
    assert tools.wait_for("!player.seeking && !player.paused && player.currentTime > 15.1")


def test_a_plain_clip_plays_itself(tmp_path, page):
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(tmp_path / "Replay-y.mp4")], check=True)
    tools = page(tmp_path)
    tools.js("select('Replay-y.mp4')")
    assert tools.wait_for("player.readyState >= 1 && isFinite(player.duration)")
    assert tools.js("player.currentSrc").endswith("/media/Replay-y.mp4")


@pytest.mark.parametrize("copy", ["extra", "tracks"])
def test_a_clip_opened_before_its_copy_is_finished_is_opened_again_from_it(tmp_path, page, copy):
    """The clip is listed (and may be opened - the newest is, by itself)
    before its "-extra.mkv" or "-tracks.mkv" is finished, then the clip is
    cut down to the press: the editor has to move over to the copy."""
    staging = tmp_path / "staging"
    staging.mkdir()
    folder = tmp_path / "clips"
    folder.mkdir()
    post_clip_save(staging)  # Replay-x.mp4 (cut at 5 s) and Replay-x-extra.mkv (8 s)
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(staging / "Replay-x-extra.mkv"), "-map", "0:v",
                    "-map", "0:a:0", "-c", "copy", str(folder / "Replay-x.mp4")], check=True)  # as OBS saved it
    tools = page(folder)
    assert tools.wait_for("state.selected === 'Replay-x.mp4' && player.readyState >= 1"), "it didn't open"
    assert tools.js("player.currentSrc").endswith("/media/Replay-x.mp4")
    if copy == "extra":
        # As ClipEm finishes it (Scripts/replace_file.py): the editor may be reading the clip.
        replace_file.replace(staging / "Replay-x-extra.mkv", folder / "Replay-x-extra.mkv")
        replace_file.replace(staging / "Replay-x.mp4", folder / "Replay-x.mp4")  # cut at the press
        wanted, mark = "/media/Replay-x-extra.mkv", 5
    else:
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(staging / "Replay-x-extra.mkv"), "-map", "0", "-c", "copy",
                        "-metadata", "CLIPEM_MARK=", str(staging / "Replay-x-tracks.mkv")], check=True)
        # Finished aside and moved in whole, as clip_reexport.split_tracks does - the editor
        # mustn't see it half written.
        replace_file.replace(staging / "Replay-x-tracks.mkv", folder / "Replay-x-tracks.mkv")
        wanted, mark = None, None
    # The list is polled every few seconds.
    if not tools.wait_for("ed.info && ed.info.tracks.length === 3 && player.readyState >= 1", seconds=20):
        pytest.fail("the editor stayed on the clip: " + tools.js(
            "JSON.stringify({selected: state.selected, src: player.currentSrc, clips: state.clips,"
            " tracks: ed.info && ed.info.tracks.length, status: document.getElementById('status').textContent})"))
    assert tools.js("state.selected") == "Replay-x.mp4"
    if wanted:
        assert tools.js("player.currentSrc").endswith(wanted)
        assert tools.js("ed.info.mark") == pytest.approx(mark, abs=0.05)
        assert tools.js("player.duration") == pytest.approx(tools.js("ed.info.duration"), abs=0.15)


def test_trim_and_the_full_editor_warn_of_sub_track_edits_the_mix_track_covers(tmp_path, page):
    """Mic's edits aren't heard or in the exported mix while the recorded
    Mix track is used - Trim always uses it, and going back to Trim hands
    the Full Editor's Mix / Sub-tracks choice and any solo back."""
    name = post_clip_save(tmp_path)
    tools = page(tmp_path)
    tools.js(f"select({json.dumps(name)})")
    assert tools.wait_for("ed.info && ed.info.split && ed.name === " + json.dumps(name)), "no split clip loaded"
    note = "$('discord-note').textContent"
    tools.js("setMode('trim')")
    assert "Mic" not in tools.js(note)
    tools.js("change(() => { trackOf(1).volume_db = -6; })")
    assert "Mic has edits that Trim doesn't play or export" in tools.js(note)

    tools.js("setMode('multi'); chooseSources(() => { trackOf(0).muted = false; })")
    assert "while the Mix track is used - pick Sub-tracks" in tools.js(note)
    tools.js("chooseSources(() => { trackOf(0).muted = true; })")
    assert "Mic" not in tools.js(note)

    tools.js("ed.solo.add(1); setMode('trim')")
    assert tools.js("[trackOf(0).muted, ed.sources, ed.solo.size]") == [False, "auto", 0]
    assert "Mic has edits that Trim doesn't play or export" in tools.js(note)


def test_the_filters_narrow_the_clip_list(tmp_path, page):
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(tmp_path / "source.mp4")], check=True)
    now = time.time()
    files = {  # name: age in hours
        "Replay-2026-10-25-21-50-07-Deadlock.mp4": 1, "Replay-2026-10-25-21-50-07-Deadlock-tracks.mkv": 1,
        "Replay-2026-10-25-21-50-07-Deadlock-discord.mp4": 0.5,
        "Replay-2026-10-20-10-00-00-Sober.mp4": 24 * 5, "Replay-2026-10-20-10-00-00-Sober-small.mp4": 24 * 5,
    }
    for name, hours in files.items():
        shutil.copy(tmp_path / "source.mp4", tmp_path / name)
        os.utime(tmp_path / name, (now - hours * 3600, now - hours * 3600))
    (tmp_path / "source.mp4").unlink()
    tools = page(tmp_path)
    shown = "[...document.querySelectorAll('#clip-list .clip')].map((li) => li.dataset.name)"
    assert tools.js(shown) == ["Replay-2026-10-25-21-50-07-Deadlock-discord.mp4",
                               "Replay-2026-10-25-21-50-07-Deadlock.mp4", "Replay-2026-10-20-10-00-00-Sober.mp4"]
    assert tools.js("[...$('filter-game').options].map((o) => o.text)") == ["All", "Deadlock (2)", "Sober (1)"]
    groups = tools.js("[...$('filter-date').querySelectorAll('optgroup')].map((g) => [g.label, g.children.length])")
    assert [label for label, _count in groups] == ["Last 24 hours", "Days"]  # hours and days with clips

    def pick(control, value):
        tools.js(f"(() => {{ const c = $('{control}'); if (c.type === 'checkbox') c.checked = {json.dumps(value)};"
                 f" else c.value = {json.dumps(value)}; c.dispatchEvent(new Event('change')); }})()")

    pick("filter-game", "Sober")
    assert tools.js(shown) == ["Replay-2026-10-20-10-00-00-Sober.mp4"]
    assert tools.js("$('clip-count').textContent") == "1 of 3"
    pick("filter-game", "")
    assert tools.js("$('filter-exports').checked") is True  # exports are listed by default
    pick("filter-exports", False)
    assert tools.js(shown) == ["Replay-2026-10-25-21-50-07-Deadlock.mp4", "Replay-2026-10-20-10-00-00-Sober.mp4"]
    assert tools.js("$('clip-count').textContent") == "2 of 3"
    pick("filter-game", "Deadlock")
    assert tools.js(shown) == ["Replay-2026-10-25-21-50-07-Deadlock.mp4"]
    pick("filter-exports", True)
    assert tools.js(shown) == ["Replay-2026-10-25-21-50-07-Deadlock-discord.mp4",
                               "Replay-2026-10-25-21-50-07-Deadlock.mp4"]
    pick("filter-game", "")
    hour = tools.js("$('filter-date').querySelector('optgroup').children[0].value")
    pick("filter-date", hour)
    assert "Replay-2026-10-20-10-00-00-Sober.mp4" not in tools.js(shown)
    old_day = tools.js("[...$('filter-date').querySelectorAll('optgroup')[1].children].at(-1).value")
    pick("filter-date", old_day)
    assert tools.js(shown) == ["Replay-2026-10-20-10-00-00-Sober.mp4"]


def test_the_game_filter_lists_clips_without_a_game_as_not_detected(tmp_path, page):
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(tmp_path / "Replay-2026-10-25-21-50-07-Deadlock.mp4")],
                   check=True)
    shutil.copy(tmp_path / "Replay-2026-10-25-21-50-07-Deadlock.mp4", tmp_path / "Replay-2026-10-25-22-00-00.mp4")
    tools = page(tmp_path)
    assert tools.js("[...$('filter-game').options].map((o) => o.text)") == ["All", "Deadlock (1)", "Not Detected (1)"]
    tools.js("(() => { const c = $('filter-game'); c.value = 'none:'; c.dispatchEvent(new Event('change')); })()")
    assert tools.js("[...document.querySelectorAll('#clip-list .clip')].map((li) => li.dataset.name)") == [
        "Replay-2026-10-25-22-00-00.mp4"]


def test_the_tags_filter_search_and_marks(tmp_path, page, monkeypatch):
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(tmp_path / "source.mp4")], check=True)
    now = time.time()
    files = {"Replay-2026-10-25-21-00-00-Deadlock.mp4": 4, "Replay-2026-10-25-22-00-00-Sober.mp4": 3,
             "Replay-2026-10-25-23-00-00-Deadlock.mp4": 2, "Replay-2026-10-25-23-00-00-Deadlock-discord.mp4": 1}
    for name, hours in files.items():
        shutil.copy(tmp_path / "source.mp4", tmp_path / name)
        os.utime(tmp_path / name, (now - hours * 3600, now - hours * 3600))
    (tmp_path / "source.mp4").unlink()
    # The Sober clip has a saved edit; the 23:00 one's exported (its -discord is beside it).
    monkeypatch.setattr(clip_browser.Editor, "has_project", lambda self, path, mtime: "Sober" in path)
    tools = page(tmp_path)
    shown = "[...document.querySelectorAll('#clip-list .clip')].map((li) => li.dataset.name)"
    marks = ("Object.fromEntries([...document.querySelectorAll('#clip-list .clip')].map((li) =>"
             " [li.dataset.name, li.querySelector('[class*=status-]')?.textContent || null]))")
    assert tools.js(marks) == {"Replay-2026-10-25-23-00-00-Deadlock-discord.mp4": "Exported Video",
                               "Replay-2026-10-25-23-00-00-Deadlock.mp4": "Edited And Exported",
                               "Replay-2026-10-25-22-00-00-Sober.mp4": "Edited Not Exported",
                               "Replay-2026-10-25-21-00-00-Deadlock.mp4": None}
    # Each tag a clip has, with how many have it - the clips that aren't exported have Not Exported too.
    options = "[...$('filter-tags-menu').querySelectorAll('label')].map((l) => l.textContent)"
    assert tools.js(options) == ["Not Exported (2)", "Edited Not Exported (1)", "Edited And Exported (1)",
                                 "Exported Video (1)"]

    def pick(*tags):  # ticks just these
        tools.js("(() => { for (const box of $('filter-tags-menu').querySelectorAll('input')) {"
                 f" const want = {json.dumps(list(tags))}.includes(box.value);"
                 " if (box.checked !== want) { box.checked = want; box.dispatchEvent(new Event('change')); } } })()")

    pick("Not Exported")
    assert tools.js(shown) == ["Replay-2026-10-25-22-00-00-Sober.mp4", "Replay-2026-10-25-21-00-00-Deadlock.mp4"]
    assert tools.js("$('filter-tags').textContent") == "Not Exported"
    pick("Edited Not Exported")
    assert tools.js(shown) == ["Replay-2026-10-25-22-00-00-Sober.mp4"]
    pick("Not Exported", "Edited Not Exported")  # every one ticked
    assert tools.js(shown) == ["Replay-2026-10-25-22-00-00-Sober.mp4"]
    pick("Edited And Exported")
    assert tools.js(shown) == ["Replay-2026-10-25-23-00-00-Deadlock.mp4"]
    pick("Exported Video")
    assert tools.js(shown) == ["Replay-2026-10-25-23-00-00-Deadlock-discord.mp4"]
    pick("Edited And Exported", "Exported Video")  # no clip has both
    assert tools.js(shown) == []
    pick()
    assert tools.js("$('filter-tags').textContent") == "All" and len(tools.js(shown)) == 4
    pick("Not Exported")
    search = ("(() => { const box = $('filter-search'); box.value = %s;"
              " box.dispatchEvent(new Event('input')); })()")
    tools.js(search % json.dumps("  deadLOCK 21-00 "))  # every word, any case
    assert tools.js(shown) == ["Replay-2026-10-25-21-00-00-Deadlock.mp4"]
    assert tools.js("$('clip-count').textContent") == "1 of 4"
    # The tags (not the search) are there again next time.
    reload(tools)
    assert tools.js("filters.tags") == ["Not Exported"]
    assert tools.js("$('filter-search').value") == ""
    assert tools.js(shown) == ["Replay-2026-10-25-22-00-00-Sober.mp4", "Replay-2026-10-25-21-00-00-Deadlock.mp4"]
    # The filter button tucks them away (still applied), and that's remembered too.
    assert tools.js("$('toggle-filters').getAttribute('aria-pressed')") == "true"
    tools.js("$('toggle-filters').click()")
    assert tools.js("[$('clip-filters').offsetHeight, $('toggle-filters').getAttribute('aria-pressed')]") == [0, "false"]
    assert len(tools.js(shown)) == 2
    reload(tools)
    assert tools.js("$('clip-filters').hidden") is True
    tools.js("$('toggle-filters').click()")
    assert tools.js("$('clip-filters').offsetHeight") > 0


def test_a_clip_is_no_longer_edited_after_reset_or_undoing_every_change(tmp_path, page, monkeypatch):
    clip = tmp_path / "Replay-2026-10-25-21-50-07-Deadlock.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)], check=True)
    os.utime(clip, (time.time() - 3600, time.time() - 3600))
    editor_class = clip_browser.Editor
    monkeypatch.setattr(clip_browser, "Editor", lambda: editor_class(edits_dir=str(tmp_path / "edits"),
                                                                     exports_path=str(tmp_path / "exports.json")))
    tools = page(tmp_path)
    assert tools.wait_for("ed.info")
    mark = "document.querySelector('#clip-list .clip [class*=status-]')?.textContent || null"
    saved = "(async () => { await flushSave(); return state.clips[0].edited; })()"
    assert tools.js(mark) is None
    tools.js("change(() => { ed.fade_in = 0.5; })")
    assert tools.js(saved) is True and tools.js(mark) == "Edited Not Exported"
    tools.js("resetEdits()")
    assert tools.js(saved) is False and tools.js(mark) is None
    tools.js("change(() => { ed.fade_out = 0.5; })")
    assert tools.js(saved) is True
    tools.js("undo()")
    assert tools.js(saved) is False and tools.js(mark) is None
    # And the server says so (the next poll, or the editor opened again).
    assert tools.js("api('api/clips').then((data) => data.clips[0].edited)") is False


def test_the_sidebar_resizes_and_its_clips_fit(tmp_path, page, monkeypatch):
    clip = tmp_path / "Replay-2026-10-25-21-50-07-Deadlock.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)], check=True)
    for suffix in ("-tracks.mkv", "-small.mp4", "-discord.mp4"):
        shutil.copy(clip, tmp_path / clip.name.replace(".mp4", suffix))
    for path in tmp_path.iterdir():
        os.utime(path, (time.time() - 3600, time.time() - 3600))
    monkeypatch.setattr(clip_browser.Editor, "has_project", lambda self, path, mtime: True)
    tools = page(tmp_path)
    # Headless, the window has no size of its own.
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    width = "$('sidebar').getBoundingClientRect().width"
    assert tools.js(width) == 390

    def drag(by):
        box = tools.js("(() => { const r = $('sidebar-resizer').getBoundingClientRect();"
                       " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        x, y = box
        tools.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1, clickCount=1)
        tools.call("Input.dispatchMouseEvent", type="mouseMoved", x=x + by, y=y, button="left", buttons=1)
        tools.call("Input.dispatchMouseEvent", type="mouseReleased", x=x + by, y=y, button="left", clickCount=1)

    # Pointer moves reach the page with its next frame: wait for it.
    drag(100)
    assert tools.wait_for(f"{width} === 490"), tools.js(width)
    reload(tools)
    assert tools.js(width) == 490  # remembered
    drag(-400)
    assert tools.wait_for(f"{width} === 360"), tools.js(width)  # no narrower than a date fits
    clip_row = f"document.querySelector('[data-name=\"{clip.name}\"]')"
    when = tools.js(f"(() => {{ const w = {clip_row}.querySelector('.when');"
                    " return [w.scrollWidth <= w.clientWidth, w.getClientRects().length && w.offsetHeight]; })()")
    assert when[0], "the date doesn't fit on its line"
    badges = tools.js(f"[...{clip_row}.querySelectorAll('.badge')].map((b) => b.offsetTop)")
    assert len(badges) == 3 and len(set(badges)) <= 2  # Exported +tracks +small, on two lines at most
    assert tools.js(f"{clip_row}.querySelector('.thumb .size').textContent").endswith("MB")
    tools.js("$('sidebar-resizer').dispatchEvent(new MouseEvent('dblclick'))")
    assert tools.wait_for(f"{width} === 390"), tools.js(width)


def test_another_clip_dragged_in_gets_a_video_and_an_audio_track(tmp_path, page, monkeypatch):
    now = time.time()
    for name, color, hours in (("Replay-2026-10-25-22-00-00.mp4", "red", 1), ("Replay-2026-10-25-21-00-00.mp4", "blue", 2)):
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=160x90:r=30:d=4",
                        "-f", "lavfi", "-i", "sine=d=4", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", str(tmp_path / name)], check=True)
        os.utime(tmp_path / name, (now - hours * 3600, now - hours * 3600))
    editor_class = clip_browser.Editor
    monkeypatch.setattr(clip_browser, "Editor", lambda: editor_class(
        edits_dir=str(tmp_path / "cache" / "edits"), assets_dir=str(tmp_path / "cache" / "assets"),
        exports_path=str(tmp_path / "cache" / "exports.json")))
    tools = page(tmp_path)
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    assert tools.wait_for("ed.info && state.selected === 'Replay-2026-10-25-22-00-00.mp4'")
    if not tools.js("ed.canLayer"):
        pytest.skip("this ffmpeg can't do video tracks")
    # What the list puts on a drag.
    dragged = ("(() => { const dt = new DataTransfer(); const li = document.querySelector("
               "'[data-name=\"Replay-2026-10-25-21-00-00.mp4\"]');"
               " li.dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer: dt }));"
               " return [li.draggable, dt.getData(CLIP_DRAG_TYPE)]; })()")
    assert tools.js(dragged) == [True, "Replay-2026-10-25-21-00-00.mp4"]
    drop = ("((name) => { const dt = new DataTransfer(); dt.setData(CLIP_DRAG_TYPE, name);"
            " const r = $('timeline').getBoundingClientRect();"
            " $('timeline').dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt,"
            " clientX: r.left + r.width * 0.75, clientY: r.top + 10 })); })(%s)")
    tools.js(drop % json.dumps("Replay-2026-10-25-22-00-00.mp4"))
    assert "being edited" in tools.js("$('status').textContent") and not tools.js("ed.layers.length")
    tools.js(drop % json.dumps("Replay-2026-10-25-21-00-00.mp4"))
    assert tools.wait_for("ed.layers.length === 2", seconds=30), tools.js("$('status').textContent")
    layers = tools.js("ed.layers.map((l) => [l.kind, l.title, l.muted, l.items.length, l.items[0].asset, l.items[0].start,"
                      " l.items[0].out])")
    assert [row[:4] for row in layers] == [["video", "Replay-2026-10-25-21-00-00", True, 1],
                                           ["audio", "Replay-2026-10-25-21-00-00", False, 1]]
    assert layers[0][4] == layers[1][4] and layers[0][5] == layers[1][5] > 0 and abs(layers[0][6] - 4) < 0.1
    assert tools.js("ed.mode") == "multi"
    # Saved like that: the server keeps a video's sound on the audio track.
    assert tools.js("(async () => { await flushSave(); const data = await api('api/project?name=' +"
                    " encodeURIComponent(ed.name)); return data.project.layers.map((l) => l.items.length); })()") == [1, 1]
    # In the preview: one picture - the video track's, not the audio track's.
    tools.js("syncLayers(ed.layers[0].items[0].start + 0.5, false)")
    assert tools.js("$('layers').querySelectorAll('video.layer-item').length") == 1


def test_typing_a_new_name_renames_the_clip_and_its_copies(tmp_path, page):
    clip = tmp_path / "Replay-2026-10-25-21-50-07-Deadlock.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)], check=True)
    shutil.copy(clip, tmp_path / "Replay-2026-10-25-21-50-07-Deadlock-small.mp4")
    for path in tmp_path.iterdir():
        os.utime(path, (time.time() - 3600, time.time() - 3600))
    tools = page(tmp_path)
    assert tools.wait_for("ed.info && $('out-name').value === 'Replay-2026-10-25-21-50-07-Deadlock'")
    assert tools.js("$('out-name-ext').textContent") == ".mp4"
    rename = ("(() => { const box = $('out-name'); box.focus(); box.value = %s;"
              " box.dispatchEvent(new KeyboardEvent('keydown', { key: %s })); box.dispatchEvent(new Event('change')); })()")
    tools.js(rename % (json.dumps("Replay-2026-10-25-21-50-07-Deadlock-Test"), json.dumps("Enter")))
    assert tools.wait_for("state.selected === 'Replay-2026-10-25-21-50-07-Deadlock-Test.mp4' && ed.info"), \
        tools.js("$('status').textContent")
    assert tools.js("$('out-name').value") == "Replay-2026-10-25-21-50-07-Deadlock-Test"
    assert tools.js("state.clips[0].game") == "Deadlock-Test"
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".mp4") == [
        "Replay-2026-10-25-21-50-07-Deadlock-Test-small.mp4", "Replay-2026-10-25-21-50-07-Deadlock-Test.mp4"]


def test_an_error_on_the_status_line_can_be_copied_and_reported(tmp_path, page, monkeypatch):
    started = []
    monkeypatch.setattr(clip_browser, "open_bug_report", lambda title, message: started.append((title, message)))
    post_clip_save(tmp_path)
    tools = page(tmp_path)
    assert tools.js("$('status-actions').hidden")
    tools.js("setStatus('Export failed: ffmpeg failed (analysing)', true)")
    assert not tools.js("$('status-actions').hidden")
    tools.js("$('status-copy').click()", gesture=True)
    assert tools.wait_for("$('status-copy').textContent !== 'Copy'"), "Copy did nothing"
    assert tools.js("$('status-copy').textContent") == "Copied"
    tools.js("$('status-report').click()")
    deadline = time.monotonic() + 5 * devtools.SLOWNESS
    while not started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert started == [("ClipEm Editor", "Export failed: ffmpeg failed (analysing)")]
    tools.js("setStatus('Exported.')")
    assert tools.js("$('status-actions').hidden")  # not for news that isn't an error


def test_an_mpeg_ts_clip_plays_from_its_preview_copy(tmp_path, page):
    """The window can't open MPEG-TS (or FLV) itself: it's sent a copy it can."""
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=3", "-f", "lavfi",
                    "-i", "sine=d=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(tmp_path / "Replay-t.ts")], check=True)
    tools = page(tmp_path)
    tools.js("select('Replay-t.ts')")
    assert tools.wait_for("player.readyState >= 1 && isFinite(player.duration) || !!player.error", seconds=30)
    assert tools.js("player.error && player.error.message") is None
    assert tools.js("player.duration") == pytest.approx(3, abs=0.2) and tools.js("player.videoWidth") == 160


# --- Picking several clips, the bulk bar and tags ------------------------------------

SHOWN = "[...document.querySelectorAll('#clip-list .clip')].map((li) => li.dataset.name)"
PICKED = "[...document.querySelectorAll('#clip-list .clip.picked')].map((li) => li.dataset.name)"


@pytest.fixture
def clips(tmp_path, monkeypatch):
    """make(count) -> the folder with that many clips, newest first as
    c1.mp4, c2.mp4... - its edits, export records and tags kept in tmp_path."""
    editor_class = clip_browser.Editor
    monkeypatch.setattr(clip_browser, "Editor", lambda: editor_class(
        edits_dir=str(tmp_path / "edits"), exports_path=str(tmp_path / "exports.json"),
        tags_path=str(tmp_path / "tags.json")))

    def make(count):
        folder = tmp_path / "clips"
        folder.mkdir()
        source = tmp_path / "source.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=1",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)], check=True)
        now = time.time()
        for index in range(1, count + 1):
            shutil.copy(source, folder / f"c{index}.mp4")
            os.utime(folder / f"c{index}.mp4", (now - 3600 * index, now - 3600 * index))
        return folder

    return make


def click(tools, name, ctrl=False, shift=False):
    tools.js(f"document.querySelector('#clip-list [data-name={json.dumps(name)}]').dispatchEvent("
             f"new MouseEvent('click', {{bubbles: true, ctrlKey: {json.dumps(ctrl)}, shiftKey: {json.dumps(shift)}}}))")


def key(tools, name, ctrl=False, target="document.activeElement"):
    tools.js(f"{target}.dispatchEvent(new KeyboardEvent('keydown', "
             f"{{key: {json.dumps(name)}, ctrlKey: {json.dumps(ctrl)}, bubbles: true}}))")


def choose(tools, action):
    tools.js(f"(() => {{ const c = $('bulk-action'); c.value = {json.dumps(action)};"
             " c.dispatchEvent(new Event('change')); })()")


def test_ctrl_and_shift_pick_clips_and_show_the_bulk_bar(clips, page):
    tools = page(clips(5))
    assert tools.wait_for("state.selected === 'c1.mp4'")
    bar = "$('bulk-bar').hidden"
    assert tools.js(bar) is True and tools.js(PICKED) == []
    # Ctrl: one by one - the one clicked opens.
    click(tools, "c3.mp4", ctrl=True)
    assert tools.js(PICKED) == ["c1.mp4", "c3.mp4"] and tools.js("state.selected") == "c3.mp4"
    assert tools.js(bar) is False and tools.js("$('bulk-count').textContent") == "2 selected"
    assert tools.js("$('bulk-ok').disabled") is True  # nothing chosen yet
    # Shift: from the last one clicked to this one.
    click(tools, "c5.mp4", shift=True)
    assert tools.js(PICKED) == ["c3.mp4", "c4.mp4", "c5.mp4"] and tools.js("state.selected") == "c5.mp4"
    click(tools, "c1.mp4", shift=True)  # the range starts at the same clip
    assert tools.js(PICKED) == ["c1.mp4", "c2.mp4", "c3.mp4"]
    # Ctrl on a picked one takes it out, and what's open stays open.
    click(tools, "c2.mp4", ctrl=True)
    assert tools.js(PICKED) == ["c1.mp4", "c3.mp4"] and tools.js("state.selected") == "c1.mp4"
    choose(tools, "delete")
    assert tools.js("$('bulk-ok').disabled") is False
    choose(tools, "")
    assert tools.js("$('bulk-ok').disabled") is True
    # Escape: back to the open clip.
    key(tools, "Escape", target="document.body")
    assert tools.js(bar) is True and tools.js(PICKED) == [] and tools.js("state.selected") == "c1.mp4"
    # Ctrl+A in the list: every clip shown.
    tools.js("document.querySelector('#clip-list .clip').focus()")
    key(tools, "a", ctrl=True)
    assert tools.js(PICKED) == tools.js(SHOWN) and len(tools.js(PICKED)) == 5
    # The X clears it.
    tools.js("$('bulk-clear').click()")
    assert tools.js(bar) is True and tools.js(PICKED) == []
    # A plain click: just that clip.
    key(tools, "a", ctrl=True, target="document.body")
    click(tools, "c4.mp4")
    assert tools.js(bar) is True and tools.js(PICKED) == [] and tools.js("state.selected") == "c4.mp4"
    # A clip a filter hides is no longer picked.
    key(tools, "a", ctrl=True, target="document.body")
    tools.js("(() => { const box = $('filter-search'); box.value = 'c2'; box.dispatchEvent(new Event('input')); })()")
    assert tools.js(SHOWN) == ["c2.mp4"] and tools.js(bar) is True
    tools.js("(() => { const box = $('filter-search'); box.value = ''; box.dispatchEvent(new Event('input')); })()")
    assert tools.js(PICKED) == []


@pytest.mark.parametrize("modifiers", [2, 8, 2 | 8], ids=["ctrl", "shift", "ctrl+shift"])
def test_the_wheel_scrolls_the_clip_list_with_ctrl_or_shift_held(clips, page, modifiers):
    tools = page(clips(30))
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    assert tools.wait_for("list.scrollHeight > list.clientHeight + 200"), "the list doesn't overflow"
    ratio = tools.js("devicePixelRatio")
    # DevTools input skips Electron's Ctrl+wheel zoom: what stops it is the page cancelling the wheel.
    tools.js("window.wheels = []; addEventListener('wheel', (e) => wheels.push(e.defaultPrevented))")
    box = tools.js("(() => { const r = list.getBoundingClientRect();"
                   " return [r.left + r.width / 2, r.top + r.height / 2]; })()")

    def wheel(delta_y):
        tools.call("Input.dispatchMouseEvent", type="mouseWheel", x=box[0], y=box[1],
                   deltaX=0, deltaY=delta_y, modifiers=modifiers)

    wheel(120)  # a real wheel turn, the keys held down
    assert tools.wait_for("list.scrollTop > 0"), "the list didn't scroll down"
    down = tools.js("list.scrollTop")
    wheel(-120)
    assert tools.wait_for(f"list.scrollTop < {down}"), "the list didn't scroll back up"
    assert tools.js("wheels") == [True, True]
    assert tools.js("devicePixelRatio") == ratio  # Ctrl didn't zoom the page
    assert tools.js("list.scrollLeft") == 0


# Counts the page's thumbnail requests: how many at once at most, and in all.
COUNT_THUMB_FETCHES = """(() => {
  window.thumbFetches = { now: 0, most: 0, all: [] };
  const real = window.fetch;
  window.fetch = (url, options) => {
    if (!String(url).startsWith('thumb/')) return real(url, options);
    thumbFetches.all.push(String(url).split('?')[0]);
    thumbFetches.most = Math.max(thumbFetches.most, ++thumbFetches.now);
    const p = real(url, options);
    p.finally(() => thumbFetches.now--).catch(() => {});
    return p;
  };
})()"""
LOADED_THUMBS = "[...document.querySelectorAll('#clip-list .thumb img')].filter((i) => i.src.startsWith('blob:')).length"


def slow_thumbnails(monkeypatch, seconds):
    real = clip_browser.Thumbnailer.thumbnail

    def thumbnail(self, path):
        time.sleep(seconds)
        return real(self, path)

    monkeypatch.setattr(clip_browser.Thumbnailer, "thumbnail", thumbnail)


def test_only_the_thumbnails_in_view_load_two_at_a_time(clips, page, monkeypatch):
    slow_thumbnails(monkeypatch, 0.2)
    folder = clips(30)
    for index in range(1, 31):  # each its own thumbnail
        with open(folder / f"c{index}.mp4", "ab") as f:
            f.write(bytes(index))
    tools = page(folder)
    tools.js(COUNT_THUMB_FETCHES)
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    # By the thumbnail's own box, as the page's IntersectionObserver (300px past the list) sees it.
    in_view = tools.js("[...document.querySelectorAll('#clip-list .clip .thumb img')].filter((img) =>"
                       " img.getBoundingClientRect().top < list.getBoundingClientRect().bottom + 300).length")
    assert 0 < in_view < 30
    assert tools.wait_for(f"{LOADED_THUMBS} >= {in_view}", 30), "the thumbnails in view didn't load"
    time.sleep(0.5)
    assert tools.js(LOADED_THUMBS) < 30  # not those far below
    assert tools.js("thumbFetches.most") <= clip_browser.MAX_THUMBNAIL_JOBS
    tools.js("list.scrollTop = list.scrollHeight")
    last = "document.querySelector('#clip-list [data-name=\"c30.mp4\"] .thumb img')"
    assert tools.wait_for(f"{last}.src.startsWith('blob:')", 30), "scrolled into view, it didn't load"
    assert tools.js("thumbFetches.most") <= clip_browser.MAX_THUMBNAIL_JOBS


def test_a_thumbnail_the_server_is_busy_for_is_asked_for_again(clips, page, monkeypatch):
    real = clip_browser.Thumbnailer.thumbnail
    asked = {}

    def thumbnail(self, path):
        asked[path] = asked.get(path, 0) + 1
        return clip_browser.BUSY if asked[path] < 3 else real(self, path)

    monkeypatch.setattr(clip_browser.Thumbnailer, "thumbnail", thumbnail)
    tools = page(clips(2))
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    assert tools.wait_for(f"{LOADED_THUMBS} === 2", 20), "the thumbnails never loaded"
    assert len(asked) == 2 and min(asked.values()) >= 3  # (more if opening the first clip stopped one)


def test_opening_a_clip_and_bulk_actions_go_before_the_thumbnails(clips, page, monkeypatch):
    slow_thumbnails(monkeypatch, 3)
    tools = page(clips(6))
    tools.js(COUNT_THUMB_FETCHES)
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    assert tools.wait_for("thumbs.loading.size === 2"), "no thumbnails loading"
    # A clip clicked: those loading are stopped, and none starts until it's
    # open (its editor's loading held here until let go: a tiny clip opens
    # faster than the test can look).
    tools.js("window.realLoadEditor = loadEditor; window.loadEditor = (name) =>"
             " new Promise((r) => { window.letOpenFinish = () => r(realLoadEditor(name)); })")
    click(tools, "c4.mp4")
    assert tools.js("thumbs.loading.size") == 0 and tools.js("thumbs.userJobs") >= 1
    started = tools.js("thumbFetches.all.length")
    time.sleep(1)
    assert tools.js("thumbFetches.all.length") == started  # none while it opens
    tools.js("letOpenFinish(); window.loadEditor = realLoadEditor")
    assert tools.wait_for("ed.info && ed.name === 'c4.mp4'"), "the clip didn't open"
    assert tools.wait_for("thumbs.userJobs === 0")
    assert tools.wait_for(f"thumbFetches.all.length > {started}"), "the thumbnails didn't go on after"
    # A bulk action: the same, for all of it (its move held here until let go).
    tools.js("window.chooseFolder = async () => '/x';"
             " window.moveClips = () => new Promise((r) => { window.letMoveFinish = r; })")
    click(tools, "c1.mp4", ctrl=True)
    assert tools.wait_for("ed.name === 'c1.mp4' && thumbs.userJobs === 0 && thumbs.loading.size > 0")
    choose(tools, "move")
    assert tools.wait_for("!$('bulk-ok').disabled"), "Move All wasn't ready"
    tools.js("$('bulk-ok').click()")
    assert tools.wait_for("typeof letMoveFinish === 'function'"), "the move didn't start"
    assert tools.js("thumbs.loading.size") == 0
    started = tools.js("thumbFetches.all.length")
    time.sleep(1)
    assert tools.js("thumbFetches.all.length") == started  # none while it runs
    tools.js("letMoveFinish()")
    assert tools.wait_for(f"thumbFetches.all.length > {started}"), "the thumbnails didn't go on after the move"


def test_delete_all_moves_the_picked_clips_to_the_trash(clips, page, monkeypatch):
    folder = clips(3)
    shutil.copy(folder / "c2.mp4", folder / "c2-small.mp4")
    monkeypatch.setattr(clip_browser, "move_to_trash", lambda path, system=None: os.remove(path))
    tools = page(folder)
    assert tools.wait_for("state.selected === 'c1.mp4'")
    click(tools, "c2.mp4", ctrl=True)
    choose(tools, "delete")
    tools.js("window.confirm = () => false")  # No: nothing goes
    tools.js("$('bulk-ok').click()")
    assert tools.js(SHOWN) == ["c1.mp4", "c2.mp4", "c3.mp4"] and os.path.exists(folder / "c1.mp4")
    assert tools.js(PICKED) == ["c1.mp4", "c2.mp4"] and tools.js("$('bulk-action').value") == "delete"
    tools.js("window.asked = null; window.confirm = (text) => { window.asked = text; return true; }")
    tools.js("$('bulk-ok').click()")
    assert tools.wait_for("state.clips.length === 1"), tools.js("$('status').textContent")
    assert "Move these 2 clips" in tools.js("asked") and "c2.mp4 (and c2-small.mp4)" in tools.js("asked")
    assert sorted(os.listdir(folder)) == ["c3.mp4"]
    assert tools.js(SHOWN) == ["c3.mp4"] and tools.js("$('bulk-bar').hidden") is True
    assert "Moved 2 clips" in tools.js("$('status').textContent")
    assert tools.js("$('bulk-action').value") == ""
    tools.js("$('undo-toast').querySelector('button').click()")
    assert tools.wait_for("state.clips.length === 3")
    assert sorted(os.listdir(folder)) == ["c1.mp4", "c2-small.mp4", "c2.mp4", "c3.mp4"]


def test_move_all_asks_for_a_folder_then_moves_the_picked_clips(clips, page, tmp_path):
    folder = clips(3)
    dest = tmp_path / "dest"
    dest.mkdir()
    tools = page(folder)
    assert tools.wait_for("state.selected === 'c1.mp4'")
    assert tools.js("$('bulk-action').querySelector('[value=move]').hidden") is False  # ClipEm's window
    click(tools, "c2.mp4", ctrl=True)
    # Cancelling the folder dialog: nothing chosen.
    tools.js("window.chooseFolder = async () => null")
    choose(tools, "move")
    assert tools.wait_for("$('bulk-action').value === ''")
    assert tools.js("$('bulk-ok').disabled") is True
    tools.js(f"window.asked = null; window.chooseFolder = async (from, title) => {{ asked = title;"
             f" return {json.dumps(str(dest))}; }}")
    choose(tools, "move")
    assert tools.wait_for("!$('bulk-ok').disabled")
    assert tools.js("asked") == "Move clips to"
    assert tools.js("$('bulk-action').selectedOptions[0].text") == f"Move All → {dest}"
    assert tools.js("$('bulk-action').title") == str(dest)
    tools.js("$('bulk-ok').click()")
    assert tools.wait_for("state.clips.length === 1"), tools.js("$('status').textContent")
    assert sorted(os.listdir(dest)) == ["c1.mp4", "c2.mp4"] and sorted(os.listdir(folder)) == ["c3.mp4"]
    assert tools.wait_for(f"$('status').textContent.startsWith({json.dumps(f'Moved 2 clips to {dest}')})"), \
        tools.js("$('status').textContent")
    assert tools.js("$('bulk-action').selectedOptions[0].text") == "Choose..."
    assert tools.js("$('bulk-action').title") == ""


def test_set_tags_on_several_clips_shows_which_have_which(clips, page):
    folder = clips(3)
    tools = page(folder)
    assert tools.wait_for("state.selected === 'c1.mp4'")
    tools.js("api('api/tags', {names: ['c1.mp4'], add: ['Funny']}).then(() => loadClips())")
    assert tools.wait_for("state.clips[0].tags.includes('Funny')")
    click(tools, "c2.mp4", ctrl=True)
    choose(tools, "tags")
    assert tools.wait_for("$('tags-dialog').open")
    assert tools.js("$('tags-for').textContent") == "2 clips"
    applied = "[...$('tags-applied').querySelectorAll('.tag-chip')].map((c) => c.querySelector('.tag-label').textContent)"
    assert tools.js(applied) == ["Not Exported", "Funny 1 of 2"]
    assert tools.js("$('tags-applied').querySelector('[data-tag=Funny]').classList.contains('partial')")
    # Clicking the partial one puts it on both; a new one typed; Not Exported taken off.
    tools.js("$('tags-applied').querySelector('[data-tag=Funny] .tag-label').click()")
    tools.js("$('tags-input').value = '  montage  '")
    key(tools, "Enter", target="$('tags-input')")
    tools.js("$('tags-applied').querySelector('[data-tag=\"Not Exported\"] .tag-remove').click()")
    assert tools.js(applied) == ["Funny", "montage"]
    known = "[...$('tags-known').querySelectorAll('.tag-chip')].map((c) => c.dataset.tag)"
    assert tools.js(known) == ["Not Exported", "Edited Not Exported", "Edited And Exported", "Exported Video",
                               "Funny", "montage"]
    tools.js("$('tags-save').click()")
    assert tools.js("$('tags-dialog').open") is False
    # Staged until OK.
    assert tools.js("$('bulk-action').selectedOptions[0].text") == "Set Tags (+2 / −1)"
    assert tools.js("state.clips.find((c) => c.name === 'c2.mp4').tags") == ["Not Exported"]
    tools.js("$('bulk-ok').click()")
    assert tools.wait_for("state.clips.find((c) => c.name === 'c2.mp4').tags.includes('montage')")
    tags = "Object.fromEntries(state.clips.map((c) => [c.name, c.tags]))"
    assert tools.js(tags) == {"c1.mp4": ["Funny", "montage"], "c2.mp4": ["Funny", "montage"],
                              "c3.mp4": ["Not Exported"]}
    badges = "[...document.querySelector('#clip-list [data-name=\"c2.mp4\"]').querySelectorAll('.badge')].map((b) => b.textContent)"
    assert tools.js(badges) == ["Funny", "montage"]
    assert tools.js("$('bulk-bar').hidden") is True
    # Cancelling the dialog chooses nothing.
    click(tools, "c3.mp4", ctrl=True)
    choose(tools, "tags")
    tools.js("$('tags-cancel').click()")
    assert tools.js("$('bulk-action').value") == "" and tools.js("$('bulk-ok').disabled") is True


def test_a_clips_tags_button_edits_its_tags_and_a_tag_can_be_forgotten(clips, page):
    folder = clips(2)
    tools = page(folder)
    assert tools.wait_for("state.selected === 'c1.mp4'")
    buttons = "[...document.querySelector('#clip-list .clip').querySelectorAll('.clip-action')].map((b) => b.className)"
    assert tools.js(buttons) == ["clip-action clip-tags", "clip-action clip-reveal", "clip-action clip-delete"]
    open_tags = "document.querySelector('#clip-list [data-name=\"c2.mp4\"] .clip-tags').click()"
    tools.js(open_tags)
    assert tools.js("$('tags-dialog').open") and tools.js("$('tags-for').textContent") == "c2.mp4"
    assert tools.js("state.selected") == "c1.mp4"  # not opened
    tools.js("$('tags-input').value = 'Clutch'; $('tags-add').click()")
    tools.js("$('tags-cancel').click()")  # Cancel: not added
    assert tools.js("state.clips.find((c) => c.name === 'c2.mp4').tags") == ["Not Exported"]
    tools.js(open_tags)
    tools.js("$('tags-input').value = 'Clutch'; $('tags-add').click()")
    tools.js("$('tags-known').querySelector('[data-tag=\"Exported Video\"] .tag-label').click()")
    tools.js("$('tags-save').click()")  # one clip: saved straight away
    assert tools.wait_for("state.clips.find((c) => c.name === 'c2.mp4').tags.length === 3"), \
        tools.js("JSON.stringify([$('status').textContent, state.clips.map((c) => [c.name, c.tags])])")
    assert tools.js("state.clips.find((c) => c.name === 'c2.mp4').tags") == ["Not Exported", "Exported Video", "Clutch"]
    custom = "document.querySelector('#clip-list [data-name=\"c2.mp4\"] .badge.custom')?.textContent || null"
    assert tools.js(custom) == "Clutch"
    # In the Tags filter.
    options = "[...$('filter-tags-menu').querySelectorAll('label')].map((l) => l.textContent)"
    assert "Clutch (1)" in tools.js(options)
    # Forgetting it, from Previously Used: gone from every clip (ClipEm's own tags can't be).
    tools.js("$('filter-tags-menu').querySelector('input[value=Clutch]').click()")
    assert tools.js(SHOWN) == ["c2.mp4"]
    tools.js(open_tags)
    assert tools.js("$('tags-known').querySelector('[data-tag=\"Not Exported\"] .tag-remove')") is None
    tools.js("window.confirm = (text) => { window.asked = text; return true; }")
    tools.js("$('tags-known').querySelector('[data-tag=Clutch] .tag-remove').click()")
    assert tools.wait_for("!state.knownTags.includes('Clutch')")
    assert tools.js("asked") == "Remove the tag Clutch from 1 clip?"
    assert tools.js("state.clips.find((c) => c.name === 'c2.mp4').tags") == ["Not Exported", "Exported Video"]
    assert tools.js("filters.tags") == [] and len(tools.js(SHOWN)) == 2
    tools.js("$('tags-cancel').click()")
    assert tools.js("api('api/clips').then((d) => d.clips.find((c) => c.name === 'c2.mp4').tags)") == [
        "Not Exported", "Exported Video"]


def test_a_saved_status_filter_becomes_the_tags_filter(clips, page):
    tools = page(clips(2))
    tools.js("localStorage.setItem(FILTERS_KEY, JSON.stringify({game: '', status: 'edited', exports: true}))")
    reload(tools)
    assert tools.js("filters.tags") == ["Edited Not Exported"]
    assert tools.js("$('filter-tags').textContent") == "Edited Not Exported" and tools.js(SHOWN) == []
    tools.js("localStorage.setItem(FILTERS_KEY, JSON.stringify({status: 'nonsense'}))")
    reload(tools)
    assert tools.js("filters.tags") == [] and len(tools.js(SHOWN)) == 2


def test_a_clip_list_asked_for_before_a_tag_save_doesnt_undo_it(clips, page):
    """The list is polled: one that left before tags were saved, and comes
    back after, has the old tags - it's asked for again, not shown."""
    tools = page(clips(2))
    assert tools.wait_for("state.selected === 'c1.mp4'")
    tags = tools.js("""(async () => {
      const real = api;
      const stale = await real('api/clips');
      let release;
      const gate = new Promise((done) => { release = done; });
      let first = true;
      window.api = (path, body) => {
        if (path !== 'api/clips' || !first) return real(path, body);
        first = false;
        return gate.then(() => stale);
      };
      const pending = loadClips();
      await applyTags(['c2.mp4'], {add: ['Late'], remove: []});
      release();
      await pending;
      window.api = real;
      return state.clips.find((c) => c.name === 'c2.mp4').tags;
    })()""")
    assert tags == ["Not Exported", "Late"]
    assert tools.js("loadClips().then(() => state.clips.find((c) => c.name === 'c2.mp4').tags)") == [
        "Not Exported", "Late"]


def test_the_tags_dialog_opened_again_straight_after_cancel_stays_open(clips, page):
    """Cancel's close event arrives a moment later - it mustn't cancel the
    edit the dialog was opened again for."""
    tools = page(clips(2))
    assert tools.wait_for("state.selected === 'c1.mp4'")
    tools.js("openTagsDialog(['c2.mp4'], () => {}); $('tags-cancel').click();"
             " window.saved = null; openTagsDialog(['c2.mp4'], (changes) => { window.saved = changes; })")
    tools.js("new Promise((done) => setTimeout(done, 200))")
    assert tools.js("$('tags-dialog').open") is True and tools.js("tagEdit !== null")
    tools.js("$('tags-input').value = 'Clutch'; $('tags-add').click(); $('tags-save').click()")
    assert tools.js("saved") == {"add": ["Clutch"], "remove": []}


@pytest.mark.parametrize("how", ["move", "rename"])
def test_an_edit_made_just_before_a_move_or_rename_is_kept(clips, page, tmp_path, how):
    """The edit's saved (a moment after it's made) before the clip goes -
    a save that came after would find no clip to save it for."""
    folder = clips(2)
    dest = tmp_path / "dest"
    dest.mkdir()
    tools = page(folder)
    assert tools.wait_for("state.selected === 'c1.mp4' && ed.info")
    tools.js("change(() => { ed.fade_in = 0.7; })")  # saved after SAVE_DELAY_MS
    if how == "move":
        tools.js(f"moveClips(['c1.mp4', 'c2.mp4'], {json.dumps(str(dest))})")
        assert tools.wait_for("state.clips.length === 0 || !state.clips.some((c) => c.name === 'c1.mp4')")
        assert tools.wait_for("$('status').textContent.startsWith('Moved 2 clips')"), tools.js("$('status').textContent")
        tools.js(f"api('api/folder', {{path: {json.dumps(str(dest))}}})")
        name = "c1.mp4"
    else:
        tools.js("renameClip('c1.mp4', 'Renamed')")
        assert tools.wait_for("state.selected === 'Renamed.mp4' && ed.info"), tools.js("$('status').textContent")
        name = "Renamed.mp4"
    saved = tools.js(f"api('api/project?name={name}').then((d) => d.project.fade_in)")
    assert saved == pytest.approx(0.7)


def test_set_tags_chosen_for_some_clips_is_dropped_when_others_are_picked(clips, page):
    tools = page(clips(3))
    assert tools.wait_for("state.selected === 'c1.mp4'")
    click(tools, "c2.mp4", ctrl=True)
    choose(tools, "tags")
    tools.js("$('tags-input').value = 'Funny'; $('tags-add').click(); $('tags-save').click()")
    assert tools.js("$('bulk-ok').disabled") is False
    click(tools, "c3.mp4", ctrl=True)  # worked out for c1 and c2, not c3
    assert tools.js("$('bulk-action').value") == "" and tools.js("$('bulk-ok').disabled") is True


@pytest.fixture(autouse=True)
def open_requests(tmp_path, monkeypatch):
    """Edit Now's requests (clip_browser.request_open) - never the real one."""
    monkeypatch.setattr(clip_browser, "OPEN_REQUEST_PATH", str(tmp_path / "open-request.json"))


# Every shown <select>'s choices whose text is wider than the box shows (less its arrow).
CUT_OFF_SELECTS = """(() => {
  const ctx = document.createElement('canvas').getContext('2d');
  const cut = [];
  for (const select of document.querySelectorAll('select')) {
    if (!select.offsetParent) continue;
    const style = getComputedStyle(select);
    ctx.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const room = select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 16;
    for (const option of select.options) {
      if (option.hidden || option.disabled) continue;
      if (ctx.measureText(option.textContent).width > room) cut.push([select.id || select.className, option.textContent]);
    }
  }
  return cut;
})()"""


def _clip(folder, name, seconds=2, size="160x90"):
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=s={size}:r=30:d={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(folder / name)], check=True)


def test_edit_now_opens_its_clip_in_the_open_editor(tmp_path, page):
    folder = tmp_path / "clips"
    folder.mkdir()
    _clip(folder, "Replay-old.mp4")
    os.utime(folder / "Replay-old.mp4", (1000, 1000))
    _clip(folder, "Replay-new.mp4")
    tools = page(folder)
    assert tools.wait_for("state.selected === 'Replay-new.mp4'"), "the newest didn't open"
    clip_browser.request_open(str(folder / "Replay-old.mp4"))
    assert tools.wait_for("state.selected === 'Replay-old.mp4'", seconds=20), "Edit Now's clip didn't open"


def test_the_folder_offer_makes_the_viewed_folder_the_clips_folder(tmp_path, page, monkeypatch):
    folder = tmp_path / "clips"
    folder.mkdir()
    _clip(folder, "Replay-a.mp4")
    saved = []
    monkeypatch.setattr(clip_browser.obs_apply, "save_obs_settings", lambda new, old: saved.append(new) or "queued")
    tools = page(folder)
    tools.js(f"folderOffer({json.dumps(str(folder))}, {json.dumps(str(folder))})")
    assert tools.js("$('folder-offer').hidden"), "offered for the folder clips already go to"
    tools.js(f"folderOffer({json.dumps(str(folder))}, '/somewhere/else')")
    assert tools.js("!$('folder-offer').hidden && $('folder-offer-text').textContent") == "Save new clips here too?"
    tools.js("$('folder-offer-yes').click()")
    assert tools.wait_for("$('folder-offer-text').textContent.startsWith('Saved. Restart OBS')")
    assert saved == [{"clip_folder": str(folder)}]
    assert tools.js("$('folder-offer-yes').textContent") == "Restart OBS now"
    tools.js("$('folder-offer-no').click()")
    assert tools.js("$('folder-offer').hidden")


def test_the_inputs_track_and_overlay_in_both_modes(tmp_path, page, monkeypatch):
    import input_capture

    folder = tmp_path / "clips"
    folder.mkdir()
    _clip(folder, "Replay-keys.mp4", seconds=4, size="640x360")
    # W held from 3 to 1 s before the save - the end of the clip.
    (folder / "Replay-keys-inputs.json").write_text(json.dumps(
        {"version": 1, "latency": 0, "keys": {"W": [[-3, -1]], "Space": [[-0.5, 0]]},
         "pad": {"buttons": {}, "axes": {}}}))
    settings = dict(input_capture.normalize_settings({"position": "top-left", "opacity": 1}), auto_show=True)
    monkeypatch.setattr(input_capture, "load_settings", lambda: settings)
    import input_overlays

    monkeypatch.setattr(input_overlays, "USER_DIR", str(tmp_path / "input-overlays"))
    input_overlays.save_user_overlay("user:Mine", input_overlays.keyboard_overlay(["W", "Space"], "Mine"))
    tools = page(folder)
    assert tools.wait_for("ed.name === 'Replay-keys.mp4' && !!ed.inputs"), "the clip's inputs didn't load"
    for mode in ("trim", "multi"):
        tools.js(f"setMode('{mode}')")
        assert tools.js("document.querySelectorAll('.inputs-row').length") == 1, mode
        assert tools.js("document.querySelectorAll('.inputs-row .input-press').length") == 2, mode
        assert tools.js("document.querySelector('.inputs-row').nextElementSibling.classList.contains('video-row')")
    # Its On/Off sits in the bar above the tracks, by its title; the track has no button.
    toggle = "$('inputs-toggle')"
    assert tools.js("$('transport').contains($('inputs-toggle')) && !$('inputs-tools').hidden")
    assert tools.js(f"{toggle}.getAttribute('aria-pressed')") == "true"
    assert tools.js(f"{toggle}.textContent") == "On"
    assert tools.js("document.querySelector('.inputs-row strong').textContent") == "Inputs Overlay"
    assert tools.js("document.querySelectorAll('.inputs-row button').length") == 0

    # Over the video while W is down, the key in the pressed colour.
    tools.js("seek(2); drawInputs(2)")
    assert not tools.js("$('inputs-overlay').hidden")
    pressed = tools.js("""(() => {
      const c = $('inputs-overlay'), s = c.width / ed.info.width;
      const layout = currentOverlay().layout;
      const p = overlayPlacement(overlaySettings(), ed.info.width, ed.info.height, overlayChoice(), layout);
      const pad = p.unit * layout.style.padding;
      const box = layout.boxes.find((b) => b.inputs.includes('W'));
      const x = (p.left + pad + (box.x + box.w * 0.2) * p.unit) * s;
      const y = (p.top + pad + (box.y + box.h * 0.2) * p.unit) * s;
      return Array.from(c.getContext('2d').getImageData(Math.round(x), Math.round(y), 1, 1).data);
    })()""")
    # Near it, not exact: Windows' canvas comes out a few levels off.
    assert all(abs(a - b) <= 16 for a, b in zip(pressed[:3], [0x20, 0x80, 0xEC], strict=True)), pressed

    # The toggle hides it, as one undo step.
    tools.js(f"{toggle}.click()")
    assert tools.js(f"{toggle}.getAttribute('aria-pressed')") == "false"
    assert tools.js(f"{toggle}.textContent") == "Off"
    assert tools.js("document.querySelector('.inputs-row')") is None  # no track while it's off
    tools.js("drawInputs(2)")
    assert tools.js("$('inputs-overlay').hidden")
    tools.js("undo()")
    assert tools.js("ed.inputs_overlay") is None
    assert tools.js(f"{toggle}.getAttribute('aria-pressed')") == "true"

    # The edit keeps it.
    tools.js(f"{toggle}.click(); flushSave()")
    assert tools.wait_for("ed.saveTimer === null")
    time.sleep(0.5)
    reload(tools)
    assert tools.wait_for("ed.name === 'Replay-keys.mp4' && !!ed.inputs")
    assert tools.js("ed.inputs_overlay && ed.inputs_overlay.shown") is False
    tools.js(f"{toggle}.click()")

    # Its panel moves and sizes it.
    tools.js("$('inputs-button').click()")
    assert tools.js("!$('panel').hidden && $('panel').textContent.includes('Input overlay')")
    # Its first choice is which overlay: the edit's own, kept apart from Settings' - the presets
    # among them, and last, Edit In Settings. Its label says Preset.
    names = tools.js("Array.from($('panel').querySelector('select.overlay-which').options).map((o) => o.value)")
    assert "user:Mine" in names and "preset:wasd-mouse" in names and "preset:controller" in names
    assert tools.js("$('panel').querySelector('select.overlay-which').options[" + str(len(names) - 1) + "]"
                    ".textContent") == "Edit In Settings"
    assert tools.js("$('panel').querySelector('select.overlay-which').previousElementSibling.textContent") == "Preset"
    tools.js("const o = $('panel').querySelector('select.overlay-which'); o.value = 'user:Mine'; "
             "o.dispatchEvent(new Event('change'))")
    assert tools.js("ed.inputs_overlay.overlay") == "user:Mine"
    assert tools.wait_for("currentOverlay() && currentOverlay().id === 'user:Mine'")
    tools.js("const s = $('panel').querySelector('select.overlay-where'); s.value = 'bottom-right'; "
             "s.dispatchEvent(new Event('change'))")
    assert tools.js("ed.inputs_overlay.x > 0.5 && ed.inputs_overlay.y > 0.5")
    assert tools.js("$('panel').querySelector('select.overlay-where').value") == "bottom-right"  # not Custom


def test_the_input_overlay_drags_on_the_video_and_opens_the_overlay_editor(tmp_path, page, monkeypatch):
    import input_capture

    folder = tmp_path / "clips"
    folder.mkdir()
    _clip(folder, "Replay-drag.mp4", seconds=3, size="640x360")
    (folder / "Replay-drag-inputs.json").write_text(json.dumps(
        {"version": 1, "latency": 0, "keys": {"W": [[-2, -1]]}, "pad": {"buttons": {}, "axes": {}}}))
    settings = dict(input_capture.normalize_settings({"position": "top-left", "keys": ["W"]}), auto_show=True)
    monkeypatch.setattr(input_capture, "load_settings", lambda: settings)
    opened = []
    monkeypatch.setattr(clip_browser, "open_settings", lambda tab=None: opened.append(tab) or True)
    tools = page(folder)
    assert tools.wait_for("ed.name === 'Replay-drag.mp4' && !!ed.inputs"), "the clip's inputs didn't load"
    tools.js("seek(1); drawInputs(1)")
    centre = """(() => {
      const r = $('stage').getBoundingClientRect(), f = exportFrame();
      const p = overlayPlacement(overlaySettings(), f.w, f.h, overlayChoice(), currentOverlay().layout);
      return [r.left + (f.x + p.left + p.width / 2) * r.width / ed.info.width,
              r.top + (f.y + p.top + p.height / 2) * r.height / ed.info.height, r.width, r.height];
    })()"""

    # The headless window may leave the video no room, and the editor's
    # ResizeObserver (fitStage) can size the stage back down between two
    # calls: so it's given room, and the overlay found and dragged, in one.
    sized = "($('stage').style.width = '640px', $('stage').style.height = '360px', true)"

    def ready():
        """Waits for the overlay to be drawn (and, with Edit open, to be under its own centre)."""
        assert tools.wait_for(f"{sized} && !!currentOverlay() && $('stage').getBoundingClientRect().width > 0 && "
                              f"(!ed.inputsPanel || !!overlayBoxAt(...{centre}.slice(0, 2)))")

    def drag(fx, fy):
        """Drags the overlay from its centre by fx, fy of the stage's size:
        returns where it started [x, y, width, height]."""
        return tools.js(f"""(({sized}), ((fx, fy) => {{
          const [x, y, width, height] = {centre};
          const o = {{ pointerId: 7, button: 0, bubbles: true, clientX: x, clientY: y }};
          const to = {{ ...o, clientX: x + width * fx, clientY: y + height * fy }};
          $('stage').dispatchEvent(new PointerEvent('pointerdown', o));
          document.dispatchEvent(new PointerEvent('pointermove', to));
          document.dispatchEvent(new PointerEvent('pointerup', to));
          return [x, y, width, height];
        }})({fx}, {fy}))""")

    ready()
    # Without Edit open a press on it is the video's, not the overlay's.
    drag(1 / 4, 1 / 4)
    assert tools.js("ed.inputs_overlay") is None
    tools.js("$('inputs-button').click()")
    ready()
    x, y, width, height = drag(1 / 4, 1 / 4)
    moved = tools.js("ed.inputs_overlay")
    assert moved["x"] is not None and moved["y"] is not None
    before = tools.js(f"({sized}) && {centre}")
    assert before[0] > x + width / 8 and before[1] > y + height / 8  # where it was dropped
    assert tools.js("$('panel').querySelector('select.overlay-where').value") == "moved"
    assert tools.js("$('panel').querySelector('select.overlay-where').selectedOptions[0].textContent") == "Custom"
    # Custom's X and Y say where - its centre, in the video's pixels - and can be typed.
    assert tools.js("$('panel').querySelector('.overlay-coords').hidden") is False
    assert tools.js("[+$('panel').querySelector('input.overlay-x').value, +$('panel').querySelector('input.overlay-y')"
                    ".value]") == [round(v) for v in tools.js(
                        "[ed.inputs_overlay.x * exportFrame().w, ed.inputs_overlay.y * exportFrame().h]")]
    frame_w, frame_h = tools.js("[exportFrame().w, exportFrame().h]")
    tools.js(f"(() => {{ const x = $('panel').querySelector('input.overlay-x'); x.value = {frame_w // 2};"
             f" $('panel').querySelector('input.overlay-y').value = {frame_h // 2};"
             " x.dispatchEvent(new Event('change')); })()")
    assert tools.js("[ed.inputs_overlay.x, ed.inputs_overlay.y]") == [0.5, 0.5]
    tools.js("undo()")
    # The overlay and its spot are the panel's two lists; Done its one button.
    assert tools.js("$('panel').querySelectorAll('select').length") == 2
    assert tools.js("Array.from($('panel').querySelectorAll('button')).map((b) => b.textContent)") == ["Done"]
    # A corner picked shows as that corner, not as a custom spot.
    tools.js("(() => { const w = $('panel').querySelector('select.overlay-where'); w.value = 'top-right';"
             " w.dispatchEvent(new Event('change')); })()")
    assert tools.js("$('panel').querySelector('select.overlay-where').value") == "top-right"
    tools.js("undo()")
    tools.js("undo()")  # one undo step
    assert tools.js("ed.inputs_overlay === null || ed.inputs_overlay.x === null")
    # Dragged far past the edge, it stays on the video.
    ready()
    drag(-3, -3)
    spot = tools.js("ed.inputs_overlay")
    assert 0 < spot["x"] < 0.5 and 0 < spot["y"] < 0.5

    # Edit In Settings opens Settings on Input Overlay (the clip's overlay stays as it was);
    # coming back, Settings' look is fetched again.
    before_overlay = tools.js("overlayChoice().overlay")
    tools.js("const o = $('panel').querySelector('select.overlay-which'); o.value = 'edit-in-settings'; "
             "o.dispatchEvent(new Event('change'))")
    assert tools.wait_for("$('status').textContent.includes('Input Overlay')")
    assert tools.js("overlayChoice().overlay") == before_overlay
    assert tools.js("$('panel').querySelector('select.overlay-which').value") == (before_overlay or "")
    assert opened == [clip_browser.OVERLAY_SETTINGS_TAB]
    settings.update(x=0.25, y=0.75)
    tools.js("refreshOverlays()")
    assert tools.wait_for("ed.inputs.settings.x === 0.25 && ed.inputs.settings.y === 0.75")
    assert tools.js("$('panel').querySelector('select.overlay-where').options[0].textContent") == \
        "As in Settings (X:{} Y:{})".format(*(round(v) for v in tools.js(
            "[0.25 * exportFrame().w, 0.75 * exportFrame().h]")))

    # An open dropdown isn't closed by the clip list's refresh (every few seconds): while one is
    # being chosen from, the panel and the export bar aren't rebuilt under it - then they catch up.
    tools.js("window.heldWhich = $('panel').querySelector('select.overlay-which'); heldWhich.focus()")
    tools.js("window.heldHeight = $('custom-height').options[0]")
    tools.js("loadClips()")
    time.sleep(0.5)
    assert tools.js("heldWhich.isConnected && document.activeElement === heldWhich")
    assert tools.js("heldHeight.isConnected")  # the export bar's lists kept, as they're the same
    tools.js("heldWhich.blur()")
    assert tools.wait_for("!heldWhich.isConnected")  # let go of: redrawn

    # No dropdown on the page cuts off any of its choices.
    # At a real window's size (the test window has none), the sidebar at its narrowest.
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    tools.js("$('sidebar').style.width = '360px'; renderList()")
    assert tools.js(CUT_OFF_SELECTS) == []


def test_failed_save_blocks_export_and_navigation_then_retries(clips, page):
    tools = page(clips(2))
    assert tools.wait_for("ed.name === 'c1.mp4'")
    tools.js("""window.sent = []; window.realApi = api;
        api = async (route, body) => {
          if (route === 'api/project') throw Error('write failed');
          if (route === 'api/export') { sent.push(route); throw Error('unexpected export'); }
          return realApi(route, body);
        };
        change(() => { ed.master_db = 6; });
        startExport('discord')""")
    assert tools.wait_for("!$('retry-save').hidden && $('save-state').textContent === 'Unsaved'")
    assert tools.js("!sent.length && !$('reset').disabled")
    click(tools, "c2.mp4")
    assert tools.js("ed.name === 'c1.mp4' && ed.dirty")
    tools.js("api = realApi; $('retry-save').click()")
    assert tools.wait_for("!ed.dirty && $('save-state').textContent === 'Saved'")
    tools.js("change(() => { ed.inputs_overlay = {shown:true}; }); resetEdits()")
    assert tools.js("isUnedited() && !ed.master_db && ed.inputs_overlay === null")
    assert tools.js("flushSave()")


def test_keyboard_resize_and_clip_deletion_preview(clips, page):
    folder = clips(1)
    (folder / "c1-inputs.json").write_text("{}")
    tools = page(folder)
    assert tools.wait_for("ed.name === 'c1.mp4'")
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    before = tools.js("$('sidebar').offsetWidth")
    key(tools, "ArrowRight", target="$('sidebar-resizer')")
    assert tools.js("$('sidebar').offsetWidth") > before
    tools.js("window.confirm = text => { window.promptText = text; return false; }; deleteClip('c1.mp4')")
    assert tools.js("promptText.includes('c1-inputs.json') && promptText.includes('Saved edits')")


def test_returning_to_a_clip_consumes_only_its_own_captions(clips, page, tmp_path):
    folder = clips(2)
    first = folder / "c1.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=1",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(first)], check=True)
    tools = page(folder)
    assert tools.wait_for("ed.name === 'c1.mp4'")
    identity = tools.js("ed.key")
    click(tools, "c2.mp4")
    assert tools.wait_for("ed.name === 'c2.mp4'")
    result = {"key": identity, "name": first.name, "id": "batch",
              "tracks": [{"track": 0, "cues": [{"text": "Caption", "start": 0, "end": 0.8}]}]}
    project = tmp_path / "edits" / f"{identity}.json"
    project.parent.mkdir(exist_ok=True)
    project.write_text(json.dumps({"pending_captions": result, "keep": [[0, 1]]}))
    tools.js(f"acceptCaptions({json.dumps(result)})")
    assert tools.js("!ed.captions && $('status').textContent.includes('c1.mp4')")
    click(tools, "c1.mp4")
    assert tools.wait_for("ed.captions?.tracks[0]?.cues[0]?.text === 'Caption'")
    assert tools.js("flushSave()")
    saved = json.loads(project.read_text())
    assert "pending_captions" not in saved
    assert saved["captions"]["tracks"][0]["cues"][0]["text"] == "Caption"


def test_caption_track_and_sidebar(clips, page, tmp_path, monkeypatch):
    folder = clips(1)
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=1",
                    "-f", "lavfi", "-i", "sine=duration=1", "-map", "0:v", "-map", "1:a", "-map", "1:a",
                    "-map", "1:a", "-metadata:s:a:0", "title=Mix", "-metadata:s:a:1", "title=Mic",
                    "-metadata:s:a:2", "title=Desktop", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-f", "matroska", str(folder / "c1.mp4")], check=True)
    calls = []

    def transcribe(job, ffmpeg, source, indexes, project, model, work_dir, **kwargs):
        calls.append((indexes, model))
        cues = [{"start": 0, "end": 0.2, "text": "First"}, {"start": 0.8, "end": 1, "text": "Last"}]
        return {"model": model, "tracks": [{"track": i, "cues": cues} for i in indexes]}

    monkeypatch.setattr(clip_browser, "CAPTIONS_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(clip_browser.captions, "transcribe", transcribe)
    tools = page(folder)
    tools.call("Emulation.setDeviceMetricsOverride", width=1600, height=900, deviceScaleFactor=1, mobile=False)
    assert tools.wait_for("ed.info && caps.info")
    assert tools.js("ed.info.split"), tools.js("ed.info.tracks")
    assert tools.js("$('inputs-tools').hidden && !document.querySelector('.captions-row')")
    tools.js("$('captions-toggle').click()")
    assert tools.wait_for("ed.captions?.tracks.length === 1"), tools.js("$('status').textContent")
    assert calls == [([1], "base.en")]
    assert tools.js("linesAt(0.1).length === 1 && !linesAt(0.5).length && linesAt(0.9).length === 1")
    assert tools.js("document.querySelectorAll('.captions-row').length") == 1
    tools.js("document.querySelector('.captions-expand').click()")
    assert tools.js("document.querySelectorAll('.captions-row').length") == 2
    tools.js("document.querySelector('.captions-expand').click()")
    assert tools.js("""(() => {
        const strip = document.querySelector('.transcript-strip');
        const r = strip.getBoundingClientRect();
        return document.elementFromPoint(r.left + 3, r.top + r.height / 2) === strip;
    })()""")
    tools.js("""{ const strip = document.querySelector('.transcript-strip');
        strip.value = '#ff0099';
        strip.dispatchEvent(new Event('input'));
        strip.dispatchEvent(new Event('change')); }""")
    tools.js("$('captions-toggle').click()")
    assert tools.js("$('captions-toggle').textContent === 'Off' && !document.querySelector('.captions-row')")
    tools.js("$('captions-toggle').click()")
    assert tools.js("$('captions-toggle').textContent === 'On' && !!document.querySelector('.captions-row')")
    assert tools.js("linesAt(0.1)[0].color") == "#ff0099"
    assert len(calls) == 1
    assert tools.js("!$('captions-options').lastElementChild.open")
    tools.js("document.querySelector('.captions-make summary').click()")
    assert tools.js("[...document.querySelectorAll('.captions-tracks label')].map(l=>l.textContent.trim())") == [
        "Mix", "Desktop", "Mic"]
    tools.js("""{ const model = document.querySelector('.captions-model');
        model.selectedIndex = 1;
        model.dispatchEvent(new Event('change')); }""")
    assert tools.wait_for("api('api/captions').then(info => info.default_model === caps.model)")
    assert tools.js("caps.model !== 'base.en'")
    assert tools.js("document.querySelector('.transcript-gap.pause').innerText") == "0.6 s gap"
    height = tools.js("transcript.offsetHeight")
    x, y = tools.js("(() => {const r=settingsHandle.getBoundingClientRect(); return [r.left+30,r.top+5]})()")
    tools.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1, clickCount=1)
    tools.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y + 80, button="left", buttons=1)
    tools.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y + 80, button="left", clickCount=1)
    assert tools.js("transcript.offsetHeight") == pytest.approx(height + 80, abs=1)
    height = tools.js("transcript.offsetHeight")
    key(tools, "ArrowDown", target="settingsHandle")
    assert tools.js("transcript.offsetHeight") > height
    tools.js("document.querySelector('.captions-make .primary').click()")
    assert tools.wait_for("!caps.starting && caps.info.job.state === 'idle'")
    assert calls[1] == ([1], tools.js("caps.model"))


@pytest.mark.parametrize("on", [True, False])
def test_captions_on_by_default_makes_them_for_new_clips_once(clips, page, tmp_path, monkeypatch, on):
    folder = clips(2)
    for name in ("c1.mp4", "c2.mp4"):
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=30:d=1",
                        "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", str(folder / name)], check=True)
    calls = []
    release = threading.Event()

    def transcribe(job, ffmpeg, source, indexes, project, model, work_dir, **kwargs):
        calls.append(os.path.basename(source))
        release.wait(20)
        return {"model": model, "tracks": [{"track": i, "cues": [{"start": 0, "end": 0.5, "text": "Hi"}]}
                                           for i in indexes]}

    monkeypatch.setattr(clip_browser, "CAPTIONS_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(clip_browser.captions, "transcribe", transcribe)
    monkeypatch.setattr(clip_browser, "load_run_config", lambda: {"editor_captions_on": on})
    tools = page(folder)
    assert tools.wait_for("ed.info && caps.info")
    first = tools.js("ed.name")
    second = "c2.mp4" if first == "c1.mp4" else "c1.mp4"
    if not on:
        time.sleep(1)
        assert not calls and tools.js("!ed.captions && !ed.autoCaptions")
        return
    assert tools.wait_for("caps.info.job?.state === 'running'")
    click(tools, second)  # opened while the first's are being made: it waits for them
    assert tools.wait_for(f"ed.name === '{second}' && ed.autoCaptions")
    release.set()
    assert tools.wait_for("captionsOn()"), tools.js("$('status').textContent")
    assert calls == [first, second]
    tools.js("change(() => { ed.captions = null; }); flushSave()")
    click(tools, first)
    assert tools.wait_for(f"ed.name === '{first}' && captionsOn()")
    click(tools, second)  # removed there: not made again
    assert tools.wait_for(f"ed.name === '{second}'")
    time.sleep(1)
    assert calls == [first, second] and tools.js("!ed.captions")


def test_workspace_controls(clips, page, tmp_path, monkeypatch):
    folder = clips(2)
    name = post_clip_save(folder)
    tools = page(folder)
    tools.call("Emulation.setDeviceMetricsOverride", width=1440, height=900, deviceScaleFactor=1, mobile=False)
    assert tools.wait_for("ed.info && ed.info.split && caps.info")
    tools.js("""setMode('multi'); seek(1); $('add-marker').click(); $('timeline-in').click();
        $('clip-view').value='grid'; $('clip-view').onchange();""")
    assert tools.js("ed.markers.length === 1 && scrollPane.scrollWidth > scrollPane.clientWidth && list.classList.contains('grid')")
    assert tools.js("snapToEdges(1.01, undefined, 0.01)") == 1
    tools.js("$('snap').click()")
    assert tools.js("snapToEdges(1.01, undefined, 0.01)") == 1.01
    tools.js("$('fold-tracks').click()")
    assert tools.js("document.querySelector('.audio-row.folded') !== null")
    tools.js("$('fold-tracks').click(); $('timeline-fit').click()")
    assert tools.js("document.querySelectorAll('.track-meter').length > 0")
    tools.js("""{const name = document.querySelector('.audio-row:not(.collapsed-row) .layer-title');
        name.value='Voice'; name.onchange(); }""")
    assert tools.js("ed.tracks.some(t=>t.title==='Voice')")
    tools.js("""document.querySelector('.audio-row .slider-line [role=button]').click();
        valueBox.value = '-4.5'; valueBox.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}));""")
    assert tools.js("ed.tracks.some(t=>t.volume_db===-4.5)")
    tools.js("""{ const swatch=document.querySelector('.audio-row .caption-color');
      swatch.value='#22cc66'; swatch.dispatchEvent(new Event('change')); }""")
    assert tools.js("ed.tracks.some(t=>t.color==='#22cc66')")
    tools.js("$('next-frame').click()")
    assert tools.js("position()") == pytest.approx(1 + 1/30, abs=0.01)
    tools.js("""applyCaptions({tracks:[{track:1,cues:[{start:1,end:3,text:'Hello there'},
        {start:4,end:5,text:'Hello again'}]}]}); openCaptionsSidebar(); seek(1.2);""")
    assert tools.wait_for("caps.bounds && !captionsCanvas.hidden")
    x, y = tools.js("""(() => {
        const r = captionsCanvas.getBoundingClientRect();
        return [r.left + (caps.bounds.x+caps.bounds.w/2)*r.width/ed.info.width,
                r.top + (caps.bounds.y+caps.bounds.h/2)*r.height/ed.info.height];
    })()""")
    tools.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1, clickCount=1)
    tools.call("Input.dispatchMouseEvent", type="mouseMoved", x=x+35, y=y-80, button="left", buttons=1)
    tools.call("Input.dispatchMouseEvent", type="mouseReleased", x=x+35, y=y-80, button="left", clickCount=1)
    assert tools.js("ed.captions.style.y < 0.9 && ed.captions.style.x > 0.5")
    tools.js("""$('cue-find').value='hello'; $('cue-find').oninput(); $('cue-replace').value='Hi';
        $('replace-all').click()""")
    assert tools.js("captionTrack(1).cues.map(c=>c.text)") == ["Hi there", "Hi again"]
    tools.js("seek(2); $('cue-split').click()")
    assert tools.js("captionTrack(1).cues.length") == 3
    tools.js("selectCue(1,0); $('cue-merge').click()")
    assert tools.js("captionTrack(1).cues.length") == 2
    tools.js("document.querySelector('.cue-replay').click()", gesture=True)
    assert tools.wait_for("isPlaying()")
    assert tools.wait_for("!isPlaying() && position()>3 && position()<3.6")
    tools.js("$('help').click()")
    assert tools.js("guide.open")
    tools.js("guide.close(); compareOriginal(true)")
    assert tools.js("!player.muted")
    tools.js("compareOriginal(false); preferenceWrite")
    assert tools.js("flushSave()")
    project = json.loads((tmp_path / "edits" / (tools.js("ed.key") + ".json")).read_text())
    assert project["markers"] == [1] and any(t.get("title") == "Voice" for t in project["tracks"])
    monkeypatch.setattr(clip_browser, "move_to_trash", os.remove)
    tools.js(f"window.confirm=()=>true; deleteClip({json.dumps(name)})")
    assert not (folder / name).exists()
    tools.js("$('undo-toast').querySelector('button').click()")
    assert tools.wait_for(f"state.clips.some(c=>c.name==={json.dumps(name)})")
    assert (folder / name).exists() and (folder / "Replay-x-extra.mkv").exists()
    click(tools, name)
    assert tools.wait_for("ed.markers?.length === 1 && ed.captions?.style.x > 0.5")
    reload(tools)
    assert tools.wait_for("prefs.grid && prefs.snap === false && prefs.captionStyle.x > 0.5")


def test_export_continues_on_another_clip(clips, page, tmp_path, monkeypatch):
    folder = clips(2)
    _clip(folder, "c1.mp4", seconds=4, size="640x360")
    monkeypatch.setattr(clip_browser, "PASSLOG_PATH", str(tmp_path / "pass"))
    monkeypatch.setattr(clip_browser, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(clip_browser, "load_run_config", lambda: {})
    tools = page(folder)
    assert tools.wait_for("ed.name === 'c1.mp4'")
    tools.js('''$("export-preset").value = "shorts";
        $("export-preset").onchange();
        $("custom-bitrate").value = "8000";
        $("custom-export").onchange();''')
    assert tools.js("customSettings().portrait && customSettings().video_kbps === 8000")
    tools.js('''$("export-preset").value = "shorts"; $("export-preset").onchange();
        $("export-start").click()''')
    assert tools.wait_for("!$('export-progress').hidden"), tools.js("$('status').textContent")
    click(tools, "c2.mp4")
    assert tools.wait_for("ed.name === 'c2.mp4'")
    assert tools.wait_for("!$('export-done').hidden"), tools.js("$('status').textContent")
    assert tools.js("ed.name") == "c2.mp4"
    exported = tools.js("lastExportPath")
    assert exported and os.path.isfile(exported)
    info = clip_browser.Editor().info(exported)
    assert info["width"] == 202 and info["height"] == 360
    assert tools.js("!ed.crop && !$('export-start').disabled")


KEY_CODES = {"z": 90, "Enter": 13, "k": 75, "m": 77, "u": 85, "Escape": 27}


def press(tools, key, modifiers=0, **extra):
    """A real key press. modifiers: 2 is Ctrl, 8 Shift."""
    code = KEY_CODES[key]
    text = {} if modifiers & 2 or len(key) > 1 else {"text": key}
    for kind in ("keyDown" if text else "rawKeyDown", "keyUp"):
        tools.call("Input.dispatchKeyEvent", type=kind, key=key, code="Key" + key.upper() if len(key) == 1 else key,
                   windowsVirtualKeyCode=code, modifiers=modifiers, **(text if kind == "keyDown" else {}), **extra)


def open_clip(clips, page, number=1):
    folder = clips(number)
    tools = page(folder)
    name = sorted(os.listdir(folder))[0]
    tools.js(f"select({json.dumps(name)})")
    assert tools.wait_for(f"ed.info && ed.name === {json.dumps(name)}")
    return folder, name, tools


def open_captioned(tmp_path, page):
    name = post_clip_save(tmp_path)  # with sound
    tools = page(tmp_path)
    tools.js(f"select({json.dumps(name)})")
    assert tools.wait_for("ed.info && ed.info.split && caps.info !== undefined")
    add_captions(tools)
    return name, tools


def add_captions(tools):
    tools.js("""applyCaptions({tracks:[{track:ed.info.tracks[0].index,
        cues:[{start:0.2,end:1.6,text:'Hello there friend'}]}]}); openCaptionsSidebar();""")
    assert tools.wait_for("!!transcript.querySelector('textarea')")


def drag_mouse(tools, find, by, modifiers=0, release=True):
    x, y = tools.js(f"(() => {{ const r = {find}.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }})()")
    mouse = dict(y=y, button="left", modifiers=modifiers)
    tools.call("Input.dispatchMouseEvent", type="mousePressed", x=x, buttons=1, clickCount=1, **mouse)
    if by:
        for step in (by / 2, by):
            tools.call("Input.dispatchMouseEvent", type="mouseMoved", x=x + step, buttons=1, **mouse)
    if release:
        tools.call("Input.dispatchMouseEvent", type="mouseReleased", x=x + by, clickCount=1, **mouse)


def captioned_at_a_size(tmp_path, page, expanded=True):
    name, tools = open_captioned(tmp_path, page)
    tools.call("Emulation.setDeviceMetricsOverride", width=1400, height=900, deviceScaleFactor=1, mobile=False)
    tools.js(f"caps.expanded = {json.dumps(expanded)}; remember({{snap: false}}); renderTimeline()")
    # Laid out and drawn at that size, or a click lands where things were.
    assert tools.wait_for("innerWidth === 1400")
    tools.js("window.settled = false; setTimeout(() => requestAnimationFrame(() => requestAnimationFrame(() => settled = true)), 200)")
    assert tools.wait_for("window.settled")
    return name, tools


def test_dragging_a_time_in_the_transcript_slides_it(tmp_path, page):
    _name, tools = captioned_at_a_size(tmp_path, page)
    cue = "[ed.captions.tracks[0].cues[0].start, ed.captions.tracks[0].cues[0].end]"
    before = tools.js("ed.history.length")
    drag_mouse(tools, "transcript.querySelector('.cue-start')", 30)
    assert tools.wait_for(f"{cue}[0] === 0.8"), tools.js(cue)
    assert tools.js("transcript.querySelector('.cue-start').value") == "0:00.80"
    assert tools.js("ed.history.length") == before + 1  # one undo
    drag_mouse(tools, "transcript.querySelector('.cue-end')", -20, modifiers=8)  # Shift: finer
    assert tools.wait_for(f"{cue}[1] === 1.5"), tools.js(cue)
    drag_mouse(tools, "transcript.querySelector('.cue-start')", 200)  # stops before its end
    assert tools.wait_for(f"{cue}[0] === 1.4"), tools.js(cue)
    tools.js("undo(); undo(); undo()")
    assert tools.js(cue) == [0.2, 1.6]
    # Just clicked, it's typed in.
    drag_mouse(tools, "transcript.querySelector('.cue-end')", 0)
    assert tools.wait_for("document.activeElement.matches('.cue-end')")
    tools.call("Input.insertText", text="0:02.50")
    press(tools, "Enter")
    assert tools.wait_for(f"{cue}[1] === 2.5"), tools.js(cue)


@pytest.mark.parametrize("expanded", [True, False])
def test_a_captions_ends_are_dragged_on_the_timeline(tmp_path, page, expanded):
    _name, tools = captioned_at_a_size(tmp_path, page, expanded)
    cue = "[ed.captions.tracks[0].cues[0].start, ed.captions.tracks[0].cues[0].end]"
    pixel = tools.js("secondsPerPixel()")
    drag_mouse(tools, "timeline.querySelector('.cue-edge.end')", 40, release=False)
    assert tools.wait_for("!!timeline.querySelector('.cue-time-tip')")
    tip = tools.js("timeline.querySelector('.cue-time-tip').textContent")
    assert tip == tools.js("transcript.querySelector('.cue-end').value") != "0:01.60"  # both follow the drag
    drag_mouse(tools, "timeline.querySelector('.cue-edge.end')", 0)  # let go
    assert tools.wait_for("!timeline.querySelector('.cue-time-tip')")
    assert tools.js(cue) == [0.2, pytest.approx(1.6 + 40 * pixel, abs=0.01)]
    drag_mouse(tools, "timeline.querySelector('.cue-edge.start')", 20)
    assert tools.wait_for(f"{cue}[0] > 0.2")
    assert tools.js(cue)[0] == pytest.approx(0.2 + 20 * pixel, abs=0.01)
    length = tools.js(f"{cue}[1] - {cue}[0]")
    drag_mouse(tools, "timeline.querySelector('.caption-cue, .cue-mark')", 30)  # its middle still moves all of it
    assert tools.js(f"{cue}[1] - {cue}[0]") == pytest.approx(length, abs=0.002)


def test_switching_clips_keeps_the_layout_still(tmp_path, page):
    first = post_clip_save(tmp_path)
    second = "Replay-y.mp4"
    shutil.copy(tmp_path / first, tmp_path / second)
    tools = page(tmp_path)
    tools.call("Emulation.setDeviceMetricsOverride", width=1400, height=900, deviceScaleFactor=1, mobile=False)
    assert tools.wait_for("innerWidth === 1400 && state.clips.length === 2")
    # The picture is shown without the tracks if they take over 0.6 s, as they can on a busy
    # machine. Not what's tested here: it waits for them however long they take.
    tools.js("""{
        const patient = document.createElement("style");
        patient.textContent = "#stage.opening { animation-delay: 60s; }";
        document.head.append(patient);
        const real = api; // the project takes a while, as on a slow drive
        api = async (path, body) => {
            if (path.startsWith("api/project?")) await new Promise((done) => setTimeout(done, 300));
            return real(path, body);
        };
        window.seen = [];
        const look = () => {
            const box = (id) => { const r = $(id).getBoundingClientRect(); return [r.left, r.top, r.width, r.height].map(Math.round); };
            const at = JSON.stringify({ stage: box("stage"), editor: box("editor"), toolbar: box("toolbar") });
            if (getComputedStyle($("stage")).visibility === "visible" && !$("stage").hidden && seen.at(-1) !== at) seen.push(at);
            requestAnimationFrame(look);
        };
        look();
    }""")
    settle = "new Promise((done) => setTimeout(() => requestAnimationFrame(() => { window.still = true; done(); }), 300)); 0"

    def open_clip(name):
        tools.js(f"window.still = false; void select({json.dumps(name)})")
        assert tools.wait_for(f"ed.info && ed.name === {json.dumps(name)}")
        tools.js(settle)
        assert tools.wait_for("window.still")

    open_clip(second)
    opened = tools.js("seen")
    assert len(opened) == 1, opened  # shown once, at its size beside the tracks
    tools.js(f"window.still = false; void select({json.dumps(first)})")
    assert tools.js("[$('editor').hidden, $('editor').inert]") == [False, True]  # there, but not to be used
    open_clip(first)
    tools.js("seen.length = 0")
    open_clip(second)
    open_clip(first)
    assert len(tools.js("seen")) <= 3, tools.js("seen")  # each clip's own layout, nothing in between
    widths = {json.loads(at)["stage"][2] for at in opened + tools.js("seen")}
    assert len(widths) == 1, tools.js("seen")  # the picture never fills the tracks' room
    assert tools.js("$('editor').inert") is False


def test_the_caption_preset_shows_the_style_in_use(tmp_path, page):
    name, tools = open_captioned(tmp_path, page)
    shown = "(s => s && s.selectedOptions[0]?.text)(document.querySelector('.caption-preset'))"
    pick = "{{ const s = document.querySelector('{}'); s.value = '{}'; s.dispatchEvent(new Event('change')); }}"
    assert tools.wait_for(f"{shown} === 'Classic'"), tools.js(shown)  # a new clip's
    tools.js(pick.format(".caption-preset", "Gaming"))
    assert tools.js(shown) == "Gaming" and tools.js("ed.captions.style.font") == "bangers"
    tools.js(pick.format(".captions-font", "nunito"))
    assert tools.js(shown) == "Custom"
    tools.js("undo()")
    assert tools.js(shown) == "Gaming"
    assert tools.wait_for("!ed.dirty")
    reload(tools)
    tools.js(f"select({json.dumps(name)})")
    assert tools.wait_for("ed.info && ed.captions && caps.info")
    tools.js("openCaptionsSidebar()")
    assert tools.wait_for(f"{shown} === 'Gaming'"), tools.js(shown)


def test_regenerating_removes_the_captions_of_a_track_not_picked(tmp_path, page):
    _name, tools = open_captioned(tmp_path, page)
    texts = "ed.captions.tracks.map(t => [t.track, t.cues.map(c => c.text)])"
    make = "applyCaptions({{tracks: {}.map(track => ({{track, cues: [{{start: 0.2, end: 1, text: '{}'}}]}}))}})"
    tools.js(make.format("[0, 1]", "First"))
    assert sorted(tools.js(texts)) == [[0, ["First"]], [1, ["First"]]]
    tools.js("captionTrack(0).color = '#123456'")
    tools.js("ed.captionCue = { track: 1, cue: 0 }")  # selected, on the one that goes
    tools.js(make.format("[0]", "Again"))
    assert tools.js(texts) == [[0, ["Again"]]]
    assert tools.js("captionTrack(0).color") == "#123456"
    assert tools.wait_for("transcript.querySelectorAll('textarea').length === 1")
    tools.js("undo()")
    assert sorted(tools.js(texts)) == [[0, ["First"]], [1, ["First"]]]


def test_ctrl_z_undoes_a_caption_split(tmp_path, page):
    _name, tools = open_captioned(tmp_path, page)
    texts = "ed.captions.tracks[0].cues.map(c => c.text)"
    tools.js("{ const box = transcript.querySelector('textarea'); box.focus(); box.setSelectionRange(18, 18); }")
    tools.call("Input.insertText", text=" now")  # typed first: a step of its own
    tools.js("document.activeElement.setSelectionRange(5, 5)")
    press(tools, "Enter", 2)
    assert tools.js(texts) == ["Hello", "there friend now"]
    assert tools.js("document.activeElement.tagName") == "TEXTAREA"  # in the new one, ready to type
    press(tools, "z", 2)
    assert tools.js(texts) == ["Hello there friend now"]
    press(tools, "z", 2)
    assert tools.js(texts) == ["Hello there friend"]
    press(tools, "z", 10)
    press(tools, "z", 10)
    assert tools.js(texts) == ["Hello", "there friend now"]


def test_ctrl_z_while_typing_a_caption_undoes_the_typing(tmp_path, page):
    _name, tools = open_captioned(tmp_path, page)
    tools.js("{ const box = transcript.querySelector('textarea'); box.focus(); box.setSelectionRange(18, 18); }")
    tools.call("Input.insertText", text=" now")
    press(tools, "z", 2)
    assert tools.js("[document.activeElement.value, ed.captions.tracks.length]") == ["Hello there friend", 1]
    press(tools, "z", 10)
    assert tools.js("document.activeElement.value") == "Hello there friend now"


def test_typing_in_a_caption_is_saved_as_its_typed(tmp_path, page):
    name, tools = open_captioned(tmp_path, page)
    assert tools.wait_for("!ed.dirty")
    tools.js("{ const box = transcript.querySelector('textarea'); box.focus(); box.setSelectionRange(18, 18); }")
    tools.call("Input.insertText", text=" now")  # and the box is never left
    assert tools.wait_for("!ed.dirty")
    assert tools.js(f"api('api/project?name=' + encodeURIComponent({json.dumps(name)}))"
                    ".then(d => d.project.captions.tracks[0].cues[0].text)") == "Hello there friend now"


def test_an_edit_of_a_replaced_file_can_be_kept_or_dropped(clips, page):
    folder, first, tools = open_clip(clips, page, 2)
    second = sorted(os.listdir(folder))[1]

    def replaced_while_edited(name, db):
        stat = os.stat(folder / name)
        os.utime(folder / name, (stat.st_atime, stat.st_mtime + 50))
        tools.js(f"change(() => {{ ed.master_db = {db}; }})")
        assert tools.wait_for("!$('retry-save').hidden")

    replaced_while_edited(first, -6)
    tools.js(f"void select({json.dumps(second)})")
    assert tools.wait_for("$('save-problem').open")
    tools.js("document.querySelector('#save-problem [value=apply]').click()")
    assert tools.wait_for(f"ed.info && ed.name === {json.dumps(second)}")
    saved = f"api('api/project?name=' + encodeURIComponent({json.dumps(first)})).then(d => d.project.master_db)"
    assert tools.js(saved) == -6

    replaced_while_edited(second, -9)
    tools.js(f"void select({json.dumps(first)})")
    assert tools.wait_for("$('save-problem').open")
    tools.js("document.querySelector('#save-problem [value=keep]').click()")
    assert tools.wait_for("saveProblem === null")
    assert tools.js("[ed.name, ed.dirty]") == [second, True]
    tools.js(f"void select({json.dumps(first)})")
    assert tools.wait_for("$('save-problem').open")
    tools.js("document.querySelector('#save-problem [value=discard]').click()")
    assert tools.wait_for(f"ed.info && ed.name === {json.dumps(first)}")
    assert tools.js("[ed.dirty, ed.master_db]") == [False, -6]


def test_auto_mix_keeps_edits_made_while_it_measures(clips, page):
    folder = clips(0)
    name = post_clip_save(folder)
    tools = page(folder)
    assert tools.wait_for("ed.info && ed.tracks.length > 0")
    tools.js("""{ const real = api; let answer; window.answerMix = (r) => answer(r);
        api = (path, body) => path !== 'api/automix' ? real(path, body)
          : new Promise((resolve, reject) => { answer = (r) => r instanceof Error ? reject(r) : resolve(r); }); }
        ed.canLevel = true; autoMix(); change(() => { ed.fade_in = 0.5; });""")
    assert tools.wait_for("!ed.dirty")
    tools.js("answerMix({ master_db: -3, lufs: -11 })")
    assert tools.wait_for("ed.master_db === -3 && !ed.dirty")
    saved = tools.js(f"api('api/project?name=' + encodeURIComponent({json.dumps(name)}))"
                     ".then(d => [d.project.master_db, d.project.fade_in])")
    assert saved == [-3, 0.5]
    tools.js("undo()")
    assert tools.js("[ed.master_db, ed.fade_in]") == [0, 0.5]
    tools.js("autoMix(); change(() => { ed.tracks[0].volume_db = -12; }); answerMix({master_db:-3,lufs:-11})")
    assert tools.wait_for("!ed.autoMixing")
    assert tools.js("[ed.tracks[0].volume_db, ed.master_db]") == [-12, 0]
    tools.js("autoMix(); answerMix(new Error('too quiet'))")
    assert tools.wait_for("!ed.autoMixing")
    assert tools.js("ed.tracks.some(t => t.level)") is False  # nothing changed


def test_shortcut_keys_can_be_changed(clips, page):
    _folder, _name, tools = open_clip(clips, page)
    tools.js("prefs.keys = {undo: ['K'], redo: ['Z']}")
    assert tools.js("['undo', 'redo'].map(id => shortcutKeys(SHORTCUTS.find(a => a.id === id)))") == [[], []]
    tools.js("prefs.keys = {}")
    for action in ("undo", "redo"):
        tools.js(f"$('help').click(); document.querySelector('[data-shortcut={action}]').click()")
        press(tools, "k")
        assert tools.js("listeningFor?.id") == action
        press(tools, "Escape")
        tools.js("guide.close()")
    row = "document.querySelector('[data-shortcut=marker]')"
    tools.js(f"$('help').click(); {row}.click()")
    press(tools, "k")
    assert tools.js(f"{row}.textContent") == "K"
    tools.js("guide.close(); document.activeElement.blur()")
    press(tools, "m")
    assert tools.js("ed.markers.length") == 0
    press(tools, "k")
    assert tools.js("ed.markers.length") == 1
    assert "(K)" in tools.js("$('add-marker').title")
    # Taking another action's key leaves that one without, and says so. Esc cancels.
    tools.js(f"$('help').click(); {row}.click()")
    press(tools, "z", 2)
    assert "Undo" in tools.js("$('guide-note').textContent")
    assert tools.js("document.querySelector('[data-shortcut=undo]').textContent") == "None"
    tools.js(f"{row}.click()")
    press(tools, "Escape")
    assert tools.js(f"[guide.open, {row}.textContent]") == [True, "Ctrl + Z"]
    tools.js("preferenceWrite")
    assert tools.wait_for("!ed.dirty")
    reload(tools)
    assert tools.js("prefs.keys.marker") == ["Ctrl+Z"]
    tools.js("$('help').click(); $('guide-reset').click()")
    assert tools.js(f"[{row}.textContent, document.querySelector('[data-shortcut=undo]').textContent]") == ["M", "Ctrl + Z"]


def test_clicking_beside_the_shortcuts_closes_them(clips, page):
    _folder, _name, tools = open_clip(clips, page)

    def click(x, y):
        for kind, buttons in (("mousePressed", 1), ("mouseReleased", 0)):
            tools.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", buttons=buttons, clickCount=1)

    tools.call("Emulation.setDeviceMetricsOverride", width=1280, height=800, deviceScaleFactor=1, mobile=False)
    tools.js("$('help').click()")
    x, y = tools.js("(() => { const r = guide.getBoundingClientRect(); return [r.left + 5, r.top + 5]; })()")
    click(x, y)  # its own edge
    assert tools.js("guide.open")
    click(x - 40, y)
    assert not tools.js("guide.open")


def test_ctrl_z_works_from_a_slider(clips, page):
    _folder, _name, tools = open_clip(clips, page)
    tools.js("change(() => { ed.master_db = -6; }); masterSlider.focus()")
    press(tools, "z", 2)
    assert tools.js("ed.master_db") == 0


def test_moving_the_clip_takes_its_markers_along(clips, page):
    _folder, _name, tools = open_clip(clips, page)
    tools.js("toggleMarker(0.5); { const base = moveClipState(); change(() => moveClip(base, 5)); }")
    assert tools.js("ed.markers") == [5.5]
