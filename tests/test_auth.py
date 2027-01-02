"""Login, usuario master (variables de entorno), aislamiento entre usuarios y listas compartidas por email."""

import pytest
from fastapi.testclient import TestClient

from silent_download import accounts, web

MASTER = "master@example.com"
MASTER_PW = "clave-del-master"


@pytest.fixture
def auth_env(monkeypatch, tmp_path):
    monkeypatch.setenv(web.ENV_AUTH, "on")
    monkeypatch.setenv(web.ENV_MASTER_EMAIL, MASTER)
    monkeypatch.setenv(web.ENV_MASTER_PASSWORD, MASTER_PW)
    monkeypatch.setenv(web.ENV_DB, str(tmp_path / "cuentas.db"))
    # scrypt es lento a propósito: en las pruebas se abarata
    monkeypatch.setattr(accounts, "SCRYPT", (2**10, 8, 1))


@pytest.fixture
def app(auth_env):
    return web.create_app()


def login(app, email=MASTER, password=MASTER_PW):
    client = TestClient(app)
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    return client, resp


def add_user(master_client, email, password="password-1234"):
    resp = master_client.post("/api/admin/users", json={"email": email, "password": password})
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.fixture
def master(app):
    client, resp = login(app)
    assert resp.status_code == 200
    return client


def user_client(app, master, email, password="password-1234"):
    add_user(master, email, password)
    client, resp = login(app, email, password)
    assert resp.status_code == 200, resp.text
    return client


# ---------------- arranque ----------------

def test_server_refuses_to_start_without_master_unless_login_is_off(monkeypatch, tmp_path):
    monkeypatch.setenv(web.ENV_AUTH, "on")
    monkeypatch.setenv(web.ENV_DB, str(tmp_path / "x.db"))
    monkeypatch.delenv(web.ENV_MASTER_EMAIL, raising=False)
    monkeypatch.delenv(web.ENV_MASTER_PASSWORD, raising=False)
    with pytest.raises(RuntimeError, match="SILENT_DOWNLOAD_MASTER_EMAIL"):
        web.create_app()
    monkeypatch.setenv(web.ENV_AUTH, "off")
    web.create_app()  # el modo sin login es una decisión explícita


def test_login_is_on_by_default_when_the_switch_is_not_set(monkeypatch, tmp_path):
    monkeypatch.delenv(web.ENV_AUTH, raising=False)
    monkeypatch.delenv(web.ENV_MASTER_EMAIL, raising=False)
    monkeypatch.delenv(web.ENV_MASTER_PASSWORD, raising=False)
    monkeypatch.setenv(web.ENV_DB, str(tmp_path / "x.db"))
    with pytest.raises(RuntimeError):
        web.create_app()


def test_weak_or_invalid_master_is_rejected(monkeypatch, auth_env):
    monkeypatch.setenv(web.ENV_MASTER_PASSWORD, "corta")
    with pytest.raises(RuntimeError, match="al menos"):
        web.create_app()
    monkeypatch.setenv(web.ENV_MASTER_PASSWORD, MASTER_PW)
    monkeypatch.setenv(web.ENV_MASTER_EMAIL, "no-es-un-email")
    with pytest.raises(RuntimeError, match="email"):
        web.create_app()


def test_master_password_from_the_environment_is_applied_on_every_start(monkeypatch, auth_env):
    web.create_app()
    monkeypatch.setenv(web.ENV_MASTER_PASSWORD, "otra-clave-nueva")
    app = web.create_app()
    assert login(app, MASTER, MASTER_PW)[1].status_code == 401
    assert login(app, MASTER, "otra-clave-nueva")[1].status_code == 200


def test_changing_the_master_email_demotes_the_old_master(monkeypatch, auth_env):
    app = web.create_app()
    monkeypatch.setenv(web.ENV_MASTER_EMAIL, "nuevo@example.com")
    app = web.create_app()
    old, resp = login(app, MASTER, MASTER_PW)
    assert resp.status_code == 200 and resp.json()["role"] == "user"  # conserva su cuenta y datos, pero ya no administra
    assert old.get("/api/admin/users").status_code == 403
    assert login(app, "nuevo@example.com", MASTER_PW)[1].json()["role"] == "master"


# ---------------- login ----------------

def test_page_shows_the_login_form_until_you_sign_in(app):
    anon = TestClient(app)
    resp = anon.get("/")
    assert resp.status_code == 200 and 'id="login-form"' in resp.text and 'id="url"' not in resp.text
    assert resp.headers["x-sd-page"] == "login" and resp.headers["cache-control"] == "no-store"
    client, _ = login(app)
    page = client.get("/").text
    assert 'id="url"' in page and 'id="login-form"' not in page
    assert '"email": "master@example.com"' in page and '"role": "master"' in page


def test_api_requires_login_except_the_public_bits(app):
    anon = TestClient(app)
    for method, path in (("get", "/api/status"), ("get", "/api/history"), ("get", "/api/search?q=hola"),
                         ("get", "/api/lists"), ("get", "/api/auth/me"), ("get", "/api/admin/users"),
                         ("post", "/api/downloads"), ("get", "/api/file"), ("get", "/api/zip")):
        resp = getattr(anon, method)(path)
        assert resp.status_code == 401, path
    for path in ("/health", "/api/version", "/theme.css", "/manifest.webmanifest", "/sw.js", "/icons/icon-192.png", "/favicon.ico"):
        assert anon.get(path).status_code == 200, path


def test_login_sets_a_strict_httponly_cookie_and_never_returns_secrets(app):
    client, resp = login(app)
    assert resp.status_code == 200 and resp.json() == {"id": 1, "email": MASTER, "role": "master", "auth": True}
    cookie = resp.headers["set-cookie"].lower()
    assert "sd_auth=" in cookie and "httponly" in cookie and "samesite=strict" in cookie and "secure" not in cookie
    assert "password" not in resp.text
    assert client.get("/api/auth/me").json()["email"] == MASTER


def test_cookie_is_secure_behind_an_https_proxy(app):
    resp = TestClient(app).post("/api/auth/login", json={"email": MASTER, "password": MASTER_PW},
                                headers={"x-forwarded-proto": "https"})
    assert "secure" in resp.headers["set-cookie"].lower()


def test_wrong_credentials_get_the_same_message_for_unknown_and_known_emails(app, master):
    add_user(master, "ana@example.com")
    a = login(app, "ana@example.com", "mala-clave-123")[1]
    b = login(app, "nadie@example.com", "mala-clave-123")[1]
    assert a.status_code == b.status_code == 401 and a.json() == b.json()
    assert login(app, "no-email", "x")[1].status_code == 401


def test_email_is_case_insensitive(app, master):
    add_user(master, "Ana@Example.com")
    assert login(app, "ANA@example.COM", "password-1234")[1].status_code == 200


def test_login_attempts_are_throttled_per_email(app, monkeypatch):
    for _ in range(web.LOGIN_EMAIL_MAX):
        assert login(app, MASTER, "incorrecta-123")[1].status_code == 401
    resp = login(app, MASTER, MASTER_PW)[1]  # ni siquiera la buena pasa mientras dure el bloqueo
    assert resp.status_code == 429 and "Retry-After" in resp.headers


def test_logout_invalidates_the_session(app, master):
    token = master.cookies.get("sd_auth")
    assert master.post("/api/auth/logout").status_code == 200
    stale = TestClient(app, cookies={"sd_auth": token})
    assert stale.get("/api/status").status_code == 401


def test_forged_or_expired_tokens_do_not_work(app):
    assert TestClient(app, cookies={"sd_auth": "inventado"}).get("/api/status").status_code == 401
    store = app.state.accounts
    store._clock = lambda: 0.0
    token = store.new_token(1)
    store._clock = lambda: accounts.TOKEN_TTL + 5
    assert store.user_for_token(token) is None


def test_tokens_are_stored_hashed(app, master):
    raw = master.cookies.get("sd_auth")
    rows = app.state.accounts._db.execute("SELECT hash FROM tokens").fetchall()
    assert raw not in [r["hash"] for r in rows] and all(len(r["hash"]) == 64 for r in rows)


def test_passwords_are_stored_as_salted_scrypt(app, master):
    add_user(master, "a@example.com", "misma-clave-123")
    add_user(master, "b@example.com", "misma-clave-123")
    rows = app.state.accounts._db.execute("SELECT password_hash FROM users").fetchall()
    hashes = [r["password_hash"] for r in rows]
    assert all(h.startswith("scrypt$") and "misma-clave" not in h for h in hashes)
    assert len(set(hashes)) == len(hashes)  # la sal distinta da hashes distintos


# ---------------- contraseña propia ----------------

def test_user_can_change_own_password_and_other_sessions_close(app, master):
    client = user_client(app, master, "ana@example.com")
    other, _ = login(app, "ana@example.com", "password-1234")
    assert client.post("/api/auth/password", json={"current": "equivocada1", "new": "nueva-clave-1"}).status_code == 403
    assert client.post("/api/auth/password", json={"current": "password-1234", "new": "corta"}).status_code == 422
    assert client.post("/api/auth/password", json={"current": "password-1234", "new": "nueva-clave-1"}).status_code == 200
    assert client.get("/api/status").status_code == 200  # la sesión desde la que se cambió sigue
    assert other.get("/api/status").status_code == 401  # las demás se cierran
    assert login(app, "ana@example.com", "password-1234")[1].status_code == 401
    assert login(app, "ana@example.com", "nueva-clave-1")[1].status_code == 200


def test_master_password_cannot_be_changed_from_the_app(master):
    resp = master.post("/api/auth/password", json={"current": MASTER_PW, "new": "otra-clave-123"})
    assert resp.status_code == 403 and "variable de entorno" in resp.json()["detail"]


# ---------------- administración ----------------

def test_only_master_manages_users(app, master):
    ana = user_client(app, master, "ana@example.com")
    assert ana.get("/api/admin/users").status_code == 403
    assert ana.post("/api/admin/users", json={"email": "x@example.com", "password": "password-1234"}).status_code == 403
    assert ana.delete("/api/admin/users/1").status_code == 403
    users = master.get("/api/admin/users").json()["users"]
    assert [u["email"] for u in users] == [MASTER, "ana@example.com"]
    assert all("password" not in u and "hash" not in str(u) for u in users)


def test_create_user_validations(master):
    add_user(master, "ana@example.com")
    assert master.post("/api/admin/users", json={"email": "ana@example.com", "password": "password-1234"}).status_code == 409
    assert master.post("/api/admin/users", json={"email": "malo", "password": "password-1234"}).status_code == 422
    assert master.post("/api/admin/users", json={"email": "b@example.com", "password": "corta"}).status_code == 422


def test_master_can_reset_and_delete_users_but_not_itself(app, master):
    ana = user_client(app, master, "ana@example.com")
    uid = next(u["id"] for u in master.get("/api/admin/users").json()["users"] if u["email"] == "ana@example.com")
    assert master.post(f"/api/admin/users/{uid}/password", json={"password": "restablecida-1"}).status_code == 200
    assert ana.get("/api/status").status_code == 401  # se cerraron sus sesiones
    assert login(app, "ana@example.com", "restablecida-1")[1].status_code == 200
    assert master.delete("/api/admin/users/1").status_code == 403
    assert master.delete(f"/api/admin/users/{uid}").status_code == 200
    assert login(app, "ana@example.com", "restablecida-1")[1].status_code == 401
    assert master.delete("/api/admin/users/999").status_code == 404


# ---------------- aislamiento ----------------

def test_each_user_has_their_own_download_state_and_history(app, master, monkeypatch):
    import time

    def fake(url, mode, dest, on_progress=None):
        f = dest / "Tema [abc12345678].mp3"
        f.write_bytes(b"x")
        return f

    monkeypatch.setattr(web.downloader, "download", fake)
    ana = user_client(app, master, "ana@example.com")
    bob = user_client(app, master, "bob@example.com")
    assert ana.post("/api/downloads", json={"url": "https://youtu.be/abc12345678"}).status_code == 202
    end = time.time() + 3
    while ana.get("/api/status").json()["state"] != "done" and time.time() < end:
        time.sleep(0.01)
    assert ana.get("/api/status").json()["file"] == "Tema [abc12345678].mp3"
    assert bob.get("/api/status").json()["state"] == "idle"
    assert bob.get("/api/history").json() == [] or bob.get("/api/history").json() == {"history": []} or not bob.get("/api/history").json().get("history", [])
    assert bob.get("/api/file").status_code == 404  # no puede recoger el archivo de Ana
    assert ana.get("/api/file").status_code == 200


def test_same_user_shares_state_across_devices(app, master):
    one = user_client(app, master, "ana@example.com")
    two, _ = login(app, "ana@example.com", "password-1234")
    assert one.get("/api/status").json()["epoch"] == two.get("/api/status").json()["epoch"]


def test_login_creates_no_anonymous_cookie_session(app, master):
    assert "sd_session" not in master.cookies


# ---------------- listas ----------------

def tracks(*ids):
    return [{"id": i, "title": "Tema " + i, "meta": ""} for i in ids]


A, B, C = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"


def test_lists_are_private_per_user(app, master):
    ana = user_client(app, master, "ana@example.com")
    bob = user_client(app, master, "bob@example.com")
    assert ana.put("/api/lists/l1", json={"name": "Mi lista", "tracks": tracks(A, B)}).status_code == 200
    got = ana.get("/api/lists").json()
    assert got["owned"] == [{"id": "l1", "name": "Mi lista", "tracks": tracks(A, B), "shared_with": []}] and got["shared"] == []
    assert bob.get("/api/lists").json() == {"owned": [], "shared": []}
    bob.put("/api/lists/l1", json={"name": "La de Bob", "tracks": tracks(C)})  # mismo id, otro dueño: no choca
    assert ana.get("/api/lists").json()["owned"][0]["name"] == "Mi lista"
    assert bob.delete("/api/lists/l1").status_code == 200
    assert ana.get("/api/lists").json()["owned"][0]["tracks"] == tracks(A, B)  # borrar la suya no toca la ajena


def test_list_validation_and_limits(app, master, monkeypatch):
    ana = user_client(app, master, "ana@example.com")
    assert ana.put("/api/lists/l1", json={"name": "   ", "tracks": []}).status_code == 422
    assert ana.put("/api/lists/bad id!", json={"name": "x", "tracks": []}).status_code in (404, 422)
    dirty = [{"id": "no-valido", "title": "x"}, {"id": A, "title": "ok"}, {"id": A, "title": "repe"}, "basura", {"id": B}]
    body = ana.put("/api/lists/l1", json={"name": "a\x00b\n  c", "tracks": dirty}).json()
    assert body["name"] == "a b c" and [t["id"] for t in body["tracks"]] == [A, B] and body["tracks"][1]["title"] == B
    monkeypatch.setattr(accounts, "MAX_LISTS", 2)
    assert ana.put("/api/lists/l2", json={"name": "dos", "tracks": []}).status_code == 200
    assert ana.put("/api/lists/l3", json={"name": "tres", "tracks": []}).status_code == 422
    assert ana.put("/api/lists/l2", json={"name": "dos bis", "tracks": []}).status_code == 200  # editar no cuenta como nueva


def test_share_a_list_by_email_read_only(app, master):
    ana = user_client(app, master, "ana@example.com")
    bob = user_client(app, master, "bob@example.com")
    carl = user_client(app, master, "carl@example.com")
    ana.put("/api/lists/l1", json={"name": "Rock", "tracks": tracks(A, B)})
    ana.put("/api/lists/l2", json={"name": "Privada", "tracks": tracks(C)})
    assert ana.post("/api/lists/l1/share", json={"email": "BOB@example.com"}).json() == {"shared_with": ["bob@example.com"]}
    seen = bob.get("/api/lists").json()
    assert seen["owned"] == [] and seen["shared"] == [{"id": "l1", "name": "Rock", "tracks": tracks(A, B), "owner": "ana@example.com"}]
    assert carl.get("/api/lists").json() == {"owned": [], "shared": []}  # solo quien tiene el email
    assert all(l["id"] != "l2" for l in seen["shared"])  # la otra lista de Ana sigue siendo solo suya
    bob.put("/api/lists/l1", json={"name": "Hackeada", "tracks": []})  # crea SU lista l1; no toca la de Ana
    assert ana.get("/api/lists").json()["owned"][0]["name"] == "Rock"
    ana.put("/api/lists/l1", json={"name": "Rock 2", "tracks": tracks(A)})  # los cambios del dueño llegan a quien la recibe
    assert bob.get("/api/lists").json()["shared"][0]["name"] == "Rock 2"
    assert ana.get("/api/lists").json()["owned"][0]["shared_with"] == ["bob@example.com"]


def test_unshare_and_delete_remove_access(app, master):
    ana = user_client(app, master, "ana@example.com")
    bob = user_client(app, master, "bob@example.com")
    ana.put("/api/lists/l1", json={"name": "Rock", "tracks": tracks(A)})
    ana.post("/api/lists/l1/share", json={"email": "bob@example.com"})
    assert ana.delete("/api/lists/l1/share", params={"email": "bob@example.com"}).json() == {"shared_with": []}
    assert bob.get("/api/lists").json()["shared"] == []
    ana.post("/api/lists/l1/share", json={"email": "bob@example.com"})
    ana.delete("/api/lists/l1")
    assert bob.get("/api/lists").json()["shared"] == []


def test_share_rules(app, master, monkeypatch):
    ana = user_client(app, master, "ana@example.com")
    bob = user_client(app, master, "bob@example.com")
    ana.put("/api/lists/l1", json={"name": "Rock", "tracks": tracks(A)})
    assert ana.post("/api/lists/l1/share", json={"email": "ana@example.com"}).status_code == 422  # consigo misma
    assert ana.post("/api/lists/l1/share", json={"email": "no-email"}).status_code == 422
    assert ana.post("/api/lists/zzz/share", json={"email": "bob@example.com"}).status_code == 404
    assert bob.post("/api/lists/l1/share", json={"email": "carl@example.com"}).status_code == 404  # no es de Bob
    monkeypatch.setattr(accounts, "MAX_SHARES", 1)
    assert ana.post("/api/lists/l1/share", json={"email": "bob@example.com"}).status_code == 200
    assert ana.post("/api/lists/l1/share", json={"email": "bob@example.com"}).status_code == 200  # repetir no cuenta
    assert ana.post("/api/lists/l1/share", json={"email": "otro@example.com"}).status_code == 422


def test_sharing_with_an_email_before_it_has_an_account_works_once_it_exists(app, master):
    ana = user_client(app, master, "ana@example.com")
    ana.put("/api/lists/l1", json={"name": "Rock", "tracks": tracks(A)})
    assert ana.post("/api/lists/l1/share", json={"email": "futuro@example.com"}).status_code == 200
    futuro = user_client(app, master, "futuro@example.com")
    assert futuro.get("/api/lists").json()["shared"][0]["name"] == "Rock"


def test_deleting_a_user_removes_their_lists_and_what_was_shared_with_them(app, master):
    ana = user_client(app, master, "ana@example.com")
    bob = user_client(app, master, "bob@example.com")
    ana.put("/api/lists/l1", json={"name": "Rock", "tracks": tracks(A)})
    ana.post("/api/lists/l1/share", json={"email": "bob@example.com"})
    bob.put("/api/lists/b1", json={"name": "Bob", "tracks": tracks(B)})
    bob.post("/api/lists/b1/share", json={"email": "ana@example.com"})
    uids = {u["email"]: u["id"] for u in master.get("/api/admin/users").json()["users"]}
    master.delete(f"/api/admin/users/{uids['ana@example.com']}")
    assert bob.get("/api/lists").json()["shared"] == []  # lo de Ana ya no existe
    db = app.state.accounts._db
    assert db.execute("SELECT COUNT(*) FROM shares WHERE email = 'ana@example.com'").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM lists WHERE owner_id = ?", (uids["ana@example.com"],)).fetchone()[0] == 0


def test_master_gets_no_access_to_other_users_data(app, master):
    ana = user_client(app, master, "ana@example.com")
    ana.put("/api/lists/l1", json={"name": "Privada", "tracks": tracks(A)})
    assert master.get("/api/lists").json() == {"owned": [], "shared": []}


def test_list_endpoints_are_unavailable_without_login_mode(monkeypatch, tmp_path):
    monkeypatch.setenv(web.ENV_AUTH, "off")
    client = TestClient(web.create_app())
    assert client.get("/api/lists").status_code == 404
    assert client.post("/api/auth/login", json={"email": "a@b.co", "password": "x"}).status_code == 404
    me = client.get("/api/auth/me").json()
    assert me["auth"] is False and me["id"] == "local"


def test_post_rate_limit_for_downloads_does_not_throttle_account_actions(app, master, monkeypatch):
    monkeypatch.setattr(web, "POST_RATE_MAX", 1)
    app2 = web.create_app()
    client, _ = login(app2)
    for i in range(5):
        assert client.post("/api/admin/users", json={"email": f"u{i}@example.com", "password": "password-1234"}).status_code == 201
