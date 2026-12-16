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
