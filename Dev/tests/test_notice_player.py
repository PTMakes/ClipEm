"""The clip-saved window's preview (tray-widget/notice_player.py) and how
clip_notice.py uses it."""

import io
import os
import shutil
import subprocess
import sys
import time
import types

import pytest
from conftest import SCRIPTS_DIR, TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
sys.path.insert(0, SCRIPTS_DIR)
import clip_claim  # noqa: E402
import clip_notice  # noqa: E402
import notice_player  # noqa: E402

FFMPEG = shutil.which("ffmpeg")


def test_can_play_needs_rawvideo_out(monkeypatch):
    monkeypatch.setattr(notice_player, "_features", {})
    listings = {"-muxers": " E rawvideo        raw video\n E mp4 MP4\n", "-encoders": " V....D rawvideo  raw\n"}
    run = lambda cmd, **_k: types.SimpleNamespace(stdout=listings[cmd[-1]])  # noqa: E731
    assert notice_player.can_play("/ff", run=run)
    monkeypatch.setattr(notice_player, "_features", {})
    listings["-muxers"] = " E mp4 MP4\n E rawvideo_not  x\n"
    assert not notice_player.can_play("/ff2", run=run)
    assert not notice_player.can_play(None)


@pytest.mark.parametrize("size, expected", [
    ((1920, 1080), (370, 208)), ((1080, 1920), (116, 208)), ((None, None), (370, 208)), ((2560, 1080), (372, 156))])
def test_preview_size_fits_the_box(size, expected):
    assert notice_player.preview_size(*size, 372, 209) == expected


def test_the_commands():
    video = notice_player.video_command("ff", "/c.mkv", 1.5, 320, 180)
    assert video[video.index("-ss") + 1] == "1.500" and video[-5:] == ["-f", "rawvideo", "-pix_fmt", "rgb24",
                                                                       "pipe:1"]
    assert "scale=320:180" in video[video.index("-vf") + 1]
    audio = notice_player.audio_command("ff", "/c.mkv", 2)
    assert audio[-3:] == ["-f", "s16le", "pipe:1"] and "-vn" in audio


def _built_filters():
    """The filters Dev/build/build-ffmpeg.sh builds ClipEm's ffmpeg with."""
    import re

    with open(os.path.join(os.path.dirname(TRAY_WIDGET_DIR), "..", "..", "..", "Dev", "build", "build-ffmpeg.sh"),
              encoding="utf-8") as f:
        text = f.read()
    return {name for line in re.findall(r"--enable-filter=([\w,]+)", text) for name in line.split(",")}


def _filters_in(command):
    names = set()
    for flag in ("-vf", "-af", "-filter_complex"):
        if flag in command:
            for part in command[command.index(flag) + 1].replace(";", ",").split(","):
                names.add(part.split("=")[0].strip())
    return names


def test_the_preview_uses_only_filters_clipems_ffmpeg_has():
    # The installed ffmpeg has no fps filter: a preview asking for it got no frames at all.
    built = _built_filters()
    assert {"scale", "format"} <= built
    for command in (notice_player.video_command("ff", "/c.mkv", 0, 320, 180),
                    notice_player.audio_command("ff", "/c.mkv", 0),
                    notice_player.still_command("ff", "/c.mkv", 1, 320, 180)):
        assert _filters_in(command) <= built, command
    video = notice_player.video_command("ff", "/c.mkv", 0, 320, 180)
    assert video[video.index("-r") + 1] == str(notice_player.FPS)


def test_linux_sound_goes_to_pipewire_else_pulse_else_alsa():
    have = {"pw-cat", "paplay", "aplay"}
    which = lambda name: f"/usr/bin/{name}" if name in have else None  # noqa: E731
    assert notice_player.linux_audio_sink(which)[0] == "/usr/bin/pw-cat"
    have.discard("pw-cat")
    assert notice_player.linux_audio_sink(which)[0] == "/usr/bin/paplay"
    have.discard("paplay")
    assert notice_player.linux_audio_sink(which)[0] == "/usr/bin/aplay"
    have.clear()
    assert notice_player.linux_audio_sink(which) is None


class _FakeFrames:
    made = []

    def __init__(self, ffmpeg, path, start, width, height, popen=None):
        self.args = (path, start, width, height)
        self.left = 3
        self.stopped = False
        _FakeFrames.made.append(self)

    def get(self):
        if self.left == 0:
            return None
        self.left -= 1
        return bytes(self.args[2] * self.args[3] * 3)

    def stop(self):
        self.stopped = True


class _FakeSound:
    made = []

    def __init__(self, ffmpeg, path, start, popen=None, volume=1.0):
        self.start, self.stopped, self.volume = start, False, volume
        _FakeSound.made.append(self)

    def stop(self):
        self.stopped = True


@pytest.fixture
def preview(monkeypatch):
    tk = pytest.importorskip("tkinter")
    pytest.importorskip("PIL")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    import dark_theme

    monkeypatch.setattr(notice_player, "can_play", lambda ffmpeg: True)
    _FakeFrames.made, _FakeSound.made = [], []
    used = []
    player = notice_player.Preview(root, lambda v: v, dark_theme, 160, "ff", on_use=lambda: used.append(1),
                                   frames=_FakeFrames, sound=_FakeSound)
    player.used = used
    player.root = root
    yield player
    player.close()
    root.destroy()


def _run(root, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.005)


def _icon(button):
    """Which of the two a play button shows."""
    return next(tag for tag in ("play", "pause") if button.find_withtag(tag))


def test_it_waits_on_the_first_frame_with_a_play_button(preview):
    preview.load("/c.mkv", {"width": 1920, "height": 1080, "duration": 4.0})
    _run(preview.root, 0.2)
    assert not preview.playing and preview.frames is None  # one frame shown, the file let go of
    assert preview.picture.cget("text") == "▶" and _icon(preview.play_button) == "play"
    assert not preview.used  # just showing it isn't using it


def test_clicking_the_picture_plays_it_muted_and_it_loops(preview):
    preview.load("/c.mkv", {"width": 1920, "height": 1080, "duration": 4.0})
    _run(preview.root, 0.1)
    preview.toggle_play(by_user=True)  # what a click on the picture does
    assert preview.playing and preview.muted and preview.picture.cget("text") == ""
    assert preview.used
    _FakeFrames.made = _FakeFrames.made[-1:]
    _run(preview.root, 0.4)
    assert len(_FakeFrames.made) >= 2 and _FakeFrames.made[1].args[1] == 0.0  # round again from the start
    assert _FakeFrames.made[0].stopped
    assert not _FakeSound.made  # muted


def test_sound_starts_where_the_picture_is_and_stops_with_mute(preview):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    preview.toggle_play(by_user=True)
    preview.position = 2.0
    preview.started_at = time.monotonic()
    preview.toggle_sound()
    assert not preview.muted and _FakeSound.made and _FakeSound.made[-1].start == pytest.approx(2.0, abs=0.1)
    preview.toggle_sound()
    assert _FakeSound.made[-1].stopped and preview.audio is None
    assert preview.used  # using it keeps the window open


def test_pause_keeps_the_place_and_lets_go_of_the_file(preview):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    preview.started_at = time.monotonic() - 3
    preview.pause()
    assert not preview.playing and preview.position == pytest.approx(3.0, abs=0.1)
    assert _FakeFrames.made[-1].stopped and preview.frames is None
    preview.toggle_play(by_user=True)
    assert preview.playing and _FakeFrames.made[-1].args[1] == pytest.approx(3.0, abs=0.1)


def test_a_renamed_clip_plays_on_from_its_new_name(preview):
    preview.load("/old.mkv", {"width": 16, "height": 9, "duration": 10.0})
    preview.renamed("/new.mkv")
    assert _FakeFrames.made[-1].args[0] == "/new.mkv"


def test_a_clip_that_gives_no_frames_isnt_played_again_and_again(preview, monkeypatch):
    class NoFrames(_FakeFrames):
        def get(self):
            return None

    preview.make_frames = NoFrames
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    _run(preview.root, 0.2)
    assert len(_FakeFrames.made) == 1 and not preview.playing


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")
def test_real_frames_come_out_the_size_asked(tmp_path):
    if not notice_player.can_play(FFMPEG):
        pytest.skip("this ffmpeg has no rawvideo")
    clip = tmp_path / "c.mkv"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=30:d=1", "-c:v", "libx264",
                    str(clip)], check=True)
    frames = notice_player.Frames(FFMPEG, str(clip), 0.0, 64, 36)
    got = []
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        frame = frames.get()
        if frame is None:
            break
        if frame:
            got.append(frame)
        else:
            time.sleep(0.01)
    frames.stop()
    assert 25 <= len(got) <= 31 and all(len(f) == 64 * 36 * 3 for f in got)


# ---------------------------------------------------------------------------
# In the clip-saved window
# ---------------------------------------------------------------------------


@pytest.fixture
def window(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    clip = tmp_path / "Replay-2026-12-13-01-02-03-Deadlock.mkv"
    clip.write_bytes(b"x")
    statuses = [{"clip": str(clip), "stage": clip_claim.NAMED}]
    found = []
    monkeypatch.setattr(notice_player, "find_ffmpeg", lambda: found.append("ffmpeg") or "ffmpeg")
    monkeypatch.setattr(notice_player, "probe", lambda ffmpeg, path: {"width": 16, "height": 9, "duration": 5})
    monkeypatch.setattr(clip_notice, "small_copy_seconds", lambda: None)
    state = clip_notice.ClipState(str(clip), status=lambda _path: statuses[0])
    state.poll()
    notice = clip_notice.NoticeWindow(root, lambda v: v, state, [], 10, out=io.StringIO())
    loaded = []
    notice.preview.load = lambda path, info: loaded.append(path)
    notice.statuses, notice.found, notice.loaded = statuses, found, loaded
    yield notice
    try:
        root.destroy()
    except tk.TclError:
        pass


def _settle(notice, seconds=0.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        notice.root.update()
        notice._show_preview()
        time.sleep(0.01)


def test_on_windows_nothing_reads_the_clip_until_its_finished(window, monkeypatch):
    monkeypatch.setattr(clip_notice.sys, "platform", "win32")
    monkeypatch.setattr(window, "place", lambda: None)  # no Windows work area here
    window._load_preview()
    _settle(window)
    assert window.found == [] and window.loaded == []
    window.statuses[0] = dict(window.statuses[0], stage=clip_claim.DONE)
    window.clip.poll()
    window._load_preview()
    _settle(window)
    assert window.loaded == [window.clip.path]


def test_elsewhere_it_plays_as_soon_as_obs_has_saved_it(window, monkeypatch):
    monkeypatch.setattr(clip_notice.sys, "platform", "linux")
    window._load_preview()
    _settle(window)
    assert window.loaded == [window.clip.path] and window._preview_state == "shown"


def test_only_a_click_on_the_preview_keeps_the_window_open(window):
    window.statuses[0] = dict(window.statuses[0], stage=clip_claim.DONE)
    window.clip.poll()
    window._preview_state = "shown"
    window.preview.playing, window.preview.poster = True, False  # playing by itself (autoplay)
    window.preview.muted = False  # even with its sound
    assert not window.paused()
    window._used_preview()  # clicked
    assert window.paused()
    window.preview.playing = False  # paused again: it still stays, till it's closed
    assert window.paused()


def test_renaming_lets_go_of_the_clip_then_plays_on(window, monkeypatch):
    calls = []
    preview = window.preview
    window._preview_state = "shown"
    preview.playing = True
    monkeypatch.setattr(preview, "now", lambda: 2.5)
    monkeypatch.setattr(preview, "pause", lambda: calls.append("pause") or setattr(preview, "playing", False))
    monkeypatch.setattr(preview, "play", lambda at: calls.append(("play", at)))
    monkeypatch.setattr(preview, "renamed", lambda path: calls.append(("renamed", os.path.basename(path))))
    was = window._let_go_of_clip()
    assert calls == ["pause"] and was == (True, 2.5)
    window.clip.renamed("Best.mkv")
    window._carry_on(was)
    assert calls[1:] == [("renamed", "Best.mkv"), ("play", 2.5)]


def test_a_clip_ffmpeg_cant_read_gets_no_preview(window, monkeypatch):
    monkeypatch.setattr(notice_player, "probe", lambda ffmpeg, path: {})
    monkeypatch.setattr(clip_notice.sys, "platform", "linux")
    window._load_preview()
    _settle(window)
    assert window.loaded == [] and window._preview_state == "none" and not window.preview.frame.winfo_manager()


def test_a_click_on_the_scrub_bar_jumps_to_that_spot(preview):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    preview.pack(fill="x")
    preview.root.deiconify()
    preview.root.geometry("400x200")
    _run(preview.root, 0.1)
    width = preview.scrub.winfo_width()
    x = int(width * 0.75)
    half = preview.scrub.THUMB_W / 2  # the thumb's middle runs from half in to half from the end
    expected = (x - half) / (width - 2 * half) * 10.0
    assert 6.0 < expected < 9.0
    preview.scrub.event_generate("<ButtonPress-1>", x=x, y=5)
    preview.scrub.event_generate("<ButtonRelease-1>", x=x, y=5)
    assert preview.scrub_var.get() == pytest.approx(expected, abs=0.02)
    assert _FakeFrames.made[-1].args[1] == pytest.approx(expected, abs=0.02)  # the frame there
    # Was paused, stays paused: playing only until that frame is shown, which may be done already.
    assert preview.poster or not preview.playing


def test_seeking_while_playing_carries_on_playing(preview):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    preview.toggle_play(by_user=True)
    preview.pack(fill="x")
    preview.root.deiconify()
    preview.root.geometry("400x200")
    _run(preview.root, 0.1)
    x = int(preview.scrub.winfo_width() * 0.5)
    preview.scrub.event_generate("<ButtonPress-1>", x=x, y=5)
    preview.scrub.event_generate("<ButtonRelease-1>", x=x, y=5)
    assert preview.playing and not preview.poster


def _shown(preview, duration=10.0):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": duration})
    preview.pack(fill="x")
    preview.root.deiconify()
    preview.root.geometry("400x200")
    _run(preview.root, 0.1)


def test_play_and_pause_are_the_same_size(preview):
    _shown(preview)
    button = preview.play_button
    size, play = (button.winfo_width(), button.winfo_height()), button.coords("play")
    preview.toggle_play(by_user=True)
    preview.root.update()
    bars = [button.coords(item) for item in button.find_withtag("pause")]
    assert (button.winfo_width(), button.winfo_height()) == size and len(bars) == 2
    assert (min(play[::2]), min(play[1::2]), max(play[::2]), max(play[1::2])) == pytest.approx(
        (bars[0][0], bars[0][1], bars[1][2], bars[1][3]))
    button.event_generate("<Button-1>", x=5, y=5)
    assert not preview.playing and _icon(button) == "play"


@pytest.mark.parametrize("playing", [False, True])
def test_dragging_the_scrub_bar_shows_the_frames_it_passes(preview, playing):
    _shown(preview)
    if playing:
        preview.toggle_play(by_user=True)
        _run(preview.root, 0.03)
    scrub, shown = preview.scrub, []
    preview.show_frame = lambda data: shown.append(preview.position)
    width = scrub.winfo_width()
    scrub.event_generate("<ButtonPress-1>", x=int(width * 0.2), y=5)
    for part in (0.4, 0.6, 0.8):
        scrub.event_generate("<B1-Motion>", x=int(width * part), y=5)
        _run(preview.root, 0.05)
        thumb = preview.scrub_var.get()
        assert thumb == pytest.approx(part * 10, abs=0.8)  # it stays under the mouse
        assert shown[-1] == pytest.approx(thumb, abs=0.05)
        assert preview.picture.cget("text") == ""  # nothing over the frame
    scrub.event_generate("<ButtonRelease-1>", x=int(width * 0.8), y=5)
    assert (preview.playing and not preview.poster) is playing
    assert _FakeFrames.made[-1].args[1] == pytest.approx(preview.scrub_var.get(), abs=0.05)


def test_a_drag_decodes_one_frame_at_a_time_then_the_latest(preview, monkeypatch):
    _shown(preview)
    monkeypatch.setattr(_FakeFrames, "get", lambda self: False)  # still decoding
    preview._drag(True)
    made = len(_FakeFrames.made)
    for at in (2.0, 3.0, 4.0, 10.0):
        preview.scrub_var.set(at)
        preview._dragged()
    _run(preview.root, 0.05)
    assert len(_FakeFrames.made) == made + 1 and not _FakeFrames.made[-1].stopped
    assert preview.time_label.cget("text") == "0:10"  # the thumb's place, not the frame's
    monkeypatch.setattr(_FakeFrames, "get", lambda self: bytes(self.args[2] * self.args[3] * 3))
    _run(preview.root, 0.1)
    assert [f.args[1] for f in _FakeFrames.made[made:]] == [2.0, pytest.approx(9.95)]  # and at the end, no more


def test_the_frames_a_drag_shows_are_silent(preview):
    _shown(preview)
    preview.toggle_play(by_user=True)
    preview.toggle_sound()
    preview._drag(True)
    made = len(_FakeSound.made)
    for at in (2.0, 5.0, 8.0):
        preview.scrub_var.set(at)
        preview._dragged()
        _run(preview.root, 0.03)
    assert len(_FakeSound.made) == made and _FakeSound.made[-1].stopped
    preview._drag(False)
    assert len(_FakeSound.made) == made + 1 and _FakeSound.made[-1].start == 8.0  # playing on: with sound


def test_a_quick_second_click_on_the_scrub_bar_counts_too(preview):
    # Bound for "back to the default", a double-click took the second press.
    assert not preview.scrub.bind("<Double-Button-1>")
    _shown(preview)
    width = preview.scrub.winfo_width()
    for part in (0.3, 0.301):
        preview.scrub.event_generate("<ButtonPress-1>", x=int(width * part), y=5)
        assert preview.dragging
        preview.scrub.event_generate("<ButtonRelease-1>", x=int(width * part), y=5)


def test_seeking_leaves_one_frame_timer_running(preview):
    _shown(preview)
    preview.toggle_play(by_user=True)
    for at in (1.0, 2.0, 3.0, 4.0):
        preview.play(at)
    assert len(preview.root.tk.call("after", "info")) <= 2  # the next frame's (and Tk's own idle work)


def test_the_speaker_is_crossed_out_while_muted_and_the_slider_sets_the_volume(preview):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    icon = preview.sound_button

    def drawn(kind):
        return len([item for item in icon.find_all() if icon.type(item) == kind])

    def lines():
        return drawn("line")

    def arcs():
        return drawn("arc")
    assert preview.muted and lines() == 1 and arcs() == 0  # the slash
    preview.toggle_play(by_user=True)
    preview.toggle_sound()
    assert not preview.muted and lines() == 0 and arcs() == 3
    preview._volume_moved("30")
    assert preview.volume == 0.3 and arcs() == 1
    _run(preview.root, 0.4)  # the sound restarts once the slider rests
    assert _FakeSound.made[-1].volume == 0.3 and not _FakeSound.made[-1].stopped
    preview._volume_moved("0")
    assert preview.muted and lines() == 1 and _FakeSound.made[-1].stopped
    preview.toggle_sound()  # back on from nothing: full volume
    assert not preview.muted and preview.volume == 1.0


def test_the_volume_slider_shows_over_the_speaker_while_hovered(preview, monkeypatch):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    preview.pack(fill="x")
    preview._show_volume()
    assert preview.volume_box.winfo_manager() == "place"
    monkeypatch.setattr(preview.frame, "winfo_containing", lambda x, y: None)  # the mouse went elsewhere
    preview._hide_volume_if_left()
    assert preview.volume_box.winfo_manager() == ""


def test_the_volume_goes_to_ffmpeg():
    assert notice_player.audio_command("ff", "/c.mkv", 1.0)[-8:-6] != ["-af", "volume=1.00"]
    assert "volume=0.40" in notice_player.audio_command("ff", "/c.mkv", 1.0, 0.4)


def test_the_bars_are_the_editors_slider_and_the_volume_one_stands_up(preview):
    import dark_theme

    assert isinstance(preview.scrub, dark_theme.RedSlider)
    assert isinstance(preview.volume_scale, dark_theme.RedSlider) and preview.volume_scale._vertical
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    preview.pack(fill="x")
    preview.root.deiconify()
    preview.root.geometry("400x200")
    preview._show_volume()
    _run(preview.root, 0.1)
    scale = preview.volume_scale
    top_y = scale.THUMB_W / 2
    scale.event_generate("<Button-1>", x=5, y=int(top_y))  # the top: all the way up
    assert preview.volume_var.get() == 100
    scale.event_generate("<Button-1>", x=5, y=scale.winfo_height() - 1)  # the bottom: nothing
    assert preview.volume_var.get() == 0 and preview.muted


def test_the_slash_is_red(preview):
    import dark_theme

    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    icon = preview.sound_button
    (slash,) = [item for item in icon.find_all() if icon.type(item) == "line"]
    assert icon.itemcget(slash, "fill") == dark_theme.ERROR


def test_settings_can_start_it_playing_and_with_sound(monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    import dark_theme

    monkeypatch.setattr(notice_player, "can_play", lambda ffmpeg: True)
    _FakeFrames.made, _FakeSound.made = [], []
    try:
        player = notice_player.Preview(root, lambda v: v, dark_theme, 160, "ff", frames=_FakeFrames,
                                       sound=_FakeSound, muted=False, autoplay=True)
        player.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
        assert player.playing and not player.poster and not player.muted
        assert _FakeSound.made  # with its sound
        player.close()
    finally:
        root.destroy()


def test_fullscreen_decodes_at_the_screens_size_and_leaving_goes_back(preview):
    preview.load("/c.mkv", {"width": 1920, "height": 1080, "duration": 10.0})
    _run(preview.root, 0.1)
    small = preview.size
    preview.toggle_play(by_user=True)
    preview.enter_fullscreen()
    assert preview.fullscreen is not None and preview.used
    preview.fs_picture.update_idletasks()
    preview.fs_picture.winfo_width = lambda: 1280
    preview.fs_picture.winfo_height = lambda: 720
    preview._fit_fullscreen()
    assert preview.size == (1280, 720) and _FakeFrames.made[-1].args[2:] == (1280, 720)
    assert preview.playing  # it plays on, at the new size
    assert _icon(preview.fs_play) == "pause"
    preview.leave_fullscreen()
    assert preview.fullscreen is None and preview.size == small
    assert _FakeFrames.made[-1].args[2:] == small


def test_fullscreen_shares_the_scrub_bar_and_goes_with_the_preview(preview):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    _run(preview.root, 0.1)
    preview.enter_fullscreen()
    top = preview.fullscreen
    preview.scrub_var.set(4.0)
    assert preview.fs_scrub.get() == 4.0
    preview._jump(5)
    assert _FakeFrames.made[-1].args[1] == pytest.approx(5.0, abs=0.2)
    preview.close()
    assert preview.fullscreen is None and not top.winfo_exists()


def test_scrubbing_in_fullscreen_plays_on(preview):
    # A frame shown fullscreen replaces the small picture's image: freed, it
    # made every change to the small picture fail - play() too, so it froze.
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    _run(preview.root, 0.1)
    preview.toggle_play(by_user=True)
    preview.enter_fullscreen()
    preview.show_frame(bytes(preview.size[0] * preview.size[1] * 3))
    preview._drag(True)
    preview.scrub_var.set(4.0)
    preview._drag(False)
    assert preview.playing and _FakeFrames.made[-1].args[1] == pytest.approx(4.0)
    assert preview.picture.cget("text") == ""


def test_fullscreen_waits_for_something_to_play(preview):
    preview.enter_fullscreen()  # nothing loaded yet
    assert preview.fullscreen is None


def test_leaving_fullscreen_draws_the_small_picture_again_even_at_the_same_size(preview):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    _run(preview.root, 0.1)
    preview.enter_fullscreen()  # left before it was ever fitted to the screen
    made = len(_FakeFrames.made)
    preview.leave_fullscreen()
    assert len(_FakeFrames.made) == made + 1  # its frame went with the fullscreen picture's


def test_the_notice_is_hidden_while_fullscreen_and_back_after(preview):
    preview.root.deiconify()
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    _run(preview.root, 0.1)
    preview.enter_fullscreen()
    preview.root.update()
    assert preview.root.state() == "withdrawn"
    preview.leave_fullscreen()
    preview.root.update()
    assert preview.root.state() == "normal"


def test_a_double_click_leaves_fullscreen_as_it_was_playing(preview):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    _run(preview.root, 0.1)
    preview.toggle_play(by_user=True)
    preview.enter_fullscreen()
    preview.toggle_play(by_user=True)  # a double-click's first click (the picture's Button-1): paused
    assert not preview.playing
    preview._fs_double_click()  # its second (Tk won't make up a double-click)
    assert preview.fullscreen is None and preview.playing


def test_closed_while_fullscreen_doesnt_show_the_notice_again(preview):
    preview.root.deiconify()
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    _run(preview.root, 0.1)
    preview.enter_fullscreen()
    preview.close()
    preview.root.update()
    assert preview.fullscreen is None and preview.root.state() == "withdrawn"


def test_fullscreen_has_the_speaker_and_its_volume_slider(preview, monkeypatch):
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    _run(preview.root, 0.1)
    preview.toggle_play(by_user=True)
    preview.enter_fullscreen()
    icon = preview.fs_sound
    assert icon is not None and [i for i in icon.find_all() if icon.type(i) == "line"]  # muted: the slash
    assert icon.bind("<Button-1>")  # a click turns the sound on/off
    preview.toggle_sound()
    assert not preview.muted and not [i for i in icon.find_all() if icon.type(i) == "line"]
    preview._show_volume(preview.fs_volume_box, icon)
    assert preview.fs_volume_box.winfo_manager() == "place"
    preview.volume_var.set(40)  # one variable: both sliders show it
    assert preview.fs_volume_scale.get() == preview.volume_scale.get() == 40
    preview._volume_moved("40")
    assert preview.volume == 0.4
    monkeypatch.setattr(preview.frame, "winfo_containing", lambda x, y: None)
    preview._hide_volume_if_left()
    assert preview.fs_volume_box.winfo_manager() == ""
    preview.leave_fullscreen()
    assert preview.fs_sound is None
    preview._draw_speaker()  # only the small one is left to draw


def test_the_play_button_over_the_picture_doesnt_change_its_height(preview):
    # Tk adds a label's pady only while it has text: with any, the window
    # below the picture jumped when a scrub-bar grab paused it.
    preview.load("/c.mkv", {"width": 16, "height": 9, "duration": 10.0})
    preview.pack(fill="x")
    preview.root.update_idletasks()
    paused = preview.picture.winfo_reqheight()
    preview._set_picture_text("")
    preview.root.update_idletasks()
    assert preview.picture.winfo_reqheight() == paused == preview.size[1]
