"""Local transcription lifecycle and subtitle export."""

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
