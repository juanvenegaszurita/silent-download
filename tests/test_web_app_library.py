"""Biblioteca de la app (almacenamiento privado del navegador) y avisos cuando un archivo no se puede abrir."""

from fastapi.testclient import TestClient

from silent_download import web


def page():
    return TestClient(web.create_app()).get("/").text


def test_three_destinations_with_app_library_first():
    html = page()
    app = html.index('id="dest-app"')
    folder = html.index('id="dest-folder"')
    device = html.index('id="dest-device"')
    assert app < folder < device  # lo recomendado (lo que la página siempre puede leer) va primero
    for marker in ('id="app-copy"', 'id="app-usage"', 'id="dest-hint"', "Biblioteca de la app"):
        assert marker in html


def test_app_library_is_the_default_when_the_browser_supports_it():
    html = page()
    start = html.index("async function initFolder")
    body = html[start:html.index("document.querySelectorAll(\"input[name=dest]\")", start)]
    assert 'const wanted = saved || "app"' in body
    assert "appSupported" in body
    # una elección anterior del usuario se respeta
    assert 'localStorage.getItem("dest")' in body


def test_files_saved_in_the_app_library_are_read_without_permissions():
    html = page()
    start = html.index("async function readLocalFile")
    body = html[start:html.index("async function locateLocal")]
    assert body.index("getAppDir()") < body.index("linkedFiles.get(name)") < body.index("folder.queryPermission")
    assert 'navigator.storage.getDirectory()' in html and 'getDirectoryHandle("biblioteca"' in html
    assert "window.isSecureContext" in html  # OPFS exige HTTPS o localhost


def test_app_library_folder_handle_is_never_cached():
    # un puntero guardado a una carpeta que luego desaparece seguiría escribiendo en el vacío
    html = page()
    start = html.index("async function getAppDir")
    assert "appDir" not in html[start:start + 400] and "appDir =" not in html
    assert 'getDirectoryHandle("biblioteca", { create: true })' in html[start:start + 400]


def test_downloads_in_app_mode_are_saved_in_the_browser_not_sent_elsewhere():
    html = page()
    start = html.index("async function saveToApp")
    body = html[start:html.index("async function save(href, fileName)")]
    assert "saveToDir(dir, href)" in body and "recordDownload(name)" in body
    assert "requestPersistentStorage()" in body
    assert "exportFile(" in body and 'getElementById("app-copy")' in body  # copia opcional, sin pedirla otra vez al servidor
    assert "browserSave(href)" in body  # si falla el almacenamiento, no se pierde la descarga


def test_unreadable_downloaded_song_explains_why_it_plays_from_youtube():
    html = page()
    assert "function showPlayerHint" in html and 'id="player-hint"' in html
    assert "no puede abrir su archivo" in html and "Suena desde YouTube" in html
    assert "Guardarla en la biblioteca de la app" in html  # ofrece arreglarlo con un clic
    start = html.index("async function playCurrent")
    body = html[start:html.index("function playTracks")]
    assert "showPlayerHint(" in body and "setDownloadButton(t, !!loc || !entry)" in body
    # descargada pero ilegible: el botón permite volver a descargarla (no queda «✓ Descargada»)
    assert "const done = !!libraryEntry(library, t.id) && readable" in html


def test_normal_downloads_warn_that_they_cannot_be_played_from_the_file():
    html = page()
    assert "la página no puede abrirlo: esas canciones" in html and "se reproducirán desde YouTube" in html
    assert "hay que abrir la página con HTTPS" in html


def test_first_play_in_the_session_scans_the_linked_folder():
    html = page()
    start = html.index("async function playCurrent")
    body = html[start:html.index("function playTracks")]
    assert "!loc && gesture && folder && !P.scanned" in body and "scanLibrary(true, true)" in body


def test_library_cleanup_deletes_only_files_owned_by_the_app():
    html = page()
    start = html.index("async function removeFromLibrary")
    body = html[start:html.index("function playShuffled")]
    assert "dir.removeEntry(name)" in body and "appDir" not in body.replace("getAppDir", "")
    assert "los archivos de una carpeta del usuario nunca se tocan" in html
    assert "async function exportTrack" in html and 'listButton("⤓"' in html
