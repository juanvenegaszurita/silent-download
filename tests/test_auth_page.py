"""La página con login: claves de almacenamiento por usuario, sincronización de listas y cuenta."""

import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from silent_download import accounts, web

START, END = "// <lists-sync>", "// </lists-sync>"
LISTS_START, LISTS_END = "// <lists-data>", "// </lists-data>"


def html():
    return TestClient(web.create_app()).get("/").text


@pytest.fixture
def auth_app(monkeypatch, tmp_path):
    monkeypatch.setenv(web.ENV_AUTH, "on")
    monkeypatch.setenv(web.ENV_MASTER_EMAIL, "m@example.com")
    monkeypatch.setenv(web.ENV_MASTER_PASSWORD, "clave-del-master")
    monkeypatch.setenv(web.ENV_DB, str(tmp_path / "a.db"))
    monkeypatch.setattr(accounts, "SCRYPT", (2**10, 8, 1))
    return web.create_app()


def test_open_mode_page_knows_it_has_no_login():
    page = html()
    assert 'const ME = {"id": "local", "email": "", "role": "master", "auth": false};' in page
    assert "@@" not in page


def test_page_scopes_everything_personal_to_the_user():
    page = html()
    for marker in ('const UP = ME.auth ? "u" + ME.id + "." : "";', 'const APP_DIR = "biblioteca" + (ME.auth ? "-u" + ME.id : "");',
                   'const FOLDER_KEY = "folder" + (ME.auth ? ":u" + ME.id : "");', "getDirectoryHandle(APP_DIR",
                   'ustore.getItem("sd." + key)', 'ustore.setItem("sd.resume"', "ev.key === UP + LISTS_KEY",
                   "dbGet(FOLDER_KEY)", "dbSet(FOLDER_KEY, folder)"):
        assert marker in page, marker
    # nada personal queda en claves globales (solo el tema, que es del dispositivo)
    # (salvo el aviso de una sola vez de «datos de antes del login», que por definición es global)
    assert page.replace('"sd.legacyHandled"', "").count('localStorage.getItem("sd.') == 0
    assert page.replace('"sd.legacyHandled"', "").count('localStorage.setItem("sd.') == 0
    assert page.count('getDirectoryHandle("biblioteca"') == 1  # solo para copiar la de antes del login


def test_expired_session_sends_the_user_back_to_the_login():
    page = html()
    assert "if (resp.status === 401 && ME.auth" in page and "location.reload()" in page


def test_account_and_sharing_ui_is_in_the_page():
    page = html()
    for marker in ('id="account-btn"', 'id="account-dialog"', 'id="logout-btn"', 'id="admin-section"', 'id="share-dialog"',
                   'id="list-share"', 'id="list-copy"', "Compartidas conmigo", "/api/auth/logout", "/api/admin/users",
                   "caches.delete(k)", "importLegacy()"):
        assert marker in page, marker


def test_sync_loop_yields_before_finishing_so_it_can_never_stay_locked():
    """Sin `await` previo, una sincronización sin cambios acababa antes de asignar `syncRun` y lo dejaba bloqueado."""
    body = html().split("function syncLists() {")[1].split("// Baja mis listas")[0]
    assert "syncRun = (async () => {\n    await null;" in body and "finally { syncRun = null; }" in body


def test_user_text_is_never_inserted_as_html_in_the_account_and_share_ui():
    ui = html().split("// ---- Cuenta: sesión, sincronización de listas")[1]
    assert "innerHTML" not in ui and "insertAdjacentHTML" not in ui and "document.write" not in ui


def test_login_page_carries_no_user_data_and_the_app_page_varies_by_cookie(auth_app):
    anon = TestClient(auth_app)
    assert "m@example.com" not in anon.get("/").text
    client = TestClient(auth_app)
    client.post("/api/auth/login", json={"email": "m@example.com", "password": "clave-del-master"})
    assert client.get("/").headers["vary"] == "Cookie"


def test_email_cannot_break_out_of_the_embedded_script(auth_app):
    master = TestClient(auth_app)
    master.post("/api/auth/login", json={"email": "m@example.com", "password": "clave-del-master"})
    evil = "</script><script>alert(1)</script>@example.com"
    assert master.post("/api/admin/users", json={"email": evil, "password": "password-1234"}).status_code == 201
    victim = TestClient(auth_app)
    assert victim.post("/api/auth/login", json={"email": evil, "password": "password-1234"}).status_code == 200
    page = victim.get("/").text
    assert "<script>alert(1)" not in page and "\\u003c/script>\\u003cscript>alert(1)" in page


SYNC_CASES = r"""
const assert = require("assert");
const mk = (id, name, ids) => ({ id, name, tracks: ids.map((i) => ({ id: i.padEnd(11, "x"), title: "T" + i, meta: "" })) });
const a = mk("l1", "Rock", ["a", "b"]), b = mk("l2", "Pop", ["c"]);
// nada cambió
let snap = listsSnapshot([a, b]);
assert.deepStrictEqual(diffLists([a, b], snap), { puts: [], deletes: [] });
// lista nueva, editada y borrada
const c = mk("l3", "Nueva", []);
a.tracks.push({ id: "zzzzzzzzzzz", title: "Z", meta: "" });
let d = diffLists([a, c], snap);
assert.deepStrictEqual(d.puts.map((l) => l.id), ["l1", "l3"]);
assert.deepStrictEqual(d.deletes, ["l2"]);
// renombrar cuenta como cambio
const snap2 = listsSnapshot([a]);
a.name = "Rock duro";
assert.deepStrictEqual(diffLists([a], snap2).puts.map((l) => l.id), ["l1"]);
// con el servidor al día no hay nada que enviar
const fromServer = loadLists({ getItem: () => JSON.stringify([{ id: "l1", name: "Rock", tracks: [{ id: "aaaaaaaaaaa", title: "T", meta: "" }] }]) });
assert.deepStrictEqual(diffLists(fromServer, listsSnapshot(fromServer)), { puts: [], deletes: [] });
// listas compartidas: ids propios, datos limpios, sin chocar con las mías
const view = sharedView([
  { id: "l1", name: "  De   Ana ", owner: "ana@example.com", tracks: [{ id: "aaaaaaaaaaa", title: "A" }, { id: "mal" }, { id: "aaaaaaaaaaa", title: "repe" }] },
  { id: "l2", name: "", owner: "ana@example.com", tracks: [] },
  { id: 5, name: "x", owner: "ana@example.com" },
  { id: "l9", name: "sin dueño" },
]);
assert.strictEqual(view.length, 1);
assert.deepStrictEqual(view[0], { id: "shared:ana@example.com:l1", name: "De Ana", tracks: [{ id: "aaaaaaaaaaa", title: "A", meta: "" }], owner: "ana@example.com", shared: true });
assert.deepStrictEqual(sharedView(null), []);
console.log("OK");
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node no está instalado")
def test_lists_sync_logic_with_node():
    page = html()
    lists_data = page.split(LISTS_START, 1)[1].split(LISTS_END, 1)[0]
    sync = page.split(START, 1)[1].split(END, 1)[0]
    for forbidden in ("document.", "window.", "localStorage", "fetch("):
        assert forbidden not in sync
    result = subprocess.run(["node", "-e", lists_data + sync + SYNC_CASES], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "OK" in result.stdout, result.stdout + result.stderr


WIPE_CASES = r"""
const assert = require("assert");
const keys = ["theme", "sd.volume", "sd.lists.v1", "dest", "sd.legacyHandled", "u1.sd.library.v1", "u1.lists.synced", "u10.sd.resume", "u2.dest", "otra"];
// sin login: solo lo de la app (nunca el tema ni claves ajenas)
assert.deepStrictEqual(wipeKeys(keys, "", false), ["sd.volume", "sd.lists.v1", "dest", "sd.legacyHandled"]);
// con login: solo las del usuario, sin confundir u1. con u10.
assert.deepStrictEqual(wipeKeys(keys, "u1.", true), ["u1.sd.library.v1", "u1.lists.synced"]);
assert.deepStrictEqual(wipeKeys(keys, "u10.", true), ["u10.sd.resume"]);
assert.deepStrictEqual(wipeKeys(keys, "u3.", true), []);
assert.deepStrictEqual(wipeKeys(keys, "", true), []);   // sin prefijo nunca se borra «todo» por error
console.log("OK");
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node no está instalado")
def test_wipe_only_touches_the_users_own_keys():
    block = html().split("// <wipe-data>", 1)[1].split("// </wipe-data>", 1)[0]
    for forbidden in ("document.", "window.", "localStorage"):
        assert forbidden not in block
    result = subprocess.run(["node", "-e", block + WIPE_CASES], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "OK" in result.stdout, result.stdout + result.stderr


def test_wipe_dialog_is_wired_and_explains_what_it_keeps():
    page = html()
    for marker in ('id="wipe-open"', 'id="wipe-dialog"', 'id="account-wipe"', "removeEntry(APP_DIR, { recursive: true })",
                   "wipeKeys(Object.keys(localStorage), UP, ME.auth)", "sessionStorage.clear()", "dbSet(FOLDER_KEY, undefined)",
                   "No se puede deshacer", "no se tocan", "closePlayer();  // suelta"):
        assert marker in page, marker
    # borrar TODO el almacenamiento (es de todos los usuarios del navegador) solo existe en el modo forzado, con confirmación
    assert page.count("localStorage.clear()") == 1
    assert page.index("localStorage.clear()") > page.index("async function wipeEverythingHere()")
    assert "if (opts.force) { return failed.concat(await wipeEverythingHere()); }" in page
    assert "Borrado total: se vaciará TODO lo que este sitio guarda" in page
    # lo irreversible del servidor exige marcarlo a propósito y confirmar
    assert 'id="wipe-server"' in page and '<input type="checkbox" id="wipe-server">' in page and "Borrar para siempre" not in page.split("wipe-server")[0]
    assert "window.confirm(\"¿Borrar para siempre todas tus listas de la cuenta?" in page
