"""Interfaz web de Silent Download (FastAPI).

Solo recoge entradas y presenta resultados: la lógica vive en config, validators,
downloader y errors. No tiene autenticación ni ofrece descarga de archivos al navegador.
"""

import logging
import os
import threading
from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from silent_download import downloader
from silent_download.config import resolve_output_dir, resolve_subdir
from silent_download.errors import InvalidURLError, SilentDownloadError
from silent_download.validators import validate_url

log = logging.getLogger("silent_download.web")

GENERIC_ERROR = "Error inesperado durante la descarga. Revisa los registros del servidor."

PAGE = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Silent Download</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 34rem; margin: 2rem auto; padding: 0 1rem; }
  label { display: block; margin-top: 1rem; font-weight: 600; }
  input[type=text], select { width: 100%; padding: .5rem; box-sizing: border-box; }
  button { margin-top: 1.5rem; padding: .6rem 1.2rem; }
  #status { margin-top: 1.5rem; padding: .8rem; border-radius: .4rem; display: none; }
  .running { background: #fff7d6; } .done { background: #dff5e1; } .error { background: #fde0e0; }
  small, .legal { color: #555; }
</style>
</head>
<body>
<h1>Silent Download</h1>
<form id="form">
  <label for="url">URL de YouTube</label>
  <input type="text" id="url" name="url" placeholder="https://youtu.be/..." autocomplete="off">
  <label for="mode">Tipo</label>
  <select id="mode" name="mode">
    <option value="video">Video (MP4)</option>
    <option value="audio">Audio (MP3)</option>
  </select>
  <label for="folder">Carpeta de destino (opcional)</label>
  <input type="text" id="folder" name="folder" placeholder="p. ej. musica/rock" autocomplete="off">
  <small>Relativa a la carpeta de descargas del servidor. Vacío = carpeta por defecto.</small>
  <button type="submit" id="submit">Descargar</button>
</form>
<div id="status" role="status" aria-live="polite"></div>
<p class="legal">Usa la herramienta solo con contenido propio o que tengas derecho a descargar,
y respeta los términos de servicio de YouTube. Los archivos se guardan en el servidor.</p>
<script>
const form = document.getElementById("form");
const box = document.getElementById("status");
const submit = document.getElementById("submit");
let timer = null;

function show(kind, text) {
  box.className = kind;
  box.textContent = text;
  box.style.display = "block";
}

function render(s) {
  if (s.state === "running") { show("running", "Descargando… esto puede tardar unos minutos."); submit.disabled = true; }
  else if (s.state === "done") { show("done", "Descarga completada: " + s.file); submit.disabled = false; stop(); }
  else if (s.state === "error") { show("error", s.message); submit.disabled = false; stop(); }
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
    folder: document.getElementById("folder").value,
  };
  try {
    const resp = await fetch("/api/downloads", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (resp.status === 202) { show("running", "Descargando… esto puede tardar unos minutos."); submit.disabled = true; start(); return; }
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
    folder: str | None = None


class DownloadState:
    """Estado en memoria de la única descarga activa."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: Literal["idle", "running", "done", "error"] = "idle"
        self.message: str | None = None
        self.file: str | None = None

    def snapshot(self) -> dict:
        with self.lock:
            return {"state": self.state, "message": self.message, "file": self.file}

    def try_start(self) -> bool:
        with self.lock:
            if self.state == "running":
                return False
            self.state, self.message, self.file = "running", None, None
            return True

    def finish(self, state: str, message: str | None = None, file: str | None = None) -> None:
        with self.lock:
            self.state, self.message, self.file = state, message, file  # type: ignore[assignment]


def _run(state: DownloadState, url: str, mode: str, dest: Path) -> None:
    try:
        result = downloader.download(url, mode, dest)  # type: ignore[arg-type]
    except SilentDownloadError as exc:
        state.finish("error", message=str(exc))
    except Exception:  # noqa: BLE001 - nunca exponer trazas al cliente
        log.exception("Fallo inesperado en la descarga")
        state.finish("error", message=GENERIC_ERROR)
    else:
        state.finish("done", file=Path(result).name)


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
            url = validate_url(raw_url)
            dest = resolve_subdir(resolve_output_dir(None), req.folder)
        except SilentDownloadError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=422)
        if not state.try_start():
            return JSONResponse(
                {"detail": "Hay una descarga en curso, inténtalo de nuevo al terminar."},
                status_code=409,
            )
        threading.Thread(target=_run, args=(state, url, req.mode, dest), daemon=True).start()
        return JSONResponse({"state": "running"}, status_code=202)

    return app


app = create_app()


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host=host, port=port)
