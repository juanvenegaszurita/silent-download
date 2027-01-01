import http.client
import io
import threading
import time

import pytest
from fastapi.testclient import TestClient

from silent_download import downloader, stream, web
from silent_download.errors import DownloadError, StreamError

VID = "dQw4w9WgXcQ"
AUDIO = b"0123456789" * 1000  # 10 000 bytes


@pytest.fixture(autouse=True)
def relaxed_audio_limits(monkeypatch):
    monkeypatch.setattr(web, "AUDIO_RATE_MAX", 10**9)


class FakeUpstream:
    def __init__(self, status=200, data=AUDIO, content_range=None, content_type="audio/mp4"):
        self.status = status
        self.headers = http.client.HTTPMessage()
        self.headers["Content-Type"] = content_type
        self.headers["Content-Length"] = str(len(data))
        if content_range:
            self.headers["Content-Range"] = content_range
        self._data = io.BytesIO(data)
        self.closed = False

    def read(self, n):
        return self._data.read(n)

    def close(self):
        self.closed = True


class Env:
    """Sustituye yt-dlp y la conexión de origen; registra lo que recibe."""

    def __init__(self, monkeypatch):
        self.resolved = []
        self.opened = []
        self.upstreams = []
        self.respond = lambda url, headers, rng: FakeUpstream()
        monkeypatch.setattr(web.downloader, "resolve_audio", self._resolve)
        monkeypatch.setattr(web.stream, "open_upstream", self._open)

    def _resolve(self, vid):
        self.resolved.append(vid)
        return downloader.AudioStream(
            "https://rr1---sn-x.googlevideo.com/videoplayback?id=" + vid,
            {"User-Agent": "UA"}, "audio/mp4", "Título")

    def _open(self, url, headers, rng):
        self.opened.append((url, headers, rng))
        up = self.respond(url, headers, rng)
        self.upstreams.append(up)
        return up


@pytest.fixture
def env(monkeypatch):
    return Env(monkeypatch)


@pytest.fixture
def client(env):
    return TestClient(web.create_app())


# ---- /api/audio ----

def test_streams_full_audio_with_headers(client, env):
    resp = client.get(f"/api/audio/{VID}")
    assert resp.status_code == 200 and resp.content == AUDIO
    assert resp.headers["content-type"] == "audio/mp4"
    assert resp.headers["accept-ranges"] == "bytes" and resp.headers["content-length"] == str(len(AUDIO))
    assert env.opened[0][0].startswith("https://rr1---sn-x.googlevideo.com/") and env.opened[0][2] is None
    assert env.opened[0][1] == {"User-Agent": "UA"}  # cabeceras que pidió yt-dlp
    assert env.upstreams[0].closed


def test_range_request_is_forwarded_for_seeking(client, env):
    env.respond = lambda url, headers, rng: FakeUpstream(
        206, AUDIO[5000:], f"bytes 5000-{len(AUDIO) - 1}/{len(AUDIO)}")
    resp = client.get(f"/api/audio/{VID}", headers={"Range": "bytes=5000-"})
    assert resp.status_code == 206 and resp.content == AUDIO[5000:]
    assert resp.headers["content-range"] == f"bytes 5000-{len(AUDIO) - 1}/{len(AUDIO)}"
    assert env.opened[0][2] == "bytes=5000-"


def test_unsatisfiable_range_is_passed_through(client, env):
    env.respond = lambda *a: FakeUpstream(416, b"", "bytes */10000")
    resp = client.get(f"/api/audio/{VID}", headers={"Range": "bytes=99999-"})
    assert resp.status_code == 416


def test_resolution_is_cached_between_requests(client, env):
    client.get(f"/api/audio/{VID}")
    client.get(f"/api/audio/{VID}", headers={"Range": "bytes=10-"})
    assert env.resolved == [VID]


@pytest.mark.parametrize("bad", ["corto", "a" * 12, "abc$defghij", "..%2F..%2Fetc"])
def test_invalid_video_id_is_404(client, env, bad):
    assert client.get(f"/api/audio/{bad}").status_code == 404
    assert env.resolved == []


def test_resolve_error_is_502_with_message(client, monkeypatch):
    def boom(vid):
        raise DownloadError("No se pudo obtener el audio: video privado")

    monkeypatch.setattr(web.downloader, "resolve_audio", boom)
    resp = client.get(f"/api/audio/{VID}")
    assert resp.status_code == 502 and "video privado" in resp.json()["detail"]


def test_failed_resolution_is_not_cached(client, env, monkeypatch):
    calls = {"n": 0}
    original = env._resolve

    def flaky(vid):
        calls["n"] += 1
        if calls["n"] == 1:
            raise DownloadError("fallo temporal")
        return original(vid)

    monkeypatch.setattr(web.downloader, "resolve_audio", flaky)
    assert client.get(f"/api/audio/{VID}").status_code == 502
    assert client.get(f"/api/audio/{VID}").status_code == 200


def test_unexpected_error_hides_details(client, monkeypatch):
    def boom(vid):
        raise RuntimeError("secreto interno /srv/x")

    monkeypatch.setattr(web.downloader, "resolve_audio", boom)
    resp = client.get(f"/api/audio/{VID}")
    assert resp.status_code == 502 and "secreto" not in resp.text


def test_upstream_rejection_is_502_and_invalidates_cache(client, env):
    env.respond = lambda *a: FakeUpstream(403, b"")
    assert client.get(f"/api/audio/{VID}").status_code == 502
    assert env.upstreams[0].closed
    env.respond = lambda *a: FakeUpstream()
    assert client.get(f"/api/audio/{VID}").status_code == 200
    assert env.resolved == [VID, VID]  # la URL caducada se resolvió de nuevo


def test_upstream_connection_error_is_502(client, monkeypatch, env):
    def fail(url, headers, rng):
        raise StreamError("No se pudo conectar con YouTube para obtener el audio.")

    monkeypatch.setattr(web.stream, "open_upstream", fail)
    resp = client.get(f"/api/audio/{VID}")
    assert resp.status_code == 502 and "conectar" in resp.json()["detail"]


def test_foreign_host_from_resolver_is_refused(monkeypatch):
    monkeypatch.setattr(web.downloader, "resolve_audio", lambda vid: downloader.AudioStream(
        "https://evil.example.com/a.m4a", {}, "audio/mp4", "x"))
    client = TestClient(web.create_app())  # open_upstream real: la lista permitida lo rechaza
    resp = client.get(f"/api/audio/{VID}")
    assert resp.status_code == 502 and "no está permitida" in resp.json()["detail"]


def test_audio_is_rate_limited_per_ip(env, monkeypatch):
    monkeypatch.setattr(web, "AUDIO_RATE_MAX", 2)
    client = TestClient(web.create_app())
    codes = [client.get(f"/api/audio/{VID}").status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_concurrent_streams_are_capped_and_released(env, monkeypatch):
    monkeypatch.setattr(web, "MAX_STREAMS_PER_IP", 1)
    client = TestClient(web.create_app())
    env.respond = lambda *a: FakeUpstream(data=b"x" * 500_000)
    with client.stream("GET", f"/api/audio/{VID}") as first:
        assert first.status_code == 200
        second = client.get(f"/api/audio/{VID}")
        assert second.status_code == 503 and "Retry-After" in second.headers
        first.read()
    for _ in range(100):  # el cupo se libera al terminar el envío
        if client.get(f"/api/audio/{VID}").status_code == 200:
            break
        time.sleep(0.02)
    else:
        raise AssertionError("el cupo de reproducción no se liberó")


def test_total_stream_cap(env, monkeypatch):
    monkeypatch.setattr(web, "MAX_STREAMS", 1)
    monkeypatch.setattr(web, "MAX_STREAMS_PER_IP", 5)
    env.respond = lambda *a: FakeUpstream(data=b"x" * 500_000)
    app = web.create_app()
    a, b = TestClient(app), TestClient(app)
    with a.stream("GET", f"/api/audio/{VID}") as first:
        assert first.status_code == 200
        assert b.get(f"/api/audio/{VID}").status_code == 503
        first.read()


# ---- stream.py ----

@pytest.mark.parametrize("url,ok", [
    ("https://rr3---sn-abc.googlevideo.com/videoplayback?x=1", True),
    ("https://www.youtube.com/x", True),
    ("https://youtube.com/x", True),
    ("http://rr3---sn-abc.googlevideo.com/x", False),
    ("https://googlevideo.com.evil.com/x", False),
    ("https://evilgooglevideo.com/x", False),
    ("https://evil.com/?u=googlevideo.com", False),
    ("file:///etc/passwd", False),
    ("", False),
])
def test_is_allowed(url, ok):
    assert stream.is_allowed(url) is ok


def test_open_upstream_rejects_disallowed_url_without_network():
    with pytest.raises(StreamError):
        stream.open_upstream("https://evil.com/x", {}, None)


def test_redirect_to_foreign_host_is_blocked():
    handler = stream._CheckedRedirect()
    with pytest.raises(StreamError):
        handler.redirect_request(None, None, 302, "Found", {}, "https://evil.com/x")


def test_open_upstream_sends_range_and_strips_unsafe_headers(monkeypatch):
    seen = {}

    class Opener:
        def open(self, req, timeout):
            seen["headers"] = dict(req.header_items())
            return FakeUpstream()

    monkeypatch.setattr(stream, "_OPENER", Opener())
    stream.open_upstream("https://a.googlevideo.com/x", {"User-Agent": "UA", "Range": "bytes=0-", "Host": "h",
                                                        "Accept-Encoding": "gzip"}, "bytes=5-")
    assert seen["headers"]["Range"] == "bytes=5-" and seen["headers"]["User-agent"] == "UA"
    assert seen["headers"]["Accept-encoding"] == "identity" and "Host" not in seen["headers"]


def test_resolve_cache_ttl_and_single_flight():
    now = [0.0]
    calls = []
    gate = threading.Event()

    def resolver(key):
        calls.append(key)
        gate.wait(2)
        return object()

    cache = stream.ResolveCache(resolver, ttl=10, clock=lambda: now[0])
    results = []
    threads = [threading.Thread(target=lambda: results.append(cache.get("a"))) for _ in range(4)]
    for t in threads:
        t.start()
    time.sleep(0.1)
    gate.set()
    for t in threads:
        t.join(3)
    assert len(calls) == 1 and len({id(r) for r in results}) == 1  # una sola resolución para todos
    now[0] = 11
    cache.get("a")
    assert len(calls) == 2  # caducó


def test_resolve_cache_is_bounded():
    cache = stream.ResolveCache(lambda k: k, ttl=1000, maxsize=3)
    for k in "abcde":
        cache.get(k)
    assert len(cache._entries) <= 3


def test_limiter_caps_per_ip_and_total_and_release_is_idempotent():
    lim = stream.StreamLimiter(max_total=3, max_per_ip=2, lease_seconds=100)
    a1, a2 = lim.acquire("a"), lim.acquire("a")
    assert a1 and a2 and lim.acquire("a") is None  # tope por IP
    b1 = lim.acquire("b")
    assert b1 and lim.acquire("c") is None  # tope total
    a1.release()
    a1.release()
    assert lim.active() == 2 and lim.acquire("c")


def test_limiter_reclaims_forgotten_leases_and_closes_their_upstream():
    now = [0.0]
    lim = stream.StreamLimiter(1, 1, lease_seconds=10, clock=lambda: now[0])
    lease = lim.acquire("a")
    up = FakeUpstream()
    lease.attach(up)
    assert not lease.expired() and lim.acquire("b") is None
    now[0] = 10 + stream.LEASE_GRACE + 1
    assert lease.expired()
    assert lim.acquire("b") is not None  # el cupo olvidado se reclama
    assert up.closed
    lease.release()  # soltar el viejo no debe liberar el cupo del nuevo
    assert lim.active() == 1


# ---- downloader.resolve_audio ----

def fake_ydl(info):
    class FakeYDL:
        def __init__(self, opts):
            FakeYDL.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, target, download=False):
            FakeYDL.target = target
            if isinstance(info, Exception):
                raise info
            return info

    return FakeYDL


def test_resolve_audio_prefers_m4a_and_returns_direct_url(monkeypatch):
    info = {"url": "https://rr1.googlevideo.com/a", "ext": "m4a", "title": "Canción",
            "http_headers": {"User-Agent": "UA"}, "protocol": "https"}
    fake = fake_ydl(info)
    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", fake)
    audio = downloader.resolve_audio(VID)
    assert audio == downloader.AudioStream("https://rr1.googlevideo.com/a", {"User-Agent": "UA"},
                                           "audio/mp4", "Canción")
    assert fake.opts["format"].startswith("bestaudio[ext=m4a]") and fake.opts["noplaylist"] is True
    assert fake.target == "https://www.youtube.com/watch?v=" + VID


@pytest.mark.parametrize("info", [{}, {"url": None}, {"url": "https://x/m.m3u8", "protocol": "m3u8_native"}])
def test_resolve_audio_rejects_non_direct_streams(monkeypatch, info):
    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", fake_ydl(info))
    with pytest.raises(DownloadError, match="reproducir"):
        downloader.resolve_audio(VID)


def test_resolve_audio_wraps_ytdlp_errors(monkeypatch):
    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", fake_ydl(downloader.YtDlpError("privado")))
    with pytest.raises(DownloadError, match="audio"):
        downloader.resolve_audio(VID)
