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


@pytest.mark.parametrize("text, inputs, bad", [
    ("Up, W, pad:RT, pad:A", ["Up", "W", "pad:RT", "pad:A"], []),
    ("pad:LX-; Left", ["pad:LX-", "Left"], []),
    ("W, W, Nope, pad:ZZ", ["W"], ["Nope", "pad:ZZ"]),
])
def test_parse_racing(text, inputs, bad):
    assert input_overlay_form.parse_racing(text) == (inputs, bad)


def test_the_form_saves_what_it_shows(tk_root):
    form = input_overlay_form.InputOverlayForm(tk_root, {"record": True, "keys": ["W", "A"], "scale": 1.5})
    value = form.value()
    assert value["record"] == input_overlay_form.supported() and value["keys"] == ["W", "A"]
    assert value["scale"] == 1.5 and value == input_capture.normalize_settings(value)
    form.remove_key("A")
    form.use_preset("mouse")
    assert form.value()["keys"] == input_capture.PRESETS["mouse"]


def test_racing_asks_before_allowing_its_keys(tk_root):
    asked = []
    answer = {"yes": False}
    form = input_overlay_form.InputOverlayForm(
        tk_root, {"keys": ["W"]}, confirm=lambda title, text: asked.append(text) or answer["yes"])
    form.use_preset("racing")
    assert form.value()["layout"] == "keys" and form.keys == ["W"]  # said no: nothing changed
    assert "Up" in asked[0] and "W," not in asked[0]  # names the keys it adds, not the ones already there
    answer["yes"] = True
    form.use_preset("racing")
    value = form.value()
    assert value["layout"] == "racing" and value["controller"]  # its map has pad inputs
    assert set(input_overlay_form.racing_keys(value["racing_map"])) <= set(value["keys"])


def test_the_form_refuses_what_it_cant_save(tk_root):
    form = input_overlay_form.InputOverlayForm(tk_root, {"layout": "racing", "keys": []})
    with pytest.raises(ValueError, match="add them"):
        form.value()  # racing's keys aren't allowed
    form.keys = list(input_capture.PRESETS["racing"])
    form.racing_vars["brake"].set("Down, Banana")
    with pytest.raises(ValueError, match="Banana"):
        form.value()
    form.racing_vars["brake"].set("Down")
    form.scale_var.set("9000")
    with pytest.raises(ValueError, match="Size"):
        form.value()
