"""Local transcription lifecycle and subtitle export."""

import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from conftest import TRAY_WIDGET_DIR

sys.path.insert(0, TRAY_WIDGET_DIR)
import captions  # noqa: E402
import clip_browser  # noqa: E402
import clip_edit  # noqa: E402


def test_plain_tracks_are_not_treated_as_a_microphone(tmp_path):
    tracks = [{"track": i, "shown": True, "color": "#ffffff",
               "cues": [{"start": 0, "end": 1, "text": "same words"}]} for i in (0, 1)]
    project = {"keep": [[0, 2]], "captions": {"shown": True, "tracks": tracks}}
    for titles, expected in ((["one", "two"], 2), (clip_edit.SPLIT_TITLES, 1)):
        info = {"audio": [{"title": title} for title in titles]}
        path = clip_browser.write_srt(tmp_path, "clip.mp4", project, info)
        with open(path, encoding="utf-8") as f:
            assert f.read().count("same words") == expected


def test_shutdown_stops_and_reaps_running_child():
    started = threading.Event()
    job = captions.CaptionJob()

    def work(worker):
        worker.run([sys.executable, "-c", "import time; print(1, flush=True); time.sleep(20)"],
                   lambda _: started.set())

    assert job.start(work)
    try:
        assert started.wait(5)
    finally:
        job.shutdown()
    assert job.status["state"] == "cancelled"
    assert job._proc is None and not job._thread.is_alive()
    assert not job.start(work)

@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("bash"), reason="Linux release host")
def test_release_lists_every_caption_dependency():
    script = Path(__file__).resolve().parents[1] / "build" / "build-whisper.sh"
    paths = subprocess.check_output(["bash", str(script), "--list-assets"], text=True).splitlines()
    assert paths[0].endswith("linux-x86_64.tar.gz")
    assert paths[1].endswith("windows-x86_64.zip")
    assert paths[2].endswith("source.tar.gz")
    assert {Path(p).name for p in paths[3:]} == {m["file"] for m in captions.MODELS.values()} | {captions.VAD_MODEL}


def test_generated_captions_leave_silence_between_phrases():
    # Segment offsets use source time, tokens use VAD-compressed time.
    spans = [(2.53, 3.29, 0, 0.76), (23.49, 24.41, 0.96, 1.88)]
    tokens = [{"text": text, "offsets": {"from": start, "to": end}} for text, start, end in (
        ("[_BEG_]", 0, 0), (" Hello", 20, 490), (" wor", 490, 630), ("ld", 920, 1000),
        (",", 1000, 1090),
        (" we", 1090, 1180), (" are back.", 1180, 1700), ("[_TT_94]", 1880, 1880))]
    raw = json.dumps({"transcription": [{"text": " Hello world, we are back.", "tokens": tokens,
                                        "offsets": {"from": 2530, "to": 24410}}]})
    cues = captions.parse_transcript(raw, 1, spans)
    assert cues == [{"text": "Hello world,", "start": 3.53, "end": 4.29},
                    {"text": "we are back.", "start": 24.49, "end": 25.41}]
    project = captions.normalize_captions({"tracks": [{"track": 0, "cues": cues}]}, 1, 30)
    assert not captions.groups(project, (5, 24))
    assert "00:00:24,490 --> 00:00:25,410" in captions.srt_text(project, [[0, 30]])


def test_short_pauses_stay_together_and_missing_vad_keeps_segment_times():
    raw = json.dumps({"transcription": [{"text": "Hello there", "offsets": {"from": 0, "to": 3000}}]})
    assert captions.parse_transcript(raw) == [{"text": "Hello there", "start": 0, "end": 3}]
    spans = [(0.2, 1, 0, 0.8), (1.2, 2.8, 1, 2.6)]
    assert captions.parse_transcript(raw, spans=spans) == [{"text": "Hello there", "start": 0.2, "end": 2.8}]
