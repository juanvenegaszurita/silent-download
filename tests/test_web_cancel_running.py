"""Cancelar una descarga que ya está en curso (no solo salir de la cola)."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from silent_download import web
from silent_download.downloader import PlaylistEntry

URL = "https://youtu.be/abc12345678"


def wait_for(client, states, timeout=3.0):
    end = time.time() + timeout
    data = {}
    while time.time() < end:
        data = client.get("/api/status").json()
        if data["state"] in states:
            return data
        time.sleep(0.01)
    raise AssertionError("no se alcanzó " + str(states) + ": " + str(data))


def slow_download(started, release=None):
    """Simula a yt-dlp: avisa del avance por trozos hasta que termina o se cancela (el aviso lanza la cancelación)."""

    def download(url, mode, dest, on_progress=None):
        started.set()
        for pct in range(0, 100, 5):
            if release is not None and release.is_set():
                break
            on_progress(pct)
            time.sleep(0.02)
        f = dest / "Tema [abc12345678].mp3"
        f.write_bytes(b"x")
        return f

    return download


@pytest.fixture
def running(monkeypatch):
    """Una descarga de video suelto que avanza despacio."""
    started = threading.Event()
    monkeypatch.setattr(web.downloader, "download", slow_download(started))
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"url": URL})
    assert started.wait(2)
    wait_for(client, {"running"})
    return client


def test_cancel_running_single_download_stops_it_and_removes_its_files(running):
    root = next(iter(running.app.state.sessions._by_id.values())).root
    assert running.post("/api/downloads/cancel").status_code == 202
    data = wait_for(running, {"error"})
    assert data["message"] == web.CANCELLED_MESSAGE and data["file"] is None
    assert not list(root.rglob("*.mp3"))  # nada queda en el servidor
    assert running.get("/api/file").status_code == 404
    hist = running.get("/api/history").json()
    assert hist and hist[0]["state"] == "error"  # queda anotada en el historial como no completada


def test_status_reports_cancelling_until_the_download_stops(monkeypatch):
    started, release = threading.Event(), threading.Event()

    def stuck(url, mode, dest, on_progress=None):  # no avisa de avance: solo se entera de la cancelación al terminar
        started.set()
        release.wait(3)
        f = dest / "x.mp3"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(web.downloader, "download", stuck)
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"url": URL})
    assert started.wait(2)
    assert client.get("/api/status").json()["cancelling"] is False
    client.post("/api/downloads/cancel")
    assert client.get("/api/status").json()["cancelling"] is True
    release.set()
    data = wait_for(client, {"error", "done"})
    assert data["state"] == "error" and data["message"] == web.CANCELLED_MESSAGE  # aunque acabó, se respeta la cancelación
    assert data["cancelling"] is False
    assert client.get("/api/file").status_code == 404


def test_cancel_can_be_retried_after_cancelling(monkeypatch, running):
    running.post("/api/downloads/cancel")
    wait_for(running, {"error"})
    monkeypatch.setattr(web.downloader, "download", slow_download(threading.Event(), threading.Event()))
    assert running.post("/api/downloads", json={"url": URL}).status_code == 202  # no queda bloqueada la sesión
    assert wait_for(running, {"done"})["state"] == "done"
    assert running.get("/api/status").json()["cancelling"] is False


def test_cancel_with_nothing_running_is_409_and_message_says_so():
    resp = TestClient(web.create_app()).post("/api/downloads/cancel")
    assert resp.status_code == 409 and "cancelar" in resp.json()["detail"]


def test_cancel_only_affects_your_own_download(monkeypatch):
    started = threading.Event()
    monkeypatch.setattr(web.downloader, "download", slow_download(started))
    app = web.create_app()
    mine, other = TestClient(app), TestClient(app)
    mine.post("/api/downloads", json={"url": URL})
    assert started.wait(2)
    assert other.post("/api/downloads/cancel").status_code == 409  # la otra persona no tiene nada que cancelar
    assert wait_for(mine, {"done"})["state"] == "done"


def test_cancel_batch_stops_the_current_video_and_marks_the_rest_as_cancelled(monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []

    def download(url, mode, dest, on_progress=None):
        calls.append(url)
        if len(calls) == 1:  # el primero termina bien
            f = dest / "Uno [aaaaaaaaaaa].mp3"
            f.write_bytes(b"x")
            return f
        started.set()  # el segundo se queda avanzando hasta que lo cancelan
        while not release.is_set():
            on_progress(10)
            time.sleep(0.02)
        raise AssertionError("debió cancelarse antes")

    monkeypatch.setattr(web.downloader, "download", download)
    client = TestClient(web.create_app())
    videos = [{"id": c * 11, "title": f"V{c}"} for c in "abcd"]
    client.post("/api/downloads", json={"videos": videos, "mode": "audio"})
    assert started.wait(2)
    client.post("/api/downloads/cancel")
    data = wait_for(client, {"done", "error"})
    release.set()
    assert data["state"] == "done" and "Cancelada: 1 de 4" in data["message"]
    states = [(i["state"], i["message"]) for i in data["items"]]
    assert states[0][0] == "done"
    assert states[1] == ("error", web.CANCELLED_MESSAGE)
    assert states[2] == states[3] == ("error", "Cancelada")
    assert len(calls) == 2  # los videos que faltaban ni se intentaron
    assert client.get("/api/file/0").status_code == 200  # lo ya descargado se puede guardar
    assert client.get("/api/file/2").status_code == 404


def test_cancel_batch_with_nothing_finished_is_an_error_that_can_be_retried(monkeypatch):
    started = threading.Event()
    monkeypatch.setattr(web.downloader, "download", slow_download(started))
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"videos": [{"id": "a" * 11, "title": "A"}, {"id": "b" * 11, "title": "B"}], "mode": "audio"})
    assert started.wait(2)
    client.post("/api/downloads/cancel")
    data = wait_for(client, {"error", "done"})
    assert data["state"] == "error" and data["message"] == web.CANCELLED_MESSAGE
    assert all(i["state"] == "error" for i in data["items"])
    # cada video cancelado se puede reintentar con el botón de siempre
    assert client.post("/api/downloads/0/retry").status_code == 202
    assert wait_for(client, {"done"})["items"][0]["state"] == "done"


def test_queued_retry_is_not_cancellable_but_a_running_one_is(monkeypatch):
    started = threading.Event()
    monkeypatch.setattr(web.downloader, "download", slow_download(started))
    client = TestClient(web.create_app())
    client.post("/api/downloads", json={"videos": [{"id": "a" * 11, "title": "A"}], "mode": "audio"})
    started.wait(2)
    client.post("/api/downloads/cancel")
    wait_for(client, {"error"})
    started.clear()
    client.post("/api/downloads/0/retry")
    assert started.wait(2)
    assert client.post("/api/downloads/cancel").status_code == 202  # el reintento en curso también se cancela
    assert wait_for(client, {"error"})["items"][0]["message"] == web.CANCELLED_MESSAGE


def test_page_shows_a_cancel_button_while_running_and_while_cancelling():
    page = TestClient(web.create_app()).get("/").text
    for marker in ("Cancelar descarga", "Cancelando…", "s.cancelling"):
        assert marker in page, marker
