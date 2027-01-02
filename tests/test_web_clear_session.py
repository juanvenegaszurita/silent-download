"""Limpiar el dispositivo también vacía lo que el servidor guarda de la sesión (si no, la página lo vuelve a guardar al recargar)."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from silent_download import web

URL = "https://youtu.be/abc12345678"
LIST = "https://www.youtube.com/playlist?list=PLabcdefghijk"


def wait_done(client, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        data = client.get("/api/status").json()
        if data["state"] in ("done", "error"):
            return data
        time.sleep(0.01)
    raise AssertionError("no terminó")


def fake(url, mode, dest, on_progress=None):
    f = dest / "Tema [abc12345678].mp3"
    f.write_bytes(b"x")
    return f


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(web.downloader, "download", fake)
    return TestClient(web.create_app())


def test_clear_removes_finished_download_history_and_server_files(client):
    client.post("/api/downloads", json={"videos": [{"id": "abc12345678", "title": "Tema"}], "mode": "audio"})
    done = wait_done(client)
    assert done["state"] == "done" and done["items"]
    root = next(iter(client.app.state.sessions._by_id.values())).root
    assert root.exists()
    assert client.get("/api/history").json()
    resp = client.delete("/api/session-data")
    assert resp.status_code == 200
    after = client.get("/api/status").json()
    assert after["state"] == "idle" and after["items"] == [] and after["file"] is None
    assert client.get("/api/history").json() == []
    assert client.get("/api/file/0").status_code == 404 and client.get("/api/file").status_code == 404
    assert not root.exists()  # los archivos pendientes de recoger se borran del disco


def test_clear_keeps_job_and_epoch_so_the_next_download_is_not_mistaken_for_a_saved_one(client):
    client.post("/api/downloads", json={"url": URL})
    before = wait_done(client)
    client.delete("/api/session-data")
    idle = client.get("/api/status").json()
    assert (idle["job"], idle["epoch"]) == (before["job"], before["epoch"])
    client.post("/api/downloads", json={"url": URL})
    after = wait_done(client)
    assert after["job"] == before["job"] + 1 and after["epoch"] == before["epoch"]


def test_clear_is_refused_while_a_download_is_running_and_touches_nothing(monkeypatch):
    release = threading.Event()

    def slow(url, mode, dest, on_progress=None):
        release.wait(3)
        return fake(url, mode, dest)

    monkeypatch.setattr(web.downloader, "download", slow)
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"url": URL})
    resp = client.delete("/api/session-data")
    assert resp.status_code == 409 and "en curso" in resp.json()["detail"]
    assert client.get("/api/status").json()["state"] in ("queued", "running")
    release.set()
    assert wait_done(client)["state"] == "done"


def test_clear_on_an_idle_session_is_harmless(client):
    assert client.delete("/api/session-data").status_code == 200
    assert client.get("/api/status").json()["state"] == "idle"


def test_clear_only_affects_the_current_session(client):
    other = TestClient(client.app)
    client.post("/api/downloads", json={"url": URL})
    wait_done(client)
    other.post("/api/downloads", json={"url": URL})
    wait_done(other)
    client.delete("/api/session-data")
    assert client.get("/api/history").json() == []
    assert other.get("/api/history").json() != []  # la sesión de otra persona sigue intacta


def test_clear_requires_login_when_login_is_on(monkeypatch, tmp_path):
    monkeypatch.setenv(web.ENV_AUTH, "on")
    monkeypatch.setenv(web.ENV_MASTER_EMAIL, "m@example.com")
    monkeypatch.setenv(web.ENV_MASTER_PASSWORD, "clave-del-master")
    monkeypatch.setenv(web.ENV_DB, str(tmp_path / "a.db"))
    assert TestClient(web.create_app()).delete("/api/session-data").status_code == 401


def test_page_clears_the_server_first_and_offers_a_forced_total_wipe():
    page = TestClient(web.create_app()).get("/").text
    body = page.split("async function wipeData(opts) {")[1].split('document.getElementById("wipe-open")')[0]
    # el servidor se vacía antes de tocar sessionStorage: sin eso la página volvería a guardar la última descarga
    assert body.index('"/api/session-data"') < body.index("sessionStorage.clear()")
    assert "if (e.status === 409) { return [e.message]; }" in body  # una descarga en curso: no se borra nada a medias
    assert 'id="wipe-force"' in page and "Borrado total forzado" in page
    forced = page.split("async function wipeEverythingHere() {")[1].split("async function wipeData")[0]
    for marker in ("localStorage.clear()", "sessionStorage.clear()", "root.removeEntry(name, { recursive: true })",
                   "indexedDB.databases", "deleteIndexedDb(name)", "caches.delete(k)", "reg.unregister()"):
        assert marker in forced, marker
    # las conexiones a IndexedDB se cierran: una abierta impide borrar la base
    assert page.count("db.close()") == 2
