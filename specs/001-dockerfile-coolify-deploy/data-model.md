# Data Model: Despliegue en contenedor para Coolify

No hay datos persistentes propios de la aplicación; solo archivos descargados.

## Entidades

- **Imagen**: Python 3.12 + CLI `silent-download` + yt-dlp + ffmpeg. Usuario `app` (UID 1000).
- **Carpeta de descargas**: `/downloads`, propiedad de `app`. Contiene archivos MP4/MP3. Persiste solo si el operador monta un volumen.
- **Configuración**: variable `SILENT_DOWNLOAD_DIR` (por defecto `/downloads`).

## Estados
Contenedor: construyéndose → en ejecución (inactivo) → ejecutando descarga (proceso en la terminal) → en ejecución. Reinicio: los archivos del volumen se conservan.
