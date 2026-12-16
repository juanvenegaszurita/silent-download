import argparse
import sys
from pathlib import Path

from silent_download import downloader
from silent_download.config import resolve_output_dir
from silent_download.errors import SilentDownloadError
from silent_download.validators import validate_url


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="silent-download",
        description="Descarga video o audio de YouTube.",
    )
    parser.add_argument("url", help="URL del video de YouTube")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--video", action="store_true", help="descargar video (por defecto)")
    group.add_argument("--audio", action="store_true", help="descargar solo audio (mp3)")
    parser.add_argument(
        "--output",
        "-o",
        help="carpeta de destino (por defecto SILENT_DOWNLOAD_DIR o ~/Downloads/silent-download)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    mode = "audio" if args.audio else "video"
    try:
        url = validate_url(args.url)
        dest: Path = resolve_output_dir(args.output)
        result = downloader.download(url, mode, dest)
    except SilentDownloadError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Descargado: {result}")
    return 0
