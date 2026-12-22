"""The Linux input overlay's key helper, clipem-keys (Dev/input-helper/main.c):
whether it's set up as it should be, and setting it up or removing it with
Installer/Scripts/clipem-input-setup.sh, through pkexec (it needs root -
the system asks for the password).

Everything status() reports is read from the system itself - the helper's
owner and mode, the allow list root keeps, the udev rule, the devices' ACLs -
which is what Settings > Input Overlay > i shows."""

import hashlib
import os
import shutil
import stat as stat_mode
import subprocess
import tempfile

try:
    import grp
    import pwd
except ImportError:  # Windows: nothing here applies
    grp = pwd = None

import input_capture

SHARED_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHIPPED_HELPER = os.path.join(SHARED_DIR, "Tools", "clipem-keys")  # Dev/build/build-input-helper.sh
SETUP_SCRIPT = os.path.join(SHARED_DIR, "Installer", "Scripts", "clipem-input-setup.sh")
GROUP = "clipem-input"
RULE_PATH = "/etc/udev/rules.d/70-clipem-input.rules"
INPUT_DIR = "/dev/input"
SETGID_MODE = 0o2750  # and an ACL entry for who set it up: other users can't run it


class SetupError(Exception):
    pass


def sha256(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def helper_state(path=input_capture.HELPER_PATH, stat=os.lstat):
    """"missing", "ok" (root:clipem-input, 2750, a plain file), or what's wrong."""
    try:
        st = stat(path)
    except OSError:
        return "missing"
    try:
        group = grp.getgrgid(st.st_gid).gr_name
    except KeyError:
        group = str(st.st_gid)
    if not stat_mode.S_ISREG(st.st_mode):
        return "not a plain file"
    if st.st_uid != 0 or group != GROUP or (st.st_mode & 0o7777) != SETGID_MODE:
        return f"owner {st.st_uid}:{group}, mode {st.st_mode & 0o7777:o} (should be 0:{GROUP}, 2750)"
    return "ok"


def allow_state(keys, path=input_capture.ALLOW_PATH):
    """"missing", "ok" (root's, says what Settings has), or "differs"."""
    try:
        with open(path, encoding="ascii") as f:
            text = f.read()
        st = os.stat(path)
    except (OSError, ValueError):
        return "missing"
    if st.st_uid != 0 or st.st_mode & 0o022:
        return "others can change it"
    return "ok" if text == input_capture.allow_file_text(keys) else "differs"


def users_in_input_group(user=None):
    """Whether this user is in the "input" group - every program they run can
    read every key then, whatever ClipEm does."""
    user = user or pwd.getpwuid(os.getuid()).pw_name
    try:
        group = grp.getgrnam("input")
    except KeyError:
        return False
    try:
        primary = pwd.getpwnam(user).pw_gid == group.gr_gid
    except KeyError:
        primary = False
    return primary or user in group.gr_mem or group.gr_gid in os.getgroups()


def device_acls(run=subprocess.run, which=shutil.which):
    """{"/dev/input/eventN": [ACL entries beyond owner/group/other]} of the
    input event nodes - "group:clipem-input:r--" is ClipEm's."""
    getfacl = which("getfacl")
    if not getfacl:
        return {}
    try:
        nodes = sorted(os.path.join(INPUT_DIR, n) for n in os.listdir(INPUT_DIR) if n.startswith("event"))
    except OSError:
        return {}
    found = {}
    for node in nodes:
        try:
            out = run([getfacl, "-cp", node], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        found[node] = [line for line in out.splitlines()
                       if line.startswith(("user:", "group:")) and not line.startswith(("user::", "group::"))]
    return found


def status(keys):
    """What Settings and the "i" show about the helper."""
    installed = sha256(input_capture.HELPER_PATH)
    return {"helper": helper_state(), "allow": allow_state(keys), "rule": os.path.isfile(RULE_PATH),
            "shipped": os.path.isfile(SHIPPED_HELPER),
            "same_as_shipped": installed is not None and installed == sha256(SHIPPED_HELPER),
            "input_group": users_in_input_group()}


def needs_setup(keys, state=None):
    """None, "install" (the helper or its rule isn't right, or isn't
    ClipEm's), or "allow" (just the allow list is out of date)."""
    state = state or status(keys)
    if state["helper"] != "ok" or not state["rule"] or not state["same_as_shipped"]:
        return "install"
    return "allow" if state["allow"] != "ok" else None


def _pkexec(args, run, which, not_done="Not set up", failed="Couldn't set up the key helper"):
    pkexec = which("pkexec")
    if not pkexec:
        raise SetupError("pkexec isn't installed (polkit) - it asks for the password this needs.")
    try:
        result = run([pkexec, "/bin/bash", SETUP_SCRIPT, *args], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SetupError(f"Couldn't run the setup: {exc}") from exc
    if result.returncode in (126, 127) and not result.stderr.strip().startswith("clipem-input-setup"):
        raise SetupError(f"{not_done} - the password wasn't given.")
    if result.returncode != 0:
        detail = (result.stderr.strip().splitlines() or ["it failed"])[-1]
        raise SetupError(f"{failed}: {detail}")


def setup(keys, how="install", run=subprocess.run, which=shutil.which):
    """Installs the helper with an allow list of keys ("install"), or writes
    just the list ("allow"). Raises SetupError."""
    if how == "install" and not os.path.isfile(SHIPPED_HELPER):
        raise SetupError("This copy of ClipEm has no clipem-keys - build it (Dev/build/build-input-helper.sh) "
                         "or update ClipEm.")
    fd, allow = tempfile.mkstemp(prefix="clipem-keys-", suffix=".allow")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(input_capture.allow_file_text(keys))
        _pkexec(["install", SHIPPED_HELPER, allow] if how == "install" else ["allow", allow], run, which)
    finally:
        os.remove(allow)


def remove(run=subprocess.run, which=shutil.which):
    _pkexec(["remove"], run, which, "Not removed", "Couldn't remove the key helper")
