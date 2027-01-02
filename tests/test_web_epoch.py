"""Tras reiniciar el servidor el contador de descargas vuelve a 1: la página no debe confundirlo con una ya guardada."""

import time

from fastapi.testclient import TestClient

from silent_download import web


def wait_done(client):
    end = time.time() + 3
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


def test_same_job_number_after_a_restart_has_a_different_epoch(monkeypatch):
    monkeypatch.setattr(web.downloader, "download", fake)
    seen = []
    for _ in range(2):  # dos «arranques» del servidor = dos apps
        client = TestClient(web.create_app())
        client.post("/api/downloads", json={"url": "https://youtu.be/abc12345678"})
        data = wait_done(client)
        seen.append((data["job"], data["epoch"]))
    assert seen[0][0] == seen[1][0] == 1  # el número se repite...
    assert seen[0][1] != seen[1][1]  # ...pero el identificador no


def test_epoch_is_stable_within_a_session_and_differs_between_sessions(monkeypatch):
    monkeypatch.setattr(web.downloader, "download", fake)
    app = web.create_app()
    a, b = TestClient(app), TestClient(app)
    first = a.get("/api/status").json()["epoch"]
    a.post("/api/downloads", json={"url": "https://youtu.be/abc12345678"})
    wait_done(a)
    assert a.get("/api/status").json()["epoch"] == first  # no cambia mientras dura la sesión
    assert b.get("/api/status").json()["epoch"] != first


def test_page_identifies_the_current_download_by_epoch_and_number():
    html = TestClient(web.create_app()).get("/").text
    assert 'function jobKey(s) { return (s.epoch || "") + "-" + (s.job || 0); }' in html
    assert "currentJob = jobKey(s);" in html
    assert "jobKey(s) !== historyJob" in html
    assert "s.job !== historyJob" not in html and "currentJob = s.job" not in html
