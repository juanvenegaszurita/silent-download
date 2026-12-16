import pytest

from silent_download import cli, downloader


def test_happy_path(monkeypatch, tmp_path, capsys):
    calls = []

    def fake(url, mode, dest):
        calls.append((url, mode, dest))
        return dest / "f.mp3"

    monkeypatch.setattr(downloader, "download", fake)
    code = cli.main(["https://youtu.be/abc", "--audio", "-o", str(tmp_path)])
    assert code == 0
    assert calls == [("https://youtu.be/abc", "audio", tmp_path)]
    assert "f.mp3" in capsys.readouterr().out


def test_default_mode_is_video(monkeypatch, tmp_path):
    modes = []

    def fake(url, mode, dest):
        modes.append(mode)
        return dest / "f.mp4"

    monkeypatch.setattr(downloader, "download", fake)
    cli.main(["https://youtu.be/abc", "-o", str(tmp_path)])
    assert modes == ["video"]


def test_invalid_url(capsys):
    assert cli.main(["https://example.com/x"]) == 1
    assert "Error" in capsys.readouterr().err


def test_exclusive_flags():
    with pytest.raises(SystemExit) as exc:
        cli.main(["https://youtu.be/abc", "--audio", "--video"])
    assert exc.value.code != 0
