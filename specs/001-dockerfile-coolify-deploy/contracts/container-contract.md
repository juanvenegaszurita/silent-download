# Contrato del contenedor

| Aspecto | Valor |
|---------|-------|
| Comando por defecto | `sleep infinity` (el contenedor queda inactivo) |
| Uso | Terminal en el contenedor: `silent-download <url> [--video\|--audio] [--output RUTA]` |
| Usuario | `app` (UID 1000), no root |
| Variable | `SILENT_DOWNLOAD_DIR`, por defecto `/downloads` |
| Volumen | Montar almacenamiento persistente en `/downloads` |
| Puertos | Ninguno |
| Binarios | `silent-download`, `ffmpeg` en el PATH |
| Códigos de salida | Los de la CLI existente (distinto de cero ante error) |
