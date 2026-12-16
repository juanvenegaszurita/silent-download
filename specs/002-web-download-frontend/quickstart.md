# Quickstart: validación

1. Local: `pip install -e ".[web,dev]"`, `pytest` (pasa), `silent-download-web` y abrir `http://127.0.0.1:8000`.
2. Enviar una URL inválida: mensaje claro (US2). URL vacía: mensaje de URL obligatoria.
3. Con yt-dlp real (requiere red): enviar una URL válida con "audio": estado en curso → completado con el nombre del archivo (US1).
4. Carpeta `../x`: rechazada. Carpeta `musica`: se crea dentro de la base (US3).
5. Docker (requiere Docker): `docker build -t sd .`, `docker run -p 8000:8000 -v sd-data:/downloads sd`; `docker inspect --format '{{.State.Health.Status}}' <id>` pasa a `healthy` (US4).
6. La CLI sigue igual: `silent-download --help`.
