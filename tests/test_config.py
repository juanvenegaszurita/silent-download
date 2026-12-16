from silent_download.config import ENV_VAR, default_dir, resolve_output_dir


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
