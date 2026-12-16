import pytest

from silent_download.config import ENV_VAR, default_dir, resolve_output_dir, resolve_subdir
from silent_download.errors import InvalidPathError


def test_flag_beats_env(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "env"))
    assert resolve_output_dir(str(tmp_path / "flag")) == tmp_path / "flag"


def test_env_beats_default(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "env"))
    assert resolve_output_dir() == tmp_path / "env"


def test_default_created(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    result = resolve_output_dir()
    assert result == default_dir() == tmp_path / "Downloads" / "silent-download"
    assert result.is_dir()


def test_subdir_none_or_empty_returns_base(tmp_path):
    assert resolve_subdir(tmp_path, None) == tmp_path
    assert resolve_subdir(tmp_path, "  ") == tmp_path


def test_subdir_relative_created_inside_base(tmp_path):
    result = resolve_subdir(tmp_path, "musica/rock")
    assert result == tmp_path / "musica" / "rock"
    assert result.is_dir()


def test_subdir_absolute_inside_base_ok(tmp_path):
    assert resolve_subdir(tmp_path, str(tmp_path / "a")) == tmp_path / "a"


def test_subdir_parent_escape_rejected(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    with pytest.raises(InvalidPathError):
        resolve_subdir(base, "../x")
    assert not (tmp_path / "x").exists()


def test_subdir_absolute_outside_rejected(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    with pytest.raises(InvalidPathError):
        resolve_subdir(base, str(tmp_path / "otra"))


def test_subdir_symlink_escape_rejected(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    outside = tmp_path / "out"
    outside.mkdir()
    (base / "link").symlink_to(outside)
    with pytest.raises(InvalidPathError):
        resolve_subdir(base, "link")
