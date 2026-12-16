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
                                            system="linux")  # Tk's own click; Windows' is in windows_clicked_in
    tester.start(input_overlays.all_keys_overlay(["W"], False),
                 {"keys": ["W"], "controller": False, "position": "top-left", "scale": 1.0, "opacity": 1.0})
    root.update()
    tester.picture.event_generate("<Button-1>")
    assert not tester.running and stopped == [1]
