"""Casos borde y de error que complementan las pruebas por módulo."""
from unittest.mock import MagicMock

import pytest

from silent_download import cli, downloader
from silent_download.config import ENV_VAR, resolve_output_dir
from silent_download.errors import (
    DownloadError,
    InvalidPathError,
    InvalidURLError,
    MissingDependencyError,
)
from silent_download.validators import validate_url, validate_writable_dir


# ---------- validators ----------
@pytest.mark.parametrize(
    "url",
    [
        "https://youtube.com@evil.com/x",  # userinfo engañoso
        "https://evil.com/?u=youtube.com",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "https://",
    ],
)
def test_url_spoofing_rejected(url):
    with pytest.raises(InvalidURLError):
        validate_url(url)


def test_url_is_stripped_and_host_case_insensitive():
    assert validate_url("  https://WWW.YouTube.com/watch?v=a \n") == "https://WWW.YouTube.com/watch?v=a"


def test_http_scheme_allowed():
    assert validate_url("http://youtu.be/abc") == "http://youtu.be/abc"


def test_path_is_file_rejected(tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("x")
    with pytest.raises(InvalidPathError):
        validate_writable_dir(f)


def test_readonly_dir_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr("silent_download.validators.os.access", lambda *_: False)
    with pytest.raises(InvalidPathError):
        validate_writable_dir(tmp_path)


# ---------- config ----------
def test_output_creates_nested_dirs(tmp_path):
    target = tmp_path / "a" / "b" / "c"
    assert resolve_output_dir(str(target)) == target
    assert target.is_dir()


def test_output_is_existing_file_raises(tmp_path):
    f = tmp_path / "f"
    f.write_text("x")
    with pytest.raises(InvalidPathError):
        resolve_output_dir(str(f))


def test_empty_output_falls_back_to_env(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "env"))
    assert resolve_output_dir("") == tmp_path / "env"


def test_tilde_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert resolve_output_dir("~/vids") == tmp_path / "vids"


# ---------- downloader ----------
def test_build_options_audio_and_video(tmp_path):
    a = downloader.build_options("audio", tmp_path)
    v = downloader.build_options("video", tmp_path)
    assert a["format"] == "bestaudio/best"
    assert "postprocessors" in a and "merge_output_format" not in a
    assert v["merge_output_format"] == "mp4" and "postprocessors" not in v
    for o in (a, v):
        assert o["noplaylist"] is True
        assert o["outtmpl"].startswith(str(tmp_path))


def test_build_options_invalid_mode(tmp_path):
    with pytest.raises(ValueError):
        downloader.build_options("gif", tmp_path)


def test_download_passes_url_and_downloads(monkeypatch, tmp_path):
    monkeypatch.setattr(downloader.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    ydl = MagicMock()
    ydl.__enter__.return_value = ydl
    ydl.extract_info.return_value = {}
    ydl.prepare_filename.return_value = str(tmp_path / "a.b.c [id].webm")
    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", MagicMock(return_value=ydl))
    result = downloader.download("https://youtu.be/x", "audio", tmp_path)
    ydl.extract_info.assert_called_once_with("https://youtu.be/x", download=True)
    assert result == tmp_path / "a.b.c [id].mp3"


# ---------- cli ----------
def _raiser(exc):
    def fake(*_a, **_k):
        raise exc

    return fake


@pytest.mark.parametrize(
    "exc", [DownloadError("x"), MissingDependencyError("sin ffmpeg")]
)
def test_cli_downloader_errors_exit_1(monkeypatch, tmp_path, capsys, exc):
    monkeypatch.setattr(downloader, "download", _raiser(exc))
    code = cli.main(["https://youtu.be/abc", "-o", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 1
    assert "Error" in captured.err and captured.out == ""


def test_cli_invalid_output_path_exit_1(monkeypatch, tmp_path, capsys):
    f = tmp_path / "f"
    f.write_text("x")
    called = []
    monkeypatch.setattr(downloader, "download", lambda *a: called.append(a))
    assert cli.main(["https://youtu.be/abc", "-o", str(f)]) == 1
    assert called == []
    assert "Error" in capsys.readouterr().err


def test_cli_invalid_url_does_not_download(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(downloader, "download", lambda *a: called.append(a))
    assert cli.main(["https://example.com/x", "-o", str(tmp_path)]) == 1
    assert called == []


def test_cli_explicit_video_flag(monkeypatch, tmp_path):
    modes = []
    monkeypatch.setattr(
        downloader, "download", lambda u, m, d: modes.append(m) or d / "f.mp4"
    )
    assert cli.main(["https://youtu.be/abc", "--video", "-o", str(tmp_path)]) == 0
    assert modes == ["video"]


def test_cli_uses_env_dir_when_no_output(monkeypatch, tmp_path):
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "envdir"))
    dests = []
    monkeypatch.setattr(
        downloader, "download", lambda u, m, d: dests.append(d) or d / "f.mp4"
    )
    assert cli.main(["https://youtu.be/abc"]) == 0
    assert dests == [tmp_path / "envdir"]


def test_cli_missing_url_exits_nonzero():
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code != 0
