import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from silent_download.errors import InvalidPathError, InvalidURLError

ALLOWED_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}


def validate_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ALLOWED_HOSTS:
        raise InvalidURLError(f"No es una URL de YouTube válida: {url}")
    return cleaned


def validate_playlist_url(url: str) -> str:
    cleaned = validate_url(url)
    if not parse_qs(urlparse(cleaned).query).get("list"):
        raise InvalidURLError("La URL no contiene una lista de reproducción (falta el parámetro list=).")
    return cleaned


def validate_writable_dir(path: Path) -> Path:
    if not path.exists():
        raise InvalidPathError(f"La carpeta no existe: {path}")
    if not path.is_dir():
        raise InvalidPathError(f"La ruta no es una carpeta: {path}")
    if not os.access(path, os.W_OK):
        raise InvalidPathError(f"No hay permiso de escritura en: {path}")
    return path
