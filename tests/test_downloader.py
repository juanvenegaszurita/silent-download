from unittest.mock import MagicMock

import pytest
from yt_dlp.utils import DownloadError as YtDlpError

from silent_download import downloader
from silent_download.errors import DownloadError, MissingDependencyError


@pytest.fixture
def fake_ydl(monkeypatch, tmp_path):
    monkeypatch.setattr(downloader.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    ydl = MagicMock()
    ydl.__enter__.return_value = ydl
    ydl.extract_info.return_value = {}
    ydl.prepare_filename.return_value = str(tmp_path / "t [id].webm")
    factory = MagicMock(return_value=ydl)
    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", factory)
    return factory, ydl


def test_audio_options(fake_ydl, tmp_path):
    factory, _ = fake_ydl
    result = downloader.download("u", "audio", tmp_path)
    opts = factory.call_args.args[0]
    assert opts["postprocessors"][0]["preferredcodec"] == "mp3"
    assert result.suffix == ".mp3"


def test_video_options(fake_ydl, tmp_path):
    factory, _ = fake_ydl
    result = downloader.download("u", "video", tmp_path)
    assert factory.call_args.args[0]["merge_output_format"] == "mp4"
    assert result.suffix == ".mp4"


def test_error_translated(fake_ydl, tmp_path):
    _, ydl = fake_ydl
    ydl.extract_info.side_effect = YtDlpError("boom")
    with pytest.raises(DownloadError):
        downloader.download("u", "video", tmp_path)


def test_missing_ffmpeg(monkeypatch, tmp_path):
    monkeypatch.setattr(downloader.shutil, "which", lambda _: None)
    with pytest.raises(MissingDependencyError):
        downloader.download("u", "audio", tmp_path)
