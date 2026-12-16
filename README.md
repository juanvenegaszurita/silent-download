# Silent Download

CLI que descarga video (MP4) o audio (MP3) de YouTube a partir de una URL.

> Úsalo solo para contenido propio o que tengas derecho a descargar. Respeta los términos de servicio de YouTube y los derechos de autor.

## Requisitos
- Python 3.11+
- [ffmpeg](https://ffmpeg.org/) en el PATH (necesario para MP3 y para unir video y audio)

## Instalación
```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

## Uso
```bash
silent-download <url> [--video | --audio] [--output RUTA]
```
Ejemplos:
```bash
silent-download https://youtu.be/XXXX                    # video en la carpeta por defecto
silent-download https://youtu.be/XXXX --audio            # solo audio (mp3)
silent-download https://youtu.be/XXXX -o ~/Videos        # carpeta elegida
```
Carpeta de destino, por precedencia: `--output` > variable `SILENT_DOWNLOAD_DIR` > `~/Downloads/silent-download` (se crea si no existe).

## Estructura
```
src/silent_download/
├── cli.py         # argumentos y salida al usuario
├── config.py      # resolución de la carpeta de destino
├── downloader.py  # envoltorio de yt-dlp (video/audio)
├── validators.py  # validación de URL y ruta
└── errors.py      # excepciones propias
tests/             # pytest, con yt-dlp mockeado
```

## Tests
```bash
pytest
```

## Despliegue en Coolify
El `Dockerfile` de la raíz construye una imagen con la CLI, `yt-dlp` y ffmpeg. Corre como usuario sin privilegios (`app`, UID 1000), no expone puertos y queda en ejecución (`sleep infinity`) porque la CLI termina tras cada descarga: se usa desde la terminal del contenedor.

1. En Coolify crea un recurso desde el repositorio con el build pack **Dockerfile**. No hace falta `docker-compose`.
2. En **Persistent Storage** añade un volumen montado en `/downloads` para conservar los archivos entre reinicios y redespliegues.
3. (Opcional) En **Environment Variables** define `SILENT_DOWNLOAD_DIR` para cambiar la carpeta de destino. Por defecto es `/downloads`.
4. Despliega y abre la **Terminal** del servicio. Ejemplos:
   ```bash
   silent-download https://youtu.be/XXXX            # video en /downloads
   silent-download https://youtu.be/XXXX --audio    # solo audio (mp3)
   silent-download https://youtu.be/XXXX -o /downloads/musica
   ```

La precedencia de la carpeta de destino es la misma: `--output` > `SILENT_DOWNLOAD_DIR` > valor por defecto de la imagen (`/downloads`).

Si la descarga falla con "No hay permiso de escritura en: /downloads", el volumen montado pertenece a `root`: ajusta su propietario al UID 1000 (por ejemplo, `chown 1000:1000` sobre la carpeta del volumen en el servidor).

> Usa la herramienta solo con contenido propio o que tengas derecho a descargar, y respeta los términos de servicio de YouTube.
