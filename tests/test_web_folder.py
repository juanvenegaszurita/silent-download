import time

import pytest
from fastapi.testclient import TestClient

from silent_download import web

URL = "https://youtu.be/abc123"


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
    f = dest / "canción ñ [abc123].mp3"
    f.write_bytes(b"datos")
    return f


def start(client, monkeypatch):
    monkeypatch.setattr(web.downloader, "download", real_file)
    client.post("/api/downloads", json={"url": URL, "mode": "audio"})
    return wait_for(client, {"done"})


def test_keep_serves_the_file_repeatedly_and_keeps_state(client, monkeypatch):
    start(client, monkeypatch)
    for _ in range(3):
        resp = client.get("/api/file", params={"keep": 1})
        assert resp.status_code == 200 and resp.content == b"datos"
    assert client.get("/api/status").json()["state"] == "done"  # no vuelve a reposo


def test_keep_filename_is_readable_by_the_page(client, monkeypatch):
    start(client, monkeypatch)
    cd = client.get("/api/file", params={"keep": 1}).headers["content-disposition"]
    assert cd.startswith("attachment;") and "filename*=utf-8''" in cd and "%C3%B1" in cd  # ñ codificada


def test_without_keep_it_is_still_one_shot(client, monkeypatch):
    start(client, monkeypatch)
    assert client.get("/api/file").status_code == 200
    assert client.get("/api/file").status_code == 404
    assert client.get("/api/file", params={"keep": 1}).status_code == 404


def test_keep_without_a_finished_download_is_404(client):
    assert client.get("/api/file", params={"keep": 1}).status_code == 404


def test_keep_is_not_available_while_running(client, monkeypatch):
    import threading

    release = threading.Event()

    def slow(url, mode, dest, on_progress=None):
        release.wait(3)
        return real_file(url, mode, dest)

    monkeypatch.setattr(web.downloader, "download", slow)
    client.post("/api/downloads", json={"url": URL})
    assert client.get("/api/file", params={"keep": 1}).status_code == 404
    release.set()
    wait_for(client, {"done"})


def test_kept_file_is_removed_when_next_download_starts(client, monkeypatch):
    start(client, monkeypatch)
    kept = client.app.state.sessions._by_id[client.cookies[web.SESSION_COOKIE]].path
    assert kept.is_file()
    client.get("/api/file", params={"keep": 1})
    client.post("/api/downloads", json={"url": URL})
    wait_for(client, {"done"})
    assert not kept.exists()


def test_keep_is_per_session(monkeypatch):
    app = web.create_app()
    a, b = TestClient(app), TestClient(app)
    start(a, monkeypatch)
    assert b.get("/api/file", params={"keep": 1}).status_code == 404


def test_page_has_folder_picker_ui(client):
    html = client.get("/").text
    for marker in ("showDirectoryPicker", 'id="dest-folder"', 'id="folder-pick"', 'id="folder-grant"',
                   'id="folder-forget"', 'id="folder-unsupported"', "createWritable", "queryPermission"):
        assert marker in html
