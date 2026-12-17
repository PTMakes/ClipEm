"""Settings > Input Overlay (tray-widget/input_overlay_form.py) and its "i"
(tray-widget/input_privacy.py): the form's settings, and the check of the
installed files against the signed release."""

import base64
import hashlib
import json
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SHARED = os.path.join(HERE, "..", "..", "App", "App", "Shared")
sys.path.insert(0, os.path.join(SHARED, "tray-widget"))
sys.path.insert(1, os.path.join(SHARED, "Installer"))

import input_capture  # noqa: E402
import input_overlay_form  # noqa: E402
import input_privacy  # noqa: E402

# ---------------------------------------------------------------------------
# The release check
# ---------------------------------------------------------------------------


def test_release_urls_are_the_installed_versions_not_the_newest():
    assert input_privacy.release_urls("PTMakes/ClipEm", "1.5.3") == (
        "https://github.com/PTMakes/ClipEm/releases/download/v1.5.3/checksums.json",
        "https://github.com/PTMakes/ClipEm/releases/download/v1.5.3/checksums.json.sig")
    assert input_privacy.source_url("PTMakes/ClipEm", "1.5.3", "Dev/input-helper/main.c") == (
        "https://github.com/PTMakes/ClipEm/blob/v1.5.3/Dev/input-helper/main.c")
    assert "/blob/main/" in input_privacy.source_url("o/r", "1.6.0-dev.2", "x", dev=True)


@pytest.mark.parametrize("local, shipped, released, checked, expected", [
    ("a", "a", "a", True, input_privacy.MATCH),
    ("a", "a", None, False, input_privacy.MATCH),
    ("a", "b", "a", True, input_privacy.DIFFERS),  # changed since it shipped
    ("a", "a", "b", True, input_privacy.DIFFERS),  # the release says otherwise
    ("a", "a", None, True, input_privacy.DIFFERS),  # the release doesn't have it
    (None, "a", "a", True, input_privacy.MISSING),
    ("a", None, None, False, input_privacy.UNCHECKED),
])
def test_each_file_is_checked_against_both(local, shipped, released, checked, expected):
    assert input_privacy.result(local, shipped, released, checked) == expected


def test_local_hashes_and_rows(tmp_path):
    (tmp_path / "tray-widget").mkdir()
    (tmp_path / "tray-widget" / "input_capture.py").write_bytes(b"real")
    digest = hashlib.sha256(b"real").hexdigest()
    names = ["tray-widget/input_capture.py", "tray-widget/gone.py"]
    local = input_privacy.local_hashes(names, str(tmp_path))
    assert local == {"tray-widget/input_capture.py": digest, "tray-widget/gone.py": None}
    tampered = input_privacy.rows(names, local, {"tray-widget/input_capture.py": "0" * 64})
    assert [r[4] for r in tampered] == [input_privacy.DIFFERS, input_privacy.MISSING]


@pytest.fixture(scope="module")
def keypair(tmp_path_factory):
    """An Ed25519 key made with openssl, as the release key is."""
    folder = tmp_path_factory.mktemp("key")
    key = folder / "key.pem"
    try:
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True,
                       capture_output=True)
        public = subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-outform", "DER"], check=True,
                                capture_output=True).stdout[-32:]
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("needs openssl with Ed25519")

    def sign(data):
        path = folder / "data"
        path.write_bytes(data)
        out = subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin", "-in", str(path)],
                             check=True, capture_output=True).stdout
        return base64.b64encode(out)

    return public, sign


def test_a_signed_release_checksums_is_trusted(keypair):
    public, sign = keypair
    data = json.dumps({"tray-widget/input_capture.py": "ab" * 32}).encode()
    reads = {}

    def read_url(url, limit):
        reads[url] = limit
        return sign(data) if url.endswith(".sig") else data

    found = input_privacy.fetch_release_checksums("o/r", "1.5.3", read_url=read_url, public_key=public)
    assert found == {"tray-widget/input_capture.py": "ab" * 32}
    assert set(reads) == set(input_privacy.release_urls("o/r", "1.5.3"))


def test_a_bad_signature_means_no_hash_is_trusted(keypair):
    public, sign = keypair
    data = json.dumps({"tray-widget/input_capture.py": "ab" * 32}).encode()
    forged = json.dumps({"tray-widget/input_capture.py": "cd" * 32}).encode()

    def read_url(url, limit):
        return sign(data) if url.endswith(".sig") else forged

    with pytest.raises(input_privacy.CheckError, match="INVALID"):
        input_privacy.fetch_release_checksums("o/r", "1.5.3", read_url=read_url, public_key=public)
    with pytest.raises(input_privacy.CheckError, match="malformed"):
        input_privacy.verify_release_checksums(data, "not base64!", public)


def test_a_failed_download_says_where_from():
    def read_url(url, limit):
        raise OSError("offline")

    with pytest.raises(input_privacy.CheckError, match="checksums.json.*offline"):
        input_privacy.fetch_release_checksums("o/r", "1.5.3", read_url=read_url, public_key=b"\0" * 32)


def test_the_files_checked_are_shipped(tmp_path):
    shipped = input_privacy.shipped_checksums()
    names = [name for name, _what in input_privacy.files("linux")]
    for name in names:
        if name == "Tools/clipem-keys":
            continue  # built at release time
        assert os.path.isfile(os.path.join(SHARED, *name.split("/"))), name
    assert "tray-widget/tray_widget.py" in shipped  # checksums.json is keyed like the list


def test_the_report_has_every_file_and_the_status():
    table = input_privacy.rows(["a.py"], {"a.py": "1" * 64}, {"a.py": "1" * 64})
    text = input_privacy.report_text("1.5.3", table, [("Recording", "Off", False)], "note")
    assert "ClipEm 1.5.3" in text and "Recording: Off" in text and "a.py | 111" in text and "note" in text


def test_the_input_group_warning(monkeypatch):
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux only")
    import input_helper

    state = {"helper": "ok", "allow": "ok", "rule": True, "shipped": True, "same_as_shipped": True,
             "input_group": True}
    monkeypatch.setattr(input_helper, "status", lambda keys: state)
    monkeypatch.setattr(input_helper, "device_acls", lambda: {"/dev/input/event0": ["group:clipem-input:r--"]})
    lines = input_privacy.live_status(input_capture.normalize_settings({"record": True}), "linux")
    warning = [text for label, text, warn in lines if warn]
    assert len(warning) == 1 and "every program you run can read every key" in warning[0]
    assert ("Devices it can read", "1 of the 1 input devices", False) in lines
    state["input_group"] = False
    assert not any(warn for _l, _t, warn in input_privacy.live_status(
        input_capture.normalize_settings({"record": True}), "linux"))


# ---------------------------------------------------------------------------
# The form
# ---------------------------------------------------------------------------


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


def test_the_form_saves_what_it_shows(tk_root):
    form = input_overlay_form.InputOverlayForm(tk_root, {"record": True, "keys": ["W", "A"], "controller": True})
    value = form.value()
    assert value == {"record": input_overlay_form.supported(), "auto_show": True, "controller": True,
                     "keys": ["W", "A"]}
    form.remove_key("A")
    form.use_selection("moba")
    assert form.value()["keys"] == [k for k in input_capture.KEYS if k in input_capture.QUICK_SELECTIONS["moba"][1]]
    assert form.active_selections() == ["moba", "controller"]  # controllers are on


def test_the_overlays_keys_are_allowed_only_once_said_yes_to(tk_root):
    asked = []
    answer = {"yes": False}
    needs = {"keys": ["W", "Up", "Down"], "pad": True}
    form = input_overlay_form.InputOverlayForm(
        tk_root, {"keys": ["W"]}, confirm=lambda title, text: asked.append(text) or answer["yes"],
        overlay_needs=lambda: (needs["keys"], needs["pad"]))
    assert form.missing_keys() == ["Up", "Down"]
    assert not form.allow_overlay_keys()
    assert form.keys == ["W"] and not form.controller_var.get()  # said no: nothing changed
    assert "Up" in asked[0] and "W," not in asked[0] and "Controllers" in asked[0]  # only what it adds
    answer["yes"] = True
    assert form.allow_overlay_keys()
    assert form.keys == ["W", "Up", "Down"] and form.controller_var.get() and form.missing_keys() == []
    asked.clear()
    assert form.allow_overlay_keys() and not asked  # nothing left to ask about


def test_all_the_keys_fit_the_limit(tk_root):
    form = input_overlay_form.InputOverlayForm(tk_root, {"keys": []})
    form.use_selection("all")
    assert form.keys == list(input_capture.KEYS) and len(form.keys) <= input_capture.MAX_KEYS



def test_quick_selections_are_ticked_when_all_their_keys_are_and_x_clears_them(tk_root):
    changed = []
    form = input_overlay_form.InputOverlayForm(tk_root, {"keys": []}, on_change=lambda: changed.append(1))
    wasd = input_capture.QUICK_SELECTIONS["wasd"][1]
    form.allow(wasd)  # chosen key by key, as good as ticking it
    form.use_selection("moba")
    assert form.active_selections() == ["wasd", "moba"]  # several at once
    form.clear_selection("wasd")  # its X: every one of its keys goes, shared ones too
    assert not set(wasd) & set(form.keys) and form.active_selections() == []
    assert changed  # the editor's preset hears of it


def test_choose_keys_ticks_what_is_allowed_and_closes_when_clicked_away(tk_root):
    form = input_overlay_form.InputOverlayForm(tk_root, {"keys": ["W"]})
    form.pack()
    tk_root.update()
    form.toggle_chooser()
    chooser = form.chooser
    tk_root.update()
    assert chooser.open and chooser.key_vars["W"].get() and not chooser.key_vars["Q"].get()
    assert not chooser.quick_vars["all"].get()
    chooser.key_vars["Q"].set(True)
    chooser._key_ticked("Q")
    assert form.keys == ["Q", "W"]
    chooser.quick_vars["all"].set(True)
    chooser._quick_ticked("all")
    assert form.keys == list(input_capture.KEYS) and chooser.quick_vars["wasd"].get()  # ALL has WASD+'s keys
    chooser._pressed(type("E", (), {"x_root": -500, "y_root": -500})())  # a click outside it
    assert not chooser.open and form.chooser is None


def test_the_mouse_and_controller_quick_selections(tk_root):
    changed = []
    form = input_overlay_form.InputOverlayForm(tk_root, {"keys": ["W"], "controller": False},
                                               on_change=lambda: changed.append(1))
    form.use_selection("mouse")
    assert set(input_capture.MOUSE_KEYS) <= set(form.keys) and "mouse" in form.active_selections()
    form.clear_selection("mouse")
    assert form.keys == ["W"]
    # Controller allows no keys: it's "Controllers too".
    form.use_selection("controller")
    assert form.controller_var.get() and form.keys == ["W"] and "controller" in form.active_selections()
    tk_root.update()
    form.toggle_chooser()
    tk_root.update()
    assert form.chooser.quick_vars["controller"].get()
    form.chooser.quick_vars["controller"].set(False)
    form.chooser._quick_ticked("controller")
    assert not form.controller_var.get() and "controller" not in form.active_selections()
    assert not form.chooser.quick_vars["controller"].get()
    form.chooser.close()
    assert changed  # the editor hears of it (its preset and its Save-first bar)
