# Implementation Plan: Interfaz web para solicitar descargas

**Branch**: `002-web-download-frontend` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

## Summary

Añadir `silent_download/web.py` (FastAPI) con una página HTML única (JS mínimo en línea, sin build)
y una API JSON pequeña. La web reutiliza `validators`, `config`, `downloader` y `errors`.
Solo una descarga activa a la vez (estado en memoria). El `Dockerfile` pasa a arrancar el servidor
(uvicorn), expone el puerto 8000 y añade `HEALTHCHECK` sobre `/health`.

## Technical Context

**Language/Version**: Python 3.11+ (imagen `python:3.12-slim`)
**Primary Dependencies**: yt-dlp (existente); nuevos, solo en el extra `web`: `fastapi`, `uvicorn`
**Testing**: pytest + `fastapi.testclient` (httpx en el extra `dev`); yt-dlp mockeado
**Storage**: archivos en `/downloads`; estado de la descarga solo en memoria
**Target Platform**: Linux, contenedor en Coolify
**Project Type**: CLI + servicio web
**Constraints**: sin autenticación (constitución v1.1.0); sin descarga al navegador; una descarga a la vez
**Scale/Scope**: uno o pocos operadores de confianza

## Constitution Check

| Principio | Estado |
|-----------|--------|
| I. Interfaces delgadas | Pasa: `web.py` solo recoge y presenta; reutiliza los módulos compartidos |
| II. Test-First | Pasa: las pruebas de `web.py` y del nuevo helper de `config.py` se escriben antes |
| III. Validación y errores claros | Pasa: se usan `validators` y `SilentDownloadError`; sin trazas al cliente |
| IV. Contrato de destino | Pasa: sin carpeta se usa `resolve_output_dir`; la carpeta indicada debe quedar dentro de la base |
| V. Simplicidad | Pasa: dependencias nuevas solo en un extra; sin JS framework, sin base de datos |
| Restricciones web (sin auth, sin descarga al navegador, aviso en README) | Pasa |

## Project Structure

```text
specs/002-web-download-frontend/{plan,research,data-model,quickstart}.md, contracts/api.md, tasks.md
src/silent_download/
├── config.py     # + resolve_subdir(base, folder)
├── web.py        # nuevo: app FastAPI, estado de descarga, página HTML, main()
tests/
├── test_config.py   # + pruebas de resolve_subdir
└── test_web.py      # nuevo
pyproject.toml    # extra `web`, script `silent-download-web`
Dockerfile        # instala .[web], EXPOSE 8000, HEALTHCHECK, CMD del servidor
README.md         # sección interfaz web + advertencia
```

**Structure Decision**: proyecto único; un módulo nuevo y un helper en `config.py`.

## Complexity Tracking

Sin violaciones.
