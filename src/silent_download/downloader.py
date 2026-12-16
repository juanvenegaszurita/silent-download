import shutil
from pathlib import Path
from typing import Literal

import yt_dlp
from yt_dlp.utils import DownloadError as YtDlpError

from silent_download.errors import DownloadError, MissingDependencyError

Mode = Literal["video", "audio"]


def build_options(mode: Mode, dest: Path) -> dict:
    opts: dict = {
        "outtmpl": str(dest / "%(title)s [%(id)s].%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    if mode == "audio":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    elif mode == "video":
        opts["format"] = "bestvideo*+bestaudio/best"
        opts["merge_output_format"] = "mp4"
    else:
        raise ValueError(f"Modo no soportado: {mode}")
    return opts


def download(url: str, mode: Mode, dest: Path) -> Path:
    """Descarga `url` en `dest` y devuelve la ruta del archivo final."""
    if shutil.which("ffmpeg") is None:
        raise MissingDependencyError(
            "ffmpeg no está instalado o no está en el PATH (necesario para video y audio)."
        )
    opts = build_options(mode, dest)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filename = Path(ydl.prepare_filename(info))
    except YtDlpError as exc:
        raise DownloadError(f"No se pudo descargar: {exc}") from exc
    return filename.with_suffix(".mp3" if mode == "audio" else ".mp4")
