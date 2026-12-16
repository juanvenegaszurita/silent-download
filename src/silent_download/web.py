"""Interfaz web de Silent Download (FastAPI).

Solo recoge entradas y presenta resultados: la lógica vive en validators, downloader
y errors. El servidor descarga a un directorio temporal y entrega los archivos al
navegador de quien los pidió (se guardan en su equipo). No tiene autenticación.

- Video suelto: el archivo se entrega una sola vez y se borra del servidor.
- Lista de reproducción: se muestra cada video con su estado; los archivos quedan
  disponibles hasta que se inicia otra descarga.
"""

import logging
import os
import secrets
import shutil
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel
from starlette.background import BackgroundTask

from silent_download import downloader
from silent_download.errors import InvalidURLError, SilentDownloadError
from silent_download.theme import THEME_CSS
from silent_download.validators import validate_playlist_url, validate_url

log = logging.getLogger("silent_download.web")

MAX_PLAYLIST = 100
MAX_HISTORY = 20  # descargas recordadas por sesión
MAX_SESSIONS = 200  # sesiones en memoria; se expulsa la menos usada que no esté descargando
MAX_CONCURRENT = 3  # descargas simultáneas en todo el servidor
SESSION_COOKIE = "sd_session"
NO_SESSION_PATHS = {"/health", "/theme.css"}

GENERIC_ERROR = "Error inesperado durante la descarga. Revisa los registros del servidor."

PAGE = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Silent Download</title>
<link rel="stylesheet" href="/theme.css">
<script>
function themeMode() {
  try { return localStorage.getItem("theme") || "system"; } catch (e) { return "system"; }
}
function applyTheme() {
  const m = themeMode();
  const dark = m === "dark" || (m === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
}
applyTheme();
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme);
</script>
<style>
  body { font-family: system-ui, sans-serif; max-width: 40rem; margin: 2rem auto; padding: 0 1rem;
         background: var(--color-bg); color: var(--color-text); }
  header { display: flex; justify-content: space-between; align-items: center; gap: 1rem; }
  h1 { margin: 0; color: var(--color-primary); }
  label { display: block; margin-top: 1rem; font-weight: 600; }
  label.check { font-weight: normal; }
  input[type=text], select { width: 100%; padding: .5rem; box-sizing: border-box; color: var(--color-text);
         background: var(--color-surface); border: 1px solid var(--color-border-strong); border-radius: .4rem; }
  button { margin-top: 1.5rem; padding: .6rem 1.2rem; cursor: pointer; border-radius: .4rem;
           color: var(--color-text); background: var(--color-surface-3); border: 1px solid var(--color-border-strong); }
  button[type=submit] { color: rgb(var(--c-on-primary)); background: var(--color-primary); border-color: var(--color-primary); }
  button:disabled { opacity: .55; cursor: not-allowed; }
  :focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }
  #theme-toggle { margin: 0; padding: .35rem .8rem; }
  form { background: var(--color-surface); border: 1px solid var(--color-border); border-radius: .6rem;
         padding: 0 1rem 1rem; box-shadow: var(--shadow-1); }
  #status { margin-top: 1.5rem; padding: .8rem; border-radius: .4rem; display: none; }
  .running { background: rgb(var(--c-tertiary-fixed) / 35%); color: var(--color-text); border: 1px solid rgb(var(--c-tertiary)); }
  .done { background: rgb(var(--c-primary-container) / 25%); color: var(--color-text); border: 1px solid rgb(var(--c-primary)); }
  .error { background: rgb(var(--c-error-container)); color: rgb(var(--c-on-error-container)); border: 1px solid rgb(var(--c-error)); }
  small, .legal { color: var(--color-text-muted); }
  progress { accent-color: var(--color-primary); }
  a { color: var(--color-primary); }
  #history h2 { font-size: 1.1rem; margin: 1.5rem 0 0; }
  #history-list { list-style: none; padding: 0; margin: .5rem 0 0; }
  #history-list li { display: flex; gap: .6rem; align-items: baseline; padding: .4rem 0; border-bottom: 1px solid var(--color-border); }
  #history-list .t { flex: 1; overflow-wrap: anywhere; }
  #items, #history-list { list-style: none; }
  #items { list-style: none; padding: 0; margin: 1rem 0 0; }
  #items li { display: flex; gap: .6rem; align-items: baseline; padding: .4rem 0; border-bottom: 1px solid var(--color-border); }
  #items .t { flex: 1; overflow-wrap: anywhere; }
  #items progress { width: 6rem; } #items .retry { margin: 0; padding: .15rem .6rem; }
  .st-pending { color: var(--color-text-muted); } .st-running { color: rgb(var(--c-tertiary)); }
  .st-done { color: var(--color-primary); } .st-error { color: rgb(var(--c-error)); }
</style>
</head>
<body>
<header>
  <h1>Silent Download</h1>
  <button type="button" id="theme-toggle" aria-label="Cambiar tema"></button>
</header>
<form id="form">
  <label for="url">URL de YouTube</label>
  <input type="text" id="url" name="url" placeholder="https://youtu.be/..." autocomplete="off">
  <label class="check"><input type="checkbox" id="playlist" name="playlist"> Es una lista de reproducción</label>
  <label for="mode">Tipo</label>
  <select id="mode" name="mode">
    <option value="video">Video (MP4)</option>
    <option value="audio">Audio (MP3)</option>
  </select>
  <button type="submit" id="submit">Descargar</button>
</form>
<div id="status" role="status" aria-live="polite"></div>
<progress id="bar" max="100" value="0" style="display:none;width:100%;margin-top:.5rem"></progress>
<button type="button" id="retry-all" style="display:none">Reintentar</button>
<ul id="items"></ul>
<section id="history" style="display:none">
  <h2>Historial de esta sesión</h2>
  <ul id="history-list"></ul>
</section>
<p class="legal">Usa la herramienta solo con contenido propio o que tengas derecho a descargar,
y respeta los términos de servicio de YouTube. Los archivos se descargan en tu equipo.</p>
<script>
const form = document.getElementById("form");
const box = document.getElementById("status");
const submit = document.getElementById("submit");
const LABELS = { pending: "En espera", running: "Descargando…", done: "Listo", error: "Error" };
// Qué archivos de la descarga actual ya se guardaron: sobrevive a recargar la página
// (sessionStorage) para no volver a disparar descargas automáticas.
let savedState = { job: 0, keys: [] };
try { savedState = JSON.parse(sessionStorage.getItem("saved")) || savedState; } catch (e) { /* vacío */ }
let currentJob = 0;
function wasSaved(key) { return savedState.job === currentJob && savedState.keys.includes(key); }
function markSaved(key) {
  if (savedState.job !== currentJob) { savedState = { job: currentJob, keys: [] }; }
  if (!savedState.keys.includes(key)) { savedState.keys.push(key); }
  persistSaved();
}
function unmarkSaved(key) {
  if (savedState.job === currentJob) { savedState.keys = savedState.keys.filter((k) => k !== key); persistSaved(); }
}
function persistSaved() {
  try { sessionStorage.setItem("saved", JSON.stringify(savedState)); } catch (e) { /* sin almacenamiento */ }
}
const THEME_LABELS = { system: "🖥 Sistema", light: "☀ Día", dark: "🌙 Noche" };
const THEME_ORDER = ["system", "light", "dark"];
const themeBtn = document.getElementById("theme-toggle");
themeBtn.textContent = THEME_LABELS[themeMode()];
themeBtn.addEventListener("click", () => {
  const next = THEME_ORDER[(THEME_ORDER.indexOf(themeMode()) + 1) % THEME_ORDER.length];
  try { localStorage.setItem("theme", next); } catch (e) { /* sin almacenamiento */ }
  themeBtn.textContent = THEME_LABELS[next];
  applyTheme();
});
let timer = null;
let lastBody = null;
try { lastBody = JSON.parse(sessionStorage.getItem("lastBody")); } catch (e) { /* vacío */ }
if (lastBody) {
  document.getElementById("url").value = lastBody.url || "";
  document.getElementById("mode").value = lastBody.mode || "video";
  document.getElementById("playlist").checked = !!lastBody.playlist;
}

function show(kind, text) {
  box.className = kind;
  box.textContent = text;
  box.style.display = "block";
}

function save(href) {
  const a = document.createElement("a");
  a.href = href;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

async function retryItem(i) {
  try {
    const resp = await fetch("/api/downloads/" + i + "/retry", { method: "POST" });
    if (resp.status === 202) {
      unmarkSaved("item" + i); submit.disabled = true;
      show("running", "Reintentando el video " + (i + 1) + "…");
      start(); poll(); return;
    }
    const data = await resp.json();
    show("error", typeof data.detail === "string" ? data.detail : "No se pudo reintentar.");
  } catch (e) { show("error", "No se pudo contactar con el servidor."); }
}

async function retryAll() {
  if (!lastBody) { return; }
  await send(lastBody);
}

function renderItems(items, busy) {
  const ul = document.getElementById("items");
  ul.replaceChildren();
  items.forEach((it, i) => {
    const li = document.createElement("li");
    const t = document.createElement("span");
    t.className = "t";
    t.textContent = (i + 1) + ". " + it.title;
    const st = document.createElement("span");
    st.className = "st-" + it.state;
    st.textContent = it.state === "error" && it.message ? "Error: " + it.message
      : it.state === "running" ? LABELS.running + " " + it.progress + "%" : LABELS[it.state];
    li.append(t, st);
    if (it.state === "running") {
      const bar = document.createElement("progress");
      bar.max = 100; bar.value = it.progress;
      li.append(bar);
    }
    if (it.state === "error") {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = "Reintentar"; b.className = "retry";
      b.disabled = busy;
      b.addEventListener("click", () => retryItem(i));
      li.append(b);
    }
    if (it.state === "done") {
      const a = document.createElement("a");
      a.href = "/api/file/" + i;
      a.download = "";
      a.textContent = "Guardar";
      li.append(a);
      if (!wasSaved("item" + i)) { markSaved("item" + i); save(a.href); }
    }
    ul.append(li);
  });
}

function render(s) {
  const items = s.items || [];
  const finished = s.state === "done" || s.state === "error" || s.state === "idle";
  if (finished && lastState === "running") { loadHistory(); }
  lastState = s.state;
  currentJob = s.job || 0;
  renderItems(items, s.state === "running");
  if (s.state === "running") {
    show("running", s.playlist
      ? (items.length ? "Descargando la lista…" : "Leyendo la lista de reproducción…")
      : "Descargando… " + (s.progress || 0) + "%");
    submit.disabled = true;
    setRetry(false);
    if (!s.playlist) { bar(s.progress || 0); } else { bar(null); }
  } else if (s.state === "done") {
    show("done", s.playlist ? s.message : "Descarga completada: " + s.file);
    submit.disabled = false; stop(); bar(null); setRetry(false);
    if (!s.playlist && s.file && !wasSaved("single")) { markSaved("single"); save("/api/file"); }
  } else if (s.state === "error") {
    show("error", s.message);
    submit.disabled = false; stop(); bar(null);
    // sin lista de videos (video suelto o lista que no se pudo leer) se reintenta todo
    setRetry(!items.length && !!lastBody);
  } else { submit.disabled = false; }
}

function bar(value) {
  const p = document.getElementById("bar");
  p.style.display = value === null ? "none" : "block";
  if (value !== null) { p.value = value; }
}

function setRetry(visible) {
  document.getElementById("retry-all").style.display = visible ? "inline-block" : "none";
}

function stop() { if (timer) { clearInterval(timer); timer = null; } }

async function poll() {
  try { render(await (await fetch("/api/status")).json()); }
  catch (e) { show("error", "No se pudo consultar el estado del servidor."); stop(); }
}

function start() { if (!timer) { timer = setInterval(poll, 2000); } }

form.addEventListener("submit", (ev) => {
  ev.preventDefault();
  send({
    url: document.getElementById("url").value,
    mode: document.getElementById("mode").value,
    playlist: document.getElementById("playlist").checked,
  });
});

async function send(body) {
  lastBody = body;
  try { sessionStorage.setItem("lastBody", JSON.stringify(body)); } catch (e) { /* sin almacenamiento */ }
  setRetry(false);
  try {
    const resp = await fetch("/api/downloads", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (resp.status === 202) {
      show("running", "Descargando… esto puede tardar unos minutos.");
      submit.disabled = true; start(); return;
    }
    const data = await resp.json();
    show("error", typeof data.detail === "string" ? data.detail : "Datos no válidos. Revisa el formulario.");
    if (resp.status === 409) { start(); }
  } catch (e) { show("error", "No se pudo contactar con el servidor."); }
}

document.getElementById("retry-all").addEventListener("click", retryAll);

const HIST_LABELS = { done: "Completada", error: "Con error" };

async function loadHistory() {
  let list = [];
  try { list = await (await fetch("/api/history")).json(); } catch (e) { return; }
  const ul = document.getElementById("history-list");
  ul.replaceChildren();
  document.getElementById("history").style.display = list.length ? "block" : "none";
  list.forEach((h) => {
    const li = document.createElement("li");
    const t = document.createElement("span");
    t.className = "t";
    const kind = h.playlist ? "Lista" : (h.mode === "audio" ? "Audio" : "Video");
    t.textContent = kind + ": " + h.title;
    const st = document.createElement("span");
    st.className = "st-" + h.state;
    let label = HIST_LABELS[h.state] || h.state;
    if (h.playlist && h.items.length) {
      label += " (" + h.items.filter((i) => i.state === "done").length + "/" + h.items.length + ")";
    }
    st.textContent = label;
    li.append(t, st);
    if (h.state === "error" && h.message) { li.title = h.message; }
    ul.append(li);
  });
}

let lastState = null;
loadHistory();
poll().then(() => { if (submit.disabled) start(); });
</script>
</body>
</html>
"""


class DownloadRequest(BaseModel):
    url: str = ""
    mode: Literal["video", "audio"] = "video"
    playlist: bool = False


class DownloadState:
    """Estado en memoria de la única descarga activa (un video o una lista)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: Literal["idle", "running", "done", "error"] = "idle"
        self.message: str | None = None
        self.file: str | None = None
        self.progress: int | None = None
        self.playlist = False
        self.items: list[dict] = []
        # privado: nunca se expone al cliente
        self.path: Path | None = None
        self.item_paths: dict[int, Path] = {}
        self.item_urls: list[str] = []
        self.mode = "video"
        self.root: Path | None = None
        self.url = ""
        self.job = 0  # número de descarga dentro de la sesión (sube en cada una nueva)
        self.history: list[dict] = []

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "state": self.state,
                "message": self.message,
                "file": self.file,
                "progress": self.progress,
                "playlist": self.playlist,
                "job": self.job,
                "items": [dict(it) for it in self.items],
            }

    def history_snapshot(self) -> list[dict]:
        with self.lock:
            return [dict(h, items=[dict(i) for i in h["items"]]) for h in reversed(self.history)]

    def is_running(self) -> bool:
        with self.lock:
            return self.state == "running"

    def _record(self) -> None:
        """Anota (o actualiza) la descarga actual en el historial. Requiere el lock."""
        if self.job == 0:
            return
        entry = {
            "job": self.job,
            "url": self.url,
            "mode": self.mode,
            "playlist": self.playlist,
            "state": self.state,
            "message": self.message,
            "title": self.file or self.url,
            "items": [{"title": i["title"], "state": i["state"]} for i in self.items],
            "finished_at": int(time.time()),
        }
        if self.history and self.history[-1]["job"] == self.job:
            self.history[-1] = entry
        else:
            self.history.append(entry)
            del self.history[:-MAX_HISTORY]

    def try_start(
        self, playlist: bool = False, mode: str = "video", url: str = ""
    ) -> tuple[bool, Path | None]:
        """Reserva la descarga. Devuelve (ok, directorio anterior sin recoger)."""
        with self.lock:
            if self.state == "running":
                return False, None
            stale = self.root
            self.state, self.message, self.file, self.progress = "running", None, None, 0
            self.playlist, self.items, self.mode, self.url = playlist, [], mode, url
            self.job += 1
            self.path, self.item_paths, self.item_urls, self.root = None, {}, [], None
            return True, stale

    def set_progress(self, pct: float, i: int | None = None) -> None:
        """Avance de un video (i) o del video suelto (None). Nunca retrocede."""
        with self.lock:
            value = int(pct)
            if i is None:
                self.progress = max(self.progress or 0, value)
            else:
                self.items[i]["progress"] = max(self.items[i]["progress"], value)

    def try_retry(self, i: int) -> tuple[str, str | None, str, Path | None]:
        """Reserva el reintento de un video con error de la lista.

        Devuelve (resultado, url, modo, raíz); resultado: "ok", "missing" o "busy".
        """
        with self.lock:
            if not self.playlist or not 0 <= i < len(self.items):
                return "missing", None, self.mode, None
            if self.state == "running" or self.items[i]["state"] != "error" or self.root is None:
                return "busy", None, self.mode, None
            self.state, self.message = "running", None
            self.items[i].update(state="pending", message=None, progress=0)
            return "ok", self.item_urls[i], self.mode, self.root

    def set_root(self, root: Path) -> None:
        with self.lock:
            self.root = root

    def finish(
        self,
        state: str,
        message: str | None = None,
        file: str | None = None,
        path: Path | None = None,
    ) -> None:
        with self.lock:
            self.state, self.message, self.file, self.path = state, message, file, path  # type: ignore[assignment]
            if state == "done" and not self.playlist:
                self.progress = 100
            self._record()

    def take_file(self) -> Path | None:
        """Entrega la ruta del video suelto una sola vez y vuelve a reposo."""
        with self.lock:
            path = self.path
            if path is not None:
                self.state, self.message, self.file, self.path = "idle", None, None, None
                self.root = None
            return path

    def set_items(self, entries: list[downloader.PlaylistEntry]) -> None:
        with self.lock:
            self.items = [
                {"title": e.title, "state": "pending", "message": None, "progress": 0}
                for e in entries
            ]
            self.item_urls = [e.url for e in entries]

    def update_item(
        self, i: int, state: str, message: str | None = None, path: Path | None = None
    ) -> None:
        with self.lock:
            item = self.items[i]
            item["state"], item["message"] = state, message
            if state == "running":
                item["progress"] = 0
            elif state == "done":
                item["progress"] = 100
            if path is not None:
                self.item_paths[i] = path

    def summary(self) -> tuple[int, int]:
        with self.lock:
            return sum(it["state"] == "done" for it in self.items), len(self.items)

    def item_file(self, i: int) -> Path | None:
        with self.lock:
            return self.item_paths.get(i)


def _run(state: DownloadState, url: str, mode: str, dest: Path) -> None:
    try:
        result = Path(
            downloader.download(url, mode, dest, on_progress=state.set_progress)  # type: ignore[arg-type]
        )
    except SilentDownloadError as exc:
        shutil.rmtree(dest, ignore_errors=True)
        state.finish("error", message=str(exc))
    except Exception:  # noqa: BLE001 - nunca exponer trazas al cliente
        log.exception("Fallo inesperado en la descarga")
        shutil.rmtree(dest, ignore_errors=True)
        state.finish("error", message=GENERIC_ERROR)
    else:
        state.finish("done", file=result.name, path=result)


def _run_playlist(state: DownloadState, url: str, mode: str, root: Path) -> None:
    try:
        entries = downloader.list_playlist(url, MAX_PLAYLIST)
        state.set_items(entries)
        for i, entry in enumerate(entries):
            _download_item(state, i, entry.url, mode, root)
    except SilentDownloadError as exc:
        shutil.rmtree(root, ignore_errors=True)
        state.finish("error", message=str(exc))
        return
    except Exception:  # noqa: BLE001
        log.exception("Fallo inesperado en la lista de reproducción")
        shutil.rmtree(root, ignore_errors=True)
        state.finish("error", message=GENERIC_ERROR)
        return
    _finish_playlist(state)


def _download_item(state: DownloadState, i: int, url: str, mode: str, root: Path) -> None:
    """Descarga un video de la lista y anota su resultado; nunca lanza."""
    state.update_item(i, "running")
    dest = root / str(i)
    shutil.rmtree(dest, ignore_errors=True)  # restos de un intento anterior
    dest.mkdir()
    try:
        result = Path(
            downloader.download(
                url, mode, dest, on_progress=lambda pct: state.set_progress(pct, i)  # type: ignore[arg-type]
            )
        )
    except SilentDownloadError as exc:
        state.update_item(i, "error", message=str(exc))
    except Exception:  # noqa: BLE001 - nunca exponer trazas al cliente
        log.exception("Fallo inesperado en el video %d de la lista", i)
        state.update_item(i, "error", message=GENERIC_ERROR)
    else:
        state.update_item(i, "done", path=result)


def _finish_playlist(state: DownloadState) -> None:
    ok, total = state.summary()
    if ok == 0:
        state.finish("error", message="No se pudo descargar ningún video de la lista.")
    else:
        state.finish("done", message=f"Lista completada: {ok} de {total} videos descargados.")


def _retry_item(state: DownloadState, i: int, url: str, mode: str, root: Path) -> None:
    try:
        _download_item(state, i, url, mode, root)
    finally:
        _finish_playlist(state)


class Sessions:
    """Una DownloadState por sesión de navegador (cookie), con tope y expulsión LRU."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self._by_id: OrderedDict[str, DownloadState] = OrderedDict()

    def get(self, sid: str | None) -> tuple[str, DownloadState]:
        evicted: list[Path] = []
        with self.lock:
            if sid is not None and sid in self._by_id:
                self._by_id.move_to_end(sid)
                return sid, self._by_id[sid]
            sid = secrets.token_urlsafe(24)  # nunca se reutiliza un id que mande el cliente
            state = self._by_id[sid] = DownloadState()
            for old in list(self._by_id):
                if len(self._by_id) <= MAX_SESSIONS:
                    break
                candidate = self._by_id[old]
                if old != sid and not candidate.is_running():
                    del self._by_id[old]
                    if candidate.root is not None:
                        evicted.append(candidate.root)
        for root in evicted:
            shutil.rmtree(root, ignore_errors=True)
        return sid, state

    def running(self) -> int:
        with self.lock:
            states = list(self._by_id.values())
        return sum(s.is_running() for s in states)


def create_app() -> FastAPI:
    app = FastAPI(title="Silent Download", docs_url=None, redoc_url=None, openapi_url=None)
    sessions = Sessions()
    start_lock = threading.Lock()  # hace atómico "comprobar el tope global + reservar"

    @app.middleware("http")
    async def session_middleware(request: Request, call_next):
        if request.url.path in NO_SESSION_PATHS:
            return await call_next(request)
        sid, request.state.dl = sessions.get(request.cookies.get(SESSION_COOKIE))
        response = await call_next(request)
        response.set_cookie(SESSION_COOKIE, sid, httponly=True, samesite="lax")
        return response

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return PAGE

    @app.get("/theme.css")
    def theme_css() -> Response:
        return Response(THEME_CSS, media_type="text/css")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/status")
    def status(request: Request) -> dict:
        return request.state.dl.snapshot()

    @app.get("/api/history")
    def history(request: Request) -> list[dict]:
        return request.state.dl.history_snapshot()

    @app.post("/api/downloads", status_code=202)
    def create_download(req: DownloadRequest, request: Request) -> JSONResponse:
        state: DownloadState = request.state.dl
        raw_url = req.url.strip()
        try:
            if not raw_url:
                raise InvalidURLError("La URL es obligatoria.")
            url = validate_playlist_url(raw_url) if req.playlist else validate_url(raw_url)
        except SilentDownloadError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=422)
        with start_lock:
            if state.is_running():
                return JSONResponse(
                    {"detail": "Hay una descarga en curso, inténtalo de nuevo al terminar."},
                    status_code=409,
                )
            if sessions.running() >= MAX_CONCURRENT:
                return JSONResponse(
                    {"detail": "El servidor está ocupado con otras descargas, inténtalo en unos minutos."},
                    status_code=409,
                )
            started, stale = state.try_start(req.playlist, req.mode, raw_url)
        if not started:  # no debería ocurrir: solo esta sesión puede iniciar la suya
            return JSONResponse({"detail": "Hay una descarga en curso."}, status_code=409)
        if stale is not None:  # archivos anteriores que nadie recogió
            shutil.rmtree(stale, ignore_errors=True)
        dest = Path(tempfile.mkdtemp(prefix="silent-download-"))
        state.set_root(dest)
        target = _run_playlist if req.playlist else _run
        threading.Thread(target=target, args=(state, url, req.mode, dest), daemon=True).start()
        return JSONResponse({"state": "running"}, status_code=202)

    @app.post("/api/downloads/{index}/retry", status_code=202)
    def retry_item(index: int, request: Request) -> JSONResponse:
        state: DownloadState = request.state.dl
        result, url, mode, root = state.try_retry(index)
        if result == "missing":
            return JSONResponse({"detail": "Ese video no existe en la lista."}, status_code=404)
        if result == "busy" or url is None or root is None:
            return JSONResponse(
                {"detail": "No se puede reintentar ahora: hay una descarga en curso o el video no falló."},
                status_code=409,
            )
        threading.Thread(target=_retry_item, args=(state, index, url, mode, root), daemon=True).start()
        return JSONResponse({"state": "running"}, status_code=202)

    @app.get("/api/file")
    def get_file(request: Request):
        path = request.state.dl.take_file()
        if path is None or not path.is_file():
            return JSONResponse({"detail": "No hay ningún archivo listo para descargar."}, status_code=404)
        return FileResponse(
            path,
            filename=path.name,
            background=BackgroundTask(shutil.rmtree, path.parent, ignore_errors=True),
        )

    @app.get("/api/file/{index}")
    def get_item_file(index: int, request: Request):
        path = request.state.dl.item_file(index)
        if path is None or not path.is_file():
            return JSONResponse({"detail": "Ese archivo no está disponible."}, status_code=404)
        return FileResponse(path, filename=path.name)

    return app


app = create_app()


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host=host, port=port)
