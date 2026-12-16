# Research: Despliegue en contenedor para Coolify

## Imagen base
- **Decision**: `python:3.12-slim` + `apt-get install ffmpeg --no-install-recommends`.
- **Rationale**: cumple Python 3.11+, es pequeña y ffmpeg es necesario para MP3 y para unir video/audio.
- **Alternatives**: Alpine (ffmpeg y wheels más frágiles); imagen de ffmpeg + Python (más compleja).

## Construcción
- **Decision**: instalar con `pip install .` en una sola etapa, sin caché de pip.
- **Rationale**: simple (principio V); el paquete es pequeño. Multi-etapa no aporta con ffmpeg a nivel de sistema.
- **Alternatives**: multi-etapa con venv (más complejidad sin beneficio claro).

## Mantener el contenedor en ejecución
- **Decision**: `CMD ["sleep", "infinity"]`.
- **Rationale**: la CLI termina tras cada descarga; Coolify marca como fallido un contenedor que sale. El operador usa la terminal de Coolify (opción A).
- **Alternatives**: tarea programada o API web (fuera de alcance).

## Usuario y persistencia
- **Decision**: usuario `app` (UID 1000) no root; `ENV SILENT_DOWNLOAD_DIR=/downloads`; `/downloads` creado y propiedad de `app`; `VOLUME` no se declara, el operador monta un volumen en Coolify.
- **Rationale**: FR-004, FR-005, FR-006. Un volumen nuevo hereda el propietario del directorio de la imagen; si no es escribible, `validate_writable_dir` da un error claro.
- **Alternatives**: `VOLUME` en el Dockerfile (crea volúmenes anónimos, confuso en Coolify).

## ¿Docker Compose?
- **Decision**: no se añade.
- **Rationale**: el build pack Dockerfile de Coolify permite configurar almacenamiento persistente y variables en su panel; un compose solo duplicaría esa configuración (FR-008, principio V).
- **Alternatives**: `docker-compose.yml` con volumen con nombre; se añadiría solo si el operador prefiere declararlo en el repositorio.

## Healthcheck y puertos
- **Decision**: sin `EXPOSE`. Sin healthcheck HTTP; opcionalmente `HEALTHCHECK` con `silent-download --help`.
- **Rationale**: FR-010; no hay servicio de red.
