# Quickstart: validación de la imagen

Requisitos: Docker. Escenarios (se verifican antes y después de crear el Dockerfile).

1. **Construcción** (US1): `docker build -t silent-download .` termina sin errores.
2. **Arranque** (US1): `docker run -d --name sd silent-download` y `docker ps` muestra el contenedor en ejecución.
3. **Binarios** (US1): `docker exec sd silent-download --help` y `docker exec sd ffmpeg -version` funcionan.
4. **Sin root** (FR-006): `docker exec sd id -u` devuelve `1000`.
5. **Persistencia** (US2): `docker run -d -v sd-data:/downloads --name sd2 silent-download`; `docker exec sd2 touch /downloads/x`; borrar y recrear con el mismo volumen; `x` sigue ahí.
6. **Variable** (US3): `docker run --rm -e SILENT_DOWNLOAD_DIR=/tmp/o silent-download silent-download --help` no falla; una descarga sin `--output` usa esa carpeta.
7. **Sin puertos**: `docker inspect sd` no lista puertos expuestos.
8. **Coolify**: crear recurso con build pack Dockerfile, añadir almacenamiento persistente en `/downloads`, desplegar y abrir la terminal.
