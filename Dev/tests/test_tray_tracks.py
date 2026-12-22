"""Finishing a saved clip when the tray recorded its app tracks
(tray-widget/track_align.py, tray_tracks.py, Scripts/clip_tracks.py)."""

import json
import os
import random
import shutil
import subprocess
import sys
import threading
import types
from array import array

import pytest
from conftest import SCRIPTS_DIR, TRAY_WIDGET_DIR

sys.modules.setdefault("websocket", types.ModuleType("websocket"))
sys.path.insert(0, TRAY_WIDGET_DIR)
sys.path.insert(0, SCRIPTS_DIR)

import clip_edit  # noqa: E402
import clip_tracks  # noqa: E402
import input_capture  # noqa: E402
import obs_config  # noqa: E402
import track_align  # noqa: E402
import tray_tracks  # noqa: E402
from app_recorder import RATE, Snapshot  # noqa: E402

SYSTEM_FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(not SYSTEM_FFMPEG, reason="needs an ffmpeg with lavfi to make a test clip")


def bursts(seed, seconds):
    """Mono 16-bit noise in bursts of different lengths and loudness, with silence between."""
    rng = random.Random(seed)
    total = seconds * RATE
    out = array("h", bytes(2 * total))
    t = 0
    while t < total:
        on, off, amp = rng.randint(2400, 14400), rng.randint(2400, 19200), rng.randint(3000, 12000)
        for i in range(t, min(t + on, total)):
            out[i] = rng.randint(-amp, amp)
        t += on + off
    return out


def stereo(mono):
    out = array("h")
    for value in mono:
        out.extend((value, value))
    return out.tobytes()


def mono_8k(samples):
    """What ffmpeg gives for the clip's Desktop track: mono at 8 kHz."""
    return array("h", (sum(samples[i:i + 6]) // 6 for i in range(0, len(samples) - 5, 6))).tobytes()


def mixed(*tracks):
    out = array("h", bytes(2 * len(tracks[0])))
    for track in tracks:
        for i, value in enumerate(track):
            out[i] = max(-32768, min(32767, out[i] + value))
    return out


class Recording:
    """Two apps (A, B) the tray recorded, a sound only Desktop has (C), a
    clip of them, and a snapshot - where the clip really starts is `shift`
    ms later than the clock says."""

    seconds = 12

    def __init__(self, shift_ms=37, b_extra_ms=0, quiet_b=False):
        self.count = self.seconds * RATE
        a, b, c = bursts(1, self.seconds), bursts(2, self.seconds), bursts(3, self.seconds)
        if quiet_b:
            b = array("h", bytes(2 * len(b)))
        # The clip's own Desktop track: all three.
        self.clip_pcm = mono_8k(mixed(a, b, c))
        shift = shift_ms * RATE // 1000
        self.true_start = 5 * RATE
        nominal_start = self.true_start - shift
        end = nominal_start + self.count + round(tray_tracks.EVENT_LATENCY_SECONDS * RATE)
        timeline = {}
        for name, signal, extra in (("a", a, 0), ("b", b, b_extra_ms * RATE // 1000)):
            pcm = array("h", bytes(4 * (end + RATE)))
            context = bursts(10 + len(timeline), 5 + self.seconds + 2)  # other sound around the clip
            for i, value in enumerate(context):
                if i < len(pcm) // 2:
                    pcm[2 * i] = pcm[2 * i + 1] = value // 2
            start = self.true_start + extra
            for i, value in enumerate(signal):
                pcm[2 * (start + i)] = pcm[2 * (start + i) + 1] = value
            timeline[name] = pcm[:2 * end].tobytes()
        self.snapshot = Snapshot(end, end, timeline, {"a": "Spotify", "b": "Discord"})
        self.clip_env = track_align.mono_envelope(self.clip_pcm, 8000)


def test_envelope_locate_finds_a_known_shift():
    rec = Recording(shift_ms=0)
    sig = track_align.stereo_envelope(rec.snapshot.window("a", 0, 17 * RATE), RATE)
    ref = track_align.mono_envelope(mono_8k(bursts(1, rec.seconds)), 8000)
    lag, score = track_align.locate(ref, sig, 4800, 2500)
    assert lag == 5000 and score > 0.9


@pytest.mark.parametrize("shift_ms", [0, 37, -120, 300, -1000])  # the clip ends before the save event, never after
def test_align_tracks_finds_where_the_clip_starts(shift_ms):
    rec = Recording(shift_ms=shift_ms)
    shifts = []
    starts = tray_tracks.align_tracks(rec.snapshot, ["a", "b"], rec.clip_env, rec.seconds, lambda m: None,
                                      shifts.append)
    assert len(shifts) == 1 and abs(shifts[0] - shift_ms / 1000) <= 0.002  # for the input file
    for name in ("a", "b"):
        start, quiet = starts[name]
        assert abs(start - rec.true_start) <= RATE // 1000 + 1, (name, start - rec.true_start)
        assert not quiet


def test_a_track_recorded_late_by_its_own_helper_is_corrected_on_its_own():
    rec = Recording(shift_ms=20, b_extra_ms=30)  # B's helper stamped its sound 30 ms later than A's
    starts = tray_tracks.align_tracks(rec.snapshot, ["a", "b"], rec.clip_env, rec.seconds, lambda m: None)
    assert abs(starts["a"][0] - rec.true_start) <= RATE // 1000 + 1
    assert abs(starts["b"][0] - (rec.true_start + 30 * RATE // 1000)) <= RATE // 1000 + 1


def test_a_silent_track_is_marked_and_does_not_throw_the_match_off():
    rec = Recording(shift_ms=60, quiet_b=True)
    starts = tray_tracks.align_tracks(rec.snapshot, ["a", "b"], rec.clip_env, rec.seconds, lambda m: None)
    assert starts["b"][1] is True and starts["a"][1] is False
    assert abs(starts["a"][0] - rec.true_start) <= RATE // 1000 + 1
    assert abs(starts["b"][0] - starts["a"][0]) <= 0  # no sound of its own to match: goes with the others


def test_without_a_match_the_clock_decides():
    rec = Recording(shift_ms=60)
    logs = []
    shifts = []
    starts = tray_tracks.align_tracks(rec.snapshot, ["a"], None, rec.seconds, logs.append,
                                      shifts.append)  # clip unreadable
    assert shifts == []  # the input file keeps the clock's guess too
    nominal = rec.snapshot.end_frame - round(tray_tracks.EVENT_LATENCY_SECONDS * RATE) - rec.count
    assert starts["a"][0] == nominal and "clock" in logs[0]
    noise = array("h", [0] * 8000 * rec.seconds).tobytes()  # a silent clip
    starts = tray_tracks.align_tracks(rec.snapshot, ["a"], track_align.mono_envelope(noise, 8000), rec.seconds,
                                      logs.append)
    assert starts["a"][0] == nominal


def test_pcm_mov_is_a_playable_file_of_the_right_length(tmp_path):
    ffmpeg = SYSTEM_FFMPEG or shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("needs ffmpeg")
    frames = 2 * RATE + 777
    path = tmp_path / "t.mov"
    clip_tracks.write_pcm_mov(str(path), bytes(frames * 4))
    info = clip_edit.parse_probe(subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True,
                                                text=True).stderr)
    assert abs(info["duration"] - frames / RATE) < 0.01 and len(info["audio"]) == 1  # ffmpeg prints 10 ms steps


def test_tray_split_command_copies_the_obs_tracks_and_encodes_the_rest():
    cmd = clip_tracks.build_tray_split_command("ffmpeg", "clip.mp4", "out.mkv", ["Mix", "Mic", "Desktop", "Voice", "Track-5"],
                                               ["a.mov", "b.mov"])
    assert cmd[cmd.index("-i") + 1] == "clip.mp4" and cmd.count("-i") == 3
    maps = [cmd[i + 1] for i, c in enumerate(cmd) if c == "-map"]
    assert maps == ["0:v:0", "0:a:0", "0:a:1", "0:a:2", "1:a:0", "2:a:0"]
    assert ["-c:a:3", "aac"] == cmd[cmd.index("-c:a:3"):cmd.index("-c:a:3") + 2] and "-c:a:2" not in cmd
    assert "title=Voice" in cmd and "title=Track-5" in cmd and cmd[-1] == "out.mkv"


def clip_with_three_tracks(tmp_path, rec):
    desktop = tmp_path / "desktop.wav"
    import wave
    with wave.open(str(desktop), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(rec.clip_pcm)
    clip = tmp_path / "Replay 2026.mp4"
    subprocess.run([SYSTEM_FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c=black:s=64x64:r=30:d={rec.seconds}",
                    "-i", str(desktop), "-i", str(desktop), "-i", str(desktop),
                    "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:a",
                    "-c:v", "libx264", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-shortest", str(clip)],
                   check=True)
    return clip


@needs_ffmpeg
def test_finish_clip_gives_every_app_heard_its_own_track_named_after_it(tmp_path):
    rec = Recording(shift_ms=40)
    # A third app that was open but silent during the clip gets no track.
    rec.snapshot.tracks["quiet"] = bytes(len(rec.snapshot.tracks["a"]))
    rec.snapshot.labels["quiet"] = "Quiet"
    clip = clip_with_three_tracks(tmp_path, rec)
    inputs = tmp_path / "Replay 2026-inputs.json"
    inputs.write_text(json.dumps({"version": input_capture.SIDECAR_VERSION, "latency": 0.4, "keys": {"W": [[-3, -2]]},
                                  "pad": {"buttons": {}, "axes": {}}}))
    logs = []
    tray_tracks.finish_clip(str(clip), rec.snapshot, SYSTEM_FFMPEG, {"reexport": False}, logs.append)
    tracks_file = tmp_path / "Replay 2026-tracks.mkv"
    assert tracks_file.exists(), logs
    # Its input file is lined up by the same match: the clip is 40 ms later than the clock said.
    data = input_capture.load_sidecar(str(inputs))
    assert abs(data["latency"] - (0.4 - 0.04)) <= 0.003 and data["keys"] == {"W": [[-3.0, -2.0]]}
    info = clip_edit.probe(SYSTEM_FFMPEG, str(tracks_file))
    assert [t["title"] for t in info["audio"]] == ["Mix", "Mic", "Desktop", "Spotify", "Discord"]
    assert abs(info["duration"] - rec.seconds) < 0.2
    assert len(clip_edit.probe(SYSTEM_FFMPEG, str(clip))["audio"]) == 1  # the clip itself is just the mix
    assert not [p for p in tmp_path.iterdir() if p.suffix in (".partial", ".mov", ".pcm")]
    # As played back - AAC's priming and all - each app sits where it is in the Desktop track.
    desktop = _decoded_envelope(tracks_file, 2)
    for number in (3, 4):
        lag, score, _ = track_align.refine(desktop, _decoded_envelope(tracks_file, number), 0, 100)
        assert abs(lag) <= 2 and score > 0.3, (info["audio"][number]["title"], lag, score)


def _decoded_envelope(path, track):
    pcm = subprocess.run([SYSTEM_FFMPEG, "-v", "error", "-i", str(path), "-map", f"0:a:{track}", "-ac", "1", "-ar",
                          "8000", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return track_align.mono_envelope(pcm, 8000)


@needs_ffmpeg
def test_finish_clip_with_no_app_heard_still_writes_the_three_tracks(tmp_path):
    rec = Recording(shift_ms=0)
    clip = clip_with_three_tracks(tmp_path, rec)
    tray_tracks.finish_clip(str(clip), Snapshot(rec.snapshot.end_frame, 0, {}), SYSTEM_FFMPEG,
                            {"reexport": False}, lambda m: None)
    info = clip_edit.probe(SYSTEM_FFMPEG, str(tmp_path / "Replay 2026-tracks.mkv"))
    assert [t["title"] for t in info["audio"]] == ["Mix", "Mic", "Desktop"]


@needs_ffmpeg
def test_a_post_clip_save_puts_the_app_tracks_in_the_extra_file(tmp_path):
    rec = Recording(shift_ms=40)
    save = clip_with_three_tracks(tmp_path, rec)
    duration = clip_edit.probe(SYSTEM_FFMPEG, str(save))["duration"]
    state = {"pressed_at": 1000.0, "requested_at": 1001.0, "clip_seconds": 1, "sound": None}
    logs = []
    clip, extra = tray_tracks.finish_post_save(str(save), rec.snapshot, state, SYSTEM_FFMPEG, {"reexport": False},
                                               logs.append)
    info = clip_edit.probe(SYSTEM_FFMPEG, extra)
    assert [t["title"] for t in info["audio"]] == ["Mix", "Mic", "Desktop", "Spotify", "Discord"], logs
    assert abs(info["mark"] - (duration - 1)) < 0.05
    assert len(clip_edit.probe(SYSTEM_FFMPEG, clip)["audio"]) == 1
    assert not (tmp_path / "Replay 2026-tracks.mkv").exists()  # the extra file is the multitrack one


def test_two_apps_with_the_same_name_get_told_apart():
    snapshot = Snapshot(0, 0, {}, {"a": "Firefox", "b": "Firefox", "c": "Mpv"})
    assert tray_tracks.track_titles(snapshot, ["a", "b", "c"]) == ["Firefox", "Firefox 2", "Mpv"]
    assert tray_tracks.track_titles(snapshot, ["zz"]) == ["zz"]  # no name known: the app's own


@needs_ffmpeg
def test_finish_clip_leaves_a_clip_alone_that_was_recorded_without_split_tracks(tmp_path):
    clip = tmp_path / "Replay.mp4"
    subprocess.run([SYSTEM_FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=black:s=64x64:r=30:d=2", "-f", "lavfi", "-i", "sine=d=2",
                    "-c:v", "libx264", "-c:a", "aac", "-shortest", str(clip)], check=True)
    before = clip.read_bytes()
    logs = []
    tray_tracks.finish_clip(str(clip), Snapshot(0, 0, {}), SYSTEM_FFMPEG, {"reexport": False}, logs.append)
    assert clip.read_bytes() == before and not (tmp_path / "Replay-tracks.mkv").exists()
    assert "audio track" in logs[0]


class FakeRecorder:
    def snapshot(self):
        return "snapshot"


def test_clip_finisher_takes_the_snapshot_at_once_and_finishes_on_a_worker(monkeypatch, tmp_path):
    monkeypatch.setattr(obs_config, "load_clip_script_settings",
                        lambda: {"reexport_enabled": True, "target_mb": 20.0, "crop_seconds": 30})
    done = []
    monkeypatch.setattr(tray_tracks, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(tray_tracks, "finish_clip", lambda *args: done.append(args))
    clip = tmp_path / "Replay.mp4"
    clip.write_bytes(b"x")
    finisher = tray_tracks.ClipFinisher(FakeRecorder(), enabled=lambda: True)
    finisher.on_replay_saved({"savedReplayPath": str(clip)})
    for thread in threading.enumerate():
        if thread is not threading.current_thread() and thread.daemon:
            thread.join(5)
    (path, snapshot, ffmpeg, options, _log), = done
    assert os.path.basename(path).startswith("Replay-") and not clip.exists()
    assert (snapshot, ffmpeg) == ("snapshot", "ffmpeg")
    naming = options.pop("naming")
    assert options == {"reexport": True, "target_mb": 20.0, "crop_seconds": 30}
    assert set(naming) == set(tray_tracks.clip_naming.DEFAULTS)


def test_clip_finisher_does_nothing_when_tray_tracks_are_off():
    finisher = tray_tracks.ClipFinisher(FakeRecorder(), enabled=lambda: False)
    finisher.on_replay_saved({"savedReplayPath": "/x.mp4"})  # no snapshot, no thread, no error


def test_the_obs_script_stands_aside_when_the_tray_finishes_clips():
    # (the script itself is exercised in test_obs_scripts.py; this is the rule)
    source = open(os.path.join(SCRIPTS_DIR, "clip_reexport.py"), encoding="utf-8").read()
    assert "if tray_tracks_enabled:" in source


def test_the_tray_claims_each_clip_as_it_hears_of_it(monkeypatch, tmp_path):
    """So the OBS script, waiting for that, leaves it alone."""
    claims = []
    monkeypatch.setattr(tray_tracks, "find_ffmpeg", lambda: None)
    finisher = tray_tracks.ClipFinisher(FakeRecorder(), enabled=lambda: True,
                                        claim=lambda path, who, **kwargs: claims.append((path, who)) or True)
    finisher.on_replay_saved({"savedReplayPath": str(tmp_path / "Replay.mp4")})
    assert claims == [(str(tmp_path / "Replay.mp4"), "tray")]
    assert tray_tracks.clip_claim.claim(str(tmp_path / "Other.mp4"), "tray")
    assert tray_tracks.clip_claim.claimed_by(str(tmp_path / "Other.mp4")) == "tray"


def test_a_clip_the_obs_script_already_took_is_left_to_it(monkeypatch):
    recorder = types.SimpleNamespace(snapshot=lambda: "snapshot")
    monkeypatch.setattr(tray_tracks.threading, "Thread", lambda **_k: pytest.fail("nothing to finish"))
    finisher = tray_tracks.ClipFinisher(recorder, enabled=lambda: True, claim=lambda path, who, **kwargs: False)
    finisher.on_replay_saved({"savedReplayPath": "/x.mp4"})


@pytest.mark.parametrize("failing", ["snapshot", "settings"])
def test_nothing_that_fails_leaves_the_clip_claimed(monkeypatch, failing):
    """Once the tray claims a clip the OBS script won't finish it - so it's
    claimed only when everything to finish it is in hand."""
    def fail(*_args):
        raise RuntimeError("broken")

    recorder = FakeRecorder()
    if failing == "snapshot":
        recorder.snapshot = fail
    else:
        monkeypatch.setattr(tray_tracks.clip_naming, "load", fail)
    claims = []
    tray_tracks.ClipFinisher(recorder, enabled=lambda: True,
                             claim=lambda path, who, **kwargs: claims.append(path) or True).on_replay_saved(
        {"savedReplayPath": "/x.mp4"})
    assert claims == []


@pytest.mark.parametrize("saved", [{"target_mb": None, "crop_seconds": "lots"}, {"target_mb": -5, "crop_seconds": 0},
                                   None, "garbled"])
def test_garbled_script_settings_are_the_defaults(monkeypatch, saved):
    monkeypatch.setattr(obs_config, "load_clip_script_settings", lambda: saved)
    options = tray_tracks.finish_options()
    assert options["target_mb"] == tray_tracks.clip_tracks.DEFAULT_TARGET_MB
    assert options["crop_seconds"] == tray_tracks.clip_tracks.DEFAULT_CROP_SECONDS
    assert options["reexport"] in (True, False)


def test_the_bundled_ffmpeg_comes_first(monkeypatch, tmp_path):
    bundled = tmp_path / "Linux" / "ffmpeg" / "bin" / "ffmpeg"
    monkeypatch.setattr(tray_tracks, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(tray_tracks.sys, "platform", "linux")
    monkeypatch.setattr(tray_tracks.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    assert tray_tracks.find_ffmpeg() == "/usr/bin/ffmpeg"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("")
    assert tray_tracks.find_ffmpeg() == str(bundled)


@pytest.mark.parametrize("event", [None, {}, {"savedReplayPath": ""}])
def test_an_event_without_a_clip_is_ignored(event):
    recorder = FakeRecorder()
    recorder.snapshot = lambda: pytest.fail("nothing to snapshot")
    tray_tracks.ClipFinisher(recorder, enabled=lambda: True).on_replay_saved(event)


def test_a_failing_snapshot_doesnt_reach_the_websocket_thread(monkeypatch):
    def fail():
        raise RuntimeError("recorder stopped")

    recorder = FakeRecorder()
    recorder.snapshot = fail
    monkeypatch.setattr(tray_tracks.threading, "Thread", lambda **_k: pytest.fail("nothing to finish"))
    tray_tracks.ClipFinisher(recorder, enabled=lambda: True).on_replay_saved({"savedReplayPath": "/x.mp4"})


def _finish(monkeypatch, tmp_path, post_state=None, ffmpeg="ffmpeg", exists=True):
    clip = tmp_path / "Replay.mp4"
    if exists:
        clip.write_bytes(b"x")
    done = []
    monkeypatch.setattr(tray_tracks, "find_ffmpeg", lambda: ffmpeg)
    monkeypatch.setattr(tray_tracks, "finish_clip", lambda *args: done.append(("clip", args)))
    monkeypatch.setattr(tray_tracks, "finish_post_save", lambda *args: done.append(("post", args)))
    options = {"naming": tray_tracks.clip_naming.DEFAULTS}
    tray_tracks.ClipFinisher._finish(str(clip), "snapshot", options, post_state)
    return clip, done


def test_no_ffmpeg_leaves_the_clip_as_it_is(monkeypatch, tmp_path):
    clip, done = _finish(monkeypatch, tmp_path, ffmpeg=None)
    assert done == [] and clip.exists()


def test_a_clip_gone_before_it_was_finished_is_skipped(monkeypatch, tmp_path):
    _clip, done = _finish(monkeypatch, tmp_path, exists=False)
    assert done == []


def test_a_post_clip_save_is_finished_under_obss_name(monkeypatch, tmp_path):
    state = {"pressed_at": 1}
    clip, done = _finish(monkeypatch, tmp_path, post_state=state)
    (kind, args), = done
    assert kind == "post" and args[:3] == (str(clip), "snapshot", state) and clip.exists()


def test_a_failure_finishing_a_clip_stays_on_its_worker(monkeypatch, tmp_path):
    def fail(*_args):
        raise RuntimeError("ffmpeg bug")

    clip = tmp_path / "Replay.mp4"
    clip.write_bytes(b"x")
    monkeypatch.setattr(tray_tracks, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(tray_tracks, "finish_clip", fail)
    tray_tracks.ClipFinisher._finish(str(clip), "snapshot", {"naming": tray_tracks.clip_naming.DEFAULTS})


def test_quitting_waits_for_the_clip_being_finished(monkeypatch, tmp_path):
    release = threading.Event()
    monkeypatch.setattr(tray_tracks.ClipFinisher, "_finish", staticmethod(lambda *_args: release.wait(10)))
    finisher = tray_tracks.ClipFinisher(types.SimpleNamespace(snapshot=lambda: "snapshot"), enabled=lambda: True)
    finisher.on_replay_saved({"savedReplayPath": str(tmp_path / "Replay.mp4")})
    assert finisher.wait(0.05) is False
    release.set()
    assert finisher.wait(5) is True


def test_a_clip_left_half_finished_is_finished_at_the_next_start(monkeypatch, tmp_path):
    left, done, busy = (tmp_path / f"{name}.mp4" for name in ("left", "done", "busy"))
    for clip in (left, done, busy):
        clip.write_bytes(b"x")
        assert tray_tracks.clip_claim.claim(str(clip), "tray")
    tray_tracks.clip_claim.note(str(done), str(done), tray_tracks.clip_claim.DONE)
    assert tray_tracks.clip_claim.unfinished("tray", lambda pid: True) == []  # that tray is still at it
    finished = []
    monkeypatch.setattr(tray_tracks, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(tray_tracks.clip_post, "read_state", lambda **_k: None)
    monkeypatch.setattr(tray_tracks, "finish_interrupted", lambda path, *_a: finished.append(path) or True)
    busy.unlink()
    finisher = tray_tracks.ClipFinisher(None, enabled=lambda: True)
    finisher.resume_unfinished(alive=lambda pid: False)
    assert finisher.wait(5)
    assert len(finished) == 1 and not left.exists() and os.path.isfile(finished[0])  # named, and given its copies
    assert tray_tracks.clip_claim.unfinished("tray", lambda pid: False) == [str(busy)]


@needs_ffmpeg
@pytest.mark.parametrize("has_extra", [False, True])
def test_resume_named_post_clip(tmp_path, monkeypatch, has_extra):
    save = clip_with_three_tracks(tmp_path, Recording(shift_ms=0))
    saved = str(save)
    state = {"pressed_at": 1000, "requested_at": 1001, "clip_seconds": 1}
    options = {"naming": tray_tracks.clip_naming.DEFAULTS, "reexport": False}
    claims = tray_tracks.clip_claim
    assert claims.claim(saved, "tray", recovery={"options": options, "post_state": state})
    named = str(save.rename(tmp_path / "named.mp4"))
    claims.note(saved, named, claims.NAMED)
    extra = tray_tracks.clip_naming.extra_path(named, options["naming"])
    if has_extra:
        info = clip_edit.probe(SYSTEM_FFMPEG, named)
        assert tray_tracks.clip_post.make_extra(SYSTEM_FFMPEG, named, extra, 3, info["duration"] - 1, state, print)
        before = os.stat(extra).st_mtime_ns
    monkeypatch.setattr(tray_tracks, "find_ffmpeg", lambda: SYSTEM_FFMPEG)
    monkeypatch.setattr(tray_tracks.clip_post, "read_state", lambda **kw: pytest.fail("the next press"))
    finisher = tray_tracks.ClipFinisher(None)
    # Simulate losing power after the cut, just before marking it done.
    with monkeypatch.context() as m:
        m.setattr(claims, "note", lambda *args: None)
        finisher._resume([saved])
    cut_version = claims.file_version(named)
    assert len(clip_edit.probe(SYSTEM_FFMPEG, named)["audio"]) == 1
    finisher._resume([saved])
    assert claims.file_version(named) == cut_version
    assert claims.status(saved)["stage"] == claims.DONE
    assert claims.status(saved)["clip"] == named
    assert len(clip_edit.probe(SYSTEM_FFMPEG, named)["audio"]) == 1
    assert clip_edit.probe(SYSTEM_FFMPEG, extra)["duration"] > clip_edit.probe(SYSTEM_FFMPEG, named)["duration"]
    if has_extra:
        assert os.stat(extra).st_mtime_ns == before


def test_failed_recovery_retries_until_success(tmp_path, monkeypatch):
    path = str(tmp_path / "clip.mp4")
    (tmp_path / "clip.mp4").touch()
    claims = tray_tracks.clip_claim
    assert claims.claim(path, "tray")
    claims.note(path, path, claims.NAMED)
    finisher = tray_tracks.ClipFinisher(None)
    monkeypatch.setattr(tray_tracks, "find_ffmpeg", lambda: None)
    finisher._resume([path])
    assert claims.status(path)["stage"] == claims.NAMED
    monkeypatch.setattr(tray_tracks, "find_ffmpeg", lambda: "ffmpeg")

    def fail(*args):
        raise OSError("drive disconnected")

    monkeypatch.setattr(tray_tracks, "finish_interrupted", fail)
    finisher._resume([path])
    assert claims.status(path)["stage"] == claims.NAMED
    for result in (False, True):
        monkeypatch.setattr(tray_tracks, "finish_interrupted", lambda *args, ok=result: ok)
        finisher._resume([path])
        assert claims.status(path)["stage"] == (claims.DONE if result else claims.NAMED)
