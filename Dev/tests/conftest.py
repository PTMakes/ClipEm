import base64
import gc
import json
import os
import shutil
import subprocess
import sys
import time

import pytest

DEV_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_SHARED_DIR = os.path.join(os.path.dirname(DEV_DIR), "App", "App", "Shared")
INSTALLER_DIR = os.path.join(APP_SHARED_DIR, "Installer")
APP_INSTALLER_DIR = INSTALLER_DIR
TRAY_WIDGET_DIR = os.path.join(APP_SHARED_DIR, "tray-widget")
SCRIPTS_DIR = os.path.join(APP_SHARED_DIR, "Scripts")
sys.path.insert(0, DEV_DIR)
sys.path.insert(0, os.path.join(DEV_DIR, "release"))
sys.path.insert(0, INSTALLER_DIR)


class SigningKey:
    """A throwaway Ed25519 key made with openssl - what release_common.py
    signs releases with - standing in for the real release key."""

    def __init__(self, directory):
        self.private_pem = os.path.join(directory, "test-signing-key.pem")
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "ed25519", "-out", self.private_pem],
            check=True, capture_output=True,
        )
        der = subprocess.run(
            ["openssl", "pkey", "-in", self.private_pem, "-pubout", "-outform", "DER"],
            check=True, capture_output=True,
        ).stdout
        self.public_raw = der[-32:]
        self.public_b64 = base64.b64encode(self.public_raw).decode("ascii")
        self._dir = directory

    def sign(self, data: bytes) -> str:
        """Base64 signature, as release_common.sign_file writes to .sig files."""
        msg = os.path.join(self._dir, "msg.bin")
        sig = os.path.join(self._dir, "sig.bin")
        with open(msg, "wb") as f:
            f.write(data)
        subprocess.run(
            ["openssl", "pkeyutl", "-sign", "-inkey", self.private_pem, "-rawin", "-in", msg, "-out", sig],
            check=True, capture_output=True,
        )
        with open(sig, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")


def has_display():
    """Whether Tk can open a window here. Windows always has its desktop;
    DISPLAY and WAYLAND_DISPLAY mean nothing there."""
    return sys.platform == "win32" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def can_link(folder):
    """Whether symlinks can be made here (on Windows they need an elevated
    process or Developer Mode, which test-windows.sh's run has)."""
    link = os.path.join(folder, "probe-link")
    try:
        os.symlink(folder, link, target_is_directory=True)
    except OSError:
        return False
    os.rmdir(link) if sys.platform == "win32" else os.remove(link)
    return True


def fake_program(folder, name, stderr, code=1):
    """A program that writes stderr and exits with code; returns its path."""
    path = os.path.join(str(folder), name)
    if sys.platform == "win32":
        path += ".cmd"
        with open(path, "w") as f:
            f.write(f"@echo {stderr} 1>&2\n@exit /b {code}\n")
        return path
    with open(path, "w") as f:
        f.write(f"#!/bin/sh\necho {stderr} >&2\nexit {code}\n")
    os.chmod(path, 0o755)
    return path


def show_window(root, size=None):
    """Puts root on screen, at size if given, and waits for it to get there.

    The window manager does this in its own time, so one update() isn't enough:
    until then nothing's viewable and nothing has its real size."""
    root.deiconify()
    if size:
        root.geometry(f"{size[0]}x{size[1]}")
    deadline = time.monotonic() + 10
    while not root.winfo_viewable() and time.monotonic() < deadline:
        root.update()
        time.sleep(0.01)
    assert root.winfo_viewable(), "the window manager never showed the window"
    # It can refuse a size (a smaller screen, say), so this one isn't a failure.
    deadline = time.monotonic() + 2
    while size and (root.winfo_width(), root.winfo_height()) != tuple(size) and time.monotonic() < deadline:
        root.update()
        time.sleep(0.01)
    root.update()


@pytest.fixture(autouse=True)
def tk_garbage_stays_on_the_main_thread():
    """Tk objects must be freed on the thread that made them: on Windows a
    leftover one collected on a test's worker thread aborts the whole run."""
    yield
    if "tkinter" in sys.modules:
        gc.collect()


@pytest.fixture(autouse=True)
def active_app_file(tmp_path, monkeypatch):
    """Clip names' game or app, which the tray publishes - never the real one."""
    sys.path.insert(0, SCRIPTS_DIR)
    import clip_claim
    import clip_naming

    monkeypatch.setattr(clip_naming, "ACTIVE_APP_PATH", str(tmp_path / "cache" / "active_app.json"))
    # Who finishes each saved clip (tray or OBS script) - never the real claims.
    monkeypatch.setattr(clip_claim, "CLAIMS_DIR", str(tmp_path / "cache" / "clip_claims"))
    monkeypatch.setattr(clip_claim, "STATUS_DIR", str(tmp_path / "cache" / "clip_status"))


@pytest.fixture(autouse=True)
def no_key_helper_here(monkeypatch):
    """The input overlay's real key helper may be installed on this PC: Settings
    must never offer to remove it in a test (that waits for an answer, and
    "Yes" would do it)."""
    if "settings_dialog" in sys.modules:
        monkeypatch.setattr(sys.modules["settings_dialog"], "key_helper_installed", lambda: False)


@pytest.fixture
def tk_root():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


@pytest.fixture
def links(tmp_path):
    if not can_link(str(tmp_path)):
        pytest.skip("this process can't make symlinks")


@pytest.fixture(scope="session")
def signing_key(tmp_path_factory):
    if not shutil.which("openssl"):
        pytest.skip("needs openssl")
    try:
        return SigningKey(str(tmp_path_factory.mktemp("signing")))
    except subprocess.CalledProcessError:
        pytest.skip("needs openssl 3.0+ (Ed25519 raw signing)")


@pytest.fixture
def fake_obs_config(tmp_path, monkeypatch):
    """Points obs_config at a minimal basic.ini, obs-websocket config and
    scene collection in tmp_path."""
    import obs_config

    basic_ini = tmp_path / "basic.ini"
    basic_ini.write_text("[General]\nName=DefaultPTM\n\n[Hotkeys]\nReplayBuffer={}\n")
    ws_config = tmp_path / "config.json"
    ws_config.write_text(json.dumps({"server_port": 4455, "server_password": "old-password-123"}))
    scenes = tmp_path / "scenes.json"
    scenes.write_text(json.dumps({"modules": {"scripts-tool": [
        {"path": "/x/stuck_output_check.py", "settings": {"stuck_check_enabled": True}},
    ]}}))
    monkeypatch.setattr(obs_config, "BASIC_INI", str(basic_ini))
    monkeypatch.setattr(obs_config, "OBS_WEBSOCKET_CONFIG_PATH", str(ws_config))
    monkeypatch.setattr(obs_config, "SCENE_COLLECTION_JSON", str(scenes))
    monkeypatch.setattr(obs_config, "PENDING_OBS_SETTINGS_PATH", str(tmp_path / "pending.json"))
    monkeypatch.setattr(obs_config.clipem_common, "RUN_CONFIG_PATH", str(tmp_path / "run_config.json"))
    return tmp_path


def float_wav_bytes(tag, typecode, bits, samples, channels=1):
    """A float WAV (tag 3, or 0xFFFE with a float SubFormat), which the
    wave module can't write."""
    import array
    import struct

    block = channels * bits // 8
    fmt = struct.pack("<HHIIHH", tag, channels, 8000, 8000 * block, block, bits)
    if tag == 0xFFFE:
        fmt += struct.pack("<HHI", 22, bits, 0) + struct.pack("<H", 3) + bytes(14)
    data = array.array(typecode, samples).tobytes()
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


# Run in parallel (pytest-xdist, --dist loadgroup - Dev/test-windows.sh), each
# file stays on one worker. These share the desktop - windows taking the
# focus, the clipboard, the speakers - or the install, the registry and
# ClipEm's single-instance lock, so they take turns on one worker. The editor
# page's own browser window gets a worker of its own: it's the slowest file.
SERIAL_GROUPS = {
    "test_editor_page.py": "editor",
    **dict.fromkeys((
        "test_app_window.py", "test_bug_report.py", "test_file_manager.py", "test_input_overlay_test.py", "test_clip_naming.py", "test_clip_notice.py",
        "test_file_clipboard.py", "test_input_overlay_editor.py", "test_input_privacy.py", "test_notice_player.py",
        "test_obs_scripts.py", "test_obs_settings_sync.py", "test_popups.py", "test_settings_dialog.py",
        "test_clip_sound_windows.py", "test_autostart.py", "test_instance_lock.py", "test_run.py",
        "test_reinstall.py", "test_apply_update.py", "test_updater.py",
    ), "desktop"),
}


def pytest_collection_modifyitems(config, items):
    if not config.pluginmanager.hasplugin("xdist"):
        return
    for item in items:
        item.add_marker(pytest.mark.xdist_group(SERIAL_GROUPS.get(item.path.name, item.path.name)))
