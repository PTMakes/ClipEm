"""The clip-saved window (tray-widget/clip_notice.py): following the clip
while it's finished, the game list, its buttons and the delete question."""

import io
import os
import sys

import pytest
from conftest import SCRIPTS_DIR, TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
sys.path.insert(0, SCRIPTS_DIR)
import clip_claim  # noqa: E402
import clip_notice  # noqa: E402


def test_args_are_read_and_kept_in_range():
    args = clip_notice.args_from(["--clip", "/c/a.mkv", "--apps", '["Deadlock", 5, ""]', "--seconds", "999",
                                  "--parent-pid", "42"])
    assert args == {"clip": "/c/a.mkv", "apps": ["Deadlock"], "seconds": clip_notice.MAX_SECONDS, "parent_pid": 42}
    assert clip_notice.args_from(["--apps", "not json"])["apps"] == []
    assert clip_notice.args_from(["--seconds", "1"])["seconds"] == clip_notice.MIN_SECONDS


def _state(tmp_path, statuses, started=0.0):
    saved = str(tmp_path / "Replay 2026-12-13 01-02-03.mkv")
    return clip_notice.ClipState(saved, started=started, status=lambda _path: statuses[0])


def test_the_clip_is_followed_through_its_rename_until_its_done(tmp_path):
    final = tmp_path / "Replay-2026-12-13-01-02-03-Deadlock.mkv"
    statuses = [None]
    state = _state(tmp_path, statuses)
    assert not state.poll(now=1) and state.stage == clip_notice.WAITING
    statuses[0] = {"clip": str(final), "stage": clip_claim.NAMED}
    assert state.poll(now=2) and state.stage == clip_notice.NAMED and state.name == final.name
    final.write_bytes(b"x")
    statuses[0] = {"clip": str(final), "stage": clip_claim.DONE}
    assert state.poll(now=3) and state.stage == clip_notice.READY
    statuses[0] = {"clip": "/elsewhere.mkv", "stage": clip_claim.DONE}
    assert not state.poll(now=4) and state.path == str(final)  # done: not followed any more


def test_a_finished_clip_thats_gone_is_said_to_be(tmp_path):
    state = _state(tmp_path, [{"clip": str(tmp_path / "gone.mkv"), "stage": clip_claim.DONE}])
    state.poll(now=1)
    assert state.stage == clip_notice.GONE


def test_with_nothing_finishing_it_the_clip_is_as_obs_saved_it(tmp_path):
    state = _state(tmp_path, [None])
    open(state.saved_path, "wb").close()
    state.poll(now=clip_notice.NO_FINISHER_SECONDS - 1)
    assert state.stage == clip_notice.WAITING
    state.poll(now=clip_notice.NO_FINISHER_SECONDS + 1)
    assert state.stage == clip_notice.READY and state.path == state.saved_path


def test_a_clip_never_found_is_given_up_on(tmp_path):
    state = _state(tmp_path, [None])
    state.poll(now=clip_notice.GIVE_UP_SECONDS + 1)
    assert state.stage == clip_notice.GONE


def test_the_game_list_has_the_clips_own_then_the_trays_then_earlier_clips():
    choices = clip_notice.game_choices("Deadlock", ["firefox", "Deadlock", "CS2.exe"], ["Valorant", "cs2"])
    assert choices == ["Deadlock", "firefox", "CS2", "Valorant"]
    assert len(clip_notice.game_choices("", [f"App {n}" for n in range(99)], [])) == clip_notice.MAX_APPS


def test_earlier_clips_games_come_newest_first(tmp_path):
    names = ["Replay-2026-12-13-01-02-03-Deadlock.mkv", "Replay-2026-12-12-01-02-03-CS2.mkv",
             "Replay-2026-12-11-01-02-03-Deadlock.mkv", "Replay-2026-12-10-01-02-03.mkv"]
    assert clip_notice.history_apps(str(tmp_path), names) == ["Deadlock", "CS2"]


def test_copy_last_seconds_only_with_the_smaller_copy():
    assert clip_notice.small_copy_seconds(lambda: {"reexport_enabled": True, "crop_seconds": 45}) == 45
    assert clip_notice.small_copy_seconds(lambda: {"reexport_enabled": False, "crop_seconds": 45}) is None
    assert clip_notice.small_copy_seconds(lambda: {"reexport_enabled": True, "crop_seconds": "x"}) == 30
    assert clip_notice.small_copy_seconds(lambda: 1 / 0) is None


# -- the window -------------------------------------------------------------------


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

    def make(small=None):
        monkeypatch.setattr(clip_notice, "small_copy_seconds", lambda: small)
        state = clip_notice.ClipState(str(clip), status=lambda _path: statuses[0])
        state.poll()
        out = io.StringIO()
        notice = clip_notice.NoticeWindow(root, lambda v: v, state, ["Deadlock"], 10, out=out)
        notice.statuses, notice.clip_file, notice.output = statuses, clip, out
        return notice

    yield make
    try:
        root.destroy()
    except tk.TclError:
        pass  # the window closed itself


def test_copy_waits_for_the_name_and_the_rest_for_the_finish(window):
    notice = window()
    assert notice.copy_button.cget("state") == "normal"
    assert notice.edit_button.cget("state") == "disabled" and notice.delete_button.cget("state") == "disabled"
    assert notice.message.cget("text") == "Finishing…"
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    notice.refresh()
    assert notice.edit_button.cget("state") == "normal" and notice.delete_button.cget("state") == "normal"
    assert notice.message.cget("text") == ""


def test_the_first_column_splits_only_with_the_smaller_copy(window):
    assert window().short_button is None
    notice = window(small=30)
    assert notice.short_button.cget("text") == "Copy Last 30 Seconds"
    assert notice.short_button.cget("state") == "disabled"  # until the -small copy is there
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    small = notice.small_path()
    open(small, "wb").close()
    notice.refresh()
    assert notice.short_button.cget("state") == "normal"
    assert int(notice.edit_button.grid_info()["rowspan"]) == 2


def test_delete_asks_in_the_window_and_cancel_puts_the_buttons_back(window):
    notice = window()
    notice.ask_delete()
    assert notice.confirming and notice.actions.winfo_manager() == "" and notice.confirm.winfo_manager() == "pack"
    assert "Trash" in notice.confirm_text.cget("text") or "Recycle Bin" in notice.confirm_text.cget("text")
    assert notice.paused()
    notice.cancel_delete()
    assert not notice.confirming and notice.actions.winfo_manager() == "pack" and notice.confirm.winfo_manager() == ""


def test_the_countdown_starts_at_once_and_waits_for_the_mouse(window):
    notice = window()
    assert notice.clip.stage != clip_notice.READY and not notice.paused()  # finishing doesn't hold it
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    assert not notice.paused()
    notice.hovered = True
    assert notice.paused()


def test_it_closes_by_itself(window):
    notice = window()
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    notice.left_ms = 1
    notice._last_tick -= 1
    notice._tick()
    assert notice.closed


def test_leaving_it_starts_the_countdown_again(window, monkeypatch):
    notice = window()
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    notice._hover(True)
    notice.left_ms = 1
    notice._last_tick -= 1
    notice._tick()
    assert not notice.closed  # not while it's under the mouse
    monkeypatch.setattr(notice.root, "winfo_containing", lambda x, y: None)
    notice._hover(False)
    assert not notice.paused() and notice.left_ms == notice.seconds * 1000  # from the top again
    notice.left_ms = 1
    notice._last_tick -= 1
    notice._tick()
    assert notice.closed


def test_leaving_it_is_told_by_the_event_not_the_pointer(window, monkeypatch):
    notice = window()
    notice._hover(True)
    # XWayland: the pointer still reads as over the window once it's left it.
    monkeypatch.setattr(notice.root, "winfo_containing", lambda x, y: notice.root)
    monkeypatch.setattr(notice.root, "winfo_rootx", lambda: 100)
    monkeypatch.setattr(notice.root, "winfo_rooty", lambda: 100)
    monkeypatch.setattr(notice.root, "winfo_width", lambda: 200)
    monkeypatch.setattr(notice.root, "winfo_height", lambda: 100)
    notice._hover(False, type("Event", (), {"x_root": 150, "y_root": 150})())  # into a child
    assert notice.hovered
    notice._hover(False, type("Event", (), {"x_root": 99, "y_root": 150})())
    assert not notice.hovered


def test_the_seconds_left_show_at_the_top_left_until_its_clicked(window):
    notice = window()
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    notice.left_ms = notice.seconds * 1000
    notice._draw_bar()
    assert notice.countdown.cget("text") == f"{notice.seconds}s"
    notice.left_ms = 3200
    notice._draw_bar()
    assert notice.countdown.cget("text") == "4s"
    notice._on_click(type("Event", (), {"widget": notice.message})())
    assert notice.pinned and notice.paused() and notice.countdown.winfo_manager() == ""
    notice.left_ms = 1
    notice._last_tick -= 1
    notice._tick()
    assert not notice.closed  # clicked in: it stays till it's closed


def test_silence_offers_the_game_then_times_then_forever_and_tells_the_tray(window):
    notice = window()
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    notice.refresh()
    labels = [label for label, _ in notice.silence_choices()]
    assert labels[0] == "Until Deadlock closes"
    assert labels[1:6] == ["For 5 minutes", "For 10 minutes", "For 15 minutes", "For 30 minutes", "For 1 hour"]
    assert labels[-1].startswith("Forever")
    notice.toggle_silence()
    assert notice.game_list is not None and notice.game_listbox.size() == 7
    notice.toggle_games()  # the game ▾ swaps it for the game list
    assert notice._list_button is notice.game_button
    notice.toggle_silence()
    notice._pick_game(2)  # 10 minutes
    assert notice.output.getvalue() == "silence minutes 10\n"
    assert notice.closed

def test_holding_the_clipboard_doesnt_stop_the_countdown_while_shown(window):
    notice = window()
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    notice.keep_alive_until = 1e12  # Tk's clipboard, the window still up
    notice.left_ms = 1
    notice._last_tick -= 1
    notice._tick()
    assert notice.closed  # nothing of Tk's on the clipboard in the test: it ends


def test_the_game_list_opens_in_the_window_and_closes_on_escape_or_a_click_away(window, monkeypatch):
    import clip_browser

    monkeypatch.setattr(clip_browser, "list_clips", lambda folder: [])
    notice = window()
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    notice.refresh()
    notice.toggle_games()
    assert notice.game_list is not None and notice.game_list.winfo_manager() == "place"
    assert notice.game_listbox.get(0, "end") == ("No game", "Deadlock")
    assert notice.game_listbox.curselection() == (1,)  # the clip's own
    notice.close_games()
    assert notice.game_list is None

    notice.toggle_games()
    notice._on_click(type("Event", (), {"widget": notice.message})())  # anywhere else in the window
    assert notice.game_list is None

    notice.toggle_games()
    notice.toggle_games()  # the ▾ again
    assert notice.game_list is None

    notice.toggle_games()
    picked = []
    monkeypatch.setattr(notice, "apply_game", picked.append)
    notice._on_click(type("Event", (), {"widget": notice.game_listbox})())  # in the list: stays open
    assert notice.game_list is not None
    notice._pick_game(0)
    assert picked == [""] and notice.game_list is None


def test_edit_now_asks_the_tray_and_closes(window):
    notice = window()
    notice.edit_now()
    assert notice.output.getvalue() == f"edit {notice.clip_file}\n"
    assert notice.closed


def test_another_clip_replaces_the_window_unless_its_holding_the_clipboard(window, monkeypatch):
    notice = window()
    notice.keep_alive_until = 1e12
    notice.commands.put("replace")
    notice._take_commands()
    assert not notice.closed
    notice.keep_alive_until = None
    notice.commands.put("replace")
    notice._take_commands()
    assert notice.closed


def test_a_new_game_renames_the_clip_with_only_that_part_changed(window, monkeypatch):
    notice = window()
    asked = []
    monkeypatch.setattr(notice, "rename_to", asked.append)
    notice.apply_game("Valorant.exe")
    assert asked == ["Replay-2026-12-13-01-02-03-Valorant"]
    notice.apply_game("Deadlock")  # the same game: nothing to do
    assert asked == ["Replay-2026-12-13-01-02-03-Valorant"]


def test_renaming_moves_the_clip_and_copies(window, tmp_path):
    notice = window()
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    (tmp_path / "Replay-2026-12-13-01-02-03-Deadlock-small.mp4").write_bytes(b"s")
    notice.rename_to("Best-Play")
    while notice.busy:
        notice.root.update()
    assert notice.clip.name == "Best-Play.mkv"
    assert sorted(os.listdir(tmp_path)) == ["Best-Play-small.mp4", "Best-Play.mkv"]
    assert notice.message.cget("text") == "Renamed to Best-Play"


def test_deleting_moves_it_to_the_trash(window, tmp_path, monkeypatch):
    import clip_browser

    trashed = []
    monkeypatch.setattr(clip_browser, "move_to_trash", lambda path: trashed.append(os.path.basename(path)))
    notice = window()
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    notice.ask_delete()
    notice.delete()
    while notice.busy:
        notice.root.update()
    assert trashed == ["Replay-2026-12-13-01-02-03-Deadlock.mkv"]
    assert notice.clip.stage == clip_notice.GONE and "Moved to the" in notice.message.cget("text")


def test_the_window_stays_on_its_monitor_and_the_preview_fits(window):
    notice = window()
    notice._area = (2560, 0, 4480, 1152)  # a 1920x1200 monitor right of a 2560 one, less the taskbar
    notice._placed = None
    # What place() asks for: a withdrawn window's geometry() on Windows reports
    # its live size, which lags behind until Tk's next idle pass.
    asked = []
    notice.root.geometry = asked.append
    try:
        notice.place()
    finally:
        del notice.root.geometry
    width, height = notice.px(clip_notice.WIDTH), notice.root.winfo_reqheight()
    assert asked == [f"{width}x{height}+{4480 - width - 16}+{1152 - height - 16}"]
    if notice.preview is not None:
        notice._area = (0, 0, 1920, 400)  # a short monitor: the preview shrinks, never under 60
        room = notice.preview_room()
        assert notice.px(60) <= room <= notice.preview.box_width * 9 // 16
        assert room == max(notice.px(60), 400 - 32 - notice.root.winfo_reqheight() - 36)


def test_a_game_picked_while_renaming_goes_into_the_typed_name(window, monkeypatch):
    import clip_browser

    monkeypatch.setattr(clip_browser, "list_clips", lambda folder: [])
    notice = window()
    notice.statuses[0] = dict(notice.statuses[0], stage=clip_claim.DONE)
    notice.clip.poll()
    notice.refresh()
    assert notice.game_button.winfo_manager() == "pack"  # beside the name, no separate game box
    assert not hasattr(notice, "game_entry")
    renamed = []
    monkeypatch.setattr(notice, "rename_to", renamed.append)
    notice.start_rename()
    notice.name_var.set("Replay-2026-12-13-01-02-03-Deadlock")
    notice.toggle_games()
    notice._pick_game(0)  # No game
    assert notice._renaming()  # still renaming
    assert renamed == []  # nothing saved yet
    assert "Deadlock" not in notice.name_var.get()


def test_preview_settings_default_to_muted_and_waiting():
    assert clip_notice.preview_settings(lambda: {}) == (True, False)
    assert clip_notice.preview_settings(lambda: {"clip_saved_window_muted": False,
                                                 "clip_saved_window_autoplay": True}) == (False, True)
    assert clip_notice.preview_settings(lambda: 1 / 0) == (True, False)  # unreadable
