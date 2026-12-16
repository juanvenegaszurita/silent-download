import threading
import time

import pytest
from fastapi.testclient import TestClient

from silent_download import web
from silent_download.config import ENV_VAR
from silent_download.errors import DownloadError

URL = "https://youtu.be/abc123"


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "dl"))
    return tmp_path / "dl"


@pytest.fixture
def client(base):
    return TestClient(web.create_app())


def wait_for(client, states, timeout=3.0):
    end = time.time() + timeout
    data = {}
    while time.time() < end:
        data = client.get("/api/status").json()
        if data["state"] in states:
            return data
        time.sleep(0.01)
    raise AssertionError("estado final no alcanzado: " + str(data))


def fake_download(url, mode, dest):
    ext = "mp3" if mode == "audio" else "mp4"
    return dest / ("video [abc123]." + ext)


def spy_dest(monkeypatch):
    seen = {}

    def spy(url, mode, dest):
        seen["dest"] = dest
        seen["mode"] = mode
        return dest / "v.mp4"

    monkeypatch.setattr(web.downloader, "download", spy)
    return seen


# ---- US1 ----

def test_index_shows_form(client):
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert 'id="url"' in html and 'id="mode"' in html and 'id="folder"' in html


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_initial_status_idle(client):
    assert client.get("/api/status").json() == {"state": "idle", "message": None, "file": None}


def test_download_ok_returns_file_name_without_server_path(client, monkeypatch, base):
    monkeypatch.setattr(web.downloader, "download", fake_download)
    resp = client.post("/api/downloads", json={"url": URL, "mode": "audio"})
    assert resp.status_code == 202
    assert resp.json()["state"] == "running"
    data = wait_for(client, {"done", "error"})
    assert data["state"] == "done"
    assert data["file"] == "video [abc123].mp3"
    assert str(base) not in str(data)


def test_video_is_default_mode(client, monkeypatch):
    seen = spy_dest(monkeypatch)
    client.post("/api/downloads", json={"url": URL})
    wait_for(client, {"done", "error"})
    assert seen["mode"] == "video"


def test_second_request_while_running_is_409(client, monkeypatch):
    release = threading.Event()

    def slow(url, mode, dest):
        release.wait(3)
        return dest / "v.mp4"

    monkeypatch.setattr(web.downloader, "download", slow)
    assert client.post("/api/downloads", json={"url": URL}).status_code == 202
    second = client.post("/api/downloads", json={"url": URL})
    assert second.status_code == 409
    assert "en curso" in second.json()["detail"]
    release.set()
    wait_for(client, {"done"})


def test_no_file_download_routes(client):
    paths = {getattr(r, "path", "") for r in client.app.routes}
    assert not any("file" in p or "static" in p for p in paths)
    assert client.get("/downloads").status_code == 404
    assert client.get("/api/files").status_code == 404


# ---- US2: errores claros ----

def test_empty_url_is_422(client):
    resp = client.post("/api/downloads", json={"url": "   "})
    assert resp.status_code == 422
    assert "URL" in resp.json()["detail"]


def test_missing_url_field_is_422(client):
    assert client.post("/api/downloads", json={}).status_code == 422


def test_non_youtube_url_is_422(client, monkeypatch):
    called = []
    monkeypatch.setattr(web.downloader, "download", lambda *a: called.append(a))
    resp = client.post("/api/downloads", json={"url": "https://example.com/x"})
    assert resp.status_code == 422
    assert "YouTube" in resp.json()["detail"]
    assert called == []
    assert client.get("/api/status").json()["state"] == "idle"


def test_invalid_mode_is_422(client):
    assert client.post("/api/downloads", json={"url": URL, "mode": "gif"}).status_code == 422


def test_unwritable_folder_is_422(client, base):
    ro = base / "ro"
    ro.mkdir(parents=True)
    ro.chmod(0o500)
    try:
        resp = client.post("/api/downloads", json={"url": URL, "folder": "ro"})
    finally:
        ro.chmod(0o700)
    assert resp.status_code == 422


def test_download_error_shows_clear_message(client, monkeypatch):
    def boom(url, mode, dest):
        raise DownloadError("No se pudo descargar: video no disponible")

    monkeypatch.setattr(web.downloader, "download", boom)
    client.post("/api/downloads", json={"url": URL})
    data = wait_for(client, {"error"})
    assert "video no disponible" in data["message"]
    assert data["file"] is None


def test_unexpected_exception_gives_generic_message_without_trace(client, monkeypatch):
    def boom(url, mode, dest):
        raise RuntimeError("secreto interno /srv/x")

    monkeypatch.setattr(web.downloader, "download", boom)
    client.post("/api/downloads", json={"url": URL})
    data = wait_for(client, {"error"})
    assert "secreto" not in data["message"] and "Traceback" not in data["message"]
    assert data["message"]


def test_can_retry_after_error(client, monkeypatch):
    def boom(url, mode, dest):
        raise DownloadError("fallo")

    monkeypatch.setattr(web.downloader, "download", boom)
    client.post("/api/downloads", json={"url": URL})
    wait_for(client, {"error"})
    monkeypatch.setattr(web.downloader, "download", fake_download)
    assert client.post("/api/downloads", json={"url": URL}).status_code == 202
    wait_for(client, {"done"})


# ---- US3: carpeta de destino ----

def test_no_folder_uses_env_dir(client, monkeypatch, base):
    seen = spy_dest(monkeypatch)
    client.post("/api/downloads", json={"url": URL})
    wait_for(client, {"done"})
    assert seen["dest"] == base


def test_relative_folder_created_inside_base(client, monkeypatch, base):
    seen = spy_dest(monkeypatch)
    client.post("/api/downloads", json={"url": URL, "folder": "musica"})
    wait_for(client, {"done"})
    assert seen["dest"] == base / "musica"
    assert (base / "musica").is_dir()


@pytest.mark.parametrize("folder", ["../x", "/etc"])
def test_folder_outside_base_is_422(client, monkeypatch, folder):
    called = []
    monkeypatch.setattr(web.downloader, "download", lambda *a: called.append(a))
    resp = client.post("/api/downloads", json={"url": URL, "folder": folder})
    assert resp.status_code == 422
    assert "dentro de" in resp.json()["detail"]
    assert called == []
