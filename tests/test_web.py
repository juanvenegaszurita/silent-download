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


def fake_download(url, mode, dest, on_progress=None):
    ext = "mp3" if mode == "audio" else "mp4"
    return dest / ("video [abc123]." + ext)


def spy_dest(monkeypatch):
    seen = {}

    def spy(url, mode, dest, on_progress=None):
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
    assert 'id="url"' in html and 'id="mode"' in html and 'id="folder"' not in html


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_initial_status_idle(client):
    data = client.get("/api/status").json()
    epoch = data.pop("epoch")
    assert len(epoch) == 8 and int(epoch, 16) >= 0  # identificador de arranque (ver test_web_epoch.py)
    assert data == {
        "state": "idle", "message": None, "file": None, "progress": None, "playlist": False, "bundle": False, "job": 0, "cancelling": False, "items": [],
    }


def test_download_ok_returns_file_name_without_server_path(client, monkeypatch, base):
    monkeypatch.setattr(web.downloader, "download", fake_download)
    resp = client.post("/api/downloads", json={"url": URL, "mode": "audio"})
    assert resp.status_code == 202
    assert resp.json()["state"] == "queued"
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

    def slow(url, mode, dest, on_progress=None):
        release.wait(3)
        return dest / "v.mp4"

    monkeypatch.setattr(web.downloader, "download", slow)
    assert client.post("/api/downloads", json={"url": URL}).status_code == 202
    second = client.post("/api/downloads", json={"url": URL})
    assert second.status_code == 409
    assert "en curso" in second.json()["detail"]
    release.set()
    wait_for(client, {"done"})


def test_file_is_served_once_to_browser_and_removed(client, monkeypatch, tmp_path):
    def real_file(url, mode, dest, on_progress=None):
        f = dest / "video [abc123].mp3"
        f.write_bytes(b"datos")
        return f

    monkeypatch.setattr(web.downloader, "download", real_file)
    client.post("/api/downloads", json={"url": URL, "mode": "audio"})
    wait_for(client, {"done"})
    resp = client.get("/api/file")
    assert resp.status_code == 200
    assert resp.content == b"datos"
    assert "attachment" in resp.headers["content-disposition"]
    assert "video" in resp.headers["content-disposition"]
    assert client.get("/api/file").status_code == 404
    assert client.get("/api/status").json()["state"] == "idle"


def test_file_removed_from_server_after_delivery(client, monkeypatch):
    seen = spy_dest(monkeypatch)

    def real_file(url, mode, dest, on_progress=None):
        seen["dest"] = dest
        f = dest / "v.mp4"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(web.downloader, "download", real_file)
    client.post("/api/downloads", json={"url": URL})
    wait_for(client, {"done"})
    client.get("/api/file")
    assert not seen["dest"].exists()


def test_file_404_when_nothing_ready(client):
    assert client.get("/api/file").status_code == 404


def test_download_does_not_use_configured_server_dir(client, monkeypatch, base):
    seen = spy_dest(monkeypatch)
    client.post("/api/downloads", json={"url": URL})
    wait_for(client, {"done"})
    assert seen["dest"] != base and base not in seen["dest"].parents


# ---- US2: errores claros ----

def test_empty_url_is_422(client):
    resp = client.post("/api/downloads", json={"url": "   "})
    assert resp.status_code == 422
    assert "URL" in resp.json()["detail"]


def test_missing_url_field_is_422(client):
    assert client.post("/api/downloads", json={}).status_code == 422


def test_non_youtube_url_is_422(client, monkeypatch):
    called = []
    monkeypatch.setattr(web.downloader, "download", lambda *a, **k: called.append(a))
    resp = client.post("/api/downloads", json={"url": "https://example.com/x"})
    assert resp.status_code == 422
    assert "YouTube" in resp.json()["detail"]
    assert called == []
    assert client.get("/api/status").json()["state"] == "idle"


def test_invalid_mode_is_422(client):
    assert client.post("/api/downloads", json={"url": URL, "mode": "gif"}).status_code == 422


def test_download_error_shows_clear_message(client, monkeypatch):
    def boom(url, mode, dest, on_progress=None):
        raise DownloadError("No se pudo descargar: video no disponible")

    monkeypatch.setattr(web.downloader, "download", boom)
    client.post("/api/downloads", json={"url": URL})
    data = wait_for(client, {"error"})
    assert "video no disponible" in data["message"]
    assert data["file"] is None


def test_unexpected_exception_gives_generic_message_without_trace(client, monkeypatch):
    def boom(url, mode, dest, on_progress=None):
        raise RuntimeError("secreto interno /srv/x")

    monkeypatch.setattr(web.downloader, "download", boom)
    client.post("/api/downloads", json={"url": URL})
    data = wait_for(client, {"error"})
    assert "secreto" not in data["message"] and "Traceback" not in data["message"]
    assert data["message"]


def test_can_retry_after_error(client, monkeypatch):
    def boom(url, mode, dest, on_progress=None):
        raise DownloadError("fallo")

    monkeypatch.setattr(web.downloader, "download", boom)
    client.post("/api/downloads", json={"url": URL})
    wait_for(client, {"error"})
    monkeypatch.setattr(web.downloader, "download", fake_download)
    assert client.post("/api/downloads", json={"url": URL}).status_code == 202
    wait_for(client, {"done"})
