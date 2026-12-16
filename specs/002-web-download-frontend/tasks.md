---

description: "Task list for interfaz web de descargas"
---

# Tasks: Interfaz web para solicitar descargas

**Input**: `/specs/002-web-download-frontend/` (plan.md, spec.md, research.md, data-model.md, contracts/api.md, quickstart.md)

**Tests**: obligatorios (constitución, principio II): se escriben antes y se ven fallar.

## Phase 1: Setup

- [X] T001 Añadir a `pyproject.toml` el extra `web = ["fastapi>=0.110", "uvicorn>=0.29"]`, `httpx` al extra `dev` y el script `silent-download-web = "silent_download.web:main"`

## Phase 2: Foundational

- [X] T002 Escribir en `tests/test_config.py` pruebas (fallan primero) de `resolve_subdir(base, folder)`: relativa válida, absoluta dentro de la base, `..` rechazada, absoluta externa rechazada, vacía/`None` devuelve la base
- [X] T003 Implementar `resolve_subdir` en `src/silent_download/config.py` (lanza `InvalidPathError`; crea la carpeta; valida con `validate_writable_dir`)

## Phase 3: User Story 1 - Solicitar una descarga desde el navegador (P1) 🎯 MVP

**Independent Test**: `tests/test_web.py` con yt-dlp/downloader mockeado.

- [X] T004 [US1] Escribir en `tests/test_web.py` pruebas (fallan primero): `GET /` devuelve el formulario; `GET /health`; `POST /api/downloads` válido → 202 y estado `done` con el nombre del archivo (sin ruta); segunda solicitud con una activa → 409; `GET /api/status` inicial `idle`; no existen rutas de descarga de archivos
- [X] T005 [US1] Implementar `src/silent_download/web.py`: app FastAPI, estado en memoria con `Lock`, hilo de descarga que llama a `downloader.download`, `GET /`, `GET /health`, `GET /api/status`, `POST /api/downloads` y `main()` (uvicorn, host `0.0.0.0`, puerto de `PORT`)
- [X] T006 [US1] Añadir la página HTML en `web.py` (formulario URL/tipo/carpeta, `fetch` y sondeo de `/api/status` cada 2 s, bloqueo del botón mientras hay descarga, estados en español)

## Phase 4: User Story 2 - Entender los errores (P2)

- [X] T007 [US2] Escribir en `tests/test_web.py` pruebas (fallan primero): URL vacía → 422 con mensaje; URL no de YouTube → 422; carpeta sin permiso → 422; fallo de descarga → estado `error` con mensaje sin traza; excepción inesperada → mensaje genérico
- [X] T008 [US2] Completar el manejo de errores en `web.py` (`SilentDownloadError` → 422/estado `error`; otras excepciones → mensaje genérico; sin trazas al cliente)

## Phase 5: User Story 3 - Carpeta de destino (P3)

- [X] T009 [US3] Escribir en `tests/test_web.py` pruebas (fallan primero): sin carpeta usa `SILENT_DOWNLOAD_DIR`; carpeta relativa se crea dentro de la base; `../x` y absoluta externa → 422
- [X] T010 [US3] Conectar `resolve_subdir` en `web.py` para la carpeta opcional (base = `resolve_output_dir(None)`)

## Phase 6: User Story 4 - Despliegue en Coolify (P4)

- [X] T011 [US4] Actualizar `Dockerfile`: instalar `.[web]`, `ENV PORT=8000`, `EXPOSE 8000`, `HEALTHCHECK` contra `/health` con Python, y `CMD ["silent-download-web"]` (reemplaza `sleep infinity`)
- [X] T012 [US4] Actualizar `.dockerignore` si hace falta y la sección de Coolify del README: interfaz web, puerto 8000, advertencia de acceso sin protección, uso de la CLI desde la terminal, mantener el aviso de uso legítimo (FR-012)
- [X] T013 [US4] Actualizar `specs/001-dockerfile-coolify-deploy` o dejar nota en el README: el contenedor ya no usa `sleep infinity` ni "sin puertos" (supersede la regla de la 001)

## Phase 7: Polish

- [X] T014 Ejecutar `pytest` completo y probar el servidor en local con `silent-download-web` y `curl`
- [X] T015 Ejecutar `graphify update .`

## Dependencies

T001 → T002 → T003 → T004 → T005 → T006 → T007 → T008 → T009 → T010 → T011 → T012 → T013 → T014 → T015. La validación con Docker (build, health) no se puede ejecutar en este sandbox (sin Docker); se documenta en `quickstart.md`.

## Implementation Strategy

MVP = US1. Test-first en cada historia. La web y la CLI comparten módulos; la CLI no cambia.
