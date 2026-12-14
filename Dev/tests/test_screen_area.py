"""Where corner windows go (tray-widget/screen_area.py): on the primary
monitor, never the whole desktop's bounding box."""

import subprocess
import sys

from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import screen_area  # noqa: E402

LISTED = """Monitors: 2
 0: +*DP-1 2560/597x1440/336+0+0  DP-1
 1: +HDMI-A-1 1920/527x1200/296+2560+0  HDMI-A-1
"""
LEFT = (0, 0, 2560, 1440, True)
RIGHT = (2560, 0, 1920, 1200, False)


class FakeRoot:
    def __init__(self, pointer=(0, 0), screen=(4480, 1440)):
        self.pointer, self.screen = pointer, screen

    def winfo_pointerxy(self):
        return self.pointer

    def winfo_screenwidth(self):
        return self.screen[0]

    def winfo_screenheight(self):
        return self.screen[1]


def test_xrandrs_list_is_read():
    assert screen_area.parse_listmonitors(LISTED) == [LEFT, RIGHT]
    assert screen_area.parse_listmonitors(" 0: +HDMI-1 800/1x600/1+-800+-10  HDMI-1") == [(-800, -10, 800, 600, False)]
    assert screen_area.parse_listmonitors("nonsense\n") == []


def test_without_xrandr_there_are_no_monitors():
    assert screen_area.listed_monitors(which=lambda _name: None) == []

    def fails(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("xrandr", 5)

    assert screen_area.listed_monitors(run=fails, which=lambda _name: "/usr/bin/xrandr") == []


def test_the_primary_monitor_wins_then_the_pointers():
    assert screen_area.pick_monitor([RIGHT, LEFT], pointer=(3000, 10)) == LEFT
    plain_left, plain_right = LEFT[:4] + (False,), RIGHT
    assert screen_area.pick_monitor([plain_left, plain_right], pointer=(3000, 10)) == plain_right
    assert screen_area.pick_monitor([plain_left, plain_right], pointer=(9999, 9999)) == plain_left
    assert screen_area.pick_monitor([plain_left, plain_right]) == plain_left
    assert screen_area.pick_monitor([]) is None


def test_on_linux_the_area_is_the_monitor_less_the_taskbar():
    # The right monitor is shorter than the desktop: placing on the desktop's
    # height put the clip window's buttons below the bottom of it.
    area = screen_area.work_area(FakeRoot(pointer=(3000, 10)), system="linux", monitors=[LEFT[:4] + (False,), RIGHT])
    assert area == (2560, 0, 4480, 1200 - screen_area.LINUX_TASKBAR)
    doubled = screen_area.work_area(FakeRoot(), px=lambda n: 2 * n, system="linux", monitors=[LEFT])
    assert doubled == (0, 0, 2560, 1440 - 2 * screen_area.LINUX_TASKBAR)


def test_with_no_monitors_known_its_the_whole_screen():
    area = screen_area.work_area(FakeRoot(screen=(1920, 1080)), system="linux", monitors=[])
    assert area == (0, 0, 1920, 1080 - screen_area.LINUX_TASKBAR)
    assert screen_area.work_area(FakeRoot(screen=(1920, 1080)), system="darwin")[2:] == (1920, 1080 - 48)
