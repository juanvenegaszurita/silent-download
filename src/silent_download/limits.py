"""Control de carga: límite de peticiones por cliente y cola de espera FIFO.

Sin dependencias de FastAPI: solo lógica en memoria, fácil de probar.
"""

import threading
import time
from collections import deque
from collections.abc import Callable

MAX_TRACKED_KEYS = 10_000


class SlidingWindowLimiter:
    """Permite como mucho `limit` eventos por clave en los últimos `window` segundos."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def hit(self, key: str, limit: int, window: float) -> float:
        """Registra un evento. Devuelve 0 si se permite o los segundos a esperar si no."""
        now = self._clock()
        with self._lock:
            if len(self._hits) >= MAX_TRACKED_KEYS:
                self._purge(now, window)
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= window:
                hits.popleft()
            if len(hits) >= limit:
                return max(window - (now - hits[0]), 0.001)
            hits.append(now)
            return 0.0

    def _purge(self, now: float, window: float) -> None:
        for key in [k for k, h in self._hits.items() if not h or now - h[-1] >= window]:
            del self._hits[key]


class Ticket:
    """Un puesto en la cola de espera."""

    def __init__(self) -> None:
        self.cancelled = False


class Scheduler:
    """Reparte `slots` huecos de descarga simultánea; el resto espera en orden de llegada."""

    def __init__(self, slots: int) -> None:
        self.slots = slots
        self._cond = threading.Condition()
        self._active = 0
        self._waiting: deque[Ticket] = deque()

    def enqueue(self, ticket: Ticket) -> None:
        with self._cond:
            self._waiting.append(ticket)

    def wait_turn(self, ticket: Ticket) -> bool:
        """Bloquea hasta que sea el turno del ticket. False si se canceló mientras esperaba."""
        with self._cond:
            while True:
                if ticket.cancelled:
                    self._discard(ticket)
                    return False
                if self._waiting and self._waiting[0] is ticket and self._active < self.slots:
                    self._waiting.popleft()
                    self._active += 1
                    self._cond.notify_all()
                    return True
                self._cond.wait()

    def release(self) -> None:
        with self._cond:
            self._active -= 1
            self._cond.notify_all()

    def cancel(self, ticket: Ticket) -> None:
        with self._cond:
            ticket.cancelled = True
            self._cond.notify_all()

    def _discard(self, ticket: Ticket) -> None:
        try:
            self._waiting.remove(ticket)
        except ValueError:
            pass
        self._cond.notify_all()

    def position(self, ticket: Ticket) -> int:
        """Posición 1-based en la cola, o 0 si no está esperando."""
        with self._cond:
            for i, t in enumerate(self._waiting, start=1):
                if t is ticket:
                    return i
            return 0

    def waiting(self) -> int:
        with self._cond:
            return len(self._waiting)

    def active(self) -> int:
        with self._cond:
            return self._active
