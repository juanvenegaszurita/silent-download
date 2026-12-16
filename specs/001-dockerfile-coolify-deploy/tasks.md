---

description: "Task list for despliegue en contenedor para Coolify"
---

# Tasks: Despliegue en contenedor para Coolify

**Input**: Design documents from `/specs/001-dockerfile-coolify-deploy/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/container-contract.md, quickstart.md

**Tests**: No hay pruebas unitarias nuevas (no se cambia código Python). La validación son los escenarios de `quickstart.md` ejecutados con Docker.

**Format**: `- [ ] [ID] [P?] [Story] Descripción con ruta`

## Phase 1: Setup

- [X] T001 [P] Crear `.dockerignore` en la raíz excluyendo `.git`, `.venv`, `__pycache__`, `*.egg-info`, `.pytest_cache`, `graphify-out`, `specs`, `.specify`, `.claude`, `.env*` y archivos de configuración de shell/IDE (FR-007)

## Phase 2: Foundational

- [X] T002 Crear `Dockerfile` en la raíz con base `python:3.12-slim`, instalación de `ffmpeg` con `apt-get install --no-install-recommends` y limpieza de listas de apt (research.md: Imagen base)
- [X] T003 Completar `Dockerfile`: copiar `pyproject.toml`, `README.md` y `src/`, e instalar con `pip install --no-cache-dir .` para dejar `silent-download` en el PATH (research.md: Construcción)

**Checkpoint**: `docker build -t silent-download .` termina sin errores.

## Phase 3: User Story 1 - Desplegar la herramienta en Coolify (Priority: P1) 🎯 MVP

**Goal**: la imagen se construye y el servicio queda en ejecución con la CLI y ffmpeg disponibles.

**Independent Test**: escenarios 1–4 y 7 de `quickstart.md`.

- [X] T004 [US1] En `Dockerfile`, crear el usuario `app` (UID 1000) y terminar con `USER app` (FR-006, contracts/container-contract.md: Usuario)
- [X] T005 [US1] En `Dockerfile`, definir `CMD ["sleep", "infinity"]` y no declarar `EXPOSE` (FR-003, FR-010)
- [ ] T006 [US1] Validar los escenarios 1–4 y 7 de `specs/001-dockerfile-coolify-deploy/quickstart.md`: construcción, contenedor en ejecución, `silent-download --help`, `ffmpeg -version`, `id -u` = 1000 y sin puertos expuestos

**Checkpoint**: US1 funcional y desplegable.

## Phase 4: User Story 2 - Descargar y conservar contenido (Priority: P2)

**Goal**: las descargas van a una carpeta persistente.

**Independent Test**: escenario 5 de `quickstart.md`.

- [X] T007 [US2] En `Dockerfile`, crear `/downloads` con propietario `app` antes de `USER app` y definir `ENV SILENT_DOWNLOAD_DIR=/downloads` (FR-004, FR-005; data-model.md: Carpeta de descargas). No declarar `VOLUME`
- [ ] T008 [US2] Validar el escenario 5 de `specs/001-dockerfile-coolify-deploy/quickstart.md`: un archivo en `/downloads` sobrevive a recrear el contenedor con el mismo volumen

## Phase 5: User Story 3 - Configurar sin modificar código (Priority: P3)

**Goal**: la carpeta de destino se cambia con `SILENT_DOWNLOAD_DIR`.

**Independent Test**: escenario 6 de `quickstart.md`.

- [ ] T009 [US3] Validar el escenario 6 de `specs/001-dockerfile-coolify-deploy/quickstart.md`: con `-e SILENT_DOWNLOAD_DIR=/tmp/o` la CLI usa esa carpeta, y con `--output` esta prevalece (Principio IV)

## Phase 6: Polish & Cross-Cutting

- [X] T010 Añadir en `README.md` la sección "Despliegue en Coolify": build pack Dockerfile, almacenamiento persistente en `/downloads`, variable `SILENT_DOWNLOAD_DIR`, uso de la terminal para ejecutar `silent-download`, y mantener el aviso de uso legítimo (FR-009)
- [ ] T011 Ejecutar `pytest` para confirmar que no hay regresiones (constitución: Flujo de Desarrollo)
- [ ] T012 Ejecutar `graphify update .` tras los cambios (CLAUDE.md)

## Dependencies & Execution Order

- Phase 1 y Phase 2 no tienen dependencia entre sí en archivos distintos: T001 es paralelo; T002 → T003 en el mismo `Dockerfile`.
- US1 (T004–T006) depende de Phase 2. US2 (T007–T008) y US3 (T009) dependen de T002–T003; T004, T005 y T007 editan el mismo `Dockerfile`, por lo que van en secuencia.
- T008 y T009 pueden ejecutarse en paralelo tras T007.
- Phase 6 al final; T010 puede hacerse en paralelo con T008–T009.

## Parallel Example

```text
T001 (.dockerignore)  ||  T002 → T003 (Dockerfile)
T008 (persistencia)   ||  T009 (variable)   ||  T010 (README)
```

## Implementation Strategy

- **MVP**: Phase 1 + 2 + US1 (T001–T006): imagen que construye y arranca en Coolify.
- Luego US2 (persistencia), US3 (configuración) y Polish.
- Un docker compose NO se crea (research.md: ¿Docker Compose?).
