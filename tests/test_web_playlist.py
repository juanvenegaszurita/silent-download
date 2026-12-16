import threading
import time

import pytest
from fastapi.testclient import TestClient

from silent_download import downloader, web
from silent_download.errors import DownloadError

URL = "https://youtu.be/abc123"
PL = "https://www.youtube.com/playlist?list=PL123"


@pytest.fixture
def client():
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


def fake_entries(n=3):
    return [downloader.PlaylistEntry(f"id{i:09d}", f"Video {i}") for i in range(n)]


def real_file(url, mode, dest, on_progress=None):
    f = dest / "v.mp3"
    f.write_bytes(b"x" + url.encode())
    return f


def start(client, monkeypatch, download=real_file, n=3):
    monkeypatch.setattr(web.downloader, "list_playlist", lambda url, limit: fake_entries(n))
    monkeypatch.setattr(web.downloader, "download", download)
    return client.post("/api/downloads", json={"url": PL, "playlist": True})


def test_playlist_requires_list_param(client):
    resp = client.post("/api/downloads", json={"url": URL, "playlist": True})
    assert resp.status_code == 422
    assert "lista" in resp.json()["detail"]


def test_playlist_shows_items_and_states(client, monkeypatch):
    assert start(client, monkeypatch).status_code == 202
    data = wait_for(client, {"done", "error"})
    assert data["playlist"] is True
    assert [i["title"] for i in data["items"]] == ["Video 0", "Video 1", "Video 2"]
    assert all(i["state"] == "done" for i in data["items"])
    assert "3 de 3" in data["message"]
    assert "silent-download-" not in str(data)


def test_playlist_item_files_downloadable_repeatedly(client, monkeypatch):
    start(client, monkeypatch, n=2)
    wait_for(client, {"done"})
    for _ in range(2):
        resp = client.get("/api/file/1")
        assert resp.status_code == 200
        assert resp.content.endswith(b"id000000001")
    assert client.get("/api/file/9").status_code == 404


def test_playlist_item_error_does_not_stop_others(client, monkeypatch):
    def flaky(url, mode, dest, on_progress=None):
        if url.endswith("id000000001"):
            raise DownloadError("video privado")
        return real_file(url, mode, dest)

    start(client, monkeypatch, download=flaky)
    data = wait_for(client, {"done", "error"})
    assert [i["state"] for i in data["items"]] == ["done", "error", "done"]
    assert "video privado" in data["items"][1]["message"]
    assert data["state"] == "done" and "2 de 3" in data["message"]
    assert client.get("/api/file/1").status_code == 404


def test_playlist_all_failed_is_error(client, monkeypatch):
    def boom(url, mode, dest, on_progress=None):
        raise DownloadError("x")

    start(client, monkeypatch, download=boom, n=2)
    data = wait_for(client, {"error"})
    assert "ningún video" in data["message"]


def test_playlist_listing_error_is_reported(client, monkeypatch):
    def boom(url, limit):
        raise DownloadError("lista privada")

    monkeypatch.setattr(web.downloader, "list_playlist", boom)
    client.post("/api/downloads", json={"url": PL, "playlist": True})
    data = wait_for(client, {"error"})
    assert "lista privada" in data["message"]


def test_playlist_progress_visible_while_running(client, monkeypatch):
    release = threading.Event()

    def slow(url, mode, dest, on_progress=None):
        release.wait(3)
        return real_file(url, mode, dest)

    start(client, monkeypatch, download=slow, n=2)
    end = time.time() + 3
    items = []
    while time.time() < end:
        items = client.get("/api/status").json()["items"]
        if items and items[0]["state"] == "running":
            break
        time.sleep(0.01)
    assert [i["state"] for i in items] == ["running", "pending"]
    release.set()
    wait_for(client, {"done"})
