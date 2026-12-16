# Data Model

- **DownloadRequest** (entrada JSON): `url: str` (obligatoria, recortada, validada con `validators.validate_url`); `mode: "video"|"audio"` (por defecto `video`); `folder: str|None` (opcional; dentro de la base).
- **DownloadStatus** (en memoria, una sola instancia): `state: "idle"|"running"|"done"|"error"`; `message: str|None`; `file: str|None` (nombre del archivo, sin ruta del servidor); `mode`, `url` de la última solicitud.
- Transiciones: `idle|done|error → running` (al aceptar una solicitud); `running → done|error` (al terminar). Una solicitud con `running` se rechaza (409).
