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


def test_audio_playback_is_gone_only_video_remains():
    client = TestClient(web.create_app())
    html = client.get("/").text
    for leftover in ("<audio", 'id="audio', "mode-audio", "mode-video", "listen-url", "/api/audio", "playAudio",
                     "listenPlaylist", "startCompact", "loadYtApi", "iframe_api", "🎧", "Solo audio"):
        assert leftover not in html, leftover
    assert client.get("/api/audio/dQw4w9WgXcQ").status_code == 404  # la ruta ya no existe
    assert "<script src=" not in html  # no se carga ningún script externo


def test_download_format_audio_mp3_is_still_available():
    # lo que se quitó es la reproducción; bajar en MP3 sigue igual
    html = TestClient(web.create_app()).get("/").text
    assert '<option value="audio">Audio (MP3)</option>' in html


def test_player_has_size_control_between_youtube_limits():
    html = TestClient(web.create_app()).get("/").text
    for marker in ('id="player-size"', 'type="range"', 'min="0" max="100"', 'id="player-size-label"',
                   "applyPlayerSize", "playerWidth", "playerHeight", "sd.playerSize", "Pequeño", "Grande"):
        assert marker in html
    # YouTube exige al menos 200×200 px visibles: el control nunca baja de ahí
    assert "min-width: 200px; min-height: 200px" in html
    assert "PLAYER_MIN_W = 356" in html and "PLAYER_MIN_H = 200" in html
    # el control solo se desactiva si no hay ningún recorrido (no en móviles, donde sí hay)
    assert "sizeInput.disabled = avail <= PLAYER_ABS_MIN" in html
