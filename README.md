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
- 🔎 **Buscar**: buscador de videos y listas de YouTube, con ▶ Reproducir, ＋ Lista y selección múltiple.
- 🎵 **Biblioteca**: tus listas de reproducción y la lista automática «⬇ Descargas». La insignia muestra cuántas listas tienes.
- ⬇ **Descargas**: descargar desde un enlace, descarga actual con progreso, historial de la sesión y dónde se guardan los archivos. Su insignia muestra el avance (`45%`, `2/5`), la cola (⏳) o el resultado (✓ / !) aunque estés en otra pestaña, y cualquier botón «Descargar» te lleva a esta pestaña.
- Siempre visibles: el selector de **Formato** (MP4/MP3), el **reproductor** (la tarjeta «Ahora suena» y la barra inferior, fuera de las pestañas: la música sigue al cambiar de sección) y el botón de tema.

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
- **Reproductor de música** (estilo YouTube Music): barra inferior con anterior / pausa / siguiente, progreso (se puede saltar), tiempo, **aleatorio**, **repetir** (no / toda la cola / una), volumen y **cola** («☰ Cola»: ver lo que viene y saltar a cualquier canción). Funcionan también las teclas multimedia y los controles de la pantalla de bloqueo (Media Session).
  - **De dónde suena cada canción**: si está descargada y la página puede leer el archivo (carpeta elegida), suena **desde ese archivo**, sin usar YouTube ni el servidor; si no, se reproduce con el reproductor oficial de YouTube (`youtube-nocookie.com`). La cola pasa sola de una a otra hasta el final, mezclando archivos locales y videos de YouTube. Se prefiere el audio (MP3) si hay varios archivos de la misma canción.
  - Con la API oficial de YouTube (`https://www.youtube.com/iframe_api`, que se descarga solo al reproducir un video de YouTube, nunca al abrir la página) se sabe cuándo termina cada video y cuándo YouTube lo bloquea: **si el dueño bloqueó la reproducción fuera de YouTube, se salta a la siguiente** (y queda «Abrir en YouTube»). Si esa API no carga (bloqueada o sin conexión) se usa un iframe simple y se avanza con «Siguiente».
  - Desde el buscador: «▶ Reproducir» toca los resultados desde ahí; el botón junto a la URL pegada reproduce un video o una lista de YouTube.
- **Tamaño del video**: el reproductor tiene un control deslizante «Pequeño ↔ Grande». El extremo pequeño es el mínimo que permite YouTube (356×200 px, 16:9; exige al menos 200×200 visibles) y el grande es todo el ancho disponible de la página; la altura mantiene 16:9 (sin bajar nunca de 200 px). El tamaño se recuerda en el navegador y el «máximo» sigue al redimensionar la ventana. En pantallas estrechas (móviles, donde 356 px no caben) el mínimo baja a 200×200 —lo menos que admite YouTube— y el control recorre de 200 px al ancho de la pantalla; solo se desactiva si no hay recorrido alguno.
- **Límite de YouTube en segundo plano**: cambiar de sección dentro de la página no interrumpe la música. Pero si cambias de pestaña del navegador o bloqueas el móvil, el reproductor de YouTube puede pausarse (restricción suya, sobre todo en móviles). Los archivos locales no tienen ese límite: siguen sonando y se controlan desde la pantalla de bloqueo.
- **Biblioteca y listas**: tus canciones, independientes de las listas de YouTube.
  - **Descargas (automática)**: reúne lo que has descargado y **no está en ninguna lista**, lo más nuevo primero. Cada descarga terminada entra sola, y al pulsar «↻ Buscar descargas» (o al elegir la carpeta, y al abrir la página si ya hay permiso) también se reconocen los archivos que ya estaban en la carpeta: se identifican por el nombre que pone yt-dlp, `Título [id].ext` (se ignoran los intermedios `.f137.mp4`, `.part` y cualquier otro archivo). No se puede renombrar ni eliminar; «✕ Olvidar» la quita de la biblioteca sin borrar el archivo.
  - **Si la canción está en una lista, queda allí**: al añadirla con «＋ Lista» sale de «Descargas» y sigue sonando desde su **archivo local**. Una canción de una lista que aún no se ha descargado suena desde YouTube, y en cuanto se descarga pasa a sonar desde el archivo (la etiqueta «⬇ Descargada» / «YouTube» indica de dónde sonará).
  - **Sin Chrome/Edge**: no se puede leer una carpeta de forma permanente; «Vincular carpeta» la lee en solo lectura hasta cerrar la página. Con descargas normales del navegador (sin carpeta) la biblioteca registra las canciones, pero no puede abrir los archivos: suenan desde YouTube.
  - **Crear / editar**: en la pestaña «Biblioteca» (`＋ Nueva lista`, renombrar, eliminar, subir/bajar y quitar canciones). También se crean **al vuelo**: cada resultado del buscador tiene «＋ Lista» (y la barra de selección «＋ A una lista», para varias a la vez; el reproductor también lo tiene) que abre un menú con tus listas y un campo «Crear y añadir». Sin repetidos; máximo 50 listas de 100 canciones; los nombres no se repiten.
  - **Reproducción**: «▶ Reproducir» y «🔀 Aleatorio» (en cada lista y en «Descargas»), y cada canción tiene ▶ para empezar desde ella y seguir con el resto. «Descargar» baja toda la lista con el formato elegido.
  - **Dónde se guardan**: en el `localStorage` de ese navegador (sin cuentas ni servidor): no viajan a ningún sitio, no se sincronizan entre equipos y se pierden si se borran los datos del navegador. Se sincronizan entre pestañas. Lo leído se valida (ids y textos) por si el almacenamiento se manipuló.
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
