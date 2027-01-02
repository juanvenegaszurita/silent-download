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
- **Cancelar**: el botón «Cancelar descarga» (pide confirmación) interrumpe la descarga en curso a los pocos instantes (`POST /api/downloads/cancel`; antes solo se podía salir de la cola). Borra lo que se había bajado a medias; en una lista se conservan los videos ya terminados y los demás quedan como «Cancelada», listos para «Reintentar». El tramo final de conversión con ffmpeg no se puede cortar a la mitad: si la cancelación llega justo entonces, igualmente no se entrega el archivo. Cada usuario solo puede cancelar la suya.
- **Títulos largos en el celular**: en la biblioteca, las listas, los resultados de búsqueda, el historial y la descarga actual, el título usa todo el ancho y se lee completo (se parte por palabras); los botones de cada fila pasan juntos a la línea de abajo cuando no caben a su lado. En pantallas anchas todo sigue en una sola línea.
- **Dónde se guardan**: la pestaña Descargas dice siempre «Ahora se guarda en: …» (biblioteca de la app, la carpeta elegida por su nombre, o la carpeta de descargas del navegador) y, al terminar cada descarga, «📁 N archivos guardados en …» con el lugar real (si la carpeta falló y se usó la descarga normal, lo indica). Con la descarga normal la página no puede conocer la ruta exacta: es la carpeta de descargas que configure el navegador (en Android, «Descargas»).
- Reintentar: si un video suelto o una lista fallan, aparece el botón «Reintentar» (repite la petición). En una lista, cada video con error tiene su propio «Reintentar» (`POST /api/downloads/{n}/retry`), que no repite los que ya están listos.
- Sesiones: cada usuario tiene su propia sesión con su descarga activa y su historial (`/api/history`, últimas 20); con `SILENT_DOWNLOAD_AUTH=off` la sesión es por navegador (cookie `sd_session`). Recargar la página no pierde el avance ni el formulario; el historial dura mientras el servidor siga en marcha (está en memoria) y se expulsan las sesiones inactivas por encima de 200. Una sesión sin actividad durante 30 minutos (y sin descarga en curso) caduca y se borran sus archivos sin recoger; al arrancar, el servidor borra los temporales `silent-download-*` de más de una hora que dejó un reinicio o una caída.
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
- **Dónde se guardan las descargas** (pestaña «Descargas»; sin cuentas ni variables de entorno). Para que una canción suene **desde su archivo** la página tiene que poder leerlo, por eso hay tres opciones:
  - **Biblioteca de la app** (por defecto cuando el navegador lo permite: HTTPS o `localhost`, cualquier navegador moderno): los archivos se guardan en el almacenamiento privado del navegador (OPFS). La página siempre puede volver a leerlos, **sin elegir carpetas ni dar permisos**, y suenan sin internet. No aparecen como archivos sueltos y se borran si limpias los datos del sitio (la app pide al navegador que no los borre por falta de espacio). Opción «También descargar una copia a mi equipo» y botón **⤓** en la biblioteca para sacar una copia a tu carpeta de descargas sin volver a pedirla al servidor; **✕** borra el archivo de la biblioteca de la app.
  - **Una carpeta de mi equipo** (Chrome/Edge con HTTPS): archivos reales en la carpeta que elijas (p. ej. la de Google Drive para escritorio). La página los lee con permiso del navegador, que puede volver a pedirlo tras reiniciarlo; al reproducir por primera vez en la sesión se pide ese permiso y se reconoce lo ya descargado. Si un archivo existe pero no se puede abrir, la página lo avisa. Nunca se borran archivos de tu carpeta.
  - **Descarga normal del navegador**: el archivo va a tu carpeta de descargas y la página **no puede abrirlo** (el navegador no lo permite): la canción queda en la biblioteca, pero suena desde YouTube, y al reproducirla la página lo explica y ofrece guardarla en la biblioteca de la app con un clic.
  - Usa la File System Access API: solo **Chrome/Edge** y con **HTTPS** (o `localhost`). En otros navegadores la opción no aparece y se usa la descarga normal (carpeta de descargas del navegador, que también se puede apuntar a la carpeta de Drive).
  - La carpeta elegida se recuerda en ese navegador (IndexedDB). Tras reiniciar el navegador puede pedir «Permitir acceso» otra vez; si no hay carpeta o permiso, se usa la descarga normal y se avisa. La página solo escribe en esa carpeta y el navegador te pide permiso.
  - En este modo el video suelto se conserva en el servidor hasta tu siguiente descarga (`/api/file?keep=1`, como los de una lista) para poder repetir el guardado si falla.
- **Reproductor de música** (estilo YouTube Music): barra inferior con anterior / pausa / siguiente, progreso (se puede saltar), tiempo, **aleatorio**, **repetir** (no / toda la cola / una), volumen y **cola** («☰ Cola»: ver lo que viene y saltar a cualquier canción). Funcionan también las teclas multimedia y los controles de la pantalla de bloqueo (Media Session).
  - **Velocidad** de 0,5× a 2× (botón de la barra o teclas `<` / `>`; en YouTube se usa la más cercana que admita el video) y **2× mientras mantienes `Espacio`**. Se recuerda entre visitas.
  - **Retoma donde te quedaste**: cada canción o video recuerda su posición (si llevas más de 5 s y no estás casi al final) y la retoma al volver a reproducirla; se olvida al terminar. Queda solo en tu navegador (hasta 200 canciones).
  - **Ventana flotante** (⧉ o `I`) para los videos descargados; pantalla completa con `F`.
  - **Atajos de teclado** (no actúan mientras escribes en un campo ni con Ctrl/Alt/Cmd): `Espacio`/`K` pausa · `←`/`→` 5 s · `J`/`L` 10 s · `↑`/`↓` volumen · `M` silencio · `0`–`9` saltar a esa décima · `Inicio`/`Fin` · `N`/`P` siguiente/anterior · `/` buscar.
  - **De dónde suena cada canción**: si está descargada y la página puede leer el archivo (carpeta elegida), suena **desde ese archivo**, sin usar YouTube ni el servidor; si no, se reproduce con el reproductor oficial de YouTube (`youtube-nocookie.com`). La cola pasa sola de una a otra hasta el final, mezclando archivos locales y videos de YouTube. Se prefiere el audio (MP3) si hay varios archivos de la misma canción.
  - Con la API oficial de YouTube (`https://www.youtube.com/iframe_api`, que se descarga solo al reproducir un video de YouTube, nunca al abrir la página) se sabe cuándo termina cada video y cuándo YouTube lo bloquea: **si el dueño bloqueó la reproducción fuera de YouTube, se salta a la siguiente** (y queda «Abrir en YouTube»). Si esa API no carga (bloqueada o sin conexión) se usa un iframe simple y se avanza con «Siguiente».
  - Desde el buscador: «▶ Reproducir» toca los resultados desde ahí; el botón junto a la URL pegada reproduce un video o una lista de YouTube.
- **Tamaño del video**: el reproductor tiene un control deslizante «Pequeño ↔ Grande» que va del mínimo a todo el ancho disponible de la página; la altura mantiene 16:9 salvo por el mínimo. El tamaño se recuerda en el navegador (como porcentaje del recorrido) y el «máximo» sigue al redimensionar la ventana. El **mínimo depende de dónde suena la canción**:
  - **Archivo local** (descargado): **40 × 50 px**, sin restricción.
  - **Video de YouTube**: 356 × 200 px (16:9), porque YouTube exige mostrar su reproductor incrustado al menos a 200 × 200 px; por debajo se incumplen sus reglas, así que no se permite. En pantallas estrechas (móviles, donde 356 px no caben) baja a 200 × 200.
  - Al pasar de una canción local a una de YouTube, el tamaño cambia según el porcentaje elegido; la nota bajo el control indica el mínimo vigente. El control solo se desactiva si no hay ningún recorrido.
- **Límite de YouTube en segundo plano**: cambiar de sección dentro de la página no interrumpe la música. Pero si cambias de pestaña del navegador o bloqueas el móvil, el reproductor de YouTube puede pausarse (restricción suya, sobre todo en móviles). Los archivos locales no tienen ese límite: siguen sonando y se controlan desde la pantalla de bloqueo.
- **Biblioteca y listas**: tus canciones, independientes de las listas de YouTube.
  - **Descargas (automática)**: reúne lo que has descargado y **no está en ninguna lista**, lo más nuevo primero. Cada descarga terminada entra sola, y al pulsar «↻ Buscar descargas» (o al elegir la carpeta, y al abrir la página si ya hay permiso) también se reconocen los archivos que ya estaban en la carpeta: se identifican por el nombre que pone yt-dlp, `Título [id].ext` (se ignoran los intermedios `.f137.mp4`, `.part` y cualquier otro archivo). No se puede renombrar ni eliminar; «✕ Olvidar» la quita de la biblioteca sin borrar el archivo.
  - **Si la canción está en una lista, queda allí**: al añadirla con «＋ Lista» sale de «Descargas» y sigue sonando desde su **archivo local**. Una canción de una lista que aún no se ha descargado suena desde YouTube, y en cuanto se descarga pasa a sonar desde el archivo (la etiqueta «⬇ Descargada» / «YouTube» indica de dónde sonará).
  - **Sin biblioteca de la app ni carpeta** (página sin HTTPS): no se puede leer ningún archivo local; todo suena desde YouTube. «Vincular carpeta» (navegadores sin carpetas permanentes) lee una carpeta en solo lectura hasta cerrar la página.
  - **Crear / editar**: en la pestaña «Biblioteca» (`＋ Nueva lista`, renombrar, eliminar, subir/bajar y quitar canciones). También se crean **al vuelo**: cada resultado del buscador tiene «＋ Lista» (y la barra de selección «＋ A una lista», para varias a la vez; el reproductor también lo tiene) que abre un menú con tus listas y un campo «Crear y añadir». Sin repetidos; máximo 50 listas de 100 canciones; los nombres no se repiten.
  - **Reproducción**: «▶ Reproducir» y «🔀 Aleatorio» (en cada lista y en «Descargas»), y cada canción tiene ▶ para empezar desde ella y seguir con el resto. «Descargar» baja toda la lista con el formato elegido.
  - **Dónde se guardan**: en el `localStorage` de ese navegador (sin cuentas ni servidor): no viajan a ningún sitio, no se sincronizan entre equipos y se pierden si se borran los datos del navegador. Se sincronizan entre pestañas. Lo leído se valida (ids y textos) por si el almacenamiento se manipuló.
- **App instalable (PWA)**: se puede instalar como aplicación (botón «📲 Instalar» en la cabecera cuando el navegador lo ofrece; en iPhone/iPad, «Compartir → Añadir a pantalla de inicio») y abre en su propia ventana, con icono, accesos directos (Buscar / Biblioteca / Descargas) y el color de la barra del sistema según el tema.
  - **Requisitos**: HTTPS (o `localhost`), que en Coolify ya lo da el proxy. Sin HTTPS el navegador no registra el service worker ni ofrece instalar.
  - **Funciona sin conexión**: un *service worker* (`/sw.js`) guarda solo el «caparazón» de la página (HTML, tema e iconos): con red se abre siempre la versión nueva y sin red se abre la guardada. **Lo descargado en la biblioteca de la app (o en una carpeta con permiso) sigue sonando sin internet**; buscar, descargar y reproducir videos de YouTube necesitan conexión, y la página lo indica con un aviso («Sin conexión…»).
  - **Privacidad**: el service worker nunca toca `/api`, `/auth` ni `/health`: los datos de cada sesión van siempre a la red y no se guardan. Al publicar una versión nueva cambia su huella y las cachés viejas se borran solas.
  - **Actualización automática y forzada**: cada versión tiene una huella (`GET /api/version`, sin sesión ni caché) que la página compara con la suya al abrir, cada 5 minutos, al volver a la pestaña y al recuperar la conexión. Si hay una nueva, el service worker la descarga **saltándose la caché HTTP** (`cache: "reload"`) y la página se recarga sola. Si suena música o hay un guardado en curso, espera: muestra un aviso con «Actualizar ahora» y se aplica al pausar o terminar. Si tras recargar el navegador sigue mostrando la versión vieja, lo avisa (Ctrl+F5) en vez de recargar en bucle.
  - **Manifiesto e iconos**: `/manifest.webmanifest` e `/icons/…`; los iconos se dibujan en código (`src/silent_download/pwa.py`, sin archivos binarios ni dependencias) e incluyen el tipo «maskable» de Android. No crean sesión ni cookie.
- Tema día / noche / sistema (botón arriba a la derecha; se recuerda en el navegador). Los tokens de color están en `src/silent_download/theme.py` y se sirven en `/theme.css`.
- Listas de reproducción: marca «Es una lista de reproducción» y pega una URL con `list=`. Se muestra cada video con su estado (En espera / Descargando / Listo / Error) y un enlace «Guardar»; un video que falla no detiene los demás. Máximo 100 videos por lista. Los archivos quedan disponibles (`/api/file/{n}`) hasta que se inicia otra descarga.

## Login, usuarios y privacidad
La interfaz web **exige iniciar sesión**. No hay registro abierto: el usuario **master** (definido por variables de entorno) crea las cuentas.

| Variable | Para qué |
| --- | --- |
| `SILENT_DOWNLOAD_MASTER_EMAIL` | Email del usuario master (obligatoria). |
| `SILENT_DOWNLOAD_MASTER_PASSWORD` | Contraseña del master, mínimo 8 caracteres (obligatoria). Se aplica en cada arranque: cambiarla aquí cambia la clave y cierra sus sesiones. |
| `SILENT_DOWNLOAD_DB` | Archivo SQLite con usuarios, sesiones y listas (por defecto `~/.silent-download/silent-download.db`; en la imagen, `/data/silent-download.db`). **Móntalo en un volumen persistente.** |
| `SILENT_DOWNLOAD_AUTH=off` | Desactiva el login. Solo para uso local: cualquiera con acceso a la URL puede usar el servidor. |

Sin las dos variables del master (y sin `AUTH=off`) el servidor **no arranca** y explica qué falta, para que un olvido no deje la aplicación abierta.

- **Todo es personal.** Cada usuario tiene su propio estado de descarga, historial, archivos pendientes de recoger, listas, biblioteca de descargas, posiciones guardadas y preferencias. El master **no** ve nada de los demás: solo gestiona cuentas (crear, restablecer contraseña, eliminar). En el navegador, lo que se guarda lleva el id del usuario, así que dos personas en el mismo equipo no ven lo de la otra (la biblioteca de la app en OPFS también es por usuario).
- **Compartir**: una lista de reproducción se comparte **por email** (botón «👥 Compartir» dentro de la lista). Quien tenga ese email la ve en «Compartidas conmigo», **solo para escucharla** (puede guardar una copia en sus listas). Los cambios del dueño llegan a quien la recibe; el dueño puede dejar de compartir cuando quiera. Se puede compartir con un email aún sin cuenta: la verá al crearse. Hasta 20 emails por lista. Nada más se comparte.
- **Seguridad**: contraseñas con *scrypt* y sal propia; la cookie de sesión (`sd_auth`) es `HttpOnly`, `SameSite=Strict` y `Secure` tras HTTPS (también detrás de un proxy con `X-Forwarded-Proto`), dura 30 días y se guarda en el servidor solo como hash; cambiar la contraseña cierra las demás sesiones; los intentos de login están limitados (5 por email y 20 por IP cada 5 min) y el mensaje de error no revela si el email existe. Toda la API (búsqueda, descargas, listas…) responde 401 sin sesión; solo son públicos `/health`, `/api/version` y lo estático de la PWA.
- **Cuentas antiguas**: lo guardado en el navegador antes del login (listas, biblioteca) se ofrece **una sola vez** a quien inicie sesión primero (pregunta si lo quiere pasar a su cuenta). Los archivos de la biblioteca de la app se copian a la carpeta de ese usuario.
- **Limpiar los datos de este dispositivo** (botón «🧹 Limpiar los datos de este dispositivo…» en la pestaña Descargas y en «Mi cuenta»): borra a elección la **biblioteca de la app** (los archivos guardados en el navegador), los datos locales (copia de listas, biblioteca de descargas, posiciones, preferencias), la carpeta elegida (la olvida; sus archivos no se tocan) y la copia de la aplicación para uso sin conexión. Con login, una casilla aparte (desmarcada por defecto y con confirmación) borra también **tus listas de la cuenta**, para siempre. Solo toca lo del usuario actual: el tema, los datos de otros usuarios del mismo navegador y los archivos de tu carpeta o de Descargas no se tocan. Si no marcas lo de la cuenta, tus listas se vuelven a bajar al recargar. También vacía, por defecto, el **historial y los archivos pendientes de recoger que el servidor guarda de ti** (`DELETE /api/session-data`; se rechaza con 409 si hay una descarga en cola o en curso): sin esto, al recargar la página volvería a guardar la última descarga terminada y la biblioteca «reaparecería». **Borrado total forzado**: casilla aparte que, tras confirmar, vacía *todo* lo que el sitio guarda en ese navegador (de todos los usuarios que lo usen, tema incluido): almacenamiento local, todos los archivos y carpetas del navegador, todas las bases de datos, todas las cachés, y desinstala su service worker; tu sesión sigue abierta.
- **Sin conexión**: las listas se guardan también en una copia local; los cambios hechos sin red se envían al servidor al volver. La PWA nunca guarda la pantalla de login como si fuera la aplicación, y al cerrar sesión se borra la copia guardada de la página.

## Despliegue en Coolify
El `Dockerfile` de la raíz construye una imagen con la CLI, la interfaz web, `yt-dlp` y ffmpeg. Corre como usuario sin privilegios (`app`, UID 1000), arranca la web en el puerto **8000** y declara un `HEALTHCHECK` sobre `/health`. La CLI sigue disponible desde la terminal del contenedor.

1. En Coolify crea un recurso desde el repositorio con el build pack **Dockerfile** y puerto expuesto **8000**. `docker-compose` es opcional: el `docker-compose.yml` de la raíz ya define los volúmenes `/data` y `/downloads` y pide las variables del master (`docker compose up -d --build`). Con un volumen *con nombre* el propietario se hereda de la imagen (UID 1000); con una carpeta del servidor (*bind mount*, p. ej. `./data:/data`) hay que darle ese propietario: `chown 1000:1000 ./data`.
2. En **Environment Variables** define `SILENT_DOWNLOAD_MASTER_EMAIL` y `SILENT_DOWNLOAD_MASTER_PASSWORD` (ver «Login, usuarios y privacidad»): sin ellas el contenedor no arranca. **Cuidado con `$` en la contraseña**: Docker Compose lo interpreta como una variable y el despliegue falla con `Invalid template` / `The "..." variable is not set`. Marca la variable como *Is Literal?* en Coolify, escribe `$$` en lugar de `$`, o usa una contraseña sin `$` (por ejemplo `openssl rand -base64 24`).
3. En **Persistent Storage** añade un volumen en `/data` (**cuentas, sesiones y listas**: si no lo montas se pierden al redesplegar) y otro en `/downloads` si quieres conservar los archivos de la CLI. Ambos deben pertenecer al UID 1000.
4. (Opcional) Define `SILENT_DOWNLOAD_DIR` para cambiar la carpeta base. Por defecto es `/downloads`.
5. Despliega y abre la URL del servicio. También puedes usar la **Terminal** del servicio:
   ```bash
   silent-download https://youtu.be/XXXX --audio -o /downloads/musica
   ```

La precedencia de la carpeta de destino es la misma en CLI y web: carpeta indicada > `SILENT_DOWNLOAD_DIR` > valor por defecto de la imagen (`/downloads`).

Si la descarga falla con "No hay permiso de escritura en: /downloads", el volumen montado pertenece a `root`: ajusta su propietario al UID 1000 (por ejemplo, `chown 1000:1000` sobre la carpeta del volumen en el servidor).

> Esta versión sustituye el arranque anterior (`sleep infinity`, sin puertos) por el servidor web.

> Usa la herramienta solo con contenido propio o que tengas derecho a descargar, y respeta los términos de servicio de YouTube.
