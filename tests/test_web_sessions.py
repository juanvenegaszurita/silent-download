import threading
import time

from fastapi.testclient import TestClient

from silent_download import downloader, web
from silent_download.errors import DownloadError

URL = "https://youtu.be/abc123"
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


def ok_download(url, mode, dest, on_progress=None):
    f = dest / "video [abc123].mp4"
    f.write_bytes(b"x")
    return f


def test_session_cookie_set_and_reused():
    client = TestClient(web.create_app())
    resp = client.get("/api/status")
    cookie = resp.headers["set-cookie"]
    assert web.SESSION_COOKIE in cookie and "HttpOnly" in cookie
    assert web.SESSION_COOKIE in client.cookies


def test_health_and_theme_do_not_create_sessions():
    client = TestClient(web.create_app())
    assert "set-cookie" not in client.get("/health").headers
    assert "set-cookie" not in client.get("/theme.css").headers


def test_unknown_cookie_gets_a_fresh_session_id():
    client = TestClient(web.create_app(), cookies={web.SESSION_COOKIE: "forjada"})
    resp = client.get("/api/status")
    assert "forjada" not in resp.headers["set-cookie"]


def test_sessions_are_isolated(monkeypatch):
    monkeypatch.setattr(web.downloader, "download", ok_download)
    app = web.create_app()
    a, b = TestClient(app), TestClient(app)
    a.post("/api/downloads", json={"url": URL})
    wait_for(a, {"done"})
    assert b.get("/api/status").json()["state"] == "idle"
    assert b.get("/api/history").json() == []
    assert b.get("/api/file").status_code == 404
    assert a.get("/api/file").status_code == 200


def test_status_survives_reload_while_running(monkeypatch):
    release = threading.Event()

    def slow(url, mode, dest, on_progress=None):
        on_progress(55)
        release.wait(3)
        return ok_download(url, mode, dest)

    monkeypatch.setattr(web.downloader, "download", slow)
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"url": URL})
    end = time.time() + 3
    while time.time() < end and client.get("/api/status").json()["progress"] != 55:
        time.sleep(0.01)
    # "recargar": una conexión nueva con la misma cookie ve el mismo avance
    again = TestClient(client.app, cookies=dict(client.cookies))
    data = again.get("/api/status").json()
    assert data["state"] == "running" and data["progress"] == 55 and data["job"] == 1
    release.set()
    wait_for(client, {"done"})


def test_history_records_jobs_newest_first(monkeypatch):
    monkeypatch.setattr(web.downloader, "download", ok_download)
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"url": URL, "mode": "audio"})
    wait_for(client, {"done"})
    client.get("/api/file")

    def boom(url, mode, dest, on_progress=None):
        raise DownloadError("no disponible")

    monkeypatch.setattr(web.downloader, "download", boom)
    client.post("/api/downloads", json={"url": URL})
    wait_for(client, {"error"})
    hist = client.get("/api/history").json()
    assert [h["state"] for h in hist] == ["error", "done"]
    assert hist[0]["message"] == "no disponible" and hist[0]["url"] == URL
    assert hist[1]["title"] == "video [abc123].mp4" and hist[1]["mode"] == "audio"
    assert [h["job"] for h in hist] == [2, 1]
    assert "silent-download-" not in str(hist)


def test_history_playlist_updates_after_retry(monkeypatch):
    calls = {"n": 0}

    def flaky(url, mode, dest, on_progress=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise DownloadError("x")
        return ok_download(url, mode, dest)

    entries = [downloader.PlaylistEntry("id%09d" % i, "V%d" % i) for i in range(2)]
    monkeypatch.setattr(web.downloader, "list_playlist", lambda url, limit: entries)
    monkeypatch.setattr(web.downloader, "download", flaky)
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"url": PL, "playlist": True})
    wait_for(client, {"done"})
    first = client.get("/api/history").json()
    assert len(first) == 1 and [i["state"] for i in first[0]["items"]] == ["done", "error"]
    client.post("/api/downloads/1/retry")
    wait_for(client, {"done"})
    time.sleep(0.05)
    again = client.get("/api/history").json()
    assert len(again) == 1 and [i["state"] for i in again[0]["items"]] == ["done", "done"]


def test_history_is_capped(monkeypatch):
    monkeypatch.setattr(web.downloader, "download", ok_download)
    monkeypatch.setattr(web, "MAX_HISTORY", 3)
    client = TestClient(web.create_app())
    for _ in range(5):
        client.post("/api/downloads", json={"url": URL})
        wait_for(client, {"done"})
        client.get("/api/file")
    assert [h["job"] for h in client.get("/api/history").json()] == [5, 4, 3]


def test_global_concurrency_cap(monkeypatch):
    release = threading.Event()

    def slow(url, mode, dest, on_progress=None):
        release.wait(3)
        return ok_download(url, mode, dest)

    monkeypatch.setattr(web.downloader, "download", slow)
    monkeypatch.setattr(web, "MAX_CONCURRENT", 2)
    app = web.create_app()
    clients = [TestClient(app) for _ in range(3)]
    codes = [c.post("/api/downloads", json={"url": URL}).status_code for c in clients]
    assert codes == [202, 202, 409]
    assert "ocupado" in clients[2].post("/api/downloads", json={"url": URL}).json()["detail"]
    release.set()
    wait_for(clients[0], {"done"})


def test_idle_sessions_are_evicted_over_the_cap(monkeypatch):
    monkeypatch.setattr(web, "MAX_SESSIONS", 2)
    app = web.create_app()
    first = TestClient(app)
    first.get("/api/status")
    old_cookie = first.cookies[web.SESSION_COOKIE]
    for _ in range(2):
        TestClient(app).get("/api/status")
    again = TestClient(app, cookies={web.SESSION_COOKIE: old_cookie})
    resp = again.get("/api/status")
    assert old_cookie not in resp.headers["set-cookie"]
