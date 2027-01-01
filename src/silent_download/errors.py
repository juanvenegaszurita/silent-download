class SilentDownloadError(Exception):
    """Error base de la aplicación."""


class InvalidURLError(SilentDownloadError):
    """La URL no es una URL válida de YouTube."""


class InvalidPathError(SilentDownloadError):
    """La ruta de destino no existe o no se puede escribir."""


class MissingDependencyError(SilentDownloadError):
    """Falta una herramienta externa (por ejemplo ffmpeg)."""


class DownloadError(SilentDownloadError):
    """Falló la descarga."""


class StreamError(SilentDownloadError):
    """No se pudo abrir o reenviar el audio en vivo."""
