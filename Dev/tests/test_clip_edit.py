"""clip_edit.py: probing, edit projects, export filter graphs and commands -
plus real exports with ffmpeg (CLIPEM_FFMPEG picks a specific build, e.g.
ClipEm's bundled one from Dev/dist/ffmpeg)."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time

import pytest
from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import clip_edit  # noqa: E402

PROBE_SPLIT = """Input #0, matroska,webm, from 'clip-tracks.mkv':
  Metadata:
    ENCODER         : Lavf62.3.100
  Duration: 00:00:10.02, start: 0.000000, bitrate: 2000 kb/s
  Stream #0:0: Video: h264 (High), yuv420p(progressive), 1920x1080 [SAR 1:1 DAR 16:9], 60 fps, 60 tbr, 1k tbn
      Metadata:
        DURATION        : 00:00:10.000000000
  Stream #0:1: Audio: aac (LC), 48000 Hz, stereo, fltp (default)
      Metadata:
        title           : Mix
  Stream #0:2: Audio: aac (LC), 48000 Hz, stereo, fltp
      Metadata:
        title           : Mic
  Stream #0:3: Audio: aac (LC), 48000 Hz, stereo, fltp
      Metadata:
        title           : Desktop
  Stream #0:4: Audio: aac (LC), 48000 Hz, stereo, fltp
      Metadata:
        title           : Firefox
"""

PROBE_PLAIN = """Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'clip.mp4':
  Duration: 00:01:02.50, start: 0.000000, bitrate: 18000 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(tv, bt709, progressive), 2560x1440, 17800 kb/s, 59.94 fps, 59.94 tbr, 90k tbn (default)
      Metadata:
        handler_name    : VideoHandler
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), 48000 Hz, stereo, fltp, 160 kb/s (default)
      Metadata:
        handler_name    : SoundHandler
"""


def _info(text=PROBE_SPLIT):
    return clip_edit.parse_probe(text)


# ---------------------------------------------------------------------------
# Probing and projects
# ---------------------------------------------------------------------------

def test_probe_reads_video_and_named_audio_tracks():
    info = _info()
    assert info["duration"] == pytest.approx(10.02)
    assert (info["width"], info["height"], info["fps"], info["video_codec"]) == (1920, 1080, 60.0, "h264")
    assert [(t["index"], t["title"], t["codec"]) for t in info["audio"]] == [
        (0, "Mix", "aac"), (1, "Mic", "aac"), (2, "Desktop", "aac"), (3, "Firefox", "aac"),
    ]
    assert clip_edit.is_split_layout(info)


def test_probe_of_a_plain_clip():
    info = _info(PROBE_PLAIN)
    assert info["duration"] == pytest.approx(62.5)
    assert (info["width"], info["height"], info["fps"]) == (2560, 1440, 59.94)
    assert [(t["index"], t["title"]) for t in info["audio"]] == [(0, None)]
    assert not clip_edit.is_split_layout(info)
    assert clip_edit.output_track_titles(info) == ["Track 1"]


def test_probe_rejects_a_file_without_video():
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", "garbage.txt: Invalid data found")
    with pytest.raises(ValueError):
        clip_edit.probe("ffmpeg", "garbage.txt", run=run)


def test_default_project_keeps_everything():
    project = clip_edit.default_project(_info())
    assert project["keep"] == [[0.0, 10.02]]
    assert [t["index"] for t in project["tracks"]] == [0, 1, 2, 3]
    assert clip_edit.normalize_project(project, _info()) == project


def test_normalize_cleans_up_whatever_the_page_sends():
    project = {
        "keep": [[5, 7], [-3, 2], [6.5, 8], [9.99, 9.995], "junk", [8, None]],
        "tracks": [
            {"index": 1, "volume_db": 99, "offset": -100, "muted": 1,
             "regions": [{"start": 4, "end": 2, "db": -500}, {"start": 1, "end": 3, "db": "x"}, "junk"]},
            {"index": 42, "volume_db": 3},
        ],
    }
    clean = clip_edit.normalize_project(project, _info())
    assert clean["keep"] == [[0.0, 2.0], [5.0, 8.0]]
    mic = clean["tracks"][1]
    assert mic["volume_db"] == clip_edit.MAX_GAIN_DB and mic["offset"] == -clip_edit.MAX_OFFSET_SECONDS
    assert mic["muted"] is True
    assert mic["regions"] == [{"start": 1.0, "end": 3.0, "db": 0.0, "channel": None},
                              {"start": 2.0, "end": 4.0, "db": -60.0, "channel": None}]
    assert [t["index"] for t in clean["tracks"]] == [0, 1, 2, 3]  # no track 42
    assert clip_edit.kept_duration(clean) == pytest.approx(5.0)
    assert clean["version"] == clip_edit.PROJECT_VERSION and "mix_source" not in clean


def test_version_1_projects_that_rebuilt_the_mix_now_mute_it():
    info = _info()
    edited_mic = {"version": 1, "tracks": [{"index": 1, "volume_db": 3}]}
    assert clip_edit.normalize_project(edited_mic, info)["tracks"][0]["muted"]  # always rebuilt then
    assert clip_edit.normalize_project({**edited_mic, "mix_source": "tracks"}, info)["tracks"][0]["muted"]
    assert not clip_edit.normalize_project({**edited_mic, "mix_source": "mix"}, info)["tracks"][0]["muted"]
    assert not clip_edit.normalize_project({"version": 1}, info)["tracks"][0]["muted"]
    assert not clip_edit.normalize_project({**edited_mic, "version": 2}, info)["tracks"][0]["muted"]


def test_unique_path_never_overwrites(tmp_path):
    (tmp_path / "a-edit.mp4").write_text("")
    (tmp_path / "a-edit-2.mp4").write_text("")
    assert clip_edit.unique_path(str(tmp_path), "a-edit", ".mp4") == str(tmp_path / "a-edit-3.mp4")
    assert clip_edit.unique_path(str(tmp_path), "b-edit", ".mp4") == str(tmp_path / "b-edit.mp4")


# ---------------------------------------------------------------------------
# Filter graphs
# ---------------------------------------------------------------------------

def test_trim_only_graph_has_no_concat():
    info = _info(PROBE_PLAIN)
    project = clip_edit.default_project(info)
    project["keep"] = [[2.0, 30.0]]
    graph, vout, audio = clip_edit.build_graph(project, info, audio="mix")
    assert "concat" not in graph and "split" not in graph
    assert "trim=start=2:end=30" in graph and "atrim=start=2:end=30" in graph
    assert vout.startswith("vout") and len(audio) == 1


def test_cuts_gain_and_offset_in_a_split_clip():
    info = _info()
    project = clip_edit.default_project(info)
    project["keep"] = [[0.0, 3.0], [5.0, 10.0]]
    project["tracks"][0]["muted"] = True  # the mix is rebuilt from Mic + Desktop
    project["tracks"][0]["regions"] = [{"start": 1.0, "end": 2.0, "db": -6.0}]
    project["tracks"][1]["offset"] = 0.5
    project["tracks"][1]["regions"] = [{"start": 6.0, "end": 8.0, "db": 6.0}]
    project["tracks"][2]["offset"] = -0.25
    project["tracks"][3]["muted"] = True
    graph, _vout, audio = clip_edit.build_graph(project, info, audio="tracks")
    assert "[0:a:0]" not in graph  # the recorded mix is rebuilt, not used
    assert "adelay=delays=500:all=1" in graph and "atrim=start=0.25" in graph
    assert "volume=enable='between(t,6,8)':volume=6dB" in graph
    assert "amix=inputs=2:normalize=0" in graph
    assert "volume=enable='between(t,1,2)':volume=-6dB" not in graph
    assert "volume=0" in graph  # Firefox muted
    assert graph.count("concat=n=2:v=0:a=1") == 4  # mix, Mic, Desktop, Firefox
    assert graph.count("concat=n=2:v=1:a=0") == 1
    assert "afade=t=out:st=2.99:d=0.01" in graph and "afade=t=in:d=0.01" in graph
    assert len(audio) == 4
    assert clip_edit.output_track_titles(info) == ["Mix", "Mic", "Desktop", "Firefox"]
    _graph, _vout, mix_only = clip_edit.build_graph(project, info, audio="mix")
    assert len(mix_only) == 1


def test_split_clip_with_the_mix_on_uses_the_recorded_mix():
    info = _info()
    project = clip_edit.default_project(info)
    project["tracks"][1]["regions"] = [{"start": 6.0, "end": 8.0, "db": 6.0}]
    project["tracks"][0]["volume_db"] = -60.0  # silent, but the Mix is still what's used
    assert clip_edit.mix_inputs(project, info) == [0]
    graph, _vout, audio = clip_edit.build_graph(project, info, audio="mix")
    assert "[0:a:0]" in graph and "[0:a:1]" not in graph and "amix" not in graph
    assert "volume=0" in graph and len(audio) == 1
    graph, _vout, audio = clip_edit.build_graph(project, info, audio="tracks")
    assert "amix" not in graph and "volume=enable='between(t,6,8)':volume=6dB" in graph  # Mic's own track
    assert len(audio) == 4


def test_split_clip_with_desktop_muted_mixes_each_app():
    info = _info()
    project = clip_edit.default_project(info)
    project["tracks"][0]["muted"] = True
    project["tracks"][2]["muted"] = True
    assert clip_edit.mix_inputs(project, info) == [1, 3]  # Mic + Firefox
    graph, _vout, audio = clip_edit.build_graph(project, info, audio="mix")
    assert "[0:a:0]" not in graph and "[0:a:2]" not in graph
    assert "[0:a:1]" in graph and "[0:a:3]" in graph and "amix=inputs=2" in graph
    assert len(audio) == 1
    _graph, _vout, audio = clip_edit.build_graph(project, info, audio="tracks")
    assert len(audio) == 4  # the mix, then Mic, Desktop (muted) and Firefox
    project["tracks"][0]["muted"] = False
    assert clip_edit.mix_inputs(project, info) == [0]  # the Mix already has the apps in it


def test_what_is_heard_is_what_is_mixed():
    info = _info()
    project = clip_edit.default_project(info)
    tracks = project["tracks"]
    tracks[0]["muted"] = True
    assert clip_edit.mix_inputs(project, info) == [1, 2]
    tracks[1]["muted"] = True
    assert clip_edit.mix_inputs(project, info) == [2]
    graph, _vout, _audio = clip_edit.build_graph(project, info, audio="mix")
    assert "amix" not in graph and "[0:a:2]" in graph
    tracks[2]["muted"] = tracks[3]["muted"] = True
    assert clip_edit.mix_inputs(project, info) == [0]  # nothing on: the muted Mix, silence
    tracks[0]["muted"] = tracks[1]["muted"] = False
    assert clip_edit.mix_inputs({**project, "solo": [3, 1, 3, 99]}, info) == [1, 3]  # solo, as played
    plain = clip_edit.default_project(_info(PROBE_PLAIN))
    assert clip_edit.mix_inputs(plain, _info(PROBE_PLAIN)) == [0]


def test_level_runs_first_on_each_leveled_track_and_limits_the_mix():
    info = _info()
    project = clip_edit.default_project(info)
    project["tracks"][0]["muted"] = True  # Mic + Desktop
    project["tracks"][1]["level"] = True
    project["tracks"][1]["volume_db"] = 3
    project = clip_edit.normalize_project(project, info)
    assert project["tracks"][1]["level"] is True and project["tracks"][2]["level"] is False
    graph, _vout, _audio = clip_edit.build_graph(project, info, audio="mix")
    mic = next(line for line in graph.split(";") if line.startswith("[0:a:1]"))
    # The track's volume first, then Level Out Audio evens out the result - once.
    assert mic.index("volume=3dB") < mic.index("loudnorm=I=-14:TP=-1.5") and mic.count("volume=3dB") == 1
    muted = clip_edit.normalize_project(project, info)
    muted["tracks"][1]["volume_db"] = clip_edit.MUTE_DB  # the slider's "muted" end still silences it
    line = next(x for x in clip_edit.build_graph(muted, info, audio="mix")[0].split(";") if x.startswith("[0:a:1]"))
    assert line.index("loudnorm") < line.index("volume=0")
    assert graph.count("loudnorm") == 1 and "alimiter" in graph
    project["tracks"][1]["level"] = False
    assert "alimiter" not in clip_edit.build_graph(project, info, audio="mix")[0]
    project["tracks"][1].update(level=True, muted=True)  # a muted track isn't leveled
    assert "loudnorm" not in clip_edit.build_graph(project, info, audio="tracks")[0]


def test_probe_reads_channel_counts():
    assert clip_edit._channel_count(", 48000 Hz, stereo, fltp, 128 kb/s") == 2
    assert clip_edit._channel_count(", 48000 Hz, mono, fltp") == 1
    assert clip_edit._channel_count(", 48000 Hz, 5.1(side), fltp") == 6
    assert clip_edit._channel_count(", 44100 Hz, 3 channels, s16") == 3
    assert clip_edit._channel_count(" (default)") == 2  # unknown: treated as stereo


def test_mono_and_one_channel_changes():
    info = _info()
    info["audio"][3]["channels"] = 1
    project = clip_edit.default_project(info)
    project["tracks"][0]["muted"] = True
    mic = project["tracks"][1]
    mic["mono"] = True
    mic["regions"] = [{"start": 1, "end": 2, "db": -6, "channel": 0}, {"start": 3, "end": 4, "db": 3},
                      {"start": 5, "end": 6, "db": 2, "channel": True}]
    project["tracks"][3].update(mono=True, regions=[{"start": 1, "end": 2, "db": -6, "channel": 1}])
    project = clip_edit.normalize_project(project, info)
    mic = project["tracks"][1]
    assert mic["mono"] is True and [r["channel"] for r in mic["regions"]] == [0, None, None]
    assert project["tracks"][3]["mono"] is False and project["tracks"][3]["regions"][0]["channel"] is None
    assert clip_edit.uses_channels(project)
    graph, _vout, _audio = clip_edit.build_graph(project, info, audio="mix")
    lines = graph.split(";")
    split = next(line for line in lines if line.startswith("[0:a:1]"))
    assert clip_edit.MONO_PAN in split and split.index("pan=") < split.index("volume=enable")
    assert "between(t,3,4)" in split and "channelsplit=channel_layout=stereo" in split
    left = [line for line in lines if "between(t,1,2)" in line]
    assert len(left) == 1 and "channelsplit" not in left[0]  # only on the left side, after the split
    assert sum("join=inputs=2" in line for line in lines) == 1
    mic["mono"] = False
    mic["regions"] = [r for r in mic["regions"] if r["channel"] is None]
    assert not clip_edit.uses_channels({"tracks": [mic]})


def test_noise_gate_comes_before_level_and_mono():
    info = _info()
    project = clip_edit.default_project(info)
    project["tracks"][0]["muted"] = True
    project["tracks"][1].update(level=True, gate_db=-47.6, mono=True)
    project["tracks"][2]["gate_db"] = True  # not a number: off
    project = clip_edit.normalize_project(project, info)
    assert project["tracks"][1]["gate_db"] == -48 and project["tracks"][2]["gate_db"] is None
    assert clip_edit.normalize_project({"tracks": [{"index": 1, "gate_db": -500}]}, info)["tracks"][1]["gate_db"] == (
        clip_edit.GATE_MIN_DB)
    graph, _vout, _audio = clip_edit.build_graph(project, info, audio="mix")
    mic = next(line for line in graph.split(";") if line.startswith("[0:a:1]"))
    # Gate first: Level would lift the noise far above any threshold.
    assert mic.index("agate=threshold=0.003981") < mic.index("loudnorm") < mic.index("pan=")
    preview = clip_edit.track_audio_command("ffmpeg", "x", 1, "aac", "o", gate_db=-48)
    assert "copy" not in preview and preview[preview.index("-c:a") + 1] == "aac"  # re-encoded with the gate
    assert "agate" in " ".join(clip_edit.peaks_command("ffmpeg", "x", 1, gate_db=-48))


def test_gate_presets_sit_between_noise_and_speech():
    presets = clip_edit.gate_presets(-75.4, -49.3)  # a real, quiet ClipEm mic track
    assert presets == {"light": -65, "normal": -61, "strong": -57}
    close = clip_edit.gate_presets(-50.0, -44.0)  # barely any gap: never within 6 dB of the speech
    assert all(value <= -50 for value in close.values())
    assert clip_edit.gate_presets(-120.0, -100.0)["light"] == clip_edit.GATE_MIN_DB


def test_crop_is_cleaned_up_and_exported_before_scaling():
    info = _info()  # 1920x1080
    norm = clip_edit.normalize_crop
    assert norm({"x": 101, "y": 51, "w": 641, "h": 361}, info) == {"x": 100, "y": 50, "w": 640, "h": 360}
    assert norm({"x": -50, "y": 0, "w": 5000, "h": 10}, info) == {"x": 0, "y": 0, "w": 1920, "h": 64}
    assert norm({"x": 0, "y": 0, "w": 1920, "h": 1080}, info) is None  # the whole frame
    assert norm({"x": "a"}, info) is None and norm(None, info) is None
    project = clip_edit.normalize_project({"crop": {"x": 320, "y": 180, "w": 640, "h": 360}}, info)
    assert clip_edit.cropped_info(info, project)["height"] == 360
    graph, _vout, _audio = clip_edit.build_graph(project, info, video_height=240, audio=None)
    assert graph.index("crop=640:360:320:180") < graph.index("scale=-2:240")
    assert clip_edit.discord_settings(clip_edit.cropped_info(info, project), 10)["height"] == 360  # never scaled up


def test_peaks_by_channel():
    import array
    frames = array.array("h", [32767, 0] * 40 + [0, -16384] * 40)  # left loud, then right half
    if sys.byteorder == "big":
        frames.byteswap()
    left, right = clip_edit.peaks_by_channel(frames.tobytes(), sample_rate=40, per_second=1, channels=2)
    assert left == [255, 0] and right == [0, 127]


def test_every_filter_output_is_used_exactly_once():
    import re
    for info, audio, muted in [(_info(text), audio, muted) for text in (PROBE_SPLIT, PROBE_PLAIN)
                               for audio in ("tracks", "mix", None) for muted in ((), (0,), (0, 2))]:
        project = clip_edit.default_project(info)
        for index in muted:
            if index < len(project["tracks"]):
                project["tracks"][index]["muted"] = True
        project["keep"] = [[0.0, 3.0], [4.0, 6.0], [7.0, 10.0]]
        project["tracks"][-1]["regions"] = [{"start": 1.0, "end": 2.0, "db": -6.0, "channel": 0}]
        graph, vout, outs = clip_edit.build_graph(project, info, video_height=720, audio=audio)
        produced, consumed = [], []
        for line in graph.split(";"):
            match = re.fullmatch(r"((?:\[[^\]]+\])+)([^\[]+)((?:\[[^\]]+\])*)", line)
            assert match, line
            consumed += re.findall(r"\[([^\]]+)\]", match.group(1))
            produced += re.findall(r"\[([^\]]+)\]", match.group(3))
        internal = [label for label in consumed if not label.startswith("0:")]
        assert sorted(internal + [vout] + outs) == sorted(produced)
        assert len(set(consumed)) == len(consumed)


# ---------------------------------------------------------------------------
# Export settings
# ---------------------------------------------------------------------------

def test_discord_size_and_resolution():
    info = _info()
    short = clip_edit.discord_settings(info, 20)
    total_bytes = (short["video_kbps"] + short["audio_kbps"]) * 1000 / 8 * 20
    assert total_bytes <= 20_000_000 * clip_edit.SIZE_HEADROOM
    assert short["height"] == 1080 and short["fps"] <= 30 and not short["too_long"]
    medium = clip_edit.discord_settings(info, 90)
    assert medium["height"] == 1080 and medium["video_kbps"] < short["video_kbps"]
    long = clip_edit.discord_settings(info, 900)
    assert long["too_long"] and long["height"] == 1080
    assert long["video_kbps"] == clip_edit.DISCORD_MIN_VIDEO_KBPS
    low = clip_edit.discord_settings(_info(PROBE_PLAIN.replace("2560x1440", "854x480")), 20)
    assert low["height"] == 480  # never scaled up


def test_custom_settings_only_allow_offered_options():
    info = _info()
    options = clip_edit.custom_options(info)
    assert options["heights"] == [1080, 720, 480]  # never above the source
    assert all(f <= info["fps"] + 0.5 for f in options["fps"])
    settings = clip_edit.custom_settings(info, 720, None, 8000)
    assert settings["height"] == 720 and settings["fps"] == info["fps"] and settings["video_kbps"] == 8000
    source = clip_edit.custom_settings(info, None, None, 4000)
    assert source["height"] == info["height"]
    for bad in [(1440, None, 8000), (None, 7, 8000), (None, None, 1234)]:
        with pytest.raises(ValueError):
            clip_edit.custom_settings(info, *bad)
    steps = clip_edit.two_pass_commands("ffmpeg", "in.mp4", clip_edit.default_project(info), info, settings,
                                        "out.mp4", "pass")
    assert "8000k" in steps[1][0] and any("scale=-2:720" in arg for arg in steps[1][0])


def test_full_quality_writes_mkv_then_mp4_for_multitrack():
    info = _info()
    project = clip_edit.default_project(info)
    steps = clip_edit.full_quality_commands("ffmpeg", "in.mkv", project, info, "out.mkv", "out.mp4")
    assert [label for _cmd, label, _w in steps] == ["Encoding", "Saving MP4"]
    encode = steps[0][0]
    assert encode[-3:] == ["-f", "matroska", "out.mkv"] and "-crf" in encode
    assert "title=Firefox" in encode
    assert steps[1][0][-3:] == ["-f", "mp4", "out.mp4"] and "copy" in steps[1][0]
    single = clip_edit.full_quality_commands("ffmpeg", "in.mp4", clip_edit.default_project(_info(PROBE_PLAIN)),
                                             _info(PROBE_PLAIN), "out.mkv", "out.mp4")
    assert len(single) == 1 and single[0][0][-1] == "out.mp4"


def test_progress_lines():
    assert clip_edit.parse_progress_seconds("out_time_us=2500000\n") == 2.5
    assert clip_edit.parse_progress_seconds("out_time_ms=1000000") == 1.0
    assert clip_edit.parse_progress_seconds("out_time_us=N/A") is None
    assert clip_edit.parse_progress_seconds("frame=12") is None


def test_peaks_from_pcm():
    import array
    samples = array.array("h", [0, 100, -32767, 5] * 10 + [16384] * 40)
    if sys.byteorder == "big":
        samples.byteswap()
    peaks = clip_edit.peaks_from_pcm(samples.tobytes(), sample_rate=40, per_second=1)
    assert peaks == [255, 127]


# ---------------------------------------------------------------------------
# The export job
# ---------------------------------------------------------------------------

class FakeProc:
    def __init__(self, lines, returncode=0, stderr="", hold=None):
        self._lines, self.returncode_final, self._stderr, self._hold = lines, returncode, stderr, hold
        self.returncode = None
        self.stderr = self
        self.stdout = iter(self._gen())
        self.terminated = False

    def _gen(self):
        yield from self._lines
        if self._hold:
            self._hold.wait(5)

    def read(self):
        return self._stderr

    def poll(self):
        return self.returncode

    def wait(self):
        self.returncode = -15 if self.terminated else self.returncode_final
        return self.returncode

    def terminate(self):
        self.terminated = True
        if self._hold:
            self._hold.set()


def _wait(job):
    for _ in range(250):
        if not job.running():
            return
        threading.Event().wait(0.02)


def test_export_job_renames_outputs_only_when_everything_worked(tmp_path):
    partial, final = tmp_path / ".x.partial", tmp_path / "x-edit.mp4"

    def popen(cmd, **kwargs):
        partial.write_text("video")
        return FakeProc(["out_time_us=5000000\n", "progress=end\n"])

    job = clip_edit.ExportJob(popen=popen)
    assert job.start([(["ffmpeg"], "Encoding", 1.0)], {str(partial): str(final)}, total_seconds=10)
    _wait(job)
    assert job.status["state"] == "done" and job.status["files"] == ["x-edit.mp4"]
    assert final.read_text() == "video" and not partial.exists()


def test_export_job_reports_ffmpeg_errors_and_cleans_up(tmp_path):
    partial, final = tmp_path / ".x.partial", tmp_path / "x-edit.mp4"

    def popen(cmd, **kwargs):
        partial.write_text("half")
        return FakeProc([], returncode=1, stderr="Invalid argument")

    job = clip_edit.ExportJob(popen=popen)
    job.start([(["ffmpeg"], "Encoding", 1.0)], {str(partial): str(final)}, total_seconds=10)
    _wait(job)
    assert job.status["state"] == "error" and "Invalid argument" in job.status["message"]
    assert not partial.exists() and not final.exists()


def test_export_job_cancel(tmp_path):
    hold = threading.Event()
    procs = []

    def popen(cmd, **kwargs):
        procs.append(FakeProc(["out_time_us=1000000\n"], hold=hold))
        return procs[-1]

    job = clip_edit.ExportJob(popen=popen)
    job.start([(["a"], "Analysing", 0.5), (["b"], "Encoding", 0.5)], {}, total_seconds=10)
    assert not job.start([(["c"], "x", 1.0)], {}, 1)  # one at a time
    for _ in range(100):
        if procs:
            break
        threading.Event().wait(0.02)
    job.cancel()
    _wait(job)
    assert job.status["state"] == "cancelled" and len(procs) == 1 and procs[0].terminated


# ---------------------------------------------------------------------------
# Real exports
# ---------------------------------------------------------------------------

FFMPEG = os.environ.get("CLIPEM_FFMPEG") or shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")
TITLES = ("Mix", "Mic", "Desktop", "Firefox", "Track 5 (unused)", "Track 6 (unused)")


@pytest.fixture(scope="module")
def tracks_clip(tmp_path_factory):
    """A 10 s 720p60 clip with 6 named sine-tone tracks, like a -tracks.mkv.
    Made with the system ffmpeg (ClipEm's build has no lavfi or test sources)."""
    maker = shutil.which("ffmpeg")
    if not maker:
        pytest.skip("needs a system ffmpeg to make the test clip")
    path = tmp_path_factory.mktemp("clip") / "clip-tracks.mkv"
    cmd = [maker, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=60:d=10"]
    for number in range(6):
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={220 + 110 * number}:duration=10:sample_rate=48000"]
    cmd += ["-map", "0:v"] + [arg for n in range(1, 7) for arg in ("-map", f"{n}:a")]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-ac", "2"]
    for number, title in enumerate(TITLES):
        cmd += [f"-metadata:s:a:{number}", f"title={title}"]
    subprocess.run(cmd + [str(path)], check=True)
    return path


def _run(steps):
    for cmd, _label, _weight in steps:
        result = subprocess.run(cmd, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


@needs_ffmpeg
def test_real_full_quality_export(tracks_clip, tmp_path):
    missing = clip_edit.missing_features(FFMPEG)
    if missing:
        pytest.skip(f"this ffmpeg lacks {missing}")
    info = clip_edit.probe(FFMPEG, str(tracks_clip))
    assert [t["title"] for t in info["audio"]] == list(TITLES)
    project = clip_edit.default_project(info)
    project["keep"] = [[0.0, 3.0], [5.0, 10.0]]
    project["tracks"][1]["regions"] = [{"start": 6, "end": 8, "db": 6}]
    project["tracks"][2]["offset"] = 0.5
    project = clip_edit.normalize_project(project, info)
    mkv, mp4 = tmp_path / "out.mkv", tmp_path / "out.mp4"
    _run(clip_edit.full_quality_commands(FFMPEG, str(tracks_clip), project, info, str(mkv), str(mp4)))
    out = clip_edit.probe(FFMPEG, str(mkv))
    assert out["duration"] == pytest.approx(8.0, abs=0.1)
    assert [t["title"] for t in out["audio"]] == ["Mix", "Mic", "Desktop", "Firefox",
                                                  "Track 5 (unused)", "Track 6 (unused)"]
    mp4_info = clip_edit.probe(FFMPEG, str(mp4))
    assert len(mp4_info["audio"]) == 1 and mp4_info["duration"] == pytest.approx(8.0, abs=0.1)


@needs_ffmpeg
def test_real_discord_export_fits(tracks_clip, tmp_path):
    if clip_edit.missing_features(FFMPEG):
        pytest.skip("this ffmpeg lacks the editor's filters")
    info = clip_edit.probe(FFMPEG, str(tracks_clip))
    project = clip_edit.default_project(info)
    out = tmp_path / "out.mp4"
    _run(clip_edit.discord_commands(FFMPEG, str(tracks_clip), project, info, str(out), str(tmp_path / "pass")))
    assert 0 < out.stat().st_size <= 20_000_000
    assert len(clip_edit.probe(FFMPEG, str(out))["audio"]) == 1


@needs_ffmpeg
def test_real_preview_audio_and_peaks(tracks_clip, tmp_path):
    info = clip_edit.probe(FFMPEG, str(tracks_clip))
    m4a = clip_edit.track_audio(FFMPEG, str(tracks_clip), info, 3, str(tmp_path / "t3.m4a"))
    assert os.path.getsize(m4a) > 1000
    if "s16le" in clip_edit.missing_features(FFMPEG):
        pytest.skip("this ffmpeg can't write raw PCM")
    data = clip_edit.track_peaks(FFMPEG, str(tracks_clip), 1, str(tmp_path / "p1.json"))
    assert data["per_second"] == clip_edit.PEAKS_PER_SECOND
    assert abs(len(data["peaks"]) - 10 * clip_edit.PEAKS_PER_SECOND) <= 2
    assert max(data["peaks"]) > 20
    assert json.loads((tmp_path / "p1.json").read_text()) == data


def _integrated_lufs(path):
    result = subprocess.run([shutil.which("ffmpeg"), "-hide_banner", "-nostats", "-i", str(path),
                             "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True)
    return float(result.stderr.rsplit("I:", 1)[1].split("LUFS")[0])


@needs_ffmpeg
def test_real_level_reaches_the_target(tracks_clip, tmp_path):
    found = clip_edit.ffmpeg_features(FFMPEG)
    if not all(name in found for name in clip_edit.LEVEL_FILTERS) or clip_edit.missing_features(FFMPEG, found=found):
        pytest.skip("this ffmpeg can't level audio")
    info = clip_edit.probe(FFMPEG, str(tracks_clip))
    m4a = clip_edit.track_audio(FFMPEG, str(tracks_clip), info, 1, str(tmp_path / "t1.m4a"), level=True)
    assert _integrated_lufs(m4a) == pytest.approx(clip_edit.LEVEL_TARGET_LUFS, abs=1.0)
    project = clip_edit.default_project(info)
    project["tracks"][0]["muted"] = True
    project["tracks"][1]["level"] = project["tracks"][2]["level"] = True
    mkv, mp4 = tmp_path / "out.mkv", tmp_path / "out.mp4"
    _run(clip_edit.full_quality_commands(FFMPEG, str(tracks_clip), project, info, str(mkv), str(mp4)))
    assert clip_edit.probe(FFMPEG, str(mp4))["duration"] == pytest.approx(10.0, abs=0.1)


@needs_ffmpeg
def test_real_mono_and_left_only_export(tracks_clip, tmp_path):
    found = clip_edit.ffmpeg_features(FFMPEG)
    if not all(name in found for name in clip_edit.CHANNEL_FILTERS) or clip_edit.missing_features(FFMPEG, found=found):
        pytest.skip("this ffmpeg can't split channels")
    info = clip_edit.probe(FFMPEG, str(tracks_clip))
    assert all(track["channels"] == 2 for track in info["audio"])
    project = clip_edit.default_project(info)
    project["tracks"][0]["muted"] = True
    project["tracks"][1]["mono"] = True
    project["tracks"][2]["regions"] = [{"start": 2, "end": 4, "db": -60, "channel": 0}]
    project = clip_edit.normalize_project(project, info)
    mkv, mp4 = tmp_path / "out.mkv", tmp_path / "out.mp4"
    _run(clip_edit.full_quality_commands(FFMPEG, str(tracks_clip), project, info, str(mkv), str(mp4)))
    assert clip_edit.probe(FFMPEG, str(mp4))["audio"][0]["channels"] == 2
    data = clip_edit.track_peaks(FFMPEG, str(mkv), 2, str(tmp_path / "desktop.json"), channels=2)
    left, right = data["channels"]
    per = data["per_second"]
    assert max(left[int(2.5 * per):int(3.5 * per)]) < 5 < min(right[int(2.5 * per):int(3.5 * per)])


@needs_ffmpeg
def test_real_noise_gate_turns_down_the_quiet_part(tmp_path):
    if "agate" not in clip_edit.ffmpeg_features(FFMPEG):
        pytest.skip("this ffmpeg has no noise gate")
    maker = shutil.which("ffmpeg")
    clip = tmp_path / "speech.mkv"
    # 2 s of hiss (about -34 dB), then 2 s of a loud tone.
    subprocess.run([maker, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "anoisesrc=d=2:a=0.02:r=48000[n];aevalsrc=0.5*sin(2*PI*440*t):d=2:s=48000[t];[n][t]concat=n=2:v=0:a=1",
                    "-ac", "2", "-c:a", "pcm_s16le", str(clip)], check=True)
    plain = clip_edit.track_peaks(FFMPEG, str(clip), 0, str(tmp_path / "plain.json"))["peaks"]
    gated = clip_edit.track_peaks(FFMPEG, str(clip), 0, str(tmp_path / "gated.json"), gate_db=-25)["peaks"]
    per = clip_edit.PEAKS_PER_SECOND
    assert max(gated[per // 2:per * 3 // 2]) < max(plain[per // 2:per * 3 // 2]) / 4  # the hiss, turned down
    assert max(gated[per * 5 // 2:per * 7 // 2]) >= max(plain[per * 5 // 2:per * 7 // 2]) * 0.9  # the tone, kept


@needs_ffmpeg
def test_real_gate_levels_find_the_noise_and_the_tone(tmp_path):
    maker = shutil.which("ffmpeg")
    clip = tmp_path / "speech.mkv"
    subprocess.run([maker, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "anoisesrc=d=2:a=0.003:r=48000[n];aevalsrc=0.1*sin(2*PI*440*t):d=2:s=48000[t];"
                    "[n][t]concat=n=2:v=0:a=1", "-ac", "2", "-c:a", "pcm_s16le", str(clip)], check=True)
    noise, speech = clip_edit.gate_levels(FFMPEG, str(clip), 0)
    assert -29 < speech < -20  # the tone: -23 dB RMS per channel, ~-26 dB once mixed to mono
    assert -80 < noise < -55  # the hiss (most of white noise is above 4 kHz, so it reads quieter)


@needs_ffmpeg
def test_real_cropped_export(tracks_clip, tmp_path):
    if clip_edit.missing_features(FFMPEG) or "crop" not in clip_edit.ffmpeg_features(FFMPEG):
        pytest.skip("this ffmpeg can't crop")
    info = clip_edit.probe(FFMPEG, str(tracks_clip))
    project = clip_edit.default_project(info)
    project["crop"] = {"x": 200, "y": 100, "w": 640, "h": 360}
    project = clip_edit.normalize_project(project, info)
    mkv, mp4 = tmp_path / "out.mkv", tmp_path / "out.mp4"
    _run(clip_edit.full_quality_commands(FFMPEG, str(tracks_clip), project, info, str(mkv), str(mp4)))
    out = clip_edit.probe(FFMPEG, str(mp4))
    assert (out["width"], out["height"]) == (640, 360)


def test_master_gain_is_on_the_mix_output_only():
    info = _info()
    project = clip_edit.default_project(info)
    project["master_db"] = 3.0
    graph, _vout, audio = clip_edit.build_graph(project, info, audio="tracks")
    assert f"[{audio[0]}]" in graph.split("volume=3dB")[1].split(";")[0] and "alimiter" in graph
    assert graph.count("volume=3dB") == 1
    project["master_db"] = -4.0
    graph, _vout, _audio = clip_edit.build_graph(project, info, audio="mix")
    assert "volume=-4dB" in graph and "alimiter" not in graph


def test_master_gain_is_saved_clamped_and_measured_without_itself():
    info = _info()
    assert clip_edit.normalize_project({"master_db": 99}, info)["master_db"] == clip_edit.MAX_MASTER_DB
    assert clip_edit.normalize_project({}, info)["master_db"] == 0.0
    project = clip_edit.default_project(info)
    project["master_db"] = 6.0
    cmd = clip_edit.mix_loudness_command("ffmpeg", "clip.mkv", project, info)
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "volume=6dB" not in graph and "vout" not in graph and "loudnorm=print_format=json" in graph


def test_auto_mix_master_aims_at_the_level_target():
    assert clip_edit.parse_integrated_lufs('{\n\t"input_i" : "-20.40",\n\t"input_tp" : "-3.1"\n}') == -20.4
    assert clip_edit.parse_integrated_lufs('"input_i" : "-inf"') is None
    assert clip_edit.auto_master_db(-20.4) == 6.4
    assert clip_edit.auto_master_db(-3.0) == -11.0
    assert clip_edit.auto_master_db(-80.0) == clip_edit.MAX_MASTER_DB


# --- Added tracks and fades ----------------------------------------------------

WIDE = {"duration": 10.0, "width": 320, "height": 180, "fps": 30.0, "video_codec": "h264", "mark": None,
        "audio": [{"index": 0, "codec": "aac", "title": None, "channels": 2}]}
PICTURE = {"id": "pic", "name": "a.png", "kind": "image", "duration": None, "width": 100, "height": 100,
           "has_audio": False, "path": "/assets/pic.png"}
SONG = {"id": "song", "name": "b.mp3", "kind": "audio", "duration": 20.0, "width": None, "height": None,
        "has_audio": True, "path": "/assets/song.mp3"}
MOVIE = {"id": "movie", "name": "c.mp4", "kind": "video", "duration": 6.0, "width": 160, "height": 90,
         "has_audio": True, "path": "/assets/movie.mp4"}
ASSETS = {asset["id"]: asset for asset in (PICTURE, SONG, MOVIE)}


def layer(kind, *items, **changes):
    return {"id": f"{kind}1", "kind": kind, "title": kind.title(), "items": list(items), **changes}


def item(asset, start=0.0, first=0.0, last=2.0, **changes):
    return {"asset": asset, "start": start, "in": first, "out": last, **changes}


def layered(*layers, info=WIDE, **changes):
    return clip_edit.normalize_project({"layers": list(layers), **changes}, info, ASSETS)


def test_added_items_are_cleaned_up():
    project = layered(
        layer("video", item("pic", last=9999, fade_in=2.0, fade_out=9999, scale=100, opacity=3, x="bad"),
              item("song"), item("gone"), item("pic", start=-5, last=0.01)),
        layer("sound"), layer("audio", item("song", first=19.9, last=30), item("song", last=0)))
    video, audio = project["layers"]
    assert len(video["items"]) == 1 and len(audio["items"]) == 1  # wrong kind, unknown file, nothing left
    picture = video["items"][0]
    assert picture["out"] == clip_edit.MAX_IMAGE_SECONDS and picture["scale"] == clip_edit.MAX_ITEM_SCALE
    assert (picture["fade_in"], picture["opacity"], picture["x"]) == (2.0, 1.0, 0.5)
    assert picture["fade_out"] == clip_edit.MAX_IMAGE_SECONDS - 2.0
    assert audio["items"][0]["out"] == 20.0
    assert set(project["assets"]) == {"pic", "song"}
    ids = [picture["id"], audio["items"][0]["id"]]
    assert len(set(ids)) == 2 and video["id"] != audio["id"]


def test_the_page_cant_point_an_asset_at_another_file():
    sent = dict(ASSETS, pic=dict(PICTURE, path="/etc/passwd"))
    project = clip_edit.normalize_project({"assets": sent, "layers": [layer("video", item("pic"))]}, WIDE, ASSETS)
    assert project["assets"]["pic"]["path"] == "/assets/pic.png"


def test_no_asset_library_means_no_added_items():
    project = clip_edit.normalize_project({"layers": [layer("video", item("pic"))]}, WIDE)
    assert project["layers"][0]["items"] == [] and project["assets"] == {}


def test_an_item_past_the_clip_lengthens_the_timeline():
    project = layered(layer("audio", item("song", start=9, last=5)), keep=[[0, 14]])
    assert clip_edit.timeline_end(project, WIDE) == 14 and project["keep"] == [[0, 14]]
    graph, _vout, _audio = clip_edit.build_graph(project, WIDE, audio="mix")
    assert "tpad=color=black:stop_mode=add:stop_duration=4" in graph and "apad=whole_dur=14" in graph
    assert clip_edit.uses_layers(project, WIDE)


def test_sound_on_added_tracks_doesnt_need_the_new_filters():
    project = layered(layer("audio", item("song", last=5)))
    assert not clip_edit.uses_layers(project, WIDE)
    assert clip_edit.uses_layers(layered(layer("video", item("pic"))), WIDE)
    assert clip_edit.uses_layers(layered(fade_in=1), WIDE)


def test_every_input_is_given_and_every_output_used():
    project = layered(layer("video", item("pic", last=3), item("movie", start=3, first=1, last=3), id="v"),
                      layer("audio", item("song", last=5), id="a"))
    args = clip_edit.input_args("/clip.mkv", project)
    assert args == ["-i", "/clip.mkv", "-loop", "1", "-framerate", "30", "-t", "3", "-i", "/assets/pic.png",
                    "-i", "/assets/movie.mp4", "-i", "/assets/song.mp3"]
    graph, _vout, audio = clip_edit.build_graph(project, WIDE, audio="tracks")
    assert len(audio) == 3 and clip_edit.output_track_titles(WIDE, project) == ["Track 1", "Video", "Audio"]
    assert "[1:v:0]" in graph and "[2:v:0]" in graph and "[2:a:0]" in graph and "[3:a:0]" in graph
    assert "[1:a:0]" not in graph  # a picture has no sound
    assert clip_edit.is_multitrack(project, WIDE)


def test_a_hidden_or_muted_track_is_left_out():
    project = layered(layer("video", item("movie"), hidden=True, muted=True))
    graph, _vout, audio = clip_edit.build_graph(project, WIDE, audio="mix")
    assert "overlay" not in graph and "[1:" not in graph and len(audio) == 1
    assert not clip_edit.is_multitrack(project, WIDE)


def test_solo_leaves_added_tracks_out_of_the_mix_only():
    project = dict(layered(layer("audio", item("song"))), solo=[0])
    graph, _vout, audio = clip_edit.build_graph(project, WIDE, audio="mix")
    assert "amix" not in graph and "[1:a:0]" in graph or len(audio) == 1
    _graph, _vout, audio = clip_edit.build_graph(project, WIDE, audio="tracks")
    assert len(audio) == 2


def test_fades_sit_at_the_ends_of_what_is_kept():
    project = clip_edit.normalize_project(
        {"keep": [[2, 8]], "fade_in": 1, "fade_out": 0.5,
         "tracks": [{"index": 0, "fade_in": 0.25, "fade_out": 1.5}]}, WIDE)
    graph, _vout, _audio = clip_edit.build_graph(project, WIDE, audio="mix")
    assert "fade=t=in:st=0:d=1," in graph and "fade=t=out:st=5.5:d=0.5," in graph  # after the cut
    assert "afade=t=in:st=2:d=0.25" in graph and "afade=t=out:st=6.5:d=1.5" in graph  # before it


def test_item_boxes_fit_the_frame_and_stay_centred():
    assert clip_edit.item_box(item("pic", scale=1.0, x=0.5, y=0.5), PICTURE, 320, 180) == (180, 180, 70, 0)
    assert clip_edit.item_box(item("pic", scale=0.5, x=0.25, y=0.25), PICTURE, 320, 180) == (90, 90, 35, 0)


def _png(ffmpeg, path, color):
    subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color={color}:s=64x64:d=1",
                    "-frames:v", "1", str(path)], check=True)


def _pixel(ffmpeg, path, seconds):
    """(r, g, b) at the middle of the frame `seconds` into a video."""
    out = subprocess.run([ffmpeg, "-loglevel", "error", "-ss", str(seconds), "-i", str(path), "-frames:v", "1",
                          "-vf", "crop=2:2:iw/2:ih/2", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    return tuple(out[:3])


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_layered_project_exports_with_real_ffmpeg(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    clip = tmp_path / "clip.mp4"
    song = tmp_path / "song.wav"
    subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=4",
                    "-f", "lavfi", "-i", "sine=f=300:d=4", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(clip)],
                   check=True)
    subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=800:d=6", str(song)], check=True)
    picture = tmp_path / "blue.png"
    _png(ffmpeg, picture, "blue")
    assets = {
        "pic": clip_edit.probe_asset(ffmpeg, str(picture), "blue.png") | {"path": str(picture)},
        "song": clip_edit.probe_asset(ffmpeg, str(song), "song.wav") | {"path": str(song)},
    }
    assert assets["pic"]["kind"] == "image" and assets["song"]["kind"] == "audio"
    info = clip_edit.probe(ffmpeg, str(clip))
    project = clip_edit.normalize_project({
        "keep": [[0, 6]],
        "fade_out": 0.5,
        "layers": [layer("video", item("pic", start=1, last=1)),
                   layer("audio", item("song", start=2, last=4, fade_in=0.2, fade_out=0.2))],
    }, info, assets)
    mkv, mp4 = tmp_path / "out.mkv", tmp_path / "out.mp4"
    for cmd, _label, _weight in clip_edit.full_quality_commands(ffmpeg, str(clip), project, info, str(mkv), str(mp4)):
        subprocess.run(cmd, check=True, capture_output=True)

    out = clip_edit.probe(ffmpeg, str(mkv))
    assert [track["title"] for track in out["audio"]] == ["Track 1", "Audio"]
    assert abs(clip_edit.probe(ffmpeg, str(mp4))["duration"] - 6) < 0.2
    def near(pixel, expected):
        return all(abs(a - b) < 40 for a, b in zip(pixel, expected, strict=True))
    assert near(_pixel(ffmpeg, mkv, 0.5), (254, 0, 0))  # the clip
    assert near(_pixel(ffmpeg, mkv, 1.5), (0, 0, 254))  # the picture over it
    assert near(_pixel(ffmpeg, mkv, 2.5), (254, 0, 0))  # gone again
    assert near(_pixel(ffmpeg, mkv, 4.5), (0, 0, 0))  # black after the clip, while the sound plays on


def test_a_videos_sound_can_go_on_an_audio_track():
    project = layered(layer("video", item("movie"), muted=True),
                      {**layer("audio", item("movie"), item("pic", start=3)), "id": "audio1"})
    video, audio = project["layers"]
    assert [i["asset"] for i in audio["items"]] == ["movie"]  # a picture has no sound to put there
    assert clip_edit.sound_layers(project) == [audio]  # the muted video track's own sound isn't exported


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_clip_dragged_in_exports_its_picture_and_its_sound_once(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    clip, other = tmp_path / "clip.mp4", tmp_path / "other.mp4"
    for path, color, freq in ((clip, "red", 300), (other, "blue", 800)):
        subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=30:d=3",
                        "-f", "lavfi", "-i", f"sine=f={freq}:d=3", "-c:v", "libx264", "-c:a", "aac", "-shortest",
                        str(path)], check=True)
    assets = {"other": clip_edit.probe_asset(ffmpeg, str(other), "other.mp4") | {"path": str(other)}}
    info = clip_edit.probe(ffmpeg, str(clip))
    project = clip_edit.normalize_project({"layers": [
        {**layer("video", item("other", start=1, last=1)), "muted": True},
        {**layer("audio", item("other", start=1, last=1)), "id": "audio1", "title": "Other"},
    ]}, info, assets)
    mkv, mp4 = tmp_path / "out.mkv", tmp_path / "out.mp4"
    for cmd, _label, _weight in clip_edit.full_quality_commands(ffmpeg, str(clip), project, info, str(mkv), str(mp4)):
        subprocess.run(cmd, check=True, capture_output=True)
    out = clip_edit.probe(ffmpeg, str(mkv))
    assert [track["title"] for track in out["audio"]][1:] == ["Other"]  # the clip's own, then the dragged one's
    assert all(abs(a - b) < 40 for a, b in zip(_pixel(ffmpeg, mkv, 1.5), (0, 0, 254), strict=True))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_an_export_of_added_tracks_without_recorded_sound(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    clip, song = tmp_path / "clip.mp4", tmp_path / "song.wav"
    subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=2",
                    "-c:v", "libx264", str(clip)], check=True)
    subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=800:d=2", str(song)], check=True)
    assets = {"song": clip_edit.probe_asset(ffmpeg, str(song), "song.wav") | {"path": str(song)}}
    info = clip_edit.probe(ffmpeg, str(clip))
    project = clip_edit.normalize_project({"layers": [layer("audio", item("song", last=2))]}, info, assets)
    mp4 = tmp_path / "out.mp4"
    steps = clip_edit.discord_commands(ffmpeg, str(clip), project, info, str(mp4), str(tmp_path / "log"))
    for cmd, _label, _weight in steps:
        subprocess.run(cmd, check=True, capture_output=True)
    assert len(clip_edit.probe(ffmpeg, str(mp4))["audio"]) == 1


def test_moving_the_clip_delays_all_of_it():
    project = layered(clip_start=5, keep=[[0, 15]],
                      tracks=[{"index": 0, "offset": -0.5, "regions": [{"start": 6, "end": 7, "db": -6}]}])
    assert clip_edit.timeline_end(project, WIDE) == 15 and clip_edit.uses_layers(project, WIDE)
    graph, _vout, _audio = clip_edit.build_graph(project, WIDE, audio="mix")
    assert "tpad=color=black:start_mode=add:start_duration=5" in graph
    assert "atrim=start=0.5,asetpts=PTS-STARTPTS,adelay=delays=5000:all=1" in graph
    assert "between(t,6,7)" in graph  # already where the clip now is


def test_a_later_track_shift_adds_to_the_clips_place():
    project = layered(clip_start=2, keep=[[0, 12]], tracks=[{"index": 0, "offset": 0.5}])
    graph, _vout, _audio = clip_edit.build_graph(project, WIDE, audio="mix")
    assert "adelay=delays=2500:all=1" in graph


def test_transitions_are_cleaned_up_and_kept():
    video = layered(layer("video", item("pic", last=3, transition="slide-left", transition_s=9),
                          item("pic", start=4, transition="explode", transition_s=1)))["layers"][0]["items"]
    assert (video[0]["transition"], video[0]["transition_s"]) == ("slide-left", 3.0)
    assert (video[1]["transition"], video[1]["transition_s"]) == (None, 0.0)


def test_a_crossfade_fades_the_picture_and_a_slide_moves_it():
    project = layered(layer("video", item("movie", start=1, transition="crossfade", transition_s=0.5),
                            item("pic", start=4, transition="slide-left", transition_s=1)))
    graph, _vout, _audio = clip_edit.build_graph(project, WIDE, audio="mix")
    assert "fade=t=in:st=1:d=0.5:alpha=1" in graph
    assert "overlay=x='if(lt(t,5),70+(320-(70))*(1-(t-4)/1),70)':y='" in graph


def test_a_transition_crossfades_the_sound_of_both_items():
    project = layered(layer("audio", item("song", last=4), item("song", start=3, last=4, transition="crossfade",
                                                                transition_s=1)))
    first, second = project["layers"][0]["items"]
    assert clip_edit._sound_fades(project["layers"][0], first) == (0.0, 1.0)
    assert clip_edit._sound_fades(project["layers"][0], second) == (1.0, 0.0)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_an_intro_before_the_moved_clip_exports_with_real_ffmpeg(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    clip = tmp_path / "clip.mp4"
    subprocess.run([ffmpeg, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=3",
                    "-f", "lavfi", "-i", "sine=f=300:d=3", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(clip)],
                   check=True)
    picture = tmp_path / "blue.png"
    _png(ffmpeg, picture, "blue")
    assets = {"pic": clip_edit.probe_asset(ffmpeg, str(picture), "blue.png") | {"path": str(picture)}}
    info = clip_edit.probe(ffmpeg, str(clip))
    project = clip_edit.normalize_project({
        "clip_start": 2, "keep": [[0, 5]],
        "layers": [layer("video", item("pic", last=2.5, scale=2), item("pic", start=3.5, last=1.5, scale=2,
                                                                       transition="slide-left", transition_s=1))],
    }, info, assets)
    mp4 = tmp_path / "out.mp4"
    for cmd, _label, _weight in clip_edit.full_quality_commands(ffmpeg, str(clip), project, info, "", str(mp4)):
        subprocess.run(cmd, check=True, capture_output=True)
    assert abs(clip_edit.probe(ffmpeg, str(mp4))["duration"] - 5) < 0.2

    def near(pixel, expected):
        return all(abs(a - b) < 40 for a, b in zip(pixel, expected, strict=True))
    assert near(_pixel(ffmpeg, mp4, 1), (0, 0, 254))  # the intro, before the clip
    assert near(_pixel(ffmpeg, mp4, 2.8), (254, 0, 0))  # the clip, once the intro has ended
    assert near(_pixel(ffmpeg, mp4, 3.6), (254, 0, 0))  # the slide hasn't reached the middle
    assert near(_pixel(ffmpeg, mp4, 4.7), (0, 0, 254))  # and now it has


X264 = dict(clip_edit.DEFAULT_EXPORT)


@pytest.mark.parametrize("export, kbps, expected", [
    ({}, None, ["-c:v", "libx264", "-preset", "medium", "-crf", "16"]),
    ({"quality": "smaller", "speed": "slow"}, None, ["-c:v", "libx264", "-preset", "slow", "-crf", "24"]),
    ({}, 1000, ["-c:v", "libx264", "-preset", "medium", "-b:v", "1000k", "-maxrate", "1500k", "-bufsize", "2000k"]),
    ({"encoder": "nvenc"}, None, ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "16", "-b:v", "0"]),
    ({"encoder": "vaapi"}, None, ["-c:v", "h264_vaapi", "-rc_mode", "CQP", "-qp", "16"]),
    ({"encoder": "amf"}, 1000, ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "vbr_peak", "-b:v", "1000k",
                                "-maxrate", "1500k", "-bufsize", "2000k"]),
])
def test_each_encoders_arguments(export, kbps, expected):
    assert clip_edit._video_args({**X264, **export}, kbps) == expected


def test_a_full_export_keeps_its_old_settings_by_default():
    project = clip_edit.normalize_project({}, WIDE)
    (cmd, _label, _weight), = clip_edit.full_quality_commands("ffmpeg", "/c.mp4", project, WIDE, "/o.mkv", "/o.mp4")
    assert cmd[cmd.index("-c:v"):cmd.index("-c:v") + 6] == ["-c:v", "libx264", "-preset", "medium", "-crf", "16"]


def test_a_vaapi_export_uses_its_ffmpeg_and_device_and_uploads_the_picture():
    project = clip_edit.normalize_project({}, WIDE)
    export = {**X264, "encoder": "vaapi", "device": "/dev/dri/renderD128", "ffmpeg": "/usr/bin/ffmpeg"}
    (cmd, _label, _weight), = clip_edit.full_quality_commands("clipem-ffmpeg", "/c.mp4", project, WIDE, "/o.mkv",
                                                              "/o.mp4", export)
    assert cmd[0] == "/usr/bin/ffmpeg"
    assert cmd.index("-vaapi_device") < cmd.index("-i")
    assert "format=nv12,hwupload" in cmd[cmd.index("-filter_complex") + 1]


def test_hardware_makes_one_pass_at_the_size_asked_for():
    project = clip_edit.normalize_project({}, WIDE)
    steps = clip_edit.discord_commands("ffmpeg", "/c.mp4", project, WIDE, "/o.mp4", "/log", {**X264, "encoder": "nvenc"},
                                       target_mb=50)
    assert len(steps) == 1 and "-pass" not in steps[0][0] and "h264_nvenc" in steps[0][0]


def test_a_chosen_size_changes_a_discord_export():
    project = clip_edit.normalize_project({}, WIDE)
    small = clip_edit.discord_commands("ffmpeg", "/c.mp4", project, WIDE, "/o.mp4", "/log", target_mb=10)[1][0]
    large = clip_edit.discord_commands("ffmpeg", "/c.mp4", project, WIDE, "/o.mp4", "/log", target_mb=50)[1][0]
    rate = lambda cmd: int(cmd[cmd.index("-b:v") + 1].rstrip("k"))  # noqa: E731
    assert rate(large) > rate(small)


def test_a_bad_export_choice_is_the_default():
    assert clip_edit.normalize_export({"quality": "x", "speed": 3}) == clip_edit.DEFAULT_EXPORT
    assert clip_edit.normalize_export(None) == clip_edit.DEFAULT_EXPORT


def test_a_project_remembers_who_chose_the_sources():
    assert clip_edit.normalize_project({"sources": "chosen"}, WIDE)["sources"] == "chosen"
    assert clip_edit.normalize_project({"sources": "x"}, WIDE)["sources"] is None


class _Lines:
    def __init__(self):
        self.stderr = ""
        self.stdout = iter(())
        self.returncode = 0

    def wait(self):
        return self.returncode

    def poll(self):
        return self.returncode


def test_a_failed_hardware_export_falls_back(tmp_path):
    out = tmp_path / "out.partial"
    final = tmp_path / "out.mp4"
    ran = []

    def popen(cmd, **kwargs):
        ran.append(cmd[0])
        proc = _Lines()
        proc.stderr = __import__("io").StringIO("no such device")
        if cmd[0] == "hardware":
            proc.returncode = 1
        else:
            out.write_bytes(b"x")
        return proc

    job = clip_edit.ExportJob(popen=popen)
    job.start([(["hardware"], "Encoding", 1.0)], {str(out): str(final)}, 1, fallback=[(["x264"], "Encoding", 1.0)])
    deadline = time.monotonic() + 5
    while job.running() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ran == ["hardware", "x264"] and job.status["state"] == "done" and final.exists()


# --- ClipEm's own ffmpeg builds -----------------------------------------------

def test_exports_only_use_filters_clipems_ffmpeg_has():
    # A Discord export of a 60 fps clip once failed on ClipEm's ffmpeg
    # ("No option name near '30'"): it asked for the fps filter.
    import ffmpeg_build  # Dev/ffmpeg_build.py

    built = ffmpeg_build.built()["filter"]
    assert {"scale", "amix", "overlay"} <= built and "fps" not in built
    info = _info()
    sixty = dict(info, fps=60.0)
    project = clip_edit.default_project(sixty)
    project.update(keep=[[0.0, 3.0], [4.0, 10.0]], crop={"x": 0, "y": 0, "w": 1280, "h": 720},
                   fade_in=1.0, fade_out=1.0, master_db=3.0)
    project["tracks"][1].update(level=True, gate_db=-48, volume_db=-3)
    project["tracks"][2]["regions"] = [{"start": 1.0, "end": 2.0, "db": -6.0}]
    project = clip_edit.normalize_project(project, sixty)
    busy = layered(layer("video", item("pic", fade_in=0.5), item("movie", start=3)),
                   layer("audio", item("song", last=5)), clip_start=1.0, fade_in=1.0)
    custom = clip_edit.custom_settings(clip_edit.cropped_info(sixty, project), 720, 30, 8000)
    commands = []
    for export in (X264, dict(X264, encoder="nvenc"), dict(X264, encoder="amf")):
        for clip, clip_info in ((project, sixty), (busy, WIDE)):
            commands += clip_edit.discord_commands("ffmpeg", "c.mkv", clip, clip_info, "o.mp4", "log", export)
            commands += clip_edit.full_quality_commands("ffmpeg", "c.mkv", clip, clip_info, "o.mkv", "o.mp4", export)
        commands += clip_edit.two_pass_commands("ffmpeg", "c.mkv", project, sixty, custom, "o.mp4", "log", export)
    commands = [cmd for cmd, _label, _weight in commands]
    commands += [clip_edit.track_audio_command("ffmpeg", "c.mkv", 1, "aac", "o.m4a", level=True, gate_db=-48,
                                               volume_db=-3),
                 clip_edit.peaks_command("ffmpeg", "c.mkv", 1, level=True, gate_db=-48, volume_db=-3),
                 clip_edit.asset_preview_command("ffmpeg", "a.webm", "o.mp4")]
    used = {name for cmd in commands for graph in ffmpeg_build.graphs(cmd) for name in ffmpeg_build.filter_names(graph)}
    assert {"scale", "crop", "fade", "overlay", "amix", "agate", "loudnorm"} <= used  # it saw them all
    assert used <= built, f"not in ClipEm's ffmpeg builds: {sorted(used - built)}"
    for export in (X264, dict(X264, encoder="nvenc")):  # 60 fps halved with -r: both passes, or the one
        steps = clip_edit.discord_commands("ffmpeg", "c.mkv", project, sixty, "o.mp4", "log", export)
        assert all(cmd[cmd.index("-r") + 1] == "30" for cmd, _label, _weight in steps)
    thirty = clip_edit.discord_commands("ffmpeg", "c.mkv", busy, WIDE, "o.mp4", "log")
    assert not any("-r" in cmd for cmd, _label, _weight in thirty)  # already 30 fps: left as it is


# --- The editor's caches --------------------------------------------------------

DAY = 86400


def _cache_file(folder, name, size, used):
    path = folder / name
    path.write_bytes(b"x" * size)
    os.utime(path, (used, used))
    return path


def test_cache_files_unused_for_a_while_go(tmp_path):
    now = 100 * DAY
    old = _cache_file(tmp_path, "a-1.m4a", 10, now - 15 * DAY)
    recent = _cache_file(tmp_path, "b-1.m4a", 10, now - 13 * DAY)
    crashed = _cache_file(tmp_path, "c-preview.mp4.partial", 10, now - 2 * DAY)
    writing = _cache_file(tmp_path, "d-preview.mp4.partial", 10, now - 60)
    assert clip_edit.prune_cache(str(tmp_path), now=now) == (2, 20)
    assert not old.exists() and not crashed.exists() and recent.exists() and writing.exists()


def test_past_its_size_the_least_recently_used_go_first(tmp_path):
    now = 100 * DAY
    oldest = _cache_file(tmp_path, "a-preview.mp4", 400, now - 3 * DAY)
    older = _cache_file(tmp_path, "b-preview.mp4", 400, now - 2 * DAY)
    newer = _cache_file(tmp_path, "c-preview.mp4", 400, now - DAY)
    playing = _cache_file(tmp_path, "d-preview.mp4", 400, now - 60)  # used in the last few minutes
    assert clip_edit.prune_cache(str(tmp_path), max_bytes=900, now=now) == (2, 800)
    assert not oldest.exists() and not older.exists() and newer.exists() and playing.exists()
    # Even when only what's playing is left over the limit, it stays.
    assert clip_edit.prune_cache(str(tmp_path), max_bytes=100, now=now) == (1, 400)
    assert playing.exists()


def test_using_a_cache_file_keeps_it(tmp_path):
    path = _cache_file(tmp_path, "a-1.m4a", 10, time.time() - 30 * DAY)
    made = []
    assert clip_edit._cached(str(path), made.append) == str(path) and made == []  # used, not made again
    assert clip_edit.prune_cache(str(tmp_path)) == (0, 0)
    os.remove(path)
    clip_edit._cached(str(path), lambda partial: open(partial, "wb").close())  # pruned: made again
    assert path.exists()


def test_a_file_used_while_the_cache_is_pruned_stays(tmp_path, monkeypatch):
    now = 100 * DAY
    path = _cache_file(tmp_path, "a-1.m4a", 10, now - 30 * DAY)
    listed = os.scandir

    def scandir(directory):
        entries = list(listed(directory))
        os.utime(path, (now, now))  # served just after the listing
        return iter(entries)

    monkeypatch.setattr(clip_edit.os, "scandir", scandir)
    assert clip_edit.prune_cache(str(tmp_path), now=now) == (0, 0) and path.exists()


def test_filter_times_keep_their_milliseconds_in_a_long_clip():
    assert clip_edit._s(1234.567) == "1234.567" and clip_edit._s(3600.0) == "3600" and clip_edit._s(0) == "0"
