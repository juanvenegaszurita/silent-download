"""Reproducción de solo audio: reenvío (proxy) del audio de YouTube al navegador.

La URL directa que entrega yt-dlp queda ligada a la IP del servidor, así que el navegador
no puede usarla: el servidor la abre y reenvía los bytes, con soporte de `Range` (saltar
en la barra de tiempo). Solo biblioteca estándar; sin FastAPI para poder probarlo aislado.
"""

import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from silent_download.errors import StreamError

# Defensa en profundidad: solo se abren URLs de los servidores de vídeo de Google/YouTube.
ALLOWED_SUFFIXES = (".googlevideo.com", ".youtube.com")
UPSTREAM_TIMEOUT = 20
LEASE_GRACE = 60  # segundos extra antes de reclamar a la fuerza un cupo olvidado


def is_allowed(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (host == "youtube.com" or host.endswith(ALLOWED_SUFFIXES))


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    """Las redirecciones también deben quedarse dentro de la lista permitida."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        if not is_allowed(newurl):
            raise StreamError("YouTube redirigió el audio a un servidor no permitido.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_CheckedRedirect)


def open_upstream(url: str, headers: dict[str, str], range_header: str | None) -> Any:
    """Abre el audio en origen. Devuelve un objeto tipo respuesta (status, headers, read, close).

    Las respuestas de error HTTP (p. ej. 416 o 403) también se devuelven, no se lanzan.
    """
    if not is_allowed(url):
        raise StreamError("La dirección del audio no está permitida.")
    sent = {k: v for k, v in headers.items() if k.lower() not in ("range", "host", "accept-encoding")}
    sent["Accept-Encoding"] = "identity"  # bytes tal cual, sin comprimir: el Range depende de ello
    if range_header:
        sent["Range"] = range_header
    try:
        return _OPENER.open(urllib.request.Request(url, headers=sent), timeout=UPSTREAM_TIMEOUT)
    except urllib.error.HTTPError as exc:
        return exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StreamError("No se pudo conectar con YouTube para obtener el audio.") from exc


def status_of(resp: Any) -> int:
    return int(getattr(resp, "status", None) or resp.getcode())


class ResolveCache:
    """Caché con caducidad de la resolución id -> audio (evita repetirla en cada salto)."""

    def __init__(
        self,
        resolver: Callable[[str], Any],
        ttl: float = 600,
        maxsize: int = 200,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._resolver, self._ttl, self._maxsize, self._clock = resolver, ttl, maxsize, clock
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, Any]] = {}
        self._key_locks: dict[str, threading.Lock] = {}

    def get(self, key: str) -> Any:
        with self._lock:
            hit = self._entries.get(key)
            if hit and self._clock() < hit[0]:
                return hit[1]
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:  # una sola resolución a la vez por video
            with self._lock:
                hit = self._entries.get(key)
                if hit and self._clock() < hit[0]:
                    return hit[1]
            value = self._resolver(key)  # si falla no se guarda nada
            with self._lock:
                if len(self._entries) >= self._maxsize:
                    now = self._clock()
                    self._entries = {k: v for k, v in self._entries.items() if v[0] > now}
                    while len(self._entries) >= self._maxsize:
                        self._entries.pop(next(iter(self._entries)))
                self._entries[key] = (self._clock() + self._ttl, value)
                self._key_locks.pop(key, None)
            return value

    def invalidate(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)


class Lease:
    """Un cupo de reproducción abierto. Se libera una sola vez y cierra la conexión de origen."""

    def __init__(self, limiter: "StreamLimiter", ip: str, deadline: float) -> None:
        self._limiter, self.ip, self.deadline = limiter, ip, deadline
        self._upstream: Any = None

    def attach(self, upstream: Any) -> None:
        self._upstream = upstream

    def expired(self) -> bool:
        return self._limiter.clock() > self.deadline

    def release(self) -> None:
        if self._limiter.drop(self):
            self._close()

    def _close(self) -> None:
        upstream, self._upstream = self._upstream, None
        if upstream is not None:
            try:
                upstream.close()
            except OSError:
                pass


class StreamLimiter:
    """Tope de reproducciones simultáneas, total y por IP, con caducidad de cupos."""

    def __init__(
        self,
        max_total: int,
        max_per_ip: int,
        lease_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_total, self.max_per_ip, self.lease_seconds, self.clock = (
            max_total, max_per_ip, lease_seconds, clock)
        self._lock = threading.Lock()
        self._active: list[Lease] = []

    def acquire(self, ip: str) -> Lease | None:
        forgotten: list[Lease] = []
        with self._lock:
            now = self.clock()
            for lease in list(self._active):  # cupos olvidados (p. ej. cliente que desapareció)
                if now > lease.deadline + LEASE_GRACE:
                    self._active.remove(lease)
                    forgotten.append(lease)
            granted = None
            if len(self._active) < self.max_total and sum(x.ip == ip for x in self._active) < self.max_per_ip:
                granted = Lease(self, ip, now + self.lease_seconds)
                self._active.append(granted)
        for lease in forgotten:
            lease._close()
        return granted

    def drop(self, lease: Lease) -> bool:
        """True si este cupo seguía activo (la primera vez que se libera)."""
        with self._lock:
            if lease in self._active:
                self._active.remove(lease)
                return True
            return False

    def active(self) -> int:
        with self._lock:
            return len(self._active)
