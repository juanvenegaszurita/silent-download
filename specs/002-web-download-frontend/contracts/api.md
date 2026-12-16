# Contrato HTTP

| Método y ruta | Entrada | Respuesta |
|---|---|---|
| `GET /` | — | 200 HTML con el formulario |
| `GET /health` | — | 200 `{"status":"ok"}` |
| `GET /api/status` | — | 200 `{"state","message","file"}` |
| `POST /api/downloads` | JSON `{"url","mode","folder"}` | 202 `{"state":"running"}`; 422 `{"detail":msg}` entrada inválida; 409 `{"detail":msg}` descarga en curso |

No hay rutas para descargar o listar archivos (FR-004). Sin autenticación.
