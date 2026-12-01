from pathlib import Path
from subprocess import CompletedProcess

import pytest

from backend.app.services import media


def test_replay_gain_writes_measured_values(monkeypatch):
    class Audio(dict):
        tags = {}

        def save(self):
            self.saved = True

    monkeypatch.setattr(media.shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(
        media.subprocess,
        "run",
        lambda args, **kwargs: CompletedProcess(
            args, 0, "", "track_gain = -4.25 dB\ntrack_peak = 0.920000\n"
        ),
    )
    audio = Audio()
    assert media.tag_replay_gain(Path("sample.flac"), audio, ".flac") == -4.25
    assert audio["REPLAYGAIN_TRACK_GAIN"] == ["-4.25 dB"]
    assert audio["REPLAYGAIN_TRACK_PEAK"] == ["0.920000"]
    assert audio.saved


def test_missing_ffmpeg_is_a_service_failure(monkeypatch):
    monkeypatch.setattr(media.shutil, "which", lambda _: None)
    with pytest.raises(media.MediaAnalyzerUnavailable):
        media.tag_replay_gain(Path("sample.flac"), None, ".flac")
