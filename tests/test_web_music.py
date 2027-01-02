"""Reproductor de música: biblioteca, lista automática «Descargas», cola continua y archivos locales."""

from fastapi.testclient import TestClient

from silent_download import web


def page():
    return TestClient(web.create_app()).get("/").text


def test_bottom_player_bar_and_queue_exist_outside_the_tab_panels():
    html = page()
    for ident in ("pbar", "pb-prev", "pb-play", "pb-next", "pb-shuffle", "pb-repeat", "pb-seek", "pb-vol", "pb-queue",
                  "queue-panel", "queue-list", "local-audio", "local-video", "local-art", "yt-box"):
        assert f'id="{ident}"' in html, ident
    main = html.split("<main>", 1)[1].split("</main>", 1)[0]
    for ident in ("pbar", "queue-panel", "local-audio", "player-card"):
        assert f'id="{ident}"' not in main  # no dependen de la pestaña: la música sigue al navegar


def test_library_tab_has_automatic_downloads_list():
    html = page()
    assert "Biblioteca" in html.split('id="tab-btn-listas"', 1)[1].split("</button>", 1)[0]
    for marker in ('const DOWNLOADS_ID = "__descargas__"', "downloadsList(library, lists)", "function openList()",
                   'id="lib-scan"', 'id="lib-link"', 'id="list-play-shuffle"', "Descargas"):
        assert marker in html
    # «Descargas» es virtual: no se puede renombrar ni eliminar
    assert 'document.getElementById("list-rename").hidden = virtual' in html
    assert 'document.getElementById("list-delete").hidden = virtual' in html


def test_every_finished_download_is_recorded_in_the_library():
    html = page()
    assert "function recordDownload" in html
    assert "save(a.href, it.file)" in html  # cada video de una lista, con el nombre que informa el servidor
    assert 'save("/api/file", s.file)' in html
    assert "recordDownload(name)" in html  # guardado en carpeta
    assert "if (fileName) { recordDownload(fileName); }" in html  # descarga normal del navegador


def test_local_file_is_preferred_and_youtube_is_the_fallback():
    html = page()
    start = html.index("async function playCurrent")
    body = html[start:html.index("function playTracks")]
    assert body.index("locateLocal(") < body.index("startYouTube(")  # primero el archivo local
    assert "if (loc) { startLocal(t, loc); } else { startYouTube(t, token); }" in html
    assert "pickFiles(entry, \"audio\")" in html  # en un reproductor de música se prefiere el audio
    assert "function localFailed" in html and "se reproduce desde YouTube" in html  # archivo ilegible -> YouTube


def test_queue_advances_automatically_across_local_and_youtube_tracks():
    html = page()
    assert 'el.addEventListener("ended"' in html and "advance(true)" in html  # fin de un archivo local
    assert "e.data === S.ENDED" in html  # fin de un video de YouTube (API oficial)
    assert "function ytError" in html and "Se pasa a la siguiente" in html  # bloqueado: salta solo
    assert "makeQueue(" in html and "queueSetShuffle(" in html and "nextRepeat(" in html


def test_media_keys_and_background_controls_are_registered():
    html = page()
    for action in ("play", "pause", "previoustrack", "nexttrack", "seekto"):
        assert f'set("{action}"' in html
    assert "new MediaMetadata" in html


def test_downloaded_songs_never_need_the_server_to_play():
    html = page()
    # se leen del disco del usuario con el File System Access API y se reproducen por URL de objeto
    assert "URL.createObjectURL(loc.file)" in html and "folder.getFileHandle(name)" in html
    assert "/api/file" not in html.split("function startLocal", 1)[1].split("function localFailed", 1)[0]
