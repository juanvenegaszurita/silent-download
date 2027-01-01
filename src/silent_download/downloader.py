import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote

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


def progress_hook(mode: Mode, on_progress: Callable[[float], None]) -> Callable[[dict], None]:
    """Convierte los eventos de yt-dlp en un porcentaje global (0-99).

    El video baja como dos flujos (imagen y audio) y el audio como uno; el avance de
    cada flujo se suma al total. Nunca llega a 100: eso lo marca quien llama al terminar.
    """
    expected = 2 if mode == "video" else 1
    seen: list[str] = []

    def hook(d: dict) -> None:
        if d.get("status") not in ("downloading", "finished"):
            return
        name = d.get("filename") or ""
        if name not in seen:
            seen.append(name)
        index = min(seen.index(name), expected - 1)
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d["status"] == "finished":
            fraction = 1.0
        else:
            fraction = (d.get("downloaded_bytes") or 0) / total if total else 0.0
        on_progress(min((index + min(fraction, 1.0)) / expected * 100, 99.0))

    return hook


def download(
    url: str,
    mode: Mode,
    dest: Path,
    on_progress: Callable[[float], None] | None = None,
) -> Path:
    """Descarga `url` en `dest` y devuelve la ruta del archivo final.

    `on_progress` recibe el porcentaje global (0-99) mientras se descarga.
    """
    if shutil.which("ffmpeg") is None:
        raise MissingDependencyError(
            "ffmpeg no está instalado o no está en el PATH (necesario para video y audio)."
        )
    opts = build_options(mode, dest)
    if on_progress is not None:
        opts["progress_hooks"] = [progress_hook(mode, on_progress)]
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


SearchKind = Literal["video", "playlist"]
PLAYLIST_ID = re.compile(r"(PL|OL|FL)[\w-]{10,64}")
# Filtro "Listas de reproducción" del buscador de YouTube.
PLAYLIST_FILTER = "EgIQAw%3D%3D"


@dataclass(frozen=True)
class SearchResult:
    kind: SearchKind
    id: str
    title: str
    channel: str | None
    duration: int | None  # segundos; None en listas o si YouTube no lo informa
    count: int | None  # videos de la lista, si se conoce

    @property
    def url(self) -> str:
        if self.kind == "playlist":
            return f"https://www.youtube.com/playlist?list={self.id}"
        return f"https://www.youtube.com/watch?v={self.id}"


def search(query: str, kind: SearchKind, limit: int) -> list[SearchResult]:
    """Busca videos o listas de reproducción en YouTube sin descargar nada."""
    opts: dict = {
        "extract_flat": True,
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": 10,
    }
    if kind == "playlist":
        target = f"https://www.youtube.com/results?search_query={quote(query)}&sp={PLAYLIST_FILTER}"
        opts["playlistend"] = limit * 2  # el buscador mezcla canales y videos con las listas
    else:
        target = f"ytsearch{limit}:{query}"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target, download=False)
    except YtDlpError as exc:
        raise DownloadError(f"No se pudo buscar en YouTube: {exc}") from exc
    results: list[SearchResult] = []
    for e in (info or {}).get("entries") or []:
        if not e:
            continue
        vid = e.get("id") or ""
        channel = e.get("channel") or e.get("uploader")
        if kind == "video" and len(vid) == 11:
            duration = e.get("duration")
            results.append(
                SearchResult("video", vid, e.get("title") or vid, channel,
                             int(duration) if duration else None, None)
            )
        elif kind == "playlist" and PLAYLIST_ID.fullmatch(vid):
            count = e.get("playlist_count") or e.get("n_entries")
            results.append(
                SearchResult("playlist", vid, e.get("title") or vid, channel, None,
                             int(count) if count else None)
            )
    return results[:limit]


AUDIO_TYPES = {
    "m4a": "audio/mp4", "mp4": "audio/mp4", "aac": "audio/aac", "mp3": "audio/mpeg",
    "webm": "audio/webm", "opus": "audio/ogg", "ogg": "audio/ogg",
}


@dataclass(frozen=True)
class AudioStream:
    url: str
    headers: dict[str, str]
    content_type: str
    title: str


def resolve_audio(video_id: str) -> AudioStream:
    """Obtiene la URL directa del mejor audio de un video (sin descargarlo)."""
    opts: dict = {
        # m4a (AAC) es lo que reproducen todos los navegadores; si no hay, el mejor audio disponible
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": 10,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    except YtDlpError as exc:
        raise DownloadError(f"No se pudo obtener el audio: {exc}") from exc
    info = info or {}
    url = info.get("url")
    if not url or info.get("protocol") not in (None, "https", "http"):
        raise DownloadError("Este video no tiene un audio que se pueda reproducir directamente.")
    return AudioStream(
        url=url,
        headers=dict(info.get("http_headers") or {}),
        content_type=AUDIO_TYPES.get(str(info.get("ext")), "application/octet-stream"),
        title=str(info.get("title") or video_id),
    )
