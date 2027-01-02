from fastapi.testclient import TestClient

from silent_download import web


def test_page_has_music_player_with_youtube_fallback():
    html = TestClient(web.create_app()).get("/").text
    for marker in ('id="player-card"', 'id="player-frame"', 'id="yt-box"', 'id="local-video"', 'id="local-audio"',
                   'id="view-url"', "parseYoutube", "▶ Reproducir", "https://www.youtube-nocookie.com/embed/",
                   'frame.setAttribute("sandbox"', "https://www.youtube.com/iframe_api"):
        assert marker in html


def test_player_never_embeds_untrusted_urls():
    # solo se reproducen ids validados; nunca se usa la URL pegada tal cual como src
    html = TestClient(web.create_app()).get("/").text
    assert "frame.src = embedUrl(t.id)" in html
    assert "TRACK_ID.test(t.id)" in html and "VIDEO_ID.test" in html and "LIST_ID.test" in html


def test_server_side_audio_streaming_is_still_gone():
    client = TestClient(web.create_app())
    html = client.get("/").text
    for leftover in ("/api/audio", "Solo audio", "mode-audio", "listen-url", "startCompact", "resolve_audio"):
        assert leftover not in html, leftover
    assert client.get("/api/audio/dQw4w9WgXcQ").status_code == 404  # el servidor no reenvía audio
    assert "<script src=" not in html  # ningún script externo al abrir: la API de YouTube se pide al reproducir


def test_youtube_api_is_loaded_only_when_a_youtube_track_plays():
    html = TestClient(web.create_app()).get("/").text
    assert html.count("https://www.youtube.com/iframe_api") == 1
    assert html.index("function loadYtApi") < html.index("https://www.youtube.com/iframe_api")
    start = html.index("async function startYouTube")
    assert "loadYtApi()" in html[start:start + 400]  # solo se carga desde el motor de YouTube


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
    assert "sizeInput.disabled = avail <= lim.absW" in html


def test_local_files_can_shrink_to_40_by_50_but_youtube_keeps_its_minimum():
    html = TestClient(web.create_app()).get("/").text
    assert "PLAYER_LOCAL_MIN_W = 40" in html and "PLAYER_LOCAL_MIN_H = 50" in html
    # CSS: el video local y la carátula bajan a 40×50; el iframe de YouTube sigue en 200×200
    assert "#local-video {" in html and "min-width: 40px; min-height: 50px" in html
    assert "min-width: 200px; min-height: 200px" in html  # iframe de YouTube
    # los límites dependen de qué motor suena; sin motor se usan los de YouTube, los más estrictos
    assert 'P.engine === "local" ? PLAYER_LIMITS.local : PLAYER_LIMITS.youtube' in html
    assert 'id="player-size-note"' in html and "YouTube exige mostrar su reproductor" in html
