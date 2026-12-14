"""What saved clips are called (Scripts/clip_naming.py)."""

import datetime
import json
import os
import sys

import pytest
from conftest import INSTALLER_DIR, SCRIPTS_DIR, show_window

sys.path.insert(0, SCRIPTS_DIR)
import clip_naming  # noqa: E402

WHEN = datetime.datetime(2026, 10, 25, 21, 50, 7)


def naming(**changes):
    return {**clip_naming.DEFAULTS, **changes}


def saved_clip(folder, name="Replay 2026-10-25 21-50-07.mp4"):
    path = folder / name
    path.write_bytes(b"x")
    return str(path)


def test_the_default_name_has_no_spaces_and_replaces_obss(tmp_path):
    assert clip_naming.stem(naming(), WHEN) == "Replay-2026-10-25-21-50-07"
    assert clip_naming.stem(naming(), WHEN, app="Counter-Strike 2") == "Replay-2026-10-25-21-50-07-Counter-Strike-2"
    renamed = clip_naming.rename_clip(saved_clip(tmp_path), naming(), now=WHEN)
    assert os.path.basename(renamed) == "Replay-2026-10-25-21-50-07.mp4"


@pytest.mark.parametrize("changes, expected", [
    ({"prefix": "Clip", "date_format": "dd.MM.yyyy"}, "Clip-25.10.2026"),
    ({"prefix_on": False, "date": False, "id": "number", "number_digits": 0}, "7"),
    ({"prefix": "PTM_Clip-Em", "separator": "_", "date_format": "yyyy-MM-dd_hh-mm-ss"},
     "PTM_Clip-Em_2026-10-25_21-50-07"),
    ({"prefix": "Clip", "date": False, "id": "number"}, "Clip-0007"),
    ({"prefix": "a/b", "date_format": "hh:mm"}, "a-b-21-50"),  # nothing a file name can't hold
    ({"prefix": "My Best Clip", "separator": "_"}, "My_Best_Clip_2026_10_25_21_50_07"),
    ({"date_format": "ddMMyyyyhhmmss", "separator": "."}, "Replay.25.10.2026.21.50.07"),
    ({"date_format": "%Y %m"}, "Replay-2026-10"),  # a format saved before date codes
    ({"order": ["date", "id", "app", "prefix"], "id": "number"}, "2026-10-25-21-50-07-0007-Game-Name-Replay"),
    ({"prefix_on": False, "app": False}, "2026-10-25-21-50-07"),
])
def test_names(changes, expected):
    app = "Game Name" if "order" in changes else None
    assert clip_naming.stem(naming(**changes), WHEN, number=7, app=app) == expected


def test_an_app_name_is_cut_to_a_sensible_length():
    name = clip_naming.stem(naming(date=False), WHEN, app="x" * 100 + ".")
    assert name == "Replay-" + "x" * clip_naming.MAX_APP_LENGTH


def test_an_apps_exe_isnt_part_of_its_name():
    assert clip_naming.stem(naming(date=False), WHEN, app="Deadlock.EXE") == "Replay-Deadlock"


def test_clips_are_named_after_the_active_app(tmp_path):
    clip_naming.publish_active_app("Deadlock")
    assert clip_naming.active_app() == "Deadlock"
    renamed = clip_naming.rename_clip(saved_clip(tmp_path), naming(), now=WHEN)
    assert os.path.basename(renamed) == "Replay-2026-10-25-21-50-07-Deadlock.mp4"
    other = clip_naming.rename_clip(saved_clip(tmp_path, "b.mp4"), naming(app=False), now=WHEN)
    assert os.path.basename(other) == "Replay-2026-10-25-21-50-07.mp4"
    clip_naming.publish_active_app(None)
    assert clip_naming.active_app() is None


def test_numbers_count_up_from_the_highest_in_the_folder(tmp_path):
    settings = naming(prefix="Clip", date=False, id="number", number_digits=3, number_start=5)
    assert clip_naming.next_number(tmp_path, settings) == 5  # empty folder: the starting number
    for name in ("Clip-041.mp4", "Clip-007.mp4", "Clip-041-tracks.mkv", "Other-900.mp4", "Clip-999.txt"):
        (tmp_path / name).write_bytes(b"x")
    assert clip_naming.next_number(tmp_path, settings) == 42
    renamed = clip_naming.rename_clip(saved_clip(tmp_path), settings, now=WHEN)
    assert os.path.basename(renamed) == "Clip-042.mp4"


@pytest.mark.parametrize("order, existing", [
    (["prefix", "id", "date", "app"], "Clip-0041-2026-10-25-21-50-07-Spotify.mp4"),
    (["prefix", "app", "id", "date"], "Clip-Spotify-0041-2026-10-25-21-50-07.mp4"),
    (["date", "id", "prefix", "app"], "2026-10-25-21-50-07-0041-Clip-Spotify.mp4"),
    (["app", "date", "prefix", "id"], "Spotify-2026-10-25-21-50-07-Clip-0041.mp4"),
    (["prefix", "id", "date", "app"], "Clip 0041.mp4"),  # from when spaces were allowed
])
def test_numbers_are_found_wherever_they_are_in_the_name(tmp_path, order, existing):
    settings = naming(prefix="Clip", id="number", order=order, date="2026" in existing)
    (tmp_path / existing).write_bytes(b"x")
    assert clip_naming.next_number(tmp_path, settings) == 42


@pytest.mark.parametrize("changes", [{}, {"id": "guid"}])
def test_names_without_a_number_have_nothing_to_count(tmp_path, changes):
    settings = naming(number_start=5, **changes)
    (tmp_path / f"{clip_naming.stem(settings, WHEN, guid='g')}.mp4").write_bytes(b"x")
    assert clip_naming.next_number(tmp_path, settings) == 5


def test_a_date_is_never_taken_for_a_number(tmp_path):
    for name in ("Clip-20261025215007.mp4", "Clip-20261025215007-Deadlock.mp4", "Clip-2026-10-25-21-50-07.mp4",
                 "Clip-Deadlock-2026-10-25-21-50-07.mp4"):
        (tmp_path / name).write_bytes(b"x")
    settings = naming(prefix="Clip", id="number")
    assert clip_naming.next_number(tmp_path, settings) == 1
    assert clip_naming.next_number(tmp_path, naming(prefix="Clip", id="number", date=False)) == 1


def test_guids_are_unique(tmp_path):
    settings = naming(prefix_on=False, date=False, id="guid")
    first = clip_naming.rename_clip(saved_clip(tmp_path), settings, now=WHEN)
    second = clip_naming.rename_clip(saved_clip(tmp_path, "Replay b.mp4"), settings, now=WHEN)
    assert first != second and len(os.path.basename(first)) == 36 + 4


def test_a_name_already_taken_gets_a_number(tmp_path):
    settings = naming(prefix="Clip")
    (tmp_path / "Clip-2026-10-25-21-50-07.mp4").write_bytes(b"old")
    renamed = clip_naming.rename_clip(saved_clip(tmp_path), settings, now=WHEN)
    assert os.path.basename(renamed) == "Clip-2026-10-25-21-50-07-2.mp4"


def test_settings_saved_before_part_order_are_upgraded(tmp_path):
    config = tmp_path / "run_config.json"
    config.write_text(json.dumps({"clip_naming": {
        "prefix": "Replay", "separator": " ", "date": True, "date_format": "%Y-%m-%d %H-%M-%S", "id": "none",
        "number_start": 1, "number_digits": 4, "small_suffix": "-small", "tracks_suffix": "_all",
        "extra_suffix": " +after"}}))
    settings = clip_naming.load(str(config))
    assert settings == naming(tracks_suffix="all", extra_suffix="+after")
    assert clip_naming.upgrade({"prefix": "", "separator": "_", "date_format": "%d"}) == naming(
        prefix="", prefix_on=False, separator="_", date_format="%d")


@pytest.mark.parametrize("changes", [
    {"date_format": "no codes"},
    {"small_suffix": "x", "tracks_suffix": "x"},
    {"tracks_suffix": ""},
    {"small_suffix": "a/b"},
    {"prefix": "", "date": False},
    {"prefix_on": False, "date": False},
    {"number_start": -1},
    {"separator": ""},
    {"separator": " "},
    {"separator": "/"},
    {"order": ["prefix", "date"]},
])
def test_unusable_settings_are_refused_and_never_used(tmp_path, changes):
    assert clip_naming.validate(naming(**changes))
    config = tmp_path / "run_config.json"
    config.write_text(json.dumps({"clip_naming": naming(**changes)}))
    assert clip_naming.load(str(config)) == clip_naming.DEFAULTS


def test_copies_use_the_chosen_suffixes_and_old_ones_still_count():
    settings = naming(small_suffix="discord size", tracks_suffix="all-tracks", extra_suffix="after", separator="_")
    assert clip_naming.small_path("/c/Clip.mp4", settings) == "/c/Clip_discord_size.mp4"
    assert clip_naming.tracks_path("/c/Clip.mp4", settings) == "/c/Clip_all-tracks.mkv"
    assert clip_naming.extra_path("/c/Clip.mp4", settings) == "/c/Clip_after.mkv"
    assert clip_naming.copy_suffixes(settings) == {
        "-small": "small_file", "-tracks": "tracks_file", "-extra": "extra_file",
        "_discord_size": "small_file", "_all-tracks": "tracks_file", "_after": "extra_file"}


def test_a_suffix_typed_with_the_separator_doesnt_get_two():
    assert clip_naming.tracks_path("/c/Clip.mp4", naming(tracks_suffix="-all")) == "/c/Clip-all.mkv"


def test_the_copy_suffixes_must_differ():
    assert clip_naming.validate(naming(extra_suffix="tracks"))
    assert clip_naming.validate(naming(extra_suffix=""))


def test_renaming_really_moves_the_file(tmp_path):
    original = saved_clip(tmp_path)
    renamed = clip_naming.rename_clip(original, naming(), now=WHEN)
    assert not os.path.exists(original)
    with open(renamed, "rb") as f:
        assert f.read() == b"x"


def test_a_clip_that_already_has_its_name_is_left_alone(tmp_path):
    path = saved_clip(tmp_path, "Replay-2026-10-25-21-50-07.mp4")
    assert clip_naming.rename_clip(path, naming(), now=WHEN) == path
    assert os.listdir(tmp_path) == ["Replay-2026-10-25-21-50-07.mp4"]


def test_every_name_taken_counts_up(tmp_path):
    for name in ("Clip-2026-10-25-21-50-07.mp4", "Clip-2026-10-25-21-50-07-2.mp4"):
        (tmp_path / name).write_bytes(b"old")
    renamed = clip_naming.rename_clip(saved_clip(tmp_path), naming(prefix="Clip"), now=WHEN)
    assert os.path.basename(renamed) == "Clip-2026-10-25-21-50-07-3.mp4"
    assert (tmp_path / "Clip-2026-10-25-21-50-07.mp4").read_bytes() == b"old"


def test_a_clip_that_cant_be_renamed_keeps_its_name(tmp_path, monkeypatch):
    def refuse(_old, _new):
        raise PermissionError("in use")

    path = saved_clip(tmp_path)
    monkeypatch.setattr(clip_naming.os, "rename", refuse)
    monkeypatch.setattr(clip_naming.os, "link", refuse)
    monkeypatch.setattr(clip_naming.replace_file, "WAIT_SECONDS", 0)  # Windows: no waiting for it to be let go
    logs = []
    assert clip_naming.rename_clip(path, naming(), now=WHEN, log=logs.append) == path
    assert "keeping OBS's name" in logs[0]


def test_the_date_in_a_name_is_when_the_clip_was_saved(tmp_path):
    path = saved_clip(tmp_path)
    when = WHEN.timestamp()
    os.utime(path, (when, when))
    assert os.path.basename(clip_naming.rename_clip(path, naming())) == "Replay-2026-10-25-21-50-07.mp4"


def test_a_clip_gone_before_its_rename_doesnt_raise(tmp_path):
    logs = []
    path = str(tmp_path / "gone.mp4")
    assert clip_naming.rename_clip(path, naming(), log=logs.append) == path
    assert "couldn't rename" in logs[0]


@pytest.mark.parametrize("content", [None, "{broken", "[1, 2]", '{"clip_naming": "nonsense"}', "{}"])
def test_a_missing_or_broken_config_is_the_defaults(tmp_path, content):
    config = tmp_path / "run_config.json"
    if content is not None:
        config.write_text(content)
    assert clip_naming.load(str(config)) == clip_naming.DEFAULTS


def test_settings_saved_with_an_order_arent_upgraded(tmp_path):
    saved = naming(prefix="", prefix_on=True, small_suffix="-odd", date=True)
    assert clip_naming.upgrade(saved)["prefix_on"] is True
    assert clip_naming.upgrade(saved)["small_suffix"] == "-odd"
    assert clip_naming.upgrade("not a dict") == clip_naming.DEFAULTS
    assert clip_naming.upgrade({"tracks_suffix": " -_."})["tracks_suffix"] == "tracks"


@pytest.mark.parametrize("changes", [
    {"number_digits": 0}, {"number_digits": 12}, {"number_start": 0}, {"id": "guid"}, {"separator": "."},
    {"date": False, "date_format": "no codes"},
])
def test_usable_settings_pass(changes):
    assert clip_naming.validate(naming(**changes)) is None


@pytest.mark.parametrize("changes", [
    {"number_digits": 13}, {"number_digits": -1}, {"number_digits": "x"}, {"number_start": None}, {"id": "other"},
    {"date": "yes"}, {"prefix_on": 1}, {"app": None}, {"order": None}, {"order": ["prefix", "id", "date", "date"]},
    {"separator": None}, {"separator": "a b"}, {"date_format": None}, {"extra_suffix": 5},
])
def test_settings_of_the_wrong_kind_are_refused_without_raising(changes):
    assert clip_naming.validate(naming(**changes))


def test_a_blank_date_format_says_what_to_do():
    assert "Pick at least one part" in clip_naming.validate(naming(date_format="   "))
    assert "doesn't contain any date" in clip_naming.validate(naming(date_format="---"))


def test_a_setting_missing_altogether_is_refused():
    settings = naming()
    del settings["separator"]
    assert "Invalid setting" in clip_naming.validate(settings)


def test_a_blank_prefix_is_no_prefix():
    """It'd leave the clip with no name at all - a hidden ".mp4"."""
    assert clip_naming.validate(naming(prefix="   ", date=False)) is not None


def test_a_name_is_only_cut_past_the_longest_allowed():
    fits = "x" * clip_naming.MAX_APP_LENGTH
    assert clip_naming.stem(naming(date=False), WHEN, app=fits) == f"Replay-{fits}"
    assert clip_naming.MAX_APP_LENGTH == 48


def test_a_broken_active_app_file_is_no_app(tmp_path):
    path = tmp_path / "active_app.json"
    assert clip_naming.active_app(str(path)) is None
    for content in ("{broken", "[1]", '{"app": 5}', '{"app": "   "}', "{}"):
        path.write_text(content)
        assert clip_naming.active_app(str(path)) is None


def test_publishing_the_app_leaves_only_the_file(tmp_path):
    path = tmp_path / "new" / "active_app.json"
    clip_naming.publish_active_app("Deadlock", str(path))
    assert os.listdir(path.parent) == ["active_app.json"]
    assert clip_naming.active_app(str(path)) == "Deadlock"


def test_a_guid_can_be_passed_in():
    assert clip_naming.stem(naming(id="guid", date=False, prefix="C"), WHEN, guid="abc") == "C-abc"


@pytest.mark.parametrize("date_format, parts", [
    ("yyyyMMddhhmmss", ["yyyy", "MM", "dd", "hh", "mm", "ss"]),
    ("%Y-%m %H", ["yyyy", "MM", "hh"]),
    ("dd.MM.yy", ["dd", "MM", "yyyy"]),
    ("hh:HH", ["hh"]),  # the same part twice
    ("nothing", []),
])
def test_date_parts_of_a_format(date_format, parts):
    assert clip_naming.date_parts(date_format) == parts


@pytest.mark.parametrize("changes, existing", [
    ({"date_format": "dd.MM.yyyy"}, "Clip-0041-25.10.2026.mp4"),  # its own punctuation
    ({"date_format": "%Y-%m"}, "Clip-0041-2026-10.mp4"),  # strftime's codes
    ({"date_format": "yyyy_MM"}, "Clip-0041-2026_10.mp4"),
    ({"prefix": "My Clip", "date": False}, "My-Clip-0041.mp4"),
    ({"prefix_on": False, "date": False}, "0041.mp4"),
])
def test_numbers_are_found_in_every_kind_of_name(tmp_path, changes, existing):
    settings = naming(**{"prefix": "Clip", "id": "number", **changes})
    (tmp_path / existing).write_bytes(b"x")
    assert clip_naming.next_number(tmp_path, settings) == 42


def test_a_starting_number_above_the_folders_wins(tmp_path):
    (tmp_path / "Clip-0041.mp4").write_bytes(b"x")
    settings = naming(prefix="Clip", date=False, id="number", number_start=100)
    assert clip_naming.next_number(tmp_path, settings) == 100


def test_a_folder_that_cant_be_read_starts_at_the_start(tmp_path):
    assert clip_naming.next_number(tmp_path / "gone", naming(id="number", number_start=7)) == 7


def test_a_prefix_turned_off_counts_only_bare_numbers(tmp_path):
    (tmp_path / "Clip-0041.mp4").write_bytes(b"x")
    (tmp_path / "0007.mp4").write_bytes(b"x")
    assert clip_naming.next_number(tmp_path, naming(prefix="Clip", prefix_on=False, date=False, id="number")) == 8


def test_an_empty_prefix_is_skipped_in_the_pattern(tmp_path):
    (tmp_path / "0007.mp4").write_bytes(b"x")
    assert clip_naming.next_number(tmp_path, naming(prefix="", date=False, id="number")) == 8


@pytest.fixture
def form():
    tk = pytest.importorskip("tkinter")
    sys.path.insert(0, INSTALLER_DIR)
    import naming_form

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("needs a display")
    root.withdraw()
    yield lambda initial=None: naming_form.NamingForm(root, initial)
    root.destroy()


def test_the_form_gives_back_what_it_was_given(form):
    settings = naming(order=["date", "app", "prefix", "id"], prefix_on=False, separator="_", id="guid", app=False)
    assert form(settings).get() == settings
    assert form().get() == clip_naming.DEFAULTS
    assert form({"prefix": "Clip", "separator": " ", "tracks_suffix": "-all"}).get() == naming(
        prefix="Clip", tracks_suffix="all")  # as saved by an older version


@pytest.mark.parametrize("date_format, expected", [
    ("yyyyMMddhhmmss", ["yyyy", "MM", "dd", "hh", "mm", "ss"]),
    ("ssmmhhddMMyyyy", ["ss", "mm", "hh", "dd", "MM", "yyyy"]),
    ("dd.MM.yyyy", ["dd", "MM", "yyyy"]),
    ("%H-%M yy", ["hh", "mm", "yyyy"]),
    ("yyyy-yyyy", ["yyyy"]),
    ("", []),
])
def test_a_date_format_becomes_the_six_parts(date_format, expected):
    assert clip_naming.date_parts(date_format) == expected


def _picks(shown):
    return [var.get() for var in shown._date_vars]


def test_the_date_dropdowns_set_the_order(form):
    shown = form(naming(date_format="ddMMyyyyhhmmss"))
    assert _picks(shown) == ["Day", "Month", "Year", "Hour", "Minute", "Second"]
    assert shown.get()["date_format"] == "ddMMyyyyhhmmss"


def test_picking_a_date_part_in_use_swaps_the_two_dropdowns(form):
    shown = form()
    shown._date_vars[0].set("Second")
    assert _picks(shown) == ["Second", "Month", "Day", "Hour", "Minute", "Year"]
    assert shown.get()["date_format"] == "ssMMddhhmmyyyy"
    shown._date_vars[3].set("Month")
    assert _picks(shown) == ["Second", "Hour", "Day", "Month", "Minute", "Year"]
    shown._date_vars[3].set("Month")  # no change
    assert sorted(_picks(shown)) == sorted(naming_labels())
    assert clip_naming.stem(shown.get(), WHEN) == "Replay-07-21-25-10-50-2026"
    assert shown._preview.cget("text").startswith("Replay-")  # it follows along, with the time now


def naming_labels():
    return [label for _code, label in clip_naming.DATE_PARTS]


def test_none_can_be_picked_many_times_and_is_left_out(form):
    shown = form()
    shown._date_vars[3].set("None")
    shown._date_vars[4].set("None")
    shown._date_vars[5].set("None")
    assert _picks(shown) == ["Year", "Month", "Day", "None", "None", "None"]
    assert shown.get()["date_format"] == "yyyyMMdd"
    assert clip_naming.stem(shown.get(), WHEN) == "Replay-2026-10-25"


def test_a_part_picked_on_a_none_leaves_none_where_it_was(form):
    shown = form(naming(date_format="yyyyMMdd"))
    assert _picks(shown) == ["Year", "Month", "Day", "None", "None", "None"]
    shown._date_vars[5].set("Year")
    assert _picks(shown) == ["None", "Month", "Day", "None", "None", "Year"]
    assert shown.get()["date_format"] == "MMddyyyy"


def test_a_date_of_nothing_but_none_says_so(form):
    shown = form()
    for var in shown._date_vars:
        var.set("None")
    assert shown.get()["date_format"] == ""
    assert clip_naming.validate(shown.get()) and "at least one part" in shown._preview.cget("text")
    assert clip_naming.validate(naming(date=False, date_format="")) is None


def test_a_date_part_swapped_back_again_is_where_it_began(form):
    shown = form()
    shown._date_vars[1].set("Day")
    shown._date_vars[1].set("Month")
    assert shown.get()["date_format"] == clip_naming.DEFAULTS["date_format"]


def test_the_form_turns_the_number_off_and_on_keeping_its_kind(form):
    shown = form(naming(id="guid"))
    shown.vars["number_on"].set(False)
    assert shown.get()["id"] == "none"
    shown.vars["number_on"].set(True)
    assert shown.get()["id"] == "guid"


def test_dragging_a_handle_reorders_the_parts(form):
    shown = form()
    shown.pack()
    shown.update()
    date_row = shown._rows["date"][2]
    prefix_row = shown._rows["prefix"][2]

    class Event:
        y_root = shown.winfo_rooty() + prefix_row.winfo_y() + prefix_row.winfo_height() // 2

    shown._drag("date", Event)
    assert shown.get()["order"] == ["date", "prefix", "id", "app"]
    shown.update()
    assert date_row.winfo_y() == 0 or date_row.grid_info()["row"] == 0
    assert "Replay" in shown._preview.cget("text")


def test_a_real_drag_on_a_handle_reorders_the_parts(form):
    shown = form()
    root = shown.winfo_toplevel()
    shown.pack()
    show_window(root)
    handle = shown._rows["app"][0]
    target = shown._rows["prefix"][2]
    handle.event_generate("<ButtonPress-1>", x=2, y=2)
    handle.event_generate("<B1-Motion>", x=2, y=2, rooty=shown.winfo_rooty() + target.winfo_y() + 2)
    handle.event_generate("<ButtonRelease-1>", x=2, y=2)
    root.update()
    assert shown.get()["order"] == ["app", "prefix", "id", "date"]


def _buttons(widget):
    found = []
    for child in widget.winfo_children():
        if child.winfo_class() == "Button":
            found.append(child)
        found += _buttons(child)
    return found


@pytest.mark.parametrize("changes", [{}, {"id": "guid"}, {"id": "number"}])
def test_the_form_opens_on_a_folder_of_clips_it_named(tmp_path, changes):
    # What Settings does first: the preview, on the real clip folder.
    tk = pytest.importorskip("tkinter")
    sys.path.insert(0, INSTALLER_DIR)
    import naming_form

    settings = naming(**changes)
    (tmp_path / f"{clip_naming.stem(settings, WHEN, number=3, guid='g', app='Deadlock')}.mp4").write_bytes(b"x")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("needs a display")
    root.withdraw()
    try:
        shown = naming_form.NamingForm(root, settings, folder=lambda: str(tmp_path))
        assert shown._preview.cget("text").startswith("Replay-")
    finally:
        root.destroy()


def test_the_only_reset_is_reset_all(form):
    assert [button.cget("text") for button in _buttons(form())] == ["Reset All"]


def test_reset_all_puts_back_everything_order_too(form):
    shown = form(naming(order=["app", "date", "id", "prefix"], prefix="Clip", prefix_on=False, separator="_",
                        date=False, date_format="ssmm", id="guid", number_start=7, number_digits=2, app=False,
                        small_suffix="s", tracks_suffix="t", extra_suffix="e"))
    _buttons(shown)[0].invoke()
    assert shown.get() == clip_naming.DEFAULTS
    assert _picks(shown) == [label for _code, label in clip_naming.DATE_PARTS]
    assert [shown._rows[key][2].grid_info()["row"] for key in clip_naming.PARTS] == [0, 1, 2, 3]



@pytest.mark.parametrize("settings, name, app", [
    (naming(), "Replay-2026-10-25-21-50-07-Deadlock.mp4", "Deadlock"),
    (naming(), "Replay-2026-10-25-21-50-07-Counter-Strike-2.mp4", "Counter-Strike-2"),  # the rest of the name
    (naming(), "Replay-2026-10-25-21-50-07.mp4", None),  # saved while nothing played sound
    (naming(), "Replay 2026-10-25 21-50-07.mp4", None),  # OBS's own name
    (naming(), "holiday.mp4", None),
    (naming(order=["app", "prefix", "id", "date"], id="number"), "Deadlock-Replay-0042-2026-10-25-21-50-07.mp4",
     "Deadlock"),
    (naming(order=["app", "prefix", "id", "date"], id="number"), "Replay-0042-2026-10-25-21-50-07.mp4", None),
    (naming(order=["prefix", "app", "date"]), "Replay-Counter-Strike-2-2026-10-25-21-50-07-discord.mp4",
     "Counter-Strike-2"),
    (naming(prefix="Clip"), "Replay-2026-10-25-21-50-07-Deadlock.mp4", "Deadlock"),  # named before a change
])
def test_the_game_or_app_is_read_back_from_a_clips_name(settings, name, app):
    assert clip_naming.app_of(name, settings) == app


def test_a_name_taken_just_before_the_rename_isnt_overwritten(tmp_path, monkeypatch):
    """Another clip finishing at the same moment got there first."""
    path = saved_clip(tmp_path)
    real = clip_naming.replace_file.rename_new
    taken = tmp_path / "Replay-2026-10-25-21-50-07.mp4"

    def other_first(src, dst, **kwargs):
        if not taken.exists():
            taken.write_bytes(b"other")
        return real(src, dst, **kwargs)

    monkeypatch.setattr(clip_naming.replace_file, "rename_new", other_first)
    renamed = clip_naming.rename_clip(path, naming(app=False), now=WHEN)
    assert os.path.basename(renamed) == "Replay-2026-10-25-21-50-07-2.mp4"
    assert taken.read_bytes() == b"other"


def test_a_clip_name_never_starts_with_a_dot():
    """A hidden file: the clip list and folder moves skip those."""
    assert clip_naming.validate(naming(prefix=".Clip"))
    assert clip_naming.validate(naming(prefix=" .Clip"))
    assert clip_naming.validate(naming(prefix=".Clip", prefix_on=False)) is None
    settings = naming(order=["app", "prefix", "id", "date"])
    assert clip_naming.stem(settings, WHEN, app=".hack").startswith("hack-Replay")


@pytest.mark.parametrize("name, app, settings, expected", [
    ("Replay-2026-10-25-21-50-07-Deadlock.mkv", "Valorant.exe", {}, "Replay-2026-10-25-21-50-07-Valorant"),
    ("Replay-2026-10-25-21-50-07.mkv", "Left 4 Dead 2", {}, "Replay-2026-10-25-21-50-07-Left-4-Dead-2"),
    ("Replay-2026-10-25-21-50-07-Deadlock.mkv", "", {}, "Replay-2026-10-25-21-50-07"),
    ("Deadlock-Replay-0042-2026-10-25-21-50-07.mkv", "CS2",
     {"order": ["app", "prefix", "id", "date"], "id": "number"}, "CS2-Replay-0042-2026-10-25-21-50-07"),
    ("Replay-0042-2026-10-25-21-50-07.mkv", "CS2",
     {"order": ["app", "prefix", "id", "date"], "id": "number"}, "CS2-Replay-0042-2026-10-25-21-50-07"),
    ("Replay-Deadlock-2026-10-25-21-50-07-2.mkv", "CS2",
     {"order": ["prefix", "app", "date", "id"]}, "Replay-CS2-2026-10-25-21-50-07-2"),
])
def test_with_app_changes_only_the_game(name, app, settings, expected):
    assert clip_naming.with_app(name, app, {**clip_naming.DEFAULTS, **settings}) == expected


def test_with_app_needs_a_game_part_and_a_name_the_settings_made():
    assert clip_naming.with_app("Replay-2026-10-25-21-50-07.mkv", "X", {**clip_naming.DEFAULTS, "app": False}) is None
    assert clip_naming.with_app("my holiday.mkv", "X", dict(clip_naming.DEFAULTS)) is None


def test_a_rename_takes_the_clips_inputs_with_it(tmp_path):
    clip = tmp_path / "Replay 2026-10-25 21-50-07.mkv"
    clip.write_bytes(b"x")
    (tmp_path / "Replay 2026-10-25 21-50-07-inputs.json").write_text("{}")
    settings = {**clip_naming.DEFAULTS, "app": False}
    renamed = clip_naming.rename_clip(str(clip), settings, now=datetime.datetime(2026, 10, 25, 21, 50, 7))
    assert sorted(os.listdir(tmp_path)) == ["Replay-2026-10-25-21-50-07-inputs.json", "Replay-2026-10-25-21-50-07.mkv"]
    assert clip_naming.find_inputs(renamed, settings) == str(tmp_path / "Replay-2026-10-25-21-50-07-inputs.json")


def test_a_rename_waits_a_moment_for_the_inputs_only_while_recording_them(tmp_path, monkeypatch):
    clip = tmp_path / "Replay.mkv"
    clip.write_bytes(b"x")
    waited = []
    monkeypatch.setattr(clip_naming, "recording_inputs", lambda path=None: False)
    monkeypatch.setattr(clip_naming, "_move_inputs", lambda *args: waited.append(args[4]))
    clip_naming.rename_clip(str(clip), {**clip_naming.DEFAULTS, "app": False}, now=datetime.datetime(2026, 1, 2))
    monkeypatch.setattr(clip_naming, "recording_inputs", lambda path=None: True)
    clip = tmp_path / "Replay2.mkv"
    clip.write_bytes(b"x")
    clip_naming.rename_clip(str(clip), {**clip_naming.DEFAULTS, "app": False}, now=datetime.datetime(2026, 1, 3))
    assert waited == [0, clip_naming.INPUTS_WAIT_SECONDS]
