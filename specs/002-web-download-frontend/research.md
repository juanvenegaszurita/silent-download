# Research: Interfaz web

- **Framework**: FastAPI + uvicorn (decidido con el usuario). Alternativas: Flask (sin tipado de entradas), Streamlit (más pesado, otro modelo).
- **Frontend**: una página con HTML y un `<script>` en línea con `fetch` (sin build). Alternativa descartada: formulario clásico con recarga, que no permite mostrar el progreso de una descarga larga.
- **Ejecución de la descarga**: hilo en segundo plano (`threading.Thread`), porque `yt_dlp` es bloqueante. El estado (`idle|running|done|error`) se guarda en un objeto protegido por `Lock`; la página lo consulta con `GET /api/status` cada 2 s.
- **Una descarga a la vez**: si `running`, `POST /api/downloads` responde 409 con mensaje claro (FR-007).
- **Carpeta de destino**: base = `resolve_output_dir(None)`. Si se indica carpeta, `resolve_subdir(base, folder)` la resuelve (relativa a la base o absoluta) y rechaza con `InvalidPathError` lo que salga de la base (`..`, enlaces simbólicos, absolutas externas).
- **Errores**: `SilentDownloadError` → 422 con `{"detail": mensaje}`; cualquier otra excepción en el hilo → estado `error` con mensaje genérico, sin traza.
- **Entradas**: JSON (`url`, `mode`, `folder`) validado con pydantic; evita `python-multipart`.
- **Dependencias**: extra `web` en `pyproject.toml`; el Dockerfile instala `.[web]`; la CLI sigue funcionando sin FastAPI.
- **Docker**: `EXPOSE 8000`, `HEALTHCHECK` con `python -c urllib` contra `/health` (sin instalar curl), `CMD ["silent-download-web"]`, host `0.0.0.0` y puerto desde `PORT` (por defecto 8000).
- **Sin autenticación**: según constitución; el README advierte.
