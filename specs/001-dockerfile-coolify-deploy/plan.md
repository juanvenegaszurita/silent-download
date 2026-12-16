# Implementation Plan: Despliegue en contenedor para Coolify

**Branch**: `001-dockerfile-coolify-deploy` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/001-dockerfile-coolify-deploy/spec.md`

## Summary

Añadir un `Dockerfile` (y `.dockerignore`) que construya una imagen con la CLI, `yt-dlp` y ffmpeg,
ejecutada sin root y que permanece en ejecución para usar la CLI desde la terminal de Coolify.
Las descargas van a `/downloads` (`SILENT_DOWNLOAD_DIR`), pensado para un volumen persistente.
No se añade `docker-compose.yml` (ver [research.md](research.md)). El README documenta el despliegue.

Nota: la pregunta de `/speckit-clarify` quedó sin respuesta; se asume la opción recomendada A
(terminal en el contenedor, sin API web ni tareas programadas).

## Technical Context

**Language/Version**: Python 3.11+ (imagen base `python:3.12-slim`)

**Primary Dependencies**: yt-dlp (`>=2024.12.0,<2027`), ffmpeg del sistema

**Storage**: archivos en volumen persistente montado en `/downloads`

**Testing**: pytest existente (sin cambios); validación de imagen con `docker build` y `docker run` (ver [quickstart.md](quickstart.md))

**Target Platform**: Linux, contenedor Docker desplegado con Coolify (build pack Dockerfile)

**Project Type**: CLI (empaquetada en contenedor)

**Performance Goals**: construcción < 5 min en un servidor típico; arranque < 10 s

**Constraints**: usuario no root; sin puertos expuestos; sin secretos en la imagen

**Scale/Scope**: una instancia, un operador

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principio | Estado |
|-----------|--------|
| I. CLI de texto simple | Pasa: no se modifica el código de la CLI |
| II. Test-First | Pasa: sin código Python nuevo; la imagen se valida con los escenarios de quickstart, que se escriben antes del Dockerfile |
| III. Validación y errores claros | Pasa: se reutiliza `validate_writable_dir` ante volúmenes no escribibles |
| IV. Contrato de destino estable | Pasa: se usa `SILENT_DOWNLOAD_DIR`, sin cambiar la precedencia |
| V. Simplicidad y uso legítimo | Pasa: un solo Dockerfile, sin compose; el README mantiene el aviso legal |
| Restricciones (ffmpeg, sin shell, sin credenciales) | Pasa |

Re-evaluación tras el diseño: sin violaciones.

## Project Structure

### Documentation (this feature)

```text
specs/001-dockerfile-coolify-deploy/
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   └── container-contract.md
└── tasks.md             # lo crea /speckit-tasks
```

### Source Code (repository root)

```text
Dockerfile               # nuevo
.dockerignore            # nuevo
README.md                # sección "Despliegue en Coolify"
src/silent_download/     # sin cambios
tests/                   # sin cambios
```

**Structure Decision**: proyecto único existente; solo se añaden archivos de contenedor en la raíz.

## Complexity Tracking

Sin violaciones que justificar.
