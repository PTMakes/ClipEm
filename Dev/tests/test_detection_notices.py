"""The problem-check alerts (tray-widget/detection_notices.py and
detection_notice.py): one window at a time, Silence for a while or for good."""

import io
import sys

from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import detection_notice  # noqa: E402
import detection_notices  # noqa: E402


class FakeProc:
    def __init__(self, cmd):
        self.cmd = cmd
        self.stdin = io.StringIO()
        self.lines = []
        self.running = True

    @property
    def stdout(self):
        return iter(self.lines)

    def poll(self):
        return None if self.running else 0

    def wait(self):
        self.running = False
        return 0

    def terminate(self):
        self.running = False


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _notices(tmp_path, monkeypatch, fail_popen=False):
    monkeypatch.setattr(detection_notices, "LOG_DIR", str(tmp_path / "logs"))
    followers = []  # the windows' stdout readers - run by hand, as the window "closes"
    monkeypatch.setattr(detection_notices.threading, "Thread",
                        lambda target, args, daemon: type("T", (), {"start": lambda self: followers.append(
                            lambda: target(*args))})())
    procs, fallback, config = [], [], {"mic_check_enabled": True}

    def popen(cmd, **_kwargs):
        if fail_popen:
            raise OSError("no Tk")
        procs.append(FakeProc(cmd))
        return procs[-1]

    clock = Clock()
    notices = detection_notices.DetectionNotices(
        fallback.append, popen=popen, python="py", script="detection_notice.py", clock=clock,
        load_config=lambda: dict(config), save_config=config.update)
    return notices, procs, followers, fallback, config, clock


def _message(proc):
    return proc.cmd[proc.cmd.index("--message") + 1]


def test_an_alert_opens_the_window_with_its_check_title_and_message(tmp_path, monkeypatch):
    notices, procs, _f, fallback, _c, _clock = _notices(tmp_path, monkeypatch)
    notices.notifier("audio")("No desktop audio in clips")
    cmd = procs[0].cmd
    assert cmd[:2] == ["py", "detection_notice.py"]
    assert cmd[cmd.index("--title") + 1] == "Audio device problem"
    assert _message(procs[0]) == "No desktop audio in clips" and not fallback


def test_another_checks_alert_waits_for_the_open_window(tmp_path, monkeypatch):
    notices, procs, followers, _fb, _c, _clock = _notices(tmp_path, monkeypatch)
    notices.notify("audio", "mic")
    notices.notify("disk", "low on space")
    assert len(procs) == 1
    followers[0]()  # the first window closed
    assert len(procs) == 2 and _message(procs[1]) == "low on space"


def test_a_newer_alert_of_the_same_check_replaces_the_open_one(tmp_path, monkeypatch):
    notices, procs, followers, _fb, _c, _clock = _notices(tmp_path, monkeypatch)
    notices.notify("audio", "first")
    notices.notify("audio", "second")
    assert procs[0].stdin.getvalue() == "replace\n"
    followers[0]()
    assert _message(procs[1]) == "second"


def test_silence_for_minutes_drops_that_checks_alerts_until_then(tmp_path, monkeypatch):
    notices, procs, followers, _fb, config, clock = _notices(tmp_path, monkeypatch)
    notices.notify("audio", "first")
    procs[0].lines = ["silence minutes 30\n"]
    followers[0]()
    notices.notify("audio", "silenced")
    notices.notify("disk", "another check still shows")
    assert [_message(p) for p in procs] == ["first", "another check still shows"]
    clock.now += 30 * 60
    followers[1]()
    notices.notify("audio", "back")
    assert _message(procs[-1]) == "back" and config["mic_check_enabled"] is True


def test_silence_forever_turns_the_checks_setting_off(tmp_path, monkeypatch):
    notices, procs, followers, _fb, config, _clock = _notices(tmp_path, monkeypatch)
    notices.notify("audio", "first")
    procs[0].lines = ["silence forever\n"]
    followers[0]()
    assert config["mic_check_enabled"] is False


def test_without_a_window_it_falls_back_to_a_notification(tmp_path, monkeypatch):
    notices, _p, _f, fallback, _c, _clock = _notices(tmp_path, monkeypatch, fail_popen=True)
    notices.notify("stuck", "The screen capture hasn't changed")
    assert fallback == ["The screen capture hasn't changed"]


def test_every_check_has_a_setting_and_a_title():
    assert set(detection_notices.CHECKS) == {"stuck", "black", "disk", "audio"}
    assert detection_notices.CHECKS["audio"][0] == "mic_check_enabled"


def test_the_window_reads_its_arguments():
    args = detection_notice.args_from(["--title", "Disk space problem", "--message", "Low", "--seconds", "1"])
    assert args["title"] == "Disk space problem" and args["message"] == "Low"
    assert args["seconds"] == detection_notice.MIN_SECONDS
    assert [spec for _label, spec in detection_notice.SILENCE_CHOICES][-1] == "forever"


PICKER_SPEC = {"kind": "mic", "current": {"value": "usb", "label": "USB Headset"},
               "suggested": {"value": "default", "label": "Default"},
               "items": [{"value": "default", "label": "Default"}, {"value": "usb", "label": "USB Headset"}]}


def test_an_alert_with_a_device_picker_passes_it_to_the_window(tmp_path, monkeypatch):
    notices, procs, _f, _fb, _c, _clock = _notices(tmp_path, monkeypatch)
    notices.notifier("audio")("No sound", {"spec": PICKER_SPEC, "on_pick": lambda value: None})
    cmd = procs[0].cmd
    assert detection_notice.picker_from(cmd[cmd.index("--picker") + 1]) == PICKER_SPEC


def test_the_device_picked_in_the_window_goes_to_the_check(tmp_path, monkeypatch):
    notices, procs, followers, _fb, _c, _clock = _notices(tmp_path, monkeypatch)
    picked = []
    notices.notify("audio", "No sound", {"spec": PICKER_SPEC, "on_pick": picked.append})
    procs[0].lines = ["device alsa_input.usb-Blue Yeti 00\n"]
    followers[0]()
    assert picked == ["alsa_input.usb-Blue Yeti 00"]


def test_an_alert_without_a_picker_has_no_picker_argument(tmp_path, monkeypatch):
    notices, procs, _f, _fb, _c, _clock = _notices(tmp_path, monkeypatch)
    notices.notify("disk", "low on space")
    assert "--picker" not in procs[0].cmd


def test_the_window_reads_a_picker_and_drops_a_broken_one():
    args = detection_notice.args_from(["--message", "x", "--picker", '{"kind": "mic", "items": [{"value": "a"}],'
                                       ' "current": {"value": "a", "label": "A"}, "suggested": {"value": "a"}}'])
    assert args["picker"]["items"] == [{"value": "a", "label": "a"}]
    assert args["picker"]["suggested"] is None  # the current one isn't a suggestion
    assert detection_notice.args_from(["--message", "x", "--picker", "not json"])["picker"] is None
    assert detection_notice.args_from(["--message", "x", "--picker", '{"items": []}'])["picker"] is None
