"""Settings > Input Overlay's Test It (tray-widget/input_overlay_test.py):
the overlay on the screen, lit live by what the backends see - and nothing
kept once it's stopped."""

import sys
import time

import pytest
from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import input_overlay_test  # noqa: E402
import input_overlays  # noqa: E402


def test_changes_light_and_let_go():
    state = input_overlay_test.idle_state()
    assert input_overlay_test.apply_changes(state, [("key", "W", True), ("button", "A", True, 0.01)])
    assert state["keys"] == {"W"} and state["buttons"] == {"A"}
    assert not input_overlay_test.apply_changes(state, [("key", "W", True)])  # already held
    assert input_overlay_test.apply_changes(state, [("key", "W", False), ("axis", "LT", 0.5)])
    assert state["keys"] == set() and state["axes"] == {"LT": 0.5}


@pytest.mark.parametrize("position, spot", [("top-left", (10, 20)), ("top-right", (890, 20)),
                                            ("bottom-left", (10, 680)), ("bottom-right", (890, 680))])
def test_it_goes_in_the_settings_corner(position, spot):
    assert input_overlay_test.corner_spot((0, 10, 1000, 800), (100, 110), position, 10) == spot


class FakeBackend:
    def __init__(self):
        self.queue, self.closed = [], False

    def poll(self):
        changes, self.queue = self.queue, []
        return changes

    def close(self):
        self.closed = True


@pytest.fixture
def root():
    tk = pytest.importorskip("tkinter")
    pytest.importorskip("PIL")
    try:
        made = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    made.withdraw()
    yield made
    made.destroy()


def test_it_shows_what_is_pressed_as_it_is_and_lets_go_of_everything(root):
    backend = FakeBackend()
    asked, stopped = [], []
    tester = input_overlay_test.OverlayTest(root, backends=lambda s: asked.append(s) or [backend],
                                            on_stop=lambda: stopped.append(1))
    overlay = input_overlays.themed(input_overlays.all_keys_overlay(["W", "A"], False))
    settings = {"keys": ["W", "A"], "controller": False, "position": "bottom-right", "scale": 1.0, "opacity": 1.0}
    drawn = []
    real_picture = tester._picture
    tester._picture = lambda: drawn.append(set(tester.state["keys"])) or real_picture()
    tester.start(overlay, settings)
    assert tester.running and asked == [{"keys": ["W", "A"], "controller": False}]  # only what's allowed
    assert drawn == [set()]
    backend.queue.append(("key", "W", True))
    end = time.monotonic() + 1
    while len(drawn) < 2 and time.monotonic() < end:
        root.update()
        time.sleep(0.01)
    assert tester.state["keys"] == {"W"} and drawn[-1] == {"W"}  # drawn again, lit
    tester.stop()  # (a click on it - test_a_click_on_it_ends_it)
    assert not tester.running and backend.closed and stopped == [1]
    assert tester.state == input_overlay_test.idle_state()  # nothing kept


def test_new_keys_mean_new_backends(root):
    made = []
    tester = input_overlay_test.OverlayTest(root, backends=lambda s: made.append(s) or [FakeBackend()])
    overlay = input_overlays.all_keys_overlay(["W"], False)
    settings = {"keys": ["W"], "controller": False, "position": "top-left", "scale": 1.0, "opacity": 1.0}
    tester.start(overlay, settings)
    tester.refresh(overlay, dict(settings, scale=2.0))
    assert len(made) == 1
    tester.refresh(overlay, dict(settings, keys=["W", "A"]))
    assert len(made) == 2 and made[-1]["keys"] == ["W", "A"]
    tester.stop()


def test_it_says_when_the_linux_key_helper_isnt_running(root):
    class Helper(FakeBackend):
        available = False

    tester = input_overlay_test.OverlayTest(root, backends=lambda s: [Helper()])
    tester.start(input_overlays.all_keys_overlay(["W"], False),
                 {"keys": ["W"], "controller": False, "position": "top-left", "scale": 1.0, "opacity": 1.0})
    assert "key helper" in tester.unavailable()
    tester.stop()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' layered windows")
def test_on_windows_its_backing_is_see_through_pixel_by_pixel(root):
    import ctypes

    tester = input_overlay_test.OverlayTest(root, backends=lambda s: [FakeBackend()])
    tester.start(input_overlays.themed(input_overlays.all_keys_overlay(["W"], False)),
                 {"keys": ["W"], "controller": False, "position": "top-left", "scale": 1.0, "opacity": 1.0})
    root.update()
    hwnd = int(tester.window.wm_frame(), 16)
    assert tester._layered, "fell back to the see-through colour"
    assert ctypes.windll.user32.GetWindowLongW(hwnd, -20) & 0x80000  # WS_EX_LAYERED
    tester.stop()


def test_a_click_on_it_ends_it(root):
    stopped = []
    tester = input_overlay_test.OverlayTest(root, backends=lambda s: [FakeBackend()], on_stop=lambda: stopped.append(1),
                                            system="linux")  # Tk's own click; Windows' is _watch_mouse
    tester.start(input_overlays.all_keys_overlay(["W"], False),
                 {"keys": ["W"], "controller": False, "position": "top-left", "scale": 1.0, "opacity": 1.0})
    root.update()
    tester.picture.event_generate("<ButtonPress-1>", x=3, y=3)
    assert tester.running  # a press could be a drag
    tester.picture.event_generate("<ButtonRelease-1>", x=3, y=3)
    assert not tester.running and stopped == [1]


def _tester(root, settings=None, system="linux"):
    tester = input_overlay_test.OverlayTest(root, backends=lambda s: [FakeBackend()], system=system)
    tester.start(input_overlays.all_keys_overlay(["W"], False),
                 settings or {"keys": ["W"], "controller": False, "position": "top-left", "scale": 1.0,
                              "opacity": 1.0})
    root.update()
    return tester


def test_spots_are_centres_in_screen_fractions_kept_on_the_screen():
    assert input_overlay_test.spot_of((1000, 500), (100, 50), 0.5, 0.5) == (450, 225)
    assert input_overlay_test.spot_of((1000, 500), (100, 50), 0.0, 1.0) == (0, 450)  # kept on it
    assert input_overlay_test.centre_of((1000, 500), (100, 50), 450, 225) == (0.5, 0.5)
    assert input_overlay_test.centre_of((1000, 500), (100, 50), -500, 900) == (0.0, 1.0)


def test_dragging_it_moves_it_and_says_where(root):
    tester = _tester(root)
    moved = []
    tester.on_moved = lambda x, y: moved.append((x, y))
    left, top = tester.window.winfo_x(), tester.window.winfo_y()
    tester.press(left + 5, top + 5)
    tester.drag(left + 7, top + 6)  # a few pixels: still a click
    assert tester._moved_to is None
    tester.drag(left + 205, top + 105)
    assert tester._moved_to == (left + 200, top + 100)
    tester.release(left + 205, top + 105)
    assert tester.running and len(moved) == 1  # a drag doesn't stop it
    size = (tester.window.winfo_width(), tester.window.winfo_height())
    assert moved[0] == input_overlay_test.centre_of(tester._screen(), size, left + 200, top + 100)
    tester.stop()


def test_it_goes_to_settings_spot_when_theres_one(root):
    tester = _tester(root, {"keys": ["W"], "controller": False, "position": "top-left", "x": 0.5, "y": 0.5,
                            "scale": 1.0, "opacity": 1.0})
    size = (tester.window.winfo_reqwidth(), tester.window.winfo_reqheight())
    assert tester._spot(size) == input_overlay_test.spot_of(tester._screen(), size, 0.5, 0.5)
    tester.stop()


def test_windows_presses_on_it_come_from_watching_the_mouse(root):
    tester = _tester(root)
    stopped, moved = [], []
    tester.on_stop, tester.on_moved = lambda: stopped.append(1), lambda x, y: moved.append((x, y))
    left, top = tester.window.winfo_rootx(), tester.window.winfo_rooty()
    tester._mouse_down = False
    tester._watch_mouse(True, left - 50, top - 50)  # down outside it: nothing
    tester._watch_mouse(False, left - 50, top - 50)
    assert tester._grab is None and tester.running
    tester._watch_mouse(True, left + 2, top + 2)
    tester._watch_mouse(True, left + 100, top + 80)
    tester._watch_mouse(False, left + 100, top + 80)
    assert tester.running and len(moved) == 1
    left, top = tester.window.winfo_rootx(), tester.window.winfo_rooty()
    root.update()
    left, top = tester.window.winfo_rootx(), tester.window.winfo_rooty()
    tester._watch_mouse(True, left + 2, top + 2)
    tester._watch_mouse(False, left + 2, top + 2)  # a click
    assert not tester.running and stopped == [1]


def test_a_tap_or_wheel_tick_flashes(root):
    assert input_overlay_test.taps([("key", "WheelUp", True, 0.1), ("key", "WheelUp", False, 0.0),
                                    ("key", "W", True), ("button", "A", False)]) == {("key", "WheelUp")}
    backend = FakeBackend()
    tester = input_overlay_test.OverlayTest(root, backends=lambda s: [backend], system="linux")
    tester.start(input_overlays.all_keys_overlay(["WheelUp"], False),
                 {"keys": ["WheelUp"], "controller": False, "position": "top-left", "scale": 1.0, "opacity": 1.0})
    backend.queue += [("key", "WheelUp", True, 0.1), ("key", "WheelUp", False, 0.0)]
    end = time.monotonic() + 1
    while not tester.flashes and time.monotonic() < end:
        root.update()
        time.sleep(0.005)
    assert "WheelUp" in tester.shown_state()["keys"] and not tester.state["keys"]  # lit, not held
    end = time.monotonic() + 1
    while tester.flashes and time.monotonic() < end:
        root.update()
        time.sleep(0.01)
    assert not tester.flashes and not tester.shown_state()["keys"]
    tester.stop()
