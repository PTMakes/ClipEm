"""The Linux key helper (Dev/input-helper/main.c), its setup script and
tray-widget/input_helper.py - and the input overlay's LinuxKeys restarting it."""

import os
import shutil
import subprocess
import sys
import types

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "App", "App", "Shared", "tray-widget"))

import input_capture  # noqa: E402
import input_helper  # noqa: E402

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")


def test_the_setup_script_is_valid_bash():
    assert subprocess.run(["bash", "-n", input_helper.SETUP_SCRIPT]).returncode == 0


@linux_only
def test_the_setup_script_refuses_without_root():
    if os.getuid() == 0:
        pytest.skip("running as root")
    result = subprocess.run(["bash", input_helper.SETUP_SCRIPT, "remove"], capture_output=True, text=True)
    assert result.returncode == 1 and "root" in result.stderr


class _Stat:
    def __init__(self, uid=0, gid=0, mode=0o102750):
        self.st_uid, self.st_gid, self.st_mode = uid, gid, mode


@linux_only
def test_helper_state(monkeypatch):
    monkeypatch.setattr(input_helper.grp, "getgrgid", lambda gid: types.SimpleNamespace(
        gr_name="clipem-input" if gid == 5 else "root"))
    assert input_helper.helper_state(stat=lambda p: _Stat(0, 5)) == "ok"
    assert "should be" in input_helper.helper_state(stat=lambda p: _Stat(1000, 5))
    assert "should be" in input_helper.helper_state(stat=lambda p: _Stat(0, 0))
    assert "should be" in input_helper.helper_state(stat=lambda p: _Stat(0, 5, 0o100755))  # not setgid
    assert "should be" in input_helper.helper_state(stat=lambda p: _Stat(0, 5, 0o102755))  # any user may run it
    assert "should be" in input_helper.helper_state(stat=lambda p: _Stat(0, 5, 0o102777))  # anyone may write it

    def missing(_path):
        raise FileNotFoundError

    assert input_helper.helper_state(stat=missing) == "missing"


@linux_only
def test_allow_state(tmp_path, monkeypatch):
    path = tmp_path / "keys.allow"
    assert input_helper.allow_state(["W"], str(path)) == "missing"
    path.write_text(input_capture.allow_file_text(["W", "A"]))
    real_stat = os.stat
    monkeypatch.setattr(input_helper.os, "stat", lambda p: types.SimpleNamespace(
        st_uid=0, st_mode=real_stat(p).st_mode & ~0o022))
    assert input_helper.allow_state(["A", "W"], str(path)) == "ok"
    assert input_helper.allow_state(["W"], str(path)) == "differs"
    monkeypatch.setattr(input_helper.os, "stat", lambda p: types.SimpleNamespace(st_uid=1000, st_mode=0o100644))
    assert input_helper.allow_state(["A", "W"], str(path)) == "others can change it"


def test_needs_setup():
    good = {"helper": "ok", "allow": "ok", "rule": True, "same_as_shipped": True}
    assert input_helper.needs_setup(["W"], good) is None
    assert input_helper.needs_setup(["W"], dict(good, allow="differs")) == "allow"
    assert input_helper.needs_setup(["W"], dict(good, helper="missing")) == "install"
    assert input_helper.needs_setup(["W"], dict(good, rule=False)) == "install"
    assert input_helper.needs_setup(["W"], dict(good, same_as_shipped=False)) == "install"  # not ClipEm's


def test_setup_runs_the_script_through_pkexec_with_the_allow_list(tmp_path, monkeypatch):
    shipped = tmp_path / "clipem-keys"
    shipped.write_bytes(b"\x7fELF")
    monkeypatch.setattr(input_helper, "SHIPPED_HELPER", str(shipped))
    seen = []

    def run(cmd, **_kwargs):
        seen.append(cmd)
        with open(cmd[-1], encoding="ascii") as f:
            seen.append(f.read())
        return types.SimpleNamespace(returncode=0, stderr="")

    input_helper.setup(["W", "Space"], run=run, which=lambda name: f"/usr/bin/{name}")
    assert seen[0][:5] == ["/usr/bin/pkexec", "/bin/bash", input_helper.SETUP_SCRIPT, "install", str(shipped)]
    assert seen[1] == input_capture.allow_file_text(["W", "Space"])
    assert not os.path.exists(seen[0][-1])  # the temporary list is gone
    input_helper.setup(["W"], how="allow", run=run, which=lambda name: f"/usr/bin/{name}")
    assert seen[2][3] == "allow"


def test_setup_errors_say_what_happened(tmp_path, monkeypatch):
    shipped = tmp_path / "clipem-keys"
    shipped.write_bytes(b"x")
    monkeypatch.setattr(input_helper, "SHIPPED_HELPER", str(shipped))
    which = lambda name: f"/usr/bin/{name}"  # noqa: E731
    dismissed = lambda *a, **k: types.SimpleNamespace(returncode=126, stderr="")  # noqa: E731
    with pytest.raises(input_helper.SetupError, match="password"):
        input_helper.setup(["W"], run=dismissed, which=which)
    failed = lambda *a, **k: types.SimpleNamespace(returncode=1, stderr="clipem-input-setup: setfacl is needed")  # noqa: E731
    with pytest.raises(input_helper.SetupError, match="setfacl"):
        input_helper.setup(["W"], run=failed, which=which)
    with pytest.raises(input_helper.SetupError, match="pkexec"):
        input_helper.setup(["W"], run=failed, which=lambda name: None)
    monkeypatch.setattr(input_helper, "SHIPPED_HELPER", str(tmp_path / "none"))
    with pytest.raises(input_helper.SetupError, match="no clipem-keys"):
        input_helper.setup(["W"], run=failed, which=which)


@linux_only
def test_device_acls_lists_the_extra_entries(monkeypatch):
    monkeypatch.setattr(input_helper.os, "listdir", lambda d: ["event3", "mouse0", "event1"])
    out = "user::rw-\nuser:pt:r--\ngroup::rw-\ngroup:clipem-input:r--\nmask::rw-\nother::---\n"
    calls = []

    def run(cmd, **_k):
        calls.append(cmd[-1])
        return types.SimpleNamespace(stdout=out)

    found = input_helper.device_acls(run=run, which=lambda n: "/usr/bin/getfacl")
    assert calls == ["/dev/input/event1", "/dev/input/event3"]
    assert found["/dev/input/event1"] == ["user:pt:r--", "group:clipem-input:r--"]


# ---------------------------------------------------------------------------
# LinuxKeys and the helper process
# ---------------------------------------------------------------------------


class _Proc:
    def __init__(self, lines, code=None):
        self.stdout = iter(lines)
        self.code = code

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15


def test_linux_keys_start_the_helper_again_after_a_device_is_plugged_in(tmp_path):
    helper = tmp_path / "clipem-keys"
    helper.write_text("")
    helper.chmod(0o755)
    procs = [_Proc(["d 17\n"]), _Proc([])]
    started = []

    def popen(cmd, **_k):
        started.append(cmd)
        return procs[len(started) - 1]

    keys = input_capture.LinuxKeys(["W"], helper=str(helper), popen=popen)
    import time

    time.sleep(0.05)
    assert [c[:3] for c in keys.poll()] == [("key", "W", True)]
    procs[0].code = input_capture.HELPER_REPLUG_EXIT
    assert keys.poll() == [("key", "W", False)]  # let go: the new one doesn't know it's held
    assert len(started) == 2 and keys.available


def test_linux_keys_slow_down_restarting_a_helper_that_keeps_stopping(tmp_path):
    helper = tmp_path / "clipem-keys"
    helper.write_text("")
    helper.chmod(0o755)
    started = []
    now = [100.0]

    def popen(cmd, **_k):
        started.append(cmd)
        return _Proc([], code=input_capture.HELPER_REPLUG_EXIT)

    keys = input_capture.LinuxKeys(["W"], helper=str(helper), popen=popen, allow_path=str(tmp_path / "allow"),
                                   clock=lambda: now[0])
    for _ in range(20):
        keys.poll()
    assert len(started) == 1 + input_capture.HELPER_RESTARTS_A_MINUTE and not keys.available
    now[0] += input_capture.HELPER_RETRY_SECONDS  # never given up on: tried again, just not as often
    keys.poll()
    assert len(started) == 2 + input_capture.HELPER_RESTARTS_A_MINUTE


def test_a_helper_set_up_after_recording_started_is_picked_up(tmp_path):
    # Settings turns recording on, then sets the helper up (asking for the
    # password): the tray had already started with no helper to run.
    helper = tmp_path / "clipem-keys"
    started = []
    now = [100.0]

    def popen(cmd, **_k):
        started.append(cmd)
        return _Proc(["d 17\n"])

    keys = input_capture.LinuxKeys(["W"], helper=str(helper), popen=popen, allow_path=str(tmp_path / "allow"),
                                   clock=lambda: now[0])
    assert keys.poll() == [] and not started and not keys.available
    helper.write_text("")
    helper.chmod(0o755)
    keys.poll()
    assert not started  # not looked for on every poll
    now[0] += input_capture.HELPER_RETRY_SECONDS
    keys.poll()
    assert len(started) == 1 and keys.available


def test_a_helper_that_refused_to_run_is_tried_again_later(tmp_path):
    helper = tmp_path / "clipem-keys"
    helper.write_text("")
    helper.chmod(0o755)
    procs = [_Proc([], code=2), _Proc([])]
    started = []
    now = [100.0]

    def popen(cmd, **_k):
        started.append(cmd)
        return procs[len(started) - 1]

    keys = input_capture.LinuxKeys(["W"], helper=str(helper), popen=popen, allow_path=str(tmp_path / "allow"),
                                   clock=lambda: now[0])
    keys.poll()
    assert len(started) == 1
    now[0] += input_capture.HELPER_RETRY_SECONDS
    keys.poll()
    assert len(started) == 2 and keys.available


def test_a_new_allow_list_restarts_the_helper(tmp_path):
    helper = tmp_path / "clipem-keys"
    helper.write_text("")
    helper.chmod(0o755)
    allow = tmp_path / "keys.allow"
    allow.write_text("17\n")
    procs = [_Proc(["d 17\n"]), _Proc([])]
    started = []

    def popen(cmd, **_k):
        started.append(cmd)
        return procs[len(started) - 1]

    keys = input_capture.LinuxKeys(["W", "A"], helper=str(helper), popen=popen, allow_path=str(allow))
    import time

    time.sleep(0.05)
    assert [c[:3] for c in keys.poll()] == [("key", "W", True)] and len(started) == 1
    allow.write_text("17\n30\n")  # Settings allowed A: the running helper doesn't know
    assert keys.poll() == [("key", "W", False)]
    assert len(started) == 2 and procs[0].code == -15 and keys.available


# ---------------------------------------------------------------------------
# The helper itself
# ---------------------------------------------------------------------------

CC = shutil.which("gcc") or shutil.which("cc")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    if not (CC and sys.platform.startswith("linux")):
        pytest.skip("needs Linux and a C compiler")
    out = tmp_path_factory.mktemp("helper")
    script = os.path.join(ROOT, "Dev", "build", "build-input-helper.sh")
    result = subprocess.run(["bash", script, str(out)], capture_output=True, text=True)
    if result.returncode != 0 and "static" in result.stderr:
        pytest.skip("no static C library here")
    assert result.returncode == 0, result.stderr
    return out / "clipem-keys"


def test_the_helper_builds_reproducibly(built, tmp_path):
    script = os.path.join(ROOT, "Dev", "build", "build-input-helper.sh")
    subprocess.run(["bash", script, str(tmp_path)], check=True, capture_output=True)
    assert (tmp_path / "clipem-keys").read_bytes() == built.read_bytes()


def test_the_helper_has_no_paths_or_build_ids_in_it(built):
    data = built.read_bytes()
    assert os.path.abspath(ROOT).encode() not in data
    assert b".note.gnu.build-id" not in data


def test_the_helper_refuses_without_a_root_owned_allow_list(built):
    if os.path.exists(input_capture.ALLOW_PATH):
        pytest.skip("this machine has the helper set up")
    result = subprocess.run([str(built)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 2 and result.stdout == ""


def test_removing_says_it_wasnt_removed_when_the_password_isnt_given():
    which = lambda name: f"/usr/bin/{name}"  # noqa: E731
    calls = []

    def run(cmd, **_k):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=126, stderr="")

    with pytest.raises(input_helper.SetupError, match="Not removed - the password"):
        input_helper.remove(run=run, which=which)
    assert calls[0][3:] == ["remove"]
