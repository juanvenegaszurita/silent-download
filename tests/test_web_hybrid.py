from fastapi.testclient import TestClient

from silent_download import web


def page():
    return TestClient(web.create_app()).get("/").text


def test_page_has_hybrid_fallback_to_compact_player():
    html = page()
    for marker in ('id="compact-frame"', "loadYtApi", "startCompact", "destroyCompact", "COMPACT_BUSY",
                   "https://www.youtube.com/iframe_api", "[429, 502, 503].includes(status)",
                   'host: "https://www.youtube-nocookie.com"', "onStateChange"):
        assert marker in html


def test_compact_player_is_never_smaller_than_youtube_minimum():
    # YouTube exige un reproductor visible de al menos 200x200 px: el compacto no se oculta
    html = page()
    assert "height: 200px" in html and "356px" in html
    assert "#compact-frame iframe" in html


def test_youtube_api_is_only_loaded_on_demand():
    html = page()
    assert html.count("https://www.youtube.com/iframe_api") == 1
    assert html.index("function loadYtApi") < html.index("https://www.youtube.com/iframe_api")
    assert "<script src=" not in html  # ningún script externo al abrir la página


def test_only_busy_statuses_enable_queue_wide_fallback():
    # 429/503 (servidor lleno) pasan toda la cola al navegador; 502 (falló un video) solo esa pista
    assert "compactMode = status !== 502;" in page()
