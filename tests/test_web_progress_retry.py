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


def real_file(url, mode, dest, on_progress=None):
    f = dest / "v.mp3"
    f.write_bytes(b"x" + url.encode())
    return f


def start(client, monkeypatch, download=real_file, n=3):
    entries = [downloader.PlaylistEntry(f"id{i:09d}", f"Video {i}") for i in range(n)]
    monkeypatch.setattr(web.downloader, "list_playlist", lambda url, limit: entries)
    monkeypatch.setattr(web.downloader, "download", download)
    return client.post("/api/downloads", json={"url": PL, "playlist": True})


# ---- Porcentaje ----

def test_item_progress_reported_and_done_is_100(client, monkeypatch):
    seen, release = threading.Event(), threading.Event()

    def with_progress(url, mode, dest, on_progress=None):
        on_progress(42.7)
        seen.set()
        release.wait(3)
        return real_file(url, mode, dest)

    start(client, monkeypatch, download=with_progress, n=1)
    assert seen.wait(3)
    assert client.get("/api/status").json()["items"][0]["progress"] == 42
    release.set()
    assert wait_for(client, {"done"})["items"][0]["progress"] == 100


def test_single_video_progress_never_goes_back(client, monkeypatch):
    seen, release = threading.Event(), threading.Event()

    def with_progress(url, mode, dest, on_progress=None):
        on_progress(30)
        on_progress(10)
        seen.set()
        release.wait(3)
        return real_file(url, mode, dest)

    monkeypatch.setattr(web.downloader, "download", with_progress)
    client.post("/api/downloads", json={"url": URL})
    assert seen.wait(3)
    assert client.get("/api/status").json()["progress"] == 30
    release.set()
    assert wait_for(client, {"done"})["progress"] == 100


def test_progress_hook_aggregates_two_streams():
    got = []
    hook = downloader.progress_hook("video", got.append)
    hook({"status": "downloading", "filename": "a.f1", "downloaded_bytes": 50, "total_bytes": 100})
    hook({"status": "finished", "filename": "a.f1"})
    hook({"status": "downloading", "filename": "a.f2", "downloaded_bytes": 50, "total_bytes_estimate": 100})
    hook({"status": "finished", "filename": "a.f2"})
    hook({"status": "postprocessing", "filename": "a.f2"})
    assert got == [25.0, 50.0, 75.0, 99.0]


def test_progress_hook_audio_single_stream_without_total():
    got = []
    hook = downloader.progress_hook("audio", got.append)
    hook({"status": "downloading", "filename": "a", "downloaded_bytes": 30, "total_bytes": 100})
    hook({"status": "downloading", "filename": "a", "downloaded_bytes": 1})
    assert got == [30.0, 0.0]


# ---- Reintento ----

def test_retry_failed_item_succeeds(client, monkeypatch):
    calls = {"n": 0}

    def flaky(url, mode, dest, on_progress=None):
        if url.endswith("id000000001"):
            calls["n"] += 1
            if calls["n"] == 1:
                raise DownloadError("fallo temporal")
        return real_file(url, mode, dest)

    start(client, monkeypatch, download=flaky)
    data = wait_for(client, {"done"})
    assert data["items"][1]["state"] == "error"
    assert client.post("/api/downloads/1/retry").status_code == 202
    data = wait_for(client, {"done"})
    assert [i["state"] for i in data["items"]] == ["done"] * 3
    assert "3 de 3" in data["message"]
    assert client.get("/api/file/1").status_code == 200


def test_retry_when_all_failed(client, monkeypatch):
    calls = {"n": 0}

    def flaky(url, mode, dest, on_progress=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise DownloadError("x")
        return real_file(url, mode, dest)

    start(client, monkeypatch, download=flaky, n=1)
    wait_for(client, {"error"})
    assert client.post("/api/downloads/0/retry").status_code == 202
    assert wait_for(client, {"done"})["items"][0]["state"] == "done"


def test_retry_that_fails_again_keeps_error(client, monkeypatch):
    def boom(url, mode, dest, on_progress=None):
        raise DownloadError("sigue fallando")

    start(client, monkeypatch, download=boom, n=1)
    wait_for(client, {"error"})
    assert client.post("/api/downloads/0/retry").status_code == 202
    data = wait_for(client, {"error"})
    assert "sigue fallando" in data["items"][0]["message"]


def test_retry_rejected_when_not_failed_or_missing(client, monkeypatch):
    start(client, monkeypatch, n=2)
    wait_for(client, {"done"})
    assert client.post("/api/downloads/0/retry").status_code == 409
    assert client.post("/api/downloads/7/retry").status_code == 404


def test_retry_rejected_while_running(client, monkeypatch):
    release = threading.Event()

    def slow(url, mode, dest, on_progress=None):
        release.wait(3)
        raise DownloadError("x")

    start(client, monkeypatch, download=slow, n=1)
    assert client.post("/api/downloads/0/retry").status_code == 409
    release.set()
    wait_for(client, {"error"})


def test_retry_without_playlist_is_404(client):
    assert client.post("/api/downloads/0/retry").status_code == 404
