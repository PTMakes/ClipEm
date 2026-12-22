"""Scripts/clip_claim.py: exactly one of the tray widget and the OBS script
finishes each saved clip."""

import os
import sys

from conftest import SCRIPTS_DIR

sys.path.insert(0, SCRIPTS_DIR)
import clip_claim  # noqa: E402


def test_only_the_first_claim_wins(tmp_path):
    clip = str(tmp_path / "Replay.mkv")
    assert clip_claim.claim(clip, "tray", directory=str(tmp_path / "claims"))
    assert not clip_claim.claim(clip, "obs", directory=str(tmp_path / "claims"))
    assert clip_claim.claimed_by(clip, directory=str(tmp_path / "claims")) == "tray"


def test_each_clip_is_claimed_on_its_own(tmp_path):
    directory = str(tmp_path / "claims")
    assert clip_claim.claim(str(tmp_path / "a.mkv"), "tray", directory=directory)
    assert clip_claim.claim(str(tmp_path / "b.mkv"), "obs", directory=directory)
    assert clip_claim.claimed_by(str(tmp_path / "c.mkv"), directory=directory) is None


def test_the_same_file_by_another_spelling_is_the_same_clip(tmp_path):
    directory = str(tmp_path / "claims")
    assert clip_claim.claim(str(tmp_path / "a.mkv"), "tray", directory=directory)
    assert not clip_claim.claim(os.path.join(str(tmp_path), ".", "a.mkv"), "obs", directory=directory)


def test_old_claims_are_cleared(tmp_path):
    directory = str(tmp_path / "claims")
    clip = str(tmp_path / "a.mkv")
    assert clip_claim.claim(clip, "tray", directory=directory)
    later = os.path.getmtime(os.path.join(directory, os.listdir(directory)[0])) + clip_claim.CLAIM_KEEP_SECONDS + 1
    assert clip_claim.claim(str(tmp_path / "b.mkv"), "obs", directory=directory, now=later)
    assert clip_claim.claimed_by(clip, directory=directory) is None


def test_a_claim_that_cant_be_written_still_finishes_the_clip(tmp_path):
    """Finishing a clip twice beats not finishing it."""
    blocker = tmp_path / "file"
    blocker.write_text("not a folder")
    assert clip_claim.claim(str(tmp_path / "a.mkv"), "obs", directory=str(blocker / "claims"))


def test_finishing_is_noted_by_the_path_obs_saved_it_at(tmp_path):
    directory = str(tmp_path / "status")
    saved = str(tmp_path / "Replay 2026-12-13.mkv")
    assert clip_claim.status(saved, directory=directory) is None
    clip_claim.note(saved, str(tmp_path / "Replay-Deadlock.mkv"), clip_claim.NAMED, directory=directory)
    assert clip_claim.status(saved, directory=directory)["stage"] == clip_claim.NAMED
    clip_claim.note(saved, str(tmp_path / "Replay-Deadlock.mkv"), clip_claim.DONE, directory=directory)
    status = clip_claim.status(saved, directory=directory)
    assert status["stage"] == clip_claim.DONE and status["clip"].endswith("Replay-Deadlock.mkv")


def test_a_note_that_cant_be_written_is_no_error(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    clip_claim.note("a.mkv", "b.mkv", clip_claim.DONE, directory=str(blocked / "status"))
    assert clip_claim.status("a.mkv", directory=str(blocked / "status")) is None


def test_a_garbled_status_is_none(tmp_path):
    directory = tmp_path / "status"
    clip_claim.note("a.mkv", "b.mkv", clip_claim.DONE, directory=str(directory))
    (directory / os.listdir(directory)[0]).write_text('{"clip": 5, "stage": "done"}')
    assert clip_claim.status("a.mkv", directory=str(directory)) is None


def test_recovery_reads_claims_from_before_settings_were_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(clip_claim, "CLAIMS_DIR", str(tmp_path))
    saved = str(tmp_path / "Replay 1.mkv")
    (tmp_path / clip_claim._key(saved)).write_text(f"tray {saved}\n123\n", encoding="utf-8")
    assert clip_claim.unfinished("tray", lambda pid: pid != 123) == [saved]
    assert clip_claim.recovery_for(saved) is None
