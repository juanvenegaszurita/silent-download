import os
from pathlib import Path

from silent_download.errors import InvalidPathError
from silent_download.validators import validate_writable_dir

ENV_VAR = "SILENT_DOWNLOAD_DIR"


def default_dir() -> Path:
    return Path.home() / "Downloads" / "silent-download"


def resolve_output_dir(output: str | None = None) -> Path:
    """Precedencia: flag > variable de entorno > ruta por defecto. Crea la carpeta."""
    raw = output or os.environ.get(ENV_VAR)
    path = Path(raw).expanduser() if raw else default_dir()
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InvalidPathError(f"No se pudo crear la carpeta {path}: {exc}") from exc
    return validate_writable_dir(path)


def resolve_subdir(base: Path, folder: str | None) -> Path:
    """Resuelve `folder` dentro de `base` (relativa o absoluta). Rechaza lo que salga de `base`."""
    if folder is None or not folder.strip():
        return base
    raw = Path(folder.strip()).expanduser()
    base_resolved = base.resolve()
    candidate = (raw if raw.is_absolute() else base / raw).resolve()
    if candidate != base_resolved and base_resolved not in candidate.parents:
        raise InvalidPathError(
            f"La carpeta debe estar dentro de {base}: {folder}"
        )
    try:
        candidate.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InvalidPathError(f"No se pudo crear la carpeta {candidate}: {exc}") from exc
    return validate_writable_dir(candidate)
