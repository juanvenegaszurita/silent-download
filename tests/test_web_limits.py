import threading
import time

from fastapi.testclient import TestClient

from silent_download import web
from silent_download.limits import Scheduler, SlidingWindowLimiter, Ticket

URL = "https://youtu.be/abc123"


def wait_for(client, states, timeout=3.0):
    end = time.time() + timeout
    data = {}
    while time.time() < end:
        data = client.get("/api/status").json()
        if data["state"] in states:
            return data
        time.sleep(0.01)
    raise AssertionError("estado final no alcanzado: " + str(data))


def gated_download(order, release):
    def download(url, mode, dest, on_progress=None):
        order.append(url)
        release.wait(5)
        f = dest / "v.mp4"
        f.write_bytes(b"x")
        return f

    return download


# ---- SlidingWindowLimiter ----

def test_limiter_allows_up_to_limit_then_reports_wait():
    now = [100.0]
    lim = SlidingWindowLimiter(clock=lambda: now[0])
    assert lim.hit("a", 2, 10) == 0
    now[0] += 1
    assert lim.hit("a", 2, 10) == 0
    now[0] += 1
    wait = lim.hit("a", 2, 10)
    assert 7.9 < wait < 8.1
    assert lim.hit("b", 2, 10) == 0  # otra clave no se ve afectada
    now[0] += 8.1
    assert lim.hit("a", 2, 10) == 0  # la ventana se desliza


def test_limiter_rejected_hits_do_not_extend_the_block():
    now = [0.0]
    lim = SlidingWindowLimiter(clock=lambda: now[0])
    lim.hit("a", 1, 10)
    for _ in range(50):
        now[0] += 0.1
        lim.hit("a", 1, 10)
    now[0] = 10.0
    assert lim.hit("a", 1, 10) == 0


# ---- Scheduler ----

def test_scheduler_is_fifo_and_respects_slots():
    sched = Scheduler(1)
    tickets = [Ticket() for _ in range(3)]
    for t in tickets:
        sched.enqueue(t)
    assert [sched.position(t) for t in tickets] == [1, 2, 3]
    order = []

    def run(t, name):
        assert sched.wait_turn(t)
        order.append(name)
        time.sleep(0.05)
        sched.release()

    threads = [threading.Thread(target=run, args=(t, i)) for i, t in enumerate(tickets)]
    for th in reversed(threads):  # aunque los hilos arranquen al revés, manda el orden de la cola
        th.start()
    for th in threads:
        th.join(3)
    assert order == [0, 1, 2]
    assert sched.active() == 0 and sched.waiting() == 0


def test_scheduler_cancel_removes_waiting_ticket():
    sched = Scheduler(1)
    first, second = Ticket(), Ticket()
    sched.enqueue(first)
    assert sched.wait_turn(first)
    sched.enqueue(second)
    result = []
    th = threading.Thread(target=lambda: result.append(sched.wait_turn(second)))
    th.start()
    time.sleep(0.05)
    assert sched.position(second) == 1
    sched.cancel(second)
    th.join(3)
    assert result == [False] and sched.waiting() == 0
    sched.release()


# ---- Cola en la app ----

def test_excess_downloads_wait_in_queue_in_order(monkeypatch):
    order, release = [], threading.Event()
    monkeypatch.setattr(web.downloader, "download", gated_download(order, release))
    monkeypatch.setattr(web, "MAX_CONCURRENT", 1)
    app = web.create_app()
    clients = [TestClient(app) for _ in range(3)]
    for i, c in enumerate(clients):
        resp = c.post("/api/downloads", json={"url": URL + str(i)})
        assert resp.status_code == 202 and resp.json()["state"] == "queued"
    wait_for(clients[0], {"running"})
    s1, s2 = clients[1].get("/api/status").json(), clients[2].get("/api/status").json()
    assert (s1["state"], s1["position"], s1["queue_length"]) == ("queued", 1, 2)
    assert (s2["state"], s2["position"]) == ("queued", 2)
    assert order == [URL + "0"]  # solo una a la vez
    release.set()
    for c in clients:
        wait_for(c, {"done"})
    assert order == [URL + "0", URL + "1", URL + "2"]


def test_cancel_queued_download(monkeypatch):
    order, release = [], threading.Event()
    monkeypatch.setattr(web.downloader, "download", gated_download(order, release))
    monkeypatch.setattr(web, "MAX_CONCURRENT", 1)
    app = web.create_app()
    first, second, third = (TestClient(app) for _ in range(3))
    for i, c in enumerate((first, second, third)):
        c.post("/api/downloads", json={"url": URL + str(i)})
    wait_for(first, {"running"})
    assert first.post("/api/downloads/cancel").status_code == 409  # en curso: no se cancela
    assert second.post("/api/downloads/cancel").status_code == 202
    assert wait_for(second, {"idle"})["state"] == "idle"
    assert third.get("/api/status").json()["position"] == 1
    release.set()
    wait_for(third, {"done"})
    assert order == [URL + "0", URL + "2"]
    assert second.get("/api/history").json() == []


def test_cancel_with_nothing_queued_is_409():
    assert TestClient(web.create_app()).post("/api/downloads/cancel").status_code == 409


def test_full_queue_returns_503_with_retry_after(monkeypatch):
    order, release = [], threading.Event()
    monkeypatch.setattr(web.downloader, "download", gated_download(order, release))
    monkeypatch.setattr(web, "MAX_CONCURRENT", 1)
    monkeypatch.setattr(web, "MAX_QUEUE", 1)
    app = web.create_app()
    a, b, c = (TestClient(app) for _ in range(3))
    assert a.post("/api/downloads", json={"url": URL}).status_code == 202
    wait_for(a, {"running"})
    assert b.post("/api/downloads", json={"url": URL}).status_code == 202  # ocupa la cola
    resp = c.post("/api/downloads", json={"url": URL})
    assert resp.status_code == 503
    assert int(resp.headers["retry-after"]) >= 1
    assert "cola" in resp.json()["detail"]
    release.set()
    wait_for(b, {"done"})


# ---- Cupos por IP y límite de peticiones ----

def test_per_ip_job_cap_applies_across_sessions(monkeypatch):
    order, release = [], threading.Event()
    monkeypatch.setattr(web.downloader, "download", gated_download(order, release))
    monkeypatch.setattr(web, "MAX_JOBS_PER_IP", 1)
    app = web.create_app()
    a, b = TestClient(app), TestClient(app)  # dos cookies, misma IP
    assert a.post("/api/downloads", json={"url": URL}).status_code == 202
    resp = b.post("/api/downloads", json={"url": URL})
    assert resp.status_code == 429 and "Retry-After" in resp.headers
    release.set()
    wait_for(a, {"done"})
    for _ in range(100):  # el cupo se libera al terminar el hilo
        if b.post("/api/downloads", json={"url": URL}).status_code == 202:
            break
        time.sleep(0.02)
    else:
        raise AssertionError("el cupo de la IP no se liberó")


def test_forwarded_for_ignored_unless_trusted(monkeypatch):
    order, release = [], threading.Event()
    monkeypatch.setattr(web.downloader, "download", gated_download(order, release))
    monkeypatch.setattr(web, "MAX_JOBS_PER_IP", 1)
    monkeypatch.delenv("TRUST_FORWARDED_FOR", raising=False)
    app = web.create_app()
    a, b = TestClient(app), TestClient(app)
    a.post("/api/downloads", json={"url": URL}, headers={"X-Forwarded-For": "1.1.1.1"})
    resp = b.post("/api/downloads", json={"url": URL}, headers={"X-Forwarded-For": "2.2.2.2"})
    assert resp.status_code == 429  # el encabezado falsificado no sirve para esquivar el cupo
    release.set()
    wait_for(a, {"done"})


def test_forwarded_for_uses_proxy_entry_when_trusted(monkeypatch):
    order, release = [], threading.Event()
    monkeypatch.setattr(web.downloader, "download", gated_download(order, release))
    monkeypatch.setattr(web, "MAX_JOBS_PER_IP", 1)
    monkeypatch.setenv("TRUST_FORWARDED_FOR", "1")
    app = web.create_app()
    a, b, c = TestClient(app), TestClient(app), TestClient(app)
    # lo que escribe el cliente (primera entrada) se ignora; vale la última, añadida por el proxy
    assert a.post("/api/downloads", json={"url": URL}, headers={"X-Forwarded-For": "9.9.9.9, 1.1.1.1"}).status_code == 202
    assert b.post("/api/downloads", json={"url": URL}, headers={"X-Forwarded-For": "1.1.1.1, 2.2.2.2"}).status_code == 202
    assert c.post("/api/downloads", json={"url": URL}, headers={"X-Forwarded-For": "8.8.8.8, 1.1.1.1"}).status_code == 429
    release.set()
    wait_for(a, {"done"})
    wait_for(b, {"done"})


def test_post_rate_limit_returns_429(monkeypatch):
    monkeypatch.setattr(web, "POST_RATE_MAX", 2)
    client = TestClient(web.create_app())
    codes = [client.post("/api/downloads", json={"url": ""}).status_code for _ in range(3)]
    assert codes == [422, 422, 429]
    resp = client.post("/api/downloads", json={"url": ""})
    assert int(resp.headers["retry-after"]) >= 1 and "Demasiadas" in resp.json()["detail"]
    assert client.get("/api/status").status_code == 200  # leer sigue permitido
    assert client.get("/health").status_code == 200


def test_general_rate_limit_and_no_session_for_blocked_requests(monkeypatch):
    monkeypatch.setattr(web, "API_RATE_MAX", 3)
    app = web.create_app()
    client = TestClient(app)
    assert [client.get("/api/status").status_code for _ in range(3)] == [200, 200, 200]
    blocked = client.get("/api/status")
    assert blocked.status_code == 429 and "set-cookie" not in blocked.headers
    assert client.get("/health").status_code == 200  # el healthcheck nunca se limita


def test_rate_limit_is_per_ip(monkeypatch):
    monkeypatch.setattr(web, "API_RATE_MAX", 1)
    monkeypatch.setenv("TRUST_FORWARDED_FOR", "1")
    client = TestClient(web.create_app())
    assert client.get("/api/status", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 200
    assert client.get("/api/status", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 429
    assert client.get("/api/status", headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 200


def test_oversized_body_and_long_url_rejected():
    client = TestClient(web.create_app())
    big = client.post("/api/downloads", content=b"x" * (web.MAX_BODY_BYTES + 1),
                      headers={"Content-Type": "application/json"})
    assert big.status_code == 413
    long_url = "https://youtu.be/" + "a" * 3000
    assert client.post("/api/downloads", json={"url": long_url}).status_code == 422
