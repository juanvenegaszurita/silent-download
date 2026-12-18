import io
import threading
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from silent_download import downloader, web
from silent_download.errors import DownloadError

V1, V2, V3 = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"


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


def fake_ydl(info, seen=None):
    class FakeYDL:
        def __init__(self, opts):
            if seen is not None:
                seen["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, target, download=False):
            if seen is not None:
                seen["target"] = target
            if isinstance(info, Exception):
                raise info
            return info

    return FakeYDL


# ---- downloader.search ----

def test_search_videos_parses_and_filters(monkeypatch):
    seen = {}
    info = {"entries": [
        {"id": V1, "title": "Uno", "channel": "Canal", "duration": 61.0},
        {"id": "corto", "title": "no es un video"},
        None,
        {"id": V2, "title": None, "uploader": "Otro"},
    ]}
    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", fake_ydl(info, seen))
    res = downloader.search("hola mundo", "video", 5)
    assert seen["target"] == "ytsearch5:hola mundo"
    assert [(r.id, r.title, r.channel, r.duration) for r in res] == [
        (V1, "Uno", "Canal", 61), (V2, V2, "Otro", None)]
    assert res[0].url == "https://www.youtube.com/watch?v=" + V1


def test_search_playlists_keeps_only_playlists(monkeypatch):
    seen = {}
    info = {"entries": [
        {"id": "PLabcdefghijk123", "title": "Lista", "channel": "C", "playlist_count": 12},
        {"id": "UCabcdefghijklmnop", "title": "Un canal"},
        {"id": V1, "title": "Un video"},
    ]}
    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", fake_ydl(info, seen))
    res = downloader.search("rock & roll", "playlist", 5)
    assert "search_query=rock%20%26%20roll" in seen["target"]
    assert seen["target"].endswith("sp=" + downloader.PLAYLIST_FILTER)
    assert [(r.kind, r.id, r.count) for r in res] == [("playlist", "PLabcdefghijk123", 12)]
    assert res[0].url == "https://www.youtube.com/playlist?list=PLabcdefghijk123"


def test_search_error_becomes_download_error(monkeypatch):
    err = downloader.YtDlpError("sin red")
    monkeypatch.setattr(downloader.yt_dlp, "YoutubeDL", fake_ydl(err))
    with pytest.raises(DownloadError, match="buscar"):
        downloader.search("x", "video", 3)


# ---- /api/search y /api/playlist ----

def test_api_search_returns_results(client, monkeypatch):
    calls = []

    def fake_search(query, kind, limit):
        calls.append((query, kind, limit))
        return [downloader.SearchResult("video", V1, "Uno", "Canal", 90, None)]

    monkeypatch.setattr(web.downloader, "search", fake_search)
    resp = client.get("/api/search", params={"q": "  hola   mundo ", "kind": "video"})
    assert resp.status_code == 200
    assert resp.json() == [{"kind": "video", "id": V1, "title": "Uno", "channel": "Canal",
                            "duration": 90, "count": None,
                            "url": "https://www.youtube.com/watch?v=" + V1}]
    assert calls == [("hola mundo", "video", web.MAX_SEARCH_RESULTS)]


@pytest.mark.parametrize("params", [
    {"q": ""}, {"q": "   "}, {"q": "x" * 101}, {"q": "a\x00b"}, {"q": "ok", "kind": "canal"},
])
def test_api_search_validates_input(client, monkeypatch, params):
    monkeypatch.setattr(web.downloader, "search", lambda *a: pytest.fail("no debe buscar"))
    assert client.get("/api/search", params=params).status_code == 422


def test_api_search_youtube_error_is_502_without_trace(client, monkeypatch):
    def boom(*a):
        raise DownloadError("YouTube no responde")

    monkeypatch.setattr(web.downloader, "search", boom)
    resp = client.get("/api/search", params={"q": "x"})
    assert resp.status_code == 502 and "no responde" in resp.json()["detail"]

    def crash(*a):
        raise RuntimeError("secreto /srv/x")

    monkeypatch.setattr(web.downloader, "search", crash)
    resp = client.get("/api/search", params={"q": "x"})
    assert resp.status_code == 502 and "secreto" not in resp.text


def test_api_search_rate_limited(monkeypatch):
    monkeypatch.setattr(web, "SEARCH_RATE_MAX", 2)
    monkeypatch.setattr(web.downloader, "search", lambda *a: [])
    client = TestClient(web.create_app())
    codes = [client.get("/api/search", params={"q": "x"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_api_search_limits_concurrent_lookups(monkeypatch):
    monkeypatch.setattr(web, "MAX_SEARCHES", 1)
    started, release = threading.Event(), threading.Event()

    def slow(*a):
        started.set()
        release.wait(3)
        return []

    monkeypatch.setattr(web.downloader, "search", slow)
    app = web.create_app()
    first = TestClient(app)
    th = threading.Thread(target=lambda: first.get("/api/search", params={"q": "x"}))
    th.start()
    assert started.wait(3)
    resp = TestClient(app).get("/api/search", params={"q": "y"})
    assert resp.status_code == 503 and "Retry-After" in resp.headers
    release.set()
    th.join(3)


def test_api_playlist_lists_videos(client, monkeypatch):
    monkeypatch.setattr(
        web.downloader, "list_playlist",
        lambda url, limit: [downloader.PlaylistEntry(V1, "Uno"), downloader.PlaylistEntry(V2, "Dos")],
    )
    resp = client.get("/api/playlist", params={"url": "https://www.youtube.com/playlist?list=PL123"})
    assert resp.json() == [{"id": V1, "title": "Uno"}, {"id": V2, "title": "Dos"}]


@pytest.mark.parametrize("url", ["", "https://example.com/playlist?list=PL1", "https://youtu.be/abc"])
def test_api_playlist_rejects_bad_urls(client, url):
    assert client.get("/api/playlist", params={"url": url}).status_code == 422


# ---- Descarga de una selección ----

def ok_download(url, mode, dest, on_progress=None):
    f = dest / ("video-" + url[-11:] + ".mp4")
    f.write_bytes(b"datos-" + url[-11:].encode())
    return f


def test_batch_download_selected_videos(client, monkeypatch):
    seen = []

    def spy(url, mode, dest, on_progress=None):
        seen.append(url)
        return ok_download(url, mode, dest)

    monkeypatch.setattr(web.downloader, "download", spy)
    body = {"videos": [{"id": V1, "title": "Uno"}, {"id": V2, "title": "Dos"}, {"id": V1, "title": "Uno otra vez"}]}
    assert client.post("/api/downloads", json=body).status_code == 202
    data = wait_for(client, {"done"})
    assert [i["title"] for i in data["items"]] == ["Uno", "Dos"]  # sin duplicados
    assert seen == ["https://www.youtube.com/watch?v=" + V1, "https://www.youtube.com/watch?v=" + V2]
    assert data["playlist"] is True and data["bundle"] is False
    assert "2 de 2" in data["message"]
    assert client.get("/api/history").json()[0]["title"] == "Selección de 2 video(s)"
    assert client.get("/api/file/1").status_code == 200


@pytest.mark.parametrize("videos", [[], [{"id": "corto"}], [{"id": "a" * 11 + "!"}], [{"id": V1, "title": "t" * 201}]])
def test_batch_rejects_invalid_selection(client, monkeypatch, videos):
    monkeypatch.setattr(web.downloader, "download", lambda *a, **k: pytest.fail("no debe descargar"))
    assert client.post("/api/downloads", json={"videos": videos}).status_code == 422


def test_batch_too_many_videos_rejected(client):
    videos = [{"id": "%011d" % i} for i in range(101)]
    assert client.post("/api/downloads", json={"videos": videos}).status_code == 422


def test_batch_item_error_and_retry(client, monkeypatch):
    calls = {"n": 0}

    def flaky(url, mode, dest, on_progress=None):
        calls["n"] += 1
        if url.endswith(V2) and calls["n"] <= 2:
            raise DownloadError("privado")
        return ok_download(url, mode, dest)

    monkeypatch.setattr(web.downloader, "download", flaky)
    client.post("/api/downloads", json={"videos": [{"id": V1}, {"id": V2}]})
    data = wait_for(client, {"done"})
    assert [i["state"] for i in data["items"]] == ["done", "error"]
    assert data["items"][1]["title"] == V2  # sin título se usa el id
    assert client.post("/api/downloads/1/retry").status_code == 202
    assert [i["state"] for i in wait_for(client, {"done"})["items"]] == ["done", "done"]


def test_bundle_flag_is_reported_for_lists_only(client, monkeypatch):
    monkeypatch.setattr(web.downloader, "download", ok_download)
    client.post("/api/downloads", json={"videos": [{"id": V1}], "bundle": True})
    assert wait_for(client, {"done"})["bundle"] is True
    client.post("/api/downloads", json={"url": "https://youtu.be/" + V3, "bundle": True})
    assert wait_for(client, {"done"})["bundle"] is False


# ---- ZIP ----

def test_zip_has_all_done_files_in_order_and_is_removed(client, monkeypatch):
    monkeypatch.setattr(web.downloader, "download", ok_download)
    client.post("/api/downloads", json={"videos": [{"id": V1}, {"id": V2}, {"id": V3}], "bundle": True})
    wait_for(client, {"done"})
    resp = client.get("/api/zip")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert "silent-download.zip" in resp.headers["content-disposition"]
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    assert zf.namelist() == [f"01 - video-{V1}.mp4", f"02 - video-{V2}.mp4", f"03 - video-{V3}.mp4"]
    assert zf.read(f"02 - video-{V2}.mp4") == b"datos-" + V2.encode()
    assert all(i.compress_type == zipfile.ZIP_STORED for i in zf.infolist())
    # el ZIP temporal se borra tras enviarlo, pero los archivos siguen disponibles
    assert client.get("/api/file/0").status_code == 200
    assert client.get("/api/zip").status_code == 200


def test_zip_skips_failed_items(client, monkeypatch):
    def flaky(url, mode, dest, on_progress=None):
        if url.endswith(V2):
            raise DownloadError("x")
        return ok_download(url, mode, dest)

    monkeypatch.setattr(web.downloader, "download", flaky)
    client.post("/api/downloads", json={"videos": [{"id": V1}, {"id": V2}, {"id": V3}]})
    wait_for(client, {"done"})
    names = zipfile.ZipFile(io.BytesIO(client.get("/api/zip").content)).namelist()
    assert names == [f"01 - video-{V1}.mp4", f"03 - video-{V3}.mp4"]


def test_zip_unavailable_when_nothing_or_still_running(client, monkeypatch):
    assert client.get("/api/zip").status_code == 404
    release = threading.Event()

    def slow(url, mode, dest, on_progress=None):
        release.wait(3)
        return ok_download(url, mode, dest)

    monkeypatch.setattr(web.downloader, "download", slow)
    client.post("/api/downloads", json={"videos": [{"id": V1}]})
    assert client.get("/api/zip").status_code == 404
    release.set()
    wait_for(client, {"done"})


def test_zip_is_per_session(monkeypatch):
    monkeypatch.setattr(web.downloader, "download", ok_download)
    app = web.create_app()
    a, b = TestClient(app), TestClient(app)
    a.post("/api/downloads", json={"videos": [{"id": V1}]})
    wait_for(a, {"done"})
    assert b.get("/api/zip").status_code == 404
