from fastapi.testclient import TestClient

from silent_download import web


def test_page_has_embedded_player():
    html = TestClient(web.create_app()).get("/").text
    for marker in ('id="player-card"', 'id="player-frame"', 'id="view-url"', "parseYoutube", "▶ Ver",
                   "https://www.youtube-nocookie.com/embed/", "videoseries", "frame.setAttribute(\"sandbox\""):
        assert marker in html


def test_player_never_embeds_untrusted_urls():
    # solo se construyen URLs con ids validados; nunca se usa la URL pegada tal cual como src
    html = TestClient(web.create_app()).get("/").text
    assert "frame.src = embedUrl(playing)" in html
    assert "VIDEO_ID.test" in html and "LIST_ID.test" in html


def test_page_has_audio_only_mode():
    html = TestClient(web.create_app()).get("/").text
    for marker in ('id="audio"', 'id="mode-audio"', 'id="audio-prev"', 'id="audio-next"', 'id="listen-url"',
                   "/api/audio/", "playAudioQueue", "listenPlaylist", "🎧 Solo audio"):
        assert marker in html
    # en modo audio no hay iframe: el video no se oculta, simplemente no se carga
    assert "document.getElementById(\"player-frame\").replaceChildren();  // sin imagen" in html
