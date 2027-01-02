"""Cuentas de usuario, sesiones de login y listas de reproducción (con compartir por email).

Todo en SQLite (biblioteca estándar, sin dependencias). Cada usuario ve solo lo suyo; lo único que se comparte
son las listas de reproducción que su dueño comparte, una a una, con un email concreto (solo lectura).
"""

import base64
import json
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s.]{2,}$")
TRACK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
MIN_PASSWORD = 8
MAX_PASSWORD = 200
MAX_USERS = 500
TOKEN_TTL = 30 * 24 * 3600  # un login dura 30 días
MAX_LISTS = 50
MAX_TRACKS = 100
MAX_NAME = 60
MAX_SHARES = 20  # emails con los que se puede compartir una misma lista
SCRYPT = (2**14, 8, 1)


class AccountError(Exception):
    """Error de validación o de regla de negocio con un mensaje apto para mostrar al usuario."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class User:
    id: int
    email: str
    role: str  # "master" | "user"

    @property
    def is_master(self) -> bool:
        return self.role == "master"


def normalize_email(raw: str | None) -> str:
    email = (raw or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise AccountError("Escribe un email válido.")
    return email


def check_password(raw: str | None) -> str:
    password = raw or ""
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"La contraseña debe tener al menos {MIN_PASSWORD} caracteres.")
    if len(password) > MAX_PASSWORD:
        raise AccountError(f"La contraseña no puede superar {MAX_PASSWORD} caracteres.")
    return password


def hash_password(password: str) -> str:
    n, r, p = SCRYPT
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)
    return "scrypt${}${}${}${}${}".format(n, r, p, base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_list_name(raw) -> str:
    chars = [" " if ord(c) < 32 else c for c in str(raw or "")]
    return " ".join("".join(chars).split())[:MAX_NAME]


def clean_tracks(raw) -> list[dict]:
    seen, out = set(), []
    for t in raw if isinstance(raw, list) else []:
        if not isinstance(t, dict) or not isinstance(t.get("id"), str) or not TRACK_ID_RE.match(t["id"]):
            continue
        if t["id"] in seen or len(out) >= MAX_TRACKS:
            continue
        seen.add(t["id"])
        out.append({"id": t["id"], "title": str(t.get("title") or t["id"])[:200], "meta": str(t.get("meta") or "")[:120]})
    return out


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS lists (
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    tracks TEXT NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY (owner_id, id)
);
CREATE TABLE IF NOT EXISTS shares (
    owner_id INTEGER NOT NULL,
    list_id TEXT NOT NULL,
    email TEXT NOT NULL,
    PRIMARY KEY (owner_id, list_id, email),
    FOREIGN KEY (owner_id, list_id) REFERENCES lists(owner_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS shares_email ON shares(email);
"""


class Accounts:
    def __init__(self, path: str | Path, clock=time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
        if str(path) != ":memory:":
            try:
                Path(path).chmod(0o600)  # contiene hashes de contraseñas
            except OSError:
                pass
        self._dummy = hash_password(secrets.token_hex(8))  # para gastar el mismo tiempo con emails que no existen

    # ---------- usuarios ----------
    def _user(self, row) -> User | None:
        return User(row["id"], row["email"], row["role"]) if row else None

    def ensure_master(self, email: str, password: str) -> User:
        """El usuario master sale de las variables de entorno: se crea o se actualiza en cada arranque."""
        email = normalize_email(email)
        check_password(password)
        with self._lock:
            self._db.execute("UPDATE users SET role = 'user' WHERE role = 'master' AND email != ?", (email,))
            row = self._db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if row is None:
                cur = self._db.execute("INSERT INTO users (email, password_hash, role, created) VALUES (?, ?, 'master', ?)",
                                       (email, hash_password(password), self._clock()))
                return User(cur.lastrowid, email, "master")
            if not verify_password(password, row["password_hash"]):
                self._db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["id"]))
                self._db.execute("DELETE FROM tokens WHERE user_id = ?", (row["id"],))  # la clave cambió: se cierran sus sesiones
            self._db.execute("UPDATE users SET role = 'master' WHERE id = ?", (row["id"],))
            return User(row["id"], email, "master")

    def create_user(self, email: str, password: str) -> User:
        email = normalize_email(email)
        check_password(password)
        with self._lock:
            if self._db.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= MAX_USERS:
                raise AccountError(f"Se alcanzó el máximo de {MAX_USERS} usuarios.")
            if self._db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                raise AccountError("Ya existe un usuario con ese email.", 409)
            cur = self._db.execute("INSERT INTO users (email, password_hash, role, created) VALUES (?, ?, 'user', ?)",
                                   (email, hash_password(password), self._clock()))
            return User(cur.lastrowid, email, "user")

    def list_users(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT id, email, role, created FROM users ORDER BY role = 'master' DESC, email").fetchall()
        return [dict(r) for r in rows]

    def get_user(self, uid: int) -> User | None:
        with self._lock:
            return self._user(self._db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone())

    def delete_user(self, uid: int) -> None:
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if row is None:
                raise AccountError("El usuario no existe.", 404)
            if row["role"] == "master":
                raise AccountError("El usuario master no se puede eliminar (se define en las variables de entorno).", 403)
            self._db.execute("DELETE FROM shares WHERE email = ?", (row["email"],))  # lo que le compartieron a él
            self._db.execute("DELETE FROM users WHERE id = ?", (uid,))  # sus sesiones, listas y comparticiones caen en cascada

    def set_password(self, uid: int, password: str) -> None:
        check_password(password)
        with self._lock:
            row = self._db.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()
            if row is None:
                raise AccountError("El usuario no existe.", 404)
            if row["role"] == "master":
                raise AccountError("La contraseña del master se cambia en la variable de entorno.", 403)
            self._db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), uid))
            self._db.execute("DELETE FROM tokens WHERE user_id = ?", (uid,))

    def change_own_password(self, uid: int, current: str, new: str, keep_token: str | None) -> None:
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if row is None or not verify_password(current or "", row["password_hash"]):
                raise AccountError("La contraseña actual no es correcta.", 403)
            self.set_password(uid, new)
            if keep_token:  # quien la cambió sigue con su sesión; las demás se cierran
                self._db.execute("INSERT OR REPLACE INTO tokens (hash, user_id, expires) VALUES (?, ?, ?)",
                                 (_token_hash(keep_token), uid, self._clock() + TOKEN_TTL))

    # ---------- login ----------
    def authenticate(self, email: str, password: str) -> User | None:
        try:
            email = normalize_email(email)
        except AccountError:
            verify_password(password or "", self._dummy)
            return None
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        ok = verify_password(password or "", row["password_hash"] if row else self._dummy)
        return self._user(row) if row and ok else None

    def new_token(self, uid: int) -> str:
        token = secrets.token_urlsafe(32)
        now = self._clock()
        with self._lock:
            self._db.execute("DELETE FROM tokens WHERE expires < ?", (now,))
            self._db.execute("INSERT INTO tokens (hash, user_id, expires) VALUES (?, ?, ?)", (_token_hash(token), uid, now + TOKEN_TTL))
        return token

    def user_for_token(self, token: str | None) -> User | None:
        if not token:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT u.* FROM tokens t JOIN users u ON u.id = t.user_id WHERE t.hash = ? AND t.expires >= ?",
                (_token_hash(token), self._clock())).fetchone()
        return self._user(row)

    def revoke(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._db.execute("DELETE FROM tokens WHERE hash = ?", (_token_hash(token),))

    # ---------- listas ----------
    def get_lists(self, user: User) -> dict:
        with self._lock:
            own = self._db.execute("SELECT id, name, tracks FROM lists WHERE owner_id = ? ORDER BY rowid", (user.id,)).fetchall()
            shares = self._db.execute("SELECT list_id, email FROM shares WHERE owner_id = ? ORDER BY email", (user.id,)).fetchall()
            shared = self._db.execute(
                "SELECT l.id, l.name, l.tracks, u.email AS owner FROM shares s JOIN lists l ON l.owner_id = s.owner_id AND l.id = s.list_id "
                "JOIN users u ON u.id = l.owner_id WHERE s.email = ? ORDER BY l.updated DESC", (user.email,)).fetchall()
        by_list: dict[str, list[str]] = {}
        for s in shares:
            by_list.setdefault(s["list_id"], []).append(s["email"])
        return {
            "owned": [{"id": r["id"], "name": r["name"], "tracks": json.loads(r["tracks"]), "shared_with": by_list.get(r["id"], [])} for r in own],
            "shared": [{"id": r["id"], "name": r["name"], "tracks": json.loads(r["tracks"]), "owner": r["owner"]} for r in shared],
        }

    def put_list(self, user: User, list_id: str, name, tracks) -> dict:
        if not isinstance(list_id, str) or not re.match(r"^[A-Za-z0-9_-]{1,40}$", list_id):
            raise AccountError("Identificador de lista no válido.")
        name = clean_list_name(name)
        if not name:
            raise AccountError("Escribe un nombre para la lista.")
        clean = clean_tracks(tracks)
        with self._lock:
            exists = self._db.execute("SELECT 1 FROM lists WHERE owner_id = ? AND id = ?", (user.id, list_id)).fetchone()
            if not exists and self._db.execute("SELECT COUNT(*) FROM lists WHERE owner_id = ?", (user.id,)).fetchone()[0] >= MAX_LISTS:
                raise AccountError(f"Has llegado al máximo de {MAX_LISTS} listas.")
            self._db.execute(
                "INSERT INTO lists (owner_id, id, name, tracks, updated) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(owner_id, id) DO UPDATE SET name = excluded.name, tracks = excluded.tracks, updated = excluded.updated",
                (user.id, list_id, name, json.dumps(clean), self._clock()))
        return {"id": list_id, "name": name, "tracks": clean}

    def delete_list(self, user: User, list_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM lists WHERE owner_id = ? AND id = ?", (user.id, list_id))

    def share(self, user: User, list_id: str, email: str) -> list[str]:
        email = normalize_email(email)
        if email == user.email:
            raise AccountError("Esa lista ya es tuya.")
        with self._lock:
            if not self._db.execute("SELECT 1 FROM lists WHERE owner_id = ? AND id = ?", (user.id, list_id)).fetchone():
                raise AccountError("La lista no existe.", 404)
            n = self._db.execute("SELECT COUNT(*) FROM shares WHERE owner_id = ? AND list_id = ?", (user.id, list_id)).fetchone()[0]
            already = self._db.execute("SELECT 1 FROM shares WHERE owner_id = ? AND list_id = ? AND email = ?", (user.id, list_id, email)).fetchone()
            if not already and n >= MAX_SHARES:
                raise AccountError(f"Una lista se puede compartir con {MAX_SHARES} emails como máximo.")
            self._db.execute("INSERT OR IGNORE INTO shares (owner_id, list_id, email) VALUES (?, ?, ?)", (user.id, list_id, email))
            rows = self._db.execute("SELECT email FROM shares WHERE owner_id = ? AND list_id = ? ORDER BY email", (user.id, list_id)).fetchall()
        return [r["email"] for r in rows]

    def unshare(self, user: User, list_id: str, email: str) -> list[str]:
        email = (email or "").strip().lower()
        with self._lock:
            self._db.execute("DELETE FROM shares WHERE owner_id = ? AND list_id = ? AND email = ?", (user.id, list_id, email))
            rows = self._db.execute("SELECT email FROM shares WHERE owner_id = ? AND list_id = ? ORDER BY email", (user.id, list_id)).fetchall()
        return [r["email"] for r in rows]
