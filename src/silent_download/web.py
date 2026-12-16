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
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from silent_download import downloader
from silent_download.errors import InvalidURLError, SilentDownloadError
from silent_download.validators import validate_playlist_url, validate_url

log = logging.getLogger("silent_download.web")

MAX_PLAYLIST = 100

GENERIC_ERROR = "Error inesperado durante la descarga. Revisa los registros del servidor."

PAGE = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Silent Download</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 40rem; margin: 2rem auto; padding: 0 1rem; }
  label { display: block; margin-top: 1rem; font-weight: 600; }
  label.check { font-weight: normal; }
  input[type=text], select { width: 100%; padding: .5rem; box-sizing: border-box; }
  button { margin-top: 1.5rem; padding: .6rem 1.2rem; }
  #status { margin-top: 1.5rem; padding: .8rem; border-radius: .4rem; display: none; }
  .running { background: #fff7d6; } .done { background: #dff5e1; } .error { background: #fde0e0; }
  small, .legal { color: #555; }
  #items { list-style: none; padding: 0; margin: 1rem 0 0; }
  #items li { display: flex; gap: .6rem; align-items: baseline; padding: .4rem 0; border-bottom: 1px solid #eee; }
  #items .t { flex: 1; overflow-wrap: anywhere; }
  .st-pending { color: #666; } .st-running { color: #7a5c00; } .st-done { color: #1d7a2f; } .st-error { color: #b00020; }
</style>
</head>
<body>
<h1>Silent Download</h1>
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
<ul id="items"></ul>
<p class="legal">Usa la herramienta solo con contenido propio o que tengas derecho a descargar,
y respeta los términos de servicio de YouTube. Los archivos se descargan en tu equipo.</p>
<script>
const form = document.getElementById("form");
const box = document.getElementById("status");
const submit = document.getElementById("submit");
const LABELS = { pending: "En espera", running: "Descargando…", done: "Listo", error: "Error" };
const saved = new Set();
let timer = null;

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

function renderItems(items) {
  const ul = document.getElementById("items");
  ul.replaceChildren();
  items.forEach((it, i) => {
    const li = document.createElement("li");
    const t = document.createElement("span");
    t.className = "t";
    t.textContent = (i + 1) + ". " + it.title;
    const st = document.createElement("span");
    st.className = "st-" + it.state;
    st.textContent = it.state === "error" && it.message ? "Error: " + it.message : LABELS[it.state];
    li.append(t, st);
    if (it.state === "done") {
      const a = document.createElement("a");
      a.href = "/api/file/" + i;
      a.download = "";
      a.textContent = "Guardar";
      li.append(a);
      if (!saved.has(i)) { saved.add(i); save(a.href); }
    }
    ul.append(li);
  });
}

function render(s) {
  const items = s.items || [];
  renderItems(items);
  if (s.state === "running") {
    show("running", s.playlist && !items.length
      ? "Leyendo la lista de reproducción…"
      : "Descargando… esto puede tardar unos minutos.");
    submit.disabled = true;
  } else if (s.state === "done") {
    show("done", s.playlist ? s.message : "Descarga completada: " + s.file);
    submit.disabled = false; stop();
    if (!s.playlist && s.file) { save("/api/file"); }
  } else if (s.state === "error") { show("error", s.message); submit.disabled = false; stop(); }
  else { submit.disabled = false; }
}

function stop() { if (timer) { clearInterval(timer); timer = null; } }

async function poll() {
  try { render(await (await fetch("/api/status")).json()); }
  catch (e) { show("error", "No se pudo consultar el estado del servidor."); stop(); }
}

function start() { if (!timer) { timer = setInterval(poll, 2000); } }

form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const body = {
    url: document.getElementById("url").value,
    mode: document.getElementById("mode").value,
    playlist: document.getElementById("playlist").checked,
  };
  try {
    const resp = await fetch("/api/downloads", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (resp.status === 202) {
      saved.clear();
      show("running", "Descargando… esto puede tardar unos minutos.");
      submit.disabled = true; start(); return;
    }
    const data = await resp.json();
    show("error", typeof data.detail === "string" ? data.detail : "Datos no válidos. Revisa el formulario.");
    if (resp.status === 409) { start(); }
  } catch (e) { show("error", "No se pudo contactar con el servidor."); }
});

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
        self.playlist = False
        self.items: list[dict] = []
        # privado: nunca se expone al cliente
        self.path: Path | None = None
        self.item_paths: dict[int, Path] = {}
        self.root: Path | None = None

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "state": self.state,
                "message": self.message,
                "file": self.file,
                "playlist": self.playlist,
                "items": [dict(it) for it in self.items],
            }

    def try_start(self, playlist: bool = False) -> tuple[bool, Path | None]:
        """Reserva la descarga. Devuelve (ok, directorio anterior sin recoger)."""
        with self.lock:
            if self.state == "running":
                return False, None
            stale = self.root
            self.state, self.message, self.file = "running", None, None
            self.playlist, self.items = playlist, []
            self.path, self.item_paths, self.root = None, {}, None
            return True, stale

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
            if state == "error":
                self.root = None  # quien llama ya borró el directorio

    def take_file(self) -> Path | None:
        """Entrega la ruta del video suelto una sola vez y vuelve a reposo."""
        with self.lock:
            path = self.path
            if path is not None:
                self.state, self.message, self.file, self.path = "idle", None, None, None
                self.root = None
            return path

    def set_items(self, titles: list[str]) -> None:
        with self.lock:
            self.items = [{"title": t, "state": "pending", "message": None} for t in titles]

    def update_item(
        self, i: int, state: str, message: str | None = None, path: Path | None = None
    ) -> None:
        with self.lock:
            self.items[i]["state"], self.items[i]["message"] = state, message
            if path is not None:
                self.item_paths[i] = path

    def item_file(self, i: int) -> Path | None:
        with self.lock:
            return self.item_paths.get(i)


def _run(state: DownloadState, url: str, mode: str, dest: Path) -> None:
    try:
        result = Path(downloader.download(url, mode, dest))  # type: ignore[arg-type]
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
    ok = total = 0
    try:
        entries = downloader.list_playlist(url, MAX_PLAYLIST)
        total = len(entries)
        state.set_items([e.title for e in entries])
        for i, entry in enumerate(entries):
            state.update_item(i, "running")
            dest = root / str(i)
            dest.mkdir()
            try:
                result = Path(downloader.download(entry.url, mode, dest))  # type: ignore[arg-type]
            except SilentDownloadError as exc:
                state.update_item(i, "error", message=str(exc))
            except Exception:  # noqa: BLE001 - nunca exponer trazas al cliente
                log.exception("Fallo inesperado en el video %s", entry.id)
                state.update_item(i, "error", message=GENERIC_ERROR)
            else:
                ok += 1
                state.update_item(i, "done", path=result)
    except SilentDownloadError as exc:
        shutil.rmtree(root, ignore_errors=True)
        state.finish("error", message=str(exc))
        return
    except Exception:  # noqa: BLE001
        log.exception("Fallo inesperado en la lista de reproducción")
        shutil.rmtree(root, ignore_errors=True)
        state.finish("error", message=GENERIC_ERROR)
        return
    if ok == 0:
        shutil.rmtree(root, ignore_errors=True)
        state.finish("error", message="No se pudo descargar ningún video de la lista.")
    else:
        state.finish("done", message=f"Lista completada: {ok} de {total} videos descargados.")


def create_app() -> FastAPI:
    app = FastAPI(title="Silent Download", docs_url=None, redoc_url=None, openapi_url=None)
    state = DownloadState()

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return PAGE

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/status")
    def status() -> dict:
        return state.snapshot()

    @app.post("/api/downloads", status_code=202)
    def create_download(req: DownloadRequest) -> JSONResponse:
        raw_url = req.url.strip()
        try:
            if not raw_url:
                raise InvalidURLError("La URL es obligatoria.")
            url = validate_playlist_url(raw_url) if req.playlist else validate_url(raw_url)
        except SilentDownloadError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=422)
        started, stale = state.try_start(req.playlist)
        if not started:
            return JSONResponse(
                {"detail": "Hay una descarga en curso, inténtalo de nuevo al terminar."},
                status_code=409,
            )
        if stale is not None:  # archivos anteriores que nadie recogió
            shutil.rmtree(stale, ignore_errors=True)
        dest = Path(tempfile.mkdtemp(prefix="silent-download-"))
        state.set_root(dest)
        target = _run_playlist if req.playlist else _run
        threading.Thread(target=target, args=(state, url, req.mode, dest), daemon=True).start()
        return JSONResponse({"state": "running"}, status_code=202)

    @app.get("/api/file")
    def get_file():
        path = state.take_file()
        if path is None or not path.is_file():
            return JSONResponse({"detail": "No hay ningún archivo listo para descargar."}, status_code=404)
        return FileResponse(
            path,
            filename=path.name,
            background=BackgroundTask(shutil.rmtree, path.parent, ignore_errors=True),
        )

    @app.get("/api/file/{index}")
    def get_item_file(index: int):
        path = state.item_file(index)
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
