import pytest

from silent_download import web


@pytest.fixture(autouse=True)
def login_off_by_default(monkeypatch, tmp_path):
    """Las pruebas de la interfaz y la API usan el modo sin login; las de cuentas (test_auth*.py) lo activan."""
    monkeypatch.setenv(web.ENV_AUTH, "off")
    monkeypatch.setenv(web.ENV_DB, str(tmp_path / "accounts.db"))


@pytest.fixture(autouse=True)
def relaxed_limits(monkeypatch):
    """Los tests sondean sin parar desde una misma IP: se desactivan los límites por defecto.

    Los tests de límites (test_web_limits.py) fijan sus propios valores.
    """
    monkeypatch.setattr(web, "API_RATE_MAX", 10**9)
    monkeypatch.setattr(web, "POST_RATE_MAX", 10**9)
    monkeypatch.setattr(web, "MAX_JOBS_PER_IP", 10**6)
    monkeypatch.setattr(web, "SEARCH_RATE_MAX", 10**9)
