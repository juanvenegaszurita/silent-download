"""La página dice dónde se guardan (y dónde quedaron) los archivos descargados."""

import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from silent_download import web

CASES = r"""
const assert = require("assert");
assert.ok(whereLabel("app", null, false).startsWith("la biblioteca de la app (dentro de este navegador"));
assert.ok(!whereLabel("app", null, false).includes("copia"));
assert.ok(whereLabel("app", null, true).endsWith("y una copia en la carpeta de descargas del navegador"));
assert.strictEqual(whereLabel("folder", "Música", false), "la carpeta «Música» de tu equipo");
assert.ok(whereLabel("folder", "", false).includes("todavía no has elegido"));
assert.ok(whereLabel("folder", null, false).includes("todavía no has elegido"));
const b = whereLabel("browser", null, false);
assert.ok(b.includes("Descargas") && b.includes("Android"));       // la página no puede saber la ruta exacta: lo explica
assert.strictEqual(whereLabel("otra cosa", null, false), b);        // lo desconocido cae en la descarga normal
assert.strictEqual(savedSummary(1, "folder", "Música", false), "1 archivo guardado en la carpeta «Música» de tu equipo.");
assert.ok(savedSummary(3, "app", null, false).startsWith("3 archivos guardados en la biblioteca de la app"));
console.log("OK");
"""


def html():
    return TestClient(web.create_app()).get("/").text


@pytest.mark.skipif(shutil.which("node") is None, reason="Node no está instalado")
def test_location_texts_with_node():
    block = html().split("// <save-where>", 1)[1].split("// </save-where>", 1)[0]
    for forbidden in ("document.", "window.", "localStorage"):
        assert forbidden not in block
    result = subprocess.run(["node", "-e", block + CASES], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "OK" in result.stdout, result.stdout + result.stderr


def test_page_shows_where_files_go_and_where_they_were_saved():
    page = html()
    for marker in ('id="save-where"', 'id="saved-where"', '"Ahora se guarda en: "', "noteSaved(await saveNow(href, fileName))",
                   'return "folder";', 'return "browser";', 'return "app";', "showSaveWhere();"):
        assert marker in page, marker
    # cuando falla el guardado no se dice que se guardó
    assert "return null;" in page.split("async function saveNow")[1].split("async function retryItem")[0]


def test_cancel_button_changes_with_the_state_and_asks_before_cancelling_a_running_download():
    page = html()
    for marker in ('setCancel(true, "run", s.cancelling)', 'setCancel(!items.length, "queue", s.cancelling)', "Cancelar descarga",
                   "Cancelando…", "Saliendo de la cola…", '¿Cancelar la descarga en curso?'):
        assert marker in page, marker
    assert 'cancelMode === "run" && !window.confirm(' in page  # salir de la cola no pide confirmación; cancelar algo en curso, sí
