"""Cada video de una lista informa su id y el nombre del archivo: la biblioteca del navegador los usa."""

import time

from fastapi.testclient import TestClient

from silent_download import downloader, web
from silent_download.errors import DownloadError

PL = "https://www.youtube.com/playlist?list=PL123"


def wait_for(client, states, timeout=3.0):
    end = time.time() + timeout
    data = {}
    while time.time() < end:
        data = client.get("/api/status").json()
        if data["state"] in states:
            return data
        time.sleep(0.01)
    raise AssertionError("estado final no alcanzado: " + str(data))


def entries(n=2):
    return [downloader.PlaylistEntry("id%09d" % i, "Tema %d" % i) for i in range(n)]


def fake_download(url, mode, dest, on_progress=None):
    if url.endswith("id000000001") and not getattr(fake_download, "ok", False):
        raise DownloadError("privado")
    f = dest / ("Tema [" + url[-11:] + "].mp3")
    f.write_bytes(b"x")
    return f


def test_items_carry_id_and_file_name_without_server_path(monkeypatch):
    monkeypatch.setattr(web.downloader, "list_playlist", lambda url, limit: entries())
    monkeypatch.setattr(web.downloader, "download", lambda u, m, d, on_progress=None: fake_download(u, m, d))
    fake_download.ok = True
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"url": PL, "playlist": True, "mode": "audio"})
    data = wait_for(client, {"done"})
    assert [i["id"] for i in data["items"]] == ["id000000000", "id000000001"]
    assert [i["file"] for i in data["items"]] == ["Tema [id000000000].mp3", "Tema [id000000001].mp3"]
    assert "silent-download-" not in str(data) and "/" not in "".join(i["file"] for i in data["items"])


def test_failed_item_has_no_file_and_retry_fills_it(monkeypatch):
    monkeypatch.setattr(web.downloader, "list_playlist", lambda url, limit: entries())
    monkeypatch.setattr(web.downloader, "download", lambda u, m, d, on_progress=None: fake_download(u, m, d))
    fake_download.ok = False
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"url": PL, "playlist": True})
    data = wait_for(client, {"done"})
    assert data["items"][1]["file"] is None and data["items"][1]["id"] == "id000000001"
    fake_download.ok = True
    client.post("/api/downloads/1/retry")
    data = wait_for(client, {"done"})
    assert data["items"][1]["file"] == "Tema [id000000001].mp3"


def test_batch_selection_items_have_ids(monkeypatch):
    monkeypatch.setattr(web.downloader, "download", lambda u, m, d, on_progress=None: fake_download(u, m, d))
    fake_download.ok = True
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"videos": [{"id": "aaaaaaaaaaa", "title": "Uno"}]})
    data = wait_for(client, {"done"})
    assert data["items"][0]["id"] == "aaaaaaaaaaa" and data["items"][0]["file"] == "Tema [aaaaaaaaaaa].mp3"
