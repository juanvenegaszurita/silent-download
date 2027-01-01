# Silent Download

CLI (y opcionalmente interfaz web) que descarga video (MP4) o audio (MP3) de YouTube a partir de una URL.

> Úsalo solo para contenido propio o que tengas derecho a descargar. Respeta los términos de servicio de YouTube y los derechos de autor.

## Requisitos
- Python 3.11+
- [ffmpeg](https://ffmpeg.org/) en el PATH (necesario para MP3 y para unir video y audio)

## Instalación
```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,web]"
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
├── web.py         # interfaz web (FastAPI)
├── downloader.py  # envoltorio de yt-dlp (video/audio)
├── validators.py  # validación de URL y ruta
└── errors.py      # excepciones propias
tests/             # pytest, con yt-dlp mockeado
```

## Tests
```bash
pytest
```

## Interfaz web
Formulario para pedir descargas desde el navegador (URL, video o audio), con estado y errores claros. El servidor descarga a un directorio temporal y entrega el archivo al navegador de quien lo pidió (se guarda en su equipo, en su carpeta de descargas); luego lo borra del servidor.
**Organización de la interfaz** (pestañas fijas arriba, con teclado ←/→/Inicio/Fin y enlace directo `/#buscar`, `/#listas`, `/#descargas`):
- 🔎 **Buscar**: buscador de videos y listas de YouTube, con ▶ Ver, 🎧 solo audio, ＋ Lista y selección múltiple.
- 🎵 **Mis listas**: tus listas de reproducción (crear, editar, reproducir seguido). La insignia muestra cuántas tienes.
- ⬇ **Descargas**: descargar desde un enlace, descarga actual con progreso, historial de la sesión y dónde se guardan los archivos. Su insignia muestra el avance (`45%`, `2/5`), la cola (⏳) o el resultado (✓ / !) aunque estés en otra pestaña, y cualquier botón «Descargar» te lleva a esta pestaña.
- Siempre visibles: el selector de **Formato** (MP4/MP3), el **reproductor** (fuera de las pestañas: el audio sigue sonando al cambiar de pestaña y en modo audio queda fijo bajo la barra) y el botón de tema.

```bash
silent-download-web          # http://127.0.0.1:8000 (variables: HOST, PORT)
```
- Una sola descarga a la vez; si pides otra, se avisa.
- Un video suelto se entrega una sola vez (`/api/file`) y se borra del servidor; `SILENT_DOWNLOAD_DIR` aplica solo a la CLI.
- Se muestra el porcentaje de descarga (barra y %) del video suelto y de cada video de una lista. El % es aproximado: suma los flujos de imagen y audio y llega a 100 solo al terminar.
- Reintentar: si un video suelto o una lista fallan, aparece el botón «Reintentar» (repite la petición). En una lista, cada video con error tiene su propio «Reintentar» (`POST /api/downloads/{n}/retry`), que no repite los que ya están listos.
- Sesiones: cada navegador tiene su propia sesión (cookie `sd_session`, sin login) con su descarga activa y su historial (`/api/history`, últimas 20). Recargar la página no pierde el avance ni el formulario; el historial dura mientras el servidor siga en marcha (está en memoria) y se expulsan las sesiones inactivas por encima de 200.
- Cola de espera y límites anti-abuso (constantes al inicio de `web.py`):
  - Solo se descargan a la vez `MAX_CONCURRENT` (3); las demás esperan en una cola FIFO y la página muestra «En cola: posición N de M» con un botón «Salir de la cola». Con `MAX_QUEUE` (20) en espera se responde 503.
  - Cada IP puede tener como mucho `MAX_JOBS_PER_IP` (2) descargas en cola o en curso, aunque cambie de cookie.
  - Límite de peticiones por IP y minuto: `API_RATE_MAX` (240, cualquier petición) y `POST_RATE_MAX` (6, iniciar descargas o reintentos). Al pasarse: 429 con `Retry-After`. `/health` nunca se limita.
  - Cuerpo máximo 16 KB y URL máxima 2048 caracteres.
  - Detrás de un proxy (Coolify) la IP real viene de `X-Forwarded-For`: la imagen define `TRUST_FORWARDED_FOR=1` y se usa la **última** entrada (la que añade el proxy). Sin proxy, no actives esa variable: el encabezado sería falsificable.
  - Los contadores están en memoria: se reinician con el servidor y no se comparten entre varias réplicas.
- Buscador: busca **videos** o **listas de reproducción** en YouTube (`/api/search`, hasta 15 resultados). En videos se marcan uno o varios (o «Seleccionar todo») y se pulsa «Descargar seleccionados» (archivos sueltos) o «Todo en un ZIP». En listas, cada resultado permite «Ver videos» (elegir solo algunos), «Descargar» la lista completa o «ZIP». La selección usa el mismo flujo que una lista: cola, % por video, reintentos e historial. También se puede pegar una URL y marcar «Juntar todo en un único ZIP».
  - El ZIP (`/api/zip`) se arma al pedirlo con los videos que sí terminaron, numerados (`01 - …`), sin recomprimir; se borra tras enviarse. Los archivos sueltos siguen disponibles hasta la siguiente descarga.
  - Las búsquedas y lecturas de lista consultan a YouTube: máximo `SEARCH_RATE_MAX` (10) por IP y minuto y `MAX_SEARCHES` (2) a la vez en todo el servidor.
  - El filtro de «Listas» usa el buscador web de YouTube a través de yt-dlp, que puede cambiar sin aviso; si deja de devolver listas, la búsqueda de videos y pegar la URL de la lista siguen funcionando.
- **Guardar en una carpeta de tu equipo** (opcional, sin cuentas ni variables de entorno): en «Guardar en» se elige «Una carpeta de mi equipo» y «Elegir carpeta». La página escribe cada archivo directamente ahí (videos sueltos, listas, selecciones y ZIP); si ya existe uno con ese nombre añade « (1)». Si eliges la carpeta de **Google Drive para escritorio**, Google lo sube solo a tu Drive: esta app nunca habla con Google.
  - Usa la File System Access API: solo **Chrome/Edge** y con **HTTPS** (o `localhost`). En otros navegadores la opción no aparece y se usa la descarga normal (carpeta de descargas del navegador, que también se puede apuntar a la carpeta de Drive).
  - La carpeta elegida se recuerda en ese navegador (IndexedDB). Tras reiniciar el navegador puede pedir «Permitir acceso» otra vez; si no hay carpeta o permiso, se usa la descarga normal y se avisa. La página solo escribe en esa carpeta y el navegador te pide permiso.
  - En este modo el video suelto se conserva en el servidor hasta tu siguiente descarga (`/api/file?keep=1`, como los de una lista) para poder repetir el guardado si falla.
- **Reproductor de YouTube**: cada resultado del buscador (y cada video dentro de una lista) tiene «▶ Ver», y junto a la URL pegada hay otro «▶ Ver» (videos, Shorts y listas). Abre el reproductor oficial incrustado (`youtube-nocookie.com`) sin salir de la página, con «Descargar este video»/«Descargar la lista», «Abrir en YouTube» y cerrar. No usa claves ni el servidor: el navegador de quien lo pulsa carga el reproductor desde YouTube solo en ese momento. Algunos videos bloquean la reproducción incrustada; ahí sirve «Abrir en YouTube». El iframe va con `sandbox` y solo se construye con ids validados.
- **Solo audio**: «🎧» en cada resultado, «🎧 Escuchar» junto a la URL pegada o en una lista, y «🎧 Solo audio» dentro del reproductor. Suena únicamente el audio, con barra de tiempo (se puede saltar), «Anterior/Siguiente» y avance automático por la lista o los resultados; «Descargar MP3» baja la pista actual.
  - Se hace a través del servidor (`/api/audio/{id}`): yt-dlp obtiene la URL directa del mejor audio (preferencia m4a/AAC) y el servidor la reenvía al `<audio>` del navegador con soporte de `Range`. La URL de YouTube solo vale desde la IP del servidor, por eso no puede abrirla el navegador; y no se oculta el reproductor de YouTube (sus condiciones exigen que sea visible), simplemente en este modo no hay video.
  - **Consume ancho de banda del servidor** (≈1 MB por minuto de audio), por eso hay límites: `MAX_STREAMS` (6 a la vez en total), `MAX_STREAMS_PER_IP` (3), `AUDIO_RATE_MAX` (30 peticiones por IP y minuto) y cada conexión dura como máximo `STREAM_LEASE` (20 min; el navegador pide el resto solo). La resolución se guarda 10 min en memoria para que saltar en la barra no vuelva a consultar a YouTube.
  - **Modo híbrido** (para no cargar al servidor): si `/api/audio` responde 503 (`MAX_STREAMS` alcanzado), 429 (límite por IP) o 502 (no se pudo obtener el audio), la pista pasa sola al **reproductor compacto de YouTube** (356×200 px, visible: YouTube no permite ocultarlo) y lo reproduce el navegador con la API oficial de iframes (`https://www.youtube.com/iframe_api`, que solo se descarga en ese momento). La cola sigue sola al terminar cada pista y «Anterior/Siguiente» funcionan. Si la API no carga (bloqueada o sin conexión) se usa un iframe simple y se avanza con «Siguiente». Con 503/429 el resto de la cola también va por el navegador; con 502 solo esa pista, y la siguiente vuelve a intentarlo por el servidor.
  - Seguridad: solo se abren URLs `https` de `*.googlevideo.com` / `*.youtube.com` (también tras redirecciones), el id del video se valida y los errores no exponen trazas.
- **Mis listas de reproducción**: tus propias listas de canciones, independientes de las de YouTube.
  - **Crear / editar**: en la sección «Mis listas» (`＋ Nueva lista`, renombrar, eliminar, subir/bajar y quitar canciones). También se crean **al vuelo**: cada resultado del buscador tiene «＋ Lista» (y la barra de selección «＋ A una lista», para varias a la vez; el reproductor también lo tiene) que abre un menú con tus listas y un campo «Crear y añadir». Sin repetidos; máximo 50 listas de 100 canciones; los nombres no se repiten.
  - **Reproducción continua**: «▶ Reproducir video» encadena todos los videos con el parámetro oficial `playlist=` del reproductor incrustado (sin scripts, sigue solo hasta el final) y «🎧 Reproducir audio» usa la cola de audio con avance automático (con el respaldo híbrido si el servidor está lleno). Cada canción tiene ▶/🎧 para empezar desde ella y seguir con el resto. «Descargar» baja toda la lista con el formato elegido.
  - **Dónde se guardan**: en el `localStorage` de ese navegador (sin cuentas ni servidor): no viajan a ningún sitio, no se sincronizan entre equipos y se pierden si se borran los datos del navegador. Se sincronizan entre pestañas. Lo leído se valida (ids y textos) por si el almacenamiento se manipuló.
  - Cambiar de «Video» a «Solo audio» con una lista propia empieza la lista desde el principio (el reproductor de YouTube no informa en qué video va); de audio a video sigue desde la pista actual.
- Tema día / noche / sistema (botón arriba a la derecha; se recuerda en el navegador). Los tokens de color están en `src/silent_download/theme.py` y se sirven en `/theme.css`.
- Listas de reproducción: marca «Es una lista de reproducción» y pega una URL con `list=`. Se muestra cada video con su estado (En espera / Descargando / Listo / Error) y un enlace «Guardar»; un video que falla no detiene los demás. Máximo 100 videos por lista. Los archivos quedan disponibles (`/api/file/{n}`) hasta que se inicia otra descarga.

> **Advertencia de seguridad:** la interfaz web **no tiene autenticación**. Cualquiera con acceso a la URL puede descargar contenido desde tu servidor. Protégela en el despliegue (por ejemplo, autenticación básica o SSO en Coolify, o un proxy) y no la expongas sin protección a Internet.

## Despliegue en Coolify
El `Dockerfile` de la raíz construye una imagen con la CLI, la interfaz web, `yt-dlp` y ffmpeg. Corre como usuario sin privilegios (`app`, UID 1000), arranca la web en el puerto **8000** y declara un `HEALTHCHECK` sobre `/health`. La CLI sigue disponible desde la terminal del contenedor.

1. En Coolify crea un recurso desde el repositorio con el build pack **Dockerfile** y puerto expuesto **8000**. No hace falta `docker-compose`.
2. **Protege el acceso** (ver la advertencia de seguridad de arriba).
3. En **Persistent Storage** añade un volumen montado en `/downloads` para conservar los archivos entre reinicios y redespliegues.
4. (Opcional) En **Environment Variables** define `SILENT_DOWNLOAD_DIR` para cambiar la carpeta base. Por defecto es `/downloads`.
5. Despliega y abre la URL del servicio. También puedes usar la **Terminal** del servicio:
   ```bash
   silent-download https://youtu.be/XXXX --audio -o /downloads/musica
   ```

La precedencia de la carpeta de destino es la misma en CLI y web: carpeta indicada > `SILENT_DOWNLOAD_DIR` > valor por defecto de la imagen (`/downloads`).

Si la descarga falla con "No hay permiso de escritura en: /downloads", el volumen montado pertenece a `root`: ajusta su propietario al UID 1000 (por ejemplo, `chown 1000:1000` sobre la carpeta del volumen en el servidor).

> Esta versión sustituye el arranque anterior (`sleep infinity`, sin puertos) por el servidor web.

> Usa la herramienta solo con contenido propio o que tengas derecho a descargar, y respeta los términos de servicio de YouTube.
