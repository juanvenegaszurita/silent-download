import shutil
from dataclasses import dataclass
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


@dataclass(frozen=True)
class PlaylistEntry:
    id: str
    title: str

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"


def list_playlist(url: str, limit: int) -> list[PlaylistEntry]:
    """Lista los videos de una lista de reproducción sin descargarlos."""
    opts = {
        "extract_flat": "in_playlist",
        "playlistend": limit,
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except YtDlpError as exc:
        raise DownloadError(f"No se pudo leer la lista de reproducción: {exc}") from exc
    entries = [
        PlaylistEntry(e["id"], e.get("title") or e["id"])
        for e in (info or {}).get("entries") or []
        if e and len(e.get("id") or "") == 11
    ]
    if not entries:
        raise DownloadError("La lista de reproducción está vacía o no es accesible.")
    return entries[:limit]
