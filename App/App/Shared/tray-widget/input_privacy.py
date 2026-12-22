"""Settings > Input Overlay's "i": how recording the input overlay's keys
works, what it can see right now, how the code that does it is built - and
a check of the installed files against the ClipEm release they came from.

The check: each file's SHA-256 here, against the checksums.json this copy
of ClipEm shipped with, and against the checksums.json published with the
GitHub release of the installed version (v<VERSION>, not the newest) -
trusted only once its Ed25519 signature checks out with the key ClipEm
ships (Installer/signing_public_key.txt), as updates are."""

import hashlib
import json
import os
import sys
import tkinter as tk
import webbrowser

import input_capture

SHARED_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECKSUMS_PATH = os.path.join(SHARED_DIR, "checksums.json")
MAX_CHECKSUMS_BYTES = 2 * 1024 * 1024

# What the input overlay is, relative to App/Shared - what the check covers.
FILES = (
    ("tray-widget/input_capture.py", "Records the allowed keys, mouse buttons and controllers; writes -inputs.json"),
    ("tray-widget/tray_widget.py", "Starts and stops recording with the replay buffer"),
    ("tray-widget/key_overlay.py", "Draws the overlay for exports"),
    ("tray-widget/input_overlays.py", "Reads and writes the overlays (.json files)"),
    ("tray-widget/clip_browser/inputs.js", "Draws it in the editor"),
    ("Scripts/clip_naming.py", "Renames -inputs.json with its clip"),
    ("tray-widget/input_overlay_form.py", "This Settings section"),
    ("tray-widget/input_overlay_editor.py", "The overlay editor below it"),
    ("tray-widget/input_privacy.py", "This window"),
)
LINUX_FILES = (
    ("tray-widget/input_helper.py", "Sets up the key helper, and reads what's set up"),
    ("Installer/Scripts/clipem-input-setup.sh", "What the setup runs as root"),
    ("Tools/clipem-keys", "The key helper, as shipped (Dev/input-helper/main.c)"),
)
# Not shipped, so only linked: the helper's source and how it's built.
SOURCES = ("App/App/Shared/tray-widget/input_capture.py", "App/App/Shared/tray-widget/key_overlay.py",
           "Dev/input-helper/main.c", "Dev/build/build-input-helper.sh",
           "App/App/Shared/Installer/Scripts/clipem-input-setup.sh")
MATCH, DIFFERS, MISSING, UNCHECKED = "match", "differs", "missing", "not checked"


class CheckError(Exception):
    pass


def sha256(path):
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def files(system=sys.platform):
    return FILES + (LINUX_FILES if system.startswith("linux") else ())


def local_hashes(names, shared_dir=SHARED_DIR):
    return {name: sha256(os.path.join(shared_dir, *name.split("/"))) for name in names}


def shipped_checksums(path=CHECKSUMS_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def release_urls(repo, version):
    base = f"https://github.com/{repo}/releases/download/v{version}/checksums.json"
    return base, base + ".sig"


def source_url(repo, version, path, dev=False):
    """The file on GitHub as it is in this version (its tag) - or on main, for a dev build."""
    return f"https://github.com/{repo}/blob/{'main' if dev else 'v' + version}/{path}"


def verify_release_checksums(data, signature_text, public_key):
    """checksums.json's dict, if signature_text is its Ed25519 signature."""
    import ed25519_verify

    try:
        signature = ed25519_verify.decode_key_or_signature(signature_text)
    except ValueError as exc:
        raise CheckError(f"The release's checksums signature is malformed: {exc}") from exc
    if not ed25519_verify.verify(public_key, data, signature):
        raise CheckError("The release's checksums.json signature is INVALID - none of its hashes are trusted.")
    try:
        checksums = json.loads(data)
    except ValueError as exc:
        raise CheckError("The release's checksums.json isn't JSON.") from exc
    if not isinstance(checksums, dict):
        raise CheckError("The release's checksums.json isn't a list of files.")
    return checksums


def fetch_release_checksums(repo, version, read_url=None, public_key=None):
    """The signed checksums.json of the release v<version>. Raises CheckError."""
    import updater

    read_url = read_url or (lambda url, limit: updater._read_url(url, updater.REQUEST_TIMEOUT_SECONDS, limit))
    url, sig_url = release_urls(repo, version)
    try:
        data = read_url(url, MAX_CHECKSUMS_BYTES)
        signature = read_url(sig_url, 1024)
    except Exception as exc:
        raise CheckError(f"Couldn't get the release's checksums ({url}): {exc}") from exc
    try:
        key = public_key or updater.load_public_key()
    except Exception as exc:
        raise CheckError(str(exc)) from exc
    return verify_release_checksums(data, signature.decode("ascii", "replace"), key)


def result(local, shipped, released, checked):
    if local is None:
        return MISSING
    if shipped not in (None, local) or (checked and released != local):
        return DIFFERS
    if shipped is None and not checked:
        return UNCHECKED
    return MATCH


def rows(names, local, shipped, released=None):
    """[(name, local, shipped, released, result)] - released None: not checked yet."""
    checked = released is not None
    return [(name, local.get(name), shipped.get(name), (released or {}).get(name),
             result(local.get(name), shipped.get(name), (released or {}).get(name), checked)) for name in names]


def installed_helper_row(shipped_hash):
    """The installed /usr/local/libexec/clipem-keys against the shipped one."""
    installed = sha256(input_capture.HELPER_PATH)
    return (input_capture.HELPER_PATH, installed, shipped_hash, None,
            MISSING if installed is None else MATCH if installed == shipped_hash else DIFFERS)


def live_status(settings, system=sys.platform):
    """[(label, text, warning)] - what recording can see now."""
    lines = [("Recording", "On, while the replay buffer runs" if settings["record"] else "Off - nothing is recorded",
              False),
             ("Allowed keys", ", ".join(input_capture.KEYS[k][0] for k in settings["keys"]) or "None", False),
             ("Controllers", "Recorded" if settings["controller"] else "Not recorded", False)]
    if system == "win32":
        lines.append(("How", "Windows is asked about each allowed key, 125 times a second (GetAsyncKeyState) - "
                             "no keyboard hook, so no other key ever reaches ClipEm."
                      + (" The mouse wheel comes from Windows' Raw Input for mice only - never keyboards."
                         if set(settings["keys"]) & set(input_capture.WHEEL_KEYS) else ""), False))
    elif system.startswith("linux"):
        import input_helper

        state = input_helper.status(settings["keys"])
        allowed = input_capture.allowed_codes()
        names = sorted({k for k, v in input_capture.KEYS.items() if set(v[2]) & allowed})
        lines += [("Key helper", "Set up (root:clipem-input, 2750, for your user only)" if state["helper"] == "ok"
                   else state["helper"], state["helper"] != "ok" and settings["record"])]
        if state["helper"] != "missing":
            # It can't tell which of the user's programs starts it.
            lines.append(("Who can use it", "Any program you run can start it and see the allowed keys, and no others"
                          + ("" if settings["record"] else " - and recording is off. Settings > Input Overlay > Remove Key Helper takes it off"),
                          not settings["record"]))
            lines.append(("Same as shipped", "Yes" if state["same_as_shipped"] else "No - set it up again from Settings",
                          not state["same_as_shipped"]))
        lines += [("Root's allow list", ", ".join(input_capture.KEYS[k][0] for k in names) or "None",
                   state["allow"] not in ("ok", "missing")),
                  ("udev rule", "Installed" if state["rule"] else "Not installed", False)]
        acls = input_helper.device_acls()
        ours = [node for node, entries in acls.items() if "group:clipem-input:r--" in entries]
        others = sorted({entry for entries in acls.values() for entry in entries if entry != "group:clipem-input:r--"})
        lines.append(("Devices it can read", f"{len(ours)} of the {len(acls)} input devices" if acls
                      else "Couldn't read the devices' ACLs (getfacl)", False))
        if others:
            lines.append(("Other access", "Also on the devices: " + ", ".join(others), False))
        if state["input_group"]:
            lines.append(("Warning", "You're in the \"input\" group: every program you run can read every key you "
                                     "type, whatever ClipEm does. Take yourself out of it unless something needs it "
                                     "(sudo gpasswd -d $USER input).", True))
    return lines


EXPLANATION = (
    ("Off until you turn it on", "Nothing is recorded unless Record is on here, and then only while OBS's replay "
     "buffer runs (InputRecorder.update in input_capture.py)."),
    ("Only the allowed keys", "ClipEm asks about the allowed keys (below) and no others: on Windows it checks each one "
     "(WindowsKeys), on Linux the key helper reports only the keys in root's allow list "
     "(/etc/clipem/keys.allow), which the kernel is also told to deliver it alone (EVIOCSMASK). A key that isn't "
     "allowed can't be seen - it isn't filtered out afterwards, it's never read. At most 96 keys."),
    ("Memory only", "Presses are kept in memory for as long as the replay buffer, then dropped "
     "(InputRecorder._trim). Nothing is written while you play."),
    ("Saved only with a clip", "When a clip is saved, the presses in it - and only those - go next to it as "
     "<clip>-inputs.json (InputSaver). It's renamed, moved and deleted with the clip."),
    ("Key names, not text", "The file has key names and times (\"W\" held from 3.2 to 4.0 s), not characters - "
     "no keyboard layout, no Shift turning \"a\" into \"A\", no order of typing."),
    ("Never logged", "No key is ever written to ClipEm's logs or sent anywhere."),
    ("Linux", "The user isn't put in the \"input\" group (that would let every program read every key). A small "
     "helper, clipem-keys, gets read access to keyboards and mice through its own group (clipem-input, set up "
     "with your password), opens them, drops that group for good, and can't be attached to by a debugger. Its "
     "source is one short C file, built reproducibly - anyone can build it and compare the hash below. The mouse "
     "wheel, if it's allowed, is the only movement of a mouse it's told about."),
    ("Linux: what it can't stop", "Only you can run the helper, not other users of this PC - but it can't tell your "
     "programs apart. While it's set up, any program you run could start it and see the allowed keys, whether or not "
     "ClipEm is recording. Allow only the keys you need. Settings > Input Overlay > Remove Key Helper takes it off."),
)


def report_text(version, table, live, note=""):
    lines = [f"ClipEm {version} - input overlay check", ""]
    lines += [f"{label}: {text}" for label, text, _warn in live]
    lines += ["", "File | here | shipped | release | result"]
    lines += [f"{name} | {here or '-'} | {shipped or '-'} | {released or '-'} | {res}"
              for name, here, shipped, released, res in table]
    if note:
        lines += ["", note]
    return "\n".join(lines) + "\n"


class PrivacyWindow:
    def __init__(self, root, settings, px=lambda n: n, run_in_background=None):
        import dark_theme
        import popups
        import updater

        self.root, self.settings, self.px = root, settings, px
        self.theme = dark_theme
        self.version = updater.get_local_version() or "?"
        self.dev = updater.is_dev_version(self.version)
        config = updater.load_update_config()
        self.repo = config.get("source_repo") or updater.DEFAULT_SOURCE_REPO
        self.run_in_background = run_in_background
        self.names = [name for name, _what in files()]
        self.what = dict(files())
        self.local = local_hashes(self.names)
        self.shipped = shipped_checksums()
        self.released = None
        self.note = ("This is a development build - it isn't a published release, so there's nothing on GitHub "
                     "to check it against." if self.dev else "")

        self.window = tk.Toplevel(root)
        self.window.title("Input Overlay - How It Works")
        body = tk.Frame(self.window, padx=px(12), pady=px(12))
        body.pack(fill="both", expand=True)
        buttons = tk.Frame(body)
        buttons.pack(side="bottom", fill="x", pady=(px(10), 0))
        self.check_button = tk.Button(buttons, text="Check against GitHub", command=self.check,
                                      state="disabled" if self.dev else "normal")
        self.check_button.pack(side="left")
        tk.Button(buttons, text="Copy Report", command=self.copy_report).pack(side="left", padx=(px(6), 0))
        tk.Button(buttons, text="Close", command=self.window.destroy).pack(side="right")
        self.text = tk.Text(body, wrap="word", width=96, height=34, relief="flat", borderwidth=0, font="TkDefaultFont",
                            padx=px(4), pady=px(4), cursor="arrow")
        scroll = tk.Scrollbar(body, command=self.text.yview)
        self.text.config(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        mono = ("TkFixedFont", 9)
        self.text.tag_config("h", font=("", 11, "bold"), spacing1=px(10), spacing3=px(4))
        self.text.tag_config("b", font=("", 9, "bold"))
        self.text.tag_config("mono", font=mono)
        self.text.tag_config("ok", foreground=dark_theme.BOOST)
        self.text.tag_config("bad", foreground=dark_theme.ERROR)
        self.text.tag_config("muted", foreground=dark_theme.MUTED)
        self.text.tag_config("link", foreground=dark_theme.ACCENT, underline=True)
        self.text.tag_bind("link", "<Enter>", lambda _e: self.text.config(cursor="hand2"))
        self.text.tag_bind("link", "<Leave>", lambda _e: self.text.config(cursor="arrow"))
        self.render()
        popups.place(self.window, root)

    def _link(self, label, url):
        tag = f"link-{abs(hash(url))}"
        self.text.insert("end", label, ("link", tag))
        self.text.tag_bind(tag, "<Button-1>", lambda _e: webbrowser.open(url))

    def table(self):
        table = rows(self.names, self.local, self.shipped, self.released)
        if sys.platform.startswith("linux") and os.path.exists(input_capture.HELPER_PATH):
            table.append(installed_helper_row(self.local.get("Tools/clipem-keys")))
        return table

    def render(self):
        t = self.text
        t.config(state="normal")
        t.delete("1.0", "end")
        t.insert("end", "How it works\n", "h")
        for title, text in EXPLANATION:
            if title == "Linux" and not sys.platform.startswith("linux"):
                continue
            t.insert("end", f"{title}. ", "b")
            t.insert("end", text + "\n\n")
        t.insert("end", "What it can see right now\n", "h")
        for label, text, warning in live_status(self.settings):
            t.insert("end", f"{label}: ", "b")
            t.insert("end", text + "\n", "bad" if warning else ())
        t.insert("end", "How it's built\n", "h")
        t.insert("end", "It's all source code you can read - Python, the editor's JavaScript, and on Linux one C "
                        "file and the scripts that build and set it up. "
                        + ("This is a development build: the links go to the newest code. " if self.dev else
                           f"The links are the code of ClipEm {self.version} exactly. ") + "\n")
        for path in SOURCES:
            t.insert("end", "  ")
            self._link(path, source_url(self.repo, self.version, path, self.dev))
            t.insert("end", "\n")
        if sys.platform.startswith("linux"):
            t.insert("end", "\nThe key helper is built with Dev/build/build-input-helper.sh: static, stripped, no "
                            "paths, build ID or timestamps - the same source and compiler give the same bytes, so "
                            "its SHA-256 below can be compared with one you build yourself.\n")
        t.insert("end", "Check the files\n", "h")
        t.insert("end", "Each file's SHA-256 here, in the checksums.json this copy shipped with, and in the one "
                        f"published with GitHub's v{self.version} release, signed with ClipEm's release key.\n\n",
                 "muted")
        for name, here, shipped, released, res in self.table():
            t.insert("end", name, "b")
            t.insert("end", f"  {self.what.get(name, 'The helper as installed, against the shipped one')}\n", "muted")
            t.insert("end", f"  here     {here or '-'}\n  shipped  {shipped or '-'}\n", "mono")
            if self.released is not None:
                t.insert("end", f"  release  {released or '-'}\n", "mono")
            t.insert("end", f"  {'✓ matches' if res == MATCH else '✗ ' + res if res != UNCHECKED else '? ' + res}\n\n",
                     "ok" if res == MATCH else "bad" if res in (DIFFERS, MISSING) else "muted")
        if self.note:
            t.insert("end", self.note + "\n", "bad" if self.note.startswith(("Couldn't", "The release")) else "muted")
        t.config(state="disabled")

    def check(self):
        self.check_button.config(state="disabled", text="Checking...")

        def done(outcome):
            self.check_button.config(state="normal", text="Check against GitHub")
            if isinstance(outcome, Exception):
                self.released = None
                self.note = str(outcome)
            else:
                self.released = outcome
                bad = [r for r in self.table() if r[4] != MATCH]
                self.note = ("Every file matches the signed release." if not bad else
                             f"{len(bad)} file{'s' if len(bad) != 1 else ''} don't match the release.")
            if self.window.winfo_exists():
                self.render()

        def work():
            try:
                return fetch_release_checksums(self.repo, self.version)
            except CheckError as exc:
                return exc

        if self.run_in_background:
            self.run_in_background(self.root, work, lambda found, error: done(error or found))
        else:
            done(work())

    def copy_report(self):
        text = report_text(self.version, self.table(), live_status(self.settings), self.note)
        self.window.clipboard_clear()
        self.window.clipboard_append(text)
        self.window.update()


def open_privacy(root, settings, px=lambda n: n, run_in_background=None):
    return PrivacyWindow(root, input_capture.normalize_settings(settings), px, run_in_background)
